"""Dynamic BMS limit and operating-permission interpretation.

The only persisted SOFAR limit evidence currently available is the documented
pack charge/discharge *current* limit pair (0x0644/0x0645) whose dynamic BMS
authority remains unverified.  It is kept separate from inverter-held configured
limits, static ratings and measured battery current/power.  A conservative
power candidate U*I is recorded with provenance only when timestamps agree; it
is not control-usable until current semantics, voltage boundary and units are
explicitly verified and fresh.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from ari_sofar.ems.models import age_seconds, finite_number, parse_timestamp
from ari_sofar.control.models import FreshnessEvaluation
from ari_sofar.control.firmware_semantics import (
    interpret_bms_low_temperature_indication,
)

_TRUE_WORDS = {"true", "1", "enabled", "enable", "permitted", "permission",
               "allowed", "allow", "ok", "clear"}
_FALSE_WORDS = {"false", "0", "disabled", "disable", "blocked", "denied",
                "not_permitted", "prohibited", "fault"}


def derive_battery_power_limit(
    current_limit_a: float | int | None,
    battery_voltage_v: float | int | None,
    *,
    current_observed_at: str | None,
    voltage_observed_at: str | None,
    reference_time: str | None = None,
    semantics_verified: bool = False,
    voltage_boundary_verified: bool = False,
    units_verified: bool = False,
    safety_factor: float = 0.9,
    max_timestamp_skew_s: float = 5.0,
    max_age_s: float = 10.0,
    current_provenance: Mapping[str, Any] | None = None,
    voltage_provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate a conservative candidate U_battery * I_limit with provenance.

    The function always records why a candidate is or is not control-usable.
    It never substitutes nominal voltage or nominal battery capacity.
    """
    result: dict[str, Any] = {
        "calculation": "U_battery_v * abs(I_limit_a) * safety_factor",
        "current_limit_a": current_limit_a,
        "battery_voltage_v": battery_voltage_v,
        "safety_factor": safety_factor,
        "raw_product_w": None,
        "conservative_power_limit_w": None,
        "validation_status": "invalid_numeric_input",
        "usable_for_control": False,
        "semantics_verified": bool(semantics_verified),
        "voltage_boundary_verified": bool(voltage_boundary_verified),
        "units_verified": bool(units_verified),
        "current_observed_at": current_observed_at,
        "voltage_observed_at": voltage_observed_at,
        "reference_time": reference_time,
        "timestamp_skew_s": None,
        "reasons": [],
        "provenance": {
            "current_limit": dict(current_provenance or {}),
            "battery_voltage": dict(voltage_provenance or {}),
            "formula": "P_candidate = U_battery * |I_limit| * safety_factor",
            "safety_factor_status": (
                "conservative software research assumption; not a "
                "manufacturer-validated safety margin"),
            "electrical_boundary": (
                "battery voltage is the inverter battery interface measurement; "
                "BMS pack total voltage is a separate source and is not mixed"),
            "direction_convention": (
                "charge/discharge current limits are separate registers; "
                "charge-positive/discharge-negative battery telemetry is "
                "documented but not independently validated at this boundary"),
            "note": ("Derived candidate only; not a BMS permission and not "
                     "interchangeable with AC grid or inverter power limits"),
        },
    }
    if (not finite_number(current_limit_a) or not finite_number(battery_voltage_v)
            or not finite_number(safety_factor)):
        result["reasons"].append("current_voltage_or_safety_factor_missing_or_invalid")
        return result
    if current_limit_a < 0 or battery_voltage_v <= 0:
        result["validation_status"] = "invalid_negative_or_zero_limit"
        result["reasons"].append("current_limit_must_be_non_negative_voltage_positive")
        return result
    if not 0 < safety_factor <= 1.0:
        result["reasons"].append("safety_factor_must_be_in_(0,1]")
        return result
    reference = reference_time or datetime.now(timezone.utc).isoformat()
    current_ts = parse_timestamp(current_observed_at)
    voltage_ts = parse_timestamp(voltage_observed_at)
    if current_ts is None or voltage_ts is None:
        result["validation_status"] = "missing_timestamp"
        result["reasons"].append("current_and_voltage_timestamps_required")
        return result
    skew = abs((current_ts - voltage_ts).total_seconds())
    result["timestamp_skew_s"] = round(skew, 3)
    current_age = age_seconds(current_observed_at, reference)
    voltage_age = age_seconds(voltage_observed_at, reference)
    result["current_age_s"] = None if current_age is None else round(current_age, 3)
    result["voltage_age_s"] = None if voltage_age is None else round(voltage_age, 3)
    raw_product = float(battery_voltage_v) * float(current_limit_a)
    conservative = raw_product * float(safety_factor)
    result["raw_product_w"] = round(raw_product, 3)
    result["unmodified_power_limit_w"] = round(raw_product, 3)
    result["conservative_power_limit_w"] = round(conservative, 3)
    result["derated_power_limit_w"] = round(conservative, 3)
    if skew > max_timestamp_skew_s:
        result["validation_status"] = "timestamps_not_contemporaneous"
        result["reasons"].append("current_and_voltage_timestamp_skew_exceeds_limit")
        return result
    if (current_age is None or voltage_age is None or
            current_age < -1.0 or voltage_age < -1.0 or
            current_age > max_age_s or voltage_age > max_age_s):
        result["validation_status"] = "stale_input"
        result["reasons"].append("current_or_voltage_older_than_limit")
        return result
    missing = []
    if not semantics_verified:
        missing.append("current_limit_semantics_unverified")
    if not voltage_boundary_verified:
        missing.append("voltage_measurement_boundary_unverified")
    if not units_verified:
        missing.append("units_verification_missing")
    if missing:
        result["validation_status"] = "derived_candidate_semantics_unverified"
        result["reasons"].extend(missing)
        return result
    result["validation_status"] = "verified_derived_candidate"
    result["usable_for_control"] = True
    result["reasons"].append("verified_contemporaneous_derived_candidate")
    return result


