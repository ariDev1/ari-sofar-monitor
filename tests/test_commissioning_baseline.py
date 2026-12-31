"""Focused software-commissioning baseline and stability regression tests."""
from __future__ import annotations

import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.capabilities import resolve_control_capabilities
from ari_sofar.web.keys import RUNTIME

from test_multidevice_control import _device
from test_unbalanced_support_physical import (
    DummyOwnership, FakeFeedInLimitClient, FakeSchedulePhysicalClient,
    RecordingAcquisitionControl, _gateway_status_rules, _make_physical_service,
    _refresh_telemetry_timestamps, _seed_remote_power_evidence,
    _seed_zero_schedule, _write_authorization,
)


def _control_service(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="baseline-session-auth",
        allowed_commands=[
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16,
             "gdes_min_w": -500, "gdes_max_w": 400,
             "blo_min_w": -200, "blo_max_w": 400,
             "bup_min_w": 0, "bup_max_w": 400,
             "require_blo_le_bup": True},
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
        ])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 12
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control
    return app, home, production, manager, fake_client, auth_path


async def _apply_values(client, home, values):
    _refresh_telemetry_timestamps(
        client.server.app[RUNTIME].queries.path, home.id)
    proposed = await (await client.post(
        f"/api/v1/ems/devices/{home.id}/control/propose",
        json={"values": values})).json()
    assert proposed["request_status"] == "success", proposed
    reviewed = await (await client.post(
        f"/api/v1/ems/devices/{home.id}/control/review", json={})).json()
    assert reviewed["review"]["executable"] is True, reviewed
    applied = await (await _phase2c_bound_apply_post(client, home.id, {"recovery_wait_s": 0})).json()
    return applied


