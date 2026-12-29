"""Focused Viewer-only acceptance for unconfigured CHINT visibility and the
collapsed technical diagnostics block. Synthetic fixtures only.
"""
from __future__ import annotations

import json

import pytest

from nav_helpers import open_drawer
from test_workspace_browser import workspace_service


def _mark_diagnostics_details(page):
    page.evaluate("""() => {
      const node = document.querySelector('#control-technical-diagnostics details');
      if (node) node.dataset.testOldRender = 'true';
    }""")


def _wait_rendered_again(page):
    page.wait_for_function(
        """() => !document.querySelector(
            '#control-technical-diagnostics details[data-test-old-render="true"]')""",
        timeout=15000)


def _trigger_viewer_refresh(page):
    """Force one app refresh with a new cycle id so an open drawer re-renders."""
    state = {"cycle": 0, "handler": None}

    def latest(route):
        response = route.fetch()
        payload = response.json()
        state["cycle"] += 1
        if payload.get("cycle"):
            payload["cycle"]["cycle_id"] = (
                f"synthetic-refresh-{state['cycle']}")
        route.fulfill(status=response.status, content_type="application/json",
                      body=json.dumps(payload))

    state["handler"] = latest
    page.route("**/api/v1/devices/*/latest*", latest)
    page.evaluate("""() => {
      window.__realDateNow = Date.now;
      const real = window.__realDateNow;
      Date.now = () => real() + 11000;
      document.dispatchEvent(new Event('visibilitychange'));
    }""")


def _stop_forced_refresh(page):
    page.evaluate("""() => {
      if (window.__realDateNow) {
        Date.now = window.__realDateNow;
        delete window.__realDateNow;
      }
    }""")
    page.unroute("**/api/v1/devices/*/latest*")


def test_chint_menu_entry_hidden_unconfigured_and_reappears_when_configured(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    state = {"configured": False, "calls": 0}

    def meter_listing(route):
        state["calls"] += 1
        if state["configured"]:
            payload = {
                "configured": True,
                "meters": [{
                    "meter_id": "synthetic_meter",
                    "installation_id": workspace_service["first"].id,
                    "name": "Synthetic passive meter",
                    "data": {"observations": 1, "sessions": 0, "frames": 0},
                }],
            }
        else:
            payload = {"configured": False, "meters": []}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(payload))

    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.route("**/api/v1/meters", meter_listing)
        try:
            page.goto(workspace_service["url"])
            page.locator("#device-select option").nth(1).wait_for(
                state="attached", timeout=20000)
            page.wait_for_function(
                """() => (document.getElementById('meter-summary')?.textContent || '')
                  === 'Not configured'""", timeout=10000)
            assert state["calls"] >= 1
            meter_button = page.locator(
                '#console-monitoring [data-open="meter"]')
            assert meter_button.is_hidden()
            assert meter_button.get_attribute("hidden") is not None

            page.locator('[popovertarget="console-monitoring"]').click()
            menu = page.locator("#console-monitoring")
            menu.wait_for(state="visible", timeout=5000)
            assert menu.locator('[data-open="diagnostics"]').is_visible()
            assert menu.locator('[data-open="energy-counters"]').is_visible()
            assert menu.locator('[data-open="meter"]').is_hidden()
            page.keyboard.press("Escape")
            menu.wait_for(state="hidden", timeout=5000)

            # A later listing (configuration added) reveals the entry without
            # reloading the Viewer.
            state["configured"] = True
            calls_before = state["calls"]
            page.locator("#device-select").select_option(
                workspace_service["second"].id)
            page.wait_for_function(
                """() => {
                  const button = document.querySelector(
                    '#console-monitoring [data-open="meter"]');
                  return button && !button.hidden;
                }""", timeout=10000)
            assert state["calls"] > calls_before
            assert meter_button.get_attribute("hidden") is None
            page.locator('[popovertarget="console-monitoring"]').click()
            menu.wait_for(state="visible", timeout=5000)
            assert menu.locator('[data-open="meter"]').is_visible()
            page.keyboard.press("Escape")
            assert not errors, errors
        finally:
            page.close()
            browser.close()


