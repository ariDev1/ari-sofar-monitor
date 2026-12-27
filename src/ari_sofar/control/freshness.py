"""Measurement-specific freshness policy for display, research and control.

A single global max-age is intentionally avoided.  Fast electrical and safety
measurements have tight control deadlines, slow diagnostic evidence stays
research/display usable for longer, and static identity/configuration is not
treated as fresh electrical telemetry.  The control tier fails closed whenever
a measurement is missing, stale, unsupported, invalid or lacks a timestamp.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ari_sofar.ems.models import Measurement, age_seconds, finite_number, parse_timestamp
from ari_sofar.control.models import FreshnessClass, FreshnessEvaluation


@dataclass(frozen=True)
class FreshnessRule:
    category: str
    control_max_age_s: float
    research_max_age_s: float
    display_max_age_s: float
    description: str


RULES: dict[str, FreshnessRule] = {
    "fast_electrical": FreshnessRule(
        "fast_electrical", 5.0, 30.0, 300.0,
        "PCC/inverter/PV electrical quantities used for control feedback"),
    "battery": FreshnessRule(
        "battery", 5.0, 30.0, 300.0,
        "Battery voltage/current/power/SOC/SOH/temperature"),
    "operating_state": FreshnessRule(
        "operating_state", 5.0, 30.0, 300.0,
        "Inverter operating-state mode code"),
    "fault_safety": FreshnessRule(
        "fault_safety", 15.0, 120.0, 300.0,
        "Fault/warning word evidence; fail closed if not fresh for control"),
    "bms_safety": FreshnessRule(
        "bms_safety", 15.0, 120.0, 300.0,
        "BMS communication/protection/alarm safety evidence"),
    "dynamic_limit": FreshnessRule(
        "dynamic_limit", 10.0, 300.0, 600.0,
        "Dynamic BMS charge/discharge current or power permission limits"),
    "energy_management_mode": FreshnessRule(
        "energy_management_mode", 10.0, 300.0, 600.0,
        "Energy storage mode (0x1110) and passive/watchdog configuration"),
    "static_configuration": FreshnessRule(
        "static_configuration", 7 * 86400.0, 7 * 86400.0, 30 * 86400.0,
        "Installer/held configuration, identity and static capability data"),
}

# Explicit measurement-name overrides keep the mapping auditable rather than
# relying on fragile substring guesses alone.
CATEGORY_BY_MEASUREMENT: dict[str, str] = {
    "inverter_operating_state": "operating_state",
    "energy_management_mode": "energy_management_mode",
    "fault_indicators": "fault_safety",
    "bms_alarms": "bms_safety",
    "bms_alarm_raw": "bms_safety",
    "bms_protection_state": "bms_safety",
    "bms_communication_status": "bms_safety",
    "bms_charge_enable": "bms_safety",
    "bms_discharge_enable": "bms_safety",
    "bms_charge_permission": "bms_safety",
    "bms_discharge_permission": "bms_safety",
    "battery_charge_limit_w": "dynamic_limit",
    "battery_discharge_limit_w": "dynamic_limit",
    "battery_charge_limit_w_derived": "dynamic_limit",
    "battery_discharge_limit_w_derived": "dynamic_limit",
    "battery_charge_limit_a": "dynamic_limit",
    "battery_discharge_limit_a": "dynamic_limit",
    "battery_configured_charge_limit_a": "static_configuration",
    "battery_configured_discharge_limit_a": "static_configuration",
    "battery_voltage_v": "battery",
    "battery_current_a": "battery",
    "battery_power_w": "battery",
    "battery_soc_pct": "battery",
    "battery_soh_pct": "battery",
    "battery_temperature_c": "battery",
    "dc_bus_voltage_v": "fast_electrical",
    "pcc_active_power_total_w": "fast_electrical",
    "pcc_l1_active_power_w": "fast_electrical",
    "pcc_l2_active_power_w": "fast_electrical",
    "pcc_l3_active_power_w": "fast_electrical",
    "inverter_active_power_total_w": "fast_electrical",
    "l1_active_power_w": "fast_electrical",
    "l2_active_power_w": "fast_electrical",
    "l3_active_power_w": "fast_electrical",
    "pv_power_w": "fast_electrical",
    "load_power_w": "fast_electrical",
    "load_active_power_total_w": "fast_electrical",
    "load_l1_active_power_w": "fast_electrical",
    "load_l2_active_power_w": "fast_electrical",
    "load_l3_active_power_w": "fast_electrical",
}

STATIC_IDENTITY_FIELDS = frozenset({
    "device_id", "device_name", "model", "firmware", "protocol_version",
    "catalogue", "catalogue_version", "device_firmware",
})


def category_for(name: str) -> str:
    if name in CATEGORY_BY_MEASUREMENT:
        return CATEGORY_BY_MEASUREMENT[name]
    if "fault" in name or "alarm" in name or "protection" in name:
        return "fault_safety" if "bms" not in name else "bms_safety"
    if "limit" in name and ("battery" in name or "bms" in name or "charge" in name
                            or "discharge" in name):
        return "dynamic_limit"
    if "mode" in name and ("storage" in name or "management" in name):
        return "energy_management_mode"
    if "battery" in name:
        return "battery"
    if "state" in name:
        return "operating_state"
    if name.endswith("_voltage_v") or name.endswith("_current_a") or name.endswith("_power_w"):
        return "fast_electrical"
    if name.startswith(("pcc_", "inverter_", "l1_", "l2_", "l3_", "pv", "load")):
        return "fast_electrical"
    return "static_configuration"


class FreshnessPolicy:
    """Classify measurements separately for control, research and display."""

    def __init__(self, rules: Mapping[str, FreshnessRule] | None = None,
                 *, overrides: Mapping[str, FreshnessRule] | None = None):
        merged = dict(RULES)
        if rules:
            merged.update(rules)
        if overrides:
            merged.update(overrides)
        self.rules = merged

    def rule_for(self, name: str) -> FreshnessRule:
        category = category_for(name)
        return self.rules.get(category, self.rules["static_configuration"])

    def classify(self, measurement: Measurement | None, name: str, *,
                 reference_time: str | None = None) -> FreshnessEvaluation:
        rule = self.rule_for(name)
        quality = measurement.quality if measurement is not None else "missing"
        observed_at = measurement.observed_at if measurement is not None else None
        age = measurement.age_s if measurement is not None else None
        if reference_time is not None and observed_at is not None:
            measured_age = age_seconds(observed_at, reference_time)
            if measured_age is None or measured_age < 0 or age is None:
                age = measured_age
            elif finite_number(age) and age >= 0:
                age = max(age, measured_age)
        base = {
            "name": name, "category": rule.category, "quality": quality,
            "age_s": age, "observed_at": observed_at,
            "max_age_control_s": rule.control_max_age_s,
            "max_age_research_s": rule.research_max_age_s,
            "max_age_display_s": rule.display_max_age_s,
        }

        def result(classification: FreshnessClass, reason: str, *,
                   control: bool = False, research: bool = False,
                   display: bool = False) -> FreshnessEvaluation:
            return FreshnessEvaluation(
                classification=classification.value, reason=reason,
                usable_for_control=control, usable_for_research=research,
                usable_for_display=display, **base)

        if measurement is None:
            return result(FreshnessClass.UNKNOWN, "measurement_not_present")
        if quality == "unsupported":
            return result(FreshnessClass.UNSUPPORTED, "capability_or_semantics_unsupported")
        if quality == "missing":
            return result(FreshnessClass.UNKNOWN, "measurement_missing")
        if quality == "invalid":
            return result(FreshnessClass.INVALID, "measurement_invalid")
        if name not in ("fault_indicators", "bms_alarm_raw", "bms_protection_state",
                        "bms_communication_status", "bms_charge_enable",
                        "bms_discharge_enable", "bms_charge_permission",
                        "bms_discharge_permission", "bms_restrictions"):
            if not finite_number(measurement.value):
                if quality in ("valid", "derived") and measurement.value is not None:
                    return result(FreshnessClass.INVALID, "non_finite_or_non_numeric_value")
                return result(FreshnessClass.UNKNOWN, "measurement_value_unavailable")
        if age is None:
            return result(FreshnessClass.UNKNOWN, "measurement_timestamp_missing")
        if age < -1.0:
            return result(FreshnessClass.INVALID, "measurement_after_reference_time")
        age = max(0.0, float(age))
        base["age_s"] = age
        if quality == "stale":
            return result(FreshnessClass.STALE, "measurement_marked_stale")
        if age <= rule.control_max_age_s:
            return result(FreshnessClass.CONTROL_USABLE,
                          f"within_{rule.category}_control_max_age",
                          control=True, research=True, display=True)
        if age <= rule.research_max_age_s:
            return result(FreshnessClass.RESEARCH_USABLE,
                          f"older_than_control_max_age_but_within_research_max_age",
                          research=True, display=True)
        if age <= rule.display_max_age_s:
            return result(FreshnessClass.DISPLAY_USABLE,
                          "older_than_research_max_age_but_within_display_max_age",
                          display=True)
        return result(FreshnessClass.STALE,
                      f"older_than_{rule.category}_display_max_age")

    def evaluate_frame(self, frame, *, reference_time: str | None = None
                       ) -> dict[str, FreshnessEvaluation]:
        reference = reference_time or getattr(frame, "reference_time", None)
        return {
            name: self.classify(measurement, name, reference_time=reference)
            for name, measurement in getattr(frame, "measurements", {}).items()
        }


DEFAULT_FRESHNESS_POLICY = FreshnessPolicy()
