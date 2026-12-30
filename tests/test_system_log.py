"""Synthetic backend contracts for the persistent real-time System Log."""
from __future__ import annotations

import asyncio
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control import system_log
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.system_log import (
    SystemLogRecorder, SystemLogStore, export_events, make_event,
    normalize_event, normalize_severity, _map_activity_event,
    classify_transport_failure,
)
from ari_sofar.devices import (load_settings, parse_system_log_max_size_mb)
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME
from test_interactive_control import _add_aux, _service
from test_activity_log import _create_audit, _seed_observed_operating_states


def _iso(value):
    return value.astimezone(timezone.utc).isoformat()


def _fault_payload(active, unknown=None):
    return {
        "faults": {
            "map_version": "synthetic-fault-map/1",
            "active": active,
            "unknown_active": unknown or [],
            "fault_map_source": "synthetic fixture",
        },
        "firmware_applicability": "unverified synthetic",
    }


def _seed_fault_events(production, device_id, at):
    store = Store(production)
    try:
        _add_aux(store, device_id, at - timedelta(seconds=30),
                 "diagnostics_fault_status", [
                     ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
                      _fault_payload([]), "success")])
        _add_aux(store, device_id, at - timedelta(seconds=20),
                 "diagnostics_fault_status", [
                     ("fault_words_1_18_0405", 0x0405, 12, (1,) + (0,) * 11,
                      _fault_payload([{
                          "fault_number": 1, "address": 0x0405, "bit": 0,
                          "name": "Synthetic Fault", "description": "Test fault",
                          "interpreted": True,
                      }], [{
                          "fault_number": 2, "address": 0x0405, "bit": 1,
                          "name": None, "description": None,
                          "interpreted": False,
                      }]), "success")])
        # Explicit failed observation must never produce a fabricated clearance.
        _add_aux(store, device_id, at - timedelta(seconds=10),
                 "diagnostics_fault_status", [
                     ("fault_words_1_18_0405", 0x0405, 12, None, None,
                      "communication_error")])
        _add_aux(store, device_id, at - timedelta(seconds=5),
                 "diagnostics_fault_status", [
                     ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
                      _fault_payload([]), "success")])
    finally:
        store.close()


def _seed_bms_events(production, device_id, at):
    store = Store(production)
    try:
        def bms(protection):
            return {"fields": {
                "bms_protection_0": {
                    "parameter_id": "bms_protection_0", "address": 0x9014,
                    "raw_words": [protection], "value": protection, "unit": "bitmask"},
                "bms_protection_1": {
                    "parameter_id": "bms_protection_1", "address": 0x9015,
                    "raw_words": [0], "value": 0, "unit": "bitmask"},
                "bms_soc": {
                    "parameter_id": "bms_soc", "address": 0x9012,
                    "raw_words": [50], "value": 50, "unit": "%"},
            }}
        _add_aux(store, device_id, at - timedelta(seconds=40), "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, (50, 530, 0, 20, 50, 100, 0, 0),
             bms(0), "success"),
            ("bms_alarms", 0x9016, 2, (0, 0), {
                "fields": {"bms_alarms": {
                    "parameter_id": "bms_alarms", "address": 0x9016,
                    "raw_words": [0, 0], "value": 0, "unit": "bitmask"}}},
             "success")])
        _add_aux(store, device_id, at - timedelta(seconds=30), "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, (50, 530, 0, 20, 50, 100, 1, 0),
             bms(1), "success"),
            ("bms_alarms", 0x9016, 2, (4, 0), {
                "fields": {"bms_alarms": {
                    "parameter_id": "bms_alarms", "address": 0x9016,
                    "raw_words": [4, 0], "value": 4, "unit": "bitmask"}}},
             "success")])
        _add_aux(store, device_id, at - timedelta(seconds=20), "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, None, None, "communication_error"),
            ("bms_alarms", 0x9016, 2, None, None, "communication_error")])
        _add_aux(store, device_id, at - timedelta(seconds=10), "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, (50, 530, 0, 20, 50, 100, 0, 0),
             bms(0), "success"),
            ("bms_alarms", 0x9016, 2, (0, 0), {
                "fields": {"bms_alarms": {
                    "parameter_id": "bms_alarms", "address": 0x9016,
                    "raw_words": [0, 0], "value": 0, "unit": "bitmask"}}},
             "success")])
        _add_aux(store, device_id, at, "diagnostics_battery_limits", [
            ("battery_current_limits", 0x0644, 2, (266, 1333), {
                "fields": {
                    "battery_charge_current_limit": {
                        "parameter_id": "battery_charge_current_limit",
                        "address": 0x0644, "raw_words": [266], "value": 2.66, "unit": "A"},
                    "battery_discharge_current_limit": {
                        "parameter_id": "battery_discharge_current_limit",
                        "address": 0x0645, "raw_words": [1333], "value": 13.33, "unit": "A"},
                }}, "success")])
        _add_aux(store, device_id, at + timedelta(seconds=1),
                 "diagnostics_battery_limits", [
                     ("battery_current_limits", 0x0644, 2, (300, 1333), {
                         "fields": {
                             "battery_charge_current_limit": {
                                 "parameter_id": "battery_charge_current_limit",
                                 "address": 0x0644, "raw_words": [300],
                                 "value": 3.0, "unit": "A"},
                             "battery_discharge_current_limit": {
                                 "parameter_id": "battery_discharge_current_limit",
                                 "address": 0x0645, "raw_words": [1333],
                                 "value": 13.33, "unit": "A"},
                         }}, "success")])
    finally:
        store.close()


def _seed_config_events(production, device_id, at):
    store = Store(production)
    try:
        def mode(value):
            return {"fields": {"energy_storage_mode": {
                "parameter_id": "energy_storage_mode", "address": 0x1110,
                "raw_words": [value], "value": value, "unit": "mode"}}}
        _add_aux(store, device_id, at - timedelta(seconds=20),
                 "diagnostics_energy_storage_mode", [
                     ("energy_storage_mode", 0x1110, 1, (0,), mode(0), "success")])
        _add_aux(store, device_id, at - timedelta(seconds=10),
                 "diagnostics_energy_storage_mode", [
                     ("energy_storage_mode", 0x1110, 1, (3,), mode(3), "success")])
        _add_aux(store, device_id, at - timedelta(seconds=5),
                 "diagnostics_pcc_source", [
                     ("pcc_measurement_source_mode", 0x1060, 1, (0,), {
                         "fields": {"pcc_measurement_source_mode": {
                             "parameter_id": "pcc_measurement_source_mode",
                             "address": 0x1060, "raw_words": [0], "value": 0,
                             "unit": "mode"}}}, "success")])
        _add_aux(store, device_id, at, "diagnostics_pcc_source", [
            ("pcc_measurement_source_mode", 0x1060, 1, (1,), {
                "fields": {"pcc_measurement_source_mode": {
                    "parameter_id": "pcc_measurement_source_mode",
                    "address": 0x1060, "raw_words": [1], "value": 1,
                    "unit": "mode"}}}, "success")])
    finally:
        store.close()


def test_system_log_event_normalization_redaction_aggregation_retention_and_exports(tmp_path):
    assert normalize_severity("warn") == "WARNING"
    assert normalize_severity(50) == "CRITICAL"
    assert parse_system_log_max_size_mb(None) == 50
    assert parse_system_log_max_size_mb(7) == 7
    assert parse_system_log_max_size_mb(2.5) == 2.5
    for invalid in (0, -1, True, "50", float("nan"), float("inf"), 102401):
        try:
            parse_system_log_max_size_mb(invalid)
            raise AssertionError(invalid)
        except ValueError:
            pass
    event = normalize_event({
        "event_type": "test_event", "message": "Authorization: Bearer secret-token",
        "category": "system", "severity": "SUCCESS", "source": "Application",
        "metadata": {"password": "secret", "token": "abc", "safe": "value"},
        "details": {"authorization_header": "Basic abc", "note": "logger_serial=1234"},
    })
    assert event["severity"] == "SUCCESS"
    assert "secret-token" not in event["message"]
    assert event["metadata"]["password"] == "[REDACTED]"
    assert event["metadata"]["token"] == "[REDACTED]"
    assert event["metadata"]["safe"] == "value"
    assert event["details"]["authorization_header"] == "[REDACTED]"
    assert "[redacted]" in event["details"]["note"]

    path = tmp_path / "system-log.sqlite"
    messages = []
    recorder = SystemLogRecorder(path, retention_hours=6, max_size_mb=50,
                                 on_message=messages.append)
    first = recorder.record(make_event(
        event_type="communication_timeout",
        message="RS485 Response timeout at 0x0404",
        category="communication", severity="WARNING", source="RS485",
        device_id="inverter_home", device_name="ARI",
        aggregation_key="comm:home:timeout:0x0404",
        metadata={"password": "hide-me"}))
    second = recorder.record(make_event(
        event_type="communication_timeout",
        message="RS485 Response timeout at 0x0404",
        category="communication", severity="WARNING", source="RS485",
        device_id="inverter_home", device_name="ARI",
        aggregation_key="comm:home:timeout:0x0404"))
    assert first["event_id"] == second["event_id"]
    assert second["occurrence_count"] == 2
    assert "repeated 2 times" in second["message"]
    # Distinct event IDs prevent unrelated event loss; old event pruned separately.
    recorder.record(make_event(
        event_type="old_event", message="=1+1", category="system",
        severity="INFO", source="Application",
        timestamp_utc="2026-01-01T00:00:00+00:00"))
    assert recorder.flush(5.0)
    messages_types = [item.get("type") for item in messages]
    assert "event" in messages_types and "event_update" in messages_types
    recorder.close()

    store = SystemLogStore(path, read_only=True)
    try:
        events, truncated = store.list_events(limit=100)
        assert not truncated
        timeout = next(item for item in events if item["event_type"] == "communication_timeout")
        assert timeout["occurrence_count"] == 2
        assert timeout["first_occurrence_utc"] < timeout["last_occurrence_utc"]
        assert timeout["metadata"]["password"] == "[REDACTED]"
        assert timeout["message"].endswith("(repeated 2 times)")
        # CSV formula injection prevention and machine-readable UTC exports.
        old = next(item for item in events if item["event_type"] == "old_event")
        csv_text, content_type, extension = export_events([old], "csv")
        assert content_type.startswith("text/csv") and extension == "csv"
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        assert rows[0]["message"].startswith("'=1+1")
        jsonl_text, _, _ = export_events([old], "jsonl")
        record = json.loads(jsonl_text)
        assert record["timestamp_utc"] == "2026-01-01T00:00:00+00:00"
        txt_text, _, extension_txt = export_events([old], "txt")
        assert extension_txt == "txt" and "old_event" in txt_text and "INFO" in txt_text
    finally:
        store.close()

    # Retention deletes only the dedicated operational event table rows.
    writer = SystemLogStore(path)
    try:
        removed = writer.prune("2026-06-01T00:00:00+00:00")
        assert removed == 1
        remaining = writer.list_events(limit=100)[0]
        assert all(item["event_type"] != "old_event" for item in remaining)
    finally:
        writer.close()
    reopened = SystemLogStore(path, read_only=True)
    try:
        events, _ = reopened.list_events(limit=100)
        assert any(item["event_type"] == "communication_timeout" for item in events)
    finally:
        reopened.close()
    # Bounded export refuses unbounded ranges.
    try:
        export_events([{"event_id": str(i)} for i in range(5001)], "jsonl")
        raise AssertionError("unbounded export was accepted")
    except ValueError as exc:
        assert "bounded limit" in str(exc)


