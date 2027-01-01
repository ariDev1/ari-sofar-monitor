"""Browser acceptance for the v0.7.0 history layers and diagnostic history.

Synthetic, offline fixture: ten 1 Hz electrical cycles, a deliberately missing
interval, and stored diagnostic observations for BMS, internal, system and
device energy counters. No device is contacted.
"""
import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from pathlib import Path

ROOT = Path(__file__).parents[1]


class HistoryTransport:
    def __init__(self, value):
        self.value = value

    def read_holding_registers(self, address, count):
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4
            words[4] = 5000
            words[5] = self.value
            words[8] = self.value               # PCC total active power (0x0488)
            words[9] = 20 + self.value // 100   # PCC total reactive power (0x0489)
            words[13] = 2300
            words[14] = 100
            words[15] = self.value
            words[24] = 2295
            words[25] = 100
            words[26] = 0
        return words

    def disconnect(self):
        pass


def diag_value(block, address, fields):
    return {"block": block, "address": address, "count": len(fields), "kind": "diagnostic",
            "fields": fields}


def field(parameter_id, address, value, unit, raw, scale=1, data_type="U16",
          semantic="documented_unverified"):
    return {"parameter_id": parameter_id, "address": address, "value": value,
            "unit": unit, "raw_words": raw if isinstance(raw, list) else [raw],
            "scale": scale, "data_type": data_type, "semantic_status": semantic}


def add_diagnostic(store, device_id, kind, at, blocks, seconds=1):
    snapshot_id = f"{device_id}-{kind}-{at.timestamp()}"
    store.begin_auxiliary(snapshot_id, device_id, kind, at.isoformat(),
                          "sofar_g3_aux_122_research", "0.5.0-candidate6",
                          "ari-sofar-diagnostics/0.1.0", status="completed")
    for parameter_id, address, count, words, value in blocks:
        block_id = store.add_auxiliary_block(
            snapshot_id, parameter_id,
            BlockResult(parameter_id, address, count, at, at, 1, tuple(words), "success"))
        store.add_auxiliary_value(block_id, value, "diagnostic_block", None,
                                  "documented_unverified", "synthetic",
                                  "ari-sofar-diagnostics/0.1.0")
    store.finish_auxiliary(snapshot_id, at.isoformat(), status="completed")


