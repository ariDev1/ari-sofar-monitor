"""Browser acceptance for the complete ARI Emonio Viewer v0.4.33 theme system and ARI Electrical Visualization Standard.

Synthetic isolated fixtures only; no physical device or operational service is
used. Assertions consume computed browser styles, not chart pixels.
"""
import pytest

from nav_helpers import open_drawer
from test_workspace_browser import open_viewer, workspace_service  # noqa: F401

STORAGE_KEY = "ari-sofar-viewer-theme"

REFERENCE_THEMES = {
    "dark": {
        "--bg": "#0c1014", "--surface": "#121820", "--surface-2": "#171f29",
        "--border": "#2b3745", "--border-strong": "#44566a",
        "--text": "#edf3f8", "--muted": "#92a2b2",
        "--accent": "#70d7ff", "--good": "#76e2a0", "--warning": "#ffd166",
        "--danger": "#ff7d7d", "--inset": "#0e141b",
        "--electrical-voltage": "#70d7ff",
        "--electrical-current": "#4fd1c5",
        "--electrical-active-forward": "#ff7d7d",
        "--electrical-active-reverse": "#76e2a0",
        "--electrical-active-zero": "#9aa9b8",
        "--electrical-reactive": "#ffd166",
        "--electrical-apparent": "#a7b4c1",
        "--electrical-pf": "#a7b4c1",
        "--electrical-frequency": "#a7b4c1",
        "--electrical-unavailable": "#6f7f8f",
        "--plot-grid": "#2a3744", "--plot-grid-minor": "#1a2a35",
        "--plot-axis": "#60758a", "--plot-zero": "#7b91a5",
        "--phase-a": "#70d7ff", "--phase-b": "#b7a6ff",
        "--phase-c": "#ff8bd1", "--phase-t": "#dce6ee",
        "--plot-p": "#ff7d7d",
        "--plot-q": "#ffd166",
        "--plot-angle": "#a7b4c1",
        "--accent-soft": "rgba(112, 215, 255, 0.08)",
        "--accent-soft-2": "rgba(80, 183, 219, 0.1)",
        "--danger-soft": "rgba(174, 70, 70, 0.08)",
        "--row-divider": "rgba(68, 86, 106, 0.28)",
        "--grid-gap": "rgba(43, 55, 69, 0.6)",
        "--legend-bg": "rgba(8, 16, 23, 0.9)",
        "--legend-border": "rgba(96, 117, 138, 0.55)",
        "--plot-frame": "rgba(113, 151, 180, 0.04)",
        "--density-cell-stroke": "rgba(237, 243, 248, 0.28)",
        "--trace-u-label": "#70d7ff",
        "--trace-i-label": "#4fd1c5",
        "--scope-ok-border": "#4cbf8a", "--scope-ok-text": "#79e5ad",
        "--scope-hold-border": "#b99a45", "--scope-hold-text": "#e2c361",
        "--scope-connect-border": "#4f9fcb",
        "--warn-tone-border": "#d6a950", "--warn-tone-text": "#edc778",
        "--warn-tone-bg": "rgba(214, 169, 80, 0.09)",
        "--drawer-shadow": "-8px 0 24px rgba(0, 0, 0, 0.35)",
        "--line": "#313845", "--panel": "#11151b",
        "--panel-raised": "#171c24", "--input": "#0d1117",
        "--ok": "#86d98b",
    },
    "light": {
        "--bg": "#e9edf1", "--surface": "#ffffff", "--surface-2": "#f1f5f8",
        "--border": "#c9d4de", "--border-strong": "#93a7b9",
        "--text": "#16202a", "--muted": "#4f6174",
        "--accent": "#0069a8", "--good": "#1c7a44", "--warning": "#8a5a00",
        "--danger": "#bc3030", "--inset": "#e6ebf0",
        "--electrical-voltage": "#0069a8",
        "--electrical-current": "#00776a",
        "--electrical-active-forward": "#bc3030",
        "--electrical-active-reverse": "#1c7a44",
        "--electrical-active-zero": "#4f6174",
        "--electrical-reactive": "#8a5a00",
        "--electrical-apparent": "#52616f",
        "--electrical-pf": "#52616f",
        "--electrical-frequency": "#52616f",
        "--electrical-unavailable": "#667480",
        "--plot-grid": "#c2ced8", "--plot-grid-minor": "#d3dce2",
        "--plot-axis": "#75889b", "--plot-zero": "#4c6072",
        "--phase-a": "#0069a8", "--phase-b": "#5b3fa3",
        "--phase-c": "#ad1f76", "--phase-t": "#536577",
        "--plot-p": "#bc3030",
        "--plot-q": "#8a5a00",
        "--plot-angle": "#52616f",
        "--accent-soft": "rgba(0, 105, 168, 0.1)",
        "--accent-soft-2": "rgba(0, 105, 168, 0.12)",
        "--danger-soft": "rgba(188, 48, 48, 0.08)",
        "--row-divider": "rgba(90, 112, 132, 0.4)",
        "--grid-gap": "rgba(140, 162, 180, 0.65)",
        "--legend-bg": "rgba(255, 255, 255, 0.93)",
        "--legend-border": "rgba(110, 132, 152, 0.6)",
        "--plot-frame": "rgba(60, 90, 110, 0.08)",
        "--density-cell-stroke": "rgba(22, 32, 42, 0.4)",
        "--trace-u-label": "#0069a8",
        "--trace-i-label": "#00776a",
        "--scope-ok-border": "#1c7a44", "--scope-ok-text": "#1c7a44",
        "--scope-hold-border": "#8f6600", "--scope-hold-text": "#7a5200",
        "--scope-connect-border": "#0069a8",
        "--warn-tone-border": "#a37c14", "--warn-tone-text": "#6f4c00",
        "--warn-tone-bg": "rgba(163, 124, 20, 0.12)",
        "--drawer-shadow": "-8px 0 24px rgba(40, 60, 80, 0.22)",
        "--line": "#c9d4de", "--panel": "#ffffff",
        "--panel-raised": "#f1f5f8", "--input": "#ffffff",
        "--ok": "#1c7a44",
    },
    "instrument": {
        "--bg": "#05080a", "--surface": "#090e12", "--surface-2": "#0d1319",
        "--border": "#234034", "--border-strong": "#3f6b58",
        "--text": "#d9ffe6", "--muted": "#6b8a7a",
        "--accent": "#35e0ff", "--good": "#2bff88", "--warning": "#ffb000",
        "--danger": "#ff5348", "--inset": "#060b0e",
        "--electrical-voltage": "#35e0ff",
        "--electrical-current": "#2ee6c4",
        "--electrical-active-forward": "#ff5348",
        "--electrical-active-reverse": "#2bff88",
        "--electrical-active-zero": "#8fb7a5",
        "--electrical-reactive": "#ffb000",
        "--electrical-apparent": "#a6cdbc",
        "--electrical-pf": "#a6cdbc",
        "--electrical-frequency": "#a6cdbc",
        "--electrical-unavailable": "#5c7c6c",
        "--plot-grid": "#14342a", "--plot-grid-minor": "#0d241d",
        "--plot-axis": "#2e6b57", "--plot-zero": "#4da37f",
        "--phase-a": "#35e0ff", "--phase-b": "#c792ff",
        "--phase-c": "#ff7ad9", "--phase-t": "#d9ffe6",
        "--plot-p": "#ff5348",
        "--plot-q": "#ffb000",
        "--plot-angle": "#a6cdbc",
        "--accent-soft": "rgba(53, 224, 255, 0.1)",
        "--accent-soft-2": "rgba(53, 224, 255, 0.14)",
        "--danger-soft": "rgba(255, 83, 72, 0.1)",
        "--row-divider": "rgba(63, 107, 88, 0.35)",
        "--grid-gap": "rgba(46, 90, 72, 0.6)",
        "--legend-bg": "rgba(4, 8, 7, 0.92)",
        "--legend-border": "rgba(63, 107, 88, 0.6)",
        "--plot-frame": "rgba(43, 255, 136, 0.06)",
        "--density-cell-stroke": "rgba(217, 255, 230, 0.3)",
        "--trace-u-label": "#35e0ff",
        "--trace-i-label": "#2ee6c4",
        "--scope-ok-border": "#2bff88", "--scope-ok-text": "#2bff88",
        "--scope-hold-border": "#ffb000", "--scope-hold-text": "#ffb000",
        "--scope-connect-border": "#35e0ff",
        "--warn-tone-border": "#b98a1e", "--warn-tone-text": "#ffb000",
        "--warn-tone-bg": "rgba(255, 176, 0, 0.1)",
        "--drawer-shadow": "-8px 0 24px rgba(0, 0, 0, 0.6)",
        "--line": "#234034", "--panel": "#090e12",
        "--panel-raised": "#0d1319", "--input": "#060b0e",
        "--ok": "#2bff88",
    },
}