def test_system_log_control_mapping_and_verification_distinction():
    raw = {
        "activity_id": "physical_command:1",
        "created_at": "2026-12-19T10:00:00+00:00",
        "device_id": "inverter_home", "device_name": "ARI",
        "event_class": "physical_command", "layer": "physical",
        "category": "physical_command", "event_type": "prepare_operating_mode_transition",
        "result": "verified", "label": "Mode 0 → 3",
        "summary": "Physical apply 0x1110 acknowledged and verified",
        "physical_transmission": True, "source_table": "physical_commands",
        "source_id": 1, "activity_source": "physical", "readback_match": False,
        "modbus_acknowledged": True, "register_address": 0x1110,
        "register_hex": "0x1110", "function_code": 16, "session_id": "session-1",
        "old_values": {"energy_storage_mode": 0},
        "new_values": {"energy_storage_mode": 3},
        "changes": [{"field": "energy_storage_mode", "old": 0, "new": 3}],
        "details": {"readback": {"value": {"energy_storage_mode": 3}, "match": False}},
    }
    mapped = _map_activity_event(raw)
    assert mapped["category"] == "control"
    assert mapped["severity"] == "WARNING"
    assert mapped["verification_status"] == "unverified_readback"
    assert "command_verified" != mapped["event_type"]
    assert mapped["metadata"]["original_activity_event_type"] == \
        "prepare_operating_mode_transition"
    assert mapped["previous_value"] == {"energy_storage_mode": 0}
    assert mapped["requested_value"] == {"energy_storage_mode": 3}
    verified = _map_activity_event({**raw, "readback_match": True})
    assert verified["verification_status"] == "verified"
    assert verified["severity"] == "SUCCESS"
    assert verified["event_type"] == "command_verified"
    failed = _map_activity_event({**raw, "result": "failed", "readback_match": None,
                                  "modbus_exception_code": 4})
    assert failed["verification_status"] == "failed"
    assert failed["severity"] == "ERROR"
    assert failed["event_type"] == "command_failed"
    rejected = _map_activity_event({**raw, "result": "rejected",
                                    "physical_transmission": False})
    assert rejected["verification_status"] == "rejected"
    assert rejected["severity"] == "ERROR"

    # Software apply/restore events verified through physical command readback
    # carry result_classification rather than a top-level readback_match.
    for original_type, expected_event_type in (
            ("interactive_control_apply_requested", "command_verified"),
            ("interactive_control_restore_requested", "restoration_verified")):
        verified_software = _map_activity_event({
            "activity_id": f"control_event:{original_type}",
            "created_at": "2026-12-21T20:44:59+00:00",
            "device_id": "inverter_home", "device_name": "ARI",
            "event_class": "software_event", "layer": "software",
            "category": "apply", "event_type": original_type,
            "result": "verified", "physical_transmission": False,
            "summary": ("Physical restore "
                        "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED; "
                        "physical_transmission=True"),
            "details": {
                "status": ("PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED"
                           if "restore" in original_type
                           else "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED"),
                "result_classification": "verified_readback",
                "readback": None,
                "payload": {"result_classification": "verified_readback"},
            },
        })
        assert verified_software["event_type"] == expected_event_type
        assert verified_software["verification_status"] == "verified_readback"
        assert verified_software["severity"] == "SUCCESS"

    zero_write = _map_activity_event({
        "activity_id": "control_event:zero-write-restore",
        "created_at": "2026-12-21T20:45:00+00:00",
        "device_id": "inverter_lab", "device_name": "Labor",
        "event_class": "software_event", "layer": "software",
        "category": "restore", "event_type": "interactive_control_restore_requested",
        "result": "verified", "physical_transmission": False,
        "summary": "Restore: already original; no write transmitted",
        "details": {"status": "ALREADY_ORIGINAL_NO_WRITE",
                    "result_classification": "already_original_no_write"},
    })
    assert zero_write["event_type"] == "restoration_verified"
    assert zero_write["verification_status"] == "verified_no_write"
    assert zero_write["severity"] == "SUCCESS"

    # Genuine missing or explicit mismatched readback still warns.
    missing = _map_activity_event({
        "activity_id": "control_event:missing-readback",
        "created_at": "2026-12-21T20:45:01+00:00",
        "device_id": "inverter_lab", "device_name": "Labor",
        "event_class": "software_event", "layer": "software",
        "category": "apply", "event_type": "interactive_control_apply_requested",
        "result": "verified", "physical_transmission": False,
        "summary": "Physical apply verified without classification",
        "details": {"status": "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED"},
    })
    assert missing["event_type"] == "command_readback_unverified"
    assert missing["severity"] == "WARNING"
    mismatch = _map_activity_event({
        "activity_id": "control_event:mismatch",
        "created_at": "2026-12-21T20:45:02+00:00",
        "device_id": "inverter_lab", "device_name": "Labor",
        "event_class": "software_event", "layer": "software",
        "category": "apply", "event_type": "interactive_control_apply_requested",
        "result": "verified", "physical_transmission": False,
        "readback_match": False,
        "summary": "Physical apply readback mismatch",
        "details": {"result_classification": "verified_readback",
                    "readback": {"match": False}},
    })
    assert mismatch["event_type"] == "command_readback_unverified"
    assert mismatch["severity"] == "WARNING"

    # Historical session-ended wording must not imply the session had no
    # physical commands; the event itself never transmits.
    session_end = _map_activity_event({
        "activity_id": "control_event:session-end",
        "created_at": "2026-12-21T20:45:03+00:00",
        "device_id": "inverter_home", "device_name": "ARI",
        "event_class": "software_event", "layer": "software",
        "category": "session",
        "event_type": "interactive_control_session_ended",
        "result": "info", "physical_transmission": False,
        "summary": "Interactive control session ended; no physical command transmitted",
        "details": {"status": "ended"},
    })
    assert session_end["event_type"] == "control_session_completed"
    assert session_end["message"] == (
        "Interactive control session ended; this event transmitted no command")

    # A refused command exposes the concrete blocker reason rather than only
    # the generic REFUSED_PRECONDITIONS_NOT_SATISFIED label.
    refusal = _map_activity_event({
        "activity_id": "physical_event:959",
        "created_at": "2026-12-21T19:51:13.280200+00:00",
        "device_id": "inverter_lab", "device_name": "Labor",
        "event_class": "physical_event", "layer": "physical",
        "category": "command_refusal",
        "event_type": "physical_command_refused",
        "result": "rejected",
        "summary": ("Physical apply refused "
                    "(REFUSED_PRECONDITIONS_NOT_SATISFIED); no write transmitted"),
        "physical_transmission": False,
        "register_hex": "0x1110",
        "details": {
            "refusal_action": "apply",
            "payload": {
                "action": "apply",
                "status": "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                "blockers": [{
                    "code": "required_measurement_not_control_fresh",
                    "detail": ("Required measurement l1_active_power_w is "
                               "missing/stale/unsupported for control"),
                    "measurement": "l1_active_power_w",
                    "quality": "unsupported",
                    "classification": "unsupported"}],
            },
        },
    })
    assert refusal["event_type"] == "command_rejected"
    assert refusal["message"].startswith("Apply refused (0x1110): ")
    assert "Required measurement l1_active_power_w" in refusal["message"]
    assert "unsupported for control" in refusal["message"]
    assert refusal["metadata"]["blocker_reason"]
    assert "Preconditions not satisfied" not in refusal["message"]


def test_system_log_api_filters_pagination_csv_txt_jsonl_and_read_only(tmp_path):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    now = datetime.now(timezone.utc)
    _create_audit(audit_path)
    _seed_observed_operating_states(production, home.id, now)
    runtime = app[RUNTIME]
    runtime.system_log.record_event(make_event(
        event_type="application_started", message="Monitoring service started",
        category="system", severity="INFO", source="Application",
        timestamp_utc=now.isoformat()))
    runtime.system_log.record_event(make_event(
        event_type="communication_timeout",
        message="Solarman response timeout for Lab",
        category="communication", severity="WARNING", source="Solarman",
        device_id=lab.id, device_name=lab.name,
        timestamp_utc=(now - timedelta(seconds=1)).isoformat()))
    runtime.system_log.record_event(make_event(
        event_type="private_event", message="Private token field check",
        category="system", severity="INFO", source="Application",
        metadata={"token": "must-not-leak"}, timestamp_utc=now.isoformat()))
    assert runtime.system_log.flush(5.0)
    audit_before = audit_path.read_bytes()
    with sqlite3.connect(production) as db:
        cycles_before = db.execute("SELECT count(*) FROM cycles").fetchone()[0]
        measurements_before = db.execute("SELECT count(*) FROM measurements").fetchone()[0]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get(
                "/api/v1/system-log", params={"page_size": 200})).json()
            assert payload["contract"] == "system_log_v1"
            assert payload["read_only"] is True
            assert {item["id"] for item in payload["devices"]} == {home.id, lab.id}
            assert payload["history_truncated"] is False
            assert "health" in payload
            assert any(e["event_type"] == "command_verified" for e in payload["events"])
            assert any(e["event_type"] == "communication_timeout" for e in payload["events"])
            private_event = next(e for e in payload["events"]
                                 if e["event_type"] == "private_event")
            assert private_event["metadata"]["token"] == "[REDACTED]"
            assert "must-not-leak" not in json.dumps(payload)

            # Device filter, system-wide filter, category/severity/source/search.
            lab_view = await (await client.get(
                "/api/v1/system-log", params={"device": lab.id})).json()
            assert lab_view["total"] > 0
            assert all(e["device_id"] == lab.id for e in lab_view["events"])
            system_view = await (await client.get(
                "/api/v1/system-log", params={"device": "system"})).json()
            assert system_view["total"] == 2
            assert all(e["device_id"] is None for e in system_view["events"])
            filtered = await (await client.get(
                "/api/v1/system-log", params={
                    "device": lab.id, "severity": "WARNING,ERROR",
                    "category": "communication", "source": "Solarman",
                    "search": "timeout"})).json()
            assert filtered["total"] == 1
            assert filtered["events"][0]["event_type"] == "communication_timeout"
            time_filtered = await (await client.get(
                "/api/v1/system-log", params={
                    "start": (now - timedelta(seconds=2)).isoformat(),
                    "end": now.isoformat(), "page_size": 200})).json()
            assert time_filtered["total"] >= 2
            for event in time_filtered["events"]:
                stamp = datetime.fromisoformat(event["timestamp_utc"])
                assert now - timedelta(seconds=2) <= stamp <= now

            # Pagination, bounded page size, order and cursor before/after.
            page1 = await (await client.get(
                "/api/v1/system-log", params={"page": 1, "page_size": 5,
                                               "order": "desc"})).json()
            page2 = await (await client.get(
                "/api/v1/system-log", params={"page": 2, "page_size": 5,
                                               "order": "desc"})).json()
            assert page1["pagination"]["total"] == page2["pagination"]["total"]
            assert page1["pagination"]["has_more"] is True
            ids1 = {e["event_id"] for e in page1["events"]}
            ids2 = {e["event_id"] for e in page2["events"]}
            assert len(ids1) == 5 and not (ids1 & ids2)
            asc = await (await client.get(
                "/api/v1/system-log", params={"order": "asc",
                                               "page_size": 500})).json()
            stamps = [e["timestamp_utc"] for e in asc["events"]]
            assert stamps == sorted(stamps)
            oldest = min(asc["events"],
                         key=lambda item: (item["timestamp_utc"], item["event_id"]))
            older = await (await client.get(
                "/api/v1/system-log", params={
                    "before": oldest["timestamp_utc"],
                    "before_event_id": oldest["event_id"]})).json()
            assert older["total"] == 0
            newest = max(asc["events"],
                         key=lambda item: (item["timestamp_utc"], item["event_id"]))
            newer = await (await client.get(
                "/api/v1/system-log", params={
                    "after": newest["timestamp_utc"],
                    "after_event_id": newest["event_id"]})).json()
            assert newer["total"] == 0
            capped = await (await client.get(
                "/api/v1/system-log", params={"page_size": 9999})).json()
            assert capped["page_size"] == 500

            # Device endpoint, unknown device, validation errors and no POST.
            device_view = await (await client.get(
                f"/api/v1/devices/{home.id}/system-log",
                params={"page_size": 200})).json()
            assert all(e["device_id"] == home.id for e in device_view["events"])
            missing = await client.get("/api/v1/system-log", params={"device": "nope"})
            assert missing.status == 404
            bad = await client.get("/api/v1/system-log", params={"start": "no-zone"})
            assert bad.status == 400
            reversed_range = await client.get("/api/v1/system-log", params={
                "start": now.isoformat(),
                "end": (now - timedelta(minutes=1)).isoformat()})
            assert reversed_range.status == 400
            post = await client.post("/api/v1/system-log", json={})
            assert post.status == 405
            log_post = await client.post(f"/api/v1/devices/{lab.id}/system-log", json={})
            assert log_post.status == 405

            # Export formats carry UTC timestamps and redaction.
            for fmt, content_type in (
                    ("csv", "text/csv"), ("jsonl", "application/x-ndjson"),
                    ("txt", "text/plain")):
                export = await client.get("/api/v1/system-log", params={
                    "device": lab.id, "format": fmt})
                assert export.status == 200
                assert export.headers["Content-Type"].startswith(content_type)
                assert export.headers["Content-Disposition"].startswith("attachment;")
                text = await export.text()
                assert "2026-" in text or now.year == 2026
                assert "timeout" in text.lower()
                if fmt == "jsonl":
                    records = [json.loads(line) for line in text.splitlines() if line]
                    assert all(record["device_id"] == lab.id for record in records)
                    assert all(record["timestamp_utc"].endswith("+00:00")
                               for record in records)
            assert "must-not-leak" not in (
                await (await client.get("/api/v1/system-log",
                                        params={"format": "jsonl"})).text())
            health = await (await client.get("/api/v1/system-log/health")).json()
            assert health["contract"] == "system_log_health_v1"
            assert health["health"]["stored_events"] >= 3
        finally:
            await client.close()

    asyncio.run(run())
    assert audit_path.read_bytes() == audit_before
    with sqlite3.connect(production) as db:
        assert db.execute("SELECT count(*) FROM cycles").fetchone()[0] == cycles_before
        assert db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0] == measurements_before


