"""Single-owner aiohttp service; browser connections never own acquisition."""
import asyncio
import base64
import binascii
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hmac
import logging
import os
from pathlib import Path
import sys
import threading
import time

from aiohttp import web, WSCloseCode, WSMsgType

from ari_sofar import __version__
from ari_sofar.acquisition import run_worker
from ari_sofar.chint.catalogue import load_meter_catalogue
from ari_sofar.chint.read import MeterReadQueries
from ari_sofar.chint.registry import load_meter_registry
from ari_sofar.control.progress import ProgressStream
from ari_sofar.devices import (device_has_active_interface, load_settings,
                                resolve_config_path)
from ari_sofar.observability import configure_logging, get_logger, redact_text
from ari_sofar.runtime import (load_device_catalogue,
                               transport_for_device)
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.diagnostics import DiagnosticsJob, load_diagnostic_catalogue
from ari_sofar.metadata_discovery import MetadataDiscovery
from ari_sofar.acquisition_control import (AcquisitionControl,
                                           AcquisitionControlError,
                                           AcquisitionStateStore, GatedTransport)
from ari_sofar.retention import RetentionManager
from ari_sofar.storage import Store, SCHEMA_VERSION
from ari_sofar.storage_support import database_identity
from ari_sofar.ems.config import (default_disabled_config,
                                  validate_ems_database_separation,
                                  validate_ems_devices)
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.ems.supervisor import SupervisedRegulationService
from ari_sofar.ems.api import register_ems_routes
from ari_sofar.control.api import register_control_routes
from ari_sofar.control.system_log import (SystemLogHandler, SystemLogService,
                                           classify_transport_failure,
                                           display_transport_error_text,
                                           make_event)
