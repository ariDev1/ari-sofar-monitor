"""Device Details tab rendering with an operational database fixture.

The fixture models a workstation that is acquiring normally: historical
measurements exist, device metadata and BMS evidence exist, and extended
diagnostics are disabled (``diagnostics_policy = disabled``) so the
extended-diagnostics API returns an empty ``plans`` object.

Every tab is selected programmatically and its rendered content is asserted.
Tab-button existence alone is not treated as coverage, and no physical device
is contacted: the transports and database are synthetic.
"""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

import pytest
from aiohttp import web

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings, Settings
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app

ROOT = Path(__file__).parents[1]

# Two realistic configurations: an ARI-like installation with declared AC/PV/
# battery support, and a Labor-like installation whose mask reports the phase
# active-power registers unsupported.
PROFILES = {
    "ari": {
        "device_id": "inverter_home",
        "name": "ARI SYNTHETIC",
        "catalogue": "sofar_hyd_g3",
        "words": {
            0x0480: 0xFFFF, 0x0481: 0xFFFF, 0x0482: 0xFFFF, 0x0483: 0xFFFF,
            0x0484: 5001, 0x0485: 1234, 0x0487: 1300,
            0x048D: 2301, 0x048E: 512, 0x048F: 1180,
            0x0498: 2295, 0x0499: 505, 0x049A: 1160,
            0x04A3: 2308, 0x04A4: 498, 0x04A5: 1150,
            0x0584: 3801, 0x0585: 105, 0x0586: 399,
            0x0588: 3795, 0x0589: 101, 0x058A: 383,
            0x0604: 5120, 0x0605: 250, 0x0606: 128, 0x0607: 875,
        },
        "battery_power_total_raw": 0xFFF6,  # documented I16 candidate = -1.0 kW
    },
    "labor": {
        "device_id": "inverter_lab",
        "name": "LABOR SYNTHETIC",
        "catalogue": "sofar_hyd_g3_v05",
        "words": {
            # Observed Labor mask: phase active power declared unsupported.
            0x0480: 0, 0x0481: 49944, 0x0482: 25356, 0x0483: 24895,
            0x0484: 5000, 0x0485: 30,
            0x048D: 2300, 0x048E: 200, 0x048F: 30,
            0x0498: 2290, 0x0499: 200, 0x049A: 10,
            0x04A3: 2310, 0x04A4: 200, 0x04A5: 0xFFF6,
            0x0584: 0, 0x0585: 0, 0x0586: 0,
            0x0604: 0, 0x0605: 0xFFCE, 0x0606: 0xFFF0, 0x0607: 0,
        },
        "battery_power_total_raw": None,
    },
}


class OperationalTransport:
    """Synthetic inverter returning plausible FC03 words; no device access."""

    def __init__(self, words, total_power):
        self.words = dict(words)
        self.words[0x0485] = total_power

    def read_holding_registers(self, address, count):
        return [self.words.get(address + offset, 0) for offset in range(count)]

    def disconnect(self):
        pass


