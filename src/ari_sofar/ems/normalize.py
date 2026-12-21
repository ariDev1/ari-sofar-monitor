"""SOFAR telemetry -> normalized EMS measurement semantics and sign conversion.

Normalized conventions (documented, not physically validated for every source):
* PCC active power: positive = grid import, negative = export.
* Battery power: positive = charging, negative = discharging.
* PV power: positive = generation.
* Load power: positive = consumption; signed AC LOAD/EPS registers preserve
  documented consumption-positive / feedback-negative sign (not inverted).
* Inverter AC active power: positive = delivered towards the AC system.

SOFAR telemetry sign status is provisional/unvalidated in the production
catalogue. Adapters preserve the original decoded value and record every
conversion. SOFAR PCC telemetry (0x0488 and phase registers) is conventionally
positive export / negative import, so the normalizer inverts those values.
Passive target Gdes already uses manufacturer-documented positive import /
negative export and therefore matches normalized PCC sign without inversion.
Battery telemetry/bounds are documented positive charge / negative discharge
and match the normalized battery sign.
"""
from __future__ import annotations

from typing import Any, Mapping

from .models import Measurement, age_seconds, finite_number, parse_timestamp

# source register name -> (normalized name, unit, multiplier, conversion note)
SOURCE_MAP: dict[str, tuple[str, str, int, str]] = {
    "ac_voltage_l1": ("l1_voltage_v", "V", 1,
                      "direct inverter AC voltage L1 magnitude"),
    "ac_voltage_l2": ("l2_voltage_v", "V", 1,
                      "direct inverter AC voltage L2 magnitude"),
    "ac_voltage_l3": ("l3_voltage_v", "V", 1,
                      "direct inverter AC voltage L3 magnitude"),
    "inverter_current_l1": ("l1_current_a", "A", 1,
                            "direct inverter AC current L1 magnitude"),
    "inverter_current_l2": ("l2_current_a", "A", 1,
                            "direct inverter AC current L2 magnitude"),
    "inverter_current_l3": ("l3_current_a", "A", 1,
                            "direct inverter AC current L3 magnitude"),
    "inverter_active_power_l1": (
        "l1_active_power_w", "W", 1,
        "SOFAR output phase P documented discharge/output positive; normalized "
        "inverter AC positive towards AC system (+1)"),
    "inverter_active_power_l2": (
        "l2_active_power_w", "W", 1,
        "SOFAR output phase P documented discharge/output positive; normalized "
        "inverter AC positive towards AC system (+1)"),
    "inverter_active_power_l3": (
        "l3_active_power_w", "W", 1,
        "SOFAR output phase P documented discharge/output positive; normalized "
        "inverter AC positive towards AC system (+1)"),
    "inverter_reactive_power_l1": (
        "l1_reactive_power_var", "var", 1,
        "reported signed reactive power preserved; direction provisional"),
    "inverter_reactive_power_l2": (
        "l2_reactive_power_var", "var", 1,
        "reported signed reactive power preserved; direction provisional"),
    "inverter_reactive_power_l3": (
        "l3_reactive_power_var", "var", 1,
        "reported signed reactive power preserved; direction provisional"),
    "inverter_power_factor_l1_candidate": (
        "l1_power_factor", "1", 1,
        "candidate reported PF preserved; sign/meaning unverified"),
    "inverter_power_factor_l2_candidate": (
        "l2_power_factor", "1", 1,
        "candidate reported PF preserved; sign/meaning unverified"),
    "inverter_power_factor_l3_candidate": (
        "l3_power_factor", "1", 1,
        "candidate reported PF preserved; sign/meaning unverified"),
    "inverter_active_power_total": (
        "inverter_active_power_total_w", "W", 1,
        "SOFAR 0x0485 documented discharge/output positive; normalized inverter "
        "AC positive towards AC system (+1)"),
    "inverter_reactive_power_total": (
        "inverter_reactive_power_total_var", "var", 1,
        "reported signed reactive power preserved; direction provisional"),
    "pcc_active_power_l1": (
        "pcc_l1_active_power_w", "W", -1,
        "SOFAR PCC telemetry convention positive export/negative import inverted "
        "to normalized positive import/negative export (-1); sign unvalidated locally"),
    "pcc_active_power_l2": (
        "pcc_l2_active_power_w", "W", -1,
        "SOFAR PCC telemetry convention positive export/negative import inverted "
        "to normalized positive import/negative export (-1); sign unvalidated locally"),
    "pcc_active_power_l3": (
        "pcc_l3_active_power_w", "W", -1,
        "SOFAR PCC telemetry convention positive export/negative import inverted "
        "to normalized positive import/negative export (-1); sign unvalidated locally"),
    "pcc_reactive_power_l1": (
        "pcc_l1_reactive_power_var", "var", 1,
        "reported signed PCC phase reactive power preserved; direction provisional"),
    "pcc_reactive_power_l2": (
        "pcc_l2_reactive_power_var", "var", 1,
        "reported signed PCC phase reactive power preserved; direction provisional"),
    "pcc_reactive_power_l3": (
        "pcc_l3_reactive_power_var", "var", 1,
        "reported signed PCC phase reactive power preserved; direction provisional"),
    "pcc_power_factor_l1": (
        "pcc_l1_power_factor", "1", 1,
        "reported PCC PF preserved; sign/meaning provisional"),
    "pcc_power_factor_l2": (
        "pcc_l2_power_factor", "1", 1,
        "reported PCC PF preserved; sign/meaning provisional"),
    "pcc_power_factor_l3": (
        "pcc_l3_power_factor", "1", 1,
        "reported PCC PF preserved; sign/meaning provisional"),
    "pcc_active_power_total": (
        "pcc_active_power_total_w", "W", -1,
        "SOFAR 0x0488 telemetry convention positive export/negative import "
        "inverted to normalized positive import/negative export (-1); sign "
        "unvalidated locally and not assumed equal to Passive Gdes convention"),
    "pcc_reactive_power_total": (
        "pcc_reactive_power_total_var", "var", 1,
        "reported signed PCC total reactive power preserved; direction provisional"),
    "pv1_power": ("pv1_power_w", "W", 1,
                  "reported PV interface power; positive generation convention, "
                  "not automatically solar origin"),
    "pv2_power": ("pv2_power_w", "W", 1,
                  "reported PV interface power; positive generation convention, "
                  "not automatically solar origin"),
    "pv_interface_combined_power": ("pv_power_w", "W", 1,
                                    "derived same-block PV interface power; "
                                    "positive generation convention"),
    "battery1_voltage": ("battery_voltage_v", "V", 1,
                         "battery interface voltage magnitude"),
    "battery1_current": (
        "battery_current_a", "A", 1,
        "SOFAR battery current documented charge positive/discharge negative; "
        "matches normalized battery sign (+1)"),
    "battery1_power": (
        "battery_power_w", "W", 1,
        "SOFAR battery power documented charge positive/discharge negative; "
        "matches normalized battery sign (+1)"),
    "battery1_temperature": ("battery_temperature_c", "°C", 1,
                             "battery temperature direct"),
    "battery1_soc": ("battery_soc_pct", "%", 1, "battery SOC direct"),
    "battery1_soh": ("battery_soh_pct", "%", 1, "battery SOH direct"),
    "inverter_operating_state": (
        "inverter_operating_state", "code", 1,
        "inverter operating-state code (2 documented grid-connected on grid)"),
    "dc_bus_voltage": ("dc_bus_voltage_v", "V", 1,
                       "internal DC bus voltage direct"),
    "active_power_load_system_reported": (
        "load_power_w", "W", 1,
        "reported system load power; normalized consumption-positive assumption "
        "not physically validated"),
    "load_active_power_total": (
        "load_active_power_total_w", "W", 1,
        "signed AC LOAD/EPS active power total (I16 x0.01 kW = 10 W/LSB; "
        "documented consumption positive / feedback negative; sign preserved, "
        "not independently validated locally)"),
    "load_active_power_l1": (
        "load_l1_active_power_w", "W", 1,
        "signed AC LOAD/EPS active power L1 (I16 x0.01 kW = 10 W/LSB; "
        "documented consumption positive / feedback negative; sign preserved)"),
    "load_active_power_l2": (
        "load_l2_active_power_w", "W", 1,
        "signed AC LOAD/EPS active power L2 (I16 x0.01 kW = 10 W/LSB; "
        "documented consumption positive / feedback negative; sign preserved)"),
    "load_active_power_l3": (
        "load_l3_active_power_w", "W", 1,
        "signed AC LOAD/EPS active power L3 (I16 x0.01 kW = 10 W/LSB; "
        "documented consumption positive / feedback negative; sign preserved)"),
    "active_power_external_generation_reported": (
        "external_generation_power_w", "W", 1,
        "reported external generation power; does not establish solar origin"),
}

