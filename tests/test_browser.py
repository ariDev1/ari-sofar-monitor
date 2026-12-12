"""Optional real-browser integrity checks; no device access or Node build required."""
import asyncio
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
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

ROOT = Path(__file__).parents[1]


@pytest.fixture
def browser_service(tmp_path):
    cat = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    first = replace(base, id="synthetic_a", name="SYNTHETIC A", address="SET_LOCALLY")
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


def test_browser_signed_samples_drawers_device_isolation_and_pause(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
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
        assert page.locator("[data-phase=l1] [data-channel=inverter_active_power_l1] strong").inner_text() == "-20"
        assert page.locator("#history-plot circle[data-measurement-id]").count() == 8
        assert {page.locator("#history-plot circle[data-series]").nth(i).get_attribute("data-series")
                for i in range(8)} == {
            "inverter_active_power_l1", "inverter_active_power_l2",
            "inverter_active_power_l3", "inverter_active_power_total"}
        page.locator("#history-pause").click()
        page.locator("#history-plot circle[data-measurement-id]").last.click()
        page.locator("#sample-evidence summary").click()
        page.locator("#sample-details").get_by_text("[65534]").wait_for()
        selected_before = page.locator("#sample-details").inner_text()
        page.locator("#history-plot").focus()
        page.keyboard.press("ArrowLeft")
        page.wait_for_function(
            "(previous) => document.querySelector('#sample-details').innerText !== previous",
            arg=selected_before)
        assert page.locator("#sample-details").inner_text() != selected_before
        assert "provisional" in selected_before
        page.locator("[data-open=raw]").click()
        page.locator("[data-drawer=raw] .raw-table").first.wait_for()
        assert page.locator("[data-drawer=raw] .raw-table").first.get_by_text("UNMAPPED").count() > 0
        page.keyboard.press("Escape")
        assert page.locator("#history-pause").inner_text() == "RESUME VIEW"
        page.locator("#device-select").select_option("synthetic_b")
        page.locator("[data-phase=l1] [data-channel=inverter_active_power_l1] strong").get_by_text("+20").wait_for()
        assert "synthetic_b" in page.locator("#footer-cycle").inner_text()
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
            page.locator("#stream-state").get_by_text("CONNECTED").wait_for()
            assert page.locator("#acquisition-state").inner_text() == "NOT RUNNING"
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
        page.locator("#settings-body").get_by_text("NOT A PHYSICAL REFRESH").wait_for()
        page.locator("#settings-compare").click()
        page.locator("[data-drawer=settings] .comparison-table").wait_for()
        page.locator("#settings-filter").select_option("different")
        page.locator("#settings-refresh").click()
        assert "SYNTHETICONLY1" not in page.locator("#settings-body").inner_text()
        assert page.locator("#acquisition-state").inner_text() == "NOT RUNNING"
        page.locator("[data-drawer=settings] [data-close]").click()
        page.locator("[data-open=energy-counters]").click()
        page.locator("#energy-counters-body").get_by_text("NOT A PHYSICAL REFRESH").wait_for()
        page.locator("#energy-refresh").click()
        increment = page.locator("#energy-counters-body .aux-increment").first
        increment.get_by_text("COUNTER INTERVAL").wait_for()
        text = increment.inner_text()
        assert "0.01" in text
        assert "observed_increment_semantics_unverified" in text
        assert page.locator("#acquisition-state").inner_text() == "NOT RUNNING"
        page.locator("[data-drawer=energy-counters] [data-close]").click()
        page.locator("[data-open=device]").click()
        page.locator("#device-body").get_by_text("SERIAL EVIDENCE WITHHELD").wait_for()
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
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
        note = page.locator("#pq-legend .plot-note")
        note.wait_for()
        assert "REPORTED P / Q" in note.inner_text()
        assert "raw words: [0]" in note.get_attribute("title")
        assert page.locator("[data-phase=l1] [data-channel=ac_voltage_l1] strong").inner_text() == "0.0"
        assert "positive" not in (page.locator(
            "[data-phase=l1] [data-channel=ac_voltage_l1] strong").get_attribute("class") or "")
        page.locator("#history-phases label[data-series=l2] input").uncheck()
        assert page.locator("#history-plot circle[data-series=inverter_active_power_l2]").count() == 0
        assert page.locator("#history-plot circle[data-series=inverter_active_power_total]").count() == 2
        page.locator("#history-phases label[data-series=l2] input").check()
        page.locator("#history-plot circle[data-series=inverter_active_power_total]").last.click()
        page.locator("#inspector-state").get_by_text("PINNED SAMPLE").wait_for()
        identity = page.locator("#sample-details").inner_text()
        page.evaluate("() => import('/static/js/history.js').then(m => m.refreshHistory())")
        page.locator("#inspector-state").get_by_text("PINNED SAMPLE").wait_for()
        assert page.locator("#sample-details").inner_text() == identity
        page.locator("#history-older").click()
        page.locator("#inspector-state").get_by_text("PINNED · OUTSIDE VIEWPORT").wait_for()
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
        assert page.locator("#history-fields button[data-field=U]").is_disabled()
        page.locator("#history-plot circle[data-series=pcc_active_power_total]").first.wait_for()
        page.locator("#history-group").select_option("pv")
        page.locator("#history-plot circle[data-series=pv1_power]").first.wait_for()
        assert page.locator("#history-plot circle[data-series=pv2_power]").count() == 2
        page.locator("#history-group").select_option("battery")
        page.locator("#history-plot circle[data-series=battery1_power]").first.wait_for()
        page.locator("#history-live").click()
        page.locator("#history-mode").get_by_text("LIVE FOLLOW").wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-mode").get_by_text("PAUSED VIEW").wait_for()
        page.locator("#history-pause").click()
        page.locator("#history-mode").get_by_text("LIVE FOLLOW").wait_for()
        assert not errors
        page.close()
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


def test_browser_phase_groups_and_responsive_rows(browser_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(browser_service)
        page.locator("[data-phase=l3] .phase-group").last.locator("[data-channel]").last.wait_for()
        expected = [
            ["ac_voltage", "inverter_current", "inverter_active_power",
             "inverter_reactive_power", "inverter_power_factor"],
            ["pcc_current", "pcc_active_power", "pcc_reactive_power",
             "pcc_power_factor", "inverter_apparent_power",
             "inverter_non_active_power", "inverter_calculated_pf"],
        ]
        for phase in ("l1", "l2", "l3"):
            panel = page.locator(f"[data-phase={phase}]")
            groups = panel.locator(".phase-group")
            assert groups.count() == 2
            assert [group.inner_text().splitlines()[0] for group in groups.all()] == [
                "INVERTER", "PCC / CALCULATED"]
            for group, prefixes in zip(groups.all(), expected):
                ids = group.locator("[data-channel]").evaluate_all(
                    "(rows) => rows.map(row => row.dataset.channel)")
                assert ids == [f"{prefix}_{phase}_candidate" if prefix == "inverter_power_factor"
                               else f"{prefix}_{phase}" for prefix in prefixes]
            assert panel.locator(".derived").count() == 3
            assert panel.locator("[data-channel=inverter_power_factor_"
                                 f"{phase}_candidate] .label").inner_text() == "PF? INV"
        assert page.locator("[data-phase=total] .phase-group").count() == 0
        assert page.locator("[data-phase=l1] [data-channel=inverter_active_power_l1] strong").inner_text() == "-20"
        for width, columns in ((1920, 2), (1366, 2), (390, 1), (320, 1)):
            page.set_viewport_size({"width": width, "height": 1080})
            geometry = page.locator("[data-phase=l1]").evaluate("""panel => {
              const groups = [...panel.querySelectorAll('.phase-group')];
              return {
                columns: getComputedStyle(panel.querySelector('.measurement-table'))
                  .gridTemplateColumns.split(' ').length,
                contained: groups.every(group => {
                  const card = panel.getBoundingClientRect();
                  const bounds = group.getBoundingClientRect();
                  return bounds.left >= card.left && bounds.right <= card.right;
                }),
                rowOverflow: [...panel.querySelectorAll('.measurement-row')].some(row =>
                  row.scrollWidth > row.clientWidth + 1)
              };
            }""")
            assert geometry == {"columns": columns, "contained": True,
                                "rowOverflow": False}, (width, geometry)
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
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
        definitions = page.evaluate("""async () => {
          const r = await fetch('/api/v1/devices/synthetic_a/catalogue');
          return (await r.json()).definitions.map(d => d.id);
        }""")
        allowed = set(definitions) | {
            f"inverter_{kind}_{phase}" for kind in
            ("apparent_power", "non_active_power", "calculated_pf")
            for phase in ("l1", "l2", "l3")}
        for phase in ("l1", "l2", "l3", "total"):
            panel = page.locator(f"[data-phase={phase}]")
            ids = panel.locator(".measurement-table [data-channel]").evaluate_all(
                "(rows) => rows.map(row => row.dataset.channel)")
            assert ids and len(ids) == len(set(ids)) and set(ids) <= allowed
            if phase != "total":
                assert f"inverter_power_factor_{phase}_candidate" in ids
                assert f"pcc_power_factor_{phase}" in ids
                reported = panel.locator(f"[data-channel=pcc_power_factor_{phase}]")
                assert "derived" not in (reported.get_attribute("class") or "")
                assert "PF PCC" in reported.inner_text()
            else:
                assert "pcc_apparent_power_total_reported" in ids
                assert "pcc_power_factor_total" not in ids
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
            q: document.querySelector('[data-phase=l1] [data-channel=inverter_reactive_power_l1] strong').textContent
          };
        }""")
        assert quadrant["vectors"] == 0
        assert "Signed reactive power unavailable" in quadrant["legend"]
        assert quadrant["q"] == "—"
        for field in ("P", "Q", "S", "N", "PF"):
            button = page.locator(f"#history-fields button[data-field={field}]")
            assert button.is_enabled()
            button.click()
            if field not in ("N", "PF"):
                page.locator("#history-plot circle").first.wait_for()
        page.locator("#history-location").select_option("pcc")
        for field in ("P", "Q", "S", "PF"):
            button = page.locator(f"#history-fields button[data-field={field}]")
            assert button.is_enabled()
            button.click()
            page.locator("#history-plot circle").first.wait_for()
        assert page.locator("#history-fields button[data-field=N]").is_disabled()
        assert page.locator("#history-phases label[data-series=l1] input").is_enabled()
        page.locator("[data-open=settings]").click()
        page.locator("#settings-body").get_by_text("NOT A PHYSICAL REFRESH").wait_for()
        page.keyboard.press("Escape")
        for drawer, selector in (("device", "#device-body"),
                                 ("raw", "[data-drawer=raw] .raw-table"),
                                 ("energy-counters", "#energy-counters-body")):
            page.locator(f"[data-open={drawer}]").click()
            page.locator(selector).first.wait_for()
            page.keyboard.press("Escape")
        page.locator("#device-select").select_option("synthetic_b")
        page.locator("#footer-cycle").get_by_text("synthetic_b", exact=False).wait_for()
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
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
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
        for scenario in ("positive", "negative_p", "negative_q", "zero",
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
              if (q) q.value = scenario === 'negative_q' ? -75 : scenario === 'zero' ? 0 : 75;
              if (scenario === 'missing')
                snapshot.measurements = snapshot.measurements.filter(m => m !== p && m !== q);
              if (scenario === 'unsupported')
                snapshot.ac_capability.registers.find(r =>
                  r.measurement_id === 'inverter_reactive_power_total').supported = false;
              renderQuadrant(snapshot);
              return {
                vector: document.querySelectorAll('#pq-plot .vector').length,
                active: document.querySelectorAll('#pq-plot .active-only').length,
                quadrant: [...document.querySelectorAll('#pq-calculations span')]
                  .find(row => row.querySelector('b')?.textContent === 'QUADRANT')
                  ?.querySelector('strong')?.textContent
              };
            }""", scenario)
            if scenario in ("positive", "negative_p", "negative_q", "zero", "pcc"):
                assert result["vector"] == 1
            elif scenario == "unsupported":
                assert result["vector"] == 0 and result["active"] == 1
                assert result["quadrant"] == "—"
            else:
                assert result["vector"] == result["active"] == 0
            if scenario == "zero":
                assert result["quadrant"] == "—"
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
                assert "OUTSIDE DISPLAY SCALE" in scaled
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
        page.goto(browser_service)
        page.locator("#history-count").get_by_text("8 / 8").wait_for()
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
        assert all(markers.nth(i).get_attribute("fill") == "#ffd166" for i in range(2))
        browser.close()
