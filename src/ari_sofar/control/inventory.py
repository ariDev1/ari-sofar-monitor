"""Audit inventory of all reviewed inverter-control functions and blockers.

This module is pure metadata.  It does not contact a device, create an
authorization file or make any function executable.  It exists so the API,
documentation and tests share one exhaustive list of implemented, read-only,
partially implemented, unsupported and unresolved control functions with their
manufacturer evidence and exact blockers.
"""
from __future__ import annotations

from typing import Any, Mapping

from .firmware_semantics import control_applicability_notes
from ari_sofar.device_ids import ARI_DEVICE_ID

INVENTORY_CONTRACT = "control_function_inventory_v1"

# Each entry maps one electrical function/register group to implementation,
# commissioning and restriction evidence.  ``physical_execution`` is the
# static baseline; per-device capability resolution can only reduce it.
CONTROL_FUNCTION_INVENTORY: tuple[dict[str, Any], ...] = (
    {
        "id": "operating_mode_self_use_passive",
        "label": "Operating mode Self-use / Passive (0x1110/1)",
        "registers": ["0x1110/1"],
        "command_id": "operating_mode",
        "function_ids": ["self_use_mode", "passive_mode"],
        "category": "operating_mode",
        "manufacturer_support": "documented enum 0 self-use, 3 Passive; manual V13.2 modes",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0, 3],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": ["explicit_authorization_required", "fresh_control_preflight_required"],
        "notes": "ARI V120005 mode 0<->3 readback-verified and restored; other modes remain blocked.",
    },
    {
        "id": "passive_schedule_gdes_blo_bup",
        "label": "Passive Gdes/Blo/Bup schedule (0x1187/6)",
        "registers": ["0x1187/2", "0x1189/2", "0x118B/2"],
        "command_id": "passive_schedule",
        "function_ids": ["gdes", "blo", "bup"],
        "category": "passive_scheduling",
        "manufacturer_support": "V1.22/2021 Gdes/Blo/Bup with Passive prerequisite",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [3],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": [
            "explicit_authorization_required", "passive_mode_verified_required",
            "watchdog_must_remain_0_0", "fresh_control_preflight_required"],
        "notes": "Six-word FC16 block; ordered schedule then mode restoration verified on ARI.",
    },
    {
        "id": "passive_schedule_extended",
        "label": "Extended Passive 10-word schedule (0x1187/10)",
        "registers": ["0x1187/2", "0x1189/2", "0x118B/2", "0x118D/2", "0x118F/2"],
        "command_id": "passive_schedule_extended",
        "function_ids": ["extended_passive_schedule"],
        "category": "passive_scheduling",
        "manufacturer_support": "V1.41/V1.43 add allowed feed-in/import fields; conflicting 2021 legacy map",
        "software_implemented": True,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "extended_passive_sign_scope_unresolved",
            "ten_word_fc16_grouping_order_unverified",
            "gateway_extended_rule_not_deployed_and_not_offered",
            "physical_commissioning_required"],
        "notes": "Codec/gateway rule validation/restoration path implemented and synthetic-tested only.",
    },
    {
        "id": "passive_watchdog_fallback",
        "label": "Passive watchdog timeout/action (0x1184/2)",
        "registers": ["0x1184/2", "0x1185/1"],
        "command_id": None,
        "function_ids": [],
        "category": "passive_scheduling",
        "manufacturer_support": "documented timeout/action but action 1 conflicts between revisions",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "fallback_action_1_semantics_unresolved",
            "watchdog_refresh_cadence_unverified",
            "write_not_implemented"],
        "notes": "Stored 0/0 timeout disabled/inert; read-only display and preflight check only.",
    },
    {
        "id": "remote_power_reactive_q",
        "label": "Reactive power target Q in 0x1105/5",
        "registers": ["0x1105/1", "0x1106/1", "0x1107/1", "0x1108/1", "0x1109/1"],
        "command_id": "remote_power_block",
        "function_ids": ["reactive_power_target"],
        "category": "ac_power_regulation",
        "manufacturer_support": "V1.22/2021 reactive percentage target with local/remote flags",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": ["explicit_authorization_required", "self_use_verified_required",
                     "fresh_control_preflight_required"],
        "notes": "Atomic five-word block; sign/model-limit relationship remains research-only.",
    },
    {
        "id": "remote_power_factor",
        "label": "Power factor target in 0x1105/5",
        "registers": ["0x1109/1"],
        "command_id": "remote_power_block",
        "function_ids": ["power_factor_target"],
        "category": "ac_power_regulation",
        "manufacturer_support": "V1.22/2021 signed PF target -1.00..1.00",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": ["explicit_authorization_required", "self_use_verified_required"],
        "notes": "Physically command/readback verified and restored on ARI Self-use; Passive precedence unverified.",
    },
    {
        "id": "active_output_limit",
        "label": "Active output limit in 0x1105/5",
        "registers": ["0x1106/1"],
        "command_id": "remote_power_block",
        "function_ids": ["active_output_limit"],
        "category": "ac_power_regulation",
        "manufacturer_support": "V1.22/2021 output percentage limit",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": ["explicit_authorization_required", "self_use_verified_required"],
        "notes": "Physically command/readback verified and restored on ARI Self-use; range conflict V1.43 0..110% remains documentary only.",
    },
    {
        "id": "active_input_limit",
        "label": "Active input limit in 0x1105/5",
        "registers": ["0x1107/1"],
        "command_id": "remote_power_block",
        "function_ids": ["active_input_limit"],
        "category": "ac_power_regulation",
        "manufacturer_support": "V1.22/2021 input percentage limit",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": ["explicit_authorization_required", "self_use_verified_required"],
        "notes": "Physically command/readback verified and restored on ARI Self-use.",
    },
    {
        "id": "remote_power_ramp_response",
        "label": "Active ramp / reactive response dynamics (0x110A/0x110B)",
        "registers": ["0x110A/1", "0x110B/1"],
        "command_id": None,
        "function_ids": [],
        "category": "ac_power_regulation",
        "manufacturer_support": "documented but 0x110A units conflict (% rate vs Pn/min)",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "ramp_unit_conflict_unresolved",
            "grouping_with_0x1105_block_unverified",
            "fresh_readback_and_commissioning_required"],
        "notes": "Read-only display/research evidence; 0x110A/0x110B writes remain unimplemented/blocked.",
    },
    {
        "id": "feed_in_limitation",
        "label": "Feed-in limitation 0x1023/2",
        "registers": ["0x1023/1", "0x1024/1"],
        "command_id": "feed_in_limit",
        "function_ids": ["feed_in_limit"],
        "category": "ac_power_regulation",
        "manufacturer_support": "manual V13.2 feed-in limit; atomic mode+power block",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": [
            "explicit_feed_in_limit_opt_in_required",
            "self_use_verified_required",
            "only_modes_0_1_reviewed_2_3_blocked"],
        "notes": "Mode 1/100 W physically verified and restored on ARI Self-use; modes 2/3 conflict across revisions and stay blocked.",
    },
    {
        "id": "remote_on_off",
        "label": "Remote on/off 0x1104/1",
        "registers": ["0x1104/1"],
        "command_id": "remote_on_off",
        "function_ids": ["remote_on_off"],
        "category": "ac_power_regulation",
        "manufacturer_support": "V1.22/2021 0 power off / 1 power on; 0x10A5 note is apparent typo",
        "software_implemented": True,
        "commissioned_devices": [ARI_DEVICE_ID],
        "commissioned_modes": [0],
        "physical_execution": "available_via_existing_authorized_control_path",
        "blockers": ["explicit_remote_on_off_opt_in_required",
                     "self_use_verified_required", "not_electrical_isolation"],
        "notes": "ARI V120005 Self-use 1->0->1 readback-verified; expected fault 162 only while stopped; restored to state 2.",
    },
    {
        "id": "unbalanced_support",
        "label": "Unbalanced Support 0x1038/1",
        "registers": ["0x1038/1", "0x1035/1"],
        "command_id": "unbalanced_support",
        "function_ids": ["unbalanced_support"],
        "category": "ac_power_regulation",
        "manufacturer_support": "manual V13.2 per-phase current support with smart meter and parallel disabled",
        "software_implemented": True,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "physical_write_rejected_exception_0x04",
            "refusal_cause_unresolved_no_retry_without_new_evidence",
            "effective_phase_behavior_unverified"],
        "notes": "Raw 1 enabled on both devices; one ARI 1->0 write rejected exception 0x04, readback unchanged.",
    },
    {
        "id": "pcc_power_bias",
        "label": "PCC Power Bias calibration 0x1069/1",
        "registers": ["0x1069/1"],
        "command_id": None,
        "function_ids": [],
        "category": "pcc_configuration",
        "manufacturer_support": "V1.22/manual +/-300 W PCC acquisition calibration",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "read_only_calibration_must_not_falsify_measurements",
            "capability_mask_declares_unsupported",
            "write_not_implemented"],
        "notes": "Both builds populate/consume the field internally; raw 0 on both; never writable here.",
    },
    {
        "id": "pcc_purchase_control",
        "label": "PCC Purchase Control 0x106A/1 + 0x106B/1",
        "registers": ["0x106A/1", "0x106B/1"],
        "command_id": None,
        "function_ids": [],
        "category": "pcc_configuration",
        "manufacturer_support": "manual V13.2 PCC buy control total-power enable/limit",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "capability_mask_declares_unsupported",
            "0x106B_raw_zero_conflicts_with_ARI_LCD_3.0kW",
            "effective_limit_and_write_semantics_unresolved",
            "write_not_implemented"],
        "notes": "Both builds populate/consume fields internally; read-only display only.",
    },
    {
        "id": "pcc_meter_control_source",
        "label": "PCC Meter Control / source configuration 0x1060/1, CT ratio 0x1062/1",
        "registers": ["0x1060/1", "0x1062/1"],
        "command_id": None,
        "function_ids": [],
        "category": "pcc_configuration",
        "manufacturer_support": "documented 0x1060 selector; firmware implementations differ",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "V120005_boolean_field_has_no_ARM_consumer_found",
            "V112351_unpopulated_placeholder_not_a_mode",
            "no_proven_selectable_source_or_write_procedure"],
        "notes": "Read-only evidence/interpretation; do not infer meter disabled from Labor raw zero.",
    },
    {
        "id": "peak_shaving",
        "label": "Peak Shaving mode/parameters (0x1110=4, 0x1130-0x1135)",
        "registers": ["0x1110/1", "0x1130/2", "0x1132/2", "0x1134/1", "0x1135/1"],
        "command_id": "peak_shaving_thresholds",
        "function_ids": ["peak_shaving_thresholds"],
        "category": "operating_mode",
        "manufacturer_support": "manual/V1.41/V1.43 describe mode and fields; direction statically reconciled (0x1130 import/buy, 0x1132 export/sell)",
        "software_implemented": True,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "requires_explicit_per_device_ari_acceptance_and_supervised_commissioning",
            "observed_original_0_0_not_exactly_restorable_V120005",
            "0x1134_0x1135_mask_unsupported",
            "gateway_mode4_and_peak_rules_not_deployed_on_live_omarchy"],
        "notes": ("Peak Shaving mode 4 is implemented through the device-specific, "
                  "explicitly authorized ARI 0x1110 command chain and atomic "
                  "0x1130/4 block codec/preflight/readback/class-B restore path. "
                  "Uncommissioned devices remain restricted to {0,3}; live "
                  "gateway/config deployment and supervised physical transient "
                  "verification remain required. Original persisted thresholds "
                  "remain [0,0,0,0] and are retained/preserved under class B."),
    },
    {
        "id": "time_of_use",
        "label": "Time-of-use mode/rules (0x1110=1, 0x1111, 0x1113-0x112F)",
        "registers": ["0x1110/1", "0x1111/1", "0x1113/13", "0x1120/16"],
        "command_id": None,
        "function_ids": [],
        "category": "operating_mode",
        "manufacturer_support": "manual V13.2 section 7.3.2",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "selector_rule_encoding_and_push_semantics_unverified",
            "mode_not_offered", "write_not_implemented"],
        "notes": "Read-only diagnostics now acquire selector/rule words; no write path.",
    },
    {
        "id": "timed_charge_discharge",
        "label": "Timed charge/discharge mode/rules (0x1110=2, 0x1112-0x112F)",
        "registers": ["0x1110/1", "0x1112/1", "0x1113/13", "0x1120/16"],
        "command_id": None,
        "function_ids": [],
        "category": "operating_mode",
        "manufacturer_support": "manual V13.2 section 7.3.3 and 0x1112 enable bitmask",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": [
            "rule_encoding_and_push_semantics_unverified",
            "mode_not_offered", "write_not_implemented"],
        "notes": "Enable bit read-only; no schedule write path.",
    },
    {
        "id": "svg_reactive",
        "label": "SVG fixed reactive power setting (0x110C/1)",
        "registers": ["0x110C/1", "0x1105/1"],
        "command_id": None,
        "function_ids": [],
        "category": "ac_power_regulation",
        "manufacturer_support": "V1.22 only; absent from 2021 map",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": ["capability_mask_declares_unsupported", "write_not_implemented"],
        "notes": "Never requested; SVG feature not exposed.",
    },
    {
        "id": "per_phase_active_reactive_setpoint",
        "label": "Per-phase active/reactive power setpoint",
        "registers": [],
        "command_id": None,
        "function_ids": [],
        "category": "per_phase_control",
        "manufacturer_support": "no verified manufacturer per-phase dispatch register found",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": ["no_verified_register_api", "unbalanced_support_is_not_per_phase_setpoint"],
        "notes": "No API exists or is fabricated; aggregate Gdes/Blo/Bup only.",
    },
    {
        "id": "self_use_deadband",
        "label": "Self-use delta-P deadband (<100 W manual behavior)",
        "registers": [],
        "command_id": None,
        "function_ids": [],
        "category": "firmware_behavior",
        "manufacturer_support": "manual V13.2 section 7.3.1",
        "software_implemented": False,
        "commissioned_devices": [],
        "commissioned_modes": [],
        "physical_execution": "blocked",
        "blockers": ["no_documented_modbus_register", "not_configurable"],
        "notes": "Informational only; actual threshold/filter unverified externally.",
    },
)


