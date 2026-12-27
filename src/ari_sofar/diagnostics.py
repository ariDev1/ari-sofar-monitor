"""Reviewed, mask-gated extended diagnostics on the owning electrical worker.

This module is a research/evidence layer.  It never changes the essential
AC/PV/battery request plan, never writes a register, never selects a firmware
page and never scans an address.  The catalogue below is documentation; the
fixed ``PLANS`` tuple is the reviewed request allowlist.  A block is requested
only after its capability mask has answered and every address in the block is
declared supported.

Raw words are persisted before decoding.  Multi-field blocks are stored as one
``auxiliary_values`` row whose JSON payload keeps each field's original word
offset, scale, unit, source and semantic status.  Existing inverter-origin
measurements are never replaced by these diagnostic values.
"""
from .acquisition_control import AcquisitionPaused
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import time
from typing import Mapping
import uuid

from .acquisition import _serialized_channel
from .auxiliary import (load_auxiliary, mask_self_bits_set,
                        mask_supports)
from .control.freshness import DEFAULT_FRESHNESS_POLICY
from .control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    interpret_bms_low_temperature_indication,
)
from .auxiliary_probe import auxiliary_read, read_failure_outcome
from .bms_telemetry import (
    BMS_REALTIME_ADDRESS, BMS_REALTIME_COUNT, field_metadata as bms_field_metadata,
    raw_integer as bms_raw_integer,
)
from .decoder import decode_words
from .faults import (FAULT_MAP_FIRMWARE_APPLICABILITY, FAULT_MAP_SOURCE,
                     FAULT_MAP_VERSION, decode_fault_words)
from .measurements import BlockResult

DIAGNOSTIC_DECODER_VERSION = "ari-sofar-diagnostics/0.1.0"
DIAGNOSTIC_CATALOGUE_ID = "sofar_g3_aux_122_research"
DIAGNOSTIC_CATALOGUE_VERSION = "0.5.0-candidate6"
CONTROL_DIAGNOSTIC_CATALOGUE_VERSION = "0.7.0-candidate8"
EXTENDED_SCHEDULING_CATALOGUE_VERSION = "0.8.0-candidate9"
REMOTE_ON_OFF_CATALOGUE_VERSION = "0.9.0-candidate10"
TOU_TIMED_PEAK_CATALOGUE_VERSION = "0.10.0-candidate11"
TOU_TIMED_PEAK_DECODER_VERSION = "tou-timed-peak-candidates/1"
SUPPORTED_DIAGNOSTIC_CATALOGUE_VERSIONS = (
    DIAGNOSTIC_CATALOGUE_VERSION, CONTROL_DIAGNOSTIC_CATALOGUE_VERSION,
    EXTENDED_SCHEDULING_CATALOGUE_VERSION, REMOTE_ON_OFF_CATALOGUE_VERSION,
    TOU_TIMED_PEAK_CATALOGUE_VERSION)
CONTROL_CATALOGUE_VERSIONS = (
    CONTROL_DIAGNOSTIC_CATALOGUE_VERSION, EXTENDED_SCHEDULING_CATALOGUE_VERSION,
    REMOTE_ON_OFF_CATALOGUE_VERSION, TOU_TIMED_PEAK_CATALOGUE_VERSION)
CONTROL_MASK_REVALIDATE_S = 300.0

FALLBACK_LATENCY_S = 0.15
LATENCY_WINDOW_S = 120.0
LATENCY_HISTORY = 10


@dataclass(frozen=True)
class DiagnosticBlock:
    """One physical FC03 request and the reviewed definitions it contains."""

    name: str
    address: int
    count: int
    definition_ids: tuple[str, ...]
    mask_address: int
    kind: str
    single: bool = False
    mask_exception: bool = False
    # Stable reviewed parent plan-block identity, preserved when a multiword
    # block is split into partial-mask sub-block requests.
    plan_block_name: str | None = None
    plan_block_address: int | None = None
    plan_block_count: int | None = None


@dataclass(frozen=True)
class DiagnosticPlan:
    name: str
    interval_s: float
    blocks: tuple[DiagnosticBlock, ...]
    description: str


def _fault_blocks():
    first = tuple(f"fault_word_{index}" for index in range(1, 19))
    second = tuple(f"fault_word_{index}" for index in range(19, 31))
    return (
        DiagnosticBlock("fault_words_1_18", 0x0405, 18, first, 0x0400, "fault"),
        DiagnosticBlock("fault_words_19_30", 0x0432, 12, second, 0x0400, "fault"),
    )


PLANS = (
    DiagnosticPlan(
        "fault_status", 60.0, _fault_blocks(),
        "30 documented inverter fault words; V1.22 bit map, firmware applicability unverified"),
    DiagnosticPlan(
        "internal", 60.0,
        (DiagnosticBlock("internal_a", 0x06C4, 8,
                         ("leakage_current", "bus_balance_current",
                          "dc_current_r", "dc_current_s", "dc_current_t",
                          "dc_voltage_r", "dc_voltage_s", "dc_voltage_t"),
                         0x06C0, "internal"),
         DiagnosticBlock("internal_b", 0x06CD, 4,
                         ("bus_voltage_positive", "bus_voltage_negative",
                          "bus_voltage_llc", "buck_boost_current"),
                         0x06C0, "internal")),
        "Internal electrical diagnostics; 0x06CC remains the existing live DC bus"),
    DiagnosticPlan(
        "energy", 300.0,
        (DiagnosticBlock("energy_statistics", 0x0684, 24,
                         ("pv_energy_today", "pv_energy_total",
                          "load_energy_today", "load_energy_total",
                          "grid_purchase_daily", "grid_purchase_total",
                          "grid_feed_in_daily", "grid_feed_in_total",
                          "battery_charge_daily", "battery_charge_total_lifetime",
                          "battery_discharge_daily", "battery_discharge_total_lifetime"),
                         0x0680, "energy"),),
        "Twelve device-reported energy counters; not sample-integrated energy"),
    DiagnosticPlan(
        "bms", 300.0,
        (DiagnosticBlock("bms_realtime", 0x900E, 8,
                         ("bms_realtime_capacity", "bms_total_voltage",
                          "bms_total_current", "bms_cell_average_temperature",
                          "bms_soc", "bms_soh", "bms_protection_0",
                          "bms_protection_1"), 0x9000, "bms"),
         DiagnosticBlock("bms_version", 0x9018, 4,
                         ("bms_version_stage", "bms_version_major",
                          "bms_version_custom", "bms_version_minor"),
                         0x9000, "bms")),
        "Independent BMS real-time, protection and version evidence"),
    DiagnosticPlan(
        "system", 300.0,
        (DiagnosticBlock("grid_connection_countdown", 0x0417, 1,
                         ("grid_connection_countdown",), 0x0400, "system"),
         DiagnosticBlock("temperature", 0x0418, 11,
                         ("ambient_temperature_1", "ambient_temperature_2",
                          "heatsink_temperature_1", "heatsink_temperature_2",
                          "heatsink_temperature_3", "heatsink_temperature_4",
                          "heatsink_temperature_5", "heatsink_temperature_6",
                          "module_temperature_1", "module_temperature_2",
                          "module_temperature_3"), 0x0400, "system"),
         DiagnosticBlock("runtime", 0x0426, 6,
                         ("generation_time_today", "generation_time_total",
                          "service_time_total", "insulation_resistance"),
                         0x0400, "system"),
         DiagnosticBlock("inverter_clock", 0x042C, 6,
                         ("inverter_clock_year", "inverter_clock_month",
                          "inverter_clock_date", "inverter_clock_hour",
                          "inverter_clock_minute", "inverter_clock_second"),
                         0x0400, "system")),
        "Temperatures, insulation resistance, runtime and inverter clock"),
    DiagnosticPlan(
        "battery_limits", 3600.0,
        (DiagnosticBlock("battery_current_limits", 0x0644, 2,
                         ("battery_charge_current_limit",
                          "battery_discharge_current_limit"),
                         0x0640, "battery_limits"),),
        "Documented battery/pack charge and discharge current limits"),
    DiagnosticPlan(
        "battery_protocol", 3600.0,
        (DiagnosticBlock("bms_communication_protocol", 0x1046, 1,
                         ("bms_communication_protocol",), 0x1040,
                         "battery_configuration", single=True),),
        "Inverter-held BMS communication protocol selection"),
    DiagnosticPlan(
        "pcc_source", 3600.0,
        (DiagnosticBlock("ct_ratio", 0x1062, 1, ("ct_ratio",),
                         0x1040, "measurement_system", single=True),
         DiagnosticBlock("pcc_measurement_source_mode", 0x1060, 1,
                         ("pcc_measurement_source_mode",), 0x1040,
                         "measurement_system", single=True,
                         mask_exception=True)),
        "PCC sample mode and CT ratio; 0x1060 requires an explicit mask exception"),
)

