"""Browser regressions for reliable CSV/data export: timezone conversion, DST,
rolling defaults, quick ranges, empty warnings, sample counts and both sites."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlparse

import pytest

from test_workspace_browser import open_viewer, workspace_service  # noqa: F401


def _errors(page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text)
            if message.type == "error" else None)
    return errors


def _summary_for(query):
    layer = (query.get("layer") or ["decoded"])[0]
    unit = {"decoded": "samples", "raw": "raw blocks",
            "calculated": "calculated source blocks"}[layer]
    start = (query.get("start") or [""])[0]
    end = (query.get("end") or [""])[0]
    devices = {}
    for device_id in query.get("device", []):
        devices[device_id] = {
            "device_id": device_id,
            "decoded_samples": 1,
            "raw_blocks": 1,
            "calculated_source_blocks": 1,
            "layer": layer,
            "sample_count": 1,
            "sample_unit": unit,
        }
    return {
        "start": start,
        "end": end,
        "timezone": "UTC",
        "layer": layer,
        "devices": devices,
        "total_sample_count": len(devices),
    }


def test_export_browser_local_to_utc_timezone_and_dst_conversion(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1366, "height": 900},
                                      timezone_id="Europe/Berlin")
        page = context.new_page()
        errors = _errors(page)
        head_urls = []
        downloaded_urls = []

        def handle_export(route):
            parsed = urlparse(route.request.url)
            query = parse_qs(parsed.query)
            if parsed.path.endswith("/export/summary"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(_summary_for(query)))
                return
            if route.request.method == "HEAD":
                head_urls.append(route.request.url)
                route.fulfill(status=204)
                return
            downloaded_urls.append(route.request.url)
            route.fulfill(
                status=200, content_type="text/csv",
                headers={"Content-Disposition":
                         'attachment; filename="ari-sofar-test.csv"'},
                body="device_id,value\ninverter_history,1\n")

        page.route("**/api/v1/export**", handle_export)
        open_viewer(page, workspace_service)
        page.locator("[data-open=export]").click()
        form = page.locator("#export-form")
        status = page.locator("#export-status")
        timezone_note = page.locator("#export-timezone")
        preview = page.locator("#export-utc-preview")
        timezone_note.get_by_text("Europe/Berlin", exact=False).wait_for()
        assert "UTC" in timezone_note.inner_text()
        assert "converted to UTC" in timezone_note.inner_text()

        # Summer local time in Europe/Berlin is UTC+02:00 (CEST).
        form.locator("input[name=start]").fill("2026-07-01T12:00")
        form.locator("input[name=end]").fill("2026-07-01T12:15")
        preview.get_by_text("UTC+02:00", exact=False).wait_for()
        preview_text = preview.inner_text()
        assert "2026-07-01 10:00:00 UTC" in preview_text
        assert "2026-07-01 10:15:00 UTC" in preview_text
        page.locator("#export-sample-count").get_by_text(
            "Available before download", exact=False).wait_for(timeout=5000)
        form.locator("button[type=submit]").click()
        status.get_by_text("Download started", exact=False).wait_for(timeout=5000)
        summer = [parse_qs(urlparse(url).query) for url in head_urls]
        assert summer[-1]["start"] == ["2026-07-01T10:00:00.000Z"]
        assert summer[-1]["end"] == ["2026-07-01T10:15:00.000Z"]

        # Winter local time in Europe/Berlin is UTC+01:00 (CET).
        form.locator("input[name=start]").fill("2026-01-15T12:00")
        form.locator("input[name=end]").fill("2026-01-15T12:15")
        preview.get_by_text("UTC+01:00", exact=False).wait_for()
        preview_text = preview.inner_text()
        assert "2026-01-15 11:00:00 UTC" in preview_text
        assert "2026-01-15 11:15:00 UTC" in preview_text
        page.locator("#export-sample-count").get_by_text(
            "Available before download", exact=False).wait_for(timeout=5000)
        form.locator("button[type=submit]").click()
        status.get_by_text("Download started", exact=False).wait_for(timeout=5000)
        winter = [parse_qs(urlparse(url).query) for url in head_urls]
        assert winter[-1]["start"] == ["2026-01-15T11:00:00.000Z"]
        assert winter[-1]["end"] == ["2026-01-15T11:15:00.000Z"]

        # Spring-forward nonexistent local time is rejected, not silently shifted.
        before = len(head_urls)
        form.locator("input[name=start]").fill("2026-03-29T02:30")
        form.locator("input[name=end]").fill("2026-03-29T03:30")
        preview.get_by_text("does not exist", exact=False).wait_for()
        form.locator("button[type=submit]").click()
        status.get_by_text("does not exist", exact=False).wait_for()
        assert len(head_urls) == before
        assert not errors, errors
        context.close()
        browser.close()


def test_export_defaults_refresh_quick_ranges_empty_warning_and_both_sites(workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context = browser.new_context(viewport={"width": 1366, "height": 900},
                                      accept_downloads=True)
        context.add_init_script("""
          (() => {
            const RealDate = Date;
            window.__exportClockOffset = 0;
            class OffsetDate extends RealDate {
              constructor(...args) {
                if (args.length === 0)
                  super(RealDate.now() + window.__exportClockOffset);
                else super(...args);
              }
              static now() { return RealDate.now() + window.__exportClockOffset; }
            }
            OffsetDate.parse = RealDate.parse;
            OffsetDate.UTC = RealDate.UTC;
            window.Date = OffsetDate;
          })();
        """)
        page = context.new_page()
        errors = _errors(page)
        downloads = []
        export_requests = []
        page.on("download", lambda download: downloads.append(download))
        page.on("request", lambda request: export_requests.append(request.url)
                if request.method == "HEAD" and "/api/v1/export?" in request.url else None)
        open_viewer(page, workspace_service)
        page.locator("[data-open=export]").click()
        form = page.locator("#export-form")
        status = page.locator("#export-status")
        count = page.locator("#export-sample-count")
        start_input = form.locator("input[name=start]")
        end_input = form.locator("input[name=end]")
        count.get_by_text("Available before download", exact=False).wait_for(timeout=5000)

        # Default rolling interval is 15 minutes and the quick buttons are present.
        buttons = {int(button.get_attribute("data-export-minutes")): button
                   for button in form.locator("[data-export-minutes]").all()}
        assert set(buttons) == {5, 15, 30, 60}
        assert buttons[15].get_attribute("aria-pressed") == "true"

        def window_minutes():
            return page.evaluate("""() => {
              const f = document.querySelector('#export-form');
              return (new Date(f.elements.end.value) - new Date(f.elements.start.value)) / 60000;
            }""")

        assert window_minutes() == pytest.approx(15.0)
        for minutes in (5, 15, 30, 60):
            buttons[minutes].click()
            assert window_minutes() == pytest.approx(float(minutes))
            assert buttons[minutes].get_attribute("aria-pressed") == "true"
            assert all(buttons[other].get_attribute("aria-pressed") == "false"
                       for other in (5, 15, 30, 60) if other != minutes)

        buttons[15].click()
        old_end = end_input.input_value()
        assert old_end
        # Simulate closing the drawer and re-opening two hours later. A stale
        # default range must refresh to the new current local time.
        page.locator("[data-drawer=export] [data-close]").click()
        page.evaluate("window.__exportClockOffset = 2 * 60 * 60 * 1000")
        page.locator("[data-open=export]").click()
        count.get_by_text("No stored data", exact=False).wait_for(timeout=5000)
        new_end = end_input.input_value()
        assert new_end > old_end
        status_after_refresh = count.inner_text()
        assert re.search(r"\b0 samples\b", status_after_refresh)
        # Submitting the stale/empty interval is blocked with an explicit warning.
        form.locator("button[type=submit]").click()
        status.get_by_text("No stored data in the selected interval",
                           exact=False).wait_for(timeout=5000)
        assert not downloads

        # Return to real time; reopening refreshes the default range and finds data.
        page.locator("[data-drawer=export] [data-close]").click()
        page.evaluate("window.__exportClockOffset = 0")
        page.locator("[data-open=export]").click()
        count.get_by_text("Available before download", exact=False).wait_for(timeout=5000)
        assert not re.search(r"\b0 samples\b", count.inner_text())

        # Explicit old custom interval also warns and cannot download header-only CSV.
        start_input.fill("2020-01-01T00:00")
        end_input.fill("2020-01-01T00:05")
        count.get_by_text("No stored data", exact=False).wait_for(timeout=5000)
        form.locator("button[type=submit]").click()
        status.get_by_text("No stored data in the selected interval",
                           exact=False).wait_for(timeout=5000)
        assert not downloads

        # Valid populated export for the selected installation.
        buttons[15].click()
        count.get_by_text("Available before download", exact=False).wait_for(timeout=5000)
        count_text = count.inner_text()
        assert "samples" in count_text and not re.search(r"\b0 samples\b", count_text)
        form.locator("button[type=submit]").click()
        status.get_by_text("Download started", exact=False).wait_for(timeout=5000)
        page.wait_for_timeout(200)
        assert len(downloads) >= 1
        first = downloads[-1]
        assert first.suggested_filename == "ari-sofar-inverter_history-decoded.csv"
        content = Path(first.path()).read_text(encoding="utf-8")
        lines = content.splitlines()
        assert lines[0].startswith("device_id,cycle_id,block_id")
        assert len(lines) > 1
        assert any("inverter_active_power_total" in line for line in lines[1:])

        # Both installations export over an identical UTC interval.
        downloads.clear()
        export_requests.clear()
        form.locator("select[name=scope]").select_option("all")
        count.get_by_text("SECOND SYNTHETIC", exact=False).wait_for(timeout=5000)
        assert "HISTORY SYNTHETIC" in count.inner_text()
        assert "identical UTC interval" in count.inner_text()
        form.locator("button[type=submit]").click()
        status.get_by_text("Download started", exact=False).wait_for(timeout=5000)
        page.wait_for_timeout(600)
        assert len(downloads) == 2, [d.suggested_filename for d in downloads]
        assert {download.suggested_filename for download in downloads} == {
            "ari-sofar-inverter_history-decoded.csv",
            "ari-sofar-inverter_second-decoded.csv",
        }
        for download in downloads:
            content = Path(download.path()).read_text(encoding="utf-8")
            lines = content.splitlines()
            assert len(lines) > 1
            assert lines[0].startswith("device_id,cycle_id,block_id")
        queries = [parse_qs(urlparse(url).query) for url in export_requests]
        assert len(queries) == 2
        assert {q["device"][0] for q in queries} == {"inverter_history", "inverter_second"}
        assert queries[0]["start"] == queries[1]["start"]
        assert queries[0]["end"] == queries[1]["end"]
        assert not errors, errors
        context.close()
        browser.close()
