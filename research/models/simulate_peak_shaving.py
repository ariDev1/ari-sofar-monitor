#!/usr/bin/env python3
"""Offline Peak Shaving (0x1130/4 + 0x1110=4) simulator — research only.

No device, transport, gateway, service, database or network access. All model
equations/behaviour below are reconstructed from static V120005/V112351 ARM/DS
disassembly and manufacturer documentation, then evaluated against synthetic
inputs. Evidence layers are kept explicit:

* math      : deterministic arithmetic in this model only;
* static    : instruction-level firmware semantics already documented;
* reported  : values observed/reported by the inverter, not independently
              calibrated or physically commissioned;
* physical  : real inverter response — **not modelled or claimed here**.

The model never grants write authority and never claims physical safety or
physical effectiveness. It intentionally distinguishes the manufacturer-safe
range [100, 65535] W from the firmware's internal upper comparison 0x9FE98
(655000 W), models the immediate-handler versus runtime-builder P4/P5 and
limit mismatch, and exposes exact-versus-infeasible restoration classes.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import sys
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simulate_ds_passive as ds  # noqa: E402

MODEL_CONTRACT = "peak_shaving_offline_model_v1"
BOUNDARY_VALUES_W = (0, 50, 99, 100, 101, 110, 150, 200, 300, 400)
MANUFACTURER_SAFE_RANGE_W = (100, 65535)
FIRMWARE_INTERNAL_UPPER_W = 0x9FE98  # 655000
FIRMWARE_LIMIT_STATE_MAP = {0x20: 20000, 0x15: 15000, 0x10: 10000}
EVIDENCE_BOUNDARY = {
    "math": "deterministic calculation inside this offline model",
    "static": "transcribed from V120005/V112351 firmware disassembly",
    "reported": "inverter-reported persisted values, not calibrated",
    "physical": "not modelled; requires supervised physical commissioning",
}

THRESHOLD_1 = "peak_shaving_threshold_1_w"
THRESHOLD_2 = "peak_shaving_threshold_2_w"
DIRECTION_SEMANTICS = {
    THRESHOLD_1: {
        "register": "0x1130/2",
        "grid_direction": "import_purchase_buy",
        "battery_action": "discharge",
        "reconciliation": (
            "0x1130 is the grid import/purchase (buy) limit; excess import "
            "starts battery discharge. V1.41/V1.43 max grid import, the HYD "
            "manual maximum purchase power and the 2021 Discharge_Threshold "
            "battery-action name agree on this direction."),
    },
    THRESHOLD_2: {
        "register": "0x1132/2",
        "grid_direction": "export_sell",
        "battery_action": "charge",
        "reconciliation": (
            "0x1132 is the grid export/sell limit; excess export starts battery "
            "charge. V1.41/V1.43 max grid export and the 2021 Charge_Threshold "
            "battery-action name agree on this direction."),
    },
}


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def encode_thresholds(first_w: int, second_w: int) -> list[int]:
    """Encode two U32 high-word-first values into four 16-bit words."""
    for value in (first_w, second_w):
        if isinstance(value, bool) or not isinstance(value, int) or \
                not 0 <= value <= 0xFFFFFFFF:
            raise ValueError("threshold must be a U32 integer")
    return [
        (first_w >> 16) & 0xFFFF, first_w & 0xFFFF,
        (second_w >> 16) & 0xFFFF, second_w & 0xFFFF,
    ]


def decode_thresholds(words: list[int] | tuple[int, ...]) -> dict[str, int]:
    if not isinstance(words, (list, tuple)) or len(words) != 4:
        raise ValueError("Peak Shaving block requires four words")
    if any(isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 0xFFFF
           for w in words):
        raise ValueError("words must be 0..65535")
    return {
        THRESHOLD_1: (int(words[0]) << 16) | int(words[1]),
        THRESHOLD_2: (int(words[2]) << 16) | int(words[3]),
    }


def validate_firmware_write(variant: str, first_w: int,
                            second_w: int) -> dict[str, Any]:
    """Static ARM handler check at 0x23744 (V120) / 0x221C4 (V112).

    Both reject either value > 0x9FE98 with exception 3. V120 additionally
    rejects either value < 0x64 (100) with exception 3; V112 has no minimum
    check. The manufacturer-safe range is stricter than the internal upper
    comparison and remains the recommended UI/write range.
    """
    variant = "v112" if str(variant).lower() in ("v112", "v112351") else "v120"
    reject = None
    if first_w > FIRMWARE_INTERNAL_UPPER_W or second_w > FIRMWARE_INTERNAL_UPPER_W:
        reject = "exceeds_firmware_internal_655000_w"
    elif variant == "v120" and (first_w < 100 or second_w < 100):
        reject = "below_v120_handler_minimum_100_w"
    manufacturer_safe = all(
        MANUFACTURER_SAFE_RANGE_W[0] <= value <= MANUFACTURER_SAFE_RANGE_W[1]
        for value in (first_w, second_w))
    return {
        "variant": variant,
        "evidence_class": "static",
        "accepted_by_firmware_handler": reject is None,
        "exception_code": 3 if reject is not None else None,
        "reason": reject,
        "within_manufacturer_safe_range": manufacturer_safe,
        "active_per_documentation": manufacturer_safe,
        "words": encode_thresholds(first_w, second_w),
    }


@dataclass
class RuntimeState:
    """Minimal ARM runtime/NVM state for one synthetic device."""
    variant: str = "v120"
    ram_thresholds: tuple[int, int] = (0, 0)
    nvm_thresholds: tuple[int, int] = (0, 0)
    runtime_record: dict[str, Any] | None = None
    dirty: bool = False


def immediate_handler_write(state: RuntimeState, first_w: int, second_w: int,
                            *, limit_state_byte: int = 0x20,
                            ack: bool = True) -> dict[str, Any]:
    """Model the mode-independent immediate 0x1130/4 handler.

    Static sequence: validate address/width/range -> store RAM thresholds ->
    select fixed +/-20/15/10 kW limits by state byte -> populate runtime
    record/frame -> send -> on ACK failure return exception 4 without NVM
    persistence; on success persist both U32 values to redundant NVM. Unknown
    state bytes leave the stack limit values uninitialized in the inspected
    disassembly and are represented as ``None`` limits.
    """
    check = validate_firmware_write(state.variant, first_w, second_w)
    if not check["accepted_by_firmware_handler"]:
        return {
            "evidence_class": "static",
            "accepted": False,
            "exception_code": check["exception_code"],
            "reason": check["reason"],
            "state": asdict(state),
        }
    limit = FIRMWARE_LIMIT_STATE_MAP.get(int(limit_state_byte) & 0xFF)
    state.ram_thresholds = (first_w, second_w)
    frame = {
        # Bup=+limit, Blo=-limit, Gdes=0, P4=threshold2, P5=+threshold1
        "Bup": limit,
        "Blo": None if limit is None else -limit,
        "Gdes": 0,
        "P4": second_w,
        "P5": first_w,
    }
    state.runtime_record = dict(frame)
    if not ack:
        return {
            "evidence_class": "static",
            "accepted": False,
            "exception_code": 4,
            "reason": "downstream_ack_failure_ram_and_runtime_updated_nvm_not_persisted",
            "frame": frame,
            "ram_thresholds": list(state.ram_thresholds),
            "nvm_thresholds": list(state.nvm_thresholds),
            "manufacturer_safe": check["within_manufacturer_safe_range"],
            "state": asdict(state),
        }
    state.nvm_thresholds = (first_w, second_w)
    return {
        "evidence_class": "static",
        "accepted": True,
        "exception_code": None,
        "frame": frame,
        "immediate_vs_runtime": {
            "immediate_p5_positive_threshold1": True,
            "fixed_symmetric_limit_w": limit,
            "unknown_state_byte_uninitialized_limits": limit is None,
        },
        "ram_thresholds": list(state.ram_thresholds),
        "nvm_thresholds": list(state.nvm_thresholds),
        "manufacturer_safe": check["within_manufacturer_safe_range"],
        "state": asdict(state),
    }


def pmax_from_model(base_w: int, voltage_word: int,
                    nominal_voltage: int = 230) -> int:
    """Static Pmax helper (V120 0x4875C / V112 0x46534).

    Reads base value and a voltage-like halfword at base table +0x30. If the
    word is below 0x6A4 (1700), returns truncating (base/10)*word/230; else
    returns the base value unchanged. Physical voltage identity/unit is not
    established here, so this is an arithmetic/static model only.
    """
    base = int(base_w)
    word = int(voltage_word)
    if word >= 0x6A4:
        return base
    scaled = (base // 10) * word
    return int(scaled / nominal_voltage) if scaled >= 0 else -int((-scaled) / nominal_voltage)


def runtime_mode4_builder(state: RuntimeState, *, model_base_w: int = 15000,
                          voltage_word: int = 2300) -> dict[str, Any]:
    """Model mode-4 handler runtime builder (V120 0x2D850 / V112 0x2C9E8).

    Reads stored RAM thresholds, computes Pmax, writes Bup=+Pmax, Blo=-Pmax,
    Gdes=0, and updates P4=+threshold2 / P5=-threshold1 only when changed,
    setting the dirty byte when either P4/P5 changed. P4/P5 production uses
    the corrected negative P5 sign, unlike the immediate handler frame.
    """
    pmax = pmax_from_model(model_base_w, voltage_word)
    first_w, second_w = state.ram_thresholds
    previous = state.runtime_record or {}
    new_record = {
        "Bup": pmax,
        "Blo": -pmax,
        "Gdes": 0,
        "P4": previous.get("P4", 0),
        "P5": previous.get("P5", 0),
    }
    changed_p4 = new_record["P4"] != second_w
    changed_p5 = new_record["P5"] != -first_w
    if changed_p4:
        new_record["P4"] = second_w
    if changed_p5:
        new_record["P5"] = -first_w
    state.runtime_record = dict(new_record)
    if changed_p4 or changed_p5:
        state.dirty = True
    return {
        "evidence_class": "static",
        "variant": state.variant,
        "pmax_w": pmax,
        "frame": new_record,
        "dirty": state.dirty,
        "p4_changed": changed_p4,
        "p5_changed": changed_p5,
        "runtime_p5_is_negative_threshold1": new_record["P5"] == -first_w,
    }


def runtime_dispatch_send(state: RuntimeState) -> dict[str, Any]:
    """Mode dispatcher sends B2/00 only when dirty byte == 1."""
    sent = bool(state.dirty)
    if sent:
        state.dirty = False
    return {
        "evidence_class": "static",
        "sent": sent,
        "frame": dict(state.runtime_record or {}),
        "note": "dispatcher sends B2/00 only when dirty flag is 1",
    }


def mode0_restore(state: RuntimeState) -> dict[str, Any]:
    """Mode 0 handler clears runtime P4/P5 only; NVM thresholds persist."""
    before = dict(state.runtime_record or {})
    record = dict(state.runtime_record or {"Bup": 0, "Blo": 0, "Gdes": 0, "P4": 0, "P5": 0})
    if record.get("P4", 0) != 0 or record.get("P5", 0) != 0:
        record["P4"] = 0
        record["P5"] = 0
        record["Gdes"] = 0
        state.dirty = True
    state.runtime_record = record
    return {
        "evidence_class": "static",
        "before": before,
        "after": dict(record),
        "dirty": state.dirty,
        "ram_thresholds_preserved": list(state.ram_thresholds),
        "nvm_thresholds_preserved": list(state.nvm_thresholds),
        "note": "mode 0 clears runtime P4/P5 and does not restore/clear stored thresholds",
    }


def classify_restoration(variant: str, original: tuple[int, int],
                         *, thresholds_changed: bool = True,
                         persistent_configuration_accepted: bool = False
                         ) -> dict[str, Any]:
    """Classify restoration A/B/C without ever promoting B/C to exact.

    A: exact mode+thresholds restorable (original values within the documented
       writable range and handler accepts them).
    B: mode can be restored only; accepted persistent threshold change remains
       (never exact).
    C: exact restoration not established without an explicit classification-B
       persistent-configuration acceptance (e.g. V120 rejects observed 0/0; or
       V112 zero semantics/range conflict makes exactness unproven).
    """
    variant = "v112" if str(variant).lower() in ("v112", "v112351") else "v120"
    original_in_range = all(
        MANUFACTURER_SAFE_RANGE_W[0] <= value <= MANUFACTURER_SAFE_RANGE_W[1]
        for value in original)
    check = validate_firmware_write(variant, original[0], original[1])
    if not thresholds_changed:
        exact = bool(original_in_range or original == (0, 0))
        return {
            "evidence_class": "static",
            "classification": "A" if exact else "C",
            "exact_mode_and_thresholds": exact,
            "mode_restore_exact": True,
            "thresholds_unchanged": True,
            "explanation": (
                "No threshold write occurred; restoring the original mode is "
                "exact and stored thresholds are unchanged."
                if exact else "Original mode/threshold state is not established."),
        }
    if original_in_range and check["accepted_by_firmware_handler"]:
        return {
            "evidence_class": "static",
            "classification": "A",
            "exact_mode_and_thresholds": True,
            "mode_restore_exact": True,
            "threshold_restore_exact": True,
            "note": "requires restoring original mode before exact threshold block",
        }
    accepted = bool(persistent_configuration_accepted)
    if variant == "v120":
        # V120 cannot write either observed 0 below 100 W; mode-only restore
        # leaves the persistent NVM threshold change -> never exact.
        return {
            "evidence_class": "static",
            "classification": "B" if accepted else "C",
            "exact_mode_and_thresholds": False,
            "mode_restore_only_classification": "B",
            "mode_restore_exact": True,
            "threshold_restore_exact": False,
            "persistent_configuration_accepted": accepted,
            "threshold_restoration_performed": False,
            "retains_configured_thresholds": bool(accepted),
            "original_values_preserved": True,
            "explanation": (
                "V120 handler rejects original threshold(s) below 100 W; mode "
                "restoration leaves persistent NVM threshold changes (B, not "
                "exact) and full exact restoration is not established (C)."
                + (" Persistent configuration accepted under classification B: "
                   "restore original mode only and retain configured thresholds."
                   if accepted else "")),
        }
    return {
        "evidence_class": "static",
        "classification": "B" if accepted else "C",
        "exact_mode_and_thresholds": False,
        "mode_restore_only_classification": "B",
        "mode_restore_exact": True,
        "threshold_restore_exact": False,
        "persistent_configuration_accepted": accepted,
        "threshold_restoration_performed": False,
        "retains_configured_thresholds": bool(accepted),
        "original_values_preserved": True,
        "explanation": (
            "V112 accepts zero syntactically but zero semantics conflict with "
            "the documented active range [100,65535] W and persistence; exact "
            "restoration is not established (C), never exact."
            + (" Persistent configuration accepted under classification B: "
               "restore original mode only and retain configured thresholds."
               if accepted else "")),
    }


def simulate_regulation(variant: str, first_w: int, second_w: int, *,
                        grid_feedback_w: float, passes: int = 800,
                        measure_input: Mapping[str, float] | None = None,
                        flags: Mapping[str, Any] | None = None,
                        frame_source: str = "immediate") -> dict[str, Any]:
    """Run the verified DS regulation model with the immediate frame values.

    Uses the immediate handler P4=threshold2 / P5=+threshold1 frame semantics
    (Bup/Blo fixed limits) so the strict >100/<-100 branches and V120/V112
    dwell differences can be compared. ``grid_feedback_w`` feeds synthetic
    input y with x=0,c=0,b=0 so the filtered r1 has the requested sign.
    """
    variant = "v112" if str(variant).lower() in ("v112", "v112351") else "v120"
    limit = FIRMWARE_LIMIT_STATE_MAP[0x20]
    s = ds.State()
    handler = ds.handler_v120 if variant == "v120" else ds.handler_v112
    reg = ds.reg_v120 if variant == "v120" else ds.reg_v112
    p5 = -first_w if frame_source == "runtime" else first_w
    handler(s, limit, -limit, 0, second_w, p5, flag=1)
    inp = ds.RegInput(
        x=float((measure_input or {}).get("x", 0.0)),
        y=float((measure_input or {}).get("y", grid_feedback_w)),
        z=float((measure_input or {}).get("z", 0.0)),
        w=float((measure_input or {}).get("w", 0.0)),
        b=float((measure_input or {}).get("b", 0.0)),
        c=float((measure_input or {}).get("c", 0.0)),
        en=int((measure_input or {}).get("en", 1)),
        count=int((measure_input or {}).get("count", 1)),
    )
    initial_z = s.z
    first_z_change = None
    for index in range(1, passes + 1):
        reg(s, inp, dict(flags or {}))
        if first_z_change is None and s.z != initial_z:
            first_z_change = index
    return {
        "evidence_class": "static",
        "variant": variant,
        "p4": s.p4,
        "p5": s.p5,
        "strict_p4_gt_100": bool(s.p4 > 100.0),
        "strict_p5_lt_minus100": bool(s.p5 < -100.0),
        "first_z_change_pass": first_z_change,
        "final_z_w": round(s.z, 6),
        "final_f30_or_f2c": round(s.f30 if variant == "v120" else s.f2c, 6),
        "final_f26_mode_flag": int(s.f26),
        "passes": passes,
        "frame_source": frame_source,
        "note": ("V120 requires >600 passes for both target branches; V112 "
                 "applies the positive-r1/P4>100 branch immediately and "
                 "requires >600 passes for the negative-r1/P5<-100 branch"),
    }


def battery_tracking(import_limit_w: float, load_w: float, pv_w: float,
                     battery_max_discharge_w: float,
                     battery_max_charge_w: float = 0.0) -> dict[str, Any]:
    """Simple math objective check (not a physical inverter model).

    The documented Peak Shaving feature aims to cap grid purchase by battery
    discharge when load exceeds the configured maximum. This synthetic check
    distinguishes exact feasibility from saturated/infeasible objectives.
    """
    net_load = float(load_w) - float(pv_w)
    desired_import = min(max(net_load, 0.0), max(0.0, float(import_limit_w)))
    required_discharge = max(0.0, net_load - max(0.0, float(import_limit_w)))
    delivered = min(required_discharge, max(0.0, float(battery_max_discharge_w)))
    achieved_import = max(0.0, net_load - delivered)
    feasible = required_discharge <= max(0.0, float(battery_max_discharge_w)) + 1e-9
    if net_load <= 0:
        classification = "no_grid_import_no_discharge_needed"
    elif not feasible:
        classification = "infeasible_saturates_at_battery_limit"
    elif required_discharge == 0:
        classification = "exact_import_below_or_at_limit"
    else:
        classification = "exact_discharge_bounded_by_limit"
    return {
        "evidence_class": "math",
        "import_limit_w": float(import_limit_w),
        "load_w": float(load_w),
        "pv_w": float(pv_w),
        "net_load_w": net_load,
        "required_discharge_w": required_discharge,
        "delivered_discharge_w": delivered,
        "achieved_import_w": achieved_import,
        "battery_max_discharge_w": float(battery_max_discharge_w),
        "feasible": feasible,
        "classification": classification,
        "residual_above_limit_w": max(0.0, achieved_import - max(0.0, float(import_limit_w))),
        "saturated": bool(not feasible),
    }


def boundary_sweep() -> list[dict[str, Any]]:
    rows = []
    for value in BOUNDARY_VALUES_W:
        # Sweep each threshold position with the other fixed at 200 W.
        rows.append({
            "threshold_1_alone_w": value,
            "threshold_2_w": 200,
            "v120_check": validate_firmware_write("v120", value, 200),
            "v112_check": validate_firmware_write("v112", value, 200),
        })
        rows.append({
            "threshold_1_w": 200,
            "threshold_2_alone_w": value,
            "v120_check": validate_firmware_write("v120", 200, value),
            "v112_check": validate_firmware_write("v112", 200, value),
        })
    return rows


def immediate_vs_runtime_demo() -> dict[str, Any]:
    state = RuntimeState(variant="v120")
    immediate = immediate_handler_write(state, 100, 200,
                                       limit_state_byte=0x20, ack=True)
    immediate_frame = immediate["frame"]
    mode4 = runtime_mode4_builder(state, model_base_w=15000,
                                  voltage_word=2300)
    runtime_frame = mode4["frame"]
    return {
        "evidence_class": "static",
        "immediate_frame": immediate_frame,
        "runtime_mode4_frame": runtime_frame,
        "p5_sign_conflict": {
            "immediate_p5": immediate_frame["P5"],
            "runtime_p5": runtime_frame["P5"],
            "conflict": immediate_frame["P5"] != runtime_frame["P5"],
        },
        "limits": {
            "immediate_fixed_limit_w": immediate_frame["Bup"],
            "runtime_pmax_w": runtime_frame["Bup"],
        },
        "ordering": [
            "verify mode 0 Self-use",
            "write all four threshold words atomically",
            "verify immediate readback",
            "enter mode 4 -> runtime builder sets P5=-threshold1 and Pmax limits",
            "do not write thresholds while mode 4 is active",
            "restore original mode before restoring thresholds",
        ],
    }


def commissioning_verification_plan() -> dict[str, Any]:
    """Ordered supervised commissioning plan with explicit physical unknowns.

    The plan is advisory/offline only. It never grants write authority; the
    physical items remain unestablished until an authorized supervised test.
    """
    return {
        "evidence_class": "static",
        "direction_semantics": {
            key: dict(value) for key, value in DIRECTION_SEMANTICS.items()},
        "required_sequence": [
            "confirm fresh grid-connected Self-use mode 0 and no active/unknown faults",
            "confirm BMS protection clear and required electrical telemetry fresh",
            "write complete atomic 0x1130/4 import/export block once",
            "verify ACK and immediate readback of all four words",
            "only then enter Peak Shaving mode 4 under supervised observation",
            "restore original operating mode only; retain configured thresholds (class B)",
            "do not write original [0,0] back because exact restoration is not established",
        ],
        "transient_questions_requiring_physical_verification": [
            "V120 positive-P4 branch needs >600 passes and negative-P5 branch >600 passes; V112 positive branch is immediate and negative >600",
            "actual import/export limit direction and response under real grid/battery power",
            "startup/step transient overshoot, settle time and phase asymmetry with delta capacitors",
            "interaction between immediate handler frame (+P5/fixed limits) and mode-4 runtime frame (-P5/Pmax)",
            "BMS charge/discharge transitions and protection/alarm reaction under real load",
            "acknowledgement/readback timing and behavior on slow or failed serial ACK",
        ],
        "physical_claim": "none; requires separately authorized supervised test",
    }


def restoration_demo() -> dict[str, Any]:
    valid = classify_restoration("v120", (500, 600))
    v120_zero = classify_restoration("v120", (0, 0))
    v112_zero = classify_restoration("v112", (0, 0))
    unchanged = classify_restoration("v120", (0, 0), thresholds_changed=False)
    accepted_v120_zero = classify_restoration(
        "v120", (0, 0), persistent_configuration_accepted=True)
    accepted_v112_zero = classify_restoration(
        "v112", (0, 0), persistent_configuration_accepted=True)
    accepted_valid = classify_restoration(
        "v120", (500, 600), persistent_configuration_accepted=True)
    return {
        "evidence_class": "static",
        "valid_original": valid,
        "v120_observed_zero": v120_zero,
        "v112_observed_zero": v112_zero,
        "unchanged_zero_mode_restore": unchanged,
        "accepted_v120_zero": accepted_v120_zero,
        "accepted_v112_zero": accepted_v112_zero,
        "accepted_valid_original": accepted_valid,
        "direction_semantics": {
            key: dict(value) for key, value in DIRECTION_SEMANTICS.items()},
        "commissioning_verification_plan": commissioning_verification_plan(),
    }


# Static LCD editor trace (§9.29). File offsets map to runtime addresses at
# file + 0x8000; these addresses were independently verified in both builds.
LCD_EDITOR_ADDRESSES = {
    "V120005": {
        "editor_init_runtime": 0x1A43C,
        "editor_init_file": 0x1243C,
        "field1_setup_runtime": 0x1BE8C,
        "field1_setup_file": 0x13E8C,
        "field2_setup_runtime": 0x1BF00,
        "field2_setup_file": 0x13F00,
        "input_callback_runtime": 0x1BE44,
        "input_callback_file": 0x13E44,
        "confirm_callback_runtime": 0x1A390,
        "confirm_callback_file": 0x12390,
        "mode_save_dispatcher_runtime": 0x167F8,
        "mode_save_dispatcher_file": 0x0E7F8,
    },
    "V112351": {
        "editor_init_runtime": 0x19DE8,
        "editor_init_file": 0x11DE8,
        "field1_setup_runtime": 0x1B8F0,
        "field1_setup_file": 0x138F0,
        "field2_setup_runtime": 0x1B960,
        "field2_setup_file": 0x13960,
        "input_callback_runtime": 0x1B8A4,
        "input_callback_file": 0x138A4,
        "confirm_callback_runtime": 0x19D3C,
        "confirm_callback_file": 0x11D3C,
        "mode_save_dispatcher_runtime": 0x169A0,
        "mode_save_dispatcher_file": 0x0E9A0,
    },
}


def _lcd_kw_text(watts: int) -> str:
    """Format stored watts as the LCD's fixed XXX.X kW text (100 W steps)."""
    tenths_kw = int(watts) // 100
    return f"{tenths_kw // 10:03d}.{tenths_kw % 10:01d} kW"


