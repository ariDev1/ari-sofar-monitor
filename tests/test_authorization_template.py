"""Targeted workstation-local authorization template discovery/setup tests."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.command.authorization_template import (
    AUTHORIZATION_TEMPLATE_DIR_ENV,
    authorization_template_candidates,
    default_authorization_template_path,
    provision_authorization_template,
)
from ari_sofar.command.unbalanced_support import PhysicalCommandError
from ari_sofar.web.keys import RUNTIME

from test_multidevice_control import _service

ROOT = Path(__file__).parents[1]
_spec = importlib.util.spec_from_file_location(
    "provision_authorization_template",
    ROOT / "tools/provision_authorization_template.py")
_provision_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_provision_module)
provision_main = _provision_module.main


def _token(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("synthetic-command-token\n")
    path.chmod(0o600)
    return path


def _template(device, *, token: Path, **overrides):
    return {
        "device_id": device.id,
        "firmware": device.firmware,
        "protocol_version": device.protocol_version,
        "gateway_channel": device.gateway_channel,
        "gateway_address": "127.0.0.1",
        "gateway_port": device.port,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-if00-port0",
        "command_token_file": str(token),
        **overrides,
    }


def _write_template(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    path.chmod(0o600)
    return path


def test_workstation_template_candidates_default_override_and_legacy(
        tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ARI_SOFAR_PHYSICAL_AUTHORIZATION", raising=False)
    monkeypatch.delenv(AUTHORIZATION_TEMPLATE_DIR_ENV, raising=False)
    base = tmp_path / "home/.config/ari-sofar-monitor"
    assert authorization_template_candidates("inverter_home") == (
        base / "physical-authorization-template-inverter_home.json",
        base / "physical-authorization-template.json",
    )
    assert authorization_template_candidates("inverter_lab") == (
        base / "physical-authorization-template-inverter_lab.json",
    )
    assert authorization_template_candidates("my lab/2") == (
        base / "physical-authorization-template-my_lab_2.json",
    )
    monkeypatch.setenv(AUTHORIZATION_TEMPLATE_DIR_ENV, str(tmp_path / "w"))
    assert default_authorization_template_path("inverter_home") == (
        tmp_path / "w/physical-authorization-template-inverter_home.json")
    assert authorization_template_candidates(
        "inverter_lab", template_dir=tmp_path / "explicit") == (
        tmp_path / "explicit/physical-authorization-template-inverter_lab.json",)


def test_workstation_missing_template_reports_device_and_expected_paths(
        tmp_path, monkeypatch):
    app, home, lab, production = _service(tmp_path)
    manager = app[RUNTIME].interactive_control
    template_dir = tmp_path / "workstation-config"
    monkeypatch.setenv(AUTHORIZATION_TEMPLATE_DIR_ENV, str(template_dir))
    token = _token(tmp_path / "command.token")
    _write_template(
        default_authorization_template_path("inverter_lab",
                                            template_dir=template_dir),
        _template(lab, token=token))

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            home_state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = home_state["manual_research"]["authorization_setup"]
            assert setup["configured"] is False
            assert "not configured on this workstation" in setup["error"]
            assert home.id in setup["error"]
            assert "physical-authorization-template-inverter_home.json" in (
                setup["error"])
            assert "physical-authorization-template.json" in setup["error"]
            assert "do not copy an active authorization" in setup["error"]
            info = setup["authorization_template"]
            assert info["workstation_local"] is True
            assert info["selected_device_id"] == home.id
            assert info["configured"] is False
            assert info["expected_paths"] == [
                str(template_dir /
                    "physical-authorization-template-inverter_home.json"),
                str(template_dir / "physical-authorization-template.json"),
            ]
            # The Labor template on the same workstation does not authorize
            # the selected ARI inverter.
            lab_state = await (await client.get(
                f"/api/v1/ems/devices/{lab.id}/control")).json()
            lab_setup = lab_state["manual_research"]["authorization_setup"]
            assert lab_setup["configured"] is True
            assert lab_setup["authorization_template"]["configured_path"] == (
                str(template_dir /
                    "physical-authorization-template-inverter_lab.json"))
        finally:
            await client.close()
    asyncio.run(run())


def test_ari_canonical_and_legacy_templates_and_conflict_fail_closed(
        tmp_path, monkeypatch):
    app, home, _lab, _production = _service(tmp_path)
    manager = app[RUNTIME].interactive_control
    template_dir = tmp_path / "workstation-config"
    monkeypatch.setenv(AUTHORIZATION_TEMPLATE_DIR_ENV, str(template_dir))
    token = _token(tmp_path / "command.token")
    canonical = _write_template(
        template_dir / "physical-authorization-template-inverter_home.json",
        _template(home, token=token))
    legacy = template_dir / "physical-authorization-template.json"

    async def run():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["configured"] is True
            assert setup["authorization_template"]["configured_path"] == str(canonical)
            # Legacy unsuffixed ARI filename remains supported when canonical
            # does not exist.
            canonical.unlink()
            _write_template(legacy, _template(home, token=token))
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["configured"] is True
            assert setup["authorization_template"]["configured_path"] == str(legacy)
            # Identical duplicate is accepted; conflicting duplicate fails closed.
            _write_template(canonical, _template(home, token=token))
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            assert state["manual_research"]["authorization_setup"]["configured"] is True
            _write_template(canonical, _template(home, token=token, gateway_port=18081))
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["configured"] is False
            assert "Conflicting physical authorization templates" in setup["error"]
            assert home.id in setup["error"]
            # Token file permissions/availability are also validated before the
            # dialog reports the workspace ready.
            canonical.unlink()
            _write_template(legacy, _template(home, token=token))
            token.chmod(0o644)
            state = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/control")).json()
            setup = state["manual_research"]["authorization_setup"]
            assert setup["configured"] is False
            assert "permissions" in setup["error"]
        finally:
            await client.close()
    asyncio.run(run())


def test_provision_template_is_device_specific_owner_only_and_not_authorization(
        tmp_path, capsys):
    app, home, _lab, _production = _service(tmp_path)
    token = _token(tmp_path / "credentials/command.token")
    template_dir = tmp_path / "templates"
    payload = _template(home, token=token)
    result = provision_authorization_template(
        payload, device=home, device_id=home.id,
        template_dir=template_dir)
    target = Path(result["template_path"])
    assert target == template_dir / (
        "physical-authorization-template-inverter_home.json")
    assert target.stat().st_mode & 0o077 == 0
    assert result["active_authorization_created"] is False
    assert result["physical_transmission"] is False
    stored = json.loads(target.read_text())
    assert stored["device_id"] == home.id
    assert stored["command_token_file"] == str(token)
    assert "synthetic-command-token" not in target.read_text()
    assert not list(template_dir.glob("physical-command-authorization*.json"))
    with pytest.raises(PhysicalCommandError, match="already exists"):
        provision_authorization_template(
            payload, device=home, device_id=home.id,
            template_dir=template_dir)
    replaced = provision_authorization_template(
        {**payload, "gateway_port": 18082}, device=home, device_id=home.id,
        template_dir=template_dir, replace=True)
    assert Path(replaced["template_path"]).stat().st_mode & 0o077 == 0
    assert json.loads(target.read_text())["gateway_port"] == 18082
    with pytest.raises(PhysicalCommandError, match="does not match"):
        provision_authorization_template(
            {**payload, "device_id": "inverter_lab"},
            device=home, device_id="inverter_lab", template_dir=template_dir)
    # CLI dry-run validates and prints no credential content.
    cli_dir = tmp_path / "cli-templates"
    assert provision_main([
        "--device", home.id,
        "--gateway-channel", str(home.gateway_channel),
        "--gateway-address", "127.0.0.1",
        "--gateway-port", str(home.port),
        "--expected-serial-path", "/dev/serial/by-id/usb-TEST-if00-port0",
        "--command-token-file", str(token),
        "--config", str(tmp_path / "monitor.toml"),
        "--template-dir", str(cli_dir),
    ]) == 2  # config file intentionally absent; refuse before writing
    assert not cli_dir.exists()
    assert provision_main([
        "--device", home.id,
        "--gateway-channel", str(home.gateway_channel),
        "--gateway-address", "127.0.0.1",
        "--gateway-port", str(home.port),
        "--expected-serial-path", "/dev/serial/by-id/usb-TEST-if00-port0",
        "--command-token-file", str(token),
        "--template-dir", str(cli_dir),
    ]) == 0
    out = capsys.readouterr().out
    assert "synthetic-command-token" not in out
    assert not list(cli_dir.glob("physical-command-authorization*.json"))
    assert not (cli_dir /
                "physical-authorization-template-inverter_home.json").exists()
    assert provision_main([
        "--device", home.id,
        "--gateway-channel", str(home.gateway_channel),
        "--gateway-address", "127.0.0.1",
        "--gateway-port", str(home.port),
        "--expected-serial-path", "/dev/serial/by-id/usb-TEST-if00-port0",
        "--command-token-file", str(token),
        "--template-dir", str(cli_dir),
        "--write",
    ]) == 0
    assert (cli_dir /
            "physical-authorization-template-inverter_home.json").stat().st_mode & 0o077 == 0
