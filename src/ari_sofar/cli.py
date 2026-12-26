"""Command-line entry point for read-only acquisition and evidence export."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading

from . import __version__
from .acquisition import run_worker, diagnostic_session
from .decoder import decode_block
from .devices import (device_has_active_interface, get_device, load_settings,
                      resolve_config_path)
from .observability import configure_logging, get_logger
from .runtime import (load_device_catalogue as _runtime_load_catalogue,
                      transport_for_device as _runtime_transport)
from .storage import Store


def _transport(device, socket_timeout=5):
    """Compatibility wrapper around the authoritative transport registry."""
    return _runtime_transport(device, socket_timeout)


def _load_device_catalogue(settings, device, config_path):
    """Compatibility wrapper around the neutral runtime catalogue loader."""
    return _runtime_load_catalogue(settings, device, config_path)


_LOGGER = get_logger("ari_sofar.cli")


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
    serve.add_argument("--ems-config",
                       help="Optional separate EMS research configuration (disabled by default)")
    meters = commands.add_parser("meters")
    meters_commands = meters.add_subparsers(dest="meters_command", required=True)
    meter_list = meters_commands.add_parser("list")
    meter_list.add_argument("--registry")
    meter_list.add_argument("--database")
    replay = meters_commands.add_parser("replay")
    replay.add_argument("--meter", required=True)
    replay.add_argument("--capture", required=True)
    replay.add_argument("--database")
    replay.add_argument("--registry")
    replay.add_argument("--mode", default="synthetic_fixture",
                        choices=("synthetic_fixture", "offline_replay", "passive_capture"))
    replay.add_argument("--source-label", default="synthetic_fixture")
    meter_status = meters_commands.add_parser("status")
    meter_status.add_argument("--registry")
    meter_status.add_argument("--database")
    meter_frames = meters_commands.add_parser("frames")
    meter_frames.add_argument("--meter", required=True)
    meter_frames.add_argument("--session")
    meter_frames.add_argument("--database")
    meter_frames.add_argument("--registry")
    meter_frames.add_argument("--limit", type=int, default=50)
    compare_command = meters_commands.add_parser("compare")
    compare_command.add_argument("--meter", required=True)
    compare_command.add_argument("--start", required=True)
    compare_command.add_argument("--end", required=True)
    compare_command.add_argument("--tolerance", type=float, default=2.0)
    compare_command.add_argument("--database")
    compare_command.add_argument("--registry")
    retention = commands.add_parser("retention")
    retention_commands = retention.add_subparsers(dest="retention_command", required=True)
    retention_commands.add_parser("status")
    retention_plan_parser = retention_commands.add_parser("plan")
    retention_plan_parser.add_argument("--hours", type=int,
                                       help="Estimate a candidate period without writing configuration")
    retention_run = retention_commands.add_parser("run")
    retention_run.add_argument("--confirm", action="store_true")
    retention_run.add_argument("--max-batches", type=int, default=20)
    retention_run.add_argument("--batch-cycles", type=int, default=500)
    retention_run.add_argument("--batch-aux", type=int, default=250)
    retention_run.add_argument("--time-budget", type=float, default=3.0)
    ems = commands.add_parser("ems")
    ems_commands = ems.add_subparsers(dest="ems_command", required=True)
    ems_replay = ems_commands.add_parser("replay")
    ems_replay.add_argument("--ems-config", required=True)
    ems_replay.add_argument("--start", required=True)
    ems_replay.add_argument("--end", required=True)
    ems_replay.add_argument("--device", action="append")
    ems_replay.add_argument("--max-frames", type=int, default=10000)
    ems_replay.add_argument("--noise-threshold-w", type=float, default=10.0)
    ems_replay.add_argument("--annotation-file",
                            help="Optional JSON list of event annotations to persist")
    ems_status = ems_commands.add_parser("status")
    ems_status.add_argument("--ems-config", required=True)
    ems_annotate = ems_commands.add_parser("annotate")
    ems_annotate.add_argument("--ems-config", required=True)
    ems_annotate.add_argument("--device", required=True)
    ems_annotate.add_argument("--label", required=True)
    ems_annotate.add_argument("--start", required=True)
    ems_annotate.add_argument("--end", required=True)
    ems_annotate.add_argument("--notes", default="")
    export = commands.add_parser("export")
    export.add_argument("--device", required=True)
    export.add_argument("--output")
    export.add_argument("--raw", action="store_true", help="Export raw blocks rather than decoded measurements")
    export.add_argument("--calculated", action="store_true",
                        help="Export calculated/estimated quantities with source provenance")
    export.add_argument("--format", choices=("csv", "jsonl"), default="csv")
    backup_command = commands.add_parser("backup")
    backup_command.add_argument("--output", required=True,
                                help="Explicit new backup file path")
    backup_command.add_argument("--full-check", action="store_true",
                                help="Run full integrity_check on the backup")
    check_command = commands.add_parser("check-db")
    check_command.add_argument("--database",
                               help="Explicit database path (otherwise config database)")
    check_command.add_argument("--full", action="store_true",
                              help="Run full integrity_check instead of quick_check")
    check_command.add_argument("--skip-foreign-keys", action="store_true",
                              help="Skip foreign_key_check")
    restore_command = commands.add_parser("restore")
    restore_command.add_argument("--source", required=True,
                                 help="Verified backup file path")
    restore_command.add_argument("--destination", required=True,
                                 help="Explicit NEW destination database path")
    restore_command.add_argument("--quick", action="store_true",
                                 help="Use quick_check instead of full integrity_check")
    compact_command = commands.add_parser(
        "compact", aliases=["compact-db"],
        help="Operator-approved offline compaction to a NEW verified database")
    compact_command.add_argument("--source", required=True,
                                 help="Existing SQLite database path (never modified)")
    compact_command.add_argument("--output", required=True,
                                 help="Explicit NEW compacted destination path")
    compact_command.add_argument("--full-check", action="store_true",
                                 help="Run full integrity_check on the result")
    compact_command.add_argument(
        "--enable-incremental-auto-vacuum", action="store_true",
        help="Rebuild the compacted copy with auto_vacuum=INCREMENTAL")
    acceptance = commands.add_parser(
        "acceptance",
        help="WP-11/DEP-11 read-only acceptance observation and recovery validation")
    acceptance.add_argument("acceptance_args", nargs=argparse.REMAINDER)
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


def _meter_registry_path(settings, args):
    # Explicit CLI/env overrides are preserved as given (relative to CWD);
    # configuration-owned paths are already resolved by load_settings().
    if getattr(args, "registry", None):
        return Path(args.registry)
    if os.environ.get("ARI_SOFAR_METERS"):
        return Path(os.environ["ARI_SOFAR_METERS"])
    return Path(settings.meter_registry) if settings.meter_registry else None


def _meter_database_path(settings, args):
    if getattr(args, "database", None):
        return Path(args.database)
    if os.environ.get("ARI_SOFAR_METER_DB"):
        return Path(os.environ["ARI_SOFAR_METER_DB"])
    if settings.meter_database:
        return Path(settings.meter_database)
    return resolve_config_path(args.config, "ari-sofar-meters.sqlite")


def _meter_registry(settings, args):
    from .chint.registry import load_meter_registry
    return load_meter_registry(_meter_registry_path(settings, args))


def _meter_context(settings, args):
    from .chint.catalogue import load_meter_catalogue
    registry = _meter_registry(settings, args)
    meter = registry.get(args.meter)
    if meter is None:
        raise ValueError(f"Unknown meter {args.meter!r}")
    candidates = [
        resolve_config_path(args.config, f"registers/{meter.catalogue}.toml"),
        Path("registers") / f"{meter.catalogue}.toml",
    ]
    catalogue = None
    for path in dict.fromkeys(candidates):
        if path.is_file():
            candidate = load_meter_catalogue(path)
            if candidate.id == meter.catalogue:
                catalogue = candidate
                break
    if catalogue is None:
        raise ValueError(f"Meter catalogue {meter.catalogue!r} is missing")
    return meter, catalogue, _meter_database_path(settings, args)


def _meters_command(settings, args):
    from .chint.ingest import replay_file
    from .chint.read import MeterReadQueries
    from .chint.store import MeterStore
    registry = _meter_registry(settings, args)
    for label, reason in registry.invalid_meters:
        print(f"{label}: invalid meter configuration: {reason}", file=sys.stderr)
    if args.meters_command == "list":
        for meter in registry.meters:
            print(f"{meter.meter_id}\t{meter.name}\t{meter.installation_id}\t"
                  f"{meter.transport}\t{meter.catalogue}")
        if not registry.meters:
            print("No passive CHINT meter sources configured.")
        return 0
    if args.meters_command == "status":
        queries = MeterReadQueries(_meter_database_path(settings, args))
        for item in registry.meters:
            status = queries.status(item.meter_id)
            print(f"{item.meter_id}: {status['sessions']} session(s), "
                  f"{status['observations']} observation(s), {status['frames']} frame(s), "
                  f"latest {status['latest_observation_at']}, "
                  f"source {'synthetic' if status['synthetic'] else 'captured'}")
        return 0
    meter, catalogue, database = _meter_context(settings, args)
    if args.meters_command == "replay":
        store = MeterStore(database)
        try:
            result = replay_file(store, meter, catalogue, args.capture,
                                 mode=args.mode, source_label=args.source_label)
        finally:
            store.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    queries = MeterReadQueries(database)
    if args.meters_command == "frames":
        limit = max(1, min(args.limit, 1000))
        for frame in queries.frames(meter.meter_id, args.session, limit):
            print(f"{frame['frame_id']}\t{frame['observed_at']}\t{frame['direction']}\t"
                  f"{frame['raw_hex']}\t{frame['parse_status']}\t{frame['error'] or ''}")
        return 0
    if args.meters_command == "compare":
        from .chint.comparison import compare
        result = compare(database, settings.database, meter.meter_id,
                         meter.installation_id, catalogue, args.start, args.end,
                         tolerance_s=args.tolerance)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    raise ValueError("Unknown meters command")


def _ems_command(settings, args):
    from .ems.config import load_ems_config, validate_ems_devices
    from .ems.replay import run_replay
    from .ems.store import EmsResearchStore
    try:
        config = load_ems_config(args.ems_config)
    except (OSError, ValueError) as exc:
        print(f"EMS configuration error: {exc}", file=sys.stderr)
        return 2
    if args.ems_command == "status":
        existing = Path(config.database).is_file() if config.database else False
        if not existing:
            print(json.dumps({
                "enabled": config.enabled, "mode": config.effective_mode,
                "configured_mode": config.mode, "database_available": False,
                "shadow_only": True, "physical_control": False,
                "devices": {k: v.to_dict() for k, v in config.devices.items()},
            }, indent=2, sort_keys=True))
            return 0
        store = EmsResearchStore(config.database, readonly=True)
        try:
            print(json.dumps({
                "enabled": config.enabled, "mode": config.effective_mode,
                "configured_mode": config.mode, "database_available": True,
                "shadow_only": True, "physical_control": False,
                "counts": store.counts(),
                "sessions": store.sessions(10),
            }, indent=2, sort_keys=True))
        finally:
            store.close()
        return 0
    if args.ems_command == "annotate":
        validate_ems_devices(config, [d.id for d in settings.devices])
        if not config.database:
            raise ValueError("EMS research database is not configured")
        store = EmsResearchStore(config.database)
        try:
            annotation_id = store.add_annotation(
                device_id=args.device, label=args.label, start_at=args.start,
                end_at=args.end, notes=args.notes)
            print(json.dumps({"annotation_id": annotation_id,
                              "research_only": True, "shadow_only": True,
                              "physical_control": False}, indent=2, sort_keys=True))
        finally:
            store.close()
        return 0
    if args.ems_command == "replay":
        if settings.invalid_devices:
            print("Production configuration contains invalid devices; replay refused",
                  file=sys.stderr)
            return 2
        if not config.database:
            raise ValueError("EMS research database is not configured")
        annotations = None
        if args.annotation_file:
            annotations = json.loads(Path(args.annotation_file).read_text(encoding="utf-8"))
            if not isinstance(annotations, list):
                raise ValueError("annotation file must contain a JSON list")
        strategy_ids = None
        if args.device:
            device_ids = list(dict.fromkeys(args.device))
            strategy_ids = {}
            for device_id in device_ids:
                if device_id not in config.devices:
                    raise ValueError(f"Device {device_id!r} is not in EMS configuration")
                strategy_ids[device_id] = list(config.devices[device_id].strategies)
        summary = run_replay(
            settings.database, config.database, config, list(settings.devices),
            start=args.start, end=args.end, strategy_ids=strategy_ids,
            annotations=annotations, max_frames_per_device=args.max_frames,
            noise_threshold_w=args.noise_threshold_w)
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    raise ValueError("Unknown EMS command")


def _retention_command(settings, args):
    from datetime import datetime, timezone
    from .retention import (plan_retention, policy_description, read_state,
                            retention_cutoff, storage_report)
    from .storage import Store
    if args.retention_command == "status":
        report = storage_report(settings.database, settings.retention_hours,
                                read_state(settings.database),
                                devices=tuple(d.id for d in settings.devices))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    if args.retention_command == "plan" and getattr(args, "hours", None) is not None:
        from .devices import parse_retention_hours
        hours = parse_retention_hours(args.hours)
    else:
        hours = settings.retention_hours
    if hours is None:
        raise ValueError("Retention is unlimited; configure retention_hours or use --hours")
    now = datetime.now(timezone.utc)
    cutoff = retention_cutoff(now, hours)
    if args.retention_command == "plan":
        plan = plan_retention(
            settings.database, cutoff, allow_clean_closed_immutable=True)
        plan["policy"] = policy_description(hours)
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0
    if not args.confirm:
        raise ValueError("retention run requires --confirm")
    if args.max_batches <= 0:
        raise ValueError("--max-batches must be positive")
    store = Store(settings.database)
    try:
        counts = store.cleanup_expired(
            cutoff, batch_cycles=max(1, args.batch_cycles),
            batch_aux=max(1, args.batch_aux), max_batches=args.max_batches,
            time_budget_s=max(0.1, args.time_budget))
        print(json.dumps(counts, indent=2, sort_keys=True))
        return 0 if not counts.get("error") else 2
    finally:
        store.close()


def _backup_command(args):
    import json
    from .backup import check_database, compact_database, create_backup
    try:
        if args.command in ("compact", "compact-db"):
            report = compact_database(
                args.source, args.output,
                full_check=args.full_check,
                enable_incremental_auto_vacuum=args.enable_incremental_auto_vacuum)
            _LOGGER.info("event=compaction_verified destination=%s schema=%s",
                         args.output, report.get("schema_version"))
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        if args.command == "restore":
            from .backup import restore_backup
            report = restore_backup(args.source, args.destination,
                                    full_check=not args.quick)
            _LOGGER.info("event=restore_verified destination=%s",
                         args.destination)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        if getattr(args, "database", None):
            database = Path(args.database).expanduser()
        else:
            database = Path(load_settings(args.config).database)
        if args.command == "backup":
            report = create_backup(database, args.output,
                                   full_check=args.full_check)
            _LOGGER.info("event=backup_created destination=%s schema=%s",
                         args.output, report.get("schema_version"))
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        report = check_database(
            database, full=args.full,
            foreign_keys=not args.skip_foreign_keys)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report.get("ok") else 2
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"ari-sofar: {exc}", file=sys.stderr)
        return 2


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "serve":
        from .web.application import main as serve_main
        command = ["--config", args.config, "--host", args.host, "--port", str(args.port)]
        if getattr(args, "ems_config", None):
            command.extend(["--ems-config", args.ems_config])
        return serve_main(command)
    if args.command == "acceptance":
        from .acceptance import main as acceptance_main
        return acceptance_main(args.acceptance_args)
    configure_logging()
    if args.command in ("backup", "check-db", "restore", "compact", "compact-db"):
        return _backup_command(args)
    store = None
    try:
        settings = load_settings(args.config)
        if settings.invalid_devices:
            for name, reason in settings.invalid_devices:
                print(f"{name}: invalid device configuration: {reason}", file=sys.stderr)
        if args.command == "ems":
            return _ems_command(settings, args)
        if args.command == "meters":
            return _meters_command(settings, args)
        if args.command == "retention":
            return _retention_command(settings, args)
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
            if not device_has_active_interface(device):
                raise ValueError(f"{device.id} has no active communication interface")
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
            if args.raw and args.calculated:
                raise ValueError("Choose --raw or --calculated, not both")
            if args.format not in ("csv", "jsonl"):
                raise ValueError("Unsupported export format")
            if not args.raw and not args.calculated and args.format != "csv":
                raise ValueError("Decoded measurement export currently supports CSV only")

            def write_export(destination):
                if args.raw:
                    if args.format == "jsonl":
                        store.export_raw_jsonl(args.device, destination)
                    else:
                        store.export_raw_csv(args.device, destination)
                elif args.calculated:
                    if args.format == "jsonl":
                        store.export_calculated_jsonl(args.device, destination)
                    else:
                        store.export_calculated_csv(args.device, destination)
                else:
                    store.export_csv(args.device, destination)

            if not args.output:
                write_export(sys.stdout)
                return 0
            target = Path(args.output)
            parent = target.parent if str(target.parent) else Path(".")
            # Validate and serialize to a same-directory temporary file so a
            # failed/invalid export never truncates or leaves partial evidence
            # at the requested destination; replace atomically on success.
            fd, temporary = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".tmp", dir=str(parent))
            os.close(fd)
            try:
                with open(temporary, "w", newline="", encoding="utf-8") as output:
                    write_export(output)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, target)
            except BaseException:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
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
            if args.device and not device_has_active_interface(
                    get_device(settings, args.device)):
                raise ValueError(f"{args.device} has no active communication interface")
            selected = ([get_device(settings, args.device)] if args.device else
                        [d for d in settings.devices
                         if d.enabled and device_has_active_interface(d)]
                        if args.all or not args.device else [])
            if not selected:
                raise ValueError("Select --device or --all; --all uses enabled devices "
                                 "with an active communication interface")
            count = 1 if args.once else args.cycles
            prepared = []
            errors = []
            for device in selected:
                try:
                    if not device.address or device.address == "SET_LOCALLY":
                        raise ValueError(
                            f"Set a reachable logger address or serial device path "
                            f"for {device.id} in {args.config}")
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
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
        print(f"ari-sofar: {exc}", file=sys.stderr)
        return 2
    finally:
        if store is not None:
            store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
