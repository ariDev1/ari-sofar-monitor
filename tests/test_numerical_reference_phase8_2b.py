"""Independent numerical reference validation for Phase 8.2B WP-04.

The reference implementation in this module deliberately does NOT use the
production integration algorithm.  It evaluates exact piecewise-linear
integrals with ``fractions.Fraction`` polynomial antiderivatives and compares
the production accounting/summary paths against those independent results.

Accuracy expectation: exact arithmetic/large-tolerance float paths agree to
<= 0.1% for controlled nonzero energy and absolute tolerance near zero; our
deterministic synthetic cases assert much tighter bounds (>= 1e-9 relative or
explicit absolute tolerance) because sensor quantization uncertainty is a
separate physical limitation documented later.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction
import json
import math
from pathlib import Path
import sqlite3

import pytest

from ari_sofar.energy_accounting import (
    accumulate_energy_samples, segment_directional_energy_wh,
)
from ari_sofar.local_acquisition.ram_first import (
    EnergyIntegrator, SummaryStore, load_energy_checkpoint,
)
from ari_sofar.local_acquisition.recorder import LocalAcquisitionRecorder
from ari_sofar.web.energy_balance import (
    combine_power, compute_energy_balance, extract_inverter_power,
    extract_pcu_modules, summarize_soc_samples,
)

from test_shared_acquisition import FakeClock, FakeReadTransport, _owner
from test_phase8_2b_energy import BASE, _sample, _snapshot


# --- independent Fraction/analytic reference ---------------------------------

class Ref:
    """Independent exact piecewise-linear directional energy reference."""

    @staticmethod
    def _integral_positive_side(p0: Fraction, p1: Fraction, a: Fraction,
                                b: Fraction) -> Fraction:
        # P(u) = p0 + (p1 - p0) u over u in [a,b]; exact polynomial antiderivative.
        slope = p1 - p0
        return p0 * (b - a) + slope * (b * b - a * a) / 2

    @classmethod
    def segment(cls, p0: float | Fraction, p1: float | Fraction,
                dt_seconds: float | Fraction) -> dict[str, Fraction]:
        p0 = Fraction(str(p0)) if not isinstance(p0, Fraction) else p0
        p1 = Fraction(str(p1)) if not isinstance(p1, Fraction) else p1
        dt = Fraction(str(dt_seconds)) if not isinstance(dt_seconds, Fraction) else dt_seconds
        if dt < 0:
            raise ValueError("negative dt")
        if dt == 0:
            return {"positive": Fraction(0), "negative": Fraction(0),
                    "net": Fraction(0)}
        zero = Fraction(0)
        one = Fraction(1)
        factor = dt / (one * 3600)
        if p0 >= 0 and p1 >= 0:
            pos = cls._integral_positive_side(p0, p1, zero, one) * factor
            return {"positive": pos, "negative": Fraction(0), "net": pos}
        if p0 <= 0 and p1 <= 0:
            neg = -cls._integral_positive_side(p0, p1, zero, one) * factor
            return {"positive": Fraction(0), "negative": neg, "net": -neg}
        root = -p0 / (p1 - p0)
        if p0 > 0:
            pos = cls._integral_positive_side(p0, p1, zero, root) * factor
            neg = -cls._integral_positive_side(p0, p1, root, one) * factor
        else:
            neg = -cls._integral_positive_side(p0, p1, zero, root) * factor
            pos = cls._integral_positive_side(p0, p1, root, one) * factor
        return {"positive": pos, "negative": neg, "net": pos - neg}

    @classmethod
    def series(cls, samples: list[tuple[datetime, float]], *,
               max_gap_s: float = 5.0) -> dict[str, Fraction]:
        """Reference exact integral over consecutive samples, no gap bridging."""
        pos = Fraction(0)
        neg = Fraction(0)
        covered = Fraction(0)
        gaps = 0
        for (t0, p0), (t1, p1) in zip(samples, samples[1:]):
            dt = (t1 - t0).total_seconds()
            if dt <= 0:
                continue
            if dt > max_gap_s:
                gaps += 1
                continue
            part = cls.segment(p0, p1, dt)
            pos += part["positive"]
            neg += part["negative"]
            covered += Fraction(str(dt))
        return {"positive": pos, "negative": neg, "net": pos - neg,
                "covered": covered, "gaps": gaps}


def _f(value: Fraction) -> float:
    return float(value)


# 1-6. Constant, zero, missing, 873.73 s trial, ramps, zero crossing --------

def test_reference_constant_positive_and_negative_and_zero():
    for power in (100.0, -100.0, 0.0):
        ref = Ref.segment(power, power, 3600)
        prod = segment_directional_energy_wh(power, power, 3600)
        assert prod["positive_wh"] == pytest.approx(_f(ref["positive"]), abs=1e-12)
        assert prod["negative_wh"] == pytest.approx(_f(ref["negative"]), abs=1e-12)
        assert prod["net_wh"] == pytest.approx(_f(ref["net"]), abs=1e-12)
    assert _f(Ref.segment(100, 100, 3600)["positive"]) == 100.0
    assert _f(Ref.segment(-100, -100, 3600)["negative"]) == 100.0
    assert _f(Ref.segment(0, 0, 3600)["net"]) == 0.0


def test_reference_missing_is_unavailable_never_zero():
    start = BASE
    end = start + timedelta(seconds=60)
    acc = accumulate_energy_samples([], ["integrated_battery_net_wh"], start, end)
    assert acc["available"] is False
    assert acc["deltas"]["integrated_battery_net_wh"] == 0.0
    assert acc["valid_integrated_duration_s"] == 0.0
    assert acc["reason"]


def test_reference_trial_873_730449_seconds_constant_100w():
    expected = Ref.segment(100, 100, Fraction(873730449, 1_000_000))
    assert _f(expected["positive"]) == pytest.approx(24.27029025, abs=1e-12)
    start = BASE
    end = start + timedelta(seconds=873.730449)
    sample = _sample("integrated_battery_charge_wh", start, end,
                     _f(expected["positive"]), covered=873.730449,
                     sample_count=830)
    acc = accumulate_energy_samples(
        [sample], ["integrated_battery_charge_wh"], start, end)
    assert acc["deltas"]["integrated_battery_charge_wh"] == pytest.approx(
        _f(expected["positive"]), rel=1e-9)
    assert acc["coverage_fraction_raw"] == pytest.approx(1.0, rel=1e-9)
    # Old whole-bucket 24.99329486 Wh legacy row is explicitly unavailable.
    legacy = {"name": "integrated_battery_charge_wh",
              "recorded_at": start.isoformat(), "delta_wh": 24.99329486,
              "covered_seconds": 899.758615, "quality": "complete"}
    legacy_acc = accumulate_energy_samples(
        [legacy], ["integrated_battery_charge_wh"], start, end)
    assert legacy_acc["available"] is False
    assert legacy_acc["deltas"]["integrated_battery_charge_wh"] == 0.0


def test_reference_ramps_positive_negative_and_zero_crossing():
    cases = [
        (0.0, 100.0, 120.0),
        (100.0, 0.0, 120.0),
        (0.0, -100.0, 120.0),
        (-100.0, 0.0, 120.0),
        (100.0, -100.0, 3600.0),   # 25 Wh positive / 25 Wh negative
        (-100.0, 100.0, 3600.0),   # 25 Wh each
        (-37.0, 83.0, 17.5),
    ]
    for p0, p1, dt in cases:
        ref = Ref.segment(p0, p1, dt)
        prod = segment_directional_energy_wh(p0, p1, dt)
        assert prod["positive_wh"] == pytest.approx(_f(ref["positive"]), rel=1e-12, abs=1e-12)
        assert prod["negative_wh"] == pytest.approx(_f(ref["negative"]), rel=1e-12, abs=1e-12)
        assert prod["net_wh"] == pytest.approx(_f(ref["net"]), rel=1e-12, abs=1e-12)
    crossing = segment_directional_energy_wh(100.0, -100.0, 3600.0)
    assert crossing["positive_wh"] == pytest.approx(25.0)
    assert crossing["negative_wh"] == pytest.approx(25.0)
    assert crossing["net_wh"] == pytest.approx(0.0)


def test_reference_alternating_and_irregular_intervals_series():
    t0 = BASE
    alternating = [
        (t0, 100.0),
        (t0 + timedelta(seconds=2), 100.0),
        (t0 + timedelta(seconds=4), -100.0),
        (t0 + timedelta(seconds=6), -100.0),
        (t0 + timedelta(seconds=8), 100.0),
        (t0 + timedelta(seconds=10), 100.0),
    ]
    ref = Ref.series(alternating)
    # 2 s +100 = 0.055555... Wh, 2 s -100 = same, transition ramps also
    # symmetric; production through integrator snapshots must match reference.
    integrator = EnergyIntegrator(device_id="inverter_home")
    for index, (at, power) in enumerate(alternating, start=1):
        integrator.ingest(_snapshot(index, at, battery_power=power), [], at)
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(_f(ref["positive"]), rel=1e-9)
    assert integrator.counters["integrated_battery_discharge_wh"]["value_wh"] == \
        pytest.approx(_f(ref["negative"]), rel=1e-9)
    assert integrator.counters["integrated_battery_net_wh"]["value_wh"] == \
        pytest.approx(_f(ref["net"]), rel=1e-9)

    irregular = [(t0, 10.0)]
    offsets = [0.5, 1.7, 3.2, 4.8, 7.1]
    powers = [30.0, -40.0, 80.0, -10.0, 0.0]
    for offset, power in zip(offsets, powers):
        irregular.append((t0 + timedelta(seconds=offset), power))
    irregular_ref = Ref.series(irregular)
    irregular_integrator = EnergyIntegrator(device_id="inverter_home")
    for index, (at, power) in enumerate(irregular, start=1):
        irregular_integrator.ingest(
            _snapshot(index, at, battery_power=power), [], at)
    assert irregular_integrator.counters[
        "integrated_battery_charge_wh"]["value_wh"] == pytest.approx(
            _f(irregular_ref["positive"]), rel=1e-9)
    assert irregular_integrator.counters[
        "integrated_battery_discharge_wh"]["value_wh"] == pytest.approx(
            _f(irregular_ref["negative"]), rel=1e-9)


# 7-10. Missing/stale gaps, duplicates/conflicts, clock rollback/forward ------

def test_reference_missing_stale_breaks_no_gap_bridging():
    t0 = BASE
    valid_points = [
        (t0, 100.0),
        (t0 + timedelta(seconds=2), 100.0),
        # missing/stale 10 s interval must be excluded
        (t0 + timedelta(seconds=12), 100.0),
        (t0 + timedelta(seconds=14), 100.0),
    ]
    integrator = EnergyIntegrator(device_id="inverter_home")
    integrator.ingest(_snapshot(1, t0), [], t0)
    integrator.ingest(_snapshot(2, t0 + timedelta(seconds=2)), [],
                      t0 + timedelta(seconds=2))
    integrator.ingest(
        _snapshot(3, t0 + timedelta(seconds=4), battery_fresh=False), [],
        t0 + timedelta(seconds=4))
    integrator.ingest(_snapshot(4, t0 + timedelta(seconds=12)), [],
                      t0 + timedelta(seconds=12))
    integrator.ingest(_snapshot(5, t0 + timedelta(seconds=14)), [],
                      t0 + timedelta(seconds=14))
    ref = Ref.series(valid_points)
    assert _f(ref["covered"]) == 4.0
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(_f(ref["positive"]), rel=1e-9)
    rows = {row["channel"]: row for row in integrator.flush()}
    assert rows["integrated_battery_charge_wh"]["covered_seconds"] == pytest.approx(4.0)
    assert rows["integrated_battery_charge_wh"]["gap_count"] >= 1


def test_reference_duplicates_and_conflicts_are_deterministic():
    start = BASE
    end = start + timedelta(seconds=60)
    good_a = _sample("integrated_battery_net_wh", start, end, 2.5,
                     sample_count=60)
    good_b = _sample("integrated_battery_net_wh", start, end, 2.5,
                     sample_count=60)
    acc = accumulate_energy_samples(
        [good_a, good_b], ["integrated_battery_net_wh"], start, end)
    assert acc["available"] is True
    assert acc["deltas"]["integrated_battery_net_wh"] == pytest.approx(2.5)
    assert acc["duplicate_identical_count"] == 1
    conflict = _sample("integrated_battery_net_wh", start, end, 9.0,
                       sample_count=60)
    acc2 = accumulate_energy_samples(
        [good_a, conflict], ["integrated_battery_net_wh"], start, end)
    assert acc2["available"] is False
    assert acc2["duplicate_conflict_count"] == 2
    # Same timestamp in runtime integrator: duplicate/conflict adds no energy.
    integrator = EnergyIntegrator(device_id="inverter_home")
    integrator.ingest(_snapshot(1, start, battery_power=100.0), [], start)
    integrator.ingest(_snapshot(2, start, battery_power=100.0), [], start)
    integrator.ingest(_snapshot(3, start, battery_power=-100.0), [], start)
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == 0.0
    assert integrator.counters["integrated_battery_net_wh"]["value_wh"] == 0.0


def test_reference_clock_rollback_and_forward_never_negative_or_bridged():
    t0 = BASE
    integrator = EnergyIntegrator(device_id="inverter_home")
    integrator.ingest(_snapshot(1, t0, battery_power=100.0), [], t0)
    integrator.ingest(_snapshot(2, t0 + timedelta(seconds=2),
                                battery_power=100.0), [],
                      t0 + timedelta(seconds=2))
    before = integrator.counters["integrated_battery_charge_wh"]["value_wh"]
    # Forward jump 30 s > max gap: no bridge.
    integrator.ingest(_snapshot(3, t0 + timedelta(seconds=32),
                                battery_power=100.0), [],
                      t0 + timedelta(seconds=32))
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(before)
    # Rollback inside the same minute breaks continuity, no negative energy.
    integrator.ingest(_snapshot(4, t0 + timedelta(seconds=10),
                                battery_power=100.0), [],
                      t0 + timedelta(seconds=10))
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(before)
    integrator.ingest(_snapshot(5, t0 + timedelta(seconds=12),
                                battery_power=100.0), [],
                      t0 + timedelta(seconds=12))
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(before + 100.0 * 2.0 / 3600.0)


# 11-13. Restart inside bucket / after summary persistence / checkpoints ------

def test_reference_restart_inside_bucket_checkpoint_roundtrip(tmp_path):
    t0 = BASE
    integrator = EnergyIntegrator(device_id="inverter_home")
    integrator.ingest(_snapshot(1, t0, battery_power=100.0), [], t0)
    integrator.ingest(_snapshot(2, t0 + timedelta(seconds=3),
                                battery_power=100.0), [],
                      t0 + timedelta(seconds=3))
    checkpoint = integrator.checkpoint()
    path = tmp_path / "energy_state.json"
    path.write_text(json.dumps(checkpoint))
    loaded, recovery = load_energy_checkpoint(path, "inverter_home")
    assert recovery["status"] == "loaded_v2"
    restored = EnergyIntegrator(device_id="inverter_home", checkpoint=loaded)
    # Restart inside same minute; first post-restart sample is a new baseline
    # (no bridge across the unknown downtime), next integrates.
    restored.ingest(_snapshot(3, t0 + timedelta(seconds=20),
                              battery_power=100.0), [],
                    t0 + timedelta(seconds=20))
    restored.ingest(_snapshot(4, t0 + timedelta(seconds=24),
                              battery_power=100.0), [],
                    t0 + timedelta(seconds=24))
    ref = Ref.series([(t0, 100.0), (t0 + timedelta(seconds=3), 100.0)])
    ref_post = Ref.series([
        (t0 + timedelta(seconds=20), 100.0),
        (t0 + timedelta(seconds=24), 100.0)])
    expected = _f(ref["positive"]) + _f(ref_post["positive"])
    assert restored.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(expected, rel=1e-9)
    rows = restored.flush()
    by_channel = {row["channel"]: row for row in rows}
    battery = by_channel["integrated_battery_charge_wh"]
    assert battery["delta_wh"] == pytest.approx(expected, rel=1e-9)
    assert battery["covered_seconds"] == pytest.approx(7.0)
    assert battery["gap_count"] >= 1


def test_reference_restart_after_summary_persistence_merges_once(tmp_path):
    t0 = BASE
    store = SummaryStore(tmp_path / "summaries.sqlite3",
                         device_id="inverter_home")
    try:
        first = {
            "device_id": "inverter_home",
            "bucket_start": t0.replace(second=0, microsecond=0).isoformat(),
            "channel": "integrated_battery_charge_wh", "unit": "Wh",
            "value": 4.0, "min_value": 0.0, "max_value": 4.0,
            "first_value": 0.0, "last_value": 4.0,
            "sample_count": 10, "covered_seconds": 10.0,
            "expected_seconds": 60.0, "gap_count": 0, "quality": "partial",
            "delta_wh": 4.0, "first_seen_at": t0.isoformat(),
            "last_seen_at": (t0 + timedelta(seconds=10)).isoformat(),
            "delta_start_at": t0.isoformat(),
            "delta_end_at": (t0 + timedelta(seconds=10)).isoformat(),
            "integration_basis": "exact",
            "quality_details": {"max_gap_s": 1.0}, "max_gap_s": 1.0,
        }
        post_start = t0 + timedelta(seconds=12)
        post_end = t0 + timedelta(seconds=22)
        second = dict(first)
        second.update({
            "value": 9.0, "last_value": 9.0,
            "sample_count": 10, "covered_seconds": 10.0,
            "delta_wh": 5.0,
            "first_value": 4.0,
            "first_seen_at": post_start.isoformat(),
            "last_seen_at": post_end.isoformat(),
            "delta_start_at": post_start.isoformat(),
            "delta_end_at": post_end.isoformat(),
        })
        store.write_minute([first])
        store.write_minute([second])
        store.write_minute([second])  # idempotent re-write
        row = store.db.execute(
            """SELECT * FROM summary_rows WHERE channel='integrated_battery_charge_wh'"""
        ).fetchone()
        assert float(row["delta_wh"]) == pytest.approx(9.0)
        assert float(row["covered_seconds"]) == pytest.approx(20.0)
        assert int(row["gap_count"]) >= 1
        # Production aggregate equals independent sum of exact chunks.
        query = store.query(
            start=t0, end=t0 + timedelta(minutes=1),
            channels=["integrated_battery_charge_wh"], limit=10, after=None)
        acc = accumulate_energy_samples(
            query["samples"], ["integrated_battery_charge_wh"], t0,
            t0 + timedelta(minutes=1))
        assert acc["deltas"]["integrated_battery_charge_wh"] == pytest.approx(9.0)
        assert acc["valid_integrated_duration_s"] == pytest.approx(20.0)
    finally:
        store.close()


def test_reference_corrupt_incomplete_checkpoint_fail_closed(tmp_path):
    path = tmp_path / "energy_state.json"
    path.write_text("{broken")
    loaded, recovery = load_energy_checkpoint(path, "inverter_home")
    assert loaded is None
    assert recovery["status"].startswith("corrupt")
    assert recovery["event"] == "energy_checkpoint_rejected"
    assert recovery["details"]["continuity_reset"] is True
    newer = tmp_path / "newer.json"
    newer.write_text(json.dumps({"schema": "ari_sofar_energy_checkpoint_v99",
                                 "device_id": "inverter_home"}))
    loaded, recovery = load_energy_checkpoint(newer, "inverter_home")
    assert loaded is None and recovery["status"] == "unsupported_schema"
    # A corrupted checkpoint must not silently bridge/continue old counters.
    fresh = EnergyIntegrator(device_id="inverter_home")
    assert fresh.counters["integrated_battery_charge_wh"]["value_wh"] == 0.0


# 14-16. Sparse PCU vs repeated snapshots; partial boundaries; rollups --------

def test_reference_sparse_pcu_vs_repeated_snapshots_and_repeated_energy():
    integrator = EnergyIntegrator(device_id="inverter_home")
    dual = _snapshot(1, BASE)
    dual["pcu_dual"] = {"enabled": True,
                        "modules": {"1": {"data": {"identity": {}}},
                                    "2": {"data": {"identity": {}}}}}
    for index in range(1, 61):
        at = BASE + timedelta(seconds=index)
        snap = json.loads(json.dumps(dual))
        snap["sequence"] = index
        snap["generated_at"] = at.isoformat()
        integrator.ingest(snap, [], at)
    # No captures: snapshot ticks never count as PCU source coverage.
    rows = {row["channel"]: row for row in integrator.flush()}
    assert rows["integrated_pcu_1_lv_charge_wh"]["sample_count"] == 0
    assert rows["integrated_pcu_1_lv_charge_wh"]["covered_seconds"] == 0.0
    # Sparse actual captures integrate only real capture intervals.
    t0 = BASE + timedelta(minutes=2)
    integrator.record_pcu_module_sample(
        1, 50.0, captured_at=t0, valid=True, max_gap_s=65.0)
    integrator.record_pcu_module_sample(
        1, 50.0, captured_at=t0 + timedelta(seconds=30), valid=True,
        max_gap_s=65.0)
    # Repeated cached same capture time adds zero.
    integrator.record_pcu_module_sample(
        1, 50.0, captured_at=t0 + timedelta(seconds=30), valid=True,
        max_gap_s=65.0)
    ref = Ref.segment(50.0, 50.0, 30.0)
    assert integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(_f(ref["positive"]), rel=1e-9)
    # Missing capture gap is not bridged.
    integrator.record_pcu_module_sample(
        1, 50.0, captured_at=t0 + timedelta(seconds=100), valid=True,
        max_gap_s=65.0)
    assert integrator.counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
        pytest.approx(_f(ref["positive"]), rel=1e-9)


def test_reference_partial_minute_hour_day_boundaries():
    start = BASE
    hour = start.replace(minute=0, second=0, microsecond=0)
    # Boundary chunk crossing requested start is excluded; exact inside kept.
    crossing = _sample(
        "integrated_battery_net_wh", hour - timedelta(seconds=20),
        hour + timedelta(seconds=40), 10.0, covered=60.0)
    exact = _sample(
        "integrated_battery_net_wh", hour + timedelta(minutes=1),
        hour + timedelta(minutes=2), 5.0, covered=60.0)
    acc = accumulate_energy_samples(
        [crossing, exact], ["integrated_battery_net_wh"],
        hour + timedelta(seconds=30), hour + timedelta(minutes=2))
    assert acc["available"] is True
    assert acc["deltas"]["integrated_battery_net_wh"] == pytest.approx(5.0)
    assert acc["boundary_excluded_count"] == 1


def test_reference_hour_day_rollup_expected_full_duration(tmp_path):
    store = SummaryStore(tmp_path / "summaries.sqlite3",
                         device_id="inverter_home")
    try:
        hour = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc)
        rows = []
        for minute in range(59):
            start = hour + timedelta(minutes=minute)
            end = start + timedelta(minutes=1)
            rows.append({
                "device_id": "inverter_home",
                "bucket_start": start.isoformat(),
                "channel": "integrated_battery_net_wh", "unit": "Wh",
                "value": 1.0, "min_value": 1.0, "max_value": 1.0,
                "first_value": 1.0, "last_value": 1.0,
                "sample_count": 60, "covered_seconds": 60.0,
                "expected_seconds": 60.0, "gap_count": 0,
                "quality": "complete", "delta_wh": 1.0,
                "first_seen_at": start.isoformat(),
                "last_seen_at": end.isoformat(),
                "delta_start_at": start.isoformat(),
                "delta_end_at": end.isoformat(),
                "integration_basis": "exact",
                "quality_details": {"max_gap_s": 1.0}, "max_gap_s": 1.0,
            })
        store.write_minute(rows)
        hour_row = store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='hour'
               AND bucket_start=? AND channel='integrated_battery_net_wh'""",
            (hour.isoformat(),)).fetchone()
        assert hour_row["expected_seconds"] == 3600.0
        assert hour_row["covered_seconds"] == pytest.approx(3540.0)
        assert hour_row["gap_count"] >= 1
        assert hour_row["quality"] == "partial"
        day_row = store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='day'
               AND bucket_start=? AND channel='integrated_battery_net_wh'""",
            (hour.replace(hour=0).isoformat(),)).fetchone()
        assert day_row["expected_seconds"] == 86400.0
        assert day_row["covered_seconds"] == pytest.approx(3540.0)
        assert day_row["gap_count"] >= 1
        assert day_row["quality"] == "partial"
    finally:
        store.close()


# 17-22. Pagination, coverage, residual, identity loss, historical/current ----

def test_reference_pagination_over_5000_rows_deterministic(tmp_path):
    store = SummaryStore(tmp_path / "summaries.sqlite3",
                         device_id="inverter_home")
    try:
        start = datetime(2026, 12, 26, 0, 0, tzinfo=timezone.utc)
        rows = []
        for index in range(5001):
            bucket = start + timedelta(seconds=index)
            # Keep minute resolution: put rows in 2 channels across 2501 mins.
            bucket = start + timedelta(minutes=index // 2)
            channel = "integrated_a" if index % 2 == 0 else "integrated_b"
            rows.append((
                "inverter_home", "minute", bucket.isoformat(), channel,
                "Wh", 1.0, 1.0, 1.0, 1.0, 1.0, 60, 60.0, 60.0, 0,
                "complete", 1.0, bucket.isoformat(),
                bucket.isoformat(), bucket.isoformat(),
                (bucket + timedelta(seconds=60)).isoformat(),
                "exact", "{}", 1.0))
        rows.sort(key=lambda item: item[2], reverse=True)
        store.db.executemany("""INSERT INTO summary_rows(
            device_id,resolution,bucket_start,channel,unit,value,min_value,
            max_value,first_value,last_value,sample_count,covered_seconds,
            expected_seconds,gap_count,quality,delta_wh,first_seen_at,
            last_seen_at,delta_start_at,delta_end_at,integration_basis,
            quality_details,max_gap_s)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
        store.db.commit()
        collected = []
        cursor = None
        pages = 0
        end = start + timedelta(minutes=2501)
        while True:
            page = store.query(
                start=start, end=end,
                channels=["integrated_a", "integrated_b"],
                limit=5000, after=cursor)
            pages += 1
            collected.extend(page["samples"])
            keys = [(s["recorded_at"], s["measurement_id"])
                    for s in page["samples"]]
            assert keys == sorted(keys)
            if not page["has_more"]:
                break
            cursor = page["next_after"]
        assert pages == 2
        ids = [s["measurement_id"] for s in collected]
        assert len(ids) == len(set(ids)) == 5001
        assert sum(s["delta_wh"] for s in collected) == pytest.approx(5001.0)
    finally:
        store.close()


