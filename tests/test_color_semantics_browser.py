"""Browser acceptance for the consistent electrical-measurement colour language.

The colour authorities are independent:

* quantity identity  -> animated-bar primary colour
* phase/channel      -> headings, selectors and history series
* active-power sign  -> numeric readouts and signed bar segments only
* operational status -> warning/fault styling, never derived from power sign
"""
import pytest

from test_workspace_browser import PANELS, open_viewer, workspace_service  # noqa: F401

VOLTAGE = "rgb(53, 224, 255)"        # #35e0ff
CURRENT = "rgb(46, 230, 196)"        # #2ee6c4
REACTIVE = "rgb(255, 176, 0)"        # #ffb000
APPARENT = "rgb(166, 205, 188)"      # #a6cdbc
NONACTIVE = "rgb(166, 205, 188)"     # #a6cdbc
PF = "rgb(166, 205, 188)"            # #a6cdbc
FREQUENCY = "rgb(166, 205, 188)"     # #a6cdbc
SOC = "rgb(66, 184, 160)"            # #42b8a0
ZERO = "rgb(143, 183, 165)"          # #8fb7a5
UNAVAILABLE = "rgb(92, 124, 108)"    # #5c7c6c
POWER_FORWARD = "rgb(255, 83, 72)"   # #ff5348  (--electrical-active-forward)
POWER_REVERSE = "rgb(43, 255, 136)"  # #2bff88  (--electrical-active-reverse)
POWER_POSITIVE = POWER_FORWARD
POWER_NEGATIVE = POWER_REVERSE
PHASE = {"l1": "#35e0ff", "l2": "#c792ff", "l3": "#ff7ad9",
         "total": "#d9ffe6"}


