"""Pure phase-aware electrical analysis and validation helpers."""
from __future__ import annotations

from typing import Any, Mapping

from .models import (Measurement, MeasurementFrame, finite_number, iso_now,
                     parse_timestamp, utc_now)
from .normalize import NORMALIZED_FIELDS, NON_NUMERIC_FIELDS, normalize_channels

PHASES = ("l1", "l2", "l3")


def analyze_phase_powers(l1_w, l2_w, l3_w, *,
                         noise_threshold_w: float = 10.0) -> dict[str, Any]:
    """Descriptive phase active-power analysis in normalized sign convention.

    Positive phase P = import from grid; negative = export to grid. The
    cancellation indicator is a descriptive ratio, not efficiency or proof of
    energy generation. Missing/non-finite inputs return explicit unavailable
    status with null metrics, never zeros.
    """
    values = (l1_w, l2_w, l3_w)
    if not finite_number(noise_threshold_w) or noise_threshold_w < 0:
        raise ValueError("noise_threshold_w must be a finite non-negative number")
    if any(not finite_number(value) for value in values):
        return {
            "status": "unavailable",
            "reason": "one or more PCC phase active powers are missing/invalid",
            "noise_threshold_w": noise_threshold_w,
            "phase_powers_w": {"l1": l1_w, "l2": l2_w, "l3": l3_w},
            "p_total_w": None, "p_import_w": None, "p_export_w": None,
            "p_absolute_w": None, "p_opposing_w": None,
            "p_phase_spread_w": None, "phase_cancellation": None,
            "cancellation_available": False,
            "cancellation_status": "unavailable",
            "simultaneous_import_export": None,
        }
    p1, p2, p3 = (float(value) for value in values)
    total = p1 + p2 + p3
    p_import = sum(max(value, 0.0) for value in (p1, p2, p3))
    p_export = sum(max(-value, 0.0) for value in (p1, p2, p3))
    absolute = sum(abs(value) for value in (p1, p2, p3))
    opposing = min(p_import, p_export)
    spread = max(p1, p2, p3) - min(p1, p2, p3)
    if absolute > noise_threshold_w:
        cancellation = 1.0 - abs(total) / absolute
        available = True
        status = "available"
    else:
        cancellation = None
        available = False
        status = "unavailable_below_noise_threshold"
    return {
        "status": "ok",
        "noise_threshold_w": noise_threshold_w,
        "phase_powers_w": {"l1": p1, "l2": p2, "l3": p3},
        "p_total_w": total,
        "p_import_w": p_import,
        "p_export_w": p_export,
        "p_absolute_w": absolute,
        "p_opposing_w": opposing,
        "p_phase_spread_w": spread,
        "phase_cancellation": cancellation,
        "cancellation_available": available,
        "cancellation_status": status,
        "simultaneous_import_export": opposing > 0,
        "interpretation": (
            "descriptive signed phase-power ratio; not efficiency or proof of "
            "generation; aggregate PCC power may hide opposing phase flows"),
    }


def analyze_frame_phases(frame: MeasurementFrame, *,
                         noise_threshold_w: float = 10.0) -> dict[str, Any]:
    names = [f"pcc_{phase}_active_power_w" for phase in PHASES]
    values = [frame.usable_value(name) for name in names]
    result = analyze_phase_powers(*values, noise_threshold_w=noise_threshold_w)
    result["measurement_references"] = frame.input_reference(*names)
    result["boundary"] = "PCC phase active power (not inverter terminal power)"
    return result


def _issue(code: str, detail: str = "", **extra) -> dict[str, Any]:
    return {"code": code, "detail": detail, **extra}