@dataclass
class LcdEditorState:
    """Synthetic LCD editor buffer: two power values in 0.1 kW input steps."""
    variant: str = "v120"
    editor_watts: tuple[int, int] = (0, 0)
    selected_field: int = 0
    mode: int = 0


def lcd_editor_open(state: RuntimeState, *,
                    variant: str | None = None) -> dict[str, Any]:
    """Model LCD editor initialization in V120 0x1A43C / V112 0x19DE8.

    The firmware copies stored threshold1 (RAM 0x20001084 / 0x04000080) into
    editor buffer word 0 and unconditionally writes 100 W into buffer word 1.
    No RAM threshold or NVM value is changed merely by opening the editor.
    """
    variant = ("v112" if str(variant or state.variant).lower()
               in ("v112", "v112351") else "v120")
    stored_first, _stored_second = state.ram_thresholds
    editor = LcdEditorState(variant=variant,
                            editor_watts=(int(stored_first), 100),
                            selected_field=0, mode=0)
    return {
        "evidence_class": "static",
        "addresses": LCD_EDITOR_ADDRESSES[
            "V112351" if variant == "v112" else "V120005"],
        "stored_ram_before": list(state.ram_thresholds),
        "stored_nvm_before": list(state.nvm_thresholds),
        "editor": asdict(editor),
        "display_kw": [editor.editor_watts[0] / 1000.0,
                       editor.editor_watts[1] / 1000.0],
        "display_texts": [
            _lcd_kw_text(editor.editor_watts[0]),
            _lcd_kw_text(editor.editor_watts[1]),
        ],
        "stored_ram_unchanged": True,
        "stored_nvm_unchanged": True,
        "note": ("Opening the editor displays 0.1 kW for the second field "
                 "when both stored thresholds are 0 W, but nothing is persisted "
                 "until confirmation."),
    }


