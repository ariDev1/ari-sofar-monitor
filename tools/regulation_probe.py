"""Bounded, read-only targeted regulation-register research probe.

The operator must explicitly authorize the narrow FC03 scope and confirm that
the operational service is not the active logger owner. This tool acquires
local ServiceOwnership before opening any transport or database connection and
never writes a register. It is not imported by the production service and does
not create a recurring schedule.
"""
import argparse
from pathlib import Path
import json
import sys

from ari_sofar.acquisition import _serialized_channel
from ari_sofar.cli import _transport
from ari_sofar.devices import load_settings
from ari_sofar.regulation_research import (
    PLAN_NAMES, ProbeAllowlistTransport, RESEARCH_CATALOGUE,
    authorized_request_pairs, load_research_catalogue, run_device_probe,
    validate_research_catalogue)
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership, ServiceOwnershipError

ROOT = Path(__file__).parents[1]


def _selected_plans(value):
    if value == "all":
        return PLAN_NAMES
    selected = tuple(part.strip() for part in value.split(",") if part.strip())
    if not selected or any(plan not in PLAN_NAMES for plan in selected):
        raise ValueError(f"Unknown plan; choose all or a comma list from {PLAN_NAMES}")
    if len(set(selected)) != len(selected):
        raise ValueError("Duplicate plan selected")
    return selected


def run_probe(settings, catalogue, devices, plans, transport_factory):
    """Run bounded targeted research under exclusive local service ownership."""
    results = []
    with ServiceOwnership(devices):
        store = Store(settings.database)
        try:
            for device in devices:
                with _serialized_channel(device):
                    transport = transport_factory(device)
                try:
                    guarded = ProbeAllowlistTransport(
                        transport, authorized_request_pairs(plans))
                    snapshot_id, ledger = run_device_probe(
                        device, guarded, store, catalogue, plans=plans)
                finally:
                    try:
                        with _serialized_channel(device):
                            transport.disconnect()
                    except Exception:
                        pass
                results.append({
                    "device_id": device.id,
                    "snapshot_id": snapshot_id,
                    "ledger": ledger,
                })
        finally:
            store.close()
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Bounded FC03-only targeted regulation-register research")
    parser.add_argument("--config", required=True)
    parser.add_argument("--confirm-exclusive-ownership", action="store_true")
    parser.add_argument("--plans", default="all",
                        help="all or comma list: " + ", ".join(PLAN_NAMES))
    parser.add_argument("--ledger",
                        help="Optional private JSON file for the complete request ledger")
    parser.add_argument("--catalogue", default=str(ROOT / RESEARCH_CATALOGUE))
    args = parser.parse_args(argv)
    if not args.confirm_exclusive_ownership:
        parser.error("Operator must confirm exclusive logger ownership and the bounded scope")
    try:
        plans = _selected_plans(args.plans)
    except ValueError as exc:
        parser.error(str(exc))
    settings = load_settings(args.config)
    if settings.invalid_devices:
        print("Regulation research probe: invalid device configuration; no request made",
              file=sys.stderr)
        return 2
    devices = [d for d in settings.devices
               if d.enabled and d.address and d.address != "SET_LOCALLY"]
    if not devices:
        print("Regulation research probe: no enabled configured device; no request made",
              file=sys.stderr)
        return 2
    try:
        catalogue = load_research_catalogue(args.catalogue)
        validate_research_catalogue(catalogue)
    except (OSError, ValueError) as exc:
        print(f"Regulation research probe: catalogue error: {exc}", file=sys.stderr)
        return 2

    def transport_factory(device):
        return _transport(device)

    try:
        results = run_probe(settings, catalogue, devices, plans, transport_factory)
    except ServiceOwnershipError as exc:
        print("Regulation research probe: cannot start.", file=sys.stderr)
        print(f"  {exc}", file=sys.stderr)
        print("  No physical request was issued and no database row was written. "
              "The running acquisition service remains the sole owner.", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Regulation research probe failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1

    document = {
        "research_only": True,
        "function_code": 3,
        "plans": list(plans),
        "devices": results,
    }
    if args.ledger:
        Path(args.ledger).write_text(json.dumps(document, indent=2, sort_keys=True) + "\n",
                                     encoding="utf-8")
    for item in results:
        outcomes = {}
        for entry in item["ledger"]:
            outcomes[entry["outcome"]] = outcomes.get(entry["outcome"], 0) + 1
        print(f"{item['device_id']} snapshot {item['snapshot_id']} outcomes {outcomes}",
              flush=True)
    if not args.ledger:
        print(json.dumps(document, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
