"""Browser acceptance for the docked real-time System Log console (synthetic)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time

import pytest
from aiohttp import web

from ari_sofar.control.system_log import make_event
from ari_sofar.web.keys import RUNTIME
from test_interactive_control import _service
from test_activity_log import _create_audit, _seed_observed_operating_states


def _start_system_log_service(tmp_path, *, bulk_events=0):
    app, home, lab, production = _service(tmp_path)
    audit_path = tmp_path / "ari-sofar-control-audit.sqlite"
    now = datetime.now(timezone.utc)
    _create_audit(audit_path)
    _seed_observed_operating_states(production, home.id, now - timedelta(seconds=30))
    runtime = app[RUNTIME]
    runtime.system_log.record_event(make_event(
        event_type="application_started", message="Synthetic system started",
        category="system", severity="INFO", source="Application",
        timestamp_utc=(now - timedelta(seconds=12)).isoformat()))
    runtime.system_log.record_event(make_event(
        event_type="communication_timeout",
        message="Solarman response timeout for Laboratory",
        category="communication", severity="WARNING", source="Solarman",
        device_id=lab.id, device_name=lab.name,
        timestamp_utc=(now - timedelta(seconds=10)).isoformat()))
    runtime.system_log.record_event(make_event(
        event_type="debug_event", message="DEBUG diagnostic event",
        category="system", severity="DEBUG", source="Application",
        timestamp_utc=(now - timedelta(seconds=9)).isoformat()))
    runtime.system_log.record_event(make_event(
        event_type="formula_message", message="=SUM(1,1) formula-like message",
        category="control", severity="ERROR", source="Control",
        device_id=home.id, device_name=home.name,
        timestamp_utc=(now - timedelta(seconds=8)).isoformat()))
    for index in range(max(0, int(bulk_events))):
        runtime.system_log.record_event(make_event(
            event_type=f"bulk_{index % 5}",
            message=f"Bulk historical event {index:04d}",
            category="system" if index % 2 == 0 else "communication",
            severity="INFO" if index % 3 else "WARNING",
            source="Application",
            device_id=None if index % 4 == 0 else home.id,
            timestamp_utc=(now - timedelta(seconds=60 + (bulk_events - index))).isoformat()))
    assert runtime.system_log.flush(10.0)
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

    def record(*, message, event_type="live_event", severity="WARNING",
               category="communication", source="RS485", device_id=home.id):
        runtime.system_log.record_event(make_event(
            event_type=event_type, message=message, category=category,
            severity=severity, source=source, device_id=device_id,
            device_name=home.name if device_id == home.id else None))
        runtime.system_log.flush(5.0)

    return {
        "url": f"http://127.0.0.1:{result['port']}/",
        "stop": stop, "runtime": runtime, "record": record,
        "home": home, "lab": lab, "production": production,
        "audit_path": audit_path, "app": app,
    }


def _open_log(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
    page.locator("#system-log-open").wait_for(state="visible", timeout=10000)
    page.locator("#system-log-open").click()
    page.locator("#system-log-panel").wait_for(state="visible", timeout=10000)
    page.locator("#system-log-rows .syslog-row").first.wait_for(
        state="visible", timeout=15000)


def _open_log_popover(page, name):
    menu = page.locator(f"#console-{name}")
    if menu.is_hidden():
        page.locator(f'[popovertarget="console-{name}"]').click()
    menu.wait_for(state="visible", timeout=5000)
    return menu


def test_system_log_displays_specific_command_refusal_reason(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    from ari_sofar.control.system_log import _map_activity_event

    service = _start_system_log_service(tmp_path)
    try:
        mapped = _map_activity_event({
            "activity_id": "physical_event:browser-refusal",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "device_id": service["lab"].id,
            "device_name": service["lab"].name,
            "event_class": "physical_event", "layer": "physical",
            "category": "command_refusal",
            "event_type": "physical_command_refused",
            "result": "rejected",
            "summary": ("Physical apply refused "
                        "(REFUSED_PRECONDITIONS_NOT_SATISFIED); no write transmitted"),
            "physical_transmission": False,
            "register_hex": "0x1110",
            "details": {
                "refusal_action": "apply",
                "payload": {
                    "action": "apply",
                    "blockers": [{
                        "code": "required_measurement_not_control_fresh",
                        "detail": ("Required measurement l1_active_power_w is "
                                   "missing/stale/unsupported for control"),
                        "measurement": "l1_active_power_w",
                        "quality": "unsupported"}],
                },
            },
        })
        service["runtime"].system_log.record_event(mapped)
        assert service["runtime"].system_log.flush(5.0)
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                _open_log(page, service)
                row = page.locator(
                    "#system-log-rows .syslog-row",
                    has_text="Required measurement l1_active_power_w").first
                row.wait_for(state="visible", timeout=10000)
                message = row.locator(".syslog-message").inner_text()
                assert "Apply refused (0x1110)" in message
                assert "Required measurement l1_active_power_w" in message
                assert "unsupported for control" in message
                assert "Preconditions not satisfied" not in message
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()


def test_system_log_dock_live_filters_details_copy_exports_and_controls(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path, bulk_events=320)
    requests = []
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 900},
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
                _open_log(page, service)
                # Summary/status, table columns, millisecond local time and UTC title.
                assert page.locator("#system-log-open").is_visible()
                options = page.locator("#system-log-device option").evaluate_all(
                    "nodes => nodes.map(node => node.value)")
                assert {"all", "system", service["home"].id,
                        service["lab"].id}.issubset(set(options))
                assert page.locator(
                    '#system-log-severities input[data-severity="DEBUG"]').is_checked() is False
                assert "INFO+" in page.locator("#system-log-severity-summary").inner_text()
                page.wait_for_function(
                    """() => (document.getElementById('system-log-status')?.textContent || '')
                      .includes('Live follow')""", timeout=10000)
                header = page.locator(".syslog-table thead").inner_text().upper()
                for label in ("TIME", "LEVEL", "DEVICE", "SOURCE", "MESSAGE"):
                    assert label in header
                time_node = page.locator("#system-log-rows .syslog-row time").first
                time_text = time_node.inner_text()
                assert len(time_text.split(".")) == 2 and len(time_text.split(".")[1]) >= 3
                assert "UTC" in (time_node.get_attribute("title") or "")
                assert "DEBUG diagnostic event" not in \
                    page.locator("#system-log-rows").inner_text()
                assert page.locator("#system-log-rows .syslog-row").count() == 250
                assert "Bulk historical event" in page.locator("#system-log-rows").inner_text()
                more = _open_log_popover(page, "more")
                assert more.locator("#system-log-load-older").is_enabled()
                page.keyboard.press("Escape")
                more.wait_for(state="hidden", timeout=5000)

                # Selecting one event opens full structured details.
                row = page.locator("#system-log-rows .syslog-row",
                                   has_text="Synthetic system started").first
                row.click()
                details = page.locator("#system-log-details")
                details.wait_for(state="visible", timeout=5000)
                detail_text = details.inner_text()
                assert "Occurrence timestamp (UTC)" in detail_text
                assert "Occurrence timestamp (local)" in detail_text
                assert "Reception / ingestion timestamp (UTC)" in detail_text
                assert "Event ID" in detail_text
                assert "Application" in detail_text
                assert "INFO" in detail_text
                assert row.locator(".syslog-level").inner_text() == "INFO"

                # Copy selected event / selected entries (mocked clipboard).
                page.evaluate("""() => {
                  window.__copied = [];
                  Object.defineProperty(navigator, 'clipboard', {
                    configurable: true,
                    value: {writeText: async text => { window.__copied.push(text); }},
                  });
                }""")
                _open_log_popover(page, "more").locator(
                    "#system-log-copy-event").click()
                page.wait_for_function(
                    "() => window.__copied.length === 1", timeout=5000)
                copied = json.loads(page.evaluate("() => window.__copied[0]"))
                assert copied["event_type"] == "application_started"
                second = page.locator("#system-log-rows .syslog-row",
                                      has_text="Solarman response timeout").first
                second.click(modifiers=["Control"])
                _open_log_popover(page, "more").locator(
                    "#system-log-copy-entries").click()
                page.wait_for_function(
                    "() => window.__copied.length === 2", timeout=5000)
                entries = json.loads(page.evaluate("() => window.__copied[1]"))
                assert len(entries) >= 2
                assert {item["event_type"] for item in entries} >= {
                    "application_started", "communication_timeout"}

                # Filters: search, device, category, source, severity DEBUG, time range.
                search = page.locator("#system-log-search")
                search.fill("Solarman response timeout")
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length === 1""",
                    timeout=10000)
                assert "Laboratory" in page.locator("#system-log-rows").inner_text()
                search.fill("")
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length > 10""",
                    timeout=10000)
                page.locator("#system-log-device").select_option(service["lab"].id)
                page.wait_for_function(
                    """() => {
                      const rows = [...document.querySelectorAll('#system-log-rows .syslog-row')];
                      return rows.length > 0 &&
                        rows.every(row => row.dataset.deviceId === 'inverter_lab');
                    }""", timeout=10000)
                page.locator("#system-log-device").select_option("system")
                page.wait_for_function(
                    """() => {
                      const rows = [...document.querySelectorAll('#system-log-rows .syslog-row')];
                      return rows.length > 0 &&
                        rows.every(row => row.dataset.deviceId === '');
                    }""", timeout=10000)
                page.locator("#system-log-device").select_option("all")
                page.locator("#system-log-category").select_option("communication")
                page.wait_for_function(
                    """() => {
                      const rows = [...document.querySelectorAll('#system-log-rows .syslog-row')];
                      return rows.length > 0 &&
                        rows.every(row => row.dataset.category === 'communication');
                    }""", timeout=10000)
                page.locator("#system-log-category").select_option("")
                filters = _open_log_popover(page, "filters")
                filters.locator("#system-log-source").select_option("Solarman")
                page.wait_for_function(
                    """() => {
                      const rows = [...document.querySelectorAll('#system-log-rows .syslog-row')];
                      return rows.length === 1 && rows[0].textContent.includes('Solarman');
                    }""", timeout=10000)
                filters.locator("#system-log-source").select_option("")
                # Time-range selection uses local inputs and filters persisted history.
                filters.locator("#system-log-start").fill("2099-01-01T00:00:00.000")
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length === 0""",
                    timeout=10000)
                filters.locator("#system-log-start").fill("")
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length > 0""",
                    timeout=10000)
                page.keyboard.press("Escape")
                filters.wait_for(state="hidden", timeout=5000)
                page.locator("#system-log-severity-filter summary").click()
                debug_box = page.locator(
                    '#system-log-severities input[data-severity="DEBUG"]')
                debug_box.check()
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('DEBUG diagnostic event')""", timeout=10000)
                debug_box.uncheck()
                page.wait_for_function(
                    """() => !(document.getElementById('system-log-rows')?.textContent || '')
                      .includes('DEBUG diagnostic event')""", timeout=10000)
                page.locator("#system-log-severity-filter summary").click()

                # Pause display keeps backend recording but holds rendering until resume.
                page.locator("#system-log-pause").click()
                assert "Display paused" in page.locator("#system-log-status").inner_text()
                service["record"](message="Paused live event")
                page.wait_for_function(
                    """() => document.getElementById('system-log-pending')?.hidden === false""",
                    timeout=10000)
                assert "Paused live event" not in \
                    page.locator("#system-log-rows").inner_text()
                page.locator("#system-log-resume").click()
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Paused live event')""", timeout=10000)
                assert page.locator("#system-log-pending").is_hidden()

                # Scroll upward preserves viewport and shows pending; Jump to latest resets.
                page.evaluate("""() => {
                  const host = document.getElementById('system-log-scroll');
                  host.scrollTop = 0;
                }""")
                before_scroll = page.evaluate(
                    "() => document.getElementById('system-log-scroll').scrollTop")
                service["record"](message="Scrolled live event")
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Scrolled live event')""", timeout=10000)
                page.wait_for_function(
                    """() => document.getElementById('system-log-pending')?.hidden === false""",
                    timeout=10000)
                after_scroll = page.evaluate(
                    "() => document.getElementById('system-log-scroll').scrollTop")
                assert after_scroll <= before_scroll + 5
                page.locator("#system-log-latest").click()
                page.wait_for_function(
                    """() => {
                      const host = document.getElementById('system-log-scroll');
                      return host.scrollHeight - host.scrollTop - host.clientHeight <= 40;
                    }""", timeout=5000)
                assert page.locator("#system-log-pending").is_hidden()

                # Live follow off/on counts pending for new events.
                page.locator("#system-log-follow").click()
                assert page.locator("#system-log-follow").get_attribute(
                    "aria-pressed") == "false"
                service["record"](message="Follow-off live event")
                page.wait_for_function(
                    """() => document.getElementById('system-log-pending')?.hidden === false""",
                    timeout=10000)
                page.locator("#system-log-follow").click()
                assert page.locator("#system-log-follow").get_attribute(
                    "aria-pressed") == "true"
                assert page.locator("#system-log-pending").is_hidden()

                # Clear visible log only clears browser rows; reload restores stored history.
                _open_log_popover(page, "more").locator(
                    "#system-log-clear").click()
                assert page.locator("#system-log-rows .syslog-row").count() == 0
                assert page.locator("#system-log-empty").is_visible()
                _open_log_popover(page, "more").locator(
                    "#system-log-refresh").click()
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Synthetic system started')""", timeout=10000)

                # Historical loading via Load older.
                rows_before = page.locator("#system-log-rows .syslog-row").count()
                _open_log_popover(page, "more").locator(
                    "#system-log-load-older").click()
                page.wait_for_function(
                    """count => document.querySelectorAll('#system-log-rows .syslog-row').length > count""",
                    arg=rows_before, timeout=10000)
                assert "Bulk historical event 0000" in \
                    page.locator("#system-log-rows").inner_text()

                # Export filtered events (TXT/CSV/JSONL) with UTC timestamps.
                page.locator("#system-log-device").select_option(service["home"].id)
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length > 0""",
                    timeout=10000)
                with page.expect_download(timeout=15000) as txt_download:
                    _open_log_popover(page, "export").locator(
                        "#system-log-export-txt").click()
                txt_text = Path(txt_download.value.path()).read_text()
                assert "Synthetic system started" not in txt_text or "UTC" in txt_text
                assert "+00:00" in txt_text
                with page.expect_download(timeout=15000) as csv_download:
                    _open_log_popover(page, "export").locator(
                        "#system-log-export-csv").click()
                csv_text = Path(csv_download.value.path()).read_text()
                assert csv_text.splitlines()[0].startswith("timestamp_utc,")
                assert "'=SUM(1,1) formula-like message" in csv_text
                with page.expect_download(timeout=15000) as jsonl_download:
                    _open_log_popover(page, "export").locator(
                        "#system-log-export-jsonl").click()
                jsonl_text = Path(jsonl_download.value.path()).read_text()
                records = [json.loads(line) for line in jsonl_text.splitlines() if line]
                assert records and all("timestamp_utc" in item for item in records)
                assert all(item["device_id"] == service["home"].id for item in records)

                # Collapse/resize/full/close and live reception while collapsed.
                height_before = page.locator("#system-log-panel").bounding_box()["height"]
                page.locator("#system-log-resize").focus()
                page.keyboard.press("ArrowUp")
                height_after = page.locator("#system-log-panel").bounding_box()["height"]
                assert height_after > height_before + 5
                page.locator("#system-log-collapse").click()
                assert page.locator("#system-log-panel").get_attribute(
                    "data-collapsed") == "true"
                assert page.locator(".syslog-toolbar").is_hidden()
                count_before = page.locator("#system-log-summary").inner_text()
                service["record"](message="Collapsed live event")
                page.wait_for_function(
                    """before => (document.getElementById('system-log-summary')?.textContent || '')
                      !== before""", arg=count_before, timeout=10000)
                page.locator("#system-log-collapse").click()
                assert page.locator("#system-log-panel").get_attribute(
                    "data-collapsed") == "false"
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Collapsed live event')""", timeout=10000)
                restored_height = page.locator("#system-log-panel").bounding_box()["height"]
                page.locator("#system-log-expand").click()
                assert page.locator("#system-log-panel").get_attribute("data-full") == "true"
                full_box = page.locator("#system-log-panel").bounding_box()
                viewport = page.viewport_size
                assert full_box["width"] >= viewport["width"] - 2
                assert full_box["height"] >= viewport["height"] - 2
                page.keyboard.press("Escape")
                assert page.locator("#system-log-panel").get_attribute("data-full") == "false"
                assert abs(page.locator("#system-log-panel").bounding_box()["height"] -
                           restored_height) < 8
                page.locator("#system-log-close").click()
                assert page.locator("#system-log-panel").is_hidden()
                # Closed panels are not live subscribers: no stream updates or
                # polling occur while closed; opening performs a bounded reload.
                closed_summary = page.locator("#system-log-summary").inner_text()
                service["record"](message="Closed-panel live event")
                page.wait_for_timeout(600)
                assert page.locator("#system-log-summary").inner_text() == \
                    closed_summary
                page.locator("#system-log-open").click()
                page.locator("#system-log-panel").wait_for(state="visible", timeout=5000)
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Closed-panel live event')""", timeout=10000)

                # Read-only storage overview panel is available in the toolbar.
                page.locator("#system-log-storage > summary").click()
                page.wait_for_function(
                    """() => {
                      const text = document.getElementById('system-log-storage-body')?.textContent || '';
                      return ['Measurement DB', 'EMS research DB', 'System Log DB',
                        'Control audit DB', 'Monitored DB footprint', 'WAL / SHM total',
                        'Filesystem available', 'Growth estimate',
                        'Logical data generation', 'Steady-state estimate',
                        'Retention', 'System Log size budget']
                        .every(label => text.includes(label));
                    }""", timeout=10000)
                storage_text = page.locator("#system-log-storage-body").inner_text()
                assert "footprint · main" in storage_text
                assert "50 MB · within budget" in storage_text
                assert "Read-only overview" in storage_text
                assert "No archives, backups or measurement exports" in storage_text
                page.locator("#system-log-storage > summary").click()

                # Existing workspace + Activity Log remain functional (Activity
                # Log is docked in the Log header in compact navigation).
                page.locator("#system-log-close").click()
                assert page.locator("#ac-matrices").is_visible()
                page.locator("#system-log-open").click()
                page.locator("#system-log-panel").wait_for(state="visible", timeout=5000)
                page.locator("#activity-open").click()
                page.locator('[data-drawer="activity"]').wait_for(
                    state="visible", timeout=10000)
                page.locator('[data-drawer="activity"] [data-close]').click()
                page.locator('[data-drawer="activity"]').wait_for(
                    state="hidden", timeout=5000)

                # No audit writes and system-log reads are GET/WS only.
                assert service["audit_path"].read_bytes() == audit_before
                system_requests = [item for item in requests
                                   if "/api/v1/system-log" in item[1] or
                                   "/api/v1/storage/overview" in item[1]]
                assert any("/api/v1/storage/overview" in url
                           for _method, url in system_requests)
                assert system_requests
                assert all(method == "GET" for method, _url in system_requests)
                assert not errors, errors
                page.screenshot(path="/tmp/opencode/system-log-dock.png", full_page=False)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_system_log_themes_keyboard_responsive_and_large_volume(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path, bulk_events=650)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1100, "height": 780})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_log(page, service)
                # Large volume stays bounded and interactive.
                assert page.locator("#system-log-rows .syslog-row").count() <= 2500
                assert page.locator("#system-log-rows .syslog-row").count() > 0
                page.wait_for_function(
                    """() => (document.getElementById('system-log-status')?.textContent || '')
                      .includes('Live follow')""", timeout=10000)
                # All three themes style panel, rows and severity badges with tokens.
                panel_colors = set()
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
                      const panel = document.getElementById('system-log-panel');
                      const warning = document.querySelector(
                        '.syslog-row[data-severity="WARNING"] .syslog-level');
                      const error = document.querySelector(
                        '.syslog-row[data-severity="ERROR"] .syslog-level');
                      const root = getComputedStyle(document.documentElement);
                      return {
                        panelBg: getComputedStyle(panel).backgroundColor,
                        warningColor: warning ? getComputedStyle(warning).color : null,
                        errorColor: error ? getComputedStyle(error).color : null,
                        good: root.getPropertyValue('--good').trim(),
                        danger: root.getPropertyValue('--danger').trim(),
                        warningToken: root.getPropertyValue('--warning').trim(),
                      };
                    }""")
                    assert styles["panelBg"].startswith("rgb(")
                    assert styles["warningColor"] != styles["errorColor"]
                    panel_colors.add(styles["panelBg"])
                assert len(panel_colors) >= 2

                # Keyboard navigation selects a row and opens details.
                row = page.locator("#system-log-rows .syslog-row").last
                row.focus()
                page.keyboard.press("Enter")
                page.locator("#system-log-details").wait_for(
                    state="visible", timeout=5000)
                assert "event details" in page.locator("#system-log-details").inner_text().lower()

                # Full workspace mode via keyboard and Escape restore.
                page.locator("#system-log-expand").focus()
                page.keyboard.press("Enter")
                assert page.locator("#system-log-panel").get_attribute("data-full") == "true"
                page.keyboard.press("Escape")
                assert page.locator("#system-log-panel").get_attribute("data-full") == "false"

                # Narrow responsive viewport remains usable without horizontal overflow.
                page.set_viewport_size({"width": 420, "height": 760})
                page.wait_for_timeout(250)
                metrics = page.evaluate("""() => {
                  const panel = document.getElementById('system-log-panel');
                  const rect = panel.getBoundingClientRect();
                  const toolbar = panel.querySelector('.syslog-toolbar');
                  return {
                    left: rect.left, right: rect.right, width: rect.width,
                    viewport: window.innerWidth,
                    bodyOverflow: document.documentElement.scrollWidth - window.innerWidth,
                    toolbarWidth: toolbar.getBoundingClientRect().width,
                    panelScrollWidth: panel.scrollWidth,
                  };
                }""")
                assert metrics["left"] >= -1
                assert metrics["right"] <= metrics["viewport"] + 1
                assert metrics["bodyOverflow"] <= 1
                assert metrics["toolbarWidth"] <= metrics["width"] + 1
                assert metrics["panelScrollWidth"] <= metrics["width"] + 2
                assert not errors, errors
                page.screenshot(path="/tmp/opencode/system-log-responsive.png", full_page=False)
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_compact_log_preserves_controls_and_navigation(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path, bulk_events=20)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _open_log(page, service)
            for width in (1440, 420):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.locator("#compact-console").count() == 0
                for name in ("monitoring", "tools", "filters", "more", "export"):
                    page.locator(f'[popovertarget="console-{name}"]').click()
                    menu = page.locator(f"#console-{name}")
                    menu.wait_for(state="visible")
                    page.keyboard.press("Escape")
                    menu.wait_for(state="hidden")
                page.locator("#system-log-collapse").click()
                assert not page.locator("#system-log-expand").is_visible()
                page.locator("#system-log-collapse").click()
                page.locator("#system-log-expand").click()
                page.locator("#activity-open").click()
                drawer = page.locator('[data-drawer="activity"]')
                drawer.wait_for(state="visible")
                drawer.locator("[data-close]").click()
                export = _open_log_popover(page, "export")
                assert export.locator("#system-log-export-csv").is_visible()
                page.keyboard.press("Escape")
                export.wait_for(state="hidden")
            assert not errors
            browser.close()
    finally:
        service["stop"]()


def test_system_log_sources_gaps_new_source_filters_and_occurrence_reception_labels(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                _open_log(page, service)
                options = page.locator("#system-log-source option").evaluate_all(
                    "nodes => nodes.map(node => node.value)")
                for source in ("Omarchy local acquisition", "EMS controller",
                               "PCU acquisition", "PCU commissioning", "Serial",
                               "Snapshot", "SSH tunnel", "Viewer"):
                    assert source in options
                sources = page.locator("#system-log-sources")
                assert sources.is_visible()
                assert "Sources" in page.locator(
                    "#system-log-sources-summary").inner_text()
                page.locator("#system-log-sources summary").click()
                body = page.locator("#system-log-sources-body").inner_text()
                assert "Gateway process internal log" in body
                assert "limited history" in body.lower()
                # Close the overlay before interacting with the table beneath it.
                page.locator("#system-log-sources summary").click()
                row = page.locator("#system-log-rows .syslog-row",
                                   has_text="Synthetic system started").first
                row.click()
                details = page.locator("#system-log-details").inner_text()
                assert "Occurrence timestamp (UTC)" in details
                assert "Reception / ingestion timestamp (UTC)" in details
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