def _store_metadata(store, device, when, battery_power_total_raw=None):
    """One completed device-metadata snapshot with identity and BMS evidence."""
    snapshot_id = f"{device.id}-metadata"
    store.begin_auxiliary(snapshot_id, device.id, "device_metadata", when.isoformat(),
                          "sofar_g3_aux_122_research", "0.4.0-candidate4",
                          "ari-sofar-aux/0.4.0", "unknown_firmware_applicability")
    blocks = [
        ("dsp_master_firmware", 0x0453, 4, (0x5631, 0x3230, 0x3030, 0x35),
         "V120005", "text", "Controller firmware · master DSP"),
        ("hardware_version", 0x044D, 2, (0x5631, 0x2E32),
         "V1.2", "text", "Hardware version"),
        ("modbus_protocol_version", 0x0044, 1, (0x0136,),
         "01.36", "text", "Modbus protocol version"),
        ("inverter_rated_power", 0x06ED, 1, (1000,),
         10000.0, "W", "Rated AC power"),
        ("bms_manufacturer", 0x9007, 4, (0x4254, 0x5320, 0x354B, 0x0000),
         "BTS 5K", "text", "Battery identification"),
        ("bms_version", 0x900B, 1, (10033,),
         10033, "raw", "BMS version code"),
        ("bms_pack_layout", 0x900D, 1, (0x0201,),
         513, "raw", "Battery pack layout"),
        ("bms_alarms", 0x9016, 2, (0x0000, 0x1000),
         268435456, "bitmask", "BMS status words"),
        ("battery_cycle_count", 0x060A, 1, (421,),
         421, "cycle", "Charge cycles"),
        ("battery_capacity_total", 0x0668, 1, (875,),
         87.5, "%", "Total SOC"),
        ("bms_online_groups", 0x9022, 1, (3,),
         3, "bitmask", "Battery groups online"),
    ]
    for parameter_id, address, count, words, value, unit, definition in blocks:
        block_id = store.add_auxiliary_block(
            snapshot_id, parameter_id,
            BlockResult(parameter_id, address, count, when, when, 1,
                        tuple(words), "success"))
        store.add_auxiliary_value(block_id, value, unit, None,
                                  "documented_unverified", definition,
                                  "ari-sofar-aux/0.4.0")
    if battery_power_total_raw is not None:
        block_id = store.add_auxiliary_block(
            snapshot_id, "battery_power_total_raw",
            BlockResult("battery_power_total_raw", 0x0667, 1, when, when, 1,
                        (battery_power_total_raw,), "success"))
        store.add_auxiliary_value(block_id, battery_power_total_raw, "raw", None,
                                  "documented_unverified",
                                  "Stored U16 raw word; signed view is separate",
                                  "ari-sofar-core/0.6.4")
    store.finish_auxiliary(snapshot_id, when.isoformat(), status="completed")


