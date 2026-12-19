"""Browser acceptance for independent per-device pause/resume."""
import asyncio
import os
import shutil
import threading
import time
from dataclasses import replace

import pytest
from aiohttp import web

from ari_sofar.devices import Settings
from ari_sofar.web.application import create_app
from test_history_layers_browser import ROOT, HistoryTransport
from test_workspace_browser import open_viewer


class CountingTransport:
    def __init__(self, transport, counts, device_id):
        self.transport = transport
        self.counts = counts
        self.device_id = device_id
        self.lock = threading.Lock()

    def read_holding_registers(self, address, count):
        with self.lock:
            self.counts[self.device_id] = self.counts.get(self.device_id, 0) + 1
        return self.transport.read_holding_registers(address, count)

    def disconnect(self):
        return self.transport.disconnect()


@pytest.fixture
def acquisition_service(tmp_path):
    database = tmp_path / "acquisition.sqlite"
    # build_two_devices returns both devices and the shared catalogue.
    from test_workspace_browser import build_two_devices
    first, second, catalogue = build_two_devices(database)
    # Unique synthetic channel identities keep xdist workers from contending
    # on the same host service-ownership lock while using fake transports.
    worker = os.getpid() % 200
    first = replace(first, address=f"192.0.2.{50 + worker}",
                    port=10000 + worker)
    second = replace(second, address=f"192.0.2.{50 + worker}",
                     port=11000 + worker)
    config = tmp_path / "config.toml"
    shutil.copy(ROOT / "config.example.toml", config)
    settings = Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (first, second), retention_hours=6)
    counts = {}
    lock = threading.Lock()

    def factory(device):
        with lock:
            value = counts.get(device.id, 0)
        return CountingTransport(HistoryTransport(100 + value), counts, device.id)

    app = create_app(settings, {first.id: catalogue, second.id: catalogue}, database,
                     start_workers=True, config_path=config,
                     transport_factory=factory)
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
           "second": second, "counts": counts, "config": config}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def wait_for(page, predicate, timeout=10000):
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        if predicate():
            return True
        page.wait_for_timeout(100)
    return False


def selected_toggle(page):
    return page.locator("#acquisition-toggle")


