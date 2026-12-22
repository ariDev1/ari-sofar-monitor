"""Restricted Passive Mode command planning and encoding validation.

No method here transmits anything.  Every write plan is prepared-only and
non-executable in Phase 4; only the read-only configuration-read plan is marked
executable (for a future authorized read-only session, not by this package).
"""
from __future__ import annotations

import uuid
from typing import Any, Mapping

from ari_sofar.ems.models import I32_MAX, I32_MIN
from ari_sofar.ems.simulator import decode_i32, decode_passive_setpoints, encode_i32, encode_passive_setpoints
from ari_sofar.control.models import CommandPlan, CommandType
from ari_sofar.control.registers import (PASSIVE_CONTROL_REGISTERS, PROPOSED_WRITE_FUNCTION_CODE,
                        READ_CONTROL_REGISTERS, validate_reviewed_write_target)


def _command_type(value) -> CommandType:
    if isinstance(value, CommandType):
        return value
    try:
        return CommandType(str(value))
    except ValueError as exc:
        raise ValueError(f"Unsupported restricted command type: {value!r}") from exc


def _int_value(value: Any, name: str, *, minimum: int | None = None,
               maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an exact integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return value


def _base_kwargs(command_type: CommandType, *, device_id: str,
                 firmware: str | None, transport: str | None,
                 required_capability_evidence: Mapping[str, Any] | None,
                 preconditions: list[str] | None,
                 authorization: Mapping[str, Any] | None,
                 expected_transition: Mapping[str, Any] | None,
                 timeout_policy: Mapping[str, Any] | None,
                 restoration_action: Mapping[str, Any] | None
                 ) -> dict[str, Any]:
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": command_type.value,
        "device_id": device_id,
        "firmware": firmware,
        "transport": transport,
        "prepared_only": True,
        "physical_transmission": False,
        "required_capability_evidence": dict(required_capability_evidence or {
            "remote1_mask": {"address": 0x1100, "required": True},
            "remote3_mask": {"address": 0x1180, "required": True},
        }),
        "operational_preconditions": list(preconditions or [
            "evaluate_control_readiness_ready",
            "explicit_operator_authorization_valid",
            "exclusive_control_ownership_acquired",
            "verified_fresh_bms_limits_and_permissions",
            "confirmed_fault_free_full_coverage",
            "independent_measurement_sign_validation_complete",
            "watchdog_and_restoration_verified",
        ]),
        "required_authorization": dict(authorization or {
            "scope": "single_experiment_write",
            "explicit_operator_authorization_required": True,
            "physical_write_authorized": False,
            "phase4_physical_transmission": "forbidden",
        }),
        "expected_state_transition": dict(expected_transition or {}),
        "timeout_policy": dict(timeout_policy or {
            "command_timeout_s": 5.0,
            "outcome_unknown_on_timeout": True,
            "blind_retry": False,
            "on_timeout": "stop_and_require_operator_review",
        }),
        "restoration_action": dict(restoration_action or {
            "action": "restore_captured_original_configuration",
            "requires_verified_restoration_plan": True,
            "software_rollback_not_electrical_shutdown": True,
        }),
        "audit_metadata": {
            "phase": "phase4_preparation_only",
            "physical_transmission": False,
            "record_kind": "simulated_control_command_plan",
            "do_not_log_credentials": True,
        },
    }


def _write_plan(command_type: CommandType, register: Mapping[str, Any],
                *, address: int, width: int, proposed_value: Any,
                raw_words: list[int], unit: str, expected_readback: Any,
                write_group: Mapping[str, Any], extra_disallowed: list[str] | None,
                extra: Mapping[str, Any] | None = None, **kwargs) -> CommandPlan:
    validation = validate_reviewed_write_target(
        address, width, PROPOSED_WRITE_FUNCTION_CODE)
    reasons = list(validation["reasons"])
    if extra_disallowed:
        reasons.extend(extra_disallowed)
    if kwargs.get("firmware") is None:
        reasons.append("firmware_identity_not_verified")
    if kwargs.get("transport") is None:
        reasons.append("transport_identity_not_verified")
    base = _base_kwargs(command_type, **kwargs)
    return CommandPlan(
        function_code=PROPOSED_WRITE_FUNCTION_CODE,
        register_address=address,
        register_width=width,
        proposed_value=proposed_value,
        raw_encoded_words=list(raw_words),
        engineering_unit=unit,
        expected_readback=expected_readback,
        executable=False,
        read_only=False,
        write_group=dict(write_group),
        disallowed_reasons=list(dict.fromkeys(reasons)),
        **base,
        **dict(extra or {}),
    )


