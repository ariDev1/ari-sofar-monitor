#!/usr/bin/env python3
"""Synthetic and retained-evidence tests for historical_energy_integrity.py."""
from __future__ import annotations

import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historical_energy_integrity as h  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 12, 26, 13, 0, 0, tzinfo=UTC)
TRIAL_DIR = h.DEFAULT_TRIAL_DIR


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def assert_close(actual: float, expected: float, *, tol: float = 1e-9) -> None:
    assert math.isclose(actual, expected, rel_tol=0.0, abs_tol=tol), (actual, expected)


def test_constant_873_730449_s_case() -> None:
    duration = 873.730449
    start = at(0)
    end = at(duration)
    points = []
    second = 0.0
    while second < duration:
        points.append((at(second), 100.0))
        second += 1.0
    points.append((end, 100.0))

    result = h.integrate_power_series(points, start=start, end=end, max_gap_s=5.0)

    expected = 100.0 * duration / 3600.0
    assert_close(expected, 24.27029025)
    assert_close(result["net_wh"], expected, tol=1e-9)
    assert_close(result["positive_wh"], expected, tol=1e-9)
    assert_close(result["negative_wh"], 0.0, tol=1e-12)
    assert_close(result["window_duration_s"], duration, tol=1e-9)
    assert_close(result["covered_s"], duration, tol=1e-9)
    assert_close(result["coverage"], 1.0, tol=1e-9)
    assert result["gap_count"] == 0
    assert result["excluded_gaps"] == []


def test_gap_exclusion_and_explicit_reporting() -> None:
    start, end = at(0), at(14)
    points = [(at(0), 100.0), (at(4), 100.0), (at(14), 100.0)]

    result = h.integrate_power_series(points, start=start, end=end, max_gap_s=5.0)

    expected = 100.0 * 4.0 / 3600.0
    assert_close(result["net_wh"], expected, tol=1e-12)
    assert_close(result["covered_s"], 4.0, tol=1e-9)
    assert_close(result["coverage"], 4.0 / 14.0, tol=1e-12)
    assert result["gap_count"] == 1
    assert_close(result["max_gap_s"], 10.0, tol=1e-9)
    assert_close(result["excluded_gap_s"], 10.0, tol=1e-9)
    gap = result["excluded_gaps"][0]
    assert gap["reason"] == "gap_exceeds_max_gap"
    assert_close(gap["duration_s"], 10.0, tol=1e-9)
    assert_close(gap["excluded_s"], 10.0, tol=1e-9)
    assert result["uncovered_s"] == 0.0


def test_gap_threshold_boundary_is_inclusive_and_above_is_excluded() -> None:
    inclusive = h.integrate_power_series(
        [(at(0), 60.0), (at(5), 60.0)],
        start=at(0),
        end=at(5),
        max_gap_s=5.0,
    )
    assert_close(inclusive["net_wh"], 60.0 * 5.0 / 3600.0, tol=1e-12)
    assert_close(inclusive["coverage"], 1.0, tol=1e-12)
    assert inclusive["gap_count"] == 0

    excluded = h.integrate_power_series(
        [(at(0), 60.0), (at(5.000001), 60.0)],
        start=at(0),
        end=at(5.000001),
        max_gap_s=5.0,
    )
    assert excluded["net_wh"] == 0.0
    assert excluded["covered_s"] == 0.0
    assert excluded["gap_count"] == 1
    assert_close(excluded["excluded_gap_s"], 5.000001, tol=1e-9)


def test_zero_crossing_positive_negative_and_net_exact() -> None:
    symmetric = h.integrate_power_series(
        [(at(0), 100.0), (at(10), -100.0)],
        start=at(0),
        end=at(10),
        max_gap_s=10.0,
    )
    triangle_wh = 0.5 * 100.0 * 5.0 / 3600.0
    assert_close(symmetric["positive_wh"], triangle_wh, tol=1e-12)
    assert_close(symmetric["negative_wh"], -triangle_wh, tol=1e-12)
    assert_close(symmetric["net_wh"], 0.0, tol=1e-12)
    assert_close(symmetric["covered_s"], 10.0, tol=1e-9)

    asymmetric = h.integrate_power_series(
        [(at(0), 100.0), (at(8), -300.0)],
        start=at(0),
        end=at(8),
        max_gap_s=8.0,
    )
    positive_ws = 0.5 * 100.0 * 2.0
    negative_ws = -0.5 * 300.0 * 6.0
    assert_close(asymmetric["positive_wh"], positive_ws / 3600.0, tol=1e-12)
    assert_close(asymmetric["negative_wh"], negative_ws / 3600.0, tol=1e-12)
    assert_close(
        asymmetric["net_wh"],
        (positive_ws + negative_ws) / 3600.0,
        tol=1e-12,
    )
    assert_close(
        asymmetric["net_wh"],
        asymmetric["positive_wh"] + asymmetric["negative_wh"],
        tol=1e-15,
    )


