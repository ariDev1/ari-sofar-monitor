"""Focused browser acceptance for the three-mode operator control model.

Synthetic temporary database and fake physical/EMS fixtures only; no real
device, gateway, production database or service is used.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from test_interactive_control_browser import (
    _authorize_ui, _open_control_details, _open_control_workspace,
    _refresh_control_evidence_timestamps, _select_mode, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy
from test_unbalanced_support_physical import (
    _seed_energy_storage_mode, _seed_zero_schedule,
)

SCREENSHOT_DIR = Path(os.environ.get(
    "OPERATOR_UI_SCREENSHOT_DIR",
    "/tmp/opencode/operator-interface-simplification"))


def _screenshot(page, name):
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOT_DIR / name), full_page=True)


def _wait_mode(page, mode, *, clean=None):
    condition = (
        f"document.getElementById('control-body')?.dataset.controlMode === {mode!r}")
    if clean is not None:
        condition += (
            f" && document.getElementById('control-body')?.dataset.controlModeClean "
            f"=== {str(clean).lower()!r}")
    page.wait_for_function("() => " + condition, timeout=15000)


def _message_style(page, selector):
    return page.evaluate("""selector => {
      const node = document.querySelector(selector);
      if (!node) return null;
      const style = getComputedStyle(node);
      const token = (name, prop) => {
        const probe = document.createElement('span');
        probe.style[prop] = `var(${name})`;
        document.body.appendChild(probe);
        const value = getComputedStyle(probe)[prop];
        probe.remove();
        return value;
      };
      return {
        severity: node.dataset.severity || '',
        color: style.color,
        background: style.backgroundColor,
        borderTopWidth: parseFloat(style.borderTopWidth) || 0,
        borderRightWidth: parseFloat(style.borderRightWidth) || 0,
        borderBottomWidth: parseFloat(style.borderBottomWidth) || 0,
        borderLeftWidth: parseFloat(style.borderLeftWidth) || 0,
        borderTopColor: style.borderTopColor,
        borderRightColor: style.borderRightColor,
        borderBottomColor: style.borderBottomColor,
        borderLeftColor: style.borderLeftColor,
        tokens: {
          good: token('--good', 'color'),
          warning: token('--warning', 'color'),
          danger: token('--danger', 'color'),
          muted: token('--muted', 'color'),
          warnSoft: token('--warn-soft', 'backgroundColor'),
          dangerSoft: token('--danger-soft', 'backgroundColor'),
        },
      };
    }""", selector)


def _assert_full_border(style, token, background):
    for edge in ("Top", "Right", "Bottom", "Left"):
        assert style[f"border{edge}Width"] >= 1
        assert style[f"border{edge}Color"] == style["tokens"][token]
    assert style["background"] == style["tokens"][background]
    assert style["color"] == style["tokens"][token]


def _assert_no_border(style):
    for edge in ("Top", "Right", "Bottom", "Left"):
        assert style[f"border{edge}Width"] == 0


def test_local_manual_summary_mode_destination_and_manual_workspace_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                overview_text = page.locator(
                    "#control-unified-overview").inner_text().lower()
                for label in ("control mode", "operating mode", "ems regulation",
                              "verified current settings", "stored ems target",
                              "pending settings"):
                    assert label in overview_text
                assert page.locator("#unified-ownership").inner_text().strip() == (
                    "Local")
                assert page.locator("#unified-mode").inner_text().strip() == (
                    "Self-use (0)")
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Unavailable")
                assert "not configured" in page.locator(
                    "#unified-ems-regulation-detail").inner_text().lower()
                assert page.locator("#unified-stored-target").inner_text().strip() == (
                    "Not configured")
                assert page.locator("#unified-pending").inner_text().strip() == "None"

                # Local is the clean default without external authority.
                _wait_mode(page, "local", clean=True)
                authority = page.locator("#control-authority-segmented")
                assert authority.is_visible()
                for label in ("Local", "Manual", "EMS"):
                    assert label in authority.inner_text()
                assert page.locator("#control-authority-local").get_attribute(
                    "aria-checked") == "true"
                # Only Local-relevant content is shown; Manual settings and
                # operating-mode editor remain hidden until Manual is selected.
                assert page.locator("#control-mode-choice-card").is_hidden()
                assert page.locator("#control-settings-card").is_hidden()
                assert page.locator("#operator-manual-context-actions").is_hidden()
                assert page.locator("#operator-restoration-choice").is_hidden()
                assert page.locator("#operator-primary-actions-heading").count() == 0
                assert page.locator("#operator-actions-heading").count() == 0
                assert page.locator("#operator-unavailable-actions button").count() == 0
                assert not page.locator(
                    "#control-details-diagnostics").evaluate("node => node.open")

                # Selecting Manual integrates existing authorization workflow
                # and only then exposes manual settings and operating mode.
                manual_choice = page.locator("#ems-manual-control-open")
                assert manual_choice.inner_text().strip().startswith("Manual")
                manual_choice.click()
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                _authorize_ui(page)
                page.wait_for_function(
                    "() => document.getElementById('control-status-badge')"
                    "?.textContent?.trim() === 'Session active'", timeout=20000)
                assert page.locator("#control-mode-choice-card").is_visible()
                assert page.locator("#operator-manual-context-actions").is_visible()
                assert page.locator("#ems-transfer-to-ems").inner_text().strip() == (
                    "Save current settings to EMS")
                assert page.locator("#control-settings-card").is_visible()
                assert page.locator("#control-mode-segment-0").inner_text()
                assert "Inverter manages" in page.locator(
                    "#control-mode-segment-0").inner_text()
                assert "External schedule" in page.locator(
                    "#control-mode-segment-3").inner_text()

                _select_mode(page, "3")
                # The summary stays on the authoritative operating mode; the
                # selected draft remains visible in the pending-settings area.
                assert page.locator("#unified-mode").inner_text().strip() == (
                    "Self-use (0)")
                assert "Pending operating-mode change" in page.locator(
                    "#unified-mode-detail").inner_text()
                pending_summary = page.locator("#unified-pending").inner_text()
                assert "Operating mode" in pending_summary
                assert "Self-use (0)" in pending_summary
                assert "Passive (3)" in pending_summary
                destination = page.locator("#control-pending-destination")
                assert destination.is_visible()
                destination_text = destination.inner_text()
                assert "Passive (3)" in destination_text
                assert "Grid power target 0 W" in destination_text
                assert "Battery minimum 0 W" in destination_text
                assert "Maximum battery charging power 0 W" in destination_text
                assert "Gdes" not in destination_text
                assert "Blo" not in destination_text
                assert "Bup" not in destination_text
                _screenshot(page, "control-panel-passive-destination.png")

                page.locator("#control-apply-changes").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                confirm_text = confirm.inner_text()
                assert "Operating-mode transition:" in confirm_text
                assert "Self-use (0) → Passive (3)" in confirm_text
                assert "Switch to Passive (3)" in confirm_text
                assert "control-modal-table" in confirm.locator(
                    "#control-confirm-body").inner_html()
                assert service["fake_client"].writes == []
                page.locator("#control-confirm-cancel").click()
                confirm.wait_for(state="hidden", timeout=5000)
                assert "cancelled" in page.locator(
                    "#control-message").inner_text().lower()
                assert service["fake_client"].writes == []

                page.locator("#control-apply-changes").click()
                confirm.wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => document.getElementById('unified-mode')"
                    "?.textContent?.trim() === 'Passive (3)'", timeout=30000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_external_ems_summary_stays_compact_and_shows_restoration_destination(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                _wait_mode(page, "ems")
                assert page.locator("#control-authority-ems").get_attribute(
                    "aria-checked") == "true"
                authority = page.locator("#control-authority-segmented")
                assert "Autonomous EMS regulation active" in authority.inner_text()
                assert page.locator("#control-mode-choice-card").is_hidden()
                assert page.locator("#control-settings-card").is_hidden()
                assert page.locator("#operator-manual-context-actions").is_hidden()
                stored = page.locator("#unified-stored-target").inner_text()
                assert "Passive (3)" in stored
                assert "Grid power target 0 W" in stored
                assert "Battery minimum 100 W" in stored
                assert "Maximum battery charging power 400 W" in stored
                assert "Command timeout 0 s" in stored
                assert "Timeout action 0" in stored
                stop_restore = page.locator("#ems-stop-restore")
                assert stop_restore.is_visible() and stop_restore.is_enabled()
                assert stop_restore.inner_text().strip() == "Stop & Restore"
                restoration_destination = page.locator(
                    "#control-restoration-destination").inner_text()
                assert "Destination:" in restoration_destination
                assert "Maximum battery charging power 0 W" in restoration_destination
                assert "Command timeout 0 s" in restoration_destination
                assert "Timeout action 0" in restoration_destination
                assert "Maximum battery charging power 0 W" in (
                    stop_restore.get_attribute("aria-label") or "")
                assert page.locator("#operator-unavailable-actions button").count() == 0
                assert page.locator("#operator-actions-heading").count() == 0
                assert page.locator("#operator-primary-actions-heading").count() == 0
                assert not page.locator(
                    "#control-details-diagnostics").evaluate("node => node.open")
                _screenshot(page, "control-panel-external-ems.png")
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_manual_mode_authorization_and_save_to_ems_action_context(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                _wait_mode(page, "ems")
                manual_choice = page.locator("#ems-manual-control-open")
                assert manual_choice.inner_text().strip().startswith("Manual")
                manual_choice.click()
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'manual'", timeout=15000)
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                assert page.locator("#unified-ownership").inner_text().strip() == (
                    "Manual")
                manual_detail = page.locator("#unified-operation").inner_text()
                assert "Authorization" in manual_detail
                assert "Active regulation" not in manual_detail
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")
                assert "EMS writes stopped" in page.locator(
                    "#unified-ems-regulation-detail").inner_text()
                assert "Idle manual ownership" in page.locator(
                    "#control-authority-note").inner_text()
                assert page.locator("#operator-manual-context-actions").is_visible()
                save = page.locator("#ems-transfer-to-ems")
                assert save.is_visible()
                assert save.inner_text().strip() == "Save current settings to EMS"
                _authorize_ui(page)
                page.wait_for_function(
                    "() => document.getElementById('control-status-badge')"
                    "?.textContent?.trim() === 'Session active'", timeout=20000)
                page.wait_for_function(
                    "() => /Authorization active · session active/.test("
                    "document.getElementById('unified-operation')?.textContent || '')",
                    timeout=5000)
                restore = page.locator("#control-restore-finish")
                assert restore.is_visible() and restore.is_enabled()
                assert page.locator("#ems-stop-restore").count() == 0
                automatic = page.locator("#control-ems-return")
                assert automatic.is_visible() and automatic.is_disabled()
                assert "Restore & finish" in (automatic.get_attribute("title") or "")
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_three_mode_selector_all_six_transitions_with_existing_workflows(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    proxy.execution.state = "monitoring"
    proxy.execution.restoration_required = False
    service["runtime"].ems_controller_proxy = proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _wait_mode(page, "local", clean=True)

                # Local -> Manual (existing handover + authorization dialog).
                page.locator("#ems-manual-control-open").click()
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                assert proxy.execution.state == "manual_ownership"
                assert proxy.execution.calls[-1][0] == "manual-control"
                page.wait_for_function(
                    "() => /Manual control active — autonomous EMS writes stopped/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=5000)
                assert "Manual ownership ready" not in page.locator(
                    "#unified-feedback").inner_text()
                page.locator("#control-auth-close").click()

                # Manual idle -> Local (non-physical ownership release).
                page.locator("#control-authority-local").click()
                _wait_mode(page, "local", clean=True)
                assert proxy.execution.state == "monitoring"
                assert proxy.execution.calls[-1][0] == "release-manual-ownership"

                # Local -> EMS (styled Start EMS confirmation with settings table).
                page.locator("#control-authority-ems").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                assert "Start external EMS" in confirm.inner_text()
                assert "control-modal-table" in confirm.locator(
                    "#control-confirm-body").inner_html()
                assert "control-modal-technical" in confirm.locator(
                    "#control-confirm-body").inner_html()
                assert proxy.execution.calls[-1][0] == "release-manual-ownership"
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                _wait_mode(page, "ems")
                assert proxy.execution.state == "active_regulation"
                assert proxy.execution.calls[-1][0] == "start"
                assert page.locator("#ems-stop-restore").is_visible()
                page.wait_for_function(
                    "() => /EMS regulation active — Fixed Passive profile verified/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=5000)
                start_feedback = page.locator("#unified-feedback").inner_text()
                assert "restoration obligation preserved" in start_feedback
                assert "EMS started" not in start_feedback

                # EMS -> Local (explicit restoration destination + confirmation).
                page.locator("#control-authority-local").click()
                modal = page.locator("#unified-stop-restore-modal")
                modal.wait_for(state="visible", timeout=5000)
                destination_text = page.locator(
                    "#unified-stop-restore-destination").inner_text()
                assert "Self-use (0)" in destination_text
                assert "Grid power target 0 W" in destination_text
                assert "Battery minimum 0 W" in destination_text
                assert "Maximum battery charging power 0 W" in destination_text
                assert "Mode 0 /" not in destination_text
                page.locator("#unified-stop-restore-confirm").click()
                modal.wait_for(state="hidden", timeout=10000)
                _wait_mode(page, "local", clean=True)
                assert proxy.execution.state == "monitoring"
                assert proxy.execution.restoration_required is False
                assert proxy.execution.calls[-1][0] == "stop-restore"
                assert page.locator("#unified-ownership").inner_text().strip() == (
                    "Local")
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")
                page.wait_for_function(
                    "() => /EMS regulation ended — Local control active/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=5000)
                end_feedback = page.locator("#unified-feedback").inner_text()
                assert "EMS regulation ended — Local control active" in end_feedback
                assert "original settings restored" in end_feedback
                assert "EMS stopped" not in end_feedback

                # Local -> Manual -> EMS (guarded stored-reference Start, not
                # an implicit manual-settings transfer).
                page.locator("#ems-manual-control-open").click()
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-auth-close").click()
                page.locator("#control-ems-return").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                confirm_text = confirm.inner_text()
                assert "Start external EMS regulation?" in confirm_text
                assert "Transfer manual settings" not in confirm_text
                assert "ems stored profile" in confirm_text.lower()
                assert proxy.execution.calls[-1][0] != "transfer-activate"
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                _wait_mode(page, "ems")
                assert proxy.execution.state == "active_regulation"
                assert proxy.execution.calls[-1][0] == "start"
                assert proxy.execution.calls[-1][1] == {}
                assert page.locator("#unified-ownership").inner_text().strip() == (
                    "EMS")
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Active")
                page.wait_for_function(
                    "() => /EMS regulation active — Fixed Passive profile verified/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=5000)
                transfer_feedback = page.locator("#unified-feedback").inner_text()
                assert "restoration obligation preserved" in transfer_feedback
                assert "Manual settings transferred" not in transfer_feedback

                # EMS -> Manual preserves EMS obligation, then Manual -> Local
                # resolves the obligation explicitly through Stop & Restore.
                page.locator("#ems-manual-control-open").click()
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                assert proxy.execution.state == "manual_ownership"
                assert proxy.execution.restoration_required is True
                page.locator("#control-auth-close").click()
                page.locator("#control-authority-local").click()
                modal.wait_for(state="visible", timeout=5000)
                assert "Destination:" in page.locator(
                    "#control-restoration-destination").inner_text()
                page.locator("#unified-stop-restore-confirm").click()
                modal.wait_for(state="hidden", timeout=10000)
                _wait_mode(page, "local", clean=True)
                assert proxy.execution.restoration_required is False
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def _confirmation_destination_values(page):
    return page.evaluate("""() => Object.fromEntries(
      [...document.querySelectorAll(
        '#control-confirm-body .control-modal-table ' +
        '.control-transfer-row[data-field]')].map(row => {
        const cells = [...row.querySelectorAll('strong')];
        return [row.dataset.field,
          cells.length > 1 ? cells[1].textContent.trim() : ''];
      }))""")


def test_manual_to_ems_starts_stored_reference_and_keeps_transfer_explicit_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    proxy.execution.state = "manual_ownership"
    proxy.execution.restoration_required = False
    proxy.execution.active_profile = {
        "mode": 3, "gdes_w": 0, "blo_w": 100, "bup_w": 400,
        "timeout_s": 0, "timeout_action": 0,
    }
    stored_desired = {
        "mode": 3, "gdes_w": -100, "blo_w": 150, "bup_w": 350,
        "timeout_s": 0, "timeout_action": 0,
    }
    proxy.execution.desired = dict(stored_desired)
    proxy.execution.actual_profile = {
        "mode": 3, "gdes_w": -500, "blo_w": -150, "bup_w": 400,
        "timeout_s": 0, "timeout_action": 0,
    }
    service["runtime"].ems_controller_proxy = proxy
    _seed_energy_storage_mode(service["production"], service["home"].id, 3)
    _seed_zero_schedule(service["production"], service["home"].id,
                        gdes=-500, blo=-150, bup=400)
    _refresh_control_evidence_timestamps(service["production"],
                                         service["home"].id)
    from ari_sofar.ems.simulator import encode_passive_setpoints
    service["fake_client"].registers[0x1110] = [3]
    service["fake_client"].registers[0x1187] = list(
        encode_passive_setpoints(-500, -150, 400))
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'manual'", timeout=15000)
                _wait_mode(page, "manual")
                page.wait_for_function(
                    "() => document.getElementById('control-gdes-verified')"
                    "?.textContent?.trim() === 'Verified -500 W'", timeout=10000)
                assert page.locator("#control-blo-verified").inner_text().strip() == (
                    "Verified -150 W")
                stored = page.locator("#unified-stored-target").inner_text()
                assert "Grid power target -100 W" in stored
                assert "Battery minimum 150 W" in stored
                assert "Maximum battery charging power 350 W" in stored

                # Explicit Transfer & Activate remains a separate advanced
                # action and its confirmation shows the actual manual
                # destination that the Viewer will transfer.
                _open_control_details(page)
                transfer = page.locator("#ems-transfer-activate")
                assert transfer.is_visible() and transfer.is_enabled()
                transfer.click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                assert "Transfer manual settings and activate EMS?" in (
                    confirm.inner_text())
                assert _confirmation_destination_values(page) == {
                    "mode": "Passive (3)",
                    "gdes_w": "-500 W",
                    "blo_w": "-150 W",
                    "bup_w": "400 W",
                    "timeout_s": "0 s",
                    "timeout_action": "0",
                }
                page.locator("#control-confirm-cancel").click()
                confirm.wait_for(state="hidden", timeout=5000)
                assert proxy.execution.calls == []

                # Complete a manual session without changing settings so a
                # manual-session success message is present before the mode
                # transition; feedback must not remain stale in EMS mode.
                _authorize_ui(page)
                page.wait_for_function(
                    "() => /Session active — original configuration captured/.test("
                    "document.getElementById('control-message')?.textContent || '')",
                    timeout=5000)
                _refresh_control_evidence_timestamps(
                    service["production"], service["home"].id)
                page.locator("#control-restore-finish").click()
                page.wait_for_function(
                    "() => /session finished/.test("
                    "document.getElementById('control-message')?.textContent || '')",
                    timeout=30000)
                assert proxy.execution.calls == []
                _wait_mode(page, "manual")

                # Force an in-flight background refresh before the mode
                # transition. Post-action refresh must wait for a coherent
                # fresh manual+EMS refresh before reporting success, without
                # replaying the action.
                page.evaluate("""() => {
                  const originalFetch = window.fetch.bind(window);
                  let delayed = false;
                  window.fetch = async (...args) => {
                    const url = String(args[0] ?? '');
                    if (!delayed &&
                        url.includes('/api/v1/ems/devices/inverter_home/control') &&
                        !url.includes('/control/')) {
                      delayed = true;
                      await new Promise(resolve => setTimeout(resolve, 900));
                    }
                    return originalFetch(...args);
                  };
                  window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'));
                }""")
                page.wait_for_timeout(80)

                # Selecting EMS activates the persistent stored reference via
                # the guarded Start action, never the manual profile/transfer.
                page.locator("#control-ems-return").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                confirm_text = confirm.inner_text()
                assert "Start external EMS regulation?" in confirm_text
                assert "Transfer manual settings" not in confirm_text
                assert _confirmation_destination_values(page) == {
                    "mode": "Passive (3)",
                    "gdes_w": "-100 W",
                    "blo_w": "150 W",
                    "bup_w": "350 W",
                    "timeout_s": "0 s",
                    "timeout_action": "0",
                }
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => /EMS regulation active — Fixed Passive profile verified/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=5000)
                assert page.locator("#control-body").get_attribute(
                    "data-control-mode") == "ems"
                assert page.locator("#unified-ownership").inner_text().strip() == "EMS"
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Active")
                assert proxy.execution.state == "active_regulation"
                assert proxy.execution.active_profile == stored_desired
                assert [call[0] for call in proxy.execution.calls] == ["start"]
                assert proxy.execution.calls[0][1] == {}
                feedback = page.locator("#unified-feedback").inner_text()
                assert "restoration obligation preserved" in feedback
                assert "Session active" not in feedback
                assert page.locator("#control-message").inner_text().strip() == ""
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_final_control_refinements_authority_auth_and_fresh_verified_readback(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    _seed_energy_storage_mode(service["production"], service["home"].id, 3)
    _seed_zero_schedule(service["production"], service["home"].id,
                        gdes=120, blo=40, bup=200)
    _refresh_control_evidence_timestamps(service["production"],
                                         service["home"].id)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _wait_mode(page, "local", clean=True)

                # Three equal-width authority choices spanning the full
                # Control-mode row.
                geometry = page.evaluate("""() => {
                  const row = document.getElementById('operator-authority-choice');
                  const seg = document.getElementById('control-authority-segmented');
                  const ids = ['control-authority-local',
                    'ems-manual-control-open', 'control-authority-ems'];
                  const r = el => el.getBoundingClientRect();
                  return {
                    row: r(row).width, seg: r(seg).width,
                    widths: ids.map(id => r(document.getElementById(id)).width),
                  };
                }""")
                assert max(geometry["widths"]) - min(geometry["widths"]) <= 1.0
                assert abs(geometry["seg"] - geometry["row"]) <= 2.0
                assert abs(sum(geometry["widths"]) + 8 - geometry["seg"]) <= 2.0

                # The standalone primary Authorize button is gone; the Manual
                # selector itself opens the preserved authorization workflow.
                assert not page.locator("#control-authorize-open").is_visible()
                page.locator("#ems-manual-control-open").click()
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                page.locator("#control-auth-close").click()
                page.locator("#control-auth-modal").wait_for(
                    state="hidden", timeout=5000)
                assert page.locator("#ems-transfer-to-ems").is_visible()
                assert page.locator("#ems-transfer-to-ems").inner_text().strip() == (
                    "Save current settings to EMS")
                if page.locator("#control-mode-segment-3").get_attribute(
                        "aria-checked") != "true":
                    _select_mode(page, "3")
                page.wait_for_function(
                    "() => document.getElementById('control-gdes-verified')"
                    "?.textContent?.trim() === 'Verified 120 W'", timeout=10000)
                assert page.locator("#control-blo-verified").inner_text().strip() == (
                    "Verified 40 W")
                assert page.locator("#control-bup-verified").inner_text().strip() == (
                    "Verified 200 W")
                applied = page.locator("#unified-applied").inner_text()
                assert "Passive (3)" in applied
                assert "Grid power target 120 W" in applied
                assert "Battery minimum 40 W" in applied
                assert "Maximum battery charging power 200 W" in applied

                # Preserve authorization through the integrated Manual selector,
                # then verify a desired draft never replaces verified readback.
                page.locator("#ems-manual-control-open").click()
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                _authorize_ui(page)
                page.wait_for_function(
                    "() => document.getElementById('control-status-badge')"
                    "?.textContent?.trim() === 'Session active'", timeout=20000)
                page.locator("#control-gdes-number").fill("180")
                page.locator("#control-gdes-number").dispatch_event("input")
                page.wait_for_function(
                    "() => /120 W.*180 W/.test(document.getElementById("
                    "'control-pending-summary')?.textContent || '')",
                    timeout=5000)
                assert page.locator("#control-gdes-verified").inner_text().strip() == (
                    "Verified 120 W")

                # Stale readback evidence is not treated as verified and the
                # desired/proposed value is never substituted for it.
                def stale_control(route):
                    if route.request.method != "GET":
                        route.continue_()
                        return
                    response = route.fetch()
                    payload = response.json()
                    payload["session"] = None
                    payload["session_active"] = False
                    manual = payload.setdefault("manual_research", {})
                    manual["session_active"] = False
                    schedule_control = manual.setdefault("schedule_control", {})
                    schedule_control["current_verified"] = {
                        "gdes_w": None, "blo_w": None, "bup_w": None}
                    manual.setdefault("bup_control", {})[
                        "current_verified_bup_w"] = None
                    for parameter in payload.get("parameters") or []:
                        if parameter.get("key") in ("gdes_w", "blo_w", "bup_w"):
                            parameter["actual_observed_at"] = (
                                "2000-01-01T00:00:00+00:00")
                            readback = parameter.get("latest_verified_readback")
                            if isinstance(readback, dict):
                                readback["observed_at"] = (
                                    "2000-01-01T00:00:00+00:00")
                            parameter["proposed_value"] = 999
                    route.fulfill(response=response, json=payload)

                import re
                page.route(
                    re.compile(r".*/api/v1/ems/devices/inverter_home/control"
                               r"(\?.*)?$"),
                    stale_control)
                page.evaluate("""id => window.dispatchEvent(new CustomEvent(
                    'ari:measurement-cycle', {detail: {device_id: id}}))""",
                    service["home"].id)
                page.wait_for_function(
                    "() => document.getElementById('control-gdes-verified')"
                    "?.textContent?.trim() === 'Verified —'", timeout=10000)
                assert page.locator("#control-blo-verified").inner_text().strip() == (
                    "Verified —")
                assert page.locator("#control-bup-verified").inner_text().strip() == (
                    "Verified —")
                assert "999 W" not in page.locator(
                    "#control-gdes-verified").inner_text()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_control_styled_modal_keyboard_cancel_guard_and_no_dispatch_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                # Authorization dialog uses the shared modal shell; Escape
                # cancels without creating authorization.
                page.locator("#ems-manual-control-open").click()
                auth_modal = page.locator("#control-auth-modal")
                auth_modal.wait_for(state="visible", timeout=5000)
                auth_card = page.locator("#control-authorization-card")
                assert "control-modal-card" in (
                    auth_card.get_attribute("class") or "")
                assert auth_modal.locator("#control-auth-title").inner_text() == (
                    "Session authorization")
                assert auth_modal.locator(".control-modal-eyebrow").count() == 1
                assert auth_modal.locator("#control-auth-footer").is_visible()
                assert not service["auth_path"].exists()
                page.keyboard.press("Escape")
                auth_modal.wait_for(state="hidden", timeout=5000)
                assert not service["auth_path"].exists()
                assert service["fake_client"].writes == []

                page.locator("#ems-manual-control-open").click()
                auth_modal.wait_for(state="visible", timeout=5000)
                _authorize_ui(page)
                page.wait_for_function(
                    "() => document.getElementById('control-status-badge')"
                    "?.textContent?.trim() === 'Session active'", timeout=20000)
                for value, code in (("0", "Self-use (0)"), ("3", "Passive (3)"),
                                    ("4", "Peak Shaving (4)")):
                    assert code in page.locator(
                        f"#control-mode-segment-{value}").inner_text()
                _select_mode(page, "3")
                page.wait_for_function(
                    "() => !document.getElementById('control-apply-changes').disabled",
                    timeout=5000)
                schedule_text = page.locator("#control-schedule-block").inner_text()
                for label in ("Grid power target", "Battery minimum",
                              "Maximum battery charging power"):
                    assert label in schedule_text, (label, schedule_text)
                assert "Gdes" not in schedule_text
                assert "Blo" not in schedule_text
                assert "Bup" not in schedule_text
                assert "0x1187/2" in page.locator(
                    "#control-gdes-number").locator(
                        "xpath=ancestor::*[@data-schedule]"
                    ).get_attribute("title")
                assert service["fake_client"].writes == []

                page.locator("#control-apply-changes").click()
                modal = page.locator("#control-confirm-modal")
                modal.wait_for(state="visible", timeout=5000)
                card = page.locator("#control-confirm-card")
                assert card.get_attribute("role") == "dialog"
                assert card.get_attribute("aria-modal") == "true"
                assert page.locator("#control-confirm-action").inner_text().strip() == (
                    "Apply change")
                assert page.locator("#control-confirm-cancel").inner_text().strip() == (
                    "Cancel — no command sent")
                body = page.locator("#control-confirm-body")
                table = body.locator(".control-modal-table")
                assert table.count() == 1
                table_text = table.inner_text()
                assert "Operating mode" in table_text
                assert "Mode 3 /" not in table_text
                assert "Gdes" not in table_text and "Blo" not in table_text
                assert "Bup" not in table_text
                assert "Self-use (0)" in table_text
                assert "Passive (3)" in table_text
                assert body.locator(
                    ".control-transfer-row.is-changed").count() >= 1
                assert body.locator(".control-transfer-changed").count() >= 1
                technical = body.locator("#control-confirm-technical")
                assert technical.count() == 1
                assert not technical.evaluate("node => node.open")
                assert "register 0x1110" in technical.text_content()
                assert service["fake_client"].writes == []
                page.wait_for_function(
                    "() => document.getElementById('control-confirm-card')"
                    "?.contains(document.activeElement) === true", timeout=5000)

                # Re-invoking the action while the modal is open cannot open a
                # second modal or queue an extra command.
                page.locator("#control-apply-changes").evaluate(
                    "button => button.click()")
                page.wait_for_timeout(100)
                assert page.locator("#control-confirm-modal").count() == 1
                page.keyboard.press("Tab")
                assert page.evaluate(
                    "() => document.getElementById('control-confirm-card')"
                    "?.contains(document.activeElement) === true")
                assert service["fake_client"].writes == []

                page.keyboard.press("Escape")
                modal.wait_for(state="hidden", timeout=5000)
                assert service["fake_client"].writes == []
                assert "cancelled" in page.locator(
                    "#control-message").inner_text().lower()

                page.locator("#control-apply-changes").click()
                modal.wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                modal.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => document.getElementById('unified-mode')"
                    "?.textContent?.trim() === 'Passive (3)'", timeout=30000)
                assert service["fake_client"].writes == [(0x1110, [3])]

                # Local restoration confirmation shows current vs captured
                # destination, highlights changes, and sends nothing on cancel.
                page.locator("#control-authority-local").click()
                modal.wait_for(state="visible", timeout=5000)
                restore_text = modal.inner_text()
                assert "Restore original settings and switch to Local control?" in (
                    restore_text)
                assert "Restore & switch to Local" in restore_text
                assert "Stay in Manual" in restore_text
                assert modal.locator(".control-modal-table").count() == 1
                restore_table_text = modal.locator(
                    ".control-modal-table").inner_text()
                for label in ("Operating mode", "Grid power target",
                              "Battery minimum", "Maximum battery charging power",
                              "Command timeout", "Timeout action"):
                    assert label in restore_table_text, (
                        label, restore_table_text)
                assert "Gdes" not in restore_table_text
                assert "Blo" not in restore_table_text
                assert "Bup" not in restore_table_text
                assert "Mode 0 /" not in modal.inner_text()
                assert modal.locator(
                    ".control-transfer-row.is-changed").count() >= 1
                geometry = page.evaluate("""() => {
                  const card = document.getElementById('control-confirm-card');
                  const box = card.getBoundingClientRect();
                  return [...card.querySelectorAll(
                    '.control-modal-table .control-transfer-row')].map(row => {
                      const r = row.getBoundingClientRect();
                      const cells = [...row.children].map(
                        cell => cell.getBoundingClientRect());
                      return {
                        overflow: row.scrollWidth - row.clientWidth,
                        cols: cells.length,
                        inCard: cells.every(c => c.left >= box.left - 1 &&
                          c.right <= box.right + 1),
                        rowWidth: Math.round(r.width),
                      };
                    });
                  }""")
                assert geometry and all(
                    item["overflow"] <= 1 and item["cols"] == 3 and
                    item["inCard"] for item in geometry), geometry
                technical = modal.locator("#control-confirm-technical")
                assert not technical.evaluate("node => node.open")
                technical.locator("summary").click()
                raw_technical = technical.inner_text()
                assert "gdes_w=" in raw_technical
                assert "blo_w=" in raw_technical
                assert "bup_w=" in raw_technical
                assert "mode=" in raw_technical
                assert service["fake_client"].writes == [(0x1110, [3])]
                page.locator("#control-confirm-cancel").click()
                modal.wait_for(state="hidden", timeout=5000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert page.locator("#control-body").get_attribute(
                    "data-control-mode") == "manual"
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_control_status_summary_authoritative_fields_warnings_and_service_details_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)
                assert page.locator("#unified-ownership").inner_text().strip() == "EMS"
                assert page.locator("#unified-mode").inner_text().strip() == (
                    "Passive (3)")
                assert page.locator(
                    "#unified-ems-regulation").inner_text().strip() == "Active"
                geometry = page.evaluate("""() => {
                  const cards = [...document.querySelectorAll(
                    '#unified-mode-summary .operator-mode-card')];
                  const rects = cards.map(card => {
                    const r = card.getBoundingClientRect();
                    return {width: r.width, height: r.height};
                  });
                  return {count: cards.length, widths: rects.map(r => r.width),
                    heights: rects.map(r => r.height)};
                }""")
                assert geometry["count"] == 3
                assert max(geometry["widths"]) - min(geometry["widths"]) <= 1.0
                assert min(geometry["heights"]) > 40
                # Routine service status lives in advanced details, while
                # visible communication/critical warnings remain in the summary.
                summary_text = page.locator("#unified-mode-summary").inner_text()
                assert "EMS service" not in summary_text
                diagnostics = page.locator("#control-details-diagnostics")
                assert not diagnostics.evaluate("node => node.open")
                diagnostics.locator(":scope > summary").click()
                service_detail = page.locator(
                    "#unified-ownership-detail").inner_text()
                assert "EMS service online" in service_detail
                assert "communication online" in service_detail

                # Communication loss is presented as Unavailable plus a
                # visible warning, rather than as routine service status.
                proxy.execution.state = "communication_lost"
                page.evaluate("""() => window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'))""")
                page.wait_for_function(
                    "() => document.getElementById('unified-ems-regulation')"
                    "?.textContent?.trim() === 'Unavailable'", timeout=15000)
                assert "Communication lost" in page.locator(
                    "#unified-ems-regulation-detail").inner_text()
                warnings = page.locator("#operator-active-warnings").inner_text()
                assert "EMS communication lost" in warnings
                assert page.locator("#unified-ownership").inner_text().strip() == "EMS"

                # Monitoring with an outstanding restoration obligation is
                # truthfully Blocked rather than shown as clean Local control.
                proxy.execution.state = "monitoring"
                assert proxy.execution.restoration_required is True
                page.evaluate("""() => window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'))""")
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.textContent?.trim() === 'Blocked'", timeout=15000)
                assert "Restoration obligation outstanding" in page.locator(
                    "#unified-operation").inner_text()
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")

                # Clean monitoring without obligations is Local / Inactive.
                proxy.execution.restoration_required = False
                page.evaluate("""() => window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'))""")
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.textContent?.trim() === 'Local'", timeout=15000)
                assert page.locator("#unified-ems-regulation").inner_text().strip() == (
                    "Inactive")
                assert "Monitoring — not regulating" in page.locator(
                    "#unified-ems-regulation-detail").inner_text()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_control_message_severity_standard_and_both_themes_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _wait_mode(page, "local", clean=True)
                page.locator("#ems-manual-control-open").click()
                _wait_mode(page, "manual")
                page.locator("#control-auth-modal").wait_for(
                    state="visible", timeout=5000)
                _authorize_ui(page)
                page.wait_for_function(
                    "() => document.getElementById('control-status-badge')"
                    "?.textContent?.trim() === 'Session active'", timeout=20000)
                _select_mode(page, "3")

                # Pending draft: orange text, no colored border.
                pending = page.locator("#unified-pending")
                page.wait_for_function(
                    "() => document.getElementById('unified-pending')"
                    "?.dataset.severity === 'pending'", timeout=5000)
                pending_style = _message_style(page, "#unified-pending")
                assert pending_style["severity"] == "pending"
                assert pending_style["color"] == pending_style["tokens"]["warning"]
                _assert_no_border(pending_style)

                # Cancelling is historical command feedback: neutral info text,
                # no colored border.
                page.locator("#control-apply-changes").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-cancel").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => document.getElementById('control-message')"
                    "?.dataset.severity === 'info'", timeout=5000)
                info_style = _message_style(page, "#control-message")
                assert "cancelled" in page.locator(
                    "#control-message").inner_text().lower()
                assert info_style["severity"] == "info"
                assert info_style["color"] == info_style["tokens"]["muted"]
                _assert_no_border(info_style)

                # Verified apply: green text + green left border only.
                page.locator("#control-apply-changes").click()
                confirm.wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    "() => document.getElementById('unified-mode')"
                    "?.textContent?.trim() === 'Passive (3)'", timeout=30000)
                page.wait_for_function(
                    "() => /applied and verified/i.test("
                    "document.getElementById('control-message')?.textContent || '')",
                    timeout=30000)
                success_style = _message_style(page, "#control-message")
                assert success_style["severity"] == "success"
                assert success_style["color"] == success_style["tokens"]["good"]
                assert success_style["borderLeftWidth"] >= 2
                assert success_style["borderLeftColor"] == success_style["tokens"]["good"]
                for edge in ("Top", "Right", "Bottom"):
                    assert success_style[f"border{edge}Width"] == 0

                # No pending draft is neutral info, not warning/pending color.
                page.wait_for_function(
                    "() => document.getElementById('unified-pending')"
                    "?.dataset.severity === 'info'", timeout=5000)
                none_style = _message_style(page, "#unified-pending")
                assert none_style["color"] == none_style["tokens"]["muted"]
                _assert_no_border(none_style)

                # A failed command response is error/blocked presentation: red
                # text, full red border, subtle red background; verify in both
                # themes.
                import re

                def fail_propose(route):
                    if route.request.method == "POST":
                        route.fulfill(status=200, content_type="text/plain",
                                      body="invalid synthetic response")
                    else:
                        route.continue_()

                page.route(
                    re.compile(r".*/api/v1/ems/devices/inverter_home/control"
                               r"/propose(\?.*)?$"),
                    fail_propose)
                page.locator("#control-gdes-number").fill("120")
                page.locator("#control-gdes-number").dispatch_event("input")
                page.wait_for_function(
                    "() => !document.getElementById('control-apply-changes')?.disabled",
                    timeout=5000)
                page.locator("#control-apply-changes").click()
                page.wait_for_function(
                    "() => document.getElementById('control-message')"
                    "?.dataset.severity === 'error'", timeout=10000)
                assert "not applied" in page.locator(
                    "#control-message").inner_text()
                seen_theme_colors = set()
                for theme in ("dark", "light"):
                    page.evaluate("theme => { "
                        "document.documentElement.dataset.theme = theme; }", theme)
                    error_style = _message_style(page, "#control-message")
                    assert error_style["severity"] == "error"
                    assert error_style["color"] == error_style["tokens"]["danger"]
                    _assert_full_border(error_style, "danger", "dangerSoft")
                    seen_theme_colors.add(error_style["color"])
                assert len(seen_theme_colors) == 2
                page.evaluate(
                    "() => { document.documentElement.dataset.theme = 'dark'; }")
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_control_live_warnings_resolve_while_historical_feedback_remains_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    service["runtime"].ems_controller_proxy = proxy
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'automatic'", timeout=15000)

                # Operational warning: orange text, full orange border,
                # subtle background, expandable technical detail preserved.
                warning_selector = (
                    "#operator-active-warnings "
                    ".operator-warning-item[data-warning='ems-regulation-unconfirmed']")
                page.locator(warning_selector).wait_for(
                    state="visible", timeout=15000)
                assert page.locator(warning_selector).get_attribute(
                    "data-live-warning") == "true"
                assert page.locator(
                    f"{warning_selector} .operator-warning-detail").count() == 1
                warning_style = _message_style(page, warning_selector)
                assert warning_style["severity"] == "warning"
                assert warning_style["color"] == warning_style["tokens"]["warning"]
                _assert_full_border(warning_style, "warning", "warnSoft")

                # Confirmed command outcome is separate historical feedback.
                page.locator("#ems-stop-restore").click()
                modal = page.locator("#unified-stop-restore-modal")
                modal.wait_for(state="visible", timeout=5000)
                page.locator("#unified-stop-restore-confirm").click()
                modal.wait_for(state="hidden", timeout=10000)
                page.wait_for_function(
                    "() => /EMS regulation ended — Local control active/.test("
                    "document.getElementById('unified-feedback')?.textContent || '')",
                    timeout=15000)
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#operator-active-warnings "
                    ".operator-warning-item[data-warning="
                    "\"ems-regulation-unconfirmed\"]').length === 0",
                    timeout=15000)
                assert page.locator(
                    "#operator-active-warnings .operator-warning-item"
                    "[data-warning='ems-regulation-unconfirmed']").count() == 0
                feedback = page.locator("#unified-feedback")
                assert "EMS regulation ended" in feedback.inner_text()
                feedback_style = _message_style(page, "#unified-feedback")
                assert feedback_style["severity"] == "success"
                assert feedback_style["color"] == feedback_style["tokens"]["good"]
                assert feedback_style["borderLeftWidth"] >= 2

                # A new critical/blocked warning becomes visible as red error
                # styling without removing or duplicating historical feedback.
                proxy.execution.state = "communication_lost"
                page.evaluate("""() => window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'))""")
                critical_selector = (
                    "#operator-active-warnings "
                    ".operator-warning-item[data-warning='ems-communication-lost']")
                page.locator(critical_selector).wait_for(
                    state="visible", timeout=15000)
                assert page.locator(critical_selector).count() == 1
                critical_style = _message_style(page, critical_selector)
                assert critical_style["severity"] == "error"
                _assert_full_border(critical_style, "danger", "dangerSoft")
                assert "EMS regulation ended" in feedback.inner_text()
                warnings = page.locator(
                    "#operator-active-warnings .operator-warning-item")
                titles = [item.locator("summary strong").inner_text()
                          for item in warnings.all()]
                assert len(titles) == len(set(titles))

                # Authoritative resolution clears the obsolete live warning
                # while historical command feedback remains as feedback only.
                proxy.execution.state = "monitoring"
                proxy.execution.restoration_required = False
                page.evaluate("""() => window.dispatchEvent(new CustomEvent(
                    'ari:ems-controller-updated'))""")
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#operator-active-warnings "
                    ".operator-warning-item[data-warning="
                    "\"ems-communication-lost\"]').length === 0",
                    timeout=15000)
                assert page.locator(
                    "#operator-active-warnings .operator-warning-item"
                    "[data-warning='ems-communication-lost']").count() == 0
                assert "EMS communication lost" not in page.locator(
                    "#control-unified-overview").inner_text()
                assert "EMS regulation ended" in feedback.inner_text()
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
