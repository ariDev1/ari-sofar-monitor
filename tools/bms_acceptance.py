"""Explicit bounded, read-only BMS discovery run through the production path.

Requires operator confirmation that no other workstation owns either logger and
that a short interruption of the local service is acceptable. Uses the same
per-device electrical worker, one reviewed FC03 request per completed cycle,
mask gating and the normal auxiliary evidence tables. No selector or write.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

from ari_sofar.acquisition import run_worker
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.cli import _load_device_catalogue, _transport
from ari_sofar.devices import load_settings
from ari_sofar.metadata_discovery import MetadataDiscovery
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership


def main():
    parser = argparse.ArgumentParser(description="Bounded FC03-only BMS discovery")
    parser.add_argument("--config", required=True)
    parser.add_argument("--cycles", type=int, default=30,
                        help="electrical cycles to run; 23 metadata positions need slack")
    parser.add_argument("--confirm-exclusive-ownership", action="store_true", required=True)
    args = parser.parse_args()
    if not args.confirm_exclusive_ownership:
        parser.error("Operator must confirm no other workstation owns either logger")
    settings = load_settings(args.config)
    devices = [d for d in settings.devices if d.enabled and d.address != "SET_LOCALLY"]
    if len(devices) != 2 or settings.invalid_devices:
        parser.error("Expected two valid, independent configured devices")
    electrical = {d.id: _load_device_catalogue(settings, d, args.config) for d in devices}
    auxiliary = load_auxiliary(Path(__file__).parents[1] /
                               "registers/sofar_g3_aux_122_candidate4.toml")

    def run(device):
        store = Store(settings.database)
        job = MetadataDiscovery(auxiliary, device.metadata_interval_s, include_bms=True)
        stop = threading.Event()
        overruns = []
        def report(cycle, blocks, overrun, **errors):
            overruns.append(bool(overrun))
            if errors:
                print(device.id, "worker note", errors, flush=True)
        try:
            run_worker(device, _transport, electrical[device.id], store,
                       cycles=args.cycles, stop_event=stop, report=report,
                       metadata_job=job)
            row = store.db.execute(
                "SELECT snapshot_id,discovery_status FROM auxiliary_snapshots "
                "WHERE device_id=? ORDER BY started_at DESC LIMIT 1",
                (device.id,)).fetchone()
            blocks = []
            if row:
                blocks = store.db.execute(
                    "SELECT parameter_id,outcome FROM auxiliary_blocks "
                    "WHERE snapshot_id=? ORDER BY block_id", (row[0],)).fetchall()
            return device.id, row, blocks, sum(overruns), len(overruns)
        finally:
            store.close()

    with ServiceOwnership(devices):
        migrated = Store(settings.database)
        migrated.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, device) for device in devices]
            for future in futures:
                device_id, row, blocks, overrun_count, cycles = future.result()
                print(device_id, "snapshot", row, "cycles/overruns",
                      f"{cycles}/{overrun_count}", "outcomes", blocks, flush=True)


if __name__ == "__main__":
    main()