from .ems_controller import (EmsControllerProxy,
                             register_ems_controller_routes)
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
        try:
            parsed = urlsplit(origin)
        except ValueError:
            raise web.HTTPForbidden(text="Invalid Origin header")
        if (parsed.scheme not in ("http", "https") or
            parsed.netloc.lower() != request.host.lower()):
            raise web.HTTPForbidden(text="Cross-origin access is not allowed")
    if request.method in ("POST", "PUT", "PATCH") and \
            request.path.startswith("/api/"):
        fetch_site = request.headers.get("Sec-Fetch-Site", "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "same-site", "none"):
            raise web.HTTPForbidden(text="Cross-site API request is not allowed")
        content_type = request.headers.get("Content-Type", "").strip().lower()
        has_body = bool(
            request.headers.get("Transfer-Encoding") or
            (request.headers.get("Content-Length") not in (None, "0")))
        if has_body and not content_type.startswith("application/json"):
            raise web.HTTPUnsupportedMediaType(
                text="JSON Content-Type is required for API requests")
    token = request.app[ACCESS_TOKEN]
    if token:
        header = request.headers.get("Authorization", "")
        try:
            scheme, encoded = header.split(" ", 1)
            username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        except (ValueError, UnicodeError, binascii.Error):
            scheme = username = password = ""
        try:
            token_matches = hmac.compare_digest(
                password.encode("ascii"), token.encode("ascii"))
        except UnicodeEncodeError:
            token_matches = False
        if scheme.lower() != "basic" or not token_matches:
            raise web.HTTPUnauthorized(headers={"WWW-Authenticate": 'Basic realm="ARI SOFAR Monitor"'})
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
    return response


class MonitorRuntime:
    def __init__(self, settings, catalogues, database, *, transport_factory=transport_for_device,
                  cycles=None, metadata_catalogues=None, diagnostics_catalogues=None,
                  meters=(), meter_catalogues=None, meter_queries=None,
                  config_path=None, start_retention=False, ems_config=None,
                  defer_additive_indexes=False, database_schema_version=None):
        self.settings = settings
        self.defer_additive_indexes = bool(defer_additive_indexes)
        self.database_schema_version = (
            database_schema_version
            if isinstance(database_schema_version, int) and
            not isinstance(database_schema_version, bool) and
            database_schema_version > 0 else None)
        self._additive_index_thread = None
        self.catalogues = catalogues
        self.metadata_catalogues = metadata_catalogues or {}
        self.diagnostics_catalogues = diagnostics_catalogues or {}
        self.meters = tuple(meters)
        self.meter_catalogues = meter_catalogues or {}
        self.meter_queries = meter_queries
        self.queries = EvidenceQueries(database)
        self.database_identity = database_identity(self.queries.path)
        self.transport_factory = transport_factory
        self.cycles = cycles
        self.stop = threading.Event()
        self.workers = {}
        self.last_errors = {}
        self.ownership = None
        self.subscribers = set()
        self.control_progress = ProgressStream()
        self.system_log_subscribers = set()
        self._websockets = set()
        self._websocket_tasks = set()
        self._shutdown_started = False
        self._closed = False
        self._async_stop = None
        self.system_log_stream_dropped = 0
        self._system_log_pending_messages = deque(maxlen=512)
        self._audit_projection_condition = threading.Condition()
        self._audit_projection_pending = {}
        self._audit_projection_thread = None
        self._audit_projection_closed = False
        self._system_log_state_lock = threading.RLock()
        self._system_log_comm_state = {}
        self._system_log_stale_reported = {}
        self._system_log_handler = None
        self._system_log_monitor_task = None
        self._system_log_runtime_started = False
        self._system_log_app_started = False
        self.device_names = {d.id: d.name for d in settings.devices}
        self.system_log_path = Path(self.queries.path).with_name(
            "ari-sofar-system-log.sqlite")
        self.system_log = SystemLogService(
            self.system_log_path,
            retention_hours=getattr(settings, "retention_hours", None),
            max_size_mb=getattr(settings, "system_log_max_size_mb", 50),
            on_message=self._system_log_message)
        self.loop = None
        self.executor = ThreadPoolExecutor(max_workers=max(2, len(catalogues) + 1),
                                           thread_name_prefix="sofar-worker")
        # Read-only Viewer offloads use a fixed, pre-warmed bounded pool so
        # repeated requests never grow the interpreter default executor over
        # time (RES-01 thread stability) and cannot consume unbounded threads.
        self.read_executor_workers = max(
            4, min(8, len(catalogues) + 3))
        self.read_executor = ThreadPoolExecutor(
            max_workers=self.read_executor_workers,
            thread_name_prefix="sofar-read")
        # System Log remote polling performs blocking network I/O with bounded
        # timeouts; keep it off the read-only API offload pool.
        self.monitor_executor_workers = 2
        self.monitor_executor = ThreadPoolExecutor(
            max_workers=self.monitor_executor_workers,
            thread_name_prefix="sofar-monitor")
        self._read_executor_configured = False
        # Mutating control operations get a dedicated bounded pool so slow
        # gateway/preflight waits cannot occupy the default asyncio worker
        # pool used by read-only state, history and unrelated API requests.
        self.control_executor = ThreadPoolExecutor(
            max_workers=max(4, len(catalogues) * 2 + 2),
            thread_name_prefix="sofar-control")
        self._control_device_locks: dict[str, asyncio.Lock] = {}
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
        self.regulation_task = None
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
        self.supervised_regulation = SupervisedRegulationService(self)
        (
            self.ems_controller_proxy,
            self.ems_controller_proxies,
        ) = EmsControllerProxy.proxies_from_config_path(config_path)

    def begin_shutdown(self):
        """Stop new acquisition/EMS/retention work at the first shutdown stage."""
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self.stop.set()
        manager = getattr(self, "interactive_control", None)
        begin_control_shutdown = getattr(manager, "begin_shutdown", None)
        if callable(begin_control_shutdown):
            try:
                begin_control_shutdown(reason="service_shutdown")
            except Exception:
                pass
        self._stop_control_audit_projection(wait=False)
        if self._async_stop is not None:
            try:
                self._async_stop.set()
            except Exception:
                pass
        for control in self.controls.values():
            try:
                control.request_pause()
            except Exception:
                pass
        retention = getattr(self, "retention", None)
        request_stop = getattr(retention, "request_stop", None)
        if callable(request_stop):
            try:
                request_stop()
            except Exception:
                pass
        # Discard pending live notifications so WebSocket close frames are
        # not queued behind stale display updates during shutdown.
        for queue in (*tuple(self.subscribers),
                      *tuple(self.system_log_subscribers)):
            try:
                while True:
                    queue.get_nowait()
            except Exception:
                pass

    def schedule_control_audit_projection(self, device_id, start_at, end_at):
        """Coalesce live-only audit projections onto one bounded worker."""
        if self._shutdown_started or not self.system_log_subscribers:
            return False
        try:
            if not start_at or not end_at or start_at > end_at:
                return False
            with self._audit_projection_condition:
                if self._audit_projection_closed:
                    return False
                previous = self._audit_projection_pending.get(device_id)
                if previous is None:
                    self._audit_projection_pending[device_id] = (start_at, end_at)
                else:
                    self._audit_projection_pending[device_id] = (
                        min(previous[0], start_at), max(previous[1], end_at))
                if (self._audit_projection_thread is None or
                        not self._audit_projection_thread.is_alive()):
                    self._audit_projection_thread = threading.Thread(
                        target=self._run_control_audit_projection,
                        name="sofar-audit-live", daemon=True)
                    self._audit_projection_thread.start()
                self._audit_projection_condition.notify_all()
            return True
        except Exception:
            return False

    def _run_control_audit_projection(self):
        while True:
            with self._audit_projection_condition:
                while (not self._audit_projection_closed and
                       not self._audit_projection_pending):
                    self._audit_projection_condition.wait()
                if self._audit_projection_closed:
                    return
                pending = self._audit_projection_pending
                self._audit_projection_pending = {}
            for device_id, (start_at, end_at) in pending.items():
                if self._shutdown_started or self._audit_projection_closed:
                    return
                try:
                    self.system_log.publish_audit_changes(
                        self, [device_id], start_at=start_at, end_at=end_at)
                except Exception:
                    pass  # Live display only; persisted audit remains authoritative.

    def _stop_control_audit_projection(self, *, wait):
        thread = None
        with self._audit_projection_condition:
            self._audit_projection_closed = True
            self._audit_projection_pending.clear()
            self._audit_projection_condition.notify_all()
            thread = self._audit_projection_thread
        if (wait and thread is not None and thread.is_alive() and
                thread is not threading.current_thread()):
            thread.join(timeout=5.0)

    def track_websocket(self, ws):
        self._websockets.add(ws)
        task = asyncio.current_task()
        if task is not None:
            self._websocket_tasks.add(task)

    def untrack_websocket(self, ws):
        self._websockets.discard(ws)
        task = asyncio.current_task()
        if task is not None:
            self._websocket_tasks.discard(task)

    async def close_websockets(self, *, timeout: float = 0.75):
        """Explicitly close browser WebSockets before aiohttp waits on handlers."""
        sockets = list(self._websockets)
        if sockets:
            async def close_one(ws):
                try:
                    await asyncio.wait_for(
                        ws.close(code=WSCloseCode.GOING_AWAY,
                                 message=b"Service shutting down"),
                        timeout=timeout)
                except (Exception, asyncio.CancelledError):
                    pass
            await asyncio.gather(*(close_one(ws) for ws in sockets),
                                 return_exceptions=True)
        tasks = [task for task in list(self._websocket_tasks)
                 if not task.done()]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=timeout)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._websockets.clear()
        self._websocket_tasks.clear()

    def _system_log_message(self, message):
        """Thread-safe bridge from recorder/pollers/logging to event-loop clients."""
        if self._shutdown_started:
            return
        try:
            loop = self.loop
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(self._broadcast_system_log_message,
                                          dict(message))
            else:
                self._system_log_pending_messages.append(dict(message))
        except Exception:
            pass

    def _broadcast_system_log_message(self, message):
        if self._shutdown_started:
            return
        for queue in tuple(self.system_log_subscribers):
            try:
                if queue.full():
                    try:
                        queue.get_nowait()
                    except Exception:
                        pass
                    self.system_log_stream_dropped += 1
                    queue.put_nowait({
                        "type": "overflow",
                        "dropped": 1,
                        "message": ("System Log live stream backlog overflow; "
                                    "refresh/catch-up may be required"),
                    })
                    continue
                queue.put_nowait(message)
            except Exception:
                pass

    def record_system_event(self, *, event_type, message, category,
                            severity="INFO", source="Application",
                            provenance="application", **kwargs):
        if kwargs.get("device_id") and not kwargs.get("device_name"):
            kwargs["device_name"] = self.device_names.get(kwargs["device_id"])
        try:
            return self.system_log.record(
                event_type=event_type, message=message, category=category,
                severity=severity, source=source, provenance=provenance, **kwargs)
        except Exception:
            return None

    def _ensure_system_log_runtime(self):
        if self._system_log_runtime_started:
            return
        self._system_log_runtime_started = True
        try:
            self.system_log.start()
        except Exception:
            pass
        if self._system_log_handler is None:
            try:
                handler = SystemLogHandler(self.system_log, self.device_names)
                logging.getLogger("ari_sofar").addHandler(handler)
                self._system_log_handler = handler
            except Exception:
                self._system_log_handler = None
        while self._system_log_pending_messages:
            try:
                self._broadcast_system_log_message(
                    self._system_log_pending_messages.popleft())
            except Exception:
                break
        if self.loop is not None:
            try:
                if self._async_stop is None:
                    self._async_stop = asyncio.Event()
                self._system_log_monitor_task = self.loop.create_task(
                    self._system_log_monitor_loop())
            except Exception:
                self._system_log_monitor_task = None

    async def _system_log_monitor_loop(self):
        while not self.stop.is_set():
            try:
                if getattr(self, "executor", None) is None:
                    break
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(
                    self.monitor_executor, self.system_log.tick, self)
                await loop.run_in_executor(
                    self.monitor_executor, self._check_system_log_stale)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            if self.stop.is_set():
                break
            try:
                if self._async_stop is not None:
                    await asyncio.wait_for(self._async_stop.wait(), timeout=1.0)
                else:
                    await asyncio.sleep(1.0)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                return

    def _check_system_log_stale(self):
        now = time.monotonic()
        with self._system_log_state_lock:
            for device in self.settings.devices:
                state = self._system_log_comm_state.get(device.id) or {}
                last_success = state.get("last_success_monotonic")
                control = self.controls.get(device.id)
                active = (control is None or control.requested)
                if not active or last_success is None:
                    continue
                if now - last_success >= 10.0:
                    if not self._system_log_stale_reported.get(device.id):
                        self._system_log_stale_reported[device.id] = True
                        source = self._transport_source(device)
                        self.record_system_event(
                            event_type="communication_stale_telemetry",
                            message=(f"Stale telemetry for {device.name}: "
                                     "no successful cycle within 10 s"),
                            category="communication", severity="WARNING",
                            source=source, provenance="application",
                            device_id=device.id, verification_status="observed_stale",
                            aggregation_key=f"stale:{device.id}",
                            metadata={"transport": getattr(device, "transport", None),
                                      "freshness_threshold_s": 10.0})

    @staticmethod
    def _transport_source(device):
        transport = getattr(device, "transport", "") or ""
        if transport == "solarman_v5":
            return "Solarman"
        if transport == "remote_rtu":
            return "Gateway"
        if transport == "modbus_rtu":
            return "RS485"
        return "Communication"

    def _record_cycle_system_events(self, device, cycle, blocks, overrun, errors):
        if cycle is None:
            self._record_report_errors(device, errors)
            return
        block_list = list(blocks or ())
        success_blocks = [b for b in block_list if getattr(b, "outcome", None) == "success"]
        device_refused_blocks = [
            b for b in block_list if (
                getattr(b, "outcome", None) == "device_refused" or
                (getattr(b, "outcome", None) != "success" and
                 getattr(b, "error_category", None) == "device_refused"))]
        device_refused_ids = {id(block) for block in device_refused_blocks}
        failure_blocks = [
            b for b in block_list
            if getattr(b, "outcome", None) != "success" and
            id(b) not in device_refused_ids]
        now = time.monotonic()
        source = self._transport_source(device)
        transport = getattr(device, "transport", None)
        with self._system_log_state_lock:
            state = dict(self._system_log_comm_state.get(device.id) or {
                "status": "unknown", "failure_count": 0,
                "last_error": None, "last_success_monotonic": None})
        if device_refused_blocks and not failure_blocks:
            limitations = []
            for block in device_refused_blocks:
                name = str(getattr(block, "block_name", None) or
                           getattr(block, "name", None) or "block")
                error_text = str(getattr(block, "error", None) or "")
                limitation = next(
                    (part for part in error_text.replace(":", " ").split()
                     if "_device_refused" in part), None)
                limitations.append(
                    limitation or f"{name}_device_refused")
            limitations = sorted(set(limitations))
            was_status = state.get("status", "unknown")
            was_stale = bool(self._system_log_stale_reported.get(device.id))
            with self._system_log_state_lock:
                self._system_log_comm_state[device.id] = {
                    "status": "degraded",
                    "failure_count": 0,
                    "last_error": ", ".join(limitations),
                    "last_success_monotonic": now,
                    "last_degraded_monotonic": now,
                }
                self._system_log_stale_reported[device.id] = False
            if was_status != "degraded":
                self.record_system_event(
                    event_type="acquisition_device_refused_degraded",
                    message=(f"Acquisition degraded for {device.name}: "
                             f"device-refused block(s) {', '.join(limitations)}"),
                    category="acquisition", severity="WARNING",
                    source="Acquisition", provenance="application",
                    device_id=device.id,
                    verification_status="observed_degraded",
                    evidence_reference=f"cycle:{cycle}",
                    aggregation_key=f"device_refused:{device.id}",
                    metadata={
                        "transport": transport,
                        "limitations": limitations,
                        "block_names": [
                            getattr(block, "name", None)
                            for block in device_refused_blocks],
                        "cycle_id": cycle,
                        "overrun": bool(overrun),
                    })
            if was_stale:
                self.record_system_event(
                    event_type="communication_stale_recovered",
                    message=(f"{source} fresh-with-limitations telemetry "
                             f"restored for {device.name}: "
                             f"{', '.join(limitations)}"),
                    category="communication", severity="WARNING",
                    source=source, provenance="transport",
                    device_id=device.id,
                    verification_status="fresh_with_limitations",
                    evidence_reference=f"cycle:{cycle}",
                    metadata={
                        "transport": transport,
                        "cycle_id": cycle,
                        "limitations": limitations,
                    })
            self._record_report_errors(device, errors)
            return
        if failure_blocks:
            block = failure_blocks[0]
            category_name = str(getattr(block, "error_category", None) or "")
            error_text = redact_text(str(getattr(block, "error", None) or ""))
            display_error = display_transport_error_text(error_text)
            classified = classify_transport_failure(
                transport, category_name, error_text, device=device,
                default_source=source)
            event_category = classified["category"]
            event_source = classified["source"]
            event_type = classified["event_type"]
            title = classified["title"]
            severity = classified["severity"]
            if not category_name and not error_text:
                severity = "WARNING"
            address = getattr(block, "address", None)
            address_hex = (f"0x{address:04X}" if isinstance(address, int) else None)
            message = (title if title.lower().startswith(event_source.lower())
                       else f"{event_source} {title}")
            if block_list and address_hex:
                message += f" at {address_hex}"
            if display_error:
                message += f": {display_error}"
            status = ("degraded" if success_blocks else "offline")
            with self._system_log_state_lock:
                failure_count = int(state.get("failure_count", 0)) + 1
                self._system_log_comm_state[device.id] = {
                    "status": status,
                    "failure_count": failure_count,
                    "last_error": error_text or title,
                    "last_success_monotonic": state.get("last_success_monotonic"),
                    "last_failure_monotonic": now,
                }
            self.record_system_event(
                event_type=event_type, message=message,
                category=event_category, severity=severity,
                source=event_source, provenance="transport",
                device_id=device.id,
                observation_timestamp=getattr(block, "request_started_at", None),
                register_address=address,
                verification_status="observed_failed_request",
                evidence_reference=f"cycle:{cycle} block:{getattr(block, 'name', None)}",
                aggregation_key=f"{event_category}:{device.id}:{event_type}:{address}",
                metadata={
                    "transport": transport,
                    "block_name": getattr(block, "name", None),
                    "error_category": category_name,
                    "error": error_text,
                    "cycle_id": cycle,
                    "failure_count": failure_count,
                    "overrun": bool(overrun),
                    "failure_layer": classified["failure_layer"],
                    "transport_path": classified["transport_path"],
                    "display_error": display_error or None,
                    "technical_error_preserved": bool(error_text),
                })
            if failure_count == 5:
                self.record_system_event(
                    event_type="acquisition_degraded",
                    message=(f"Persistent acquisition degradation for {device.name}: "
                             f"{failure_count} consecutive failed cycles"),
                    category="acquisition", severity="WARNING",
                    source="Acquisition", provenance="application",
                    device_id=device.id, verification_status="observed_degraded",
                    aggregation_key=f"degraded:{device.id}",
                    metadata={"failure_count": failure_count,
                              "error_category": category_name})
            self._record_report_errors(device, errors)
            return
        if success_blocks:
            was_status = state.get("status", "unknown")
            stale = bool(self._system_log_stale_reported.get(device.id))
            with self._system_log_state_lock:
                self._system_log_comm_state[device.id] = {
                    "status": "online", "failure_count": 0,
                    "last_error": None, "last_success_monotonic": now}
                self._system_log_stale_reported[device.id] = False
            if was_status == "unknown":
                self.record_system_event(
                    event_type="communication_connected",
                    message=f"{source} communication established",
                    category="communication", severity="SUCCESS",
                    source=source, provenance="transport",
                    device_id=device.id,
                    verification_status="connected",
                    evidence_reference=f"cycle:{cycle}",
                    metadata={"transport": transport,
                              "cycle_id": cycle})
            elif was_status in ("offline", "degraded"):
                self.record_system_event(
                    event_type="communication_restored",
                    message=(f"{source} communication restored after "
                             f"{state.get('failure_count', 0)} failed cycle(s)"),
                    category="communication", severity="SUCCESS",
                    source=source, provenance="transport",
                    device_id=device.id,
                    verification_status="recovered",
                    evidence_reference=f"cycle:{cycle}",
                    metadata={"transport": transport,
                              "cycle_id": cycle,
                              "previous_error": state.get("last_error")})
            if stale:
                self.record_system_event(
                    event_type="communication_stale_recovered",
                    message=f"{source} fresh telemetry restored for {device.name}",
                    category="communication", severity="SUCCESS",
                    source=source, provenance="transport",
                    device_id=device.id, verification_status="fresh",
                    metadata={"transport": transport, "cycle_id": cycle})
            self._record_report_errors(device, errors)

    def _record_report_errors(self, device, errors):
        if not errors:
            return
        if errors.get("storage_error"):
            error = redact_text(str(errors["storage_error"]))
            message_text = display_transport_error_text(error)
            self.record_system_event(
                event_type="storage_write_failure",
                message=f"Acquisition storage write failure: {message_text}",
                category="storage", severity="ERROR",
                source="Storage", provenance="application",
                device_id=device.id, verification_status="observed_failure",
                aggregation_key=f"storage:{device.id}:write",
                metadata={"error": error, "display_error": message_text})
        for key, severity, event_type, source in (
                ("identity_mismatch", "ERROR", "identity_mismatch", "Identity"),
                ("identity_unverified", "WARNING", "identity_unverified", "Identity"),
                ("identity_verification_blocked", "ERROR",
                 "identity_verification_blocked", "Identity")):
            if errors.get(key):
                message = redact_text(str(errors[key]))
                display = display_transport_error_text(message)
                self.record_system_event(
                    event_type=event_type,
                    message=(f"{event_type.replace('_', ' ').capitalize()}: "
                             f"{display}"),
                    category="communication", severity=severity,
                    source=source, provenance="transport",
                    device_id=device.id, verification_status="observed_failure",
                    aggregation_key=f"identity:{device.id}:{event_type}",
                    metadata={"error": message, "display_error": display})
        # Startup/connection keys reported by run_worker without block results.
        if errors.get("coordination_error"):
            message = redact_text(str(errors["coordination_error"]))
            display = display_transport_error_text(message)
            self.record_system_event(
                event_type="channel_ownership_problem",
                message=(f"Communication channel ownership problem: "
                         f"{display}"),
                category="gateway_transport", severity="ERROR",
                source="Transport", provenance="transport",
                device_id=device.id, verification_status="observed_failure",
                aggregation_key=f"channel:{device.id}",
                metadata={"error": message, "display_error": display})
        connection_keys = [key for key in errors
                           if key in ("connection_error", "device_unavailable",
                                      "connection_lost", "inverter_timeout",
                                      "configuration_error")]
        if connection_keys:
            key = connection_keys[0]
            message = redact_text(str(errors[key]))
            display = display_transport_error_text(message)
            source = self._transport_source(device)
            category = ("gateway_transport" if getattr(device, "transport", "") == "remote_rtu"
                        else "communication")
            event_type = ("communication_interrupted" if key == "connection_lost"
                          else "communication_failure")
            self.record_system_event(
                event_type=event_type,
                message=f"{source} transport failure ({key}): {display}",
                category=category, severity="ERROR",
                source="Gateway" if category == "gateway_transport" else source,
                provenance="transport", device_id=device.id,
                verification_status="observed_failure",
                aggregation_key=f"{category}:{device.id}:{key}",
                metadata={"error_key": key, "error": message,
                          "display_error": display,
                          "transport": getattr(device, "transport", None)})

    def publish(self, device_id, cycle_id, **errors):
        if errors:
            self.last_errors[device_id] = {key: str(value) for key, value in errors.items()}
        if self._shutdown_started:
            return
        event = {"type": "cycle" if cycle_id else "worker_error", "device_id": device_id,
                 "cycle_id": cycle_id, "errors": {k: str(v) for k, v in errors.items()}}
        for queue in tuple(self.subscribers):
            if queue.full():
                queue.get_nowait()  # A missed notification never deletes persisted evidence.
            queue.put_nowait(event)
        runner = self.ems_runner
        if runner is not None and cycle_id and self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(
                    self._schedule_ems_evaluation, device_id, runner)
            except RuntimeError:
                pass

    def _schedule_ems_evaluation(self, device_id, runner=None):
        runner = runner if runner is not None else self.ems_runner
        if (runner is None or runner is not self.ems_runner or
                device_id in self.ems_busy_devices or self.stop.is_set()):
            return
        self.ems_busy_devices.add(device_id)

        async def run():
            try:
                await asyncio.to_thread(runner.evaluate_device, device_id)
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
        history_enabled = not (
            getattr(device, "transport", None) == "shared_snapshot" and
            not getattr(self.settings, "shared_snapshot_persist_history", False))
        store = Store(self.queries.path, history_enabled=history_enabled,
                      defer_additive_indexes=self.defer_additive_indexes)
        control = self.controls[device.id]
        self.record_system_event(
            event_type="worker_started", message=f"Acquisition worker started for {device.name}",
            category="acquisition", severity="INFO", source="Acquisition",
            provenance="application", device_id=device.id,
            verification_status="started",
            metadata={"transport": getattr(device, "transport", None),
                      "remaining_cycles": self.cycles})
        def report(cycle, blocks, overrun, **errors):
            try:
                self._record_cycle_system_events(device, cycle, blocks, overrun, errors)
            except Exception:
                pass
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
            self.record_system_event(
                event_type="worker_failure",
                message=(f"Acquisition worker stopped unexpectedly for {device.name}: "
                         f"{type(exc).__name__}: {redact_text(str(exc))}"),
                category="acquisition", severity="CRITICAL", source="Application",
                provenance="application", device_id=device.id,
                verification_status="failed",
                metadata={"error_class": type(exc).__name__,
                          "transport": getattr(device, "transport", None)})
            _LOGGER.error("event=worker_failure device=%s error_class=%s",
                          device.id, type(exc).__name__)
            raise
        finally:
            store.close()
            self.record_system_event(
                event_type="worker_stopped",
                message=f"Acquisition worker stopped for {device.name}",
                category="acquisition", severity="INFO", source="Acquisition",
                provenance="application", device_id=device.id,
                verification_status="stopped",
                metadata={"transport": getattr(device, "transport", None)})

    def storage_status(self, *, force=False):
        result = dict(self.retention.stats(
            force=force, devices=tuple(d.id for d in self.settings.devices)))
        device = next((item for item in self.settings.devices
                       if item.id == "inverter_home" and
                       getattr(item, "transport", None) == "shared_snapshot"), None)
        if device is not None:
            from .snapshot_views import snapshot_client_for_device
            client = None
            try:
                client = snapshot_client_for_device(device)
                status = client.status()
                result["ram_first"] = {
                    "online": True,
                    "mode": (status.get("recording") or {}).get("mode"),
                    "recording": status.get("recording"),
                    "sessions": (status.get("recording") or {}).get("sessions"),
                }
            except Exception as exc:
                result["ram_first"] = {
                    "online": False,
                    "error": str(exc),
                    "category": getattr(exc, "category", "snapshot_unavailable"),
                }
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
        return result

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
            self.record_system_event(
                event_type="acquisition_resume_requested",
                message=f"Acquisition resume requested for {device_id}",
                category="acquisition", severity="SUCCESS",
                source="Operator", provenance="operator_action",
                device_id=device_id, verification_status="requested",
                metadata={"action": "resume"})
        else:
            control.request_pause()
            self.record_system_event(
                event_type="acquisition_pause_requested",
                message=f"Acquisition pause requested for {device_id}",
                category="acquisition", severity="INFO",
                source="Operator", provenance="operator_action",
                device_id=device_id, verification_status="requested",
                metadata={"action": "pause"})
        return control.snapshot()

    def set_retention(self, hours, *, confirm=False):
        policy = self.retention.apply_policy(hours, confirm=confirm)
        service = getattr(self, "system_log", None)
        if service is not None:
            service.set_retention_hours(self.retention.hours)
            if getattr(service, "_started", False):
                service.prune_now()
        return policy, self.storage_status(force=True)

    def configure_read_executor(self, loop) -> None:
        """Install and pre-warm the bounded default executor for Viewer I/O."""
        if self._read_executor_configured:
            return
        self._read_executor_configured = True
        loop.set_default_executor(self.read_executor)
        # Pre-start every bounded worker so the thread count is deterministic
        # from startup instead of lazily ramping under request load.
        gate = threading.Event()
        workers = self.read_executor_workers + self.monitor_executor_workers
        barrier = threading.Barrier(workers + 1)

        def hold() -> None:
            barrier.wait(timeout=5.0)
            gate.wait(timeout=5.0)

        futures = [self.read_executor.submit(hold)
                   for _ in range(self.read_executor_workers)]
        futures.extend(self.monitor_executor.submit(hold)
                       for _ in range(self.monitor_executor_workers))
        try:
            barrier.wait(timeout=5.0)
        finally:
            gate.set()
        for future in futures:
            try:
                future.result(timeout=5.0)
            except Exception:
                pass

    def _start_background_additive_indexes(self) -> None:
        if not self.defer_additive_indexes or \
                self._additive_index_thread is not None:
            return
        database = self.queries.path

        def build() -> None:
            store = None
            try:
                store = Store(database, defer_additive_indexes=True)
                pending = list(store.pending_additive_indexes)
                if not pending:
                    return
                _LOGGER.info(
                    "event=additive_indexes_background_start count=%d names=%s",
                    len(pending), ",".join(pending))
                created = store.ensure_additive_indexes(
                    stop_event=self.stop)
                if created:
                    _LOGGER.info(
                        "event=additive_indexes_background_complete created=%s",
                        ",".join(created))
            except Exception as exc:
                _LOGGER.warning(
                    "event=additive_indexes_background_failed error_class=%s",
                    type(exc).__name__)
            finally:
                if store is not None:
                    try:
                        store.close()
                    except Exception:
                        pass

        thread = threading.Thread(
            target=build, name="sofar-additive-indexes", daemon=True)
        self._additive_index_thread = thread
        thread.start()

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.configure_read_executor(self.loop)
        self._async_stop = asyncio.Event()
        if self.start_retention:
            self.retention.start()
        devices = [d for d in self.settings.devices if d.id in self.catalogues]
        self.ownership = ServiceOwnership(devices)
        self._ensure_system_log_runtime()
        self._system_log_app_started = True
        self.record_system_event(
            event_type="application_started", message="Monitoring service started",
            category="system", severity="INFO", source="Application",
            provenance="application", verification_status="started",
            metadata={"version": __version__, "device_count": len(devices),
                      "devices": [d.id for d in devices]})
        self.record_system_event(
            event_type="configuration_loaded", message="Configuration loaded",
            category="system", severity="INFO", source="Application",
            provenance="application", verification_status="loaded",
            metadata={"device_count": len(devices),
                      "retention_enabled": bool(self.start_retention),
                      "ems_enabled": bool(self.ems_config.enabled)})
        self.record_system_event(
            event_type="storage_ready", message="Measurement storage ready for runtime",
            category="storage", severity="INFO", source="Storage",
            provenance="application", verification_status="ready",
            metadata={"schema_version": SCHEMA_VERSION,
                      "system_log_retention_hours": getattr(
                          self.settings, "retention_hours", None),
                      "system_log_max_size_mb": getattr(
                          self.settings, "system_log_max_size_mb", 50)})
        try:
            if self._ems_retention_enabled():
                self.ems_prune_task = self.loop.create_task(
                    self._ems_prune_loop())
            if getattr(self.ems_config.regulation, "enabled", False):
                self.regulation_task = self.loop.create_task(
                    self._regulation_loop())
            for device in devices:
                self.workers[device.id] = self.loop.run_in_executor(self.executor, self._run, device)
            self._start_background_additive_indexes()
            _LOGGER.info("event=service_start devices=%d retention=%s ems=%s",
                         len(devices), bool(self.start_retention),
                         bool(self.ems_runner))
        except BaseException:
            await self.close()
            raise

    async def _wait_stop_interval(self, seconds: float) -> None:
        try:
            if self._async_stop is not None:
                await asyncio.wait_for(self._async_stop.wait(),
                                       timeout=max(0.1, seconds))
            else:
                await asyncio.sleep(max(0.1, seconds))
        except asyncio.TimeoutError:
            pass

    async def _regulation_loop(self):
        while not self.stop.is_set():
            start = time.monotonic()
            interval = float(getattr(self.ems_config.regulation,
                                     "evaluation_interval_s", 2.0))
            for device in self.settings.devices:
                if self.stop.is_set():
                    break
                try:
                    await asyncio.to_thread(
                        self.supervised_regulation.evaluate_device, device)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _LOGGER.debug(
                        "event=supervised_regulation_eval_failure device=%s error_class=%s",
                        device.id, type(exc).__name__)
            elapsed = time.monotonic() - start
            if self.stop.is_set():
                break
            await self._wait_stop_interval(max(0.1, interval - elapsed))

    def _ems_retention_enabled(self) -> bool:
        config = self.ems_config
        if config is None or not config.database:
            return False
        if config.enabled and config.effective_mode == "shadow":
            return True
        return Path(config.database).is_file()

    def prune_ems_store(self, *, now=None) -> dict[str, int]:
        """Enforce EMS research retention without touching production data."""
        path = getattr(self.ems_config, "database", None)
        empty = {"sessions_deleted": 0, "sessions_preserved": 0,
                 "annotations_deleted": 0, "annotations_preserved": 0}
        if not path or not Path(path).is_file():
            return empty
        store = EmsResearchStore(path)
        try:
            store.reconcile_orphaned_sessions(
                active_session_ids=set(), now=now)
            result = store.prune_expired(
                self.ems_config.retention_hours, now=now,
                active_session_ids=set())
            return dict(result)
        finally:
            store.close()

    async def _ems_prune_loop(self):
        """Periodically enforce EMS research retention without touching production.

        Active replay/shadow sessions owned by any process are protected by
        the store's cross-process session locks.
        """
        last_prune = None
        while not self.stop.is_set():
            now = time.monotonic()
            if last_prune is None or now - last_prune >= 300.0:
                try:
                    result = await asyncio.to_thread(self.prune_ems_store)
                    last_prune = now
                    _LOGGER.info("event=ems_retention_prune result=%s", result)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _LOGGER.error("event=ems_retention_prune_failure error_class=%s",
                                  type(exc).__name__)
            if self.stop.is_set():
                break
            try:
                if self._async_stop is not None:
                    await asyncio.wait_for(self._async_stop.wait(), timeout=5.0)
                else:
                    await asyncio.sleep(5.0)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                return

    async def _drain_control_shutdown(self) -> dict:
        manager = getattr(self, "interactive_control", None)
        drain = getattr(manager, "wait_for_shutdown_drain", None)
        if not callable(drain):
            return {"active_control_operations": 0,
                    "active_physical_dispatches": 0}
        try:
            return await asyncio.to_thread(drain)
        except Exception as exc:
            _LOGGER.error("event=control_shutdown_drain_failure error_class=%s",
                          type(exc).__name__)
            return {"active_control_operations": 1,
                    "drain_error": f"{type(exc).__name__}: {exc}"}

    async def close(self):
        if self._closed:
            return
        self._closed = True
        self.begin_shutdown()
        await self.close_websockets()
        control_status = await self._drain_control_shutdown()
        if self._system_log_monitor_task is not None:
            await asyncio.gather(self._system_log_monitor_task,
                                 return_exceptions=True)
            self._system_log_monitor_task = None
        if self.ems_prune_task is not None:
            await asyncio.gather(self.ems_prune_task, return_exceptions=True)
            self.ems_prune_task = None
        if self.regulation_task is not None:
            self.regulation_task.cancel()
            await asyncio.gather(self.regulation_task, return_exceptions=True)
            self.regulation_task = None
        self.retention.close()
        if self.workers:
            await asyncio.gather(*self.workers.values(), return_exceptions=True)
            self.workers.clear()
        if self.ems_tasks:
            await asyncio.gather(*tuple(self.ems_tasks), return_exceptions=True)
            self.ems_tasks.clear()
        self.executor.shutdown(wait=True)
        if (control_status.get("active_control_operations", 0) or
                control_status.get("drain_timed_out")):
            self.control_executor.shutdown(wait=False, cancel_futures=True)
        else:
            self.control_executor.shutdown(wait=True)
        if self.ems_runner is not None:
            try:
                await asyncio.to_thread(self.ems_runner.close)
            except Exception:
                pass
            self.ems_runner = None
        if self.ownership:
            self.ownership.close()
            self.ownership = None
        try:
            from .snapshot_views import close_snapshot_cache_for_devices
            await asyncio.to_thread(
                close_snapshot_cache_for_devices, self.settings.devices)
        except Exception:
            pass
        try:
            from .history_reconstruction import (
                close_raw_observation_cache_for_devices)
            await asyncio.to_thread(
                close_raw_observation_cache_for_devices, self.settings.devices)
        except Exception:
            pass
        if self._system_log_app_started:
            self.record_system_event(
                event_type="application_stopped", message="Monitoring service stopped",
                category="system", severity="INFO", source="Application",
                provenance="application", verification_status="stopped")
            self._system_log_app_started = False
        if self._system_log_handler is not None:
            try:
                logging.getLogger("ari_sofar").removeHandler(self._system_log_handler)
            except Exception:
                pass
            self._system_log_handler = None
        self._stop_control_audit_projection(wait=True)
        try:
            self.system_log.close()
        except Exception:
            pass
        self.monitor_executor.shutdown(wait=True)
        self.read_executor.shutdown(wait=True)
        _LOGGER.info("event=service_stop")


