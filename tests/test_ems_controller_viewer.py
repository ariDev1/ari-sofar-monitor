"""Focused synthetic tests for Phase 4A EMS Controller Viewer integration.

No production tunnel, controller service or inverter is touched.  Controller,
snapshot owner and Viewer proxy use isolated loopback endpoints and temporary
owner-only token files.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import urllib.error
import urllib.request

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web

from ari_sofar.control.interactive import InteractiveControlManager
from ari_sofar.control.capabilities import resolve_control_capabilities
from ari_sofar.ems_controller.api import StatusApi
from ari_sofar.ems_controller.config import ApiConfig, load_controller_config
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.snapshot_client import SnapshotReadClient
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerProxyError, load_ems_controller_view_config,
    register_ems_controller_routes,
)
from ari_sofar.web.keys import RUNTIME

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, _FakeSnapshotClient, _owner,
    _write_controller_config, _write_local_config,
)
from ari_sofar.local_acquisition.config import load_local_acquisition_config
from ari_sofar.ems_controller.desired import DesiredConfigStore


def _write_api_tokens(tmp_path: Path):
    status = tmp_path / "api.token"
    status.write_text("status-token")
    status.chmod(0o600)
    config = tmp_path / "configuration.token"
    config.write_text("configuration-token")
    config.chmod(0o600)
    return status, config


def _controller_with_snapshot(tmp_path: Path):
    owner_clock = FakeClock()
    owner_transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, owner_transport, owner_clock)
    owner.run_cycle()
    controller_config_path = _write_controller_config(
        tmp_path, snapshot_port=28082)
    status_token, config_token = _write_api_tokens(tmp_path)
    # Add separate configuration endpoint authentication to controller config.
    text = controller_config_path.read_text()
    text = text.replace(
        'token_file = "' + str(tmp_path / "controller-api.token") + '"',
        f'token_file = "{status_token}"\n'
        f'configuration_token_file = "{config_token}"')
    controller_config_path.write_text(text)
    config = load_controller_config(controller_config_path)
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=_OwnerSnapshotClient(owner),
        clock=owner_clock.monotonic, wall_clock=owner_clock.wall)
    controller = ShadowController(
        config, client=snapshot_adapter,
        clock=owner_clock.monotonic, wall_clock=owner_clock.wall)
    return controller, owner, owner_clock, owner_transport, status_token, config_token


class _OwnerSnapshotClient:
    def __init__(self, owner):
        self.owner = owner

    def fetch_snapshot(self):
        return self.owner.snapshot()

    def request_read(self, *args, **kwargs):
        raise AssertionError("controller must not request on-demand reads")

    def close(self):
        pass


def _http_json(url, *, method="GET", token=None, payload=None):
    req = urllib.request.Request(url, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, data=data, method=method,
                headers=dict(req.header_items())), timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_controller_configuration_endpoint_separate_auth_persistence_shadow_only(
        tmp_path):
    controller, owner, clock, transport, status_token, config_token = \
        _controller_with_snapshot(tmp_path)
    controller.run_cycle()
    initial_calls = len(transport.calls)
    api = StatusApi(controller.config.api, controller).start()
    base = f"http://127.0.0.1:{api.port}"
    try:
        # Status token can read configuration but cannot edit it.
        status, payload = _http_json(base + "/v1/configuration",
                                     token=status_token.read_text())
        assert status == 200
        assert payload["desired"] == {"mode": 3, "gdes_w": 0, "blo_w": 100,
                                      "bup_w": 400, "timeout_s": 0,
                                      "timeout_action": 0}
        assert payload["editable_fields"] == ["gdes_w", "blo_w", "bup_w"]
        assert payload["shadow_reference_only"] is True
        assert payload["physical_write_capability"] is False
        new_values = {"mode": 3, "gdes_w": -100, "blo_w": 50, "bup_w": 300,
                      "timeout_s": 0, "timeout_action": 0}
        status, payload = _http_json(
            base + "/v1/configuration", method="PUT",
            token=status_token.read_text(), payload=new_values)
        assert status == 401
        assert payload["error"] == "configuration_authentication_required"

        # Separate configuration token updates persistent shadow reference.
        status, payload = _http_json(
            base + "/v1/configuration", method="PUT",
            token=config_token.read_text(), payload=new_values)
        assert status == 200
        assert payload["desired"] == new_values
        assert payload["readback"]["verified"] is True
        assert payload["physical_write_capability"] is False
        desired_file = Path(controller.config.state_dir) / "desired.json"
        assert desired_file.is_file()
        assert stat.S_IMODE(desired_file.stat().st_mode) == 0o600
        stored = json.loads(desired_file.read_text())
        assert stored["desired"] == new_values
        assert stored["shadow_reference_only"] is True
        assert stored["physical_write_capability"] is False
        assert len(transport.calls) == initial_calls  # no gateway access/write
        events = [event["event"] for event in
                  controller.events(limit=50)["events"]]
        assert "desired_configuration_updated" in events
        # Current inverter values are unchanged; comparison uses new reference.
        report = controller.run_cycle()
        assert report["configuration"]["status"] == "differs"
        assert report["configuration"]["desired"] == new_values
        assert report["configuration"]["actual"]["mode"] == 3
        assert len(transport.calls) == initial_calls

        # Invalid edits are rejected and do not alter persisted configuration.
        for invalid in (
                {**new_values, "mode": 4},
                {**new_values, "blo_w": 500},
                {**new_values, "blo_w": 350, "bup_w": 300},
                {**new_values, "gdes_w": 1.5},
                {**new_values, "write": True}):
            status, payload = _http_json(
                base + "/v1/configuration", method="PUT",
                token=config_token.read_text(), payload=invalid)
            assert status == 400
            assert payload["error"] == "configuration_rejected"
        assert json.loads(desired_file.read_text())["desired"] == new_values
    finally:
        api.stop()
        controller.close()
        owner.close()

    # Restart with same state dir restores persisted desired reference.
    restarted_config = load_controller_config(
        _write_controller_config(tmp_path, snapshot_port=28082))
    restarted_config = type(restarted_config)(
        **{**restarted_config.__dict__, "api": controller.config.api})
    restarted = ShadowController(
        restarted_config, client=SnapshotReadClient(
            restarted_config.snapshot, client=_OwnerSnapshotClient(owner)))
    try:
        assert restarted.configuration_payload()["desired"] == new_values
    finally:
        restarted.close()


def test_viewer_proxy_status_events_configuration_and_separate_auth(tmp_path):
    controller, owner, clock, owner_transport, status_token, config_token = \
        _controller_with_snapshot(tmp_path)
    controller.run_cycle()
    api = StatusApi(controller.config.api, controller).start()
    config_path = tmp_path / "monitor.toml"
    config_path.write_text(f'''database = "{tmp_path / 'db.sqlite'}"
[ems_controller]
enabled = true
address = "127.0.0.1"
port = {api.port}
status_token_file = "{status_token}"
config_token_file = "{config_token}"
use_tls = false
network_timeout_s = 4.0
''')
    proxy = EmsControllerProxy.from_config_path(config_path)
    try:
        status = proxy.status_payload(events_limit=10)
        assert status["configured"] is True
        assert status["online"] is True
        assert status["service_status"] == "online"
        assert status["controller"]["overall_status"] == "matches"
        assert status["events"]
        assert status["physical_write_capability"] is False
        config = proxy.configuration_payload()
        assert config["online"] is True
        assert config["configuration"]["desired"]["blo_w"] == 100
        # Wrong configuration token fails at the separate endpoint auth.
        wrong = tmp_path / "wrong.token"
        wrong.write_text("wrong-token")
        wrong.chmod(0o600)
        bad_config = tmp_path / "bad.toml"
        bad_config.write_text(config_path.read_text().replace(
            str(config_token), str(wrong)))
        bad_proxy = EmsControllerProxy.from_config_path(bad_config)
        with pytest.raises(EmsControllerProxyError) as exc_info:
            bad_proxy.update_configuration({
                "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                "timeout_s": 0, "timeout_action": 0})
        assert exc_info.value.category == "authentication_error"
        # Valid update changes only shadow reference and returns readback.
        update = proxy.update_configuration({
            "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 300,
            "timeout_s": 0, "timeout_action": 0})
        assert update["updated"] is True
        assert update["readback"]["verified"] is True
        assert update["configuration"]["desired"]["bup_w"] == 300
        assert controller.configuration_payload()["desired"]["bup_w"] == 300
        # Invalid proxy-side validation is rejected before network request.
        with pytest.raises(EmsControllerProxyError) as exc_info:
            proxy.update_configuration({
                "mode": 3, "gdes_w": 0, "blo_w": 500, "bup_w": 400,
                "timeout_s": 0, "timeout_action": 0})
        assert exc_info.value.category == "configuration_rejected"
        # Controller offline becomes explicit offline state, never exception.
        api.stop()
        offline = proxy.status_payload()
        assert offline["configured"] is True
        assert offline["online"] is False
        assert offline["service_status"] == "offline"
        assert offline["controller"] is None
        assert offline["error"]["category"] in (
            "controller_unavailable", "timeout")
    finally:
        try:
            api.stop()
        except Exception:
            pass
        controller.close()
        owner.close()


def test_viewer_proxy_http_routes_and_disabled_state(tmp_path):
    controller, owner, clock, owner_transport, status_token, config_token = \
        _controller_with_snapshot(tmp_path)
    controller.run_cycle()
    api = StatusApi(controller.config.api, controller).start()
    config_path = tmp_path / "monitor.toml"
    config_path.write_text(f'''[ems_controller]
enabled = true
address = "127.0.0.1"
port = {api.port}
status_token_file = "{status_token}"
config_token_file = "{config_token}"
use_tls = false
''')
    proxy = EmsControllerProxy.from_config_path(config_path)
    runtime = type("Runtime", (), {"ems_controller_proxy": proxy})()
    app = web.Application()
    app[RUNTIME] = runtime
    register_ems_controller_routes(app)

    import asyncio
    async def run():
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/v1/ems-controller/status")
            assert response.status == 200
            data = await response.json()
            assert data["online"] is True
            assert data["controller"]["overall_status"] == "matches"
            response = await client.get("/api/v1/ems-controller/events?limit=5")
            assert response.status == 200
            assert (await response.json())["events"]
            response = await client.get("/api/v1/ems-controller/configuration")
            assert response.status == 200
            data = await response.json()
            assert data["configuration"]["desired"]["mode"] == 3
            response = await client.put(
                "/api/v1/ems-controller/configuration",
                json={"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 0,
                      "timeout_s": 0, "timeout_action": 0})
            assert response.status == 400
            response = await client.put(
                "/api/v1/ems-controller/configuration",
                json={"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 300,
                      "timeout_s": 0, "timeout_action": 0})
            assert response.status == 200
            data = await response.json()
            assert data["updated"] is True
            assert data["configuration"]["desired"]["bup_w"] == 300

            # Disabled proxy state is explicit and offers no writes.
            disabled = EmsControllerProxy.from_config_path(
                tmp_path / "no-config.toml")
            runtime.ems_controller_proxy = disabled
            response = await client.get("/api/v1/ems-controller/status")
            assert response.status == 200
            data = await response.json()
            assert data["configured"] is False
            assert data["online"] is False
            assert data["service_status"] == "disabled"
            response = await client.put(
                "/api/v1/ems-controller/configuration",
                json={"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 300,
                      "timeout_s": 0, "timeout_action": 0})
            assert response.status == 503

    try:
        asyncio.run(run())
    finally:
        api.stop()
        controller.close()
        owner.close()


def test_viewer_config_validation_and_frontend_panel_static_contract(tmp_path):
    token = tmp_path / "token"
    token.write_text("x")
    token.chmod(0o600)
    bad = tmp_path / "bad.toml"
    bad.write_text('[ems_controller]\nenabled=true\naddress="192.0.2.1"\nport=18090\n'
                   f' status_token_file="{token}"\n')
    with pytest.raises(ValueError):
        load_ems_controller_view_config(bad)
    disabled = load_ems_controller_view_config(None)
    assert disabled.enabled is False

    html = (Path(__file__).parents[1] /
            "src/ari_sofar/web/frontend/index.html").read_text()
    js = (Path(__file__).parents[1] /
          "src/ari_sofar/web/frontend/js/ems-controller.js").read_text()
    css = (Path(__file__).parents[1] /
           "src/ari_sofar/web/frontend/css/ems-controller.css").read_text()
    assert 'id="ems-controller-open"' in html
    assert 'id="ems-controller-panel"' in html
    assert 'ems-controller.css' in html
    assert 'setupEmsController' in js
    for token_text in ("Battery", "Protection", "Recent controller events",
                       "Save desired reference", "Local acquisition"):
        assert token_text in js
    # Theme consistency: panel styling uses shared theme tokens, not fixed colors.
    assert "var(--surface)" in css and "var(--warning)" in css
    assert "#" not in css


def test_manual_control_separate_and_shared_snapshot_transport_limitation():
    from dataclasses import replace
    from ari_sofar.devices import get_device, load_settings
    from pathlib import Path
    root = Path(__file__).parents[1]
    base = get_device(load_settings(root / "config.example.toml"),
                      "inverter_home")
    device = replace(
        base, id="inverter_home", transport="shared_snapshot",
        address="127.0.0.1", port=18082, use_tls=False,
        token_file="/tmp/synthetic-snapshot-token", enabled=True,
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        control_enabled=True)
    caps = resolve_control_capabilities(device, None)
    # Manual Inverter Control remains its own workspace/path; shared_snapshot
    # is not a physical write transport, so direct rollback/handover is required.
    assert caps["transport"]["available"] is False
    assert caps["transport"].get("reason") == "no_active_control_transport"
    assert any("remote_rtu" in item for item in
               caps["transport"].get("requirements") or [])
