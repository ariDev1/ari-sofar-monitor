"""v0.9.1 UI/browser acceptance on isolated synthetic services only."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from nav_helpers import open_drawer
from test_acquisition_browser import acquisition_service, wait_for
from test_internal_browser import internal_service
from test_workspace_browser import open_viewer, workspace_service
from test_chint_browser import chint_service


def _collect_errors(page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text)
            if message.type == "error" else None)
    return errors


def test_raw_internal_filter_and_device_switch_stale_loading(internal_service):
    url, device_id, _database = internal_service
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1600, "height": 950})
        context.add_init_script("""
          const originalFetch = window.fetch.bind(window);
          window.fetch = (...args) => {
            const target = String(args[0]);
            if (target.includes('/raw?')) {
              return new Promise(resolve => setTimeout(
                () => resolve(originalFetch(...args)), 350));
            }
            return originalFetch(...args);
          };
        """)
        page = context.new_page()
        errors = _collect_errors(page)
        raw_statuses = []
        page.on("response", lambda response: raw_statuses.append(response.status)
                if "/raw?" in response.url else None)
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=10000)
        open_drawer(page, "raw")
        page.locator("#raw-body").get_by_text("Loading stored raw blocks").wait_for()
        page.locator("#raw-body table").first.wait_for(timeout=10000)
        assert page.locator("#copy-raw").is_enabled()
        page.locator("#raw-block").select_option("internal")
        page.locator("#raw-body").get_by_text("INTERNAL_MASK", exact=False).wait_for(
            timeout=10000)
        body = page.locator("#raw-body").inner_text()
        assert "DC_BUS_VOLTAGE" in body and "STATE" in body
        assert "Unknown block" not in body and "Data request failed" not in body
        assert raw_statuses and all(status == 200 for status in raw_statuses)
        page.locator("#raw-block").select_option("all")
        page.locator("#raw-body").get_by_text("AC", exact=False).first.wait_for(
            timeout=10000)
        # Close the drawer, switch device: the hidden raw cache and copy target
        # are invalidated and cannot show the previous device's evidence.
        page.locator("[data-drawer=raw] [data-close]").click()
        page.locator("#device-select").select_option("synthetic_other")
        page.locator("#footer-cycle").get_by_text("No acquisition history").wait_for(
            timeout=10000)
        assert page.locator("#copy-raw").is_disabled()
        hidden_text = page.locator("#raw-body").inner_text()
        assert "AC · block" not in hidden_text
        assert "No raw evidence loaded for selected device" in hidden_text
        open_drawer(page, "raw")
        page.locator("#raw-body").get_by_text("Loading stored raw blocks").wait_for()
        page.locator("#raw-body").get_by_text("No stored raw blocks").wait_for(
            timeout=10000)
        assert not errors, errors
        page.close()
        context.close()
        browser.close()


def test_worker_absent_no_acquisition_poll_and_one_diagnostics_request(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = _collect_errors(page)
        acquisition_requests = []
        diagnostic_requests = []
        page.on("request", lambda request: (
            acquisition_requests.append(request.url)
            if request.method == "GET" and request.url.endswith("/acquisition")
            else None))
        page.on("request", lambda request: diagnostic_requests.append(request.url)
                if request.url.endswith("/extended-diagnostics") else None)
        open_viewer(page, workspace_service)
        page.wait_for_timeout(1300)
        assert len(diagnostic_requests) == 1
        assert acquisition_requests == []
        assert page.locator("#acquisition-state").inner_text() == "Not running"
        toggle = page.locator("#acquisition-toggle")
        assert toggle.is_disabled()
        assert toggle.inner_text().strip() == "Worker not running"
        assert "No local acquisition worker is running" in toggle.get_attribute("title")
        # Switching device starts exactly one new availability request.
        page.locator("#device-select").select_option("inverter_second")
        page.locator("#footer-cycle").get_by_text("SECOND SYNTHETIC").wait_for(
            timeout=10000)
        page.wait_for_timeout(500)
        assert len(diagnostic_requests) == 2
        assert acquisition_requests == []
        # Status terminology distinguishes connection, worker state, semantics
        # and inverter operating state in titles/diagnostics copy.
        assert "distinct from inverter operating-state code" in page.locator(
            "#device-state").get_attribute("title")
        assert "not communication validity or freshness" in page.locator(
            "#quality-state").get_attribute("title")
        operating_title = page.locator(
            ".internal-label").nth(1).get_attribute("title").lower()
        assert "operating-state code" in operating_title
        assert "distinct from connection" in operating_title
        open_drawer(page, "diagnostics")
        page.locator("#diagnostics-body").get_by_text(
            "Requested acquisition", exact=False).wait_for(timeout=10000)
        diagnostics = page.locator("#diagnostics-body").inner_text().lower()
        assert "worker status" in diagnostics
        assert "requested acquisition" in diagnostics and "actual acquisition" in diagnostics
        assert not errors, errors
        page.close()
        browser.close()


def test_acquisition_and_chart_pause_controls_are_distinct(acquisition_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = _collect_errors(page)
        open_viewer(page, acquisition_service)
        first = acquisition_service["first"].id
        assert wait_for(page, lambda: acquisition_service["counts"].get(first, 0) > 0)
        assert page.locator("#acquisition-toggle").inner_text().strip() == "Pause acquisition"
        assert page.locator("#history-pause").inner_text().strip() == "Pause chart"
        assert "Pause chart" in page.locator("#history-pause").get_attribute("title")
        # Pause chart only: acquisition remains online and keeps reading.
        before = acquisition_service["counts"].get(first, 0)
        page.locator("#history-pause").click()
        assert page.locator("#history-pause").inner_text().strip() == "Resume chart"
        assert "Paused" in page.locator("#history-mode").inner_text()
        assert page.locator("#acquisition-state").inner_text() == "Online"
        page.wait_for_timeout(1200)
        assert acquisition_service["counts"].get(first, 0) > before
        # Select and pin a sample; resuming the chart preserves it.
        page.locator("#history-pause").click()
        page.locator("#history-plot circle").last.click()
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        selected_timestamp = page.evaluate(
            "async () => { const {state} = await import('/static/js/history.js');"
            " return state.selected?.response_received_at; }")
        assert selected_timestamp
        page.wait_for_function("""timestamp => document.getElementById(
            'sample-summary')?.textContent?.includes(timestamp)""",
            arg=selected_timestamp, timeout=5000)
        pinned = page.locator("#sample-summary").inner_text()
        assert selected_timestamp in pinned
        page.locator("#history-pause").click()
        page.locator("#history-pause").click()
        assert page.locator("#sample-summary").inner_text() == pinned
        assert page.locator("#inspector-state").get_by_text("Selected sample").count() == 1
        # Return to live has an effect only when paused, historical or pinned.
        assert page.locator("#history-live").is_enabled()
        page.locator("#history-live").click()
        assert page.locator("#history-live").is_disabled()
        live_state = page.evaluate(
            "async () => { const {state} = await import('/static/js/history.js');"
            " return {pinned: state.pinned, paused: state.paused, follow: state.follow}; }")
        assert live_state == {"pinned": False, "paused": False, "follow": True}
        # Pausing acquisition is the separate global control.
        page.locator("#acquisition-toggle").click()
        assert wait_for(page, lambda: page.locator(
            "#acquisition-toggle").inner_text().strip() == "Resume acquisition")
        assert page.locator("#acquisition-state").inner_text() == "Paused"
        assert "independent of Pause chart" in page.locator(
            "#acquisition-toggle").get_attribute("title")
        assert not errors, errors
        page.close()
        browser.close()


def test_copy_feedback_and_earlier_disabled_without_series(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = _collect_errors(page)
        open_viewer(page, workspace_service)
        assert page.locator("#history-live").is_disabled()
        assert page.locator("#copy-sample").is_disabled()
        assert page.locator("#history-older").is_enabled()
        page.locator("#history-plot circle").last.click()
        page.locator("#inspector-state").get_by_text("Selected sample").wait_for()
        assert page.locator("#copy-sample").is_enabled()
        page.evaluate("""() => {
          Object.defineProperty(navigator, 'clipboard', {
            configurable: true, value: {writeText: async () => { throw new Error('denied'); }},
          });
        }""")
        page.locator("#copy-sample").click()
        page.locator("#copy-sample-feedback").get_by_text(
            "Copy failed: denied", exact=False).wait_for()
        page.evaluate("""() => {
          window.__copied = null;
          Object.defineProperty(navigator, 'clipboard', {
            configurable: true, value: {writeText: async text => { window.__copied = text; }},
          });
        }""")
        page.locator("#copy-sample").click()
        page.locator("#copy-sample-feedback").get_by_text(
            "Sample provenance copied", exact=False).wait_for()
        assert "selected" in page.evaluate("window.__copied")
        # Raw drawer copy disabled until loaded, then reports clipboard failure.
        open_drawer(page, "raw")
        page.locator("#raw-body table").first.wait_for(timeout=10000)
        assert page.locator("#copy-raw").is_enabled()
        page.evaluate("""() => {
          Object.defineProperty(navigator, 'clipboard', {
            configurable: true, value: {writeText: async () => { throw new Error('clipboard blocked'); }},
          });
        }""")
        page.locator("#copy-raw").click()
        page.locator("#copy-raw-feedback").get_by_text(
            "Copy failed: clipboard blocked", exact=False).wait_for()
        page.locator("[data-drawer=raw] [data-close]").click()
        # Settings snapshot actions start disabled without a loaded snapshot and
        # become enabled once comparison data is loaded.
        assert page.locator("#settings-copy").is_disabled()
        page.locator("[data-open=settings]").click()
        page.locator("#settings-body").get_by_text(
            "Stored snapshot status · no device request").wait_for(timeout=10000)
        assert page.locator("#settings-copy").is_disabled()
        page.locator("#settings-compare").click()
        page.wait_for_function(
            "() => !document.querySelector('#settings-copy').disabled",
            timeout=10000)
        page.locator("#settings-copy").click()
        page.locator("#settings-action-feedback").get_by_text(
            "Copy failed: clipboard blocked", exact=False).wait_for()
        page.locator("[data-drawer=settings] [data-close]").click()
        # With no history series for the selected device, Earlier stays disabled.
        page.route("**/catalogue", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"device_id": "inverter_second", "id": "c",
                             "version": "1", "compatibility": "x",
                             "definitions": []})))
        page.locator("#device-select").select_option("inverter_second")
        page.locator("#footer-cycle").get_by_text("SECOND SYNTHETIC").wait_for(
            timeout=10000)
        page.wait_for_timeout(500)
        assert page.locator("#history-older").is_disabled()
        assert page.locator("#copy-sample").is_disabled()
        assert page.locator("#history-live").is_disabled()
        assert not errors, errors
        page.close()
        browser.close()


def test_export_inline_validation_format_combo_and_network_error(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors = _collect_errors(page)
        downloads = []
        page.on("download", lambda download: downloads.append(download))
        open_viewer(page, workspace_service)
        open_drawer(page, "export")
        form = page.locator("#export-form")
        status = page.locator("#export-status")
        jsonl = form.locator("select[name=format] option[value=jsonl]")
        assert jsonl.is_disabled()
        form.locator("select[name=layer]").select_option("calculated")
        assert jsonl.is_enabled()
        form.locator("select[name=format]").select_option("jsonl")
        form.locator("select[name=layer]").select_option("decoded")
        assert form.locator("select[name=format]").input_value() == "csv"
        assert "CSV only" in status.inner_text()
        # End before start.
        form.locator("input[name=start]").fill("2026-12-15T11:00")
        form.locator("input[name=end]").fill("2026-12-15T10:00")
        form.locator("button[type=submit]").click()
        assert "To must be later than From" in status.inner_text()
        # Over the 24-hour HTTP limit, with the CLI alternative visible.
        form.locator("input[name=start]").fill("2026-01-01T00:00")
        form.locator("input[name=end]").fill("2026-12-01T00:00")
        form.locator("button[type=submit]").click()
        assert "24 hours" in status.inner_text() and "CLI export" in status.inner_text()
        assert not downloads
        # Valid client-side window but network failure during HEAD preflight.
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        form.locator("input[name=start]").fill(
            (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M"))
        form.locator("input[name=end]").fill(now.strftime("%Y-%m-%dT%H:%M"))
        page.route("**/api/v1/export?*", lambda route: route.abort()
                   if route.request.method == "HEAD" else route.continue_())
        form.locator("button[type=submit]").click()
        status.get_by_text("Export failed", exact=False).wait_for(timeout=5000)
        assert "Local service unreachable" in status.inner_text()
        assert not downloads
        errors[:] = [error for error in errors if "net::ERR_FAILED" not in error]
        assert not errors, errors
        page.close()
        browser.close()


def test_export_vienna_local_download_contains_records_and_rejects_empty(
        workspace_service, tmp_path):
    from zoneinfo import ZoneInfo

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            timezone_id="Europe/Vienna", accept_downloads=True)
        page = context.new_page()
        errors = _collect_errors(page)
        downloads = []
        page.on("download", lambda download: downloads.append(download))
        open_viewer(page, workspace_service)
        open_drawer(page, "export")
        form = page.locator("#export-form")
        form.wait_for()
        start_value = form.locator("input[name=start]").input_value()
        end_value = form.locator("input[name=end]").input_value()
        vienna = ZoneInfo("Europe/Vienna")
        start_local = datetime.strptime(
            start_value, "%Y-%m-%dT%H:%M").replace(tzinfo=vienna)
        end_local = datetime.strptime(
            end_value, "%Y-%m-%dT%H:%M").replace(tzinfo=vienna)
        now = datetime.now(timezone.utc)
        assert abs((end_local - now).total_seconds()) <= 120
        assert (end_local - start_local).total_seconds() == 600
        assert end_value != now.strftime("%Y-%m-%dT%H:%M")
        with page.expect_download(timeout=30000) as download_info:
            form.locator("button[type=submit]").click()
        destination = tmp_path / "vienna-export.csv"
        download_info.value.save_as(destination)
        lines = destination.read_text(encoding="utf-8").splitlines()
        assert len(lines) > 1
        assert lines[0].startswith(
            "device_id,cycle_id,block_id,measurement_id,name,")
        assert any(line.startswith(f"{workspace_service['first'].id},")
                   for line in lines[1:])
        status = page.locator("#export-status")
        status.get_by_text("record row", exact=False).wait_for(timeout=10000)
        assert "Europe/Vienna" in status.inner_text()
        assert len(downloads) == 1

        # A valid local interval with no stored records must not download a
        # header-only CSV.
        form.locator("input[name=start]").fill("2020-01-01T00:00")
        form.locator("input[name=end]").fill("2020-01-01T00:10")
        form.locator("button[type=submit]").click()
        status.get_by_text("No measurement records", exact=False).wait_for(
            timeout=10000)
        page.wait_for_timeout(300)
        assert len(downloads) == 1
        assert not errors, errors
        page.close()
        context.close()
        browser.close()


def test_meter_note_mapping_preserves_source_distinction(chint_service):
    url, _demo = chint_service
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 950})
        page.goto(url)
        page.locator("#device-select").select_option("inverter_home")
        page.wait_for_function(
            "() => (document.getElementById('meter-summary')?.textContent || '')"
            ".includes('Synthetic fixture')", timeout=10000)
        open_drawer(page, "meter")
        page.locator("#meter-body").get_by_text(
            "SYNTHETIC EVIDENCE", exact=False).wait_for(timeout=10000)
        body = page.locator("#meter-body").inner_text()
        assert "Synthetic fixture only; not a physical meter observation." in body
        assert "notes" in body.lower()
        # Meter evidence remains explicitly independent and passive.
        assert "independent" in body.lower() or "separate" in body.lower()
        assert "passive receive only" in body.lower()
        page.close()
        browser.close()


def test_internal_history_from_device_drawer_closes_drawer_and_reveals(internal_service):
    url, device_id, _database = internal_service
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 950})
        errors = _collect_errors(page)
        page.goto(url)
        page.locator("#device-select").select_option(device_id)
        page.locator("#footer-cycle").get_by_text("SYNTHETIC INTERNAL").wait_for(
            timeout=10000)
        page.locator('[data-workspace-toggle="history"]').click()
        page.wait_for_timeout(200)
        assert page.locator('[data-workspace-panel="history"]').get_attribute(
            "data-collapsed") == "true"
        page.locator("button[data-open=device]").click()
        page.locator("button[data-device-tab=internal]").click()
        page.locator("[data-device-panel=internal]").get_by_text(
            "DC bus voltage").wait_for(timeout=10000)
        page.locator(
            "[data-device-panel=internal] [data-internal-history=BUS]").click()
        page.locator("#chart-title").get_by_text("BUS(t)").wait_for(timeout=10000)
        assert page.locator(".drawer:not([hidden])").count() == 0
        assert page.locator('[data-workspace-panel="history"]').get_attribute(
            "data-collapsed") == "false"
        assert page.evaluate("document.activeElement.id") == "history-plot"
        page.wait_for_timeout(500)
        assert int(page.locator("#history-count").inner_text()) > 0
        assert not errors, errors
        page.close()
        browser.close()


def test_v091_visual_verification_three_themes_and_viewports(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = _collect_errors(page)
        open_viewer(page, workspace_service, theme=None)
        for theme in ("dark", "light", "instrument"):
            while page.evaluate("document.documentElement.dataset.theme") != theme:
                page.evaluate("document.getElementById('theme-toggle').click()")
            for width, height in ((1665, 895), (1366, 900), (768, 1024),
                                  (390, 844), (360, 800)):
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(250)
                metrics = page.evaluate("""() => {
                  const rect = selector => {
                    const element = document.querySelector(selector);
                    if (!element) return null;
                    const box = element.getBoundingClientRect();
                    const style = getComputedStyle(element);
                    return {width: box.width, height: box.height,
                      visible: !element.hidden && style.display !== 'none' &&
                        box.width > 0 && box.height > 0};
                  };
                  return {
                    overflow: document.documentElement.scrollWidth -
                      document.documentElement.clientWidth,
                    acquisition: rect('#acquisition-toggle'),
                    chartPause: rect('#history-pause'),
                    returnLive: rect('#history-live'),
                    statusBackground: getComputedStyle(
                      document.querySelector('.status-bar')).backgroundColor,
                    text: getComputedStyle(document.body).color,
                    card: getComputedStyle(document.querySelector('.science-panel'))
                      .backgroundColor,
                  };
                }""")
                assert metrics["overflow"] <= 1, (theme, width, metrics)
                assert metrics["acquisition"]["visible"]
                assert metrics["chartPause"]["visible"]
                assert metrics["returnLive"]["visible"]
                assert page.locator("#acquisition-toggle").inner_text().strip() in (
                    "Pause acquisition", "Resume acquisition", "Worker not running")
                assert page.locator("#history-pause").inner_text().strip() in (
                    "Pause chart", "Resume chart")
                page.screenshot(path=str(
                    out / f"v091-ui-{theme}-{width}x{height}.png"))
        assert not errors, errors
        page.close()
        browser.close()


def test_v091_smartphone_controls_visible_usable_and_labeled(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    out = Path("/tmp/opencode")
    out.mkdir(parents=True, exist_ok=True)
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        errors = _collect_errors(page)
        open_viewer(page, workspace_service, theme="instrument")
        for width, height in ((390, 844), (360, 800)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(300)
            layout = page.evaluate("""width => {
              const box = selector => {
                const element = document.querySelector(selector);
                if (!element) return null;
                const rect = element.getBoundingClientRect();
                const style = getComputedStyle(element);
                return {left: rect.left, right: rect.right,
                  top: rect.top, bottom: rect.bottom,
                  width: rect.width, height: rect.height,
                  display: style.display, visibility: style.visibility,
                  fontSize: style.fontSize, text: element.innerText.trim()};
              };
              return {
                overflow: document.documentElement.scrollWidth -
                  document.documentElement.clientWidth,
                controls: Object.fromEntries(
                  ['#acquisition-toggle', '#history-pause', '#history-live',
                   '#history-older', '#copy-sample',
                   '[popovertarget="console-monitoring"]',
                   '[popovertarget="console-tools"]',
                   '[data-open=settings]'].map(
                    selector => [selector, box(selector)])),
                labels: {
                  acquisition: document.querySelector('#acquisition-toggle').innerText.trim(),
                  pause: document.querySelector('#history-pause').innerText.trim(),
                  live: document.querySelector('#history-live').innerText.trim(),
                  older: document.querySelector('#history-older').innerText.trim(),
                },
              };
            }""", width)
            assert layout["overflow"] <= 1, (width, layout)
            for selector, box in layout["controls"].items():
                assert box is not None, (width, selector)
                assert box["display"] != "none" and box["width"] > 0 and box["height"] > 0, (
                    width, selector, box)
                assert box["left"] >= -1 and box["right"] <= width + 1, (
                    width, selector, box)
            assert layout["labels"]["acquisition"] in (
                "Pause acquisition", "Resume acquisition", "Worker not running")
            assert layout["labels"]["pause"] in ("Pause chart", "Resume chart")
            assert layout["labels"]["live"] == "Return to live"
            assert layout["labels"]["older"] == "Earlier"
            # Export drawer remains usable and displays inline validation on a
            # narrow viewport without horizontal overflow.
            open_drawer(page, "export")
            page.locator("#export-form").wait_for()
            form = page.locator("#export-form")
            form.locator("input[name=start]").fill("2026-12-15T11:00")
            form.locator("input[name=end]").fill("2026-12-15T10:00")
            form.locator("button[type=submit]").click()
            page.locator("#export-status").get_by_text(
                "To must be later than From", exact=False).wait_for()
            drawer_metrics = page.evaluate("""() => {
              const drawer = document.querySelector('[data-drawer=export]');
              const status = document.querySelector('#export-status');
              const submit = drawer.querySelector('button[type=submit]');
              const r = e => e.getBoundingClientRect();
              return {
                overflow: document.documentElement.scrollWidth -
                  document.documentElement.clientWidth,
                drawerWidth: r(drawer).width,
                statusRight: r(status).right,
                statusLeft: r(status).left,
                submitRight: r(submit).right,
                submitVisible: r(submit).width > 0 && r(submit).height > 0,
                statusText: status.innerText,
              };
            }""")
            assert drawer_metrics["overflow"] <= 1, (width, drawer_metrics)
            assert drawer_metrics["statusText"].strip()
            assert drawer_metrics["submitVisible"]
            assert drawer_metrics["statusLeft"] >= -1
            assert drawer_metrics["statusRight"] <= width + 1
            assert drawer_metrics["submitRight"] <= width + 1
            page.locator("[data-drawer=export] [data-close]").click()
            # Raw Internal filter remains reachable and returns a meaningful
            # empty state instead of an error on this fixture.
            open_drawer(page, "raw")
            page.locator("#raw-block").select_option("internal")
            page.locator("#raw-body").get_by_text(
                "No stored internal blocks in this cycle").wait_for(timeout=10000)
            assert "Unknown block" not in page.locator("#raw-body").inner_text()
            page.locator("[data-drawer=raw] [data-close]").click()
            # Settings snapshot controls are visible and safely disabled with
            # no loaded snapshot on this fixture.
            page.locator("[data-open=settings]").click()
            page.locator("#settings-body").get_by_text(
                "Stored snapshot status · no device request").wait_for(timeout=10000)
            for selector in ("#settings-copy", "#settings-export"):
                button = page.locator(selector)
                assert button.is_visible() and button.is_disabled()
            page.locator("[data-drawer=settings] [data-close]").click()
            page.screenshot(path=str(out / f"v091-mobile-controls-{width}x{height}.png"))
        assert not errors, errors
        page.close()
        browser.close()


def test_v091_colour_semantics_correction_across_all_themes(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = _collect_errors(page)
        open_viewer(page, workspace_service, theme=None)
        observed = {}
        for theme in ("dark", "light", "instrument"):
            while page.evaluate("document.documentElement.dataset.theme") != theme:
                page.evaluate("document.getElementById('theme-toggle').click()")
            result = page.evaluate("""async () => {
              const measurements = await import('/static/js/measurements.js');
              const snapshot = await (await fetch(
                '/api/v1/devices/inverter_history/latest')).json();
              const device = {id: 'inverter_history'};
              const item = snapshot.measurements.find(
                m => m.name === 'inverter_active_power_l1');
              const read = () => {
                const cell = document.querySelector(
                  'td[data-channel=inverter_active_power_l1]');
                const strong = cell.querySelector('strong');
                const meter = cell.querySelector('.cell-meter');
                const probe = variable => {
                  const span = document.createElement('span');
                  span.style.color = `var(${variable})`;
                  document.body.append(span);
                  const colour = getComputedStyle(span).color;
                  span.remove();
                  return colour;
                };
                return {
                  text: strong.textContent,
                  colour: getComputedStyle(strong).color,
                  hidden: meter?.hidden ?? null,
                  positive: probe('--power-positive'),
                  negative: probe('--power-negative'),
                  zero: probe('--quantity-zero'),
                };
              };
              const render = () => measurements.renderMeasurements(
                snapshot, device, {fresh: true});
              // Legacy/frontend fallback correction: unsupported without a
              // diagnostic_display flag remains unavailable (never +120).
              snapshot.ac_capability = null;
              Object.assign(item, {value: 120, capability_status: 'unsupported'});
              delete item.diagnostic_display;
              delete item.diagnostic_reason;
              render();
              const unsupported = read();
              Object.assign(item, {value: 120, capability_status: 'supported'});
              render();
              const positive = read();
              Object.assign(item, {value: -120});
              render();
              const negative = read();
              Object.assign(item, {value: 0});
              render();
              const zero = read();
              // Restore the original stored snapshot for subsequent themes.
              Object.assign(item, {value: 20});
              item.capability_status = 'supported';
              return {unsupported, positive, negative, zero};
            }""")
            assert result["unsupported"]["text"] == "—", (theme, result)
            assert result["unsupported"]["hidden"] is True, (theme, result)
            assert result["positive"]["text"] == "+120", (theme, result)
            assert result["positive"]["colour"] == result["positive"]["positive"], (
                theme, result)
            assert result["negative"]["text"] == "-120", (theme, result)
            assert result["negative"]["colour"] == result["negative"]["negative"], (
                theme, result)
            assert result["zero"]["text"] == "0", (theme, result)
            assert result["zero"]["colour"] == result["zero"]["zero"], (
                theme, result)
            observed[theme] = result
        assert len({entry["positive"]["positive"] for entry in observed.values()}) >= 2
        assert not errors, errors
        page.close()
        browser.close()
