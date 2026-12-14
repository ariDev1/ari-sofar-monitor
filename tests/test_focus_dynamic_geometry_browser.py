"""Browser regression for v0.8.1 dynamic Measurement History Focus Mode geometry.

Synthetic isolated fixtures only. Reproduces the reported Battery P(t) → I(t)
shrink and verifies a common responsive geometry mechanism across every
supported measurement group/type, delayed responses, device switching, browser
resizing, empty/unavailable states and existing narrow viewport coverage.
"""
import json
from pathlib import Path
import time

import pytest

from test_workspace_browser import open_viewer, workspace_service  # noqa: F401
from test_history_layers_browser import history_service  # noqa: F401
from test_focus_mode_browser import (empty_focus_service, focus_button,
                                     focused_panel, history_metrics)  # noqa: F401


def focus_geometry(page):
    return page.evaluate("""() => {
      const rect = selector => {
        const element = document.querySelector(selector);
        if (!element) return null;
        const box = element.getBoundingClientRect();
        return {top: box.top, bottom: box.bottom, left: box.left,
          right: box.right, width: box.width, height: box.height};
      };
      const svg = document.querySelector('#history-plot');
      const panel = document.querySelector('.history-panel');
      const energy = document.querySelector('#energy-meta');
      const controls = document.querySelector('#history-controls');
      const workspace = rect('.history-workspace');
      const chart = rect('.chart-wrap');
      const inspector = rect('.sample-inspector');
      const svgRect = rect('#history-plot');
      const panelRect = rect('.history-panel');
      const energyRect = rect('#energy-meta');
      return {
        group: document.querySelector('#history-group').value,
        field: document.querySelector('#history-fields button.is-active')?.dataset.field,
        energyHidden: energy.hidden,
        energyHeight: energy.hidden ? 0 : energyRect.height,
        controlsBottom: rect('#history-controls').bottom,
        workspaceTop: workspace.top, workspaceBottom: workspace.bottom,
        workspaceLeft: workspace.left, workspaceRight: workspace.right,
        workspaceHeight: workspace.height,
        chartHeight: chart.height, chartLeft: chart.left, chartRight: chart.right,
        inspectorHeight: inspector.height,
        inspectorTop: inspector.top, inspectorLeft: inspector.left,
        inspectorBottom: inspector.bottom,
        svgWidth: svgRect.width, svgHeight: svgRect.height,
        svgBottom: svgRect.bottom, chartBottom: chart.bottom,
        plotWidth: Number(svg.dataset.plotWidth),
        plotHeight: Number(svg.dataset.plotHeight),
        viewBox: svg.getAttribute('viewBox'),
        panelTop: panelRect.top, panelBottom: panelRect.bottom,
        panelHeight: panelRect.height,
        panelOverflow: panel.scrollHeight - panel.clientHeight,
        horizontalOverflow: document.documentElement.scrollWidth >
          document.documentElement.clientWidth + 1,
        scrollHeight: document.documentElement.scrollHeight,
        activeFocus: document.querySelector('.workstation').dataset.focusPanel || null,
        circles: svg.querySelectorAll('circle').length
      };
    }""")


def assert_fills_focused_workspace(metrics, *, wide=True):
    assert metrics["activeFocus"] == "history"
    assert metrics["plotWidth"] > 100
    assert metrics["plotHeight"] > 100
    assert metrics["panelOverflow"] <= 1, metrics
    assert not metrics["horizontalOverflow"], metrics
    # The SVG reaches the bottom of the chart wrap; no unused row remains
    # below the plot inside its chart area.
    assert abs(metrics["svgBottom"] - metrics["chartBottom"]) <= 2, metrics
    if wide:
        assert abs(metrics["chartBottom"] - metrics["workspaceBottom"]) <= 2, metrics
        assert abs(metrics["chartHeight"] - metrics["workspaceHeight"]) <= 2, metrics
        assert abs(metrics["inspectorHeight"] - metrics["chartHeight"]) <= 2, metrics
        assert metrics["inspectorLeft"] >= metrics["chartRight"] - 1, metrics
        assert abs(metrics["inspectorTop"] - metrics["workspaceTop"]) <= 2, metrics
    else:
        assert metrics["inspectorTop"] >= metrics["chartBottom"] - 1, metrics
        assert abs(metrics["inspectorBottom"] - metrics["workspaceBottom"]) <= 2, metrics