SOFAR_AUTHORITIES = {
    "dark": {
        "--phase-l1": "#70d7ff", "--phase-l2": "#b7a6ff",
        "--phase-l3": "#ff8bd1", "--phase-total": "#dce6ee",
        "--quantity-voltage": "#70d7ff", "--quantity-current": "#4fd1c5",
        "--quantity-reactive": "#ffd166", "--quantity-apparent": "#a7b4c1",
        "--quantity-nonactive": "#a7b4c1", "--quantity-pf": "#a7b4c1",
        "--quantity-frequency": "#a7b4c1", "--quantity-soc": "#42b8a0",
        "--quantity-zero": "#9aa9b8",
        "--power-positive": "#ff7d7d", "--power-negative": "#76e2a0",
    },
    "light": {
        "--phase-l1": "#0069a8", "--phase-l2": "#5b3fa3",
        "--phase-l3": "#ad1f76", "--phase-total": "#536577",
        "--quantity-voltage": "#0069a8", "--quantity-current": "#00776a",
        "--quantity-reactive": "#8a5a00", "--quantity-apparent": "#52616f",
        "--quantity-nonactive": "#52616f", "--quantity-pf": "#52616f",
        "--quantity-frequency": "#52616f", "--quantity-soc": "#1c7a44",
        "--quantity-zero": "#4f6174",
        "--power-positive": "#bc3030", "--power-negative": "#1c7a44",
    },
    "instrument": {
        "--phase-l1": "#35e0ff", "--phase-l2": "#c792ff",
        "--phase-l3": "#ff7ad9", "--phase-total": "#d9ffe6",
        "--quantity-voltage": "#35e0ff", "--quantity-current": "#2ee6c4",
        "--quantity-reactive": "#ffb000", "--quantity-apparent": "#a6cdbc",
        "--quantity-nonactive": "#a6cdbc", "--quantity-pf": "#a6cdbc",
        "--quantity-frequency": "#a6cdbc", "--quantity-soc": "#42b8a0",
        "--quantity-zero": "#8fb7a5",
        "--power-positive": "#ff5348", "--power-negative": "#2bff88",
    },
}


