"""Focused browser regression for content-driven Measurement history grid rows.

Synthetic fixture only. Verifies hidden optional sections (such as the energy
summary for non-power measurements) never leave an empty trailing grid row,
while preserving chart geometry, spacing, panels, responsive layout, focus
mode, compact console mode and themes.
"""
import pytest

from test_workspace_browser import open_viewer, workspace_service  # noqa: F401


WIDTHS = (420, 760, 960, 1440, 1920)
GROUPS = ("ac", "pv", "battery", "load", "internal", "bms",
          "diag_internal", "diag_system", "counters")


def history_grid(page):
    return page.evaluate("""() => {
      const panel = document.querySelector('.history-panel');
      const style = getComputedStyle(panel);
      const panelRect = panel.getBoundingClientRect();
      const px = value => parseFloat(value) || 0;
      const children = [...panel.children].map(node => {
        const nodeStyle = getComputedStyle(node);
        const rect = node.getBoundingClientRect();
        return {
          id: node.id || String(node.className),
          display: nodeStyle.display,
          hidden: node.hidden,
          top: rect.top, bottom: rect.bottom,
          width: rect.width, height: rect.height,
        };
      });
      const visible = children.filter(child =>
        child.display !== 'none' && child.height > 0);
      const contentBottom = panelRect.bottom - px(style.borderBottomWidth) -
        px(style.paddingBottom);
      const usedBottom = Math.max(...visible.map(child => child.bottom));
      const gaps = [];
      for (let index = 1; index < visible.length; index += 1)
        gaps.push(visible[index].top - visible[index - 1].bottom);
      const workspace = document.querySelector('.history-workspace').getBoundingClientRect();
      const chart = document.querySelector('.chart-wrap').getBoundingClientRect();
      const svg = document.querySelector('#history-plot').getBoundingClientRect();
      const inspector = document.querySelector('.sample-inspector').getBoundingClientRect();
      const energy = document.querySelector('#energy-meta');
      const energyRect = energy.getBoundingClientRect();
      const baseline = document.querySelector('#baseline-strip');
      const log = document.querySelector('#system-log-panel');
      const logRect = log.getBoundingClientRect();
      const rows = style.gridTemplateRows;
      return {
        display: style.display,
        rowGap: px(style.rowGap),
        trackSizes: rows === 'none' ? [] : rows.split(/\\s+/).filter(Boolean),
        panel: {top: panelRect.top, bottom: panelRect.bottom,
          height: panelRect.height},
        contentBottom, trailingEmpty: Math.max(0, contentBottom - usedBottom),
        children, visible, gaps,
        workspace: {top: workspace.top, bottom: workspace.bottom,
          width: workspace.width, height: workspace.height},
        chart: {top: chart.top, bottom: chart.bottom, width: chart.width,
          height: chart.height},
        svg: {top: svg.top, bottom: svg.bottom, width: svg.width,
          height: svg.height},
        inspector: {top: inspector.top, bottom: inspector.bottom,
          width: inspector.width, height: inspector.height},
        energyHidden: energy.hidden,
        energyDisplay: getComputedStyle(energy).display,
        energyHeight: energyRect.height,
        energyTable: Boolean(energy.querySelector('.energy-table')),
        baselineOpen: baseline.open,
        baselineHeight: baseline.getBoundingClientRect().height,
        systemLogHidden: log.hidden,
        systemLogDisplay: getComputedStyle(log).display,
        systemLogCollapsed: log.dataset.collapsed,
        systemLogFull: log.dataset.full,
        systemLog: {top: logRect.top, bottom: logRect.bottom,
          height: log.hidden ? 0 : logRect.height},
        focusPanel: document.querySelector('.workstation').dataset.focusPanel || null,
        horizontalOverflow: document.documentElement.scrollWidth >
          document.documentElement.clientWidth + 1,
      };
    }""")


def assert_no_empty_trailing_grid_rows(metrics):
    assert metrics["display"] == "grid", metrics
    visible = metrics["visible"]
    assert visible, metrics
    assert "history-workspace" in visible[-1]["id"], metrics
    # No empty trailing track or row gap below the last visible grid item.
    assert metrics["trailingEmpty"] <= 1.5, metrics
    # Every visible row remains separated by the normal panel row gap.
    assert metrics["rowGap"] == pytest.approx(5, abs=0.5), metrics
    assert all(gap == pytest.approx(metrics["rowGap"], abs=1.5)
               for gap in metrics["gaps"]), metrics
    # Computed tracks contain no unused trailing row beyond visible children.
    if metrics["trackSizes"]:
        assert len(metrics["trackSizes"]) == len(visible), metrics
    # The chart workspace keeps its existing 340 px minimum and 310 px plot.
    assert metrics["workspace"]["height"] >= 339.5, metrics
    assert metrics["svg"]["height"] == pytest.approx(310, abs=1), metrics


