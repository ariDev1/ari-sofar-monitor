"""Device-independent multi-inverter control capability and isolation tests."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command import recovery
from ari_sofar.command.physical import build_physical_snapshot_from_readback
from ari_sofar.command.unbalanced_support import (
    PhysicalCommandError, authorization_path_for,
    build_physical_command_plan,
    load_physical_command_authorization,
    evaluate_operating_mode_preflight,
)
from ari_sofar.control.capabilities import (
    resolve_control_capabilities, resolve_firmware_profile,
)
from ari_sofar.control.gateway_capability import (
    gateway_status_command_capability,
)
from ari_sofar.devices import Settings, load_settings
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME

from test_ems_runtime import (
    CATALOGUE, build_production_db, make_config, synthetic_device,
)
from test_interactive_control import _seed_control_evidence

ROOT = Path(__file__).parents[1]


def _device(tmp_path, *, device_id="inverter_home", name="ARI", **overrides):
    device = replace(
        synthetic_device(device_id, name),
        model="HYD 10KTL-3PH",
        firmware=overrides.pop("firmware", "V120005"),
        protocol_version=overrides.pop("protocol_version", "01.36"),
        transport=overrides.pop("transport", "remote_rtu"),
        address=overrides.pop("address", "127.0.0.1"),
        port=overrides.pop("port", 18080),
        gateway_channel=overrides.pop("gateway_channel", "inverter_1"),
        slave_id=1,
        token_file=None,
        control_commissioned_commands=overrides.pop(
            "control_commissioned_commands",
            ("operating_mode", "passive_schedule", "remote_power_block",
             "feed_in_limit", "remote_on_off")),
    )
    return replace(device, **overrides)


def test_config_supports_control_restoration_destination_and_rejects_unknown(tmp_path):
    config = tmp_path / "restoration-destination.toml"
    config.write_text('''
database = "db.sqlite"
catalogue = "registers/sofar_hyd_g3.toml"

[[devices]]
id = "inverter_home"
name = "ARI"
transport = "solarman_v5"
address = "SET_LOCALLY"
enabled = false
firmware = "V120005"
protocol_version = "01.36"
control_enabled = true
control_restoration_destination = "mode_only_self_use"

[[devices]]
id = "inverter_lab"
name = "Labor"
transport = "solarman_v5"
address = "SET_LOCALLY"
enabled = false
firmware = "V112351"
protocol_version = "01.08"

[devices.control]
enabled = true
restoration_destination = "mode_only_self_use"
''')
    settings = load_settings(config)
    assert settings.invalid_devices == ()
    home = next(d for d in settings.devices if d.id == "inverter_home")
    lab = next(d for d in settings.devices if d.id == "inverter_lab")
    assert home.control_restoration_destination == "mode_only_self_use"
    assert lab.control_restoration_destination == "mode_only_self_use"

    default_config = tmp_path / "restoration-default.toml"
    default_config.write_text(config.read_text().replace(
        'control_restoration_destination = "mode_only_self_use"\n', "").replace(
        'restoration_destination = "mode_only_self_use"\n',
        'restoration_destination = "captured_original"\n'))
    default_settings = load_settings(default_config)
    assert default_settings.invalid_devices == ()
    assert all(device.control_restoration_destination == "captured_original"
               for device in default_settings.devices)

    invalid = tmp_path / "restoration-invalid.toml"
    invalid.write_text(config.read_text().replace(
        'restoration_destination = "mode_only_self_use"',
        'restoration_destination = "unknown_destination"'))
    invalid_settings = load_settings(invalid)
    assert invalid_settings.devices == ()
    assert invalid_settings.invalid_devices
    assert any("control_restoration_destination" in reason
               for _, reason in invalid_settings.invalid_devices)


def test_config_supports_per_device_control_fields_and_nested_control(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('''
database = "db.sqlite"
catalogue = "registers/sofar_hyd_g3.toml"

[[devices]]
id = "inverter_home"
name = "ARI"
transport = "solarman_v5"
address = "SET_LOCALLY"
enabled = false
firmware = "V120005"
protocol_version = "01.36"
control_enabled = true
control_commissioned_commands = ["operating_mode", "passive_schedule"]

[[devices]]
id = "inverter_lab"
name = "Labor"
transport = "solarman_v5"
address = "SET_LOCALLY"
enabled = false
firmware = "V112351"
protocol_version = "01.08"

[devices.control]
enabled = false
commissioned_commands = []
disabled_reason = "laboratory bench maintenance"
''')
    settings = load_settings(config)
    home = next(d for d in settings.devices if d.id == "inverter_home")
    lab = next(d for d in settings.devices if d.id == "inverter_lab")
    assert home.control_enabled is True
    assert home.protocol_version == "01.36"
    assert home.control_commissioned_commands == ("operating_mode", "passive_schedule")
    assert lab.control_enabled is False
    assert lab.control_commissioned_commands == ()
    assert lab.control_disabled_reason == "laboratory bench maintenance"
    assert lab.protocol_version == "01.08"


def test_independent_capabilities_firmware_transport_and_commissioning():
    home = _device(None, transport="remote_rtu")
    ari_solarman = _device(None, transport="solarman_v5", gateway_channel="")
    lab_solarman = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        transport="solarman_v5", gateway_channel="",
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block"))
    lab_remote = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        transport="remote_rtu", gateway_channel="inverter_2",
        control_commissioned_commands=("operating_mode", "remote_power_block"))
    ari_uncommissioned = _device(
        None, control_commissioned_commands=())

    ari_caps = resolve_control_capabilities(home)
    ari_solarman_caps = resolve_control_capabilities(ari_solarman)
    lab_solar_caps = resolve_control_capabilities(lab_solarman)
    lab_remote_caps = resolve_control_capabilities(lab_remote)
    ari_empty_caps = resolve_control_capabilities(ari_uncommissioned)

    assert ari_caps["device_id"] == "inverter_home"
    assert ari_caps["transport"]["available"] is True
    assert set(ari_caps["available_commands"]) == {
        "operating_mode", "passive_schedule", "remote_power_block"}
    by_function = {item["id"]: item for item in ari_caps["functions"]}
    for key in ("reactive_power_target", "power_factor_target",
                "active_output_limit", "active_input_limit",
                "feed_in_limit", "remote_on_off"):
        assert by_function[key]["commissioned"] is True
    for key in ("unbalanced_support", "extended_passive_schedule"):
        assert by_function[key]["commissioned"] is False
        assert by_function[key]["available"] is False
    assert by_function["power_factor_target"]["status"] == "physically_commissioned"
    assert by_function["power_factor_target"]["physical_command_verified"] is True
    # A SOLARMAN V5 read transport is never a physical write path, even for
    # ARI firmware with matching protocol/commissioning configuration.
    assert ari_solarman_caps["transport"]["available"] is False
    assert "solarman_v5" in ari_solarman_caps["transport"]["reason"]
    # Different firmware/protocol profile; never inherit ARI commissioning or
    # physical evidence.
    assert resolve_firmware_profile(home).id != resolve_firmware_profile(lab_remote).id
    assert resolve_firmware_profile(lab_solarman).id == (
        "hyd_g3_v112351_0108")
    assert lab_solar_caps["control_allowed"] is True
    assert lab_solar_caps["transport"]["available"] is False
    assert "solarman_v5" in lab_solar_caps["transport"]["reason"]
    assert lab_solar_caps["available_commands"] == []
    assert any("RS485" in item for item in lab_solar_caps["transport"]["requirements"])
    # Explicit per-device commissioning works for both firmware profiles only
    # with a verified remote_rtu transport.
    assert lab_remote_caps["transport"]["available"] is True
    assert set(lab_remote_caps["available_commands"]) == {
        "operating_mode", "remote_power_block"}
    assert "passive_schedule" not in lab_remote_caps["available_commands"]
    assert lab_remote_caps["firmware_profile"]["command_profile_supported"] is True
    assert lab_remote_caps["firmware_profile"]["firmware_write_verified"] is False
    assert lab_remote_caps["firmware_profile"]["physically_verified_commands"] == []
    lab_commands = {item["id"]: item for item in lab_remote_caps["commands"]}
    assert lab_commands["operating_mode"]["firmware_supported"] is True
    assert lab_commands["operating_mode"]["commissioned"] is True
    assert lab_commands["operating_mode"]["physical_command_verified"] is False
    assert lab_commands["operating_mode"]["commissioning_evidence"] == []
    # Explicit empty list overrides profile defaults even for ARI firmware.
    assert ari_empty_caps["available_commands"] == []
    assert ari_empty_caps["firmware_profile"]["explicit_commissioned_commands"] == []
    # Omitted commissioning configuration fails closed for every device.
    unset = _device(None, control_commissioned_commands=None)
    assert resolve_control_capabilities(unset)["available_commands"] == []


def test_labor_firmware_profile_supports_operator_commissioning_without_ari_evidence():
    lab = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        transport="remote_rtu", gateway_channel="inverter_2",
        control_enabled=True,
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block",
            "feed_in_limit", "remote_on_off"))
    # Gateway rules matching the Labor identity make the optional review
    # scopes available too. They contain no physical commissioning evidence.
    gateway_rules = {
        "feed_in_limit": {
            "available": True, "status": "verified_supported", "reason": None,
            "observed_at": None,
            "gateway_rule": {
                "register_address": 0x1023, "width": 2,
                "function_code": 16, "kind": "feed_in_limit"}},
        "remote_on_off": {
            "available": True, "status": "verified_supported", "reason": None,
            "observed_at": None,
            "gateway_rule": {
                "register_address": 0x1104, "width": 1,
                "function_code": 16, "allowed_values": [0, 1]}},
    }
    caps = resolve_control_capabilities(
        lab, current_operating_mode=0, gateway_commands=gateway_rules)
    assert caps["control_allowed"] is True
    assert caps["transport"]["available"] is True
    assert set(caps["available_commands"]) == {
        "operating_mode", "passive_schedule", "remote_power_block",
        "feed_in_limit", "remote_on_off"}
    profile = caps["firmware_profile"]
    assert profile["id"] == "hyd_g3_v112351_0108"
    assert profile["command_profile_supported"] is True
    assert profile["firmware_write_verified"] is False
    assert profile["effective_commissioned_commands"] == [
        "operating_mode", "passive_schedule", "remote_power_block",
        "feed_in_limit", "remote_on_off"]
    assert profile["physically_verified_commands"] == []
    assert profile["restored_verified_commands"] == []
    assert profile["physically_verified_functions"] == []
    assert profile["commissioning_evidence"] == []
    commands = {item["id"]: item for item in caps["commands"]}
    for command_id in ("operating_mode", "passive_schedule",
                       "remote_power_block", "feed_in_limit",
                       "remote_on_off"):
        command = commands[command_id]
        assert command["commissioned"] is True
        assert command["available"] is True
        assert command["firmware_supported"] is True
        assert command["physical_command_verified"] is False
        assert command["restoration_verified"] is False
        assert command["commissioning_evidence"] == []
    assert commands["unbalanced_support"]["commissioned"] is False
    assert commands["passive_schedule_extended"]["commissioned"] is False
    # An unsupported/unknown firmware/protocol pair fails closed even with a
    # commissioning list configured.
    unknown = _device(
        None, device_id="inverter_other", name="Other",
        firmware="V112351", protocol_version="9.99",
        control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block"))
    unknown_caps = resolve_control_capabilities(unknown)
    assert unknown_caps["firmware_profile"]["command_profile_supported"] is False
    assert unknown_caps["available_commands"] == []
    assert all(item["status"] == "unsupported"
               for item in unknown_caps["commands"])


def test_gateway_status_identity_checks_protocol_version():
    lab = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        transport="remote_rtu", gateway_channel="inverter_2")
    rule = {
        "register_address": 0x1104, "width": 1, "function_code": 16,
        "allowed_values": [0, 1]}
    matching = {
        "request_status": "success",
        "command": {
            "configured": True, "device_id": "inverter_lab",
            "firmware": "V112351", "protocol_version": "01.08",
            "channel": "inverter_2", "rules": [rule]}}
    ok = gateway_status_command_capability(
        matching, "remote_on_off", device=lab)
    assert ok["available"] is True
    mismatch = {
        "request_status": "success",
        "command": {
            **matching["command"], "protocol_version": "01.36"}}
    rejected = gateway_status_command_capability(
        mismatch, "remote_on_off", device=lab)
    assert rejected["available"] is False
    assert rejected["status"] == "identity_mismatch"
    assert rejected["reason"] == "deployed_gateway_protocol_version_mismatch"


def test_capabilities_disabled_status_and_capability_mask_unsupported():
    device = _device(
        None, control_enabled=False, control_disabled_reason="disabled by operator")
    caps = resolve_control_capabilities(device)
    assert caps["control_allowed"] is False
    assert caps["control_disabled_reason"] == "disabled by operator"
    assert caps["available_commands"] == []
    assert all(item["status"] in ("unavailable", "unsupported")
               for item in caps["commands"])
    assert all(item["status"] == "unavailable" for item in caps["commands"]
               if item["implemented"])

    # Mask evidence explicitly declaring 0x1038 unsupported is surfaced.
    device = _device(None)
    evidence = {
        "capability_evidence": {
            "config_basic_mask": {
                "words": [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF],
            },
        },
    }
    caps = resolve_control_capabilities(device, evidence)
    unbalanced = next(item for item in caps["commands"]
                      if item["id"] == "unbalanced_support")
    # Full mask supports 0x1038; now clear its bit (offset 0x38 = 56).
    assert unbalanced["capability_mask"] == "declared_supported"
    evidence["capability_evidence"]["config_basic_mask"]["words"] = [
        0xFFFF & ~(1 << ((0x1038 - 0x1000) - 48)), 0xFFFF, 0xFFFF, 0xFFFF]
    caps = resolve_control_capabilities(device, evidence)
    unbalanced = next(item for item in caps["commands"]
                      if item["id"] == "unbalanced_support")
    assert unbalanced["capability_mask"] == "declared_unsupported"
    assert unbalanced["status"] == "unsupported"
    assert "capability_mask_declares_register_unsupported" in unbalanced["reasons"]


def test_firmware_dependent_plan_identity_and_cross_device_authorization_rejection(tmp_path):
    home = _device(None)
    lab = _device(
        None, device_id="inverter_lab", name="Labor",
        firmware="V112351", protocol_version="01.08",
        gateway_channel="inverter_2")
    assert resolve_firmware_profile(home).protocol_version == "01.36"
    assert resolve_firmware_profile(lab).protocol_version == "01.08"
    lab_plan = build_physical_command_plan(
        lab.id, "V112351", value=0, original_value=1,
        protocol_version="01.08", gateway_channel="inverter_2", slave_id=1)
    assert lab_plan["device_id"] == "inverter_lab"
    assert lab_plan["firmware"] == "V112351"
    assert lab_plan["protocol_version"] == "01.08"
    assert lab_plan["gateway_channel"] == "inverter_2"
    ari_plan = build_physical_command_plan(
        home.id, "V120005", value=0, original_value=1,
        protocol_version="01.36", gateway_channel="inverter_1", slave_id=1)
    assert ari_plan["protocol_version"] == "01.36"
    assert ari_plan["gateway_channel"] == "inverter_1"

    base = tmp_path / "physical-command-authorization.json"
    ari_path = authorization_path_for("inverter_home", base)
    lab_path = authorization_path_for("inverter_lab", base)
    assert ari_path == base
    assert lab_path != base and "inverter_lab" in lab_path.name

    now = datetime.now(timezone.utc)
    auth = {
        "authorization_id": "lab-auth", "operator": "op",
        "experiment_id": "lab",
        "device_id": "inverter_lab", "firmware": "V112351",
        "protocol_version": "01.08", "gateway_channel": "inverter_2",
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-LAB-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
        "issued_at": (now - timedelta(seconds=5)).isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
        "max_commands": 4, "max_session_duration_s": 120,
        "operator_on_site": True, "independent_shutdown_ready": True,
        "explicit_write_authorization": True, "function_code": 16,
        "allowed_register_address": 0x1038, "allowed_values": [0, 1],
    }
    lab_path.write_text(json.dumps(auth))
    lab_path.chmod(0o600)
    loaded = load_physical_command_authorization(
        lab_path, expected_device_id="inverter_lab",
        expected_firmware="V112351", expected_protocol_version="01.08",
        expected_gateway_channel="inverter_2")
    assert loaded.device_id == "inverter_lab"
    with pytest.raises(PhysicalCommandError, match="device"):
        load_physical_command_authorization(
            lab_path, expected_device_id="inverter_home")
    # ARI path does not exist; loading missing file is not an authorization.
    assert load_physical_command_authorization(ari_path) is None


def _service(tmp_path):
    home = _device(tmp_path, device_id="inverter_home", name="ARI synthetic")
    lab = _device(
        tmp_path, device_id="inverter_lab", name="Labor synthetic",
        firmware="V112351", protocol_version="01.08",
        transport="remote_rtu", gateway_channel="inverter_2",
        port=18082, control_commissioned_commands=(
            "operating_mode", "passive_schedule", "remote_power_block",
            "feed_in_limit", "remote_on_off"))
    production = tmp_path / "production.sqlite"
    now = datetime.now(timezone.utc) - timedelta(seconds=2)
    build_production_db(production, [home, lab], offsets=(0, 1), start=now)
    _seed_control_evidence(production, home, now - timedelta(seconds=1))
    _seed_control_evidence(production, lab,
                           now - timedelta(seconds=1, milliseconds=1))
    config = make_config(tmp_path, [home, lab])
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)
    manager = app[RUNTIME].interactive_control
    manager.physical_authorization_path = (
        tmp_path / "physical-command-authorization.json")
    manager.physical_authorization_template_path = None
    manager.physical_refresh_wait_s = 0.0
    manager.physical_post_write_wait_s = 0.0
    return app, home, lab, production


def test_switching_inverters_uses_device_specific_sessions_and_authorizations(tmp_path):
    app, home, lab, production = _service(tmp_path)
    manager = app[RUNTIME].interactive_control
    _seed_token = tmp_path / "command.token"
    _seed_token.write_text("synthetic-write-token\n")
    _seed_token.chmod(0o600)
    # Per-device explicit templates (default naming convention).
    for device in (home, lab):
        template = {
            "device_id": device.id,
            "firmware": device.firmware,
            "protocol_version": device.protocol_version,
            "gateway_channel": device.gateway_channel,
            "gateway_address": "127.0.0.1",
            "gateway_port": device.port,
            "expected_serial_path": "/dev/serial/by-id/usb-TEST-if00-port0",
            "command_token_file": str(_seed_token),
        }
        path = (tmp_path / "physical-authorization-template.json"
                if device.id == home.id else
                tmp_path / f"physical-authorization-template-{device.id}.json")
        path.write_text(json.dumps(template))
        path.chmod(0o600)

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            home_state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            lab_state = await (await client.get(
                f"/api/v1/ems/devices/{lab.id}/control")).json()
            assert home_state["device_id"] == "inverter_home"
            assert lab_state["device_id"] == "inverter_lab"
            assert lab_state["control_allowed"] is True
            assert lab_state["control_capabilities"]["transport"]["available"] is True
            assert set(lab_state["control_capabilities"]["available_commands"]) == {
                "operating_mode", "passive_schedule", "remote_power_block"}
            assert lab_state["control_capabilities"]["firmware_profile"][
                "command_profile_supported"] is True
            assert lab_state["control_capabilities"]["firmware_profile"][
                "physically_verified_commands"] == []
            assert home_state["control_capabilities"]["available_commands"]
            # ARI authorization creation writes only the ARI path and cannot
            # authorize Labor; Labor has its own explicit scope set.
            ari_auth = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/authorization",
                json={"operator": "op", "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert ari_auth["request_status"] == "success", ari_auth
            assert (tmp_path / "physical-command-authorization.json").exists()
            assert not (tmp_path /
                        "physical-command-authorization-inverter_lab.json").exists()
            # Even with ARI authorization present, Labor cannot reuse it.
            assert manager._physical_authorization_for(lab) == (None, None)
            lab_auth = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/authorization",
                json={"operator": "op", "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert lab_auth["request_status"] == "success", lab_auth
            assert {scope["kind"] for scope in
                    lab_auth["authorization"]["allowed_commands"]} == {
                "operating_mode", "passive_schedule", "remote_power_block"}
            assert lab_auth["state"]["physical_transmission"] is False
            assert lab_auth["authorization"]["device_id"] == "inverter_lab"
            assert lab_auth["authorization"]["firmware"] == "V112351"
            assert lab_auth["authorization"]["protocol_version"] == "01.08"
            lab_path = (tmp_path /
                        "physical-command-authorization-inverter_lab.json")
            assert lab_path.exists()
            # Start independent sessions on both inverters; each binds its own
            # device/firmware/protocol and remains isolated.
            home_session = await (await client.post(
                f"/api/v1/ems/devices/{home.id}/control/session",
                json={"operator": "op", "experiment_id": "ari"})).json()
            lab_session = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/session",
                json={"operator": "op", "experiment_id": "labor"})).json()
            assert home_session["request_status"] == "success", home_session
            assert lab_session["request_status"] == "success", lab_session
            assert home_session["session"]["device_id"] == "inverter_home"
            assert lab_session["session"]["device_id"] == "inverter_lab"
            assert home_session["session"]["audit_session_id"] != \
                lab_session["session"]["audit_session_id"]
            assert lab_session["session"]["firmware"] == "V112351"
            assert lab_session["session"]["protocol_version"] == "01.08"
            # ARI authorization still targets ARI and does not satisfy Labor.
            ari_auth_data = json.loads((tmp_path /
                "physical-command-authorization.json").read_text())
            lab_auth_data = json.loads(lab_path.read_text())
            assert ari_auth_data["device_id"] == "inverter_home"
            assert lab_auth_data["device_id"] == "inverter_lab"
            home_write, home_error = manager._physical_authorization_for(home)
            lab_write, lab_error = manager._physical_authorization_for(lab)
            assert home_error is None and home_write.device_id == "inverter_home"
            assert lab_error is None and lab_write.device_id == "inverter_lab"
            # End sessions (no physical differences were made).
            for device_id in (home.id, lab.id):
                ended = await (await client.post(
                    f"/api/v1/ems/devices/{device_id}/control/session/end",
                    json={})).json()
                assert ended["request_status"] == "success", ended
        finally:
            await client.close()
    asyncio.run(run())


def test_labor_authorization_supports_explicit_review_scopes_without_writes(tmp_path):
    from test_unbalanced_support_physical import _gateway_status_rules

    app, home, lab, production = _service(tmp_path)
    manager = app[RUNTIME].interactive_control
    token = tmp_path / "labor-command.token"
    token.write_text("synthetic-labor-command-token\n")
    token.chmod(0o600)
    template = tmp_path / "physical-authorization-template-inverter_lab.json"
    template.write_text(json.dumps({
        "device_id": lab.id, "firmware": "V112351",
        "protocol_version": "01.08",
        "gateway_channel": "inverter_2",
        "gateway_address": "127.0.0.1", "gateway_port": 18082,
        "expected_serial_path": "/dev/serial/by-id/usb-LAB-if00-port0",
        "command_token_file": str(token)}))
    template.chmod(0o600)
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{lab.id}/control")).json()
            caps = state["control_capabilities"]
            assert set(caps["available_commands"]) == {
                "operating_mode", "passive_schedule", "remote_power_block",
                "feed_in_limit", "remote_on_off"}
            assert state["remote_on_off_control"]["available"] is False
            assert state["remote_on_off_control"][
                "physical_commissioning_completed"] is True
            assert state["remote_on_off_control"][
                "physical_command_verified"] is False
            assert "without inherited ari physical evidence" in (
                state["remote_on_off_control"]["note"].lower())
            assert state["feed_in_limit_control"][
                "physical_command_verified"] is False
            setup = state["manual_research"]["authorization_setup"]
            assert setup["configured"] is True
            assert setup["feed_in_limit"]["available"] is True
            assert setup["remote_on_off"]["available"] is True
            created = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/authorization",
                json={"operator": "op", "feed_in_limit": True,
                      "remote_on_off": True, "operator_on_site": True,
                      "independent_shutdown_ready": True,
                      "explicit_write_authorization": True})).json()
            assert created["request_status"] == "success", created
            scopes = {scope["kind"] for scope in
                      created["authorization"]["allowed_commands"]}
            assert scopes == {
                "operating_mode", "passive_schedule", "remote_power_block",
                "feed_in_limit", "remote_on_off"}
            assert created["state"]["physical_transmission"] is False
            assert created["authorization"]["device_id"] == "inverter_lab"
            assert created["authorization"]["firmware"] == "V112351"
            assert created["authorization"]["protocol_version"] == "01.08"
            assert (tmp_path /
                    "physical-command-authorization-inverter_lab.json").exists()
            assert not (tmp_path / "physical-command-authorization.json").exists()
            lab_auth, error = manager._physical_authorization_for(lab)
            assert error is None and lab_auth.device_id == "inverter_lab"
            home_auth, home_error = manager._physical_authorization_for(home)
            assert home_auth is None and home_error is None
            # No physical write endpoint is invoked by authorization creation.
            ended = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/session",
                json={"operator": "op", "experiment_id": "labor-review"})).json()
            assert ended["request_status"] == "success", ended
            assert ended["session"]["device_id"] == "inverter_lab"
            end = await (await client.post(
                f"/api/v1/ems/devices/{lab.id}/control/session/end",
                json={"revoke_authorization": True})).json()
            assert end["request_status"] == "success", end
            assert not (tmp_path /
                        "physical-command-authorization-inverter_lab.json").exists()
        finally:
            await client.close()
    asyncio.run(run())


def test_device_specific_recovery_capture_and_restoration_authorization(tmp_path):
    snapshot = build_physical_snapshot_from_readback(
        {"energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
         "gdes_w": 0, "blo_w": 0, "bup_w": 0,
         "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}},
        device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")
    capture = {
        "contract": "ari_restoration_recovery_snapshot_v1",
        "session_id": "lab-session", "audit_session_id": "lab-audit",
        "device_id": "inverter_lab", "firmware": "V112351",
        "protocol_version": "01.08",
        "snapshot_integrity_sha256": snapshot["integrity_sha256"],
        "original_values": {"energy_storage_mode": 0, "gdes_w": 0,
                            "blo_w": 0, "bup_w": 0},
        "current_verified_values": {"energy_storage_mode": 3, "gdes_w": -22,
                                    "blo_w": 41, "bup_w": 209},
        "physical_snapshot": snapshot,
    }
    capture["capture_sha256"] = recovery._digest(capture)
    path = tmp_path / "captured.json"
    recovery._atomic_new(path, capture)
    loaded = recovery.load_capture(path)
    assert loaded["device_id"] == "inverter_lab"
    assert loaded["firmware"] == "V112351"
    token = tmp_path / "token"
    token.write_text("synthetic-token\n")
    token.chmod(0o600)
    template = tmp_path / "template.json"
    recovery._atomic_new(template, {
        "device_id": "inverter_lab", "firmware": "V112351",
        "protocol_version": "01.08",
        "gateway_address": "127.0.0.1", "gateway_port": 18082,
        "gateway_channel": "inverter_2",
        "expected_serial_path": "/dev/serial/by-id/usb-LAB-if00-port0",
        "command_token_file": str(token)})
    auth_path = tmp_path / "lab-restoration-auth.json"
    auth = recovery.prepare_authorization(
        loaded, template_path=template, authorization_path=auth_path,
        operator="owner", operator_on_site=True,
        independent_shutdown_ready=True, explicit_write_authorization=True)
    assert auth.device_id == "inverter_lab"
    assert auth.firmware == "V112351"
    assert auth.protocol_version == "01.08"
    assert auth.gateway_channel == "inverter_2"
    assert auth.purpose == "restore_only"
    with pytest.raises(PhysicalCommandError):
        load_physical_command_authorization(
            auth_path, expected_device_id="inverter_home")
    # Recovery API paths use the captured device, never a fixed ARI path.
    seen = []
    monkeypatch_api = lambda base, method, api_path, body=None: (
        seen.append(api_path) or {
            "session": {
                "session_id": "lab-session", "audit_session_id": "lab-audit",
                "snapshot_integrity_sha256": snapshot["integrity_sha256"],
                "original_values": loaded["original_values"]},
            "physical_write_authorized": False})
    original_api = recovery._api
    recovery._api = monkeypatch_api
    try:
        recovery._live_session("http://127.0.0.1:8788", loaded)
        assert seen[-1] == "/api/v1/ems/devices/inverter_lab/control"
    finally:
        recovery._api = original_api


def test_frontend_and_backend_expose_device_independent_contract():
    index = (ROOT / "src/ari_sofar/web/frontend/index.html").read_text()
    js = (ROOT / "src/ari_sofar/web/frontend/js/inverter-control.js").read_text()
    assert "ARI · manual" not in index
    assert "ARI · integrated operator panel" not in index
    assert "updateControlDeviceLabels" in js
    assert "controlCapabilityNote" in js
    assert "control_capabilities" in js


def test_operating_mode_preflight_rejects_cross_device_authorization(tmp_path):
    token = tmp_path / "command.token"
    token.write_text("synthetic-write-token\n")
    token.chmod(0o600)
    now = datetime.now(timezone.utc)
    auth_path = tmp_path / "ari-auth.json"
    auth_path.write_text(json.dumps({
        "authorization_id": "ari-auth", "operator": "op",
        "experiment_id": "ari",
        "device_id": "inverter_home", "firmware": "V120005",
        "protocol_version": "01.36", "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1", "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-ARI-if00-port0",
        "command_token_file": str(token),
        "issued_at": (now - timedelta(seconds=5)).isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
        "max_commands": 4, "max_session_duration_s": 120,
        "operator_on_site": True, "independent_shutdown_ready": True,
        "explicit_write_authorization": True, "function_code": 16,
        "allowed_register_address": 0x1110, "allowed_values": [0, 3],
    }))
    auth_path.chmod(0o600)
    auth = load_physical_command_authorization(auth_path)
    from types import SimpleNamespace
    frame = SimpleNamespace(
        measurements={}, metadata={}, device_id="inverter_lab",
        device_name="Labor", reference_time=now.isoformat(),
        validation=SimpleNamespace(identity_valid=False, errors=[]),
        usable_value=lambda *args, **kwargs: None,
        values={}, computed={}, raw={}, normalized={}, timing={})
    result = evaluate_operating_mode_preflight(
        frame=frame, evidence={}, device_id="inverter_lab",
        firmware="V112351", protocol_version="01.08",
        gateway_channel="inverter_2", authorization=auth,
        original_value=0, proposed_value=3,
        changes={"energy_storage_mode": {"original": 0, "proposed": 3}})
    assert "physical_authorization_identity_mismatch" in result["blocker_codes"]
    assert "physical_authorization_scope_mismatch" in result["blocker_codes"]
