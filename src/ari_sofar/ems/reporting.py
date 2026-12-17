"""Comparative research metrics, history points and event-window analysis."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import statistics
import threading
from typing import Any

from .analysis import PHASES, analyze_frame_phases
from .models import MeasurementFrame, finite_number, parse_timestamp


def _ensure_frame(value) -> MeasurementFrame:
    if isinstance(value, MeasurementFrame):
        return value
    if isinstance(value, dict):
        return MeasurementFrame.from_dict(value)
    raise TypeError("Expected MeasurementFrame or serialized frame dict")


def _value(frame: MeasurementFrame, name: str):
    return frame.usable_value(name)


def frame_metrics(frame: MeasurementFrame, *, noise_threshold_w: float = 10.0) -> dict[str, Any]:
    frame = _ensure_frame(frame)
    phase = analyze_frame_phases(frame, noise_threshold_w=noise_threshold_w)
    battery = _value(frame, "battery_power_w")
    pv = _value(frame, "pv_power_w")
    phase_powers = phase.get("phase_powers_w") or {}
    return {
        "timestamp": frame.reference_time,
        "cycle_id": frame.cycle_id,
        "cycle_started_at": frame.cycle_started_at,
        "cycle_completed_at": frame.cycle_completed_at,
        "validation_status": frame.validation.status if frame.validation else None,
        "pcc_l1_active_power_w": phase_powers.get("l1"),
        "pcc_l2_active_power_w": phase_powers.get("l2"),
        "pcc_l3_active_power_w": phase_powers.get("l3"),
        "pcc_total_w": _value(frame, "pcc_active_power_total_w"),
        "pcc_phase_sum_w": phase.get("p_total_w"),
        "pcc_positive_phase_power_w": phase.get("p_import_w"),
        "pcc_negative_phase_power_w": phase.get("p_export_w"),
        "pcc_opposing_power_w": phase.get("p_opposing_w"),
        "pcc_phase_spread_w": phase.get("p_phase_spread_w"),
        "phase_cancellation": phase.get("phase_cancellation"),
        "phase_cancellation_status": phase.get("cancellation_status"),
        "simultaneous_import_export": phase.get("simultaneous_import_export"),
        "phase_analysis": phase,
        "inverter_l1_active_power_w": _value(frame, "l1_active_power_w"),
        "inverter_l2_active_power_w": _value(frame, "l2_active_power_w"),
        "inverter_l3_active_power_w": _value(frame, "l3_active_power_w"),
        "inverter_active_power_total_w": _value(frame, "inverter_active_power_total_w"),
        "battery_power_w": battery,
        "battery_charge_power_w": (max(battery, 0.0) if battery is not None else None),
        "battery_discharge_power_w": (max(-battery, 0.0) if battery is not None else None),
        "pv_power_w": pv,
        "load_power_w": _value(frame, "load_power_w"),
        "load_active_power_total_w": _value(frame, "load_active_power_total_w"),
        "load_l1_active_power_w": _value(frame, "load_l1_active_power_w"),
        "load_l2_active_power_w": _value(frame, "load_l2_active_power_w"),
        "load_l3_active_power_w": _value(frame, "load_l3_active_power_w"),
        "dc_bus_voltage_v": _value(frame, "dc_bus_voltage_v"),
        "battery_soc_pct": _value(frame, "battery_soc_pct"),
        "battery_temperature_c": _value(frame, "battery_temperature_c"),
        "inverter_operating_state": _value(frame, "inverter_operating_state"),
        "energy_management_mode": _value(frame, "energy_management_mode"),
    }


_FRAME_METRICS_CACHE: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
_FRAME_METRICS_CACHE_LOCK = threading.Lock()
_FRAME_METRICS_CACHE_MAX = 12000


def _cached_frame_metrics(store, device_id: str, *, start: str | None = None,
                          end: str | None = None, limit: int = 5000,
                          after_frame_id: int | None = None,
                          noise_threshold_w: float = 10.0):
    """Return (frame metadata, metrics) pairs, decoding frame JSON once.

    Stored research frames are append-only and immutable, so decoded metrics can
    be reused across periodic history/comparison requests. The cache is keyed by
    database path, frame identity/timestamp and noise threshold, and bounded.
    """
    records = store.frame_index(device_id, start=start, end=end, limit=limit,
                                after_frame_id=after_frame_id)
    path = getattr(store, "path", id(store))
    noise = float(noise_threshold_w)
    metrics_by_id: dict[int, dict[str, Any]] = {}
    missing = []
    keys: dict[int, tuple] = {}
    for record in records:
        key = (path, record["frame_id"], record["reference_time"], noise)
        keys[record["frame_id"]] = key
        with _FRAME_METRICS_CACHE_LOCK:
            cached = _FRAME_METRICS_CACHE.get(key)
            if cached is not None:
                _FRAME_METRICS_CACHE.move_to_end(key)
        if cached is not None:
            metrics_by_id[record["frame_id"]] = cached
        else:
            missing.append(record)
    if missing:
        payloads = store.frame_payloads([item["frame_id"] for item in missing])
        for record in missing:
            payload = payloads.get(record["frame_id"])
            if payload is None:
                continue
            metrics = frame_metrics(_ensure_frame(payload),
                                    noise_threshold_w=noise)
            key = keys[record["frame_id"]]
            with _FRAME_METRICS_CACHE_LOCK:
                _FRAME_METRICS_CACHE[key] = metrics
                _FRAME_METRICS_CACHE.move_to_end(key)
                while len(_FRAME_METRICS_CACHE) > _FRAME_METRICS_CACHE_MAX:
                    _FRAME_METRICS_CACHE.popitem(last=False)
            metrics_by_id[record["frame_id"]] = metrics
    return [(record, metrics_by_id[record["frame_id"]]) for record in records
            if record["frame_id"] in metrics_by_id]


def _frame_firmware(store, records) -> str | None:
    if not records:
        return None
    for record, _metrics in records:
        payloads = store.frame_payloads([record["frame_id"]])
        payload = payloads.get(record["frame_id"])
        if payload:
            return payload.get("metadata", {}).get("device_firmware")
    return None


COMPACT_METRIC_KEYS = (
    "timestamp", "cycle_id", "cycle_started_at", "cycle_completed_at",
    "validation_status", "pcc_l1_active_power_w", "pcc_l2_active_power_w",
    "pcc_l3_active_power_w", "pcc_total_w", "pcc_phase_sum_w",
    "pcc_positive_phase_power_w", "pcc_negative_phase_power_w",
    "pcc_opposing_power_w", "pcc_phase_spread_w", "phase_cancellation",
    "phase_cancellation_status", "simultaneous_import_export",
    "inverter_l1_active_power_w", "inverter_l2_active_power_w",
    "inverter_l3_active_power_w", "inverter_active_power_total_w",
    "battery_power_w", "battery_charge_power_w", "battery_discharge_power_w",
    "pv_power_w", "dc_bus_voltage_v", "battery_soc_pct",
    "battery_temperature_c", "inverter_operating_state",
    "energy_management_mode", "load_power_w",
    "load_active_power_total_w", "load_l1_active_power_w",
    "load_l2_active_power_w", "load_l3_active_power_w",
)


def compact_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    return {key: metrics.get(key) for key in COMPACT_METRIC_KEYS}


def _aggregate(values: list[float | int]) -> dict[str, Any] | None:
    clean = [float(value) for value in values if finite_number(value)]
    if not clean:
        return None
    return {
        "count": len(clean),
        "mean": statistics.fmean(clean),
        "median": statistics.median(clean),
        "min": min(clean),
        "max": max(clean),
    }


_METRIC_NAMES = (
    "pcc_total_w", "pcc_l1_active_power_w", "pcc_l2_active_power_w",
    "pcc_l3_active_power_w", "inverter_l1_active_power_w",
    "inverter_l2_active_power_w", "inverter_l3_active_power_w",
    "inverter_active_power_total_w", "pcc_positive_phase_power_w",
    "pcc_negative_phase_power_w", "pcc_opposing_power_w", "pcc_phase_spread_w",
    "phase_cancellation", "battery_power_w", "battery_charge_power_w",
    "battery_discharge_power_w", "pv_power_w", "dc_bus_voltage_v",
    "battery_soc_pct", "battery_temperature_c",
    "load_power_w", "load_active_power_total_w",
    "load_l1_active_power_w", "load_l2_active_power_w",
    "load_l3_active_power_w",
)


def _metric_points(frames: list[dict[str, Any]], *,
                   noise_threshold_w: float, compact: bool = False) -> list[dict[str, Any]]:
    points = []
    for record in frames:
        frame = record.get("frame")
        if frame is None:
            frame = MeasurementFrame.from_dict(record.get("frame_json"))
        metrics = frame_metrics(_ensure_frame(frame),
                                noise_threshold_w=noise_threshold_w)
        points.append(compact_metrics(metrics) if compact else metrics)
    return points


def _aggregate_points(points: list[dict[str, Any]], *,
                      include_points: bool = False) -> dict[str, Any]:
    aggregates = {}
    for name in _METRIC_NAMES:
        values = [point.get(name) for point in points]
        present = [value for value in values if finite_number(value)]
        if present:
            aggregates[name] = {
                "available_count": len(present),
                "missing_count": len(points) - len(present),
                **_aggregate(present),
            }
        else:
            aggregates[name] = {
                "available_count": 0, "missing_count": len(points),
                "mean": None, "median": None, "min": None, "max": None,
            }
    timestamps = sorted(point["timestamp"] for point in points
                        if point.get("timestamp"))
    result = {
        "frame_count": len(points),
        "first_frame_at": timestamps[0] if timestamps else None,
        "last_frame_at": timestamps[-1] if timestamps else None,
        "metrics": aggregates,
        "points_included": bool(include_points),
        "phase_cancellation_available_count": sum(
            1 for point in points
            if finite_number(point.get("phase_cancellation"))),
    }
    if include_points:
        result["points"] = points
    return result


def _window_metrics(frames: list[dict[str, Any]], *, noise_threshold_w: float,
                    compact: bool = False) -> dict[str, Any]:
    points = _metric_points(frames, noise_threshold_w=noise_threshold_w,
                            compact=compact)
    return _aggregate_points(points, include_points=not compact)


def _hypothetical_summary(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    by_strategy: dict[str, dict[str, Any]] = {}
    for item in decisions:
        strategy_id = item["strategy_id"]
        entry = by_strategy.setdefault(strategy_id, {
            "strategy_id": strategy_id,
            "strategy_version": item["strategy_version"],
            "decision_count": 0,
            "validity_counts": {},
            "constraint_status_counts": {},
            "proposed_gdes_w": [],
            "proposed_blo_w": [],
            "proposed_bup_w": [],
            "adjusted_gdes_w": [],
            "adjusted_blo_w": [],
            "adjusted_bup_w": [],
        })
        entry["decision_count"] += 1
        entry["validity_counts"][item["validity_status"]] = (
            entry["validity_counts"].get(item["validity_status"], 0) + 1)
        entry["constraint_status_counts"][item["constraint_status"]] = (
            entry["constraint_status_counts"].get(item["constraint_status"], 0) + 1)
        for source_key, key in (("proposed", "proposed"), ("adjusted", "adjusted")):
            target = item.get(source_key)
            if not isinstance(target, dict):
                continue
            for field in ("gdes_w", "blo_w", "bup_w"):
                value = target.get(field)
                if finite_number(value):
                    entry[f"{key}_{field}"].append(value)
    for entry in by_strategy.values():
        for field in ("proposed_gdes_w", "proposed_blo_w", "proposed_bup_w",
                      "adjusted_gdes_w", "adjusted_blo_w", "adjusted_bup_w"):
            entry[field] = _aggregate(entry[field])
    return by_strategy


def comparison_report(store, device_a: str, device_b: str, *,
                      start: str | None = None, end: str | None = None,
                      noise_threshold_w: float = 10.0,
                      save: bool = False) -> dict[str, Any]:
    """Compare stored EMS frames/decisions for two devices; no causality claim."""
    records_a = _cached_frame_metrics(store, device_a, start=start, end=end,
                                      limit=5000,
                                      noise_threshold_w=noise_threshold_w)
    records_b = _cached_frame_metrics(store, device_b, start=start, end=end,
                                      limit=5000,
                                      noise_threshold_w=noise_threshold_w)
    points_a = [compact_metrics(metrics) for _record, metrics in records_a]
    points_b = [compact_metrics(metrics) for _record, metrics in records_b]
    metrics_a = _aggregate_points(points_a)
    metrics_b = _aggregate_points(points_b)
    decisions_a = store.decision_history(device_a, start=start, end=end,
                                         limit=5000, compact=True)
    decisions_b = store.decision_history(device_b, start=start, end=end,
                                         limit=5000, compact=True)
    if start is None:
        starts = [value for value in (metrics_a["first_frame_at"],
                                      metrics_b["first_frame_at"]) if value]
        start = min(starts) if starts else None
    if end is None:
        ends = [value for value in (metrics_a["last_frame_at"],
                                    metrics_b["last_frame_at"]) if value]
        end = max(ends) if ends else None
    overlap_start = None
    overlap_end = None
    overlap_points_a = []
    overlap_points_b = []
    if metrics_a["first_frame_at"] and metrics_a["last_frame_at"] and \
            metrics_b["first_frame_at"] and metrics_b["last_frame_at"]:
        a0 = parse_timestamp(metrics_a["first_frame_at"])
        a1 = parse_timestamp(metrics_a["last_frame_at"])
        b0 = parse_timestamp(metrics_b["first_frame_at"])
        b1 = parse_timestamp(metrics_b["last_frame_at"])
        o0, o1 = max(a0, b0), min(a1, b1)
        if o1 >= o0:
            overlap_start, overlap_end = o0.isoformat(), o1.isoformat()
            overlap_points_a = [
                point for point in points_a
                if point.get("timestamp") and
                o0 <= parse_timestamp(point["timestamp"]) <= o1]
            overlap_points_b = [
                point for point in points_b
                if point.get("timestamp") and
                o0 <= parse_timestamp(point["timestamp"]) <= o1]
    overlapping = bool(overlap_start and overlap_points_a and overlap_points_b)
    if overlapping:
        ia = _aggregate_points(overlap_points_a)
        ib = _aggregate_points(overlap_points_b)
    else:
        ia = {"metrics": {}}
        ib = {"metrics": {}}
    metric_comparison = {}
    for name in _METRIC_NAMES:
        if not overlapping:
            metric_comparison[name] = {
                "comparison_status": "not_comparable_no_overlapping_frames",
                "device_a": metrics_a["metrics"][name],
                "device_b": metrics_b["metrics"][name],
                "difference_a_minus_b": None,
            }
            continue
        a_value = ia["metrics"].get(name, {}).get("mean")
        b_value = ib["metrics"].get(name, {}).get("mean")
        if not finite_number(a_value) or not finite_number(b_value):
            metric_comparison[name] = {
                "comparison_status": "not_comparable_missing_measurement",
                "device_a": metrics_a["metrics"][name],
                "device_b": metrics_b["metrics"][name],
                "difference_a_minus_b": None,
                "overlap_available": {
                    "device_a_available": finite_number(a_value),
                    "device_b_available": finite_number(b_value)},
            }
        else:
            metric_comparison[name] = {
                "comparison_status": "compared_descriptive_only_not_causal",
                "device_a": metrics_a["metrics"][name],
                "device_b": metrics_b["metrics"][name],
                "overlap_mean_device_a": a_value,
                "overlap_mean_device_b": b_value,
                "difference_a_minus_b": a_value - b_value,
            }
    firmware_a = _frame_firmware(store, records_a)
    firmware_b = _frame_firmware(store, records_b)
    limitations = []
    if not records_a:
        limitations.append(f"no_ems_frames_for_{device_a}")
    if not records_b:
        limitations.append(f"no_ems_frames_for_{device_b}")
    if not overlapping and records_a and records_b:
        limitations.append("no_overlapping_measurement_timestamps")
    if firmware_a and firmware_b and firmware_a != firmware_b:
        limitations.append("firmware_strings_differ")
    report = {
        "research_only": True,
        "shadow_only": True,
        "physical_control": False,
        "causality_claim": "none; descriptive comparison only",
        "device_a": device_a,
        "device_b": device_b,
        "start": start,
        "end": end,
        "noise_threshold_w": noise_threshold_w,
        "devices": {
            device_a: {
                "summary": metrics_a,
                "hypothetical_targets": _hypothetical_summary(decisions_a),
                "decision_count": len(decisions_a),
                "firmware": firmware_a,
            },
            device_b: {
                "summary": metrics_b,
                "hypothetical_targets": _hypothetical_summary(decisions_b),
                "decision_count": len(decisions_b),
                "firmware": firmware_b,
            },
        },
        "overlap": {
            "overlapping": overlapping,
            "start": overlap_start, "end": overlap_end,
            "device_a_frame_count": len(overlap_points_a),
            "device_b_frame_count": len(overlap_points_b),
        },
        "metrics": metric_comparison,
        "limitations": limitations,
        "sign_conventions": {
            "pcc": "positive import / negative export",
            "battery": "positive charging / negative discharging",
            "pv": "positive generation",
            "inverter_ac": "positive delivered towards AC system",
        },
        "measurement_boundaries": (
            "PCC phase powers are not interchangeable with inverter terminal "
            "phase powers; phase cancellation is descriptive only"),
    }
    if save and start and end:
        report["comparison_id"] = store.save_comparison(
            device_a=device_a, device_b=device_b, start_at=start, end_at=end,
            report=report)
    return report


def analyze_event_window(store, annotation_id: int, *,
                         pre_seconds: float = 60.0, post_seconds: float = 120.0,
                         noise_threshold_w: float = 10.0) -> dict[str, Any]:
    annotation = store.annotation(annotation_id)
    if annotation is None:
        raise ValueError("Unknown EMS annotation")
    start = parse_timestamp(annotation["start_at"])
    end = parse_timestamp(annotation["end_at"])
    if start is None or end is None:
        raise ValueError("Annotation timestamps are invalid")
    window_start = (start - timedelta(seconds=pre_seconds)).isoformat()
    window_end = (end + timedelta(seconds=post_seconds)).isoformat()
    frames = store.frames(annotation["device_id"], start=window_start,
                          end=window_end, limit=5000)
    points = []
    for record in frames:
        metrics = frame_metrics(_ensure_frame(record["frame"]),
                                noise_threshold_w=noise_threshold_w)
        point_time = parse_timestamp(metrics["timestamp"])
        if point_time is None:
            continue
        points.append((point_time, metrics))
    baseline = [metrics for point_time, metrics in points
                if point_time < start]
    during = [metrics for point_time, metrics in points
              if start <= point_time <= end]
    after = [metrics for point_time, metrics in points
             if point_time > end]
    limitations = []
    if len(baseline) < 1:
        limitations.append("insufficient_pre_event_baseline_frames")
    if len(during) < 1:
        limitations.append("insufficient_during_event_frames")
    if len(after) < 1:
        limitations.append("insufficient_post_event_frames")
    if len(points) < 3:
        limitations.append("insufficient_frames_for_response_latency_analysis")

    tracked = ("pcc_total_w", "pcc_l1_active_power_w", "pcc_l2_active_power_w",
               "pcc_l3_active_power_w", "battery_power_w", "pv_power_w",
               "pcc_phase_spread_w", "phase_cancellation", "dc_bus_voltage_v")

    def mean_of(rows, name):
        values = [row.get(name) for row in rows if finite_number(row.get(name))]
        return statistics.fmean(values) if values else None

    baseline_means = {name: mean_of(baseline, name) for name in tracked}
    during_means = {name: mean_of(during, name) for name in tracked}
    after_means = {name: mean_of(after, name) for name in tracked}
    changes = {}
    for name in tracked:
        if baseline_means[name] is None or during_means[name] is None:
            changes[name] = None
        else:
            changes[name] = during_means[name] - baseline_means[name]
    latency = None
    latency_detail = None
    if baseline_means["pcc_total_w"] is not None and len(during) >= 1:
        threshold = max(20.0, abs(baseline_means["pcc_total_w"]) * 0.1)
        candidates = [(point_time, row) for point_time, row in points
                      if point_time >= start and finite_number(row.get("pcc_total_w"))
                      and abs(row["pcc_total_w"] - baseline_means["pcc_total_w"]) > threshold]
        if candidates:
            first_time = candidates[0][0]
            latency = (first_time - start).total_seconds()
            latency_detail = {
                "metric": "pcc_total_w",
                "threshold_w": threshold,
                "basis": "first_frame_exceeding_baseline_threshold",
                "acquisition_resolution_limited": True,
                "observed_threshold_crossing_frame_at": first_time.isoformat(),
            }
        else:
            latency_detail = {
                "metric": "pcc_total_w", "threshold_w": threshold,
                "status": "no_threshold_crossing_observed",
            }
    settling = None
    if during:
        values = [row.get("pcc_total_w") for row in during
                  if finite_number(row.get("pcc_total_w"))]
        if len(values) >= 2:
            settling = {
                "metric": "pcc_total_w",
                "during_mean_w": mean_of(during, "pcc_total_w"),
                "during_stddev_w": statistics.pstdev(values),
                "during_range_w": max(values) - min(values),
                "post_mean_w": after_means["pcc_total_w"],
                "basis": "descriptive_frame_statistics_not_control_loop",
            }
    return {
        "annotation": annotation,
        "research_only": True,
        "shadow_only": True,
        "physical_control": False,
        "window": {"start": window_start, "end": window_end,
                   "event_start": annotation["start_at"],
                   "event_end": annotation["end_at"],
                   "pre_seconds": pre_seconds, "post_seconds": post_seconds},
        "frame_counts": {"total": len(points), "baseline": len(baseline),
                         "during": len(during), "after": len(after)},
        "baseline_means": baseline_means,
        "during_means": during_means,
        "after_means": after_means,
        "changes_during_minus_baseline": changes,
        "response_latency_s": latency,
        "response_latency_detail": latency_detail,
        "settling_behaviour": settling,
        "residual_phase_imbalance": {
            "phase_spread_mean_w": during_means["pcc_phase_spread_w"],
            "phase_cancellation_mean": during_means["phase_cancellation"],
            "basis": "descriptive_during_event_frames",
        },
        "limitations": limitations,
        "causality_claim": "none; event-window descriptive analysis only",
    }


def history_points(store, device_id: str, *, start: str | None = None,
                   end: str | None = None, limit: int = 500,
                   noise_threshold_w: float = 10.0) -> dict[str, Any]:
    frames = store.frames(device_id, start=start, end=end, limit=limit)
    points = []
    decisions_by_frame: dict[int, list[dict[str, Any]]] = {}
    for record in frames:
        frame_id = record["frame_id"]
        if frame_id not in decisions_by_frame:
            decisions_by_frame[frame_id] = []
        points.append({
            "frame_id": frame_id, "session_id": record["session_id"],
            "cycle_id": record["cycle_id"],
            "timestamp": record["reference_time"],
            "validation_status": record["validation_status"],
            "metrics": frame_metrics(record["frame"],
                                     noise_threshold_w=noise_threshold_w),
            "decisions": decisions_by_frame[frame_id],
        })
    # Attach decisions in chronological order grouped by frame.
    for point in points:
        rows = store.latest_decisions(device_id, frame_id=point["frame_id"])
        point["decisions"] = [
            {
                "strategy_id": item["strategy_id"],
                "strategy_version": item["strategy_version"],
                "decision_timestamp": item["decision_timestamp"],
                "validity_status": item["validity_status"],
                "constraint_status": item["constraint_status"],
                "constraint_feasibility": item["constraint_feasibility"],
                "reason": item["reason"],
                "objective": item["objective"],
                "proposed": item["proposed"],
                "adjusted": item["adjusted"],
                "effective_target": item["effective_target"],
                "limitations": item["limitations"],
                "diagnostic": item["diagnostic"],
                "simulation": item["simulation"],
            }
            for item in rows]
    return {
        "device_id": device_id,
        "start": start, "end": end,
        "point_count": len(points),
        "points": points,
        "note": ("Exact stored EMS research frames and decisions; no resampling "
                 "or interpolation; gaps preserved"),
    }


def compact_history_points(store, device_id: str, *, start: str | None = None,
                           end: str | None = None, limit: int = 500,
                           noise_threshold_w: float = 10.0,
                           strategy_ids: list[str] | None = None,
                           after_frame_id: int | None = None) -> dict[str, Any]:
    """Compact history chart payload without full decision diagnostics."""
    records = _cached_frame_metrics(store, device_id, start=start, end=end,
                                    limit=limit, after_frame_id=after_frame_id,
                                    noise_threshold_w=noise_threshold_w)
    frame_ids = [record["frame_id"] for record, _metrics in records]
    decisions = store.compact_decisions_for_frames(frame_ids,
                                                   strategy_ids=strategy_ids)
    points = []
    for record, metrics in records:
        points.append({
            "frame_id": record["frame_id"],
            "session_id": record["session_id"],
            "cycle_id": record["cycle_id"],
            "timestamp": record["reference_time"],
            "validation_status": record["validation_status"],
            "metrics": compact_metrics(metrics),
            "decisions": decisions.get(record["frame_id"], []),
        })
    return {
        "device_id": device_id, "start": start, "end": end,
        "point_count": len(points), "points": points,
        "payload_contract": "ems_history_compact_v1",
        "incremental_after_frame_id": after_frame_id,
        "limit": int(limit),
        "limit_reached": len(records) >= int(limit),
        "last_frame_id": max(frame_ids) if frame_ids else None,
        "note": ("Exact stored EMS research frames/decisions compact view; no "
                 "resampling or interpolation; gaps preserved"),
    }
