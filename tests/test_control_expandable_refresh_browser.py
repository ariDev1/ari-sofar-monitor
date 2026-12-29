"""Focused Viewer-only regression: Inverter Control expandable rows stay open.

Synthetic fixture only; no device, database, gateway, controller or production
service is accessed.
"""
from __future__ import annotations

import json
import time

import pytest

from test_interactive_control_browser import (
    _open_control_details, _open_control_workspace, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


def _wait_status_refreshes(page, calls, delta=2, timeout=25.0):
    target = calls["status"] + delta
    deadline = time.monotonic() + timeout
    while calls["status"] < target and time.monotonic() < deadline:
        page.wait_for_timeout(200)
    assert calls["status"] >= target, calls["status"]


def _storage_warning_route(route):
    response = route.fetch()
    payload = response.json()
    payload["warnings"] = ["Available disk space is critically low."]
    route.fulfill(status=response.status, content_type="application/json",
                  body=json.dumps(payload))


def test_inverter_control_expandable_rows_survive_refreshes_and_reset_on_device_change(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _FakeEmsProxy()
    proxy.execution.state = "manual_ownership"
    service["runtime"].ems_controller_proxy = proxy
    calls = {"status": 0}
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: calls.__setitem__(
                "status", calls["status"] + 1)
                if "/api/v1/ems-controller/status" in request.url else None)
            page.route("**/api/v1/storage", _storage_warning_route)
            try:
                _open_control_workspace(page, service)
                # Storage warning is rendered as an expandable summary row.
                warning = page.locator(
                    "details.operator-warning-item[data-warning='storage']")
                warning.wait_for(state="visible", timeout=15000)
                assert "Storage warning" in warning.inner_text()
                warning.locator(":scope > summary").click()
                assert warning.evaluate("node => node.open") is True
                assert warning.locator(".operator-warning-detail").is_visible()

                # Other expandable rows across the Inverter Control panel.
                _open_control_details(page)
                advanced = page.locator("#control-advanced")
                advanced.locator(":scope > summary").click()
                research = page.locator("#control-research-details")
                research.locator(":scope > summary").click()
                operator_details = page.locator("#control-operator-details")
                operator_details.locator(":scope > summary").click()
                acquisition = page.locator(
                    "details[data-section='acquisition']")
                acquisition.locator(":scope > summary").click()
                technical = page.locator("details[data-section='technical']")
                technical.locator(":scope > summary").click()
                for node in (advanced, research, operator_details,
                             acquisition, technical,
                             page.locator("#control-details-diagnostics")):
                    assert node.evaluate("element => element.open") is True

                # At least two periodic Viewer refresh cycles.
                start = calls["status"]
                _wait_status_refreshes(page, calls, 2)
                assert calls["status"] >= start + 2
                warning_after = page.locator(
                    "details.operator-warning-item[data-warning='storage']")
                assert warning_after.evaluate("node => node.open") is True
                assert warning_after.locator(
                    ".operator-warning-detail").is_visible()
                for selector in (
                        "#control-advanced", "#control-research-details",
                        "#control-operator-details",
                        "#control-details-diagnostics",
                        "details[data-section='acquisition']",
                        "details[data-section='technical']"):
                    assert page.locator(selector).evaluate(
                        "element => element.open") is True, selector

                # User close persists across another refresh while siblings stay open.
                warning_after.locator(":scope > summary").click()
                assert warning_after.evaluate("node => node.open") is False
                _wait_status_refreshes(page, calls, 1)
                warning_closed = page.locator(
                    "details.operator-warning-item[data-warning='storage']")
                assert warning_closed.evaluate("node => node.open") is False
                assert page.locator("#control-advanced").evaluate(
                    "element => element.open") is True
                assert page.locator("#control-research-details").evaluate(
                    "element => element.open") is True

                # Reopen before switching devices; state is kept per device
                # and must not be carried from one device to another.
                warning_closed.locator(":scope > summary").click()
                assert warning_closed.evaluate("node => node.open") is True
                lab = service["lab"].id
                page.locator("#device-select").select_option(lab)
                page.wait_for_function(
                    """() => (document.getElementById('control-status-text')
                        ?.textContent || '').includes('Labor synthetic')""",
                    timeout=15000)
                lab_warning = page.locator(
                    "details.operator-warning-item[data-warning='storage']")
                lab_warning.wait_for(state="visible", timeout=10000)
                assert lab_warning.evaluate("node => node.open") is False
                assert page.locator("#control-advanced").evaluate(
                    "element => element.open") is False
                assert page.locator("#control-research-details").evaluate(
                    "element => element.open") is False
                # Open Lab's own storage warning; switching back must restore
                # Home's own state, not Lab's.
                lab_warning.locator(":scope > summary").click()
                assert lab_warning.evaluate("node => node.open") is True
                page.locator("#device-select").select_option(
                    service["home"].id)
                page.wait_for_function(
                    """() => (document.getElementById('control-status-text')
                        ?.textContent || '').includes('ARI synthetic')""",
                    timeout=15000)
                home_warning = page.locator(
                    "details.operator-warning-item[data-warning='storage']")
                home_warning.wait_for(state="visible", timeout=10000)
                assert home_warning.evaluate("node => node.open") is True
                assert page.locator("#control-advanced").evaluate(
                    "element => element.open") is True
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
