"""Browser regression: exact raw reconstruction vs minute summary display."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from urllib.parse import parse_qs, urlparse

import pytest

from test_history_layers_browser import (  # noqa: F401
    history_service, open_history, select_field,
)


def test_history_browser_distinguishes_exact_reconstruction_and_summary(
        history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "contiguous":
        pytest.skip("display distinction is covered by the contiguous fixture")
    device_id = history_service["device"].id
    # Keep synthetic samples inside the browser's default 2-minute window now
    # that History enforces selected-window filtering on every path.
    base = datetime.now(timezone.utc) - timedelta(seconds=90)
    mode = {"value": "passthrough"}
    legacy_requests = []

    def series_route(route):
        if mode["value"] == "passthrough":
            route.continue_()
            return
        parsed = urlparse(route.request.url)
        query = parse_qs(parsed.query)
        channel = query.get("channel", [""])[0]
        if mode["value"] == "reconstructed":
            samples = [{
                "device_id": device_id, "measurement_id": 7,
                "sequence": 42, "name": channel, "series_id": channel,
                "value": 230.0, "unit": "V", "quality": "fresh_success",
                "outcome": "success", "fresh": True,
                "semantic_status": "provisional",
                "sign_status": "not_applicable",
                "catalogue_id": "sofar_hyd_g3_v06",
                "catalogue_version": "0.6.0",
                "decoder_version": "ari-sofar-decoder/0.1.1",
                "source": "omarchy_raw_reconstruction",
                "block_name": "ac", "block_id": 7, "raw_block_id": 7,
                "raw_address": 0x48D, "raw_words": [2300],
                "raw_word": 2300, "raw_integer": 2300,
                "raw_block_word_count": 62,
                "capability_status": "supported",
                "request_started_at": (base + timedelta(seconds=41)).isoformat(),
                "response_received_at": (base + timedelta(seconds=42)).isoformat(),
                "recorded_at": (base + timedelta(seconds=42)).isoformat(),
                "resolution": "exact_raw_reconstructed",
                "aggregation": "raw_sample",
                "reconstruction_basis": "viewer_decode_of_owned_raw_block",
            }]
            payload = {
                "device_id": device_id, "channel": channel,
                "samples": samples, "has_more": False, "limit": 1200,
                "oldest_id": 7, "newest_id": 7,
                "resolution": "exact_raw_reconstructed",
                "history_source": "omarchy_raw_reconstruction",
                "exact_samples": True,
                "reconstruction": {"channel": channel, "policy": "raw"},
                "failures": {"markers": [], "truncated": False},
            }
        else:
            samples = [{
                "device_id": device_id, "measurement_id": 99,
                "sequence": int(base.timestamp()),
                "name": channel, "value": 50.0, "unit": "Hz",
                "quality": "summary_complete", "outcome": "success",
                "fresh": True, "error_category": None, "error": None,
                "semantic_status": "summary", "sign_status": "summary",
                "catalogue_id": "compact_summaries",
                "catalogue_version": "v2",
                "decoder_version": "summary/2",
                "source": "omarchy_summary", "block_name": "summary",
                "resolution": "minute", "aggregation": "mean",
                "sample_count": 60, "min": 49.9, "max": 50.1,
                "first": 49.9, "last": 50.1,
                "covered_seconds": 60.0, "expected_seconds": 60.0,
                "gap_count": 0, "quality_details": {"bounds_valid": True},
                "recorded_at": base.isoformat(),
                "response_received_at": base.isoformat(),
                "request_started_at": None,
                "min_value": 49.9, "max_value": 50.1,
            }]
            payload = {
                "device_id": device_id, "channel": channel,
                "samples": samples, "has_more": False, "limit": 1200,
                "oldest_id": 99, "newest_id": 99,
                "resolution": "minute", "history_source": "summaries",
                "failures": {"markers": [], "truncated": False},
            }
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(payload))

    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: legacy_requests.append(request.url)
                if "/samples/" in request.url or "/cycles/" in request.url else None)
        page.route("**/history/series*", series_route)
        open_history(page, history_service)

        mode["value"] = "reconstructed"
        select_field(page, "U")
        page.locator(
            "#history-plot circle[data-series=ac_voltage_l1]").first.wait_for(
                timeout=10000)
        scale = page.locator("#chart-scale").inner_text()
        assert "exact raw reconstructed samples" in scale
        assert "summary means" not in scale
        legacy_before = len(legacy_requests)
        page.locator(
            "#history-plot circle[data-series=ac_voltage_l1]").first.dispatch_event("click")
        summary = page.locator("#sample-summary").inner_text()
        assert "Channel: ac_voltage_l1" in summary
        assert "Exact raw reconstruction on Viewer" in summary
        page.locator("#sample-evidence > summary").click()
        details = page.locator("#sample-details").inner_text().lower()
        assert "raw block observation id" in details
        assert "2300" in details
        assert "original words" in details
        # Selecting reconstructed evidence never queries legacy Viewer rows.
        assert len(legacy_requests) == legacy_before

        mode["value"] = "summary"
        select_field(page, "f")
        page.locator(
            "#history-plot circle[data-series=ac_frequency]").first.wait_for(
                timeout=10000)
        scale = page.locator("#chart-scale").inner_text()
        assert "minute summary means" in scale
        assert "not raw samples" in scale
        legacy_before = len(legacy_requests)
        page.locator(
            "#history-plot circle[data-series=ac_frequency]").first.dispatch_event("click")
        summary = page.locator("#sample-summary").inner_text()
        assert "Resolution: minute" in summary
        assert "not a raw sample" in summary
        if not page.locator("#sample-evidence").evaluate("el => el.open"):
            page.locator("#sample-evidence > summary").click()
        details = page.locator("#sample-details").inner_text().lower()
        assert "sample count" in details and "60" in details
        assert "mean" in details
        assert len(legacy_requests) == legacy_before
        assert not errors, errors
        page.close()
        browser.close()
