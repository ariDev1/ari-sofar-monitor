"""Phase 8.7G AUD-25 cadence-aware non-counter coverage regressions.

Synthetic in-memory/temporary fixtures only. No production config/database,
service, serial port, gateway, inverter, physical command or /mnt access.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ari_sofar.local_acquisition.ram_first import EnergyIntegrator
from test_phase8_2b_energy import _snapshot
from test_shared_acquisition import _owner

BASE = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
BMS_RAW = [70, 4000, 0, 25, 70, 99, 0, 0]


def _with_bms(snapshot: dict, capture_at: datetime, sequence: int) -> dict:
    snapshot["blocks"]["bms_realtime"] = {
        "name": "bms_realtime", "address": 0x900E, "count": 8,
        "outcome": "success", "fresh": True,
        "raw_words": list(BMS_RAW),
        "request_started_at": capture_at.isoformat(),
        "response_received_at": capture_at.isoformat(),
        "observed_sequence": sequence,
    }
    return snapshot


def _bms_sample(capture_at: datetime) -> list[dict]:
    return [{
        "name": "bms_soc", "value": 70.0,
        "outcome": "success", "fresh": True,
        "quality": "fresh_success",
        "response_received_at": capture_at.isoformat(),
    }]


def _ingest_bms_captures(captures: list[datetime], *,
                         latency_s: float = 0.7) -> tuple[EnergyIntegrator,
                                                          list[dict]]:
    integrator = EnergyIntegrator(device_id="inverter_home")
    completed: list[dict] = []
    for sequence, capture_at in enumerate(captures, start=1):
        generated = capture_at + timedelta(seconds=latency_s)
        snapshot = _with_bms(
            _snapshot(sequence, generated, battery_power=100.0),
            capture_at, sequence)
        rows, _ = integrator.ingest(
            snapshot, _bms_sample(capture_at), generated)
        completed.extend(rows)
    completed.extend(integrator.flush())
    return integrator, completed


def _row(rows: list[dict], bucket_start: datetime) -> dict:
    matches = [row for row in rows
               if row["channel"] == "bms_soc" and
               row["bucket_start"] == bucket_start.isoformat()]
    assert len(matches) == 1, (bucket_start, len(matches))
    return matches[0]


def _jitter_captures(start: datetime, end: datetime,
                     intervals: list[float]) -> list[datetime]:
    captures = [start]
    index = 0
    while captures[-1] < end:
        interval = intervals[index % len(intervals)]
        nxt = captures[-1] + timedelta(seconds=interval)
        captures.append(nxt)
        index += 1
    return captures


def test_aud25_bms_alternating_cadence_jitter_reports_full_minute_coverage():
    captures = _jitter_captures(
        BASE, BASE + timedelta(seconds=60), [4.99, 5.01])
    assert captures[0] == BASE
    assert captures[-1] == BASE + timedelta(seconds=60)
    _integrator, rows = _ingest_bms_captures(captures)
    minute = _row(rows, BASE)
    assert minute["sample_count"] == 12
    assert minute["covered_seconds"] == pytest.approx(60.0)
    assert minute["gap_count"] == 0
    assert minute["quality"] == "complete"


def test_aud25_bms_missed_cycle_is_still_detected_as_gap():
    # Missing the 12:00:20 BMS cycle creates a genuine ~10 s gap.
    offsets = [0.0, 4.99, 10.0, 14.99, 24.99, 30.0, 34.99, 40.0,
               44.99, 50.0, 54.99, 60.0]
    captures = [BASE + timedelta(seconds=offset) for offset in offsets]
    _integrator, rows = _ingest_bms_captures(captures)
    minute = _row(rows, BASE)
    assert minute["sample_count"] == 11
    assert minute["covered_seconds"] == pytest.approx(50.0)
    assert minute["gap_count"] >= 1
    assert minute["max_gap_s"] >= 10.0
    assert minute["quality"] != "complete"


@pytest.mark.parametrize("phase_s,anchor", [
    (0.0, BASE),
    (0.37, BASE),
    (1.25, BASE),
    (3.9, BASE),
    (0.63, datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc)),
])
def test_aud25_bms_jitter_phase_offsets_and_minute_boundaries(phase_s, anchor):
    target = anchor + timedelta(minutes=1)
    start = anchor - timedelta(seconds=8.0 + phase_s)
    end = target + timedelta(minutes=1, seconds=8.0)
    captures = _jitter_captures(start, end, [4.99, 5.01])
    _integrator, rows = _ingest_bms_captures(captures, latency_s=0.05)
    minute = _row(rows, target)
    expected_samples = sum(
        1 for capture_at in captures
        if target <= capture_at < target + timedelta(minutes=1))
    assert minute["sample_count"] == expected_samples
    assert minute["covered_seconds"] == pytest.approx(60.0)
    assert minute["gap_count"] == 0
    assert minute["quality"] == "complete"


def test_aud25_runtime_uses_configured_slow_bms_cadence(tmp_path):
    owner, _ = _owner(tmp_path, passive_fault_bms_interval_s=10.0)
    target = BASE + timedelta(minutes=1)
    captures = []
    for index in range(19):
        jitter = 0.2 if index % 2 == 0 else -0.2
        captures.append(BASE + timedelta(seconds=index * 10.0 + jitter))
    try:
        for sequence, capture_at in enumerate(captures, start=1):
            generated = capture_at + timedelta(seconds=0.7)
            snapshot = _with_bms(
                _snapshot(sequence, generated, battery_power=100.0),
                capture_at, sequence)
            owner.runtime.ingest(snapshot)
        assert owner.runtime.flush(timeout=3.0)
        row = owner.runtime.store.db.execute(
            """SELECT sample_count, covered_seconds, gap_count, quality,
                      max_gap_s
               FROM summary_rows WHERE resolution='minute'
                 AND bucket_start=? AND channel='bms_soc'""",
            (target.isoformat(),)).fetchone()
        assert row is not None
        expected_samples = sum(
            1 for capture_at in captures
            if target <= capture_at < target + timedelta(minutes=1))
        assert row["sample_count"] == expected_samples
        assert row["covered_seconds"] == pytest.approx(60.0)
        assert row["gap_count"] == 0
        assert row["quality"] == "complete"
    finally:
        owner.close()


def test_aud25_non_counter_cadence_does_not_relax_energy_gap_limit(tmp_path):
    # Essential cadence 5 s: non-counter battery summary coverage tolerates
    # +0.01 s jitter, but directional energy integration keeps its strict 5 s
    # gap limit and must not bridge 5.01 s intervals.
    owner, _ = _owner(tmp_path, poll_interval_s=5.0,
                      state_interval_s=5.0, dc_bus_interval_s=5.0,
                      mode_interval_s=5.0,
                      battery_limits_interval_s=5.0,
                      passive_fault_bms_interval_s=10.0,
                      snapshot_max_age_s=5.0)
    try:
        for sequence, capture_at in enumerate((
                BASE, BASE + timedelta(seconds=5.01),
                BASE + timedelta(seconds=60.0)), start=1):
            generated = capture_at
            snapshot = _snapshot(sequence, generated, battery_power=100.0)
            for block in snapshot["blocks"].values():
                block["request_started_at"] = capture_at.isoformat()
                block["response_received_at"] = capture_at.isoformat()
            owner.runtime.ingest(snapshot)
        assert owner.runtime.flush(timeout=3.0)
        summary = owner.runtime.store.db.execute(
            """SELECT sample_count, covered_seconds, gap_count, quality
               FROM summary_rows WHERE resolution='minute'
                 AND bucket_start=? AND channel='battery1_voltage'""",
            (BASE.isoformat(),)).fetchone()
        assert summary is not None
        assert summary["sample_count"] == 2
        assert summary["covered_seconds"] == pytest.approx(5.01)
        assert summary["gap_count"] >= 1
        counter_row = owner.runtime.store.db.execute(
            """SELECT covered_seconds, delta_wh, gap_count
               FROM summary_rows WHERE resolution='minute'
                 AND bucket_start=? AND channel='integrated_battery_charge_wh'""",
            (BASE.isoformat(),)).fetchone()
        assert counter_row is not None
        assert counter_row["covered_seconds"] == pytest.approx(0.0)
        assert counter_row["delta_wh"] == pytest.approx(0.0)
        assert counter_row["gap_count"] >= 1
        assert owner.runtime.energy.counters[
            "integrated_battery_charge_wh"]["value_wh"] == 0.0
    finally:
        owner.close()
