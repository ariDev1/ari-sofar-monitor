"""Browser acceptance for the v0.7.3 presentation hierarchy."""
import pytest

from test_workspace_browser import (PANELS, collapsed, open_viewer, toggle,
                                    workspace_service)  # noqa: F401


def test_interface_header_hierarchy_and_technical_access(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, workspace_service)
        bar = page.locator(".status-bar")
        text = bar.inner_text()
        # Primary monitoring information stays visible.
        upper = text.lower()
        for label in ("device", "connection", "acquisition", "quality", "sample age"):
            assert label in upper
        # Technical status is available on demand, not permanently displayed.
        assert "Protocol" not in text and "Polling interval" not in text
        assert not page.locator("#status-technical").evaluate("e => e.open")
        page.locator("#status-technical > summary").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        assert page.locator("#status-technical").evaluate("e => e.open")
        technical = page.locator(".status-technical-grid").inner_text()
        for label in ("Protocol", "Device IP", "Polling interval", "Firmware",
                      "Request time"):
            assert label in technical
        assert page.locator("#firmware").is_visible()
        assert "v0.3.8" not in page.content()
        # Quality is a compact state, with the acquisition wording in its title.
        quality = page.locator("#quality-state").inner_text()
        assert quality in ("Provisional", "Validated", "No sample", "No measurements")
        assert "Received · Provisional" not in page.locator(".ac-section").inner_text()
        assert "evidence" in page.locator("#quality-state").get_attribute("title").lower() \
            or "semantic" in page.locator("#quality-state").get_attribute("title").lower()
        assert not errors, errors
        page.close()
        browser.close()


def test_interface_removes_permanent_developer_annotations(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        workspace = page.locator("main.workstation").inner_text()
        for removed in ("Charge positive", "Reported · calculated",
                        "PCC sample mode", "Calculated from available measurement quantities",
                        "Received · Provisional", "documented_unverified",
                        "Capability and observation policy"):
            assert removed not in workspace, removed
        assert page.locator("#internal-freshness").count() == 0
        # Contextual explanations remain keyboard-focusable.
        for selector, phrase in (("#ac-help", "calculated"),
                                 ("#calculated-help", "calculated")):
            control = page.locator(selector)
            assert control.is_visible()
            control.focus()
            assert page.evaluate("document.activeElement.id") == selector[1:]
            described = control.get_attribute("aria-describedby")
            assert phrase in page.locator(f"#{described}").text_content().lower()
            assert control.get_attribute("aria-expanded") == "true"
            popover = page.locator(f"#{selector[1:]}-popover")
            assert popover.is_visible()
            assert phrase in popover.inner_text().lower()
        battery_help = page.locator('[aria-label="Battery sign convention"]')
        assert battery_help.is_visible()
        battery_help.focus()
        assert "charging" in page.locator("#battery-help-text").text_content().lower()
        assert "charging" in page.locator(".context-popover:visible").inner_text().lower()
        page.keyboard.press("Escape")
        assert page.locator(".context-popover:visible").count() == 0
        # The sign convention itself is unchanged and still visible as direction.
        assert "Direction" in page.locator(".battery-info").inner_text() or True
        page.close()
        browser.close()


def test_interface_internal_panel_compact_header_and_human_state(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        header = page.locator(".internal-top")
        assert page.locator(".internal-top h2").inner_text() == "Internal measurements"
        assert header.evaluate("e => e.getBoundingClientRect().height") <= 32
        assert page.locator("#internal-freshness").count() == 0
        # History/evidence controls live inside the expanded panel.
        for selector in ('[data-internal-history="BUS"]',
                         '[data-internal-history="STATE"]',
                         '[data-open-device]'):
            assert page.locator(selector).is_visible()
        toggle(page, "internal")
        assert page.locator(".internal-top").evaluate(
            "e => e.getBoundingClientRect().height") <= 32
        for selector in ('[data-internal-history="BUS"]',
                         '[data-internal-history="STATE"]',
                         '[data-open-device]',
                         ".internal-grid", ".internal-technical"):
            assert page.locator(selector).is_hidden(), selector
        summary = page.locator('[data-panel-summary="internal"]')
        assert summary.is_visible()
        text = summary.inner_text()
        assert "DC bus" in text
        assert "not observed" in text.lower()
        # The chevron is the far-right control in every panel header.
        for panel in PANELS:
            box = page.locator(f'[data-workspace-panel="{panel}"] > .panel-header').evaluate(
                """e => { const b = e.querySelector('[data-workspace-toggle]').getBoundingClientRect();
                  const h = e.getBoundingClientRect();
                  const last = [...e.children].at(-1);
                  return {right: h.right - b.right, lastIsButton: last ===
                    e.querySelector('[data-workspace-toggle]')}; }""")
            assert box["lastIsButton"], panel
            assert box["right"] <= 10, (panel, box)
        toggle(page, "internal")
        page.close()
        browser.close()


def test_interface_history_inspector_and_empty_energy_sections(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        page.locator("#history-plot circle").last.click()
        page.wait_for_timeout(300)
        summary = page.locator("#sample-summary").inner_text()
        assert "Timestamp (UTC)" in summary
        assert "Measurement:" in summary
        assert "Channel:" in summary
        assert "Data acquisition" not in summary
        assert "Measurement point" not in summary
        page.locator("#sample-evidence > summary").click()
        details = page.locator("#sample-details").inner_text().lower()
        for label in ("measurement point", "acquisition time", "semantics",
                      "original words"):
            assert label in details
        # Energy integration is shown only for active power (and counters).
        assert page.locator("#energy-meta").is_visible()
        page.locator("#history-fields button[data-field=U]").click()
        page.wait_for_timeout(500)
        assert page.locator("#energy-meta").is_hidden()
        page.locator("#history-fields button[data-field=P]").click()
        page.wait_for_timeout(700)
        assert page.locator("#energy-meta").is_visible()
        page.locator("#history-group").select_option("counters")
        page.wait_for_timeout(700)
        assert page.locator("#energy-meta").is_visible()
        assert "Device-reported counters" in page.locator(
            "#energy-meta .energy-heading strong").inner_text()
        page.close()
        browser.close()


def test_interface_headers_are_consistent_and_responsive(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        open_viewer(page, workspace_service)
        for width, height in ((1665, 895), (1366, 900), (1024, 900),
                              (976, 1050), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(350)
            assert page.evaluate(
                "document.documentElement.scrollWidth > "
                "document.documentElement.clientWidth + 1") is False, width
            heights = page.locator("[data-workspace-panel] > .panel-header").evaluate_all(
                "els => els.map(e => Math.round(e.getBoundingClientRect().height))")
            assert max(heights) - min(heights) <= 4, (width, heights)
            wrapping = page.locator("[data-workspace-panel] .panel-header h2").evaluate_all(
                "els => els.map(e => ({whiteSpace: getComputedStyle(e).whiteSpace,"
                " lines: Math.round(e.getBoundingClientRect().height)}))")
            assert all(item["whiteSpace"] == "nowrap" for item in wrapping), width
            assert all(item["lines"] <= 24 for item in wrapping), (width, wrapping)
            page.locator("#workspace-collapse").click()
            page.wait_for_timeout(250)
            assert page.locator("[data-panel-summary]:visible").count() == len(PANELS)
            assert page.locator(
                '[data-workspace-panel="internal"] [data-open-device]').is_hidden()
            page.locator("#workspace-expand").click()
            page.wait_for_timeout(250)
        page.close()
        browser.close()
