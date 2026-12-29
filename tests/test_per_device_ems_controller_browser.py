"""Focused Viewer browser test for per-device EMS controller proxy routing."""
from __future__ import annotations

import pytest

from test_interactive_control_browser import _start_control_service
from test_phase9c_operator_workflow_browser import _FakeEmsProxy


class _TrackingEmsProxy(_FakeEmsProxy):
    def __init__(self, tag: str):
        super().__init__()
        self.tag = tag
        self.status_calls = 0
        self.control_calls = 0
        self.actions = []

    def status_payload(self, *, events_limit=50):
        self.status_calls += 1
        payload = super().status_payload(events_limit=events_limit)
        payload["controller"]["service_version"] = self.tag
        return payload

    def control_payload(self):
        self.control_calls += 1
        payload = super().control_payload()
        payload["control"]["service_version"] = self.tag
        return payload

    def execution_action(self, action, payload=None):
        self.actions.append(action)
        return super().execution_action(action, payload)


def test_labor_controller_actions_route_to_toshi_proxy_and_ari_stays_ari(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    home_proxy = _TrackingEmsProxy("ari-controller")
    lab_proxy = _TrackingEmsProxy("toshi-controller")
    runtime = service["runtime"]
    runtime.ems_controller_proxy = home_proxy
    runtime.ems_controller_proxies = {"inverter_lab": lab_proxy}
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                baseline_home_status = home_proxy.status_calls
                baseline_home_control = home_proxy.control_calls
                page.locator("#device-select").select_option(
                    service["lab"].id)
                page.locator("#control-open").click()
                page.locator("#inverter-control-panel").wait_for(
                    state="visible", timeout=10000)
                page.wait_for_function(
                    """() => document.getElementById('unified-ownership')
                        ?.textContent?.includes('Automatic')""",
                    timeout=15000)
                page.wait_for_function(
                    """() => (document.getElementById(
                        'inverter-control-panel')?.textContent || '')
                        .includes('toshi-controller')""",
                    timeout=15000)
                assert lab_proxy.status_calls > 0
                assert lab_proxy.control_calls > 0
                assert home_proxy.status_calls == baseline_home_status
                assert home_proxy.control_calls == baseline_home_control
                assert home_proxy.actions == []

                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#ems-manual-control-open").click()
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'manual'", timeout=15000)
                assert lab_proxy.actions == ["manual-control"]
                assert home_proxy.actions == []
                lab_status_before_home = lab_proxy.status_calls

                page.locator("#device-select").select_option(
                    service["home"].id)
                page.wait_for_function(
                    """() => (document.getElementById(
                        'control-status-text')?.textContent || '')
                        .includes('ARI synthetic')""",
                    timeout=15000)
                page.wait_for_function(
                    """() => (document.getElementById(
                        'inverter-control-panel')?.textContent || '')
                        .includes('ari-controller')""",
                    timeout=15000)
                assert home_proxy.status_calls > baseline_home_status
                assert home_proxy.control_calls > baseline_home_control
                assert lab_proxy.status_calls == lab_status_before_home

                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#ems-manual-control-open").click()
                page.wait_for_function(
                    "() => document.getElementById('unified-ownership')"
                    "?.dataset.ownership === 'manual'", timeout=15000)
                assert home_proxy.actions == ["manual-control"]
                assert lab_proxy.actions == ["manual-control"]
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
