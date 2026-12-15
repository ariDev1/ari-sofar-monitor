"""Browser acceptance for v0.8.0 analytical Focus Mode.

All evidence is synthetic and isolated in temporary SQLite databases. No
physical logger is contacted and the operational service is never touched.
"""
import asyncio
from dataclasses import replace
import json
import threading
import time

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

from test_workspace_browser import (PANELS, collapsed, open_viewer, toggle,
                                    workspace_service)  # noqa: F401
from test_history_layers_browser import (ROOT, build_history_database,
                                         history_service)  # noqa: F401
from test_acquisition_browser import acquisition_service  # noqa: F401


def focus_button(page, panel_id):
    return page.locator(f"[data-focus-toggle={panel_id}]")


def focused_panel(page):
    return page.evaluate(
        "() => document.querySelector('.workstation').dataset.focusPanel || null")


def history_metrics(page):
    return page.evaluate("""() => {
      const svg = document.querySelector('#history-plot');
      const rect = svg.getBoundingClientRect();
      const wrap = document.querySelector('.chart-wrap').getBoundingClientRect();
      const inspector = document.querySelector('.sample-inspector').getBoundingClientRect();
      return {svgWidth: rect.width, svgHeight: rect.height,
        plotWidth: Number(svg.dataset.plotWidth), plotHeight: Number(svg.dataset.plotHeight),
        plotLeft: Number(svg.dataset.plotLeft), plotTop: Number(svg.dataset.plotTop),
        viewBox: svg.getAttribute('viewBox'),
        wrapLeft: wrap.left, wrapRight: wrap.right, wrapHeight: wrap.height,
        inspectorLeft: inspector.left, inspectorRight: inspector.right,
        inspectorTop: inspector.top, inspectorWidth: inspector.width,
        horizontalOverflow: document.documentElement.scrollWidth >
          document.documentElement.clientWidth + 1};
    }""")


def quadrant_metrics(page):
    return page.evaluate("""() => {
      const svg = document.querySelector('#pq-plot');
      const rect = svg.getBoundingClientRect();
      const axes = [...svg.querySelectorAll('.plot-axis')].map(line => {
        const box = line.getBBox();
        return {width: box.width, height: box.height, x: box.x, y: box.y};
      });
      const labels = [...svg.querySelectorAll('text')].map(label => {
        const box = label.getBoundingClientRect();
        return {text: label.textContent, left: box.left, right: box.right,
          top: box.top, bottom: box.bottom};
      });
      const inside = labels.every(label => label.left >= rect.left - 1 &&
        label.right <= rect.right + 1 && label.top >= rect.top - 1 &&
        label.bottom <= rect.bottom + 1);
      const readout = document.querySelector('#pq-calculations').getBoundingClientRect();
      return {svgWidth: rect.width, svgHeight: rect.height,
        plotWidth: Number(svg.dataset.plotWidth),
        plotHeight: Number(svg.dataset.plotHeight),
        originX: Number(svg.dataset.originX), originY: Number(svg.dataset.originY),
        radius: Number(svg.dataset.radius),
        viewBox: svg.getAttribute('viewBox'), axes, labelsInside: inside,
        readoutRight: readout.right, readoutLeft: readout.left,
        horizontalOverflow: document.documentElement.scrollWidth >
          document.documentElement.clientWidth + 1};
    }""")