def _root_vars(page, names):
    return page.evaluate("""names => {
      const style = getComputedStyle(document.documentElement);
      return Object.fromEntries(names.map(name =>
        [name, style.getPropertyValue(name).trim()]));
    }""", list(names))


def _expect_rgb(hex_value):
    value = hex_value.lstrip("#")
    return "rgb(%d, %d, %d)" % (
        int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def test_reference_themes_match_emonio_viewer_v0433_standard_tokens(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        for theme in ("dark", "light", "instrument"):
            page = browser.new_page(viewport={"width": 1665, "height": 895})
            open_viewer(page, workspace_service, theme=theme)
            assert page.evaluate("document.documentElement.dataset.theme") == theme
            assert page.evaluate("() => getComputedStyle(document.documentElement).colorScheme") == \
                ("light" if theme == "light" else "dark")
            variables = _root_vars(page, REFERENCE_THEMES[theme])
            for name, expected in REFERENCE_THEMES[theme].items():
                assert variables[name] == expected, (theme, name, variables[name])
            soffar = _root_vars(page, SOFAR_AUTHORITIES[theme])
            for name, expected in SOFAR_AUTHORITIES[theme].items():
                assert soffar[name] == expected, (theme, name, soffar[name])
            shared = _root_vars(page, ["--mono", "--sans"])
            assert "JetBrains Mono" in shared["--mono"]
            assert "ui-monospace" in shared["--mono"]
            assert shared["--sans"].startswith("Inter")
            page.close()
        browser.close()


def test_theme_default_fallback_toggle_cycle_and_persistence(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1665, "height": 895})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        # Fresh storage falls back to the reference default Dark theme.
        open_viewer(page, workspace_service, theme=None)
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert page.evaluate(f"localStorage.getItem('{STORAGE_KEY}')") == "dark"
        toggle = page.locator("#theme-toggle")
        assert toggle.is_visible()
        assert toggle.locator("svg circle").count() == 1
        assert toggle.locator("svg path").count() == 1
        assert toggle.get_attribute("aria-label") == "Theme: DARK. Switch to LIGHT"
        assert toggle.get_attribute("title") == "Theme: DARK · Next: LIGHT"
        # Same cycle and accessible labels as Emonio: Dark -> Light -> Instrument.
        toggle.click()
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        assert page.evaluate(f"localStorage.getItem('{STORAGE_KEY}')") == "light"
        assert toggle.get_attribute("aria-label") == "Theme: LIGHT. Switch to INSTRUMENT"
        assert toggle.get_attribute("title") == "Theme: LIGHT · Next: INSTRUMENT"
        toggle.click()
        assert page.evaluate("document.documentElement.dataset.theme") == "instrument"
        assert toggle.get_attribute("aria-label") == "Theme: INSTRUMENT. Switch to DARK"
        assert toggle.get_attribute("title") == "Theme: INSTRUMENT · Next: DARK"
        toggle.click()
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        # Restore the selected theme across a reload without losing monitoring.
        toggle.click()
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        page.reload()
        page.locator("#history-plot circle").first.wait_for(timeout=15000)
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        assert page.locator("#theme-toggle").get_attribute("aria-label") == \
            "Theme: LIGHT. Switch to INSTRUMENT"
        # Corrupt/unknown stored values fall back to Dark without an error.
        page.evaluate(f"localStorage.setItem('{STORAGE_KEY}', 'not-a-theme')")
        page.reload()
        page.locator("#history-plot circle").first.wait_for(timeout=15000)
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert not errors, errors
        page.close()
        context.close()
        browser.close()


def test_theme_changes_update_every_so_far_component_immediately(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, workspace_service, theme=None)
        page.evaluate("""async id => {
          const measurements = await import('/static/js/measurements.js');
          const snapshot = await (await fetch(`/api/v1/devices/${id}/latest`)).json();
          measurements.renderMeasurements(snapshot, {id}, {fresh: true});
        }""", workspace_service["first"].id)
        page.locator("#show-l1").check()
        page.wait_for_timeout(250)
        # Open one drawer to include drawer/dialog surfaces in the theme check.
        open_drawer(page, "raw")
        page.locator("#raw-body table").first.wait_for(timeout=10000)
        for theme in ("dark", "light", "instrument"):
            while page.evaluate("document.documentElement.dataset.theme") != theme:
                page.evaluate("document.getElementById('theme-toggle').click()")
            expected = {**REFERENCE_THEMES[theme], **SOFAR_AUTHORITIES[theme]}
            url = page.url
            before_cycles = page.locator("#footer-cycle").inner_text()
            styles = page.evaluate("""() => {
              const style = selector => getComputedStyle(
                document.querySelector(selector));
              const fill = selector => document.querySelector(selector)
                ?.getAttribute('fill');
              const stroke = selector => {
                const node = document.querySelector(selector);
                return node ? (node.getAttribute('stroke') ||
                  getComputedStyle(node).stroke) : null;
              };
              return {
                body: style('body').backgroundColor,
                status: style('.status-bar').backgroundColor,
                footer: style('.footer').backgroundColor,
                panel: style('.ac-matrix').backgroundColor,
                header: style('.ac-matrix > header').backgroundColor,
                dc: style('.dc-panel').backgroundColor,
                science: style('.science-panel').backgroundColor,
                chart: style('.chart-wrap').backgroundColor,
                text: style('.identity strong').color,
                muted: style('.ac-table tbody th').color,
                button: style('#history-pause').backgroundColor,
                themeButton: style('#theme-toggle').backgroundColor,
                themeIcon: style('#theme-toggle').color,
                drawer: style('.drawer:not([hidden])').backgroundColor,
                rawCell: style('#raw-body table td:nth-child(2)').color,
                l1Header: style('.ac-table thead th[data-phase=l1]').color,
                l2Header: style('.ac-table thead th[data-phase=l2]').color,
                l3Header: style('.ac-table thead th[data-phase=l3]').color,
                totalHeader: style('.ac-table thead th[data-phase=total]').color,
                voltageBar: style(
                  '.measurement-row[data-quantity=voltage] .meter-level.pos'
                ).backgroundColor,
                currentBar: style(
                  '.ac-table td[data-quantity=current] .meter-level.pos'
                ).backgroundColor,
                positivePower: style(
                  'td[data-quantity=active][data-sign=positive] strong'
                ).color,
                chartGrid: stroke('.chart-grid'),
                chartLabel: style('.chart-label').fill,
                historyL1: fill(
                  '#history-plot circle[data-series=inverter_active_power_l1]'
                ),
                quadrantL1: fill('#pq-plot .vector-endpoint'),
                quadrantVector: stroke('#pq-plot line.vector'),
                plotGrid: stroke('#pq-plot .plot-grid'),
                plotTick: style('#pq-plot .plot-tick').fill,
                socFill: style('.soc-fill').backgroundColor,
              };
            }""")
            assert page.url == url
            assert page.locator("#footer-cycle").inner_text() == before_cycles
            assert styles["body"] == _expect_rgb(expected["--bg"])
            assert styles["status"] == _expect_rgb(expected["--surface"])
            assert styles["footer"] == _expect_rgb(expected["--surface"])
            assert styles["panel"] == _expect_rgb(expected["--surface"])
            assert styles["header"] == _expect_rgb(expected["--surface-2"])
            assert styles["dc"] == _expect_rgb(expected["--surface"])
            assert styles["science"] == _expect_rgb(expected["--surface"])
            assert styles["chart"] == _expect_rgb(expected["--inset"])
            assert styles["text"] == _expect_rgb(expected["--text"])
            assert styles["muted"] == _expect_rgb(expected["--muted"])
            assert styles["button"] == _expect_rgb(expected["--inset"])
            assert styles["themeButton"] == _expect_rgb(expected["--inset"])
            assert styles["themeIcon"] == _expect_rgb(expected["--accent"])
            assert styles["drawer"] == _expect_rgb(expected["--surface"])
            assert styles["rawCell"] == _expect_rgb(expected["--accent"])
            assert styles["l1Header"] == _expect_rgb(expected["--phase-l1"])
            assert styles["l2Header"] == _expect_rgb(expected["--phase-l2"])
            assert styles["l3Header"] == _expect_rgb(expected["--phase-l3"])
            assert styles["totalHeader"] == _expect_rgb(expected["--phase-total"])
            assert styles["voltageBar"] == _expect_rgb(expected["--quantity-voltage"])
            assert styles["currentBar"] == _expect_rgb(expected["--quantity-current"])
            assert styles["positivePower"] == _expect_rgb(expected["--power-positive"])
            assert styles["chartGrid"] == _expect_rgb(expected["--plot-grid"])
            assert styles["chartLabel"] == _expect_rgb(expected["--muted"])
            assert styles["historyL1"] == expected["--phase-l1"]
            assert styles["quadrantL1"] == expected["--phase-l1"]
            assert styles["quadrantVector"] == expected["--phase-l1"]
            assert styles["plotGrid"] == _expect_rgb(expected["--plot-grid"])
            assert styles["plotTick"] == _expect_rgb(expected["--muted"])
            assert styles["socFill"] == _expect_rgb(expected["--quantity-soc"])
        assert not errors, errors
        page.close()
        browser.close()


def test_theme_init_runs_before_styles_without_inline_script(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1665, "height": 895})
        page = context.new_page()
        page.goto(workspace_service["url"])
        html = page.content()
        head = html.split("</head>", 1)[0]
        assert 'src="/static/js/theme-init.js' in head
        assert head.index('src="/static/js/theme-init.js') < \
            head.index('href="/static/css/base.css')
        assert "<script>" not in head and "<script type=\"module\">" not in head
        # Even with the application module blocked, the stored theme is applied
        # by the synchronous head script before stylesheets paint.
        page.close()
        page = context.new_page()
        page.route("**/static/js/app.js", lambda route: route.abort())
        page.add_init_script(
            f"try{{localStorage.setItem('{STORAGE_KEY}', 'light')}}catch(e){{}}")
        page.goto(workspace_service["url"], wait_until="domcontentloaded")
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        assert page.evaluate("() => getComputedStyle(document.body).backgroundColor") == \
            "rgb(233, 237, 241)"
        page.close()
        context.close()
        browser.close()