def build_history_database(path, *, gap=False):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="inverter_history", name="HISTORY SYNTHETIC",
                     catalogue="sofar_hyd_g3", address="SET_LOCALLY", enabled=True)
    store = Store(path)
    now = datetime.now(timezone.utc)
    start = now - timedelta(seconds=80 if gap else 20)
    offsets = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
    if gap:
        offsets = [0, 1, 2, 3, 60, 61, 62, 63]
    for index, offset in enumerate(offsets):
        cycle_id, _, _ = acquire_cycle(device, HistoryTransport(100 + index * 20),
                                       catalogue, store)
        at = start + timedelta(seconds=offset)
        with store.db:
            store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                             (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE measurements SET request_started_at=?,"
                             "response_received_at=? WHERE cycle_id=?",
                             (at.isoformat(), at.isoformat(), cycle_id))
    # BMS: six observations, 60 s apart (SOC rises, current changes sign).
    diagnostic_start = now - timedelta(minutes=10)
    for index in range(6):
        at = diagnostic_start + timedelta(minutes=index)
        add_diagnostic(store, device.id, "diagnostics_bms", at, [
            ("bms_system_mask", 0x9000, 4, [0, 1, 4095, 65535],
             diag_value("bms_system_mask", 0x9000, {})),
            ("bms_realtime", 0x900E, 8, [900 + index, 525, 65386 + index, 22, 90 + index, 100, 0, 0],
             diag_value("bms_realtime", 0x900E, {
                 "bms_realtime_capacity": field("bms_realtime_capacity", 0x900E,
                                                900 + index, "%", 900 + index),
                 "bms_soc": field("bms_soc", 0x9012, 90 + index, "%", 90 + index),
                 "bms_soh": field("bms_soh", 0x9013, 100, "%", 100),
                 "bms_total_voltage": field("bms_total_voltage", 0x900F, 52.5, "V",
                                            525, scale=0.1),
                 "bms_total_current": field("bms_total_current", 0x9010,
                                            -15.0, "A", 65386 + index, scale=0.1,
                                            data_type="I16")})),
        ])
    # Internal diagnostics: five observations, 60 s apart.
    for index in range(5):
        at = diagnostic_start + timedelta(minutes=1 + index, seconds=30)
        add_diagnostic(store, device.id, "diagnostics_internal", at, [
            ("internal_measurement_mask", 0x06C0, 4, [0, 504, 1, 65535],
             diag_value("internal_measurement_mask", 0x06C0, {})),
            ("internal_a", 0x06C4, 8, [1 + index, 0, 65535, 65528, 14, 168, 184, 106],
             diag_value("internal_a", 0x06C4, {
                 "leakage_current": field("leakage_current", 0x06C4, 1 + index, "mA",
                                          1 + index),
                 "bus_balance_current": field("bus_balance_current", 0x06C5, 0.0, "A",
                                              0, scale=0.01, data_type="I16"),
                 "dc_voltage_r": field("dc_voltage_r", 0x06C9, 168 + index, "mV",
                                       168 + index, data_type="I16")})),
        ])
    # System diagnostics: three observations, 5 min apart.
    for index in range(3):
        at = now - timedelta(minutes=14 - index * 5)
        add_diagnostic(store, device.id, "diagnostics_system", at, [
            ("runtime", 0x0426, 6, [956, 25, 64760, 26, 7841, 520 + index],
             diag_value("runtime", 0x0426, {
                 "generation_time_today": field("generation_time_today", 0x0426, 956,
                                                "min", 956),
                 "insulation_resistance": field("insulation_resistance", 0x042B,
                                                520 + index, "kΩ", 520 + index)})),
        ])
    # Device counters: five observations including one non-monotonic reset.
    counter_values = [1.00, 1.02, 1.04, 1.03, 1.05]
    totals = [10.0, 10.02, 10.04, 10.03, 10.05]
    for index, (today, total) in enumerate(zip(counter_values, totals)):
        at = now - timedelta(minutes=9 - index * 2)
        add_diagnostic(store, device.id, "diagnostics_energy", at, [
            ("energy_statistics_mask", 0x0680, 4, [0, 0, 4095, 65535],
             diag_value("energy_statistics_mask", 0x0680, {})),
            ("energy_statistics", 0x0684, 24, [0, int(today * 100), 0, int(total * 10)],
             diag_value("energy_statistics", 0x0684, {
                 "pv_energy_today": field("pv_energy_today", 0x0684, today, "kWh",
                                          [0, int(today * 100)], scale=0.01,
                                          data_type="U32"),
                 "pv_energy_total": field("pv_energy_total", 0x0686, total, "kWh",
                                          [0, int(total * 10)], scale=0.1,
                                          data_type="U32")})),
        ])
    store.close()
    return device, catalogue


