"""Read-only, timestamp-aligned comparison of stored digital measurements.

The tool never contacts a device.  It reads a SQLite snapshot (use the SQLite
backup API to copy an active WAL database) and compares independently acquired
diagnostic evidence with the inverter-origin measurement series, or compares
device-reported counters with sample-integrated energy.

Design rules:

* Only actual stored timestamps are used.  A pair is accepted only when the two
  observations are within an explicit tolerance; nothing is interpolated.
* Source identities, raw words, catalogue/decoder identity and semantic status
  are reported with every pair.
* A missing or stale counterpart is reported as missing, never as zero.
* Counters with a non-positive increment are reported as a reset/rollover
  candidate and excluded from increment statistics.
* Correlation is reported as correlation only; it is not a causal or semantic
  validation.

Examples::

    python tools/diagnostic_comparison.py summary --database snapshot.sqlite
    python tools/diagnostic_comparison.py pair --database snapshot.sqlite \
        --device inverter_lab --field bms_total_voltage --channel battery1_voltage
    python tools/diagnostic_comparison.py counters --database snapshot.sqlite \
        --device inverter_home --field pv_energy_today --channel pv1_power
"""
import argparse
from bisect import bisect_left
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import sys


def connect(path):
    connection = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def parse_time(text):
    return datetime.fromisoformat(text)


def nearest_observation(times, values, moment, tolerance_s):
    """Nearest stored observation within ``tolerance_s``; never interpolated.

    ``times`` must be sorted ascending.  Returns ``(index, offset_seconds)`` or
    ``None`` when the nearest observation is outside the tolerance.
    """
    if not times:
        return None
    position = bisect_left(times, moment)
    candidates = [index for index in (position - 1, position) if 0 <= index < len(times)]
    index = min(candidates, key=lambda item: abs((times[item] - moment).total_seconds()))
    offset = (times[index] - moment).total_seconds()
    return (index, offset) if abs(offset) <= tolerance_s else None


def pearson(xs, ys):
    """Pearson correlation of paired samples; ``None`` when undefined."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    dx = [x - mean_x for x in xs]
    dy = [y - mean_y for y in ys]
    denominator = math.sqrt(sum(v * v for v in dx) * sum(v * v for v in dy))
    return None if denominator == 0 else sum(a * b for a, b in zip(dx, dy)) / denominator


def linear_fit(xs, ys):
    """Least-squares slope/intercept, or ``None`` when the slope is undefined."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
    return {"slope": slope, "intercept": mean_y - slope * mean_x}


def counter_increments(observations, *, maximum_gap_s=None):
    """Increments between consecutive counter observations.

    ``observations`` is an iterable of ``(timestamp, value)``.  A negative
    increment is reported as ``reset_or_rollover`` and excluded; equal values
    are kept (no change is a valid observation).  Gaps above ``maximum_gap_s``
    are reported as ``missing_coverage`` and excluded from delta statistics.
    """
    ordered = sorted(observations)
    results = []
    for (start, first), (end, second) in zip(ordered, ordered[1:]):
        gap = (end - start).total_seconds()
        entry = {"start": start, "end": end, "gap_s": gap,
                 "start_value": first, "end_value": second,
                 "counter_delta": second - first}
        if maximum_gap_s is not None and gap > maximum_gap_s:
            entry["state"] = "missing_coverage"
        elif second < first:
            entry["state"] = "reset_or_rollover"
        elif gap <= 0:
            entry["state"] = "duplicate_timestamp"
        else:
            entry["state"] = "increment"
        results.append(entry)
    return results


def integrate_power(points, start, end, *, maximum_gap_s=10.0):
    """Trapezoidal integration of stored power samples over ``[start, end]``.

    Samples must be actual observations.  A gap larger than ``maximum_gap_s``
    ends the integrated segment and is reported, so nothing is integrated
    across acquisition gaps.  Units follow the input (W * s = J).
    """
    ordered = [(moment, value) for moment, value in sorted(points)
               if start <= moment <= end]
    if len(ordered) < 2:
        return {"state": "insufficient_samples", "energy_j": None,
                "samples": len(ordered), "gaps": []}
    energy = 0.0
    gaps = []
    segments = 1
    for (first_t, first_v), (second_t, second_v) in zip(ordered, ordered[1:]):
        seconds = (second_t - first_t).total_seconds()
        if seconds > maximum_gap_s:
            gaps.append({"from": first_t.isoformat(), "to": second_t.isoformat(),
                         "gap_s": seconds})
            segments += 1
            continue
        energy += (first_v + second_v) / 2 * seconds
    return {"state": "integrated" if segments > 1 or not gaps else "integrated",
            "energy_j": energy, "samples": len(ordered), "gaps": gaps,
            "segments": segments}