# Extra normalized fields that may be supplied by an adapter (for example
# recorded diagnostics/metadata or a synthetic/independent source).
EXTRA_FIELDS: dict[str, tuple[str, str]] = {
    "pv_power_w": ("W", "PV power total when supplied by adapter"),
    "battery_charge_limit_w": ("W", "available battery charging power limit"),
    "battery_discharge_limit_w": ("W", "available battery discharging power limit"),
    "battery_charge_limit_w_derived": ("W", "derived battery charging power candidate"),
    "battery_discharge_limit_w_derived": ("W", "derived battery discharging power candidate"),
    "battery_charge_limit_a": ("A", "available battery charging current limit"),
    "battery_discharge_limit_a": ("A", "available battery discharging current limit"),
    "battery_configured_charge_limit_a": ("A", "inverter-held configured charge current limit"),
    "battery_configured_discharge_limit_a": ("A", "inverter-held configured discharge current limit"),
    "bms_restrictions": ("flags", "available BMS restriction indicators"),
    "bms_alarm_raw": ("flags", "raw BMS protection/alarm words; bit meanings unresolved"),
    "bms_charge_enable": ("boolean", "explicit BMS charge-enable evidence when available"),
    "bms_discharge_enable": ("boolean", "explicit BMS discharge-enable evidence when available"),
    "bms_charge_permission": ("permission", "explicit BMS charging permission when available"),
    "bms_discharge_permission": ("permission", "explicit BMS discharging permission when available"),
    "bms_communication_status": ("status", "BMS communication status when available"),
    "bms_protection_state": ("status", "BMS protection state when available"),
    "fault_indicators": ("flags", "fault/warning indicator summary"),
    "energy_management_mode": ("mode", "inverter energy/storage mode when available"),
    "pcc_l1_voltage_v": ("V", "direct PCC voltage when available"),
    "pcc_l2_voltage_v": ("V", "direct PCC voltage when available"),
    "pcc_l3_voltage_v": ("V", "direct PCC voltage when available"),
    "emonio_l1_voltage_v": ("V", "independent Emonio P3 L1/phase A RMS voltage"),
    "emonio_l1_current_a": ("A", "independent Emonio P3 L1/phase A RMS current"),
    "emonio_l1_active_power_w": ("W", "independent Emonio P3 L1/phase A signed active power"),
    "emonio_l1_reactive_power_var": ("var", "independent Emonio P3 L1/phase A signed reactive power"),
    "emonio_l1_apparent_power_va": ("VA", "independent Emonio P3 L1/phase A reported apparent power"),
    "emonio_l1_power_factor": ("1", "independent Emonio P3 L1/phase A power factor"),
    "emonio_l2_voltage_v": ("V", "independent Emonio P3 L2/phase B RMS voltage"),
    "emonio_l2_current_a": ("A", "independent Emonio P3 L2/phase B RMS current"),
    "emonio_l2_active_power_w": ("W", "independent Emonio P3 L2/phase B signed active power"),
    "emonio_l2_reactive_power_var": ("var", "independent Emonio P3 L2/phase B signed reactive power"),
    "emonio_l2_apparent_power_va": ("VA", "independent Emonio P3 L2/phase B reported apparent power"),
    "emonio_l2_power_factor": ("1", "independent Emonio P3 L2/phase B power factor"),
    "emonio_l3_voltage_v": ("V", "independent Emonio P3 L3/phase C RMS voltage"),
    "emonio_l3_current_a": ("A", "independent Emonio P3 L3/phase C RMS current"),
    "emonio_l3_active_power_w": ("W", "independent Emonio P3 L3/phase C signed active power"),
    "emonio_l3_reactive_power_var": ("var", "independent Emonio P3 L3/phase C signed reactive power"),
    "emonio_l3_apparent_power_va": ("VA", "independent Emonio P3 L3/phase C reported apparent power"),
    "emonio_l3_power_factor": ("1", "independent Emonio P3 L3/phase C power factor"),
    "emonio_total_voltage_v": ("V", "independent Emonio P3 TOTAL RMS voltage"),
    "emonio_total_current_a": ("A", "independent Emonio P3 TOTAL RMS current"),
    "emonio_total_active_power_w": ("W", "independent Emonio P3 TOTAL signed active power"),
    "emonio_total_reactive_power_var": ("var", "independent Emonio P3 TOTAL signed reactive power"),
    "emonio_total_apparent_power_va": ("VA", "independent Emonio P3 TOTAL reported apparent power"),
    "emonio_total_power_factor": ("1", "independent Emonio P3 TOTAL power factor"),
    "emonio_frequency_hz": ("Hz", "independent Emonio P3 frequency"),
    "emonio_total_energy_kwh": ("kWh", "independent Emonio P3 reported energy"),
}

