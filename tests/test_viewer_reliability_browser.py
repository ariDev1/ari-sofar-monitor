"""Deterministic synthetic Viewer reliability and consistency regressions."""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest
from aiohttp import web

from test_control_lifecycle import _two_device_service
from test_interactive_control_browser import (
    _apply_control, _authorize_ui, _open_control_workspace, _refresh_control_evidence_timestamps,
    _select_mode, _start_control_service,
)


@pytest.fixture
def viewer_service(tmp_path):
    service = _two_device_service(tmp_path)
    app = service["app"]
    runtime = service["runtime"]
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
            runtime.loop = asyncio.get_running_loop()
            result.update(
                runner=runner,
                port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    service.update({
        "url": f"http://127.0.0.1:{result['port']}/",
        "loop": loop,
        "stop": stop,
    })
    try:
        yield service
    finally:
        service["stop"]()


def _scenario(playwright):
    return playwright.sync_playwright()


def _open_ready_viewer(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(
        state="attached", timeout=20000)
    page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
        timeout=20000)
    page.wait_for_function(
        "() => document.getElementById('stream-state')?.textContent === 'Connected'",
        timeout=10000)


def test_websocket_watchdog_is_independent_per_device_and_foreground_refresh(
        viewer_service):
    playwright = pytest.importorskip("playwright.sync_api")
    stop_publish = threading.Event()
    with _scenario(playwright) as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            _open_ready_viewer(page, viewer_service)
            page.evaluate("""() => {
              window.__ariLatest = 0;
              const realFetch = window.fetch;
              window.fetch = (...args) => {
                const url = typeof args[0] === 'string' ? args[0] : args[0].url;
                if (url.includes('/devices/inverter_home/latest')) {
                  window.__ariLatest += 1;
                }
                return realFetch(...args);
              };
            }""")

            def publish_labor():
                while not stop_publish.wait(0.4):
                    viewer_service["loop"].call_soon_threadsafe(
                        viewer_service["runtime"].publish,
                        viewer_service["lab"].id,
                        f"labor-cycle-{time.monotonic()}")

            publisher = threading.Thread(target=publish_labor, daemon=True)
            publisher.start()
            try:
                # Labor continues receiving measurement-cycle messages; the
                # stalled ARI stream still triggers its own fallback refresh.
                page.wait_for_function(
                    "() => window.__ariLatest > 0", timeout=9000)
            finally:
                stop_publish.set()
                publisher.join(2)
            page.evaluate("() => { window.__ariLatest = 0; }")
            page.evaluate("""() => {
              Object.defineProperty(document, 'visibilityState', {
                configurable: true, get: () => 'hidden'});
              document.dispatchEvent(new Event('visibilitychange'));
              Object.defineProperty(document, 'visibilityState', {
                configurable: true, get: () => 'visible'});
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_function(
                "() => window.__ariLatest > 0", timeout=3000)
            assert not errors, errors
        finally:
            stop_publish.set()
            page.close()
            browser.close()


def test_rapid_device_switch_ignores_delayed_control_state_response(
        viewer_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with _scenario(playwright) as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            _open_ready_viewer(page, viewer_service)
            page.evaluate("""() => {
              window.__controlStateEvents = [];
              window.addEventListener('ari:control-state', event => {
                window.__controlStateEvents.push(event.detail.deviceId);
              });
              const realFetch = window.fetch;
              window.fetch = async (...args) => {
                const url = typeof args[0] === 'string' ? args[0] : args[0].url;
                if (url.endsWith('/ems/devices/inverter_home/control')) {
                  await new Promise(resolve => setTimeout(resolve, 900));
                }
                return realFetch(...args);
              };
            }""")
            page.locator("#control-open").click()
            page.locator("#inverter-control-panel").wait_for(
                state="visible", timeout=10000)
            page.select_option("#device-select", viewer_service["lab"].id)
            page.wait_for_function(
                """() => (document.getElementById('control-panel-subtitle')
                    ?.textContent || '').includes('Labor synthetic')""",
                timeout=10000)
            page.wait_for_function(
                """() => window.__controlStateEvents.includes('inverter_lab')""",
                timeout=10000)
            page.evaluate("() => { window.__controlStateEvents = []; }")
            # The delayed ARI control response resolves after the switch and
            # must never overwrite the selected Labor control state.
            page.wait_for_timeout(1200)
            assert "Labor synthetic" in page.locator(
                "#control-panel-subtitle").inner_text()
            assert page.evaluate("window.__controlStateEvents") == []
            # Rapid ARI/Labor switching always ends on the selected device.
            for device_id in (viewer_service["home"].id,
                              viewer_service["lab"].id,
                              viewer_service["home"].id,
                              viewer_service["lab"].id):
                page.select_option("#device-select", device_id)
            page.wait_for_function(
                """() => (document.getElementById('control-panel-subtitle')
                    ?.textContent || '').includes('Labor synthetic')""",
                timeout=10000)
            assert "Labor synthetic" in page.locator(
                "#control-panel-subtitle").inner_text()
            assert not errors, errors
        finally:
            page.close()
            browser.close()


def test_device_switch_during_command_execution_keeps_binding_and_other_device(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    manager = service["manager"]
    home, lab = service["home"], service["lab"]
    entered, release = threading.Event(), threading.Event()
    original_write = service["fake_client"].write_words

    def slow_write(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original_write(*args, **kwargs)

    service["fake_client"].write_words = slow_write
    try:
      with _scenario(playwright) as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        errors = []
        apply_bodies = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: apply_bodies.append(
            request.post_data_json)
            if request.method == "POST" and
            request.url.endswith(f"/ems/devices/{home.id}/control/apply")
            else None)
        try:
            _open_control_workspace(page, service)
            _authorize_ui(page)
            _refresh_control_evidence_timestamps(service["production"], home.id)
            _select_mode(page, "3")
            page.evaluate("""() => {
              window.__controlStateEvents = [];
              window.addEventListener('ari:control-state', event => {
                window.__controlStateEvents.push(event.detail.deviceId);
              });
            }""")
            _apply_control(page)
            assert entered.wait(10)
            # Switch away while the physical command is already dispatched.
            page.select_option("#device-select", lab.id)
            page.wait_for_function(
                """() => (document.getElementById('control-panel-subtitle')
                    ?.textContent || '').includes('Labor synthetic')""",
                timeout=10000)
            page.evaluate("() => { window.__controlStateEvents = []; }")
            release.set()
            page.wait_for_function(
                """id => (document.getElementById('control-panel-subtitle')
                    ?.textContent || '').includes('Labor synthetic')""",
                arg=lab.id, timeout=10000)
            page.wait_for_timeout(350)
            # The old ARI command result does not overwrite the Labor view.
            assert "Labor synthetic" in page.locator(
                "#control-panel-subtitle").inner_text()
            assert apply_bodies and apply_bodies[0]["expected_device_id"] == home.id
            assert apply_bodies[0]["expected_review_id"]
            assert apply_bodies[0]["expected_session_id"]
            assert service["fake_client"].writes == [(0x1110, [3])]
            with manager._lock:
                session = manager._sessions[home.id]
                assert session["current_verified"]["energy_storage_mode"] == 3
            # Switching back loads the completed ARI state rather than trusting
            # a cancelled browser request to have cancelled the command.
            page.select_option("#device-select", home.id)
            page.wait_for_function(
                """() => /Passive/.test(
                    document.getElementById('control-verified-mode')
                      ?.textContent || '')""",
                timeout=10000)
            assert "ARI synthetic" in page.locator(
                "#control-panel-subtitle").inner_text()
            assert not errors, errors
        finally:
            release.set()
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_apply_missing_review_binding_is_refused_without_write_browser(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path, with_template=True)
    home = service["home"]
    try:
      with _scenario(playwright) as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            _open_control_workspace(page, service)
            _authorize_ui(page)
            _refresh_control_evidence_timestamps(service["production"], home.id)
            _select_mode(page, "3")

            def strip_binding(route):
                body = dict(route.request.post_data_json or {})
                body.pop("expected_review_id", None)
                route.continue_(post_data=json.dumps(body))

            page.route("**/control/apply", strip_binding)
            _apply_control(page)
            page.wait_for_function(
                """() => {
                    const text = document.getElementById('control-message')
                        ?.textContent || '';
                    return /Command refused/i.test(text) && !/reviewing/i.test(text)
                        && /review|session/i.test(text);
                }""",
                timeout=10000)
            message = page.locator("#control-message").inner_text()
            assert "Command refused" in message
            assert "review" in message.lower() or "session" in message.lower()
            assert service["fake_client"].writes == []
            with service["manager"]._lock:
                execution = service["manager"]._sessions[home.id].get(
                    "physical_execution") or {}
                assert execution.get("command_count", 0) == 0
            assert not errors, errors
        finally:
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_delayed_out_of_order_latest_response_does_not_overwrite_newer_state(
        viewer_service):
    playwright = pytest.importorskip("playwright.sync_api")
    home = viewer_service["home"]
    with _scenario(playwright) as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            _open_ready_viewer(page, viewer_service)
            page.evaluate("""id => {
              window.__orderCalls = 0;
              const realFetch = window.fetch;
              window.fetch = async (...args) => {
                const url = typeof args[0] === 'string' ? args[0] : args[0].url;
                if (!url.includes(`/devices/${id}/latest`)) {
                  return realFetch(...args);
                }
                window.__orderCalls += 1;
                const response = await realFetch(...args);
                if (window.__orderCalls === 1) {
                  const data = await response.clone().json();
                  data.cycle = {...(data.cycle || {}),
                    communication_outcome: 'STALE_SENTINEL'};
                  await new Promise(resolve => setTimeout(resolve, 900));
                  return new Response(JSON.stringify(data), {
                    status: 200,
                    headers: {'Content-Type': 'application/json'}});
                }
                return response;
              };
            }""", home.id)
            page.evaluate("""() => {
              Object.defineProperty(document, 'visibilityState', {
                configurable: true, get: () => 'visible'});
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_function("() => window.__orderCalls === 1", timeout=3000)
            # A second foreground refresh supersedes the delayed response with
            # a newer request; the older response must never overwrite it.
            page.evaluate("""() =>
              document.dispatchEvent(new Event('visibilitychange'))""")
            page.wait_for_function(
                "() => window.__orderCalls >= 2", timeout=3000)
            page.wait_for_function(
                """() => (document.getElementById('footer-cycle')
                    ?.textContent || '').includes('Received')""",
                timeout=5000)
            page.wait_for_timeout(1100)
            footer = page.locator("#footer-cycle").inner_text()
            assert "STALE_SENTINEL" not in footer
            assert "Received" in footer
            assert not errors, errors
        finally:
            page.close()
            browser.close()


def test_websocket_disconnect_reconnects_and_resumes_live_refresh(
        viewer_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with _scenario(playwright) as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            _open_ready_viewer(page, viewer_service)
            future = asyncio.run_coroutine_threadsafe(
                viewer_service["runtime"].close_websockets(),
                viewer_service["loop"])
            future.result(5)
            page.wait_for_function(
                """() => ['Reconnecting', 'Connecting'].includes(
                    document.getElementById('stream-state')?.textContent)""",
                timeout=5000)
            page.wait_for_function(
                """() => document.getElementById('stream-state')?.textContent === 'Connected'""",
                timeout=8000)
            assert not errors, errors
        finally:
            page.close()
            browser.close()
