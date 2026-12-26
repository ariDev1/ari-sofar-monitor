"""Offline comparison of stored CHINT observations with inverter-reported values.

Every paired difference is explicitly asynchronous. A nearest-in-time pair is a
convenience for analysis, never a simultaneous sample and never a replacement of
one source by the other. Missing data remains missing; no physical energy
discrepancy is inferred from unmatched coverage.
"""
from bisect import bisect_left
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sqlite3

from ari_sofar.calculations import integrate_signed_energy
from ari_sofar.storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
)

from .catalogue import MeterCatalogue
from .read import MeterReadQueries

COMPARISONS = (
    {"meter": "grid_voltage_ua", "inverter": "ac_voltage_l1", "unit": "V",
     "same_point": "not_established",
     "note": "CHINT Ua is phase A-N; inverter AC voltage is documented only as "
             "inverter AC L1 and is not established as PCC phase-neutral voltage."},
    {"meter": "grid_voltage_ub", "inverter": "ac_voltage_l2", "unit": "V",
     "same_point": "not_established",
     "note": "CHINT Ub is phase B-N; inverter AC voltage location is not established."},
    {"meter": "grid_voltage_uc", "inverter": "ac_voltage_l3", "unit": "V",
     "same_point": "not_established",
     "note": "CHINT Uc is phase C-N; inverter AC voltage location is not established."},
    {"meter": "grid_current_ia", "inverter": "pcc_current_l1", "unit": "A",
     "same_point": "claimed_pcc",
     "note": "CHINT phase A current vs inverter PCC current register; the latter "
             "is not proven to be a raw meter passthrough."},
    {"meter": "grid_current_ib", "inverter": "pcc_current_l2", "unit": "A",
     "same_point": "claimed_pcc",
     "note": "CHINT phase B current vs inverter PCC current register."},
    {"meter": "grid_current_ic", "inverter": "pcc_current_l3", "unit": "A",
     "same_point": "claimed_pcc",
     "note": "CHINT phase C current vs inverter PCC current register."},
    {"meter": "grid_active_power_a", "inverter": "pcc_active_power_l1", "unit": "W",
     "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT phase A active power vs inverter PCC phase A active power."},
    {"meter": "grid_active_power_b", "inverter": "pcc_active_power_l2", "unit": "W",
     "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT phase B active power vs inverter PCC phase B active power."},
    {"meter": "grid_active_power_c", "inverter": "pcc_active_power_l3", "unit": "W",
     "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT phase C active power vs inverter PCC phase C active power."},
    {"meter": "grid_active_power_total", "inverter": "pcc_active_power_total",
     "unit": "W", "same_point": "claimed_pcc", "signed": True,
     "note": "Independent meter total vs inverter-reported PCC total."},
    {"meter": "grid_reactive_power_total", "inverter": "pcc_reactive_power_total",
     "unit": "var", "same_point": "claimed_pcc", "signed": True,
     "note": "Independent meter reactive power vs inverter-reported PCC reactive power."},
    {"meter": "grid_reactive_power_a", "inverter": "pcc_reactive_power_l1",
     "unit": "var", "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT phase A reactive power vs inverter PCC phase A reactive power."},
    {"meter": "grid_reactive_power_b", "inverter": "pcc_reactive_power_l2",
     "unit": "var", "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT phase B reactive power vs inverter PCC phase B reactive power."},
    {"meter": "grid_reactive_power_c", "inverter": "pcc_reactive_power_l3",
     "unit": "var", "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT phase C reactive power vs inverter PCC phase C reactive power."},
    {"meter": "grid_power_factor_total", "inverter": "power_factor_total_reported",
     "unit": "1", "same_point": "not_established", "signed": True,
     "note": "CHINT PF convention is inductive positive / capacitive negative; "
             "the inverter total-PF register semantics remain unresolved."},
    {"meter": "grid_power_factor_a", "inverter": "pcc_power_factor_l1",
     "unit": "1", "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT PF vs inverter PCC PF candidate; sign conventions may differ."},
    {"meter": "grid_power_factor_b", "inverter": "pcc_power_factor_l2",
     "unit": "1", "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT PF vs inverter PCC PF candidate."},
    {"meter": "grid_power_factor_c", "inverter": "pcc_power_factor_l3",
     "unit": "1", "same_point": "claimed_pcc", "signed": True,
     "note": "CHINT PF vs inverter PCC PF candidate."},
    {"meter": "grid_frequency", "inverter": "ac_frequency", "unit": "Hz",
     "same_point": "not_established",
     "note": "Both are frequency observations; sample timing differs."},
)