CONTROL_QUESTION_RESOLUTIONS = {
    "pcc_power_bias": {
        "decision": "blocked_read_only_calibration",
        "implementation_status": "read_only_display_and_firmware_interpretation_only",
        "verified_basis": [
            "V122/manual document +/-300 W PCC acquisition calibration",
            "both ARM response builders populate 0x1069 and ARM consumes bias",
            "raw zero observed on both devices; capability mask declares unsupported",
            "calibration could falsify PCC measurements or bypass export limits"],
        "blockers": [
            "capability_mask_declares_unsupported", "mask_exception_and_semantics_unverified",
            "calibration_could_falsify_measurements"],
        "physical_execution_blocked": True,
    },
    "pcc_purchase_control": {
        "decision": "blocked_mask_unsupported_and_readback_conflict",
        "implementation_status": "read_only_display_and_firmware_interpretation_only",
        "verified_basis": [
            "V122/V1.41/manual document total-power purchase enable/limit",
            "both response builders populate 0x106A/0x106B and ARM consumes both",
            "raw zero read on both but mask declares unsupported",
            "0x106B raw zero conflicts with ARI LCD 3.0 kW and effective limit unknown"],
        "blockers": [
            "capability_mask_declares_unsupported", "0x106B_readback_conflict",
            "effective_limit_and_priority_unverified"],
        "physical_execution_blocked": True,
    },
    "feed_in_regulation": {
        "decision": "modes_0_1_implemented_and_commissioned_modes_2_3_blocked",
        "implementation_status": "implemented_two_word_fc16_with_explicit_opt_in",
        "verified_basis": [
            "modes 0 disabled and 1 default feed-in are common across all revisions",
            "mode 1/100 W physically written/readback-verified/restored on ARI V120005 Self-use",
            "non-negative raw 0..32767 makes U16 x100W and I16 x0.1kW numerically identical",
            "modes 2/3 conflict between 2021/V1.22 and V1.41/V1.43; negative range blocked"],
        "blockers": [
            "modes_2_3_revision_conflict", "passive_mode_interaction_unverified",
            "explicit_authorization_required"],
        "physical_execution_blocked": False,
    },
    "extended_passive_scheduling": {
        "decision": "implemented_but_withheld_pending_sign_scope_and_grouping",
        "implementation_status": "codec_gateway_validation_review_restoration_implemented",
        "verified_basis": [
            "six-word 0x1187/6 is physically commissioned; ten-word path is separate scope",
            "0x118D/0x118F V1.41 labels conflict with 2021/community bound usage",
            "ten-word FC16 grouping/order not physically confirmed on V120005/01.36",
            "deployed gateway does not offer explicit extended scope by default"],
        "blockers": [
            "extended_passive_sign_scope_unresolved",
            "ten_word_fc16_grouping_order_unverified",
            "gateway_extended_rule_not_deployed_or_offered",
            "physical_commissioning_required"],
        "physical_execution_blocked": True,
    },
    "unbalanced_support": {
        "decision": "retained_but_physically_blocked_after_exception_0x04",
        "implementation_status": "software_and_exact_scope_retained_uncommissioned",
        "verified_basis": [
            "raw 1 enabled on ARI and Labor; parallel control 0x1035=0",
            "one supervised ARI 1->0 FC16 write rejected Modbus exception 0x04, readback unchanged",
            "request framing/address/width/value ruled out; device-side cause unresolved",
            "manufacturer describes per-phase current response, not per-phase active setpoint"],
        "blockers": [
            "write_rejected_exception_0x04_cause_unresolved",
            "effective_phase_behavior_unverified",
            "no_retry_without_new_evidence_and_authorization"],
        "physical_execution_blocked": True,
    },
}


