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

# Verified 2026-12-22 manual session cc33d297-f367-4ee2-92a7-1823ba60627e
# (commands 336-344, audit readback match=true on every FC16 write).  The
# historical command-to-command durations are the monotonic wall intervals
# between consecutive physical writes:
#   mode3 6.074 s, 0/166 25.009 s, +103/166 17.930 s, -63/166 25.521 s,
#   -100/166 30.235 s, -100/200 15.405 s, -100/350 16.063 s,
#   -100/150 434.324 s, -100/100 433.672 s
# (sum 1004.233 s through the historical 100 W dwell to the next command
# Blo=110).  The historical settled-interval reference means below are from
# the preserved private evidence bundle after the uniform 5 s settling guard;
# electrical signs follow the existing normalizer (battery +charge, inverter
# +AC output, normalized PCC +import / -export, LOAD/EPS consumption +).
# The Blo=110 command and restoration are intentionally not replay stages:
# Blo=110 followed the 100 W dwell and preceded restoration; the preset ends
# at the completed historical 100 W dwell and leaves exact restoration to the
# existing Restore & finish workflow.
HISTORICAL_100W_HOLD_S = (
    6.074 + 25.009 + 17.930 + 25.521 + 30.235 + 15.405 + 16.063 +
    434.324 + 433.672)

