"""Phase 8.2C NET-04/system-log lifecycle browser acceptance (synthetic).

Intercepts loopback HTTP responses; no production service, database, device or
network endpoint is contacted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from urllib.parse import parse_qs, urlparse

import pytest

from test_battery_history_browser import (  # noqa: F401
    persistent_service, _local_sample, _open as _open_persistent,
)
from test_battery_energy_balance_browser import _payload as balance_payload
from test_system_log_browser import (  # noqa: F401
    _open_log, _start_system_log_service,
)
from test_workspace_browser import open_viewer, workspace_service  # noqa: F401


def _install_cursor_local_history_route(page, samples, requests,
                                        identity=None):
    def handler(route):
        parsed = urlparse(route.request.url)
        query = parse_qs(parsed.query)
        channels = set()
        for key in ("channel", "channels"):
            for raw in query.get(key, []):
                channels.update(ch.strip() for ch in raw.split(",") if ch.strip())
        start = query.get("start", [None])[0]
        end = query.get("end", [None])[0]
        start_dt = (datetime.fromisoformat(start.replace("Z", "+00:00"))
                    if start else None)
        end_dt = (datetime.fromisoformat(end.replace("Z", "+00:00"))
                  if end else None)
        after_raw = query.get("after", [None])[0]
        after = int(after_raw) if after_raw is not None else None
        limit = int(query.get("limit", ["2000"])[0])
        include_raw = query.get("include_raw", [""])[0] in ("1", "true", "yes")
        selected = []
        for sample in samples:
            if channels and sample["name"] not in channels:
                continue
            at = datetime.fromisoformat(sample["recorded_at"])
            if start_dt and at < start_dt:
                continue
            if end_dt and at > end_dt:
                continue
            if after is not None and sample["measurement_id"] <= after:
                continue
            item = dict(sample)
            if not include_raw:
                item.pop("raw_words", None)
            selected.append(item)
        selected.sort(key=lambda item: (item["recorded_at"],
                                        item["measurement_id"]))
        has_more = len(selected) > limit
        page_items = selected[:limit]
        payload = {
            "contract": "ari_sofar_local_acquisition_history_v1",
            "read_only": True,
            "physical_write_capability": False,
            "viewer_source": "local_acquisition_history",
            "online": True,
            "device_id": "inverter_home",
            "enabled": True,
            "start": start,
            "end": end,
            "channels": sorted(channels) or None,
            "limit": limit,
            "after": after,
            "next_after": (page_items[-1]["measurement_id"]
                           if has_more and page_items else None),
            "has_more": has_more,
            "count": len(page_items),
            "samples": page_items,
            "retention": {"retention_hours": 48.0, "max_rows": 4000000,
                          "prune_interval_s": 60.0},
            "storage": {"measurement_rows": 12345, "block_rows": 1234,
                        "cycle_rows": 100, "db_bytes": 1048576},
        }
        if identity:
            payload.update(identity)
        body = json.dumps(payload, separators=(",", ":"))
        requests.append({
            "after": after,
            "include_raw": include_raw,
            "channels": sorted(channels),
            "limit": limit,
            "sample_count": len(page_items),
            "bytes": len(body.encode("utf-8")),
            "span_s": ((end_dt - start_dt).total_seconds()
                       if start_dt and end_dt else None),
            "url": route.request.url,
        })
        route.fulfill(status=200, content_type="application/json", body=body)

    page.route("**/api/v1/devices/inverter_home/local-history*", handler)


def test_persistent_history_incremental_cursor_no_duplicates_and_small_payload(
        persistent_service):
    playwright = pytest.importorskip("playwright.sync_api")
    samples = persistent_service["samples"]
    requests = []
    identity = {"history_session": "owner-session-1",
                "history_source": "raw_ram", "resolution": "raw_ram"}
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        try:
            _install_cursor_local_history_route(
                page, samples, requests, identity=identity)
            _open_persistent(page, persistent_service)
            page.locator("#history-window").select_option("3600")
            page.locator("#history-group").select_option("omarchy")
            page.wait_for_timeout(400)
            page.locator("#history-fields button[data-field=SOC]").click()
            page.wait_for_timeout(700)
            wide_requests = [item for item in requests
                             if (item["span_s"] or 0) >= 1000]
            initial = wide_requests[-1]
            assert set(initial["channels"]) == {"battery1_soc", "bms_soc"}
            assert initial["after"] is None
            assert initial["include_raw"] is False
            assert initial["sample_count"] > 0
            initial_bytes = initial["bytes"]
            cursor = max(sample["measurement_id"] for sample in samples
                         if sample["name"] in {"battery1_soc", "bms_soc"})

            # Append two new persistent samples and perform the next steady-
            # state live follow refresh: only the delta after the cursor is
            # requested, without raw words and with a small payload.
            now = datetime.now(timezone.utc) - timedelta(milliseconds=100)
            new_sequence = 900
            new_ids = []
            for offset, (channel, value, block, raw) in enumerate([
                ("battery1_soc", 70.0, "battery", [700]),
                ("bms_soc", 78.0, "bms_realtime", [780]),
            ]):
                measurement_id = cursor + offset + 1
                new_ids.append(measurement_id)
                samples.append(_local_sample(
                    measurement_id, new_sequence, channel, value, "%",
                    now + timedelta(milliseconds=offset * 10),
                    block=block, semantic="provisional",
                    sign="not_applicable", raw=raw))
            mark = len(requests)
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_timeout(300)
            delta_requests = [item for item in requests[mark:]
                              if (item["span_s"] or 0) >= 1000]
            assert len(delta_requests) == 1, delta_requests
            delta = delta_requests[0]
            assert delta["after"] == cursor
            assert delta["include_raw"] is False
            assert delta["sample_count"] == 2
            assert delta["bytes"] < 4096
            assert delta["bytes"] < initial_bytes * 0.25
            state_ids = page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              return h.state.samples
                .filter(s => s.series_id === 'battery1_soc' ||
                             s.series_id === 'bms_soc')
                .map(s => s.measurement_id);
            }""")
            assert len(state_ids) == len(set(state_ids)), state_ids
            assert set(new_ids).issubset(set(state_ids))

            # A no-new-sample steady-state poll advances the cursor, transfers
            # no samples and produces a tiny payload with no duplicate IDs.
            mark = len(requests)
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_timeout(250)
            no_new = [item for item in requests[mark:]
                      if (item["span_s"] or 0) >= 1000]
            assert len(no_new) == 1, no_new
            assert no_new[0]["after"] == max(new_ids)
            assert no_new[0]["sample_count"] == 0
            assert no_new[0]["bytes"] < 2048
            state_ids_after = page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              return h.state.samples
                .filter(s => s.series_id === 'battery1_soc' ||
                             s.series_id === 'bms_soc')
                .map(s => s.measurement_id);
            }""")
            assert len(state_ids_after) == len(set(state_ids_after))

            # Owner restart/source change invalidates the numeric cursor: the
            # next incremental response triggers a full window reload instead
            # of freezing on the old ID namespace.
            identity["history_session"] = "owner-session-2"
            mark = len(requests)
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_timeout(350)
            reset_requests = [item for item in requests[mark:]
                              if (item["span_s"] or 0) >= 1000]
            assert len(reset_requests) >= 2, reset_requests
            assert reset_requests[0]["after"] == max(new_ids)
            assert reset_requests[-1]["after"] is None
            assert reset_requests[-1]["sample_count"] > 0
            state_ids_reset = page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              return h.state.samples
                .filter(s => s.series_id === 'battery1_soc' ||
                             s.series_id === 'bms_soc')
                .map(s => s.measurement_id);
            }""")
            assert set(new_ids).issubset(set(state_ids_reset))

            # Selecting a local sample hydrates its raw words on demand with a
            # narrow include_raw request instead of transferring raw words for
            # the whole window during polling.
            mark = len(requests)
            point = page.locator(
                "#history-plot .history-sample-point[data-series='battery1_soc']"
            ).first
            point.click(force=True)
            page.wait_for_function(
                """() => (document.getElementById('sample-details')?.textContent || '')
                  .includes('Original words')""", timeout=10000)
            page.wait_for_timeout(300)
            inspect_requests = [item for item in requests[mark:]
                                if item["include_raw"]]
            assert inspect_requests, requests[mark:]
            assert all((item["span_s"] or 0) < 1000
                       for item in inspect_requests)
            details = page.locator("#sample-details").text_content()
            assert "Original words[" in details
            assert "Original words—" not in details
            assert not errors, errors

            # Hiding the BMS phase queries only the remaining visible series on
            # the next refresh.
            l2 = page.locator(
                "#history-phases label[data-series=l2] input")
            l2.uncheck()
            mark = len(requests)
            page.evaluate("""async () => {
              const h = await import('/static/js/history.js');
              h.state.lastRefreshAt = 0;
              await h.refreshHistory();
            }""")
            page.wait_for_timeout(350)
            visible_only = [item for item in requests[mark:]
                            if (item["span_s"] or 0) >= 1000]
            assert visible_only, requests[mark:]
            assert visible_only[-1]["channels"] == ["battery1_soc"]
        finally:
            page.close()
            browser.close()


