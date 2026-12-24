"""Synthetic control lifecycle, concurrency, lock and shutdown regressions."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.acquisition import run_worker
from ari_sofar.command.unbalanced_support import (
    PhysicalCommandTransportError, authorization_path_for)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.interactive import InteractiveControlManager
from ari_sofar.storage import Store
from ari_sofar.web.keys import RUNTIME

from test_interactive_control import _add_aux
from test_unbalanced_support_physical import (
    FakeSchedulePhysicalClient, LoadSyntheticTransport, V06,
    _recovery_service, _refresh_telemetry_timestamps, _seed_zero_schedule,
)


class DeviceFakeSchedulePhysicalClient(FakeSchedulePhysicalClient):
    """Per-device synthetic physical client with truthful response identity."""

    def __init__(self, *, device_id, firmware, protocol_version,
                 gateway_channel, **kwargs):
        super().__init__(**kwargs)
        self.device_id = device_id
        self.firmware = firmware
        self.protocol_version = protocol_version
        self.gateway_channel = gateway_channel

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        result = super().write_words(
            words, register_address=register_address,
            register_width=register_width, nonce=nonce, request_id=request_id)
        result.update({
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "channel": self.gateway_channel,
        })
        return result


def _two_device_service(tmp_path):
    """Create two independent controllable synthetic inverters with separate auths."""
    service = _recovery_service(tmp_path, max_commands=6,
                                max_session_duration_s=600)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    lab = replace(
        home, id="inverter_lab", name="Labor synthetic",
        firmware="V112351", protocol_version="01.08",
        transport="remote_rtu", control_enabled=True,
        control_commissioned_commands=("operating_mode", "passive_schedule"),
        address="127.0.0.1", port=18081, use_tls=False,
        gateway_channel="inverter_2", slave_id=1,
        token_file=str(tmp_path / "read.token"),
        catalogue="sofar_hyd_g3_v06", poll_interval=5.0,
        state_policy="adaptive", dc_bus_policy="adaptive",
        diagnostics_policy="disabled")
    runtime.settings = replace(runtime.settings, devices=(home, lab))
    runtime.controls[lab.id] = type(runtime.controls[home.id])()
    store = Store(service["production"])
    try:
        with store.db:
            store.db.execute("DELETE FROM measurements WHERE device_id=?",
                             (lab.id,))
            store.db.execute("DELETE FROM blocks WHERE device_id=?",
                             (lab.id,))
            store.db.execute("DELETE FROM cycles WHERE device_id=?",
                             (lab.id,))
        run_worker(lab, lambda _device: LoadSyntheticTransport(), V06,
                   store, cycles=1)
        cycle_id = store.db.execute(
            "SELECT cycle_id FROM cycles WHERE device_id=? "
            "ORDER BY started_at DESC LIMIT 1", (lab.id,)).fetchone()[0]
        at = datetime.now(timezone.utc)
        with store.db:
            store.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (at.isoformat(), at.isoformat(), cycle_id))
            for table in ("blocks", "measurements"):
                store.db.execute(
                    f"UPDATE {table} SET request_started_at=?,"
                    "response_received_at=? WHERE device_id=?",
                    (at.isoformat(), at.isoformat(), lab.id))
    finally:
        store.close()
    _seed_zero_schedule(service["production"], lab.id)
    at = datetime.now(timezone.utc)
    store = Store(service["production"])
    try:
        _add_aux(store, lab.id, at, "diagnostics_fault_status", [
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
             {"faults": {"active": [], "unknown_active": [],
                         "read_word_count": 12}}, "success"),
            ("fault_words_19_30", 0x0432, 12, (0,) * 12,
             {"faults": {"active": [], "unknown_active": [],
                         "read_word_count": 12}}, "success"),
        ])
        _add_aux(store, lab.id, at, "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, (0,) * 8,
             {"fields": {
                 "bms_protection_0": {"raw_words": [0], "value": 0},
                 "bms_protection_1": {"raw_words": [0], "value": 0}}},
             "success"),
            ("bms_alarms", 0x9016, 2, (0x1000, 0),
             {"fields": {"bms_alarms": {"raw_words": [4096, 0],
                                         "value": 268435456}}},
             "success"),
        ])
        _add_aux(store, lab.id, at, "diagnostics_battery_limits", [
            ("battery_current_limits", 0x0644, 2, (1000, 1333), {
                "fields": {
                    "battery_charge_current_limit": {
                        "value": 10.0, "unit": "A", "raw_words": [1000]},
                    "battery_discharge_current_limit": {
                        "value": 13.33, "unit": "A", "raw_words": [1333]}}},
             "success")])
        _add_aux(store, lab.id, at,
                 "diagnostics_battery_configured_limits", [
                     ("battery_configured_limits", 0x104B, 2, (3500, 3500), {
                         "fields": {
                             "battery_max_charge_current": {
                                 "value": 35.0, "unit": "A", "raw_words": [3500]},
                             "battery_max_discharge_current": {
                                 "value": 35.0, "unit": "A", "raw_words": [3500]}}},
                      "success")])
    finally:
        store.close()
    base = Path(manager.physical_authorization_path)
    lab_auth_path = authorization_path_for(lab.id, base)
    lab_data = json.loads(base.read_text())
    lab_data.update({
        "authorization_id": "labor-control-auth",
        "experiment_id": "labor-control",
        "device_id": lab.id,
        "firmware": lab.firmware,
        "protocol_version": lab.protocol_version,
        "gateway_channel": lab.gateway_channel,
        "gateway_port": lab.port,
        "command_token_file": str(tmp_path / "command.token"),
    })
    lab_auth_path.write_text(json.dumps(lab_data))
    lab_auth_path.chmod(0o600)
    home_client = DeviceFakeSchedulePhysicalClient(
        device_id=home.id, firmware=home.firmware,
        protocol_version=home.protocol_version,
        gateway_channel=home.gateway_channel)
    lab_client = DeviceFakeSchedulePhysicalClient(
        device_id=lab.id, firmware=lab.firmware,
        protocol_version=lab.protocol_version,
        gateway_channel=lab.gateway_channel)
    clients = {home.id: home_client, lab.id: lab_client}
    manager.physical_client_factory = lambda auth: clients[auth.device_id]
    service.update({
        "lab": lab,
        "lab_auth_path": lab_auth_path,
        "clients": clients,
        "home_client": home_client,
        "lab_client": lab_client,
    })
    return service


def _start_mode_apply(service, device):
    manager = service["manager"]
    production = service["production"]
    _refresh_telemetry_timestamps(production, device.id)
    started = manager.request_session(
        device.id, {"operator": "test-op", "experiment_id": "lifecycle"})
    assert started["request_status"] == "success", started
    _refresh_telemetry_timestamps(production, device.id)
    proposed = manager.propose(
        device.id, {"values": {"energy_storage_mode": 3}})
    assert proposed["request_status"] == "success", proposed
    reviewed = manager.review(device.id, {})
    assert reviewed["request_status"] == "success", reviewed
    assert reviewed["review"]["executable"] is True, reviewed
    return started


def test_slow_ari_preflight_does_not_block_labor_control_or_state(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    manager = service["manager"]
    home, lab = service["home"], service["lab"]
    _start_mode_apply(service, home)
    _start_mode_apply(service, lab)
    entered, release = threading.Event(), threading.Event()
    original = manager._physical_preflight
    calls = []

    def slow_home_preflight(device, *args, **kwargs):
        calls.append(device.id)
        if device.id == home.id and not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(device, *args, **kwargs)

    monkeypatch.setattr(manager, "_physical_preflight", slow_home_preflight)
    home_result = {}

    def run_home():
        home_result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    home_thread = threading.Thread(target=run_home)
    home_thread.start()
    try:
        assert entered.wait(2.0)
        # Labor state, review and a complete physical apply stay independent
        # while the ARI command is paused in slow preflight.
        _refresh_telemetry_timestamps(service["production"], lab.id)
        started = time.monotonic()
        state = manager.state(lab.id)
        proposal = manager.propose(
            lab.id, {"values": {"energy_storage_mode": 3}})
        review = manager.review(lab.id, {})
        applied = _phase2c_bound_manager_apply(manager, lab.id, {"recovery_wait_s": 0})
        elapsed = time.monotonic() - started
        assert state["device_id"] == lab.id
        assert proposal["request_status"] == "success", proposal
        assert review["request_status"] == "success", review
        assert applied["request_status"] == "success", applied
        assert elapsed < 3.0
        assert service["lab_client"].writes == [(0x1110, [3])]
        assert service["home_client"].writes == []
        assert home_thread.is_alive()
    finally:
        release.set()
        home_thread.join(5)
    assert not home_thread.is_alive()
    assert home_result["request_status"] == "success", home_result
    assert service["home_client"].writes == [(0x1110, [3])]
    assert calls.count(home.id) >= 1


def test_slow_ari_gateway_write_does_not_block_labor_apply(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    manager = service["manager"]
    home, lab = service["home"], service["lab"]
    _start_mode_apply(service, home)
    _start_mode_apply(service, lab)
    home_client = service["home_client"]
    entered, release = threading.Event(), threading.Event()
    original_write = home_client.write_words

    def slow_home_write(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original_write(*args, **kwargs)

    monkeypatch.setattr(home_client, "write_words", slow_home_write)
    home_result = {}

    def run_home():
        home_result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    home_thread = threading.Thread(target=run_home)
    home_thread.start()
    try:
        assert entered.wait(3.0)
        _refresh_telemetry_timestamps(service["production"], lab.id)
        started = time.monotonic()
        lab_result = _phase2c_bound_manager_apply(manager, lab.id, {"recovery_wait_s": 0})
        elapsed = time.monotonic() - started
        assert lab_result["request_status"] == "success", lab_result
        assert elapsed < 3.0
        assert service["lab_client"].writes == [(0x1110, [3])]
        assert home_thread.is_alive()
    finally:
        release.set()
        home_thread.join(5)
    assert not home_thread.is_alive()
    assert home_result["request_status"] == "success", home_result
    assert home_client.writes == [(0x1110, [3])]


def test_same_device_simultaneous_requests_serialize_without_interleaving(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    manager = service["manager"]
    home = service["home"]
    _start_mode_apply(service, home)
    entered, release = threading.Event(), threading.Event()
    original = manager._physical_preflight
    first = {"armed": True}

    def slow_first_preflight(device, *args, **kwargs):
        if device.id == home.id and first["armed"]:
            first["armed"] = False
            entered.set()
            assert release.wait(10)
        return original(device, *args, **kwargs)

    monkeypatch.setattr(manager, "_physical_preflight", slow_first_preflight)
    apply_result, propose_result = {}, {}

    def run_apply():
        apply_result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    def run_propose():
        propose_result.update(manager.propose(
            home.id, {"values": {"energy_storage_mode": 3, "blo_w": 0}}))

    apply_thread = threading.Thread(target=run_apply)
    propose_thread = threading.Thread(target=run_propose)
    apply_thread.start()
    propose_started = False
    try:
        assert entered.wait(2.0)
        propose_thread.start()
        propose_started = True
        time.sleep(0.2)
        # The same-device request is queued behind the admitted apply and has
        # not interleaved any session mutation or second physical attempt.
        assert propose_thread.is_alive()
        assert service["home_client"].writes == []
        assert manager.state(home.id)["session_active"] is True
        state_elapsed = time.monotonic()
        manager.state(service["lab"].id)
        assert time.monotonic() - state_elapsed < 1.0
    finally:
        release.set()
        apply_thread.join(5)
        if propose_started:
            propose_thread.join(5)
    assert not apply_thread.is_alive()
    assert not propose_thread.is_alive()
    assert apply_result["request_status"] == "success", apply_result
    assert propose_result["request_status"] == "success", propose_result
    assert service["home_client"].writes == [(0x1110, [3])]


def test_api_responsive_while_slow_control_and_same_device_queue_blocked(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    app = service["app"]
    runtime = app[RUNTIME]
    manager = service["manager"]
    home, lab = service["home"], service["lab"]
    _start_mode_apply(service, home)
    _start_mode_apply(service, lab)
    entered, release = threading.Event(), threading.Event()
    original = manager._physical_preflight

    def slow_home_preflight(device, *args, **kwargs):
        if device.id == home.id and not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(device, *args, **kwargs)

    monkeypatch.setattr(manager, "_physical_preflight", slow_home_preflight)

    async def run():
        async with TestClient(TestServer(app)) as client:
            apply_task = asyncio.create_task(_phase2c_bound_apply_post(client, home.id, {}))
            try:
                assert await asyncio.to_thread(entered.wait, 3.0)
                # Queue simultaneous requests for the blocked device; they wait
                # on the async per-device slot and must not consume API workers.
                queued = [
                    asyncio.create_task(client.post(
                        f"/api/v1/ems/devices/{home.id}/control/propose",
                        json={"values": {"energy_storage_mode": 3}}))
                    for _ in range(6)
                ]
                await asyncio.sleep(0.05)
                assert not any(task.done() for task in queued)
                started = time.monotonic()
                state_response = await client.get(
                    f"/api/v1/ems/devices/{lab.id}/control")
                unrelated = await client.get("/api/v1/version")
                lab_response = await client.post(
                    f"/api/v1/ems/devices/{lab.id}/control/propose",
                    json={"values": {"energy_storage_mode": 3}})
                elapsed = time.monotonic() - started
                assert state_response.status == 200
                assert (await state_response.json())["device_id"] == lab.id
                assert unrelated.status == 200
                assert lab_response.status == 200
                assert (await lab_response.json())["request_status"] == "success"
                assert elapsed < 2.0
            finally:
                release.set()
            apply_response = await asyncio.wait_for(apply_task, 5)
            apply_body = await apply_response.json()
            assert apply_body["request_status"] == "success", apply_body
            for task in queued:
                response = await asyncio.wait_for(task, 5)
                body = await response.json()
                assert response.status == 200
                assert body["request_status"] in ("success", "failure"), body
            assert service["home_client"].writes == [(0x1110, [3])]

    asyncio.run(run())


def _capture_path(service, session):
    return (Path(service["production"]).parent / "control-recovery-snapshots" /
            (session["session_id"] + ".json"))


def test_shutdown_before_physical_dispatch_refuses_new_commands(tmp_path):
    service = _two_device_service(tmp_path)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    started = _start_mode_apply(service, home)
    runtime.begin_shutdown()
    assert manager.is_shutting_down() is True
    for call in (
        lambda: _phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}),
        lambda: manager.propose(
            home.id, {"values": {"energy_storage_mode": 3}}),
        lambda: manager.review(home.id, {}),
        lambda: manager.restore(home.id, {"recovery_wait_s": 0}),
        lambda: manager.end_session(home.id),
        lambda: manager.request_session(
            service["lab"].id, {"operator": "test-op",
                                "experiment_id": "blocked"}),
        lambda: manager.create_physical_authorization(
            home.id, {"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True}),
    ):
        outcome = call()
        assert outcome["request_status"] == "failure", outcome
        assert outcome["status"] == "REFUSED_SERVICE_SHUTTING_DOWN"
        assert outcome["error_category"] == "service_shutting_down"
        assert outcome["physical_transmission"] is False
    assert service["home_client"].writes == []
    assert service["lab_client"].writes == []
    # Read-only state remains available during shutdown.
    state = manager.state(home.id)
    assert state["device_id"] == home.id
    assert state["session"]["session_id"] == started["session"]["session_id"]
    assert manager.shutdown_status()["unresolved_restoration_sessions"] == []
    asyncio.run(runtime.close())


def test_shutdown_during_slow_preflight_refuses_before_any_write(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    _start_mode_apply(service, home)
    entered, release = threading.Event(), threading.Event()
    original = manager._physical_preflight

    def blocked_preflight(device, *args, **kwargs):
        if device.id == home.id:
            entered.set()
            assert release.wait(10)
        return original(device, *args, **kwargs)

    monkeypatch.setattr(manager, "_physical_preflight", blocked_preflight)
    result = {}

    def run_apply():
        result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    thread = threading.Thread(target=run_apply)
    thread.start()
    try:
        assert entered.wait(2.0)
        runtime.begin_shutdown()
        # New commands are refused promptly even while the preflight thread
        # is still inside a slow hook.
        started = time.monotonic()
        refused = manager.request_session(
            service["lab"].id, {"operator": "test-op",
                                "experiment_id": "shutdown"})
        assert time.monotonic() - started < 0.5
        assert refused["status"] == "REFUSED_SERVICE_SHUTTING_DOWN"
        assert service["home_client"].writes == []
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert result["request_status"] == "failure", result
    assert result["status"] == "REFUSED_SERVICE_SHUTTING_DOWN"
    assert result["physical_transmission"] is False
    assert service["home_client"].writes == []
    with manager._lock:
        execution = manager._sessions[home.id].get("physical_execution") or {}
        assert execution.get("command_count", 0) == 0
    audit_path = Path(service["production"]).parent / (
        "ari-sofar-control-audit.sqlite")
    store = ControlAuditStore(audit_path, read_only=True)
    try:
        audit_session_id = manager._sessions[home.id]["audit_session_id"]
        assert store.physical_commands(audit_session_id) == []
    finally:
        store.close()


def test_shutdown_during_physical_dispatch_finishes_and_records_outcome(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    started = _start_mode_apply(service, home)
    home_client = service["home_client"]
    entered, release = threading.Event(), threading.Event()
    original_write = home_client.write_words

    def blocked_write(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original_write(*args, **kwargs)

    monkeypatch.setattr(home_client, "write_words", blocked_write)
    result = {}

    def run_apply():
        result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    thread = threading.Thread(target=run_apply)
    thread.start()
    close_result = {}
    try:
        assert entered.wait(3.0)
        runtime.begin_shutdown()
        assert manager.shutdown_status()["active_physical_dispatches"] == 1
        refused = manager.request_session(
            service["lab"].id, {"operator": "test-op",
                                "experiment_id": "during-write"})
        assert refused["status"] == "REFUSED_SERVICE_SHUTTING_DOWN"

        def release_later():
            time.sleep(0.15)
            release.set()

        timer = threading.Thread(target=release_later)
        timer.start()
        started_close = time.monotonic()
        asyncio.run(runtime.close())
        close_result["elapsed"] = time.monotonic() - started_close
        timer.join(2)
        thread.join(5)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert result["request_status"] == "success", result
    assert result["readback"]["value"] == 3
    assert home_client.writes == [(0x1110, [3])]
    assert close_result["elapsed"] >= 0.1
    assert close_result["elapsed"] < 4.0
    audit_path = Path(service["production"]).parent / (
        "ari-sofar-control-audit.sqlite")
    store = ControlAuditStore(audit_path, read_only=True)
    try:
        rows = store.physical_commands(started["session"]["audit_session_id"])
        assert len(rows) == 1
        assert rows[0]["readback"]["value"] == 3
        audit = store.session(started["session"]["audit_session_id"])
        assert audit["status"] == "in_progress"
    finally:
        store.close()
    capture = _capture_path(service, started["session"])
    assert capture.is_file()


def test_shutdown_after_dispatch_preserves_unresolved_restoration_for_restart(
        tmp_path):
    service = _two_device_service(tmp_path)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    started = _start_mode_apply(service, home)
    applied = _phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0})
    assert applied["request_status"] == "success", applied
    assert service["home_client"].writes == [(0x1110, [3])]
    runtime.begin_shutdown()
    restored = manager.restore(home.id, {"recovery_wait_s": 0})
    assert restored["status"] == "REFUSED_SERVICE_SHUTTING_DOWN"
    ended = manager.end_session(home.id)
    assert ended["status"] == "REFUSED_SERVICE_SHUTTING_DOWN"
    assert service["home_client"].writes == [(0x1110, [3])]
    asyncio.run(runtime.close())
    assert service["home_client"].writes == [(0x1110, [3])]
    capture = _capture_path(service, started["session"])
    assert capture.is_file()
    audit_path = Path(service["production"]).parent / (
        "ari-sofar-control-audit.sqlite")
    store = ControlAuditStore(audit_path, read_only=True)
    try:
        audit = store.session(started["session"]["audit_session_id"])
        assert audit["status"] == "in_progress"
    finally:
        store.close()
    # Restart recovery sees the same unresolved restoration obligation; no
    # automatic restoration write was issued by shutdown.
    recovered = InteractiveControlManager(runtime)
    session = recovered._sessions.get(home.id)
    assert session is not None
    assert session["recovery_requires_reconciliation"] is True
    assert session["original"]["energy_storage_mode"] == 0
    assert session["current_verified"]["energy_storage_mode"] == 3
    assert recovered._restoration_differences(session)
    assert service["home_client"].writes == [(0x1110, [3])]


def test_shutdown_interrupted_readback_preserves_uncertain_restoration(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    started = _start_mode_apply(service, home)
    home_client = service["home_client"]
    entered, release = threading.Event(), threading.Event()
    original_write = home_client.write_words

    def write_with_bad_readback(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        result = original_write(*args, **kwargs)
        result["readback_raw_words"] = [0]
        result["readback_match"] = False
        result["outcome"] = "write_acknowledged_readback_mismatch"
        return result

    monkeypatch.setattr(home_client, "write_words", write_with_bad_readback)
    result = {}

    def run_apply():
        result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    thread = threading.Thread(target=run_apply)
    thread.start()
    try:
        assert entered.wait(3.0)
        runtime.begin_shutdown()
        release.set()
        thread.join(5)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert result["request_status"] == "failure", result
    assert result["status"] == "PHYSICAL_READBACK_MISMATCH"
    assert result["result_classification"] == "readback_mismatch"
    with manager._lock:
        uncertain = manager._uncertain_writes(manager._sessions[home.id])
    assert len(uncertain) == 1
    assert uncertain[0]["register_address"] == 0x1110
    assert uncertain[0]["status"] == "PHYSICAL_READBACK_MISMATCH"
    asyncio.run(runtime.close())
    assert service["home_client"].writes == [(0x1110, [3])]
    recovered = InteractiveControlManager(runtime)
    session = recovered._sessions.get(home.id)
    assert session is not None
    assert session["recovery_requires_reconciliation"] is True
    assert any(item.get("register_address") == 0x1110
               for item in session.get("uncertain_physical_writes") or [])
    capture = _capture_path(service, started["session"])
    assert capture.is_file()


def test_shutdown_drain_timeout_marks_in_flight_dispatch_uncertain(
        tmp_path, monkeypatch):
    service = _two_device_service(tmp_path)
    runtime = service["runtime"]
    manager = service["manager"]
    home = service["home"]
    _start_mode_apply(service, home)
    manager._shutdown_drain_timeout_s = 0.2
    home_client = service["home_client"]
    entered, release = threading.Event(), threading.Event()

    def interrupted_write(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        raise PhysicalCommandTransportError(
            "synthetic interrupted write during shutdown",
            category="readback_timeout", physical_transmission=True,
            outcome_unknown=True, write_acknowledged=False)

    monkeypatch.setattr(home_client, "write_words", interrupted_write)
    result = {}

    def run_apply():
        result.update(_phase2c_bound_manager_apply(manager, home.id, {"recovery_wait_s": 0}))

    thread = threading.Thread(target=run_apply)
    thread.start()
    try:
        assert entered.wait(3.0)
        runtime.begin_shutdown()
        started = time.monotonic()
        status = manager.wait_for_shutdown_drain()
        elapsed = time.monotonic() - started
        assert elapsed < 1.5
        assert status["drain_timed_out"] is True
        assert status["interrupted_dispatches"] == 1
        assert status["active_physical_dispatches"] == 0
        with manager._lock:
            uncertain = manager._uncertain_writes(
                manager._sessions[home.id])
        assert any(item.get("status") == "PHYSICAL_WRITE_OUTCOME_UNKNOWN"
                   and item.get("register_address") == 0x1110
                   for item in uncertain)
        audit_path = Path(service["production"]).parent / (
            "ari-sofar-control-audit.sqlite")
        store = ControlAuditStore(audit_path, read_only=True)
        try:
            events = store.physical_events(
                manager._sessions[home.id]["audit_session_id"])
            assert any(event.get("event_type") ==
                       "physical_command_shutdown_interrupted"
                       for event in events)
        finally:
            store.close()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert result["request_status"] == "failure", result
    assert result["outcome_unknown"] is True
    with manager._lock:
        uncertain = manager._uncertain_writes(manager._sessions[home.id])
    assert any(item.get("register_address") == 0x1110 for item in uncertain)

def test_apply_requires_exact_device_session_and_review_binding(tmp_path):
    service = _two_device_service(tmp_path)
    app = service["app"]
    manager = service["manager"]
    home, lab = service["home"], service["lab"]
    started = _start_mode_apply(service, home)
    session_id = started["session"]["session_id"]
    with manager._lock:
        session = manager._sessions[home.id]
        review_id = session["last_review"]["review_id"]
        assert session["last_review"]["session_id"] == session_id
        assert session["last_review"]["device_id"] == home.id
    apply_path = f"/api/v1/ems/devices/{home.id}/control/apply"
    missing_cases = [
        ({}, "expected_review_id"),
        ({"expected_session_id": session_id}, "expected_review_id"),
        ({"expected_review_id": review_id}, "expected_session_id"),
        ({"expected_review_id": "wrong-review",
          "expected_session_id": session_id}, "Session or review changed"),
        ({"expected_review_id": review_id,
          "expected_session_id": "wrong-session"}, "Session or review changed"),
        ({"expected_review_id": review_id,
          "expected_session_id": session_id,
          "expected_device_id": lab.id}, "selected device"),
    ]

    async def run():
        async with TestClient(TestServer(app)) as client:
            for body, detail in missing_cases:
                refused = await (await client.post(apply_path, json=body)).json()
                assert refused["request_status"] == "failure", refused
                assert refused["status"] == "REFUSED_REVIEW_SESSION_BINDING_INVALID"
                assert refused["error_category"] == "review_changed"
                assert refused["physical_transmission"] is False
                assert refused["executed"] is False
                assert any(detail in str(item.get("detail") or "")
                           for item in refused.get("blockers") or []), refused
                assert service["home_client"].writes == []
            applied = await (await client.post(apply_path, json={
                "expected_review_id": review_id,
                "expected_session_id": session_id,
                "expected_device_id": home.id,
            })).json()
            assert applied["request_status"] == "success", applied
            assert applied["physical_transmission"] is True
            assert service["home_client"].writes == [(0x1110, [3])]

    asyncio.run(run())


async def _phase2c_bound_apply_post(client, device_id, payload=None):
    """Test-only legacy request adapter; the server still requires real binding."""
    state = await (await client.get(
        f"/api/v1/ems/devices/{device_id}/control")).json()
    session = state.get("session") or {}
    review = session.get("last_review") or {}
    if not review.get("review_id"):
        reviewed = await client.post(
            f"/api/v1/ems/devices/{device_id}/control/review", json={})
        if reviewed.status == 200:
            data = await reviewed.json()
            if isinstance(data.get("state"), dict):
                state = data["state"]
            review = data.get("review") or review
            session = state.get("session") or session
    body = dict(payload or {})
    body.setdefault("expected_device_id", device_id)
    body.setdefault("expected_review_id", review.get("review_id"))
    body.setdefault("expected_session_id", session.get("session_id"))
    return await client.post(
        f"/api/v1/ems/devices/{device_id}/control/apply", json=body)

def _phase2c_bound_manager_apply(manager, device_id, payload=None):
    """Test-only legacy direct adapter; the server still requires real binding."""
    with manager._lock:
        session = manager._sessions.get(device_id)
        session_id = session.get("session_id") if session else None
        review = ((session.get("last_review") or {}).get("review_id")
                  if session else None)
    if session_id and not review:
        reviewed = manager.review(device_id, {})
        review = (reviewed.get("review") or {}).get("review_id")
    body = dict(payload or {})
    body.setdefault("expected_device_id", device_id)
    body.setdefault("expected_review_id", review)
    body.setdefault("expected_session_id", session_id)
    return manager.apply(device_id, body)