def test_gateway_status_probe_rechecks_transient_failure_before_success_ttl(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    from ari_sofar.gateway import status_probe

    token = tmp_path / "read.token"
    token.write_text("synthetic-read-token\n")
    token.chmod(0o600)
    device = _device(None, token_file=str(token), use_tls=False)
    clock = {"now": 100.0}
    monkeypatch.setattr(status_probe, "time", SimpleNamespace(
        monotonic=lambda: clock["now"]))
    status_probe.clear_gateway_status_cache()
    calls = []
    state = {"fail": False}

    class Response:
        status = 200

        def read(self, _limit):
            return b'{"request_status":"success","command":{"configured":true}}'

    class Connection:
        def __init__(self, *_args, **_kwargs):
            pass

        def request(self, *_args, **_kwargs):
            calls.append(1)
            if state["fail"]:
                raise OSError("synthetic gateway reconnect in progress")

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(status_probe.http.client, "HTTPConnection", Connection)
    assert status_probe.probe_gateway_status(device)["probe_status"] == "ok"
    clock["now"] += 2.0
    assert status_probe.probe_gateway_status(device)["probe_status"] == "ok"
    assert len(calls) == 1
    status_probe.clear_gateway_status_cache()
    state["fail"] = True
    failed = status_probe.probe_gateway_status(device)
    assert failed["probe_status"] == "unreachable"
    assert len(calls) == 2
    state["fail"] = False
    clock["now"] += 1.5
    # Still inside the old 5 s success TTL, but past the 1 s failure cache:
    # a gateway reconnect is observed promptly rather than after 5 s.
    assert status_probe.probe_gateway_status(device)["probe_status"] == "ok"
    assert len(calls) == 3


def test_capabilities_expose_physical_command_and_restoration_dimensions():
    caps = resolve_control_capabilities(_device(None), current_operating_mode=0)
    functions = {item["id"]: item for item in caps["functions"]}
    commands = {item["id"]: item for item in caps["commands"]}
    # Self-use same-installation evidence: operating modes, reactive Q, power
    # factor, active output/input limits and feed-in limitation are verified.
    for function_id in (
            "self_use_mode", "passive_mode", "reactive_power_target",
            "power_factor_target", "active_output_limit",
            "active_input_limit", "feed_in_limit", "remote_on_off"):
        assert functions[function_id]["physical_command_verified"] is True
        assert functions[function_id]["restoration_verified"] is True
        assert functions[function_id]["restoration_verification_status"] == (
            "verified_exact_original_readback")
    for function_id in (
            "gdes", "blo", "bup", "unbalanced_support",
            "extended_passive_schedule"):
        assert functions[function_id]["physical_command_verified"] is False
        assert functions[function_id]["restoration_verified"] is False
    for command_id in ("operating_mode", "remote_power_block", "feed_in_limit",
                       "remote_on_off"):
        assert commands[command_id]["physical_command_verified"] is True
        assert commands[command_id]["restoration_verified"] is True
    for command_id in ("unbalanced_support", "passive_schedule_extended"):
        assert commands[command_id]["physical_command_verified"] is False
        assert commands[command_id]["restoration_verified"] is False
    # Passive schedule evidence is Passive-mode specific.
    passive_caps = resolve_control_capabilities(
        _device(None), current_operating_mode=3)
    passive_functions = {item["id"]: item for item in passive_caps["functions"]}
    passive_commands = {item["id"]: item for item in passive_caps["commands"]}
    for function_id in ("gdes", "blo", "bup"):
        assert passive_functions[function_id]["physical_command_verified"] is True
        assert passive_functions[function_id]["restoration_verified"] is True
    assert passive_commands["passive_schedule"]["physical_command_verified"] is True
    # ARI 2026-12-30 Passive evidence is mode/identity-specific.
    assert passive_functions["power_factor_target"]["physical_command_verified"] is True
    assert passive_functions["power_factor_target"]["restoration_verified"] is True
    assert passive_functions["power_factor_target"]["operating_mode_qualification"][
        "electrical_effectiveness_verified"] is True
    assert passive_functions["feed_in_limit"]["physical_command_verified"] is True
    assert passive_functions["feed_in_limit"]["restoration_verified"] is True
    feed_qualification = passive_functions["feed_in_limit"][
        "operating_mode_qualification"]
    assert feed_qualification["experimental"] is True
    assert feed_qualification["electrical_effectiveness_verified"] is False
    assert passive_functions["reactive_power_target"]["physical_command_verified"] is False
    passive_evidence = {item["id"]: item for item in passive_caps[
        "commissioning_evidence"]}
    pf_passive = passive_evidence[
        "ari-power-factor-0x1105_5-passive-2026-12-30"]
    assert pf_passive["operating_modes"] == [3]
    assert pf_passive["mechanism"] == "fc16_0x1105_5_power_factor_passive"
    assert pf_passive["verified_words"] == [6, 1000, 1000, 0, 95]
    assert pf_passive["restored_words"] == [0, 1000, 1000, 0, 100]
    assert pf_passive["electrical_effectiveness_verified"] is True
    feed_passive = passive_evidence[
        "ari-feed-in-limit-0x1023_2-passive-2026-12-30"]
    assert feed_passive["operating_modes"] == [3]
    assert feed_passive["verified_words"] == [1, 1]
    assert feed_passive["restored_words"] == [0, 0]
    assert feed_passive["electrical_effectiveness_verified"] is False
    assert "unverified" in feed_passive["electrical_effectiveness_note"].lower()
    mode4_evidence = passive_evidence[
        "ari-operating-mode-0x1110-mode4-2026-12-30"]
    assert set(mode4_evidence["operating_modes"]) == {3, 4}
    assert mode4_evidence["verified_words"] == [4]
    assert mode4_evidence["restored_words"] == [3]
    assert "threshold" in mode4_evidence["note"].lower()
    profile = caps["firmware_profile"]
    assert "reactive_power_target" in profile["physically_verified_functions"]
    assert "power_factor_target" in profile["physically_verified_functions"]
    assert "feed_in_limit" in profile["physically_verified_functions"]
    assert any(
        item["mechanism"] == "fc16_0x1023_2_feed_in_limit" and
        item["operating_modes"] == [0] and item["verified_words"] == [1, 1]
        for item in caps["commissioning_evidence"])
    remote_evidence = next(
        item for item in caps["commissioning_evidence"]
        if item["mechanism"] == "fc16_0x1104_1_remote_on_off")
    assert remote_evidence["operating_modes"] == [0]
    assert remote_evidence["session_ids"] == [
        "90fd69d8-8db6-4225-b5bb-5f31e8318bfa"]
    assert remote_evidence["verified_words"] == [0]
    assert remote_evidence["restored_words"] == [1]
    assert "RemoteShutdown" in remote_evidence["note"]
    assert "not electrical isolation" in remote_evidence["note"]

    # Different inverter identity with matching firmware never inherits
    # commissioning configuration or physical evidence.
    other = _device(None, device_id="inverter_other", name="Other",
                    control_commissioned_commands=())
    other_caps = resolve_control_capabilities(other, current_operating_mode=0)
    assert all(item["physical_command_verified"] is False
               for item in other_caps["functions"])
    assert all(item["commissioning_evidence"] == []
               for item in other_caps["functions"])
    assert other_caps["available_commands"] == []
    assert other_caps["firmware_profile"]["physically_verified_functions"] == []
    other_commands = {item["id"]: item for item in other_caps["commands"]}
    assert other_commands["remote_on_off"]["commissioned"] is False
    assert other_commands["remote_on_off"]["physical_command_verified"] is False

    # Explicit per-device commissioning alone never invents restoration evidence.
    lab = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        gateway_channel="inverter_2",
        control_commissioned_commands=("operating_mode",))
    lab_caps = resolve_control_capabilities(lab, current_operating_mode=0)
    lab_commands = {item["id"]: item for item in lab_caps["commands"]}
    assert lab_commands["operating_mode"]["commissioned"] is True
    assert lab_commands["operating_mode"]["physical_command_verified"] is False
    assert lab_commands["operating_mode"]["restoration_verified"] is False


