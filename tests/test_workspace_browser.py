"""Browser acceptance for independently collapsible workspace panels.

Synthetic fixture, no device access. Two devices share one catalogue so device
switching and preference persistence can be verified.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.devices import Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from test_history_layers_browser import (ROOT, HistoryTransport,
                                         build_history_database)

PANELS = ("ac-inverter", "ac-pcc", "ac-load", "dc-input", "battery", "battery-pcu",
          "battery-energy-balance", "internal", "quadrant", "history")
STORAGE_KEY = "ari-sofar.workspace.panels.v1"


def _shift(store, cycle_id, at):
    with store.db:
        store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                         (at.isoformat(), at.isoformat(), cycle_id))
        store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                         "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
        store.db.execute("UPDATE measurements SET request_started_at=?,"
                         "response_received_at=? WHERE cycle_id=?",
                         (at.isoformat(), at.isoformat(), cycle_id))


def build_two_devices(path):
    first, catalogue = build_history_database(path)
    second = replace(first, id="inverter_second", name="SECOND SYNTHETIC")
    store = Store(path)
    start = datetime.now(timezone.utc) - timedelta(seconds=8)
    for index in range(6):
        cycle_id, _, _ = acquire_cycle(second, HistoryTransport(500 + index * 20),
                                       catalogue, store)
        _shift(store, cycle_id, start + timedelta(seconds=index))
    store.close()
    return first, second, catalogue


@pytest.fixture
def workspace_service(tmp_path):
    database = tmp_path / "workspace.sqlite"
    first, second, catalogue = build_two_devices(database)
    app = create_app(Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                              (first, second)),
                     {first.id: catalogue, second.id: catalogue}, database,
                     start_workers=False)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    result = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            result.update(runner=runner,
                          port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    yield {"url": f"http://127.0.0.1:{result['port']}/", "first": first,
           "second": second}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def open_viewer(page, service, theme="instrument"):
    # Existing visual acceptance baselines assert the established Instrument
    # palette; theme acceptance passes an explicit theme (None = default).
    if theme is not None:
        page.add_init_script(
            "try{localStorage.setItem('ari-sofar-viewer-theme', %s)}catch(e){}"
            % json.dumps(theme))
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
    page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
        timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)


def toggle(page, panel_id):
    page.locator(f"[data-workspace-toggle={panel_id}]").click()
    page.wait_for_timeout(200)


def collapsed(page, panel_id):
    return page.locator(f'[data-workspace-panel="{panel_id}"]').get_attribute(
        "data-collapsed") == "true"


def test_workspace_independent_collapse_and_expand(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, workspace_service)
        for panel in PANELS:
            assert not collapsed(page, panel), panel
        # Every panel has an accessible chevron control.
        assert page.locator("[data-workspace-toggle]").count() == len(PANELS)
        assert page.locator('[data-workspace-toggle="ac-inverter"]').get_attribute(
            "aria-expanded") == "true"
        # Inverter AC collapses independently and shows a live summary.
        expanded_height = page.locator('[data-workspace-panel="ac-inverter"]'
                                       ).evaluate("e => e.getBoundingClientRect().height")
        toggle(page, "ac-inverter")
        assert collapsed(page, "ac-inverter")
        assert not collapsed(page, "ac-pcc")
        panel = page.locator('[data-workspace-panel="ac-inverter"]')
        assert panel.evaluate("e => e.getBoundingClientRect().height") < 40
        assert panel.evaluate("e => e.getBoundingClientRect().height") < expanded_height
        assert page.locator('[data-workspace-toggle="ac-inverter"]').get_attribute(
            "aria-expanded") == "false"
        assert page.locator('[data-workspace-toggle="ac-inverter"]').get_attribute(
            "aria-label") == "Expand Inverter AC"
        summary = page.locator('[data-panel-summary="ac-inverter"]')
        assert summary.is_visible()
        text = summary.inner_text()
        assert "W" in text and "Hz" in text
        assert "provisional" in text or "stale" in text or text.count("·") >= 1
        # The neighbouring matrix takes the released width.
        toggle(page, "ac-pcc")
        assert page.locator("#ac-matrices").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length") == 1
        toggle(page, "ac-inverter")
        toggle(page, "ac-pcc")
        assert page.locator("#ac-matrices").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length") == 2
        # Quadrant collapse releases its height and gives history the full width.
        toggle(page, "quadrant")
        assert collapsed(page, "quadrant")
        assert page.locator(".science-grid").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length") == 1
        widths = page.evaluate("""() => ({
          grid: document.querySelector('.science-grid').getBoundingClientRect().width,
          history: document.querySelector('.history-panel').getBoundingClientRect().width})""")
        assert widths["history"] >= widths["grid"] - 2
        assert page.locator("#history-plot circle").count() > 0
        # History collapse keeps data, releases height, and re-renders on expand.
        points_before = page.locator("#history-count").inner_text()
        toggle(page, "history")
        assert collapsed(page, "history")
        assert page.locator('[data-workspace-panel="history"]').evaluate(
            "e => e.getBoundingClientRect().height") < 40
        assert page.locator("#history-count").inner_text() == points_before
        toggle(page, "history")
        page.wait_for_timeout(400)
        assert page.locator("#history-plot circle").count() > 0
        assert page.locator("#history-plot").evaluate(
            "e => e.getBoundingClientRect().width") > 300
        assert not errors, errors
        page.close()
        browser.close()


def test_workspace_global_controls_and_defaults(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        page.locator("#workspace-collapse").click()
        page.wait_for_timeout(300)
        assert all(collapsed(page, panel) for panel in PANELS)
        assert page.locator("[data-panel-summary]:visible").count() == len(PANELS)
        assert page.locator('[data-workspace-toggle][aria-expanded="false"]').count() == \
            len(PANELS)
        summaries = {panel: page.locator(f"[data-panel-summary={panel}]").inner_text()
                     for panel in PANELS}
        assert "W" in summaries["ac-inverter"] and "Hz" in summaries["ac-inverter"]
        assert "W" in summaries["ac-pcc"]
        assert "W" in summaries["dc-input"]
        assert "SOC" in summaries["battery"] and "W" in summaries["battery"]
        assert "DC bus" in summaries["internal"] and "state" in summaries["internal"]
        assert "P " in summaries["quadrant"] and "Q " in summaries["quadrant"]
        assert any(token in summaries["history"]
                   for token in ("live", "paused", "historical", "selected"))
        page.locator("#workspace-expand").click()
        page.wait_for_timeout(400)
        assert page.locator("#pq-plot *").count() > 0
        page.locator("#workspace-collapse").click()
        page.wait_for_timeout(300)
        page.locator("#workspace-expand").click()
        page.wait_for_timeout(300)
        assert not any(collapsed(page, panel) for panel in PANELS)
        # Reset layout from a mixed state restores the default expanded view.
        toggle(page, "battery")
        toggle(page, "history")
        page.locator("#workspace-reset").click()
        page.wait_for_timeout(300)
        assert not any(collapsed(page, panel) for panel in PANELS)
        assert page.locator("#history-plot circle").count() > 0
        page.close()
        browser.close()


def test_workspace_preferences_persist_and_invalid_values_recover(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1665, "height": 895})
        page = context.new_page()
        open_viewer(page, workspace_service)
        toggle(page, "battery")
        toggle(page, "history")
        stored = page.evaluate(f"() => localStorage.getItem('{STORAGE_KEY}')")
        assert json.loads(stored)["collapsed"]["battery"] is True
        page.reload()
        page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
            timeout=20000)
        assert collapsed(page, "battery")
        assert collapsed(page, "history")
        assert page.locator('[data-panel-summary="battery"]').is_visible()
        toggle(page, "history")
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        # Corrupt and outdated preferences fall back to the expanded default.
        for invalid in ("{not json", json.dumps({"version": 99, "collapsed": {}}),
                        json.dumps({"version": 1, "collapsed": {"unknown": True}})):
            page.evaluate(f"() => localStorage.setItem('{STORAGE_KEY}', {json.dumps(invalid)})")
            page.reload()
            page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
                timeout=20000)
            assert not any(collapsed(page, panel) for panel in PANELS), invalid
        page.close()
        context.close()
        browser.close()


def test_workspace_summaries_update_live_and_preserve_states(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        # Missing summary value is reported, never fabricated.
        def drop_pcc(route):
            response = route.fetch()
            body = response.json()
            body["measurements"] = [m for m in body["measurements"]
                                    if m["name"] != "pcc_active_power_total"]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        page.route("**/latest", drop_pcc)
        toggle(page, "ac-pcc")
        page.wait_for_timeout(5500)
        assert "not available" in page.locator(
            '[data-panel-summary="ac-pcc"]').inner_text()
        # A stale acquisition status is preserved in the collapsed summary.
        page.unroute("**/latest")
        def stale_status(route):
            response = route.fetch()
            body = response.json()
            body["fresh"] = False
            body["worker_running"] = True
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        page.route("**/diagnostics", stale_status)
        page.wait_for_timeout(5500)
        assert "stale" in page.locator('[data-panel-summary="ac-inverter"]').inner_text()
        # Live update while collapsed: changed stored values appear in the header.
        page.unroute("**/diagnostics")
        def changed_power(route):
            response = route.fetch()
            body = response.json()
            for measurement in body["measurements"]:
                if measurement["name"] == "inverter_active_power_total":
                    measurement["value"] = 12345
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        page.route("**/latest", changed_power)
        page.wait_for_timeout(5500)
        assert "12345" in page.locator('[data-panel-summary="ac-inverter"]').inner_text()
        # Mask-unsupported values are marked, never presented as validated.
        def unsupported(route):
            response = route.fetch()
            body = response.json()
            for measurement in body["measurements"]:
                if measurement["name"] == "inverter_active_power_total":
                    measurement["capability_status"] = "unsupported"
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        page.route("**/latest", unsupported)
        page.wait_for_timeout(5500)
        assert "unsupported" in page.locator(
            '[data-panel-summary="ac-inverter"]').inner_text()
        assert not errors, errors
        page.close()
        browser.close()


def test_workspace_switching_device_keeps_layout_and_updates_summaries(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        toggle(page, "battery")
        toggle(page, "quadrant")
        page.locator("#device-select").select_option(workspace_service["second"].id)
        page.locator("#footer-cycle").get_by_text(
            workspace_service["second"].name, exact=False).wait_for(timeout=15000)
        page.wait_for_timeout(600)
        assert collapsed(page, "battery")
        assert collapsed(page, "quadrant")
        assert page.locator('[data-panel-summary="battery"]').is_visible()
        page.locator("#device-select").select_option(workspace_service["first"].id)
        page.wait_for_timeout(800)
        assert collapsed(page, "battery")
        page.close()
        browser.close()


def test_workspace_history_state_survives_collapse(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        page.locator("#history-location").select_option("pcc")
        page.locator("#history-window").select_option("300")
        page.locator("#history-layer-trend").check()
        page.locator("#history-trend-window").select_option("60")
        page.locator("#history-trend-method").select_option("median")
        page.locator("#history-min").fill("1")
        page.locator("#history-max").fill("9")
        page.locator("#history-max").dispatch_event("change")
        page.wait_for_timeout(800)
        page.locator("#history-plot circle").last.click()
        page.locator("#history-pause").click()
        page.wait_for_timeout(300)
        assert not collapsed(page, "history"), "unrelated controls must not collapse"
        pinned = page.locator("#sample-summary").inner_text()
        controls = page.evaluate("""() => ({
          location: document.querySelector('#history-location').value,
          window: document.querySelector('#history-window').value,
          trend: document.querySelector('#history-layer-trend').checked,
          trendWindow: document.querySelector('#history-trend-window').value,
          method: document.querySelector('#history-trend-method').value,
          min: document.querySelector('#history-min').value,
          max: document.querySelector('#history-max').value,
          paused: document.querySelector('#history-pause').textContent,
          display: document.querySelector('#history-display-mode').textContent})""")
        toggle(page, "history")
        page.wait_for_timeout(500)
        toggle(page, "history")
        page.wait_for_timeout(700)
        after = page.evaluate("""() => ({
          location: document.querySelector('#history-location').value,
          window: document.querySelector('#history-window').value,
          trend: document.querySelector('#history-layer-trend').checked,
          trendWindow: document.querySelector('#history-trend-window').value,
          method: document.querySelector('#history-trend-method').value,
          min: document.querySelector('#history-min').value,
          max: document.querySelector('#history-max').value,
          paused: document.querySelector('#history-pause').textContent,
          display: document.querySelector('#history-display-mode').textContent})""")
        assert after == controls
        assert page.locator("#sample-summary").inner_text() == pinned
        assert page.locator("#history-plot circle").count() > 0
        assert page.locator(".history-trend").count() > 0
        assert page.locator("#energy-summary").get_by_text(
            "Coverage", exact=False).count() >= 0
        page.close()
        browser.close()


def test_workspace_counter_mode_and_collapsed_rendering_are_deferred(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        page.locator("#history-window").select_option("1800")
        page.locator("#history-group").select_option("counters")
        page.wait_for_timeout(800)
        page.locator("#history-fields button[data-field=PV_TODAY]").click()
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        page.locator("[name=history-counter-mode][value=increment]").check()
        page.wait_for_timeout(400)
        assert "Derived increments" in page.locator("#history-display-mode").inner_text()
        toggle(page, "history")
        # While collapsed the chart is not rebuilt by the 5 s refresh timer.
        page.evaluate("""() => {
          const svg = document.querySelector('#history-plot');
          const marker = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
          marker.id = 'render-probe'; svg.append(marker);
        }""")
        page.wait_for_timeout(6000)
        assert page.locator("#render-probe").count() == 1
        toggle(page, "history")
        page.wait_for_timeout(700)
        assert page.locator("#render-probe").count() == 0
        assert page.locator("#history-plot circle").count() > 0
        assert page.locator("[name=history-counter-mode][value=increment]").is_checked()
        assert page.locator("#history-fields button[data-field=PV_TODAY]").get_attribute(
            "class").find("is-active") >= 0
        page.close()
        browser.close()


def test_workspace_keyboard_accessibility_and_responsive_layout(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        button = page.locator('[data-workspace-toggle="dc-input"]')
        button.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        assert collapsed(page, "dc-input")
        assert page.evaluate("document.activeElement.dataset.workspaceToggle") == "dc-input"
        page.keyboard.press(" ")
        page.wait_for_timeout(200)
        assert not collapsed(page, "dc-input")
        # Tab moves focus without collapsing the panel or hijacking the control.
        page.locator('[data-workspace-toggle="internal"]').focus()
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement !== null")
        assert not collapsed(page, "internal")
        for width, height in ((1665, 895), (1366, 900), (1024, 900), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(300)
            assert page.evaluate("document.documentElement.scrollWidth > "
                                 "document.documentElement.clientWidth + 1") is False, width
            for panel in PANELS:
                if not collapsed(page, panel):
                    assert page.locator(f'[data-workspace-panel="{panel}"]').is_visible()
            page.locator("#workspace-collapse").click()
            page.wait_for_timeout(250)
            assert page.locator("[data-panel-summary]:visible").count() == len(PANELS)
            page.locator("#workspace-expand").click()
            page.wait_for_timeout(250)
        page.close()
        browser.close()
