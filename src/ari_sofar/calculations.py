"""Optional calculations kept separate from measured quantities."""
from datetime import datetime
from typing import Iterable


def phase_power_sum(phase_powers_w: Iterable[float]) -> float:
    """Sum supplied phase active powers without reconciling against a total."""
    return sum(phase_powers_w)


def total_power_difference(phase_sum_w: float, reported_total_w: float) -> float:
    """Return phase sum minus the independently reported total."""
    return phase_sum_w - reported_total_w


def apparent_power_va(voltage_v: float, current_a: float, *,
                      voltage_location: str, current_location: str) -> float:
    """Calculate U*I only when voltage and current share an explicitly named location."""
    if not voltage_location or voltage_location != current_location:
        raise ValueError("Voltage and current must refer to the same measurement location")
    return voltage_v * current_a


def signed_power_factor(active_power_w: float, apparent_power_va_value: float) -> float | None:
    """Return P/S for positive S, preserving the active-power sign."""
    if apparent_power_va_value <= 0:
        return None
    return active_power_w / apparent_power_va_value


def pv_interface_total_power(power_values_w: Iterable[float]) -> float:
    """Sum PV-interface power channels; does not assert solar origin."""
    return sum(power_values_w)


def signed_energy_kwh(samples: Iterable[tuple[datetime, float]]) -> float | None:
    """Trapezoidally integrate signed power samples using actual elapsed seconds."""
    points = list(samples)
    if len(points) < 2:
        return None
    energy = 0.0
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        seconds = (t1 - t0).total_seconds()
        if seconds < 0:
            raise ValueError("Sample timestamps must be nondecreasing")
        energy += (p0 + p1) * 0.5 * seconds / 3_600_000
    return energy