def _render_fresh(page, device_id):
    """Render the stored snapshot as a fresh cycle (the fixture service has no
    worker, so its status starts stale and would otherwise leave meters at rest)."""
    page.evaluate("""async id => {
      const measurements = await import('/static/js/measurements.js');
      const workspace = await import('/static/js/workspace.js');
      const {quadrantSummary} = await import('/static/js/quadrant.js');
      const snapshot = await (await fetch(`/api/v1/devices/${id}/latest`)).json();
      measurements.renderMeasurements(snapshot, {id}, {fresh: true});
      workspace.updateSummaries({snapshot, status: {fresh: true},
        quadrant: quadrantSummary(snapshot)});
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
          const neg = cell.querySelector('.meter-level.neg');
          const instant = cell.querySelector('.meter-instant');
          if (!level || !neg || !instant) return {missingMeter: selector};
          return {boundary: cell.dataset.powerBoundary || '',
            direction: cell.dataset.direction || '',
            unvalidated: cell.dataset.directionUnvalidated || '',
            sign: cell.dataset.sign || '', state: cell.dataset.meterState || '',
            pos: getComputedStyle(level).backgroundColor,
            neg: getComputedStyle(neg).backgroundColor,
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
        for state in active_states:
            boundary = state["boundary"]
            assert boundary in {"inverter_ac", "battery", "pv_dc",
                                "grid_pcc", "load_eps"}, state
            if state["sign"] == "positive":
                expected_pos = {
                    "inverter_ac": POWER_FORWARD,
                    "battery": POWER_REVERSE,
                    "pv_dc": POWER_FORWARD,
                    "grid_pcc": ZERO,
                    "load_eps": ZERO,
                }[boundary]
                assert state["pos"] == expected_pos, state
            elif state["sign"] == "negative":
                expected_neg = {
                    "inverter_ac": POWER_REVERSE,
                    "battery": POWER_FORWARD,
                    "pv_dc": ZERO,
                    "grid_pcc": ZERO,
                    "load_eps": ZERO,
                }[boundary]
                assert state["neg"] == expected_neg, state
            else:
                assert state["state"] in ("zero", "na"), state
                assert state["instant"] == ZERO, state
            # Unvalidated boundaries never use directional red/green.
            if boundary in {"grid_pcc", "load_eps"}:
                assert state["pos"] == ZERO and state["neg"] == ZERO, state
                assert state["instant"] == ZERO, state
                assert state["direction"] in ("unvalidated", "zero", ""), state
            if boundary == "battery":
                if state["direction"] == "zero":
                    assert state["pos"] == ZERO and state["neg"] == ZERO, state
                else:
                    assert state["pos"] == POWER_REVERSE, state
                    assert state["neg"] == POWER_FORWARD, state
            assert state["instant"] in (POWER_FORWARD, POWER_REVERSE, ZERO), state
        assert colours[
            "td[data-channel=inverter_apparent_power_l1] .meter-level.pos"] == APPARENT
        assert colours[
            "td[data-channel=inverter_calculated_pf_l1] .meter-level.pos"] == PF
        assert colours[
            "td[data-channel=inverter_active_power_l1] .meter-peak.pos"] == POWER_FORWARD
        assert colours[
            "td[data-channel=inverter_active_power_l1] .meter-peak.neg"] == POWER_REVERSE
        assert page.locator(
            "#ac-keys [data-channel=pcc_active_power_total]").evaluate(
                "e => getComputedStyle(e).borderLeftColor") == ZERO
        # The ARI standard is defined once and both reference and SOFAR alias
        # tokens resolve to the same exact values.
        tokens = page.evaluate("""() => {
          const style = getComputedStyle(document.documentElement);
          const names = ['--electrical-voltage', '--electrical-current',
            '--electrical-active-forward', '--electrical-active-reverse',
            '--electrical-active-zero', '--electrical-reactive',
            '--electrical-apparent', '--electrical-pf',
            '--electrical-frequency', '--electrical-unavailable',
            '--plot-p', '--plot-q', '--plot-angle',
            '--quantity-voltage','--quantity-current',
            '--quantity-reactive','--quantity-apparent','--quantity-nonactive',
            '--quantity-pf','--quantity-frequency','--quantity-soc',
            '--quantity-zero','--power-positive','--power-negative',
            '--phase-l1','--phase-l2','--phase-l3','--phase-total',
            '--phase-a','--phase-b','--phase-c','--phase-t'];
          return Object.fromEntries(names.map(n => [n,
            style.getPropertyValue(n).trim()]));
        }""")
        assert tokens["--electrical-voltage"] == "#35e0ff"
        assert tokens["--electrical-current"] == "#2ee6c4"
        assert tokens["--electrical-active-forward"] == "#ff5348"
        assert tokens["--electrical-active-reverse"] == "#2bff88"
        assert tokens["--electrical-active-zero"] == "#8fb7a5"
        assert tokens["--electrical-reactive"] == "#ffb000"
        assert tokens["--electrical-apparent"] == "#a6cdbc"
        assert tokens["--electrical-pf"] == "#a6cdbc"
        assert tokens["--electrical-frequency"] == "#a6cdbc"
        assert tokens["--electrical-unavailable"] == "#5c7c6c"
        assert tokens["--plot-p"] == "#ff5348"
        assert tokens["--plot-q"] == "#ffb000"
        assert tokens["--plot-angle"] == "#a6cdbc"
        assert tokens["--quantity-voltage"] == "#35e0ff"
        assert tokens["--quantity-current"] == "#2ee6c4"
        assert tokens["--quantity-reactive"] == "#ffb000"
        assert tokens["--quantity-apparent"] == "#a6cdbc"
        assert tokens["--quantity-nonactive"] == "#a6cdbc"
        assert tokens["--quantity-pf"] == "#a6cdbc"
        assert tokens["--quantity-frequency"] == "#a6cdbc"
        assert tokens["--quantity-soc"] == "#42b8a0"
        assert tokens["--quantity-zero"] == "#8fb7a5"
        assert tokens["--power-positive"] == "#ff5348"
        assert tokens["--power-negative"] == "#2bff88"
        for phase, value in PHASE.items():
            assert tokens[f"--phase-{phase}"] == value
        assert tokens["--phase-a"] == "#35e0ff"
        assert tokens["--phase-b"] == "#c792ff"
        assert tokens["--phase-c"] == "#ff7ad9"
        assert tokens["--phase-t"] == "#d9ffe6"
        rendered = page.evaluate("""() => [
          ...document.querySelectorAll('.ac-table thead th[data-phase]'),
          ...document.querySelectorAll('.history-legend span[data-series]'),
        ].map(node => getComputedStyle(node).color)""")
        assert all(colour in {
            "rgb(53, 224, 255)", "rgb(199, 146, 255)",
            "rgb(255, 122, 217)", "rgb(217, 255, 230)"} for colour in rendered), rendered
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
            const span = [...node.querySelectorAll('span')].find(item =>
              item.classList.contains('electrical-active-forward') ||
              item.classList.contains('electrical-active-reverse') ||
              item.classList.contains('electrical-active-zero'));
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
        # Current uses the current quantity token and its own numeric sign;
        # the active-power direction convention is never borrowed.
        for current in (result["positiveCurrent"], result["negativeCurrent"]):
            assert current["colour"] == CURRENT, current
            assert "electrical-current" in current["klass"], current
            assert "power-" not in current["klass"], current
            assert current["sign"] == "", current
        assert result["positiveCurrent"]["text"] == "5.50"
        assert result["negativeCurrent"]["text"] == "-5.50"
        assert result["positive"]["klass"].find("electrical-active-forward") >= 0
        assert result["negative"]["klass"].find("electrical-active-reverse") >= 0
        # Direction colours are presentation only: no warning or fault is raised.
        assert result["staleBadge"] is True
        assert "error" not in result["activeClasses"]
        assert "unexpected" not in result["activeClasses"]
        assert result["acSummary"]["colour"] == POWER_REVERSE
        assert "-130" in result["acSummary"]["text"]
        # Native battery sign is charge-positive: -90 W is discharging (forward red).
        assert result["batterySummary"]["colour"] == POWER_FORWARD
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
        old_channel_colors = {"rgb(109, 214, 156)", "rgb(235, 198, 91)"}
        rendered_history = page.evaluate(
            "() => [...document.querySelectorAll('#history-plot *')]"
            ".map(e => getComputedStyle(e).fill + ' ' + getComputedStyle(e).stroke)"
            ".join(' ')")
        assert all(colour not in rendered_history for colour in old_channel_colors)
        header = page.evaluate("""() => Object.fromEntries(
          ['l1','l2','l3','total'].map(phase => [phase, getComputedStyle(
            document.querySelector(`.ac-table thead th[data-phase=${phase}]`)
          ).color]))""")
        assert header["l1"] == "rgb(53, 224, 255)"
        assert header["l2"] == "rgb(199, 146, 255)"
        assert header["l3"] == "rgb(255, 122, 217)"
        assert header["total"] == "rgb(217, 255, 230)"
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
        assert voltage.get_attribute("fill") == "#35e0ff"
        page.locator("#history-fields button[data-field=I]").click()
        page.wait_for_timeout(500)
        current = page.locator("#history-plot circle[data-series=battery1_current]").first
        current.wait_for(timeout=10000)
        assert current.get_attribute("fill") == "#2ee6c4"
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
        assert "electrical-active-forward" in quadrant["pClass"]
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
            assert any("electrical-active-" in part["className"]
                       for part in by_id[panel]["coloured"]), (panel, text)
        for panel in ("ac-inverter", "battery"):
            active = [part for part in by_id[panel]["coloured"]
                      if "electrical-active-" in part["className"]]
            assert active
            for part in active:
                assert part["colour"] in (POWER_FORWARD, POWER_REVERSE, ZERO), part
        assert any(part["colour"] == POWER_FORWARD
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
                    POWER_FORWARD, POWER_REVERSE, ZERO)
        page.close()
        browser.close()
