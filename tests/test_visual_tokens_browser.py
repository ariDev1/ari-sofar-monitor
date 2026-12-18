"""Browser acceptance for the Emonio-aligned design tokens and typography.

The expected values are the computed values measured from the local ARI Emonio
Viewer v0.4.31 reference (Instrument theme) at a 16 px root font.
"""
import pytest

from test_workspace_browser import PANELS, open_viewer, toggle, workspace_service  # noqa: F401

EXPECTED_VARS = {
    "--bg": "#05080a",
    "--surface": "#090e12",
    "--surface-2": "#0d1319",
    "--border": "#234034",
    "--border-strong": "#3f6b58",
    "--text": "#d9ffe6",
    "--muted": "#6b8a7a",
    "--accent": "#35e0ff",
    "--good": "#2bff88",
    "--warning": "#ffb000",
    "--danger": "#ff5348",
}


def _styles(page, selector, properties):
    return page.evaluate("""([selector, properties]) => {
      const element = document.querySelector(selector);
      if (!element) return null;
      const style = getComputedStyle(element);
      const out = {};
      for (const property of properties) out[property] = style[property];
      out._height = Math.round(element.getBoundingClientRect().height);
      return out;
    }""", [selector, properties])


def test_visual_tokens_are_the_shared_instrument_palette(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        variables = page.evaluate("""() => {
          const style = getComputedStyle(document.documentElement);
          const out = {};
          for (const name of ['--bg','--surface','--surface-2','--border',
            '--border-strong','--text','--muted','--accent','--good','--warning',
            '--danger','--mono','--sans']) out[name] = style.getPropertyValue(name).trim();
          return out;
        }""")
        for name, value in EXPECTED_VARS.items():
            assert variables[name] == value, (name, variables[name])
        assert "JetBrains Mono" in variables["--mono"]
        assert "ui-monospace" in variables["--mono"]
        assert variables["--sans"].startswith("Inter")
        # Panel geometry and borders match the reference.
        panel = _styles(page, ".ac-matrix", ["backgroundColor", "borderColor",
                                             "borderRadius", "borderTopWidth"])
        assert panel["backgroundColor"] == "rgb(9, 14, 18)"
        assert panel["borderColor"] == "rgb(35, 64, 52)"
        assert panel["borderRadius"] == "3px"
        assert panel["borderTopWidth"] == "1px"
        assert _styles(page, ".chart-wrap", ["backgroundColor"])["backgroundColor"] == \
            "rgb(6, 11, 14)"
        page.close()
        browser.close()


def test_visual_typography_matches_the_reference_scale(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        # Measurement values: 0.82rem, bold, mono, tabular.
        value = _styles(page, ".ac-table td strong", ["fontSize", "fontWeight",
                                                      "fontFamily", "fontVariantNumeric"])
        assert value["fontSize"] == "20px"
        assert value["fontWeight"] == "700"
        assert "mono" in value["fontFamily"]
        assert value["fontVariantNumeric"] == "tabular-nums"
        # Labels and units follow the same hierarchy.
        label = _styles(page, ".ac-table tbody th", ["fontSize", "letterSpacing", "color"])
        assert label["fontSize"] == "13px"
        assert label["letterSpacing"] == "0.26px"
        assert label["color"] == "rgb(107, 138, 122)"
        unit = _styles(page, ".ac-table td .unit", ["fontSize"])
        assert unit["fontSize"] == "13px"
        row = _styles(page, ".ac-table tbody tr", [])
        assert 32 <= row["_height"] <= 40
        cell = _styles(page, ".ac-table tbody td", ["borderBottomColor"])
        assert cell["borderBottomColor"] == "rgba(63, 107, 88, 0.35)"
        # Panel titles and headers are uniform and readable.
        title = _styles(page, ".ac-matrix h2", ["fontSize", "fontWeight"])
        assert title["fontSize"] == "17px" and title["fontWeight"] == "700"
        headers = page.locator("[data-workspace-panel] > .panel-header").evaluate_all(
            "els => els.map(e => ({height: Math.round(e.getBoundingClientRect().height),"
            " size: getComputedStyle(e.querySelector('h2')).fontSize}))")
        header_heights = [item["height"] for item in headers]
        assert max(header_heights) - min(header_heights) <= 4, headers
        assert all(item["size"] == "17px" for item in headers), headers
        # Application header hierarchy.
        assert _styles(page, ".identity strong", ["fontSize"])["fontSize"] == "18px"
        status_label = _styles(page, ".status-items > span", ["fontSize", "textTransform",
                                                              "letterSpacing"])
        assert status_label["fontSize"] == "12px"
        assert status_label["textTransform"] == "uppercase"
        assert status_label["letterSpacing"] == "0.48px"
        assert _styles(page, ".status-items strong", ["fontSize"])["fontSize"] == "14px"
        # DC, battery and internal primary values share the measurement scale.
        for selector in ("#pv-measurements .measurement-row strong",
                         "#battery-measurements .measurement-row strong",
                         "#internal-bus-value"):
            assert _styles(page, selector, ["fontSize"])["fontSize"] == "20px", selector
        # Numeric alignment.
        assert page.evaluate("""() => {
          const cells = [...document.querySelectorAll('.ac-table td')];
          return cells.length > 0 && cells.every(c => getComputedStyle(c).textAlign === 'right');
        }""")
        page.close()
        browser.close()


def test_visual_chart_and_control_styling(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        plot = _styles(page, "#history-plot", ["backgroundColor"])
        assert plot["_height"] >= 300
        chart_label = _styles(page, ".chart-label", ["fontSize", "fill"])
        assert chart_label["fontSize"] == "12px"
        assert chart_label["fill"] == "rgb(107, 138, 122)"
        grid = _styles(page, ".chart-grid", ["stroke"])
        assert grid["stroke"] == "rgb(20, 52, 42)"
        tick = _styles(page, "#pq-plot .plot-tick", ["fontSize", "fill"])
        assert tick["fontSize"] == "12px"
        assert tick["fill"] == "rgb(107, 138, 122)"
        quadrant_label = _styles(page, "#pq-plot .plot-quadrant", ["fontSize", "opacity"])
        assert quadrant_label["fontSize"] == "16px"
        assert quadrant_label["opacity"] == "0.42"
        control = _styles(page, "#history-group", ["fontSize", "minHeight"])
        assert control["fontSize"] == "14px"
        assert control["minHeight"] == "38px"
        button = _styles(page, "#history-pause", ["fontSize", "minHeight", "borderColor"])
        assert button["fontSize"] == "14px"
        assert button["minHeight"] == "38px"
        assert button["borderColor"] == "rgb(63, 107, 88)"
        # Technical evidence typography remains readable in drawers.
        page.locator('button[data-open="device"]').click()
        page.locator("[data-drawer=device] .current-cycle").wait_for(timeout=10000)
        page.locator("button[data-device-tab=raw]").click()
        table = _styles(page, "[data-device-panel=raw] .raw-table", ["fontSize"])
        assert table["fontSize"] == "13px"
        page.close()
        browser.close()


def test_visual_measurement_bars_are_preserved(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        # AC bars: one per measured cell, quantity-coloured and signed where required.
        ac_meters = page.locator("#ac-matrices .cell-meter").count()
        assert ac_meters > 12
        assert page.locator("[data-meter=signed]").count() > 0
        assert page.locator("[data-meter=unsigned]").count() > 0
        l1_colour = page.evaluate("""() => getComputedStyle(
          document.documentElement).getPropertyValue('--phase-l1').trim()""")
        assert l1_colour == "#35e0ff"
        # DC/battery bars keep their accepted geometry and signed behaviour.
        assert page.locator("#pv-measurements .cell-meter").count() == 7
        assert page.locator("#battery-measurements [data-channel=battery1_power]"
                            "[data-meter=signed]").count() == 1
        # Collapsing does not change the animated-bar markup or scaling.
        toggle(page, "ac-inverter")
        toggle(page, "ac-inverter")
        assert page.locator("#ac-matrices .cell-meter").count() == ac_meters
        page.close()
        browser.close()


def test_visual_layout_is_responsive_across_operator_viewports(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        for width, height in ((1665, 895), (1366, 900), (1024, 900),
                              (976, 1050), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(300)
            assert page.evaluate(
                "document.documentElement.scrollWidth > "
                "document.documentElement.clientWidth + 1") is False, width
            heights = page.locator("[data-workspace-panel] > .panel-header").evaluate_all(
                "els => els.map(e => Math.round(e.getBoundingClientRect().height))")
            assert max(heights) - min(heights) <= 4, (width, heights)
            page.locator("#workspace-collapse").click()
            page.wait_for_timeout(200)
            assert page.locator("[data-panel-summary]:visible").count() == len(PANELS)
            page.locator("#workspace-expand").click()
            page.wait_for_timeout(200)
        page.close()
        browser.close()
