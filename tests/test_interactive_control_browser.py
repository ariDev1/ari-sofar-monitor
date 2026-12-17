"""Browser acceptance for the dedicated Inverter Control operator workspace."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.web.keys import RUNTIME
from test_unbalanced_support_physical import (
    DummyOwnership, FakeSchedulePhysicalClient, RecordingAcquisitionControl,
    _make_physical_service, _seed_zero_schedule,
)


def _start_control_service(tmp_path, *, with_template=True):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "physical-command-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    if with_template:
        template_path.write_text(json.dumps({
            "gateway_channel": "inverter_1",
            "gateway_address": "127.0.0.1",
            "gateway_port": 18080,
            "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
            "command_token_file": str(tmp_path / "command.token"),
        }))
        template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    manager.physical_post_write_wait_s = 0.0
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    runtime.ownership = DummyOwnership()
    acquisition_control = RecordingAcquisitionControl()
    runtime.controls[home.id] = acquisition_control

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

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    return {
        "url": f"http://127.0.0.1:{result['port']}/",
        "stop": stop,
        "home": home, "lab": lab, "production": production,
        "runtime": runtime, "manager": manager,
        "auth_path": auth_path, "fake_client": fake_client,
        "acquisition_control": acquisition_control,
    }


def _open_control_workspace(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
    page.locator("#control-open").wait_for(state="visible", timeout=10000)
    page.locator("#control-open").click()
    drawer = page.locator('[data-drawer="control"]')
    drawer.wait_for(state="visible", timeout=10000)
    page.locator("#control-settings-card").wait_for(state="visible", timeout=10000)
    page.wait_for_function(
        "() => !['Loading', 'Loading…'].includes(document.getElementById('control-status-badge')?.textContent?.trim())",
        timeout=15000)
    return drawer


def test_inverter_control_workspace_layout_no_duplicate_controls_and_advanced(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1600, "height": 950})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                drawer = _open_control_workspace(page, service)
                # Dedicated button + full-width workspace.
                assert page.locator("#control-open").is_visible()
                box = drawer.bounding_box()
                assert box["width"] >= 1500
                # Clean primary controls: large slider, numeric input, Apply buttons.
                slider = page.locator("#control-bup-slider")
                assert slider.get_attribute("type") == "range"
                assert slider.get_attribute("min") == "0"
                assert slider.get_attribute("max") == "400"
                assert slider.is_disabled()
                number = page.locator("#control-bup-number")
                assert number.get_attribute("max") == "400"
                assert number.is_disabled()
                assert page.locator("#control-bup-apply").is_disabled()
                assert page.locator("#control-mode-apply").is_disabled()
                assert page.locator("#control-restore-finish").is_disabled()
                assert page.locator("#control-authorize-start").is_disabled()
                # Actual settings alongside adjustable values.
                main_text = page.locator("#control-body").inner_text().lower()
                for expected in ("actual physical mode", "verified setting",
                                 "actual inverter bup", "gdes (fixed 0 w)",
                                 "blo (fixed 0 w)"):
                    assert expected in main_text
                # Live measurements and graphs alongside controls.
                assert page.locator("#control-live-grid [data-control-live]").count() >= 15
                assert page.locator("#control-power-plot").is_visible()
                assert page.locator("#control-phase-plot").is_visible()
                page.wait_for_function("""() => document.querySelectorAll(
                    '#control-power-plot path.control-chart-series, #control-power-plot circle').length > 0""",
                    timeout=8000)
                # Advanced content is moved into one separate collapsible section.
                advanced = page.locator("#control-advanced")
                assert advanced.count() == 1
                assert page.locator("#control-advanced-parameter-table").is_hidden()
                advanced.locator("summary").click()
                page.locator("#control-advanced-parameter-body "
                             'tr[data-control-parameter="bup_w"]').wait_for(
                    state="visible", timeout=10000)
                readiness = page.locator("#control-advanced-readiness").inner_text()
                assert "Overall readiness" in readiness
                assert "Command-specific" not in readiness or "operating_mode_selection" in readiness
                restrictions = page.locator("#control-advanced-restrictions").inner_text()
                assert "Exact unresolved restrictions" in restrictions
                assert page.locator("#control-advanced-event-table").count() == 1
                assert "protocol" in page.locator("#control-advanced-session").inner_text().lower()
                # Advanced raw register readback is present for actual parameters.
                bup_row = page.locator('#control-advanced-parameter-body '
                                       'tr[data-control-parameter="bup_w"]')
                assert "raw" in bup_row.inner_text().lower()
                # EMS research workspace no longer duplicates control workflows.
                page.locator('[data-drawer="control"] [data-close]').click()
                page.locator("#ems-open").click()
                page.locator('[data-drawer="ems"]').wait_for(state="visible", timeout=10000)
                ems = page.locator('[data-drawer="ems"]')
                assert ems.locator("input[type=range]").count() == 0
                assert page.locator("#manual-bup-slider").count() == 0
                assert page.locator("#ems-control-parameter-body").count() == 0
                assert page.locator("#ems-readiness-state").count() == 0
                assert not errors, errors
                page.screenshot(path="/tmp/opencode/inverter-control-synthetic.png", full_page=True)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_inverter_control_browser_authorized_manual_workflow_simulated(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1600, "height": 950})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                assert not service["auth_path"].exists()
                # Operator independently authorizes bounded session in the UI.
                page.locator("#control-confirm-onsite").check()
                page.locator("#control-confirm-shutdown").check()
                page.locator("#control-confirm-write").check()
                page.locator("#control-auth-max-commands").fill("8")
                page.locator("#control-auth-duration").fill("600")
                page.locator("#control-auth-validity").fill("300")
                assert page.locator("#control-authorize-start").is_enabled()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => {
                  const badge = document.getElementById('control-status-badge');
                  const state = document.getElementById('control-session-state');
                  return badge?.textContent?.trim() === 'Session active' &&
                         /Session: active/.test(state?.textContent || '');
                }""", timeout=20000)
                assert service["auth_path"].exists()
                assert service["auth_path"].stat().st_mode & 0o077 == 0
                assert service["acquisition_control"].control_hold["active"] is True
                assert service["fake_client"].writes == []
                # Controls become active; live refresh continues.
                assert page.locator("#control-mode-select").is_enabled()
                assert page.locator("#control-bup-slider").is_enabled()
                assert page.locator("#control-bup-apply").is_enabled()
                assert page.locator("#control-restore-finish").is_enabled()
                assert "Authorization ACTIVE" in page.locator(
                    "#control-authorization-summary").inner_text()
                assert "1/8" not in page.locator("#control-budget-state").inner_text()

                # Apply Passive mode.
                page.locator("#control-mode-select").select_option("3")
                page.locator("#control-mode-apply").click()
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert "3" in page.locator("#control-mode-verified").inner_text()
                assert "2/8" not in page.locator("#control-budget-state").inner_text()

                # Apply Bup 120 W via large slider/numeric input + Apply.
                page.locator("#control-bup-number").fill("120")
                page.locator("#control-bup-number").dispatch_event("input")
                assert page.locator("#control-bup-slider").input_value() == "120"
                page.locator("#control-bup-apply").click()
                page.wait_for_function("""() => /Bup 120 W applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 120])]
                assert "120" in page.locator("#control-bup-verified").inner_text()
                assert "Restoration REQUIRED" in page.locator(
                    "#control-restoration-state").inner_text()
                # Live values and graphs update after the command.
                assert page.locator("#control-live-grid [data-control-live]").count() >= 15
                # Session termination with unrestored settings is refused.
                refused = page.evaluate("""async () => {
                  const response = await fetch('/api/v1/ems/devices/inverter_home/control/session/end',
                    {method:'POST', credentials:'same-origin',
                     headers:{'Content-Type':'application/json'}, body:'{}'});
                  return await response.json();
                }""")
                assert refused["request_status"] == "failure"
                assert refused["error_category"] == "unrestored_settings"
                assert service["acquisition_control"].control_hold["active"] is True

                # One Restore and finish button restores, verifies, ends and revokes.
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes[-2:] == [
                    (0x1187, [0, 0, 0, 0, 0, 0]), (0x1110, [0])]
                assert not service["auth_path"].exists()
                assert service["acquisition_control"].control_hold["active"] is False
                page.wait_for_function("""() => {
                  const badge = document.getElementById('control-status-badge');
                  return badge?.textContent?.trim() === 'Locked';
                }""", timeout=15000)
                assert page.locator("#control-authorize-start").is_visible()
                assert page.locator("#control-authorize-start").is_disabled()
                assert page.locator("#control-auth-form").is_visible()
                assert page.locator("#control-bup-slider").is_disabled()
                assert page.locator("#control-restore-finish").is_disabled()
                # Audit markers are available in the advanced section only.
                page.locator("#control-advanced summary").click()
                events_text = page.locator("#control-advanced-event-body").inner_text()
                assert "physical_command_completed" in events_text
                assert "session" in events_text.lower()
                # Authorization confirmations must be checked again for a new session.
                assert not page.locator("#control-confirm-onsite").is_checked()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
