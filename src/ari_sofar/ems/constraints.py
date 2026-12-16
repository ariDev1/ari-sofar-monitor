"""Centralized operational constraint and decision validation layer."""
from __future__ import annotations

from typing import Any

from .config import EmsLimits
from .models import (ConstraintResult, ControlTarget, I32_MAX, I32_MIN,
                     MeasurementFrame, StrategyDecision, finite_number)
from .analysis import validate_frame


def _as_register_int(value: Any, field_name: str) -> tuple[int | None, str | None]:
    if isinstance(value, bool) or not finite_number(value):
        return None, f"{field_name}_non_finite_or_invalid"
    if isinstance(value, float) and not value.is_integer():
        return None, f"{field_name}_not_integer_watt_value"
    integer = int(value)
    if not I32_MIN <= integer <= I32_MAX:
        return None, f"{field_name}_outside_i32_range"
    return integer, None


def apply_constraints(decision: StrategyDecision, frame: MeasurementFrame,
                      limits: EmsLimits) -> ConstraintResult:
    """Validate/adjust one strategy decision; never touches a transport."""
    requested = decision.proposed
    if decision.validity_status in ("unavailable", "invalid"):
        return ConstraintResult(
            status="not_applicable", requested=requested, adjusted=None,
            feasibility="unknown", reason=(
                "strategy decision unavailable/invalid; no target to constrain"))
    if decision.validity_status == "analysis_only" or requested is None or not requested.has_command:
        status = ("analysis_only" if decision.validity_status == "analysis_only"
                  else "not_applicable")
        return ConstraintResult(
            status=status, requested=requested, adjusted=None,
            feasibility="not_applicable_no_control_target",
            reason=decision.reason or "no control target proposed",
            limitations=list(decision.limitations))
    validation = frame.validation
    if validation is None:
        frame = validate_frame(frame)
        validation = frame.validation
    if validation.status in ("invalid", "unavailable"):
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="invalid_input_frame",
            reason=f"measurement frame is {validation.status}; target rejected",
            limitations=list(decision.limitations) + [f"frame_{validation.status}"],
            checks={"frame_status": validation.status})
    if validation.errors:
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="invalid_input_frame",
            reason="measurement validation errors present; target rejected",
            limitations=list(decision.limitations) + list(validation.errors),
            checks={"frame_status": validation.status, "errors": list(validation.errors)})

    fields = ("gdes_w", "blo_w", "bup_w")
    raw_values = {name: getattr(requested, name) for name in fields}
    if any(value is None for value in raw_values.values()):
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="rejected_invalid_target",
            reason="proposed target is incomplete (Gdes/Blo/Bup must all be supplied)",
            limitations=list(decision.limitations),
            checks={"requested": raw_values})
    values: dict[str, int] = {}
    checked: dict[str, int] = {}
    for name in fields:
        integer, error = _as_register_int(raw_values[name], name)
        if error:
            return ConstraintResult(
                status="rejected", requested=requested, adjusted=None,
                feasibility="rejected_invalid_target", reason=error,
                limitations=list(decision.limitations),
                checks={"requested": raw_values, "error": error})
        values[name] = integer
        checked[name] = integer
    if values["blo_w"] > values["bup_w"]:
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="rejected_invalid_target",
            reason="battery bounds order invalid: Blo must be <= Bup",
            limitations=list(decision.limitations),
            checks={"requested": values, "blo_le_bup": False})

    adjustments: list[dict[str, Any]] = []
    limitations: list[str] = list(decision.limitations)
    unknown_feasibility: list[str] = []

    def adjust(field: str, new_value: int, reason: str, **detail):
        old = values[field]
        if new_value != old:
            values[field] = new_value
            adjustments.append({
                "field": field, "requested_w": old, "adjusted_w": new_value,
                "reason": reason, **detail})

    # Configured research grid limits (normalized Gdes: + import / - export).
    gdes_min = -int(limits.max_grid_export_w)
    gdes_max = int(limits.max_grid_import_w)
    if values["gdes_w"] < gdes_min:
        adjust("gdes_w", gdes_min, "research_grid_export_limit_clamp")
    elif values["gdes_w"] > gdes_max:
        adjust("gdes_w", gdes_max, "research_grid_import_limit_clamp")

    # Configured research battery limits (normalized + charge / - discharge).
    battery_min = -int(limits.max_discharge_w)
    battery_max = int(limits.max_charge_w)
    for field in ("blo_w", "bup_w"):
        if values[field] < battery_min:
            adjust(field, battery_min, "research_battery_discharge_limit_clamp")
        elif values[field] > battery_max:
            adjust(field, battery_max, "research_battery_charge_limit_clamp")

    # Available BMS/inverter battery limits (never invented when missing).
    bms_checks: dict[str, Any] = {}
    bms_charge = frame.usable_value("battery_charge_limit_w")
    bms_discharge = frame.usable_value("battery_discharge_limit_w")
    if bms_charge is None or bms_discharge is None:
        limitations.append("bms_battery_limits_missing_not_invented")
        unknown_feasibility.append("bms_battery_limits_missing")
        bms_checks["available_limits_w"] = {
            "charge": bms_charge, "discharge": bms_discharge}
    else:
        if bms_charge < 0 or bms_discharge < 0:
            limitations.append("bms_battery_limits_invalid_ignored")
            unknown_feasibility.append("bms_battery_limits_invalid")
            bms_checks["available_limits_w"] = {
                "charge": bms_charge, "discharge": bms_discharge,
                "valid": False}
        else:
            eff_charge = min(limits.max_charge_w, bms_charge)
            eff_discharge = min(limits.max_discharge_w, bms_discharge)
            bms_checks["available_limits_w"] = {
                "charge": bms_charge, "discharge": bms_discharge,
                "effective_charge_cap_w": eff_charge,
                "effective_discharge_cap_w": eff_discharge}
            for field in ("blo_w", "bup_w"):
                if values[field] < -eff_discharge:
                    adjust(field, int(-eff_discharge),
                           "available_bms_discharge_limit_clamp")
                elif values[field] > eff_charge:
                    adjust(field, int(eff_charge),
                           "available_bms_charge_limit_clamp")

    # Battery SOC research boundaries (SOC is an observed condition, not a
    # fabricated limit).
    soc = frame.usable_value("battery_soc_pct")
    if soc is None:
        limitations.append("battery_soc_missing")
        unknown_feasibility.append("battery_soc_missing")
    else:
        if soc >= limits.soc_max_pct:
            for field in ("blo_w", "bup_w"):
                if values[field] > 0:
                    adjust(field, 0, "soc_at_or_above_max_charge_blocked",
                           soc_pct=soc, threshold_pct=limits.soc_max_pct)
        if soc <= limits.soc_min_pct:
            for field in ("blo_w", "bup_w"):
                if values[field] < 0:
                    adjust(field, 0, "soc_at_or_below_min_discharge_blocked",
                           soc_pct=soc, threshold_pct=limits.soc_min_pct)

    # Battery temperature: reject targets outside explicitly configured bounds.
    temperature = frame.usable_value("battery_temperature_c")
    if temperature is None:
        limitations.append("battery_temperature_missing")
        if (limits.battery_min_temperature_c is not None or
                limits.battery_max_temperature_c is not None):
            unknown_feasibility.append("battery_temperature_missing")
    elif ((limits.battery_min_temperature_c is not None and
           temperature < limits.battery_min_temperature_c) or
          (limits.battery_max_temperature_c is not None and
           temperature > limits.battery_max_temperature_c)):
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="rejected_battery_temperature", reason=(
                "battery temperature is outside configured research bounds"),
            adjustments=adjustments, limitations=limitations,
            checks={"requested": checked, "battery_temperature_c": temperature,
                    "configured_bounds_c": [
                        limits.battery_min_temperature_c,
                        limits.battery_max_temperature_c]})

    # Operating state and fault indicators gate control targets.
    state = frame.usable_value("inverter_operating_state")
    if state is None:
        limitations.append("operating_state_missing")
        unknown_feasibility.append("operating_state_missing")
    elif state != 2:
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="rejected_operating_state",
            reason=("inverter operating state is not documented grid-connected "
                    "state 2; target rejected"),
            adjustments=adjustments, limitations=limitations,
            checks={"requested": checked, "inverter_operating_state": state})
    faults = frame.measurements.get("fault_indicators")
    if faults is None or faults.quality not in ("valid", "derived"):
        limitations.append("fault_indicators_missing_or_stale")
        unknown_feasibility.append("fault_indicators_unavailable")
    else:
        fault_active = False
        if isinstance(faults.value, dict):
            fault_active = bool(faults.value.get("active") or
                                faults.value.get("unknown_active") or
                                faults.value.get("count", 0) or
                                faults.value.get("any", False))
        elif isinstance(faults.value, (list, tuple, set)):
            fault_active = len(faults.value) > 0
        else:
            fault_active = bool(faults.value)
        if fault_active:
            return ConstraintResult(
                status="rejected", requested=requested, adjusted=None,
                feasibility="rejected_fault_active",
                reason="fault/warning indicators report active state; target rejected",
                adjustments=adjustments, limitations=limitations,
                checks={"requested": checked, "fault_indicators": faults.value})

    if values["blo_w"] > values["bup_w"]:
        return ConstraintResult(
            status="rejected", requested=requested, adjusted=None,
            feasibility="rejected_invalid_target",
            reason="constraint adjustment produced invalid Blo > Bup; rejected",
            adjustments=adjustments, limitations=limitations,
            checks={"requested": checked, "adjusted": values})

    for name in fields:
        integer, error = _as_register_int(values[name], name)
        if error or integer is None:
            return ConstraintResult(
                status="rejected", requested=requested, adjusted=None,
                feasibility="rejected_invalid_target", reason=error or "invalid target",
                adjustments=adjustments, limitations=limitations,
                checks={"requested": checked, "adjusted": values})
        values[name] = integer

    # Copy frame limitations/quality warnings into decision limitations.
    if validation is not None:
        for warning in validation.warnings:
            if warning not in limitations:
                limitations.append(warning)
        if validation.stale_measurements:
            limitations.extend(
                f"stale_measurement:{name}" for name in validation.stale_measurements
                if f"stale_measurement:{name}" not in limitations)
    feasibility = ("unknown_" + "_and_".join(sorted(set(unknown_feasibility)))
                   if unknown_feasibility else "within_research_limits")
    status = "constraint_adjusted" if adjustments else "accepted"
    adjusted = ControlTarget(**values)
    reason = ("constraints adjusted requested target" if adjustments else
              "target accepted within configured research constraints")
    return ConstraintResult(
        status=status, requested=ControlTarget(**checked), adjusted=adjusted,
        feasibility=feasibility, reason=reason, adjustments=adjustments,
        limitations=list(dict.fromkeys(limitations)),
        checks={
            "requested": checked, "adjusted": values,
            "finite": True, "within_i32": True,
            "blo_le_bup": values["blo_w"] <= values["bup_w"],
            "research_limits": {
                "gdes_min_w": gdes_min, "gdes_max_w": gdes_max,
                "battery_min_w": battery_min, "battery_max_w": battery_max},
            "bms": bms_checks,
            "battery_soc_pct": soc,
            "battery_temperature_c": temperature,
            "inverter_operating_state": state,
            "frame_status": validation.status if validation else None,
            "frame_cycle_id": frame.cycle_id,
        })


def validate_decision(decision: StrategyDecision, frame: MeasurementFrame,
                      limits: EmsLimits) -> tuple[ConstraintResult, Any]:
    return apply_constraints(decision, frame, limits), None