def lcd_editor_input(editor: LcdEditorState, field_index: int,
                     displayed_0_1_kw: int) -> dict[str, Any]:
    """Model LCD input callback ×100 conversion (V120 0x1BE44 / V112 0x1B8A4).

    The input widget displays value/100 and the callback multiplies the
    entered 0.1 kW step value by 100 W into the selected edit-buffer word.
    """
    index = int(field_index)
    units = int(displayed_0_1_kw)
    if index not in (0, 1):
        raise ValueError("field_index must be 0 or 1")
    if isinstance(displayed_0_1_kw, bool) or units < 0:
        raise ValueError("displayed value must be a non-negative integer 0.1 kW step")
    watts = units * 100
    words = list(editor.editor_watts)
    words[index] = watts
    editor.editor_watts = (words[0], words[1])
    editor.selected_field = index
    return {
        "evidence_class": "static",
        "entered_0_1_kw": units,
        "stored_editor_watts": watts,
        "resolution_w": 100,
        "editor": asdict(editor),
        "display_kw": [words[0] / 1000.0, words[1] / 1000.0],
        "display_texts": [_lcd_kw_text(words[0]), _lcd_kw_text(words[1])],
    }


def lcd_editor_confirm(state: RuntimeState, editor: LcdEditorState, *,
                       ack: bool = True) -> dict[str, Any]:
    """Model LCD confirmation (V120 0x1A390 / V112 0x19D3C).

    On confirmation the editor copies both buffer words into threshold RAM
    and calls the shared mode-apply/save dispatcher with mode 4 (V120 0x167F8
    / V112 0x169A0). That dispatcher persists the eight threshold bytes to NVM
    0xB30/0x2B30, records mode 4, and invokes the mode activation helper.
    This path is distinct from the Modbus immediate 0x1130/4 handler frame.
    """
    if not ack:
        return {
            "evidence_class": "static",
            "accepted": False,
            "reason": "confirmation_ack_failure",
            "state": asdict(state),
            "editor": asdict(editor),
        }
    state.ram_thresholds = tuple(editor.editor_watts)
    state.nvm_thresholds = tuple(editor.editor_watts)
    state.variant = editor.variant or state.variant
    editor.mode = 4
    return {
        "evidence_class": "static",
        "accepted": True,
        "mode": 4,
        "ram_thresholds": list(state.ram_thresholds),
        "nvm_thresholds": list(state.nvm_thresholds),
        "editor": asdict(editor),
        "persisted_nvm_addresses": [0x0B30, 0x2B30],
        "uses_modbus_immediate_handler": False,
        "note": ("Confirmation persists both edited values (including the "
                 "editor's seeded 100 W value if untouched) and selects mode 4."),
    }