def test_system_log_audit_pages_use_compact_scan_and_hydrate_details(
        tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    _create_audit(audit_path)
    runtime = app[RUNTIME]
    devices = [{"id": home.id, "name": home.name},
               {"id": lab.id, "name": lab.name}]

    def fail_full_snapshot(*_args, **_kwargs):
        raise AssertionError("normal System Log page loaded full audit snapshot")

    monkeypatch.setattr(system_log, "_load_audit_events_with_status",
                        fail_full_snapshot)
    compact, sessions, error = system_log._load_audit_events_compact_with_status(
        runtime, devices, None, None)
    assert error is None
    assert compact and len(sessions) == len(compact)
    assert all(event["details"] == {} for event in compact)
    cached, cached_sessions, _ = \
        system_log._load_audit_events_compact_with_status(
            runtime, devices, None, None)
    assert len(cached) == len(compact) and len(cached_sessions) == len(sessions)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            first = await (await client.get(
                "/api/v1/system-log",
                params={"page_size": 1, "order": "asc"})).json()
            second = await (await client.get(
                "/api/v1/system-log",
                params={"page_size": 1, "page": 2, "order": "asc"})).json()
            assert first["total"] == second["total"] > 1
            first_event = first["events"][0]
            second_event = second["events"][0]
            assert first_event["event_id"] != second_event["event_id"]
            for event in (first_event, second_event):
                assert event["details"]
                assert "activity_details" in event["details"]
            assert first["pagination"]["oldest_included"]["details"] == \
                first_event["details"]
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_observed_fault_bms_meter_and_config_events(tmp_path):
    app, home, lab, production = _service(tmp_path)
    now = datetime.now(timezone.utc)
    _seed_observed_operating_states(production, home.id, now - timedelta(seconds=40))
    _seed_fault_events(production, home.id, now)
    _seed_bms_events(production, home.id, now)
    _seed_config_events(production, home.id, now)
    runtime = app[RUNTIME]

    class FakeMeterQueries:
        available = True

        def sessions(self, meter_id, limit=20):
            return [{
                "meter_id": meter_id, "session_id": "meter-session-1",
                "source_label": "synthetic_fixture", "mode": "passive_capture",
                "started_at": _iso(now - timedelta(seconds=15)),
                "ended_at": _iso(now - timedelta(seconds=5)),
                "diagnostics": {"synthetic": True},
            }]

    runtime.meter_queries = FakeMeterQueries()
    runtime.meters = (SimpleNamespace(meter_id="meter-1",
                                       installation_id=home.id),)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get(
                "/api/v1/system-log", params={"page_size": 500})).json()
            events = payload["events"]
            by_type = {}
            for event in events:
                by_type.setdefault(event["event_type"], []).append(event)

            assert len(by_type.get("inverter_grid_disconnected", [])) == 1
            assert by_type["inverter_grid_disconnected"][0]["category"] == "inverter"
            assert by_type["inverter_grid_disconnected"][0]["previous_value"] == 2
            assert "3" in by_type["inverter_grid_disconnected"][0]["message"]
            assert "preserved" in by_type["inverter_grid_disconnected"][0]["message"]

            # Fault assertion/clearance: failed observation never fabricated clear.
            assert len(by_type.get("inverter_fault_asserted", [])) == 2
            assert len(by_type.get("inverter_fault_cleared", [])) == 2
            known = next(e for e in by_type["inverter_fault_asserted"]
                         if e["metadata"]["interpreted"] is True)
            unknown = next(e for e in by_type["inverter_fault_asserted"]
                           if e["metadata"]["interpreted"] is False)
            assert known["severity"] == "ERROR"
            assert unknown["severity"] == "WARNING"
            assert known["metadata"]["fault_number"] == 1
            assert known["metadata"]["fault_map_version"] == "synthetic-fault-map/1"
            assert known["register_hex"] == "0x0405"
            assert known["metadata"]["bit"] == 0
            cleared = by_type["inverter_fault_cleared"][0]
            assert cleared["severity"] == "SUCCESS"
            assert cleared["verification_status"] == "observed_cleared_bit"

            # BMS events are transitions only, not continuous measurements.
            assert len(by_type.get("bms_communication_established", [])) == 2
            assert len(by_type.get("bms_communication_lost", [])) == 2
            assert len(by_type.get("bms_communication_restored", [])) == 2
            assert by_type["bms_communication_lost"][0]["severity"] == "WARNING"
            assert any(e["severity"] == "CRITICAL"
                       for e in by_type["bms_protection_state_changed"])
            assert by_type["bms_warning_changed"][0]["metadata"]["register_address"] == 0x9016
            assert by_type["bms_warning_cleared"][0]["severity"] == "SUCCESS"
            limit_event = by_type["battery_current_limit_changed"][0]
            assert limit_event["unit"] == "A"
            assert "not a confirmed BMS permission" in \
                limit_event["metadata"]["note"]

            # Observed inverter mode and meter/PCC configuration transitions.
            assert any("Observed Operating mode changed" in e["message"]
                       for e in by_type["inverter_operating_mode_changed"])
            assert any(e["metadata"]["parameter_id"] == "pcc_measurement_source_mode"
                       for e in by_type["meter_pcc_source_mode_changed"])
            assert any(e["event_type"] == "meter_fault_asserted"
                       for e in events) is False  # no fabricated meter fault
            assert any(e["event_type"] == "meter_session_started"
                       for e in events)
            assert any(e["event_type"] == "meter_session_stopped"
                       for e in events)
            assert payload["history_truncated"] is False
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_runtime_communication_transitions_aggregation_and_errors(tmp_path):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    started = datetime.now(timezone.utc)
    failed = BlockResult("ac", 0x0480, 62, started, started, 5.0,
                         None, "communication_error",
                         "Response timeout after 1.0 s",
                         error_category="timeout")
    runtime._record_cycle_system_events(home, "cycle-1", [failed], False, {})
    runtime._record_cycle_system_events(home, "cycle-2", [failed], False, {})
    success = BlockResult("ac", 0x0480, 62, started, started, 5.0,
                          tuple([0] * 62), "success")
    runtime._record_cycle_system_events(home, "cycle-3", [success], False, {})
    runtime._record_cycle_system_events(home, "cycle-4", [success], False, {})
    gateway_failure = BlockResult(
        "ac", 0x0480, 62, started, started, 5.0, None, "communication_error",
        "Gateway unavailable", error_category="gateway_unavailable")
    runtime._record_cycle_system_events(home, "cycle-5", [gateway_failure], False, {})
    modbus_exception = BlockResult(
        "battery", 0x0604, 6, started, started, 5.0, None, "communication_error",
        "Modbus exception 0x04", error_category="modbus_exception")
    runtime._record_cycle_system_events(home, "cycle-6", [modbus_exception], False, {})
    crc_failure = BlockResult(
        "pv", 0x0584, 6, started, started, 5.0, None, "communication_error",
        "CRC mismatch / quarantined", error_category="protocol_error")
    runtime._record_cycle_system_events(home, "cycle-7", [crc_failure], False, {})
    runtime._record_cycle_system_events(
        home, None, (), False, {"storage_error": "disk full"})
    runtime._record_cycle_system_events(
        home, None, (), False, {"identity_mismatch": "serial differs"})
    runtime._record_cycle_system_events(
        home, None, (), False, {"coordination_error": "channel lock timeout"})
    # Stale telemetry transition and recovery.
    with runtime._system_log_state_lock:
        runtime._system_log_comm_state[home.id] = {
            "status": "online", "failure_count": 0,
            "last_error": None, "last_success_monotonic": 0.0}
    runtime._check_system_log_stale()
    runtime._record_cycle_system_events(home, "cycle-8", [success], False, {})
    assert runtime.system_log.flush(5.0)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get(
                "/api/v1/system-log", params={"page_size": 500})).json()
            events = payload["events"]
            by_type = {}
            for event in events:
                by_type.setdefault(event["event_type"], []).append(event)
            timeout = by_type["communication_timeout"][0]
            assert timeout["severity"] == "WARNING"
            assert timeout["source"] == "Serial"
            assert timeout["register_hex"] == "0x0480"
            assert timeout["metadata"]["failure_layer"] == "serial"
            assert timeout["metadata"]["transport_path"] == "remote_gateway_serial"
            assert timeout["occurrence_count"] == 2
            assert "repeated 2 times" in timeout["message"]
            restored = by_type["communication_restored"][0]
            assert restored["severity"] == "SUCCESS"
            assert len(by_type["communication_restored"]) == 1
            assert by_type["gateway_unavailable"][0]["category"] == "gateway_transport"
            assert by_type["gateway_unavailable"][0]["severity"] == "ERROR"
            assert by_type["communication_modbus_exception"][0]["severity"] == "ERROR"
            assert by_type["transport_quarantined"][0]["category"] == "communication"
            assert by_type["storage_write_failure"][0]["category"] == "storage"
            assert by_type["identity_mismatch"][0]["severity"] == "ERROR"
            assert by_type["channel_ownership_problem"][0]["category"] == \
                "gateway_transport"
            assert by_type["communication_stale_telemetry"][0]["severity"] == "WARNING"
            assert by_type["communication_stale_recovered"][0]["severity"] == "SUCCESS"
            # Successful cycles do not log routine noise or duplicate recovery.
            assert "communication_connected" not in by_type
            assert len(by_type.get("communication_restored", [])) == 1
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_device_refused_only_is_fresh_with_limitations_not_stale(
        tmp_path):
    app, home, _lab, _production = _service(tmp_path)
    runtime = app[RUNTIME]
    started = datetime.now(timezone.utc)
    refused = BlockResult(
        "bms_system_mask", 0x9000, 4, started, started, 5.0, None,
        "device_refused", "bms_system_mask_device_refused_0x03",
        error_category="modbus_exception", exception_code=3)
    success = BlockResult("ac", 0x0480, 62, started, started, 5.0,
                          tuple([0] * 62), "success")
    timeout = BlockResult(
        "battery", 0x0604, 6, started, started, 5.0, None,
        "communication_error", "Response timeout after 1.0 s",
        error_category="timeout")
    with runtime._system_log_state_lock:
        runtime._system_log_comm_state[home.id] = {
            "status": "offline", "failure_count": 4,
            "last_error": "old failure",
            "last_success_monotonic": 0.0,
        }
        runtime._system_log_stale_reported[home.id] = False
    runtime._record_cycle_system_events(
        home, "cycle-degraded", [success, refused], False, {})
    with runtime._system_log_state_lock:
        state = dict(runtime._system_log_comm_state[home.id])
    assert state["status"] == "degraded"
    assert state["failure_count"] == 0
    assert state["last_success_monotonic"] > time.monotonic() - 5.0
    assert state["last_error"] == "bms_system_mask_device_refused_0x03"
    runtime._check_system_log_stale()
    assert runtime._system_log_stale_reported[home.id] is False
    assert runtime.system_log.flush(5.0)
    events, _truncated = SystemLogStore(
        runtime.system_log.path, read_only=True).list_events(limit=200)
    assert not any(
        event["event_type"] == "communication_stale_telemetry"
        for event in events)
    assert any(
        event["event_type"] == "acquisition_device_refused_degraded"
        and event["metadata"]["limitations"] == [
            "bms_system_mask_device_refused_0x03"]
        for event in events)

    # Mixed device-refused plus timeout is not fresh and does not advance the
    # successful-cycle timestamp.
    with runtime._system_log_state_lock:
        runtime._system_log_comm_state[home.id] = {
            "status": "degraded", "failure_count": 0,
            "last_error": "bms_system_mask_device_refused_0x03",
            "last_success_monotonic": time.monotonic() - 20.0,
        }
        runtime._system_log_stale_reported[home.id] = False
    runtime._record_cycle_system_events(
        home, "cycle-mixed", [refused, timeout], False, {})
    with runtime._system_log_state_lock:
        mixed_state = dict(runtime._system_log_comm_state[home.id])
    assert mixed_state["last_success_monotonic"] < time.monotonic() - 10.0
    runtime._check_system_log_stale()
    assert runtime._system_log_stale_reported[home.id] is True
    assert runtime.system_log.flush(5.0)
    events, _truncated = SystemLogStore(
        runtime.system_log.path, read_only=True).list_events(limit=200)
    assert any(
        event["event_type"] == "communication_stale_telemetry"
        for event in events)


