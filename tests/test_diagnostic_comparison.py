"""Offline tests for the timestamp-aligned diagnostic comparison tool."""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "diagnostic_comparison", ROOT / "tools/diagnostic_comparison.py")
comparison = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(comparison)

BASE = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)


def test_nearest_observation_accepts_only_within_tolerance():
    times = [BASE, BASE + timedelta(seconds=10)]
    values = [1.0, 2.0]
    assert comparison.nearest_observation(times, values, BASE + timedelta(seconds=1), 2) == (0, -1.0)
    assert comparison.nearest_observation(times, values, BASE + timedelta(seconds=9), 2) == (1, 1.0)
    assert comparison.nearest_observation(times, values, BASE + timedelta(seconds=5), 2) is None
    assert comparison.nearest_observation([], [], BASE, 2) is None


def test_pearson_and_linear_fit():
    xs = [1.0, 2.0, 3.0, 4.0]
    ys = [2.0, 4.0, 6.0, 8.0]
    assert comparison.pearson(xs, ys) == pytest.approx(1.0)
    assert comparison.pearson(xs, [8.0, 6.0, 4.0, 2.0]) == pytest.approx(-1.0)
    assert comparison.pearson([1, 1, 1], [1, 2, 3]) is None
    assert comparison.pearson([1, 2], [1, 2]) is None
    fit = comparison.linear_fit(xs, ys)
    assert fit["slope"] == pytest.approx(2.0)
    assert fit["intercept"] == pytest.approx(0.0)
    assert comparison.linear_fit([1, 1], [1, 2]) is None


def test_counter_increments_separate_resets_rollovers_and_gaps():
    rows = comparison.counter_increments([
        (BASE, 100), (BASE + timedelta(seconds=60), 110),
        (BASE + timedelta(seconds=120), 105),      # reset or rollover
        (BASE + timedelta(seconds=180), 105),      # no change is valid
        (BASE + timedelta(seconds=2000), 140),     # coverage gap
    ], maximum_gap_s=900)
    assert [row["state"] for row in rows] == [
        "increment", "reset_or_rollover", "increment", "missing_coverage"]
    assert rows[0]["counter_delta"] == 10
    assert rows[2]["counter_delta"] == 0


def test_integrate_power_uses_actual_samples_and_splits_gaps():
    points = [(BASE, 1000.0), (BASE + timedelta(seconds=1), 1000.0),
              (BASE + timedelta(seconds=2), 1000.0)]
    result = comparison.integrate_power(points, BASE, BASE + timedelta(seconds=2))
    assert result["state"] == "integrated"
    assert result["energy_j"] == pytest.approx(2000.0)
    gapped = comparison.integrate_power(
        points + [(BASE + timedelta(seconds=100), 1000.0)],
        BASE, BASE + timedelta(seconds=100), maximum_gap_s=10)
    assert gapped["gaps"] and gapped["segments"] == 2
    assert comparison.integrate_power(points[:1], BASE, BASE)["state"] == "insufficient_samples"


def test_diagnostic_field_series_reads_provenance(tmp_path):
    store = Store(tmp_path / "comparison.sqlite")
    when = BASE.isoformat()
    store.begin_auxiliary("snapshot-bms", "inverter_test", "diagnostics_bms",
                          when, "sofar_g3_aux_122_research", "0.5.0-candidate6",
                          "ari-sofar-diagnostics/0.1.0")
    block_id = store.add_auxiliary_block(
        "snapshot-bms", "bms_realtime",
        BlockResult("bms_realtime", 0x900E, 8, BASE, BASE, 1,
                    (910, 526, 0, 22, 91, 100, 0, 0), "success"))
    store.add_auxiliary_value(block_id, {
        "block": "bms_realtime", "address": 0x900E, "count": 8, "kind": "bms",
        "fields": {
            "bms_realtime_capacity": {
                "parameter_id": "bms_realtime_capacity", "address": 0x900E,
                "value": 910, "unit": "%", "raw_words": [910], "scale": 1,
                "data_type": "U16", "semantic_status": "documented_unverified"},
            "bms_soc": {
                "parameter_id": "bms_soc", "address": 0x9012, "value": 91,
                "unit": "%", "raw_words": [91], "scale": 1, "data_type": "U16",
                "semantic_status": "documented_unverified"},
        },
    }, "diagnostic_block", "extended_diagnostics/bms",
        "documented_unverified", "synthetic", "ari-sofar-diagnostics/0.1.0")
    store.finish_auxiliary("snapshot-bms", when, status="completed")
    with comparison.connect(tmp_path / "comparison.sqlite") as db:
        series = comparison.field_series(db, "inverter_test", "bms_soc",
                                         "0000", "9999")
        assert len(series) == 1
        entry = series[0]
        assert entry["value"] == 91 and entry["unit"] == "%"
        assert entry["raw_words"] == [91] and entry["address"] == 0x9012
        assert entry["snapshot_id"] == "snapshot-bms"
        assert entry["snapshot_status"] == "completed"
        assert entry["catalogue"] == "sofar_g3_aux_122_research@0.5.0-candidate6"
    store.close()
