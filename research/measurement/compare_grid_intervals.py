"""Compare synchronized mean powers over explicit overlapping intervals, offline only."""
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path


def timestamp(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError("UTC offset required")
    return value.astimezone(timezone.utc)


def load(path, field, max_seconds):
    intervals = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for index, row in enumerate(csv.DictReader(stream), 2):
            start, end = timestamp(row["start"]), timestamp(row["end"])
            if not start < end or (intervals and start < intervals[-1][1]):
                raise ValueError(f"{path.name} line {index}: invalid order or overlap")
            watts = float(row[field]) if row[field] else None
            if watts is not None and not math.isfinite(watts):
                raise ValueError(f"{path.name} line {index}: nonfinite power")
            if (end - start).total_seconds() > max_seconds:
                watts = None
            intervals.append((start, end, watts))
    return intervals


def compare(series, start, end):
    if start >= end:
        raise ValueError("positive time window required")
    pos = dict.fromkeys(series, 0)
    net = dict.fromkeys(series, 0.0)
    durations = []
    while all(pos[k] < len(rows) for k, rows in series.items()):
        active = {k: rows[pos[k]] for k, rows in series.items()}
        left = max(start, max(x[0] for x in active.values()))
        stop = min(x[1] for x in active.values())
        right = min(end, stop)
        if left < right and all(x[2] is not None for x in active.values()):
            seconds = (right - left).total_seconds()
            durations.append(seconds)
            for k, (_, _, watts) in active.items():
                net[k] += seconds * watts * (-1 if k == "sofar_raw_w" else 1)
        if stop >= end:
            break
        for k, (_, finish, _) in active.items():
            if finish == stop:
                pos[k] += 1
    covered = math.fsum(durations)
    if not covered:
        raise ValueError("no valid shared time")
    net["sofar_import_w"] = net.pop("sofar_raw_w")
    means = {k: v / covered for k, v in net.items()}
    difference = means["sofar_import_w"] - means["meter_import_w"]
    result = {
        "start": start.isoformat(), "end": end.isoformat(),
        "covered_s": covered, "excluded_s": (end - start).total_seconds() - covered,
        "means": means, "net_wh": {k.removesuffix("_w"): v / 3600 for k, v in net.items()},
        "sofar_minus_meter_w": difference,
        "sofar_minus_chint_w": None, "chint_minus_meter_w": None,
    }
    if "chint_import_w" in means:
        result.update(sofar_minus_chint_w=means["sofar_import_w"] - means["chint_import_w"],
                      chint_minus_meter_w=means["chint_import_w"] - means["meter_import_w"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sofar_raw_w", "meter_import_w", "chint_import_w", "dc_charge_w"):
        parser.add_argument("--" + name.replace("_", "-"), type=Path,
                            required=name in ("sofar_raw_w", "meter_import_w"))
    parser.add_argument("--start", type=timestamp, required=True)
    parser.add_argument("--end", type=timestamp, required=True)
    parser.add_argument("--max-seconds", type=float, required=True)
    args = parser.parse_args()
    if not math.isfinite(args.max_seconds) or args.max_seconds <= 0:
        parser.error("max-seconds must be positive and finite")
    series = {k: load(path, k, args.max_seconds) for k, path in vars(args).items()
              if k.endswith("_w") and path is not None}
    print(json.dumps(compare(series, args.start, args.end), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