def test_system_log_queue_overflow_storage_failure_and_read_only_retention(tmp_path):
    # Overflow is bounded and visible.
    slot = {"delay": 0.02}
    original_append = SystemLogStore.append_event

    def slow_append(self, event):
        import time as _time
        _time.sleep(slot["delay"])
        return original_append(self, event)

    SystemLogStore.append_event = slow_append
    messages = []
    try:
        path = tmp_path / "overflow.sqlite"
        recorder = SystemLogRecorder(path, queue_size=8,
                                     on_message=messages.append)
        for index in range(40):
            recorder.record(make_event(
                event_type="slow_event", message=f"Event {index}",
                category="system", severity="INFO", source="Application"))
        assert recorder.flush(10.0)
        health = recorder.health()
        assert health["dropped_events"] >= 1
        assert any(item.get("type") == "overflow" for item in messages)
        recorder.close()
    finally:
        SystemLogStore.append_event = original_append

    # Storage failure never raises or recursively logs; health reports it.
    bad_path = tmp_path / "directory-not-db"
    bad_path.mkdir()
    bad_messages = []
    bad_recorder = SystemLogRecorder(bad_path, on_message=bad_messages.append)
    bad_recorder.record(make_event(
        event_type="test", message="Should not crash", category="system",
        severity="ERROR", source="Application"))
    assert bad_recorder.flush(5.0)
    assert bad_recorder.health()["storage_error"]
    assert any(item.get("type") == "health" for item in bad_messages)
    bad_recorder.close()

    # Retention pruning affects only the dedicated event store.
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    _create_audit(audit_path)
    audit_before = audit_path.read_bytes()
    with sqlite3.connect(production) as db:
        before_cycles = db.execute("SELECT count(*) FROM cycles").fetchone()[0]
    runtime.system_log.record_event(make_event(
        event_type="old_event", message="Old operational event",
        category="system", severity="INFO", source="Application",
        timestamp_utc="2020-01-01T00:00:00+00:00"))
    runtime.system_log.record_event(make_event(
        event_type="new_event", message="New operational event",
        category="system", severity="INFO", source="Application"))
    assert runtime.system_log.flush(5.0)
    # Explicitly enable inherited retention_hours for this synthetic runtime,
    # then verify retention removes only the dedicated old event.
    runtime.system_log.retention_hours = 1
    runtime.system_log._recorder.retention_hours = 1
    runtime.system_log.prune_now(datetime.now(timezone.utc))
    assert runtime.system_log.flush(5.0)
    stored, _ = SystemLogStore(runtime.system_log.path, read_only=True).list_events(
        limit=100)
    assert not any(item["event_type"] == "old_event" for item in stored)
    assert any(item["event_type"] == "new_event" for item in stored)
    assert audit_path.read_bytes() == audit_before
    with sqlite3.connect(production) as db:
        assert db.execute("SELECT count(*) FROM cycles").fetchone()[0] == before_cycles


def test_system_log_large_history_pagination_is_bounded(tmp_path):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    store = SystemLogStore(runtime.system_log.path)
    base = datetime.now(timezone.utc) - timedelta(hours=2)
    try:
        for index in range(1200):
            event = make_event(
                event_type=f"bulk_{index % 7}",
                message=f"Bulk event {index}",
                category="system" if index % 2 == 0 else "communication",
                severity="INFO" if index % 3 else "WARNING",
                source="Application", device_id=None if index % 4 == 0 else home.id,
                timestamp_utc=(base + timedelta(seconds=index)).isoformat())
            store.append_event(event)
    finally:
        store.close()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            first = await (await client.get(
                "/api/v1/system-log", params={"page_size": 100})).json()
            assert first["total"] >= 1200
            assert len(first["events"]) == 100
            assert first["pagination"]["has_more"] is True
            oldest = first["events"][-1]
            older = await (await client.get(
                "/api/v1/system-log", params={
                    "before": oldest["timestamp_utc"],
                    "before_event_id": oldest["event_id"],
                    "page_size": 100})).json()
            assert older["total"] >= 1100
            assert len(older["events"]) == 100
            assert all(item["event_id"] != oldest["event_id"]
                       for item in older["events"])
            # Cursor boundary does not duplicate events from the previous page.
            assert not ({item["event_id"] for item in first["events"]} &
                        {item["event_id"] for item in older["events"]})
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_filtered_queries_count_beyond_scan_bound(tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    store = SystemLogStore(runtime.system_log.path)
    base = datetime.now(timezone.utc) - timedelta(hours=2)
    try:
        for index in range(60):
            store.append_event(make_event(
                event_type=f"bounded_{index}",
                message=f"Bounded event {index}",
                category="communication" if index < 5 else "system",
                severity="WARNING" if index < 5 else "INFO",
                source="Application",
                device_id=None if index % 3 else home.id,
                timestamp_utc=(base + timedelta(seconds=index)).isoformat()))
    finally:
        store.close()
    monkeypatch.setattr(system_log, "MAX_SCAN_EVENTS", 10)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            filtered = await (await client.get(
                "/api/v1/system-log", params={
                    "severity": "WARNING", "page_size": 50})).json()
            # Oldest matching WARNING events are outside the newest scan bound
            # but SQL filtering/counting still finds exactly them.
            assert filtered["total"] == 5
            assert len(filtered["events"]) == 5
            assert filtered["history_truncated"] is False
            assert all(item["severity"] == "WARNING" for item in filtered["events"])
            unfiltered = await (await client.get(
                "/api/v1/system-log", params={"page_size": 10})).json()
            assert unfiltered["pagination"]["total"] >= 60
            assert unfiltered["history_truncated"] is True
            export = await client.get("/api/v1/system-log", params={
                "format": "jsonl"})
            assert export.status == 400
            subset = await client.get("/api/v1/system-log", params={
                "severity": "WARNING", "format": "jsonl"})
            assert subset.status == 200
            records = [json.loads(line) for line in
                       (await subset.text()).splitlines() if line]
            assert len(records) == 5
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_aux_derived_cache_invalidates_only_on_aux_evidence(
        tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    devices = [{"id": home.id, "name": home.name},
               {"id": lab.id, "name": lab.name}]
    counts = {"fault": 0}
    original_fault = system_log._derive_fault_events

    def counted_fault(*args, **kwargs):
        counts["fault"] += 1
        return original_fault(*args, **kwargs)

    monkeypatch.setattr(system_log, "_derive_fault_events", counted_fault)
    system_log._AUX_DERIVED_EVENT_CACHE.clear()
    system_log._AUX_SOURCE_VERSION_STATE.clear()
    system_log.derive_observed_events_with_status(runtime, devices, None, None)
    assert counts["fault"] == 1
    # Measurement acquisition writes change the DB/WAL signature continuously
    # but must not invalidate auxiliary-evidence derived event caches.
    store = Store(production)
    try:
        at = datetime.now(timezone.utc)
        store.db.execute(
            """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
               catalogue_id,catalogue_version,decoder_version,communication_outcome)
               VALUES(?,?,?,?,?,?,?,?)""",
            ("aux-cache-measurement", home.id, at.isoformat(), at.isoformat(),
             "test", "1", "test", "success"))
        store.db.commit()
    finally:
        store.close()
    system_log.derive_observed_events_with_status(runtime, devices, None, None)
    assert counts["fault"] == 1
    # New auxiliary evidence invalidates the cache.
    store = Store(production)
    try:
        _add_aux(store, home.id, at + timedelta(seconds=1),
                 "diagnostics_fault_status", [
                     ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
                      _fault_payload([]), "success")])
    finally:
        store.close()
    system_log.derive_observed_events_with_status(runtime, devices, None, None)
    assert counts["fault"] == 2


def test_system_log_derived_event_cache_invalidates_on_new_measurement(tmp_path):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    devices = [{"id": home.id, "name": home.name},
               {"id": lab.id, "name": lab.name}]
    base = datetime.now(timezone.utc) - timedelta(seconds=40)
    _seed_observed_operating_states(production, home.id, base)
    first, _truncated = system_log.derive_observed_events_with_status(
        runtime, devices, None, None)
    state_types = ("inverter_operating_state_changed",
                   "inverter_grid_disconnected",
                   "inverter_grid_connected")
    first_count = len([event for event in first
                       if event["event_type"] in state_types])
    assert first_count == 1
    store = Store(production)
    try:
        at = base + timedelta(seconds=5)
        cycle_id = "system-log-cache-invalidated"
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
             json.dumps([8]), 8.0, "code", "test", "validated", "1", "test",
             at.isoformat(), at.isoformat(), "not_applicable", "validated"))
        store.db.commit()
    finally:
        store.close()
    second, _truncated = system_log.derive_observed_events_with_status(
        runtime, devices, None, None)
    second_count = len([event for event in second
                        if event["event_type"] in state_types])
    assert second_count == 2


def test_system_log_derived_cache_invalidates_after_retention(tmp_path):
    path = tmp_path / "derived-retention.sqlite"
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
    finally:
        store.close()
    runtime = SimpleNamespace(
        queries=SimpleNamespace(path=str(path)),
        meter_queries=None, meters=(), ems_config=None)
    devices = [{"id": "inverter_home", "name": "ARI"}]
    state_types = ("inverter_operating_state_changed",
                   "inverter_grid_disconnected", "inverter_grid_connected")
    first, _truncated = system_log.derive_observed_events_with_status(
        runtime, devices, None, None)
    assert len([event for event in first
                if event["event_type"] in state_types]) == 1
    store = Store(path)
    try:
        store.cleanup_expired("2026-12-23T00:00:00+00:00",
                              batch_cycles=10, max_batches=10,
                              yield_seconds=0)
    finally:
        store.close()
    second, _truncated = system_log.derive_observed_events_with_status(
        runtime, devices, None, None)
    assert len([event for event in second
                if event["event_type"] in state_types]) == 0


