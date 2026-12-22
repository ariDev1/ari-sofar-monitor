"""Browser acceptance for the Historical 100 W charging preset (synthetic bench)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.ems.simulator import encode_passive_setpoints
from test_control_charging_preset import PRESET_ID, _writes
from test_control_historical_preset import (
    HISTORICAL_ID, HistoricalChargingBank, _make_historical_service,
)
from test_interactive_control_browser import (
    _authorize_ui, _open_control_workspace,
)


def _start_historical_browser_service(tmp_path, bench):
    service = _make_historical_service(tmp_path, bench, hold_scale=0.004)
    if service["auth_path"].exists():
        service["auth_path"].unlink()
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    service["manager"].physical_authorization_template_path = template_path
    service["manager"].preset_response_timeout_s = 3.0
    app = service["app"]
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
            result.update(
                runner=runner,
                port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    original_stop = service["stop"]

    def stop():
        original_stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    service.update(url=f"http://127.0.0.1:{result['port']}/", stop=stop)
    return service


def test_historical_preset_browser_select_preview_success_and_restore(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from ari_sofar.command.bench_slave import VirtualSerialBench
    with VirtualSerialBench(register_bank=HistoricalChargingBank()) as bench:
        service = _start_historical_browser_service(tmp_path, bench)
        try:
            with playwright.sync_playwright() as tool:
                browser = tool.chromium.launch()
                context = browser.new_context(
                    viewport={"width": 1024, "height": 1024})
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text)
                        if message.type == "error" else None)
                try:
                    _open_control_workspace(page, service)
                    _authorize_ui(page, max_commands="12", duration="60")
                    selector = page.locator("#control-preset-select")
                    selector.wait_for(state="visible", timeout=10000)
                    options = selector.locator("option")
                    assert options.count() == 2
                    assert options.nth(0).inner_text().strip() == "Activate 100 W charging"
                    assert options.nth(1).inner_text().strip() == "Historical 100 W charging"
                    button = page.locator("#control-preset-activate")
                    assert button.inner_text().strip() == "Activate 100 W charging"
                    selector.select_option(HISTORICAL_ID)
                    page.wait_for_function(
                        """() => document.getElementById('control-preset-activate')?.textContent?.trim() === 'Historical 100 W charging'""",
                        timeout=5000)
                    button.click()
                    page.locator("#control-preset-confirm").wait_for(
                        state="visible", timeout=5000)
                    start = page.locator("#control-preset-confirm-start")
                    assert start.is_disabled()
                    preview = page.locator("#control-preset-preview-body").inner_text()
                    for expected in (
                            "Historical stage 1", "Historical stage 8",
                            "Historical stage 9", "434.324 s", "433.672 s",
                            "commands 337-341", "1004.233 s",
                            "No undocumented keepalive"):
                        assert expected in preview, (expected, preview)
                    assert _writes(bench) == []
                    page.locator("#control-preset-confirm-ack").check()
                    assert start.is_enabled()
                    start.click()
                    page.wait_for_function(
                        """() => document.getElementById('control-preset-status')?.textContent?.trim() === 'Succeeded'""",
                        timeout=40000)
                    outcome = page.locator("#control-preset-outcome").inner_text()
                    assert "HISTORICAL REPLAY SUCCEEDED" in outcome
                    assert "A: yes" in outcome and "E: yes" in outcome
                    assert "F: not evaluated" in outcome
                    assert "Local research record: persisted" in outcome
                    assert "Independent physical energy balance: not evaluated" in outcome
                    readback = page.locator("#control-preset-readback").inner_text()
                    assert "Gdes -100 W, Blo 100 W, Bup 400 W" in readback
                    assert "verified" in readback
                    assert "Restoration required" in page.locator(
                        "#control-preset-restoration").inner_text()
                    stages = page.locator("#control-preset-stages li")
                    assert stages.count() == 9
                    assert all(stages.nth(i).get_attribute("data-status") == "completed"
                               for i in range(9))
                    assert _writes(bench) == [
                        (0x1110, [3]),
                        (0x1187, encode_passive_setpoints(0, 166, 400)),
                        (0x1187, encode_passive_setpoints(103, 166, 400)),
                        (0x1187, encode_passive_setpoints(-63, 166, 400)),
                        (0x1187, encode_passive_setpoints(-100, 166, 400)),
                        (0x1187, encode_passive_setpoints(-100, 200, 400)),
                        (0x1187, encode_passive_setpoints(-100, 350, 400)),
                        (0x1187, encode_passive_setpoints(-100, 150, 400)),
                        (0x1187, encode_passive_setpoints(-100, 100, 400)),
                    ]
                    page.locator("#control-restore-finish").click()
                    page.wait_for_function(
                        """() => /restored and verified/.test(document.getElementById('control-message')?.textContent || '') &&
                        /session finished/.test(document.getElementById('control-message')?.textContent || '')""",
                        timeout=30000)
                    assert _writes(bench)[-2:] == [
                        (0x1187, encode_passive_setpoints(0, 0, 0)),
                        (0x1110, [0]),
                    ]
                    assert not errors, errors
                finally:
                    page.close()
                    context.close()
                    browser.close()
        finally:
            service["stop"]()
