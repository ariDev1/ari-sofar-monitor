"""Browser acceptance for the lightweight research recording drawer and indicator."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlparse

import pytest
from aiohttp import web

from ari_sofar.catalogue import load_catalogue
from ari_sofar.control.system_log import SystemLogStore
from ari_sofar.devices import Settings
from ari_sofar.ems.config import EmsConfig, EmsDeviceConfig, EmsLimits
from ari_sofar.ems.replay import run_replay
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME
from test_ems_runtime import build_production_db, synthetic_device

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")


def _ems_config(tmp_path, devices, *, enabled):
    return replace(EmsConfig(
        enabled=enabled, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / "browser-recording-ems.sqlite"),
        retention_hours=24,
        limits=EmsLimits(max_charge_w=1000, max_discharge_w=1000,
                         max_grid_import_w=2000, max_grid_export_w=2000,
                         soc_min_pct=10, soc_max_pct=95,
                         battery_min_temperature_c=0,
                         battery_max_temperature_c=45),
        devices={device.id: EmsDeviceConfig(
            device.id, True,
            ("observe_autonomous", "zero_pcc", "charge_only",
             "fixed_battery_power", "phase_aware_research"))
            for device in devices},
        strategies={
            "observe_autonomous": {},
            "zero_pcc": {"target_w": 0},
            "charge_only": {"target_grid_w": 0},
            "fixed_battery_power": {"target_grid_w": 0, "battery_power_w": 400},
            "phase_aware_research": {"noise_threshold_w": 10},
        }), recording_mode="manual")


def _start_service(tmp_path, *, enabled=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    production = tmp_path / "production.sqlite"
    recent = datetime.now(timezone.utc) - timedelta(seconds=3)
    build_production_db(production, [home, lab], offsets=(0, 1, 2, 3),
                        start=recent)
    config = _ems_config(tmp_path, [home, lab], enabled=enabled)
    if enabled:
        run_replay(
            production, config.database, config, [home, lab],
            start=(recent - timedelta(seconds=1)).isoformat(),
            end=(recent + timedelta(seconds=10)).isoformat())
        store = EmsResearchStore(config.database)
        try:
            historical = store.begin_session(
                kind="replay", mode="offline_replay",
                devices=[{"device_id": home.id, "device_name": home.name},
                         {"device_id": lab.id, "device_name": lab.name}],
                config={"synthetic": True}, source_label="synthetic_history",
                started_at=(datetime.now(timezone.utc) -
                            timedelta(hours=2)).isoformat())
            store.finish_session(
                historical, status="completed",
                ended_at=(datetime.now(timezone.utc) -
                          timedelta(hours=1, minutes=50)).isoformat(),
                summary={"stopped_reason": "synthetic_history"})
        finally:
            store.close()
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"), (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)
    runtime = app[RUNTIME]
    runtime.interactive_control.physical_authorization_path = (
        tmp_path / "absent-physical-authorization.json")
    runtime.interactive_control.physical_authorization_template_path = (
        tmp_path / "absent-physical-authorization-template.json")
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

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    return {
        "url": f"http://127.0.0.1:{result['port']}/",
        "stop": stop,
        "home": home, "lab": lab, "production": production,
        "config": config, "runtime": runtime,
        "recent": recent,
        "eval_now": recent + timedelta(seconds=4),
    }


def _wait_view(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(
        state="attached", timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=20000)
    page.locator("#research-recording-open").wait_for(
        state="visible", timeout=10000)


def _wait_recording_state(page, expected, timeout=15000):
    page.wait_for_function(
        """expected => (document.getElementById('rr-state')?.textContent || '')
              .trim() === expected""", arg=expected, timeout=timeout)


def _open_recording_drawer(page):
    page.locator("#research-recording-open").click()
    page.locator('[data-drawer="research-recording"]').wait_for(
        state="visible", timeout=10000)


def _evaluate_current_frame(service):
    runner = service["runtime"].ems_runner
    assert runner is not None
    for device in (service["home"], service["lab"]):
        result = runner.evaluate_device(
            device.id, now=service["eval_now"].isoformat(), force=True)
        assert result["skipped"] is False, result
    return runner.session_id


def _system_log_events(path):
    store = SystemLogStore(path, read_only=True)
    try:
        events, _ = store.list_events(limit=1000)
        return events
    finally:
        store.close()


def test_recording_drawer_inactive_active_header_history_and_preservation(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 1280})
            page = context.new_page()
            errors = []
            requests = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: requests.append(
                (request.method, request.url)))
            try:
                production_hash = hashlib.sha256(
                    service["production"].read_bytes()).hexdigest()
                controls_before = {
                    device_id: control.snapshot()
                    for device_id, control in service["runtime"].controls.items()}
                _wait_view(page, service)
                assert page.locator("#research-recording-open").is_visible()
                assert page.locator("#research-recording-indicator").is_hidden()
                assert page.locator("#research-recording-summary").inner_text() == "Inactive"
                page.evaluate("window.scrollTo(0, 0)")
                page.locator(".status-bar").screenshot(
                    path="/tmp/opencode/research-recording-original-nav.png")

                _open_recording_drawer(page)
                _wait_recording_state(page, "Inactive")
                drawer = page.locator('[data-drawer="research-recording"]')
                device_inputs = page.locator("[data-rr-device]")
                assert device_inputs.count() == 2
                assert set(device_inputs.evaluate_all(
                    "nodes => nodes.map(node => node.value)")) == {
                        "inverter_home", "inverter_lab"}
                device_text = page.locator("#rr-devices").inner_text()
                assert "ARI" in device_text and "Labor" in device_text
                strategy_labels = page.locator("[data-rr-strategy]").evaluate_all(
                    "nodes => nodes.map(node => node.closest('label').innerText.trim())")
                assert strategy_labels == [
                    "Autonomous observation", "Phase-aware analysis",
                    "Zero PCC", "Charge only", "Fixed battery power"]
                assert page.locator("[data-rr-strategy]").evaluate_all(
                    "nodes => nodes.every(node => (node.closest('label').title || '').length > 20)")
                scope_note = page.locator(".rr-scope-note").inner_text().lower()
                assert "software-only research recording" in scope_note
                assert "no physical inverter commands" in scope_note
                assert "no interruption to normal measurement acquisition" in scope_note
                page.locator("#rr-strategy-help summary").click()
                help_text = page.locator("#rr-strategy-help-list").inner_text()
                for phrase in ("proposes no control target", "Hypothetical",
                               "never sent", "not guaranteed"):
                    assert phrase in help_text
                strategy_text = page.locator("#rr-strategies-fieldset").inner_text().lower()
                for phrase in ("hypothetical research calculations",
                               "simulated command outcomes",
                               "not physical inverter behaviour",
                               "no strategy or simulation transmits a command"):
                    assert phrase in strategy_text, phrase
                page.locator("#rr-strategy-help summary").click()
                assert not page.locator("#rr-strategy-help").evaluate("node => node.open")
                assert page.locator("#rr-duration").input_value() == "3600"
                duration_options = page.locator("#rr-duration option").all_inner_texts()
                assert duration_options == [
                    "5 minutes", "15 minutes", "30 minutes", "60 minutes",
                    "2 hours", "6 hours", "Custom…"]
                assert page.locator("#rr-custom-wrap").is_hidden()
                page.locator("#rr-duration").select_option("custom")
                assert page.locator("#rr-custom-wrap").is_visible()
                assert page.locator("#rr-custom-minutes").get_attribute("max") == "1440"
                page.locator("#rr-duration").select_option("3600")
                assert page.locator("#rr-custom-wrap").is_hidden()
                assert page.locator("#rr-start").is_enabled()
                assert page.locator("#rr-stop").is_disabled()
                # Historical access remains available while recording is inactive.
                query_end = datetime.now(timezone.utc)
                query_start = query_end - timedelta(minutes=5)
                history = page.evaluate(
                    """async ([start, end]) => {
                      const response = await fetch('/api/v1/ems/devices/inverter_home/history?' +
                        new URLSearchParams({start, end, limit: 10}));
                      return await response.json();
                    }""", [query_start.isoformat(), query_end.isoformat()])
                assert history["point_count"] >= 1
                assert not [method for method, _url in requests if method == "POST"]
                inactive_positions = page.evaluate("""() => ({
                  config: document.querySelector('.rr-config-card').getBoundingClientRect().top,
                  actions: document.querySelector('.rr-actions-panel').getBoundingClientRect().top,
                  live: document.querySelector('.rr-live-card').getBoundingClientRect().top,
                })""")
                assert inactive_positions["config"] < inactive_positions["actions"]
                assert inactive_positions["actions"] < inactive_positions["live"]
                inactive_footprint = page.locator("#rr-footprint").inner_text()
                assert inactive_footprint.endswith("KiB")
                assert "MiB" not in inactive_footprint
                drawer.screenshot(path="/tmp/opencode/research-recording-inactive.png")

                # ARI and Labor are independently selectable; strategies are selectable.
                lab_box = page.locator('#rr-device-inverter_lab')
                lab_box.uncheck()
                assert page.locator("#rr-device-inverter_home").is_checked()
                assert not lab_box.is_checked()
                lab_box.check()
                for strategy_id in ("phase_aware_research", "charge_only",
                                    "fixed_battery_power"):
                    page.locator(f"#rr-strategy-{strategy_id}").uncheck()
                assert page.locator("#rr-strategy-observe_autonomous").is_checked()
                assert page.locator("#rr-strategy-zero_pcc").is_checked()

                # Start a selected recording.
                page.locator("#rr-start").click()
                _wait_recording_state(page, "Recording")
                indicator = page.locator("#research-recording-indicator")
                indicator.wait_for(state="visible", timeout=5000)
                assert page.locator("#research-recording-summary").inner_text() == "Recording"
                assert "REC" in indicator.inner_text()
                elapsed_before = page.locator("#research-recording-elapsed").inner_text()
                assert len(elapsed_before.split(":")) == 3
                assert page.locator("#rr-start").is_disabled()
                assert page.locator("#rr-stop").is_enabled()
                assert page.locator("#rr-duration").is_disabled()
                assert all(page.locator("[data-rr-device]").evaluate_all(
                    "nodes => nodes.map(node => node.disabled)"))
                assert all(page.locator("[data-rr-strategy]").evaluate_all(
                    "nodes => nodes.map(node => node.disabled)"))
                active_layout = page.evaluate("""() => {
                  const live = document.querySelector('.rr-live-card').getBoundingClientRect();
                  const actions = document.querySelector('.rr-actions-panel').getBoundingClientRect();
                  const config = document.querySelector('.rr-config-card').getBoundingClientRect();
                  const stop = document.getElementById('rr-stop').getBoundingClientRect();
                  const start = document.getElementById('rr-start').getBoundingClientRect();
                  const deviceLabel = document.querySelector('#rr-device-inverter_home').closest('label');
                  const strategyLabel = document.querySelector('#rr-strategy-observe_autonomous').closest('label');
                  return {
                    liveTop: live.top, actionsTop: actions.top, configTop: config.top,
                    stopTop: stop.top, stopLeft: stop.left, startLeft: start.left,
                    deviceOpacity: getComputedStyle(deviceLabel).opacity,
                    strategyOpacity: getComputedStyle(strategyLabel).opacity,
                  };
                }""")
                assert active_layout["liveTop"] < active_layout["actionsTop"]
                assert active_layout["actionsTop"] < active_layout["configTop"]
                assert active_layout["stopTop"] < active_layout["configTop"]
                assert active_layout["stopLeft"] < active_layout["startLeft"]
                assert active_layout["deviceOpacity"] == "1"
                assert active_layout["strategyOpacity"] == "1"
                session_id = page.evaluate(
                    "async () => (await (await fetch('/api/v1/ems/recording')).json()).session_id")
                assert session_id

                # Produce persisted synthetic frames/decisions/simulations.
                assert _evaluate_current_frame(service) == session_id
                page.locator("#rr-refresh").click()
                page.wait_for_function(
                    """() => Number(document.getElementById('rr-frames')?.textContent) === 2""",
                    timeout=15000)
                status = page.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                assert status["recording"] is True
                assert status["counts"]["frames"] == 2
                assert status["counts"]["decisions"] == 4
                assert int(page.locator("#rr-decisions").inner_text()) == 4
                assert int(page.locator("#rr-simulations").inner_text()) == status["counts"]["simulations"]
                assert page.locator("#rr-footprint").inner_text() != "—"
                assert page.locator("#rr-delta").inner_text() != "—"
                assert page.locator("#rr-filesystem").inner_text() != "—"
                assert "free of" in page.locator("#rr-filesystem").inner_text().lower()
                live_text = page.locator(".rr-live-card").inner_text().lower()
                assert "logical recording data generated" in live_text
                assert "ems database storage" in live_text
                storage_note = page.locator("#rr-storage-note").inner_text().lower()
                assert "main + wal + shm" in storage_note
                assert "wal/checkpoint" in storage_note
                assert "not exact session payload size" in storage_note
                assert page.locator("#rr-start-time").inner_text().endswith("UTC")
                page.wait_for_function(
                    """initial => (document.getElementById('research-recording-elapsed')
                      ?.textContent || '') !== initial""",
                    arg=elapsed_before, timeout=5000)
                elapsed_after = page.locator("#research-recording-elapsed").inner_text()
                assert elapsed_after != elapsed_before
                drawer.screenshot(path="/tmp/opencode/research-recording-active.png")
                page.locator('[data-drawer="research-recording"] [data-close]').click()
                page.locator('[data-drawer="research-recording"]').wait_for(
                    state="hidden", timeout=5000)
                page.evaluate("window.scrollTo(0, 0)")
                page.locator(".status-bar").screenshot(
                    path="/tmp/opencode/research-recording-header-rec.png")

                # Browser refresh recovers the active recording and indicator.
                page.reload()
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#research-recording-indicator").wait_for(
                    state="visible", timeout=15000)
                assert page.locator("#research-recording-summary").inner_text() == "Recording"
                _open_recording_drawer(page)
                _wait_recording_state(page, "Recording")
                assert "REC" in page.locator("#research-recording-indicator").inner_text()
                assert page.locator("#rr-start").is_disabled()
                assert page.locator("#rr-stop").is_enabled()
                assert page.locator("#rr-device-inverter_home").is_checked()
                assert page.locator("#rr-device-inverter_lab").is_checked()
                assert page.locator("#rr-device-inverter_home").is_disabled()
                assert page.locator("#rr-strategy-observe_autonomous").is_checked()
                assert page.locator("#rr-strategy-zero_pcc").is_checked()
                active_after_reload = page.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                assert active_after_reload["session_id"] == session_id

                # Stop recording safely; acquisition/control state is untouched.
                page.locator("#rr-stop").click()
                _wait_recording_state(page, "Inactive")
                page.locator("#research-recording-indicator").wait_for(
                    state="hidden", timeout=5000)
                assert page.locator("#research-recording-summary").inner_text() == "Inactive"
                assert page.locator("#rr-start").is_enabled()
                assert page.locator("#rr-stop").is_disabled()
                action_text = page.locator("#rr-action-status").inner_text()
                assert "stopped" in action_text.lower()
                assert "not affected" in action_text.lower()
                stopped = page.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                assert stopped["recording"] is False
                assert stopped["session_id"] == session_id
                assert stopped["last_session"]["status"] == "completed"
                assert stopped["counts"] == {
                    "frames": 2, "decisions": 4,
                    "simulations": status["counts"]["simulations"]}

                # Previous sessions collapse/expand with identity, timestamps,
                # duration, devices, status and available counts; no delete/archive.
                assert not page.locator("#rr-history").evaluate("node => node.open")
                page.locator("#rr-history > summary").click()
                page.locator("#rr-history .rr-session").first.wait_for(
                    state="visible", timeout=10000)
                assert page.locator("#rr-history .rr-session").count() >= 3
                history_text = page.locator("#rr-history-body").inner_text()
                assert session_id in history_text
                assert "inverter_home" not in history_text
                assert "ARI synthetic" in history_text
                assert "Labor synthetic" in history_text
                assert "completed" in history_text
                assert "frames" in history_text and "decisions" in history_text
                assert "Duration" in history_text and "Start (UTC)" in history_text
                assert "End (UTC)" in history_text
                assert page.locator("#rr-history button").count() == 0
                drawer.screenshot(path="/tmp/opencode/research-recording-history.png")

                # Historical API remains readable after stopping.
                history_after = page.evaluate(
                    """async ([start, end]) => {
                      const response = await fetch('/api/v1/ems/devices/inverter_home/history?' +
                        new URLSearchParams({start, end, limit: 10}));
                      return await response.json();
                    }""", [query_start.isoformat(), query_end.isoformat()])
                assert history_after["point_count"] >= 1

                # System Log contains lifecycle events, not continuous frames/simulations.
                service["runtime"].system_log.flush(5.0)
                log_payload = page.evaluate(
                    """async () => await (await fetch(
                      '/api/v1/system-log?search=ems_research_recording&limit=100')).json()""")
                types = {event["event_type"] for event in log_payload["events"]}
                assert "ems_research_recording_started" in types
                assert "ems_research_recording_stopped" in types
                for event in log_payload["events"]:
                    if event["event_type"].startswith("ems_research_recording"):
                        assert "measurements" not in event.get("metadata", {})

                # No control/acquisition changes, no physical control requests.
                assert {
                    device_id: control.snapshot()
                    for device_id, control in service["runtime"].controls.items()
                } == controls_before
                assert hashlib.sha256(
                    service["production"].read_bytes()).hexdigest() == production_hash
                mutating = [(method, url) for method, url in requests
                            if method not in ("GET", "HEAD")]
                assert all(
                    url.startswith(service["url"].rstrip("/") + "/api/v1/ems/recording/") and
                    method == "POST" for method, url in mutating), mutating
                request_paths = [urlparse(url).path for _method, url in requests]
                assert not [path for path in request_paths
                            if re.search(r"/control(?:/|$)", path)]
                assert not [path for path in request_paths
                            if re.search(r"/acquisition(?:/|$)", path)]
                assert not errors, errors
                page.close()
            finally:
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_recording_custom_duration_expiry_concurrent_tabs_and_no_manual_restart(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page_a = context.new_page()
            page_b = context.new_page()
            errors = []
            for page in (page_a, page_b):
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text)
                        if message.type == "error" and
                        "409 (Conflict)" not in message.text else None)
            try:
                _wait_view(page_a, service)
                _wait_view(page_b, service)
                _open_recording_drawer(page_a)
                _open_recording_drawer(page_b)
                _wait_recording_state(page_a, "Inactive")
                _wait_recording_state(page_b, "Inactive")
                assert page_a.locator("#rr-start").is_enabled()
                assert page_b.locator("#rr-start").is_enabled()
                # Concurrent operator/browser start attempts cannot create
                # duplicate/overlapping runners.
                page_a.locator("#rr-start").click()
                page_b.locator("#rr-start").click()
                page_a.wait_for_function(
                    """() => (document.getElementById('rr-state')?.textContent || '') === 'Recording' ||
                      (document.getElementById('rr-action-status')?.textContent || '').includes('Start failed')""",
                    timeout=15000)
                page_b.wait_for_function(
                    """() => (document.getElementById('rr-state')?.textContent || '') === 'Recording' ||
                      (document.getElementById('rr-action-status')?.textContent || '').includes('Start failed')""",
                    timeout=15000)
                # Eventually both tabs reflect the single active session.
                _wait_recording_state(page_a, "Recording", timeout=15000)
                _wait_recording_state(page_b, "Recording", timeout=15000)
                status = page_a.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                sessions = page_a.evaluate(
                    """async () => await (await fetch('/api/v1/ems/recording/sessions?limit=50')).json()""")
                active_sessions = [item for item in sessions["sessions"]
                                   if item["status"] == "in_progress"]
                assert len(active_sessions) == 1
                assert active_sessions[0]["session_id"] == status["session_id"]
                assert page_a.locator("#research-recording-indicator").is_visible()
                assert page_b.locator("#research-recording-indicator").is_visible()
                page_a.locator("#rr-stop").click()
                _wait_recording_state(page_a, "Inactive", timeout=15000)
                _wait_recording_state(page_b, "Inactive", timeout=15000)
                assert page_a.locator("#research-recording-indicator").is_hidden()
                assert page_b.locator("#research-recording-indicator").is_hidden()

                # Custom duration expires automatically and finalizes the session.
                page_a.locator("#rr-duration").select_option("custom")
                page_a.locator("#rr-custom-minutes").fill("0.03")
                page_a.locator("#rr-start").click()
                _wait_recording_state(page_a, "Recording")
                short_session = page_a.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                assert short_session["duration_s"] == pytest.approx(1.8, abs=0.1)
                page_a.locator("#research-recording-indicator").wait_for(
                    state="visible", timeout=5000)
                _wait_recording_state(page_a, "Inactive", timeout=15000)
                page_a.locator("#research-recording-indicator").wait_for(
                    state="hidden", timeout=5000)
                expired = page_a.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                assert expired["recording"] is False
                assert expired["last_session"]["session_id"] == short_session["session_id"]
                assert expired["last_session"]["status"] == "completed"
                assert expired["last_session"]["stopped_reason"] == "duration_expired"
                assert expired["session_id"] == short_session["session_id"]

                # Manual recording never auto-restarts after a browser refresh.
                session_count = len(page_a.evaluate(
                    """async () => (await (await fetch('/api/v1/ems/recording/sessions?limit=50')).json()).sessions"""))
                reload_requests = []
                page_a.on("request", lambda request: reload_requests.append(
                    (request.method, request.url)))
                page_a.reload()
                _wait_view(page_a, service)
                page_a.wait_for_timeout(1200)
                after_reload = page_a.evaluate(
                    "async () => await (await fetch('/api/v1/ems/recording')).json()")
                assert after_reload["recording"] is False
                assert after_reload["startup_recording_mode"] == "manual"
                assert page_a.locator("#research-recording-indicator").is_hidden()
                assert page_a.locator("#research-recording-summary").inner_text() == "Inactive"
                after_sessions = page_a.evaluate(
                    """async () => (await (await fetch('/api/v1/ems/recording/sessions?limit=50')).json()).sessions""")
                assert len(after_sessions) == session_count
                assert not [item for item in reload_requests
                            if item[0] == "POST" and "/ems/recording/start" in item[1]]
                assert not errors, errors
            finally:
                page_a.close()
                page_b.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_recording_unavailable_and_error_states(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    disabled = _start_service(tmp_path / "disabled", enabled=False)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1200, "height": 800})
            page = context.new_page()
            errors = []
            requests = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: requests.append(
                (request.method, request.url)))
            try:
                _wait_view(page, disabled)
                _open_recording_drawer(page)
                _wait_recording_state(page, "Unavailable")
                message = page.locator("#rr-message").inner_text().lower()
                assert "unavailable" in message
                assert page.locator("#rr-start").is_disabled()
                assert page.locator("#rr-stop").is_disabled()
                assert page.locator("#rr-devices").inner_text().strip()
                assert not [method for method, _url in requests if method == "POST"]
                page.screenshot(path="/tmp/opencode/research-recording-unavailable.png")
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        disabled["stop"]()

    # API status failure renders an explicit unavailable error state.
    service = _start_service(tmp_path / "error", enabled=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1200, "height": 800})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/ems/recording",
                       lambda route: route.fulfill(
                           status=503, content_type="application/json",
                           body=json.dumps({"error": "synthetic unavailable"})))
            try:
                page.goto(service["url"])
                page.locator("#device-select option").nth(1).wait_for(
                    state="attached", timeout=20000)
                page.locator("#research-recording-open").click()
                page.locator('[data-drawer="research-recording"]').wait_for(
                    state="visible", timeout=10000)
                _wait_recording_state(page, "Unavailable")
                assert "recording status unavailable" in page.locator(
                    "#rr-message").inner_text().lower()
                assert page.locator("#rr-start").is_disabled()
                assert page.locator("#rr-stop").is_disabled()
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_recording_compact_navigation_themes_and_responsive_layout(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _wait_view(page, service)
                # Original layout entry and existing navigation remain intact.
                for selector in ("#control-open", "#research-recording-open",
                                 'button[data-open="diagnostics"]',
                                 "#system-log-open", 'button[data-open="settings"]'):
                    assert page.locator(selector).is_visible(), selector
                page.evaluate("window.scrollTo(0, 0)")
                page.locator(".status-bar").screenshot(
                    path="/tmp/opencode/research-recording-original-nav.png")

                # Compact layout places Research recording under Monitoring.
                page.locator("#compact-console").click()
                assert page.evaluate("document.body.classList.contains('compact-console')")
                monitoring_toggle = page.locator('[popovertarget="console-monitoring"]')
                assert monitoring_toggle.is_visible()
                monitoring_toggle.click()
                monitoring_menu = page.locator("#console-monitoring")
                monitoring_menu.wait_for(state="visible", timeout=5000)
                research_menu_button = monitoring_menu.locator(
                    '[data-open="research-recording"]')
                assert research_menu_button.is_visible()
                assert "Research" in research_menu_button.inner_text()
                assert "Recording" in monitoring_toggle.inner_text()
                page.screenshot(path="/tmp/opencode/research-recording-compact-nav.png",
                                full_page=False)
                research_menu_button.click()
                page.locator('[data-drawer="research-recording"]').wait_for(
                    state="visible", timeout=10000)
                _wait_recording_state(page, "Inactive")
                page.locator('[data-drawer="research-recording"] [data-close]').click()
                page.locator('[data-drawer="research-recording"]').wait_for(
                    state="hidden", timeout=5000)
                assert page.evaluate(
                    "document.activeElement?.getAttribute('popovertarget')") == "console-monitoring"
                page.locator("#compact-console").click()
                assert not page.evaluate("document.body.classList.contains('compact-console')")
                assert page.locator("#research-recording-open").is_visible()

                # All three themes style the drawer with theme tokens.
                _open_recording_drawer(page)
                _wait_recording_state(page, "Inactive")
                drawer = page.locator('[data-drawer="research-recording"]')
                theme_styles = {}
                for theme in ("dark", "light", "instrument"):
                    page.evaluate(
                        """theme => { let guard = 0;
                          while (document.documentElement.dataset.theme !== theme &&
                                 guard++ < 4)
                            document.getElementById('theme-toggle').click(); }""",
                        theme)
                    assert page.evaluate("document.documentElement.dataset.theme") == theme
                    styles = page.evaluate("""() => {
                      const drawer = document.querySelector('[data-drawer="research-recording"]');
                      const badge = document.getElementById('rr-state');
                      const card = drawer.querySelector('.rr-card');
                      return {
                        drawerBg: getComputedStyle(drawer).backgroundColor,
                        cardBg: getComputedStyle(card).backgroundColor,
                        badgeColor: getComputedStyle(badge).color,
                        borderColor: getComputedStyle(card).borderColor,
                      };
                    }""")
                    assert all(value.startswith("rgb(") for value in styles.values())
                    theme_styles[theme] = styles
                assert theme_styles["dark"]["drawerBg"] != theme_styles["light"]["drawerBg"]
                assert theme_styles["instrument"]["drawerBg"] != theme_styles["dark"]["drawerBg"]
                # Return to dark for narrow/responsive capture.
                page.evaluate(
                    """() => { let guard = 0;
                      while (document.documentElement.dataset.theme !== 'dark' &&
                             guard++ < 4)
                        document.getElementById('theme-toggle').click(); }""")

                # Active REC indicator stays visible in compact layout and opens drawer.
                page.locator("#rr-start").click()
                _wait_recording_state(page, "Recording")
                page.locator("#research-recording-indicator").wait_for(
                    state="visible", timeout=5000)
                page.locator('[data-drawer="research-recording"] [data-close]').click()
                page.locator('[data-drawer="research-recording"]').wait_for(
                    state="hidden", timeout=5000)
                page.locator("#compact-console").click()
                assert page.evaluate("document.body.classList.contains('compact-console')")
                assert page.locator("#research-recording-indicator").is_visible()
                page.locator("#research-recording-indicator").click()
                page.locator('[data-drawer="research-recording"]').wait_for(
                    state="visible", timeout=10000)
                _wait_recording_state(page, "Recording")
                page.locator("#rr-stop").click()
                _wait_recording_state(page, "Inactive")

                # Narrow viewport: drawer remains usable with no horizontal overflow.
                page.set_viewport_size({"width": 420, "height": 760})
                page.wait_for_timeout(150)
                metrics = page.evaluate("""() => {
                  const drawer = document.querySelector('[data-drawer="research-recording"]');
                  const rect = drawer.getBoundingClientRect();
                  return {
                    left: rect.left, right: rect.right, width: rect.width,
                    viewport: window.innerWidth,
                    drawerScrollWidth: drawer.scrollWidth,
                    bodyOverflow: document.documentElement.scrollWidth - window.innerWidth,
                    strategyColumns: getComputedStyle(
                      document.querySelector('#rr-strategies')).gridTemplateColumns.split(' ').length,
                  };
                }""")
                assert metrics["left"] >= -1
                assert metrics["right"] <= metrics["viewport"] + 1
                assert metrics["drawerScrollWidth"] <= metrics["width"] + 1
                assert metrics["bodyOverflow"] <= 1
                assert metrics["strategyColumns"] == 1
                for selector in ("#rr-start", "#rr-stop", "#rr-refresh",
                                 "#rr-duration", "#rr-history > summary"):
                    assert page.locator(selector).is_visible(), selector
                page.screenshot(path="/tmp/opencode/research-recording-narrow.png",
                                full_page=False)
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
