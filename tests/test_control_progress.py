"""Operation-specific notifications against the synthetic control gateway."""
import asyncio
import threading

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.control import progress
from ari_sofar.control.system_log import _load_audit_events
from ari_sofar.web.keys import RUNTIME
from test_unbalanced_support_physical import _make_physical_service
from test_interactive_control_browser import (
    _authorize_ui, _open_control_workspace, _start_control_service,
)


def test_notification_failure_is_observational():
    async def run():
        op = progress.Operation(None, "home", "apply")
        calls = []

        def execute():
            progress.stage(session_id="test")
            progress.stage("Checking telemetry freshness")
            calls.append("write")
            return {"request_status": "success"}

        assert await asyncio.to_thread(op.run, execute) == {"request_status": "success"}
        assert calls == ["write"]
        stream = progress.ProgressStream()
        current = dict(device_id="home", sequence=4, order=3, finished=False)
        stream.publish(current)
        stream.publish(dict(current, sequence=5, order=1, finished=True))
        assert stream.latest["home"] == current
        assert progress._outcome("apply", {"outcome_unknown": True}).startswith(
            "Transmission uncertain")
        assert progress._outcome("restore", {"request_status": "failure"}).startswith(
            "Restoration incomplete")
        for reason in ("communication_failure", "inverter_rejection", "readback_mismatch"):
            assert progress._outcome("apply", {"request_status": "failure",
                                     "result_classification": reason}).startswith("Command failed")
    asyncio.run(run())


def test_stream_read_only_and_async_log_delivery(tmp_path, monkeypatch):
    app, home, lab, _ = _make_physical_service(tmp_path)
    runtime = app[RUNTIME]
    started, release = threading.Event(), threading.Event()
    calls = []

    def publish(source, devices, *, start_at, end_at):
        assert source is runtime and devices == [home.id] and start_at <= end_at
        started.set()
        release.wait(5)

    def apply(device, body):
        calls.append(device)
        progress.stage(session_id="test")
        return {"request_status": "failure", "error_category": "synthetic"}

    monkeypatch.setattr(runtime.system_log, "publish_audit_changes", publish)
    monkeypatch.setattr(runtime.interactive_control, "apply", apply)

    async def run():
        async with TestClient(TestServer(app)) as client:
            socket = await client.ws_connect("/ws/v1/measurements")
            log = await client.ws_connect("/ws/v1/system-log")
            try:
                await socket.send_json({"type": "control_progress", "action": "apply",
                                        "device_id": lab.id})
                path = f"/api/v1/ems/devices/{home.id}/control"
                assert (await client.post(path + "/progress")).status in (404, 405)
                response = await asyncio.wait_for(client.post(path + "/apply", json={}), 2)
                assert await asyncio.to_thread(started.wait, 1)
                assert "backend;dur=" in response.headers["Server-Timing"]
                while True:
                    event = await socket.receive_json(timeout=2)
                    if event["type"] == "control_progress" and event["finished"]:
                        break
                assert event["operation_id"] == response.headers["X-Control-Operation"]
                assert event["device_id"] == home.id
                assert event["stage"] == "Command refused — synthetic"
                assert calls == [home.id]
            finally:
                release.set()
                await log.close()
                await socket.close()
    asyncio.run(run())


