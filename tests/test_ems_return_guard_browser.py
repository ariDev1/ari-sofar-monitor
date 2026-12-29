"""Focused Viewer browser regression for truthful Return to automatic EMS gating."""
from __future__ import annotations

import json

import pytest

from test_interactive_control_browser import (
    _open_control_workspace, _start_control_service,
)
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


class _CountingReturnEmsProxy(_FakeEmsProxy):
    """Fake controller that records any Start attempt from the Viewer."""

    def execution_action(self, action, payload=None):
        if action == "start":
            self.execution.calls.append((action, dict(payload or {})))
            return {
                "request_status": "success",
                "message": "EMS is already active; no change needed",
                "physical_transmission": False,
            }
        return super().execution_action(action, payload)


def test_labor_return_to_ems_hidden_without_manual_ownership_despite_history(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    proxy = _CountingReturnEmsProxy()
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
                # Historical manual operator status is not current manual
                # ownership: never render an enabled Return to automatic EMS.
                assert page.locator("#control-ems-return").count() == 0
                calls_before = len(proxy.execution.calls)

                # Active regulation likewise has no manual ownership/session.
                proxy.execution.state = "active_regulation"
                page.evaluate("""() => window.dispatchEvent(
                    new CustomEvent('ari-ems-controller-updated'))""")
                page.wait_for_function(
                    """() => (document.getElementById('unified-ownership')
                        ?.textContent || '').includes('EMS regulation active')""",
                    timeout=15000)
                ownership = page.locator("#unified-ownership").inner_text()
                assert "EMS regulation active" in ownership
                assert "Manual operation" not in page.locator(
                    "#unified-operation").inner_text()
                assert page.locator("#control-ems-return").count() == 0
                takeover = page.locator("#ems-manual-control-open")
                assert takeover.is_visible() and takeover.is_enabled()
                assert len(proxy.execution.calls) == calls_before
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
