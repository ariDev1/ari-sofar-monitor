"""Read-only Activity Log backend contracts (synthetic, no hardware)."""
from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
import sqlite3

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.storage import Store
from test_interactive_control import _add_aux, _service


LATEST_SESSION = "session-latest-restoration"
FAILED_SESSION = "session-with-failures"
LAB_SESSION = "session-labor-preparation"
REGISTERS = [
    ("prepare_operating_mode_transition", 0x1110, "0x1110", 1,
     {"energy_storage_mode": 0}, {"energy_storage_mode": 3}),
    ("prepare_combined_passive_target", 0x1187, "0x1187", 6,
     {"gdes_w": 0, "blo_w": 0, "bup_w": 0},
     {"gdes_w": 0, "blo_w": 50, "bup_w": 400}),
    ("prepare_combined_passive_target", 0x1187, "0x1187", 6,
     {"gdes_w": 0, "blo_w": 50, "bup_w": 400},
     {"gdes_w": 0, "blo_w": 50, "bup_w": 200}),
    ("prepare_combined_passive_target", 0x1187, "0x1187", 6,
     {"gdes_w": 0, "blo_w": 50, "bup_w": 200},
     {"gdes_w": 0, "blo_w": 100, "bup_w": 200}),
    ("prepare_combined_passive_target", 0x1187, "0x1187", 6,
     {"gdes_w": 0, "blo_w": 100, "bup_w": 200},
     {"gdes_w": 0, "blo_w": 100, "bup_w": 400}),
    ("prepare_combined_passive_target", 0x1187, "0x1187", 6,
     {"gdes_w": 0, "blo_w": 100, "bup_w": 400},
     {"gdes_w": 0, "blo_w": 50, "bup_w": 400}),
    ("prepare_combined_passive_target", 0x1187, "0x1187", 6,
     {"gdes_w": 0, "blo_w": 50, "bup_w": 400},
     {"gdes_w": 0, "blo_w": 0, "bup_w": 0}),
    ("prepare_operating_mode_transition", 0x1110, "0x1110", 1,
     {"energy_storage_mode": 3}, {"energy_storage_mode": 0}),
]


def _iso(value):
    return value.astimezone(timezone.utc).isoformat()


