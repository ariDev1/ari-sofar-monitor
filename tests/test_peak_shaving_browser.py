"""Browser acceptance for compact Peak Shaving mode/threshold UI."""
from __future__ import annotations

import pytest

from test_interactive_control_browser import (
    _authorize_ui, _open_control_workspace, _start_control_service,
)
from test_peak_shaving_control import _seed_peak_thresholds
from test_unbalanced_support_physical import _seed_energy_storage_mode


def test_peak_shaving_compact_ui_selection_hides_passive_and_never_transmits(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    # Persisted observed state: Passive mode 3 and original thresholds 0/0.
    _seed_energy_storage_mode(service["production"], service["home"].id, 3)
    _seed_peak_thresholds(service["production"], service["home"].id, 0, 0)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1024, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            writes = []
            page.on("request", lambda request: writes.append((
                request.method, request.url))
                if request.method != "GET" and (
                    "/control/propose" in request.url or
                    "/control/review" in request.url or
                    "/control/apply" in request.url or
                    "/control/restore" in request.url) else None)
            _open_control_workspace(page, service)
            # Presets remain absent.
            assert page.locator("#control-preset-card").count() == 0
            assert page.locator("#control-preset-select").count() == 0
            _authorize_ui(page)
            page.wait_for_timeout(400)
            # In verified Passive mode the Passive schedule editor is visible.
            assert page.locator("#control-schedule-block").is_visible()
            assert page.locator("#control-peak-shaving-block").is_hidden()
            assert [item.get_attribute("value") for item in
                    page.locator("#control-mode-select option").all()] == [
                        "0", "3", "4"]

            # Selecting Peak Shaving only changes the draft/UI; no command
            # is transmitted and verified mode remains Passive (3).
            writes.clear()
            page.locator("#control-mode-select").select_option("4")
            page.wait_for_timeout(450)
            assert writes == []
            assert service["fake_client"].writes == []
            assert page.locator("#control-mode-actual").inner_text().strip() == "Passive (3)"
            assert page.locator("#control-schedule-block").is_hidden()
            assert page.locator("#control-schedule-body").is_hidden()
            peak = page.locator("#control-peak-shaving-block")
            assert peak.is_visible()
            text = peak.inner_text()
            for expected in (
                    "Peak Shaving thresholds", "Threshold 1 (0x1130/2)",
                    "Threshold 2 (0x1132/2)", "Current 0 W",
                    "Proposed 0 W", "Neutral labels", "2021",
                    "V1.41/V1.43", "100..65535 W", "0x1130/4",
                    "NVM", "does not clear stored thresholds",
                    "not established", "pending", "Apply settings"):
                assert expected.lower() in text.lower(), expected
            assert "import" in text.lower() and "export" in text.lower()
            assert peak.locator("input[type=number]").count() == 2
            for input_box in peak.locator("input[type=number]").all():
                assert input_box.get_attribute("min") == "100"
                assert input_box.get_attribute("max") == "65535"
            apply_button = page.locator("#control-peak-apply")
            assert apply_button.is_disabled()
            assert "pending" in (apply_button.get_attribute("title") or "").lower()
            assert page.locator("#control-restore-finish").count() == 1
            # Existing manual AC and restore controls remain present.
            assert page.locator("#control-remote-value").count() == 1
            assert page.locator("#control-bup-apply").count() == 1
            # Selecting back to Passive shows the Passive editor again and
            # still transmits nothing.
            page.locator("#control-mode-select").select_option("3")
            page.wait_for_timeout(300)
            assert writes == []
            assert service["fake_client"].writes == []
            assert page.locator("#control-schedule-block").is_visible()
            assert peak.is_hidden()

            # Compact responsive layout at narrow viewport: no peak-block
            # horizontal overflow and controls remain inside the viewport.
            page.set_viewport_size({"width": 390, "height": 844})
            page.locator("#control-mode-select").select_option("4")
            page.wait_for_timeout(300)
            metrics = peak.evaluate("""el => {
              const r = el.getBoundingClientRect();
              return {left: r.left, right: r.right, client: el.clientWidth,
                      scroll: el.scrollWidth, viewport: window.innerWidth};
            }""")
            assert metrics["left"] >= 0
            assert metrics["right"] <= metrics["viewport"] + 1
            assert metrics["scroll"] <= metrics["client"] + 1
            assert errors == []
            page.close()
            browser.close()
    finally:
        service["stop"]()
