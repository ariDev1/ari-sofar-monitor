"""Single-owner aiohttp service; browser connections never own acquisition."""
import asyncio
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import hmac
import os
from pathlib import Path
import sys
import threading
import time

from aiohttp import web, WSMsgType

from ari_sofar import __version__
from ari_sofar.acquisition import run_worker
from ari_sofar.chint.catalogue import load_meter_catalogue
from ari_sofar.chint.read import MeterReadQueries
from ari_sofar.chint.registry import load_meter_registry
from ari_sofar.devices import (device_has_active_interface, load_settings,
                                resolve_config_path)
from ari_sofar.observability import configure_logging, get_logger
from ari_sofar.runtime import (load_device_catalogue,
                               transport_for_device)
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.diagnostics import DiagnosticsJob, load_diagnostic_catalogue
from ari_sofar.metadata_discovery import MetadataDiscovery
from ari_sofar.acquisition_control import (AcquisitionControl,
                                           AcquisitionControlError,
                                           AcquisitionStateStore, GatedTransport)
from ari_sofar.retention import RetentionManager
from ari_sofar.storage import Store
from ari_sofar.ems.config import (default_disabled_config,
                                  validate_ems_database_separation,
                                  validate_ems_devices)
from ari_sofar.ems.shadow import ShadowRunner
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.api import register_ems_routes
from ari_sofar.control.api import register_control_routes
from .ownership import ServiceOwnership, ServiceOwnershipError
from .keys import RUNTIME, ACCESS_TOKEN, BIND_HOST
from .queries import EvidenceQueries
from .routes import register_routes

FRONTEND = Path(__file__).parent / "frontend"
_LOGGER = get_logger("ari_sofar.service")


@web.middleware
async def local_security(request, handler):
    from urllib.parse import urlsplit
    requested_host = urlsplit("//" + request.host).hostname
    bound_host = request.app[BIND_HOST]
    if bound_host in ("127.0.0.1", "::1", "localhost"):
        if requested_host not in ("127.0.0.1", "::1", "localhost"):
            raise web.HTTPForbidden(text="Unexpected Host header")
    elif bound_host not in ("0.0.0.0", "::") and requested_host != bound_host:
        raise web.HTTPForbidden(text="Unexpected Host header")
    origin = request.headers.get("Origin")
    if origin:
        parsed = urlsplit(origin)
        if (parsed.scheme not in ("http", "https") or
            parsed.netloc.lower() != request.host.lower()):
            raise web.HTTPForbidden(text="Cross-origin access is not allowed")
    token = request.app[ACCESS_TOKEN]
    if token:
        header = request.headers.get("Authorization", "")
        try:
            scheme, encoded = header.split(" ", 1)
            username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        except (ValueError, UnicodeError, binascii.Error):
            scheme = username = password = ""
        if scheme.lower() != "basic" or not hmac.compare_digest(password, token):
            raise web.HTTPUnauthorized(headers={"WWW-Authenticate": 'Basic realm="ARI SOFAR Monitor"'})
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self' ws: wss:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
    return response


