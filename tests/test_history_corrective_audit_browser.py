"""Focused browser regressions for History missing values and session recovery."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qs, urlparse

import pytest

from test_history_layers_browser import history_service, open_history  # noqa: F401

FRONTEND = Path(__file__).resolve().parents[1] / "src/ari_sofar/web/frontend"


def _serve_frontend(route):
    request_url = route.request.url
    if request_url in ("http://localhost/", "http://localhost"):
        html = re.sub(r"<script.*?</script>", "", (FRONTEND / "index.html").read_text())
        route.fulfill(content_type="text/html", body=html)
        return
    parsed = urlparse(request_url)
    relative = parsed.path[len("/static/"):] if parsed.path.startswith("/static/") else ""
    candidate = FRONTEND / relative
    if relative and candidate.is_file():
        route.fulfill(path=candidate)
    else:
        route.abort()


def _render_fixture(page, values, *, window_seconds=3600, trace=True,
                    trend=False, samples=True):
    return page.evaluate(
        """async ({values, windowSeconds, trace, trend, samples}) => {
          const history = await import('/static/js/history.js');
          history.setupHistory();
          const {state} = history;
          const epoch = Date.UTC(2027, 0, 1);
          document.getElementById('history-window').value = String(windowSeconds);
          state.deviceId = 'fixture';
          state.group = 'ac'; state.location = 'inverter'; state.field = 'U';
          state.series = [{phase: 'l1', channel: 'test_l1', unit: 'W'}];
          state.visible = new Set(['l1']);
          state.paused = false; state.follow = true; state.pinned = false;
          state.end = new Date(epoch + windowSeconds * 1000).toISOString();
          state.pollInterval = 1;
          state.layerSamples = samples; state.layerTrace = trace;
          state.layerTrend = trend; state.trendWindow = 15;
          state.trendMethod = 'mean';
          state.failures = new Map(); state.historyErrors = new Map();
          state.historyUnavailable = new Map();
          state.historyResolutions = new Map([['test_l1', 'minute']]);
          state.historySessions = new Map([['test_l1', 'fixture-session']]);
          state.historySources = new Map([['test_l1', 'summaries']]);
          state.reconstructionNotes = new Map();
          state.selected = null; state.selectedEvidence = null;
          state.generation += 1;
          const points = values.map((value, index) => {
            const at = new Date(epoch + (index + 1) * 1000).toISOString();
            const missing = value === null;
            return {
              device_id: 'fixture', measurement_id: index + 1,
              cycle_id: index, block_id: 0, name: 'test_l1',
              series_id: 'test_l1', phase: 'l1', unit: 'W', value,
              quality: missing ? 'communication_error' : 'fresh_success',
              outcome: missing ? 'communication_error' : 'success',
              fresh: !missing,
              error_category: missing ? 'transport_timeout' : null,
              error: missing ? 'synthetic timeout' : null,
              capability_status: 'supported',
              response_received_at: at, observed_at: at, recorded_at: at,
              source: 'omarchy_raw_reconstruction',
              catalogue_id: 'synthetic', catalogue_version: '1',
              decoder_version: 'fixture-decoder/1', block_name: 'ac',
              raw_block_id: index + 1, raw_address: 0x48D, raw_words: [1],
              semantic_status: 'provisional',
              sign_status: 'not_applicable',
            };
          });
          state.pages = new Map([['test_l1', points]]);
          state.samples = points;
          window.__historyStarted = performance.now();
          history.renderPlot();
          return true;
        }""", {
            "values": values, "windowSeconds": window_seconds,
            "trace": trace, "trend": trend, "samples": samples,
        })


def test_history_missing_measurements_do_not_render_as_zero():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", _serve_frontend)
        try:
            page.goto("http://localhost/")
            _render_fixture(page, [100, 100, 100, None, 100, 100, 100],
                            trend=True)
            assert page.locator("#history-plot .history-sample-point").count() == 6
            assert page.locator("#history-plot .history-missing-measurement").count() == 1
            trace = page.locator(".history-signal-trace").first
            assert trace.get_attribute("data-segments") == "2"
            assert trace.get_attribute("d").count("M ") == 2
            trend = page.locator(".history-trend").first
            assert trend.count() == 1
            assert trend.get_attribute("d").count("M ") == 2
            assert page.evaluate(
                "import('/static/js/history.js').then(h => h.state.samples.length)"
            ) == 7
            svg = page.locator("#history-plot")
            plot_top = float(svg.get_attribute("data-plot-top"))
            cys = [float(value) for value in page.locator(
                "#history-plot .history-sample-point").evaluate_all(
                "nodes => nodes.map(n => n.getAttribute('cy'))")]
            assert len(cys) == 6
            assert max(cys) - min(cys) < 1.0
            # Null was excluded from scaling; value 100 is not pinned to plotTop
            # by an invented zero in the data.
            assert min(cys) > plot_top + 10
            # Missing evidence stays inspectable and never displays as 0 W.
            page.locator(".history-missing-measurement").first.dispatch_event("click")
            page.wait_for_function(
                "() => document.getElementById('sample-summary')?.textContent?.includes('—')")
            summary = page.locator("#sample-summary").inner_text()
            assert "—" in summary and "0.00" not in summary and "0 W" not in summary
            if not page.locator("#sample-evidence").evaluate("el => el.open"):
                page.locator("#sample-evidence > summary").click()
            details = page.locator("#sample-details").inner_text()
            assert "communication_error" in details
            assert "transport_timeout" in details
            assert "synthetic timeout" in details
            # A genuine measured zero is still plotted as a real point.
            _render_fixture(page, [100, 0, 100], trend=False)
            assert page.locator("#history-plot .history-sample-point").count() == 3
            assert page.locator("#history-plot .history-missing-measurement").count() == 0
            zero_trace = page.locator(".history-signal-trace").first
            assert zero_trace.get_attribute("data-segments") == "1"
            assert "H " in zero_trace.get_attribute("d")
            zero_cys = {float(value) for value in page.locator(
                "#history-plot .history-sample-point").evaluate_all(
                "nodes => nodes.map(n => n.getAttribute('cy'))")}
            assert len(zero_cys) == 2
            assert page.locator("#history-plot text").all_inner_texts()
            assert not errors, errors
        finally:
            browser.close()


def test_history_dense_worker_skips_missing_values_and_keeps_evidence():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", _serve_frontend)
        try:
            page.goto("http://localhost/")
            values = [100] * 1200
            values[600] = None
            _render_fixture(page, values, trace=True, trend=True, samples=False)
            page.wait_for_function(
                "() => { const c = document.querySelector('#history-plot canvas');"
                " return c && c.width > 300; }", timeout=5000)
            assert page.locator("#history-plot .history-missing-measurement").count() == 1
            assert page.evaluate(
                "import('/static/js/history.js').then(h => h.state.samples.length)"
            ) == 1200
            assert page.evaluate(
                "import('/static/js/history.js').then(h => h.state.samples[600].value)"
            ) is None
            # Missing point must not be converted to a NaN/zero entry in the
            # Float64Array transfer; the worker skips it and breaks the trace.
            pixel = page.evaluate("""() => {
              const svg = document.querySelector('#history-plot');
              const canvas = svg.querySelector('canvas');
              const d = svg.dataset;
              const start = Date.UTC(2027, 0, 1);
              const end = start + 3600 * 1000;
              const missingTime = start + 601 * 1000;
              const x = +d.plotLeft +
                (missingTime - start) / (end - start) * +d.plotWidth;
              const scale = canvas.width / +d.viewWidth;
              const ctx = canvas.getContext('2d');
              const left = Math.max(0, Math.round((x - 3) * scale));
              const width = Math.max(1, Math.round(6 * scale));
              const plotBottom = +d.plotTop + +d.plotHeight;
              const top = Math.max(0, Math.round((plotBottom - 20) * scale));
              const height = Math.max(1, Math.round(18 * scale));
              const data = ctx.getImageData(left, top, width, height).data;
              let alpha = 0;
              for (let i = 3; i < data.length; i += 4) alpha = Math.max(alpha, data[i]);
              return alpha;
            }""")
            assert pixel == 0, f"missing measurement drew at zero: alpha={pixel}"
            page.locator(".history-missing-measurement").first.dispatch_event("click")
            page.wait_for_function(
                "() => document.getElementById('sample-summary')?.textContent?.includes('—')")
            assert "0.00" not in page.locator("#sample-summary").inner_text()
            assert not errors, errors
        finally:
            browser.close()


def test_history_browser_preserves_session_through_failure_and_resets_cursor(
        history_service):
    playwright = pytest.importorskip("playwright.sync_api")
    if history_service["layout"] != "contiguous":
        pytest.skip("session recovery uses the contiguous fixture")
    device_id = history_service["device"].id
    mode = {"value": "initial"}
    requests = []

    def sample(channel, measurement_id, value, at):
        at_iso = at.isoformat()
        return {
            "device_id": device_id, "measurement_id": measurement_id,
            "cycle_id": measurement_id, "block_id": 0, "name": channel,
            "series_id": channel, "value": value, "unit": "W",
            "quality": "fresh_success", "outcome": "success", "fresh": True,
            "error_category": None, "error": None, "source": "omarchy_summary",
            "catalogue_id": "synthetic", "catalogue_version": "1",
            "decoder_version": "fixture-decoder/1",
            "response_received_at": at_iso, "observed_at": at_iso,
            "recorded_at": at_iso,
        }

    def payload(channel, end, query, rows, *, session="session-A",
                resolution="minute", history_source="summaries"):
        return {
            "device_id": device_id, "channel": channel,
            "samples": rows, "has_more": False, "limit": 1200,
            "oldest_id": rows[0]["measurement_id"] if rows else None,
            "newest_id": rows[-1]["measurement_id"] if rows else None,
            "next_after": None, "next_cursor": None,
            "resolution": resolution, "history_source": history_source,
            "history_session": session,
            "failures": {"markers": [], "truncated": False},
            "window": {"requested_start": query.get("start", [""])[0],
                       "requested_end": query.get("end", [""])[0]},
            "retention": {"mode": "summaries"},
            "storage": {"mode": "summaries"},
        }

    def series_route(route):
        parsed = urlparse(route.request.url)
        query = parse_qs(parsed.query)
        channel = query.get("channel", [""])[0]
        after = query.get("after", [None])[0]
        requests.append({"channel": channel, "after": after,
                         "url": route.request.url})
        if mode["value"] == "fail":
            route.fulfill(status=503, content_type="application/json",
                          body=json.dumps({
                              "device_id": device_id, "channel": channel,
                              "error_category": "snapshot_unavailable",
                              "error": "synthetic owner unavailable",
                              "samples": []}))
            return
        end = datetime.fromisoformat(
            query.get("end", [datetime.now(timezone.utc).isoformat()])[0]
        )
        if mode["value"] == "initial":
            rows = [sample(channel, 100, 10.0, end - timedelta(seconds=1))]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(payload(channel, end, query, rows)))
        elif mode["value"] == "new_session":
            rows = [sample(channel, 1, 20.0, end - timedelta(seconds=1))]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(payload(
                              channel, end, query, rows, session="session-B")))
        elif mode["value"] == "resolution":
            rows = [sample(channel, 2, 30.0, end - timedelta(seconds=1))]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(payload(
                              channel, end, query, rows, session="session-B",
                              resolution="hour")))
        elif mode["value"] == "window":
            rows = [
                sample(channel, 3, 40.0, end - timedelta(seconds=1)),
                sample(channel, 4, 999.0, end + timedelta(hours=1)),
            ]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(payload(
                              channel, end, query, rows, session="session-B",
                              resolution="hour")))
        else:
            raise AssertionError(mode["value"])

    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/history/series*", series_route)
        try:
            open_history(page, history_service)
            channel = page.evaluate(
                "import('/static/js/history.js').then(h => h.state.series[0].channel)")

            # Initial success establishes session A and cursor 100.
            assert page.evaluate(
                "import('/static/js/history.js').then(h => "
                "h.state.historySessions.get(h.state.series[0].channel))"
            ) == "session-A"
            assert page.evaluate(
                "import('/static/js/history.js').then(h => "
                "h.state.pages.get(h.state.series[0].channel)[0].value)"
            ) == 10.0

            # A communication failure preserves previous samples AND session.
            mode["value"] = "fail"
            requests.clear()
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_function(
                """async () => {
                  const h = await import('/static/js/history.js');
                  return h.state.historyErrors.has(h.state.series[0].channel);
                }""")
            assert any(req["channel"] == channel and req["after"] == "100"
                       for req in requests)
            assert page.evaluate(
                "import('/static/js/history.js').then(h => "
                "h.state.historySessions.get(h.state.series[0].channel))"
            ) == "session-A"
            assert page.evaluate(
                "import('/static/js/history.js').then(h => "
                "h.state.pages.get(h.state.series[0].channel)[0].value)"
            ) == 10.0

            # New owner session has lower IDs: the obsolete cursor must be
            # invalidated and the full window reloaded instead of returning empty.
            mode["value"] = "new_session"
            requests.clear()
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_function(
                """async () => {
                  const h = await import('/static/js/history.js');
                  const c = h.state.series[0].channel;
                  return h.state.historySessions.get(c) === 'session-B' &&
                    h.state.pages.get(c)?.[0]?.value === 20;
                }""")
            channel_requests = [req for req in requests if req["channel"] == channel]
            assert any(req["after"] == "100" for req in channel_requests)
            assert any(req["after"] is None for req in channel_requests)
            assert page.evaluate(
                "import('/static/js/history.js').then(h => "
                "h.state.historyErrors.size)"
            ) == 0

            # Resolution change also invalidates the cursor and reloads.
            mode["value"] = "resolution"
            requests.clear()
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_function(
                """async () => {
                  const h = await import('/static/js/history.js');
                  const c = h.state.series[0].channel;
                  return h.state.historyResolutions.get(c) === 'hour' &&
                    h.state.pages.get(c)?.[0]?.value === 30;
                }""")
            channel_requests = [req for req in requests if req["channel"] == channel]
            assert any(req["after"] == "1" for req in channel_requests)
            assert any(req["after"] is None for req in channel_requests)

            # Samples outside the selected window are excluded from the page.
            mode["value"] = "window"
            requests.clear()
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_function(
                """async () => {
                  const h = await import('/static/js/history.js');
                  const c = h.state.series[0].channel;
                  return (h.state.pages.get(c) || []).some(s => s.value === 40);
                }""")
            values = page.evaluate(
                "import('/static/js/history.js').then(h => "
                "h.state.pages.get(h.state.series[0].channel).map(s => s.value))")
            assert 40.0 in values and 999.0 not in values
            assert not errors, errors
        finally:
            browser.close()


def test_history_mixed_resolution_is_identified_per_series():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        legacy_requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: legacy_requests.append(request.url)
                if "/samples/" in request.url or "/cycles/" in request.url else None)
        page.route("**/*", _serve_frontend)
        try:
            page.goto("http://localhost/")
            result = page.evaluate("""async () => {
              const history = await import('/static/js/history.js');
              history.setupHistory();
              const {state} = history;
              const epoch = Date.UTC(2027, 0, 1);
              document.getElementById('history-window').value = '3600';
              state.deviceId = 'fixture'; state.group = 'ac';
              state.location = 'inverter'; state.field = 'P';
              state.series = [
                {phase: 'l1', channel: 'inverter_active_power_l1', unit: 'W'},
                {phase: 'total', channel: 'inverter_active_power_total', unit: 'W'},
              ];
              state.visible = new Set(['l1', 'total']);
              state.paused = false; state.follow = false; state.pinned = false;
              state.end = new Date(epoch + 3600 * 1000).toISOString();
              state.pollInterval = 1;
              state.layerSamples = true; state.layerTrace = true;
              state.layerTrend = false;
              state.failures = new Map(); state.historyErrors = new Map();
              state.historyUnavailable = new Map();
              state.historyResolutions = new Map([
                ['inverter_active_power_l1', 'exact_raw_reconstructed'],
                ['inverter_active_power_total', 'minute'],
              ]);
              state.historySessions = new Map([
                ['inverter_active_power_l1', 'owner-session-1'],
                ['inverter_active_power_total', 'owner-session-1'],
              ]);
              state.historySources = new Map([
                ['inverter_active_power_l1', 'omarchy_raw_reconstruction'],
                ['inverter_active_power_total', 'summaries'],
              ]);
              state.reconstructionNotes = new Map();
              state.selected = null; state.selectedEvidence = null;
              const raw = Array.from({length: 3}, (_, index) => {
                const at = new Date(epoch + (index + 1) * 1000).toISOString();
                return {
                  device_id: 'fixture', measurement_id: 10 + index,
                  sequence: 10 + index, block_id: 10 + index,
                  raw_block_id: 10 + index, cycle_id: 10 + index,
                  name: 'inverter_active_power_l1',
                  series_id: 'inverter_active_power_l1', phase: 'l1',
                  unit: 'W', value: 100 + index,
                  quality: 'fresh_success', outcome: 'success', fresh: true,
                  error_category: null, error: null,
                  capability_status: 'supported',
                  response_received_at: at, recorded_at: at,
                  source: 'omarchy_raw_reconstruction',
                  resolution: 'exact_raw_reconstructed',
                  aggregation: 'raw_sample',
                  catalogue_id: 'synthetic', catalogue_version: '1',
                  decoder_version: 'fixture-decoder/1', block_name: 'ac',
                  raw_address: 0x48F, raw_words: [100 + index],
                  semantic_status: 'provisional',
                  sign_status: 'unvalidated_preserved',
                };
              });
              const summary = Array.from({length: 3}, (_, index) => {
                const at = new Date(epoch + (index + 60) * 1000).toISOString();
                return {
                  device_id: 'fixture', measurement_id: 100 + index,
                  sequence: index, block_id: 0,
                  name: 'inverter_active_power_total',
                  series_id: 'inverter_active_power_total', phase: 'total',
                  unit: 'W', value: 300 + index,
                  quality: 'summary_complete', outcome: 'success', fresh: true,
                  error_category: null, error: null,
                  response_received_at: at, recorded_at: at,
                  source: 'omarchy_summary', resolution: 'minute',
                  aggregation: 'mean', sample_count: 60,
                  catalogue_id: 'synthetic', catalogue_version: '1',
                  decoder_version: 'summary/2',
                  semantic_status: 'summary', sign_status: 'summary',
                };
              });
              state.pages = new Map([
                ['inverter_active_power_l1', raw],
                ['inverter_active_power_total', summary],
              ]);
              state.samples = [...raw, ...summary];
              state.generation += 1;
              history.renderPlot();
              const scale = document.getElementById('chart-scale').innerText;
              const l1 = document.querySelector(
                '#history-legend span[data-series="l1"]');
              const total = document.querySelector(
                '#history-legend span[data-series="total"]');
              const legend = {
                l1Resolution: l1?.dataset.resolution || null,
                l1Kind: l1?.dataset.resolutionKind || null,
                l1Text: l1?.innerText || '',
                totalResolution: total?.dataset.resolution || null,
                totalKind: total?.dataset.resolutionKind || null,
                totalText: total?.innerText || '',
              };
              await history.select(raw[0], true);
              const rawSummary = document.getElementById('sample-summary').innerText;
              await history.select(summary[0], true);
              const summarySummary = document.getElementById('sample-summary').innerText;
              const details = document.getElementById('sample-details').textContent;
              return {scale, legend, rawSummary, summarySummary, details};
            }""")
            scale = result["scale"]
            assert "mixed resolution" in scale
            assert "L1 exact raw reconstructed samples" in scale
            assert "Total minute summary means" in scale
            assert "not raw samples" in scale
            assert result["legend"]["l1Resolution"] == "exact_raw_reconstructed"
            assert result["legend"]["l1Kind"] == "reconstructed"
            assert "raw reconstructed" in result["legend"]["l1Text"]
            assert result["legend"]["totalResolution"] == "minute"
            assert result["legend"]["totalKind"] == "summary"
            assert "minute summary" in result["legend"]["totalText"]
            assert "Exact raw reconstruction on Viewer" in result["rawSummary"]
            assert "Resolution: minute" in result["summarySummary"]
            assert "not a raw sample" in result["summarySummary"]
            assert "mean" in result["details"].lower()
            assert legacy_requests == []
            assert not errors, errors
        finally:
            browser.close()


def test_history_owner_ram_sample_inspection_avoids_legacy_lookup():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        legacy_requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("request", lambda request: legacy_requests.append(request.url)
                if "/samples/" in request.url or "/cycles/" in request.url else None)
        page.route("**/*", _serve_frontend)
        try:
            page.goto("http://localhost/")
            result = page.evaluate("""async () => {
              const history = await import('/static/js/history.js');
              history.setupHistory();
              const {state} = history;
              const epoch = Date.UTC(2026, 11, 31, 23, 59, 0);
              document.getElementById('history-window').value = '3600';
              state.deviceId = 'fixture'; state.group = 'battery';
              state.location = 'inverter'; state.field = 'P';
              state.series = [
                {phase: 'total', channel: 'battery1_power', unit: 'W'}];
              state.visible = new Set(['total']);
              state.paused = false; state.follow = false; state.pinned = false;
              state.end = new Date(epoch + 3600 * 1000).toISOString();
              state.pollInterval = 1;
              state.failures = new Map(); state.historyErrors = new Map();
              state.historyUnavailable = new Map();
              state.historyResolutions = new Map([['battery1_power', 'raw_ram']]);
              state.historySessions = new Map([['battery1_power', 'owner-1']]);
              state.historySources = new Map([['battery1_power', 'raw_ram']]);
              state.reconstructionNotes = new Map();
              state.selected = null; state.selectedEvidence = null;
              const at = new Date(epoch + 60 * 1000).toISOString();
              const sample = {
                device_id: 'fixture', name: 'battery1_power',
                series_id: 'battery1_power', phase: 'total',
                value: 123.0, unit: 'W', quality: 'fresh_success',
                outcome: 'success', fresh: true, error_category: null,
                error: null, semantic_status: 'provisional',
                sign_status: 'unvalidated_preserved',
                catalogue_id: 'synthetic', catalogue_version: '1',
                decoder_version: 'fixture-decoder/1',
                source: 'local_acquisition', resolution: 'raw_ram',
                aggregation: 'raw_sample', measurement_id: 42,
                sequence: 7, cycle_id: 7, observed_sequence: 7,
                block_name: 'battery',
                request_started_at: new Date(epoch + 1100).toISOString(),
                response_received_at: at, recorded_at: at,
                raw_words: null,
              };
              state.pages = new Map([['battery1_power', [sample]]]);
              state.samples = [sample];
              state.generation += 1;
              history.renderPlot();
              await history.select(sample, true);
              return {
                summary: document.getElementById('sample-summary').innerText,
                details: document.getElementById('sample-details').textContent,
                selectedSource: history.state.selected?.source,
              };
            }""")
            assert result["selectedSource"] == "local_acquisition"
            assert "Recorded timestamp (UTC)" in result["summary"]
            assert "no longer retained" not in result["summary"].lower()
            assert "shared local-acquisition RAM ring" in result["details"]
            assert "Measurement ID" in result["details"]
            assert legacy_requests == []
            assert not errors, errors
        finally:
            browser.close()