def test_focus_header_controls_and_separation(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        assert page.locator("[data-focus-toggle]").count() == 2
        assert sorted(page.evaluate(
            "() => [...document.querySelectorAll('[data-focus-toggle]')].map(b => b.dataset.focusToggle)"
        )) == ["history", "quadrant"]
        assert page.locator("[data-focus-toggle]").evaluate_all(
            "els => els.every(b => b.tagName === 'BUTTON' && b.type === 'button')")
        for panel in PANELS:
            header = page.locator(f'[data-workspace-panel="{panel}"] > .panel-header')
            focus = header.locator("[data-focus-toggle]")
            collapse = header.locator("[data-workspace-toggle]")
            assert collapse.count() == 1
            if panel in ("history", "quadrant"):
                assert focus.count() == 1
                # [title] ... [Maximize] [Fold]: maximize immediately precedes
                # the collapse button, which stays the far-right last child.
                order = header.evaluate("""e => {
                  const focus = e.querySelector('[data-focus-toggle]');
                  const collapse = e.querySelector('[data-workspace-toggle]');
                  return {adjacent: focus.nextElementSibling === collapse,
                    lastIsCollapse: [...e.children].at(-1) === collapse};
                }""")
                assert order == {"adjacent": True, "lastIsCollapse": True}, panel
                style = focus.evaluate("""b => {
                  const s = getComputedStyle(b);
                  const r = b.getBoundingClientRect();
                  const collapse = b.nextElementSibling.getBoundingClientRect();
                  return {width: r.width, height: r.height,
                    color: s.color, outlineWidth: s.outlineWidth,
                    gap: collapse.left - r.right,
                    paths: b.querySelectorAll('svg path').length,
                    title: b.title, label: b.getAttribute('aria-label')};
                }""")
                assert style["width"] == 18 and style["height"] == 18
                assert style["color"] == "rgb(107, 138, 122)"
                assert style["paths"] == 4
                assert style["title"] == "Enter focus mode"
                assert "Enter focus mode" in style["label"]
                assert 0 <= style["gap"] <= 8
                # Hover increases contrast.
                focus.hover()
                assert focus.evaluate("b => getComputedStyle(b).color") == \
                    "rgb(217, 255, 230)"
                # Keyboard focus indicator is visible.
                focus.focus()
                page.keyboard.press("Tab")
                page.keyboard.press("Shift+Tab")
                assert focus.evaluate(
                    "b => getComputedStyle(b).outlineWidth") == "2px"
            else:
                assert focus.count() == 0
        # Maximize and collapse are separate actions: maximizing must not fold.
        before = page.evaluate(
            "() => localStorage.getItem('ari-sofar.workspace.panels.v1')")
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "history"
        assert not collapsed(page, "history")
        assert page.locator('[data-workspace-panel="history"]').is_visible()
        assert page.locator("[data-workspace-toggle=history]").get_attribute(
            "aria-expanded") == "true"
        assert page.evaluate(
            "() => localStorage.getItem('ari-sofar.workspace.panels.v1')") == before
        # Restore icon and tooltip.
        assert focus_button(page, "history").get_attribute("title") == \
            "Exit focus mode (Esc)"
        assert "Exit focus mode" in focus_button(page, "history").get_attribute(
            "aria-label")
        assert focus_button(page, "history").locator("svg path").count() == 4
        page.close()
        browser.close()


def test_focus_enter_exit_restore_escape_and_layout_preservation(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        # Mixed folding state and scroll position must survive focus mode.
        toggle(page, "battery")
        toggle(page, "quadrant")
        page.evaluate("() => window.scrollTo(0, 320)")
        page.wait_for_timeout(250)
        scroll_before = page.evaluate("() => window.scrollY")
        assert scroll_before > 0
        folding_before = {
            panel: collapsed(page, panel) for panel in PANELS}
        storage_before = page.evaluate(
            "() => localStorage.getItem('ari-sofar.workspace.panels.v1')")
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) == "history"
        # Application header and device strip remain accessible; other
        # workspace panels are hidden and the focused panel expands.
        assert page.locator(".status-bar").is_visible()
        assert page.locator(".device-strip").is_visible()
        assert page.locator("#device-select").is_visible()
        assert page.locator("#acquisition-toggle").is_visible()
        assert page.locator(".ac-section").is_hidden()
        assert page.locator(".dc-grid").is_hidden()
        assert page.locator(".internal-strip").is_hidden()
        assert page.locator('[data-workspace-panel="quadrant"]').is_hidden()
        assert page.locator('[data-workspace-panel="history"]').is_visible()
        assert page.locator(".workstation").evaluate(
            "e => e.getBoundingClientRect().width") >= 1660
        # Restore via the button.
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) is None
        assert {panel: collapsed(page, panel) for panel in PANELS} == folding_before
        assert page.evaluate(
            "() => localStorage.getItem('ari-sofar.workspace.panels.v1')") == \
            storage_before
        assert abs(page.evaluate("() => window.scrollY") - scroll_before) <= 2
        assert page.evaluate("document.activeElement.dataset.focusToggle") == "history"
        assert page.locator(".ac-section").is_visible()
        assert page.locator(".dc-grid").is_visible()
        # Escape exits focus mode as well, and restores keyboard focus.
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(400)
        assert focused_panel(page) == "quadrant"
        assert page.locator('[data-workspace-panel="history"]').is_hidden()
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        assert focused_panel(page) is None
        assert page.evaluate("document.activeElement.dataset.focusToggle") == "quadrant"
        assert {panel: collapsed(page, panel) for panel in PANELS} == folding_before
        assert not errors, errors
        page.close()
        browser.close()