class MonitorRuntime:
    def __init__(self, settings, catalogues, database, *, transport_factory=transport_for_device,
                  cycles=None, metadata_catalogues=None, diagnostics_catalogues=None,
                  meters=(), meter_catalogues=None, meter_queries=None,
                  config_path=None, start_retention=False, ems_config=None):
        self.settings = settings
        self.catalogues = catalogues
        self.metadata_catalogues = metadata_catalogues or {}
        self.diagnostics_catalogues = diagnostics_catalogues or {}
        self.meters = tuple(meters)
        self.meter_catalogues = meter_catalogues or {}
        self.meter_queries = meter_queries
        self.queries = EvidenceQueries(database)
        self.transport_factory = transport_factory
        self.cycles = cycles
        self.stop = threading.Event()
        self.workers = {}
        self.last_errors = {}
        self.ownership = None
        self.subscribers = set()
        self.loop = None
        self.executor = ThreadPoolExecutor(max_workers=max(2, len(catalogues) + 1),
                                           thread_name_prefix="sofar-worker")
        self.retention = RetentionManager(database, config_path,
                                          settings.retention_hours)
        self.active_exports = 0
        self.start_retention = start_retention
        self.acquisition_store = (AcquisitionStateStore(config_path)
                                  if config_path is not None else None)
        self.ems_config = ems_config or default_disabled_config()
        self.ems_runner = None
        self.ems_error = None
        self.ems_tasks = set()
        self.ems_busy_devices = set()
        self.ems_prune_task = None
        if ems_config is not None:
            validate_ems_database_separation(self.ems_config, settings.database)
            if self.ems_config.enabled:
                validate_ems_devices(self.ems_config,
                                     [d.id for d in settings.devices])
        self.controls = {
            device.id: AcquisitionControl(
                device.id,
                self.acquisition_store.requested(device.id)
                if self.acquisition_store is not None else True)
            for device in settings.devices
        }
        from ari_sofar.control.interactive import InteractiveControlManager
        self.interactive_control = InteractiveControlManager(self)

    def publish(self, device_id, cycle_id, **errors):
        if errors:
            self.last_errors[device_id] = {key: str(value) for key, value in errors.items()}
        event = {"type": "cycle" if cycle_id else "worker_error", "device_id": device_id,
                 "cycle_id": cycle_id, "errors": {k: str(v) for k, v in errors.items()}}
        for queue in tuple(self.subscribers):
            if queue.full():
                queue.get_nowait()  # A missed notification never deletes persisted evidence.
            queue.put_nowait(event)
        if self.ems_runner is not None and cycle_id and self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(self._schedule_ems_evaluation, device_id)
            except RuntimeError:
                pass

    def _schedule_ems_evaluation(self, device_id):
        if (self.ems_runner is None or device_id in self.ems_busy_devices or
                self.stop.is_set()):
            return
        self.ems_busy_devices.add(device_id)

        async def run():
            try:
                await asyncio.to_thread(self.ems_runner.evaluate_device, device_id)
            except Exception as exc:
                self.ems_error = f"{type(exc).__name__}: {exc}"
                _LOGGER.error("event=ems_shadow_failure device=%s error_class=%s",
                              device_id, type(exc).__name__)
            finally:
                self.ems_busy_devices.discard(device_id)

        task = self.loop.create_task(run())
        self.ems_tasks.add(task)
        task.add_done_callback(self.ems_tasks.discard)

    def _run(self, device):
        store = Store(self.queries.path)
        control = self.controls[device.id]
        def report(cycle, blocks, overrun, **errors):
            self.loop.call_soon_threadsafe(self.publish, device.id, cycle, **errors)
        def gated_factory(target):
            return GatedTransport(control, self.transport_factory(target))
        try:
            run_worker(device, gated_factory, self.catalogues[device.id],
                       store, cycles=self.cycles, stop_event=self.stop, report=report,
                       control=control,
                       metadata_job=MetadataDiscovery(
                           self.metadata_catalogues[device.id],
                           device.metadata_interval_s,
                           include_bms=device.bms_discovery)
                       if device.id in self.metadata_catalogues else None,
                       diagnostics_job=DiagnosticsJob(
                           self.diagnostics_catalogues[device.id],
                           allow_pcc_mode_exception=device.diagnostics_pcc_mode_exception,
                           margin=device.diagnostics_margin_s,
                           latency_factor=device.diagnostics_latency_factor,
                           max_deferrals=device.diagnostics_max_deferrals,
                           interval_scale=device.diagnostics_interval_scale)
                       if device.id in self.diagnostics_catalogues else None)
        except Exception as exc:
            _LOGGER.error("event=worker_failure device=%s error_class=%s",
                          device.id, type(exc).__name__)
            raise
        finally:
            store.close()

    def storage_status(self, *, force=False):
        return self.retention.stats(force=force,
                                    devices=tuple(d.id for d in self.settings.devices))

    def acquisition_status(self, device_id):
        control = self.controls.get(device_id)
        if control is None:
            raise AcquisitionControlError("Unknown device")
        return control.snapshot()

    def set_acquisition(self, device_id, action):
        if action not in ("pause", "resume"):
            raise AcquisitionControlError("action must be pause or resume")
        control = self.controls.get(device_id)
        if control is None:
            raise AcquisitionControlError("Unknown device")
        if device_id not in self.catalogues:
            raise AcquisitionControlError("Device is not configured for acquisition")
        if self.acquisition_store is None:
            raise AcquisitionControlError("Local configuration path is unavailable")
        requested = action == "resume"
        # Persist before changing the live gate: a failed write must not report
        # a successful state change, and a restart must reflect the same choice.
        self.acquisition_store.set_requested(device_id, requested)
        if requested:
            control.request_resume()
        else:
            control.request_pause()
        return control.snapshot()

    def set_retention(self, hours, *, confirm=False):
        policy = self.retention.apply_policy(hours, confirm=confirm)
        return policy, self.storage_status(force=True)

    async def start(self):
        self.loop = asyncio.get_running_loop()
        if self.start_retention:
            self.retention.start()
        devices = [d for d in self.settings.devices if d.id in self.catalogues]
        self.ownership = ServiceOwnership(devices)
        try:
            if (self.ems_config.enabled and
                    self.ems_config.effective_mode == "shadow"):
                try:
                    self.ems_runner = ShadowRunner(
                        self.ems_config, self.settings.devices,
                        self.queries.path,
                        adapter=ProductionMeasurementAdapter(self.queries))
                    self.ems_runner.start()
                except Exception as exc:
                    self.ems_error = f"{type(exc).__name__}: {exc}"
                    self.ems_runner = None
                    _LOGGER.error("event=ems_startup_failure error_class=%s",
                                  type(exc).__name__)
                if self.ems_runner is not None:
                    self.ems_prune_task = self.loop.create_task(
                        self._ems_prune_loop())
            for device in devices:
                self.workers[device.id] = self.loop.run_in_executor(self.executor, self._run, device)
            _LOGGER.info("event=service_start devices=%d retention=%s ems=%s",
                         len(devices), bool(self.start_retention),
                         bool(self.ems_runner))
        except BaseException:
            await self.close()
            raise

    async def _ems_prune_loop(self):
        """Periodically enforce EMS research retention without touching production."""
        last_prune = None
        while not self.stop.is_set():
            now = time.monotonic()
            if self.ems_runner is not None and (
                    last_prune is None or now - last_prune >= 300.0):
                try:
                    result = await asyncio.to_thread(self.ems_runner.prune)
                    last_prune = now
                    _LOGGER.info("event=ems_retention_prune result=%s", result)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _LOGGER.error("event=ems_retention_prune_failure error_class=%s",
                                  type(exc).__name__)
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                return

    async def close(self):
        self.stop.set()
        self.retention.close()
        if self.workers:
            await asyncio.gather(*self.workers.values(), return_exceptions=True)
            self.workers.clear()
        if self.ems_tasks:
            await asyncio.gather(*tuple(self.ems_tasks), return_exceptions=True)
            self.ems_tasks.clear()
        self.executor.shutdown(wait=True)
        if self.ems_prune_task is not None:
            self.ems_prune_task.cancel()
            await asyncio.gather(self.ems_prune_task, return_exceptions=True)
            self.ems_prune_task = None
        if self.ems_runner is not None:
            try:
                await asyncio.to_thread(self.ems_runner.close)
            except Exception:
                pass
            self.ems_runner = None
        if self.ownership:
            self.ownership.close()
            self.ownership = None
        _LOGGER.info("event=service_stop")


