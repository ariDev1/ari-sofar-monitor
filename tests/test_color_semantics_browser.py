"""Browser acceptance for the consistent electrical-measurement colour language.

The colour authorities are independent:

* quantity identity  -> animated-bar primary colour
* phase/channel      -> headings, selectors and history series
* active-power sign  -> numeric readouts and signed bar segments only
* operational status -> warning/fault styling, never derived from power sign
"""
import pytest

from test_workspace_browser import PANELS, open_viewer, workspace_service  # noqa: F401

VOLTAGE = "rgb(85, 199, 243)"       # #55c7f3
CURRENT = "rgb(66, 214, 176)"       # #42d6b0
REACTIVE = "rgb(157, 148, 232)"     # #9d94e8
APPARENT = "rgb(139, 165, 197)"     # #8ba5c5
NONACTIVE = "rgb(130, 155, 154)"    # #829b9a
PF = "rgb(178, 199, 185)"           # #b2c7b9
FREQUENCY = "rgb(200, 217, 229)"    # #c8d9e5
SOC = "rgb(66, 184, 160)"           # #42b8a0
ZERO = "rgb(107, 138, 122)"         # #6b8a7a
POWER_POSITIVE = "rgb(255, 83, 72)"   # #ff5348
POWER_NEGATIVE = "rgb(43, 255, 136)"  # #2bff88
PHASE = {"l1": "#35e0ff", "l2": "#6dd69c", "l3": "#ebc65b",
         "total": "#e2e8f0"}


def _render_fresh(page, device_id):
    """Render the stored snapshot as a fresh cycle (the fixture service has no
    worker, so its status starts stale and would otherwise leave meters at rest)."""
    page.evaluate("""async id => {
      const measurements = await import('/static/js/measurements.js');
      const snapshot = await (await fetch(`/api/v1/devices/${id}/latest`)).json();
      measurements.renderMeasurements(snapshot, {id}, {fresh: true});
    }""", device_id)


def _backgrounds(page, selectors):
    return page.evaluate("""selectors => Object.fromEntries(selectors.map(selector => {
      const element = document.querySelector(selector);
      if (!element) return [selector, null];
      return [selector, getComputedStyle(element).backgroundColor];
    }))""", selectors)


