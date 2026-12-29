"""Browser acceptance for v0.8.2 measurement origin and quality indicators.

Synthetic isolated fixtures only; no operational device or service is used.
The tests verify presentation semantics and that existing calculation values
and eligibility metadata remain numerically identical.
"""
import json
from pathlib import Path

import pytest

from test_workspace_browser import open_viewer, workspace_service  # noqa: F401
from test_history_layers_browser import history_service  # noqa: F401
from test_diagnostic_browser import diagnostic_service  # noqa: F401

POWER_POSITIVE = "rgb(255, 83, 72)"
POWER_NEGATIVE = "rgb(43, 255, 136)"
WARNING = "rgb(255, 176, 0)"
VOLTAGE = "rgb(53, 224, 255)"
CURRENT = "rgb(46, 230, 196)"
REACTIVE = "rgb(255, 176, 0)"
APPARENT = "rgb(166, 205, 188)"
PF = "rgb(166, 205, 188)"
NONACTIVE = "rgb(166, 205, 188)"
DEFAULT_TEXT = "rgb(217, 255, 230)"
MUTED = "rgb(107, 138, 122)"
ZERO = "rgb(143, 183, 165)"
UNAVAILABLE = "rgb(92, 124, 108)"


def indicator(page, selector):
    return page.locator(f"{selector} .measurement-indicator")


def read_cell(page, channel):
    return page.evaluate("""channel => {
      const cell = document.querySelector(`td[data-channel="${channel}"]`);
      if (!cell) return null;
      const strong = cell.querySelector('strong');
      const marker = cell.querySelector('.measurement-indicator');
      return {
        value: strong.textContent.replace(/[*†≈]/g, ''),
        rawValue: strong.textContent,
        symbol: marker ? marker.textContent : null,
        origin: cell.dataset.origin,
        qualification: cell.dataset.qualification,
        diagnostic: cell.dataset.diagnostic,
        colour: getComputedStyle(strong).color,
        badge: cell.querySelector('.diagnostic-badge') !== null,
        className: cell.className,
        title: strong.title,
        markerTitle: marker ? marker.getAttribute('title') : null,
        markerTooltip: marker ? marker.dataset.measurementTooltip || '' : '',
        markerAria: marker ? marker.getAttribute('aria-label') : '',
        markerTabindex: marker ? marker.getAttribute('tabindex') : null,
        indicatorMinWidth: marker ? getComputedStyle(marker).minWidth : null,
      };
    }""", channel)


def _render_fresh(page, device_id):
    page.evaluate("""async id => {
      const measurements = await import('/static/js/measurements.js');
      const snapshot = await (await fetch(`/api/v1/devices/${id}/latest`)).json();
      measurements.renderMeasurements(snapshot, {id}, {fresh: true});
    }""", device_id)


def open_history(page, service):
    page.add_init_script(
        "try{localStorage.setItem('ari-sofar-viewer-theme', 'instrument')}catch(e){}")
    page.goto(service["url"])
    page.locator("#device-select option").first.wait_for(state="attached",
                                                         timeout=20000)
    page.locator("#footer-cycle").get_by_text(
        service["device"].name, exact=False).wait_for(timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)


