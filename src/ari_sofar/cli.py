"""Command-line entry point for read-only acquisition and evidence export."""
import argparse
import os
from pathlib import Path
import sys
import threading

from . import __version__
from .acquisition import run_worker, diagnostic_session
from .catalogue import load_catalogue
from .decoder import decode_block
from .devices import get_device, load_settings
from .storage import Store
from .transport.solarman_v5 import SolarmanV5Transport


def _transport(device, socket_timeout=5):
    if device.transport != "solarman_v5":
        raise ValueError(f"Unsupported transport: {device.transport}")
    if device.address == "SET_LOCALLY":
        raise ValueError(f"Set a reachable logger address for {device.id} in your local config.toml")
    return SolarmanV5Transport(device.address, device.logger_serial, device.port,
                               device.slave_id, socket_timeout=socket_timeout)


def _load_device_catalogue(settings, device, config_path):
    candidates = [
        Path(config_path).parent / "registers" / f"{device.catalogue}.toml",
        Path("registers") / f"{device.catalogue}.toml",
    ]
    if settings.catalogue_path:
        candidates.extend((Path(config_path).parent / settings.catalogue_path,
                           Path(settings.catalogue_path)))
    catalogue = None
    for path in dict.fromkeys(candidates):
        if path.exists():
            candidate = load_catalogue(path)
            if candidate.id == device.catalogue:
                catalogue = candidate
                break
    if catalogue is None:
        raise ValueError(f"{device.id}: catalogue {device.catalogue!r} is missing or has a different identity")
    compatible, status = catalogue.compatibility(device.model, device.firmware)
    if not compatible:
        raise ValueError(f"{device.id}: {status}")
    return catalogue


def parser():
    root = argparse.ArgumentParser(prog="ari-sofar")
    root.add_argument("--version", action="version", version=__version__)
    root.add_argument("--config", default=os.environ.get("ARI_SOFAR_CONFIG", "config.toml"))
    commands = root.add_subparsers(dest="command", required=True)
    devices = commands.add_parser("devices").add_subparsers(dest="devices_command", required=True)
    devices.add_parser("list")
    test = devices.add_parser("test")
    test.add_argument("--device", required=True)
    registers = commands.add_parser("registers").add_subparsers(dest="registers_command", required=True)
    registers.add_parser("list")
    acquire = commands.add_parser("acquire")
    acquire.add_argument("--device")
    acquire.add_argument("--all", action="store_true")
    acquire.add_argument("--once", action="store_true")
    acquire.add_argument("--cycles", type=int)
    acquire.add_argument("--raw", action="store_true")
    commands.add_parser("status")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8788)
    export = commands.add_parser("export")
    export.add_argument("--device", required=True)
    export.add_argument("--output")
    export.add_argument("--raw", action="store_true", help="Export raw blocks rather than decoded measurements")
    export.add_argument("--format", choices=("csv", "jsonl"), default="csv")
    return root


def _display_number(value):
    return format(value, ".12g")


