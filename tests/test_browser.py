"""Optional real-browser integrity checks; no device access or Node build required."""
import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.measurements import BlockResult
from ari_sofar.revision import repository_revision
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from nav_helpers import open_drawer

ROOT = Path(__file__).parents[1]


@pytest.fixture
def browser_service(tmp_path):
    cat = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    first = replace(base, id="synthetic_a", name="SYNTHETIC A", address="SET_LOCALLY",
                    firmware="SYNTHETIC_LONG_FIRMWARE_VERSION")
    second = replace(base, id="synthetic_b", name="SYNTHETIC B", address="SET_LOCALLY")
    database = tmp_path / "synthetic-browser.sqlite"
    class Transport:
        def __init__(self, value):
            self.value = value
        def read_holding_registers(self, address, count):
            words = [0] * count
            if address == 0x0480:
                words[:4] = [0xffff] * 4  # Synthetic declared support.
                words[5] = self.value
                words[15] = self.value
            return words
    store = Store(database)
    for device, raw in ((first, 65534), (first, 65534), (second, 2)):
        acquire_cycle(device, Transport(raw), cat, store)
    base_time = datetime.now(timezone.utc)
    for index, raw in enumerate((75, 76), start=1):
        when = base_time + timedelta(minutes=index)
        snapshot_id = f"synthetic-counter-{index}"
        store.begin_auxiliary(snapshot_id, first.id, "counters", when.isoformat(),
                              "candidate", "0.3.0", "synthetic-decoder")
        block_id = store.add_auxiliary_block(
            snapshot_id, "battery_charge_daily",
            BlockResult("battery_charge_daily", 0x0694, 2, when, when, 1,
                        (0, raw), "success"))
        store.add_auxiliary_value(
            block_id, float(Decimal(raw) * Decimal("0.01")), "kWh", None,
            "documented_unverified", "synthetic shared definition",
            "synthetic-decoder")
        if index == 2:
            serial_words = (0x5359, 0x4E54, 0x4845, 0x5449, 0x434F, 0x4E4C, 0x5931)
            serial_id = store.add_auxiliary_block(
                snapshot_id, "inverter_serial_14",
                BlockResult("inverter_serial_14", 0x0445, 7, when, when, 1,
                            serial_words, "success"))
            store.add_auxiliary_value(
                serial_id, "SYNTHETICONLY1", "identifier", None,
                "documented_unverified", "synthetic serial definition",
                "synthetic-decoder")
        store.finish_auxiliary(snapshot_id, when.isoformat())
    # Synthetic extended-diagnostics snapshots; no physical device access.
    diagnostic_time = base_time + timedelta(minutes=3)
    fault_snapshot = "synthetic-diagnostics-fault"
    store.begin_auxiliary(fault_snapshot, first.id, "diagnostics_fault_status",
                          diagnostic_time.isoformat(), "candidate6", "0.5.0-candidate6",
                          "synthetic-diagnostics")
    fault_words = [1] + [0] * 17
    fault_words[2] = 1 << 12  # Fault45 CTDisconnect
    fault_words[6] = 1 << 8  # Fault105 MeterCommFault
    fault_block = store.add_auxiliary_block(
        fault_snapshot, "fault_words_1_18",
        BlockResult("fault_words_1_18", 0x0405, 18, diagnostic_time,
                    diagnostic_time, 1, tuple(fault_words), "success"))
    store.add_auxiliary_value(
        fault_block, {
            "block": "fault_words_1_18", "address": 0x0405, "count": 18,
            "kind": "fault", "fields": {}, "fault_map_version": "synthetic",
            "faults": {
                "active": [
                    {"fault_number": 1, "name": "GridOVP",
                     "description": "Grid over-voltage", "address": 0x0405,
                     "bit": 0, "interpreted": True},
                    {"fault_number": 45, "name": "CTDisconnect",
                     "description": "CT error", "address": 0x0407,
                     "bit": 12, "interpreted": True},
                    {"fault_number": 105, "name": "MeterCommFault",
                     "description": "Meter communication error", "address": 0x040B,
                     "bit": 8, "interpreted": True}],
                "unknown_active": [],
            },
        }, "diagnostic_block", "extended_diagnostics/fault",
        "documented_unverified", "synthetic fault map", "synthetic-diagnostics")
    store.finish_auxiliary(fault_snapshot, diagnostic_time.isoformat())
    energy_snapshot = "synthetic-diagnostics-energy"
    store.begin_auxiliary(energy_snapshot, first.id, "diagnostics_energy",
                          diagnostic_time.isoformat(), "candidate6", "0.5.0-candidate6",
                          "synthetic-diagnostics")
    energy_block = store.add_auxiliary_block(
        energy_snapshot, "energy_statistics",
        BlockResult("energy_statistics", 0x0684, 24, diagnostic_time,
                    diagnostic_time, 1, tuple([0] * 24), "success"))
    store.add_auxiliary_value(
        energy_block, {
            "block": "energy_statistics", "address": 0x0684, "count": 24,
            "kind": "energy", "faults": None,
            "fields": {
                "pv_energy_today": {
                    "parameter_id": "pv_energy_today", "address": 0x0684,
                    "value": 1.23, "unit": "kWh", "raw_words": [0, 123],
                    "word_offset": 0, "semantic_status": "documented_unverified"},
                "pv_energy_total": {
                    "parameter_id": "pv_energy_total", "address": 0x0686,
                    "value": 4.5, "unit": "kWh", "raw_words": [0, 45],
                    "word_offset": 2, "semantic_status": "documented_unverified"},
            },
        }, "diagnostic_block", "extended_diagnostics/energy",
        "documented_unverified", "synthetic energy map", "synthetic-diagnostics")
    store.finish_auxiliary(energy_snapshot, diagnostic_time.isoformat())
    store.close()
    app = create_app(Settings(str(database), "", (first, second)),
                     {first.id: cat, second.id: cat}, database, start_workers=False)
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
            result.update(runner=runner, port=site._server.sockets[0].getsockname()[1])
        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    yield f"http://127.0.0.1:{result['port']}/"
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_dc_meter_bars_and_trend_toggle(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(browser_service)
        page.locator("#history-plot circle").first.wait_for(timeout=8000)
        assert page.locator("#pv-measurements .measurement-row.metered").count() == 7
        assert page.locator("#battery-measurements .measurement-row.metered").count() == 3
        assert page.locator("#battery-measurements [data-channel=battery1_current]"
                            "[data-meter=signed]").count() == 1
        assert page.locator("#battery-measurements [data-channel=battery1_power]"
                            "[data-meter=signed]").count() == 1
        assert page.locator("#pv-measurements [data-channel=calculated]"
                            "[data-meter=unsigned]").count() == 1
        # Samples are always authoritative; the step trace is a display layer.
        assert page.locator("#history-plot circle").count() == 8
        assert page.locator(".history-signal-trace").count() > 0
        assert page.locator("#history-display-mode").inner_text() ==             "Samples + step trace"
        page.locator("#history-trace").uncheck()
        page.wait_for_timeout(100)
        assert page.locator(".history-signal-trace").count() == 0
        assert page.locator("#history-plot circle").count() == 8
        assert page.locator("#history-display-mode").inner_text() == "Samples"
        page.locator("#history-trace").check()
        page.locator("#history-samples").uncheck()
        assert page.locator("#history-plot circle").count() == 0
        assert page.locator("#history-display-mode").inner_text() == "Step trace"
        page.locator("#history-samples").check()
        page.locator("#history-trace").check()
        assert page.locator("#history-display-mode").inner_text() ==             "Samples + step trace"
        page.screenshot(path="/tmp/opencode/v070-history-layers-synthetic.png",
                        full_page=True)
        browser.close()


def test_browser_extended_diagnostics_and_device_energy(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.goto(browser_service)
        page.locator("#history-plot circle").first.wait_for(timeout=8000)
        page.locator('button[data-open="device"]').click()
        page.locator("button[data-device-tab=diagnostics]").click()
        page.get_by_text("CTDisconnect", exact=False).first.wait_for(timeout=5000)
        page.get_by_text("MeterCommFault", exact=False).first.wait_for(timeout=5000)
        page.locator("[data-drawer=device] [data-close]").click()
        open_drawer(page, "energy-counters")
        page.get_by_text("Device-reported energy statistics", exact=False).first.wait_for(
            timeout=5000)
        # Level A summary: engineering label and value are visible by default.
        page.get_by_text("PV energy today", exact=False).first.wait_for(timeout=5000)
        page.get_by_text("1.23", exact=False).first.wait_for(timeout=5000)
        # Level B technical evidence stays available and is expanded on demand.
        technical = page.locator("#energy-counters-body details.diagnostic-technical").first
        technical.locator("summary").first.click()
        page.get_by_text("pv_energy_today", exact=False).first.wait_for(timeout=5000)
        browser.close()


def test_browser_signed_samples_drawers_device_isolation_and_pause(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        layout = page.evaluate("""() => {
          const panel = document.querySelector('.quadrant-panel');
          const plot = document.querySelector('#pq-plot').getBoundingClientRect();
          const readout = document.querySelector('#pq-calculations').getBoundingClientRect();
          const older = document.querySelector('#history-older').getBoundingClientRect();
          const nav = document.querySelector('.history-navigation').getBoundingClientRect();
          return {
            overflow: panel.scrollHeight - panel.clientHeight,
            plotHeight: plot.height,
            readoutBelowPlot: readout.top >= plot.bottom - 1,
            readoutInsidePanel: readout.bottom <= panel.getBoundingClientRect().bottom + 1,
            olderInNav: older.top >= nav.top && older.bottom <= nav.bottom + 1
          };
        }""")
        assert layout["overflow"] <= 1, layout
        assert layout["plotHeight"] >= 260, layout
        assert layout["readoutBelowPlot"] and layout["readoutInsidePanel"], layout
        assert layout["olderInNav"], layout
        assert page.locator("td[data-channel=inverter_active_power_l1] strong").inner_text() == "-20"
        page.locator("#history-plot circle[data-measurement-id]").nth(7).wait_for()
        assert page.locator("#history-plot circle[data-measurement-id]").count() == 8
        assert {page.locator("#history-plot circle[data-series]").nth(i).get_attribute("data-series")
                for i in range(8)} == {
            "inverter_active_power_l1", "inverter_active_power_l2",
            "inverter_active_power_l3", "inverter_active_power_total"}
        page.locator("#history-pause").click()
        page.locator("#history-plot circle[data-measurement-id]").last.click()
        page.locator("#sample-evidence > summary").click()
        page.locator("#sample-details").get_by_text("[65534]").wait_for()
        selected_before = page.locator("#sample-details").inner_text()
        page.locator("#history-plot").focus()
        page.keyboard.press("ArrowLeft")
        page.wait_for_function(
            "(previous) => document.querySelector('#sample-details').innerText !== previous",
            arg=selected_before)
        assert page.locator("#sample-details").inner_text() != selected_before
        assert "provisional" in selected_before
        open_drawer(page, "raw")
        page.locator("[data-drawer=raw] .raw-table").first.wait_for()
        assert page.locator("[data-drawer=raw] .raw-table").first.get_by_text("Unmapped").count() > 0
        page.keyboard.press("Escape")
        assert page.locator("#history-pause").inner_text() == "Resume chart"
        page.locator("#device-select").select_option("synthetic_b")
        page.locator("td[data-channel=inverter_active_power_l1] strong").get_by_text("+20").wait_for()
        assert "SYNTHETIC B" in page.locator("#footer-cycle").inner_text()
        assert not errors
        page.close()
        browser.close()


def test_browser_multiple_tabs_do_not_start_workers(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        pages = [browser.new_page() for _ in range(2)]
        for page in pages:
            page.goto(browser_service)
            page.locator("#stream-state").get_by_text("Connected").wait_for()
            assert page.locator("#acquisition-state").inner_text() == "Not running"
        for page in pages:
            page.close()
        browser.close()


def test_browser_auxiliary_drawers_remain_read_only_without_snapshots(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(browser_service)
        page.locator("[data-open=settings]").click()
        page.locator("#settings-body").get_by_text("Stored snapshot status · no device request").wait_for()
        page.locator("#settings-compare").click()
        page.locator("[data-drawer=settings] .comparison-table").wait_for()
        page.locator("#settings-filter").select_option("different")
        page.locator("#settings-filter").select_option("internal")
        page.locator("[data-drawer=settings] .comparison-table").get_by_text(
            "dc_bus_voltage", exact=False).first.wait_for(timeout=10000)
        page.locator("#settings-refresh").click()
        assert "SYNTHETICONLY1" not in page.locator("#settings-body").inner_text()
        assert page.locator("#acquisition-state").inner_text() == "Not running"
        page.locator("[data-drawer=settings] [data-close]").click()
        open_drawer(page, "energy-counters")
        page.locator("#energy-counters-body").get_by_text("Stored snapshot status · no device request").wait_for()
        page.locator("#energy-refresh").click()
        increment = page.locator("#energy-counters-body .aux-increment").first
        increment.get_by_text("Counter interval").wait_for()
        text = increment.inner_text()
        assert "0.01" in text
        assert "observed_increment_semantics_unverified" in text
        assert page.locator("#acquisition-state").inner_text() == "Not running"
        page.locator("[data-drawer=energy-counters] [data-close]").click()
        page.locator("[data-open=device]").click()
        page.locator("button[data-device-tab=identity]").click()
        page.locator("#device-body").get_by_text("Serial number withheld").wait_for()
        assert "SYNTHETICONLY1" not in page.locator("#device-body").inner_text()
        assert not errors
        page.close()
        browser.close()


def test_browser_scientific_controls_formatting_and_stable_selection(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        note = page.locator("#pq-legend .plot-note")
        note.wait_for()
        assert "Reported P / Q" in note.inner_text()
        assert "raw words: [0]" in note.get_attribute("title")
        assert page.locator("td[data-channel=ac_voltage_l1] strong").inner_text() == "0.0"
        assert "positive" not in (page.locator(
            "td[data-channel=ac_voltage_l1] strong").get_attribute("class") or "")
        page.locator("#history-phases label[data-series=l2] input").uncheck()
        assert page.locator("#history-plot circle[data-series=inverter_active_power_l2]").count() == 0
        assert page.locator("#history-plot circle[data-series=inverter_active_power_total]").count() == 2
        page.locator("#history-phases label[data-series=l2] input").check()
        page.locator("#history-plot circle[data-series=inverter_active_power_total]").last.click()
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        identity = page.locator("#sample-details").inner_text()
        page.evaluate("() => import('/static/js/history.js').then(m => m.refreshHistory())")
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-older").click()
        page.locator("#history-count").get_by_text("0", exact=True).wait_for(timeout=5000)
        assert page.locator("#inspector-state").inner_text() == "Selected · outside time range", (
            page.evaluate("""async () => {
              const {state} = await import('/static/js/history.js');
              return {pinned: state.pinned, selected: state.selected?.response_received_at,
                count: state.samples.length, inspector: document.querySelector('#inspector-state').textContent};
            }"""), errors)
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-live").click()
        page.locator("#history-plot circle[data-series=inverter_active_power_total]").first.wait_for()
        page.locator("#history-min").fill("5")
        page.locator("#history-max").fill("10")
        page.locator("#history-max").dispatch_event("change")
        assert page.locator("#history-plot circle[data-outside-range=true]").count() > 0
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-min").fill("")
        page.locator("#history-max").fill("")
        page.locator("#history-max").dispatch_event("change")
        page.locator("#history-location").select_option("pcc")
        # Experimental PCC voltage history is available as a calculated
        # estimate channel (withheld unless stored state applicability exists).
        assert page.locator("#history-fields button[data-field=U]").is_enabled()
        page.locator("#history-plot circle[data-series=pcc_active_power_total]").first.wait_for()
        page.locator("#history-group").select_option("pv")
        page.locator("#history-plot circle[data-series=pv1_power]").first.wait_for()
        assert page.locator("#history-plot circle[data-series=pv2_power]").count() == 2
        page.locator("#history-group").select_option("battery")
        page.locator("#history-plot circle[data-series=battery1_power]").first.wait_for()
        # Battery is a single DC domain: no phase selectors or AC location control.
        assert page.locator("#history-location").is_disabled()
        assert page.locator("#history-phases label").count() == 1
        assert page.locator("#history-phases label").inner_text().strip() == "Battery"
        page.locator("#history-plot circle[data-series=battery1_power]").last.click(force=True)
        page.locator("#sample-summary").get_by_text("Battery", exact=False).first.wait_for()
        assert "TOTAL" not in page.locator("#sample-summary").inner_text()
        # Already live with no pinned sample: Return to live is intentionally
        # disabled rather than performing a redundant reset.
        assert page.locator("#history-live").is_disabled()
        page.locator("#history-mode").get_by_text("Live").wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-mode").get_by_text("Paused").wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-mode").get_by_text("Live").wait_for()
        assert not errors
        page.close()
        browser.close()


def test_browser_version_comes_from_the_running_backend(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        version = page.evaluate(
            "async () => (await (await fetch('/api/v1/version')).json()).version")
        page.locator("#app-version").get_by_text(f"v{version}", exact=True).wait_for()
        assert page.locator("#app-version").get_attribute("title") is None
        assert "v0.3.8" not in page.content()
        browser.close()


def test_browser_header_shows_running_deployment_revision(
        browser_service, tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    head = repository_revision(ROOT)["local_repository_revision"]
    revision = "0123456789abcdef0123456789abcdef01234567"
    if revision == head:
        revision = "fedcba9876543210fedcba9876543210fedcba98"
    assert revision != head and len(revision) == 40
    manifest = tmp_path / "release.json"
    manifest.write_text(json.dumps({
        "contract": "ari_sofar_deployment_v1",
        "deployment_id": "synthetic-header-deployment",
        "version": "0.0.0-synthetic",
        "revision": revision,
        "branch": "synthetic-branch",
        "dirty": False,
        "schema_version": 9,
        "source_root": str(ROOT),
    }))
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        external_requests = []

        def track(request):
            if (request.url.startswith(("http://", "https://")) and
                    not request.url.startswith(browser_service)):
                external_requests.append(request.url)

        page.on("request", track)
        monkeypatch.delenv("ARI_SOFAR_DEPLOYMENT_MANIFEST", raising=False)
        page.goto(browser_service)
        version = page.evaluate(
            "async () => (await (await fetch('/api/v1/version')).json()).version")
        page.locator("#app-version").get_by_text(f"v{version}", exact=True).wait_for()
        unmanaged = page.evaluate(
            "async () => (await (await fetch('/api/v1/application')).json())")
        assert unmanaged["running_revision"] is None
        assert page.locator("#app-version").get_attribute("title") is None

        def layout_metrics():
            return page.evaluate("""() => {
              const identity = document.querySelector('.identity');
              const eyebrow = identity.querySelector('.eyebrow');
              const version = document.querySelector('#app-version');
              const bar = document.querySelector('.status-bar');
              const eyebrowRect = eyebrow.getBoundingClientRect();
              const versionRect = version.getBoundingClientRect();
              return {
                identityChildren: identity.children.length,
                versionInEyebrow: eyebrow.contains(version),
                eyebrowHeight: eyebrowRect.height,
                versionHeight: versionRect.height,
                versionOnEyebrowLine: Math.abs(versionRect.top - eyebrowRect.top) <= 2,
                identityHeight: identity.getBoundingClientRect().height,
                statusBarHeight: bar.getBoundingClientRect().height,
                horizontalOverflow: document.documentElement.scrollWidth >
                  document.documentElement.clientWidth + 1,
              };
            }""")

        baseline = layout_metrics()
        monkeypatch.setenv("ARI_SOFAR_DEPLOYMENT_MANIFEST", str(manifest))
        page.goto(browser_service)
        expected = f"v{version} · {revision[:7]}"
        page.locator("#app-version").get_by_text(expected, exact=True).wait_for()
        assert page.locator("#app-version").get_attribute("title") == revision
        payload = page.evaluate(
            "async () => (await (await fetch('/api/v1/application')).json())")
        assert payload["running_revision"] == revision
        assert payload["local_repository_revision"] == head
        managed = layout_metrics()
        assert managed["identityChildren"] == 2
        assert managed["versionInEyebrow"] and managed["versionOnEyebrowLine"]
        assert managed["eyebrowHeight"] <= baseline["eyebrowHeight"] + 1
        assert managed["versionHeight"] <= baseline["versionHeight"] + 1
        assert managed["identityHeight"] <= baseline["identityHeight"] + 1
        assert managed["statusBarHeight"] <= baseline["statusBarHeight"] + 1
        assert not managed["horizontalOverflow"]
        assert not external_requests
        browser.close()


def test_browser_battery_information_presents_extended_discovery(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        text = page.evaluate("""async () => {
          const {renderBatteryInfo} = await import('/static/js/measurements.js');
          const at = '2026-12-12T14:26:00+00:00';
          const value = (item, unit, register) => ({value: item, unit, observed_at: at,
            register, raw_words: [1], snapshot_id: 'snap', catalogue_id: 'c',
            catalogue_version: 'v', decoder_version: 'd',
            validation_status: 'documented_unverified'});
          const target = document.querySelector('.battery-info');
          renderBatteryInfo(target, {
            discovery: {values: {
              bms_manufacturer: value('BTS 5K', 'text', 0x9007),
              bms_version: value(10033, 'raw', 0x900B),
              bms_cell_type: value(0, 'raw', 0x900C),
              bms_pack_layout: value(513, 'raw', 0x900D),
              bms_alarms: value(268435456, 'bitmask', 0x9016),
              bms_online_groups: value(3, 'bitmask', 0x9022),
              battery_configured_capacity_ah: value(200, 'Ah', 0x104F),
              battery_rated_voltage: value(450, 'V', 0x1050),
              battery_cycle_count: value(0, 'cycle', 0x060A),
            }},
            battery_capacity_inferred: {nominal_kwh: 10.24,
              method: 'calculated_from_module_profile', derivation: '2 × 5.12 kWh',
              limitations: 'nominal, not usable', sources: ['datasheet'],
              freshness: {state: 'current'},
              configuration_candidate: {state: 'unresolved_not_used',
                capacity_ah: 200, rated_voltage_v: 450}},
            battery_pack: {state: 'identified', snapshot_id: 'snap',
              snapshot_completed_at: at, note: 'one served pack',
              served_pack: {group_number: 1, pack_number: 1, raw: 0},
              values: {bms_pack_full_ah: value(103.8, 'Ah', 0x9073)}},
            bms_status: {
              firmware: {firmware: 'V010033', raw_version_code: 10033,
                thresholds: {activation_threshold_c: 5.0,
                  release_threshold_c: 10.9}},
              low_temperature_charging: {flag_set: true,
                operator_message: 'Battery low-temperature charging indication'},
              operator_message: 'Battery low-temperature charging indication',
              temperature: {battery_temperature_c: 5.0,
                battery_temperature_observed_at: at},
              dynamic_current_limits: {charge_limit_a: 2.66,
                discharge_limit_a: 13.33, observed_at: at},
              configured_limits_context: {
                configured_charge_limit_a: {value_a: 35.0},
                configured_discharge_limit_a: {value_a: 14.0}},
              equivalent_power: {battery_voltage_v: 406.50000000000006,
                charge: {current_limit_a: 2.66, raw_product_w: 1081.29,
                  conservative_power_limit_w: 973.16},
                discharge: {current_limit_a: 13.33,
                  raw_product_w: 5419.0,
                  conservative_power_limit_w: 4877.1}},
            }});
          return target.textContent;
        }""")
        assert "Battery identificationBTS 5K" in text
        assert "Groups online1, 2 (0x0003)" in text
        assert "BMS version codeV010033 (code 10033, inferred mapping)" in text
        assert "Battery low-temperature charging indication" in text
        assert "Dynamic charge current limit2.66 A" in text
        assert "Dynamic discharge current limit13.33 A" in text
        assert "Equivalent charge power1081.3 W" in text
        assert "measured 406.5 V" in text
        assert "Configured battery limits (context)35 A / 14 A" in text
        assert "Configured battery capacity200 Ah · 450 V rated · unresolved" in text
        assert "Served battery pack" in text and "Group 1 · pack 1 (0x0000)" in text
        assert "Pack full-charge capacity" in text
        assert "406.50000000000006" not in text
        assert "BMS manufacturer" not in text
        assert "raw" not in text.lower()
        # Battery information is a compact multi-column grid; lengthy
        # capacity/validation explanation is collapsed on demand.
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.locator(".battery-details").evaluate("e => { e.open = true; }")
        page.wait_for_timeout(120)
        columns = page.locator(".battery-info").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length")
        assert columns >= 2, columns
        note = page.locator(".battery-capacity-note")
        assert note.evaluate("e => e.tagName === 'DETAILS' && !e.open")
        browser.close()


def test_browser_engineering_formatting_preserves_source_number(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        values = page.evaluate("""async () => {
          const m = await import('/static/js/formatting.js');
          return [
            m.formatValue(219.6, 'ac_voltage_l1', 'V'),
            m.formatValue(-1430, 'inverter_active_power_l1', 'W'),
            m.formatValue(1720, 'inverter_active_power_l2', 'W'),
            m.formatValue(0, 'inverter_active_power_l2', 'W'),
            m.formatValue(null, 'inverter_active_power_l2', 'W'),
            m.formatValue(1464.71234, 'inverter_apparent_power_l1', 'VA'),
            m.formatValue(-1.234567, 'inverter_calculated_pf_l1', '1'),
            m.formatValue(50.01234, 'ac_frequency', 'Hz'),
            m.signClass(219.6, 'ac_voltage_l1', 'V'),
            m.signClass(-1430, 'inverter_active_power_l1', 'W')
          ];
        }""")
        assert values == ["219.6", "-1430", "+1720", "0", "—",
                          "1464.7", "-1.235", "50.01", "", "negative"]
        page.close()
        browser.close()


def test_browser_energy_units_and_independent_series(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 900})
        page.goto(browser_service)
        page.locator("#energy-summary .energy-table").wait_for()
        rows = page.locator("#energy-summary .energy-table tr")
        assert rows.count() == 5
        assert rows.last.locator(".energy-phase").inner_text() == "Total"
        assert rows.last.locator(".energy-phase").get_attribute("title").startswith(
            "inverter_active_power_total")
        assert page.locator("#energy-summary .energy-table th").nth(1).inner_text().endswith("(mWh)")
        assert "individual stored points" in (page.locator("#history-count").get_attribute("title") or "")
        units = page.evaluate("""async () => {
          const {energyDisplayUnit} = await import('/static/js/history.js');
          return [0, 0.0000002, 0.0005528, 2, 2000].map(value =>
            energyDisplayUnit([{energy: {status: 'calculated',
              positive_kwh: value, negative_kwh: -value, net_kwh: 0}}]).unit);
        }""")
        assert units == ["Wh", "mWh", "Wh", "kWh", "MWh"]
        page.close()
        browser.close()


def test_browser_quadrant_equal_axes_and_stable_auto_range(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(browser_service)
        page.locator("#pq-plot .plot-tick").first.wait_for()
        result = page.evaluate("""async () => {
          const {renderQuadrant} = await import('/static/js/quadrant.js');
          const original = await (await fetch('/api/v1/devices/synthetic_a/latest')).json();
          const p = original.measurements.find(m => m.name === 'inverter_active_power_total');
          const q = original.measurements.find(m => m.name === 'inverter_reactive_power_total');
          const svg = document.querySelector('#pq-plot');
          const ranges = [];
          for (const value of [100, 105, 110]) {
            p.value = value; q.value = 100;
            renderQuadrant(original);
            ranges.push([...svg.querySelectorAll('.plot-tick')].at(-2).textContent);
          }
          document.querySelector('#pq-scale').value = '200';
          p.value = 100; q.value = 100;
          renderQuadrant(original);
          const end = svg.querySelector('.vector-endpoint');
          const transform = svg.getScreenCTM();
          const origin = new DOMPoint(215, 195).matrixTransform(transform);
          const point = new DOMPoint(+end.getAttribute('cx'), +end.getAttribute('cy'))
            .matrixTransform(transform);
          return {ranges, dx: point.x - origin.x, dy: origin.y - point.y,
            p: svg.querySelectorAll('.plot-tick').length};
        }""")
        assert len(set(result["ranges"])) == 1
        assert abs(result["dx"] - result["dy"]) < 0.1
        assert result["p"] >= 9
        page.close()
        browser.close()


def test_browser_axis_floor_hysteresis_and_missing_inputs(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.goto(browser_service)
        page.locator("#pq-plot .plot-tick").first.wait_for()
        result = page.evaluate("""async () => {
          const {renderQuadrant} = await import('/static/js/quadrant.js');
          const snapshot = await (await fetch('/api/v1/devices/synthetic_a/latest')).json();
          const p = snapshot.measurements.find(m => m.name === 'inverter_active_power_total');
          const q = snapshot.measurements.find(m => m.name === 'inverter_reactive_power_total');
          const axis = () => +[...document.querySelectorAll('#pq-plot .plot-tick')].at(-2).textContent;
          const value = label => [...document.querySelectorAll('#pq-calculations span')]
            .find(row => row.querySelector('b')?.textContent === label)?.querySelector('strong')?.textContent;
          const results = [];
          for (const [active, reactive] of [[0,0],[10,0],[-10,0],[0,10],[0,-10],
            [400,400],[-400,400],[-400,-400],[400,-400],[0,0],[0,0],[0,0]]) {
            p.value = active; q.value = reactive;
            renderQuadrant(snapshot);
            results.push({range: axis(), quadrant: value('Operating quadrant'),
              angle: value('Power vector angle')});
          }
          document.querySelector('#pq-scale').value = '200';
          p.value = 300; q.value = 0; renderQuadrant(snapshot);
          const manual = {range: axis(), value: value('Active power (P)')};
          document.querySelector('#pq-scale').value = '';
          snapshot.measurements = snapshot.measurements.filter(m => m !== p);
          renderQuadrant(snapshot);
          const missingP = {vector: document.querySelectorAll('#pq-plot .vector').length,
            quadrant: value('Operating quadrant')};
          snapshot.measurements.push(p);
          snapshot.measurements = snapshot.measurements.filter(m => m !== q);
          renderQuadrant(snapshot);
          return {results, manual, missingP,
            missingQ: {vector: document.querySelectorAll('#pq-plot .vector').length,
              quadrant: value('Operating quadrant'), angle: value('Power vector angle')}};
        }""")
        samples = result["results"]
        assert [row["quadrant"] for row in samples[:5]] == [
            "Origin", "+P axis", "−P axis", "+Q axis", "−Q axis"]
        assert samples[0]["angle"] == "—"
        assert [row["quadrant"] for row in samples[5:9]] == ["Q1", "Q2", "Q3", "Q4"]
        assert all(row["range"] == 50 for row in samples[:5])
        assert samples[5]["range"] >= 400
        assert samples[9]["range"] == samples[8]["range"]
        assert samples[10]["range"] == samples[8]["range"]
        assert samples[11]["range"] == 50
        assert result["manual"] == {"range": 200, "value": "+300 W"}
        assert result["missingP"] == {"vector": 0, "quadrant": "—"}
        assert result["missingQ"] == {"vector": 0, "quadrant": "—", "angle": "—"}
        browser.close()


def test_browser_firmware_tooltip_retains_full_reference(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(browser_service)
        page.locator("#status-technical > summary").click()
        firmware = page.locator("#firmware")
        firmware.get_by_text("SYNTHETIC_LONG_FIRMWARE_VERSION", exact=False).wait_for()
        assert "SYNTHETIC_LONG_FIRMWARE_VERSION" in firmware.get_attribute("title")
        assert "locally configured reference" in firmware.get_attribute("title")
        assert firmware.evaluate("element => element.scrollWidth > element.clientWidth")
        browser.close()


@pytest.mark.parametrize("viewport", [
    (1920, 1080), (1680, 900), (1600, 900), (1366, 768),
    (1280, 720), (1024, 900), (960, 960), (768, 1024),
])
def test_browser_full_workspace_geometry(browser_service, viewport):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-plot circle[data-measurement-id]").last.click()
        for zoom in (1, 1.25, 1.5):
            # Browser zoom reduces the effective CSS viewport; headless Chromium
            # has no browser chrome, so exercise its equivalent layout size.
            page.set_viewport_size({"width": round(viewport[0] / zoom),
                                    "height": round(viewport[1] / zoom)})
            for expanded in (False, True):
                for selector in (".battery-details", ".pq-evidence", "#sample-evidence"):
                    page.locator(selector).evaluate("(element, open) => element.open = open", expanded)
                measurements = page.evaluate("""() => {
                  const rect = selector => document.querySelector(selector).getBoundingClientRect();
                  const plot = rect('#pq-plot'), controls = rect('.inline-controls');
                  const diagnostics = rect('.pq-evidence'), chart = rect('#history-plot');
                  const chartBox = rect('.chart-wrap'), inspector = rect('.sample-inspector');
                  const workspace = rect('.history-workspace'), footer = rect('.footer');
                  const quadrant = rect('.quadrant-panel'), history = rect('.history-panel');
                  const quadrantElement = document.querySelector('.quadrant-panel');
                  const historyElement = document.querySelector('.history-panel');
                  const labels = [...document.querySelectorAll('#pq-plot text')];
                  const axisInside = labels.every(label => {
                    const r = label.getBoundingClientRect();
                    return r.left >= plot.left - 1 && r.right <= plot.right + 1 &&
                      r.top >= plot.top - 1 && r.bottom <= plot.bottom + 1;
                  });
                  return {axisInside, controlsClear: controls.bottom <= plot.top + 1,
                    diagnosticsClear: diagnostics.top >= plot.bottom - 1,
                    quadrantInside: quadrantElement.scrollHeight <= quadrantElement.clientHeight + 1,
                    historyInside: historyElement.scrollHeight <= historyElement.clientHeight + 1,
                    chartHeight: chart.height, chartFits: chart.bottom <= chartBox.bottom + 1,
                    inspectorFits: inspector.bottom <= workspace.bottom + 1,
                    footerClear: footer.top >= Math.max(quadrant.bottom, history.bottom) + 1,
                    horizontalOverflow: document.documentElement.scrollWidth >
                      document.documentElement.clientWidth + 1};
                }""")
                assert measurements["axisInside"] and measurements["controlsClear"], (
                    viewport, zoom, expanded, measurements)
                assert measurements["diagnosticsClear"] and measurements["quadrantInside"], (
                    viewport, zoom, expanded, measurements)
                assert measurements["chartHeight"] >= 260 - 2, (
                    viewport, zoom, expanded, measurements)
                assert all(measurements[key] for key in
                           ("historyInside", "chartFits", "inspectorFits", "footerClear")), (
                               viewport, zoom, expanded, measurements)
                assert not measurements["horizontalOverflow"], (
                    viewport, zoom, expanded, measurements)
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        if viewport == (1680, 900):
            page.screenshot(path="/tmp/opencode/sofar-corrected-1680x900-expanded.png",
                            full_page=True)
        for selector in (".battery-details", ".pq-evidence", "#sample-evidence"):
            page.locator(selector).evaluate("element => element.open = false")
        page.screenshot(path=str(Path("/tmp/opencode") /
                                 f"sofar-corrected-{viewport[0]}x{viewport[1]}.png"),
                        full_page=True)
        browser.close()


def test_browser_fullscreen_and_bidirectional_resize(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        try:
            page.evaluate("() => document.documentElement.requestFullscreen()")
            page.wait_for_function("document.fullscreenElement !== null")
        except Exception:
            pytest.skip("Headless Chromium does not grant document fullscreen")
        fullscreen = page.evaluate("""() => ({
          plotHeight: document.querySelector('#history-plot').getBoundingClientRect().height,
          horizontalOverflow: document.documentElement.scrollWidth >
            document.documentElement.clientWidth + 1,
          footerClear: document.querySelector('.footer').getBoundingClientRect().top >=
            Math.max(...[...document.querySelectorAll('.science-panel')]
              .map(panel => panel.getBoundingClientRect().bottom))
        })""")
        assert fullscreen["plotHeight"] >= 260 and not fullscreen["horizontalOverflow"]
        assert fullscreen["footerClear"]
        page.evaluate("() => document.exitFullscreen()")
        page.wait_for_function("document.fullscreenElement === null")
        for width, height in ((1280, 720), (1920, 1080), (960, 960), (1680, 900)):
            page.set_viewport_size({"width": width, "height": height})
            state = page.evaluate("""() => ({
              plotHeight: document.querySelector('#history-plot').getBoundingClientRect().height,
              horizontalOverflow: document.documentElement.scrollWidth >
                document.documentElement.clientWidth + 1,
              footerClear: document.querySelector('.footer').getBoundingClientRect().top >=
                Math.max(...[...document.querySelectorAll('.science-panel')]
                  .map(panel => panel.getBoundingClientRect().bottom))
            })""")
            assert state["plotHeight"] >= 260 and not state["horizontalOverflow"]
            assert state["footerClear"]
        browser.close()


def test_browser_ac_matrices_and_responsive_rows(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(browser_service)
        page.locator("td[data-channel=inverter_calculated_pf_l3]").wait_for()
        assert page.locator(".ac-matrix").count() == 3
        assert page.locator(".ac-matrix h2").all_inner_texts() == [
            "Inverter AC", "Grid (PCC)", "AC LOAD / EPS"]
        assert page.locator(
            ".ac-matrix[data-location=inverter] tbody tr th").all_inner_texts() == [
                "Voltage", "Current", "Active power", "Reactive power",
                "Power factor", "Reported S", "Apparent S",
                "Nonactive N", "Estimated |Q|", "Calculated PF"]
        assert page.locator(
            ".ac-matrix[data-location=pcc] tbody tr th").all_inner_texts() == [
                "Voltage (est.)", "Current", "Active power", "Reactive power",
                "Estimated |Q|", "Power factor", "Calculated PF", "Reported S",
                "Apparent S (est.)", "Nonactive N (est.)"]
        assert page.locator(
            ".ac-matrix[data-location=load] tbody tr th").all_inner_texts() == [
                "Active power"]
        assert page.locator(".ac-matrix[data-location=inverter] tr.calc").count() == 4
        for channel in ("inverter_active_power_l1", "pcc_active_power_total",
                        "inverter_apparent_power_total_reported",
                        "pcc_power_factor_l1", "ac_voltage_l1"):
            assert page.locator(f"td[data-channel={channel}]").count() == 1, channel
        assert page.locator("td[data-channel=pcc_voltage_l1]").count() == 0
        expected = {f"ac_voltage_{phase}" for phase in ("l1", "l2", "l3")}
        expected |= {f"inverter_{kind}_{phase}" for kind, suffix in (
            ("current", ""), ("active_power", ""), ("reactive_power", ""),
            ("apparent_power", ""), ("non_active_power", ""),
            ("estimated_reactive_power", ""),
            ("calculated_pf", "")) for phase in ("l1", "l2", "l3")}
        expected |= {f"inverter_power_factor_{phase}_candidate"
                     for phase in ("l1", "l2", "l3")}
        expected |= {f"pcc_{kind}_{phase}" for kind in
                     ("current", "active_power", "reactive_power", "power_factor",
                      "voltage_estimated", "estimated_reactive_power",
                      "calculated_pf", "apparent_power", "non_active_power")
                     for phase in ("l1", "l2", "l3")}
        expected |= {f"load_active_power_{phase}"
                     for phase in ("l1", "l2", "l3", "total")}
        expected |= {"inverter_active_power_total", "inverter_reactive_power_total",
                     "inverter_apparent_power_total_reported",
                     "pcc_active_power_total", "pcc_reactive_power_total",
                     "pcc_apparent_power_total_reported",
                     "power_factor_total_reported", "ac_frequency"}
        shown = set(page.evaluate(
            """() => [...document.querySelectorAll(
                 '.ac-table td[data-channel], #ac-keys [data-channel]')]
                 .map(element => element.dataset.channel)"""))
        assert shown == expected, sorted(expected - shown) + sorted(shown - expected)
        # Key reported totals keep their independent meaning and unit.
        assert page.locator(
            "#ac-keys [data-channel=inverter_active_power_total] strong").inner_text() == "-20"
        assert page.locator(
            "#ac-keys [data-channel=inverter_active_power_total] .unit").inner_text() == "W"
        assert page.locator(
            "#ac-keys [data-channel=pcc_active_power_total] strong").inner_text() != ""
        # Phase-sum comparisons stay available but collapsed by default.
        assert page.locator("#ac-consistency").is_hidden()
        page.locator("#ac-consistency-toggle").click()
        assert page.locator("#ac-consistency").is_visible()
        assert page.locator("#phase-sums").get_by_text("ΣQ INV").count() == 1
        assert page.locator("#phase-sums").get_by_text(
            "ΣQ INV").locator("strong").text_content() == "0 var*"
        # The disclosure and keyboard focus survive a live re-render.
        page.locator("#ac-consistency-toggle").focus()
        page.evaluate("""async () => {
          const r = await fetch('/api/v1/devices/synthetic_a/latest');
          const s = await r.json();
          (await import('/static/js/measurements.js')).renderMeasurements(s);
        }""")
        assert page.locator("#ac-consistency").is_visible()
        assert page.evaluate("document.activeElement.id") == "ac-consistency-toggle"
        page.locator("#ac-consistency-toggle").click()
        assert page.locator("#ac-consistency").is_hidden()
        for width, columns in ((1920, 2), (1600, 2), (1366, 2), (1280, 2),
                               (1024, 2), (960, 1), (768, 1), (390, 1), (320, 1)):
            page.set_viewport_size({"width": width, "height": 1080})
            geometry = page.evaluate("""() => ({
              columns: getComputedStyle(document.querySelector('#ac-matrices'))
                .gridTemplateColumns.split(' ').length,
              overflow: document.documentElement.scrollWidth > innerWidth + 1,
              cells: [...document.querySelectorAll('.ac-table td')]
                .some(cell => cell.scrollWidth > cell.clientWidth + 1)
            })""")
            assert geometry == {"columns": columns, "overflow": False,
                                "cells": False}, (width, geometry)
        assert page.locator("#pv-measurements .phase-group").count() == 2
        assert page.locator("#pv-measurements .phase-group").first.locator("[data-channel]").evaluate_all(
            "(rows) => rows.map(row => row.dataset.channel)") == [
                "pv1_voltage", "pv1_current", "pv1_power"]
        assert page.locator("#pv-measurements .phase-group").last.locator("[data-channel]").evaluate_all(
            "(rows) => rows.map(row => row.dataset.channel)") == [
                "pv2_voltage", "pv2_current", "pv2_power"]
        assert page.locator("#pv-measurements [data-derived=pv] .label").inner_text() == "Total DC input power"
        assert page.locator("#battery-measurements .phase-group").count() == 2
        assert page.locator("#battery-measurements [data-derived=capacity] .label").inner_text() == (
            "Nominal capacity")
        assert page.locator("#battery-measurements .soc-indicator").count() == 1
        assert "positive" not in (page.locator("#battery-measurements [data-derived=capacity] strong")
                                  .get_attribute("class") or "")
        assert page.locator("#battery-measurements [data-derived=capacity] strong").inner_text() == "—"
        capacity = page.evaluate("""async () => {
          const {renderMeasurements} = await import('/static/js/measurements.js');
          renderMeasurements(null, {battery_capacity_kwh: 10.24,
            battery_capacity_source: 'structured_config'});
          const reference = document.querySelector('.battery-info').textContent;
          renderMeasurements(null, {battery_capacity_inferred: {
            nominal_kwh: 10.24, derivation: '2 groups × 1 pack × 5.12 kWh',
            limitations: 'nominal, not usable', sources: ['datasheet']}});
          const value = document.querySelector('#battery-measurements [data-derived=capacity] strong');
          return {reference, value: value.textContent, unit: value.textContent,
                  classes: value.parentElement.className,
                  label: document.querySelector('#battery-measurements [data-derived=capacity] .unit').textContent};
        }""")
        assert "10.24 kWh" in capacity["reference"]
        assert capacity["value"] == "10.24" and capacity["label"] == "kWh"
        assert "provisional" in capacity["classes"]
        assert page.locator("td[data-channel=inverter_reactive_power_total]").count() == 1
        assert page.locator("#device-chips").get_by_text("SYNTHETIC A", exact=False).count() == 1
        assert page.locator("#footer-cycle").inner_text().startswith("SYNTHETIC A · Received")
        assert "synthetic-" not in page.locator("#footer-cycle").inner_text()
        page.locator("[data-open=device]").click()
        page.locator("#device-body .current-cycle dd").first.wait_for()
        cycle_id = page.locator("#device-body .current-cycle dd").first.inner_text()
        assert cycle_id and cycle_id not in page.locator("#footer-cycle").inner_text()
        page.keyboard.press("Escape")
        axis = page.evaluate("""() => {
          const svg = document.querySelector('#pq-plot');
          const grid = svg.querySelectorAll('.plot-grid');
          const labels = [...svg.querySelectorAll('.plot-tick')].map(t => t.textContent);
          return {grid: grid.length, labels, units: svg.textContent};
        }""")
        assert axis["grid"] == 8
        assert "0" in axis["labels"] and "P (W)" in axis["units"] and "Q (var)" in axis["units"]
        page.close()
        browser.close()


def test_browser_v033_channel_integrity_and_full_viewer(browser_service):
    """Chromium must load every module and render only valid measurement IDs."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors, console_errors, module_failures = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: console_errors.append(message.text)
                if message.type == "error" else None)
        page.on("response", lambda response: module_failures.append(
            (response.status, response.url)) if "/static/js/" in response.url
            and response.status >= 400 else None)
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        definitions = page.evaluate("""async () => {
          const r = await fetch('/api/v1/devices/synthetic_a/catalogue');
          return (await r.json()).definitions.map(d => d.id);
        }""")
        allowed = set(definitions) | {
            f"inverter_{kind}_{phase}" for kind in
            ("apparent_power", "non_active_power", "calculated_pf",
             "estimated_reactive_power")
            for phase in ("l1", "l2", "l3")} | {
            f"pcc_{kind}_{phase}" for kind in
            ("voltage_estimated", "estimated_reactive_power", "calculated_pf",
             "apparent_power", "non_active_power")
            for phase in ("l1", "l2", "l3")} | {
            f"load_active_power_{phase}"
            for phase in ("l1", "l2", "l3", "total")}
        for phase in ("l1", "l2", "l3"):
            ids = page.locator(
                f".ac-table td[data-phase={phase}][data-channel]").evaluate_all(
                    "(cells) => cells.map(cell => cell.dataset.channel)")
            assert ids and len(ids) == len(set(ids)) and set(ids) <= allowed
            assert f"inverter_power_factor_{phase}_candidate" in ids
            assert f"pcc_power_factor_{phase}" in ids
            reported = page.locator(f"td[data-channel=pcc_power_factor_{phase}]")
            assert reported.locator("xpath=ancestor::tr").locator("th").inner_text() == (
                "Power factor")
        total_ids = page.locator(
            ".ac-table td[data-phase=total][data-channel]").evaluate_all(
                "(cells) => cells.map(cell => cell.dataset.channel)")
        assert "pcc_apparent_power_total_reported" in total_ids
        assert "pcc_power_factor_total" not in total_ids
        assert set(total_ids) <= allowed
        page.locator("#pq-location").select_option("pcc")
        assert all(" · N " not in text for text in
                   page.locator("#pq-legend span:not(.plot-note)").all_inner_texts())
        assert page.locator("#pq-calculations").get_by_text("PCC", exact=True).count() == 1
        page.locator("#pq-location").select_option("inverter")
        # A decoded zero remains evidence but declared-unsupported Q cannot
        # produce an apparently valid physical vector.
        quadrant = page.evaluate("""async () => {
          const m = await import('/static/js/quadrant.js');
          const measurements = await import('/static/js/measurements.js');
          const r = await fetch('/api/v1/devices/synthetic_a/latest');
          const snapshot = await r.json();
          for (const register of snapshot.ac_capability.registers)
            if (register.measurement_id.includes('_reactive_power_'))
              register.supported = false;
          m.renderQuadrant(snapshot);
          measurements.renderMeasurements(snapshot);
          return {
            legend: document.querySelector('#pq-legend').innerText,
            vectors: document.querySelectorAll('#pq-plot .vector').length,
            q: document.querySelector('td[data-channel=inverter_reactive_power_l1] strong').textContent,
            qTitle: document.querySelector('td[data-channel=inverter_reactive_power_l1] strong').title
          };
        }""")
        assert quadrant["vectors"] == 0
        assert "Signed reactive power unavailable" in quadrant["legend"]
        assert quadrant["q"] == "—"
        assert "original word 0x0000" in quadrant["qTitle"]
        for field in ("P", "Q", "S", "N", "PF"):
            button = page.locator(f"#history-fields button[data-field={field}]")
            assert button.is_enabled()
            button.click()
            if field not in ("N", "PF"):
                page.locator("#history-plot circle").first.wait_for()
        page.locator("#history-location").select_option("pcc")
        for field in ("P", "Q", "S"):
            button = page.locator(f"#history-fields button[data-field={field}]")
            assert button.is_enabled()
            button.click()
            page.locator("#history-plot circle").first.wait_for()
        for field in ("PF", "N", "Q_EST", "U"):
            button = page.locator(f"#history-fields button[data-field={field}]")
            assert button.is_enabled(), field
            button.click()
        assert page.locator("#history-phases label[data-series=l1] input").is_enabled()
        page.locator("[data-open=settings]").click()
        page.locator("#settings-body").get_by_text("Stored snapshot status · no device request").wait_for()
        page.keyboard.press("Escape")
        for drawer, selector in (("device", "#device-body"),
                                 ("raw", "[data-drawer=raw] .raw-table"),
                                 ("energy-counters", "#energy-counters-body")):
            open_drawer(page, drawer)
            page.locator(selector).first.wait_for()
            page.keyboard.press("Escape")
        page.locator("#device-select").select_option("synthetic_b")
        page.locator("#footer-cycle").get_by_text("SYNTHETIC B", exact=False).wait_for()
        assert not errors, errors
        assert not console_errors, console_errors
        assert not module_failures, module_failures
        browser.close()


@pytest.mark.parametrize("viewport", [(1920, 1080), (1366, 768)])
def test_quadrant_visual_states(browser_service, viewport):
    """Synthetic-only render states; screenshots stay outside the repository."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        from pathlib import Path
        layout = page.evaluate("""() => {
          const panel = document.querySelector('.quadrant-panel');
          const readout = document.querySelector('#pq-calculations').getBoundingClientRect();
          return {
            overflow: panel.scrollHeight - panel.clientHeight,
            visible: readout.bottom <= panel.getBoundingClientRect().bottom + 1,
            plotHeight: document.querySelector('#pq-plot').getBoundingClientRect().height
          };
        }""")
        assert layout["overflow"] <= 1 and layout["visible"] and layout["plotHeight"] >= 260, layout
        page.screenshot(path=str(Path("/tmp/opencode") /
                                 f"sofar-synthetic-{viewport[0]}-full.png"),
                        full_page=True)
        for scenario in ("positive", "negative_p", "negative_q", "zero", "on_axis",
                         "unsupported", "missing", "pcc"):
            result = page.evaluate("""async scenario => {
              const {renderQuadrant} = await import('/static/js/quadrant.js');
              const snapshot = await (await fetch('/api/v1/devices/synthetic_a/latest')).json();
              const location = scenario === 'pcc' ? 'pcc' : 'inverter';
              document.querySelector('#pq-location').value = location;
              document.querySelector('#show-total').checked = true;
              const p = snapshot.measurements.find(m => m.name === `${location}_active_power_total`);
              const q = snapshot.measurements.find(m => m.name === `${location}_reactive_power_total`);
              if (p) p.value = scenario === 'negative_p' ? -120 : scenario === 'zero' ? 0 : 120;
              if (q) q.value = scenario === 'negative_q' ? -75 :
                scenario === 'zero' || scenario === 'on_axis' ? 0 : 75;
              if (scenario === 'missing')
                snapshot.measurements = snapshot.measurements.filter(m => m !== p && m !== q);
              if (scenario === 'unsupported')
                snapshot.ac_capability.registers.find(r =>
                  r.measurement_id === 'inverter_reactive_power_total').supported = false;
              renderQuadrant(snapshot);
                  return {
                    vector: document.querySelectorAll('#pq-plot .vector').length,
                    active: document.querySelectorAll('#pq-plot .active-only').length,
                    angle: [...document.querySelectorAll('#pq-calculations span')]
                      .find(row => row.querySelector('b')?.textContent === 'Power vector angle')
                      ?.querySelector('strong')?.textContent,
                    quadrant: [...document.querySelectorAll('#pq-calculations span')]
                  .find(row => row.querySelector('b')?.textContent === 'Operating quadrant')
                  ?.querySelector('strong')?.textContent
              };
            }""", scenario)
            if scenario in ("positive", "negative_p", "negative_q", "zero", "on_axis", "pcc"):
                assert result["vector"] == 1
            elif scenario == "unsupported":
                assert result["vector"] == 0 and result["active"] == 1
                assert result["quadrant"] == "—"
            else:
                assert result["vector"] == result["active"] == 0
            if scenario == "zero":
                assert result["quadrant"] == "Origin"
                assert result["angle"] == "—"
            if scenario == "on_axis":
                assert result["quadrant"] == "+P axis"
            if scenario == "positive":
                page.locator("#pq-scale").fill("50")
                scaled = page.evaluate("""async () => {
                  const {renderQuadrant} = await import('/static/js/quadrant.js');
                  const snapshot = await (await fetch('/api/v1/devices/synthetic_a/latest')).json();
                  snapshot.measurements.find(m => m.name === 'inverter_active_power_total').value = 120;
                  snapshot.measurements.find(m => m.name === 'inverter_reactive_power_total').value = 75;
                  renderQuadrant(snapshot);
                  return document.querySelector('#pq-plot').textContent;
                }""")
                assert "Outside axis range" in scaled
                assert "+120 W" in page.locator("#pq-calculations").inner_text()
                page.locator("#pq-scale").fill("")
            from pathlib import Path
            page.locator(".quadrant-panel").screenshot(path=str(
                Path("/tmp/opencode") / f"sofar-synthetic-{viewport[0]}-{scenario}.png"))
        assert not errors, errors
        browser.close()


def test_history_l3_negative_visible_without_changing_evidence(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.add_init_script(
            "try{localStorage.setItem('ari-sofar-viewer-theme', 'instrument')}catch(e){}")
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        values = page.evaluate("""async () => {
          const history = await import('/static/js/history.js');
          // Synthetic render-only case, never persisted or sent to the backend.
          for (const point of history.state.samples)
            if (point.phase === 'l3') point.value = -180;
          for (const point of history.state.pages.get('inverter_active_power_l3'))
            point.value = -180;
          history.renderPlot();
          const points = [...document.querySelectorAll('#history-plot circle[data-series=inverter_active_power_l3]')];
          return {
            count: points.length,
            y: points.map(point => Number(point.getAttribute('cy'))),
            labels: points.map(point => point.getAttribute('aria-label'))
          };
        }""")
        assert values["count"] == 2
        assert all(49 <= y <= 222 for y in values["y"])
        assert all("-180 W" in label for label in values["labels"])
        markers = page.locator("#history-plot circle[data-series=inverter_active_power_l3]")
        assert all(markers.nth(i).get_attribute("fill") == "#ff7ad9" for i in range(2))
        browser.close()


def test_ac_persistence_timing_scaling_and_signed_state(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        result = page.evaluate("""async () => {
          const {AcPersistence, niceStep} =
            await import('/static/js/ac-persistence.js');
          const entries = value => [{group: 'g', phase: 'l1', value,
            signed: false, minScale: 50, unit: 'W'}];
          const p = new AcPersistence();
          p.update('dev', entries(0), 0);
          p.update('dev', entries(1000), 10);
          p.step(10); p.step(70);
          const attack = p.views().get('dev|g|l1').displayPos;
          p.step(2000);
          const atTarget = p.views().get('dev|g|l1').displayPos;
          p.update('dev', entries(0), 2000);
          p.step(2010); p.step(2060);
          const slowDecay = p.views().get('dev|g|l1').displayPos;
          const trail = p.views().get('dev|g|l1').trailPos;
          p.step(12000);
          const decayed = p.views().get('dev|g|l1').displayPos;
          const peak = new AcPersistence();
          peak.update('d', entries(1000), 0);
          peak.update('d', entries(0), 1000);
          peak.step(2000);
          const held = peak.views().get('d|g|l1').peakPos;
          peak.step(4500);
          const expiring = peak.views().get('d|g|l1').peakPos;
          peak.step(9000);
          const expired = peak.views().get('d|g|l1').peakPos;
          const sign = new AcPersistence();
          const signed = value => [{group: 'p', phase: 'l1', value,
            signed: true, minScale: 50, unit: 'W'}];
          sign.update('d', signed(100), 0);
          sign.update('d', signed(-100), 1000);
          sign.step(1000); sign.step(1060);
          const s = sign.views().get('d|p|l1');
          const sc = new AcPersistence();
          const amps = value => [{group: 'i', phase: 'l1', value,
            signed: false, minScale: 0.25, unit: 'A'}];
          sc.update('d', amps(1), 0); const scale1 = sc.scaleFor('i');
          sc.update('d', amps(10), 1000); const scale2 = sc.scaleFor('i');
          sc.update('d', amps(0.1), 2000); const scale3 = sc.scaleFor('i');
          sc.update('d', amps(0.1), 12001); const scale4 = sc.scaleFor('i');
          const u = new AcPersistence();
          u.update('a', entries(100), 0);
          const unavailable = u.update('a', entries(null), 1000).get('a|g|l1');
          const switched = u.update('b', entries(10), 2000).get('b|g|l1').displayPos;
          const pf = new AcPersistence();
          pf.update('d', [{group: 'pf', phase: 'l1', value: 1.4,
            signed: true, minScale: 1, unit: '', pf: true}], 0);
          const pfScale = pf.scaleFor('pf');
          const interrupted = new AcPersistence();
          interrupted.update('d', entries(100), 0);
          interrupted.markStale(1000);
          const frozen = interrupted.update('d', entries(200), 2000)
            .get('d|g|l1').displayPos;
          interrupted.markValid(9000);
          const resumed = interrupted.update('d', entries(300), 9000)
            .get('d|g|l1').displayPos;
          return {attack, atTarget, slowDecay, trail, decayed, held, expiring,
                  expired, sPos: s.displayPos, sNeg: s.displayNeg,
                  sVal: s.value, scale1, scale2, scale3, scale4,
                  unavailableValid: unavailable.valid,
                  unavailableLevel: unavailable.displayPos,
                  unavailablePeak: unavailable.peakPos,
                  switched, frozen, resumed, pfScale,
                  nice: niceStep(3.2, 0.25)};
        }""")
        assert 300 < result["attack"] < 480
        assert result["atTarget"] > 990
        assert result["slowDecay"] > 900
        assert result["trail"] > result["slowDecay"]
        assert result["decayed"] < 5
        assert result["held"] == 1000
        assert 0 < result["expiring"] < 1000
        assert result["expired"] < 10
        assert result["sPos"] > 90 and result["sNeg"] > 30
        assert result["sVal"] == -100
        assert result["scale1"] == 1 and result["scale2"] == 10
        assert result["scale3"] == 10 and result["scale4"] == 0.5
        assert result["unavailableValid"] is False
        assert result["unavailableLevel"] == 0 and result["unavailablePeak"] == 0
        assert result["frozen"] == 100 and result["resumed"] == 300
        assert result["switched"] == 10
        assert result["pfScale"] == 1.5
        assert result["nice"] == 5
        browser.close()


def test_ac_bars_keep_exact_numbers_and_mark_stale(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        result = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/synthetic_a/latest')).json();
          measurements.renderMeasurements(snapshot, {id: 'synthetic_a'},
                                          {fresh: true});
          const cell = document.querySelector(
            'td[data-channel=inverter_active_power_l1]');
          const reported = snapshot.measurements.find(
            m => m.name === 'inverter_active_power_l1');
          const first = {
            text: cell.querySelector('strong').textContent,
            value: reported.value,
            title: cell.querySelector('strong').title,
            count: cell.querySelectorAll('.cell-meter > span').length,
            html: cell.querySelector('.cell-meter').innerHTML,
            parts: [...cell.querySelectorAll('.cell-meter > span')]
              .map(part => part.getAttribute('class')).join('|'),
            hidden: cell.querySelector('.cell-meter').hidden,
            stale: document.querySelector('.ac-section').dataset.stale,
            badge: document.querySelector('#ac-stale').hidden
          };
          measurements.renderMeasurements(snapshot, {id: 'synthetic_a'},
                                          {fresh: false});
          const stale = {
            text: cell.querySelector('strong').textContent,
            stale: document.querySelector('.ac-section').dataset.stale,
            badge: document.querySelector('#ac-stale').hidden
          };
          measurements.renderMeasurements(snapshot, {id: 'synthetic_a'},
                                          {fresh: true});
          return {first, stale,
                  cleared: document.querySelector('.ac-section').dataset.stale};
        }""")
        first = result["first"]
        assert first["text"] == "-20" and first["value"] == -20
        assert "graphical bar scale" in first["title"]
        assert "meter-level pos" in first["parts"]
        assert "meter-instant" in first["parts"]
        assert first["hidden"] is False
        assert first["stale"] == "false" and first["badge"] is True
        assert result["stale"]["text"] == "-20"
        assert result["stale"]["stale"] == "true"
        assert result["stale"]["badge"] is False
        assert result["cleared"] == "false"
        browser.close()


def test_ac_bars_pause_animation_when_tab_hidden(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        result = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/synthetic_a/latest')).json();
          snapshot.measurements.find(
            m => m.name === 'inverter_active_power_l1').value = 80;
          measurements.renderMeasurements(snapshot, {id: 'synthetic_a'},
                                          {fresh: true});
          let cancelled = 0, scheduled = 0;
          const originalCancel = window.cancelAnimationFrame;
          const originalRequest = window.requestAnimationFrame;
          window.cancelAnimationFrame = id => { cancelled += 1; return originalCancel(id); };
          window.requestAnimationFrame = callback => {
            scheduled += 1; return originalRequest(callback);
          };
          let visibility = 'hidden';
          Object.defineProperty(document, 'visibilityState', {
            configurable: true, get: () => visibility});
          document.dispatchEvent(new Event('visibilitychange'));
          const hiddenCancelled = cancelled;
          visibility = 'visible';
          document.dispatchEvent(new Event('visibilitychange'));
          return {hiddenCancelled, visibleScheduled: scheduled,
                  stale: document.querySelector('.ac-section').dataset.stale};
        }""")
        assert result["hiddenCancelled"] >= 1
        assert result["visibleScheduled"] >= 1
        assert result["stale"] == "false"
        browser.close()


def test_browser_pcc_source_note_and_battery_direction(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page()
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8", exact=True).wait_for()
        result = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/synthetic_a/latest')).json();
          const device = {id: 'synthetic_a', pcc_source: {
            mode: 1, label: 'power meter', register: 0x1060,
            observed_at: '2026-12-12T17:00:00+00:00', snapshot_id: 's',
            ct_ratio: 40, note: 'configuration, not identity'}};
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          const noteNode = document.querySelector(
            '.ac-matrix[data-location=pcc] .matrix-note');
          const note = noteNode ? noteNode.textContent : null;
          const help = document.querySelector('#ac-help');
          const power = snapshot.measurements.find(
            m => m.name === 'battery1_power');
          const direction = () => document.querySelector(
            '[data-derived=direction] strong').textContent;
          power.value = 500;
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          const charging = direction();
          power.value = -500;
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          const discharging = direction();
          power.value = 0;
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          const idle = direction();
          return {note, helpTitle: help.title, helpText:
            document.getElementById('ac-help-text').textContent,
            charging, discharging, idle};
        }""")
        # PCC sample-mode text no longer occupies the matrix header; the
        # accessible calculated-value explanation remains available.
        assert result["note"] is None
        assert "calculated" in result["helpTitle"].lower()
        assert "not shown as zero" in result["helpText"]
        assert result["charging"] == "Charging"
        assert result["discharging"] == "Discharging"
        assert result["idle"] == "Idle"
        browser.close()


def test_browser_unsupported_phase_power_is_diagnostic_and_q_stays_hidden(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(browser_service)
        page.locator("td[data-channel=inverter_active_power_l2]").wait_for()
        result = page.evaluate("""async () => {
          const {renderMeasurements} = await import('/static/js/measurements.js');
          const snapshot = await (await fetch('/api/v1/devices/synthetic_a/latest')).json();
          const measurement = snapshot.measurements.find(
            m => m.name === 'inverter_active_power_l2');
          const register = snapshot.ac_capability.registers.find(
            r => r.measurement_id === 'inverter_active_power_l2');
          register.supported = false;
          const qRegister = snapshot.ac_capability.registers.find(
            r => r.measurement_id === 'inverter_reactive_power_l2');
          if (qRegister) qRegister.supported = false;
          renderMeasurements(snapshot);
          const cell = document.querySelector(
            'td[data-channel=inverter_active_power_l2]');
          const qCell = document.querySelector(
            'td[data-channel=inverter_reactive_power_l2]');
          return {
            stored: measurement.value,
            text: cell.querySelector('strong').textContent,
            available: cell.dataset.valueAvailable,
            diagnostic: cell.dataset.diagnostic,
            badge: cell.querySelector('.diagnostic-badge')?.textContent,
            indicator: cell.querySelector('.measurement-indicator')?.textContent,
            title: cell.querySelector('strong').title,
            qText: qCell?.querySelector('strong').textContent,
            qIndicator: qCell?.querySelector('.measurement-indicator')?.textContent,
            qDiagnostic: qCell?.dataset.diagnostic
          };
        }""")
        assert result["stored"] is not None
        assert result["text"] != "—"
        assert result["available"] == "true"
        assert result["diagnostic"] == "true"
        assert result["badge"] is None
        assert result["indicator"] == "†"
        assert "DIAGNOSTIC ONLY" in result["title"]
        assert result["qText"] == "—"
        assert result["qIndicator"] == ""
        assert result["qDiagnostic"] != "true"
        browser.close()
