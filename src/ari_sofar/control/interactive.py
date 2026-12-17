"""Interactive restricted physical-control preparation and review service.

This module keeps the web viewer workflow useful without inventing physical
write authority.  It reuses persisted FC03 evidence, readiness evaluation,
restricted command planning, restoration planning and the hash-chained control
audit store.  No transport is opened and no physical command is transmitted.
"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import uuid
from typing import Any, Mapping

from ari_sofar.command.physical import (
    ARI_DEVICE_ID, ARI_FIRMWARE, ARI_PROTOCOL_VERSION,
    PhysicalCommissioningError, build_physical_restoration_plan,
    build_physical_snapshot_from_readback,
)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.commands import prepare_command_plan
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.models import CommandType
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now
from ari_sofar.ems.reporting import frame_metrics
from ari_sofar.ems.simulator import (
    encode_passive_scheduling, encode_passive_setpoints,
)

INTERACTIVE_CONTRACT = "interactive_physical_control_v1"
LABOR_DEVICE_ID = "inverter_lab"
CONTROL_FORBIDDEN_REASON = (
    "Labor is the autonomous reference installation; physical control of "
    "Labor is forbidden")
EXECUTION_CLASSIFICATION = "physical_inverter_preparation"

PARAMETERS = (
    {
        "key": "energy_storage_mode",
        "label": "Energy storage operating mode",
        "register": "0x1110", "address": 0x1110, "width": 1,
        "data_type": "U16", "unit": "mode",
        "sign_convention": "Enum (unsigned): 0 self-use, 1 time-of-use, 2 timed, 3 Passive, 4 peak-shaving",
        "documented_range": {"min": 0, "max": 4},
        "range_evidence": "SOFAR V1.22/V1.41/V1.43 enum 0..4; reviewed command scope only 0 self-use and 3 Passive",
        "evidence_source": "SOFAR V1.22 row 620; V1.41/V1.43 sections 4.5/5.12; manual V13.2",
        "proposal_editable": True, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Self-use"}, {"value": 3, "label": "3 · Passive"}],
        "evidence_key": "energy_storage_mode",
        "restriction": ("Restricted: Passive activation/restoration order and write "
                        "compatibility for V120005/01.36 are unverified; physical "
                        "command gateway, authorization and safety prerequisites are not satisfied."),
    },
    {
        "key": "timeout_s",
        "label": "Communication timeout",
        "register": "0x1184", "address": 0x1184, "width": 1,
        "data_type": "U16", "unit": "s",
        "sign_convention": "Unsigned seconds; 0 disables the Passive communication timeout",
        "documented_range": {"min": 0, "max": 65535},
        "range_evidence": "SOFAR V1.22 row 654; V1.41/V1.43 section 5.11 [0,65535] s",
        "evidence_source": "SOFAR V1.22/2021/V1.41/V1.43; 0x1185 must be written with 0x1184",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_timeout",
        "restriction": ("Restricted: grouped write compatibility and physical watchdog "
                        "fallback/reset behavior are unverified; physical command "
                        "gateway, authorization and safety prerequisites are not satisfied."),
    },
    {
        "key": "timeout_action",
        "label": "Timeout fallback action",
        "register": "0x1185", "address": 0x1185, "width": 1,
        "data_type": "U16", "unit": "mode",
        "sign_convention": "0 Standby (common documentation); 1 conflicts: restore previous mode (V1.22/2021) vs Hold last state (V1.41/V1.43)",
        "documented_range": {"min": 0, "max": 1},
        "range_evidence": "V1.22 row 655/2021 row 1185 vs V1.41/V1.43 sections 5.11 conflicting action-1 semantics",
        "evidence_source": "SOFAR V1.22, 2021-10-14 PDF, V1.41/V1.43 section 5.11",
        "proposal_editable": False, "proposal_kind": "select",
        "choices": [{"value": 0, "label": "0 · Standby"}, {"value": 1, "label": "1 · Conflicting semantics"}],
        "evidence_key": "passive_timeout_action",
        "restriction": "Read-only: timeout action 1 semantics conflict between protocol revisions; semantics must be established before editing.",
    },
    {
        "key": "gdes_w",
        "label": "Desired grid power — Gdes",
        "register": "0x1187/2", "address": 0x1187, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "+ = grid import, − = grid export (manufacturer documented)",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.22 row 657/2021 row 1187/V1.41/V1.43 section 5.12 I32 W",
        "evidence_source": "SOFAR V1.22/2021/V1.41/V1.43; 6-word and 10-word block compatibility unresolved",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_manual_gdes",
        "restriction": ("Restricted: ARI reads ten scheduling words, but write compatibility "
                        "for the six-word vs ten-word block and FC16 grouping is unverified; "
                        "physical command gateway, authorization and safety prerequisites are not satisfied."),
    },
    {
        "key": "blo_w",
        "label": "Lower battery power bound — Blo",
        "register": "0x1189/2", "address": 0x1189, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "+ = battery charging, − = discharging (V1.22/V1.41; 2021 row 1189 text conflict preserved)",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.22 row 659/V1.41/V1.43 section 5.12 I32 W; Blo <= Bup policy",
        "evidence_source": "SOFAR V1.22/V1.41/V1.43; 2021 PDF row 1189 has a text conflict",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_battery_min",
        "restriction": ("Restricted: six-word vs ten-word write compatibility and "
                        "bound/equal-bound behavior are unverified; physical command "
                        "gateway, authorization and safety prerequisites are not satisfied."),
    },
    {
        "key": "bup_w",
        "label": "Upper battery power bound — Bup",
        "register": "0x118B/2", "address": 0x118B, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "+ = battery charging, − = discharging",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.22 row 661/V1.41/V1.43 section 5.12 I32 W; Blo <= Bup policy",
        "evidence_source": "SOFAR V1.22/V1.41/V1.43; 6-word and 10-word block compatibility unresolved",
        "proposal_editable": True, "proposal_kind": "integer",
        "evidence_key": "passive_battery_max",
        "restriction": ("Restricted: six-word vs ten-word write compatibility and "
                        "bound/clamping behavior are unverified; physical command "
                        "gateway, authorization and safety prerequisites are not satisfied."),
    },
    {
        "key": "allowed_feed_in_w",
        "label": "Allowed feed-in power",
        "register": "0x118D/2", "address": 0x118D, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "Conflicting: V1.41/V1.43 scope + import / − export vs 2021/community upper-bound usage; sign/order unverified",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.41/V1.43 section 5.12 row 4 I32 W; 2021 row 118D legacy Gdzup conflict",
        "evidence_source": "Actual FC03 physical readback acquired (0 W); semantics conflict unresolved",
        "proposal_editable": False, "proposal_kind": "integer",
        "evidence_key": "passive_allowed_feed_in",
        "restriction": "Read-only: sign/ordering semantics and write compatibility are unverified; actual value is displayed but cannot be edited.",
    },
    {
        "key": "allowed_grid_import_w",
        "label": "Allowed grid import power",
        "register": "0x118F/2", "address": 0x118F, "width": 2,
        "data_type": "I32", "unit": "W",
        "sign_convention": "Conflicting: V1.41/V1.43 scope + import / − export vs 2021/community lower-bound usage; sign/order unverified",
        "documented_range": {"min": -2147483648, "max": 2147483647},
        "range_evidence": "V1.41/V1.43 section 5.12 row 5 I32 W; 2021 row 118F legacy Gdzlo conflict",
        "evidence_source": "Actual FC03 physical readback acquired (0 W); semantics conflict unresolved",
        "proposal_editable": False, "proposal_kind": "integer",
        "evidence_key": "passive_allowed_grid_import",
        "restriction": "Read-only: sign/ordering semantics and write compatibility are unverified; actual value is displayed but cannot be edited.",
    },
)

PARAMETER_BY_KEY = {item["key"]: item for item in PARAMETERS}
LIVE_NORMALIZED_NAMES = (
    "pcc_active_power_total_w", "pcc_l1_active_power_w",
    "pcc_l2_active_power_w", "pcc_l3_active_power_w",
    "inverter_active_power_total_w", "l1_active_power_w",
    "l2_active_power_w", "l3_active_power_w",
    "battery_voltage_v", "battery_current_a", "battery_power_w",
    "battery_soc_pct", "battery_temperature_c",
    "pv_power_w", "pv1_power_w", "pv2_power_w",
    "dc_bus_voltage_v", "inverter_operating_state", "energy_management_mode",
    "load_power_w", "external_generation_power_w",
)
LIVE_METRIC_NAMES = (
    "pcc_l1_active_power_w", "pcc_l2_active_power_w",
    "pcc_l3_active_power_w", "pcc_total_w",
    "pcc_positive_phase_power_w", "pcc_negative_phase_power_w",
    "pcc_opposing_power_w", "pcc_phase_spread_w", "phase_cancellation",
    "phase_cancellation_status", "simultaneous_import_export",
    "inverter_l1_active_power_w", "inverter_l2_active_power_w",
    "inverter_l3_active_power_w", "inverter_active_power_total_w",
    "battery_power_w", "battery_charge_power_w", "battery_discharge_power_w",
    "pv_power_w", "dc_bus_voltage_v", "battery_soc_pct",
    "battery_temperature_c", "inverter_operating_state",
    "energy_management_mode",
)

CATEGORY_LABELS = {
    "confirmed_electrical_restriction": "Confirmed electrical restriction",
    "missing_firmware_documentation": "Missing firmware/protocol documentation",
    "missing_diagnostic_documentation": "Missing diagnostic documentation",
    "missing_implementation": "Missing implementation",
    "missing_operator_authorization": "Missing operator authorization",
    "unverified_battery_permission": "Unverified battery permission",
    "unverified_command_semantics": "Unverified command semantics",
    "measurement_not_control_usable": "Measurement not control-usable",
    "missing_independent_validation": "Missing independent validation",
}


def _theme_limit_values(ems_config) -> dict[str, int]:
    cfg = ems_config or default_disabled_config()
    limits = cfg.limits
    return {
        "max_charge_w": int(limits.max_charge_w),
        "max_discharge_w": int(limits.max_discharge_w),
        "max_grid_import_w": int(limits.max_grid_import_w),
        "max_grid_export_w": int(limits.max_grid_export_w),
    }


def _control_audit_path(runtime) -> Path:
    config = getattr(runtime, "ems_config", None)
    if config is not None and getattr(config, "database", None):
        return Path(config.database).with_name("ari-sofar-control-audit.sqlite")
    return Path(runtime.queries.path).with_name("ari-sofar-control-audit.sqlite")


def _device_by_id(runtime, device_id: str):
    device = next((item for item in runtime.settings.devices
                   if item.id == device_id), None)
    if device is None:
        raise KeyError("Unknown device")
    return device


def _build_readiness(runtime, device) -> dict[str, Any]:
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    adapter = ProductionMeasurementAdapter(runtime.queries)
    frame = adapter.frame_for_device(device, now=iso_now(),
                                     validation_options=options)
    evidence = read_persisted_control_evidence(runtime.queries.path, device.id)
    ownership_status = ("monitoring_acquisition_active"
                        if getattr(runtime, "ownership", None) is not None
                        else "not_established")
    report = evaluate_control_readiness(
        frame, policy=DEFAULT_FRESHNESS_POLICY, device=device,
        transport=getattr(device, "transport", None),
        firmware=getattr(device, "firmware", None),
        capability_evidence=evidence.get("capability_evidence") or {},
        operator_authorization=None,
        ownership_status=ownership_status,
        configuration_readback=evidence.get("configuration_readback") or {},
        watchdog_status={"status": "unverified", "physical_verification": False},
        restoration_plan_status={
            "status": "not_prepared",
            "note": "interactive preview captures a persisted snapshot separately",
        },
        required_measurements=(
            "pcc_active_power_total_w", "battery_power_w",
            "battery_voltage_v", "battery_current_a", "battery_soc_pct",
            "battery_temperature_c", "dc_bus_voltage_v",
            "inverter_operating_state", "energy_management_mode",
            "fault_indicators"))
    payload = report.to_dict()
    payload.update({
        "contract": "ems_control_readiness_v1",
        "configuration_readback_evidence": evidence.get("configuration_readback") or {},
        "capability_evidence_provenance": evidence.get("provenance") or {},
        "persisted_evidence_read_only": True,
    })
    return payload


def _live_payload(runtime, device) -> dict[str, Any]:
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    adapter = ProductionMeasurementAdapter(runtime.queries)
    frame = adapter.frame_for_device(device, now=iso_now(),
                                     validation_options=options)
    noise = 10.0
    if config is not None:
        phase_cfg = config.strategy_config("phase_aware_research")
        if "noise_threshold_w" in phase_cfg:
            noise = float(phase_cfg["noise_threshold_w"])
    metrics = frame_metrics(frame, noise_threshold_w=noise)
    normalized: dict[str, Any] = {}
    raw: dict[str, Any] = {}
    for name in LIVE_NORMALIZED_NAMES:
        measurement = frame.measurements.get(name)
        if measurement is None:
            normalized[name] = {"value": None, "unit": None,
                                "quality": "missing", "observed_at": None}
            raw[name] = None
            continue
        normalized[name] = {
            "value": measurement.value,
            "unit": measurement.unit,
            "quality": measurement.quality,
            "observed_at": measurement.observed_at,
            "cycle_id": measurement.cycle_id,
            "measurement_id": measurement.measurement_id,
            "source": measurement.source,
            "semantic_status": measurement.provenance.get("record", {}).get(
                "semantic_status") if isinstance(measurement.provenance, Mapping) else None,
            "sign_status": measurement.provenance.get("record", {}).get(
                "sign_status") if isinstance(measurement.provenance, Mapping) else None,
            "sign_conversion": measurement.sign_conversion,
            "raw_value": measurement.raw_value,
        }
        record = (measurement.provenance or {}).get("record") or {}
        if not isinstance(record, Mapping):
            record = {}
        raw[name] = {
            "raw_value": measurement.raw_value,
            "raw_address": record.get("raw_address"),
            "raw_words": record.get("raw_words"),
            "source_channel": (measurement.provenance or {}).get(
                "source_channel") if isinstance(measurement.provenance, Mapping) else None,
            "sign_multiplier": (measurement.provenance or {}).get(
                "sign_multiplier") if isinstance(measurement.provenance, Mapping) else None,
            "sign_conversion": measurement.sign_conversion,
            "observed_at": measurement.observed_at,
            "quality": measurement.quality,
            "source": measurement.source,
        }
    computed = {name: metrics.get(name) for name in LIVE_METRIC_NAMES}
    computed["phase_analysis"] = metrics.get("phase_analysis")
    return {
        "timestamp": frame.reference_time,
        "cycle_id": frame.cycle_id,
        "cycle_started_at": frame.cycle_started_at,
        "cycle_completed_at": frame.cycle_completed_at,
        "validation_status": frame.validation.status if frame.validation else None,
        "normalized": normalized,
        "raw": raw,
        "computed": computed,
        "phase_analysis": metrics.get("phase_analysis"),
        "metadata": {
            "source": frame.source,
            "sign_conventions": {
                "pcc": "normalized + import / − export (SOFAR raw inverted)",
                "battery": "normalized + charge / − discharge",
                "inverter_ac": "normalized + delivered towards AC system",
            },
            "raw_and_normalized_separate": True,
            "phase_cancellation_note": (
                "Opposing/negative phase power is descriptive; it does not "
                "prove energy origin or experimental transfer."),
        },
    }


def _restriction_entries(readiness: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = [
        {
            "code": "firmware_write_width_unverified",
            "category": "missing_firmware_documentation",
            "detail": ("ARI V120005/01.36 physically reads the ten-word 0x1187-0x1190 "
                       "block, but write compatibility for the six-word block "
                       "(V1.22/community/sofar-modbus) versus the ten-word block "
                       "(V1.41/V1.43), FC16 grouping and activation order is not "
                       "manufacturer-confirmed for this firmware."),
        },
        {
            "code": "timeout_action_semantics_conflict",
            "category": "missing_firmware_documentation",
            "detail": ("Timeout action 1 is described as restore previous mode in "
                       "V1.22/2021 and Hold last state in V1.41/V1.43; timeout "
                       "watchdog reset frames and physical fallback remain unverified."),
        },
        {
            "code": "allowed_feed_in_import_semantics_conflict",
            "category": "missing_firmware_documentation",
            "detail": ("0x118D/0x118F actual physical readback is 0 W each, but "
                       "V1.41/V1.43 labels/sign scope conflict with the 2021 "
                       "Gdzup/Gdzlo descriptions and community bound usage."),
        },
        {
            "code": "register_endurance_unverified",
            "category": "unverified_command_semantics",
            "detail": ("V1.22 marks passive setpoints volatile; newer documents omit "
                       "it; community power-loss tests are not manufacturer endurance proof."),
        },
        {
            "code": "passive_retains_phase_regulation_unverified",
            "category": "unverified_command_semantics",
            "detail": ("Whether Passive Mode retains Unbalanced Support 0x1038 "
                       "individual-phase behavior and how aggregate Gdes/Blo/Bup "
                       "interact with it is not documented."),
        },
        {
            "code": "physical_command_gateway_not_deployed",
            "category": "missing_implementation",
            "detail": ("The existing Omarchy gateway remains FC03 read-only. No "
                       "write-capable physical command endpoint, separate write "
                       "credential or live single-owner coordinator handover is deployed."),
        },
        {
            "code": "interactive_transport_execution_not_implemented",
            "category": "missing_implementation",
            "detail": ("The viewer controller prepares and audits commands only; "
                       "no physical transport call, write lease or automated retry exists."),
        },
        {
            "code": "operator_authorization_not_granted",
            "category": "missing_operator_authorization",
            "detail": ("No short-lived ARI-only operator authorization, grant, "
                       "bounded power envelope or independent electrical shutdown "
                       "confirmation is present. A viewer session is not physical authorization."),
        },
        {
            "code": "independent_emoni_validation_pending",
            "category": "missing_independent_validation",
            "detail": ("Independent Emonio P3 PCC sign, phase mapping and CT "
                       "orientation validation is not recorded as complete."),
        },
        {
            "code": "bms_alarm_bit_meanings_missing",
            "category": "missing_diagnostic_documentation",
            "detail": ("BMS alarm raw 0x9016=[4096,0] bit 28 is set and its meaning is "
                       "unresolved. Fresh snapshots show battery charging at +90…+140 W "
                       "while this bit remains set, so it is not an established "
                       "unconditional charging prohibition. The unknown alarm is "
                       "preserved, not suppressed; external-control permission remains "
                       "unverified."),
        },
        {
            "code": "fault_map_applicability_unverified",
            "category": "missing_diagnostic_documentation",
            "detail": ("24/30 V1.22 fault words are mask-supported and read zero; "
                       "0x0411-0x0416 are mask-unsupported and V1.22 map applicability "
                       "to V120005/01.36 is unverified; not proof of fault-free."),
        },
        {
            "code": "bms_charge_discharge_permission_unknown",
            "category": "unverified_battery_permission",
            "detail": ("No validated BMS charge/discharge permission or enable register "
                       "exists in reviewed evidence; observed autonomous charging does "
                       "not establish external-control permission."),
        },
        {
            "code": "dynamic_bms_limits_unverified",
            "category": "unverified_battery_permission",
            "detail": ("Pack current limits 0x0644/0x0645 (2.66 A charge / 13.33 A "
                       "discharge) and configured limits 35/35 A are not verified "
                       "authoritative dynamic BMS control limits."),
        },
        {
            "code": "bms_communication_status_unknown",
            "category": "unverified_battery_permission",
            "detail": ("No validated BMS communication-status register; raw BMS "
                       "realtime/protection/alarm semantics remain partly unresolved."),
        },
    ]
    by_code = {item["code"] for item in entries}
    category_map = {
        "bms_charge_permission_unknown": "unverified_battery_permission",
        "bms_charge_permission_denied": "confirmed_electrical_restriction",
        "bms_discharge_permission_unknown": "unverified_battery_permission",
        "bms_discharge_permission_denied": "confirmed_electrical_restriction",
        "dynamic_bms_charge_limit_candidate_unverified": "unverified_battery_permission",
        "dynamic_bms_discharge_limit_candidate_unverified": "unverified_battery_permission",
        "bms_alarm_status_unknown": "missing_diagnostic_documentation",
        "bms_alarm_status_stale": "measurement_not_control_usable",
        "bms_protection_active": "confirmed_electrical_restriction",
        "fault_status_unknown": "missing_diagnostic_documentation",
        "confirmed_fault_active": "confirmed_electrical_restriction",
        "fault_information_stale": "measurement_not_control_usable",
        "control_ownership_not_exclusive": "missing_implementation",
        "watchdog_not_verified": "unverified_command_semantics",
        "restoration_plan_not_ready": "unverified_command_semantics",
    }
    for blocker in readiness.get("blockers") or []:
        code = str(blocker.get("code") or "")
        if not code or code in by_code:
            continue
        category = category_map.get(code)
        if category is None:
            if code.startswith(("required_measurement", "capability", "remote")) or \
                    "stale" in code:
                category = "measurement_not_control_usable"
            else:
                category = "unverified_command_semantics"
        detail = str(blocker.get("detail") or code)
        if code == "bms_alarm_status_unknown":
            detail = ("BMS alarm/protection status is unknown or unresolved. "
                      "Raw 0x9016 bit 28 is set; observed +90…+140 W battery charging "
                      "shows it is not an established unconditional charging "
                      "prohibition, but the bit meaning and external-control "
                      "permission remain unknown.")
        entries.append({
            "code": code, "category": category, "detail": detail,
            "status": blocker.get("status"),
            "readiness_evidence": blocker.get("evidence") or {},
        })
    return entries


def _actual_records(evidence: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    config = evidence.get("configuration_readback") or {}
    records = {}
    for key, spec in PARAMETER_BY_KEY.items():
        evidence_key = spec["evidence_key"]
        record = config.get(evidence_key)
        if record is None and key == "energy_storage_mode":
            record = config.get("energy_management_mode")
        records[key] = record or {}
    return records


def _actual_int(record: Mapping[str, Any] | None) -> int | None:
    if not isinstance(record, Mapping):
        return None
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _raw_hex(words: Any) -> list[str] | None:
    if not isinstance(words, (list, tuple)):
        return None
    return [f"0x{int(word) & 0xFFFF:04X}" for word in words]


def _public_parameter(runtime, spec, record, proposed, active_session):
    value = _actual_int(record)
    raw_words = record.get("raw_words") if isinstance(record, Mapping) else None
    result = {
        "key": spec["key"],
        "label": spec["label"],
        "register": spec["register"],
        "address_hex": f"0x{spec['address']:04X}",
        "address": spec["address"],
        "width": spec["width"],
        "data_type": spec["data_type"],
        "unit": spec["unit"],
        "sign_convention": spec["sign_convention"],
        "documented_range": spec["documented_range"],
        "range_evidence": spec["range_evidence"],
        "evidence_source": spec["evidence_source"],
        "proposal_editable": bool(spec["proposal_editable"]),
        "proposal_kind": spec["proposal_kind"],
        "choices": spec.get("choices"),
        "actual_physical_value": value,
        "actual_raw_words": list(raw_words) if isinstance(raw_words, (list, tuple)) else None,
        "actual_raw_hex": _raw_hex(raw_words),
        "actual_observed_at": record.get("observed_at"),
        "actual_source": record.get("kind"),
        "actual_semantic_status": record.get("semantic_status"),
        "actual_sign_status": record.get("sign_status"),
        "proposed_value": proposed,
        "latest_verified_readback": {
            "value": value,
            "raw_words": list(raw_words) if isinstance(raw_words, (list, tuple)) else None,
            "raw_hex": _raw_hex(raw_words),
            "observed_at": record.get("observed_at"),
            "source": record.get("kind"),
            "block": record.get("block"),
            "semantic_status": record.get("semantic_status"),
            "freshness_note": "latest persisted physical FC03 readback; not proof of a pending command",
        },
        "command_availability": {
            "physical_executable": False,
            "review_available": bool(active_session),
            "proposal_editable": bool(spec["proposal_editable"]),
            "status": "restricted_preparation_only" if spec["proposal_editable"] else "read_only",
            "reasons": [spec["restriction"]],
        },
        "restriction": spec["restriction"],
        "read_only": not spec["proposal_editable"],
    }
    return result


def _proposal_bounds(spec: Mapping[str, Any], limits: Mapping[str, int]) -> tuple[int, int]:
    key = spec["key"]
    if key == "energy_storage_mode":
        return 0, 4
    if key == "timeout_s":
        return 0, 65535
    if key == "timeout_action":
        return 0, 1
    if key == "gdes_w":
        return -limits["max_grid_export_w"], limits["max_grid_import_w"]
    if key in ("blo_w", "bup_w"):
        return -limits["max_discharge_w"], limits["max_charge_w"]
    return spec["documented_range"]["min"], spec["documented_range"]["max"]


class InteractiveControlManager:
    """Thread-safe in-memory session manager with separate audit persistence."""

    def __init__(self, runtime):
        self.runtime = runtime
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def _device(self, device_id: str):
        try:
            return _device_by_id(self.runtime, device_id)
        except KeyError as exc:
            raise ValueError("Unknown device") from exc

    def _forbidden(self, device) -> dict[str, Any] | None:
        if device.id == LABOR_DEVICE_ID:
            return {"control_allowed": False, "reason": CONTROL_FORBIDDEN_REASON}
        if device.id != ARI_DEVICE_ID:
            return {"control_allowed": False,
                    "reason": "Interactive physical control is restricted to ARI inverter_home only"}
        return None

    def _open_audit(self) -> ControlAuditStore:
        return ControlAuditStore(_control_audit_path(self.runtime))

    def _record_event(self, session: Mapping[str, Any], event_type: str,
                      payload: Mapping[str, Any]) -> None:
        audit_session_id = session.get("audit_session_id")
        if not audit_session_id:
            return
        store = self._open_audit()
        try:
            store.record_event(audit_session_id, event_type,
                               {**dict(payload), "physical_transmission": False,
                                "execution_classification": EXECUTION_CLASSIFICATION})
        finally:
            store.close()

    def _recent_events(self, device_id: str) -> list[dict[str, Any]]:
        path = _control_audit_path(self.runtime)
        if not path.is_file():
            return []
        store = self._open_audit()
        try:
            rows = store.device_events(device_id, limit=20)
        except Exception:
            rows = []
        finally:
            store.close()
        return list(reversed(rows))

    def state(self, device_id: str) -> dict[str, Any]:
        device = self._device(device_id)
        forbidden = self._forbidden(device)
        evidence = read_persisted_control_evidence(self.runtime.queries.path, device.id)
        records = _actual_records(evidence)
        readiness = _build_readiness(self.runtime, device)
        live = _live_payload(self.runtime, device)
        restrictions = _restriction_entries(readiness)
        with self._lock:
            session = self._sessions.get(device.id)
            if session is not None:
                proposed_values = dict(session["proposed"])
                session_public = self._session_public(session)
            else:
                proposed_values = {key: _actual_int(records.get(key))
                                   for key in PARAMETER_BY_KEY}
                session_public = None
        parameters = [
            _public_parameter(self.runtime, spec, records.get(spec["key"]),
                              proposed_values.get(spec["key"]),
                              bool(session_public))
            for spec in PARAMETERS
        ]
        summary_metrics = {key: live["computed"].get(key) for key in LIVE_METRIC_NAMES}
        for key in ("battery_voltage_v", "battery_current_a",
                    "pv1_power_w", "pv2_power_w", "load_power_w"):
            summary_metrics[key] = (live["normalized"].get(key) or {}).get("value")
        live_summary = {
            "timestamp": live["timestamp"],
            "cycle_id": live["cycle_id"],
            "metrics": summary_metrics,
        }
        return {
            "contract": INTERACTIVE_CONTRACT,
            "research_only": True,
            "physical_control_locked": True,
            "physical_write_authorized": False,
            "physical_transmission": False,
            "device_id": device.id,
            "device_name": device.name,
            "model": getattr(device, "model", None),
            "firmware": getattr(device, "firmware", None),
            "protocol_version": (ARI_PROTOCOL_VERSION
                                 if device.id == ARI_DEVICE_ID else None),
            "control_allowed": forbidden is None,
            "control_forbidden_reason": forbidden["reason"] if forbidden else None,
            "parameters": parameters,
            "restrictions": restrictions,
            "categories": [
                {"key": key, "label": label}
                for key, label in CATEGORY_LABELS.items()
            ],
            "confirmations": {
                "unbalanced_support_0x1038": "read 1 enabled on ARI; effective "
                "individual-phase behavior in Passive Mode is unverified",
                "delta_capacitors": "permanently connected; do not disconnect",
                "battery_charging_while_alarm_bit28_set_observed": True,
                "battery_charging_while_alarm_bit28_set_note": (
                    "Fresh snapshots show +90…+140 W charging with 0x9016 bit 28 "
                    "set. This bit is not an established unconditional charging "
                    "prohibition; it remains unresolved and is not suppressed."),
                "energy_origin_note": (
                    "Do not classify ordinary grid-powered battery charging as "
                    "successful experimental energy transfer. Do not infer energy "
                    "origin from individual negative phase readings alone; evaluate "
                    "the complete measured active-power balance using PCC phases/"
                    "total, experimental load/DC input, inverter AC phases/total, "
                    "PV contribution and DC battery power."),
                "confirmed_electrical_restrictions": (
                    [item for item in restrictions
                     if item.get("category") == "confirmed_electrical_restriction"]
                    or ["None confirmed in the latest physical snapshot; supported "
                        "fault words read zero, while unresolved BMS alarm bit 28 "
                        "is not treated as an unconditional charging prohibition."]),
            },
            "live": live,
            "live_summary": live_summary,
            "session": session_public,
            "session_active": session_public is not None,
            "recent_events": self._recent_events(device.id),
            "readiness": {
                "overall_status": readiness.get("overall_status"),
                "readiness_reasons": readiness.get("readiness_reasons") or [],
                "physical_control_locked": True,
                "physical_write_authorized": False,
                "physical_transmission": False,
                "blockers": readiness.get("blockers") or [],
            },
            "notes": [
                "Editing a proposed value never transmits a physical command.",
                "Physical apply and restore remain restricted until firmware write "
                "compatibility, evaluation prerequisites and explicit authorization are satisfied.",
                "Delta capacitors must remain connected; software rollback is not "
                "an independent electrical shutdown.",
            ],
        }

    def _session_public(self, session: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "session_id": session["session_id"],
            "audit_session_id": session.get("audit_session_id"),
            "device_id": session["device_id"],
            "operator": session["operator"],
            "experiment_id": session["experiment_id"],
            "note": session.get("note", ""),
            "status": session["status"],
            "started_at": session["started_at"],
            "original_values": dict(session["original"]),
            "original_raw_words": dict(session["original_raw_words"]),
            "original_observed_at": dict(session["original_observed_at"]),
            "extended_original_values": dict(session["extended_original"]),
            "snapshot_complete": bool(session.get("snapshot_complete")),
            "snapshot_integrity_sha256": session.get("snapshot_integrity_sha256"),
            "physical_snapshot": session.get("physical_snapshot"),
            "restoration_plan_preview": session.get("restoration_plan"),
            "proposed_values": dict(session["proposed"]),
            "baseline": session.get("baseline"),
            "baseline_metrics": session.get("baseline_metrics"),
            "last_review": session.get("last_review"),
            "last_apply": session.get("last_apply"),
            "last_restore": session.get("last_restore"),
            "ownership": session.get("ownership"),
            "physical_transmission": False,
            "execution_enabled": False,
            "authorization": {
                "granted": False,
                "physical_write_authorized": False,
                "reason": "No short-lived operator authorization/grant present; "
                          "viewer session is not physical authorization",
            },
        }

    def request_session(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        device = self._device(device_id)
        forbidden = self._forbidden(device)
        if forbidden:
            return {"request_status": "failure", "error_category": "control_forbidden",
                    "error_message": forbidden["reason"], "state": self.state(device_id)}
        body = dict(body or {})
        operator = body.get("operator") or "viewer-operator"
        experiment_id = body.get("experiment_id") or "interactive-research"
        note = body.get("note") or ""
        if not all(isinstance(value, str) and len(value) <= 200
                   for value in (operator, experiment_id, note)):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "operator, experiment_id and note must be bounded text",
                    "state": self.state(device_id)}
        with self._lock:
            if device.id in self._sessions:
                return {"request_status": "failure",
                        "error_category": "session_already_active",
                        "error_message": "An interactive control session is already active for this device",
                        "state": self.state(device_id)}
            evidence = read_persisted_control_evidence(self.runtime.queries.path, device.id)
            records = _actual_records(evidence)
            readiness = _build_readiness(self.runtime, device)
            live = _live_payload(self.runtime, device)
            original = {key: _actual_int(records.get(key)) for key in PARAMETER_BY_KEY}
            original_raw = {
                key: (list(records[key].get("raw_words"))
                      if isinstance(records.get(key), Mapping) and
                      isinstance(records[key].get("raw_words"), (list, tuple)) else None)
                for key in PARAMETER_BY_KEY
            }
            original_observed = {
                key: records[key].get("observed_at") if isinstance(records.get(key), Mapping) else None
                for key in PARAMETER_BY_KEY
            }
            extended_original = {
                "allowed_feed_in_w": original.get("allowed_feed_in_w"),
                "allowed_grid_import_w": original.get("allowed_grid_import_w"),
            }
            base_keys = ("energy_storage_mode", "timeout_s", "timeout_action",
                         "gdes_w", "blo_w", "bup_w")
            snapshot_complete = all(isinstance(original.get(key), int) for key in base_keys)
            physical_snapshot = None
            restoration_plan = None
            snapshot_error = None
            if snapshot_complete:
                try:
                    raw_words = {
                        0x1110: [original["energy_storage_mode"]],
                        0x1184: [original["timeout_s"], original["timeout_action"]],
                        0x1187: encode_passive_setpoints(
                            original["gdes_w"], original["blo_w"], original["bup_w"]),
                    }
                    physical_snapshot = build_physical_snapshot_from_readback(
                        {
                            "energy_storage_mode": original["energy_storage_mode"],
                            "timeout_s": original["timeout_s"],
                            "timeout_action": original["timeout_action"],
                            "gdes_w": original["gdes_w"],
                            "blo_w": original["blo_w"], "bup_w": original["bup_w"],
                            "raw_words": raw_words,
                        },
                        device_id=ARI_DEVICE_ID,
                        firmware=getattr(device, "firmware", None) or ARI_FIRMWARE,
                        protocol_version=ARI_PROTOCOL_VERSION,
                        captured_at=iso_now(),
                        provenance={
                            "source": "interactive_persisted_fc03_readback",
                            "read_only_snapshot": True,
                            "physical_transmission": False,
                        })
                    restoration_plan = build_physical_restoration_plan(physical_snapshot)
                    if extended_original["allowed_feed_in_w"] is not None and \
                            extended_original["allowed_grid_import_w"] is not None:
                        restoration_plan["extended_schedule_candidate"] = {
                            "register_address": 0x1187, "register_width": 10,
                            "register_hex": "0x1187",
                            "raw_encoded_words": encode_passive_scheduling(
                                original["gdes_w"], original["blo_w"],
                                original["bup_w"],
                                extended_original["allowed_feed_in_w"],
                                extended_original["allowed_grid_import_w"]),
                            "firmware_write_applicability": "unverified for V120005/01.36",
                            "note": "10-word alternative candidate; do not assume six-word or ten-word write width",
                        }
                except (PhysicalCommissioningError, ValueError) as exc:
                    snapshot_complete = False
                    snapshot_error = str(exc)
            restrictions = _restriction_entries(readiness)
            baseline_metrics = {key: live["computed"].get(key) for key in LIVE_METRIC_NAMES}
            for key in ("battery_voltage_v", "battery_current_a",
                        "pv1_power_w", "pv2_power_w", "load_power_w"):
                baseline_metrics[key] = (live["normalized"].get(key) or {}).get("value")
            started_at = iso_now()
            audit_session_id = None
            try:
                store = self._open_audit()
                try:
                    audit_session_id = store.begin_session(
                        device_id=device.id,
                        firmware=getattr(device, "firmware", None),
                        operator=operator,
                        authorization={
                            "authorization_id": "interactive-preparation-session",
                            "operator": operator,
                            "experiment_id": experiment_id,
                            "physical_execution_authorized": False,
                            "preparation_only": True,
                        },
                        started_at=started_at,
                        execution_classification=EXECUTION_CLASSIFICATION)
                    store.record_event(audit_session_id, "interactive_control_session_requested", {
                        "device_id": device.id,
                        "firmware": getattr(device, "firmware", None),
                        "protocol_version": ARI_PROTOCOL_VERSION,
                        "operator": operator,
                        "experiment_id": experiment_id,
                        "note": note,
                        "snapshot_complete": snapshot_complete,
                        "snapshot_integrity_sha256": (physical_snapshot or {}).get(
                            "integrity_sha256"),
                        "snapshot_error": snapshot_error,
                        "restriction_codes": [item["code"] for item in restrictions],
                        "summary": "Control session requested (preparation/review only; no physical writes)",
                        "display_label": "Session requested",
                        "physical_transmission": False,
                        "execution_classification": EXECUTION_CLASSIFICATION,
                    })
                finally:
                    store.close()
            except Exception as exc:
                return {"request_status": "failure",
                        "error_category": "audit_store_unavailable",
                        "error_message": f"{type(exc).__name__}: {exc}",
                        "state": self.state(device_id)}
            session = {
                "session_id": str(uuid.uuid4()),
                "audit_session_id": audit_session_id,
                "device_id": device.id,
                "operator": operator,
                "experiment_id": experiment_id,
                "note": note,
                "status": "active_preparation_only",
                "started_at": started_at,
                "original": original,
                "original_raw_words": original_raw,
                "original_observed_at": original_observed,
                "extended_original": extended_original,
                "snapshot_complete": snapshot_complete,
                "snapshot_error": snapshot_error,
                "snapshot_integrity_sha256": (physical_snapshot or {}).get("integrity_sha256"),
                "physical_snapshot": physical_snapshot,
                "restoration_plan": restoration_plan,
                "proposed": {
                    key: (original.get(key) if original.get(key) is not None else 0)
                    for key in PARAMETER_BY_KEY
                },
                "baseline": {
                    "captured_at": live["timestamp"],
                    "cycle_id": live["cycle_id"],
                    "metrics": live["computed"],
                    "normalized": live["normalized"],
                    "raw": live["raw"],
                },
                "baseline_metrics": baseline_metrics,
                "last_review": None,
                "last_apply": None,
                "last_restore": None,
                "ownership": {
                    "status": "monitoring_acquisition_active",
                    "exclusive_control_ownership": False,
                    "physical_handover_performed": False,
                    "note": "Production monitoring remains the single active channel owner; "
                            "no second Modbus master or serial port was opened.",
                },
            }
            self._sessions[device.id] = session
        return {"request_status": "success", "session": self._session_public(session),
                "state": self.state(device_id)}

    def _require_session(self, device_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        device = self._device(device_id)
        forbidden = self._forbidden(device)
        if forbidden:
            raise ValueError(forbidden["reason"])
        session = self._sessions.get(device.id)
        if session is None:
            raise ValueError("No active interactive control session; request a session first")
        return device, session

    def propose(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                device, session = self._require_session(device_id)
            except ValueError as exc:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(exc), "state": self.state(device_id)}
            values = body.get("values") if isinstance(body, Mapping) else None
            if not isinstance(values, Mapping) or not values:
                return {"request_status": "failure", "error_category": "invalid_request",
                        "error_message": "values mapping is required",
                        "state": self.state(device_id)}
            limits = _theme_limit_values(getattr(self.runtime, "ems_config", None))
            proposed = dict(session["proposed"])
            errors = []
            for key, raw_value in values.items():
                spec = PARAMETER_BY_KEY.get(key)
                if spec is None:
                    errors.append(f"unknown parameter {key!r}")
                    continue
                if isinstance(raw_value, bool) or not isinstance(raw_value, int):
                    errors.append(f"{key} must be an integer")
                    continue
                if not spec["proposal_editable"]:
                    current = session["original"].get(key)
                    if raw_value != current:
                        errors.append(f"{key} is read-only: {spec['restriction']}")
                    continue
                low, high = _proposal_bounds(spec, limits)
                if not low <= raw_value <= high:
                    errors.append(
                        f"{key}={raw_value} outside operator proposal range [{low}, {high}] "
                        "(EMS configured research limits; not manufacturer BMS permission)")
                    continue
                if key == "energy_storage_mode" and raw_value not in (0, 3):
                    errors.append("energy_storage_mode proposal is restricted to 0 self-use or 3 Passive")
                    continue
                proposed[key] = raw_value
            if proposed.get("blo_w", 0) > proposed.get("bup_w", 0):
                errors.append("Blo must be <= Bup")
            if errors:
                return {"request_status": "failure",
                        "error_category": "proposal_validation_failed",
                        "error_message": "; ".join(errors),
                        "errors": errors, "state": self.state(device_id)}
            changed = {key: value for key, value in proposed.items()
                       if value != session["original"].get(key)}
            session["proposed"] = proposed
            session["last_review"] = None
            self._record_event(session, "interactive_control_proposal_updated", {
                "changed_values": changed,
                "proposed_values": proposed,
                "summary": "Proposed values updated (no physical command transmitted)",
                "display_label": "Proposal updated",
                "physical_transmission": False,
            })
        return {"request_status": "success",
                "proposed_values": dict(proposed),
                "changed_values": changed,
                "state": self.state(device_id)}

    def _command_review(self, device, session, restrictions) -> dict[str, Any]:
        original = session["original"]
        proposed = session["proposed"]
        commands = []
        firmware = getattr(device, "firmware", None) or ARI_FIRMWARE
        changes = {key: {"original": original.get(key),
                         "proposed": proposed.get(key)}
                   for key in PARAMETER_BY_KEY
                   if proposed.get(key) != original.get(key)}

        def add_plan(plan_dict, *, width_candidate, extra_restrictions=None):
            plan_dict = dict(plan_dict)
            plan_dict.update({
                "executable": False,
                "physical_transmission": False,
                "prepared_only": True,
                "firmware_write_applicability": "unverified for V120005/01.36",
                "write_width_verified": False,
                "width_candidate": width_candidate,
                "restrictions": list(extra_restrictions or [
                    "firmware_write_width_unverified",
                    "physical_command_gateway_not_deployed",
                    "operator_authorization_not_granted",
                ]),
                "record_kind": "interactive_physical_control_command_review",
            })
            commands.append(plan_dict)

        if proposed.get("energy_storage_mode") != original.get("energy_storage_mode"):
            plan = prepare_command_plan(
                CommandType.PREPARE_OPERATING_MODE_TRANSITION,
                device_id=device.id, firmware=firmware, transport="remote_rtu",
                mode=proposed["energy_storage_mode"])
            add_plan(plan.to_dict(), width_candidate="single_register_fc16")
        if proposed.get("timeout_s") != original.get("timeout_s") or \
                proposed.get("timeout_action") != original.get("timeout_action"):
            plan = prepare_command_plan(
                CommandType.PREPARE_WATCHDOG_CONFIGURATION,
                device_id=device.id, firmware=firmware, transport="remote_rtu",
                timeout_s=proposed["timeout_s"],
                timeout_action=proposed["timeout_action"])
            add_plan(plan.to_dict(), width_candidate="two_word_timeout_group_fc16")
        setpoint_changed = any(
            proposed.get(key) != original.get(key)
            for key in ("gdes_w", "blo_w", "bup_w"))
        if setpoint_changed:
            gdes = proposed["gdes_w"]
            blo = proposed["blo_w"]
            bup = proposed["bup_w"]
            six = prepare_command_plan(
                CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
                device_id=device.id, firmware=firmware, transport="remote_rtu",
                gdes_w=gdes, blo_w=blo, bup_w=bup)
            add_plan(six.to_dict(), width_candidate="six_word_v122_community")
            feed = original.get("allowed_feed_in_w")
            imp = original.get("allowed_grid_import_w")
            if isinstance(feed, int) and isinstance(imp, int):
                words = encode_passive_scheduling(gdes, blo, bup, feed, imp)
                ten = {
                    "command_id": str(uuid.uuid4()),
                    "command_type": "prepare_extended_passive_scheduling_block",
                    "device_id": device.id,
                    "firmware": firmware,
                    "protocol_version": ARI_PROTOCOL_VERSION,
                    "transport": "remote_rtu",
                    "function_code": 16,
                    "register_address": 0x1187,
                    "register_width": 10,
                    "register_hex": "0x1187",
                    "proposed_value": {
                        "gdes_w": gdes, "blo_w": blo, "bup_w": bup,
                        "allowed_feed_in_w": feed,
                        "allowed_grid_import_w": imp,
                    },
                    "raw_encoded_words": words,
                    "encoding": "five high-word-first signed I32 fields: Gdes, Blo, Bup, Allowed feed-in, Allowed grid import",
                    "unit": "W",
                    "expected_readback": {
                        "raw_words": list(words),
                        "decoded": {
                            "gdes_w": gdes, "blo_w": blo, "bup_w": bup,
                            "allowed_feed_in_w": feed,
                            "allowed_grid_import_w": imp,
                        },
                    },
                    "documented_source": "SOFAR V1.41/V1.43 section 5.12; actual physical read 0x1187/10 acquired",
                }
                add_plan(ten, width_candidate="ten_word_v141_v143")
            else:
                commands.append({
                    "command_id": str(uuid.uuid4()),
                    "command_type": "prepare_extended_passive_scheduling_block",
                    "device_id": device.id, "firmware": firmware,
                    "register_address": 0x1187, "register_width": 10,
                    "prepared_only": True, "physical_transmission": False,
                    "executable": False,
                    "firmware_write_applicability": "unverified for V120005/01.36",
                    "width_candidate": "ten_word_v141_v143",
                    "status": "unavailable_missing_original_extended_values",
                    "restrictions": ["missing_original_extended_values",
                                     "firmware_write_width_unverified"],
                })
        status = "no_changes" if not commands else "prepared_review_only"
        review = {
            "review_id": str(uuid.uuid4()),
            "reviewed_at": iso_now(),
            "status": status,
            "changes": changes,
            "commands": commands,
            "command_count": len(commands),
            "restoration_plan": session.get("restoration_plan"),
            "restrictions": list(restrictions),
            "blocker_codes": [item["code"] for item in restrictions],
            "physical_execution_available": False,
            "physical_transmission": False,
            "executable": False,
            "no_automatic_retry": True,
            "note": ("Review only. There is no unrestricted write interface and no "
                     "physical command is transmitted. Six-word and ten-word Passive "
                     "scheduling writes are both shown as unverified width candidates."),
        }
        return review

    def review(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                device, session = self._require_session(device_id)
            except ValueError as exc:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(exc), "state": self.state(device_id)}
            readiness = _build_readiness(self.runtime, device)
            restrictions = _restriction_entries(readiness)
            review = self._command_review(device, session, restrictions)
            session["last_review"] = review
            self._record_event(session, "interactive_control_command_reviewed", {
                "review_id": review["review_id"],
                "status": review["status"],
                "changes": review["changes"],
                "commands": [
                    {"command_type": item.get("command_type"),
                     "register_address": item.get("register_address"),
                     "register_width": item.get("register_width"),
                     "raw_encoded_words": item.get("raw_encoded_words"),
                     "width_candidate": item.get("width_candidate")}
                    for item in review["commands"]
                ],
                "blocker_codes": review["blocker_codes"],
                "summary": "Proposed command reviewed (preparation only, not transmitted)",
                "display_label": "Command reviewed",
                "physical_transmission": False,
            })
        return {"request_status": "success", "review": review,
                "state": self.state(device_id)}

    def apply(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                device, session = self._require_session(device_id)
            except ValueError as exc:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(exc), "state": self.state(device_id)}
            readiness = _build_readiness(self.runtime, device)
            restrictions = _restriction_entries(readiness)
            review = session.get("last_review")
            if review is None or review.get("status") == "no_changes":
                review = self._command_review(device, session, restrictions)
                session["last_review"] = review
            live = _live_payload(self.runtime, device)
            electrical_before = {
                "timestamp": live["timestamp"], "cycle_id": live["cycle_id"],
                "metrics": live["computed"], "normalized": live["normalized"],
                "raw": live["raw"],
            }
            requested_at = iso_now()
            outcome = {
                "request_status": "failure",
                "error_category": "physical_execution_restricted",
                "requested_at": requested_at,
                "executed": False,
                "physical_transmission": False,
                "physical_write_authorized": False,
                "status": "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                "review": review,
                "blockers": restrictions,
                "electrical_before": electrical_before,
                "message": ("Proposed command was NOT transmitted. Exact unresolved "
                            "prerequisites are listed in blockers."),
            }
            if review.get("status") == "no_changes":
                outcome.update({
                    "error_category": "no_proposed_changes",
                    "status": "NO_CHANGES",
                    "message": "No proposed parameter differs from the captured original configuration.",
                })
            session["last_apply"] = outcome
            self._record_event(session, "interactive_control_apply_requested", {
                "review_id": review.get("review_id"),
                "status": outcome["status"],
                "error_category": outcome["error_category"],
                "executed": False,
                "physical_transmission": False,
                "blocker_codes": [item["code"] for item in restrictions],
                "changes": review.get("changes"),
                "commands": [
                    {"command_type": item.get("command_type"),
                     "register_address": item.get("register_address"),
                     "register_width": item.get("register_width"),
                     "raw_encoded_words": item.get("raw_encoded_words"),
                     "width_candidate": item.get("width_candidate")}
                    for item in review.get("commands") or []
                ],
                "electrical_before": electrical_before,
                "summary": (f"Apply refused ({outcome['status']}); no physical command transmitted"),
                "display_label": "Apply refused (no write)",
                "physical_transmission": False,
            })
            audit_commands = []
            try:
                store = self._open_audit()
                try:
                    for command in review.get("commands") or []:
                        if not isinstance(command, Mapping):
                            continue
                        payload = dict(command)
                        payload.setdefault("record_kind",
                                           "interactive_physical_control_command_review")
                        payload["physical_transmission"] = False
                        payload["execution_classification"] = EXECUTION_CLASSIFICATION
                        row_id = store.record_command(
                            session["audit_session_id"], command=payload,
                            validation_result={
                                "status": outcome["status"],
                                "executed": False,
                                "blocker_codes": [item["code"] for item in restrictions],
                                "firmware_write_applicability": "unverified for V120005/01.36",
                            },
                            simulated_transmission_result={
                                "status": "not_transmitted",
                                "physical_transmission": False,
                                "blockers": [item["code"] for item in restrictions],
                            },
                            simulated_readback=None,
                            execution_classification=EXECUTION_CLASSIFICATION)
                        audit_commands.append(row_id)
                finally:
                    store.close()
            except Exception as exc:
                outcome["audit_command_error"] = f"{type(exc).__name__}: {exc}"
            outcome["audit_command_ids"] = audit_commands
        return {**outcome, "state": self.state(device_id)}

    def restore(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            try:
                device, session = self._require_session(device_id)
            except ValueError as exc:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(exc), "state": self.state(device_id)}
            readiness = _build_readiness(self.runtime, device)
            restrictions = _restriction_entries(readiness)
            plan = session.get("restoration_plan")
            if plan is None:
                plan = {
                    "status": "not_prepared",
                    "reason": session.get("snapshot_error") or "original snapshot incomplete",
                    "physical_transmission": False,
                    "executable": False,
                }
            result = {
                "request_status": "failure",
                "error_category": "physical_execution_restricted",
                "status": "PREPARED_RESTORATION_NOT_EXECUTED",
                "requested_at": iso_now(),
                "executed": False,
                "physical_transmission": False,
                "physical_write_authorized": False,
                "restoration_plan": plan,
                "blockers": restrictions,
                "message": ("Restoration plan prepared from captured original configuration; "
                            "no physical write was transmitted. Exact blockers are listed."),
            }
            session["last_restore"] = result
            self._record_event(session, "interactive_control_restore_requested", {
                "status": result["status"],
                "executed": False,
                "physical_transmission": False,
                "snapshot_integrity_sha256": session.get("snapshot_integrity_sha256"),
                "blocker_codes": [item["code"] for item in restrictions],
                "summary": "Original configuration restoration plan prepared (not executed)",
                "display_label": "Restore preview",
                "physical_transmission": False,
            })
        return {**result, "state": self.state(device_id)}

    def end_session(self, device_id: str) -> dict[str, Any]:
        with self._lock:
            device = self._device(device_id)
            session = self._sessions.pop(device.id, None)
            if session is None:
                return {"request_status": "failure", "error_category": "session_not_active",
                        "error_message": "No active interactive control session",
                        "state": self.state(device_id)}
            session["status"] = "ended"
            self._record_event(session, "interactive_control_session_ended", {
                "status": "ended",
                "summary": "Interactive control session ended; no physical command transmitted",
                "display_label": "Session ended",
                "physical_transmission": False,
            })
            if session.get("audit_session_id"):
                store = self._open_audit()
                try:
                    store.finish_session(session["audit_session_id"],
                                         status="ended_preparation_only")
                finally:
                    store.close()
            result = {"request_status": "success", "session": self._session_public(session),
                      "physical_transmission": False}
        return {**result, "state": self.state(device_id)}


def control_events(runtime, device_id: str, *, start: str | None = None,
                   end: str | None = None, limit: int = 500) -> dict[str, Any]:
    device = _device_by_id(runtime, device_id)
    path = _control_audit_path(runtime)
    events: list[dict[str, Any]] = []
    if path.is_file():
        store = ControlAuditStore(path)
        try:
            events = store.device_events(device.id, start_at=start, end_at=end,
                                         limit=limit)
        finally:
            store.close()
    return {
        "contract": "interactive_control_events_v1",
        "device_id": device.id,
        "start": start, "end": end,
        "events": events,
        "physical_transmission": False,
        "note": ("Command/session events are separate audit markers, not "
                 "measurements; electrical measurements remain unchanged."),
    }


__all__ = [
    "INTERACTIVE_CONTRACT", "PARAMETERS", "InteractiveControlManager",
    "control_events",
]
