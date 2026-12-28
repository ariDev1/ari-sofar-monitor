"""Verified static V120005 / V112351 firmware findings and interpretation.

The findings encoded here come from the read-only static firmware research in
``docs/research/ari-labor-internal-power-regulation-dc-bus.md`` (§9.9-§9.13).
They are interpretation and validity metadata only: they never grant write
authority and never change a stored measurement value or sign.  Where static
evidence is incomplete the result stays explicitly ``unproven`` or
``unresolved`` rather than being promoted to a setting or a control capability.
"""
from __future__ import annotations

import json
import math
from typing import Any, Mapping

CONTRACT = "firmware_semantics_v1"

V120005_0136 = ("V120005", "01.36")
V112351_0108 = ("V112351", "01.08")

# Framework-independent BMS reinterpretation facts shared by decoding,
# presentation, acquisition/System Log and safety gates.  These are metadata
# and operator presentation only: they never rewrite raw words, never grant
# autonomous charging/discharging permission and never clear an alarm blocker.
BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE = (
    "Battery low-temperature charging indication")
BMS_ALARM_REGISTER = 0x9016
BMS_LOW_TEMPERATURE_FLAG_MASK = 0x1000
BMS_LOW_TEMPERATURE_FLAG_WORD_INDEX = 0
BMS_LOW_TEMPERATURE_FLAG_BIT = 12
BMS_LOW_TEMPERATURE_FLAG_U32_BIT = 28
BMS_VERSION_REGISTER = 0x900B

# The raw BMS version code 0x900B and archive-version naming mapping are an
# inferred naming mapping, strongly corroborated by the completed firmware
# research, not an official protocol encoding table.  Thresholds are firmware
# defaults only; the actual runtime configuration has not been read.
_BMS_FIRMWARE_PROFILES = {
    "V010033": {
        "raw_version_code": 10033,
        "activation_threshold_c": 5.0,
        "release_threshold_c": 10.9,
        "activation_rule": "battery temperature <= 5.0 C",
        "release_rule": "battery temperature > 10.9 C",
    },
    "V010012": {
        "raw_version_code": 10012,
        "activation_threshold_c": 5.0,
        "release_threshold_c": 5.9,
        "activation_rule": "battery temperature <= 5.0 C",
        "release_rule": "battery temperature > 5.9 C",
    },
}
_BMS_FIRMWARE_BY_RAW_CODE = {
    item["raw_version_code"]: name
    for name, item in _BMS_FIRMWARE_PROFILES.items()
}

_PROFILE_BY_KEY = {
    V120005_0136: "hyd_g3_v120005_0136",
    V112351_0108: "hyd_g3_v112351_0108",
}