def _print_cycle(device, catalogue, cycle_id, blocks, overrun, raw=False, **errors):
    if cycle_id:
        print(f"{device.id} cycle {cycle_id}" + (" [overrun]" if overrun else ""))
    for block in blocks:
        if block.outcome != "success":
            print(f"  {block.name}: COMMUNICATION ERROR: {block.error}")
            continue
        print(f"  {block.name} ({block.latency_ms:.1f} ms)")
        if block.decoding_outcome == "error":
            print(f"    DECODING ERROR: {block.decoding_error}")
        else:
            try:
                for value in decode_block(catalogue, block.address, block.raw or ()):
                    print(f"    {value.measurement_id}: {_display_number(value.value)} {value.unit} "
                          f"[{value.semantic_status}]")
            except Exception as exc:
                print(f"    DECODING ERROR: {type(exc).__name__}: {exc}")
        if block.storage_outcome == "error":
            print(f"    STORAGE ERROR: {block.storage_error}")
        if raw:
            print(f"    raw @0x{block.address:04X}: {list(block.raw or ())}")
    for key, error in errors.items():
        print(f"{device.id}: {key.replace('_', ' ')}: {error}", file=sys.stderr)


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "serve":
        from .web.application import main as serve_main
        return serve_main(["--config", args.config, "--host", args.host, "--port", str(args.port)])
    store = None
    try:
        settings = load_settings(args.config)
        if settings.invalid_devices:
            for name, reason in settings.invalid_devices:
                print(f"{name}: invalid device configuration: {reason}", file=sys.stderr)
        if args.command == "devices":
            if args.devices_command == "list":
                for d in settings.devices:
                    try:
                        catalogue = _load_device_catalogue(settings, d, args.config)
                        _, validation = catalogue.compatibility(d.model, d.firmware)
                        catalogue_label = f"{catalogue.id}@{catalogue.version} [{validation}]"
                    except (OSError, ValueError, KeyError, RuntimeError) as exc:
                        catalogue_label = f"INVALID [{exc}]"
                    print(f"{d.id}\t{d.name}\t{'enabled' if d.enabled else 'disabled'}\t"
                          f"{d.address}\t{catalogue_label}")
                return 0
            device = get_device(settings, args.device)
            if not device.enabled:
                raise ValueError(f"{device.id} is disabled")
            catalogue = _load_device_catalogue(settings, device, args.config)
            from .web.ownership import ServiceOwnership
            with ServiceOwnership([device]):
                values = diagnostic_session(device, _transport)
            print(f"{device.id}: function 03 read 0x0404 returned {values}; "
                  "operating-state semantics are provisional")
            return 0
        if args.command == "registers":
            selected = settings.devices[0] if settings.devices else None
            if not selected:
                raise ValueError("No device is configured to select a catalogue")
            catalogue = _load_device_catalogue(settings, selected, args.config)
            for d in catalogue.definitions:
                print(f"0x{d.address:04X}\t{d.id}\t{d.data_type} x{d.count}\t"
                      f"{d.scale} {d.unit}\t{d.semantic_status}\t{d.sign_status}")
            print(f"{len(catalogue.definitions)} definitions; catalogue {catalogue.id} {catalogue.version}")
            return 0
        store = Store(settings.database)
        if args.command == "status":
            rows = store.status()
            seen = set()
            for row in rows:
                seen.add(row[0])
                print(f"{row[0]}: {row[1]} cycles; last started {row[2]}")
                details = store.freshness_details(row[0])
                print(f"  last successful acquisition: {details['last_success_at']}")
                print(f"  last communication failure: {details['last_communication_failure']}")
                print(f"  semantically uncertain measurements: {len(details['semantic_uncertainty'])}")
                for block, state in details["blocks"].items():
                    print(f"  {block}: {state}")
            for device in settings.devices:
                if device.id not in seen:
                    print(f"{device.id}: no acquisition history")
            issues = store.provenance_issues()
            if issues:
                print(f"Historical provenance audit: {len(issues)} unresolved or repaired links")
            if not rows:
                print("No acquisition cycles stored.")
            return 0
        if args.command == "export":
            output = open(args.output, "w", newline="", encoding="utf-8") if args.output else sys.stdout
            try:
                if args.raw:
                    if args.format == "jsonl":
                        store.export_raw_jsonl(args.device, output)
                    else:
                        store.export_raw_csv(args.device, output)
                else:
                    if args.format != "csv":
                        raise ValueError("Decoded measurement export currently supports CSV only")
                    store.export_csv(args.device, output)
            finally:
                if args.output:
                    output.close()
            return 0
        if args.command == "acquire":
            if args.cycles is not None and args.cycles <= 0:
                raise ValueError("--cycles must be positive")
            if args.device and args.all:
                raise ValueError("Choose --device or --all, not both")
            if args.once and args.cycles is not None:
                raise ValueError("Choose --once or --cycles, not both")
            if args.device and not get_device(settings, args.device).enabled:
                raise ValueError(f"{args.device} is disabled")
            selected = ([get_device(settings, args.device)] if args.device else
                        [d for d in settings.devices if d.enabled] if args.all or not args.device else [])
            if not selected:
                raise ValueError("Select --device or --all; --all uses enabled devices only")
            count = 1 if args.once else args.cycles
            prepared = []
            errors = []
            for device in selected:
                try:
                    if not device.address or device.address == "SET_LOCALLY":
                        raise ValueError(f"Set a reachable logger address for {device.id} in {args.config}")
                    prepared.append((device, _load_device_catalogue(settings, device, args.config)))
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    errors.append(exc)
                    print(f"{device.id}: configuration error: {exc}", file=sys.stderr)
            if not prepared:
                return 2
            stop = threading.Event()
            threads = []
            had_errors = [bool(errors) or bool(settings.invalid_devices)]
            def execute(device, catalogue, worker_store):
                def report(cycle, blocks, overrun, **kw):
                    _print_cycle(device, catalogue, cycle, blocks, overrun, args.raw, **kw)
                    if kw or any(b.outcome != "success" or b.decoding_outcome == "error"
                                 or b.storage_outcome == "error" for b in blocks):
                        had_errors[0] = True
                try:
                    run_worker(device, _transport, catalogue, worker_store, count, stop, report)
                except Exception as exc:
                    had_errors[0] = True
                    print(f"{device.id}: acquisition/storage error: {type(exc).__name__}: {exc}",
                          file=sys.stderr)
            from .web.ownership import ServiceOwnership
            with ServiceOwnership([device for device, _ in prepared]):
                try:
                    for device, catalogue in prepared:
                        # Independent connections may safely share one WAL SQLite database.
                        worker_store = Store(settings.database)
                        thread = threading.Thread(target=execute,
                            args=(device, catalogue, worker_store), name=f"acquire-{device.id}")
                        threads.append((thread, worker_store))
                        thread.start()
                    try:
                        for thread, _ in threads:
                            thread.join()
                    except KeyboardInterrupt:
                        stop.set()
                        for thread, _ in threads:
                            thread.join()
                        print("Graceful shutdown requested.", file=sys.stderr)
                        return 130
                finally:
                    stop.set()
                    for thread, worker_store in threads:
                        if thread.is_alive():
                            thread.join()
                        worker_store.close()
            return 2 if had_errors[0] else 0
    except KeyboardInterrupt:
        print("Acquisition stopped.", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"ari-sofar: {exc}", file=sys.stderr)
        return 2
    finally:
        if store is not None:
            store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