def select_field(page, field, wait=80):
    button = page.locator(f"#history-fields button[data-field={field}]")
    assert button.is_enabled(), field
    button.click()
    page.wait_for_timeout(wait)


def test_history_panel_grid_rows_across_types_widths_and_states(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 960, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, workspace_service)
        select_field(page, "I", wait=350)
        assert_no_empty_trailing_grid_rows(history_grid(page))
        ie = history_grid(page)
        assert ie["energyHidden"] is True and ie["energyDisplay"] == "none"
        assert ie["energyHeight"] == 0
        assert ie["svg"]["height"] == pytest.approx(310, abs=1)
        assert ie["inspector"]["height"] > 0

        # All measurement groups and available fields, including P, Q, I, U,
        # PF, S and frequency; the energy table is present exactly when the
        # existing measurement-kind rules make it applicable.
        for group in GROUPS:
            page.locator("#history-group").select_option(group)
            page.wait_for_timeout(250)
            fields = page.locator("#history-fields button").evaluate_all(
                "nodes => nodes.filter(n => !n.disabled).map(n => n.dataset.field)")
            if not fields:
                continue
            for field in fields:
                select_field(page, field)
                metrics = history_grid(page)
                assert_no_empty_trailing_grid_rows(metrics)
                assert metrics["svg"]["width"] > 0, (group, field, metrics)
                assert metrics["inspector"]["height"] > 0, (group, field, metrics)
                expected_visible = group == "counters" or (
                    group in ("ac", "pv", "battery") and field == "P")
                assert metrics["energyHidden"] is (not expected_visible), \
                    (group, field, metrics)
                if expected_visible:
                    assert metrics["energyDisplay"] != "none", (group, field)
                    assert metrics["energyHeight"] > 0, (group, field)
                else:
                    assert metrics["energyDisplay"] == "none", (group, field)
                    assert metrics["energyHeight"] == 0, (group, field)
                if ((group == "counters" and
                     field in ("PV_TODAY", "PV_TOTAL")) or
                        (group in ("ac", "pv", "battery") and
                         field == "P")):
                    page.wait_for_selector("#energy-meta .energy-table",
                                           timeout=5000)
                    metrics = history_grid(page)
                    assert metrics["energyTable"] is True, (group, field)
                    assert_no_empty_trailing_grid_rows(metrics)

        # Baseline comparison expanded and collapsed keeps content-driven rows.
        page.locator("#history-group").select_option("ac")
        page.wait_for_timeout(250)
        select_field(page, "I", wait=250)
        collapsed = history_grid(page)
        assert collapsed["baselineOpen"] is False
        page.locator("#baseline-strip > summary").click()
        page.wait_for_timeout(250)
        expanded = history_grid(page)
        assert expanded["baselineOpen"] is True
        assert expanded["baselineHeight"] > collapsed["baselineHeight"] + 5
        assert_no_empty_trailing_grid_rows(expanded)
        page.locator("#baseline-strip > summary").click()
        page.wait_for_timeout(250)
        assert history_grid(page)["baselineOpen"] is False
        assert_no_empty_trailing_grid_rows(history_grid(page))

        # Widths: original and responsive stacked inspector geometry.
        for width in WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(350)
            metrics = history_grid(page)
            assert_no_empty_trailing_grid_rows(metrics)
            assert not metrics["horizontalOverflow"], width
            assert metrics["svg"]["width"] > 0, width
            assert metrics["inspector"]["width"] > 0, width
            if width <= 760:
                assert metrics["inspector"]["top"] >= \
                    metrics["chart"]["bottom"] - 1, (width, metrics)
            else:
                assert metrics["inspector"]["top"] <= \
                    metrics["chart"]["top"] + 1, (width, metrics)

        # System Log open, resized, collapsed, closed and reopened preserves
        # history grid geometry and the normal 6 px workspace panel gap.
        page.set_viewport_size({"width": 960, "height": 900})
        page.wait_for_timeout(300)
        assert history_grid(page)["systemLogHidden"] is True
        page.locator("#system-log-open").click()
        page.locator("#system-log-panel").wait_for(state="visible", timeout=5000)
        page.wait_for_timeout(300)
        opened = history_grid(page)
        assert_no_empty_trailing_grid_rows(opened)
        assert opened["systemLog"]["height"] > 100
        assert opened["systemLog"]["top"] - opened["panel"]["bottom"] == \
            pytest.approx(6, abs=1)
        height_before = opened["systemLog"]["height"]
        page.locator("#system-log-resize").focus()
        page.keyboard.press("ArrowUp")
        page.wait_for_timeout(250)
        resized = history_grid(page)
        assert_no_empty_trailing_grid_rows(resized)
        assert resized["systemLog"]["height"] > height_before + 5
        page.locator("#system-log-collapse").click()
        page.wait_for_timeout(250)
        collapsed_log = history_grid(page)
        assert collapsed_log["systemLogCollapsed"] == "true"
        assert collapsed_log["systemLog"]["height"] < height_before
        assert_no_empty_trailing_grid_rows(collapsed_log)
        page.locator("#system-log-collapse").click()
        page.wait_for_timeout(250)
        assert history_grid(page)["systemLogCollapsed"] == "false"
        assert_no_empty_trailing_grid_rows(history_grid(page))
        page.locator("#system-log-close").click()
        page.wait_for_timeout(200)
        closed = history_grid(page)
        assert closed["systemLogHidden"] is True
        assert_no_empty_trailing_grid_rows(closed)
        page.locator("#system-log-open").click()
        page.locator("#system-log-panel").wait_for(state="visible", timeout=5000)
        page.wait_for_timeout(250)
        reopened = history_grid(page)
        assert_no_empty_trailing_grid_rows(reopened)

        # Original and compact console layouts preserve the history grid.
        page.locator("#compact-console").click()
        page.wait_for_timeout(250)
        assert page.evaluate(
            "document.body.classList.contains('compact-console')") is True
        compact = history_grid(page)
        assert_no_empty_trailing_grid_rows(compact)
        page.locator("#compact-console").click()
        page.wait_for_timeout(250)
        assert page.evaluate(
            "document.body.classList.contains('compact-console')") is False
        original = history_grid(page)
        assert_no_empty_trailing_grid_rows(original)
        assert compact["workspace"]["height"] == pytest.approx(
            original["workspace"]["height"], abs=1)

        # All themes preserve the same content-driven geometry.
        baseline_workspace = original["workspace"]["height"]
        for theme in ("dark", "light", "instrument"):
            while page.evaluate(
                    "document.documentElement.dataset.theme") != theme:
                page.locator("#theme-toggle").click()
                page.wait_for_timeout(80)
            page.wait_for_timeout(200)
            themed = history_grid(page)
            assert_no_empty_trailing_grid_rows(themed)
            assert themed["workspace"]["height"] == pytest.approx(
                baseline_workspace, abs=1)
            assert themed["energyHidden"] is True
            assert themed["svg"]["height"] == pytest.approx(310, abs=1)

        # Focus mode keeps its flex geometry for hidden and visible energy.
        page.locator("#system-log-close").click()
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(500)
        focused = page.evaluate("""() => {
          const panel = document.querySelector('.history-panel');
          const style = getComputedStyle(panel);
          const workspace = document.querySelector('.history-workspace')
            .getBoundingClientRect();
          const svg = document.querySelector('#history-plot').getBoundingClientRect();
          const inspector = document.querySelector('.sample-inspector')
            .getBoundingClientRect();
          return {
            focusPanel: document.querySelector('.workstation').dataset.focusPanel || null,
            display: style.display,
            panelOverflow: panel.scrollHeight - panel.clientHeight,
            workspaceHeight: workspace.height, workspaceBottom: workspace.bottom,
            svgHeight: svg.height, svgWidth: svg.width, svgBottom: svg.bottom,
            inspectorHeight: inspector.height,
            horizontalOverflow: document.documentElement.scrollWidth >
              document.documentElement.clientWidth + 1,
          };
        }""")
        assert focused["focusPanel"] == "history"
        assert focused["display"] == "flex"
        assert focused["panelOverflow"] <= 1, focused
        assert not focused["horizontalOverflow"], focused
        assert focused["svgWidth"] > 100 and focused["svgHeight"] > 200, focused
        assert focused["inspectorHeight"] > 100, focused
        assert abs(focused["svgBottom"] - focused["workspaceBottom"]) <= 2, focused
        assert focused["workspaceHeight"] > original["workspace"]["height"], focused
        page.locator("[data-focus-toggle=history]").click()
        page.wait_for_timeout(500)
        restored = history_grid(page)
        assert restored["focusPanel"] is None
        assert_no_empty_trailing_grid_rows(restored)
        assert restored["svg"]["height"] == pytest.approx(310, abs=1)
        assert not errors, errors
        page.close()
        browser.close()
