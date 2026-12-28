"""Browser acceptance: the EMS shadow research workspace is removed from the UI."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings
from ari_sofar.ems.config import EmsConfig, EmsDeviceConfig, EmsLimits
from ari_sofar.ems.replay import run_replay
from ari_sofar.web.application import create_app
from test_ems_runtime import build_production_db, synthetic_device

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


def _start_service(tmp_path, *, enabled=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    production = tmp_path / "production.sqlite"
    recent = datetime.now(timezone.utc) - timedelta(seconds=30)
    build_production_db(production, [home, lab], offsets=(0, 1, 3, 4),
                        start=recent)
    config = _ems_config(tmp_path, [home, lab], enabled=enabled)
    if enabled:
        # Backend EMS history remains stored; only the UI workspace is removed.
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

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.run_until_complete(result["runner"].cleanup())
        loop.close()

    return {
        "url": f"http://127.0.0.1:{result['port']}/",
        "stop": stop,
        "home": home, "lab": lab, "production": production,
    }


def _wait_view(page, service):
    page.goto(service["url"])
    page.locator("#device-select option").nth(1).wait_for(state="attached", timeout=20000)
    page.locator("#history-plot circle").first.wait_for(timeout=20000)


def test_ems_shadow_research_workspace_removed_preserving_monitoring_and_control(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    service = _start_service(tmp_path, enabled=True)
    try:
        with playwright.sync_playwright() as tool:
            browser = tool.chromium.launch()
            page = browser.new_page(viewport={"width": 1500, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda message: errors.append(message.text)
                    if message.type == "error" else None)
            _wait_view(page, service)
            # EMS research workspace and dedicated research recording UI,
            # drawer, REC indicator, toggle and styles are completely gone.
            assert page.locator("#ems-open").count() == 0
            assert page.locator('[data-drawer="ems"]').count() == 0
            assert page.locator("#ems-body").count() == 0
            assert page.locator('link[href="/static/css/ems.css"]').count() == 0
            assert page.locator("#research-recording-open").count() == 0
            assert page.locator("#research-recording-panel").count() == 0
            assert page.locator("#research-recording-indicator").count() == 0
            assert page.locator("#compact-console").count() == 0
            assert page.locator('link[href^="/static/css/research-recording.css"]').count() == 0
            body_text = page.locator("body").inner_text()
            for removed in ("EMS research", "Shadow mode", "Strategy comparison",
                            "Simulated accepted", "Hypothetical strategy",
                            "Energy management research", "Research recording",
                            "Start recording", "Stop recording"):
                assert removed not in body_text, removed
            # Permanent compact main navigation remains available.
            nav = page.locator(".utility-controls")
            for label in ("Inverter Control", "Monitoring", "Log", "Tools", "Settings"):
                assert label in nav.inner_text(), label
            assert page.locator("#theme-toggle").is_visible()
            # Electrical monitoring remains the primary viewer.
            assert page.locator("#history-plot").is_visible()
            assert page.locator("#measurement-indicator-legend").count() == 1
            assert page.locator("#pv-measurements").is_visible()
            assert page.locator("#battery-measurements").is_visible()
            # Physical inverter control remains available as the dedicated button.
            assert page.locator("#control-open").is_visible()
            page.locator("#control-open").click()
            page.locator("#inverter-control-panel").wait_for(state="visible", timeout=10000)
            page.locator("#control-settings-card").wait_for(state="visible", timeout=10000)
            assert page.locator(".ac-section").is_visible()
            assert page.locator("#ems-strategy-table").count() == 0
            assert page.locator("#ems-comparison-table").count() == 0
            assert page.locator("#ems-readiness-state").count() == 0
            # Backend EMS status/history remains available for historical data.
            status = page.evaluate("""async () => {
              const response = await fetch('/api/v1/ems/status');
              return {status: response.status, body: await response.json()};
            }""")
            assert status["status"] == 200
            assert status["body"]["enabled"] is True
            for obsolete in ("/static/js/ems.js", "/static/css/ems.css",
                             "/static/js/research-recording.js",
                             "/static/css/research-recording.css"):
                response = page.request.get(service["url"].rstrip("/") + obsolete)
                assert response.status == 404, (obsolete, response.status)
            for path in ("/api/v1/ems/recording",
                         "/api/v1/ems/recording/sessions"):
                response = page.request.get(service["url"].rstrip("/") + path)
                assert response.status == 404, (path, response.status)
            for path in ("/api/v1/ems/recording/start",
                         "/api/v1/ems/recording/stop"):
                # Removed API routes must be reached through the same JSON
                # media-type contract as other API mutations; a non-JSON
                # body is still rejected with 415 by security middleware.
                response = page.request.post(
                    service["url"].rstrip("/") + path, data="{}",
                    headers={"Content-Type": "application/json"})
                assert response.status == 404, (path, response.status)
                rejected = page.request.post(
                    service["url"].rstrip("/") + path, data="{}",
                    headers={"Content-Type": "text/plain"})
                assert rejected.status == 415, (path, rejected.status)
            assert not [url for url in page.evaluate(
                "() => performance.getEntriesByType('resource').map(e => e.name)")
                if "/ems/recording" in url or "research-recording" in url]
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        service["stop"]()