def create_app(settings, catalogues, database, *, start_workers=True,
               access_token=None, transport_factory=transport_for_device, cycles=None, bind_host="127.0.0.1",
               metadata_catalogues=None, diagnostics_catalogues=None, meters=(),
               meter_catalogues=None, meter_queries=None, config_path=None,
               ems_config=None):
    runtime = MonitorRuntime(settings, catalogues, database,
                              transport_factory=transport_factory, cycles=cycles,
                              metadata_catalogues=metadata_catalogues,
                              diagnostics_catalogues=diagnostics_catalogues,
                              meters=meters, meter_catalogues=meter_catalogues,
                              meter_queries=meter_queries, config_path=config_path,
                              start_retention=start_workers and config_path is not None,
                              ems_config=ems_config)
    if start_workers:
        from ari_sofar.gateway.status_probe import (
            default_gateway_command_capability_probe)
        runtime.interactive_control.gateway_command_capability_probe = (
            default_gateway_command_capability_probe)
    app = web.Application(middlewares=[local_security], client_max_size=16_384)
    app[RUNTIME] = runtime
    app[ACCESS_TOKEN] = access_token
    app[BIND_HOST] = bind_host

    async def index(request):
        # local_security sets Cache-Control: no-store on every response, so an
        # updated frontend cannot be served from an older cached bundle.
        return web.FileResponse(FRONTEND / "index.html")

    async def static(request):
        category, filename = request.match_info["category"], request.match_info["filename"]
        if category not in ("css", "js") or not filename.endswith(
                ".css" if category == "css" else ".js") or "/" in filename or ".." in filename:
            raise web.HTTPNotFound()
        path = FRONTEND / category / filename
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def websocket(request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1024)
        await ws.prepare(request)
        queue = asyncio.Queue(maxsize=2)
        runtime.subscribers.add(queue)
        async def send():
            while not ws.closed:
                event = await queue.get()
                await ws.send_json(event)
        sender = asyncio.create_task(send())
        try:
            async for message in ws:
                if message.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
                # The socket accepts no acquisition or physical control commands.
        finally:
            runtime.subscribers.discard(queue)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        return ws

    app.router.add_get("/", index)
    app.router.add_get("/static/{category}/{filename}", static)
    app.router.add_get("/ws/v1/measurements", websocket)
    register_routes(app)
    register_ems_routes(app)
    register_control_routes(app)
    if start_workers:
        async def context(app):
            await runtime.start()
            try:
                yield
            finally:
                await runtime.close()
        app.cleanup_ctx.append(context)
    else:
        async def context_without_workers(app):
            try:
                yield
            finally:
                await runtime.close()
        app.cleanup_ctx.append(context_without_workers)
    return app