def test_progress_stays_live_during_blocked_frame_query(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    manager = service["manager"]
    original = manager._fresh_frame_for_physical
    entered, release = threading.Event(), threading.Event()
    armed = {"value": False}

    def delayed(device):
        if armed["value"]:
            entered.set()
            assert release.wait(10)
        return original(device)

    monkeypatch.setattr(manager, "_fresh_frame_for_physical", delayed)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 960, "height": 1024})
            _open_control_workspace(page, service)
            _authorize_ui(page)
            assert "remaining" in page.locator("#control-session-state").inner_text()
            page.locator("#compact-console").click()
            posts = []
            page.on("request", lambda request: posts.append(request.url)
                    if request.method == "POST" and request.url.endswith("/control/apply")
                    else None)
            page.locator("#control-mode-select").select_option("3")
            armed["value"] = True
            page.locator("#control-mode-apply").click()
            assert entered.wait(5)
            page.wait_for_function("""() => /Checking telemetry freshness/.test(
                document.getElementById('control-message')?.textContent || '')""")
            first = page.locator("#control-message").inner_text()
            page.wait_for_timeout(450)
            second = page.locator("#control-message").inner_text()
            assert first != second and "s" in second
            page.locator("#control-mode-apply").evaluate("button => button.click()")
            assert len(posts) == 1
            release.set()
            page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""")
            assert len(service["fake_client"].writes) == 1
            browser.close()
    finally:
        release.set()
        service["stop"]()


def test_live_progress_and_order(tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_control_service(tmp_path)
    manager = service["manager"]
    client = service["fake_client"]
    original = manager._physical_preflight
    acquire = manager._request_control_acquisition
    write = client.write_words
    read = client.readback
    waits = {key: threading.Event() for key in ("preflight", "refresh", "read", "write", "restore")}
    attempts = []

    def preflight(*args, **kwargs):
        attempts.append(kwargs["action"])
        if len(attempts) == 1:
            waits["preflight"].wait(15)
            result, frame = original(*args, **kwargs)
            return {**result, "ready": False, "blockers": [
                {"code": "required_measurement_not_control_fresh"}]}, frame
        return original(*args, **kwargs)

    def refreshing(*args, **kwargs):
        if kwargs["reason"].startswith("preflight:"):
            waits["refresh"].wait(15)
        return acquire(*args, **kwargs)

    def delayed_read(**kwargs):
        waits["read"].wait(15)
        return read(**kwargs)

    def delayed_write(*args, **kwargs):
        waits["restore" if len(client.writes) == 2 else "write"].wait(15)
        return write(*args, **kwargs)

    def expect(tab, text):
        tab.wait_for_function(
            "s => document.querySelector('#control-message')?.textContent.includes(s)",
            arg=text, timeout=10000)

    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open_control_workspace(page, service)
            _authorize_ui(page)
            other = browser.new_page(viewport={"width": 960, "height": 1024})
            _open_control_workspace(other, service)
            other.locator("#compact-console").click()
            monkeypatch.setattr(manager, "_physical_preflight", preflight)
            monkeypatch.setattr(manager, "_request_control_acquisition", refreshing)
            monkeypatch.setattr(client, "readback", delayed_read)
            monkeypatch.setattr(client, "write_words", delayed_write)
            reads = client.readbacks
            page.evaluate("""() => window.addEventListener('ari:control-progress',
              e => window.lastStage = e.detail)""")
            page.evaluate("""() => window.addEventListener('ari:control-progress',
              e => { if (e.detail.step) (window.steps ||= []).push(e.detail.step); })""")
            page.locator("#control-mode-select").select_option("3")
            page.locator("#control-mode-apply").click()
            expect(page, "Checking telemetry freshness")
            expect(other, "Checking telemetry freshness")
            assert other.locator("#control-mode-apply").is_disabled()
            page.locator("#control-mode-apply").evaluate("b => b.click()")
            page.evaluate("""() => window.dispatchEvent(new CustomEvent('ari:control-progress',
              {detail: {...lastStage, sequence: lastStage.sequence - 1, stage: 'STALE'}}))""")
            expect(page, "Checking telemetry freshness")
            waits["preflight"].set()
            expect(page, "Refreshing required measurements")
            other.close()
            other = browser.new_page(viewport={"width": 960, "height": 1024})
            _open_control_workspace(other, service)
            expect(other, "Refreshing required measurements")
            assert other.locator("#control-restore-finish").is_disabled()
            other.locator("#compact-console").click()
            for tab in (page, other):
                for theme in ("light", "instrument", "dark"):
                    tab.evaluate("""theme => {
                      for (let n = 0; n < 3 && document.documentElement.dataset.theme !== theme; n++)
                        document.querySelector('#theme-toggle').click();
                    }""", theme)
                    assert tab.evaluate("document.documentElement.dataset.theme") == theme
                    assert tab.locator("#control-message").evaluate(
                        "e => e.offsetHeight > 0 && e.scrollWidth <= e.clientWidth")
            expect(page, "taking longer than usual")
            expect(other, "taking longer than usual")
            other.screenshot(path=tmp_path / "refresh.png")
            waits["refresh"].set()
            expect(page, "Reading current register values")
            waits["read"].set()
            expect(page, "Transmitting command")
            page.screenshot(path=tmp_path / "command.png")
            waits["write"].set()
            expect(page, "applied and verified")
            page.screenshot(path=tmp_path / "verified.png")
            assert client.writes == [(0x1110, [3])]
            assert client.readbacks == reads + 1
            for key, value in (("blo", "100"), ("bup", "250")):
                page.locator(f"#control-{key}-number").fill(value)
            page.locator("#control-bup-apply").click()
            expect(page, "Blo 100 W, Bup 250 W applied and verified")
            page.locator("#control-restore-finish").click()
            expect(page, "Restoring battery schedule · 1/2 · transmission")
            page.screenshot(path=tmp_path / "restoration.png")
            waits["restore"].set()
            expect(page, "session finished")
            assert [r for r, _ in client.writes] == [0x1110, 0x1187, 0x1187, 0x1110]
            assert client.readbacks == reads + 4
            assert attempts == ["apply", "apply", "apply", "restore", "restore"]
            assert set(page.evaluate("window.steps")) == {1, 2}
            events = _load_audit_events(service["runtime"], [
                {"id": service["home"].id, "name": "Synthetic"}], None, None)
            details = [e["details"]["activity_details"] for e in events]
            sequence = next(d for d in details if d.get("restoration_steps"))
            times = [s["timing"] for s in sequence["restoration_steps"]]
            assert times[0]["operation_id"] == times[1]["operation_id"]
            assert times[0]["inclusive_s"]["command_lock"] >= 0
            assert sequence["execution_timing"]["restore_through_last_step_s"] == pytest.approx(
                times[1]["request_preparation_s"] + times[1]["total_s"])
            assert sum(bool(d.get("execution_timing")) for d in details
                       if d["record_class"] == "physical_command") == 4
            page.locator("#system-log-open").click()
            page.wait_for_function("""() => /verified · [0-9.]+ s/i.test(
                document.querySelector('#system-log-rows').textContent)""")
            page.locator("#system-log-expand").click()
            page.screenshot(path=tmp_path / "log.png")
            page.locator("#system-log-expand").click()
            page.locator("#system-log-open").click()
            _authorize_ui(page)
            client.registers[0x1110] = [3]
            page.locator("#control-mode-select").select_option("3")
            page.locator("#control-mode-apply").click()
            expect(page, "Command refused")
            page.screenshot(path=tmp_path / "refused.png")
            assert len(client.writes) == 4
            assert not errors
            # Close the submitting tab during the actual gateway call. The
            # service must finish the single in-flight operation independently.
            client.registers[0x1110] = [0]
            waits["write"].clear()
            other.close()
            other = browser.new_page()
            _open_control_workspace(other, service)
            page.locator("#control-mode-select").select_option("3")
            page.locator("#control-mode-apply").click()
            expect(page, "Transmitting command")
            page.close()
            waits["write"].set()
            expect(other, "Command verified")
            assert client.writes[4:] == [(0x1110, [3])]
            browser.close()
    finally:
        for event in waits.values():
            event.set()
        service["stop"]()
