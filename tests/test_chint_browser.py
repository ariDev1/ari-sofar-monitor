import asyncio
from dataclasses import replace
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.catalogue import load_catalogue
from ari_sofar.chint.read import MeterReadQueries
from ari_sofar.web.application import create_app
from nav_helpers import open_drawer

ROOT = Path(__file__).parents[1]


def _app(chint_demo):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    settings = replace(chint_demo.settings, database=str(chint_demo.inverter_db))
    return create_app(
        settings, {d.id: catalogue for d in settings.devices},
        settings.database, start_workers=False,
        meters=chint_demo.registry.meters,
        meter_catalogues={m.meter_id: chint_demo.catalogue
                          for m in chint_demo.registry.meters},
        meter_queries=MeterReadQueries(chint_demo.meter_db))


@pytest.fixture
def chint_service(chint_demo):
    app = _app(chint_demo)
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
    yield f"http://127.0.0.1:{result['port']}/", chint_demo
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_chint_synthetic_meter_evidence(chint_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, demo = chint_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(url)
        page.locator("#device-select option").nth(1).wait_for(
            state="attached", timeout=20000)
        page.locator("#device-select").select_option("inverter_home")
        page.locator("#footer-cycle").get_by_text("Home installation", exact=False).wait_for(
            timeout=20000)
        page.wait_for_function(
            "() => (document.getElementById('meter-summary')?.textContent || '')"
            ".includes('Synthetic fixture')", timeout=10000)
        open_drawer(page, "meter")
        page.locator("#meter-body").get_by_text(
            "SYNTHETIC EVIDENCE", exact=False).wait_for(timeout=10000)
        body = page.locator("#meter-body").text_content()
        assert "chint_home_synthetic" in body
        assert "passive_receive_only" not in body  # rendered as a labelled value, not a key
        assert "passive receive only" in body.lower()
        assert "grid_active_power_total" in body
        assert "candidate from observed ratios unvalidated" in body
        assert "not_calculation_eligible" in body
        assert "MISSING DEFINITIONS" in body.upper()
        assert "RMS apparent power" in body
        assert "sqrt(P²+Q²)" in body
        assert "P/Q vector magnitude diagnostic" in body
        page.locator(".meter-group").scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        page.screenshot(path="/tmp/opencode/v060-chint-latest-home.png",
                        full_page=True)

        page.locator("#meter-history-channel").select_option("grid_active_power_total")
        page.get_by_role("button", name="Load history").click()
        page.locator(".meter-point").first.wait_for(timeout=10000)
        assert page.locator(".meter-point").count() >= 4
        assert "SYNTHETIC" in page.locator(".meter-chart-title").text_content()
        page.screenshot(path="/tmp/opencode/v060-chint-history-home.png",
                        full_page=True)

        page.get_by_role("button", name="Load raw session").click()
        page.locator("#meter-body").get_by_text("crc_error", exact=False).first.wait_for(
            timeout=10000)
        page.locator(".meter-raw").scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        page.screenshot(path="/tmp/opencode/v060-chint-raw-frames-home.png",
                        full_page=True)

        page.get_by_role("button", name="Compare stored evidence").click()
        page.locator("#meter-body").get_by_text("Median Δ").wait_for(timeout=10000)
        comparison = page.locator(".meter-comparison").text_content()
        assert "not_assumed" in comparison
        assert "not simultaneous" in comparison
        page.locator(".meter-comparison table").first.scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        page.screenshot(path="/tmp/opencode/v060-chint-comparison-home.png",
                        full_page=True)

        page.locator(".drawer:not([hidden]) [data-close]").click()
        page.locator("#device-select").select_option("inverter_lab")
        page.locator("#footer-cycle").get_by_text("Laboratory installation", exact=False).wait_for(
            timeout=20000)
        open_drawer(page, "meter")
        page.locator("#meter-body").get_by_text(
            "SYNTHETIC EVIDENCE", exact=False).wait_for(timeout=10000)
        assert "chint_lab_synthetic" in page.locator("#meter-body").text_content()
        page.get_by_role("button", name="Compare stored evidence").click()
        page.locator("#meter-body").get_by_text("Median Δ").wait_for(timeout=10000)
        page.locator(".meter-comparison table").first.scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        page.screenshot(path="/tmp/opencode/v060-chint-comparison-lab.png",
                        full_page=True)
        browser.close()
