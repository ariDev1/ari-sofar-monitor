#!/usr/bin/env python3
"""Synthetic tests for the 2026-12-23 Labor physical mode analyzer."""
import gzip
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_labor_mode4_physical as analyzer  # noqa: E402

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
    lab = bundle / "telemetry" / "labor"
    cycles, measurements = [], []
    # One representative cycle at the middle of each named stable segment.
    values_by_segment = {
        "10:05:20": (0, -15.0, 29.0, 3.14, 260.0, 27.25),
        "10:06:30": (3, 4.5, 10.8, -3.3, 259.4, 14.1),
        "10:08:30": (3, 5.2, 10.0, 18.3, 200.0, 0.0),
        "10:10:00": (0, 30.0, -16.2, -1.3, 198.5, 2.1),
        "10:13:10": (4, 3.3, 3.3, 5.6, 200.0, 2.2),
        "10:14:00": (3, 13.5, -3.3, 4.9, 200.0, 0.5),
        "10:16:00": (4, 31.0, -16.3, -0.3, 200.2, 0.1),
        "10:19:00": (4, 30.0, -14.6, -0.3, 200.0, 0.0),
        "11:00:00": (4, 26.6, -10.5, 0.2, 225.3, 5.2),
        "14:09:10": (4, 53.0, -39.7, 0.0, 260.0, 0.0),
        "14:09:50": (3, 63.6, -48.7, -0.9, 260.0, 0.0),
        "14:10:30": (0, 46.9, -38.1, 0.3, 260.0, 0.0),
        "14:11:15": (3, 117.8, -106.8, -54.3, 260.0, 0.0),
        "14:11:42": (3, -220.0, 60.0, 220.0, 260.0, 40.0),
        "14:14:00": (4, 45.2, -40.5, 0.6, 259.4, 0.0),
    }
    for idx, (hhmmss, spec) in enumerate(values_by_segment.items()):
        hour, minute, second = map(int, hhmmss.split(":"))
        stamp = datetime(2026, 12, 23, hour, minute, second, tzinfo=UTC)
        cid = f"cycle-{idx}"
        cycles.append({"cycle_id": cid, "device_id": "inverter_lab",
                       "started_at": _ts(stamp), "completed_at": _ts(stamp)})
        if len(spec) == 6:
            bat, inv, pcc, load, sysload = spec[1:]
        else:
            bat, inv, pcc, load, sysload = spec[0], None, None, None, None
        metrics = {
            "battery1_power": bat, "battery1_voltage": 406.0,
            "battery1_current": 0.15, "battery1_soc": 80.0,
            "battery1_temperature": 23.0,
            "inverter_active_power_total": inv,
            "pcc_active_power_total": pcc,
            "load_active_power_total": load,
            "active_power_load_system_reported": sysload,
            "pv1_power": 0.0, "pv2_power": 0.0, "dc_bus_voltage": 688.0,
            "pcc_current_l1": 9.59, "pcc_current_l2": 9.59,
            "pcc_current_l3": 9.59,
            "power_factor_total_reported": -1.0,
        }
        for name, value in metrics.items():
            if value is not None:
                measurements.append({
                    "cycle_id": cid, "device_id": "inverter_lab",
                    "name": name, "value": value})
    _write_jsonl_gz(lab / "cycles.jsonl.gz", cycles)
    _write_jsonl_gz(lab / "measurements.jsonl.gz", measurements)

    mode_times = [
        ("10:05:37", 0), ("10:05:51", 3), ("10:09:29", 0),
        ("10:13:04", 4), ("10:13:27", 3), ("10:15:44", 4),
        ("14:09:31", 3), ("14:10:13", 0), ("14:11:01", 3),
        ("14:11:39", 4),
    ]
    snaps, blocks, avals = [], [], []
    for idx, (hhmmss, mode) in enumerate(mode_times):
        hour, minute, second = map(int, hhmmss.split(":"))
        stamp = datetime(2026, 12, 23, hour, minute, second, tzinfo=UTC)
        snap_id, block_id = f"snap-{idx}", f"block-{idx}"
        snaps.append({
            "snapshot_id": snap_id, "device_id": "inverter_lab",
            "kind": "diagnostics_energy_storage_mode",
            "started_at": _ts(stamp - timedelta(milliseconds=50)),
            "completed_at": _ts(stamp), "catalogue_id": "test",
            "catalogue_version": "test", "decoder_version": "test",
        })
        blocks.append({
            "block_id": block_id, "snapshot_id": snap_id,
            "parameter_id": "energy_storage_mode", "start_address": 4368,
            "register_count": 1, "request_started_at": _ts(stamp),
            "response_received_at": _ts(stamp), "latency_ms": 1.0,
            "outcome": "success", "error": None,
            "raw_words_json": json.dumps([mode]),
            "decode_outcome": "success", "decode_error": None,
            "storage_outcome": "success", "storage_error": None,
        })
        avals.append({
            "value_id": idx + 1, "block_id": block_id,
            "value_json": mode, "unit": "mode",
            "interpretation": "raw", "semantic_status": "provisional",
            "definition_source": "test", "decoder_version": "test",
        })
    _write_jsonl_gz(lab / "auxiliary_snapshots.jsonl.gz", snaps)
    _write_jsonl_gz(lab / "auxiliary_blocks.jsonl.gz", blocks)
    _write_jsonl_gz(lab / "auxiliary_values.jsonl.gz", avals)

    audit = bundle / "audit" / "control-audit.sqlite"
    audit.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(audit)
    db.execute(
        "CREATE TABLE control_sessions (session_id TEXT, started_at TEXT, "
        "finished_at TEXT, device_id TEXT, firmware TEXT, operator TEXT, "
        "status TEXT, physical_transmission INTEGER)")
    db.execute(
        "CREATE TABLE physical_commands (command_audit_id INTEGER, "
        "session_id TEXT, recorded_at TEXT, command_type TEXT, device_id TEXT, "
        "firmware TEXT, payload_json TEXT, transmission_result_json TEXT, "
        "readback_json TEXT, electrical_before_json TEXT, "
        "electrical_after_json TEXT, physical_transmission INTEGER, "
        "execution_classification TEXT)")
    db.execute(
        "CREATE TABLE physical_audit_events (event_id INTEGER, "
        "session_id TEXT, sequence INTEGER, created_at TEXT, "
        "event_type TEXT, payload_json TEXT, previous_hash TEXT, "
        "entry_hash TEXT)")
    session = "lab-session"
    db.execute(
        "INSERT INTO control_sessions VALUES (?,?,?,?,?,?,?,?)",
        (session, "2026-12-23T14:09:06+00:00",
         "2026-12-23T14:11:39+00:00", "inverter_lab", "V112351",
         "owner-on-site", "ended_after_physical_restoration", 0))
    payload = {
        "register_hex": "0x1110", "register_address": 4368,
        "register_width": 1, "original_value": {"energy_storage_mode": 4},
        "proposed_value": {"energy_storage_mode": 3},
        "raw_encoded_words": [3],
    }
    transmission = {
        "request_id": "req-1", "outcome": "success",
        "outcome_unknown": False, "raw_request_hex": "01 10 11 10 00 01 02 00 03 E5 C0",
        "raw_response_hex": "01 10 11 10 00 01 05 30",
        "timing": {"gateway_processing_ms": 478.8,
                   "write_transmission_ack_ms": 415.5,
                   "serial_response_latency_ms": 34.9,
                   "readback_verified_ms": 63.3},
    }
    readback = {
        "match": True, "raw_words": [3], "value": 3,
        "observed_at": "2026-12-23T14:09:31.768601+00:00",
        "source": "gateway_immediate_fc03_readback_after_fc16",
    }
    db.execute(
        "INSERT INTO physical_commands VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (1, session, "2026-12-23T14:09:31.769886+00:00",
         "prepare_operating_mode_transition", "inverter_lab", "V112351",
         json.dumps(payload), json.dumps(transmission),
         json.dumps(readback), "{}", "{}", 1,
         "physical_inverter_commissioning"))
    verification = {
        "action": "apply", "status": "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED",
        "timing": {"action": "apply", "register_hex": "0x1110",
                   "register_width": 1,
                   "command_type": "prepare_operating_mode_transition",
                   "total_s": 0.856, "write_s": 0.489},
    }
    restoration = {
        "status": "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED",
        "physical_transmission": True,
        "completed_steps": [
            {"kind": "passive_schedule",
             "status": "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED"},
            {"kind": "operating_mode",
             "status": "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED"},
        ],
        "current_verified_values": {"energy_storage_mode": 4,
                                    "gdes_w": 0, "blo_w": 0, "bup_w": 0},
    }
    db.execute(
        "INSERT INTO physical_audit_events VALUES (?,?,?,?,?,?,?,?)",
        (1, session, 1, "2026-12-23T14:09:31.832409+00:00",
         "physical_command_verification_recorded",
         json.dumps(verification), "", "hash"))
    db.execute(
        "INSERT INTO physical_audit_events VALUES (?,?,?,?,?,?,?,?)",
        (2, session, 2, "2026-12-23T14:11:39.116146+00:00",
         "physical_restoration_sequence_completed",
         json.dumps(restoration), "", "hash"))
    db.commit()
    db.close()
    return bundle