def load_series(db, device_id, name, start, end):
    rows = db.execute("""SELECT response_received_at,value FROM measurements
        WHERE device_id=? AND name=? AND response_received_at BETWEEN ? AND ?
        AND value IS NOT NULL ORDER BY response_received_at""",
        (device_id, name, start, end)).fetchall()
    times = [parse_time(row["response_received_at"]) for row in rows]
    values = [row["value"] for row in rows]
    return times, values


def load_summed_series(db, device_id, names, start, end):
    """Sum independent channels at their stored timestamps.

    Only channels that actually reported a value at that timestamp are summed;
    the contributing channel count is returned so a partially covered sum is
    never mistaken for a complete one.
    """
    series = [load_series(db, device_id, name, start, end) for name in names]
    combined = {}
    for (times, values), name in zip(series, names):
        for moment, value in zip(times, values):
            entry = combined.setdefault(moment, {"value": 0.0, "channels": []})
            entry["value"] += value
            entry["channels"].append(name)
    ordered = sorted(combined)
    return (ordered,
            [combined[moment]["value"] for moment in ordered],
            [len(combined[moment]["channels"]) for moment in ordered])


def iter_diagnostic_fields(db, device_id, *, kinds=None):
    """Yield one entry per decoded diagnostic field with block provenance."""
    parameters = """
        SELECT b.block_id,b.parameter_id,b.start_address,b.register_count,
               b.raw_words_json,b.response_received_at,b.latency_ms,
               b.outcome,b.decode_outcome,v.semantic_status,v.value_json,
               s.snapshot_id,s.kind,s.completed_at,s.discovery_status,
               s.catalogue_id,s.catalogue_version
        FROM auxiliary_blocks b
        JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
        LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
        WHERE s.device_id=? AND s.kind LIKE 'diagnostics_%'
          AND b.outcome='success' AND b.decode_outcome='success'
        ORDER BY b.response_received_at"""
    for row in db.execute(parameters, (device_id,)):
        if kinds and row["kind"] not in kinds:
            continue
        try:
            value = json.loads(row["value_json"]) if row["value_json"] else None
        except (TypeError, ValueError):
            value = None
        if not isinstance(value, dict) or "fields" not in value:
            continue
        for name, field in value["fields"].items():
            yield {
                "field": name,
                "value": field.get("value"),
                "unit": field.get("unit"),
                "scale": field.get("scale"),
                "data_type": field.get("data_type"),
                "address": field.get("address"),
                "raw_words": field.get("raw_words"),
                "observed_at": row["response_received_at"],
                "block": row["parameter_id"],
                "block_address": row["start_address"],
                "block_count": row["register_count"],
                "snapshot_id": row["snapshot_id"],
                "snapshot_kind": row["kind"],
                "snapshot_status": row["discovery_status"],
                "completed_at": row["completed_at"],
                "catalogue": f"{row['catalogue_id']}@{row['catalogue_version']}",
                "semantic_status": row["semantic_status"],
                "latency_ms": row["latency_ms"],
            }


def field_series(db, device_id, field, start, end, *, kinds=None):
    observations = [entry for entry in iter_diagnostic_fields(db, device_id, kinds=kinds)
                    if entry["field"] == field
                    and start <= entry["observed_at"] <= end]
    observations.sort(key=lambda entry: entry["observed_at"])
    return observations


def command_summary(args):
    db = connect(args.database)
    for device_id in args.device or [row["device_id"] for row in db.execute(
            "SELECT DISTINCT device_id FROM auxiliary_snapshots WHERE kind LIKE 'diagnostics_%'")]:
        fields = {}
        for entry in iter_diagnostic_fields(db, device_id):
            fields.setdefault(entry["field"], set()).add(entry["snapshot_kind"])
        print(f"{device_id}: {len(fields)} decoded diagnostic fields")
        for name in sorted(fields):
            print(f"  {name:34s} {', '.join(sorted(fields[name]))}")
    return 0


def command_pair(args):
    db = connect(args.database)
    start = args.start or "0000"
    end = args.end or "9999"
    observations = field_series(db, args.device, args.field, start, end)
    if not observations:
        print(f"No diagnostic observations for {args.field}", file=sys.stderr)
        return 2
    times, values = load_series(db, args.device, args.channel, start, end)
    accepted, rejected = [], []
    for entry in observations:
        moment = parse_time(entry["observed_at"])
        match = nearest_observation(times, values, moment, args.tolerance_s)
        if match is None:
            rejected.append(entry)
            continue
        index, offset = match
        accepted.append({"observed_at": entry["observed_at"],
                         "snapshot": entry["snapshot_id"],
                         "raw_words": entry["raw_words"],
                         "diagnostic": entry["value"], "unit": entry["unit"],
                         "inverter_at": times[index].isoformat(),
                         "inverter": values[index], "offset_s": offset})
    xs = [item["diagnostic"] for item in accepted]
    ys = [item["inverter"] for item in accepted]
    result = {
        "device": args.device, "field": args.field, "channel": args.channel,
        "tolerance_s": args.tolerance_s,
        "diagnostic_unit": observations[0]["unit"],
        "inverter_unit": args.channel_unit,
        "observations": len(observations), "pairs": len(accepted),
        "rejected_outside_tolerance": len(rejected),
        "offset_s": {"min": min((item["offset_s"] for item in accepted), default=None),
                      "max": max((item["offset_s"] for item in accepted), default=None),
                      "mean": (sum(item["offset_s"] for item in accepted) / len(accepted)
                               if accepted else None)},
        "diagnostic_range": [min(xs), max(xs)] if xs else None,
        "inverter_range": [min(ys), max(ys)] if ys else None,
        "correlation": pearson(xs, ys),
        "fit_inverter_from_diagnostic": linear_fit(xs, ys),
        "pairs_detail": accepted,
        "rejected_detail": [{"observed_at": entry["observed_at"],
                             "raw_words": entry["raw_words"]} for entry in rejected],
    }
    print(json.dumps(result, indent=2, default=str))
    return 0


