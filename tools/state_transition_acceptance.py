"""Bounded opt-in one-second state+electrical acceptance; no settings writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ari_sofar.acquisition import run_worker
from ari_sofar.catalogue import load_catalogue
from ari_sofar.cli import _transport
from ari_sofar.devices import load_settings
from ari_sofar.storage import Store
from ari_sofar.web.ownership import ServiceOwnership


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--confirm-exclusive-ownership", action="store_true", required=True)
    args = parser.parse_args()
    if not args.confirm_exclusive_ownership or not 1 <= args.cycles <= 60:
        parser.error("Confirm exclusive ownership and choose 1..60 cycles")
    settings = load_settings(args.config)
    devices = [d for d in settings.devices if d.enabled and d.address != "SET_LOCALLY"]
    if len(devices) != 2 or settings.invalid_devices:
        parser.error("Expected two independent valid devices")
    new = load_catalogue(Path(__file__).parents[1] /
                         "registers/sofar_hyd_g3_v03.toml")

    def run(device):
        counts = {"cycles": 0, "overruns": 0, "success": 0, "failed": 0,
                  "state_reads": 0, "state_errors": 0, "max_cycle_ms": 0}
        store = Store(settings.database)
        def report(cycle, blocks, overrun, **errors):
            if cycle:
                counts["cycles"] += 1
                counts["overruns"] += int(overrun)
                counts["success"] += sum(b.outcome == "success" for b in blocks)
                counts["failed"] += sum(b.outcome != "success" for b in blocks)
                counts["state_reads"] += sum(b.name == "state" and b.outcome == "success"
                                             for b in blocks)
                counts["state_errors"] += sum(b.name == "state" and b.outcome != "success"
                                              for b in blocks)
            if errors:
                counts["failed"] += 1
        try:
            run_worker(device, _transport, new, store, cycles=args.cycles, report=report)
            return device.id, counts
        finally:
            store.close()

    with ServiceOwnership(devices):
        migration = Store(settings.database)
        migration.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            for result in pool.map(run, devices):
                print(result, flush=True)


if __name__ == "__main__":
    main()
