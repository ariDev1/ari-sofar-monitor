from datetime import datetime, timedelta, timezone
import pytest
from ari_sofar.calculations import (
    apparent_power_va, phase_power_sum, pv_interface_total_power,
    signed_energy_kwh, signed_power_factor, total_power_difference,
)


def test_signed_energy_uses_elapsed_time():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert signed_energy_kwh([(t0, -1000), (t0 + timedelta(seconds=3600), -1000)]) == -1
    assert signed_energy_kwh([(t0, 1000), (t0 + timedelta(seconds=3600), -1000)]) == 0


def test_nonmonotonic_times_rejected():
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        signed_energy_kwh([(t0, 1), (t0 - timedelta(seconds=1), 1)])


def test_calculated_power_quantities_are_separate_and_signed():
    total = phase_power_sum([100, -60, -20])
    assert total == 20
    assert total_power_difference(total, 10) == 10
    apparent = apparent_power_va(230, 2, voltage_location="inverter L1",
                                 current_location="inverter L1")
    assert apparent == 460
    assert signed_power_factor(-100, apparent) == pytest.approx(-100 / 460)
    assert signed_power_factor(1, 0) is None
    assert pv_interface_total_power([10, 20]) == 30


def test_apparent_power_rejects_mismatched_locations():
    with pytest.raises(ValueError):
        apparent_power_va(230, 2, voltage_location="inverter L1",
                          current_location="PCC L1")