def _seed_observed_operating_states(production, device_id, at):
    """Insert two stored operating-state samples 2 -> 3 (independent evidence)."""
    with sqlite3.connect(production) as db:
        db.execute("DROP TABLE IF EXISTS temp._unused")
        for index, (value, when) in enumerate(((2.0, at - timedelta(seconds=10)),
                                               (3.0, at))):
            cycle_id = f"observed-cycle-{device_id}-{index}"
            db.execute(
                """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
                   catalogue_id,catalogue_version,decoder_version,communication_outcome)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (cycle_id, device_id, _iso(when), _iso(when),
                 "test-catalogue", "1", "test-decoder", "success"))
            cursor = db.execute(
                """INSERT INTO blocks(cycle_id,device_id,name,start_address,
                   register_count,request_started_at,response_received_at,outcome,
                   raw_words_json,decode_outcome,storage_outcome)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (cycle_id, device_id, "state", 0x0200, 1, _iso(when), _iso(when),
                 "success", json.dumps([int(value)]), "success", "success"))
            block_id = cursor.lastrowid
            db.execute(
                """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
                   raw_words_json,value,unit,decoder_version,semantic_status,
                   catalogue_version,block_id,catalogue_id,request_started_at,
                   response_received_at,sign_status,validation_status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cycle_id, device_id, "inverter_operating_state", 0x0200,
                 json.dumps([int(value)]), value, "code", "test-decoder",
                 "validated", "1", block_id, "test-catalogue", _iso(when),
                 _iso(when), "not_applicable", "validated"))
        db.commit()


def _command_payload(register, index, old_values, new_values, command_type):
    _, address, hex_value, width, _, _ = register
    command_id = f"command-{index}"
    return {
        "command_id": command_id,
        "command_type": command_type,
        "device_id": "inverter_home",
        "firmware": "V120005",
        "protocol_version": "01.36",
        "execution_classification": "physical_inverter_commissioning",
        "physical_transmission": True,
        "prepared_only": True,
        "executable": False,
        "register_address": address,
        "register_hex": hex_value,
        "register_width": width,
        "function_code": 16,
        "slave_id": 1,
        "gateway_channel": "inverter_1",
        "transport": "remote_rtu",
        "original_value": old_values,
        "proposed_value": new_values,
        "expected_readback": {"decoded": new_values,
                              "raw_words": [0] * width},
        "raw_encoded_words": [0] * width,
        "encoding": "synthetic test encoding",
        "restoration_action": {"action": "write_captured_original"},
        "required_authorization": {"explicit_owner_write_authorization_required": True},
        "timeout_policy": {"no_automatic_retry": True},
        "abort_conditions": ["synthetic abort condition"],
    }


def _record_command(store, session_id, *, action, index, register,
                    old_values, new_values, outcome="verified",
                    transmission=True):
    command_type = register[0]
    payload = _command_payload(register, index, old_values, new_values, command_type)
    request_id = f"request-{index}"
    readback = {}
    transmission_result = {}
    if outcome == "verified":
        readback = {
            "expected_value": new_values, "match": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "physical_transmission": True, "raw_words": [0] * register[3],
            "register_address": register[1], "source": "gateway_immediate_fc03_readback_after_fc16",
            "value": new_values,
        }
        transmission_result = {
            "request_id": request_id, "outcome": "write_acknowledged_readback_verified",
            "request_status": "success", "communication_outcome": "success",
            "write_acknowledged": True, "readback_match": True,
            "physical_transmission": True, "function_code": 16,
            "register_address": register[1], "raw_request_hex": "01 10 11 10 00 01 02 00 03 E5 C0",
            "raw_response_hex": "01 10 11 10 00 01 05 30",
            "readback_raw_words": [0] * register[3],
            "no_automatic_retry": True,
            "timing": {"write_s": 0.1, "readback_verification_s": 0.01},
        }
    elif outcome == "failed":
        payload["physical_transmission"] = transmission
        transmission_result = {
            "request_id": request_id, "outcome": "modbus_exception",
            "request_status": "failure", "communication_outcome": "exception",
            "write_acknowledged": False, "physical_transmission": True,
            "error_category": "modbus_exception", "modbus_exception_code": 4,
            "error_message": "Modbus exception 0x04 (server device failure)",
            "raw_request_hex": "01 10 10 38 00 01 02 00 00",
            "raw_response_hex": "01 90 04", "outcome_unknown": False,
            "no_automatic_retry": True,
        }
    elif outcome == "unverified":
        payload["physical_transmission"] = transmission
        transmission_result = {
            "request_id": request_id, "outcome": "write_outcome_unknown",
            "request_status": "failure", "communication_outcome": "timeout",
            "write_acknowledged": False, "physical_transmission": True,
            "outcome_unknown": True, "error_category": "timeout",
            "error_message": "response timeout", "no_automatic_retry": True,
        }
    validation = {"preflight": {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND",
        "warnings": [{"code": "synthetic_warning",
                      "message": "Synthetic preflight warning preserved"}],
        "blocker_codes": [],
    }}
    prepared_request = {
        "action": action, "request_id": request_id,
        "command": payload,
        "pre_write_readback": {"value": old_values,
                               "raw_words": [0] * register[3]},
        "preflight": validation["preflight"],
        "summary": f"Physical {action} prepared for {register[2]}",
        "display_label": "Physical write prepared",
        "physical_transmission": False,
    }
    store.record_physical_event(
        session_id, "physical_command_attempt_prepared", prepared_request)
    store.record_physical_command(
        session_id, command=payload, validation_result=validation,
        transmission_result=transmission_result, readback=readback,
        electrical_before={"metrics": {"synthetic": True}},
        electrical_after={"metrics": {"synthetic": True}},
        physical_transmission=transmission,
        execution_classification="physical_inverter_commissioning")
    completed_payload = {
        "action": action, "request_id": request_id,
        "display_label": "Physical apply verified" if outcome == "verified"
            else ("Physical write failed" if outcome == "failed"
                  else "Physical write outcome unknown"),
        "summary": (f"Physical apply {register[2]} acknowledged and verified"
                    if outcome == "verified" else
                    f"Physical apply {register[2]} {outcome}; no retry"),
        "physical_transmission": transmission,
        "status": ("PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED"
                   if outcome == "verified" else
                   "PHYSICAL_WRITE_FAILED" if outcome == "failed" else
                   "PHYSICAL_WRITE_OUTCOME_UNKNOWN"),
        "write_acknowledged": outcome == "verified",
        "readback": readback,
        "electrical_after": {"metrics": {"synthetic": True}},
    }
    completed = store.record_physical_event(
        session_id, "physical_command_completed", completed_payload)
    if outcome in ("verified", "unverified"):
        store.record_physical_event(
            session_id, "physical_command_verification_recorded", {
                "action": action,
                "status": completed_payload["status"],
                "result_classification": ("verified_readback"
                                          if outcome == "verified"
                                          else "outcome_unknown"),
                "verification_record": {
                    "contract": "physical_command_verification_v1",
                    "readback_match": outcome == "verified",
                    "encoded_words": [0] * register[3],
                    "modbus_acknowledgment": {"write_acknowledged":
                                              outcome == "verified"},
                    "modbus_exception": None,
                },
                "display_label": "Command verification recorded",
                "summary": f"Physical apply {outcome}: {completed_payload['status']}",
                "physical_transmission": bool(transmission),
            })
    return completed


def _create_audit(audit_path):
    store = ControlAuditStore(audit_path)
    try:
        now = datetime.now(timezone.utc)
        latest = store.begin_session(
            device_id="inverter_home", firmware="V120005",
            operator="owner-on-site",
            authorization={"experiment_id": "synthetic-characterization",
                           "experimental_policy": "inverter_characterization"},
            started_at=_iso(now - timedelta(hours=1)),
            execution_classification="physical_inverter_commissioning")
        # Override the random generated UUID with a stable test identity.
        with store.db:
            store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                             (LATEST_SESSION, latest))
            store.db.execute("UPDATE control_audit_events SET session_id=? WHERE session_id=?",
                             (LATEST_SESSION, latest))
            store.db.execute("UPDATE physical_audit_events SET session_id=? WHERE session_id=?",
                             (LATEST_SESSION, latest))
            store.db.execute("UPDATE physical_commands SET session_id=? WHERE session_id=?",
                             (LATEST_SESSION, latest))
        store.record_event(LATEST_SESSION, "interactive_control_session_requested", {
            "display_label": "Session requested",
            "summary": "Control session requested for synthetic experiment",
            "status": "requested",
            "experiment_id": "synthetic-characterization",
        })
        store.record_event(LATEST_SESSION, "interactive_control_command_reviewed", {
            "display_label": "Command reviewed",
            "summary": "Reviewed operating mode transition",
            "changes": {"energy_storage_mode": {
                "captured_original": 0, "original": 0, "proposed": 3}},
            "commands": [{"command_type": "prepare_operating_mode_transition",
                          "register_address": 0x1110, "register_width": 1,
                          "raw_encoded_words": [3]}],
        })
        store.record_physical_event(
            LATEST_SESSION, "physical_session_original_snapshot_preserved", {
                "original_values": {"energy_storage_mode": 0, "gdes_w": 0,
                                    "blo_w": 0, "bup_w": 0},
                "original_raw_words": [0, 0, 0, 0, 0, 0],
                "snapshot_sha256": "synthetic-snapshot-hash",
                "capture_sha256": "synthetic-capture-hash",
                "physical_transmission": False,
            })
        for index, register in enumerate(REGISTERS):
            old = register[4]
            new = register[5]
            _record_command(store, LATEST_SESSION, action="apply", index=index,
                            register=register, old_values=old, new_values=new)
            if index == 0:
                store.record_event(LATEST_SESSION, "interactive_control_apply_requested", {
                    "display_label": "Physical apply verified",
                    "summary": "Physical apply PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED",
                    "status": "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED",
                    "result_classification": "verified_readback",
                    "changes": {"energy_storage_mode": {
                        "captured_original": 0, "original": 0, "proposed": 3}},
                    "commands": [{"command_type": register[0],
                                  "register_address": register[1],
                                  "register_width": register[3],
                                  "raw_encoded_words": [3]}],
                    "executed": True,
                    "physical_transmission": False,
                })
        store.record_physical_event(
            LATEST_SESSION, "physical_restoration_sequence_completed", {
                "display_label": "Physical restoration verified",
                "summary": "Exact captured original configuration restored and verified",
                "status": "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED",
                "restoration_verified": True,
                "original_values": {"energy_storage_mode": 0, "gdes_w": 0,
                                    "blo_w": 0, "bup_w": 0},
                "restored_original_values": {"energy_storage_mode": 0, "gdes_w": 0,
                                             "blo_w": 0, "bup_w": 0},
                "current_verified_values": {"energy_storage_mode": 0, "gdes_w": 0,
                                            "blo_w": 0, "bup_w": 0},
                "completed_steps": 2,
                "restoration_steps": [{"register_hex": "0x1187"},
                                      {"register_hex": "0x1110"}],
                "physical_transmission": True,
                "result_classification": "verified_readback",
            })
        store.record_event(LATEST_SESSION, "interactive_control_continuous_acquisition_stopped", {
            "display_label": "Continuous acquisition stopped",
            "summary": "Continuous research acquisition hold stopped at session end",
            "status": "stopped",
        })
        store.record_event(LATEST_SESSION, "interactive_control_session_ended", {
            "display_label": "Session ended",
            "summary": "Interactive control session ended",
            "status": "ended",
        })
        store.finish_session(LATEST_SESSION, status="ended_after_physical_restoration")

        # Older session with failed, unverified and refused results.
        failed_session = store.begin_session(
            device_id="inverter_home", firmware="V120005", operator="owner-on-site",
            authorization={"experiment_id": "synthetic-failures"},
            started_at=_iso(now - timedelta(days=2)),
            execution_classification="physical_inverter_commissioning")
        with store.db:
            store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                             (FAILED_SESSION, failed_session))
            store.db.execute("UPDATE control_audit_events SET session_id=? WHERE session_id=?",
                             (FAILED_SESSION, failed_session))
            store.db.execute("UPDATE physical_audit_events SET session_id=? WHERE session_id=?",
                             (FAILED_SESSION, failed_session))
            store.db.execute("UPDATE physical_commands SET session_id=? WHERE session_id=?",
                             (FAILED_SESSION, failed_session))
        _record_command(store, FAILED_SESSION, action="apply", index=100,
                        register=("prepare_unbalanced_support_mode", 0x1038,
                                  "0x1038", 1, {"unbalanced_support": 1},
                                  {"unbalanced_support": 0}),
                        old_values={"unbalanced_support": 1},
                        new_values={"unbalanced_support": 0}, outcome="failed")
        _record_command(store, FAILED_SESSION, action="apply", index=101,
                        register=("prepare_combined_passive_target", 0x1187,
                                  "0x1187", 6, {"gdes_w": 0, "blo_w": 0, "bup_w": 0},
                                  {"gdes_w": 0, "blo_w": 50, "bup_w": 400}),
                        old_values={"gdes_w": 0, "blo_w": 0, "bup_w": 0},
                        new_values={"gdes_w": 0, "blo_w": 50, "bup_w": 400},
                        outcome="unverified")
        store.record_physical_event(FAILED_SESSION, "physical_command_refused", {
            "action": "restore", "display_label": "Physical command refused",
            "summary": "Physical restore refused (REFUSED_PRECONDITIONS_NOT_SATISFIED); no write transmitted",
            "status": "REFUSED_PRECONDITIONS_NOT_SATISFIED",
            "error_category": "physical_execution_restricted",
            "physical_transmission": False,
        })
        store.record_event(FAILED_SESSION, "interactive_control_apply_requested", {
            "display_label": "Apply refused",
            "summary": "Physical apply REFUSED_PRECONDITIONS_NOT_SATISFIED",
            "status": "REFUSED_PRECONDITIONS_NOT_SATISFIED",
            "error_category": "physical_execution_restricted",
            "physical_transmission": False,
        })
        store.record_event(FAILED_SESSION, "interactive_control_session_ended", {
            "display_label": "Session ended",
            "summary": "Interactive control session ended",
            "status": "ended",
        })
        store.finish_session(FAILED_SESSION, status="ended_after_physical_restoration")

        # Labor preparation fixture contains software audit events only; no physical commands exist.
        lab_session = store.begin_session(
            device_id="inverter_lab", firmware="V112351", operator="owner-on-site",
            authorization={"experiment_id": "labor-preparation"},
            started_at=_iso(now - timedelta(hours=2)),
            execution_classification="physical_inverter_preparation")
        with store.db:
            store.db.execute("UPDATE control_sessions SET session_id=? WHERE session_id=?",
                             (LAB_SESSION, lab_session))
            store.db.execute("UPDATE control_audit_events SET session_id=? WHERE session_id=?",
                             (LAB_SESSION, lab_session))
            store.db.execute("UPDATE physical_audit_events SET session_id=? WHERE session_id=?",
                             (LAB_SESSION, lab_session))
            store.db.execute("UPDATE physical_commands SET session_id=? WHERE session_id=?",
                             (LAB_SESSION, lab_session))
        store.record_event(LAB_SESSION, "interactive_control_session_requested", {
            "display_label": "Session requested",
            "summary": "Labor preparation session requested",
            "status": "requested",
        })
        for index in range(6):
            store.record_event(LAB_SESSION, "interactive_control_proposal_updated", {
                "display_label": "Proposal updated",
                "summary": f"Labor preparation proposal update {index + 1}",
                "proposed_values": {"gdes_w": 0},
                "changed_values": {},
            })
        store.record_event(LAB_SESSION, "interactive_control_session_ended", {
            "display_label": "Session ended",
            "summary": "Labor preparation session ended without physical transmission",
            "status": "ended",
        })
        store.finish_session(LAB_SESSION, status="ended_preparation_only")
        return {"latest": LATEST_SESSION, "failed": FAILED_SESSION,
                "labor": LAB_SESSION,
                "audit_chains": {LATEST_SESSION: True, FAILED_SESSION: True,
                                 LAB_SESSION: True}}
    finally:
        store.close()


async def _get_json(client, path, params=None):
    response = await client.get(path, params=params or {})
    assert response.status == 200, (response.status, await response.text())
    return await response.json()


def test_activity_log_canonical_events_filters_pagination_and_read_only(tmp_path):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    now = datetime.now(timezone.utc)
    _seed_observed_operating_states(production, home.id, now)
    store = Store(production)
    try:
        _add_aux(store, home.id, now, "diagnostics_fault_status", [
            ("fault_words_1_18_0405", 0x0405, 12, (1,) + (0,) * 11, {
                "faults": {
                    "map_version": "synthetic-fault-map/1",
                    "active": [{"word": 0, "bit": 0, "name": "Synthetic fault"}],
                    "unknown_active": [],
                    "fault_map_source": "synthetic fixture",
                },
                "firmware_applicability": "unverified synthetic",
            }, "success")])
    finally:
        store.close()
    _create_audit(audit_path)
    audit_before = audit_path.read_bytes()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # Existing history marker endpoint stays backward-compatible.
            legacy = await _get_json(client, f"/api/v1/devices/{home.id}/control-events")
            assert legacy["contract"] == "interactive_control_events_v1"
            assert all("event_id" in item and "event_type" in item for item in legacy["events"])

            # Activity view on the existing control-events route.
            via_control = await _get_json(
                client, f"/api/v1/devices/{home.id}/control-events",
                {"view": "activity", "session_id": LATEST_SESSION, "page_size": 200})
            assert via_control["contract"] == "interactive_activity_log_v1"
            assert via_control["read_only"] is True
            assert via_control["device_id"] == home.id

            # Device Activity Log: newest first, complete session visible.
            latest = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"session_id": LATEST_SESSION, "page_size": 200})
            assert latest["pagination"]["total"] == latest["total"]
            events = latest["events"]
            assert events
            timestamps = [item["created_at"] for item in events]
            assert timestamps == sorted(timestamps, reverse=True)
            session_facet = next(item for item in latest["facets"]["sessions"]
                                 if item["session_id"] == LATEST_SESSION)
            assert session_facet["status"] == "ended_after_physical_restoration"
            assert session_facet["physical_command_count"] == 8
            assert session_facet["verified_physical_command_count"] == 8
            assert session_facet["finished_at"]

            commands = [item for item in events
                        if item["event_class"] == "physical_command"]
            assert len(commands) == 8
            assert all(item["result"] == "verified" for item in commands)
            assert all(item["physical_transmission"] is True for item in commands)
            assert all(item["readback_match"] is True for item in commands)
            assert all(item["modbus_acknowledged"] is True for item in commands)
            assert all(item["details"]["related_audit_events"] for item in commands)
            assert {item["register_hex"] for item in commands} == {"0x1110", "0x1187"}
            # Folded physical bookkeeping events must not appear as duplicates.
            top_level_types = {item["event_type"] for item in events}
            assert not (top_level_types & {
                "physical_command_attempt_prepared",
                "physical_command_completed",
                "physical_command_verification_recorded",
            })
            # Final mode restoration command identifies Mode 3 -> 0 with readback.
            final_mode = next(item for item in commands
                              if item["register_hex"] == "0x1110"
                              and item["new_values"] == {"energy_storage_mode": 0})
            assert final_mode["old_values"] == {"energy_storage_mode": 3}
            assert final_mode["label"] == "Mode 3 → 0"
            assert final_mode["details"]["readback"]["raw_words"] == [0]
            assert "gateway_immediate_fc03_readback_after_fc16" in \
                final_mode["details"]["readback"]["source"]
            assert final_mode["details"]["transmission"]["raw_request_hex"]
            assert final_mode["details"]["transmission"]["raw_response_hex"]
            assert "Synthetic preflight warning preserved" in \
                final_mode["warnings"]
            # Folded event hashes preserve original physical audit chain.
            for command in commands:
                assert command["details"]["related_audit_events"]
                for related in command["details"]["related_audit_events"]:
                    assert related["entry_hash"] and related["previous_hash"]
                    assert related["event_id"] and related["sequence"]
            # Standalone software events preserve control chain identities/hashes.
            software = [item for item in events if item["event_class"] == "software_event"]
            assert software
            assert all(item["entry_hash"] and item["previous_hash"] for item in software)
            assert any(item["event_type"] == "interactive_control_session_ended"
                       for item in software)
            assert any(item["label"] == "Physical apply verified" and
                       item["result"] == "verified" for item in software)

            # Final restoration sequence event and original snapshot preserved.
            restoration = [item for item in events
                           if item["category"] == "restoration"]
            assert len(restoration) == 1
            assert restoration[0]["result"] == "verified"
            assert restoration[0]["details"]["restoration_verified"] is True
            assert restoration[0]["details"]["restoration_steps"]
            assert any(item["event_type"] ==
                       "physical_session_original_snapshot_preserved"
                       for item in events)
            # Physical layer counts: 8 commands + snapshot + restoration (no folds).
            physical_layer = [item for item in events if item["layer"] == "physical"]
            assert len(physical_layer) == 10

            # Observed independent inverter state transition and fault/warning.
            observed = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"device": home.id, "category": "observed_state", "page_size": 50})
            transitions = [item for item in observed["events"]
                           if item["event_type"] == "observed_operating_state_transition"]
            assert len(transitions) == 1
            assert transitions[0]["event_class"] == "observed_state"
            assert transitions[0]["layer"] == "observed"
            assert transitions[0]["physical_transmission"] is False
            assert transitions[0]["measurement_history"]["available"] is True
            assert transitions[0]["measurement_history"]["exact_stored_measurement"] is True
            assert transitions[0]["details"]["physical_transition_time"] is None
            faults = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"device": home.id, "category": "fault", "page_size": 20})
            assert faults["events"] and faults["events"][0]["event_class"] == "observed_state"
            assert faults["events"][0]["physical_transmission"] is False
            assert faults["events"][0]["result"] == "warning"

            # Result differentiation: verified vs failed/rejected/unverified.
            all_ari = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"page_size": 200})
            by_result = {}
            for event in all_ari["events"]:
                by_result.setdefault(event["result"], []).append(event)
            failed = [item for item in by_result.get("failed", [])
                      if item["event_class"] == "physical_command"]
            assert failed and failed[0]["modbus_exception_code"] == 4
            assert failed[0]["physical_transmission"] is True
            assert failed[0]["readback_match"] is None
            unverified = [item for item in by_result.get("unverified", [])
                          if item["event_class"] == "physical_command"]
            assert unverified and unverified[0]["physical_transmission"] is True
            rejected = [item for item in by_result.get("rejected", [])]
            assert any(item["event_type"] == "physical_command_refused"
                       for item in rejected)
            assert any(item["event_type"] == "interactive_control_apply_requested"
                       and item["category"] == "apply" for item in rejected)
            assert all(item["physical_transmission"] is False for item in rejected)

            # Category/result/session/date filters and pagination.
            verified_cmds = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"session_id": LATEST_SESSION, "category": "physical_command",
                 "result": "verified", "page_size": 100})
            assert verified_cmds["pagination"]["total"] == 8
            assert verified_cmds["events"]
            page_one = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"page": 1, "page_size": 5})
            page_two = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"page": 2, "page_size": 5})
            assert page_one["pagination"]["total"] == page_two["pagination"]["total"]
            assert page_one["has_more"] is True and page_two["has_previous"] is True
            ids_one = {item["activity_id"] for item in page_one["events"]}
            ids_two = {item["activity_id"] for item in page_two["events"]}
            assert len(ids_one) == 5 and len(ids_two) == 5 and not (ids_one & ids_two)
            ascending = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"device": home.id, "order": "asc", "page_size": 200})
            asc_times = [item["created_at"] for item in ascending["events"]]
            assert asc_times == sorted(asc_times)
            end = datetime.now(timezone.utc) + timedelta(seconds=2)
            start = end - timedelta(minutes=5)
            ranged = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"start": start.isoformat(), "end": end.isoformat(), "page_size": 200})
            assert all(start <= datetime.fromisoformat(item["created_at"]) <= end
                       for item in ranged["events"])
            # Session filter preserves session metadata.
            failed_only = await _get_json(
                client, f"/api/v1/devices/{home.id}/activity",
                {"session_id": FAILED_SESSION, "page_size": 200})
            assert all(item["session_id"] == FAILED_SESSION
                       for item in failed_only["events"])
            assert any(item["event_type"] == "physical_command_refused"
                       for item in failed_only["events"])

            # Combined ARI + Labor view includes completed Labor session and no writes.
            combined = await _get_json(
                client, "/api/v1/activity",
                {"session_id": LAB_SESSION, "page_size": 200})
            assert combined["device_id"] == "all"
            assert combined["events"]
            assert all(item["device_id"] == lab.id for item in combined["events"])
            assert all(item["event_class"] == "software_event"
                       for item in combined["events"])
            assert not any(item["physical_transmission"] for item in combined["events"])
            combined_all = await _get_json(
                client, "/api/v1/activity", {"page_size": 200})
            assert {item["id"] for item in combined_all["devices"]} == {home.id, lab.id}
            assert any(item["device_id"] == home.id for item in combined_all["events"])
            assert any(item["device_id"] == lab.id for item in combined_all["events"])

            # Measurement-history link metadata: available near stored measurements,
            # exact for observed measurements.
            assert any((item.get("measurement_history") or {}).get("available")
                       for item in events)
            assert any((item.get("measurement_history") or {}).get("exact_stored_measurement")
                       for item in transitions)

            # Opening/filtering/exporting and POST attempts cannot write physical data.
            for path in ("/api/v1/activity",
                         f"/api/v1/devices/{home.id}/activity"):
                post = await client.post(path, json={})
                assert post.status == 405
            export = await client.get("/api/v1/activity", params={
                "session_id": LATEST_SESSION, "format": "csv"})
            assert export.status == 200
            assert export.headers["Content-Disposition"].startswith("attachment;")
            jsonl = await client.get(f"/api/v1/devices/{home.id}/activity", params={
                "session_id": LATEST_SESSION, "format": "jsonl"})
            assert jsonl.status == 200
            assert jsonl.headers["Content-Type"].startswith("application/x-ndjson")
            assert len([line for line in (await jsonl.text()).splitlines() if line]) > 0

            # Original audit chains remain cryptographically valid and unmodified.
            audit = ControlAuditStore(audit_path, read_only=True)
            try:
                for session_id in (LATEST_SESSION, FAILED_SESSION, LAB_SESSION):
                    assert audit.verify_chain(session_id) is True
                    assert audit.verify_physical_chain(session_id) is True
            finally:
                audit.close()
        finally:
            await client.close()
    asyncio.run(run())
    assert audit_path.read_bytes() == audit_before


def test_activity_log_csv_jsonl_export_contract(tmp_path):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    _create_audit(audit_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            filtered = await _get_json(
                client, "/api/v1/activity",
                {"session_id": LATEST_SESSION, "category": "physical_command",
                 "page_size": 100})
            filtered_ids = [item["activity_id"] for item in filtered["events"]]
            csv_response = await client.get("/api/v1/activity", params={
                "session_id": LATEST_SESSION, "category": "physical_command",
                "format": "csv"})
            assert csv_response.status == 200
            assert csv_response.headers["Content-Type"].startswith("text/csv")
            text = await csv_response.text()
            rows = list(csv.DictReader(io.StringIO(text)))
            assert len(rows) == len(filtered_ids) == 8
            assert rows[0]["created_at_utc"]
            assert rows[0]["event_class"] == "physical_command"
            assert rows[0]["result"] == "verified"
            assert rows[0]["physical_transmission"] == "true"
            assert json.loads(rows[0]["details_json"])["readback"]
            assert "0x1110" in {row["register_hex"] for row in rows}
            assert any(row["event_type"] == "prepare_combined_passive_target"
                       for row in rows)

            jsonl_response = await client.get(
                f"/api/v1/devices/{home.id}/activity", params={
                    "session_id": LATEST_SESSION, "category": "physical_command",
                    "result": "verified", "format": "jsonl"})
            assert jsonl_response.status == 200
            records = [json.loads(line) for line in (await jsonl_response.text()).splitlines()
                       if line]
            assert len(records) == 8
            assert all(record["event_class"] == "physical_command" and
                       record["result"] == "verified" for record in records)
            assert all(record["details"]["related_audit_events"] for record in records)
            final = next(record for record in records
                         if record["register_hex"] == "0x1110" and
                         record["new_values"] == {"energy_storage_mode": 0})
            assert final["old_values"] == {"energy_storage_mode": 3}
            assert final["measurement_history"]["available"] in (True, False)
        finally:
            await client.close()
    asyncio.run(run())


def test_operating_state_transition_cache_invalidates_on_new_measurement(tmp_path):
    from ari_sofar.control.activity import operating_state_transitions
    app, home, lab, production = _service(tmp_path)
    base = datetime.now(timezone.utc) - timedelta(seconds=30)
    _seed_observed_operating_states(production, home.id, base)
    first, truncated = operating_state_transitions(
        production, home.id, limit=100)
    assert truncated is False and len(first) == 1
    assert first[0]["previous_value"] == 2.0 and first[0]["value"] == 3.0
    store = Store(production)
    try:
        at = base + timedelta(seconds=5)
        cycle_id = "cache-invalidated-cycle"
        store.db.execute(
            """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
               catalogue_id,catalogue_version,decoder_version,communication_outcome)
               VALUES(?,?,?,?,?,?,?,?)""",
            (cycle_id, home.id, at.isoformat(), at.isoformat(),
             "test", "1", "test", "success"))
        store.db.execute(
            """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
               raw_words_json,value,unit,decoder_version,semantic_status,
               catalogue_version,catalogue_id,request_started_at,
               response_received_at,sign_status,validation_status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cycle_id, home.id, "inverter_operating_state", 0x0200,
             json.dumps([2]), 2.0, "code", "test", "validated", "1", "test",
             at.isoformat(), at.isoformat(), "not_applicable", "validated"))
        store.db.commit()
    finally:
        store.close()
    second, truncated = operating_state_transitions(
        production, home.id, limit=100)
    assert truncated is False and len(second) == 2
    assert [item["value"] for item in second] == [3.0, 2.0]