def test_automatic_dual_pcu_live_survives_unrelated_selected_block_withheld(
        workspace_service):
    """Selected-module withholding must not hide independent automatic data."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        try:
            open_viewer(page, workspace_service, theme=None)
            result = page.evaluate("""async () => {
              const api = await import('/static/js/api.js');
              const m = await import('/static/js/measurements.js');
              const registry = await api.registry();
              const device = registry.devices[0];
              const snapshot = await api.latest(device.id, undefined,
                                                {compact: true});
              const status = {...(await api.diagnostic(device.id)),
                              fresh: true};
              const now = new Date().toISOString();
              const fields = {
                state_code: [2, "code"], internal_temperature_c: [21, "°C"],
                radiator1_temperature_c: [20, "°C"],
                hv_voltage_v: [400, "V"], lv_voltage_v: [53.3, "V"],
                lv_current_a: [1.0, "A"], lv_power_w: [100, "W"],
              };
              const extra = [];
              for (const id of ["1", "2"]) {
                for (const [suffix, [value, unit]] of Object.entries(fields)) {
                  extra.push({
                    measurement_id: 9_000_000 + extra.length,
                    name: `pcu_module_${id}_${suffix}`,
                    value, unit, fresh: true, freshness: "live",
                    source: "omarchy_pcu_dual",
                    communication_outcome: "success",
                    decode_outcome: "success",
                    captured_at: now,
                    response_received_at: now,
                    measurement_age_s: 0,
                    semantic_status: "documented_unverified",
                    sign_status: "not_applicable",
                  });
                }
              }
              snapshot.measurements = [...(snapshot.measurements || [])
                .filter(item => !String(item.name || "")
                  .startsWith("pcu_module_")), ...extra];
              snapshot.pcu_dual = {
                enabled: true, capture_mode: "automatic_sequential",
                sequential: true, simultaneous: false,
                freshness: "live",
                modules: {
                  "1": {fresh: true, freshness: "live",
                        captured_at: now, serial_ascii: "ARI-PCU-0001"},
                  "2": {fresh: true, freshness: "live",
                        captured_at: now, serial_ascii: "ARI-PCU-0002"},
                },
              };
              snapshot.blocks = [...(snapshot.blocks || [])
                .filter(block => !["pcu_selector",
                  "pcu_state_temperature", "pcu_electrical"]
                  .includes(block.name)),
                {name: "pcu_selector", outcome: "attribution_withheld",
                 attribution_withheld: true,
                 withheld_reason: "selector_check_missing"}];
              m.renderMeasurements(snapshot, device, status);
              const statusText = (document.querySelector(
                '[data-pcu-module-status="1"]')?.textContent || "").trim();
              const host = document.getElementById("pcu-measurements");
              const liveResult = {
                statusText,
                freshness: host?.dataset.pcuFreshness,
                attribution: host?.dataset.pcuAttribution,
              };
              // Automatic present but not fresh must not mark the panel as
              // verified while selected attribution is withheld.
              snapshot.pcu_dual = {
                ...snapshot.pcu_dual,
                modules: {
                  "1": {fresh: false, freshness: "stale", captured_at: now},
                  "2": {fresh: false, freshness: "stale", captured_at: now},
                },
              };
              snapshot.measurements = snapshot.measurements.map(item =>
                String(item.name || "").startsWith("pcu_module_") ?
                  {...item, fresh: false, freshness: "stale"} : item);
              m.renderMeasurements(snapshot, device, status);
              const staleHost = document.getElementById("pcu-measurements");
              const staleAutomatic = {
                freshness: staleHost?.dataset.pcuFreshness,
                attribution: staleHost?.dataset.pcuAttribution,
              };
              // Selected-only path remains explicitly withheld.
              snapshot.pcu_dual = null;
              snapshot.measurements = snapshot.measurements.filter(item =>
                !String(item.name || "").startsWith("pcu_module_"));
              m.renderMeasurements(snapshot, device, status);
              const host2 = document.getElementById("pcu-measurements");
              return {
                live: liveResult,
                staleAutomatic,
                selected: {freshness: host2?.dataset.pcuFreshness,
                           attribution: host2?.dataset.pcuAttribution},
              };
            }""")
            assert result["live"] == {
                "statusText": "LIVE", "freshness": "live",
                "attribution": "verified"}, result
            assert result["staleAutomatic"] == {
                "freshness": "attribution_withheld",
                "attribution": "withheld"}, result
            assert result["selected"]["freshness"] == "attribution_withheld"
            assert result["selected"]["attribution"] == "withheld"
            assert not errors, errors
        finally:
            page.close()
            browser.close()


def test_battery_energy_balance_reuses_snapshot_and_skips_hidden_or_stale(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        balance_requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)

        def balance_route(route):
            balance_requests.append(route.request.url)
            width = 900 if "window_s=900" in route.request.url else (
                21600 if "window_s=21600" in route.request.url else 3600)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(balance_payload(width)))

        page.route("**/battery-energy-balance*", balance_route)
        try:
            open_viewer(page, workspace_service, theme=None)
            row = page.locator(
                '#battery-energy-balance [data-energy-balance-key='
                '"inverter_reported_battery_power_w"] strong')
            row.wait_for(state="visible", timeout=15000)
            assert row.inner_text() == "120.5"
            assert len(balance_requests) == 1
            # Verify explicit unavailable reason rendering is retained.
            unavailable = page.locator(
                '#battery-energy-balance [data-energy-balance-key='
                '"pcu_2_low_side_power_w"] td')
            assert unavailable.get_attribute("data-available") == "false"
            assert unavailable.get_attribute("data-reason") == "module_not_fresh"

            # Repeated renders for the same snapshot/window reuse the cached
            # balance payload instead of issuing another full request.
            page.evaluate("""async () => {
              const api = await import('/static/js/api.js');
              const m = await import('/static/js/measurements.js');
              const registry = await api.registry();
              const device = registry.devices[0];
              const snapshot = await api.latest(device.id, undefined,
                                                {compact: true});
              const status = await api.diagnostic(device.id);
              window.__balanceProbe = {device, snapshot, status};
              for (let i = 0; i < 4; i += 1)
                m.renderMeasurements(snapshot, device, status);
            }""")
            page.wait_for_timeout(350)
            assert len(balance_requests) == 1

            # Collapsing the panel suspends balance polling even when a new
            # snapshot cycle arrives.
            page.locator(
                '[data-workspace-toggle="battery-energy-balance"]').click()
            page.wait_for_timeout(150)
            page.evaluate("""async () => {
              const m = await import('/static/js/measurements.js');
              const p = window.__balanceProbe;
              p.snapshot.cycle = p.snapshot.cycle || {};
              p.snapshot.cycle.cycle_id = 'hidden-cycle';
              m.renderMeasurements(p.snapshot, p.device, p.status);
            }""")
            page.wait_for_timeout(300)
            assert len(balance_requests) == 1

            # Expanding and receiving a fresh cycle refreshes once.
            page.locator(
                '[data-workspace-toggle="battery-energy-balance"]').click()
            page.wait_for_timeout(150)
            page.evaluate("""async () => {
              const m = await import('/static/js/measurements.js');
              const p = window.__balanceProbe;
              p.snapshot.cycle.cycle_id = 'visible-cycle';
              m.renderMeasurements(p.snapshot, p.device, p.status);
            }""")
            page.wait_for_timeout(400)
            assert len(balance_requests) == 2

            # Stale/failed snapshot status is throttled to the slower stale
            # interval and keeps explicit unavailable/available values intact.
            count_before_stale = len(balance_requests)
            page.evaluate("""async () => {
              const m = await import('/static/js/measurements.js');
              const p = window.__balanceProbe;
              p.status = {...p.status, fresh: false};
              p.snapshot.cycle.communication_outcome = 'error';
              for (let i = 0; i < 5; i += 1) {
                p.snapshot.cycle.cycle_id = `stale-cycle-${i}`;
                m.renderMeasurements(p.snapshot, p.device, p.status);
              }
            }""")
            page.wait_for_timeout(350)
            assert len(balance_requests) == count_before_stale
            assert unavailable.get_attribute("data-available") == "false"
            assert unavailable.get_attribute("data-reason") == "module_not_fresh"
            assert not errors, errors
        finally:
            page.close()
            browser.close()


def test_system_log_stream_released_when_closed_or_hidden_and_caught_up_on_open(
        tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_system_log_service(tmp_path, bulk_events=20)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script("""(() => {
              const RealWebSocket = window.WebSocket;
              window.__wsLog = [];
              window.WebSocket = class extends RealWebSocket {
                constructor(...args) {
                  super(...args);
                  if (!String(args[0]).includes('/ws/v1/system-log')) return;
                  const entry = {url: String(args[0]), events: []};
                  window.__wsLog.push(entry);
                  this.addEventListener('open', () => entry.events.push('open'));
                  this.addEventListener('close', () => entry.events.push('close'));
                  this.addEventListener('error', () => entry.events.push('error'));
                }
              };
            })();""")
            try:
                _open_log(page, service)
                page.wait_for_function(
                    "() => window.__wsLog.length > 0 && "
                    "window.__wsLog[0].events.includes('open')",
                    timeout=10000)
                page.locator("#system-log-close").click()
                page.wait_for_function(
                    "() => window.__wsLog[0].events.includes('close')",
                    timeout=10000)
                page.wait_for_timeout(400)
                assert page.evaluate("() => window.__wsLog.length") == 1
                summary_closed = page.locator("#system-log-summary").inner_text()
                service["record"](message="Closed-panel catch-up event")
                page.wait_for_timeout(600)
                assert page.locator("#system-log-summary").inner_text() == \
                    summary_closed
                assert page.evaluate("() => window.__wsLog.length") == 1

                page.locator("#system-log-open").click()
                page.locator("#system-log-panel").wait_for(
                    state="visible", timeout=5000)
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Closed-panel catch-up event')""", timeout=10000)
                page.wait_for_function(
                    "() => window.__wsLog.length >= 2 && "
                    "window.__wsLog[1].events.includes('open')", timeout=10000)
                service["record"](message="Reopened live event")
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Reopened live event')""", timeout=10000)

                # Hidden tab/document releases the stream; becoming visible
                # reconnects and catches up without duplicate rows.
                page.evaluate("""() => {
                  Object.defineProperty(document, 'visibilityState', {
                    configurable: true, get: () => 'hidden'});
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
                page.wait_for_function(
                    "() => window.__wsLog[1].events.includes('close')",
                    timeout=10000)
                sockets_hidden = page.evaluate("() => window.__wsLog.length")
                service["record"](message="Hidden-panel catch-up event")
                page.wait_for_timeout(500)
                assert page.evaluate("() => window.__wsLog.length") == sockets_hidden
                page.evaluate("""() => {
                  Object.defineProperty(document, 'visibilityState', {
                    configurable: true, get: () => 'visible'});
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
                page.wait_for_function(
                    "() => window.__wsLog.length > 2 && "
                    "window.__wsLog[2].events.includes('open')", timeout=10000)
                page.wait_for_function(
                    """() => (document.getElementById('system-log-rows')?.textContent || '')
                      .includes('Hidden-panel catch-up event')""", timeout=10000)
                assert not errors, errors
            finally:
                page.close()
                browser.close()
    finally:
        service["stop"]()
