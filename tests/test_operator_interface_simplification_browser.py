"""Focused browser acceptance for the simplified operator control interface.

Synthetic temporary database and fake physical client only; no real device,
gateway, production database or service is used.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from test_interactive_control_browser import (
    _authorize_ui, _open_control_workspace, _select_mode,
    _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy

SCREENSHOT_DIR = Path(os.environ.get(
    "OPERATOR_UI_SCREENSHOT_DIR",
    "/tmp/opencode/operator-interface-simplification"))


def _screenshot(page, name):
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOT_DIR / name), full_page=True)


def test_operator_primary_summary_mode_destination_and_advanced_browser(tmp_path):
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
                # Primary operator summary is immediately understandable.
                overview_text = page.locator(
                    "#control-unified-overview").inner_text().lower()
                for label in ("operating now", "selected mode", "regulated by",
                              "current applied settings"):
                    assert label in overview_text
                assert page.locator("#unified-mode").inner_text().strip() == (
                    "Self-use (0)")
                assert page.locator("#unified-selected-mode").inner_text().strip() == (
                    "Self-use (0)")
                assert "Matches current mode" in page.locator(
                    "#unified-selected-mode-detail").inner_text()
                assert "Inverter itself" in page.locator(
                    "#unified-ownership").inner_text()
                assert "Self-use" in page.locator("#unified-applied").inner_text()
                assert page.locator("#control-mode-segment-0").inner_text()
                assert "Inverter manages" in page.locator(
                    "#control-mode-segment-0").inner_text()
                assert "External schedule" in page.locator(
                    "#control-mode-segment-3").inner_text()

                # Ownership/restoration/auth/technical details are in the
                # collapsed advanced section; critical warning location remains
                # available in the primary overview.
                advanced = page.locator("#control-details-diagnostics")
                assert advanced.is_visible()
                assert not advanced.evaluate("node => node.open")
                assert "ownership" in advanced.locator(
                    ":scope > summary").inner_text().lower()
                assert "restoration" in advanced.locator(
                    ":scope > summary").inner_text().lower()
                assert page.locator("#unified-ownership-detail").count() == 1
                assert page.locator("#unified-restoration").count() == 1
                assert page.locator(
                    "#operator-primary-actions-heading").is_visible()
                assert "available operator actions" in page.locator(
                    "#operator-primary-actions-heading").inner_text().lower()

                _authorize_ui(page)
                _select_mode(page, "3")
                assert page.locator("#unified-selected-mode").inner_text().strip() == (
                    "Passive (3)")
                assert "Pending confirmation" in page.locator(
                    "#unified-selected-mode-detail").inner_text()
                destination = page.locator("#control-pending-destination")
                assert destination.is_visible()
                destination_text = destination.inner_text()
                assert "Passive (3)" in destination_text
                assert "Grid target 0 W" in destination_text
                assert "Battery minimum 0 W" in destination_text
                assert "Max charging power 0 W" in destination_text
                assert "Gdes" not in destination_text
                assert "Blo" not in destination_text
                assert "Bup" not in destination_text
                _screenshot(page, "control-panel-passive-destination.png")

                # Every operating-mode transition shows its actual destination
                # before confirmation; cancel sends no command.
                seen = {}

                def dismiss(dialog):
                    seen["message"] = dialog.message
                    dialog.dismiss()

                page.once("dialog", dismiss)
                page.locator("#control-apply-changes").click()
                page.wait_for_timeout(200)
                assert "Operating-mode transition:" in seen["message"]
                assert "Self-use (0) → Passive (3)" in seen["message"]
                assert "Grid target 0 W" in seen["message"]
                assert "Battery minimum 0 W" in seen["message"]
                assert service["fake_client"].writes == []
                assert "cancelled" in page.locator(
                    "#control-message").inner_text().lower()

                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#control-apply-changes").click()
                page.wait_for_function(
                    "() => document.getElementById('unified-mode')"
                    "?.textContent?.trim() === 'Passive (3)'", timeout=30000)
                assert service["fake_client"].writes == [(0x1110, [3])]
                assert page.locator("#unified-selected-mode").inner_text().strip() == (
                    "Passive (3)")
                assert "Matches current mode" in page.locator(
                    "#unified-selected-mode-detail").inner_text()
                assert "Passive" in page.locator("#unified-applied").inner_text()
                assert "Grid target 0 W" in page.locator(
                    "#unified-applied").inner_text()

                # Switching back to Self-use shows the exact Self-use
                # destination before confirmation and preserves safeguards.
                _select_mode(page, "0")
                self_use_destination = page.locator(
                    "#control-pending-destination").inner_text()
                assert "Self-use (0)" in self_use_destination
                assert "inverter manages" in self_use_destination.lower()
                seen.clear()
                page.once("dialog", lambda dialog: (
                    seen.__setitem__("message", dialog.message), dialog.accept()))
                page.locator("#control-apply-changes").click()
                page.wait_for_function(
                    "() => document.getElementById('unified-mode')"
                    "?.textContent?.trim() === 'Self-use (0)'", timeout=30000)
                assert "Passive (3) → Self-use (0)" in seen["message"]
                assert service["fake_client"].writes == [
                    (0x1110, [3]), (0x1110, [0])]
                _screenshot(page, "control-panel-self-use.png")
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_external_ems_summary_stays_compact_and_manual_controls_wait(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    service["runtime"].ems_controller_proxy = _FakeEmsProxy()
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
                assert page.locator("#unified-mode").inner_text().strip() == (
                    "Passive (3)")
                regulator = page.locator("#unified-ownership").inner_text()
                assert "External EMS" in regulator
                assert "Automatic EMS regulation" in regulator
                applied = page.locator("#unified-applied").inner_text()
                assert "Passive" in applied
                assert "Grid target 0 W" in applied
                assert "Battery minimum 100 W" in applied
                assert "Max charging power 400 W" in applied
                assert page.locator("#control-settings-card").is_hidden()
                assert page.locator("#control-change-bar").is_hidden()
                assert page.locator("#operator-actions-heading").is_visible()
                assert "Take manual control" in page.locator(
                    "#ems-manual-control-open").inner_text()
                assert not page.locator(
                    "#control-details-diagnostics").evaluate("node => node.open")
                assert "ownership" in page.locator(
                    "#control-details-diagnostics > summary").inner_text().lower()
                _screenshot(page, "control-panel-external-ems.png")
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