BMS_CHARGING_ELIGIBILITY_CONTRACT = "bms_charging_eligibility_v1"
BMS_MINIMUM_CHARGING_CELL_TEMPERATURE_C = 0.0


def evaluate_charging_eligibility(
    *,
    protection_0_raw: Any,
    protection_1_raw: Any,
    alarm_raw: Any,
    alarm_words: Any = None,
    bms_version_raw: Any = None,
    battery_temperature_c: Any = None,
    cell_temperature_c: Any = None,
    battery_voltage_v: Any = None,
    dynamic_charge_current_limit_a: Any = None,
    configured_charge_current_limit_a: Any = None,
    proposed_charge_power_w: Any = None,
    minimum_cell_temperature_c: float = BMS_MINIMUM_CHARGING_CELL_TEMPERATURE_C,
) -> dict[str, Any]:
    """BMS supervision eligibility shared with manual-control policy.

    The firmware-identified 0x9016 word-0 bit 12 / combined U32 bit 28 is a
    low-temperature charging *indication*, not by itself a charging
    prohibition.  Charging remains eligible only while genuine protections are
    clear, no unknown alarm bits are set, the firmware profile is identified
    when the low-temperature bit is asserted, the available cell/battery
    temperature is above the low-temperature charging protection boundary,
    and the proposed charge current is within fresh dynamic/configured limits.
    The 5.0 C indication activation and 10.9 C hysteresis release thresholds
    are never used as a charging-permission gate.
    """
    from ari_sofar.control.firmware_semantics import (
        BMS_LOW_TEMPERATURE_FLAG_U32_BIT,
    )

    blockers: list[str] = []
    warnings: list[str] = []
    p0 = protection_0_raw
    p1 = protection_1_raw
    if p0 is None or p1 is None or isinstance(p0, bool) or isinstance(p1, bool) or \
            not isinstance(p0, int) or not isinstance(p1, int):
        blockers.append("bms_protection_status_unknown")
    elif p0 or p1:
        blockers.append("bms_protection_active")

    alarm_missing = alarm_raw is None and (
        not isinstance(alarm_words, (list, tuple)) or not alarm_words)
    if alarm_missing:
        blockers.append("bms_alarm_status_unknown")
    elif isinstance(alarm_raw, bool) or (
            alarm_raw is not None and not isinstance(alarm_raw, (int, str))):
        blockers.append("bms_alarm_status_invalid")

    interpretation = interpret_bms_low_temperature_indication(
        alarm_words if alarm_words is not None else alarm_raw,
        bms_version_raw=bms_version_raw,
        battery_temperature_c=(
            cell_temperature_c
            if finite_number(cell_temperature_c)
            else battery_temperature_c))
    raw_u32 = interpretation.get("raw_u32")
    known_low_temperature_mask = 1 << BMS_LOW_TEMPERATURE_FLAG_U32_BIT
    alarm_value = raw_u32 if isinstance(raw_u32, int) and not isinstance(
        raw_u32, bool) else None
    unknown_alarm_bits = (
        0 if alarm_value is None else alarm_value & ~known_low_temperature_mask)
    if unknown_alarm_bits:
        blockers.append("bms_alarm_bits_unresolved")
    low_temperature_flag = bool(interpretation.get("flag_set") is True)
    firmware_known = bool(
        isinstance(interpretation.get("firmware"), Mapping) and
        interpretation["firmware"].get("known_profile"))
    if low_temperature_flag:
        if not firmware_known:
            blockers.append("bms_firmware_identification_missing")
        else:
            warnings.append("bms_low_temperature_charging_indication")
    elif alarm_value not in (None, 0):
        warnings.append("bms_alarm_bits_unresolved")

    cell_temp = (float(cell_temperature_c)
                 if finite_number(cell_temperature_c) else None)
    battery_temp = (float(battery_temperature_c)
                    if finite_number(battery_temperature_c) else None)
    if cell_temp is None:
        blockers.append("bms_cell_temperature_missing")
    temperatures = [value for value in (cell_temp, battery_temp)
                    if value is not None]
    minimum_temperature = min(temperatures) if temperatures else None
    if minimum_temperature is not None and \
            minimum_temperature <= float(minimum_cell_temperature_c):
        blockers.append("bms_cell_temperature_below_charging_minimum")

    dynamic_limit = (
        float(dynamic_charge_current_limit_a)
        if finite_number(dynamic_charge_current_limit_a) else None)
    if dynamic_limit is None or dynamic_limit <= 0.0:
        blockers.append("battery_current_limit_missing_or_stale")
    configured_limit = None
    if configured_charge_current_limit_a is not None:
        if finite_number(configured_charge_current_limit_a) and \
                float(configured_charge_current_limit_a) > 0.0:
            configured_limit = float(configured_charge_current_limit_a)
        else:
            blockers.append("battery_current_limit_missing_or_stale")

    voltage = (float(battery_voltage_v)
               if finite_number(battery_voltage_v) and
               float(battery_voltage_v) > 0.0 else None)
    proposed_power = (float(proposed_charge_power_w)
                      if finite_number(proposed_charge_power_w) else None)
    approximate_current = None
    if proposed_power is not None and proposed_power > 0.0:
        if voltage is None:
            blockers.append("battery_limit_voltage_unavailable")
        else:
            approximate_current = proposed_power / voltage
            if dynamic_limit is not None and dynamic_limit > 0.0 and \
                    approximate_current > dynamic_limit:
                blockers.append("proposed_battery_current_exceeds_limit")
            if configured_limit is not None and \
                    approximate_current > configured_limit:
                blockers.append("proposed_battery_current_exceeds_limit")

    blockers = list(dict.fromkeys(blockers))
    warnings = list(dict.fromkeys(warnings))
    protection_active = "bms_protection_active" in blockers
    dynamic_prohibition = dynamic_limit is not None and dynamic_limit <= 0.0
    charging_prohibition_confirmed = bool(
        protection_active or dynamic_prohibition)
    eligible = not blockers
    result = {
        "contract": BMS_CHARGING_ELIGIBILITY_CONTRACT,
        "eligible": eligible,
        "status": "eligible" if eligible else "blocked",
        "verified_bms_charging_permission": eligible,
        "charging_prohibition_confirmed": charging_prohibition_confirmed,
        "low_temperature_indication": interpretation,
        "low_temperature_indication_only": bool(
            low_temperature_flag and not charging_prohibition_confirmed),
        "low_temperature_charging_indication_active": low_temperature_flag,
        "firmware": interpretation.get("firmware"),
        "firmware_identified": firmware_known,
        "alarm_unknown_bits": unknown_alarm_bits,
        "minimum_cell_temperature_c": minimum_temperature,
        "minimum_cell_temperature_threshold_c": float(
            minimum_cell_temperature_c),
        "cell_temperature_c": cell_temp,
        "battery_temperature_c": battery_temp,
        "battery_voltage_v": voltage,
        "dynamic_charge_current_limit_a": dynamic_limit,
        "configured_charge_current_limit_a": configured_limit,
        "proposed_charge_power_w": proposed_power,
        "approximate_charge_current_a": (
            None if approximate_current is None else round(
                approximate_current, 4)),
        "blockers": blockers,
        "warnings": warnings,
        "permission_basis": {
            "bms_protection_words_clear": not protection_active and
                "bms_protection_status_unknown" not in blockers,
            "unknown_alarm_bits_clear": not unknown_alarm_bits,
            "firmware_profile_identified": firmware_known,
            "low_temperature_indication_is_not_prohibition": True,
            "minimum_cell_temperature_above_0c": bool(
                minimum_temperature is not None and
                minimum_temperature > float(minimum_cell_temperature_c)),
            "dynamic_charge_current_limit_positive": bool(
                dynamic_limit is not None and dynamic_limit > 0.0),
            "proposed_current_within_dynamic_limit": bool(
                approximate_current is None or dynamic_limit is None or
                approximate_current <= dynamic_limit),
        },
        "policy_source": (
            "shared manual-control charging eligibility: BMS protection clear, "
            "alarm bits classified (known low-temperature indication allowed; "
            "unknown bits remain blockers), firmware identified for the "
            "indication, available cell/battery temperature above the "
            "low-temperature charging protection boundary, fresh positive "
            "dynamic current limits and proposed charge current within them"),
    }
    return result


