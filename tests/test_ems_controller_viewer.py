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
    from dataclasses import replace as _dc_replace
    config = _dc_replace(config, api=_dc_replace(config.api, port=0))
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


def test_viewer_proxy_distinguishes_transient_and_persistent_timeouts(tmp_path):
    from ari_sofar.web.ems_controller import EmsControllerViewConfig

    class Clock:
        def __init__(self):
            self.now = 0.0

        def __call__(self):
            return self.now

    class SequenceClient:
        def __init__(self, sequence):
            self.sequence = list(sequence)
            self.calls = 0

        def request(self, method, path, *, token_file=None, payload=None):
            item = self.sequence[min(self.calls, len(self.sequence) - 1)]
            self.calls += 1
            if isinstance(item, Exception):
                raise item
            return item

    status_token = tmp_path / "status.token"
    status_token.write_text("status-token")
    status_token.chmod(0o600)
    config = EmsControllerViewConfig(
        enabled=True, status_token_file=str(status_token),
        config_token_file=None)
    status = {
        "overall_status": "matches",
        "execution": {
            "current_status": {
                "state": "active_regulation",
                "state_label": "Active regulation",
                "tone": "good",
            },
            "ownership": {"held": True, "mode": "autonomous_control",
                          "owner_id": "ems-autonomous:inverter_home:2"},
        },
    }
    events = {"events": [{"sequence": 1, "event": "active"}], "count": 1}
    timeout = EmsControllerProxyError(
        "EMS controller request timeout: timed out", category="timeout")
    clock = Clock()
    client = SequenceClient([
        status, events,
        timeout,
        timeout,
        timeout,
        status, events,
    ])
    proxy = EmsControllerProxy(config, client=client, clock=clock)
    online = proxy.status_payload()
    assert online["online"] is True
    assert online["service_status"] == "online"
    assert online["consecutive_timeouts"] == 0
    transient = proxy.status_payload()
    assert transient["online"] is False
    assert transient["service_status"] == "transient_timeout"
    assert transient["transient_timeout"] is True
    assert transient["persistent_timeout"] is False
    assert transient["controller"] == status
    assert transient["events"] == events["events"]
    assert transient["consecutive_timeouts"] == 1
    assert transient["last_success_at"]
    second = proxy.status_payload()
    assert second["transient_timeout"] is True
    assert second["consecutive_timeouts"] == 2
    persistent = proxy.status_payload()
    assert persistent["transient_timeout"] is False
    assert persistent["persistent_timeout"] is True
    assert persistent["service_status"] == "stale_timeout"
    assert persistent["controller"] == status
    assert persistent["consecutive_timeouts"] == 3
    recovered = proxy.status_payload()
    assert recovered["online"] is True
    assert recovered["consecutive_timeouts"] == 0
    assert recovered["transient_timeout"] is False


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
    # Stale-state publication and timeout disables mutating controls while
    # preserving the documented emergency Stop & Restore path (server live
    # revalidates authorization/ownership/restoration).
    for token_text in (
            "function controlsAreStale", "function publicationIsFresh",
            "ems-controller-stale-publication", "staleControls && !emergency",
            "emergency: true", "Authoritative status publication stale",
            "emergency Stop & Restore remains available with live controller validation",
            "Disabled while authoritative status is stale/timeout"):
        assert token_text in js, token_text
    assert "controlsAreStale()" in js
    assert "staleControls" in js
    for token_text in ("Battery", "Protection", "Recent controller events",
                       "Save desired reference", "Local acquisition"):
        assert token_text in js
    # Theme consistency: panel styling uses shared theme tokens, not fixed colors.
    assert "var(--surface)" in css and "var(--warning)" in css
    assert "#" not in css

    api_js = (Path(__file__).parents[1] /
              "src/ari_sofar/web/frontend/js/api.js").read_text()
    inverter_js = (Path(__file__).parents[1] /
                   "src/ari_sofar/web/frontend/js/inverter-control.js").read_text()
    control_css = (Path(__file__).parents[1] /
                   "src/ari_sofar/web/frontend/css/control.css").read_text()
    helper = api_js[api_js.index("async function controlTransferJson"):
                    api_js.index("export const interactiveControlEmsTransferPreview")]
    assert "await response.json()" in helper
    assert "response.text()" not in helper
    assert "Transfer request failed. Please try again." in helper
    assert "Evidence details" in inverter_js
    assert "control-ems-transfer-evidence" in inverter_js
    assert "control-transfer-evidence" in control_css
    assert "Evidence age" not in inverter_js
    assert "freshness max" not in inverter_js
    assert "function transferHumanError" in inverter_js
    assert "emsControllerAction" in api_js
    for token_text in ("ems-start-ems", "ems-transfer-activate",
                       "ems-pause-ems", "ems-stop-restore", "ems-execution-state",
                       "Active regulation", "Manual ownership", "Recovery required"):
        assert token_text in js, token_text
    web_proxy = (Path(__file__).parents[1] /
                 "src/ari_sofar/web/ems_controller.py").read_text()
    assert "/api/v1/ems-controller/actions/{action}" in web_proxy
    assert "def execution_action" in web_proxy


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


