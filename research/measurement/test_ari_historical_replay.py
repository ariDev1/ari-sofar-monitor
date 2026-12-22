#!/usr/bin/env python3
"""Synthetic offline checks for analyze_ari_historical_replay.py."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_ari_historical_replay as a  # noqa: E402

UTC = timezone.utc


def test_windows_preserve_missingness_and_partial_minute():
    start = datetime(2026, 12, 22, 14, 0, 0, tzinfo=UTC)
    rows = []
    for second, battery, pcc in (
            (1.0, 10.0, -50.0), (2.0, None, -50.0),
            (31.0, 10.0, None), (62.0, 10.0, -50.0),
            (125.0, 10.0, -50.0)):
        stamp = start + timedelta(seconds=second)
        rows.append({
            "time": stamp, "cycle_id": f"c{second}",
            "vals": {
                "battery1_power": battery,
                "inverter_active_power_total": 0.0,
                "pcc_active_power_total": pcc,
            },
            "raw": {},
        })
    windows = a._stage_windows(
        rows, start, None,
        {"battery1_power": 10.0, "inverter_active_power_total": 0.0,
         "pcc_active_power_total": -50.0}, 130.0)
    assert windows["initial_response"]["available"] is True
    assert windows["initial_response"]["first_fresh_response_s"] == 1.0
    assert windows["settling"]["settled_after_s"] == 1.0
    assert windows["first_30s"]["available"] is True
    assert windows["first_60s"]["available"] is True
    assert len(windows["one_minute_intervals"]) == 3
    assert windows["one_minute_intervals"][-1]["partial"] is True
    settled = windows["complete_settled_interval"]["metrics"]
    assert settled["battery1_power"]["n"] == 4
    assert settled["battery1_power"]["missing"] == 1
    assert settled["pcc_active_power_total"]["missing"] == 1


def test_firmware_timing_report_separates_confirmed_and_unproven():
    report = a.FIRMWARE_TIMING
    assert report["static_verified"]["counters_are_pass_counts_not_seconds"] is True
    assert report["static_verified"]["hysteresis_pass_count"] == 500
    assert report["static_verified"]["dwell_pass_count"] == 600
    assert any("pass rate" in item for item in report["unproven"])
    assert "does not reset" in (
        report["static_verified"]["identical_schedule_rewrite_static_effect"])