def validate_frame(frame: MeasurementFrame, *, max_age_s: float = 5.0,
                   mandatory: tuple[str, ...] = ("pcc_active_power_total_w",),
                   expected_device_id: str | None = None,
                   voltage_limits_v: tuple[float, float] = (50.0, 500.0),
                   current_limits_a: tuple[float, float] = (-500.0, 500.0),
                   battery_voltage_limits_v: tuple[float, float] = (0.0, 1000.0),
                   battery_current_limits_a: tuple[float, float] = (-1000.0, 1000.0),
                   battery_temp_limits_c: tuple[float, float] = (-100.0, 150.0),
                   total_phase_tolerance_w: float = 50.0,
                   freshness_policy=None) -> MeasurementFrame:
    """Validate/normalize a frame in place and compute quality indicators."""
    issues: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    missing_mandatory: list[str] = []
    stale: list[str] = []
    identity_valid = bool(frame.device_id) and (
        expected_device_id is None or frame.device_id == expected_device_id)
    if not frame.device_id:
        errors.append("missing_device_identity")
        issues.append(_issue("missing_device_identity", "device_id is required"))
    elif expected_device_id is not None and frame.device_id != expected_device_id:
        errors.append("identity_mismatch")
        issues.append(_issue("identity_mismatch",
                             f"frame device {frame.device_id!r} != expected {expected_device_id!r}"))

    reference = parse_timestamp(frame.reference_time)
    if reference is None:
        errors.append("invalid_reference_timestamp")
        issues.append(_issue("invalid_reference_timestamp",
                             "reference_time must be timezone-qualified ISO-8601"))
    started = parse_timestamp(frame.cycle_started_at)
    completed = parse_timestamp(frame.cycle_completed_at)
    timestamp_consistent = True
    if frame.cycle_started_at is not None and started is None:
        timestamp_consistent = False
        errors.append("invalid_cycle_started_at")
    if frame.cycle_completed_at is not None and completed is None:
        timestamp_consistent = False
        errors.append("invalid_cycle_completed_at")
    if started and completed and completed < started:
        timestamp_consistent = False
        errors.append("cycle_timestamp_order_invalid")
        issues.append(_issue("cycle_timestamp_order_invalid",
                             "cycle_completed_at precedes cycle_started_at"))
    if not timestamp_consistent:
        issues.append(_issue("inconsistent_timestamps",
                             "cycle timestamps are invalid or out of order"))

    # Validate individual measurements, ages and plausibility.
    for name, measurement in frame.measurements.items():
        if (name not in NON_NUMERIC_FIELDS and
                measurement.quality in ("valid", "derived") and
                not finite_number(measurement.value)):
            measurement.quality = "invalid"
            measurement.value = None
            issues.append(_issue("invalid_numerical_value", name=name))
        if measurement.observed_at is not None:
            observed = parse_timestamp(measurement.observed_at)
            if observed is None:
                measurement.quality = "invalid"
                issues.append(_issue("invalid_measurement_timestamp", name=name))
            else:
                if reference is not None:
                    delta = (reference - observed).total_seconds()
                    measurement.age_s = delta
                    if delta < -1.0:
                        timestamp_consistent = False
                        measurement.quality = "invalid"
                        issues.append(_issue(
                            "measurement_after_reference_time", name=name,
                            delta_s=delta))
                    elif measurement.quality in ("valid", "derived") and delta > max_age_s:
                        if freshness_policy is not None:
                            evaluation = freshness_policy.classify(
                                measurement, name,
                                reference_time=frame.reference_time)
                            limit = evaluation.max_age_display_s
                            is_stale = evaluation.classification == "stale"
                        else:
                            limit = max_age_s
                            is_stale = True
                        if is_stale and measurement.quality in ("valid", "derived"):
                            measurement.quality = "stale"
                            stale.append(name)
                            issues.append(_issue(
                                "stale_measurement", name=name,
                                age_s=round(delta, 3), max_age_s=limit))
                elif measurement.quality in ("valid", "derived") and measurement.age_s is not None:
                    if measurement.age_s > max_age_s:
                        if freshness_policy is not None:
                            evaluation = freshness_policy.classify(
                                measurement, name,
                                reference_time=frame.reference_time)
                            limit = evaluation.max_age_display_s
                            is_stale = evaluation.classification == "stale"
                        else:
                            limit = max_age_s
                            is_stale = True
                        if is_stale and measurement.quality in ("valid", "derived"):
                            measurement.quality = "stale"
                            stale.append(name)
                            issues.append(_issue("stale_measurement", name=name,
                                                 age_s=measurement.age_s,
                                                 max_age_s=limit))
        elif measurement.quality in ("valid", "derived") and measurement.age_s is not None:
            if measurement.age_s > max_age_s:
                if freshness_policy is not None:
                    evaluation = freshness_policy.classify(
                        measurement, name, reference_time=frame.reference_time)
                    limit = evaluation.max_age_display_s
                    is_stale = evaluation.classification == "stale"
                else:
                    limit = max_age_s
                    is_stale = True
                if is_stale and measurement.quality in ("valid", "derived"):
                    measurement.quality = "stale"
                    stale.append(name)
                    issues.append(_issue("stale_measurement", name=name,
                                         age_s=measurement.age_s, max_age_s=limit))
        if measurement.quality not in ("valid", "derived"):
            if measurement.quality == "unsupported":
                issues.append(_issue("unsupported_measurement", name=name))
            continue
        value = measurement.value
        if name.endswith("_voltage_v") and not name.startswith("battery") and not name.startswith("dc_bus"):
            low, high = voltage_limits_v
            if not low <= value <= high:
                measurement.quality = "invalid"
                measurement.value = None
                issues.append(_issue("implausible_voltage", name=name, value=value,
                                     limits_v=[low, high]))
        elif name in ("l1_current_a", "l2_current_a", "l3_current_a"):
            low, high = current_limits_a
            if not low <= value <= high:
                measurement.quality = "invalid"
                measurement.value = None
                issues.append(_issue("implausible_current", name=name, value=value,
                                     limits_a=[low, high]))
        elif name == "battery_voltage_v":
            low, high = battery_voltage_limits_v
            if not low <= value <= high:
                measurement.quality = "invalid"
                measurement.value = None
                issues.append(_issue("implausible_battery_voltage", name=name,
                                     value=value, limits_v=[low, high]))
        elif name == "battery_current_a":
            low, high = battery_current_limits_a
            if not low <= value <= high:
                measurement.quality = "invalid"
                measurement.value = None
                issues.append(_issue("implausible_battery_current", name=name,
                                     value=value, limits_a=[low, high]))
        elif name == "battery_temperature_c":
            low, high = battery_temp_limits_c
            if not low <= value <= high:
                measurement.quality = "invalid"
                measurement.value = None
                issues.append(_issue("implausible_battery_temperature", name=name,
                                     value=value, limits_c=[low, high]))
        elif name in ("battery_soc_pct", "battery_soh_pct"):
            if not 0 <= value <= 100:
                measurement.quality = "invalid"
                measurement.value = None
                issues.append(_issue("implausible_percentage", name=name, value=value))

    for name in mandatory:
        item = frame.measurements.get(name)
        if item is None or not item.usable:
            missing_mandatory.append(name)
            issues.append(_issue(
                "missing_mandatory_measurement", name=name,
                quality=(item.quality if item is not None else "missing")))
    if missing_mandatory:
        warnings.append("missing_mandatory_measurements")
    for name in ("battery_charge_limit_w", "battery_discharge_limit_w"):
        item = frame.measurements.get(name)
        if item is None or not item.usable:
            warnings.append("missing_battery_limits")
            issues.append(_issue("missing_battery_limits", name=name))
            break
    state = frame.measurements.get("inverter_operating_state")
    if state is None or not state.usable:
        warnings.append("missing_operating_state")
        issues.append(_issue("missing_operating_state",
                             "inverter operating state unavailable"))
    elif state.value != 2:
        issues.append(_issue("inverter_not_grid_connected",
                             value=state.value,
                             detail="operating state code is not documented 2 (on-grid)"))

    faults = frame.measurements.get("fault_indicators")
    fault_active = False
    if (faults is not None and faults.quality in ("valid", "derived") and
            faults.value not in (None, [], {}, False, 0, "none")):
        if isinstance(faults.value, Mapping):
            fault_active = bool(faults.value.get("active") or
                                faults.value.get("unknown_active") or
                                faults.value.get("count", 0) or
                                faults.value.get("any", False))
        elif isinstance(faults.value, (list, tuple, set)):
            fault_active = len(faults.value) > 0
        else:
            fault_active = bool(faults.value)
        if fault_active:
            warnings.append("active_fault_or_warning")
            issues.append(_issue("active_fault_or_warning",
                                 detail="fault/warning indicators report active state"))

    # Conflicting power measurements: reported total vs same-frame phase sum.
    conflict_flags: dict[str, Any] = {}
    for label, total_name, phase_names in (
        ("pcc_total_vs_phase_sum", "pcc_active_power_total_w",
         [f"pcc_{phase}_active_power_w" for phase in PHASES]),
        ("inverter_total_vs_phase_sum", "inverter_active_power_total_w",
         [f"{phase}_active_power_w" for phase in PHASES]),
    ):
        total = frame.usable_value(total_name)
        phase_values = [frame.usable_value(name) for name in phase_names]
        if total is not None and all(value is not None for value in phase_values):
            phase_sum = sum(phase_values)
            difference = total - phase_sum
            exceeds = abs(difference) > total_phase_tolerance_w
            conflict_flags[label] = {
                "reported_total_w": total,
                "phase_sum_w": phase_sum,
                "difference_w": difference,
                "tolerance_w": total_phase_tolerance_w,
                "exceeds_tolerance": exceeds,
                "inverter_phase_basis": "phase sum is calculated from same-frame phases",
            }
            if exceeds:
                warnings.append("conflicting_power_measurements")
                issues.append(_issue(
                    "conflicting_power_measurements", comparison=label,
                    reported_total_w=total, phase_sum_w=phase_sum,
                    difference_w=difference, tolerance_w=total_phase_tolerance_w))

    cycle_complete = bool(frame.metadata.get("cycle_complete", True))
    if not cycle_complete:
        warnings.append("incomplete_acquisition_cycle")
        issues.append(_issue(
            "incomplete_acquisition_cycle",
            detail="cycle contains failed/incomplete acquisition blocks"))

    usable_any = any(item.usable for item in frame.measurements.values())
    if not identity_valid or not timestamp_consistent or errors:
        status = "invalid"
    elif not usable_any:
        status = "unavailable"
    elif (missing_mandatory or stale or errors or any(
            item["code"] in (
                "unsupported_measurement", "invalid_numerical_value",
                "invalid_measurement_timestamp", "implausible_voltage",
                "implausible_current", "implausible_battery_voltage",
                "implausible_battery_current", "implausible_battery_temperature",
                "implausible_percentage", "conflicting_power_measurements",
                "incomplete_acquisition_cycle", "missing_battery_limits",
            ) for item in issues)) or warnings:
        status = "degraded"
    else:
        status = "valid"
    from .models import FrameValidation
    frame.validation = FrameValidation(
        status=status, quality=status, issues=issues,
        missing_mandatory=missing_mandatory, stale_measurements=stale,
        errors=errors, warnings=warnings,
        timestamp_consistent=timestamp_consistent, identity_valid=identity_valid,
        cycle_complete=cycle_complete, conflict_flags=conflict_flags)
    frame.timing = {
        **dict(frame.timing),
        "reference_time": frame.reference_time,
        "cycle_started_at": frame.cycle_started_at,
        "cycle_completed_at": frame.cycle_completed_at,
        "non_simultaneous_channels": True,
        "simultaneity_note": (
            "Independently sampled channels are not assumed simultaneous; "
            "per-measurement timestamps and ages are preserved"),
        "measurement_ages_s": {
            name: (round(item.age_s, 3) if item.age_s is not None else None)
            for name, item in frame.measurements.items()
            if item.observed_at is not None or item.age_s is not None
        },
    }
    return frame


