#!/usr/bin/env python3
"""Offline reconstruction of the 2026-12-22 ARI/Labor manual experiments.

Reads only preserved private evidence bundles (JSONL measurements/cycles plus a
read-only copy of the control-audit SQLite snapshot).  It performs no device,
gateway, service or production-database access and writes only the requested
local JSON report.  Raw private rows remain outside Git.

The report reconstructs:
* verified session/command inventory and restoration state at the evidence
  cutoff;
* settled operating points for every Passive/mode/remote/feed-in/on-off
  interval;
* pre-trigger low-branch versus post-trigger Blo-tracking classification and
  post-trigger Gdes sensitivity using session/Blo/load-matched groups;
* special ARI manual tests (negative Blo, feed-in [1,0], remote Q/PF block,
  remote on/off) and the Labor Passive Blo=50 comparison;
* the post-edad858 preset sessions and the then-active manual session.

Sign convention in this script is explicit: SOFAR raw PCC active power is
reported as preserved (negative = import in the reviewed decoder/catalogue);
`pcc_import_w` is `-pcc_raw_w`.  Battery positive = charging; inverter
positive = AC output.  Missing samples stay missing; no interpolation.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import math
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

UTC = timezone.utc
CONTRACT = "ari_manual_dec22_analysis_v1"
DEFAULT_BUNDLES = (
    ".private-evidence/latest-manual-experiments-20261222T20261222T175123Z",
    ".private-evidence/latest-manual-experiments-20261222T20261222T182332Z-post-edad858",
)
METRIC_NAMES = (
    "battery1_power", "battery1_voltage", "battery1_current",
    "battery1_soc", "battery1_temperature",
    "inverter_active_power_total", "inverter_active_power_l1",
    "inverter_active_power_l2", "inverter_active_power_l3",
    "inverter_reactive_power_total", "inverter_current_l1",
    "inverter_current_l2", "inverter_current_l3",
    "pcc_active_power_total", "pcc_active_power_l1",
    "pcc_active_power_l2", "pcc_active_power_l3",
    "pcc_reactive_power_total", "pcc_current_l1", "pcc_current_l2",
    "pcc_current_l3", "power_factor_total_reported",
    "load_active_power_total", "load_active_power_l1",
    "load_active_power_l2", "load_active_power_l3",
    "pv1_power", "pv2_power", "dc_bus_voltage",
    "inverter_operating_state", "ac_voltage_l1", "ac_frequency",
)


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def read_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def signed_i32(words: list[Any]) -> int:
    hi, lo = int(words[0]) & 0xFFFF, int(words[1]) & 0xFFFF
    unsigned = ((hi << 16) | lo) & 0xFFFFFFFF
    return unsigned - 0x100000000 if unsigned >= 0x80000000 else unsigned


def signed_i16(word: int) -> int:
    value = int(word) & 0xFFFF
    return value - 0x10000 if value >= 0x8000 else value


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def load_device_rows(bundles: list[Path], device_id: str) -> list[dict[str, Any]]:
    cycles: dict[str, tuple[datetime, str]] = {}
    for bundle in bundles:
        folder = bundle / ("ari" if device_id == "inverter_home" else "labor")
        if not (folder / "cycles.jsonl.gz").is_file():
            continue
        for row in read_jsonl(folder / "cycles.jsonl.gz"):
            if row.get("device_id") not in (None, device_id):
                continue
            stamp = parse_ts(row.get("completed_at") or row["started_at"])
            cycles[row["cycle_id"]] = (stamp, row.get("device_id") or device_id)
    values: dict[str, dict[str, float | None]] = {cid: {} for cid in cycles}
    for bundle in bundles:
        folder = bundle / ("ari" if device_id == "inverter_home" else "labor")
        if not (folder / "measurements.jsonl.gz").is_file():
            continue
        for row in read_jsonl(folder / "measurements.jsonl.gz"):
            cid = row.get("cycle_id")
            if cid not in values:
                continue
            if row.get("device_id") not in (None, device_id):
                continue
            name = row.get("name")
            if name in METRIC_NAMES:
                values[cid][name] = _finite(row.get("value"))
    rows = []
    seen = set()
    for cid, (stamp, _) in cycles.items():
        metrics = values[cid]
        if not metrics:
            continue
        pv1 = metrics.get("pv1_power")
        pv2 = metrics.get("pv2_power")
        if pv1 is not None and pv2 is not None:
            metrics["pv_power"] = pv1 + pv2
        else:
            metrics["pv_power"] = None
        bat = metrics.get("battery1_power")
        inv = metrics.get("inverter_active_power_total")
        metrics["residual_p"] = (
            bat + inv - (metrics.get("pv_power") or 0.0)
            if bat is not None and inv is not None else None)
        pcc = metrics.get("pcc_active_power_total")
        metrics["pcc_import_w"] = (-pcc if pcc is not None else None)
        signature = (round(stamp.timestamp(), 3), tuple(sorted(metrics.items())))
        if signature in seen:
            continue
        seen.add(signature)
        rows.append({"time": stamp, "cycle_id": cid, "m": metrics})
    rows.sort(key=lambda item: item["time"])
    return rows


def load_audit(bundles: list[Path]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    candidates = [b / "audit" / "control-audit.sqlite" for b in bundles
                  if (b / "audit" / "control-audit.sqlite").is_file()]
    if not candidates:
        raise FileNotFoundError("No preserved control-audit.sqlite found")
    # newest snapshot has the most commands; all are read-only copies
    best = None
    for path in candidates:
        db = sqlite3.connect("file:" + str(path.resolve()) + "?mode=ro", uri=True)
        try:
            count = db.execute("SELECT COUNT(*) FROM physical_commands").fetchone()[0]
        finally:
            db.close()
        if best is None or count > best[0]:
            best = (count, path)
    path = best[1]
    db = sqlite3.connect("file:" + str(path.resolve()) + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    sessions = {row["session_id"]: dict(row)
                for row in db.execute("SELECT * FROM control_sessions ORDER BY started_at")}
    commands = []
    for row in db.execute("SELECT * FROM physical_commands ORDER BY command_audit_id"):
        item = dict(row)
        item["time"] = parse_ts(item["recorded_at"])
        payload = json.loads(item.get("payload_json") or "{}")
        transmission = json.loads(item.get("transmission_result_json") or "{}")
        readback = json.loads(item.get("readback_json") or "{}")
        words = readback.get("raw_words") or transmission.get("words") or []
        item["words"] = list(words)
        command_type = item.get("command_type") or ""
        item["kind"] = command_type.replace("prepare_", "")
        item["label"] = item["kind"]
        if command_type == "prepare_operating_mode_transition" and words:
            item["mode"] = int(words[0])
            item["label"] = f"mode {item['mode']}"
        elif command_type == "prepare_combined_passive_target" and len(words) >= 6:
            item["gdes_w"] = signed_i32(words[0:2])
            item["blo_w"] = signed_i32(words[2:4])
            item["bup_w"] = signed_i32(words[4:6])
            item["label"] = (f"G{item['gdes_w']}/L{item['blo_w']}/U{item['bup_w']}")
        elif command_type == "prepare_remote_on_off_control" and words:
            item["label"] = f"remote_onoff {int(words[0])}"
        elif command_type == "prepare_feed_in_limit_block":
            item["label"] = f"feed_in {item['words']}"
        elif command_type == "prepare_remote_power_block" and len(words) >= 5:
            item["label"] = "remote_power " + ",".join(str(w) for w in words)
        item["physical_transmission"] = bool(item.get("physical_transmission"))
        item["readback_match"] = readback.get("match")
        item["outcome"] = transmission.get("outcome")
        item["readback_raw_words"] = readback.get("raw_words")
        item["payload"] = payload
        commands.append(item)
    db.close()
    return sessions, commands


def _mean(values: Iterable[float | None]) -> float | None:
    xs = [v for v in values if v is not None]
    return statistics.fmean(xs) if xs else None


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def summarize_segment(rows: list[dict[str, Any]], start: datetime,
                      end: datetime) -> dict[str, Any]:
    selected = [r for r in rows if start <= r["time"] < end]
    if end > start and (end - start).total_seconds() >= 12:
        used = [r for r in selected
                if (r["time"] - start).total_seconds() >= 5.0]
    elif end > start and (end - start).total_seconds() >= 8:
        used = [r for r in selected
                if (r["time"] - start).total_seconds() >= 3.0] or selected
    else:
        used = selected
    metrics = ("battery1_power", "battery1_current", "battery1_voltage",
               "battery1_soc", "battery1_temperature",
               "inverter_active_power_total", "inverter_active_power_l1",
               "inverter_active_power_l2", "inverter_active_power_l3",
               "inverter_reactive_power_total", "inverter_current_l1",
               "pcc_active_power_total", "pcc_import_w",
               "pcc_active_power_l1", "pcc_active_power_l2",
               "pcc_active_power_l3", "pcc_reactive_power_total",
               "pcc_current_l1", "pcc_current_l2", "pcc_current_l3",
               "power_factor_total_reported", "load_active_power_total",
               "load_active_power_l1", "load_active_power_l2",
               "load_active_power_l3", "pv_power", "dc_bus_voltage",
               "residual_p")
    out: dict[str, Any] = {
        "start_utc": iso(start), "end_utc": iso(end),
        "duration_s": round((end - start).total_seconds(), 3),
        "n_cycles_segment": len(selected), "n_cycles_used": len(used),
    }
    for name in metrics:
        xs = [r["m"].get(name) for r in used if r["m"].get(name) is not None]
        if not xs:
            out[name] = None
            continue
        out[name] = {
            "n": len(xs), "mean": round(statistics.fmean(xs), 3),
            "median": round(statistics.median(xs), 3),
            "min": round(min(xs), 3), "max": round(max(xs), 3),
            "stdev": round(statistics.stdev(xs), 3) if len(xs) > 1 else 0.0,
        }
    return out


def linear_fit(xs: list[float], ys: list[float]) -> dict[str, Any]:
    n = len(xs)
    if n < 2:
        return {"n": n, "slope": None, "intercept": None, "r2": None}
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return {"n": n, "slope": None, "intercept": None, "r2": None}
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    resid = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
    sse = sum(r * r for r in resid)
    sst = sum((y - my) ** 2 for y in ys)
    s2 = sse / (n - 2) if n > 2 else 0.0
    se = math.sqrt(s2 / sxx) if sxx else None
    return {"n": n, "slope": slope, "intercept": intercept,
            "slope_se": se, "r2": (1 - sse / sst) if sst else None}


def interval_config(command: dict[str, Any]) -> dict[str, Any]:
    return {
        "command_audit_id": command["command_audit_id"],
        "recorded_at_utc": iso(command["time"]),
        "command_type": command["command_type"],
        "label": command["label"],
        "raw_words": command["readback_raw_words"] or command["words"],
        "gdes_w": command.get("gdes_w"),
        "blo_w": command.get("blo_w"),
        "bup_w": command.get("bup_w"),
        "mode": command.get("mode"),
        "readback_match": command["readback_match"],
        "physical_transmission": command["physical_transmission"],
    }


def build_session_intervals(bundle_dirs: list[Path],
                            sessions: dict[str, Any],
                            commands: list[dict[str, Any]],
                            rows_by_device: dict[str, list[dict[str, Any]]],
                            start_filter: datetime | None = None) -> list[dict[str, Any]]:
    intervals: list[dict[str, Any]] = []
    commands_by_session: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for command in commands:
        commands_by_session[command["session_id"]].append(command)
    for session_id, session in sessions.items():
        started = parse_ts(session["started_at"])
        if start_filter is not None and started < start_filter:
            continue
        device_id = session["device_id"]
        device_key = "inverter_home" if device_id == "inverter_home" else "inverter_lab"
        rows = rows_by_device.get(device_key, [])
        if not rows:
            continue
        session_commands = commands_by_session[session_id]
        finished = parse_ts(session["finished_at"]) if session.get("finished_at") else rows[-1]["time"]
        # Auto-classify post-trigger Passive intervals by observed battery jump.
        trigger_index = None
        for idx, command in enumerate(session_commands):
            if command.get("blo_w") is None:
                continue
            next_time = (session_commands[idx + 1]["time"]
                         if idx + 1 < len(session_commands) else finished)
            if next_time <= command["time"]:
                continue
            seg = [r for r in rows if command["time"] <= r["time"] < next_time]
            if not seg:
                continue
            bat = _mean(r["m"].get("battery1_power") for r in seg)
            if bat is not None and bat > 100.0:
                trigger_index = idx
                break
        for idx, command in enumerate(session_commands):
            next_time = (session_commands[idx + 1]["time"]
                         if idx + 1 < len(session_commands) else finished)
            if next_time <= command["time"]:
                continue
            summary = summarize_segment(rows, command["time"], next_time)
            if summary["n_cycles_segment"] == 0:
                continue
            is_passive = command.get("gdes_w") is not None
            next_command = (session_commands[idx + 1]
                            if idx + 1 < len(session_commands) else None)
            restoration_schedule = bool(
                is_passive and command.get("gdes_w") == 0
                and command.get("blo_w") == 0 and command.get("bup_w") == 0
                and next_command is not None
                and next_command.get("mode") == 0)
            tracking = bool(is_passive and not restoration_schedule
                            and trigger_index is not None and idx >= trigger_index)
            low_branch = bool(is_passive and not restoration_schedule
                              and trigger_index is not None and idx < trigger_index)
            intervals.append({
                "session_id": session_id, "device_id": device_id,
                "session_status": session["status"],
                "session_started_at_utc": iso(started),
                "session_finished_at_utc": iso(parse_ts(session["finished_at"])) if session.get("finished_at") else None,
                "trigger_command_audit_id": (
                    session_commands[trigger_index]["command_audit_id"]
                    if trigger_index is not None else None),
                "command": interval_config(command),
                "tracking": tracking, "low_branch": low_branch,
                "restoration_schedule": restoration_schedule,
                "summary": summary,
            })
    intervals.sort(key=lambda item: item["command"]["recorded_at_utc"] or "")
    return intervals


def fixed_effects_gdes(intervals: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = collections.defaultdict(list)
    for item in intervals:
        if item["device_id"] != "inverter_home" or not item["tracking"]:
            continue
        summary = item["summary"]
        if summary["duration_s"] < 8.0 or summary["pcc_active_power_total"] is None:
            continue
        command = item["command"]
        load = summary["load_active_power_total"]
        load_key = round(load["mean"], 0) if load else None
        key = (item["session_id"][:8], command["blo_w"], load_key)
        groups[key].append(item)
    paired_groups = {k: v for k, v in groups.items() if len(v) >= 2}
    result: dict[str, Any] = {
        "classification": "post-trigger zero-PV Passive Gdes sweeps",
        "groups_total": len(groups), "matched_groups": len(paired_groups),
        "matched_intervals": sum(len(v) for v in paired_groups.values()),
        "groups": [],
    }
    spans: dict[str, list[float]] = {}
    for key, items in sorted(paired_groups.items(), key=lambda kv: str(kv[0])):
        gdes_span = max(i["command"]["gdes_w"] for i in items) - min(
            i["command"]["gdes_w"] for i in items)
        bat_values = [i["summary"]["battery1_power"]["mean"] for i in items
                      if i["summary"]["battery1_power"]]
        pcc_values = [i["summary"]["pcc_active_power_total"]["mean"] for i in items
                      if i["summary"]["pcc_active_power_total"]]
        inv_values = [i["summary"]["inverter_active_power_total"]["mean"] for i in items
                      if i["summary"]["inverter_active_power_total"]]
        result["groups"].append({
            "session_id_prefix": key[0], "blo_w": key[1], "load_mean_w": key[2],
            "gdes_span_w": gdes_span,
            "points": [{
                "command_audit_id": i["command"]["command_audit_id"],
                "recorded_at_utc": i["command"]["recorded_at_utc"],
                "gdes_w": i["command"]["gdes_w"], "blo_w": i["command"]["blo_w"],
                "bup_w": i["command"]["bup_w"],
                "duration_s": i["summary"]["duration_s"],
                "battery_power_w": i["summary"]["battery1_power"]["mean"],
                "inverter_active_power_total_w": i["summary"]["inverter_active_power_total"]["mean"],
                "pcc_active_power_total_raw_w": i["summary"]["pcc_active_power_total"]["mean"],
            } for i in items],
            "battery_range_w": [min(bat_values), max(bat_values)],
            "pcc_range_raw_w": [min(pcc_values), max(pcc_values)],
            "inverter_range_w": [min(inv_values), max(inv_values)],
        })
        for target, values in (("battery_power_w", bat_values),
                               ("pcc_active_power_total_raw_w", pcc_values),
                               ("inverter_active_power_total_w", inv_values)):
            if max(values) != min(values):
                spans.setdefault(target, []).append(max(values) - min(values))
    for min_span in (100.0,):
        subsets = [(key, items) for key, items in paired_groups.items()
                   if max(i["command"]["gdes_w"] for i in items) -
                   min(i["command"]["gdes_w"] for i in items) >= min_span]
        if not subsets:
            continue
        for target in ("battery_power_w", "pcc_active_power_total_raw_w",
                       "inverter_active_power_total_w"):
            x_all: list[float] = []
            y_all: list[float] = []
            n_groups = 0
            for _key, items in subsets:
                target_key = {"battery_power_w": "battery1_power",
                              "pcc_active_power_total_raw_w": "pcc_active_power_total",
                              "inverter_active_power_total_w": "inverter_active_power_total"}[target]
                vals = [(i["command"]["gdes_w"], i["summary"][target_key]["mean"])
                        for i in items if i["summary"][target_key] is not None]
                if len(vals) < 2:
                    continue
                gx = statistics.fmean(v[0] for v in vals)
                gy = statistics.fmean(v[1] for v in vals)
                for x, y in vals:
                    x_all.append(x - gx)
                    y_all.append(y - gy)
                n_groups += 1
            sxx = sum(x * x for x in x_all)
            if sxx and n_groups:
                slope = sum(x * y for x, y in zip(x_all, y_all)) / sxx
                resid = [y - slope * x for x, y in zip(x_all, y_all)]
                df = len(x_all) - n_groups
                s2 = sum(r * r for r in resid) / (df - 1) if df > 1 else 0.0
                se = math.sqrt(s2 / sxx) if df > 1 else None
                key = f"within_group_slope_span_ge_{int(min_span)}w"
                result.setdefault(key, {})[target] = {
                    "n_intervals": len(x_all), "n_groups": n_groups,
                    "slope": slope, "slope_se": se}
    return result


def analyze(evidence_bundles: list[Path]) -> dict[str, Any]:
    bundles = [b.resolve() for b in evidence_bundles]
    sessions, commands = load_audit(bundles)
    rows_ari = load_device_rows(bundles, "inverter_home")
    rows_labor = load_device_rows(bundles, "inverter_lab")
    rows_by_device = {"inverter_home": rows_ari, "inverter_lab": rows_labor}
    cutoff = max([r["time"] for r in rows_ari + rows_labor]) if rows_ari or rows_labor else None
    start_filter = datetime(2026, 12, 22, 14, 34, tzinfo=UTC)
    intervals = build_session_intervals(
        bundles, sessions, commands, rows_by_device, start_filter=start_filter)
    passive_ari = [i for i in intervals
                   if i["device_id"] == "inverter_home"
                   and i["command"]["gdes_w"] is not None]
    tracking = [i for i in passive_ari if i["tracking"]
                and i["summary"]["duration_s"] >= 8.0
                and i["summary"]["battery1_power"]]
    low = [i for i in passive_ari if i["low_branch"]
           and (i["command"]["blo_w"] or 0) >= 0
           and i["summary"]["duration_s"] >= 8.0
           and i["summary"]["battery1_power"]]
    negative_blo = [i for i in passive_ari
                    if (i["command"]["blo_w"] or 0) < 0
                    and i["summary"]["duration_s"] >= 8.0
                    and i["summary"]["battery1_power"]]
    tracking_fit = {}
    if len(tracking) >= 3:
        blo = [i["command"]["blo_w"] for i in tracking]
        bat = [i["summary"]["battery1_power"]["mean"] for i in tracking]
        pcc = [i["summary"]["pcc_active_power_total"]["mean"] for i in tracking
               if i["summary"]["pcc_active_power_total"]]
        inv = [i["summary"]["inverter_active_power_total"]["mean"] for i in tracking]
        tracking_fit = {
            "n_intervals": len(tracking),
            "battery_vs_blo": linear_fit(blo, bat),
            "pcc_vs_blo": linear_fit(
                [i["command"]["blo_w"] for i in tracking
                 if i["summary"]["pcc_active_power_total"]], pcc),
            "inverter_vs_blo": linear_fit(blo, inv),
        }
        # Restrict exact tracking slope to durations >= 12 s to avoid ramp bias.
        steady = [i for i in tracking if i["summary"]["duration_s"] >= 12.0]
        if len(steady) >= 3:
            tracking_fit["duration_ge_12s"] = {
                "n_intervals": len(steady),
                "battery_vs_blo": linear_fit(
                    [i["command"]["blo_w"] for i in steady],
                    [i["summary"]["battery1_power"]["mean"] for i in steady]),
                "gdes_vs_battery": linear_fit(
                    [i["command"]["gdes_w"] for i in steady],
                    [i["summary"]["battery1_power"]["mean"] for i in steady]),
            }
    low_fit = {}
    if len(low) >= 1:
        low_fit = {
            "n_intervals": len(low),
            "battery_mean": _mean(i["summary"]["battery1_power"]["mean"] for i in low),
            "battery_range": [
                min(i["summary"]["battery1_power"]["mean"] for i in low),
                max(i["summary"]["battery1_power"]["mean"] for i in low)],
            "pcc_raw_range": [
                min(i["summary"]["pcc_active_power_total"]["mean"] for i in low
                    if i["summary"]["pcc_active_power_total"]),
                max(i["summary"]["pcc_active_power_total"]["mean"] for i in low
                    if i["summary"]["pcc_active_power_total"])],
            "gdes_values": sorted({i["command"]["gdes_w"] for i in low}),
            "blo_values": sorted({i["command"]["blo_w"] for i in low}),
        }
    # Labor Passive session (45dbaec1) and any Labor intervals.
    labor_passive = [i for i in intervals
                     if i["device_id"] == "inverter_lab"
                     and i["command"]["gdes_w"] is not None
                     and not i.get("restoration_schedule")]
    labor_summary = []
    for item in labor_passive:
        summary = item["summary"]
        labor_summary.append({
            "session_id": item["session_id"],
            "session_started_at_utc": item["session_started_at_utc"],
            "command": item["command"],
            "duration_s": summary["duration_s"],
            "n_cycles_used": summary["n_cycles_used"],
            "battery_power_w": summary["battery1_power"],
            "battery_current_a": summary["battery1_current"],
            "inverter_active_power_total_w": summary["inverter_active_power_total"],
            "pcc_active_power_total_raw_w": summary["pcc_active_power_total"],
            "pcc_import_w": summary["pcc_import_w"],
            "load_active_power_total_w": summary["load_active_power_total"],
            "pv_power_w": summary["pv_power"],
            "residual_p_w": summary["residual_p"],
        })
    # Latest post-edad858 sessions and special ARI interventions.
    special = []
    for item in intervals:
        if item["device_id"] != "inverter_home":
            continue
        command = item["command"]
        records = (command["command_type"] not in (
            "prepare_operating_mode_transition",
            "prepare_combined_passive_target"))
        is_negative_blo = (command.get("gdes_w") is not None
                           and (command.get("blo_w") or 0) < 0)
        if records or is_negative_blo:
            summary = item["summary"]
            special.append({
                "session_id": item["session_id"],
                "command": command,
                "duration_s": summary["duration_s"],
                "n_cycles_used": summary["n_cycles_used"],
                "battery_power_w": summary["battery1_power"],
                "inverter_active_power_total_w": summary["inverter_active_power_total"],
                "pcc_active_power_total_raw_w": summary["pcc_active_power_total"],
                "inverter_reactive_power_total_var": summary["inverter_reactive_power_total"],
                "power_factor_total_reported": summary["power_factor_total_reported"],
                "load_active_power_total_w": summary["load_active_power_total"],
                "pv_power_w": summary["pv_power"],
            })
    latest_sessions = []
    for session_id, session in sorted(sessions.items(),
                                      key=lambda kv: kv[1]["started_at"]):
        if session["started_at"] < "2026-12-22T17:50":
            continue
        latest_sessions.append({
            "session_id": session_id,
            "device_id": session["device_id"],
            "started_at_utc": session["started_at"],
            "finished_at_utc": session.get("finished_at"),
            "status": session["status"],
            "commands": [interval_config(c) for c in commands
                         if c["session_id"] == session_id],
            "intervals": [i for i in intervals if i["session_id"] == session_id],
        })
    restored = {
        "sessions_ended_after_physical_restoration": sum(
            1 for s in sessions.values()
            if s["status"] == "ended_after_physical_restoration"),
        "sessions_ended_preparation_only": sum(
            1 for s in sessions.values()
            if s["status"] == "ended_preparation_only"),
        "active_in_progress_sessions": [
            {"session_id": s["session_id"], "device_id": s["device_id"],
             "started_at_utc": s["started_at"],
             "finished_at_utc": s.get("finished_at"), "status": s["status"]}
            for s in sessions.values()
            if s["status"] == "in_progress" or s.get("finished_at") is None],
    }
    # Identify the last persisted Passive/mode state per device in the window.
    final_states = []
    for device_id in ("inverter_home", "inverter_lab"):
        device_commands = [c for c in commands
                           if c["device_id"] == device_id
                           and c["time"] <= (cutoff or c["time"])]
        if not device_commands:
            continue
        last_mode = None
        last_schedule = None
        for c in device_commands:
            if c.get("mode") is not None:
                last_mode = c["mode"]
            if c.get("gdes_w") is not None:
                last_schedule = {"gdes_w": c["gdes_w"], "blo_w": c["blo_w"],
                                 "bup_w": c["bup_w"]}
        final_states.append({
            "device_id": device_id,
            "last_audited_mode": last_mode,
            "last_audited_schedule": last_schedule,
            "last_command_audit_id": device_commands[-1]["command_audit_id"],
            "last_command_recorded_at_utc": iso(device_commands[-1]["time"]),
        })
    return {
        "contract": CONTRACT,
        "read_only": True,
        "bundles": [str(b) for b in bundles],
        "data_window": {
            "ari_first_cycle_utc": iso(rows_ari[0]["time"]) if rows_ari else None,
            "ari_last_cycle_utc": iso(rows_ari[-1]["time"]) if rows_ari else None,
            "labor_first_cycle_utc": iso(rows_labor[0]["time"]) if rows_labor else None,
            "labor_last_cycle_utc": iso(rows_labor[-1]["time"]) if rows_labor else None,
            "ari_cycles": len(rows_ari), "labor_cycles": len(rows_labor),
        },
        "audit_inventory": {
            "sessions_total": len(sessions),
            "commands_total": len(commands),
            "physical_commands_total": sum(1 for c in commands if c["physical_transmission"]),
            "readback_match_true": sum(1 for c in commands if c["readback_match"] is True),
            "readback_not_true": [{
                "command_audit_id": c["command_audit_id"],
                "recorded_at_utc": iso(c["time"]),
                "device_id": c["device_id"],
                "command_type": c["command_type"],
                "readback_match": c["readback_match"],
                "outcome": c["outcome"],
            } for c in commands if c["readback_match"] is not True],
            "sessions_from_2026_12_22": len([
                s for s in sessions.values()
                if s["started_at"] >= "2026-12-22T00:00"
                and s["started_at"] < "2026-12-22T18:30"]),
            "restoration": restored,
            "last_audited_states_at_cutoff": final_states,
        },
        "tracking_model": tracking_fit,
        "pre_trigger_low_branch": low_fit,
        "negative_blo_intervals": [{
            "command": i["command"], "duration_s": i["summary"]["duration_s"],
            "battery_power_w": i["summary"]["battery1_power"],
            "inverter_active_power_total_w": i["summary"]["inverter_active_power_total"],
            "pcc_active_power_total_raw_w": i["summary"]["pcc_active_power_total"],
        } for i in negative_blo],
        "post_trigger_gdes": fixed_effects_gdes(intervals),
        "labor_passive_50w": labor_summary,
        "special_ari_interventions": special,
        "latest_post_edaf858_sessions": latest_sessions,
        "intervals": intervals,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", action="append", default=[],
                        help="Preserved evidence bundle directory (repeatable)")
    parser.add_argument("--output", required=True,
                        help="Output JSON path outside Git")
    args = parser.parse_args()
    bundles = [Path(p) for p in (args.bundle or DEFAULT_BUNDLES)]
    report = analyze(bundles)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "contract": report["contract"],
        "data_window": report["data_window"],
        "intervals": len(report["intervals"]),
        "audit_inventory": report["audit_inventory"]["restoration"],
        "tracking_model_points": report["tracking_model"].get("n_intervals"),
        "post_trigger_gdes_matched_groups": report["post_trigger_gdes"]["matched_groups"],
        "output": str(output),
    }, indent=2))


if __name__ == "__main__":
    main()
