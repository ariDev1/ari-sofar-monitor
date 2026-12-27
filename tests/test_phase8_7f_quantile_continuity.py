"""Phase 8.7F bounded percentile continuity regression (AUD-24)."""
from __future__ import annotations

from ari_sofar.acceptance import _QuantileTracker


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
