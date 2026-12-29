"""Focused acceptance for the ARI Electrical Visualization Standard in SOFAR.

Synthetic isolated fixtures only. Reference: ARI Emonio Viewer v0.4.33
(e07a9f595e253321b50e3f097c5fd7f49b5efef1). No backend, acquisition, control
or stored measurement values are changed by presentation tests.
"""
import json

import pytest

from test_workspace_browser import PANELS, open_viewer, workspace_service  # noqa: F401
from test_control_response_browser import _start_response_service, _wait_response
from test_interactive_control_browser import _open_control_workspace, _authorize_ui

FORWARD = "rgb(255, 83, 72)"
REVERSE = "rgb(43, 255, 136)"
ZERO = "rgb(143, 183, 165)"
UNAVAILABLE = "rgb(92, 124, 108)"
VOLTAGE = "rgb(53, 224, 255)"
CURRENT = "rgb(46, 230, 196)"
REACTIVE = "rgb(255, 176, 0)"
APPARENT = "rgb(166, 205, 188)"
PHASE_RGB = {
    "l1": (53, 224, 255),
    "l2": (199, 146, 255),
    "l3": (255, 122, 217),
    "total": (217, 255, 230),
}
PHASE_HEX = {"l1": "#35e0ff", "l2": "#c792ff", "l3": "#ff7ad9",
             "total": "#d9ffe6"}


def _rgb(values):
    return "rgb(%d, %d, %d)" % values


def _render_values(page, values):
    """Render controlled synthetic values into the existing stored snapshot."""
    return page.evaluate("""async values => {
      const measurements = await import('/static/js/measurements.js');
      const snapshot = await (await fetch('/api/v1/devices/inverter_history/latest')).json();
      const device = {id: 'inverter_history'};
      let seq = 900000;
      const ensure = (name, value, unit, extra = {}) => {
        let item = snapshot.measurements.find(m => m.name === name);
        if (!item) {
          item = {measurement_id: ++seq, name, value, unit,
            capability_status: 'supported', semantic_status: 'provisional',
            sign_status: 'unvalidated_preserved', response_received_at:
              new Date().toISOString()};
          snapshot.measurements.push(item);
        }
        Object.assign(item, {value, unit, capability_status: 'supported',
          semantic_status: 'provisional', sign_status: 'unvalidated_preserved'}, extra);
      };
      ensure('inverter_active_power_l1', values.inverter, 'W',
        values.inverterExtra || {});
      ensure('battery1_power', values.battery, 'W',
        values.batteryExtra || {});
      ensure('pcc_active_power_l1', values.pcc, 'W',
        values.pccExtra || {});
      ensure('pcc_active_power_total', values.pcc, 'W',
        values.pccExtra || {});
      ensure('load_active_power_l1', values.load, 'W',
        values.loadExtra || {});
      ensure('pv1_power', values.pv, 'W', values.pvExtra || {});
      ensure('inverter_reactive_power_l1', values.reactive, 'var',
        values.reactiveExtra || {});
      snapshot.derived = snapshot.derived || {};
      snapshot.derived.pv_interface_combined_power = {
        value: values.pvDerived, unit: 'W', calculated: true,
        semantic_status: 'calculated', sign_status: 'unvalidated',
      };
      measurements.renderMeasurements(snapshot, device, {fresh: values.fresh !== false});
      const readActive = (name, query = `td[data-channel="${name}"]`) => {
        const cell = document.querySelector(query);
        if (!cell) return null;
        const strong = cell.querySelector('strong');
        const pos = cell.querySelector('.meter-level.pos');
        const neg = cell.querySelector('.meter-level.neg');
        const instant = cell.querySelector('.meter-instant');
        return {
          text: strong?.textContent || '',
          colour: strong ? getComputedStyle(strong).color : null,
          classes: strong ? strong.className : '',
          direction: cell.dataset.direction || '',
          boundary: cell.dataset.powerBoundary || '',
          unvalidated: cell.dataset.directionUnvalidated || '',
          sign: cell.dataset.sign || '',
          title: strong?.title || '',
          aria: strong?.getAttribute('aria-label') || '',
          indicator: cell.querySelector('.measurement-indicator')?.textContent || '',
          indicatorAria: cell.querySelector('.measurement-indicator')
            ?.getAttribute('aria-label') || '',
          barHidden: cell.querySelector('.cell-meter')?.hidden ?? null,
          pos: pos ? getComputedStyle(pos).backgroundColor : null,
          neg: neg ? getComputedStyle(neg).backgroundColor : null,
          instant: instant ? getComputedStyle(instant).backgroundColor : null,
        };
      };
      return {
        inverter: readActive('inverter_active_power_l1'),
        battery: readActive('battery1_power',
          '#battery-measurements [data-channel="battery1_power"]'),
        pcc: readActive('pcc_active_power_l1'),
        load: readActive('load_active_power_l1'),
        pv: readActive('pv1_power',
          '#pv-measurements [data-channel="pv1_power"]'),
        pvDerived: readActive('pv_interface_combined_power',
          '#pv-measurements [data-derived="pv"]'),
        reactive: readActive('inverter_reactive_power_l1'),
        pccKeyBorder: getComputedStyle(document.querySelector(
          '#ac-keys [data-channel="pcc_active_power_total"]')).borderLeftColor,
        pccKeyIndicator: document.querySelector(
          '#ac-keys [data-channel="pcc_active_power_total"] .measurement-indicator')
          ?.textContent || '',
        pccKeyTitle: document.querySelector(
          '#ac-keys [data-channel="pcc_active_power_total"] strong')?.title || '',
        acStale: document.querySelector('.ac-section').dataset.stale,
        staleBadgeHidden: document.querySelector('#ac-stale').hidden,
        barOpacity: getComputedStyle(document.querySelector(
          'td[data-channel="inverter_active_power_l1"] .cell-meter')).opacity,
      };
    }""", values)