# Register-level interpretations.  Every entry carries its evidence class so an
# unpopulated hardware slot, a mask-unsupported setting, a conflict and a
# genuinely decoded setting cannot be confused.
_REGISTER_FACTS: dict[int, dict[str, dict[str, Any]]] = {
    0x06C5: {
        "both": {
            "parameter_ids": ("bus_balance_current",),
            "status": "copied_telemetry_word_physical_validity_unresolved",
            "evidence_class": "verified_static_plus_readback",
            "interpretation": (
                "Both builds copy this word from a DS type-1 telemetry frame "
                "offset (page0x3BC[0x2C] / frame 0x4C, scaled by 0x8A502); "
                "the source word was zero in every captured observation. A "
                "zero is not proof of active midpoint balancing."),
            "physical_validity": "unresolved",
        }
    },
    0x06CF: {
        "both": {
            "parameter_ids": ("bus_voltage_llc",),
            "status": "unpopulated_zero_field",
            "evidence_class": "verified_static",
            "interpretation": (
                "Response builder copies the field verbatim from the source "
                "structure, but the source field is never written in either "
                "build. Raw zero is an unpopulated placeholder, not a measured "
                "0.0 V LLC bus."),
            "physical_validity": "unpopulated_placeholder",
        }
    },
    0x06D0: {
        "both": {
            "parameter_ids": ("buck_boost_current",),
            "status": "unpopulated_zero_field",
            "evidence_class": "verified_static",
            "interpretation": (
                "Response builder copies the field verbatim, but the source "
                "field is never written in either build. Raw zero is an "
                "unpopulated placeholder, not a measured 0.0 A buck/boost "
                "current."),
            "physical_validity": "unpopulated_placeholder",
        }
    },
    0x1060: {
        "V120005": {
            "parameter_ids": ("pcc_measurement_source_mode",),
            "status": "implemented_persisted_boolean_pcc_meter_control",
            "evidence_class": "verified_static",
            "interpretation": (
                "V120005 stores a persisted boolean PCC Meter Control field at "
                "0x04001900+0x34 (default repair to raw 1; menu and Modbus "
                "write handler coerce nonzero values 1-4 to 1). Readback is "
                "only 0/1. No ARM consumer was found in meter communication or "
                "active-power feedback; a DM/DS consumer remains unproven."),
            "physical_validity": "valid_boolean_field",
            "valid_values": (0, 1),
        },
        "V112351": {
            "parameter_ids": ("pcc_measurement_source_mode",),
            "status": "unpopulated_response_placeholder",
            "evidence_class": "verified_static",
            "interpretation": (
                "V112351 clears the 0x1040 response buffer and never stores "
                "the 0x1060 word; it has no field, write handler or PCC Meter "
                "Control string. Raw zero is an unpopulated placeholder and "
                "must not be decoded as 'meter disabled' or mode 0."),
            "physical_validity": "unpopulated_placeholder",
            "valid_values": (0,),
        },
    },
    0x1069: {
        "both": {
            "parameter_ids": ("pcc_power_deviation",),
            "status": "calibration_readback_populated_mask_unsupported",
            "evidence_class": "verified_static_plus_readback",
            "interpretation": (
                "Both response builders populate 0x1069 from their parameter "
                "structure and other ARM fields consume the bias (V120 +0x2A). "
                "V1.22/manual document a +/-300 W PCC power calibration; the "
                "capability mask declares the address unsupported on both "
                "devices. Preserve raw readback; never use calibration to "
                "falsify measurements or bypass limits."),
            "physical_validity": "calibration_only_mask_unsupported",
        }
    },
    0x106A: {
        "both": {
            "parameter_ids": ("pcc_input_power_control",),
            "status": "readback_populated_mask_unsupported",
            "evidence_class": "verified_static_plus_readback",
            "interpretation": (
                "Both builders populate the purchase-enable byte from their "
                "parameter structure and other ARM fields consume it (V120 "
                "+0x2E). Raw zero was read on both devices, but the mask "
                "declares 0x106A unsupported; write applicability and priority "
                "against other limits remain unresolved."),
            "physical_validity": "mask_unsupported_conflict_unresolved",
        }
    },
    0x106B: {
        "both": {
            "parameter_ids": ("pcc_input_limit_power",),
            "status": "readback_populated_mask_unsupported_conflict",
            "evidence_class": "verified_static_plus_readback",
            "interpretation": (
                "Both builders populate the purchase-limit word from their "
                "parameter structure and ARM consumes it (V120 +0x30). Raw "
                "zero conflicts with the ARI LCD showing PCC Buy Power Control "
                "3.0 kW while control is disabled; mask declares unsupported. "
                "Effective value and write semantics are unresolved."),
            "physical_validity": "mask_unsupported_readback_conflict",
        }
    },
    0x1023: {
        "both": {
            "parameter_ids": ("feed_in_limitation_mode",),
            "status": "revision_conflicting_modes_2_3",
            "evidence_class": "manufacturer_documents_conflict",
            "interpretation": (
                "Mode 0 disabled and mode 1 default feed-in/anti-backflow are "
                "consistent across revisions. Mode 2 is average-power in the "
                "2021/V1.22 documents but total-power in V1.41/V1.43; mode 3 "
                "is phase-power/availability-dependent. Modes 2/3 are "
                "readback evidence only and are blocked from physical writes."),
            "physical_validity": "mode_0_1_common_only",
        }
    },
    0x1024: {
        "both": {
            "parameter_ids": ("feed_in_power_limit_w",),
            "status": "unsigned_vs_signed_scaling_revision_conflict",
            "evidence_class": "manufacturer_documents_conflict",
            "interpretation": (
                "U16 x100 W (2021/V1.22) and I16 x0.1 kW (V1.41/V1.43) are "
                "numerically identical for non-negative raw 0..32767. The "
                "reviewed write range is restricted to non-negative multiples "
                "of 100 W; negative/signed extension is blocked."),
            "physical_validity": "non_negative_range_only",
        }
    },
    0x118D: {
        "both": {
            "parameter_ids": ("passive_allowed_feed_in",),
            "status": "revision_conflicting_sign_scope",
            "evidence_class": "manufacturer_documents_conflict",
            "interpretation": (
                "V1.41/V1.43 label allowed feed-in power (signed I32 W); the "
                "2021 Gdzup/Gdzlo upper/lower-bound and community usage "
                "conflict on sign/role. Raw zero cannot resolve the convention. "
                "No physical write is offered while unresolved."),
            "physical_validity": "conflict_unresolved",
        }
    },
    0x118F: {
        "both": {
            "parameter_ids": ("passive_allowed_grid_import",),
            "status": "revision_conflicting_sign_scope",
            "evidence_class": "manufacturer_documents_conflict",
            "interpretation": (
                "V1.41/V1.43 label allowed grid import power (signed I32 W); "
                "the 2021 Gdzup/Gdzlo upper/lower-bound and community usage "
                "conflict on sign/role. Raw zero cannot resolve the convention. "
                "No physical write is offered while unresolved."),
            "physical_validity": "conflict_unresolved",
        }
    },
    0x1038: {
        "both": {
            "parameter_ids": ("unbalanced_support",),
            "status": "raw_enabled_effective_behavior_and_write_cause_unresolved",
            "evidence_class": "readback_plus_single_rejected_write",
            "interpretation": (
                "Raw [1] enabled on ARI and Labor (Parallel Control 0x1035=0). "
                "A supervised ARI FC16 1->0 write was rejected with Modbus "
                "exception 0x04; framing/address/width/value were ruled out. "
                "Per-phase current behavior and the device-side refusal cause "
                "remain unresolved; no retry is authorized."),
            "physical_validity": "effective_behavior_unproven_write_rejected_0x04",
        }
    },
    0x1184: {
        "both": {
            "parameter_ids": ("passive_timeout",),
            "status": "revision_conflicting_fallback_action_semantics",
            "evidence_class": "manufacturer_documents_conflict",
            "interpretation": (
                "Timeout 0 disables the Passive watchdog. Companion action 1 is "
                "restore-previous-mode in 2021/V1.22 but hold-last-state in "
                "V1.41/V1.43; reset cadence is undocumented. Stored 0/0 is "
                "inert and no watchdog write is offered."),
            "physical_validity": "timeout_disabled_raw_0_only",
        }
    },
    0x110C: {
        "both": {
            "parameter_ids": ("svg_fixed_reactive_power_setting",),
            "status": "mask_unsupported_absent_or_reserved",
            "evidence_class": "readback_plus_mask",
            "interpretation": (
                "V1.22 documents an SVG fixed reactive setting; the 2021 map "
                "lacks it and the Remote1 mask declares it unsupported on both "
                "local devices. No request or write is authorized."),
            "physical_validity": "unsupported_by_mask",
        }
    },
    0x900B: {
        "both": {
            "parameter_ids": ("bms_version",),
            "status": "raw_bms_version_code_with_inferred_profile_mapping",
            "evidence_class": "firmware_archive_corroborated_mapping",
            "interpretation": (
                "Raw 0x900B code 10033 maps to BMS V010033 and 10012 maps "
                "to V010012 per completed firmware archive evidence; the "
                "naming mapping is inferred, not an official encoding table. "
                "Other codes remain unresolved and raw words are preserved."),
            "physical_validity": "inferred_mapping_raw_preserved",
        }
    },
    0x9016: {
        "both": {
            "parameter_ids": ("bms_alarms",),
            "status": "firmware_specific_low_temperature_charging_indication",
            "evidence_class": "firmware_defaults_runtime_configuration_unverified",
            "interpretation": (
                "Word 0 bit 12 (mask 0x1000; combined U32 bit 28) is the "
                "Battery low-temperature charging indication. Firmware-default "
                "hysteresis: V010033 activation <= 5.0 C / release > 10.9 C; "
                "V010012 activation <= 5.0 C / release > 5.9 C. Defaults are "
                "not the actual runtime configuration; other alarm bits remain "
                "unresolved and the flag is not treated as harmless or as a "
                "control permission."),
            "physical_validity": (
                "firmware_interpreted_indication_not_control_permission"),
        }
    },
}

