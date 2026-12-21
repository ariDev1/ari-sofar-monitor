"""Control configuration profiles, comparison, reproduction plans and bench."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ari_sofar.control.profiles import (
    ControlProfileRepository, PROFILE_CONTRACT, build_control_profile,
    build_reproduction_plan, compare_profiles, profile_digest)


def _parameter(key, value, raw=None):
    return {
        "key": key, "actual_physical_value": value,
        "actual_raw_words": raw if raw is not None else [value],
        "actual_observed_at": "2026-12-21T15:00:00+00:00",
        "actual_source": "test_readback", "actual_semantic_status": "documented_unverified",
    }


def _ac(key, value, raw=None):
    return _parameter(key, value, raw)


def _state(mode=0, gdes=0, blo=0, bup=0, feed_mode=0, feed_power=0, on_off=1):
    return {
        "device_id": "inverter_home", "device_name": "ARI",
        "model": "HYD 10KTL-3PH", "firmware": "V120005",
        "protocol_version": "01.36",
        "parameters": [
            _parameter("energy_storage_mode", mode),
            _parameter("timeout_s", 0), _parameter("timeout_action", 0),
            _parameter("gdes_w", gdes), _parameter("blo_w", blo),
            _parameter("bup_w", bup), _parameter("allowed_feed_in_w", 0, [0, 0]),
            _parameter("allowed_grid_import_w", 0, [0, 0]),
        ],
        "ac_power_regulation": [
            _ac("feed_in_limitation_mode", feed_mode),
            _ac("feed_in_power_limit_w", feed_power),
            _ac("unbalanced_support", 1), _ac("power_control_flags", 0),
            _ac("active_export_limit", 1000, [1000]),
            _ac("active_import_limit", 1000, [1000]),
            _ac("reactive_power_setpoint", 0, [0]),
            _ac("power_factor_setpoint", 100, [100]),
            _ac("active_power_limit_speed", 100),
            _ac("reactive_power_response_time", 1),
            _ac("pcc_purchase_control_enable", 0),
            _ac("pcc_purchase_power_limit_w", 0),
            _ac("pcc_power_bias_w", 0), _ac("timed_control_enable", 0),
            _ac("peak_shaving_max_import_power_w", None),
            _ac("peak_shaving_max_export_power_w", None),
            _ac("peak_shaving_grid_charge_enable", None),
            _ac("peak_shaving_backup_soc_limit_pct", None),
        ],
        "remote_power_control": {
            "fields": [
                {"key": "power_control_flags", "actual_raw": 0},
                {"key": "active_export_limit", "actual_raw": 1000},
                {"key": "active_import_limit", "actual_raw": 1000},
                {"key": "reactive_power_setpoint", "actual_raw": 0},
                {"key": "power_factor_setpoint", "actual_raw": 100},
            ]},
        "remote_on_off_control": {
            "actual": on_off, "actual_raw_words": [on_off],
            "actual_observed_at": "2026-12-21T15:00:00+00:00"},
        "control_capabilities": {
            "firmware_profile": {
                "id": "hyd_g3_v120005_0136", "firmware_write_verified": True,
                "implemented_commands": ["operating_mode", "passive_schedule",
                                         "remote_power_block", "feed_in_limit",
                                         "remote_on_off"]}},
        "firmware_semantics": {"profile_id": "hyd_g3_v120005_0136",
                               "contract": "firmware_semantics_v1"},
    }


def test_profile_build_save_load_compare_and_integrity(tmp_path):
    profile = build_control_profile(
        _state(), name="baseline-self-use", label="Self-use baseline",
        notes="pre-experiment", tags=["baseline"])
    assert profile["contract"] == PROFILE_CONTRACT
    assert profile["name"] == "baseline-self-use"
    assert profile["fields"]["energy_storage_mode"]["value"] == 0
    assert profile["fields"]["gdes_w"]["raw_words"] == [0]
    assert profile["integrity_sha256"] == profile_digest(profile)
    assert profile["physical_transmission"] is False
    repo = ControlProfileRepository(tmp_path / "profiles")
    saved = repo.save(profile)
    assert saved["saved"] is True
    assert (tmp_path / "profiles" / "baseline-self-use.json").stat().st_mode & 0o777 == 0o600
    assert repo.list()[0]["name"] == "baseline-self-use"
    loaded = repo.load("baseline-self-use")
    assert loaded["fields"] == profile["fields"]
    with pytest.raises(ValueError, match="already exists"):
        repo.save(profile)
    # Integrity check catches tampering.
    data = json.loads((tmp_path / "profiles" / "baseline-self-use.json").read_text())
    data["fields"]["energy_storage_mode"]["value"] = 3
    (tmp_path / "profiles" / "baseline-self-use.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="integrity"):
        repo.load("baseline-self-use")
    # Compare two valid profiles.
    target = build_control_profile(_state(mode=3, bup=100), name="charge-100")
    comparison = compare_profiles(profile, target)
    assert comparison["identity_match"] is True
    diff = {item["field"]: item for item in comparison["differences"]}
    assert diff["energy_storage_mode"]["status"] == "different"
    assert diff["bup_w"]["status"] == "different"
    assert "gdes_w" in comparison["equal_fields"]


def test_profile_reproduction_plan_encoded_steps_and_blocked_unresolved():
    current = build_control_profile(_state(), name="current-self-use")
    target_state = _state(mode=3, gdes=0, blo=0, bup=100,
                          feed_mode=1, feed_power=100, on_off=0)
    # Change read-only/unresolved fields too.
    target_state["parameters"][6]["actual_physical_value"] = 10
    target_state["ac_power_regulation"][2]["actual_physical_value"] = 0
    target = build_control_profile(target_state, name="target")
    plan = build_reproduction_plan(target, current)
    steps = {step["scope"]: step for step in plan["steps"]}
    blocked = {item["field"]: item for item in plan["blocked_changes"]}
    assert plan["physical_transmission"] is False
    assert steps["operating_mode"]["encoded_words"] == [3]
    assert steps["passive_schedule"]["encoded_words"] == [0, 0, 0, 0, 0, 100]
    assert steps["feed_in_limit"]["encoded_words"] == [1, 1]
    assert steps["remote_on_off"]["encoded_words"] == [0]
    assert "allowed_feed_in_w" in blocked
    assert blocked["allowed_feed_in_w"]["command_scope"] == "passive_schedule_extended"
    assert "unbalanced_support" in blocked
    assert "0x04" in blocked["unbalanced_support"]["blocked_reason"]
    # Feed-in modes 2/3 remain blocked.
    bad = _state(mode=3, feed_mode=2, feed_power=100)
    bad_profile = build_control_profile(bad, name="bad-feed")
    bad_plan = build_reproduction_plan(bad_profile, current)
    assert any(item["field"] == "feed_in_limitation_mode"
               for item in bad_plan["blocked_changes"])
    # Unresolved/watchdog/ramp/PCC changes carry exact outstanding blockers,
    # never a claim that documentation alone makes them executable.
    unresolved_state = _state()
    unresolved_state["parameters"][1]["actual_physical_value"] = 30
    unresolved_state["parameters"][1]["actual_raw_words"] = [30]
    unresolved_state["ac_power_regulation"][8]["actual_physical_value"] = 50
    unresolved_state["ac_power_regulation"][8]["actual_raw_words"] = [50]
    unresolved_state["ac_power_regulation"][12]["actual_physical_value"] = 100
    unresolved_state["ac_power_regulation"][12]["actual_raw_words"] = [100]
    unresolved_profile = build_control_profile(unresolved_state, name="unresolved")
    unresolved_plan = build_reproduction_plan(unresolved_profile, current)
    blocked = {item["field"]: item for item in unresolved_plan["blocked_changes"]}
    assert blocked["timeout_s"]["command_scope"] == "passive_scheduling"
    assert "watchdog_write_not_implemented" in blocked["timeout_s"]["blocked_reason"]
    assert "ramp_0x110A" in blocked["active_power_limit_speed"]["blocked_reason"]
    assert "0x1069" in blocked["pcc_power_bias_w"]["blocked_reason"]
    assert unresolved_plan["physical_transmission"] is False
    assert unresolved_plan["physical_write_capability"] is False


def test_profile_reproduction_plan_encoded_words_apply_on_virtual_bench():
    from ari_sofar.command.bench_slave import VirtualSerialBench
    from ari_sofar.transport.modbus_rtu import ModbusRtuTransport

    current = build_control_profile(_state(), name="current")
    target = build_control_profile(
        _state(mode=3, gdes=0, blo=0, bup=100), name="target")
    plan = build_reproduction_plan(target, current)
    schedule = next(step for step in plan["steps"]
                    if step["scope"] == "passive_schedule")
    with VirtualSerialBench() as bench:
        transport = ModbusRtuTransport(
            bench.slave_path, slave_id=1, serial_timeout_s=0.3,
            allow_writes=True,
            write_allowlist=((0x1110, 1), (0x1187, 6)))
        try:
            transport.write_multiple_registers(0x1110, [3])
            transport.write_multiple_registers(0x1187, schedule["encoded_words"])
            assert transport.read_holding_registers(0x1187, 6) == schedule["encoded_words"]
            assert bench.bank.get_i32(0x118B) == 100
            # Restore exact original.
            transport.write_multiple_registers(0x1187, [0] * 6)
            transport.write_multiple_registers(0x1110, [0])
            assert transport.read_holding_registers(0x1187, 6) == [0] * 6
            assert transport.read_holding_registers(0x1110, 1) == [0]
        finally:
            transport.disconnect()
        assert all(item["physical_transmission"] is False
                   and item["execution_classification"] == "virtual_serial_bench"
                   for item in bench.slave.requests)


def test_control_inventory_and_profile_api_routes(tmp_path):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from test_interactive_control import _service

    app, home, lab, production = _service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["firmware_semantics"]["profile_id"] == "hyd_g3_v120005_0136"
            assert state["control_function_inventory"]["contract"] == (
                "control_function_inventory_v1")
            ac = {item["key"]: item for item in state["ac_power_regulation"]}
            assert ac["pcc_power_bias_w"]["firmware_interpretation"]["selected_device"][
                "status"] == "calibration_readback_populated_mask_unsupported"
            assert ac["feed_in_limitation_mode"]["mode_interpretations"]["ari"][
                "write_allowed"] is True
            inventory = await (await client.get(
                f"/api/v1/control/inventory/{home.id}")).json()
            assert inventory["inventory"]["write_authority_granted"] is False
            assert inventory["inventory"]["device_id"] == home.id
            assert any(item["id"] == "unbalanced_support"
                       and item["physical_execution"] == "blocked"
                       for item in inventory["inventory"]["entries"])
            saved = await (await client.post(
                "/api/v1/control/profiles",
                json={"name": "api-baseline", "device_id": home.id,
                      "label": "API baseline"})).json()
            assert saved["saved"]["saved"] is True
            assert saved["physical_transmission"] is False
            listed = await (await client.get("/api/v1/control/profiles")).json()
            assert any(item["name"] == "api-baseline" for item in listed["profiles"])
            loaded = await (await client.get(
                "/api/v1/control/profiles/api-baseline")).json()
            assert loaded["profile"]["name"] == "api-baseline"
            compared = await (await client.post(
                "/api/v1/control/profiles/compare",
                json={"left": "api-baseline", "device_id": home.id})).json()
            assert compared["comparison"]["difference_count"] == 0
            plan = await (await client.post(
                "/api/v1/control/profiles/api-baseline/reproduce",
                json={"device_id": home.id})).json()
            assert plan["plan"]["physical_transmission"] is False
            assert plan["plan"]["steps"] == []
        finally:
            await client.close()

    asyncio.run(run())


def test_profile_active_session_verified_remote_block_and_on_off_capture():
    state = _state(mode=0, gdes=0, blo=0, bup=100, on_off=1)
    state["session"] = {
        "started_at": "2026-12-21T15:00:00+00:00",
        "current_verified": {
            "power_control_flags": 1,
            "active_export_limit_raw": 500,
            "active_import_limit_raw": 600,
            "reactive_power_setpoint_raw": 100,
            "power_factor_setpoint_raw": 95,
            "remote_on_off_control": 1,
        },
    }
    profile = build_control_profile(
        state, name="session-verified", use_active_session_verified=True)
    assert profile["capture_source"] == "active_session_current_verified"
    fields = profile["fields"]
    assert fields["power_control_flags"]["value"] == 1
    assert fields["power_control_flags"]["raw_words"] == [1]
    assert fields["active_export_limit"]["value"] == 50.0
    assert fields["active_export_limit"]["raw_words"] == [500]
    assert fields["active_import_limit"]["value"] == 60.0
    assert fields["reactive_power_setpoint"]["value"] == 10.0
    assert fields["power_factor_setpoint"]["value"] == pytest.approx(0.95)
    assert fields["remote_on_off_control"]["value"] == 1
    assert fields["remote_on_off_control"]["source"] == (
        "active_session_current_verified")

    # Reproduction plan uses the verified raw words for the remote block.
    current_state = _state()
    current_state["ac_power_regulation"][3]["actual_physical_value"] = 0
    current_state["ac_power_regulation"][3]["actual_raw_words"] = [0]
    current_state["ac_power_regulation"][4]["actual_physical_value"] = 100.0
    current_state["ac_power_regulation"][4]["actual_raw_words"] = [1000]
    current_state["ac_power_regulation"][5]["actual_physical_value"] = 100.0
    current_state["ac_power_regulation"][5]["actual_raw_words"] = [1000]
    current_state["ac_power_regulation"][6]["actual_physical_value"] = 0.0
    current_state["ac_power_regulation"][6]["actual_raw_words"] = [0]
    current_state["ac_power_regulation"][7]["actual_physical_value"] = 1.0
    current_state["ac_power_regulation"][7]["actual_raw_words"] = [100]
    current = build_control_profile(current_state, name="current")
    plan = build_reproduction_plan(profile, current)
    remote = next(step for step in plan["steps"]
                  if step["scope"] == "remote_power_block")
    assert remote["encoded_words"] == [1, 500, 600, 100, 95]
    assert remote["physical_transmission"] is False
    # Session capture fails closed when no verified values exist.
    empty = _state()
    empty["session"] = {"current_verified": {}}
    with pytest.raises(ValueError, match="no active verified"):
        build_control_profile(empty, name="empty",
                              use_active_session_verified=True)