def _write_transfer_evidence(db_path: Path, *, observed,
                              values: dict | None = None,
                              kind="diagnostics_passive_configuration",
                              snapshot_id="transfer-evidence-1",
                              device_id="inverter_home") -> dict:
    from datetime import datetime
    from ari_sofar.ems.simulator import encode_i32, encode_passive_setpoints
    from ari_sofar.measurements import BlockResult
    from ari_sofar.storage import Store

    values = values or {"mode": 3, "gdes_w": -50, "blo_w": 80,
                        "bup_w": 350, "timeout_s": 0, "timeout_action": 0}
    if isinstance(observed, str):
        observed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
    store = Store(db_path)
    store.begin_auxiliary(
        snapshot_id, device_id, kind, observed.isoformat(),
        "sofar_hyd_g3", "v1", "test-decoder",
        compatibility_status="documented_unverified", status="in_progress")
    mode_block = BlockResult(
        "energy_storage_mode", 0x1110, 1, observed, observed, 5.0,
        (values["mode"],), "success")
    block_id = store.add_auxiliary_block(snapshot_id, "energy_storage_mode",
                                         mode_block)
    store.add_auxiliary_value(
        block_id, {"block": "energy_storage_mode",
                   "fields": {"energy_storage_mode": {
                       "value": values["mode"],
                       "raw_words": [values["mode"]]}}},
        "mode", "diagnostics_read", "documented_unverified", "test", "v1")
    timeout_block = BlockResult(
        "passive_timeout_group", 0x1184, 2, observed, observed, 5.0,
        (values["timeout_s"], values["timeout_action"]), "success")
    block_id = store.add_auxiliary_block(snapshot_id, "passive_timeout_group",
                                         timeout_block)
    store.add_auxiliary_value(
        block_id, {"block": "passive_timeout_group",
                   "fields": {
                       "passive_timeout": {
                           "value": values["timeout_s"],
                           "raw_words": [values["timeout_s"]]},
                       "passive_timeout_action": {
                           "value": values["timeout_action"],
                           "raw_words": [values["timeout_action"]]}}},
        "mixed", "diagnostics_read", "documented_unverified", "test", "v1")
    words = encode_passive_setpoints(
        values["gdes_w"], values["blo_w"], values["bup_w"])
    setpoints_block = BlockResult(
        "passive_setpoints", 0x1187, 6, observed, observed, 5.0,
        tuple(words), "success")
    block_id = store.add_auxiliary_block(snapshot_id, "passive_setpoints",
                                         setpoints_block)
    store.add_auxiliary_value(
        block_id, {"block": "passive_setpoints",
                   "fields": {
                       "passive_manual_gdes": {
                           "value": values["gdes_w"], "raw_words": words[0:2]},
                       "passive_battery_min": {
                           "value": values["blo_w"], "raw_words": words[2:4]},
                       "passive_battery_max": {
                           "value": values["bup_w"], "raw_words": words[4:6]}}},
        "mixed", "diagnostics_read", "documented_unverified", "test", "v1")
    store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
    store.close()
    return values


def test_transfer_candidate_rejects_stale_unverified_unsupported_and_out_of_bounds():
    from datetime import datetime, timedelta, timezone
    from ari_sofar.control.ems_transfer import build_transfer_candidate
    from ari_sofar.ems.simulator import encode_i32, encode_passive_setpoints

    now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    observed = now - timedelta(seconds=5)
    words = encode_passive_setpoints(-50, 80, 350)
    evidence = {"configuration_readback": {
        "energy_management_mode": {"value": 3, "raw_words": [3],
                                   "observed_at": observed.isoformat(),
                                   "kind": "diagnostics_energy_storage_mode"},
        "passive_manual_gdes": {"value": -50, "raw_words": words[0:2],
                                "observed_at": observed.isoformat(),
                                "kind": "diagnostics_passive_configuration"},
        "passive_battery_min": {"value": 80, "raw_words": words[2:4],
                                "observed_at": observed.isoformat(),
                                "kind": "diagnostics_passive_configuration"},
        "passive_battery_max": {"value": 350, "raw_words": words[4:6],
                                "observed_at": observed.isoformat(),
                                "kind": "diagnostics_passive_configuration"},
        "passive_timeout": {"value": 0, "raw_words": [0],
                            "observed_at": observed.isoformat(),
                            "kind": "diagnostics_passive_configuration"},
        "passive_timeout_action": {"value": 0, "raw_words": [0],
                                   "observed_at": observed.isoformat(),
                                   "kind": "diagnostics_passive_configuration"},
    }}
    candidate = build_transfer_candidate(evidence, device_id="inverter_home",
                                         now=now)
    assert candidate["ready"] is True
    assert candidate["values"] == {"mode": 3, "gdes_w": -50, "blo_w": 80,
                                   "bup_w": 350, "timeout_s": 0,
                                   "timeout_action": 0}
    assert candidate["digest"]
    # Stale evidence is rejected.
    stale = build_transfer_candidate(evidence, device_id="inverter_home",
                                     now=now + timedelta(seconds=120))
    assert stale["ready"] is False
    assert any(item.startswith("stale_evidence_") for item in stale["blockers"])
    # Proposal/preview evidence kinds are never treated as verified readback.
    import copy
    unverified = copy.deepcopy(evidence)
    unverified["configuration_readback"]["passive_manual_gdes"]["kind"] = "proposal_preview"
    result = build_transfer_candidate(unverified, device_id="inverter_home",
                                      now=now)
    assert result["ready"] is False
    assert "unverified_evidence_kind_gdes_w" in result["blockers"]
    # Raw words must match decoded values.
    mismatch = copy.deepcopy(evidence)
    mismatch["configuration_readback"]["passive_manual_gdes"]["raw_words"] = [0, 0]
    result = build_transfer_candidate(mismatch, device_id="inverter_home",
                                      now=now)
    assert "raw_word_value_mismatch_gdes_w" in result["blockers"]
    # Unsupported mode/timeout settings are rejected.
    unsupported = copy.deepcopy(evidence)
    unsupported["configuration_readback"]["energy_management_mode"]["value"] = 4
    unsupported["configuration_readback"]["energy_management_mode"]["raw_words"] = [4]
    result = build_transfer_candidate(unsupported, device_id="inverter_home",
                                      now=now)
    assert "mode_not_fixed_passive" in result["blockers"]
    timeout_bad = copy.deepcopy(evidence)
    timeout_bad["configuration_readback"]["passive_timeout"]["value"] = 30
    timeout_bad["configuration_readback"]["passive_timeout"]["raw_words"] = [30]
    result = build_transfer_candidate(timeout_bad, device_id="inverter_home",
                                      now=now)
    assert "timeout_action_incompatible" in result["blockers"]
    # Out-of-bounds values are rejected by Fixed Passive validation.
    bounds = copy.deepcopy(evidence)
    bounds["configuration_readback"]["passive_battery_max"]["value"] = 900
    hi, lo = encode_i32(900)
    bounds["configuration_readback"]["passive_battery_max"]["raw_words"] = [hi, lo]
    result = build_transfer_candidate(bounds, device_id="inverter_home", now=now)
    assert any(item.startswith("configuration_rejected")
               for item in result["blockers"])
    # Both reviewed production identities are eligible; unknown devices are not.
    assert build_transfer_candidate(evidence, device_id="inverter_lab",
                                    now=now)["ready"] is True
    unknown = build_transfer_candidate(evidence, device_id="inverter_other",
                                       now=now)
    assert unknown["ready"] is False
    assert "unsupported_transfer_device" in unknown["blockers"]


