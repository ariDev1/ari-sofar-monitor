#!/usr/bin/env python3
"""Offline ARI channel-state transition evidence summary.

Reads preserved private ARI bundles only; no device, gateway, service,
production database or network access. It extracts:
  * pre-trigger low-charge versus sustained Blo-tracking intervals from the
    2026-12-22 manual ARI bundles and the observed request bracket;
  * representative transition deltas for observable telemetry;
  * separation of the current DC-supported (PV1 nonzero) bundle.

The internal DS channel flags/arrays (F146/F15E/3C5@22 bit7/EF00/channel
states) are not in Modbus telemetry; these results are reported-telemetry
bounds and do not identify a unique hidden state.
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

UTC = timezone.utc
DEFAULT_BUNDLES = (
    "latest-manual-experiments-20261222T20261222T175123Z",
    "latest-manual-experiments-20261222T20261222T182332Z-post-edad858",
)
METRICS = (
    "battery1_power", "battery1_current", "battery1_voltage",
    "battery1_soc", "battery1_temperature", "inverter_active_power_total",
    "pcc_active_power_total", "load_active_power_total", "pv1_power",
    "pv2_power", "dc_bus_voltage", "inverter_operating_state",
)


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def read_jsonl(path: Path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def signed_i32(words) -> int:
    hi, lo = int(words[0]) & 0xFFFF, int(words[1]) & 0xFFFF
    u = ((hi << 16) | lo) & 0xFFFFFFFF
    return u - 0x100000000 if u >= 0x80000000 else u


def load_rows(bundles: list[Path], device: str = "inverter_home") -> list[dict]:
    """Load deduplicated cycles with selected metrics for one device folder."""
    cycles: dict[str, datetime] = {}
    values: dict[str, dict[str, float]] = {}
    for bundle in bundles:
        folder = bundle / ("ari" if device == "inverter_home" else "labor")
        if not (folder / "cycles.jsonl.gz").is_file():
            continue
        for r in read_jsonl(folder / "cycles.jsonl.gz"):
            if r.get("device_id") not in (None, device):
                continue
            stamp = parse_ts(r.get("completed_at") or r["started_at"])
            cycles[r["cycle_id"]] = stamp
            values.setdefault(r["cycle_id"], {})
        for r in read_jsonl(folder / "measurements.jsonl.gz"):
            cid = r.get("cycle_id")
            if cid in cycles and r.get("name") in METRICS:
                try:
                    values[cid][r["name"]] = float(r["value"])
                except (TypeError, ValueError):
                    pass
    rows = []
    seen = set()
    for cid, stamp in cycles.items():
        m = values.get(cid, {})
        if not m:
            continue
        sig = (round(stamp.timestamp(), 3), tuple(sorted(m.items())))
        if sig in seen:
            continue
        seen.add(sig)
        if "pv1_power" in m or "pv2_power" in m:
            m["pv_power"] = (m.get("pv1_power") or 0.0) + (m.get("pv2_power") or 0.0)
        if "battery1_power" in m and "inverter_active_power_total" in m:
            m["residual_p"] = (m["battery1_power"] + m["inverter_active_power_total"]
                               - (m.get("pv_power") or 0.0))
        rows.append({"time": stamp, "cycle_id": cid, "m": m})
    rows.sort(key=lambda r: r["time"])
    return rows


def load_audit_commands(bundles: list[Path]) -> list[dict]:
    best = None
    for bundle in bundles:
        p = bundle / "audit" / "control-audit.sqlite"
        if not p.is_file():
            continue
        db = sqlite3.connect("file:" + str(p.resolve()) + "?mode=ro", uri=True)
        try:
            count = db.execute("SELECT COUNT(*) FROM physical_commands").fetchone()[0]
        finally:
            db.close()
        if best is None or count > best[0]:
            best = (count, p)
    if best is None:
        return []
    db = sqlite3.connect("file:" + str(best[1].resolve()) + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    out = []
    for row in db.execute(
            "SELECT * FROM physical_commands WHERE device_id='inverter_home' "
            "ORDER BY command_audit_id"):
        item = dict(row)
        item["time"] = parse_ts(item["recorded_at"])
        try:
            readback = json.loads(item.get("readback_json") or "{}")
            transmission = json.loads(item.get("transmission_result_json") or "{}")
        except json.JSONDecodeError:
            continue
        words = list(readback.get("raw_words") or transmission.get("words") or [])
        item["words"] = words
        ctype = item.get("command_type") or ""
        if ctype == "prepare_combined_passive_target" and len(words) >= 6:
            item["gdes_w"] = signed_i32(words[0:2])
            item["blo_w"] = signed_i32(words[2:4])
            item["bup_w"] = signed_i32(words[4:6])
        elif ctype == "prepare_operating_mode_transition" and words:
            item["mode"] = int(words[0])
        out.append(item)
    db.close()
    return out


def _mean(rows, name):
    vals = [r["m"].get(name) for r in rows if r["m"].get(name) is not None]
    return statistics.fmean(vals) if vals else None


def summarize(rows: list[dict], start: datetime, end: datetime) -> dict:
    selected = [r for r in rows if start <= r["time"] < end]
    duration = (end - start).total_seconds()
    if duration >= 12:
        used = [r for r in selected if (r["time"] - start).total_seconds() >= 5.0]
    elif duration >= 8:
        used = [r for r in selected if (r["time"] - start).total_seconds() >= 3.0] or selected
    else:
        used = selected
    out = {"duration_s": round(duration, 3), "n_cycles_used": len(used)}
    for name in METRICS + ("pv_power", "residual_p"):
        vals = [r["m"].get(name) for r in used if r["m"].get(name) is not None]
        if vals:
            out[name] = {
                "mean": round(statistics.fmean(vals), 3),
                "min": round(min(vals), 3),
                "max": round(max(vals), 3),
                "n": len(vals),
            }
    return out


def build_passive_intervals(rows: list[dict], commands: list[dict]) -> list[dict]:
    out = []
    for idx, cmd in enumerate(commands):
        if cmd.get("blo_w") is None:
            continue
        if cmd.get("gdes_w") == 0 and cmd.get("blo_w") == 0 and cmd.get("bup_w") == 0:
            continue  # restoration schedule
        next_time = (commands[idx + 1]["time"]
                     if idx + 1 < len(commands) else rows[-1]["time"])
        if next_time <= cmd["time"]:
            continue
        s = summarize(rows, cmd["time"], next_time)
        bat = s.get("battery1_power", {}).get("mean")
        pv = s.get("pv_power", {}).get("mean", 0.0)
        blo = cmd["blo_w"]
        if bat is None or blo <= 0 or pv > 0.1:
            continue
        if blo < 50.0:
            # Small requests near Blo (e.g. Blo=11/battery=10) are tracking,
            # not the ~10 W low branch seen at Blo>=50.
            state = "tracking" if abs(bat - blo) <= max(10.0, 0.25 * blo) else "other"
        elif bat < max(40.0, 0.5 * blo):
            state = "low_pinned"
        elif bat >= 0.6 * blo and bat >= 40.0:
            state = "tracking"
        else:
            state = "other"
        out.append({
            "session_id_prefix": cmd.get("session_id", "")[:8],
            "command_audit_id": cmd.get("command_audit_id"),
            "recorded_at_utc": cmd["time"].isoformat(),
            "gdes_w": cmd["gdes_w"], "blo_w": blo, "bup_w": cmd["bup_w"],
            "state": state, "battery_power_w": round(bat, 3),
            "summary": s,
        })
    return out


def classify_transition_evidence(intervals: list[dict]) -> dict:
    lows = [i for i in intervals if i["state"] == "low_pinned"]
    tracks = [i for i in intervals if i["state"] == "tracking"]
    bracket = {
        "max_low_pinned_blo_w": max((i["blo_w"] for i in lows), default=None),
        "low_pinned_battery_range_w": (
            [min(i["battery_power_w"] for i in lows),
             max(i["battery_power_w"] for i in lows)] if lows else None),
        "low_pinned_count": len(lows),
        "tracking_count": len(tracks),
    }
    # Same-session low -> tracking transitions (first tracking after low).
    transitions = []
    by_session: dict[str, list[dict]] = {}
    for i in intervals:
        by_session.setdefault(i["session_id_prefix"], []).append(i)
    for sid, items in by_session.items():
        items.sort(key=lambda x: x["recorded_at_utc"])
        last_low = None
        for item in items:
            if item["state"] == "low_pinned":
                last_low = item
            elif item["state"] == "tracking" and last_low is not None:
                transitions.append({
                    "session_id_prefix": sid,
                    "preceding_low_blo_w": last_low["blo_w"],
                    "preceding_low_battery_w": last_low["battery_power_w"],
                    "trigger_blo_w": item["blo_w"],
                    "trigger_bup_w": item["bup_w"],
                    "trigger_gdes_w": item["gdes_w"],
                    "trigger_battery_w": item["battery_power_w"],
                    "trigger_command_audit_id": item["command_audit_id"],
                })
                last_low = None
    bracket["min_low_to_tracking_trigger_blo_w"] = min(
        (t["trigger_blo_w"] for t in transitions), default=None)
    # Direct mode-3 -> first schedule tracking without a sampled preceding low
    # interval (e.g. c1ccb248 Blo=240): report separately, not as low->tracking.
    first_tracking = []
    for sid, items in by_session.items():
        items.sort(key=lambda x: x["recorded_at_utc"])
        if items and items[0]["state"] == "tracking" and items[0]["blo_w"] >= 100:
            first_tracking.append({"session_id_prefix": sid,
                                   "blo_w": items[0]["blo_w"],
                                   "battery_power_w": items[0]["battery_power_w"]})
    return {"request_bracket": bracket, "same_session_transitions": transitions,
            "initial_tracking_without_sampled_low": first_tracking,
            "intervals": intervals}


def transition_indicators(intervals: list[dict]) -> list[dict]:
    """Representative pre/post metric deltas for selected trigger transitions."""
    wanted = {"cc33d297", "15954eab", "f6ba5c68", "3e9180ff"}
    out = []
    for i in intervals:
        if i["session_id_prefix"] in wanted and i["state"] == "tracking" and i["blo_w"] in (250, 300, 321, 350):
            s = i["summary"]
            out.append({
                "session_id_prefix": i["session_id_prefix"],
                "blo_w": i["blo_w"], "battery_power_w": s.get("battery1_power"),
                "battery_current_a": s.get("battery1_current"),
                "battery_voltage_v": s.get("battery1_voltage"),
                "inverter_total_w": s.get("inverter_active_power_total"),
                "pcc_raw_total_w": s.get("pcc_active_power_total"),
                "load_total_w": s.get("load_active_power_total"),
                "dc_bus_v": s.get("dc_bus_voltage"),
                "soc_pct": s.get("battery1_soc"),
                "temperature_c": s.get("battery1_temperature"),
                "operating_state": s.get("inverter_operating_state"),
                "pv_power_w": s.get("pv_power"),
            })
    return out


def current_dc_bundle(root: Path) -> dict | None:
    bundle = root / "ari-dc-supported-20261223T1635Z-1645Z"
    if not (bundle / "measurements.jsonl.gz").exists():
        return None
    vals: dict[str, dict[str, float]] = {}
    for r in read_jsonl(bundle / "measurements.jsonl.gz"):
        if r.get("name") in METRICS:
            vals.setdefault(r["cycle_id"], {})[r["name"]] = float(r["value"])
    rows = [{"m": m} for m in vals.values() if m]
    bat = [r["m"].get("battery1_power") for r in rows if r["m"].get("battery1_power") is not None]
    pv = [r["m"].get("pv1_power") for r in rows if r["m"].get("pv1_power") is not None]
    inv = [r["m"].get("inverter_active_power_total") for r in rows
           if r["m"].get("inverter_active_power_total") is not None]
    pcc = [r["m"].get("pcc_active_power_total") for r in rows
           if r["m"].get("pcc_active_power_total") is not None]
    return {
        "bundle": bundle.name,
        "classification": "current_DC_supported_not_zero_PV",
        "n_cycles": len(rows),
        "battery_power_w_mean_range": [round(statistics.fmean(bat), 3), min(bat), max(bat)] if bat else None,
        "pv1_power_w_mean": round(statistics.fmean(pv), 3) if pv else None,
        "inverter_total_w_mean": round(statistics.fmean(inv), 3) if inv else None,
        "pcc_raw_total_w_mean": round(statistics.fmean(pcc), 3) if pcc else None,
        "note": "Mode 3 Passive 0/200/400 from prior preserved report; PV1~188 W is separate DC input; not comparable to zero-PV trigger threshold.",
    }


def self_test() -> None:
    # Synthetic intervals exercise bracket/transition grouping only.
    intervals = [
        {"session_id_prefix": "s1", "recorded_at_utc": "1", "blo_w": 50, "bup_w": 400,
         "gdes_w": 0, "state": "low_pinned", "battery_power_w": 10.0,
         "command_audit_id": 1, "summary": {}},
        {"session_id_prefix": "s1", "recorded_at_utc": "2", "blo_w": 200, "bup_w": 400,
         "gdes_w": 0, "state": "low_pinned", "battery_power_w": 20.0,
         "command_audit_id": 2, "summary": {}},
        {"session_id_prefix": "s1", "recorded_at_utc": "3", "blo_w": 350, "bup_w": 400,
         "gdes_w": 0, "state": "tracking", "battery_power_w": 350.0,
         "command_audit_id": 3, "summary": {}},
        {"session_id_prefix": "s1", "recorded_at_utc": "4", "blo_w": 50, "bup_w": 400,
         "gdes_w": 0, "state": "tracking", "battery_power_w": 50.0,
         "command_audit_id": 4, "summary": {}},
    ]
    r = classify_transition_evidence(intervals)
    assert r["request_bracket"]["max_low_pinned_blo_w"] == 200
    assert r["request_bracket"]["min_low_to_tracking_trigger_blo_w"] == 350
    assert len(r["same_session_transitions"]) == 1
    assert r["same_session_transitions"][0]["trigger_blo_w"] == 350
    print("channel-transition synthetic self-test passed")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--evidence-root", default=str(Path(__file__).resolve().parents[2] / ".private-evidence"))
    ap.add_argument("--output", default=None)
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        return
    root = Path(a.evidence_root)
    bundles = [root / name for name in DEFAULT_BUNDLES if (root / name).is_dir()]
    if not bundles:
        raise SystemExit("No preserved 2026-12-22 manual bundles present")
    rows = load_rows(bundles, "inverter_home")
    commands = load_audit_commands(bundles)
    intervals = build_passive_intervals(rows, commands)
    result = {
        "contract": "ari_channel_transition_evidence_v1",
        "read_only": True,
        "physical_control": False,
        "dec22_transition_evidence": classify_transition_evidence(intervals),
        "representative_transition_indicators": transition_indicators(intervals),
        "current_dc_supported_bundle": current_dc_bundle(root),
        "note": "Reported telemetry only; internal DS F146/F15E/bit7/EF00/channel state is not exposed.",
    }
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if a.output:
        Path(a.output).write_text(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
