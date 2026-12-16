"""Reviewed Passive Mode register semantics and strict write allowlists.

This module documents register evidence; it contains no transport and no
physical write method.  Manufacturer RW documentation is not application write
permission.  Write function code 16 is proposed from multi-word grouping
notes/community corroboration, but the inspected manufacturer sources do not
explicitly state the write function code, so all write plans remain
non-executable in Phase 4.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ari_sofar.ems.models import I32_MAX, I32_MIN

REMOTE1_MASK_ADDRESS = 0x1100
REMOTE3_MASK_ADDRESS = 0x1180
REMOTE1_SUPPORTED_MASK = 0x000FFFFFFFFF0FFF
REMOTE3_SUPPORTED_MASK = 0x000003FFFFFFFFFF
PROPOSED_WRITE_FUNCTION_CODE = 16
DOCUMENTED_WRITE_FUNCTION_CODE = None


@dataclass(frozen=True)
class ControlRegister:
    parameter_id: str
    name: str
    address: int
    width: int
    data_type: str
    unit: str
    scale: float
    access: str
    word_order: str
    documented_range: tuple[int, int] | None
    allowed_values: tuple[int, ...] | None
    capability_mask_address: int
    capability_offset: int
    semantically_verified: bool
    physically_verified: bool
    volatile_documented: bool
    source: str
    conflicts: tuple[str, ...] = ()
    write_group: tuple[int, int] | None = None
    proposed_function_code: int = PROPOSED_WRITE_FUNCTION_CODE

    @property
    def end_address(self) -> int:
        return self.address + self.width - 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "parameter_id": self.parameter_id, "name": self.name,
            "address": self.address, "address_hex": f"0x{self.address:04X}",
            "width": self.width, "data_type": self.data_type,
            "unit": self.unit, "scale": self.scale, "access": self.access,
            "word_order": self.word_order,
            "documented_range": (list(self.documented_range)
                                 if self.documented_range else None),
            "allowed_values": (list(self.allowed_values)
                               if self.allowed_values else None),
            "capability_mask_address": self.capability_mask_address,
            "capability_offset": self.capability_offset,
            "semantically_verified": self.semantically_verified,
            "physically_verified": self.physically_verified,
            "volatile_documented": self.volatile_documented,
            "source": self.source, "conflicts": list(self.conflicts),
            "write_group": (list(self.write_group) if self.write_group else None),
            "proposed_function_code": self.proposed_function_code,
            "function_code_documented": False,
        }


# Read-only evidence needed to capture original configuration and readiness.
READ_CONTROL_REGISTERS: dict[int, ControlRegister] = {
    0x1104: ControlRegister(
        "remote_on_off_control", "Remote_On_Off_Control", 0x1104, 1, "U16",
        "mode", 1, "RW documentation; FC03 read only here", "high_first",
        (0, 1), (0, 1), 0x1100, 4, True, False, False,
        "SOFAR G3 V1.22 row 610; 2021 PDF row 1104"),
    0x1105: ControlRegister(
        "power_control_flags", "Power_Control", 0x1105, 1, "U16",
        "bitmask", 1, "RW documentation; FC03 read only here", "high_first",
        (0, 0xFFFF), None, 0x1100, 5, True, False, False,
        "SOFAR G3 V1.22 row 611; 2021 PDF row 1105"),
    0x1106: ControlRegister(
        "active_export_limit", "Active_Power_Export_Limit", 0x1106, 1,
        "U16", "%", 0.1, "RW documentation; FC03 read only here", "high_first",
        (0, 1000), None, 0x1100, 6, True, False, False,
        "SOFAR G3 V1.22 row 612"),
    0x1107: ControlRegister(
        "active_import_limit", "Active_Power_Import_Limit", 0x1107, 1,
        "U16", "%", 0.1, "RW documentation; FC03 read only here", "high_first",
        (0, 1000), None, 0x1100, 7, True, False, False,
        "SOFAR G3 V1.22 row 613"),
    0x1110: ControlRegister(
        "energy_storage_mode", "Energy_Storage_Mode_Control", 0x1110, 1,
        "U16", "mode", 1, "RW documentation; FC03 read only here",
        "high_first", (0, 4), (0, 1, 2, 3, 4), 0x1100, 16, True, False, False,
        "SOFAR G3 V1.22 row 620; 2021 PDF row 1110; values outside 0..4 unresolved"),
}

PASSIVE_CONTROL_REGISTERS: dict[str, ControlRegister] = {
    "energy_storage_mode": READ_CONTROL_REGISTERS[0x1110],
    "passive_timeout": ControlRegister(
        "passive_timeout", "Passive_Timeout", 0x1184, 1, "U16", "s", 1,
        "RW documentation; FC03 read only here", "high_first", (0, 65535),
        None, 0x1180, 4, True, False, False,
        "SOFAR G3 V1.22 row 654; 2021 PDF row 1184 (must be written together with 1185)",
        write_group=(0x1184, 2)),
    "passive_timeout_action": ControlRegister(
        "passive_timeout_action", "Passive_Timeout_Action", 0x1185, 1,
        "U16", "mode", 1, "RW documentation; FC03 read only here",
        "high_first", (0, 1), (0, 1), 0x1180, 5, True, False, False,
        "SOFAR G3 V1.22 row 655; 2021 PDF row 1185",
        write_group=(0x1184, 2)),
    "passive_manual_gdes": ControlRegister(
        "passive_manual_gdes", "Passive_Manual_Gdes", 0x1187, 2, "I32", "W",
        1, "RW documentation; FC03 read only here", "high_first",
        (I32_MIN, I32_MAX), None, 0x1180, 7, True, False, True,
        "SOFAR G3 V1.22 row 657; 2021 PDF row 1187",
        conflicts=("control tracking/sign dynamically unverified",),
        write_group=(0x1187, 6)),
    "passive_battery_min": ControlRegister(
        "passive_battery_min", "Passive_Manual_Blo", 0x1189, 2, "I32", "W",
        1, "RW documentation; FC03 read only here", "high_first",
        (I32_MIN, I32_MAX), None, 0x1180, 9, True, False, True,
        "SOFAR G3 V1.22 row 659; 2021 PDF row 1189",
        conflicts=("2021 PDF row 1189 repeats Gdes text/sign; V1.22 corrected field name/sign",
                   "Blo <= Bup behavior not documented"),
        write_group=(0x1187, 6)),
    "passive_battery_max": ControlRegister(
        "passive_battery_max", "Passive_Manual_Bup", 0x118B, 2, "I32", "W",
        1, "RW documentation; FC03 read only here", "high_first",
        (I32_MIN, I32_MAX), None, 0x1180, 11, True, False, True,
        "SOFAR G3 V1.22 row 661; 2021 PDF row 118B",
        conflicts=("bound pair interaction/clamping not documented",),
        write_group=(0x1187, 6)),
}

# Closed reviewed write-target map: exact start address -> (width, allowed parameter id).
ALLOWED_WRITE_TARGETS: dict[tuple[int, int], str] = {
    (0x1110, 1): "energy_storage_mode",
    (0x1184, 2): "passive_timeout_action_group",
    (0x1187, 2): "passive_manual_gdes",
    (0x1189, 2): "passive_battery_min",
    (0x118B, 2): "passive_battery_max",
    (0x1187, 6): "passive_manual_setpoint_block",
    (0x1189, 4): "passive_battery_bounds_block",
}
ALLOWED_WRITE_WORDS = frozenset(range(0x1110, 0x1111)) | frozenset(
    range(0x1184, 0x118D))
LEGACY_UNRESOLVED_ADDRESSES = frozenset(range(0x118D, 0x11AA))


def validate_reviewed_write_target(address: int, width: int,
                                   function_code: int) -> dict[str, Any]:
    if isinstance(address, bool) or not isinstance(address, int):
        raise ValueError("Register address must be an integer")
    if isinstance(width, bool) or not isinstance(width, int):
        raise ValueError("Register width must be an integer")
    if width not in (1, 2, 4, 6):
        raise ValueError("Unsupported register width for reviewed Passive Mode target")
    if function_code not in (6, 16):
        raise ValueError("Only documented-style write function codes 06/16 may be planned")
    if address in LEGACY_UNRESOLVED_ADDRESSES:
        raise ValueError("Legacy 2021-only Passive Mode/scheduler addresses are not authorized")
    key = (address, width)
    if key not in ALLOWED_WRITE_TARGETS:
        raise ValueError(
            f"Address/width {hex(address)}/{width} is not in the reviewed Passive Mode write allowlist")
    parameter_id = ALLOWED_WRITE_TARGETS[key]
    reasons: list[str] = []
    if function_code != PROPOSED_WRITE_FUNCTION_CODE:
        reasons.append("fc06_not_documented_as_supported_for_i32_or_grouped_block")
    reasons.extend([
        "manufacturer_write_function_code_not_explicitly_documented",
        "atomic_setpoint_block_and_activation_sequence_unverified",
        "register_write_endurance_unresolved",
        "physical_write_authorization_not_granted_phase4",
    ])
    return {
        "allowed_target": True,
        "parameter_id": parameter_id,
        "address": address,
        "address_hex": f"0x{address:04X}",
        "width": width,
        "function_code": function_code,
        "executable": False,
        "physical_transmission": False,
        "reasons": list(dict.fromkeys(reasons)),
    }


def is_reviewed_read_register(address: int) -> bool:
    return address in READ_CONTROL_REGISTERS or address in {
        item.address for item in PASSIVE_CONTROL_REGISTERS.values()}


def mask_self_bits_set(words: list[int] | tuple[int, ...]) -> bool:
    if len(words) != 4 or any(isinstance(w, bool) or not isinstance(w, int) or
                              not 0 <= w <= 0xFFFF for w in words):
        return False
    value = sum(word << (16 * (3 - index)) for index, word in enumerate(words))
    return (value & 0xF) == 0xF


def mask_supports_address(words: list[int] | tuple[int, ...], mask_address: int,
                          target_address: int, width: int = 1) -> bool:
    if len(words) != 4 or any(isinstance(w, bool) or not isinstance(w, int) or
                              not 0 <= w <= 0xFFFF for w in words):
        return False
    value = sum(word << (16 * (3 - index)) for index, word in enumerate(words))
    for address in range(target_address, target_address + width):
        offset = address - mask_address
        if not 0 <= offset < 64 or not ((value >> offset) & 1):
            return False
    return True


def parse_mask_evidence(evidence: Any) -> list[int] | None:
    if evidence is None:
        return None
    if isinstance(evidence, dict):
        for key in ("raw_words", "words", "value"):
            if key in evidence:
                return parse_mask_evidence(evidence[key])
        return None
    if isinstance(evidence, str):
        text = evidence.strip().lower()
        if text.startswith("0x"):
            try:
                number = int(text, 16)
            except ValueError:
                return None
            return [(number >> (16 * (3 - index))) & 0xFFFF for index in range(4)]
        return None
    if isinstance(evidence, (list, tuple)) and len(evidence) == 4:
        if all(isinstance(item, int) and not isinstance(item, bool) and
               0 <= item <= 0xFFFF for item in evidence):
            return list(evidence)
    return None