def test_repeated_mode_and_schedule_operations_with_stale_readback_and_temp_passive_restore(tmp_path):
    app, home, production, manager, fake_client, auth_path = _control_service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "repeat-baseline"})).json()
            assert started["request_status"] == "success", started

            # §9.31 persists the verified immediate FC03 operating-mode readback
            # as authoritative telemetry and session evidence. After the first
            # verified 0->3 write, older seeded persisted mode 0 is superseded,
            # so the next preflight sees persisted/current mode 3 and must not
            # emit the obsolete stale-persisted-evidence warning.
            _refresh_telemetry_timestamps(production, home.id)
            first = await _apply_values(client, home, {"energy_storage_mode": 3})
            assert first["request_status"] == "success", first
            assert first["result_classification"] == "verified_readback"
            assert first["verification_record"]["contract"] == (
                "physical_command_verification_v1")
            assert first["verification_record"]["selected_inverter"] == {
                "device_id": "inverter_home", "firmware": "V120005",
                "protocol_version": "01.36", "gateway_channel": "inverter_1",
                "slave_id": 1}
            assert first["verification_record"]["encoded_words"] == [3]
            assert first["verification_record"]["modbus_acknowledgment"] is True
            assert first["verification_record"]["immediate_readback"][
                "match"] is True
            _refresh_telemetry_timestamps(production, home.id)
            switched = await _apply_values(client, home, {"energy_storage_mode": 0})
            assert switched["request_status"] == "success", switched
            preflight = switched["preflight"]
            warning_codes = {item["code"] for item in preflight.get("warnings", [])}
            assert "persisted_operating_mode_evidence_stale" not in warning_codes
            assert "persisted_operating_mode_mismatch" not in preflight.get(
                "blocker_codes", [])
            tracking = preflight["state_tracking"]
            assert tracking["immutable_original"] == 0
            assert tracking["last_verified_applied"] == 3
            assert tracking["current_physical_observed"] == 3
            assert tracking["persisted_observed"] == 3
            assert switched["verification_record"][
                "verified_operating_mode_before"] == 3
            assert switched["verification_record"][
                "verified_operating_mode_after"] == 0

            # Repeated schedule adjustments without diagnostics refresh.
            _refresh_telemetry_timestamps(production, home.id)
            assert (await _apply_values(
                client, home, {"energy_storage_mode": 3}))["request_status"] == "success"
            _refresh_telemetry_timestamps(production, home.id)
            first_schedule = await _apply_values(
                client, home, {"gdes_w": 0, "blo_w": 0, "bup_w": 100})
            assert first_schedule["request_status"] == "success", first_schedule
            assert first_schedule["persisted_readback"]["persisted"] is True
            assert first_schedule["persisted_readback"]["raw_words"] == [
                0, 0, 0, 0, 0, 100]
            _refresh_telemetry_timestamps(production, home.id)
            second_schedule = await _apply_values(
                client, home, {"gdes_w": 0, "blo_w": 0, "bup_w": 150})
            assert second_schedule["request_status"] == "success", second_schedule
            # The immediate FC03 readback above is persisted as authoritative
            # current schedule evidence, so this is not a stale persisted lag.
            assert "persisted_passive_schedule_evidence_stale" not in {
                item["code"] for item in second_schedule["preflight"].get(
                    "warnings", [])}
            assert "persisted_passive_schedule_mismatch" not in                 second_schedule["preflight"].get("blocker_codes", [])

            # Return to Self-use while a non-original schedule remains, then
            # restore: the ordered plan must enter Passive temporarily,
            # restore the original schedule, then restore the original mode.
            _refresh_telemetry_timestamps(production, home.id)
            to_self_use = await _apply_values(
                client, home, {"energy_storage_mode": 0})
            assert to_self_use["request_status"] == "success", to_self_use
            _refresh_telemetry_timestamps(production, home.id)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            steps = restored["restoration_steps"]
            assert [step["kind"] for step in steps] == [
                "operating_mode", "passive_schedule", "operating_mode"]
            assert steps[0]["command"]["proposed_value"] == {
                "energy_storage_mode": 3}
            assert steps[0].get("temporary_restoration_prerequisite") is True
            assert steps[2]["command"]["proposed_value"] == {
                "energy_storage_mode": 0}
            assert fake_client.registers[0x1110] == [0]
            assert fake_client.registers[0x1187] == [0] * 6
            assert fake_client.writes[-3:] == [
                (0x1110, [3]), (0x1187, [0] * 6), (0x1110, [0])]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert not auth_path.exists()
        finally:
            await client.close()
    asyncio.run(run())


