"""Browser acceptance for flexible communication interfaces presentation."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import threading
import time
from pathlib import Path

from aiohttp import web
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.devices import Settings, load_settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from nav_helpers import open_drawer
from test_modbus_rtu_integration import BASE_CATALOGUE, WORDS, SimpleWordTransport
from test_workspace_browser import open_viewer

ROOT = Path(__file__).parents[1]
CATALOGUE_PATH = str(ROOT / "registers/sofar_hyd_g3.toml")


@pytest.fixture
def flexible_communication_service(tmp_path):
    token = tmp_path / "gateway.token"
    token.write_text("browser-test-token")
    token.chmod(0o600)
    config = tmp_path / "config.toml"
    config.write_text(f'''database = "{tmp_path / "browser.sqlite"}"
catalogue = "{CATALOGUE_PATH}"

[[devices]]
id = "inverter_flexible"
name = "FLEXIBLE SYNTHETIC"
catalogue = "sofar_hyd_g3"
poll_interval = 1.0
enabled = true
active_interface = "remote_rs485"
model = ""
firmware = ""

[[devices.interfaces]]
id = "logger"
name = "Alternative SOLARMAN"
transport = "solarman_v5"
enabled = true
address = "192.0.2.44"
port = 8899
logger_serial = 321
slave_id = 1

[[devices.interfaces]]
id = "local_rs485"
name = "Local RS485"
transport = "modbus_rtu"
enabled = true
address = "/dev/serial/by-id/not-present"
slave_id = 1

[[devices.interfaces]]
id = "remote_rs485"
name = "Remote RS485"
transport = "remote_rtu"
enabled = true
address = "127.0.0.1"
port = 18443
gateway_channel = "inverter_1"
slave_id = 1
use_tls = false
token_file = "{token}"
network_timeout_s = 4.0
''')
    settings = load_settings(config)
    device = settings.devices[0]
    device = replace(device, id="inverter_flexible", name="FLEXIBLE SYNTHETIC")
    database = tmp_path / "browser.sqlite"
    store = Store(database)
    start = datetime.now(timezone.utc) - timedelta(seconds=8)
    try:
        for index in range(3):
            acquire_cycle(device, SimpleWordTransport(dict(WORDS)),
                          BASE_CATALOGUE, store)
        with store.db:
            cycles = [row[0] for row in store.db.execute(
                "SELECT cycle_id FROM cycles ORDER BY rowid")]
            for index, cycle_id in enumerate(cycles):
                at = (start + timedelta(seconds=index * 2)).isoformat()
                store.db.execute("UPDATE cycles SET started_at=?,completed_at=? "
                                 "WHERE cycle_id=?", (at, at, cycle_id))
                store.db.execute("UPDATE blocks SET request_started_at=?,"
                                 "response_received_at=? WHERE cycle_id=?",
                                 (at, at, cycle_id))
                store.db.execute("UPDATE measurements SET request_started_at=?,"
                                 "response_received_at=? WHERE cycle_id=?",
                                 (at, at, cycle_id))
    finally:
        store.close()
    disabled = replace(device, id="inverter_disabled", name="DISABLED SYNTHETIC",
                       enabled=False, active_interface="none")
    settings = Settings(str(database), CATALOGUE_PATH, (device, disabled))
    app = create_app(settings, {device.id: BASE_CATALOGUE}, database,
                     start_workers=False)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    result = {}

    def run():
        asyncio.set_event_loop(loop)

        async def start_server():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            result.update(runner=runner,
                          port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start_server())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    yield {"url": f"http://127.0.0.1:{result['port']}/"}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_communication_section_and_themes(flexible_communication_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 950})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, flexible_communication_service, theme="dark")
        page.locator("[data-open=device]").click()
        page.locator("#device-body .current-cycle").wait_for(timeout=10000)
        overview = page.locator("[data-device-panel=overview]").inner_text()
        assert "Communication interfaces" in overview
        assert "remote_rs485" in overview
        assert "127.0.0.1:18443" in overview
        assert "gateway channel inverter_1" in overview
        assert "local_rs485" in overview and "Not selected — not polled" in overview
        assert "logger" in overview
        assert "logger serial configured (withheld)" in overview
        assert "321" not in overview
        assert "requires configuration selection and a controlled service restart" in overview
        button_labels = page.locator("button").evaluate_all(
            "els => els.map(element => element.innerText.toLowerCase())")
        assert not any("switch interface" in label or "change interface" in label
                       for label in button_labels)
        page.locator("[data-drawer=device] [data-close]").click()
        for theme in ("light", "instrument", "dark"):
            page.locator("#theme-toggle").click()
            assert page.evaluate("document.documentElement.dataset.theme") == theme
            assert "Communication interfaces" in overview
        open_drawer(page, "diagnostics")
        page.locator("#diagnostics-body").get_by_text(
            "Communication interfaces", exact=False).wait_for(timeout=10000)
        diagnostics = page.locator("#diagnostics-body").inner_text()
        assert "Not selected — not polled" in diagnostics
        assert not errors, errors
        page.close()
        browser.close()
