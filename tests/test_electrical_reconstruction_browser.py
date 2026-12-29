"""Browser acceptance for v0.8.3 experimental reconstruction presentation.

Synthetic isolated SQLite evidence only; no operational device or service.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import sqlite3
import threading
from contextlib import contextmanager

from aiohttp import web
import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from nav_helpers import open_drawer
from test_diagnostic_browser import diagnostic_service  # noqa: F401

ROOT = Path(__file__).parents[1]
CATALOGUE_PATH = ROOT / "registers/sofar_hyd_g3_v03.toml"


def _i16(value):
    return value & 0xFFFF


class ReconstructionTransport:
    def __init__(self, catalogue, *, p_word=30, state=2):
        self.catalogue = catalogue
        self.p_word = p_word
        self.state = state

    def read_holding_registers(self, address, count):
        if address == 0x0480:
            words = [0] * count
            mask = (1 << 64) - 1
            for definition in self.catalogue.definitions:
                if "_reactive_power_" in definition.id and \
                        0 <= definition.address - 0x0480 < 64:
                    mask &= ~(1 << (definition.address - 0x0480))
            words[:4] = [(mask >> shift) & 0xFFFF for shift in (48, 32, 16, 0)]
            words[4] = 5000  # 50.00 Hz
            # L1: U=230 V, inverter I=2 A, P=300 W; PCC I=2 A, PCC P=300 W.
            words[13], words[14], words[15] = 2300, 200, _i16(self.p_word)
            words[18], words[19] = 200, _i16(self.p_word)
            # L2: U=229.5 V, inverter I=1 A; PCC I=1 A, P=200 W.
            words[24], words[25], words[26] = 2295, 100, _i16(20)
            words[29], words[30] = 100, _i16(20)
            # L3: U=231 V, inverter I=1.5 A; PCC I=1.5 A, P=150 W.
            words[35], words[36], words[37] = 2310, 150, _i16(15)
            words[40], words[41] = 150, _i16(15)
            return words
        if address == 0x0404:
            return [self.state]
        return [0] * count

    def disconnect(self):
        pass


def _build_database(path):
    catalogue = load_catalogue(CATALOGUE_PATH)
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="reconstructed_browser",
                     name="RECONSTRUCTED SYNTHETIC",
                     catalogue="sofar_hyd_g3_v03", address="SET_LOCALLY",
                     enabled=True)
    store = Store(path)
    now = datetime.now(timezone.utc)
    start = now - timedelta(seconds=40)
    for index, p_word in enumerate((30, 20, 46, 30)):
        cycle_id, _, _ = acquire_cycle(
            device, ReconstructionTransport(catalogue, p_word=p_word),
            catalogue, store)
        at = start + timedelta(seconds=index * 8)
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
    return device, catalogue


def _build_scheduled_database(path, schedule):
    catalogue = load_catalogue(CATALOGUE_PATH)
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="reconstructed_freshness",
                     name="RECONSTRUCTED SYNTHETIC",
                     catalogue="sofar_hyd_g3_v03", address="SET_LOCALLY",
                     enabled=True)
    store = Store(path)
    now = datetime.now(timezone.utc)
    max_offset = max(offset for offset, _ in schedule)
    start = now - timedelta(seconds=max_offset + 20)
    for offset, state in schedule:
        transport = ReconstructionTransport(
            catalogue, p_word=30, state=2 if state is None else state)
        kwargs = {"optional_schedulers": []} if state is None else {}
        cycle_id, _, _ = acquire_cycle(
            device, transport, catalogue, store, **kwargs)
        at = (start + timedelta(seconds=offset)).isoformat()
        with store.db:
            store.db.execute(
                "UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                (at, at, cycle_id))
            store.db.execute(
                "UPDATE blocks SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
            store.db.execute(
                "UPDATE measurements SET request_started_at=?,response_received_at=? "
                "WHERE cycle_id=?", (at, at, cycle_id))
    store.close()
    return device, catalogue, start


@contextmanager
def _running_service(database, device, catalogue):
    app = create_app(Settings(str(database), "", (device,)),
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
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    try:
        yield f"http://127.0.0.1:{result['port']}/", device.id
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)


@pytest.fixture
def reconstruction_service(tmp_path):
    database = tmp_path / "reconstruction-browser.sqlite"
    device, catalogue = _build_database(database)
    app = create_app(Settings(str(database), "", (device,)),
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
    yield f"http://127.0.0.1:{result['port']}/", device.id
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def _read_cell(page, channel):
    return page.evaluate("""channel => {
      const cell = document.querySelector(`td[data-channel="${channel}"]`);
      if (!cell) return null;
      const strong = cell.querySelector('strong');
      const marker = cell.querySelector('.measurement-indicator');
      return {text: strong.textContent,
        value: strong.textContent.replace(/[*†≈]/g, ''),
        symbol: marker ? marker.textContent : null,
        origin: cell.dataset.origin, qualification: cell.dataset.qualification,
        title: strong.title, markerTitle: marker ? marker.getAttribute('title') : null,
        markerAria: marker ? marker.getAttribute('aria-label') : ''};
    }""", channel)


def _open(page, service):
    url, device_id = service
    page.goto(url)
    page.locator("#device-select").select_option(device_id)
    page.locator("#footer-cycle").get_by_text(
        "RECONSTRUCTED SYNTHETIC", exact=False).wait_for(timeout=15000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)
    page.wait_for_timeout(300)


def test_live_reconstruction_tables_symbols_provenance_and_no_signed_q(
        reconstruction_service):
    playwright = pytest.importorskip("playwright.sync_api")
    service = reconstruction_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _open(page, service)
        snapshot = page.evaluate("""async id => await (await fetch(
          `/api/v1/devices/${id}/latest`)).json()""", service[1])
        derived = snapshot["derived"]
        # Mandatory mixed case: U=230, I=2, P=300.
        assert derived["inverter_estimated_reactive_power_l1"]["value"] == pytest.approx(
            math.sqrt(460.0 ** 2 - 300.0 ** 2))
        estimated = _read_cell(page, "inverter_estimated_reactive_power_l1")
        assert estimated["symbol"] == "*≈"
        assert estimated["origin"] == "calculated_estimate"
        assert estimated["value"] == "349"  # existing var display precision
        for phrase in ("|Q|_est ≈ √(S² − P²)", "Sinusoidal approximation",
                       "direction is unresolved", "Source measurements",
                       "Estimate status: experimental_sinusoidal_magnitude",
                       "Calculation version: ari-sofar-calculations/0.8.3.1",
                       "Calculation eligibility:", "Source location:"):
            assert phrase in estimated["title"], phrase
        assert "Indicator *≈" in estimated["markerAria"]
        # The reported reactive register remains unavailable/unsupported; the
        # unsigned estimate is a separate row and never becomes signed Q.
        reported_q = _read_cell(page, "inverter_reactive_power_l1")
        assert reported_q["value"] == "—"
        assert reported_q["symbol"] == ""
        assert page.locator(
            "td[data-channel=inverter_estimated_reactive_power_l1]").count() == 1

        voltage = _read_cell(page, "pcc_voltage_estimated_l1")
        assert voltage["symbol"] == "≈"
        assert voltage["origin"] == "estimated"
        assert voltage["value"] == "230.0"
        for phrase in ("U_PCC_est ≈ U_INV", "Experimental approximation",
                       "grid-connected observation at or before this measurement cycle",
                       "Operating state is a separate timestamped block",
                       "Source measurements:", "ac_voltage_l1",
                       "inverter_operating_state", "Estimate status:",
                       "Calculation version:", "Source location:"):
            assert phrase in voltage["title"], phrase
        for channel, expected_value in (
            ("pcc_apparent_power_l1", "460.0"),
            ("pcc_calculated_pf_l1", "+0.652"),
            ("pcc_non_active_power_l1", "348.7"),
            ("pcc_estimated_reactive_power_l1", "349"),
        ):
            cell = _read_cell(page, channel)
            assert cell["symbol"] == "*≈", (channel, cell)
            assert cell["origin"] == "calculated_estimate", (channel, cell)
            assert cell["value"] == expected_value, (channel, cell)
            assert "Estimate status:" in cell["title"]
            assert "Calculation version:" in cell["title"]
            assert "Source measurements:" in cell["title"]
        # Reported PCC PF remains separate and unchanged.
        assert page.locator("td[data-channel=pcc_power_factor_l1]").count() == 1
        assert page.locator(
            "td[data-channel=pcc_power_factor_l1] strong").inner_text() != "+0.652"
        # No duplicate chart instances or extra sockets/timers introduced.
        assert page.locator("#history-plot").count() == 1
        assert page.locator("#pq-plot").count() == 1
        assert not errors, errors
        page.close()
        browser.close()


def test_diagnostic_estimated_source_uses_dagger_and_estimate_symbols(
        diagnostic_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id = diagnostic_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC LABOR").wait_for(timeout=8000)
        page.wait_for_timeout(600)
        cell = _read_cell(page, "inverter_estimated_reactive_power_l1")
        assert cell["symbol"] == "*†≈", cell
        assert cell["origin"] == "calculated_estimate"
        assert cell["qualification"] == "diagnostic"
        assert cell["value"] == "349"
        assert "Diagnostic or unvalidated" in cell["title"]
        assert "Calculation eligibility:" in cell["title"]
        assert "diagnostic only" in cell["title"].lower()
        assert "Source qualification:" in cell["title"]
        assert "inverter_active_power_l1 (diagnostic)" in cell["title"]
        assert "|Q|_est ≈ √(S² − P²)" in cell["title"]
        # PCC estimates remain withheld without grid-connected state, and the
        # actual reason is accessible through the cell tooltip.
        pcc = _read_cell(page, "pcc_estimated_reactive_power_l1")
        assert pcc["value"] == "—" and pcc["symbol"] == ""
        assert "Withheld reason:" in pcc["title"]
        assert "invalid or non-finite source evidence" in pcc["title"]
        assert "invalid_or_nonpositive_rms_input" in pcc["title"]
        page.close()
        browser.close()


def test_history_reconstructed_series_legend_inspector_and_focus(
        reconstruction_service):
    playwright = pytest.importorskip("playwright.sync_api")
    service = reconstruction_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _open(page, service)
        page.locator("#history-location").select_option("pcc")
        page.wait_for_timeout(300)
        # Estimated PCC voltage series: ≈ only, origin estimated, full history.
        page.locator("#history-fields button[data-field=U]").click()
        page.locator(
            "#history-plot circle[data-series=pcc_voltage_estimated_l1]"
        ).first.wait_for(timeout=10000)
        page.wait_for_timeout(300)
        assert page.locator(
            "#history-plot circle[data-series=pcc_voltage_estimated_l1]").count() == 4
        assert "≈" in page.locator("#history-legend").inner_text()
        assert page.locator(
            "#history-plot circle[data-series=pcc_voltage_estimated_l1]"
        ).first.get_attribute("data-origin") == "estimated"
        page.locator(
            "#history-plot circle[data-series=pcc_voltage_estimated_l1]").last.click(
                force=True)
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        page.wait_for_timeout(300)
        details = page.locator("#sample-details").text_content()
        for phrase in ("Measurement origin", "Estimated from an explicit assumption",
                       "Calculation quantity", "pcc_voltage_estimate",
                       "Calculation formula", "U_PCC_est ≈ U_INV",
                       "Calculation location", "PCC L1",
                       "Source location", "Source qualification",
                       "Estimate status", "experimental_pcc_voltage_estimate",
                       "Calculation version", "ari-sofar-calculations/0.8.3.1",
                       "topology_applicability", "inverter_operating_state"):
            assert phrase in details, phrase
        # Estimated PCC nonactive magnitude series reconstructs each exact
        # stored cycle, not the latest sample or interpolation.
        page.locator("#history-fields button[data-field=N]").click()
        page.locator(
            "#history-plot circle[data-series=pcc_non_active_power_l1]"
        ).first.wait_for(timeout=10000)
        page.wait_for_timeout(300)
        assert page.locator(
            "#history-plot circle[data-series=pcc_non_active_power_l1]").count() == 4
        legend = page.locator("#history-legend").inner_text()
        assert "*≈" in legend
        api = page.evaluate("""async id => {
          const end = new Date(Date.now() + 60000).toISOString();
          const start = new Date(Date.now() - 60000).toISOString();
          const r = await fetch(`/api/v1/devices/${id}/history/series?` +
            new URLSearchParams({channel: 'pcc_non_active_power_l1',
              start, end, limit: '100'}));
          return await r.json();
        }""", service[1])
        expected = [sample["value"] for sample in api["samples"]]
        assert len(expected) == 4
        plotted_values = page.evaluate("""async () => {
          const {state} = await import('/static/js/history.js');
          return (state.pages.get('pcc_non_active_power_l1') || []).map(p => p.value);
        }""")
        assert plotted_values == expected
        page.locator(
            "#history-plot circle[data-series=pcc_non_active_power_l1]").last.click(
                force=True)
        page.wait_for_timeout(300)
        details = page.locator("#sample-details").text_content()
        assert "N_PCC_est = √(S_PCC_est² − P_PCC²)" in details
        assert "348.7119154832539" in details
        assert "ac_voltage_l1" in details
        assert "pcc_current_l1" in details
        assert "pcc_active_power_l1" in details
        # Focus Mode preserves the same estimated series symbols/geometry.
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(600)
        assert page.locator(".workstation").get_attribute("data-focus-panel") == "history"
        assert "*≈" in page.locator("#history-legend").inner_text()
        assert page.locator("#history-plot").evaluate(
            "e => e.getBoundingClientRect().height") > 300
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(300)
        # Q_EST field is available and keeps its own separate channel mapping.
        page.locator("#history-fields button[data-field=Q_EST]").click()
        page.locator(
            "#history-plot circle[data-series=pcc_estimated_reactive_power_l1]"
        ).first.wait_for(timeout=10000)
        assert page.locator(
            "#history-plot circle[data-series=pcc_estimated_reactive_power_l1]"
        ).count() == 4
        assert not errors, errors
        page.close()
        browser.close()


def test_quadrant_unsigned_magnitude_never_becomes_signed_vector(
        reconstruction_service):
    playwright = pytest.importorskip("playwright.sync_api")
    service = reconstruction_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        _open(page, service)
        page.locator("#pq-location").select_option("pcc")
        page.locator("#show-l1").check()
        page.wait_for_timeout(500)
        rows = page.evaluate("""() => {
          const rows = {};
          for (const row of document.querySelectorAll('#pq-calculations span')) {
            const label = row.querySelector('b')?.textContent;
            rows[label] = {text: row.querySelector('strong')?.textContent,
              symbol: row.querySelector('.measurement-indicator')?.textContent || '',
              title: row.dataset.title || ''};
          }
          return {rows, vectors: document.querySelectorAll('#pq-plot .vector').length,
            activeOnly: document.querySelectorAll('#pq-plot .active-only').length,
            legend: document.querySelector('#pq-legend').innerText};
        }""")
        assert rows["vectors"] == 0
        assert rows["activeOnly"] == 1
        assert "Signed reactive power unavailable" in rows["legend"]
        assert "Estimated |Q| magnitude is shown numerically only" in rows["legend"]
        assert rows["rows"]["Reactive power (Q)"]["text"] == "—"
        assert rows["rows"]["Estimated |Q|"]["symbol"] == "*≈"
        assert rows["rows"]["Estimated |Q|"]["text"].replace("*≈", "") == "348.7 var"
        assert rows["rows"]["Estimated PCC voltage"]["symbol"] == "≈"
        assert rows["rows"]["Estimated PCC voltage"]["text"].replace("≈", "") == "230.0 V"
        assert "U_PCC_est ≈ U_INV" in rows["rows"]["Estimated PCC voltage"]["title"]
        assert "|Q_PCC|_est" in rows["rows"]["Estimated |Q|"]["title"]
        assert "direction is unresolved" in rows["rows"]["Estimated |Q|"]["title"]
        # With valid reported signed Q, the signed vector is preserved and the
        # estimated magnitude stays a separate numeric readout.
        page.evaluate("""async id => {
          const {renderQuadrant} = await import('/static/js/quadrant.js');
          const snapshot = await (await fetch(`/api/v1/devices/${id}/latest`)).json();
          for (const register of snapshot.ac_capability.registers)
            if (register.measurement_id === 'inverter_reactive_power_l1')
              register.supported = true;
          const q = snapshot.measurements.find(
            m => m.name === 'inverter_reactive_power_l1');
          q.value = 100;
          for (const register of snapshot.ac_capability.registers)
            if (register.measurement_id === 'inverter_reactive_power_l1')
              register.raw_word = 10;
          document.getElementById('pq-location').value = 'inverter';
          renderQuadrant(snapshot);
        }""", service[1])
        page.wait_for_timeout(300)
        signed = page.evaluate("""() => ({
          vectors: document.querySelectorAll('#pq-plot .vector').length,
          rows: Object.fromEntries([...document.querySelectorAll('#pq-calculations span')]
            .map(row => [row.querySelector('b')?.textContent,
              {text: row.querySelector('strong')?.textContent,
               symbol: row.querySelector('.measurement-indicator')?.textContent || ''}])),
          legend: document.querySelector('#pq-legend').innerText
        })""")
        assert signed["vectors"] == 1
        assert signed["rows"]["Reactive power (Q)"]["text"] == "+100 var"
        assert signed["rows"]["Estimated |Q|"]["symbol"] == "*≈"
        assert signed["rows"]["Estimated |Q|"]["text"].replace("*≈", "") == "348.7 var"
        assert "Reported P / Q" in signed["legend"]
        page.close()
        browser.close()


def test_export_drawer_offers_calculated_layer(reconstruction_service):
    playwright = pytest.importorskip("playwright.sync_api")
    page = None
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        _open(page, reconstruction_service)
        open_drawer(page, "export")
        option = page.locator(
            "#export-form select[name=layer] option[value=calculated]")
        option.wait_for(state="attached")
        assert "Calculated" in option.inner_text()
        page.locator("#export-form select[name=layer]").select_option("calculated")
        page.locator("#export-form select[name=format]").select_option("jsonl")
        assert page.locator("#export-form select[name=format]").input_value() == "jsonl"
        page.close()
        browser.close()


def test_v083_acceptance_screenshots(reconstruction_service):
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        _open(page, reconstruction_service)
        page.locator(".ac-matrix[data-location=inverter]").screenshot(
            path=str(out / "v083-01-live-inverter-estimated-q.png"))
        page.locator(".ac-matrix[data-location=pcc]").screenshot(
            path=str(out / "v083-02-live-pcc-experimental-estimates.png"))
        page.locator("#history-location").select_option("pcc")
        page.wait_for_timeout(250)
        page.locator("#history-fields button[data-field=N]").click()
        page.locator(
            "#history-plot circle[data-series=pcc_non_active_power_l1]"
        ).first.wait_for(timeout=10000)
        page.wait_for_timeout(300)
        page.locator(
            "#history-plot circle[data-series=pcc_non_active_power_l1]").last.click(
                force=True)
        page.wait_for_timeout(300)
        page.locator(".history-panel").screenshot(
            path=str(out / "v083-03-history-pcc-estimated-series-inspector.png"))
        page.locator("#pq-location").select_option("pcc")
        page.locator("#show-l1").check()
        page.wait_for_timeout(500)
        page.locator(".quadrant-panel").screenshot(
            path=str(out / "v083-04-quadrant-unsigned-magnitude-no-vector.png"))
        page.close()
        browser.close()


def test_v0831_prior_state_continuity_history_inspector_and_incompatible_live(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    database = tmp_path / "freshness-browser.sqlite"
    device, catalogue, start = _build_scheduled_database(database, [
        (0, 2), (10, None), (20, None), (70, 8), (80, None)])
    with _running_service(database, device, catalogue) as service:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            _open(page, service)
            # Latest cycle reuses the latest state (code 8): known incompatible.
            cell = _read_cell(page, "pcc_estimated_reactive_power_l1")
            assert cell["value"] == "—" and cell["symbol"] == ""
            for phrase in ("Withheld reason:", "topology applicability restriction",
                           "not_documented_grid_connected_state",
                           "Operating state 8.0 is not the documented grid-connected state 2"):
                assert phrase in cell["title"], phrase
            # History reconstructs only the valid operations before the code 8 state.
            page.locator("#history-location").select_option("pcc")
            page.wait_for_timeout(300)
            page.locator("#history-fields button[data-field=U]").click()
            page.locator(
                "#history-plot circle[data-series=pcc_voltage_estimated_l1]"
            ).first.wait_for(timeout=10000)
            page.wait_for_timeout(300)
            circles = page.locator(
                "#history-plot circle[data-series=pcc_voltage_estimated_l1]")
            assert circles.count() == 3
            assert "≈" in page.locator("#history-legend").inner_text()
            # Second point (offset 10 s) reused the prior state observation.
            circles.nth(1).click(force=True)
            page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
            page.wait_for_timeout(300)
            details = page.locator("#sample-details").text_content()
            for phrase in ("Measurement origin", "U_PCC_est ≈ U_INV",
                           "prior_observation", '"state_age_seconds":10',
                           "inverter_operating_state",
                           (start + timedelta(seconds=0)).isoformat()):
                assert phrase in details, phrase
            # Focus Mode retains the same reconstructed history geometry/points.
            page.locator("[data-focus-toggle=history]").click()
            page.wait_for_timeout(600)
            assert page.locator(".workstation").get_attribute(
                "data-focus-panel") == "history"
            assert page.locator(
                "#history-plot circle[data-series=pcc_voltage_estimated_l1]").count() == 3
            page.locator("[data-focus-toggle=history]").click()
            page.wait_for_timeout(300)
            assert not errors, errors
            page.close()
            browser.close()


def test_v0831_stale_state_and_missing_input_tooltips(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    stale_database = tmp_path / "stale-browser.sqlite"
    device, catalogue, _ = _build_scheduled_database(stale_database, [
        (0, 2), (15, None), (75, None)])
    with _running_service(stale_database, device, catalogue) as service:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            _open(page, service)
            cell = _read_cell(page, "pcc_estimated_reactive_power_l1")
            assert cell["value"] == "—" and cell["symbol"] == ""
            for phrase in ("Withheld reason:", "stale operating-state information",
                           "operating_state_stale", "state age 75.000 s",
                           "max age 60 s"):
                assert phrase in cell["title"], phrase
            page.close()

            # Missing electrical input is disclosed distinctly from topology.
            missing_database = tmp_path / "missing-browser.sqlite"
            device2, catalogue2, _ = _build_scheduled_database(missing_database, [
                (0, 2), (10, None)])
            with sqlite3.connect(missing_database) as db:
                latest_cycle = db.execute(
                    "SELECT cycle_id FROM cycles ORDER BY started_at DESC LIMIT 1"
                ).fetchone()[0]
                db.execute(
                    "DELETE FROM measurements WHERE cycle_id=? AND name='pcc_current_l1'",
                    (latest_cycle,))
            with _running_service(missing_database, device2,
                                  catalogue2) as service2:
                page = browser.new_page(viewport={"width": 1920, "height": 1080})
                _open(page, service2)
                cell = _read_cell(page, "pcc_estimated_reactive_power_l1")
                assert cell["value"] == "—" and cell["symbol"] == ""
                for phrase in ("Withheld reason:", "missing required input data",
                               "missing_required_input", "pcc_current_l1"):
                    assert phrase in cell["title"], phrase
                # Ordinary unavailable presentation, not a warning/orange bar.
                unavailable = page.locator(
                    "td[data-channel=pcc_estimated_reactive_power_l1]")
                assert unavailable.get_attribute("class") == "unavailable"
                assert "warning" not in (unavailable.get_attribute("class") or "")
                page.close()
            browser.close()


def test_v0831_acceptance_screenshots(tmp_path):
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    playwright = pytest.importorskip("playwright.sync_api")
    database = tmp_path / "freshness-screenshots.sqlite"
    device, catalogue, _ = _build_scheduled_database(database, [
        (0, 2), (10, None), (20, None)])
    with _running_service(database, device, catalogue) as service:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            _open(page, service)
            page.locator(".ac-matrix[data-location=pcc]").screenshot(
                path=str(out / "v0831-01-live-pcc-prior-state-estimates.png"))
            page.locator("#history-location").select_option("pcc")
            page.wait_for_timeout(250)
            page.locator("#history-fields button[data-field=U]").click()
            page.locator(
                "#history-plot circle[data-series=pcc_voltage_estimated_l1]"
            ).first.wait_for(timeout=10000)
            page.wait_for_timeout(300)
            page.locator("#history-plot circle[data-series=pcc_voltage_estimated_l1]"
                         ).nth(1).click(force=True)
            page.wait_for_timeout(300)
            page.locator(".history-panel").screenshot(
                path=str(out / "v0831-02-history-prior-state-provenance.png"))
            page.close()
            browser.close()
