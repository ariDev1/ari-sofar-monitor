"""Focused end-to-end engineering validation for automatic dual-PCU telemetry.

Synthetic transports and temporary files only; no hardware, production
services, real gateways, production databases or physical writes.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import asyncio
import json
from pathlib import Path
import threading
import urllib.request

import pytest
from aiohttp import web

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import CommunicationInterface, Device, Settings
from ari_sofar.local_acquisition.api import LocalAcquisitionApi
from ari_sofar.local_acquisition.client import (
    SnapshotClient, SnapshotClientError,
)
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_investigation import (
    PcuInvestigationTransaction,
)
from ari_sofar.local_acquisition.pcu_persistence import (
    PcuDualLastVerifiedStore, PcuLastVerifiedStore,
)
from ari_sofar.local_acquisition.plan import ESSENTIAL_SPECS
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.energy_balance import (
    combine_power, extract_inverter_power, extract_pcu_modules,
)
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_pcu_dual_acquisition import (
    DualPcuTransport, FakeEmsReadiness, FakeSelectorAuthority,
    ObservedLatencyAuthority, ObservedLatencyTransport, _advance,
    _dual_config,
)
from test_pcu_telemetry import PcuFakeTransport, _pcu_module
from test_shared_acquisition import FakeClock

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")


def _shared_device(tmp_path: Path) -> Device:
    return Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082,
        token_file=str(tmp_path / "api.token"), use_tls=False,
        enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", poll_interval=1.0)


def _seed_historical_capture(config) -> dict:
    """Persist a valid historical one-shot capture with values distinct from live."""
    historical_transport = PcuFakeTransport(modules={
        1: _pcu_module(1, "ARI-PCU-0001", [2, 20, 20],
                       [3980, 533, 5, 5]),       # 398.0 V, 53.3 V, 0.5 A, 50 W
        2: _pcu_module(2, "ARI-PCU-0002", [3, 22, 23],
                       [3970, 530, 0xFFFE, 2]),  # 397.0 V, 53.0 V, -0.2 A, 20 W
    })
    transaction = PcuInvestigationTransaction(
        transport=historical_transport, offline=True)
    result = transaction.run()
    assert result["ok"] is True and result["restoration_verified"] is True
    store = PcuLastVerifiedStore(
        config.pcu_last_verified_path, device_id=config.device_id,
        gateway_channel=config.gateway.channel,
        slave_id=config.gateway.slave_id)
    return store.save_result(result)


def _owner(config, clock, transport=None, authority=None):
    transport = transport or DualPcuTransport(clock)
    authority = authority or FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    return owner, transport, authority


def test_automatic_pcu_projection_precedence_persistence_and_restart(tmp_path):
    config = _dual_config(tmp_path, pcu1_interval_s=30.0, pcu2_interval_s=60.0,
                          energy_max_gap_s=90.0)
    historical = _seed_historical_capture(config)
    assert historical["modules"]["1"]["electrical"]["lv_power_w"] == 50.0
    assert historical["modules"]["2"]["electrical"]["lv_power_w"] == 20.0
    clock = FakeClock()
    owner, transport, authority = _owner(config, clock)
    try:
        snapshot = _advance(owner, clock, 70.0)
        dual = snapshot["pcu_dual"]
        assert dual["restoration"]["verified"] is True
        assert dual["modules"]["2"]["serial_ascii"] == "ARI-PCU-0002"
        # Compact persistence exists and contains the latest verified capture.
        persisted_path = config.pcu_dual_last_verified_path
        assert persisted_path.is_file()
        assert persisted_path.stat().st_mode & 0o077 == 0
        persisted_doc = json.loads(persisted_path.read_text())
        persisted_capture = persisted_doc["capture"]
        assert persisted_capture["module"] == 2
        assert persisted_capture["transaction_id"] == \
            snapshot["pcu_dual_last_verified"]["transaction_id"]
        assert persisted_capture["restoration"]["restoration_verified"] is True
        persisted_sha = persisted_path.read_bytes()

        device = _shared_device(tmp_path)
        latest = snapshot_to_latest(snapshot, device, CATALOGUE)
        by_name = {item["name"]: item for item in latest["measurements"]}
        # Automatic live measurements take precedence over the historical
        # one-shot values for both modules.
        assert by_name["pcu_module_1_lv_power_w"]["value"] == pytest.approx(100.0)
        assert by_name["pcu_module_2_lv_power_w"]["value"] == pytest.approx(200.0)
        for name in ("pcu_module_1_lv_power_w", "pcu_module_2_lv_power_w"):
            assert by_name[name]["source"] == "omarchy_pcu_dual"
            assert by_name[name]["fresh"] is True
            assert by_name[name]["freshness"] == "live"
            assert by_name[name]["capture_mode"] == "automatic_sequential"
        # Historical capture remains available separately, never substituted.
        assert by_name["pcu_history_module_1_lv_power_w"]["value"] == \
            pytest.approx(50.0)
        assert by_name["pcu_history_module_2_lv_power_w"]["value"] == \
            pytest.approx(20.0)
        for name in ("pcu_history_module_1_lv_power_w",
                     "pcu_history_module_2_lv_power_w"):
            assert by_name[name]["source"] == "omarchy_pcu_investigation"
            assert by_name[name]["fresh"] is False
            assert by_name[name]["freshness"] == "last_verified"
        assert latest["pcu_dual"]["freshness"] == "live"
        assert latest["pcu_dual"]["modules"]["2"]["source"] == "omarchy_pcu_dual"
        assert latest["pcu_investigation"]["freshness"] == "last_verified"
        now = datetime.fromisoformat(snapshot["generated_at"])
        modules = extract_pcu_modules(snapshot, latest, now)
        assert modules[1]["fresh"] is True and modules[2]["fresh"] is True
        assert modules[1]["source"] == "omarchy_pcu_dual"
        assert modules[2]["source"] == "omarchy_pcu_dual"
        assert modules[2]["identity_verified"] is True
        combined = combine_power(
            extract_inverter_power(latest, now), modules)[
                "combined_pcu_low_side_power_w"]
        assert combined["available"] is True
        assert combined["value"] == pytest.approx(300.0)
        assert combined["max_observed_skew_s"] <= 10.0
    finally:
        owner.close()

    assert persisted_path.read_bytes() == persisted_sha
    # Restart with pcu_dual disabled (post-trial state): compact capture loads
    # before any cycle, survives unchanged, and projects as automatic
    # last-verified rather than being replaced by the older historical values.
    restarted_config = replace(
        config, pcu_dual=replace(config.pcu_dual, enabled=False))
    restarted_clock = FakeClock(base=clock.base + timedelta(seconds=clock.now))
    restarted, restarted_transport, _ = _owner(restarted_config, restarted_clock)
    try:
        assert restarted.snapshot()["pcu_dual_last_verified"] == persisted_capture
        assert persisted_path.read_bytes() == persisted_sha
        events = [event["event"]
                  for event in restarted.events(limit=30)["events"]]
        assert "pcu_dual_last_verified_loaded" in events
        restarted_clock.advance(1.0)
        snapshot_after = restarted.run_cycle()
        assert snapshot_after.get("pcu_dual") is None
        assert snapshot_after["pcu_dual_last_verified"] == persisted_capture
        assert persisted_path.read_bytes() == persisted_sha
        latest_after = snapshot_to_latest(
            snapshot_after, _shared_device(tmp_path), CATALOGUE)
        after = {item["name"]: item for item in latest_after["measurements"]}
        assert after["pcu_module_2_serial"]["value"] == "ARI-PCU-0002"
        assert after["pcu_module_2_lv_power_w"]["value"] == pytest.approx(200.0)
        assert after["pcu_module_2_lv_power_w"]["fresh"] is False
        assert after["pcu_module_2_lv_power_w"]["freshness"] == "last_verified"
        assert after["pcu_module_2_lv_power_w"]["source"] == \
            "omarchy_pcu_dual_last_verified"
        assert after["pcu_history_module_2_lv_power_w"]["value"] == \
            pytest.approx(20.0)
        assert after["pcu_history_module_2_lv_power_w"]["source"] == \
            "omarchy_pcu_investigation"
        now = datetime.fromisoformat(snapshot_after["generated_at"])
        modules = extract_pcu_modules(snapshot_after, latest_after, now)
        assert modules[2]["source"] == "omarchy_pcu_dual_last_verified"
        assert modules[2]["fresh"] is False
        assert modules[2]["freshness"] == "last_verified"
        assert modules[2]["low_side_power_w"]["value"] == pytest.approx(200.0)
        assert modules[2]["low_side_power_w"]["freshness"] == "last_verified"
        assert combine_power(
            extract_inverter_power(latest_after, now), modules)[
                "combined_pcu_low_side_power_w"]["available"] is False
    finally:
        restarted.close()


def test_pcu_dual_persistence_and_publication_errors_are_isolated(tmp_path,
                                                                  monkeypatch):
    config = _dual_config(tmp_path, pcu1_interval_s=30.0, pcu2_interval_s=60.0)
    clock = FakeClock()
    owner, transport, authority = _owner(config, clock)
    persisted_path = config.pcu_dual_last_verified_path
    try:
        _advance(owner, clock, 70.0)
        assert persisted_path.is_file()
        previous_bytes = persisted_path.read_bytes()
        previous_capture = owner.snapshot()["pcu_dual_last_verified"]
        calls_before = len(authority.calls)
        # Fail the next durable save; restoration must still succeed and the
        # previously persisted capture must remain intact.
        def fail_save(_capture):
            raise RuntimeError("synthetic persistence disk failure")
        monkeypatch.setattr(owner.pcu_dual_capture_store,
                            "save_capture", fail_save)
        snapshot = _advance(owner, clock, 70.0)
        assert len(authority.calls) == calls_before + 2
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert persisted_path.read_bytes() == previous_bytes
        assert owner.snapshot()["pcu_dual_last_verified"] == previous_capture
        assert snapshot["pcu_dual"]["last_verified_capture"][
            "last_persistence_error"]
        assert snapshot["pcu_dual_persistence"]["last_save_error"]
        assert any(event["event"] == "pcu_dual_capture_persistence_failed"
                   for event in owner.events(limit=50)["events"])

        # A non-serializable optional publication must not crash acquisition or
        # hide essential/protection/restoration state.
        scheduler = owner._pcu_dual
        original_snapshot = scheduler.snapshot
        monkeypatch.setattr(
            scheduler, "snapshot",
            lambda now_mono=None: {"modules": {"bad": object()}})
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        assert len(snapshot["blocks"]) >= 8
        for name in ("ac", "pv", "battery", "fault_words_1_18",
                     "bms_alarms", "energy_storage_mode"):
            assert snapshot["blocks"][name]["outcome"] == "success"
            assert snapshot["blocks"][name]["fresh"] is True
        assert snapshot["pcu_dual"]["error_category"] == \
            "pcu_dual_publication_failed"
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert snapshot["pcu_dual_last_verified"] == previous_capture
        assert json.loads(json.dumps(snapshot))["pcu_dual"][
            "error_category"] == "pcu_dual_publication_failed"
        assert any(event["event"] == "pcu_dual_publication_failed"
                   for event in owner.events(limit=50)["events"])
        # The authenticated snapshot HTTP path still returns essential data
        # and the explicit optional-publication error.
        api = LocalAcquisitionApi(
            replace(owner.config.api, port=0), owner).start()
        try:
            client = SnapshotClient(
                "127.0.0.1", port=api.port,
                token_file=owner.config.api.token_file)
            try:
                http_payload = client.fetch_snapshot()
                assert http_payload["pcu_dual"]["error_category"] == \
                    "pcu_dual_publication_failed"
                assert http_payload["blocks"]["ac"]["fresh"] is True
                assert http_payload["blocks"]["fault_words_1_18"]["fresh"] is True
            finally:
                client.close()
        finally:
            api.stop()
        monkeypatch.setattr(scheduler, "snapshot", original_snapshot)
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        assert snapshot["pcu_dual"]["enabled"] is True
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True

        # Recording failure is isolated and reported; essential cycle succeeds.
        original_ingest = owner.runtime.ingest
        def fail_ingest(_snapshot):
            raise RuntimeError("synthetic recording failure")
        monkeypatch.setattr(owner.runtime, "ingest", fail_ingest)
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        assert snapshot["blocks"]["ac"]["fresh"] is True
        assert snapshot["blocks"]["fault_words_1_18"]["fresh"] is True
        assert "synthetic recording failure" in (owner._last_recording_error or "")
        assert "synthetic recording failure" in \
            owner.status()["recording"]["last_error"]
        monkeypatch.setattr(owner.runtime, "ingest", original_ingest)
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        assert owner._last_recording_error is None

        # Viewer projection error is isolated and explicit; essential
        # measurements remain in /latest.
        device = _shared_device(tmp_path)
        class RaisingMapping(dict):
            def get(self, *args, **kwargs):
                raise RuntimeError("synthetic PCU projection failure")
        broken = dict(snapshot)
        broken["pcu_dual"] = RaisingMapping()
        latest = snapshot_to_latest(broken, device, CATALOGUE)
        by_name = {item["name"]: item for item in latest["measurements"]}
        assert by_name["ac_voltage_l1"]["value"] is not None
        assert by_name["battery1_power"]["value"] is not None
        assert any("automatic_pcu_projection_failed" in item or
                   "automatic_pcu_summary_failed" in item
                   for item in latest.get("pcu_projection_errors", []))
    finally:
        owner.close()


def test_pcu_dual_trial_ledger_transaction_count_explains_aborted_attempt(
        tmp_path):
    config = _dual_config(
        tmp_path, pcu1_interval_s=10.0, pcu2_interval_s=10.0,
        energy_max_gap_s=90.0, trial_duration_s=900.0,
        max_selector_transactions=2, max_selector_writes=4)
    clock = FakeClock()
    transport = DualPcuTransport(clock)
    authority = FakeSelectorAuthority(transport)
    # First target write is refused before serial transmission (no physical
    # write); recovery verifies selector [1], but the attempted transaction is
    # still counted. The next transaction completes the one physical pair.
    authority.fail_before_apply_values.add(2)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance(owner, clock, 45.0)
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        trial = snapshot["pcu_dual"]["trial"]
        assert trial["transactions_started"] == 2
        assert trial["transactions_completed"] == 2
        assert trial["physical_selector_writes"] == 2
        assert trial["acknowledged_writes"] == 2
        ledger = json.loads(
            Path(config.pcu_dual.trial_state_file).read_text())
        assert ledger["transactions_started"] == 2
        assert ledger["physical_selector_writes"] == 2
        assert ledger["acknowledged_writes"] == 2
        assert ledger["status"] == "completed"
    finally:
        owner.close()


def test_pcu_dual_last_verified_store_rejects_corrupt_and_identity_mismatch(
        tmp_path):
    config = _dual_config(tmp_path)
    clock = FakeClock()
    owner, transport, authority = _owner(config, clock)
    try:
        _advance(owner, clock, 70.0)
    finally:
        owner.close()
    path = config.pcu_dual_last_verified_path
    valid = path.read_bytes()
    store = PcuDualLastVerifiedStore(
        path, device_id="inverter_home", gateway_channel="inverter_1",
        slave_id=1)
    assert store.load()["module"] == 2
    # Corrupt checksum is rejected explicitly.
    document = json.loads(valid)
    document["capture"]["electrical"]["raw_words"][3] += 1
    path.write_text(json.dumps(document))
    with pytest.raises(Exception) as excinfo:
        store.load()
    assert "checksum" in str(excinfo.value).lower()
    # Device identity mismatch is rejected explicitly.
    path.write_bytes(valid)
    wrong = PcuDualLastVerifiedStore(
        path, device_id="inverter_home", gateway_channel="inverter_other",
        slave_id=1)
    with pytest.raises(Exception) as excinfo:
        wrong.load()
    assert "identity" in str(excinfo.value).lower()


def test_local_api_serialization_failure_is_explicit_and_handler_survives(
        tmp_path, monkeypatch):
    config = _dual_config(tmp_path)
    clock = FakeClock()
    owner, transport, authority = _owner(config, clock)
    api = LocalAcquisitionApi(
        replace(owner.config.api, port=0), owner).start()
    try:
        clock.advance(1.0)
        owner.run_cycle()
        client = SnapshotClient(
            "127.0.0.1", port=api.port,
            token_file=owner.config.api.token_file)
        try:
            good = client.fetch_snapshot()
            assert good["blocks"]["ac"]["fresh"] is True
            original_snapshot = owner.snapshot
            monkeypatch.setattr(
                owner, "snapshot",
                lambda: {"contract": "synthetic", "block": object()})
            with pytest.raises(SnapshotClientError) as excinfo:
                client.fetch_snapshot()
            assert excinfo.value.category == "response_serialization_failed"
            # Handler/process remains alive and serves the next request.
            monkeypatch.setattr(owner, "snapshot", original_snapshot)
            recovered = client.fetch_snapshot()
            assert recovered["blocks"]["ac"]["fresh"] is True
        finally:
            client.close()
    finally:
        api.stop()
        owner.close()


class CommissioningLatencyTransport(ObservedLatencyTransport):
    """Production measured latencies with advancing PCU 2 measurements."""

    def __init__(self, clock):
        super().__init__(clock)
        self.pcu2_capture_count = 0

    def read_holding_registers(self, address, quantity):
        if address == 0x602C and quantity == 4 and self.selector == 2:
            self.pcu2_capture_count += 1
            index = self.pcu2_capture_count
            # Quantized advancing current/power: charging positive, 10 W/LSB,
            # 0.1 A/LSB, distinct per capture and never equal to history.
            self.modules[2]["electrical"] = [
                3995 + (index % 50), 535, 10 + index, 10 + index * 5]
        return super().read_holding_registers(address, quantity)


class _SimDateTime(datetime):
    """Clock-injected datetime for accelerated Viewer HTTP/browser validation."""

    _clock = None

    @classmethod
    def now(cls, tz=None):
        value = cls._clock.wall()
        return value if tz is not None else value.replace(tzinfo=None)


def _serve_app(app):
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
    return loop, thread, result


def _stop_app(loop, thread, result):
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.run_until_complete(result["runner"].cleanup())
    loop.close()


def _viewer_device(tmp_path: Path, port: int) -> Device:
    return Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=port,
        token_file=str(tmp_path / "api.token"), use_tls=False,
        enabled=True, catalogue="sofar_hyd_g3_v06",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=port, token_file=str(tmp_path / "api.token"),
            use_tls=False, network_timeout_s=4.0),))


def test_accelerated_900s_production_paths_authenticated_http_viewer_browser(
        tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    base = (datetime.now(timezone.utc).replace(second=0, microsecond=0) -
            timedelta(seconds=900))
    clock = FakeClock(base=base)
    config = _dual_config(
        tmp_path, max_control_blocks_per_cycle=3,
        poll_interval_s=1.0, cycle_budget_s=0.90,
        on_demand_margin_s=0.05, state_interval_s=3.0,
        dc_bus_interval_s=3.0, mode_interval_s=5.0,
        battery_limits_interval_s=5.0, passive_fault_bms_interval_s=5.0,
        pcu_interval_s=30.0, mask_refresh_s=300.0, snapshot_max_age_s=3.0,
        ownership_ttl_s=30.0, pcu1_interval_s=30.0, pcu2_interval_s=60.0,
        energy_max_gap_s=90.0, trial_duration_s=900.0,
        max_selector_transactions=15, max_selector_writes=30,
        trial_state_file=str(tmp_path / "pcu-dual-trial-e2e.json"))
    historical = _seed_historical_capture(config)
    assert historical["modules"]["2"]["electrical"]["lv_power_w"] == 20.0
    transport = CommissioningLatencyTransport(clock)
    authority = ObservedLatencyAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    api = None
    viewer_loop = viewer_thread = viewer_result = None
    browser = page = client = None
    pw_context = None
    try:
        # Warm up so the Viewer has an initial valid snapshot before loading.
        for _ in range(5):
            if clock.now < 0:
                clock.advance(-clock.now)
            owner.run_cycle()
            clock.advance(1.0)
        api = LocalAcquisitionApi(
            replace(owner.config.api, port=0), owner).start()
        token_path = Path(config.api.token_file)
        client = SnapshotClient(
            "127.0.0.1", port=api.port, token_file=token_path)

        _SimDateTime._clock = clock
        monkeypatch.setattr("ari_sofar.web.routes.datetime", _SimDateTime)
        monkeypatch.setattr(
            "ari_sofar.web.snapshot_views.datetime", _SimDateTime)
        monkeypatch.setattr(
            "ari_sofar.web.energy_balance.datetime", _SimDateTime)
        device = _viewer_device(tmp_path, api.port)
        db = tmp_path / "viewer.sqlite"
        Store(db).close()
        settings = Settings(
            database=str(db),
            catalogue_path=str(ROOT / "registers/sofar_hyd_g3.toml"),
            devices=(device,), retention_hours=6)
        viewer_app = create_app(
            settings, {"inverter_home": CATALOGUE}, str(db),
            start_workers=False)
        viewer_loop, viewer_thread, viewer_result = _serve_app(viewer_app)
        viewer_url = f"http://127.0.0.1:{viewer_result['port']}/"

        pw_context = playwright.sync_playwright()
        pw = pw_context.__enter__()
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        page_errors = []
        console_errors = []
        bad_responses = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on("console", lambda message: console_errors.append(message.text)
                if message.type == "error" else None)
        page.on("response", lambda response: bad_responses.append(
            (response.status, response.url))
            if response.status >= 400 else None)
        page.goto(viewer_url, wait_until="domcontentloaded", timeout=30000)
        page.locator("#device-select option").first.wait_for(
            state="attached", timeout=20000)
        page.locator("#footer-cycle").get_by_text(
            "Received", exact=False).wait_for(timeout=30000)

        essential_names = tuple(spec.name for spec in ESSENTIAL_SPECS)
        protection_names = (
            "fault_words_1_18", "fault_words_19_30", "bms_alarms",
            "battery_current_limits", "energy_storage_mode",
            "passive_schedule", "passive_timeout_action")
        next_deadline = clock.now
        snap = None
        cycles = 5  # five warm-up acquisition cycles before Viewer load
        essential_failures = 0
        protection_failures_after_warmup = 0
        max_cycle_duration = 0.0
        http_snapshots = 0
        verified_actions = 0
        pcu2_observations = []
        last_pcu2_key = None
        trial_complete_at = None
        writes_at_trial_complete = None
        paused_checked = False
        paused_expected = {}
        while clock.now < 905.0:
            if clock.now < next_deadline:
                clock.advance(next_deadline - clock.now)
            started = clock.now
            snap = owner.run_cycle()
            cycles += 1
            elapsed = clock.now - started
            next_deadline = started + config.poll_interval_s
            if elapsed > config.poll_interval_s:
                next_deadline = clock.now + config.poll_interval_s
            max_cycle_duration = max(max_cycle_duration, elapsed)
            # Correct JSON serialization after every acquisition/action cycle.
            encoded = json.dumps(snap, sort_keys=True, separators=(",", ":"))
            decoded = json.loads(encoded)
            assert decoded["sequence"] == snap["sequence"]
            if "pcu_dual" in snap:
                assert decoded["pcu_dual"] == snap["pcu_dual"]
            # Authenticated snapshot HTTP path exercised after every cycle/action.
            http_snapshot = client.fetch_snapshot()
            assert http_snapshot["sequence"] == snap["sequence"]
            if "pcu_dual" in snap:
                assert http_snapshot.get("pcu_dual") == snap["pcu_dual"]
            http_snapshots += 1
            pcu_actions = (snap.get("pcu_dual") or {}).get("last_actions") or []
            if pcu_actions:
                verified_actions += len(pcu_actions)
            blocks = snap.get("blocks") or {}
            if not all(
                    blocks.get(name, {}).get("outcome") == "success" and
                    blocks.get(name, {}).get("fresh") is True
                    for name in essential_names):
                essential_failures += 1
            if clock.now > 5.0:
                missing_protection = [
                    name for name in protection_names
                    if not (blocks.get(name, {}).get("outcome") == "success" and
                            blocks.get(name, {}).get("fresh") is True)]
                if missing_protection:
                    protection_failures_after_warmup += 1
            dual = snap.get("pcu_dual") or {}
            module2 = (dual.get("modules") or {}).get("2") or {}
            if module2.get("fresh") is True and module2.get("data"):
                key = (module2.get("captured_at"),
                       json.dumps(module2["data"]["electrical"],
                                  sort_keys=True))
                if key != last_pcu2_key:
                    last_pcu2_key = key
                    pcu2_observations.append({
                        "cycle": cycles,
                        "clock": clock.now,
                        "captured_at": module2.get("captured_at"),
                        "electrical": dict(module2["data"]["electrical"]),
                        "serial": module2.get("serial_ascii"),
                    })
            trial = dual.get("trial") or {}
            if trial.get("status") not in (
                    None, "active", "pending_readiness") and \
                    trial_complete_at is None:
                trial_complete_at = clock.now
                writes_at_trial_complete = len(authority.calls)
            if trial_complete_at is not None:
                assert len(authority.calls) == writes_at_trial_complete

            if (not paused_checked and clock.now >= 540.0 and
                    dual.get("modules", {}).get("1", {}).get("fresh") is True and
                    module2.get("fresh") is True and
                    isinstance(module2.get("age_s"), (int, float)) and
                    module2.get("age_s") <= 5.0):
                latest_pause = snapshot_to_latest(
                    snap, _viewer_device(tmp_path, api.port), CATALOGUE)
                now_pause = clock.wall()
                modules_pause = extract_pcu_modules(
                    snap, latest_pause, now_pause)
                combined_pause = combine_power(
                    extract_inverter_power(latest_pause, now_pause),
                    modules_pause)["combined_pcu_low_side_power_w"]
                if combined_pause.get("available") is True:
                    paused_checked = True
                    owner.runtime.flush(timeout=5.0)
                    # Fetch the real Viewer REST paths at the paused point.
                    latest_url = (
                        f"{viewer_url}api/v1/devices/inverter_home/latest")
                    with urllib.request.urlopen(
                            latest_url, timeout=20) as response:
                        latest_view = json.load(response)
                    pause_by_name = {
                        item["name"]: item
                        for item in latest_view["measurements"]}
                    assert pause_by_name["pcu_module_1_lv_power_w"][
                        "source"] == "omarchy_pcu_dual"
                    assert pause_by_name["pcu_module_2_lv_power_w"][
                        "source"] == "omarchy_pcu_dual"
                    assert pause_by_name["pcu_module_2_lv_power_w"][
                        "fresh"] is True
                    assert pause_by_name["pcu_history_module_2_lv_power_w"][
                        "value"] == pytest.approx(20.0)
                    balance_url = (
                        f"{viewer_url}api/v1/devices/inverter_home/"
                        f"battery-energy-balance?window_s=900")
                    with urllib.request.urlopen(
                            balance_url, timeout=20) as response:
                        balance_pause = json.load(response)
                    assert balance_pause["instantaneous"][
                        "combined_pcu_low_side_power_w"][
                            "available"] is True
                    assert balance_pause["energy"]["combined_pcu_lv_net_wh"][
                        "available"] is True
                    assert balance_pause["energy"]["integrated_pcu_2_lv_net_wh"][
                        "available"] is True
                    paused_expected = {
                        "pcu1": pause_by_name["pcu_module_1_lv_power_w"]["value"],
                        "pcu2": pause_by_name["pcu_module_2_lv_power_w"]["value"],
                        "pcu2_serial": pause_by_name["pcu_module_2_serial"]["value"],
                        "pcu1_serial": pause_by_name["pcu_module_1_serial"]["value"],
                        "pcu1_energy": balance_pause["energy"][
                            "integrated_pcu_1_lv_net_wh"]["value"],
                        "pcu2_energy": balance_pause["energy"][
                            "integrated_pcu_2_lv_net_wh"]["value"],
                        "combined_energy": balance_pause["energy"][
                            "combined_pcu_lv_net_wh"]["value"],
                        "residual_energy": balance_pause["energy"][
                            "apparent_energy_residual_wh"]["value"],
                        "combined_power": balance_pause["instantaneous"][
                            "combined_pcu_low_side_power_w"]["value"],
                    }
                    # Real Viewer browser during the paused simulation.
                    page.reload(wait_until="domcontentloaded", timeout=30000)
                    page.locator("#footer-cycle").get_by_text(
                        "Received", exact=False).wait_for(timeout=30000)
                    page.locator(
                        "[data-pcu-dual]:not([hidden]) [data-pcu-comparison]"
                    ).wait_for(timeout=30000)
                    table = page.locator("[data-pcu-comparison]")
                    assert table.locator(
                        '[data-pcu-module-status="1"]').inner_text() == "LIVE"
                    assert table.locator(
                        '[data-pcu-module-status="2"]').inner_text() == "LIVE"
                    def displayed(channel):
                        strong = table.locator(
                            f'[data-channel="{channel}"] strong')
                        text = strong.inner_text().strip().replace("+", "")
                        return float(text)
                    assert displayed("pcu_module_1_lv_power_w") == \
                        pytest.approx(paused_expected["pcu1"], abs=0.1)
                    assert displayed("pcu_module_2_lv_power_w") == \
                        pytest.approx(paused_expected["pcu2"], abs=0.1)
                    provenance = page.locator("[data-pcu-provenance-details]")
                    provenance.locator("summary").click()
                    assert provenance.locator(
                        '[data-channel="pcu_module_1_serial"] strong'
                    ).inner_text() == paused_expected["pcu1_serial"]
                    assert provenance.locator(
                        '[data-channel="pcu_module_2_serial"] strong'
                    ).inner_text() == paused_expected["pcu2_serial"]
                    history = page.locator("[data-pcu-history]")
                    history.locator("summary").click()
                    assert history.locator(
                        '[data-channel="pcu_history_module_1_lv_power_w"] strong'
                    ).inner_text() == "+50"
                    assert history.locator(
                        '[data-channel="pcu_history_module_2_lv_power_w"] strong'
                    ).inner_text() == "+20"
                    summary_text = page.locator(
                        '[data-panel-summary="battery-pcu"]').inner_text()
                    assert "PCU 1 LIVE" in summary_text
                    assert "PCU 2 LIVE" in summary_text
                    assert "historical comparison separate" in summary_text
                    # Battery Energy Balance panel populated at alignment and
                    # coverage requirements being met.
                    balance_panel = page.locator(
                        '[data-workspace-panel="battery-energy-balance"]')
                    balance_panel.locator('[data-energy-window]').select_option(
                        "900")
                    page.wait_for_function(
                        """() => {
                          const cell = document.querySelector(
                            '[data-energy-balance-key="combined_pcu_lv_net_wh"] td');
                          return cell && cell.dataset.available === 'true';
                        }""", timeout=30000)
                    def balance_value(key):
                        cell = balance_panel.locator(
                            f'[data-energy-balance-key="{key}"] td')
                        assert cell.get_attribute("data-available") == "true"
                        return float(cell.locator("strong").inner_text()
                                     .replace("+", ""))
                    assert balance_value("pcu_1_low_side_power_w") == \
                        pytest.approx(paused_expected["pcu1"], abs=0.1)
                    assert balance_value("pcu_2_low_side_power_w") == \
                        pytest.approx(paused_expected["pcu2"], abs=0.1)
                    assert balance_value("combined_pcu_low_side_power_w") == \
                        pytest.approx(paused_expected["combined_power"],
                                      abs=0.1)
                    assert balance_value("integrated_pcu_1_lv_net_wh") == \
                        pytest.approx(paused_expected["pcu1_energy"], abs=0.02)
                    assert balance_value("integrated_pcu_2_lv_net_wh") == \
                        pytest.approx(paused_expected["pcu2_energy"], abs=0.02)
                    assert balance_value("combined_pcu_lv_net_wh") == \
                        pytest.approx(paused_expected["combined_energy"],
                                      abs=0.02)
                    assert balance_value("apparent_energy_residual_wh") == \
                        pytest.approx(paused_expected["residual_energy"],
                                      abs=0.02)
                    assert balance_value("integrated_pcu_2_lv_net_wh") > 0
                    assert balance_value("integrated_pcu_1_lv_net_wh") > 0
                    assert balance_value("integrated_pcu_2_lv_net_wh") != \
                        balance_value("integrated_pcu_1_lv_net_wh")
                    def unexpected_bad_responses():
                        # The synthetic shared-snapshot Viewer database has no
                        # legacy SQLite cycle/sample rows; those unrelated UI
                        # deep links may 404. PCU/latest/energy endpoints must
                        # not fail.
                        return [
                            (status, url) for status, url in bad_responses
                            if not (status == 404 and (
                                "/cycles/undefined" in url or
                                "/samples/" in url))
                        ]
                    assert not page_errors, page_errors
                    assert not [m for m in console_errors
                                if not m.startswith("Failed to load resource")], (console_errors, bad_responses)
                    assert not unexpected_bad_responses(), bad_responses

        assert paused_checked is True, "no aligned live Energy Balance point observed"
        assert cycles >= 900
        assert essential_failures == 0
        assert protection_failures_after_warmup == 0
        assert max_cycle_duration < 1.0
        assert http_snapshots == cycles - 5
        assert verified_actions >= 200
        assert len(pcu2_observations) >= 10
        capture_times = [item["captured_at"]
                         for item in pcu2_observations]
        assert capture_times == sorted(set(capture_times))
        powers = [item["electrical"]["lv_power_w"]
                  for item in pcu2_observations]
        currents = [item["electrical"]["lv_current_a"]
                    for item in pcu2_observations]
        assert len(set(powers)) >= 10
        assert len(set(currents)) >= 10
        assert all(item["serial"] == "ARI-PCU-0002"
                   for item in pcu2_observations)
        final_dual = snap["pcu_dual"]
        assert final_dual["restoration"]["required"] is False
        assert final_dual["restoration"]["verified"] is True
        assert transport.selector == 1
        assert authority.calls == [2, 1] * (len(authority.calls) // 2)
        assert len(authority.calls) <= 30
        trial = final_dual["trial"]
        assert trial["bounded"] is True
        assert trial["trial_duration_s"] == 900.0
        assert trial["status"] in ("expired", "completed")
        assert trial["stopped_reason"] in (
            "trial_expired", "max_selector_transactions_reached")
        assert trial_complete_at is not None
        assert trial_complete_at <= 900.0
        ledger = json.loads(
            Path(config.pcu_dual.trial_state_file).read_text())
        assert ledger["physical_selector_writes"] == len(authority.calls)
        assert ledger["transactions_started"] <= 15
        assert ledger["physical_selector_writes"] <= 30
        assert ledger["acknowledged_writes"] == len(authority.calls)
        # Independent module energy integration (RAM-first).
        counters = owner.runtime.energy.counters
        pcu1_wh = counters["integrated_pcu_1_lv_charge_wh"]["value_wh"]
        pcu2_wh = counters["integrated_pcu_2_lv_charge_wh"]["value_wh"]
        assert pcu1_wh > 0 and pcu2_wh > 0 and pcu1_wh != pcu2_wh
        # Final Viewer Energy Balance 15-minute window at simulated end.
        owner.runtime.flush(timeout=5.0)
        with urllib.request.urlopen(
                f"{viewer_url}api/v1/devices/inverter_home/"
                f"battery-energy-balance?window_s=900", timeout=20) as response:
            balance_final = json.load(response)
        assert balance_final["energy"]["integrated_pcu_1_lv_net_wh"][
            "available"] is True
        assert balance_final["energy"]["integrated_pcu_2_lv_net_wh"][
            "available"] is True
        assert balance_final["energy"]["combined_pcu_lv_net_wh"][
            "available"] is True
        assert balance_final["energy"]["apparent_energy_residual_wh"][
            "available"] is True
        # Last verified automatic PCU 2 capture compact persistence.
        persisted_path = config.pcu_dual_last_verified_path
        persisted_bytes = persisted_path.read_bytes()
        persisted_capture = owner.snapshot()["pcu_dual_last_verified"]
        last_observed = pcu2_observations[-1]
        assert persisted_capture["captured_at"] == last_observed["captured_at"]
        assert persisted_capture["electrical"]["lv_power_w"] == \
            pytest.approx(last_observed["electrical"]["lv_power_w"])
        # Browser final check of live module cards before shutdown.
        assert not page_errors, page_errors
        assert not [m for m in console_errors
                    if not m.startswith("Failed to load resource")], console_errors
        assert not [url for status, url in bad_responses
                    if status >= 400 and not (status == 404 and (
                        "/cycles/undefined" in url or "/samples/" in url))]
        page.close()
        browser.close()
        browser = page = None
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if pw_context is not None:
            try:
                pw_context.__exit__(None, None, None)
            except Exception:
                pass
        if client is not None:
            client.close()
        if api is not None:
            api.stop()
        if viewer_result is not None:
            _stop_app(viewer_loop, viewer_thread, viewer_result)
        try:
            owner.close()
        except Exception:
            pass

    # Subsequent service restart: last verified automatic capture survives and
    # remains qualified last_verified, never live and never historical.
    restarted_config = replace(
        config, pcu_dual=replace(config.pcu_dual, enabled=False))
    restarted_clock = FakeClock(
        base=base + timedelta(seconds=905.0))
    restarted_transport = CommissioningLatencyTransport(restarted_clock)
    restarted = LocalAcquisitionOwner(
        restarted_config, transport=restarted_transport,
        clock=restarted_clock.monotonic,
        wall_clock=restarted_clock.wall)
    try:
        from ari_sofar.local_acquisition.pcu_persistence import (
            PCU_DUAL_LAST_VERIFIED_SCHEMA,
        )
        raw_document = json.loads(persisted_path.read_text())
        assert raw_document["schema"] == PCU_DUAL_LAST_VERIFIED_SCHEMA
        assert raw_document["device_identity"] == {
            "device_id": "inverter_home", "gateway_channel": "inverter_1",
            "slave_id": 1}
        assert len(persisted_bytes) < 256 * 1024
        assert persisted_path.stat().st_mode & 0o077 == 0
        assert restarted.config.pcu_dual.enabled is False
        assert restarted.snapshot()["pcu_dual_last_verified"] == \
            persisted_capture
        restarted_clock.advance(1.0)
        snapshot_restart = restarted.run_cycle()
        assert persisted_path.read_bytes() == persisted_bytes
        assert snapshot_restart.get("pcu_dual") is None
        assert snapshot_restart["pcu_dual_last_verified"] == persisted_capture
        assert any(event["event"] == "pcu_dual_last_verified_loaded"
                   for event in restarted.events(limit=30)["events"])
        latest_restart = snapshot_to_latest(
            snapshot_restart, _shared_device(tmp_path), CATALOGUE)
        restart_by_name = {
            item["name"]: item
            for item in latest_restart["measurements"]}
        assert restart_by_name["pcu_module_2_serial"]["value"] == \
            persisted_capture["identity"]["serial_ascii"]
        assert restart_by_name["pcu_module_2_lv_power_w"]["value"] == \
            pytest.approx(persisted_capture["electrical"]["lv_power_w"])
        assert restart_by_name["pcu_module_2_lv_power_w"]["fresh"] is False
        assert restart_by_name["pcu_module_2_lv_power_w"]["freshness"] == \
            "last_verified"
        assert restart_by_name["pcu_module_2_lv_power_w"]["source"] == \
            "omarchy_pcu_dual_last_verified"
        assert restart_by_name["pcu_history_module_2_lv_power_w"]["value"] == \
            pytest.approx(20.0)
        restart_counters = restarted.runtime.energy.counters
        assert restart_counters["integrated_pcu_1_lv_charge_wh"][
            "value_wh"] == pytest.approx(pcu1_wh)
        assert restart_counters["integrated_pcu_2_lv_charge_wh"][
            "value_wh"] == pytest.approx(pcu2_wh)
    finally:
        restarted.close()
