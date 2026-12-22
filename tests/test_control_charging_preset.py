"""Supervised 100 W charging preset tests (synthetic virtual Modbus bench only)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command.bench_slave import VirtualSerialBench
from ari_sofar.command.unbalanced_support import PhysicalCommandTransportError
from ari_sofar.control import interactive
from ari_sofar.control.presets import get_preset
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.ems.simulator import decode_i32, encode_passive_setpoints
from ari_sofar.transport.errors import TransportError
from ari_sofar.transport.modbus_rtu import ModbusRtuTransport
from ari_sofar.web.keys import RUNTIME

from test_unbalanced_support_physical import (
    DummyOwnership, RecordingAcquisitionControl, _gateway_status_rules,
    _make_physical_service,
    _seed_zero_schedule, _write_authorization,
)

ROOT = Path(__file__).parents[1]
PRESET_ID = "activate_100w_charging"


class ReferenceChargingBank(SimulatedRegisterBank):
    """Bench-only physical response matching the observed §9.23 reference."""

    def __init__(self, *, no_charging=False, final_stuck_150=False, **kwargs):
        super().__init__(**kwargs)
        self.no_charging = bool(no_charging)
        self.final_stuck_150 = bool(final_stuck_150)

    def apply_bench_write(self, *, address, words, function_code=16):
        result = super().apply_bench_write(
            address=address, words=words, function_code=function_code)
        if result.get("applied"):
            mode = self.get_u16(0x1110)
            blo = self.get_i32(0x1189)
            if self.no_charging or mode != 3:
                self.physical_state["battery_power_w"] = 0.0
            elif self.final_stuck_150 and blo == 100:
                self.physical_state["battery_power_w"] = 150.0
            else:
                self.physical_state["battery_power_w"] = float(blo)
            self.physical_state["grid_power_w"] = float(self.get_i32(0x1187))
        return result


def _update_telemetry_from_bench(production, device_id, bench):
    state = bench.bank.physical_state
    battery = float(state.get("battery_power_w", 0.0) or 0.0)
    raw_blocks = {
        "battery1_power": int(round(battery / 10.0)) & 0xFFFF,
        "battery1_current": int(round((battery / 400.0) * 100.0)) & 0xFFFF,
        "pv1_power": 0,
        "pv2_power": 0,
        "pv1_current": 0,
        "pv2_current": 0,
        "active_power_load_system_reported": 0,
    }
    # Append a completed cycle, preserving the previous rows for concurrent
    # readers. Re-stamping one cycle cannot represent distinct samples.
    with sqlite3.connect(production) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        db.row_factory = sqlite3.Row
        now = datetime.now(timezone.utc).isoformat()
        cycle = dict(db.execute(
            "SELECT * FROM cycles WHERE device_id=? AND completed_at IS NOT NULL "
            "AND communication_outcome != 'paused' ORDER BY started_at DESC, "
            "cycle_id DESC LIMIT 1", (device_id,)).fetchone())
        previous = cycle["cycle_id"]
        cycle.update(cycle_id=now, started_at=now, completed_at=now)

        def insert(table, record):
            columns = ", ".join(record)
            marks = ", ".join("?" for _ in record)
            return db.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})",
                              tuple(record.values())).lastrowid

        insert("cycles", cycle)
        ids = {}
        for table in ("blocks", "measurements"):
            for row in db.execute(f"SELECT * FROM {table} WHERE cycle_id=?", (previous,)):
                record = dict(row)
                record.update(cycle_id=now, request_started_at=now, response_received_at=now)
                if table == "blocks":
                    old_id = record.pop("block_id")
                    ids[old_id] = insert(table, record)
                else:
                    record.pop("measurement_id")
                    record["block_id"] = ids.get(record["block_id"])
                    insert(table, record)
        db.execute(
            "UPDATE auxiliary_blocks SET request_started_at=?,response_received_at=? "
            "WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots "
            "WHERE device_id=?)", (now, now, device_id))
        db.execute(
            "UPDATE auxiliary_snapshots SET started_at=?,completed_at=? "
            "WHERE device_id=?", (now, now, device_id))
        for name, word in raw_blocks.items():
            values = {"battery1_power": battery}
            if name == "battery1_current":
                values["battery1_current"] = battery / 400.0
            elif name in ("pv1_power", "pv2_power", "pv1_current", "pv2_current"):
                values[name] = 0.0
            elif name == "active_power_load_system_reported":
                values[name] = 0.0
            value = values.get(name, 0.0)
            db.execute(
                "UPDATE measurements SET value=?, raw_words_json=?, "
                "request_started_at=?,response_received_at=? "
                "WHERE cycle_id=? AND name=?",
                (value, json.dumps([word]), now, now, now, name))
        db.commit()


class VirtualBenchPhysicalClient:
    """Existing PhysicalCommandClient interface backed by real RTU frames on PTY."""

    def __init__(self, bench, production, device_id, *,
                 update_telemetry_on_write=True):
        self.bench = bench
        self.production = production
        self.device_id = device_id
        self.update_telemetry_on_write = update_telemetry_on_write
        self.fail_predicate = None
        self.readbacks = 0

    def _transport(self):
        return ModbusRtuTransport(
            self.bench.slave_path, slave_id=1, serial_timeout_s=0.3,
            serial_min_gap_ms=20.0, allow_writes=True,
            write_allowlist=((0x1110, 1), (0x1187, 6)))

    def readback(self, *, register_address=None, register_width=None,
                 request_id=None, **kwargs):
        self.readbacks += 1
        transport = self._transport()
        try:
            words = transport.read_holding_registers(register_address,
                                                     register_width)
        except TransportError as exc:
            raise PhysicalCommandTransportError(
                str(exc), category=getattr(exc, "category", "transport_error"),
                physical_transmission=False, outcome_unknown=False,
                write_acknowledged=False) from exc
        finally:
            transport.disconnect()
        return {
            "request_status": "success",
            "operation": "readback",
            "register_address": register_address,
            "quantity": register_width,
            "raw_words": list(words),
            "physical_transmission": False,
            "outcome": "readback",
        }

    def write_words(self, words, *, register_address=None, register_width=None,
                    nonce=None, request_id=None):
        words = list(words)
        if self.fail_predicate is not None and \
                self.fail_predicate(register_address, words):
            raise PhysicalCommandTransportError(
                "synthetic Modbus exception 0x02 illegal data address",
                category="modbus_exception",
                envelope={
                    "request_status": "failure",
                    "error_category": "modbus_exception",
                    "error_message": "synthetic Modbus exception 0x02 illegal data address",
                    "outcome": "modbus_exception",
                    "outcome_unknown": False,
                    "write_acknowledged": False,
                    "physical_transmission": True,
                    "serial_transmission": True,
                    "request_id": request_id,
                },
                physical_transmission=True, outcome_unknown=False,
                write_acknowledged=False)
        transport = self._transport()
        started = time.monotonic()
        try:
            write_result = transport.write_multiple_registers(
                register_address, words)
            readback = transport.read_holding_registers(
                register_address, register_width)
        except TransportError as exc:
            raise PhysicalCommandTransportError(
                str(exc), category=getattr(exc, "category", "transport_error"),
                physical_transmission=True,
                outcome_unknown=getattr(exc, "category", "") in
                ("timeout", "gateway_timeout", "connection_lost", "protocol_error"),
                write_acknowledged=False) from exc
        finally:
            transport.disconnect()
        if register_address == 0x1187 and register_width == 6:
            gdes = decode_i32([words[0], words[1]])
            blo = decode_i32([words[2], words[3]])
            bup = decode_i32([words[4], words[5]])
            _seed_zero_schedule(self.production, self.device_id,
                                gdes=gdes, blo=blo, bup=bup)
        if self.update_telemetry_on_write:
            _update_telemetry_from_bench(self.production, self.device_id,
                                         self.bench)
        return {
            "request_status": "success",
            "operation": "write",
            "request_id": request_id,
            "gateway_session_id": "virtual-bench",
            "device_id": self.device_id,
            "firmware": "V120005",
            "protocol_version": "01.36",
            "channel": "inverter_1",
            "slave_id": 1,
            "register_address": register_address,
            "quantity": register_width,
            "function_code": 16,
            "words": words,
            "write_acknowledged": True,
            "applied": True,
            "physical_transmission": True,
            "serial_transmission": True,
            "readback_address": register_address,
            "readback_quantity": register_width,
            "readback_raw_words": list(readback),
            "readback_match": list(readback) == words,
            "outcome": "write_acknowledged_readback_verified",
            "outcome_unknown": False,
            "raw_request_hex": write_result.get("raw_request_hex"),
            "raw_response_hex": write_result.get("raw_response_hex"),
            "timing": {
                "gateway_processing_ms": round(
                    (time.monotonic() - started) * 1000.0, 3),
                "configured_min_gap_ms": 20.0,
                "effective_min_gap_ms": 20.0,
            },
        }


def _auth_commands():
    return [
        {"kind": "operating_mode", "register_address": 0x1110,
         "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        {"kind": "passive_schedule", "register_address": 0x1187,
         "width": 6, "function_code": 16,
         "gdes_min_w": -500, "gdes_max_w": 400,
         "blo_min_w": -200, "blo_max_w": 400,
         "bup_min_w": 0, "bup_max_w": 400,
         "require_blo_le_bup": True},
    ]


def _make_preset_service(tmp_path, bench, *, max_commands=12,
                         session_duration_s=600, update_telemetry_on_write=True,
                         pump=True, bank_final_stuck_150=False):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="preset-auth",
        allowed_commands=_auth_commands())
    data = json.loads(auth_path.read_text())
    data["max_commands"] = max_commands
    data["max_session_duration_s"] = session_duration_s
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    manager.physical_post_write_wait_s = 0.0
    manager.preset_poll_s = 0.01
    manager.preset_response_timeout_s = 1.5  # allow five distinct SQLite cycles on CI
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(device, feed_in=False))
    client = VirtualBenchPhysicalClient(
        bench, production, home.id,
        update_telemetry_on_write=update_telemetry_on_write)
    manager.physical_client_factory = lambda auth: client
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    # Only the bench producer may advance acquisition timestamps.
    acquisition_control._telemetry_database = None
    runtime.controls[home.id] = acquisition_control
    _update_telemetry_from_bench(production, home.id, bench)

    stop_pump = threading.Event()
    pump_thread = None
    if pump:
        def pump_loop():
            while not stop_pump.wait(0.02):
                try:
                    _update_telemetry_from_bench(production, home.id, bench)
                except Exception:
                    pass
        pump_thread = threading.Thread(target=pump_loop, daemon=True)
        pump_thread.start()

    def stop():
        stop_pump.set()
        if pump_thread is not None:
            pump_thread.join(2)

    return {
        "app": app, "home": home, "lab": lab, "production": production,
        "runtime": runtime, "manager": manager, "auth_path": auth_path,
        "client": client, "acquisition_control": acquisition_control,
        "stop": stop,
    }


def _writes(bench):
    return [
        (item["parsed_request"]["register_address"],
         item["parsed_request"]["words"])
        for item in bench.slave.requests
        if item["parsed_request"].get("function_code") == 0x10
    ]


async def _wait_preset(client, home_id, terminal=("succeeded", "failed", "cancelled"),
                       timeout_s=8.0):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        state = await (await client.get(
            f"/api/v1/ems/devices/{home_id}/control")).json()
        last = (state.get("manual_research") or {}).get("preset_execution") or {}
        if last.get("status") in terminal:
            return state, last
        await asyncio.sleep(0.02)
    raise AssertionError(f"Preset did not reach {terminal}: {last}")


def test_charging_preset_virtual_bench_preview_confirmation_success_and_restore(tmp_path):
    with VirtualSerialBench(register_bank=ReferenceChargingBank()) as bench:
        service = _make_preset_service(tmp_path, bench)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    # Preview is read-only and declarative.
                    catalog = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets")).json()
                    assert catalog["request_status"] == "success"
                    assert catalog["contract"] == "control_charging_presets_v1"
                    assert catalog["physical_transmission"] is False
                    preset = catalog["presets"][0]
                    assert preset["label"] == "Activate 100 W charging"
                    assert preset["stage_count"] == 4
                    assert [s["stage_id"] for s in preset["stages"]] == [
                        "passive_mode", "activate_350w",
                        "intermediate_150w", "final_100w"]
                    assert preset["stages"][1]["target_values"] == {
                        "gdes_w": -100, "blo_w": 350, "bup_w": 400}
                    assert preset["stages"][2]["target_values"]["blo_w"] == 150
                    assert preset["stages"][3]["target_values"]["blo_w"] == 100
                    assert preset["available"] is False
                    assert "session_required" in preset["blocker_codes"]

                    session = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op",
                              "experiment_id": "preset-test"})).json()
                    assert session["request_status"] == "success"
                    audit_id = session["session"]["audit_session_id"]
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control")).json()
                    assert state["manual_research"]["presets"][0]["available"] is True

                    # Explicit confirmation is required; no write without it.
                    refused = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={})).json()
                    assert refused["request_status"] == "failure"
                    assert refused["error_category"] == "confirmation_required"
                    assert bench.slave.requests == []

                    started = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})).json()
                    assert started["request_status"] == "success"
                    assert started["status"] == "PRESET_STARTED"
                    state, execution = await _wait_preset(
                        client, service["home"].id)
                    assert execution["status"] == "succeeded", execution
                    assert execution["completed_stages"] == 4
                    for stage in execution["stages"][1:]:
                        response = stage["response"]
                        samples = response["samples"]
                        assert len({x["cycle_id"] for x in samples}) == response["stable_cycles"]
                        assert all(x["cycle_started_at"] > response["verified_after"]
                                   for x in samples)
                        assert response["reported_grid_import_mean_w"] == -300.0
                        assert all(x["signed_difference_w"] == -250.0 for x in samples)
                    assert all(stage["status"] == "completed"
                               for stage in execution["stages"])
                    criteria = execution["success_criteria"]
                    assert criteria["charging_activation_successful"] is True
                    assert criteria["battery_charging_stabilized_near_100w"] is True
                    assert criteria["grid_power_optimization_achieved"] is None
                    assert "not evaluated" in criteria["grid_power_optimization_note"].lower()
                    assert execution["battery_power_w"] == pytest.approx(100.0)
                    assert execution["readback"]["raw_words"] == encode_passive_setpoints(
                        -100, 100, 400)
                    assert execution["readback"]["match"] is True
                    assert execution["restoration"]["required"] is True
                    # Exact verified physical sequence through real PTY/Modbus frames.
                    assert _writes(bench) == [
                        (0x1110, [3]),
                        (0x1187, encode_passive_setpoints(-100, 350, 400)),
                        (0x1187, encode_passive_setpoints(-100, 150, 400)),
                        (0x1187, encode_passive_setpoints(-100, 100, 400)),
                    ]
                    assert all(item["parsed_request"].get("crc_valid")
                               for item in bench.slave.requests)
                    assert all(item["execution_classification"] ==
                               "virtual_serial_bench"
                               for item in bench.slave.requests)
                    assert state["session"]["current_verified_values"]["gdes_w"] == -100
                    assert state["session"]["current_verified_values"]["blo_w"] == 100
                    assert state["session"]["current_verified_values"]["bup_w"] == 400

                    events = await (await client.get(
                        f"/api/v1/devices/{service['home'].id}/control-events",
                        params={"limit": 100})).json()
                    types = [item["event_type"] for item in events["events"]]
                    for expected in (
                            "interactive_control_preset_started",
                            "interactive_control_preset_stage_started",
                            "interactive_control_preset_stage_completed",
                            "interactive_control_preset_completed"):
                        assert expected in types

                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={"recovery_wait_s": 1})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert [step["kind"] for step in restored["restoration_steps"]] == [
                        "passive_schedule", "operating_mode"]
                    assert service["client"].readbacks > 0
                    ended = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session/end",
                        json={"revoke_authorization": True})).json()
                    assert ended["request_status"] == "success"

                    from ari_sofar.control.audit import ControlAuditStore
                    audit = ControlAuditStore(
                        tmp_path / "ari-sofar-control-audit.sqlite")
                    try:
                        assert audit.verify_chain(audit_id) is True
                        assert audit.verify_physical_chain(audit_id) is True
                    finally:
                        audit.close()
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_charging_preset_partial_failure_no_retry_and_exact_restoration(tmp_path):
    with VirtualSerialBench(register_bank=ReferenceChargingBank()) as bench:
        service = _make_preset_service(tmp_path, bench)
        try:
            state_fail = {"count": 0}

            def fail_second_schedule(address, words):
                if address == 0x1187:
                    state_fail["count"] += 1
                    return state_fail["count"] == 2
                return False
            service["client"].fail_predicate = fail_second_schedule

            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    started = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})).json()
                    assert started["request_status"] == "success"
                    state, execution = await _wait_preset(
                        client, service["home"].id)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] == "modbus_exception"
                    assert execution["success_criteria"][
                        "battery_charging_stabilized_near_100w"] is False
                    assert execution["restoration"]["required"] is True
                    # Mode + activation applied; intermediate failed and final never sent.
                    assert _writes(bench)[:2] == [
                        (0x1110, [3]),
                        (0x1187, encode_passive_setpoints(-100, 350, 400))]
                    assert len([item for item in bench.slave.requests
                                if item["parsed_request"].get("function_code") == 0x10]) == 2
                    assert state["session"]["current_verified_values"]["blo_w"] == 350
                    service["client"].fail_predicate = None
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={"recovery_wait_s": 1})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert len([item for item in bench.slave.requests
                                if item["parsed_request"].get("function_code") == 0x10]) == 4
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session/end",
                        json={"revoke_authorization": True})
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_charging_preset_stale_telemetry_and_no_charging_response(tmp_path):
    # Stale telemetry: no fresh observation after activation write.
    with VirtualSerialBench(register_bank=ReferenceChargingBank()) as bench:
        service = _make_preset_service(
            tmp_path, bench, update_telemetry_on_write=False, pump=False)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    service["acquisition_control"]._telemetry_database = None
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})
                    _, execution = await _wait_preset(client, service["home"].id)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] == "preset_stale_telemetry"
                    assert execution["success_criteria"][
                        "charging_activation_successful"] is False
                    assert execution["restoration"]["required"] is True
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()

    # Fresh telemetry but no charging response (bench battery remains 0 W).
    with VirtualSerialBench(
            register_bank=ReferenceChargingBank(no_charging=True)) as bench:
        noresponse = tmp_path / "noresponse"
        noresponse.mkdir()
        service = _make_preset_service(noresponse, bench, pump=True)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})
                    _, execution = await _wait_preset(client, service["home"].id)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] == "preset_no_charging_response"
                    assert execution["success_criteria"][
                        "charging_activation_successful"] is False
                    assert _writes(bench) == [
                        (0x1110, [3]),
                        (0x1187, encode_passive_setpoints(-100, 350, 400))]
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_charging_preset_cancel_and_concurrent_mutation_prevention(tmp_path):
    with VirtualSerialBench(
            register_bank=ReferenceChargingBank(no_charging=True)) as bench:
        service = _make_preset_service(tmp_path, bench, pump=True)
        service["manager"].preset_response_timeout_s = 2.0
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})
                    # Wait until activation stage is waiting for response.
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        state = await (await client.get(
                            f"/api/v1/ems/devices/{service['home'].id}/control")).json()
                        ex = state["manual_research"]["preset_execution"]
                        if ex.get("current_stage_id") == "activate_350w" and \
                                ex["stages"][1]["status"] == "command_verified":
                            break
                        await asyncio.sleep(0.02)
                    else:
                        raise AssertionError("Preset did not reach activation response wait")
                    # Concurrent manual mutation/restore/session-end are refused.
                    blocked = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/apply",
                        json={})).json()
                    assert blocked["error_category"] == "preset_execution_active"
                    blocked_restore = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={})).json()
                    assert blocked_restore["error_category"] == "preset_execution_active"
                    blocked_end = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session/end",
                        json={})).json()
                    assert blocked_end["error_category"] == "preset_execution_active"
                    # Cancel stops before advancing; no further stage writes.
                    cancelled = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/cancel", json={})).json()
                    assert cancelled["request_status"] == "success"
                    assert cancelled["status"] == "PRESET_CANCEL_REQUESTED"
                    _, execution = await _wait_preset(
                        client, service["home"].id, terminal=("cancelled",))
                    assert execution["status"] == "cancelled"
                    assert execution["error_category"] == "preset_cancelled_by_operator"
                    assert len(_writes(bench)) == 2
                    assert execution["restoration"]["required"] is True
                    # Restore & finish remains available after cancellation.
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={"recovery_wait_s": 1})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session/end",
                        json={"revoke_authorization": True})
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_charging_preset_precondition_budget_and_stabilization_distinction(tmp_path):
    with VirtualSerialBench(
            register_bank=ReferenceChargingBank(final_stuck_150=True)) as bench:
        # Too few commands to cover 4 preset writes plus 2 restoration writes.
        service = _make_preset_service(tmp_path, bench, max_commands=5)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    refused = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})).json()
                    assert refused["request_status"] == "failure"
                    assert refused["error_category"] == "preset_precondition_failed"
                    assert "preset_command_budget_insufficient" in refused["blocker_codes"]
                    assert bench.slave.requests == []
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()

    with VirtualSerialBench(
            register_bank=ReferenceChargingBank(final_stuck_150=True)) as bench:
        stabilization = tmp_path / "stabilization"
        stabilization.mkdir()
        service = _make_preset_service(stabilization, bench, pump=True)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{PRESET_ID}/activate", json={"confirmed": True})
                    _, execution = await _wait_preset(client, service["home"].id)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] in (
                        "preset_unexpected_charging_response",
                        "preset_charging_stabilization_timeout")
                    criteria = execution["success_criteria"]
                    assert criteria["charging_activation_successful"] is True
                    assert criteria["battery_charging_stabilized_near_100w"] is False
                    assert criteria["grid_power_optimization_achieved"] is None
                    # All four commands were readback/response verified through final stage.
                    assert len(_writes(bench)) == 4
                    assert execution["restoration"]["required"] is True
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_charging_preset_activity_and_system_log_mapping():
    from ari_sofar.control.activity import _control_event
    from ari_sofar.control.system_log import _map_activity_event

    event = _control_event({
        "event_id": 99,
        "created_at": "2026-12-22T15:30:00+00:00",
        "event_type": "interactive_control_preset_completed",
        "payload": {
            "preset_id": PRESET_ID,
            "status": "verified",
            "outcome": "succeeded",
            "summary": "Charging preset succeeded: Activate 100 W charging",
            "display_label": "Charging preset succeeded",
            "success_criteria": {
                "charging_activation_successful": True,
                "battery_charging_stabilized_near_100w": True,
                "grid_power_optimization_achieved": None,
            },
            "physical_transmission": False,
        },
        "device_id": "inverter_home",
        "device_name": "ARI",
    }, {"session_id": "s1", "device_id": "inverter_home"}, "ARI")
    assert event["category"] == "apply"
    assert event["result"] == "verified"
    mapped = _map_activity_event(event)
    assert mapped["event_type"] == "control_preset_completed"
    assert mapped["severity"] == "SUCCESS"
    assert mapped["verification_status"] == "preset_verified"
    assert "Charging preset succeeded" in mapped["message"]


@pytest.mark.parametrize("condition", ["pv", "stale", "missing", "mixed", "cancel", "late_pv"])
def test_preset_refusal_before_dispatch(tmp_path, monkeypatch, condition):
    with VirtualSerialBench(register_bank=ReferenceChargingBank()) as bench:
        service = _make_preset_service(tmp_path, bench)
        manager = service["manager"]
        original = interactive._live_payload
        review = manager.review
        reviewed = threading.Event()

        def hook(*args, **kwargs):
            result = review(*args, **kwargs)
            reviewed.set()
            if condition == "cancel":
                manager.cancel_preset(service["home"].id, PRESET_ID)
            return result

        def inject(*args, **kwargs):
            frame = original(*args, **kwargs)
            pv = frame["normalized"]["pv1_power_w"]
            if condition == "pv" or (condition == "late_pv" and reviewed.is_set()):
                pv["value"] = 20.0  # Combined channel remains zero.
            if condition == "stale":
                pv["observed_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            if condition == "missing":
                pv["value"] = None
            if condition == "mixed":
                pv["cycle_id"] = "previous-cycle"
            return frame

        async def run():
            home = service["home"].id
            prefix = f"/api/v1/ems/devices/{home}/control"
            async with TestClient(TestServer(service["app"])) as client:
                await client.post(prefix + "/session", json={"operator": "test-op"})
                monkeypatch.setattr(manager, "review", hook)
                monkeypatch.setattr(interactive, "_live_payload", inject)
                await client.post(prefix + f"/presets/{PRESET_ID}/activate",
                                  json={"confirmed": True})
                _, execution = await _wait_preset(client, home)
                assert _writes(bench) == []
                assert execution["status"] == ("cancelled" if condition == "cancel" else "failed")
                expected = {"pv": "preset_pv_not_zero", "late_pv": "preset_pv_not_zero",
                            "cancel": "preset_cancelled_by_operator"}
                assert execution["error_category"] == expected.get(condition, "preset_stale_telemetry")

        try:
            asyncio.run(run())
        finally:
            service["stop"]()


def test_preset_window_ignores_repeats_and_prewrite_samples(tmp_path, monkeypatch):
    with VirtualSerialBench(register_bank=ReferenceChargingBank()) as bench:
        service = _make_preset_service(tmp_path, bench, pump=False)
        manager = service["manager"]
        home = service["home"]
        session = {"session_id": "test", "preset_token": "local"}
        manager._sessions[home.id] = session
        baseline = datetime.now(timezone.utc) - timedelta(seconds=1)
        stage = get_preset(PRESET_ID)["stages"][-1]
        # Prior cycle straddles the write. A refreshed timestamp on ID 1
        # must not count twice. ID 3 interrupts a partial qualifying streak.
        sequence = iter([(0, 100), (1, 100), (1, 100), (2, 100), (3, 150),
                         (4, 100), (5, 100), (6, 100), (7, 100), (8, 100)])
        template = interactive._live_payload(manager.runtime, home)

        def sample(*args):
            cycle, watts = next(sequence)
            stamp = datetime.now(timezone.utc).isoformat()
            template.update(cycle_id=str(cycle), cycle_completed_at=stamp,
                            cycle_started_at=stamp if cycle else baseline.isoformat())
            for item in template["normalized"].values():
                item.update(cycle_id=str(cycle), observed_at=stamp)
            template["normalized"]["battery_power_w"]["value"] = watts
            template["normalized"]["pcc_active_power_total_w"]["value"] = 155.0
            template["normalized"]["inverter_active_power_total_w"]["value"] = -84.0
            if cycle == 7:
                template["normalized"]["pcc_active_power_total_w"]["quality"] = "missing"
            return template

        monkeypatch.setattr(interactive, "_live_payload", sample)
        try:
            result = manager._wait_for_preset_response(
                home, session, stage, stage["response"],
                baseline_observed_at=baseline, token="local")
            assert result["fresh_cycles"] == 8
            assert [x["cycle_id"] for x in result["samples"]] == list("45678")
            assert result["reported_grid_import_mean_w"] is None
            assert result["samples"][0]["signed_difference_w"] == 71.0
            assert result["samples"][-1]["signed_difference_w"] is None
        finally:
            manager._sessions.pop(home.id)
            service["stop"]()


def test_preset_adjacent_bands_do_not_overlap():
    high, middle, final = [s["response"] for s in get_preset(PRESET_ID)["stages"][1:]]
    assert high["min_w"] > middle["max_w"] > middle["min_w"] > final["max_w"]