def test_controller_transfer_endpoint_persists_previous_profile_and_event(tmp_path):
    from datetime import datetime, timezone
    from ari_sofar.ems.simulator import encode_passive_setpoints

    controller, owner, clock, transport, status_token, config_token = \
        _controller_with_snapshot(tmp_path)
    controller.run_cycle()
    initial_calls = len(transport.calls)
    api = StatusApi(controller.config.api, controller).start()
    base = f"http://127.0.0.1:{api.port}"
    observed = datetime.now(timezone.utc)
    words = encode_passive_setpoints(-50, 80, 350)
    desired = {"mode": 3, "gdes_w": -50, "blo_w": 80, "bup_w": 350,
               "timeout_s": 0, "timeout_action": 0}
    evidence = {
        "mode": {"observed_at": observed.isoformat(), "raw_words": [3],
                 "kind": "diagnostics_energy_storage_mode"},
        "gdes_w": {"observed_at": observed.isoformat(), "raw_words": words[0:2]},
        "blo_w": {"observed_at": observed.isoformat(), "raw_words": words[2:4]},
        "bup_w": {"observed_at": observed.isoformat(), "raw_words": words[4:6]},
        "timeout_s": {"observed_at": observed.isoformat(), "raw_words": [0]},
        "timeout_action": {"observed_at": observed.isoformat(), "raw_words": [0]},
    }
    payload = {
        "contract": "ems_transfer_candidate_v1", "device_id": "inverter_home",
        "profile": "fixed_passive", "desired": desired, "evidence": evidence,
        "digest": "a" * 64, "source": "persisted_verified_fc03_readback",
        "active_manual_session": True,
        "uncertain_physical_writes": False,
        "restoration_obligations_unchanged": True,
    }
    try:
        # Status token cannot perform a transfer (separate config auth).
        status, _ = _http_json(
            base + "/v1/configuration/transfer", method="PUT",
            token=status_token.read_text(), payload=payload)
        assert status == 401
        # Uncertain writes and unverified source are rejected.
        bad = {**payload, "uncertain_physical_writes": True}
        status, response = _http_json(
            base + "/v1/configuration/transfer", method="PUT",
            token=config_token.read_text(), payload=bad)
        assert status == 400
        assert response["error"] == "configuration_rejected"
        bad = {**payload, "source": "proposal"}
        status, _ = _http_json(
            base + "/v1/configuration/transfer", method="PUT",
            token=config_token.read_text(), payload=bad)
        assert status == 400
        # Valid transfer persists atomically, verifies readback, preserves the
        # previous stored profile for rollback and emits a human-readable event.
        status, response = _http_json(
            base + "/v1/configuration/transfer", method="PUT",
            token=config_token.read_text(), payload=payload)
        assert status == 200
        assert response["desired"] == desired
        assert response["readback"]["verified"] is True
        assert response["readback"]["read_back_from_disk"] is True
        assert response["rollback_available"] is True
        assert response["previous_profile"]["desired"]["blo_w"] == 100
        assert response["previous_profile"]["desired"]["bup_w"] == 400
        assert response["transfer"]["completed"] is True
        assert response["transfer"]["restoration_obligations_unchanged"] is True
        assert response["transfer"]["physical_transmission"] is False
        desired_file = Path(controller.config.state_dir) / "desired.json"
        assert stat.S_IMODE(desired_file.stat().st_mode) == 0o600
        stored = json.loads(desired_file.read_text())
        assert stored["desired"] == desired
        assert stored["previous"]["desired"]["blo_w"] == 100
        assert stored["previous"]["desired"]["bup_w"] == 400
        events = controller.events(limit=50)["events"]
        transfer_events = [event for event in events
                           if event["event"] == "ems_profile_transferred"]
        assert transfer_events
        message = transfer_events[-1]["details"]["message"]
        assert "Transferred verified manual Inverter Control settings" in message
        assert "shadow-only, no inverter writes" in message
        assert "restoration changes" in message
        assert len(transport.calls) == initial_calls  # never touches gateway
        # Invalid bounds leave the stored profile and previous profile intact.
        invalid = {**payload, "desired": {**desired, "blo_w": 500}}
        status, _ = _http_json(
            base + "/v1/configuration/transfer", method="PUT",
            token=config_token.read_text(), payload=invalid)
        assert status == 400
        assert json.loads(desired_file.read_text())["desired"] == desired
        # Repeating the identical verified profile is a successful validated
        # no-change operation: file/rollback profile remain untouched.
        bytes_before = desired_file.read_bytes()
        status, repeated = _http_json(
            base + "/v1/configuration/transfer", method="PUT",
            token=config_token.read_text(), payload=payload)
        assert status == 200
        assert repeated["readback"]["verified"] is True
        assert repeated["readback"]["no_change"] is True
        assert repeated["transfer"]["completed"] is True
        assert repeated["transfer"]["changed"] is False
        assert repeated["transfer"]["no_change"] is True
        assert repeated["previous_profile"]["desired"]["blo_w"] == 100
        assert repeated["rollback_available"] is True
        assert desired_file.read_bytes() == bytes_before
        repeated_events = [event for event in
                           controller.events(limit=100)["events"]
                           if event["event"] == "ems_profile_transferred"]
        assert repeated_events[-1]["details"]["no_change"] is True
        assert "already match" in repeated_events[-1]["details"]["message"]
    finally:
        api.stop()
        controller.close()
        owner.close()


