"""Explicit bounded, read-only BMS/battery discovery run.

Requires operator confirmation that no other workstation owns either logger and
that a short interruption of the local service is acceptable. Uses the same
per-device electrical worker and one reviewed FC03 request per completed cycle.
No selector, no write. The topology phase reads the served pack before and
after its values, without changing the selection.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

from ari_sofar.acquisition import _serialized_channel, run_worker
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.auxiliary_probe import TOPOLOGY_READS, bounded_investigation
from ari_sofar.cli import _load_device_catalogue, _transport
from ari_sofar.devices import load_settings
from ari_sofar.metadata_discovery import MetadataDiscovery
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership


def main():
    parser = argparse.ArgumentParser(description="Bounded FC03-only BMS discovery")
    parser.add_argument("--config", required=True)
    parser.add_argument("--cycles", type=int, default=50,
                        help="electrical cycles for the metadata phase (35 positions)")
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
        try:
            # Phase 1: served-pack topology, same channel, one request per cycle.
            transport = _transport(device)
            try:
                topology_sid, topology = bounded_investigation(
                    device, transport, electrical[device.id], auxiliary, store,
                    ids=TOPOLOGY_READS)
            finally:
                try:
                    with _serialized_channel(device):
                        transport.disconnect()
                except Exception:
                    pass
            # Phase 2: production metadata sequence (identity, BMS, config, counters).
            job = MetadataDiscovery(auxiliary, device.metadata_interval_s, include_bms=True)
            stop = threading.Event()
            overruns = []

            def report(cycle, blocks, overrun, **errors):
                overruns.append(bool(overrun))
                if errors:
                    print(device.id, "worker note", errors, flush=True)

            run_worker(device, _transport, electrical[device.id], store,
                       cycles=args.cycles, stop_event=stop, report=report,
                       metadata_job=job)
            row = store.db.execute(
                "SELECT snapshot_id,discovery_status FROM auxiliary_snapshots "
                "WHERE device_id=? AND kind='device_metadata' "
                "ORDER BY started_at DESC LIMIT 1", (device.id,)).fetchone()
            blocks = []
            if row:
                blocks = store.db.execute(
                    "SELECT parameter_id,outcome FROM auxiliary_blocks "
                    "WHERE snapshot_id=? ORDER BY block_id", (row[0],)).fetchall()
            return (device.id, topology_sid, topology, row, blocks,
                    sum(overruns), len(overruns))
        finally:
            store.close()

    with ServiceOwnership(devices):
        migrated = Store(settings.database)
        migrated.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, device) for device in devices]
            for future in futures:
                (device_id, topology_sid, topology, row, blocks,
                 overrun_count, cycles) = future.result()
                print(device_id, "topology", topology_sid, topology, flush=True)
                print(device_id, "metadata", row, "cycles/overruns",
                      f"{cycles}/{overrun_count}", "outcomes", blocks, flush=True)


if __name__ == "__main__":
    main()
