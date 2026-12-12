from datetime import datetime, timedelta, timezone
import math
import pytest
from ari_sofar.calculations import (
    apparent_power_va, assess_signed_power_factor, integrate_signed_energy,
    non_active_power_var, phase_power_sum, pq_vector_magnitude,
    pv_interface_total_power, signed_energy_kwh, signed_power_factor,
    total_power_difference,
)


def test_signed_energy_uses_elapsed_time():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert signed_energy_kwh([(t0, -1000), (t0 + timedelta(seconds=3600), -1000)],
                             max_interval=timedelta(hours=1)) == -1
    assert signed_energy_kwh([(t0, 1000), (t0 + timedelta(seconds=3600), -1000)],
                             max_interval=timedelta(hours=1)) == 0


def test_nonmonotonic_times_rejected():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        signed_energy_kwh([(t0, 1), (t0 - timedelta(seconds=1), 1)])


def test_energy_integration_reports_gap_without_bridging():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = integrate_signed_energy([
        (t0, 1000), (t0 + timedelta(seconds=1), 1000),
        (t0 + timedelta(seconds=20), -1000),
    ], max_interval=timedelta(seconds=2))
    assert result.positive_kwh == 1000 / 3_600_000
    assert result.negative_kwh == 0
    assert result.net_kwh == result.positive_kwh
    assert result.coverage_seconds == 1
    assert result.missing_intervals == ((t0 + timedelta(seconds=1),
                                         t0 + timedelta(seconds=20)),)


def test_energy_zero_crossing_splits_positive_and_negative():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = integrate_signed_energy([
        (t0, 1000), (t0 + timedelta(seconds=2), -1000)
    ], max_interval=timedelta(seconds=2))
    assert result.positive_kwh == pytest.approx(500 / 3_600_000)
    assert result.negative_kwh == pytest.approx(-500 / 3_600_000)
    assert result.net_kwh == pytest.approx(0)


def test_energy_coverage_uses_requested_bounds_without_extrapolation():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    sample = lambda seconds, power: (t0 + timedelta(seconds=seconds), power)
    result = integrate_signed_energy(
        [sample(10, -1000), sample(11, -1000), sample(15, 1000),
         sample(18, 1000), sample(19, 1000)],
        max_interval=timedelta(seconds=2), requested_start=t0,
        requested_end=t0 + timedelta(seconds=20))
    assert result.total_seconds == 20
    assert result.coverage_seconds == 2
    assert result.coverage_fraction == .1
    assert [r[2] for r in result.excluded_intervals] == [
        "missing_leading", "timestamp_gap", "timestamp_gap", "missing_trailing"]
    empty = integrate_signed_energy([], max_interval=timedelta(seconds=2),
        requested_start=t0, requested_end=t0 + timedelta(seconds=20))
    assert empty.coverage_seconds == 0
    assert empty.coverage_fraction == 0
    assert empty.excluded_intervals == ((t0, t0 + timedelta(seconds=20), "no_observations"),)


def test_energy_complete_requested_interval_and_failure_are_independent():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    points = [(t0, 1000), (t0 + timedelta(seconds=1), -1000),
              (t0 + timedelta(seconds=2), -1000)]
    complete = integrate_signed_energy(points, max_interval=timedelta(seconds=2),
        requested_start=t0, requested_end=t0 + timedelta(seconds=2))
    assert complete.coverage_fraction == 1
    assert complete.positive_kwh > 0 and complete.negative_kwh < 0
    failed = integrate_signed_energy(points, max_interval=timedelta(seconds=2),
        failures=[(t0 + timedelta(milliseconds=500), "communication_error")],
        requested_start=t0, requested_end=t0 + timedelta(seconds=2))
    assert failed.coverage_fraction == .5
    assert failed.excluded_intervals[0][2].startswith("acquisition_failure")
    assert failed.negative_kwh < 0 and failed.positive_kwh == 0


def test_calculated_power_quantities_are_separate_and_signed():
    total = phase_power_sum([100, -60, -20])
    assert total == 20
    assert total_power_difference(total, 10) == 10
    apparent = apparent_power_va(230, 2, voltage_location="inverter L1",
                                 current_location="inverter L1")
    assert apparent == 460
    assert signed_power_factor(-100, apparent) == pytest.approx(-100 / 460)
    # PF is undefined only at S = 0; at P = 0 with S > 0 it is exactly zero.
    assert signed_power_factor(1, 0) is None
    assert signed_power_factor(0, apparent) == 0
    assert assess_signed_power_factor(0, apparent).value == 0
    unusual = assess_signed_power_factor(12, 10)
    assert unusual.value == 1.2
    assert unusual.outside_unit_interval
    assert "co-located" in unusual.assumption
    assert pv_interface_total_power([10, 20]) == 30


def test_pq_vector_magnitude_is_not_labelled_apparent_power():
    assert pq_vector_magnitude(30, 40) == 50
    assert pq_vector_magnitude(-30, -40) == 50
    assert "vector magnitude" in pq_vector_magnitude.__doc__


def test_apparent_power_rejects_mismatched_locations():
    with pytest.raises(ValueError):
        apparent_power_va(230, 2, voltage_location="inverter L1",
                          current_location="PCC L1")


def test_non_active_power_is_unsigned_and_withheld_when_triangle_is_inconsistent():
    n = non_active_power_var(230, 2, 300, voltage_location="inverter L1",
                             current_location="inverter L1")
    assert n.value == pytest.approx(math.sqrt(460 ** 2 - 300 ** 2))
    assert not n.p_exceeds_s
    assert "sign unresolved" in n.assumption
    assert "distortion included" in n.assumption
    bad = non_active_power_var(230, 2, 500, voltage_location="inverter L1",
                               current_location="inverter L1")
    assert bad.value is None and bad.p_exceeds_s  # withheld, never clamped
    with pytest.raises(ValueError):
        non_active_power_var(230, 2, 100, voltage_location="inverter L1",
                             current_location="PCC L1")