# Phase 4.1 reviewed read-only control-readiness schedule.  This versioned plan
# set is selected only for candidate8; the immutable candidate6 PLANS above
# remains the documented v0.6.4 schedule for compatibility and stored evidence.
CONTROL_PLANS = (
    DiagnosticPlan(
        "fault_status", 10.0, _fault_blocks(),
        "30 reviewed inverter fault words (mask-supported ranges); V1.22 map, firmware applicability unverified"),
    DiagnosticPlan(
        "bms", 10.0,
        (DiagnosticBlock("bms_realtime", 0x900E, 8,
                         ("bms_realtime_capacity", "bms_total_voltage",
                          "bms_total_current", "bms_cell_average_temperature",
                          "bms_soc", "bms_soh", "bms_protection_0",
                          "bms_protection_1"), 0x9000, "bms"),
         DiagnosticBlock("bms_alarms", 0x9016, 2, ("bms_alarms",),
                         0x9000, "bms")),
        "Independent BMS real-time, protection and alarm words; bit 12 / combined U32 bit 28 = Battery low-temperature charging indication with firmware-default hysteresis; other bit meanings unresolved"),
    DiagnosticPlan(
        "battery_limits", 5.0,
        (DiagnosticBlock("battery_current_limits", 0x0644, 2,
                         ("battery_charge_current_limit",
                          "battery_discharge_current_limit"),
                         0x0640, "battery_limits"),),
        "Documented pack charge/discharge current limits; dynamic BMS authority unverified"),
    DiagnosticPlan(
        "energy_storage_mode", 5.0,
        (DiagnosticBlock("energy_storage_mode", 0x1110, 1,
                         ("energy_storage_mode",), 0x1100, "energy_management",
                         single=True),),
        "Current energy storage operating mode (0 self-use ... 4 peak-shaving)"),
    DiagnosticPlan(
        "passive_configuration", 10.0,
        (DiagnosticBlock("passive_timeout_group", 0x1184, 2,
                         ("passive_timeout", "passive_timeout_action"),
                         0x1180, "passive_mode"),
         DiagnosticBlock("passive_setpoints", 0x1187, 6,
                         ("passive_manual_gdes", "passive_battery_min",
                          "passive_battery_max"), 0x1180, "passive_mode")),
        "Passive Mode timeout/fallback and Gdes/Blo/Bup readback (FC03 only)"),
    DiagnosticPlan(
        "bms_version", 300.0,
        (DiagnosticBlock("bms_version", 0x9018, 4,
                         ("bms_version_stage", "bms_version_major",
                          "bms_version_custom", "bms_version_minor"),
                         0x9000, "bms"),),
        "BMS version components; encoding unresolved"),
    DiagnosticPlan(
        "battery_configured_limits", 3600.0,
        (DiagnosticBlock("battery_configured_limits", 0x104B, 2,
                         ("battery_max_charge_current",
                          "battery_max_discharge_current"),
                         0x1040, "battery_configuration"),),
        "Inverter-held configured battery current limits; static configuration context, not dynamic BMS permission"),
    DiagnosticPlan(
        "internal", 60.0,
        (DiagnosticBlock("internal_a", 0x06C4, 8,
                         ("leakage_current", "bus_balance_current",
                          "dc_current_r", "dc_current_s", "dc_current_t",
                          "dc_voltage_r", "dc_voltage_s", "dc_voltage_t"),
                         0x06C0, "internal"),
         DiagnosticBlock("internal_b", 0x06CD, 4,
                         ("bus_voltage_positive", "bus_voltage_negative",
                          "bus_voltage_llc", "buck_boost_current"),
                         0x06C0, "internal")),
        "Internal electrical diagnostics; 0x06CC remains the existing live DC bus"),
    DiagnosticPlan(
        "energy", 300.0,
        (DiagnosticBlock("energy_statistics", 0x0684, 24,
                         ("pv_energy_today", "pv_energy_total",
                          "load_energy_today", "load_energy_total",
                          "grid_purchase_daily", "grid_purchase_total",
                          "grid_feed_in_daily", "grid_feed_in_total",
                          "battery_charge_daily", "battery_charge_total_lifetime",
                          "battery_discharge_daily", "battery_discharge_total_lifetime"),
                         0x0680, "energy"),),
        "Twelve device-reported energy counters; not sample-integrated energy"),
    DiagnosticPlan(
        "system", 300.0,
        (DiagnosticBlock("grid_connection_countdown", 0x0417, 1,
                         ("grid_connection_countdown",), 0x0400, "system"),
         DiagnosticBlock("temperature", 0x0418, 11,
                         ("ambient_temperature_1", "ambient_temperature_2",
                          "heatsink_temperature_1", "heatsink_temperature_2",
                          "heatsink_temperature_3", "heatsink_temperature_4",
                          "heatsink_temperature_5", "heatsink_temperature_6",
                          "module_temperature_1", "module_temperature_2",
                          "module_temperature_3"), 0x0400, "system"),
         DiagnosticBlock("runtime", 0x0426, 6,
                         ("generation_time_today", "generation_time_total",
                          "service_time_total", "insulation_resistance"),
                         0x0400, "system"),
         DiagnosticBlock("inverter_clock", 0x042C, 6,
                         ("inverter_clock_year", "inverter_clock_month",
                          "inverter_clock_date", "inverter_clock_hour",
                          "inverter_clock_minute", "inverter_clock_second"),
                         0x0400, "system")),
        "Temperatures, insulation resistance, runtime and inverter clock"),
    DiagnosticPlan(
        "battery_protocol", 3600.0,
        (DiagnosticBlock("bms_communication_protocol", 0x1046, 1,
                         ("bms_communication_protocol",), 0x1040,
                         "battery_configuration", single=True),),
        "Inverter-held BMS communication protocol selection"),
    DiagnosticPlan(
        "pcc_source", 3600.0,
        (DiagnosticBlock("ct_ratio", 0x1062, 1, ("ct_ratio",),
                         0x1040, "measurement_system", single=True),
         DiagnosticBlock("pcc_measurement_source_mode", 0x1060, 1,
                         ("pcc_measurement_source_mode",), 0x1040,
                         "measurement_system", single=True,
                         mask_exception=True)),
        "PCC sample mode and CT ratio; 0x1060 requires an explicit mask exception"),
)
# Candidate9 adds only the V1.41/V1.43 extended Passive scheduling read-only
# intervals. Existing candidate8 plans remain unchanged.
EXTENDED_PASSIVE_PLAN = DiagnosticPlan(
    "passive_scheduling", 10.0,
    (DiagnosticBlock("passive_scheduling_block", 0x1187, 10,
                     ("passive_manual_gdes", "passive_battery_min",
                      "passive_battery_max", "passive_allowed_feed_in",
                      "passive_allowed_grid_import"), 0x1180, "passive_mode"),
     DiagnosticBlock("passive_allowed_feed_in", 0x118D, 2,
                     ("passive_allowed_feed_in",), 0x1180, "passive_mode"),
     DiagnosticBlock("passive_allowed_grid_import", 0x118F, 2,
                     ("passive_allowed_grid_import",), 0x1180, "passive_mode")),
    "V1.41/V1.43 Passive scheduling block 0x1187/10 and extended field reads")
# Place the extended scheduling plan before the long-interval tail plans so it
# receives a normal cycle slot (a deferred tail plan stays active and blocks
# later plans in tuple order).
CONTROL_PLANS_CANDIDATE9 = (
    *CONTROL_PLANS[:5], EXTENDED_PASSIVE_PLAN, *CONTROL_PLANS[5:])
# Candidate10 adds only the reviewed 0x1104/1 remote on/off read-only interval.
REMOTE_ON_OFF_PLAN = DiagnosticPlan(
    "remote_on_off", 10.0,
    (DiagnosticBlock("remote_on_off_control", 0x1104, 1,
                     ("remote_on_off_control",), 0x1100, "remote_control",
                     single=True),),
    "Remote on/off control 0x1104/1 readback; FC03 only, mask-gated")
CONTROL_PLANS_CANDIDATE10 = (
    *CONTROL_PLANS_CANDIDATE9[:4], REMOTE_ON_OFF_PLAN,
    *CONTROL_PLANS_CANDIDATE9[4:])