def test_reference_different_source_coverage_common_and_residual():
    start = BASE
    end = start + timedelta(minutes=10)
    samples = []
    for minute in range(10):
        t0 = start + timedelta(minutes=minute)
        t1 = t0 + timedelta(minutes=1)
        samples.append(_sample("integrated_battery_net_wh", t0, t1, 10.0))
        samples.append(_sample("integrated_pcu_1_lv_net_wh", t0, t1, 4.0))
        if minute >= 6:
            # Only 4 complete PCU2 minutes -> low common coverage.
            samples.append(_sample("integrated_pcu_2_lv_net_wh", t0, t1, 3.0))
    battery_common = accumulate_energy_samples(
        samples, ["integrated_battery_net_wh"], start, end,
        require_coverage_fraction=0.5)
    assert battery_common["available"] is True
    assert battery_common["valid_integrated_duration_s"] == pytest.approx(600.0)
    assert battery_common["coverage_fraction_raw"] == pytest.approx(1.0)
    combined = accumulate_energy_samples(
        samples, ["integrated_pcu_1_lv_net_wh", "integrated_pcu_2_lv_net_wh"],
        start, end, require_coverage_fraction=0.5, min_aligned_ratio=0.9)
    assert combined["available"] is False
    assert combined["aligned_buckets"] == 4
    assert combined["union_buckets"] == 10
    residual = accumulate_energy_samples(
        samples,
        ["integrated_battery_net_wh", "integrated_pcu_1_lv_net_wh",
         "integrated_pcu_2_lv_net_wh"],
        start, end, require_coverage_fraction=0.5, min_aligned_ratio=0.9)
    assert residual["available"] is False