def test_diagnostics_technical_block_default_collapsed_and_per_device(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    first = workspace_service["first"]
    second = workspace_service["second"]
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        try:
            page.goto(workspace_service["url"])
            page.locator("#device-select option").nth(1).wait_for(
                state="attached", timeout=20000)
            page.locator("#footer-cycle").get_by_text(
                "Received", exact=False).wait_for(timeout=20000)

            open_drawer(page, "diagnostics")
            drawer = page.locator('[data-drawer="diagnostics"]')
            drawer.wait_for(state="visible", timeout=10000)
            summary = page.locator(
                "#control-technical-diagnostics summary")
            summary.wait_for(state="visible", timeout=15000)
            details = page.locator("#control-technical-diagnostics details")
            assert details.count() == 1
            assert details.get_attribute("data-expandable-key") == (
                "inverter-control:control-technical-diagnostics")
            assert details.evaluate("node => node.open") is False
            assert page.locator(
                "#control-technical-diagnostics pre").is_hidden()
            assert "Inverter control technical diagnostics & audit" in (
                summary.inner_text())
            summary.click()
            assert details.evaluate("node => node.open") is True
            assert page.locator(
                "#control-technical-diagnostics pre").is_visible()

            # A periodic measurement/status refresh re-renders the drawer and
            # keeps the first device's open state.
            _mark_diagnostics_details(page)
            _trigger_viewer_refresh(page)
            _wait_rendered_again(page)
            _stop_forced_refresh(page)
            assert page.locator(
                "#control-technical-diagnostics details").evaluate(
                    "node => node.open") is True

            # Re-rendering the drawer keeps the first device's open state.
            _mark_diagnostics_details(page)
            drawer.locator("[data-close]").click()
            drawer.wait_for(state="hidden", timeout=5000)
            open_drawer(page, "diagnostics")
            _wait_rendered_again(page)
            assert page.locator(
                "#control-technical-diagnostics details").evaluate(
                    "node => node.open") is True

            # Switching devices starts the second device collapsed; opening it
            # does not leak into the first device's state.
            _mark_diagnostics_details(page)
            drawer.locator("[data-close]").click()
            drawer.wait_for(state="hidden", timeout=5000)
            page.locator("#device-select").select_option(second.id)
            page.wait_for_function(
                """name => (document.getElementById('footer-cycle')?.textContent || '')
                  .includes(name)""", arg=second.name, timeout=15000)
            open_drawer(page, "diagnostics")
            _wait_rendered_again(page)
            summary = page.locator(
                "#control-technical-diagnostics summary")
            summary.wait_for(state="visible", timeout=15000)
            details = page.locator("#control-technical-diagnostics details")
            assert details.evaluate("node => node.open") is False
            summary.click()
            assert details.evaluate("node => node.open") is True

            _mark_diagnostics_details(page)
            drawer.locator("[data-close]").click()
            drawer.wait_for(state="hidden", timeout=5000)
            page.locator("#device-select").select_option(first.id)
            page.wait_for_function(
                """name => (document.getElementById('footer-cycle')?.textContent || '')
                  .includes(name)""", arg=first.name, timeout=15000)
            open_drawer(page, "diagnostics")
            _wait_rendered_again(page)
            assert page.locator(
                "#control-technical-diagnostics details").evaluate(
                    "node => node.open") is True

            # A user-close remains closed across another drawer re-render.
            page.locator(
                "#control-technical-diagnostics summary").click()
            details = page.locator("#control-technical-diagnostics details")
            assert details.evaluate("node => node.open") is False
            _mark_diagnostics_details(page)
            drawer.locator("[data-close]").click()
            drawer.wait_for(state="hidden", timeout=5000)
            open_drawer(page, "diagnostics")
            _wait_rendered_again(page)
            assert page.locator(
                "#control-technical-diagnostics details").evaluate(
                    "node => node.open") is False
            assert not errors, errors
        finally:
            page.close()
            browser.close()