# Candidate11 adds only an infrequent (6 h) mask-gated read-only plan for
# TOU/timed/Peak Shaving settings already present in the reviewed 40-interval
# gateway read allowlist. No write rule, selector write or mode command exists.
TOU_TIMED_PEAK_PLAN = DiagnosticPlan(
    "tou_timed_peak", 21600.0,
    (DiagnosticBlock("tou_timed_selector", 0x1111, 1,
                     ("tou_timed_selector",), 0x1100, "tou_timed_peak",
                     single=True),
     DiagnosticBlock("timed_control_enable", 0x1112, 1,
                     ("timed_control_enable",), 0x1100, "tou_timed_peak",
                     single=True),
     DiagnosticBlock("timed_tou_rule_block", 0x1113, 13,
                     tuple(f"timed_rule_word_{address:04x}"
                           for address in range(0x1113, 0x1120)),
                     0x1100, "tou_timed_peak"),
     DiagnosticBlock("tou_rule_block", 0x1120, 16,
                     tuple(f"tou_rule_word_{address:04x}"
                           for address in range(0x1120, 0x1130)),
                     0x1100, "tou_timed_peak"),
     DiagnosticBlock("peak_shaving_thresholds", 0x1130, 4,
                     ("peak_shaving_max_import_power_w",
                      "peak_shaving_max_export_power_w"),
                     0x1100, "tou_timed_peak")),
    "TOU, timed-operation and Peak Shaving read-only settings; mask-gated "
    "FC03 evidence every 6 h (no polling-rate increase, no writes)")
# Place the infrequent plan first so its 6 h snapshots are not starved by
# repeating 5/10 s plans on slower transports, while preserving the relative
# order and definitions of every existing candidate10 plan.
CONTROL_PLANS_CANDIDATE11 = (
    TOU_TIMED_PEAK_PLAN, *CONTROL_PLANS_CANDIDATE10)
PLAN_BY_NAME = {plan.name: plan for plan in PLANS}
CONTROL_PLAN_BY_NAME = {plan.name: plan for plan in CONTROL_PLANS}
CONTROL_PLAN_BY_NAME_CANDIDATE9 = {
    plan.name: plan for plan in CONTROL_PLANS_CANDIDATE9}
CONTROL_PLAN_BY_NAME_CANDIDATE10 = {
    plan.name: plan for plan in CONTROL_PLANS_CANDIDATE10}
CONTROL_PLAN_BY_NAME_CANDIDATE11 = {
    plan.name: plan for plan in CONTROL_PLANS_CANDIDATE11}


def plans_for_catalogue(catalogue):
    if catalogue.version == TOU_TIMED_PEAK_CATALOGUE_VERSION:
        return CONTROL_PLANS_CANDIDATE11
    if catalogue.version == REMOTE_ON_OFF_CATALOGUE_VERSION:
        return CONTROL_PLANS_CANDIDATE10
    if catalogue.version == EXTENDED_SCHEDULING_CATALOGUE_VERSION:
        return CONTROL_PLANS_CANDIDATE9
    if catalogue.version == CONTROL_DIAGNOSTIC_CATALOGUE_VERSION:
        return CONTROL_PLANS
    if catalogue.version == DIAGNOSTIC_CATALOGUE_VERSION:
        return PLANS
    raise ValueError(
        f"Unsupported diagnostic catalogue version: {catalogue.version}")


def plan_for_version(catalogue_version, plan_name):
    if catalogue_version == TOU_TIMED_PEAK_CATALOGUE_VERSION:
        return (CONTROL_PLAN_BY_NAME_CANDIDATE11.get(plan_name) or
                CONTROL_PLAN_BY_NAME_CANDIDATE10.get(plan_name) or
                CONTROL_PLAN_BY_NAME_CANDIDATE9.get(plan_name) or
                PLAN_BY_NAME.get(plan_name))
    if catalogue_version == REMOTE_ON_OFF_CATALOGUE_VERSION:
        return (CONTROL_PLAN_BY_NAME_CANDIDATE10.get(plan_name) or
                CONTROL_PLAN_BY_NAME_CANDIDATE9.get(plan_name) or
                PLAN_BY_NAME.get(plan_name))
    if catalogue_version == EXTENDED_SCHEDULING_CATALOGUE_VERSION:
        return (CONTROL_PLAN_BY_NAME_CANDIDATE9.get(plan_name) or
                PLAN_BY_NAME.get(plan_name))
    if catalogue_version == CONTROL_DIAGNOSTIC_CATALOGUE_VERSION:
        return CONTROL_PLAN_BY_NAME.get(plan_name) or PLAN_BY_NAME.get(plan_name)
    return PLAN_BY_NAME.get(plan_name)
# Fields that may be requested from stored diagnostic evidence for history. The
# set is derived from the reviewed plans, never from arbitrary JSON paths.
HISTORY_FIELDS = {
    f"diagnostics_{plan.name}": tuple(sorted({
        field for block in plan.blocks for field in block.definition_ids}))
    for plan in PLANS
}

CONTROL_HISTORY_FIELDS = {
    f"diagnostics_{plan.name}": tuple(sorted({
        field for block in plan.blocks for field in block.definition_ids}))
    for plan in CONTROL_PLANS_CANDIDATE11
}
MASK_DEFINITIONS = {
    0x0400: "realtime_sysinfo_mask",
    0x06C0: "internal_measurement_mask",
    0x0680: "energy_statistics_mask",
    0x9000: "bms_system_mask",
    0x0640: "battery_totals_mask",
    0x1040: "config_battery_mask",
    0x1100: "remote_control_mask",
    0x1180: "remote3_mask",
}

# Control freshness deadlines per reviewed diagnostic plan.  Scheduling and
# timeout readbacks use the reviewed 60 s control preflight window; other plans
# derive directly from the single measurement freshness policy.
CONTROL_PLAN_MEASUREMENT = {
    "fault_status": "fault_indicators",
    "bms": "bms_alarm_raw",
    "battery_limits": "battery_charge_limit_w",
    "energy_storage_mode": "energy_management_mode",
    "passive_configuration": None,
    "passive_scheduling": None,
}
CONTROL_SCHEDULE_EVIDENCE_DEADLINE_S = 60.0


def control_plan_deadline_s(plan_name):
    if plan_name in ("passive_configuration", "passive_scheduling"):
        return CONTROL_SCHEDULE_EVIDENCE_DEADLINE_S
    measurement = CONTROL_PLAN_MEASUREMENT.get(plan_name)
    if measurement is None:
        return None
    return DEFAULT_FRESHNESS_POLICY.rule_for(measurement).control_max_age_s


def interpret_system_time_of_day(raw_words):
    """Versioned candidate for 0x0426, documented as generation time today.

    In every stored paired observation the raw value equalled the inverter
    clock's minutes since local midnight (offset below two minutes) and it
    advanced with elapsed wall time, including at night with no generation.  The
    documented "generation time today" definition is retained; this is a
    separate, clearly labelled candidate that is never used as a measurement.
    """
    # ``raw_words`` may be the single stored word or the whole reviewed 0x0426
    # block; 0x0426 is the first word of that block.
    if not raw_words:
        return None
    minutes = raw_words[0]
    if not isinstance(minutes, int) or not 0 <= minutes < 24 * 60:
        return None
    return {
        "minutes_since_midnight": minutes,
        "value": f"{minutes // 60:02d}:{minutes % 60:02d}",
        "unit": "local time of day",
        "status": "observed_candidate_not_validated",
        "decoder_version": "inverter-time-of-day/1",
        "evidence": ("paired stored runtime/clock block observations; offset below "
                     "two minutes; increments follow elapsed time"),
        "documented_definition": ("generation_time_today (manufacturer sheet); "
                                  "retained unchanged in the catalogue"),
        "timezone": "not established by the device",
    }


# Reviewed, versioned field interpretations applied to a stored block.  The raw
# words and the catalogue field remain authoritative evidence.
BLOCK_INTERPRETATIONS = {
    "runtime": (("generation_time_today", interpret_system_time_of_day),),
    "bms_alarms": (
        ("bms_low_temperature_charging",
         interpret_bms_low_temperature_indication),),
}


def interpret_battery_total_power(raw_words):
    """Versioned signed interpretation of the existing 0x0667 raw word.

    The stored catalogue definition remains U16 raw; this layer adds the
    documented V1.22 I16 x 0.1 kW candidate without rewriting prior evidence.
    """
    if not raw_words or len(raw_words) != 1:
        return None
    raw = raw_words[0]
    if not isinstance(raw, int) or not 0 <= raw <= 0xFFFF:
        return None
    signed = raw - 0x10000 if raw >= 0x8000 else raw
    return {
        "raw_word": raw,
        "signed_i16_candidate": signed,
        "scaled_value_candidate": round(signed * 0.1, 10),
        "unit": "kW",
        "scale": 0.1,
        "data_type": "I16",
        "decoder_version": "battery-total-power/1",
        "status": "candidate_signed_interpretation",
        "sign_status": "documented_charge_positive_discharge_negative_unvalidated",
        "source": ("SOFAR G3 V1.22 sheet 3 row 199, Power_Bat_Total "
                   "(I16 x0.1 kW); existing stored definition remains U16 raw"),
    }


def load_diagnostic_catalogue(path):
    catalogue = load_auxiliary(path)
    if (catalogue.id != DIAGNOSTIC_CATALOGUE_ID or
            catalogue.version not in SUPPORTED_DIAGNOSTIC_CATALOGUE_VERSIONS):
        raise ValueError(
            f"Diagnostics require {DIAGNOSTIC_CATALOGUE_ID}@"
            + " or @".join(SUPPORTED_DIAGNOSTIC_CATALOGUE_VERSIONS))
    return catalogue


