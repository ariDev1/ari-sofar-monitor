"""Local research record and stage evaluation for supervised presets.

The record is written next to the production databases using the existing
persisted measurement infrastructure (read-only SQLite snapshot) plus the
stage samples, command/readback evidence and audit events of the supervised
experiment.  It never opens a transport, polls a device or changes acquisition.

Historical stages are evaluated over separate windows: the initial fresh
response, the settling interval, the first 30 s and 60 s, every one-minute
interval of the historical hold and the complete settled interval.  Missing
samples remain missing and are never interpolated.  The six outcome
dimensions are kept explicitly distinct; the independent physical energy
balance remains unevaluated unless independent evidence is supplied.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
from typing import Any, Mapping, Sequence

from ari_sofar.ems.models import parse_timestamp

RECORD_CONTRACT = "control_preset_research_record_v1"
EVALUATION_CONTRACT = "control_preset_historical_stage_evaluation_v1"

OUTCOME_KEYS = (
    "A_historical_register_settings_and_timing_reproduced",
    "B_historical_battery_charging_response",
    "C_historical_inverter_ac_operating_point",
    "D_historical_pcc_operating_point",
    "E_historical_phase_specific_distribution",
    "F_independent_physical_energy_balance",
)

DEFAULT_TOLERANCE_W = {
    "battery_power_w": 20.0,
    "inverter_active_power_total_w": 20.0,
    "pcc_active_power_total_w": 20.0,
    "inverter_phase_w": 25.0,
    "pcc_phase_w": 25.0,
}

SUMMARY_METRICS = (
    "battery_power_w",
    "battery_voltage_v",
    "battery_current_a",
    "battery_v_i_w",
    "inverter_active_power_total_w",
    "inverter_l1_active_power_w",
    "inverter_l2_active_power_w",
    "inverter_l3_active_power_w",
    "pcc_active_power_total_w",
    "pcc_l1_active_power_w",
    "pcc_l2_active_power_w",
    "pcc_l3_active_power_w",
    "pcc_mean_current_a",
    "pcc_apparent_total_vi_va",
    "pcc_pf_calc_total",
    "load_active_power_total_w",
    "load_power_w",
    "pv_power_w",
    "pv1_power_w",
    "pv2_power_w",
    "dc_bus_voltage_v",
    "battery_soc_pct",
    "battery_temperature_c",
    "residual_p_w",
    "residual_vi_w",
)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _sample_time(sample: Mapping[str, Any]) -> datetime | None:
    for key in ("observed_at", "cycle_completed_at", "cycle_started_at"):
        stamp = parse_timestamp(sample.get(key))
        if stamp is not None:
            return stamp
    return None


def _stat_block(values: Sequence[Any]) -> dict[str, Any]:
    valid = []
    missing = 0
    for value in values:
        number = _finite(value)
        if number is None:
            missing += 1
        else:
            valid.append(number)
    if not valid:
        return {
            "n": 0,
            "missing": missing,
            "mean": None,
            "median": None,
            "min": None,
            "max": None,
            "std": None,
        }
    return {
        "n": len(valid),
        "missing": missing,
        "mean": round(statistics.fmean(valid), 4),
        "median": round(statistics.median(valid), 4),
        "min": round(min(valid), 4),
        "max": round(max(valid), 4),
        "std": round(statistics.stdev(valid), 4) if len(valid) > 1 else 0.0,
    }


def summarize_samples(samples: Sequence[Mapping[str, Any]], *,
                      start: datetime | None = None,
                      end: datetime | None = None,
                      include_metrics: Sequence[str] = SUMMARY_METRICS
                      ) -> dict[str, Any]:
    """Summarize fresh samples in [start, end) preserving missingness."""
    selected = []
    for sample in samples:
        stamp = _sample_time(sample)
        if stamp is None:
            continue
        if start is not None and stamp < start:
            continue
        if end is not None and stamp >= end:
            continue
        selected.append(sample)
    values = sample.get("values") if selected else {}
    keys = list(include_metrics)
    if selected:
        for key in sorted(set().union(*(set((item.get("values") or {}).keys())
                                       for item in selected))):
            if key not in keys:
                keys.append(key)
    metrics = {}
    for key in keys:
        block = _stat_block([
            ((item.get("values") or {}).get(key)) for item in selected])
        if block["n"] or block["missing"]:
            metrics[key] = block
    first = selected[0] if selected else None
    last = selected[-1] if selected else None
    duration = None
    if first is not None and last is not None:
        t1, t2 = _sample_time(first), _sample_time(last)
        if t1 is not None and t2 is not None:
            duration = round(max(0.0, (t2 - t1).total_seconds()), 3)
    return {
        "sample_count": len(selected),
        "missing_sample_count": len(samples) - len(selected),
        "first_sample_at": (_sample_time(first).isoformat()
                            if first is not None and _sample_time(first) else None),
        "last_sample_at": (_sample_time(last).isoformat()
                           if last is not None and _sample_time(last) else None),
        "first_cycle_id": first.get("cycle_id") if first else None,
        "last_cycle_id": last.get("cycle_id") if last else None,
        "duration_s": duration,
        "metrics": metrics,
    }


def _metric_mean(summary: Mapping[str, Any] | None, key: str) -> float | None:
    if not isinstance(summary, Mapping):
        return None
    block = (summary.get("metrics") or {}).get(key)
    if not isinstance(block, Mapping):
        return None
    return _finite(block.get("mean"))


def _reference_value(reference: Mapping[str, Any], key: str) -> float | None:
    metrics = reference.get("metrics") if isinstance(reference, Mapping) else None
    if not isinstance(metrics, Mapping):
        metrics = reference
    return _finite(metrics.get(key)) if isinstance(metrics, Mapping) else None


def _all_metrics_settled(sample: Mapping[str, Any],
                         reference: Mapping[str, Any],
                         tolerances: Mapping[str, float]) -> bool:
    values = sample.get("values") or {}
    pv = values.get("pv_power_w")
    if pv is not None and abs(float(pv)) > 0.1:
        return False
    for key, tol_key in (
            ("battery_power_w", "battery_power_w"),
            ("inverter_active_power_total_w", "inverter_active_power_total_w"),
            ("pcc_active_power_total_w", "pcc_active_power_total_w")):
        ref = _reference_value(reference, key)
        actual = _finite(values.get(key))
        if ref is None:
            continue
        if actual is None or abs(actual - ref) > float(
                tolerances.get(tol_key, DEFAULT_TOLERANCE_W[tol_key])):
            return False
    return True


def evaluate_stage_windows(stage: Mapping[str, Any],
                           stage_definition: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate the stage over separate initial/settling/30/60/minuted windows."""
    samples = list(stage.get("_samples") or stage.get("samples") or [])
    started = parse_timestamp(stage.get("command_started_at") or
                              stage.get("started_at"))
    completed = parse_timestamp(stage.get("hold_ended_at") or
                                stage.get("completed_at"))
    if started is None:
        return {
            "contract": EVALUATION_CONTRACT,
            "available": False,
            "reason": "stage_command_start_unavailable",
            "windows": {},
        }
    if completed is None and samples:
        completed = max((_sample_time(item) for item in samples
                         if _sample_time(item) is not None), default=None)
    if completed is None:
        completed = started
    hold_s = _finite(stage_definition.get("hold_s")) or 0.0
    stage_observed_s = max(0.0, (completed - started).total_seconds())
    # A completed monotonically held stage covers its planned historical
    # duration even when a synthetic test compresses wall-clock waits; a
    # failed/cancelled stage only covers the observed elapsed time.
    if stage.get("hold_satisfied") is True:
        evaluation_duration_s = max(stage_observed_s, hold_s)
    else:
        evaluation_duration_s = min(stage_observed_s, hold_s) if hold_s else stage_observed_s
    reference = stage_definition.get("historical_reference") or {}
    tolerances = dict(DEFAULT_TOLERANCE_W)
    tolerances.update(stage_definition.get("settling_tolerance_w") or {})
    ordered = sorted(
        [item for item in samples if _sample_time(item) is not None],
        key=lambda item: _sample_time(item))

    # 1. Initial response: the first fresh completed cycle after the command.
    initial_sample = next(
        (item for item in ordered if _sample_time(item) >= started), None)
    initial = {
        "available": initial_sample is not None,
        "window_start_s": 0.0,
        "window_end_s": None,
        "first_fresh_response_s": (
            round((_sample_time(initial_sample) - started).total_seconds(), 3)
            if initial_sample is not None else None),
        "sample": (json.loads(json.dumps(initial_sample, default=str))
                   if initial_sample is not None else None),
        "metrics": (summarize_samples([initial_sample], include_metrics=SUMMARY_METRICS)
                    if initial_sample is not None else None),
    }

    # 2. Settling: first cycle satisfying all reference metrics and zero PV.
    settled_index = None
    for index, item in enumerate(ordered):
        if _sample_time(item) < started:
            continue
        if _all_metrics_settled(item, reference, tolerances):
            settled_index = index
            break
    settled_sample = ordered[settled_index] if settled_index is not None else None
    settled_start = _sample_time(settled_sample) if settled_sample is not None else None
    settling = {
        "available": settled_sample is not None,
        "settled_after_s": (
            round((settled_start - started).total_seconds(), 3)
            if settled_start is not None else None),
        "settling_total_interval": (
            summarize_samples(
                [item for item in ordered if _sample_time(item) <= settled_start],
                start=started,
                end=settled_start + timedelta(microseconds=1))
            if settled_sample is not None else None),
        "qualifying_cycle_id": (
            settled_sample.get("cycle_id") if settled_sample is not None else None),
        "metrics_at_settling": (
            summarize_samples([settled_sample]) if settled_sample is not None else None),
    }

    # 3-4. Fixed 30 s and 60 s windows from the command; unavailable for
    # shorter historical holds rather than fabricated.
    fixed = {}
    for seconds in (30, 60):
        end = started + timedelta(seconds=seconds)
        available = evaluation_duration_s + 1e-9 >= seconds
        fixed[f"{seconds}s"] = {
            "available": available,
            "window_start_s": 0.0,
            "window_end_s": seconds,
            "complete": available,
            "summary": (
                summarize_samples(ordered, start=started, end=end)
                if available else None),
            "reason": (None if available else
                       f"historical_hold_{hold_s:g}s_shorter_than_{seconds}s"),
        }

    # 5. One-minute intervals for the full historical hold.
    minute_intervals = []
    minute_count = max(0, int(hold_s // 60))
    if hold_s % 60 > 1e-6:
        minute_count += 1
    for index in range(minute_count):
        start_s = index * 60.0
        end_s = min((index + 1) * 60.0, hold_s)
        available = evaluation_duration_s + 1e-9 >= end_s - 1e-9
        partial_interval = (end_s - start_s) < 60.0 - 1e-6
        minute_intervals.append({
            "interval": index + 1,
            "window_start_s": start_s,
            "window_end_s": end_s,
            "partial_interval": partial_interval,
            "complete": available,
            "summary": summarize_samples(
                ordered,
                start=started + timedelta(seconds=start_s),
                end=started + timedelta(seconds=end_s))
            if available or any(
                start_s <= (_sample_time(item) - started).total_seconds() < end_s
                for item in ordered) else None,
            "reason": (None if available else
                       "historical_hold_ended_before_interval_completion"),
        })

    # 6. Complete settled interval from first settled cycle to the end.
    complete_settled = None
    if settled_start is not None:
        complete_settled = summarize_samples(
            ordered, start=settled_start,
            end=completed + timedelta(microseconds=1))
        complete_settled["started_at"] = settled_start.isoformat()
        complete_settled["ended_at"] = completed.isoformat()
        complete_settled["duration_s"] = round(
            max(0.0, (completed - settled_start).total_seconds()), 3)
        complete_settled["settled_after_s"] = settling["settled_after_s"]

    return {
        "contract": EVALUATION_CONTRACT,
        "available": True,
        "stage_id": stage_definition.get("stage_id") or stage.get("stage_id"),
        "command_started_at": started.isoformat(),
        "hold_ended_at": completed.isoformat(),
        "planned_hold_s": hold_s,
        "observed_duration_s": round(stage_observed_s, 3),
        "evaluated_duration_s": round(evaluation_duration_s, 3),
        "sample_count": len(ordered),
        "windows": {
            "initial_response": initial,
            "settling": settling,
            "first_30s": fixed["30s"],
            "first_60s": fixed["60s"],
            "one_minute_intervals": minute_intervals,
            "complete_settled_interval": complete_settled,
        },
    }


def _compare_mean(summary: Mapping[str, Any] | None, reference: Mapping[str, Any],
                  key: str, tolerance: float) -> dict[str, Any]:
    actual = _metric_mean(summary, key)
    expected = _reference_value(reference, key)
    difference = None if actual is None or expected is None else round(actual - expected, 4)
    matched = (None if difference is None else abs(difference) <= tolerance)
    return {
        "metric": key,
        "actual_mean": actual,
        "historical_reference_mean": expected,
        "difference_actual_minus_historical": difference,
        "tolerance": tolerance,
        "matched": matched,
        "missing_actual": actual is None,
        "missing_reference": expected is None,
    }


def evaluate_historical_outcomes(preset: Mapping[str, Any],
                                 execution: Mapping[str, Any],
                                 *,
                                 independent_evidence: Mapping[str, Any] | None = None
                                 ) -> dict[str, Any]:
    """Return the six distinct historical outcomes plus detailed evidence."""
    stages = list(execution.get("stages") or [])
    definitions = list(preset.get("stages") or [])
    by_id = {item.get("stage_id"): item for item in definitions}
    tolerances = dict(DEFAULT_TOLERANCE_W)
    comparisons = []
    for stage in stages:
        definition = by_id.get(stage.get("stage_id")) or {}
        reference = definition.get("historical_reference") or {}
        evaluation = stage.get("evaluation") or {}
        windows = evaluation.get("windows") or {}
        settled = windows.get("complete_settled_interval")
        stage_tolerances = dict(tolerances)
        stage_tolerances.update(definition.get("settling_tolerance_w") or {})
        comparisons.append({
            "stage_id": stage.get("stage_id"),
            "stage_index": stage.get("index"),
            "battery": _compare_mean(
                settled, reference, "battery_power_w",
                float(stage_tolerances["battery_power_w"])),
            "inverter_total": _compare_mean(
                settled, reference, "inverter_active_power_total_w",
                float(stage_tolerances["inverter_active_power_total_w"])),
            "pcc_total": _compare_mean(
                settled, reference, "pcc_active_power_total_w",
                float(stage_tolerances["pcc_active_power_total_w"])),
            "inverter_phases": [
                _compare_mean(settled, reference, key,
                              float(stage_tolerances["inverter_phase_w"]))
                for key in ("inverter_l1_active_power_w",
                            "inverter_l2_active_power_w",
                            "inverter_l3_active_power_w")],
            "pcc_phases": [
                _compare_mean(settled, reference, key,
                              float(stage_tolerances["pcc_phase_w"]))
                for key in ("pcc_l1_active_power_w",
                            "pcc_l2_active_power_w",
                            "pcc_l3_active_power_w")],
            "pv_window": _compare_mean(settled, reference, "pv_power_w", 0.1),
            "complete_settled_interval_available": settled is not None,
            "reported_residual_p_mean_w": _metric_mean(settled, "residual_p_w"),
            "reported_residual_vi_mean_w": _metric_mean(settled, "residual_vi_w"),
        })

    def all_matched(item_key: str) -> bool:
        if not stages or len(comparisons) != len(stages):
            return False
        checks = []
        for item in comparisons:
            value = item.get(item_key)
            items = value if isinstance(value, list) else [value]
            for entry in items:
                checks.append(entry.get("matched") is True)
        return bool(checks) and all(checks)

    sequence_ok = bool(stages) and all(
        stage.get("status") == "completed" and
        stage.get("command_readback_match") is True and
        stage.get("raw_words_match_expected") is True and
        stage.get("already_at_target") is not True
        for stage in stages)
    timing_ok = bool(stages) and all(
        stage.get("hold_satisfied") is True and
        stage.get("hold_early_advance") is not True
        for stage in stages)
    pv_ok = all(
        (item.get("pv_window") or {}).get("matched") is True
        for item in comparisons)
    battery_ok = all_matched("battery") and pv_ok
    inverter_ok = all_matched("inverter_total")
    pcc_reported_ok = all_matched("pcc_total")
    phases_ok = (all_matched("inverter_phases") and
                 all_matched("pcc_phases"))

    independent_supplied = isinstance(independent_evidence, Mapping) and bool(
        independent_evidence.get("available") or
        independent_evidence.get("verified") is True)
    independent_outcome = (
        bool(independent_evidence.get("energy_balance_verified"))
        if independent_supplied else None)
    reported_residuals = [
        item.get("reported_residual_p_mean_w")
        for item in comparisons
        if item.get("reported_residual_p_mean_w") is not None]

    outcomes = {
        OUTCOME_KEYS[0]: {
            "value": bool(sequence_ok and timing_ok),
            "command_sequence_reproduced": sequence_ok,
            "historical_holding_durations_reproduced": timing_ok,
            "basis": ("FC16 writes with immediate FC03 readback and exact raw "
                      "words in historical order; monotonic holds never advanced "
                      "early and verification time counted inside each hold."),
        },
        OUTCOME_KEYS[1]: {
            "value": bool(battery_ok),
            "basis": ("SOFAR-reported battery power within ±20 W of the historical "
                      "settled interval for every stage; independent DC battery "
                      "metering is not available."),
            "independent_dc_measurement_available": False,
        },
        OUTCOME_KEYS[2]: {
            "value": bool(inverter_ok),
            "basis": ("SOFAR-reported inverter AC total power within ±20 W of "
                      "the historical settled interval for every stage; independent "
                      "AC terminal metering is not available."),
            "independent_ac_measurement_available": False,
        },
        OUTCOME_KEYS[3]: {
            "value": bool(pcc_reported_ok),
            "basis": ("SOFAR-reported PCC total power within ±20 W of the "
                      "historical settled interval for every stage. This is the "
                      "reported register chain only; independent PCC/grid import "
                      "and favorable zero-grid operation were not established."),
            "independent_pcc_measurement_available": False,
            "grid_power_optimization_claimed": False,
        },
        OUTCOME_KEYS[4]: {
            "value": bool(phases_ok),
            "basis": ("SOFAR-reported inverter and PCC per-phase active power "
                      "within ±25 W of the historical settled interval; reported "
                      "Q/S/PF register limitations remain preserved and phases "
                      "were not independently metered."),
            "independent_phase_measurement_available": False,
        },
        OUTCOME_KEYS[5]: {
            "value": independent_outcome,
            "evaluated": independent_supplied,
            "independent_evidence": dict(independent_evidence)
            if independent_supplied else None,
            "basis": ("Not evaluated: no synchronized independent AC/DC energy "
                      "balance evidence is available. The reported SOFAR residual "
                      "P_battery + P_inverter - P_PV is retained descriptively, "
                      "not as an independent energy balance."
                      if not independent_supplied else
                      "Evaluated only against the supplied independent evidence."),
            "reported_residual_p_means_w": reported_residuals,
        },
    }
    return {
        "contract": EVALUATION_CONTRACT,
        "outcomes": outcomes,
        "comparisons": comparisons,
        "outcome_keys": list(OUTCOME_KEYS),
        "independent_physical_energy_balance_evaluated": independent_supplied,
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_jsonl_gz(path: Path, rows: Sequence[Mapping[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            with io.TextIOWrapper(gz, encoding="utf-8") as text:
                for row in rows:
                    text.write(json.dumps(dict(row), ensure_ascii=False,
                                          sort_keys=True, default=str) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return len(rows)


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False,
                   default=str) + "\n", encoding="utf-8")
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    os.replace(temp, path)


def _sqlite_rows(db_path: Path, query: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    con = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True,
                          timeout=30.0)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only=ON")
        return [dict(row) for row in con.execute(query, tuple(params))]
    finally:
        con.close()


def export_measurement_window(*, record_dir: Path, measurement_db: str | Path,
                              device_id: str, start: datetime, end: datetime,
                              control_audit_db: str | Path | None = None,
                              system_log_db: str | Path | None = None,
                              audit_session_id: str | None = None,
                              auxiliary_hours_before: float = 1.0) -> dict[str, Any]:
    """Preserve raw persisted telemetry rows for the window (read-only)."""
    telemetry = record_dir / "telemetry"
    audit_dir = record_dir / "audit"
    telemetry.mkdir(parents=True, exist_ok=True, mode=0o700)
    audit_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    start_s = start.astimezone(timezone.utc).isoformat()
    end_s = end.astimezone(timezone.utc).isoformat()
    aux_start = (start - timedelta(hours=float(auxiliary_hours_before))
                 ).astimezone(timezone.utc).isoformat()
    db = Path(measurement_db)
    con = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True, timeout=30.0)
    con.row_factory = sqlite3.Row
    counts: dict[str, int] = {}
    try:
        con.execute("PRAGMA query_only=ON")
        cycles = [dict(row) for row in con.execute(
            "SELECT * FROM cycles WHERE device_id=? AND started_at>=? "
            "AND started_at<=? ORDER BY started_at, cycle_id",
            (device_id, start_s, end_s))]
        counts["cycles"] = _write_jsonl_gz(
            telemetry / "cycles.jsonl.gz", cycles)
        cycle_ids = [row.get("cycle_id") for row in cycles if row.get("cycle_id")]
        measurements = []
        blocks = []
        for offset in range(0, len(cycle_ids), 500):
            chunk = cycle_ids[offset:offset + 500]
            marks = ",".join("?" for _ in chunk)
            measurements.extend(dict(row) for row in con.execute(
                f"SELECT * FROM measurements WHERE device_id=? AND cycle_id IN ({marks}) "
                "ORDER BY measurement_id", (device_id, *chunk)))
            blocks.extend(dict(row) for row in con.execute(
                f"SELECT * FROM blocks WHERE device_id=? AND cycle_id IN ({marks}) "
                "ORDER BY block_id", (device_id, *chunk)))
        counts["measurements"] = _write_jsonl_gz(
            telemetry / "measurements.jsonl.gz", measurements)
        counts["blocks"] = _write_jsonl_gz(
            telemetry / "blocks.jsonl.gz", blocks)
        snapshots = [dict(row) for row in con.execute(
            "SELECT * FROM auxiliary_snapshots WHERE device_id=? AND "
            "((completed_at>=? AND completed_at<=?) OR "
            "(started_at>=? AND started_at<=?)) ORDER BY started_at",
            (device_id, aux_start, end_s, aux_start, end_s))]
        snapshot_ids = [row.get("snapshot_id") for row in snapshots
                        if row.get("snapshot_id")]
        aux_blocks = []
        aux_values = []
        for offset in range(0, len(snapshot_ids), 500):
            chunk = snapshot_ids[offset:offset + 500]
            marks = ",".join("?" for _ in chunk)
            aux_blocks.extend(dict(row) for row in con.execute(
                f"SELECT * FROM auxiliary_blocks WHERE snapshot_id IN ({marks}) "
                "ORDER BY block_id", tuple(chunk)))
        block_ids = [row.get("block_id") for row in aux_blocks
                     if row.get("block_id")]
        for offset in range(0, len(block_ids), 500):
            chunk = block_ids[offset:offset + 500]
            marks = ",".join("?" for _ in chunk)
            aux_values.extend(dict(row) for row in con.execute(
                f"SELECT * FROM auxiliary_values WHERE block_id IN ({marks}) "
                "ORDER BY value_id", tuple(chunk)))
        counts["auxiliary_snapshots"] = _write_jsonl_gz(
            telemetry / "auxiliary_snapshots.jsonl.gz", snapshots)
        counts["auxiliary_blocks"] = _write_jsonl_gz(
            telemetry / "auxiliary_blocks.jsonl.gz", aux_blocks)
        counts["auxiliary_values"] = _write_jsonl_gz(
            telemetry / "auxiliary_values.jsonl.gz", aux_values)
    finally:
        con.close()

    if control_audit_db and Path(control_audit_db).is_file():
        session_filter = audit_session_id
        if session_filter:
            events = _sqlite_rows(
                Path(control_audit_db),
                "SELECT * FROM control_audit_events WHERE session_id=? "
                "ORDER BY sequence", (session_filter,))
            physical_events = _sqlite_rows(
                Path(control_audit_db),
                "SELECT * FROM physical_audit_events WHERE session_id=? "
                "ORDER BY sequence", (session_filter,))
            commands = _sqlite_rows(
                Path(control_audit_db),
                "SELECT * FROM physical_commands WHERE session_id=? "
                "ORDER BY command_audit_id", (session_filter,))
            counts["control_audit_events"] = _write_jsonl_gz(
                audit_dir / "control_audit_events.jsonl.gz", events)
            counts["physical_audit_events"] = _write_jsonl_gz(
                audit_dir / "physical_audit_events.jsonl.gz", physical_events)
            counts["physical_commands"] = _write_jsonl_gz(
                audit_dir / "physical_commands.jsonl.gz", commands)
    if system_log_db and Path(system_log_db).is_file():
        rows = _sqlite_rows(
            Path(system_log_db),
            "SELECT * FROM system_log_events WHERE timestamp_utc>=? "
            "AND timestamp_utc<=? ORDER BY timestamp_utc, seq",
            (start_s, end_s))
        counts["system_log_events"] = _write_jsonl_gz(
            audit_dir / "system_log_events.jsonl.gz", rows)
    return {
        "window_utc": {"start": start_s, "end": end_s},
        "auxiliary_window_utc": {"start": aux_start, "end": end_s},
        "row_counts": counts,
        "source_database": db.name,
        "basis": ("Read-only SQLite snapshot of existing persisted measurement "
                  "infrastructure; raw rows and timestamps preserved verbatim."),
    }


def write_research_record(record_dir: Path, record: Mapping[str, Any], *,
                          measurement_db: str | Path | None = None,
                          device_id: str | None = None,
                          start: datetime | None = None,
                          end: datetime | None = None,
                          control_audit_db: str | Path | None = None,
                          system_log_db: str | Path | None = None,
                          audit_session_id: str | None = None,
                          export_telemetry: bool = True) -> dict[str, Any]:
    """Atomically persist the local record and optional telemetry snapshot."""
    record_dir = Path(record_dir)
    record_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = json.loads(json.dumps(dict(record), default=str))
    telemetry_info = None
    if export_telemetry and measurement_db and device_id and start and end:
        telemetry_info = export_measurement_window(
            record_dir=record_dir,
            measurement_db=measurement_db,
            device_id=device_id,
            start=start,
            end=end,
            control_audit_db=control_audit_db,
            system_log_db=system_log_db,
            audit_session_id=audit_session_id)
        payload["telemetry_export"] = telemetry_info
    record_path = record_dir / "record.json"
    atomic_write_json(record_path, payload)
    if telemetry_info is not None:
        files = sorted(path for path in record_dir.rglob("*")
                       if path.is_file() and path.name not in
                       ("SHA256SUMS", "manifest.json"))
        lines = []
        manifest_files = {}
        for path in files:
            relative = path.relative_to(record_dir).as_posix()
            digest = _sha256_file(path)
            manifest_files[relative] = {
                "bytes": path.stat().st_size,
                "sha256": digest,
            }
            lines.append(f"{digest}  {relative}")
        manifest = {
            "contract": "control_preset_research_record_manifest_v1",
            "record_id": payload.get("record_id"),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": manifest_files,
            "note": ("Local private research record written automatically by "
                     "the supervised preset runner; no device/service action."),
        }
        atomic_write_json(record_dir / "manifest.json", manifest)
        manifest_digest = _sha256_file(record_dir / "manifest.json")
        lines.append(f"{manifest_digest}  manifest.json")
        sums = record_dir / "SHA256SUMS"
        sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(sums, 0o600)
        except OSError:
            pass
    return {
        "record_id": payload.get("record_id"),
        "record_dir": str(record_dir),
        "record_path": str(record_path),
        "record_sha256": _sha256_file(record_path),
        "telemetry_export": telemetry_info,
    }


def build_historical_record(*, preset: Mapping[str, Any],
                            execution: Mapping[str, Any],
                            session: Mapping[str, Any],
                            record_id: str,
                            outcomes: Mapping[str, Any],
                            audit_summary: Mapping[str, Any] | None = None
                            ) -> dict[str, Any]:
    stages = []
    definitions = {item.get("stage_id"): item
                   for item in (preset.get("stages") or [])}
    for stage in execution.get("stages") or []:
        definition = definitions.get(stage.get("stage_id")) or {}
        public = {key: value for key, value in stage.items()
                  if not str(key).startswith("_") and key != "samples"}
        public["stage_definition"] = {
            "label": definition.get("label"),
            "command_kind": definition.get("command_kind"),
            "register_hex": definition.get("register_hex"),
            "raw_encoded_words": list(definition.get("raw_encoded_words") or []),
            "target_values": dict(definition.get("values") or {}),
            "planned_hold_s": definition.get("hold_s"),
            "historical_command_to_command_s": definition.get(
                "historical_command_to_command_s"),
            "historical_reference": dict(
                definition.get("historical_reference") or {}),
        }
        public["evaluation"] = (
            json.loads(json.dumps(stage.get("evaluation"), default=str))
            if isinstance(stage.get("evaluation"), Mapping) else None)
        public["samples"] = json.loads(json.dumps(
            stage.get("_samples") or stage.get("samples") or [], default=str))
        stages.append(public)
    return {
        "contract": RECORD_CONTRACT,
        "record_id": record_id,
        "created_at": execution.get("started_at"),
        "finished_at": execution.get("finished_at"),
        "preset_id": preset.get("preset_id"),
        "preset_label": preset.get("label"),
        "historical_replay": True,
        "device_id": execution.get("device_id"),
        "session_id": session.get("session_id"),
        "audit_session_id": session.get("audit_session_id"),
        "operator": session.get("operator"),
        "experiment_id": session.get("experiment_id"),
        "firmware": session.get("firmware"),
        "protocol_version": session.get("protocol_version"),
        "source": preset.get("reference"),
        "timing_plan": {
            "planned_hold_total_s": preset.get("historical_total_hold_s"),
            "estimated_max_duration_s": preset.get("estimated_max_duration_s"),
            "monotonic_timing": True,
            "verification_time_counts_inside_holds": True,
            "early_advance_on_target_forbidden": True,
            "passive_timeout_policy": preset.get("passive_timeout_policy"),
        },
        "status": execution.get("status"),
        "outcome": execution.get("status"),
        "error_category": execution.get("error_category"),
        "message": execution.get("message"),
        "stages": stages,
        "stage_evaluations": {
            stage.get("stage_id"): stage.get("evaluation")
            for stage in execution.get("stages") or []
            if isinstance(stage.get("evaluation"), Mapping)
        },
        "outcomes": json.loads(json.dumps(outcomes, default=str)),
        "success_criteria": json.loads(json.dumps(
            execution.get("success_criteria") or {}, default=str)),
        "restoration": execution.get("restoration"),
        "control_audit_summary": json.loads(json.dumps(
            audit_summary or {}, default=str)),
        "sign_conventions": {
            "battery": "positive = charging, negative = discharging",
            "pcc": "normalized positive = grid import, negative = export "
                   "(SOFAR raw sign inverted)",
            "inverter_ac": "positive = delivered towards AC system",
            "load": "signed LOAD/EPS register preserved; consumption positive",
        },
        "independent_physical_energy_balance": (
            "evaluated only if independent synchronized evidence was supplied; "
            "otherwise null / not evaluated"),
    }