def test_reference_combined_residual_and_identity_loss_and_historical_current(tmp_path):
    start = BASE
    end = start + timedelta(minutes=5)
    samples = []
    for minute in range(5):
        t0 = start + timedelta(minutes=minute)
        t1 = t0 + timedelta(minutes=1)
        samples.append(_sample("integrated_battery_net_wh", t0, t1, 12.0))
        samples.append(_sample("integrated_pcu_1_lv_net_wh", t0, t1, 5.0))
        samples.append(_sample("integrated_pcu_2_lv_net_wh", t0, t1, 3.0))
    ref_battery = sum(12.0 for _ in range(5))
    ref_combined = sum(5.0 + 3.0 for _ in range(5))
    inverter = extract_inverter_power({"measurements": []}, end)
    payload = compute_energy_balance(
        device_id="inverter_home", window_start=start.isoformat(),
        window_end=end.isoformat(), resolution="minute",
        inverter=inverter, modules={}, energy_history=samples,
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    residual = payload["energy"]["apparent_energy_residual_wh"]
    assert payload["energy"]["combined_pcu_lv_net_wh"]["value"] == pytest.approx(ref_combined)
    assert residual["value"] == pytest.approx(ref_battery - ref_combined)
    assert residual["value"] == pytest.approx(
        payload["energy"]["integrated_inverter_battery_net_wh"]["value"] -
        payload["energy"]["combined_pcu_lv_net_wh"]["value"])
    # Identity loss (MI-03): inconsistent selector withholds selected module.
    recorder = LocalAcquisitionRecorder(
        tmp_path / "history.sqlite3",
        device_id="inverter_home",
        catalogue_id="sofar_hyd_g3_v06", catalogue_version="0.6.0")
    try:
        check = {"consistent": False, "before_raw": [1], "after_raw": [2],
                 "attribution": "withheld",
                 "withheld_reason": "selector_inconsistent",
                 "identity_verified": True}
        snapshot = _snapshot(1, start, pcu_selector=1,
                             pcu_selector_check=check)
        recorder.record_snapshot(snapshot)
        history = recorder.query_history(
            start=start.isoformat(),
            end=(start + timedelta(seconds=1)).isoformat(),
            channels=["pcu_selected_lv_power_w"], limit=10)
        assert history["samples"][0]["value"] is None
        assert history["samples"][0]["quality"] == "attribution_withheld"
    finally:
        recorder.close()
    # Historical persisted PCU2 is last_verified, never promoted live/combined.
    persisted = {
        "pcu_dual": {"enabled": True, "modules": {
            "1": {
                "fresh": True, "captured_at": end.isoformat(),
                "data": {
                    "identity": {"module_id": 1, "serial_ascii": "ARI-PCU-0001"},
                    "state_temperature": {"state_code": 2},
                    "electrical": {"lv_voltage_v": 53.3, "lv_current_a": 0.1,
                                   "lv_power_w": 40.0},
                    "calculated_lv_vi_w": 5.33,
                },
                "raw_blocks": {
                    "identity": {"outcome": "success", "raw_words": [1, 2],
                                 "response_received_at": end.isoformat()},
                    "state_temperature": {"outcome": "success", "raw_words": [2, 21, 21],
                                          "response_received_at": end.isoformat()},
                    "electrical": {"outcome": "success", "raw_words": [3990, 533, 1, 4],
                                   "response_received_at": end.isoformat()},
                },
            },
        }},
        "pcu_dual_last_verified": {
            "module": 2, "selector": 2, "transaction_id": "txn",
            "captured_at": (end - timedelta(seconds=20)).isoformat(),
            "identity": {"module_id": 2, "serial_ascii": "ARI-PCU-0002",
                         "outcome": "success", "raw_words": [2, 3],
                         "response_received_at": (end - timedelta(seconds=20)).isoformat()},
            "state_temperature": {"outcome": "success", "raw_words": [2, 24, 25],
                                  "response_received_at": (end - timedelta(seconds=20)).isoformat()},
            "electrical": {"outcome": "success", "raw_words": [4009, 535, 2, 6],
                           "lv_voltage_v": 53.5, "lv_current_a": 0.2,
                           "lv_power_w": 60.0, "calculated_lv_vi_w": 10.7,
                           "response_received_at": (end - timedelta(seconds=20)).isoformat()},
        },
    }
    modules = extract_pcu_modules(persisted, {"measurements": []}, end)
    assert modules[2]["freshness"] == "last_verified"
    assert modules[2]["fresh"] is False
    combined = combine_power(
        {"reported_power_w": {"value": 100.0, "available": True,
                              "timestamp": end.isoformat()}},
        modules)
    assert combined["combined_pcu_low_side_power_w"]["available"] is False
    # Legacy summary row remains historical/unavailable, never current exact.
    legacy_samples = [{
        "name": "integrated_battery_net_wh",
        "recorded_at": start.isoformat(),
        "delta_wh": 60.0, "value": 1000.0, "quality": "complete",
    }]
    legacy = accumulate_energy_samples(
        legacy_samples, ["integrated_battery_net_wh"], start, end)
    assert legacy["available"] is False
    assert "legacy" in legacy["reason"]


def test_reference_multi_client_repeated_queries_idempotent_and_dst_vienna():
    from zoneinfo import ZoneInfo
    # Europe/Vienna DST transition 2026-03-29 01:00 UTC -> 03:00 local.
    start = datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc)
    end = datetime(2026, 3, 29, 2, 30, tzinfo=timezone.utc)
    vienna = ZoneInfo("Europe/Vienna")
    display_elapsed = (
        end.astimezone(vienna).replace(tzinfo=None) -
        start.astimezone(vienna).replace(tzinfo=None))
    # Local wall clock skips one hour during the spring DST transition;
    # display elapsed is 3 h while UTC elapsed used for energy stays 2 h.
    assert display_elapsed == timedelta(hours=3)
    assert (end - start) == timedelta(hours=2)
    t0 = start
    t1 = start + timedelta(hours=2)
    sample = _sample("integrated_battery_charge_wh", t0, t1,
                     100.0 * 7200.0 / 3600.0, covered=7200.0,
                     sample_count=7200)
    results = [
        accumulate_energy_samples(
            [sample], ["integrated_battery_charge_wh"], start, end)
        for _ in range(5)
    ]
    for result in results:
        assert result["available"] is True
        assert result["deltas"]["integrated_battery_charge_wh"] == pytest.approx(200.0)
        assert result["valid_integrated_duration_s"] == pytest.approx(7200.0)
        assert result["coverage_fraction_raw"] == pytest.approx(1.0)
    # Repeated query / multi-call output is stable and UTC-based.
    assert results[0]["deltas"] == results[-1]["deltas"]
    assert results[0]["actual_supported_interval"] == results[-1]["actual_supported_interval"]