def test_system_log_worker_logging_retention_failure_and_authorization_events(tmp_path, monkeypatch):
    import logging
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    runtime._ensure_system_log_runtime()
    try:
        def failing_worker(*args, **kwargs):
            raise RuntimeError("synthetic worker failure")
        monkeypatch.setattr("ari_sofar.web.application.run_worker", failing_worker)
        try:
            runtime._run(home)
            raise AssertionError("worker failure was not raised")
        except RuntimeError as exc:
            assert "synthetic worker failure" in str(exc)
        logger = logging.getLogger("ari_sofar")
        old_level = logger.level
        try:
            logger.setLevel(logging.INFO)
            logging.getLogger("ari_sofar.storage").info(
                "event=schema_migration applied=v8->v9 database=synthetic")
            logging.getLogger("ari_sofar.acquisition").error(
                "event=acquisition_storage_error device=%s error_class=%s",
                home.id, "OSError")
        finally:
            logger.setLevel(old_level)
        runtime.retention.state["last_error"] = "synthetic cleanup failure"
        runtime.retention.state["consecutive_failures"] = 2
        runtime.system_log.tick(runtime)
        runtime.retention.state["last_error"] = None
        runtime.retention.state["consecutive_failures"] = 0
        runtime.system_log.tick(runtime)
        assert runtime.system_log.flush(5.0)
    finally:
        if runtime._system_log_handler is not None:
            try:
                logging.getLogger("ari_sofar").removeHandler(runtime._system_log_handler)
            except Exception:
                pass
            runtime._system_log_handler = None

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # Authorization refusal recorded without leaking the attempted body.
            refused = await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"explicit_write_authorization": False})
            assert refused.status == 200
            payload = await (await client.get(
                "/api/v1/system-log", params={"page_size": 500})).json()
            events = payload["events"]
            by_type = {}
            for event in events:
                by_type.setdefault(event["event_type"], []).append(event)
            assert any(e["event_type"] == "worker_started" for e in events)
            assert by_type["worker_failure"][0]["severity"] == "CRITICAL"
            assert by_type["worker_failure"][0]["category"] == "acquisition"
            assert any(e["event_type"] == "worker_stopped" for e in events)
            assert by_type["storage_migration"][0]["category"] == "storage"
            assert by_type["storage_write_failure"][0]["category"] == "storage"
            assert by_type["retention_failure"][0]["category"] == "storage"
            assert by_type["retention_recovered"][0]["severity"] == "SUCCESS"
            assert any(e["event_type"] == "authorization_refused" for e in events)
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_inherits_retention_hours_and_enforces_size_budget(tmp_path):
    path = tmp_path / "high-volume.sqlite"
    recorder = SystemLogRecorder(
        path, retention_hours=1, max_size_mb=1, queue_size=512,
        aggregation_window_s=10.0)
    now = datetime.now(timezone.utc)
    # High-volume synthetic writes: ~832 x ~2 KiB crosses the 1 MB
    # SQLite+WAL+SHM budget and triggers bounded size checks automatically.
    payload_text = "x" * 1800
    for index in range(832):
        recorder.record(make_event(
            event_type=f"bulk_{index % 11}",
            message=f"High-volume event {index:04d}",
            category="communication" if index % 2 else "system",
            severity="WARNING" if index % 7 == 0 else "INFO",
            source="Application",
            metadata={"synthetic_payload": payload_text},
            timestamp_utc=(now - timedelta(seconds=832 - index)).isoformat()))
    assert recorder.flush(30.0)
    health = recorder.health()
    assert health["retention_hours"] == 1
    assert health["max_size_mb"] == 1
    assert health["max_size_bytes"] == 1024 * 1024
    usage = health["storage_bytes"]
    assert usage["total_bytes"] == (
        usage["main_bytes"] + usage["wal_bytes"] + usage["shm_bytes"])
    assert usage["total_bytes"] <= health["max_size_bytes"], health
    assert health["over_budget"] is False
    assert health["last_retention_result"] is not None
    assert health["last_retention_result"]["size_pruned_events"] > 0
    stored, truncated = SystemLogStore(path, read_only=True).list_events(limit=5000)
    assert not truncated
    assert 0 < len(stored) < 832
    # Newest events survive while the oldest are pruned from the budget.
    assert any(item["message"] == "High-volume event 0831" for item in stored)
    assert not any(item["message"] == "High-volume event 0000" for item in stored)
    # Repeated-event aggregation remains intact under the bounded store.
    first = recorder.record(make_event(
        event_type="repeatable", message="Repeated problem",
        category="communication", severity="WARNING", source="RS485",
        aggregation_key="budget:repeat"))
    second = recorder.record(make_event(
        event_type="repeatable", message="Repeated problem",
        category="communication", severity="WARNING", source="RS485",
        aggregation_key="budget:repeat"))
    assert first["event_id"] == second["event_id"]
    assert second["occurrence_count"] == 2
    assert recorder.flush(5.0)
    recorder.close()

    # Temporal retention inherits retention_hours and runs on service startup
    # (and every 15 minutes / on explicit lightweight checks).
    time_path = tmp_path / "inherited-retention.sqlite"
    writer = SystemLogStore(time_path)
    try:
        writer.append_event(make_event(
            event_type="expired", message="Expired event",
            category="system", severity="INFO", source="Application",
            timestamp_utc=(now - timedelta(hours=2)).isoformat()))
        writer.append_event(make_event(
            event_type="fresh", message="Fresh event",
            category="system", severity="INFO", source="Application",
            timestamp_utc=now.isoformat()))
    finally:
        writer.close()
    service = system_log.SystemLogService(
        time_path, retention_hours=1, max_size_mb=50)
    service.start()
    try:
        assert service.flush(10.0)
        store = SystemLogStore(time_path, read_only=True)
        try:
            remaining, _ = store.list_events(limit=100)
        finally:
            store.close()
        assert [item["event_type"] for item in remaining] == ["fresh"]
        assert service.health()["retention_hours"] == 1
        assert system_log.RETENTION_CHECK_INTERVAL_S == 900.0
    finally:
        service.close()


def test_system_log_temporal_retention_deletes_in_bounded_batches(tmp_path):
    path = tmp_path / "batched-retention.sqlite"
    store = SystemLogStore(path)
    now = datetime.now(timezone.utc)
    try:
        for index in range(1200):
            store.append_event(make_event(
                event_type="expired_event",
                message=f"Expired event {index}",
                category="system", severity="INFO", source="Application",
                timestamp_utc=(now - timedelta(hours=3, seconds=index)).isoformat()))
        store.append_event(make_event(
            event_type="fresh_event", message="Fresh event",
            category="system", severity="INFO", source="Application",
            timestamp_utc=now.isoformat()))
        result = store.enforce_limits(
            time_cutoff_utc=(now - timedelta(hours=1)).isoformat(),
            now_utc=now.isoformat())
        assert result["time_pruned_events"] == 1200
        assert result["time_prune_batches"] == 3
        assert result["time_prune_truncated"] is False
        assert result["stored_events"] == 1
        remaining, _ = store.list_events(limit=10)
        assert [item["event_type"] for item in remaining] == ["fresh_event"]
    finally:
        store.close()


def test_system_log_blocked_wal_checkpoint_stops_size_pruning_and_recovers(tmp_path):
    path = tmp_path / "blocked-checkpoint.sqlite"
    store = SystemLogStore(path)
    now = datetime.now(timezone.utc)
    payload = "x" * 1800
    try:
        for index in range(420):
            store.append_event(make_event(
                event_type=f"blocked_{index % 7}",
                message=f"Blocked checkpoint event {index:04d}",
                category="communication", severity="INFO", source="RS485",
                metadata={"synthetic_payload": payload},
                timestamp_utc=(now - timedelta(seconds=420 - index)).isoformat()))
        baseline = store.count()
        assert baseline == 420
        usage_before = store.storage_bytes()
        assert usage_before["wal_bytes"] > 0

        # A concurrent read-only SQLite snapshot prevents WAL truncation.
        reader = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            reader.execute("BEGIN")
            assert reader.execute(
                "SELECT count(*) FROM system_log_events").fetchone()[0] == baseline
            budget = 256 * 1024
            started = time.monotonic()
            blocked = store.enforce_limits(
                max_size_bytes=budget, now_utc=now.isoformat())
            elapsed = time.monotonic() - started
            assert elapsed < 2.0, elapsed
            assert blocked["wal_checkpoint_blocked"] is True
            assert blocked["reclaim_stopped_reason"] == "wal_checkpoint_blocked"
            assert blocked["size_pruned_events"] == 0
            assert blocked["time_pruned_events"] == 0
            assert blocked["stored_events"] == baseline
            assert blocked["budget_satisfied"] is False
            assert blocked["storage_after"]["total_bytes"] > budget
            assert blocked["storage_after"]["wal_bytes"] > 0
            # No recent event was deleted while WAL could not be truncated.
            assert store.count() == baseline
            newest, _ = store.list_events(limit=1)
            assert newest[0]["message"] == "Blocked checkpoint event 0419"
            assert store.storage_bytes()["total_bytes"] > budget
        finally:
            reader.commit()
            reader.close()

        # Once the reader releases its snapshot, the next check shrinks the
        # store to budget and keeps the newest events.
        recovered = store.enforce_limits(
            max_size_bytes=budget, now_utc=now.isoformat())
        assert recovered["wal_checkpoint_blocked"] is False
        assert recovered["reclaim_stopped_reason"] is None
        assert recovered["size_pruned_events"] > 0
        assert recovered["budget_satisfied"] is True
        assert recovered["storage_after"]["total_bytes"] <= budget
        assert recovered["storage_after"]["wal_bytes"] == 0
        assert 0 < recovered["stored_events"] < baseline
        newest, _ = store.list_events(limit=1)
        assert newest[0]["message"] == "Blocked checkpoint event 0419"
        oldest = store.db.execute(
            "SELECT message FROM system_log_events ORDER BY timestamp_utc,seq LIMIT 1"
        ).fetchone()[0]
        assert oldest != "Blocked checkpoint event 0000"
    finally:
        store.close()


def test_system_log_concurrent_readers_and_websocket_clients_recover(tmp_path):
    app, home, lab, production = _service(tmp_path)
    settings = replace(app[RUNTIME].settings, retention_hours=6,
                       system_log_max_size_mb=1)
    overview_app = create_app(settings, {}, str(production),
                              start_workers=False)
    runtime = overview_app[RUNTIME]
    with sqlite3.connect(production) as db:
        cycles_before = db.execute("SELECT count(*) FROM cycles").fetchone()[0]
        measurements_before = db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0]
    baseline_count = 0
    peak_total = 0
    recovered_total = 0

    async def run():
        nonlocal baseline_count, peak_total, recovered_total
        client = TestClient(TestServer(overview_app))
        await client.start_server()
        try:
            runtime.system_log.record_event(make_event(
                event_type="baseline", message="Baseline operational event",
                category="system", severity="INFO", source="Application"))
            assert runtime.system_log.flush(5.0)
            baseline_count = runtime.system_log.health()["stored_events"]
            # Two live WebSocket clients concurrently receive sustained events.
            clients = [await client.ws_connect("/ws/v1/system-log")
                       for _ in range(2)]
            for ws in clients:
                status = await ws.receive_json(timeout=5)
                assert status["type"] == "status"
                assert status["read_only"] is True
            stats = [{"event": 0, "event_update": 0, "overflow": 0,
                      "health": 0} for _ in clients]

            async def drain(ws, counter):
                try:
                    while True:
                        message = await ws.receive_json(timeout=30)
                        kind = message.get("type")
                        if kind in counter:
                            counter[kind] += 1
                except (asyncio.CancelledError, asyncio.TimeoutError,
                        ConnectionError, RuntimeError):
                    pass

            drains = [asyncio.create_task(drain(ws, counter))
                      for ws, counter in zip(clients, stats)]
            # Hold a read-only SQLite snapshot on the System Log store while
            # high-volume events arrive.
            reader = sqlite3.connect(
                f"{Path(runtime.system_log.path).resolve().as_uri()}?mode=ro",
                uri=True, timeout=5)
            reader.execute("BEGIN")
            assert reader.execute(
                "SELECT count(*) FROM system_log_events").fetchone()[0] == baseline_count
            payload = "y" * 1800
            now = datetime.now(timezone.utc)
            started = time.monotonic()
            try:
                for offset in range(0, 800, 100):
                    def record_chunk(start_index):
                        for index in range(start_index, start_index + 100):
                            runtime.system_log.record_event(make_event(
                                event_type=f"sustained_{index % 9}",
                                message=f"Sustained operational event {index:04d}",
                                category="communication",
                                severity="INFO", source="RS485",
                                metadata={"synthetic_payload": payload},
                                timestamp_utc=(now - timedelta(
                                    seconds=800 - index)).isoformat()))
                    await asyncio.to_thread(record_chunk, offset)
                    await asyncio.sleep(0.01)
                runtime.system_log.prune_now(now)
                assert await asyncio.to_thread(runtime.system_log.flush, 15.0)
                elapsed = time.monotonic() - started
                assert elapsed < 5.0, elapsed
                health = runtime.system_log.health()
                peak = health["storage_bytes"]
                peak_total = peak["total_bytes"]
                assert health["over_budget"] is True
                assert health["stored_events"] == baseline_count + 800
                retention = health["last_retention_result"]
                assert retention is not None
                assert retention["wal_checkpoint_blocked"] is True
                assert retention["size_pruned_events"] == 0
                assert retention["stored_events"] == baseline_count + 800
                # Verify no recent event was lost during blocked-checkpoint checks.
                log_store = SystemLogStore(runtime.system_log.path, read_only=True)
                try:
                    rows = log_store.db.execute(
                        "SELECT message FROM system_log_events "
                        "WHERE message=?",
                        ("Sustained operational event 0799",)).fetchall()
                    assert len(rows) == 1
                    assert log_store.count() == baseline_count + 800
                finally:
                    log_store.close()
            finally:
                reader.commit()
                reader.close()

            # Release the reader and verify truncation/recovery to the budget.
            runtime.system_log.prune_now(now)
            assert await asyncio.to_thread(runtime.system_log.flush, 15.0)
            recovered = runtime.system_log.health()
            recovered_total = recovered["storage_bytes"]["total_bytes"]
            assert recovered["over_budget"] is False
            assert recovered_total <= recovered["max_size_bytes"]
            assert recovered["storage_bytes"]["wal_bytes"] == 0
            assert 0 < recovered["stored_events"] < baseline_count + 800
            assert recovered["stored_events"] <= recovered["max_size_bytes"] // 1200 + 50
            assert recovered["last_retention_result"]["size_pruned_events"] > 0
            log_store = SystemLogStore(runtime.system_log.path, read_only=True)
            try:
                rows = log_store.db.execute(
                    "SELECT message FROM system_log_events WHERE message=?",
                    ("Sustained operational event 0799",)).fetchall()
                assert len(rows) == 1
            finally:
                log_store.close()
            await asyncio.sleep(0.05)
            for task in drains:
                task.cancel()
            await asyncio.gather(*drains, return_exceptions=True)
            # Both clients received live delivery; bounded queues may also
            # surface overflow notices without affecting writing or acquisition.
            assert all(sum(counter.values()) > 0 for counter in stats)
            for ws in clients:
                await ws.close()
        finally:
            await client.close()

    asyncio.run(run())
    assert peak_total > 1024 * 1024
    assert recovered_total <= 1024 * 1024
    assert runtime.system_log.health()["storage_error"] is None
    with sqlite3.connect(production) as db:
        assert db.execute("SELECT count(*) FROM cycles").fetchone()[0] == cycles_before
        assert db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0] == measurements_before


