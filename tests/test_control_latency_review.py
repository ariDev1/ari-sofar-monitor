"""Focused review coverage for freshness instrumentation and bounded projection."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control import audit as audit_module
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.interactive import (
    ELECTRICAL_ONLY_FRESHNESS_MEASUREMENTS,
)
from ari_sofar.web.keys import RUNTIME
from test_unbalanced_support_physical import (
    DummyOwnership, FakeSchedulePhysicalClient, RecordingAcquisitionControl,
    _make_physical_service, _refresh_telemetry_timestamps, _seed_zero_schedule,
    _write_authorization,
)


def _setup(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="latency-review-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16, "gdes_min_w": 0,
             "gdes_max_w": 0, "blo_min_w": 0, "blo_max_w": 0,
             "bup_min_w": 0, "bup_max_w": 100, "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]}])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 8
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()

    class DelayedElectricalControl(RecordingAcquisitionControl):
        def request_priority_refresh(self, **kwargs):
            result = super().request_priority_refresh(**kwargs)
            if len(self.refresh_requests) == 1:
                # Simulate the serial diagnostics/persistence work outlasting
                # the five-second electrical control freshness window.
                now = datetime.now(timezone.utc).isoformat()
                stale = (datetime.now(timezone.utc) -
                         timedelta(seconds=6)).isoformat()
                with sqlite3.connect(production) as db:
                    db.execute(
                        "UPDATE auxiliary_blocks SET response_received_at=? "
                        "WHERE snapshot_id IN (SELECT snapshot_id FROM "
                        "auxiliary_snapshots WHERE device_id=?)",
                        (now, home.id))
                    db.execute(
                        "UPDATE measurements SET response_received_at=? "
                        "WHERE device_id=? AND name NOT IN "
                        "('inverter_operating_state','dc_bus_voltage')",
                        (stale, home.id))
                    db.execute(
                        "UPDATE blocks SET response_received_at=? "
                        "WHERE device_id=? AND name IN "
                        "('ac','pv','battery','load_total','load_l1','load_l2','load_l3')",
                        (stale, home.id))
                    db.commit()
            return result

    control = DelayedElectricalControl()
    runtime.controls[home.id] = control
    return app, home, lab, production, manager, client, control


def test_preflight_records_staleness_and_avoids_repeating_fresh_diagnostics(tmp_path):
    app, home, lab, production, manager, client, control = _setup(tmp_path)
    async def run():
        async with TestClient(TestServer(app)) as http:
            path = f"/api/v1/ems/devices/{home.id}/control"
            assert (await http.post(path + "/session", json={
                "operator": "review", "experiment_id": "freshness"})).status == 200
            assert (await http.post(path + "/propose", json={
                "values": {"energy_storage_mode": 3}})).status == 200
            review_response = await http.post(path + "/review", json={})
            assert review_response.status == 200
            reviewed = await review_response.json()
            review_id = reviewed["review"]["review_id"]
            session_id = reviewed["state"]["session"]["session_id"]
            stale = (datetime.now(timezone.utc) -
                     timedelta(seconds=17)).isoformat()
            with sqlite3.connect(production) as db:
                db.execute(
                    "UPDATE auxiliary_blocks SET response_received_at=? "
                    "WHERE snapshot_id IN (SELECT snapshot_id FROM "
                    "auxiliary_snapshots WHERE device_id=?)",
                    (stale, home.id))
                db.execute(
                    "UPDATE measurements SET response_received_at=? "
                    "WHERE device_id=?", (stale, home.id))
                db.execute(
                    "UPDATE blocks SET response_received_at=? "
                    "WHERE device_id=? AND name IN "
                    "('ac','pv','battery','load_total','load_l1','load_l2','load_l3')",
                    (stale, home.id))
                db.commit()
            applied = await (await http.post(path + "/apply", json={
                "recovery_wait_s": 10,
                "expected_device_id": home.id,
                "expected_review_id": review_id,
                "expected_session_id": session_id})).json()
            assert applied["request_status"] == "success", applied
            waits = applied["timing"]["preflight_waits"]
            assert len(waits) == 3
            preflight_requests = [
                (item["force_optional"], item["diagnostics_plans"])
                for item in control.refresh_request_details
                if item["reason"] == "preflight:apply"]
            assert preflight_requests == [
                (("state", "dc_bus_voltage"),
                 ("fault_status", "bms", "energy_storage_mode",
                  "passive_configuration", "passive_scheduling")),
                (("state", "dc_bus_voltage"), ()),
            ]
            second = waits[1]
            names = {item["measurement"] for item in second["freshness_blockers"]}
            assert names and names <= ELECTRICAL_ONLY_FRESHNESS_MEASUREMENTS
            assert {"pcc_active_power_total_w",
                    "battery_power_w"} <= names
            assert all(item["observed_at"] for item in second["freshness_blockers"])
            assert all(item["age_at_frame_reference_s"] > 5.0
                       for item in second["freshness_blockers"])
            assert all(item["age_at_attempt_start_s"] > 5.0
                       for item in second["freshness_blockers"])
            assert all(item["control_max_age_s"] == 5.0
                       for item in second["freshness_blockers"])
            assert all(item["classification"] not in ("control_usable", None)
                       for item in second["freshness_blockers"])
            assert second["attempt_reference_time"]
            assert second["frame_reference_time"]
            assert second["preflight_frame_s"] >= 0
            assert second["preflight_evidence_s"] >= 0
            assert second["preflight_validation_s"] >= 0
            assert second["diagnostic_fetch_skipped_as_fresh"] is True
            assert second["next_refresh_diagnostics"] == []
            assert waits[2]["requested_diagnostics"] == []
            assert waits[2]["requested_diagnostic_blocks"] == {}
            assert waits[2]["requested_optional"] == ["state", "dc_bus_voltage"]
            # Only the pre-write register read and the single authorized write.
            assert client.writes == [(0x1110, [3])]
            assert client.readbacks == 1
    asyncio.run(run())


def test_diagnostic_derived_freshness_keeps_full_refresh_plan(tmp_path):
    app, home, lab, production, manager, client, control = _setup(tmp_path)
    original = manager._physical_preflight
    count = {"n": 0}

    def override(*args, **kwargs):
        result, frame = original(*args, **kwargs)
        count["n"] += 1
        if count["n"] < 3:
            return {**result, "ready": False, "blockers": [{
                "code": "required_measurement_not_control_fresh",
                "measurement": "fault_indicators",
                "quality": "valid", "classification": "research_usable"}],
                "blocker_codes": ["required_measurement_not_control_fresh"]}, frame
        return result, frame

    manager._physical_preflight = override

    async def run():
        async with TestClient(TestServer(app)) as http:
            path = f"/api/v1/ems/devices/{home.id}/control"
            await http.post(path + "/session", json={
                "operator": "review", "experiment_id": "diagnostics"})
            await http.post(path + "/propose", json={
                "values": {"energy_storage_mode": 3}})
            review_response = await http.post(path + "/review", json={})
            assert review_response.status == 200
            reviewed = await review_response.json()
            applied = await (await http.post(path + "/apply", json={
                "recovery_wait_s": 10,
                "expected_device_id": home.id,
                "expected_review_id": reviewed["review"]["review_id"],
                "expected_session_id": reviewed["state"]["session"]["session_id"]})).json()
            assert applied["request_status"] == "success", applied
            preflight_plans = [
                item["diagnostics_plans"]
                for item in control.refresh_request_details
                if item["reason"] == "preflight:apply"]
            assert len(preflight_plans) == 2
            first_plans = preflight_plans[0]
            assert preflight_plans[1] == first_plans
            assert "fault_status" in first_plans
            waits = applied["timing"]["preflight_waits"]
            assert waits[1]["diagnostic_fetch_skipped_as_fresh"] is False
            assert waits[1]["next_refresh_diagnostics"] == list(first_plans)
            assert client.writes == [(0x1110, [3])]
    asyncio.run(run())


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_coalesced_live_projection_same_timestamp_and_shutdown(tmp_path, monkeypatch):
    app, home, lab, production = _make_physical_service(tmp_path)
    runtime = app[RUNTIME]
    audit_path = production.with_name("ari-sofar-control-audit.sqlite")
    fixed = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(audit_module, "iso_now", lambda: fixed.isoformat())
    store = ControlAuditStore(audit_path)
    try:
        sid = store.begin_session(
            device_id=home.id, firmware="V120005", operator="review",
            authorization={"experiment_id": "audit"},
            execution_classification="physical_inverter_commissioning")
        store.record_event(sid, "interactive_control_proposal_updated", {
            "summary": "first same-timestamp event", "display_label": "First"})
        store.record_event(sid, "interactive_control_command_reviewed", {
            "summary": "second same-timestamp event", "display_label": "Second"})
    finally:
        store.close()

    received = []
    lock = threading.Lock()

    def capture(message):
        with lock:
            received.append(message)

    runtime.system_log.on_message = capture
    timestamp = fixed.isoformat()
    # Without subscribers no live projection is scheduled.
    assert runtime.schedule_control_audit_projection(
        home.id, timestamp, timestamp) is False
    runtime.system_log_subscribers.add(object())
    try:
        assert runtime.schedule_control_audit_projection(
            home.id, timestamp, timestamp) is True
        assert runtime.schedule_control_audit_projection(
            home.id, timestamp, timestamp) is True
        assert _wait_for(lambda: len(received) >= 2)
        time.sleep(0.1)
        with lock:
            messages = list(received)
        ids = [item["event"]["event_id"] for item in messages]
        assert len(ids) == 2 and len(set(ids)) == 2
        assert all(item["event"]["timestamp_utc"] == timestamp for item in messages)
        assert all(item["event"]["device_id"] == home.id for item in messages)
        assert {item["event"]["message"] for item in messages} >= {
            "first same-timestamp event", "second same-timestamp event"}

        # Rapid overlapping intervals merge onto one pending batch; one worker.
        entered = threading.Event()
        release = threading.Event()
        calls = []
        original_publish = runtime.system_log.publish_audit_changes

        def blocking(source, devices, *, start_at, end_at):
            entered.set()
            release.wait(5)
            calls.append((list(devices), start_at, end_at))
            return []

        monkeypatch.setattr(
            runtime.system_log, "publish_audit_changes", blocking)
        start = timestamp
        assert runtime.schedule_control_audit_projection(
            home.id, "2026-12-20T10:00:00+00:00",
            "2026-12-20T10:00:01+00:00") is True
        assert entered.wait(2)
        worker = runtime._audit_projection_thread
        for index in range(2, 100):
            runtime.schedule_control_audit_projection(
                home.id, "2026-12-20T10:00:00+00:00",
                f"2026-12-20T10:00:{index % 60:02d}+00:00")
        runtime.schedule_control_audit_projection(
            lab.id, "2026-12-20T10:00:00+00:00",
            "2026-12-20T10:00:02+00:00")
        assert runtime._audit_projection_thread is worker
        release.set()
        assert _wait_for(lambda: len(calls) == 3, timeout=3)
        assert runtime._audit_projection_thread is worker
        monkeypatch.setattr(
            runtime.system_log, "publish_audit_changes", original_publish)

        # An event committed while a projection is already running must be
        # delivered by the overlapping request without duplicate broadcast.
        overlapping_entered = threading.Event()
        overlapping_release = threading.Event()
        first_call = {"value": True}

        def gated(source, devices, *, start_at, end_at):
            if first_call["value"]:
                first_call["value"] = False
                overlapping_entered.set()
                overlapping_release.wait(5)
            return original_publish(
                source, devices, start_at=start_at, end_at=end_at)

        monkeypatch.setattr(
            runtime.system_log, "publish_audit_changes", gated)
        assert runtime.schedule_control_audit_projection(
            home.id, timestamp, "2026-12-20T10:00:01+00:00") is True
        assert overlapping_entered.wait(2)
        store = ControlAuditStore(audit_path)
        try:
            store.record_event(sid, "interactive_control_apply_requested", {
                "summary": "overlapping third event", "display_label": "Third"})
        finally:
            store.close()
        assert runtime.schedule_control_audit_projection(
            home.id, timestamp, timestamp) is True
        overlapping_release.set()
        assert _wait_for(lambda: len(received) >= 3)
        time.sleep(0.1)
        with lock:
            messages = list(received)
        assert sum(item["event"]["message"] == "overlapping third event"
                   for item in messages) == 1
        # Shutdown drops queued live projections and joins the worker.
        runtime._stop_control_audit_projection(wait=True)
        assert not worker.is_alive()
        assert runtime.schedule_control_audit_projection(
            home.id, timestamp, timestamp) is False
    finally:
        runtime._stop_control_audit_projection(wait=True)
        runtime.system_log_subscribers.clear()


def test_system_log_reconnect_cursor_and_newest_mask_index(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    runtime = app[RUNTIME]
    audit_path = production.with_name("ari-sofar-control-audit.sqlite")
    store = ControlAuditStore(audit_path)
    try:
        sid = store.begin_session(
            device_id=home.id, firmware="V120005", operator="review",
            authorization={"experiment_id": "reconnect"},
            execution_classification="physical_inverter_commissioning")
        store.record_event(sid, "interactive_control_proposal_updated", {
            "summary": "before disconnect", "display_label": "Before"})
    finally:
        store.close()

    async def run():
        async with TestClient(TestServer(app)) as http:
            before = await (await http.get(
                "/api/v1/system-log?order=asc&page_size=50")).json()
            first = next(item for item in before["events"]
                         if item.get("device_id") == home.id and
                         "before disconnect" in item["message"])
            socket = await http.ws_connect("/ws/v1/system-log")
            status = await socket.receive_json()
            assert status["contract"] == "system_log_stream_v1"
            assert status["read_only"] is True
            await socket.close()
            # Event committed while no browser socket is connected.
            store = ControlAuditStore(audit_path)
            try:
                store.record_event(sid, "interactive_control_command_reviewed", {
                    "summary": "missed while disconnected", "display_label": "Missed"})
            finally:
                store.close()
            from urllib.parse import urlencode
            query = urlencode({
                "order": "asc", "page_size": "50",
                "after": first["timestamp_utc"],
                "after_event_id": first["event_id"]})
            payload = await (await http.get(
                "/api/v1/system-log?" + query)).json()
            events = [item for item in payload["events"]
                      if item.get("device_id") == home.id]
            assert any("missed while disconnected" in item["message"]
                       for item in events)
            assert not any(item["event_id"] == first["event_id"]
                           for item in events)
    asyncio.run(run())

    # The latest-internal-mask lookup must use the name index even with many
    # newer successful electrical blocks, and retain the old mask fallback.
    from ari_sofar.storage import Store
    from ari_sofar.measurements import BlockResult
    from datetime import datetime
    database = tmp_path / "mask-index.sqlite"
    seeded = Store(database)
    try:
        seeded.db.execute(
            "INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,"
            "catalogue_id,catalogue_version,decoder_version,communication_outcome) "
            "VALUES('mask-cycle',?,'2026-01-01','2026-01-01','c','v','d','success')",
            (home.id,))
        seeded.db.execute(
            "INSERT INTO blocks(cycle_id,device_id,name,start_address,"
            "register_count,request_started_at,response_received_at,outcome,"
            "raw_words_json,decode_outcome,storage_outcome) "
            "VALUES('mask-cycle',?,'internal_mask',1728,4,'2026-01-01',"
            "'2026-01-01','success','[0,1,0,0]','success','success')",
            (home.id,))
        for index in range(200):
            seeded.db.execute(
                "INSERT INTO blocks(cycle_id,device_id,name,start_address,"
                "register_count,request_started_at,response_received_at,outcome,"
                "raw_words_json,decode_outcome,storage_outcome) "
                "VALUES('mask-cycle',?,'ac',1280,1,'2026-01-01','2026-01-01',"
                "'success','[0]','success','success')", (home.id,))
        seeded.db.commit()
        plan = [row[3] for row in seeded.db.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM blocks WHERE device_id=? "
            "AND name='internal_mask' AND +outcome='success' "
            "AND raw_words_json IS NOT NULL ORDER BY block_id DESC LIMIT 1",
            (home.id,))]
        assert any("blocks_device_name_latest" in item for item in plan), plan
    finally:
        seeded.close()
    from ari_sofar.web.queries import EvidenceQueries
    internal = EvidenceQueries(database).latest_internal(home.id)
    assert internal["mask"] is not None
    assert internal["mask"]["name"] == "internal_mask"
