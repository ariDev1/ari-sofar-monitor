import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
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
    yield f"http://127.0.0.1:{result['port']}/", device.id, database
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def remove_latest_bus_measurement(path):
    with sqlite3.connect(path) as db:
        cycle = db.execute("""SELECT cycle_id FROM cycles WHERE device_id=?
            AND completed_at IS NOT NULL ORDER BY completed_at DESC LIMIT 1""",
            ("synthetic_internal",)).fetchone()[0]
        block_ids = [row[0] for row in db.execute("""SELECT block_id FROM blocks
            WHERE cycle_id=? AND name='dc_bus_voltage'""", (cycle,))]
        db.execute("""DELETE FROM measurements WHERE cycle_id=?
            AND name='dc_bus_voltage'""", (cycle,))
        for block_id in block_ids:
            db.execute("DELETE FROM blocks WHERE block_id=?", (block_id,))
        # Place the remaining previous bus observation inside its 10 s fresh
        # window so the test exercises "fresh previous", not "stale".
        at = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        db.execute("""UPDATE measurements SET request_started_at=?,
            response_received_at=? WHERE name='dc_bus_voltage'
            AND measurement_id=(SELECT max(measurement_id) FROM measurements
                                WHERE name='dc_bus_voltage')""", (at, at))
        db.commit()
        return cycle


def make_service(database, device, catalogue):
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
    yield f"http://127.0.0.1:{result['port']}/", device.id, database
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


@pytest.fixture
def internal_previous_service(tmp_path):
    database = tmp_path / "internal-previous.sqlite"
    device, catalogue, _ = build_internal_database(database)
    remove_latest_bus_measurement(database)
    yield from make_service(database, device, catalogue)
    # make_service yields (url, device_id); expose the path for follow-up tests
    # through a module-level attribute consumed by the stale/missing test.


def test_browser_independent_previous_bus_observation(internal_previous_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id, _database = internal_previous_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=8000)
        page.wait_for_timeout(600)
        latest = page.evaluate("""async id => (await (await fetch(
            `/api/v1/devices/${id}/latest`)).json())""", device_id)
        assert latest["internal"]["state"]["status"] == "acquired_latest_cycle"
        assert latest["internal"]["dc_bus"]["status"] == "fresh_previous_observation"
        assert latest["internal"]["dc_bus"]["in_latest_cycle"] is False
        assert latest["internal"]["dc_bus"]["latest_cycle_measurement"] is None
        assert latest["internal"]["dc_bus"]["measurement"]["raw_words"] == [6840]
        assert latest["internal"]["dc_bus"]["observed_at"] !=             latest["internal"]["state"]["observed_at"]
        assert "Latest observation — not in current snapshot" in page.locator(
            "#internal-bus-status").inner_text()
        page.locator(".internal-technical > summary").click()
        assert "fresh_previous_observation" in page.locator(
            "#internal-bus-technical").inner_text()
        assert "previous observation" in page.locator(
            "#internal-bus-age").inner_text()
        page.screenshot(path="/tmp/opencode/v061-internal-previous-bus.png",
                        full_page=True)
        browser.close()


def test_browser_stale_and_never_acquired_bus(internal_previous_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id, database = internal_previous_service
    with sqlite3.connect(database) as db:
        old = "2026-01-01T00:00:00+00:00"
        db.execute("""UPDATE measurements SET request_started_at=?,
            response_received_at=? WHERE name='dc_bus_voltage'""", (old, old))
        db.commit()
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 900})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=8000)
        page.wait_for_timeout(600)
        assert "Stale observation" in page.locator("#internal-bus-status").inner_text()
        assert "684" in page.locator("#internal-bus-value").inner_text()
        assert page.locator("#internal-warning").is_visible()
        assert "stale" in page.locator("#internal-warning").inner_text().lower()
        page.screenshot(path="/tmp/opencode/v061-internal-stale-bus.png",
                        full_page=True)

        with sqlite3.connect(database) as db:
            db.execute("DELETE FROM measurements WHERE name='dc_bus_voltage'")
            db.commit()
        page.reload()
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=8000)
        page.wait_for_timeout(600)
        assert "Not observed" in page.locator("#internal-bus-status").inner_text()
        assert "Not observed" in page.locator("#internal-bus-value").inner_text()
        assert page.locator("#internal-warning").is_visible()
        assert "not observed" in page.locator("#internal-warning").inner_text().lower()
        page.screenshot(path="/tmp/opencode/v061-internal-missing-bus.png",
                        full_page=True)
        browser.close()


