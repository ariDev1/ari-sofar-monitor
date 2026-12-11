"""Optional real-browser integrity checks; no device access or Node build required."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

ROOT = Path(__file__).parents[1]


@pytest.fixture
def browser_service(tmp_path):
    cat = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    first = replace(base, id="synthetic_a", name="SYNTHETIC A", address="SET_LOCALLY")
    second = replace(base, id="synthetic_b", name="SYNTHETIC B", address="SET_LOCALLY")
    database = tmp_path / "synthetic-browser.sqlite"
    class Transport:
        def __init__(self, value):
            self.value = value
        def read_holding_registers(self, address, count):
            words = [0] * count
            if address == 0x0484:
                words[1] = self.value
                words[11] = self.value
            return words
    store = Store(database)
    for device, raw in ((first, 65534), (first, 65534), (second, 2)):
        acquire_cycle(device, Transport(raw), cat, store)
    store.close()
    app = create_app(Settings(str(database), "", (first, second)),
                     {first.id: cat, second.id: cat}, database, start_workers=False)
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
            result.update(runner=runner, port=site._server.sockets[0].getsockname()[1])
        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    yield f"http://127.0.0.1:{result['port']}/"
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_signed_samples_drawers_device_isolation_and_pause(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
        assert page.locator("[data-phase=l1] [data-channel=inverter_active_power_l1] strong").inner_text() == "-20"
        assert page.locator("#history-plot circle[data-measurement-id]").count() == 8
        assert {page.locator("#history-plot circle[data-series]").nth(i).get_attribute("data-series")
                for i in range(8)} == {
            "inverter_active_power_l1", "inverter_active_power_l2",
            "inverter_active_power_l3", "inverter_active_power_total"}
        page.locator("#history-pause").click()
        page.locator("#history-plot circle[data-measurement-id]").last.click()
        page.locator("#sample-evidence summary").click()
        page.locator("#sample-details").get_by_text("[65534]").wait_for()
        selected_before = page.locator("#sample-details").inner_text()
        page.locator("#history-plot").focus()
        page.keyboard.press("ArrowLeft")
        page.wait_for_function(
            "(previous) => document.querySelector('#sample-details').innerText !== previous",
            arg=selected_before)
        assert page.locator("#sample-details").inner_text() != selected_before
        assert "provisional" in selected_before
        page.locator("[data-open=raw]").click()
        page.locator("[data-drawer=raw] .raw-table").first.wait_for()
        assert page.locator("[data-drawer=raw] .raw-table").first.get_by_text("UNMAPPED").count() > 0
        page.keyboard.press("Escape")
        assert page.locator("#history-pause").inner_text() == "RESUME VIEW"
        page.locator("#device-select").select_option("synthetic_b")
        page.locator("[data-phase=l1] [data-channel=inverter_active_power_l1] strong").get_by_text("+20").wait_for()
        assert "synthetic_b" in page.locator("#footer-cycle").inner_text()
        assert not errors
        page.close()
        browser.close()


def test_browser_multiple_tabs_do_not_start_workers(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        pages = [browser.new_page() for _ in range(2)]
        for page in pages:
            page.goto(browser_service)
            page.locator("#stream-state").get_by_text("CONNECTED").wait_for()
            assert page.locator("#acquisition-state").inner_text() == "NOT RUNNING"
        for page in pages:
            page.close()
        browser.close()


def test_browser_scientific_controls_formatting_and_stable_selection(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
        assert page.locator("[data-phase=l1] [data-channel=ac_voltage_l1] strong").inner_text() == "0.0"
        assert "positive" not in (page.locator(
            "[data-phase=l1] [data-channel=ac_voltage_l1] strong").get_attribute("class") or "")
        page.locator("#history-phases label[data-series=l2] input").uncheck()
        assert page.locator("#history-plot circle[data-series=inverter_active_power_l2]").count() == 0
        assert page.locator("#history-plot circle[data-series=inverter_active_power_total]").count() == 2
        page.locator("#history-phases label[data-series=l2] input").check()
        page.locator("#history-plot circle[data-series=inverter_active_power_total]").last.click()
        page.locator("#inspector-state").get_by_text("PINNED SAMPLE").wait_for()
        identity = page.locator("#sample-details").inner_text()
        page.evaluate("() => import('/static/js/history.js').then(m => m.refreshHistory())")
        page.locator("#inspector-state").get_by_text("PINNED SAMPLE").wait_for()
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-older").click()
        page.locator("#inspector-state").get_by_text("PINNED · OUTSIDE VIEWPORT").wait_for()
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-live").click()
        page.locator("#history-plot circle[data-series=inverter_active_power_total]").first.wait_for()
        page.locator("#history-min").fill("5")
        page.locator("#history-max").fill("10")
        page.locator("#history-max").dispatch_event("change")
        assert page.locator("#history-plot circle[data-outside-range=true]").count() > 0
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-min").fill("")
        page.locator("#history-max").fill("")
        page.locator("#history-max").dispatch_event("change")
        page.locator("#history-location").select_option("pcc")
        assert page.locator("#history-fields button[data-field=U]").is_disabled()
        page.locator("#history-plot circle[data-series=pcc_active_power_total]").first.wait_for()
        page.locator("#history-group").select_option("pv")
        page.locator("#history-plot circle[data-series=pv1_power]").first.wait_for()
        assert page.locator("#history-plot circle[data-series=pv2_power]").count() == 2
        page.locator("#history-group").select_option("battery")
        page.locator("#history-plot circle[data-series=battery1_power]").first.wait_for()
        page.locator("#history-live").click()
        page.locator("#history-mode").get_by_text("LIVE FOLLOW").wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-mode").get_by_text("PAUSED VIEW").wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-mode").get_by_text("LIVE FOLLOW").wait_for()
        assert not errors
        page.close()
        browser.close()


def test_browser_engineering_formatting_preserves_source_number(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        values = page.evaluate("""async () => {
          const m = await import('/static/js/formatting.js');
          return [
            m.formatValue(219.6, 'ac_voltage_l1', 'V'),
            m.formatValue(-1430, 'inverter_active_power_l1', 'W'),
            m.formatValue(1720, 'inverter_active_power_l2', 'W'),
            m.formatValue(0, 'inverter_active_power_l2', 'W'),
            m.formatValue(null, 'inverter_active_power_l2', 'W'),
            m.formatValue(1464.71234, 'inverter_apparent_power_l1', 'VA'),
            m.formatValue(-1.234567, 'inverter_calculated_pf_l1', '1'),
            m.formatValue(50.01234, 'ac_frequency', 'Hz'),
            m.signClass(219.6, 'ac_voltage_l1', 'V'),
            m.signClass(-1430, 'inverter_active_power_l1', 'W')
          ];
        }""")
        assert values == ["219.6", "-1430", "+1720", "0", "—",
                          "1464.7", "-1.235", "50.01", "", "negative"]
        page.close()
        browser.close()
