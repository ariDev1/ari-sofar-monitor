"""Regression coverage: Passive Gdes/Blo/Bup controls follow the selected mode.

The virtual bench mirrors the installation structure: both ARI and Labor are
configured as independent commissioned remote_rtu devices with the reviewed
Passive schedule bounds and EMS limits.  Selecting Passive is local-only and
must immediately expose all three atomic 0x1187/6 fields, including when the
verified mode is Self-use or Peak Shaving.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
import sqlite3
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import run_worker
from ari_sofar.devices import Settings
from ari_sofar.ems.simulator import encode_passive_setpoints
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME

from test_interactive_control import _add_aux
from test_interactive_control_browser import (
    _authorize_ui, _open_auth_permissions, _open_control_details,
    _open_control_workspace, _select_mode,
)
from test_peak_shaving_control import _seed_peak_thresholds
from test_unbalanced_support_physical import (
    ROOT, V06, DummyOwnership, LoadSyntheticTransport,
    RecordingAcquisitionControl, _gateway_status_rules,
    _make_physical_service, _refresh_telemetry_timestamps,
    _seed_energy_storage_mode, _seed_remote_power_evidence,
    _seed_zero_schedule,
)


def _start_installation_bench(tmp_path):
    """Isolated two-device bench matching the ARI/Labor installation layout."""
    _app, home, lab, production = _make_physical_service(tmp_path)
    home_cfg = replace(
        home,
        control_peak_shaving_persistent_configuration_accepted=True,
        control_peak_shaving_decision_reference="SYNTHETIC-BENCH-ACCEPTANCE",
        control_commissioned_commands=(
            "operating_mode", "passive_schedule",
            "remote_power_block", "feed_in_limit",
            "remote_on_off", "peak_shaving_thresholds"),
    )
    lab_cfg = replace(
        lab, name="Labor synthetic", model="Not verified",
        firmware="V112351", protocol_version="01.08",
        transport="remote_rtu", address="127.0.0.1", port=18081,
        gateway_channel="inverter_1", slave_id=1,
        token_file=str(tmp_path / "read.token"),
        control_enabled=True,
        control_commissioned_commands=(
            "operating_mode", "passive_schedule",
            "remote_power_block", "feed_in_limit", "remote_on_off",
            "peak_shaving_thresholds"),
        control_peak_shaving_persistent_configuration_accepted=True,
        control_peak_shaving_decision_reference="SYNTHETIC-LABOR-PEAK-ACCEPTANCE",
    )
    # Give Labor the same complete synthetic AC/PV/battery/DC evidence as ARI.
    store = Store(production)
    try:
        run_worker(lab_cfg, lambda _device: LoadSyntheticTransport(),
                   V06, store, cycles=1)
        keep = store.db.execute(
            "SELECT cycle_id FROM cycles WHERE device_id=? "
            "ORDER BY completed_at DESC, cycle_id DESC LIMIT 1",
            (lab_cfg.id,)).fetchone()[0]
        with store.db:
            for table in ("measurements", "blocks"):
                store.db.execute(
                    f"DELETE FROM {table} WHERE device_id=? AND cycle_id!=?",
                    (lab_cfg.id, keep))
            store.db.execute(
                "DELETE FROM cycles WHERE device_id=? AND cycle_id!=?",
                (lab_cfg.id, keep))
    finally:
        store.close()
    now = datetime.now(timezone.utc)
    store = Store(production)
    try:
        _add_aux(store, lab_cfg.id, now, "diagnostics_fault_status", [
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12,
             {"faults": {"active": [], "unknown_active": [],
                         "read_word_count": 12}}, "success"),
            ("fault_words_19_30", 0x0432, 12, (0,) * 12,
             {"faults": {"active": [], "unknown_active": [],
                         "read_word_count": 12}}, "success"),
        ])
        _add_aux(store, lab_cfg.id, now, "diagnostics_bms", [
            ("bms_realtime", 0x900E, 8, (0,) * 8,
             {"fields": {
                 "bms_protection_0": {"raw_words": [0], "value": 0},
                 "bms_protection_1": {"raw_words": [0], "value": 0}}},
             "success"),
            ("bms_alarms", 0x9016, 2, (0x1000, 0),
             {"fields": {"bms_alarms": {"raw_words": [4096, 0],
                                        "value": 268435456}}},
             "success"),
        ])
        _add_aux(store, lab_cfg.id, now, "diagnostics_battery_limits", [
            ("battery_current_limits", 0x0644, 2, (1000, 1333), {
                "fields": {
                    "battery_charge_current_limit": {
                        "value": 10.0, "unit": "A", "raw_words": [1000]},
                    "battery_discharge_current_limit": {
                        "value": 13.33, "unit": "A", "raw_words": [1333]}}},
             "success")])
        _add_aux(store, lab_cfg.id, now,
                 "diagnostics_battery_configured_limits", [
                     ("battery_configured_limits", 0x104B, 2, (3500, 3500), {
                         "fields": {
                             "battery_max_charge_current": {
                                 "value": 35.0, "unit": "A",
                                 "raw_words": [3500]},
                             "battery_max_discharge_current": {
                                 "value": 35.0, "unit": "A",
                                 "raw_words": [3500]}}},
                      "success")])
    finally:
        store.close()
    for device_id in (home_cfg.id, lab_cfg.id):
        _seed_zero_schedule(production, device_id)
        _seed_remote_power_evidence(production, device_id)

    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (home_cfg, lab_cfg))
    app = create_app(settings, {home_cfg.id: V06, lab_cfg.id: V06},
                     str(production), start_workers=False,
                     ems_config=_app[RUNTIME].ems_config)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    token = tmp_path / "command.token"
    token.write_text("synthetic-write-token\n")
    token.chmod(0o600)
    for device in (home_cfg, lab_cfg):
        template = {
            "device_id": device.id, "firmware": device.firmware,
            "protocol_version": device.protocol_version,
            "gateway_channel": device.gateway_channel,
            "gateway_address": "127.0.0.1", "gateway_port": device.port,
            "expected_serial_path":
                "/dev/serial/by-id/usb-SYNTHETIC-command-if00-port0",
            "command_token_file": str(token),
        }
        path = (tmp_path / "physical-authorization-template.json"
                if device.id == home_cfg.id else
                tmp_path /
                f"physical-authorization-template-{device.id}.json")
        path.write_text(json.dumps(template))
        path.chmod(0o600)
    manager.physical_authorization_path = (
        tmp_path / "physical-command-authorization.json")
    manager.physical_authorization_template_path = None
    manager.physical_post_write_wait_s = 0.0
    manager.physical_refresh_wait_s = 0.0
    manager.physical_apply_recovery_wait_s = 0.0

    def probe(device):
        base = _gateway_status_rules(device, feed_in=True, remote_on_off=True)
        for rule in base["status"]["command"]["rules"]:
            if (rule.get("register_address") == 0x1110 and
                    device.id in ("inverter_home", "inverter_lab")):
                rule["allowed_values"] = [0, 3, 4]
        base["status"]["command"]["rules"].append({
            "register_address": 0x1130, "width": 4, "function_code": 16,
            "kind": "peak_shaving_thresholds", "allowed_values": [],
            "field_bounds": {
                "peak_shaving_threshold_1_w": [100, 1000],
                "peak_shaving_threshold_2_w": [100, 1000],
            },
        })
        return base
    manager.gateway_command_capability_probe = probe

    clients = {}

    class _FakeClient:
        def __init__(self, auth):
            self.auth = auth
            self.registers = {
                0x1110: [0], 0x1023: [0, 0], 0x1104: [1],
                0x1187: [0] * 10,
                0x1105: [0, 1000, 1000, 0, 100],
                0x1130: [0, 0, 0, 0],
            }
            self.writes = []

        def readback(self, *, register_address=None, register_width=None,
                     request_id=None, **kwargs):
            words = list(self.registers[register_address])[:register_width]
            assert len(words) == register_width
            return {
                "request_status": "success", "operation": "readback",
                "register_address": register_address,
                "quantity": register_width, "raw_words": words,
                "physical_transmission": False,
            }

        def write_words(self, words, *, register_address=None,
                        register_width=None, nonce=None, request_id=None):
            words = list(words)
            assert len(words) == register_width
            self.writes.append((register_address, words))
            current = self.registers.get(register_address, [0] * register_width)
            self.registers[register_address] = (
                words + current[len(words):])
            readback = list(self.registers[register_address])[:register_width]
            return {
                "request_status": "success", "operation": "write",
                "request_id": request_id, "gateway_session_id": "fake",
                "device_id": self.auth.device_id,
                "firmware": self.auth.firmware,
                "protocol_version": self.auth.protocol_version,
                "channel": self.auth.gateway_channel, "slave_id": 1,
                "register_address": register_address,
                "quantity": register_width, "function_code": 16,
                "words": words, "write_acknowledged": True,
                "applied": True, "physical_transmission": True,
                "serial_transmission": True,
                "readback_address": register_address,
                "readback_quantity": register_width,
                "readback_raw_words": readback,
                "readback_match": readback == words,
                "outcome": "write_acknowledged_readback_verified",
                "outcome_unknown": False,
            }

    def factory(auth):
        if auth.device_id not in clients:
            clients[auth.device_id] = _FakeClient(auth)
        return clients[auth.device_id]
    manager.physical_client_factory = factory
    runtime.ownership = DummyOwnership()

    class _DeviceAcquisitionControl(RecordingAcquisitionControl):
        def __init__(self, device_id):
            super().__init__()
            self._device_id = device_id
            self._telemetry_database = str(production)

        def _refresh_telemetry(self):
            try:
                _refresh_telemetry_timestamps(
                    self._telemetry_database, self._device_id)
            except Exception:
                pass

    for device in (home_cfg, lab_cfg):
        runtime.controls[device.id] = _DeviceAcquisitionControl(device.id)

    loop = asyncio.new_event_loop()
    ready = threading.Event()
    result = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            result.update(runner=runner,
                          port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    stop_refresh = threading.Event()

    def refresh():
        while not stop_refresh.wait(0.2):
            try:
                stamp = datetime.now(timezone.utc).isoformat()
                with sqlite3.connect(production) as db:
                    db.execute(
                        "UPDATE cycles SET started_at=?,completed_at=? "
                        "WHERE device_id IN (?,?)",
                        (stamp, stamp, home_cfg.id, lab_cfg.id))
                    for table in ("blocks", "measurements"):
                        db.execute(
                            f"UPDATE {table} SET request_started_at=?,"
                            "response_received_at=? WHERE device_id IN (?,?)",
                            (stamp, stamp, home_cfg.id, lab_cfg.id))
                    db.execute(
                        "UPDATE auxiliary_blocks SET response_received_at=? "
                        "WHERE snapshot_id IN (SELECT snapshot_id FROM "
                        "auxiliary_snapshots WHERE device_id IN (?,?))",
                        (stamp, home_cfg.id, lab_cfg.id))
                    db.commit()
            except Exception:
                pass
    refresh_thread = threading.Thread(target=refresh, daemon=True)
    refresh_thread.start()

    def stop():
        stop_refresh.set()
        refresh_thread.join(5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    return {
        "url": f"http://127.0.0.1:{result['port']}/",
        "stop": stop, "home": home_cfg, "lab": lab_cfg,
        "production": production, "manager": manager, "clients": clients,
    }


def _seed_mode(service, device_id, mode):
    _seed_energy_storage_mode(service["production"], device_id, mode)
    _seed_peak_thresholds(service["production"], device_id, 200, 300)


def _text(device_id):
    return "ARI synthetic" if device_id == "inverter_home" else "Labor synthetic"


def _select_device(page, service, device_id):
    page.locator("#device-select").select_option(device_id)
    page.wait_for_function(
        """name => (document.getElementById('control-status-text')
            ?.textContent || '').includes(name)""",
        arg=_text(device_id), timeout=15000)
    page.wait_for_timeout(500)


def _authorize_with_peak_scope(page):
    page.locator("#control-authorize-open").click()
    page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
    _open_auth_permissions(page)
    # Mode 4 selection/restoration is independent from persistent threshold
    # modification; authorize only the mode scope for this transition.
    page.locator("#control-auth-peak-shaving-mode").click()
    page.locator("#control-authorize-ack").check()
    page.locator("#control-auth-max-commands").fill("8")
    page.locator("#control-auth-duration").fill("20")
    page.locator("#control-authorize-start").click()
    page.wait_for_function(
        """() => document.getElementById('control-status-badge')
            ?.textContent?.trim() === 'Session active'""",
        timeout=20000)


def _prepare_fake_client(service, device, mode):
    client = service["clients"].get(device.id)
    if client is None:
        authorization, error = (
            service["manager"]._physical_authorization_for(device))
        assert error is None and authorization is not None
        client = service["manager"].physical_client_factory(authorization)
    client.registers[0x1110] = [mode]
    client.registers[0x1130] = [0, 200, 0, 300]
    client.registers[0x1187] = [0] * 10
    return client


def _assert_passive_fields_visible_and_editable(page):
    for short, minimum, maximum in (
            ("gdes", "-500", "400"), ("blo", "-200", "400"),
            ("bup", "0", "400")):
        box = page.locator(f"#control-{short}-number")
        assert box.is_visible()
        assert box.is_enabled()
        assert box.get_attribute("min") == minimum
        assert box.get_attribute("max") == maximum
        assert page.locator(f"#control-{short}-slider").is_visible()
    assert page.locator("#control-schedule-block").is_visible()
    assert page.locator("#control-schedule-body").is_visible()
    assert page.locator("#control-gdes-group").is_visible()
    assert page.locator("#control-peak-shaving-block").is_hidden()
    assert page.locator("#control-self-use-block").is_hidden()




def _edit_passive_fields(page, values):
    for short, value in values:
        field = page.locator(f"#control-{short}-number")
        field.fill(value)
        field.dispatch_event("input")
    page.wait_for_function(
        """() => {
          const summary = document.getElementById(
            'control-pending-summary')?.textContent || '';
          const steps = document.getElementById(
            'control-pending-steps')?.textContent || '';
          return !document.getElementById('control-apply-changes')?.disabled &&
            /Grid power target/.test(summary) &&
            /Battery minimum/.test(summary) &&
            /Maximum battery charging power/.test(summary) &&
            !/\\(Gdes\\)|\\(Blo\\)|\\(Bup\\)/.test(summary) &&
            /Apply Passive schedule/.test(steps);
        }""",
        timeout=5000)


@pytest.mark.parametrize("device_key", ["home", "lab"])
def test_passive_controls_self_use_to_passive_atomic_browser(
        tmp_path, device_key):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_installation_bench(tmp_path)
    device = service[device_key]
    _seed_mode(service, device.id, 0)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors, posts = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: posts.append(
                (request.method, request.url))
                if request.method != "GET" and "/control/" in request.url
                else None)
            try:
                _open_control_workspace(page, service)
                _open_control_details(page)
                _select_device(page, service, device.id)
                assert page.locator("#control-verified-mode").inner_text(
                    ).strip() == "Self-use (0)"
                assert page.locator("#control-schedule-block").is_hidden()
                _authorize_ui(page)
                page.wait_for_timeout(250)
                client = _prepare_fake_client(service, device, 0)
                posts_before_select = len(posts)
                writes_before_select = list(client.writes)
                _select_mode(page, "3")
                assert len(posts) == posts_before_select
                assert client.writes == writes_before_select
                assert page.locator("#control-verified-mode").inner_text(
                    ).strip() == "Self-use (0)"
                _assert_passive_fields_visible_and_editable(page)
                assert "Apply threshold" not in page.locator(
                    "#control-apply-reason").inner_text()

                _edit_passive_fields(page, (
                    ("gdes", "120"), ("blo", "40"), ("bup", "250")))
                summary = page.locator("#control-pending-summary").inner_text()
                assert "Grid power target: 0 W" in summary
                assert "120 W" in summary
                assert "Battery minimum: 0 W" in summary
                assert "40 W" in summary
                assert "Maximum battery charging power: 0 W" in summary
                assert "250 W" in summary
                assert "Apply Passive schedule" in page.locator(
                    "#control-pending-steps").inner_text()
                assert client.writes == writes_before_select
                page.locator("#control-apply-changes").click()
                page.locator("#control-confirm-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                page.wait_for_function(
                    """() => /No pending changes/.test(
                        document.getElementById(
                            'control-pending-summary')?.textContent || '')""",
                    timeout=30000)
                assert page.locator("#control-verified-mode").inner_text(
                    ).strip() == "Passive (3)"
                assert client.writes == [
                    (0x1110, [3]),
                    (0x1187, encode_passive_setpoints(120, 40, 250)),
                ]
                _assert_passive_fields_visible_and_editable(page)
                assert errors == []
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


@pytest.mark.parametrize("device_key", ["home", "lab"])
def test_passive_controls_peak_shaving_to_passive_browser(
        tmp_path, device_key):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_installation_bench(tmp_path)
    device = service[device_key]
    _seed_mode(service, device.id, 4)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors, posts, auth_bodies = [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: posts.append(
                (request.method, request.url))
                if request.method != "GET" and "/control/" in request.url
                else None)
            page.on("request", lambda request: auth_bodies.append(
                request.post_data_json) if request.method == "POST" and
                request.url.endswith("/control/authorization") else None)
            try:
                _open_control_workspace(page, service)
                _open_control_details(page)
                _select_device(page, service, device.id)
                assert page.locator("#control-verified-mode").inner_text(
                    ).strip() == "Peak Shaving (4)"
                assert page.locator("#control-peak-shaving-block").is_visible()
                assert page.locator("#control-schedule-block").is_hidden()
                _authorize_with_peak_scope(page)
                assert auth_bodies
                assert auth_bodies[-1]["peak_shaving_mode"] is True
                assert auth_bodies[-1]["peak_shaving_thresholds"] is False
                page.wait_for_timeout(250)
                client = _prepare_fake_client(service, device, 4)
                posts_before_select = len(posts)
                writes_before_select = list(client.writes)
                _select_mode(page, "3")
                assert len(posts) == posts_before_select
                assert client.writes == writes_before_select
                assert page.locator("#control-verified-mode").inner_text(
                    ).strip() == "Peak Shaving (4)"
                _assert_passive_fields_visible_and_editable(page)
                assert "Apply threshold" not in page.locator(
                    "#control-apply-reason").inner_text()

                _edit_passive_fields(page, (
                    ("gdes", "-120"), ("blo", "-50"), ("bup", "250")))
                summary = page.locator("#control-pending-summary").inner_text()
                assert "Peak Shaving (4)" in summary
                assert "Operating mode" in summary
                assert "Grid power target: 0 W" in summary
                assert "-120 W" in summary
                assert "Battery minimum: 0 W" in summary
                assert "-50 W" in summary
                assert "Maximum battery charging power: 0 W" in summary
                assert "250 W" in summary
                steps = page.locator("#control-pending-steps").inner_text()
                assert "Switch to Passive (3)" in steps
                assert "Apply Passive schedule" in steps
                assert client.writes == writes_before_select
                page.locator("#control-apply-changes").click()
                page.locator("#control-confirm-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                page.wait_for_function(
                    """() => /No pending changes/.test(
                        document.getElementById(
                            'control-pending-summary')?.textContent || '')""",
                    timeout=30000)
                assert page.locator("#control-verified-mode").inner_text(
                    ).strip() == "Passive (3)"
                assert client.writes == [
                    (0x1110, [3]),
                    (0x1187, encode_passive_setpoints(
                        -120, -50, 250)),
                ]
                _assert_passive_fields_visible_and_editable(page)
                assert errors == []
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