def test_focus_from_collapsed_panel_preserves_fold_and_global_controls(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        toggle(page, "history")
        toggle(page, "battery")
        assert collapsed(page, "history")
        stored = page.evaluate(
            "() => localStorage.getItem('ari-sofar.workspace.panels.v1')")
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "history"
        # Temporarily exposed contents despite saved collapsed preference.
        assert page.locator('[data-workspace-panel="history"]').get_attribute(
            "data-collapsed") == "false"
        assert page.locator("#history-controls").is_visible()
        assert page.locator("#history-plot").is_visible()
        assert page.locator("#history-plot circle").count() > 0
        assert page.evaluate(
            "() => JSON.parse(localStorage.getItem('ari-sofar.workspace.panels.v1')"
            ").collapsed.history") is True
        assert page.evaluate(
            "() => localStorage.getItem('ari-sofar.workspace.panels.v1')") == stored
        focus_button(page, "history").click()
        page.wait_for_timeout(400)
        assert collapsed(page, "history")
        assert page.locator('[data-workspace-panel="history"]').evaluate(
            "e => e.getBoundingClientRect().height") < 40
        assert collapsed(page, "battery")
        # Global controls continue to work in the ordinary workspace.
        page.locator("#workspace-expand").click()
        page.wait_for_timeout(400)
        assert not any(collapsed(page, panel) for panel in PANELS)
        page.locator("#workspace-collapse").click()
        page.wait_for_timeout(300)
        assert all(collapsed(page, panel) for panel in PANELS)
        page.locator("#workspace-expand").click()
        page.wait_for_timeout(300)
        # Global collapse during focus does not remove the focused view.
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(300)
        page.locator("#workspace-collapse").click()
        page.wait_for_timeout(300)
        assert focused_panel(page) == "quadrant"
        assert page.locator("#pq-plot").is_visible()
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(300)
        assert all(collapsed(page, panel) for panel in PANELS)
        assert page.locator("#pq-plot").is_hidden()
        page.close()
        browser.close()


def test_focus_escape_respects_open_drawer_priority(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(400)
        page.locator('button[data-open="settings"]').click()
        page.locator("#settings-body").get_by_text(
            "Stored snapshot status · no device request").wait_for()
        assert page.locator('[data-drawer="settings"]').is_visible()
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        assert page.locator('[data-drawer="settings"]').is_hidden()
        assert focused_panel(page) == "history", \
            "drawer dismissal must consume the first Escape"
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert focused_panel(page) is None
        page.close()
        browser.close()


def test_focus_repeated_cycles_no_duplicate_observers_or_charts(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1665, "height": 895})
        page = context.new_page()
        page.add_init_script("""(() => {
          window.__focusProbe = {observers: 0, listeners: new Map()};
          const RealResizeObserver = window.ResizeObserver;
          window.ResizeObserver = class extends RealResizeObserver {
            constructor(callback) {
              super(callback);
              window.__focusProbe.observers += 1;
            }
          };
          const realAdd = EventTarget.prototype.addEventListener;
          EventTarget.prototype.addEventListener = function(type, listener, options) {
            if (this === window || this === document ||
                (this instanceof Element &&
                 (this.id === 'history-plot' || this.id === 'pq-plot' ||
                  this.dataset?.workspacePanel || this.dataset?.focusToggle))) {
              const key = `${this === window ? 'window' : this === document ? 'document' :
                (this.id || this.dataset.workspacePanel || this.dataset.focusToggle)}:${type}`;
              const map = window.__focusProbe.listeners;
              map.set(key, (map.get(key) || 0) + 1);
            }
            return realAdd.call(this, type, listener, options);
          };
        })();""")
        open_viewer(page, workspace_service)
        page.wait_for_timeout(500)
        probe_before = page.evaluate("""() => ({
          observers: window.__focusProbe.observers,
          listeners: Object.fromEntries(window.__focusProbe.listeners)})""")
        assert probe_before["observers"] == 2, probe_before
        for _ in range(4):
            for panel in ("history", "quadrant"):
                focus_button(page, panel).click()
                page.wait_for_timeout(350)
                assert focused_panel(page) == panel
                assert page.locator("#history-plot").count() == 1
                assert page.locator("#pq-plot").count() == 1
                focus_button(page, panel).click()
                page.wait_for_timeout(350)
                assert focused_panel(page) is None
        page.wait_for_timeout(500)
        probe_after = page.evaluate("""() => ({
          observers: window.__focusProbe.observers,
          listeners: Object.fromEntries(window.__focusProbe.listeners)})""")
        assert probe_after == probe_before
        assert page.locator("#history-plot").count() == 1
        assert page.locator("#pq-plot").count() == 1
        assert page.locator("#history-plot circle").count() > 0
        assert page.locator("#pq-plot .plot-tick").count() >= 9
        page.close()
        context.close()
        browser.close()


def test_history_focus_dimensions_geometry_and_state_preservation(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        # Configure a non-default visualization and pin an exact stored sample.
        page.locator("#history-location").select_option("pcc")
        page.locator("#history-window").select_option("300")
        page.locator("#history-layer-trend").check()
        page.locator("#history-trend-window").select_option("60")
        page.locator("#history-trend-method").select_option("median")
        page.locator("#history-phases label[data-series=l2] input").uncheck()
        page.wait_for_timeout(700)
        page.locator("#history-plot circle[data-series=pcc_active_power_total]").last.click()
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        page.wait_for_timeout(300)
        pinned = page.locator("#sample-summary").inner_text()
        state_before = page.evaluate("""() => ({
          location: document.querySelector('#history-location').value,
          window: document.querySelector('#history-window').value,
          trend: document.querySelector('#history-layer-trend').checked,
          trendWindow: document.querySelector('#history-trend-window').value,
          method: document.querySelector('#history-trend-method').value,
          l2: document.querySelector('#history-phases label[data-series=l2] input').checked,
          paused: document.querySelector('#history-pause').textContent,
          display: document.querySelector('#history-display-mode').textContent,
          count: document.querySelector('#history-count').textContent})""")
        ordinary = history_metrics(page)
        assert ordinary["plotWidth"] > 0 and ordinary["plotHeight"] > 0
        focus_button(page, "history").click()
        page.wait_for_timeout(900)
        assert focused_panel(page) == "history"
        focused = history_metrics(page)
        # The actual plotted geometry, not merely the surrounding panel, grows.
        assert focused["plotWidth"] > ordinary["plotWidth"] * 1.35, (ordinary, focused)
        assert focused["plotHeight"] > ordinary["plotHeight"] * 1.8, (ordinary, focused)
        assert focused["svgWidth"] > ordinary["svgWidth"]
        assert focused["svgHeight"] > ordinary["svgHeight"]
        assert focused["viewBox"] == \
            f"0 0 {round(focused['svgWidth'])} {round(focused['svgHeight'])}"
        assert not focused["horizontalOverflow"]
        # Sample inspector stays beside the plotting area on a wide display and
        # does not consume excessive chart width.
        assert focused["inspectorLeft"] >= focused["wrapRight"] - 1
        assert focused["inspectorWidth"] <= 340
        # State, controls, pinned sample and layers are all preserved.
        after = page.evaluate("""() => ({
          location: document.querySelector('#history-location').value,
          window: document.querySelector('#history-window').value,
          trend: document.querySelector('#history-layer-trend').checked,
          trendWindow: document.querySelector('#history-trend-window').value,
          method: document.querySelector('#history-trend-method').value,
          l2: document.querySelector('#history-phases label[data-series=l2] input').checked,
          paused: document.querySelector('#history-pause').textContent,
          display: document.querySelector('#history-display-mode').textContent,
          count: document.querySelector('#history-count').textContent})""")
        assert after == state_before
        assert page.locator("#sample-summary").inner_text() == pinned
        assert page.locator("#inspector-state").inner_text().startswith("Selected sample")
        assert page.locator(".history-trend").count() > 0
        assert page.locator("#history-controls").is_visible()
        assert page.locator("#energy-meta").is_visible()
        assert page.locator("#history-legend").is_visible()
        # Labels stay inside the SVG and use responsive tick density.
        geometry = page.evaluate("""() => {
          const svg = document.querySelector('#history-plot');
          const rect = svg.getBoundingClientRect();
          const texts = [...svg.querySelectorAll('text')].map(t => t.getBoundingClientRect());
          return {inside: texts.every(r => r.left >= rect.left - 1 &&
            r.right <= rect.right + 1 && r.top >= rect.top - 1 &&
            r.bottom <= rect.bottom + 1),
            labels: texts.length,
            verticalGrid: svg.querySelectorAll('.chart-grid').length};
        }""")
        assert geometry["inside"], geometry
        assert geometry["labels"] >= 8
        # Pointer-coordinate mapping: a click at the screen position of a
        # stored sample selects that exact measurement.
        target = page.evaluate("""() => {
          const svg = document.querySelector('#history-plot');
          const circle = [...svg.querySelectorAll(
            'circle[data-series=pcc_active_power_total]')].at(-2);
          const ctm = svg.getScreenCTM();
          const p = new DOMPoint(+circle.getAttribute('cx'), +circle.getAttribute('cy'))
            .matrixTransform(ctm);
          return {x: p.x, y: p.y, id: circle.getAttribute('data-measurement-id')};
        }""")
        page.mouse.click(target["x"], target["y"])
        page.wait_for_timeout(500)
        selected_id = page.evaluate("""() => {
          const c = document.querySelector(
            '#history-plot circle[stroke="var(--text)"]');
          return c ? c.getAttribute('data-measurement-id') : null;
        }""")
        assert selected_id == target["id"]
        new_pinned = page.locator("#sample-summary").inner_text()
        assert new_pinned != pinned
        # Resizing while focused recalculates geometry but never replaces the
        # pinned sample.
        page.set_viewport_size({"width": 1280, "height": 720})
        page.wait_for_timeout(700)
        smaller = history_metrics(page)
        assert smaller["plotWidth"] < focused["plotWidth"]
        assert smaller["plotHeight"] < focused["plotHeight"]
        assert smaller["plotWidth"] > 0 and smaller["plotHeight"] > 0
        assert not smaller["horizontalOverflow"]
        assert page.locator("#sample-summary").inner_text() == new_pinned
        # Exit restores the ordinary geometry and still preserves the sample.
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.wait_for_timeout(500)
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        assert focused_panel(page) is None
        restored = history_metrics(page)
        assert abs(restored["plotWidth"] - ordinary["plotWidth"]) < 3
        assert abs(restored["plotHeight"] - ordinary["plotHeight"]) < 3
        assert page.locator("#sample-summary").inner_text() == new_pinned
        assert page.evaluate("document.activeElement.dataset.focusToggle") == "history"
        assert not errors, errors
        page.close()
        browser.close()


def test_history_focus_gap_and_counter_visualization_integrity(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "gapped":
        pytest.skip("gap and counter geometry use the gapped fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        page.goto(history_service["url"])
        page.locator("#footer-cycle").get_by_text(
            history_service["device"].name, exact=False).wait_for(timeout=20000)
        page.locator("#history-plot circle").first.wait_for(timeout=15000)
        page.locator("#history-window").select_option("1800")
        page.wait_for_timeout(500)
        page.locator("#history-group").select_option("counters")
        page.wait_for_timeout(400)
        page.locator("#history-fields button[data-field=PV_TODAY]").click()
        page.locator("#history-plot circle").first.wait_for(timeout=10000)
        page.locator("[name=history-counter-mode][value=increment]").check()
        page.wait_for_timeout(400)
        before = page.evaluate("""() => ({
          points: document.querySelectorAll('#history-plot circle').length,
          resets: document.querySelectorAll('.history-reset').length,
          increments: document.querySelectorAll('.history-increment').length,
          summary: document.querySelector('#energy-summary').textContent,
          display: document.querySelector('#history-display-mode').textContent})""")
        focus_button(page, "history").click()
        page.wait_for_timeout(800)
        after = page.evaluate("""() => ({
          points: document.querySelectorAll('#history-plot circle').length,
          resets: document.querySelectorAll('.history-reset').length,
          increments: document.querySelectorAll('.history-increment').length,
          summary: document.querySelector('#energy-summary').textContent,
          display: document.querySelector('#history-display-mode').textContent,
          incrementChecked: document.querySelector(
            '[name=history-counter-mode][value=increment]').checked})""")
        assert after["points"] == before["points"]
        assert after["resets"] == before["resets"]
        assert after["increments"] == before["increments"]
        assert after["summary"] == before["summary"]
        assert after["display"] == before["display"]
        assert after["incrementChecked"] is True
        assert after["resets"] >= 1 and after["increments"] >= 1
        # Return to instantaneous view: the stored gap remains visible.
        page.locator("#history-group").select_option("ac")
        page.wait_for_timeout(800)
        assert page.locator(".history-gap").count() >= 1
        before_trace = page.locator(".history-signal-trace").first.get_attribute(
            "data-segments")
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        assert page.locator(".history-signal-trace").first.get_attribute(
            "data-segments") == before_trace
        page.close()
        browser.close()


def test_quadrant_focus_proportional_geometry_and_resize(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        page.locator("#pq-plot .plot-tick").first.wait_for()
        # Set a known P/Q evidence pair in the existing synthetic snapshot and
        # render through the ordinary diagram instance.
        geometry = page.evaluate("""async () => {
          const {renderQuadrant} = await import('/static/js/quadrant.js');
          const snapshot = await (await fetch(
            '/api/v1/devices/inverter_history/latest')).json();
          const p = snapshot.measurements.find(
            m => m.name === 'inverter_active_power_total');
          const q = snapshot.measurements.find(
            m => m.name === 'inverter_reactive_power_total');
          p.value = 120; q.value = 75;
          document.querySelector('#pq-location').value = 'inverter';
          document.querySelector('#show-total').checked = true;
          document.querySelector('#pq-scale').value = '200';
          renderQuadrant(snapshot);
          window.__focusSnapshot = snapshot;
          const svg = document.querySelector('#pq-plot');
          const origin = new DOMPoint(+svg.dataset.originX, +svg.dataset.originY);
          const end = svg.querySelector('.vector-endpoint');
          const dx = +end.getAttribute('cx') - origin.x;
          const dy = origin.y - +end.getAttribute('cy');
          const readout = [...document.querySelectorAll('#pq-calculations span')]
            .reduce((out, row) => {
              out[row.querySelector('b').textContent] =
                row.querySelector('strong').textContent;
              return out;
            }, {});
          return {dx, dy, radius: +svg.dataset.radius, readout,
            plotWidth: +svg.dataset.plotWidth, plotHeight: +svg.dataset.plotHeight,
            viewBox: svg.getAttribute('viewBox')};
        }""")
        assert abs(geometry["dx"] / geometry["dy"] - 120 / 75) < 1e-6
        assert abs(geometry["plotWidth"] - geometry["plotHeight"]) < 0.01
        assert geometry["readout"]["Active power (P)"] == "+120 W"
        assert geometry["readout"]["Reactive power (Q)"] == "+75 var"
        assert geometry["readout"]["Operating quadrant"] == "Q1"
        ordinary = quadrant_metrics(page)
        assert ordinary["plotWidth"] == 290 and ordinary["radius"] == 145
        assert ordinary["labelsInside"]
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(800)
        assert focused_panel(page) == "quadrant"
        # Re-render the fixed synthetic evidence in the focused instance.
        page.evaluate("""async () => {
          const {renderQuadrant} = await import('/static/js/quadrant.js');
          renderQuadrant(window.__focusSnapshot);
        }""")
        page.wait_for_timeout(150)
        focused = quadrant_metrics(page)
        assert focused["plotWidth"] > ordinary["plotWidth"] * 1.6, (ordinary, focused)
        assert focused["plotHeight"] > ordinary["plotHeight"] * 1.6
        assert abs(focused["plotWidth"] - focused["plotHeight"]) < 0.01
        assert len(focused["axes"]) == 2
        horizontal = max(focused["axes"], key=lambda axis: axis["width"])
        vertical = max(focused["axes"], key=lambda axis: axis["height"])
        assert abs(horizontal["width"] - focused["plotWidth"]) < 0.01
        assert abs(vertical["height"] - focused["plotHeight"]) < 0.01
        assert horizontal["width"] > 0 and vertical["height"] > 0
        assert focused["labelsInside"], focused
        assert not focused["horizontalOverflow"]
        assert focused["readoutLeft"] >= focused["originX"] + focused["radius"] - 1
        # Equal scaling and vector geometry remain numerically identical.
        focused_geometry = page.evaluate("""() => {
          const svg = document.querySelector('#pq-plot');
          const origin = new DOMPoint(+svg.dataset.originX, +svg.dataset.originY);
          const end = svg.querySelector('.vector-endpoint');
          const dx = +end.getAttribute('cx') - origin.x;
          const dy = origin.y - +end.getAttribute('cy');
          const readout = [...document.querySelectorAll('#pq-calculations span')]
            .reduce((out, row) => {
              out[row.querySelector('b').textContent] =
                row.querySelector('strong').textContent;
              return out;
            }, {});
          const labels = [...svg.querySelectorAll('.plot-quadrant')]
            .map(t => t.textContent);
          return {dx, dy, radius: +svg.dataset.radius, readout,
            labels, angle: Math.atan2(dy, dx) * 180 / Math.PI};
        }""")
        assert abs(focused_geometry["dx"] / focused_geometry["radius"] -
                   120 / 200) < 1e-6
        assert abs(focused_geometry["dy"] / focused_geometry["radius"] -
                   75 / 200) < 1e-6
        assert abs(focused_geometry["angle"] - 32.005383208) < 0.001
        assert focused_geometry["readout"] == geometry["readout"]
        assert focused_geometry["labels"] == ["Q1", "Q2", "Q3", "Q4"]
        # 2560x1440 expands the proportional plot further.
        page.set_viewport_size({"width": 2560, "height": 1440})
        page.wait_for_timeout(800)
        large = quadrant_metrics(page)
        assert large["plotWidth"] > focused["plotWidth"]
        assert abs(large["plotWidth"] - large["plotHeight"]) < 0.01
        assert large["labelsInside"] and not large["horizontalOverflow"]
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.wait_for_timeout(600)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(700)
        restored = quadrant_metrics(page)
        assert restored["plotWidth"] == 290 and restored["radius"] == 145
        assert page.evaluate("document.activeElement.dataset.focusToggle") == "quadrant"
        # Sign conventions and phase identification are unchanged.
        page.locator("#show-l1").check()
        page.wait_for_timeout(300)
        assert "L1" in page.locator("#pq-calculations").inner_text()
        page.locator("#show-total").check()
        assert not errors, errors
        page.close()
        browser.close()


def test_focus_device_switching_stays_focused_and_uses_new_device(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) == "history"
        first_value = page.locator(
            "#history-plot circle[data-series=inverter_active_power_total]").last.get_attribute(
                "aria-label")
        page.locator("#device-select").select_option(
            workspace_service["second"].id)
        page.locator("#footer-cycle").get_by_text(
            workspace_service["second"].name, exact=False).wait_for(timeout=15000)
        page.locator("#history-plot circle").first.wait_for(timeout=15000)
        page.wait_for_timeout(500)
        assert focused_panel(page) == "history"
        assert page.locator(".device-strip").is_visible()
        second_value = page.locator(
            "#history-plot circle[data-series=inverter_active_power_total]").last.get_attribute(
                "aria-label")
        assert second_value != first_value
        assert workspace_service["second"].name not in page.locator(
            "#history-plot").text_content()
        # Switch to Four-Quadrant focus and change device again.
        focus_button(page, "history").click()
        page.wait_for_timeout(300)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "quadrant"
        page.locator("#device-select").select_option(
            workspace_service["first"].id)
        page.locator("#footer-cycle").get_by_text(
            workspace_service["first"].name, exact=False).wait_for(timeout=15000)
        page.wait_for_timeout(600)
        assert focused_panel(page) == "quadrant"
        assert page.locator("#pq-plot .plot-tick").count() >= 9
        assert not errors, errors
        page.close()
        browser.close()


def test_focus_paused_device_and_service_controls(acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "history"
        toggle_button = page.locator("#acquisition-toggle")
        toggle_button.click()
        page.wait_for_function(
            "() => document.querySelector('#acquisition-toggle').textContent.trim() === 'Resume acquisition'")
        assert focused_panel(page) == "history"
        assert page.locator("#acquisition-note").is_visible()
        assert page.locator("#acquisition-state").inner_text() == "Paused"
        assert page.locator("#history-plot circle").count() > 0
        first = acquisition_service["first"].id
        paused_count = acquisition_service["counts"].get(first, 0)
        page.wait_for_timeout(1800)
        assert acquisition_service["counts"].get(first, 0) == paused_count
        # Entering and leaving focus never resumes acquisition.
        focus_button(page, "history").click()
        page.wait_for_timeout(350)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "quadrant"
        assert page.locator("#acquisition-state").inner_text() == "Paused"
        assert page.locator("#acquisition-note").is_visible()
        assert acquisition_service["counts"].get(first, 0) == paused_count
        # Resume through the existing global control while focused.
        toggle_button.click()
        page.wait_for_function(
            "() => document.querySelector('#acquisition-toggle').textContent.trim() === 'Pause acquisition'")
        assert focused_panel(page) == "quadrant"
        assert page.locator("#acquisition-note").is_hidden()
        assert acquisition_service["counts"].get(first, 0) > paused_count
        page.close()
        browser.close()


@pytest.fixture
def empty_focus_service(tmp_path):
    catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id="empty_synthetic", name="EMPTY SYNTHETIC",
                     catalogue="sofar_hyd_g3", address="SET_LOCALLY", enabled=True)
    database = tmp_path / "empty-focus.sqlite"
    Store(database).close()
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


def test_focus_offline_device_without_historical_data(empty_focus_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(empty_focus_service["url"])
        page.locator("#device-select option").first.wait_for(state="attached",
                                                             timeout=20000)
        page.locator("#footer-cycle").get_by_text(
            "No acquisition history", exact=False).wait_for(timeout=15000)
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        assert focused_panel(page) == "history"
        assert "No stored samples in selected time range" in page.locator(
            "#history-plot").text_content()
        assert page.locator("#history-plot circle").count() == 0
        assert page.locator(".status-bar").is_visible()
        focus_button(page, "history").click()
        page.wait_for_timeout(300)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) == "quadrant"
        assert "Active power unavailable" in page.locator("#pq-legend").inner_text()
        assert page.locator("#pq-plot .vector").count() == 0
        assert page.locator("#pq-plot .vector-endpoint").count() == 0
        # No measurements are fabricated; the empty diagram still has readable
        # proportional axes and can always be exited.
        assert page.locator("#pq-plot .plot-tick").count() >= 9
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert focused_panel(page) is None
        assert not errors, errors
        page.close()
        browser.close()


@pytest.mark.parametrize("panel", ["history", "quadrant"])
@pytest.mark.parametrize("viewport", [
    (1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3840, 2160),
    (768, 1024), (390, 844),
])
def test_focus_responsive_viewports_have_no_overflow_and_restorable(
        workspace_service, panel, viewport):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0],
                                         "height": viewport[1]})
        page.goto(workspace_service["url"])
        page.locator("#device-select option").nth(1).wait_for(
            state="attached", timeout=20000)
        page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
            timeout=20000)
        focus_button(page, panel).click()
        page.wait_for_timeout(700)
        assert focused_panel(page) == panel
        button = focus_button(page, panel)
        assert button.is_visible()
        assert button.get_attribute("title") == "Exit focus mode (Esc)"
        state = page.evaluate("""() => {
          const overflow = document.documentElement.scrollWidth >
            document.documentElement.clientWidth + 1;
          const button = document.querySelector('[data-focus-toggle]');
          return {overflow,
            restoreVisible: [...document.querySelectorAll('[data-focus-toggle]')]
              .some(b => b.title === 'Exit focus mode (Esc)' &&
                b.getBoundingClientRect().width > 0 &&
                b.getBoundingClientRect().height > 0)};
        }""")
        assert not state["overflow"], (panel, viewport, state)
        assert state["restoreVisible"], (panel, viewport)
        if panel == "history":
            metrics = history_metrics(page)
            assert metrics["plotWidth"] > 100 and metrics["plotHeight"] > 100
            if viewport[0] <= 768:
                assert metrics["inspectorTop"] >= \
                    page.locator(".chart-wrap").evaluate(
                        "e => e.getBoundingClientRect().bottom") - 1
        else:
            metrics = quadrant_metrics(page)
            assert abs(metrics["plotWidth"] - metrics["plotHeight"]) < 0.01
            assert metrics["plotWidth"] > 100
            assert metrics["labelsInside"], (viewport, metrics)
        button.click()
        page.wait_for_timeout(300)
        assert focused_panel(page) is None
        page.close()
        browser.close()


def test_focus_hidden_history_requests_and_bar_animation_are_suppressed(
        acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(700)
        assert focused_panel(page) == "quadrant"
        # Observe hidden history requests across a full history refresh window.
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        # Observe hidden AC DOM mutations and animation callbacks.
        page.evaluate("""() => {
          window.__focusPerf = {mutations: 0, frames: 0, details: []};
          new MutationObserver(records => {
            window.__focusPerf.mutations += records.length;
            for (const record of records.slice(0, 6))
              window.__focusPerf.details.push({
                type: record.type, attr: record.attributeName,
                target: record.target.className?.baseVal || record.target.className ||
                  record.target.tagName, old: record.oldValue});
          }).observe(document.querySelector('.ac-section'),
            {subtree: true, childList: true, attributes: true, characterData: true});
          const realRequest = window.requestAnimationFrame;
          window.requestAnimationFrame = callback => {
            window.__focusPerf.frames += 1;
            return realRequest.call(window, callback);
          };
        }""")
        frozen = page.locator(
            "#ac-matrices .cell-meter .meter-level.pos").first.evaluate(
                "e => getComputedStyle(e).transform")
        page.wait_for_timeout(10500)
        assert not any("/history/series" in url for url in requests), requests
        assert any("/latest" in url for url in requests), requests
        assert page.evaluate("window.__focusPerf.frames") == 0
        assert page.locator(
            "#ac-matrices .cell-meter .meter-level.pos").first.evaluate(
                "e => getComputedStyle(e).transform") == frozen
        assert page.evaluate("window.__focusPerf.mutations") == 0, \
            page.evaluate("window.__focusPerf.details")
        # After exiting, hidden history resumes its normal pipeline and the
        # animated measurement workspace renders again from accepted data.
        page.evaluate("() => { window.__focusPerf.frames = 0; }")
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(1500)
        assert focused_panel(page) is None
        assert page.evaluate("window.__focusPerf.frames") > 0
        assert page.locator("#pq-plot .plot-tick").count() >= 9
        page.close()
        browser.close()


def test_focus_resize_is_coalesced_without_feedback_loop(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        for width, height in ((1600, 1000), (1280, 720), (1700, 900),
                              (1366, 768), (1920, 1080)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(60)
        page.wait_for_timeout(600)
        stable = history_metrics(page)
        page.evaluate("""() => {
          window.__viewBoxChanges = 0;
          const svg = document.querySelector('#history-plot');
          window.__viewBoxObserver = new MutationObserver(records => {
            window.__viewBoxChanges += records.length;
          });
          window.__viewBoxObserver.observe(svg, {
            attributes: true, attributeFilter: ['viewBox']});
        }""")
        page.wait_for_timeout(600)
        assert page.evaluate("window.__viewBoxChanges") == 0
        assert abs(history_metrics(page)["plotWidth"] -
                   stable["plotWidth"]) < 0.01
        page.evaluate("window.__viewBoxObserver.disconnect()")
        page.close()
        browser.close()


def test_focus_mode_acceptance_screenshots_and_dimensions(workspace_service):
    """Generate the public synthetic acceptance screenshots outside the repo."""
    from pathlib import Path
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        ordinary_history = history_metrics(page)
        page.locator(".history-panel").screenshot(
            path=str(out / "focus-01-ordinary-history.png"))
        ordinary_quadrant = quadrant_metrics(page)
        page.locator(".quadrant-panel").screenshot(
            path=str(out / "focus-04-ordinary-quadrant.png"))
        focus_button(page, "history").click()
        page.wait_for_timeout(800)
        focused_history = history_metrics(page)
        page.screenshot(path=str(out / "focus-02-maximized-history-1920x1080.png"))
        page.locator("#history-plot circle").last.click()
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        page.wait_for_timeout(300)
        page.screenshot(path=str(out / "focus-03-maximized-history-pinned-sample.png"))
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(700)
        focused_quadrant = quadrant_metrics(page)
        page.screenshot(path=str(out / "focus-05-maximized-quadrant-1920x1080.png"))
        page.set_viewport_size({"width": 2560, "height": 1440})
        page.wait_for_timeout(700)
        focused_quadrant_2560 = quadrant_metrics(page)
        page.screenshot(path=str(out / "focus-06-maximized-quadrant-2560x1440.png"))
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.wait_for_timeout(500)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(500)
        page.screenshot(path=str(out / "focus-07-restored-workspace.png"),
                        full_page=True)
        # Narrow layout screenshot.
        page.set_viewport_size({"width": 768, "height": 1024})
        page.wait_for_timeout(300)
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        narrow_history = history_metrics(page)
        page.screenshot(path=str(out / "focus-09-narrow-history-768x1024.png"),
                        full_page=True)
        focus_button(page, "history").click()
        page.wait_for_timeout(300)
        dimensions = {
            "ordinary_history": {
                "svg": [round(ordinary_history["svgWidth"], 1),
                        round(ordinary_history["svgHeight"], 1)],
                "plot": [round(ordinary_history["plotWidth"], 1),
                         round(ordinary_history["plotHeight"], 1)]},
            "focused_history_1920x1080": {
                "svg": [round(focused_history["svgWidth"], 1),
                        round(focused_history["svgHeight"], 1)],
                "plot": [round(focused_history["plotWidth"], 1),
                         round(focused_history["plotHeight"], 1)]},
            "ordinary_quadrant": {
                "svg": [round(ordinary_quadrant["svgWidth"], 1),
                        round(ordinary_quadrant["svgHeight"], 1)],
                "plot_diameter": round(ordinary_quadrant["plotWidth"], 1)},
            "focused_quadrant_1920x1080": {
                "svg": [round(focused_quadrant["svgWidth"], 1),
                        round(focused_quadrant["svgHeight"], 1)],
                "plot_diameter": round(focused_quadrant["plotWidth"], 1)},
            "focused_quadrant_2560x1440": {
                "svg": [round(focused_quadrant_2560["svgWidth"], 1),
                        round(focused_quadrant_2560["svgHeight"], 1)],
                "plot_diameter": round(focused_quadrant_2560["plotWidth"], 1)},
            "narrow_history_768x1024": {
                "svg": [round(narrow_history["svgWidth"], 1),
                        round(narrow_history["svgHeight"], 1)],
                "plot": [round(narrow_history["plotWidth"], 1),
                         round(narrow_history["plotHeight"], 1)]},
        }
        (out / "focus-mode-dimensions.json").write_text(
            json.dumps(dimensions, indent=2) + "\n")
        page.close()
        browser.close()


def test_focus_mode_paused_device_screenshot(acquisition_service):
    from pathlib import Path
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, acquisition_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        page.locator("#acquisition-toggle").click()
        page.wait_for_function(
            "() => document.querySelector('#acquisition-toggle').textContent.trim() === 'Resume acquisition'")
        page.wait_for_timeout(300)
        page.screenshot(path=str(out / "focus-08-paused-device.png"))
        page.close()
        browser.close()


def test_focus_history_suspends_hidden_workspace_rendering_and_refreshes_history(
        acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, acquisition_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) == "history"
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.evaluate("""() => {
          window.__hiddenProbe = {ac: 0, quadrant: 0};
          new MutationObserver(records => {
            window.__hiddenProbe.ac += records.length;
          }).observe(document.querySelector('.ac-section'),
            {subtree: true, childList: true, attributes: true, characterData: true});
          new MutationObserver(records => {
            window.__hiddenProbe.quadrant += records.length;
          }).observe(document.querySelector('.quadrant-panel'),
            {subtree: true, childList: true, attributes: true, characterData: true});
        }""")
        # Force the existing 10 s history throttle to be due; the next normal
        # live acquisition cycle must refresh visible history while hidden
        # measurement panels remain untouched.
        page.evaluate("""async () => {
          const {state} = await import('/static/js/history.js');
          state.lastRefreshAt = 0;
        }""")
        page.wait_for_timeout(2500)
        assert page.evaluate("window.__hiddenProbe") == {"ac": 0, "quadrant": 0}
        assert any("/history/series" in url for url in requests), requests
        assert page.locator("#history-plot circle").count() > 0
        assert page.locator("#acquisition-state").inner_text() == "Online"
        # Exiting restores hidden workspace rendering from the latest snapshot.
        focus_button(page, "history").click()
        page.wait_for_timeout(1500)
        assert page.evaluate("window.__hiddenProbe.ac") > 0
        assert page.locator(".ac-section").is_visible()
        assert page.locator(".quadrant-panel").is_visible()
        page.close()
        browser.close()


def test_focus_offline_and_partially_available_measurements(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        device_id = workspace_service["first"].id

        def offline_diagnostics(route):
            response = route.fetch()
            body = response.json()
            body["fresh"] = False
            body["worker_running"] = True
            body["has_history"] = True
            body["last_success_at"] = "2026-01-01T00:00:00+00:00"
            body["acquisition"] = {
                "device_id": device_id, "actual": "offline", "requested": True,
                "updated_at": "2026-01-01T00:00:01+00:00"}
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        def partial_latest(route):
            response = route.fetch()
            body = response.json()
            body["measurements"] = [
                m for m in body["measurements"]
                if m["name"] != "inverter_reactive_power_total"]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        page.route("**/diagnostics", offline_diagnostics)
        page.route("**/latest", partial_latest)
        open_viewer(page, workspace_service)
        assert page.locator("#acquisition-state").inner_text() == "Offline"
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "history"
        assert page.locator("#acquisition-state").inner_text() == "Offline"
        # Last stored evidence remains visible; missing Q is not replaced by zero.
        assert page.locator("#history-plot circle").count() > 0
        focus_button(page, "history").click()
        page.wait_for_timeout(300)
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) == "quadrant"
        assert page.locator("#acquisition-state").inner_text() == "Offline"
        assert "Signed reactive power unavailable" in page.locator(
            "#pq-legend").inner_text()
        assert page.locator("#pq-plot .active-only").count() == 1
        assert page.locator("#pq-plot .vector").count() == 0
        readout = page.locator("#pq-calculations").inner_text()
        assert "Reactive power (Q)" in readout and "—" in readout
        geometry = quadrant_metrics(page)
        assert abs(geometry["plotWidth"] - geometry["plotHeight"]) < 0.01
        assert geometry["labelsInside"]
        focus_button(page, "quadrant").click()
        page.wait_for_timeout(300)
        focus_button(page, "history").click()
        page.wait_for_timeout(500)
        assert focused_panel(page) == "history"
        page.close()
        browser.close()


def test_focus_expired_pinned_sample_stays_explicit(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) == "history"
        page.route("**/samples/**", lambda route: route.fulfill(
            status=404, content_type="application/json",
            body=json.dumps({"error": "not found"})))
        page.route("**/cycles/**", lambda route: route.fulfill(
            status=404, content_type="application/json",
            body=json.dumps({"error": "not found"})))
        page.locator("#history-plot circle").last.click()
        page.locator("#sample-summary").get_by_text(
            "no longer retained", exact=False).wait_for(timeout=10000)
        retained_note = page.locator("#sample-summary").inner_text()
        assert "Previously deleted measurements cannot be restored" in \
            page.locator("#sample-details").text_content()
        # Resizing the focused plot must not fabricate a replacement sample.
        page.set_viewport_size({"width": 1366, "height": 768})
        page.wait_for_timeout(600)
        assert page.locator("#sample-summary").inner_text() == retained_note
        assert page.locator("#inspector-state").inner_text().startswith("Selected sample")
        page.close()
        browser.close()
