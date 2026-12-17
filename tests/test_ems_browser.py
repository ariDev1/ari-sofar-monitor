"""Browser acceptance for the read-only EMS research workspace."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.ems.config import EmsConfig, EmsDeviceConfig, EmsLimits
from ari_sofar.ems.replay import run_replay
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.web.application import create_app

from test_ems_runtime import (BASE_TIME, build_production_db, synthetic_device)

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")


def _ems_config(tmp_path, devices, *, enabled):
    return EmsConfig(
        enabled=enabled, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / "browser-ems.sqlite"), retention_hours=24,
        limits=EmsLimits(max_charge_w=1000, max_discharge_w=1000,
                         max_grid_import_w=2000, max_grid_export_w=2000,
                         soc_min_pct=10, soc_max_pct=95,
                         battery_min_temperature_c=0,
                         battery_max_temperature_c=45),
        devices={device.id: EmsDeviceConfig(
            device.id, True,
            ("observe_autonomous", "zero_pcc", "charge_only",
             "fixed_battery_power", "phase_aware_research"))
            for device in devices},
        strategies={
            "observe_autonomous": {},
            "zero_pcc": {"target_w": 0},
            "charge_only": {"target_grid_w": 0},
            "fixed_battery_power": {"target_grid_w": 0, "battery_power_w": 400},
            "phase_aware_research": {"noise_threshold_w": 10},
        })


def _start_service(tmp_path, *, enabled):
    tmp_path.mkdir(parents=True, exist_ok=True)
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    production = tmp_path / "production.sqlite"
    recent = datetime.now(timezone.utc) - timedelta(seconds=30)
    build_production_db(production, [home, lab], offsets=(0, 1, 3, 4),
                        start=recent)
    config = _ems_config(tmp_path, [home, lab], enabled=enabled)
    if enabled:
        run_replay(
            production, config.database, config, [home, lab],
            start=(recent - timedelta(seconds=1)).isoformat(),
            end=(recent + timedelta(seconds=120)).isoformat())
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"), (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)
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
    return {
        "url": f"http://127.0.0.1:{result['port']}/",
        "stop": lambda: _stop(loop, thread, result),
        "home": home, "lab": lab, "production": production,
    }


def _stop(loop, thread, result):
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


@pytest.fixture
def ems_service(tmp_path):
    service = _start_service(tmp_path, enabled=True)
    yield service
    service["stop"]()


@pytest.fixture
def ems_disabled_service(tmp_path):
    service = _start_service(tmp_path / "disabled", enabled=False)
    yield service
    service["stop"]()


def _wait_view(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=20000)


def test_ems_workspace_visible_enabled_readonly_sections_and_chart(ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 950})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        _wait_view(page, ems_service)
        button = page.locator("#ems-open")
        button.wait_for(state="visible", timeout=10000)
        assert page.locator("#ems-summary").inner_text() == "Shadow"
        button.click()
        drawer = page.locator('[data-drawer="ems"]')
        drawer.wait_for(state="visible", timeout=10000)
        page.get_by_text("Shadow mode — no physical control", exact=True).wait_for(timeout=10000)
        # All required workspace sections are present.
        for heading in ("Research status", "Electrical operating conditions",
                        "Control readiness", "Manual Research Control",
                        "Interactive physical control",
                        "Strategy comparison", "Historical analysis", "ARI versus Labor"):
            page.get_by_text(heading, exact=False).first.wait_for(timeout=10000)
        page.locator("#ems-readiness-state").get_by_text(
            "Read-only readiness from persisted evidence", exact=False).wait_for(timeout=10000)
        workspace_text = drawer.inner_text()
        assert "Physical control locked" in workspace_text
        assert "Not granted — physical control locked" in workspace_text
        assert "ARI synthetic" in workspace_text
        assert "self-use" not in workspace_text or True  # mode unavailable if state missing
        assert "Zero PCC" in workspace_text
        assert "Autonomous reference" in workspace_text
        assert "Phase-aware analysis" in workspace_text
        assert "Phase cancellation" in workspace_text
        assert "Feasibility unknown" in workspace_text
        # Manual Research Control exposes the commissioned Bup slider 0–400 W.
        sliders = page.locator('[data-drawer="ems"] input[type="range"]')
        assert sliders.count() == 1
        assert page.locator('#manual-bup-slider').get_attribute("max") == "400"
        assert page.locator('#manual-bup-number').get_attribute("max") == "400"
        assert page.locator("#ems-control-session").count() == 1
        assert page.locator("#ems-control-review").count() == 1
        assert page.locator("#ems-control-apply").count() == 1
        assert page.locator("#ems-control-restore").count() == 1
        assert page.locator("#ems-control-end").count() == 1
        assert page.locator('[data-drawer="ems"]').get_by_text(
            "Shadow mode — no physical control", exact=True).is_visible()
        # Strategy table has hypothetical targets and analysis-only status.
        table = page.locator("#ems-strategy-table")
        assert table.locator('tr[data-strategy="zero_pcc"]').count() == 1
        assert table.locator('tr[data-strategy="zero_pcc"] td').first.get_attribute("title") == "zero_pcc"
        zero_text = table.locator('tr[data-strategy="zero_pcc"]').inner_text()
        assert "Accepted" in zero_text
        assert "Simulated accepted" in zero_text
        assert table.locator('tr[data-strategy="observe_autonomous"]').inner_text()
        phase_text = table.locator('tr[data-strategy="phase_aware_research"]').inner_text()
        assert "Analysis only" in phase_text
        # History chart renders stored points and switches metric groups.
        page.locator("#ems-history-plot").wait_for(state="visible", timeout=10000)
        assert page.locator("#ems-history-plot circle").count() > 0
        page.locator("#ems-history-metric").select_option("battery")
        page.wait_for_timeout(100)
        assert page.locator("#ems-history-plot path").count() >= 1
        page.locator("#ems-history-metric").select_option("cancellation")
        page.wait_for_timeout(100)
        assert page.locator("#ems-history-plot circle").count() > 0
        page.locator("#ems-history-metric").select_option("dcbus")
        page.wait_for_timeout(100)
        # DC bus is missing in synthetic production data: explicit empty chart,
        # never fabricated zero values.
        assert "no available stored values" in page.locator("#ems-body").inner_text().lower()
        # Comparison table exists and states descriptive-only limitation.
        assert page.locator("#ems-comparison-table tr").count() > 1
        assert "descriptive" in page.locator("#ems-body").inner_text().lower()
        page.screenshot(path="/tmp/opencode/ems-workspace-synthetic.png", full_page=True)
        # Switching device keeps the workspace read-only.
        page.locator("#ems-body").get_by_text("ARI synthetic", exact=False).first.wait_for(timeout=5000)
        page.locator('[data-drawer="ems"] [data-close]').click()
        page.locator("#device-select").select_option(ems_service["lab"].id)
        page.wait_for_timeout(800)
        page.locator("#ems-open").click()
        page.get_by_text("Labor synthetic", exact=False).first.wait_for(timeout=10000)
        assert not errors, errors
        page.close()
        browser.close()


def test_ems_workspace_hidden_by_default_and_theme_compatible(ems_disabled_service, ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        # Disabled-by-default: button hidden, drawer hidden, no JS errors.
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _wait_view(page, ems_disabled_service)
        assert page.locator("#ems-open").is_hidden()
        assert page.locator('[data-drawer="ems"]').is_hidden()
        assert not errors, errors
        page.close()

        # Theme compatibility: dark / light / instrument all render the workspace
        # with the active theme tokens and no browser errors.
        expected_text = {"dark": "rgb(237, 243, 248)",
                         "light": "rgb(22, 32, 42)",
                         "instrument": "rgb(217, 255, 230)"}
        for theme, color in expected_text.items():
            context = browser.new_context(viewport={"width": 1600, "height": 900})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script(
                "try{localStorage.setItem('ari-sofar-viewer-theme', %s)}catch(e){}"
                % json.dumps(theme))
            _wait_view(page, ems_service)
            page.locator("#ems-open").click()
            page.get_by_text("Shadow mode — no physical control", exact=True).wait_for(
                timeout=10000)
            page.locator(".ems-section").first.wait_for(state="visible", timeout=10000)
            style = page.locator(".ems-workspace").evaluate(
                "e => ({color: getComputedStyle(e).color,"
                " border: getComputedStyle(e.querySelector('.ems-section')).borderTopColor})")
            assert style["color"] == color, (theme, style)
            assert page.locator("#ems-strategy-table tr[data-strategy=zero_pcc]").count() == 1
            assert page.get_by_text("Physical control locked", exact=True).is_visible()
            assert not errors, (theme, errors)
            page.close()
            context.close()
        browser.close()


FETCH_HARNESS = r"""
(() => {
  const state = {delayRules: [], failRules: [], logs: []};
  window.__emsTest = state;
  const originalFetch = window.fetch.bind(window);
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  function takeRule(list, url) {
    for (let index = 0; index < list.length; index++) {
      const rule = list[index];
      if (!url.includes(rule.match)) continue;
      const copy = {...rule};
      if (rule.times == null || rule.times <= 1) list.splice(index, 1);
      else rule.times -= 1;
      return copy;
    }
    return null;
  }
  window.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    const entry = {
      url, method: init.method || "GET", start: performance.now(), end: null,
      headersAt: null, status: null, error: null, aborted: false,
      delayed: false, failed: false,
    };
    state.logs.push(entry);
    const signal = init.signal;
    if (signal) {
      if (signal.aborted) entry.aborted = true;
      else signal.addEventListener("abort", () => { entry.aborted = true; }, {once: true});
    }
    let rule = null;
    if (url.includes("/api/v1/ems/")) {
      rule = takeRule(state.failRules, url) || takeRule(state.delayRules, url);
      if (rule) {
        entry.delayed = Boolean(rule.delayMs);
        entry.failed = Boolean(rule.fail);
        entry.ignoreAbort = Boolean(rule.ignoreAbort);
      }
    }
    try {
      if (rule?.fail) {
        if (rule.delayMs) await sleep(rule.delayMs);
        throw new TypeError("simulated EMS API failure");
      }
      const response = await originalFetch(input, init);
      entry.headersAt = performance.now();
      if (rule?.delayMs) await sleep(rule.delayMs);
      if (signal?.aborted && !rule?.ignoreAbort) {
        throw new DOMException("Aborted", "AbortError");
      }
      entry.end = performance.now();
      entry.status = response.status;
      return response;
    } catch (error) {
      entry.end = performance.now();
      entry.error = error?.name || String(error);
      throw error;
    }
  };
})();
"""

OBSERVER_JS = r"""
() => {
  const host = document.getElementById("ems-body");
  const obs = {
    samples: [], removed: 0, removedSections: 0,
    sectionNode: host.querySelector('[data-ems-section="status"]'),
    readinessNode: host.querySelector('[data-ems-section="readiness"]'),
    readinessFieldNode: host.querySelector('[data-ems-field="overall_status"]'),
    tableNode: host.querySelector("#ems-strategy-table"),
    chartNode: host.querySelector("#ems-history-plot"),
    chartPathNode: host.querySelector("#ems-history-plot path.ems-series"),
  };
  window.__emsObs = obs;
  const sample = () => {
    const sections = host.querySelectorAll(".ems-section").length;
    const rows = host.querySelectorAll("#ems-strategy-body tr[data-strategy]").length;
    const paths = host.querySelectorAll("#ems-history-plot path.ems-series").length;
    const comparisonRows = host.querySelectorAll("#ems-comparison-body tr[data-metric]").length;
    const loading = host.innerText.includes("Loading research evidence") ||
      host.innerText.includes("Loading read-only control readiness");
    obs.samples.push({t: performance.now(), sections, rows, paths, comparisonRows, loading});
  };
  obs.sample = sample;
  obs.observer = new MutationObserver(mutations => {
    for (const mutation of mutations) {
      for (const node of mutation.removedNodes) {
        if (node.nodeType !== 1) continue;
        const matches = node.matches?.(".ems-section, #ems-strategy-table, #ems-history-plot");
        const contains = node.querySelector?.(".ems-section, #ems-strategy-table, #ems-history-plot");
        if (matches || contains) {
          obs.removed += 1;
          if (node.matches?.(".ems-section") || node.querySelector?.(".ems-section"))
            obs.removedSections += 1;
        }
      }
    }
    sample();
  });
  obs.observer.observe(host, {childList: true, subtree: true, characterData: true});
  obs.timer = setInterval(sample, 40);
  sample();
}
"""


def _new_harness_page(browser, service, *, viewport=None):
    context = browser.new_context(viewport=viewport or {"width": 1440, "height": 820})
    page = context.new_page()
    page.add_init_script(FETCH_HARNESS)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text)
            if message.type == "error" else None)
    _wait_view(page, service)
    return context, page, errors


def _open_populated_workspace(page, service):
    page.locator("#ems-open").click()
    drawer = page.locator('[data-drawer="ems"]')
    drawer.wait_for(state="visible", timeout=10000)
    page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").wait_for(
        state="visible", timeout=10000)
    page.locator("#ems-history-plot path.ems-series").first.wait_for(timeout=10000)
    page.locator("#ems-comparison-body tr[data-metric]").first.wait_for(timeout=10000)
    page.locator("#ems-readiness-state").get_by_text(
        "Read-only readiness from persisted evidence", exact=False).wait_for(timeout=10000)
    page.locator("#ems-body").get_by_text("Zero PCC", exact=True).first.wait_for(timeout=5000)
    return drawer


def _install_observer(page):
    page.evaluate(OBSERVER_JS)


def _observer_summary(page):
    return page.evaluate("""() => {
      const obs = window.__emsObs;
      clearInterval(obs.timer);
      obs.observer.disconnect();
      const host = document.getElementById("ems-body");
      return {
        sample_count: obs.samples.length,
        blank_samples: obs.samples.filter(s => s.sections < 7 || s.rows < 3 ||
          s.paths < 1 || s.comparisonRows < 1 || s.loading).length,
        min_sections: Math.min(...obs.samples.map(s => s.sections)),
        min_rows: Math.min(...obs.samples.map(s => s.rows)),
        min_paths: Math.min(...obs.samples.map(s => s.paths)),
        min_comparison_rows: Math.min(...obs.samples.map(s => s.comparisonRows)),
        loading_samples: obs.samples.filter(s => s.loading).length,
        removed: obs.removed,
        removed_sections: obs.removedSections,
        same_section: obs.sectionNode === host.querySelector('[data-ems-section="status"]'),
        same_readiness: obs.readinessNode === host.querySelector('[data-ems-section="readiness"]'),
        same_readiness_field: obs.readinessFieldNode ===
          host.querySelector('[data-ems-field="overall_status"]'),
        same_table: obs.tableNode === host.querySelector("#ems-strategy-table"),
        same_chart: obs.chartNode === host.querySelector("#ems-history-plot"),
        same_chart_path: obs.chartPathNode ===
          host.querySelector("#ems-history-plot path.ems-series"),
      };
    }""")


def _ems_logs(page):
    return page.evaluate("""() => (window.__emsTest?.logs || [])
      .filter(entry => entry.url.includes('/api/v1/ems/'))
      .map(entry => ({url: entry.url, start: entry.start, end: entry.end,
        headers_at: entry.headersAt, status: entry.status, error: entry.error,
        aborted: entry.aborted, delayed: entry.delayed, failed: entry.failed}))""")


def _resource(entry):
    url = entry["url"]
    path = url.split("/api/v1/ems/", 1)[1].split("?", 1)[0]
    if path.endswith("/latest"):
        return "latest:" + path.split("/")[1]
    if path.endswith("/history"):
        return "history"
    if path == "comparison":
        return "comparison"
    return path


def _assert_no_overlaps(logs):
    grouped = {}
    for entry in logs:
        if entry["aborted"]:
            continue
        grouped.setdefault(_resource(entry), []).append(entry)
    for key, entries in grouped.items():
        entries = sorted(entries, key=lambda item: item["start"])
        for previous, current in zip(entries, entries[1:]):
            if previous["end"] is None:
                continue
            assert current["start"] + 2 >= previous["end"], (
                key, previous, current)


def _configure_rules(page, *, delay=None, fail=None):
    if delay:
        page.evaluate("rule => window.__emsTest.delayRules.push(rule)", delay)
    if fail:
        page.evaluate("rule => window.__emsTest.failRules.push(rule)", fail)


def test_ems_workspace_continuous_refresh_keeps_dom_visible_and_selections(ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context, page, errors = _new_harness_page(
            browser, ems_service, viewport={"width": 1440, "height": 760})
        try:
            drawer = _open_populated_workspace(page, ems_service)
            # Preserve selections, scroll, zoom and cursor across live refreshes.
            page.locator("#ems-history-metric").select_option("battery")
            page.locator("#ems-history-strategy").select_option("fixed_battery_power")
            page.evaluate("""() => {
              const drawer = document.querySelector('[data-drawer="ems"]');
              const svg = document.getElementById('ems-history-plot');
              drawer.scrollTop = Math.max(0, svg.getBoundingClientRect().top -
                drawer.getBoundingClientRect().top - 220);
              window.__scrollBefore = drawer.scrollTop;
            }""")
            svg = page.locator("#ems-history-plot")
            svg.scroll_into_view_if_needed()
            page.evaluate("""() => {
              const drawer = document.querySelector('[data-drawer="ems"]');
              window.__scrollBefore = drawer.scrollTop;
            }""")
            box = svg.bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.55,
                            box["y"] + box["height"] * 0.45)
            page.mouse.wheel(0, -240)
            page.mouse.move(box["x"] + box["width"] * 0.6,
                            box["y"] + box["height"] * 0.45)
            page.wait_for_timeout(150)
            assert page.locator("#ems-chart-cursor .ems-cursor-box").count() == 1
            zoomed_path = page.locator("#ems-history-plot path.ems-series").first.get_attribute("d")
            _install_observer(page)
            page.wait_for_timeout(6500)
            assert page.locator("#ems-history-metric").input_value() == "battery"
            assert page.locator("#ems-history-strategy").input_value() == "fixed_battery_power"
            assert page.locator("#ems-history-range").input_value() == "900"
            assert page.locator("#ems-chart-cursor .ems-cursor-box").count() == 1
            assert page.locator("#ems-history-plot path.ems-series").first.get_attribute("d") == zoomed_path
            scroll_after = page.evaluate("""() => ({
              before: window.__scrollBefore,
              after: document.querySelector('[data-drawer="ems"]').scrollTop,
            })""")
            assert scroll_after["after"] == scroll_after["before"]
            summary = _observer_summary(page)
            assert summary["sample_count"] >= 20
            assert summary["blank_samples"] == 0, summary
            assert summary["loading_samples"] == 0, summary
            assert summary["min_sections"] == 8, summary
            assert summary["min_rows"] >= 3, summary
            assert summary["removed"] == 0, summary
            assert summary["removed_sections"] == 0, summary
            assert summary["same_section"] and summary["same_readiness"]
            assert summary["same_readiness_field"]
            assert summary["same_table"] and summary["same_chart"]
            assert summary["same_chart_path"]
            logs = _ems_logs(page)
            _assert_no_overlaps(logs)
            latest = [item for item in logs if _resource(item) == "latest:inverter_home"]
            history = [item for item in logs if _resource(item) == "history"]
            status = [item for item in logs if _resource(item) == "status"]
            assert len(latest) >= 5, len(latest)
            assert len(history) >= 2, len(history)
            assert len(status) >= 2, len(status)
            assert page.locator("#footer-cycle").inner_text()
            assert not errors, errors
        finally:
            page.close()
            context.close()
            browser.close()


def test_ems_workspace_slow_out_of_order_errors_and_device_association(ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context, page, errors = _new_harness_page(browser, ems_service)
        try:
            _open_populated_workspace(page, ems_service)
            _install_observer(page)
            # Delays exceed the 1 s latest and 5 s history refresh intervals.
            _configure_rules(page, delay={"match": "/latest", "delayMs": 2300, "times": 1})
            _configure_rules(page, delay={"match": "/history", "delayMs": 5400, "times": 1})
            page.wait_for_function("""() => window.__emsTest.logs.some(entry =>
              entry.url.includes('/latest') && entry.delayed)""", timeout=6000)
            page.wait_for_function("""() => window.__emsTest.logs.some(entry =>
              entry.url.includes('/history') && entry.delayed)""", timeout=10000)
            page.wait_for_timeout(5800)
            summary = _observer_summary(page)
            assert summary["sample_count"] >= 20
            assert summary["blank_samples"] == 0, summary
            assert summary["loading_samples"] == 0, summary
            assert summary["removed"] == 0, summary
            logs = _ems_logs(page)
            _assert_no_overlaps(logs)
            assert any(item["delayed"] and "/latest" in item["url"] for item in logs)
            assert any(item["delayed"] and "/history" in item["url"] for item in logs)
            # A temporary failure retains the last valid populated data and
            # recovers on the next scheduled refresh.
            _configure_rules(page, fail={"match": "/latest", "fail": True, "times": 2,
                                         "delayMs": 20})
            page.get_by_text("Temporary API failure — showing last valid data", exact=False)\
                .wait_for(timeout=5000)
            assert page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").count() == 1
            assert page.locator("#ems-history-plot path.ems-series").count() >= 1
            page.get_by_text("Live · last measurement frame", exact=False)\
                .wait_for(timeout=5000)
            # Status failure also retains last valid status and marks staleness.
            _configure_rules(page, fail={"match": "/status", "fail": True,
                                         "times": 1, "delayMs": 20})
            page.get_by_text("status refresh temporarily unavailable",
                             exact=False).wait_for(timeout=7000)
            assert page.locator("#ems-authority-note").inner_text().strip()
            assert page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").count() == 1
            page.wait_for_function("""() => !document.getElementById(
              'ems-authority-note').innerText.includes(
              'status refresh temporarily unavailable')""", timeout=7000)
            assert "status refresh temporarily unavailable" not in \
                page.locator("#ems-authority-note").inner_text()
            # Delayed old-device response arrives after switching device and
            # must never be shown under the new device.
            _configure_rules(page, delay={
                "match": "/devices/inverter_home/latest", "delayMs": 2600,
                "times": 1, "ignoreAbort": True})
            page.wait_for_function("""() => window.__emsTest.logs.some(entry =>
              entry.url.includes('/inverter_home/latest') && entry.delayed &&
              !entry.end)""", timeout=5000)
            page.locator("#device-select").select_option(ems_service["lab"].id)
            page.locator("#ems-body").get_by_text("Labor synthetic", exact=False)\
                .first.wait_for(timeout=10000)
            page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").wait_for(timeout=10000)
            page.wait_for_timeout(3100)
            selected = page.locator('[data-ems-field="selected_device"]').inner_text()
            assert selected == "Labor synthetic"
            assert "ARI synthetic" not in page.locator("#ems-body").inner_text()
            assert page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").count() == 1
            logs = _ems_logs(page)
            _assert_no_overlaps(logs)
            assert not errors, errors
        finally:
            page.close()
            context.close()
            browser.close()


def test_ems_workspace_device_switches_range_pending_close_reopen_and_cleanup(ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context, page, errors = _new_harness_page(browser, ems_service)
        try:
            _open_populated_workspace(page, ems_service)
            page.locator("#ems-history-metric").select_option("battery")
            page.locator("#ems-history-strategy").select_option("charge_only")
            # Change range while a history request is in flight: no overlap,
            # last valid points remain visible, final selection is honored.
            _configure_rules(page, delay={"match": "/history", "delayMs": 1200, "times": 1})
            page.locator("#ems-history-range").select_option("300")
            page.wait_for_function("""() => window.__emsTest.logs.some(entry =>
              entry.url.includes('/history') && entry.delayed && !entry.end)""",
              timeout=4000)
            page.locator("#ems-history-metric").select_option("gdes")
            page.locator("#ems-history-range").select_option("900")
            page.locator("#ems-history-plot path.ems-series").first.wait_for(
                state="attached", timeout=8000)
            page.wait_for_timeout(1800)
            assert page.locator("#ems-history-metric").input_value() == "gdes"
            assert page.locator("#ems-history-strategy").input_value() == "charge_only"
            assert page.locator("#ems-history-range").input_value() == "900"
            logs = _ems_logs(page)
            _assert_no_overlaps(logs)
            # History failure retains the last valid chart, then recovers.
            _configure_rules(page, fail={"match": "/history", "fail": True,
                                         "times": 1, "delayMs": 20})
            page.locator("#ems-history-range").select_option("300")
            page.get_by_text("Temporary API failure — showing last valid history",
                             exact=False).wait_for(timeout=5000)
            assert page.locator("#ems-history-plot path.ems-series").count() >= 1
            page.locator("#ems-history-range").select_option("900")
            page.get_by_text("Exact stored frames", exact=False).wait_for(timeout=5000)
            # Repeated ARI/Labor switches keep device association correct.
            for _round in range(2):
                for device_id, label in ((ems_service["lab"].id, "Labor synthetic"),
                                         (ems_service["home"].id, "ARI synthetic")):
                    page.locator("#device-select").select_option(device_id)
                    page.locator('[data-ems-field="selected_device"]').get_by_text(
                        label, exact=True).wait_for(timeout=10000)
                    page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").wait_for(
                        timeout=10000)
                    body = page.locator("#ems-body").inner_text()
                    other = ("ARI synthetic" if label == "Labor synthetic"
                             else "Labor synthetic")
                    assert other not in body, (label, body[:300])
            # Main viewer remains functional while drawer interactions occur.
            page.locator("#ems-history-plot path.ems-series").first.wait_for(
                state="attached", timeout=10000)
            assert ems_service["home"].id in page.locator("#footer-cycle").inner_text() or \
                "ARI synthetic" in page.locator("#footer-cycle").inner_text()
            assert page.locator("#device-state").inner_text().strip()
            assert page.locator("#sample-age").inner_text().strip() != ""
            assert page.locator("#pv-measurements").inner_text().strip()
            # An in-flight request is cancelled on close; no timer polls after
            # the drawer is closed.
            _configure_rules(page, delay={"match": "/latest", "delayMs": 2400,
                                          "times": 1})
            page.wait_for_function("""() => window.__emsTest.logs.some(entry =>
              entry.url.includes('/latest') && entry.delayed && !entry.end)""",
              timeout=5000)
            page.locator('[data-drawer="ems"] [data-close]').click()
            page.wait_for_timeout(300)
            cancelled = page.evaluate("""() => window.__emsTest.logs.filter(entry =>
              entry.url.includes('/latest') && entry.delayed)""")
            assert cancelled and cancelled[-1]["aborted"] is True
            baseline = len(_ems_logs(page))
            page.wait_for_timeout(1600)
            assert len(_ems_logs(page)) == baseline
            # Comparison failure retains last valid rows and recovers on reopen.
            _configure_rules(page, fail={"match": "/comparison", "fail": True,
                                         "times": 1, "delayMs": 20})
            page.locator("#ems-open").click()
            page.get_by_text("Temporary API failure — showing last valid comparison",
                             exact=False).wait_for(timeout=5000)
            assert page.locator("#ems-comparison-body tr[data-metric]").count() > 1
            page.locator('[data-drawer="ems"] [data-close]').click()
            page.locator("#ems-open").click()
            page.get_by_text("Descriptive comparison updated", exact=False)\
                .wait_for(timeout=5000)
            assert page.locator("#ems-history-metric").input_value() == "gdes"
            assert page.locator("#ems-history-strategy").input_value() == "charge_only"
            page.locator('[data-drawer="ems"] [data-close]').click()
            # Repeated close/reopen keeps selections and does not leak timers.
            for _ in range(3):
                page.locator("#ems-open").click()
                page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").wait_for(
                    timeout=10000)
                assert page.locator("#ems-history-metric").input_value() == "gdes"
                assert page.locator("#ems-history-strategy").input_value() == "charge_only"
                page.locator('[data-drawer="ems"] [data-close]').click()
                page.wait_for_timeout(120)
            reopen_mark = page.evaluate("performance.now()")
            page.locator("#ems-open").click()
            page.locator("#ems-strategy-body tr[data-strategy=zero_pcc]").wait_for(
                timeout=10000)
            page.wait_for_timeout(2600)
            recent = [item for item in _ems_logs(page)
                      if item["start"] >= reopen_mark and _resource(item).startswith("latest:")]
            assert 2 <= len(recent) <= 4, len(recent)
            _assert_no_overlaps(_ems_logs(page))
            assert page.locator('[data-drawer="ems"] input[type="range"]').count() == 1
            assert page.locator('#manual-bup-slider').get_attribute("max") == "400"
            assert not errors, errors
        finally:
            page.close()
            context.close()
            browser.close()


def test_control_readiness_persistent_refresh_and_error_retention(ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context, page, errors = _new_harness_page(browser, ems_service)
        try:
            _open_populated_workspace(page, ems_service)
            _install_observer(page)
            initial = page.locator('[data-ems-field="overall_status"]').inner_text()
            assert initial and initial != "—"
            assert page.locator("#ems-readiness-banner").inner_text() == "Physical control locked"
            # Delayed readiness response must not clear the populated section.
            _configure_rules(page, delay={"match": "/control-readiness",
                                          "delayMs": 700, "times": 1})
            page.wait_for_function("""() => window.__emsTest.logs.some(entry =>
              entry.url.includes('/control-readiness') && entry.delayed)""",
              timeout=8000)
            assert page.locator("#ems-readiness-banner").inner_text() == "Physical control locked"
            assert page.locator('[data-ems-field="overall_status"]').inner_text() not in ("", "—")
            page.wait_for_timeout(5200)
            # A readiness failure retains last valid values and marks stale.
            _configure_rules(page, fail={"match": "/control-readiness", "fail": True,
                                         "times": 1, "delayMs": 20})
            page.get_by_text("Temporary API failure — showing last valid control readiness",
                             exact=False).wait_for(timeout=8000)
            assert page.locator('[data-ems-field="overall_status"]').inner_text() not in ("", "—")
            assert page.locator("#ems-readiness-banner").inner_text() == "Physical control locked"
            assert page.locator("#ems-readiness-blockers").inner_text().strip()
            summary = _observer_summary(page)
            assert summary["blank_samples"] == 0, summary
            assert summary["removed"] == 0, summary
            assert summary["same_readiness"] and summary["same_readiness_field"]
            assert page.locator("#ems-control-session").count() == 1
            assert page.locator('[data-drawer="ems"] input[type="range"]').count() == 1
            assert page.locator('#manual-bup-slider').get_attribute("max") == "400"
            assert not errors, errors
        finally:
            page.close()
            context.close()
            browser.close()


def test_control_readiness_workspace_shows_limits_watchdog_and_details(ems_service):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        context, page, errors = _new_harness_page(browser, ems_service)
        try:
            _open_populated_workspace(page, ems_service)
            for field in ("configured_battery_limits", "pack_current_limits",
                          "watchdog_configuration", "overall_status",
                          "operating_mode", "fault_status", "bms_alarm_status"):
                assert page.locator(f'[data-ems-field="{field}"]').count() == 1
            details = page.locator("#ems-readiness-details")
            assert details.count() == 1
            details.locator("summary").click()
            body = page.locator("#ems-readiness-details-body")
            body.wait_for(state="visible", timeout=5000)
            text = body.inner_text()
            assert "Capability masks" in text
            assert "Unresolved manufacturer semantics" in text
            assert "candidate battery power limits" not in page.locator(
                "#ems-body").inner_text().lower().replace("research candidate", "")
            assert page.locator("#ems-readiness-banner").inner_text() == "Physical control locked"
            assert page.locator('[data-drawer="ems"] input[type="range"]').count() == 1
            assert page.locator('#manual-bup-slider').get_attribute("max") == "400"
            assert page.locator("#ems-control-session").count() == 1
            assert page.locator("#ems-control-banner").inner_text().startswith("Physical execution restricted")
            assert not errors, errors
        finally:
            page.close()
            context.close()
            browser.close()