def _definitions(catalogue):
    return {definition.id: definition for definition in catalogue.definitions}


def validate_plans(catalogue, plans=None):
    definitions = _definitions(catalogue)
    expected = set()
    for plan in (PLANS if plans is None else plans):
        for block in plan.blocks:
            if block.count <= 0 or block.address < 0 or block.address + block.count > 0x10000:
                raise ValueError(f"{block.name}: invalid range")
            if block.mask_address not in MASK_DEFINITIONS:
                raise ValueError(f"{block.name}: unreviewed mask address")
            if MASK_DEFINITIONS[block.mask_address] not in definitions:
                raise ValueError(f"{block.name}: missing mask definition")
            if block.single and len(block.definition_ids) != 1:
                raise ValueError(f"{block.name}: single block must name one definition")
            for definition_id in block.definition_ids:
                definition = definitions.get(definition_id)
                if definition is None:
                    raise ValueError(f"{block.name}: missing definition {definition_id}")
                if not (block.address <= definition.address and
                        definition.address + definition.count <= block.address + block.count):
                    raise ValueError(f"{block.name}: {definition_id} outside block")
                expected.add(definition_id)
    return definitions, expected


def supported_block_runs(block, mask_words):
    """Split a reviewed block into contiguous mask-supported runs.

    A run never contains a word whose mask bit is clear.  Multiword fields are
    decoded only when all their words are present in the returned run.
    """
    runs = []
    current = None
    for offset in range(block.count):
        address = block.address + offset
        try:
            supported = mask_supports(mask_words, block.mask_address, address)
        except ValueError:
            supported = False
        if supported:
            if current is None:
                current = [address, 0]
            current[1] += 1
        elif current is not None:
            runs.append(tuple(current))
            current = None
    if current is not None:
        runs.append(tuple(current))
    return tuple(runs)


def _field_payload(definition, block_address, words, *,
                   firmware=None, protocol_version=None):
    offset = definition.address - block_address
    raw = tuple(words[offset:offset + definition.count])
    scaling = bms_field_metadata(definition.id, firmware, protocol_version)
    effective_scale = (scaling["firmware_scale"] if scaling
                       else definition.scale)
    value = decode_words(raw, definition.data_type, effective_scale,
                         definition.word_order)
    payload = {
        "parameter_id": definition.id,
        "address": definition.address,
        "word_offset": offset,
        "word_count": definition.count,
        "raw_words": list(raw),
        "value": value,
        "unit": definition.unit,
        "scale": effective_scale,
        "data_type": definition.data_type,
        "definition_source": definition.source,
        "firmware_applicability": definition.applicability,
        "semantic_status": "documented_unverified",
        "sign_status": ("unresolved" if definition.data_type in ("I16", "I32") else
                        "not_applicable"),
        "decoder_version": DIAGNOSTIC_DECODER_VERSION,
    }
    if scaling:
        payload.update(scaling)
        if block_address == BMS_REALTIME_ADDRESS and \
                len(words) == BMS_REALTIME_COUNT:
            unscaled = bms_raw_integer(definition.id, list(words))
            if unscaled is not None:
                payload["raw_integer"] = unscaled
        if definition.id == "bms_realtime_capacity":
            payload["unit_status"] = "unresolved"
    return payload


def _packed_time_candidate(word):
    if not isinstance(word, int) or not 0 <= word <= 0xFFFF:
        return None
    hour, minute = (word >> 8) & 0xFF, word & 0xFF
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return None


def _packed_month_day_candidate(word):
    if not isinstance(word, int) or not 0 <= word <= 0xFFFF:
        return None
    month, day = (word >> 8) & 0xFF, word & 0xFF
    if 1 <= month <= 12 and 1 <= day <= 31:
        return f"{month:02d}/{day:02d}"
    return None