def test_quantity_bar_colours_are_identical_across_measurement_locations(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        _render_fresh(page, workspace_service["first"].id)
        voltage = [
            "#pv-measurements [data-channel=pv1_voltage] .meter-level.pos",
            "#pv-measurements [data-channel=pv2_voltage] .meter-level.pos",
            "#battery-measurements [data-channel=battery1_voltage] .meter-level.pos",
        ]
        current = [
            "td[data-channel=inverter_current_l1] .meter-level.pos",
            "td[data-channel=inverter_current_l2] .meter-level.pos",
            "td[data-channel=inverter_current_l3] .meter-level.pos",
            "td[data-channel=pcc_current_l1] .meter-level.pos",
            "td[data-channel=pcc_current_l2] .meter-level.pos",
            "td[data-channel=pcc_current_l3] .meter-level.pos",
            "#pv-measurements [data-channel=pv1_current] .meter-level.pos",
            "#pv-measurements [data-channel=pv2_current] .meter-level.pos",
            "#battery-measurements [data-channel=battery1_current] .meter-level.pos",
        ]
        active_positive = [
            "td[data-channel=inverter_active_power_l1] .meter-level.pos",
            "td[data-channel=inverter_active_power_l2] .meter-level.pos",
            "td[data-channel=inverter_active_power_l3] .meter-level.pos",
            "td[data-channel=pcc_active_power_l1] .meter-level.pos",
            "td[data-channel=pcc_active_power_l2] .meter-level.pos",
            "td[data-channel=pcc_active_power_l3] .meter-level.pos",
            "#pv-measurements [data-channel=pv1_power] .meter-level.pos",
            "#pv-measurements [data-channel=pv2_power] .meter-level.pos",
            "#pv-measurements [data-derived=pv] .meter-level.pos",
            "#battery-measurements [data-channel=battery1_power] .meter-level.pos",
        ]
        active_rows = [selector.replace(" .meter-level.pos", "")
                       for selector in active_positive]
        active_states = page.evaluate("""selectors => selectors.map(selector => {
          const cell = document.querySelector(selector);
          if (!cell) return null;
          const level = cell.querySelector('.meter-level.pos');
          const trail = cell.querySelector('.meter-level.neg');
          const instant = cell.querySelector('.meter-instant');
          if (!level || !trail || !instant) return {missingMeter: selector};
          return {sign: cell.dataset.sign || '', state: cell.dataset.meterState || '',
            pos: getComputedStyle(level).backgroundColor,
            neg: getComputedStyle(trail).backgroundColor,
            instant: getComputedStyle(instant).backgroundColor};
        })""", active_rows)
        colours = _backgrounds(page, voltage + current + [
            "td[data-channel=inverter_apparent_power_l1] .meter-level.pos",
            "td[data-channel=inverter_calculated_pf_l1] .meter-level.pos",
            "td[data-channel=inverter_active_power_l1] .meter-peak.pos",
            "td[data-channel=inverter_active_power_l1] .meter-peak.neg",
        ])
        for selector in voltage:
            assert colours[selector] == VOLTAGE, (selector, colours[selector])
        for selector in current:
            assert colours[selector] == CURRENT, (selector, colours[selector])
        assert all(state is not None and "missingMeter" not in state
                   for state in active_states), active_states
        assert {state["sign"] for state in active_states} >= {"positive", "zero"}
        for state in active_states:
            if state["sign"] == "positive":
                assert state["pos"] == POWER_POSITIVE, state
            elif state["sign"] == "negative":
                assert state["neg"] == POWER_NEGATIVE, state
            else:
                # The fixture has both measured zeros and unavailable/unknown
                # zero words; both keep a neutral instant marker and no
                # sign-coloured numeric emphasis.
                assert state["state"] in ("zero", "na"), state
                assert state["instant"] == ZERO, state
                assert state["pos"] in (POWER_POSITIVE, ZERO), state
            assert state["instant"] in (POWER_POSITIVE, POWER_NEGATIVE, ZERO), state
        assert colours[
            "td[data-channel=inverter_apparent_power_l1] .meter-level.pos"] == APPARENT
        assert colours[
            "td[data-channel=inverter_calculated_pf_l1] .meter-level.pos"] == PF
        assert colours[
            "td[data-channel=inverter_active_power_l1] .meter-peak.pos"] == POWER_POSITIVE
        assert colours[
            "td[data-channel=inverter_active_power_l1] .meter-peak.neg"] == POWER_NEGATIVE
        # The approved palette is defined once and no pink token remains.
        tokens = page.evaluate("""() => {
          const style = getComputedStyle(document.documentElement);
          const names = ['--quantity-voltage','--quantity-current',
            '--quantity-reactive','--quantity-apparent','--quantity-nonactive',
            '--quantity-pf','--quantity-frequency','--quantity-soc',
            '--quantity-zero','--power-positive','--power-negative',
            '--phase-l1','--phase-l2','--phase-l3','--phase-total',
            '--phase-a','--phase-b','--phase-c','--phase-t'];
          return Object.fromEntries(names.map(n => [n,
            style.getPropertyValue(n).trim()]));
        }""")
        assert tokens["--quantity-voltage"] == "#55c7f3"
        assert tokens["--quantity-current"] == "#42d6b0"
        assert tokens["--quantity-reactive"] == "#9d94e8"
        assert tokens["--quantity-apparent"] == "#8ba5c5"
        assert tokens["--quantity-nonactive"] == "#829b9a"
        assert tokens["--quantity-pf"] == "#b2c7b9"
        assert tokens["--quantity-frequency"] == "#c8d9e5"
        assert tokens["--quantity-soc"] == "#42b8a0"
        assert tokens["--quantity-zero"] == "#6b8a7a"
        assert tokens["--power-positive"] == "#ff5348"
        assert tokens["--power-negative"] == "#2bff88"
        for phase, value in PHASE.items():
            assert tokens[f"--phase-{phase}"] == value
        # Emonio's reference --phase-a/b/c/t tokens are present for the full
        # transferred theme system, but SOFAR components use --phase-l1/l2/l3/
        # total exclusively; no SOFAR phase rendering uses pink.
        assert tokens["--phase-t"] == "#7cff6b"
        pink = {"rgb(255, 139, 209)", "rgb(255, 79, 216)"}
        rendered = page.evaluate("""() => [
          ...document.querySelectorAll('.ac-table thead th[data-phase]'),
          ...document.querySelectorAll('.history-legend span'),
          ...document.querySelectorAll('#pq-plot .vector-endpoint'),
        ].map(node => getComputedStyle(node).color + '|' +
          getComputedStyle(node).fill)""")
        assert all(not any(p in value for p in pink) for value in rendered), rendered
        page.close()
        browser.close()


def test_active_power_sign_colours_follow_live_values_without_touching_other_quantities(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        result = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const workspace = await import('/static/js/workspace.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          const device = {id: 'inverter_history'};
          const set = (name, value, extra = {}) => {
            const item = snapshot.measurements.find(m => m.name === name);
            if (item) Object.assign(item, {value}, extra);
          };
          const read = name => {
            const cell = document.querySelector(`td[data-channel=${name}]`);
            const strong = cell.querySelector('strong');
            const instant = cell.querySelector('.meter-instant');
            return {
              text: strong.textContent,
              colour: getComputedStyle(strong).color,
              klass: strong.className,
              sign: cell.dataset.sign || '',
              state: cell.dataset.meterState || '',
              hidden: cell.querySelector('.cell-meter')?.hidden ?? null,
              instant: instant ? getComputedStyle(instant).backgroundColor : null,
              neg: getComputedStyle(cell.querySelector('.meter-level.neg')).backgroundColor,
              numeric: cell.dataset.numeric,
              className: cell.className,
            };
          };
          const render = () => measurements.renderMeasurements(snapshot, device,
                                                             {fresh: true});
          set('inverter_active_power_l1', 120);
          set('inverter_current_l1', 5.5);
          render();
          const positive = read('inverter_active_power_l1');
          const positiveCurrent = read('inverter_current_l1');
          set('inverter_active_power_l1', -120);
          set('inverter_current_l1', -5.5);
          render();
          const negative = read('inverter_active_power_l1');
          const negativeCurrent = read('inverter_current_l1');
          set('inverter_active_power_l1', 0);
          render();
          const zero = read('inverter_active_power_l1');
          set('inverter_active_power_l1', null);
          render();
          const missing = read('inverter_active_power_l1');
          // Unsupported values remain unavailable, never drawn as zero.
          snapshot.ac_capability = null;
          set('inverter_active_power_l1', 120,
              {capability_status: 'unsupported'});
          render();
          const unsupported = read('inverter_active_power_l1');
          // Collapsed summaries follow the same sign convention.
          set('inverter_active_power_l1', -120,
              {capability_status: 'supported'});
          set('inverter_active_power_total', -130);
          set('battery1_power', -90);
          render();
          workspace.updateSummaries({snapshot, status: {fresh: true}});
          const summary = selector => {
            const node = document.querySelector(selector);
            const span = node.querySelector('span.power-negative, span.power-positive');
            return span ? {text: node.textContent, colour: getComputedStyle(span).color,
                           klass: span.className} : {
              text: node.textContent, colour: null, klass: null};
          };
          return {positive, negative, zero, missing, unsupported,
                  positiveCurrent, negativeCurrent,
                  acSummary: summary('[data-panel-summary=ac-inverter]'),
                  batterySummary: summary('[data-panel-summary=battery]'),
                  staleBadge: document.querySelector('#ac-stale').hidden,
                  activeClasses: read('inverter_active_power_l1').className};
        }""")
        assert result["positive"]["text"] == "+120"
        assert result["positive"]["colour"] == POWER_POSITIVE
        assert result["positive"]["sign"] == "positive"
        assert result["positive"]["instant"] == POWER_POSITIVE
        assert result["negative"]["text"] == "-120"
        assert result["negative"]["colour"] == POWER_NEGATIVE
        assert result["negative"]["sign"] == "negative"
        assert result["negative"]["instant"] == POWER_NEGATIVE
        assert result["negative"]["neg"] == POWER_NEGATIVE
        assert result["zero"]["text"] == "0"
        assert result["zero"]["colour"] == ZERO
        assert result["zero"]["sign"] == "zero"
        assert result["zero"]["state"] == "zero"
        assert result["zero"]["instant"] == ZERO
        assert result["zero"]["numeric"] == "0"
        assert result["zero"]["hidden"] is False
        assert result["missing"]["text"] == "—"
        assert result["missing"]["numeric"] == ""
        assert result["missing"]["hidden"] is True
        assert result["missing"]["state"] == "na"
        assert result["unsupported"]["text"] == "—"
        assert result["unsupported"]["hidden"] is True
        assert result["missing"]["text"] != result["zero"]["text"]
        # Current keeps the readable text colour and its own numeric sign; the
        # active-power convention is never borrowed by another quantity.
        for current in (result["positiveCurrent"], result["negativeCurrent"]):
            assert current["colour"] == "rgb(217, 255, 230)", current
            assert "power-" not in current["klass"], current
            assert current["sign"] == "", current
        assert result["positiveCurrent"]["text"] == "5.50"
        assert result["negativeCurrent"]["text"] == "-5.50"
        # Red/green is presentation only: no warning or fault is raised.
        assert result["staleBadge"] is True
        assert "error" not in result["activeClasses"]
        assert "unexpected" not in result["activeClasses"]
        assert result["acSummary"]["colour"] == POWER_NEGATIVE
        assert "-130" in result["acSummary"]["text"]
        assert result["batterySummary"]["colour"] == POWER_NEGATIVE
        assert "-90" in result["batterySummary"]["text"]
        page.close()
        browser.close()


def test_history_series_and_quadrant_use_channel_and_quantity_colours(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        # Phase-resolved active power keeps stable channel identity; Total is
        # silver-white and never changes colour with the value sign.
        fills = page.evaluate("""() => {
          const out = {};
          for (const circle of document.querySelectorAll(
               '#history-plot circle[data-series]'))
            out[circle.getAttribute('data-series')] = circle.getAttribute('fill');
          return out;
        }""")
        assert fills["inverter_active_power_l1"] == PHASE["l1"]
        assert fills["inverter_active_power_l2"] == PHASE["l2"]
        assert fills["inverter_active_power_l3"] == PHASE["l3"]
        assert fills["inverter_active_power_total"] == PHASE["total"]
        assert "255, 139, 209" not in page.evaluate(
            "() => [...document.querySelectorAll('#history-plot *')]"
            ".map(e => getComputedStyle(e).fill + getComputedStyle(e).stroke)"
            ".join(' ')")
        header = page.evaluate("""() => Object.fromEntries(
          ['l1','l2','l3','total'].map(phase => [phase, getComputedStyle(
            document.querySelector(`.ac-table thead th[data-phase=${phase}]`)
          ).color]))""")
        assert header["l1"] == "rgb(53, 224, 255)"
        assert header["l2"] == "rgb(109, 214, 156)"
        assert header["l3"] == "rgb(235, 198, 91)"
        assert header["total"] == "rgb(226, 232, 240)"
        # Single-channel quantity history uses the quantity colour (and a
        # stable neutral series colour for non-phase active power).
        page.locator("#history-group").select_option("battery")
        page.wait_for_timeout(500)
        power = page.locator("#history-plot circle[data-series=battery1_power]").first
        power.wait_for(timeout=10000)
        assert power.get_attribute("fill") == PHASE["total"]
        page.locator("#history-fields button[data-field=U]").click()
        page.wait_for_timeout(500)
        voltage = page.locator("#history-plot circle[data-series=battery1_voltage]").first
        voltage.wait_for(timeout=10000)
        assert voltage.get_attribute("fill") == "#55c7f3"
        page.locator("#history-fields button[data-field=I]").click()
        page.wait_for_timeout(500)
        current = page.locator("#history-plot circle[data-series=battery1_current]").first
        current.wait_for(timeout=10000)
        assert current.get_attribute("fill") == "#42d6b0"
        # Quadrant vector: Total is silver-white, a selected phase keeps its
        # identity colour, and the numeric P readout follows the sign.
        quadrant = page.evaluate("""() => {
          const endpoint = document.querySelector('#pq-plot .vector-endpoint');
          const p = [...document.querySelectorAll('#pq-calculations span')]
            .find(row => row.textContent.startsWith('Active power (P)'));
          return {fill: endpoint?.getAttribute('fill'),
                  pColour: p ? getComputedStyle(p.querySelector('strong')).color : null,
                  pClass: p?.querySelector('strong').className};
        }""")
        assert quadrant["fill"] == PHASE["total"]
        assert quadrant["pColour"] == POWER_POSITIVE
        assert quadrant["pClass"] == "power-positive"
        page.locator("#show-l1").check()
        page.wait_for_timeout(400)
        phase_quadrant = page.evaluate("""() => {
          const endpoint = document.querySelector('#pq-plot .vector-endpoint');
          return {fill: endpoint?.getAttribute('fill'),
                  vector: [...document.querySelectorAll('#pq-plot line')]
                    .find(line => line.getAttribute('class') === 'vector')
                    ?.getAttribute('stroke')};
        }""")
        assert phase_quadrant["fill"] == PHASE["l1"]
        assert phase_quadrant["vector"] == PHASE["l1"]
        page.close()
        browser.close()


def test_collapsed_panels_and_responsive_layout_keep_the_colour_language(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        _render_fresh(page, workspace_service["first"].id)
        page.locator("#workspace-collapse").click()
        page.wait_for_timeout(400)
        summaries = page.evaluate("""() => [...document.querySelectorAll(
          '[data-panel-summary]')].map(node => ({
            id: node.dataset.panelSummary,
            text: node.textContent,
            coloured: [...node.querySelectorAll('span')].map(span => ({
              text: span.textContent, className: span.className,
              colour: getComputedStyle(span).color})),
          }))""")
        by_id = {item["id"]: item for item in summaries}
        assert set(by_id) == set(PANELS)
        for panel in ("ac-inverter", "ac-pcc", "ac-load", "dc-input", "battery", "quadrant"):
            text = by_id[panel]["text"]
            if text == "not available":
                continue
            assert any(part["className"] in (
                "power-positive", "power-negative", "power-zero")
                for part in by_id[panel]["coloured"]), (panel, text)
        for panel in ("ac-inverter", "battery"):
            for part in by_id[panel]["coloured"]:
                assert part["colour"] in (POWER_POSITIVE, POWER_NEGATIVE, ZERO), part
        assert any(part["colour"] == POWER_POSITIVE
                   for part in by_id["ac-inverter"]["coloured"])
        assert by_id["history"]["text"]
        page.locator("#workspace-expand").click()
        page.wait_for_timeout(300)
        for width, height in ((1665, 895), (1366, 900), (1024, 900),
                              (976, 1050), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(250)
            assert page.evaluate(
                "document.documentElement.scrollWidth > "
                "document.documentElement.clientWidth + 1") is False, width
            colours = _backgrounds(page, [
                "#battery-measurements [data-channel=battery1_voltage] .meter-level.pos",
                "#battery-measurements [data-channel=battery1_current] .meter-level.pos",
                "#battery-measurements [data-channel=battery1_power] .meter-level.pos",
            ])
            assert colours[
                "#battery-measurements [data-channel=battery1_voltage] .meter-level.pos"] == VOLTAGE
            assert colours[
                "#battery-measurements [data-channel=battery1_current] .meter-level.pos"] == CURRENT
            assert colours[
                "#battery-measurements [data-channel=battery1_power] .meter-level.pos"] in (
                    POWER_POSITIVE, POWER_NEGATIVE)
        page.close()
        browser.close()