def test_browser_internal_measurements_and_history(internal_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id, _database = internal_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=8000)
        assert "684.3" in page.locator("#internal-bus-value").inner_text()
        assert "in this cycle" in page.locator("#internal-bus-age").inner_text().lower()
        assert "Latest observation" in page.locator(
            "#internal-bus-status").inner_text()
        assert "grid-connected" in page.locator(
            "#internal-state-interpretation").inner_text().lower()
        page.locator(".internal-technical > summary").click()
        assert "acquired_latest_cycle" in page.locator(
            "#internal-bus-technical").inner_text()
        page.screenshot(path="/tmp/opencode/v061-internal-workspace.png",
                        full_page=True)
        latest = page.evaluate("""async id => (await (await fetch(
            `/api/v1/devices/${id}/latest`)).json())""", device_id)
        assert latest["internal"]["state"]["status"] == "acquired_latest_cycle"
        assert latest["internal"]["dc_bus"]["status"] == "acquired_latest_cycle"
        assert latest["internal"]["dc_bus"]["capability"] == "supported"
        assert latest["internal"]["dc_bus"]["measurement"]["raw_words"] == [6843]

        page.locator("button[data-open=device]").click()
        page.locator("button[data-device-tab=internal]").click()
        internal = page.locator("[data-device-panel=internal]")
        internal.get_by_text("DC bus voltage").wait_for()
        assert "684.3" in internal.text_content()
        assert "supported · bit 12 set" in internal.text_content()
        assert "[2]" in internal.text_content()
        assert "grid-connected" in internal.text_content()
        page.screenshot(path="/tmp/opencode/v061-internal-device.png", full_page=True)

        page.locator("button[data-device-tab=raw]").click()
        page.locator("[data-device-panel=raw] tr[data-search]").first.wait_for(
            timeout=10000)
        page.locator("#device-raw-filter").fill("0x06CC")
        page.wait_for_timeout(300)
        visible = page.locator("[data-device-panel=raw] tr[data-search]:visible")
        assert visible.count() > 0
        assert any("6843" in row.inner_text() or "06CC" in row.inner_text()
                   for row in visible.all())
        page.screenshot(path="/tmp/opencode/v061-internal-raw-evidence.png",
                        full_page=True)

        page.locator(".drawer:not([hidden]) [data-close]").click()
        page.locator(".internal-strip [data-internal-history=BUS]").click()
        page.locator("#chart-title").get_by_text("BUS(t)").wait_for()
        page.wait_for_timeout(1200)
        assert int(page.locator("#history-count").inner_text()) > 0
        assert page.locator("#history-fields button[data-field=STATE]").is_enabled()
        page.screenshot(path="/tmp/opencode/v061-internal-history.png", full_page=True)
        page.locator(".internal-strip [data-internal-history=STATE]").click()
        page.locator("#chart-title").get_by_text("STATE(t)").wait_for()

        page.locator("#device-select").select_option("synthetic_other")
        page.locator("#footer-cycle").get_by_text("No acquisition history").wait_for()
        assert "Not observed" in page.locator("#internal-bus-value").inner_text()
        assert "Not observed" in page.locator("#internal-state-value").inner_text()
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for()

        page.set_viewport_size({"width": 768, "height": 1024})
        page.wait_for_timeout(300)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        assert page.locator(".internal-strip [data-internal-history=BUS]").is_visible()
        page.screenshot(path="/tmp/opencode/v061-internal-narrow.png", full_page=True)
        browser.close()


def test_browser_internal_panel_compact_header_and_human_state(internal_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id, _database = internal_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=8000)
        page.wait_for_timeout(500)
        assert page.locator(".internal-top h2").inner_text() == "Internal measurements"
        assert page.locator(".internal-top").evaluate(
            "e => e.getBoundingClientRect().height") <= 32
        assert page.locator("#internal-freshness").count() == 0
        assert "Grid-connected" in page.locator(
            "#internal-state-interpretation").inner_text()
        # Normal acquisition state is not a permanent warning.
        assert page.locator("#internal-warning").is_hidden()
        # Collapse: one compact line, no measurement controls left visible.
        page.locator('[data-workspace-toggle="internal"]').click()
        page.wait_for_timeout(250)
        assert page.locator(".internal-top").evaluate(
            "e => e.getBoundingClientRect().height") <= 32
        for selector in (".internal-grid", '[data-internal-history="BUS"]',
                         '[data-internal-history="STATE"]', '[data-open-device]',
                         ".internal-technical"):
            assert page.locator(selector).is_hidden(), selector
        summary = page.locator('[data-panel-summary="internal"]')
        assert summary.is_visible()
        assert "DC bus" in summary.inner_text()
        assert "Grid-connected" in summary.inner_text()
        # The chevron is the far-right control in the single-line header.
        geometry = page.locator(".internal-top").evaluate("""e => {
          const button = e.querySelector('[data-workspace-toggle]').getBoundingClientRect();
          const header = e.getBoundingClientRect();
          return {gap: header.right - button.right,
                  last: [...e.children].at(-1) === e.querySelector('[data-workspace-toggle]')};
        }""")
        assert geometry["last"] and geometry["gap"] <= 10, geometry
        browser.close()
