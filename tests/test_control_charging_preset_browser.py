"""Browser acceptance for the supervised 100 W charging preset (synthetic bench)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.ems.simulator import encode_passive_setpoints
from test_control_charging_preset import (
    PRESET_ID, ReferenceChargingBank, _make_preset_service, _writes,
)
from test_interactive_control_browser import (
    _authorize_ui, _open_control_workspace,
)
from test_unbalanced_support_physical import _refresh_telemetry_timestamps


def _start_browser_service(tmp_path, bench):
    service = _make_preset_service(tmp_path, bench)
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
    service["manager"].preset_response_timeout_s = 1.0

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

    stop_refresh = threading.Event()

    def refresh_loop():
        while not stop_refresh.wait(0.5):
            try:
                _refresh_telemetry_timestamps(
                    service["production"], service["home"].id)
            except Exception:
                pass

    refresh_thread = threading.Thread(target=refresh_loop, daemon=True)
    refresh_thread.start()

    original_stop = service["stop"]

    def stop():
        stop_refresh.set()
        refresh_thread.join(2)
        original_stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    service.update(url=f"http://127.0.0.1:{result['port']}/", stop=stop)
    return service


def test_charging_preset_browser_preview_confirm_success_and_restore(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from ari_sofar.command.bench_slave import VirtualSerialBench
    with VirtualSerialBench(register_bank=ReferenceChargingBank()) as bench:
        service = _start_browser_service(tmp_path, bench)
        try:
            with playwright.sync_playwright() as tool:
                browser = tool.chromium.launch()
                context = browser.new_context(viewport={"width": 1024, "height": 1024})
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text)
                        if message.type == "error" else None)
                try:
                    _open_control_workspace(page, service)
                    _authorize_ui(page)
                    button = page.locator("#control-preset-activate")
                    button.wait_for(state="visible", timeout=10000)
                    assert button.inner_text().strip() == "Activate 100 W charging"
                    assert button.is_enabled()
                    assert page.locator("#control-preset-execution").is_hidden()
                    button.click()
                    confirm = page.locator("#control-preset-confirm")
                    confirm.wait_for(state="visible", timeout=5000)
                    start = page.locator("#control-preset-confirm-start")
                    assert start.is_disabled()
                    preview_text = page.locator("#control-preset-preview-body").inner_text()
                    for expected in (
                            "Passive mode (3)", "Gdes -100", "Blo 350", "Bup 400",
                            "Blo 150", "Blo 100",
                            "Grid-power optimization / zero-grid charging: not evaluated or claimed"):
                        assert expected in preview_text, (expected, preview_text)
                    assert _writes(bench) == []
                    page.locator("#control-preset-confirm-ack").check()
                    assert start.is_enabled()
                    start.click()
                    page.wait_for_function(
                        """() => document.getElementById('control-preset-status')?.textContent?.trim() === 'Succeeded'""",
                        timeout=25000)
                    outcome = page.locator("#control-preset-outcome").inner_text()
                    assert "SUCCESS" in outcome
                    assert "charging activation successful" in outcome
                    assert "stabilized near 100 W: yes" in outcome
                    assert "Grid-power optimization / zero-grid charging: not evaluated or claimed" in outcome
                    assert "100" in page.locator("#control-preset-battery").inner_text()
                    readback = page.locator("#control-preset-readback").inner_text()
                    assert "Gdes -100 W, Blo 100 W, Bup 400 W" in readback
                    assert "verified" in readback
                    assert "Restoration required" in page.locator("#control-preset-restoration").inner_text()
                    stages = page.locator("#control-preset-stages li")
                    assert stages.count() == 4
                    assert all(stages.nth(i).get_attribute("data-status") == "completed"
                               for i in range(4))
                    assert _writes(bench) == [
                        (0x1110, [3]),
                        (0x1187, encode_passive_setpoints(-100, 350, 400)),
                        (0x1187, encode_passive_setpoints(-100, 150, 400)),
                        (0x1187, encode_passive_setpoints(-100, 100, 400)),
                    ]
                    assert page.locator("#control-restore-finish").is_enabled()
                    page.locator("#control-restore-finish").click()
                    page.wait_for_function(
                        """() => /restored and verified/.test(document.getElementById('control-message')?.textContent || '') &&
                        /session finished/.test(document.getElementById('control-message')?.textContent || '')""",
                        timeout=30000)
                    assert _writes(bench)[-2:] == [
                        (0x1187, encode_passive_setpoints(0, 0, 0)),
                        (0x1110, [0]),
                    ]
                    assert not service["auth_path"].exists()
                    assert not errors, errors
                finally:
                    page.close()
                    context.close()
                    browser.close()
        finally:
            service["stop"]()


def test_charging_preset_browser_cancel_then_restore(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from ari_sofar.command.bench_slave import VirtualSerialBench
    with VirtualSerialBench(
            register_bank=ReferenceChargingBank(no_charging=True)) as bench:
        service = _start_browser_service(tmp_path, bench)
        service["manager"].preset_response_timeout_s = 5.0
        try:
            with playwright.sync_playwright() as tool:
                browser = tool.chromium.launch()
                context = browser.new_context(viewport={"width": 1024, "height": 1024})
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text)
                        if message.type == "error" else None)
                try:
                    _open_control_workspace(page, service)
                    _authorize_ui(page, max_commands="8", duration="20")
                    page.locator("#control-preset-activate").click()
                    page.locator("#control-preset-confirm-ack").check()
                    page.locator("#control-preset-confirm-start").click()
                    page.wait_for_function(
                        """() => /Activate charging/.test(
                            document.getElementById('control-preset-stage')?.textContent || '')""",
                        timeout=15000)
                    cancel = page.locator("#control-preset-cancel")
                    cancel.wait_for(state="visible", timeout=5000)
                    cancel.click()
                    page.wait_for_function(
                        """() => document.getElementById('control-preset-status')?.textContent?.trim() === 'Cancelled'""",
                        timeout=15000)
                    assert "CANCELLED" in page.locator("#control-preset-outcome").inner_text()
                    assert len(_writes(bench)) == 2
                    page.locator("#control-restore-finish").click()
                    page.wait_for_function(
                        """() => /restored and verified/.test(document.getElementById('control-message')?.textContent || '') &&
                        /session finished/.test(document.getElementById('control-message')?.textContent || '')""",
                        timeout=30000)
                    assert not errors, errors
                finally:
                    page.close()
                    context.close()
                    browser.close()
        finally:
            service["stop"]()
