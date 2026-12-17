"""Browser acceptance for the restricted interactive inverter control panel."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_ems_browser import _new_harness_page, _open_populated_workspace, _start_service
from test_interactive_control import _seed_control_evidence


def test_interactive_control_browser_session_review_apply_restore_and_end(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_service(tmp_path, enabled=True)
    try:
        _seed_control_evidence(service["production"], service["home"],
                               datetime.now(timezone.utc) - timedelta(seconds=1))
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context, page, errors = _new_harness_page(
                browser, service, viewport={"width": 1520, "height": 940})
            try:
                page.locator("#device-select").select_option(service["home"].id)
                page.locator("#ems-open").click()
                drawer = page.locator('[data-drawer="ems"]')
                drawer.wait_for(state="visible", timeout=10000)
                page.locator("#ems-control-parameter-body "
                             'tr[data-control-parameter="gdes_w"]').wait_for(
                    timeout=10000)
                assert "Physical execution restricted" in \
                    page.locator("#ems-control-banner").inner_text()
                assert "preparation/review only" in \
                    page.locator("#ems-control-banner").inner_text()
                # Actual physical values and read-only extended fields are shown.
                gdes_row = page.locator(
                    '#ems-control-parameter-body tr[data-control-parameter="gdes_w"]')
                assert "0 W" in gdes_row.inner_text()
                ext_row = page.locator(
                    '#ems-control-parameter-body '
                    'tr[data-control-parameter="allowed_feed_in_w"]')
                assert "0 W" in ext_row.inner_text()
                assert "Read-only" in ext_row.inner_text()
                ext_action = page.locator(
                    '#ems-control-parameter-body '
                    'tr[data-control-parameter="timeout_action"]')
                assert "Read-only" in ext_action.inner_text()
                # Proposed editing is disabled until a session is requested.
                gdes_input = gdes_row.locator("input")
                assert gdes_input.is_disabled()
                assert page.locator('[data-drawer="ems"] input[type="range"]').count() == 0

                page.locator("#ems-control-session").click()
                page.locator("#ems-control-session-state").get_by_text(
                    "Active session", exact=False).wait_for(timeout=10000)
                assert "no physical command transmitted" in \
                    page.locator("#ems-control-message").inner_text().lower()
                assert not gdes_input.is_disabled()

                # Editing a proposal never transmits and triggers validation/review data.
                bup_input = page.locator(
                    '#ems-control-parameter-body tr[data-control-parameter="bup_w"] input')
                bup_input.fill("150")
                bup_input.dispatch_event("change")
                page.locator("#ems-control-message").get_by_text(
                    "Proposal updated", exact=False).wait_for(timeout=10000)
                # Read-only fields have no editable input.
                assert ext_row.locator("input").count() == 0

                page.locator("#ems-control-review").click()
                page.locator("#ems-control-message").get_by_text(
                    "Command reviewed", exact=False).wait_for(timeout=10000)
                page.locator("#ems-control-review-details summary").click()
                review_text = page.locator("#ems-control-review-body").inner_text()
                assert "six_word_v122_community" in review_text
                assert "ten_word_v141_v143" in review_text
                assert "firmware_write_applicability=unverified" in review_text
                assert "executable=false" in review_text

                page.locator("#ems-control-apply").click()
                page.locator("#ems-control-message").get_by_text(
                    "physical_execution_restricted", exact=False).wait_for(timeout=10000)
                review_text = page.locator("#ems-control-review-body").inner_text()
                assert "Last apply: REFUSED_PRECONDITIONS_NOT_SATISFIED" in review_text
                assert "firmware_write_width_unverified" in review_text
                assert "physical_transmission=false" in review_text

                page.locator("#ems-control-restore").click()
                page.locator("#ems-control-message").get_by_text(
                    "PREPARED_RESTORATION_NOT_EXECUTED", exact=False).wait_for(
                    timeout=10000)
                review_text = page.locator("#ems-control-review-body").inner_text()
                assert "Last restore preview: PREPARED_RESTORATION_NOT_EXECUTED" in review_text
                assert "Restoration plan:" in review_text

                page.locator("#ems-control-end").click()
                page.locator("#ems-control-message").get_by_text(
                    "Control session ended", exact=False).wait_for(timeout=10000)
                page.locator("#ems-control-session-state").get_by_text(
                    "No active control session", exact=False).wait_for(timeout=10000)
                assert page.locator("#ems-control-session").is_enabled()
                assert page.locator("#ems-control-apply").is_disabled()

                # Command/session events become non-measurement markers in the
                # existing measurement history chart.
                page.locator('[data-drawer="ems"] [data-close]').click()
                page.locator("#history-plot .history-command-event").first.wait_for(
                    state="attached", timeout=12000)
                assert page.locator("#history-plot .history-command-event").count() >= 2
                # Capture private deployment evidence outside Git.
                page.screenshot(path="/tmp/opencode/arisoft-interactive-control.png",
                                full_page=True)
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
