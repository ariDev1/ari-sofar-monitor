"""Focused browser acceptance for the permanent compact Viewer navigation."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from test_system_log_browser import _open_log, _start_system_log_service


def _drawer(page, name):
    return page.locator(f'[data-drawer="{name}"]')


def _open_popover(page, name):
    toggle = page.locator(f'[popovertarget="console-{name}"]')
    assert toggle.is_visible(), name
    if page.locator(f"#console-{name}").is_hidden():
        toggle.click()
    menu = page.locator(f"#console-{name}")
    menu.wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(40)
    return menu


def _close_drawer(page, name):
    drawer = _drawer(page, name)
    drawer.wait_for(state="visible", timeout=10000)
    drawer.locator("[data-close]").click()
    drawer.wait_for(state="hidden", timeout=5000)


def _assert_all_popovers_in_viewport(page, width, height):
    for name in ("monitoring", "tools", "filters", "more", "export"):
        menu = _open_popover(page, name)
        box = menu.bounding_box()
        assert box is not None, name
        assert box["x"] >= -1, (name, box)
        assert box["y"] >= -1, (name, box)
        assert box["x"] + box["width"] <= width + 1, (name, box)
        assert box["y"] + box["height"] <= height + 1, (name, box)
        page.keyboard.press("Escape")
        menu.wait_for(state="hidden", timeout=5000)


def test_compact_console_navigation_all_controls_and_no_recording(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path, bulk_events=300)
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
                service["record"](
                    message="Observed Passive scheduling block changed: {mode: None → None}",
                    event_type="observed_config_changed", severity="INFO",
                    category="inverter", source="Inverter",
                    device_id=service["home"].id)
                control_messages = [
                    "Physical apply REFUSED_PRECONDITIONS_NOT_SATISFIED",
                    "Physical restore refused; no write transmitted",
                    "Physical write acknowledged and readback verified",
                    "Physical write acknowledged",
                    "Physical apply 0x1105 unverified; no retry",
                    "Physical restore failed; no write transmitted",
                    "Physical command uncertain",
                    "Physical command transmitted",
                    "Physical command requested",
                    "Physical command observed",
                    "Physical restore verified",
                ]
                for index, message in enumerate(control_messages):
                    severity = ("ERROR" if "refused" in message or "failed" in message
                                else "SUCCESS" if "verified" in message or "acknowledged" in message
                                else "WARNING" if "uncertain" in message or "unverified" in message
                                else "INFO")
                    service["record"](
                        message=message, event_type=f"synthetic_control_{index}",
                        severity=severity, category="control", source="Control",
                        device_id=service["home"].id)
                _open_log(page, service)
                page.wait_for_function(
                    """() => (document.getElementById('system-log-status')?.textContent || '')
                      .includes('Live follow')""", timeout=10000)

                # Compact layout is the only interface: no toggle, no old
                # expanded controls, no research recording UI or REC indicator.
                assert page.locator("#compact-console").count() == 0
                assert not page.evaluate(
                    "document.body.classList.contains('compact-console')")
                for removed in ("#research-recording-open",
                                "#research-recording-panel",
                                "#research-recording-indicator",
                                '[data-drawer="research-recording"]'):
                    assert page.locator(removed).count() == 0, removed
                assert page.evaluate(
                    "localStorage.getItem('ari-sofar.compact-console.v1')") is None
                assert page.locator("#system-log-open small").inner_text() == "Log"

                # Main navigation remains exactly the compact menu set.
                nav_keys = page.locator(
                    ".utility-controls > button").evaluate_all(
                        """nodes => nodes.filter(n => n.getClientRects().length > 0)
                          .map(node => node.id ||
                            (node.getAttribute('popovertarget') ??
                             node.dataset.open ?? node.textContent.trim()))""")
                assert nav_keys == [
                    "control-open", "console-monitoring",
                    "system-log-open", "console-tools", "settings",
                    "theme-toggle"], nav_keys
                assert page.locator("#ems-controller-open").is_hidden()
                nav_controls = page.locator(
                    ".utility-controls > button").evaluate_all(
                        """nodes => nodes.filter(n => n.getClientRects().length > 0)
                          .map(node => {
                            const cs = getComputedStyle(node);
                            const rect = node.getBoundingClientRect();
                            const small = node.querySelector('small');
                            const strong = node.querySelector('strong');
                            return {key: node.id ||
                                (node.getAttribute('popovertarget') ??
                                 node.dataset.open ?? node.textContent.trim()),
                              width: Math.round(rect.width),
                              height: Math.round(rect.height),
                              fontFamily: cs.fontFamily, fontSize: cs.fontSize,
                              padding: cs.padding, border: cs.border,
                              smallSize: small ? getComputedStyle(small).fontSize : null,
                              strongSize: strong ? getComputedStyle(strong).fontSize : null,
                              secondary: strong ? strong.textContent : null};
                          })""")
                text_controls = [item for item in nav_controls
                                 if item["key"] != "theme-toggle"]
                assert len(text_controls) == 5
                assert {item["height"] for item in nav_controls} == {36}, nav_controls
                assert len({item["fontFamily"] for item in text_controls}) == 1
                assert len({item["padding"] for item in text_controls}) == 1
                assert len({item["border"] for item in text_controls}) == 1
                assert all(60 <= item["width"] <= 230 for item in text_controls), nav_controls
                control_item = next(item for item in nav_controls
                                    if item["key"] == "control-open")
                group_toggles = [item for item in nav_controls
                                 if item["key"] in ("console-monitoring", "console-tools")]
                assert len(group_toggles) == 2
                assert all(item["smallSize"] == control_item["smallSize"] and
                           item["strongSize"] == control_item["strongSize"] and
                           item["secondary"] for item in group_toggles), group_toggles
                secondary_text = page.evaluate("""() => ({
                  control: document.getElementById('control-summary')?.textContent || '',
                  log: document.getElementById('system-log-summary')?.textContent || '',
                  settings: document.querySelector(
                    'button[data-open="settings"] strong')?.textContent || '',
                  monitoring: document.querySelector(
                    '[popovertarget="console-monitoring"] strong')?.textContent || '',
                  tools: document.querySelector(
                    '[popovertarget="console-tools"] strong')?.textContent || '',
                })""")
                assert all(secondary_text.values()), secondary_text
                assert "Research" not in secondary_text["monitoring"]
                compact_table_font = page.evaluate(
                    "parseFloat(getComputedStyle(document.querySelector('.syslog-table')).fontSize)")
                assert 12 <= compact_table_font <= 13.5, compact_table_font
                assert page.locator(".syslog-head #activity-open").is_visible()

                # Technical event rows are readable while preserving status distinctions.
                compact_messages = page.locator("#system-log-rows .syslog-message").evaluate_all(
                    "nodes => nodes.map(node => node.innerText)")
                assert "Apply refused — Preconditions not satisfied" in compact_messages
                assert "Restoration refused — no command sent" in compact_messages
                assert "Command verified" in compact_messages
                assert "Command acknowledged" in compact_messages
                assert "Apply 0x1105 unverified; no retry" in compact_messages
                assert "Restoration failed; no command sent" in compact_messages
                assert "Command uncertain" in compact_messages
                assert "Command transmitted" in compact_messages
                assert "Command requested" in compact_messages
                assert "Command observed" in compact_messages
                assert "Restoration verified" in compact_messages
                refused_row = page.locator(
                    "#system-log-rows .syslog-row",
                    has_text="Apply refused — Preconditions not satisfied").first
                assert refused_row.get_attribute("data-severity") == "ERROR"
                assert refused_row.locator(".syslog-message").get_attribute("title") == \
                    "Physical apply REFUSED_PRECONDITIONS_NOT_SATISFIED"
                refused_row.click()
                details = page.locator("#system-log-details")
                details.wait_for(state="visible", timeout=5000)
                assert "Physical apply REFUSED_PRECONDITIONS_NOT_SATISFIED" in details.inner_text()
                page.locator("#system-log-details-close").click()

                # Closing Log hides its docked Activity Log entry; opening Log restores it.
                page.locator("#system-log-close").click()
                assert page.locator("#system-log-panel").is_hidden()
                assert page.locator("#system-log-open").is_visible()
                page.locator("#system-log-open").click()
                page.locator("#system-log-panel").wait_for(state="visible", timeout=5000)
                assert page.locator(".syslog-head #activity-open").is_visible()
                # At desktop width the compact log header actions remain on one row.
                ys = page.evaluate("""() => ['#activity-open', '#system-log-collapse',
                  '#system-log-expand', '#system-log-close'].map(s =>
                    Math.round(document.querySelector(s).getBoundingClientRect().y))""")
                assert len(set(ys)) == 1, ys
                for name in ("monitoring", "tools", "filters", "more", "export"):
                    assert page.locator(f'[popovertarget="console-{name}"]').count() == 1

                # All grouped navigation drawers open and close through the native
                # popovers. The CHINT meter entry stays hidden when no meter is
                # configured for any device.
                for menu_name, button_selector, drawer_name in (
                        ("monitoring", '#console-monitoring [data-open="diagnostics"]', "diagnostics"),
                        ("monitoring", '#console-monitoring [data-open="energy-counters"]', "energy-counters"),
                        ("tools", '#console-tools [data-open="raw"]', "raw"),
                        ("tools", '#console-tools [data-open="export"]', "export")):
                    menu = _open_popover(page, menu_name)
                    menu.locator(button_selector.split(" ", 1)[1]).click()
                    _close_drawer(page, drawer_name)
                    assert page.evaluate("document.activeElement?.getAttribute('popovertarget')") == (
                        f"console-{menu_name}")
                monitoring = _open_popover(page, "monitoring")
                assert monitoring.locator('[data-open="meter"]').is_hidden()
                page.keyboard.press("Escape")
                monitoring.wait_for(state="hidden", timeout=5000)

                # Direct header controls and Activity Log inside the Log header remain available.
                page.locator('button[data-open="settings"]').click()
                _close_drawer(page, "settings")
                page.locator("#activity-open").click()
                activity = _drawer(page, "activity")
                activity.wait_for(state="visible", timeout=10000)
                for selector in ("#activity-refresh", "#activity-export-csv",
                                 "#activity-export-jsonl", "#activity-device"):
                    assert activity.locator(selector).is_visible(), selector
                _close_drawer(page, "activity")
                page.locator("#control-open").click()
                assert page.locator("#control-open").get_attribute("aria-expanded") == "true"
                page.locator("#control-open").click()
                assert page.locator("#control-open").get_attribute("aria-expanded") == "false"

                # Footer drawers remain reachable.
                for name in ("device", "catalogue"):
                    page.locator(f'footer [data-open="{name}"]').click()
                    _close_drawer(page, name)

                # Filters (source and time) work from the Filters popover.
                filters = _open_popover(page, "filters")
                filters.locator("#system-log-source").select_option("Solarman")
                page.wait_for_function(
                    """() => {
                      const rows = [...document.querySelectorAll('#system-log-rows .syslog-row')];
                      return rows.length === 1 && rows[0].textContent.includes('Solarman');
                    }""", timeout=10000)
                filters.locator("#system-log-source").select_option("")
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length > 1""",
                    timeout=10000)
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

                # Shortened rows retain the complete original message in title/details,
                # and search still matches the original record text.
                short_row = page.locator("#system-log-rows .syslog-row",
                                         has_text="Select for values").first
                assert "Observed Passive scheduling block changed" in short_row.inner_text()
                assert "{mode: None" not in short_row.inner_text()
                full_text = "Observed Passive scheduling block changed: {mode: None → None}"
                assert short_row.locator(".syslog-message").get_attribute("title") == full_text
                short_row.click()
                details = page.locator("#system-log-details")
                details.wait_for(state="visible", timeout=5000)
                assert full_text in details.inner_text()
                page.locator("#system-log-details-close").click()
                page.locator("#system-log-search").fill("Observed Passive scheduling")
                page.wait_for_function(
                    """() => {
                      const rows = [...document.querySelectorAll('#system-log-rows .syslog-row')];
                      return rows.length === 1 && rows[0].textContent.includes('Select for values');
                    }""", timeout=10000)
                page.locator("#system-log-search").fill("")
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length > 1""",
                    timeout=10000)

                # More: copy, clear visible rows, reload and load older history.
                page.evaluate("""() => {
                  window.__copied = [];
                  Object.defineProperty(navigator, 'clipboard', {
                    configurable: true,
                    value: {writeText: async text => { window.__copied.push(text); }},
                  });
                }""")
                page.locator("#system-log-rows .syslog-row").first.click()
                more = _open_popover(page, "more")
                more.locator("#system-log-copy-event").click()
                page.wait_for_function("() => window.__copied.length === 1", timeout=5000)
                assert json.loads(page.evaluate("() => window.__copied[0]"))["event_type"]

                more = _open_popover(page, "more")
                more.locator("#system-log-clear").click()
                assert page.locator("#system-log-rows .syslog-row").count() == 0
                assert page.locator("#system-log-empty").is_visible()
                more = _open_popover(page, "more")
                more.locator("#system-log-refresh").click()
                page.wait_for_function(
                    """() => document.querySelectorAll('#system-log-rows .syslog-row').length > 0""",
                    timeout=10000)
                rows_before = page.locator("#system-log-rows .syslog-row").count()
                more = _open_popover(page, "more")
                more.locator("#system-log-load-older").click()
                page.wait_for_function(
                    """count => document.querySelectorAll('#system-log-rows .syslog-row').length > count""",
                    arg=rows_before, timeout=10000)

                # Export formats work from the Export popover.
                export = _open_popover(page, "export")
                with page.expect_download(timeout=15000) as csv_download:
                    export.locator("#system-log-export-csv").click()
                csv_text = Path(csv_download.value.path()).read_text()
                assert csv_text.splitlines()[0].startswith("timestamp_utc,")
                assert "Observed Passive scheduling block changed" in csv_text
                assert "{mode: None" in csv_text
                assert "Physical restore refused; no write transmitted" in csv_text
                assert "Physical write acknowledged and readback verified" in csv_text
                export = _open_popover(page, "export")
                with page.expect_download(timeout=15000) as jsonl_download:
                    export.locator("#system-log-export-jsonl").click()
                jsonl_text = Path(jsonl_download.value.path()).read_text()
                assert any("timestamp_utc" in line for line in jsonl_text.splitlines())
                assert "Observed Passive scheduling block changed" in jsonl_text
                assert "{mode: None" in jsonl_text
                assert "Physical restore refused; no write transmitted" in jsonl_text
                assert "Physical write acknowledged and readback verified" in jsonl_text

                # Live updates, pause/resume, pending indicator and normal row controls remain live.
                page.locator("#system-log-pause").click()
                assert "Display paused" in page.locator("#system-log-status").inner_text()
                service["record"](message="Compact live event")
                page.wait_for_function(
                    """() => document.getElementById('system-log-pending')?.hidden === false""",
                    timeout=10000)
                page.locator("#system-log-resume").click()
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Compact live event')""", timeout=10000)
                assert page.locator("#system-log-follow").is_visible()
                assert page.locator("#system-log-latest").is_visible()
                assert page.locator("#system-log-storage").is_visible()

                # Permanent compact layout and ARI/Labor device switching survive reload.
                device_ids = page.locator("#device-select option").evaluate_all(
                    "nodes => nodes.map(node => node.value)")
                assert device_ids == [service["home"].id, service["lab"].id]
                page.reload()
                page.locator("#system-log-open").wait_for(state="visible", timeout=15000)
                assert page.locator("#compact-console").count() == 0
                assert page.locator("#system-log-open small").inner_text() == "Log"
                for device_id in device_ids:
                    page.locator("#device-select").select_option(device_id)
                    page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
                        timeout=15000)
                assert page.locator("#theme-toggle").is_visible()
                assert not [item for item in requests
                            if "/ems/recording" in item[1] or
                            "research-recording" in item[1]]
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()