ENERGY_REGISTERS = (
    "active_energy_positive_total", "active_energy_negative_total",
    "reactive_energy_q1", "reactive_energy_q2", "reactive_energy_q3",
    "reactive_energy_q4",
)
INVERTER_COUNTERS = ("energy_counter_candidate_0684", "energy_counter_candidate_0686")


def _parse(value):
    return datetime.fromisoformat(value)


def _stats(values):
    if not values:
        return None
    ordered = sorted(values)

    def percentile(fraction):
        if len(ordered) == 1:
            return ordered[0]
        index = fraction * (len(ordered) - 1)
        low = math.floor(index)
        high = math.ceil(index)
        return ordered[low] + (ordered[high] - ordered[low]) * (index - low)

    return {"count": len(ordered), "min": ordered[0], "median": percentile(0.5),
            "p95": percentile(0.95), "max": ordered[-1],
            "mean": sum(ordered) / len(ordered)}


def _open_inverter(path):
    if not path or not Path(path).is_file():
        return None
    try:
        return open_sqlite_readonly(
            Path(path), timeout=10, row_factory=sqlite3.Row,
            busy_timeout_ms=10000)
    except (ReadOnlySqliteUnavailable, OSError, sqlite3.Error):
        return None


def _inverter_samples(db, device_id, channel, start, end):
    if db is None:
        return []
    rows = db.execute("""SELECT value,response_received_at,measurement_id,
                                raw_words_json,semantic_status,sign_status
                         FROM measurements WHERE device_id=? AND name=?
                           AND response_received_at>=? AND response_received_at<=?
                         ORDER BY response_received_at,measurement_id LIMIT 20000""",
                      (device_id, channel, start, end)).fetchall()
    return [{"value": row["value"], "observed_at": row["response_received_at"],
             "measurement_id": row["measurement_id"],
             "raw_words": json.loads(row["raw_words_json"]),
             "semantic_status": row["semantic_status"],
             "sign_status": row["sign_status"]} for row in rows]


def _meter_samples(queries, meter_id, register_id, start, end, limit=20000):
    with queries.connect() as db:
        if db is None:
            return []
        rows = db.execute("""SELECT observation_id,value_secondary,value_primary,
                                    observed_at,raw_words_json,primary_status,
                                    semantic_status,sign_status,unit
                             FROM observations WHERE meter_id=? AND register_id=?
                               AND observed_at>=? AND observed_at<=?
                             ORDER BY observed_at,observation_id LIMIT ?""",
                          (meter_id, register_id, start, end, limit)).fetchall()
    return [{"observation_id": row["observation_id"],
             "value": row["value_secondary"], "value_primary": row["value_primary"],
             "observed_at": row["observed_at"],
             "raw_words": json.loads(row["raw_words_json"]),
             "primary_status": row["primary_status"],
             "semantic_status": row["semantic_status"],
             "sign_status": row["sign_status"], "unit": row["unit"]} for row in rows]


def _pair(meter_rows, inverter_rows, tolerance_s):
    """Deterministic one-to-one nearest-time pairing within tolerance.

    Each stored meter observation and each stored inverter observation may be
    used at most once per comparison. Candidate pairs are considered by
    ascending absolute time offset (then input order), preserving missing and
    unmatched observations without inventing counterparts.
    """
    times = [_parse(row["observed_at"]) for row in inverter_rows]
    candidates = []
    for meter_index, meter in enumerate(meter_rows):
        at = _parse(meter["observed_at"])
        index = bisect_left(times, at)
        for inverter_index in (index - 1, index):
            if not 0 <= inverter_index < len(times):
                continue
            offset = abs((times[inverter_index] - at).total_seconds())
            if offset <= tolerance_s:
                candidates.append((offset, meter_index, inverter_index))
    candidates.sort()
    chosen: dict[int, tuple[int, float]] = {}
    used: set[int] = set()
    for offset, meter_index, inverter_index in candidates:
        if meter_index in chosen or inverter_index in used:
            continue
        chosen[meter_index] = (inverter_index, offset)
        used.add(inverter_index)
    pairs = [
        (meter_rows[meter_index], inverter_rows[inverter_index], offset)
        for meter_index in sorted(chosen)
        for inverter_index, offset in (chosen[meter_index],)
    ]
    return pairs, len(inverter_rows) - len(used)


