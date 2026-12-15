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
FORMULA_ESTIMATED_REACTIVE_POWER = "|Q|_est ≈ √(S² − P²)"
FORMULA_PCC_VOLTAGE_ESTIMATE = "U_PCC_est ≈ U_INV"
FORMULA_PCC_APPARENT_POWER = "S_PCC_est = U_PCC_est × I_PCC"
FORMULA_PCC_APPARENT_POWER_DIRECT = "S_PCC = U_PCC × I_PCC"
FORMULA_PCC_POWER_FACTOR = "PF_PCC_est = P_PCC / S_PCC_est"
FORMULA_PCC_POWER_FACTOR_DIRECT = "PF_PCC = P_PCC / S_PCC"
FORMULA_PCC_NON_ACTIVE = "N_PCC_est = √(S_PCC_est² − P_PCC²)"
FORMULA_PCC_NON_ACTIVE_DIRECT = "N_PCC = √(S_PCC² − P_PCC²)"
FORMULA_PCC_ESTIMATED_REACTIVE_POWER = "|Q_PCC|_est ≈ N_PCC_est"
CALCULATION_VERSION = "ari-sofar-calculations/0.8.3.1"
ESTIMATED_REACTIVE_POWER_ASSUMPTION = (
    "Sinusoidal approximation: assumes sufficiently sinusoidal voltage and "
    "current. Under nonsinusoidal conditions nonactive power magnitude N may "
    "include distortion and other non-fundamental contributions and is not "
    "universally equivalent to fundamental reactive power. Magnitude only; "
    "reactive-power direction is unresolved.")
PCC_VOLTAGE_ESTIMATE_ASSUMPTION = (
    "Experimental approximation U_PCC,phase_est ≈ U_INV,phase: assumes the "
    "inverter and PCC are connected to the same synchronized grid-connected "
    "electrical network, phase identity/assignment is established, and the "
    "voltage difference due to cable/grid impedance, local load current, "
    "operating condition, averaging intervals or measurement accuracy is "
    "sufficiently small. Not validated for all operating conditions or "
    "EPS/off-grid operation; magnitude only, phase displacement not measured.")
EXPERIMENTAL_ELIGIBILITY = "experimental_not_validated"
EXPERIMENTAL_CALCULATION_ELIGIBILITY = "experimental_calculation_not_validated"


def is_finite_number(value) -> bool:
    """True only for an actual finite real number (never bool or text)."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def valid_rms_values(voltage_v, current_a) -> bool:
    """Existing RMS arithmetic inputs: finite, non-bool and non-negative U/I.

    Zero RMS is a legitimate measured zero and preserves the existing S/N
    calculations; negative, missing or non-finite RMS evidence is withheld.
    """
    return (is_finite_number(voltage_v) and is_finite_number(current_a)
            and voltage_v >= 0 and current_a >= 0)


def positive_rms_values(voltage_v, current_a) -> bool:
    """Experimental estimates require usable strictly positive RMS evidence."""
    return valid_rms_values(voltage_v, current_a) and voltage_v > 0 and current_a > 0


def experimental_pcc_voltage_estimate(voltage_v) -> float | None:
    """Return the unchanged inverter phase voltage or withhold an invalid RMS."""
    return voltage_v if is_finite_number(voltage_v) and voltage_v > 0 else None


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
    if not is_finite_number(active_power_w) or not is_finite_number(apparent_power_va_value):
        return None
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
    withheld_reason: str | None = None


def non_active_power_var(voltage_v: float, current_a: float, active_power_w: float, *,
                         voltage_location: str, current_location: str) -> NonActivePower:
    """N = sqrt((U*I)^2 - P^2) from co-located, same-block evidence.

    No sign is assigned. The magnitude includes distortion and therefore is not
    interchangeable with a fundamental reactive-power reading. If |P| exceeds
    U*I the triangle is inconsistent; the value is withheld, not clamped.
    Zero RMS is a legitimate measured zero (S=0/N=0 when P=0); negative or
    non-finite RMS/power inputs are withheld. Strictly positive RMS is instead
    required by ``estimated_reactive_power_var``.
    """
    if not voltage_location or voltage_location != current_location:
        raise ValueError("Voltage and current must refer to the same measurement location")
    assumption = ("N = sqrt((U*I)^2 - P^2); same-block co-located U, I and P; "
                  "magnitude only; sign unresolved; distortion included")
    if not valid_rms_values(voltage_v, current_a) or not is_finite_number(active_power_w):
        return NonActivePower(None, assumption, False,
                              "invalid_or_nonfinite_rms_or_power")
    apparent = voltage_v * current_a
    if active_power_w * active_power_w > apparent * apparent:
        return NonActivePower(None, assumption, True, "p_exceeds_u_times_i")
    return NonActivePower(math.sqrt(max(0.0, apparent * apparent -
                                         active_power_w * active_power_w)),
                          assumption, False)


def estimated_reactive_power_var(voltage_v: float, current_a: float,
                                 active_power_w: float, *,
                                 voltage_location: str,
                                 current_location: str) -> NonActivePower:
    """Unsigned estimated reactive power magnitude in var.

    Reuses the non-active magnitude calculation result with a distinct
    sinusoidal-approximation interpretation. It is never a signed Q and does
    not replace N (expressed in VA).
    """
    if not positive_rms_values(voltage_v, current_a) or not is_finite_number(active_power_w):
        return NonActivePower(None, ESTIMATED_REACTIVE_POWER_ASSUMPTION,
                              False, "zero_or_invalid_rms_for_estimate")
    non_active = non_active_power_var(
        voltage_v, current_a, active_power_w,
        voltage_location=voltage_location,
        current_location=current_location)
    return NonActivePower(non_active.value,
                          ESTIMATED_REACTIVE_POWER_ASSUMPTION,
                          non_active.p_exceeds_s,
                          non_active.withheld_reason)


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