def test_operating_mode_preflight_retains_stale_persisted_evidence_warning(
        tmp_path):
    """Without an authoritative readback, older persisted mode evidence warns.

    §9.31 persists immediate verified readbacks as authoritative telemetry, so
    the commissioning workflow above intentionally no longer emits the old stale
    warning. This focused case preserves the legacy persisted-evidence path:
    stale persisted mode 0 is a warning (not silent acceptance or mismatch
    blocker) when the live frame still confirms last verified mode 3, while the
    mandatory fresh gateway pre-write readback remains required.
    """
    from copy import deepcopy
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone

    from ari_sofar.command.unbalanced_support import (
        evaluate_operating_mode_preflight, load_physical_command_authorization,
    )
    from ari_sofar.control.evidence import read_persisted_control_evidence

    app, home, production, manager, _fake_client, auth_path = _control_service(tmp_path)
    _refresh_telemetry_timestamps(production, home.id)
    authorization = load_physical_command_authorization(auth_path)
    frame = manager._fresh_frame_for_physical(home)
    evidence = deepcopy(read_persisted_control_evidence(production, home.id))
    now = datetime.now(timezone.utc)
    stale_at = (now - timedelta(seconds=30)).isoformat()
    evidence["configuration_readback"]["energy_management_mode"] = {
        "value": 0, "observed_at": stale_at, "kind": "persisted_stale",
        "raw_address": 0x1110, "raw_words": [0],
    }
    frame.measurements["energy_management_mode"] = replace(
        frame.measurements["energy_management_mode"],
        value=3, raw_value=3, quality="valid",
        observed_at=(now - timedelta(seconds=1)).isoformat())
    result = evaluate_operating_mode_preflight(
        frame=frame, evidence=evidence, device_id=home.id,
        firmware="V120005", protocol_version="01.36",
        gateway_channel="inverter_1", authorization=authorization,
        original_value=0, proposed_value=0,
        changes={"energy_storage_mode": {"original": 0, "proposed": 0}},
        current_value=3, current_verified_at=now.isoformat(), action="apply")
    warning_codes = {item["code"] for item in result.get("warnings", [])}
    assert "persisted_operating_mode_evidence_stale" in warning_codes
    assert "persisted_operating_mode_mismatch" not in result["blocker_codes"]
    assert result["state_tracking"]["persisted_observed"] == 0
    assert result["state_tracking"]["current_physical_observed"] == 3
    assert result["state_tracking"]["last_verified_applied"] == 3
    assert result["state_tracking"]["immutable_original"] == 0