EXACT_OUTSTANDING_BLOCKERS = {
    "operating_mode_self_use_passive": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles for "
        "modes 0 and 3 only; requires explicit per-device operator commissioning, "
        "authorised scope and fresh protections/preflight. ARI physical evidence "
        "is not inherited; other modes remain unavailable pending separate "
        "authorised commissioning."),
    "passive_schedule_gdes_blo_bup": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles in "
        "verified Passive mode; requires explicit per-device operator "
        "commissioning, authorised schedule scope, Passive prerequisite, stored "
        "watchdog 0/0 and fresh preflight/readback/restoration. ARI physical "
        "evidence is not inherited."),
    "passive_schedule_extended": (
        "Not eligible for physical write: 0x118D/0x118F sign/scope conflict "
        "between V1.41/V1.43 and 2021 Gdzup/Gdzlo usage, ten-word FC16 grouping/"
        "order not physically confirmed on V120005/01.36, and the deployed "
        "gateway does not offer an extended command rule."),
    "passive_watchdog_fallback": (
        "Physical watchdog write is not implemented in the reviewed command "
        "path. Fallback action 1 conflicts (restore previous mode in V1.22/2021 "
        "vs hold last state in V1.41/V1.43), watchdog reset cadence is "
        "undocumented, and the reviewed scheduling policy requires stored "
        "timeout/action 0/0; no write scope/rule exists."),
    "remote_power_reactive_q": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles in "
        "Self-use via the atomic 0x1105/5 block; requires explicit per-device "
        "operator commissioning, authorised scope, Self-use prerequisite, fresh "
        "preflight/readback and exact restoration. ARI physical evidence is not "
        "inherited."),
    "remote_power_factor": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles in "
        "Self-use via 0x1105/5 with explicit per-device operator commissioning; "
        "Passive precedence and sign/model-limit relationships remain research-only."),
    "active_output_limit": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles in "
        "Self-use via 0x1105/5 with explicit per-device operator commissioning; "
        "V1.43 0..110% range difference is documentary only for the reviewed "
        "0..100% scope."),
    "active_input_limit": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles in "
        "Self-use via 0x1105/5 with explicit per-device operator commissioning; "
        "same explicit scope/preflight/readback/restoration requirements apply."),
    "remote_power_ramp_response": (
        "Not eligible for physical write: 0x110A units conflict (V1.22 percent "
        "rate vs V1.41/V1.43 1 Pn/min), grouping with 0x1105/0x110B and dynamic "
        "response interaction are unverified, current persisted 0x110A/0x110B "
        "readback is missing, and no write path is implemented."),
    "feed_in_limitation": (
        "Modes 0/1 are supported on V120005/01.36 and V112351/01.08 command "
        "profiles in Self-use with explicit per-device operator commissioning "
        "and explicit feed_in_limit opt-in (ARI physical evidence not inherited); "
        "modes 2/3 conflict across revisions (average vs total power) and "
        "negative/signed power is blocked, so only non-negative 100 W multiples "
        "and modes 0/1 are offered."),
    "remote_on_off": (
        "Supported on V120005/01.36 and V112351/01.08 command profiles in "
        "Self-use with explicit per-device operator commissioning and explicit "
        "remote_on_off opt-in (ARI physical evidence not inherited); operational "
        "stop/start only, never electrical isolation; requires fresh preflight, "
        "readback and exact 0/1 restoration."),
    "unbalanced_support": (
        "Not eligible for physical write: one supervised ARI FC16 1->0 write was "
        "rejected with Modbus exception 0x04 (request framing/address/width/value "
        "ruled out); device-side refusal cause and effective per-phase current "
        "behavior are unresolved; no blind retry or new procedure is authorised."),
    "pcc_power_bias": (
        "Not eligible for physical write: capability mask declares 0x1069 "
        "unsupported on both devices, write applicability is unverified, and the "
        "field is a PCC acquisition calibration that could falsify PCC "
        "measurements/export limits; read-only interpretation only."),
    "pcc_purchase_control": (
        "Not eligible for physical write: capability mask declares 0x106A/0x106B "
        "unsupported on both devices, raw 0x106B conflicts with the ARI LCD "
        "3.0 kW value, and effective purchase-limit/priority semantics are "
        "unresolved; read-only interpretation only."),
    "pcc_meter_control_source": (
        "Not eligible for physical write: V120005 0x1060 is a persisted boolean "
        "with no proven ARM consumer/source-selection effect, V112351 0x1060 is "
        "an unpopulated response placeholder (not 'disabled' or mode 0), and no "
        "selectable meter-source write procedure is proven."),
    "peak_shaving": (
        "Device-specific ARI classification-B persistent configuration and "
        "supervised Mode 4 command chain are implemented behind explicit "
        "per-device acceptance, session authorization, gateway rules and "
        "readback; uncommissioned devices remain {0,3}. Original [0,0,0,0] "
        "is not exactly restorable via V120005 and is preserved/retained under "
        "class B; 0x1134/0x1135 are mask-unsupported. Live deployment and "
        "physical transient/electrical verification remain pending."),
    "time_of_use": (
        "Not eligible for physical write: 0x1111 selector and 0x1113-0x112F "
        "rule-word encoding/push semantics are unverified, mode 1 is not offered, "
        "and no write path is implemented; read-only diagnostics values only."),
    "timed_charge_discharge": (
        "Not eligible for physical write: 0x1112 enable bitmask and "
        "0x1113-0x112F rule-word encoding/push semantics are unverified, mode 2 "
        "is not offered, and no write path is implemented."),
    "svg_reactive": (
        "Not eligible: Remote1 capability mask declares 0x110C unsupported on "
        "both local devices, the register is V1.22-only and absent from the 2021 "
        "map, and no write path is implemented."),
    "per_phase_active_reactive_setpoint": (
        "Unavailable: no verified manufacturer per-phase active/reactive setpoint "
        "register API exists; Unbalanced Support is documented per-phase current "
        "response, not a per-phase power setpoint."),
    "self_use_deadband": (
        "Unavailable: firmware behaviour documented in manual V13.2 with no "
        "documented Modbus register, readback or external configurability."),
}


