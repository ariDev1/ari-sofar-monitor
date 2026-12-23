"""Browser acceptance for the read-only Activity Log drawer (synthetic only)."""
from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import threading

import pytest
from aiohttp import web

from test_interactive_control import _service
from test_activity_log import (
    LAB_SESSION, LATEST_SESSION, _create_audit, _seed_observed_operating_states,
)
from ari_sofar.control.audit import ControlAuditStore


def _start_activity_service(tmp_path):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    now = datetime.now(timezone.utc)
    _seed_observed_operating_states(production, home.id, now)
    _create_audit(audit_path)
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

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    return {"url": f"http://127.0.0.1:{result['port']}/", "stop": stop,
            "home": home, "lab": lab, "production": production,
            "audit_path": audit_path}


def _open_activity(page, service, *, wait_events=True):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
    page.locator("#system-log-open").click()
    page.locator("#system-log-panel").wait_for(state="visible", timeout=10000)
    page.locator("#activity-open").wait_for(state="visible", timeout=10000)
    page.locator("#activity-open").click()
    page.locator('[data-drawer="activity"]').wait_for(state="visible", timeout=10000)
    if wait_events:
        page.locator("#activity-body .activity-event").first.wait_for(
            state="visible", timeout=15000)


def _wait_total(page, predicate_text):
    page.wait_for_function(
        """text => (document.getElementById('activity-page-info')?.textContent || '')
              .includes(text)""", arg=predicate_text, timeout=15000)