def test_active_power_direction_matrix_all_boundaries_and_qualities(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        # Inverter AC: forward = supplied towards AC loads, reverse = returned.
        result = _render_values(page, {
            "inverter": 120, "battery": 120, "pcc": 120, "load": 120,
            "pv": 120, "pvDerived": 120, "reactive": 100,
        })
        assert result["inverter"]["colour"] == FORWARD
        assert result["inverter"]["direction"] == "forward"
        assert result["inverter"]["pos"] == FORWARD
        assert result["inverter"]["neg"] == REVERSE
        assert result["inverter"]["instant"] == FORWARD
        assert "supplied towards AC loads" in result["inverter"]["title"]
        # Battery native + is charging (green reverse), - is discharging (red).
        assert result["battery"]["colour"] == REVERSE
        assert result["battery"]["direction"] == "reverse"
        assert result["battery"]["pos"] == REVERSE
        assert result["battery"]["neg"] == FORWARD
        assert "charging into battery" in result["battery"]["title"]
        # Grid PCC raw sign is unvalidated: both signs neutral, no directional red/green.
        assert result["pcc"]["colour"] == ZERO
        assert result["pcc"]["direction"] == "unvalidated"
        assert result["pcc"]["unvalidated"] == "true"
        assert result["pcc"]["pos"] == ZERO and result["pcc"]["neg"] == ZERO
        assert result["pcc"]["instant"] == ZERO
        assert result["pccKeyBorder"] == ZERO
        assert "not independently validated" in result["pcc"]["title"]
        assert "directional colors withheld" in result["pcc"]["title"]
        # Nonzero unvalidated direction carries the subtle existing dagger
        # indicator; confirmed zero does not (checked below).
        assert result["pcc"]["indicator"] == "†"
        assert "direction unvalidated" in result["pcc"]["indicatorAria"].lower()
        assert result["pccKeyIndicator"] == "†"
        assert "not independently validated" in result["pccKeyTitle"]
        # AC LOAD/EPS documented consumption positive but locally unvalidated: neutral.
        assert result["load"]["colour"] == ZERO
        assert result["load"]["direction"] == "unvalidated"
        assert result["load"]["sign"] == "positive"
        assert result["load"]["pos"] == ZERO and result["load"]["neg"] == ZERO
        assert "unvalidated" in result["load"]["title"]
        assert result["load"]["indicator"] == "†"
        assert "direction unvalidated" in result["load"]["indicatorAria"].lower()
        # PV/DC input positive is energy drawn from DC source (red, not grid import).
        assert result["pv"]["colour"] == FORWARD
        assert result["pv"]["direction"] == "forward"
        assert result["pv"]["pos"] == FORWARD and result["pv"]["neg"] == ZERO
        assert "energy drawn from the DC source" in result["pv"]["title"]
        assert "not automatically solar or purchased grid" in result["pv"]["title"]
        assert result["pvDerived"]["colour"] == FORWARD
        assert result["pvDerived"]["boundary"] == "pv_dc"
        assert result["inverter"]["indicator"] == ""
        assert result["battery"]["indicator"] == ""
        assert result["pv"]["indicator"] == ""
        # Reactive Q is amber for positive and negative, never red/green.
        assert result["reactive"]["colour"] == REACTIVE
        assert "electrical-reactive" in result["reactive"]["classes"]
        assert "electrical-active-" not in result["reactive"]["classes"]
        assert result["reactive"]["text"] == "+100"
        # Negative cases.
        result = _render_values(page, {
            "inverter": -120, "battery": -120, "pcc": -120, "load": -120,
            "pv": -120, "pvDerived": -120, "reactive": -100,
        })
        assert result["inverter"]["colour"] == REVERSE
        assert result["inverter"]["direction"] == "reverse"
        assert result["inverter"]["pos"] == FORWARD
        assert result["inverter"]["neg"] == REVERSE
        assert result["inverter"]["instant"] == REVERSE
        assert "returned towards inverter" in result["inverter"]["title"]
        assert result["battery"]["colour"] == FORWARD
        assert result["battery"]["direction"] == "forward"
        assert result["battery"]["instant"] == FORWARD
        assert "discharging from battery" in result["battery"]["title"]
        assert result["pcc"]["colour"] == ZERO and result["pcc"]["sign"] == "negative"
        assert result["pcc"]["direction"] == "unvalidated"
        assert result["pcc"]["pos"] == ZERO and result["pcc"]["neg"] == ZERO
        assert result["load"]["colour"] == ZERO and result["load"]["sign"] == "negative"
        assert result["load"]["direction"] == "unvalidated"
        assert result["pcc"]["indicator"] == "†" and result["load"]["indicator"] == "†"
        # Reverse PV/DC flow is not supported/documented by the U16 register.
        assert result["pv"]["colour"] == ZERO
        assert result["pv"]["direction"] == "neutral"
        assert result["pv"]["pos"] == ZERO and result["pv"]["neg"] == ZERO
        assert "not supported or documented" in result["pv"]["title"]
        assert result["pv"]["indicator"] == "†"
        assert result["pvDerived"]["colour"] == ZERO
        assert result["reactive"]["colour"] == REACTIVE
        assert result["reactive"]["text"] == "-100"
        # Zero active power at every boundary is neutral active-zero.
        zero = _render_values(page, {
            "inverter": 0, "battery": 0, "pcc": 0, "load": 0,
            "pv": 0, "pvDerived": 0, "reactive": 0,
        })
        for key in ("inverter", "battery", "pcc", "load", "pv", "pvDerived"):
            assert zero[key]["text"] == "0", key
            assert zero[key]["colour"] == ZERO, key
            assert zero[key]["direction"] == "zero", key
            assert "†" not in zero[key]["indicator"], key
            if key == "pvDerived":
                assert zero[key]["indicator"] == "*", key
            else:
                assert zero[key]["indicator"] == "", key
        assert zero["pccKeyIndicator"] == ""
        assert "zero" in zero["pccKeyTitle"].lower()
        # Quality presentation: provisional retains token; stale/missing/invalid/unsupported muted.
        quality = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const base = await (await fetch('/api/v1/devices/inverter_history/latest')).json();
          const device = {id: 'inverter_history'};
          const clone = () => JSON.parse(JSON.stringify(base));
          const read = () => {
            const cell = document.querySelector('td[data-channel="inverter_active_power_l1"]');
            const strong = cell.querySelector('strong');
            return {text: strong.textContent, colour: getComputedStyle(strong).color,
              classes: strong.className, indicator: cell.querySelector('.measurement-indicator')?.textContent || '',
              title: strong.title, sign: cell.dataset.sign || '',
              direction: cell.dataset.direction || '', hidden: cell.querySelector('.cell-meter')?.hidden ?? null,
              stale: cell.dataset.stale || '', opacity: getComputedStyle(cell.querySelector('.cell-meter')).opacity};
          };
          const out = {};
          let snap = clone();
          let item = snap.measurements.find(m => m.name === 'inverter_active_power_l1');
          Object.assign(item, {value: 120, capability_status: 'supported', semantic_status: 'provisional'});
          measurements.renderMeasurements(snap, device, {fresh: true});
          out.provisional = read();
          snap = clone();
          item = snap.measurements.find(m => m.name === 'inverter_active_power_l1');
          Object.assign(item, {value: 120, capability_status: 'unsupported'});
          snap.ac_capability = null;
          measurements.renderMeasurements(snap, device, {fresh: true});
          out.unsupported = read();
          snap = clone();
          item = snap.measurements.find(m => m.name === 'inverter_active_power_l1');
          Object.assign(item, {value: null, capability_status: 'supported'});
          measurements.renderMeasurements(snap, device, {fresh: true});
          out.missing = read();
          snap = clone();
          item = snap.measurements.find(m => m.name === 'inverter_active_power_l1');
          Object.assign(item, {value: NaN, capability_status: 'supported'});
          measurements.renderMeasurements(snap, device, {fresh: true});
          out.invalid = read();
          snap = clone();
          item = snap.measurements.find(m => m.name === 'inverter_active_power_l1');
          Object.assign(item, {value: 120, capability_status: 'supported'});
          measurements.renderMeasurements(snap, device, {fresh: false});
          out.stale = read();
          return out;
        }""")
        assert quality["provisional"]["text"] == "+120"
        assert quality["provisional"]["colour"] == FORWARD
        assert "provisional" in quality["provisional"]["title"]
        for key in ("missing", "invalid", "unsupported", "stale"):
            assert quality[key]["colour"] == UNAVAILABLE, (key, quality[key])
            assert "electrical-unavailable" in quality[key]["classes"], key
        assert quality["missing"]["text"] == "—"
        assert quality["missing"]["hidden"] is True
        assert quality["invalid"]["text"] == "INVALID"
        assert quality["invalid"]["hidden"] is True
        assert quality["unsupported"]["text"] == "—"
        assert quality["unsupported"]["hidden"] is True
        assert quality["stale"]["text"] == "+120"
        assert quality["stale"]["stale"] == "true"
        assert float(quality["stale"]["opacity"]) < 1
        page.close()
        browser.close()


def test_history_channel_markers_exact_sample_inspection_and_clipboard(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        markers = page.evaluate("""() => {
          const out = {};
          for (const phase of ['l1','l2','l3','total']) {
            const series = phase; // default history is phase-resolved active power
            const nodes = [...document.querySelectorAll(
              `.history-sample-point[data-series="inverter_active_power_${series}"]`)];
            out[phase] = nodes.map(n => ({
              tag: n.tagName.toLowerCase(), marker: n.dataset.marker,
              fillAttr: n.getAttribute('fill'),
              stroke: n.getAttribute('stroke'),
              computedFill: getComputedStyle(n).fill,
              computedStroke: getComputedStyle(n).stroke,
            }));
          }
          const legend = Object.fromEntries([...document.querySelectorAll(
            '#history-legend span[data-series]')].map(n => [n.dataset.series,
              {marker: n.dataset.marker, color: getComputedStyle(n).color}]));
          const controlLabels = [...document.querySelectorAll('#history-phases label')]
            .map(n => ({series: n.dataset.series}));
          return {out, legend, controlLabels};
        }""")
        assert markers["out"]["l1"][0]["marker"] == "circle"
        assert markers["out"]["l2"][0]["marker"] == "square"
        assert markers["out"]["l2"][0]["tag"] == "rect"
        assert markers["out"]["l3"][0]["marker"] == "diamond"
        assert markers["out"]["l3"][0]["tag"] == "rect"
        assert "rotate(45" in page.locator(
            '.history-sample-point[data-marker="diamond"]').first.get_attribute("transform")
        assert markers["out"]["total"][0]["marker"] == "ring"
        assert markers["out"]["total"][0]["tag"] == "circle"
        # Total hollow ring uses the inset fill and channel-colored stroke.
        assert markers["out"]["total"][0]["computedFill"] == "rgb(6, 11, 14)"
        assert _rgb(PHASE_RGB["total"]) == markers["out"]["total"][0]["computedStroke"]
        for phase in ("l1", "l2", "l3", "total"):
            assert markers["out"][phase]
            assert markers["out"][phase][0]["fillAttr"] == PHASE_HEX[phase]
            assert markers["legend"][phase]["marker"] == {
                "l1": "circle", "l2": "square", "l3": "diamond", "total": "ring"
            }[phase]
            assert markers["legend"][phase]["color"] == _rgb(PHASE_RGB[phase])
        assert [x["series"] for x in markers["controlLabels"]] == [
            "l1", "l2", "l3", "total"]
        # No permanent red/green channel identification on active-power plot.
        series_rendered = page.evaluate("""() => [...document.querySelectorAll(
            '.history-sample-point[data-series^="inverter_active_power_"]')]
          .map(n => ({marker: n.dataset.marker, fill: n.getAttribute('fill')}))""")
        assert all(item["fill"] not in {
            "#ff5348", "#2bff88", "#ff7d7d", "#76e2a0"} for item in series_rendered)
        # Select a PCC sample: unvalidated active power is neutral with explicit
        # qualification, value+unit are on a single non-wrapping line, and copy
        # exports the exact stored provenance JSON.
        page.locator("#history-location").select_option("pcc")
        page.locator('#history-plot circle[data-series="pcc_active_power_total"]').first.wait_for(
            timeout=10000)
        page.wait_for_timeout(300)
        page.locator('#history-plot circle[data-series="pcc_active_power_total"]').last.click(
            force=True)
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for(
            timeout=10000)
        page.wait_for_function("""() => [...document.querySelectorAll(
            '#sample-summary .sample-value')].some(n => n.textContent.includes('W'))""")
        summary = page.evaluate("""() => {
          const rows = [...document.querySelectorAll('#sample-summary > span')];
          const measurement = rows.find(row => row.textContent.startsWith('Measurement:'));
          const value = measurement.querySelector('strong.sample-value');
          const rowL1 = rows.find(row => row.textContent.startsWith('L1:'));
          return {
            measurementText: measurement.textContent,
            valueText: value.textContent,
            valueColour: getComputedStyle(value).color,
            valueRect: value.getBoundingClientRect(),
            whiteSpace: getComputedStyle(value).whiteSpace,
            title: measurement.dataset.title || '',
            indicator: measurement.querySelector('.measurement-indicator')?.textContent || "",
            indicatorAria: measurement.querySelector('.measurement-indicator')
              ?.getAttribute('aria-label') || "",
            l1Colour: rowL1 ? getComputedStyle(rowL1.querySelector('strong')).color : null,
            l1Title: rowL1?.dataset.title || '',
          };
        }""")
        assert "W" in summary["valueText"] and (
            "+" in summary["valueText"] or "-" in summary["valueText"])
        assert summary["indicator"] == "†"
        assert "direction unvalidated" in summary["indicatorAria"].lower()
        assert " " in summary["valueText"].strip()
        assert summary["whiteSpace"] == "nowrap"
        assert summary["valueRect"]["height"] < 24
        assert summary["valueColour"] == ZERO
        assert "unvalidated" in (summary["title"] + summary["l1Title"]).lower()
        assert summary["l1Colour"] == ZERO
        page.wait_for_function(
            "() => !document.getElementById('copy-sample').disabled")
        page.evaluate("""() => {
          window.__copied = [];
          Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: {writeText: async text => { window.__copied.push(text); }},
          });
        }""")
        page.locator("#copy-sample").click()
        page.wait_for_function("() => window.__copied.length === 1")
        copied = page.evaluate("() => window.__copied")
        assert len(copied) == 1
        evidence = json.loads(copied[0])
        assert evidence["selected"]["series_id"] == "pcc_active_power_total"
        assert evidence["selected"]["value"] == evidence["exact"]["value"]
        assert evidence["exact"]["raw_words"] is not None
        page.close()
        browser.close()


def test_four_quadrant_direction_components_and_estimated_quality(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        def render(p_value, q_value, location="inverter", q_supported=True):
            return page.evaluate("""async ({p, q, location, qSupported}) => {
              const {renderQuadrant} = await import('/static/js/quadrant.js');
              const snapshot = await (await fetch('/api/v1/devices/inverter_history/latest')).json();
              document.getElementById('pq-location').value = location;
              document.getElementById('show-total').checked = true;
              const name = `${location}_active_power_total`;
              const qname = `${location}_reactive_power_total`;
              let pi = snapshot.measurements.find(m => m.name === name);
              let qi = snapshot.measurements.find(m => m.name === qname);
              if (!pi) { pi = {measurement_id: 910001, name, value: p, unit: 'W',
                capability_status: 'supported', semantic_status: 'provisional',
                sign_status: 'unvalidated_preserved', response_received_at: new Date().toISOString()};
                snapshot.measurements.push(pi); }
              if (!qi) { qi = {measurement_id: 910002, name: qname, value: q, unit: 'var',
                capability_status: 'supported', semantic_status: 'provisional',
                sign_status: 'unvalidated_preserved', response_received_at: new Date().toISOString()};
                snapshot.measurements.push(qi); }
              pi.value = p; qi.value = q;
              for (const reg of snapshot.ac_capability?.registers || []) {
                if (reg.measurement_id === name || reg.measurement_id === qname)
                  reg.supported = true;
                if (reg.measurement_id === qname) reg.supported = qSupported;
              }
              renderQuadrant(snapshot);
              const pComp = document.querySelector('#pq-plot .plot-p-component');
              const qComp = document.querySelector('#pq-plot .plot-q-component');
              const arc = document.querySelector('#pq-plot .plot-angle-arc');
              const vector = document.querySelector('#pq-plot line.vector');
              const endpoint = document.querySelector('#pq-plot .vector-endpoint');
              const rows = Object.fromEntries([...document.querySelectorAll(
                '#pq-calculations span')].map(row => [row.querySelector('b').textContent, {
                  text: row.querySelector('strong').textContent,
                  colour: getComputedStyle(row.querySelector('strong')).color,
                  className: row.querySelector('strong').className,
                  indicator: row.querySelector('.measurement-indicator')?.textContent || '',
                  title: row.dataset.title || ''}]));
              return {
                pStroke: pComp ? getComputedStyle(pComp).stroke : null,
                qStroke: qComp ? getComputedStyle(qComp).stroke : null,
                arcStroke: arc ? getComputedStyle(arc).stroke : null,
                vectorStroke: vector ? getComputedStyle(vector).stroke : null,
                endpointFill: endpoint ? endpoint.getAttribute('fill') : null,
                vectorCount: document.querySelectorAll('#pq-plot .vector').length,
                activeOnly: document.querySelectorAll('#pq-plot .active-only').length,
                rows,
                legend: document.getElementById('pq-legend').innerText,
                inside: [...document.querySelectorAll('#pq-plot text')].every(t => {
                  const r = t.getBoundingClientRect();
                  const b = document.getElementById('pq-plot').getBoundingClientRect();
                  return r.left >= b.left - 1 && r.right <= b.right + 1 &&
                    r.top >= b.top - 1 && r.bottom <= b.bottom + 1;
                }),
                equalAxes: document.getElementById('pq-plot').dataset.plotWidth ===
                  document.getElementById('pq-plot').dataset.plotHeight,
              };
            }""", {"p": p_value, "q": q_value, "location": location,
                     "qSupported": q_supported})
        positive = render(120, 75)
        assert positive["pStroke"] == FORWARD
        assert positive["qStroke"] == REACTIVE
        assert positive["arcStroke"] == APPARENT
        assert positive["vectorStroke"] == _rgb(PHASE_RGB["total"])
        assert positive["endpointFill"] == PHASE_HEX["total"]
        assert positive["rows"]["Active power (P)"]["colour"] == FORWARD
        assert "electrical-active-forward" in positive["rows"]["Active power (P)"]["className"]
        assert positive["rows"]["Reactive power (Q)"]["colour"] == REACTIVE
        assert positive["rows"]["Apparent power (S)"]["colour"] == APPARENT
        assert positive["rows"]["Power factor (PF)"]["colour"] == APPARENT
        assert positive["rows"]["Power vector angle"]["colour"] == APPARENT
        assert positive["rows"]["Operating quadrant"]["text"] == "Q1"
        assert positive["equalAxes"] and positive["inside"] and positive["vectorCount"] == 1
        negative = render(-120, -75)
        assert negative["pStroke"] == REVERSE
        assert negative["qStroke"] == REACTIVE
        assert negative["arcStroke"] == APPARENT
        assert negative["rows"]["Active power (P)"]["colour"] == REVERSE
        assert negative["rows"]["Reactive power (Q)"]["colour"] == REACTIVE
        assert negative["rows"]["Operating quadrant"]["text"] == "Q3"
        mixed = render(-120, 75)
        assert mixed["pStroke"] == REVERSE
        assert mixed["qStroke"] == REACTIVE
        assert mixed["rows"]["Operating quadrant"]["text"] == "Q2"
        pcc = render(-120, 75, location="pcc")
        assert pcc["pStroke"] == ZERO
        assert pcc["rows"]["Active power (P)"]["colour"] == ZERO
        assert "unvalidated" in pcc["rows"]["Active power (P)"]["title"].lower()
        assert pcc["rows"]["Active power (P)"]["indicator"] == "†"
        assert positive["rows"]["Active power (P)"]["indicator"] == ""
        assert "PCC direction unvalidated" in pcc["legend"]
        # When signed Q is unavailable, an active-only vector is shown and
        # estimated |Q| remains unavailable/muted rather than guessed signed Q.
        inactive_q = render(120, 0, q_supported=False)
        assert inactive_q["vectorCount"] == 0 and inactive_q["activeOnly"] == 1
        assert inactive_q["rows"]["Reactive power (Q)"]["text"] == "—"
        assert inactive_q["rows"]["Reactive power (Q)"]["colour"] == UNAVAILABLE
        assert inactive_q["rows"]["Operating quadrant"]["text"] == "—"
        page.close()
        browser.close()


def test_control_response_mixed_measurement_palette_markers_and_sample(workspace_service, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_response_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1024})
            page.add_init_script(
                "try{localStorage.setItem('ari-sofar-viewer-theme','instrument')}catch(e){}")
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)
            _open_control_workspace(page, service)
            _authorize_ui(page)
            _wait_response(page)
            legend = page.evaluate("""() => [...document.querySelectorAll(
                '#control-response-legend .response-legend-item')].map(item => {
              const dot = item.querySelector('.response-dot');
              const style = getComputedStyle(dot);
              return {text: item.textContent, marker: dot.dataset.marker,
                colour: dot.dataset.marker === 'ring' ?
                  style.borderTopColor : style.backgroundColor};
            })""")
            assert len(legend) >= 2
            label_text = " ".join(item["text"] for item in legend)
            assert "Battery" in label_text and "Grid PCC" in label_text
            effective = {item["colour"] for item in legend}
            assert len(effective) >= 2
            forbidden = {FORWARD, REVERSE, REACTIVE, "rgb(255, 176, 0)"}
            assert not (effective & forbidden), legend
            # Add phase-resolved Inverter AC P channels to exercise mixed
            # measurement points, explicit legends and distinct channel shapes.
            page.locator("#control-response-config > summary").click()
            page.locator("#control-response-source").select_option("inverter_ac")
            page.locator("#control-response-field").select_option("P")
            for phase in ("l1", "l2", "l3", "total"):
                box = page.locator(f"#control-response-phase-{phase}")
                if box.is_enabled() and not box.is_checked():
                    box.check()
            page.locator("#control-response-add").click()
            page.locator('#control-response-legend .response-legend-item').filter(
                has_text="Inverter AC · power · L2").wait_for(timeout=10000)
            page.wait_for_timeout(500)
            mixed = page.evaluate("""() => ({
              dots: [...document.querySelectorAll(
                '#control-response-legend .response-legend-item')].map(item => {
                  const dot = item.querySelector('.response-dot');
                  const style = getComputedStyle(dot);
                  return {text: item.textContent, marker: dot.dataset.marker,
                    colour: dot.dataset.marker === 'ring' ?
                      style.borderTopColor : style.backgroundColor};
                }),
              markers: [...document.querySelectorAll(
                '#control-response-plots .control-chart-sample')].map(n => n.dataset.marker),
            })""")
            markers = {dot["marker"] for dot in mixed["dots"]}
            assert {"circle", "square", "diamond", "ring"}.issubset(markers), mixed
            colours = [dot["colour"] for dot in mixed["dots"]]
            assert len(set(colours)) >= 3, mixed
            allowed_channel_colours = {_rgb(values) for values in PHASE_RGB.values()}
            assert set(colours).issubset(allowed_channel_colours), mixed
            assert not (set(colours) & {FORWARD, REVERSE, REACTIVE}), mixed
            mixed_labels = " ".join(dot["text"] for dot in mixed["dots"]).lower()
            for label in ("battery", "grid pcc", "dc input", "inverter ac"):
                assert label in mixed_labels, mixed_labels
            sample_markers = set(mixed["markers"])
            assert {"circle", "square", "diamond", "ring"}.issubset(sample_markers), mixed
            # Exact sample inspection in the response chart preserves value,
            # qualification and one-line numeric presentation.
            page.locator('#control-response-plots .control-chart-sample[data-marker="ring"]').first.click()
            page.locator("#control-response-sample .response-sample-value").wait_for(
                state="visible", timeout=5000)
            sample = page.evaluate("""() => {
              const node = document.querySelector('#control-response-sample .response-sample-value');
              const style = getComputedStyle(node);
              return {text: node.textContent, className: node.className,
                colour: style.color, whiteSpace: style.whiteSpace,
                title: node.title, aria: node.getAttribute('aria-label') || '',
                indicator: node.querySelector('.measurement-indicator')?.textContent || '',
                indicatorAria: node.querySelector('.measurement-indicator')
                  ?.getAttribute('aria-label') || '',
                details: document.getElementById('control-response-sample').textContent};
            }""")
            assert "W" in sample["text"] and sample["whiteSpace"] == "nowrap"
            assert "Provenance & raw sample evidence" in sample["details"]
            assert "electrical-value" in sample["className"]
            assert sample["colour"] in (FORWARD, REVERSE, ZERO, REACTIVE,
                APPARENT, VOLTAGE, CURRENT, UNAVAILABLE), sample
            if sample["className"].find("electrical-active-zero") >= 0:
                assert "unvalidated" in (sample["title"] + sample["aria"]).lower()
                assert sample["indicator"] == "†"
                assert "direction unvalidated" in sample["indicatorAria"].lower()
                assert "direction unvalidated" in sample["details"].lower()
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        service["stop"]()


def test_animated_active_power_bars_settle_to_neutral_zero(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        settle = page.evaluate("""async () => {
          const {AcPersistence} = await import('/static/js/ac-persistence.js');
          const p = new AcPersistence({attackMs: 1, decayMs: 2, trailMs: 2,
            peakHoldMs: 1, settledEpsilon: 0.0005});
          const entries = value => [{group: 'g', phase: 'l1', value,
            signed: true, unit: 'W', minScale: 50, pf: false}];
          p.update('d', entries(100), 0);
          p.step(10);
          const high = p.views().get('d|g|l1');
          p.update('d', entries(0), 10);
          let now = 10;
          let view = p.views().get('d|g|l1');
          let steps = 0;
          while (!p.settled(now) && steps < 400) {
            now += 5;
            p.step(now);
            view = p.views().get('d|g|l1');
            steps += 1;
          }
          return {settled: p.settled(now), steps,
            high: {displayPos: high.displayPos, pctPos: high.pctPos},
            view: {value: view.value, displayPos: view.displayPos,
              displayNeg: view.displayNeg, trailPos: view.trailPos,
              trailNeg: view.trailNeg, peakPos: view.peakPos,
              peakNeg: view.peakNeg, pctPos: view.pctPos,
              pctNeg: view.pctNeg, trailPctPos: view.trailPctPos,
              trailPctNeg: view.trailPctNeg, peakPctPos: view.peakPctPos,
              peakPctNeg: view.peakPctNeg, instPct: view.instPct}};
        }""")
        assert settle["high"]["displayPos"] > 0 and settle["high"]["pctPos"] > 0
        assert settle["settled"] is True
        assert settle["view"]["value"] == 0
        for key in ("displayPos", "displayNeg", "trailPos", "trailNeg",
                    "peakPos", "peakNeg", "pctPos", "pctNeg", "trailPctPos",
                    "trailPctNeg", "peakPctPos", "peakPctNeg", "instPct"):
            assert settle["view"][key] == 0, (key, settle["view"])
        # DOM: live nonzero -> zero updates direction/instant to neutral and
        # hides zero-geometry peak markers after a reset/zero render.
        result = page.evaluate("""async () => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch('/api/v1/devices/inverter_history/latest')).json();
          const device = {id: 'inverter_history'};
          const item = snapshot.measurements.find(m => m.name === 'inverter_active_power_l1');
          Object.assign(item, {value: 120, capability_status: 'supported'});
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const cell = () => document.querySelector('td[data-channel="inverter_active_power_l1"]');
          const read = () => {
            const c = cell();
            const part = sel => c.querySelector(sel);
            const style = sel => getComputedStyle(part(sel));
            return {text: part('strong').textContent,
              direction: c.dataset.direction || '',
              sign: c.dataset.sign || '',
              meterState: c.dataset.meterState || '',
              instant: style('.meter-instant').backgroundColor,
              levelPos: style('.meter-level.pos').backgroundColor,
              levelNeg: style('.meter-level.neg').backgroundColor,
              trailPos: style('.meter-trail.pos').backgroundColor,
              peakPos: style('.meter-peak.pos').backgroundColor,
              peakOpacity: style('.meter-peak.pos').opacity,
              levelTransform: part('.meter-level.pos').style.transform};
          };
          const positive = read();
          Object.assign(item, {value: 0});
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const zero = read();
          // Fresh reset to a measured zero initializes all geometry at rest.
          measurements.renderMeasurements(null);
          Object.assign(item, {value: 0});
          measurements.renderMeasurements(snapshot, device, {fresh: true});
          await new Promise(resolve => requestAnimationFrame(resolve));
          const initialZero = read();
          return {positive, zero, initialZero};
        }""")
        assert result["positive"]["text"] == "+120"
        assert result["positive"]["direction"] == "forward"
        assert result["positive"]["levelPos"] == FORWARD
        assert result["zero"]["text"] == "0"
        assert result["zero"]["direction"] == "zero"
        assert result["zero"]["sign"] == "zero"
        assert result["zero"]["meterState"] == "zero"
        for key in ("instant", "levelPos", "levelNeg", "trailPos", "peakPos"):
            assert result["zero"][key] == ZERO, (key, result["zero"])
        assert result["initialZero"]["text"] == "0"
        assert result["initialZero"]["direction"] == "zero"
        assert result["initialZero"]["levelTransform"] in (
            "scaleX(0)", "scaleX(0.0000)")
        assert result["initialZero"]["peakOpacity"] == "0"
        page.close()
        browser.close()


def test_themes_layouts_and_responsive_widths_preserve_geometry(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    expected_tokens = {
        "dark": {"--electrical-active-forward": "#ff7d7d",
                 "--electrical-active-reverse": "#76e2a0",
                 "--electrical-active-zero": "#9aa9b8",
                 "--electrical-reactive": "#ffd166",
                 "--electrical-voltage": "#70d7ff",
                 "--electrical-current": "#4fd1c5",
                 "--electrical-apparent": "#a7b4c1",
                 "--electrical-pf": "#a7b4c1",
                 "--electrical-frequency": "#a7b4c1",
                 "--electrical-unavailable": "#6f7f8f",
                 "--phase-a": "#70d7ff", "--phase-b": "#b7a6ff",
                 "--phase-c": "#ff8bd1", "--phase-t": "#dce6ee"},
        "light": {"--electrical-active-forward": "#bc3030",
                  "--electrical-active-reverse": "#1c7a44",
                  "--electrical-active-zero": "#4f6174",
                  "--electrical-reactive": "#8a5a00",
                  "--electrical-voltage": "#0069a8",
                  "--electrical-current": "#00776a",
                  "--electrical-apparent": "#52616f",
                  "--electrical-pf": "#52616f",
                  "--electrical-frequency": "#52616f",
                  "--electrical-unavailable": "#667480",
                  "--phase-a": "#0069a8", "--phase-b": "#5b3fa3",
                  "--phase-c": "#ad1f76", "--phase-t": "#536577"},
        "instrument": {"--electrical-active-forward": "#ff5348",
                       "--electrical-active-reverse": "#2bff88",
                       "--electrical-active-zero": "#8fb7a5",
                       "--electrical-reactive": "#ffb000",
                       "--electrical-voltage": "#35e0ff",
                       "--electrical-current": "#2ee6c4",
                       "--electrical-apparent": "#a6cdbc",
                       "--electrical-pf": "#a6cdbc",
                       "--electrical-frequency": "#a6cdbc",
                       "--electrical-unavailable": "#5c7c6c",
                       "--phase-a": "#35e0ff", "--phase-b": "#c792ff",
                       "--phase-c": "#ff7ad9", "--phase-t": "#d9ffe6"},
    }
    alias_expected = {
        "dark": {"--phase-l1": "#70d7ff", "--phase-l2": "#b7a6ff",
                 "--phase-l3": "#ff8bd1", "--phase-total": "#dce6ee"},
        "light": {"--phase-l1": "#0069a8", "--phase-l2": "#5b3fa3",
                  "--phase-l3": "#ad1f76", "--phase-total": "#536577"},
        "instrument": {"--phase-l1": "#35e0ff", "--phase-l2": "#c792ff",
                       "--phase-l3": "#ff7ad9", "--phase-total": "#d9ffe6"},
    }
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service, theme=None)
        for theme in ("dark", "light", "instrument"):
            while page.evaluate("document.documentElement.dataset.theme") != theme:
                page.evaluate("document.getElementById('theme-toggle').click()")
            values = page.evaluate("""names => {
              const style = getComputedStyle(document.documentElement);
              return Object.fromEntries(names.map(n => [n,
                style.getPropertyValue(n).trim()]));
            }""", list(expected_tokens[theme]) + list(alias_expected[theme]))
            for name, expected in {**expected_tokens[theme],
                                   **alias_expected[theme]}.items():
                assert values[name] == expected, (theme, name, values[name])
        # Ordinary expanded and compact collapsed workspace at all requested widths.
        for width in (420, 760, 960, 1440, 1920):
            page.set_viewport_size({"width": width, "height": 1024})
            page.wait_for_timeout(200)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= "
                "document.documentElement.clientWidth + 1") is True, width
            assert page.locator("#history-plot").is_visible()
            assert page.locator("#pq-plot").is_visible()
            page.locator("#workspace-collapse").click()
            page.wait_for_timeout(150)
            assert page.locator("[data-panel-summary]:visible").count() == len(PANELS)
            visible_panels = page.locator(
                "[data-panel-summary]:visible").evaluate_all(
                "nodes => nodes.map(n => n.dataset.panelSummary).sort()")
            assert visible_panels == sorted(PANELS)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= "
                "document.documentElement.clientWidth + 1") is True, (width, "compact")
            page.locator("#workspace-expand").click()
            page.wait_for_timeout(150)
            assert page.locator(".ac-section").is_visible()
        # Focus mode preserves proportional quadrant geometry and history geometry.
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.locator("[data-focus-toggle=quadrant]").click()
        page.wait_for_timeout(400)
        focused = page.evaluate("""() => {
          const svg = document.getElementById('pq-plot');
          return {width: +svg.dataset.plotWidth, height: +svg.dataset.plotHeight,
            labelsInside: [...svg.querySelectorAll('text')].every(t => {
              const r = t.getBoundingClientRect(), b = svg.getBoundingClientRect();
              return r.left >= b.left - 1 && r.right <= b.right + 1 &&
                r.top >= b.top - 1 && r.bottom <= b.bottom + 1;
            })};
        }""")
        assert focused["width"] == focused["height"]
        assert focused["labelsInside"]
        page.locator("[data-focus-toggle=quadrant]").click()
        page.close()
        browser.close()
