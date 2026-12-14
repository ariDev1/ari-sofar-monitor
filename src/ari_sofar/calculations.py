"""Optional calculations kept separate from measured quantities."""
from datetime import datetime
from dataclasses import dataclass
from datetime import timedelta
import math
from typing import Iterable


# Authoritative formula labels for presentation/tooltip transparency. These
# name the calculations implemented below; they never alter results.
FORMULA_APPARENT_POWER = "S = U_RMS × I_RMS"
FORMULA_POWER_FACTOR = "PF = P / S"
FORMULA_NON_ACTIVE_POWER = "N = √(S² − P²)"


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
    """Return P/S for positive S; preserve unexpected magnitudes without clamping.

    The ratio is undefined only at S = 0. At P = 0 with S > 0 it is exactly 0;
    that is a calculated result, not a missing measurement. Reported PF values
    from equipment may follow a different sign convention.
    """
    if apparent_power_va_value <= 0:
        return None
    return active_power_w / apparent_power_va_value


def pq_vector_magnitude(active_power_w: float, reactive_power_var: float) -> float:
    """Return sqrt(P^2 + Q^2).

    This is a **P/Q vector magnitude**. It equals total RMS apparent power only
    under the applicable sinusoidal waveform, aggregation and measurement-point
    assumptions; it must not be labelled apparent power by itself.
    """
    return math.hypot(active_power_w, reactive_power_var)


@dataclass(frozen=True)
class NonActivePower:
    """Unsigned non-active magnitude in VA; never a capacitive/inductive statement."""
    value: float | None
    assumption: str
    p_exceeds_s: bool


def non_active_power_var(voltage_v: float, current_a: float, active_power_w: float, *,
                         voltage_location: str, current_location: str) -> NonActivePower:
    """N = sqrt((U*I)^2 - P^2) from co-located, same-block evidence.

    No sign is assigned. The magnitude includes distortion and therefore is not
    interchangeable with a fundamental reactive-power reading. If |P| exceeds
    U*I the triangle is inconsistent; the value is withheld, not clamped.
    """
    apparent = apparent_power_va(voltage_v, current_a,
                                 voltage_location=voltage_location,
                                 current_location=current_location)
    assumption = ("N = sqrt((U*I)^2 - P^2); same-block co-located U, I and P; "
                  "magnitude only; sign unresolved; distortion included")
    if active_power_w * active_power_w > apparent * apparent:
        return NonActivePower(None, assumption, True)
    return NonActivePower(math.sqrt(max(0.0, apparent * apparent -
                                         active_power_w * active_power_w)),
                          assumption, False)


def pv_interface_total_power(power_values_w: Iterable[float]) -> float:
    """Sum PV-interface power channels; does not assert solar origin."""
    return sum(power_values_w)


@dataclass(frozen=True)
class EnergyIntegration:
    positive_kwh: float
    negative_kwh: float
    net_kwh: float
    coverage_seconds: float
    total_seconds: float
    coverage_fraction: float | None
    missing_intervals: tuple[tuple[datetime, datetime], ...]
    max_interval: timedelta
    excluded_intervals: tuple[tuple[datetime, datetime, str], ...] = ()


@dataclass(frozen=True)
class PowerFactorAssessment:
    value: float | None
    assumption: str
    outside_unit_interval: bool


def assess_signed_power_factor(active_power_w: float,
                               apparent_power_va_value: float) -> PowerFactorAssessment:
    """Assess P/S without clamping; |P/S|>1 is preserved and explicitly flagged."""
    assumption = "P and S are co-located and time-aligned; apparent power is positive"
    value = (active_power_w / apparent_power_va_value
             if apparent_power_va_value > 0 else None)
    return PowerFactorAssessment(value, assumption,
                                 value is not None and abs(value) > 1)


def integrate_signed_energy(samples: Iterable[tuple[datetime, float]], *,
                              max_interval: timedelta,
                              failures: Iterable[tuple[datetime, str]] = (),
                              requested_start: datetime | None = None,
                              requested_end: datetime | None = None) -> EnergyIntegration | None:
    """Integrate only adjacent observations no farther apart than max_interval.

    Linear interpolation is an explicit assumption within covered intervals. Zero
    crossings split positive and negative energy exactly; acquired powers are untouched.
    """
    if max_interval <= timedelta(0):
        raise ValueError("max_interval must be strictly positive")
    points = list(samples)
    known_failures = sorted(failures, key=lambda failure: failure[0])
    if (requested_start is None) != (requested_end is None):
        raise ValueError("Both requested bounds must be provided")
    if requested_start is not None and requested_start >= requested_end:
        raise ValueError("Requested interval must have positive duration")
    if requested_start is not None and any(
            at < requested_start or at > requested_end for at, _ in points):
        raise ValueError("Samples must be inside requested interval")
    if len(points) < 2 and requested_start is None:
        return None
    positive = negative = covered = total = 0.0
    missing = []
    excluded = []
    if requested_start is not None:
        total = (requested_end - requested_start).total_seconds()
        if not points:
            missing.append((requested_start, requested_end))
            excluded.append((requested_start, requested_end, "no_observations"))
        elif requested_start < points[0][0]:
            boundary = min(points[0][0], requested_end)
            missing.append((requested_start, boundary))
            excluded.append((requested_start, boundary, "missing_leading"))
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        seconds = (t1 - t0).total_seconds()
        if seconds < 0:
            raise ValueError("Sample timestamps must be nondecreasing")
        if requested_start is None:
            total += seconds
        if seconds == 0:
            continue
        reasons = [reason for at, reason in known_failures if t0 < at < t1]
        if t1 - t0 > max_interval:
            missing.append((t0, t1))
            excluded.append((t0, t1, "timestamp_gap"))
            continue
        if reasons:
            missing.append((t0, t1))
            excluded.append((t0, t1, "acquisition_failure: " + ", ".join(reasons)))
            continue
        covered += seconds
        if p0 >= 0 and p1 >= 0:
            positive += (p0 + p1) * 0.5 * seconds / 3_600_000
        elif p0 <= 0 and p1 <= 0:
            negative += (p0 + p1) * 0.5 * seconds / 3_600_000
        else:
            # The zero-crossing time is linear in measured endpoint values.
            frac = abs(p0) / (abs(p0) + abs(p1))
            first_seconds = seconds * frac
            second_seconds = seconds - first_seconds
            if p0 > 0:
                positive += 0.5 * p0 * first_seconds / 3_600_000
                negative -= 0.5 * abs(p1) * second_seconds / 3_600_000
            else:
                negative -= 0.5 * abs(p0) * first_seconds / 3_600_000
                positive += 0.5 * p1 * second_seconds / 3_600_000
    if requested_end is not None and points and points[-1][0] < requested_end:
        boundary = max(points[-1][0], requested_start)
        if boundary < requested_end:
            missing.append((boundary, requested_end))
            excluded.append((boundary, requested_end, "missing_trailing"))
    return EnergyIntegration(positive, negative, positive + negative, covered, total,
                             covered / total if total else None, tuple(missing), max_interval,
                             tuple(excluded))


def signed_energy_kwh(samples: Iterable[tuple[datetime, float]], *,
                      max_interval: timedelta = timedelta(seconds=2)) -> float | None:
    """Compatibility helper returning net kWh with an explicit default gap limit."""
    result = integrate_signed_energy(samples, max_interval=max_interval)
    return result.net_kwh if result else None