def _record_viewer_failure(runtime, request, status: int, message: str) -> None:
    try:
        if getattr(runtime, "_shutdown_started", False):
            return
        device_id = request.match_info.get("device_id") if hasattr(request, "match_info") else None
        if not device_id:
            path = getattr(request, "path", "") or ""
            parts = [part for part in path.split("/") if part]
            if len(parts) >= 4 and parts[0] == "api" and parts[1] == "v1" and parts[2] == "devices":
                candidate = parts[3]
                if candidate in runtime.device_names:
                    device_id = candidate
        runtime.record_system_event(
            event_type="viewer_request_failed",
            message=(f"Viewer {getattr(request, 'method', 'REQUEST')} "
                     f"{getattr(request, 'path', '')} failed with HTTP {status}: "
                     f"{redact_text(message)}"),
            category="viewer", severity="ERROR", source="Viewer",
            provenance="viewer", device_id=device_id,
            verification_status="viewer_error",
            aggregation_key=f"viewer:request_failed:{status}:{getattr(request, 'path', '')}",
            metadata={"method": getattr(request, "method", None),
                      "path": getattr(request, "path", None),
                      "status": status})
    except Exception:
        pass


def create_app(settings, catalogues, database, *, start_workers=True,
               access_token=None, transport_factory=transport_for_device, cycles=None, bind_host="127.0.0.1",
               metadata_catalogues=None, diagnostics_catalogues=None, meters=(),
               meter_catalogues=None, meter_queries=None, config_path=None,
               ems_config=None, defer_additive_indexes=False,
               database_schema_version=None):
    runtime = MonitorRuntime(settings, catalogues, database,
                              transport_factory=transport_factory, cycles=cycles,
                              metadata_catalogues=metadata_catalogues,
                              diagnostics_catalogues=diagnostics_catalogues,
                              meters=meters, meter_catalogues=meter_catalogues,
                              meter_queries=meter_queries, config_path=config_path,
                              start_retention=start_workers and config_path is not None,
                              ems_config=ems_config,
                              defer_additive_indexes=defer_additive_indexes,
                              database_schema_version=database_schema_version)
    if start_workers:
        from ari_sofar.gateway.status_probe import (
            default_gateway_command_capability_probe)
        runtime.interactive_control.gateway_command_capability_probe = (
            default_gateway_command_capability_probe)
    @web.middleware
    async def viewer_error_capture(request, handler):
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            if exc.status >= 500:
                _record_viewer_failure(runtime, request, exc.status,
                                       f"HTTPException: {exc.reason or exc.status}")
            raise
        except Exception as exc:
            _record_viewer_failure(runtime, request, 500,
                                   f"{type(exc).__name__}: {exc}")
            raise
        if response.status >= 500:
            _record_viewer_failure(runtime, request, response.status,
                                   f"HTTP {response.status}")
        return response

    app = web.Application(middlewares=[viewer_error_capture, local_security],
                          client_max_size=16_384)
    app[RUNTIME] = runtime
    app[ACCESS_TOKEN] = access_token
    app[BIND_HOST] = bind_host

    async def security_headers_before_prepare(request, response):
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'")
    app.on_response_prepare.append(security_headers_before_prepare)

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
        runtime = request.app[RUNTIME]
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1024)
        await ws.prepare(request)
        if runtime._shutdown_started:
            await ws.close(code=WSCloseCode.GOING_AWAY,
                           message=b"Service shutting down")
            return ws
        if len(runtime._websockets) >= 32:
            await ws.close(code=WSCloseCode.TRY_AGAIN_LATER,
                           message=b"Too many WebSocket clients")
            return ws
        runtime.track_websocket(ws)
        queue = asyncio.Queue(maxsize=2)
        runtime.subscribers.add(queue)
        async def send():
            try:
                while not ws.closed:
                    event = await queue.get()
                    await ws.send_json(event)
            except (ConnectionError, RuntimeError, asyncio.CancelledError):
                pass
        sender = asyncio.create_task(send())
        progress = asyncio.create_task(runtime.control_progress.send(ws))
        try:
            async for message in ws:
                if message.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
                # The socket accepts no acquisition or physical control commands.
        finally:
            runtime.untrack_websocket(ws)
            runtime.subscribers.discard(queue)
            sender.cancel()
            progress.cancel()
            await asyncio.gather(sender, progress, return_exceptions=True)
        return ws

    async def system_log_websocket(request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=16_384)
        await ws.prepare(request)
        runtime = request.app[RUNTIME]
        if runtime._shutdown_started:
            await ws.close(code=WSCloseCode.GOING_AWAY,
                           message=b"Service shutting down")
            return ws
        if len(runtime._websockets) >= 32:
            await ws.close(code=WSCloseCode.TRY_AGAIN_LATER,
                           message=b"Too many WebSocket clients")
            return ws
        runtime.track_websocket(ws)
        if runtime.loop is None:
            runtime.loop = asyncio.get_running_loop()
            runtime._ensure_system_log_runtime()
        queue = asyncio.Queue(maxsize=256)
        runtime.system_log_subscribers.add(queue)
        async def send():
            try:
                await ws.send_json({
                    "type": "status",
                    "contract": "system_log_stream_v1",
                    "read_only": True,
                    "health": runtime.system_log.health(),
                })
                while not ws.closed:
                    message = await queue.get()
                    await ws.send_json(message)
            except (ConnectionError, RuntimeError, asyncio.CancelledError):
                pass
            except Exception:
                pass
        sender = asyncio.create_task(send())
        try:
            async for message in ws:
                if message.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
                # Read-only: clients cannot submit commands or logging records.
        finally:
            runtime.untrack_websocket(ws)
            runtime.system_log_subscribers.discard(queue)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        return ws

    app.router.add_get("/", index)
    app.router.add_get("/static/{category}/{filename}", static)
    app.router.add_get("/ws/v1/measurements", websocket)
    app.router.add_get("/ws/v1/system-log", system_log_websocket)
    register_routes(app)
    register_ems_routes(app)
    register_control_routes(app)
    register_ems_controller_routes(app)
    async def shutdown_hook(app):
        runtime.begin_shutdown()
        await runtime.close_websockets()
    app.on_shutdown.append(shutdown_hook)
    if start_workers:
        async def context(app):
            runtime.loop = asyncio.get_running_loop()
            await runtime.start()
            try:
                yield
            finally:
                await runtime.close()
        app.cleanup_ctx.append(context)
    else:
        async def context_without_workers(app):
            runtime.loop = asyncio.get_running_loop()
            runtime.configure_read_executor(runtime.loop)
            runtime._ensure_system_log_runtime()
            runtime._start_background_additive_indexes()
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
    parser.add_argument("--tls-cert", help="TLS certificate chain file (PEM) for HTTPS/WSS")
    parser.add_argument("--tls-key", help="TLS private key file (PEM) for HTTPS/WSS")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1..65535")
    if bool(args.tls_cert) != bool(args.tls_key):
        parser.error("--tls-cert and --tls-key must be provided together")
    ssl_context = None
    if args.tls_cert and args.tls_key:
        import ssl
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            ssl_context.load_cert_chain(args.tls_cert, args.tls_key)
        except OSError as exc:
            parser.error(f"cannot load TLS certificate/key: {exc}")
    local_hosts = ("127.0.0.1", "::1", "localhost")
    token = os.environ.get("ARI_SOFAR_WEB_TOKEN")
    if args.host not in local_hosts:
        if not token:
            parser.error(
                "private-network binding requires ARI_SOFAR_WEB_TOKEN (HTTP Basic password)")
        if ssl_context is None:
            parser.error(
                "non-loopback Viewer binding requires --tls-cert and --tls-key")
    config_path = Path(os.path.expandvars(args.config)).expanduser().resolve()
    from ari_sofar.config_files import (ConfigInitializationError,
                                        initialize_config_file)
    search_dirs = (config_path.parent, Path.cwd(),
                   Path(__file__).resolve().parents[3])
    try:
        initialize_config_file(config_path, default_example="config.example.toml",
                               search_dirs=search_dirs)
    except ConfigInitializationError as exc:
        print("ARI SOFAR Monitor: cannot start.", file=sys.stderr)
        print(f"  {exc}", file=sys.stderr)
        return 2
    try:
        settings = load_settings(config_path)
    except (OSError, ValueError) as exc:
        print("ARI SOFAR Monitor: cannot start.", file=sys.stderr)
        print(f"  Invalid configuration {config_path}: {exc}", file=sys.stderr)
        print("  Fix the TOML syntax/values (compare with config.example.toml); "
              "existing configuration files are never overwritten.", file=sys.stderr)
        return 2
    ems_config = None
    if args.ems_config:
        from ari_sofar.ems.config import load_ems_config
        ems_path = Path(os.path.expandvars(args.ems_config)).expanduser()
        if not ems_path.is_absolute():
            ems_path = (Path.cwd() / ems_path).resolve()
        try:
            initialize_config_file(
                ems_path, default_example="config.ems.example.toml",
                search_dirs=(ems_path.parent, *search_dirs))
        except ConfigInitializationError as exc:
            print("ARI SOFAR Monitor: EMS configuration error.", file=sys.stderr)
            print(f"  {exc}", file=sys.stderr)
            return 2
        try:
            ems_config = load_ems_config(ems_path)
        except (OSError, ValueError) as exc:
            print("ARI SOFAR Monitor: EMS configuration error.", file=sys.stderr)
            print(f"  Invalid EMS configuration {ems_path}: {exc}", file=sys.stderr)
            print("  Fix the TOML or copy config.ems.example.toml; existing "
                  "files are never overwritten.", file=sys.stderr)
            return 2
    store = Store(settings.database, defer_additive_indexes=True)
    database_schema_version = store.schema_version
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
        parser.error(
            f"no valid enabled and configured devices in {config_path}. Enable "
            "at least one [[devices]] entry with a real endpoint (for a "
            "Viewer-only installation use transport = 'shared_snapshot', "
            "address = '127.0.0.1', port = 18082 and an owner-only token_file "
            "provisioned from the Omarchy local acquisition API token).")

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
        scheme = "https" if ssl_context is not None else "http"
        print(f"ARI SOFAR Monitor v{__version__}: {scheme}://{args.host}:{args.port}/ "
              f"({len(catalogues)} independent workers, "
              f"{len(meter_catalogues)} configured passive meter sources)", flush=True)

    try:
        web.run_app(create_app(settings, catalogues, settings.database,
                               database_schema_version=database_schema_version,
                               access_token=token,
                               ems_config=ems_config,
                               bind_host=args.host,
                               metadata_catalogues=metadata_catalogues,
                               diagnostics_catalogues=diagnostics_catalogues,
                               meters=meter_registry.meters,
                               meter_catalogues=meter_catalogues,
                               meter_queries=meter_queries,
                               config_path=str(config_path),
                               defer_additive_indexes=True),
                    host=args.host, port=args.port, print=announce,
                    ssl_context=ssl_context,
                    handle_signals=True, shutdown_timeout=10.0)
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