def _parse_permission(value: Any) -> str:
    if isinstance(value, bool):
        return "permitted" if value else "denied"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return "permitted"
        if value == 0:
            return "denied"
        return "unknown"
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE_WORDS:
            return "permitted"
        if lowered in _FALSE_WORDS:
            return "denied"
    if isinstance(value, Mapping):
        state = str(value.get("status", value.get("value", ""))).lower()
        if state in _TRUE_WORDS:
            return "permitted"
        if state in _FALSE_WORDS:
            return "denied"
    return "unknown"


def _permission_status(frame, freshness,
                       names: tuple[str, ...]) -> dict[str, Any]:
    for name in names:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or measurement.quality == "missing":
            continue
        if measurement.quality == "unsupported":
            return {"status": "unsupported", "permitted": None,
                    "source": name, "reasons": ["permission_unsupported"]}
        if measurement.quality == "invalid":
            return {"status": "invalid", "permitted": None,
                    "source": name, "reasons": ["permission_invalid"]}
        if evaluation is None or not evaluation.usable_for_control:
            return {"status": "stale", "permitted": None, "source": name,
                    "observed_at": measurement.observed_at,
                    "age_s": evaluation.age_s if evaluation else None,
                    "reasons": ["permission_evidence_not_control_fresh"]}
        parsed = _parse_permission(measurement.value)
        return {
            "status": parsed if parsed in ("permitted", "denied") else "unknown",
            "permitted": (True if parsed == "permitted" else
                          False if parsed == "denied" else None),
            "source": name, "observed_at": measurement.observed_at,
            "age_s": evaluation.age_s,
            "value_evidence": measurement.value,
            "reasons": ([f"{name}_{parsed}"] if parsed != "unknown"
                        else ["permission_value_unrecognized"]),
        }
    return {"status": "unknown", "permitted": None, "source": None,
            "reasons": ["no_validated_bms_permission_register"]}


