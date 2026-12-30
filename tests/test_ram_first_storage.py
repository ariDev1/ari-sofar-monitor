"""Focused RAM-first storage architecture tests (synthetic/offline only)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time

import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device, load_settings
from ari_sofar.local_acquisition.config import load_local_acquisition_config
from ari_sofar.local_acquisition.recorder import HISTORY_CONTRACT
from ari_sofar.storage import Store
from ari_sofar.transport.shared_snapshot import SharedSnapshotTransport

# Reuse the deterministic offline fixtures from the shared acquisition suite.
from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _DeviceRefusedTransport, _owner,
    _write_local_config,
)

ROOT_PATH = Path(__file__).parents[1]


def _advance_cycle(owner, clock, seconds=1.0):
    clock.advance(seconds)
    return owner.run_cycle()


def test_default_mode_is_ram_first_and_legacy_is_explicit_rollback(tmp_path):
    path = _write_local_config(tmp_path)
    config = load_local_acquisition_config(path)
    assert config.recording.mode == "summaries"
    public = config.public_dict()["recording"]
    assert public["legacy_continuous"] is False
    assert public["history_seconds"] == 900.0
    assert public["additional_modbus_requests"] is False
    # Explicit legacy rollback checkpoint still parses.
    legacy = tmp_path / "legacy.toml"
    legacy.write_text(path.read_text() + "\n[recording]\nlegacy_continuous = true\n")
    configured = load_local_acquisition_config(legacy)
    assert configured.recording.mode == "legacy"
    assert configured.public_dict()["recording"]["legacy_continuous"] is True


def test_ram_ring_energy_summaries_events_and_no_continuous_db(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        # No legacy continuous recorder file is created in the default mode.
        assert owner.recorder is None
        assert owner.runtime is not None
        assert not (tmp_path / "state" / "measurements.sqlite3").exists()
        owner.run_cycle()
        # 1 Hz cycles integrate energy; the cycle at t=60s finalizes one minute.
        for _ in range(60):
            _advance_cycle(owner, clock, 1.0)
        owner.runtime.flush(timeout=3.0)
        history = owner.history(
            start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=700)).isoformat(),
            channels=["battery1_power", "integrated_battery_charge_wh",
                      "battery1_soc"],
            limit=100)
        assert history["contract"] == HISTORY_CONTRACT
        assert history["read_only"] is True
        assert history["history_source"] == "raw_ram"
        assert history["resolution"] == "raw_ram"
        assert history["history_session"]
        summary_history = owner.history(
            start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=700)).isoformat(),
            channels=["integrated_battery_charge_wh"], limit=100)
        assert summary_history["history_source"] == "summaries"
        assert summary_history["resolution"] == "minute"
        assert summary_history["history_session"] == history["history_session"]
        # Energy was integrated continuously in RAM and persisted as minute summary.
        assert owner.runtime.energy.counters["integrated_battery_charge_wh"]["value_wh"] > 0
        status = owner.status()["recording"]
        assert status["mode"] == "summaries"
        assert status["ram_history"]["measurement_rows"] > 0
        assert (tmp_path / "state" / "summaries.sqlite3").is_file()
        # Compact summary storage exists, while no cycles/measurement history was
        # written to the legacy recorder.
        assert status["summaries"]["counts"]["minute"] > 0
        assert status["summaries"]["counts"]["hour"] > 0
        assert status["summaries"]["counts"]["day"] > 0
        assert not (tmp_path / "state" / "measurements.sqlite3").exists()
        # Protection/control raw state is persisted only on change/observation.
        assert (tmp_path / "state" / "protection_state.json").is_file()
        # Change-based events: same cycle produces no state_or_protection event;
        # a real operating-mode word change produces one.
        event_count = len(owner.events(limit=200)["events"])
        _advance_cycle(owner, clock, 1.0)
        owner.runtime.flush(timeout=2.0)
        assert len(owner.events(limit=200)["events"]) == event_count
        transport.words[0x1110] = 4
        _advance_cycle(owner, clock, 6.0)
        owner.runtime.flush(timeout=2.0)
        events = owner.events(limit=200)["events"]
        assert any(item["event"] == "state_or_protection_changed" and
                   item["details"].get("block") == "energy_storage_mode"
                   for item in events)
    finally:
        owner.close()


def test_energy_integration_breaks_on_gap_and_summary_has_coverage(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        owner.run_cycle()
        _advance_cycle(owner, clock, 10.0)  # > 5s gap: must not bridge
        after_gap = owner.runtime.energy.counters["integrated_battery_charge_wh"]["value_wh"]
        assert after_gap == pytest.approx(0.0)
        # Advance into the next minute so the observed minute is finalized.
        _advance_cycle(owner, clock, 50.0)
        owner.runtime.flush(timeout=2.0)
        status = owner.runtime.store.status()
        assert status["counts"]["minute"] > 0
        summary = owner.runtime.store.query(
            start=clock.base, end=clock.base + timedelta(seconds=60),
            channels=["integrated_battery_charge_wh"], limit=10, after=None)
        assert summary["samples"]
        sample = summary["samples"][0]
        assert sample["quality"].startswith("summary_")
        assert sample["gap_count"] >= 1
        assert sample["covered_seconds"] >= 0
    finally:
        owner.close()


def test_operator_session_is_channel_selective_bounded_and_authenticated(tmp_path):
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    import urllib.error
    import urllib.request

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token = (tmp_path / "api.token").read_text()
    base = f"http://127.0.0.1:{api.port}"

    def call(path, method="GET", body=None, auth=True):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            base + path, data=data, method=method,
            headers={"Content-Type": "application/json"})
        if auth:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=4) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        owner.run_cycle()
        status, _ = call("/v1/sessions", auth=False)
        assert status == 401
        status, sessions = call("/v1/sessions")
        assert status == 200 and sessions["recording"] is False
        available = sessions["available_channels"]
        assert "battery1_power" in available and "bms_soc" in available
        # Invalid channel and over-limit duration are rejected.
        status, error = call("/v1/sessions/start", "POST", {
            "channels": ["not_a_channel"], "duration_s": 10}, auth=True)
        assert status == 400
        status, error = call("/v1/sessions/start", "POST", {
            "channels": ["battery1_power"], "duration_s": 999999}, auth=True)
        assert status == 400
        calls_before = len(transport.calls)
        status, started = call("/v1/sessions/start", "POST", {
            "channels": ["battery1_power", "integrated_battery_charge_wh"],
            "duration_s": 5, "quota_bytes": 1048576,
            "label": "battery investigation"}, auth=True)
        assert status == 200 and started["status"] == "active"
        assert started["channels"] == ["battery1_power",
                                       "integrated_battery_charge_wh"]
        # No extra Modbus requests; capture consumes existing snapshots only.
        assert len(transport.calls) == calls_before
        assert call("/v1/sessions/start", "POST", {
            "channels": ["battery1_power"]}, auth=True)[0] == 400
        _advance_cycle(owner, clock, 1.0)
        owner.runtime.flush(timeout=3.0)
        session_id = started["session_id"]
        history = owner.recording_session_history(
            session_id, start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=10)).isoformat(), limit=100)
        names = {item["name"] for item in history["samples"]}
        assert names <= {"battery1_power", "integrated_battery_charge_wh"}
        assert "battery1_power" in names
        assert "battery1_soc" not in names
        status, stopped = call("/v1/sessions/stop", "POST",
                               {"session_id": session_id}, auth=True)
        assert status == 200 and stopped["status"] == "stopped"
        # Time-limit enforcement: a new session expires after its duration.
        status, second = call("/v1/sessions/start", "POST", {
            "channels": ["battery1_soc"], "duration_s": 1,
            "quota_bytes": 1048576}, auth=True)
        assert status == 200
        clock.advance(2.0)
        owner.runtime.sessions.check_expiry()
        assert owner.runtime.sessions_status()["recording"] is False
        assert owner.runtime.sessions_status()["recent"][-1]["stop_reason"] == "expired"
    finally:
        api.stop()
        owner.close()


def test_workstation_shared_snapshot_disables_cycle_history_by_default(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    snapshot = owner.run_cycle()
    fake = type("FakeClient", (), {
        "fetch_snapshot": lambda self: snapshot,
        "request_read": lambda self, *a, **k: {
            "request_status": "failure", "error_category": "not_requested"},
        "close": lambda self: None,
    })()
    shared = SharedSnapshotTransport(
        "127.0.0.1", port=18082, client=fake,
        expected_device_id="inverter_home", clock=clock.monotonic,
        wall_clock=clock.wall, snapshot_cache_ttl_s=0.0)
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=str(tmp_path / "api.token"),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        poll_interval=1.0)
    catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
    store = Store(tmp_path / "workstation.sqlite", history_enabled=False)
    try:
        cycle_id, blocks, overrun = acquire_cycle(device, shared, catalogue, store)
        assert blocks and not overrun
        assert all(block.outcome == "success" for block in blocks)
        counts = {
            table: store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("cycles", "blocks", "measurements")
        }
        assert counts == {"cycles": 0, "blocks": 0, "measurements": 0}
        # No ARI continuous history was mirrored; auxiliary tables remain usable.
        store.begin_auxiliary("s1", "inverter_home", "physical_command_verified_readback",
                              clock.base.isoformat(), catalogue.id,
                              catalogue.version, "test")
        store.finish_auxiliary("s1", clock.base.isoformat(), status="completed")
        assert store.db.execute(
            "SELECT COUNT(*) FROM auxiliary_snapshots").fetchone()[0] == 1
    finally:
        store.close()
        shared.disconnect()
        owner.close()


def test_viewer_latest_energy_and_session_routes_use_omarchy_api(tmp_path):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface, Settings
    from ari_sofar.local_acquisition.api import LocalAcquisitionApi
    from ari_sofar.web.application import create_app

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    api = LocalAcquisitionApi(replace(owner.config.api, port=0), owner).start()
    token_path = tmp_path / "api.token"
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=api.port, token_file=str(token_path),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=api.port, token_file=str(token_path), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(database=str(database),
                        catalogue_path=str(ROOT_PATH / "registers/sofar_hyd_g3.toml"),
                        devices=(device,), retention_hours=6)
    try:
        owner.run_cycle()
        for _ in range(60):
            _advance_cycle(owner, clock, 1.0)
        owner.runtime.flush(timeout=3.0)

        async def check():
            app = create_app(settings, {"inverter_home": catalogue}, str(database),
                             start_workers=False)
            async with TestClient(TestServer(app)) as client:
                response = await client.get("/api/v1/devices/inverter_home/latest")
                assert response.status == 200
                latest = await response.json()
                by_name = {item["name"]: item
                           for item in latest["measurements"]}
                assert by_name["battery1_power"]["value"] == 100.0
                assert latest["snapshot"]["persistence"] == "ram_only"
                # No ARI cycle/measurement rows were mirrored on the Workstation.
                connection = Store(database).db
                try:
                    assert connection.execute(
                        "SELECT COUNT(*) FROM measurements").fetchone()[0] == 0
                finally:
                    connection.close()
                query = urllib_parse.urlencode({
                    "start": clock.base.isoformat(),
                    "end": (clock.base + timedelta(seconds=600)).isoformat(),
                    "channel": "battery1_power",
                })
                response = await client.get(
                    f"/api/v1/devices/inverter_home/energy?{query}")
                assert response.status == 200
                energy = await response.json()
                assert energy["status"] == "calculated"
                assert energy["positive_kwh"] > 0
                sessions = await client.get(
                    "/api/v1/devices/inverter_home/recording-sessions")
                assert sessions.status == 200
                payload = await sessions.json()
                assert payload["online"] is True
                assert "battery1_power" in payload["available_channels"]
                started = await client.post(
                    "/api/v1/devices/inverter_home/recording-sessions/start",
                    json={"channels": ["battery1_power"], "duration_s": 5,
                          "quota_bytes": 1048576})
                assert started.status == 200
                started_payload = await started.json()
                assert started_payload["status"] == "active"
                stopped = await client.post(
                    "/api/v1/devices/inverter_home/recording-sessions/stop",
                    json={"session_id": started_payload["session_id"]})
                assert stopped.status == 200
        import urllib.parse as urllib_parse
        asyncio.run(check())
    finally:
        api.stop()
        owner.close()


def test_workstation_settings_rollback_flag_and_snapshot_projection(tmp_path):
    token = tmp_path / "api.token"
    token.write_text("token")
    token.chmod(0o600)
    config = tmp_path / "config.toml"
    config.write_text(f'''database = "{tmp_path / 'db.sqlite'}"
catalogue = "{ROOT_PATH / 'registers/sofar_hyd_g3.toml'}"
shared_snapshot_persist_history = false
''' + (f'''[[devices]]
id = "inverter_home"
name = "ARI"
transport = "shared_snapshot"
address = "127.0.0.1"
port = 18082
token_file = "{token}"
use_tls = false
enabled = false
'''))
    settings = load_settings(config)
    assert settings.shared_snapshot_persist_history is False
    config.write_text(config.read_text().replace(
        "shared_snapshot_persist_history = false",
        "shared_snapshot_persist_history = true"))
    assert load_settings(config).shared_snapshot_persist_history is True

    from ari_sofar.web.snapshot_views import snapshot_to_latest
    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082, token_file=str(token),
            use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        latest = snapshot_to_latest(snapshot, device, catalogue)
        by_name = {item["name"]: item for item in latest["measurements"]}
        assert by_name["battery1_power"]["value"] == 100.0
        assert by_name["battery1_soc"]["value"] == 70.0
        assert latest["cycle"]["cycle_id"].startswith("omarchy:")
        assert latest["derived"]
        assert latest["snapshot"]["persistence"] == "ram_only"
    finally:
        owner.close()


def test_local_history_degrades_without_snapshot_interface_instead_of_404(tmp_path):
    """ARI pages may request local-history before a shared snapshot exists."""
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import Settings
    from ari_sofar.web.application import create_app

    device = Device(
        id="inverter_home", name="ARI", transport="solarman_v5",
        address="127.0.0.1", port=8899, token_file=None,
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        poll_interval=1.0)
    database = tmp_path / "viewer.sqlite"
    Store(database).close()
    catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT_PATH / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)

    async def check():
        app = create_app(settings, {"inverter_home": catalogue}, str(database),
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                "/api/v1/devices/inverter_home/local-history")
            assert response.status == 200
            payload = await response.json()
            assert payload["online"] is False
            assert payload["read_only"] is True
            assert payload["physical_write_capability"] is False
            assert payload["error_category"] == "local_snapshot_not_configured"
            assert payload["samples"] == []
            sessions = await client.get(
                "/api/v1/devices/inverter_home/recording-sessions")
            assert sessions.status == 503
            session_payload = await sessions.json()
            assert session_payload["online"] is False
            assert session_payload["recording"] is False
            assert session_payload["error_category"] == "local_snapshot_not_configured"

    asyncio.run(check())


def test_snapshot_diagnostics_fresh_and_genuine_stale_detection(tmp_path):
    from copy import deepcopy
    from ari_sofar.web.snapshot_views import (
        snapshot_diagnostics_unavailable, snapshot_to_diagnostics,
    )

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082, token_file=str(tmp_path / "api.token"),
            use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        generated = datetime.fromisoformat(snapshot["generated_at"])
        fresh = snapshot_to_diagnostics(
            snapshot, device, catalogue, max_age_seconds=10.0, now=generated)
        assert fresh["fresh"] is True
        assert fresh["has_history"] is True
        assert fresh["age_seconds"] == pytest.approx(0.0)
        assert fresh["latest_cycle"]["cycle_id"].startswith("omarchy:")
        assert fresh["latest_cycle"]["communication_outcome"] == "success"
        assert fresh["last_success_at"]
        assert fresh["recent_successful_requests"] > 0
        assert fresh["recent_failed_requests"] == 0
        assert fresh["freshness_source"] == "omarchy_ram_snapshot"
        stale = snapshot_to_diagnostics(
            snapshot, device, catalogue, max_age_seconds=10.0,
            now=generated + timedelta(seconds=30))
        assert stale["fresh"] is False
        assert stale["age_seconds"] == pytest.approx(30.0)
        assert stale["last_success_at"] == fresh["last_success_at"]
        failed_snapshot = deepcopy(snapshot)
        failed_snapshot["communication_outcome"] = "partial_failure"
        failed_snapshot["blocks"]["ac"]["outcome"] = "communication_error"
        failed_snapshot["blocks"]["ac"]["fresh"] = False
        failed_snapshot["blocks"]["ac"]["error"] = "synthetic timeout"
        failed_snapshot["blocks"]["ac"]["error_category"] = "timeout"
        failed = snapshot_to_diagnostics(
            failed_snapshot, device, catalogue, max_age_seconds=10.0, now=generated)
        assert failed["fresh"] is False
        assert failed["last_communication_failure"]["outcome"] == "communication_error"
        assert failed["last_communication_failure"]["error"] == "synthetic timeout"
        assert failed["recent_failed_requests"] == 1
        assert failed["recent_timeout_failures"] == 1
        offline = snapshot_diagnostics_unavailable(device, RuntimeError("offline"))
        assert offline["fresh"] is False
        assert offline["has_history"] is False
        assert offline["freshness_source"] == "omarchy_ram_snapshot"
        assert offline["last_communication_failure"]["error"] == "offline"
    finally:
        owner.close()


def test_snapshot_diagnostics_device_refused_degraded_is_fresh_with_limitations(
        tmp_path):
    from copy import deepcopy
    from ari_sofar.web.snapshot_views import (
        snapshot_diagnostics_unavailable, snapshot_to_diagnostics,
    )

    clock = FakeClock()
    transport = _DeviceRefusedTransport()
    owner, _ = _owner(tmp_path, transport, clock, mask_refresh_s=300.0)
    try:
        snapshot = owner.run_cycle()
        assert snapshot["cycle_outcome"] == "degraded"
        assert snapshot["communication_outcome"] == "degraded"
        assert snapshot["limitations"] == [
            "bms_system_mask_device_refused_0x03"]
        assert snapshot["degraded_blocks"] == ["bms_system_mask"]
        catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082,
            token_file=str(tmp_path / "api.token"), use_tls=False,
            enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        generated = datetime.fromisoformat(snapshot["generated_at"])
        limited = snapshot_to_diagnostics(
            snapshot, device, catalogue, max_age_seconds=10.0, now=generated)
        assert limited["fresh"] is True
        assert limited["freshness_state"] == "fresh_with_limitations"
        assert limited["fresh_with_limitations"] is True
        assert limited["degraded"] is True
        assert limited["limitations"] == [
            "bms_system_mask_device_refused_0x03"]
        assert limited["degraded_blocks"] == ["bms_system_mask"]
        assert limited["limitation_label"] == (
            "BMS interface refused by inverter — telemetry degraded "
            "(bms_system_mask, Modbus exception 0x03)")
        assert "BMS interface refused by inverter" in limited["limitation_labels"][0]
        assert "bms_system_mask" in limited["limitation_labels"][0]
        assert "telemetry degraded" in limited["limitation_labels"][0]
        assert limited["last_success_at"] == generated.isoformat()
        assert limited["last_communication_failure"] is None
        assert limited["recent_failed_requests"] == 0
        assert limited["recent_device_refused_requests"] == 1
        assert limited["consecutive_failures"] == 0
        # Freshness expiry still turns old telemetry stale.
        stale_age = snapshot_to_diagnostics(
            snapshot, device, catalogue, max_age_seconds=10.0,
            now=generated + timedelta(seconds=30))
        assert stale_age["fresh"] is False
        assert stale_age["freshness_state"] == "stale"
        # A stalled snapshot sequence or cache failures disqualify freshness.
        stalled = snapshot_to_diagnostics(
            snapshot, device, catalogue, max_age_seconds=10.0, now=generated,
            freshness_context={
                "consecutive_failures": 0,
                "sequence_advanced": False,
                "snapshot_sequence": snapshot["sequence"],
            })
        assert stalled["fresh"] is False
        assert stalled["freshness_state"] == "stale"
        cache_failed = snapshot_to_diagnostics(
            snapshot, device, catalogue, max_age_seconds=10.0, now=generated,
            freshness_context={
                "consecutive_failures": 2,
                "sequence_advanced": True,
                "snapshot_sequence": snapshot["sequence"],
            })
        assert cache_failed["fresh"] is False

        # Mixed device-refused plus timeout remains stale even if the degraded
        # labels are present.
        mixed = deepcopy(snapshot)
        mixed["blocks"]["ac"]["outcome"] = "communication_error"
        mixed["blocks"]["ac"]["fresh"] = False
        mixed["blocks"]["ac"]["error"] = "synthetic timeout"
        mixed["blocks"]["ac"]["error_category"] = "timeout"
        mixed_result = snapshot_to_diagnostics(
            mixed, device, catalogue, max_age_seconds=10.0, now=generated)
        assert mixed_result["fresh"] is False
        assert mixed_result["freshness_state"] == "stale"
        assert mixed_result["fresh_with_limitations"] is False
        assert mixed_result["last_communication_failure"]["outcome"] == \
            "communication_error"
        assert mixed_result["last_communication_failure"]["error"] == \
            "synthetic timeout"
        assert mixed_result["recent_timeout_failures"] == 1

        # A genuine communication_failure cycle remains stale, never fresh.
        failure_clock = FakeClock()
        failure_dir = tmp_path / "failure"
        failure_dir.mkdir()
        failure_owner, _ = _owner(
            failure_dir, FakeReadTransport(fail=True), failure_clock)
        try:
            failed_snapshot = failure_owner.run_cycle()
            assert failed_snapshot["cycle_outcome"] == "communication_failure"
            failed_generated = datetime.fromisoformat(
                failed_snapshot["generated_at"])
            failed = snapshot_to_diagnostics(
                failed_snapshot, device, catalogue, max_age_seconds=10.0,
                now=failed_generated)
            assert failed["fresh"] is False
            assert failed["freshness_state"] == "stale"
            assert failed["fresh_with_limitations"] is False
            assert failed["last_communication_failure"] is not None
        finally:
            failure_owner.close()
        offline = snapshot_diagnostics_unavailable(
            device, RuntimeError("offline"))
        assert offline["fresh"] is False
        assert offline["freshness_state"] == "stale"
        assert offline["limitation_labels"] == []
    finally:
        owner.close()


def _degraded_refused_snapshot_for_viewer(tmp_path, now):
    from copy import deepcopy
    clock = FakeClock()
    owner, _ = _owner(
        tmp_path, _DeviceRefusedTransport(), clock, mask_refresh_s=300.0)
    try:
        snapshot = deepcopy(owner.run_cycle())
    finally:
        owner.close()
    snapshot["generated_at"] = (now - timedelta(seconds=1)).isoformat()
    snapshot["cycle_started_at"] = (now - timedelta(seconds=2)).isoformat()
    snapshot["cycle_completed_at"] = snapshot["generated_at"]
    for block in snapshot["blocks"].values():
        if isinstance(block, dict) and block.get("outcome") == "success":
            block["request_started_at"] = (
                now - timedelta(seconds=2)).isoformat()
            block["response_received_at"] = snapshot["generated_at"]
            block["fresh"] = True
    return snapshot


def test_viewer_reports_device_refused_degraded_as_fresh_with_limitations(
        tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import CommunicationInterface, Device, Settings
    from ari_sofar.web import snapshot_views
    from ari_sofar.web.application import create_app

    now = datetime.now(timezone.utc)
    snapshot = _degraded_refused_snapshot_for_viewer(tmp_path, now)
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082,
        token_file=str(tmp_path / "api.token"), use_tls=False,
        enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005",
        protocol_version="01.36", active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True,
            address="127.0.0.1", port=18082,
            token_file=str(tmp_path / "api.token"), use_tls=False,
            network_timeout_s=4.0),))
    catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
    database = tmp_path / "viewer-degraded.sqlite"
    Store(database).close()
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT_PATH / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)

    async def fake_fetch(_device):
        return snapshot

    monkeypatch.setattr(snapshot_views, "fetch_snapshot_for_device", fake_fetch)

    async def check():
        app = create_app(
            settings, {"inverter_home": catalogue}, str(database),
            start_workers=False)
        async with TestClient(TestServer(app)) as client:
            diagnostics = await (
                await client.get("/api/v1/devices/inverter_home/diagnostics")
            ).json()
            assert diagnostics["fresh"] is True
            assert diagnostics["freshness_state"] == "fresh_with_limitations"
            assert diagnostics["degraded"] is True
            assert diagnostics["limitations"] == [
                "bms_system_mask_device_refused_0x03"]
            assert diagnostics["limitation_label"] == (
                "BMS interface refused by inverter — telemetry degraded "
                "(bms_system_mask, Modbus exception 0x03)")
            assert diagnostics["degraded_blocks"] == ["bms_system_mask"]
            assert diagnostics["last_communication_failure"] is None
            communication = diagnostics["communication"]
            assert communication["state"] == "degraded"
            assert communication["freshness_state"] == "fresh_with_limitations"
            assert communication["limitation_label"] == (
                diagnostics["limitation_label"])
            assert communication["degraded_blocks"] == ["bms_system_mask"]
            registry = await (await client.get("/api/v1/devices")).json()
            home = next(item for item in registry["devices"]
                        if item["id"] == "inverter_home")
            assert home["communication"]["state"] == "degraded"
            assert home["communication"]["freshness_state"] == \
                "fresh_with_limitations"
            assert home["communication"]["limitation_labels"] == \
                diagnostics["limitation_labels"]
            latest = await (
                await client.get("/api/v1/devices/inverter_home/latest")
            ).json()
            assert latest["freshness_state"] == "fresh_with_limitations"
            assert latest["degraded"] is True
            assert latest["limitations"] == diagnostics["limitations"]
            assert latest["limitation_label"] == diagnostics["limitation_label"]
            assert latest["cycle"]["communication_outcome"] == "degraded"
            assert latest["cycle"]["freshness_state"] == \
                "fresh_with_limitations"

    asyncio.run(check())


def test_viewer_diagnostics_and_registry_freshness_use_ram_snapshot_not_legacy_db(
        tmp_path, monkeypatch):
    import asyncio
    from copy import deepcopy
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import Settings
    from ari_sofar.measurements import BlockResult
    from ari_sofar.web import snapshot_views
    from ari_sofar.web.application import create_app

    clock = FakeClock()
    transport = FakeReadTransport()
    owner, _ = _owner(tmp_path, transport, clock)
    snapshot = owner.run_cycle()
    owner.close()
    now = datetime.now(timezone.utc)
    fresh_snapshot = deepcopy(snapshot)
    fresh_snapshot["generated_at"] = now.isoformat()
    fresh_snapshot["cycle_started_at"] = (now - timedelta(seconds=1)).isoformat()
    fresh_snapshot["cycle_completed_at"] = now.isoformat()
    for block in fresh_snapshot["blocks"].values():
        if isinstance(block, dict) and block.get("outcome") == "success":
            block["request_started_at"] = (now - timedelta(seconds=1)).isoformat()
            block["response_received_at"] = now.isoformat()
            block["fresh"] = True

    from ari_sofar.devices import CommunicationInterface, Device
    device = Device(
        id="inverter_home", name="ARI", transport="shared_snapshot",
        address="127.0.0.1", port=18082, token_file=str(tmp_path / "api.token"),
        use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
        model="HYD 10KTL-3PH", firmware="V120005", protocol_version="01.36",
        active_interface="local_snapshot",
        interfaces=(CommunicationInterface(
            id="local_snapshot", name="Omarchy local snapshot",
            transport="shared_snapshot", enabled=True, address="127.0.0.1",
            port=18082, token_file=str(tmp_path / "api.token"), use_tls=False,
            network_timeout_s=4.0),))
    database = tmp_path / "viewer.sqlite"
    store = Store(database)
    catalogue = load_catalogue(ROOT_PATH / "registers/sofar_hyd_g3_v06.toml")
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    try:
        store.begin_cycle("legacy-cycle", "inverter_home", old.isoformat(),
                          catalogue.id, catalogue.version, "test")
        block = BlockResult("ac", 0x0480, 4, old, old, 1.0, [0, 0, 0, 0],
                            "success")
        block_id = store.add_block("legacy-cycle", "inverter_home", block,
                                   catalogue.id, catalogue.version, "test")
        store.set_decode_outcome(block_id, "success")
        store.finish_cycle("legacy-cycle", old.isoformat(), False, "success")
    finally:
        store.close()
    settings = Settings(
        database=str(database),
        catalogue_path=str(ROOT_PATH / "registers/sofar_hyd_g3.toml"),
        devices=(device,), retention_hours=6)

    current_snapshot = {"value": fresh_snapshot}

    async def fake_fetch(_device):
        return current_snapshot["value"]

    monkeypatch.setattr(snapshot_views, "fetch_snapshot_for_device", fake_fetch)

    async def check():
        app = create_app(settings, {"inverter_home": catalogue}, str(database),
                         start_workers=False)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(
                "/api/v1/devices/inverter_home/diagnostics")
            assert response.status == 200
            payload = await response.json()
            assert payload["fresh"] is True
            assert payload["age_seconds"] < 10
            assert payload["has_history"] is True
            assert payload["freshness_source"] == "omarchy_ram_snapshot"
            assert payload["latest_cycle"]["cycle_id"].startswith("omarchy:")
            assert payload["last_success_at"] == now.isoformat()
            assert payload["last_communication_failure"] is None
            assert payload["recent_failed_requests"] == 0
            assert payload["blocks"]
            registry_response = await client.get("/api/v1/devices")
            assert registry_response.status == 200
            registry = await registry_response.json()
            home = next(item for item in registry["devices"]
                        if item["id"] == "inverter_home")
            assert home["communication"]["last_success_at"] == now.isoformat()
            assert home["communication"]["last_communication_failure"] is None
            # Genuine stale snapshot data remains stale through the same route.
            fresh_snapshot["generated_at"] = (
                now - timedelta(seconds=30)).isoformat()
            stale_response = await client.get(
                "/api/v1/devices/inverter_home/diagnostics")
            stale = await stale_response.json()
            assert stale["fresh"] is False
            assert stale["age_seconds"] == pytest.approx(30.0, abs=1.0)
            assert stale["freshness_source"] == "omarchy_ram_snapshot"
            assert stale["last_success_at"] == now.isoformat()
            # Energy balance must not bypass snapshot catalogue validation.
            balance_response = await client.get(
                "/api/v1/devices/inverter_home/battery-energy-balance?window_s=900")
            balance = await balance_response.json()
            assert balance["source"]["pcu_projection_error"] is None
            invalid = deepcopy(fresh_snapshot)
            invalid["catalogue_id"] = "different_catalogue"
            current_snapshot["value"] = invalid
            bad_response = await client.get(
                "/api/v1/devices/inverter_home/battery-energy-balance?window_s=900")
            bad = await bad_response.json()
            assert bad["source"]["pcu_projection_error"] == \
                "snapshot_projection_decode_withheld"
            assert bad["modules"] == {}
            assert bad["instantaneous"][
                "inverter_reported_battery_power_w"]["available"] is False

    asyncio.run(check())
