"""Browser acceptance for diagnostic mask-unsupported Labor phase power."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

ROOT = Path(__file__).parents[1]


class DiagnosticTransport:
    """Synthetic Labor-like AC block: phase P present, mask bits clear."""
    def read_holding_registers(self, address, count):
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0, 49944, 25356, 24895]  # observed Labor mask
            words[4] = 5000                      # 0x0484 frequency
            words[5] = 30                        # 0x0485 total P
            words[13] = 2300                     # 0x048D L1 voltage
            words[14] = 200                      # 0x048E L1 current
            words[15] = 30                       # 0x048F L1 P (unsupported)
            words[24] = 2290                     # 0x0498 L2 voltage
            words[25] = 200                      # 0x0499 L2 current
            words[26] = 10                       # 0x049A L2 P (unsupported)
            words[35] = 2310                     # 0x04A3 L3 voltage
            words[36] = 200                      # 0x04A4 L3 current
            words[37] = 0xFFF6                   # 0x04A5 L3 P (unsupported)
        return words

    def disconnect(self):
        pass


def build_database(path):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="synthetic_labor", name="SYNTHETIC LABOR",
                     address="SET_LOCALLY", catalogue="sofar_hyd_g3_v05")
    store = Store(path)
    start = datetime.now(timezone.utc) - timedelta(seconds=20)
    for index in range(4):
        before = datetime.now(timezone.utc)
        cycle_id, _, _ = acquire_cycle(device, DiagnosticTransport(), catalogue, store)
        after = datetime.now(timezone.utc)
        # Move the stored cycle/block times into a short deterministic window.
        at = start + timedelta(seconds=index)
        with store.db:
            store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                             (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE measurements SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
    store.close()
    return device, catalogue


@pytest.fixture
def diagnostic_service(tmp_path):
    database = tmp_path / "diagnostic-browser.sqlite"
    device, catalogue = build_database(database)
    second = replace(device, id="synthetic_other", name="SYNTHETIC OTHER")
    app = create_app(Settings(str(database), "", (device, second)),
                     {device.id: catalogue, second.id: catalogue},
                     database, start_workers=False)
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
    assert ready.wait(5)
    yield f"http://127.0.0.1:{result['port']}/", device.id
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_browser_diagnostic_labor_phase_power(diagnostic_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id = diagnostic_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.add_init_script(
            "try{localStorage.setItem('ari-sofar-viewer-theme', 'instrument')}catch(e){}")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC LABOR").wait_for(
            timeout=8000)
        page.wait_for_timeout(700)
        page.evaluate("""async id => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(`/api/v1/devices/${id}/latest`)).json();
          measurements.renderMeasurements(snapshot, {id}, {fresh: true});
        }""", device_id)

        l1 = page.locator("td[data-channel=inverter_active_power_l1]")
        l2 = page.locator("td[data-channel=inverter_active_power_l2]")
        l3 = page.locator("td[data-channel=inverter_active_power_l3]")
        assert l1.get_attribute("data-diagnostic") == "true"
        assert "30" in l1.inner_text() and "†" in l1.inner_text()
        assert "10" in l2.inner_text() and "†" in l2.inner_text()
        assert "-10" in l3.inner_text() and "†" in l3.inner_text()
        assert page.locator(".diagnostic-badge").count() == 0
        assert l1.locator(".measurement-indicator").get_attribute("tabindex") == "0"
        assert l1.locator(".measurement-indicator").get_attribute("aria-label").find(
            "Diagnostic") >= 0
        # Diagnostic active power keeps the ordinary positive/negative sign
        # colours and its ordinary quantity bar colours.
        assert l1.locator("strong").evaluate("e => getComputedStyle(e).color") == \
            "rgb(255, 83, 72)"
        assert l3.locator("strong").evaluate("e => getComputedStyle(e).color") == \
            "rgb(43, 255, 136)"

        pf = page.locator("td[data-channel=inverter_calculated_pf_l1]")
        n = page.locator("td[data-channel=inverter_non_active_power_l1]")
        assert pf.get_attribute("data-diagnostic") == "true"
        assert n.get_attribute("data-diagnostic") == "true"
        assert "*†" in pf.locator(".measurement-indicator").inner_text()
        assert "*†" in n.locator(".measurement-indicator").inner_text()
        assert "PF = P / S" in pf.locator("strong").get_attribute("title")
        assert "N = √(S² − P²)" in n.locator("strong").get_attribute("title")
        assert pf.locator("strong").evaluate("e => getComputedStyle(e).color") == \
            "rgb(166, 205, 188)"
        assert n.locator("strong").evaluate("e => getComputedStyle(e).color") == \
            "rgb(166, 205, 188)"
        pf_level = pf.locator(".meter-level.pos").evaluate(
            "e => getComputedStyle(e).backgroundColor")
        assert pf_level == "rgb(166, 205, 188)"

        # A mask-unsupported reactive register must remain hidden.
        q = page.locator("td[data-channel=inverter_reactive_power_l1]")
        assert "—" in q.inner_text()
        assert q.get_attribute("data-diagnostic") != "true"
        assert q.locator(".measurement-indicator").inner_text() == ""

        energy_api = page.evaluate("""async id => {
          const end = new Date(), start = new Date(end.getTime() - 300000);
          const response = await fetch(`/api/v1/devices/${id}/energy?` +
            new URLSearchParams({channel: "inverter_active_power_l1",
              start: start.toISOString(), end: end.toISOString()}));
          return {status: response.status, body: await response.json()};
        }""", device_id)
        assert energy_api["status"] == 200
        assert energy_api["body"]["status"] == "diagnostic_only_not_energy_eligible"
        assert energy_api["body"]["net_kwh"] is None

        page.locator("#history-fields button[data-field=P]").click()
        page.locator("#history-plot circle").first.wait_for(timeout=8000)
        scale = page.locator("#chart-scale").inner_text()
        assert "†" in scale and "diagnostic source" in scale
        assert "DIAGNOSTIC" not in scale
        # Diagnostic phase power keeps a visible dashed marking in the step trace.
        assert page.locator(".history-signal-trace[data-diagnostic=true]").count() > 0
        page.locator("#energy-summary table").wait_for(timeout=8000)
        energy_text = page.locator("#energy-summary").inner_text()
        assert "Total" in energy_text
        assert "L1" not in energy_text
        assert "L2" not in energy_text
        assert "L3" not in energy_text
        page.screenshot(path="/tmp/opencode/v062-diagnostic-labor-synthetic.png",
                        full_page=True)
        assert not errors
        browser.close()
