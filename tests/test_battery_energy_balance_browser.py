"""Browser acceptance for the Battery Energy Balance panel."""
from __future__ import annotations

import json

import pytest

from test_workspace_browser import open_viewer, workspace_service  # noqa: F401


def _payload(window_s=3600):
    return {
        "contract": "battery_energy_balance_v1",
        "read_only": True,
        "physical_write_capability": False,
        "additional_modbus_requests": False,
        "device_id": "inverter_history",
        "window": {
            "start": "2026-12-26T11:00:00+00:00",
            "end": "2026-12-26T12:00:00+00:00",
            "duration_s": float(window_s), "resolution": "minute",
        },
        "source": {"snapshot": "omarchy_ram_snapshot",
                   "history": "omarchy_compact_summaries"},
        "instantaneous": {
            "inverter_reported_battery_power_w": {
                "value": 120.5, "unit": "W", "available": True,
                "reason": None, "timestamp": "2026-12-26T12:00:00+00:00",
                "formula": "battery1_power (0x0606)", "freshness": "live"},
            "inverter_calculated_battery_vi_w": {
                "value": 118.2, "unit": "W", "available": True,
                "reason": None, "timestamp": "2026-12-26T12:00:00+00:00",
                "formula": "battery1_voltage × battery1_current"},
            "pcu_1_low_side_power_w": {
                "value": 40.0, "unit": "W", "available": True,
                "reason": None, "timestamp": "2026-12-26T12:00:00+00:00",
                "formula": "pcu low-side power 0x602F"},
            "pcu_1_calculated_lv_vi_w": {
                "value": 5.33, "unit": "W", "available": True,
                "reason": None, "timestamp": "2026-12-26T12:00:00+00:00"},
            "pcu_2_low_side_power_w": {
                "value": None, "unit": "W", "available": False,
                "reason": "module_not_fresh"},
            "pcu_2_calculated_lv_vi_w": {
                "value": None, "unit": "W", "available": False,
                "reason": "module_not_fresh"},
            "combined_pcu_low_side_power_w": {
                "value": None, "unit": "W", "available": False,
                "reason": "pcu2:module_not_fresh"},
            "combined_calculated_lv_vi_w": {
                "value": None, "unit": "W", "available": False,
                "reason": "pcu2:module_not_fresh"},
            "apparent_power_residual_w": {
                "value": None, "unit": "W", "available": False,
                "reason": "pcu2:module_not_fresh",
                "interpretation": "apparent residual only; not conversion loss, efficiency or excess energy"},
        },
        "energy": {
            "integrated_inverter_battery_net_wh": {
                "value": 12.34, "unit": "Wh", "available": True,
                "reason": None, "timestamp": "2026-12-26T12:00:00+00:00",
                "coverage_fraction": 0.98, "gap_count": 0,
                "freshness": "integrated_summary",
                "formula": "net integrated battery1_power Wh delta",
                "integration_basis": "aligned same-bucket deltas"},
            "integrated_pcu_1_lv_net_wh": {
                "value": 2.5, "unit": "Wh", "available": True,
                "reason": None, "timestamp": "2026-12-26T12:00:00+00:00",
                "coverage_fraction": 0.95, "gap_count": 0},
            "integrated_pcu_2_lv_net_wh": {
                "value": None, "unit": "Wh", "available": False,
                "reason": "history_unavailable:integrated_pcu_2_lv_net_wh"},
            "combined_pcu_lv_net_wh": {
                "value": None, "unit": "Wh", "available": False,
                "reason": "history_unavailable:integrated_pcu_2_lv_net_wh"},
            "apparent_energy_residual_wh": {
                "value": None, "unit": "Wh", "available": False,
                "reason": "history_unavailable:integrated_pcu_2_lv_net_wh",
                "interpretation": "apparent energy residual only; not confirmed conversion loss, efficiency or excess energy"},
            "soc_change_pp": {
                "value": 1.24, "unit": "pp", "available": True,
                "reason": None, "coverage_fraction": 0.96,
                "first_value": 70.0, "last_value": 71.24,
                "formula": "battery1_soc(last) − battery1_soc(first)"},
        },
        "limitations": [
            "Apparent power and energy residuals are descriptive differences only; they are not confirmed conversion losses, efficiency or excess energy.",
        ],
    }