def test_measurement_symbol_semantics_and_tooltips(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        _render_fresh(page, workspace_service["first"].id)
        # Directly reported supported values have no origin symbol.
        reported = read_cell(page, "ac_voltage_l1")
        assert reported["symbol"] == ""
        assert reported["origin"] == "reported"
        assert reported["badge"] is False
        assert reported["colour"] == VOLTAGE
        direct_power = read_cell(page, "inverter_active_power_l1")
        assert direct_power["symbol"] == ""
        assert direct_power["origin"] == "reported"
        # Calculated quantities get the subtle asterisk and retained color.
        apparent = read_cell(page, "inverter_apparent_power_l1")
        assert apparent["symbol"] == "*"
        assert apparent["origin"] == "calculated"
        assert apparent["colour"] == APPARENT
        assert "S = U_RMS × I_RMS" in apparent["title"]
        assert "Calculated by ARI SOFAR Monitor" in apparent["title"]
        assert "Source measurements:" in apparent["title"]
        assert "ac_voltage_l1" in apparent["title"]
        assert "inverter_current_l1" in apparent["title"]
        assert "0x" in apparent["title"]
        assert "Source location:" in apparent["title"]
        assert "Assumption:" in apparent["title"]
        assert "Calculation eligibility:" in apparent["title"]
        assert apparent["markerTabindex"] == "0"
        assert apparent["markerTitle"] is None
        assert "S = U_RMS × I_RMS" in apparent["markerTooltip"]
        assert "Measurement origin" in apparent["markerTooltip"]
        assert "Indicator *" in apparent["markerAria"]
        assert apparent["indicatorMinWidth"] not in ("0px", "auto")
        # Nonactive magnitude and PF are calculated; formulas and source
        # metadata come from the backend calculation objects.
        nonactive = read_cell(page, "inverter_non_active_power_l1")
        pf = read_cell(page, "inverter_calculated_pf_l1")
        # This synthetic evidence has |P| > U·I: N is withheld, never
        # clamped or fabricated, while its formula/provenance stay available.
        assert nonactive["value"] == "—" and nonactive["symbol"] == ""
        assert "N = √(S² − P²)" in nonactive["title"]
        assert "P magnitude exceeds U·I" in nonactive["title"]
        assert pf["symbol"] == "*"
        assert "PF = P / S" in pf["title"]
        assert "OUTSIDE EXPECTED" in pf["title"]
        assert "Calculation eligibility:" in pf["title"]
        # Exercise the valid calculated N presentation using the same
        # authoritative calculation object shape from a synthetic render-only
        # diagnostic snapshot with a valid triangle.
        valid_n = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          const existing = snapshot.derived.inverter_non_active_power_l1;
          snapshot.derived.inverter_non_active_power_l1 = {
            ...existing, value: 150.5, p_exceeds_s: false};
          const p = snapshot.measurements.find(m => m.name === 'inverter_active_power_l1');
          p.value = 120;
          measurements.renderMeasurements(snapshot, {id: 'inverter_history'}, {fresh: true});
          const cell = document.querySelector('td[data-channel=inverter_non_active_power_l1]');
          const marker = cell.querySelector('.measurement-indicator');
          return {text: cell.querySelector('strong').textContent,
            symbol: marker.textContent, title: cell.querySelector('strong').title,
            aria: marker.getAttribute('aria-label')};
        }""")
        assert valid_n["symbol"] == "*"
        assert valid_n["text"] == "150.5"
        assert "N = √(S² − P²)" in valid_n["title"]
        assert "Indicator *" in valid_n["aria"]
        assert "0x" in valid_n["title"]
        # Candidate reported PF is unvalidated (dagger) but not calculated.
        candidate = read_cell(page, "inverter_power_factor_l1_candidate")
        if candidate is not None:
            assert candidate["symbol"] == "†"
            assert "Unvalidated measurement source" in candidate["title"]
            assert candidate["origin"] == "reported"
        # Unsupported reactive Q is unavailable, not dagger-qualified.
        q = read_cell(page, "inverter_reactive_power_l1")
        if q is not None and q["value"] == "—":
            assert q["symbol"] == ""
            assert q["indicatorMinWidth"] not in ("0px", "auto")
        # No old permanent DIAG badge remains anywhere; the legend is rendered
        # once near the measurement workspace.
        assert page.locator(".diagnostic-badge").count() == 0
        assert page.locator(".measurement-indicator-legend").count() == 1
        legend = page.locator("#measurement-indicator-legend").inner_text()
        for text in ("Calculated by ARI SOFAR Monitor",
                     "Diagnostic or unvalidated source",
                     "Estimated from an explicit assumption",
                     "Unavailable measurement"):
            assert text in legend
        assert page.locator(".measurement-indicator-legend").evaluate(
            "e => getComputedStyle(e).color") == MUTED
        # Battery capacity is an existing calculated documented-candidate
        # estimate; with explicit inferred metadata it uses *≈ without
        # creating a new measurement.
        capacity = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          measurements.renderMeasurements(snapshot, {id: 'inverter_history',
            battery_capacity_inferred: {
              nominal_kwh: 10.24, method: 'calculated_from_module_profile',
              validation_status: 'documented_candidate',
              derivation: '2 groups × 1 pack × 5.12 kWh nominal per module',
              limitations: 'Nominal energy, not usable energy',
              sources: ['manufacturer datasheet', 'equipment-reported module name 0x9007']}},
            {fresh: true});
          const marker = document.querySelector(
            '#battery-measurements [data-derived=capacity] .measurement-indicator');
          return {symbol: marker.textContent,
            aria: marker.getAttribute('aria-label')};
        }""")
        assert capacity["symbol"] == "*≈"
        assert "estimated" in capacity["aria"].lower()
        assert "explicit assumption" in capacity["aria"].lower()
        # Calculated values still equal the authoritative backend values.
        values = page.evaluate("""async () => {
          const {formatValue} = await import('/static/js/formatting.js');
          const {renderMeasurements} = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          renderMeasurements(snapshot, {id: 'inverter_history'}, {fresh: true});
          const out = {};
          for (const phase of ['l1', 'l2', 'l3']) {
            out[`inverter_apparent_power_${phase}`] =
              formatValue(snapshot.derived[`inverter_apparent_power_${phase}`].value,
                `inverter_apparent_power_${phase}`, 'VA');
            out[`inverter_non_active_power_${phase}`] =
              formatValue(snapshot.derived[`inverter_non_active_power_${phase}`].value,
                `inverter_non_active_power_${phase}`, 'VA');
            if (snapshot.derived[`inverter_calculated_pf_${phase}`])
              out[`inverter_calculated_pf_${phase}`] =
                formatValue(snapshot.derived[`inverter_calculated_pf_${phase}`].value,
                  `inverter_calculated_pf_${phase}`, '1');
          }
          return {out, snapshot};
        }""")
        for channel, expected in values["out"].items():
            cell = read_cell(page, channel)
            assert cell["value"] == expected, (channel, cell["value"], expected)
        # Provide direct evidence of numerical/eligibility equivalence from
        # the same latest snapshot used by the viewer.
        snap = values["snapshot"]
        by_name = {m["name"]: m["value"] for m in snap["measurements"]}
        u = by_name["ac_voltage_l1"]
        i = by_name["inverter_current_l1"]
        p = by_name["inverter_active_power_l1"]
        s_expected = u * i
        assert snap["derived"]["inverter_apparent_power_l1"]["value"] == pytest.approx(s_expected)
        assert snap["derived"]["inverter_calculated_pf_l1"]["value"] == pytest.approx(p / s_expected)
        assert snap["derived"]["inverter_non_active_power_l1"]["p_exceeds_s"] is True
        assert snap["derived"]["inverter_non_active_power_l1"]["value"] is None
        assert not errors, errors
        page.close()
        browser.close()


