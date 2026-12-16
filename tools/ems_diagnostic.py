"""Bounded, read-only external-control / Passive Mode diagnostic tool.

The operator must explicitly confirm exclusive logger ownership. The tool
acquires local ServiceOwnership before opening any transport or database and
never writes a register. It uses a separate diagnostic SQLite database by
default, refuses the operational database, imports the existing transport
registry (solarman_v5, modbus_rtu or remote_rtu) and is not imported by the
production service or UI.
"""
import argparse
from pathlib import Path
import json
import sys
import time

from ari_sofar.acquisition import _serialized_channel
from ari_sofar.cli import _transport
from ari_sofar.devices import load_settings
from ari_sofar.ems_research import (
    DEFAULT_MIN_REQUEST_INTERVAL_S, EMS_CATALOGUE, EMS_CATALOGUE_ID,
    EMS_CATALOGUE_VERSION, EMS_DECODER_VERSION, EmsAllowlistTransport,
    MIN_CONSERVATIVE_REQUEST_INTERVAL_S, authorized_request_pairs,
    load_ems_catalogue, outcome_counts, request_plan_document,
    run_ems_diagnostic)
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership, ServiceOwnershipError

ROOT = Path(__file__).parents[1]
DEFAULT_DATABASE = Path("/tmp/opencode/ari-sofar-ems-diagnostic.sqlite")


def run_diagnostic(settings, catalogue, devices, transport_factory, *,
                   database, min_request_interval_s=DEFAULT_MIN_REQUEST_INTERVAL_S,
                   clock=time.monotonic, sleeper=time.sleep):
    """Run the fixed read-only EMS plan under exclusive local ownership."""
    results = []
    with ServiceOwnership(devices):
        store = Store(database)
        try:
            for device in devices:
                with _serialized_channel(device):
                    transport = transport_factory(device)
                try:
                    guarded = EmsAllowlistTransport(
                        transport, authorized_request_pairs())
                    snapshot_id, ledger = run_ems_diagnostic(
                        device, guarded, store, catalogue,
                        clock=clock, sleeper=sleeper,
                        min_request_interval_s=min_request_interval_s)
                finally:
                    try:
                        with _serialized_channel(device):
                            transport.disconnect()
                    except Exception:
                        pass
                results.append({
                    "device_id": device.id,
                    "snapshot_id": snapshot_id,
                    "outcome_counts": outcome_counts(ledger),
                    "ledger": ledger,
                })
        finally:
            store.close()
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=("Bounded FC03-only read-only external-control / "
                     "Passive Mode research diagnostic"))
    parser.add_argument("--config",
                        help="Monitor configuration file (not needed with --plan-only)")
    parser.add_argument("--confirm-exclusive-ownership", action="store_true")
    parser.add_argument("--database", default=str(DEFAULT_DATABASE),
                        help="Separate private evidence database; never the operational DB")
    parser.add_argument("--ledger",
                        help="Optional private JSON file for the complete request ledger")
    parser.add_argument("--catalogue", default=str(ROOT / EMS_CATALOGUE))
    parser.add_argument("--device", action="append",
                        help="Optional device id filter; repeatable")
    parser.add_argument("--min-request-interval-s",
                        type=float, default=DEFAULT_MIN_REQUEST_INTERVAL_S)
    parser.add_argument("--plan-only", action="store_true",
                        help="Print the fixed read-only plan without hardware access")
    args = parser.parse_args(argv)
    if args.plan_only:
        print(json.dumps(request_plan_document(), indent=2, sort_keys=True))
        return 0
    if not args.config:
        parser.error("--config is required unless --plan-only is used")
    if not args.confirm_exclusive_ownership:
        parser.error("Operator must confirm exclusive logger ownership and the bounded read-only scope")
    if (not isinstance(args.min_request_interval_s, (int, float)) or
            args.min_request_interval_s < MIN_CONSERVATIVE_REQUEST_INTERVAL_S):
        parser.error("--min-request-interval-s must be at least "
                     f"{MIN_CONSERVATIVE_REQUEST_INTERVAL_S}")
    try:
        catalogue = load_ems_catalogue(args.catalogue)
    except (OSError, ValueError) as exc:
        print(f"EMS diagnostic: catalogue error: {exc}", file=sys.stderr)
        return 2
    settings = load_settings(args.config)
    if settings.invalid_devices:
        print("EMS diagnostic: invalid device configuration; no request made",
              file=sys.stderr)
        return 2
    if Path(args.database).resolve() == Path(settings.database).resolve():
        print("EMS diagnostic: refusing to write diagnostic evidence into the "
              "operational database; choose a separate --database path",
              file=sys.stderr)
        return 2
    devices = [d for d in settings.devices
               if d.enabled and d.address and d.address != "SET_LOCALLY"
               and d.active_interface != "none"
               and (not args.device or d.id in args.device)]
    if not devices:
        print("EMS diagnostic: no enabled configured device; no request made",
              file=sys.stderr)
        return 2

    def transport_factory(device):
        return _transport(device)

    try:
        results = run_diagnostic(
            settings, catalogue, devices, transport_factory,
            database=args.database,
            min_request_interval_s=args.min_request_interval_s)
    except ServiceOwnershipError as exc:
        print("EMS diagnostic: cannot start.", file=sys.stderr)
        print(f"  {exc}", file=sys.stderr)
        print("  No physical request was issued and no database row was written. "
              "The running acquisition service remains the sole owner.",
              file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"EMS diagnostic failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1

    document = {
        "research_only": True,
        "function_code": 3,
        "writes_permitted": 0,
        "application_write_permission": False,
        "catalogue": EMS_CATALOGUE_ID,
        "catalogue_version": EMS_CATALOGUE_VERSION,
        "decoder_version": EMS_DECODER_VERSION,
        "min_request_interval_s": args.min_request_interval_s,
        "devices": results,
    }
    if args.ledger:
        Path(args.ledger).write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
    for item in results:
        print(f"{item['device_id']} snapshot {item['snapshot_id']} "
              f"outcomes {item['outcome_counts']}", flush=True)
    if not args.ledger:
        print(json.dumps(document, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