def compare(store_path, inverter_database, meter_id: str, installation_id: str,
            catalogue: MeterCatalogue, start: str, end: str, *,
            tolerance_s: float = 2.0, max_interval_s: float | None = None) -> dict:
    queries = MeterReadQueries(store_path)
    start_at, end_at = _parse(start), _parse(end)
    if start_at >= end_at:
        raise ValueError("Comparison interval must have positive duration")
    meter_status = queries.status(meter_id)
    source_labels = sorted({session["source_label"]
                            for session in queries.sessions(meter_id, 10000)})
    inverter = _open_inverter(inverter_database)
    try:
        rows = []
        meter_only = inverter_only = 0
        for mapping in COMPARISONS:
            meter_rows = _meter_samples(queries, meter_id, mapping["meter"], start, end)
            inverter_rows = _inverter_samples(inverter, installation_id,
                                              mapping["inverter"], start, end)
            pairs, unused_inverter = _pair(meter_rows, inverter_rows, tolerance_s)
            paired_meter_ids = {id(meter) for meter, _, _ in pairs}
            meter_only += sum(id(row) not in paired_meter_ids for row in meter_rows)
            inverter_only += unused_inverter
            differences = [meter["value"] - inv["value"] for meter, inv, _ in pairs
                           if meter["value"] is not None and inv["value"] is not None]
            offsets = [offset for _, _, offset in pairs]
            relative = [(meter["value"] - inv["value"]) / abs(inv["value"])
                        for meter, inv, _ in pairs
                        if meter["value"] is not None and inv["value"] not in (None, 0)]
            sign_disagreements = sum(
                1 for meter, inv, _ in pairs
                if meter["value"] is not None and inv["value"] is not None and
                abs(meter["value"]) > 0 and abs(inv["value"]) > 0 and
                (meter["value"] > 0) != (inv["value"] > 0))
            rows.append({
                **mapping,
                "meter_observations": len(meter_rows),
                "inverter_observations": len(inverter_rows),
                "paired": len(pairs),
                "meter_without_counterpart": len(meter_rows) - len(pairs),
                "inverter_without_counterpart": unused_inverter,
                "coverage_fraction": (len(pairs) / max(len(meter_rows),
                                                       len(inverter_rows))
                                      if max(len(meter_rows), len(inverter_rows)) else None),
                "time_offset_s": _stats(offsets),
                "difference": _stats(differences),
                "relative_difference": _stats(relative),
                "sign_disagreements": sign_disagreements,
                "alignment": {
                    "method": "nearest stored observation within tolerance",
                    "tolerance_s": tolerance_s,
                    "simultaneous": False,
                    "statement": "Asynchronous samples; paired differences are not "
                                 "same-instant measurements.",
                },
                "sample_pairs": [{
                    "meter_observed_at": meter["observed_at"],
                    "meter_value": meter["value"],
                    "meter_raw_words": meter["raw_words"],
                    "meter_observation_id": meter["observation_id"],
                    "inverter_observed_at": inv["observed_at"],
                    "inverter_value": inv["value"],
                    "inverter_raw_words": inv["raw_words"],
                    "inverter_measurement_id": inv["measurement_id"],
                    "offset_s": offset,
                    "difference": (meter["value"] - inv["value"]
                                   if meter["value"] is not None and
                                   inv["value"] is not None else None),
                } for meter, inv, offset in pairs[:20]],
                "status": ("no_meter_observations" if not meter_rows else
                           "no_inverter_observations" if not inverter_rows else
                           "no_time_aligned_pairs" if not pairs else "compared"),
            })
        energy = _energy_comparison(queries, inverter, meter_id, installation_id,
                                    start, end, max_interval_s)
    finally:
        if inverter is not None:
            inverter.close()
    return {
        "meter_id": meter_id,
        "installation_id": installation_id,
        "start": start,
        "end": end,
        "tolerance_s": tolerance_s,
        "catalogue": {"id": catalogue.id, "version": catalogue.version},
        "simultaneity": "not_assumed",
        "source_labels": source_labels,
        "synthetic": ("synthetic_fixture" in source_labels or
                      bool(meter_status.get("synthetic"))),
        "comparisons": rows,
        "phase_mapping": {"meter_a": "inverter_l1", "meter_b": "inverter_l2",
                          "meter_c": "inverter_l3"},
        "coverage": {"meter_only_samples": meter_only,
                     "inverter_only_samples": inverter_only,
                     "note": "Counts across all mapped quantities; unmatched samples "
                             "are retained and never interpolated."},
        "energy": energy,
        "note": ("Independent stored sources. No value is promoted, substituted or "
                 "declared physically accurate by this comparison."),
    }