@pytest.fixture(params=["contiguous", "gapped"])
def history_service(request, tmp_path):
    database = tmp_path / f"history-{request.param}.sqlite"
    device, catalogue = build_history_database(database, gap=request.param == "gapped")
    app = create_app(Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                              (device,)),
                     {device.id: catalogue}, database, start_workers=False)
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
    yield {"url": f"http://127.0.0.1:{result['port']}/", "device": device,
           "layout": request.param}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def open_history(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").first.wait_for(state="attached", timeout=20000)
    page.locator("#footer-cycle").get_by_text(service["device"].name, exact=False).wait_for(
        timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)


def select_group(page, group):
    page.locator("#history-group").select_option(group)
    page.wait_for_timeout(300)


def select_field(page, field):
    page.locator(f"#history-fields button[data-field={field}]").click()
    page.wait_for_timeout(400)


def test_history_browser_layers_samples_trace_and_derived_trend(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "contiguous":
        pytest.skip("layer geometry is covered by the contiguous fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        # Default: exact samples plus a light step/hold trace.
        assert page.locator("#history-plot circle").count() >= 8
        assert page.locator(".history-signal-trace").count() > 0
        geometry = page.locator(".history-signal-trace").first.get_attribute("d")
        assert " H " in geometry and " V " in geometry, "trace must be step/hold"
        assert page.locator(".history-trend").count() == 0
        assert page.locator("#history-display-mode").inner_text() == "Samples + step trace"
        # Trend is off by default and derived only when enabled.
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(200)
        assert page.locator(".history-trend").count() > 0
        assert page.locator(".history-trend").first.get_attribute("data-method") == "mean"
        assert page.locator(".history-trend").first.get_attribute("data-window") == "15"
        assert "derived" in page.locator("#history-legend").inner_text()
        # Median mode and a different window are reflected, never replacing samples.
        page.locator("#history-trend-method").select_option("median")
        page.locator("#history-trend-window").select_option("30")
        page.wait_for_timeout(200)
        assert page.locator(".history-trend").first.get_attribute("data-method") == "median"
        assert page.locator(".history-trend").first.get_attribute("data-window") == "30"
        assert page.locator("#history-plot circle").count() >= 8
        # Independent layers: samples only, trace only, trend only.
        page.locator("#history-trace").uncheck()
        page.locator("#history-layer-trend").uncheck()
        assert page.locator(".history-signal-trace").count() == 0
        assert page.locator(".history-trend").count() == 0
        assert page.locator("#history-plot circle").count() >= 8
        page.locator("#history-samples").uncheck()
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(200)
        assert page.locator("#history-plot circle").count() == 0
        assert page.locator(".history-signal-trace").count() == 0
        assert page.locator(".history-trend").count() > 0
        assert page.locator("#history-display-mode").inner_text().startswith("Trend")
        assert not errors, errors
        page.close()
        browser.close()


def test_history_browser_gap_breaks_trace_and_trend(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "gapped":
        pytest.skip("gap geometry is covered by the gapped fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        open_history(page, history_service)
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(300)
        # Enabling the trend declutters by disabling the trace once; the
        # operator may re-enable it, and that choice must be respected.
        assert not page.locator("#history-trace").is_checked()
        page.locator("#history-trace").check()
        page.wait_for_timeout(200)
        assert page.locator("#history-trace").is_checked()
        trace = page.locator(".history-signal-trace").first
        assert int(trace.get_attribute("data-segments")) >= 2
        assert page.locator(".history-gap").count() >= 1
        trend = page.locator(".history-trend").first
        assert trend.get_attribute("d").count("M ") >= 2, "trend must break at the gap"
        # No trend point may bridge the 57 s hole: the second segment starts after it.
        assert page.locator("#history-plot circle").count() >= 15
        page.close()
        browser.close()


def test_history_browser_bms_and_internal_diagnostic_history(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        page.locator("#history-window").select_option("1800")
        page.wait_for_timeout(500)
        select_group(page, "bms")
        select_field(page, "SOC")
        page.locator("#history-plot circle[data-evidence-id]").first.wait_for(timeout=10000)
        assert page.locator("#history-plot circle[data-evidence-id]").count() == 6
        assert "BMS state of charge" in page.locator("#chart-title").inner_text()
        page.locator("#history-plot circle[data-evidence-id]").first.click()
        summary = page.locator("#sample-summary").inner_text()
        assert "BMS state of charge" in summary
        assert "Channel: diagnostics_bms" in summary
        page.locator("#sample-evidence > summary").click()
        details = page.locator("#sample-details").inner_text()
        assert "diagnostics_bms" in details and "bms_soc" in details
        assert "original words" in details.lower() and "catalogue" in details.lower()
        # Keyboard navigation keeps selecting exact stored diagnostic evidence.
        before = page.locator("#sample-summary").inner_text()
        page.locator("#history-plot").focus()
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(200)
        assert page.locator("#sample-summary").inner_text() != before
        # Unresolved capacity is shown as raw, never as a percentage.
        select_field(page, "CAP")
        page.wait_for_timeout(300)
        page.locator("#history-plot circle[data-evidence-id]").first.click()
        assert "raw 900" in page.locator("#sample-summary").inner_text()
        assert "raw" in page.locator("#chart-scale").inner_text()
        assert "unit" in page.locator("#sample-summary").inner_text().lower()
        select_group(page, "diag_internal")
        select_field(page, "LEAK")
        page.locator("#history-plot circle[data-evidence-id]").first.wait_for(timeout=10000)
        assert page.locator("#history-plot circle[data-evidence-id]").count() == 5
        assert "Leakage current" in page.locator("#chart-title").inner_text()
        assert not errors, errors
        page.close()
        browser.close()


def test_history_browser_system_and_counter_presentation(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        open_history(page, history_service)
        page.locator("#history-window").select_option("1800")
        page.wait_for_timeout(500)
        select_group(page, "diag_system")
        select_field(page, "INSUL")
        page.locator("#history-plot circle[data-evidence-id]").first.wait_for(timeout=10000)
        assert page.locator("#history-plot circle[data-evidence-id]").count() == 3
        assert "Insulation resistance" in page.locator("#chart-title").inner_text()
        # Counters are staircase series, not oscillating power traces.
        select_group(page, "counters")
        assert page.locator("#history-counter").is_visible()
        assert page.locator("#history-layer-trend").is_disabled()
        select_field(page, "PV_TODAY")
        page.locator("#history-plot circle[data-evidence-id]").first.wait_for(timeout=10000)
        trace = page.locator(".history-signal-trace").first.get_attribute("d")
        assert " H " in trace and " V " in trace
        summary = page.locator("#energy-summary").inner_text()
        assert "Device-reported" in summary
        assert "Unexplained decreases" in summary
        assert "Daily boundaries (UTC basis)" in summary
        assert "Coverage gaps" in summary
        # The non-monotonic observation is disclosed, not smoothed away.
        assert page.locator(".history-reset").count() >= 1
        page.locator("[name=history-counter-mode][value=increment]").check()
        page.wait_for_timeout(300)
        assert "Derived increments" in page.locator("#history-display-mode").inner_text()
        assert page.locator(".history-increment").count() > 0
        assert "derived increment" in page.locator("#chart-title").inner_text()
        page.close()
        browser.close()


def test_history_browser_controls_are_responsive(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        open_history(page, history_service)
        for width, height in ((1366, 900), (1024, 900), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            overflow = page.evaluate("document.documentElement.scrollWidth > "
                                     "document.documentElement.clientWidth + 1")
            assert not overflow, width
            chart_overflow = page.locator(".history-panel").evaluate(
                "element => element.scrollWidth > element.clientWidth + 1")
            assert not chart_overflow, width
            assert page.locator("#history-plot").is_visible()
            assert page.locator("#history-samples").is_visible()
            assert page.locator("#history-trace").is_visible()
        page.close()
        browser.close()


def test_history_browser_degrades_when_diagnostic_history_is_unavailable(history_service):
    """An older running backend without the new route must not break history."""
    import json
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" and "404" not in message.text
                and "Failed to load resource" not in message.text else None)
        page.route("**/diagnostic-history**", lambda route: route.fulfill(
            status=404, content_type="application/json",
            body=json.dumps({"error": "not found"})))
        open_history(page, history_service)
        select_group(page, "bms")
        select_field(page, "SOC")
        page.wait_for_timeout(800)
        assert "Stored diagnostic history unavailable" in page.locator(
            "#history-plot").text_content()
        assert page.locator("#history-plot circle").count() == 0
        assert not errors, errors
        # Electrical history keeps working against the same backend.
        select_group(page, "ac")
        page.wait_for_timeout(800)
        assert page.locator("#history-plot circle").count() > 0
        page.close()
        browser.close()


def test_history_browser_operator_configuration_keeps_energy_integration(history_service):
    """The operator's AC/PCC/P/Total/10-minute view must show integrated energy."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        page.locator("#history-location").select_option("pcc")
        page.locator("#history-window").select_option("600")
        page.locator("#history-plot circle").first.wait_for(timeout=15000)
        page.wait_for_timeout(800)
        assert page.locator("#history-controls").get_attribute(
            "data-measurement-kind") == "instantaneous"
        assert not page.locator("#history-counter").is_visible()
        energy = page.locator("#energy-summary").inner_text()
        for header in ("Series", "E+ (Wh)", "E− (Wh)", "Net (Wh)", "Coverage"):
            assert header in energy, (header, energy)
        assert "Unexplained decreases" not in energy and "Device-reported" not in energy
        assert "First / last stored" not in energy
        assert "Energy over selected time range" in page.locator(
            "#energy-meta .energy-heading strong").inner_text()
        before = energy
        # Enabling the derived trend must not change the energy integration.
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(800)
        after = page.locator("#energy-summary").inner_text()
        assert "Series" in after and "Unexplained decreases" not in after and "Device-reported" not in after
        assert after == before, (before, after)
        # The hidden counter mode must never reinterpret instantaneous samples.
        page.evaluate("""() => document.querySelector(
            '[name=history-counter-mode][value=increment]').click()""")
        page.wait_for_timeout(300)
        guarded = page.locator("#energy-summary").inner_text()
        assert "Unexplained decreases" not in guarded and "Device-reported" not in guarded
        assert "Series" in guarded
        assert not errors, errors
        page.close()
        browser.close()


def test_history_browser_context_controls_follow_measurement_kind(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_history(page, history_service)
        page.locator("#history-window").select_option("1800")
        page.wait_for_timeout(400)
        expectations = [
            ("ac", "P", "instantaneous"),
            ("pv", "P", "instantaneous"),
            ("battery", "P", "instantaneous"),
            ("bms", "SOC", "diagnostic"),
            ("diag_internal", "LEAK", "diagnostic"),
            ("diag_system", "INSUL", "diagnostic"),
            ("counters", "PV_TODAY", "counter"),
            ("internal", None, "state"),
        ]
        for group, field, kind in expectations:
            page.locator("#history-group").select_option(group)
            page.wait_for_timeout(350)
            if field:
                page.locator(f"#history-fields button[data-field={field}]").click()
                page.wait_for_timeout(500)
            assert page.locator("#history-controls").get_attribute(
                "data-measurement-kind") == kind, (group, field)
            counter_visible = page.locator("#history-counter").is_visible()
            trend_visible = page.locator("#history-trend-controls").is_visible()
            assert counter_visible == (kind == "counter"), (group, kind)
            assert trend_visible == (kind not in ("counter", "state")), (group, kind)
            summary = page.locator("#energy-summary").inner_text()
            heading = page.locator("#energy-meta .energy-heading strong").inner_text()
            if kind == "counter":
                assert page.locator("#energy-meta").is_visible()
                assert "Unexplained decreases" in summary and "Device-reported" in summary
                assert "Device-reported counters" in heading
            elif kind == "instantaneous":
                assert "Series" in summary or page.locator("#history-location").is_visible()
                assert "Energy over selected time range" in heading
            else:
                assert "Unexplained decreases" not in summary
        # Repeated counter/instantaneous switching must not leak counter state.
        for _ in range(2):
            page.locator("#history-group").select_option("counters")
            page.wait_for_timeout(300)
            page.locator("#history-group").select_option("ac")
            page.wait_for_timeout(500)
            page.locator("#history-location").select_option("pcc")
            page.wait_for_timeout(600)
            assert page.locator("#history-controls").get_attribute(
                "data-measurement-kind") == "instantaneous"
            assert not page.locator("#history-counter").is_visible()
            energy = page.locator("#energy-summary").inner_text()
            assert "Unexplained decreases" not in energy and "Device-reported" not in energy
        page.close()
        browser.close()


def test_history_browser_trend_hierarchy_and_selected_sample(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_history(page, history_service)
        page.locator("#history-plot circle").last.click()
        page.wait_for_timeout(200)
        selected = page.locator("#history-plot circle[stroke='var(--text)']")
        assert selected.count() == 1
        base = page.locator("#history-plot circle").first
        base_radius = float(base.get_attribute("r"))
        base_opacity = float(base.get_attribute("opacity"))
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(500)
        assert not page.locator("#history-trace").is_checked()
        trend = page.locator(".history-trend").first
        assert trend.get_attribute("data-interpolation") == "monotone"
        if history_service["layout"] == "contiguous":
            # Three or more derived points per run use the bounded cubic curve.
            assert "C " in trend.get_attribute("d")
        assert float(page.locator("#history-plot circle").first.get_attribute("r")) < base_radius
        assert float(page.locator("#history-plot circle").first.get_attribute(
            "opacity")) < base_opacity
        # The pinned point stays prominent while samples fade.
        assert float(selected.get_attribute("r")) >= 5
        assert float(selected.get_attribute("opacity")) == 1.0
        page.locator("#history-trace").check()
        page.wait_for_timeout(200)
        trace = page.locator(".history-signal-trace").first
        assert "is-secondary" in (trace.get_attribute("class") or "")
        # Turning the trend off restores ordinary sample prominence.
        page.locator("#history-layer-trend").uncheck()
        page.wait_for_timeout(300)
        assert float(page.locator("#history-plot circle").first.get_attribute("r")) == base_radius
        assert float(page.locator("#history-plot circle").first.get_attribute(
            "opacity")) == base_opacity
        page.close()
        browser.close()


def test_history_browser_baseline_comparison_is_optional_and_preserves_history(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        assert page.locator(".ac-section #baseline-strip").count() == 0
        assert page.locator(".history-panel #baseline-strip").count() == 1
        details = page.locator("#baseline-strip")
        assert not details.evaluate("e => e.open")
        assert page.locator("#baseline-capture").is_hidden()
        assert page.locator("#baseline-comparison").is_hidden()
        assert page.locator("#baseline-comparison .baseline-card").count() == 0
        assert page.locator("#baseline-clear").is_disabled()
        assert "not captured" in page.locator("#baseline-state").inner_text().lower()
        assert details.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        history_points = page.locator("#history-plot circle").count()
        assert history_points > 0
        page.wait_for_timeout(1100)
        page.locator("#baseline-strip > summary").click()
        assert page.locator("#baseline-capture").inner_text().strip() == "Capture"
        assert page.locator("#baseline-clear").inner_text().strip() == "Clear"
        page.locator("#baseline-capture").click()
        page.locator("#baseline-comparison .baseline-card").first.wait_for(
            state="visible", timeout=5000)
        assert page.locator("#baseline-comparison .baseline-card").count() == 14
        assert page.locator("#baseline-capture").inner_text().strip() == "Recapture"
        assert details.get_attribute("data-active") == "true"
        assert "active" in page.locator("#baseline-state").inner_text().lower()
        page.locator("#baseline-capture").click()
        assert page.locator("#baseline-comparison .baseline-card").count() == 14
        assert page.locator("#history-plot circle").count() > 0
        page.locator("#baseline-clear").click()
        assert page.locator("#baseline-comparison").is_hidden()
        assert page.locator("#baseline-comparison .baseline-card").count() == 0
        assert page.locator("#baseline-capture").inner_text().strip() == "Capture"
        assert page.locator("#baseline-clear").is_disabled()
        assert details.get_attribute("data-active") == "false"
        assert "not captured" in page.locator("#baseline-state").inner_text().lower()
        assert page.locator("#history-plot circle").count() > 0
        page.locator("#baseline-strip > summary").click()
        assert details.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        assert not errors, errors
        page.close()
        browser.close()


def test_history_browser_controls_are_compact_at_operator_viewport(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_history(page, history_service)
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(400)
        metrics = page.evaluate("""() => {
          const controls = document.querySelector('#history-controls').getBoundingClientRect();
          const chart = document.querySelector('#history-plot').getBoundingClientRect();
          const panel = document.querySelector('.history-panel');
          return {controls: controls.height, chart: chart.height,
            panelOverflow: panel.scrollHeight > panel.clientHeight + 1,
            pageOverflow: document.documentElement.scrollWidth >
              document.documentElement.clientWidth + 1};
        }""")
        assert metrics["controls"] <= 92, metrics
        assert metrics["chart"] >= 260, metrics
        assert not metrics["panelOverflow"] and not metrics["pageOverflow"], metrics
        for width, height in ((1366, 900), (1024, 900), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(300)
            assert page.evaluate("document.documentElement.scrollWidth > "
                                 "document.documentElement.clientWidth + 1") is False, width
            assert page.locator("#history-plot").is_visible()
            assert page.locator("#history-samples").is_visible()
        page.screenshot(path="/tmp/opencode/v071-history-compact-1665.png", full_page=True)
        page.close()
        browser.close()


def test_history_counter_summary_renders_backend_interpretation(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        open_history(page, history_service)
        page.locator("#history-window").select_option("1800")
        select_group(page, "counters")
        select_field(page, "PV_TODAY")
        page.locator("#history-plot circle[data-evidence-id]").first.wait_for(timeout=10000)

        def backend_interpretation(route):
            response = route.fetch()
            body = response.json()
            interpretation = body["counter_interpretation"]
            entries = interpretation["intervals"]
            if len(entries) >= 3:
                entries[0]["state"] = "daily_reset_boundary"
                entries[0]["value"] = None
                entries[0]["label"] = "Daily boundary (UTC basis)"
                entries[1]["state"] = "daily_reset_boundary"
                entries[1]["value"] = None
                entries[1]["label"] = "Daily boundary (UTC basis)"
                entries[2]["state"] = "gap"
                entries[2]["value"] = None
                entries[2]["label"] = "Missing observations across interval"
                interpretation["intervals"] = entries[:3]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        page.route("**/diagnostic-history**", backend_interpretation)
        page.evaluate("""() => {
          import('/static/js/history.js').then(h => h.refreshHistory(true));
        }""")
        page.wait_for_timeout(600)
        cells = page.locator("#energy-summary tr").nth(1).locator("td").all_inner_texts()
        # Counter, first/last, net change, daily boundaries, unexplained
        # decreases, coverage gaps, note.
        assert cells[3] == "2", cells
        assert cells[4] == "0", cells
        assert cells[5] == "1", cells
        assert page.locator(".history-daily-boundary").count() >= 1
        page.close()
        browser.close()


def test_history_browser_reconciles_visibility_on_measurement_change(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "contiguous":
        pytest.skip("visibility state is covered by the contiguous fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        # Confirmed defect: hiding Total in P(t) must not make f(t) empty.
        page.locator("#history-phases label[data-series=total] input").uncheck()
        select_field(page, "f")
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        assert page.locator("#history-phases label[data-series=total] input").is_checked()
        assert page.locator("#history-plot circle").count() > 0
        assert "No stored samples" not in page.locator("#history-plot").text_content()
        # Intentional hidden selections applicable to the next field are kept.
        select_field(page, "P")
        page.locator("#history-phases label[data-series=l2] input").uncheck()
        select_field(page, "U")
        page.wait_for_timeout(300)
        checks = page.evaluate("""() => Object.fromEntries(
          [...document.querySelectorAll('#history-phases label[data-series]')]
            .map(label => [label.dataset.series, label.querySelector('input').checked]))""")
        assert checks["l2"] is False
        assert checks["l1"] and checks["l3"]
        assert page.locator("#history-plot circle").count() > 0
        # Deliberately hiding every applicable series is explicit, not "no data".
        page.locator("#history-phases label[data-series=l1] input").uncheck()
        page.locator("#history-phases label[data-series=l3] input").uncheck()
        page.wait_for_timeout(100)
        hidden_text = page.locator("#history-plot").text_content()
        assert "All applicable series are hidden" in hidden_text
        assert "No stored samples" not in hidden_text
        # A measurement change cannot leave all applicable series hidden.
        select_field(page, "f")
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        assert page.locator("#history-phases label[data-series=total] input").is_checked()
        # Unsupported location/field combination stays disabled with an explanation.
        page.locator("#history-location").select_option("pcc")
        page.wait_for_timeout(200)
        frequency = page.locator("#history-fields button[data-field=f]")
        assert frequency.is_disabled()
        assert "no separate PCC frequency channel" in (frequency.get_attribute("title") or "")
        assert not errors, errors
        page.close()
        browser.close()


def test_history_browser_distinguishes_unavailable_and_communication_errors(history_service):
    import urllib.parse
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "contiguous":
        pytest.skip("transport states are covered by the contiguous fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        mode = {"value": "unavailable"}
        device_id = history_service["device"].id

        def series_route(route):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
            channel = query.get("channel", [""])[0]
            if mode["value"] == "unavailable":
                payload = {
                    "device_id": device_id, "channel": channel,
                    "samples": [], "has_more": False, "limit": 1200,
                    "oldest_id": None, "newest_id": None,
                    "history_unavailable": {
                        "category": "channel_not_recorded",
                        "reason": "channel_not_recorded_by_local_history",
                        "message": "This channel is not recorded by the shared "
                                   "local-acquisition history store",
                    },
                    "failures": {"markers": [], "truncated": False},
                }
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(payload))
            elif mode["value"] == "communication_error":
                route.fulfill(
                    status=503, content_type="application/json",
                    body=json.dumps({
                        "device_id": device_id, "channel": channel,
                        "error_category": "snapshot_unavailable",
                        "error": "snapshot request failed: synthetic offline",
                        "samples": [],
                    }))
            else:
                route.fulfill(
                    status=200, content_type="application/json",
                    body=json.dumps({
                        "device_id": device_id, "channel": channel,
                        "samples": [], "has_more": False, "limit": 1200,
                        "oldest_id": None, "newest_id": None,
                        "failures": {"markers": [], "truncated": False},
                    }))

        page.route("**/history/series*", series_route)
        select_field(page, "U")
        page.wait_for_timeout(500)
        unavailable = page.locator("#history-plot").text_content()
        assert "History unavailable" in unavailable
        assert "not recorded by the shared local-acquisition history store" in unavailable
        assert page.locator("#history-fields button[data-field=U]").is_enabled()
        mode["value"] = "communication_error"
        select_field(page, "I")
        page.wait_for_timeout(500)
        communication = page.locator("#history-plot").text_content()
        assert "History communication error" in communication
        assert "synthetic offline" in communication
        assert page.locator("#history-fields button[data-field=I]").is_enabled()
        mode["value"] = "empty"
        select_field(page, "P")
        page.wait_for_timeout(500)
        empty = page.locator("#history-plot").text_content()
        assert "No stored samples in selected time range" in empty
        assert "History unavailable" not in empty
        assert "communication error" not in empty.lower()
        assert not errors, errors
        page.close()
        browser.close()


def test_history_browser_persistent_unavailable_is_explicit(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "contiguous":
        pytest.skip("persistent availability is covered by the contiguous fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history(page, history_service)
        page.locator("#history-group").select_option("omarchy")
        page.wait_for_timeout(700)
        message = page.locator("#history-plot").text_content()
        assert "Persistent Omarchy history unavailable" in message
        assert "No stored samples" not in message
        assert not errors, errors
        page.close()
        browser.close()