def test_reference_invariants_additivity_coverage_and_paths_equivalent():
    t0 = BASE
    pieces = [
        (t0, 100.0),
        (t0 + timedelta(seconds=1), 40.0),
        (t0 + timedelta(seconds=3), -30.0),
        (t0 + timedelta(seconds=6), 80.0),
    ]
    whole = Ref.series(pieces)
    first = Ref.series(pieces[:2])
    second = Ref.series(pieces[1:])
    # Additivity across adjacent intervals with shared boundary.
    assert _f(first["positive"] + second["positive"]) == pytest.approx(
        _f(whole["positive"]), rel=1e-12)
    assert _f(first["negative"] + second["negative"]) == pytest.approx(
        _f(whole["negative"]), rel=1e-12)
    # Production segment/piecewise integration matches independent reference.
    integrator = EnergyIntegrator(device_id="inverter_home")
    for index, (at, power) in enumerate(pieces, start=1):
        integrator.ingest(_snapshot(index, at, battery_power=power), [], at)
    pos_wh = integrator.counters["integrated_battery_charge_wh"]["value_wh"]
    neg_wh = integrator.counters["integrated_battery_discharge_wh"]["value_wh"]
    net_wh = integrator.counters["integrated_battery_net_wh"]["value_wh"]
    assert pos_wh == pytest.approx(_f(whole["positive"]), rel=1e-9)
    assert neg_wh == pytest.approx(_f(whole["negative"]), rel=1e-9)
    assert net_wh == pytest.approx(pos_wh - neg_wh, abs=1e-12)
    # API signed invariant: positive>=0, negative<=0, net=pos+neg.
    from ari_sofar.energy_accounting import directional_kwh_from_counter_totals
    api = directional_kwh_from_counter_totals(pos_wh, neg_wh)
    assert api["positive_kwh"] >= 0
    assert api["negative_kwh"] <= 0
    assert api["net_kwh"] == pytest.approx(
        api["positive_kwh"] + api["negative_kwh"], abs=1e-15)
    # Coverage on requested duration is truthful and never silently >1.
    start = t0
    end = t0 + timedelta(seconds=10)
    summary_sample = _sample(
        "integrated_battery_net_wh", t0, t0 + timedelta(seconds=4),
        _f(Ref.segment(100.0, 40.0, 1.0)["net"]) +
        _f(Ref.segment(40.0, -30.0, 2.0)["net"]),
        covered=3.0, quality="complete", sample_count=3)
    acc = accumulate_energy_samples(
        [summary_sample], ["integrated_battery_net_wh"], start, end)
    assert acc["available"] is True
    assert acc["valid_integrated_duration_s"] <= acc["requested_duration_s"]
    assert acc["coverage_fraction_raw"] == pytest.approx(0.3)
    over = _sample(
        "integrated_battery_net_wh", t0, end, 10.0, covered=20.0)
    over_acc = accumulate_energy_samples(
        [over], ["integrated_battery_net_wh"], start, end)
    assert over_acc["available"] is False
    assert over_acc["overcoverage"] is True
    # Paths equivalent: accumulate (route/balance basis) and direct reference
    # total agree for the exact same summary interval set.
    assert acc["deltas"]["integrated_battery_net_wh"] == pytest.approx(
        _f(Ref.segment(100.0, 40.0, 1.0)["net"]) +
        _f(Ref.segment(40.0, -30.0, 2.0)["net"]), rel=1e-12)