def test_compact_console_themes_responsive_ari_labor(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path, bulk_events=40)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            try:
                _open_log(page, service)
                page.wait_for_function(
                    """() => (document.getElementById('system-log-status')?.textContent || '')
                      .includes('Live follow')""", timeout=10000)

                # Dark, Light and Instrument themes restyle navigation,
                # popovers and the compact System Log without losing controls.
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
                    menu = _open_popover(page, "monitoring")
                    styles = page.evaluate("""() => {
                      const panel = document.getElementById('system-log-panel');
                      const menu = document.getElementById('console-monitoring');
                      const warning = document.querySelector(
                        '.syslog-row[data-severity="WARNING"] .syslog-level');
                      const error = document.querySelector(
                        '.syslog-row[data-severity="ERROR"] .syslog-level');
                      return {
                        panelBg: getComputedStyle(panel).backgroundColor,
                        menuBg: getComputedStyle(menu).backgroundColor,
                        warningColor: warning ? getComputedStyle(warning).color : null,
                        errorColor: error ? getComputedStyle(error).color : null,
                      };
                    }""")
                    assert styles["panelBg"].startswith("rgb(")
                    assert styles["menuBg"].startswith("rgb(")
                    assert styles["warningColor"] != styles["errorColor"]
                    panel_colors.add(styles["panelBg"])
                    page.keyboard.press("Escape")
                    menu.wait_for(state="hidden", timeout=5000)
                    page.set_viewport_size({"width": 1440, "height": 900})
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(80)
                    page.screenshot(path=f"/tmp/opencode/compact-nav-{theme}.png",
                                    full_page=False)
                    page.locator("#system-log-panel").scroll_into_view_if_needed()
                    page.wait_for_timeout(80)
                    page.screenshot(path=f"/tmp/opencode/compact-log-{theme}.png",
                                    full_page=False)
                assert len(panel_colors) >= 2

                # Required desktop/compact widths plus responsive narrow widths:
                # no overflow, popovers stay on-screen, ARI and Labor remain selectable.
                for width, height in ((1920, 1080), (960, 1080), (1440, 900),
                                      (760, 900), (420, 760)):
                    page.set_viewport_size({"width": width, "height": height})
                    page.wait_for_timeout(120)
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth + 1")
                    assert page.locator("#compact-console").count() == 0
                    assert page.locator("#system-log-open").is_visible()
                    for device_id in (service["home"].id, service["lab"].id):
                        page.locator("#device-select").select_option(device_id)
                        page.wait_for_timeout(60)
                        assert page.evaluate(
                            "document.documentElement.scrollWidth <= window.innerWidth + 1")
                    _assert_all_popovers_in_viewport(page, width, height)
                    _open_popover(page, "monitoring").locator(
                        '[data-open="diagnostics"]').click()
                    _close_drawer(page, "diagnostics")
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(80)
                    compact_metrics = page.evaluate("""() => {
                      const controls = [...document.querySelectorAll(
                        '.utility-controls > button')].filter(n =>
                          n.getClientRects().length > 0);
                      return {
                        heights: [...new Set(controls.map(n =>
                          Math.round(n.getBoundingClientRect().height)))],
                        maxWidth: Math.max(...controls.map(n =>
                          Math.round(n.getBoundingClientRect().width))),
                        fontSize: parseFloat(getComputedStyle(
                          document.querySelector('.syslog-table')).fontSize),
                      };
                    }""")
                    assert compact_metrics["heights"] == [36], (width, compact_metrics)
                    assert compact_metrics["maxWidth"] <= 230, (width, compact_metrics)
                    if width >= 760:
                        assert 12 <= compact_metrics["fontSize"] <= 13.5, (width, compact_metrics)
                    else:
                        assert 10 <= compact_metrics["fontSize"] <= 12.5, (width, compact_metrics)
                    if width in (1920, 960, 760, 420):
                        page.screenshot(path=f"/tmp/opencode/compact-nav-{width}.png",
                                        full_page=False)
                    page.locator("#system-log-panel").scroll_into_view_if_needed()
                    assert page.locator("#system-log-pause").is_visible()
                    assert page.locator("#system-log-search").is_visible()
                    assert page.locator("#system-log-storage").is_visible()
                    if width in (1920, 960, 760, 420):
                        page.wait_for_timeout(80)
                        page.screenshot(path=f"/tmp/opencode/compact-log-{width}.png",
                                        full_page=False)
                    if width == 420:
                        page.screenshot(path="/tmp/opencode/compact-responsive.png",
                                        full_page=False)
                assert not errors, errors
            finally:
                page.close()
                context.close()
                browser.close()
    finally:
        service["stop"]()