_MEASUREMENT_NOTES = {
    "inverter_active_power_total_w": (
        "V120005 and V112351 both report signed P1-derived inverter active "
        "power; the V112 absf32 sign loss applies to the separate internal P2 "
        "acquisition, not to the P1 inverter telemetry"),
    "l1_active_power_w": (
        "Inverter per-phase P1 telemetry; V112 absf32 applies to internal P2, "
        "not P1"),
    "l2_active_power_w": (
        "Inverter per-phase P1 telemetry; V112 absf32 applies to internal P2, "
        "not P1"),
    "l3_active_power_w": (
        "Inverter per-phase P1 telemetry; V112 absf32 applies to internal P2, "
        "not P1"),
    "pcc_active_power_total_w": (
        "DS type-1 frame fields map to PCC total 0x0488; upstream origin of "
        "the page0x45A source is not proven to be CHINT on either build; V112 "
        "absf32 affects internal P2, not a verified direct path to this word"),
    "pcc_l1_active_power_w": (
        "DS page0x45A source -> 0x0493; upstream boundary not proven CHINT; "
        "sign remains unvalidated"),
    "pcc_l2_active_power_w": (
        "DS page0x45A source -> 0x049E; upstream boundary not proven CHINT; "
        "sign remains unvalidated"),
    "pcc_l3_active_power_w": (
        "DS page0x45A source -> 0x04A9; upstream boundary not proven CHINT; "
        "sign remains unvalidated"),
    "pcc_reactive_power_total_var": (
        "SOFAR PCC reactive words are mask-declared unsupported and raw zero; "
        "zero is not a measured reactive quantity"),
    "pcc_l1_reactive_power_var": (
        "SOFAR PCC phase reactive words are mask-declared unsupported/raw zero"),
    "pcc_l2_reactive_power_var": (
        "SOFAR PCC phase reactive words are mask-declared unsupported/raw zero"),
    "pcc_l3_reactive_power_var": (
        "SOFAR PCC phase reactive words are mask-declared unsupported/raw zero"),
    "bus_balance_current": (
        "Copied from a DS telemetry word (raw zero in all observations); "
        "physical zero vs resolution/upstream limitation unresolved"),
    "bus_voltage_llc": "unpopulated zero field in both builds",
    "buck_boost_current": "unpopulated zero field in both builds",
    "bms_cell_average_temperature": (
        "Firmware-specific scaling verified statically from the ARM response "
        "builders: V120005 multiplies the BMS internal temperature by 10 "
        "(register scale x0.1 C), while V112351 copies it unscaled (x1 C). "
        "Raw 22-23 on V112351 therefore means 22-23 C, matching the inverter "
        "temperature; raw words are preserved."),
    "bms_total_current": (
        "Firmware-specific scaling verified statically: V120005 divides the "
        "signed BMS internal current by 10 (register scale x0.1 A), while "
        "V112351 copies it unscaled (x0.01 A). Current sign convention and "
        "measurement point remain unresolved; values are never inverted."),
    "bms_realtime_capacity": (
        "Firmware-specific capacity scaling verified statically: V120005 "
        "divides the BMS internal capacity by 10 (x1 register scale), while "
        "V112351 copies it unscaled (x0.1). The physical unit remains "
        "unresolved (0.1% vs 0.1Ah degenerate for the ~100Ah modules); the "
        "raw word is preserved and percent is never implied."),
}