def control_function_inventory(*, device=None,
                               capabilities: Mapping[str, Any] | None = None,
                               firmware_semantics: Mapping[str, Any] | None = None
                               ) -> dict[str, Any]:
    """Return a defensive copy of the inventory annotated for one device."""
    firmware = getattr(device, "firmware", None) if device is not None else None
    protocol = getattr(device, "protocol_version", None) if device is not None else None
    caveats = control_applicability_notes(
        firmware, protocol).get("notes", {}) if firmware else {}
    command_status = {}
    for item in (capabilities or {}).get("commands") or ():
        if isinstance(item, Mapping) and item.get("id"):
            command_status[item["id"]] = {
                "status": item.get("status"),
                "available": item.get("available"),
                "commissioned": item.get("commissioned"),
                "implemented": item.get("software_implemented"),
                "gateway_capability_available": item.get(
                    "gateway_capability_available"),
                "physical_command_verified": item.get(
                    "physical_command_verified"),
                "reasons": list(item.get("reasons") or ()),
            }
    entries = []
    for raw in CONTROL_FUNCTION_INVENTORY:
        item = {
            **{key: (list(value) if isinstance(value, list) else value)
               for key, value in raw.items()},
            "firmware_notes": [],
            "exact_outstanding_blocker": EXACT_OUTSTANDING_BLOCKERS.get(
                raw.get("id"), ""),
        }
        command_id = item.get("command_id")
        if command_id:
            item["device_capability"] = command_status.get(command_id)
            item["device_commissioned"] = bool(
                command_status.get(command_id, {}).get("commissioned"))
            if command_status.get(command_id, {}).get("available") is False:
                item["device_physical_execution_available"] = False
            elif command_status.get(command_id, {}).get("available") is True:
                item["device_physical_execution_available"] = True
            else:
                item["device_physical_execution_available"] = False
        else:
            item["device_commissioned"] = False
            item["device_physical_execution_available"] = False
        keys_for_notes = []
        if item["id"] in caveats:
            keys_for_notes.append(item["id"])
        for function_id in item.get("function_ids") or ():
            if function_id in caveats:
                keys_for_notes.append(function_id)
        if command_id and command_id in caveats:
            keys_for_notes.append(command_id)
        for key in dict.fromkeys(keys_for_notes):
            item["firmware_notes"].append({"id": key, "note": caveats[key]})
        entries.append(item)
    return {
        "contract": INVENTORY_CONTRACT,
        "research_only": True,
        "write_authority_granted": False,
        "device_id": getattr(device, "id", None) if device is not None else None,
        "firmware": firmware,
        "protocol_version": protocol,
        "entries": entries,
        "question_resolutions": {
            key: {**value, "decision": value["decision"]}
            for key, value in sorted(CONTROL_QUESTION_RESOLUTIONS.items())
        },
        "counts": {
            "total": len(entries),
            "software_implemented": sum(
                1 for item in entries if item["software_implemented"]),
            "physically_commissioned_somewhere": sum(
                1 for item in entries if item["commissioned_devices"]),
            "blocked_or_read_only": sum(
                1 for item in entries
                if item["physical_execution"] == "blocked"),
        },
        "note": (
            "Static audit across manufacturer documents, local readbacks, "
            "supervised commissioning evidence and static firmware findings. "
            "Physical execution still requires the existing explicit scope, "
            "authorization, gateway rule, fresh preflight, readback and "
            "restoration path."),
    }


__all__ = ["INVENTORY_CONTRACT", "CONTROL_FUNCTION_INVENTORY",
           "CONTROL_QUESTION_RESOLUTIONS", "EXACT_OUTSTANDING_BLOCKERS",
           "control_function_inventory"]
