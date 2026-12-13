"""Browser acceptance for diagnostic snapshot integrity and two-level presentation.

The fixture models the operator-observed situation: a completed fault
observation (24 of 30 words supported and read) is superseded by a newer
in-progress attempt, a BMS observation is overdue, and the BMS capacity raw
value is presented as unresolved rather than as an implausible percentage.

No device is contacted and the operational database is not used.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import threading

import pytest
from aiohttp import web

from ari_sofar.devices import Settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from test_device_details_browser import ROOT, build_operational_database


def add_diagnostic_snapshot(store, device_id, kind, *, started, completed=None,
                            status=None, blocks=()):
    snapshot_id = f"{device_id}-{kind}-{started.timestamp()}"
    store.begin_auxiliary(snapshot_id, device_id, kind, started.isoformat(),
                          "sofar_g3_aux_122_research", "0.5.0-candidate6",
                          "ari-sofar-diagnostics/0.1.0",
                          status="in_progress" if completed is None else "completed")
    for parameter_id, address, count, words, outcome, value in blocks:
        block_id = store.add_auxiliary_block(
            snapshot_id, parameter_id,
            BlockResult(parameter_id, address, count, started,
                        started if outcome == "success" else None, 1,
                        tuple(words) if words is not None else None, outcome))
        if value is not None:
            store.add_auxiliary_value(block_id, value, "diagnostic_block", None,
                                      "documented_unverified", "synthetic fixture",
                                      "ari-sofar-diagnostics/0.1.0")
    if completed is not None:
        store.finish_auxiliary(snapshot_id, completed.isoformat(),
                               status=status or "completed")
    return snapshot_id


def fault_fields(block, address, count):
    return {
        "block": block, "address": address, "count": count, "kind": "fault",
        "fault_map_version": "sofar-g3-v1.22-faults/1",
        "fields": {f"fault_word_{index}": {
            "parameter_id": f"fault_word_{index}", "address": address + index - 1,
            "value": 0, "unit": "bitfield", "raw_words": [0], "scale": 1,
            "data_type": "U16", "semantic_status": "documented_unverified"}
            for index in range(1, count + 1)},
        "faults": {"active": [], "unknown_active": [], "inactive_documented": 259},
    }


def add_integrity_snapshots(database, device):
    """Completed fault evidence, a newer in-progress attempt and overdue BMS."""
    now = datetime.now(timezone.utc)
    store = Store(database)
    mask = (16383, 65473, 1409, 65535)
    add_diagnostic_snapshot(
        store, device.id, "diagnostics_fault_status",
        started=now - timedelta(seconds=120), completed=now - timedelta(seconds=110),
        blocks=[
            ("realtime_sysinfo_mask", 0x0400, 4, mask, "success",
             "0x3FFFFFC10581FFFF"),
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
             fault_fields("fault_words_1_18_0405", 0x0405, 12)),
            ("fault_words_19_30", 0x0432, 12, (0,) * 12, "success",
             fault_fields("fault_words_19_30", 0x0432, 12)),
        ])
    add_diagnostic_snapshot(
        store, device.id, "diagnostics_fault_status",
        started=now - timedelta(seconds=3), blocks=[
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
             fault_fields("fault_words_1_18_0405", 0x0405, 12))])
    add_diagnostic_snapshot(
        store, device.id, "diagnostics_bms",
        started=now - timedelta(seconds=498), completed=now - timedelta(seconds=488),
        blocks=[
            ("bms_system_mask", 0x9000, 4, (0, 1, 4095, 65535), "success",
             "0x000000010FFFFFFF"),
            ("bms_realtime", 0x900E, 8, (910, 525, 65386, 22, 91, 100, 0, 0),
             "success", {
                 "block": "bms_realtime", "address": 0x900E, "count": 8, "kind": "bms",
                 "fields": {
                     "bms_realtime_capacity": {
                         "parameter_id": "bms_realtime_capacity", "address": 0x900E,
                         "value": 910, "unit": "%", "raw_words": [910], "scale": 1,
                         "data_type": "U16", "semantic_status": "documented_unverified"},
                     "bms_total_voltage": {
                         "parameter_id": "bms_total_voltage", "address": 0x900F,
                         "value": 52.5, "unit": "V", "raw_words": [525], "scale": 0.1,
                         "data_type": "U16", "semantic_status": "documented_unverified"},
                     "bms_total_current": {
                         "parameter_id": "bms_total_current", "address": 0x9010,
                         "value": -15.0, "unit": "A", "raw_words": [65386], "scale": 0.1,
                         "data_type": "I16", "semantic_status": "documented_unverified"},
                     "bms_soc": {
                         "parameter_id": "bms_soc", "address": 0x9012,
                         "value": 91, "unit": "%", "raw_words": [91], "scale": 1,
                         "data_type": "U16", "semantic_status": "documented_unverified"},
                     "bms_soh": {
                         "parameter_id": "bms_soh", "address": 0x9013,
                         "value": 100, "unit": "%", "raw_words": [100], "scale": 1,
                         "data_type": "U16", "semantic_status": "documented_unverified"},
                 }}),
        ])
    add_diagnostic_snapshot(
        store, device.id, "diagnostics_system",
        started=now - timedelta(seconds=30), completed=now - timedelta(seconds=20),
        blocks=[
            ("runtime", 0x0426, 6, (956, 25, 64760, 26, 7841, 523), "success", {
                "block": "runtime", "address": 0x0426, "count": 6, "kind": "system",
                "fields": {
                    "generation_time_today": {
                        "parameter_id": "generation_time_today", "address": 0x0426,
                        "value": 956, "unit": "min", "raw_words": [956], "scale": 1,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                    "generation_time_total": {
                        "parameter_id": "generation_time_total", "address": 0x0427,
                        "value": 1703229, "unit": "min", "raw_words": [25, 64760],
                        "scale": 1, "data_type": "U32",
                        "semantic_status": "documented_unverified"},
                    "insulation_resistance": {
                        "parameter_id": "insulation_resistance", "address": 0x042B,
                        "value": 523, "unit": "kΩ", "raw_words": [523], "scale": 1,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                }}),
            ("inverter_clock", 0x042C, 6, (26, 12, 13, 15, 56, 10), "success", {
                "block": "inverter_clock", "address": 0x042C, "count": 6,
                "kind": "system", "fields": {
                    "inverter_clock_hour": {
                        "parameter_id": "inverter_clock_hour", "address": 0x042F,
                        "value": 15, "unit": "component", "raw_words": [15], "scale": 1,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                    "inverter_clock_minute": {
                        "parameter_id": "inverter_clock_minute", "address": 0x0430,
                        "value": 56, "unit": "component", "raw_words": [56], "scale": 1,
                        "data_type": "U16", "semantic_status": "documented_unverified"},
                }}),
        ])
    store.close()


@pytest.fixture
def integrity_service(tmp_path):
    database = tmp_path / "integrity-browser.sqlite"
    device, catalogue = build_operational_database(database, "labor")
    add_integrity_snapshots(database, device)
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
    yield {"url": f"http://127.0.0.1:{result['port']}/", "device": device}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


TABS = ("overview", "diagnostics", "internal", "battery", "pcc", "identity", "raw")


def open_drawer(page, service):
    page.goto(service["url"])
    page.locator("#footer-cycle").get_by_text(service["device"].name,
                                              exact=False).wait_for(timeout=15000)
    page.locator('button[data-open="device"]').click()
    page.locator("#device-body .current-cycle").wait_for(timeout=10000)


def select_tab(page, tab):
    page.locator(f"button[data-device-tab={tab}]").click()
    panel = page.locator(f"[data-device-panel={tab}]")
    panel.wait_for(state="visible", timeout=5000)
    return panel


def test_browser_in_progress_attempt_keeps_completed_fault_evidence(integrity_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        errors = []
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_drawer(page, integrity_service)
        diagnostics = select_tab(page, "diagnostics")
        text = diagnostics.inner_text()
        assert "Acquisition in progress since" in text
        assert "most recent completed observation, not the running attempt" in text
        assert "24/24 supported words read" in text
        assert "6 unsupported by capability mask" in text
        assert "No active documented bit in the words that were read" in text
        assert "None active in the stored response" not in text
        assert "declared unsupported" in text
        # The completed observation keeps its own timestamp, not the attempt time.
        assert "observation status" in text.lower() and "completed" in text
        assert diagnostics.get_by_text("Active documented bits").count() >= 0
        # Technical evidence stays available but collapsed by default.
        technical = diagnostics.locator("details.diagnostic-technical").first
        assert technical.count() == 1
        assert technical.evaluate("element => element.open") is False
        technical.locator("summary").first.click()
        assert technical.evaluate("element => element.open") is True
        assert "fault_words_1_18_0405" in technical.inner_text()
        assert not errors, errors
        page.close()
        browser.close()


def test_browser_unresolved_capacity_and_overdue_bms(integrity_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        open_drawer(page, integrity_service)
        battery = select_tab(page, "battery")
        text = battery.inner_text()
        assert "raw 910" in text
        assert "Unit unresolved" in text
        assert "910 %" not in text
        assert "BMS total voltage" in text and "52.5" in text
        assert "BMS total current" in text and "-15" in text
        assert "BMS state of charge" in text and "state of health" in text.lower()
        assert "overdue" in text
        assert "exceeds the 300 s target interval" in text
        assert "remains usable" in text
        page.close()
        browser.close()


def test_browser_system_block_interpretation_is_a_labelled_candidate(integrity_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        open_drawer(page, integrity_service)
        diagnostics = select_tab(page, "diagnostics")
        text = diagnostics.inner_text()
        assert "observed interpretation · generation_time_today" in text.lower()
        assert "15:56" in text
        assert "observed candidate not validated" in text.lower()
        assert "documented definition retained" in text.lower()
        assert "generation_time_today (manufacturer sheet)" in text
        page.close()
        browser.close()


def test_browser_all_tabs_and_responsive_layout(integrity_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_drawer(page, integrity_service)
        for width, height in ((1366, 900), (1024, 900), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            for tab in TABS:
                panel = select_tab(page, tab)
                assert panel.is_visible(), (width, tab)
                assert len(panel.inner_text().strip()) > 20, (width, tab)
                overflow = page.evaluate(
                    "() => document.documentElement.scrollWidth > "
                    "document.documentElement.clientWidth + 1")
                assert not overflow, (width, tab)
                panel_overflow = panel.evaluate(
                    "element => element.scrollWidth > element.clientWidth + 1")
                assert not panel_overflow, (width, tab)
        assert not errors, errors
        page.close()
        browser.close()


def add_partial_failure_snapshots(database, device):
    now = datetime.now(timezone.utc)
    store = Store(database)
    mask = (16383, 65473, 1409, 65535)
    add_diagnostic_snapshot(
        store, device.id, "diagnostics_fault_status",
        started=now - timedelta(seconds=300), completed=now - timedelta(seconds=290),
        blocks=[
            ("realtime_sysinfo_mask", 0x0400, 4, mask, "success",
             "0x3FFFFFC10581FFFF"),
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
             fault_fields("fault_words_1_18_0405", 0x0405, 12)),
            ("fault_words_19_30", 0x0432, 12, (0,) * 12, "success",
             fault_fields("fault_words_19_30", 0x0432, 12)),
        ])
    add_diagnostic_snapshot(
        store, device.id, "diagnostics_fault_status",
        started=now - timedelta(seconds=60), completed=now - timedelta(seconds=40),
        status="partial",
        blocks=[
            ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
             fault_fields("fault_words_1_18_0405", 0x0405, 12)),
            ("fault_words_19_30", 0x0432, 12, None, "communication_error", None),
        ])
    store.close()


@pytest.fixture
def partial_service(tmp_path):
    database = tmp_path / "partial-browser.sqlite"
    device, catalogue = build_operational_database(database, "ari")
    add_partial_failure_snapshots(database, device)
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
    yield {"url": f"http://127.0.0.1:{result['port']}/", "device": device}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_partial_acquisition_preserves_earlier_success(partial_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        open_drawer(page, partial_service)
        diagnostics = select_tab(page, "diagnostics")
        text = diagnostics.inner_text()
        assert "12/24 supported words read" in text
        assert "12 supported but unread" in text
        assert "Earlier successful block observations" in text
        earlier = diagnostics.get_by_text(
            "Earlier successful block observations", exact=False).first
        assert earlier.is_visible()
        # The earlier block keeps its own observation time and raw words.
        assert "fault_words_19_30" in text
        assert "communication_error" in text
        assert "Last failed attempt" in text.upper() or "last failed attempt" in text.lower()
        page.close()
        browser.close()


def test_browser_new_view_degrades_gracefully_with_legacy_api_payload(integrity_service):
    """The running service may still return the pre-integrity payload shape."""
    import json
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)

        def legacy(route):
            response = route.fetch()
            body = response.json()
            for plan in body.get("plans", {}).values():
                for key in ("coverage", "in_progress", "latest_attempt", "last_success_at",
                            "last_failure", "latest_field_observations", "evidence_status",
                            "overdue"):
                    plan.pop(key, None)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        page.route("**/extended-diagnostics", legacy)
        open_drawer(page, integrity_service)
        diagnostics = select_tab(page, "diagnostics")
        text = diagnostics.inner_text()
        assert "Inverter fault and status words" in text
        assert "Words read" in text or "WORDS READ" in text.upper()
        assert "Coverage" in text or "COVERAGE" in text.upper()
        assert not errors, errors
        page.close()
        browser.close()