def test_passive_schedule_preflight_retains_stale_persisted_evidence_warning(
        tmp_path):
    """Older persisted schedule evidence warns while fresh readback stays mandatory."""
    from copy import deepcopy
    from datetime import datetime, timedelta, timezone

    from ari_sofar.command.unbalanced_support import (
        evaluate_passive_schedule_preflight, load_physical_command_authorization,
    )
    from ari_sofar.control.evidence import read_persisted_control_evidence

    app, home, production, manager, _fake_client, auth_path = _control_service(tmp_path)
    _refresh_telemetry_timestamps(production, home.id)
    authorization = load_physical_command_authorization(auth_path)
    frame = manager._fresh_frame_for_physical(home)
    evidence = deepcopy(read_persisted_control_evidence(production, home.id))
    now = datetime.now(timezone.utc)
    stale_at = (now - timedelta(seconds=30)).isoformat()
    for key in ("passive_manual_gdes", "passive_battery_min",
                "passive_battery_max"):
        evidence["configuration_readback"][key] = {
            "value": 0, "observed_at": stale_at,
            "kind": "persisted_stale", "raw_address": 0x1187,
            "raw_words": [0, 0],
        }
    current = {"gdes_w": 0, "blo_w": 0, "bup_w": 100}
    proposed = {"gdes_w": 0, "blo_w": 0, "bup_w": 150}
    result = evaluate_passive_schedule_preflight(
        frame=frame, evidence=evidence, device_id=home.id,
        firmware="V120005", protocol_version="01.36",
        gateway_channel="inverter_1", authorization=authorization,
        current_value=current, proposed_value=proposed,
        changes={"bup_w": {"original": 100, "proposed": 150}},
        action="apply", current_mode=3, original_value={
            "gdes_w": 0, "blo_w": 0, "bup_w": 0},
        current_verified_at=now.isoformat())
    warning_codes = {item["code"] for item in result.get("warnings", [])}
    assert "persisted_passive_schedule_evidence_stale" in warning_codes
    assert "persisted_passive_schedule_mismatch" not in result["blocker_codes"]
    assert result["state_tracking"]["current_physical_observed"] == {
        "gdes_w": 0, "blo_w": 0, "bup_w": 0}
    assert result["state_tracking"]["last_verified_applied"] == current
    assert result["state_tracking"]["immutable_original"] == {
        "gdes_w": 0, "blo_w": 0, "bup_w": 0}