# --- Phase 8.2B review hardening: rollups, alignment, rollback, checkpoints ---

def test_reference_rollup_conflict_and_legacy_children_not_complete(tmp_path):
    store = SummaryStore(tmp_path / "summaries.sqlite3",
                         device_id="inverter_home")
    try:
        hour = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc)
        rows = []
        for minute in range(60):
            start = hour + timedelta(minutes=minute)
            end = start + timedelta(minutes=1)
            delta = 1.0 if minute != 10 else 9.0
            rows.append({
                "device_id": "inverter_home",
                "bucket_start": start.isoformat(),
                "channel": "integrated_battery_net_wh", "unit": "Wh",
                "value": delta, "min_value": delta, "max_value": delta,
                "first_value": delta, "last_value": delta,
                "sample_count": 60, "covered_seconds": 60.0,
                "expected_seconds": 60.0, "gap_count": 0,
                "quality": "complete", "delta_wh": delta,
                "first_seen_at": start.isoformat(),
                "last_seen_at": end.isoformat(),
                "delta_start_at": start.isoformat(),
                "delta_end_at": end.isoformat(),
                "integration_basis": "exact",
                "quality_details": {}, "max_gap_s": 1.0,
            })
        store.write_minute(rows)
        # Corrupt one existing minute row into an integrity conflict with a
        # large delta; rollup must not advertise complete or sum its delta.
        conflict_start = hour + timedelta(minutes=10)
        store.db.execute(
            """UPDATE summary_rows SET quality='integrity_conflict',
                      delta_wh=999.0, value=999.0
               WHERE resolution='minute' AND channel='integrated_battery_net_wh'
                 AND bucket_start=?""", (conflict_start.isoformat(),))
        store.db.commit()
        store._rollup("inverter_home", "integrated_battery_net_wh",
                      "minute", "hour", hour)
        hour_row = store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='hour'
               AND bucket_start=? AND channel='integrated_battery_net_wh'""",
            (hour.isoformat(),)).fetchone()
        assert hour_row["quality"] == "integrity_conflict"
        assert hour_row["delta_wh"] == pytest.approx(59.0)
        assert hour_row["gap_count"] >= 1
        details = json.loads(hour_row["quality_details"])
        assert details["conflict_children"] == 1
        assert details["valid_children"] == 59
        # A legacy child without exact interval bounds breaks completeness.
        store2 = SummaryStore(tmp_path / "summaries2.sqlite3",
                              device_id="inverter_home")
        try:
            rows2 = [dict(row) for row in rows]
            rows2[5] = dict(rows2[5])
            rows2[5]["delta_start_at"] = None
            rows2[5]["delta_end_at"] = None
            rows2[5]["integration_basis"] = None
            rows2[5]["quality"] = "complete"
            # Write all minutes except minutes 6..58 first; then write legacy
            # minute 5 and remaining minutes to roll up.
            store2.write_minute([r for i, r in enumerate(rows2)
                                 if i not in (5,)])
            store2.write_minute([rows2[5]])
            hour_row2 = store2.db.execute(
                """SELECT * FROM summary_rows WHERE resolution='hour'
                   AND bucket_start=? AND channel='integrated_battery_net_wh'""",
                (hour.isoformat(),)).fetchone()
            assert hour_row2["quality"] != "complete"
            assert hour_row2["gap_count"] >= 1
            assert hour_row2["delta_start_at"] is None
        finally:
            store2.close()
    finally:
        store.close()


def test_reference_integrator_minute_boundary_alignment_and_trailing_gap():
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    integrator = EnergyIntegrator(device_id="inverter_home")
    completed_rows = []
    # 1 Hz constant 100 W for 0..120 s spans three minutes 0,1,2.
    for second in range(0, 121):
        at = start + timedelta(seconds=second)
        completed, _ = integrator.ingest(
            _snapshot(second + 1, at, battery_power=100.0), [], at)
        completed_rows.extend(completed)
    completed_rows.extend(integrator.flush())
    rows = {row["bucket_start"]: row for row in completed_rows
            if row["channel"] == "integrated_battery_charge_wh"}
    minute1 = start + timedelta(minutes=1)
    minute2 = start + timedelta(minutes=2)
    row1 = rows[minute1.isoformat()]
    assert row1["delta_start_at"] == minute1.isoformat()
    assert row1["delta_end_at"] == minute2.isoformat()
    assert row1["delta_wh"] == pytest.approx(100.0 * 60.0 / 3600.0)
    assert row1["covered_seconds"] == pytest.approx(60.0)
    assert row1["gap_count"] == 0
    assert row1["quality"] == "complete"
    acc = accumulate_energy_samples(
        [dict(row1, name="integrated_battery_charge_wh",
              recorded_at=row1["bucket_start"], outcome="success", fresh=True,
              quality="summary_complete", sample_count=row1["sample_count"])],
        ["integrated_battery_charge_wh"], minute1, minute2)
    assert acc["available"] is True
    assert acc["deltas"]["integrated_battery_charge_wh"] == pytest.approx(
        100.0 * 60.0 / 3600.0)

    # Trailing missing interval: samples 0..50 then next at 61 (gap > 5 s)
    # must not advertise complete/zero-gap for minute 0.
    trailing = EnergyIntegrator(device_id="inverter_home")
    trailing_rows = []
    for second in range(0, 51):
        at = start + timedelta(seconds=second)
        completed, _ = trailing.ingest(
            _snapshot(second + 1, at, battery_power=100.0), [], at)
        trailing_rows.extend(completed)
    at61 = start + timedelta(seconds=61)
    completed, _ = trailing.ingest(
        _snapshot(100, at61, battery_power=100.0), [], at61)
    trailing_rows.extend(completed)
    at62 = at61 + timedelta(seconds=1)
    completed, _ = trailing.ingest(
        _snapshot(101, at62, battery_power=100.0), [], at62)
    trailing_rows.extend(completed)
    trailing_rows.extend(trailing.flush())
    trows = {row["bucket_start"]: row for row in trailing_rows
             if row["channel"] == "integrated_battery_charge_wh"}
    first = trows[start.isoformat()]
    assert first["covered_seconds"] == pytest.approx(50.0)
    assert first["gap_count"] >= 1
    assert first["max_gap_s"] >= 9.0
    assert first["quality"] == "partial"


def test_reference_rollback_overlap_and_disjoint_merge_last_value(tmp_path):
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    integrator = EnergyIntegrator(device_id="inverter_home")
    for seq, second in ((1, 0), (2, 2), (3, 1), (4, 3)):
        at = start + timedelta(seconds=second)
        integrator.ingest(
            _snapshot(seq, at, battery_power=100.0), [], at)
    # Integrated coverage can never exceed the 3 s elapsed from 0..3 s and
    # the [1,2] overlap must not double count.
    assert integrator.counters["integrated_battery_charge_wh"]["value_wh"] == \
        pytest.approx(100.0 * 3.0 / 3600.0, abs=1e-12)
    # Disjoint merge preserves chronological last_value/first/last_seen_at.
    store = SummaryStore(tmp_path / "merge.sqlite3",
                         device_id="inverter_home")
    try:
        minute = start
        first = {
            "device_id": "inverter_home", "bucket_start": minute.isoformat(),
            "channel": "battery1_soc", "unit": "%", "value": 70.5,
            "min_value": 70.0, "max_value": 71.0,
            "first_value": 70.0, "last_value": 71.0,
            "sample_count": 10, "covered_seconds": 10.0,
            "expected_seconds": 60.0, "gap_count": 0, "quality": "partial",
            "delta_wh": None,
            "first_seen_at": (minute + timedelta(seconds=1)).isoformat(),
            "last_seen_at": (minute + timedelta(seconds=10)).isoformat(),
            "delta_start_at": (minute + timedelta(seconds=1)).isoformat(),
            "delta_end_at": (minute + timedelta(seconds=10)).isoformat(),
            "integration_basis": "mean_of_valid_samples_sample_bounds",
            "quality_details": {}, "max_gap_s": 1.0,
        }
        second = dict(first, value=73.0, min_value=73.0, max_value=73.0,
                      first_value=73.0, last_value=73.0,
                      first_seen_at=(minute + timedelta(seconds=21)).isoformat(),
                      last_seen_at=(minute + timedelta(seconds=30)).isoformat(),
                      delta_start_at=(minute + timedelta(seconds=21)).isoformat(),
                      delta_end_at=(minute + timedelta(seconds=30)).isoformat())
        second.pop("last_value")
        second["last_value"] = None
        store.write_minute([first])
        store.write_minute([second])
        merged = store.db.execute(
            """SELECT * FROM summary_rows WHERE resolution='minute'
               AND channel='battery1_soc'""").fetchone()
        assert merged["first_value"] == pytest.approx(70.0)
        assert merged["last_value"] == pytest.approx(71.0)
        assert merged["first_seen_at"] == first["first_seen_at"]
        assert merged["last_seen_at"] == second["last_seen_at"]
    finally:
        store.close()


def test_reference_duplicate_signature_evidence_fields_and_checkpoint_malformed(
        tmp_path):
    start = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=1)
    base = _sample("integrated_battery_net_wh", start, end, 1.6667,
                   covered=60.0, sample_count=60)
    base.update({"value": 100.0, "max_gap_s": 0.0})
    conflict = dict(base, value=999.0, max_gap_s=50.0)
    acc = accumulate_energy_samples(
        [base, conflict], ["integrated_battery_net_wh"], start, end)
    assert acc["duplicate_identical_count"] == 0
    assert acc["duplicate_conflict_count"] == 2
    assert acc["available"] is False

    # Checksum-valid malformed v2 and malformed v1 must fail closed without
    # crashing EnergyIntegrator construction.
    bad_v2 = {
        "schema": "ari_sofar_energy_checkpoint_v2",
        "device_id": "inverter_home",
        "counters": {"integrated_battery_charge_wh": {"value_wh": "bad"}},
        "bucket": None,
    }
    bad_v2["checksum"] = __import__(
        "ari_sofar.local_acquisition.ram_first", fromlist=["_energy_checkpoint_checksum"]
    )._energy_checkpoint_checksum(bad_v2)
    path = tmp_path / "bad-v2.json"
    path.write_text(json.dumps(bad_v2))
    loaded, recovery = load_energy_checkpoint(path, "inverter_home")
    assert loaded is None
    assert recovery["status"] == "corrupt_structure"
    missing_device = {
        "schema": "ari_sofar_energy_checkpoint_v2",
        "counters": {"integrated_battery_charge_wh": {"value_wh": 1.0}},
        "bucket": None,
    }
    missing_device["checksum"] = __import__(
        "ari_sofar.local_acquisition.ram_first", fromlist=["_energy_checkpoint_checksum"]
    )._energy_checkpoint_checksum(missing_device)
    path2 = tmp_path / "missing-device.json"
    path2.write_text(json.dumps(missing_device))
    loaded2, recovery2 = load_energy_checkpoint(path2, "inverter_home")
    assert loaded2 is None and recovery2["status"] == "corrupt_structure"
    bad_v1 = {
        "schema": "ari_sofar_energy_checkpoint_v1",
        "device_id": "inverter_home",
        "counters": {"integrated_battery_charge_wh": {"value_wh": "bad"}},
    }
    path3 = tmp_path / "bad-v1.json"
    path3.write_text(json.dumps(bad_v1))
    loaded3, recovery3 = load_energy_checkpoint(path3, "inverter_home")
    assert loaded3 is None and recovery3["status"] == "corrupt_structure"
    fresh = EnergyIntegrator(device_id="inverter_home", checkpoint=loaded)
    assert fresh.counters["integrated_battery_charge_wh"]["value_wh"] == 0.0


def test_reference_stale_last_verified_inverter_soc_gap_and_residual_rounding():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=1000)).isoformat()
    stale_meas = {
        "name": "battery1_power", "value": 100.0, "unit": "W",
        "response_received_at": old, "recorded_at": old,
        "communication_outcome": "success", "decode_outcome": "success",
        "fresh": False, "freshness": "last_verified",
    }
    inverter = extract_inverter_power({"measurements": [stale_meas]}, now)
    assert inverter["reported_power_w"]["available"] is False
    assert inverter["reported_power_w"]["value"] is None
    assert "stale" in inverter["reported_power_w"]["reason"]

    start = now - timedelta(hours=1)
    soc = summarize_soc_samples([
        {"value": 70.0, "recorded_at": start.isoformat()},
        {"value": 90.0, "recorded_at": (now - timedelta(seconds=1)).isoformat()},
    ], start, now)
    assert soc["available"] is False
    assert soc["coverage_fraction"] < 0.01
    assert soc["gap_count"] >= 1

    # Displayed residual equals displayed battery - combined at 3 decimals.
    t0 = start
    t1 = start + timedelta(minutes=1)
    samples = [
        _sample("integrated_battery_net_wh", t0, t1, 10.0005),
        _sample("integrated_pcu_1_lv_net_wh", t0, t1, 5.0004),
        _sample("integrated_pcu_2_lv_net_wh", t0, t1, 0.0),
    ]
    payload = compute_energy_balance(
        device_id="inverter_home", window_start=t0.isoformat(),
        window_end=t1.isoformat(), resolution="minute",
        inverter=extract_inverter_power({"measurements": []}, now),
        modules={}, energy_history=samples,
        soc={"available": False, "reason": "synthetic", "value": None, "unit": "pp"},
        source={})
    battery = payload["energy"]["integrated_inverter_battery_net_wh"]
    combined = payload["energy"]["combined_pcu_lv_net_wh"]
    residual = payload["energy"]["apparent_energy_residual_wh"]
    assert residual["available"] is True
    assert residual["value"] == pytest.approx(
        battery["value"] - combined["value"], abs=1e-12)