def test_irregular_timestamps_and_clipped_window_interpolation() -> None:
    irregular = h.integrate_power_series(
        [(at(0), 0.0), (at(2), 120.0), (at(7), 60.0)],
        start=at(0),
        end=at(7),
        max_gap_s=5.0,
    )
    expected = ((0.0 + 120.0) / 2.0 * 2.0 + (120.0 + 60.0) / 2.0 * 5.0) / 3600.0
    assert_close(irregular["net_wh"], expected, tol=1e-12)
    assert_close(irregular["covered_s"], 7.0, tol=1e-9)

    # Bracketing samples outside [start,end) are used only for linear
    # interpolation at the boundary; no extrapolation occurs.
    clipped = h.integrate_power_series(
        [(at(0), 0.0), (at(10), 100.0)],
        start=at(2),
        end=at(8),
        max_gap_s=20.0,
    )
    # p(2)=20 W, p(8)=80 W, trapezoid over 6 s = 300 Ws.
    assert_close(clipped["net_wh"], 300.0 / 3600.0, tol=1e-12)
    assert_close(clipped["covered_s"], 6.0, tol=1e-9)
    assert_close(clipped["coverage"], 1.0, tol=1e-12)
    assert clipped["excluded_gaps"] == []


def test_uncovered_leading_and_trailing_boundaries() -> None:
    result = h.integrate_power_series(
        [(at(3), 100.0), (at(5), 100.0)],
        start=at(0),
        end=at(10),
        max_gap_s=5.0,
    )
    assert_close(result["net_wh"], 100.0 * 2.0 / 3600.0, tol=1e-12)
    assert_close(result["covered_s"], 2.0, tol=1e-9)
    assert_close(result["uncovered_s"], 8.0, tol=1e-9)
    assert_close(result["coverage"], 0.2, tol=1e-12)
    durations = sorted(item["duration_s"] for item in result["uncovered_intervals"])
    assert_close(durations[0], 3.0, tol=1e-9)
    assert_close(durations[1], 5.0, tol=1e-9)


def test_duplicate_identical_and_conflicting_timestamps_deterministic() -> None:
    identical = h.integrate_power_series(
        [(at(0), 100.0), (at(0), 100.0), (at(10), 100.0)],
        start=at(0),
        end=at(10),
        max_gap_s=10.0,
    )
    assert_close(identical["net_wh"], 100.0 * 10.0 / 3600.0, tol=1e-12)
    assert identical["samples"]["duplicate_identical_collapsed"] == 1
    assert identical["samples"]["duplicate_conflict_count"] == 0

    points = [(at(0), 100.0), (at(5), 100.0), (at(5), 200.0), (at(10), 100.0)]
    rejected = h.integrate_power_series(
        points, start=at(0), end=at(10), max_gap_s=10.0
    )
    # The conflicting timestamp is dropped; remaining endpoints interpolate.
    assert_close(rejected["net_wh"], 100.0 * 10.0 / 3600.0, tol=1e-12)
    assert rejected["samples"]["duplicate_conflict_count"] == 1
    assert rejected["samples"]["duplicate_excluded_count"] == 1
    assert rejected["samples"]["duplicate_conflict_timestamps"] == [at(5).isoformat()]
    assert rejected["policy"]["duplicate_policy"] == "reject"

    last = h.integrate_power_series(
        points,
        start=at(0),
        end=at(10),
        max_gap_s=10.0,
        duplicate_policy="last",
    )
    # 0->5: 100->200 trapezoid 750 Ws; 5->10: 200->100 trapezoid 750 Ws.
    assert_close(last["net_wh"], 1500.0 / 3600.0, tol=1e-12)

    first = h.integrate_power_series(
        points,
        start=at(0),
        end=at(10),
        max_gap_s=10.0,
        duplicate_policy="first",
    )
    assert_close(first["net_wh"], 1000.0 / 3600.0, tol=1e-12)

    mean = h.integrate_power_series(
        points,
        start=at(0),
        end=at(10),
        max_gap_s=10.0,
        duplicate_policy="mean",
    )
    # 150 W at t=5: (100+150)/2*5 + (150+100)/2*5 = 1250 Ws.
    assert_close(mean["net_wh"], 1250.0 / 3600.0, tol=1e-12)

    with pytest.raises(ValueError):
        h.integrate_power_series(points, duplicate_policy="unknown")