def test_operating_state_transition_cache_invalidates_after_retention(tmp_path):
    from ari_sofar.control.activity import operating_state_transitions
    path = tmp_path / "retention-cache.sqlite"
    store = Store(path)
    try:
        def insert_state(cycle_id, at, value):
            store.db.execute(
                """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
                   catalogue_id,catalogue_version,decoder_version,communication_outcome)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (cycle_id, "inverter_home", at, at, "cat", "1", "dec", "success"))
            block_id = store.db.execute(
                """INSERT INTO blocks(cycle_id,device_id,name,start_address,
                   register_count,request_started_at,response_received_at,
                   latency_ms,outcome,raw_words_json,decode_outcome,storage_outcome,
                   catalogue_id,catalogue_version,decoder_version)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cycle_id, "inverter_home", "state", 0x0200, 1, at, at, 1.0,
                 "success", json.dumps([int(value)]), "success", "success",
                 "cat", "1", "dec")).lastrowid
            store.db.execute(
                """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
                   raw_words_json,value,unit,decoder_version,semantic_status,
                   catalogue_version,block_id,catalogue_id,request_started_at,
                   response_received_at,sign_status,validation_status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cycle_id, "inverter_home", "inverter_operating_state", 0x0200,
                 json.dumps([int(value)]), value, "code", "dec", "validated",
                 "1", block_id, "cat", at, at, "not_applicable", "validated"))
        insert_state("old-state", "2020-01-01T00:00:00+00:00", 2.0)
        insert_state("recent-state", "2026-12-24T00:00:00+00:00", 3.0)
        store.db.commit()
        first, truncated = operating_state_transitions(
            path, "inverter_home", limit=100)
        assert truncated is False and len(first) == 1
        store.cleanup_expired("2026-12-23T00:00:00+00:00",
                              batch_cycles=10, max_batches=10,
                              yield_seconds=0)
    finally:
        store.close()
    second, truncated = operating_state_transitions(
        path, "inverter_home", limit=100)
    assert truncated is False
    assert second == []


def test_activity_snapshot_session_scope_filters_all_evidence(tmp_path):
    path = tmp_path / "scoped-audit.sqlite"
    _create_audit(path)
    store = ControlAuditStore(path, read_only=True)
    try:
        sessions = store.activity_sessions(["inverter_home"])
        assert len(sessions) >= 2
        selected = sessions[0]["session_id"]
        snapshot = store.activity_snapshot(
            ["inverter_home"], session_ids=[selected])
        assert [item["session_id"] for item in snapshot["sessions"]] == [selected]
        assert all(item["session_id"] == selected
                   for item in snapshot["control_events"])
        assert all(item["session_id"] == selected
                   for item in snapshot["physical_events"])
        assert all(item["session_id"] == selected
                   for item in snapshot["physical_commands"])
        assert store.activity_snapshot(
            ["inverter_home"], session_ids=[])["sessions"] == []
    finally:
        store.close()


def test_audit_hash_chain_concurrent_writers_and_readers(tmp_path):
    import threading
    from ari_sofar.control import activity as activity_module
    path = tmp_path / "contention-audit.sqlite"
    store = ControlAuditStore(path)
    try:
        session_id = store.begin_session(
            device_id="inverter_home", firmware="V120005",
            operator="synthetic", authorization={"experiment_id": "contention"})
    finally:
        store.close()
    errors = []
    stop_reading = threading.Event()

    def writer(worker):
        writer_store = ControlAuditStore(path)
        try:
            for index in range(20):
                writer_store.record_event(session_id, "synthetic_contention", {
                    "display_label": "Contention event",
                    "summary": f"worker {worker} event {index}",
                    "worker": worker, "index": index,
                })
                writer_store.record_physical_event(
                    session_id, "synthetic_physical_contention", {
                        "display_label": "Contention physical event",
                        "summary": f"worker {worker} physical {index}",
                        "physical_transmission": False,
                        "execution_classification":
                            "physical_inverter_commissioning",
                        "worker": worker, "index": index,
                    })
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            writer_store.close()

    def reader():
        try:
            while not stop_reading.is_set():
                read_store = ControlAuditStore(path, read_only=True)
                try:
                    snapshot = read_store.activity_snapshot(["inverter_home"])
                    activity_module.build_audit_events(snapshot, {
                        "inverter_home": {"id": "inverter_home", "name": "ARI"}})
                    assert read_store.verify_chain(session_id) is True
                    assert read_store.verify_physical_chain(session_id) is True
                finally:
                    read_store.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    writer_threads = [threading.Thread(target=writer, args=(worker,))
                      for worker in range(6)]
    reader_threads = [threading.Thread(target=reader, daemon=True)
                      for _ in range(2)]
    for thread in reader_threads:
        thread.start()
    for thread in writer_threads:
        thread.start()
    for thread in writer_threads:
        thread.join(60)
    stop_reading.set()
    for thread in reader_threads:
        thread.join(10)
    assert not errors, errors
    audit = ControlAuditStore(path, read_only=True)
    try:
        events = audit.events(session_id)
        assert len(events) == 120
        assert [event["sequence"] for event in events] == list(range(1, 121))
        assert audit.verify_chain(session_id) is True
        physical = audit.physical_events(session_id)
        assert len(physical) == 120
        assert [event["sequence"] for event in physical] == list(range(1, 121))
        assert audit.verify_physical_chain(session_id) is True
    finally:
        audit.close()


def test_audit_hash_chain_serializes_concurrent_writers(tmp_path):
    import threading
    path = tmp_path / "concurrent-audit.sqlite"
    store = ControlAuditStore(path)
    try:
        session_id = store.begin_session(
            device_id="inverter_home", firmware="V120005",
            operator="synthetic", authorization={"experiment_id": "concurrent"})
    finally:
        store.close()
    errors = []

    def writer(worker):
        writer_store = ControlAuditStore(path)
        try:
            for index in range(15):
                writer_store.record_event(session_id, "synthetic_concurrent", {
                    "display_label": "Concurrent event",
                    "summary": f"worker {worker} event {index}",
                    "worker": worker, "index": index,
                })
                writer_store.record_physical_event(
                    session_id, "synthetic_physical_concurrent", {
                        "display_label": "Concurrent physical event",
                        "summary": f"worker {worker} physical {index}",
                        "physical_transmission": False,
                        "execution_classification":
                            "physical_inverter_commissioning",
                        "worker": worker, "index": index,
                    })
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            writer_store.close()

    threads = [threading.Thread(target=writer, args=(worker,))
               for worker in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors, errors
    audit = ControlAuditStore(path, read_only=True)
    try:
        events = audit.events(session_id)
        assert len(events) == 60
        assert [event["sequence"] for event in events] == list(range(1, 61))
        assert audit.verify_chain(session_id) is True
        physical = audit.physical_events(session_id)
        assert len(physical) == 60
        assert [event["sequence"] for event in physical] == list(range(1, 61))
        assert audit.verify_physical_chain(session_id) is True
    finally:
        audit.close()


def test_activity_log_export_refuses_result_beyond_bounded_limit(tmp_path, monkeypatch):
    from ari_sofar.control import activity as activity_module
    app, home, lab, production = _service(tmp_path)
    _create_audit(tmp_path / "ari-sofar-control-audit.sqlite")
    monkeypatch.setattr(activity_module, "MAX_ACTIVITY_EXPORT_EVENTS", 1)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get("/api/v1/activity", params={
                "session_id": LATEST_SESSION, "format": "jsonl"})
            assert response.status == 400
            assert "bounded limit" in await response.text()
        finally:
            await client.close()

    asyncio.run(run())


def test_activity_payload_exposes_explicit_truncation_flag():
    from ari_sofar.control.activity import activity_payload
    payload = activity_payload(
        [], [], [{"id": "inverter_home", "name": "ARI"}],
        selected_device="inverter_home", history_truncated=True)
    assert payload["history_truncated"] is True
    assert payload["events"] == []


def test_activity_log_normalizes_legacy_session_end_wording():
    from ari_sofar.control.activity import _control_event
    event = _control_event({
        "event_id": 1,
        "created_at": "2026-12-21T20:45:00+00:00",
        "event_type": "interactive_control_session_ended",
        "payload": {
            "display_label": "Session ended",
            "summary": ("Interactive control session ended; "
                        "no physical command transmitted"),
            "status": "ended",
        },
    }, {"session_id": "session-1", "device_id": "inverter_home"}, "ARI")
    assert event["summary"] == (
        "Interactive control session ended; this event transmitted no command")
    assert event["details"]["payload"]["summary"].endswith(
        "no physical command transmitted")


def test_activity_log_observed_state_bound_keeps_newest_and_reports_truncation(tmp_path):
    from ari_sofar.control.activity import build_observed_events_with_status
    app, home, lab, production = _service(tmp_path)
    store = Store(production)
    base = datetime.now(timezone.utc) - timedelta(seconds=70)
    try:
        for index, value in enumerate((2.0, 3.0, 2.0, 3.0, 2.0, 3.0, 2.0)):
            at = base + timedelta(seconds=index)
            cycle_id = f"bounded-state-{index}"
            store.db.execute(
                """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
                   catalogue_id,catalogue_version,decoder_version,communication_outcome)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (cycle_id, home.id, at.isoformat(), at.isoformat(),
                 "test", "1", "test", "success"))
            store.db.execute(
                """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
                   raw_words_json,value,unit,decoder_version,semantic_status,
                   catalogue_version,catalogue_id,request_started_at,
                   response_received_at,sign_status,validation_status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cycle_id, home.id, "inverter_operating_state", 0x0200,
                 json.dumps([int(value)]), value, "code", "test", "validated",
                 "1", "test", at.isoformat(), at.isoformat(),
                 "not_applicable", "validated"))
        store.db.commit()
    finally:
        store.close()
    events, truncated = build_observed_events_with_status(
        production, [{"id": home.id, "name": home.name}], None, None, limit=2)
    assert truncated is True
    assert len(events) == 2
    # Newest transitions survive; the oldest bounded transitions are omitted
    # and reported explicitly instead of silently misreporting a total.
    assert [event["details"]["observed_value"] for event in events] == [3.0, 2.0]
    assert all(event["details"]["previous_value"] is not None for event in events)
    in_window, truncated_window = build_observed_events_with_status(
        production, [{"id": home.id, "name": home.name}],
        (base + timedelta(seconds=2)).isoformat(),
        (base + timedelta(seconds=4)).isoformat(), limit=10)
    assert truncated_window is False
    assert [event["details"]["observed_value"] for event in in_window] == [2.0, 3.0, 2.0]
    assert all(event["details"]["previous_value"] is not None for event in in_window)


def test_activity_log_observed_states_without_audit_database(tmp_path):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    if audit_path.exists():
        audit_path.unlink()
    now = datetime.now(timezone.utc)
    _seed_observed_operating_states(production, home.id, now)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await _get_json(
                client, "/api/v1/activity", {"device": home.id, "page_size": 50})
            assert payload["contract"] == "interactive_activity_log_v1"
            events = [item for item in payload["events"]
                      if item["event_type"] == "observed_operating_state_transition"]
            assert len(events) == 1
            event = events[0]
            assert event["device_id"] == home.id
            assert event["event_class"] == "observed_state"
            assert event["layer"] == "observed"
            assert event["category"] == "observed_state"
            assert event["physical_transmission"] is False
            assert "2" in event["label"] and "3" in event["label"]
            assert event["details"]["physical_transition_time"] is None
            assert event["details"]["previous_raw_words"] == [2]
            assert event["details"]["raw_words"] == [3]
            assert event["measurement_history"]["available"] is True
            assert event["measurement_history"]["exact_stored_measurement"] is True
            assert not audit_path.exists()
        finally:
            await client.close()
    asyncio.run(run())
