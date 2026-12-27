"""Phase 8.7F bounded percentile continuity regression (AUD-24)."""
from __future__ import annotations

import math

from ari_sofar.acceptance import _QuantileTracker


def _exact_percentile(values: list[float], fraction: float) -> float:
    """Independent nearest-rank exact reference (same contract as _percentile)."""
    ordered = sorted(values)
    index = min(
        len(ordered) - 1,
        max(0, int(math.ceil(float(fraction) * len(ordered))) - 1))
    return round(float(ordered[index]), 3)


def _mixed_threshold_distributions() -> dict[str, list[float]]:
    # 4097 samples: p95 rank is 3893, the first value above 250 ms. Most
    # samples sit exactly at 250.0, so an averaged histogram bucket reports
    # 250.0 and falsely accepts while the exact p95 is 250.001.
    dilution = [250.0] * 3892 + [250.001] * 205
    boundary_below = [249.9] * 3892 + [249.999] * 205
    crossing = (
        [249.4] * 1800 + [249.95] * 2000 +
        [250.05] * 100 + [250.6] * 197)
    mixed_bands = (
        [249.2] * 1200 + [249.8] * 2000 + [250.2] * 400 +
        [250.7] * 300 + [251.4] * 197)
    return {
        "dilution_above_threshold": dilution,
        "boundary_below_threshold": boundary_below,
        "threshold_crossing": crossing,
        "mixed_bands_near_threshold": mixed_bands,
    }


def test_aud24_mixed_distributions_never_false_accept_near_threshold():
    threshold = 250.0
    for name, values in _mixed_threshold_distributions().items():
        tracker = _QuantileTracker()
        for value in values:
            tracker.add(value)
        streamed = tracker.percentile(0.95)
        exact = _exact_percentile(values, 0.95)
        assert streamed is not None
        # Conservative streaming estimate: never below the independent exact
        # reference, so it cannot accept when the exact percentile rejects.
        assert streamed >= exact, (name, exact, streamed)
        if exact > threshold:
            assert streamed > threshold, (name, exact, streamed)
        # Streaming acceptance decision must never accept while exact rejects.
        if exact > threshold:
            assert not (streamed <= threshold), (name, exact, streamed)


def test_aud24_mixed_distributions_across_percentiles_are_conservative():
    for name, values in _mixed_threshold_distributions().items():
        tracker = _QuantileTracker()
        for value in values:
            tracker.add(value)
        for fraction in (0.50, 0.90, 0.95, 0.99):
            streamed = tracker.percentile(fraction)
            exact = _exact_percentile(values, fraction)
            assert streamed is not None
            assert streamed >= exact, (name, fraction, exact, streamed)
            assert streamed - exact < 1.0, (name, fraction, exact, streamed)


def test_aud24_histogram_storage_remains_bounded():
    tracker = _QuantileTracker()
    for index in range(tracker.EXACT_LIMIT + 5000):
        tracker.add(100.0 + (index % 1000) / 1000.0)
    assert tracker._exact == []
    assert len(tracker._buckets) == tracker.MAX_BUCKET_MS + 1
    assert len(tracker._bucket_max) == tracker.MAX_BUCKET_MS + 1
    assert tracker.count == tracker.EXACT_LIMIT + 5000


def test_aud24_histogram_transition_matches_exact_for_constant_values():
    for value in (0.0, 5.0, 12.25, 99.9):
        tracker = _QuantileTracker()
        for _ in range(tracker.EXACT_LIMIT):
            tracker.add(value)
        exact = {
            fraction: tracker.percentile(fraction)
            for fraction in (0.50, 0.95, 0.99)
        }
        tracker.add(value)
        assert tracker.count == tracker.EXACT_LIMIT + 1
        histogram = {
            fraction: tracker.percentile(fraction)
            for fraction in (0.50, 0.95, 0.99)
        }
        assert histogram == exact == {
            0.50: round(value, 3),
            0.95: round(value, 3),
            0.99: round(value, 3),
        }, (value, exact, histogram)


def test_aud24_histogram_transition_has_no_one_millisecond_ceiling_jump():
    tracker = _QuantileTracker()
    for _ in range(tracker.EXACT_LIMIT):
        tracker.add(4.0)
    before = tracker.percentile(0.95)
    tracker.add(4.0)
    after = tracker.percentile(0.95)
    # The previous histogram implementation returned index + 1 (5.0 here).
    assert before == after == 4.0
    assert after < 5.0


def test_aud24_histogram_mixed_values_stay_within_bucket_resolution():
    tracker = _QuantileTracker()
    base = [1.1, 1.9, 2.2, 2.8, 3.4, 4.6, 5.25]
    for index in range(tracker.EXACT_LIMIT):
        tracker.add(base[index % len(base)])
    before = {
        fraction: tracker.percentile(fraction)
        for fraction in (0.50, 0.95, 0.99)
    }
    tracker.add(base[0])
    after = {
        fraction: tracker.percentile(fraction)
        for fraction in (0.50, 0.95, 0.99)
    }
    for fraction in (0.50, 0.95, 0.99):
        assert abs(after[fraction] - before[fraction]) <= 1.0, (
            fraction, before, after)