def test_missing_timestamps_and_values_are_counted_not_fabricated() -> None:
    result = h.integrate_power_series(
        [
            (at(0), 100.0),
            (None, 100.0),
            ("not-a-timestamp", 100.0),
            (at(5), None),
            (at(5), float("nan")),
            (at(10), 100.0),
        ],
        start=at(0),
        end=at(10),
        max_gap_s=10.0,
    )
    assert_close(result["net_wh"], 100.0 * 10.0 / 3600.0, tol=1e-12)
    stats = result["samples"]
    assert stats["missing_timestamp_count"] == 1
    assert stats["invalid_timestamp_count"] == 1
    assert stats["invalid_value_count"] == 2
    assert stats["valid_count"] == 2


def test_channel_specific_max_gap_resolution() -> None:
    assert h.resolve_channel_max_gap("battery_reported_power") == 5.0
    assert h.resolve_channel_max_gap("battery_reported_power", 5.0, {"other": 60}) == 5.0
    assert h.resolve_channel_max_gap("pcu_example", 5.0, {"pcu_example": 75.0}) == 75.0
    with pytest.raises(ValueError):
        h.resolve_channel_max_gap("pcu_example", 5.0, {"pcu_example": 0})


def _trial_files_present() -> bool:
    return all(
        (TRIAL_DIR / name).is_file()
        for name in ("trial-monitor.jsonl", "trial-monitor-remote.jsonl")
    )


@pytest.mark.skipif(
    not _trial_files_present(),
    reason="retained dual-PCU trial private evidence bundle not present",
)
def test_reproduce_retained_dual_pcu_trial_with_max_gap_5s() -> None:
    result = h.analyze_trial_directory(TRIAL_DIR, max_gap_s=5.0)
    channels = result["channels"]

    battery = channels["battery_reported_power"]
    assert battery["original"]["wh"] == 24.269615
    assert_close(battery["corrected"]["net_wh"], 23.54583211111111, tol=1e-6)
    assert_close(battery["corrected"]["covered_s"], 847.649956, tol=1e-4)
    assert_close(battery["corrected"]["coverage"], 0.970150413, tol=1e-6)
    assert battery["corrected"]["gap_count"] == 2
    assert_close(battery["corrected"]["max_gap_s"], 20.101395, tol=1e-6)
    assert_close(battery["corrected"]["excluded_gap_s"], 26.080493, tol=1e-6)
    assert_close(battery["corrected"]["uncovered_s"], 0.0, tol=1e-6)
    gap_durations = sorted(
        gap["duration_s"] for gap in battery["corrected"]["excluded_gaps"]
    )
    assert_close(gap_durations[0], 5.979098, tol=1e-6)
    assert_close(gap_durations[1], 20.101395, tol=1e-6)
    assert_close(
        battery["difference"]["corrected_minus_original_net_wh"],
        -0.7237828888888913,
        tol=1e-6,
    )

    expectations = {
        "battery_vi": 24.475053889549145,
        "inverter_active_power_total": -17.67624958888889,
        "pcc_active_power_total": -35.24664827083333,
        "load_active_power_total": 55.008403875,
        "pv_total_w": 0.0,
    }
    for channel, corrected_wh in expectations.items():
        entry = channels[channel]
        assert_close(entry["corrected"]["net_wh"], corrected_wh, tol=1e-6)
        assert entry["corrected"]["gap_count"] == 2
        assert entry["corrected"]["coverage"] < 1.0
        assert entry["corrected"]["excluded_gap_s"] > 5.0

    # Directional signs remain unchanged; the corrected residual stays
    # quantization-scale rather than implying an efficiency correction.
    assert battery["corrected"]["negative_wh"] == 0.0
    assert channels["inverter_active_power_total"]["corrected"]["positive_wh"] == 0.0
    assert channels["pcc_active_power_total"]["corrected"]["positive_wh"] == 0.0
    residual = (
        battery["corrected"]["net_wh"]
        - channels["battery_vi"]["corrected"]["net_wh"]
    )
    assert_close(residual, -0.929221778437, tol=1e-6)
    assert result["read_only_evidence"] is True
    assert result["physical_control"] is False


def test_cli_refuses_output_inside_preserved_private_evidence(tmp_path) -> None:
    evidence = tmp_path / ".private-evidence" / "trial"
    evidence.mkdir(parents=True)
    protected = tmp_path / ".private-evidence" / "result.json"
    with pytest.raises(SystemExit, match="refusing to write output"):
        h.main([
            "--trial-dir", str(evidence),
            "--output", str(protected),
        ])
    assert not protected.exists()
    # Also refuse output directly inside the supplied trial directory even
    # when it is not under a .private-evidence path.
    plain = tmp_path / "plain-trial"
    plain.mkdir()
    with pytest.raises(SystemExit, match="refusing to write output"):
        h.main(["--trial-dir", str(plain), "--output", str(plain / "out.json")])
    assert not (plain / "out.json").exists()