def test_system_log_storage_overview_inherits_config_and_is_read_only(tmp_path):
    # Config parsing: no duplicate retention key is required; System Log
    # retention inherits retention_hours and the optional size budget defaults
    # to 50 MB.
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    database = config_dir / "measurement.sqlite"
    config = config_dir / "config.toml"
    config.write_text(
        f'database = "{database}"\n'
        'retention_hours = 6\n'
        'system_log_max_size_mb = 50\n'
        'devices = []\n')
    parsed = load_settings(config)
    assert parsed.retention_hours == 6
    assert parsed.system_log_max_size_mb == 50
    assert not hasattr(parsed, "system_log_retention_days")
    config.write_text(
        f'database = "{database}"\n'
        'retention_hours = 6\n'
        'devices = []\n')
    assert load_settings(config).system_log_max_size_mb == 50

    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    _create_audit(audit_path)
    settings = replace(app[RUNTIME].settings, retention_hours=6,
                       system_log_max_size_mb=50)
    overview_app = create_app(settings, {}, str(production),
                              start_workers=False)
    runtime = overview_app[RUNTIME]
    assert runtime.system_log.retention_hours == 6
    assert runtime.system_log.max_size_mb == 50
    runtime.system_log.record_event(make_event(
        event_type="overview_test", message="Overview operational event",
        category="system", severity="INFO", source="Application"))
    assert runtime.system_log.flush(5.0)
    audit_before = audit_path.read_bytes()
    with sqlite3.connect(production) as db:
        cycles_before = db.execute("SELECT count(*) FROM cycles").fetchone()[0]
        measurements_before = db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0]

    async def run():
        client = TestClient(TestServer(overview_app))
        await client.start_server()
        try:
            before_files = {path.name for path in tmp_path.iterdir() if path.is_file()}
            response = await client.get("/api/v1/storage/overview")
            assert response.status == 200
            payload = await response.json()
            alias = await client.get("/api/v1/system-log/storage")
            assert alias.status == 200
            assert (await alias.json())["contract"] == "storage_overview_v1"
            assert payload["contract"] == "storage_overview_v1"
            assert payload["read_only"] is True
            assert payload["retention"]["measurement_retention_hours"] == 6
            assert payload["retention"]["system_log_retention_hours"] == 6
            assert payload["retention"][
                "system_log_inherits_measurement_retention"] is True
            assert payload["retention"]["system_log_max_size_mb"] == 50
            assert payload["retention"]["system_log_max_size_bytes"] == 50 * 1024 * 1024
            assert payload["safety"]["measurement_records_duplicated"] is False
            assert payload["safety"][
                "automatic_archives_or_backups_created"] is False
            assert payload["safety"][
                "system_log_retention_deletes_only_operational_events"] is True
            assert payload["safety"]["control_audit_immutable_not_deleted"] is True
            assert payload["filesystem"]["available_bytes"] > 0
            assert payload["filesystem"]["total_bytes"] >= \
                payload["filesystem"]["available_bytes"]

            def expected_usage(path):
                main = Path(path)
                wal = Path(str(path) + "-wal")
                shm = Path(str(path) + "-shm")
                sizes = [item.stat().st_size if item.is_file() else 0
                         for item in (main, wal, shm)]
                return sizes, sum(sizes)

            for key, db_path in (
                    ("measurement_database", production),
                    ("system_log_database", runtime.system_log.path),
                    ("control_audit_database", audit_path)):
                sizes, total = expected_usage(db_path)
                entry = payload[key]
                assert [entry["main_bytes"], entry["wal_bytes"],
                        entry["shm_bytes"]] == sizes
                assert entry["total_bytes"] == total
            database_keys = (
                "measurement_database", "ems_research_database",
                "system_log_database", "control_audit_database")
            assert payload["ems_research_database"]["exists"] is False
            assert payload["ems_research_database"]["role"] == "ems_research"
            assert payload["ems_research_database"]["automatic_pruning"] is False
            for key in database_keys:
                entry = payload[key]
                assert entry["allocated_main_bytes"] == entry["main_bytes"]
                assert entry["filesystem_footprint_bytes"] == entry["total_bytes"]
                assert "estimated_occupied_bytes" in entry
                assert "automatic_pruning" in entry
                assert "retention" in entry
            assert payload["wal_shm"]["wal_bytes"] == sum(
                payload[key]["wal_bytes"] for key in database_keys)
            assert payload["wal_shm"]["shm_bytes"] == sum(
                payload[key]["shm_bytes"] for key in database_keys)
            assert payload["totals"]["total_bytes"] == sum(
                payload[key]["total_bytes"] for key in database_keys)
            assert payload["totals"]["monitored_database_count"] == 4
            assert payload["system_log_database"]["stored_events"] >= 1
            assert payload["system_log_database"]["retention_hours"] == 6
            assert payload["system_log_database"]["max_size_mb"] == 50
            assert payload["physical_growth"]["status"] == "collecting"
            assert payload["estimated_growth_per_hour_bytes"] is None
            assert payload["estimated_steady_state_bytes"] is None
            assert payload["logical_generation"]["status"] == "unavailable"
            assert payload["safety"]["growth_observations_persisted"] is False
            assert payload["safety"]["database_files_created"] is False
            assert payload["control_audit_database"]["immutable_not_auto_pruned"] is True
            after_files = {path.name for path in tmp_path.iterdir() if path.is_file()}
            assert after_files == before_files  # no archive/backup/export created
            post = await client.post("/api/v1/storage/overview", json={})
            assert post.status == 405
            # System Log store contains only operational tables, no measurement rows.
            with sqlite3.connect(runtime.system_log.path) as log_db:
                tables = {row[0] for row in log_db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
            assert "system_log_events" in tables
            assert not ({"measurements", "cycles", "blocks"} & tables)
            # Time/size retention never deletes audit or measurement evidence.
            runtime.system_log.prune_now(datetime.now(timezone.utc))
            assert runtime.system_log.flush(5.0)
        finally:
            await client.close()

    asyncio.run(run())
    assert audit_path.read_bytes() == audit_before
    with sqlite3.connect(production) as db:
        assert db.execute("SELECT count(*) FROM cycles").fetchone()[0] == cycles_before
        assert db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0] == measurements_before


def test_system_log_websocket_live_events_updates_and_no_device_requests(tmp_path):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    with sqlite3.connect(production) as db:
        cycles_before = db.execute("SELECT count(*) FROM cycles").fetchone()[0]
        measurements_before = db.execute("SELECT count(*) FROM measurements").fetchone()[0]

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            ws = await client.ws_connect("/ws/v1/system-log")
            status = await ws.receive_json(timeout=5)
            assert status["type"] == "status"
            assert status["read_only"] is True
            assert status["contract"] == "system_log_stream_v1"
            runtime.system_log.record_event(make_event(
                event_type="live_event", message="Live event arrived",
                category="communication", severity="WARNING",
                source="RS485", device_id=home.id,
                aggregation_key="live:test"))
            message = await ws.receive_json(timeout=5)
            assert message["type"] == "event"
            event = message["event"]
            assert event["message"] == "Live event arrived"
            assert event["occurrence_count"] == 1
            runtime.system_log.record_event(make_event(
                event_type="live_event", message="Live event arrived",
                category="communication", severity="WARNING",
                source="RS485", device_id=home.id,
                aggregation_key="live:test"))
            update = await ws.receive_json(timeout=5)
            assert update["type"] == "event_update"
            assert update["event"]["event_id"] == event["event_id"]
            assert update["event"]["occurrence_count"] == 2
            await ws.close()
            # New connection/reconnection receives stable status and can query history.
            ws2 = await client.ws_connect("/ws/v1/system-log")
            status2 = await ws2.receive_json(timeout=5)
            assert status2["type"] == "status"
            await ws2.close()
            runtime.system_log.flush(5.0)
            history = await (await client.get(
                "/api/v1/system-log", params={"search": "live_event"})).json()
            assert history["total"] == 1
            assert history["events"][0]["occurrence_count"] == 2
        finally:
            await client.close()

    asyncio.run(run())
    with sqlite3.connect(production) as db:
        assert db.execute("SELECT count(*) FROM cycles").fetchone()[0] == cycles_before
        assert db.execute(
            "SELECT count(*) FROM measurements").fetchone()[0] == measurements_before