def test_diagnostic_color_restoration_and_warning_independence(diagnostic_service):
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id = diagnostic_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.add_init_script(
            "try{localStorage.setItem('ari-sofar-viewer-theme', 'instrument')}catch(e){}")
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC LABOR").wait_for(timeout=8000)
        page.wait_for_timeout(700)
        _render_fresh(page, device_id)
        l1 = page.locator("td[data-channel=inverter_active_power_l1]")
        l3 = page.locator("td[data-channel=inverter_active_power_l3]")
        assert l1.locator(".measurement-indicator").inner_text() == "†"
        assert l3.locator(".measurement-indicator").inner_text() == "†"
        assert l1.locator("strong").evaluate("e => getComputedStyle(e).color") == POWER_POSITIVE
        assert l3.locator("strong").evaluate("e => getComputedStyle(e).color") == POWER_NEGATIVE
        # Bars keep ordinary active-power sign colours and no orange override.
        for cell in (l1, l3):
            styles = cell.evaluate("""c => {
              const pos = c.querySelector('.meter-level.pos');
              const neg = c.querySelector('.meter-level.neg');
              return {pos: getComputedStyle(pos).backgroundColor,
                      neg: getComputedStyle(neg).backgroundColor,
                      shadow: getComputedStyle(c).boxShadow,
                      badge: c.querySelector('.diagnostic-badge')};
            }""")
            assert styles["pos"] == POWER_POSITIVE
            assert styles["neg"] == POWER_NEGATIVE
            assert styles["badge"] is None
            assert "255, 176, 0" not in styles["shadow"]
        # Calculated PF and diagnostic nonactive keep ordinary colors/bars.
        pf = page.locator("td[data-channel=inverter_calculated_pf_l1]")
        n = page.locator("td[data-channel=inverter_non_active_power_l1]")
        assert pf.locator(".measurement-indicator").inner_text() == "*†"
        assert n.locator(".measurement-indicator").inner_text() == "*†"
        assert pf.locator("strong").evaluate("e => getComputedStyle(e).color") == PF
        assert n.locator("strong").evaluate("e => getComputedStyle(e).color") == APPARENT
        assert pf.locator(".meter-level.pos").evaluate(
            "e => getComputedStyle(e).backgroundColor") == PF
        assert "PF = P / S" in pf.locator("strong").get_attribute("title")
        assert "N = √(S² − P²)" in n.locator("strong").get_attribute("title")
        assert "not eligible" in pf.locator(
            ".measurement-indicator").get_attribute("aria-label").lower()
        # Q unsupported remains unavailable and has no dagger.
        q = page.locator("td[data-channel=inverter_reactive_power_l1]")
        assert q.locator("strong").inner_text() == "—"
        assert q.locator(".measurement-indicator").inner_text() == ""
        # Existing warning/status language is independent of quantity colors.
        assert page.locator(".diagnostic-badge").count() == 0
        page.close()
        browser.close()


