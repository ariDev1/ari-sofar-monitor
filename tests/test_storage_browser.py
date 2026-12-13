"""Browser acceptance for the Settings measurement-storage section."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import shutil
import threading

import pytest
from aiohttp import web

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings
from ari_sofar.web.application import create_app

from test_history_layers_browser import ROOT, build_history_database


@pytest.fixture
def storage_service(tmp_path):
    database = tmp_path / "storage.sqlite"
    first, catalogue = build_history_database(database)
    first = replace(first, name="STORAGE SYNTHETIC")
    config = tmp_path / "config.toml"
    shutil.copy(ROOT / "config.example.toml", config)
    settings = Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (first,), retention_hours=24)
    app = create_app(settings, {first.id: catalogue}, database,
                     start_workers=False, config_path=config)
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
    yield {"url": f"http://127.0.0.1:{result['port']}/", "config": config,
           "database": database, "device": first.id}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def open_storage_viewer(page, service):
    page.goto(service["url"])
    page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
        timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)


def open_settings(page, service):
    open_storage_viewer(page, service)
    page.locator('button[data-open="settings"]').click()
    page.locator("#retention-policy").wait_for(timeout=10000)


def test_storage_section_reports_policy_sizes_and_keeps_snapshots(storage_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_settings(page, storage_service)
        assert page.locator("#retention-policy").input_value() == "24"
        options = page.locator("#retention-policy option").evaluate_all(
            "els => els.map(e => [e.value, e.textContent])")
        assert options == [["6", "6 hours"], ["12", "12 hours"],
                           ["24", "24 hours"], ["48", "48 hours"],
                           ["168", "7 days"], ["unlimited", "Unlimited"]]
        text = page.locator("#storage-settings").inner_text().lower()
        for expected in ("measurement storage", "recording · continuous",
                         "database size", "available disk space",
                         "recorded history", "automatically"):
            assert expected in text, expected
        assert "out of" not in text
        assert page.locator("#storage-warning").is_hidden()
        assert page.locator("#retention-apply").is_disabled()
        # Technical details remain available but are not dominant.
        details = page.locator("#storage-settings details")
        assert details.count() == 1
        details.locator("summary").click()
        assert "Allocated pages" in details.inner_text()
        # Stored settings snapshots still load in the same drawer.
        page.wait_for_timeout(500)
        assert page.locator("#settings-body").inner_text().strip()
        assert errors == []
        page.close()
        browser.close()


def test_destructive_policy_requires_confirmation_and_persists(storage_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_settings(page, storage_service)
        page.locator("#retention-policy").select_option("6")
        confirm = page.locator("#retention-confirm")
        confirm.wait_for(state="visible")
        assert "permanently removed" in confirm.inner_text()
        page.locator("#retention-apply").click()
        assert confirm.is_visible()
        page.locator("#retention-confirm-apply").click()
        page.locator("#retention-status").get_by_text(
            "Retention policy saved").wait_for(timeout=10000)
        assert page.locator("#retention-policy").input_value() == "6"
        assert 'retention_hours = 6' in storage_service["config"].read_text()
        # A longer period applies without destructive confirmation.
        page.locator("#retention-policy").select_option("48")
        assert page.locator("#retention-confirm").is_hidden()
        page.locator("#retention-apply").click()
        page.locator("#retention-status").get_by_text(
            "Retention policy saved").wait_for(timeout=10000)
        assert 'retention_hours = 48' in storage_service["config"].read_text()
        # The policy persists across a browser reload and is shown again.
        page.reload()
        open_storage_viewer(page, storage_service)
        page.locator('button[data-open="settings"]').click()
        page.locator("#retention-policy").wait_for(timeout=10000)
        assert page.locator("#retention-policy").input_value() == "48"
        page.close()
        browser.close()


def test_storage_warning_is_visible_and_expired_samples_are_explicit(
        storage_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_storage_viewer(page, storage_service)
        payload = page.evaluate("""async () => await (await fetch(
          '/api/v1/storage')).json()""")
        payload["warnings"] = ["Available disk space is critically low."]
        page.route("**/api/v1/storage", lambda route: route.fulfill(json=payload))
        page.reload()
        open_storage_viewer(page, storage_service)
        assert page.locator("#settings-summary").inner_text() == "Storage warning"
        page.locator('button[data-open="settings"]').click()
        page.locator("#storage-warning").wait_for(state="visible")
        assert "critically low" in page.locator("#storage-warning").inner_text()
        # A pinned/requested sample removed by retention is explicitly labelled.
        result = page.evaluate("""async device => {
          const history = await import('/static/js/history.js');
          await history.select({device_id: device, measurement_id: 999999999,
            cycle_id: 'expired-cycle', phase: 'l1',
            series_id: 'inverter_active_power_l1', value: 1, unit: 'W',
            response_received_at: new Date().toISOString()});
          return {summary: document.querySelector('#sample-summary').textContent,
                  details: document.querySelector('#sample-details').textContent};
        }""", storage_service["device"])
        assert "no longer retained" in result["summary"]
        assert "No longer retained" in result["details"]
        page.close()
        browser.close()


def test_storage_settings_are_responsive_without_overflow(storage_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_settings(page, storage_service)
        for width, height in ((1665, 895), (1366, 900), (1024, 900),
                              (976, 1050), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(250)
            assert page.evaluate(
                "document.documentElement.scrollWidth > "
                "document.documentElement.clientWidth + 1") is False, width
            drawer = page.locator('[data-drawer="settings"]')
            assert drawer.is_visible()
            assert page.locator("#retention-policy").is_visible()
            assert page.locator("#storage-settings").bounding_box()["width"] <= width
        page.close()
        browser.close()
