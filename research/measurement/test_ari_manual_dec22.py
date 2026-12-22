#!/usr/bin/env python3
"""Synthetic tests for the 2026-12-22 manual-experiment analyzer."""
import gzip
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_ari_manual_dec22 as a  # noqa: E402

UTC = timezone.utc


def _ts(value):
    return value.isoformat()


def _write_jsonl_gz(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _make_bundle(root):
    bundle = root / "bundle"
    # Audit schema subset used by the analyzer.
    audit_path = bundle / "audit" / "control-audit.sqlite"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(audit_path)
    db.execute("CREATE TABLE control_sessions (session_id TEXT, started_at TEXT, "
               "finished_at TEXT, device_id TEXT, status TEXT)")
    db.execute("CREATE TABLE physical_commands (command_audit_id INTEGER, "
               "session_id TEXT, recorded_at TEXT, command_type TEXT, device_id TEXT, "
               "payload_json TEXT, transmission_result_json TEXT, "
               "readback_json TEXT, physical_transmission INTEGER)")
    base = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    session1 = "ari-session"
    db.execute("INSERT INTO control_sessions VALUES (?,?,?,?,?)",
               (session1, _ts(base), _ts(base + timedelta(seconds=220)),
                "inverter_home", "ended_after_physical_restoration"))
    commands = [
        (1, session1, base + timedelta(seconds=10),
         "prepare_operating_mode_transition", [3]),
        (2, session1, base + timedelta(seconds=20),
         "prepare_combined_passive_target", [0, 0, 0, 100, 0, 400]),
        (3, session1, base + timedelta(seconds=50),
         "prepare_combined_passive_target", [65535, 65436, 0, 300, 0, 400]),
        (4, session1, base + timedelta(seconds=90),
         "prepare_combined_passive_target", [0, 100, 0, 100, 0, 400]),
        (5, session1, base + timedelta(seconds=150),
         "prepare_combined_passive_target", [0, 0, 0, 100, 0, 400]),
        (6, session1, base + timedelta(seconds=210),
         "prepare_combined_passive_target", [0, 0, 0, 0, 0, 0]),
        (7, session1, base + timedelta(seconds=212),
         "prepare_operating_mode_transition", [0]),
    ]
    for cid, sid, at, ctype, words in commands:
        readback = {"match": True, "raw_words": words, "value": None}
        db.execute("INSERT INTO physical_commands VALUES (?,?,?,?,?,?,?,?,?)",
                   (cid, sid, _ts(at), ctype, "inverter_home", "{}", "{}",
                    json.dumps(readback), 1))
    labor_base = datetime(2026, 12, 22, 17, 38, 57, tzinfo=UTC)
    session2 = "labor-session"
    db.execute("INSERT INTO control_sessions VALUES (?,?,?,?,?)",
               (session2, _ts(labor_base),
                _ts(labor_base + timedelta(seconds=113)),
                "inverter_lab", "ended_after_physical_restoration"))
    lcommands = [
        (8, session2, labor_base + timedelta(seconds=9),
         "prepare_operating_mode_transition", [3]),
        (9, session2, labor_base + timedelta(seconds=19),
         "prepare_combined_passive_target", [0, 0, 0, 50, 0, 400]),
        (10, session2, labor_base + timedelta(seconds=84),
         "prepare_combined_passive_target", [65535, 65436, 0, 50, 0, 400]),
        (11, session2, labor_base + timedelta(seconds=112),
         "prepare_combined_passive_target", [0, 0, 0, 0, 0, 0]),
        (12, session2, labor_base + timedelta(seconds=113),
         "prepare_operating_mode_transition", [0]),
    ]
    for cid, sid, at, ctype, words in lcommands:
        readback = {"match": True, "raw_words": words, "value": None}
        db.execute("INSERT INTO physical_commands VALUES (?,?,?,?,?,?,?,?,?)",
                   (cid, sid, _ts(at), ctype, "inverter_lab", "{}", "{}",
                    json.dumps(readback), 1))
    db.commit()
    db.close()

    ari_cycles, ari_meas = [], []
    for second in range(0, 211):
        stamp = base + timedelta(seconds=second)
        cid = f"ari-{second}"
        ari_cycles.append({"cycle_id": cid, "device_id": "inverter_home",
                           "started_at": _ts(stamp), "completed_at": _ts(stamp)})
        if 50 <= second < 90:
            bat, inv, pcc = 300.0, -280.0, -350.0
        elif 90 <= second < 210:
            bat, inv, pcc = 100.0, -80.0, -150.0
        elif 20 <= second < 50:
            bat, inv, pcc = 15.0, 5.0, -55.0
        else:
            bat, inv, pcc = 0.0, 0.0, -50.0
        values = {
            "battery1_power": bat, "battery1_voltage": 400.0,
            "battery1_current": bat / 400.0, "battery1_soc": 60.0,
            "battery1_temperature": 23.0, "inverter_active_power_total": inv,
            "pcc_active_power_total": pcc, "load_active_power_total": 240.0,
            "pv1_power": 0.0, "pv2_power": 0.0, "dc_bus_voltage": 680.0,
            "inverter_reactive_power_total": 0.0,
            "power_factor_total_reported": -1.0,
        }
        for name, value in values.items():
            ari_meas.append({"cycle_id": cid, "device_id": "inverter_home",
                             "name": name, "value": value})
    _write_jsonl_gz(bundle / "ari" / "cycles.jsonl.gz", ari_cycles)
    _write_jsonl_gz(bundle / "ari" / "measurements.jsonl.gz", ari_meas)

    lab_cycles, lab_meas = [], []
    for second in range(0, 113):
        stamp = labor_base + timedelta(seconds=second)
        cid = f"lab-{second}"
        lab_cycles.append({"cycle_id": cid, "device_id": "inverter_lab",
                           "started_at": _ts(stamp), "completed_at": _ts(stamp)})
        values = {
            "battery1_power": 45.0 if 19 <= second < 112 else 0.0,
            "battery1_voltage": 405.0, "battery1_current": 0.12,
            "battery1_soc": 79.0, "battery1_temperature": 23.0,
            "inverter_active_power_total": -30.0 if 19 <= second < 112 else 0.0,
            "pcc_active_power_total": 0.0 if second >= 19 else -10.0,
            "load_active_power_total": 205.0, "pv1_power": 0.0,
            "pv2_power": 0.0, "dc_bus_voltage": 690.0,
            "inverter_reactive_power_total": 0.0,
            "power_factor_total_reported": -1.0,
        }
        for name, value in values.items():
            lab_meas.append({"cycle_id": cid, "device_id": "inverter_lab",
                             "name": name, "value": value})
    _write_jsonl_gz(bundle / "labor" / "cycles.jsonl.gz", lab_cycles)
    _write_jsonl_gz(bundle / "labor" / "measurements.jsonl.gz", lab_meas)
    return bundle


class TestManualAnalyzer(unittest.TestCase):
    def test_synthetic_reconstruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = _make_bundle(Path(tmp))
            report = a.analyze([bundle])
            self.assertEqual(report["contract"], a.CONTRACT)
            self.assertEqual(report["audit_inventory"]["readback_match_true"], 12)
            self.assertEqual(
                report["audit_inventory"]["restoration"][
                    "active_in_progress_sessions"], [])
            ari_passive = [i for i in report["intervals"]
                           if i["device_id"] == "inverter_home"
                           and i["command"]["gdes_w"] is not None]
            low = [i for i in ari_passive if i["low_branch"]]
            tracking = [i for i in ari_passive if i["tracking"]]
            self.assertEqual(len(low), 1)       # Blo100 pre-trigger
            self.assertEqual(len(tracking), 3)  # trigger + two Gdes steps
            self.assertEqual(report["pre_trigger_low_branch"]["battery_range"],
                             [15.0, 15.0])
            self.assertEqual(
                report["post_trigger_gdes"]["matched_groups"], 1)
            self.assertEqual(
                report["post_trigger_gdes"]["matched_intervals"], 2)
            slope = report["post_trigger_gdes"][
                "within_group_slope_span_ge_100w"]
            self.assertEqual(slope["battery_power_w"]["slope"], 0.0)
            self.assertAlmostEqual(
                slope["pcc_active_power_total_raw_w"]["slope"], 0.0, places=6)
            self.assertEqual(report["tracking_model"]["duration_ge_12s"][
                "battery_vs_blo"]["slope"], 1.0)
            lab = report["labor_passive_50w"]
            self.assertEqual(len(lab), 2)
            self.assertEqual(lab[0]["command"]["blo_w"], 50)
            self.assertEqual(lab[0]["pcc_import_w"]["mean"], 0.0)
            self.assertEqual(report["last_audited_states"][0][
                "last_audited_mode"] if "last_audited_states" in report
                else report["audit_inventory"]["last_audited_states_at_cutoff"][0][
                    "last_audited_mode"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
