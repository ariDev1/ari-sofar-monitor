"""Phase 9B integrated lifecycle and recovery integrity regressions.

All hardware, ownership, controller and Viewer processes are synthetic
loopback/in-memory fixtures. No serial port, real gateway, inverter,
production database/configuration or service is accessed.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command import recovery
from ari_sofar.command.unbalanced_support import PhysicalCommandTransportError
from ari_sofar.devices import CommunicationInterface
from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_FAULT,
    STATE_MANUAL_OWNERSHIP, STATE_MONITORING, STATE_RECOVERING,
    decode_schedule, encode_schedule,
)
from ari_sofar.local_acquisition.client import SnapshotClientError
from ari_sofar.web import snapshot_views
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerViewConfig,
)
from ari_sofar.web.keys import RUNTIME
from test_commissioning_baseline import (
    _control_service, _phase2c_bound_apply_post,
)
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, _controller, make_ownership_event_row,
)
from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner,
)


class IntegratedGateway(FakeAutonomousGateway):
    """One simulated inverter/gateway serving both Viewer and EMS clients."""

    def __init__(self):
        super().__init__()
        self.gateway_session_id = "test-session"
        self.readbacks = 0

    def mode(self) -> int:
        return self.blocks[0x1110][0]

    def schedule(self) -> dict[str, int]:
        return decode_schedule(list(self.blocks[0x1187]))

    def schedule_words(self) -> list[int]:
        return list(self.blocks[0x1187])

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        self.readbacks += 1
        words = list(self.blocks[register_address])
        assert len(words) == register_width
        return {
            "request_status": "success",
            "operation": "readback",
            "request_id": request_id,
            "gateway_session_id": self.gateway_session_id,
            "register_address": register_address,
            "quantity": register_width,
            "raw_words": words,
            "physical_transmission": False,
        }

    def write_words(self, first, second=None, *, register_address=None,
                    register_width=None, nonce=None, request_id=None,
                    **kwargs):
        if isinstance(first, int):
            address = first
            words = list(second or [])
            width = len(words)
        else:
            words = list(first)
            address = register_address
            width = register_width if register_width is not None else len(words)
        assert len(words) == width
        self.write_attempts.append((address, list(words)))
        if self.write_mode == "outcome_unknown":
            raise PhysicalCommandTransportError(
                "synthetic write outcome unknown",
                category="write_outcome_unknown",
                physical_transmission=True, outcome_unknown=True,
                write_acknowledged=True,
                envelope={
                    "request_id": request_id,
                    "gateway_session_id": self.gateway_session_id,
                    "request_status": "failure",
                    "error_category": "write_outcome_unknown",
                    "physical_transmission": True,
                    "outcome_unknown": True,
                    "write_acknowledged": True,
                })
        self.blocks[address] = list(words)
        self.writes.append((address, list(words)))
        if self.write_mode == "readback_mismatch":
            wrong = list(words)
            wrong[-1] ^= 1
            return {
                "request_status": "success",
                "protocol": "ari-rtu-gateway/1",
                "request_id": request_id,
                "gateway_session_id": self.gateway_session_id,
                "device_id": "inverter_home",
                "firmware": "V120005",
                "protocol_version": "01.36",
                "channel": "inverter_1",
                "slave_id": 1,
                "operation": "write",
                "function_code": 16,
                "register_address": address,
                "quantity": width,
                "words": list(words),
                "write_acknowledged": True,
                "applied": True,
                "physical_transmission": True,
                "serial_transmission": True,
                "readback_address": address,
                "readback_quantity": width,
                "readback_raw_words": wrong,
                "readback_match": False,
                "outcome": "write_acknowledged_readback_mismatch",
                "outcome_unknown": False,
            }
        return {
            "request_status": "success",
            "protocol": "ari-rtu-gateway/1",
            "request_id": request_id,
            "gateway_session_id": self.gateway_session_id,
            "device_id": "inverter_home",
            "firmware": "V120005",
            "protocol_version": "01.36",
            "channel": "inverter_1",
            "slave_id": 1,
            "operation": "write",
            "function_code": 16,
            "register_address": address,
            "quantity": width,
            "words": list(words),
            "write_acknowledged": True,
            "applied": True,
            "physical_transmission": True,
            "serial_transmission": True,
            "readback_address": address,
            "readback_quantity": width,
            "readback_raw_words": list(words),
            "readback_match": True,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
        }


class SimulatedOwnership:
    """Shared local-acquisition lease registry for Viewer and EMS callers."""

    def __init__(self):
        self.holder: str | None = None
        self.mode: str | None = None
        self.history: list[tuple] = []
        self.fail_release = False
        self.fail_acquire = False
        self.lease_id: str | None = None
        self._lease_counter = 0
        self.ownership_history_anchor = make_ownership_event_row(
            1, "2000-01-01T00:00:00+00:00", "local_acquisition_started",
            {"source": "synthetic_anchor"}, prev_hash="0" * 64)
        self.ownership_event_rows = [dict(self.ownership_history_anchor)]

    def _conflict(self):
        return SnapshotClientError(
            "Active acquisition ownership lease held by "
            f"{self.mode}:{self.holder}", category="ownership_conflict")

    def acquire(self, owner_id: str, *, ttl_s: float, reason: str) -> dict:
        if self.fail_acquire:
            raise SnapshotClientError(
                "synthetic local ownership unavailable",
                category="ownership_conflict")
        if self.holder is not None and (
                self.holder != owner_id or self.mode != "autonomous_control"):
            self.history.append(("conflict", owner_id, self.holder, self.mode))
            raise self._conflict()
        if self.holder is None:
            self._lease_counter += 1
            self.lease_id = f"simulated-lease-{self._lease_counter}"
        self.holder = owner_id
        self.mode = "autonomous_control"
        self.history.append(("acquire", owner_id, ttl_s, reason))
        return {"request_status": "success", "ownership": {
            "lease": {"lease_id": self.lease_id, "mode": self.mode,
                      "owner_id": owner_id, "write_authority": False}}}

    def release(self, owner_id: str) -> dict:
        if self.fail_release:
            raise SnapshotClientError(
                "simulated release failure",
                category="ownership_release_failed")
        if self.holder is None:
            return {"request_status": "success",
                    "ownership": {"released": False}}
        if self.holder != owner_id:
            raise self._conflict()
        self.history.append(("release", owner_id))
        self.holder = None
        self.mode = None
        self.lease_id = None
        return {"request_status": "success", "ownership": {"released": True}}

    def ownership_status(self) -> dict:
        lease = None
        if self.holder is not None:
            lease = {
                "lease_id": self.lease_id,
                "mode": self.mode,
                "owner_id": self.holder,
                "write_authority": False,
            }
        return {"ownership": {
            "active": lease is not None,
            "lease": lease,
        }}

    def ownership_events(self, *, limit: int = 1000,
                         after_sequence: int | None = None,
                         before_sequence: int | None = None,
                         newest_first: bool = True) -> dict:
        rows = [dict(row) for row in self.ownership_event_rows]
        if before_sequence is not None:
            rows = [row for row in rows
                    if int(row.get("sequence", 0)) < before_sequence]
        if newest_first:
            rows.reverse()
        selected = rows[:max(1, int(limit))]
        return {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "read_only": True,
            "count": len(selected),
            "events": selected,
        }

    def pause_for_command(self, owner_id: str, *, ttl_s: float, reason: str,
                          wait_timeout_s: float = 3.0) -> dict:
        if self.holder != owner_id or self.mode != "autonomous_control":
            self.history.append(("conflict", owner_id, self.holder, self.mode))
            raise self._conflict()
        self.mode = "manual_control"
        self.history.append(("pause_for_command", owner_id, ttl_s, reason))
        return {"request_status": "success", "ownership": {
            "lease": {"mode": self.mode, "owner_id": owner_id},
            "handover": {"local_acquisition_yielded": True}}}

    def resume_after_command(self, owner_id: str, *, ttl_s: float,
                             reason: str) -> dict:
        if self.holder != owner_id or self.mode != "manual_control":
            raise self._conflict()
        self.mode = "autonomous_control"
        self.history.append(("resume_after_command", owner_id, ttl_s, reason))
        return {"request_status": "success", "ownership": {
            "lease": {"mode": self.mode, "owner_id": owner_id}}}

    def acquire_ownership(self, mode: str, owner_id: str, *,
                          ttl_s: float = 120.0, reason: str | None = None,
                          wait_timeout_s: float = 3.0) -> dict:
        if self.fail_acquire:
            raise SnapshotClientError(
                "synthetic local ownership unavailable",
                category="ownership_conflict")
        if self.holder is not None:
            self.history.append(("conflict", owner_id, self.holder, self.mode))
            raise self._conflict()
        self._lease_counter += 1
        self.lease_id = f"simulated-lease-{self._lease_counter}"
        self.holder = owner_id
        self.mode = mode
        self.history.append(("acquire_ownership", mode, owner_id, ttl_s, reason))
        return {"request_status": "success", "ownership": {
            "lease": {"lease_id": self.lease_id, "mode": mode,
                      "owner_id": owner_id, "write_authority": False}}}

    def release_ownership(self, owner_id: str,
                          mode: str | None = None) -> dict:
        if self.fail_release:
            raise SnapshotClientError(
                "simulated release failure",
                category="ownership_release_failed")
        if self.holder is None:
            return {"request_status": "success",
                    "ownership": {"released": False}}
        if self.holder != owner_id or (
                mode is not None and self.mode != mode):
            raise self._conflict()
        self.history.append(("release_ownership", mode, owner_id))
        self.holder = None
        self.mode = None
        self.lease_id = None
        return {"request_status": "success", "ownership": {"released": True}}

    def close(self) -> None:
        pass


def _integrated(tmp_path, monkeypatch, *, manual_max_commands=3,
                ems_max_writes_per_boot=None, initial_mode=0,
                initial_schedule=(0, 0, 0), partial_fault_mask=False):
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir(parents=True, exist_ok=True)
    clock = FakeClock(datetime.now(timezone.utc) - timedelta(seconds=1))
    owner, _ = _owner(owner_dir, transport=FakeReadTransport(), clock=clock)
    try:
        snapshot = owner.run_cycle()
    finally:
        owner.close()
    snapshot["gateway"]["gateway_session_id"] = "test-session"
    for block in snapshot["blocks"].values():
        block.setdefault("provenance", {})[
            "gateway_session_id"] = "test-session"
    snapshot_client = NS(fetch_snapshot=lambda: snapshot, close=lambda: None)
    monkeypatch.setattr(
        snapshot_views, "snapshot_client_for_device",
        lambda _device: snapshot_client)

    gateway = IntegratedGateway()
    gateway.blocks[0x1110] = [int(initial_mode)]
    gateway.set_schedule(*initial_schedule)
    if partial_fault_mask:
        from test_phase9_manual import _partial
        _partial(snapshot, snapshot_client)
        gateway.blocks[0x0400] = list(
            snapshot["blocks"]["realtime_sysinfo_mask"]["raw_words"])
    ownership = SimulatedOwnership()

    viewer_dir = tmp_path / "viewer"
    viewer_dir.mkdir(parents=True, exist_ok=True)
    app, home, production, manager, _fake, auth_path = _control_service(
        viewer_dir)
    auth_data = json.loads(auth_path.read_text())
    auth_data["max_commands"] = int(manual_max_commands)
    auth_path.write_text(json.dumps(auth_data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    remote = CommunicationInterface(
        "direct", transport="remote_rtu", address="127.0.0.1",
        port=18080, gateway_channel="inverter_1", use_tls=False)
    local = CommunicationInterface(
        "owner", transport="shared_snapshot", address="127.0.0.1",
        port=18082, use_tls=False)
    # Dataclasses.replace works on the production Device type.
    from dataclasses import replace as dc_replace
    device = dc_replace(home, transport="shared_snapshot",
                        interfaces=(remote, local), active_interface="owner",
                        port=18082)
    runtime.settings = dc_replace(
        runtime.settings, devices=(device, runtime.settings.devices[1]))
    manager.physical_client_factory = lambda _auth: gateway
    manager.physical_post_write_wait_s = 0.0
    monkeypatch.setattr(
        manager, "_local_ownership_client", lambda _device: ownership)

    ems_dir = tmp_path / "ems"
    controller, _, _, controller_clock = _controller(
        ems_dir, gateway=gateway, ownership=ownership, api_enabled=True)
    if ems_max_writes_per_boot is not None:
        from dataclasses import replace as dc_replace
        controller.config = dc_replace(
            controller.config,
            execution=dc_replace(
                controller.config.execution,
                max_writes_per_boot=int(ems_max_writes_per_boot)))
        controller.execution.config = controller.config
        controller.execution.execution_config = controller.config.execution
    api = StatusApi(controller.config.api, controller).start()
    proxy = EmsControllerProxy(EmsControllerViewConfig(
        enabled=True, address="127.0.0.1", port=api.port,
        status_token_file=str(ems_dir / "api.token"),
        config_token_file=str(ems_dir / "configuration.token")))
    runtime.ems_controller_proxy = proxy

    def sync_snapshot():
        now = datetime.now(timezone.utc)
        sequence = int(snapshot["sequence"]) + 1
        snapshot["sequence"] = sequence
        snapshot["generated_at"] = now.isoformat()
        snapshot["cycle_started_at"] = (
            now - timedelta(milliseconds=100)).isoformat()
        snapshot["cycle_completed_at"] = now.isoformat()
        snapshot["gateway"]["gateway_session_id"] = "test-session"
        for block in snapshot["blocks"].values():
            provenance = block.setdefault("provenance", {})
            provenance["gateway_session_id"] = "test-session"
            provenance["acquisition_sequence"] = sequence
            if block.get("outcome") == "success":
                block["request_started_at"] = now.isoformat()
                block["response_received_at"] = now.isoformat()
                block["observed_sequence"] = sequence
                block["fresh"] = True
        snapshot["blocks"]["energy_storage_mode"]["raw_words"] = [
            gateway.mode()]
        snapshot["blocks"]["passive_schedule"]["raw_words"] = (
            gateway.schedule_words())
        snapshot["blocks"]["passive_timeout_action"]["raw_words"] = list(
            gateway.blocks[0x1184])

    sync_snapshot()
    return NS(
        app=app, device=device, home=home, production=production,
        manager=manager, auth_path=auth_path, runtime=runtime,
        gateway=gateway, ownership=ownership, snapshot=snapshot,
        snapshot_client=snapshot_client, controller=controller,
        controller_clock=controller_clock, proxy=proxy, api=api,
        ems_dir=ems_dir, sync=sync_snapshot,
        close=lambda: (api.stop(), controller.close()))


async def _post(client, device_id, path, body):
    response = await client.post(
        f"/api/v1/ems/devices/{device_id}/control/{path}", json=body)
    return await response.json()


def test_full_manual_autonomous_lifecycle_and_budget_independence(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path, monkeypatch, manual_max_commands=3)
    try:
        snapshot_path = h.ems_dir / "state" / "original-snapshot.json"
        start = h.proxy.execution_action("start", {})
        assert start["request_status"] == "success", start
        assert h.gateway.mode() == 3
        assert h.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert h.controller.execution_status()["write_count_boot"] == 2
        original_bytes = snapshot_path.read_bytes()
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "lifecycle",
                     "max_commands": 3})
                assert started["request_status"] == "success", started
                state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                guard = state["manual_research"]["ems_guard"]
                assert guard["blocked"] is True
                assert guard["state"] == STATE_ACTIVE

                # Manual writes are blocked until the explicit EMS handover.
                writes_before = len(h.gateway.write_attempts)
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                review = await _post(client, h.device.id, "review", {})
                assert review["review"]["executable"] is True, review
                refused = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert refused["request_status"] == "failure"
                assert refused["error_category"] == "manual_handover_required"
                assert len(h.gateway.write_attempts) == writes_before

                handover = h.proxy.execution_action("manual-control", {})
                assert handover["request_status"] == "success", handover
                published = h.controller.published_execution_status()
                assert published["state"] == STATE_MANUAL_OWNERSHIP
                assert published["ownership"]["held"] is False
                assert h.ownership.holder is None

                for value in (197, 400):
                    proposed = await _post(
                        client, h.device.id, "propose",
                        {"values": {"blo_w": value}})
                    assert proposed["request_status"] == "success", proposed
                    reviewed = await _post(
                        client, h.device.id, "review", {})
                    assert reviewed["review"]["executable"] is True, reviewed
                    applied = await (await _phase2c_bound_apply_post(
                        client, h.device.id,
                        {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert h.gateway.schedule() == {
                        "gdes_w": 0, "blo_w": value, "bup_w": 400}
                    assert h.ownership.holder is None
                    h.sync()
                    ems_status = h.controller.execution_status()
                    assert ems_status["write_count_boot"] == 2
                    assert ems_status["state"] == STATE_MANUAL_OWNERSHIP
                    assert snapshot_path.read_bytes() == original_bytes

                restored = await _post(
                    client, h.device.id, "restore",
                    {"recovery_wait_s": 0})
                assert restored["request_status"] == "success", restored
                assert restored["restoration_verified"] is True
                assert h.gateway.mode() == 3
                assert h.gateway.schedule() == {
                    "gdes_w": 0, "blo_w": 100, "bup_w": 400}
                assert snapshot_path.read_bytes() == original_bytes
                manual_state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                budget = manual_state["manual_research"]["command_budget"]
                assert budget["total_authorized"] == 3
                assert budget["commands_consumed"] == 3
                assert budget["commands_remaining"] == 0
                ems_status = h.controller.execution_status()
                assert ems_status["write_count_boot"] == 2
                assert ems_status["restoration_write_reserve"] == 2
                ended = await _post(
                    client, h.device.id, "session/end", {})
                assert ended["request_status"] == "success", ended

                returned = h.proxy.execution_action("start", {})
                assert returned["request_status"] == "success", returned
                active = h.controller.execution_status()
                assert active["state"] == STATE_ACTIVE
                assert active["ownership"]["held"] is True
                assert active["write_count_boot"] == 2
                assert active["restoration_required"] is True
                assert active["restoration_write_reserve"] == 2
                assert h.ownership.holder is not None
                h.sync()

                writes_before_supervision = len(h.gateway.write_attempts)
                supervised = h.controller.execution.supervise()
                assert supervised["state"] == STATE_ACTIVE
                assert supervised["last_verified_actual"]["mode"] == 3
                assert supervised["last_verified_actual"]["blo_w"] == 100
                assert len(h.gateway.write_attempts) == (
                    writes_before_supervision)
                assert snapshot_path.read_bytes() == original_bytes
                original = json.loads(snapshot_path.read_text())["original"]
                assert original["mode"] == 0
                assert original["gdes_w"] == 0
                assert original["blo_w"] == 0
                assert original["bup_w"] == 0

                # Autonomous restoration remains independent and exact.
                stop = h.proxy.execution_action("stop-restore", {})
                assert stop["request_status"] == "success", stop
                assert h.gateway.mode() == 0
                assert h.gateway.schedule() == {
                    "gdes_w": 0, "blo_w": 0, "bup_w": 0}

        asyncio.run(run())
    finally:
        h.close()


def _standalone_capture(tmp_path, monkeypatch):
    from ari_sofar.control.audit import ControlAuditStore
    from test_control_recovery import _capture, _authorization

    capture = _capture(tmp_path)
    auth_path = _authorization(tmp_path, capture)
    audit = tmp_path / "control-audit.sqlite"
    store = ControlAuditStore(audit)
    sid = store.begin_session(
        device_id="inverter_home", firmware="V120005", operator="owner",
        started_at=datetime.now(timezone.utc).isoformat())
    store.db.execute(
        "UPDATE control_sessions SET session_id=? WHERE session_id=?",
        (capture["audit_session_id"], sid))
    store.db.commit()
    store.close()
    return capture, auth_path, audit


def test_standalone_recovery_acquires_shared_snapshot_owner_per_command_window(
        tmp_path, monkeypatch):
    capture, auth_path, audit = _standalone_capture(tmp_path, monkeypatch)
    registers = {
        0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
        0x1110: [3],
    }
    events = []

    class LocalOwnership:
        def __init__(self):
            self.active = False

        def acquire(self, owner_id, *, ttl_s, reason):
            assert self.active is False
            self.active = True
            events.append(("local_acquire", owner_id))
            return {"request_status": "success"}

        def release(self, owner_id):
            assert self.active is True
            self.active = False
            events.append(("local_release", owner_id))
            return {"request_status": "success"}

    class Client:
        def __init__(self, **_kwargs):
            self.active = False

        def acquire_ownership(self, *, owner_id, mode, ttl_s, reason):
            assert self.active is False
            self.active = True
            events.append(("gateway_acquire", mode, owner_id))
            return {"ownership": {"lease_id": "lease-1",
                                  "mode": mode, "owner_id": owner_id}}

        def release_ownership(self, *, reason):
            assert self.active is True
            self.active = False
            events.append(("gateway_release", reason))
            return {"ownership": {"released": True}}

        def readback(self, *, register_address, register_width):
            assert self.active is True
            events.append(("readback", register_address))
            return {"raw_words": registers[register_address][:]}

        def write_words(self, words, *, register_address, register_width):
            assert self.active is True
            registers[register_address] = list(words)
            events.append(("write", register_address))
            return {"readback_raw_words": list(words),
                    "readback_match": True,
                    "request_id": "synthetic-request"}

    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {
                "session": {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256":
                        capture["snapshot_integrity_sha256"],
                    "original_values": capture["original_values"],
                },
                "physical_write_authorized": False,
            }
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(
                    requested=body["action"] == "resume",
                    actual=("online" if body["action"] == "resume"
                            else "paused"))
                events.append(("viewer_gate", body["action"]))
            return {**acquisition, "in_flight": 0}
        return {"requested": True, "actual": "online", "in_flight": 0}

    preflight = []

    def check(address, *_args):
        # Preflight runs while the local acquisition owner is still polling.
        assert local.active is False
        preflight.append(address)
        events.append(("preflight", address))

    local = LocalOwnership()
    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    assert recovery.recover(
        capture, base="http://127.0.0.1:8788",
        authorization_path=auth_path, audit_path=audit,
        journal_path=tmp_path / "attempt.json",
        preflight_check=check, local_ownership=local) is True
    assert preflight == [0x1187, 0x1110]
    assert registers == {0x1187: [0] * 6, 0x1110: [0]}
    assert local.active is False
    # The local owner is reacquired only after each fresh preflight and
    # released before Viewer acquisition resumes; gateway ownership spans the
    # whole protected operation.
    for address in (0x1187, 0x1110):
        p = events.index(("preflight", address))
        assert events[p + 1] == ("viewer_gate", "pause")
        assert events[p + 2][0] == "local_acquire"
    assert events[0][0] == "gateway_acquire"
    assert events[-1][0] == "gateway_release"
    local_indices = [i for i, e in enumerate(events)
                     if e[0] == "local_acquire"]
    release_indices = [i for i, e in enumerate(events)
                       if e[0] == "local_release"]
    gate_resume_indices = [i for i, e in enumerate(events)
                           if e == ("viewer_gate", "resume")]
    assert len(local_indices) == len(release_indices) == 2
    for acquire_i, release_i, resume_i in zip(
            local_indices, release_indices, gate_resume_indices):
        assert acquire_i < release_i < resume_i


def test_recovery_local_ownership_failure_refuses_without_writes(
        tmp_path, monkeypatch):
    capture, auth_path, audit = _standalone_capture(tmp_path, monkeypatch)
    registers = {
        0x1187: [0xFFFF, 0xFFEA, 0, 41, 0, 209],
        0x1110: [3],
    }
    events = []
    actions = []

    class LocalOwnership:
        def acquire(self, owner_id, *, ttl_s, reason):
            events.append("local_failed")
            raise SnapshotClientError(
                "owner lease held by autonomous_control",
                category="ownership_conflict")

        def release(self, owner_id):
            raise AssertionError("no local lease was acquired")

    class Client:
        def __init__(self, **_kwargs):
            pass

        def acquire_ownership(self, *, owner_id, mode, ttl_s, reason):
            events.append("gateway_acquired")
            return {"ownership": {"lease_id": "lease-1",
                                  "mode": mode, "owner_id": owner_id}}

        def release_ownership(self, *, reason):
            events.append("gateway_released")

        def readback(self, *, register_address, register_width):
            raise AssertionError("no readback after local handover failure")

        def write_words(self, *args, **kwargs):
            raise AssertionError("no write after local handover failure")

    acquisition = {"requested": True, "actual": "online"}

    def api(_base, method, path, body=None):
        if path.endswith("/control"):
            return {
                "session": {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "snapshot_integrity_sha256":
                        capture["snapshot_integrity_sha256"],
                    "original_values": capture["original_values"]},
                "physical_write_authorized": False}
        if path.endswith("/acquisition"):
            if method == "PUT":
                acquisition.update(requested=body["action"] == "resume",
                                   actual=("online" if body["action"] ==
                                           "resume" else "paused"))
                actions.append(body["action"])
            return {**acquisition, "in_flight": 0}
        return {"requested": True, "actual": "online", "in_flight": 0}

    monkeypatch.setattr(recovery, "_api", api)
    monkeypatch.setattr(recovery, "PhysicalCommandClient", Client)
    with pytest.raises(recovery.RecoveryRefused,
                       match="Local acquisition ownership handover failed"):
        recovery.recover(
            capture, base="http://127.0.0.1:8788",
            authorization_path=auth_path, audit_path=audit,
            journal_path=tmp_path / "attempt.json",
            preflight_check=lambda *_: None,
            local_ownership=LocalOwnership())
    assert actions == ["pause", "resume"]
    assert registers[0x1110] == [3]
    assert auth_path.exists()
    assert events == ["gateway_acquired", "local_failed", "gateway_released"]
    journal = [json.loads(line) for line in
               (tmp_path / "attempt.json.events.jsonl").read_text().splitlines()]
    assert any(item["event"] ==
               "recovery_local_ownership_handover_failed" for item in journal)


def _recovery_config(tmp_path):
    token = tmp_path / "read.token"
    token.write_text("synthetic-read-token")
    token.chmod(0o600)
    config = tmp_path / "config.toml"
    config.write_text(f'''database = "{tmp_path / 'production.sqlite'}"
catalogue = "{ROOT / 'registers/sofar_hyd_g3.toml'}"

[[devices]]
id = "inverter_home"
name = "ARI"
model = "HYD 10KTL-3PH"
firmware = "V120005"
protocol_version = "01.36"
enabled = true
control_enabled = true
catalogue = "sofar_hyd_g3_v06"
active_interface = "owner"

[[devices.interfaces]]
id = "remote"
transport = "remote_rtu"
enabled = true
address = "127.0.0.1"
port = 18080
gateway_channel = "inverter_1"
token_file = "{token}"
use_tls = false

[[devices.interfaces]]
id = "owner"
transport = "shared_snapshot"
enabled = true
address = "127.0.0.1"
port = 18082
token_file = "{token}"
use_tls = false
''', encoding="utf-8")
    return config


def test_production_local_ownership_selects_only_shared_snapshot(tmp_path):
    config = _recovery_config(tmp_path)
    helper = recovery.production_local_ownership(config)
    assert helper is not None
    assert helper.device.id == "inverter_home"
    assert helper._client is None

    token = tmp_path / "read.token"
    remote_config = tmp_path / "remote.toml"
    remote_config.write_text(f'''database = "{tmp_path / 'production.sqlite'}"
catalogue = "{ROOT / 'registers/sofar_hyd_g3.toml'}"

[[devices]]
id = "inverter_home"
name = "ARI"
model = "HYD 10KTL-3PH"
firmware = "V120005"
protocol_version = "01.36"
enabled = true
control_enabled = true
catalogue = "sofar_hyd_g3_v06"
transport = "remote_rtu"
address = "127.0.0.1"
port = 18080
gateway_channel = "inverter_1"
token_file = "{token}"
use_tls = false
''', encoding="utf-8")
    assert recovery.production_local_ownership(remote_config) is None


def test_manual_stale_snapshot_and_lost_ownership_fail_closed_without_writes(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path, monkeypatch, manual_max_commands=4)
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "stale-lease",
                     "max_commands": 4})
                assert started["request_status"] == "success", started

                async def propose_review(value):
                    proposed = await _post(
                        client, h.device.id, "propose",
                        {"values": {"blo_w": value}})
                    assert proposed["request_status"] == "success", proposed
                    reviewed = await _post(client, h.device.id, "review", {})
                    assert reviewed["review"]["executable"] is True, reviewed

                await propose_review(197)
                # Stale owner publication must fail closed before any write.
                old = (datetime.now(timezone.utc) -
                       timedelta(hours=1)).isoformat()
                h.snapshot["generated_at"] = old
                for block in h.snapshot["blocks"].values():
                    if block.get("outcome") == "success":
                        block["request_started_at"] = old
                        block["response_received_at"] = old
                writes_before = len(h.gateway.write_attempts)
                stale = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert stale["request_status"] == "failure", stale
                assert stale["physical_transmission"] is False
                assert len(h.gateway.write_attempts) == writes_before
                assert h.gateway.schedule() == {
                    "gdes_w": 0, "blo_w": 100, "bup_w": 400}

                # Fresh evidence restored, but a competing local owner lease
                # denies handover: fail closed, no write, explicit retry works.
                h.sync()
                await propose_review(197)
                h.ownership.fail_acquire = True
                conflict = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert conflict["request_status"] == "failure", conflict
                assert "local_acquisition_ownership_handover_failed" in str(
                    conflict)
                assert conflict["physical_transmission"] is False
                assert len(h.gateway.write_attempts) == writes_before
                assert h.gateway.schedule()["blo_w"] == 100

                h.ownership.fail_acquire = False
                await propose_review(197)
                applied = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert applied["request_status"] == "success", applied
                assert h.gateway.schedule() == {
                    "gdes_w": 0, "blo_w": 197, "bup_w": 400}
                restored = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert restored["restoration_verified"] is True, restored
                assert h.gateway.schedule()["blo_w"] == 100
                assert (await _post(
                    client, h.device.id, "session/end", {}))[
                        "request_status"] == "success"
        asyncio.run(run())
        assert h.controller.execution_status()["write_count_boot"] == 2
    finally:
        h.close()


def test_manual_budget_independent_and_reserves_restoration(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path, monkeypatch, manual_max_commands=2)
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()
        snapshot_path = h.ems_dir / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "manual-budget",
                     "max_commands": 2})
                assert started["request_status"] == "success", started
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                reviewed = await _post(client, h.device.id, "review", {})
                assert reviewed["review"]["executable"] is True, reviewed
                first = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert first["request_status"] == "success", first
                state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                budget = state["manual_research"]["command_budget"]
                assert budget["total_authorized"] == 2
                assert budget["commands_consumed"] == 1
                assert budget["commands_reserved_for_restoration"] == 1
                assert budget["commands_available_for_experiments"] == 0
                assert h.controller.execution_status()["write_count_boot"] == 2
                assert h.controller.execution_status()[
                    "restoration_write_reserve"] == 2
                assert snapshot_path.read_bytes() == original_bytes

                # The only remaining manual command is reserved for restoration.
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 400}})
                reviewed = await _post(client, h.device.id, "review", {})
                assert reviewed["review"]["executable"] is True, reviewed
                writes_before = len(h.gateway.write_attempts)
                refused = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert refused["request_status"] == "failure", refused
                assert "restoration_command_budget_reserved" in str(refused)
                assert len(h.gateway.write_attempts) == writes_before
                assert h.gateway.schedule()["blo_w"] == 197

                restored = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert restored["restoration_verified"] is True, restored
                assert h.gateway.schedule() == {
                    "gdes_w": 0, "blo_w": 100, "bup_w": 400}
                assert (await _post(
                    client, h.device.id, "session/end", {}))[
                        "request_status"] == "success"
        asyncio.run(run())
        # The autonomous per-boot budget is unchanged by all manual commands.
        returned = h.proxy.execution_action("start", {})
        assert returned["request_status"] == "success", returned
        status = h.controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["write_count_boot"] == 2
        assert status["restoration_write_reserve"] == 2
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        h.close()


def test_controller_restart_during_manual_ownership_preserves_obligations(
        tmp_path, monkeypatch):
    from test_ems_controller import ReadOnlyFakeTransport

    h = _integrated(tmp_path, monkeypatch, manual_max_commands=4)
    replacement = {"controller": None, "api": None}
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()
        snapshot_path = h.ems_dir / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "restart-manual",
                     "max_commands": 4})
                assert started["request_status"] == "success", started
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                await _post(client, h.device.id, "review", {})
                applied = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert applied["request_status"] == "success", applied
                h.sync()

                # Restart the EMS controller while manual ownership is active.
                h.controller.close()
                h.api.stop()
                restarted = ShadowController(
                    h.controller.config,
                    transport=ReadOnlyFakeTransport(),
                    execution_reader=h.gateway, execution_writer=h.gateway,
                    execution_ownership=h.ownership,
                    clock=h.controller_clock.monotonic,
                    wall_clock=h.controller_clock.wall)
                restarted_api = StatusApi(
                    restarted.config.api, restarted).start()
                replacement.update(controller=restarted, api=restarted_api)
                h.runtime.ems_controller_proxy = EmsControllerProxy(
                    EmsControllerViewConfig(
                        enabled=True, address="127.0.0.1",
                        port=restarted_api.port,
                        status_token_file=str(h.ems_dir / "api.token"),
                        config_token_file=str(
                            h.ems_dir / "configuration.token")))
                status = restarted.execution_status()
                assert status["state"] == STATE_MANUAL_OWNERSHIP
                assert status["ownership"]["held"] is False
                assert status["restoration_required"] is True
                assert status["write_count_boot"] == 2
                assert snapshot_path.read_bytes() == original_bytes
                h.sync()

                state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                assert state["manual_research"]["ems_guard"]["state"] == (
                    STATE_MANUAL_OWNERSHIP)
                assert state["manual_research"]["ems_guard"]["blocked"] is False

                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 400}})
                await _post(client, h.device.id, "review", {})
                continued = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert continued["request_status"] == "success", continued
                assert h.gateway.schedule()["blo_w"] == 400
                restored = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert restored["restoration_verified"] is True, restored
                assert h.gateway.schedule()["blo_w"] == 100
                assert (await _post(
                    client, h.device.id, "session/end", {}))[
                        "request_status"] == "success"
                returned = h.runtime.ems_controller_proxy.execution_action(
                    "start", {})
                assert returned["request_status"] == "success", returned
                active = restarted.execution_status()
                assert active["state"] == STATE_ACTIVE
                assert active["write_count_boot"] == 2
                assert active["restoration_required"] is True
                assert snapshot_path.read_bytes() == original_bytes
                supervised = restarted.execution.supervise()
                assert supervised["state"] == STATE_ACTIVE
                assert supervised["last_verified_actual"]["blo_w"] == 100
        asyncio.run(run())
    finally:
        if replacement["api"] is not None:
            replacement["api"].stop()
        if replacement["controller"] is not None:
            replacement["controller"].close()
        else:
            h.close()


def test_viewer_shutdown_during_manual_operation_recovers_capture(
        tmp_path, monkeypatch):
    from ari_sofar.control.interactive import InteractiveControlManager
    from ari_sofar.control.audit import ControlAuditStore

    h = _integrated(tmp_path, monkeypatch, manual_max_commands=4)
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "viewer-shutdown",
                     "max_commands": 4})
                assert started["request_status"] == "success", started
                session_id = started["session"]["session_id"]
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                await _post(client, h.device.id, "review", {})
                applied = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert applied["request_status"] == "success", applied
                assert h.gateway.schedule()["blo_w"] == 197
                h.sync()
                writes_before = len(h.gateway.write_attempts)

                h.runtime.begin_shutdown()
                refused_restore = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert refused_restore["status"] == (
                    "REFUSED_SERVICE_SHUTTING_DOWN")
                refused_end = await _post(
                    client, h.device.id, "session/end", {})
                assert refused_end["status"] == (
                    "REFUSED_SERVICE_SHUTTING_DOWN")
                assert len(h.gateway.write_attempts) == writes_before
                assert h.gateway.schedule()["blo_w"] == 197
                capture = (
                    h.production.parent / "control-recovery-snapshots" /
                    (session_id + ".json"))
                assert capture.is_file()
                assert capture.stat().st_mode & 0o077 == 0

                # A fresh Viewer manager after the interrupted session loads
                # only the immutable restoration obligation, no auto write.
                recovered = InteractiveControlManager(
                    h.runtime,
                    physical_authorization_path=h.auth_path)
                recovered.physical_authorization_template_path = (
                    h.manager.physical_authorization_template_path)
                recovered.physical_client_factory = lambda _auth: h.gateway
                recovered.physical_post_write_wait_s = 0.0
                session = recovered._sessions[h.device.id]
                assert session["session_id"] == session_id
                assert session["recovery_requires_reconciliation"] is True
                assert session["original"]["energy_storage_mode"] == 3
                assert session["original"]["blo_w"] == 100
                assert session["current_verified"]["blo_w"] == 197
                assert recovered.apply(
                    h.device.id)["error_category"] == (
                        "recovered_session_restoration_only")
                assert recovered.end_session(h.device.id)["status"] == (
                    "REFUSED_UNRESTORED_SETTINGS")
                assert len(h.gateway.write_attempts) == writes_before
                assert h.gateway.schedule()["blo_w"] == 197
                audit_path = h.production.parent / (
                    "ari-sofar-control-audit.sqlite")
                store = ControlAuditStore(audit_path, read_only=True)
                try:
                    audit = store.session(session["audit_session_id"])
                    assert audit["status"] == "in_progress"
                finally:
                    store.close()
        asyncio.run(run())
    finally:
        h.close()


def test_uncertain_manual_write_reconciles_without_retry_or_auto_restore(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path, monkeypatch, manual_max_commands=4)
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()
        snapshot_path = h.ems_dir / "state" / "original-snapshot.json"
        original_bytes = snapshot_path.read_bytes()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "uncertain-manual",
                     "max_commands": 4})
                assert started["request_status"] == "success", started
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                await _post(client, h.device.id, "review", {})
                writes_before = len(h.gateway.writes)
                h.gateway.write_mode = "outcome_unknown"
                failed = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert failed["request_status"] == "failure", failed
                assert failed["status"] == "PHYSICAL_WRITE_OUTCOME_UNKNOWN"
                assert failed["physical_transmission"] is True
                assert len(h.gateway.writes) == writes_before
                assert h.gateway.schedule()["blo_w"] == 100
                assert h.ownership.holder is None
                state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                uncertain = state["manual_research"]["restoration"][
                    "uncertain_writes"]
                assert uncertain and uncertain[0]["register_address"] == 0x1187
                refused_end = await _post(
                    client, h.device.id, "session/end", {})
                assert refused_end["request_status"] == "failure"
                assert refused_end["status"] == (
                    "REFUSED_UNCERTAIN_PHYSICAL_WRITE")

                # Explicit restore reconciles by fresh readback (actual is
                # still original 100); no automatic retry/write occurs.
                h.gateway.write_mode = None
                restored = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert restored["request_status"] == "success", restored
                assert restored["restoration_verified"] is True
                assert restored["uncertain_write_reconciliation"][
                    "reconciled"] is True
                assert len(h.gateway.writes) == writes_before
                assert h.gateway.schedule()["blo_w"] == 100
                assert snapshot_path.read_bytes() == original_bytes
                ended = await _post(client, h.device.id, "session/end", {})
                assert ended["request_status"] == "success", ended
        asyncio.run(run())
    finally:
        h.close()


def test_failed_manual_restoration_readback_reconciles_without_retry(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path, monkeypatch, manual_max_commands=4)
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op",
                     "experiment_id": "failed-manual-restore",
                     "max_commands": 4})
                assert started["request_status"] == "success", started
                await _post(client, h.device.id, "propose",
                            {"values": {"blo_w": 197}})
                await _post(client, h.device.id, "review", {})
                applied = await (await _phase2c_bound_apply_post(
                    client, h.device.id, {"recovery_wait_s": 0})).json()
                assert applied["request_status"] == "success", applied
                assert h.gateway.schedule()["blo_w"] == 197
                writes_before = len(h.gateway.writes)

                # The restoration write reached the device (100) but the
                # immediate readback mismatched. No automatic retry follows.
                h.gateway.write_mode = "readback_mismatch"
                failed = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert failed["request_status"] == "failure", failed
                assert failed["status"] == "PHYSICAL_READBACK_MISMATCH"
                assert len(h.gateway.writes) == writes_before + 1
                assert h.gateway.schedule()["blo_w"] == 100
                state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                assert state["manual_research"]["restoration"][
                    "requires_reconciliation"] is True
                refused_end = await _post(
                    client, h.device.id, "session/end", {})
                assert refused_end["status"] == (
                    "REFUSED_UNCERTAIN_PHYSICAL_WRITE")

                # Explicit restore reconciles read-only: device is already
                # back at original 100, so no blind retry write is sent.
                h.gateway.write_mode = None
                reconciled = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert reconciled["request_status"] == "success", reconciled
                assert reconciled["restoration_verified"] is True
                assert reconciled["uncertain_write_reconciliation"][
                    "reconciled"] is True
                assert len(h.gateway.writes) == writes_before + 1
                assert h.gateway.schedule()["blo_w"] == 100
                ended = await _post(client, h.device.id, "session/end", {})
                assert ended["request_status"] == "success", ended
        asyncio.run(run())
    finally:
        h.close()


def test_gateway_reconnection_after_manual_return_supervises_without_writes(
        tmp_path, monkeypatch):
    h = _integrated(tmp_path, monkeypatch, manual_max_commands=4)
    try:
        assert h.proxy.execution_action("start", {})["request_status"] == "success"
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        h.sync()

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "reconnect",
                     "max_commands": 4})
                assert started["request_status"] == "success", started
                restored = await _post(
                    client, h.device.id, "restore", {"recovery_wait_s": 0})
                assert restored["restoration_verified"] is True, restored
                await _post(client, h.device.id, "session/end", {})
                returned = h.proxy.execution_action("start", {})
                assert returned["request_status"] == "success", returned
                h.sync()

                writes_before = len(h.gateway.write_attempts)
                h.gateway.fail_read = True
                lost = h.controller.execution.supervise()
                assert lost["state"] == STATE_COMMUNICATION_LOST
                assert len(h.gateway.write_attempts) == writes_before
                h.gateway.fail_read = False
                recovered = h.controller.execution.supervise()
                assert recovered["state"] == STATE_ACTIVE
                assert len(h.gateway.write_attempts) == writes_before
                assert recovered["last_verified_actual"]["blo_w"] == 100
                events = [
                    event["event"] for event in
                    h.controller.events(limit=100)["events"]]
                assert "autonomous_communication_lost" in events
                assert "autonomous_communication_recovered" in events
        asyncio.run(run())
    finally:
        h.close()


def _exact_ari_harness(tmp_path, monkeypatch):
    """Build the exact known ARI production EMS/Viewer state synthetically."""
    from ari_sofar.ems_controller.plan import BLOCK_SPECS, supported_runs
    from test_ems_controller import ReadOnlyFakeTransport
    from test_ems_phase8_2a import _rewrite_persisted_state

    h = _integrated(
        tmp_path, monkeypatch, manual_max_commands=3,
        ems_max_writes_per_boot=8, initial_mode=3,
        initial_schedule=(0, 0, 0), partial_fault_mask=True)
    assert h.device.firmware == "V120005"
    assert h.device.protocol_version == "01.36"
    assert h.device.transport == "shared_snapshot"
    mask = h.snapshot["blocks"]["realtime_sysinfo_mask"]["raw_words"]
    assert mask == h.gateway.blocks[0x0400]
    assert supported_runs(
        BLOCK_SPECS["fault_words_1_18"], mask, 0x0400) == ((0x0405, 12),)
    assert supported_runs(
        BLOCK_SPECS["fault_words_19_30"], mask, 0x0400) == ((0x0432, 12),)
    fault_1_18 = h.snapshot["blocks"]["fault_words_1_18"]
    assert fault_1_18["outcome"] == "unsupported_by_mask"
    assert fault_1_18["capability_mask"]["partial"] is True
    assert fault_1_18["capability_mask"]["supported_addresses"] == list(
        range(0x0405, 0x0411))
    assert h.snapshot["blocks"]["fault_words_19_30"]["outcome"] == (
        "success")
    assert h.gateway.mode() == 3
    assert h.gateway.blocks[0x1184] == [0, 0]
    assert h.gateway.schedule() == {
        "gdes_w": 0, "blo_w": 0, "bup_w": 0}

    snapshot_path = h.ems_dir / "state" / "original-snapshot.json"
    started = h.proxy.execution_action("start", {})
    assert started["request_status"] == "success", started
    assert h.gateway.mode() == 3
    assert h.gateway.schedule() == {
        "gdes_w": 0, "blo_w": 100, "bup_w": 400}
    assert h.gateway.write_attempts[-1] == (
        0x1187, encode_schedule({"gdes_w": 0, "blo_w": 100, "bup_w": 400}))
    assert h.controller.execution_status()["write_count_boot"] == 1
    original_document = json.loads(snapshot_path.read_text())
    assert original_document["original"]["mode"] == 3
    assert original_document["original"]["gdes_w"] == 0
    assert original_document["original"]["blo_w"] == 0
    assert original_document["original"]["bup_w"] == 0
    assert original_document["original"]["timeout_s"] == 0
    assert original_document["original"]["timeout_action"] == 0
    assert original_document["original"]["raw_words"]["schedule"] == (
        encode_schedule({"gdes_w": 0, "blo_w": 0, "bup_w": 0}))
    original_bytes = snapshot_path.read_bytes()

    # Persisted exact production state: 7/8 writes consumed, 6 restart
    # recovery writes, one reserved restoration write, no normal headroom.
    config = h.controller.config
    h.controller.close()
    h.api.stop()
    _rewrite_persisted_state(
        config, STATE_ACTIVE,
        write_count_boot=7, restart_recovery_writes=6,
        ownership_held=False, gateway_ownership=None,
        restoration_required=True, restoration_verified=False,
        unresolved_write=None, restoration_failed=False)

    restarted = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=h.gateway, execution_writer=h.gateway,
        execution_ownership=h.ownership,
        clock=h.controller_clock.monotonic,
        wall_clock=h.controller_clock.wall)
    writes_before_recovery = len(h.gateway.write_attempts)
    recovered = restarted.execution.recover_on_start()
    assert recovered["state"] == STATE_ACTIVE, recovered
    assert len(h.gateway.write_attempts) == writes_before_recovery
    restarted._evaluate_and_publish(
        restarted.clock(), restarted.wall_clock().isoformat(),
        source="synthetic_exact_ari_recovery")
    restarted_api = StatusApi(restarted.config.api, restarted).start()
    restarted_proxy = EmsControllerProxy(EmsControllerViewConfig(
        enabled=True, address="127.0.0.1", port=restarted_api.port,
        status_token_file=str(h.ems_dir / "api.token"),
        config_token_file=str(h.ems_dir / "configuration.token")))
    h.runtime.ems_controller_proxy = restarted_proxy
    h.controller = restarted
    h.api = restarted_api
    h.proxy = restarted_proxy
    h.close = lambda: (restarted_api.stop(), restarted.close())
    h.sync()

    status = restarted.execution_status()
    assert status["state"] == STATE_ACTIVE
    assert status["active_regulation"] is True
    assert status["regulation_confirmed"] is True
    assert status["write_count_boot"] == 7
    assert status["max_writes_per_boot"] == 8
    assert status["restart_recovery_writes"] == 6
    assert status["restoration_write_reserve"] == 1
    assert status["max_writes_per_boot"] - status["write_count_boot"] - \
        status["restoration_write_reserve"] == 0
    assert status["restoration_required"] is True
    assert status["restoration_verified"] is False
    assert status["unresolved_write"] is None
    assert status["restoration_failed"] is False
    assert status["desired"] == {
        "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
        "timeout_s": 0, "timeout_action": 0}
    assert status["last_verified_actual"]["mode"] == 3
    assert status["last_verified_actual"]["gdes_w"] == 0
    assert status["last_verified_actual"]["blo_w"] == 100
    assert status["last_verified_actual"]["bup_w"] == 400
    assert snapshot_path.read_bytes() == original_bytes
    return h, snapshot_path, original_bytes


def _replace_with_restarted_controller(h):
    from test_ems_controller import ReadOnlyFakeTransport

    config = h.controller.config
    h.controller.close()
    h.api.stop()
    restarted = ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=h.gateway, execution_writer=h.gateway,
        execution_ownership=h.ownership,
        clock=h.controller_clock.monotonic,
        wall_clock=h.controller_clock.wall)
    writes_before = len(h.gateway.write_attempts)
    recovered = restarted.execution.recover_on_start()
    assert recovered["state"] == STATE_ACTIVE, recovered
    assert len(h.gateway.write_attempts) == writes_before
    restarted._evaluate_and_publish(
        restarted.clock(), restarted.wall_clock().isoformat(),
        source="synthetic_post_manual_return_recovery")
    restarted_api = StatusApi(restarted.config.api, restarted).start()
    restarted_proxy = EmsControllerProxy(EmsControllerViewConfig(
        enabled=True, address="127.0.0.1", port=restarted_api.port,
        status_token_file=str(h.ems_dir / "api.token"),
        config_token_file=str(h.ems_dir / "configuration.token")))
    h.runtime.ems_controller_proxy = restarted_proxy
    h.controller = restarted
    h.api = restarted_api
    h.proxy = restarted_proxy
    h.close = lambda: (restarted_api.stop(), restarted.close())
    h.sync()
    return recovered


def test_exact_ari_production_state_manual_lifecycle_and_reserved_restoration(
        tmp_path, monkeypatch):
    h, snapshot_path, original_bytes = _exact_ari_harness(
        tmp_path / "lifecycle", monkeypatch)
    try:
        assert h.proxy.execution_action("manual-control", {})[
            "request_status"] == "success"
        published = h.controller.published_execution_status()
        assert published["state"] == STATE_MANUAL_OWNERSHIP
        assert published["ownership"]["held"] is False
        assert h.ownership.holder is None
        writes_at_handover = len(h.gateway.write_attempts)

        async def run():
            async with TestClient(TestServer(h.app)) as client:
                started = await _post(
                    client, h.device.id, "session",
                    {"operator": "test-op", "experiment_id": "exact-ari",
                     "max_commands": 3})
                assert started["request_status"] == "success", started
                original = started["session"]["original_values"]
                assert original["energy_storage_mode"] == 3
                assert original["gdes_w"] == 0
                assert original["blo_w"] == 100
                assert original["bup_w"] == 400
                assert original["timeout_s"] == 0
                assert original["timeout_action"] == 0
                budget = started["state"]["manual_research"]["command_budget"]
                assert budget["total_authorized"] == 3
                assert budget["commands_consumed"] == 0
                manual_guard_state = started["state"]["manual_research"][
                    "ems_guard"]
                assert manual_guard_state["blocked"] is False
                assert manual_guard_state["state"] == STATE_MANUAL_OWNERSHIP

                for value in (197, 400):
                    proposed = await _post(
                        client, h.device.id, "propose",
                        {"values": {"blo_w": value}})
                    assert proposed["request_status"] == "success", proposed
                    reviewed = await _post(client, h.device.id, "review", {})
                    assert reviewed["review"]["executable"] is True, reviewed
                    applied = await (await _phase2c_bound_apply_post(
                        client, h.device.id,
                        {"recovery_wait_s": 0})).json()
                    assert applied["request_status"] == "success", applied
                    assert h.gateway.mode() == 3
                    assert h.gateway.schedule() == {
                        "gdes_w": 0, "blo_w": value, "bup_w": 400}
                    status = h.controller.execution_status()
                    assert status["state"] == STATE_MANUAL_OWNERSHIP
                    assert status["write_count_boot"] == 7
                    assert snapshot_path.read_bytes() == original_bytes
                    h.sync()

                restored = await _post(
                    client, h.device.id, "restore",
                    {"recovery_wait_s": 0})
                assert restored["request_status"] == "success", restored
                assert restored["restoration_verified"] is True
                assert h.gateway.mode() == 3
                assert h.gateway.schedule() == {
                    "gdes_w": 0, "blo_w": 100, "bup_w": 400}
                status = h.controller.execution_status()
                assert status["write_count_boot"] == 7
                assert snapshot_path.read_bytes() == original_bytes
                h.sync()
                state = await (await client.get(
                    f"/api/v1/ems/devices/{h.device.id}/control")).json()
                budget = state["manual_research"]["command_budget"]
                assert budget["total_authorized"] == 3
                assert budget["commands_consumed"] == 3
                assert budget["commands_remaining"] == 0
                ended = await _post(client, h.device.id, "session/end", {})
                assert ended["request_status"] == "success", ended

                writes_before_return = len(h.gateway.write_attempts)
                returned = h.proxy.execution_action("start", {})
                assert returned["request_status"] == "success", returned
                assert len(h.gateway.write_attempts) == writes_before_return
                active = h.controller.execution_status()
                assert active["state"] == STATE_ACTIVE
                assert active["active_regulation"] is True
                assert active["regulation_confirmed"] is True
                assert active["ownership"]["held"] is True
                assert active["write_count_boot"] == 7
                assert active["restart_recovery_writes"] == 6
                assert active["restoration_write_reserve"] == 1
                assert active["restoration_required"] is True
                assert active["restoration_verified"] is False
                assert active["unresolved_write"] is None
                assert snapshot_path.read_bytes() == original_bytes
                h.sync()

                writes_before_supervision = len(h.gateway.write_attempts)
                supervised = h.controller.execution.supervise()
                assert supervised["state"] == STATE_ACTIVE
                assert len(h.gateway.write_attempts) == (
                    writes_before_supervision)
                assert snapshot_path.read_bytes() == original_bytes

        asyncio.run(run())
        assert len(h.gateway.write_attempts) == writes_at_handover + 3

        # Autonomous recovery after a controller restart with matching
        # profile requires zero writes and preserves 7/8 + reserve 1.
        recovered = _replace_with_restarted_controller(h)
        assert recovered["state"] == STATE_ACTIVE
        status = h.controller.execution_status()
        assert status["write_count_boot"] == 7
        assert status["restart_recovery_writes"] == 6
        assert status["restoration_write_reserve"] == 1
        assert status["active_regulation"] is True
        assert snapshot_path.read_bytes() == original_bytes
    finally:
        h.close()

    # Separate simulated continuation: explicit Stop & Restore returns to
    # Passive mode 3 + 0/0/0 using exactly the one remaining EMS write.
    h2, snapshot2, original2 = _exact_ari_harness(
        tmp_path / "stop-restore-continuation", monkeypatch)
    try:
        attempts_before = len(h2.gateway.write_attempts)
        stopped = h2.proxy.execution_action("stop-restore", {})
        assert stopped["request_status"] == "success", stopped
        assert stopped.get("restored_verified") is True
        assert len(h2.gateway.write_attempts) == attempts_before + 1
        assert h2.gateway.write_attempts[attempts_before] == (
            0x1187, encode_schedule({"gdes_w": 0, "blo_w": 0, "bup_w": 0}))
        assert h2.gateway.mode() == 3
        assert h2.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert h2.gateway.blocks[0x1184] == [0, 0]
        status = h2.controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["write_count_boot"] == 8
        assert status["restoration_verified"] is True
        assert status["restoration_required"] is False
        assert snapshot2.read_bytes() == original2
    finally:
        h2.close()

    # Separate profile-drift continuation: normal recovery drift cannot
    # consume the one reserved restoration write.
    h3, snapshot3, original3 = _exact_ari_harness(
        tmp_path / "profile-drift", monkeypatch)
    try:
        h3.gateway.set_schedule(0, 50, 300)
        h3.gateway.blocks[0x0404] = [1]
        transition = h3.controller.execution.supervise()
        assert transition["state"] == STATE_RECOVERING
        h3.gateway.blocks[0x0404] = [2]
        attempts_before = len(h3.gateway.write_attempts)
        blocked = h3.controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT, blocked
        assert blocked["reason"] == "write_budget_reserved_for_restoration"
        assert len(h3.gateway.write_attempts) == attempts_before
        status = h3.controller.execution_status()
        assert status["write_count_boot"] == 7
        assert status["restoration_write_reserve"] == 1
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert snapshot3.read_bytes() == original3
        # The reserved slot still restores the captured original exactly.
        stopped = h3.proxy.execution_action("stop-restore", {})
        assert stopped["request_status"] == "success", stopped
        assert len(h3.gateway.write_attempts) == attempts_before + 1
        assert h3.gateway.mode() == 3
        assert h3.gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert h3.controller.execution_status()["write_count_boot"] == 8
    finally:
        h3.close()