def test_pause_selected_device_is_silent_and_other_device_continues(
        acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        first = acquisition_service["first"].id
        second = acquisition_service["second"].id
        assert wait_for(page, lambda: acquisition_service["counts"].get(first, 0) > 0)
        assert selected_toggle(page).inner_text().strip() == "Pause acquisition"
        selected_toggle(page).click()
        assert selected_toggle(page).inner_text().strip() in (
            "Requesting pause…", "Pausing…", "Resume acquisition")
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Resume acquisition")
        assert page.locator("#acquisition-note").is_visible()
        assert "Acquisition paused. Showing last recorded measurements." in             page.locator("#acquisition-note").inner_text()
        assert page.locator("#acquisition-state").inner_text() == "Paused"
        assert page.locator("#pv-measurements [data-channel=pv1_voltage] strong").inner_text() != "—"
        assert page.locator("#battery-measurements [data-channel=battery1_voltage] strong").inner_text() != "—"
        page.wait_for_timeout(300)
        frozen = page.evaluate(
            "() => getComputedStyle(document.querySelector("
            "'#ac-matrices .cell-meter .meter-level.pos')).transform")
        page.wait_for_timeout(1000)
        assert page.evaluate(
            "() => getComputedStyle(document.querySelector("
            "'#ac-matrices .cell-meter .meter-level.pos')).transform") == frozen
        paused = acquisition_service["counts"].get(first, 0)
        second_before = acquisition_service["counts"].get(second, 0)
        page.wait_for_timeout(1800)
        assert acquisition_service["counts"].get(first, 0) == paused
        assert acquisition_service["counts"].get(second, 0) > second_before
        # Resume restores requests without a duplicate worker.
        selected_toggle(page).click()
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Pause acquisition")
        assert wait_for(page, lambda: acquisition_service["counts"].get(first, 0) > paused)
        assert page.locator("#acquisition-note").is_hidden()
        assert page.locator("#acquisition-state").inner_text() == "Online"
        page.close()
        browser.close()


def test_pause_persists_across_reload_and_is_seen_by_a_second_client(
        acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        selected_toggle(page).click()
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Resume acquisition")
        first = acquisition_service["first"].id
        paused = acquisition_service["counts"].get(first, 0)
        page.reload()
        open_viewer(page, acquisition_service)
        assert wait_for(page, lambda: page.locator("#acquisition-note").is_visible())
        assert selected_toggle(page).inner_text().strip() == "Resume acquisition"
        assert page.locator("#acquisition-state").inner_text() == "Paused"
        second_page = browser.new_page(viewport={"width": 1366, "height": 900})
        open_viewer(second_page, acquisition_service)
        assert wait_for(second_page, lambda: second_page.locator(
            "#acquisition-note").is_visible())
        assert second_page.locator("#acquisition-state").inner_text() == "Paused"
        assert acquisition_service["counts"].get(first, 0) == paused
        # Resume from one client is observed by the other.
        selected_toggle(page).click()
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Pause acquisition")
        assert wait_for(second_page, lambda: second_page.locator(
            "#acquisition-note").is_hidden(), timeout=10000)
        page.close(); second_page.close(); browser.close()


def test_paused_storage_state_survives_service_restart(tmp_path):
    # Backend-level persistence contract without starting a physical transport.
    from ari_sofar.acquisition_control import AcquisitionStateStore
    config = tmp_path / "config.toml"
    config.write_text('database = "x.sqlite"\nretention_hours = 6\n')
    store = AcquisitionStateStore(config)
    store.set_requested("inverter-a", False)
    reopened = AcquisitionStateStore(config)
    assert reopened.requested("inverter-a") is False
    assert reopened.requested("new-device") is True


def test_acquisition_api_rejects_invalid_or_unknown_operations(acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        open_viewer(page, acquisition_service)
        first = acquisition_service["first"].id
        response = page.request.put(
            acquisition_service["url"] + f"api/v1/devices/{first}/acquisition",
            data={"action": "invalid"})
        assert response.status == 400
        response = page.request.put(
            acquisition_service["url"] + "api/v1/devices/not-a-device/acquisition",
            data={"action": "pause"})
        assert response.status == 404
        response = page.request.put(
            acquisition_service["url"] + f"api/v1/devices/{first}/acquisition",
            data={"action": "pause"})
        assert response.status == 200
        assert response.json()["actual"] in ("pausing", "paused")
        page.close(); browser.close()


def test_pause_stays_visible_when_a_stale_measurement_refresh_finishes(
        acquisition_service):
    """Regression: a delayed latest response must not overwrite pause state."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        # Delay only latest responses after the initial page is ready. A cycle
        # event starts one of these delayed refreshes before Pause is clicked.
        page.evaluate("""() => {
          window.__latestStarted = 0;
          const realFetch = window.fetch;
          window.fetch = async (...args) => {
            const url = typeof args[0] === 'string' ? args[0] : args[0].url;
            if (url.includes('/latest')) {
              window.__latestStarted = Date.now();
              await new Promise(resolve => setTimeout(resolve, 2500));
            }
            return realFetch(...args);
          };
        }""")
        assert wait_for(page, lambda: page.evaluate("window.__latestStarted > 0"))
        selected_toggle(page).click()
        # Polling should already show Paused; wait past the stale latest reply.
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Resume acquisition")
        assert page.locator("#acquisition-note").is_visible()
        page.wait_for_timeout(3000)
        assert selected_toggle(page).inner_text().strip() == "Resume acquisition"
        assert page.locator("#acquisition-note").is_visible()
        assert page.locator("#acquisition-state").inner_text() == "Paused"
        page.close(); browser.close()


def test_pause_and_resume_work_when_all_devices_are_paused(acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        first = acquisition_service["first"].id
        second = acquisition_service["second"].id
        selected_toggle(page).click()
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Resume acquisition")
        page.select_option("#device-select", second)
        assert wait_for(page, lambda: page.locator("#acquisition-state").inner_text() == "Online")
        selected_toggle(page).click()
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Resume acquisition")
        page.select_option("#device-select", first)
        assert wait_for(page, lambda: page.locator("#acquisition-state").inner_text() == "Paused")
        # Both devices are paused; Resume the selected one without switching.
        selected_toggle(page).click()
        assert wait_for(page, lambda: selected_toggle(page).inner_text().strip() == "Pause acquisition")
        assert wait_for(page, lambda: acquisition_service["counts"].get(first, 0) > 0)
        assert page.locator("#acquisition-state").inner_text() == "Online"
        chips = page.locator(".device-chips button").all_inner_texts()
        assert any("Paused" in text for text in chips)
        page.close(); browser.close()


def test_failed_pause_request_does_not_claim_paused(acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        open_viewer(page, acquisition_service)
        def fail(route):
            if route.request.method == "PUT":
                route.fulfill(status=409, content_type="text/plain",
                              body="local persistence unavailable")
            else:
                route.continue_()
        page.route("**/acquisition", fail)
        selected_toggle(page).click()
        page.locator("#strip-state").get_by_text(
            "Acquisition control failed", exact=False).wait_for(timeout=5000)
        assert selected_toggle(page).inner_text().strip() == "Pause acquisition"
        assert page.locator("#acquisition-note").is_hidden()
        assert page.locator("#acquisition-state").inner_text() == "Online"
        page.close(); browser.close()