def _energy_comparison(queries, inverter, meter_id, installation_id,
                       start, end, max_interval_s):
    start_at, end_at = _parse(start), _parse(end)
    meter_power = _meter_samples(queries, meter_id, "grid_active_power_total",
                                 start, end)
    inverter_power = _inverter_samples(inverter, installation_id,
                                       "pcc_active_power_total", start, end)
    intervals = [(_parse(b["observed_at"]) - _parse(a["observed_at"])).total_seconds()
                 for a, b in zip(meter_power, meter_power[1:])]
    interval = max_interval_s or (max(intervals) * 1.5 if intervals else 10.0)

    def integrate(samples):
        points = [(_parse(row["observed_at"]), row["value"]) for row in samples
                  if row["value"] is not None]
        if len(points) < 2:
            return {"status": "insufficient_observations", "sample_count": len(points)}
        result = integrate_signed_energy(
            points, max_interval=timedelta(seconds=max(1.0, interval)),
            requested_start=start_at, requested_end=end_at)
        if result is None:
            return {"status": "insufficient_observations", "sample_count": len(points)}
        return {"status": "calculated", "sample_count": len(points),
                "positive_kwh": result.positive_kwh,
                "negative_kwh": result.negative_kwh, "net_kwh": result.net_kwh,
                "coverage_seconds": result.coverage_seconds,
                "total_seconds": result.total_seconds,
                "coverage_fraction": result.coverage_fraction,
                "maximum_interval_s": max(1.0, interval),
                "assumption": "Linear interpolation between successful adjacent "
                              "observations only; gaps exclude intervals."}

    meter = integrate(meter_power)
    inv = integrate(inverter_power)
    counters = {}
    for register_id in ENERGY_REGISTERS:
        samples = _meter_samples(queries, meter_id, register_id, start, end)
        counters[f"chint:{register_id}"] = _counter_delta(samples)
    for channel in INVERTER_COUNTERS:
        samples = _inverter_samples(inverter, installation_id, channel, start, end)
        counters[f"inverter:{channel}"] = _counter_delta(samples)
    difference = None
    if (meter.get("status") == "calculated" and inv.get("status") == "calculated"):
        difference = {
            "net_chint_minus_inverter_kwh": meter["net_kwh"] - inv["net_kwh"],
            "coverage_fraction_chint": meter["coverage_fraction"],
            "coverage_fraction_inverter": inv["coverage_fraction"],
            "qualified": False,
            "note": "Two different integration paths and asynchronous samples; a "
                    "difference is not evidence of a physical energy discrepancy.",
        }
    return {
        "chint_integrated_active_power": meter,
        "inverter_integrated_pcc_active_power": inv,
        "difference": difference,
        "counter_deltas": counters,
        "counter_note": ("Counter endpoint differences are not integrated energy and "
                         "CHINT positive/negative labels are not mapped to inverter "
                         "import/export or charge/discharge semantics."),
    }


def _counter_delta(samples):
    points = [row for row in samples if row["value"] is not None]
    if not points:
        return {"status": "not_observed", "samples": len(samples)}
    if len(points) == 1:
        return {"status": "single_observation", "samples": 1,
                "value": points[0]["value"],
                "observed_at": points[0]["observed_at"]}
    first, last = points[0], points[-1]
    return {"status": "endpoint_difference_only", "samples": len(points),
            "start_value": first["value"], "end_value": last["value"],
            "difference": last["value"] - first["value"],
            "start_observed_at": first["observed_at"],
            "end_observed_at": last["observed_at"],
            "monotonic_nondecreasing": all(
                b["value"] >= a["value"] for a, b in zip(points, points[1:])),
            "note": "Not a verified increment; reset, rollover and semantics unresolved."}
