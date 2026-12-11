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
        page.locator("#history-count").get_by_text("2 / 2").wait_for()
        assert page.locator("[data-phase=l1] [data-channel=inverter_active_power_l1] strong").inner_text() == "-20"
        assert page.locator("#history-plot circle[data-measurement-id]").count() == 2
        page.locator("#history-pause").click()
        page.locator("#history-plot circle[data-measurement-id]").last.click()
        page.locator("#history-plot").focus()
        page.keyboard.press("ArrowLeft")
        page.locator("#sample-details").get_by_text("[65534]").wait_for()
        assert "provisional" in page.locator("#sample-details").inner_text()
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