def main(argv=None):
    import argparse
    configure_logging()
    parser = argparse.ArgumentParser(prog="ari-sofar serve")
    parser.add_argument("--config", default=os.environ.get("ARI_SOFAR_CONFIG", "config.toml"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--ems-config",
                        help="Optional separate EMS research configuration (disabled by default)")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1..65535")
    local_hosts = ("127.0.0.1", "::1", "localhost")
    token = os.environ.get("ARI_SOFAR_WEB_TOKEN")
    if args.host not in local_hosts and not token:
        parser.error("private-network binding requires ARI_SOFAR_WEB_TOKEN (HTTP Basic password)")
    config_path = Path(args.config).expanduser().resolve()
    try:
        settings = load_settings(config_path)
    except (OSError, ValueError) as exc:
        print("ARI SOFAR Monitor: cannot start.", file=sys.stderr)
        print(f"  {exc}", file=sys.stderr)
        return 2
    ems_config = None
    if args.ems_config:
        from ari_sofar.ems.config import load_ems_config
        try:
            ems_config = load_ems_config(args.ems_config)
        except (OSError, ValueError) as exc:
            print("ARI SOFAR Monitor: EMS configuration error.", file=sys.stderr)
            print(f"  {exc}", file=sys.stderr)
            return 2
    store = Store(settings.database)
    store.close()
    catalogues = {}
    metadata_catalogues = {}
    diagnostics_catalogues = {}
    for device in settings.devices:
        if device.enabled and device_has_active_interface(device) and \
                device.address and device.address != "SET_LOCALLY":
            try:
                catalogues[device.id] = load_device_catalogue(settings, device, config_path)
                if device.metadata_catalogue:
                    path = resolve_config_path(config_path, device.metadata_catalogue)
                    candidate = load_auxiliary(path)
                    MetadataDiscovery(candidate, device.metadata_interval_s,
                                      include_bms=device.bms_discovery)
                    metadata_catalogues[device.id] = candidate
                if device.diagnostics_policy != "disabled":
                    path = resolve_config_path(config_path, device.diagnostics_catalogue)
                    candidate = load_diagnostic_catalogue(path)
                    DiagnosticsJob(
                        candidate,
                        allow_pcc_mode_exception=device.diagnostics_pcc_mode_exception)
                    diagnostics_catalogues[device.id] = candidate
            except (OSError, ValueError, KeyError) as exc:
                print(f"{device.id}: configuration error: {exc}", flush=True)
    if not catalogues:
        parser.error("no valid enabled and configured devices")

    def resolved(value):
        return resolve_config_path(config_path, value)

    if os.environ.get("ARI_SOFAR_METERS"):
        meter_registry_path = Path(os.environ["ARI_SOFAR_METERS"])
    elif settings.meter_registry:
        meter_registry_path = Path(settings.meter_registry)
    else:
        meter_registry_path = None
    meter_registry = (load_meter_registry(meter_registry_path)
                      if meter_registry_path else load_meter_registry(None))
    meter_catalogues = {}
    for label, reason in meter_registry.invalid_meters:
        print(f"{label}: invalid meter configuration: {reason}", flush=True)
    for meter in meter_registry.meters:
        candidates = [
            resolved(f"registers/{meter.catalogue}.toml"),
            Path("registers") / f"{meter.catalogue}.toml",
        ]
        for path in dict.fromkeys(candidates):
            if path.is_file():
                try:
                    candidate = load_meter_catalogue(path)
                except (OSError, ValueError, KeyError) as exc:
                    print(f"{meter.meter_id}: meter catalogue error: {exc}", flush=True)
                    break
                if candidate.id == meter.catalogue:
                    meter_catalogues[meter.meter_id] = candidate
                    break
        else:
            print(f"{meter.meter_id}: meter catalogue {meter.catalogue!r} is missing",
                  flush=True)
    if os.environ.get("ARI_SOFAR_METER_DB"):
        meter_database = Path(os.environ["ARI_SOFAR_METER_DB"])
    elif settings.meter_database:
        meter_database = Path(settings.meter_database)
    else:
        meter_database = None
    meter_queries = (MeterReadQueries(meter_database)
                     if meter_database and meter_catalogues else None)

    def announce(_aiohttp_banner):
        # Called only after ownership and server binding have succeeded.
        print(f"ARI SOFAR Monitor v{__version__}: http://{args.host}:{args.port}/ "
              f"({len(catalogues)} independent workers, "
              f"{len(meter_catalogues)} configured passive meter sources)", flush=True)

    try:
        web.run_app(create_app(settings, catalogues, settings.database, access_token=token,
                               ems_config=ems_config,
                               bind_host=args.host,
                               metadata_catalogues=metadata_catalogues,
                               diagnostics_catalogues=diagnostics_catalogues,
                               meters=meter_registry.meters,
                               meter_catalogues=meter_catalogues,
                               meter_queries=meter_queries,
                               config_path=str(config_path)),
                    host=args.host, port=args.port, print=announce,
                    handle_signals=True)
    except ServiceOwnershipError as exc:
        print("ARI SOFAR Monitor: cannot start.", file=sys.stderr)
        print(f"  {exc}", file=sys.stderr)
        print("  Another local acquisition service already owns the logger. "
              "Stop that process and retry.", file=sys.stderr)
        print("  No process was terminated and no lock file was removed.",
              file=sys.stderr)
        return 2
    except AcquisitionControlError as exc:
        print("ARI SOFAR Monitor: cannot start.", file=sys.stderr)
        print(f"  Acquisition state: {exc}", file=sys.stderr)
        print("  Fix or restore the local acquisition-state sidecar; the service "
              "does not silently resume paused devices.", file=sys.stderr)
        return 2
    return 0