def evaluate_bms(frame, freshness: Mapping[str, FreshnessEvaluation], *,
                 derive_from_current: bool = True,
                 current_semantics_verified: bool = False,
                 voltage_boundary_verified: bool = False,
                 units_verified: bool = False,
                 max_timestamp_skew_s: float = 5.0) -> dict[str, Any]:
    """Return normalized BMS permissions and limit evidence (fail closed)."""
    charge_permission = _permission_status(
        frame, freshness,
        ("bms_charge_permission", "bms_charge_enable"))
    discharge_permission = _permission_status(
        frame, freshness,
        ("bms_discharge_permission", "bms_discharge_enable"))

    def classify_limit(power_name: str, current_name: str,
                       configured_name: str, label: str) -> dict[str, Any]:
        measurement = frame.measurements.get(power_name)
        evaluation = freshness.get(power_name)
        result: dict[str, Any] = {
            "quantity": f"dynamic_bms_{label}_power_limit_w",
            "status": "unknown",
            "value_w": None,
            "usable_for_control": False,
            "source_measurement": power_name,
            "provenance": {},
            "configured_context": {},
            "derived_candidate": None,
            "reasons": [],
        }
        configured = frame.measurements.get(configured_name)
        if configured is not None and configured.quality in ("valid", "derived"):
            configured_eval = freshness.get(configured_name)
            result["configured_context"] = {
                "measurement": configured_name,
                "value_a": configured.value,
                "observed_at": configured.observed_at,
                "age_s": (round(configured_eval.age_s, 3)
                          if configured_eval and configured_eval.age_s is not None
                          else None),
                "freshness": (configured_eval.classification
                              if configured_eval else "unknown"),
                "source": configured.source,
                "raw_address": (configured.provenance.get("record") or {}).get("raw_address"),
                "note": ("Inverter-held configured limit; not a dynamic BMS "
                         "permission and never substituted for it"),
            }
        current_measurement = frame.measurements.get(current_name)
        current_eval = freshness.get(current_name)
        if current_measurement is not None:
            result["current_limit"] = {
                "measurement": current_name,
                "documented_register": "0x0644" if label == "charge" else "0x0645",
                "value_a": (current_measurement.value
                            if current_measurement.quality in ("valid", "derived")
                            else None),
                "quality": current_measurement.quality,
                "unit": current_measurement.unit,
                "observed_at": current_measurement.observed_at,
                "age_s": (round(current_eval.age_s, 3)
                          if current_eval and current_eval.age_s is not None
                          else None),
                "freshness": (current_eval.classification
                              if current_eval else "unknown"),
                "source": current_measurement.source,
                "raw_address": (current_measurement.provenance.get("record") or {}).get("raw_address"),
                "raw_words": (current_measurement.provenance.get("record") or {}).get("raw_words"),
                "dynamic_bms_authority": "unverified",
                "semantic_status": "documented_unverified",
            }
        if measurement is not None and measurement.quality != "missing":
            if measurement.quality == "unsupported":
                result.update(status="unsupported", reasons=["limit_unsupported"])
            elif measurement.quality == "invalid":
                result.update(status="invalid", reasons=["limit_invalid"])
            elif evaluation is None or not evaluation.usable_for_control:
                result.update(
                    status="stale" if evaluation else "unknown",
                    observed_at=measurement.observed_at,
                    age_s=evaluation.age_s if evaluation else None,
                    value_w=measurement.value if measurement.quality in ("valid", "derived") else None,
                    reasons=["dynamic_limit_not_control_fresh"])
            elif not finite_number(measurement.value) or measurement.value < 0:
                result.update(status="invalid", reasons=["limit_non_finite_or_negative"])
            else:
                result.update(
                    status="available",
                    value_w=float(measurement.value),
                    usable_for_control=True,
                    observed_at=measurement.observed_at,
                    age_s=evaluation.age_s,
                    provenance={"source": measurement.source,
                                "semantic_status": "authoritative_measurement",
                                "observed_at": measurement.observed_at},
                    reasons=["fresh_authoritative_dynamic_limit"])
            return result

        current = frame.measurements.get(current_name)
        current_eval = freshness.get(current_name)
        voltage = frame.measurements.get("battery_voltage_v")
        voltage_eval = freshness.get("battery_voltage_v")
        if current is not None and current.quality != "missing":
            if current.quality == "unsupported":
                result.update(status="unsupported", reasons=["current_limit_unsupported"])
            elif current_eval is None or not current_eval.usable_for_research:
                result.update(status="stale" if current_eval else "unknown",
                              observed_at=current.observed_at,
                              age_s=current_eval.age_s if current_eval else None,
                              reasons=["current_limit_not_research_usable"])
            elif derive_from_current:
                voltage_value = (voltage.value if voltage is not None and
                                 voltage.quality in ("valid", "derived") else None)
                candidate = derive_battery_power_limit(
                    current.value if current.quality in ("valid", "derived") else None,
                    voltage_value,
                    current_observed_at=current.observed_at,
                    voltage_observed_at=(voltage.observed_at if voltage else None),
                    reference_time=frame.reference_time,
                    semantics_verified=current_semantics_verified,
                    voltage_boundary_verified=voltage_boundary_verified,
                    units_verified=units_verified,
                    max_timestamp_skew_s=max_timestamp_skew_s,
                    current_provenance={
                        "measurement": current_name, "source": current.source,
                        "raw_address": (current.provenance.get("record") or {}).get("raw_address"),
                        "documented_register": "0x0644" if label == "charge" else "0x0645",
                        "dynamic_bms_authority": "unverified",
                    },
                    voltage_provenance={
                        "measurement": "battery_voltage_v",
                        "source": voltage.source if voltage else None,
                        "observed_at": voltage.observed_at if voltage else None,
                    })
                result["derived_candidate"] = candidate
                if candidate["usable_for_control"]:
                    result.update(status="derived_available",
                                  value_w=candidate["conservative_power_limit_w"],
                                  usable_for_control=True,
                                  observed_at=current.observed_at,
                                  age_s=current_eval.age_s,
                                  provenance=candidate["provenance"],
                                  reasons=list(candidate["reasons"]))
                else:
                    result.update(
                        status=("stale" if candidate["validation_status"] == "stale_input"
                                else "candidate_unverified" if candidate[
                                    "validation_status"].startswith("derived")
                                else "unknown"),
                        observed_at=current.observed_at,
                        age_s=current_eval.age_s,
                        provenance=candidate["provenance"],
                        reasons=list(candidate["reasons"]))
            else:
                result["reasons"].append("current_limit_derivation_disabled")
            if result["status"] == "unknown" and current_eval is not None:
                result.update(status="candidate_unverified",
                              observed_at=current.observed_at,
                              age_s=current_eval.age_s,
                              reasons=["current_limit_present_without_verified_power_limit"])
            return result
        result["reasons"].append("no_dynamic_bms_power_limit_evidence")
        return result

    charge_limit = classify_limit(
        "battery_charge_limit_w", "battery_charge_limit_a",
        "battery_configured_charge_limit_a", "charge")
    discharge_limit = classify_limit(
        "battery_discharge_limit_w", "battery_discharge_limit_a",
        "battery_configured_discharge_limit_a", "discharge")

    # BMS communication status: explicit evidence when available; otherwise
    # inspect reviewed fault entries for BMS communication fault bits without
    # claiming fault-free from missing evidence.
    comm_measurement = frame.measurements.get("bms_communication_status")
    comm_eval = freshness.get("bms_communication_status")
    comm_status = {"status": "unknown", "observed_at": None, "age_s": None,
                   "reasons": ["bms_communication_status_not_available"]}
    if comm_measurement is not None and comm_measurement.quality != "missing":
        comm_status["observed_at"] = comm_measurement.observed_at
        comm_status["age_s"] = comm_eval.age_s if comm_eval else None
        if comm_measurement.quality == "unsupported":
            comm_status.update(status="unsupported", reasons=["communication_status_unsupported"])
        elif comm_measurement.quality == "invalid":
            comm_status.update(status="invalid", reasons=["communication_status_invalid"])
        elif comm_eval is None or not comm_eval.usable_for_control:
            comm_status.update(status="stale",
                               reasons=["communication_status_not_control_fresh"])
        else:
            raw = comm_measurement.value
            text = (str(raw.get("status", raw.get("value", "")))
                    if isinstance(raw, Mapping) else str(raw)).strip().lower()
            if text in ("ok", "healthy", "communicating", "online", "normal",
                        "confirmed_ok", "ready"):
                comm_status.update(status="confirmed_ok",
                                   reasons=["explicit_communication_status_ok"])
            elif text in ("fault", "offline", "error", "timeout", "failed",
                          "communication_fault", "confirmed_fault"):
                comm_status.update(status="confirmed_fault",
                                   reasons=["explicit_communication_fault"])
            else:
                comm_status.update(status="unknown",
                                   reasons=["communication_status_value_unrecognized"])
    else:
        faults = frame.measurements.get("fault_indicators")
        fault_eval = freshness.get("fault_indicators")
        if faults is not None and faults.quality in ("valid", "derived") and \
                fault_eval is not None and fault_eval.usable_for_control and \
                isinstance(faults.value, Mapping):
            active = faults.value.get("active") or []
            names = {str(item.get("name", "")) for item in active
                     if isinstance(item, Mapping)}
            numbers = {item.get("fault_number") for item in active
                       if isinstance(item, Mapping)}
            if (names & {"BMS1CommFault", "BMS2CommFault", "BMS3CommFault",
                         "BMS4CommFault"} or
                    numbers & {157, 158, 159, 160}):
                comm_status.update(status="confirmed_fault",
                                   reasons=["bms_communication_fault_bit_active"])
    explicit_protection = frame.measurements.get("bms_protection_state")
    protection_eval = freshness.get("bms_protection_state")
    protection = {"status": "unknown", "observed_at": None, "age_s": None,
                  "bit_meanings_status": "unresolved",
                  "reasons": ["bms_protection_state_missing"]}
    if explicit_protection is not None and explicit_protection.quality != "missing":
        protection["observed_at"] = explicit_protection.observed_at
        protection["age_s"] = protection_eval.age_s if protection_eval else None
        if explicit_protection.quality == "unsupported":
            protection.update(status="unsupported", reasons=["protection_state_unsupported"])
        elif explicit_protection.quality == "invalid":
            protection.update(status="invalid", reasons=["protection_state_invalid"])
        elif protection_eval is None or not protection_eval.usable_for_control:
            protection.update(status="stale", reasons=["protection_state_not_control_fresh"])
        else:
            value = explicit_protection.value
            if isinstance(value, Mapping):
                state = str(value.get("status", "")).lower()
                protection["bit_meanings_status"] = value.get(
                    "bit_meanings_status", "unresolved")
                if state in ("confirmed_clear", "clear"):
                    protection.update(status="confirmed_clear",
                                      reasons=["explicit_protection_state_clear"])
                elif state in ("active", "fault", "protection_active"):
                    protection.update(status="active", reasons=["protection_active"])
                else:
                    protection.update(status="unknown", reasons=["protection_state_unresolved"])
            elif value is True:
                protection.update(status="active", reasons=["protection_active"])
            elif value is False:
                protection.update(status="confirmed_clear",
                                  reasons=["explicit_false_only_not_bit_verified"])
            else:
                protection.update(status="unknown", reasons=["protection_state_unresolved"])
    battery_available = {"status": "unavailable", "reasons": []}
    required_battery = ("battery_voltage_v", "battery_current_a", "battery_power_w",
                        "battery_soc_pct", "battery_temperature_c")
    usable = [name for name in required_battery
              if freshness.get(name) is not None and freshness[name].usable_for_control]
    if len(usable) == len(required_battery):
        battery_available.update(status="available", reasons=["fresh_battery_measurements_present"])
    else:
        battery_available["reasons"] = [
            f"{name}_not_control_fresh" for name in required_battery
            if name not in usable]
    alarm_measurement = frame.measurements.get("bms_alarm_raw")
    alarm_payload = (alarm_measurement.value
                     if alarm_measurement is not None and
                     isinstance(alarm_measurement.value, Mapping) else None)
    low_temperature = None
    if alarm_payload is not None:
        existing = alarm_payload.get("low_temperature_charging")
        if isinstance(existing, Mapping):
            low_temperature = dict(existing)
        else:
            raw = (alarm_payload.get("alarm_words") or {}).get("bms_alarms")
            if raw is None:
                raw = alarm_payload.get("raw_words")
            low_temperature = interpret_bms_low_temperature_indication(
                raw,
                bms_version_raw=alarm_payload.get("bms_version_raw"),
                battery_temperature_c=(frame.measurements.get(
                    "battery_temperature_c").value
                    if frame.measurements.get("battery_temperature_c") is not None
                    else None))
    return {
        "charge_permission": charge_permission,
        "discharge_permission": discharge_permission,
        "charge_limit": charge_limit,
        "discharge_limit": discharge_limit,
        "current_limits": {
            "charge": charge_limit.get("current_limit"),
            "discharge": discharge_limit.get("current_limit"),
        },
        "communication_status": comm_status,
        "protection_state": protection,
        "low_temperature_charging": low_temperature,
        "battery_available": battery_available,
        "semantics_note": (
            "Installer/configured limits, nominal ratings, dynamic BMS limits "
            "and measured battery current/power are distinct concepts; dynamic "
            "BMS permission is never inferred from nominal battery ratings or "
            "from the low-temperature charging indication"),
    }