def test_system_log_config_comparison_ignores_scalar_structured_wrapper(tmp_path):
    app, home, lab, production = _service(tmp_path)
    now = datetime.now(timezone.utc)
    store = Store(production)
    try:
        def structured(value):
            return {"fields": {"energy_storage_mode": {
                "parameter_id": "energy_storage_mode", "address": 0x1110,
                "raw_words": [value], "value": value, "unit": "mode"}}}

        _add_aux(store, home.id, now - timedelta(seconds=40),
                 "diagnostics_energy_storage_mode", [
                     ("energy_storage_mode", 0x1110, 1, (3,), structured(3), "success")])
        # Scalar representation of the same decoded value must not be a change.
        _add_aux(store, home.id, now - timedelta(seconds=30),
                 "diagnostics_energy_storage_mode", [
                     ("energy_storage_mode", 0x1110, 1, (3,), 3, "success")])
        # Structured representation with same value and raw words again.
        _add_aux(store, home.id, now - timedelta(seconds=20),
                 "diagnostics_energy_storage_mode", [
                     ("energy_storage_mode", 0x1110, 1, (3,), structured(3), "success")])
        # Genuine decoded change must still notify.
        _add_aux(store, home.id, now - timedelta(seconds=10),
                 "diagnostics_energy_storage_mode", [
                     ("energy_storage_mode", 0x1110, 1, (4,), 4, "success")])
    finally:
        store.close()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get("/api/v1/system-log", params={
                "page_size": 500,
                "start": (now - timedelta(minutes=2)).isoformat(),
                "end": (now + timedelta(seconds=5)).isoformat(),
            })
            payload = await response.json()
            mode_events = [event for event in payload["events"]
                           if event["event_type"] == "inverter_operating_mode_changed"]
            genuine = [event for event in mode_events
                       if event["previous_value"] == 3 and
                       event["observed_value"] == 4]
            assert len(genuine) == 1
            assert not any(event["previous_value"] == 3 and
                           event["observed_value"] == 3 for event in mode_events)
            event = genuine[0]
            assert event["verification_status"] == "observed_readback"
            assert event["metadata"]["raw_words"] == [4]
            assert event["metadata"]["raw_value_evidence"] is not None
            assert event["metadata"]["comparison_basis"] == \
                "canonical_decoded_value_ignores_scalar_vs_structured_wrapper"
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_distinguishes_serial_gateway_snapshot_ssh_and_viewer_failures(
        tmp_path):
    serial_snapshot = classify_transport_failure(
        "shared_snapshot", "timeout",
        "SharedSnapshotTransportError: TransportTimeoutError: Modbus RTU response timeout after 1 s")
    assert serial_snapshot["source"] == "Serial"
    assert serial_snapshot["failure_layer"] == "serial"
    assert serial_snapshot["transport_path"] == "shared_snapshot_to_local_gateway"
    snapshot_failure = classify_transport_failure(
        "shared_snapshot", "snapshot_unavailable", "snapshot request timeout: timed out")
    assert snapshot_failure["source"] == "Snapshot"
    assert snapshot_failure["failure_layer"] == "snapshot"
    gateway_via_snapshot = classify_transport_failure(
        "shared_snapshot", "gateway_unavailable",
        "SharedSnapshotTransportError: TransportGatewayUnavailableError: Gateway unavailable: BrokenPipeError")
    assert gateway_via_snapshot["source"] == "Gateway"
    assert gateway_via_snapshot["failure_layer"] == "gateway"
    loopback_device = SimpleNamespace(address="127.0.0.1")
    ssh_failure = classify_transport_failure(
        "remote_rtu", "connection_lost",
        "RemoteDisconnected: remote end closed connection", device=loopback_device)
    assert ssh_failure["source"] == "SSH tunnel"
    assert ssh_failure["failure_layer"] == "ssh"
    serial_labor = classify_transport_failure(
        "remote_rtu", "timeout", "Modbus RTU response timeout after 1 s",
        device=SimpleNamespace(address="127.0.0.1"))
    assert serial_labor["source"] == "Serial"
    assert serial_labor["failure_layer"] == "serial"
    gateway_labor = classify_transport_failure(
        "remote_rtu", "gateway_busy", "Gateway busy")
    assert gateway_labor["source"] == "Gateway"
    assert gateway_labor["category"] == "gateway_transport"

    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    # Inject a failing Viewer route to exercise the Viewer failure middleware.
    async def viewer_failure_route(_request):
        raise RuntimeError("synthetic viewer internal failure")

    app.router.add_get("/api/v1/viewer-synthetic-failure", viewer_failure_route)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get("/api/v1/viewer-synthetic-failure")
            assert response.status == 500
            assert runtime.system_log.flush(5.0)
            payload = await (await client.get("/api/v1/system-log", params={
                "page_size": 200, "source": "Viewer"})).json()
            viewer_events = [event for event in payload["events"]
                             if event["event_type"] == "viewer_request_failed"]
            assert viewer_events
            assert viewer_events[0]["source"] == "Viewer"
            assert viewer_events[0]["category"] == "viewer"
            assert viewer_events[0]["severity"] == "ERROR"
            assert "HTTP 500" in viewer_events[0]["message"]
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_retained_remote_events_dedupe_reception_filters_and_export(
        tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    local_events = [
        {
            "sequence": 10, "timestamp": "2026-12-26T08:00:00+00:00",
            "event": "block_communication_changed", "severity": "warning",
            "hash": "a" * 64, "prev_hash": "0" * 64,
            "contract": "ari_sofar_ems_controller_shadow_v1",
            "service_version": "test",
            "details": {
                "device_id": home.id, "block": "pv", "address": 0x0584,
                "previous_outcome": "success", "outcome": "communication_error",
                "error_category": "timeout",
                "error": "Modbus RTU response timeout after 1 s",
                "generated_at": "2026-12-26T08:00:00+00:00",
                "response_received_at": "2026-12-26T08:00:00.900000+00:00",
            },
        },
        {
            "sequence": 11, "timestamp": "2026-12-26T08:00:03+00:00",
            "event": "block_communication_changed", "severity": "warning",
            "hash": "b" * 64, "prev_hash": "a" * 64,
            "details": {
                "device_id": home.id, "block": "pv", "address": 0x0584,
                "previous_outcome": "success", "outcome": "communication_error",
                "error_category": "timeout",
                "error": "Modbus RTU response timeout after 1 s",
                "generated_at": "2026-12-26T08:00:03+00:00",
                "response_received_at": "2026-12-26T08:00:03.900000+00:00",
            },
        },
        {
            "sequence": 12, "timestamp": "2026-12-26T08:01:00+00:00",
            "event": "state_or_protection_changed", "severity": "warning",
            "hash": "c" * 64, "details": {
                "device_id": home.id, "block": "bms_alarms", "address": 0x9016,
                "previous_raw_words": [0, 0], "raw_words": [4, 0],
                "generated_at": "2026-12-26T08:01:00+00:00",
                "response_received_at": "2026-12-26T08:01:00+00:00",
            },
        },
        {
            "sequence": 13, "timestamp": "2026-12-26T08:02:00+00:00",
            "event": "pcu_investigation_queued", "severity": "info",
            "hash": "d" * 64, "details": {
                "device_id": home.id, "transaction_id": "synthetic-pcu",
                "offline": True,
            },
        },
        {
            "sequence": 14, "timestamp": "2026-12-26T08:03:00+00:00",
            "event": "ownership_acquired_for_control", "severity": "info",
            "hash": "e" * 64, "details": {
                "mode": "autonomous_control",
                "owner_id": "ems-autonomous:inverter_home:1",
                "reason": "autonomous supervision lease renewal",
            },
        },
        {
            "sequence": 15, "timestamp": "2026-12-26T08:03:10+00:00",
            "event": "ownership_acquired_for_control", "severity": "info",
            "hash": "f" * 64, "details": {
                "mode": "autonomous_control",
                "owner_id": "ems-autonomous:inverter_home:1",
                "reason": "autonomous supervision lease renewal",
            },
        },
        {
            "sequence": 16, "timestamp": "2026-12-26T08:04:00+00:00",
            "event": "pcu_commissioning_run", "severity": "info",
            "hash": "1" * 64, "details": {
                "device_id": home.id, "operation": "run", "outcome": "success",
                "ok": True, "restoration_verified": True,
            },
        },
    ]
    ems_events = [
        {
            "sequence": 5, "timestamp": "2026-12-26T07:59:00+00:00",
            "event": "communication_lost", "severity": "warning",
            "hash": "2" * 64, "details": {
                "device_id": home.id, "category": "snapshot_unavailable",
                "message": "snapshot unavailable: Connection refused",
                "consecutive_failures": 1,
            },
        },
        {
            "sequence": 6, "timestamp": "2026-12-26T08:04:30+00:00",
            "event": "desired_configuration_updated", "severity": "info",
            "hash": "3" * 64, "details": {
                "device_id": home.id, "previous": {"gdes_w": 0, "blo_w": 100, "bup_w": 400},
                "desired": {"gdes_w": 50, "blo_w": 100, "bup_w": 400},
                "message": "Shadow desired reference updated: shadow-only, no inverter writes",
            },
        },
    ]

    class FakeSnapshotClient:
        def __init__(self, *args, **kwargs):
            pass

        def fetch_events(self, *, limit=1000, **_kwargs):
            assert limit == 1000
            return {"contract": "ari_sofar_local_acquisition_snapshot_v1",
                    "read_only": True, "events": local_events}

        def close(self):
            pass

    monkeypatch.setattr("ari_sofar.local_acquisition.client.SnapshotClient",
                        FakeSnapshotClient)
    monkeypatch.setattr(system_log, "_local_snapshot_interface_for_events",
                        lambda _device: SimpleNamespace(token_file="/synthetic/token",
                                                        address="127.0.0.1",
                                                        port=18082, use_tls=False,
                                                        ca_file=None,
                                                        network_timeout_s=1.0))

    class FakeEmsProxy:
        config = SimpleNamespace(enabled=True)

        def events_payload(self, *, limit=1000):
            assert limit == 1000
            return {"online": True, "events": ems_events, "count": len(ems_events)}

    runtime.ems_controller_proxy = FakeEmsProxy()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get("/api/v1/system-log", params={
                "start": "2026-12-26T07:00:00Z",
                "end": "2026-12-26T09:00:00Z",
                "page_size": 500,
            })
            assert response.status == 200
            payload = await response.json()
            events = payload["events"]
            by_type = {}
            for event in events:
                by_type.setdefault(event["event_type"], []).append(event)

            timeout = by_type["communication_timeout"][0]
            assert timeout["event_id"].startswith(
                "omarchy_local_acquisition:inverter_home:10:")
            assert timeout["source"] == "Serial"
            assert timeout["timestamp_utc"].startswith("2026-12-26T08:00:00")
            assert timeout["observation_timestamp"].startswith(
                "2026-12-26T08:00:00.900")
            assert timeout["ingestion_timestamp"] != timeout["timestamp_utc"]
            assert timeout["occurrence_count"] == 2
            assert "repeated 2 times" in timeout["message"]
            assert timeout["metadata"]["failure_layer"] == "serial"

            alarm = by_type["bms_alarm_word_changed"][0]
            assert alarm["source"] == "BMS"
            assert alarm["category"] == "battery_bms"
            assert alarm["observed_value"] == [4, 0]
            assert alarm["details"]["remote_details"]["raw_words"] == [4, 0]

            pcu_queued = by_type["pcu_investigation_queued"][0]
            assert pcu_queued["category"] == "pcu"
            assert pcu_queued["source"] == "PCU acquisition"
            pcu_commissioning = by_type["pcu_commissioning_run"][0]
            assert pcu_commissioning["source"] == "PCU commissioning"
            assert pcu_commissioning["category"] == "pcu"

            renewals = by_type["local_acquisition_lease_renewal"]
            assert len(renewals) == 1
            assert renewals[0]["severity"] == "DEBUG"
            assert renewals[0]["occurrence_count"] == 2

            ems_comm = by_type["ems_controller_communication_lost"][0]
            assert ems_comm["source"] == "Snapshot"
            assert ems_comm["category"] == "communication"
            desired = by_type["ems_controller_desired_configuration_updated"][0]
            assert desired["source"] == "EMS controller"
            assert desired["category"] == "control"
            assert desired["observed_value"]["gdes_w"] == 50

            statuses = {item["source"]: item for item in payload["source_status"]}
            assert statuses["omarchy_local_acquisition"]["status"] == "available"
            assert statuses["ems_controller"]["status"] == "available"
            assert statuses["pcu_acquisition_commissioning"]["event_count"] >= 2
            assert statuses["gateway_internal_log"]["status"] == "limited_history"
            assert any(gap["source"] == "gateway_internal_log"
                       for gap in payload["history_gaps"])

            # Source and device filters work across projected remote sources.
            filtered = await (await client.get(
                "/api/v1/system-log",
                params={"source": "BMS", "start": "2026-12-26T07:00:00Z",
                        "end": "2026-12-26T09:00:00Z"})).json()
            assert [event["event_type"] for event in filtered["events"]] == [
                "bms_alarm_word_changed"]
            ems_filtered = await (await client.get(
                "/api/v1/system-log",
                params={"source": "EMS controller", "start": "2026-12-26T07:00:00Z",
                        "end": "2026-12-26T09:00:00Z"})).json()
            assert len(ems_filtered["events"]) == 1
            # Export includes all available sources (remote + persisted).
            exported = await client.get("/api/v1/system-log", params={
                "format": "jsonl", "start": "2026-12-26T07:00:00Z",
                "end": "2026-12-26T09:00:00Z"})
            assert exported.status == 200
            rows = [json.loads(line) for line in
                    (await exported.text()).splitlines() if line.strip()]
            exported_sources = {row["source"] for row in rows}
            assert {"Serial", "BMS", "PCU acquisition", "PCU commissioning",
                    "Snapshot", "EMS controller"}.issubset(exported_sources)
            exported_ids = {row["event_id"] for row in rows}
            assert len(exported_ids) == len(rows)  # dedupe stable IDs
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_explicitly_reports_unavailable_remote_history_gaps(
        tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]

    class FailingSnapshotClient:
        def __init__(self, *args, **kwargs):
            pass

        def fetch_events(self, **_kwargs):
            raise ConnectionError("synthetic snapshot tunnel unavailable")

        def close(self):
            pass

    monkeypatch.setattr("ari_sofar.local_acquisition.client.SnapshotClient",
                        FailingSnapshotClient)
    monkeypatch.setattr(system_log, "_local_snapshot_interface_for_events",
                        lambda _device: SimpleNamespace(token_file="/synthetic/token",
                                                        address="127.0.0.1",
                                                        port=18082, use_tls=False,
                                                        ca_file=None,
                                                        network_timeout_s=1.0))

    class OfflineEmsProxy:
        config = SimpleNamespace(enabled=True)

        def events_payload(self, *, limit=1000):
            return {"online": False,
                    "error": {"category": "timeout",
                              "message": "synthetic controller offline"},
                    "events": []}

    runtime.ems_controller_proxy = OfflineEmsProxy()
    runtime.system_log.record_event(make_event(
        event_type="local_viewer_event", message="Local Viewer event preserved",
        category="system", severity="INFO", source="Application"))
    assert runtime.system_log.flush(5.0)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get("/api/v1/system-log",
                                              params={"page_size": 200})).json()
            statuses = {item["source"]: item for item in payload["source_status"]}
            assert statuses["omarchy_local_acquisition"]["status"] == "unavailable"
            assert "snapshot tunnel unavailable" in (
                statuses["omarchy_local_acquisition"]["error"] or "")
            assert statuses["ems_controller"]["status"] == "unavailable"
            assert "controller offline" in (
                statuses["ems_controller"]["error"] or "")
            gaps = payload["history_gaps"]
            gap_sources = {gap["source"] for gap in gaps
                           if gap["severity"] == "warning"}
            assert {"omarchy_local_acquisition", "ems_controller"}.issubset(gap_sources)
            # Local persisted history remains available and is not fabricated away.
            assert any(event["event_type"] == "local_viewer_event"
                       for event in payload["events"])
        finally:
            await client.close()

    asyncio.run(run())