def test_battery_energy_balance_panel_values_unavailable_windows_themes_responsive(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)

        def balance_route(route):
            requests.append(route.request.url)
            width = 900 if "window_s=900" in route.request.url else (
                21600 if "window_s=21600" in route.request.url else 3600)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(_payload(width)))

        page.route("**/battery-energy-balance*", balance_route)
        open_viewer(page, workspace_service, theme=None)
        panel = page.locator('[data-workspace-panel="battery-energy-balance"]')
        assert panel.is_visible()
        # Right column beneath the existing Battery panel.
        layout = page.evaluate("""() => {
          const battery = document.querySelector('[data-workspace-panel="battery"]');
          const balance = document.querySelector('[data-workspace-panel="battery-energy-balance"]');
          return {
            sameColumn: battery.parentElement === balance.parentElement,
            below: balance.getBoundingClientRect().top >= battery.getBoundingClientRect().bottom - 1,
            column: [...battery.parentElement.classList].join(' '),
          };
        }""")
        assert layout["sameColumn"] and layout["below"]
        assert "dc-column-right" in layout["column"]
        balance = page.locator("#battery-energy-balance")
        def row(key):
            return balance.locator(f'[data-energy-balance-key="{key}"]')
        for key, text in (
                ("inverter_reported_battery_power_w", "120.5"),
                ("inverter_calculated_battery_vi_w", "118.20"),
                ("pcu_1_low_side_power_w", "40.0"),
                ("pcu_1_calculated_lv_vi_w", "5.33"),
                ("integrated_inverter_battery_net_wh", "12.34"),
                ("integrated_pcu_1_lv_net_wh", "2.50"),
                ("soc_change_pp", "+1.24")):
            assert row(key).locator("strong").inner_text() == text
            assert row(key).locator("td").get_attribute("data-available") == "true"
        # Unavailable combined/residual values are explicit em dashes.
        for key in ("pcu_2_low_side_power_w", "combined_pcu_low_side_power_w",
                    "apparent_power_residual_w",
                    "combined_pcu_lv_net_wh", "apparent_energy_residual_wh"):
            cell = row(key).locator("td")
            assert cell.locator("strong").inner_text() == "—"
            assert cell.get_attribute("data-available") == "false"
            assert cell.get_attribute("data-reason")
        note_locator = balance.locator(".energy-balance-note")
        note = note_locator.inner_text().lower()
        assert "not confirmed conversion losses" in note
        assert "efficiency" in note and "no additional modbus requests" in note
        assert note_locator.evaluate("e => e.tagName === 'DETAILS' && !e.open")
        # Power and energy tables share the panel width side by side.
        assert page.locator("#battery-energy-balance").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length") == 2
        # Meaningful window selection triggers the read-only endpoint.
        select = balance.locator("[data-energy-window]")
        assert select.locator("option").all_inner_texts() == [
            "15 minutes", "1 hour", "6 hours", "24 hours"]
        select.select_option("21600")
        page.wait_for_timeout(400)
        assert any("window_s=21600" in url for url in requests)
        assert "6 hours" in select.locator("option:checked").inner_text()
        # All themes style the new panel via theme tokens and remain responsive.
        theme_styles = {}
        for theme in ("dark", "light", "instrument"):
            page.evaluate("""theme => { localStorage.setItem('ari-sofar-viewer-theme', theme); }""", theme)
            page.reload(wait_until="domcontentloaded")
            page.locator("#footer-cycle").get_by_text("Received", exact=False).wait_for(
                timeout=20000)
            page.locator("#battery-energy-balance [data-energy-balance-key]").first.wait_for(
                timeout=15000)
            theme_styles[theme] = page.evaluate("""() => {
              const th = document.querySelector('#battery-energy-balance tbody th');
              const panel = document.querySelector('[data-workspace-panel="battery-energy-balance"]');
              return {color: getComputedStyle(th).color,
                      bg: getComputedStyle(panel).backgroundColor,
                      overflow: panel.scrollWidth - panel.clientWidth};
            }""")
            assert theme_styles[theme]["overflow"] <= 2
        assert len({style["bg"] for style in theme_styles.values()}) >= 2
        for width in (1200, 960, 720):
            page.set_viewport_size({"width": width, "height": 1000})
            page.wait_for_timeout(150)
            overflow = page.evaluate("""() => {
              const panel = document.querySelector('[data-workspace-panel="battery-energy-balance"]');
              const table = document.querySelector('#battery-energy-balance table');
              return {panel: panel.scrollWidth - panel.clientWidth,
                      table: table.scrollWidth - table.clientWidth,
                      columns: getComputedStyle(
                        document.querySelector('#battery-energy-balance'))
                        .gridTemplateColumns.split(' ').length};
            }""")
            assert overflow["panel"] <= 2, (width, overflow)
            assert overflow["table"] <= 2, (width, overflow)
            assert overflow["columns"] == (1 if width <= 760 else 2), (width, overflow)
        assert not errors, errors
        page.close()
        browser.close()