def _weekday_mask_candidate(word):
    if not isinstance(word, int) or not 0 <= word <= 0xFFFF:
        return None
    low = word & 0x7F
    names = [name for bit, name in enumerate(
        ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")) if low & (1 << bit)]
    if low == 0 and word == 0:
        return "no weekday bits set (0x0000)"
    if low == 0x7F and word == 0x7F:
        return "all 7 weekday bits set (0x007F; bit-to-day order unverified)"
    if names:
        return "bits set: " + ",".join(names) + " (bit-to-day order unverified)"
    return "no low-7 weekday bits set; high bits " + hex(word & ~0x7F)


def _tou_candidate_field(address, word, definition, status, candidate=None,
                         unit="raw", detail=None):
    labels = {
        "manufacturer_documented": "Manufacturer-documented definition",
        "manufacturer_documented_value_unverified":
            "Documented register; value mapping unverified",
        "candidate_unverified": "Candidate interpretation — unverified",
        "unresolved_conflict": "Documented conflict unresolved",
        "observed_outside_documented_range":
            "Documented definition; observed value outside documented range",
        "unresolved_raw": "Raw value — semantics unresolved",
    }
    return {
        "address": address,
        "address_hex": f"0x{address:04X}",
        "raw_u16": word,
        "hex": f"0x{word:04X}",
        "definition": definition,
        "status": status,
        "status_label": labels.get(status, status),
        "candidate": candidate,
        "unit": unit,
        "detail": detail,
    }


def decode_tou_timed_peak_candidate(block_name, words):
    """Versioned candidate interpretation for TOU/timed/Peak Shaving words.

    Raw words remain authoritative. Packed-byte times/dates, weekday masks,
    high-word-first pairs and reviewed map notes are explicitly unverified
    candidates unless the definition is manufacturer-documented (0x1112 bits
    and named Peak Shaving fields, whose revision conflict is preserved).
    """
    fields = []
    if block_name == "tou_timed_selector":
        word = words[0]
        fields.append(_tou_candidate_field(
            0x1111, word, "TOU/timed rule selector",
            "manufacturer_documented_value_unverified",
            candidate=f"selector/raw index {word}",
            unit="selector candidate",
            detail="Register existence documented; selector/value semantics "
                   "and write-trigger behavior remain unverified."))
    elif block_name == "timed_control_enable":
        word = words[0]
        names = {0: "disabled", 1: "charge enable", 2: "discharge enable",
                 3: "charge and discharge enable"}
        candidate = names.get(word, "undefined/unknown bit combination")
        fields.append(_tou_candidate_field(
            0x1112, word, "Timing_On_Off_Control bitmask",
            "manufacturer_documented", candidate=candidate, unit="bitmask",
            detail="Documented bit0 charge enable, bit1 discharge enable; "
                   "unknown bits remain raw."))
    elif block_name == "timed_tou_rule_block":
        for index, word in enumerate(words):
            address = 0x1113 + index
            if address in (0x1113, 0x1114, 0x1115, 0x1116):
                candidate = _packed_time_candidate(word)
                fields.append(_tou_candidate_field(
                    address, word, "Timed/TOU rule field",
                    "candidate_unverified" if candidate else "unresolved_raw",
                    candidate=(f"{candidate} (packed bytes 0x{word >> 8:02X}/"
                               f"0x{word & 0xFF:02X})" if candidate else None),
                    unit="time candidate" if candidate else "raw",
                    detail="High byte hour / low byte minute candidate; "
                           "exact rule role and byte order are unverified."))
            elif address in (0x1117, 0x1118):
                pair = (words[0x1117 - 0x1113] << 16) | words[0x1118 - 0x1113]
                role = ("high word" if address == 0x1117 else "low word")
                fields.append(_tou_candidate_field(
                    address, word, f"Timed rule 2-word field {role}",
                    "candidate_unverified",
                    candidate=f"high-word-first pair 0x1117–0x1118 = {pair}",
                    unit="raw pair candidate",
                    detail="Candidate 2-word high-first value; unit/scale and "
                           "role (power/other) are unverified."))
            elif address in (0x1119, 0x111A):
                pair = (words[0x1119 - 0x1113] << 16) | words[0x111A - 0x1113]
                role = ("high word" if address == 0x1119 else "low word")
                fields.append(_tou_candidate_field(
                    address, word, f"Timed rule 2-word field {role}",
                    "candidate_unverified",
                    candidate=f"high-word-first pair 0x1119–0x111A = {pair}",
                    unit="raw pair candidate",
                    detail="Candidate 2-word high-first value; unit/scale and "
                           "role (power/other) are unverified."))
            else:
                fields.append(_tou_candidate_field(
                    address, word, "Timed/TOU rule field", "unresolved_raw",
                    detail="Raw word preserved; field mapping/scaling unresolved."))
    elif block_name == "tou_rule_block":
        for index, word in enumerate(words):
            address = 0x1120 + index
            if address in (0x1120, 0x1122):
                candidate = ("zero — ambiguous between packed 00:00 time, "
                             "disabled or unused" if word == 0 else
                             f"packed time candidate {_packed_time_candidate(word)}"
                             if _packed_time_candidate(word) else None)
                fields.append(_tou_candidate_field(
                    address, word, "TOU rule time/field candidate",
                    "candidate_unverified" if candidate else "unresolved_raw",
                    candidate=candidate, unit="time/raw candidate",
                    detail="Role and even whether this word is a time are "
                           "unverified."))
            elif address == 0x1121:
                fields.append(_tou_candidate_field(
                    address, word, "TOU rule enable candidate",
                    "candidate_unverified",
                    candidate=("enabled (1)" if word == 1 else
                               "disabled (0)" if word == 0 else
                               f"raw {word}"),
                    unit="enable candidate",
                    detail="Reviewed map note assigns rule enable; exact "
                           "layout/activation semantics not manufacturer-"
                           "verified in this project."))
            elif address == 0x1123:
                if word == 0:
                    fields.append(_tou_candidate_field(
                        address, word, "TOU rule time candidate",
                        "candidate_unverified",
                        candidate=("zero — ambiguous between packed 00:00 "
                                   "time, disabled or unused"),
                        unit="time/raw candidate",
                        detail="Labor's persisted ledger reads zero here; a "
                               "zero word cannot distinguish 00:00 from "
                               "disabled/unused. ARI reads 0x173B (23:59)."))
                else:
                    candidate = _packed_time_candidate(word)
                    fields.append(_tou_candidate_field(
                        address, word, "TOU rule time candidate",
                        "candidate_unverified" if candidate else "unresolved_raw",
                        candidate=(f"{candidate} (packed bytes 0x{word >> 8:02X}/"
                                   f"0x{word & 0xFF:02X})" if candidate else None),
                        unit="time candidate" if candidate else "raw",
                        detail="Packed high-byte hour/low-byte minute candidate; "
                               "role (start/end) unverified."))
            elif address == 0x1124:
                fields.append(_tou_candidate_field(
                    address, word, "TOU target SOC candidate",
                    "candidate_unverified",
                    candidate=(f"{word} % (zero/unset value candidate)"
                               if word == 0 else f"{word} %"),
                    unit="% candidate",
                    detail="Reviewed map note assigns target SOC; scaling 1 % "
                           "and field placement are not manufacturer-verified."))
            elif address in (0x1125, 0x1126):
                pair = (words[0x1125 - 0x1120] << 16) | words[0x1126 - 0x1120]
                role = ("high word" if address == 0x1125 else "low word")
                fields.append(_tou_candidate_field(
                    address, word, f"TOU rule 2-word field {role}",
                    "candidate_unverified",
                    candidate=f"high-word-first pair 0x1125–0x1126 = {pair}",
                    unit="raw pair candidate",
                    detail="Candidate power/U32 field (reviewed note starts at "
                           "0x1125); unit likely W but scale/role unverified."))
            elif address in (0x1127, 0x1128):
                candidate = _packed_month_day_candidate(word)
                if candidate:
                    text = (f"{candidate} (packed bytes 0x{word >> 8:02X}/"
                            f"0x{word & 0xFF:02X})")
                    status = "candidate_unverified"
                else:
                    text = (f"raw bytes month={word >> 8}, day={word & 0xFF}; "
                            "not a valid month/day candidate (possibly "
                            "unconfigured/default sentinel)")
                    status = "candidate_unverified" if word else "unresolved_raw"
                fields.append(_tou_candidate_field(
                    address, word, "TOU rule date candidate", status,
                    candidate=text, unit="date candidate",
                    detail="High byte month / low byte day candidate; "
                           "calendar range/role unverified."))
            elif address == 0x1129:
                fields.append(_tou_candidate_field(
                    address, word, "TOU weekday mask candidate",
                    "candidate_unverified",
                    candidate=_weekday_mask_candidate(word),
                    unit="weekday bitmask candidate",
                    detail="Low 7 bits candidate weekday set; bit ordering "
                           "and bit-to-day mapping unverified."))
            elif address == 0x112A:
                fields.append(_tou_candidate_field(
                    address, word, "TOU rule mode candidate",
                    "candidate_unverified",
                    candidate=f"raw mode {word} (enum mapping unresolved)",
                    unit="mode candidate",
                    detail="Reviewed map note names rule mode; value mapping "
                           "not established."))
            elif address == 0x112B:
                bit0 = "bit0 set" if word & 1 else "bit0 clear"
                fields.append(_tou_candidate_field(
                    address, word, "TOU grid/force-charge enable candidate",
                    "candidate_unverified",
                    candidate=f"{bit0}; raw 0x{word:04X}",
                    unit="bitmask candidate",
                    detail="Reviewed note places grid/force-charge enable at "
                           "bit0; other bits/scale unverified."))
            elif address == 0x112F:
                fields.append(_tou_candidate_field(
                    address, word, "TOU active-write/status word",
                    "unresolved_raw",
                    candidate=f"raw 0x{word:04X} (read-only evidence; never written)",
                    unit="raw",
                    detail="Reviewed note names an active-write register; "
                           "semantics unverified and no write is permitted."))
            else:
                fields.append(_tou_candidate_field(
                    address, word, "TOU rule word", "unresolved_raw",
                    detail="Raw word preserved; mapping/scaling unresolved."))
    elif block_name == "peak_shaving_thresholds":
        max_import = (words[0] << 16) | words[1]
        max_export = (words[2] << 16) | words[3]
        for index, word in enumerate(words):
            address = 0x1130 + index
            pair_name = ("max grid import 0x1130/2" if address < 0x1132
                         else "max grid export 0x1132/2")
            pair_value = max_import if address < 0x1132 else max_export
            fields.append(_tou_candidate_field(
                address, word,
                f"Peak Shaving {pair_name} "
                f"({'high' if address % 2 == 0 else 'low'} word)",
                "observed_outside_documented_range",
                candidate=(f"U32 high-word-first = {pair_value} W; "
                           "outside documented active range [100,65535] W"
                           if pair_value < 100 else
                           f"U32 high-word-first = {pair_value} W"),
                unit="W",
                detail="V1.41/V1.43 name/range retained; 2021 PDF name and "
                       "direction wording conflict remains unresolved."))
    return {
        "decoder_version": TOU_TIMED_PEAK_DECODER_VERSION,
        "status": "candidate_only",
        "status_label": (
            "Read-only evidence — candidate interpretations are not "
            "manufacturer-verified control definitions"),
        "note": ("Raw words are authoritative. Packed-byte times/dates, "
                 "weekday masks and 2-word pairings are candidate encodings; "
                 "no write or mode change is implemented."),
        "fields": fields,
    }


def decode_diagnostic_block(block, definitions, words, *,
                            firmware=None, protocol_version=None):
    """Decode one reviewed block without changing raw words or other sources."""
    if len(words) != block.count:
        raise ValueError("Decoded word count does not match requested block")
    fields = {}
    fault_payload = None
    candidate_decoding = None
    for definition_id in block.definition_ids:
        definition = definitions[definition_id]
        offset = definition.address - block.address
        if offset < 0 or offset + definition.count > len(words):
            continue
        fields[definition_id] = _field_payload(
            definition, block.address, words, firmware=firmware,
            protocol_version=protocol_version)
    field_interpretations = {}
    if block.name == "bms_alarms":
        interpretation = interpret_bms_low_temperature_indication(words)
        field_interpretations["bms_low_temperature_charging"] = interpretation
        if "bms_alarms" in fields:
            fields["bms_alarms"]["low_temperature_charging"] = interpretation
            fields["bms_alarms"]["low_temperature_charging_message"] = (
                BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE
                if interpretation["flag_set"] else None)
    if block.kind == "fault":
        raw_by_address = {}
        for definition_id in block.definition_ids:
            definition = definitions[definition_id]
            offset = definition.address - block.address
            raw_by_address[definition.address] = words[offset]
        fault_payload = decode_fault_words(raw_by_address)
        fault_payload.update({
            "fault_map_source": FAULT_MAP_SOURCE,
            "firmware_applicability": FAULT_MAP_FIRMWARE_APPLICABILITY,
        })
    if block.kind == "tou_timed_peak":
        candidate_decoding = decode_tou_timed_peak_candidate(block.name, words)
    plan_block_name = block.plan_block_name or block.name
    return {
        "block": block.name,
        "address": block.address,
        "count": block.count,
        "kind": block.kind,
        "plan_block_name": plan_block_name,
        "plan_block_address": (
            block.plan_block_address
            if block.plan_block_address is not None else block.address),
        "plan_block_count": (
            block.plan_block_count
            if block.plan_block_count is not None else block.count),
        "sub_block_name": block.name if block.name != plan_block_name else None,
        "sub_block_address": block.address,
        "sub_block_count": block.count,
        "fields": fields,
        "field_interpretations": field_interpretations or None,
        "faults": fault_payload,
        "candidate_decoding": candidate_decoding,
        "decoder_version": DIAGNOSTIC_DECODER_VERSION,
        "fault_map_version": FAULT_MAP_VERSION if fault_payload else None,
    }


def diagnostic_read(device, transport, definition, store, snapshot_id):
    """Read one single-definition item through the existing auxiliary path."""
    return auxiliary_read(device, transport, definition, store, snapshot_id)


def diagnostic_block_read(device, transport, store, snapshot_id, block,
                          definitions):
    """Read and persist one reviewed multiword block, raw words first."""
    requested = datetime.now(timezone.utc)
    with _serialized_channel(device):
        requested = datetime.now(timezone.utc)
        start = time.monotonic()
        try:
            words = tuple(transport.read_holding_registers(block.address, block.count))
        except AcquisitionPaused:
            raise
        except Exception as exc:
            outcome, category = read_failure_outcome(exc)
            result = BlockResult(
                block.name, block.address, block.count, requested,
                datetime.now(timezone.utc),
                (time.monotonic() - start) * 1000, None,
                outcome, f"{type(exc).__name__}: {exc}",
                error_category=category)
        else:
            at = datetime.now(timezone.utc)
            latency = (time.monotonic() - start) * 1000
            provider = getattr(transport, "snapshot_provenance", None)
            if callable(provider):
                try:
                    prov = provider(block.address, block.count)
                except Exception:
                    prov = None
                if isinstance(prov, dict):
                    from .acquisition import _parse_snapshot_time
                    original_req = _parse_snapshot_time(
                        prov.get("request_started_at"))
                    original_resp = _parse_snapshot_time(
                        prov.get("response_received_at"))
                    original_latency = prov.get("latency_ms")
                    if original_req is not None:
                        requested = original_req
                    if original_resp is not None:
                        at = original_resp
                    if isinstance(original_latency, (int, float)) and \
                            not isinstance(original_latency, bool):
                        latency = original_latency
            result = BlockResult(
                block.name, block.address, block.count, requested, at,
                latency, words,
                "success" if len(words) == block.count else "malformed_response",
                None if len(words) == block.count else
                f"Expected {block.count} words, received {len(words)}")
    block_id = store.add_auxiliary_block(snapshot_id, block.name, result)
    if result.outcome != "success":
        return result
    try:
        payload = decode_diagnostic_block(
            block, definitions, result.raw,
            firmware=getattr(device, "firmware", None),
            protocol_version=getattr(device, "protocol_version", None))
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        store.set_auxiliary_decode_outcome(block_id, "error", message)
        return BlockResult(
            block.name, block.address, block.count, result.request_started_at,
            result.response_received_at, result.latency_ms, result.raw,
            result.outcome, result.error, "error", "success", message, None)
    try:
        store.add_auxiliary_value(
            block_id, payload, "mixed",
            f"extended_diagnostics/{block.kind}",
            "documented_unverified", FAULT_MAP_SOURCE if block.kind == "fault"
            else "SOFAR G3 V1.22 extended diagnostics", DIAGNOSTIC_DECODER_VERSION)
    except Exception as exc:
        # A local value-storage failure is not a physical communication failure.
        message = f"{type(exc).__name__}: {exc}"
        store.set_auxiliary_storage_outcome(block_id, "error", message)
        return BlockResult(
            block.name, block.address, block.count, result.request_started_at,
            result.response_received_at, result.latency_ms, result.raw,
            result.outcome, result.error, "success", "error", None, message)
    return result


class DiagnosticsJob:
    """One reviewed diagnostic request after a completed electrical cycle."""

    def __init__(self, catalogue, *, allow_pcc_mode_exception=False,
                 plan_names=None, mask_only=False, margin=0.15,
                 latency_factor=2.0, max_deferrals=5, clock=time.monotonic,
                 interval_scale=1.0, mask_revalidate_s=None):
        if not 0 <= margin <= 5:
            raise ValueError("Diagnostic margin must be 0..5 s")
        if not 1 <= latency_factor <= 10:
            raise ValueError("Diagnostic latency factor must be 1..10")
        if not 1 <= max_deferrals <= 100:
            raise ValueError("Diagnostic max deferrals must be 1..100")
        if (isinstance(interval_scale, bool) or
                not isinstance(interval_scale, (int, float)) or
                not 0.25 <= float(interval_scale) <= 10.0):
            raise ValueError("Diagnostic interval scale must be 0.25..10")
        self.catalogue = catalogue
        available_plans = plans_for_catalogue(catalogue)
        self.plan_by_name = {plan.name: plan for plan in available_plans}
        self.definitions, self.reviewed_ids = validate_plans(
            catalogue, available_plans)
        selected = tuple(plan_names or (plan.name for plan in available_plans))
        if any(name not in self.plan_by_name for name in selected):
            raise ValueError("Unknown diagnostic plan")
        self.plans = tuple(self.plan_by_name[name] for name in selected)
        self.allow_pcc_mode_exception = bool(allow_pcc_mode_exception)
        self.mask_only = bool(mask_only)
        self.margin = float(margin)
        self.latency_factor = float(latency_factor)
        self.max_deferrals = int(max_deferrals)
        self.clock = clock
        self.interval_scale = float(interval_scale)
        if mask_revalidate_s is None:
            mask_revalidate_s = (
                CONTROL_MASK_REVALIDATE_S
                if catalogue.version in CONTROL_CATALOGUE_VERSIONS
                else None)
        if mask_revalidate_s is not None and (
                isinstance(mask_revalidate_s, bool) or
                not isinstance(mask_revalidate_s, (int, float)) or
                float(mask_revalidate_s) <= 0):
            raise ValueError("mask_revalidate_s must be positive or None")
        self.mask_revalidate_s = (None if mask_revalidate_s is None
                                  else float(mask_revalidate_s))
        self.snapshot_id = None
        self.plan = None
        self.queue = []
        self.index = 0
        self.next_due = {plan.name: 0.0 for plan in self.plans}
        self.masks = {}
        self.mask_observed = {}
        self.mask_retry = {}
        self.latencies = deque(maxlen=LATENCY_HISTORY)
        self.last_decision = {"status": "idle", "request": False}
        self.last_result = None
        self.deferrals = 0
        self.plan_failed = False
        self.priority_generation = None
        self.priority_plans = ()
        self.priority_pending = []
        self.priority_blocks = {}
        self.priority_block_results = {}
        self.control_hold_plans = ()
        self.plan_last_completed = {plan.name: 0.0 for plan in self.plans}
        self.plan_latencies = {plan.name: deque(maxlen=LATENCY_HISTORY)
                               for plan in self.plans}
        self.poll_interval_s = 1.0
        self.direct_mode_last_completed = 0.0
        self.direct_mode_latencies = deque(maxlen=LATENCY_HISTORY)

    def request_priority_refresh(self, plan_names, generation=None,
                                block_names=None):
        """Prioritize reviewed diagnostics plans after a physical request.

        ``block_names`` optionally restricts a selected plan to the named
        reviewed blocks, for example only ``passive_scheduling_block`` when a
        preflight needs 0x1187/10 plus 0x1184/2. Requests are still limited to
        the fixed reviewed plan/block allowlist; no address is introduced.
        """
        names = tuple(name for name in plan_names or ()
                      if name in self.plan_by_name)
        if generation is not None and self.priority_generation == generation:
            return list(self.priority_pending)
        if generation is None or self.priority_generation != generation:
            self.priority_block_results = {}
        self.priority_generation = generation
        self.priority_plans = names
        self.priority_pending = list(names)
        selected_blocks = {}
        if isinstance(block_names, Mapping):
            for name in names:
                raw = block_names.get(name)
                if raw is None:
                    continue
                requested = ((raw,) if isinstance(raw, str) else
                             tuple(raw) if isinstance(raw, (list, tuple))
                             else ())
                available = {block.name for block in
                             self.plan_by_name[name].blocks}
                allowed = []
                for block_name in requested:
                    if (isinstance(block_name, str) and
                            block_name in available and
                            block_name not in allowed):
                        allowed.append(block_name)
                if allowed:
                    selected_blocks[name] = tuple(allowed)
        self.priority_blocks = selected_blocks
        for name in names:
            self.next_due[name] = 0.0
        return list(self.priority_pending)

    def priority_pending_names(self):
        return list(self.priority_pending)

    def clear_priority_refresh(self):
        """Return to normal adaptive scheduling after an on-demand request."""
        self.priority_pending = []
        self.priority_plans = ()
        self.priority_blocks = {}

    def set_control_hold(self, plan_names):
        """Keep reviewed plans non-deferred during a bounded control hold."""
        names = tuple(name for name in plan_names or ()
                      if name in self.plan_by_name)
        self.control_hold_plans = names

    def _plan_duration_estimate(self, plan):
        latencies = list(self.plan_latencies.get(plan.name) or ())
        max_latency = max(latencies) if latencies else FALLBACK_LATENCY_S
        block_s = max(0.20, max_latency * 2.0 + self.margin)
        extra_blocks = max(0, len(plan.blocks) - 1)
        return extra_blocks * max(0.25, self.poll_interval_s) + block_s

    def _plan_control_due_age(self, plan):
        deadline = control_plan_deadline_s(plan.name)
        duration = self._plan_duration_estimate(plan)
        if deadline is None:
            interval = plan.interval_s * self.interval_scale
            return max(0.25, min(interval, 10.0))
        # Target completion at 40% of the freshness deadline so a large margin
        # remains before expiry even when several plans compete for cycles.
        start_age = max(0.25, deadline * 0.4 - duration)
        return min(plan.interval_s * self.interval_scale, start_age)

    def _deadline_candidates(self, now, names):
        candidates = []
        for index, plan in enumerate(self.plans):
            if plan.name not in names:
                continue
            deadline = control_plan_deadline_s(plan.name)
            if deadline is None:
                deadline = max(1.0, plan.interval_s * self.interval_scale)
            last = float(self.plan_last_completed.get(plan.name, 0.0) or 0.0)
            due_age = self._plan_control_due_age(plan)
            age = (now - last) if last > 0.0 else float("inf")
            if age >= due_age:
                slack = (deadline - age) if last > 0.0 else (deadline - 1e9)
                candidates.append((slack, index, plan))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0][2]

    def _next_plan(self, now):
        if self.priority_pending:
            chosen = self._deadline_candidates(now, self.priority_pending)
            if chosen is not None:
                return chosen
            for plan in self.plans:
                if plan.name in self.priority_pending:
                    return plan
            return None
        if self.control_hold_plans:
            return self._deadline_candidates(now, self.control_hold_plans)
        # Earliest-deadline-first (EDF) over the bounded reviewed plan set.
        # next_due is an absolute deadline computed from the last completed
        # snapshot, not a tuple-order position.  Choosing the earliest overdue
        # deadline prevents frequent 5/10 s plans at the head of the catalogue
        # from starving 60/300/3600/21600 s plans at the tail.  A plan keeps
        # its old deadline while overdue, and each completion moves only that
        # plan's deadline into the future, so every due plan is served within
        # a bounded number of plan/block slots (each plan has a fixed reviewed
        # block list).  Ties retain tuple order for deterministic behaviour.
        due = [(self.next_due[plan.name], index, plan)
               for index, plan in enumerate(self.plans)
               if now >= self.next_due[plan.name]]
        if not due:
            return None
        due.sort(key=lambda item: (item[0], item[1]))
        return due[0][2]

    def is_due(self):
        now = self.clock()
        return self._next_plan(now) is not None

    def _estimate(self, now):
        recent = [latency for observed, latency in self.latencies
                  if now - observed <= LATENCY_WINDOW_S]
        return (max(recent) * self.latency_factor + self.margin if recent else
                self.latency_factor * FALLBACK_LATENCY_S + self.margin)

    def reserve_seconds(self):
        return self._estimate(self.clock()) if self.is_due() else 0.0

    def _finish(self, store, status):
        if self.snapshot_id:
            store.finish_auxiliary(
                self.snapshot_id, datetime.now(timezone.utc).isoformat(), status=status)
        self.snapshot_id = None
        self.plan = None
        self.queue = []
        self.index = 0

    def reconnect(self, store):
        self._finish(store, "interrupted")
        self.masks = {}
        self.mask_observed = {}
        self.mask_retry = {}
        for plan in self.plans:
            self.next_due[plan.name] = 0.0
            self.plan_last_completed[plan.name] = 0.0
        self.direct_mode_last_completed = 0.0

    def close(self, store):
        self._finish(store, "interrupted")

    def _cache_fresh(self, mask_address, now):
        cached = self.masks.get(mask_address)
        if cached is None:
            return False
        observed = self.mask_observed.get(mask_address)
        if self.mask_revalidate_s is None:
            return True
        return observed is not None and (now - observed) < self.mask_revalidate_s

    def _mask_for(self, store, device, transport, block):
        mask_address = block.mask_address
        now = self.clock()
        if self._cache_fresh(mask_address, now):
            return self.masks[mask_address]
        # An expired mask is removed before the fresh attempt so a failed
        # periodic revalidation fails closed rather than reusing stale bits.
        self.masks.pop(mask_address, None)
        self.mask_observed.pop(mask_address, None)
        if now < self.mask_retry.get(mask_address, 0.0):
            return None
        definition = self.definitions[MASK_DEFINITIONS[mask_address]]
        result = diagnostic_read(device, transport, definition, store,
                                 self.snapshot_id)
        if result.outcome != "success" or result.raw is None:
            self.mask_retry[mask_address] = self.clock() + 300.0
            return None
        words = tuple(result.raw)
        if not mask_self_bits_set(words, mask_address):
            self.mask_retry[mask_address] = self.clock() + 300.0
            return None
        self.masks[mask_address] = words
        self.mask_observed[mask_address] = self.clock()
        return words

    def _record_priority_block(self, plan_name, block_name, *,
                               outcome, request_started_at=None,
                               response_received_at=None, latency_ms=None,
                               decoding_outcome=None, storage_outcome=None,
                               error=None):
        if plan_name in self.priority_pending:
            self.priority_block_results[f"{plan_name}:{block_name}"] = {
                "plan": plan_name,
                "block": block_name,
                "outcome": outcome,
                "success": outcome == "success" and decoding_outcome != "error",
                "request_started_at": (
                    request_started_at.isoformat()
                    if isinstance(request_started_at, datetime)
                    else request_started_at),
                "response_received_at": (
                    response_received_at.isoformat()
                    if isinstance(response_received_at, datetime)
                    else response_received_at),
                "latency_ms": latency_ms,
                "decode_outcome": decoding_outcome,
                "storage_outcome": storage_outcome,
                "error": error,
            }

    def _record_skip(self, store, block, outcome, detail):
        self.plan_failed = True
        at = datetime.now(timezone.utc)
        if self.plan is not None:
            self._record_priority_block(
                self.plan.name, block.name, outcome=outcome,
                request_started_at=at, error=detail)
        store.add_auxiliary_block(self.snapshot_id, block.name, BlockResult(
            block.name, block.address, block.count, at, None, None, None,
            outcome, detail))

    def _start_plan(self, store, plan, device_id):
        self.plan = plan
        self.snapshot_id = str(uuid.uuid4())
        store.begin_auxiliary(
            self.snapshot_id, device_id, f"diagnostics_{plan.name}",
            datetime.now(timezone.utc).isoformat(),
            self.catalogue.id, self.catalogue.version,
            DIAGNOSTIC_DECODER_VERSION,
            compatibility_status="documented_unverified", status="in_progress")
        blocks = plan.blocks
        if plan.name in self.priority_pending and plan.name in self.priority_blocks:
            allowed = set(self.priority_blocks[plan.name])
            filtered = [block for block in blocks if block.name in allowed]
            if filtered:
                blocks = tuple(filtered)
        self.queue = []
        for block in blocks:
            self.queue.append(block)
        self.index = 0
        self.plan_failed = False

    def _advance(self, store, plan, now, status):
        self.index += 1
        if self.index >= len(self.queue):
            self._finish(store, "partial" if self.plan_failed else status)
            if plan.name in self.priority_pending:
                self.priority_pending.remove(plan.name)
            self.plan_last_completed[plan.name] = now
            self.next_due[plan.name] = now + plan.interval_s * self.interval_scale
            return True
        return False

    def _supported_sub_blocks(self, block, runs):
        parent_name = block.plan_block_name or block.name
        parent_address = (block.plan_block_address
                          if block.plan_block_address is not None
                          else block.address)
        parent_count = (block.plan_block_count
                        if block.plan_block_count is not None else block.count)
        sub_blocks = []
        for address, count in runs:
            definitions = tuple(
                definition_id for definition_id in block.definition_ids
                if (self.definitions[definition_id].address >= address and
                    self.definitions[definition_id].address +
                    self.definitions[definition_id].count <= address + count))
            if not definitions:
                continue
            sub_blocks.append(DiagnosticBlock(
                f"{block.name}_{address:04X}", address, count, definitions,
                block.mask_address, block.kind,
                plan_block_name=parent_name,
                plan_block_address=parent_address,
                plan_block_count=parent_count))
        return sub_blocks

    def _direct_mode_due(self, now):
        deadline = control_plan_deadline_s("energy_storage_mode") or 10.0
        last = float(self.direct_mode_last_completed or 0.0)
        if last <= 0.0:
            return True
        latencies = list(self.direct_mode_latencies)
        max_latency = max(latencies) if latencies else FALLBACK_LATENCY_S
        duration = max(0.25, max_latency * 2.0 + self.margin)
        start_age = max(0.25, deadline * 0.4 - duration)
        return (now - last) >= start_age

    def step_control_mode(self, device, transport, store):
        """Direct deadline-aware single-register 0x1110 control read.

        Uses the existing reviewed auxiliary definition and capability mask
        through the same serialized acquisition path, without waiting for the
        diagnostics plan queue.  Raw evidence is persisted before decode.
        """
        now = self.clock()
        if not self._direct_mode_due(now):
            return None
        snapshot_id = str(uuid.uuid4())
        store.begin_auxiliary(
            snapshot_id, device.id, "diagnostics_energy_storage_mode",
            datetime.now(timezone.utc).isoformat(),
            self.catalogue.id, self.catalogue.version,
            DIAGNOSTIC_DECODER_VERSION,
            compatibility_status="documented_unverified", status="in_progress")
        status = "completed"
        try:
            mask_address = 0x1100
            mask_words = None
            if self._cache_fresh(mask_address, now):
                mask_words = self.masks.get(mask_address)
            else:
                self.masks.pop(mask_address, None)
                self.mask_observed.pop(mask_address, None)
                if now >= self.mask_retry.get(mask_address, 0.0):
                    mask_definition = self.definitions[
                        MASK_DEFINITIONS[mask_address]]
                    mask_result = diagnostic_read(
                        device, transport, mask_definition, store, snapshot_id)
                    if mask_result.outcome == "success" and \
                            mask_result.raw is not None:
                        words = tuple(mask_result.raw)
                        if mask_self_bits_set(words, mask_address):
                            self.masks[mask_address] = words
                            self.mask_observed[mask_address] = now
                            mask_words = words
                        else:
                            self.mask_retry[mask_address] = now + 300.0
                    else:
                        self.mask_retry[mask_address] = now + 300.0
            if mask_words is None:
                at = datetime.now(timezone.utc)
                store.add_auxiliary_block(snapshot_id, "energy_storage_mode",
                    BlockResult("energy_storage_mode", 0x1110, 1, at, None,
                                None, None, "capability_unknown",
                                "Not requested: capability mask unavailable"))
                self.direct_mode_last_completed = now
                status = "partial"
                return None
            try:
                supported = mask_supports(mask_words, mask_address, 0x1110)
            except ValueError:
                supported = False
            if not supported:
                at = datetime.now(timezone.utc)
                store.add_auxiliary_block(snapshot_id, "energy_storage_mode",
                    BlockResult("energy_storage_mode", 0x1110, 1, at, None,
                                None, None, "unsupported_by_mask",
                                "Not requested: capability mask declares the address unsupported"))
                self.direct_mode_last_completed = now
                status = "partial"
                return None
            definition = self.definitions["energy_storage_mode"]
            result = diagnostic_read(
                device, transport, definition, store, snapshot_id)
            if result.latency_ms is not None:
                self.direct_mode_latencies.append(
                    float(result.latency_ms) / 1000.0)
            if result.outcome == "success":
                self.direct_mode_last_completed = now
            else:
                status = "partial"
            return result
        finally:
            store.finish_auxiliary(
                snapshot_id, datetime.now(timezone.utc).isoformat(),
                status=status)

    def step(self, device, transport, store, *, cycle_elapsed=0.0,
             next_deadline=None, metadata_reserve=0.0):
        """Attempt at most one reviewed request; defer rather than delay essentials."""
        now = self.clock()
        self.poll_interval_s = max(0.1, float(getattr(device, "poll_interval", 1.0)))
        if (self.priority_pending and self.plan is not None and
                self.plan.name not in self.priority_pending):
            # Preempt non-priority optional diagnostics for the bounded refresh.
            self._finish(store, "interrupted")
        elif (self.control_hold_plans and self.plan is not None and
              self.plan.name not in self.control_hold_plans):
            # A control observation hold preempts unrelated optional plans.
            self._finish(store, "interrupted")
        if (self.snapshot_id is not None and self.plan is not None and
                self.plan.name in self.priority_pending and
                self.plan.name in self.priority_blocks):
            allowed = set(self.priority_blocks[self.plan.name])
            expected = tuple(block.name for block in self.plan.blocks
                             if block.name in allowed)
            if tuple(block.name for block in self.queue) != expected:
                # A newer priority request narrowed the block subset; restart
                # the plan so stale unfiltered blocks are never requested.
                self._finish(store, "interrupted")
        if self.snapshot_id is None:
            plan = self._next_plan(now)
            if plan is None:
                self.last_decision = {"status": "not_due", "request": False}
                return None
            self._start_plan(store, plan, device.id)
        plan = self.plan
        if self.index >= len(self.queue):
            self._finish(store, "completed")
            if plan.name in self.priority_pending:
                self.priority_pending.remove(plan.name)
            self.next_due[plan.name] = now + plan.interval_s * self.interval_scale
            return None
        block = self.queue[self.index]
        priority_plan = (plan.name in self.priority_pending or
                         plan.name in self.control_hold_plans)
        remaining = (next_deadline - now) if next_deadline is not None else None
        estimate = self._estimate(now) + max(0.0, metadata_reserve)
        if remaining is not None and remaining <= estimate and not priority_plan:
            self.deferrals += 1
            self.last_decision = {
                "status": "deferred_for_electrical_priority", "request": False,
                "plan": plan.name, "block": block.name,
                "remaining_s": remaining, "estimate_s": estimate,
                "deferrals": self.deferrals,
                "deferral_threshold_reached": self.deferrals >= self.max_deferrals}
            return None
        mask_already_cached = self._cache_fresh(block.mask_address, now)
        mask_words = self._mask_for(store, device, transport, block)
        if mask_words is None:
            self._record_skip(store, block, "capability_unknown",
                              "Not requested: capability mask unavailable")
            self.last_decision = {
                "status": "capability_unknown", "request": True,
                "plan": plan.name, "block": block.name}
            self._advance(store, plan, now, "partial")
            return None
        if not mask_already_cached:
            self.last_decision = {
                "status": "capability_acquired", "request": True,
                "plan": plan.name, "block": block.name}
            if self.mask_only:
                self._finish(store, "completed")
                if plan.name in self.priority_pending:
                    self.priority_pending.remove(plan.name)
                self.next_due[plan.name] = now + plan.interval_s * self.interval_scale
            return None
        if self.mask_only:
            self.last_decision = {
                "status": "capability_acquired", "request": True,
                "plan": plan.name, "block": block.name}
            self._finish(store, "completed")
            if plan.name in self.priority_pending:
                self.priority_pending.remove(plan.name)
            self.next_due[plan.name] = now + plan.interval_s * self.interval_scale
            return None
        if block.single:
            if block.mask_exception and not self.allow_pcc_mode_exception:
                self._record_skip(store, block, "mask_exception_not_authorized",
                                  "Not requested: reviewed mask exception is not enabled")
                self._advance(store, plan, now, "partial")
                return None
            try:
                supported = mask_supports(
                    mask_words, block.mask_address, block.address)
            except ValueError:
                supported = False
            if not supported and not block.mask_exception:
                self._record_skip(store, block, "unsupported_by_mask",
                                  "Not requested: capability mask declares the address unsupported")
                self.last_decision = {
                    "status": "mask_declared_unsupported", "request": False,
                    "plan": plan.name, "block": block.name}
                self._advance(store, plan, now, "partial")
                return None
            if block.kind == "tou_timed_peak":
                result = diagnostic_block_read(
                    device, transport, store, self.snapshot_id, block,
                    self.definitions)
            else:
                definition = self.definitions[block.definition_ids[0]]
                result = diagnostic_read(device, transport, definition, store,
                                         self.snapshot_id)
        else:
            runs = supported_block_runs(block, mask_words)
            full = runs == ((block.address, block.count),)
            if not full:
                sub_blocks = self._supported_sub_blocks(block, runs)
                if not sub_blocks:
                    self._record_skip(store, block, "unsupported_by_mask",
                                      "Not requested: capability mask declares the block unsupported")
                    self.last_decision = {
                        "status": "mask_declared_unsupported", "request": False,
                        "plan": plan.name, "block": block.name}
                    self._advance(store, plan, now, "partial")
                    return None
                self.queue[self.index:self.index + 1] = sub_blocks
                block = self.queue[self.index]
            result = diagnostic_block_read(
                device, transport, store, self.snapshot_id, block,
                self.definitions)
        self.deferrals = 0
        self.last_result = result
        self._record_priority_block(
            plan.name, block.name, outcome=result.outcome,
            request_started_at=result.request_started_at,
            response_received_at=result.response_received_at,
            latency_ms=result.latency_ms,
            decoding_outcome=result.decoding_outcome,
            storage_outcome=result.storage_outcome,
            error=result.error)
        self.last_decision = {
            "status": "requested", "request": True, "plan": plan.name,
            "block": block.name, "outcome": result.outcome}
        if result.latency_ms is not None:
            latency_s = float(result.latency_ms) / 1000.0
            self.latencies.append((now, latency_s))
            self.plan_latencies.setdefault(plan.name, deque(
                maxlen=LATENCY_HISTORY)).append(latency_s)
        if result.outcome != "success" or result.decoding_outcome == "error":
            self.plan_failed = True
        self._advance(store, plan, now, "completed")
        return result
