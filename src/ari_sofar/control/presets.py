"""Reusable supervised control-activation presets.

Presets are declarative backend definitions, not frontend command sequences.
Execution is performed exclusively by InteractiveControlManager through the
existing propose -> review -> apply, authorization, preflight, readback,
uncertainty, budget-reservation, audit and restoration infrastructure.

No function here transmits anything or authorizes a write.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from ari_sofar.ems.simulator import encode_passive_setpoints

PRESET_CONTRACT = "control_charging_preset_v1"
PRESET_EXECUTION_CONTRACT = "control_charging_preset_execution_v1"
PRESET_EXECUTION_CLASSIFICATION = "supervised_activation_preset"


def _schedule_words(gdes_w: int, blo_w: int, bup_w: int) -> list[int]:
    return encode_passive_setpoints(gdes_w, blo_w, bup_w)


CHARGING_100W_PRESET: dict[str, Any] = {
    "preset_id": "activate_100w_charging",
    "label": "Activate 100 W charging",
    "description": (
        "Supervised staged reproduction of the published §9.23 ARI "
        "2026-12-22 Passive activation sequence: Passive mode 3, then "
        "Gdes=-100 W / Bup=400 W with Blo=350 W activation, Blo=150 W "
        "intermediate and Blo=100 W final. Every command is reviewed, "
        "readback-verified and followed by bounded actual-charging response "
        "verification before the next stage. The preset does not claim "
        "grid-power optimization or zero-grid operation."),
    "reference": (
        "docs/research/ari-labor-internal-power-regulation-dc-bus.md §9.23; "
        "preserved 2026-12-22 physical command audit and telemetry bundles"),
    "device_id": "inverter_home",
    "device_name": "ARI",
    "firmware": "V120005",
    "protocol_version": "01.36",
    "required_commissioned_commands": ["operating_mode", "passive_schedule"],
    "confirmation_text": (
        "I confirm on-site supervision, independent electrical shutdown "
        "readiness and the existing short-lived physical write authorization. "
        "I understand the preset will transmit the listed staged Passive "
        "commands, verify each readback and measured charging response, stop "
        "on failure/cancel, and leave exact restoration to Restore & finish."),
    "estimated_max_duration_s": 60.0,
    "success_criteria_labels": {
        "charging_activation_successful": (
            "Charging activation successful: all staged commands acknowledged, "
            "read back and activation/intermediate charging response verified."),
        "battery_charging_stabilized_near_100w": (
            "Battery charging stabilized near 100 W: consecutive fresh "
            "telemetry samples within 100 W ± 20 W (80–120 W)."),
        "grid_power_optimization_achieved": (
            "Grid-power optimization / zero-grid charging: not evaluated or "
            "claimed by this preset. Successful battery charging alone does "
            "not establish zero reported PCC/grid exchange."),
    },
    "stages": [
        {
            "stage_id": "passive_mode",
            "label": "Enter Passive mode (3)",
            "command_kind": "operating_mode",
            "command_type": "prepare_operating_mode_transition",
            "register_address": 0x1110,
            "register_width": 1,
            "register_hex": "0x1110",
            "function_code": 16,
            "values": {"energy_storage_mode": 3},
            "raw_encoded_words": [3],
            "response": None,
            "timeout_s": 0.0,
            "success_label": "Passive mode 3 acknowledged and read back",
        },
        {
            "stage_id": "activate_350w",
            "label": "Activate charging: Gdes -100 W, Blo 350 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 350, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 350, 400),
            "response": {
                "type": "battery_power_band",
                "label": "Confirming activation charging response (target >= 200 W)",
                "min_w": 200.0,
                "max_w": 450.0,
                "stable_cycles": 3,
                "timeout_s": 15.0,
                "require_pv_zero": True,
                "require_positive_charge": True,
            },
            "timeout_s": 15.0,
            "success_label": "350 W activation acknowledged, read back and charging response confirmed",
        },
        {
            "stage_id": "intermediate_150w",
            "label": "Intermediate step: Gdes -100 W, Blo 150 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 150, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 150, 400),
            "response": {
                "type": "battery_power_band",
                "label": "Confirming intermediate charging response (130–190 W)",
                "min_w": 130.0,
                "max_w": 190.0,
                "stable_cycles": 3,
                "timeout_s": 12.0,
                "require_pv_zero": True,
                "require_positive_charge": True,
            },
            "timeout_s": 12.0,
            "success_label": "150 W intermediate step acknowledged, read back and charging response confirmed",
        },
        {
            "stage_id": "final_100w",
            "label": "Final step: Gdes -100 W, Blo 100 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 100, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 100, 400),
            "response": {
                "type": "battery_power_near_target",
                "label": "Confirming battery charging stabilized near 100 W",
                "target_w": 100.0,
                "tolerance_w": 20.0,
                "min_w": 80.0,
                "max_w": 120.0,
                "stable_cycles": 5,
                "timeout_s": 15.0,
                "require_pv_zero": True,
                "require_positive_charge": True,
            },
            "timeout_s": 15.0,
            "success_label": "100 W final step acknowledged, read back and charging stabilized near 100 W",
        },
    ],
}

PRESETS: dict[str, dict[str, Any]] = {
    CHARGING_100W_PRESET["preset_id"]: CHARGING_100W_PRESET,
}


def get_preset(preset_id: str) -> dict[str, Any]:
    preset = PRESETS.get(str(preset_id))
    if preset is None:
        raise KeyError(f"Unknown charging preset: {preset_id}")
    return preset


def preset_ids() -> tuple[str, ...]:
    return tuple(PRESETS)


def public_preset(preset: Mapping[str, Any]) -> dict[str, Any]:
    """Return a sanitized immutable preview for API/UI rendering."""
    stages = []
    for index, stage in enumerate(preset.get("stages") or (), start=1):
        response = stage.get("response")
        stages.append({
            "index": index,
            "stage_id": stage["stage_id"],
            "label": stage["label"],
            "command_kind": stage.get("command_kind"),
            "command_type": stage.get("command_type"),
            "register_address": stage.get("register_address"),
            "register_hex": stage.get("register_hex"),
            "register_width": stage.get("register_width"),
            "function_code": stage.get("function_code"),
            "target_values": deepcopy(stage.get("values") or {}),
            "raw_encoded_words": list(stage.get("raw_encoded_words") or []),
            "response_requirement": (
                deepcopy(response) if isinstance(response, Mapping) else None),
            "timeout_s": stage.get("timeout_s"),
            "success_label": stage.get("success_label"),
        })
    return {
        "contract": PRESET_CONTRACT,
        "preset_id": preset["preset_id"],
        "label": preset["label"],
        "description": preset["description"],
        "reference": preset["reference"],
        "device_id": preset["device_id"],
        "device_name": preset["device_name"],
        "firmware": preset["firmware"],
        "protocol_version": preset["protocol_version"],
        "required_commissioned_commands": list(
            preset.get("required_commissioned_commands") or []),
        "confirmation_text": preset["confirmation_text"],
        "estimated_max_duration_s": preset.get("estimated_max_duration_s"),
        "success_criteria_labels": dict(
            preset.get("success_criteria_labels") or {}),
        "stages": stages,
        "stage_count": len(stages),
        "physical_transmission": False,
        "execution_requires_explicit_confirmation": True,
        "note": (
            "Declarative backend preset. Preview never transmits. Every "
            "stage executes through existing review/apply authorization, "
            "preflight, readback, uncertainty, budget-reserve, audit and "
            "restoration controls."),
    }


def preset_device_applicable(preset: Mapping[str, Any], *,
                             device_id: str, firmware: str,
                             protocol_version: str) -> tuple[bool, str | None]:
    if str(device_id) != str(preset["device_id"]):
        return False, (
            f"Preset is bound to {preset['device_id']}, not {device_id}")
    if str(firmware) != str(preset["firmware"]):
        return False, (
            f"Preset requires firmware {preset['firmware']}, observed {firmware}")
    if str(protocol_version) != str(preset["protocol_version"]):
        return False, (
            f"Preset requires protocol {preset['protocol_version']}, "
            f"observed {protocol_version}")
    return True, None


def preset_projected_state(current: Mapping[str, Any],
                           preset: Mapping[str, Any]) -> dict[str, Any]:
    projected = dict(current)
    for stage in preset.get("stages") or ():
        projected.update(stage.get("values") or {})
    return projected


def preset_required_command_counts(preset: Mapping[str, Any],
                                   restoration_steps_after_preset: int) -> dict[str, int]:
    stages = len(preset.get("stages") or ())
    restore = max(0, int(restoration_steps_after_preset))
    return {
        "preset_commands": stages,
        "restoration_commands_reserved_after_preset": restore,
        "total_required": stages + restore,
    }