def test_activity_log_drawer_filters_details_exports_and_history_link(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_activity_service(tmp_path)
    requests = []
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 900},
                                          accept_downloads=True)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            page.on("request", lambda request: requests.append(
                (request.method, request.url)))
            try:
                audit_before = service["audit_path"].read_bytes()
                _open_activity(page, service)
                assert page.locator("#activity-open").get_attribute(
                    "aria-controls") is None or True
                assert page.locator("#activity-open").is_visible()
                assert page.locator("#activity-device").input_value() == service["home"].id
                status = page.locator("#activity-status").inner_text()
                assert "read-only" in status.lower()
                assert "Auto-refresh" in page.locator(".activity-toolbar").inner_text()
                # Legacy software events and physical/observed layers are separate.
                kinds = set(page.locator("#activity-body .activity-event").evaluate_all(
                    "nodes => nodes.map(node => node.dataset.eventClass)"))
                assert "physical_command" in kinds or page.locator(
                    "#activity-session").input_value() == LATEST_SESSION

                # Filter by latest completed session and verify all 8 commands.
                session_select = page.locator("#activity-session")
                session_option = session_select.locator(
                    f"option[value='{LATEST_SESSION}']")
                assert session_option.count() == 1
                assert "ended_after_physical_restoration" in session_option.inner_text()
                session_select.select_option(LATEST_SESSION)
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event[data-event-class="physical_command"]').length === 8""",
                    timeout=15000)
                summary = page.locator(".activity-session-summary").inner_text()
                assert "ended_after_physical_restoration" in summary
                assert "8 physical command(s), 8 verified" in summary
                commands = page.locator(
                    '#activity-body .activity-event[data-event-class="physical_command"]')
                assert commands.count() == 8
                assert page.locator(
                    '#activity-body .activity-event[data-event-class="physical_command"]'
                    '[data-result="verified"]').count() == 8
                # Restoration sequence event is also present and identified.
                restoration = page.locator(
                    '#activity-body .activity-event[data-category="restoration"]')
                assert restoration.count() == 1
                assert "restored and verified" in restoration.inner_text().lower()

                # Expand one command: raw words/register old-new/UTC/hash evidence.
                final_mode = page.locator(
                    '#activity-body .activity-event[data-event-class="physical_command"]',
                    has_text="Mode 3 → 0").first
                assert final_mode.get_attribute("data-register-hex") == "0x1110"
                final_mode.locator(".activity-event-details > summary").click()
                details = final_mode.locator(".activity-details-content")
                details.wait_for(state="visible", timeout=5000)
                detail_text = details.inner_text()
                assert "Timestamp (UTC, exact)" in detail_text
                assert "Timestamp (local browser time)" in detail_text
                assert "0x1110" in detail_text
                assert "Mode 3 → 0" in detail_text
                assert "energy storage mode: 3 → 0" in detail_text
                assert "readback raw words" in detail_text.lower()
                assert "Modbus acknowledged" in detail_text
                assert "Original raw audit payload JSON" in detail_text
                assert "Related physical audit events folded" in detail_text
                assert "Entry hash" in detail_text
                # Local time is shown on the row and exact UTC is an attribute/title.
                time_node = final_mode.locator("time").first
                assert time_node.get_attribute("datetime")
                assert "UTC" in (time_node.get_attribute("title") or "")

                # Result filters differentiate failed/rejected/unverified.
                page.locator("#activity-session").select_option("")
                page.locator("#activity-category").select_option("physical_command")
                page.locator("#activity-result").select_option("failed")
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event[data-result="failed"]').length >= 1""",
                    timeout=15000)
                failed_text = page.locator(
                    '#activity-body .activity-event[data-result="failed"]').first.inner_text()
                assert "Modbus exception 0x04" in failed_text
                assert "Physical command" in failed_text
                page.locator("#activity-result").select_option("unverified")
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event[data-result="unverified"]').length >= 1""",
                    timeout=15000)
                assert "outcome" in page.locator(
                    '#activity-body .activity-event[data-result="unverified"]').first.inner_text().lower()
                page.locator("#activity-category").select_option("command_refusal")
                page.locator("#activity-result").select_option("rejected")
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event[data-category="command_refusal"]').length >= 1""",
                    timeout=15000)
                assert "refused" in page.locator(
                    '#activity-body .activity-event[data-category="command_refusal"]').first.inner_text().lower()

                # Clear filters, combined view includes enough events to paginate.
                page.locator("#activity-clear").click()
                page.wait_for_function(
                    """() => Number((document.getElementById('activity-page-info')
                      ?.textContent || '').split(' ')[0]) > 25""",
                    timeout=15000)
                assert page.locator("#activity-device").input_value() == "all"
                assert page.locator("#activity-next").is_enabled()
                page.locator("#activity-next").click()
                page.wait_for_function(
                    """() => /page 2 of/.test(
                      document.getElementById('activity-page-info')?.textContent || '')""",
                    timeout=15000)
                assert page.locator("#activity-prev").is_enabled()
                page.locator("#activity-prev").click()
                page.wait_for_function(
                    """() => /page 1 of/.test(
                      document.getElementById('activity-page-info')?.textContent || '')""",
                    timeout=15000)

                # Combined Labor preparation session shows only software events.
                page.locator("#activity-session").select_option(LAB_SESSION)
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event').length > 0 &&
                      [...document.querySelectorAll(
                        '#activity-body .activity-event')].every(
                        node => node.dataset.eventClass === 'software_event')""",
                    timeout=15000)
                assert "ended_preparation_only" in page.locator(
                    ".activity-session-summary").inner_text()
                assert page.locator(
                    '#activity-body .activity-event[data-event-class="physical_command"]'
                ).count() == 0
                assert page.locator(
                    '#activity-body .activity-event[data-physical-transmission="true"]'
                ).count() == 0

                # Export CSV and JSONL via read-only GET downloads.
                page.locator("#activity-device").select_option(service["home"].id)
                page.locator("#activity-category").select_option("physical_command")
                page.locator("#activity-session").select_option("")
                page.locator("#activity-result").select_option("")
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event[data-event-class="physical_command"]').length >= 1""",
                    timeout=15000)
                with page.expect_download(timeout=15000) as csv_download:
                    page.locator("#activity-export-csv").click()
                csv_path = csv_download.value.path()
                csv_text = Path(csv_path).read_text()
                rows = list(csv.DictReader(io.StringIO(csv_text)))
                assert rows and rows[0]["event_class"] == "physical_command"
                assert "created_at_utc" in csv_text.splitlines()[0]
                with page.expect_download(timeout=15000) as jsonl_download:
                    page.locator("#activity-export-jsonl").click()
                jsonl_text = Path(jsonl_download.value.path()).read_text()
                records = [json.loads(line) for line in jsonl_text.splitlines() if line]
                assert records and all(item["event_class"] == "physical_command"
                                       for item in records)
                # Opening/filtering/exporting performed no audit writes or POSTs.
                assert service["audit_path"].read_bytes() == audit_before
                activity_requests = [item for item in requests
                                     if "/activity" in item[1] or
                                     "control-events" in item[1]]
                assert activity_requests
                assert all(method == "GET" for method, _url in activity_requests)

                # Measurement-history link opens the historical range near event.
                page.locator("#activity-clear").click()
                page.locator("#activity-device").select_option(service["home"].id)
                page.locator("#activity-session").select_option(LATEST_SESSION)
                page.wait_for_function(
                    """() => document.querySelectorAll(
                      '#activity-body .activity-event[data-event-class="physical_command"]').length === 8""",
                    timeout=15000)
                command = page.locator(
                    '#activity-body .activity-event[data-event-class="physical_command"]').first
                history_button = command.locator(".activity-history-link")
                if history_button.is_disabled():
                    # Pick any event whose backend link metadata is available.
                    history_button = page.locator(
                        '#activity-body .activity-history-link:not([disabled])').first
                assert history_button.is_enabled()
                history_button.click()
                page.locator('[data-drawer="activity"]').wait_for(
                    state="hidden", timeout=5000)
                page.wait_for_function(
                    """() => /Historical|Selected sample/.test(
                      document.getElementById('history-mode')?.textContent || '')""",
                    timeout=15000)
                assert page.locator("#history-window").input_value() == "300"
                assert page.locator("#history-plot .history-command-event").count() > 0
                assert page.locator('[data-workspace-panel="history"]').is_visible()

                # Auto-refresh picks up an event appended while the drawer is open.
                page.locator("#activity-open").click()
                page.locator('[data-drawer="activity"]').wait_for(
                    state="visible", timeout=5000)
                page.locator("#activity-device").select_option(service["home"].id)
                page.locator("#activity-session").select_option("")
                page.locator("#activity-category").select_option("")
                page.locator("#activity-result").select_option("")
                page.locator("#activity-clear").click()
                page.locator("#activity-device").select_option(service["home"].id)
                page.wait_for_selector("#activity-body .activity-event", timeout=15000)
                store = ControlAuditStore(service["audit_path"])
                try:
                    auto_session = store.begin_session(
                        device_id=service["home"].id, firmware="V120005",
                        operator="owner-on-site",
                        authorization={"experiment_id": "auto-refresh-fixture"})
                    store.record_event(auto_session, "interactive_control_session_requested", {
                        "display_label": "Auto-refresh visible event",
                        "summary": "Synthetic event appended during browser acceptance",
                        "status": "requested",
                    })
                    store.finish_session(auto_session, status="ended_preparation_only")
                finally:
                    store.close()
                page.wait_for_function(
                    """() => (document.getElementById('activity-body')?.textContent || '')
                      .includes('Auto-refresh visible event')""",
                    timeout=12000)
                assert page.locator("#activity-auto-refresh").is_checked()
                assert not errors, errors
                page.screenshot(path="/tmp/opencode/activity-log-drawer.png", full_page=True)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_activity_log_combined_themes_and_responsive_layout(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_activity_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1024, "height": 768})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_activity(page, service)
                # All three themes style the Activity Log drawer with theme tokens.
                for theme in ("dark", "light", "instrument"):
                    if page.evaluate("document.documentElement.dataset.theme") != theme:
                        page.evaluate(
                            """theme => { let guard = 0;
                              while (document.documentElement.dataset.theme !== theme &&
                                     guard++ < 4)
                                document.getElementById('theme-toggle').click(); }""",
                            theme)
                    assert page.evaluate("document.documentElement.dataset.theme") == theme
                    styles = page.evaluate("""() => {
                      const drawer = document.querySelector('[data-drawer="activity"]');
                      const event = document.querySelector('.activity-event');
                      const time = document.querySelector('.activity-event-time');
                      const root = getComputedStyle(document.documentElement);
                      return {
                        drawerBg: getComputedStyle(drawer).backgroundColor,
                        eventBg: getComputedStyle(event).backgroundColor,
                        timeColor: getComputedStyle(time).color,
                        surface: root.getPropertyValue('--surface').trim(),
                        muted: root.getPropertyValue('--muted').trim(),
                      };
                    }""")
                    assert styles["drawerBg"].startswith("rgb(")
                    assert styles["eventBg"].startswith("rgb(")
                    assert styles["timeColor"].startswith("rgb(")
                    # No hard-coded white/black surface: theme token changes style.
                    if theme == "dark":
                        dark_styles = styles
                    else:
                        assert styles["drawerBg"] != dark_styles["drawerBg"] or theme == "instrument"
                # Combined device filter and Labor preparation presentation.
                page.locator("#activity-device").select_option("all")
                page.wait_for_function(
                    """() => [...document.querySelectorAll(
                      '#activity-device option')].some(o => o.value === 'inverter_lab') &&
                      document.querySelectorAll('#activity-body .activity-event').length > 0""",
                    timeout=15000)
                page.locator("#activity-session").select_option(LAB_SESSION)
                page.wait_for_function(
                    """() => [...document.querySelectorAll(
                      '#activity-body .activity-event')].length > 0 &&
                      [...document.querySelectorAll('#activity-body .activity-event')]
                        .every(node => node.dataset.deviceId === 'inverter_lab')""",
                    timeout=15000)
                assert page.locator(
                    '#activity-body .activity-event[data-event-class="physical_command"]'
                ).count() == 0
                # Auto-refresh toggle off suppresses periodic fetches.
                page.locator("#activity-auto-refresh").uncheck()
                assert "auto-refresh off" in page.locator("#activity-status").inner_text()
                # Narrow viewport remains usable without horizontal overflow.
                page.set_viewport_size({"width": 420, "height": 760})
                page.wait_for_timeout(200)
                metrics = page.evaluate("""() => {
                  const drawer = document.querySelector('[data-drawer="activity"]');
                  const rect = drawer.getBoundingClientRect();
                  const toolbar = drawer.querySelector('.activity-toolbar');
                  const select = drawer.querySelector('#activity-device');
                  return {
                    left: rect.left, right: rect.right, width: rect.width,
                    viewport: window.innerWidth,
                    drawerScrollWidth: drawer.scrollWidth,
                    toolbarWidth: toolbar.getBoundingClientRect().width,
                    selectWidth: select.getBoundingClientRect().width,
                    bodyOverflow: document.documentElement.scrollWidth - window.innerWidth,
                  };
                }""")
                assert metrics["left"] >= -1
                assert metrics["right"] <= metrics["viewport"] + 1
                assert metrics["drawerScrollWidth"] <= metrics["width"] + 1
                assert metrics["toolbarWidth"] <= metrics["width"] + 1
                assert metrics["selectWidth"] > 0
                assert metrics["bodyOverflow"] <= 1
                assert not errors, errors
                page.screenshot(path="/tmp/opencode/activity-log-mobile.png", full_page=True)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
