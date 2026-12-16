"""Measure full vs compact live/calculated payloads and serialization cost.

Runs only against an isolated synthetic SQLite database (read-only) using the
candidate query projection; no HTTP server, workers, production DB or physical
device is used. Writes machine-readable JSON.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ari_sofar.web.queries import (EvidenceQueries, compact_latest_response)  # noqa: E402

BENCH_REFERENCE = "2026-12-16T12:00:00+00:00"


def measure(fn, repeats=7):
    durations = []
    serial = []
    result = None
    for _ in range(repeats):
        t0 = time.perf_counter()
        result = fn()
        durations.append((time.perf_counter() - t0) * 1000)
        s0 = time.perf_counter()
        payload = json.dumps(result)
        serial.append((time.perf_counter() - s0) * 1000)
        size = len(payload)
    return {
        "median_query_ms": round(statistics.median(durations), 3),
        "median_serialization_ms": round(statistics.median(serial), 3),
        "payload_bytes": size,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--device", default="dev0")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    from datetime import datetime, timedelta
    end = (datetime.fromisoformat(BENCH_REFERENCE) + timedelta(seconds=1)).isoformat()
    start2 = (datetime.fromisoformat(BENCH_REFERENCE) - timedelta(minutes=2)).isoformat()
    start60 = (datetime.fromisoformat(BENCH_REFERENCE) - timedelta(minutes=60)).isoformat()
    queries = EvidenceQueries(args.database)
    full_latest = queries.latest(args.device)
    result = {
        "database": str(Path(args.database).resolve()),
        "device": args.device,
        "live_latest_full": measure(lambda: queries.latest(args.device)),
        "live_latest_compact_projection": measure(
            lambda: compact_latest_response(queries.latest(args.device))),
        "calculated_2min_full": measure(
            lambda: queries.calculated_series(
                args.device, "inverter_calculated_pf_l1", start2, end, 1200,
                catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0")),
        "calculated_2min_compact": measure(
            lambda: queries.calculated_series(
                args.device, "inverter_calculated_pf_l1", start2, end, 1200,
                catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0",
                compact=True)),
        "calculated_60min_full": measure(
            lambda: queries.calculated_series(
                args.device, "inverter_apparent_power_l1", start60, end, 5000,
                catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0"), repeats=3),
        "calculated_60min_compact": measure(
            lambda: queries.calculated_series(
                args.device, "inverter_apparent_power_l1", start60, end, 5000,
                catalogue_id="sofar_hyd_g3_v05", catalogue_version="0.5.0",
                compact=True), repeats=3),
    }
    for left, right in (
            ("live_latest_full", "live_latest_compact_projection"),
            ("calculated_2min_full", "calculated_2min_compact"),
            ("calculated_60min_full", "calculated_60min_compact")):
        full_size = result[left]["payload_bytes"]
        compact_size = result[right]["payload_bytes"]
        result[right]["reduction_percent"] = round(
            (1 - compact_size / full_size) * 100, 2) if full_size else None
    result["live_latest_cycle_keys"] = len(full_latest.get("derived", {}))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