def test_event_log_retained_cursors_and_routine_lease_renewal_suppression(tmp_path):
    from ari_sofar.ems_controller.events import EventLog
    from ari_sofar.local_acquisition.ownership import AcquisitionOwnership

    log = EventLog(tmp_path / "events", fsync=False)
    for index in range(4):
        log.append("synthetic_event", details={"index": index})
    assert [row["sequence"] for row in log.read(limit=2)] == [3, 4]
    assert [row["sequence"] for row in log.read(limit=10, after_sequence=1)] == [2, 3, 4]
    assert [row["sequence"] for row in log.read(limit=10, before_sequence=3)] == [1, 2]
    assert [row["sequence"] for row in log.read(limit=2, newest_first=True)] == [4, 3]

    # The local owner suppresses repeated same-lease renewal noise while still
    # emitting initial ownership acquisition and real handover changes.
    from test_shared_acquisition import FakeClock, FakeReadTransport
    from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
    from ari_sofar.local_acquisition.config import load_local_acquisition_config
    from test_shared_acquisition import _write_local_config
    clock = FakeClock()
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    owner = LocalAcquisitionOwner(
        load_local_acquisition_config(_write_local_config(owner_dir)),
        transport=FakeReadTransport(), clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        owner.acquire_control_ownership(
            "autonomous_control", "ems-test:1", ttl_s=30.0,
            reason="initial acquisition")
        owner.acquire_control_ownership(
            "autonomous_control", "ems-test:1", ttl_s=30.0,
            reason="autonomous supervision lease renewal")
        owner.acquire_control_ownership(
            "autonomous_control", "ems-test:1", ttl_s=30.0,
            reason="autonomous supervision lease renewal")
        rows = owner.event_log.read(limit=50)
        acquired = [row for row in rows
                    if row["event"] == "ownership_acquired_for_control"]
        assert len(acquired) == 1
        assert acquired[0]["details"]["reason"] == "initial acquisition"
        owner.release_control_ownership("ems-test:1", "autonomous_control")
    finally:
        owner.close()


def test_system_log_recovery_success_and_clean_error_display_preserve_raw_detail():
    from ari_sofar.control.system_log import (
        _project_local_acquisition_events, display_transport_error_text,
    )
    from types import SimpleNamespace

    raw_error = (
        "TransportTimeoutError: TransportTimeoutError: Modbus RTU response "
        "timeout after 1 s [raw_bytes_hex=]")
    rows = [
        {
            "sequence": 1, "timestamp": "2026-12-26T11:11:08.105461+00:00",
            "event": "block_communication_changed", "severity": "warning",
            "hash": "a" * 64, "prev_hash": "0" * 64,
            "contract": "ari_sofar_ems_controller_shadow_v1",
            "service_version": "0.11.0",
            "details": {
                "device_id": "inverter_home", "block": "load_total",
                "address": 0x0504, "previous_outcome": "success",
                "outcome": "communication_error",
                "error_category": "timeout", "error": raw_error,
                "generated_at": "2026-12-26T11:11:08.105461+00:00",
                "response_received_at": "2026-12-26T11:11:08.097105+00:00",
            },
        },
        {
            "sequence": 2, "timestamp": "2026-12-26T11:11:09.931683+00:00",
            "event": "block_communication_changed", "severity": "info",
            "hash": "b" * 64, "prev_hash": "a" * 64,
            "contract": "ari_sofar_ems_controller_shadow_v1",
            "service_version": "0.11.0",
            "details": {
                "device_id": "inverter_home", "block": "load_total",
                "address": 0x0504, "previous_outcome": "communication_error",
                "outcome": "success", "error_category": None, "error": None,
                "generated_at": "2026-12-26T11:11:09.931683+00:00",
                "response_received_at": "2026-12-26T11:11:09.539591+00:00",
            },
        },
    ]
    device = SimpleNamespace(id="inverter_home", name="ARI")
    projected = _project_local_acquisition_events(
        rows, device, received_at=lambda _event_id: "2026-12-26T11:11:10+00:00")
    failure, recovery = projected
    assert failure["severity"] == "WARNING"
    assert failure["event_type"] == "communication_timeout"
    assert failure["message"] == (
        "load_total communication changed: success → communication_error · "
        "Modbus RTU response timeout after 1 s")
    assert "TransportTimeoutError" not in failure["message"]
    assert "TransportTimeoutError: TransportTimeoutError" in \
        failure["metadata"]["error"]
    assert failure["details"]["remote_details"]["error"] == raw_error
    assert recovery["severity"] == "SUCCESS"
    assert recovery["event_type"] == "communication_restored"
    assert "recovered" not in recovery["message"]
    assert "restored" in recovery["message"]
    assert display_transport_error_text(
        "SharedSnapshotTransportError: TransportTimeoutError: "
        "TransportTimeoutError: Modbus RTU response timeout after 1 s "
        "[raw_bytes_hex=]") == "Modbus RTU response timeout after 1 s"
    from ari_sofar.control.system_log import clean_display_message
    assert clean_display_message(
        "Serial Serial response timeout at 0x0504: "
        "SharedSnapshotTransportError: TransportTimeoutError: "
        "TransportTimeoutError: Modbus RTU response timeout after 1 s "
        "[raw_bytes_hex=]", "Serial") == (
        "Serial response timeout at 0x0504: Modbus RTU response timeout "
        "after 1 s")


def test_system_log_transport_event_removes_source_and_exception_duplication(tmp_path):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    from types import SimpleNamespace
    from ari_sofar.measurements import BlockResult
    started = datetime.now(timezone.utc)
    raw_error = (
        "SharedSnapshotTransportError: TransportTimeoutError: "
        "TransportTimeoutError: Modbus RTU response timeout after 1 s "
        "[raw_bytes_hex=]")
    failed = BlockResult("load_total", 0x0504, 1, started, started, 1034.0,
                         None, "communication_error", raw_error,
                         error_category="timeout")
    device = SimpleNamespace(id="inverter_home", name="ARI",
                             transport="shared_snapshot")
    runtime._record_cycle_system_events(device, "cycle-x", [failed], False, {})
    assert runtime.system_log.flush(5.0)

    import asyncio
    from aiohttp.test_utils import TestServer, TestClient

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get(
                "/api/v1/system-log", params={"page_size": 100})).json()
            events = [item for item in payload["events"]
                      if item["event_type"] == "communication_timeout"]
            assert events
            event = events[0]
            assert event["source"] == "Serial"
            assert event["message"] == (
                "Serial response timeout at 0x0504: Modbus RTU response "
                "timeout after 1 s")
            assert "Serial Serial" not in event["message"]
            assert "TransportTimeoutError" not in event["message"]
            assert event["metadata"]["error"] == raw_error
            assert event["metadata"]["display_error"] == \
                "Modbus RTU response timeout after 1 s"
            assert event["metadata"]["technical_error_preserved"] is True
        finally:
            await client.close()

    asyncio.run(run())


def test_system_log_reports_retention_boundary_without_duplicate_pcu_gap(
        tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    runtime = app[RUNTIME]
    local_events = [
        {
            "sequence": 100 + index,
            "timestamp": f"2026-12-26T10:{index // 60:02d}:{index % 60:02d}+00:00",
            "event": "local_acquisition_lease_renewal", "severity": "info",
            "hash": f"{index:064x}", "prev_hash": "0" * 64,
            "contract": "ari_sofar_ems_controller_shadow_v1",
            "service_version": "0.11.0",
            "details": {"mode": "autonomous_control",
                        "owner_id": "ems-autonomous:inverter_home:1",
                        "reason": "autonomous supervision lease renewal"},
        }
        for index in range(1000)
    ]

    class FakeSnapshotClient:
        def __init__(self, *args, **kwargs):
            pass

        def fetch_events(self, *, limit=1000, **_kwargs):
            assert limit == 1000
            return {"contract": "ari_sofar_local_acquisition_snapshot_v1",
                    "read_only": True, "events": local_events}

        def close(self):
            pass

    monkeypatch.setattr("ari_sofar.local_acquisition.client.SnapshotClient",
                        FakeSnapshotClient)
    monkeypatch.setattr(system_log, "_local_snapshot_interface_for_events",
                        lambda _device: SimpleNamespace(
                            token_file="/synthetic/token",
                            address="127.0.0.1", port=18082,
                            use_tls=False, ca_file=None,
                            network_timeout_s=1.0))

    class FakeEmsProxy:
        config = SimpleNamespace(enabled=True)

        def events_payload(self, *, limit=1000):
            return {"online": True, "events": [], "count": 0}

    runtime.ems_controller_proxy = FakeEmsProxy()

    import asyncio
    from aiohttp.test_utils import TestServer, TestClient

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            payload = await (await client.get(
                "/api/v1/system-log", params={"page_size": 50})).json()
            statuses = {item["source"]: item for item in payload["source_status"]}
            assert statuses["omarchy_local_acquisition"]["available"] is True
            assert statuses["pcu_acquisition_commissioning"]["available"] is True
            gaps = payload["history_gaps"]
            bounded = [gap for gap in gaps
                       if gap["kind"] == "bounded_retention_gap"]
            earlier = [gap for gap in gaps
                       if gap["kind"] == "earlier_history_retention"]
            assert len(bounded) == 1
            assert bounded[0]["source"] == "omarchy_local_acquisition"
            assert bounded[0]["severity"] == "info"
            assert bounded[0]["classification"] == "retention_boundary"
            assert bounded[0]["acquisition_failure"] is False
            assert "not a live acquisition failure" in bounded[0]["message"]
            assert len(earlier) == 1
            assert earlier[0]["source"] == "omarchy_local_acquisition"
            assert earlier[0]["severity"] == "info"
            assert earlier[0]["classification"] == "retention_boundary"
            assert earlier[0]["acquisition_failure"] is False
            assert not any(gap["source"] == "pcu_acquisition_commissioning"
                           for gap in gaps)
        finally:
            await client.close()

    asyncio.run(run())
