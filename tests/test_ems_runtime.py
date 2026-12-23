"""Synthetic runtime tests: replay, shadow mode, persistence, API, no writes."""
from __future__ import annotations

import ast
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Settings, get_device, load_settings
from ari_sofar.ems.adapter import (EmonioRecordedAdapter,
                                   ProductionMeasurementAdapter,
                                   SyntheticMeasurementAdapter)
from ari_sofar.ems.analysis import analyze_frame_phases
from ari_sofar.ems.config import EmsConfig, EmsDeviceConfig, EmsLimits
from ari_sofar.ems.replay import run_replay
from ari_sofar.ems.reporting import (analyze_event_window, comparison_report,
                                     frame_metrics, history_points)
from ari_sofar.ems.shadow import ShadowRunner
from ari_sofar.ems.store import EmsResearchStore
from ari_sofar.ems.strategies import StrategyEngine
from ari_sofar.storage import Store
from ari_sofar.web.application import create_app
from ari_sofar.web.keys import RUNTIME
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


class SyntheticBlockTransport:
    """Produces synthetic SOFAR AC/PV/battery blocks; no write method exists."""

    def __init__(self, *, pcc_total=300, phases=(-100, 500, -100),
                 battery_power=120, pv_power=180, soc=55, temperature=25,
                 inverter_total=50, inverter_phases=(20, -30, 60)):
        self.pcc_total = pcc_total
        self.phases = phases
        self.battery_power = battery_power
        self.pv_power = pv_power
        self.soc = soc
        self.temperature = temperature
        self.inverter_total = inverter_total
        self.inverter_phases = inverter_phases

    @staticmethod
    def _s16(value):
        return int(round(value)) & 0xFFFF

    def read_holding_registers(self, address, count):
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4  # synthetic full AC capability mask
            words[4] = 5000  # frequency 50.00
            words[5] = self._s16(self.inverter_total / 10)
            words[8] = self._s16(self.pcc_total / 10)
            words[13] = 2300
            words[14] = 100
            words[15] = self._s16(self.inverter_phases[0] / 10)
            words[18] = 100
            words[19] = self._s16(self.phases[0] / 10)
            words[24] = 2290
            words[25] = 100
            words[26] = self._s16(self.inverter_phases[1] / 10)
            words[29] = 200
            words[30] = self._s16(self.phases[1] / 10)
            words[35] = 2310
            words[36] = 150
            words[37] = self._s16(self.inverter_phases[2] / 10)
            words[40] = 100
            words[41] = self._s16(self.phases[2] / 10)
        elif address == 0x0584:
            words[0] = 3000
            words[1] = 100
            words[2] = self._s16(self.pv_power / 10)
            words[3] = 3000
            words[4] = 100
            words[5] = 0
        elif address == 0x0604:
            words[0] = 520
            words[1] = 230
            words[2] = self._s16(self.battery_power / 10)
            words[3] = self._s16(self.temperature)
            words[4] = self._s16(self.soc)
            words[5] = 98
        return words

    def write_holding_register(self, *_args, **_kwargs):
        raise AssertionError("EMS must never write a register")

    def disconnect(self):
        pass


def synthetic_device(device_id="inverter_home", name="ARI synthetic"):
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_home")
    return replace(base, id=device_id, name=name, address="SET_LOCALLY",
                   enabled=True, catalogue="sofar_hyd_g3", firmware="V120005",
                   model="HYD 10KTL-3PH")


def _shift_cycle(store, cycle_id, at):
    with store.db:
        store.db.execute("UPDATE cycles SET started_at=?,completed_at=? WHERE cycle_id=?",
                         (at.isoformat(), at.isoformat(), cycle_id))
        store.db.execute("UPDATE blocks SET request_started_at=?,response_received_at=? "
                         "WHERE cycle_id=?", (at.isoformat(), at.isoformat(), cycle_id))
        store.db.execute("UPDATE measurements SET request_started_at=?,"
                         "response_received_at=? WHERE cycle_id=?",
                         (at.isoformat(), at.isoformat(), cycle_id))


def build_production_db(path, devices, *, offsets=(0, 1, 3, 4), start=BASE_TIME,
                        values_by_index=None):
    store = Store(path)
    for device_offset, device in enumerate(devices):
        for index, offset in enumerate(offsets):
            values = {"pcc_total": 300 + index * 60 + device_offset * 600,
                      "phases": (-100 - index * 20, 500 + index * 20,
                                 -100 - index * 10),
                      "battery_power": 120 + index * 20,
                      "pv_power": 180 + index * 10,
                      "soc": 55 + index,
                      "temperature": 25 + index,
                      "inverter_total": 50 + index * 10,
                      "inverter_phases": (20 + index, -30 - index, 60 + index)}
            if values_by_index and index in values_by_index:
                values.update(values_by_index[index])
            cycle_id, _blocks, _overrun = acquire_cycle(
                device, SyntheticBlockTransport(**values), CATALOGUE, store)
            _shift_cycle(store, cycle_id, start + timedelta(seconds=offset))
    store.close()


