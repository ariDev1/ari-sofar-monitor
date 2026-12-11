"""Explicit bounded, read-only research run. Never initiated from a browser.

Requires operator confirmation that no other workstation owns either logger.
Always obtains local service ownership before any physical connection.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ari_sofar.acquisition import _serialized_channel
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.auxiliary_probe import bounded_investigation
from ari_sofar.cli import _load_device_catalogue, _transport
from ari_sofar.devices import load_settings
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership


def main():
    parser = argparse.ArgumentParser(description="Bounded FC03-only auxiliary research")
    parser.add_argument("--config", required=True)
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
                               "registers/sofar_g3_aux_122_candidate3.toml")

    def run(device):
        store = Store(settings.database)
        with _serialized_channel(device):
            transport = _transport(device)
        try:
            sid, observations = bounded_investigation(
                device, transport, electrical[device.id], auxiliary, store)
            cycles = store.db.execute("SELECT COUNT(*),SUM(overrun) FROM cycles "
                                      "WHERE device_id=? AND started_at >= "
                                      "(SELECT started_at FROM auxiliary_snapshots "
                                      "WHERE snapshot_id=?)", (device.id, sid)).fetchone()
            return device.id, sid, observations, cycles
        finally:
            try:
                with _serialized_channel(device):
                    transport.disconnect()
            finally:
                store.close()

    with ServiceOwnership(devices):
        # A schema migration is a single-writer operation. Complete it before
        # independent worker threads open their SQLite connections.
        migrated = Store(settings.database)
        migrated.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, device) for device in devices]
            for future in futures:
                device_id, sid, observations, cycles = future.result()
                print(device_id, "snapshot", sid, "cycles/overruns", cycles,
                      "auxiliary outcomes", observations, flush=True)


if __name__ == "__main__":
    main()
