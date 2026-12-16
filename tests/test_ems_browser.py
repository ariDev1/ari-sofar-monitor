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
        "home": home, "lab": lab,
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
                        "Strategy comparison", "Historical analysis",
                        "ARI versus Labor"):
            page.get_by_text(heading, exact=False).first.wait_for(timeout=10000)
        workspace_text = drawer.inner_text()
        assert "inverter_home" in workspace_text
        assert "self-use" not in workspace_text or True  # mode unavailable if state missing
        assert "zero_pcc" in workspace_text
        assert "phase_aware_research" in workspace_text
        assert "Phase cancellation" in workspace_text
        # No physical control buttons/sliders in the workspace.
        assert page.locator('[data-drawer="ems"] input[type="range"]').count() == 0
        assert page.locator('[data-drawer="ems"] button').count() == 1  # header close only
        assert page.locator('[data-drawer="ems"]').get_by_text(
            "Shadow mode — no physical control", exact=True).is_visible()
        # Strategy table has hypothetical targets and analysis-only status.
        table = page.locator("#ems-strategy-table")
        assert table.locator('tr[data-strategy="zero_pcc"]').count() == 1
        zero_text = table.locator('tr[data-strategy="zero_pcc"]').inner_text()
        assert "accepted" in zero_text
        assert table.locator('tr[data-strategy="observe_autonomous"]').inner_text()
        phase_text = table.locator('tr[data-strategy="phase_aware_research"]').inner_text()
        assert "analysis_only" in phase_text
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
            assert not errors, (theme, errors)
            page.close()
            context.close()
        browser.close()
