"""Focused browser acceptance for the Inverter Control electrical-response chart."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import threading
import time

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.storage import Store
from ari_sofar.web.keys import RUNTIME
from test_interactive_control_browser import _authorize_ui, _open_control_workspace
from test_unbalanced_support_physical import (
    DummyOwnership, FakeSchedulePhysicalClient, LoadSyntheticTransport,
    RecordingAcquisitionControl, V06, _gateway_status_rules,
    _make_physical_service, _seed_remote_power_evidence, _seed_zero_schedule,
)


class _LatestOnlyControl(RecordingAcquisitionControl):
    """Keep control evidence fresh without moving historical chart samples."""

    def __init__(self, database, device_id):
        super().__init__()
        self.database = database
        self.device_id = device_id

    def _refresh_telemetry(self):
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.database) as db:
            cycle = db.execute(
                "SELECT cycle_id FROM cycles WHERE device_id=? "
                "ORDER BY started_at DESC LIMIT 1", (self.device_id,)).fetchone()
            if cycle is None:
                return
            cycle_id = cycle[0]
            db.execute("UPDATE cycles SET started_at=?,completed_at=? "
                       "WHERE cycle_id=?", (now, now, cycle_id))
            db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                       "WHERE cycle_id=?", (now, now, cycle_id))
            db.execute("UPDATE measurements SET request_started_at=?,"
                       "response_received_at=? WHERE cycle_id=?", (now, now, cycle_id))
            db.execute(
                "UPDATE auxiliary_blocks SET response_received_at=? "
                "WHERE snapshot_id IN (SELECT snapshot_id FROM auxiliary_snapshots "
                "WHERE device_id=?)", (now, self.device_id))
            db.commit()


def _seed_response_history(database, device, *, count=56, interval=1.5):
    store = Store(database)
    try:
        now = datetime.now(timezone.utc)
        for index in range(count):
            wave = index % 8
            transport = LoadSyntheticTransport(
                pcc_total=80 + wave * 28,
                phases=(-60 - wave * 8, 320 + wave * 12, -120 - wave * 6),
                battery_power=40 + wave * 32,
                pv_power=120 + (7 - wave) * 18,
                soc=54 + index // 6,
                temperature=24 + index // 8,
                inverter_total=30 + wave * 20,
                inverter_phases=(10 + wave, -20 - wave, 40 + wave),
            )
            cycle_id, _, _ = acquire_cycle(device, transport, V06, store)
            at = now - timedelta(seconds=(count - index) * interval + 1.5)
            with store.db:
                store.db.execute(
                    "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                    (at.isoformat(), at.isoformat(), cycle_id))
                store.db.execute(
                    "UPDATE blocks SET request_started_at=?,response_received_at=? "
                    "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
                store.db.execute(
                    "UPDATE measurements SET request_started_at=?,response_received_at=? "
                    "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
    finally:
        store.close()


def _start_response_service(tmp_path):
    app, home, lab, production = _make_physical_service(tmp_path)
    _seed_zero_schedule(production, home.id)
    _seed_remote_power_evidence(production, home.id)
    _seed_response_history(production, home)
    runtime = app[RUNTIME]
    manager = runtime.interactive_control
    auth_path = tmp_path / "physical-command-authorization.json"
    template_path = tmp_path / "physical-authorization-template.json"
    template_path.write_text(json.dumps({
        "gateway_channel": "inverter_1",
        "gateway_address": "127.0.0.1",
        "gateway_port": 18080,
        "expected_serial_path": "/dev/serial/by-id/usb-TEST-COMMAND-if00-port0",
        "command_token_file": str(tmp_path / "command.token"),
    }))
    template_path.chmod(0o600)
    manager.physical_authorization_path = auth_path
    manager.physical_authorization_template_path = template_path
    manager.physical_post_write_wait_s = 0.0
    manager.gateway_command_capability_probe = (
        lambda device: _gateway_status_rules(device, feed_in=False))
    fake_client = FakeSchedulePhysicalClient()
    manager.physical_client_factory = lambda auth: fake_client
    runtime.ownership = DummyOwnership()
    runtime.controls[home.id] = _LatestOnlyControl(production, home.id)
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
        "home": home, "lab": lab, "production": production,
        "audit_path": production.with_name("ari-sofar-control-audit.sqlite"),
        "runtime": runtime, "manager": manager,
        "auth_path": auth_path, "fake_client": fake_client,
        "stop": stop,
    }


def _wait_response(page):
    page.locator("#control-response-card").wait_for(state="visible", timeout=10000)
    page.locator("#control-response-plots .control-chart-sample").first.wait_for(
        timeout=15000)
    return page.locator("#control-response-card")


def _response_summary(page):
    return page.locator(".response-summary-status").inner_text()


def test_response_chart_channels_live_markers_preferences_and_inspection(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_response_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 1024})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)
            series_requests = {}
            active_series = set()
            def on_request(request):
                if "/history/series?" not in request.url:
                    return
                channel = request.url.split("channel=")[1].split("&")[0]
                assert channel not in active_series, channel
                active_series.add(channel)
                series_requests[channel] = series_requests.get(channel, 0) + 1
            def on_response(response):
                if "/history/series?" in response.url:
                    channel = response.url.split("channel=")[1].split("&")[0]
                    active_series.discard(channel)
            def on_failed(request):
                if "/history/series?" in request.url:
                    channel = request.url.split("channel=")[1].split("&")[0]
                    active_series.discard(channel)
            page.on("request", on_request)
            page.on("response", on_response)
            page.on("requestfailed", on_failed)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            card = _wait_response(page)
            assert "Live · 2 min" in _response_summary(page)
            assert page.locator("#control-response-window").input_value() == "120"
            assert any((path or "").strip() for path in page.locator(
                "#control-response-plots .control-chart-series").evaluate_all(
                    "nodes => nodes.map(n => n.getAttribute('d'))"))
            default_legend = page.locator("#control-response-legend .response-legend-item")
            assert default_legend.count() >= 2
            legend_text = page.locator("#control-response-legend").inner_text()
            assert "Battery" in legend_text and "Grid PCC" in legend_text

            # Pause display / return to live.
            page.locator("#control-response-pause").click()
            page.wait_for_function("""() => /Paused/.test(
                document.querySelector('.response-summary-status')?.textContent || '')""")
            assert page.locator("#control-response-pause").inner_text() == "Resume display"
            page.locator("#control-response-live").click()
            page.wait_for_function("""() => /Live/.test(
                document.querySelector('.response-summary-status')?.textContent || '')""")

            # Collapsible chart.
            page.locator("#control-response-card > summary").click()
            assert not card.evaluate("e => e.open")
            page.locator("#control-response-card > summary").click()
            assert card.evaluate("e => e.open")

            # Persist time range and selected channels per device.
            page.locator("#control-response-window").select_option("300")
            page.wait_for_function("""() => /5 min/.test(
                document.querySelector('.response-summary-status')?.textContent || '')""")
            page.locator("#control-response-config > summary").click()
            page.locator("#control-response-source").select_option("inverter_ac")
            page.locator("#control-response-field").select_option("U")
            page.locator('#control-response-phase-l1').check()
            page.locator("#control-response-add").click()
            page.locator('#control-response-legend .response-legend-item').filter(
                has_text="Inverter AC · voltage · L1").wait_for(timeout=10000)
            page.locator('.response-plot[data-unit="V"] .control-chart-sample').first.wait_for(
                timeout=10000)
            assert page.locator("#control-response-plots .response-plot").count() == 2
            colors = page.locator("#control-response-legend .response-dot").evaluate_all(
                "nodes => nodes.map(n => getComputedStyle(n).backgroundColor)")
            assert len(set(colors)) >= 3
            # Axis zoom controls are functional and persisted.
            width_min = page.locator('#control-response-axes input[data-unit="W"][data-axis="min"]')
            width_max = page.locator('#control-response-axes input[data-unit="W"][data-axis="max"]')
            width_min.fill("-500")
            width_min.dispatch_event("change")
            width_max.fill("500")
            width_max.dispatch_event("change")
            stored = json.loads(page.evaluate(
                "() => localStorage.getItem('ari-sofar.control-response.v1:inverter_home')"))
            assert stored["range"] == 300
            assert stored["yBounds"]["W"] == {"min": -500, "max": 500}
            assert any(item["source"] == "inverter_ac" and item["field"] == "U"
                       and item["phase"] == "l1" for item in stored["channels"])
            page.locator("#control-response-reset-axes").click()
            stored = json.loads(page.evaluate(
                "() => localStorage.getItem('ari-sofar.control-response.v1:inverter_home')"))
            assert stored["yBounds"] == {}

            # Saved per-device selections survive reload.
            page.reload()
            _open_control_workspace(page, service)
            card = _wait_response(page)
            assert page.locator("#control-response-window").input_value() == "300"
            assert page.locator('#control-response-legend .response-legend-item').filter(
                has_text="Inverter AC · voltage · L1").count() == 1
            assert page.locator("#control-response-plots .response-plot").count() == 2

            # Sample inspection and close.
            page.locator("#control-response-plots .control-chart-sample").first.click()
            page.locator("#control-response-sample .response-sample-value").wait_for(
                state="visible", timeout=5000)
            page.locator("#control-response-sample .response-sample-details > summary").click()
            sample_text = page.locator("#control-response-sample").inner_text()
            assert "Selected sample" in sample_text
            assert "Provenance & raw sample evidence" in sample_text
            page.locator("#control-response-sample .response-sample-close").click()
            page.locator("#control-response-sample").wait_for(state="hidden")
            # Remove added voltage channel.
            page.locator('.response-channel-chip[data-channel="ac_voltage_l1"] button').click()
            page.wait_for_function("""() => document.querySelectorAll(
                '#control-response-plots .response-plot').length === 1""")
            page.locator("#control-response-window").select_option("120")
            page.wait_for_function("""() => /2 min/.test(
                document.querySelector('.response-summary-status')?.textContent || '')""")

            # Seed refused and unverified outcomes; ensure they are never
            # rendered as verified parameter changes.
            store = ControlAuditStore(service["audit_path"], read_only=True)
            try:
                session_id = store.db.execute(
                    "SELECT session_id FROM control_sessions ORDER BY started_at DESC LIMIT 1"
                ).fetchone()[0]
            finally:
                store.close()
            store = ControlAuditStore(service["audit_path"])
            try:
                store.record_physical_event(session_id, "physical_command_refused", {
                    "summary": "synthetic refusal", "display_label": "Command refused",
                    "physical_transmission": False})
                store.record_physical_event(session_id, "physical_command_completed", {
                    "status": "PHYSICAL_WRITE_ACKNOWLEDGED_UNVERIFIED",
                    "physical_transmission": True, "write_acknowledged": True,
                    "register_hex": "0x1110", "readback": {},
                    "summary": "synthetic unverified command"})
            finally:
                store.close()

            # Perform a simulated physical change through the existing UI.
            channels_before = page.locator("#control-response-legend .response-legend-item").count()
            page.locator("#control-mode-select").select_option("3")
            page.locator("#control-mode-apply").click()
            page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=20000)
            page.wait_for_function("""() => [...document.querySelectorAll(
                '.control-chart-event-label')].some(node =>
                node.textContent.includes('Mode 0 → 3'))""", timeout=15000)
            assert service["fake_client"].writes == [(0x1110, [3])]
            verified = page.locator(
                '.control-chart-event[data-command-state="verified"][data-parameter-change="true"]')
            assert verified.count() >= 1
            assert any("Mode 0 → 3" in (item["text"] or "")
                       for item in page.locator(".control-chart-event-label").evaluate_all(
                           "nodes => nodes.map(n => ({text: n.textContent}))"))
            refused = page.locator('.control-chart-event[data-command-state="refused"]')
            unverified = page.locator('.control-chart-event[data-command-state="unverified"]')
            requested = page.locator('.control-chart-event[data-command-state="requested"]')
            assert refused.count() >= 1 and unverified.count() >= 1
            assert requested.count() >= 1
            assert refused.first.get_attribute("data-parameter-change") == "false"
            assert unverified.first.get_attribute("data-parameter-change") == "false"
            assert requested.first.get_attribute("data-parameter-change") == "false"
            assert any("Requested" in (item["text"] or "")
                       for item in page.locator(".control-chart-event-label").evaluate_all(
                           "nodes => nodes.map(n => ({text: n.textContent}))"))
            legend_text = page.locator("#control-response-legend").inner_text()
            assert "requested" in legend_text and "verified" in legend_text
            assert page.locator("#control-response-legend .response-legend-item").count() == channels_before
            assert _response_summary(page).startswith("Live · 2 min")

            # Live update: append a new persisted sample without touching control.
            count_before = page.locator("#control-response-plots .control-chart-sample").count()
            store = Store(service["production"])
            try:
                transport = LoadSyntheticTransport(
                    pcc_total=340, phases=(-60, 360, -120), battery_power=280,
                    pv_power=190, soc=60, temperature=26, inverter_total=120,
                    inverter_phases=(20, -30, 60))
                cycle_id, _, _ = acquire_cycle(
                    service["home"], transport, V06, store)
            finally:
                store.close()
            page.wait_for_function(
                "count => document.querySelectorAll("
                "'#control-response-plots .control-chart-sample').length > count",
                arg=count_before, timeout=12000)
            assert page.locator("#control-response-window").input_value() == "120"
            assert page.locator("#control-response-card").evaluate("e => e.open")
            assert not errors, errors
            browser.close()
    finally:
        service["stop"]()


def test_response_layers_reflect_samples_trace_and_trend_selections(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_response_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            _wait_response(page)
            page.locator("#control-response-pause").click()
            page.wait_for_function("""() => /Paused/.test(
                document.querySelector('.response-summary-status')?.textContent || '')""")

            def layers():
                return page.evaluate("""() => ({
                  samples: document.querySelectorAll(
                    '#control-response-plots .control-chart-sample').length,
                  trace: [...document.querySelectorAll(
                    '#control-response-plots .control-chart-series')]
                    .map(node => (node.getAttribute('d') || '').trim()),
                  trend: [...document.querySelectorAll(
                    '#control-response-plots .control-chart-trend')]
                    .map(node => (node.getAttribute('d') || '').trim()),
                  samplesChecked: document.getElementById(
                    'control-response-samples').checked,
                  traceChecked: document.getElementById(
                    'control-response-trace').checked,
                  trendChecked: document.getElementById(
                    'control-response-trend').checked,
                  trendControlsHidden: document.querySelector(
                    '.response-trend-controls')?.hidden ?? null,
                })""")

            state = layers()
            assert state["samplesChecked"] and state["traceChecked"]
            assert not state["trendChecked"] and state["trendControlsHidden"]
            assert state["samples"] > 0
            assert state["trace"] and all(state["trace"])
            assert not any(state["trend"])

            # Samples only: exact sample markers disappear while trace remains.
            page.locator("#control-response-samples").uncheck()
            page.wait_for_function("""() => document.querySelectorAll(
                '#control-response-plots .control-chart-sample').length === 0""")
            state = layers()
            assert state["samples"] == 0
            assert state["trace"] and all(state["trace"])
            assert not any(state["trend"])
            assert json.loads(page.evaluate(
                "() => localStorage.getItem('ari-sofar.control-response.v1:inverter_home')")
            )["layerSamples"] is False

            # Trace off: neither trace nor samples shown.
            page.locator("#control-response-trace").uncheck()
            page.wait_for_function("""() => [...document.querySelectorAll(
                '#control-response-plots .control-chart-series')]
                .every(node => !(node.getAttribute('d') || '').trim())""")
            state = layers()
            assert state["samples"] == 0
            assert not any(state["trace"])
            assert not any(state["trend"])

            # Samples on, trend on: trend renders, trace is decluttered off.
            page.locator("#control-response-samples").check()
            page.locator("#control-response-trend").check()
            page.wait_for_function("""() => {
              const trend = [...document.querySelectorAll(
                '#control-response-plots .control-chart-trend')];
              return trend.length > 0 && trend.every(node => (node.getAttribute('d') || '').trim());
            }""")
            state = layers()
            assert state["samples"] > 0
            assert not state["traceChecked"]
            assert state["trace"] and not any(state["trace"])
            assert state["trend"] and all(state["trend"])
            assert state["trendControlsHidden"] is False

            # Operator can re-enable trace alongside trend.
            page.locator("#control-response-trace").check()
            page.wait_for_function("""() => {
              const trace = [...document.querySelectorAll(
                '#control-response-plots .control-chart-series')];
              return trace.length > 0 && trace.every(node => (node.getAttribute('d') || '').trim());
            }""")
            state = layers()
            assert state["samples"] > 0
            assert state["trace"] and all(state["trace"])
            assert state["trend"] and all(state["trend"])

            # Samples off with trace + trend on keeps both line layers only.
            page.locator("#control-response-samples").uncheck()
            page.wait_for_function("""() => document.querySelectorAll(
                '#control-response-plots .control-chart-sample').length === 0""")
            state = layers()
            assert state["samples"] == 0
            assert state["trace"] and all(state["trace"])
            assert state["trend"] and all(state["trend"])

            # Trend off leaves samples + trace unaffected.
            page.locator("#control-response-samples").check()
            page.locator("#control-response-trend").uncheck()
            page.wait_for_function("""() => [...document.querySelectorAll(
                '#control-response-plots .control-chart-trend')]
                .every(node => !(node.getAttribute('d') || '').trim())""")
            state = layers()
            assert state["samples"] > 0
            assert state["trace"] and all(state["trace"])
            assert not any(state["trend"])
            stored = json.loads(page.evaluate(
                "() => localStorage.getItem('ari-sofar.control-response.v1:inverter_home')"))
            assert stored["layerSamples"] is True
            assert stored["layerTrace"] is True
            assert stored["layerTrend"] is False
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_response_chart_responsive_themes_and_screenshots(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_response_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            card = _wait_response(page)
            for theme in ("dark", "light", "instrument"):
                page.evaluate("""theme => {
                  for (let i = 0; i < 3 && document.documentElement.dataset.theme !== theme; i++)
                    document.getElementById('theme-toggle').click();
                }""", theme)
                assert page.evaluate("document.documentElement.dataset.theme") == theme
                assert card.evaluate("e => e.offsetWidth > 0 && e.getBoundingClientRect().height > 100")

            def capture(mode):
                for width in (960, 1440, 1920):
                    page.set_viewport_size({"width": width, "height": 1024})
                    page.wait_for_timeout(180)
                    box = card.bounding_box()
                    control_box = page.locator("#inverter-control-panel").bounding_box()
                    assert box and control_box
                    assert box["width"] > 260, (mode, width, box)
                    assert box["x"] >= control_box["x"] and box["x"] < control_box["x"] + control_box["width"]
                    assert page.locator("#control-response-plots .control-chart-sample").count() > 0
                    assert page.evaluate(
                        "() => document.documentElement.scrollWidth <= "
                        "document.documentElement.clientWidth + 1")
                    page.screenshot(path=str(tmp_path /
                        f"response-{mode}-{width}.png"))

            capture("self-use")
            page.set_viewport_size({"width": 1440, "height": 1024})
            page.locator("#control-mode-select").select_option("3")
            page.locator("#control-mode-apply").click()
            page.wait_for_function("""() => /Mode 3 · Passive applied and verified/.test(
                document.getElementById('control-message')?.textContent || '')""",
                timeout=20000)
            page.wait_for_function("""() => [...document.querySelectorAll(
                '.control-chart-event-label')].some(node =>
                node.textContent.includes('Mode 0 → 3'))""", timeout=15000)
            capture("passive")
            assert not errors, errors
            browser.close()
    finally:
        service["stop"]()


def test_response_chart_emonio_independent_series_provenance_and_stale_warning(
        tmp_path):
    from ari_sofar.emonio_live import EmonioViewerApiSource
    from test_capability_completion_browser import _services_config
    from test_emonio_viewer_api import _ViewerServer

    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_response_service(tmp_path)
    viewer = _ViewerServer(timestamp=datetime.now(timezone.utc) - timedelta(seconds=20))
    try:
        # Seed several fresh independent Emonio samples inside the chart window.
        runtime = service["runtime"]
        runtime.ems_config = _services_config(
            tmp_path, viewer.url, regulation_enabled=False)
        source = EmonioViewerApiSource(
            viewer_url=viewer.url, device_id="emonio-test", max_age_s=300)
        base = datetime.now(timezone.utc) - timedelta(seconds=100)
        expected_values = [102.5, 144.0, 168.5, 191.0]
        for index, p_total in enumerate(expected_values):
            viewer.timestamp = base + timedelta(seconds=index * 18)
            viewer.update_defaults()
            sample = viewer.payloads["/api/v1/devices/emonio-test"]["sample"]
            sample["cycle_id"] = str(4242 + index)
            sample["total"]["p"] = p_total
            sample["phase_a"]["p"] = p_total * 0.25
            sample["phase_b"]["p"] = -p_total * 0.1
            sample["phase_c"]["p"] = p_total * 0.85
            result = source.read(
                now=(viewer.timestamp + timedelta(milliseconds=400)).isoformat())
            assert result["metadata"]["status"] == "available"
            assert runtime.emonio_live_history.record(
                result, recorded_at=viewer.timestamp.isoformat()) is True
        seeded_count = runtime.emonio_live_history.sample_count
        assert seeded_count == len(expected_values)

        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)
            _open_control_workspace(page, service)
            _wait_response(page)
            # Add the independent Emonio P3 active power channel.
            page.locator("#control-response-config > summary").click()
            page.locator("#control-response-source").select_option("emonio")
            page.locator("#control-response-field").select_option("P")
            page.locator('#control-response-phase-total').check()
            page.locator("#control-response-add").click()
            page.locator(
                '#control-response-legend .response-legend-item').filter(
                has_text="Emonio P3 (independent) · power · Total").wait_for(
                timeout=10000)
            page.wait_for_function("""() => {
              const trace = document.querySelector(
                '#control-response-plots .control-chart-series[data-series="emonio|P|total"]');
              const sofar = document.querySelector(
                '#control-response-plots .control-chart-series[data-series="grid_pcc|P|total"]');
              return trace && sofar && (trace.getAttribute('d') || '').trim() &&
                (sofar.getAttribute('d') || '').trim();
            }""", timeout=15000)
            # SOFAR and independent Emonio traces coexist in the same W plot,
            # and the Emonio series is explicitly marked independent in the legend.
            w_plot = page.locator('#control-response-plots .response-plot[data-unit="W"]')
            assert w_plot.locator('.control-chart-series[data-series="emonio|P|total"]').count() == 1
            assert w_plot.locator('.control-chart-series[data-series="grid_pcc|P|total"]').count() == 1
            legend_text = page.locator("#control-response-legend").inner_text()
            assert "Grid PCC" in legend_text and "Emonio P3 (independent)" in legend_text
            assert "4 channels" in w_plot.locator(".response-plot-meta").inner_text()

            # Select an Emonio sample and verify independent provenance is shown.
            emonio_sample = page.locator(
                '#control-response-plots .control-chart-sample[data-series="emonio|P|total"]').first
            emonio_sample.wait_for(state="visible", timeout=10000)
            emonio_sample.click()
            page.locator("#control-response-sample .response-sample-value").wait_for(
                state="visible", timeout=5000)
            page.locator("#control-response-sample .response-sample-details > summary").click()
            sample_text = page.locator("#control-response-sample").inner_text()
            assert "Independent Emonio measurement; not a SOFAR measurement" in sample_text
            assert "mapped_phase" in sample_text
            assert "P3-3.0.79-verified" in sample_text
            assert "Boundary note" in sample_text
            page.locator("#control-response-sample .response-sample-close").click()

            # Stale independent Emonio sample updates status without appending
            # or repeating chart points and surfaces a clear source warning.
            stale = source.read(
                now=(viewer.timestamp + timedelta(seconds=600)).isoformat())
            assert stale["metadata"]["status"] == "stale"
            assert runtime.emonio_live_history.record(
                stale, recorded_at=datetime.now(timezone.utc).isoformat()) is False
            assert runtime.emonio_live_history.sample_count == seeded_count
            # Trigger an immediate chart refresh with a range change.
            page.locator("#control-response-window").select_option("300")
            page.wait_for_function("""() => /Emonio live source stale/.test(
                document.getElementById('control-response-message')?.textContent || '')""",
                timeout=15000)
            status_text = page.locator("#control-response-message").inner_text()
            assert "Emonio live source stale" in status_text
            # Retained chart samples still exist; no fabricated point was added.
            assert page.locator(
                '#control-response-plots .control-chart-sample[data-series="emonio|P|total"]').count() >= len(expected_values)
            assert runtime.emonio_live_history.sample_count == seeded_count
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        try:
            viewer.close()
        except Exception:
            pass
        service["stop"]()