_FIRMWARE_SPECIFIC_MEASUREMENT_NOTES = {
    "V120005": {
        "bus_balance_current": (
            "V120005 copies page0x3BC[0x2C] (frame offset 0x4C) via 0x8A502; "
            "raw zero physical validity unresolved"),
        "inverter_active_power_total_w": (
            "V120005 P2 phase products are signed; CAN-A repair terms enter "
            "the corrected grid-side power/control equations"),
        "bms_cell_average_temperature": (
            "V120005 ARM response builder multiplies BMS internal temperature "
            "by 10: register scale x0.1 C; raw words preserved."),
        "bms_total_current": (
            "V120005 ARM response builder divides signed BMS internal current "
            "by 10: register scale x0.1 A; sign/scope unresolved."),
        "bms_realtime_capacity": (
            "V120005 ARM response builder divides BMS internal capacity by 10: "
            "register scale x1; physical unit unresolved."),
    },
    "V112351": {
        "inverter_active_power_total_w": (
            "V112351 applies absf32 to each window-averaged internal P2 phase "
            "product before scaling; P1 inverter telemetry remains signed. "
            "No verified direct DM->DS battery/DC-bus command path exists"),
        "pcc_active_power_total_w": (
            "V112351 shares the DS page0x45A -> 0x0488 PCC telemetry source; "
            "its internal P2 absf32 difference is separate and its direct "
            "relationship to this telemetry word is unproven"),
        "bus_balance_current": (
            "V112351 copies the relocated DS telemetry word; raw zero physical "
            "validity unresolved"),
        "bms_cell_average_temperature": (
            "V112351 ARM response builder copies the BMS internal temperature "
            "without V120005's x10 scaling step: register scale x1 C. Raw words preserved."),
        "bms_total_current": (
            "V112351 ARM response builder copies signed BMS internal current "
            "without V120005's /10 scaling step: register scale x0.01 A; sign/scope unresolved."),
        "bms_realtime_capacity": (
            "V112351 ARM response builder copies BMS internal capacity without "
            "V120005's /10 step: register scale x0.1, physical unit unresolved."),
    },
}

_CONTROL_CAVEATS = {
    "pcc_measurement_source_mode": (
        "V120005 raw 0/1 is a persisted boolean PCC Meter Control field with "
        "no ARM consumer found; V112351 raw 0 is an unpopulated placeholder, "
        "not a configured source mode. Neither is a validated meter-disable "
        "switch or a proven regulation selector."),
    "pcc_power_bias": (
        "0x1069 is a calibration field populated by both builds but declared "
        "unsupported by the capability mask; writing it could falsify PCC "
        "measurement/limits, so physical execution is blocked."),
    "pcc_purchase_control": (
        "0x106A/0x106B are populated/consumed internally but mask-unsupported; "
        "0x106B raw zero conflicts with the ARI LCD 3.0 kW value, so no "
        "physical write is offered."),
    "feed_in_limit": (
        "Only modes 0/1 are common across revisions; modes 2/3 conflict "
        "between documents; non-negative 100 W raw range is the only reviewed "
        "unsigned/signed-compatible write range."),
    "extended_passive_schedule": (
        "0x118D/0x118F sign/scope and ten-word FC16 grouping remain unresolved; "
        "the ten-word path stays blocked/withheld."),
    "unbalanced_support": (
        "Raw 1 on both builds; one ARI write was rejected exception 0x04; "
        "cause and effective per-phase behavior remain unresolved."),
    "remote_power_block": (
        "V112 absf32 affects internal P2/grid-side limit paths and V120 CAN-A "
        "terms differ; no verified static path links either finding to direct "
        "battery/DC-bus commands. Five-word V120005 Self-use behavior is "
        "physically command-verified for register readback/restoration."),
    "operating_mode": (
        "V120/V112 share the documented 0x1110 mode values; Self-use and "
        "Passive command readback is verified on ARI, and device-specific "
        "supervised Mode 4 support is implemented for the explicitly "
        "configured/authorized reviewed identities ARI V120005/01.36 and "
        "Labor V112351/01.08; uncommissioned devices remain {0,3}."),
    "passive_schedule": (
        "Six-word 0x1187/6 Gdes/Blo/Bup is physically command-verified on ARI; "
        "V120/V112 dynamic tracking and interaction with Unbalanced Support "
        "remain unobservable from static evidence."),
    "remote_on_off": (
        "0x1104 read-verified on both; ARI V120005 Self-use operational "
        "stop/start and exact restore are physically verified; never electrical "
        "isolation."),
    "peak_shaving_thresholds": (
        "V120005/V112351 ARM implement exact 0x1130/4 handler and mode-4 "
        "runtime builder. Immediate P5=+threshold1 with fixed +/-10/15/20 kW "
        "limits conflicts with runtime P5=-threshold1 and model-scaled Pmax. "
        "Thresholds persist in NVM; observed [0,0,0,0] is not restorable via "
        "V120005 (<100 W rejected). 0x1134/0x1135 mask-unsupported. Direction "
        "is statically reconciled (0x1130 import/purchase, 0x1132 export/sell); "
        "reviewed ARI V120005/01.36 or Labor V112351/01.08 identities separate "
        "Mode 4 selection/restoration (commissioned operating_mode, gateway "
        "0x1110 [0,3,4], explicit mode opt-in) from persistent threshold "
        "modification (classification-B acceptance, commissioned "
        "peak_shaving_thresholds, gateway 0x1130/4 and explicit threshold "
        "scope)."),
}


