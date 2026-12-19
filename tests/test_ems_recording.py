"""Focused synthetic coverage for EMS retention correctness and recording lifecycle."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import threading
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings
from ari_sofar.ems.api import _status_payload
from ari_sofar.ems.config import EmsConfig
from ari_sofar.ems.recording import (MAX_RECORDING_DURATION_S,
                                    ResearchRecordingError,
                                    ResearchRecordingManager)
from ari_sofar.ems.shadow import ShadowRunner
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.control.system_log import SystemLogStore
from ari_sofar.web.application import create_app
from ari_sofar.web.queries import EvidenceQueries
from ari_sofar.web.keys import RUNTIME

from test_ems_core import make_frame
from test_ems_runtime import (BASE_TIME, CATALOGUE, build_production_db,
                              make_config, synthetic_device)

ROOT = Path(__file__).parents[1]


def _runner(tmp_path, *, database_name="shadow.sqlite", retention_hours=24):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1, 3, 4), start=BASE_TIME)
    config = replace(
        make_config(tmp_path, [home], enabled=True,
                    database_name=database_name),
        retention_hours=retention_hours)
    runner = ShadowRunner(
        config, [home], str(production),
        adapter=ProductionMeasurementAdapter(EvidenceQueries(production)))
    return runner, config, production, home


def _manual_service(tmp_path, *, with_history=True, recording_mode="manual",
                    enabled=True, retention_hours=24, access_token=None):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    build_production_db(production, [home, lab], offsets=(0, 1, 3, 4),
                        start=BASE_TIME)
    config = replace(
        make_config(tmp_path, [home, lab], enabled=enabled,
                    database_name="recording-ems.sqlite"),
        recording_mode=recording_mode, retention_hours=retention_hours)
    if with_history:
        # Persist a completed historical replay session so access while inactive
        # can be verified, without touching production evidence.
        store = EmsResearchStore(config.database)
        try:
            session_id = store.begin_session(
                kind="replay", mode="offline_replay",
                devices=[{"device_id": home.id, "device_name": home.name}],
                config={"synthetic": True}, source_label="synthetic_history",
                started_at=(datetime.now(timezone.utc) -
                            timedelta(hours=2)).isoformat())
            history_reference = datetime.now(timezone.utc) - timedelta(hours=2)
            frame = make_frame(
                device_id=home.id, device_name=home.name,
                cycle_id="history-cycle",
                reference_time=history_reference.isoformat(),
                cycle_started_at=(history_reference -
                                  timedelta(seconds=1)).isoformat(),
                cycle_completed_at=history_reference.isoformat(),
                channels={name: dict(value, observed_at=history_reference.isoformat())
                          for name, value in __import__(
                              "test_ems_core").base_channels().items()})
            frame_id = store.add_frame(session_id, frame)
            store.finish_session(session_id, status="completed",
                                 ended_at=(datetime.now(timezone.utc) -
                                           timedelta(hours=2)).isoformat())
            store.add_annotation(
                device_id=home.id, label="historical_event",
                start_at=(datetime.now(timezone.utc) -
                          timedelta(hours=2)).isoformat(),
                end_at=(datetime.now(timezone.utc) -
                        timedelta(hours=1, minutes=59)).isoformat(),
                notes="synthetic history")
        finally:
            store.close()
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config,
                     access_token=access_token)
    return app, app[RUNTIME], home, lab, production, config


def _system_events(path):
    store = SystemLogStore(path, read_only=True)
    try:
        events, _ = store.list_events(limit=500)
        return events
    finally:
        store.close()


def test_prune_protects_active_session_older_than_6h_and_24h(tmp_path):
    runner, config, _production, home = _runner(tmp_path)
    try:
        session_id = runner.start(started_at=BASE_TIME.isoformat())
        clock = {"now": 0.0}
        result = runner.evaluate_device(
            home.id, now=(BASE_TIME + timedelta(seconds=5)).isoformat(),
            clock=lambda: clock["now"])
        assert result["skipped"] is False
        assert result["session_id"] == session_id
        # Active session older than 6 h/24 h retention is protected from
        # deletion, while expired unannotated frames inside the active session
        # are pruned so continuous recording remains bounded by retention.
        store = EmsResearchStore(config.database)
        try:
            for hours in (6, 24):
                pruned = store.prune_expired(
                    hours,
                    now=BASE_TIME + timedelta(hours=hours + 2),
                    active_session_ids={session_id})
                assert pruned["sessions_deleted"] == 0
                assert pruned["sessions_preserved"] == 1
                assert store.session(session_id)["status"] == "in_progress"
                assert store.session(session_id)["frame_count"] == 0
            # Same-store concurrent ownership registry also protects the
            # session when a caller omits explicit active_session_ids.
            implicit = store.prune_expired(
                6, now=BASE_TIME + timedelta(hours=8))
            assert implicit["sessions_deleted"] == 0
            assert implicit["sessions_preserved"] == 1
            assert store.session(session_id)["status"] == "in_progress"
        finally:
            store.close()
        # Runner.prune uses its own active ownership and also preserves it.
        pruned = runner.prune(now=BASE_TIME + timedelta(hours=25))
        assert pruned["sessions_deleted"] == 0
        assert pruned["sessions_preserved"] == 1
        assert runner.session_id == session_id
        # Evaluation continues on the same session after repeated pruning.
        clock["now"] = 20.0
        second = runner.evaluate_device(
            home.id, now=(BASE_TIME + timedelta(seconds=6)).isoformat(),
            clock=lambda: clock["now"], force=True)
        assert second["skipped"] is False
        assert second["session_id"] == session_id
        store = EmsResearchStore(config.database, readonly=True)
        try:
            assert store.session(session_id)["frame_count"] == 1
        finally:
            store.close()
    finally:
        runner.close()
    # After graceful close the session is no longer actively owned and follows
    # normal retention as completed evidence.
    store = EmsResearchStore(config.database)
    try:
        pruned = store.prune_expired(
            24, now=datetime.now(timezone.utc) + timedelta(days=10))
        assert pruned["sessions_deleted"] == 1
    finally:
        store.close()


def test_active_session_expired_frames_pruned_with_annotation_overlap_kept(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], start=BASE_TIME)
    config = make_config(tmp_path, [home], enabled=True,
                         database_name="active-retention-ems.sqlite")
    store = EmsResearchStore(config.database)
    now = datetime.now(timezone.utc)
    try:
        session_id = store.begin_session(
            kind="shadow", mode="shadow",
            devices=[{"device_id": home.id, "device_name": home.name}],
            config={}, source_label="production_measurements",
            started_at=(now - timedelta(hours=48)).isoformat(),
            claim_ownership=True)
        old_unannotated = make_frame(
            device_id=home.id, device_name=home.name,
            cycle_id="old-unannotated",
            reference_time=(now - timedelta(hours=48)).isoformat())
        old_annotated = make_frame(
            device_id=home.id, device_name=home.name,
            cycle_id="old-annotated",
            reference_time=(now - timedelta(hours=47)).isoformat())
        recent = make_frame(
            device_id=home.id, device_name=home.name,
            cycle_id="recent-active",
            reference_time=(now - timedelta(hours=1)).isoformat())
        store.add_frame(session_id, old_unannotated)
        store.add_frame(session_id, old_annotated)
        store.add_frame(session_id, recent)
        store.add_annotation(
            device_id=home.id, label="retained_overlap",
            start_at=(now - timedelta(hours=47, minutes=30)).isoformat(),
            end_at=(now - timedelta(hours=46, minutes=30)).isoformat(),
            notes="annotation window must retain overlapping active frame")
        pruned = store.prune_expired(24, now=now)
        assert pruned["sessions_deleted"] == 0
        active = store.session(session_id)
        assert active["status"] == "in_progress"
        assert active["frame_count"] == 2
        assert store.last_active_frames_pruned == 1
        remaining_cycles = {
            row[0] for row in store.db.execute(
                "SELECT cycle_id FROM ems_frames WHERE session_id=?",
                (session_id,)).fetchall()}
        assert remaining_cycles == {"old-annotated", "recent-active"}
        assert len(store.annotations(home.id)) == 1
        # Recording can continue writing into the same active session.
        newer = make_frame(
            device_id=home.id, device_name=home.name,
            cycle_id="new-active",
            reference_time=(now - timedelta(minutes=1)).isoformat())
        store.add_frame(session_id, newer)
        assert store.session(session_id)["frame_count"] == 3
        store.finish_session(session_id, status="completed", ended_at=now.isoformat())
        # After completion the annotated overlap still pins historical evidence.
        later = store.prune_expired(24, now=now + timedelta(hours=30))
        assert later["sessions_deleted"] == 0
        assert later["sessions_preserved"] == 1
        assert store.session(session_id) is not None
        assert len(store.annotations(home.id)) == 1
    finally:
        store.close()


def test_automatic_recording_continuous_retention_bounds_frames(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1, 3, 4),
                        start=BASE_TIME)
    config = replace(
        make_config(tmp_path, [home], enabled=True,
                    database_name="auto-retention-ems.sqlite"),
        recording_mode="automatic", retention_hours=24)
    manager = ResearchRecordingManager(
        config, [home], str(production),
        adapter_factory=lambda: ProductionMeasurementAdapter(
            EvidenceQueries(production)))
    status = manager.startup()
    try:
        assert status["recording"] is True
        assert status["duration_s"] is None
        session_id = status["session_id"]
        now = datetime.now(timezone.utc)
        old_frames = 12
        for index in range(old_frames):
            frame = make_frame(
                device_id=home.id, device_name=home.name,
                cycle_id=f"continuous-{index}",
                reference_time=(now - timedelta(hours=30, minutes=index)).isoformat())
            manager._runner.store.add_frame(session_id, frame)
        assert manager._runner.store.session(session_id)["frame_count"] == old_frames
        pruned = manager.prune(now=now)
        assert pruned["sessions_deleted"] == 0
        after = manager._runner.store.session(session_id)
        assert after["status"] == "in_progress"
        assert after["frame_count"] == 0
        recent = make_frame(
            device_id=home.id, device_name=home.name,
            cycle_id="continuous-recent",
            reference_time=(now - timedelta(minutes=1)).isoformat())
        manager._runner.store.add_frame(session_id, recent)
        manager.prune(now=now)
        assert manager._runner.store.session(session_id)["frame_count"] == 1
        assert manager.status_payload()["recording"] is True
    finally:
        manager.shutdown()


def test_orphan_and_interrupted_sessions_are_not_marked_completed(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], start=BASE_TIME)
    config = make_config(tmp_path, [home], enabled=True,
                         database_name="orphan-ems.sqlite")
    store = EmsResearchStore(config.database)
    now = datetime.now(timezone.utc)
    try:
        old_orphan = store.begin_session(
            kind="shadow", mode="shadow",
            devices=[{"device_id": home.id}], config={},
            source_label="production_measurements",
            started_at=(now - timedelta(hours=30)).isoformat())
        recent_orphan = store.begin_session(
            kind="shadow", mode="shadow",
            devices=[{"device_id": home.id}], config={},
            source_label="production_measurements",
            started_at=(now - timedelta(hours=1)).isoformat())
        # A session started 30 h ago but with recent evidence should be
        # preserved until retention from its last stored frame.
        recent_evidence_orphan = store.begin_session(
            kind="shadow", mode="shadow",
            devices=[{"device_id": home.id}], config={},
            source_label="production_measurements",
            started_at=(now - timedelta(hours=30)).isoformat())
        frame = make_frame(
            device_id=home.id, device_name=home.name, cycle_id="recent-orphan",
            reference_time=(now - timedelta(minutes=5)).isoformat())
        store.add_frame(recent_evidence_orphan, frame)
        # Unowned in-progress sessions are reconciled to interrupted, never
        # completed, and old session is eventually pruned.
        pruned = store.prune_expired(24, now=now)
        assert pruned["sessions_deleted"] == 1
        assert store.session(old_orphan) is None
        recent = store.session(recent_orphan)
        assert recent["status"] == "interrupted"
        assert recent["status"] != "completed"
        assert recent["ended_at"] is None
        assert recent["summary"]["interrupted_reason"] == (
            "abandoned_in_progress_session")
        evidence_session = store.session(recent_evidence_orphan)
        assert evidence_session["status"] == "interrupted"
        assert evidence_session["frame_count"] == 1
        # Once its last evidence is older than retention, it is pruned safely.
        pruned2 = store.prune_expired(
            24, now=now + timedelta(hours=25))
        assert store.session(recent_evidence_orphan) is None
        assert pruned2["sessions_deleted"] == 2
        assert store.session(recent_orphan) is None
    finally:
        store.close()


def test_annotations_preserved_and_do_not_starve_eligible_pruning(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], start=BASE_TIME)
    config = make_config(tmp_path, [home], enabled=True,
                         database_name="pin-ems.sqlite")
    store = EmsResearchStore(config.database)
    now = datetime.now(timezone.utc)
    try:
        pinned = []
        for index in range(4):
            explicit = index % 2 == 0
            session_id = store.begin_session(
                kind="replay", mode="offline_replay",
                devices=[{"device_id": home.id}], config={},
                source_label="synthetic",
                started_at=(now - timedelta(hours=48 + index)).isoformat())
            store.finish_session(
                session_id, status="completed",
                ended_at=(now - timedelta(hours=47 + index)).isoformat())
            if explicit:
                store.add_annotation(
                    device_id=home.id, label=f"pin-{index}",
                    start_at=(now - timedelta(hours=50)).isoformat(),
                    end_at=(now - timedelta(hours=49)).isoformat(),
                    session_id=session_id)
            else:
                # Overlap-only annotation (no explicit session_id link).
                start = now - timedelta(hours=48 + index)
                frame = make_frame(
                    device_id=home.id, device_name=home.name,
                    cycle_id=f"pin-frame-{index}",
                    reference_time=(start + timedelta(minutes=5)).isoformat())
                store.add_frame(session_id, frame)
                store.add_annotation(
                    device_id=home.id, label=f"overlap-{index}",
                    start_at=start.isoformat(),
                    end_at=(start + timedelta(minutes=10)).isoformat())
            pinned.append(session_id)
        eligible = []
        for index in range(3):
            session_id = store.begin_session(
                kind="replay", mode="offline_replay",
                devices=[{"device_id": home.id}], config={},
                source_label="synthetic",
                started_at=(now - timedelta(hours=30 + index)).isoformat())
            store.finish_session(
                session_id, status="completed",
                ended_at=(now - timedelta(hours=29 + index)).isoformat())
            eligible.append(session_id)
        # One-session batches with older preserved sessions must still prune the
        # newer eligible sessions rather than starving behind pinned rows.
        deleted_total = 0
        for _ in range(3):
            pruned = store.prune_expired(24, now=now, batch_size=1)
            assert pruned["sessions_deleted"] == 1
            assert pruned["sessions_preserved"] == 4
            assert pruned["annotations_preserved"] == 4
            deleted_total += pruned["sessions_deleted"]
        assert deleted_total == 3
        for session_id in pinned:
            assert store.session(session_id) is not None
        for session_id in eligible:
            assert store.session(session_id) is None
        assert len(store.annotations(home.id)) == 4
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        store.close()


def test_manual_and_automatic_config_modes_are_backward_compatible(tmp_path):
    base = f'''
[ems]
enabled = true
mode = "shadow"
decision_interval_s = 1.0
database = "{tmp_path / 'ems.sqlite'}"
retention_hours = 24
[ems.limits]
max_charge_w = 1000
max_discharge_w = 1000
max_grid_import_w = 2000
max_grid_export_w = 2000
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous"]
'''
    from ari_sofar.ems.config import load_ems_config
    legacy_path = tmp_path / "legacy.toml"
    legacy_path.write_text(base, encoding="utf-8")
    legacy = load_ems_config(legacy_path)
    assert legacy.recording_mode == "automatic"
    assert legacy.automatic_recording is True
    manual_text = base.replace(
        "retention_hours = 24\n",
        'retention_hours = 24\nrecording_mode = "manual"\n')
    manual_path = tmp_path / "manual.toml"
    manual_path.write_text(manual_text, encoding="utf-8")
    manual = load_ems_config(manual_path)
    assert manual.recording_mode == "manual"
    assert manual.automatic_recording is False
    assert manual.enabled is True and manual.effective_mode == "shadow"
    assert manual.recording_supported is True
    bad_text = base.replace(
        "retention_hours = 24\n",
        'retention_hours = 24\nrecording_mode = "automatic-ish"\n')
    bad_path = tmp_path / "bad.toml"
    bad_path.write_text(bad_text, encoding="utf-8")
    with pytest.raises(ValueError, match="recording_mode"):
        load_ems_config(bad_path)
    # Legacy example remains disabled-by-default and is not auto-started.
    example = load_ems_config(ROOT / "config.ems.example.toml")
    assert example.enabled is False
    assert example.recording_mode == "automatic"
    assert example.automatic_recording is False


def test_manual_startup_inactive_no_auto_resume_and_orphan_reconciled(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], start=BASE_TIME)
    config = replace(make_config(tmp_path, [home], enabled=True,
                                 database_name="lifecycle-ems.sqlite"),
                     recording_mode="manual")
    events = []
    manager = ResearchRecordingManager(
        config, [home], str(production),
        adapter_factory=lambda: ProductionMeasurementAdapter(
            EvidenceQueries(production)),
        event_sink=lambda **kwargs: events.append(kwargs))
    status = manager.startup()
    assert status["state"] == "inactive"
    assert status["recording"] is False
    assert status["startup_recording_mode"] == "manual"
    # A live recording is not silently resumed by a fresh manager instance.
    started = manager.start_recording(
        devices=[home.id], strategies=["observe_autonomous"],
        duration_s=None)
    assert started["recording"] is True
    old_session = started["session_id"]
    # Simulate an abrupt process death: drop the manager without graceful stop,
    # leave its session in_progress, and start a fresh manual manager.
    manager._runner.request_stop()  # avoid background writes in this synthetic test
    # Simulate abrupt process death: the previous process's in-memory active
    # ownership registry is gone, while its session row remains in_progress.
    from ari_sofar.ems.store import unregister_active_session
    unregister_active_session(config.database, old_session)
    new_manager = ResearchRecordingManager(
        config, [home], str(production),
        adapter_factory=lambda: ProductionMeasurementAdapter(
            EvidenceQueries(production)))
    status2 = new_manager.startup()
    assert status2["recording"] is False
    assert status2["state"] == "inactive"
    store = EmsResearchStore(config.database, readonly=True)
    try:
        session = store.session(old_session)
        assert session["status"] == "interrupted"
        assert session["status"] != "completed"
        assert session["ended_at"] is None
    finally:
        store.close()
    # Automatic startup preserves existing behavior and creates its session.
    auto_config = replace(config, recording_mode="automatic",
                          database=str(tmp_path / "auto-ems.sqlite"))
    automatic = ResearchRecordingManager(
        auto_config, [home], str(production),
        adapter_factory=lambda: ProductionMeasurementAdapter(
            EvidenceQueries(production)))
    auto_status = automatic.startup()
    assert auto_status["recording"] is True
    assert auto_status["startup_recording_mode"] == "automatic"
    auto_session = auto_status["session_id"]
    automatic.stop_recording(reason="manual_stop")
    # A fresh manual startup on the same database does not auto start again.
    manual_again = ResearchRecordingManager(
        replace(auto_config, recording_mode="manual"), [home],
        str(production),
        adapter_factory=lambda: ProductionMeasurementAdapter(
            EvidenceQueries(production)))
    assert manual_again.startup()["recording"] is False
    assert auto_session


def test_recording_api_start_stop_selection_history_and_system_log(tmp_path):
    app, runtime, home, lab, production, config = _manual_service(tmp_path)
    audit_hash = hashlib.sha256(production.read_bytes()).hexdigest()

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        before_controls = {device_id: control.snapshot()
                           for device_id, control in runtime.controls.items()}
        try:
            # GET status is read-only and does not start recording.
            status = await (await client.get("/api/v1/ems/recording")).json()
            assert status["contract"] == "ems_research_recording_v1"
            assert status["recording"] is False
            assert status["state"] == "inactive"
            assert status["startup_recording_mode"] == "manual"
            assert status["retention_hours"] == 24
            assert status["physical_control"] is False
            assert status["shadow_only"] is True
            # Historical APIs remain available while inactive.
            query_now = datetime.now(timezone.utc)
            history_params = {
                "limit": 10,
                "start": (query_now - timedelta(hours=4)).isoformat(),
                "end": query_now.isoformat(),
            }
            history = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params=history_params)).json()
            assert history["point_count"] == 1
            annotations = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/annotations")).json()
            assert annotations["annotations"][0]["label"] == "historical_event"
            latest = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/latest")).json()
            assert latest["frame"] is not None
            # GET must never change recording state.
            assert (await client.get(
                "/api/v1/ems/recording/start")).status == 405
            assert (await client.get(
                "/api/v1/ems/recording/stop")).status == 405
            assert (await (await client.get(
                "/api/v1/ems/recording")).json())["recording"] is False
            # Stop is idempotent while inactive.
            idle_stop = await client.post("/api/v1/ems/recording/stop",
                                          json={})
            assert idle_stop.status == 200
            idle_payload = await idle_stop.json()
            assert idle_payload["changed"] is False
            assert idle_payload["reason"] == "not_recording"
            # Invalid selections and bounds are explicit 400/409 failures.
            bad_device = await client.post(
                "/api/v1/ems/recording/start", json={"devices": ["missing"]})
            assert bad_device.status == 409
            assert (await bad_device.json())["error_category"] == "unknown_device"
            bad_strategy = await client.post(
                "/api/v1/ems/recording/start",
                json={"devices": [home.id],
                      "strategies": ["does_not_exist"]})
            assert bad_strategy.status == 400
            assert (await bad_strategy.json())["error_category"] == "unknown_strategy"
            bad_duration = await client.post(
                "/api/v1/ems/recording/start",
                json={"duration_s": MAX_RECORDING_DURATION_S + 1})
            assert bad_duration.status == 400
            assert (await bad_duration.json())["error_category"] == "invalid_duration"
            # Start selected device and configured strategy subset.
            started_resp = await client.post(
                "/api/v1/ems/recording/start",
                json={"devices": [home.id],
                      "strategies": {"inverter_home": ["observe_autonomous",
                                                       "zero_pcc"]},
                      "duration_s": 30})
            assert started_resp.status == 200, await started_resp.text()
            started = await started_resp.json()
            assert started["request_status"] == "success"
            assert started["changed"] is True
            assert started["recording"] is True
            assert started["session_id"]
            assert started["started_at"] and started["ended_at"] is None
            assert started["devices"] == [home.id]
            assert started["strategies"] == {
                home.id: ["observe_autonomous", "zero_pcc"]}
            assert started["duration_s"] == 30
            assert started["expires_at"]
            assert started["physical_control"] is False
            # A duplicate start is refused and does not create another runner.
            duplicate = await client.post(
                "/api/v1/ems/recording/start", json={})
            assert duplicate.status == 409
            assert (await duplicate.json())["error_category"] == (
                "recording_already_active")
            # Evaluate one synthetic production frame for the selected subset.
            result = runtime.ems_runner.evaluate_device(
                home.id, now=(BASE_TIME + timedelta(seconds=5)).isoformat(),
                force=True)
            assert result["skipped"] is False
            assert {item["decision"]["strategy_id"]
                    for item in result["decisions"]} == {
                "observe_autonomous", "zero_pcc"}
            active = await (await client.get(
                "/api/v1/ems/recording")).json()
            assert active["recording"] is True
            assert active["counts"]["frames"] == 1
            assert active["counts"]["decisions"] == 2
            assert active["counts"]["simulations"] == 1
            assert active["storage"]["database_total_bytes"] > 0
            assert active["storage"]["filesystem"]["available_bytes"] > 0
            assert active["storage"]["filesystem"]["total_bytes"] >= (
                active["storage"]["filesystem"]["available_bytes"])
            assert active["storage"]["logical_recording_data"]["frames"] == 1
            assert active["storage"]["logical_recording_data"]["decisions"] == 2
            assert active["storage"]["logical_recording_data"]["payload_bytes"] is None
            # Stop finalizes the session and returns start/end/counts/storage.
            stopped_resp = await client.post(
                "/api/v1/ems/recording/stop", json={})
            assert stopped_resp.status == 200
            stopped = await stopped_resp.json()
            assert stopped["request_status"] == "success"
            assert stopped["changed"] is True
            assert stopped["recording"] is False
            assert stopped["state"] == "inactive"
            assert stopped["session_id"] == started["session_id"]
            assert stopped["started_at"] == started["started_at"]
            assert stopped["ended_at"] is not None
            assert stopped["counts"] == {
                "frames": 1, "decisions": 2, "simulations": 1}
            assert stopped["stopped_reason"] == "manual_stop"
            assert stopped["last_session"]["session_id"] == started["session_id"]
            repeated = await (await client.post(
                "/api/v1/ems/recording/stop", json={})).json()
            assert repeated["changed"] is False
            # Status endpoint exposes independent recording state too.
            ems_status = await (await client.get("/api/v1/ems/status")).json()
            assert ems_status["recording"]["recording"] is False
            # Previous sessions are available through the read-only history API.
            sessions_payload = await (await client.get(
                "/api/v1/ems/recording/sessions",
                params={"limit": 25})).json()
            assert sessions_payload["database_available"] is True
            stored = {item["session_id"]: item
                      for item in sessions_payload["sessions"]}
            assert started["session_id"] in stored
            recorded = stored[started["session_id"]]
            assert recorded["status"] == "completed"
            assert recorded["frame_count"] == 1
            assert recorded["decision_count"] == 2
            assert recorded["simulation_count"] == 1
            assert [item["device_id"] for item in recorded["devices"]] == [home.id]
            assert recorded["started_at"] and recorded["ended_at"]
            # Historical access remains available after stopping.
            history2 = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params=history_params)).json()
            assert history2["point_count"] >= 1
            await asyncio.to_thread(runtime.system_log.flush, 5.0)
            events = _system_events(runtime.system_log.path)
            types = [event["event_type"] for event in events]
            assert "ems_research_recording_started" in types
            assert "ems_research_recording_stopped" in types
            stopped_events = [
                event for event in events
                if event["event_type"] == "ems_research_recording_stopped"
                and event["session_id"] == started["session_id"]]
            assert stopped_events
            metadata = stopped_events[0]["metadata"]
            assert metadata["reason"] == "manual_stop"
            assert metadata["counts"]["frames"] == 1
            assert "measurements" not in metadata
            # Recording lifecycle did not alter inverter control state or
            # acquisition workers.
            assert {device_id: control.snapshot()
                    for device_id, control in runtime.controls.items()} == before_controls
            assert runtime.workers == {}
        finally:
            await client.close()

    asyncio.run(scenario())
    assert hashlib.sha256(production.read_bytes()).hexdigest() == audit_hash
    assert config.retention_hours == 24


def test_automatic_duration_expiry_and_concurrent_start_requests(tmp_path):
    app, runtime, home, _lab, _production, _config = _manual_service(
        tmp_path, with_history=False)

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            responses = await asyncio.gather(
                client.post("/api/v1/ems/recording/start",
                            json={"duration_s": 0.15}),
                client.post("/api/v1/ems/recording/start",
                            json={"duration_s": 0.15}))
            statuses = sorted(resp.status for resp in responses)
            assert statuses == [200, 409]
            success = next(resp for resp in responses if resp.status == 200)
            payload = await success.json()
            session_id = payload["session_id"]
            deadline = time.monotonic() + 4.0
            final = None
            while time.monotonic() < deadline:
                current = await (await client.get(
                    "/api/v1/ems/recording")).json()
                if not current["recording"]:
                    final = current
                    break
                await asyncio.sleep(0.03)
            assert final is not None
            assert final["state"] == "inactive"
            assert final["session_id"] == session_id
            assert final["ended_at"] is not None
            assert final["stopped_reason"] == "duration_expired"
            assert final["last_session"]["status"] == "completed"
            await asyncio.to_thread(runtime.system_log.flush, 5.0)
            events = _system_events(runtime.system_log.path)
            assert any(
                event["event_type"] == "ems_research_recording_stopped" and
                event["session_id"] == session_id and
                event["metadata"].get("reason") == "duration_expired"
                for event in events)
            # A fresh start works after expiry, and stop/start are repeatable.
            await asyncio.sleep(0.05)
            second = await client.post("/api/v1/ems/recording/start",
                                       json={"devices": [home.id]})
            assert second.status == 200
            second_payload = await second.json()
            assert second_payload["session_id"] != session_id
            assert second_payload["recording"] is True
            assert (await client.post("/api/v1/ems/recording/stop",
                                      json={})).status == 200
            third = await client.post("/api/v1/ems/recording/start",
                                      json={"devices": [home.id]})
            assert third.status == 200
            assert (await client.post("/api/v1/ems/recording/stop",
                                      json={})).status == 200
        finally:
            await client.close()

    asyncio.run(scenario())


def test_recording_failure_recovery_and_safe_shutdown(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0,), start=BASE_TIME)
    config = replace(make_config(tmp_path, [home], enabled=True,
                                 database_name="failure-ems.sqlite"),
                     recording_mode="manual")
    events = []
    attempts = {"count": 0}

    def adapter_factory():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("synthetic adapter failure")
        return ProductionMeasurementAdapter(EvidenceQueries(production))

    manager = ResearchRecordingManager(
        config, [home], str(production),
        adapter_factory=adapter_factory,
        event_sink=lambda **kwargs: events.append(kwargs))
    manager.startup()
    with pytest.raises(ResearchRecordingError) as excinfo:
        manager.start_recording(devices=[home.id], strategies=["observe_autonomous"])
    assert excinfo.value.category == "recording_start_failed"
    failed = manager.status_payload()
    assert failed["recording"] is False
    assert failed["state"] == "failed"
    assert "synthetic adapter failure" in failed["last_error"]
    assert any(event["event_type"] == "ems_research_recording_failed"
               for event in events)
    # Recovery after explicit failure is allowed and clears the lifecycle error.
    recovered = manager.start_recording(
        devices=[home.id], strategies=["observe_autonomous"])
    assert recovered["recording"] is True
    assert recovered["last_error"] is None
    session_id = recovered["session_id"]
    # Shutdown finalizes gracefully with explicit reason and no completed
    # classification for an ungraceful abandoned process.
    shut = manager.shutdown()
    assert shut["recording"] is False
    assert shut["session_id"] == session_id
    assert shut["stopped_reason"] == "service_shutdown"
    assert shut["ended_at"] is not None
    assert shut["last_session"]["status"] == "completed"
    assert any(event["event_type"] == "ems_research_recording_stopped" and
               event["metadata"].get("reason") == "service_shutdown"
               for event in events)


def test_inactive_monitoring_no_new_frames_and_independent_retention(tmp_path):
    app, runtime, home, _lab, _production, config = _manual_service(
        tmp_path, with_history=False)
    # Seed an expired unannotated historical session and a pinned old session.
    store = EmsResearchStore(config.database)
    now = datetime.now(timezone.utc)
    try:
        expired = store.begin_session(
            kind="replay", mode="offline_replay",
            devices=[{"device_id": home.id}], config={}, source_label="old",
            started_at=(now - timedelta(hours=30)).isoformat())
        store.finish_session(expired, status="completed",
                             ended_at=(now - timedelta(hours=29)).isoformat())
        pinned = store.begin_session(
            kind="replay", mode="offline_replay",
            devices=[{"device_id": home.id}], config={}, source_label="pinned",
            started_at=(now - timedelta(hours=48)).isoformat())
        store.finish_session(pinned, status="completed",
                             ended_at=(now - timedelta(hours=47)).isoformat())
        store.add_annotation(
            device_id=home.id, label="keep_pinned",
            start_at=(now - timedelta(hours=50)).isoformat(),
            end_at=(now - timedelta(hours=49)).isoformat(),
            session_id=pinned)
        before = store.counts()
    finally:
        store.close()

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # Inactive monitoring publishes normal cycle notifications only;
            # no research runner exists and no new research frames are written.
            runtime.loop = asyncio.get_running_loop()
            runtime.publish(home.id, "synthetic-cycle")
            await asyncio.sleep(0.05)
            after = EmsResearchStore(config.database, readonly=True)
            try:
                assert after.counts() == before
            finally:
                after.close()
            # Retention is independent of active recording.
            assert runtime.ems_recording.retention_should_run() is True
            result = runtime.ems_recording.prune(now=now)
            assert result["sessions_deleted"] == 1
            assert result["sessions_preserved"] == 1
            assert result["annotations_preserved"] == 1
            after_prune = EmsResearchStore(config.database, readonly=True)
            try:
                assert after_prune.session(expired) is None
                assert after_prune.session(pinned) is not None
                assert after_prune.annotations(home.id)[0]["label"] == "keep_pinned"
            finally:
                after_prune.close()
            # Historical API remains readable while inactive after pruning.
            history = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"limit": 10})).json()
            assert history["point_count"] == 0
        finally:
            await client.close()

    asyncio.run(scenario())
    assert runtime.ems_config.retention_hours == 24
    assert runtime.ems_runner is None


def test_concurrent_prune_and_evaluation_keep_active_session(tmp_path):
    app, runtime, home, _lab, _production, config = _manual_service(
        tmp_path, with_history=False)
    runtime.ems_recording.startup()
    started = runtime.ems_recording.start_recording(
        devices=[home.id], strategies=["observe_autonomous"])
    session_id = started["session_id"]
    # Simulate a long-running active session older than retention.
    store = EmsResearchStore(config.database)
    try:
        with store.db:
            store.db.execute(
                "UPDATE ems_sessions SET started_at=? WHERE session_id=?",
                ((datetime.now(timezone.utc) -
                  timedelta(hours=36)).isoformat(), session_id))
    finally:
        store.close()
    errors = []

    def evaluate_loop():
        try:
            for index in range(8):
                runtime.ems_runner.evaluate_device(
                    home.id,
                    now=(BASE_TIME + timedelta(seconds=5 + index)).isoformat(),
                    force=True)
                time.sleep(0.002)
        except Exception as exc:  # pragma: no cover - assertion below
            errors.append(exc)

    def prune_loop():
        try:
            for _ in range(8):
                result = runtime.ems_recording.prune(
                    now=datetime.now(timezone.utc))
                assert result["sessions_deleted"] == 0
                assert result["sessions_preserved"] == 1
                time.sleep(0.002)
        except Exception as exc:  # pragma: no cover - assertion below
            errors.append(exc)

    threads = [threading.Thread(target=evaluate_loop),
               threading.Thread(target=prune_loop)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors, errors
    active = runtime.ems_recording.status_payload()
    assert active["recording"] is True
    assert active["session_id"] == session_id
    assert active["counts"]["frames"] == 8
    stopped = runtime.ems_recording.stop_recording()
    assert stopped["recording"] is False
    assert stopped["ended_at"] is not None
    assert stopped["counts"]["frames"] == 8


def test_inflight_evaluation_and_concurrent_stops_finalize_safely(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1, 3, 4),
                        start=BASE_TIME)
    config = replace(make_config(tmp_path, [home], enabled=True,
                                 database_name="inflight-ems.sqlite"),
                     recording_mode="manual")
    entered = threading.Event()
    release = threading.Event()
    base_adapter = ProductionMeasurementAdapter(EvidenceQueries(production))

    class BlockingAdapter:
        def frame_for_device(self, *args, **kwargs):
            entered.set()
            release.wait(5.0)
            return base_adapter.frame_for_device(*args, **kwargs)

    manager = ResearchRecordingManager(
        config, [home], str(production),
        adapter_factory=lambda: BlockingAdapter())
    manager.startup()
    started = manager.start_recording(
        devices=[home.id], strategies=["observe_autonomous"])
    session_id = started["session_id"]
    result_holder = {}

    def evaluate():
        try:
            result_holder["result"] = manager._runner.evaluate_device(
                home.id, now=(BASE_TIME + timedelta(seconds=5)).isoformat(),
                force=True)
        except Exception as exc:  # pragma: no cover - assertion below
            result_holder["error"] = exc

    evaluator = threading.Thread(target=evaluate)
    evaluator.start()
    assert entered.wait(2.0)
    # Stop requests block new evaluations and waits for safe finalization
    # while the read-only frame preparation is still in flight.
    stop_results = []
    errors = []

    def stop():
        try:
            stop_results.append(manager.stop_recording(reason="manual_stop"))
        except Exception as exc:  # pragma: no cover - assertion below
            errors.append(exc)

    stoppers = [threading.Thread(target=stop) for _ in range(2)]
    for thread in stoppers:
        thread.start()
    release.set()
    evaluator.join(5.0)
    for thread in stoppers:
        thread.join(5.0)
    assert not errors
    assert not evaluator.is_alive()
    assert "error" not in result_holder
    result = result_holder["result"]
    assert result["skipped"] is True
    assert result["reason"] == "recording_stopped"
    assert len(stop_results) == 2
    assert sorted(item["changed"] for item in stop_results) == [False, True]
    final = manager.status_payload()
    assert final["recording"] is False
    assert final["session_id"] == session_id
    assert final["counts"] == {"frames": 0, "decisions": 0, "simulations": 0}
    store = EmsResearchStore(config.database, readonly=True)
    try:
        session = store.session(session_id)
        assert session["status"] == "completed"
        assert session["ended_at"] is not None
        assert session["frame_count"] == 0
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        store.close()
    # A new recording can start after concurrent stop finalization.
    restarted = manager.start_recording(
        devices=[home.id], strategies=["observe_autonomous"])
    assert restarted["recording"] is True
    assert restarted["session_id"] != session_id
    manager.stop_recording(reason="manual_stop")


def test_recording_endpoints_use_existing_auth_protection(tmp_path):
    import base64
    app, runtime, home, _lab, _production, _config = _manual_service(
        tmp_path, with_history=False, access_token="synthetic-secret")

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            assert (await client.get("/api/v1/ems/recording")).status == 401
            assert (await client.get(
                "/api/v1/ems/recording/sessions")).status == 401
            assert (await client.post(
                "/api/v1/ems/recording/start", json={})).status == 401
            assert (await client.post(
                "/api/v1/ems/recording/stop", json={})).status == 401
            assert runtime.ems_recording.status_payload()["recording"] is False
            wrong = base64.b64encode(b"viewer:wrong").decode()
            assert (await client.post(
                "/api/v1/ems/recording/start", json={},
                headers={"Authorization": f"Basic {wrong}"})).status == 401
            correct = base64.b64encode(
                b"viewer:synthetic-secret").decode()
            headers = {"Authorization": f"Basic {correct}"}
            assert (await client.get(
                "/api/v1/ems/recording", headers=headers)).status == 200
            assert (await client.get(
                "/api/v1/ems/recording/sessions", headers=headers)).status == 200
            started = await client.post(
                "/api/v1/ems/recording/start", json={"devices": [home.id]},
                headers=headers)
            assert started.status == 200
            stopped = await client.post(
                "/api/v1/ems/recording/stop", json={}, headers=headers)
            assert stopped.status == 200
        finally:
            await client.close()

    asyncio.run(scenario())