def make_config(tmp_path, devices, *, enabled=True, database_name="ems.sqlite"):
    return EmsConfig(
        enabled=enabled, mode="shadow", decision_interval_s=1.0,
        database=str(tmp_path / database_name), retention_hours=24,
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


def test_production_adapter_and_emonio_adapter_normalize_readonly(tmp_path):
    production = tmp_path / "production.sqlite"
    device = synthetic_device()
    build_production_db(production, [device], offsets=(0,), start=BASE_TIME)
    adapter = ProductionMeasurementAdapter(EvidenceQueries(production))
    reference = (BASE_TIME + timedelta(seconds=1)).isoformat()
    frame = adapter.frame_for_device(device, now=reference)
    assert frame.source == "production_measurements"
    assert frame.cycle_id is not None
    assert frame.usable_value("pcc_active_power_total_w") == -300  # raw +300 inverted
    assert frame.usable_value("pcc_l1_active_power_w") == 100
    assert frame.usable_value("pcc_l2_active_power_w") == -500
    assert frame.usable_value("pcc_l3_active_power_w") == 100
    assert frame.usable_value("battery_power_w") == 120
    assert frame.usable_value("pv_power_w") == 180
    assert frame.usable_value("battery_soc_pct") == 55
    assert frame.usable_value("inverter_active_power_total_w") == 50
    assert "missing_battery_limits" in frame.validation.warnings
    assert frame.timing["non_simultaneous_channels"] is True
    metrics = frame_metrics(frame)
    assert metrics["pcc_total_w"] == -300
    assert metrics["phase_cancellation"] == pytest.approx(4 / 7)

    # Emonio recorded adapter is independent and preserves metadata/limitations.
    records = [
        {"timestamp": "2025-12-31T23:59:59+00:00",
         "measurements": {"pcc_active_power_total_w": 999}},
        {"timestamp": "2026-01-01T00:00:00+00:00",
         "sampling_interval_s": 5.0,
         "ct_configuration": {"ratio": "40/5", "location": "PCC"},
         "phase_mapping": {"l1": "A", "l2": "B", "l3": "C"},
         "sign_conventions": {"pcc": "import_positive", "battery": "charge_positive"},
         "measurement_location": "site PCC",
         "synchronization_uncertainty_s": 0.75,
         "data_quality": "valid",
         "measurements": {
             "pcc_active_power_total_w": 250,
             "pcc_l1_active_power_w": 100,
             "pcc_l2_active_power_w": -400,
             "pcc_l3_active_power_w": 50,
             "battery_power_w": 80,
         }},
    ]
    emonio = EmonioRecordedAdapter(records)
    frame2 = emonio.frame_for_device(device, now="2026-01-01T00:00:01+00:00",
                                     validation_options={"max_age_s": 5})
    assert frame2.source == "emonio_recorded"
    assert frame2.usable_value("pcc_active_power_total_w") == 250
    assert frame2.metadata["sampling_interval_s"] == 5.0
    assert frame2.metadata["synchronization_uncertainty_s"] == 0.75
    assert frame2.metadata["measurement_location"] == "site PCC"
    assert frame2.metadata["ct_configuration"]["ratio"] == "40/5"
    assert frame2.metadata["phase_mapping"]["l2"] == "B"
    assert frame2.metadata["sign_conventions"]["pcc"] == "import_positive"
    empty = EmonioRecordedAdapter([]).frame_for_device(device, now=reference)
    assert empty.validation.status == "unavailable"
    assert empty.metadata["insufficient_records"] is True


def test_historical_replay_readonly_preserves_timestamps_gaps_and_is_reproducible(tmp_path):
    production = tmp_path / "production.sqlite"
    device = synthetic_device()
    build_production_db(production, [device], offsets=(0, 1, 3, 4), start=BASE_TIME)
    before = hashlib.sha256(production.read_bytes()).hexdigest()
    config = make_config(tmp_path, [device], database_name="replay.sqlite")
    strategy_ids = {device.id: ["observe_autonomous", "zero_pcc", "charge_only",
                                "fixed_battery_power", "phase_aware_research"]}
    start = BASE_TIME.isoformat()
    end = (BASE_TIME + timedelta(seconds=10)).isoformat()
    summary = run_replay(
        production, config.database, config, [device], start=start, end=end,
        strategy_ids=strategy_ids)
    assert summary["kind"] == "replay"
    assert summary["mode"] == "offline_replay"
    assert summary["shadow_only"] is True and summary["physical_control"] is False
    device_summary = summary["devices"][device.id]
    assert device_summary["frame_count"] == 4  # gap at 2 s preserved, no interpolation
    assert device_summary["decision_count"] == 20
    assert device_summary["simulation_count"] > 0
    assert device_summary["average_frame_computational_ms"] is not None
    assert summary["computational_ms"] >= 0
    assert hashlib.sha256(production.read_bytes()).hexdigest() == before

    store = EmsResearchStore(config.database, readonly=True)
    try:
        session = store.session(summary["session_id"])
        assert session["kind"] == "replay" and session["status"] == "completed"
        assert session["frame_count"] == 4 and session["decision_count"] == 20
        frames = store.frames(device.id, start=start, end=end)
        times = [item["reference_time"] for item in frames]
        expected = [(BASE_TIME + timedelta(seconds=offset)).isoformat()
                    for offset in (0, 1, 3, 4)]
        assert times == expected
        decisions = store.decision_history(device.id, start=start, end=end, limit=100)
        assert len(decisions) == 20
        zero = next(item for item in decisions
                    if item["strategy_id"] == "zero_pcc")
        assert zero["proposed"]["gdes_w"] == 0
        assert zero["proposed"]["blo_w"] == -1000
        assert zero["proposed"]["bup_w"] == 1000
        assert zero["constraint"]["status"] == "accepted"
        assert zero["simulation"]["status"] == "accepted"
        assert zero["simulation"]["command_simulation_only"] is True
        assert zero["simulation"]["physical_transmission"] is False
        observe = next(item for item in decisions
                       if item["strategy_id"] == "observe_autonomous")
        assert observe["proposed"] is None
        assert observe["simulation"] is None
        phase = next(item for item in decisions
                     if item["strategy_id"] == "phase_aware_research")
        assert phase["validity_status"] == "analysis_only"
        assert phase["diagnostic"]["phase_analysis"]["phase_cancellation"] is not None
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        store.close()

    # Reproducible: a second replay yields identical normalized frames/decisions.
    config2 = make_config(tmp_path, [device], database_name="replay2.sqlite")
    summary2 = run_replay(
        production, config2.database, config2, [device], start=start, end=end,
        strategy_ids=strategy_ids)
    store1 = EmsResearchStore(config.database, readonly=True)
    store2 = EmsResearchStore(config2.database, readonly=True)
    try:
        def signature(store, device_id):
            rows = store.decision_history(device_id, start=start, end=end, limit=100)
            return [(item["decision_timestamp"], item["strategy_id"],
                     item["proposed"], item["adjusted"],
                     item["constraint_status"], item["diagnostic"])
                    for item in rows]
        assert signature(store1, device.id) == signature(store2, device.id)
    finally:
        store1.close()
        store2.close()

    # Empty historical range explicitly reports insufficient data, not zeros.
    empty_summary = run_replay(
        production, config.database, config, [device],
        start=(BASE_TIME + timedelta(days=2)).isoformat(),
        end=(BASE_TIME + timedelta(days=2, seconds=5)).isoformat(),
        strategy_ids=strategy_ids)
    assert empty_summary["status"] == "partial"
    assert empty_summary["frame_count"] == 0
    assert any("no_completed_cycles" in item for item in empty_summary["limitations"])
    store = EmsResearchStore(config.database, readonly=True)
    try:
        assert store.session(empty_summary["session_id"])["status"] == "partial"
    finally:
        store.close()
    with pytest.raises(ValueError, match="separate"):
        run_replay(production, production, config, [device], start=start, end=end)
    with pytest.raises(ValueError, match="Unknown|unknown|not in EMS|No enabled"):
        run_replay(production, config.database, config, [device], start=start, end=end,
                   strategy_ids={"unknown": ["zero_pcc"]})


def test_shadow_mode_consumes_persisted_cycles_without_acquisition_or_writes(tmp_path):
    production = tmp_path / "production.sqlite"
    device = synthetic_device("inverter_shadow", "Shadow synthetic")
    build_production_db(production, [device], offsets=(0, 1, 3, 4), start=BASE_TIME)
    before = hashlib.sha256(production.read_bytes()).hexdigest()
    config = make_config(tmp_path, [device], enabled=True,
                         database_name="shadow.sqlite")
    clock = {"now": 0.0}
    runner = ShadowRunner(
        config, [device], str(production),
        adapter=ProductionMeasurementAdapter(EvidenceQueries(production)))
    try:
        session_id = runner.start(started_at=BASE_TIME.isoformat())
        assert runner.status_payload()["shadow_only"] is True
        assert runner.status_payload()["physical_control"] is False
        assert runner.status_payload()["physical_write_capability"] is False
        first_time = (BASE_TIME + timedelta(seconds=5)).isoformat()
        result = runner.evaluate_device(
            device.id, now=first_time, clock=lambda: clock["now"])
        assert result["skipped"] is False
        assert result["session_id"] == session_id
        assert len(result["decisions"]) == 5
        assert result["metrics"]["pcc_total_w"] == -480
        assert result["computational_ms"] >= 0
        # Same cycle is not evaluated twice.
        duplicate = runner.evaluate_device(
            device.id, now=first_time, clock=lambda: clock["now"])
        assert duplicate["skipped"] is True
        assert duplicate["reason"] == "cycle_already_evaluated"
        # Add a newer acquisition cycle to the synthetic production fixture;
        # shadow still reads only persisted evidence and never acquires.
        store_fixture = Store(production)
        try:
            new_cycle, _blocks, _overrun = acquire_cycle(
                device, SyntheticBlockTransport(pcc_total=420), CATALOGUE,
                store_fixture)
            _shift_cycle(store_fixture, new_cycle,
                         BASE_TIME + timedelta(seconds=6))
        finally:
            store_fixture.close()
        after_fixture = hashlib.sha256(production.read_bytes()).hexdigest()
        # Decision interval is enforced in monotonic time.
        clock["now"] = 0.2
        skipped = runner.evaluate_device(
            device.id, now=(BASE_TIME + timedelta(seconds=7)).isoformat(),
            clock=lambda: clock["now"])
        assert skipped["skipped"] is True
        assert skipped["reason"] == "decision_interval_not_elapsed"
        clock["now"] = 2.0
        second = runner.evaluate_device(
            device.id, now=(BASE_TIME + timedelta(seconds=7)).isoformat(),
            clock=lambda: clock["now"])
        assert second["skipped"] is False
        assert second["frame_id"] != result["frame_id"]
        assert second["metrics"]["pcc_total_w"] == -420
        # Forcing a persisted cycle explicitly is possible for tests/operators.
        force = runner.evaluate_device(
            device.id, now=(BASE_TIME + timedelta(seconds=7)).isoformat(),
            clock=lambda: clock["now"], force=True)
        assert force["skipped"] is False
        assert runner.summary["frames"] == 3
        assert runner.summary["decisions"] == 15
        assert runner.summary["skipped_duplicate_cycle"] == 1
        assert runner.summary["skipped_interval"] == 1
        assert hashlib.sha256(production.read_bytes()).hexdigest() == after_fixture
        # An actively owned session is protected from retention even when it
        # is older than the configured retention window.
        assert runner.prune(now=BASE_TIME + timedelta(days=10)) == {
            "sessions_deleted": 0, "sessions_preserved": 1,
            "annotations_deleted": 0, "annotations_preserved": 0}
    finally:
        runner.close()
    # The changed production hash is only from the test fixture's new cycle;
    # shadow itself performed read-only SQLite queries.
    assert hashlib.sha256(production.read_bytes()).hexdigest() == after_fixture
    # The production database has no EMS tables or newly created research DB rows.
    prod_store = Store(production)
    try:
        assert prod_store.db.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'ems_%'").fetchall() == []
    finally:
        prod_store.close()
    # Closing finalizes the session; a fresh run persists a completed lifecycle.
    runner2 = ShadowRunner(
        config, [device], str(production),
        adapter=ProductionMeasurementAdapter(EvidenceQueries(production)))
    try:
        session_id = runner2.start(started_at=BASE_TIME.isoformat())
        runner2.evaluate_device(device.id, now=(BASE_TIME + timedelta(seconds=1)).isoformat())
    finally:
        runner2.close(status="completed")
    store = EmsResearchStore(config.database, readonly=True)
    try:
        session = store.session(session_id)
        assert session["status"] == "completed"
        assert session["kind"] == "shadow" and session["mode"] == "shadow"
        assert session["frame_count"] == 1 and session["decision_count"] == 5
        assert session["summary"]["shadow_only"] is True
        assert session["summary"]["physical_control"] is False
        assert session["summary"]["average_frame_computational_ms"] is not None
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        store.close()


def test_research_store_annotations_comparison_event_analysis_and_retention(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    build_production_db(production, [home, lab], offsets=(0, 1, 3, 4), start=BASE_TIME)
    config = make_config(tmp_path, [home, lab], database_name="research.sqlite")
    start = BASE_TIME.isoformat()
    end = (BASE_TIME + timedelta(seconds=120)).isoformat()
    summary = run_replay(
        production, config.database, config, [home, lab], start=start, end=end)
    assert summary["status"] == "completed"
    store = EmsResearchStore(config.database)
    try:
        # Annotations persist and event-window analysis reports limitations when
        # there are too few baseline/during frames for a robust latency.
        annotation_id = store.add_annotation(
            device_id=home.id, label="converter_on",
            start_at=(BASE_TIME + timedelta(seconds=2)).isoformat(),
            end_at=(BASE_TIME + timedelta(seconds=4)).isoformat(),
            notes="synthetic event")
        annotations = store.annotations(home.id)
        assert annotations[0]["annotation_id"] == annotation_id
        event = analyze_event_window(
            store, annotation_id, pre_seconds=60, post_seconds=60)
        assert event["research_only"] is True and event["physical_control"] is False
        assert event["frame_counts"]["baseline"] == 2
        assert event["frame_counts"]["during"] == 2
        assert event["frame_counts"]["after"] == 0
        assert "insufficient_post_event_frames" in event["limitations"]
        assert event["changes_during_minus_baseline"]["pcc_total_w"] is not None
        assert event["residual_phase_imbalance"]["phase_spread_mean_w"] is not None
        assert event["causality_claim"].startswith("none")

        report = comparison_report(store, home.id, lab.id,
                                   start=start, end=end, save=True)
        assert report["research_only"] is True
        assert report["physical_control"] is False
        assert report["overlap"]["overlapping"] is True
        for metric in ("pcc_total_w", "pcc_l1_active_power_w",
                       "pcc_opposing_power_w", "phase_cancellation",
                       "battery_power_w", "battery_charge_power_w",
                       "battery_discharge_power_w", "pv_power_w",
                       "dc_bus_voltage_v", "battery_soc_pct"):
            assert metric in report["metrics"]
            assert report["metrics"][metric]["comparison_status"] in (
                "compared_descriptive_only_not_causal",
                "not_comparable_missing_measurement",
                "not_comparable_no_overlapping_frames")
        assert report["metrics"]["pcc_total_w"]["comparison_status"] == (
            "compared_descriptive_only_not_causal")
        assert report["devices"][home.id]["summary"]["frame_count"] == 4
        assert report["devices"][home.id]["hypothetical_targets"]["zero_pcc"][
            "decision_count"] == 4
        assert len(store.comparisons()) == 1

        # Comparison with a device having no frames is explicitly not comparable.
        missing = comparison_report(store, home.id, "no_such_device",
                                    start=start, end=end)
        assert "no_ems_frames_for_no_such_device" in missing["limitations"]
        assert missing["metrics"]["pcc_total_w"]["comparison_status"] == (
            "not_comparable_no_overlapping_frames")

        points = history_points(store, home.id, start=start, end=end, limit=50)
        assert points["point_count"] == 4
        assert all("metrics" in point and "decisions" in point for point in points["points"])
        assert points["points"][0]["metrics"]["pcc_total_w"] is not None
        assert any(decision["strategy_id"] == "zero_pcc"
                   for decision in points["points"][0]["decisions"])

        # Retention pruning preserves annotations and overlapping annotated
        # experiment evidence; a non-annotated old session is still pruned.
        counts_before = store.counts()
        pruned = store.prune_expired(24, now=datetime.now(timezone.utc) + timedelta(days=10))
        assert pruned["sessions_deleted"] == 0
        assert pruned["sessions_preserved"] == 1
        assert pruned["annotations_deleted"] == 0
        assert pruned["annotations_preserved"] == 1
        assert store.counts()["ems_sessions"] == counts_before["ems_sessions"]
        # A separate old session with no annotation window is ordinary prunable
        # research data.
        extra_session = store.begin_session(
            kind="replay", mode="offline_replay",
            devices=[{"device_id": home.id, "device_name": home.name}],
            config={}, source_label="synthetic",
            started_at="2025-01-01T00:00:00+00:00")
        store.finish_session(extra_session, ended_at="2025-01-01T00:01:00+00:00")
        pruned2 = store.prune_expired(24, now=datetime.now(timezone.utc) + timedelta(days=10))
        assert pruned2["sessions_deleted"] == 1
        assert pruned2["sessions_preserved"] == 1
        assert pruned2["annotations_deleted"] == 0
        assert len(store.annotations(home.id)) == 1
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        store.close()


def test_runtime_ems_retention_prunes_expired_preserves_annotations_and_active(
        tmp_path):
    production = tmp_path / "production.sqlite"
    device = synthetic_device("inverter_retention", "Retention synthetic")
    build_production_db(production, [device], offsets=(0,), start=BASE_TIME)
    config = make_config(tmp_path, [device], database_name="runtime-retention.sqlite")
    settings = Settings(str(production), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (device,))
    app = create_app(settings, {device.id: CATALOGUE}, str(production),
                     start_workers=False, ems_config=config)
    runtime = app[RUNTIME]
    now = datetime.now(timezone.utc)
    store = EmsResearchStore(config.database)
    try:
        expired = store.begin_session(
            kind="replay", mode="offline_replay",
            devices=[{"device_id": device.id}], config={},
            source_label="old", started_at=(now - timedelta(hours=30)).isoformat())
        store.finish_session(expired, status="completed",
                             ended_at=(now - timedelta(hours=29)).isoformat())
        pinned = store.begin_session(
            kind="replay", mode="offline_replay",
            devices=[{"device_id": device.id}], config={},
            source_label="pinned", started_at=(now - timedelta(hours=48)).isoformat())
        store.finish_session(pinned, status="completed",
                             ended_at=(now - timedelta(hours=47)).isoformat())
        store.add_annotation(
            device_id=device.id, label="keep_pinned",
            start_at=(now - timedelta(hours=50)).isoformat(),
            end_at=(now - timedelta(hours=49)).isoformat(), session_id=pinned)
        active = store.begin_session(
            kind="shadow", mode="shadow",
            devices=[{"device_id": device.id}], config={},
            source_label="active", started_at=(now - timedelta(hours=36)).isoformat(),
            claim_ownership=True)
    finally:
        store.close()
    result = runtime.prune_ems_store(now=now)
    assert result["sessions_deleted"] == 1
    assert result["sessions_preserved"] == 2
    assert result["annotations_preserved"] == 1
    after = EmsResearchStore(config.database, readonly=True)
    try:
        assert after.session(expired) is None
        assert after.session(pinned) is not None
        assert after.session(active)["status"] == "in_progress"
        assert after.annotations(device.id)[0]["label"] == "keep_pinned"
    finally:
        after.close()
        cleanup = EmsResearchStore(config.database)
        try:
            cleanup.finish_session(active, status="completed")
        finally:
            cleanup.close()


def test_api_readonly_status_latest_history_comparison_annotations_events(tmp_path):
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    lab = synthetic_device("inverter_lab", "Labor synthetic")
    build_production_db(production, [home, lab], offsets=(0, 1, 3, 4), start=BASE_TIME)
    config = make_config(tmp_path, [home, lab], database_name="api-ems.sqlite")
    start = BASE_TIME.isoformat()
    end = (BASE_TIME + timedelta(seconds=120)).isoformat()
    summary = run_replay(
        production, config.database, config, [home, lab], start=start, end=end)
    store = EmsResearchStore(config.database)
    annotation_id = store.add_annotation(
        device_id=home.id, label="converter_on",
        start_at=(BASE_TIME + timedelta(seconds=2)).isoformat(),
        end_at=(BASE_TIME + timedelta(seconds=4)).isoformat())
    store.close()

    settings = Settings(str(production), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (home, lab))
    app = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                     str(production), start_workers=False, ems_config=config)

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            status = await (await client.get("/api/v1/ems/status")).json()
            assert status["enabled"] is True
            assert status["mode"] == "shadow"
            assert status["shadow_only"] is True
            assert status["physical_control"] is False
            assert status["physical_write_capability"] is False
            assert status["control_authority"] == "none"
            assert status["database_available"] is True
            assert status["database_counts"]["ems_sessions"] >= 1
            assert set(status["active_devices"]) == {home.id, lab.id}
            assert status["runner_running"] is False
            assert status["limits"]["max_charge_w"] == 1000

            latest = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/latest")).json()
            assert latest["enabled"] is True
            assert latest["shadow_only"] is True
            assert latest["physical_control"] is False
            assert latest["device_id"] == home.id
            assert latest["frame"] is not None
            assert latest["metrics"]["pcc_total_w"] is not None
            assert latest["metrics"]["phase_cancellation"] is not None
            assert latest["decisions"]
            zero = next(item for item in latest["decisions"]
                        if item["strategy_id"] == "zero_pcc")
            assert zero["proposed"]["gdes_w"] == 0
            assert zero["simulation"]["command_simulation_only"] is True
            assert zero["simulation"]["physical_transmission"] is False
            assert "input_measurements" in zero
            assert "limitations" in zero

            history = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end, "limit": 100})).json()
            assert history["point_count"] == 4
            assert history["shadow_only"] is True and history["physical_control"] is False
            assert all(point["timestamp"] for point in history["points"])
            assert all("decisions" in point for point in history["points"])

            comparisons = await (await client.get("/api/v1/ems/comparison",
                params={"device_a": home.id, "device_b": lab.id,
                        "start": start, "end": end})).json()
            assert comparisons["overlap"]["overlapping"] is True
            assert comparisons["metrics"]["pcc_total_w"]["comparison_status"] == (
                "compared_descriptive_only_not_causal")
            annotations = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/annotations")).json()
            assert annotations["annotations"][0]["label"] == "converter_on"
            analysis = await (await client.get(
                f"/api/v1/ems/events/{annotation_id}/analysis")).json()
            assert analysis["annotation"]["label"] == "converter_on"
            assert analysis["physical_control"] is False

            assert "recording" not in status
            assert "startup_recording_mode" not in status
            # Removed EMS research recording endpoints are not registered.
            for path in ("/api/v1/ems/recording",
                         "/api/v1/ems/recording/sessions"):
                assert (await client.get(path)).status == 404, path
            for path in ("/api/v1/ems/recording/start",
                         "/api/v1/ems/recording/stop"):
                assert (await client.post(path, json={})).status == 404, path
            # Read-only API: no POST/PUT routes exist; invalid inputs rejected.
            assert (await client.post("/api/v1/ems/status")).status == 405
            assert (await client.put(f"/api/v1/ems/devices/{home.id}/latest")).status == 405
            assert (await client.get("/api/v1/ems/devices/unknown/latest")).status == 404
            assert (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": "bad", "end": end})).status == 400
            assert (await client.get("/api/v1/ems/comparison",
                params={"device_a": home.id, "device_b": "unknown"})).status == 404
            assert (await client.get("/api/v1/ems/events/999/analysis")).status == 404
        finally:
            await client.close()

    asyncio.run(scenario())

    # Disabled-by-default app: no EMS DB is created and workspace is inactive.
    disabled_db = tmp_path / "should-not-exist-ems.sqlite"
    disabled_config = replace(config, enabled=False, database=str(disabled_db))
    app2 = create_app(settings, {home.id: CATALOGUE, lab.id: CATALOGUE},
                      str(production), start_workers=False,
                      ems_config=disabled_config)

    async def disabled_scenario():
        client = TestClient(TestServer(app2))
        await client.start_server()
        try:
            status = await (await client.get("/api/v1/ems/status")).json()
            assert status["enabled"] is False
            assert status["mode"] == "disabled"
            assert status["physical_control"] is False
            latest = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/latest")).json()
            assert latest["enabled"] is False
            assert latest["decisions"] == []
            assert latest["frame"] is None
            history = await (await client.get(
                f"/api/v1/ems/devices/{home.id}/history",
                params={"start": start, "end": end})).json()
            assert history["points"] == []
        finally:
            await client.close()

    asyncio.run(disabled_scenario())
    assert not disabled_db.exists()


def test_ems_package_has_no_physical_transport_write_or_acquisition_imports():
    ems_dir = ROOT / "src/ari_sofar/ems"
    forbidden_imports = (
        "ari_sofar.transport", "ari_sofar.acquisition", "ari_sofar.gateway",
        "socket", "pyserial", "serial", "pymodbus", "http.client",
        "urllib.request", "subprocess",
    )
    forbidden_calls = {
        "read_holding_registers", "write_holding_register",
        "write_multiple_registers", "write_registers", "write_coil", "send",
    }
    checked = 0
    for path in sorted(ems_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(alias.name == item or alias.name.startswith(item + ".")
                                   for item in forbidden_imports), (path, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not any(module == item or module.startswith(item + ".")
                               for item in forbidden_imports), (path, module)
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute):
                    assert func.attr not in forbidden_calls, (path, func.attr)
                    assert not func.attr.startswith("write_holding"), (path, func.attr)
                elif isinstance(func, ast.Name):
                    assert func.id not in forbidden_calls, (path, func.id)
        text = path.read_text(encoding="utf-8")
        assert "write_holding_register" not in text, path
        assert "write_multiple_registers" not in text, path
        assert "_serialized_channel" not in text, path
        checked += 1
    assert checked >= 8

    # Runtime objects expose no write/control method and require no transport.
    simulator = __import__("ari_sofar.ems.simulator", fromlist=["SimulatedPassiveController"]).SimulatedPassiveController()
    runner = ShadowRunner.__dict__
    for name in ("write", "write_registers", "send_command", "transport"):
        assert name not in runner
    assert not hasattr(simulator, "write_register")
    assert not hasattr(simulator, "write_registers")
    assert not hasattr(simulator, "send")


def test_cli_offline_ems_replay_status_and_annotation(tmp_path, capsys):
    from ari_sofar import cli
    production = tmp_path / "production.sqlite"
    device = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [device], offsets=(0, 1, 3, 4), start=BASE_TIME)
    ems_database = tmp_path / "cli-ems.sqlite"
    ems_config = tmp_path / "config.ems.toml"
    ems_config.write_text(f'''
[ems]
enabled = false
mode = "shadow"
decision_interval_s = 1.0
database = "{ems_database}"
retention_hours = 24
[ems.limits]
max_charge_w = 1000
max_discharge_w = 1000
max_grid_import_w = 2000
max_grid_export_w = 2000
[ems.strategies.zero_pcc]
target_w = 0
[ems.strategies.phase_aware_research]
noise_threshold_w = 10
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous", "zero_pcc", "phase_aware_research"]
''', encoding="utf-8")
    production_config = tmp_path / "config.toml"
    production_config.write_text(f'''
database = "{production}"
catalogue = "registers/sofar_hyd_g3.toml"
retention_hours = 24
[[devices]]
id = "inverter_home"
name = "ARI synthetic"
transport = "solarman_v5"
address = "192.0.2.55"
port = 8899
logger_serial = 123
slave_id = 1
enabled = true
catalogue = "sofar_hyd_g3"
''', encoding="utf-8")
    code = cli.main(["--config", str(production_config), "ems", "replay",
                     "--ems-config", str(ems_config),
                     "--start", BASE_TIME.isoformat(),
                     "--end", (BASE_TIME + timedelta(seconds=10)).isoformat()])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["kind"] == "replay"
    assert summary["devices"]["inverter_home"]["frame_count"] == 4
    assert summary["devices"]["inverter_home"]["decision_count"] == 12
    assert summary["devices"]["inverter_home"]["simulation_count"] == 4
    code = cli.main(["--config", str(production_config), "ems", "status",
                     "--ems-config", str(ems_config)])
    assert code == 0
    status = json.loads(capsys.readouterr().out)
    assert status["database_available"] is True
    assert status["physical_control"] is False
    assert status["counts"]["ems_sessions"] == 1
    code = cli.main(["--config", str(production_config), "ems", "annotate",
                     "--ems-config", str(ems_config),
                     "--device", "inverter_home", "--label", "converter_on",
                     "--start", (BASE_TIME + timedelta(seconds=2)).isoformat(),
                     "--end", (BASE_TIME + timedelta(seconds=4)).isoformat()])
    assert code == 0
    annotation = json.loads(capsys.readouterr().out)
    assert annotation["annotation_id"] == 1
    assert annotation["physical_control"] is False


def test_runtime_publish_schedules_shadow_evaluation_without_extra_transport(tmp_path):
    production = tmp_path / "production.sqlite"
    device = synthetic_device("inverter_shadow", "Shadow synthetic")
    build_production_db(production, [device], offsets=(0,), start=BASE_TIME)
    settings = Settings(str(production), str(ROOT / "registers/sofar_hyd_g3.toml"),
                        (device,))
    from ari_sofar.web.application import MonitorRuntime
    def forbidden_transport(_device):
        raise AssertionError("EMS publish path must not construct a transport")

    runtime = MonitorRuntime(settings, {device.id: CATALOGUE}, str(production),
                             transport_factory=forbidden_transport)
    calls = []

    class RecordingRunner:
        def evaluate_device(self, device_id):
            calls.append(device_id)
            return {"device_id": device_id, "skipped": False}

    runtime.ems_runner = RecordingRunner()

    async def scenario():
        runtime.loop = asyncio.get_running_loop()
        runtime.publish(device.id, "synthetic-cycle-1")
        for _ in range(20):
            if calls:
                break
            await asyncio.sleep(0.01)
        await asyncio.gather(*tuple(runtime.ems_tasks), return_exceptions=True)
        runtime.ems_runner = None
        await runtime.close()

    asyncio.run(scenario())
    assert calls == [device.id]
    # No acquisition worker/transport was started by the EMS notification path.
    assert runtime.transport_factory is not None
    assert not (tmp_path / "unexpected-ems.sqlite").exists()


def test_adapter_maps_persisted_diagnostic_evidence_and_research_json_compresses(tmp_path):
    from ari_sofar.measurements import BlockResult
    production = tmp_path / "production.sqlite"
    device = synthetic_device("inverter_diag", "Diagnostic synthetic")
    build_production_db(production, [device], offsets=(0,), start=BASE_TIME)
    store = Store(production)
    try:
        at = BASE_TIME + timedelta(seconds=1)
        limits_snapshot = "diag-limits"
        store.begin_auxiliary(
            limits_snapshot, device.id, "diagnostics_battery_limits",
            at.isoformat(), "candidate6", "0.5.0-candidate6", "test-decoder",
            status="completed")
        block_id = store.add_auxiliary_block(
            limits_snapshot, "battery_current_limits",
            BlockResult("battery_current_limits", 0x0644, 2, at, at, 1,
                        (266, 1333), "success"))
        store.add_auxiliary_value(block_id, {
            "fields": {
                "battery_charge_current_limit": {
                    "value": 2.66, "unit": "A", "raw_words": [266]},
                "battery_discharge_current_limit": {
                    "value": 13.33, "unit": "A", "raw_words": [1333]},
            }}, "mixed", "extended_diagnostics/battery_limits", "documented_unverified",
            "synthetic", "test-decoder")
        store.finish_auxiliary(limits_snapshot, at.isoformat(), status="completed")
        fault_snapshot = "diag-faults"
        store.begin_auxiliary(
            fault_snapshot, device.id, "diagnostics_fault_status",
            at.isoformat(), "candidate6", "0.5.0-candidate6", "test-decoder",
            status="completed")
        for parameter_id, address in (("fault_words_1_18_0405", 0x0405),
                                      ("fault_words_19_30", 0x0432)):
            block_id = store.add_auxiliary_block(
                fault_snapshot, parameter_id,
                BlockResult(parameter_id, address, 12, at, at, 1,
                            tuple([0] * 12), "success"))
            store.add_auxiliary_value(block_id, {
                "faults": {"active": [], "unknown_active": []}},
                "diagnostic_block", "extended_diagnostics/fault",
                "documented_unverified", "synthetic", "test-decoder")
        store.finish_auxiliary(fault_snapshot, at.isoformat(), status="completed")
    finally:
        store.close()
    adapter = ProductionMeasurementAdapter(EvidenceQueries(production))
    frame = adapter.frame_for_device(
        device, now=(BASE_TIME + timedelta(seconds=2)).isoformat(),
        validation_options={"max_age_s": 5.0})
    assert frame.usable_value("battery_charge_limit_a") == pytest.approx(2.66)
    assert frame.usable_value("battery_discharge_limit_a") == pytest.approx(13.33)
    assert frame.measurements["fault_indicators"].quality == "valid"
    assert frame.measurements["fault_indicators"].value["active"] == []
    assert frame.measurements["fault_indicators"].value["unknown_active"] == []

    # Compressed research JSON round-trips transparently and keeps old plain
    # JSON readable; DB physical rows are much smaller than uncompressed frames.
    ems_db = tmp_path / "compressed.sqlite"
    research = EmsResearchStore(ems_db)
    session_id = research.begin_session(
        kind="replay", mode="offline_replay",
        devices=[{"device_id": device.id, "device_name": device.name}],
        config={"test": "compression"}, source_label="synthetic")
    frame_id = research.add_frame(session_id, frame)
    research.finish_session(session_id)
    raw_frame = research.db.execute(
        "SELECT frame_json FROM ems_frames WHERE frame_id=?", (frame_id,)).fetchone()[0]
    assert raw_frame.startswith("z85:")
    assert len(raw_frame) < len(json.dumps(frame.to_dict()))
    research.close()
    reopened = EmsResearchStore(ems_db, readonly=True)
    try:
        stored = reopened.frames(device.id)[0]["frame"]
        assert stored["device_id"] == device.id
        assert stored["measurements"]["battery_charge_limit_a"]["value"] == pytest.approx(2.66)
    finally:
        reopened.close()


def test_latest_decisions_avoids_correlated_subquery_slowdown(tmp_path):
    from ari_sofar.ems.store import _json
    import time
    store = EmsResearchStore(tmp_path / "latency.sqlite")
    try:
        session_id = store.begin_session(
            kind="replay", mode="offline_replay",
            devices=[{"device_id": "inverter_home", "device_name": "Home"}],
            config={}, source_label="synthetic")
        frame = SyntheticMeasurementAdapter({
            "pcc_active_power_total_w": {
                "value": 0, "unit": "W", "quality": "valid",
                "observed_at": BASE_TIME.isoformat()},
            "inverter_home": {},
        }).frame_for_device(synthetic_device(), now=BASE_TIME.isoformat())
        frame_id = store.add_frame(session_id, frame)
        rows = []
        for index in range(1, 501):
            rows.append((
                session_id, frame_id, "inverter_home", "zero_pcc", "1.0.0",
                BASE_TIME.isoformat(), "valid", "accepted", "within",
                "reason", "objective", _json({"gdes_w": 0, "blo_w": 0, "bup_w": 0}),
                _json({"gdes_w": 0, "blo_w": 0, "bup_w": 0}),
                _json({"gdes_w": 0, "blo_w": 0, "bup_w": 0}),
                _json({"status": "accepted"}), _json([]), _json([]), _json({}),
                0.1))
        store.db.executemany(
            """INSERT INTO ems_decisions(
               session_id,frame_id,device_id,strategy_id,strategy_version,
               decision_timestamp,validity_status,constraint_status,
               constraint_feasibility,reason,objective,proposed_json,
               adjusted_json,effective_target_json,constraint_json,
               limitations_json,inputs_json,diagnostic_json,computational_ms)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
        store.db.commit()
        started = time.perf_counter()
        latest = store.latest_decisions("inverter_home")
        elapsed = time.perf_counter() - started
        assert len(latest) == 1
        assert latest[0]["decision_id"] == latest[0]["decision_id"]
        assert elapsed < 1.0, f"latest_decisions too slow: {elapsed:.3f}s"
    finally:
        store.close()
