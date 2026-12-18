"""Browser acceptance for the signed AC LOAD / EPS main-instrument panel.

Synthetic/offline fixture: two devices use the v0.6.0 catalogue with existing
signed LOAD measurements; no device or gateway is contacted.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from pathlib import Path

ROOT = Path(__file__).parents[1]
V06 = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")


def mask_words(base, addresses):
    value = 0
    for address in addresses:
        value |= 1 << (address - base)
    return tuple((value >> shift) & 0xFFFF for shift in (48, 32, 16, 0))


class LoadDisplayTransport:
    def __init__(self, values, supported):
        self.values = values
        self.mask = mask_words(
            0x0500, [0x0500, 0x0501, 0x0502, 0x0503, *supported])

    def read_holding_registers(self, address, count):
        if address == 0x0480:
            words = [0] * count
            words[:4] = [0xFFFF] * 4
            words[0x04AF - 0x0480] = 10  # unsigned 0x04AF system load
            return words
        if address in (0x0584, 0x0604):
            return [0] * count
        if address == 0x0500:
            return list(self.mask)
        if address in self.values:
            return [self.values[address] & 0xFFFF][:count]
        return [0] * count

    def disconnect(self):
        pass


def build_load_database(path):
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    ari = replace(base, id="inverter_home", name="ARI LOAD SYNTHETIC",
                  catalogue="sofar_hyd_g3_v06", address="SET_LOCALLY",
                  enabled=True, diagnostics_policy="disabled",
                  state_policy="disabled", dc_bus_policy="disabled")
    labor = replace(ari, id="inverter_lab", name="Labor LOAD SYNTHETIC")
    store = Store(path)
    now = datetime.now(timezone.utc)
    for index in range(6):
        at = now - timedelta(seconds=8 - index)
        cases = (
            (ari, {0x0504: 13, 0x050C: 5, 0x0514: 0xFFFE, 0x051C: 9},
             [0x0504, 0x050C, 0x0514, 0x051C]),
            (labor, {0x0504: 0xFFFB, 0x050C: 1, 0x0514: 0},
             [0x0504, 0x050C, 0x0514]),
        )
        for device, values, supported in cases:
            cycle_id, _, _ = acquire_cycle(
                device, LoadDisplayTransport(values, supported), V06, store)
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
    store.close()
    return ari, labor


@pytest.fixture
def load_display_service(tmp_path):
    database = tmp_path / "load-display.sqlite"
    ari, labor = build_load_database(database)
    app = create_app(Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                              (ari, labor)),
                     {ari.id: V06, labor.id: V06}, database, start_workers=False)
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
    yield {"url": f"http://127.0.0.1:{result['port']}/",
           "ari": ari, "labor": labor}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def _open(page, service):
    page.add_init_script(
        "try{localStorage.setItem('ari-sofar-viewer-theme', 'instrument')}catch(e){}")
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(
        state="attached", timeout=20000)
    page.locator("#footer-cycle").get_by_text(
        service["ari"].name, exact=False).wait_for(timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)


def _cell(page, channel):
    return page.locator(
        f'.ac-matrix[data-location="load"] td[data-channel="{channel}"]')


def test_load_panel_signed_values_bars_states_history_and_devices(load_display_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        try:
            _open(page, load_display_service)
            # AC LOAD / EPS is the third collapsible AC panel, after Grid (PCC).
            locations = page.locator("#ac-matrices > .ac-matrix").evaluate_all(
                "els => els.map(e => e.dataset.location)")
            assert locations == ["inverter", "pcc", "load"]
            headings = page.locator("#ac-matrices > .ac-matrix h2").all_inner_texts()
            assert headings == ["Inverter AC", "Grid (PCC)", "AC LOAD / EPS"]
            pcc_box = page.locator('.ac-matrix[data-location="pcc"]').bounding_box()
            load_box = page.locator('.ac-matrix[data-location="load"]').bounding_box()
            assert load_box["y"] > pcc_box["y"]
            assert abs(load_box["x"] - pcc_box["x"]) < 3
            assert page.locator('[data-workspace-panel="ac-load"]').is_visible()

            # ARI signed values are preserved; total is independently reported.
            expected = {
                "load_active_power_l1": "+50",
                "load_active_power_l2": "-20",
                "load_active_power_l3": "+90",
                "load_active_power_total": "+130",
            }
            for channel, text in expected.items():
                cell = _cell(page, channel)
                cell.locator("strong").wait_for(timeout=10000)
                assert cell.locator("strong").inner_text() == text, channel
                assert cell.get_attribute("data-capability") == "supported"
                assert cell.get_attribute("data-measurement-state") == "measured"
                assert cell.get_attribute("data-meter") == "signed"
                assert cell.locator(".cell-meter").count() == 1
                assert cell.locator(".meter-level.pos").count() == 1
                assert cell.locator(".meter-level.neg").count() == 1
            assert _cell(page, "load_active_power_l2").get_attribute(
                "data-sign") == "negative"
            assert _cell(page, "load_active_power_total").get_attribute(
                "data-sign") == "positive"
            total_title = _cell(page, "load_active_power_total").locator(
                "strong").get_attribute("title")
            assert "0x0504" in total_title and "0x04AF" in total_title
            assert "independent of calculated L1-L3 phase sum" in total_title
            assert "capability: supported" in total_title

            # Register-reported total remains independent from ΣP LOAD.
            page.locator("#ac-consistency-toggle").click()
            sums = page.locator("#phase-sums").inner_text()
            assert "ΣP LOAD" in sums and "ΔP LOAD" in sums
            assert "+120" in sums and "-10" in sums
            assert _cell(page, "load_active_power_total").locator(
                "strong").inner_text() == "+130"

            # Collapsible panel summary and independent collapse.
            toggle = page.locator('[data-workspace-toggle="ac-load"]')
            assert toggle.get_attribute("aria-expanded") == "true"
            toggle.click()
            page.wait_for_timeout(200)
            panel = page.locator('[data-workspace-panel="ac-load"]')
            assert panel.get_attribute("data-collapsed") == "true"
            assert panel.evaluate("e => e.getBoundingClientRect().height") < 40
            summary = page.locator('[data-panel-summary="ac-load"]')
            assert summary.is_visible()
            assert "+130" in summary.inner_text() and "W" in summary.inner_text()
            toggle.click()
            page.wait_for_timeout(200)
            assert panel.get_attribute("data-collapsed") == "false"

            # All four signed LOAD channels are available in History.
            page.locator("#history-window").select_option("120")
            page.locator("#history-group").select_option("load")
            page.wait_for_timeout(600)
            assert page.locator("#history-location").is_hidden()
            load_button = page.locator("#history-fields button[data-field=P]")
            assert load_button.is_enabled()
            assert "P(t)" in load_button.inner_text()
            phase_labels = page.locator("#history-phases label").evaluate_all(
                "els => els.map(e => ({phase: e.dataset.series, disabled: e.querySelector('input').disabled}))")
            assert [item["phase"] for item in phase_labels] == [
                "l1", "l2", "l3", "total"]
            assert all(not item["disabled"] for item in phase_labels)
            page.locator("#history-plot circle").first.wait_for(timeout=10000)
            assert page.locator("#history-plot circle").count() > 0
            assert "Signed AC LOAD" in page.locator("#chart-title").inner_text()

            # Labor: negative total, signed L1, zero L2 and mask-unsupported L3.
            page.locator("#device-select").select_option("inverter_lab")
            page.locator("#footer-cycle").get_by_text(
                load_display_service["labor"].name, exact=False).wait_for(
                    timeout=15000)
            page.wait_for_function(
                """() => document.querySelector(
                  '.ac-matrix[data-location="load"] td[data-channel="load_active_power_total"] strong')
                  ?.textContent === '-50'""", timeout=10000)
            assert _cell(page, "load_active_power_total").locator(
                "strong").inner_text() == "-50"
            assert _cell(page, "load_active_power_l1").locator(
                "strong").inner_text() == "+10"
            l2 = _cell(page, "load_active_power_l2")
            assert l2.locator("strong").inner_text() == "0"
            assert l2.get_attribute("data-measurement-state") == "zero"
            l3 = _cell(page, "load_active_power_l3")
            assert l3.locator("strong").inner_text() == "—"
            assert l3.get_attribute("data-capability") == "unsupported"
            assert l3.get_attribute("data-measurement-state") == "unsupported"
            l3_title = l3.locator("strong").get_attribute("title")
            assert "capability: unsupported" in l3_title
            assert "0x051C" in l3_title and "0x04AF" in l3_title
            assert l3.locator(".cell-meter").is_hidden()

            # Unavailable + stale distinction on the next refresh.
            def mutate(route):
                response = route.fetch()
                body = response.json()
                body["cycle"]["communication_outcome"] = "communication_error"
                body["measurements"] = [
                    item for item in body["measurements"]
                    if item["name"] != "load_active_power_l1"]
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(body))
            page.route("**/latest**", mutate)
            page.wait_for_function(
                """() => {
                  const cell = document.querySelector(
                    '.ac-matrix[data-location="load"] td[data-channel="load_active_power_l1"]');
                  return cell?.querySelector('strong')?.textContent === '—'
                    && cell?.dataset.stale === 'true'
                    && cell?.dataset.measurementState === 'unavailable'
                    && cell?.dataset.capability === 'supported';
                }""", timeout=12000)
            assert page.locator("#ac-stale").is_visible()
            assert all(_cell(page, channel).get_attribute("data-stale") == "true"
                       for channel in ("load_active_power_total",
                                       "load_active_power_l1",
                                       "load_active_power_l2"))
            assert not errors, errors
        finally:
            page.close()
            browser.close()