def lcd_behavior_demo() -> dict[str, Any]:
    """Reproduce the 2026-12-19 photo discrepancy with synthetic 0/0 state."""
    state = RuntimeState(variant="v120", ram_thresholds=(0, 0),
                         nvm_thresholds=(0, 0))
    opened = lcd_editor_open(state)
    editor = LcdEditorState(**opened["editor"])
    # Untouched confirmation persists [0, 100] even if operator only entered
    # the menu and confirmed without editing the second field.
    edited = lcd_editor_input(editor, 0, 5)  # first field 0.5 kW = 500 W
    confirmed = lcd_editor_confirm(state, editor)
    after_restore = classify_restoration("v120", (0, 0))
    mode_only = {
        "mode": 0,
        "ram_thresholds": list(state.ram_thresholds),
        "nvm_thresholds": list(state.nvm_thresholds),
        "persistent_thresholds_preserved": list(state.nvm_thresholds) == [500, 100],
    }
    return {
        "evidence_class": "static",
        "lcd_editor": opened,
        "edited": edited,
        "confirmed": confirmed,
        "restoration_after_lcd_confirm": after_restore,
        "mode_only_return_to_self_use": mode_only,
    }


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--json" in argv:
        payload = {
            "contract": MODEL_CONTRACT,
            "evidence_boundary": EVIDENCE_BOUNDARY,
            "boundary_sweep": boundary_sweep(),
            "immediate_vs_runtime": immediate_vs_runtime_demo(),
            "restoration": restoration_demo(),
            "lcd_editor": lcd_behavior_demo(),
            "regulation_boundaries": {
                "v120_p4_100_positive": simulate_regulation(
                    "v120", 200, 100, grid_feedback_w=300, passes=700),
                "v120_p4_101_positive": simulate_regulation(
                    "v120", 200, 101, grid_feedback_w=300, passes=700),
                "v120_p5_100_negative": simulate_regulation(
                    "v120", 100, 200, grid_feedback_w=-300, passes=700,
                    frame_source="runtime"),
                "v120_p5_101_negative": simulate_regulation(
                    "v120", 101, 200, grid_feedback_w=-300, passes=700,
                    frame_source="runtime"),
                "v112_p4_100_positive": simulate_regulation(
                    "v112", 200, 100, grid_feedback_w=300, passes=10),
                "v112_p4_101_positive": simulate_regulation(
                    "v112", 200, 101, grid_feedback_w=300, passes=10),
                "v112_p5_100_negative": simulate_regulation(
                    "v112", 100, 200, grid_feedback_w=-300, passes=700,
                    frame_source="runtime"),
                "v112_p5_101_negative": simulate_regulation(
                    "v112", 101, 200, grid_feedback_w=-300, passes=700,
                    frame_source="runtime"),
            },
            "objectives": {
                "exact": battery_tracking(100, 300, 0, 500),
                "saturated": battery_tracking(50, 1500, 0, 200),
            },
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    print("Offline Peak Shaving simulator (research only; no physical claims)")
    print(json.dumps(immediate_vs_runtime_demo(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