def build_frame(*, device_id: str, device_name: str, source: str,
                channels: Mapping[str, Mapping[str, Any]], cycle_id: str | None = None,
                cycle_started_at: str | None = None,
                cycle_completed_at: str | None = None,
                reference_time: str | None = None,
                generated_at: str | None = None,
                metadata: Mapping[str, Any] | None = None,
                capabilities: Mapping[str, Any] | None = None,
                validation_options: Mapping[str, Any] | None = None,
                sign_conversion: bool = True) -> MeasurementFrame:
    """Build and validate a normalized frame from source channels."""
    reference = reference_time or cycle_completed_at or cycle_started_at or iso_now()
    generated = generated_at or iso_now()
    if sign_conversion:
        measurements = normalize_channels(channels, reference_time=reference,
                                          source=source)
    else:
        measurements = {}
        for name, record in channels.items():
            if name not in NORMALIZED_FIELDS:
                continue
            value = record.get("value")
            quality = record.get("quality", "valid")
            if record.get("capability_status") == "unsupported":
                quality = "unsupported"
            keep_value = (quality in ("valid", "derived") or
                          name in NON_NUMERIC_FIELDS)
            measurements[name] = Measurement(
                name=name, value=value if keep_value else None,
                unit=record.get("unit", NORMALIZED_FIELDS.get(name, "")),
                quality=quality, source=record.get("source", source),
                observed_at=record.get("observed_at"), age_s=record.get("age_s"),
                cycle_id=record.get("cycle_id") or cycle_id,
                measurement_id=record.get("measurement_id"),
                block_id=record.get("block_id"), raw_value=value,
                sign_conversion="none (adapter supplied normalized channel)",
                provenance={"record": dict(record)})
        for name, unit in NORMALIZED_FIELDS.items():
            measurements.setdefault(name, Measurement(
                name=name, value=None, unit=unit, quality="missing", source=source))
    frame = MeasurementFrame(
        device_id=device_id, device_name=device_name or device_id, source=source,
        cycle_id=cycle_id, cycle_started_at=cycle_started_at,
        cycle_completed_at=cycle_completed_at, generated_at=generated,
        reference_time=reference, measurements=measurements,
        capabilities=dict(capabilities or {}), metadata=dict(metadata or {}),
        timing={"source": source, "cycle_id": cycle_id,
                "cycle_started_at": cycle_started_at,
                "cycle_completed_at": cycle_completed_at})
    return validate_frame(frame, **dict(validation_options or {}))