def test_viewer_transfer_preview_confirm_restoration_preserved(tmp_path):
    import asyncio
    from datetime import datetime, timezone
    from aiohttp import web
    from ari_sofar.control.api import register_control_routes
    from ari_sofar.devices import Device

    controller, owner, clock, owner_transport, status_token, config_token = \
        _controller_with_snapshot(tmp_path)
    controller.run_cycle()
    controller_calls = len(owner_transport.calls)
    api = StatusApi(controller.config.api, controller).start()
    config_path = tmp_path / "monitor.toml"
    config_path.write_text(f'''[ems_controller]
enabled = true
address = "127.0.0.1"
port = {api.port}
status_token_file = "{status_token}"
config_token_file = "{config_token}"
use_tls = false
network_timeout_s = 4.0
''')
    proxy = EmsControllerProxy.from_config_path(config_path)
    db_path = tmp_path / "viewer-history.sqlite"
    observed = datetime.now(timezone.utc)
    manual_values = _write_transfer_evidence(db_path, observed=observed)
    device = Device(id="inverter_home", name="ARI synthetic",
                    transport="remote_rtu", address="127.0.0.1",
                    port=18080, gateway_channel="inverter_1",
                    use_tls=False, enabled=True, model="HYD 10KTL-3PH",
                    firmware="V120005", protocol_version="01.36",
                    control_enabled=True)
    manager = InteractiveControlManager(type(
        "Runtime", (), {
            "queries": type("Queries", (), {"path": str(db_path)})(),
        })())
    # Simulate an active manual session with a restoration obligation.  A
    # shadow transfer must leave the session object and obligations untouched.
    session_before = {
        "session_id": "manual-session-1",
        "status": "active_preparation_only",
        "original": {"energy_storage_mode": 3, "gdes_w": 0, "blo_w": 100,
                     "bup_w": 400},
        "current_verified": {"energy_storage_mode": 3, "gdes_w": -50,
                             "blo_w": 80, "bup_w": 350},
        "restoration_plan": {"steps": [{"kind": "passive_schedule"}]},
        "uncertain_physical_writes": [],
    }
    import copy
    manager._sessions["inverter_home"] = copy.deepcopy(session_before)
    runtime = type("Runtime", (), {
        "settings": type("Settings", (), {"devices": (device,)})(),
        "queries": type("Queries", (), {"path": str(db_path)})(),
        "interactive_control": manager,
        "ems_controller_proxy": proxy,
    })()
    app = web.Application()
    app[RUNTIME] = runtime
    register_control_routes(app)

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            preview_response = await client.get(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer")
            assert preview_response.status == 200
            preview = await preview_response.json()
            assert preview["ready"] is True
            assert preview["candidate"]["values"] == manual_values
            assert preview["existing_profile"]["gdes_w"] == 0
            assert preview["existing_profile"]["blo_w"] == 100
            assert preview["existing_profile"]["bup_w"] == 400
            assert preview["proposed_profile"] == manual_values
            assert preview["ems"]["online"] is True
            assert preview["physical_transmission"] is False
            assert preview["restoration_obligations_unchanged"] is True
            # Mismatched/stale confirmation digest is rejected without changes.
            stale_response = await client.post(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                json={"confirm": True, "digest": "b" * 64})
            assert stale_response.status == 409
            stale = await stale_response.json()
            assert stale["transferred"] is False
            assert stale["error"]["category"] == "candidate_changed_or_stale"
            # Confirmation with the fresh verified digest persists on Omarchy.
            response = await client.post(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                json={"confirm": True,
                      "digest": preview["candidate"]["digest"]})
            assert response.status == 200
            data = await response.json()
            assert data["transferred"] is True
            assert data["readback"]["verified"] is True
            assert data["previous_profile"]["desired"]["blo_w"] == 100
            assert data["rollback_available"] is True
            assert data["restoration_obligations_unchanged"] is True
            assert data["manual_session_before"] == data["manual_session_after"]
            assert data["physical_transmission"] is False
            assert data["no_inverter_command_transmitted"] is True
            assert controller.configuration_payload()["desired"] == manual_values
            events = [e["event"] for e in controller.events(limit=50)["events"]]
            assert "ems_profile_transferred" in events
            # Stale evidence is rejected on preview and cannot be confirmed.
            future = datetime.now(timezone.utc).replace(year=2099)
            from ari_sofar.control.ems_transfer import build_transfer_candidate
            stale_candidate = build_transfer_candidate(
                {"configuration_readback": {}},
                device_id="inverter_home", now=future)
            assert stale_candidate["ready"] is False
            assert "missing_evidence_mode" in stale_candidate["blockers"]

    try:
        asyncio.run(scenario())
        assert manager._sessions["inverter_home"] == session_before
        assert len(owner_transport.calls) == controller_calls
    finally:
        api.stop()
        controller.close()
        owner.close()


def test_shared_snapshot_control_handover_capability_and_local_lease(tmp_path):
    from dataclasses import replace
    from ari_sofar.devices import CommunicationInterface, Device
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    from ari_sofar.local_acquisition.client import SnapshotClient
    from ari_sofar.control.interactive import InteractiveControlManager
    from test_shared_acquisition import _owner, FakeReadTransport, FakeClock

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    owner.run_cycle()
    api_token = tmp_path / "api.token"
    api = LocalAcquisitionApi(
        replace(owner.config.api, port=0), owner).start()
    remote = CommunicationInterface(
        id="remote_rs485", name="Remote RS485 via gateway",
        transport="remote_rtu", enabled=True, address="127.0.0.1",
        port=18080, gateway_channel="inverter_1", slave_id=1,
        token_file=str(tmp_path / "command.token"), use_tls=False)
    snapshot = CommunicationInterface(
        id="local_snapshot", name="Omarchy local acquisition snapshot",
        transport="shared_snapshot", enabled=True, address="127.0.0.1",
        port=api.port, token_file=str(api_token), use_tls=False)
    device = Device(
        id="inverter_home", name="ARI synthetic", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(api_token),
        use_tls=False, enabled=True, model="HYD 10KTL-3PH",
        firmware="V120005", protocol_version="01.36", control_enabled=True,
        interfaces=(remote, snapshot), active_interface="local_snapshot")
    caps = resolve_control_capabilities(device, None)
    assert caps["transport"]["available"] is True
    assert caps["transport"]["physical_transport"] == "remote_rtu"
    assert caps["transport"]["gateway_channel"] == "inverter_1"
    assert InteractiveControlManager._physical_channel_key(device) == (
        "remote_rtu", "127.0.0.1", 18080, "inverter_1")
    manager = InteractiveControlManager(type(
        "Runtime", (), {
            "queries": type("Queries", (), {
                "path": str(tmp_path / "history.sqlite")})(),
        })())
    calls_before = len(transport.calls)
    handover = manager._acquire_local_ownership(
        device, {"session_id": "manual-test"})
    try:
        snapshot_state = owner.snapshot()
        assert snapshot_state["paused_for_ownership"] is True
        assert snapshot_state["ownership"]["lease"]["mode"] == "manual_control"
        # Local acquisition must yield without gateway reads while manual lease
        # is active, and on-demand reads fail with ownership_paused.
        refused = owner.request_read(0x06C4, 8, timeout_s=0.1)
        assert refused["request_status"] == "failure"
        assert refused["error_category"] == "ownership_paused"
        owner.run_cycle()
        assert len(transport.calls) == calls_before
        # Competing control ownership conflicts with the active manual lease.
        with pytest.raises(Exception) as exc_info:
            owner.ownership.acquire("autonomous_control", "ems", ttl_s=10.0)
        assert "Active acquisition ownership lease held" in str(exc_info.value)
    finally:
        manager._release_local_ownership(handover)
    clock.advance(1.0)
    resumed = owner.run_cycle()
    assert resumed["paused_for_ownership"] is False
    assert resumed["ownership"]["lease"]["mode"] == "local_acquisition"
    assert len(transport.calls) > calls_before
    try:
        # Ownership API endpoints themselves enforce auth and conflicts.
        base = f"http://127.0.0.1:{api.port}"
        status, payload = _http_json(
            base + "/v1/ownership/acquire", method="POST",
            token=api_token.read_text(),
            payload={"mode": "manual_control", "owner_id": "operator-a",
                     "ttl_s": 30.0})
        assert status == 200
        assert payload["ownership"]["lease"]["mode"] == "manual_control"
        status, _ = _http_json(
            base + "/v1/ownership/acquire", method="POST",
            token=api_token.read_text(),
            payload={"mode": "autonomous_control", "owner_id": "controller-b",
                     "ttl_s": 30.0})
        assert status == 409
        status, _ = _http_json(
            base + "/v1/ownership/release", method="POST",
            token=api_token.read_text(),
            payload={"owner_id": "operator-a", "mode": "manual_control"})
        assert status == 200
    finally:
        api.stop()
        owner.close()


def test_transfer_digest_stable_across_volatile_refresh_and_sensitive_to_changes():
    from datetime import datetime, timedelta, timezone
    import copy
    from ari_sofar.control.ems_transfer import build_transfer_candidate
    from ari_sofar.ems.simulator import encode_passive_setpoints

    now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    observed = now - timedelta(seconds=5)
    words = encode_passive_setpoints(0, 100, 400)
    evidence = {"configuration_readback": {
        "energy_management_mode": {"value": 3, "raw_words": [3],
                                   "observed_at": observed.isoformat(),
                                   "kind": "diagnostics_energy_storage_mode"},
        "passive_manual_gdes": {"value": 0, "raw_words": words[0:2],
                                "observed_at": observed.isoformat(),
                                "kind": "diagnostics_passive_configuration"},
        "passive_battery_min": {"value": 100, "raw_words": words[2:4],
                                "observed_at": observed.isoformat(),
                                "kind": "diagnostics_passive_configuration"},
        "passive_battery_max": {"value": 400, "raw_words": words[4:6],
                                "observed_at": observed.isoformat(),
                                "kind": "diagnostics_passive_configuration"},
        "passive_timeout": {"value": 0, "raw_words": [0],
                            "observed_at": observed.isoformat(),
                            "kind": "diagnostics_passive_configuration"},
        "passive_timeout_action": {"value": 0, "raw_words": [0],
                                   "observed_at": observed.isoformat(),
                                   "kind": "diagnostics_passive_configuration"},
    }}
    base = build_transfer_candidate(evidence, device_id="inverter_home", now=now)
    assert base["ready"] is True
    assert base["digest"]
    # Continuous acquisition refresh changes timestamps, snapshot IDs,
    # measurement IDs, sequence numbers and kind/provenance but not settings.
    refreshed = copy.deepcopy(evidence)
    newer = (observed + timedelta(seconds=2)).isoformat()
    for record in refreshed["configuration_readback"].values():
        record["observed_at"] = newer
        record["snapshot_id"] = "new-snapshot-id"
        record["measurement_id"] = "new-measurement-id"
        record["measurement_ids"] = ["new-measurement-id"]
        record["sequence"] = 999999
    refreshed["configuration_readback"]["passive_manual_gdes"]["kind"] = (
        "physical_command_verified_readback")
    refreshed_candidate = build_transfer_candidate(
        refreshed, device_id="inverter_home", now=now + timedelta(seconds=5))
    assert refreshed_candidate["ready"] is True
    assert refreshed_candidate["digest"] == base["digest"]
    # Genuine setting/raw-word change invalidates the digest.
    changed = copy.deepcopy(refreshed)
    changed_words = encode_passive_setpoints(-10, 100, 400)
    changed["configuration_readback"]["passive_manual_gdes"]["value"] = -10
    changed["configuration_readback"]["passive_manual_gdes"]["raw_words"] = \
        changed_words[0:2]
    changed_candidate = build_transfer_candidate(
        changed, device_id="inverter_home", now=now + timedelta(seconds=5))
    assert changed_candidate["ready"] is True
    assert changed_candidate["digest"] != base["digest"]
    # Authorization/context changes also invalidate; uncertain writes block.
    active = build_transfer_candidate(
        evidence, device_id="inverter_home", now=now, active_session=True,
        authorization_context={"session_id": "session-a"})
    active_other = build_transfer_candidate(
        refreshed, device_id="inverter_home", now=now, active_session=True,
        authorization_context={"session_id": "session-b"})
    assert active["ready"] is True and active_other["ready"] is True
    assert active["digest"] != active_other["digest"]
    assert build_transfer_candidate(
        evidence, device_id="inverter_home", now=now,
        uncertain_writes=True)["ready"] is False


def test_viewer_transfer_confirm_continuous_acquisition_no_change_and_changed(tmp_path):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from aiohttp import web
    from ari_sofar.control.api import register_control_routes
    from ari_sofar.devices import Device

    controller, owner, clock, owner_transport, status_token, config_token = \
        _controller_with_snapshot(tmp_path)
    controller.run_cycle()
    controller_calls = len(owner_transport.calls)
    api = StatusApi(controller.config.api, controller).start()
    config_path = tmp_path / "monitor.toml"
    config_path.write_text(f'''[ems_controller]
enabled = true
address = "127.0.0.1"
port = {api.port}
status_token_file = "{status_token}"
config_token_file = "{config_token}"
use_tls = false
network_timeout_s = 4.0
''')
    proxy = EmsControllerProxy.from_config_path(config_path)
    db_path = tmp_path / "viewer-continuous.sqlite"
    base_time = datetime.now(timezone.utc) - timedelta(seconds=10)
    default_values = {"mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                      "timeout_s": 0, "timeout_action": 0}
    changed_a = {"mode": 3, "gdes_w": -20, "blo_w": 80, "bup_w": 350,
                 "timeout_s": 0, "timeout_action": 0}
    changed_b = {"mode": 3, "gdes_w": -30, "blo_w": 70, "bup_w": 340,
                 "timeout_s": 0, "timeout_action": 0}
    changed_c = {"mode": 3, "gdes_w": -10, "blo_w": 90, "bup_w": 300,
                 "timeout_s": 0, "timeout_action": 0}
    _write_transfer_evidence(
        db_path, observed=base_time, values=default_values,
        snapshot_id="continuous-1")
    # Persisted stored profile already equals the verified manual settings.
    controller.update_desired(default_values)
    desired_file = Path(controller.config.state_dir) / "desired.json"
    desired_bytes = desired_file.read_bytes()
    desired_stat = desired_file.stat()
    device = Device(id="inverter_home", name="ARI synthetic",
                    transport="remote_rtu", address="127.0.0.1",
                    port=18080, gateway_channel="inverter_1",
                    use_tls=False, enabled=True, model="HYD 10KTL-3PH",
                    firmware="V120005", protocol_version="01.36",
                    control_enabled=True)
    manager = InteractiveControlManager(type(
        "Runtime", (), {
            "queries": type("Queries", (), {"path": str(db_path)})(),
        })())
    runtime = type("Runtime", (), {
        "settings": type("Settings", (), {"devices": (device,)})(),
        "queries": type("Queries", (), {"path": str(db_path)})(),
        "interactive_control": manager,
        "ems_controller_proxy": proxy,
    })()
    app = web.Application()
    app[RUNTIME] = runtime
    register_control_routes(app)

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            # Preview shows identical stored/proposed settings.
            r = await client.get(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer")
            assert r.status == 200
            preview = await r.json()
            assert preview["ready"] is True
            assert preview["no_change"] is True
            assert preview["will_change"] is False
            assert preview["existing_profile"] == default_values
            assert preview["proposed_profile"] == default_values
            first_digest = preview["candidate"]["digest"]

            # Continuous acquisition refreshes evidence with a new snapshot,
            # timestamps and sequence while values/raw words are unchanged.
            _write_transfer_evidence(
                db_path, observed=base_time + timedelta(seconds=1),
                values=default_values, snapshot_id="continuous-2")
            r = await client.get(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer")
            assert r.status == 200
            refreshed_preview = await r.json()
            assert refreshed_preview["candidate"]["digest"] == first_digest
            assert refreshed_preview["no_change"] is True
            # Confirmation with the original fresh preview digest succeeds as
            # a validated no-change operation and leaves desired.json untouched.
            r = await client.post(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                json={"confirm": True, "digest": first_digest})
            assert r.status == 200
            no_change = await r.json()
            assert no_change["transferred"] is True
            assert no_change["no_change"] is True
            assert no_change["changed"] is False
            assert no_change["readback"]["verified"] is True
            assert no_change["message"] == (
                "Already matches the stored EMS profile; verified with no change made.")
            assert desired_file.read_bytes() == desired_bytes
            assert desired_file.stat().st_mtime_ns == desired_stat.st_mtime_ns
            assert controller.configuration_payload()["desired"] == default_values
            events = [e for e in controller.events(limit=100)["events"]
                      if e["event"] == "ems_profile_transferred"]
            assert events
            assert events[-1]["details"]["no_change"] is True
            assert "already match" in events[-1]["details"]["message"]

            # Changed verified settings are accepted after refreshed evidence
            # when the preview digest still covers the same values.
            _write_transfer_evidence(
                db_path, observed=base_time + timedelta(seconds=2),
                values=changed_a, snapshot_id="continuous-3")
            r = await client.get(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer")
            preview_a = await r.json()
            assert preview_a["no_change"] is False
            assert preview_a["will_change"] is True
            assert preview_a["proposed_profile"] == changed_a
            digest_a = preview_a["candidate"]["digest"]
            _write_transfer_evidence(
                db_path, observed=base_time + timedelta(seconds=3),
                values=changed_a, snapshot_id="continuous-4")
            r = await client.post(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                json={"confirm": True, "digest": digest_a})
            assert r.status == 200
            changed_result = await r.json()
            assert changed_result["transferred"] is True
            assert changed_result["changed"] is True
            assert changed_result["no_change"] is False
            assert changed_result["readback"]["verified"] is True
            assert changed_result["previous_profile"]["desired"] == default_values
            assert changed_result["configuration"]["desired"] == changed_a
            assert desired_file.read_bytes() != desired_bytes

            # Genuinely changed settings between preview and confirmation are
            # rejected with a concise human message and no profile change.
            _write_transfer_evidence(
                db_path, observed=base_time + timedelta(seconds=4),
                values=changed_b, snapshot_id="continuous-5")
            r = await client.get(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer")
            preview_b = await r.json()
            digest_b = preview_b["candidate"]["digest"]
            _write_transfer_evidence(
                db_path, observed=base_time + timedelta(seconds=5),
                values=changed_c, snapshot_id="continuous-6")
            stored_a_bytes = desired_file.read_bytes()
            event_count_before = len(controller.events(limit=200)["events"])
            r = await client.post(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                json={"confirm": True, "digest": digest_b})
            assert r.status == 409
            rejected = await r.json()
            assert rejected["transferred"] is False
            assert rejected["error"]["category"] == "candidate_changed_or_stale"
            message = rejected["error"]["message"]
            assert "Settings changed after this preview" in message
            assert "{" not in message and "}" not in message
            assert desired_file.read_bytes() == stored_a_bytes
            assert controller.configuration_payload()["desired"] == changed_a
            assert len(controller.events(limit=200)["events"]) == event_count_before

            # Stale evidence is rejected at confirmation with a concise message.
            stale_time = datetime.now(timezone.utc) - timedelta(seconds=300)
            import sqlite3
            with sqlite3.connect(db_path) as db:
                db.execute(
                    "UPDATE auxiliary_blocks SET response_received_at=? "
                    "WHERE snapshot_id IN (SELECT snapshot_id FROM "
                    "auxiliary_snapshots WHERE device_id='inverter_home')",
                    (stale_time.isoformat(),))
                db.execute(
                    "UPDATE auxiliary_snapshots SET completed_at=? "
                    "WHERE device_id='inverter_home'",
                    (stale_time.isoformat(),))
                db.commit()
            r = await client.post(
                "/api/v1/ems/devices/inverter_home/control/ems-transfer",
                json={"confirm": True, "digest": digest_b})
            assert r.status == 409
            stale = await r.json()
            assert stale["transferred"] is False
            assert stale["error"]["category"] == (
                "stale_unverified_or_unsupported_settings")
            assert "stale" in stale["error"]["message"].lower()
            assert "{" not in stale["error"]["message"]
            assert desired_file.read_bytes() == stored_a_bytes

    try:
        asyncio.run(scenario())
        assert len(owner_transport.calls) == controller_calls
        assert manager.session_transfer_state("inverter_home")["active"] is False
    finally:
        api.stop()
        controller.close()
        owner.close()


def test_ems_panel_requires_confirmed_readiness_not_raw_active_state():
    """Phase 8.2A consumer check: raw active_regulation is not confirmed active."""
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node, "Node.js is required to validate the frontend"
    js_path = (Path(__file__).parents[1] /
               "src/ari_sofar/web/frontend/js/ems-controller.js")
    source = js_path.read_text(encoding="utf-8")
    start = source.index("function executionStateInfo(")
    end = source.index("function publicationFor(")
    function_source = source[start:end]
    script = f"""
{function_source}
import assert from "node:assert/strict";
const active = {{
  state: "active_regulation",
  active_regulation: true,
  regulation_confirmed: true,
  recovery_required: false,
  restoration_required: true,
  restoration_failed: false,
  authorization: {{valid: true}},
  ownership: {{held: true, mode: "autonomous_control",
               owner_id: "ems-autonomous:inverter_home:1"}},
  optional_operation_readiness: {{
    contract: "ems_optional_operation_readiness_v1",
    ready: true,
    state: "active_regulation",
    active_regulation: true,
    regulation_confirmed: true,
    authorization_valid: true,
    ownership_held: true,
    ownership_mode: "autonomous_control",
    owner_id: "ems-autonomous:inverter_home:1",
    generation: 1,
    recovery_obligation_present: false,
    restoration_failed: false,
    normal_restoration_obligation_present: true,
    supervision: {{healthy: true, fresh: true}},
    last_successful_supervision_at: "2026-12-26T10:00:00+00:00",
    blockers: [],
  }},
}};
const confirmed = executionStateInfo({{execution: active}});
assert.equal(confirmed.regulationConfirmed, true);
assert.equal(confirmed.activeUnconfirmed, false);
assert.equal(confirmed.label, "Active regulation");
assert.equal(confirmed.tone, "good");
for (const mutation of [
  {{regulation_confirmed: false}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, ready: false, blockers: ["supervision_stale"]}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, contract: "wrong"}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, ready: true, blockers: ["x"]}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, authorization_valid: false}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, ownership_mode: "manual_control"}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, generation: -1}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, restoration_failed: true}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, recovery_obligation_present: true}}}},
  {{optional_operation_readiness: {{...active.optional_operation_readiness, normal_restoration_obligation_present: false}}}},
  {{optional_operation_readiness: undefined}},
]) {{
  const stale = executionStateInfo({{execution: {{...active, ...mutation}}}});
  assert.equal(stale.regulationConfirmed, false, JSON.stringify(mutation));
  assert.equal(stale.activeUnconfirmed, true);
  assert.equal(stale.label, "Active regulation unconfirmed");
  assert.equal(stale.tone, "warning");
}}
for (const mutation of [
  {{restoration_failed: true}}, {{recovery_required: true}},
]) {{
  const danger = executionStateInfo({{execution: {{...active, ...mutation}}}});
  assert.equal(danger.regulationConfirmed, false);
  assert.equal(danger.activeUnconfirmed, true);
  assert.equal(danger.tone, "danger");
}}
"""
    result = subprocess.run(
        [node, "--input-type=module", "-"], input=script, text=True,
        capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "ems-regulation-unconfirmed" in source
    assert "regulation_confirmed" in source
    assert "ems_optional_operation_readiness_v1" in source


def test_viewer_per_device_ems_controller_config_and_routing(tmp_path):
    from ari_sofar.web.ems_controller import (
        load_ems_controller_view_config_set)

    def token(name: str) -> Path:
        path = tmp_path / name
        path.write_text("owner-only-synthetic-token")
        path.chmod(0o600)
        return path

    home_status = token("home-status.token")
    home_config = token("home-config.token")
    lab_status = token("lab-status.token")
    lab_config = token("lab-config.token")
    config_path = tmp_path / "monitor.toml"
    config_path.write_text(f'''[ems_controller]
enabled = true
address = "127.0.0.1"
port = 18090
status_token_file = "{home_status}"
config_token_file = "{home_config}"
use_tls = false
network_timeout_s = 4.0

[ems_controller.devices.inverter_lab]
enabled = true
address = "127.0.0.1"
port = 18091
status_token_file = "{lab_status}"
config_token_file = "{lab_config}"
use_tls = false
network_timeout_s = 4.0
''')
    configs = load_ems_controller_view_config_set(config_path)
    assert configs.default.enabled is True
    assert configs.default.port == 18090
    assert configs.default.status_token_file == str(home_status)
    assert configs.default.config_token_file == str(home_config)
    assert set(configs.devices) == {"inverter_lab"}
    lab = configs.devices["inverter_lab"]
    assert lab.enabled is True
    assert lab.port == 18091
    assert lab.status_token_file == str(lab_status)
    assert lab.config_token_file == str(lab_config)

    bad = tmp_path / "bad-device.toml"
    bad.write_text(config_path.read_text().replace(
        'port = 18091', 'port = 18091\nunsupported = true'))
    with pytest.raises(ValueError, match="unsupported field"):
        load_ems_controller_view_config_set(bad)

    class RecordingProxy:
        def __init__(self, tag):
            self.tag = tag
            self.calls = []

        def status_payload(self, *, events_limit=20):
            self.calls.append(("status", events_limit))
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True, "online": True,
                "service_status": "online", "tag": self.tag,
                "controller": {"tag": self.tag}, "events": [],
                "error": None, "physical_write_capability": False,
            }

        def control_payload(self):
            self.calls.append(("control",))
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True, "online": True, "tag": self.tag,
                "control": {"tag": self.tag}, "error": None,
                "physical_write_capability": False,
            }

        def configuration_payload(self):
            self.calls.append(("configuration",))
            return {"contract": "ems_controller_viewer_v1",
                    "online": True, "tag": self.tag, "configuration": {}}

        def profiles_payload(self):
            self.calls.append(("profiles",))
            return {"contract": "ems_controller_viewer_v1",
                    "online": True, "tag": self.tag, "profiles": []}

        def execution_action(self, action, payload=None):
            self.calls.append(("action", action, dict(payload or {})))
            return {"request_status": "success", "action": action,
                    "tag": self.tag}

    home_proxy = RecordingProxy("ari")
    lab_proxy = RecordingProxy("toshi")
    runtime = type("Runtime", (), {
        "ems_controller_proxy": home_proxy,
        "ems_controller_proxies": {"inverter_lab": lab_proxy},
    })()
    app = web.Application()
    app[RUNTIME] = runtime
    register_ems_controller_routes(app)

    import asyncio

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                "/api/v1/ems-controller/status?device_id=inverter_lab")
            assert response.status == 200
            assert (await response.json())["tag"] == "toshi"
            response = await client.get(
                "/api/v1/ems-controller/control?device_id=inverter_lab")
            assert response.status == 200
            assert (await response.json())["tag"] == "toshi"
            response = await client.post(
                "/api/v1/ems-controller/actions/manual-control"
                "?device_id=inverter_lab", json={})
            assert response.status == 200
            assert (await response.json())["tag"] == "toshi"
            response = await client.get(
                "/api/v1/ems-controller/configuration?device_id=inverter_lab")
            assert response.status == 200
            assert (await response.json())["tag"] == "toshi"
            response = await client.get(
                "/api/v1/ems-controller/profiles?device_id=inverter_lab")
            assert response.status == 200
            assert (await response.json())["tag"] == "toshi"
            assert lab_proxy.calls == [
                ("status", 20), ("control",), ("action", "manual-control", {}),
                ("configuration",), ("profiles",),
            ]
            assert home_proxy.calls == []

            response = await client.get(
                "/api/v1/ems-controller/status?device_id=inverter_home")
            assert response.status == 200
            assert (await response.json())["tag"] == "ari"
            response = await client.get("/api/v1/ems-controller/control")
            assert response.status == 200
            assert (await response.json())["tag"] == "ari"
            response = await client.post(
                "/api/v1/ems-controller/actions/manual-control", json={})
            assert response.status == 200
            assert (await response.json())["tag"] == "ari"
            assert home_proxy.calls == [
                ("status", 20), ("control",),
                ("action", "manual-control", {}),
            ]

    asyncio.run(scenario())
