"""Focused Viewer browser regression for the Return to automatic EMS guard."""
from __future__ import annotations

import json

import pytest

from test_interactive_control_browser import (
    _open_control_workspace, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


class _ReturnGuardEmsProxy(_FakeEmsProxy):
    """Fake controller that mirrors the real already-active Start result."""

    def execution_action(self, action, payload=None):
        if action == "start" and self.execution.state == "active_regulation":
            self.execution.calls.append((action, dict(payload or {})))
            return {
                "request_status": "success",
                "message": "EMS is already active; no change needed",
                "physical_transmission": False,
            }
        return super().execution_action(action, payload)


def test_labor_return_to_ems_guard_and_green_line_distinguish_monitoring_from_active(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _ReturnGuardEmsProxy()
    proxy.execution.state = "monitoring"
    service["runtime"].ems_controller_proxy = proxy

    def restore_lab_manual_history(route):
        response = route.fetch()
        payload = response.json()
        manual = payload.setdefault("manual_research", {})
        operator = manual.setdefault("operator_status", {})
        operator["state"] = "restoration_verified"
        operator["label"] = "Restoration successfully verified"
        operator["tone"] = "good"
        route.fulfill(status=response.status,
                      content_type="application/json",
                      body=json.dumps(payload))

    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.route("**/api/v1/ems/devices/inverter_lab/control*",
                       restore_lab_manual_history)
            try:
                _open_control_workspace(page, service)
                page.locator("#device-select").select_option(
                    service["lab"].id)
                page.wait_for_function(
                    """() => (document.getElementById('control-status-text')
                        ?.textContent || '').includes('Labor synthetic')""",
                    timeout=15000)
                page.wait_for_function(
                    """() => (document.getElementById('unified-ownership')
                        ?.textContent || '').includes(
                        'EMS controller running (monitoring, not regulating)')""",
                    timeout=15000)
                ownership = page.locator("#unified-ownership").inner_text()
                assert "monitoring, not regulating" in ownership
                return_button = page.locator("#control-ems-return")
                assert return_button.is_visible() and return_button.is_enabled()

                # Monitoring is not treated as active: no Start action is sent
                # and the green success line is replaced by a clear warning.
                calls_before = len(proxy.execution.calls)
                return_button.click()
                feedback = page.locator("#unified-feedback")
                feedback.wait_for(state="visible", timeout=10000)
                page.wait_for_function(
                    """() => (document.getElementById('unified-feedback')
                        ?.textContent || '').includes(
                        'EMS controller is running in monitoring')""",
                    timeout=10000)
                assert "start it from the EMS Controller panel" in (
                    feedback.inner_text())
                assert feedback.get_attribute("data-tone") == "warning"
                assert len(proxy.execution.calls) == calls_before

                # Active regulation keeps the existing return action and the
                # green-line wording reflects real active regulation.
                proxy.execution.state = "active_regulation"
                page.evaluate("""() => window.dispatchEvent(
                    new CustomEvent('ari:ems-controller-updated'))""")
                page.wait_for_function(
                    """() => (document.getElementById('unified-ownership')
                        ?.textContent || '').includes('EMS regulation active')""",
                    timeout=15000)
                ownership = page.locator("#unified-ownership").inner_text()
                assert "EMS regulation active" in ownership
                assert page.locator("#control-ems-return").is_visible()
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#control-ems-return").click()
                page.wait_for_function(
                    """() => (document.getElementById('unified-feedback')
                        ?.textContent || '').includes(
                        'EMS is already active; no change needed')""",
                    timeout=15000)
                assert proxy.execution.calls[-1][0] == "start"
                assert page.locator(
                    "#unified-feedback").get_attribute("data-tone") == "good"
                assert not errors, errors
            finally:
                try:
                    page.unroute_all(behavior="ignoreErrors")
                except Exception:
                    pass
                page.close()
                browser.close()
    finally:
        service["stop"]()