def build_operational_database(path, profile_name):
    profile = PROFILES[profile_name]
    catalogue = load_catalogue(ROOT / "registers" / f"{profile['catalogue']}.toml")
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    device = replace(base, id=profile["device_id"], name=profile["name"],
                     catalogue=profile["catalogue"], address="SET_LOCALLY",
                     enabled=True, diagnostics_policy="disabled")
    store = Store(path)
    start = datetime.now(timezone.utc) - timedelta(seconds=12)
    for index, total_power in enumerate((1234, 1250, 1240, 1230)):
        transport = OperationalTransport(profile["words"], total_power)
        cycle_id, _, _ = acquire_cycle(device, transport, catalogue, store)
        at = start + timedelta(seconds=index * 2)
        with store.db:
            store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                             (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
            store.db.execute("UPDATE measurements SET request_started_at=?,response_received_at=? "
                             "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
    _store_metadata(store, device, start + timedelta(seconds=10),
                    profile["battery_power_total_raw"])
    store.close()
    return device, catalogue


@pytest.fixture(params=sorted(PROFILES))
def operational_service(request, tmp_path):
    database = tmp_path / f"operational-{request.param}.sqlite"
    device, catalogue = build_operational_database(database, request.param)
    app = create_app(Settings(str(database), str(ROOT / "registers/sofar_hyd_g3.toml"),
                              (device,)),
                     {device.id: catalogue}, database, start_workers=False)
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
    yield {"url": f"http://127.0.0.1:{result['port']}/", "device": device,
           "profile": request.param}
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def _open_device_drawer(page):
    page.locator('button[data-open="device"]').click()
    page.locator("#device-body .current-cycle").wait_for(timeout=8000)


def _select_tab(page, tab):
    page.locator(f"button[data-device-tab={tab}]").click()
    panel = page.locator(f"[data-device-panel={tab}]")
    panel.wait_for(state="visible", timeout=5000)
    return panel


TAB_CONTENT = {
    "overview": ["Latest completed cycle", "Configured device"],
    "diagnostics": ["Inverter fault and status words", "Fault evidence",
                    "Extended diagnostics are disabled"],
    "internal": ["Internal measurements · independent latest-success evidence"],
    "battery": ["Battery observations · equipment-reported candidates", "BTS 5K"],
    "pcc": ["PCC measurement source"],
    "identity": ["Inverter observations · awaiting independent validation",
                 "dsp_master_firmware"],
    "raw": ["Open full Raw registers drawer"],
}


def test_browser_device_details_every_tab_renders_stored_evidence(operational_service):
    """Disabled extended diagnostics must not suppress any existing tab."""
    playwright = pytest.importorskip("playwright.sync_api")
    errors = []
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(operational_service["url"])
        page.locator("#footer-cycle").get_by_text(
            operational_service["device"].name, exact=False).wait_for(timeout=15000)
        page.wait_for_function(
            "() => Number.parseInt(document.getElementById('history-count')?.textContent || '0', 10) >= 4",
            timeout=15000)
        assert int(page.locator("#history-count").inner_text()) >= 4
        _open_device_drawer(page)
        tabs = page.locator("[data-device-tab]").evaluate_all(
            "elements => elements.map(element => element.dataset.deviceTab)")
        assert tabs == ["overview", "diagnostics", "internal", "battery",
                        "pcc", "identity", "raw"]
        for tab in tabs:
            panel = _select_tab(page, tab)
            assert panel.is_visible(), tab
            for other in tabs:
                if other != tab:
                    assert not page.locator(f"[data-device-panel={other}]").is_visible(), (
                        other, tab)
            text = panel.inner_text()
            assert len(text.strip()) > 20, (tab, text)
            for expected in TAB_CONTENT[tab]:
                assert panel.get_by_text(expected, exact=False).first.is_visible(), (
                    tab, expected, text[:400])
        # The raw tab keeps the original words, not a summary substitute.
        raw = page.locator("[data-device-panel=raw]")
        assert raw.locator(".raw-evidence-block").count() >= 3
        assert raw.locator(".raw-table").count() >= 1
        # Overview still carries the stored evidential summary.
        overview = _select_tab(page, "overview")
        assert overview.get_by_text("No completed cycle", exact=False).count() == 0
        assert operational_service["device"].id in overview.inner_text()
        assert not errors, errors
        page.close()
        browser.close()


def test_browser_device_details_background_cycles_never_abandon_a_render(operational_service):
    """A measurement refresh during rendering must not leave later tabs empty.

    The workstation publishes a completed cycle every poll interval and each
    notification advances the background context. Here every API response is
    followed by such a context update, so a render that aborted on a background
    generation change would leave its later panels permanently empty.
    """
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(operational_service["url"])
        page.locator("#footer-cycle").get_by_text(
            operational_service["device"].name, exact=False).wait_for(timeout=15000)
        page.wait_for_function(
            "() => Number.parseInt(document.getElementById('history-count')?.textContent || '0', 10) >= 4",
            timeout=15000)
        assert int(page.locator("#history-count").inner_text()) >= 4
        ticker = page.evaluate("""async () => {
          const listing = await (await fetch('/api/v1/devices')).json();
          const device = listing.devices[0];
          const {updateContext} = await import('/static/js/drawers.js');
          const original = window.fetch;
          window.__contextTicks = 0;
          window.fetch = async (...args) => {
            const response = await original(...args);
            window.__contextTicks += 1;
            updateContext(device, null);
            return response;
          };
          return device.id;
        }""")
        assert ticker == operational_service["device"].id
        _open_device_drawer(page)
        page.locator("[data-device-panel=raw] .raw-evidence-block").first.wait_for(
            state="attached", timeout=8000)
        assert page.evaluate("window.__contextTicks") >= 5
        for tab in ("diagnostics", "internal", "battery", "pcc", "identity", "raw"):
            panel = _select_tab(page, tab)
            assert panel.locator(".evidence-card").count() > 0, (
                tab, "rendered no evidence after a background cycle notification")
            assert len(panel.inner_text().strip()) > 20, (tab, panel.inner_text())
        assert not errors, errors
        page.close()
        browser.close()


def test_browser_device_details_unavailable_diagnostics_stay_explicit(operational_service):
    """An extended-diagnostics failure is reported without hiding stored evidence."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        page.goto(operational_service["url"])
        page.locator("#footer-cycle").get_by_text(
            operational_service["device"].name, exact=False).wait_for(timeout=15000)
        page.wait_for_function(
            "() => Number.parseInt(document.getElementById('history-count')?.textContent || '0', 10) >= 4",
            timeout=15000)
        assert int(page.locator("#history-count").inner_text()) >= 4
        page.route("**/extended-diagnostics",
                   lambda route: route.fulfill(status=500, body="synthetic failure"))
        _open_device_drawer(page)
        diagnostics = _select_tab(page, "diagnostics")
        assert diagnostics.get_by_text("Extended diagnostics are unavailable",
                                       exact=False).first.is_visible()
        assert diagnostics.get_by_text("Fault evidence", exact=False).first.is_visible()
        for tab in ("internal", "battery", "pcc", "identity", "raw"):
            panel = _select_tab(page, tab)
            assert panel.locator(".evidence-card").count() > 0, tab
        page.close()
        browser.close()