HISTORICAL_100W_PRESET: dict[str, Any] = {
    "preset_id": "historical_100w_charging",
    "label": "Historical 100 W charging",
    "description": (
        "Supervised historical reproduction of the complete verified "
        "2026-12-22 manual ARI Passive charging sequence and internal-state "
        "path: Passive mode 3, five pre-trigger schedule/Gdes exploration "
        "stages (Blo=166/200), the high-Blo=350 activation trigger, the "
        "historical Blo=150 intermediate dwell (~434.3 s) and the historical "
        "Blo=100 final dwell (~433.7 s). Each stage uses the existing "
        "propose/review/apply readback path and holds for the historical "
        "monotonic command-to-command duration; verification time counts "
        "inside the hold and the preset never advances early when the target "
        "is reached. It does not claim grid-power optimization or an "
        "independent physical energy balance."),
    "reference": (
        "docs/research/ari-labor-internal-power-regulation-dc-bus.md §9.23–"
        "§9.26; preserved 2026-12-22 manual command audit and telemetry "
        "bundles (commands 336–344)"),
    "device_id": "inverter_home",
    "device_name": "ARI",
    "firmware": "V120005",
    "protocol_version": "01.36",
    "required_commissioned_commands": ["operating_mode", "passive_schedule"],
    "confirmation_text": (
        "I confirm on-site supervision, independent electrical shutdown "
        "readiness, the existing short-lived physical write authorization and "
        "that this historical replay includes the documented pre-trigger "
        "stages and long 150 W / 100 W holds using monotonic timing. I "
        "understand every stage is readback-verified, cancellation stops "
        "further stages, continuous telemetry/BMS/fault/session supervision "
        "remains active, and exact restoration remains manual through Restore "
        "& finish."),
    "historical_replay": True,
    "historical_total_hold_s": round(HISTORICAL_100W_HOLD_S, 3),
    "estimated_max_duration_s": 1030.0,
    "timing_basis": (
        "Original command timestamps (UTC) from preserved audit: 14:46:01.414 "
        "mode3, 14:46:07.488 Blo166/Gdes0, 14:46:32.497 +103, 14:46:50.427 "
        "-63, 14:47:15.948 -100, 14:47:46.183 Blo200, 14:48:01.588 Blo350, "
        "14:48:17.651 Blo150, 14:55:31.974 Blo100, 15:02:45.646 Blo110. Each "
        "preset hold equals the command-to-command interval to the next "
        "historical command; the final 100 W hold equals 433.672 s to the "
        "historical Blo=110 command. Monotonic deadlines include verification "
        "time; reaching target never shortens a hold."),
    "preceding_stage_evidence": (
        "The five pre-trigger commands 337-341 are verified in the preserved "
        "manual audit (FC16 acknowledged, immediate FC03 readback match) and "
        "telemetry; they are included explicitly for complete temporal and "
        "internal-regulation-state reproduction, not silently added. The "
        "earlier §9.24 automated preset showed these commands are not required "
        "to reach the 350 W trigger from clean 0/0/0, but they are part of the "
        "documented historical path and the firmware keeps internal DS "
        "filter/counter state across Passive writes."),
    "passive_timeout_policy": {
        "require_disabled": True,
        "stored_timeout_s": 0,
        "stored_timeout_action": 0,
        "keepalive_writes": False,
        "note": (
            "Long historical holds assume the verified stored Passive timeout "
            "0/0 (disabled/inert). No undocumented keepalive or timeout-reset "
            "write is introduced; a nonzero stored timeout/action blocks the "
            "historical preset before any write."),
    },
    "initial_configuration_required": {
        "energy_storage_mode": 0,
        "gdes_w": 0,
        "blo_w": 0,
        "bup_w": 0,
        "timeout_s": 0,
        "timeout_action": 0,
    },
    "success_criteria_labels": {
        "A_historical_register_settings_and_timing_reproduced": (
            "A — Historical register sequence/timing reproduced: all verified "
            "commands acknowledged, read back with exact raw words in order, "
            "and every monotonic historical hold completed without early "
            "advance."),
        "B_historical_battery_charging_response": (
            "B — Historical battery response reproduced at SOFAR-reported "
            "telemetry within tolerance of the historical settled intervals; "
            "independent DC battery metering is not available."),
        "C_historical_inverter_ac_operating_point": (
            "C — Historical inverter AC operating point reproduced at "
            "SOFAR-reported total power within tolerance; independent AC "
            "terminal metering is not available."),
        "D_historical_pcc_operating_point": (
            "D — Historical SOFAR-reported PCC operating point reproduced "
            "within tolerance; independent grid/PCC or zero-grid operation is "
            "not evaluated or claimed."),
        "E_historical_phase_specific_distribution": (
            "E — Historical per-phase distribution reproduced at SOFAR-reported "
            "inverter/PCC phase power within tolerance; not independently "
            "phase-metered."),
        "F_independent_physical_energy_balance": (
            "F — Independent physical energy balance: not evaluated unless "
            "synchronized independent evidence exists; reported SOFAR residual "
            "is not an independent energy balance."),
    },
    "stages": [
        {
            "stage_id": "mode3_blo0",
            "label": "Historical stage 1: enter Passive mode (3) at stored 0/0/0",
            "command_kind": "operating_mode",
            "command_type": "prepare_operating_mode_transition",
            "register_address": 0x1110,
            "register_width": 1,
            "register_hex": "0x1110",
            "function_code": 16,
            "values": {"energy_storage_mode": 3},
            "raw_encoded_words": [3],
            "historical_command_timestamp_utc": "2026-12-22T14:46:01.414886+00:00",
            "historical_command_audit_id": 336,
            "historical_command_to_command_s": 6.074,
            "hold_s": 6.074,
            "response": None,
            "timeout_s": 6.074,
            "success_label": "Historical stage 1 readback verified and 6.074 s hold completed",
            "historical_reference": {
                "battery_power_w": 10.0,
                "battery_voltage_v": 397.7,
                "battery_current_a": 0.04,
                "battery_v_i_w": 15.908,
                "inverter_active_power_total_w": 0.0,
                "inverter_l1_active_power_w": 20.0,
                "inverter_l2_active_power_w": -60.0,
                "inverter_l3_active_power_w": 40.0,
                "pcc_active_power_total_w": 50.0,
                "pcc_l1_active_power_w": 10.0,
                "pcc_l2_active_power_w": 20.0,
                "pcc_l3_active_power_w": 20.0,
                "pcc_mean_current_a": 7.887,
                "pcc_apparent_total_vi_va": 5368.315,
                "pcc_pf_calc_total": -0.009,
                "load_active_power_total_w": 180.0,
                "load_power_w": 50.0,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": None,
                "residual_p_w": 10.0,
                "residual_vi_w": 15.908,
                "n_cycles": 2,
                "settled_duration_s": 1.074,
            },
        },
        {
            "stage_id": "schedule_g0_b166",
            "label": "Historical stage 2: Gdes 0 W, Blo 166 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": 0, "blo_w": 166, "bup_w": 400},
            "raw_encoded_words": _schedule_words(0, 166, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:46:07.488991+00:00",
            "historical_command_audit_id": 337,
            "historical_command_to_command_s": 25.009,
            "hold_s": 25.009,
            "response": None,
            "timeout_s": 25.009,
            "success_label": "Historical stage 2 readback verified and 25.009 s hold completed",
            "historical_reference": {
                "battery_power_w": 9.286,
                "battery_voltage_v": 397.364,
                "battery_current_a": 0.031,
                "battery_v_i_w": 12.203,
                "inverter_active_power_total_w": 10.0,
                "inverter_l1_active_power_w": 20.0,
                "inverter_l2_active_power_w": -50.714,
                "inverter_l3_active_power_w": 40.0,
                "pcc_active_power_total_w": 50.0,
                "pcc_l1_active_power_w": 10.0,
                "pcc_l2_active_power_w": 20.0,
                "pcc_l3_active_power_w": 20.0,
                "pcc_mean_current_a": 7.894,
                "pcc_apparent_total_vi_va": 5372.573,
                "pcc_pf_calc_total": -0.009,
                "load_active_power_total_w": 180.0,
                "load_power_w": 60.0,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 679.671,
                "residual_p_w": 19.286,
                "residual_vi_w": 22.203,
                "n_cycles": 28,
                "settled_duration_s": 20.009,
            },
        },
        {
            "stage_id": "schedule_g103_b166",
            "label": "Historical stage 3: Gdes +103 W, Blo 166 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": 103, "blo_w": 166, "bup_w": 400},
            "raw_encoded_words": _schedule_words(103, 166, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:46:32.497534+00:00",
            "historical_command_audit_id": 338,
            "historical_command_to_command_s": 17.930,
            "hold_s": 17.930,
            "response": None,
            "timeout_s": 17.930,
            "success_label": "Historical stage 3 readback verified and 17.930 s hold completed",
            "historical_reference": {
                "battery_power_w": 8.889,
                "battery_voltage_v": 397.1,
                "battery_current_a": 0.032,
                "battery_v_i_w": 12.572,
                "inverter_active_power_total_w": 10.0,
                "inverter_l1_active_power_w": 20.0,
                "inverter_l2_active_power_w": -50.0,
                "inverter_l3_active_power_w": 40.0,
                "pcc_active_power_total_w": 50.0,
                "pcc_l1_active_power_w": 10.0,
                "pcc_l2_active_power_w": 20.0,
                "pcc_l3_active_power_w": 20.0,
                "pcc_mean_current_a": 7.891,
                "pcc_apparent_total_vi_va": 5366.488,
                "pcc_pf_calc_total": -0.009,
                "load_active_power_total_w": 180.0,
                "load_power_w": 60.0,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 679.65,
                "residual_p_w": 18.889,
                "residual_vi_w": 22.572,
                "n_cycles": 18,
                "settled_duration_s": 12.93,
            },
        },
        {
            "stage_id": "schedule_gm63_b166",
            "label": "Historical stage 4: Gdes -63 W, Blo 166 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -63, "blo_w": 166, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-63, 166, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:46:50.427371+00:00",
            "historical_command_audit_id": 339,
            "historical_command_to_command_s": 25.521,
            "hold_s": 25.521,
            "response": None,
            "timeout_s": 25.521,
            "success_label": "Historical stage 4 readback verified and 25.521 s hold completed",
            "historical_reference": {
                "battery_power_w": 13.571,
                "battery_voltage_v": 397.343,
                "battery_current_a": 0.042,
                "battery_v_i_w": 16.744,
                "inverter_active_power_total_w": 9.31,
                "inverter_l1_active_power_w": 19.31,
                "inverter_l2_active_power_w": -50.0,
                "inverter_l3_active_power_w": 40.0,
                "pcc_active_power_total_w": 50.69,
                "pcc_l1_active_power_w": 10.69,
                "pcc_l2_active_power_w": 20.0,
                "pcc_l3_active_power_w": 20.0,
                "pcc_mean_current_a": 7.898,
                "pcc_apparent_total_vi_va": 5371.504,
                "pcc_pf_calc_total": -0.009,
                "load_active_power_total_w": 180.0,
                "load_power_w": 60.0,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 679.314,
                "residual_p_w": 22.857,
                "residual_vi_w": 26.03,
                "n_cycles": 29,
                "settled_duration_s": 20.521,
            },
        },
        {
            "stage_id": "schedule_gm100_b166",
            "label": "Historical stage 5: Gdes -100 W, Blo 166 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 166, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 166, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:47:15.948253+00:00",
            "historical_command_audit_id": 340,
            "historical_command_to_command_s": 30.235,
            "hold_s": 30.235,
            "response": None,
            "timeout_s": 30.235,
            "success_label": "Historical stage 5 readback verified and 30.235 s hold completed",
            "historical_reference": {
                "battery_power_w": 12.571,
                "battery_voltage_v": 397.311,
                "battery_current_a": 0.04,
                "battery_v_i_w": 15.776,
                "inverter_active_power_total_w": 10.0,
                "inverter_l1_active_power_w": 20.0,
                "inverter_l2_active_power_w": -50.571,
                "inverter_l3_active_power_w": 40.0,
                "pcc_active_power_total_w": 50.0,
                "pcc_l1_active_power_w": 10.0,
                "pcc_l2_active_power_w": 20.0,
                "pcc_l3_active_power_w": 20.0,
                "pcc_mean_current_a": 7.894,
                "pcc_apparent_total_vi_va": 5369.749,
                "pcc_pf_calc_total": -0.009,
                "load_active_power_total_w": 180.0,
                "load_power_w": 60.0,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 679.587,
                "residual_p_w": 22.571,
                "residual_vi_w": 25.776,
                "n_cycles": 35,
                "settled_duration_s": 25.235,
            },
        },
        {
            "stage_id": "schedule_gm100_b200",
            "label": "Historical stage 6: Gdes -100 W, Blo 200 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 200, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 200, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:47:46.183093+00:00",
            "historical_command_audit_id": 341,
            "historical_command_to_command_s": 15.405,
            "hold_s": 15.405,
            "response": None,
            "timeout_s": 15.405,
            "success_label": "Historical stage 6 readback verified and 15.405 s hold completed",
            "historical_reference": {
                "battery_power_w": 15.714,
                "battery_voltage_v": 397.607,
                "battery_current_a": 0.048,
                "battery_v_i_w": 19.032,
                "inverter_active_power_total_w": 8.0,
                "inverter_l1_active_power_w": 20.0,
                "inverter_l2_active_power_w": -50.0,
                "inverter_l3_active_power_w": 40.0,
                "pcc_active_power_total_w": 50.0,
                "pcc_l1_active_power_w": 10.0,
                "pcc_l2_active_power_w": 20.0,
                "pcc_l3_active_power_w": 20.0,
                "pcc_mean_current_a": 7.89,
                "pcc_apparent_total_vi_va": 5364.562,
                "pcc_pf_calc_total": -0.009,
                "load_active_power_total_w": 180.0,
                "load_power_w": 58.0,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 679.6,
                "residual_p_w": 23.571,
                "residual_vi_w": 26.889,
                "n_cycles": 15,
                "settled_duration_s": 10.405,
            },
        },
        {
            "stage_id": "schedule_gm100_b350",
            "label": "Historical stage 7: activation Gdes -100 W, Blo 350 W, Bup 400 W",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 350, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 350, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:48:01.588502+00:00",
            "historical_command_audit_id": 342,
            "historical_command_to_command_s": 16.063,
            "hold_s": 16.063,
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
            "success_label": "Historical stage 7 readback verified, response confirmed and 16.063 s hold completed",
            "historical_reference": {
                "battery_power_w": 350.0,
                "battery_voltage_v": 402.473,
                "battery_current_a": 0.88,
                "battery_v_i_w": 354.176,
                "inverter_active_power_total_w": -327.5,
                "inverter_l1_active_power_w": -90.0,
                "inverter_l2_active_power_w": -170.0,
                "inverter_l3_active_power_w": -60.0,
                "pcc_active_power_total_w": 399.375,
                "pcc_l1_active_power_w": 130.0,
                "pcc_l2_active_power_w": 138.125,
                "pcc_l3_active_power_w": 131.25,
                "pcc_mean_current_a": 7.912,
                "pcc_apparent_total_vi_va": 5370.662,
                "pcc_pf_calc_total": -0.074,
                "load_active_power_total_w": 180.0,
                "load_power_w": 63.125,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 678.1,
                "residual_p_w": 22.667,
                "residual_vi_w": 26.843,
                "n_cycles": 16,
                "settled_duration_s": 11.063,
            },
        },
        {
            "stage_id": "schedule_gm100_b150",
            "label": "Historical stage 8: intermediate Gdes -100 W, Blo 150 W, Bup 400 W (434.324 s)",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 150, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 150, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:48:17.651160+00:00",
            "historical_command_audit_id": 343,
            "historical_command_to_command_s": 434.324,
            "hold_s": 434.324,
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
            "success_label": "Historical stage 8 readback verified, response confirmed and 434.324 s hold completed",
            "historical_reference": {
                "battery_power_w": 150.0,
                "battery_voltage_v": 401.729,
                "battery_current_a": 0.38,
                "battery_v_i_w": 152.657,
                "inverter_active_power_total_w": -129.231,
                "inverter_l1_active_power_w": -28.533,
                "inverter_l2_active_power_w": -102.522,
                "inverter_l3_active_power_w": 1.109,
                "pcc_active_power_total_w": 201.807,
                "pcc_l1_active_power_w": 68.623,
                "pcc_l2_active_power_w": 68.605,
                "pcc_l3_active_power_w": 64.58,
                "pcc_mean_current_a": 7.853,
                "pcc_apparent_total_vi_va": 5325.834,
                "pcc_pf_calc_total": -0.038,
                "load_active_power_total_w": 180.448,
                "load_power_w": 72.755,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 678.523,
                "residual_p_w": 20.769,
                "residual_vi_w": 23.426,
                "n_cycles": 559,
                "settled_duration_s": 429.324,
            },
        },
        {
            "stage_id": "schedule_gm100_b100",
            "label": "Historical stage 9: final Gdes -100 W, Blo 100 W, Bup 400 W (433.672 s)",
            "command_kind": "passive_schedule",
            "command_type": "prepare_combined_passive_target",
            "register_address": 0x1187,
            "register_width": 6,
            "register_hex": "0x1187",
            "function_code": 16,
            "values": {"gdes_w": -100, "blo_w": 100, "bup_w": 400},
            "raw_encoded_words": _schedule_words(-100, 100, 400),
            "historical_command_timestamp_utc": "2026-12-22T14:55:31.974909+00:00",
            "historical_command_audit_id": 344,
            "historical_command_to_command_s": 433.672,
            "hold_s": 433.672,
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
            "success_label": "Historical stage 9 readback verified, response confirmed and 433.672 s hold completed",
            "historical_reference": {
                "battery_power_w": 100.0,
                "battery_voltage_v": 402.494,
                "battery_current_a": 0.26,
                "battery_v_i_w": 104.535,
                "inverter_active_power_total_w": -82.566,
                "inverter_l1_active_power_w": -13.779,
                "inverter_l2_active_power_w": -77.926,
                "inverter_l3_active_power_w": 10.299,
                "pcc_active_power_total_w": 153.234,
                "pcc_l1_active_power_w": 52.97,
                "pcc_l2_active_power_w": 50.58,
                "pcc_l3_active_power_w": 49.684,
                "pcc_mean_current_a": 7.826,
                "pcc_apparent_total_vi_va": 5311.381,
                "pcc_pf_calc_total": -0.029,
                "load_active_power_total_w": 175.687,
                "load_power_w": 70.773,
                "pv_power_w": 0.0,
                "dc_bus_voltage_v": 678.31,
                "residual_p_w": 17.43,
                "residual_vi_w": 21.964,
                "n_cycles": 569,
                "settled_duration_s": 428.672,
            },
        },
    ],
}

PRESETS: dict[str, dict[str, Any]] = {
    CHARGING_100W_PRESET["preset_id"]: CHARGING_100W_PRESET,
    HISTORICAL_100W_PRESET["preset_id"]: HISTORICAL_100W_PRESET,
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
            "historical_command_timestamp_utc": stage.get(
                "historical_command_timestamp_utc"),
            "historical_command_audit_id": stage.get(
                "historical_command_audit_id"),
            "historical_command_to_command_s": stage.get(
                "historical_command_to_command_s"),
            "hold_s": stage.get("hold_s"),
            "historical_reference": deepcopy(
                stage.get("historical_reference") or {}),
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
        "historical_replay": bool(preset.get("historical_replay")),
        "historical_total_hold_s": preset.get("historical_total_hold_s"),
        "timing_basis": preset.get("timing_basis"),
        "preceding_stage_evidence": preset.get("preceding_stage_evidence"),
        "passive_timeout_policy": deepcopy(
            preset.get("passive_timeout_policy") or {}),
        "initial_configuration_required": deepcopy(
            preset.get("initial_configuration_required") or {}),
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
