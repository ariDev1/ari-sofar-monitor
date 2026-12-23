"""Browser acceptance for mixed native RTU + SOLARMAN presentation."""
from __future__ import annotations

import asyncio
import threading

import pytest
from aiohttp import web

from ari_sofar.devices import Settings
from ari_sofar.storage import Store
from ari_sofar.transport.modbus_rtu import ModbusRtuTransport, reset_channel_timing_for_tests
from ari_sofar.web.application import create_app
from nav_helpers import open_drawer
from test_modbus_rtu_integration import (BASE_CATALOGUE, ROOT, WORDS,
                                         SimpleWordTransport, WordMapFactory,
                                         _rtu_device, _solarman_device)
from test_workspace_browser import open_viewer


@pytest.fixture
def mixed_rtu_service(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ari_sofar.transport.modbus_rtu._load_pyserial",
        lambda: (_ for _ in ()).throw(AssertionError("physical serial import")))
    database = tmp_path / "mixed-browser.sqlite"
    Store(database).close()
    rtu_device = _rtu_device("inverter_rtu", address="/dev/fake-browser-rtu",
                             poll_interval=0.2)
    solarman_device = _solarman_device("inverter_labor", poll_interval=0.2)
    config = tmp_path / "config.toml"
    config.write_text("")
    settings = Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (rtu_device, solarman_device), retention_hours=None)

    def factory(device):
        if device.transport == "modbus_rtu":
            return ModbusRtuTransport(
                device.address, slave_id=device.slave_id,
                serial_timeout_s=0.1, serial_min_gap_ms=20.0,
                serial_factory=WordMapFactory(dict(WORDS)))
        return SimpleWordTransport(dict(WORDS))

    app = create_app(settings, {rtu_device.id: BASE_CATALOGUE,
                                solarman_device.id: BASE_CATALOGUE},
                     database, start_workers=True, config_path=config,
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
    yield {"url": f"http://127.0.0.1:{result['port']}/",
           "rtu": rtu_device, "solarman": solarman_device}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()
    reset_channel_timing_for_tests(rtu_device.address)


def test_browser_represents_rtu_transport_and_keeps_solarman_information(
        mixed_rtu_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 950})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, mixed_rtu_service, theme="dark")
        page.locator("#device-select").select_option("inverter_rtu")
        page.locator("#footer-cycle").get_by_text("RTU SYNTHETIC", exact=False).wait_for(
            timeout=15000)
        assert page.locator("#transport").text_content() == "MODBUS RTU"
        assert page.locator("#target-address-label").text_content() == "Serial path"
        assert page.locator("#target-address").text_content() == "/dev/fake-browser-rtu"
        page.locator("[data-open=device]").click()
        page.locator("#device-body .current-cycle").wait_for(timeout=10000)
        overview = page.locator("[data-device-panel=overview]").inner_text()
        assert "modbus_rtu" in overview
        assert "9600 baud · 8N1" in overview
        assert "20 ms configured · host-enforced" in overview
        assert "logger port" not in overview.lower()
        open_drawer(page, "diagnostics")
        page.locator("#diagnostics-body").get_by_text(
            "configured min inter request gap ms", exact=False).wait_for(timeout=10000)
        diagnostics = page.locator("#diagnostics-body").inner_text()
        assert "modbus_rtu" in diagnostics
        assert "host_observed_monotonic" in diagnostics
        assert "current configuration only" in diagnostics
        # Switch device: SOLARMAN information remains present and port is shown.
        page.locator("[data-drawer=diagnostics] [data-close]").click()
        page.locator("#device-select").select_option("inverter_labor")
        page.locator("#footer-cycle").get_by_text("SOLARMAN SYNTHETIC", exact=False).wait_for(
            timeout=15000)
        assert page.locator("#transport").text_content() == "SOLARMAN V5"
        assert page.locator("#target-address-label").text_content() == "Device IP"
        open_drawer(page, "diagnostics")
        page.locator("#diagnostics-body").get_by_text(
            "logger port", exact=False).wait_for(timeout=10000)
        assert "modbus_rtu" not in page.locator("#diagnostics-body").inner_text()
        page.locator("[data-drawer=diagnostics] [data-close]").click()
        # Theme toggle remains functional with RTU fields present.
        for theme in ("light", "instrument", "dark"):
            page.locator("#theme-toggle").click()
            assert page.evaluate("document.documentElement.dataset.theme") == theme
        assert not errors, errors
        page.close()
        browser.close()
