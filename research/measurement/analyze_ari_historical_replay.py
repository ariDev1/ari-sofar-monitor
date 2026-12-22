#!/usr/bin/env python3
"""Offline per-command historical chronology and firmware-timing analysis.

Reads only preserved private Dec22 bundles (original manual session,
automated 100 W preset, supplemental sessions) and reconstructs every
verified command, the historical command-to-command holds, full electrical
operating points, uniform initial/settling/30 s/60 s/1 min/settled windows
and comparisons with the automated preset. No device, gateway, production
database, service or network is contacted.

Missing samples remain missing. Firmware timing statements separate static
verified pass-count structure from unproven wall-clock pass rate.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_ari_charging_preset as base  # noqa: E402

UTC = timezone.utc
ORIGINAL_STAGE_REFS = {
    336: {"battery1_power": 10.0, "inverter_active_power_total": 0.0,
          "pcc_active_power_total": -50.0},
    337: {"battery1_power": 9.286, "inverter_active_power_total": 10.0,
          "pcc_active_power_total": -50.0},
    338: {"battery1_power": 8.889, "inverter_active_power_total": 10.0,
          "pcc_active_power_total": -50.0},
    339: {"battery1_power": 13.571, "inverter_active_power_total": 9.31,
          "pcc_active_power_total": -50.69},
    340: {"battery1_power": 12.571, "inverter_active_power_total": 10.0,
          "pcc_active_power_total": -50.0},
    341: {"battery1_power": 15.714, "inverter_active_power_total": 8.0,
          "pcc_active_power_total": -50.0},
    342: {"battery1_power": 350.0, "inverter_active_power_total": -327.5,
          "pcc_active_power_total": -399.375},
    343: {"battery1_power": 150.0, "inverter_active_power_total": -129.231,
          "pcc_active_power_total": -201.807},
    344: {"battery1_power": 100.0, "inverter_active_power_total": -82.566,
          "pcc_active_power_total": -153.234},
}
FIRMWARE_TIMING = {
    "static_verified": {
        "regulation_function": "V120 DS 0x87BA5 called from background loop 0x8F167",
        "handler": "V120 DS 0x8C5E8 (B2/00 0x1187/6 handler)",
        "helper": "0x8AF8C helper bounds; allocator 0x876AA",
        "counters_are_pass_counts_not_seconds": True,
        "hysteresis_pass_count": 500,
        "dwell_pass_count": 600,
        "update_divider_passes": "5 (50 only if 3C5@22 bit6 is set)",
        "ramp_per_pass": 0.7,
        "filter_per_pass": 0.05,
        "slew_per_pass": 445,
        "factor_per_pass": 0.002,
        "chint_average_samples": 500,
        "reset_scope": ("DS startup reset only; internal filters, counters, "
                        "latches and helper bounds survive later Passive "
                        "schedule writes and mode transitions"),
        "identical_schedule_rewrite_static_effect": (
            "Rewriting identical 0x1187/6 values re-enters 0x8C5E8 with flag 1, "
            "rewrites Gdes/targets/P4/P5 and the Gdes>|9| status bit, but does "
            "not reset filters, 500/600 counters, F26 latch or helper bounds."),
    },
    "unproven": [
        "exact wall-clock DS pass rate and relation of passes to seconds",
        "exact runtime internal flags/counters/filters/feedback values",
        "physical identical-schedule rewrite convergence effect",
        "physical plant/current-loop and telemetry latency decomposition",
        "independent AC/DC physical energy balance",
    ],
}


def _stage_windows(rows, command_time, next_time, refs, hold_s):
    def summary(start, end):
        return base.summarize_rows(rows, start, end)

    end = next_time or (rows[-1]["time"] + timedelta(seconds=1))
    first = next((row for row in rows if command_time <= row["time"] < end),
                 None)
    settled_start = None
    settling_s = None
    if refs:
        for row in rows:
            if not (command_time <= row["time"] < end):
                continue
            ok = True
            for key, ref in refs.items():
                value = row["vals"].get(key)
                if value is None or abs(value - ref) > 20.0:
                    ok = False
                    break
            if ok:
                settled_start = row["time"]
                settling_s = round(
                    (row["time"] - command_time).total_seconds(), 3)
                break
    settled = (summary(settled_start, end)
               if settled_start is not None else None)
    fixed = {}
    for seconds in (30, 60):
        available = hold_s + 1e-9 >= seconds
        fixed[f"{seconds}s"] = {
            "available": available,
            "summary": (summary(command_time,
                                command_time + timedelta(seconds=seconds))
                        if available else None),
        }
    minute_intervals = []
    count = int(hold_s // 60) + (1 if hold_s % 60 > 1e-6 else 0)
    for index in range(count):
        start_s = index * 60.0
        end_s = min((index + 1) * 60.0, hold_s)
        available = hold_s + 1e-9 >= end_s - 1e-9
        minute_intervals.append({
            "interval": index + 1,
            "window_start_s": start_s,
            "window_end_s": end_s,
            "partial": (end_s - start_s) < 60.0 - 1e-6,
            "summary": (summary(command_time + timedelta(seconds=start_s),
                                command_time + timedelta(seconds=end_s))
                        if available else None),
        })
    return {
        "initial_response": {
            "available": first is not None,
            "first_fresh_response_s": (
                round((first["time"] - command_time).total_seconds(), 3)
                if first is not None else None),
            "metrics": (base.compact_metrics(summary(first["time"],
                                                     first["time"] +
                                                     timedelta(milliseconds=1)))
                        if first is not None else None),
        },
        "settling": {
            "available": settled_start is not None,
            "settled_after_s": settling_s,
            "settling_interval": (
                base.compact_metrics(summary(command_time,
                                             settled_start +
                                             timedelta(milliseconds=1)))
                if settled_start is not None else None),
        },
        "first_30s": fixed["30s"],
        "first_60s": fixed["60s"],
        "one_minute_intervals": minute_intervals,
        "complete_settled_interval": {
            "started_at": base.fmt_utc(settled_start),
            "duration_s": (round((end - settled_start).total_seconds(), 3)
                           if settled_start is not None else None),
            "n_cycles": settled["n_cycles"] if settled else 0,
            "metrics": (base.compact_metrics(settled) if settled else None),
        } if settled else None,
    }


def reconstruct_original(rows, audit, session_id):
    session = audit["sessions"][session_id]
    commands = base.replay_session_state(
        base.session_commands(audit, session_id),
        (base.load_original_snapshot(audit, session_id) or {}).get(
            "original_values") or base.DEFAULT_STATE)
    stages = []
    for index, command in enumerate(commands):
        next_command = commands[index + 1] if index + 1 < len(commands) else None
        end = (next_command["recorded_at"] if next_command
               else (session["finished_dt"] or rows[-1]["time"]))
        duration = round((end - command["recorded_at"]).total_seconds(), 3)
        refs = ORIGINAL_STAGE_REFS.get(command["command_audit_id"])
        settled_refs = None
        if refs:
            pass
        # Uniform comparison uses the historical 5-second guard for the
        # published settled point, plus full separate temporal windows.
        settled_refs = refs
        stages.append({
            "command_audit_id": command["command_audit_id"],
            "recorded_at_utc": base.fmt_utc(command["recorded_at"]),
            "command_type": command["command_type"],
            "raw_encoded_words": command["raw_encoded_words"],
            "readback_raw_words": command["readback_raw_words"],
            "readback_match": command["readback_match"],
            "state_after": {
                key: command["state_after"].get(key)
                for key in ("energy_storage_mode", "gdes_w", "blo_w", "bup_w",
                            "timeout_s", "timeout_action")},
            "next_command_at_utc": base.fmt_utc(
                next_command["recorded_at"]) if next_command else None,
            "command_to_command_s": duration,
            "whole_interval": {
                "n_cycles": base.summarize_rows(
                    rows, command["recorded_at"], end)["n_cycles"],
                "metrics": base.compact_metrics(base.summarize_rows(
                    rows, command["recorded_at"], end))},
            "settled_after_5s": (
                base.compact_metrics(base.summarize_rows(
                    rows, command["recorded_at"] + timedelta(seconds=5), end))
                if duration > 5.0 else None),
            "windows": _stage_windows(
                rows, command["recorded_at"],
                next_command["recorded_at"] if next_command else None,
                settled_refs, duration),
        })
    return {
        "session_id": session_id,
        "started_at_utc": session["started_at"],
        "finished_at_utc": session["finished_at"],
        "status": session["status"],
        "commands": stages,
        "command_to_command_total_hold_s": round(sum(
            item["command_to_command_s"] for item in stages[:9]), 3),
        "final_100w_hold_to_110w_s": stages[8]["command_to_command_s"],
    }


def reconstruct_supplemental(rows, audit, sessions):
    out = {}
    for short, session_id in sessions.items():
        session = audit["sessions"].get(session_id)
        if not session:
            continue
        commands = base.replay_session_state(
            base.session_commands(audit, session_id), base.DEFAULT_STATE)
        items = []
        for index, command in enumerate(commands):
            next_command = (commands[index + 1]
                            if index + 1 < len(commands) else None)
            end = (next_command["recorded_at"] if next_command
                   else (session["finished_dt"] or rows[-1]["time"]))
            duration = round(
                (end - command["recorded_at"]).total_seconds(), 3)
            items.append({
                "command_audit_id": command["command_audit_id"],
                "recorded_at_utc": base.fmt_utc(command["recorded_at"]),
                "raw_encoded_words": command["raw_encoded_words"],
                "readback_match": command["readback_match"],
                "state_after": {
                    key: command["state_after"].get(key)
                    for key in ("energy_storage_mode", "gdes_w", "blo_w", "bup_w")},
                "command_to_command_s": duration,
                "settled_after_5s": (
                    base.compact_metrics(base.summarize_rows(
                        rows, command["recorded_at"] +
                        timedelta(seconds=5), end))
                    if duration > 5.0 else None),
            })
        out[short] = {
            "session_id": session_id,
            "started_at_utc": session["started_at"],
            "finished_at_utc": session["finished_at"],
            "status": session["status"],
            "commands": items,
        }
    return out


def reconstruct_preset_timing(preset_bundle, original_bundle_dirs):
    rows_preset = base.load_bundle_rows(preset_bundle)
    audit = base.load_audit(Path(preset_bundle) / "audit" /
                            "control-audit.sqlite")
    preset = base.reconstruct_preset(
        audit, rows_preset, base.verify_bundle_manifest(preset_bundle))
    rows_orig = []
    for directory in original_bundle_dirs:
        if Path(directory).exists():
            rows_orig.extend(base.load_bundle_rows(directory))
    dedup = {row["cycle_id"]: row for row in rows_orig}
    rows_orig = sorted(dedup.values(), key=lambda row: row["time"])
    comparison = {}
    for key, stage_index, config in (
            ("350", 1, {"mode": 3, "gdes_w": -100, "blo_w": 350,
                        "bup_w": 400}),
            ("150", 2, {"mode": 3, "gdes_w": -100, "blo_w": 150,
                        "bup_w": 400}),
            ("100", 3, {"mode": 3, "gdes_w": -100, "blo_w": 100,
                        "bup_w": 400})):
        stage = preset["stages"][stage_index]
        original_session = audit["sessions"].get(base.ORIGINAL_SESSION_ID)
        manual_commands = base.session_commands(audit, base.ORIGINAL_SESSION_ID)
        original_cmd = next(
            item for item in manual_commands
            if item["command_audit_id"] ==
            {"350": 342, "150": 343, "100": 344}[key])
        manual_next = next(
            (item for item in manual_commands
             if item["recorded_at"] > original_cmd["recorded_at"]),
            original_session["finished_dt"])
        original_summary = base.summarize_rows(
            rows_orig, original_cmd["recorded_at"] + timedelta(seconds=5),
            manual_next["recorded_at"] if isinstance(manual_next, dict)
            else manual_next)
        preset_summary = {
            "n_cycles": stage["settled_tail"]["n_cycles"],
            "duration_s": stage["settled_tail"]["duration_s"],
            "metrics": stage["settled_tail"]["metrics"],
        }
        comparison[key] = {
            "historical_command_to_command_s": stage["command_to_next_command_s"],
            "preset_stage_event_duration_s": stage["stage_event_duration_s"],
            "preset_command_to_complete_s": stage["stage_completed_duration_from_command_s"],
            "preset_first_battery_target_s": stage["first_battery_target_s"],
            "preset_first_all_metrics_settled_s": stage["first_all_metrics_settled_s"],
            "preset_response_verified": stage["response_verified"],
            "preset_settled_tail_to_next_s": stage["settled_tail_to_next_command_s"],
            "preset_settled_point": preset_summary,
            "original_settled_point": {
                "n_cycles": original_summary["n_cycles"],
                "duration_s": original_summary["duration_s"],
                "metrics": base.compact_metrics(original_summary)},
        }
    return {
        "preset": preset,
        "comparisons": comparison,
    }


def build_summary(args):
    original_bundles = [Path(p) for p in args.original_bundle]
    followup = original_bundles[-1]
    rows_original = []
    for directory in original_bundles:
        if directory.exists():
            rows_original.extend(base.load_bundle_rows(directory))
    dedup = {row["cycle_id"]: row for row in rows_original}
    rows_original = sorted(dedup.values(), key=lambda row: row["time"])
    audit = base.load_audit(followup / "audit" / "control-audit.sqlite")
    original = reconstruct_original(
        rows_original, audit, base.ORIGINAL_SESSION_ID)
    supplemental_rows = base.load_bundle_rows(args.supplemental_bundle) \
        if Path(args.supplemental_bundle).exists() else []
    supplemental_audit_path = (
        Path(args.supplemental_bundle) / "audit" / "control-audit.sqlite")
    supplemental_audit = (
        base.load_audit(supplemental_audit_path)
        if supplemental_audit_path.is_file() else audit)
    supplemental = reconstruct_supplemental(
        supplemental_rows, supplemental_audit, base.SUPPLEMENTAL_SESSIONS)
    preset = reconstruct_preset_timing(
        args.preset_bundle, [str(p) for p in original_bundles])
    preset_timing = {
        "preset_total_duration_s": preset["preset"]["preset_total_duration_s"],
        "stages_completed": preset["preset"]["stages_completed"],
        "interspersed_early_advance": {
            "historical_150w_dwell_s": original["commands"][7][
                "command_to_command_s"],
            "automated_150w_command_to_next_s":
                preset["comparisons"]["150"]["historical_command_to_command_s"],
            "automated_150w_settled_tail_to_next_s":
                preset["comparisons"]["150"]["preset_settled_tail_to_next_s"],
        },
        "matched_points": preset["comparisons"],
    }
    return {
        "contract": "ari_historical_replay_analysis_v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "read_only": True,
        "evidence": {
            "original_bundles": [
                base.verify_bundle_manifest(path) for path in original_bundles
                if path.exists()],
            "preset_bundle": base.verify_bundle_manifest(args.preset_bundle),
            "supplemental_bundle": (
                base.verify_bundle_manifest(args.supplemental_bundle)
                if Path(args.supplemental_bundle).exists() else None),
        },
        "original_manual_session": original,
        "supplemental_sessions": supplemental,
        "automated_preset_timing": preset_timing,
        "firmware_timing_report": FIRMWARE_TIMING,
        "historical_replay_preset_plan": {
            "preset_id": "historical_100w_charging",
            "label": "Historical 100 W charging",
            "stages": [
                {
                    "command_audit_id": item["command_audit_id"],
                    "recorded_at_utc": item["recorded_at_utc"],
                    "raw_encoded_words": item["raw_encoded_words"],
                    "hold_s": item["command_to_command_s"],
                    "state_after": item["state_after"],
                }
                for item in original["commands"][:9]],
            "total_hold_s": original["command_to_command_total_hold_s"],
            "omitted_historical_after_final_100w": {
                "command_audit_id": original["commands"][9][
                    "command_audit_id"],
                "raw_encoded_words": original["commands"][9][
                    "raw_encoded_words"],
                "reason": ("Blo=110 followed the 100 W dwell and preceded "
                           "restoration; preset ends after the historical "
                           "100 W dwell and leaves restoration separate."),
            },
        },
        "note": ("Read-only offline analysis of preserved private evidence; "
                 "no production database, device, gateway or service was "
                 "contacted during the active operator experiment."),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset-bundle",
                        default=base.DEFAULT_PRESET_BUNDLE)
    parser.add_argument("--supplemental-bundle",
                        default=base.DEFAULT_SUPPLEMENTAL_BUNDLE)
    parser.add_argument("--original-bundle", action="append",
                        default=list(base.DEFAULT_ORIGINAL_BUNDLES))
    parser.add_argument("--output", default=None)
    args = parser.parse_args()
    summary = build_summary(args)
    payload = json.dumps(summary, indent=2, sort_keys=True,
                         ensure_ascii=False) + "\n"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        output.write_text(payload, encoding="utf-8")
    print(json.dumps({
        "original_commands": len(summary["original_manual_session"]["commands"]),
        "historical_total_hold_s":
            summary["original_manual_session"][
                "command_to_command_total_hold_s"],
        "preset_total_duration_s":
            summary["automated_preset_timing"]["preset_total_duration_s"],
        "historical_150w_dwell_s":
            summary["automated_preset_timing"]["interspersed_early_advance"][
                "historical_150w_dwell_s"],
        "automated_150w_dwell_s":
            summary["automated_preset_timing"]["interspersed_early_advance"][
                "automated_150w_command_to_next_s"],
        "evidence_verified": {
            key: (value or {}).get("verified")
            for key, value in summary["evidence"].items()
            if key != "original_bundles"} | {
            "original_bundles": [
                item.get("verified")
                for item in summary["evidence"]["original_bundles"]]},
    }, indent=2))


if __name__ == "__main__":
    main()
