"""Browser acceptance for the integrated Inverter Control panel."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import threading
import time

import pytest
from aiohttp import web

from ari_sofar.ems.simulator import encode_passive_setpoints
from ari_sofar.web.keys import RUNTIME
from nav_helpers import open_drawer
from test_unbalanced_support_physical import (
    DummyOwnership, FakeSchedulePhysicalClient, RecordingAcquisitionControl,
    _gateway_status_rules, _make_physical_service,
    _seed_remote_power_evidence, _seed_zero_schedule,
)


def _start_control_service(tmp_path, *, with_template=True):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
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
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(device, feed_in=False))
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
    # Keep synthetic telemetry fresh while browser interactions run under
    # parallel xdist load; no production acquisition path is involved.
    stop_refresh = threading.Event()

    def refresh_loop():
        while not stop_refresh.wait(1.0):
            try:
                _refresh_control_evidence_timestamps(production, home.id)
            except Exception:
                pass

    refresh_thread = threading.Thread(target=refresh_loop, daemon=True)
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
    panel = page.locator("#inverter-control-panel")
    panel.wait_for(state="visible", timeout=10000)
    page.locator("#control-unified-overview").wait_for(state="visible", timeout=10000)
    page.wait_for_function(
        "() => !['Loading', 'Loading…'].includes(document.getElementById('control-status-badge')?.textContent?.trim())",
        timeout=15000)
    return panel


def _open_control_details(page):
    details = page.locator("#control-details-diagnostics")
    if details.count() and not details.evaluate("element => element.open"):
        details.locator(":scope > summary").click()
        page.wait_for_function(
            "() => document.getElementById('control-details-diagnostics')?.open === true",
            timeout=5000)
    return details


def _authorize_ui(page, *, max_commands="8", duration="20"):
    modal = page.locator("#control-auth-modal")
    if not modal.is_visible():
        authorize = page.locator("#control-authorize-open")
        if not authorize.is_visible():
            manual = page.locator("#ems-manual-control-open")
            if manual.count() and manual.is_visible() and manual.is_enabled():
                manual.click()
                try:
                    modal.wait_for(state="visible", timeout=5000)
                except Exception:
                    pass
        if not modal.is_visible():
            if not authorize.is_visible():
                _open_control_details(page)
            authorize.click()
    modal.wait_for(state="visible", timeout=5000)
    ack = page.locator("#control-authorize-ack")
    assert ack.is_visible() and not ack.is_checked()
    assert page.locator("#control-authorize-start").is_disabled()
    ack.check()
    page.locator("#control-auth-max-commands").fill(max_commands)
    page.locator("#control-auth-duration").fill(duration)
    assert page.locator("#control-authorize-start").is_enabled()
    page.locator("#control-authorize-start").click()
    page.wait_for_function("""() => document.getElementById(
        'control-status-badge')?.textContent?.trim() === 'Session active'""",
        timeout=20000)


def _open_auth_permissions(page):
    details = page.locator("#control-auth-advanced-permissions")
    if details.count() == 0:
        return False
    if not details.evaluate("element => element.open"):
        page.locator("#control-auth-advanced-permissions > summary").click()
        page.wait_for_function(
            "() => document.getElementById('control-auth-advanced-permissions')?.open === true",
            timeout=5000)
    return True


def _auth_scope_selected(page, selector):
    return page.locator(selector).get_attribute("aria-pressed") == "true"


def _select_mode(page, mode):
    segment = page.locator(f"#control-mode-segment-{mode}")
    segment.click()
    page.wait_for_function(
        """mode => document.getElementById(`control-mode-segment-${mode}`)
            ?.getAttribute('aria-checked') === 'true'""",
        arg=str(mode), timeout=5000)


def _open_advanced(page):
    details = page.locator("#control-advanced")
    if not details.evaluate("element => element.open"):
        page.locator("#control-advanced > summary").click()
        page.wait_for_function(
            "() => document.getElementById('control-advanced')?.open === true",
            timeout=5000)
    return details


def _confirm_control_modal(page, *, accept=True):
    modal = page.locator("#control-confirm-modal")
    modal.wait_for(state="visible", timeout=5000)
    if accept:
        page.locator("#control-confirm-action").click()
    else:
        page.locator("#control-confirm-cancel").click()
    modal.wait_for(state="hidden", timeout=5000)


def _apply_control(page, *, confirm=False):
    # Operating-mode transitions and multi-step plans present a styled
    # destination confirmation; the helper accepts that explicit modal.
    page.locator("#control-apply-changes").click()
    page.wait_for_timeout(50)
    modal = page.locator("#control-confirm-modal")
    if modal.count() and modal.is_visible():
        page.locator("#control-confirm-action").click()
        modal.wait_for(state="hidden", timeout=5000)


def _open_research(page):
    details = page.locator("#control-research-details")
    if not details.evaluate("element => element.open"):
        page.locator("#control-research-details > summary").click()
        page.wait_for_function(
            "() => document.getElementById('control-research-details')?.open === true",
            timeout=5000)
    return details


def _refresh_control_evidence_timestamps(production, device_id):
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(production) as db:
        db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE device_id=?",
                   (now, now, device_id))
        for table in ("blocks", "measurements"):
            db.execute(f"UPDATE {table} SET request_started_at=?,response_received_at=? "
                       "WHERE device_id=?", (now, now, device_id))
        db.execute("UPDATE auxiliary_blocks SET response_received_at=? "
                   "WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots "
                   "WHERE device_id=?)", (now, device_id))
        db.commit()


def test_integrated_control_quantitative_criteria_workflow_and_warning_hierarchy(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                body_text = page.locator("#control-body").inner_text()
                assert page.locator("#control-preset-card").count() == 0
                assert page.locator("#control-preset-activate").count() == 0
                assert page.locator("#control-preset-select").count() == 0
                assert "[object" not in body_text
                assert '"' not in page.locator(".control-energy-row").inner_text()
                # Passive scheduling collapses completely in Self-use instead of
                # reserving an empty adaptive-grid column.
                assert page.locator("#control-schedule-block").is_hidden()
                assert not page.locator("#control-advanced").evaluate("e => e.open")
                mode_box = page.locator("#control-settings-card").bounding_box()
                advanced_box = page.locator("#control-advanced").bounding_box()
                # Operating mode is the first control; advanced controls follow it.
                assert mode_box["y"] < advanced_box["y"]
                _open_advanced(page)
                remote_box = page.locator("#control-remote-block").bounding_box()
                assert remote_box["width"] > 400

                _authorize_ui(page)
                page.wait_for_timeout(400)
                _open_research(page)
                phases = page.locator("#control-workflow .control-phase")
                assert phases.count() == 5
                phase_text = page.locator("#control-workflow").inner_text()
                for expected in ("Baseline acquisition", "Verified application",
                                 "Settling", "Observation", "Restoration"):
                    assert expected.lower() in phase_text.lower()
                summary = page.locator("#control-workflow-summary").inner_text()
                assert "Baseline captured" in summary and "samples" in summary
                assert page.locator(".control-criteria-table tbody tr").count() == 9
                assert not page.locator("#control-criteria-details").evaluate("e => e.open")
                for summary_id in ("control-summary-now", "control-summary-rolling",
                                   "control-summary-additional", "control-summary-battery",
                                   "control-summary-observation", "control-summary-pv",
                                   "control-summary-load", "control-summary-criteria"):
                    assert page.locator(f"#{summary_id}").inner_text().strip()
                page.locator("#control-criteria-details > summary").click()
                assert "baseline phase" in page.locator(
                    "#control-criteria-rows").inner_text().lower()
                # Neutral experimental difference uses no actionable warning
                # styling; the restoration note keeps explicit difference text.
                _open_control_details(page)
                assert "differs" in page.locator("#control-restoration-state").inner_text()
                assert page.locator("#control-restoration-state").get_attribute(
                    "data-actionable") == "false"
                # Research baseline recapture is beside the workflow, not hidden
                # in a diagnostics/advanced panel.
                page.locator("#control-baseline-recapture").click()
                page.wait_for_function("""() => /Research baseline recaptured/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=10000)
                state_after_capture = page.evaluate("""async () => await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control')).json()""")
                envelope = state_after_capture["manual_research"][
                    "grid_import_criteria"]["envelope"]
                assert "baseline_window_duration_s" in envelope
                assert envelope["baseline_sample_count"] >= 1
                # The optional Baseline comparison in Measurement History is
                # reachable from controls and feeds the reactive baseline/Δ
                # presentation without claiming a power base.
                page.wait_for_timeout(1100)
                page.locator("#baseline-strip > summary").click()
                page.locator("#baseline-capture").click()
                page.wait_for_function("""() => /Baseline Q:/.test(
                    document.getElementById('control-remote-actual')?.textContent || '')""",
                    timeout=5000)
                actual_q = page.locator("#control-remote-actual").inner_text()
                assert "Measured inverter Q total" in actual_q
                assert "Baseline Q:" in actual_q
                assert "Δ from baseline" in actual_q
                assert "reported sign" in actual_q and "Command % sign" in actual_q
                assert "power base not established" in actual_q.lower()
                assert "10 kVA" not in actual_q and "assumes" not in actual_q

                # Fine 0.1 % resolution validation and desired/verified target.
                _open_advanced(page)
                page.locator("#control-remote-value").fill("0.15")
                page.locator("#control-remote-value").dispatch_event("input")
                page.wait_for_function("""() => /resolution is 0.1 %/.test(
                    document.getElementById('control-apply-reason')?.textContent || '')""",
                    timeout=5000)
                assert page.locator("#control-apply-changes").is_disabled()
                assert service["fake_client"].writes == []
                page.locator("#control-remote-value").fill("-2.3")
                page.locator("#control-remote-value").dispatch_event("input")
                page.wait_for_function("""() => /Desired Q target.*-2.3 %/.test(
                    document.getElementById('control-remote-proposed')?.textContent || '')""",
                    timeout=5000)
                page.locator("#control-remote-technical > summary").click()
                assert "0x1105" in page.locator("#control-remote-technical-body").inner_text()
                assert "Raw proposed Q: -23" in page.locator(
                    "#control-remote-technical-body").inner_text()
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                _apply_control(page)
                page.wait_for_function("""() => /Reactive Q -2.3 % applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                message = page.locator("#control-message").inner_text()
                assert "{" not in message and "match=" not in message
                assert "raw" not in page.locator("#control-remote-verified").inner_text().lower()
                assert "Q -2.3 %" in page.locator("#control-remote-verified").inner_text()
                assert "Last verified" in page.locator("#control-workflow-summary").inner_text()
                if not page.locator("#control-criteria-details").evaluate("e => e.open"):
                    page.locator("#control-criteria-details > summary").click()
                criteria_text = page.locator("#control-criteria-rows").inner_text()
                assert "baseline phase" not in criteria_text.lower()
                assert "within threshold" in criteria_text.lower() or \
                    "awaiting samples" in criteria_text.lower()

                # Quantitative breach, interval, baseline and first-exceeded time.
                manager = service["manager"]
                with manager._lock:
                    session = manager._sessions[service["home"].id]
                    when = datetime.now(timezone.utc)
                    session["research_window_samples"] = [{
                        "at": (when + timedelta(seconds=index)).isoformat(),
                        "cycle_id": f"breach-{index}",
                        "values": {"pcc_total_w": 500.0,
                                   "pcc_l1_active_power_w": 200.0,
                                   "pcc_l2_active_power_w": 200.0,
                                   "pcc_l3_active_power_w": 100.0},
                    } for index in range(3)]
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => /above strict reference/.test(
                    document.getElementById('control-summary-criteria')?.parentElement?.textContent
                    || '')""", timeout=10000)
                assert page.locator("#control-grid-breach").is_hidden()
                assert page.locator("#control-warning-banner").is_hidden()
                if not page.locator("#control-criteria-details").evaluate("e => e.open"):
                    page.locator("#control-criteria-details > summary").click()
                row = page.locator(
                    ".control-criteria-table tr[data-code='grid_import_total_rolling3']")
                assert row.get_attribute("data-violation") == "informational_above_reference"
                assert "informational (not blocking)" in row.inner_text().lower()
                assert "first observed" in row.inner_text()
                assert page.locator("#control-restoration-state").get_attribute(
                    "data-actionable") == "false"

                # Historical-only observation after returning within references.
                with manager._lock:
                    session = manager._sessions[service["home"].id]
                    later = datetime.now(timezone.utc) + timedelta(seconds=10)
                    session["research_window_samples"] = [{
                        "at": (later + timedelta(seconds=index)).isoformat(),
                        "cycle_id": f"within-{index}",
                        "values": {"pcc_total_w": 0.0,
                                   "pcc_l1_active_power_w": 0.0,
                                   "pcc_l2_active_power_w": 0.0,
                                   "pcc_l3_active_power_w": 0.0},
                    } for index in range(3)]
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => document.querySelector(
                    ".control-criteria-table tr[data-code='grid_import_total_rolling3']")
                    ?.dataset.violation === 'informational_historical'""", timeout=10000)
                historical = page.locator(
                    ".control-criteria-table tr[data-code='grid_import_total_rolling3']")
                assert "previously above reference" in historical.inner_text().lower()
                assert "cleared" in historical.inner_text().lower()

                # Uncertain physical writes become prominent critical alerts.
                with manager._lock:
                    session = manager._sessions[service["home"].id]
                    session["last_apply"] = {
                        "request_status": "failure",
                        "status": "PHYSICAL_WRITE_OUTCOME_UNKNOWN",
                        "outcome_unknown": True,
                        "physical_transmission": True,
                        "executed": True,
                        "message": "synthetic uncertain write outcome",
                    }
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => /Uncertain physical write/.test(
                    document.getElementById('control-critical-alerts')?.textContent || '')""",
                    timeout=10000)
                assert not page.locator("#control-critical-alerts").is_hidden()
                assert page.locator("#control-status-badge").text_content().strip() == \
                    "Critical alert"
                assert page.locator("#control-status-badge").get_attribute(
                    "data-state") == "danger"
                assert "[object" not in page.locator("#control-body").inner_text()
                assert not errors, errors
                page.screenshot(path=str(tmp_path / "integrated-instrument-quantitative.png"),
                                full_page=True)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_integrated_control_panel_keeps_main_instrument_and_removes_duplicates(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                assert page.locator('[data-drawer="control"]').count() == 0
                assert page.locator("#inverter-control-panel").is_visible()
                assert page.locator("#control-open").get_attribute("aria-expanded") == "true"
                # The original main instrument remains visible and functional.
                assert page.locator(".ac-section").is_visible()
                assert page.locator("#ac-matrices").is_visible()
                assert page.locator("#pv-measurements").is_visible()
                assert page.locator("#battery-measurements").is_visible()
                assert page.locator("#internal-bus-value").is_visible()
                assert page.locator("#pq-plot").is_visible()
                assert page.locator("#history-plot").is_visible()
                assert page.locator(".ac-section #baseline-strip").count() == 0
                assert page.locator(".history-panel #baseline-strip").count() == 1
                assert not page.locator("#baseline-strip").evaluate("e => e.open")
                assert page.locator("#baseline-capture").is_hidden()
                assert page.locator("#baseline-comparison").is_hidden()
                # The compact control workspace keeps four live active-power
                # totals and the response chart visible; detailed research and
                # advanced controls are collapsible.
                assert page.locator(".control-live-grid").count() == 1
                assert page.locator("#control-live-strip").is_visible()
                assert page.locator(".control-live-grid .control-metric").count() == 4
                assert page.locator("#control-response-card").is_visible()
                assert page.locator("#control-advanced").count() == 1
                assert not page.locator("#control-advanced").evaluate("e => e.open")
                assert page.locator("#control-advanced > summary").is_visible()
                # Controls are directly accessible and organized by function.
                for selector in ("#control-mode-segmented", "#control-apply-changes",
                                 "#control-discard-changes", "#control-remote-value",
                                 "#control-reactive-slider"):
                    assert page.locator(selector).count() == 1
                assert page.locator("#control-mode-segment-0").is_visible()
                assert page.locator("#control-mode-segment-3").is_visible()
                assert page.locator("#control-mode-segment-4").is_visible()
                # Operating mode is the first control and actual verified mode
                # is prominent. Only mode-applicable commissioned controls are
                # mixed into normal operation.
                assert page.locator("#control-settings-card").is_visible()
                assert page.locator("#control-mode-actual").inner_text().strip() == "Self-use (0)"
                assert [item.get_attribute("value") for item in
                        page.locator("#control-mode-select option").all()] == ["0", "3", "4"]
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-discard-changes").is_disabled()
                _open_advanced(page)
                assert "Reactive power target" in page.locator("#control-remote-block").inner_text()
                assert [item.get_attribute("value") for item in
                        page.locator("#control-remote-mode option").all()] == [
                            "reactive_q", "power_factor", "export_limit", "import_limit"]
                assert page.locator("#control-remote-apply").is_disabled()
                # Commissioned PF/output/input overview rows live in the normal
                # AC regulation block, not in Commissioning.
                assert page.locator("#control-remote-block .control-prepared-row").count() == 3
                assert page.locator("#control-commissioning .control-prepared-row").count() == 0
                assert page.locator("#control-feed-in-block").is_visible()
                # Unresolved functions remain inside the collapsed Commissioning section.
                assert not page.locator("#control-commissioning").evaluate("e => e.open")
                page.locator("#control-commissioning > summary").click()
                assert "Awaiting physical commissioning" in page.locator(
                    "#control-commissioning-functions").inner_text()
                assert page.locator("#control-pf-value").inner_text() == "1.00"
                # Self-use hides Passive scheduling completely; no warning wall.
                assert page.locator("#control-schedule-block").is_hidden()
                assert page.locator("#control-schedule-body").is_hidden()
                assert page.locator("#control-bup-mode-hint").inner_text() == ""
                # Authorization stays in a compact dialog.
                assert page.locator("#control-auth-modal").is_hidden()
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert page.locator("#control-auth-form").is_visible()
                page.locator("#control-auth-close").click()
                page.locator("#control-auth-modal").wait_for(state="hidden", timeout=5000)
                # Existing themes remain available.
                theme_before = page.locator("html").get_attribute("data-theme")
                page.locator("#theme-toggle").click()
                assert page.locator("html").get_attribute("data-theme") != theme_before
                page.locator("#theme-toggle").click()
                # Optional Baseline comparison captures timestamped window,
                # shows active state, and clears back to inactive without cards.
                page.wait_for_timeout(1200)
                page.locator("#baseline-strip > summary").click()
                assert page.locator("#baseline-capture").inner_text().strip() == "Capture"
                assert page.locator("#baseline-clear").inner_text().strip() == "Clear"
                assert "not captured" in page.locator("#baseline-state").inner_text().lower()
                page.locator("#baseline-capture").click()
                page.locator("#baseline-comparison .baseline-card").first.wait_for(
                    state="visible", timeout=5000)
                assert page.locator("#baseline-comparison .baseline-card").count() == 14
                assert "Baseline" in page.locator("#baseline-status").inner_text()
                assert page.locator("#baseline-capture").inner_text().strip() == "Recapture"
                assert "active" in page.locator("#baseline-state").inner_text().lower()
                assert page.locator("#baseline-strip").get_attribute("data-active") == "true"
                page.locator("#baseline-clear").click()
                assert page.locator("#baseline-comparison").is_hidden()
                assert page.locator("#baseline-comparison .baseline-card").count() == 0
                assert page.locator("#baseline-capture").inner_text().strip() == "Capture"
                assert "not captured" in page.locator("#baseline-state").inner_text().lower()
                assert page.locator("#baseline-strip").get_attribute("data-active") == "false"
                # History offers short windows and signed LOAD group.
                groups = page.locator("#history-group option").all_text_contents()
                assert any("Signed AC LOAD" in item for item in groups)
                windows = page.locator("#history-window option").all_text_contents()
                assert "30 s" in windows and "1 min" in windows and "5 min" in windows
                # Main measurements remain visible below the integrated panel.
                panel_box = page.locator("#inverter-control-panel").bounding_box()
                ac_box = page.locator(".ac-section").bounding_box()
                assert panel_box["y"] + panel_box["height"] <= ac_box["y"] + 2
                assert ac_box["y"] < 1024
                assert not errors, errors
                page.screenshot(path=str(tmp_path / "integrated-instrument.png"), full_page=True)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_integrated_control_passive_schedule_breach_and_restore_simulated(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                assert page.locator("#control-auth-modal").is_hidden()
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-schedule-body").is_hidden()
                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert page.locator("#control-schedule-body").is_visible()
                # Passive controls stay compact enough to keep live AC/PCC
                # measurements readable in the same 1024×1024 viewport.
                assert page.locator("#ac-keys").evaluate(
                    "e => e.getBoundingClientRect().bottom") <= 1024
                assert page.locator("td[data-channel=pcc_active_power_l1]").evaluate(
                    "e => e.getBoundingClientRect().bottom") <= 1024
                page.wait_for_function("""() => !document.getElementById(
                    'control-bup-number').disabled""", timeout=10000)
                for short, value in (("gdes", "150"), ("blo", "100"), ("bup", "250")):
                    page.locator(f"#control-{short}-number").fill(value)
                    page.locator(f"#control-{short}-number").dispatch_event("input")
                page.wait_for_function(
                    """() => {
                        const text = document.getElementById('control-pending-summary')
                            ?.textContent || '';
                        return text.includes('150 W') && text.includes('100 W')
                            && text.includes('250 W')
                            && !document.getElementById('control-apply-changes').disabled;
                    }""",
                    timeout=10000)
                _apply_control(page)
                page.wait_for_function("""() => /Gdes 150 W, Blo 100 W, Bup 250 W applied and verified/
                    .test(document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1187, encode_passive_setpoints(150, 100, 250))]
                assert "150" in page.locator("#control-gdes-verified").inner_text()
                _open_control_details(page)
                assert "differs" in page.locator("#control-restoration-state").inner_text()
                # Technical timing is moved into the Diagnostics utility.
                open_drawer(page, "diagnostics")
                page.locator('[data-drawer="diagnostics"]').wait_for(state="visible", timeout=10000)
                page.locator("#control-technical-diagnostics summary").wait_for(
                    state="visible", timeout=10000)
                page.locator("#control-technical-diagnostics summary").click()
                page.wait_for_function("""() => /Last apply:/.test(
                    document.querySelector('#control-technical-diagnostics pre')?.textContent || '')""",
                    timeout=10000)
                tech = page.locator("#control-technical-diagnostics pre").inner_text()
                assert "Write (FC16 + immediate gateway FC03 readback)" in tech
                assert "physical_command" in tech or "Last apply:" in tech
                page.locator('[data-drawer="diagnostics"] [data-close]').click()
                # Strict reference exceedance is recorded as an observation
                # and does not block an otherwise authorized manual increase.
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
                page.wait_for_function("""() => /above strict reference/.test(
                    document.getElementById('control-summary-criteria')?.parentElement?.textContent
                    || '')""", timeout=10000)
                assert page.locator("#control-grid-breach").is_hidden()
                assert page.locator("#control-warning-banner").is_hidden()
                page.locator("#control-bup-number").fill("300")
                page.locator("#control-bup-number").dispatch_event("input")
                page.wait_for_timeout(300)
                assert page.locator("#control-apply-changes").is_enabled()
                assert page.locator("#control-bup-mode-hint").inner_text() == ""
                # Refresh timestamps so restoration preflight sees fresh evidence.
                now = datetime.now(timezone.utc).isoformat()
                with sqlite3.connect(service["production"]) as db:
                    db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE device_id=?",
                               (now, now, service["home"].id))
                    for table in ("blocks", "measurements"):
                        db.execute(f"UPDATE {table} SET request_started_at=?,response_received_at=? "
                                   "WHERE device_id=?", (now, now, service["home"].id))
                    db.execute("UPDATE auxiliary_blocks SET response_received_at=? "
                               "WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots "
                               "WHERE device_id=?)", (now, service["home"].id))
                    db.commit()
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


def test_integrated_control_reactive_q_prepared_rows_and_restore(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_remote_power_evidence(service["production"], service["home"].id)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                _open_advanced(page)
                assert page.locator("#control-remote-value").is_enabled()
                assert "Q 0 %" in page.locator("#control-remote-verified").inner_text()
                # PF/input/output are commissioned and visible in the normal
                # AC regulation block.
                assert page.locator("#control-remote-mode option").count() == 4
                assert page.locator("#control-remote-block .control-prepared-row").count() == 3
                assert page.locator("#control-pf-value").inner_text() == "1.00"
                assert page.locator("#control-import-value").inner_text() == "100"
                assert page.locator("#control-export-value").inner_text() == "100"
                page.locator("#control-remote-value").fill("-10")
                page.locator("#control-remote-value").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Reactive Q -10 % applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [
                    (0x1105, [2, 1000, 1000, 0xFF9C, 100])]
                assert "Q -10 %" in page.locator("#control-remote-verified").inner_text()
                remote_state = page.locator("#control-remote-state").inner_text()
                assert "Q mode" in remote_state
                assert "Q/PF mutually exclusive" in remote_state
                assert "Measured inverter Q total" in page.locator(
                    "#control-remote-actual").inner_text()
                # Main instrument remains visible while the control panel is open.
                assert page.locator(".ac-section").is_visible()
                assert page.locator("#pv-measurements").is_visible()
                assert page.locator("#battery-measurements").is_visible()
                _open_control_details(page)
                assert "differs" in page.locator("#control-restoration-state").inner_text()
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


def test_inverter_control_target_organization_terminology_and_atomic_schedule(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                # Operating mode is explicitly the overall energy management strategy.
                mode_card = page.locator("#control-settings-card")
                assert "Operating mode" in mode_card.inner_text()
                assert "Overall energy management" in mode_card.inner_text()
                assert "overall energy management" in mode_card.inner_text().lower()
                assert "0x1110" in (mode_card.get_attribute("title") or "")
                assert not page.locator("#control-advanced").evaluate("e => e.open")
                _open_advanced(page)

                # Grid (PCC) contains the feed-in limitation, not Inverter AC.
                grid_card = page.locator("#control-grid-block")
                assert grid_card.is_visible()
                grid_text = grid_card.inner_text()
                assert "Grid connection" in grid_text
                assert "Feed-in limitation" in grid_text
                assert grid_card.locator("#control-feed-in-block").count() == 1
                assert page.locator("#control-remote-block #control-feed-in-block").count() == 0
                assert page.locator("#control-feed-in-description").inner_text().strip()
                assert "0x1023/2" in (grid_card.get_attribute("title") or "")

                # Inverter AC groups all four AC-terminal targets, distinguishes
                # requested/verified targets from the actual measurement, and
                # keeps protocol detail in tooltips/technical details.
                remote = page.locator("#control-remote-block")
                remote_text = remote.inner_text()
                assert "Inverter AC" in remote_text
                assert "verified readback targets" in remote_text.lower()
                assert "inverter ac terminals" in page.locator(
                    "#control-remote-description").inner_text().lower()
                for label in ("Power factor target", "Active input limit",
                              "Active output limit"):
                    assert label in remote_text
                actual_text = page.locator("#control-remote-actual").inner_text().lower()
                assert "measured inverter" in actual_text
                assert "actual electrical measurement" in actual_text
                assert "0x1105" in page.locator("#control-remote-technical-body").text_content()
                assert "0x1108" in (page.locator("#control-remote-mode")
                                    .get_attribute("title") or "")
                assert "0x1109" in page.locator(
                    "#control-remote-block .control-prepared-row").nth(0).get_attribute("title")

                # Experimental DC input terminology replaces PV production.
                _open_research(page)
                summary_text = page.locator("#control-summary-grid").inner_text().lower()
                assert "dc input power" in summary_text
                assert "pv production" not in page.locator(
                    "#inverter-control-panel").inner_text().lower()

                # Monitoring-only AC LOAD/EPS scope is explicit.
                scope_note = page.locator("#control-ac-load-scope")
                assert scope_note.is_visible()
                assert "AC LOAD / EPS" in scope_note.inner_text()
                assert "monitoring only" in scope_note.inner_text().lower()
                assert "no independently commissioned direct power control" in \
                    scope_note.inner_text().lower()

                # Unbalanced Support and unresolved mechanisms stay in Commissioning
                # with their commissioning restrictions and plain-language purpose.
                if not page.locator("#control-commissioning").evaluate("e => e.open"):
                    page.locator("#control-commissioning > summary").click()
                unbalanced = page.locator(
                    "#control-commissioning-functions "
                    ".control-commissioning-row[data-function='unbalanced_support']")
                unbalanced.wait_for(state="visible", timeout=5000)
                assert "inverter phase compensation using pcc feedback" in \
                    unbalanced.inner_text().lower()
                assert "awaiting physical commissioning" in unbalanced.inner_text().lower()
                assert "0x1038" in (unbalanced.get_attribute("title") or "")

                # Passive mode keeps Grid (PCC) and Battery visually separated by
                # electrical target while applying Gdes, Blo and Bup in one
                # atomic six-word schedule write.
                _authorize_ui(page)
                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert page.locator("#control-grid-block").is_hidden()
                gdes_row = page.locator(
                    "#control-schedule-block #control-gdes-group .control-schedule-row")
                assert gdes_row.is_visible()
                assert gdes_row.get_attribute("data-schedule") == "gdes_w"
                assert "0x1187/2" in (gdes_row.get_attribute("title") or "")
                assert page.locator("#control-gdes-number").get_attribute("min") == "-500"
                assert page.locator("#control-gdes-number").get_attribute("max") == "400"
                assert page.locator("#control-blo-number").get_attribute("min") == "-200"
                assert page.locator("#control-blo-number").get_attribute("max") == "400"
                battery = page.locator("#control-schedule-block")
                assert battery.is_visible()
                battery_text = battery.inner_text()
                assert "Passive settings" in battery_text
                assert "Grid power target" in battery_text
                assert "Battery minimum" in battery_text
                assert "Maximum battery charging power" in battery_text
                assert "one atomic 0x1187/6 block" in page.locator(
                    "#control-schedule-atomic-note").inner_text().lower()
                assert "0x1187/6" in (page.locator("#control-bup-apply")
                                      .get_attribute("title") or "")
                for short, value in (("gdes", "150"), ("blo", "100"), ("bup", "250")):
                    page.locator(f"#control-{short}-number").fill(value)
                    page.locator(f"#control-{short}-number").dispatch_event("input")
                page.wait_for_function(
                    "() => !document.getElementById('control-apply-changes').disabled",
                    timeout=10000)
                _apply_control(page)
                page.wait_for_function("""() => /Gdes 150 W, Blo 100 W, Bup 250 W applied and verified/
                    .test(document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1187, encode_passive_setpoints(150, 100, 250))]
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_integrated_control_original_proportions_policy_and_fine_adjustment(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                # Original measurement instrument proportions are restored
                # exactly to the established instrument scale.
                sizes = page.evaluate("""() => {
                  const pick = selector => {
                    const el = document.querySelector(selector);
                    if (!el) return null;
                    const st = getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return {size: parseFloat(st.fontSize), height: r.height,
                            width: r.width, y: r.y, bottom: r.bottom};
                  };
                  return {
                    primaryValue: pick('.ac-table td strong'),
                    label: pick('.ac-table tbody th'),
                    matrixHeading: pick('.ac-matrix h2'),
                    panelHeading: pick('.panel-header h2'),
                    keyValue: pick('.ac-key strong'),
                    keyLabel: pick('.ac-key .label'),
                    historyPlot: pick('#history-plot'),
                    mode: pick('#control-mode-actual'),
                    setpoint: pick('#control-remote-value'),
                    setpointButton: pick('#control-remote-apply'),
                    stepButton: pick('#control-reactive-plus'),
                    kpi: pick('#control-remote-verified .control-kpi-number'),
                    summary: pick('#control-summary-now'),
                    state: pick('#control-authorization-state'),
                    controlHeading: pick('.control-card h4'),
                    panel: pick('#inverter-control-panel'),
                    acKeys: pick('#ac-keys'),
                  };
                }""")
                assert abs(sizes["primaryValue"]["size"] - 13.12) < 0.05
                assert abs(sizes["label"]["size"] - 9.28) < 0.05
                assert abs(sizes["matrixHeading"]["size"] - 13.12) < 0.05
                assert abs(sizes["panelHeading"]["size"] - 13.12) < 0.05
                assert abs(sizes["keyValue"]["size"] - 14.72) < 0.05
                assert abs(sizes["keyLabel"]["size"] - 8.64) < 0.05
                assert sizes["historyPlot"]["height"] >= 300
                row_heights = page.locator("[data-workspace-panel] > .panel-header").evaluate_all(
                    "els => els.map(e => Math.round(e.getBoundingClientRect().height))")
                assert all(abs(item - 29) <= 1 for item in row_heights), row_heights
                # The control panel is visibly integrated into the compact
                # instrument, uses one consolidated status strip and keeps the
                # live keys and measurements immediately visible at 1024x1024.
                assert sizes["panel"]["height"] < 560
                assert sizes["acKeys"]["bottom"] <= 1024
                assert page.locator(".control-state-strip").count() == 1
                assert page.locator(".control-state-cell").count() == 0
                assert page.locator(".control-state-item").count() == 5
                _open_control_details(page)
                for state_id in ("control-authorization-state", "control-session-state",
                                 "control-readiness-state", "control-command-state",
                                 "control-restoration-state"):
                    assert page.locator(f"#{state_id}").inner_text().strip()
                # Control typography stays natural to the original instrument:
                # numerical targets are near the 13 px measurement scale rather
                # than oversized dashboard figures.
                assert 12 <= sizes["setpoint"]["size"] <= 18
                assert 12 <= sizes["kpi"]["size"] <= 18
                assert 10 <= sizes["summary"]["size"] <= 16
                assert 11 <= sizes["mode"]["size"] <= 16
                assert sizes["controlHeading"]["size"] <= 13
                assert 26 <= sizes["stepButton"]["height"] <= 38
                assert sizes["setpointButton"]["height"] <= 36
                assert page.locator("#control-state-strip").is_visible()

                # New manual research sessions consistently use the
                # characterization observation behavior; there is no policy
                # selector and the strict reference margins remain visible as
                # non-blocking quantitative observations inside the collapsed
                # research disclosure.
                assert not page.locator("#control-research-details").evaluate("e => e.open")
                _open_research(page)
                assert "Inverter characterization" in page.locator(
                    "#control-experiment-policy").inner_text()
                assert "not blocking" in page.locator("#control-policy-summary").inner_text().lower()
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert page.locator("#control-policy-select").count() == 0
                assert page.locator("#control-confirm-onsite").count() == 0
                assert page.locator("#control-confirm-shutdown").count() == 0
                assert page.locator("#control-confirm-write").count() == 0
                ack = page.locator("#control-authorize-ack")
                assert ack.is_visible() and not ack.is_checked()
                assert page.locator(
                    "#control-authorization-card input[type=checkbox]").count() == 1
                assert page.locator("#control-authorize-start").is_disabled()
                assert page.locator("#control-auth-duration").input_value() == "60"
                assert page.locator("#control-auth-duration").get_attribute("max") == "180"
                assert page.locator("#control-auth-max-commands").input_value() == "20"
                assert page.locator("#control-auth-experiment").input_value() == (
                    "manual-research-control")
                assert page.locator("#control-auth-technical").evaluate("e => e.open") is False
                # Main dialog keeps only the compact fields, collapsed optional
                # scope selector and the single confirmation checkbox.
                assert page.locator(
                    "#control-auth-advanced-permissions").evaluate(
                        "e => e.open") is False
                assert page.locator("#control-auth-scope-selector button").count() >= 1
                visible_main = page.locator("#control-auth-form").evaluate(
                    "e => e.innerText")
                assert "0x" not in visible_main
                assert "Gdes -500..400 W" not in visible_main
                assert "Included standard controls" not in visible_main
                assert "Optional permissions are off" not in visible_main
                assert page.locator("#control-auth-technical").evaluate("e => e.open") is False
                page.locator("#control-auth-technical > summary").click()
                assert page.locator("#control-auth-technical").evaluate("e => e.open") is True
                standard_text = page.locator(
                    "#control-auth-standard-controls").inner_text()
                for expected in (
                        "Included standard controls", "Operating mode",
                        "Reactive power target", "Power factor target",
                        "Active output limit", "Active input limit",
                        "Passive schedule"):
                    assert expected in standard_text, (expected, standard_text)
                assert "0x" not in standard_text
                scope_note = page.locator("#control-auth-setup-note").inner_text()
                assert "Authorized scope" in scope_note
                assert "Gdes -500..400 W" in scope_note
                assert "0x1105/5" in scope_note
                assert "1800 s" not in scope_note and "2700 s" not in scope_note
                assert "3 h" in scope_note
                assert "restoration allowance" in page.locator(
                    "#control-auth-validity-detail").text_content().lower()
                ack_text = page.locator("#control-authorize-ack-text").inner_text().lower()
                assert "on site" in ack_text and "shutdown" in ack_text
                assert "bounded physical writes" in ack_text
                ack.check()
                assert page.locator("#control-authorize-start").is_enabled()
                ack.uncheck()
                assert page.locator("#control-authorize-start").is_disabled()
                # Dialog fields/checks remain readable without losing the compact
                # instrument styling.
                dialog = page.evaluate("""() => {
                  const root = document.querySelector('#control-authorization-card');
                  const fields = [...root.querySelectorAll('input, select, button')]
                    .filter(el => { const r = el.getBoundingClientRect();
                      return r.width > 0 && r.height > 0 && el.type !== 'checkbox'; })
                    .map(el => ({id: el.id, size: parseFloat(getComputedStyle(el).fontSize),
                                 height: el.getBoundingClientRect().height}));
                  const checks = [...root.querySelectorAll('input[type=checkbox]')]
                    .filter(el => { const r = el.getBoundingClientRect();
                      return r.width > 0 && r.height > 0; })
                    .map(el => ({w: el.getBoundingClientRect().width,
                                 h: el.getBoundingClientRect().height}));
                  const notes = [...root.querySelectorAll(
                    '.control-policy-description, .control-policy-limits, '
                    + '.control-field > span, .control-check span, .control-note')]
                    .map(el => parseFloat(getComputedStyle(el).fontSize));
                  const box = root.getBoundingClientRect();
                  return {fields, checks, notes, width: box.width, height: box.height};
                }""")
                assert all(item["size"] >= 10 and item["height"] >= 30
                           for item in dialog["fields"]), dialog["fields"]
                assert len(dialog["checks"]) == 1
                assert all(item["w"] >= 16 and item["h"] >= 16
                           for item in dialog["checks"]), dialog["checks"]
                assert min(dialog["notes"]) >= 10
                assert dialog["width"] <= 1024 and dialog["height"] <= 1024
                page.locator("#control-auth-close").click()
                page.locator("#control-auth-modal").wait_for(state="hidden", timeout=5000)

                _authorize_ui(page)
                page.wait_for_timeout(300)
                _open_advanced(page)
                # Fine adjustment around the verified setpoint: 0.1 % step
                # controls and keyboard adjustment never transmit a write.
                slider = page.locator("#control-reactive-slider")
                assert float(slider.get_attribute("min")) >= -100
                assert float(slider.get_attribute("max")) <= 100
                assert float(slider.get_attribute("min")) >= -5.1
                assert float(slider.get_attribute("max")) <= 5.1
                assert slider.get_attribute("step") == "0.1"
                assert "Fine adjustment around verified" in page.locator(
                    "#control-reactive-fine-label").inner_text()
                page.locator("#control-reactive-plus").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-remote-value')?.value === '0.1'""", timeout=3000)
                page.locator("#control-remote-value").press("ArrowUp")
                page.wait_for_function("""() => document.getElementById(
                    'control-remote-value')?.value === '0.2'""", timeout=3000)
                page.locator("#control-reactive-minus").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-remote-value')?.value === '0.1'""", timeout=3000)
                assert service["fake_client"].writes == []
                assert "Desired Q target" in page.locator(
                    "#control-remote-proposed").inner_text()
                assert "0.1 %" in page.locator("#control-remote-proposed").inner_text()
                # Full criteria table is collapsed by default while the experiment
                # summary remains visible; a strict-policy violation still
                # surfaces in the prominent breach banner.
                assert page.locator("#control-criteria-details").evaluate("e => e.open") is False
                for summary_id in ("control-summary-now", "control-summary-additional",
                                   "control-summary-battery", "control-summary-observation",
                                   "control-summary-pv", "control-summary-load",
                                   "control-summary-criteria"):
                    assert page.locator(f"#{summary_id}").inner_text().strip()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_integrated_control_inverter_characterization_does_not_block_grid_import_changes(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _open_research(page)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert "Inverter characterization" in page.locator(
                    "#control-experiment-policy").inner_text()
                page.locator("#control-authorize-ack").check()
                page.locator("#control-auth-max-commands").fill("8")
                page.locator("#control-auth-duration").fill("20")
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                page.wait_for_timeout(300)
                stored = json.loads(service["auth_path"].read_text())
                assert stored["experimental_policy"] == "inverter_characterization"
                assert stored["max_session_duration_s"] == 1200
                assert 2100 <= (
                    datetime.fromisoformat(stored["expires_at"]) -
                    datetime.fromisoformat(stored["issued_at"])).total_seconds()
                state = page.evaluate("""async () => await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control')).json()""")
                manual = state["manual_research"]
                assert manual["experimental_policy"] == "inverter_characterization"
                assert manual["grid_import_criteria"]["evaluation"][
                    "criteria_enforced"] is False
                assert manual["grid_import_criteria"]["evaluation"]["breach"] is False
                # Policy is fixed for the authorized session; API cannot silently
                # switch to the strict policy or reset the baseline.
                switched = page.evaluate("""async () => await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control/research-envelope',
                    {method: 'POST', headers: {'Content-Type': 'application/json'},
                     body: JSON.stringify({experimental_policy:
                       'battery_charging_no_additional_grid_import'})})).json()""")
                assert switched["request_status"] == "failure"
                assert switched["error_category"] == "experimental_policy_fixed"

                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                for short, value in (("gdes", "150"), ("blo", "100"), ("bup", "250")):
                    page.locator(f"#control-{short}-number").fill(value)
                    page.locator(f"#control-{short}-number").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Gdes 150 W, Blo 100 W, Bup 250 W applied and verified/
                    .test(document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)

                manager = service["manager"]
                with manager._lock:
                    session = manager._sessions[service["home"].id]
                    when = datetime.now(timezone.utc)
                    session["research_window_samples"] = [{
                        "at": (when + timedelta(seconds=index)).isoformat(),
                        "cycle_id": f"char-browser-{index}",
                        "values": {"pcc_total_w": 500.0,
                                   "pcc_l1_active_power_w": 200.0,
                                   "pcc_l2_active_power_w": 200.0,
                                   "pcc_l3_active_power_w": 100.0},
                    } for index in range(3)]
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => /above strict reference/.test(
                    document.getElementById('control-summary-criteria')?.parentElement?.textContent
                    || '')""", timeout=10000)
                assert page.locator("#control-grid-breach").is_hidden()
                assert page.locator("#control-warning-banner").is_hidden()
                assert "not blocking" in page.locator(
                    "#control-summary-criteria").locator("xpath=..").inner_text().lower()
                assert not page.locator("#control-criteria-details").evaluate("e => e.open")
                page.locator("#control-criteria-details > summary").click()
                row = page.locator(
                    ".control-criteria-table tr[data-code='grid_import_total_rolling3']")
                assert row.get_attribute("data-violation") == "informational_above_reference"
                assert "informational (not blocking)" in row.inner_text().lower()
                # Intentional grid-import increase remains permitted under the
                # characterization policy; mandatory protections are unchanged.
                page.locator("#control-gdes-number").fill("250")
                page.locator("#control-gdes-number").dispatch_event("input")
                page.wait_for_timeout(400)
                assert page.locator("#control-apply-changes").is_enabled()
                assert page.locator("#control-bup-mode-hint").inner_text() == ""

                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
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


def test_browser_disconnect_and_expired_grant_restore_finish_workflow(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1400, "height": 950})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            _select_mode(page, "3")
            _apply_control(page)
            page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=25000)
            page.locator("#control-bup-number").fill("120")
            page.locator("#control-bup-number").dispatch_event("input")
            _apply_control(page)
            page.wait_for_function("""() => /Bup 120 W applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=25000)
            assert service["fake_client"].writes == [
                (0x1110, [3]), (0x1187, [0, 0, 0, 0, 0, 120])]
            expired = json.loads(service["auth_path"].read_text())
            now = datetime.now(timezone.utc)
            expired["issued_at"] = (now - timedelta(minutes=20)).isoformat()
            expired["expires_at"] = (now - timedelta(minutes=10)).isoformat()
            service["auth_path"].write_text(json.dumps(expired))
            service["auth_path"].chmod(0o600)
            page.close()
            context.close()

            context = browser.new_context(viewport={"width": 1400, "height": 950})
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _open_control_details(page)
                assert "differs" in page.locator("#control-restoration-state").inner_text()
                assert page.locator("#control-restoration-state").get_attribute(
                    "data-actionable") == "true"
                assert page.locator("#control-status-badge").inner_text().strip().lower() == \
                    "restore required"
                assert page.locator("#control-status-badge").get_attribute(
                    "data-state") == "warning"
                assert page.locator("#control-operator-bar").get_attribute(
                    "data-operator-state") == "restoration_required"
                assert "Restoration required" in page.locator(
                    "#control-operator-state").inner_text()
                assert page.locator("#control-restore-finish").is_visible()
                _refresh_control_evidence_timestamps(
                    service["production"], service["home"].id)
                page.locator("#control-restore-finish").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                modal_text = page.locator("#control-authorization-card").inner_text().lower()
                assert "no experimental adjustments" in modal_text
                assert page.locator("#control-authorize-restore").is_visible()
                assert page.locator("#control-authorize-restore").is_disabled()
                page.locator("#control-authorize-ack").check()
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


def test_integrated_control_pcc_sign_matches_instrument_and_details_stay_expandable(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        # Store the original signed SOFAR PCC telemetry (negative here), which
        # the backend normalizer converts to +130 W import-positive internally.
        with sqlite3.connect(service["production"]) as db:
            cycle_id = db.execute(
                "SELECT cycle_id FROM cycles WHERE device_id=? ORDER BY completed_at DESC LIMIT 1",
                (service["home"].id,)).fetchone()[0]
            for name, value in (
                ("pcc_active_power_total", -130.0),
                ("pcc_active_power_l1", -40.0),
                ("pcc_active_power_l2", -40.0),
                ("pcc_active_power_l3", -50.0),
            ):
                db.execute(
                    "UPDATE measurements SET value=? WHERE device_id=? AND cycle_id=? AND name=?",
                    (value, service["home"].id, cycle_id, name))
            db.commit()
        _refresh_control_evidence_timestamps(service["production"], service["home"].id)
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _open_research(page)
                page.wait_for_function("""() => document.querySelector(
                    '#ac-keys [data-channel=pcc_active_power_total] strong')
                    ?.textContent?.includes('-130')""", timeout=10000)
                page.wait_for_function("""() => document.getElementById(
                    'control-summary-now')?.textContent?.includes('-130')""", timeout=10000)
                instrument_value = page.locator(
                    "#ac-keys [data-channel=pcc_active_power_total] strong")
                assert "-130" in instrument_value.inner_text()
                now_text = page.locator("#control-summary-now").inner_text()
                assert "-130" in now_text and "+130" not in now_text
                now_cell = page.locator("#control-summary-now").locator("xpath=..")
                assert now_cell.get_attribute("data-sign") == "negative"
                assert "SOFAR" in now_cell.inner_text() and "unvalidated" in now_cell.inner_text()
                assert "import" not in now_cell.inner_text().lower() and \
                    "export" not in now_cell.inner_text().lower()
                title = now_cell.get_attribute("title") or ""
                assert "+130 W" in title and "not been validated" in title
                assert instrument_value.evaluate(
                    "e => getComputedStyle(e).color") == page.locator(
                    "#control-summary-now").evaluate("e => getComputedStyle(e).color")
                # Concise observation labels, and restore is not prominent before a session.
                summary_text = page.locator("#control-summary-grid").inner_text().lower()
                for label in ("grid now", "battery charging", "additional import",
                              "dc input power", "signed load", "duration", "criteria"):
                    assert label in summary_text
                assert "pv production" not in summary_text
                assert page.locator("#control-restore-finish").is_visible()
                assert page.locator("#control-restore-finish").is_disabled()
                assert page.locator("#control-message").inner_text() == ""
                # Baseline comparison is optional/collapsed in Measurement
                # History with concise actions, distinct from research baseline.
                assert "baseline comparison" in page.locator(
                    "#baseline-strip > summary").inner_text().lower()
                assert not page.locator("#baseline-strip").evaluate("e => e.open")
                assert "research baseline" in page.locator(
                    "#control-baseline-recapture").inner_text().lower()
                page.locator("#baseline-strip > summary").click()
                assert page.locator("#baseline-capture").inner_text().strip() == "Capture"
                assert page.locator("#baseline-clear").inner_text().strip() == "Clear"
                baseline_style = page.evaluate("""() => {
                  const strip = document.querySelector('#baseline-strip');
                  const summary = document.querySelector('#baseline-strip > summary');
                  const button = document.querySelector('#baseline-capture');
                  return {height: strip.getBoundingClientRect().height,
                          summaryHeight: summary.getBoundingClientRect().height,
                          buttonHeight: button.getBoundingClientRect().height,
                          fontSize: parseFloat(getComputedStyle(button).fontSize)};
                }""")
                assert baseline_style["height"] < 80
                assert baseline_style["summaryHeight"] <= 30
                assert baseline_style["buttonHeight"] <= 26
                assert baseline_style["fontSize"] <= 11
                # Lengthy policy/energy prose is behind the existing expandable details.
                assert not page.locator("#control-criteria-details").evaluate("e => e.open")
                assert page.locator("#control-policy-details").is_hidden()
                assert page.locator("#control-flow-energy").is_hidden()
                page.locator("#control-criteria-details > summary").click()
                flow = page.locator("#control-flow-energy").inner_text()
                assert "Normalized grid criteria input" in flow
                assert "+130 W" in flow and "direction unvalidated" in flow
                policy_detail = page.locator("#control-policy-details").inner_text().lower()
                assert "criteria" in policy_detail and (
                    "experimental" in policy_detail or "observational" in policy_detail)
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
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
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
                _authorize_ui(page)
                _select_mode(page, "3")
                _seed_zero_schedule(service["production"], service["home"].id)
                before = len(control_requests)
                _apply_control(page)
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
                # Main instrument remains rendered while command is in flight.
                assert page.locator("#ac-matrices").is_visible()
                assert page.locator("#history-plot").is_visible()
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=5000)
                assert service["fake_client"].writes == [(0x1110, [3])]
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_simplified_authorization_minute_session_expiry_warning_and_no_write_before_apply(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                ack = page.locator("#control-authorize-ack")
                assert ack.is_visible() and not ack.is_checked()
                assert page.locator("#control-authorize-start").is_disabled()
                assert not service["auth_path"].exists()
                assert service["fake_client"].writes == []
                ack.check()
                # Live validation covers 60 default, 120, 180 and 181 minutes
                # before any authorization file is written.
                assert page.locator("#control-auth-duration").input_value() == "60"
                assert "1 h 15 min" in page.locator(
                    "#control-auth-validity-detail").text_content()
                page.locator("#control-auth-duration").fill("181")
                assert page.locator("#control-authorize-start").is_disabled()
                assert "Session duration must be a whole number from 1 to 180 minutes." in (
                    page.locator("#control-auth-validity-detail").text_content())
                assert not service["auth_path"].exists()
                page.locator("#control-auth-duration").fill("120")
                assert page.locator("#control-authorize-start").is_enabled()
                assert "2 h 15 min" in page.locator(
                    "#control-auth-validity-detail").text_content()
                page.locator("#control-auth-duration").fill("180")
                assert page.locator("#control-authorize-start").is_enabled()
                assert "3 h 15 min" in page.locator(
                    "#control-auth-validity-detail").text_content()
                page.locator("#control-auth-experiment").fill("synthetic-long-session")
                page.locator("#control-auth-max-commands").fill("12")
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                page.wait_for_timeout(200)
                stored = json.loads(service["auth_path"].read_text())
                assert stored["operator"] == "owner-on-site"
                assert stored["experiment_id"] == "synthetic-long-session"
                assert stored["max_commands"] == 12
                assert stored["max_session_duration_s"] == 10800
                assert stored["experimental_policy"] == "inverter_characterization"
                validity = (
                    datetime.fromisoformat(stored["expires_at"]) -
                    datetime.fromisoformat(stored["issued_at"])
                ).total_seconds()
                assert validity == 11700.0
                assert service["fake_client"].writes == []
                _open_control_details(page)
                state_text = page.locator("#control-state-strip").inner_text()
                assert "3 h" in state_text
                assert "10800 s" not in state_text and "11700 s" not in state_text

                # Bring the existing authorization close to expiry (no renewal
                # or extension): a clear advance warning appears in minutes.
                now = datetime.now(timezone.utc)
                near_expiry = dict(stored)
                near_expiry["issued_at"] = (now - timedelta(seconds=4000)).isoformat()
                near_expiry["expires_at"] = (now + timedelta(seconds=180)).isoformat()
                service["auth_path"].write_text(json.dumps(near_expiry))
                service["auth_path"].chmod(0o600)
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function("""() => /Authorization expires in 3 min/.test(
                    document.getElementById('control-warning-banner')?.textContent || '')""",
                    timeout=15000)
                warning = page.locator("#control-warning-banner").inner_text()
                assert "reserve time to restore" in warning
                assert " s " not in warning
                assert "3 min" in page.locator("#control-authorization-state").inner_text()
                assert service["fake_client"].writes == []
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=20000)
                assert service["fake_client"].writes == []
                assert not service["auth_path"].exists()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_integrated_control_complete_ac_regulation_modes_and_extended_schedule(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    service["fake_client"].registers[0x1187] = [0] * 10
    manager = service["manager"]
    manager.extended_schedule_semantics_resolved = True
    def _extended_probe(device):
        status = _gateway_status_rules(device, feed_in=False)
        status["status"]["command"]["rules"].append({
            "register_address": 0x1187, "width": 10,
            "function_code": 16, "kind": "passive_schedule_extended"})
        return status
    manager.gateway_command_capability_probe = _extended_probe
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                page.locator("#control-auth-technical > summary").click()
                scope_summary = page.locator("#control-auth-scope-summary").inner_text()
                for expected in (
                        "not operating mode", "Operating mode",
                        "Reactive power target", "Power factor target",
                        "Active output limit", "Active input limit",
                        "Gdes / Blo / Bup schedule", "Feed-in limitation"):
                    assert expected in scope_summary, (expected, scope_summary)
                assert "Scope 0x1105/5" in scope_summary
                assert "0x1023/2" in scope_summary
                assert page.locator(
                    "#control-authorization-card input[type=checkbox]").count() == 1
                assert page.locator(
                    "#control-auth-advanced-permissions").evaluate(
                        "e => e.open") is False
                _open_auth_permissions(page)
                extended = page.locator("#control-auth-extended")
                assert extended.is_visible()
                assert extended.evaluate("e => e.tagName") == "BUTTON"
                assert not _auth_scope_selected(page, "#control-auth-extended")
                assert "Extended Passive schedule" in page.locator(
                    "#control-auth-extended-wrap").inner_text()
                extended.click()
                assert _auth_scope_selected(page, "#control-auth-extended")
                assert "1 selected" in page.locator(
                    "#control-auth-scope-count").inner_text()
                page.wait_for_function("""() => /included by opt-in/.test(
                    document.getElementById(
                      'control-auth-scope-summary')?.innerText || '')""",
                    timeout=5000)
                page.locator("#control-authorize-ack").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                _open_advanced(page)
                # PF/output/input are commissioned normal AC-regulation modes.
                page.locator("#control-remote-mode").select_option("power_factor")
                page.wait_for_function(r"""() => /PF 1\.00 p\.u\./.test(
                    document.getElementById('control-remote-verified')?.textContent || '')""",
                    timeout=5000)
                page.locator("#control-remote-value").fill("0.95")
                page.locator("#control-remote-value").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Power factor 0.95 p.u. applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes[-1] == (
                    0x1105, [6, 1000, 1000, 0, 95])
                assert "PF 0.95 p.u." in page.locator("#control-remote-verified").inner_text()
                assert "PF mode" in page.locator("#control-remote-state").inner_text()
                assert "Q/PF mutually exclusive" in page.locator("#control-remote-state").inner_text()

                # Active output limit preserves reactive/PF mode flags.
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                page.locator("#control-remote-mode").select_option("export_limit")
                page.locator("#control-remote-value").fill("50")
                page.locator("#control-remote-value").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Active output limit 50 % applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes[-1] == (
                    0x1105, [7, 500, 1000, 0, 95])
                assert "PF mode" in page.locator("#control-remote-state").inner_text()

                # Active input limit.
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                page.locator("#control-remote-mode").select_option("import_limit")
                page.locator("#control-remote-value").fill("75")
                page.locator("#control-remote-value").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Active import limit 75 % applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert service["fake_client"].writes[-1] == (
                    0x1105, [7, 500, 750, 0, 95])

                # Switch to Passive and use the separately authorized ten-word block.
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 .*applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                page.locator("#control-extended-schedule").wait_for(
                    state="visible", timeout=5000)
                assert "not physically commissioned" in page.locator(
                    "#control-extended-schedule-note").inner_text().lower()
                page.locator("#control-gdes-number").fill("0")
                page.locator("#control-blo-number").fill("100")
                page.locator("#control-bup-number").fill("100")
                page.locator("#control-allowed-feed-in-number").fill("-100")
                page.locator("#control-allowed-grid-import-number").fill("200")
                _apply_control(page)
                page.wait_for_function("""() => /Extended schedule .*applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes[-1] == (
                    0x1187,
                    [0, 0, 0, 100, 0, 100, 0xFFFF, 0xFF9C, 0, 200])
                assert "latest 10-word readback" in page.locator(
                    "#control-extended-readback").inner_text().lower()

                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes[-1] == (0x1110, [0])
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_authorization_extended_option_unavailable_and_legacy_backend_compatibility(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            bodies = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: bodies.append(
                json.loads(request.post_data or "{}"))
                if request.method == "POST" and
                request.url.endswith("/control/authorization") else None)
            try:
                _open_control_workspace(page, service)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert not page.locator("#control-auth-extended").is_visible()
                assert page.locator("#control-auth-extended").is_disabled()
                page.locator("#control-auth-technical > summary").click()
                compat_note = page.locator("#control-auth-compatibility-note").inner_text()
                assert "unavailable" in compat_note.lower()
                assert "six-word" in compat_note.lower()
                page.locator("#control-authorize-ack").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                assert bodies and "extended_passive_schedule" in bodies[-1]
                assert bodies[-1]["extended_passive_schedule"] is False
                raw_auth = json.loads(service["auth_path"].read_text())
                assert {item["kind"] for item in raw_auth["allowed_commands"]} == {
                    "operating_mode", "passive_schedule", "remote_power_block"}
                page.evaluate("""async () => {
                  await fetch('/api/v1/ems/devices/inverter_home/control/session/end', {
                    method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({revoke_authorization: true}),
                  });
                }""")
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()

            # Simulate a legacy backend (pre-v2 authorization contract) serving
            # the updated static frontend. The frontend must omit the new field
            # entirely so legacy strict authorization validation succeeds.
            legacy_browser = tool.chromium.launch()
            legacy_context = legacy_browser.new_context(
                viewport={"width": 1024, "height": 1024})
            legacy_page = legacy_context.new_page()
            legacy_errors = []
            legacy_bodies = []
            legacy_page.on("pageerror", lambda error: legacy_errors.append(str(error)))
            legacy_page.on("console", lambda message: legacy_errors.append(message.text)
                           if message.type == "error" else None)
            legacy_page.on("request", lambda request: legacy_bodies.append(
                json.loads(request.post_data or "{}"))
                if request.method == "POST" and
                request.url.endswith("/control/authorization") else None)

            def legacy_control(route):
                if route.request.method != "GET":
                    route.continue_()
                    return
                response = route.fetch()
                payload = response.json()
                manual = payload.get("manual_research") or {}
                setup = manual.get("authorization_setup") or {}
                for key in ("authorization_contract", "request_fields",
                            "extended_passive_schedule"):
                    setup.pop(key, None)
                manual.pop("extended_schedule_control", None)
                route.fulfill(response=response, json=payload)

            legacy_page.route(
                "**/api/v1/ems/devices/inverter_home/control",
                legacy_control)
            try:
                _open_control_workspace(legacy_page, service)
                legacy_page.locator("#control-authorize-open").click()
                legacy_page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                assert not legacy_page.locator("#control-auth-extended").is_visible()
                legacy_page.locator("#control-auth-technical > summary").click()
                note = legacy_page.locator(
                    "#control-auth-compatibility-note").inner_text()
                assert "mismatch" in note.lower()
                assert "legacy backend" in note.lower()
                legacy_page.locator("#control-authorize-ack").check()
                legacy_page.locator("#control-authorize-start").click()
                legacy_page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                assert legacy_bodies
                assert "extended_passive_schedule" not in legacy_bodies[-1]
                raw_auth = json.loads(service["auth_path"].read_text())
                assert {item["kind"] for item in raw_auth["allowed_commands"]} == {
                    "operating_mode", "passive_schedule", "remote_power_block"}
                assert not legacy_errors, legacy_errors
            finally:
                legacy_page.close()
                legacy_context.close()
                legacy_browser.close()
    finally:
        service["stop"]()


def test_operating_mode_dependent_controls_and_restoration_availability(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                # Operating mode is the first control card and shows the
                # actual verified mode prominently; only offered modes appear.
                card_ids = page.locator("#control-body .control-card").evaluate_all(
                    "els => els.map(e => e.id).filter(Boolean)")
                assert card_ids[0] == "control-settings-card", card_ids
                assert page.locator("#control-mode-actual").inner_text().strip() == "Self-use (0)"
                assert [item.get_attribute("value") for item in
                        page.locator("#control-mode-select option").all()] == ["0", "3", "4"]
                assert page.locator("#control-schedule-block").is_hidden()
                assert not page.locator("#control-advanced").evaluate("e => e.open")
                _open_advanced(page)
                assert page.locator("#control-remote-block").is_visible()
                assert [item.get_attribute("value") for item in
                        page.locator("#control-remote-mode option").all()] == [
                            "reactive_q", "power_factor", "export_limit", "import_limit"]
                assert not page.locator("#control-commissioning").evaluate("e => e.open")
                assert page.locator("#control-commissioning-functions .control-commissioning-row"
                                    ).count() == 4
                page.locator("#control-commissioning > summary").click()
                assert "Awaiting physical commissioning" in page.locator(
                    "#control-commissioning-functions").inner_text()

                _authorize_ui(page)
                # Desired mode selection never transmits; verified mode stays
                # Self-use until the unified Apply completes with readback.
                _select_mode(page, "3")
                page.wait_for_timeout(250)
                assert page.locator("#control-mode-actual").inner_text().strip() == "Self-use (0)"
                assert "selected Passive (3)" in page.locator(
                    "#control-mode-verified").inner_text()
                assert page.locator("#control-schedule-block").is_visible()
                assert page.locator("#control-apply-changes").is_enabled()
                assert page.locator("#control-remote-block").is_visible()
                assert service["fake_client"].writes == []
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                assert page.locator("#control-mode-actual").inner_text().strip() == "Passive (3)"
                assert page.locator("#control-schedule-block").is_visible()
                assert page.locator("#control-schedule-body").is_visible()
                assert page.locator("#control-remote-block").is_hidden()
                assert page.locator("#control-restore-finish").is_visible()
                assert page.locator("#control-restore-finish").is_enabled()
                assert "Applicability not yet verified" in page.locator(
                    "#control-commissioning-functions").inner_text()
                assert page.locator("#control-commissioning-remote-mode").is_disabled()
                assert "Not verified in Passive mode" in page.locator(
                    "#control-commissioning-remote-note").inner_text()
                # Changing the desired mode again never disables restoration.
                _select_mode(page, "0")
                page.wait_for_timeout(200)
                assert page.locator("#control-mode-actual").inner_text().strip() == "Passive (3)"
                assert page.locator("#control-schedule-block").is_hidden()
                assert page.locator("#control-self-use-block").is_visible()
                assert page.locator("#control-restore-finish").is_visible()
                assert page.locator("#control-restore-finish").is_enabled()
                assert service["fake_client"].writes == [(0x1110, [3])]
                # Restoration remains available and returns to the captured original.
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1110, [0])]
                page.wait_for_function(
                    """() => document.getElementById(
                        'control-mode-actual')?.textContent?.trim() ===
                        'Self-use (0)'""", timeout=10000)
                assert page.locator("#control-mode-actual").inner_text().strip() == "Self-use (0)"
                assert page.locator("#control-schedule-block").is_hidden()
                assert page.locator("#control-remote-block").is_visible()
                assert page.locator("#control-apply-changes").is_disabled()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_refusal_feedback_is_concise_and_diagnostics_keep_technical_evidence(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    fake_client = service["fake_client"]
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _open_advanced(page)
                page.locator("#control-commissioning > summary").click()
                # Deployed gateway currently advertises existing command rules
                # only; the viewer must not offer a predictable feed-in Apply.
                row = page.locator(
                    "#control-commissioning-functions "
                    ".control-commissioning-row[data-function='feed_in_limit']")
                row.wait_for(state="visible", timeout=5000)
                assert "Gateway support unavailable" in row.inner_text()
                assert row.locator(".control-commission-status").get_attribute(
                    "data-status") == "gateway_unavailable"
                remote_row = page.locator(
                    "#control-commissioning-functions "
                    ".control-commissioning-row[data-function='remote_on_off']")
                remote_row.wait_for(state="visible", timeout=5000)
                assert "Gateway support unavailable" in remote_row.inner_text()
                assert remote_row.locator(".control-commission-status").get_attribute(
                    "data-status") == "gateway_unavailable"
                assert page.locator("#control-remote-on-off-block").is_visible()
                assert page.locator("#control-remote-on-off-apply").is_disabled()
                assert "Gateway support unavailable" in page.locator(
                    "#control-remote-on-off-note").inner_text()
                assert "not electrical isolation" in page.locator(
                    "#control-remote-on-off-readback").inner_text()
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert page.locator("#control-auth-feed-in").is_hidden()
                assert page.locator("#control-auth-remote-on-off").is_hidden()
                assert page.locator("#control-auth-optional-permissions").is_hidden()
                page.locator("#control-authorize-ack").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                page.locator("#control-feed-in-block").wait_for(
                    state="visible", timeout=5000)
                assert [item.get_attribute("value") for item in
                        page.locator("#control-feed-in-mode option").all()] == ["0", "1"]
                assert page.locator("#control-feed-in-apply").is_disabled()
                note = page.locator("#control-feed-in-note").inner_text()
                assert "Gateway support unavailable" in note
                assert "REFUSED_" not in note
                assert fake_client.writes == []
                open_drawer(page, "diagnostics")
                page.locator('[data-drawer="diagnostics"]').wait_for(
                    state="visible", timeout=10000)
                page.locator("#control-technical-diagnostics summary").wait_for(
                    state="visible", timeout=10000)
                page.locator("#control-technical-diagnostics summary").click()
                page.wait_for_function("""() => /Feed-in limitation capability/.test(
                    document.querySelector('#control-technical-diagnostics pre')?.textContent || '')""",
                    timeout=10000)
                diagnostic_text = page.locator(
                    "#control-technical-diagnostics pre").inner_text()
                assert '"gateway_capability_available":false' in diagnostic_text
                assert "deployed_gateway_command_rule_missing" in diagnostic_text
                assert "Gateway capability probe" in diagnostic_text
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_feed_in_limit_gateway_supported_apply_and_restore_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    manager = service["manager"]
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(device, feed_in=True))
    fake_client = service["fake_client"]
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(state="visible", timeout=5000)
                assert page.locator(
                    "#control-authorization-card input[type=checkbox]").count() == 1
                assert page.locator(
                    "#control-auth-advanced-permissions").evaluate(
                        "e => e.open") is False
                _open_auth_permissions(page)
                feed_in_toggle = page.locator("#control-auth-feed-in")
                assert feed_in_toggle.is_visible()
                assert not _auth_scope_selected(page, "#control-auth-feed-in")
                assert "Feed-in limitation" in page.locator(
                    "#control-auth-feed-in-wrap").inner_text()
                assert not page.locator("#control-auth-remote-on-off").is_visible()
                feed_in_toggle.click()
                assert _auth_scope_selected(page, "#control-auth-feed-in")
                assert "1 selected" in page.locator(
                    "#control-auth-scope-count").inner_text()
                page.locator("#control-authorize-ack").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                _open_advanced(page)
                page.locator("#control-feed-in-block").wait_for(
                    state="visible", timeout=5000)
                assert "Commissioned" in page.locator("#control-feed-in-tag").inner_text()
                assert [item.get_attribute("value") for item in
                        page.locator("#control-feed-in-mode option").all()] == ["0", "1"]
                assert page.locator("#control-feed-in-mode").is_enabled()
                page.locator("#control-feed-in-mode").select_option("1")
                page.locator("#control-feed-in-power").fill("100")
                page.locator("#control-feed-in-power").dispatch_event("input")
                _apply_control(page)
                page.wait_for_function("""() => /Feed-in limit mode 1 · 100 W applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert fake_client.writes == [(0x1023, [1, 1])]
                state = page.evaluate("""async () => await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control')).json()""")
                control = state["feed_in_limit_control"]
                assert control["software_implemented"] is True
                assert control["gateway_capability_available"] is True
                assert control["operating_mode_applicability_verified"] is True
                assert control["physical_commissioning_completed"] is True
                assert control["active_authorization_available"] is True
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert fake_client.writes[-1] == (0x1023, [0, 0])
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()

def test_remote_on_off_gateway_supported_commissioning_apply_and_restore_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    manager = service["manager"]
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(
            device, feed_in=True, remote_on_off=True))
    fake_client = service["fake_client"]
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            authorization_bodies = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: authorization_bodies.append(
                json.loads(request.post_data or "{}"))
                if request.method == "POST" and
                request.url.endswith("/control/authorization") else None)
            try:
                _open_control_workspace(page, service)
                _open_advanced(page)
                # Commissioned Self-use remote on/off is exposed with normal
                # Inverter AC controls, not hidden inside Commissioning.
                page.locator("#control-remote-block #control-remote-on-off-block").wait_for(
                    state="visible", timeout=5000)
                assert page.locator(
                    "#control-commissioning #control-remote-on-off-block").count() == 0
                assert page.locator("#control-remote-on-off-tag").inner_text().strip() == (
                    "Commissioned · Self-use")
                assert "not electrical isolation" in page.locator(
                    "#control-remote-on-off-description").inner_text().lower()
                assert "fault 162" in page.locator(
                    "#control-remote-on-off-description").inner_text().lower()
                assert page.locator("#control-remote-on-off-apply").is_disabled()
                assert page.locator(
                    "#control-commissioning-functions "
                    ".control-commissioning-row[data-function='remote_on_off']"
                ).count() == 0
                page.locator("#control-authorize-open").click()
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                assert page.locator(
                    "#control-authorization-card input[type=checkbox]").count() == 1
                _open_auth_permissions(page)
                remote_toggle = page.locator("#control-auth-remote-on-off")
                assert remote_toggle.is_visible()
                assert not _auth_scope_selected(page, "#control-auth-remote-on-off")
                assert "Remote start/stop" in page.locator(
                    "#control-auth-remote-on-off-wrap").inner_text()
                page.locator("#control-auth-technical > summary").click()
                scope_summary = page.locator("#control-auth-scope-summary").inner_text()
                assert "Remote on/off" in scope_summary
                assert "Self-use · commissioned" in scope_summary
                remote_toggle.click()
                assert _auth_scope_selected(page, "#control-auth-remote-on-off")
                page.locator("#control-authorize-ack").check()
                page.locator("#control-authorize-start").click()
                page.wait_for_function("""() => document.getElementById(
                    'control-status-badge')?.textContent?.trim() === 'Session active'""",
                    timeout=20000)
                assert authorization_bodies
                assert authorization_bodies[-1]["remote_on_off"] is True
                assert authorization_bodies[-1]["feed_in_limit"] is False
                page.locator("#control-remote-on-off-value").select_option("0")
                page.wait_for_function(
                    "() => !document.getElementById('control-apply-changes').disabled",
                    timeout=5000)
                _apply_control(page, confirm=True)
                page.wait_for_function("""() => /Remote power off \\(0\\) applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert fake_client.writes == [(0x1104, [0])]
                state = page.evaluate("""async () => await (await fetch(
                    '/api/v1/ems/devices/inverter_home/control')).json()""")
                control = state["remote_on_off_control"]
                assert control["gateway_capability_available"] is True
                assert control["operating_mode_applicability_verified"] is True
                assert control["physical_commissioning_completed"] is True
                assert control["active_authorization_available"] is True
                assert state["session"]["current_verified_values"]["remote_on_off"] == 0
                _refresh_control_evidence_timestamps(service["production"],
                                                     service["home"].id)
                page.locator("#control-restore-finish").click()
                page.wait_for_function("""() => /restored and verified/.test(
                    document.getElementById('control-message')?.textContent || '') &&
                    /session finished/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=30000)
                assert fake_client.writes[-1] == (0x1104, [1])
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_operating_mode_controls_have_no_overlap_at_1024_and_1920(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                _open_advanced(page)
                page.locator("#control-commissioning > summary").click()
                _select_mode(page, "3")
                _apply_control(page)
                page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                    document.getElementById('control-message')?.textContent || '')""",
                    timeout=25000)
                for width, height in ((1024, 1024), (1920, 1080)):
                    page.set_viewport_size({"width": width, "height": height})
                    page.wait_for_timeout(250)
                    metrics = page.evaluate("""() => {
                      const panel = document.querySelector('#inverter-control-panel');
                      const panelRect = panel.getBoundingClientRect();
                      const visible = [...panel.querySelectorAll('*')].filter(el => {
                        const r = el.getBoundingClientRect();
                        const st = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && st.visibility !== 'hidden'
                          && st.display !== 'none' && !el.closest('details:not([open])')
                          && !el.classList.contains('sr-only');
                      });
                      const overflow = visible.filter(el => {
                        const r = el.getBoundingClientRect();
                        return r.left < panelRect.left - 1 || r.right > panelRect.right + 1;
                      }).map(el => el.id || el.className || el.tagName);
                      const textLeaves = visible.filter(el =>
                        el.children.length === 0 &&
                        (el.textContent || '').trim() &&
                        (el.textContent || '').trim().length > 1);
                      const tiny = textLeaves.filter(el =>
                        parseFloat(getComputedStyle(el).fontSize) < 7).map(el =>
                          `${el.id || el.className}:${getComputedStyle(el).fontSize}`);
                      const overlaps = [];
                      for (let i = 0; i < textLeaves.length; i++) {
                        const a = textLeaves[i].getBoundingClientRect();
                        for (let j = i + 1; j < textLeaves.length; j++) {
                          const b = textLeaves[j].getBoundingClientRect();
                          const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                          const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                          if (ox > 2 && oy > 2 && !textLeaves[i].contains(textLeaves[j])
                              && !textLeaves[j].contains(textLeaves[i])) {
                            overlaps.push([
                              textLeaves[i].id || textLeaves[i].className,
                              textLeaves[j].id || textLeaves[j].className,
                              Math.round(ox), Math.round(oy)]);
                          }
                        }
                      }
                      return {
                        panelOverflowX: panel.scrollWidth > panel.clientWidth + 1,
                        pageOverflowX: document.documentElement.scrollWidth >
                          document.documentElement.clientWidth + 1,
                        overflow: overflow.slice(0, 12),
                        tiny: tiny.slice(0, 12),
                        overlaps: overlaps.slice(0, 12),
                      };
                    }""")
                    assert not metrics["panelOverflowX"], (width, metrics)
                    assert not metrics["pageOverflowX"], (width, metrics)
                    assert not metrics["overflow"], (width, metrics)
                    assert not metrics["tiny"], (width, metrics)
                    assert not metrics["overlaps"], (width, metrics)
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_operating_mode_panel_stays_passive_when_evidence_temporarily_missing(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from test_unbalanced_support_physical import _seed_energy_storage_mode
    service = _start_control_service(tmp_path, with_template=True)
    _seed_energy_storage_mode(service["production"], service["home"].id, 3)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            state = {"missing": False}

            def mutate_control(route):
                if route.request.method != "GET":
                    route.continue_()
                    return
                response = route.fetch()
                payload = response.json()
                if state["missing"]:
                    manual = payload.get("manual_research") or {}
                    mode_control = manual.setdefault("mode_control", {})
                    mode_control["current_verified_mode"] = None
                    mode_control["actual_physical_mode"] = None
                    live = manual.setdefault("live", {})
                    live.setdefault("values", {})["energy_management_mode"] = None
                    for parameter in payload.get("parameters") or []:
                        if parameter.get("key") == "energy_storage_mode":
                            parameter["actual_physical_value"] = None
                    top_live = payload.get("live") or {}
                    top_live.setdefault("computed", {})[
                        "energy_management_mode"] = None
                route.fulfill(response=response, json=payload)

            page.route(
                __import__("re").compile(
                    r".*/api/v1/ems/devices/inverter_home/control"
                    r"(\?.*)?$"),
                mutate_control)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    """() => document.getElementById('control-mode-actual')
                        ?.textContent?.trim() === 'Passive (3)'""",
                    timeout=15000)
                assert page.locator("#control-mode-segment-3").get_attribute(
                    "aria-checked") == "true"
                assert page.locator("#control-schedule-block").is_visible()
                assert page.locator("#control-self-use-block").is_hidden()
                page.evaluate("""() => {
                    window.__selectedModes = ['3'];
                    const record = () => {
                        for (const mode of ['0', '3', '4']) {
                            const node = document.getElementById(
                                `control-mode-segment-${mode}`);
                            if (node?.getAttribute('aria-checked') === 'true') {
                                if (window.__selectedModes.at(-1) !== mode) {
                                    window.__selectedModes.push(mode);
                                }
                            }
                        }
                    };
                    const observer = new MutationObserver(record);
                    for (const mode of ['0', '3', '4']) {
                        const node = document.getElementById(
                            `control-mode-segment-${mode}`);
                        if (node) observer.observe(node, {
                            attributes: true,
                            attributeFilter: ['aria-checked', 'class'],
                        });
                    }
                    window.__modeObserver = observer;
                }""")
                state["missing"] = True
                page.wait_for_function(
                    """() => /Mode unverified/.test(
                        document.getElementById('control-mode-actual')
                        ?.textContent || '')""",
                    timeout=12000)
                assert page.locator("#control-mode-segment-3").get_attribute(
                    "aria-checked") == "true"
                assert page.locator("#control-mode-segment-0").get_attribute(
                    "aria-checked") == "false"
                assert page.locator("#control-schedule-block").is_visible()
                assert page.locator("#control-self-use-block").is_hidden()
                assert "last Passive (3)" in (
                    page.locator("#control-mode-actual").inner_text())
                page.wait_for_timeout(1200)
                assert page.evaluate("() => window.__selectedModes") == ["3"]
                state["missing"] = False
                page.wait_for_function(
                    """() => document.getElementById('control-mode-actual')
                        ?.textContent?.trim() === 'Passive (3)'""",
                    timeout=12000)
                assert page.locator("#control-mode-segment-3").get_attribute(
                    "aria-checked") == "true"
                assert page.evaluate("() => window.__selectedModes") == ["3"]
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