def test_theme_palettes_provide_readable_contrast_and_responsive_layout(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, workspace_service, theme=None)
        for theme in ("dark", "light", "instrument"):
            while page.evaluate("document.documentElement.dataset.theme") != theme:
                page.locator("#theme-toggle").click()
            ratios = page.evaluate("""() => {
              const style = getComputedStyle(document.documentElement);
              const token = name => style.getPropertyValue(name).trim();
              const rgb = value => {
                const canvas = document.createElement('canvas');
                canvas.width = canvas.height = 1;
                const context = canvas.getContext('2d');
                context.fillStyle = value;
                context.fillRect(0, 0, 1, 1);
                const data = context.getImageData(0, 0, 1, 1).data;
                return [data[0], data[1], data[2]];
              };
              const luminance = color => {
                const [r, g, b] = rgb(color).map(v => {
                  const c = v / 255;
                  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
              };
              const ratio = (a, b) => {
                const la = luminance(a), lb = luminance(b);
                return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
              };
              const surfaces = ['--bg', '--surface', '--surface-2', '--inset'];
              const text = {};
              for (const fg of ['--text', '--muted', '--accent', '--warning',
                '--good', '--danger', '--phase-l1', '--phase-l2', '--phase-l3',
                '--phase-total', '--quantity-voltage', '--quantity-current',
                '--quantity-reactive', '--quantity-apparent',
                '--quantity-nonactive', '--quantity-pf', '--quantity-frequency',
                '--quantity-soc', '--power-positive', '--power-negative']) {
                text[fg] = Math.min(...surfaces.map(bg => ratio(token(fg), token(bg))));
              }
              return text;
            }""")
            for token, ratio in ratios.items():
                threshold = 4.5 if token in ("--text", "--muted", "--accent") \
                    else 4.4 if token in ("--warning", "--good", "--danger") else 3.0
                assert ratio >= threshold, (theme, token, round(ratio, 2))
            for width, height in ((1665, 895), (1366, 900), (1024, 900),
                                  (768, 1024)):
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(200)
                assert page.evaluate(
                    "document.documentElement.scrollWidth > "
                    "document.documentElement.clientWidth + 1") is False, (
                        theme, width)
        assert not errors, errors
        page.close()
        browser.close()
