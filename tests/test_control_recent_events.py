"""Focused synthetic coverage for bounded recent control-audit events."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

from aiohttp.test_utils import TestClient, TestServer

import ari_sofar.control.audit as audit_module
from ari_sofar.control.audit import ControlAuditStore

from test_interactive_control import _service


def _iso(base: datetime, seconds: float) -> str:
    return (base + timedelta(seconds=seconds)).isoformat()


def _add_control(store: ControlAuditStore, session_id: str, label: str,
                 *, at: str | None = None) -> int:
    store.record_event(session_id, "synthetic_control_event", {
        "display_label": label, "summary": f"summary:{label}",
        "physical_transmission": False,
    })
    event_id = store.db.execute(
        "SELECT event_id FROM control_audit_events WHERE session_id=? "
        "ORDER BY event_id DESC LIMIT 1", (session_id,)).fetchone()[0]
    if at is not None:
        with store.db:
            store.db.execute(
                "UPDATE control_audit_events SET created_at=? WHERE event_id=?",
                (at, event_id))
    return int(event_id)


def _add_physical(store: ControlAuditStore, session_id: str, label: str,
                  *, at: str | None = None) -> int:
    store.record_physical_event(session_id, "synthetic_physical_event", {
        "display_label": label, "summary": f"summary:{label}",
        "physical_transmission": False,
    })
    event_id = store.db.execute(
        "SELECT event_id FROM physical_audit_events WHERE session_id=? "
        "ORDER BY event_id DESC LIMIT 1", (session_id,)).fetchone()[0]
    if at is not None:
        with store.db:
            store.db.execute(
                "UPDATE physical_audit_events SET created_at=? WHERE event_id=?",
                (at, event_id))
    return int(event_id)


def test_recent_events_newest_twenty_across_sources_and_device_isolation(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = ControlAuditStore(path)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    try:
        home = store.begin_session(device_id="inverter_home", firmware="V120005",
                                   operator="owner-on-site")
        lab = store.begin_session(device_id="inverter_lab", firmware="V112351",
                                  operator="owner-on-site")
        home_ids = []
        for index in range(15):
            home_ids.append(_add_control(
                store, home, f"control-{index:02d}",
                at=_iso(base, index * 2)))
            home_ids.append(_add_physical(
                store, home, f"physical-{index:02d}",
                at=_iso(base, index * 2 + 1)))
        lab_id = _add_control(store, lab, "lab-newest",
                              at=_iso(base, 9999))
        lab_physical = _add_physical(store, lab, "lab-physical-newest",
                                     at=_iso(base, 10000))
    finally:
        store.close()

    read_only = ControlAuditStore(path, read_only=True)
    try:
        newest = read_only.recent_device_events("inverter_home", limit=20)
        expected = []
        for index in range(15):
            expected.append((_iso(base, index * 2), "control",
                             f"control-{index:02d}"))
            expected.append((_iso(base, index * 2 + 1), "physical",
                             f"physical-{index:02d}"))
        expected.sort(key=lambda item: (item[0], item[1]), reverse=True)
        assert len(newest) == 20
        assert [(item["created_at"], item["event_chain"], item["label"])
                for item in newest] == expected[:20]
        assert [item["created_at"] for item in newest] == sorted(
            [item["created_at"] for item in newest], reverse=True)
        assert {item["device_id"] for item in newest} == {"inverter_home"}
        assert all(item["marker"] is True for item in newest)
        assert all("payload" in item and "summary" in item for item in newest)

        lab_newest = read_only.recent_device_events("inverter_lab", limit=20)
        assert [item["label"] for item in lab_newest] == [
            "lab-physical-newest", "lab-newest"]
        assert {item["device_id"] for item in lab_newest} == {"inverter_lab"}
        assert {item["event_id"] for item in lab_newest} == {
            lab_id, lab_physical}
        assert all(item["event_id"] not in {home_ids[0], home_ids[-1]}
                   for item in lab_newest)
    finally:
        read_only.close()


def test_recent_events_deterministic_identical_timestamp_and_historical_preserved(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = ControlAuditStore(path)
    base = datetime(2026, 2, 1, tzinfo=timezone.utc)
    try:
        session = store.begin_session(device_id="inverter_home",
                                      firmware="V120005", operator="owner-on-site")
        same_time = _iso(base, 100)
        # Create identical timestamps across both chains and repeated sequences
        # in a second session to exercise stable event_id tie-breaking.
        second = store.begin_session(device_id="inverter_home",
                                     firmware="V120005", operator="owner-on-site")
        c1 = _add_control(store, session, "control-a", at=same_time)
        c2 = _add_control(store, session, "control-b", at=same_time)
        p1 = _add_physical(store, session, "physical-a", at=same_time)
        p2 = _add_physical(store, session, "physical-b", at=same_time)
        c3 = _add_control(store, second, "control-second", at=same_time)
        p3 = _add_physical(store, second, "physical-second", at=same_time)
        # Older events for historical query filtering.
        _add_control(store, session, "old-control", at=_iso(base, 0))
        _add_physical(store, session, "old-physical", at=_iso(base, 50))
    finally:
        store.close()

    readonly = ControlAuditStore(path, read_only=True)
    try:
        first = readonly.recent_device_events("inverter_home", limit=20)
        second_run = readonly.recent_device_events("inverter_home", limit=20)
        assert first == second_run
        labels = [item["label"] for item in first]
        # Reverse composite key: timestamp, chain name ("physical" > "control"),
        # sequence, event_id.
        assert labels[:6] == [
            "physical-b", "physical-second", "physical-a",
            "control-b", "control-second", "control-a"]
        assert labels[6:] == ["old-physical", "old-control"]
        assert {item["event_id"] for item in first} == {1, 2, 3, 4}
        assert {c1, c2, c3} <= {1, 2, 3, 4}
        assert {p1, p2, p3} <= {1, 2, 3, 4}

        # Existing chronological historical query semantics remain unchanged.
        legacy = readonly.device_events("inverter_home",
                                        start_at=_iso(base, 0),
                                        end_at=_iso(base, 150), limit=3)
        assert len(legacy) == 3
        assert [item["label"] for item in legacy[:2]] == [
            "old-control", "old-physical"]
        assert legacy[2]["created_at"] == same_time
        assert [item["created_at"] for item in legacy] == sorted(
            [item["created_at"] for item in legacy])
        filtered = readonly.device_events(
            "inverter_home", start_at=_iso(base, 50),
            end_at=_iso(base, 50), limit=10)
        assert {item["label"] for item in filtered} == {"old-physical"}
    finally:
        readonly.close()


def test_recent_events_decode_only_selected_bounded_payloads(tmp_path, monkeypatch):
    path = tmp_path / "audit.sqlite"
    store = ControlAuditStore(path)
    try:
        session = store.begin_session(device_id="inverter_home",
                                      firmware="V120005", operator="owner-on-site")
        for index in range(45):
            payload = {
                "display_label": f"control-{index:02d}",
                "summary": f"summary:{index:02d}",
                "body": "x" * 512,
                "physical_transmission": False,
            }
            store.record_event(session, "synthetic_control_event", payload)
        for index in range(45):
            payload = {
                "display_label": f"physical-{index:02d}",
                "summary": f"summary:{index:02d}",
                "body": "x" * 512,
                "physical_transmission": False,
                "execution_classification":
                    "physical_inverter_commissioning",
            }
            store.record_physical_event(
                session, "synthetic_physical_event", payload)
        loads = []
        real_loads = json.loads

        def counting_loads(value):
            loads.append(value)
            return real_loads(value)

        monkeypatch.setattr(
            audit_module, "json",
            SimpleNamespace(loads=counting_loads))
        events = store.recent_device_events("inverter_home", limit=20)
        assert len(events) == 20
        assert len(loads) == 20
        assert all(len(item["payload"]["body"]) == 512 for item in events)

        loads.clear()
        limited = store.recent_device_events("inverter_home", limit=5)
        assert len(limited) == 5
        assert len(loads) == 5
    finally:
        store.close()


def test_recent_events_preserves_audit_records_and_hash_chains(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = ControlAuditStore(path)
    try:
        session = store.begin_session(
            device_id="inverter_home", firmware="V120005",
            operator="owner-on-site",
            execution_classification="physical_inverter_commissioning")
        for index in range(8):
            if index % 2:
                store.record_physical_event(
                    session, "physical_marker",
                    {"display_label": f"physical-{index}",
                     "summary": f"physical-{index}",
                     "physical_transmission": False})
            else:
                store.record_event(
                    session, "control_marker",
                    {"display_label": f"control-{index}",
                     "summary": f"control-{index}",
                     "physical_transmission": False})
    finally:
        store.close()
    before = path.read_bytes()
    readonly = ControlAuditStore(path, read_only=True)
    try:
        events = readonly.recent_device_events("inverter_home", limit=20)
        assert len(events) == 8
        assert readonly.verify_chain(session) is True
        assert readonly.verify_physical_chain(session) is True
    finally:
        readonly.close()
    assert path.read_bytes() == before


def test_control_api_recent_events_compatible_and_reuses_capabilities(tmp_path):
    app, home, _lab, _production = _service(tmp_path)
    runtime = app
    from ari_sofar.web.keys import RUNTIME
    runtime = app[RUNTIME]
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    store = ControlAuditStore(audit_path)
    try:
        session = store.begin_session(device_id=home.id, firmware="V120005",
                                      operator="owner-on-site")
        for index in range(30):
            store.record_event(session, "control_test", {
                "display_label": f"api-control-{index:02d}",
                "summary": f"api-control-{index:02d}",
                "physical_transmission": False,
            })
            store.record_physical_event(
                session, "physical_test",
                {"display_label": f"api-physical-{index:02d}",
                 "summary": f"api-physical-{index:02d}",
                 "physical_transmission": False})
    finally:
        store.close()
    audit_before = audit_path.read_bytes()
    manager = runtime.interactive_control
    calls = []
    original = manager._capabilities_for

    def wrapped(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    manager._capabilities_for = wrapped

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get(
                f"/api/v1/ems/devices/{home.id}/control")
            assert response.status == 200
            state = await response.json()
            recent = state["recent_events"]
            assert len(recent) == 20
            assert [item["created_at"] for item in recent] == sorted(
                [item["created_at"] for item in recent], reverse=True)
            assert state["physical_transmission"] is False
            assert state["physical_write_authorized"] is False
            assert state["readiness"]["physical_control_locked"] is True
            assert "control_capabilities" in state
            assert "capabilities" in state
            assert state["control_capabilities"] == state["capabilities"]
            # The equivalent auth-setup/manual-research capabilities are
            # computed once and reused; the final mode-aware capability matrix
            # remains computed from current evidence.
            assert len(calls) == 2
        finally:
            await client.close()

    asyncio.run(run())
    assert audit_path.read_bytes() == audit_before
