"""Focused browser acceptance for the compact EMS operator redesign."""
from __future__ import annotations

import pytest

from ari_sofar.ems.simulator import encode_passive_setpoints
from test_interactive_control_browser import (
    _apply_control, _authorize_ui, _open_advanced, _open_control_details,
    _open_control_workspace, _open_research, _select_mode, _start_control_service,
)


def _assert_no_page_overflow(page):
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= "
        "document.documentElement.clientWidth + 1") is True


def test_operator_redesign_header_modes_pending_discard_empty_and_confirm_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _open_control_details(page)
                # Diagnostic operator header: selected inverter, verified mode,
                # session/authorization/restoration, available commands, and
                # both operator actions remain present (disabled when locked).
                assert "ARI synthetic" in page.locator("#control-status-text").inner_text()
                assert page.locator("#control-verified-mode").inner_text().strip() == (
                    "Self-use (0)")
                assert page.locator("#control-session-state").inner_text().strip() == "Inactive"
                assert page.locator("#control-authorization-state").inner_text().strip() == "None"
                assert page.locator("#control-budget-state").inner_text().strip() == "—"
                assert page.locator("#control-restoration-reserve").inner_text().strip() == "—"
                assert page.locator("#control-restoration-state").is_visible()
                assert page.locator("#control-authorize-open").is_hidden()
                assert page.locator("#operator-restoration-choice").count() == 0
                assert page.locator("#control-authority-local").is_visible()

                # Local mode shows monitoring summary/live data only; Manual
                # settings and operating-mode editor remain hidden.
                assert page.locator("#control-mode-choice-card").is_hidden()
                assert page.locator("#control-settings-card").is_hidden()
                assert page.locator("#control-apply-changes").is_hidden()
                assert page.locator("#control-live-strip").is_visible()
                assert page.locator("#control-live-grid .control-metric").count() == 4
                labels = page.locator("#control-live-grid .control-metric-label").all()
                assert [item.inner_text().strip() for item in labels] == [
                    "Battery active power", "Grid / PCC active power",
                    "Inverter AC active power", "DC input active power"]
                assert page.locator("#control-response-card").is_visible()

                lab = service["lab"].id
                page.locator("#device-select").select_option(lab)
                page.wait_for_function(
                    """() => (document.getElementById('control-status-text')?.textContent
                        || '').includes('Labor synthetic')""",
                    timeout=15000)
                assert page.locator("#control-mode-choice-card").is_hidden()
                page.locator("#device-select").select_option(service["home"].id)
                page.wait_for_function(
                    """() => (document.getElementById('control-status-text')?.textContent
                        || '').includes('ARI synthetic')""",
                    timeout=15000)
                assert service["fake_client"].writes == []

                _authorize_ui(page)
                # Manual mode exposes operating modes, settings and Apply/Discard.
                for mode in (0, 3, 4):
                    assert page.locator(f"#control-mode-segment-{mode}").is_visible()
                assert page.locator("#control-schedule-block").is_hidden()
                assert page.locator("#control-self-use-block").is_visible()
                assert page.locator("#control-advanced > summary").is_visible()
                assert not page.locator("#control-advanced").evaluate("e => e.open")
                assert page.locator("#control-research-details > summary").is_visible()
                assert not page.locator("#control-research-details").evaluate("e => e.open")
                assert page.locator("#control-apply-changes").is_visible()
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-discard-changes").is_disabled()
                assert page.locator("#control-budget-state").inner_text().strip() != "—"
                assert "remaining" in page.locator("#control-session-state").inner_text()
                assert "Authorized" in page.locator("#control-authorization-state").inner_text()

                # Desired mode and mode-specific settings are local drafts;
                # selection never transmits. Modified values are highlighted.
                _select_mode(page, "3")
                assert page.locator("#control-mode-actual").inner_text().strip() == "Self-use (0)"
                assert "selected Passive (3)" in page.locator(
                    "#control-mode-verified").inner_text()
                assert "Operating mode" in page.locator("#control-pending-summary").inner_text()
                assert page.locator("#control-schedule-block").is_visible()
                assert page.locator("#control-self-use-block").is_hidden()
                assert page.locator("#control-apply-changes").is_enabled()
                assert service["fake_client"].writes == []
                for short, value in (("gdes", "120"), ("blo", "40"), ("bup", "200")):
                    page.locator(f"#control-{short}-number").fill(value)
                    page.locator(f"#control-{short}-number").dispatch_event("input")
                page.wait_for_function(
                    """() => {
                        const text = document.getElementById('control-pending-summary')
                            ?.textContent || '';
                        return text.includes('120 W') && text.includes('40 W')
                            && text.includes('200 W')
                            && text.includes('Maximum battery charging power');
                    }""",
                    timeout=5000)
                summary = page.locator("#control-pending-summary").inner_text()
                assert "Operating mode" in summary
                assert "Grid power target" in summary
                assert "Battery minimum" in summary
                assert "Maximum battery charging power" in summary
                assert "(Gdes)" not in summary and "(Blo)" not in summary
                assert "(Bup)" not in summary
                steps = page.locator("#control-pending-steps").inner_text()
                assert "Switch to Passive (3)" in steps
                assert "Passive schedule" in steps
                for short in ("gdes", "blo", "bup"):
                    assert "is-modified" in (
                        page.locator(f"#control-{short}-number")
                        .locator("xpath=ancestor::*[@data-schedule]")
                        .get_attribute("class") or "")

                # Discard restores verified values and clears desired mode with
                # no write.
                page.locator("#control-discard-changes").click()
                page.wait_for_function(
                    "() => document.getElementById('control-pending-summary')"
                    "?.textContent?.trim() === 'No pending changes'",
                    timeout=5000)
                assert page.locator("#control-mode-actual").inner_text().strip() == "Self-use (0)"
                assert page.locator("#control-mode-segment-0").get_attribute(
                    "aria-checked") == "true"
                assert page.locator("#control-schedule-block").is_hidden()
                assert page.locator("#control-self-use-block").is_visible()
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-discard-changes").is_disabled()
                assert service["fake_client"].writes == []

                # Switching desired mode never retains hidden proposals from
                # another mode; returning shows verified values again.
                _select_mode(page, "3")
                page.locator("#control-gdes-number").fill("120")
                page.locator("#control-gdes-number").dispatch_event("input")
                page.wait_for_function(
                    """() => (document.getElementById('control-pending-summary')
                        ?.textContent || '').includes('120 W')""",
                    timeout=5000)
                _select_mode(page, "4")
                assert page.locator("#control-schedule-block").is_hidden()
                assert page.locator("#control-peak-shaving-block").is_visible()
                _select_mode(page, "0")
                page.wait_for_function(
                    "() => document.getElementById('control-pending-summary')"
                    "?.textContent?.trim() === 'No pending changes'",
                    timeout=5000)
                assert page.locator("#control-apply-changes").is_disabled()
                _select_mode(page, "3")
                assert page.locator("#control-gdes-number").input_value() == "0"
                assert page.locator("#control-blo-number").input_value() == "0"
                assert page.locator("#control-bup-number").input_value() == "0"
                assert "120" not in page.locator("#control-pending-summary").inner_text()
                page.locator("#control-discard-changes").click()
                page.wait_for_function(
                    "() => document.getElementById('control-pending-summary')"
                    "?.textContent?.trim() === 'No pending changes'",
                    timeout=5000)

                # Empty input is never interpreted as zero; Apply is disabled
                # with a plain-English reason, and Discard restores verified.
                _select_mode(page, "3")
                page.locator("#control-gdes-number").fill("")
                page.locator("#control-gdes-number").dispatch_event("input")
                page.wait_for_function(
                    """() => /Grid power target is empty/.test(
                        document.getElementById('control-apply-reason')?.textContent || '')""",
                    timeout=5000)
                assert page.locator("#control-apply-changes").is_disabled()
                assert page.locator("#control-discard-changes").is_enabled()
                assert "empty" in page.locator("#control-pending-summary").inner_text().lower()
                assert service["fake_client"].writes == []
                page.locator("#control-discard-changes").click()
                page.wait_for_function(
                    """() => document.getElementById('control-gdes-number')?.value === '0'""",
                    timeout=5000)

                # Empty Peak Shaving threshold is also rejected locally.
                _select_mode(page, "4")
                page.locator("#control-peak-threshold-1-value").fill("")
                page.locator("#control-peak-threshold-1-value").dispatch_event("input")
                page.wait_for_function(
                    """() => /empty/.test(
                        document.getElementById('control-apply-reason')?.textContent || '')""",
                    timeout=5000)
                assert page.locator("#control-apply-changes").is_disabled()
                assert service["fake_client"].writes == []
                page.locator("#control-discard-changes").click()
                _select_mode(page, "0")

                # Multi-command plan: explain and confirm; cancel sends nothing;
                # accept applies Passive mode then the atomic schedule block.
                _select_mode(page, "3")
                for short, value in (("gdes", "150"), ("blo", "100"), ("bup", "250")):
                    page.locator(f"#control-{short}-number").fill(value)
                    page.locator(f"#control-{short}-number").dispatch_event("input")
                page.wait_for_function(
                    "() => !document.getElementById('control-apply-changes').disabled",
                    timeout=5000)
                page.locator("#control-apply-changes").click()
                confirm = page.locator("#control-confirm-modal")
                confirm.wait_for(state="visible", timeout=5000)
                confirm_text = confirm.inner_text()
                assert "Apply 2 supervised commands" in confirm_text
                assert "Switch to Passive (3)" in confirm_text
                assert "Apply Passive schedule" in confirm_text
                assert "control-modal-table" in confirm.locator(
                    "#control-confirm-body").inner_html()
                assert "control-modal-technical" in confirm.locator(
                    "#control-confirm-body").inner_html()
                assert service["fake_client"].writes == []
                page.locator("#control-confirm-cancel").click()
                confirm.wait_for(state="hidden", timeout=5000)
                assert "cancelled" in page.locator("#control-message").inner_text().lower()
                assert "Grid power target" in page.locator(
                    "#control-pending-summary").inner_text()

                page.locator("#control-apply-changes").click()
                confirm.wait_for(state="visible", timeout=5000)
                page.locator("#control-confirm-action").click()
                confirm.wait_for(state="hidden", timeout=5000)
                page.wait_for_function(
                    """() => document.getElementById('control-pending-summary')
                        ?.textContent?.trim() === 'No pending changes'""",
                    timeout=25000)
                message = page.locator("#control-message").inner_text()
                assert "Applied 2 changes and verified" in message
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1187, encode_passive_setpoints(150, 100, 250))]
                assert page.locator("#control-mode-actual").inner_text().strip() == "Passive (3)"
                page.wait_for_function(
                    """() => /150 W/.test(
                        document.getElementById('control-gdes-verified')?.textContent || '')
                        && /100 W/.test(
                        document.getElementById('control-blo-verified')?.textContent || '')
                        && /250 W/.test(
                        document.getElementById('control-bup-verified')?.textContent || '')""",
                    timeout=10000)
                assert page.locator("#control-apply-changes").is_disabled()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_operator_redesign_advanced_responsive_themes_and_live_response_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_control_workspace(page, service)
                _authorize_ui(page)
                # Advanced controls stay collapsed by default and group
                # commissioned function families without losing controls.
                assert not page.locator("#control-advanced").evaluate("e => e.open")
                _open_advanced(page)
                advanced = page.locator("#control-advanced").inner_text()
                for expected in ("Inverter AC", "Grid connection", "Commissioning"):
                    assert expected in advanced
                assert page.locator("#control-remote-mode option").count() == 4
                assert page.locator("#control-commissioning > summary").is_visible()
                assert not page.locator("#control-commissioning").evaluate("e => e.open")
                # Live response and four prioritized measurements remain visible
                # across full and side-by-side widths and all themes.
                for theme in ("dark", "light", "instrument"):
                    page.evaluate("""theme => {
                      for (let i = 0; i < 3 &&
                           document.documentElement.dataset.theme !== theme; i++)
                        document.getElementById('theme-toggle').click();
                    }""", theme)
                    assert page.evaluate("document.documentElement.dataset.theme") == theme
                    for width, height in ((1920, 1080), (960, 1080), (720, 900)):
                        page.set_viewport_size({"width": width, "height": height})
                        page.wait_for_timeout(150)
                        _assert_no_page_overflow(page)
                        assert page.locator("#control-live-strip").is_visible()
                        assert page.locator("#control-live-grid .control-metric").count() == 4
                        assert page.locator("#control-response-card").is_visible()
                        assert page.locator("#control-apply-changes").is_visible()
                        assert page.locator("#control-discard-changes").is_visible()
                        metrics = page.locator("#control-live-grid").evaluate(
                            """el => ({client: el.clientWidth, scroll: el.scrollWidth,
                                       metrics: el.querySelectorAll('.control-metric').length})""")
                        assert metrics["scroll"] <= metrics["client"] + 1
                        assert metrics["metrics"] == 4
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