def command_counters(args):
    db = connect(args.database)
    start = args.start or "0000"
    end = args.end or "9999"
    observations = field_series(db, args.device, args.field, start, end)
    if len(observations) < 2:
        print("Need at least two counter observations", file=sys.stderr)
        return 2
    increments = counter_increments(
        [(parse_time(entry["observed_at"]), entry["value"]) for entry in observations],
        maximum_gap_s=args.maximum_gap_s)
    if len(args.channel) == 1:
        times, values = load_series(db, args.device, args.channel[0], start, end)
        channel_counts = [1] * len(times)
    else:
        times, values, channel_counts = load_summed_series(
            db, args.device, args.channel, start, end)
    rows = []
    for entry in increments:
        if entry["state"] != "increment":
            rows.append({**entry, "start": entry["start"].isoformat(),
                         "end": entry["end"].isoformat(),
                         "integrated_j": None, "counter_energy_j": None,
                         "ratio": None})
            continue
        energy = integrate_power(
            [(moment, value) for moment, value in zip(times, values)
             if entry["start"] <= moment <= entry["end"]],
            entry["start"], entry["end"], maximum_gap_s=args.maximum_gap_s)
        counter_j = entry["counter_delta"] * args.counter_scale * 3_600_000.0
        rows.append({
            "start": entry["start"].isoformat(), "end": entry["end"].isoformat(),
            "gap_s": entry["gap_s"], "state": entry["state"],
            "counter_delta": entry["counter_delta"], "counter_energy_j": counter_j,
            "integrated_j": energy["energy_j"], "samples": energy["samples"],
            "channels_available": sum(
                1 for index, moment in enumerate(times)
                if entry["start"] <= moment <= entry["end"]),
            "gaps": energy["gaps"],
            "ratio": (counter_j / energy["energy_j"]
                      if energy["energy_j"] not in (None, 0) else None),
        })
    print(json.dumps({
        "device": args.device, "field": args.field,
        "channel": args.channel,
        "counter_scale_to_unit": args.counter_scale,
        "observations": len(observations), "intervals": len(rows),
        "increments": sum(1 for row in rows if row["state"] == "increment"),
        "resets_or_rollovers": sum(1 for row in rows if row["state"] == "reset_or_rollover"),
        "missing_coverage": sum(1 for row in rows if row["state"] == "missing_coverage"),
        "rows": rows,
        "limitations": [
            "Integral uses only stored samples; acquisition gaps split segments.",
            "Counter and sample scopes are not assumed identical.",
            "Correlation or ratio agreement does not validate counter semantics.",
        ],
    }, indent=2, default=str))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", required=True)
    sub = parser.add_subparsers(dest="command", required=True)

    summary = sub.add_parser("summary")
    summary.add_argument("--device", action="append")
    summary.set_defaults(function=command_summary)

    pair = sub.add_parser("pair")
    pair.add_argument("--device", required=True)
    pair.add_argument("--field", required=True)
    pair.add_argument("--channel", required=True)
    pair.add_argument("--channel-unit", default=None)
    pair.add_argument("--tolerance-s", type=float, default=2.0)
    pair.add_argument("--start", default=None)
    pair.add_argument("--end", default=None)
    pair.set_defaults(function=command_pair)

    counters = sub.add_parser("counters")
    counters.add_argument("--device", required=True)
    counters.add_argument("--field", required=True)
    counters.add_argument("--channel", required=True, action="append",
                          help="power measurement channel; repeat to sum")
    counters.add_argument("--counter-scale", type=float, default=1.0,
                          help="counter unit to kWh (for example 0.01)")
    counters.add_argument("--maximum-gap-s", type=float, default=900.0)
    counters.add_argument("--start", default=None)
    counters.add_argument("--end", default=None)
    counters.set_defaults(function=command_counters)

    args = parser.parse_args(argv)
    return args.function(args)


if __name__ == "__main__":
    raise SystemExit(main())