def test_restore_only_renewal_after_switch_to_self_use_includes_temp_passive_step(tmp_path):
    from datetime import datetime, timedelta, timezone

    app, home, production, manager, fake_client, auth_path = _control_service(tmp_path)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "temp-passive-renewal"})).json()
            assert started["request_status"] == "success", started
            assert (await _apply_values(
                client, home, {"energy_storage_mode": 3}))["request_status"] == "success"
            assert (await _apply_values(
                client, home, {"gdes_w": 0, "blo_w": 0, "bup_w": 100})
                )["request_status"] == "success"
            assert (await _apply_values(
                client, home, {"energy_storage_mode": 0}))["request_status"] == "success"
            expired = json.loads(auth_path.read_text())
            now = datetime.now(timezone.utc)
            expired["issued_at"] = (now - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (now - timedelta(minutes=10)).isoformat()
            auth_path.write_text(json.dumps(expired))
            auth_path.chmod(0o600)
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["manual_research"][
                "restoration_renewal_available"] is True
            renewed = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization/restore",
                json={"operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert renewed["request_status"] == "success", renewed
            assert renewed["authorization"]["max_commands"] == 3
            _refresh_telemetry_timestamps(production, home.id)
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert [step["kind"] for step in restored["restoration_steps"]] == [
                "operating_mode", "passive_schedule", "operating_mode"]
            assert fake_client.writes[-3:] == [
                (0x1110, [3]), (0x1187, [0] * 6), (0x1110, [0])]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_feed_in_readback_persists_and_restoration_evidence_is_audited(tmp_path):
    from ari_sofar.command.unbalanced_support import (
        feed_in_limit_values_from_config)
    from ari_sofar.control.audit import ControlAuditStore
    from ari_sofar.control.evidence import read_persisted_control_evidence

    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    auth_path = _write_authorization(
        tmp_path, authorization_id="feed-in-persist-auth",
        allowed_commands=[{
            "kind": "feed_in_limit", "register_address": 0x1023,
            "width": 2, "function_code": 16,
            "field_bounds": {
                "feed_in_limitation_mode": [0, 1],
                "feed_in_power_limit_w": [0, 500]}}])
    data = json.loads(auth_path.read_text())
    data["max_commands"] = 4
    data["max_session_duration_s"] = 600
    auth_path.write_text(json.dumps(data))
    auth_path.chmod(0o600)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    manager.gateway_command_capability_probe = lambda device: _gateway_status_rules(
        device, feed_in=True)
    manager.physical_authorization_path = auth_path
    fake_client = FakeFeedInLimitClient([0, 0])
    manager.physical_client_factory = lambda auth: fake_client
    manager.physical_post_write_wait_s = 0.0
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = RecordingAcquisitionControl()

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "feed-in-persist"})).json()
            assert started["request_status"] == "success", started
            audit_id = started["session"]["audit_session_id"]
            applied = await _apply_values(
                client, home, {"feed_in_limitation_mode": 1,
                               "feed_in_power_limit_w": 100})
            assert applied["request_status"] == "success", applied
            assert applied["result_classification"] == "verified_readback"
            assert applied["persisted_readback"]["persisted"] is True
            assert applied["persisted_readback"]["raw_words"] == [1, 1]
            evidence = read_persisted_control_evidence(production, home.id)
            assert feed_in_limit_values_from_config(
                evidence["configuration_readback"]) == {
                "feed_in_limitation_mode": 1, "feed_in_power_limit_w": 100}
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            assert restored["persisted_readback"]["raw_words"] == [0, 0]
            evidence = read_persisted_control_evidence(production, home.id)
            assert feed_in_limit_values_from_config(
                evidence["configuration_readback"]) == {
                "feed_in_limitation_mode": 0, "feed_in_power_limit_w": 0}
            audit = ControlAuditStore(tmp_path / "ari-sofar-control-audit.sqlite")
            try:
                assert audit.verify_chain(audit_id) is True
                events = audit.physical_events(audit_id)
                verification = [event["payload"] for event in events
                                if event["event_type"] ==
                                "physical_command_verification_recorded"]
                assert len(verification) == 2
                assert all(item["timing"]["total_s"] >= 0
                           for item in verification)
                assert verification[0]["verification_record"][
                    "immediate_readback"]["raw_words"] == [1, 1]
                completed = [event["payload"] for event in events
                             if event["event_type"] ==
                             "physical_restoration_sequence_completed"]
                assert len(completed) == 1
                assert completed[0]["restoration_verified"] is True
                assert completed[0]["restoration_steps"][0][
                    "readback"]["raw_words"] == [0, 0]
                assert completed[0]["timing"]["total_s"] >= 0
            finally:
                audit.close()
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_uncertain_readback_mismatch_blocks_finish_and_reconciles_before_restore(tmp_path):
    app, home, production, manager, fake_client, auth_path = _control_service(tmp_path)

    class ReadbackMismatchClient(FakeSchedulePhysicalClient):
        mismatch_once = True

        def write_words(self, words, *, register_address=None,
                        register_width=None, nonce=None, request_id=None):
            result = super().write_words(
                words, register_address=register_address,
                register_width=register_width, nonce=nonce,
                request_id=request_id)
            if register_address == 0x1110 and self.mismatch_once:
                self.mismatch_once = False
                # The write reached the device (registers now 3), but the
                # immediate readback response did not match.
                result["readback_raw_words"] = [0]
                result["readback_match"] = False
                result["outcome"] = "write_acknowledged_readback_mismatch"
            return result

    mismatch_client = ReadbackMismatchClient()
    manager.physical_client_factory = lambda auth: mismatch_client

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            started = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "test-op", "experiment_id": "uncertain"})).json()
            assert started["request_status"] == "success", started
            mismatch = await _apply_values(client, home, {"energy_storage_mode": 3})
            assert mismatch["request_status"] == "failure", mismatch
            assert mismatch["status"] == "PHYSICAL_READBACK_MISMATCH"
            assert mismatch["result_classification"] == "readback_mismatch"
            assert mismatch["physical_transmission"] is True

            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            restoration = state["manual_research"]["restoration"]
            assert restoration["required"] is True
            assert restoration["verified_original"] is False
            assert restoration["requires_reconciliation"] is True
            assert restoration["uncertain_writes"][0]["register_address"] == 0x1110

            # The session cannot be dropped while the write outcome is unresolved.
            refused_end = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert refused_end["request_status"] == "failure"
            assert refused_end["status"] == "REFUSED_UNCERTAIN_PHYSICAL_WRITE"

            # Restore first reconciles by fresh read-only readback (device is 3),
            # then writes the exact original mode 0 once.
            restored = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/restore",
                json={"recovery_wait_s": 0})).json()
            assert restored["request_status"] == "success", restored
            assert restored["restoration_verified"] is True
            reconciliation = restored["uncertain_write_reconciliation"]
            assert reconciliation["reconciled"] is True
            assert reconciliation["entries"][0]["raw_words"] == [3]
            assert mismatch_client.writes == [
                (0x1110, [3]), (0x1110, [0])]
            assert mismatch_client.registers[0x1110] == [0]
            ended = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert ended["request_status"] == "success", ended
            assert not auth_path.exists()
        finally:
            await client.close()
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