class TestLaborMode4PhysicalAnalyzer(unittest.TestCase):
    def test_synthetic_reconstruction(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = _make_bundle(Path(tmp))
            report = analyzer.analyze(bundle)
            self.assertEqual(report["contract"], analyzer.CONTRACT)
            self.assertTrue(report["read_only"])
            self.assertFalse(report["physical_control"])
            self.assertEqual(report["audit_inventory"]["sessions_total"], 1)
            self.assertEqual(
                report["audit_inventory"]["active_in_progress_sessions"], [])
            self.assertEqual(
                report["audit_inventory"]["physical_transmissions"], 1)
            self.assertEqual(report["audit_inventory"]["readback_verified"], 1)
            self.assertEqual(report["audit_inventory"]["readback_mismatches"], 0)
            self.assertEqual(report["audit_inventory"]["uncertain_outcomes"], 0)
            self.assertEqual(
                len(report["verification_timings"]), 1)
            self.assertEqual(
                len(report["restoration_events"]), 1)
            self.assertEqual(report["final_mode_readback"]["value"], 4)
            self.assertEqual(
                [item["value"] for item in report["mode_transitions"]],
                [0, 3, 0, 4, 3, 4, 3, 0, 3, 4])
            self.assertFalse(report["threshold_0x1130_readback_present"])
            comparison = report["comparisons"][
                "peak_mode4_load200_minus_self_use_load200"]
            self.assertAlmostEqual(
                comparison["battery1_power"]["delta_mean"], 0.5, places=3)
            self.assertAlmostEqual(
                comparison["pcc_active_power_total"]["delta_mean"], 1.0,
                places=3)
            passive_delta = report["comparisons"][
                "passive_127_400_minus_passive_63_400"]["battery1_power"]
            self.assertAlmostEqual(
                passive_delta["delta_mean"], 54.2, places=3)
            self.assertAlmostEqual(
                report["segments"]["passive_127_400_1411"]["metrics"][
                    "pcc_import_w"]["mean"], 54.3, places=3)
            blob = json.dumps(report)
            self.assertNotIn("/" + "home/", blob)


if __name__ == "__main__":
    unittest.main(verbosity=2)