NON_NUMERIC_FIELDS = frozenset({
    "fault_indicators", "bms_restrictions", "bms_alarm_raw",
    "bms_charge_enable", "bms_discharge_enable", "bms_charge_permission",
    "bms_discharge_permission", "bms_communication_status",
    "bms_protection_state",
})

NORMALIZED_FIELDS: dict[str, str] = {
    normalized: unit for normalized, unit, _mult, _note in SOURCE_MAP.values()
}
NORMALIZED_FIELDS.update({name: unit for name, (unit, _) in EXTRA_FIELDS.items()})


def normalize_channels(channels: Mapping[str, Mapping[str, Any]], *,
                       reference_time: str, source: str,
                       default_age_seconds: float | None = None,
                       include_missing: bool = True) -> dict[str, Measurement]:
    """Convert source channel records into normalized measurement objects.

    Each source record carries at least ``value``. Optional fields:
    observed_at, cycle_id, measurement_id, block_id, quality (source quality:
    valid/missing/unsupported/invalid/stale/derived), capability_status,
    unit, source. Original raw_value is preserved when sign conversion occurs.
    """
    normalized: dict[str, Measurement] = {}
    if include_missing:
        for name, unit in NORMALIZED_FIELDS.items():
            normalized[name] = Measurement(
                name=name, value=None, unit=unit, quality="missing",
                source=source)
    for source_name, record in channels.items():
        mapping = SOURCE_MAP.get(source_name)
        if mapping is None:
            # Extra adapter-provided normalized fields use their own name.
            if source_name in EXTRA_FIELDS:
                normalized_name, unit = source_name, EXTRA_FIELDS[source_name][0]
                multiplier = 1
                conversion = "adapter-supplied normalized value"
            else:
                continue
        else:
            normalized_name, unit, multiplier, conversion = mapping
        raw_quality = record.get("quality", "valid")
        capability_status = record.get("capability_status")
        if capability_status == "unsupported" or raw_quality == "unsupported":
            quality = "unsupported"
        elif raw_quality in ("missing", "stale", "invalid", "derived", "valid"):
            quality = raw_quality
        else:
            quality = "invalid"
        raw_value = record.get("value")
        if normalized_name in NON_NUMERIC_FIELDS:
            value = raw_value if quality in ("valid", "derived") else None
        else:
            if quality in ("valid", "derived") and not finite_number(raw_value):
                quality = "invalid"
            value = (raw_value * multiplier if quality in ("valid", "derived") else None)
        observed_at = record.get("observed_at")
        age = record.get("age_s")
        if age is None and observed_at is not None:
            age = age_seconds(observed_at, reference_time)
        if age is None and default_age_seconds is not None:
            age = default_age_seconds
        provenance = {
            "source_channel": source_name,
            "source_unit": record.get("unit"),
            "sign_multiplier": multiplier,
            "sign_conversion": conversion,
            "source_quality": raw_quality,
            "capability_status": capability_status,
            "record": {key: record.get(key) for key in (
                "raw_address", "raw_words", "catalogue_id", "catalogue_version",
                "semantic_status", "validation_status", "sign_status",
            ) if key in record},
        }
        normalized[normalized_name] = Measurement(
            name=normalized_name, value=value, unit=unit, quality=quality,
            source=record.get("source", source), observed_at=observed_at,
            age_s=age, cycle_id=record.get("cycle_id"),
            measurement_id=record.get("measurement_id"),
            block_id=record.get("block_id"), raw_value=raw_value,
            sign_conversion=conversion, provenance=provenance)
    return normalized


def compute_pv_total(channels: Mapping[str, Mapping[str, Any]]) -> dict[str, Any] | None:
    """Calculate PV interface total only when both PV channels are usable."""
    first, second = channels.get("pv1_power"), channels.get("pv2_power")
    if not first or not second:
        return None
    if any((item.get("quality", "valid") != "valid" or
            item.get("capability_status") == "unsupported" or
            not finite_number(item.get("value"))) for item in (first, second)):
        return None
    if (first.get("cycle_id") != second.get("cycle_id") or
            first.get("block_id") != second.get("block_id")):
        return None
    result = {
        "value": first["value"] + second["value"], "unit": "W",
        "source": "calculated_from_pv1_pv2_same_block",
        "observed_at": max(first.get("observed_at") or "",
                           second.get("observed_at") or "") or None,
        "cycle_id": first.get("cycle_id"), "block_id": first.get("block_id"),
        "quality": "derived",
    }
    return result
