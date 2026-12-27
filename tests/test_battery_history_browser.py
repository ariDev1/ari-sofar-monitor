"""Focused browser acceptance for ARI inverter/BMS battery comparison and
persistent Omarchy history.

Synthetic offline fixture: a small production database for the existing live
panels plus an intercepted read-only local-history response. No device or
Omarchy service is contacted.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import threading
from urllib.parse import parse_qs, urlparse

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from test_history_layers_browser import ROOT, HistoryTransport


def _local_sample(measurement_id, sequence, channel, value, unit, at, *,
                  block, semantic="provisional", sign="unavailable",
                  outcome="success", quality="fresh_success", raw=None,
                  source="local_acquisition_snapshot"):
    return {
        "measurement_id": measurement_id,
        "sequence": sequence,
        "name": channel,
        "value": value,
        "unit": unit,
        "recorded_at": at.isoformat(),
        "request_started_at": (at - timedelta(milliseconds=20)).isoformat(),
        "response_received_at": at.isoformat(),
        "block_name": block,
        "quality": quality,
        "outcome": outcome,
        "fresh": True,
        "error_category": None,
        "error": None,
        "semantic_status": semantic,
        "sign_status": sign,
        "catalogue_id": "sofar_hyd_g3_v06",
        "catalogue_version": "0.6.0",
        "decoder_version": "ari-sofar-decoder/1",
        "source": source,
        "raw_words": raw,
    }


def build_persistent_samples():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    samples = []
    counter = 1000
    # Recent cluster (Battery panel 75 s window and live History) and an
    # earlier cluster separated by a long Workstation-offline-style gap.
    clusters = [
        [now - timedelta(minutes=50) + timedelta(seconds=i * 3) for i in range(6)],
        [now - timedelta(seconds=12) + timedelta(seconds=i) for i in range(12)],
    ]
    sequence = 1
    for cluster_index, times in enumerate(clusters):
        for index, at in enumerate(times):
            inverter_soc = 66 + index * 0.2
            bms_soc = inverter_soc + 8.0
            voltage = 402.9 + index * 0.1
            current = 1.0
            bms_voltage = 53.4
            bms_current = 1.7
            values = [
                ("battery1_soc", inverter_soc, "%", "battery", "provisional",
                 [66 + index]),
                ("battery1_voltage", voltage, "V", "battery", "provisional",
                 [4029 + index]),
                ("battery1_current", current, "A", "battery", "provisional",
                 [100]),
                ("battery1_power", 100.0, "W", "battery", "provisional",
                 [10]),
                ("battery1_temperature", 7.0, "°C", "battery", "provisional",
                 [7]),
                ("battery1_soh", 100.0, "%", "battery", "provisional", [100]),
                ("bms_soc", bms_soc, "%", "bms_realtime", "documented_unverified",
                 [74 + index]),
                ("bms_soh", 100.0, "%", "bms_realtime", "documented_unverified",
                 [100]),
                ("bms_total_voltage", bms_voltage, "V", "bms_realtime",
                 "documented_unverified", [534]),
                ("bms_total_current", bms_current, "A", "bms_realtime",
                 "documented_unverified", [17]),
                ("bms_cell_average_temperature", 7.0, "°C", "bms_realtime",
                 "documented_unverified", [70]),
                ("bms_realtime_capacity", 73.0, "%", "bms_realtime",
                 "documented_unverified", [73]),
            ]
            for channel, value, unit, block, semantic, raw in values:
                counter += 1
                samples.append(_local_sample(
                    counter, sequence, channel, value, unit, at,
                    block=block, semantic=semantic, sign="unresolved"
                    if channel == "bms_total_current" else "not_applicable",
                    raw=raw))
            sequence += 1
    # Locally integrated counters are emitted at most once per minute.
    for label, value in [
        ("integrated_battery_charge_wh", 51.5),
        ("integrated_battery_discharge_wh", 0.0),
        ("integrated_battery_net_wh", 51.5),
    ]:
        counter += 1
        samples.append(_local_sample(
            counter, sequence, label, value, "Wh", now - timedelta(seconds=2),
            block="integrated_energy_counters", semantic="calculated",
            sign="not_applicable", outcome="derived",
            quality="derived_integration", raw=None,
            source="local_acquisition_integration"))
    return samples


def build_ari_database(path, *, device_id="inverter_home",
                       name="ARI SYNTHETIC", firmware="", protocol_version=""):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id=device_id, name=name,
                     firmware=firmware, protocol_version=protocol_version,
                     catalogue="sofar_hyd_g3", address="SET_LOCALLY", enabled=True)
    store = Store(path)
    now = datetime.now(timezone.utc)
    for index in range(8):
        cycle_id, _, _ = acquire_cycle(device, HistoryTransport(100 + index * 10),
                                       catalogue, store)
        at = now - timedelta(seconds=9 - index)
        with store.db:
            store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                             (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE measurements SET request_started_at=?,"
                             "response_received_at=? WHERE cycle_id=?",
                             (at.isoformat(), at.isoformat(), cycle_id))
    store.close()
    return device, catalogue


@pytest.fixture
def persistent_service(tmp_path):
    database = tmp_path / "ari-persistent.sqlite"
    device, catalogue = build_ari_database(database)
    samples = build_persistent_samples()
    app = create_app(Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                              (device,)), {device.id: catalogue}, database,
                     start_workers=False)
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
           "samples": samples}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def _install_local_history_route(page, samples, *,
                                 device_id="inverter_home"):
    def handler(route):
        parsed = urlparse(route.request.url)
        query = parse_qs(parsed.query)
        channels = set()
        for key in ("channel", "channels"):
            for raw in query.get(key, []):
                channels.update(part.strip() for part in raw.split(",") if part.strip())
        start = query.get("start", [None])[0]
        end = query.get("end", [None])[0]
        start_dt = datetime.fromisoformat(start.replace("Z", "+00:00")) if start else None
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00")) if end else None
        selected = []
        for sample in samples:
            if channels and sample["name"] not in channels:
                continue
            at = datetime.fromisoformat(sample["recorded_at"])
            if start_dt and at < start_dt:
                continue
            if end_dt and at > end_dt:
                continue
            selected.append(sample)
        selected.sort(key=lambda item: (item["recorded_at"], item["measurement_id"]))
        payload = {
            "contract": "ari_sofar_local_acquisition_history_v1",
            "read_only": True,
            "physical_write_capability": False,
            "viewer_source": "local_acquisition_history",
            "online": True,
            "device_id": device_id,
            "enabled": True,
            "start": start,
            "end": end,
            "channels": sorted(channels) or None,
            "limit": int(query.get("limit", ["2000"])[0]),
            "after": None,
            "next_after": None,
            "has_more": False,
            "count": len(selected),
            "samples": selected,
            "retention": {"retention_hours": 48.0, "max_rows": 4000000,
                          "prune_interval_s": 60.0},
            "storage": {"measurement_rows": 12345, "block_rows": 1234,
                        "cycle_rows": 100, "db_bytes": 1048576},
        }
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(payload))
    page.route(f"**/api/v1/devices/{device_id}/local-history*", handler)


def _open(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").first.wait_for(state="attached", timeout=20000)
    page.locator("#footer-cycle").get_by_text("ARI SYNTHETIC", exact=False).wait_for(
        timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)
    page.locator("[data-battery-comparison]").wait_for(state="visible", timeout=15000)
    page.locator("[data-battery-comparison] [data-battery-pair=soc] "
                 "[data-battery-side=bms] strong").get_by_text("76", exact=False).wait_for(
                     timeout=15000)


def test_battery_panel_inverter_bms_comparison_and_integrated_energy(
        persistent_service, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        _install_local_history_route(page, persistent_service["samples"])
        _open(page, persistent_service)
        comparison = page.locator("#battery-measurements [data-battery-comparison]")
        assert comparison.is_visible()
        # Existing Battery panel structure remains present.
        assert page.locator("#battery-measurements .phase-group").count() == 2
        assert page.locator("#battery-measurements .soc-indicator").count() == 1
        for key in ("soc", "dsoc", "voltage", "current", "power",
                    "temperature", "soh", "capacity"):
            assert comparison.locator(
                f'[data-battery-pair="{key}"] [data-battery-side="inverter"]').count() == 1
            assert comparison.locator(
                f'[data-battery-pair="{key}"] [data-battery-side="bms"]').count() == 1
        # Same-snapshot SOC difference and BMS capacity raw unresolved unit.
        dsoc = comparison.locator(
            '[data-battery-pair="dsoc"] [data-battery-side="bms"]')
        assert "8.00" in dsoc.locator("strong").inner_text()
        assert dsoc.locator(".unit").inner_text() == "pp"
        assert "*" in dsoc.locator(".measurement-indicator").inner_text()
        soh = comparison.locator(
            '[data-battery-pair="soh"] [data-battery-side="bms"]')
        assert "100" in soh.locator("strong").inner_text()
        assert soh.locator(".unit").inner_text() == "%"
        capacity = comparison.locator(
            '[data-battery-pair="capacity"] [data-battery-side="bms"]')
        assert capacity.locator("strong").inner_text() == "73"
        assert capacity.locator(".unit").inner_text() == "raw"
        assert "†" in capacity.locator(".measurement-indicator").inner_text()
        assert "unresolved" in capacity.locator("strong").get_attribute("title").lower()
        # BMS power is an explicitly marked V×I candidate, not a BMS measurement.
        power = comparison.locator(
            '[data-battery-pair="power"] [data-battery-side="bms"]')
        assert "91" in power.locator("strong").inner_text()
        power_title = power.locator("strong").get_attribute("title").lower()
        assert "candidate" in power_title and "not a bms power measurement" in power_title
        # BMS values carry unverified-source qualification; local integration
        # is separate from device counters.
        assert "†" in comparison.locator(
            '[data-battery-pair="voltage"] [data-battery-side="bms"] '
            '.measurement-indicator').inner_text()
        energy = comparison.locator(".battery-energy")
        assert "not device counters" in energy.inner_text()
        assert "51.5" in energy.locator('[data-battery-energy="echg"] strong').inner_text()
        assert "51.5" in energy.locator('[data-battery-energy="enet"] strong').inner_text()
        meta = comparison.locator("[data-battery-comparison-meta]").inner_text()
        assert "Recorded" in meta and "fresh snapshots" in meta and "Omarchy SQLite" in meta
        assert "retention 48 h" in meta
        comparison_note = comparison.locator(".battery-comparison-note")
        assert "device-reported energy counters" in comparison_note.inner_text().lower()
        assert comparison_note.evaluate("e => e.tagName === 'DETAILS' && !e.open")
        assert not errors, errors
        page.close()
        browser.close()


def build_labor_samples():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    samples = []
    counter = 3000
    raw_block = [983, 526, 60, 23, 99, 100, 0, 0]
    for index in range(10):
        at = now - timedelta(seconds=9 - index)
        sequence = 100 + index
        values = [
            ("battery1_soc", 99.0, "%", "battery", [99]),
            ("battery1_voltage", 405.7, "V", "battery", [4057]),
            ("battery1_current", 0.03, "A", "battery", [3]),
            ("battery1_power", 10.0, "W", "battery", [1]),
            ("battery1_temperature", 23.0, "°C", "battery", [23]),
            ("battery1_soh", 100.0, "%", "battery", [100]),
            ("bms_soc", 99.0, "%", "bms_realtime", [99]),
            ("bms_soh", 100.0, "%", "bms_realtime", [100]),
            ("bms_total_voltage", 52.6, "V", "bms_realtime", [526]),
            ("bms_total_current", 0.6, "A", "bms_realtime", [60]),
            ("bms_cell_average_temperature", 23.0, "°C", "bms_realtime", [23]),
            ("bms_realtime_capacity", 98.3, "raw", "bms_realtime", [983]),
        ]
        for channel, value, unit, block, raw in values:
            counter += 1
            sample = _local_sample(
                counter, sequence, channel, value, unit, at,
                block=block, semantic=("documented_unverified"
                                       if block == "bms_realtime" else
                                       "provisional"),
                sign="unresolved" if channel == "bms_total_current" else
                "not_applicable", raw=raw)
            if block == "bms_realtime":
                sample["raw_words"] = list(raw_block)
                sample["raw_integer"] = raw[0]
                sample["firmware_scaling_profile"] = "V112351"
                sample["firmware_scaling_status"] = "firmware_verified_static"
                sample["firmware_scale"] = {
                    "bms_realtime_capacity": 0.1,
                    "bms_total_voltage": 0.1,
                    "bms_total_current": 0.01,
                    "bms_cell_average_temperature": 1.0,
                    "bms_soc": 1.0, "bms_soh": 1.0,
                }[channel]
                if channel == "bms_realtime_capacity":
                    sample["unit_status"] = "unresolved"
            samples.append(sample)
    for label, value in [
        ("integrated_battery_charge_wh", 7.5),
        ("integrated_battery_discharge_wh", 0.0),
        ("integrated_battery_net_wh", 7.5),
    ]:
        counter += 1
        samples.append(_local_sample(
            counter, 200, label, value, "Wh", now - timedelta(seconds=2),
            block="integrated_energy_counters", semantic="calculated",
            sign="not_applicable", outcome="derived",
            quality="derived_integration", raw=None,
            source="local_acquisition_integration"))
    return samples


@pytest.fixture
def labor_persistent_service(tmp_path):
    database = tmp_path / "labor-persistent.sqlite"
    device, catalogue = build_ari_database(
        database, device_id="inverter_lab", name="LABOR SYNTHETIC",
        firmware="V112351", protocol_version="01.08")
    samples = build_labor_samples()
    app = create_app(Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                              (device,)), {device.id: catalogue}, database,
                     start_workers=False)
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
           "samples": samples}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_labor_battery_comparison_uses_shared_local_history_and_integrated_energy(
        labor_persistent_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("request", lambda request: requests.append(request.url))
        _install_local_history_route(
            page, labor_persistent_service["samples"],
            device_id="inverter_lab")
        page.goto(labor_persistent_service["url"])
        page.locator("#device-select option").first.wait_for(
            state="attached", timeout=20000)
        page.locator("#footer-cycle").get_by_text(
            "LABOR SYNTHETIC", exact=False).wait_for(timeout=20000)
        page.locator("#history-plot circle").first.wait_for(timeout=15000)
        page.locator("[data-battery-comparison]").wait_for(
            state="visible", timeout=15000)
        comparison = page.locator(
            "#battery-measurements [data-battery-comparison]")
        comparison.locator(
            '[data-battery-pair="temperature"] [data-battery-side="bms"] strong'
        ).get_by_text("23", exact=False).wait_for(timeout=15000)
        temperature = comparison.locator(
            '[data-battery-pair="temperature"] [data-battery-side="bms"]')
        assert "23" in temperature.locator("strong").inner_text()
        assert "2.3" not in temperature.locator("strong").inner_text()
        current = comparison.locator(
            '[data-battery-pair="current"] [data-battery-side="bms"]')
        assert "0.6" in current.locator("strong").inner_text()
        capacity = comparison.locator(
            '[data-battery-pair="capacity"] [data-battery-side="bms"]')
        assert "98.3" in capacity.locator("strong").inner_text()
        assert capacity.locator(".unit").inner_text() == "raw"
        capacity_title = capacity.locator("strong").get_attribute("title")
        assert "raw 983" in capacity_title.lower()
        assert "unresolved" in capacity_title.lower()
        power = comparison.locator(
            '[data-battery-pair="power"] [data-battery-side="bms"]')
        assert power.locator("strong").inner_text() == "+32"
        assert "candidate" in power.locator("strong").get_attribute(
            "title").lower()
        energy = comparison.locator(".battery-energy")
        assert "7.5" in energy.locator(
            '[data-battery-energy="echg"] strong').inner_text()
        meta = comparison.locator(
            "[data-battery-comparison-meta]").inner_text()
        assert "Recorded" in meta and "fresh snapshots" in meta
        assert "Viewer SQLite" not in meta and "diagnostics_bms" not in meta
        note = comparison.locator(
            ".battery-comparison-note p").text_content().lower()
        assert "firmware-specific" in note
        assert "shared local-acquisition" in note
        assert not any("/auxiliary/snapshots" in url for url in requests)
        assert any(
            "/devices/inverter_lab/local-history" in url and
            "include_raw=1" in url for url in requests)
        assert not errors, errors
        page.close()
        browser.close()


def test_history_panel_persistent_omarchy_bounds_and_offline_gap(
        persistent_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        _install_local_history_route(page, persistent_service["samples"])
        _open(page, persistent_service)
        page.locator("#history-window").select_option("3600")
        page.locator("#history-group").select_option("omarchy")
        page.wait_for_timeout(500)
        page.locator("#history-fields button[data-field=SOC]").click()
        page.wait_for_timeout(800)
        meta = page.locator("#history-persistent-meta")
        assert meta.is_visible()
        meta_text = meta.inner_text()
        assert "Omarchy local SQLite" in meta_text
        assert "independent of Workstation" in meta_text
        assert "gap(s)" in meta_text and "% of selected window" in meta_text
        assert "48 h" in meta_text and "4,000,000 rows" in meta_text
        assert "UTC" in meta_text
        # SOC overlay: inverter and BMS are visually distinguished; BMS trace
        # is dashed and explicitly qualified.
        assert page.locator("#history-plot [data-series='battery1_soc']").count() > 0
        bms = page.locator("#history-plot [data-series='bms_soc']").first
        assert bms.count() == 1
        assert bms.get_attribute("data-series-kind") == "bms"
        trace = page.locator("#history-plot .history-signal-trace[data-series='bms_soc']")
        assert trace.get_attribute("stroke-dasharray") == "5 3"
        legend = page.locator("#history-legend").inner_text()
        assert "Inverter SOC" in legend and "BMS SOC" in legend
        assert "†" in legend
        # Gap across the offline-style interval is explicit, never bridged.
        assert page.locator("#history-plot .history-gap").count() > 0
        # Select a local raw sample: inspector shows persistent provenance/raw
        # words and does not query the production measurement tables.
        page.locator("#history-plot [data-series='bms_soc']").last.click(force=True)
        page.locator("#sample-summary").get_by_text("Recorded timestamp (UTC)",
                                                    exact=False).wait_for(timeout=10000)
        details = page.locator("#sample-details").text_content()
        assert "Persistent Omarchy local acquisition SQLite" in details
        assert "documented_unverified" in details
        assert "Original words" in details and "Boundary" in details
        # Derived SOC difference is marked calculated and uses paired snapshots.
        page.locator("#history-fields button[data-field=DSOC]").click()
        page.wait_for_timeout(500)
        dsoc = page.locator(
            "#history-plot .history-sample-point[data-series='derived_soc_difference']").first
        dsoc.wait_for(timeout=10000)
        dsoc_legend = page.locator("#history-legend").inner_text()
        assert "BMS − inverter SOC" in dsoc_legend and "*" in dsoc_legend
        # BMS power overlay is an estimated/calculated candidate, never a raw
        # BMS power measurement.
        page.locator("#history-fields button[data-field=P]").click()
        page.wait_for_timeout(500)
        candidate = page.locator(
            "#history-plot .history-sample-point[data-series='derived_bms_power_candidate']").first
        candidate.wait_for(timeout=10000)
        assert candidate.get_attribute("data-origin") == "estimated"
        assert "candidate" in page.locator("#history-legend").inner_text().lower()
        # Locally integrated energy is a separate series from device counters.
        page.locator("#history-fields button[data-field=ECHG]").click()
        page.wait_for_timeout(500)
        integrated = page.locator(
            "#history-plot .history-sample-point[data-series='integrated_battery_charge_wh']").first
        integrated.wait_for(timeout=10000)
        assert "Wh" in page.locator("#chart-scale").inner_text()
        assert "Locally integrated charge" in page.locator("#history-legend").inner_text()
        # Existing device-counter group remains unchanged and separate.
        page.locator("#history-group").select_option("counters")
        page.wait_for_timeout(300)
        assert page.locator("#history-persistent-meta").is_hidden()
        assert page.locator("#energy-meta").is_visible()
        assert not errors, errors
        page.close()
        browser.close()
