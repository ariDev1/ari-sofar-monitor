"""Historical 100 W charging preset tests (synthetic virtual Modbus bench only)."""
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
from ari_sofar.control import interactive
from ari_sofar.control.presets import get_preset
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.ems.simulator import decode_i32, encode_passive_setpoints

from test_control_charging_preset import (
    PRESET_ID, ReferenceChargingBank, _make_preset_service, _wait_preset,
    _writes,
)
from test_unbalanced_support_physical import _add_aux, _seed_zero_schedule

HISTORICAL_ID = "historical_100w_charging"
HISTORICAL_REF = get_preset(HISTORICAL_ID)


class HistoricalChargingBank(SimulatedRegisterBank):
    """Bench-only response following the published historical path states."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.triggered = False

    def apply_bench_write(self, *, address, words, function_code=16):
        result = super().apply_bench_write(
            address=address, words=words, function_code=function_code)
        if result.get("applied"):
            mode = self.get_u16(0x1110)
            gdes = self.get_i32(0x1187)
            blo = self.get_i32(0x1189)
            if mode == 3 and blo >= 350:
                self.triggered = True
            if mode != 3:
                battery = 0.0
                key = "mode0"
            elif blo == 0:
                battery = 10.0
                key = "mode3_blo0"
            elif self.triggered:
                battery = float(blo)
                key = {
                    350: "schedule_gm100_b350",
                    150: "schedule_gm100_b150",
                    100: "schedule_gm100_b100",
                }.get(blo, "triggered_other")
            else:
                battery = {
                    (0, 166): 9.286,
                    (103, 166): 8.889,
                    (-63, 166): 13.571,
                    (-100, 166): 12.571,
                    (-100, 200): 15.714,
                }.get((gdes, blo), 10.0)
                key = {
                    (0, 166): "schedule_g0_b166",
                    (103, 166): "schedule_g103_b166",
                    (-63, 166): "schedule_gm63_b166",
                    (-100, 166): "schedule_gm100_b166",
                    (-100, 200): "schedule_gm100_b200",
                }.get((gdes, blo), "low_other")
            self.physical_state["battery_power_w"] = battery
            self.physical_state["grid_power_w"] = float(gdes)
            self.physical_state["historical_stage_key"] = key
        return result


def _insert_measurements_from_reference(db, cycle_id, ref, now=None):
    now = now or datetime.now(timezone.utc).isoformat()
    updates = {
        "battery1_power": ref.get("battery_power_w"),
        "battery1_voltage": ref.get("battery_voltage_v"),
        "battery1_current": ref.get("battery_current_a"),
        "inverter_active_power_total": ref.get("inverter_active_power_total_w"),
        "inverter_active_power_l1": ref.get("inverter_l1_active_power_w"),
        "inverter_active_power_l2": ref.get("inverter_l2_active_power_w"),
        "inverter_active_power_l3": ref.get("inverter_l3_active_power_w"),
        "pcc_active_power_total": (
            None if ref.get("pcc_active_power_total_w") is None
            else -ref["pcc_active_power_total_w"]),
        "pcc_active_power_l1": (
            None if ref.get("pcc_l1_active_power_w") is None
            else -ref["pcc_l1_active_power_w"]),
        "pcc_active_power_l2": (
            None if ref.get("pcc_l2_active_power_w") is None
            else -ref["pcc_l2_active_power_w"]),
        "pcc_active_power_l3": (
            None if ref.get("pcc_l3_active_power_w") is None
            else -ref["pcc_l3_active_power_w"]),
        "load_active_power_total": ref.get("load_active_power_total_w"),
        "active_power_load_system_reported": ref.get("load_power_w"),
        "dc_bus_voltage": ref.get("dc_bus_voltage_v"),
        "pv1_power": 0.0,
        "pv1_current": 0.0,
        "pv2_power": 0.0,
        "pv2_current": 0.0,
    }
    for name, value in updates.items():
        if value is None:
            continue
        db.execute(
            "UPDATE measurements SET value=?, request_started_at=?, "
            "response_received_at=? WHERE cycle_id=? AND name=?",
            (value, now, now, cycle_id, name))


def _update_historical_telemetry(production, device_id, bench):
    state = bench.bank.physical_state
    key = state.get("historical_stage_key")
    ref = None
    if key:
        for stage in HISTORICAL_REF["stages"]:
            if stage["stage_id"] == key:
                ref = stage["historical_reference"]
                break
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
            for row in db.execute(f"SELECT * FROM {table} WHERE cycle_id=?",
                                  (previous,)):
                record = dict(row)
                record.update(cycle_id=now, request_started_at=now,
                              response_received_at=now)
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
        if ref is None:
            db.commit()
            return
        _insert_measurements_from_reference(db, now, ref, now=now)
        db.commit()


def _extend_authorization(service, *, max_commands=12, session_duration_s=3600,
                          expires_s=7200):
    data = json.loads(service["auth_path"].read_text())
    now = datetime.now(timezone.utc)
    data["max_commands"] = max_commands
    data["max_session_duration_s"] = session_duration_s
    data["expires_at"] = (now + timedelta(seconds=expires_s)).isoformat()
    service["auth_path"].write_text(json.dumps(data))
    service["auth_path"].chmod(0o600)


def _make_historical_service(tmp_path, bench, *, hold_scale=0.01,
                             max_commands=12, session_duration_s=3600,
                             expires_s=7200, max_age=5.0):
    service = _make_preset_service(
        tmp_path, bench, max_commands=max_commands,
        session_duration_s=session_duration_s, pump=False,
        update_telemetry_on_write=False)
    _extend_authorization(
        service, max_commands=max_commands,
        session_duration_s=session_duration_s, expires_s=expires_s)
    manager = service["manager"]
    manager.preset_hold_scale = hold_scale
    manager.preset_response_timeout_s = 2.0
    manager.preset_telemetry_max_age_s = max_age
    production = service["production"]
    device_id = service["home"].id
    _update_historical_telemetry(production, device_id, bench)
    stop_pump = threading.Event()

    def pump_loop():
        while not stop_pump.wait(0.003):
            try:
                _update_historical_telemetry(production, device_id, bench)
            except Exception:
                pass

    pump_thread = threading.Thread(target=pump_loop, daemon=True)
    pump_thread.start()
    original_stop = service["stop"]

    def stop():
        stop_pump.set()
        pump_thread.join(2)
        original_stop()

    service["stop"] = stop
    return service


async def _wait_historical_condition(client, home_id, predicate, timeout_s=15.0):
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        state = await (await client.get(
            f"/api/v1/ems/devices/{home_id}/control")).json()
        last = (state.get("manual_research") or {}).get("preset_execution") or {}
        if predicate(last):
            return state, last
        await asyncio.sleep(0.01)
    raise AssertionError(f"Condition not reached: {last}")


def test_historical_preset_definition_precedence_and_preconditions(tmp_path):
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            tmp_path, bench, max_commands=10, session_duration_s=600,
            expires_s=300)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    catalog = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets")).json()
                    by_id = {item["preset_id"]: item for item in catalog["presets"]}
                    assert list(by_id) == [PRESET_ID, HISTORICAL_ID]
                    existing = by_id[PRESET_ID]
                    assert existing["label"] == "Activate 100 W charging"
                    assert existing["stage_count"] == 4
                    historical = by_id[HISTORICAL_ID]
                    assert historical["label"] == "Historical 100 W charging"
                    assert historical["stage_count"] == 9
                    assert historical["historical_replay"] is True
                    assert historical["historical_total_hold_s"] == pytest.approx(1004.233)
                    assert historical["estimated_max_duration_s"] >= 1004.233
                    assert historical["passive_timeout_policy"]["keepalive_writes"] is False
                    assert historical["passive_timeout_policy"]["require_disabled"] is True
                    assert "commands 337-341" in historical["preceding_stage_evidence"]
                    holds = [stage["hold_s"] for stage in historical["stages"]]
                    assert holds == [
                        6.074, 25.009, 17.930, 25.521, 30.235,
                        15.405, 16.063, 434.324, 433.672]
                    assert sum(holds) == pytest.approx(1004.233)
                    words = [stage["raw_encoded_words"]
                             for stage in historical["stages"]]
                    assert words == [
                        [3],
                        encode_passive_setpoints(0, 166, 400),
                        encode_passive_setpoints(103, 166, 400),
                        encode_passive_setpoints(-63, 166, 400),
                        encode_passive_setpoints(-100, 166, 400),
                        encode_passive_setpoints(-100, 200, 400),
                        encode_passive_setpoints(-100, 350, 400),
                        encode_passive_setpoints(-100, 150, 400),
                        encode_passive_setpoints(-100, 100, 400),
                    ]
                    assert historical["stages"][-1]["hold_s"] == 433.672
                    assert historical["stages"][-1]["target_values"] == {
                        "gdes_w": -100, "blo_w": 100, "bup_w": 400}
                    assert "150" in historical["success_criteria_labels"][
                        "F_independent_physical_energy_balance"].lower() or \
                        "independent physical energy balance" in historical[
                            "success_criteria_labels"][
                            "F_independent_physical_energy_balance"].lower()

                    await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})).json()
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control")).json()
                    historical = {item["preset_id"]: item
                                  for item in state["manual_research"]["presets"]}[
                                      HISTORICAL_ID]
                    assert historical["available"] is False
                    codes = set(historical["blocker_codes"])
                    assert "preset_time_reserve_insufficient" in codes
                    assert "preset_command_budget_insufficient" in codes
                    refused = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                    assert refused["request_status"] == "failure"
                    assert bench.slave.requests == []
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_full_sequence_monotonic_holds_and_research_record(tmp_path):
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(tmp_path, bench, hold_scale=0.005)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op", "experiment_id": "historical"})
                    started = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                    assert started["request_status"] == "success", started
                    state, execution = await _wait_preset(
                        client, service["home"].id, timeout_s=30.0)
                    assert execution["status"] == "succeeded", execution
                    assert execution["completed_stages"] == 9
                    assert execution["historical_replay"] is True
                    expected_writes = [
                        (0x1110, [3]),
                        (0x1187, encode_passive_setpoints(0, 166, 400)),
                        (0x1187, encode_passive_setpoints(103, 166, 400)),
                        (0x1187, encode_passive_setpoints(-63, 166, 400)),
                        (0x1187, encode_passive_setpoints(-100, 166, 400)),
                        (0x1187, encode_passive_setpoints(-100, 200, 400)),
                        (0x1187, encode_passive_setpoints(-100, 350, 400)),
                        (0x1187, encode_passive_setpoints(-100, 150, 400)),
                        (0x1187, encode_passive_setpoints(-100, 100, 400)),
                    ]
                    assert _writes(bench) == expected_writes
                    assert all(stage["status"] == "completed"
                               for stage in execution["stages"])
                    for stage, definition in zip(
                            execution["stages"],
                            HISTORICAL_REF["stages"]):
                        assert stage["planned_hold_s"] == definition["hold_s"]
                        assert stage["hold_satisfied"] is True
                        assert stage["hold_early_advance"] is False
                        assert stage["hold"]["early_advance_on_target"] is False
                        assert stage["hold"]["verification_time_counts_inside_hold"] is True
                        assert stage["command_readback_match"] is True
                        assert stage["raw_words_match_expected"] is True
                        assert stage["samples_count"] >= 1
                    # 150 W and 100 W holds did not advance early on target.
                    assert execution["stages"][7]["hold_elapsed_s"] >= \
                        execution["stages"][7]["hold"]["effective_hold_s"] - 0.02
                    assert execution["stages"][8]["hold_elapsed_s"] >= \
                        execution["stages"][8]["hold"]["effective_hold_s"] - 0.02
                    assert execution["stages"][7]["response"]["verified"] is True
                    assert execution["stages"][8]["response"]["verified"] is True
                    criteria = execution["success_criteria"]
                    assert set(criteria) == {
                        "A_historical_register_settings_and_timing_reproduced",
                        "B_historical_battery_charging_response",
                        "C_historical_inverter_ac_operating_point",
                        "D_historical_pcc_operating_point",
                        "E_historical_phase_specific_distribution",
                        "F_independent_physical_energy_balance",
                    }
                    assert criteria[
                        "A_historical_register_settings_and_timing_reproduced"] is True
                    assert criteria[
                        "B_historical_battery_charging_response"] is True
                    assert criteria[
                        "C_historical_inverter_ac_operating_point"] is True
                    assert criteria[
                        "D_historical_pcc_operating_point"] is True
                    assert criteria[
                        "E_historical_phase_specific_distribution"] is True
                    assert criteria[
                        "F_independent_physical_energy_balance"] is None
                    record_meta = execution["research_record"]
                    assert record_meta["status"] == "persisted"
                    assert record_meta["persisted"] is True
                    record_dir = Path(record_meta["directory"])
                    assert record_dir.is_dir()
                    record_path = record_dir / "record.json"
                    assert record_path.is_file()
                    record = json.loads(record_path.read_text())
                    assert record["contract"] == "control_preset_research_record_v1"
                    assert record["historical_replay"] is True
                    assert len(record["stages"]) == 9
                    assert record["outcomes"]["outcomes"][
                        "F_independent_physical_energy_balance"]["value"] is None
                    assert record["outcomes"]["outcomes"][
                        "F_independent_physical_energy_balance"]["evaluated"] is False
                    stages = record["stage_evaluations"]
                    long_stage = stages["schedule_gm100_b150"]
                    windows = long_stage["windows"]
                    assert set(windows) >= {
                        "initial_response", "settling", "first_30s",
                        "first_60s", "one_minute_intervals",
                        "complete_settled_interval"}
                    assert windows["first_30s"]["available"] is True
                    assert windows["first_60s"]["available"] is True
                    assert len(windows["one_minute_intervals"]) == 8
                    assert windows["one_minute_intervals"][0]["complete"] is True
                    assert windows["complete_settled_interval"] is not None
                    short_stage = stages["mode3_blo0"]["windows"]
                    assert short_stage["first_30s"]["available"] is False
                    assert short_stage["first_60s"]["available"] is False
                    assert len(short_stage["one_minute_intervals"]) == 1
                    assert short_stage["one_minute_intervals"][0][
                        "partial_interval"] is True
                    assert short_stage["one_minute_intervals"][0][
                        "window_end_s"] == pytest.approx(6.074)
                    assert windows["one_minute_intervals"][-1][
                        "partial_interval"] is True
                    assert (record_dir / "telemetry" / "cycles.jsonl.gz").is_file()
                    assert (record_dir / "telemetry" / "measurements.jsonl.gz").is_file()
                    assert (record_dir / "audit" / "physical_commands.jsonl.gz").is_file()
                    assert (record_dir / "manifest.json").is_file()
                    assert (record_dir / "SHA256SUMS").is_file()
                    listing = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/records")).json()
                    assert listing["request_status"] == "success"
                    assert listing["physical_transmission"] is False
                    assert any(item["record_id"] == record_meta["record_id"]
                               for item in listing["records"])
                    detail = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"records/{record_meta['record_id']}")).json()
                    assert detail["request_status"] == "success"
                    assert detail["record"]["record_id"] == record_meta["record_id"]
                    assert detail["physical_transmission"] is False

                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={"recovery_wait_s": 1})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert _writes(bench)[-2:] == [
                        (0x1187, encode_passive_setpoints(0, 0, 0)),
                        (0x1110, [0]),
                    ]
                    events = await (await client.get(
                        f"/api/v1/devices/{service['home'].id}/control-events",
                        params={"limit": 200})).json()
                    types = [item["event_type"] for item in events["events"]]
                    assert "interactive_control_preset_started" in types
                    assert "interactive_control_preset_completed" in types
                    completed_events = [item for item in events["events"]
                                        if item["event_type"] ==
                                        "interactive_control_preset_completed"]
                    assert completed_events[0]["payload"].get("research_record")
                    from ari_sofar.control.audit import ControlAuditStore
                    audit = ControlAuditStore(
                        tmp_path / "ari-sofar-control-audit.sqlite")
                    try:
                        session_id = state["session"]["audit_session_id"]
                        assert audit.verify_chain(session_id) is True
                        assert audit.verify_physical_chain(session_id) is True
                    finally:
                        audit.close()
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_cancel_during_long_150w_hold(tmp_path):
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(tmp_path, bench, hold_scale=0.02)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                    state, execution = await _wait_historical_condition(
                        client, service["home"].id,
                        lambda ex: ex.get("current_stage_id") ==
                        "schedule_gm100_b150" and
                        (ex.get("stages") or [{}])[7].get("status") ==
                        "command_verified" and
                        (ex.get("stages") or [{}])[7].get("samples_count", 0) >= 1,
                        timeout_s=20.0)
                    cancelled = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/cancel", json={})).json()
                    assert cancelled["request_status"] == "success"
                    state, execution = await _wait_preset(
                        client, service["home"].id,
                        terminal=("cancelled",), timeout_s=10.0)
                    assert execution["status"] == "cancelled"
                    assert execution["error_category"] == "preset_cancelled_by_operator"
                    assert len(_writes(bench)) == 8
                    assert execution["stages"][7]["status"] == "cancelled"
                    assert execution["stages"][7]["hold_satisfied"] is False
                    assert execution["stages"][8]["status"] == "pending"
                    assert execution["restoration"]["required"] is True
                    assert execution["research_record"]["persisted"] is True
                    assert execution["success_criteria"][
                        "A_historical_register_settings_and_timing_reproduced"] is False
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={"recovery_wait_s": 1})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_stale_telemetry_and_pv_refusal_during_hold(
        tmp_path, monkeypatch):
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            tmp_path, bench, hold_scale=0.2, max_age=0.25)
        # Stop the synthetic telemetry pump to simulate staleness after start.
        service["stop"]()
        service["stop"] = lambda: None
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                    _, execution = await _wait_preset(
                        client, service["home"].id, timeout_s=10.0)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] == "preset_stale_telemetry"
                    assert len(_writes(bench)) <= 1
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            pass

    # PV becomes nonzero during a historical hold: fail without advancing.
    pv_dir = tmp_path / "pv"
    pv_dir.mkdir()
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            pv_dir, bench, hold_scale=0.3, max_age=1.0)
        original = interactive._live_payload
        flag = {"nonzero": False}

        def inject(runtime, device, *, frame=None):
            live = original(runtime, device, frame=frame)
            if flag["nonzero"]:
                for name in ("pv1_power_w", "pv2_power_w", "pv_power_w"):
                    live["normalized"][name]["value"] = 20.0
            return live

        async def run():
            client = TestClient(TestServer(service["app"]))
            await client.start_server()
            try:
                await client.post(
                    f"/api/v1/ems/devices/{service['home'].id}/control/session",
                    json={"operator": "test-op"})
                await (await client.post(
                    f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                    f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                await _wait_historical_condition(
                    client, service["home"].id,
                    lambda ex: (ex.get("stages") or [{}])[0].get("status") ==
                    "command_verified", timeout_s=10.0)
                flag["nonzero"] = True
                _, execution = await _wait_preset(
                    client, service["home"].id, timeout_s=10.0)
                assert execution["status"] == "failed"
                assert execution["error_category"] == "preset_pv_not_zero"
                assert len(_writes(bench)) == 1
            finally:
                await client.close()

        monkeypatch.setattr(interactive, "_live_payload", inject)
        try:
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_bms_protection_loss_and_time_reserve_stop(tmp_path):
    # BMS protection bit appears during stage 1 hold.
    bms_dir = tmp_path / "bms"
    bms_dir.mkdir()
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            bms_dir, bench, hold_scale=1.0, max_age=2.0)
        original = service["manager"]._preset_historical_supervision_problem
        # Let telemetry flow, then inject a fresh active BMS protection snapshot
        # once the first stage has started.
        async def run():
            client = TestClient(TestServer(service["app"]))
            await client.start_server()
            try:
                await client.post(
                    f"/api/v1/ems/devices/{service['home'].id}/control/session",
                    json={"operator": "test-op"})
                await (await client.post(
                    f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                    f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                await _wait_historical_condition(
                    client, service["home"].id,
                    lambda ex: (ex.get("stages") or [{}])[0].get("status") ==
                    "command_verified", timeout_s=10.0)
                from ari_sofar.storage import Store
                store = Store(service["production"])
                try:
                    _add_aux(
                        store, service["home"].id,
                        datetime.now(timezone.utc), "diagnostics_bms", [
                            ("bms_realtime", 0x900E, 8, (1,) + (0,) * 7,
                             {"fields": {
                                 "bms_protection_0": {
                                     "raw_words": [1], "value": 1},
                                 "bms_protection_1": {
                                     "raw_words": [0], "value": 0}}},
                             "success"),
                            ("bms_alarms", 0x9016, 2, (0x1000, 0),
                             {"fields": {"bms_alarms": {
                                 "raw_words": [4096, 0], "value": 268435456}}},
                             "success")])
                finally:
                    store.close()
                _, execution = await _wait_preset(
                    client, service["home"].id, timeout_s=10.0)
                assert execution["status"] == "failed"
                assert execution["error_category"] == "preset_bms_protection_active"
                assert len(_writes(bench)) == 1
            finally:
                await client.close()
        try:
            asyncio.run(run())
        finally:
            service["stop"]()

    # Authorization/session time reserve is enforced during hold.
    auth_dir = tmp_path / "auth"
    auth_dir.mkdir()
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            auth_dir, bench, hold_scale=1.0, max_age=2.0)
        async def run():
            client = TestClient(TestServer(service["app"]))
            await client.start_server()
            try:
                await client.post(
                    f"/api/v1/ems/devices/{service['home'].id}/control/session",
                    json={"operator": "test-op"})
                await (await client.post(
                    f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                    f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                await _wait_historical_condition(
                    client, service["home"].id,
                    lambda ex: (ex.get("stages") or [{}])[0].get("status") ==
                    "command_verified", timeout_s=10.0)
                data = json.loads(service["auth_path"].read_text())
                data["expires_at"] = (
                    datetime.now(timezone.utc) + timedelta(seconds=30)
                ).isoformat()
                service["auth_path"].write_text(json.dumps(data))
                _, execution = await _wait_preset(
                    client, service["home"].id, timeout_s=10.0)
                assert execution["status"] == "failed"
                assert execution["error_category"] == "preset_time_reserve_insufficient"
                assert len(_writes(bench)) == 1
            finally:
                await client.close()
        try:
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_initial_state_passive_timeout_and_confirmation(tmp_path):
    timeout_dir = tmp_path / "timeout"
    timeout_dir.mkdir()
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            timeout_dir, bench, max_commands=12, session_duration_s=1800,
            expires_s=7200)
        from ari_sofar.storage import Store
        store = Store(service["production"])
        try:
            _add_aux(
                store, service["home"].id, datetime.now(timezone.utc),
                "diagnostics_passive_configuration", [
                    ("passive_timeout_group", 0x1184, 2, (60, 0), {
                        "fields": {
                            "passive_timeout": {
                                "parameter_id": "passive_timeout",
                                "address": 0x1184, "raw_words": [60],
                                "value": 60, "unit": "s", "scale": 1,
                                "data_type": "U16",
                                "semantic_status": "documented_unverified"},
                            "passive_timeout_action": {
                                "parameter_id": "passive_timeout_action",
                                "address": 0x1185, "raw_words": [0],
                                "value": 0, "unit": "mode", "scale": 1,
                                "data_type": "U16",
                                "semantic_status": "documented_unverified"}}},
                     "success"),
                ])
        finally:
            store.close()
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    state = await (await client.get(
                        f"/api/v1/ems/devices/{service['home'].id}/control")).json()
                    historical = {item["preset_id"]: item
                                  for item in state["manual_research"]["presets"]}[
                                      HISTORICAL_ID]
                    codes = set(historical["blocker_codes"])
                    assert "preset_passive_timeout_not_disabled" in codes
                    assert "preset_historical_initial_state_required" in codes
                    assert historical["available"] is False
                    refused = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate", json={"confirmed": True})).json()
                    assert refused["request_status"] == "failure"
                    assert refused["error_category"] == "preset_precondition_failed"
                    assert bench.slave.requests == []
                    missing_confirm = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate", json={})).json()
                    assert missing_confirm["error_category"] == "confirmation_required"
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_partial_failure_no_retry_and_record(tmp_path):
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(tmp_path, bench, hold_scale=0.005)
        state_fail = {"count": 0}

        def fail_second_schedule(address, words):
            if address == 0x1187:
                state_fail["count"] += 1
                return state_fail["count"] == 2
            return False
        service["client"].fail_predicate = fail_second_schedule
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate",
                        json={"confirmed": True})).json()
                    state, execution = await _wait_preset(
                        client, service["home"].id, timeout_s=20.0)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] == "modbus_exception"
                    assert execution["stages"][0]["status"] == "completed"
                    assert execution["stages"][1]["status"] == "completed"
                    assert execution["stages"][2]["status"] == "failed"
                    assert execution["stages"][3]["status"] == "pending"
                    assert len(_writes(bench)) == 2
                    assert execution["restoration"]["required"] is True
                    assert execution["research_record"]["persisted"] is True
                    assert execution["success_criteria"][
                        "A_historical_register_settings_and_timing_reproduced"] is False
                    assert execution["success_criteria"][
                        "F_independent_physical_energy_balance"] is None
                    assert Path(execution["research_record"]["record_path"]).is_file()
                    service["client"].fail_predicate = None
                    restored = await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/restore",
                        json={"recovery_wait_s": 1})).json()
                    assert restored["request_status"] == "success", restored
                    assert restored["restoration_verified"] is True
                    assert len(_writes(bench)) == 4
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_preset_bms_charge_permission_loss_during_hold(tmp_path):
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _make_historical_service(
            tmp_path, bench, hold_scale=1.0, max_age=2.0)
        try:
            async def run():
                client = TestClient(TestServer(service["app"]))
                await client.start_server()
                try:
                    await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/session",
                        json={"operator": "test-op"})
                    await (await client.post(
                        f"/api/v1/ems/devices/{service['home'].id}/control/presets/"
                        f"{HISTORICAL_ID}/activate",
                        json={"confirmed": True})).json()
                    await _wait_historical_condition(
                        client, service["home"].id,
                        lambda ex: (ex.get("stages") or [{}])[0].get("status") ==
                        "command_verified", timeout_s=10.0)
                    from ari_sofar.storage import Store
                    store = Store(service["production"])
                    try:
                        _add_aux(
                            store, service["home"].id,
                            datetime.now(timezone.utc),
                            "diagnostics_battery_limits", [
                                ("battery_current_limits", 0x0644, 2, (0, 1333), {
                                    "fields": {
                                        "battery_charge_current_limit": {
                                            "value": 0.0, "unit": "A",
                                            "raw_words": [0]},
                                        "battery_discharge_current_limit": {
                                            "value": 13.33, "unit": "A",
                                            "raw_words": [1333]}}},
                                 "success")])
                    finally:
                        store.close()
                    _, execution = await _wait_preset(
                        client, service["home"].id, timeout_s=10.0)
                    assert execution["status"] == "failed"
                    assert execution["error_category"] == (
                        "preset_bms_charge_permission_lost")
                    assert len(_writes(bench)) == 1
                finally:
                    await client.close()
            asyncio.run(run())
        finally:
            service["stop"]()


def test_historical_stage_evaluation_preserves_missingness_and_windows():
    from ari_sofar.control import research_record
    start = datetime(2026, 12, 22, 15, 0, 0, tzinfo=timezone.utc)

    def ts(sec):
        return (start + timedelta(seconds=sec)).isoformat()

    samples = []
    for index, (sec, battery, pcc) in enumerate([
            (1.0, 10.0, 50.0), (2.0, None, 50.0), (31.0, 10.0, None),
            (62.0, 10.0, 50.0), (125.0, 10.0, 50.0)]):
        samples.append({
            "cycle_id": f"c{index}", "observed_at": ts(sec),
            "cycle_started_at": ts(sec), "cycle_completed_at": ts(sec),
            "values": {
                "battery_power_w": battery,
                "inverter_active_power_total_w": 0.0,
                "pcc_active_power_total_w": pcc,
                "pv_power_w": 0.0,
            },
        })
    definition = {
        "stage_id": "synthetic", "hold_s": 130.0,
        "historical_reference": {
            "battery_power_w": 10.0,
            "inverter_active_power_total_w": 0.0,
            "pcc_active_power_total_w": 50.0,
            "pv_power_w": 0.0,
        },
    }
    stage = {
        "stage_id": "synthetic", "command_started_at": ts(0),
        "hold_ended_at": ts(130), "hold_satisfied": True,
        "hold_early_advance": False, "_samples": samples,
        "command_readback_match": True,
        "raw_words_match_expected": True, "already_at_target": False,
        "status": "completed",
    }
    evaluation = research_record.evaluate_stage_windows(stage, definition)
    windows = evaluation["windows"]
    assert windows["initial_response"]["available"] is True
    assert windows["initial_response"]["first_fresh_response_s"] == 1.0
    assert windows["settling"]["available"] is True
    assert windows["settling"]["settled_after_s"] == 1.0
    assert windows["first_30s"]["available"] is True
    assert windows["first_60s"]["available"] is True
    assert len(windows["one_minute_intervals"]) == 3
    assert windows["one_minute_intervals"][-1]["window_end_s"] == 130.0
    assert windows["one_minute_intervals"][-1]["partial_interval"] is True
    complete = windows["complete_settled_interval"]
    assert complete is not None
    assert complete["metrics"]["battery_power_w"]["n"] == 4
    assert complete["metrics"]["battery_power_w"]["missing"] == 1
    assert complete["metrics"]["pcc_active_power_total_w"]["n"] == 4
    assert complete["metrics"]["pcc_active_power_total_w"]["missing"] == 1
    outcomes = research_record.evaluate_historical_outcomes(
        {"stages": [definition]}, {
            "stages": [{**stage, "evaluation": evaluation, "index": 1}]})
    assert outcomes["outcomes"]["A_historical_register_settings_and_timing_reproduced"]["value"] is True
    assert outcomes["outcomes"]["B_historical_battery_charging_response"]["value"] is True
    assert outcomes["outcomes"]["C_historical_inverter_ac_operating_point"]["value"] is True
    assert outcomes["outcomes"]["D_historical_pcc_operating_point"]["value"] is True
    assert outcomes["outcomes"]["F_independent_physical_energy_balance"]["value"] is None
