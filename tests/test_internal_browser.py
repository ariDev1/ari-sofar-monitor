import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.decoder import DECODER_VERSION, decode_definition
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

ROOT = Path(__file__).parents[1]


class ZeroTransport:
    def read_holding_registers(self, address, count):
        return [0] * count

    def disconnect(self):
        pass


def build_internal_database(path):
    base = get_device(load_settings(ROOT / "config.example.toml"),
                      "inverter_lab")
    device = replace(base, id="synthetic_internal", name="SYNTHETIC INTERNAL",
                     address="SET_LOCALLY", catalogue="sofar_hyd_g3_v05")
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    store = Store(path)
    now = datetime.now(timezone.utc) - timedelta(seconds=33)
    for index, bus_raw in enumerate((6800, 6810, 6820, 6830, 6840, 6843)):
        cycle_id, _, _ = acquire_cycle(device, ZeroTransport(), catalogue, store)
        at = now + timedelta(seconds=index * 5)
        for name, address, count, raw in (
                ("state", 0x0404, 1, (2,)),
                ("internal_mask", 0x06C0, 4, (0, 504, 1, 65535)),
                ("dc_bus_voltage", 0x06CC, 1, (bus_raw,))):
            block_id = store.add_block(
                cycle_id, device.id,
                BlockResult(name, address, count, at, at, 1.0, raw, "success"),
                catalogue.id, catalogue.version, DECODER_VERSION)
            definition = catalogue.at(address) if name != "internal_mask" else None
            if definition is not None:
                decoded = decode_definition(definition, raw)
                store.add_measurements(cycle_id, device.id, catalogue.id,
                                       catalogue.version, block_id,
                                       BlockResult(name, address, count, at, at,
                                                   1.0, raw, "success"),
                                       (decoded,))
        store.finish_cycle(cycle_id, at.isoformat(), False, "success")
    store.close()
    return device, catalogue, base


@pytest.fixture
def internal_service(tmp_path):
    database = tmp_path / "internal-browser.sqlite"
    device, catalogue, base = build_internal_database(database)
    second = replace(device, id="synthetic_other", name="SYNTHETIC OTHER")
    app = create_app(Settings(str(database), "", (device, second)),
                     {device.id: catalogue, second.id: catalogue},
                     database, start_workers=False)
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
    assert ready.wait(5)
    yield f"http://127.0.0.1:{result['port']}/", device.id
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_internal_measurements_and_history(internal_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id = internal_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=8000)
        page.screenshot(path="/tmp/opencode/v050-internal-workspace.png",
                        full_page=True)
        latest = page.evaluate("""async id => (await (await fetch(
            `/api/v1/devices/${id}/latest`)).json())""", device_id)
        assert latest["internal"]["state"]["status"] == "acquired"
        assert latest["internal"]["dc_bus"]["status"] == "acquired"
        assert latest["internal"]["dc_bus"]["capability"] == "supported"
        assert latest["internal"]["dc_bus"]["measurement"]["raw_words"] == [6843]

        page.locator("button[data-open=device]").click()
        page.locator("#device-body").get_by_text("Internal measurements").wait_for()
        text = page.locator("#device-body").text_content()
        assert "DC bus voltage" in text
        assert "684.3" in text
        assert "supported · bit 12 set" in text
        assert "[2]" in text
        page.screenshot(path="/tmp/opencode/v050-internal-device.png", full_page=True)

        page.locator(".drawer:not([hidden]) [data-close]").click()
        page.locator("#history-group").select_option("internal")
        page.locator("#history-fields button[data-field=BUS]").click()
        page.locator("#chart-title").get_by_text("BUS(t)").wait_for()
        page.wait_for_timeout(1200)
        assert int(page.locator("#history-count").inner_text()) > 0
        assert page.locator("#history-fields button[data-field=STATE]").is_enabled()
        page.screenshot(path="/tmp/opencode/v050-internal-history.png", full_page=True)
        browser.close()
