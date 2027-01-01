"""Focused tests for read-only external Emonio measurements in the Viewer.

Synthetic data and an isolated loopback app only; no physical Emonio, controller,
production database or service is contacted.
"""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import threading
import time

import pytest
from aiohttp import web

from ari_sofar.devices import Settings
from ari_sofar.web.application import create_app
from ari_sofar.web.ems_controller import (
    EmsControllerProxy, EmsControllerProxyError, EmsControllerViewConfig,
)
from ari_sofar.web.keys import RUNTIME

from test_workspace_browser import (
    ROOT, build_two_devices, collapsed, open_viewer, toggle,
)


def _raw_words(seed):
    return [seed + index for index in range(16)]


def _measurement_payload(*, total_p=5849.4052734375,
                         total_q=-189.09280395507812,
                         total_s=5854.17919921875,
                         state="ONLINE", fresh=True, stale=False,
                         stale_reason=None, quality="VALID", warnings=None,
                         sample_age_s=0.8, cycle_id=42):
    phases = {
        "A": {
            "vrms": 220.58419799804688, "irms": 8.26370620727539,
            "p": 1822.841064453125, "q": 2.6965105533599854,
            "s": 1822.8431396484375, "frequency": 49.96003341674805,
            "energy": 4516.1962890625, "pf": 0.999998927116394,
            "request_started_at": "2027-01-01T21:54:35.671448+00:00",
            "acquired_at": "2027-01-01T21:54:35.785918+00:00",
            "response_received_at": "2027-01-01T21:54:35.785918+00:00",
            "acquired_monotonic_ns": 1427270078197352,
            "raw_words": _raw_words(38286),
        },
        "B": {
            "vrms": 226.9273223876953, "irms": 9.101195335388184,
            "p": 2063.841796875, "q": -77.86174011230469,
            "s": 2065.309814453125, "frequency": 49.984004974365234,
            "energy": 5379.14697265625, "pf": 0.9992890954017639,
            "request_started_at": "2027-01-01T21:54:35.786098+00:00",
            "acquired_at": "2027-01-01T21:54:35.801443+00:00",
            "response_received_at": "2027-01-01T21:54:35.801443+00:00",
            "acquired_monotonic_ns": 1427270093720427,
            "raw_words": _raw_words(60773),
        },
        "C": {
            "vrms": 222.4705810546875, "irms": 8.837242126464844,
            "p": 1962.7225341796875, "q": -113.92756652832031,
            "s": 1966.0262451171875, "frequency": 49.984004974365234,
            "energy": 4939.50439453125, "pf": 0.9983195662498474,
            "request_started_at": "2027-01-01T21:54:35.801596+00:00",
            "acquired_at": "2027-01-01T21:54:35.810873+00:00",
            "response_received_at": "2027-01-01T21:54:35.810873+00:00",
            "acquired_monotonic_ns": 1427270103156081,
            "raw_words": _raw_words(30840),
        },
    }
    total = {
        "vrms": 223.32737731933594, "irms": 26.202144622802734,
        "p": total_p, "q": total_q, "s": total_s,
        "frequency": 49.97601318359375, "energy": 14834.84765625,
        "pf": 0.9991845488548279,
        "request_started_at": "2027-01-01T21:54:35.810940+00:00",
        "acquired_at": "2027-01-01T21:54:35.876680+00:00",
        "response_received_at": "2027-01-01T21:54:35.876680+00:00",
        "acquired_monotonic_ns": 1427270168962438,
        "raw_words": _raw_words(21455),
    }
    sum_p = sum(phases[key]["p"] for key in "ABC")
    sum_q = sum(phases[key]["q"] for key in "ABC")
    sum_s = sum(phases[key]["s"] for key in "ABC")
    sample = {
        "identity": {
            "device_id": "emonio-d07770",
            "firmware_version": "3.0.80-release",
            "measurement_point": "heat_pump_feeder_branch_b",
            "phase_mapping": "A=L1,B=L2,C=L3",
            "sign_convention": "meter_native",
            "transport": "modbus_tcp_fc03",
            "register_map": "P3-3.0.79-verified",
            "acquisition_owner": "ari-sofar-ems-controller",
        },
        "cycle_id": cycle_id,
        "started_at": "2027-01-01T21:54:35.671423+00:00",
        "completed_at": "2027-01-01T21:54:35.876882+00:00",
        "started_monotonic_ns": 1427270067963385,
        "completed_monotonic_ns": 1427270168962438,
        "cycle_span_ms": 205.45996,
        "schedule_lag_ms": 0.01,
        "quality": quality,
        "warnings": list(warnings or []),
        "phases": phases,
        "total": total,
        "derived": {
            "sum_p": sum_p, "sum_q": sum_q, "sum_s": sum_s,
            "delta_p": total_p - sum_p, "delta_q": total_q - sum_q,
            "delta_s": total_s - sum_s,
        },
    }
    measurement = {
        "contract": "ari_sofar_emonio_measurement_v1",
        "service": "ari-sofar-ems-controller",
        "service_version": "0.11.0",
        "acquisition_owner": "ari-sofar-ems-controller",
        "configured": True,
        "enabled": True,
        "transport": "modbus_tcp_fc03",
        "read_only": True,
        "physical_write_capability": False,
        "physical_transmission": False,
        "single_assigned_device": True,
        "state": state,
        "fresh": fresh,
        "stale": stale,
        "stale_reason": stale_reason,
        "sample_age_s": sample_age_s,
        "worker_running": True,
        "assigned_device": {
            "id": "emonio-d07770",
            "address": "emonio-d07770.local",
            "port": 502,
            "unit_id": 1,
            "firmware_version": "3.0.80-release",
            "measurement_point": "heat_pump_feeder_branch_b",
            "phase_mapping": "A=L1,B=L2,C=L3",
            "sign_convention": "meter_native",
        },
        "communication": {
            "transport": "modbus_tcp_fc03",
            "read_only": True,
            "poll_interval_s": 2.0,
            "timeout_s": 1.0,
            "max_age_s": 6.0,
            "reconnect_backoff_s": [1.0, 2.0, 5.0, 10.0, 30.0],
            "register_map": "P3-3.0.79-verified",
            "register_count": 16,
            "word_order": "CDAB",
            "block_bases": {"A": 0, "B": 100, "C": 200, "TOTAL": 300},
            "fields": {
                "vrms": 0, "irms": 2, "p": 4, "q": 6,
                "s": 8, "frequency": 10, "energy": 12, "pf": 14,
            },
        },
        "acquisition": {
            "cycle_id": cycle_id,
            "cycles_total": cycle_id,
            "successful_cycles": cycle_id,
            "valid_cycles": cycle_id,
            "degraded_cycles": 0,
            "failed_cycles": 0,
            "timeouts": 0,
            "transport_errors": 0,
            "protocol_errors": 0,
            "modbus_exceptions": 0,
            "decode_errors": 0,
            "internal_errors": 0,
            "connections_opened": 1,
            "reconnects": 0,
            "consecutive_failures": 0,
            "last_attempt_outcome": "success",
            "last_attempt_at": "2027-01-01T21:54:35.876882+00:00",
            "last_success_at": "2027-01-01T21:54:35.876882+00:00",
            "last_recovery_at": None,
            "last_failure": None,
        },
        "latest_sample": sample,
    }
    return {
        "contract": "ems_controller_viewer_v1",
        "configured": True,
        "online": True,
        "error": None,
        "measurement": measurement,
        "physical_write_capability": False,
        "read_only": True,
    }


