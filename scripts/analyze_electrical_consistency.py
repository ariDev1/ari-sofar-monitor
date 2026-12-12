"""Offline electrical consistency report from persisted SQLite evidence.

Read-only. Never contacts a device. Devices are labelled positionally. The
output is diagnostic: contradictory values (e.g. Labor mask-unsupported phase
active power) are reported as observations and never promoted to production
calculations or energy integration.

Usage:
  .venv/bin/python scripts/analyze_electrical_consistency.py \
      --database ari-sofar.sqlite --config config.toml \
      --start 2026-12-12T12:00:00Z --end 2026-12-12T17:00:00Z \
      --output /tmp/opencode/consistency.json
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import sqlite3
import statistics

from ari_sofar.auxiliary import mask_supports
from ari_sofar.calculations import integrate_signed_energy
from ari_sofar.devices import load_settings

MASK_ADDRESS = 0x0480
PHASE_ADDRESSES = {
    "inverter_active_power_l1": 0x048F,
    "inverter_active_power_l2": 0x049A,
    "inverter_active_power_l3": 0x04A5,
}
MEASUREMENT_NAMES = (
    "inverter_active_power_total", "inverter_active_power_l1",
    "inverter_active_power_l2", "inverter_active_power_l3",
    "pcc_active_power_total", "pcc_active_power_l1",
    "pcc_active_power_l2", "pcc_active_power_l3",
    "pcc_current_l1", "pcc_current_l2", "pcc_current_l3",
    "ac_voltage_l1", "ac_voltage_l2", "ac_voltage_l3",
    "inverter_current_l1", "inverter_current_l2", "inverter_current_l3",
    "inverter_reactive_power_total",
    "inverter_apparent_power_total_reported",
    "pcc_apparent_power_total_reported",
    "pv1_power", "pv2_power", "battery1_power",
)
COUNTER_NAMES = (
    "battery_charge_daily", "battery_discharge_daily",
    "battery_charge_total_lifetime", "battery_discharge_total_lifetime",
    "grid_purchase_daily", "grid_feed_in_daily",
)


def parse_time(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def summary(values):
    values = [v for v in values if v is not None and math.isfinite(v)]
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": min(values),
        "max": max(values),
        "median": statistics.median(values),
        "mean": statistics.fmean(values),
        "rms": math.sqrt(sum(v * v for v in values) / len(values)),
        "p05": percentile(values, 0.05),
        "p95": percentile(values, 0.95),
        "distinct": len(set(values)),
    }


def quantization_report(counts):
    """Describe the observed value grid without changing any value."""
    values = sorted(counts)
    steps = sorted({round(b - a, 9) for a, b in zip(values, values[1:])})
    return {
        "distinct_values": len(values),
        "sample_count": sum(counts.values()),
        "min": values[0] if values else None,
        "max": values[-1] if values else None,
        "observed_steps": steps[:10],
        "smallest_nonzero_step": next((s for s in steps if s), None),
        "note": "observed value grid in raw units; no smoothing applied",
    }


def open_read_only(database):
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def supported(mask, address):
    try:
        return mask_supports(mask, MASK_ADDRESS, address)
    except (ValueError, TypeError):
        return None


def load_evidence(database, device, start, end):
    db = open_read_only(database)
    try:
        cycles = db.execute("""
            SELECT cycle_id, started_at, completed_at, overrun
            FROM cycles
            WHERE device_id=? AND started_at>=? AND started_at<=?
            ORDER BY started_at
        """, (device, start, end)).fetchall()
        blocks = db.execute("""
            SELECT b.block_id, b.cycle_id, b.name, b.start_address,
                   b.register_count, b.request_started_at, b.outcome,
                   b.error, b.raw_words_json
            FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
            WHERE b.device_id=? AND c.started_at>=? AND c.started_at<=?
            ORDER BY c.started_at, b.block_id
        """, (device, start, end)).fetchall()
        placeholders = ",".join("?" for _ in MEASUREMENT_NAMES)
        measurements = db.execute(f"""
            SELECT cycle_id, name, value
            FROM measurements
            WHERE device_id=? AND response_received_at>=? AND response_received_at<=?
              AND name IN ({placeholders})
        """, (device, start, end, *MEASUREMENT_NAMES)).fetchall()
        placeholders = ",".join("?" for _ in COUNTER_NAMES)
        counters = db.execute(f"""
            SELECT s.completed_at, b.parameter_id, v.value_json, v.unit
            FROM auxiliary_snapshots s
            JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
            JOIN auxiliary_values v ON v.block_id=b.block_id
            WHERE s.device_id=? AND s.completed_at>=? AND s.completed_at<=?
              AND b.parameter_id IN ({placeholders})
            ORDER BY s.completed_at
        """, (device, start, end, *COUNTER_NAMES)).fetchall()
        return cycles, blocks, measurements, counters
    finally:
        db.close()


def analyze(database, device, start, end, poll_interval):
    cycles, blocks, measurements, counters = load_evidence(database, device, start, end)
    interval_start, interval_end = parse_time(start), parse_time(end)
    by_cycle = {}
    for row in measurements:
        by_cycle.setdefault(row["cycle_id"], {})[row["name"]] = row["value"]
    ac_blocks = [b for b in blocks
                 if b["name"] == "ac" and b["start_address"] == MASK_ADDRESS
                 and b["register_count"] == 62]
    analysed_ids = {b["block_id"] for b in ac_blocks}
    other_ac = [b for b in blocks
                if b["name"] == "ac" and b["block_id"] not in analysed_ids]
    block_counts = Counter(b["name"] for b in blocks)
    cycle_block_names = {}
    for b in blocks:
        cycle_block_names.setdefault(b["cycle_id"], {})[b["name"]] = b

    p_sum, p_diff, p_sum_sup, p_diff_sup = [], [], [], []
    pcc_sum, pcc_diff = [], []
    inv_ratio, pcc_ratio = [], []
    p_over_ui, mix_source = 0, 0
    n_eligible, n_values = 0, []
    q_values, s_reported, pcc_s_reported = [], [], []
    quantization = Counter()
    p_values = set()
    phase_support = Counter()
    energy_samples = []
    for block in ac_blocks:
        raw = json.loads(block["raw_words_json"]) if block["raw_words_json"] else []
        mask = tuple(raw[:4]) if len(raw) >= 4 else None
        values = by_cycle.get(block["cycle_id"], {})
        p_total = values.get("inverter_active_power_total")
        phases = [values.get("inverter_active_power_l1"),
                  values.get("inverter_active_power_l2"),
                  values.get("inverter_active_power_l3")]
        if all(v is not None for v in phases):
            p_sum.append(sum(phases))
            if p_total is not None:
                p_diff.append(sum(phases) - p_total)
            flags = [supported(mask, address) for address in PHASE_ADDRESSES.values()]
            if all(flag is True for flag in flags):
                p_sum_sup.append(sum(phases))
                if p_total is not None:
                    p_diff_sup.append(sum(phases) - p_total)
            for flag in flags:
                phase_support["supported" if flag else
                              "unsupported" if flag is False else "unknown"] += 1
        pcc_phases = [values.get("pcc_active_power_l1"),
                      values.get("pcc_active_power_l2"),
                      values.get("pcc_active_power_l3")]
        if all(v is not None for v in pcc_phases):
            pcc_sum.append(sum(pcc_phases))
            pcc_total = values.get("pcc_active_power_total")
            if pcc_total is not None:
                pcc_diff.append(sum(pcc_phases) - pcc_total)
        for index, name in enumerate(("l1", "l2", "l3"), 1):
            voltage = values.get(f"ac_voltage_{name}")
            current = values.get(f"inverter_current_{name}")
            pcc_current = values.get(f"pcc_current_{name}")
            power = values.get(f"inverter_active_power_{name}")
            if None not in (voltage, current, power) and current > 0:
                apparent = voltage * current
                if apparent > 0:
                    inv_ratio.append(power / apparent)
                    if power > apparent:
                        p_over_ui += 1
                    n_eligible += 1
                    n_values.append(math.sqrt(max(0.0, apparent ** 2 - power ** 2)))
            pcc_power = values.get(f"pcc_active_power_{name}")
            if None not in (voltage, pcc_current, pcc_power) and pcc_current > 0:
                apparent = voltage * pcc_current
                if apparent > 0:
                    # Mixed source: inverter phase voltage with PCC phase current.
                    mix_source += 1
                    pcc_ratio.append(pcc_power / apparent)
        q_total = values.get("inverter_reactive_power_total")
        if q_total is not None:
            q_values.append(q_total)
        s_total = values.get("inverter_apparent_power_total_reported")
        if s_total is not None:
            s_reported.append(s_total)
        pcc_s = values.get("pcc_apparent_power_total_reported")
        if pcc_s is not None:
            pcc_s_reported.append(pcc_s)
        if p_total is not None:
            quantization[p_total] += 1
            p_values.add(p_total)
            observed_at = parse_time(block["request_started_at"])
            if interval_start <= observed_at <= interval_end:
                energy_samples.append((observed_at, p_total))

    # Coverage window: the graphical service uses two polling intervals. The
    # observed acquisition cadence (cycle start to cycle start) is measured
    # explicitly; when a full cycle takes longer than two nominal poll
    # intervals, the window is widened to 1.5 x the observed median cadence so
    # normal cycles are not excluded. The measured cadence and the resulting
    # window are both reported.
    cycle_intervals = sorted(
        (parse_time(b["started_at"]) - parse_time(a["started_at"])).total_seconds()
        for a, b in zip(cycles, cycles[1:]))
    median_cadence = statistics.median(cycle_intervals) if cycle_intervals else None
    nominal_window = float(poll_interval) * 2
    max_gap_seconds = (max(nominal_window, 1.5 * median_cadence)
                       if median_cadence else nominal_window)
    energy = None
    failures = [(parse_time(c["started_at"]), "cycle_incomplete")
                for c in cycles if c["completed_at"] is None]
    if len(energy_samples) >= 2:
        result = integrate_signed_energy(
            energy_samples, max_interval=timedelta(seconds=max_gap_seconds),
            failures=failures,
            requested_start=interval_start, requested_end=interval_end)
        if result:
            energy = {
                "positive_kwh": result.positive_kwh,
                "negative_kwh": result.negative_kwh,
                "net_kwh": result.net_kwh,
                "coverage_seconds": result.coverage_seconds,
                "coverage_fraction": result.coverage_fraction,
                "missing_intervals": len(result.missing_intervals),
                "excluded_intervals": len(result.excluded_intervals),
            }

    offsets, gaps = [], []
    previous = None
    overruns = 0
    for cycle in cycles:
        if cycle["overrun"]:
            overruns += 1
        at = parse_time(cycle["started_at"])
        if previous and (at - previous).total_seconds() > max_gap_seconds:
            gaps.append((at - previous).total_seconds())
        previous = at
    for names in cycle_block_names.values():
        times = [parse_time(names[name]["request_started_at"]) for name in
                 ("ac", "pv", "battery") if name in names]
        if len(times) >= 2:
            offsets.append((max(times) - min(times)).total_seconds())

    counter_results = {}
    grouped = {}
    for row in counters:
        grouped.setdefault(row["parameter_id"], []).append(row)
    for name, rows in grouped.items():
        if len(rows) < 2:
            continue
        first, last = rows[0], rows[-1]
        delta = json.loads(last["value_json"]) - json.loads(first["value_json"])
        counter_results[name] = {
            "first": {"at": first["completed_at"], "value": json.loads(first["value_json"])},
            "last": {"at": last["completed_at"], "value": json.loads(last["value_json"])},
            "delta": delta,
            "state": "observed_increment" if delta >= 0 else "reset_or_rollover_unresolved",
            "unit": last["unit"],
        }

    # Candidate AC/DC residual from sequentially acquired blocks. Diagnostic.
    residuals = []
    for block in ac_blocks:
        values = by_cycle.get(block["cycle_id"], {})
        p_total = values.get("inverter_active_power_total")
        pv = (values["pv1_power"] + values["pv2_power"]
              if None not in (values.get("pv1_power"), values.get("pv2_power")) else None)
        battery = values.get("battery1_power")
        if None in (p_total, pv, battery):
            continue
        residuals.append(p_total - (pv - battery))

    return {
        "interval": {"start": start, "end": end},
        "coverage": {
            "cycles": len(cycles),
            "cycles_complete": sum(1 for c in cycles if c["completed_at"]),
            "overrun_cycles": overruns,
            "blocks": dict(block_counts),
            "cycles_without_ac": sum(1 for names in cycle_block_names.values()
                                     if "ac" not in names),
            "cycles_without_pv": sum(1 for names in cycle_block_names.values()
                                     if "pv" not in names),
            "cycles_without_battery": sum(1 for names in cycle_block_names.values()
                                          if "battery" not in names),
            "failed_blocks": sum(1 for b in blocks if b["outcome"] != "success"),
            "ac_blocks_analysed": len(ac_blocks),
            "ac_blocks_other_layout": len(other_ac),
            "ac_blocks_other_layout_note": (
                "historical AC blocks with a different start address/count are "
                "outside the current 0x0480/62-word layout and were not pooled"),
            "ac_failed_blocks": sum(1 for b in ac_blocks if b["outcome"] != "success"),
        },
        "cycle_cadence_seconds": {
            "median": median_cadence,
            "p95": percentile(cycle_intervals, 0.95),
            "max": cycle_intervals[-1] if cycle_intervals else None,
        },
        "gaps_exceeding_coverage_window": {
            "nominal_policy_seconds": nominal_window,
            "used_threshold_seconds": max_gap_seconds,
            "count": len(gaps), "max_seconds": max(gaps) if gaps else None,
        },
        "phase_power_sum_reported": summary(p_sum),
        "phase_total_difference_reported": summary(p_diff),
        "phase_power_sum_mask_supported": summary(p_sum_sup),
        "phase_total_difference_mask_supported": summary(p_diff_sup),
        "phase_mask_status": dict(phase_support),
        "pcc_phase_power_sum": summary(pcc_sum),
        "pcc_phase_total_difference": summary(pcc_diff),
        "p_over_ui_count": p_over_ui,
        "p_over_ui_percent": (100 * p_over_ui / len(inv_ratio) if inv_ratio else None),
        "inverter_p_over_ui_ratio": summary(inv_ratio),
        "pcc_mixed_source_ratio": {
            "note": ("PCC phase power / (inverter phase voltage x PCC phase "
                     "current); mixed source, diagnostic only"),
            "samples": mix_source, **summary(pcc_ratio)},
        "nonactive_eligible_count": n_eligible,
        "nonactive_value": summary(n_values),
        "reactive_power_total": {
            **summary(q_values),
            "changes": sum(1 for a, b in zip(q_values, q_values[1:]) if a != b),
            "nonzero": sum(1 for v in q_values if v != 0),
        },
        "p_total_quantization": quantization_report(quantization),
        "reported_s_total": summary(s_reported),
        "reported_pcc_s_total": summary(pcc_s_reported),
        "energy_integration": energy,
        "counter_increments": counter_results,
        "acquisition_offsets_seconds": summary(offsets),
        "ac_dc_residual_w": summary(residuals),
        "residual_note": ("P_ac - (P_pv - P_battery) from sequentially acquired "
                          "blocks; diagnostic candidate only, never labelled a "
                          "conversion loss"),
    }


def resolve_interval(database, start, end):
    if start is not None and end is not None:
        return start, end
    db = open_read_only(database)
    try:
        first, last = db.execute(
            "SELECT MIN(started_at), MAX(started_at) FROM cycles").fetchone()
    finally:
        db.close()
    return start or first, end or last


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--start", help="inclusive UTC ISO interval start")
    parser.add_argument("--end", help="inclusive UTC ISO interval end")
    parser.add_argument("--output")
    args = parser.parse_args()
    start, end = resolve_interval(args.database, args.start, args.end)
    # Normalise to explicit UTC so the provenance is unambiguous.
    start = parse_time(start).isoformat()
    end = parse_time(end).isoformat()
    if parse_time(start) >= parse_time(end):
        raise SystemExit("Interval end must be after start")
    settings = load_settings(args.config)
    if not settings.devices:
        raise SystemExit("No configured devices")
    report = {
        "provenance": {
            "source": "persisted SQLite evidence",
            "read_only": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "device_labels": "positional; no serials or network identifiers",
            "interval": {"start": start, "end": end},
            "classification": ("diagnostic; no value is promoted to production "
                               "qualification or energy integration"),
            "qualification": ("every aggregate here is diagnostic. Production "
                              "measurement eligibility, mask policy and the "
                              "graphical energy endpoint are unchanged; "
                              "mask-unsupported words are reported as "
                              "observations, never as qualified inputs"),
        },
        "devices": {},
    }
    for index, device in enumerate(settings.devices, 1):
        report["devices"][f"device_{index}"] = analyze(
            args.database, device.id, start, end, device.poll_interval)
    output = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as stream:
            stream.write(output + "\n")
    else:
        print(output)


if __name__ == "__main__":
    main()
