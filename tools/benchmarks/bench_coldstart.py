"""Process-start/reopened-connection observation versus warm repeated queries.

This does NOT clear the operating-system page cache and does not claim to be a
cold-OS-cache measurement. It records the first query in a fresh Python process
with a new read-only SQLite connection, then subsequent warm repeats.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from ari_sofar.web.queries import EvidenceQueries  # noqa: E402

REFERENCE = datetime.fromisoformat("2026-12-16T12:00:00+00:00")


def measure(fn, repeats=5):
    first_started = time.perf_counter()
    fn()
    first_ms = (time.perf_counter() - first_started) * 1000
    values = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        values.append((time.perf_counter() - started) * 1000)
    values.sort()
    return {
        "first_process_query_ms": round(first_ms, 3),
        "warm_median_ms": round(statistics.median(values), 3),
        "warm_repeats": repeats,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--device", default="dev0")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    end = (REFERENCE + timedelta(seconds=1)).isoformat()
    start2 = (REFERENCE - timedelta(minutes=2)).isoformat()
    start60 = (REFERENCE - timedelta(minutes=60)).isoformat()
    queries = EvidenceQueries(args.database)
    result = {
        "database": str(Path(args.database).resolve()),
        "device": args.device,
        "note": ("Fresh process + new read-only connection observation; OS page "
                 "cache is warm and was not dropped. Not a cold-OS-cache claim."),
        "latest_internal": measure(lambda: queries.latest_internal(args.device)),
        "diagnostics": measure(lambda: queries.diagnostics(args.device)),
        "calculated_2min": measure(lambda: queries.calculated_series(
            args.device, "inverter_calculated_pf_l1", start2, end, 1200,
            catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0")),
        "energy_60min": measure(lambda: queries.energy(
            args.device, "inverter_active_power_l1", start60, end, 2.0)),
    }
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