def assert_no_hidden_energy_reservation(metrics, expected_hidden):
    if expected_hidden:
        assert metrics["energyHidden"] is True
        assert metrics["energyHeight"] == 0
    else:
        assert metrics["energyHidden"] is False
        assert metrics["energyHeight"] > 0


def select_group(page, group):
    page.locator("#history-group").select_option(group)
    page.wait_for_timeout(350)


def select_field(page, field, wait=450):
    button = page.locator(f"#history-fields button[data-field={field}]")
    assert button.is_enabled(), field
    button.click()
    page.wait_for_timeout(wait)


def open_history_service(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").first.wait_for(state="attached",
                                                         timeout=20000)
    page.locator("#footer-cycle").get_by_text(
        service["device"].name, exact=False).wait_for(timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=15000)


def test_battery_P_to_I_shrink_regression_and_mandatory_sequence(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        ordinary = history_metrics(page)
        assert ordinary["svgHeight"] == 310 and ordinary["plotHeight"] == 175
        select_group(page, "battery")
        select_field(page, "P")
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        p_metrics = focus_geometry(page)
        assert_fills_focused_workspace(p_metrics)
        assert_no_hidden_energy_reservation(p_metrics, False)
        assert p_metrics["plotHeight"] > ordinary["plotHeight"] * 2
        # 4. Switch to Battery I(t): previously the plot shrank to ≈170 px and
        # left the final grid row empty. Now the freed energy space is used.
        select_field(page, "I")
        i_metrics = focus_geometry(page)
        assert_fills_focused_workspace(i_metrics)
        assert_no_hidden_energy_reservation(i_metrics, True)
        assert i_metrics["activeFocus"] == "history"
        assert i_metrics["plotHeight"] > p_metrics["plotHeight"] + 30, (p_metrics, i_metrics)
        assert i_metrics["workspaceHeight"] > p_metrics["workspaceHeight"] + 30
        assert abs(i_metrics["panelHeight"] - p_metrics["panelHeight"]) < 1
        assert i_metrics["plotWidth"] == pytest.approx(p_metrics["plotWidth"], abs=1)
        assert page.locator("#energy-meta").evaluate(
            "e => getComputedStyle(e).display") == "none"
        # 5–10. U(t), SOC(t), SOH(t), TEMP(t), return to P(t).
        for field in ("U", "SOC", "SOH", "TEMP"):
            select_field(page, field)
            metrics = focus_geometry(page)
            assert_fills_focused_workspace(metrics)
            assert_no_hidden_energy_reservation(metrics, True)
            assert metrics["field"] == field
            assert metrics["plotHeight"] == pytest.approx(
                i_metrics["plotHeight"], abs=1)
            assert metrics["workspaceHeight"] == pytest.approx(
                i_metrics["workspaceHeight"], abs=1)
        select_field(page, "P")
        returned = focus_geometry(page)
        assert_fills_focused_workspace(returned)
        assert_no_hidden_energy_reservation(returned, False)
        assert returned["plotHeight"] == pytest.approx(p_metrics["plotHeight"], abs=1)
        assert returned["workspaceHeight"] == pytest.approx(
            p_metrics["workspaceHeight"], abs=1)
        # 11. Switch AC, Battery and other groups without losing Focus Mode.
        select_group(page, "ac")
        select_field(page, "P")
        ac_p = focus_geometry(page)
        assert_fills_focused_workspace(ac_p)
        assert_no_hidden_energy_reservation(ac_p, False)
        select_field(page, "Q")
        ac_q = focus_geometry(page)
        assert_fills_focused_workspace(ac_q)
        assert_no_hidden_energy_reservation(ac_q, True)
        assert ac_q["plotHeight"] > ac_p["plotHeight"] + 30
        select_group(page, "battery")
        select_field(page, "I")
        # 12. Switch the selected device while remaining focused.
        before_device_geometry = focus_geometry(page)
        page.locator("#device-select").select_option(workspace_service["second"].id)
        page.locator("#footer-cycle").get_by_text(
            workspace_service["second"].name, exact=False).wait_for(timeout=15000)
        page.wait_for_timeout(600)
        switched = focus_geometry(page)
        assert_fills_focused_workspace(switched)
        assert switched["activeFocus"] == "history"
        # Device selection resets the history context through the existing
        # pipeline; reselecting Battery I(t) keeps the focused geometry.
        select_group(page, "battery")
        select_field(page, "I")
        switched_battery = focus_geometry(page)
        assert_fills_focused_workspace(switched_battery)
        assert_no_hidden_energy_reservation(switched_battery, True)
        assert switched_battery["plotHeight"] == pytest.approx(
            before_device_geometry["plotHeight"], abs=1)
        # 13. Resize browser while focused.
        for width, height in ((1280, 720), (2560, 1440), (1920, 1080)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(600)
            resized = focus_geometry(page)
            assert_fills_focused_workspace(resized)
            assert_no_hidden_energy_reservation(resized, True)
            assert resized["plotHeight"] > ordinary["plotHeight"], (width, resized)
        # 14. Exit and re-enter Focus Mode.
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        assert focused_panel(page) is None
        assert history_metrics(page)["svgHeight"] == 310
        assert history_metrics(page)["plotHeight"] == 175
        focus_button(page, "history").click()
        page.wait_for_timeout(600)
        reentered = focus_geometry(page)
        assert_fills_focused_workspace(reentered)
        assert reentered["plotHeight"] > ordinary["plotHeight"] * 2
        assert not errors, errors
        page.close()
        browser.close()


def test_dynamic_focus_geometry_across_desktop_viewports(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        select_group(page, "battery")
        select_field(page, "P")
        expected = {}
        for width, height in ((1280, 720), (1920, 1080), (2560, 1440)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(400)
            select_field(page, "P")
            ordinary = history_metrics(page)
            assert ordinary["svgHeight"] == 310
            assert ordinary["plotHeight"] == 175
            focus_button(page, "history").click()
            page.wait_for_timeout(650)
            p = focus_geometry(page)
            assert_fills_focused_workspace(p)
            assert_no_hidden_energy_reservation(p, False)
            assert p["plotHeight"] > ordinary["plotHeight"]
            select_field(page, "I")
            i = focus_geometry(page)
            assert_fills_focused_workspace(i)
            assert_no_hidden_energy_reservation(i, True)
            assert i["plotHeight"] > p["plotHeight"], (width, p, i)
            assert i["plotWidth"] == pytest.approx(p["plotWidth"], abs=1)
            expected[f"{width}x{height}"] = {
                "P": [round(p["plotWidth"], 1), round(p["plotHeight"], 1)],
                "I": [round(i["plotWidth"], 1), round(i["plotHeight"], 1)],
                "P_svg": [round(p["svgWidth"], 1), round(p["svgHeight"], 1)],
                "I_svg": [round(i["svgWidth"], 1), round(i["svgHeight"], 1)],
            }
            focus_button(page, "history").click()
            page.wait_for_timeout(450)
            assert focused_panel(page) is None
            assert history_metrics(page)["svgHeight"] == 310
        Path("/tmp/opencode/focus-081-viewport-dimensions.json").write_text(
            json.dumps(expected, indent=2) + "\n")
        page.close()
        browser.close()


def test_every_available_measurement_group_and_field_fills_focus_workspace(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "gapped":
        pytest.skip("full diagnostic measurement coverage uses the gapped fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_history_service(page, history_service)
        page.wait_for_timeout(600)
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        groups = ("ac", "pv", "battery", "internal", "bms", "diag_internal",
                  "diag_system", "counters")
        coverage = {}
        for group in groups:
            select_group(page, group)
            page.wait_for_timeout(350)
            buttons = page.locator("#history-fields button")
            count = buttons.count()
            fields = []
            for index in range(count):
                button = buttons.nth(index)
                if not button.is_enabled():
                    continue
                field = button.get_attribute("data-field")
                button.click()
                page.wait_for_timeout(450)
                metrics = focus_geometry(page)
                assert_fills_focused_workspace(metrics)
                assert metrics["activeFocus"] == "history"
                assert metrics["group"] == group
                assert metrics["plotHeight"] > 100
                if metrics["energyHidden"]:
                    assert metrics["energyHeight"] == 0
                    assert metrics["workspaceTop"] >= metrics["controlsBottom"] - 1
                else:
                    assert metrics["energyHeight"] > 0
                fields.append((field, round(metrics["plotHeight"], 1),
                               metrics["energyHidden"]))
            coverage[group] = fields
            assert fields, f"no enabled fields tested for {group}"
        # Key supported electrical quantities were actually selected.
        tested = {(group, item[0]) for group, items in coverage.items()
                  for item in items}
        for field in ("P", "Q", "S", "U", "I", "N", "PF", "f"):
            assert ("ac", field) in tested, field
        for field in ("P", "U", "I", "SOC", "SOH", "TEMP"):
            assert ("battery", field) in tested, field
        for field in ("SOC", "SOH", "U", "I"):
            assert ("bms", field) in tested, field
        assert any(group == "counters" for group, _ in tested)
        assert any(group == "diag_internal" for group, _ in tested)
        assert any(group == "diag_system" for group, _ in tested)
        assert any(group == "internal" for group, _ in tested)
        Path("/tmp/opencode/focus-081-measurement-coverage.json").write_text(
            json.dumps(coverage, indent=2) + "\n")
        assert not errors, errors
        page.close()
        browser.close()


def test_counter_visualization_and_energy_visibility_in_focus(history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "gapped":
        pytest.skip("counter geometry uses the gapped fixture")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_history_service(page, history_service)
        page.locator("#history-window").select_option("1800")
        page.wait_for_timeout(500)
        focus_button(page, "history").click()
        page.wait_for_timeout(650)
        select_group(page, "counters")
        select_field(page, "PV_TODAY", wait=700)
        cumulative = focus_geometry(page)
        assert_fills_focused_workspace(cumulative)
        assert cumulative["energyHidden"] is False
        assert "Device-reported counters" in page.locator(
            "#energy-meta .energy-heading strong").inner_text()
        page.locator("[name=history-counter-mode][value=increment]").check()
        page.wait_for_timeout(500)
        incremental = focus_geometry(page)
        assert_fills_focused_workspace(incremental)
        assert incremental["energyHidden"] is False
        assert incremental["plotHeight"] == pytest.approx(
            cumulative["plotHeight"], abs=1)
        assert page.locator(".history-increment").count() > 0
        assert page.locator(".history-reset").count() >= 1
        assert page.locator("#history-plot circle").count() > 0
        # Internal measurements hide the inapplicable energy summary and use
        # the additional workspace height.
        select_group(page, "internal")
        internal = focus_geometry(page)
        assert_fills_focused_workspace(internal)
        assert_no_hidden_energy_reservation(internal, True)
        assert internal["plotHeight"] > cumulative["plotHeight"] + 30
        page.close()
        browser.close()


def test_delayed_asynchronous_history_response_preserves_focus_geometry(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.add_init_script("""(() => {
          const realFetch = window.fetch;
          window.__delayHistorySeries = false;
          window.fetch = async (...args) => {
            const url = String(args[0] instanceof Request ? args[0].url : args[0]);
            if (window.__delayHistorySeries && url.includes('/history/series'))
              await new Promise(resolve => setTimeout(resolve, 700));
            return realFetch(...args);
          };
        })();""")
        open_viewer(page, workspace_service)
        select_group(page, "battery")
        select_field(page, "P")
        focus_button(page, "history").click()
        page.wait_for_timeout(650)
        p_metrics = focus_geometry(page)
        assert_fills_focused_workspace(p_metrics)
        page.evaluate("() => { window.__delayHistorySeries = true; }")
        page.locator("#history-fields button[data-field=I]").click()
        page.wait_for_timeout(120)
        # While the response is pending the empty plot still fills the
        # focused workspace.
        pending = focus_geometry(page)
        assert_fills_focused_workspace(pending)
        assert_no_hidden_energy_reservation(pending, True)
        assert pending["plotHeight"] > p_metrics["plotHeight"] + 30
        assert pending["circles"] == 0
        page.locator("#history-plot").get_by_text(
            "No stored samples in selected time range").wait_for(timeout=5000)
        page.wait_for_timeout(850)
        loaded = focus_geometry(page)
        assert_fills_focused_workspace(loaded)
        assert_no_hidden_energy_reservation(loaded, True)
        assert loaded["plotHeight"] == pytest.approx(pending["plotHeight"], abs=1)
        assert loaded["plotHeight"] > p_metrics["plotHeight"] + 30
        assert loaded["circles"] > 0
        page.evaluate("() => { window.__delayHistorySeries = false; }")
        # Subsequent explicit live refresh keeps the focused geometry.
        page.evaluate("() => import('/static/js/history.js').then(m => m.refreshHistory(true))")
        page.wait_for_timeout(700)
        refreshed = focus_geometry(page)
        assert_fills_focused_workspace(refreshed)
        assert refreshed["plotHeight"] == pytest.approx(loaded["plotHeight"], abs=1)
        assert refreshed["activeFocus"] == "history"
        page.close()
        browser.close()


def test_sample_inspector_content_changes_keep_plot_expanded(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        select_group(page, "battery")
        select_field(page, "I")
        focus_button(page, "history").click()
        page.wait_for_timeout(650)
        before_pin = focus_geometry(page)
        assert_fills_focused_workspace(before_pin)
        page.locator("#history-plot circle").last.click()
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        page.wait_for_timeout(300)
        page.locator("#sample-evidence > summary").click()
        page.wait_for_timeout(500)
        wide = focus_geometry(page)
        assert_fills_focused_workspace(wide, wide=True)
        assert abs(wide["svgHeight"] - before_pin["svgHeight"]) <= 2
        assert wide["plotHeight"] == pytest.approx(before_pin["plotHeight"], abs=1)
        # On a narrow viewport the expanded inspector follows below the plot
        # without collapsing the plot or clipping either region.
        page.set_viewport_size({"width": 768, "height": 1024})
        page.wait_for_timeout(650)
        narrow = focus_geometry(page)
        assert_fills_focused_workspace(narrow, wide=False)
        assert narrow["inspectorTop"] >= narrow["chartBottom"] - 1
        assert narrow["plotHeight"] > 150
        assert abs(narrow["svgBottom"] - narrow["chartBottom"]) <= 2
        assert narrow["panelOverflow"] <= 1
        page.locator("#sample-evidence > summary").click()
        page.wait_for_timeout(500)
        closed = focus_geometry(page)
        assert_fills_focused_workspace(closed, wide=False)
        assert closed["plotHeight"] > 150
        page.close()
        browser.close()


def test_focus_empty_and_unavailable_measurements_keep_full_geometry(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        select_group(page, "battery")
        select_field(page, "P")
        focus_button(page, "history").click()
        page.wait_for_timeout(650)
        assert_fills_focused_workspace(focus_geometry(page))
        # Reject the next asynchronous series request to exercise an
        # unavailable measurement state without changing backend behavior.
        page.route("**/history/series**", lambda route: route.fulfill(
            status=404, content_type="application/json",
            body=json.dumps({"error": "not found"})))
        page.locator("#history-fields button[data-field=I]").click()
        page.wait_for_timeout(700)
        metrics = focus_geometry(page)
        assert_fills_focused_workspace(metrics)
        assert_no_hidden_energy_reservation(metrics, True)
        assert metrics["circles"] == 0
        assert "No stored samples in selected time range" in page.locator(
            "#history-plot").text_content()
        page.close()
        browser.close()


def test_focus_empty_device_keeps_full_plot_and_no_fabricated_data(empty_focus_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(empty_focus_service["url"])
        page.locator("#device-select option").first.wait_for(state="attached",
                                                             timeout=20000)
        page.locator("#footer-cycle").get_by_text(
            "No acquisition history", exact=False).wait_for(timeout=15000)
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        metrics = focus_geometry(page)
        assert_fills_focused_workspace(metrics)
        assert metrics["circles"] == 0
        assert "No stored samples in selected time range" in page.locator(
            "#history-plot").text_content()
        # Switching to a non-power measurement keeps the same expanded plot.
        select_group(page, "battery")
        select_field(page, "I")
        switched = focus_geometry(page)
        assert_fills_focused_workspace(switched)
        assert_no_hidden_energy_reservation(switched, True)
        assert switched["circles"] == 0
        assert not errors, errors
        page.close()
        browser.close()


def test_focus_geometry_screenshots_P_I_U_SOC_TEMP(workspace_service):
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        open_viewer(page, workspace_service)
        select_group(page, "battery")
        select_field(page, "P")
        focus_button(page, "history").click()
        page.wait_for_timeout(700)
        dimensions = {}
        for field in ("P", "I", "U", "SOC", "TEMP"):
            if field != "P":
                select_field(page, field)
            metrics = focus_geometry(page)
            assert_fills_focused_workspace(metrics)
            assert metrics["activeFocus"] == "history"
            page.screenshot(path=str(out / f"focus-081-battery-{field}.png"))
            dimensions[field] = {
                "plot": [round(metrics["plotWidth"], 1),
                         round(metrics["plotHeight"], 1)],
                "svg": [round(metrics["svgWidth"], 1),
                        round(metrics["svgHeight"], 1)],
                "energy_hidden": metrics["energyHidden"],
            }
        (out / "focus-081-screenshot-dimensions.json").write_text(
            json.dumps(dimensions, indent=2) + "\n")
        page.close()
        browser.close()