def firmware_key(firmware: Any, protocol_version: Any) -> tuple[str, str]:
    fw = str(firmware or "").strip()
    proto = str(protocol_version or "").strip()
    if fw == "V120005" and not proto:
        proto = "01.36"
    return (fw, proto)


def firmware_profile_id(firmware: Any, protocol_version: Any) -> str:
    return _PROFILE_BY_KEY.get(firmware_key(firmware, protocol_version),
                               "generic_unverified")


def _coerce_raw_version_code(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
        return None
    if isinstance(value, Mapping):
        for key in ("raw_version_code", "value", "raw_u16", "code"):
            if key in value:
                candidate = _coerce_raw_version_code(value.get(key))
                if candidate is not None:
                    return candidate
        return None
    if isinstance(value, (list, tuple)) and len(value) == 1:
        return _coerce_raw_version_code(value[0])
    return None


def bms_firmware_profile(bms_version_raw: Any = None) -> dict[str, Any]:
    """Return the inferred BMS firmware profile for raw 0x900B evidence.

    Only the reviewed raw codes 10033 -> V010033 and 10012 -> V010012 are
    mapped.  Every other value, and missing evidence, remains explicitly
    unresolved.  The returned thresholds are firmware defaults, never a claim
    about the actual runtime BMS configuration.
    """
    raw_code = _coerce_raw_version_code(bms_version_raw)
    firmware = None
    if raw_code is not None:
        firmware = _BMS_FIRMWARE_BY_RAW_CODE.get(raw_code)
    if firmware is None and isinstance(bms_version_raw, str):
        candidate = bms_version_raw.strip().upper()
        if candidate in _BMS_FIRMWARE_PROFILES:
            firmware = candidate
            raw_code = _BMS_FIRMWARE_PROFILES[candidate]["raw_version_code"]
    profile = _BMS_FIRMWARE_PROFILES.get(firmware)
    thresholds = None
    if profile is not None:
        thresholds = {
            "basis": "firmware_derived_default_not_runtime_configuration",
            "runtime_configuration_verified": False,
            "activation_threshold_c": profile["activation_threshold_c"],
            "release_threshold_c": profile["release_threshold_c"],
            "activation_rule": profile["activation_rule"],
            "release_rule": profile["release_rule"],
            "note": (
                "Firmware-default low-temperature charging indication "
                "hysteresis; actual runtime BMS configuration/thresholds "
                "have not been read and are not claimed."),
        }
    return {
        "contract": CONTRACT,
        "source_register": f"0x{BMS_VERSION_REGISTER:04X}",
        "register_address": BMS_VERSION_REGISTER,
        "raw_version_code": raw_code,
        "firmware": firmware,
        "mapping_status": (
            "inferred_from_raw_code_and_firmware_archive"
            if firmware else "unresolved_no_reviewed_bms_profile"),
        "mapping_note": (
            "Raw 0x900B code to archive-version naming is an inferred mapping "
            "corroborated by firmware archive evidence, not an official "
            "protocol encoding table; raw code remains preserved."),
        "known_profile": bool(firmware),
        "thresholds": thresholds,
        "flag": {
            "register_address": BMS_ALARM_REGISTER,
            "register_hex": f"0x{BMS_ALARM_REGISTER:04X}",
            "word_index": BMS_LOW_TEMPERATURE_FLAG_WORD_INDEX,
            "word_mask": BMS_LOW_TEMPERATURE_FLAG_MASK,
            "mask": BMS_LOW_TEMPERATURE_FLAG_MASK,
            "physical_bit": BMS_LOW_TEMPERATURE_FLAG_BIT,
            "bit": BMS_LOW_TEMPERATURE_FLAG_BIT,
            "u32_bit": BMS_LOW_TEMPERATURE_FLAG_U32_BIT,
            "meaning": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
            "operator_message": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
        },
    }


def _alarm_words_and_u32(alarm_words: Any, alarm_u32: Any,
                         raw_words: Any) -> tuple[list[int] | None, int | None]:
    words = raw_words if raw_words is not None else alarm_words
    if isinstance(words, Mapping):
        for key in ("raw_words", "alarm_words", "words"):
            if key in words:
                words = words.get(key)
                break
        else:
            if "raw_u32" in words or "alarms_raw" in words or "value" in words:
                candidate = words.get("raw_u32", words.get(
                    "alarms_raw", words.get("value")))
                if alarm_u32 is None:
                    alarm_u32 = candidate
                words = None
    normalized: list[int] | None = None
    combined = None
    if isinstance(words, (list, tuple)) and words:
        values: list[int] = []
        for word in words:
            if isinstance(word, bool) or not isinstance(word, int) or \
                    not 0 <= word <= 0xFFFF:
                values = []
                break
            values.append(word)
        if values:
            normalized = values
            combined = 0
            for word in values:
                combined = (combined << 16) | word
    elif isinstance(words, int) and not isinstance(words, bool):
        combined = words & 0xFFFFFFFF
    elif isinstance(words, str):
        text = words.strip().lower()
        try:
            combined = int(text, 0) & 0xFFFFFFFF
        except ValueError:
            combined = None
    if alarm_u32 is not None and not isinstance(alarm_u32, bool):
        if isinstance(alarm_u32, int):
            combined = alarm_u32 & 0xFFFFFFFF
        elif isinstance(alarm_u32, str):
            try:
                combined = int(alarm_u32.strip(), 0) & 0xFFFFFFFF
            except ValueError:
                pass
    return normalized, combined


def interpret_bms_low_temperature_indication(
    alarm_words: Any = None,
    *,
    alarm_u32: Any = None,
    raw_words: Any = None,
    bms_version_raw: Any = None,
    battery_temperature_c: Any = None,
) -> dict[str, Any]:
    """Interpret 0x9016 bit 12 / combined U32 bit 28 as the BMS low-temp flag.

    Accepted input is raw 16-bit words ``[word0, word1]`` (high word first),
    a combined U32 value, or a mapping carrying one of those representations.
    Raw words/values are preserved exactly.  The bit's operator meaning is
    firmware-specific; hysteresis thresholds are firmware defaults and are
    explicitly separated from unverified runtime configuration.  This helper
    never classifies the flag as harmless and never grants control permission.
    """
    words, combined = _alarm_words_and_u32(alarm_words, alarm_u32, raw_words)
    if words is not None and len(words) > 0:
        flag_set: bool | None = bool(
            words[BMS_LOW_TEMPERATURE_FLAG_WORD_INDEX] &
            BMS_LOW_TEMPERATURE_FLAG_MASK)
    elif combined is not None:
        flag_set = bool(combined & (1 << BMS_LOW_TEMPERATURE_FLAG_U32_BIT))
    else:
        flag_set = None
    firmware = bms_firmware_profile(bms_version_raw)
    thresholds = firmware.get("thresholds")
    temperature = None
    if isinstance(battery_temperature_c, (int, float)) and not isinstance(
            battery_temperature_c, bool):
        if math.isfinite(float(battery_temperature_c)):
            temperature = float(battery_temperature_c)
    temperature_assessment = None
    if temperature is not None and thresholds is not None:
        if temperature <= thresholds["activation_threshold_c"]:
            region = "default_activation_region"
        elif temperature > thresholds["release_threshold_c"]:
            region = "default_release_region"
        else:
            region = "default_hysteresis_band_state_dependent"
        temperature_assessment = {
            "battery_temperature_c": temperature,
            "region": region,
            "firmware_default_only": True,
            "runtime_configuration_verified": False,
            "note": (
                "Comparison against firmware-default thresholds is "
                "informational only; it does not assert the actual runtime "
                "threshold configuration or charging permission."),
        }
    status = ("asserted" if flag_set is True else
              "clear" if flag_set is False else "unavailable")
    active_message = (
        BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE if flag_set is True else None)
    return {
        "contract": CONTRACT,
        "kind": "bms_low_temperature_charging_indication",
        "register_address": BMS_ALARM_REGISTER,
        "register_hex": f"0x{BMS_ALARM_REGISTER:04X}",
        "raw_words": list(words) if words is not None else None,
        "raw_u32": combined,
        "mask": BMS_LOW_TEMPERATURE_FLAG_MASK,
        "word_mask": BMS_LOW_TEMPERATURE_FLAG_MASK,
        "word_index": BMS_LOW_TEMPERATURE_FLAG_WORD_INDEX,
        "bit": BMS_LOW_TEMPERATURE_FLAG_BIT,
        "physical_bit": BMS_LOW_TEMPERATURE_FLAG_BIT,
        "u32_bit": BMS_LOW_TEMPERATURE_FLAG_U32_BIT,
        "flag_set": flag_set,
        "status": status,
        "meaning": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
        "operator_message": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
        "active_operator_message": active_message,
        "display_message": active_message,
        "bms_version_raw": firmware.get("raw_version_code"),
        "firmware": firmware,
        "thresholds": thresholds,
        "threshold_basis": (
            "firmware_derived_default_not_runtime_configuration"
            if thresholds else "unresolved_no_bms_firmware_profile"),
        "runtime_configuration_verified": False,
        "battery_temperature_c": temperature,
        "temperature_assessment": temperature_assessment,
        "raw_evidence_preserved": True,
        "safety": {
            "harmless": False,
            "confirmed_fault": False,
            "unconditional_charge_prohibition_proven": False,
            "autonomous_charge_permission": (
                "unverified_fail_closed"),
            "autonomous_execution_blocker_preserved": True,
            "control_permission_granted": False,
            "note": (
                "Indication only: not proven harmless, not a confirmed fault, "
                "not an unconditional charge prohibition and not a control "
                "permission; existing fail-closed safety blockers remain."),
        },
    }


# Descriptive aliases for callers that prefer explicit names.
def bms_version_interpretation(bms_version_raw: Any = None) -> dict[str, Any]:
    return bms_firmware_profile(bms_version_raw)


def interpret_bms_temperature_flag(
    alarm_words: Any = None,
    *,
    bms_version_raw: Any = None,
    battery_temperature_c: Any = None,
    alarm_u32: Any = None,
    raw_words: Any = None,
) -> dict[str, Any]:
    return interpret_bms_low_temperature_indication(
        alarm_words, alarm_u32=alarm_u32, raw_words=raw_words,
        bms_version_raw=bms_version_raw,
        battery_temperature_c=battery_temperature_c)


def _profile_applicable(firmware: str, key: str) -> bool:
    return key == "both" or key == firmware


def interpret_register(firmware: Any, protocol_version: Any,
                       register_address: int,
                       raw_words: Any = None) -> dict[str, Any]:
    """Return firmware-aware interpretation metadata for one register read.

    This is metadata only.  It never rewrites raw words, never changes a
    decoded value and never marks mask-unsupported registers as writable.
    """
    fw, proto = firmware_key(firmware, protocol_version)
    facts = _REGISTER_FACTS.get(int(register_address))
    base = {
        "contract": CONTRACT,
        "register_address": int(register_address),
        "register_hex": f"0x{int(register_address):04X}",
        "firmware": fw or None,
        "protocol_version": proto or None,
        "profile_id": firmware_profile_id(fw, proto),
        "raw_words": list(raw_words) if isinstance(raw_words, (list, tuple))
        else (raw_words if raw_words is not None else None),
        "write_authority_granted": False,
    }
    if (not fw or
            firmware_profile_id(fw, proto) == "generic_unverified"):
        base.update({
            "status": "unresolved_no_firmware_profile",
            "evidence_class": "unresolved",
            "parameter_ids": [],
            "interpretation": (
                "No reviewed static finding covers this firmware profile; "
                "preserve raw evidence and do not infer a setting."),
            "physical_validity": "unresolved",
        })
        return base
    if facts is None:
        base.update({
            "status": "no_firmware_specific_finding",
            "evidence_class": "not_applicable",
            "parameter_ids": [],
            "interpretation": (
                "No reviewed static finding covers this register; preserve "
                "raw evidence and do not infer a setting."),
            "physical_validity": "unresolved",
        })
        return base
    selected = None
    for key in ("both", fw):
        if key in facts and _profile_applicable(fw, key):
            selected = facts[key]
            break
    if selected is None:
        # A firmware-specific entry may exist for the other build only.
        base.update({
            "status": "no_finding_for_this_firmware",
            "evidence_class": "unresolved",
            "parameter_ids": [],
            "interpretation": (
                "A finding exists for another firmware but not for this "
                "profile; do not inherit it."),
            "physical_validity": "unresolved",
        })
        return base
    result = {**base, **selected}
    result["parameter_ids"] = list(selected.get("parameter_ids") or ())
    if "valid_values" in result:
        result["valid_values"] = list(result["valid_values"])
    # Raw-value annotations that are safe outside the hardware/device layer.
    words = base["raw_words"]
    if fw == "V112351" and int(register_address) == 0x1060:
        result["raw_value_note"] = (
            "Raw zero is the cleared response placeholder word, not a configured "
            "mode; this build never stores the field.")
    if fw == "V120005" and int(register_address) == 0x1060 and words:
        try:
            raw = int(words[0])
        except (TypeError, ValueError, IndexError):
            raw = None
        if raw is not None and raw not in (0, 1):
            result["raw_value_note"] = (
                "Documented enum values >1 are coerced to boolean 1 by the "
                "write handler; readback is only 0/1.")
    if int(register_address) == BMS_VERSION_REGISTER:
        result["bms_firmware_profile"] = bms_firmware_profile(
            words[0] if isinstance(words, (list, tuple)) and words else words)
    if int(register_address) == BMS_ALARM_REGISTER:
        result["low_temperature_charging"] = \
            interpret_bms_low_temperature_indication(words)
    return result


def measurement_validity_notes(firmware: Any, protocol_version: Any,
                               measurement_name: str | None = None
                               ) -> dict[str, Any]:
    fw, proto = firmware_key(firmware, protocol_version)
    notes: dict[str, str] = {}
    relevant = [measurement_name] if measurement_name else sorted(
        set(_MEASUREMENT_NOTES) | set(_FIRMWARE_SPECIFIC_MEASUREMENT_NOTES.get(fw, {})))
    for name in relevant:
        value = _FIRMWARE_SPECIFIC_MEASUREMENT_NOTES.get(fw, {}).get(name) \
            or _MEASUREMENT_NOTES.get(name)
        if value:
            notes[name] = value
    return {
        "contract": CONTRACT,
        "firmware": fw or None,
        "protocol_version": proto or None,
        "profile_id": firmware_profile_id(fw, proto),
        "notes": notes,
        "unproven_scope": [
            "exact board sensor/net identity of internal P2 acquisition",
            "runtime mode byte and internal P2/PWM states for historical windows",
            "direct causal link between static firmware differences and observed "
            "charging/energy-balance residuals",
        ],
    }


def control_applicability_notes(firmware: Any, protocol_version: Any,
                                command_or_function: str | None = None
                                ) -> dict[str, Any]:
    fw, proto = firmware_key(firmware, protocol_version)
    if command_or_function:
        return {
            "contract": CONTRACT,
            "firmware": fw or None,
            "protocol_version": proto or None,
            "id": command_or_function,
            "note": _CONTROL_CAVEATS.get(command_or_function),
            "write_authority_granted": False,
        }
    return {
        "contract": CONTRACT,
        "firmware": fw or None,
        "protocol_version": proto or None,
        "profile_id": firmware_profile_id(fw, proto),
        "notes": {key: value for key, value in sorted(_CONTROL_CAVEATS.items())},
        "write_authority_granted": False,
    }


_FIRMWARE_SUMMARY_CACHE: dict[tuple[str | None, str | None], dict[str, Any]] = {}
_FIRMWARE_SUMMARY_CACHE_LIMIT = 16


def _firmware_semantics_summary_uncached(
        fw: str | None, proto: str | None) -> dict[str, Any]:
    measurements = measurement_validity_notes(fw, proto)
    controls = control_applicability_notes(fw, proto)
    register_interpretations = {}
    for address in sorted(_REGISTER_FACTS):
        register_interpretations[f"0x{address:04X}"] = interpret_register(
            fw, proto, address)
    return {
        "contract": CONTRACT,
        "profile_id": firmware_profile_id(fw, proto),
        "firmware": fw or None,
        "protocol_version": proto or None,
        "known_profile": firmware_key(fw, proto) in _PROFILE_BY_KEY,
        "register_interpretations": register_interpretations,
        "measurement_validity": measurements,
        "control_applicability": controls,
        "write_authority_granted": False,
        "source": (
            "Static read-only V120005/V112351 firmware findings summarized in "
            "docs/research/ari-labor-internal-power-regulation-dc-bus.md "
            "§9.9-§9.13; static findings do not prove runtime causality."),
    }


def firmware_semantics_summary(device) -> dict[str, Any]:
    firmware = getattr(device, "firmware", None)
    protocol = getattr(device, "protocol_version", None)
    fw, proto = firmware_key(firmware, protocol)
    key = (fw, proto)
    cached = _FIRMWARE_SUMMARY_CACHE.get(key)
    if cached is not None:
        return json.loads(json.dumps(cached))
    result = _firmware_semantics_summary_uncached(fw, proto)
    if len(_FIRMWARE_SUMMARY_CACHE) >= _FIRMWARE_SUMMARY_CACHE_LIMIT:
        _FIRMWARE_SUMMARY_CACHE.pop(next(iter(_FIRMWARE_SUMMARY_CACHE)))
    _FIRMWARE_SUMMARY_CACHE[key] = json.loads(json.dumps(result))
    return result


def attach_firmware_semantics(frame, device) -> Any:
    """Attach firmware validity metadata/provenance; values are never changed."""
    firmware = getattr(device, "firmware", None) or frame.metadata.get(
        "device_firmware")
    protocol = getattr(device, "protocol_version", None)
    fw, proto = firmware_key(firmware, protocol)
    if not fw:
        return frame
    notes = measurement_validity_notes(fw, proto)
    relevant = {}
    for name, measurement in frame.measurements.items():
        note = notes.get("notes", {}).get(name)
        if not note:
            continue
        relevant[name] = note
        if isinstance(measurement.provenance, dict):
            measurement.provenance["firmware_semantics"] = {
                "contract": CONTRACT,
                "profile_id": notes["profile_id"],
                "note": note,
                "value_changed": False,
            }
    summary = {
        "contract": CONTRACT,
        "profile_id": notes["profile_id"],
        "firmware": fw,
        "protocol_version": proto,
        "measurement_notes": relevant,
        "unproven_scope": notes["unproven_scope"],
        "value_changed": False,
    }
    frame.metadata["firmware_semantics"] = summary
    capabilities = frame.capabilities if isinstance(frame.capabilities, dict) else {}
    capabilities["firmware_semantics"] = summary
    return frame


def feed_in_mode_interpretation(raw_mode: int, *,
                                 firmware: Any = None,
                                 protocol_version: Any = None) -> dict[str, Any]:
    """Return conservative interpretation evidence for a 0x1023 mode word."""
    try:
        mode = int(raw_mode)
    except (TypeError, ValueError):
        return {"raw_mode": raw_mode, "status": "invalid_mode_word",
                "semantics": "unresolved", "write_allowed": False}
    if mode == 0:
        return {
            "raw_mode": 0, "status": "common_across_revisions",
            "semantics": "disabled", "write_allowed": True,
        }
    if mode == 1:
        return {
            "raw_mode": 1, "status": "common_across_revisions",
            "semantics": "default_feed_in_or_anti_backflow",
            "write_allowed": True,
        }
    if mode == 2:
        return {
            "raw_mode": 2, "status": "revision_conflict",
            "semantics": (
                "2021/V1.22: average-power anti-backflow; V1.41/V1.43: "
                "total-power mode; manual app-label mapping unproven"),
            "write_allowed": False,
        }
    if mode == 3:
        return {
            "raw_mode": 3, "status": "revision_conflict_and_availability",
            "semantics": (
                "V1.22/V1.41/V1.43: phase-power mode; availability depends on "
                "firmware/hardware and manual label mapping is unproven"),
            "write_allowed": False,
        }
    return {
        "raw_mode": mode, "status": "unknown_mode_word",
        "semantics": "unresolved", "write_allowed": False,
    }


__all__ = [
    "CONTRACT", "firmware_key", "firmware_profile_id", "interpret_register",
    "measurement_validity_notes", "control_applicability_notes",
    "firmware_semantics_summary", "attach_firmware_semantics",
    "feed_in_mode_interpretation", "BMS_ALARM_REGISTER",
    "BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE", "BMS_LOW_TEMPERATURE_FLAG_MASK",
    "BMS_LOW_TEMPERATURE_FLAG_BIT", "BMS_LOW_TEMPERATURE_FLAG_U32_BIT",
    "bms_firmware_profile", "bms_version_interpretation",
    "interpret_bms_low_temperature_indication",
    "interpret_bms_temperature_flag",
]