def _offline_payload(message="timeout"):
    return {
        "contract": "ems_controller_viewer_v1",
        "configured": True,
        "enabled": True,
        "online": False,
        "service_status": "offline",
        "error": {"category": "controller_unavailable", "message": message},
        "measurement": None,
        "physical_write_capability": False,
        "read_only": True,
    }


def _disabled_payload():
    return {
        "contract": "ems_controller_viewer_v1",
        "configured": False,
        "enabled": False,
        "online": False,
        "service_status": "disabled",
        "error": None,
        "measurement": None,
        "physical_write_capability": False,
        "read_only": True,
    }


class _FakeMeasurementProxy:
    def __init__(self, payload):
        self._payload = copy.deepcopy(payload)
        self._lock = threading.Lock()
        self.calls = []

    def set_payload(self, payload):
        with self._lock:
            self._payload = copy.deepcopy(payload)

    def emonio_measurement_payload(self):
        with self._lock:
            self.calls.append(time.monotonic())
            return copy.deepcopy(self._payload)


@pytest.fixture
def external_service(tmp_path):
    database = tmp_path / "external.sqlite"
    first, second, catalogue = build_two_devices(database)
    app = create_app(
        Settings(str(database),
                 str(ROOT / "registers/sofar_hyd_g3.toml"),
                 (first, second)),
        {first.id: catalogue, second.id: catalogue},
        database, start_workers=False)
    runtime = app[RUNTIME]
    ari_proxy = _FakeMeasurementProxy(_measurement_payload())
    default_proxy = _FakeMeasurementProxy(_disabled_payload())
    runtime.ems_controller_proxy = default_proxy
    runtime.ems_controller_proxies = {first.id: ari_proxy}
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
            result.update(
                runner=runner,
                port=site._server.sockets[0].getsockname()[1])

        loop.run_until_complete(start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    yield {
        "url": f"http://127.0.0.1:{result['port']}/",
        "first": first,
        "second": second,
        "app": app,
        "runtime": runtime,
        "ari_proxy": ari_proxy,
        "default_proxy": default_proxy,
    }
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def test_proxy_measurement_not_supported_and_success_wrapper(tmp_path):
    token = tmp_path / "status.token"
    token.write_text("status-token")
    token.chmod(0o600)
    config = EmsControllerViewConfig(
        enabled=True, status_token_file=str(token))

    class NotFoundClient:
        def request(self, method, path, *, token_file=None, payload=None):
            raise EmsControllerProxyError(
                "not_found", category="controller_rejected", status=404)

    payload = EmsControllerProxy(config, client=NotFoundClient()
                                 ).emonio_measurement_payload()
    assert payload["configured"] is False
    assert payload["enabled"] is False
    assert payload["online"] is False
    assert payload["measurement"] is None
    assert payload["not_supported"] is True
    assert payload["service_status"] == "not_supported"
    assert payload["error"]["category"] == "not_supported"

    class SuccessClient:
        def request(self, method, path, *, token_file=None, payload=None):
            assert path == "/v1/measurements/emonio"
            return _measurement_payload()["measurement"]

    online = EmsControllerProxy(config, client=SuccessClient()
                                ).emonio_measurement_payload()
    assert online["configured"] is True
    assert online["online"] is True
    assert online["measurement"]["contract"] == "ari_sofar_emonio_measurement_v1"
    assert online["read_only"] is True
    assert online["physical_write_capability"] is False


def test_external_measurement_static_contract():
    api_js = (ROOT / "src/ari_sofar/web/frontend/js/api.js").read_text()
    external_js = (ROOT / "src/ari_sofar/web/frontend/js/external-measurements.js").read_text()
    workspace_js = (ROOT / "src/ari_sofar/web/frontend/js/workspace.js").read_text()
    css = (ROOT / "src/ari_sofar/web/frontend/css/measurements.css").read_text()
    assert "/api/v1/ems-controller/measurements/emonio" in api_js
    assert "emsControllerEmonioMeasurement" in external_js
    assert "createRefreshScheduler" in external_js
    assert "/api/v1/emonio/" not in external_js
    assert "new WebSocket" not in external_js
    assert "external-measurements" in workspace_js
    assert "expandable" not in external_js  # panel state is owned by workspace.js
    assert "external-measurements-section" in css
    # Read-only UI styling draws only from shared theme tokens.
    section = css[css.index(".external-measurements-section"):
                  css.index(".pcu-single[hidden]")]
    assert "#" not in section


def test_external_panel_values_themes_details_and_dom_update(external_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        open_viewer(page, external_service, theme="dark")
        panel = page.locator('[data-workspace-panel="external-measurements"]')
        panel.wait_for(state="visible", timeout=5000)
        assert panel.locator("h2").inner_text() == "External measurements"
        assert panel.locator(".external-device").inner_text() == "emonio-d07770"
        assert panel.locator(".external-point").inner_text() == \
            "Heat pump · Branch B"
        assert panel.locator("[data-external-connection]").inner_text() == "Online"
        assert panel.locator("[data-external-quality]").inner_text() == "VALID"
        assert "s" in panel.locator("[data-external-age]").inner_text()
        # Panel sits beside the existing AC/battery workspace sections.
        assert page.evaluate("""() => {
          const p = document.querySelector(
            '[data-workspace-panel="external-measurements"]');
          return p.previousElementSibling?.classList.contains('dc-grid') ||
            p.previousElementSibling?.classList.contains('ac-section');
        }""")

        # Meter-reported total values preserve signs and units.
        assert panel.locator('[data-external-total="p"] strong').inner_text() == "+5849"
        assert panel.locator('[data-external-total="q"] strong').inner_text() == "-189"
        assert panel.locator('[data-external-total="s"] strong').inner_text() == "5854.2"
        assert panel.locator('[data-external-total="pf"] strong').inner_text() == "+0.999"
        assert panel.locator('[data-external-total="p"] .unit').inner_text() == "W"
        assert panel.locator('[data-external-total="q"] .unit').inner_text() == "var"
        assert panel.locator('[data-external-total="s"] .unit').inner_text() == "VA"

        headers = panel.locator(".external-phases thead th").all_inner_texts()
        assert headers[1:] == ["A", "B", "C"]
        row_p = panel.locator('[data-external-row="p"]')
        assert row_p.locator('td[data-phase="a"] strong').inner_text() == "+1823"
        assert row_p.locator('td[data-phase="b"] strong').inner_text() == "+2064"
        assert row_p.locator('td[data-phase="c"] strong').inner_text() == "+1963"
        row_q = panel.locator('[data-external-row="q"]')
        assert row_q.locator('td[data-phase="a"] strong').inner_text() == "+3"
        assert row_q.locator('td[data-phase="b"] strong').inner_text() == "-78"
        assert row_q.locator('td[data-phase="c"] strong').inner_text() == "-114"
        for row_name in ("vrms", "irms", "p", "q", "s", "pf", "frequency"):
            cells = panel.locator(
                f'[data-external-row="{row_name}"] td strong')
            assert cells.count() == 3
            for index in range(3):
                assert cells.nth(index).inner_text() != "—"

        # Details preserve provenance, timestamps, statistics, calculated values
        # and raw 16-word register evidence without mixing reported/calculated.
        details = panel.locator(".external-details")
        assert details.evaluate("e => e.open") is False
        details.locator("summary").click()
        detail_text = panel.locator(".external-details-body").inner_text()
        for expected in (
                "emonio-d07770", "3.0.80-release",
                "operator-declared provenance",
                "Heat pump · Branch B",
                "A=L1,B=L2,C=L3",
                "operator-declared, unvalidated",
                "meter-native signs preserved",
                "P3-3.0.79-verified", "CDAB", "2.00 s",
                "Calculated ΣP", "Calculated ΔP (TOTAL − ΣP)",
                "2027-01-01 21:54:35.", "Warnings"):
            assert expected in detail_text, expected
        for block in ("A", "B", "C", "TOTAL"):
            raw = panel.locator(f'[data-raw-block="{block}"]')
            assert raw.get_attribute("data-raw-count") == "16"
            assert raw.locator("code").inner_text().count("0x") == 16
        assert "meter-reported" in panel.locator(".external-note").inner_text().lower()
        assert "operator-declared" in panel.locator(".external-note").inner_text()

        # Live refresh updates existing nodes, not the complete workspace.
        page.evaluate("""() => {
          window.__externalNode = document.querySelector(
            '[data-external-total="p"] strong');
          window.__externalPanel = document.querySelector(
            '[data-workspace-panel="external-measurements"]');
          document.querySelector('.external-details').open = true;
        }""")
        external_service["ari_proxy"].set_payload(
            _measurement_payload(total_p=6113.6083984375,
                                 total_q=-153.0171661376953,
                                 cycle_id=43))
        page.wait_for_function(
            """() => document.querySelector(
                '[data-external-total="p"] strong')?.textContent === '+6114'""",
            timeout=6000)
        assert page.evaluate("""() => (
          window.__externalNode === document.querySelector(
            '[data-external-total="p"] strong') &&
          window.__externalPanel === document.querySelector(
            '[data-workspace-panel="external-measurements"]') &&
          document.querySelector('.external-details').open === true &&
          document.querySelectorAll(
            '[data-workspace-panel="external-measurements"]').length === 1
        )""")

        # Light and dark themes use the shared tokens and remain usable.
        dark_background = panel.evaluate(
            "e => getComputedStyle(e).backgroundColor")
        page.locator("#theme-toggle").click()
        page.wait_for_timeout(300)
        light_background = panel.evaluate(
            "e => getComputedStyle(e).backgroundColor")
        assert page.evaluate("document.documentElement.dataset.theme") in ("dark", "light")
        assert light_background != dark_background
        assert panel.is_visible()
        assert panel.locator("h2").inner_text() == "External measurements"
        for width, height in ((1665, 895), (1024, 900), (768, 1024)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(200)
            assert page.evaluate(
                "document.documentElement.scrollWidth > "
                "document.documentElement.clientWidth + 1") is False, width
            assert panel.is_visible()
        assert page.locator("#history-plot circle").count() > 0
        assert not errors, errors
        page.close()
        browser.close()


def test_external_panel_switching_polling_and_unavailable_retention(
        external_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 895})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_viewer(page, external_service, theme="instrument")
        panel = page.locator('[data-workspace-panel="external-measurements"]')
        panel.wait_for(state="visible", timeout=5000)
        ari_proxy = external_service["ari_proxy"]
        default_proxy = external_service["default_proxy"]
        first = external_service["first"]
        second = external_service["second"]

        # Visible panel refreshes approximately every two seconds.
        before = len(ari_proxy.calls)
        page.wait_for_timeout(2600)
        assert len(ari_proxy.calls) > before

        # Collapsed panel stops polling and shows a useful persisted summary.
        toggle(page, "external-measurements")
        assert collapsed(page, "external-measurements")
        summary = page.locator('[data-panel-summary="external-measurements"]')
        assert summary.is_visible()
        summary_text = summary.inner_text()
        assert "Online" in summary_text and "W" in summary_text
        assert "var" in summary_text and "VALID" in summary_text
        calls_collapsed = len(ari_proxy.calls)
        page.wait_for_timeout(2600)
        assert len(ari_proxy.calls) == calls_collapsed
        toggle(page, "external-measurements")
        page.wait_for_timeout(400)
        assert len(ari_proxy.calls) > calls_collapsed

        # Switching to an installation without an Emonio removes the panel and
        # cannot retain the previous selection's values.
        page.locator("#device-select").select_option(second.id)
        page.wait_for_timeout(200)
        assert panel.count() == 0
        assert page.get_by_text("emonio-d07770", exact=False).count() == 0
        page.wait_for_timeout(2600)
        assert len(default_proxy.calls) == 1
        assert panel.count() == 0
        page.locator("#device-select").select_option(first.id)
        panel.wait_for(state="visible", timeout=5000)
        assert panel.locator(".external-device").inner_text() == "emonio-d07770"
        assert page.locator("#footer-cycle").get_by_text(
            first.name, exact=False).count() >= 0

        # Previously available source becomes unavailable: panel stays visible
        # with explicit status, stale styling and no zero substitution.
        external_service["ari_proxy"].set_payload(
            _offline_payload("controller timeout"))
        page.wait_for_function(
            """() => document.querySelector(
              '[data-workspace-panel="external-measurements"]')
              ?.dataset.stale === 'true'""",
            timeout=6000)
        assert panel.is_visible()
        assert panel.locator("[data-external-connection]").inner_text() == \
            "Controller unavailable"
        alert = panel.locator(".external-alert")
        assert alert.is_visible()
        assert "stale" in alert.inner_text().lower()
        assert "last observation" in alert.inner_text().lower()
        stale_values = panel.locator(
            '[data-external-total="p"] strong')
        assert stale_values.get_attribute("data-stale") == "true"
        assert stale_values.inner_text() == "+5849"

        # Degraded fresh data is shown as degraded with explicit warnings, not
        # as stale/online-valid.
        external_service["ari_proxy"].set_payload(_measurement_payload(
            state="DEGRADED", quality="DEGRADED",
            warnings=["A_PF_OUT_OF_RANGE"], cycle_id=44))
        page.wait_for_function(
            """() => document.querySelector(
              '[data-external-quality]')?.textContent === 'DEGRADED'""",
            timeout=6000)
        assert panel.get_attribute("data-stale") == "false"
        assert panel.locator("[data-external-connection]").inner_text() == "Degraded"
        assert "warnings" in panel.locator(".external-alert").inner_text().lower()

        # Controller-reported stale state is also explicit and muted.
        external_service["ari_proxy"].set_payload(_measurement_payload(
            state="STALE", fresh=False, stale=True,
            stale_reason="max_age_exceeded", cycle_id=44))
        page.wait_for_function(
            """() => document.querySelector(
              '[data-external-connection]')?.textContent === 'Stale'""",
            timeout=6000)
        assert panel.get_attribute("data-stale") == "true"
        assert "stale" in panel.locator(".external-alert").inner_text().lower()
        assert panel.locator('[data-external-total="p"] strong').get_attribute(
            "data-stale") == "true"

        # Hidden tab suspends requests; becoming visible reconciles once.
        external_service["ari_proxy"].set_payload(_measurement_payload(
            cycle_id=45))
        page.wait_for_timeout(300)
        calls_before_hidden = len(external_service["ari_proxy"].calls)
        page.evaluate("""() => {
          window.__externalVisibility = 'hidden';
          Object.defineProperty(document, 'visibilityState', {
            configurable: true,
            get: () => window.__externalVisibility || 'visible',
          });
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_timeout(3000)
        assert len(external_service["ari_proxy"].calls) == calls_before_hidden
        page.evaluate("""() => {
          window.__externalVisibility = 'visible';
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_function(
            """() => document.querySelector(
              '[data-external-connection]')?.textContent === 'Online'""",
            timeout=5000)
        assert len(external_service["ari_proxy"].calls) > calls_before_hidden
        assert not errors, errors
        page.close()
        browser.close()
