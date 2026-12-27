"""Focused browser regression: expandable measurement sections survive refreshes.

Synthetic fixture only; no device, database or controller access.
"""
from __future__ import annotations

import json
import time

import pytest

from test_browser import browser_service  # noqa: F401


def _metadata_value(value, unit, register, at="2026-12-27T12:00:00+00:00"):
    return {"value": value, "unit": unit, "observed_at": at, "register": register,
            "raw_words": [1], "snapshot_id": "synthetic-refresh",
            "catalogue_id": "synthetic", "catalogue_version": "1",
            "decoder_version": "1", "validation_status": "documented_unverified"}


def _patch_device_metadata(route):
    response = route.fetch()
    body = response.json()
    at = "2026-12-27T12:00:00+00:00"
    for device in body.get("devices", []):
        device["discovery"] = {
            "refresh_state": "completed",
            "attempt": {"completed_at": at, "started_at": at,
                        "discovery_status": "completed"},
            "values": {
                "bms_manufacturer": _metadata_value("SYNTH-BMS", "text", 0x9007, at),
                "bms_version": _metadata_value(10033, "raw", 0x900B, at),
                "bms_pack_layout": _metadata_value(513, "raw", 0x900D, at),
                "bms_alarms": _metadata_value(1 << 28, "bitmask", 0x9016, at),
                "battery_cycle_count": _metadata_value(12, "cycle", 0x060A, at),
                "battery_configured_capacity_ah": _metadata_value(200, "Ah", 0x104F, at),
                "battery_rated_voltage": _metadata_value(450, "V", 0x1050, at),
            },
        }
        device["bms_status"] = {
            "firmware": {"firmware": "V010033", "raw_version_code": 10033,
                         "thresholds": {"activation_threshold_c": 5.0,
                                        "release_threshold_c": 10.9}},
            "dynamic_current_limits": {"charge_limit_a": 2.66,
                                        "discharge_limit_a": 13.33},
            "equivalent_power": {"battery_voltage_v": 400.20000000000005,
                                 "charge": {"current_limit_a": 2.66,
                                            "raw_product_w": 1064.532,
                                            "conservative_power_limit_w": 958.0788}},
            "temperature": {"battery_temperature_c": 8.0},
        }
        device["battery_capacity_inferred"] = {
            "nominal_kwh": 10.24, "derivation": "2 groups × 1 pack × 5.12 kWh",
            "limitations": "nominal, not usable", "sources": ["datasheet"],
            "freshness": {"state": "current"},
        }
    route.fulfill(status=response.status, content_type="application/json",
                  body=json.dumps(body))


def _wait_for_latest_calls(page, calls, target, timeout=15.0):
    deadline = time.monotonic() + timeout
    while calls["latest"] < target and time.monotonic() < deadline:
        page.wait_for_timeout(200)
    assert calls["latest"] >= target, calls["latest"]


def test_battery_information_details_preserve_state_across_live_refreshes(
        browser_service):  # noqa: F811
    playwright = pytest.importorskip("playwright.sync_api")
    calls = {"latest": 0}

    def latest_route(route):
        calls["latest"] += 1
        response = route.fetch()
        body = response.json()
        voltage = 401.0 + (calls["latest"] % 10) * 0.1
        for measurement in body.get("measurements", []):
            if measurement.get("name") == "battery1_voltage":
                measurement["value"] = voltage
                measurement["fresh"] = True
                measurement["freshness"] = "live"
                measurement["response_received_at"] = "2026-12-27T12:00:00+00:00"
        route.fulfill(status=response.status, content_type="application/json",
                      body=json.dumps(body))

    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.route("**/api/v1/devices", _patch_device_metadata)
        page.route("**/latest", latest_route)
        page.add_init_script(
            "try{localStorage.setItem('ari-sofar-viewer-theme','instrument')}catch(e){}")
        page.goto(browser_service)
        page.locator("#history-plot circle").first.wait_for(timeout=20000)
        page.locator("#battery-measurements .battery-details").wait_for(timeout=15000)
        page.wait_for_timeout(500)

        # Open Battery information and both nested disclosures via user clicks.
        page.locator(".battery-details > summary").click()
        capacity = page.locator(".battery-capacity-note")
        diagnostics = page.locator(".battery-diagnostics")
        capacity.locator("summary").click()
        diagnostics.locator("summary").click()
        assert capacity.evaluate("e => e.open") is True
        assert diagnostics.evaluate("e => e.open") is True
        # Other dashboard expandable sections are also open and must survive.
        page.locator(".internal-technical > summary").click()
        page.locator(".pq-evidence > summary").click()
        assert page.locator(".internal-technical").evaluate("e => e.open") is True
        assert page.locator(".pq-evidence").evaluate("e => e.open") is True
        columns = page.locator(".battery-info").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length")
        assert columns >= 2, columns

        page.evaluate("""() => {
          const details = document.querySelector('.battery-details');
          const box = details.getBoundingClientRect();
          window.scrollTo(0, Math.max(0, window.scrollY + box.top - 120));
        }""")
        page.wait_for_timeout(200)
        scroll_before = page.evaluate("window.scrollY")
        assert scroll_before > 0
        start = calls["latest"]

        # Two independent automatic fallback refresh cycles (~5 s each).
        _wait_for_latest_calls(page, calls, start + 2)
        page.wait_for_timeout(400)
        assert capacity.evaluate("e => e.open") is True
        assert diagnostics.evaluate("e => e.open") is True
        assert page.locator(".battery-details").evaluate("e => e.open") is True
        assert page.locator(".internal-technical").evaluate("e => e.open") is True
        assert page.locator(".pq-evidence").evaluate("e => e.open") is True
        assert abs(page.evaluate("window.scrollY") - scroll_before) <= 1
        assert page.locator(".battery-info").evaluate(
            "e => e.scrollWidth <= e.clientWidth + 1")

        # The refreshed value is rendered while both sections stay open.
        expected_text = f"{401.0 + (calls['latest'] % 10) * 0.1:.1f}"
        assert page.locator(
            '#battery-measurements [data-channel="battery1_voltage"] strong'
        ).inner_text() == expected_text

        # Explicitly close only Register diagnostics; preserve the sibling
        # section independently across one more automatic refresh.
        diagnostics.locator("summary").click()
        assert diagnostics.evaluate("e => e.open") is False
        scroll_after_close = page.evaluate("window.scrollY")
        start = calls["latest"]
        _wait_for_latest_calls(page, calls, start + 1)
        page.wait_for_timeout(400)
        assert capacity.evaluate("e => e.open") is True
        assert diagnostics.evaluate("e => e.open") is False
        assert page.locator(".battery-details").evaluate("e => e.open") is True
        assert abs(page.evaluate("window.scrollY") - scroll_after_close) <= 1
        assert page.locator(".battery-info").evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length") >= 2
        assert not errors, errors
        page.close()
        browser.close()
