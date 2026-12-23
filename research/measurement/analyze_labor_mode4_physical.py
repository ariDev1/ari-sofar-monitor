#!/usr/bin/env python3
"""Offline reconstruction of the 2026-12-23 Labor physical mode experiment.

Consumes only a preserved private evidence bundle (telemetry JSONL.gz plus a
read-only copy of the control-audit SQLite snapshot). It contacts no device,
gateway, service, production database or network and writes only a sanitized
JSON summary.

The report distinguishes:
* persisted actual FC16/FC03 command frames, readbacks, timings and restoration
  events from the audit snapshot;
* raw/decoded telemetry in named stable windows, with missing samples preserved;
* physical observations (real Labor gateway/inverter) from virtual-bench,
  synthetic, static or inferred interpretations.

Sign convention: the persisted raw SOFAR PCC series is reported as `pcc_raw`
(negative = import in the reviewed decoder/catalogue); `pcc_import_w` is
`-pcc_raw`. Battery positive = charging; inverter positive = AC output. LOAD/EPS
and reported system load are separate reported boundaries, not calibrated
meters.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

UTC = timezone.utc
CONTRACT = "labor_mode4_physical_analysis_v1"
DEFAULT_EVIDENCE_DIR = (
    ".private-evidence/labor-handover-evidence-20261223T141459Z"
)

# Named windows are UTC and derived from the preserved mode/command timeline.
SEGMENTS = (
    ("self_use_pre_1005_260w", "2026-12-23T10:05:02Z",
     "2026-12-23T10:05:50Z"),
    ("passive_zero_schedule_1005_260w", "2026-12-23T10:05:54Z",
     "2026-12-23T10:08:12Z"),
    ("passive_zero_schedule_1008_200w", "2026-12-23T10:08:16Z",
     "2026-12-23T10:09:25Z"),
    ("self_use_post_1009_200w", "2026-12-23T10:09:35Z",
     "2026-12-23T10:12:59Z"),
    ("manual_mode4_1013_short", "2026-12-23T10:13:06Z",
     "2026-12-23T10:13:24Z"),
    ("manual_mode3_1013_200w", "2026-12-23T10:13:32Z",
     "2026-12-23T10:15:41Z"),
    ("peak_shaving_mode4_1015_200w", "2026-12-23T10:15:47Z",
     "2026-12-23T10:30:00Z"),
    ("lcd_observation_snapshot_1019", "2026-12-23T10:18:30Z",
     "2026-12-23T10:20:00Z"),
    ("peak_shaving_mode4_long_1030_1408", "2026-12-23T10:30:00Z",
     "2026-12-23T14:08:00Z"),
    ("peak_shaving_mode4_pre_session_1409", "2026-12-23T14:09:00Z",
     "2026-12-23T14:09:30Z"),
    ("passive_63_400_1409", "2026-12-23T14:09:34Z",
     "2026-12-23T14:10:12Z"),
    ("self_use_1409_260w", "2026-12-23T14:10:14Z",
     "2026-12-23T14:11:00Z"),
    ("passive_127_400_1411", "2026-12-23T14:11:04Z",
     "2026-12-23T14:11:36Z"),
    ("post_restore_transient_1411", "2026-12-23T14:11:39Z",
     "2026-12-23T14:11:48Z"),
    ("peak_shaving_post_restore_1412", "2026-12-23T14:12:30Z",
     "2026-12-23T14:17:20Z"),
)

METRIC_NAMES = (
    "battery1_power", "battery1_voltage", "battery1_current",
    "battery1_soc", "battery1_temperature",
    "inverter_active_power_total", "inverter_reactive_power_total",
    "pcc_active_power_total", "pcc_active_power_l1",
    "pcc_active_power_l2", "pcc_active_power_l3",
    "pcc_reactive_power_total", "pcc_current_l1", "pcc_current_l2",
    "pcc_current_l3", "power_factor_total_reported",
    "load_active_power_total", "active_power_load_system_reported",
    "pv1_power", "pv2_power", "dc_bus_voltage",
    "inverter_operating_state",
)


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def read_jsonl_gz(path: Path) -> Iterable[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _json_field(row: dict[str, Any], key: str) -> Any:
    raw = row.get(key)
    if not raw:
        return {}
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {"raw": raw}


def load_telemetry(evidence_dir: Path):
    lab = evidence_dir / "telemetry" / "labor"
    cycles: dict[str, datetime] = {}
    for row in read_jsonl_gz(lab / "cycles.jsonl.gz"):
        if row.get("device_id") not in (None, "inverter_lab"):
            continue
        stamp = parse_ts(row.get("completed_at") or row["started_at"])
        cycles[row["cycle_id"]] = stamp
    values: dict[str, dict[str, float | None]] = {}
    for row in read_jsonl_gz(lab / "measurements.jsonl.gz"):
        if row.get("device_id") not in (None, "inverter_lab"):
            continue
        cid = row.get("cycle_id")
        if cid not in cycles:
            continue
        name = row.get("name")
        if name in METRIC_NAMES:
            values.setdefault(cid, {})[name] = _finite(row.get("value"))
    rows = []
    for cid, stamp in cycles.items():
        metrics = values.get(cid)
        if not metrics:
            continue
        pv1, pv2 = metrics.get("pv1_power"), metrics.get("pv2_power")
        metrics = dict(metrics)
        metrics["pv_power"] = (
            pv1 + pv2 if pv1 is not None and pv2 is not None else None
        )
        pcc = metrics.get("pcc_active_power_total")
        metrics["pcc_import_w"] = -pcc if pcc is not None else None
        phases = [metrics.get(k) for k in
                  ("pcc_current_l1", "pcc_current_l2", "pcc_current_l3")]
        metrics["pcc_current_avg_a"] = (
            statistics.fmean(phases)
            if all(value is not None for value in phases) else None
        )
        rows.append({"time": stamp, "cycle_id": cid, "metrics": metrics})
    rows.sort(key=lambda item: item["time"])

    snaps_path = lab / "auxiliary_snapshots.jsonl.gz"
    mode_points = []
    if snaps_path.is_file():
        snaps = {row["snapshot_id"]: row for row in
                 read_jsonl_gz(snaps_path)}
        blocks = {row["block_id"]: row for row in
                  read_jsonl_gz(lab / "auxiliary_blocks.jsonl.gz")}
        for row in read_jsonl_gz(lab / "auxiliary_values.jsonl.gz"):
            block = blocks.get(row.get("block_id"))
            snap = snaps.get(block.get("snapshot_id")) if block else None
            if not block or not snap:
                continue
            if not (block.get("parameter_id") == "energy_storage_mode" or
                    (block.get("start_address") == 4368 and
                     block.get("register_count") == 1)):
                continue
            value = row.get("value_json")
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            if isinstance(value, dict):
                value = value.get("value")
            stamp = parse_ts(snap.get("completed_at") or snap["started_at"])
            mode_points.append({
                "time": iso(stamp),
                "value": value,
                "raw_words": block.get("raw_words_json"),
                "snapshot_kind": snap.get("kind"),
            })
    mode_points.sort(key=lambda item: item["time"])
    transitions = []
    previous = object()
    for point in mode_points:
        if point["value"] != previous:
            transitions.append(point)
            previous = point["value"]
    return rows, mode_points, transitions


def load_audit(evidence_dir: Path):
    path = evidence_dir / "audit" / "control-audit.sqlite"
    db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    sessions = []
    for row in db.execute(
            "SELECT session_id, started_at, finished_at, device_id, firmware, "
            "operator, status, physical_transmission FROM control_sessions "
            "ORDER BY started_at"):
        sessions.append(dict(row))
    commands = []
    for row in db.execute(
            "SELECT command_audit_id, session_id, recorded_at, command_type, "
            "device_id, firmware, payload_json, transmission_result_json, "
            "readback_json, electrical_before_json, electrical_after_json, "
            "physical_transmission, execution_classification "
            "FROM physical_commands ORDER BY command_audit_id"):
        item = dict(row)
        payload = _json_field(item, "payload_json")
        transmission = _json_field(item, "transmission_result_json")
        readback = _json_field(item, "readback_json")
        before = _json_field(item, "electrical_before_json")
        after = _json_field(item, "electrical_after_json")
        timing = transmission.get("timing") or {}
        before_metrics = (before.get("metrics") or {}) if before else {}
        after_metrics = (after.get("metrics") or {}) if after else {}
        keys = ("energy_management_mode", "pcc_total_w",
                "inverter_active_power_total_w", "battery_power_w",
                "battery_voltage_v", "battery_current_a", "battery_soc_pct",
                "load_active_power_total_w", "pv_power_w",
                "dc_bus_voltage_v")
        commands.append({
            "command_audit_id": item["command_audit_id"],
            "session_id": item["session_id"],
            "recorded_at": item["recorded_at"],
            "command_type": item["command_type"],
            "device_id": item["device_id"],
            "firmware": item["firmware"],
            "physical_transmission": bool(item["physical_transmission"]),
            "execution_classification": item["execution_classification"],
            "register_hex": payload.get("register_hex"),
            "register_address": payload.get("register_address"),
            "register_width": payload.get("register_width"),
            "original_value": payload.get("original_value"),
            "proposed_value": payload.get("proposed_value"),
            "raw_encoded_words": payload.get("raw_encoded_words"),
            "raw_request_hex": transmission.get("raw_request_hex"),
            "raw_response_hex": transmission.get("raw_response_hex"),
            "request_id": transmission.get("request_id"),
            "outcome": transmission.get("outcome"),
            "outcome_unknown": transmission.get("outcome_unknown"),
            "gateway_timing": {
                key: timing.get(key) for key in (
                    "gateway_processing_ms", "write_transmission_ack_ms",
                    "serial_response_latency_ms", "readback_verified_ms",
                    "gateway_handling_ms", "channel_wait_ms",
                    "observed_host_gap_ms", "effective_min_gap_ms")},
            "readback": {
                "match": readback.get("match"),
                "observed_at": readback.get("observed_at"),
                "raw_words": readback.get("raw_words"),
                "value": readback.get("value"),
                "expected_value": readback.get("expected_value"),
                "source": readback.get("source"),
            },
            "electrical_before": {
                "timestamp": before.get("timestamp"),
                "cycle_id": before.get("cycle_id"),
                "metrics": {key: before_metrics.get(key) for key in keys},
            } if before else None,
            "electrical_after": {
                "timestamp": after.get("timestamp"),
                "cycle_id": after.get("cycle_id"),
                "metrics": {key: after_metrics.get(key) for key in keys},
            } if after else None,
        })

    timing_events = []
    restoration_events = []
    event_count = 0
    for row in db.execute(
            "SELECT session_id, sequence, created_at, event_type, payload_json "
            "FROM physical_audit_events ORDER BY created_at, sequence"):
        event_count += 1
        payload = _json_field(dict(row), "payload_json")
        if row["event_type"] == "physical_command_verification_recorded":
            timing = payload.get("timing") or {}
            timing_events.append({
                "session_id": row["session_id"],
                "created_at": row["created_at"],
                "action": payload.get("action"),
                "register_hex": timing.get("register_hex"),
                "register_width": timing.get("register_width"),
                "command_type": timing.get("command_type"),
                "status": payload.get("status"),
                "result_classification": payload.get("result_classification"),
                "total_s": timing.get("total_s"),
                "write_s": timing.get("write_s"),
                "preflight_s": timing.get("preflight_s"),
                "gateway_timing": timing.get("gateway_timing"),
                "pre_write_readback_raw_words": timing.get(
                    "pre_write_readback_raw_words"),
            })
        elif row["event_type"] == "physical_restoration_sequence_completed":
            restoration_events.append({
                "session_id": row["session_id"],
                "created_at": row["created_at"],
                "status": payload.get("status"),
                "display_label": payload.get("display_label"),
                "physical_transmission": payload.get("physical_transmission"),
                "completed_steps": payload.get("completed_steps"),
                "current_verified_values": payload.get("current_verified_values"),
            })
    db.close()
    return sessions, commands, timing_events, restoration_events, event_count


def summarize_segment(rows: list[dict[str, Any]], start: str,
                      end: str) -> dict[str, Any] | None:
    start_dt, end_dt = parse_ts(start), parse_ts(end)
    selected = [row for row in rows if start_dt <= row["time"] < end_dt]
    if not selected:
        return None
    result: dict[str, Any] = {
        "window_utc": {"start": start, "end": end},
        "n_cycles": len(selected),
        "first_cycle_utc": iso(selected[0]["time"]),
        "last_cycle_utc": iso(selected[-1]["time"]),
        "metrics": {},
    }
    keys = (
        "battery1_power", "inverter_active_power_total",
        "pcc_active_power_total", "pcc_import_w", "load_active_power_total",
        "active_power_load_system_reported", "pv_power", "dc_bus_voltage",
        "battery1_voltage", "battery1_current", "battery1_soc",
        "battery1_temperature", "pcc_current_avg_a",
        "power_factor_total_reported",
    )
    for key in keys:
        values = [value for row in selected
                  if (value := row["metrics"].get(key)) is not None]
        if not values:
            result["metrics"][key] = {"n": 0}
            continue
        result["metrics"][key] = {
            "n": len(values),
            "mean": round(statistics.fmean(values), 4),
            "median": round(statistics.median(values), 4),
            "min": round(min(values), 4),
            "max": round(max(values), 4),
        }
    vi = [row["metrics"]["battery1_voltage"] *
          row["metrics"]["battery1_current"]
          for row in selected
          if row["metrics"].get("battery1_voltage") is not None and
          row["metrics"].get("battery1_current") is not None]
    result["metrics"]["battery_voltage_times_current_w"] = (
        {"n": len(vi), "mean": round(statistics.fmean(vi), 4)}
        if vi else {"n": 0}
    )
    return result


def compare_segments(segments: dict[str, Any], left: str, right: str):
    first, second = segments.get(left), segments.get(right)
    if not first or not second:
        return None
    out = {}
    for key in ("battery1_power", "inverter_active_power_total",
                "pcc_active_power_total", "pcc_import_w",
                "load_active_power_total",
                "active_power_load_system_reported"):
        a = first["metrics"].get(key) or {}
        b = second["metrics"].get(key) or {}
        out[key] = {
            "left_mean": a.get("mean"), "right_mean": b.get("mean"),
            "delta_mean": (
                round(a["mean"] - b["mean"], 4)
                if a.get("mean") is not None and b.get("mean") is not None
                else None),
            "left_median": a.get("median"), "right_median": b.get("median"),
        }
    return out


def analyze(evidence_dir: Path) -> dict[str, Any]:
    rows, mode_points, mode_transitions = load_telemetry(evidence_dir)
    (sessions, commands, timing_events, restoration_events,
     audit_event_count) = load_audit(evidence_dir)
    segments = {}
    for name, start, end in SEGMENTS:
        segments[name] = summarize_segment(rows, start, end)

    active_sessions = [session for session in sessions
                       if session.get("status") == "in_progress"]
    uncertain = [command for command in commands
                 if command.get("outcome_unknown")]
    mismatches = [command for command in commands
                  if command.get("readback", {}).get("match") is not True]
    threshold_readback_present = False
    lab = evidence_dir / "telemetry" / "labor"
    if (lab / "auxiliary_blocks.jsonl.gz").is_file():
        for block in read_jsonl_gz(lab / "auxiliary_blocks.jsonl.gz"):
            if (block.get("start_address") == 0x1130 and
                    block.get("register_count") == 4):
                threshold_readback_present = True
                break

    report = {
        "contract": CONTRACT,
        "read_only": True,
        "physical_control": False,
        "evidence_dir_name": evidence_dir.name,
        "data_window_utc": {
            "first_cycle": iso(rows[0]["time"]) if rows else None,
            "last_cycle": iso(rows[-1]["time"]) if rows else None,
            "labor_cycles": len(rows),
        },
        "audit_inventory": {
            "sessions_total": len(sessions),
            "sessions": sessions,
            "active_in_progress_sessions": active_sessions,
            "physical_command_rows": len(commands),
            "physical_transmissions": sum(
                1 for command in commands
                if command.get("physical_transmission")),
            "readback_verified": sum(
                1 for command in commands
                if command.get("readback", {}).get("match") is True),
            "readback_mismatches": len(mismatches),
            "uncertain_outcomes": len(uncertain),
            "audit_event_rows": audit_event_count,
            "verification_timing_events": len(timing_events),
            "restoration_sequence_events": len(restoration_events),
        },
        "physical_commands": commands,
        "verification_timings": timing_events,
        "restoration_events": restoration_events,
        "mode_readback_points": len(mode_points),
        "mode_transitions": mode_transitions,
        "final_mode_readback": (
            mode_transitions[-1] if mode_transitions else None),
        "segments": segments,
        "comparisons": {
            "peak_mode4_load200_minus_self_use_load200": compare_segments(
                segments, "peak_shaving_mode4_1015_200w",
                "self_use_post_1009_200w"),
            "peak_post_restore_load260_minus_self_use_load260":
                compare_segments(
                    segments, "peak_shaving_post_restore_1412",
                    "self_use_1409_260w"),
            "passive_63_400_minus_self_use_load260": compare_segments(
                segments, "passive_63_400_1409", "self_use_1409_260w"),
            "passive_127_400_minus_passive_63_400": compare_segments(
                segments, "passive_127_400_1411", "passive_63_400_1409"),
        },
        "threshold_0x1130_readback_present": threshold_readback_present,
        "notes": [
            "Physical Labor evidence: real FC16 writes, immediate gateway FC03 "
            "readbacks, stored audit snapshots and persisted telemetry.",
            "LCD display evidence (Priority Buy power 0.1 kW) and virtual-bench "
            "tests are separate evidence classes; no 0x1130 threshold write or "
            "threshold readback is present in this bundle.",
            "Reported SOFAR telemetry is not an independent calibrated AC/DC "
            "meter; sign conventions and missingness are preserved.",
        ],
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", default=DEFAULT_EVIDENCE_DIR,
                        help="Preserved private handover evidence directory")
    parser.add_argument("--output", default=None,
                        help="Optional output JSON path (stdout by default)")
    args = parser.parse_args()
    report = analyze(Path(args.evidence_dir))
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
