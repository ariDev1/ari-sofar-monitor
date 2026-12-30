"""Fixed, reviewed FC03 shadow read plan and conservative decoders.

Every address below is an existing reviewed read interval from the project's
diagnostics/control-readiness evidence.  The plan is read-only by construction:
it has no write function code, no register-write definition, no selector and no
scan.  Missing, unsupported or stale evidence stays explicitly missing.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..decoder import decode_words
from ..faults import decode_fault_words
from ..control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    bms_firmware_profile,
    interpret_bms_low_temperature_indication,
)

MODE_LABELS = {
    0: "self_consumption",
    1: "time_of_use_tariff",
    2: "timed_charge_discharge",
    3: "passive",
    4: "peak_shaving",
}
TIMEOUT_ACTION_LABELS = {
    0: "force_standby",
    1: "restore_previous_energy_storage_mode",
}


@dataclass(frozen=True)
class MaskSpec:
    name: str
    address: int
    count: int
    description: str


@dataclass(frozen=True)
class BlockSpec:
    name: str
    address: int
    count: int
    kind: str
    mask_name: str | None
    description: str
    required_for_configuration: bool = False
    allow_partial_mask: bool = False


MASK_ORDER = (
    "realtime_sysinfo_mask", "battery_totals_mask", "bms_system_mask",
    "remote_control_mask", "remote3_mask",
)

MASK_SPECS: dict[str, MaskSpec] = {
    "realtime_sysinfo_mask": MaskSpec(
        "realtime_sysinfo_mask", 0x0400, 4,
        "Realtime sysinfo capability mask (0x0400-0x043F)"),
    "battery_totals_mask": MaskSpec(
        "battery_totals_mask", 0x0640, 4,
        "Battery totals/limits capability mask (0x0640-0x067F)"),
    "bms_system_mask": MaskSpec(
        "bms_system_mask", 0x9000, 4,
        "BMS system capability mask (0x9000-0x903F)"),
    "remote_control_mask": MaskSpec(
        "remote_control_mask", 0x1100, 4,
        "Remote control capability mask (0x1100-0x113F)"),
    "remote3_mask": MaskSpec(
        "remote3_mask", 0x1180, 4,
        "Remote3 Passive capability mask (0x1180-0x11BF)"),
}

# Follow-up order is intentional and fixed.  Masks are cached and refreshed
# separately at the lower mask cadence.
BLOCK_ORDER = (
    "energy_storage_mode", "operating_state", "battery_status",
    "passive_timeout_action", "passive_schedule", "fault_words_1_18",
    "fault_words_19_30", "bms_realtime", "bms_alarms", "bms_version",
    "battery_current_limits",
)

BLOCK_SPECS: dict[str, BlockSpec] = {
    "energy_storage_mode": BlockSpec(
        "energy_storage_mode", 0x1110, 1, "mode", "remote_control_mask",
        "Energy storage mode 0x1110/1", required_for_configuration=True),
    "operating_state": BlockSpec(
        "operating_state", 0x0404, 1, "operating_state",
        "realtime_sysinfo_mask", "Inverter operating state 0x0404/1"),
    "battery_status": BlockSpec(
        "battery_status", 0x0604, 6, "battery", None,
        "Battery voltage/current/power/temperature/SOC/SOH 0x0604/6"),
    "passive_timeout_action": BlockSpec(
        "passive_timeout_action", 0x1184, 2, "timeout_action",
        "remote3_mask", "Passive timeout and timeout action 0x1184/2",
        required_for_configuration=True),
    "passive_schedule": BlockSpec(
        "passive_schedule", 0x1187, 6, "schedule", "remote3_mask",
        "Passive Gdes/Blo/Bup high-word-first I32 0x1187/6",
        required_for_configuration=True),
    "fault_words_1_18": BlockSpec(
        "fault_words_1_18", 0x0405, 18, "fault", "realtime_sysinfo_mask",
        "Inverter fault words 1-18 0x0405/18", allow_partial_mask=True),
    "fault_words_19_30": BlockSpec(
        "fault_words_19_30", 0x0432, 12, "fault", "realtime_sysinfo_mask",
        "Inverter fault words 19-30 0x0432/12", allow_partial_mask=True),
    "bms_realtime": BlockSpec(
        "bms_realtime", 0x900E, 8, "bms_realtime", "bms_system_mask",
        "BMS realtime SOC/SOH/protection words 0x900E/8"),
    "bms_alarms": BlockSpec(
        "bms_alarms", 0x9016, 2, "bms_alarms", "bms_system_mask",
        "BMS alarm words 0x9016/2 (bit 12 / combined U32 bit 28 = "
        "Battery low-temperature charging indication; other bit meanings "
        "unresolved)"),
    "bms_version": BlockSpec(
        "bms_version", 0x900B, 1, "bms_version", "bms_system_mask",
        "BMS firmware version 0x900B/1 (raw code; inferred "
        "10033->V010033 / 10012->V010012 archive mapping)"),
    "battery_current_limits": BlockSpec(
        "battery_current_limits", 0x0644, 2, "battery_limits",
        "battery_totals_mask",
        "Inverter-held battery charge/discharge current limits 0x0644/2"),
}

# Reviewed supported prefix of the 18-word fault block when the capability
# mask declares only 0x0405..0x0410 supported (0x0411..0x0416 absent).  This
# is published in the shared acquisition snapshot so fault-word coverage does
# not depend on an on-demand read (which is unavailable while local
# acquisition is paused for a manual physical command).
PARTIAL_FAULT_1_18_SPEC = BlockSpec(
    "fault_words_1_18_0405", 0x0405, 12, "fault",
    "realtime_sysinfo_mask",
    "Supported 12-word prefix of inverter fault words 1-18 0x0405/12",
    allow_partial_mask=True)

CONFIG_BLOCKS = tuple(name for name in BLOCK_ORDER
                      if BLOCK_SPECS[name].required_for_configuration)
SAFETY_BLOCKS = tuple(name for name in BLOCK_ORDER
                      if name not in CONFIG_BLOCKS)


def mask_words_valid(words: Any) -> bool:
    return (isinstance(words, list) and len(words) == 4 and
            all(isinstance(word, int) and not isinstance(word, bool) and
                0 <= word <= 0xFFFF for word in words))


def mask_self_bits_set(words: list[int], base: int) -> bool:
    if not mask_words_valid(words):
        return False
    value = sum(word << (16 * (3 - index))
                for index, word in enumerate(words))
    return all(bool((value >> offset) & 1) for offset in range(4))


def mask_supports_address(words: list[int], base: int, address: int) -> bool:
    offset = address - base
    if not mask_words_valid(words) or not 0 <= offset < 64:
        return False
    value = sum(word << (16 * (3 - index))
                for index, word in enumerate(words))
    return bool((value >> offset) & 1)


def supported_runs(spec: BlockSpec, mask_words: list[int],
                   mask_base: int) -> tuple[tuple[int, int], ...]:
    runs: list[tuple[int, int]] = []
    current: list[int] | None = None
    for offset in range(spec.count):
        address = spec.address + offset
        supported = mask_supports_address(mask_words, mask_base, address)
        if supported:
            if current is None:
                current = [address, 0]
            current[1] += 1
        elif current is not None:
            runs.append((current[0], current[1]))
            current = None
    if current is not None:
        runs.append((current[0], current[1]))
    return tuple(runs)


def full_block_supported(spec: BlockSpec, mask_words: list[int],
                         mask_base: int) -> bool:
    return all(mask_supports_address(mask_words, mask_base,
                                     spec.address + offset)
               for offset in range(spec.count))


def _uint16(words: list[int], offset: int) -> int:
    return decode_words([words[offset]], "U16", 1)


def _int16(words: list[int], offset: int) -> int:
    return decode_words([words[offset]], "I16", 1)


def _i32_high_first(words: list[int], offset: int) -> int:
    return decode_words(words[offset:offset + 2], "I32", 1, "high_first")


def decode_block(spec: BlockSpec, raw: Any) -> dict[str, Any]:
    """Decode exact raw words; raises ValueError on malformed/insufficient words."""
    if spec.kind == "fault":
        if isinstance(raw, list):
            if len(raw) != spec.count or any(
                    isinstance(word, bool) or not isinstance(word, int) or
                    not 0 <= word <= 0xFFFF for word in raw):
                raise ValueError(
                    f"{spec.name} requires exactly {spec.count} valid words")
            words_by_address = {
                spec.address + offset: word
                for offset, word in enumerate(raw)
            }
        elif isinstance(raw, Mapping):
            words_by_address = {}
            for key, value in raw.items():
                address = int(key)
                if isinstance(value, bool) or not isinstance(value, int) or \
                        not 0 <= value <= 0xFFFF:
                    raise ValueError("invalid fault word")
                words_by_address[address] = value
        else:
            raise ValueError("fault evidence requires raw words by address")
        if not words_by_address:
            raise ValueError("fault evidence has no supported words")
        payload = decode_fault_words(words_by_address)
        return {
            "available_word_count": len(words_by_address),
            "expected_word_count": spec.count,
            "active_faults": payload["active"],
            "unknown_active": payload["unknown_active"],
            "active_count": len(payload["active"]),
            "unknown_active_count": len(payload["unknown_active"]),
            "inactive_documented": payload["inactive_documented"],
            "fault_map_version": payload["map_version"],
            "semantics_verified": False,
        }
    if not isinstance(raw, list) or len(raw) != spec.count or any(
            isinstance(word, bool) or not isinstance(word, int) or
            not 0 <= word <= 0xFFFF for word in raw):
        raise ValueError(f"{spec.name} requires exactly {spec.count} valid words")

    if spec.kind == "mode":
        value = _uint16(raw, 0)
        return {"mode": value,
                "mode_label": MODE_LABELS.get(value, "unknown_enumeration"),
                "semantics_verified_enum": value in MODE_LABELS}
    if spec.kind == "operating_state":
        return {"operating_state": _uint16(raw, 0)}
    if spec.kind == "battery":
        return {
            "voltage_v": decode_words([raw[0]], "U16", 0.1),
            "current_a": decode_words([raw[1]], "I16", 0.01),
            "power_w": decode_words([raw[2]], "I16", 10),
            "temperature_c": _int16(raw, 3),
            "soc_pct": _uint16(raw, 4),
            "soh_pct": _uint16(raw, 5),
            "sign_status": "unvalidated_preserved",
        }
    if spec.kind == "timeout_action":
        timeout = _uint16(raw, 0)
        action = _uint16(raw, 1)
        return {
            "timeout_s": timeout,
            "timeout_action": action,
            "timeout_action_label": TIMEOUT_ACTION_LABELS.get(
                action, "unknown_enumeration"),
        }
    if spec.kind == "schedule":
        return {
            "gdes_w": _i32_high_first(raw, 0),
            "blo_w": _i32_high_first(raw, 2),
            "bup_w": _i32_high_first(raw, 4),
            "word_order": "high_first",
        }
    if spec.kind == "bms_realtime":
        return {
            "capacity_pct": _uint16(raw, 0),
            "total_voltage_v": decode_words([raw[1]], "U16", 0.1),
            "total_current_a": decode_words([raw[2]], "I16", 0.1),
            "cell_average_temperature_c": decode_words([raw[3]], "U16", 0.1),
            "soc_pct": _uint16(raw, 4),
            "soh_pct": _uint16(raw, 5),
            "protection_0_raw": _uint16(raw, 6),
            "protection_1_raw": _uint16(raw, 7),
            "protection_nonzero": bool(_uint16(raw, 6) or _uint16(raw, 7)),
            "semantics_verified": False,
        }
    if spec.kind == "bms_alarms":
        value = decode_words(raw, "U32", 1, "high_first")
        interpretation = interpret_bms_low_temperature_indication(raw)
        return {
            "alarms_raw": value,
            "nonzero": bool(value),
            "bit_meanings_verified": False,
            "low_temperature_charging": interpretation,
            "low_temperature_charging_message": (
                BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE
                if interpretation["flag_set"] else None),
            "other_bit_meanings_status": "unresolved",
        }
    if spec.kind == "bms_version":
        raw_code = _uint16(raw, 0)
        return {
            "raw_version_code": raw_code,
            "firmware": bms_firmware_profile(raw_code),
        }
    if spec.kind == "battery_limits":
        return {
            "charge_current_limit_a": decode_words([raw[0]], "U16", 0.01),
            "discharge_current_limit_a": decode_words([raw[1]], "U16", 0.01),
            "semantics_verified": False,
            "dynamic_bms_limit_verified": False,
        }
    raise ValueError(f"Unknown block kind {spec.kind!r}")
