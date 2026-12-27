"""Phase 8.7B focused physical-measurement and energy-integrity regressions.

All fixtures are synthetic in-memory/temp-directory fixtures. No serial port,
gateway, inverter, production database/config or service is touched.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
from ari_sofar.local_acquisition.recorder import LocalAcquisitionRecorder

from test_phase8_2b_energy import _snapshot
from test_shared_acquisition import FakeClock, FakeReadTransport, _owner

BASE = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def _owner_with_bms_cadence(tmp_path, *, interval_s: float = 5.0):
    clock = FakeClock(base=BASE)
    transport = FakeReadTransport()
    owner, _ = _owner(
        tmp_path, transport, clock,
        poll_interval_s=1.0,
        passive_fault_bms_interval_s=interval_s)
    return owner, transport, clock


def test_cached_snapshot_republication_does_not_inflate_bms_samples(
        tmp_path):
    owner, _transport, clock = _owner_with_bms_cadence(tmp_path)
    try:
        owner.run_cycle()  # t=0 captures BMS and all essential blocks.
        for _ in range(60):
            clock.advance(1.0)
            owner.run_cycle()  # t=1..60; BMS actually read every 5 s.
        owner.runtime.flush(timeout=3.0)

        # Minute 0 contains exactly twelve distinct BMS captures (t=0..55),
        # even though all 60 one-second snapshots republished cached BMS words.
        history = owner.history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=59, microseconds=999999)).isoformat(),
            channels=["bms_soc", "bms_realtime_capacity"], limit=200)
        by_name = {}
        for sample in history["samples"]:
            by_name.setdefault(sample["name"], []).append(sample)
        for name in ("bms_soc", "bms_realtime_capacity"):
            rows = by_name[name]
            assert len(rows) == 12
            assert len({row["response_received_at"] for row in rows}) == 12
            # Genuine repeated measurements with identical values are preserved.
            assert len({row["value"] for row in rows}) == 1
            assert all(row["recorded_at"] == row["response_received_at"]
                       for row in rows)

        summary = owner.runtime.store.db.execute(
            """SELECT sample_count, covered_seconds, gap_count, quality,
                      first_seen_at, last_seen_at, value, min_value, max_value
               FROM summary_rows WHERE resolution='minute'
                 AND bucket_start=? AND channel='bms_soc'""",
            (BASE.isoformat(),)).fetchone()
        assert summary is not None
        assert summary["sample_count"] == 12
        assert summary["covered_seconds"] == pytest.approx(60.0)
        assert summary["gap_count"] == 0
        assert summary["quality"] == "complete"
        assert summary["first_seen_at"] == BASE.isoformat()
        assert summary["last_seen_at"] == (
            BASE + timedelta(seconds=55)).isoformat()
        assert summary["value"] == pytest.approx(70.0)
        assert summary["min_value"] == pytest.approx(70.0)
        assert summary["max_value"] == pytest.approx(70.0)
    finally:
        owner.close()


def _capture_snapshot(*, sequence: int, generated: datetime,
                      captured_at: datetime, observed_sequence: int,
                      power_w: float) -> dict:
    snapshot = _snapshot(sequence, generated, battery_power=power_w)
    battery = snapshot["blocks"]["battery"]
    battery["request_started_at"] = captured_at.isoformat()
    battery["response_received_at"] = captured_at.isoformat()
    battery["observed_sequence"] = observed_sequence
    # Also make every non-battery essential block a cached observation from the
    # first capture in cached-only snapshots; callers override as needed.
    return snapshot


def test_non_pcu_energy_uses_actual_capture_time_and_deduplicates_cached(
        tmp_path):
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = BASE
    # First real battery capture at t0=0 (250 W), published by snapshot at t+1.
    integrator.ingest(
        _capture_snapshot(
            sequence=1, generated=t0 + timedelta(seconds=1),
            captured_at=t0, observed_sequence=1, power_w=250.0),
        [], t0 + timedelta(seconds=1))
    # Four cached snapshot republications at t+2..t+5 carry the same original
    # battery observation/timestamp, not new measurements.
    cached = _capture_snapshot(
        sequence=1, generated=t0 + timedelta(seconds=1),
        captured_at=t0, observed_sequence=1, power_w=250.0)
    for offset in (2, 3, 4, 5):
        cached = _capture_snapshot(
            sequence=offset, generated=t0 + timedelta(seconds=offset),
            captured_at=t0, observed_sequence=1, power_w=250.0)
        integrator.ingest(cached, [], t0 + timedelta(seconds=offset))
    # Second real capture at t+5 (0 W), published late at snapshot t+8.
    integrator.ingest(
        _capture_snapshot(
            sequence=10, generated=t0 + timedelta(seconds=8),
            captured_at=t0 + timedelta(seconds=5),
            observed_sequence=10, power_w=0.0),
        [], t0 + timedelta(seconds=8))
    # One more cached snapshot after the second capture.
    integrator.ingest(
        _capture_snapshot(
            sequence=11, generated=t0 + timedelta(seconds=9),
            captured_at=t0 + timedelta(seconds=5),
            observed_sequence=10, power_w=0.0),
        [], t0 + timedelta(seconds=9))

    # Linear 250 -> 0 W over the actual 5 s capture interval:
    # 0.5 * 250 W * 5 s / 3600 = 0.173611111... Wh.
    expected = 0.5 * 250.0 * 5.0 / 3600.0
    assert expected == pytest.approx(0.1736111111111111, abs=1e-15)
    assert integrator.counters[
        "integrated_battery_charge_wh"]["value_wh"] == pytest.approx(
            expected, abs=1e-12)
    assert integrator.counters[
        "integrated_battery_discharge_wh"]["value_wh"] == 0.0
    assert integrator.counters[
        "integrated_battery_net_wh"]["value_wh"] == pytest.approx(
            expected, abs=1e-12)
    rows = {row["channel"]: row for row in integrator.flush()}
    charge = rows["integrated_battery_charge_wh"]
    assert charge["delta_wh"] == pytest.approx(expected, abs=1e-12)
    assert charge["covered_seconds"] == pytest.approx(5.0)
    assert charge["sample_count"] == 2
    assert charge["first_seen_at"] == t0.isoformat()
    assert charge["last_seen_at"] == (
        t0 + timedelta(seconds=5)).isoformat()
    assert charge["delta_start_at"] == t0.isoformat()
    assert charge["delta_end_at"] == (
        t0 + timedelta(seconds=5)).isoformat()


def test_recorder_deduplicates_cached_blocks_and_uses_capture_time(
        tmp_path):
    clock = FakeClock(base=BASE)
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        clock=clock.monotonic, wall_clock=clock.wall)
    bms_raw = [70, 4000, 0, 25, 70, 99, 0, 0]

    def with_bms(snapshot, *, sequence, captured_at):
        snapshot["blocks"]["bms_realtime"] = {
            "name": "bms_realtime", "address": 0x900E, "count": 8,
            "outcome": "success", "fresh": True,
            "raw_words": list(bms_raw),
            "request_started_at": captured_at.isoformat(),
            "response_received_at": captured_at.isoformat(),
            "observed_sequence": sequence,
        }
        return snapshot

    try:
        first = with_bms(
            _capture_snapshot(
                sequence=1, generated=BASE, captured_at=BASE,
                observed_sequence=1, power_w=250.0),
            sequence=1, captured_at=BASE)
        recorder.record_snapshot(first)
        for offset in (2, 3, 4, 5):
            recorder.record_snapshot(with_bms(
                _capture_snapshot(
                    sequence=offset,
                    generated=BASE + timedelta(seconds=offset),
                    captured_at=BASE, observed_sequence=1, power_w=250.0),
                sequence=1, captured_at=BASE))
        second_capture = BASE + timedelta(seconds=5)
        recorder.record_snapshot(with_bms(
            _capture_snapshot(
                sequence=10, generated=BASE + timedelta(seconds=7),
                captured_at=second_capture, observed_sequence=10,
                power_w=0.0),
            sequence=10, captured_at=second_capture))

        history = recorder.query_history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=20)).isoformat(),
            channels=["battery1_power", "bms_soc"], limit=100)
        by_name = {}
        for sample in history["samples"]:
            by_name.setdefault(sample["name"], []).append(sample)
        assert [row["value"] for row in by_name["battery1_power"]] == [
            250.0, 0.0]
        assert [row["recorded_at"] for row in by_name["battery1_power"]] == [
            BASE.isoformat(), second_capture.isoformat()]
        assert [row["value"] for row in by_name["bms_soc"]] == [70.0, 70.0]
        assert [row["recorded_at"] for row in by_name["bms_soc"]] == [
            BASE.isoformat(), second_capture.isoformat()]

        expected = 0.5 * 250.0 * 5.0 / 3600.0
        row = recorder.db.execute(
            """SELECT value_wh,last_sample_at FROM recording_energy_state
               WHERE device_id='inverter_home'
                 AND name='integrated_battery_charge_wh'""").fetchone()
        assert row["value_wh"] == pytest.approx(expected, abs=1e-12)
        assert row["last_sample_at"] == second_capture.isoformat()
    finally:
        recorder.close()


def test_capture_time_history_pagination_uses_composite_cursor(tmp_path):
    clock = FakeClock(base=BASE)
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    owner, _ = _owner(owner_dir, FakeReadTransport(), clock)
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3", device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0",
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        snapshot = _snapshot(
            1, BASE + timedelta(seconds=1), battery_power=100.0)
        # Decode order is battery, ac, pv, ... while physical reads complete in
        # a different order; capture timestamps therefore do not match
        # measurement_id order inside this one snapshot.
        capture_offsets = {
            "battery": 0.8, "ac": 0.1, "pv": 0.2,
            "load_total": 0.3, "load_l1": 0.4,
            "load_l2": 0.5, "load_l3": 0.6,
        }
        for block_name, offset in capture_offsets.items():
            block = snapshot["blocks"][block_name]
            captured = BASE + timedelta(seconds=offset)
            block["request_started_at"] = (
                captured - timedelta(seconds=0.05)).isoformat()
            block["response_received_at"] = captured.isoformat()
            block["observed_sequence"] = 1

        owner.runtime.ingest(snapshot)
        expected = owner.runtime.ring.query(
            start=BASE, end=BASE + timedelta(seconds=2),
            channels=None, limit=5000, after=None, include_raw=False)
        assert len(expected["samples"]) > 20
        collected = []
        cursor = None
        for _ in range(100):
            page = owner.history(
                start=BASE.isoformat(),
                end=(BASE + timedelta(seconds=2)).isoformat(),
                limit=7, after=cursor)
            collected.extend(page["samples"])
            if not page["has_more"]:
                break
            assert page["next_after"] is not None
            assert page["next_after"] != cursor
            cursor = page["next_after"]
        else:
            pytest.fail("ring history pagination did not terminate")
        assert [item["measurement_id"] for item in collected] == [
            item["measurement_id"] for item in expected["samples"]]
        assert len(collected) == len({item["measurement_id"]
                                      for item in collected})

        recorder.record_snapshot(snapshot)
        recorded = recorder.query_history(
            start=BASE.isoformat(),
            end=(BASE + timedelta(seconds=2)).isoformat(),
            limit=5000)
        assert len(recorded["samples"]) > 20
        recorded_page_ids = []
        cursor = None
        for _ in range(100):
            page = recorder.query_history(
                start=BASE.isoformat(),
                end=(BASE + timedelta(seconds=2)).isoformat(),
                limit=7, after=cursor)
            recorded_page_ids.extend(
                item["measurement_id"] for item in page["samples"])
            if not page["has_more"]:
                break
            assert page["next_after"] is not None
            assert page["next_after"] != cursor
            cursor = page["next_after"]
        else:
            pytest.fail("recorder history pagination did not terminate")
        assert recorded_page_ids == [
            item["measurement_id"] for item in recorded["samples"]]
        assert len(recorded_page_ids) == len(set(recorded_page_ids))
    finally:
        recorder.close()
        owner.close()


def test_genuine_repeated_identical_power_capture_is_not_deduplicated():
    integrator = EnergyIntegrator(device_id="inverter_home")
    t0 = BASE
    # Two genuine captures with identical 250 W raw words and values, but new
    # observed sequence/timestamp, separated by a cached republication.
    integrator.ingest(
        _capture_snapshot(
            sequence=1, generated=t0, captured_at=t0,
            observed_sequence=1, power_w=250.0),
        [], t0)
    integrator.ingest(
        _capture_snapshot(
            sequence=2, generated=t0 + timedelta(seconds=2),
            captured_at=t0, observed_sequence=1, power_w=250.0),
        [], t0 + timedelta(seconds=2))  # cached; must not add/observe
    integrator.ingest(
        _capture_snapshot(
            sequence=3, generated=t0 + timedelta(seconds=7),
            captured_at=t0 + timedelta(seconds=5),
            observed_sequence=3, power_w=250.0),
        [], t0 + timedelta(seconds=7))
    integrator.ingest(
        _capture_snapshot(
            sequence=4, generated=t0 + timedelta(seconds=8),
            captured_at=t0 + timedelta(seconds=5),
            observed_sequence=3, power_w=250.0),
        [], t0 + timedelta(seconds=8))  # cached

    expected = 250.0 * 5.0 / 3600.0
    assert integrator.counters[
        "integrated_battery_charge_wh"]["value_wh"] == pytest.approx(
            expected, abs=1e-12)
    rows = {row["channel"]: row for row in integrator.flush()}
    charge = rows["integrated_battery_charge_wh"]
    assert charge["delta_wh"] == pytest.approx(expected, abs=1e-12)
    assert charge["covered_seconds"] == pytest.approx(5.0)
    assert charge["sample_count"] == 2