def prepare_command_plan(command_type, *, device_id: str,
                         firmware: str | None = None,
                         transport: str | None = None,
                         value: Any = None,
                         gdes_w: Any = None, blo_w: Any = None, bup_w: Any = None,
                         timeout_s: Any = None, timeout_action: Any = None,
                         mode: Any = None,
                         peak_shaving_threshold_1_w: Any = None,
                         peak_shaving_threshold_2_w: Any = None,
                         allow_unverified_peak_shaving: bool = False,
                         original_configuration: Mapping[str, Any] | None = None,
                         current_configuration: Mapping[str, Any] | None = None,
                         required_capability_evidence: Mapping[str, Any] | None = None,
                         preconditions: list[str] | None = None,
                         authorization: Mapping[str, Any] | None = None,
                         expected_transition: Mapping[str, Any] | None = None,
                         timeout_policy: Mapping[str, Any] | None = None,
                         restoration_action: Mapping[str, Any] | None = None
                         ) -> CommandPlan:
    """Construct and validate one restricted command plan (never transmit)."""
    ctype = _command_type(command_type)
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("device_id is required")
    common = dict(
        device_id=device_id, firmware=firmware, transport=transport,
        required_capability_evidence=required_capability_evidence,
        preconditions=preconditions, authorization=authorization,
        expected_transition=expected_transition, timeout_policy=timeout_policy,
        restoration_action=restoration_action)

    if ctype == CommandType.READ_CURRENT_CONTROL_CONFIGURATION:
        targets = []
        for address, register in sorted({**READ_CONTROL_REGISTERS,
                                         **{item.address: item for item in PASSIVE_CONTROL_REGISTERS.values()}}.items()):
            targets.append({
                "parameter_id": register.parameter_id,
                "address": address, "address_hex": f"0x{address:04X}",
                "width": register.width, "function_code": 3,
                "data_type": register.data_type, "unit": register.unit,
                "scale": register.scale,
            })
        base = _base_kwargs(ctype, **common)
        base["audit_metadata"] = {
            **base["audit_metadata"],
            "record_kind": "read_only_control_configuration_plan",
        }
        return CommandPlan(
            function_code=3, register_address=0x1110, register_width=1,
            proposed_value=None, raw_encoded_words=[], engineering_unit="mixed",
            expected_readback={"read_registers": targets},
            executable=True, read_only=True,
            write_group={"read_only": True, "registers": targets},
            disallowed_reasons=["physical_read_not_executed_in_phase4"],
            **base)

    if ctype == CommandType.PREPARE_GDES:
        value = _int_value(gdes_w if gdes_w is not None else value, "gdes_w",
                           minimum=I32_MIN, maximum=I32_MAX)
        words = encode_i32(value)
        return _write_plan(
            ctype, PASSIVE_CONTROL_REGISTERS["passive_manual_gdes"],
            address=0x1187, width=2, proposed_value={"gdes_w": value},
            raw_words=words, unit="W",
            expected_readback={"gdes_w": value, "raw_words": list(words)},
            write_group={
                "documented_grouping": "0x1187 length 6 (or special 0x1189 length 4)",
                "individual_i32_word_write_permitted": False,
                "requires_atomic_group_write": True,
                "sign_convention": "positive=grid import; negative=grid export",
            },
            extra_disallowed=["individual_gdes_i32_write_outside_reviewed_group_ambiguous"],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})

    if ctype in (CommandType.PREPARE_BLO, CommandType.PREPARE_BUP):
        is_blo = ctype == CommandType.PREPARE_BLO
        parameter = "passive_battery_min" if is_blo else "passive_battery_max"
        register = PASSIVE_CONTROL_REGISTERS[parameter]
        raw_value = blo_w if is_blo else bup_w
        if raw_value is None:
            raw_value = value
        value = _int_value(raw_value, "blo_w" if is_blo else "bup_w",
                           minimum=I32_MIN, maximum=I32_MAX)
        words = encode_i32(value)
        return _write_plan(
            ctype, register, address=register.address, width=2,
            proposed_value={"blo_w" if is_blo else "bup_w": value},
            raw_words=words, unit="W",
            expected_readback={
                ("blo_w" if is_blo else "bup_w"): value,
                "raw_words": list(words)},
            write_group={
                "documented_grouping": "0x1187 length 6 (or special 0x1189 length 4)",
                "individual_i32_word_write_permitted": False,
                "requires_atomic_group_write": True,
                "sign_convention": "positive=battery charging; negative=discharging",
            },
            extra_disallowed=[
                "individual_battery_bound_write_outside_reviewed_group_ambiguous",
                "bound_pair_blo_le_bup_interaction_unverified"],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})

    if ctype == CommandType.PREPARE_COMBINED_BATTERY_BOUNDS:
        blo_value = _int_value(blo_w if blo_w is not None else value,
                               "blo_w", minimum=I32_MIN, maximum=I32_MAX)
        bup_value = _int_value(bup_w if bup_w is not None else (current_configuration or {}).get("bup_w"),
                               "bup_w", minimum=I32_MIN, maximum=I32_MAX)
        if blo_value > bup_value:
            raise ValueError("Invalid parameter range: Blo must be <= Bup")
        words = encode_i32(blo_value) + encode_i32(bup_value)
        decoded = {"blo_w": decode_i32(words[0:2]), "bup_w": decode_i32(words[2:4])}
        if decoded != {"blo_w": blo_value, "bup_w": bup_value}:
            raise ValueError("Signed I32 battery bounds round-trip verification failed")
        return _write_plan(
            ctype, {"parameter_id": "passive_battery_bounds_block"},
            address=0x1189, width=4,
            proposed_value={"blo_w": blo_value, "bup_w": bup_value},
            raw_words=words, unit="W",
            expected_readback={"decoded": decoded, "raw_words": list(words)},
            write_group={
                "documented_grouping": "0x1189 length 4 high-word-first I32 bounds block",
                "register_order": ["0x1189/2 Blo", "0x118B/2 Bup"],
                "requires_atomic_group_write": True,
                "bound_pair_blo_le_bup_interaction_unverified": True,
            },
            extra_disallowed=[
                "individual_battery_bound_write_outside_reviewed_group_ambiguous",
                "bound_pair_blo_le_bup_interaction_unverified",
            ],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})

    if ctype == CommandType.PREPARE_COMBINED_PASSIVE_TARGET:
        gdes_value = _int_value(gdes_w if gdes_w is not None else value,
                                "gdes_w", minimum=I32_MIN, maximum=I32_MAX)
        blo_value = _int_value(blo_w, "blo_w", minimum=I32_MIN, maximum=I32_MAX)
        bup_value = _int_value(bup_w, "bup_w", minimum=I32_MIN, maximum=I32_MAX)
        if blo_value > bup_value:
            raise ValueError("Invalid parameter range: Blo must be <= Bup")
        words = encode_passive_setpoints(gdes_value, blo_value, bup_value)
        decoded = decode_passive_setpoints(words)
        if decoded != {"gdes_w": gdes_value, "blo_w": blo_value,
                       "bup_w": bup_value}:
            raise ValueError("Signed I32 round-trip encoding verification failed")
        plan = _write_plan(
            ctype, {"parameter_id": "passive_manual_setpoint_block"},
            address=0x1187, width=6,
            proposed_value={"gdes_w": gdes_value, "blo_w": blo_value,
                            "bup_w": bup_value},
            raw_words=words, unit="W",
            expected_readback={"decoded": decoded, "raw_words": list(words)},
            write_group={
                "documented_grouping": "0x1187 length 6 high-word-first I32 block",
                "register_order": ["0x1187/2 Gdes", "0x1189/2 Blo", "0x118B/2 Bup"],
                "requires_atomic_group_write": True,
                "selector_required": None,
                "activation_sequence_documented": False,
                "periodic_refresh_requirement_unresolved": True,
            },
            extra_disallowed=[
                "passive_mode_activation_sequence_unverified",
                "timeout_watchdog_configuration_sequence_unverified",
                "setpoint_periodic_refresh_semantics_unresolved",
            ],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})
        return plan

    if ctype in (CommandType.PREPARE_WATCHDOG_CONFIGURATION,
                 CommandType.PREPARE_FALLBACK_CONFIGURATION):
        if ctype == CommandType.PREPARE_WATCHDOG_CONFIGURATION:
            timeout_value = _int_value(timeout_s if timeout_s is not None else value,
                                       "timeout_s", minimum=0, maximum=65535)
            action_value = _int_value(
                timeout_action if timeout_action is not None else
                (current_configuration or {}).get("timeout_action", 0),
                "timeout_action", minimum=0, maximum=1)
        else:
            action_value = _int_value(
                timeout_action if timeout_action is not None else value,
                "timeout_action", minimum=0, maximum=1)
            timeout_value = _int_value(
                timeout_s if timeout_s is not None else
                (current_configuration or {}).get("timeout_s", 0),
                "timeout_s", minimum=0, maximum=65535)
        words = [timeout_value, action_value]
        return _write_plan(
            ctype, {"parameter_id": "passive_timeout_action_group"},
            address=0x1184, width=2,
            proposed_value={"timeout_s": timeout_value,
                            "timeout_action": action_value},
            raw_words=words, unit="s/mode",
            expected_readback={"timeout_s": timeout_value,
                               "timeout_action": action_value,
                               "raw_words": list(words)},
            write_group={
                "documented_grouping": "0x1184 length 2 (timeout + action; 2021 PDF says write together)",
                "requires_atomic_group_write": True,
                "minimum_selectable_timeout_unresolved": True,
                "fallback_behavior_physically_unverified": True,
            },
            extra_disallowed=[
                "timeout_action_write_group_semantics_unverified",
                "fallback_effect_physically_unverified",
                "minimum_timeout_value_documentation_ambiguous"],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})

    if ctype == CommandType.PREPARE_OPERATING_MODE_TRANSITION:
        mode_value = _int_value(mode if mode is not None else value, "mode",
                                minimum=0, maximum=4)
        allowed_modes = (0, 3, 4) if allow_unverified_peak_shaving else (0, 3)
        if mode_value not in allowed_modes:
            raise ValueError(
                "Initial restricted mode transition permits only 0 self-use or "
                "3 Passive" if not allow_unverified_peak_shaving else
                "Interactive preparation mode transition permits 0 self-use, "
                "3 Passive or 4 Peak Shaving (unverified preparation only)")
        register = READ_CONTROL_REGISTERS[0x1110]
        plan = _write_plan(
            ctype, {"parameter_id": register.parameter_id},
            address=0x1110, width=1,
            proposed_value={"energy_storage_mode": mode_value},
            raw_words=[mode_value], unit="mode",
            expected_readback={"energy_storage_mode": mode_value,
                               "raw_words": [mode_value]},
            write_group={
                "documented_grouping": "single U16 0x1110; write function code unverified",
                "required_precedence": (
                    "configure timeout/action and setpoints before entering Passive"
                    if mode_value == 3 else
                    "verify Peak Shaving parameters and transition semantics before entering Peak Shaving"
                    if mode_value == 4 else
                    "restore self-use/autonomous mode and verify operating state"),
                "activation_sequence_documented": False,
                "peak_shaving_behavior_unverified": mode_value == 4,
            },
            extra_disallowed=[
                "fc06_vs_fc16_support_for_single_u16_undocumented",
                "mode_activation_precedence_and_reset_semantics_unverified",
                *(["peak_shaving_behavior_unverified"] if mode_value == 4 else []),
            ],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})
        plan.expected_state_transition = dict(expected_transition or {
            "from_mode": "current_energy_storage_mode",
            "requested_mode": mode_value,
            "requires_verified_readback": True,
            "requires_independent_operating_state_confirmation": True,
        })
        return plan

    if ctype == CommandType.PREPARE_PEAK_SHAVING_THRESHOLDS_BLOCK:
        t1 = _int_value(
            peak_shaving_threshold_1_w if peak_shaving_threshold_1_w is not None
            else value, "peak_shaving_threshold_1_w", minimum=100, maximum=65535)
        t2 = _int_value(
            peak_shaving_threshold_2_w, "peak_shaving_threshold_2_w",
            minimum=100, maximum=65535)
        words = [
            (t1 >> 16) & 0xFFFF, t1 & 0xFFFF,
            (t2 >> 16) & 0xFFFF, t2 & 0xFFFF,
        ]
        returned = {
            "peak_shaving_threshold_1_w": ((words[0] << 16) | words[1]),
            "peak_shaving_threshold_2_w": ((words[2] << 16) | words[3]),
        }
        if returned != {
                "peak_shaving_threshold_1_w": t1,
                "peak_shaving_threshold_2_w": t2}:
            raise ValueError("Peak Shaving threshold block round-trip failed")
        plan = _write_plan(
            ctype, {"parameter_id": "peak_shaving_thresholds"},
            address=0x1130, width=4,
            proposed_value={
                "peak_shaving_threshold_1_w": t1,
                "peak_shaving_threshold_2_w": t2},
            raw_words=words, unit="W",
            expected_readback={"decoded": returned, "raw_words": list(words)},
            write_group={
                "documented_grouping": (
                    "one atomic four-word 0x1130/4 block: two high-word-first "
                    "U32 thresholds in W"),
                "register_order": [
                    "0x1130/2 threshold 1", "0x1132/2 threshold 2"],
                "requires_atomic_group_write": True,
                "manufacturer_safe_range_w": [100, 65535],
                "required_order": (
                    "configure thresholds in verified Self-use mode 0 before "
                    "entering Peak Shaving mode 4"),
                "restore_order": (
                    "restore original mode before restoring thresholds"),
                "sign_direction": "neutral/unconfirmed; 2021 and V1.41/V1.43 names conflict",
            },
            extra_disallowed=[
                "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
                "peak_shaving_threshold_restoration_not_established_for_observed_zero",
                "mode_4_peak_shaving_requires_verified_thresholds_and_commissioning",
            ],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})
        return plan

    if ctype == CommandType.PREPARE_RESTORE_ORIGINAL_CONFIGURATION:
        if not isinstance(original_configuration, Mapping):
            raise ValueError("original_configuration snapshot is required for restoration")
        mode_value = _int_value(original_configuration.get("energy_storage_mode",
                                                           original_configuration.get("mode")),
                                "original energy_storage_mode", minimum=0, maximum=4)
        timeout_value = _int_value(original_configuration.get("timeout_s", 0),
                                   "original timeout_s", minimum=0, maximum=65535)
        action_value = _int_value(original_configuration.get("timeout_action", 0),
                                  "original timeout_action", minimum=0, maximum=1)
        gdes_value = _int_value(original_configuration.get("gdes_w", 0),
                                "original gdes_w", minimum=I32_MIN, maximum=I32_MAX)
        blo_value = _int_value(original_configuration.get("blo_w", 0),
                               "original blo_w", minimum=I32_MIN, maximum=I32_MAX)
        bup_value = _int_value(original_configuration.get("bup_w", 0),
                               "original bup_w", minimum=I32_MIN, maximum=I32_MAX)
        if blo_value > bup_value:
            raise ValueError("Original configuration has Blo > Bup; restoration refused")
        setpoint_words = encode_passive_setpoints(gdes_value, blo_value, bup_value)
        timeout_words = [timeout_value, action_value]
        steps = [
            {
                "order": 1,
                "action": "restore_timeout_and_fallback_group",
                "address": 0x1184, "width": 2,
                "raw_encoded_words": timeout_words,
                "expected_readback": {"timeout_s": timeout_value,
                                      "timeout_action": action_value},
            },
            {
                "order": 2,
                "action": "restore_passive_setpoint_block",
                "address": 0x1187, "width": 6,
                "raw_encoded_words": setpoint_words,
                "expected_readback": {"gdes_w": gdes_value, "blo_w": blo_value,
                                      "bup_w": bup_value},
            },
            {
                "order": 3,
                "action": "restore_energy_storage_mode",
                "address": 0x1110, "width": 1,
                "raw_encoded_words": [mode_value],
                "expected_readback": {"energy_storage_mode": mode_value},
            },
        ]
        plan = _write_plan(
            ctype, {"parameter_id": "restoration_configuration"},
            address=0x1187, width=6,
            proposed_value={
                "energy_storage_mode": mode_value, "timeout_s": timeout_value,
                "timeout_action": action_value, "gdes_w": gdes_value,
                "blo_w": blo_value, "bup_w": bup_value},
            raw_words=setpoint_words, unit="mixed",
            expected_readback={"steps": steps},
            write_group={
                "documented_grouping": "three reviewed groups in explicit order",
                "requires_verified_readback_each_step": True,
                "restoration_order": steps,
            },
            extra_disallowed=[
                "restoration_order_physically_unverified",
                "communication_loss_recovery_procedure_requires_operator",
            ],
            device_id=device_id, firmware=firmware, transport=transport, **{
                k: v for k, v in common.items()
                if k not in ("device_id", "firmware", "transport")})
        plan.steps = steps
        return plan

    raise ValueError(f"Unsupported restricted command type: {ctype.value}")


def prepare_combined_passive_plan(*, device_id: str, gdes_w: int, blo_w: int,
                                  bup_w: int, firmware: str | None = None,
                                  transport: str | None = None,
                                  **kwargs) -> CommandPlan:
    return prepare_command_plan(
        CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
        device_id=device_id, gdes_w=gdes_w, blo_w=blo_w, bup_w=bup_w,
        firmware=firmware, transport=transport, **kwargs)


def decode_plan_readback(plan: CommandPlan) -> dict[str, Any]:
    """Decode raw words according to the plan's exact register width."""
    if plan.register_width == 1 and plan.raw_encoded_words:
        return {"u16": plan.raw_encoded_words[0]}
    if plan.register_width == 2 and len(plan.raw_encoded_words) == 2:
        return {"i32": decode_i32(plan.raw_encoded_words)}
    if plan.register_width == 6 and len(plan.raw_encoded_words) == 6:
        return decode_passive_setpoints(plan.raw_encoded_words)
    if plan.register_width == 4 and len(plan.raw_encoded_words) == 4:
        return {"words": list(plan.raw_encoded_words)}
    return {"words": list(plan.raw_encoded_words)}