def test_stale_warning_color_remains_operational(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)

        def stale(route):
            response = route.fetch()
            body = response.json()
            body["fresh"] = False
            body["last_success_at"] = "2026-01-01T00:00:00+00:00"
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        page.route("**/diagnostics", stale)
        page.evaluate("() => import('/static/js/measurements.js').then(m => m.renderMeasurements(null))")
        page.evaluate("""async () => {
          const {latest} = await import('/static/js/api.js');
          const m = await import('/static/js/measurements.js');
          const s = await latest('inverter_history');
          m.renderMeasurements(s, {id: 'inverter_history'}, {fresh: false});
        }""")
        page.wait_for_timeout(300)
        assert page.locator("#ac-stale").is_visible()
        assert page.locator("#ac-stale").evaluate(
            "e => getComputedStyle(e).color") == WARNING
        # Stale is an operational warning; the numeric value retains its text
        # and symbol but uses the standard muted neutral quality token.
        apparent = read_cell(page, "inverter_apparent_power_l1")
        assert apparent["symbol"] == "*"
        assert apparent["colour"] == UNAVAILABLE
        page.close()
        browser.close()


def test_measurement_history_legends_inspector_and_focus(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        # Reported active-power legend has no origin symbol.
        segments = page.locator("#history-legend > span")
        legend_text = page.locator("#history-legend").inner_text()
        assert "*" not in legend_text
        # Calculated Apparent S series identify each phase and total channel.
        page.locator("#history-fields button[data-field=S]").click()
        page.locator("#history-plot circle[data-series=inverter_apparent_power_l1]").first.wait_for(
            timeout=10000)
        page.wait_for_timeout(300)
        assert page.locator("#history-legend .measurement-indicator").count() >= 1
        assert page.locator("#history-legend").inner_text().count("*") >= 1
        assert page.locator("#history-plot circle[data-series=inverter_apparent_power_l1]").first.get_attribute(
            "data-origin") == "calculated"
        # Selecting a calculated sample identifies origin beside the value and
        # exposes formula/source/assumption/eligibility in technical evidence.
        page.locator("#history-plot circle[data-series=inverter_apparent_power_l1]").last.click(
            force=True)
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        page.wait_for_timeout(400)
        assert "Selected" in page.locator("#inspector-state").inner_text()
        measurement_span = page.locator("#sample-summary span").nth(1)
        assert "*" in measurement_span.inner_text()
        assert measurement_span.locator(".measurement-indicator").inner_text() == "*"
        details = page.locator("#sample-details").text_content()
        for phrase in ("Measurement origin", "Calculated by ARI SOFAR Monitor",
                       "Calculation formula", "S = U_RMS × I_RMS",
                       "Source measurements", "ac_voltage_l1", "inverter_current_l1",
                       "Register", "Original words", "Calculation assumptions",
                       "Source location"):
            assert phrase in details, phrase
        # Calculated series stays calculated in Focus Mode with preserved plot
        # geometry and symbols; no symbol is drawn on every plotted sample.
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(600)
        assert page.locator(".workstation").get_attribute("data-focus-panel") == "history"
        assert page.locator("#history-legend").inner_text().count("*") >= 1
        assert page.locator("#history-plot circle").first.get_attribute("data-origin") == "calculated"
        assert not page.locator("#history-plot circle .measurement-indicator").count()
        assert page.locator("#history-plot").evaluate(
            "e => e.getBoundingClientRect().height") > 300
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(400)
        # Trend remains a derived visualization layer, not a calculated
        # electrical measurement symbol.
        page.locator("#history-layer-trend").check()
        page.wait_for_timeout(300)
        assert "derived" in page.locator("#history-legend").inner_text()
        assert not errors, errors
        page.close()
        browser.close()


def test_history_diagnostic_series_symbol_and_inspector(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "gapped":
        pytest.skip("diagnostic history symbol coverage uses the gapped fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_history(page, history_service)
        page.locator("#history-window").select_option("1800")
        page.wait_for_timeout(400)
        page.locator("#history-group").select_option("bms")
        page.wait_for_timeout(300)
        page.locator("#history-fields button[data-field=SOC]").click()
        page.locator("#history-plot circle[data-evidence-id]").first.wait_for(timeout=10000)
        page.wait_for_timeout(300)
        assert "†" in page.locator("#history-legend").inner_text()
        circle = page.locator("#history-plot circle[data-evidence-id]").first
        assert circle.get_attribute("data-qualification") == "diagnostic"
        circle.click()
        page.locator("#sample-summary").get_by_text("Timestamp (UTC)", exact=False).wait_for()
        assert "†" in page.locator("#sample-summary").inner_text()
        details = page.locator("#sample-details").text_content()
        assert "Diagnostic stored observation" in details
        assert "not calculation-eligible" in details
        assert "original words" in details.lower()
        page.close()
        browser.close()


def test_quadrant_readout_symbols_and_geometry_preserved(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        page.locator("#show-l1").check()
        page.wait_for_timeout(400)
        page.evaluate("""async () => {
          const {renderQuadrant} = await import('/static/js/quadrant.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          snapshot.derived.inverter_non_active_power_l1 = {
            ...snapshot.derived.inverter_non_active_power_l1,
            value: 150.5, p_exceeds_s: false};
          renderQuadrant(snapshot);
        }""")
        readouts = page.evaluate("""() => {
          const rows = {};
          for (const row of document.querySelectorAll('#pq-calculations span')) {
            const label = row.querySelector('b')?.textContent;
            const strong = row.querySelector('strong');
            rows[label] = {text: strong?.textContent,
              symbol: row.querySelector('.measurement-indicator')?.textContent || '',
              title: row.dataset.title || '',
              colour: strong ? getComputedStyle(strong).color : null};
          }
          const svg = document.querySelector('#pq-plot');
          return {rows, radius: +svg.dataset.radius,
            plotWidth: +svg.dataset.plotWidth, plotHeight: +svg.dataset.plotHeight};
        }""")
        rows = readouts["rows"]
        assert rows["Apparent power (S)"]["symbol"] == "*"
        assert rows["Nonactive power (N)"]["symbol"] == "*"
        assert rows["Power factor (PF)"]["symbol"] == "*"
        assert rows["Power vector angle"]["symbol"] == "*"
        assert "display-only" in rows["Power vector angle"]["title"].lower()
        assert "not a backend" in rows["Power vector angle"]["title"].lower()
        assert "S = U_RMS × I_RMS" in rows["Apparent power (S)"]["title"]
        assert "N = √(S² − P²)" in rows["Nonactive power (N)"]["title"]
        assert "PF = P / S" in rows["Power factor (PF)"]["title"]
        assert "Source measurements" in rows["Apparent power (S)"]["title"]
        assert rows["Active power (P)"]["symbol"] == ""
        # Existing geometry and sign color are unchanged by presentation.
        assert readouts["plotWidth"] == readouts["plotHeight"]
        assert rows["Active power (P)"]["colour"] in (
            POWER_POSITIVE, POWER_NEGATIVE, ZERO, UNAVAILABLE)
        page.locator("[data-focus-toggle=quadrant]").click()
        page.wait_for_timeout(600)
        focused = page.evaluate("""() => {
          const svg = document.querySelector('#pq-plot');
          return {plotWidth: +svg.dataset.plotWidth, plotHeight: +svg.dataset.plotHeight,
            sSymbol: [...document.querySelectorAll('#pq-calculations span')]
              .find(r => r.querySelector('b')?.textContent === 'Apparent power (S)')
              ?.querySelector('.measurement-indicator')?.textContent};
        }""")
        assert focused["plotWidth"] > readouts["plotWidth"]
        assert focused["plotWidth"] == focused["plotHeight"]
        assert focused["sSymbol"] == "*"
        page.locator("[data-focus-toggle=quadrant]").click()
        page.wait_for_timeout(300)
        page.close()
        browser.close()


def test_indicator_elements_are_reused_not_rebuilt(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        reused = page.evaluate("""async () => {
          const m = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          const cell = document.querySelector('td[data-channel=inverter_apparent_power_l1]');
          const before = cell.querySelector('.measurement-indicator');
          const key = before.dataset.indicatorKey;
          m.renderMeasurements(snapshot, {id: 'inverter_history'}, {fresh: true});
          const after = cell.querySelector('.measurement-indicator');
          return {sameNode: before === after, sameKey: key === after.dataset.indicatorKey,
            symbols: after.textContent};
        }""")
        assert reused == {"sameNode": True, "sameKey": True, "symbols": "*"}
        page.close()
        browser.close()


def test_provenance_marker_custom_tooltip_has_no_native_title_across_refreshes(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        device_id = workspace_service["first"].id
        _render_fresh(page, device_id)
        marker = page.locator(
            "td[data-channel=inverter_apparent_power_l1] .measurement-indicator")
        assert marker.inner_text() == "*"
        assert marker.get_attribute("title") is None
        marker_state = marker.evaluate("""m => ({
          tooltip: m.dataset.measurementTooltip || '',
          aria: m.getAttribute('aria-label') || '',
          ancestorTitle: Boolean(m.closest('[title]')),
        })""")
        assert "Measurement origin" in marker_state["tooltip"]
        assert "S = U_RMS × I_RMS" in marker_state["tooltip"]
        assert "Indicator *" in marker_state["aria"]
        assert marker_state["ancestorTitle"] is False
        marker.hover()
        tooltip = page.locator("#measurement-origin-tooltip")
        tooltip.wait_for(state="visible", timeout=5000)
        first_text = tooltip.inner_text()
        assert "Measurement origin" in first_text
        assert "S = U_RMS × I_RMS" in first_text
        native_sources = page.evaluate("""() => [...document.querySelectorAll(
          '.measurement-indicator:not(.is-empty)')].flatMap(marker => {
            const hits = [];
            if (marker.hasAttribute('title')) hits.push('self');
            let ancestor = marker.parentElement;
            while (ancestor && ancestor !== document.body) {
              if (ancestor.hasAttribute('title'))
                hits.push(ancestor.tagName + '.' + ancestor.className);
              ancestor = ancestor.parentElement;
            }
            return hits;
          })""")
        assert native_sources == []
        assert all(button.get_attribute("title") is None
                   for button in page.locator(".context-help").all())
        for cycle in range(2):
            page.evaluate("""async ({deviceId, cycle}) => {
              const measurements = await import('/static/js/measurements.js');
              const snapshot = await (await fetch(
                `/api/v1/devices/${deviceId}/latest`)).json();
              const derived = snapshot.derived.inverter_apparent_power_l1;
              derived.sources = (derived.sources || []).map((source, index) => ({
                ...source,
                response_received_at: new Date(
                  Date.now() + (cycle + 1) * 1000 + index).toISOString(),
              }));
              derived.formula = `${derived.formula || ''} refresh-${cycle}`;
              measurements.renderMeasurements(snapshot, {id: deviceId}, {fresh: true});
            }""", {"deviceId": device_id, "cycle": cycle})
            page.wait_for_timeout(150)
            assert marker.get_attribute("title") is None
            assert marker.evaluate("m => !m.closest('[title]')")
            assert tooltip.is_visible()
            assert tooltip.inner_text() == first_text
        assert not errors, errors
        browser.close()


def test_v082_acceptance_screenshots(workspace_service, diagnostic_service):
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    playwright = pytest.importorskip("playwright.sync_api")
    url, device_id = diagnostic_service
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        # Diagnostic phase power table (live Inverter AC diagnostic P).
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC LABOR").wait_for(timeout=8000)
        page.wait_for_timeout(700)
        page.locator(".ac-matrix[data-location=inverter]").screenshot(
            path=str(out / "v082-01-live-inverter-diagnostic-phase-power.png"))
        l1 = page.locator("td[data-channel=inverter_active_power_l1]")
        l1.locator(".measurement-indicator").focus()
        page.wait_for_timeout(150)
        tooltip = page.locator("#measurement-origin-tooltip")
        assert tooltip.is_visible()
        assert "Measurement origin" in tooltip.inner_text()
        assert "Diagnostic or unvalidated" in tooltip.inner_text()
        page.screenshot(path=str(out / "v082-05-origin-tooltip-focus-diagnostic.png"))
        page.keyboard.press("Escape")
        assert tooltip.is_hidden()
        # Qualified/diagnostic history series legend and plot.
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        page.wait_for_timeout(300)
        page.locator(".history-panel").screenshot(
            path=str(out / "v082-06-history-qualified-series.png"))
        page.close()
        # Calculated apparent, nonactive and PF tooltips/table.
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        page.locator("td[data-channel=inverter_apparent_power_l1]").scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        for name in ("02-calculated-apparent-power", "03-calculated-nonactive-power",
                     "04-calculated-power-factor"):
            page.locator(".ac-matrix[data-location=inverter]").screenshot(
                path=str(out / f"v082-{name}.png"))
        page.locator(
            "td[data-channel=inverter_apparent_power_l1] .measurement-indicator").hover()
        page.wait_for_timeout(120)
        assert page.locator("#measurement-origin-tooltip").is_visible()
        page.screenshot(path=str(out / "v082-05-origin-tooltip-apparent.png"))
        # History with calculated and qualified series.
        page.locator("#history-fields button[data-field=S]").click()
        page.locator("#history-plot circle[data-series=inverter_apparent_power_l1]").first.wait_for(
            timeout=10000)
        page.locator("#history-plot circle[data-series=inverter_apparent_power_l1]").last.click(
            force=True)
        page.locator("#sample-evidence > summary").click()
        page.wait_for_timeout(400)
        page.locator(".history-panel").screenshot(
            path=str(out / "v082-06-history-calculated-series.png"))
        page.locator(".sample-inspector").screenshot(
            path=str(out / "v082-09-sample-inspector.png"))
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(700)
        page.screenshot(path=str(out / "v082-07-history-focus-mode.png"))
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(400)
        # Four-quadrant Focus Mode with calculated readouts.
        page.locator("#show-l1").check()
        page.wait_for_timeout(300)
        page.locator("[data-focus-toggle=quadrant]").click()
        page.wait_for_timeout(700)
        page.screenshot(path=str(out / "v082-08-quadrant-focus-mode.png"))
        page.locator("[data-focus-toggle=quadrant]").click()
        page.wait_for_timeout(400)
        # Genuine operational warning color (stale).
        page.route("**/diagnostics", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({**route.fetch().json(), "fresh": False,
                             "last_success_at": "2026-01-01T00:00:00+00:00"})))
        page.evaluate("""async () => {
          const {latest} = await import('/static/js/api.js');
          const m = await import('/static/js/measurements.js');
          const s = await latest('inverter_history');
          m.renderMeasurements(s, {id: 'inverter_history'}, {fresh: false});
        }""")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out / "v082-10-operational-warning.png"))
        page.close()
        browser.close()
