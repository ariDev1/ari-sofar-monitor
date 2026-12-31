"""Focused synthetic verification for per-device verified settings transfer.

Both reviewed installations (ARI/inverter_home and Labor/inverter_lab) run
against isolated temporary databases, loopback controllers and loopback
status/configuration tokens. No production tunnel, gateway, storage port or
inverter is touched.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control.api import register_control_routes
from ari_sofar.control.ems_transfer import (
    build_transfer_candidate, resolve_transfer_capability,
)
from ari_sofar.control.interactive import InteractiveControlManager
from ari_sofar.devices import Device
from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerProxyError, EmsControllerViewConfig,
)
from ari_sofar.web.keys import RUNTIME

from test_ems_autonomous_execution import _controller
from test_ems_controller_viewer import _write_transfer_evidence

HOME_VALUES = {
    "mode": 3, "gdes_w": 10, "blo_w": 120, "bup_w": 380,
    "timeout_s": 0, "timeout_action": 0,
}
LAB_VALUES = {
    "mode": 3, "gdes_w": -40, "blo_w": 90, "bup_w": 360,
    "timeout_s": 0, "timeout_action": 0,
}
DEFAULT_VALUES = {
    "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
    "timeout_s": 0, "timeout_action": 0,
}


def _device(device_id: str, *, name: str, firmware: str,
            protocol: str, **overrides) -> Device:
    values = {
        "id": device_id, "name": name, "transport": "remote_rtu",
        "address": "127.0.0.1", "port": 18080,
        "gateway_channel": "inverter_1", "use_tls": False,
        "enabled": True, "model": "synthetic", "firmware": firmware,
        "protocol_version": protocol, "control_enabled": True,
        "control_commissioned_commands": (
            "operating_mode", "passive_schedule"),
    }
    values.update(overrides)
    return Device(**values)


def _evidence(values: dict, observed: datetime) -> dict:
    from ari_sofar.ems.simulator import encode_passive_setpoints

    words = encode_passive_setpoints(
        values["gdes_w"], values["blo_w"], values["bup_w"])
    return {"configuration_readback": {
        "energy_management_mode": {
            "value": values["mode"], "raw_words": [values["mode"]],
            "observed_at": observed.isoformat(),
            "kind": "diagnostics_energy_storage_mode"},
        "passive_manual_gdes": {
            "value": values["gdes_w"], "raw_words": words[0:2],
            "observed_at": observed.isoformat(),
            "kind": "diagnostics_passive_configuration"},
        "passive_battery_min": {
            "value": values["blo_w"], "raw_words": words[2:4],
            "observed_at": observed.isoformat(),
            "kind": "diagnostics_passive_configuration"},
        "passive_battery_max": {
            "value": values["bup_w"], "raw_words": words[4:6],
            "observed_at": observed.isoformat(),
            "kind": "diagnostics_passive_configuration"},
        "passive_timeout": {
            "value": values["timeout_s"], "raw_words": [values["timeout_s"]],
            "observed_at": observed.isoformat(),
            "kind": "diagnostics_passive_configuration"},
        "passive_timeout_action": {
            "value": values["timeout_action"],
            "raw_words": [values["timeout_action"]],
            "observed_at": observed.isoformat(),
            "kind": "diagnostics_passive_configuration"},
    }}


def _proxy(tmp_path, api_port: int, *, config_token: bool = True
           ) -> EmsControllerProxy:
    return EmsControllerProxy(EmsControllerViewConfig(
        enabled=True, address="127.0.0.1", port=api_port,
        status_token_file=str(tmp_path / "api.token"),
        config_token_file=(str(tmp_path / "configuration.token")
                           if config_token else None),
        use_tls=False, network_timeout_s=4.0))


def test_transfer_capability_is_resolved_per_reviewed_installation():
    home = _device("inverter_home", name="ARI synthetic",
                   firmware="V120005", protocol="01.36")
    lab = _device("inverter_lab", name="Labor synthetic",
                  firmware="V112351", protocol="01.08")
    for device in (home, lab):
        capability = resolve_transfer_capability(device)
        assert capability["ready"] is True, capability
        assert capability["blockers"] == []
        assert capability["device_id"] == device.id
        assert capability["required_commands"] == [
            "operating_mode", "passive_schedule"]
        assert capability["commands"]["operating_mode"]["firmware_supported"]
        assert capability["commands"]["passive_schedule"]["firmware_supported"]

    # Unknown identities and per-device configuration/firmware mismatches fail
    # closed; no installation inherits another installation's capability.
    unknown = replace(lab, id="inverter_other")
    assert "unsupported_transfer_device" in \
        resolve_transfer_capability(unknown)["blockers"]
    wrong_firmware = replace(lab, firmware="V120005", protocol_version="01.36")
    assert "device_identity_mismatch" in \
        resolve_transfer_capability(wrong_firmware)["blockers"]
    disabled = replace(lab, control_enabled=False)
    assert "device_control_disabled" in \
        resolve_transfer_capability(disabled)["blockers"]
    not_commissioned = replace(
        lab, control_commissioned_commands=("operating_mode",))
    assert "device_capability_not_commissioned_passive_schedule" in \
        resolve_transfer_capability(not_commissioned)["blockers"]

    now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    observed = now - timedelta(seconds=5)
    for device_id, values in (("inverter_home", HOME_VALUES),
                              ("inverter_lab", LAB_VALUES)):
        candidate = build_transfer_candidate(
            _evidence(values, observed), device_id=device_id, now=now)
        assert candidate["ready"] is True, candidate
        assert candidate["values"] == values
        assert candidate["capability"]["device_id"] == device_id
        assert candidate["capability"]["ready"] is True

    blocked = build_transfer_candidate(
        _evidence(LAB_VALUES, observed), device_id="inverter_lab", now=now,
        capability=resolve_transfer_capability(disabled))
    assert blocked["ready"] is False
    assert "device_control_disabled" in blocked["blockers"]


def test_labor_and_ari_transfer_are_strictly_device_isolated(tmp_path):
    home_dir = tmp_path / "home"
    lab_dir = tmp_path / "lab"
    home_controller, _, _, _ = _controller(
        home_dir, api_enabled=True, device_id="inverter_home",
        firmware="V120005", protocol_version="01.36")
    lab_controller, _, _, _ = _controller(
        lab_dir, api_enabled=True, device_id="inverter_lab",
        firmware="V112351", protocol_version="01.08")
    home_api = StatusApi(home_controller.config.api, home_controller).start()
    lab_api = StatusApi(lab_controller.config.api, lab_controller).start()
    home_proxy = _proxy(home_dir, home_api.port)
    lab_proxy = _proxy(lab_dir, lab_api.port)
    try:
        db_path = tmp_path / "viewer.sqlite"
        base_time = datetime.now(timezone.utc) - timedelta(seconds=5)
        _write_transfer_evidence(
            db_path, observed=base_time, values=HOME_VALUES,
            snapshot_id="home-evidence-1", device_id="inverter_home")
        _write_transfer_evidence(
            db_path, observed=base_time, values=LAB_VALUES,
            snapshot_id="lab-evidence-1", device_id="inverter_lab")
        home_device = _device(
            "inverter_home", name="ARI synthetic",
            firmware="V120005", protocol="01.36")
        lab_device = _device(
            "inverter_lab", name="Labor synthetic",
            firmware="V112351", protocol="01.08")
        manager = InteractiveControlManager(type(
            "Runtime", (), {
                "queries": type("Queries", (), {"path": str(db_path)})(),
            })())
        lab_session_before = {
            "session_id": "lab-manual-session-1",
            "status": "active_preparation_only",
            "original": {"energy_storage_mode": 3, "gdes_w": 0,
                         "blo_w": 100, "bup_w": 400},
            "current_verified": {"energy_storage_mode": 3, "gdes_w": -40,
                                 "blo_w": 90, "bup_w": 360},
            "restoration_plan": {"steps": [{"kind": "passive_schedule"}]},
            "uncertain_physical_writes": [],
        }
        manager._sessions["inverter_lab"] = copy.deepcopy(lab_session_before)
        runtime = type("Runtime", (), {
            "settings": type("Settings", (), {
                "devices": (home_device, lab_device)})(),
            "queries": type("Queries", (), {"path": str(db_path)})(),
            "interactive_control": manager,
            "ems_controller_proxy": home_proxy,
            "ems_controller_proxies": {"inverter_lab": lab_proxy},
        })()
        app = web.Application()
        app[RUNTIME] = runtime
        register_control_routes(app)

        async def scenario():
            async with TestClient(TestServer(app)) as client:
                lab_preview_response = await client.get(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer")
                assert lab_preview_response.status == 200
                lab_preview = await lab_preview_response.json()
                assert lab_preview["ready"] is True, lab_preview
                assert lab_preview["device_id"] == "inverter_lab"
                assert lab_preview["ems"]["device_id"] == "inverter_lab"
                assert lab_preview["ems"]["device_match"] is True
                assert lab_preview["ems"][
                    "configuration_authorization_available"] is True
                assert lab_preview["existing_profile"] == DEFAULT_VALUES
                assert lab_preview["proposed_profile"] == LAB_VALUES
                assert home_controller.configuration_payload()[
                    "desired"] == DEFAULT_VALUES
                assert lab_controller.configuration_payload()[
                    "desired"] == DEFAULT_VALUES

                lab_confirm_response = await client.post(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer",
                    json={"confirm": True,
                          "digest": lab_preview["candidate"]["digest"]})
                assert lab_confirm_response.status == 200
                lab_result = await lab_confirm_response.json()
                assert lab_result["transferred"] is True
                assert lab_result["changed"] is True
                assert lab_result["configuration"]["device_id"] == (
                    "inverter_lab")
                assert lab_result["readback"]["verified"] is True
                assert lab_result["previous_profile"]["desired"] == (
                    DEFAULT_VALUES)
                assert lab_result["restoration_obligations_unchanged"] is True
                assert lab_controller.configuration_payload()["desired"] == (
                    LAB_VALUES)
                # ARI's stored profile and events must remain untouched.
                assert home_controller.configuration_payload()["desired"] == (
                    DEFAULT_VALUES)
                assert not [
                    event for event in home_controller.events(limit=100)[
                        "events"]
                    if event["event"] == "ems_profile_transferred"]

                home_preview_response = await client.get(
                    "/api/v1/ems/devices/inverter_home/control/ems-transfer")
                assert home_preview_response.status == 200
                home_preview = await home_preview_response.json()
                assert home_preview["ready"] is True, home_preview
                assert home_preview["device_id"] == "inverter_home"
                assert home_preview["ems"]["device_id"] == "inverter_home"
                assert home_preview["existing_profile"] == DEFAULT_VALUES
                assert home_preview["proposed_profile"] == HOME_VALUES
                home_confirm_response = await client.post(
                    "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                    json={"confirm": True,
                          "digest": home_preview["candidate"]["digest"]})
                assert home_confirm_response.status == 200
                home_result = await home_confirm_response.json()
                assert home_result["transferred"] is True
                assert home_result["configuration"]["device_id"] == (
                    "inverter_home")
                assert home_controller.configuration_payload()["desired"] == (
                    HOME_VALUES)
                # Labor's newly stored profile must not be overwritten by ARI.
                assert lab_controller.configuration_payload()["desired"] == (
                    LAB_VALUES)
            assert manager._sessions["inverter_lab"] == lab_session_before

        asyncio.run(scenario())
        # Controller-level isolation: a cross-device payload is rejected.
        lab_before = lab_controller.configuration_payload()["desired"]
        try:
            lab_proxy.transfer_verified_profile({
                "contract": "ems_transfer_candidate_v1",
                "device_id": "inverter_home", "profile": "fixed_passive",
                "desired": HOME_VALUES,
                "evidence": {
                    key: {"observed_at": "2026-12-31T12:00:00+00:00",
                          "raw_words": [3] if key == "mode" else [0, 0]}
                    for key in ("mode", "gdes_w", "blo_w", "bup_w",
                                "timeout_s", "timeout_action")},
                "digest": "a" * 64,
                "source": "persisted_verified_fc03_readback",
            })
            raise AssertionError("cross-device transfer was accepted")
        except EmsControllerProxyError:
            pass
        assert lab_controller.configuration_payload()["desired"] == lab_before
    finally:
        for api in (home_api, lab_api):
            try:
                api.stop()
            except Exception:
                pass
        home_controller.close()
        lab_controller.close()


def test_cross_wired_or_unauthorized_labor_controller_fails_closed(tmp_path):
    home_dir = tmp_path / "home"
    lab_dir = tmp_path / "lab"
    home_controller, _, _, _ = _controller(
        home_dir, api_enabled=True, device_id="inverter_home",
        firmware="V120005", protocol_version="01.36")
    lab_controller, _, _, _ = _controller(
        lab_dir, api_enabled=True, device_id="inverter_lab",
        firmware="V112351", protocol_version="01.08")
    home_api = StatusApi(home_controller.config.api, home_controller).start()
    lab_api = StatusApi(lab_controller.config.api, lab_controller).start()
    home_proxy = _proxy(home_dir, home_api.port)
    lab_proxy = _proxy(lab_dir, lab_api.port)
    lab_no_config_token = _proxy(lab_dir, lab_api.port, config_token=False)
    try:
        db_path = tmp_path / "viewer.sqlite"
        base_time = datetime.now(timezone.utc) - timedelta(seconds=5)
        _write_transfer_evidence(
            db_path, observed=base_time, values=LAB_VALUES,
            snapshot_id="lab-evidence-2", device_id="inverter_lab")
        home_device = _device(
            "inverter_home", name="ARI synthetic",
            firmware="V120005", protocol="01.36")
        lab_device = _device(
            "inverter_lab", name="Labor synthetic",
            firmware="V112351", protocol="01.08")
        manager = InteractiveControlManager(type(
            "Runtime", (), {
                "queries": type("Queries", (), {"path": str(db_path)})(),
            })())
        runtime = type("Runtime", (), {
            "settings": type("Settings", (), {
                "devices": (home_device, lab_device)})(),
            "queries": type("Queries", (), {"path": str(db_path)})(),
            "interactive_control": manager,
            "ems_controller_proxy": home_proxy,
            # Deliberately route Labor to the ARI controller.
            "ems_controller_proxies": {"inverter_lab": home_proxy},
        })()
        app = web.Application()
        app[RUNTIME] = runtime
        register_control_routes(app)

        async def scenario():
            async with TestClient(TestServer(app)) as client:
                preview_response = await client.get(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer")
                assert preview_response.status == 200
                preview = await preview_response.json()
                assert preview["ready"] is False
                assert "ems_controller_device_mismatch" in preview["blockers"]
                assert preview["ems"]["device_match"] is False
                confirm_response = await client.post(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer",
                    json={"confirm": True,
                          "digest": preview["candidate"]["digest"]})
                assert confirm_response.status == 503
                assert (await confirm_response.json())["transferred"] is False
                assert home_controller.configuration_payload()["desired"] == (
                    DEFAULT_VALUES)
                assert lab_controller.configuration_payload()["desired"] == (
                    DEFAULT_VALUES)

                runtime.ems_controller_proxies["inverter_lab"] = (
                    lab_no_config_token)
                unauthorized_response = await client.get(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer")
                assert unauthorized_response.status == 200
                unauthorized = await unauthorized_response.json()
                assert unauthorized["ready"] is False
                assert "ems_controller_configuration_auth_unavailable" in (
                    unauthorized["blockers"])
                confirm_unauthorized = await client.post(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer",
                    json={"confirm": True,
                          "digest": unauthorized["candidate"]["digest"]})
                assert confirm_unauthorized.status == 503
                assert (await confirm_unauthorized.json())[
                    "transferred"] is False

                runtime.ems_controller_proxies["inverter_lab"] = lab_proxy
                runtime.settings = type("Settings", (), {
                    "devices": (home_device, replace(
                        lab_device, control_enabled=False))})()
                disabled_response = await client.get(
                    "/api/v1/ems/devices/inverter_lab/control/ems-transfer")
                assert disabled_response.status == 200
                disabled = await disabled_response.json()
                assert disabled["ready"] is False
                assert "device_control_disabled" in disabled["blockers"]
                assert lab_controller.configuration_payload()["desired"] == (
                    DEFAULT_VALUES)

        asyncio.run(scenario())
    finally:
        for api in (home_api, lab_api):
            try:
                api.stop()
            except Exception:
                pass
        home_controller.close()
        lab_controller.close()
