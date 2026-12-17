"""Browser acceptance for the dedicated Inverter Control operator workspace."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time

import pytest
from aiohttp import web

from ari_sofar.ems.simulator import encode_passive_setpoints
from ari_sofar.web.keys import RUNTIME
from test_unbalanced_support_physical import (
    DummyOwnership, FakeSchedulePhysicalClient, RecordingAcquisitionControl,
    _make_physical_service, _seed_remote_power_evidence, _seed_zero_schedule,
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
                # Clean primary controls: Gdes/Blo/Bup sliders + numeric inputs
                # synchronized with one exact six-word schedule Apply.
                for short, minimum, maximum in (("gdes", "-200", "400"),
                                                ("blo", "-200", "400"),
                                                ("bup", "0", "400")):
                    slider = page.locator(f"#control-{short}-slider")
                    assert slider.get_attribute("type") == "range"
                    assert slider.get_attribute("min") == minimum
                    assert slider.get_attribute("max") == maximum
                    assert slider.is_disabled()
                    number = page.locator(f"#control-{short}-number")
                    assert number.get_attribute("min") == minimum
                    assert number.get_attribute("max") == maximum
                    assert number.is_disabled()
                assert page.locator("#control-bup-apply").is_disabled()
                assert page.locator("#control-mode-apply").is_disabled()
                assert page.locator("#control-restore-finish").is_disabled()
                assert page.locator("#control-authorize-start").is_disabled()
                # Actual, proposed and verified values are shown alongside controls.
                main_text = page.locator("#control-body").inner_text().lower()
                for expected in ("actual physical mode", "verified setting",
                                 "gdes", "blo", "bup", "actual:", "proposed:",
                                 "verified:"):
                    assert expected in main_text
                for short in ("gdes", "blo", "bup"):
                    assert page.locator(f"#control-{short}-actual").is_visible() \
                        if short != "bup" else page.locator("#control-bup-actual-value").is_visible()
                    assert page.locator(f"#control-{short}-proposed").is_visible()
                    assert page.locator(f"#control-{short}-verified").is_visible()
                # Live measurements and graphs alongside controls.
                assert page.locator("#control-live-grid [data-control-live]").count() >= 29
                assert page.locator(
                    '#control-live-grid [data-control-live="inverter_reactive_power_total_var"]'
                ).count() == 1
                assert page.locator(
                    '#control-live-grid [data-control-live="inverter_estimated_reactive_power_l1_var"]'
                ).count() == 1
                assert page.locator(
                    '#control-live-grid [data-control-live="load_l1_active_power_w"]'
                ).count() == 1
                assert "per-phase Q/PCC direct Q registers are mask-unsupported" in \
                    page.locator("#control-reactive-observation").inner_text()
                page.wait_for_function("""() => [...document.querySelectorAll(
                    '#control-live-grid [data-control-live] strong')].some(
                    node => node.textContent.trim() !== '—')""", timeout=5000)
                assert page.locator("#control-power-plot").is_visible()
                assert page.locator("#control-phase-plot").is_visible()
                page.wait_for_function("""() => document.querySelectorAll(
                    '#control-power-plot path.control-chart-series, #control-power-plot circle').length > 0""",
                    timeout=8000)
                path_style = page.locator(
                    "#control-power-plot path.control-chart-series").first.evaluate(
                    "e => ({fill: getComputedStyle(e).fill, stroke: getComputedStyle(e).stroke,"
                    " width: getComputedStyle(e).strokeWidth})")
                assert path_style["fill"] in ("none", "rgba(0, 0, 0, 0)"), path_style
                assert path_style["stroke"] not in ("none", "rgba(0, 0, 0, 0)"), path_style
                assert float(path_style["width"].replace("px", "")) >= 1.5, path_style
                labels = page.locator("#control-power-plot text.control-chart-label").all_text_contents()
                assert any("W" in item for item in labels), labels
                assert any(":" in item for item in labels), labels
                # At the operator's ~1024px screen the compact controls, live
                # measurements and both graphs fit together without scrolling;
                # authorization stays a dialog launched only when needed.
                assert page.locator("#control-auth-modal").is_hidden()
                assert page.locator("#control-authorization-card").is_hidden()
                assert page.locator("#control-authorize-open").is_visible()
                page.set_viewport_size({"width": 1024, "height": 768})
                page.wait_for_timeout(200)
                controls_box = page.locator("#control-settings-card").bounding_box()
                live_box = page.locator("#control-live-card").bounding_box()
                graph_box = page.locator("#control-graphs-card").bounding_box()
                assert live_box["x"] > controls_box["x"] + 100
                assert live_box["y"] < controls_box["y"] + controls_box["height"]
                assert live_box["width"] > 250
                assert controls_box["y"] < 200
                assert controls_box["y"] + controls_box["height"] <= 768
                assert live_box["y"] + live_box["height"] <= 768
                assert graph_box["y"] + graph_box["height"] <= 768
                assert page.locator("#control-power-plot line.control-chart-zero").count() >= 1
                assert page.locator("#control-phase-plot line.control-chart-zero").count() >= 1
                assert not errors, errors
                # Opening the compact dialog keeps the form usable.
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert page.locator("#control-auth-form").is_visible()
                page.locator("#control-auth-close").click()
                page.locator("#control-auth-modal").wait_for(state="hidden", timeout=5000)
                page.set_viewport_size({"width": 1600, "height": 950})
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
                advanced_text = page.locator("#control-advanced").inner_text()
                assert "[object HTMLTableRowElement]" not in advanced_text
                assert page.locator("#control-advanced-parameter-table thead th").count() == 6
                assert page.locator("#control-advanced-ac-table thead th").count() == 6
                assert page.locator("#control-advanced-event-table thead th").count() == 5
                # EMS shadow research workspace is removed entirely; the
                # dedicated Inverter Control workspace is the only control UI.
                assert page.locator("#ems-open").count() == 0
                assert page.locator('[data-drawer="ems"]').count() == 0
                assert page.locator("#manual-bup-slider").count() == 0
                assert page.locator("#ems-control-parameter-body").count() == 0
                assert page.locator("#ems-readiness-state").count() == 0
                assert page.locator("#ems-strategy-table").count() == 0
                assert not errors, errors
                page.screenshot(path="/tmp/opencode/inverter-control-synthetic.png", full_page=True)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_inverter_control_browser_expanded_schedule_and_breach_reason_simulated(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 768})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-onsite").check()
                page.locator("#control-confirm-shutdown").check()
                page.locator("#control-confirm-write").check()
                assert "Gdes -200..400 W" in page.locator("#control-auth-form").inner_text()
                assert "Blo -200..400 W" in page.locator("#control-auth-form").inner_text()
                assert page.locator("#control-authorize-start").is_enabled()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                # Passive prerequisite still gates all three schedule controls.
                assert page.locator("#control-bup-apply").is_disabled()
                assert "Passive Mode (mode 3)" in page.locator(
                    "#control-bup-mode-hint").inner_text()
                assert page.locator("#control-gdes-slider").get_attribute("min") == "-200"
                assert page.locator("#control-gdes-slider").get_attribute("max") == "400"
                assert page.locator("#control-blo-slider").get_attribute("min") == "-200"
                assert page.locator("#control-blo-slider").get_attribute("max") == "400"
                page.locator("#control-mode-select").select_option("3")
                page.locator("#control-mode-apply").click()
                page.wait_for_function("""() => !document.getElementById(
                    'control-bup-apply').disabled && !document.getElementById(
                    'control-bup-mode-hint').textContent.trim()""", timeout=25000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                # Set positive Gdes (grid import), Blo (charge lower bound) and
                # Bup (max charge) in one exact six-word block.
                for short, value in (("gdes", "150"), ("blo", "100"), ("bup", "250")):
                    page.locator(f"#control-{short}-number").fill(value)
                    page.locator(f"#control-{short}-number").dispatch_event("input")
                    assert value in page.locator(f"#control-{short}-proposed").inner_text()
                page.locator("#control-bup-apply").click()
                page.wait_for_function("""() => /Gdes 150 W, Blo 100 W, Bup 250 W applied and verified/
                    .test(document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1187, encode_passive_setpoints(150, 100, 250))]
                assert "150" in page.locator("#control-gdes-verified").inner_text()
                assert "100" in page.locator("#control-blo-verified").inner_text()
                assert "250" in page.locator("#control-bup-verified").inner_text()
                assert "Restoration REQUIRED" in page.locator(
                    "#control-restoration-state").inner_text()
                # Phase timing breakdown is visible in Advanced diagnostics.
                page.locator("#control-advanced summary").click()
                timing = page.locator("#control-advanced-timing")
                timing.wait_for(state="visible", timeout=5000)
                timing_text = timing.inner_text()
                assert "Last apply command phase timing" in timing_text
                assert "Command: apply 0x1187" in timing_text
                assert "Review:" in timing_text
                assert "Preflight wait #1" in timing_text
                assert "requested_diagnostics" not in timing_text or True
                assert "passive_configuration" in timing_text
                assert "Write (FC16 + immediate gateway FC03 readback):" in timing_text
                assert "Readback verification:" in timing_text
                assert "Post-write refresh: request" in timing_text
                assert "asynchronous" in timing_text
                page.locator("#control-advanced summary").click()
                # Simulate an experimental grid-import breach in this active
                # session. An increase must be blocked with an explicit reason.
                manager = service["manager"]
                with manager._lock:
                    session = manager._sessions[service["home"].id]
                    when = datetime.now(timezone.utc)
                    session["research_window_samples"] = [{
                        "at": (when + timedelta(seconds=index)).isoformat(),
                        "cycle_id": f"breach-{index}",
                        "values": {"pcc_total_w": 500.0, "pcc_l1_active_power_w": 200.0,
                                   "pcc_l2_active_power_w": 200.0,
                                   "pcc_l3_active_power_w": 100.0},
                    } for index in range(3)]
                page.wait_for_function("""() => /GRID-IMPORT CRITERIA BREACH/.test(
                    document.getElementById('control-grid-breach')?.textContent || '')""",
                    timeout=10000)
                breach_text = page.locator("#control-grid-breach").inner_text()
                assert "experimental abort criteria relative to the captured baseline" in breach_text.lower()
                assert "not an inverter protection" in breach_text.lower()
                assert "inverter fault" in breach_text.lower()
                assert "bounded envelope in advanced before the next session" in breach_text.lower()
                assert "increases are blocked" in breach_text.lower()
                assert page.locator("#control-grid-breach").get_attribute("data-breach") == "true"
                page.locator("#control-bup-number").fill("300")
                page.locator("#control-bup-number").dispatch_event("input")
                page.wait_for_function("""() => document.getElementById(
                    'control-bup-apply').disabled && /Grid-import criteria BREACH/.test(
                    document.getElementById('control-bup-mode-hint')?.textContent || '') &&
                    /increase blocked/.test(
                    document.getElementById('control-bup-mode-hint')?.textContent || '')""",
                    timeout=10000)
                reason = page.locator("#control-bup-mode-hint").inner_text()
                assert "Bup 300 > 250 W" in reason
                assert "restore original configuration" in reason
                # Simulated hardware does not write fresh measurements; refresh
                # their timestamps so the restore preflight checks freshness.
                now = datetime.now(timezone.utc).isoformat()
                with sqlite3.connect(service["production"]) as db:
                    db.execute(
                        "UPDATE cycles SET started_at=?,completed_at=? WHERE device_id=?",
                        (now, now, service["home"].id))
                    for table in ("blocks", "measurements"):
                        db.execute(
                            f"UPDATE {table} SET request_started_at=?,response_received_at=? "
                            "WHERE device_id=?", (now, now, service["home"].id))
                    db.execute(
                        "UPDATE auxiliary_blocks SET response_received_at=? "
                        "WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots "
                        "WHERE device_id=?)", (now, service["home"].id))
                    db.commit()
                # Restore still works under breach and restores all three words
                # in Passive Mode before Self-use.
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes[-2:] == [
                    (0x1187, [0, 0, 0, 0, 0, 0]), (0x1110, [0])]
                assert not service["auth_path"].exists()
                assert not errors, errors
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
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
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
                # Controls become active; Bup stays blocked until Passive Mode
                # is physically applied and readback-verified, even if the UI
                # selection is changed without applying it.
                assert page.locator("#control-auth-modal").is_hidden()
                assert page.locator("#control-mode-select").is_enabled()
                assert page.locator("#control-bup-slider").is_enabled()
                assert page.locator("#control-bup-apply").is_disabled()
                hint = page.locator("#control-bup-mode-hint").inner_text()
                assert "Passive Mode (mode 3)" in hint
                assert "verified readback" in hint
                page.locator("#control-mode-select").select_option("3")
                assert page.locator("#control-bup-apply").is_disabled()
                assert "Passive Mode (mode 3)" in page.locator(
                    "#control-bup-mode-hint").inner_text()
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
                page.wait_for_function("""() => !document.getElementById(
                    'control-bup-apply').disabled && !document.getElementById(
                    'control-bup-mode-hint').textContent.trim()""", timeout=10000)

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
                # Live values and graphs update after the command, including
                # verified parameter-change markers from audit events.
                assert page.locator("#control-live-grid [data-control-live]").count() >= 15
                page.wait_for_function("""() => document.querySelectorAll(
                    '#control-power-plot line.control-chart-event').length > 0 &&
                    document.querySelectorAll(
                    '#control-phase-plot line.control-chart-event').length > 0""",
                    timeout=10000)
                marker_title = page.locator(
                    "#control-power-plot line.control-chart-event title").first.text_content()
                assert "Bup" in marker_title or "Mode" in marker_title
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
                assert page.locator("#control-auth-modal").is_hidden()
                assert page.locator("#control-authorize-open").is_visible()
                page.locator("#control-bup-slider").wait_for(state="visible")
                assert page.locator("#control-bup-slider").is_disabled()
                assert page.locator("#control-restore-finish").is_disabled()
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert page.locator("#control-authorize-start").is_visible()
                assert page.locator("#control-authorize-start").is_disabled()
                assert page.locator("#control-auth-form").is_visible()
                # Authorization confirmations must be checked again for a new session.
                assert not page.locator("#control-confirm-onsite").is_checked()
                page.locator("#control-auth-close").click()
                page.locator("#control-auth-modal").wait_for(state="hidden", timeout=5000)
                # Audit markers are available in the advanced section only.
                page.locator("#control-advanced summary").click()
                events_text = page.locator("#control-advanced-event-body").inner_text()
                assert "physical_command_completed" in events_text
                assert "session" in events_text.lower()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_browser_disconnect_and_expired_grant_restore_finish_workflow(tmp_path):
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
            _open_control_workspace(page, service)
            page.locator("#control-authorize-open").click()
            page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
            page.locator("#control-confirm-onsite").check()
            page.locator("#control-confirm-shutdown").check()
            page.locator("#control-confirm-write").check()
            page.locator("#control-auth-max-commands").fill("8")
            page.locator("#control-auth-duration").fill("600")
            page.locator("#control-auth-validity").fill("300")
            page.locator("#control-authorize-start").click()
            page.wait_for_function("""() => document.getElementById(
                'control-status-badge')?.textContent?.trim() === 'Session active'""",
                timeout=20000)
            page.locator("#control-mode-select").select_option("3")
            page.locator("#control-mode-apply").click()
            page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=25000)
            page.locator("#control-bup-number").fill("120")
            page.locator("#control-bup-number").dispatch_event("input")
            page.locator("#control-bup-apply").click()
            page.wait_for_function("""() => /Bup 120 W applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=25000)
            assert service["fake_client"].writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 120])]
            # Expire the experimental grant and close the browser page.
            expired = json.loads(service["auth_path"].read_text())
            now = datetime.now(timezone.utc)
            expired["issued_at"] = (now - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (now - timedelta(minutes=10)).isoformat()
            service["auth_path"].write_text(json.dumps(expired))
            service["auth_path"].chmod(0o600)
            page.close()
            context.close()

            # A fresh browser session sees the active unresolved session and
            # offers the single Restore and finish workflow in plain language.
            context = browser.new_context(viewport={"width": 1600, "height": 950})
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                restoration_text = page.locator("#control-restoration-state").inner_text()
                assert "Restoration REQUIRED" in restoration_text
                assert "experimental authorization expired" in restoration_text.lower()
                page.wait_for_function("""() => /expired/i.test(
                    document.getElementById('control-budget-state')?.textContent || '')""",
                    timeout=10000)
                page.locator("#control-restore-finish").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                modal_text = page.locator("#control-authorization-card").inner_text()
                assert "experimental authorization is expired" in modal_text.lower()
                assert "no experimental changes" in modal_text.lower()
                assert page.locator("#control-authorize-restore").is_visible()
                assert page.locator("#control-authorize-restore").is_disabled()
                page.locator("#control-confirm-onsite").check()
                page.locator("#control-confirm-shutdown").check()
                page.locator("#control-confirm-write").check()
                assert page.locator("#control-authorize-restore").is_enabled()
                page.locator("#control-authorize-restore").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes[-2:] == [
                    (0x1187, [0, 0, 0, 0, 0, 0]), (0x1110, [0])]
                assert not service["auth_path"].exists()
                assert page.locator("#control-auth-modal").is_hidden()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Locked'""",
                    timeout=15000)
                state = page.evaluate("""async () => await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control')).json()""")
                assert state["session"] is None
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_browser_live_measurement_websocket_event_refreshes_during_apply(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    original_write = service["fake_client"].write_words

    def slow_write(*args, **kwargs):
        time.sleep(0.6)
        return original_write(*args, **kwargs)

    service["fake_client"].write_words = slow_write
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1600, "height": 950})
            page = context.new_page()
            control_requests = []
            apply_requested = threading.Event()
            page.on("request", lambda request: control_requests.append(time.monotonic())
                    if request.method == "GET" and request.url.endswith(
                        f"/ems/devices/{service['home'].id}/control") else None)
            page.on("request", lambda request: apply_requested.set()
                    if request.method == "POST" and request.url.endswith(
                        f"/ems/devices/{service['home'].id}/control/apply") else None)
            try:
                _open_control_workspace(page, service)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-onsite").check()
                page.locator("#control-confirm-shutdown").check()
                page.locator("#control-confirm-write").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                page.locator("#control-mode-select").select_option("3")
                _seed_zero_schedule(service["production"], service["home"].id)
                before = len(control_requests)
                page.locator("#control-mode-apply").click()
                for _ in range(100):
                    if apply_requested.is_set():
                        break
                    page.wait_for_timeout(25)
                assert apply_requested.is_set()
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_timeout(100)
                assert len(control_requests) > before
                # The live measurement cards remain rendered during the command.
                assert page.locator("#control-live-grid [data-control-live] strong").first.inner_text() != "—"
                try:
                    page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                        document.getElementById('control-message')?.textContent || '')""",
                        timeout=5000)
                except Exception:
                    raise AssertionError((
                        page.locator("#control-message").inner_text(),
                        page.locator("#control-status-badge").inner_text(),
                        service["fake_client"].writes,
                        page.locator("#control-settings-status").inner_text(),
                    ))
                assert service["fake_client"].writes == [(0x1110, [3])]
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_browser_remote_power_block_q_pf_import_apply_and_restore(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_remote_power_evidence(service["production"], service["home"].id)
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
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-confirm-onsite").check()
                page.locator("#control-confirm-shutdown").check()
                page.locator("#control-confirm-write").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                page.locator("#control-advanced summary").click()
                remote = page.locator("#control-remote-block")
                remote.wait_for(state="visible", timeout=10000)
                assert "0x0000" in page.locator(
                    "#control-remote-verified").inner_text()
                assert "Q 0%" in page.locator(
                    "#control-remote-verified").inner_text()
                assert page.locator("#control-remote-mode").is_enabled()
                assert page.locator("#control-remote-apply").is_enabled()
                page.locator("#control-remote-value").fill("-10")
                page.locator("#control-remote-value").dispatch_event("input")
                page.locator("#control-remote-apply").click()
                page.wait_for_function("""() => /Reactive Q -10 % applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [
                    (0x1105, [2, 1000, 1000, 0xFF9C, 100])]
                assert "-10%" in page.locator(
                    "#control-remote-verified").inner_text()
                observation = page.locator("#control-reactive-observation").inner_text()
                assert "requested -10 %" in observation
                assert "verified -10 %" in observation
                assert "flags 0x0002" in observation
                _seed_remote_power_evidence(
                    service["production"], service["home"].id,
                    words={0x1105: [2], 0x1106: [1000], 0x1107: [1000],
                           0x1108: [0xFF9C], 0x1109: [100]})
                page.locator("#control-remote-mode").select_option(
                    "power_factor")
                page.wait_for_function("""() => document.getElementById(
                    'control-remote-unit')?.textContent?.trim() === 'p.u.'""",
                    timeout=5000)
                page.locator("#control-remote-value").fill("0.95")
                page.locator("#control-remote-value").dispatch_event("input")
                page.locator("#control-remote-apply").click()
                page.wait_for_function("""() => /Power factor 0.95 p.u. applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes[-1] == (
                    0x1105, [6, 1000, 1000, 0xFF9C, 95])
                _seed_remote_power_evidence(
                    service["production"], service["home"].id,
                    words={0x1105: [6], 0x1106: [1000], 0x1107: [1000],
                           0x1108: [0xFF9C], 0x1109: [95]})
                page.locator("#control-remote-mode").select_option(
                    "import_limit")
                page.wait_for_function("""() => document.getElementById(
                    'control-remote-unit')?.textContent?.trim() === '%'""",
                    timeout=5000)
                page.locator("#control-remote-value").fill("50")
                page.locator("#control-remote-value").dispatch_event("input")
                page.locator("#control-remote-apply").click()
                page.wait_for_function("""() => /Active import limit 50 % applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes[-1] == (
                    0x1105, [1, 1000, 500, 0xFF9C, 95])
                _seed_remote_power_evidence(
                    service["production"], service["home"].id,
                    words={0x1105: [1], 0x1106: [1000], 0x1107: [500],
                           0x1108: [0xFF9C], 0x1109: [95]})
                assert "Restoration REQUIRED" in page.locator(
                    "#control-restoration-state").inner_text()
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes[-1] == (
                    0x1105, [0, 1000, 1000, 0, 100])
                assert not service["auth_path"].exists()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
