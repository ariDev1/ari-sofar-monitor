"""Device-independent reviewed FC16 physical command contract.

This module implements the reviewed physical command scopes (0x1038, 0x1110,
six/ten-word 0x1187 and 0x1105/5) with exact per-device identity, firmware,
protocol, gateway channel, slave, short-lived owner authorization, write token
and immediate readback verification. The legacy ARI constants remain defaults
for backward compatibility; callers bind each command to the selected device.
A separate owner-only write token authorizes the gateway command endpoints;
the read token can never authorize a write.  A short-lived owner-only local
authorization file is required before the viewer apply/restore path may call
the gateway.  No automatic retry is performed, and every write is followed by
an immediate exact-register readback.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import threading
import time
from typing import Any, Mapping
import uuid

from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.device_ids import ARI_DEVICE_ID as PHYSICAL_DEVICE_ID
from ari_sofar.control.operating_modes import (
    APPLICABLE, device_function_mode_applicability,
    device_function_mode_qualification,
    function_mode_applicability, peak_shaving_mode4_identity_supported,
)
from ari_sofar.control.registers import parse_mask_evidence
from ari_sofar.ems.models import finite_number, iso_now, parse_timestamp
from ari_sofar.ems.simulator import (
    decode_passive_scheduling, decode_passive_setpoints,
    encode_passive_scheduling, encode_passive_setpoints,
)
from ari_sofar.gateway.ownership import (
    CommandOwnershipClient, CommandOwnershipClientError,
)
from ari_sofar.gateway.protocol import (
    PROTOCOL_VERSION, READBACK_ENDPOINT, WRITE_ENDPOINT,
)
from ari_sofar.gateway.security import TokenFileError, load_owner_only_token
from ari_sofar.transport.channel import is_loopback_host

EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID = (
    "battery_charging_no_additional_grid_import")
EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION = "inverter_characterization"
# New manual research sessions default to observational characterization.
# The strict baseline-relative policy remains accepted for legacy sessions and
# explicitly authorized historical evidence; persisted sessions/recovery
# snapshots keep their own stored policy and are never silently reclassified.
DEFAULT_EXPERIMENTAL_POLICY = EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION
LEGACY_EXPERIMENTAL_POLICY = EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID
EXPERIMENTAL_POLICY_VALUES = (
    EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION,
)
_EXPERIMENTAL_POLICY_ALIASES = {
    "strict": EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    "no_additional_grid_import": EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    "battery_charging_without_additional_grid_consumption":
        EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    "battery_charging_without_additional_grid_import":
        EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    "characterization": EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION,
}


def normalize_experimental_policy(value: Any, *,
                                  default: str | None = None) -> str:
    """Return a canonical experimental policy identifier or raise ValueError."""
    if value is None:
        if default is None:
            raise ValueError("experimental_policy is required")
        return default
    if not isinstance(value, str) or not value.strip():
        raise ValueError("experimental_policy must be non-empty text")
    normalized = value.strip().lower()
    normalized = _EXPERIMENTAL_POLICY_ALIASES.get(normalized, normalized)
    if normalized not in EXPERIMENTAL_POLICY_VALUES:
        raise ValueError(
            "experimental_policy must be one of: " +
            ", ".join(EXPERIMENTAL_POLICY_VALUES))
    return normalized


PHYSICAL_FIRMWARE = "V120005"
PHYSICAL_PROTOCOL_VERSION = "01.36"
PHYSICAL_CHANNEL = "inverter_1"
PHYSICAL_SLAVE_ID = 1
COMMAND_REGISTER_ADDRESS = 0x1038
COMMAND_REGISTER_WIDTH = 1
COMMAND_FUNCTION_CODE = 16
COMMAND_ALLOWED_VALUES = (0, 1)
OPERATING_MODE_REGISTER_ADDRESS = 0x1110
OPERATING_MODE_REGISTER_WIDTH = 1
OPERATING_MODE_BASE_ALLOWED_VALUES = (0, 3)
OPERATING_MODE_ALLOWED_VALUES = (0, 3, 4)
PASSIVE_SCHEDULE_REGISTER_ADDRESS = 0x1187
PASSIVE_SCHEDULE_REGISTER_WIDTH = 6
PASSIVE_SCHEDULE_FIELDS = ("gdes_w", "blo_w", "bup_w")
PASSIVE_SCHEDULE_MAX_ABS_W = 500
PASSIVE_EXTENDED_REGISTER_ADDRESS = 0x1187
PASSIVE_EXTENDED_REGISTER_WIDTH = 10
PASSIVE_EXTENDED_FIELDS = (
    "gdes_w", "blo_w", "bup_w", "allowed_feed_in_w", "allowed_grid_import_w")
PASSIVE_EXTENDED_MAX_ABS_W = 500
REMOTE_POWER_BLOCK_ADDRESS = 0x1105
REMOTE_POWER_BLOCK_WIDTH = 5
REMOTE_POWER_FIELDS = (
    "power_control_flags",
    "active_export_limit_raw",
    "active_import_limit_raw",
    "reactive_power_setpoint_raw",
    "power_factor_setpoint_raw",
)
REMOTE_POWER_SIGNED_FIELDS = frozenset({
    "reactive_power_setpoint_raw", "power_factor_setpoint_raw"})
REMOTE_POWER_MAX_BOUNDS = {
    "power_control_flags": (0, 0x0007),
    "active_export_limit_raw": (0, 1000),
    "active_import_limit_raw": (0, 1000),
    "reactive_power_setpoint_raw": (-1000, 1000),
    "power_factor_setpoint_raw": (-100, 100),
}
REMOTE_ON_OFF_ADDRESS = 0x1104
REMOTE_ON_OFF_WIDTH = 1
REMOTE_ON_OFF_FIELD = "remote_on_off"
REMOTE_ON_OFF_ALLOWED_VALUES = (0, 1)
FEED_IN_LIMIT_ADDRESS = 0x1023
FEED_IN_LIMIT_WIDTH = 2
FEED_IN_LIMIT_FIELDS = (
    "feed_in_limitation_mode", "feed_in_power_limit_w")
# 0x1024 is documented as U16 x100 W (2021/V1.22) and I16 x0.1 kW
# (V1.41/V1.43). Restricting reviewed values to non-negative multiples of
# 100 W with raw 0..32767 makes both encodings numerically identical and
# avoids the signed-range ambiguity. Modes 0 (disabled) and 1 (default
# feed-in / anti-backflow) are consistent across the 2021/V1.22/V1.41/V1.43
# documents. Modes 2/3 conflict between revisions (average/total/phase power)
# and lack an authoritative manual-label mapping, so they remain representable
# readback values but are not exposed or authorized as commands.
FEED_IN_LIMIT_MAX_POWER_RAW = 0x7FFF
FEED_IN_LIMIT_REVIEWED_MODES = (0, 1)
FEED_IN_LIMIT_UNRESOLVED_MODES = (2, 3)
FEED_IN_LIMIT_MAX_BOUNDS = {
    "feed_in_limitation_mode": (0, 1),
    "feed_in_power_limit_w": (0, FEED_IN_LIMIT_MAX_POWER_RAW * 100),
}
# Peak Shaving thresholds at 0x1130/4 (two high-word-first U32 fields).
# The firmware handler accepts up to 0x9FE98 (655000) internally, but
# V1.41/V1.43 manufacturer documentation defines the active range
# [100, 65535] W. The manufacturer-safe range is enforced for every write;
# observed persisted zeros remain decodable for evidence but are below the
# documented active range and cannot be written or restored through the
# documented handler on V120005.
PEAK_SHAVING_ADDRESS = 0x1130
PEAK_SHAVING_WIDTH = 4
PEAK_SHAVING_FIELDS = (
    "peak_shaving_threshold_1_w", "peak_shaving_threshold_2_w")
PEAK_SHAVING_MIN_W = 100
PEAK_SHAVING_MAX_W = 65535
PEAK_SHAVING_MAX_BOUNDS = {
    field: (PEAK_SHAVING_MIN_W, PEAK_SHAVING_MAX_W)
    for field in PEAK_SHAVING_FIELDS
}
PEAK_SHAVING_COMMAND_ID = "peak_shaving_thresholds"
PEAK_SHAVING_COMMAND_TYPE = "prepare_peak_shaving_thresholds_block"
PEAK_SHAVING_FIELD_SEMANTICS = {
    "peak_shaving_threshold_1_w": {
        "label": "Import limit",
        "short_label": "Import limit (buy)",
        "grid_direction": "import_purchase_buy",
        "battery_action": "discharge",
        "reconciliation": (
            "0x1130/2: V1.41/V1.43 max grid import; 2021 "
            "Peak_Shaving_Discharge_Threshold describes the same limit by "
            "battery discharge action; HYD manual V13.2 section 7.3.5 maximum "
            "purchased power."),
    },
    "peak_shaving_threshold_2_w": {
        "label": "Export limit",
        "short_label": "Export limit (sell)",
        "grid_direction": "export_sell",
        "battery_action": "charge",
        "reconciliation": (
            "0x1132/2: V1.41/V1.43 max grid export; 2021 "
            "Peak_Shaving_Charge_Threshold describes the same limit by battery "
            "charge action."),
    },
}
SUPPORTED_COMMAND_POLICIES = {
    COMMAND_REGISTER_ADDRESS: {
        "kind": "unbalanced_support",
        "parameter": "unbalanced_support",
        "width": COMMAND_REGISTER_WIDTH,
        "allowed_values": COMMAND_ALLOWED_VALUES,
        "hex": "0x1038",
    },
    OPERATING_MODE_REGISTER_ADDRESS: {
        "kind": "operating_mode",
        "parameter": "energy_storage_mode",
        "width": OPERATING_MODE_REGISTER_WIDTH,
        "allowed_values": OPERATING_MODE_ALLOWED_VALUES,
        "hex": "0x1110",
    },
    PASSIVE_SCHEDULE_REGISTER_ADDRESS: {
        "kind": "passive_schedule",
        "parameter": "passive_schedule",
        "width": PASSIVE_SCHEDULE_REGISTER_WIDTH,
        "allowed_values": None,
        "fields": PASSIVE_SCHEDULE_FIELDS,
        "hex": "0x1187",
    },
    REMOTE_POWER_BLOCK_ADDRESS: {
        "kind": "remote_power_block",
        "parameter": "remote_power_block",
        "width": REMOTE_POWER_BLOCK_WIDTH,
        "allowed_values": None,
        "fields": REMOTE_POWER_FIELDS,
        "hex": "0x1105",
    },
    REMOTE_ON_OFF_ADDRESS: {
        "kind": "remote_on_off",
        "parameter": "remote_on_off",
        "width": REMOTE_ON_OFF_WIDTH,
        "allowed_values": REMOTE_ON_OFF_ALLOWED_VALUES,
        "hex": "0x1104",
    },
    FEED_IN_LIMIT_ADDRESS: {
        "kind": "feed_in_limit",
        "parameter": "feed_in_limit_block",
        "width": FEED_IN_LIMIT_WIDTH,
        "allowed_values": None,
        "fields": FEED_IN_LIMIT_FIELDS,
        "hex": "0x1023",
    },
    PEAK_SHAVING_ADDRESS: {
        "kind": "peak_shaving_thresholds",
        "parameter": "peak_shaving_thresholds",
        "width": PEAK_SHAVING_WIDTH,
        "allowed_values": None,
        "fields": PEAK_SHAVING_FIELDS,
        "hex": "0x1130",
    },
}
PASSIVE_EXTENDED_POLICY = {
    "kind": "passive_schedule_extended",
    "parameter": "passive_schedule_extended",
    "width": PASSIVE_EXTENDED_REGISTER_WIDTH,
    "allowed_values": None,
    "fields": PASSIVE_EXTENDED_FIELDS,
    "hex": "0x1187",
}
COMMAND_EXECUTION_CLASSIFICATION = "physical_inverter_commissioning"
# Bounded restoration allowance added to the selected experimental session
# duration when deriving authorization validity.  The restoration-only grant
# remains separately bounded to 600 s session / 900 s validity.  Experimental
# sessions are operator-selectable up to 180 minutes; 60 minutes is the default.
RESTORATION_VALIDITY_ALLOWANCE_S = 900.0
MAX_SESSION_COMMANDS = 30
MAX_SESSION_DURATION_S = 10800
DEFAULT_SESSION_COMMANDS = 20
DEFAULT_SESSION_DURATION_S = 3600
MAX_AUTHORIZATION_VALIDITY_S = (
    float(MAX_SESSION_DURATION_S) + RESTORATION_VALIDITY_ALLOWANCE_S)
DEFAULT_AUTHORIZATION_VALIDITY_S = (
    float(DEFAULT_SESSION_DURATION_S) + RESTORATION_VALIDITY_ALLOWANCE_S)
RESTORATION_MAX_COMMANDS = 2
RESTORATION_MAX_SESSION_DURATION_S = 600
RESTORATION_MAX_VALIDITY_S = 900.0
DEFAULT_AUTHORIZATION_FILE = "~/.config/ari-sofar-monitor/physical-command-authorization.json"
AUTHORIZATION_ENV = "ARI_SOFAR_PHYSICAL_AUTHORIZATION"


class PhysicalCommandError(ValueError):
    """Invalid physical authorization, preflight or command response."""


class PhysicalCommandTransportError(RuntimeError):
    def __init__(self, message: str, *, category: str,
                 envelope: Mapping[str, Any] | None = None,
                 status: int | None = None,
                 physical_transmission: bool | None = False,
                 outcome_unknown: bool = False,
                 write_acknowledged: bool | None = False):
        super().__init__(message)
        self.category = category
        self.envelope = dict(envelope or {})
        self.status = status
        self.physical_transmission = physical_transmission
        self.outcome_unknown = outcome_unknown
        self.write_acknowledged = write_acknowledged


def command_policy_for(register_address: int, allowed_values=None,
                       register_width: int | None = None):
    """Return the exact reviewed command policy or raise PhysicalCommandError."""
    if register_address == PASSIVE_EXTENDED_REGISTER_ADDRESS and \
            register_width == PASSIVE_EXTENDED_REGISTER_WIDTH:
        policy = PASSIVE_EXTENDED_POLICY
    else:
        policy = SUPPORTED_COMMAND_POLICIES.get(register_address)
    if policy is None:
        raise PhysicalCommandError(
            "Physical command register must be exact 0x1038, 0x1104, 0x1110, "
            "0x1187 (6 or 10 words), 0x1105, 0x1023 or 0x1130")
    expected = policy.get("allowed_values")
    if expected is not None:
        if register_address == OPERATING_MODE_REGISTER_ADDRESS:
            accepted_sets = (tuple(sorted(OPERATING_MODE_BASE_ALLOWED_VALUES)),
                             tuple(sorted(OPERATING_MODE_ALLOWED_VALUES)))
            if allowed_values is None or tuple(sorted(allowed_values)) not in accepted_sets:
                raise PhysicalCommandError(
                    "Physical command values for 0x1110 must be exact "
                    "{0, 3} (default/uncommissioned) or {0, 3, 4} "
                    "(device-specific explicit Peak Shaving mode 4 authorization)")
        elif allowed_values is None or tuple(sorted(allowed_values)) != tuple(sorted(expected)):
            raise PhysicalCommandError(
                f"Physical command values for 0x{register_address:04X} must be exact "
                f"{set(expected)}")
    elif allowed_values not in (None, (), []):
        raise PhysicalCommandError(
            f"Physical command 0x{register_address:04X} uses bounded block values, "
            "not scalar allowed_values")
    return policy


def _signed_i16_word(value: int) -> int:
    return value & 0xFFFF


def _signed_i16_value(word: int) -> int:
    return word - 0x10000 if word >= 0x8000 else word


def validate_remote_power_values(
    values: Any, *, bounds: Mapping[str, tuple[int, int]] | None = None,
) -> tuple[bool, str | None]:
    """Validate exact 0x1105/5 raw engineering values.

    The five fields are in wire-address order: 0x1105 flags, 0x1106 active
    export %, 0x1107 active import %, 0x1108 signed reactive Q %, 0x1109
    signed power factor. Flags may use only the common documented bits 0-2;
    bit2 (PF mode) requires bit1 (reactive enabled).
    """
    if not isinstance(values, Mapping):
        return False, "remote_power_values_must_be_mapping"
    if set(values) != set(REMOTE_POWER_FIELDS):
        return False, "remote_power_fields_mismatch"
    active_bounds = dict(REMOTE_POWER_MAX_BOUNDS)
    if bounds is not None:
        if set(bounds) != set(REMOTE_POWER_FIELDS):
            return False, "remote_power_bounds_fields_mismatch"
        active_bounds = {key: tuple(value) for key, value in bounds.items()}
    for field in REMOTE_POWER_FIELDS:
        value = values.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            return False, f"{field}_must_be_integer"
        low, high = active_bounds[field]
        if not low <= value <= high:
            return False, f"{field}_outside_authorized_bounds"
    flags = values["power_control_flags"]
    if flags & ~0x0007:
        return False, "unsupported_power_control_flag_bits"
    if flags & 0x0004 and not flags & 0x0002:
        return False, "power_factor_mode_requires_reactive_enable"
    return True, None


def encode_remote_power_block(values: Mapping[str, Any]) -> list[int]:
    ok, reason = validate_remote_power_values(values)
    if not ok:
        raise PhysicalCommandError(f"Invalid 0x1105/5 remote power values: {reason}")
    return [
        int(values["power_control_flags"]),
        int(values["active_export_limit_raw"]),
        int(values["active_import_limit_raw"]),
        _signed_i16_word(int(values["reactive_power_setpoint_raw"])),
        _signed_i16_word(int(values["power_factor_setpoint_raw"])),
    ]


def decode_remote_power_block(words: Any) -> dict[str, int]:
    if not isinstance(words, (list, tuple)) or len(words) != REMOTE_POWER_BLOCK_WIDTH:
        raise PhysicalCommandError("Remote power block requires exact five words")
    if any(isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 0xFFFF
           for w in words):
        raise PhysicalCommandError("Remote power block words must be 0..65535 integers")
    return {
        "power_control_flags": int(words[0]),
        "active_export_limit_raw": int(words[1]),
        "active_import_limit_raw": int(words[2]),
        "reactive_power_setpoint_raw": _signed_i16_value(int(words[3])),
        "power_factor_setpoint_raw": _signed_i16_value(int(words[4])),
    }


def validate_feed_in_limit_values(
        values: Any, *, bounds: Mapping[str, tuple[int, int]] | None = None
) -> tuple[bool, str | None]:
    """Validate exact 0x1023/2 feed-in limitation mode + power limit fields."""
    if not isinstance(values, Mapping):
        return False, "feed_in_values_must_be_mapping"
    if set(values) != set(FEED_IN_LIMIT_FIELDS):
        return False, "feed_in_fields_mismatch"
    active_bounds = dict(FEED_IN_LIMIT_MAX_BOUNDS)
    if bounds is not None:
        if set(bounds) != set(FEED_IN_LIMIT_FIELDS):
            return False, "feed_in_bounds_fields_mismatch"
        active_bounds = {key: tuple(value) for key, value in bounds.items()}
    for field in FEED_IN_LIMIT_FIELDS:
        value = values.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            return False, f"{field}_must_be_integer"
    mode = values["feed_in_limitation_mode"]
    if mode in FEED_IN_LIMIT_UNRESOLVED_MODES:
        return False, "feed_in_limitation_mode_unresolved_unavailable"
    if mode not in FEED_IN_LIMIT_REVIEWED_MODES:
        return False, "feed_in_limitation_mode_not_documented_enum"
    for field in FEED_IN_LIMIT_FIELDS:
        value = values.get(field)
        low, high = active_bounds[field]
        if not low <= value <= high:
            return False, f"{field}_outside_authorized_bounds"
    if values["feed_in_power_limit_w"] < 0 or \
            values["feed_in_power_limit_w"] % 100 != 0:
        return False, "feed_in_power_limit_must_be_nonnegative_multiple_of_100_w"
    raw = values["feed_in_power_limit_w"] // 100
    if raw > FEED_IN_LIMIT_MAX_POWER_RAW:
        return False, "feed_in_power_limit_exceeds_signed_safe_maximum"
    return True, None


def encode_feed_in_limit_block(values: Mapping[str, Any]) -> list[int]:
    ok, reason = validate_feed_in_limit_values(values)
    if not ok:
        raise PhysicalCommandError(f"Invalid 0x1023/2 feed-in limit values: {reason}")
    return [
        int(values["feed_in_limitation_mode"]),
        int(values["feed_in_power_limit_w"]) // 100,
    ]


def decode_feed_in_limit_block(words: Any) -> dict[str, int]:
    if not isinstance(words, (list, tuple)) or len(words) != FEED_IN_LIMIT_WIDTH:
        raise PhysicalCommandError("Feed-in limit block requires exact two words")
    if any(isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 0xFFFF
           for w in words):
        raise PhysicalCommandError("Feed-in limit block words must be 0..65535 integers")
    mode, raw_power = int(words[0]), int(words[1])
    if raw_power > FEED_IN_LIMIT_MAX_POWER_RAW:
        raise PhysicalCommandError(
            "Feed-in power raw word is outside reviewed non-negative signed-safe range")
    return {
        "feed_in_limitation_mode": mode,
        "feed_in_power_limit_w": raw_power * 100,
    }


def validate_peak_shaving_values(
        values: Any, *, bounds: Mapping[str, tuple[int, int]] | None = None
) -> tuple[bool, str | None]:
    """Validate exact 0x1130/4 Peak Shaving threshold fields for a write.

    Both fields are required because the firmware accepts only one atomic
    four-word block (0x1130/4). The manufacturer-safe active range is
    [100, 65535] W, not the firmware's internal 655000 comparison bound.
    Observed persisted zeros are decoded/preserved separately as evidence and
    are not writable/restorable through this validation.
    """
    if not isinstance(values, Mapping):
        return False, "peak_shaving_values_must_be_mapping"
    if set(values) != set(PEAK_SHAVING_FIELDS):
        return False, "peak_shaving_fields_mismatch"
    active_bounds = dict(PEAK_SHAVING_MAX_BOUNDS)
    fields = PEAK_SHAVING_FIELDS
    if bounds is not None:
        if set(bounds) != set(PEAK_SHAVING_FIELDS):
            return False, "peak_shaving_bounds_fields_mismatch"
        active_bounds = {key: tuple(value) for key, value in bounds.items()}
    for field in fields:
        value = values.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            return False, f"{field}_must_be_integer"
        low, high = active_bounds[field]
        if not low <= value <= high:
            return False, f"{field}_outside_authorized_bounds"
    return True, None


def encode_peak_shaving_block(values: Mapping[str, Any]) -> list[int]:
    ok, reason = validate_peak_shaving_values(values)
    if not ok:
        raise PhysicalCommandError(
            f"Invalid 0x1130/4 Peak Shaving values: {reason}")
    words: list[int] = []
    for field in PEAK_SHAVING_FIELDS:
        value = int(values[field])
        words.extend([(value >> 16) & 0xFFFF, value & 0xFFFF])
    return words


def decode_peak_shaving_block(words: Any) -> dict[str, int]:
    """Decode 0x1130/4 raw words without fabricating or clamping values.

    Values outside the manufacturer write range (including persisted 0 or
    the firmware's internal 655000 bound) remain observable via
    ``peak_shaving_values_in_manufacturer_range``.
    """
    if not isinstance(words, (list, tuple)) or len(words) != PEAK_SHAVING_WIDTH:
        raise PhysicalCommandError(
            "Peak Shaving threshold block requires exact four words")
    if any(isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 0xFFFF
           for w in words):
        raise PhysicalCommandError(
            "Peak Shaving threshold words must be 0..65535 integers")
    return {
        PEAK_SHAVING_FIELDS[0]: (int(words[0]) << 16) | int(words[1]),
        PEAK_SHAVING_FIELDS[1]: (int(words[2]) << 16) | int(words[3]),
    }


def peak_shaving_values_in_manufacturer_range(
        values: Mapping[str, Any] | None) -> bool:
    if not isinstance(values, Mapping):
        return False
    if set(values) != set(PEAK_SHAVING_FIELDS):
        return False
    for field in PEAK_SHAVING_FIELDS:
        value = values.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        low, high = PEAK_SHAVING_MAX_BOUNDS[field]
        if not low <= value <= high:
            return False
    return True


def peak_shaving_values_from_config(
        config: Mapping[str, Any] | None) -> dict[str, int | None]:
    """Return persisted current threshold values (preserving 0 as observed)."""
    config = config or {}
    result: dict[str, int | None] = {}
    for field in PEAK_SHAVING_FIELDS:
        record = config.get(field)
        value = record.get("value") if isinstance(record, Mapping) else None
        if value is None and isinstance(record, Mapping):
            value = record.get("actual_physical_value")
        if isinstance(value, bool) or not isinstance(value, int):
            value = None
        result[field] = value
    return result


def validate_remote_on_off_value(value: Any) -> tuple[bool, str | None]:
    """Validate the documented 0x1104 remote on/off enum {0 power off, 1 on}."""
    if isinstance(value, bool) or not isinstance(value, int):
        return False, "remote_on_off_must_be_integer"
    if value not in REMOTE_ON_OFF_ALLOWED_VALUES:
        return False, "remote_on_off_must_be_0_or_1"
    return True, None


def remote_on_off_value_from_config(
        config: Mapping[str, Any] | None) -> int | None:
    """Return the reviewed 0x1104 value from persisted FC03 configuration evidence."""
    config = config or {}
    record = config.get(REMOTE_ON_OFF_FIELD)
    if record is None:
        record = config.get("remote_on_off_control")
    if not isinstance(record, Mapping):
        return None
    raw = record.get("raw_words")
    if isinstance(raw, (list, tuple)) and len(raw) == 1:
        candidate = raw[0]
        if not isinstance(candidate, bool) and candidate in REMOTE_ON_OFF_ALLOWED_VALUES:
            return int(candidate)
    value = record.get("value")
    if isinstance(value, Mapping) and isinstance(value.get("fields"), Mapping):
        fields = value.get("fields") or {}
        field = fields.get(REMOTE_ON_OFF_FIELD) or fields.get("remote_on_off_control")
        if isinstance(field, Mapping):
            value = field.get("value", field.get("decoded_candidate"))
            field_raw = field.get("raw_words")
            if isinstance(field_raw, (list, tuple)) and len(field_raw) == 1:
                candidate = field_raw[0]
                if not isinstance(candidate, bool) and \
                        candidate in REMOTE_ON_OFF_ALLOWED_VALUES:
                    return int(candidate)
    if not isinstance(value, bool) and value in REMOTE_ON_OFF_ALLOWED_VALUES:
        return int(value)
    return None


@dataclass(frozen=True)
class PhysicalCommandScope:
    """One exact reviewed physical command scope from the authorization file."""

    kind: str
    register_address: int
    register_width: int
    function_code: int
    allowed_values: tuple[int, ...] = ()
    schedule_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()
    remote_power_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()
    remote_allowed_blocks: tuple[tuple[tuple[str, int], ...], ...] = ()
    feed_in_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()
    peak_shaving_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()

    @property
    def schedule_fields(self) -> tuple[str, ...]:
        if self.kind == "passive_schedule_extended":
            return PASSIVE_EXTENDED_FIELDS
        if self.kind == "passive_schedule":
            return PASSIVE_SCHEDULE_FIELDS
        return ()

    @property
    def parameter(self) -> str:
        if self.kind == "passive_schedule_extended":
            return PASSIVE_EXTENDED_POLICY["parameter"]
        return SUPPORTED_COMMAND_POLICIES[self.register_address]["parameter"]

    @property
    def bounds_dict(self) -> dict[str, tuple[int, int]]:
        source = (self.peak_shaving_bounds if self.peak_shaving_bounds
                  else self.remote_power_bounds if self.remote_power_bounds
                  else self.feed_in_bounds if self.feed_in_bounds
                  else self.schedule_bounds)
        return {name: tuple(bounds) for name, bounds in source}

    def to_public_dict(self) -> dict[str, Any]:
        data = {
            "kind": self.kind,
            "parameter": self.parameter,
            "register_address": self.register_address,
            "register_hex": f"0x{self.register_address:04X}",
            "width": self.register_width,
            "function_code": self.function_code,
            "allowed_values": list(self.allowed_values),
        }
        if self.kind in ("passive_schedule", "passive_schedule_extended"):
            for field, (low, high) in self.bounds_dict.items():
                base = field[:-2] if field.endswith("_w") else field
                data[f"{base}_min_w"] = low
                data[f"{base}_max_w"] = high
            data["require_blo_le_bup"] = True
            data["block_width"] = self.register_width
            if self.kind == "passive_schedule_extended":
                data["fields"] = list(PASSIVE_EXTENDED_FIELDS)
                data["extended_sign_semantics"] = (
                    "V1.41/V1.43 labels (+ import / - export) conflict with "
                    "2021/community upper/lower-bound usage; raw values preserved")
        elif self.kind == "remote_power_block":
            data["fields"] = list(REMOTE_POWER_FIELDS)
            data["field_bounds"] = {
                field: list(bounds) for field, bounds in self.bounds_dict.items()}
            if self.remote_allowed_blocks:
                data["allowed_blocks"] = [
                    {field: value for field, value in block}
                    for block in self.remote_allowed_blocks]
            data["block_width"] = REMOTE_POWER_BLOCK_WIDTH
        elif self.kind == "feed_in_limit":
            data["fields"] = list(FEED_IN_LIMIT_FIELDS)
            data["field_bounds"] = {
                field: list(bounds) for field, bounds in self.bounds_dict.items()}
            data["block_width"] = FEED_IN_LIMIT_WIDTH
            data["power_scale"] = 100
        elif self.kind == "peak_shaving_thresholds":
            data["fields"] = list(PEAK_SHAVING_FIELDS)
            data["field_bounds"] = {
                field: list(bounds) for field, bounds in self.bounds_dict.items()}
            data["block_width"] = PEAK_SHAVING_WIDTH
            data["word_order"] = "high_word_first_u32_pair"
            data["manufacturer_safe_range_w"] = [
                PEAK_SHAVING_MIN_W, PEAK_SHAVING_MAX_W]
        return data

    def validate_schedule_values(self, values: Mapping[str, Any]):
        if self.kind not in ("passive_schedule", "passive_schedule_extended"):
            return False, "not_a_passive_schedule_scope"
        if not isinstance(values, Mapping):
            return False, "schedule_values_must_be_mapping"
        for field in self.schedule_fields:
            value = values.get(field)
            if isinstance(value, bool) or not isinstance(value, int):
                return False, f"{field}_must_be_integer"
            bounds = self.bounds_dict.get(field)
            if bounds is None:
                return False, f"{field}_bounds_missing"
            if not bounds[0] <= value <= bounds[1]:
                return False, f"{field}_outside_authorized_bounds"
        if values["blo_w"] > values["bup_w"]:
            return False, "blo_must_not_exceed_bup"
        return True, None

    def validate_words(self, words):
        if not isinstance(words, (list, tuple)) or len(words) != self.register_width:
            return False
        if self.kind == "passive_schedule":
            try:
                decoded = decode_passive_setpoints(list(words))
            except ValueError:
                return False
            ok, _reason = self.validate_schedule_values(decoded)
            return ok
        if self.kind == "passive_schedule_extended":
            try:
                decoded = decode_passive_scheduling(list(words))
            except ValueError:
                return False
            ok, _reason = self.validate_schedule_values(decoded)
            return ok
        if self.kind == "remote_power_block":
            try:
                decoded = decode_remote_power_block(list(words))
            except PhysicalCommandError:
                return False
            ok, _reason = self.validate_remote_power_values(decoded)
            return ok
        if self.kind == "feed_in_limit":
            try:
                decoded = decode_feed_in_limit_block(list(words))
            except PhysicalCommandError:
                return False
            ok, _reason = self.validate_feed_in_limit_values(decoded)
            return ok
        if self.kind == "peak_shaving_thresholds":
            try:
                decoded = decode_peak_shaving_block(list(words))
            except PhysicalCommandError:
                return False
            ok, _reason = self.validate_peak_shaving_scope_values(decoded)
            return ok
        return (len(words) == 1 and not isinstance(words[0], bool) and
                isinstance(words[0], int) and words[0] in self.allowed_values)

    def validate_remote_power_values(self, values: Mapping[str, Any]):
        if self.kind != "remote_power_block":
            return False, "not_a_remote_power_block_scope"
        ok, reason = validate_remote_power_values(values, bounds=self.bounds_dict)
        if not ok:
            return False, reason
        if self.remote_allowed_blocks:
            key = tuple((field, int(values[field])) for field in REMOTE_POWER_FIELDS)
            if key not in self.remote_allowed_blocks:
                return False, "remote_power_block_not_in_exact_authorized_blocks"
        return True, None

    def validate_feed_in_limit_values(self, values: Mapping[str, Any]):
        if self.kind != "feed_in_limit":
            return False, "not_a_feed_in_limit_scope"
        return validate_feed_in_limit_values(values, bounds=self.bounds_dict)

    def validate_peak_shaving_scope_values(self, values: Mapping[str, Any]):
        if self.kind != "peak_shaving_thresholds":
            return False, "not_a_peak_shaving_thresholds_scope"
        return validate_peak_shaving_values(values, bounds=self.bounds_dict)

    @property
    def range_key(self) -> tuple[int, int]:
        return (self.register_address, self.register_width)


def parse_physical_command_scope(raw: Any) -> PhysicalCommandScope:
    if not isinstance(raw, Mapping):
        raise PhysicalCommandError("Physical authorization command scope must be an object")
    kind = raw.get("kind")
    register_address = raw.get("register_address")
    width = raw.get("width")
    function_code = raw.get("function_code", COMMAND_FUNCTION_CODE)
    if function_code != COMMAND_FUNCTION_CODE or isinstance(function_code, bool):
        raise PhysicalCommandError("Physical authorization function code must be FC16")
    if kind in (None, "unbalanced_support", "operating_mode", "remote_on_off"):
        allowed = {"kind", "register_address", "width", "function_code",
                   "allowed_values"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise PhysicalCommandError(
                "Physical command scope has unsupported field(s): " + ", ".join(unknown))
        if register_address == COMMAND_REGISTER_ADDRESS:
            expected_kind, expected_width, expected_values = (
                "unbalanced_support", 1, COMMAND_ALLOWED_VALUES)
        elif register_address == OPERATING_MODE_REGISTER_ADDRESS:
            expected_kind, expected_width, expected_values = (
                "operating_mode", 1, OPERATING_MODE_ALLOWED_VALUES)
        elif register_address == REMOTE_ON_OFF_ADDRESS:
            expected_kind, expected_width, expected_values = (
                "remote_on_off", REMOTE_ON_OFF_WIDTH,
                REMOTE_ON_OFF_ALLOWED_VALUES)
        else:
            raise PhysicalCommandError(
                "Physical authorization register must be exact 0x1038, 0x1104, "
                "0x1110 or 0x1187")
        if kind not in (None, expected_kind):
            raise PhysicalCommandError(
                f"Physical command kind {kind!r} does not match 0x{register_address:04X}")
        if isinstance(width, bool) or width != expected_width:
            raise PhysicalCommandError(
                f"Physical authorization width for 0x{register_address:04X} must be exact {expected_width}")
        values = raw.get("allowed_values")
        if register_address == OPERATING_MODE_REGISTER_ADDRESS:
            accepted_sets = (sorted(OPERATING_MODE_BASE_ALLOWED_VALUES),
                             sorted(OPERATING_MODE_ALLOWED_VALUES))
            if (not isinstance(values, list) or
                    any(isinstance(v, bool) or not isinstance(v, int)
                        for v in values) or
                    sorted(values) not in accepted_sets):
                raise PhysicalCommandError(
                    "Physical authorization values for 0x1110 must be exact "
                    "{0, 3} or, for an explicitly authorized device Mode 4 "
                    "session, {0, 3, 4}")
        else:
            expected_list = list(expected_values)
            if (not isinstance(values, list) or len(values) != len(expected_list) or
                    any(isinstance(v, bool) or not isinstance(v, int) for v in values) or
                    sorted(values) != sorted(expected_list)):
                raise PhysicalCommandError(
                    f"Physical authorization values for 0x{register_address:04X} must be "
                    f"exact {set(expected_list)}")
        return PhysicalCommandScope(
            kind=expected_kind, register_address=register_address,
            register_width=expected_width, function_code=COMMAND_FUNCTION_CODE,
            allowed_values=tuple(sorted(values)))
    if kind == "passive_schedule":
        bound_fields = (
            "gdes_min_w", "gdes_max_w", "blo_min_w", "blo_max_w",
            "bup_min_w", "bup_max_w")
        allowed = {"kind", "register_address", "width", "function_code",
                   "require_blo_le_bup", *bound_fields}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise PhysicalCommandError(
                "Physical passive_schedule scope has unsupported field(s): "
                + ", ".join(unknown))
        if register_address != PASSIVE_SCHEDULE_REGISTER_ADDRESS or                 isinstance(register_address, bool):
            raise PhysicalCommandError(
                "Physical passive_schedule scope requires register 0x1187")
        if isinstance(width, bool) or width != PASSIVE_SCHEDULE_REGISTER_WIDTH:
            raise PhysicalCommandError(
                "Physical passive_schedule scope requires exact six-word width 6")
        if raw.get("require_blo_le_bup", True) is not True:
            raise PhysicalCommandError(
                "Physical passive_schedule scope requires require_blo_le_bup=true")
        bounds = []
        for field in PASSIVE_SCHEDULE_FIELDS:
            base = field[:-2] if field.endswith("_w") else field
            low = raw.get(f"{base}_min_w")
            high = raw.get(f"{base}_max_w")
            if (isinstance(low, bool) or not isinstance(low, int) or
                    isinstance(high, bool) or not isinstance(high, int)):
                raise PhysicalCommandError(
                    f"Physical passive_schedule scope requires integer {base} bounds")
            if low > high:
                raise PhysicalCommandError(
                    f"Physical passive_schedule scope has {base}_min_w > max_w")
            if abs(low) > PASSIVE_SCHEDULE_MAX_ABS_W or abs(high) > PASSIVE_SCHEDULE_MAX_ABS_W:
                raise PhysicalCommandError(
                    f"Physical passive_schedule {base} bounds must stay within "
                    f"±{PASSIVE_SCHEDULE_MAX_ABS_W} W")
            bounds.append((field, (low, high)))
        return PhysicalCommandScope(
            kind="passive_schedule",
            register_address=PASSIVE_SCHEDULE_REGISTER_ADDRESS,
            register_width=PASSIVE_SCHEDULE_REGISTER_WIDTH,
            function_code=COMMAND_FUNCTION_CODE,
            schedule_bounds=tuple(bounds))
    if kind == "passive_schedule_extended":
        bound_fields = tuple(
            f"{field[:-2]}_{side}_w"
            for field in PASSIVE_EXTENDED_FIELDS
            for side in ("min", "max"))
        allowed = {"kind", "register_address", "width", "function_code",
                   "require_blo_le_bup", *bound_fields}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise PhysicalCommandError(
                "Physical passive_schedule_extended scope has unsupported field(s): "
                + ", ".join(unknown))
        if register_address != PASSIVE_EXTENDED_REGISTER_ADDRESS or \
                isinstance(register_address, bool):
            raise PhysicalCommandError(
                "Physical passive_schedule_extended scope requires register 0x1187")
        if isinstance(width, bool) or width != PASSIVE_EXTENDED_REGISTER_WIDTH:
            raise PhysicalCommandError(
                "Physical passive_schedule_extended scope requires exact ten-word width 10")
        if raw.get("require_blo_le_bup", True) is not True:
            raise PhysicalCommandError(
                "Physical passive_schedule_extended scope requires require_blo_le_bup=true")
        bounds = []
        for field in PASSIVE_EXTENDED_FIELDS:
            base = field[:-2] if field.endswith("_w") else field
            low = raw.get(f"{base}_min_w")
            high = raw.get(f"{base}_max_w")
            if (isinstance(low, bool) or not isinstance(low, int) or
                    isinstance(high, bool) or not isinstance(high, int)):
                raise PhysicalCommandError(
                    f"Physical passive_schedule_extended scope requires integer {base} bounds")
            if low > high:
                raise PhysicalCommandError(
                    f"Physical passive_schedule_extended scope has {base}_min_w > max_w")
            if abs(low) > PASSIVE_EXTENDED_MAX_ABS_W or \
                    abs(high) > PASSIVE_EXTENDED_MAX_ABS_W:
                raise PhysicalCommandError(
                    f"Physical passive_schedule_extended {base} bounds must stay within "
                    f"±{PASSIVE_EXTENDED_MAX_ABS_W} W")
            bounds.append((field, (low, high)))
        return PhysicalCommandScope(
            kind="passive_schedule_extended",
            register_address=PASSIVE_EXTENDED_REGISTER_ADDRESS,
            register_width=PASSIVE_EXTENDED_REGISTER_WIDTH,
            function_code=COMMAND_FUNCTION_CODE,
            schedule_bounds=tuple(bounds))
    if kind == "remote_power_block":
        allowed = {"kind", "register_address", "width", "function_code",
                   "field_bounds", "allowed_blocks"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise PhysicalCommandError(
                "Physical remote_power_block scope has unsupported field(s): "
                + ", ".join(unknown))
        if register_address != REMOTE_POWER_BLOCK_ADDRESS or \
                isinstance(register_address, bool):
            raise PhysicalCommandError(
                "Physical remote_power_block scope requires register 0x1105")
        if isinstance(width, bool) or width != REMOTE_POWER_BLOCK_WIDTH:
            raise PhysicalCommandError(
                "Physical remote_power_block scope requires exact five-word width 5")
        raw_bounds = raw.get("field_bounds")
        if not isinstance(raw_bounds, Mapping) or \
                set(raw_bounds) != set(REMOTE_POWER_FIELDS):
            raise PhysicalCommandError(
                "Physical remote_power_block scope requires exact field_bounds "
                "for " + ", ".join(REMOTE_POWER_FIELDS))
        bounds = []
        for field in REMOTE_POWER_FIELDS:
            item = raw_bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise PhysicalCommandError(
                    f"Physical remote_power_block scope requires [min,max] for {field}")
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                raise PhysicalCommandError(
                    f"Physical remote_power_block scope requires integer bounds for {field}")
            if low > high:
                raise PhysicalCommandError(
                    f"Physical remote_power_block scope has {field} min > max")
            max_low, max_high = REMOTE_POWER_MAX_BOUNDS[field]
            if low < max_low or high > max_high:
                raise PhysicalCommandError(
                    f"Physical remote_power_block {field} bounds must stay within "
                    f"{max_low}..{max_high}")
            bounds.append((field, (low, high)))
        bounds_map = dict(bounds)
        exact_blocks: list[tuple[tuple[str, int], ...]] = []
        if "allowed_blocks" in raw:
            raw_blocks = raw.get("allowed_blocks")
            if not isinstance(raw_blocks, (list, tuple)) or not raw_blocks:
                raise PhysicalCommandError(
                    "Physical remote_power_block allowed_blocks must be a non-empty array")
            for index, item in enumerate(raw_blocks):
                if not isinstance(item, Mapping) or \
                        set(item) != set(REMOTE_POWER_FIELDS):
                    raise PhysicalCommandError(
                        "Physical remote_power_block allowed_blocks entry "
                        f"{index} requires exact fields " + ", ".join(REMOTE_POWER_FIELDS))
                values = {field: item.get(field) for field in REMOTE_POWER_FIELDS}
                ok, reason = validate_remote_power_values(values, bounds=bounds_map)
                if not ok:
                    raise PhysicalCommandError(
                        "Physical remote_power_block allowed_blocks entry "
                        f"{index} invalid: {reason}")
                key = tuple((field, int(values[field]))
                            for field in REMOTE_POWER_FIELDS)
                if key in exact_blocks:
                    raise PhysicalCommandError(
                        "Physical remote_power_block allowed_blocks contains duplicate block")
                exact_blocks.append(key)
        return PhysicalCommandScope(
            kind="remote_power_block",
            register_address=REMOTE_POWER_BLOCK_ADDRESS,
            register_width=REMOTE_POWER_BLOCK_WIDTH,
            function_code=COMMAND_FUNCTION_CODE,
            remote_power_bounds=tuple(bounds),
            remote_allowed_blocks=tuple(exact_blocks))
    if kind == "feed_in_limit":
        allowed = {"kind", "register_address", "width", "function_code",
                   "field_bounds"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise PhysicalCommandError(
                "Physical feed_in_limit scope has unsupported field(s): "
                + ", ".join(unknown))
        if register_address != FEED_IN_LIMIT_ADDRESS or \
                isinstance(register_address, bool):
            raise PhysicalCommandError(
                "Physical feed_in_limit scope requires register 0x1023")
        if isinstance(width, bool) or width != FEED_IN_LIMIT_WIDTH:
            raise PhysicalCommandError(
                "Physical feed_in_limit scope requires exact two-word width 2")
        raw_bounds = raw.get("field_bounds")
        if not isinstance(raw_bounds, Mapping) or \
                set(raw_bounds) != set(FEED_IN_LIMIT_FIELDS):
            raise PhysicalCommandError(
                "Physical feed_in_limit scope requires exact field_bounds "
                "for " + ", ".join(FEED_IN_LIMIT_FIELDS))
        bounds = []
        for field in FEED_IN_LIMIT_FIELDS:
            item = raw_bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise PhysicalCommandError(
                    f"Physical feed_in_limit scope requires [min,max] for {field}")
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                raise PhysicalCommandError(
                    f"Physical feed_in_limit scope requires integer bounds for {field}")
            if low > high:
                raise PhysicalCommandError(
                    f"Physical feed_in_limit scope has {field} min > max")
            max_low, max_high = FEED_IN_LIMIT_MAX_BOUNDS[field]
            if low < max_low or high > max_high:
                raise PhysicalCommandError(
                    f"Physical feed_in_limit {field} bounds must stay within "
                    f"{max_low}..{max_high}")
            if field == "feed_in_limitation_mode" and (
                    low < 0 or high > 1):
                raise PhysicalCommandError(
                    "Physical feed_in_limit mode bounds must stay within 0..1 "
                    "(reviewed modes 0 disabled and 1 default feed-in)")
            if field == "feed_in_power_limit_w" and (low < 0 or low % 100 != 0 or
                                                     high % 100 != 0):
                raise PhysicalCommandError(
                    "Physical feed_in_limit power bounds must be non-negative "
                    "multiples of 100 W")
            bounds.append((field, (low, high)))
        return PhysicalCommandScope(
            kind="feed_in_limit",
            register_address=FEED_IN_LIMIT_ADDRESS,
            register_width=FEED_IN_LIMIT_WIDTH,
            function_code=COMMAND_FUNCTION_CODE,
            feed_in_bounds=tuple(bounds))
    if kind == "peak_shaving_thresholds":
        allowed = {"kind", "register_address", "width", "function_code",
                   "field_bounds"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise PhysicalCommandError(
                "Physical peak_shaving_thresholds scope has unsupported field(s): "
                + ", ".join(unknown))
        if register_address != PEAK_SHAVING_ADDRESS or \
                isinstance(register_address, bool):
            raise PhysicalCommandError(
                "Physical peak_shaving_thresholds scope requires register 0x1130")
        if isinstance(width, bool) or width != PEAK_SHAVING_WIDTH:
            raise PhysicalCommandError(
                "Physical peak_shaving_thresholds scope requires exact four-word width 4")
        raw_bounds = raw.get("field_bounds")
        if not isinstance(raw_bounds, Mapping) or \
                set(raw_bounds) != set(PEAK_SHAVING_FIELDS):
            raise PhysicalCommandError(
                "Physical peak_shaving_thresholds scope requires exact field_bounds "
                "for " + ", ".join(PEAK_SHAVING_FIELDS))
        bounds = []
        for field in PEAK_SHAVING_FIELDS:
            item = raw_bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise PhysicalCommandError(
                    f"Physical peak_shaving_thresholds scope requires [min,max] for {field}")
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                raise PhysicalCommandError(
                    f"Physical peak_shaving_thresholds scope requires integer bounds for {field}")
            if low > high:
                raise PhysicalCommandError(
                    f"Physical peak_shaving_thresholds scope has {field} min > max")
            max_low, max_high = PEAK_SHAVING_MAX_BOUNDS[field]
            if low < max_low or high > max_high:
                raise PhysicalCommandError(
                    f"Physical peak_shaving_thresholds {field} bounds must stay within "
                    f"manufacturer-safe {max_low}..{max_high} W")
            bounds.append((field, (low, high)))
        return PhysicalCommandScope(
            kind="peak_shaving_thresholds",
            register_address=PEAK_SHAVING_ADDRESS,
            register_width=PEAK_SHAVING_WIDTH,
            function_code=COMMAND_FUNCTION_CODE,
            peak_shaving_bounds=tuple(bounds))
    raise PhysicalCommandError(f"Unsupported physical command scope kind {kind!r}")


@dataclass(frozen=True)
class PhysicalCommandAuthorization:
    authorization_id: str
    operator: str
    experiment_id: str
    device_id: str
    firmware: str
    protocol_version: str
    gateway_channel: str
    gateway_address: str
    gateway_port: int
    expected_serial_path: str
    command_token_file: str
    issued_at: str
    expires_at: str
    max_commands: int
    max_session_duration_s: int
    operator_on_site: bool
    independent_shutdown_ready: bool
    explicit_write_authorization: bool
    allowed_register_address: int
    allowed_values: tuple[int, ...]
    function_code: int
    allow_fc06: bool = False
    revoked: bool = False
    allowed_commands: tuple[PhysicalCommandScope, ...] = ()
    purpose: str = "experiment"
    experimental_policy: str = DEFAULT_EXPERIMENTAL_POLICY
    recovery_session_id: str | None = None
    recovery_snapshot_sha256: str | None = None
    recovery_original: Mapping[str, int] | None = None

    @property
    def command_scopes(self) -> tuple[PhysicalCommandScope, ...]:
        if self.allowed_commands:
            return self.allowed_commands
        if self.allowed_register_address in (
                PASSIVE_SCHEDULE_REGISTER_ADDRESS, REMOTE_POWER_BLOCK_ADDRESS,
                FEED_IN_LIMIT_ADDRESS, PEAK_SHAVING_ADDRESS):
            raise PhysicalCommandError(
                "Bounded block physical authorization requires allowed_commands scopes")
        return (parse_physical_command_scope({
            "kind": SUPPORTED_COMMAND_POLICIES[self.allowed_register_address]["kind"],
            "register_address": self.allowed_register_address,
            "width": 1,
            "function_code": self.function_code,
            "allowed_values": list(self.allowed_values),
        }),)

    def scope_for(self, register_address: int, register_width: int | None = None):
        for scope in self.command_scopes:
            if scope.register_address == register_address and (
                    register_width is None or scope.register_width == register_width):
                return scope
        return None

    def has_scope(self, register_address: int, register_width: int,
                  allowed_values=None) -> bool:
        scope = self.scope_for(register_address, register_width)
        if scope is None:
            return False
        if allowed_values is not None and                 tuple(sorted(scope.allowed_values)) != tuple(sorted(allowed_values)):
            return False
        return True

    def to_public_dict(self) -> dict[str, Any]:
        scopes = self.command_scopes
        primary = scopes[0]
        policy = (PASSIVE_EXTENDED_POLICY
                  if primary.kind == "passive_schedule_extended"
                  else SUPPORTED_COMMAND_POLICIES[primary.register_address])
        if primary.kind == "feed_in_limit":
            policy = SUPPORTED_COMMAND_POLICIES[FEED_IN_LIMIT_ADDRESS]
        elif primary.kind == "peak_shaving_thresholds":
            policy = SUPPORTED_COMMAND_POLICIES[PEAK_SHAVING_ADDRESS]
        elif primary.kind == "remote_on_off":
            policy = SUPPORTED_COMMAND_POLICIES[REMOTE_ON_OFF_ADDRESS]
        return {
            "authorization_id": self.authorization_id,
            "operator": self.operator,
            "experiment_id": self.experiment_id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "gateway_channel": self.gateway_channel,
            "gateway_address": self.gateway_address,
            "gateway_port": self.gateway_port,
            "expected_serial_path": self.expected_serial_path,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "max_commands": self.max_commands,
            "max_session_duration_s": self.max_session_duration_s,
            "operator_on_site": self.operator_on_site,
            "independent_shutdown_ready": self.independent_shutdown_ready,
            "explicit_write_authorization": self.explicit_write_authorization,
            "allowed_register_address": primary.register_address,
            "allowed_register_hex": f"0x{primary.register_address:04X}",
            "parameter": policy["parameter"],
            "allowed_values": list(primary.allowed_values),
            "allowed_commands": [scope.to_public_dict() for scope in scopes],
            "function_code": self.function_code,
            "allow_fc06": False,
            "revoked": bool(self.revoked),
            "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
            "purpose": self.purpose,
            "experimental_policy": self.experimental_policy,
            "recovery_session_id": self.recovery_session_id,
        }


def validate_command_token_file(path: str | Path) -> None:
    """Validate the separate owner-only write credential without exposing it."""
    try:
        token = load_owner_only_token(path)
    except TokenFileError as exc:
        raise PhysicalCommandError(f"Physical command token file invalid: {exc}") from exc
    if not token:
        raise PhysicalCommandError("Physical command token must be non-empty")


def authorization_path(explicit_path=None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env = os.environ.get(AUTHORIZATION_ENV)
    return Path(env if env else DEFAULT_AUTHORIZATION_FILE).expanduser()


def authorization_path_for(device_id: str, explicit_path=None) -> Path:
    """Return a device-specific authorization path preserving ARI legacy path."""
    base = authorization_path(explicit_path)
    if device_id == PHYSICAL_DEVICE_ID:
        return base
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(device_id or "device")).strip("._") or "device"
    return base.with_name(f"{base.stem}-{safe}{base.suffix}")


def load_physical_command_authorization(
    path: str | Path | None, *, now: datetime | None = None,
    expected_device_id: str | None = None,
    expected_firmware: str | None = None,
    expected_protocol_version: str | None = None,
    expected_gateway_channel: str | None = None,
    expected_slave_id: int | None = None,
) -> PhysicalCommandAuthorization | None:
    """Load and validate the short-lived owner-only authorization file.

    Missing file means no physical write authorization (the normal deployed
    state before separate explicit confirmation).  Invalid/expired/over-long
    authorization raises PhysicalCommandError so callers fail closed.
    """
    if path is None:
        return None
    path = Path(path).expanduser()
    if not path.exists():
        return None
    try:
        info = path.stat()
    except OSError as exc:
        raise PhysicalCommandError(f"Cannot inspect physical authorization: {exc}") from exc
    if info.st_mode & 0o077:
        raise PhysicalCommandError(
            "Physical authorization file permissions must be owner-only (chmod 600)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PhysicalCommandError(f"Invalid physical authorization JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise PhysicalCommandError("Physical authorization must be a JSON object")
    required = (
        "authorization_id", "operator", "experiment_id", "device_id",
        "firmware", "protocol_version", "gateway_channel", "gateway_address",
        "gateway_port", "expected_serial_path", "command_token_file",
        "issued_at", "expires_at", "max_commands", "max_session_duration_s",
        "operator_on_site", "independent_shutdown_ready",
        "explicit_write_authorization", "function_code")
    missing = [key for key in required if key not in data]
    if missing:
        raise PhysicalCommandError(
            "Physical authorization missing field(s): " + ", ".join(missing))
    allowed_fields = set(required) | {
        "allow_fc06", "revoked", "allowed_register_address", "allowed_values",
        "allowed_commands", "purpose", "experimental_policy",
        "recovery_session_id", "recovery_snapshot_sha256", "recovery_original"}
    if "allowed_commands" not in data and not (
            "allowed_register_address" in data and "allowed_values" in data):
        raise PhysicalCommandError(
            "Physical authorization requires allowed_commands or "
            "allowed_register_address/allowed_values")
    unknown = sorted(set(data) - allowed_fields)
    if unknown:
        raise PhysicalCommandError(
            "Physical authorization has unsupported field(s): " + ", ".join(unknown))
    for key in ("authorization_id", "operator", "experiment_id",
                "expected_serial_path", "command_token_file"):
        if not isinstance(data[key], str) or not data[key].strip() or len(data[key]) > 512:
            raise PhysicalCommandError(f"Physical authorization {key} must be bounded text")
    for key, limit in (("device_id", 128), ("firmware", 128),
                       ("protocol_version", 64), ("gateway_channel", 128)):
        value = data[key]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise PhysicalCommandError(
                f"Physical authorization {key} must be bounded non-empty text")
    if expected_device_id is not None and data["device_id"] != expected_device_id:
        raise PhysicalCommandError(
            "Physical authorization device does not match selected inverter")
    if expected_firmware is not None and data["firmware"] != expected_firmware:
        raise PhysicalCommandError(
            "Physical authorization firmware does not match selected inverter")
    if expected_protocol_version is not None and \
            data["protocol_version"] != expected_protocol_version:
        raise PhysicalCommandError(
            "Physical authorization protocol does not match selected inverter")
    if expected_gateway_channel is not None and \
            data["gateway_channel"] != expected_gateway_channel:
        raise PhysicalCommandError(
            "Physical authorization gateway_channel does not match selected inverter")
    if expected_slave_id is not None and expected_slave_id != 1:
        raise PhysicalCommandError(
            "Physical authorization selected slave_id must be exact 1")
    if not isinstance(data["expected_serial_path"], str) or not data[
            "expected_serial_path"].startswith("/dev/serial/by-id/"):
        raise PhysicalCommandError(
            "Physical authorization requires exact /dev/serial/by-id/... serial path")
    address = data["gateway_address"]
    if not isinstance(address, str) or not address.strip() or not is_loopback_host(address):
        raise PhysicalCommandError(
            "Physical authorization gateway_address must be loopback for the SSH tunnel")
    port = data["gateway_port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise PhysicalCommandError("Physical authorization gateway_port must be 1..65535")
    if data["function_code"] != COMMAND_FUNCTION_CODE:
        raise PhysicalCommandError("Physical authorization function code must be FC16")
    if "allowed_commands" in data:
        if "allowed_register_address" in data or "allowed_values" in data:
            raise PhysicalCommandError(
                "Physical authorization must not mix allowed_commands with legacy "
                "allowed_register_address/allowed_values")
        raw_scopes = data["allowed_commands"]
        if not isinstance(raw_scopes, list) or not raw_scopes:
            raise PhysicalCommandError(
                "Physical authorization allowed_commands must be a non-empty array")
        scopes = tuple(parse_physical_command_scope(item) for item in raw_scopes)
        keys = [(scope.register_address, scope.register_width) for scope in scopes]
        if len(set(keys)) != len(keys):
            raise PhysicalCommandError(
                "Physical authorization allowed_commands contains duplicate scope")
    else:
        scope = parse_physical_command_scope({
            "register_address": data["allowed_register_address"],
            "width": 1,
            "function_code": data["function_code"],
            "allowed_values": data["allowed_values"],
        })
        scopes = (scope,)
    purpose = data.get("purpose", "experiment")
    if purpose not in ("experiment", "restore_only"):
        raise PhysicalCommandError("Physical authorization purpose is invalid")
    try:
        # Authorizations persisted before the policy field existed were strict
        # battery-charging grants; preserve that semantics rather than silently
        # reclassifying them as the new characterization default.
        experimental_policy = normalize_experimental_policy(
            data.get("experimental_policy"),
            default=LEGACY_EXPERIMENTAL_POLICY)
    except ValueError as exc:
        raise PhysicalCommandError(str(exc)) from exc
    if purpose == "restore_only":
        original = data.get("recovery_original")
        base_original_keys = {"energy_storage_mode", *PASSIVE_SCHEDULE_FIELDS}
        extended_original_keys = {"energy_storage_mode", *PASSIVE_EXTENDED_FIELDS}
        remote_original_keys = set(REMOTE_POWER_FIELDS)
        feed_in_original_keys = set(FEED_IN_LIMIT_FIELDS)
        peak_shaving_original_keys = set(PEAK_SHAVING_FIELDS)
        allowed_original_key_sets = []
        for base_keys in (base_original_keys, extended_original_keys):
            for optional_keys in (
                    set(), remote_original_keys, feed_in_original_keys,
                    peak_shaving_original_keys,
                    remote_original_keys | feed_in_original_keys,
                    remote_original_keys | peak_shaving_original_keys,
                    feed_in_original_keys | peak_shaving_original_keys,
                    remote_original_keys | feed_in_original_keys |
                    peak_shaving_original_keys):
                allowed_original_key_sets.append(base_keys | optional_keys)
        original_set = set(original) if isinstance(original, Mapping) else set()
        has_unbalanced_original = "unbalanced_support" in original_set
        has_remote_on_off_original = REMOTE_ON_OFF_FIELD in original_set
        optional_original_keys = set()
        if has_unbalanced_original:
            optional_original_keys.add("unbalanced_support")
        if has_remote_on_off_original:
            optional_original_keys.add(REMOTE_ON_OFF_FIELD)
        original_set_without_optional = original_set - optional_original_keys
        if not isinstance(original, Mapping) or \
                original_set_without_optional not in allowed_original_key_sets or \
                any(isinstance(v, bool) or not isinstance(v, int)
                    for v in original.values()) or \
                original["energy_storage_mode"] not in OPERATING_MODE_ALLOWED_VALUES or \
                (has_unbalanced_original and
                 original.get("unbalanced_support") not in COMMAND_ALLOWED_VALUES) or \
                (has_remote_on_off_original and
                 validate_remote_on_off_value(
                     original.get(REMOTE_ON_OFF_FIELD))[0] is False):
            raise PhysicalCommandError("Restoration authorization requires exact original mode and schedule")
        has_remote_original = bool(original_set & remote_original_keys)
        has_extended_original = (
            "allowed_feed_in_w" in original_set and
            "allowed_grid_import_w" in original_set)
        has_feed_in_original = bool(original_set & feed_in_original_keys)
        has_peak_shaving_original = bool(
            original_set & peak_shaving_original_keys)
        if has_peak_shaving_original and not \
                peak_shaving_original_keys.issubset(original_set):
            raise PhysicalCommandError(
                "Restoration authorization requires exact original Peak Shaving thresholds")
        if has_remote_original:
            remote_original = {field: original[field]
                               for field in REMOTE_POWER_FIELDS}
            ok, reason = validate_remote_power_values(remote_original)
            if not ok:
                raise PhysicalCommandError(
                    "Restoration authorization remote original is invalid: " + str(reason))
        if has_feed_in_original:
            feed_in_original = {field: original[field]
                                for field in FEED_IN_LIMIT_FIELDS}
            ok, reason = validate_feed_in_limit_values(feed_in_original)
            if not ok:
                raise PhysicalCommandError(
                    "Restoration authorization feed-in limit original is invalid: "
                    + str(reason))
        if has_peak_shaving_original:
            peak_original = {field: original[field]
                             for field in PEAK_SHAVING_FIELDS}
            ok, reason = validate_peak_shaving_values(peak_original)
            if not ok:
                raise PhysicalCommandError(
                    "Restoration authorization Peak Shaving original is invalid: "
                    + str(reason))
        if has_extended_original and original["blo_w"] > original["bup_w"]:
            raise PhysicalCommandError(
                "Restoration authorization original Blo must be <= Bup")
        session_id = data.get("recovery_session_id")
        digest = data.get("recovery_snapshot_sha256")
        if (not isinstance(session_id, str) or not session_id or
                not isinstance(digest, str) or len(digest) != 64 or
                any(c not in "0123456789abcdef" for c in digest)):
            raise PhysicalCommandError("Restoration authorization requires session and snapshot binding")
        expected_addresses = {
            OPERATING_MODE_REGISTER_ADDRESS, PASSIVE_SCHEDULE_REGISTER_ADDRESS}
        if has_remote_original:
            expected_addresses.add(REMOTE_POWER_BLOCK_ADDRESS)
        if has_feed_in_original:
            expected_addresses.add(FEED_IN_LIMIT_ADDRESS)
        if has_peak_shaving_original:
            expected_addresses.add(PEAK_SHAVING_ADDRESS)
        if has_unbalanced_original:
            expected_addresses.add(COMMAND_REGISTER_ADDRESS)
        if has_remote_on_off_original:
            expected_addresses.add(REMOTE_ON_OFF_ADDRESS)
        if set((scope.register_address for scope in scopes)) != expected_addresses:
            raise PhysicalCommandError(
                "Restoration authorization requires only mode and schedule scopes"
                + (" plus exact remote power block" if has_remote_original else "")
                + (" plus exact feed-in limit block" if has_feed_in_original else "")
                + (" plus exact Peak Shaving thresholds block"
                   if has_peak_shaving_original else "")
                + (" plus exact Unbalanced Support scope"
                   if has_unbalanced_original else "")
                + (" plus exact remote on/off scope"
                   if has_remote_on_off_original else ""))
        schedule_scope = next(scope for scope in scopes
                              if scope.register_address == PASSIVE_SCHEDULE_REGISTER_ADDRESS)
        if has_extended_original:
            if schedule_scope.kind != "passive_schedule_extended" or \
                    schedule_scope.register_width != PASSIVE_EXTENDED_REGISTER_WIDTH:
                raise PhysicalCommandError(
                    "Restoration extended schedule scope must be exact ten-word 0x1187/10")
            schedule_fields = PASSIVE_EXTENDED_FIELDS
        else:
            if schedule_scope.kind != "passive_schedule" or \
                    schedule_scope.register_width != PASSIVE_SCHEDULE_REGISTER_WIDTH:
                raise PhysicalCommandError(
                    "Restoration schedule scope must be exact six-word 0x1187/6")
            schedule_fields = PASSIVE_SCHEDULE_FIELDS
        if any(schedule_scope.bounds_dict[field] != (original[field], original[field])
               for field in schedule_fields):
            raise PhysicalCommandError("Restoration schedule scope must match exact captured original")
        mode_scope = next(scope for scope in scopes
                          if scope.register_address == OPERATING_MODE_REGISTER_ADDRESS)
        if mode_scope.kind != "operating_mode":
            raise PhysicalCommandError("Restoration mode scope kind is invalid")
        if original["energy_storage_mode"] not in mode_scope.allowed_values:
            raise PhysicalCommandError(
                "Restoration mode scope must include the captured original mode")
        if has_remote_original:
            remote_scope = next(scope for scope in scopes
                                if scope.register_address == REMOTE_POWER_BLOCK_ADDRESS)
            if remote_scope.kind != "remote_power_block" or any(
                    remote_scope.bounds_dict[field] != (original[field], original[field])
                    for field in REMOTE_POWER_FIELDS):
                raise PhysicalCommandError(
                    "Restoration remote power scope must match exact captured original")
        if has_feed_in_original:
            feed_in_scope = next(scope for scope in scopes
                                 if scope.register_address == FEED_IN_LIMIT_ADDRESS)
            if feed_in_scope.kind != "feed_in_limit" or any(
                    feed_in_scope.bounds_dict[field] != (original[field], original[field])
                    for field in FEED_IN_LIMIT_FIELDS):
                raise PhysicalCommandError(
                    "Restoration feed-in limit scope must match exact captured original")
        if has_peak_shaving_original:
            peak_scope = next(scope for scope in scopes
                              if scope.register_address == PEAK_SHAVING_ADDRESS)
            if peak_scope.kind != "peak_shaving_thresholds" or \
                    peak_scope.register_width != PEAK_SHAVING_WIDTH or any(
                        peak_scope.bounds_dict[field] !=
                        (original[field], original[field])
                        for field in PEAK_SHAVING_FIELDS):
                raise PhysicalCommandError(
                    "Restoration Peak Shaving scope must match exact captured original")
        if has_unbalanced_original:
            unbalanced_scope = next(
                scope for scope in scopes
                if scope.register_address == COMMAND_REGISTER_ADDRESS)
            if unbalanced_scope.kind != "unbalanced_support" or \
                    unbalanced_scope.allowed_values != tuple(
                        sorted(COMMAND_ALLOWED_VALUES)):
                raise PhysicalCommandError(
                    "Restoration Unbalanced Support scope is invalid")
        if has_remote_on_off_original:
            remote_on_off_scope = next(
                scope for scope in scopes
                if scope.register_address == REMOTE_ON_OFF_ADDRESS)
            if remote_on_off_scope.kind != "remote_on_off" or \
                    remote_on_off_scope.register_width != REMOTE_ON_OFF_WIDTH or \
                    remote_on_off_scope.allowed_values != tuple(
                        sorted(REMOTE_ON_OFF_ALLOWED_VALUES)):
                raise PhysicalCommandError(
                    "Restoration remote on/off scope is invalid")
        expected_commands = (RESTORATION_MAX_COMMANDS +
                             (1 if has_remote_original else 0) +
                             (1 if has_feed_in_original else 0) +
                             (1 if has_peak_shaving_original else 0) +
                             (1 if has_unbalanced_original else 0) +
                             (1 if has_remote_on_off_original else 0))
        # One additional command is permitted when an explicit temporary
        # Passive transition is required before restoring a non-original
        # schedule while the session already returned to Self-use.
        if data["max_commands"] not in (expected_commands, expected_commands + 1):
            raise PhysicalCommandError(
                "Restoration authorization permits at most "
                f"{expected_commands} physical writes"
                " (plus one temporary Passive prerequisite when required)")
    elif any(key in data for key in ("recovery_session_id", "recovery_snapshot_sha256",
                                      "recovery_original")):
        raise PhysicalCommandError("Experiment authorization must not carry restoration binding")
    register_address = scopes[0].register_address
    expected_values = list(scopes[0].allowed_values)
    if scopes[0].kind in ("passive_schedule", "passive_schedule_extended",
                          "remote_power_block", "feed_in_limit",
                          "peak_shaving_thresholds"):
        expected_values = []
    for key in ("operator_on_site", "independent_shutdown_ready",
                "explicit_write_authorization"):
        if data[key] is not True:
            raise PhysicalCommandError(f"Physical authorization requires {key}=true")
    if data.get("allow_fc06", False) is not False:
        raise PhysicalCommandError("FC06 is not authorized for physical commissioning")
    issued = parse_timestamp(data["issued_at"])
    expires = parse_timestamp(data["expires_at"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if issued is None or expires is None or expires <= issued:
        raise PhysicalCommandError("Physical authorization timestamps are invalid")
    validity_limit = (RESTORATION_MAX_VALIDITY_S
                      if purpose == "restore_only" else MAX_AUTHORIZATION_VALIDITY_S)
    if (expires - issued).total_seconds() > validity_limit:
        raise PhysicalCommandError(
            "Physical authorization validity exceeds short-lived maximum "
            f"({validity_limit:g} seconds)")
    if current < issued or current >= expires:
        raise PhysicalCommandError("Physical authorization is not currently valid")
    max_commands = data["max_commands"]
    if isinstance(max_commands, bool) or not isinstance(max_commands, int) or \
            not 1 <= max_commands <= MAX_SESSION_COMMANDS:
        raise PhysicalCommandError(
            f"Physical authorization max_commands must be 1..{MAX_SESSION_COMMANDS}")
    duration = data["max_session_duration_s"]
    duration_limit = (RESTORATION_MAX_SESSION_DURATION_S
                      if purpose == "restore_only" else MAX_SESSION_DURATION_S)
    if isinstance(duration, bool) or not isinstance(duration, int) or \
            not 1 <= duration <= duration_limit:
        raise PhysicalCommandError(
            f"Physical authorization max_session_duration_s must be 1.."
            f"{duration_limit} seconds"
            + (f" ({duration_limit // 60} minutes)" if purpose != "restore_only" else ""))
    if data.get("revoked") is True:
        raise PhysicalCommandError("Physical authorization is revoked")
    return PhysicalCommandAuthorization(
        authorization_id=data["authorization_id"], operator=data["operator"],
        experiment_id=data["experiment_id"], device_id=data["device_id"],
        firmware=data["firmware"], protocol_version=data["protocol_version"],
        gateway_channel=data["gateway_channel"], gateway_address=address.strip(),
        gateway_port=port, expected_serial_path=data["expected_serial_path"],
        command_token_file=str(Path(data["command_token_file"]).expanduser()),
        issued_at=data["issued_at"], expires_at=data["expires_at"],
        max_commands=max_commands, max_session_duration_s=duration,
        operator_on_site=True, independent_shutdown_ready=True,
        explicit_write_authorization=True,
        allowed_register_address=register_address,
        allowed_values=tuple(expected_values), function_code=COMMAND_FUNCTION_CODE,
        allowed_commands=scopes, purpose=purpose,
        experimental_policy=experimental_policy,
        recovery_session_id=data.get("recovery_session_id"),
        recovery_snapshot_sha256=data.get("recovery_snapshot_sha256"),
        recovery_original=(dict(data["recovery_original"])
                           if purpose == "restore_only" else None))


def _response_flag(envelope: Mapping[str, Any], key: str):
    value = envelope.get(key)
    return value if isinstance(value, bool) else None


class PhysicalCommandClient:
    """Blocking HTTP client for the exact gateway command endpoints only."""

    def __init__(self, *, address: str, port: int, gateway_channel: str,
                 slave_id: int, device_id: str, firmware: str,
                 protocol_version: str, token_file: str,
                 register_address: int = COMMAND_REGISTER_ADDRESS,
                 allowed_values: tuple[int, ...] = COMMAND_ALLOWED_VALUES,
                 register_width: int = 1,
                 command_scopes: tuple[PhysicalCommandScope, ...] | None = None,
                 schedule_bounds: Mapping[str, tuple[int, int]] | None = None,
                 feed_in_bounds: Mapping[str, tuple[int, int]] | None = None,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0):
        if command_scopes is not None:
            scopes = tuple(command_scopes)
            if not scopes:
                raise PhysicalCommandError("Physical command client requires at least one scope")
        elif register_address == PASSIVE_SCHEDULE_REGISTER_ADDRESS:
            if schedule_bounds is None:
                raise PhysicalCommandError(
                    "Physical passive schedule client requires explicit schedule_bounds")
            extended = register_width == PASSIVE_EXTENDED_REGISTER_WIDTH
            fields = (PASSIVE_EXTENDED_FIELDS if extended
                      else PASSIVE_SCHEDULE_FIELDS)
            raw = {"kind": ("passive_schedule_extended" if extended
                            else "passive_schedule"),
                   "register_address": register_address,
                   "width": register_width, "function_code": COMMAND_FUNCTION_CODE}
            for field in fields:
                low, high = schedule_bounds[field]
                base = field[:-2] if field.endswith("_w") else field
                raw[f"{base}_min_w"] = low
                raw[f"{base}_max_w"] = high
            scope = parse_physical_command_scope(raw)
            scopes = (scope,)
        else:
            policy = command_policy_for(register_address, allowed_values,
                                        register_width)
            if register_width != policy["width"]:
                raise PhysicalCommandError(
                    f"Physical command width for 0x{register_address:04X} must be exact "
                    f"{policy['width']}")
            if policy["kind"] == "feed_in_limit":
                if feed_in_bounds is None:
                    raise PhysicalCommandError(
                        "Physical feed-in limit client requires explicit field_bounds")
                scope = parse_physical_command_scope({
                    "kind": "feed_in_limit",
                    "register_address": register_address,
                    "width": register_width,
                    "function_code": COMMAND_FUNCTION_CODE,
                    "field_bounds": {
                        field: list(bounds)
                        for field, bounds in feed_in_bounds.items()}})
            else:
                scope = parse_physical_command_scope({
                    "kind": policy["kind"], "register_address": register_address,
                    "width": register_width, "function_code": COMMAND_FUNCTION_CODE,
                    "allowed_values": list(allowed_values)})
            scopes = (scope,)
        if not is_loopback_host(address) and not use_tls:
            raise PhysicalCommandError(
                "Plaintext physical command client is loopback/SSH-tunnel only")
        self.address = address
        self.port = int(port)
        self.gateway_channel = gateway_channel
        self.slave_id = slave_id
        self.device_id = device_id
        self.firmware = firmware
        self.protocol_version = protocol_version
        self.scopes = scopes
        self.register_address = int(scopes[0].register_address)
        self.register_width = int(scopes[0].register_width)
        self.allowed_values = tuple(sorted(scopes[0].allowed_values))
        self.use_tls = bool(use_tls)
        self.ca_file = ca_file
        self.network_timeout_s = float(network_timeout_s)
        try:
            self._token = load_owner_only_token(token_file)
        except TokenFileError as exc:
            raise PhysicalCommandError(f"Physical command token invalid: {exc}") from exc
        self._ssl_context = None
        if use_tls:
            self._ssl_context = ssl.create_default_context(cafile=ca_file)
            self._ssl_context.check_hostname = True
            self._ssl_context.verify_mode = ssl.CERT_REQUIRED
        self._ownership: dict[str, Any] | None = None
        self._ownership_client_instance: CommandOwnershipClient | None = None

    def _ownership_client(self) -> CommandOwnershipClient:
        if self._ownership_client_instance is None:
            try:
                self._ownership_client_instance = CommandOwnershipClient(
                    address=self.address, port=self.port,
                    device_id=self.device_id, firmware=self.firmware,
                    protocol_version=self.protocol_version,
                    gateway_channel=self.gateway_channel,
                    slave_id=self.slave_id, token=self._token,
                    use_tls=self.use_tls, ca_file=self.ca_file,
                    network_timeout_s=self.network_timeout_s)
            except CommandOwnershipClientError as exc:
                raise PhysicalCommandError(str(exc)) from exc
        return self._ownership_client_instance

    @staticmethod
    def _ownership_transport_error(
            exc: CommandOwnershipClientError) -> PhysicalCommandTransportError:
        return PhysicalCommandTransportError(
            str(exc), category=exc.category, envelope=exc.envelope,
            status=exc.status, physical_transmission=False,
            outcome_unknown=exc.outcome_unknown, write_acknowledged=False)

    @staticmethod
    def _lease_record(lease: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: lease.get(key) for key in (
                "lease_id", "channel", "slave_id", "device_id", "firmware",
                "protocol_version", "mode", "owner_id", "ttl_s",
                "acquired_at", "renewed_at", "remaining_s")
        }

    def acquire_ownership(self, *, owner_id: str,
                          mode: str = "manual_control",
                          ttl_s: float = 120.0,
                          reason: str | None = None) -> dict[str, Any]:
        if self._ownership is not None:
            raise PhysicalCommandError(
                "Command ownership lease is already active on this client")
        try:
            envelope = self._ownership_client().acquire(
                mode=mode, owner_id=owner_id, ttl_s=ttl_s, reason=reason)
        except CommandOwnershipClientError as exc:
            raise self._ownership_transport_error(exc) from exc
        self._ownership = self._lease_record(envelope["ownership"])
        return envelope

    def renew_ownership(self, *, ttl_s: float = 120.0,
                        reason: str | None = None) -> dict[str, Any]:
        if self._ownership is None:
            raise PhysicalCommandError(
                "Command ownership lease is not active on this client")
        old = dict(self._ownership)
        try:
            envelope = self._ownership_client().acquire(
                mode=old["mode"], owner_id=old["owner_id"], ttl_s=ttl_s,
                reason=reason)
        except CommandOwnershipClientError as exc:
            raise self._ownership_transport_error(exc) from exc
        lease = dict(envelope["ownership"])
        self._ownership = self._lease_record(lease)
        return envelope

    def release_ownership(self, *, reason: str | None = None
                          ) -> dict[str, Any] | None:
        if self._ownership is None:
            return None
        lease = dict(self._ownership)
        try:
            envelope = self._ownership_client().release(
                lease_id=lease["lease_id"], owner_id=lease["owner_id"],
                mode=lease["mode"], reason=reason)
        except CommandOwnershipClientError as exc:
            raise self._ownership_transport_error(exc) from exc
        self._ownership = None
        return envelope

    @property
    def ownership(self) -> dict[str, Any] | None:
        return dict(self._ownership) if self._ownership is not None else None

    def _ownership_payload(self) -> dict[str, str]:
        if self._ownership is None:
            raise PhysicalCommandError(
                "Gateway command ownership lease is required before command readback/write")
        return {
            "lease_id": str(self._ownership["lease_id"]),
            "owner_id": str(self._ownership["owner_id"]),
            "mode": str(self._ownership["mode"]),
        }

    def _post_envelope(self, path: str, payload: Mapping[str, Any]
                       ) -> tuple[dict[str, Any], int]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Connection": "close",
        }
        if self.use_tls:
            connection = http.client.HTTPSConnection(
                self.address, self.port, timeout=self.network_timeout_s,
                context=self._ssl_context)
        else:
            connection = http.client.HTTPConnection(
                self.address, self.port, timeout=self.network_timeout_s)
        sent = False
        try:
            connection.request("POST", path, body=body, headers=headers)
            sent = True
            response = connection.getresponse()
            raw = response.read(65536)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            raise PhysicalCommandTransportError(
                f"Physical command network timeout: {exc}",
                category="network_timeout",
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise PhysicalCommandTransportError(
                f"Physical command transport failure: {type(exc).__name__}: {exc}",
                category="transport_error",
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent)) from exc
        finally:
            try:
                connection.close()
            except Exception:
                pass
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PhysicalCommandTransportError(
                f"Gateway command returned invalid JSON (HTTP {status})",
                category="invalid_response", status=status,
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent)) from exc
        if not isinstance(envelope, dict):
            raise PhysicalCommandTransportError(
                "Gateway command response must be a JSON object",
                category="invalid_response", status=status,
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent))
        return envelope, status

    def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        envelope, status = self._post_envelope(path, payload)
        if envelope.get("request_status") != "success":
            category = str(envelope.get("error_category") or "command_failed")
            raise PhysicalCommandTransportError(
                str(envelope.get("error_message") or category),
                category=category, envelope=envelope, status=status,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=bool(envelope.get("outcome_unknown")),
                write_acknowledged=_response_flag(envelope, "write_acknowledged"))
        if envelope.get("protocol") != PROTOCOL_VERSION:
            raise PhysicalCommandTransportError(
                "Gateway command protocol mismatch", category="invalid_response",
                envelope=envelope, status=status,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=True)
        if envelope.get("request_id") != payload.get("request_id"):
            raise PhysicalCommandTransportError(
                "Gateway command request_id mismatch", category="invalid_response",
                envelope=envelope, status=status,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=True)
        for key in ("channel", "slave_id", "register_address"):
            if envelope.get(key) != payload.get(key):
                raise PhysicalCommandTransportError(
                    f"Gateway command response {key} mismatch",
                    category="invalid_response", envelope=envelope, status=status,
                    physical_transmission=_response_flag(envelope, "physical_transmission"),
                    outcome_unknown=True)
        return envelope

    def _scope_for(self, register_address: int | None = None,
                   register_width: int | None = None, *,
                   scalar_only: bool = False) -> PhysicalCommandScope:
        candidates = list(self.scopes)
        if register_address is not None:
            candidates = [scope for scope in candidates
                          if scope.register_address == register_address]
        if register_width is not None:
            candidates = [scope for scope in candidates
                          if scope.register_width == register_width]
        if scalar_only:
            candidates = [scope for scope in candidates
                          if scope.kind not in ("passive_schedule",
                                                "passive_schedule_extended",
                                                "remote_power_block",
                                                "feed_in_limit")]
        if len(candidates) != 1:
            raise PhysicalCommandError(
                "Physical command client scope is missing or ambiguous")
        return candidates[0]

    def _base_payload(self, request_id: str, scope: PhysicalCommandScope) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "request_id": request_id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "channel": self.gateway_channel,
            "slave_id": self.slave_id,
            "register_address": scope.register_address,
            "quantity": scope.register_width,
        }

    def readback(self, *, register_address: int | None = None,
                 register_width: int | None = None,
                 request_id: str | None = None) -> dict[str, Any]:
        scope = self._scope_for(register_address, register_width)
        request_id = request_id or str(uuid.uuid4())
        payload = {
            **self._base_payload(request_id, scope),
            "ownership": self._ownership_payload(),
        }
        envelope = self._post(READBACK_ENDPOINT, payload)
        if envelope.get("operation") != "readback":
            raise PhysicalCommandTransportError(
                "Gateway response is not a command readback",
                category="invalid_response", envelope=envelope,
                physical_transmission=False, outcome_unknown=True)
        words = envelope.get("raw_words")
        if not isinstance(words, list) or len(words) != scope.register_width or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in words):
            raise PhysicalCommandTransportError(
                "Gateway command readback raw_words are invalid",
                category="invalid_response", envelope=envelope,
                physical_transmission=False, outcome_unknown=True)
        if envelope.get("physical_transmission") is True:
            raise PhysicalCommandTransportError(
                "Gateway readback unexpectedly claims physical write transmission",
                category="invalid_response", envelope=envelope,
                physical_transmission=True, outcome_unknown=True)
        return envelope

    def write_words(self, words, *, register_address: int | None = None,
                    register_width: int | None = None,
                    nonce: str | None = None,
                    request_id: str | None = None) -> dict[str, Any]:
        scope = self._scope_for(register_address, register_width)
        words = list(words)
        if not scope.validate_words(words):
            raise PhysicalCommandError(
                f"Physical command words for 0x{scope.register_address:04X}/{scope.register_width} "
                "are outside the authorized scope")
        request_id = request_id or str(uuid.uuid4())
        nonce = nonce or str(uuid.uuid4())
        payload = {
            **self._base_payload(request_id, scope),
            "ownership": self._ownership_payload(),
            "nonce": nonce,
            "function_code": COMMAND_FUNCTION_CODE,
            "words": words,
        }
        envelope = self._post(WRITE_ENDPOINT, payload)
        if (envelope.get("operation") != "write" or
                envelope.get("function_code") != COMMAND_FUNCTION_CODE or
                envelope.get("register_address") != scope.register_address or
                envelope.get("quantity") != scope.register_width or
                envelope.get("words") != words or
                envelope.get("write_acknowledged") is not True or
                envelope.get("physical_transmission") is not True or
                envelope.get("device_id") != self.device_id or
                envelope.get("firmware") != self.firmware or
                envelope.get("protocol_version") != self.protocol_version):
            raise PhysicalCommandTransportError(
                "Gateway write response failed exact command verification",
                category="invalid_response", envelope=envelope,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=True,
                write_acknowledged=_response_flag(envelope, "write_acknowledged"))
        readback = envelope.get("readback_raw_words")
        if (not isinstance(readback, list) or
                len(readback) != scope.register_width or
                any(isinstance(w, bool) or not isinstance(w, int) or
                    not 0 <= w <= 0xFFFF for w in readback)):
            raise PhysicalCommandTransportError(
                "Gateway write response lacks valid readback words",
                category="invalid_response", envelope=envelope,
                physical_transmission=True, outcome_unknown=True,
                write_acknowledged=True)
        return envelope

    def write(self, value: int, *, nonce: str | None = None,
              request_id: str | None = None) -> dict[str, Any]:
        scope = self._scope_for(scalar_only=True)
        if isinstance(value, bool) or value not in scope.allowed_values:
            raise PhysicalCommandError(
                f"Physical command value for 0x{scope.register_address:04X} must be "
                f"one of {scope.allowed_values}")
        return self.write_words([value], register_address=scope.register_address,
                                register_width=scope.register_width,
                                nonce=nonce, request_id=request_id)


def _identity_blockers(block, authorization, *, device_id: str, firmware: str,
                       protocol_version: str | None = None,
                       gateway_channel: str | None = None,
                       expected_channel: str | None = None) -> None:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")
        return
    if authorization is None:
        return
    if authorization.device_id != device_id or \
            authorization.firmware != firmware or (
                protocol_version is not None and
                authorization.protocol_version != protocol_version):
        block("physical_authorization_identity_mismatch",
              "Physical authorization identity does not match selected inverter")
    expected = expected_channel if expected_channel is not None else gateway_channel
    if expected is not None:
        if authorization.gateway_channel != expected:
            block("physical_authorization_scope_mismatch",
                  "Physical authorization gateway channel does not match selected inverter")
    elif not isinstance(authorization.gateway_channel, str) or \
            not authorization.gateway_channel.strip():
        block("physical_authorization_scope_mismatch",
              "Physical authorization lacks a gateway channel")


def exact_changes_summary(original: Mapping[str, Any],
                          proposed: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    keys = set(original) | set(proposed)
    return {key: {"original": original.get(key), "proposed": proposed.get(key)}
            for key in sorted(keys) if original.get(key) != proposed.get(key)}


_REQUIRED_CONTROL_BASE_MEASUREMENTS = (
    "pcc_active_power_total_w", "pcc_l1_active_power_w",
    "pcc_l2_active_power_w", "pcc_l3_active_power_w",
    "inverter_active_power_total_w", "l1_active_power_w",
    "l2_active_power_w", "l3_active_power_w",
    "battery_power_w", "battery_voltage_v", "battery_current_a",
    "battery_soc_pct", "battery_temperature_c", "pv_power_w",
    "dc_bus_voltage_v", "inverter_operating_state",
    "fault_indicators", "bms_alarm_raw")
_PHASE_ACTIVE_POWER_MEASUREMENTS = frozenset({
    "pcc_l1_active_power_w", "pcc_l2_active_power_w", "pcc_l3_active_power_w",
    "l1_active_power_w", "l2_active_power_w", "l3_active_power_w",
})


def _required_control_measurements(frame, warn) -> tuple[str, ...]:
    """Return command-required electrical measurements for this frame.

    Aggregate AC/battery/PV/DC-bus/state/fault/BMS measurements are always
    required. Phase active-power measurements are required only when they are
    not explicitly declared unsupported by the AC capability mask; an explicit
    mask declaration is recorded as an unavailable capability, not treated as
    stale telemetry (which cannot be fixed by refreshing acquisition). Signed
    LOAD total retains its existing 0x0500-mask-dependent requirement.
    """
    measurements = getattr(frame, "measurements", {}) or {}
    required: list[str] = []
    unsupported_phases: list[str] = []
    for name in _REQUIRED_CONTROL_BASE_MEASUREMENTS:
        measurement = measurements.get(name)
        if (name in _PHASE_ACTIVE_POWER_MEASUREMENTS and
                measurement is not None and
                getattr(measurement, "quality", None) == "unsupported"):
            unsupported_phases.append(name)
            continue
        required.append(name)
    if unsupported_phases:
        warn("phase_active_power_capability_unsupported",
             "Phase active power measurement(s) " + ", ".join(unsupported_phases) +
             " are declared unsupported by the AC capability mask; unavailable. "
             "Aggregate grid/inverter/battery and protection measurements remain required.",
             measurements=unsupported_phases)
    load_measurement = measurements.get("load_active_power_total_w")
    if load_measurement is None or getattr(
            load_measurement, "quality", None) != "unsupported":
        required.append("load_active_power_total_w")
    else:
        warn("load_capability_unsupported",
             "Signed AC LOAD total is declared unsupported by the 0x0500 mask; unavailable")
    return tuple(required)


def evaluate_unbalanced_support_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    current_value: Any = None, action: str = "apply",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Command-specific safety/evidence preflight for ``0x1038`` only.

    BMS charge/discharge permission and Passive/watchdog uncertainties are not
    required for this unrelated per-phase support toggle, but active fault or
    BMS protection evidence, stale electrical telemetry, missing mask support,
    unconfirmed Parallel Control=0 and any non-0x1038 change fail closed.
    """
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                not authorization.has_scope(COMMAND_REGISTER_ADDRESS,
                                            COMMAND_REGISTER_WIDTH,
                                            COMMAND_ALLOWED_VALUES):
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not match exact 0x1038 FC16 {0,1}")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")
    elif authorization is None and (
            not isinstance(device_id, str) or not device_id.strip()):
        block("physical_target_identity_mismatch",
              "Physical command target identity is invalid")

    unexpected_changes = sorted(key for key in changes if key != "unbalanced_support")
    if unexpected_changes:
        block("only_unbalanced_support_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected_changes), changed_parameters=unexpected_changes)
    if "unbalanced_support" not in changes:
        block("no_unbalanced_support_change",
              "No proposed Unbalanced Support change is present")
    last_verified = original_value if current_value is None else current_value
    for label, value in (("original", original_value),
                         ("last_verified_applied", last_verified),
                         ("proposed", proposed_value)):
        if isinstance(value, bool) or value not in COMMAND_ALLOWED_VALUES:
            block("unbalanced_support_value_not_allowed",
                  f"{label} value {value!r} is outside exact {{0, 1}}")

    # Persisted capability/configuration evidence.
    capability = evidence.get("capability_evidence") or {}
    config = evidence.get("configuration_readback") or {}
    mask_words = parse_mask_evidence(capability.get("config_basic_mask"))
    if not isinstance(mask_words, (list, tuple)) or len(mask_words) != 4:
        block("config_basic_mask_missing",
              "config_basic_mask capability evidence is missing")
    else:
        self_bits = sum(word << (16 * (3 - i))
                        for i, word in enumerate(mask_words)) & 0xF
        if self_bits != 0xF:
            block("config_basic_mask_self_bits_invalid",
                  "config_basic_mask self bits are clear; capability unknown")
        else:
            mask_value = sum(word << (16 * (3 - i))
                             for i, word in enumerate(mask_words))
            if not ((mask_value >> (COMMAND_REGISTER_ADDRESS - 0x1000)) & 1):
                block("config_basic_mask_unsupported",
                      "config_basic_mask does not declare 0x1038 supported")
    parallel = config.get("parallel_control")
    parallel_value = parallel.get("value") if isinstance(parallel, Mapping) else None
    if parallel_value != 0:
        block("parallel_control_prerequisite_not_confirmed",
              "Parallel Control 0x1035=0 prerequisite is not confirmed by persisted readback",
              observed=parallel_value)
    persisted_unbalanced = config.get("unbalanced_support")
    persisted_value = (persisted_unbalanced.get("value")
                       if isinstance(persisted_unbalanced, Mapping) else None)
    if action == "restore":
        if persisted_value not in (last_verified, proposed_value):
            block("unexpected_physical_unbalanced_support_difference",
                  "Current physical 0x1038 readback differs from last verified "
                  "applied value and from restoration target",
                  persisted=persisted_value,
                  last_verified_applied=last_verified,
                  restoration_target=proposed_value,
                  snapshot_original=original_value)
    elif persisted_value != last_verified:
        block("persisted_unbalanced_support_mismatch",
              "Current physical 0x1038 readback does not match last verified applied value",
              persisted=persisted_value, last_verified_applied=last_verified,
              snapshot_original=original_value)

    # Fresh electrical telemetry and protections from the read-only frame.
    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode = frame.measurements.get("energy_management_mode")
    mode_value = mode.value if mode and mode.usable else None
    mode_applicability = device_function_mode_applicability(
        "unbalanced_support", mode_value, device_id=device_id,
        firmware=firmware, protocol_version=protocol_version)
    if mode_value not in (0, 3):
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is outside documented self-use/Passive scope")
    elif action == "apply" and mode_applicability != APPLICABLE:
        block("operating_mode_applicability_not_verified",
              f"Unbalanced Support applicability in verified operating mode "
              f"{mode_value!r} is not verified; no write permitted without "
              "mode-specific commissioning evidence.",
              observed_mode=mode_value, mode_applicability=mode_applicability)

    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established",
                  read_word_count=read_words,
                  supported_fault_words=supported_words)
        elif not isinstance(supported_words, int):
            warnings.append({
                "code": "fault_map_applicability_unverified",
                "detail": ("Supported fault words read zero, but V1.22 fault map "
                           "applicability to V120005/01.36 remains unverified"),
            })
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved. Word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only; "
                 "runtime configuration unverified), not an established "
                 "unconditional charging prohibition and not treated as harmless; "
                 "other bit meanings remain unresolved. This command does not "
                 "alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "state_tracking": {
            "immutable_original": original_value,
            "last_verified_applied": last_verified,
            "current_physical_observed": persisted_value,
            "proposed": proposed_value,
            "action": action,
        },
        "note": ("Command-specific preflight for exact 0x1038/1 FC16 {0,1}. "
                 "Passive scheduling/watchdog uncertainties, Emonio validation and "
                 "unknown BMS charge-permission registers are not required for this "
                 "unrelated command, but active fault/protection evidence, stale "
                 "electrical measurements, missing mask support and Parallel "
                 "Control!=0 abort."),
    }


def _mask_supports_address(words, mask_address: int, target_address: int,
                           width: int = 1) -> bool:
    if not isinstance(words, (list, tuple)) or len(words) != 4:
        return False
    if any(isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 0xFFFF
           for w in words):
        return False
    value = sum(word << (16 * (3 - i)) for i, word in enumerate(words))
    if (value & 0xF) != 0xF:
        return False
    for address in range(target_address, target_address + width):
        offset = address - mask_address
        if not 0 <= offset < 64 or not ((value >> offset) & 1):
            return False
    return True


def _record_int(record):
    if not isinstance(record, Mapping):
        return None
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def evaluate_operating_mode_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    current_value: Any = None,
    current_verified_at: str | None = None,
    action: str = "apply", now: datetime | None = None,
    allowed_mode_values: Any = None,
) -> dict[str, Any]:
    """Command-specific safety/evidence preflight for exact ``0x1110/1`` FC16.

    The default device scope is Self-use 0 / Passive 3. A reviewed exact
    device identity (ARI V120005/01.36 or Labor V112351/01.08) with
    ``operating_mode`` commissioned may explicitly authorize/mode-4 restore
    through the ``allowed_mode_values=(0, 3, 4)`` call path; persistent
    threshold modification remains independently gated. All other devices
    remain restricted to {0,3}.

    Resolves the operating-mode transition requirements without requiring the
    unrelated 0x1038 installer configuration.  Entering Passive Mode with the
    currently stored Passive scheduling parameters is treated as an active
    electrical state: zero Gdes/Blo/Bup/feed-in/import values are captured,
    bounded, reported and explicitly evaluated rather than assumed neutral.
    Timeout=0 (disabled), fallback action, manual restoration and BMS/fault
    conditions are reported with the command.
    """
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if allowed_mode_values is None:
        allowed_modes = tuple(OPERATING_MODE_BASE_ALLOWED_VALUES)
    else:
        try:
            allowed_modes = tuple(sorted(int(value) for value in allowed_mode_values))
        except (TypeError, ValueError):
            allowed_modes = ()
    if allowed_modes not in (
            tuple(sorted(OPERATING_MODE_BASE_ALLOWED_VALUES)),
            tuple(sorted(OPERATING_MODE_ALLOWED_VALUES))):
        block("operating_mode_allowed_values_invalid",
              "Supported operating-mode values must be exact {0,3} or "
              "{0,3,4} for accepted device mode 4")
        allowed_modes = tuple(OPERATING_MODE_BASE_ALLOWED_VALUES)

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        mode_scope = authorization.scope_for(
            OPERATING_MODE_REGISTER_ADDRESS, OPERATING_MODE_REGISTER_WIDTH)
        scope_values = (set(mode_scope.allowed_values)
                        if mode_scope is not None and
                        mode_scope.kind == "operating_mode" else None)
        required_scope_values = set(OPERATING_MODE_BASE_ALLOWED_VALUES)
        # Only require 4 in the active scope when the operation actually
        # involves mode 4. Legacy [0,3] authorization remains valid for
        # mode 0/3 operations on a mode-4-capable device.
        if 4 in (original_value, current_value, proposed_value):
            required_scope_values.add(4)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                scope_values is None or \
                not required_scope_values.issubset(scope_values):
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not match exact 0x1110 FC16 "
                  f"{sorted(required_scope_values)}"
                  + ("; mode 4 requires an explicit 0x1110 scope containing 4"
                     if 4 in required_scope_values else ""))
        elif 4 in scope_values and 4 not in allowed_modes:
            block("operating_mode_scope_exceeds_device_support",
                  "Physical authorization includes mode 4 but this device is "
                  "not explicitly configured/commissioned for Mode 4")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")
    elif authorization is None and (
            not isinstance(device_id, str) or not device_id.strip()):
        block("physical_target_identity_mismatch",
              "Physical command target identity is invalid")

    unexpected_changes = sorted(key for key in changes if key != "energy_storage_mode")
    if unexpected_changes:
        block("only_operating_mode_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected_changes), changed_parameters=unexpected_changes)
    if "energy_storage_mode" not in changes:
        block("no_operating_mode_change",
              "No proposed energy storage operating-mode change is present")
    last_verified = original_value if current_value is None else current_value
    for label, value in (("original", original_value),
                         ("last_verified_applied", last_verified),
                         ("proposed", proposed_value)):
        if isinstance(value, bool) or value not in allowed_modes:
            block("operating_mode_value_not_allowed",
                  f"{label} value {value!r} is outside exact "
                  f"{set(allowed_modes)}")
    if 4 in (original_value, last_verified, proposed_value):
        if 4 not in allowed_modes or not peak_shaving_mode4_identity_supported(
                device_id=device_id, firmware=firmware,
                protocol_version=protocol_version):
            block("operating_mode_peak_shaving_4_not_supported_for_device",
                  "Peak Shaving mode 4 is restricted to explicitly "
                  "configured/commissioned reviewed identities "
                  "(ARI V120005/01.36 or Labor V112351/01.08); no other or "
                  "uncommissioned device may write mode 4",
                  device_id=device_id, firmware=firmware,
                  protocol_version=protocol_version,
                  allowed_modes=list(allowed_modes))
    if action == "apply" and last_verified == proposed_value:
        block("operating_mode_no_transition",
              "Proposed mode equals last verified applied mode; no write is needed")

    # Capability evidence: remote1 mask gates 0x1110; remote3 mask gates the
    # stored Passive scheduling/timeout registers whose values apply on entry.
    capability = evidence.get("capability_evidence") or {}
    remote1 = parse_mask_evidence(capability.get("remote1_mask"))
    if not _mask_supports_address(remote1, 0x1100, 0x1110, 1):
        block("remote1_mask_missing_or_unsupported",
              "remote1_mask is missing/invalid or does not declare 0x1110 supported")
    remote3 = parse_mask_evidence(capability.get("remote3_mask"))
    if not _mask_supports_address(remote3, 0x1180, 0x1184, 1) or \
            not _mask_supports_address(remote3, 0x1180, 0x1185, 1) or \
            not _mask_supports_address(remote3, 0x1180, 0x1187, 6) or \
            not _mask_supports_address(remote3, 0x1180, 0x118D, 4):
        block("remote3_mask_missing_or_unsupported",
              "remote3_mask is missing/invalid or does not declare the stored "
              "Passive timeout/scheduling registers supported")

    config = evidence.get("configuration_readback") or {}
    if proposed_value == 4:
        stored_peak = peak_shaving_values_from_config(config)
        stored_peak_in_range = peak_shaving_values_in_manufacturer_range(
            stored_peak)
        restoring_original_mode4 = bool(
            action == "restore" and original_value == 4)
        if not stored_peak_in_range and not restoring_original_mode4:
            block("peak_shaving_mode_4_requires_configured_thresholds",
                  "Peak Shaving mode 4 requires configured 0x1130/4 import/export "
                  "thresholds within manufacturer-safe 100..65535 W (configure "
                  "thresholds in verified Self-use mode 0 before entering mode 4)",
                  thresholds=dict(stored_peak))
        elif not stored_peak_in_range:
            warn("peak_shaving_mode_4_restoring_captured_original_mode_only",
                 "Restoring the captured original Peak Shaving mode 4 with its "
                 "unchanged observed persistent thresholds performs no "
                 "0x1130/4 write; observed non-engaging thresholds are preserved "
                 "in place and exact original mode restoration is verified.",
                 thresholds=dict(stored_peak))
        warn("peak_shaving_mode_4_runtime_and_ordering_note",
             "Mode 4 activation enters the firmware Peak Shaving runtime builder, "
             "which uses P4=export threshold, P5=-import threshold and model-scaled "
             "Pmax. Thresholds must already be configured in verified Self-use mode "
             "0; do not write 0x1130/4 while mode 4 is active. Actual electrical "
             "direction/transient response remains subject to supervised verification.",
             thresholds=dict(stored_peak))
    persisted_mode_record = (config.get("energy_storage_mode") or
                             config.get("energy_management_mode"))
    persisted_mode = _record_int(persisted_mode_record)
    persisted_mode_observed_at = (
        persisted_mode_record.get("observed_at")
        if isinstance(persisted_mode_record, Mapping) else None)
    persisted_mode_at = parse_timestamp(persisted_mode_observed_at)
    verified_at = parse_timestamp(current_verified_at)
    stale_persisted_mode = bool(
        verified_at is not None and persisted_mode_at is not None and
        persisted_mode_at <= verified_at)
    if action == "restore":
        if persisted_mode not in (last_verified, proposed_value):
            block("unexpected_physical_operating_mode_difference",
                  "Current physical 0x1110 readback differs from last verified "
                  "applied mode and from restoration target",
                  persisted=persisted_mode,
                  last_verified_applied=last_verified,
                  restoration_target=proposed_value,
                  snapshot_original=original_value)
    elif persisted_mode != last_verified:
        if stale_persisted_mode and persisted_mode in allowed_modes:
            warn("persisted_operating_mode_evidence_stale",
                 "Persisted 0x1110 readback predates the last verified physical "
                 "command; fresh pre-write gateway readback will verify the live "
                 "mode against the session's last verified state",
                 persisted=persisted_mode, last_verified_applied=last_verified,
                 snapshot_original=original_value,
                 persisted_observed_at=persisted_mode_observed_at,
                 current_verified_at=current_verified_at)
        else:
            block("persisted_operating_mode_mismatch",
                  "Current physical 0x1110 readback does not match last verified applied mode",
                  persisted=persisted_mode, last_verified_applied=last_verified,
                  snapshot_original=original_value)

    # Persisted stored Passive scheduling parameters: never assume zeros neutral.
    schedule_keys = {
        "timeout_s": "passive_timeout",
        "timeout_action": "passive_timeout_action",
        "gdes_w": "passive_manual_gdes",
        "blo_w": "passive_battery_min",
        "bup_w": "passive_battery_max",
        "allowed_feed_in_w": "passive_allowed_feed_in",
        "allowed_grid_import_w": "passive_allowed_grid_import",
    }
    schedule: dict[str, Any] = {}
    schedule_observed: dict[str, Any] = {}
    schedule_fresh = True
    for label, key in schedule_keys.items():
        record = config.get(key)
        value = _record_int(record)
        if value is None:
            block("passive_schedule_readback_missing",
                  f"Stored Passive parameter {key} readback is missing or non-integer",
                  parameter=key)
            schedule_fresh = False
            continue
        observed_at = record.get("observed_at") if isinstance(record, Mapping) else None
        observed_ts = parse_timestamp(observed_at)
        age = ((current - observed_ts).total_seconds()
               if observed_ts is not None else None)
        if age is None or age > 60.0 or age < -1.0:
            block("passive_schedule_readback_stale",
                  f"Stored Passive parameter {key} readback is not fresh for control",
                  parameter=key, observed_at=observed_at, age_s=age)
            schedule_fresh = False
        schedule[label] = value
        schedule_observed[label] = {"observed_at": observed_at,
                                     "age_s": None if age is None else round(age, 3)}
    if "timeout_s" in schedule and not 0 <= schedule["timeout_s"] <= 65535:
        block("passive_timeout_out_of_range", "Stored Passive timeout is out of range")
    if "timeout_action" in schedule and schedule["timeout_action"] not in (0, 1):
        block("passive_timeout_action_out_of_range",
              "Stored Passive timeout action is not 0 or 1")
    if "blo_w" in schedule and "bup_w" in schedule and \
            schedule["blo_w"] > schedule["bup_w"]:
        block("passive_battery_bounds_invalid",
              "Stored Passive battery bounds have Blo > Bup")

    zero_schedule_values = (len(schedule) == len(schedule_keys) and
                            all(value == 0 for value in schedule.values()))
    schedule_neutral = False
    electrical_implications = []
    if proposed_value == 3:
        implications = [
            "Entering Passive Mode activates the currently stored scheduling parameters; "
            "they are active setpoints, not a neutral placeholder.",
            f"Stored Gdes={schedule.get('gdes_w')} W (positive import / negative export) "
            "targets zero net grid exchange when zero.",
            f"Stored Blo={schedule.get('blo_w')} W / Bup={schedule.get('bup_w')} W "
            "(positive charge / negative discharge) define the battery power window; "
            "Blo=Bup=0 is a zero-watt battery window, not 'no constraint'.",
            f"Stored Allowed feed-in={schedule.get('allowed_feed_in_w')} W / "
            f"Allowed grid import={schedule.get('allowed_grid_import_w')} W have "
            "conflicting 2021 vs V1.41/V1.43 sign/scope semantics; zero may constrain "
            "grid exchange rather than leave it unbounded.",
            f"Stored Passive timeout={schedule.get('timeout_s')} s "
            f"/ action={schedule.get('timeout_action')}: "
            + ("timeout=0 disables the watchdog, so no automatic standby or previous-mode "
               "fallback occurs on communication loss."
               if schedule.get("timeout_s") == 0 else
               "a nonzero timeout enables a watchdog whose reset frame and fallback "
               "behavior remain physically unverified."),
            "Restoration requires the exact inverse FC16 0x1110 -> captured original "
            "mode through the same authorization/gateway path; software restoration is "
            "not an independent electrical shutdown.",
            "BMS protection words must be zero and supported fault words must show no "
            "active/unknown bits; unresolved BMS alarm bits are preserved as warnings. "
            "Zero passive bounds are not validated BMS charge/discharge permission.",
            "Delta capacitors remain permanently connected; Passive behavior with them "
            "is not physically validated.",
        ]
        electrical_implications.extend(implications)
        warn("passive_mode_stored_schedule_not_assumed_neutral",
             "Passive Mode entry uses stored schedule " + str(schedule) +
             "; zero-valued parameters are active setpoints and are not treated as neutral",
             stored_schedule=dict(schedule), stored_schedule_observed=schedule_observed,
             electrically_neutral=False, zero_valued=zero_schedule_values,
             implications=implications)
        if zero_schedule_values:
            warn("passive_zero_schedule_not_electrically_neutral",
                 "All stored Passive scheduling parameters are zero; entering Passive "
                 "may command zero grid target, zero battery charge/discharge window and "
                 "ambiguous zero grid bounds, stopping autonomous battery charging/export "
                 "rather than preserving Self-use behavior.",
                 stored_schedule=dict(schedule))
        if schedule.get("timeout_s") == 0:
            warn("passive_timeout_disabled_no_automatic_fallback",
                 "Stored Passive timeout=0 disables the communication watchdog. With "
                 "no automatic fallback, restoration to Self-use must be performed "
                 "explicitly via FC16 0x1110=0 under the active authorization or by "
                 "independent electrical shutdown.",
                 timeout_s=0, timeout_action=schedule.get("timeout_action"))
        elif schedule.get("timeout_action") == 1:
            warn("passive_timeout_action_one_semantics_conflict",
                 "Stored timeout action=1 has conflicting documented semantics "
                 "(restore previous mode vs hold last state) and unverified watchdog physics")
        elif schedule.get("timeout_action") == 0:
            warn("passive_timeout_action_zero_standby_unverified",
                 "If the nonzero watchdog expires, action=0 is documented as force "
                 "standby but physical fallback behavior is unverified")

    # Fresh electrical telemetry and protections from the read-only frame.
    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode = frame.measurements.get("energy_management_mode")
    mode_value = mode.value if mode and mode.usable else None
    mode_observed_at = mode.observed_at if mode else None
    mode_observed_at_ts = parse_timestamp(mode_observed_at)
    stale_frame_mode = bool(
        verified_at is not None and mode_observed_at_ts is not None and
        mode_observed_at_ts <= verified_at)
    if mode_value not in allowed_modes:
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is outside the reviewed "
              f"device command scope {allowed_modes}")
    elif action == "apply" and mode_value != last_verified:
        if stale_frame_mode:
            warn("operating_mode_frame_evidence_stale",
                 "Persisted measurement frame mode predates the last verified "
                 "physical command; fresh pre-write gateway readback will verify "
                 "the live mode against the session's last verified state",
                 observed=mode_value, expected=last_verified,
                 observed_at=mode_observed_at,
                 current_verified_at=current_verified_at,
                 snapshot_original=original_value)
        else:
            block("current_operating_mode_mismatch",
                  f"Fresh frame mode {mode_value!r} does not match last verified applied "
                  f"mode {last_verified!r}", observed=mode_value,
                  expected=last_verified, snapshot_original=original_value,
                  observed_at=mode_observed_at,
                  current_verified_at=current_verified_at)
    elif action == "restore" and mode_value not in (last_verified, proposed_value):
        block("unexpected_physical_operating_mode_difference",
              "Fresh frame mode differs from last verified applied mode and "
              "restoration target", observed=mode_value,
              last_verified_applied=last_verified,
              restoration_target=proposed_value,
              snapshot_original=original_value)
    mode_freshness = freshness.get("energy_management_mode")
    if mode_freshness is not None and not mode_freshness.usable_for_control:
        warn("persisted_operating_mode_not_control_fresh",
             "Persisted 0x1110 readback is older than the nominal control freshness "
             "window; the fresh gateway FC03 readback immediately before any write "
             "remains mandatory.",
             observed_at=mode.observed_at if mode else None,
             age_s=mode_freshness.age_s,
             classification=mode_freshness.classification)

    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established",
                  read_word_count=read_words,
                  supported_fault_words=supported_words)
        elif not isinstance(supported_words, int):
            warnings.append({
                "code": "fault_map_applicability_unverified",
                "detail": ("Supported fault words read zero, but V1.22 fault map "
                           "applicability to V120005/01.36 remains unverified"),
            })
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved. Word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only; "
                 "runtime configuration unverified), not an established "
                 "unconditional charging prohibition and not treated as harmless; "
                 "other bit meanings remain unresolved. This command does not "
                 "alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": (
            "0x1110/1 FC16 values {0,3,4}"
            if 4 in allowed_modes else "0x1110/1 FC16 values {0,3}"),
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "state_tracking": {
            "immutable_original": original_value,
            "last_verified_applied": last_verified,
            "current_physical_observed": mode_value,
            "persisted_observed": persisted_mode,
            "proposed": proposed_value,
            "action": action,
            "allowed_mode_values": list(allowed_modes),
            "peak_shaving_mode_4_enabled": 4 in allowed_modes,
        },
        "stored_passive_schedule": schedule if schedule_fresh else None,
        "stored_passive_schedule_observed": schedule_observed,
        "schedule_electrically_neutral": schedule_neutral,
        "electrical_implications": electrical_implications,
        "timeout_fallback_restoration": {
            "timeout_s": schedule.get("timeout_s"),
            "timeout_action": schedule.get("timeout_action"),
            "timeout_disabled": schedule.get("timeout_s") == 0,
            "automatic_fallback_available": bool(schedule.get("timeout_s", 0) > 0),
            "restoration_action": "FC16 0x1110 -> captured original mode under same authorization",
            "restoration_is_independent_electrical_shutdown": False,
        },
        "note": ("Command-specific preflight for exact 0x1110/1 FC16 "
                 + ("{0,3,4} (device-specific Peak Shaving mode 4). "
                    if 4 in allowed_modes else "{0,3}. ")
                 + "Unrelated 0x1038 installer-configuration write acceptance, "
                 "six/ten-word Passive block write width and 0x118D/0x118F write "
                 "semantics are not required for this single mode write, but stored "
                 "schedule readbacks, timeout/fallback/restoration implications, "
                 "configured Peak Shaving thresholds (for mode 4), active faults, "
                 "BMS protection and fresh electrical measurements are checked."),
    }


def _schedule_values_from_block(
        block: Mapping[str, Any],
        fields: tuple[str, ...] = PASSIVE_SCHEDULE_FIELDS) -> dict[str, int]:
    if not isinstance(block, Mapping):
        raise PhysicalCommandError("Passive schedule block values must be a mapping")
    values = {}
    for field in fields:
        value = block.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            raise PhysicalCommandError(f"Passive schedule {field} must be an integer")
        if not -2147483648 <= value <= 2147483647:
            raise PhysicalCommandError(f"Passive schedule {field} outside I32 range")
        values[field] = value
    if values["blo_w"] > values["bup_w"]:
        raise PhysicalCommandError("Passive schedule Blo must be <= Bup")
    return values


def _check_passive_battery_currents(frame, freshness, schedule, block):
    """Compare proposed signed battery power to fresh measured A limits."""
    voltage = frame.measurements.get("battery_voltage_v")
    voltage_state = freshness.get("battery_voltage_v")
    volts = (voltage.value if voltage is not None and voltage_state is not None
             and voltage_state.usable_for_control and
             isinstance(voltage.value, (int, float)) and
             not isinstance(voltage.value, bool) and
             math.isfinite(voltage.value) and voltage.value > 0 else None)
    if volts is None:
        block("battery_limit_voltage_unavailable",
              "Fresh positive battery voltage is required to evaluate proposed current")
    result = {}
    for direction, watts, names in (
            ("charge", max(0, schedule["blo_w"], schedule["bup_w"]),
             ("battery_charge_limit_a", "battery_configured_charge_limit_a")),
            ("discharge", max(0, -schedule["blo_w"]),
             ("battery_discharge_limit_a", "battery_configured_discharge_limit_a"))):
        if not watts:
            continue
        limits = {}
        for name in names:
            measurement = frame.measurements.get(name)
            classification = freshness.get(name)
            value = (measurement.value if measurement is not None and
                     classification is not None and
                     classification.usable_for_control and
                     measurement.unit == "A" and
                     isinstance(measurement.value, (int, float)) and
                     not isinstance(measurement.value, bool) and
                     math.isfinite(measurement.value) and
                     measurement.value > 0 else None)
            if value is None:
                block("battery_current_limit_missing_or_stale",
                      f"Fresh positive {name} in A is required for {direction}",
                      measurement=name)
            else:
                limits[name] = value
        amps = watts / volts if volts is not None else None
        result[direction] = {
            "proposed_max_w": watts, "battery_voltage_v": volts,
            "approximate_current_a": amps, "limits_a": limits,
            "basis": "P/V estimate at measured battery voltage; not BMS permission"}
        if amps is not None:
            for name, value in limits.items():
                if amps > value:
                    block("proposed_battery_current_exceeds_limit",
                          f"Proposed {direction} {amps:.3f} A exceeds {name} "
                          f"{value:.3f} A", measurement=name,
                          approximate_current_a=amps, limit_a=value)
    return result


def evaluate_passive_schedule_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    current_value: Mapping[str, Any], proposed_value: Mapping[str, Any],
    changes: Mapping[str, Any], action: str = "apply",
    current_mode: int | None = None,
    original_value: Mapping[str, Any] | None = None,
    current_verified_at: str | None = None,
    now: datetime | None = None,
    extended: bool = False,
) -> dict[str, Any]:
    """Command-specific preflight for exact six-word FC16 0x1187/6 Gdes/Blo/Bup.

    The reviewed physical block width is six words (0x1187-0x118C) per V1.22 /
    2021 / community evidence.  The V1.41/V1.43 ten-word extension
    (0x118D-0x1190) is read and preserved but never written by this command.
    Passive watchdog timeout/action must remain stored 0/0 (disabled/inert);
    this command does not write 0x1184/0x1185 and no automatic fallback is
    assumed.  Gdes=0 is only a target; actual import/export is measured by PCC
    and is not guaranteed zero.
    """
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    schedule_fields = PASSIVE_EXTENDED_FIELDS if extended else PASSIVE_SCHEDULE_FIELDS
    schedule_width = (PASSIVE_EXTENDED_REGISTER_WIDTH if extended
                      else PASSIVE_SCHEDULE_REGISTER_WIDTH)
    schedule_kind = ("passive_schedule_extended" if extended
                     else "passive_schedule")
    scope_label = f"0x1187/{schedule_width}"
    decode_block = (decode_passive_scheduling if extended
                    else decode_passive_setpoints)
    encode_block = (encode_passive_scheduling if extended
                    else encode_passive_setpoints)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    try:
        current_schedule = _schedule_values_from_block(current_value, schedule_fields)
    except PhysicalCommandError as exc:
        current_schedule = None
        block("passive_schedule_current_unavailable", str(exc))
    try:
        proposed_schedule = _schedule_values_from_block(proposed_value, schedule_fields)
    except PhysicalCommandError as exc:
        proposed_schedule = None
        block("passive_schedule_proposed_invalid", str(exc))
    try:
        original_schedule = (_schedule_values_from_block(original_value, schedule_fields)
                             if original_value is not None else None)
    except PhysicalCommandError as exc:
        original_schedule = None
        block("passive_schedule_original_invalid", str(exc))

    scope = None
    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        scope = authorization.scope_for(PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                                        schedule_width)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                scope is None or scope.kind != schedule_kind:
            block("physical_authorization_scope_mismatch",
                  f"Physical authorization does not include exact {scope_label} FC16 "
                  f"{('ten-word extended' if extended else 'six-word')} "
                  "passive schedule scope")
            scope = None
        if proposed_schedule is not None and scope is not None:
            ok, reason = scope.validate_schedule_values(proposed_schedule)
            if not ok:
                block("passive_schedule_outside_authorized_bounds",
                      f"Proposed 0x1187/6 block is outside authorized schedule bounds: {reason}",
                      reason=reason, proposed=proposed_schedule,
                      bounds={field: list(bounds)
                              for field, bounds in scope.bounds_dict.items()})
        if current_schedule is not None and scope is not None and action != "restore":
            ok, reason = scope.validate_schedule_values(current_schedule)
            if not ok:
                block("current_passive_schedule_outside_authorized_bounds",
                      f"Current captured 0x1187/6 block is outside authorized "
                      f"schedule bounds: {reason}", reason=reason,
                      current=current_schedule)
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")
    elif authorization is None and (
            not isinstance(device_id, str) or not device_id.strip()):
        block("physical_target_identity_mismatch",
              "Physical command target identity is invalid")

    allowed_changes = set(schedule_fields)
    unexpected = sorted(key for key in changes if key not in allowed_changes)
    if unexpected:
        block("only_passive_schedule_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected), changed_parameters=unexpected)
    if not any(key in changes for key in allowed_changes):
        block("no_passive_schedule_change",
              "No proposed passive scheduling field change is present")
    if current_schedule is not None and proposed_schedule is not None and \
            current_schedule == proposed_schedule:
        block("passive_schedule_no_transition",
              "Proposed Gdes/Blo/Bup block equals current verified block")

    capability = evidence.get("capability_evidence") or {}
    remote3 = parse_mask_evidence(capability.get("remote3_mask"))
    if not _mask_supports_address(remote3, 0x1180, 0x1187, schedule_width):
        block("remote3_mask_missing_or_unsupported",
              f"remote3_mask is missing/invalid or does not declare {scope_label} supported")
    if not extended and not _mask_supports_address(remote3, 0x1180, 0x118D, 4):
        block("remote3_extended_mask_missing_or_unsupported",
              "remote3_mask does not declare read-only preserved 0x118D/4 supported")

    config = evidence.get("configuration_readback") or {}
    persisted = {}
    persisted_observed = {}
    persisted_keys = {
        "gdes_w": "passive_manual_gdes",
        "blo_w": "passive_battery_min",
        "bup_w": "passive_battery_max",
        "allowed_feed_in_w": "passive_allowed_feed_in",
        "allowed_grid_import_w": "passive_allowed_grid_import",
    }
    for field in schedule_fields:
        key = persisted_keys[field]
        record = config.get(key)
        value = _record_int(record)
        observed_at = record.get("observed_at") if isinstance(record, Mapping) else None
        observed_ts = parse_timestamp(observed_at)
        age = ((current - observed_ts).total_seconds()
               if observed_ts is not None else None)
        persisted[field] = value
        persisted_observed[field] = {
            "observed_at": observed_at,
            "age_s": None if age is None else round(age, 3)}
        if value is None:
            block("passive_schedule_readback_missing",
                  f"Persisted {key} readback is missing or non-integer",
                  parameter=key)
        elif age is None or age > 60.0 or age < -1.0:
            block("passive_schedule_readback_stale",
                  f"Persisted {key} readback is not fresh for control",
                  parameter=key, observed_at=observed_at, age_s=age)
    if current_schedule is not None and all(
            persisted.get(field) is not None for field in schedule_fields):
        if persisted != current_schedule:
            persisted_times = []
            for observation in persisted_observed.values():
                parsed = parse_timestamp(observation.get("observed_at"))
                if parsed is not None:
                    persisted_times.append(parsed)
            verified_at = parse_timestamp(current_verified_at)
            persisted_at = max(persisted_times) if persisted_times else None
            stale_persisted = bool(
                verified_at is not None and persisted_at is not None and
                persisted_at <= verified_at)
            if action == "restore" and proposed_schedule is not None and \
                    persisted == proposed_schedule:
                warn("passive_schedule_already_at_restoration_target",
                     "Persisted 0x1187/6 readback already equals the restoration "
                     "target; gateway pre-readback will confirm ALREADY_ORIGINAL_NO_WRITE",
                     persisted=persisted, current=current_schedule)
            elif stale_persisted:
                # Persisted diagnostics may lag behind a readback-verified
                # physical command. This is stale evidence, not proof of an
                # external device change; the mandatory fresh gateway FC03
                # pre-write readback still verifies the live block against the
                # session's last verified state before any write.
                warn("persisted_passive_schedule_evidence_stale",
                     "Persisted 0x1187/6 readback predates the last verified "
                     "physical command; fresh pre-write gateway readback will "
                     "verify the live configuration",
                     persisted=persisted, current=current_schedule,
                     restoration_target=proposed_schedule,
                     persisted_observed=persisted_observed,
                     current_verified_at=current_verified_at)
            else:
                block("persisted_passive_schedule_mismatch",
                      "Persisted 0x1187/6 readback does not match current verified "
                      "schedule block", persisted=persisted,
                      current=current_schedule,
                      last_verified_applied=current_schedule,
                      restoration_target=proposed_schedule,
                      persisted_observed=persisted_observed,
                      current_verified_at=current_verified_at)

    # Watchdog/fallback semantics: for this reviewed scheduling experiment the
    # stored watchdog remains disabled at exact 0/0 and is not written.
    timeout_record = config.get("passive_timeout")
    action_record = config.get("passive_timeout_action")
    timeout_s = _record_int(timeout_record)
    timeout_action = _record_int(action_record)
    watchdog_observations = {}
    for name, record, value in (
            ("passive_timeout", timeout_record, timeout_s),
            ("passive_timeout_action", action_record, timeout_action)):
        observed_at = record.get("observed_at") if isinstance(record, Mapping) else None
        observed_ts = parse_timestamp(observed_at)
        age = ((current - observed_ts).total_seconds()
               if observed_ts is not None else None)
        watchdog_observations[name] = {
            "value": value, "observed_at": observed_at,
            "age_s": None if age is None else round(age, 3)}
        if value is None:
            block("passive_watchdog_readback_missing",
                  f"Persisted {name} readback is missing")
        elif age is None or age > 60.0 or age < -1.0:
            block("passive_schedule_readback_stale",
                  f"Persisted {name} readback is not fresh for control",
                  parameter=name, observed_at=observed_at, age_s=age)
    if timeout_s is not None and timeout_action is not None and \
            (timeout_s != 0 or timeout_action != 0):
        block("passive_watchdog_configuration_outside_reviewed_policy",
              "This scheduling experiment requires stored Passive timeout/action "
              "0/0 (disabled/inert); changing or relying on watchdog fallback is "
              "not authorized here", timeout_s=timeout_s,
              timeout_action=timeout_action)
    warn("passive_timeout_disabled_no_automatic_fallback",
         "Stored Passive timeout=0 disables the watchdog and action=0 is inert. "
         "No automatic fallback occurs on communication loss; supervised explicit "
         "restoration to Self-use and independent electrical shutdown remain required.",
         timeout_s=timeout_s, timeout_action=timeout_action)

    # Record extended grid-exchange values (written only for the explicit
    # ten-word extended scope; always preserved read-only for six-word).
    extended_readback = {
        "allowed_feed_in_w": _record_int(config.get("passive_allowed_feed_in")),
        "allowed_grid_import_w": _record_int(config.get("passive_allowed_grid_import")),
    }
    if extended:
        warn("extended_fields_sign_semantics_conflict",
             "V1.41/V1.43 label 0x118D allowed feed-in power and 0x118F allowed "
             "grid import power as signed I32 W (+ import / - export), while 2021 "
             "Gdzup/Gdzlo and community usage conflict on direction/upper-lower "
             "bound roles. Values are written and read back exactly as entered; "
             "field meanings remain unresolved and require supervised measurement.",
             extended_values={field: (proposed_schedule or {}).get(field)
                              for field in PASSIVE_EXTENDED_FIELDS[3:]})
    else:
        warn("ten_word_extension_preserved_read_only",
             "Reviewed write is six-word 0x1187/6 only (Gdes/Blo/Bup). The ten-word "
             "V1.41/V1.43 extension 0x118D-0x1190 is not written and remains read-only "
             "preserved evidence.", extended_original=extended_readback)
    warn("grid_target_not_guaranteed_zero_import",
         "Gdes is a desired grid power target, not a guarantee of zero actual grid "
         "import. Monitor measured PCC phases/total and abort/restore on unintended "
         "import or outside the approved envelope.")

    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    # 0x0644/0x0645 are measured pack limits; 0x104B/0x104C are
    # independently held configuration. Never substitute one for the other.
    # Restoration stays available if limits fall below an earlier setpoint.
    numerical_limits = (_check_passive_battery_currents(
        frame, freshness, proposed_schedule, block)
        if action != "restore" and proposed_schedule is not None else {})
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode = frame.measurements.get("energy_management_mode")
    frame_mode = mode.value if mode and mode.usable else None
    verified_mode = (current_mode if isinstance(current_mode, int) and
                     not isinstance(current_mode, bool) and
                     current_mode in (0, 3) else frame_mode)
    if verified_mode != 3:
        block("passive_mode_required_for_schedule_write",
              "0x1187/6 six-word schedule write requires Passive Mode 3; "
              f"current verified/frame mode is {verified_mode!r}. "
              "Activate and verify FC16 0x1110=3 first.",
              observed_mode=verified_mode, frame_mode=frame_mode,
              current_verified_mode=current_mode)
    if frame_mode not in (None, 0, 3):
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {frame_mode!r} is outside Self-use/Passive scope")
    if current_mode == 3 and frame_mode in (0, 1, 2, 4):
        warn("persisted_mode_lag_after_verified_passive",
             "Session has readback-verified Passive Mode 3 while persisted frame "
             f"mode still reads {frame_mode!r}; schedule preflight uses the verified "
             "Passive mode and gateway readback remains mandatory.",
             frame_mode=frame_mode, current_verified_mode=current_mode)
    mode_freshness = freshness.get("energy_management_mode")
    if mode_freshness is not None and not mode_freshness.usable_for_control:
        warn("persisted_operating_mode_not_control_fresh",
             "Persisted 0x1110 readback is older than nominal control freshness; "
             "the fresh gateway readback immediately before any write remains mandatory.",
             observed_at=mode.observed_at if mode else None,
             classification=mode_freshness.classification)

    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established",
                  read_word_count=read_words,
                  supported_fault_words=supported_words)
        elif not isinstance(supported_words, int):
            warnings.append({
                "code": "fault_map_applicability_unverified",
                "detail": ("Supported fault words read zero, but V1.22 fault map "
                           "applicability to V120005/01.36 remains unverified"),
            })
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved. Word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only; "
                 "runtime configuration unverified), not an established "
                 "unconditional charging prohibition and not treated as harmless; "
                 "other bit meanings remain unresolved. This command does not "
                 "alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])

    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": (f"{scope_label} FC16 " +
                          ("Gdes/Blo/Bup/allowed feed-in/allowed grid import "
                           "ten-word extended passive schedule" if extended else
                           "Gdes/Blo/Bup six-word passive schedule")),
        "numerical_battery_limits": numerical_limits,
        "block_width_resolution": {
            "selected_width": schedule_width,
            "selected_registers": (
                "0x1187-0x1190 (Gdes, Blo, Bup, allowed feed-in, allowed grid "
                "import high-word-first I32 W)"
                if extended else
                "0x1187-0x118C (Gdes, Blo, Bup high-word-first I32 W)"),
            "ten_word_extension": (
                "written atomically as part of explicitly authorized ten-word scope"
                if extended else
                "0x118D-0x1190 read-only preserved; not written"),
            "basis": (
                "V1.41/V1.43 section 5.12 documents the ten-word 0x1187/10 block "
                "and physical FC03 readback of all five fields exists; FC16 "
                "ten-word write grouping/order and 0x118D/0x118F sign/scope "
                "remain unverified for V120005/01.36 and require supervised "
                "commissioning."
                if extended else
                "V1.22/2021 manufacturer register definitions and multiple community "
                "implementations document the six-word 0x1187/6 block; V1.41/V1.43 "
                "ten-word extension adds ambiguous 0x118D/0x118F sign/scope and "
                "has no confirmed V120005/01.36 write grouping/order."),
        },
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "current_schedule": current_schedule,
        "proposed_schedule": proposed_schedule,
        "persisted_schedule": persisted,
        "state_tracking": {
            "action": action,
            "immutable_original": original_schedule,
            "last_verified_applied": current_schedule,
            "current_physical_observed": persisted,
            "proposed": proposed_schedule,
            "restoration_target": proposed_schedule,
            "current_verified_mode": current_mode,
        },
        "persisted_schedule_observed": persisted_observed,
        "watchdog_policy": {
            "timeout_s": timeout_s,
            "timeout_action": timeout_action,
            "timeout_disabled": timeout_s == 0,
            "watchdog_written_by_this_command": False,
            "automatic_fallback_assumed": False,
            "observations": watchdog_observations,
            "supervised_recovery_required": True,
        },
        "extended_preserved_readback": extended_readback,
        "extended_fields_written": bool(extended),
        "note": (
            ("Command-specific preflight for exact ten-word FC16 0x1187/10 "
             "Gdes/Blo/Bup/allowed feed-in/allowed grid import. Ten-word width is "
             "selected only by an explicit extended scope; 0x118D/0x118F sign/scope "
             "conflict remains unresolved and is preserved as warning. Watchdog "
             "timeout/action must remain stored 0/0; no automatic fallback is assumed. "
             "Target Gdes=0 does not guarantee zero actual grid import."
             if extended else
             "Command-specific preflight for exact six-word FC16 0x1187/6 "
             "Gdes/Blo/Bup. Six-word width is selected; ten-word extension "
             "0x118D-0x1190 is never written. Watchdog timeout/action must "
             "remain stored 0/0; no automatic fallback is assumed. Target "
             "Gdes=0 does not guarantee zero actual grid import.")),
    }


def build_passive_schedule_plan(device_id: str, firmware: str, *,
                                proposed_schedule: Mapping[str, Any],
                                current_schedule: Mapping[str, Any],
                                protocol_version: str | None = None,
                                gateway_channel: str | None = None,
                                slave_id: int | None = None,
                                ) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    proposed = _schedule_values_from_block(proposed_schedule)
    current = _schedule_values_from_block(current_schedule)
    words = encode_passive_setpoints(proposed["gdes_w"], proposed["blo_w"],
                                     proposed["bup_w"])
    decoded = decode_passive_setpoints(words)
    if decoded != proposed:
        raise PhysicalCommandError("Passive schedule encoding round-trip failed")
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_combined_passive_target",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": PASSIVE_SCHEDULE_REGISTER_ADDRESS,
        "register_width": PASSIVE_SCHEDULE_REGISTER_WIDTH,
        "register_hex": "0x1187",
        "proposed_value": dict(proposed),
        "raw_encoded_words": words,
        "encoding": "three high-word-first signed I32 fields: Gdes (+import/-export), Blo (+charge/-discharge), Bup (+charge/-discharge)",
        "unit": "W",
        "original_value": dict(current),
        "expected_readback": {"raw_words": list(words), "decoded": dict(proposed)},
        "block_width_resolution": {
            "selected_width": 6,
            "selected_registers": "0x1187-0x118C",
            "ten_word_extension": "0x118D-0x1190 read-only preserved; not written",
            "basis": "six-word V1.22/2021/community block selected for exact V120005/01.36 review; later ten-word extension not written",
        },
        "expected_electrical_response": (
            "Passive scheduling target is applied only while Passive Mode is active. "
            "Gdes=0 targets zero grid exchange but does not guarantee zero actual grid "
            "import; Blo/Bup bound battery power. Measure PCC phases/total, inverter "
            "AC, battery/PV/DC bus and LOAD before/after. Six-word write does not "
            "touch 0x118D-0x1190."),
        "required_authorization": {
            "scope": "single_experiment_physical_write",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or operator/shutdown confirmations false",
            "authorization scope does not include exact 0x1187/6 FC16 schedule bounds containing proposed/current values",
            "pre-write fresh 0x1187/6 readback does not match current verified schedule",
            "proposed values outside authorized bounds or Blo > Bup",
            "stored Passive timeout/action not exact 0/0 or schedule readbacks missing/stale",
            "any other proposed parameter change (apply scheduling and mode as separate reviewed commands)",
            "active/unmapped fault bit or BMS protection bit or stale required measurement or state != 2",
            "gateway busy/unavailable/timeout or any write outcome uncertain",
            "post-write readback mismatch or unintended change to preserved 0x118D-0x1190",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_six_word_schedule_0x1187",
            "restore_value": dict(current),
            "expected_readback": {"raw_words": encode_passive_setpoints(
                current["gdes_w"], current["blo_w"], current["bup_w"]),
                "decoded": dict(current)},
            "watchdog_written_by_this_command": False,
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def build_passive_schedule_extended_plan(
        device_id: str, firmware: str, *,
        proposed_schedule: Mapping[str, Any],
        current_schedule: Mapping[str, Any],
        protocol_version: str | None = None,
        gateway_channel: str | None = None,
        slave_id: int | None = None) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    proposed = _schedule_values_from_block(
        proposed_schedule, PASSIVE_EXTENDED_FIELDS)
    current = _schedule_values_from_block(
        current_schedule, PASSIVE_EXTENDED_FIELDS)
    words = encode_passive_scheduling(
        proposed["gdes_w"], proposed["blo_w"], proposed["bup_w"],
        proposed["allowed_feed_in_w"], proposed["allowed_grid_import_w"])
    decoded = decode_passive_scheduling(words)
    if decoded != proposed:
        raise PhysicalCommandError("Extended passive schedule encoding round-trip failed")
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_extended_passive_scheduling_block",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": PASSIVE_EXTENDED_REGISTER_ADDRESS,
        "register_width": PASSIVE_EXTENDED_REGISTER_WIDTH,
        "register_hex": "0x1187",
        "proposed_value": dict(proposed),
        "raw_encoded_words": words,
        "encoding": (
            "five high-word-first signed I32 fields: Gdes (+import/-export), "
            "Blo (+charge/-discharge), Bup (+charge/-discharge), Allowed "
            "feed-in power, Allowed grid import power"),
        "unit": "W",
        "original_value": dict(current),
        "expected_readback": {"raw_words": list(words), "decoded": dict(proposed)},
        "block_width_resolution": {
            "selected_width": 10,
            "selected_registers": "0x1187-0x1190",
            "ten_word_extension": "written atomically under explicit ten-word scope",
            "basis": (
                "V1.41/V1.43 section 5.12 ten-word block and physical FC03 "
                "readback of all five fields; exact V120005/01.36 ten-word FC16 "
                "acceptance/grouping and 0x118D/0x118F sign/scope require "
                "supervised commissioning."),
        },
        "extended_field_conflict": (
            "V1.41/V1.43 label 0x118D allowed feed-in power and 0x118F allowed "
            "grid import power as signed I32 W (+ import / - export); 2021 "
            "Gdzup/Gdzlo and community upper/lower-bound usage conflict. "
            "Raw signed values are preserved and written exactly as reviewed."),
        "expected_electrical_response": (
            "Passive scheduling target is applied only while Passive Mode is active. "
            "Gdes targets grid exchange; Blo/Bup bound battery power; 0x118D/0x118F "
            "are unresolved grid-exchange bounds under supervised measurement. "
            "Measure PCC phases/total, inverter AC, battery/PV/DC bus and LOAD "
            "before/after."),
        "required_authorization": {
            "scope": "single_experiment_physical_write",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or operator/shutdown confirmations false",
            "authorization scope does not include exact 0x1187/10 FC16 schedule bounds containing proposed/current values",
            "pre-write fresh 0x1187/10 readback does not match current verified schedule",
            "proposed values outside authorized bounds or Blo > Bup",
            "stored Passive timeout/action not exact 0/0 or schedule readbacks missing/stale",
            "any other proposed parameter change (apply scheduling and mode as separate reviewed commands)",
            "active/unmapped fault bit or BMS protection bit or stale required measurement or state != 2",
            "gateway busy/unavailable/timeout or any write outcome uncertain",
            "post-write readback mismatch",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_extended_schedule_0x1187_10",
            "restore_value": dict(current),
            "expected_readback": {
                "raw_words": encode_passive_scheduling(
                    current["gdes_w"], current["blo_w"], current["bup_w"],
                    current["allowed_feed_in_w"],
                    current["allowed_grid_import_w"]),
                "decoded": dict(current)},
            "watchdog_written_by_this_command": False,
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def build_physical_operating_mode_plan(device_id: str, firmware: str, *,
                                       value: int, original_value: int,
                                       protocol_version: str | None = None,
                                       gateway_channel: str | None = None,
                                       slave_id: int | None = None,
                                       allowed_mode_values: Any = None
                                       ) -> dict[str, Any]:
    """Return the exact reviewed plan for single-register FC16 0x1110."""
    if allowed_mode_values is None:
        allowed_modes = tuple(OPERATING_MODE_BASE_ALLOWED_VALUES)
    else:
        try:
            allowed_modes = tuple(sorted(int(item) for item in allowed_mode_values))
        except (TypeError, ValueError):
            allowed_modes = ()
    if allowed_modes not in (
            tuple(sorted(OPERATING_MODE_BASE_ALLOWED_VALUES)),
            tuple(sorted(OPERATING_MODE_ALLOWED_VALUES))):
        raise PhysicalCommandError(
            "Operating mode allowed values must be exact {0,3} or {0,3,4}")
    if isinstance(value, bool) or value not in allowed_modes:
        raise PhysicalCommandError(
            f"Operating mode value {value!r} is outside exact {set(allowed_modes)}")
    if isinstance(original_value, bool) or \
            original_value not in allowed_modes:
        raise PhysicalCommandError(
            "Captured original operating mode must be in exact "
            f"{set(allowed_modes)}")
    if 4 in (value, original_value):
        if 4 not in allowed_modes or not peak_shaving_mode4_identity_supported(
                device_id=device_id, firmware=firmware,
                protocol_version=protocol_version):
            raise PhysicalCommandError(
                "Peak Shaving mode 4 is restricted to explicitly configured/"
                "commissioned reviewed identities (ARI V120005/01.36 or "
                "Labor V112351/01.08)")
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_operating_mode_transition",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": OPERATING_MODE_REGISTER_ADDRESS,
        "register_width": OPERATING_MODE_REGISTER_WIDTH,
        "register_hex": "0x1110",
        "proposed_value": {"energy_storage_mode": value},
        "raw_encoded_words": [value],
        "encoding": (
            "U16 0 self-use / 3 Passive / 4 Peak Shaving (device-specific "
            "explicit reviewed policy {0,3,4})"
            if 4 in allowed_modes else
            "U16 0 self-use / 3 Passive (restricted policy {0,3})"),
        "unit": "mode",
        "original_value": {"energy_storage_mode": original_value},
        "expected_readback": {"raw_words": [value],
                              "decoded": {"energy_storage_mode": value}},
        "expected_electrical_response": (
            "Mode 4 enters Peak Shaving using already-configured persistent "
            "0x1130/4 import/export thresholds. The firmware mode-4 runtime "
            "builder uses P4=export threshold, P5=-import threshold and "
            "model-scaled Pmax; thresholds must be configured in verified "
            "Self-use mode 0 before entering mode 4. Class-B restoration returns "
            "to the captured original operating mode and retains configured "
            "thresholds. Actual grid/battery/transient response remains subject "
            "to supervised verification."
            if value == 4 else
            "Mode 3 enters Passive Mode using the currently stored Gdes/Blo/Bup, "
            "allowed feed-in/import, timeout and fallback parameters. Zero stored "
            "values are active setpoints (zero grid target, zero battery window, "
            "ambiguous zero grid bounds) rather than an electrically neutral state; "
            "battery/PV/PCC/inverter AC/LOAD/DC-bus measurements are captured "
            "before/after. Restoring mode 0 returns to Self-use using the same "
            "stored schedule."),
        "required_authorization": {
            "scope": "single_experiment_physical_write",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or operator/shutdown confirmations false",
            "authorization scope does not match exact 0x1110/1 FC16 allowed modes "
            + ("{0,3,4}" if 4 in allowed_modes else "{0,3}"),
            "pre-write fresh 0x1110 readback mismatch or outside reviewed "
            + ("{0,3,4}" if 4 in allowed_modes else "{0,3}"),
            *(["mode 4 requires configured manufacturer-safe 100..65535 W thresholds "
               "when entering mode 4 from another mode (captured original mode 4 "
               "restoration preserves unchanged observed thresholds)",
               "mode 4 is restricted to explicitly configured/commissioned "
               "reviewed identities (ARI V120005/01.36 or Labor V112351/01.08)"]
              if value == 4 else []),
            "remote1 mask missing/unsupported for 0x1110 or remote3 stored-schedule mask missing/unsupported",
            "stored Passive schedule/timeout readbacks missing/stale or Blo > Bup",
            "any active/unmapped fault bit or BMS protection bit",
            "stale/missing required electrical measurement or operating state != 2",
            "gateway busy/unavailable/timeout or any write outcome uncertain",
            "post-write readback mismatch or any non-0x1110 proposal change",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_energy_storage_mode_0x1110",
            "restore_value": original_value,
            "expected_readback": {"energy_storage_mode": original_value},
            "manual_restoration_required": True,
            "passive_timeout_disabled_has_no_automatic_fallback": True,
            "software_rollback_not_electrical_shutdown": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


REMOTE_POWER_EVIDENCE_KEYS = {
    "power_control_flags": "power_control_flags",
    "active_export_limit_raw": "active_export_limit",
    "active_import_limit_raw": "active_import_limit",
    "reactive_power_setpoint_raw": "reactive_power_setpoint",
    "power_factor_setpoint_raw": "power_factor_setpoint",
}


def remote_power_values_from_config(config: Mapping[str, Any] | None
                                    ) -> dict[str, int | None]:
    """Return raw engineering values from persisted configuration evidence."""
    result: dict[str, int | None] = {}
    config = config or {}
    for field in REMOTE_POWER_FIELDS:
        record = config.get(REMOTE_POWER_EVIDENCE_KEYS[field])
        raw = record.get("raw_words") if isinstance(record, Mapping) else None
        value = None
        if isinstance(raw, (list, tuple)) and len(raw) == 1 and \
                isinstance(raw[0], int) and not isinstance(raw[0], bool) and \
                0 <= raw[0] <= 0xFFFF:
            word = int(raw[0])
            value = _signed_i16_value(word) if field in REMOTE_POWER_SIGNED_FIELDS else word
        if value is None and field == "power_control_flags" and \
                isinstance(record, Mapping):
            candidate = record.get("value")
            if isinstance(candidate, int) and not isinstance(candidate, bool) and \
                    0 <= candidate <= 0xFFFF:
                value = candidate
        result[field] = value
    return result


FEED_IN_LIMIT_EVIDENCE_KEYS = {
    "feed_in_limitation_mode": "export_limitation_mode",
    "feed_in_power_limit_w": "export_power_limit",
}


def feed_in_limit_values_from_config(config: Mapping[str, Any] | None
                                     ) -> dict[str, int | None]:
    """Return reviewed 0x1023/2 values from persisted FC03 configuration evidence."""
    result: dict[str, int | None] = {}
    config = config or {}
    mode_record = config.get("export_limitation_mode")
    mode_raw = mode_record.get("raw_words") if isinstance(mode_record, Mapping) else None
    mode = None
    if isinstance(mode_raw, (list, tuple)) and len(mode_raw) == 1 and \
            isinstance(mode_raw[0], int) and not isinstance(mode_raw[0], bool) and \
            0 <= mode_raw[0] <= 0xFFFF:
        mode = int(mode_raw[0])
    elif isinstance(mode_record, Mapping):
        candidate = mode_record.get("value")
        if isinstance(candidate, int) and not isinstance(candidate, bool) and \
                0 <= candidate <= 3:
            mode = candidate
    result["feed_in_limitation_mode"] = mode

    power_record = config.get("export_power_limit")
    power_raw = power_record.get("raw_words") if isinstance(power_record, Mapping) else None
    power_w = None
    if isinstance(power_raw, (list, tuple)) and len(power_raw) == 1 and \
            isinstance(power_raw[0], int) and not isinstance(power_raw[0], bool) and \
            0 <= power_raw[0] <= FEED_IN_LIMIT_MAX_POWER_RAW:
        power_w = int(power_raw[0]) * 100
    elif isinstance(power_record, Mapping):
        candidate = power_record.get("value")
        if isinstance(candidate, int) and not isinstance(candidate, bool) and \
                0 <= candidate <= FEED_IN_LIMIT_MAX_BOUNDS["feed_in_power_limit_w"] and \
                candidate % 100 == 0:
            power_w = candidate
    result["feed_in_power_limit_w"] = power_w
    return result


def evaluate_feed_in_limit_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    current_value: Any = None, current_verified_at: str | None = None,
    action: str = "apply", now: datetime | None = None,
) -> dict[str, Any]:
    """Command-specific safety/evidence preflight for exact FC16 0x1023/2."""
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        scope = authorization.scope_for(FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                scope is None or scope.kind != "feed_in_limit":
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not include exact 0x1023/2 "
                  "feed-in limitation block scope")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")

    unexpected = sorted(set(changes) - set(FEED_IN_LIMIT_FIELDS))
    if unexpected:
        block("only_feed_in_limit_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected), changed_parameters=unexpected)
    if not any(key in changes for key in FEED_IN_LIMIT_FIELDS):
        block("no_feed_in_limit_change",
              "No proposed 0x1023/2 feed-in limitation change is present")
    last_verified = original_value if current_value is None else current_value
    for label, value in (("original", original_value),
                         ("last_verified_applied", last_verified),
                         ("proposed", proposed_value)):
        ok, reason = validate_feed_in_limit_values(value)
        if not ok:
            block("feed_in_limit_value_not_allowed",
                  f"{label} 0x1023/2 values invalid: {reason}")
    if not blockers:
        scope_ok, scope_reason = scope.validate_feed_in_limit_values(proposed_value)
        if not scope_ok:
            block("feed_in_limit_proposed_outside_authorized_bounds",
                  "Proposed 0x1023/2 block is outside authorization bounds: "
                  f"{scope_reason}")
        if action == "restore":
            if proposed_value != original_value:
                block("restoration_value_must_equal_captured_original",
                      "Restoration must write the exact captured original 0x1023/2 block")
        elif proposed_value == last_verified:
            block("feed_in_limit_no_change",
                  "Proposed 0x1023/2 block equals last verified state; no write needed")

    capability = evidence.get("capability_evidence") or {}
    config = evidence.get("configuration_readback") or {}
    basic = parse_mask_evidence(capability.get("config_basic_mask"))
    if not _mask_supports_address(basic, 0x1000, FEED_IN_LIMIT_ADDRESS,
                                  FEED_IN_LIMIT_WIDTH):
        block("config_basic_mask_missing_or_unsupported",
              "config_basic_mask is missing/invalid or does not declare "
              "0x1023-0x1024 supported")
    persisted = feed_in_limit_values_from_config(config)
    persisted_times = []
    for evidence_key in FEED_IN_LIMIT_EVIDENCE_KEYS.values():
        record = config.get(evidence_key)
        if isinstance(record, Mapping):
            parsed = parse_timestamp(record.get("observed_at"))
            if parsed is not None:
                persisted_times.append(parsed)
    persisted_observed_at = (max(persisted_times).isoformat()
                             if persisted_times else None)
    missing_persisted = [field for field, value in persisted.items()
                         if value is None]
    if missing_persisted:
        block("feed_in_limit_readback_missing",
              "Persisted 0x1023/2 readback is incomplete; cannot verify current state",
              missing=missing_persisted)
    else:
        verified_at = parse_timestamp(current_verified_at)
        persisted_at = parse_timestamp(persisted_observed_at)
        stale_persisted = (verified_at is not None and persisted_at is not None
                           and persisted_at <= verified_at)
        if action == "restore":
            if persisted not in (last_verified, proposed_value):
                if stale_persisted:
                    warn("persisted_feed_in_limit_evidence_stale",
                         "Persisted 0x1023/2 readback predates the last verified "
                         "physical command; fresh pre-write gateway readback will "
                         "verify the live configuration before restoration",
                         persisted=persisted, last_verified_applied=last_verified,
                         restoration_target=proposed_value)
                else:
                    block("unexpected_physical_feed_in_limit_difference",
                          "Current persisted 0x1023/2 readback differs from last "
                          "verified applied state and from capture/restoration target",
                          persisted=persisted, last_verified_applied=last_verified,
                          restoration_target=proposed_value)
        elif persisted != last_verified:
            if stale_persisted:
                warn("persisted_feed_in_limit_evidence_stale",
                     "Persisted 0x1023/2 readback predates the last verified "
                     "physical command; fresh pre-write gateway readback will "
                     "verify the live configuration",
                     persisted=persisted, last_verified_applied=last_verified)
            else:
                block("persisted_feed_in_limit_mismatch",
                      "Current published 0x1023/2 readback does not match last "
                      "verified state",
                      persisted=persisted, last_verified_applied=last_verified,
                      snapshot_original=original_value)

    if action == "apply" and isinstance(proposed_value, Mapping):
        mode = proposed_value.get("feed_in_limitation_mode")
        if mode in FEED_IN_LIMIT_UNRESOLVED_MODES:
            block("feed_in_limitation_mode_unresolved_unavailable",
                  "Mode 2/3 meanings conflict between revisions (average/total/"
                  "phase power) and are not available as commands",
                  mode=mode)
    warn("feed_in_limit_grouping_and_type_notes",
         "0x1023/2 is written atomically. Power is restricted to non-negative "
         "multiples of 100 W with raw 0..32767 so U16 x100 W and I16 x0.1 kW "
         "interpretations are identical; negative values are not written.")
    warn("feed_in_limit_requires_meter_and_no_protection_change",
         "Manual V13.2 requires an external meter/CT for feed-in limitation. "
         "This command does not modify grid-code profile, mandatory protections, "
         "PCC source selection or calibration.")

    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode_measurement = frame.measurements.get("energy_management_mode")
    mode_value = mode_measurement.value if mode_measurement and mode_measurement.usable else None
    mode_applicability = device_function_mode_applicability(
        "feed_in_limit", mode_value, device_id=device_id, firmware=firmware,
        protocol_version=protocol_version)
    mode_qualification = device_function_mode_qualification(
        "feed_in_limit", mode_value, device_id=device_id, firmware=firmware,
        protocol_version=protocol_version)
    if mode_value not in (0, 3):
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is outside Self-use/Passive scope")
    elif action == "apply" and mode_applicability != APPLICABLE:
        block("operating_mode_applicability_not_verified",
              f"Feed-in limitation applicability in verified operating mode "
              f"{mode_value!r} is not verified for this exact device/firmware; "
              "no write permitted without mode-specific commissioning evidence.",
              observed_mode=mode_value, mode_applicability=mode_applicability)
    if mode_qualification and mode_qualification.get("experimental"):
        warn("feed_in_limit_passive_electrical_effectiveness_unverified",
             "Experimental Passive feed-in limitation: command/readback/restore "
             "is verified for this exact ARI identity, but electrical "
             "effectiveness is unverified and this is not proven curtailment.",
             observed_mode=mode_value,
             evidence_id=mode_qualification.get("evidence_id"))
    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established")
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved. Word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only; "
                 "runtime configuration unverified), not an established "
                 "unconditional charging prohibition and not treated as harmless; "
                 "other bit meanings remain unresolved. This command does not "
                 "alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": "0x1023/2 FC16 feed-in limitation mode + power limit block",
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "state_tracking": {
            "immutable_original": original_value,
            "last_verified_applied": last_verified,
            "persisted_observed": persisted,
            "proposed": proposed_value,
            "action": action,
        },
        "note": ("Command-specific preflight for exact two-word FC16 0x1023/2 "
                 "feed-in limitation mode/power block. Only documented reviewed "
                 "modes 0 (disabled) and 1 (default feed-in/anti-backflow) are "
                 "available; modes 2/3 remain unavailable because their revision "
                 "semantics conflict. Mode/power are atomic; power is "
                 "non-negative multiple of 100 W within signed-safe raw "
                 "0..32767. Grid-code profile and mandatory protections are not "
                 "modified."),
    }


def build_feed_in_limit_plan(device_id: str, firmware: str, *,
                             proposed: Mapping[str, Any],
                             current: Mapping[str, Any],
                             protocol_version: str | None = None,
                             gateway_channel: str | None = None,
                             slave_id: int | None = None) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    ok, reason = validate_feed_in_limit_values(proposed)
    if not ok:
        raise PhysicalCommandError(f"Proposed 0x1023/2 block invalid: {reason}")
    ok, reason = validate_feed_in_limit_values(current)
    if not ok:
        raise PhysicalCommandError(f"Current 0x1023/2 block invalid: {reason}")
    words = encode_feed_in_limit_block(proposed)
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_feed_in_limit_block",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": FEED_IN_LIMIT_ADDRESS,
        "register_width": FEED_IN_LIMIT_WIDTH,
        "register_hex": "0x1023",
        "proposed_value": dict(proposed),
        "raw_encoded_words": words,
        "encoding": (
            "two U16/I16 words at 0x1023-0x1024: feed-in limitation mode + "
            "power limit raw where raw=W/100 (reviewed non-negative 0..32767, "
            "identical under U16 x100 W and I16 x0.1 kW)"),
        "unit": "mode/W",
        "original_value": dict(current),
        "expected_readback": {"raw_words": list(words), "decoded": dict(proposed)},
        "expected_electrical_response": (
            "Feed-in limitation constrains aggregate inverter grid export "
            "according to mode. Manual V13.2 distinguishes feeding-phase-only "
            "Feed-in Limit from total three-phase limit, but the app-label to "
            "0x1023 enum mapping and interactions with Passive scheduling, "
            "Unbalanced Support and real-time AC regulation require supervised "
            "measurement. This is not a battery charge command or grid-code change."),
        "documented_sources": [
            "SOFAR 2021-10-14 PDF 0x1023/0x1024; G3 V1.22 sheet 3 rows 506-507",
            "SOFAR V1.41/V1.43 section 5.5 feed-in limitation fields",
            "HYD manual V13.2 sections 5.11 and 7.4.3 item 3",
            "sofar-modbus v0.34.0 FeedInLimit grouped two-word write note",
        ],
        "write_group": {
            "selected_register_address": FEED_IN_LIMIT_ADDRESS,
            "selected_width": FEED_IN_LIMIT_WIDTH,
            "registers": "0x1023-0x1024",
            "basis": ("atomic mode + power block; both registers written together; "
                      "exact original two-word restoration"),
            "power_type_resolution": (
                "positive raw 0..32767 is identical for U16 x100 W and I16 x0.1 kW; "
                "negative raw values are excluded"),
        },
        "required_authorization": {
            "scope": "feed_in_limit_0x1023_2",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or confirmations false",
            "authorization lacks exact 0x1023/2 bounds",
            "pre-write fresh 0x1023/2 readback does not match current verified block",
            "config_basic mask missing/unsupported for 0x1023-0x1024",
            "power limit not non-negative multiple of 100 W or raw > 32767",
            "any other proposed parameter change",
            "fault/BMS protection or required fresh electrical evidence missing/active",
            "gateway timeout/uncertain outcome; no automatic retry",
            "post-write readback mismatch",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_feed_in_limit_block_0x1023_2",
            "restore_value": dict(current),
            "expected_readback": {
                "raw_words": encode_feed_in_limit_block(current),
                "decoded": dict(current)},
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def evaluate_peak_shaving_thresholds_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    current_value: Any = None, current_verified_at: str | None = None,
    action: str = "apply", now: datetime | None = None,
    physical_threshold_writes_enabled: bool = False,
    persistent_configuration_accepted: bool = False,
    persistent_retention_selected: bool | None = None,
) -> dict[str, Any]:
    """Command-specific preflight for exact atomic 0x1130/4 thresholds.

    Firmware ordering is enforced: thresholds are configured in verified
    Self-use (mode 0) before entering Peak Shaving (mode 4). Writing the
    immediate 0x1130/4 handler while mode 4 is active builds a frame with a
    positive P5 and fixed +/-10/15/20 kW limits, which conflicts with the
    mode-4 runtime builder's negative P5 and model-scaled Pmax until a later
    mode dispatch; threshold writes are therefore refused outside mode 0.
    """
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    original_mapping = dict(original_value) if isinstance(original_value, Mapping) else {}
    original_complete = all(
        isinstance(original_mapping.get(field), int) and
        not isinstance(original_mapping.get(field), bool)
        for field in PEAK_SHAVING_FIELDS)
    original_in_range = bool(
        original_complete and
        peak_shaving_values_in_manufacturer_range(original_mapping))
    # Explicit per-session persistent-retention selection makes classification
    # B apply regardless of whether the captured original happens to be inside
    # the writable range.  ``None`` preserves the legacy direct-call inference
    # for observed originals outside the writable range.
    retention_selected = (not original_in_range
                          if persistent_retention_selected is None
                          else bool(persistent_retention_selected))
    class_b_restore = bool(
        persistent_configuration_accepted and original_complete and
        retention_selected)
    if not physical_threshold_writes_enabled:
        block("peak_shaving_threshold_writes_unavailable_pending_operator_decision",
              "Physical Peak Shaving threshold writes are disabled by default: "
              "the documented handler persists thresholds to redundant NVM, mode 0 "
              "restoration does not clear them, and exact restoration of the "
              "observed original [0,0,0,0] W is not established (V120005 rejects "
              "values <100 W; V112351 zero semantics conflict with the documented "
              "range). Separate documented operator decision required.")
    elif class_b_restore:
        warn("peak_shaving_persistent_configuration_accepted_class_b",
             "Documented operator decision accepts persistent Peak Shaving "
             "configuration under restoration classification B: restore the "
             "original operating mode only and retain configured thresholds; "
             f"original values {original_mapping} are preserved in session/audit "
             "history and are not written back.")

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        scope = authorization.scope_for(PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                scope is None or scope.kind != "peak_shaving_thresholds":
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not include exact 0x1130/4 "
                  "Peak Shaving thresholds block scope")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")

    change_map = changes if isinstance(changes, Mapping) else {}
    unexpected = sorted(set(change_map) - set(PEAK_SHAVING_FIELDS))
    if unexpected:
        block("only_peak_shaving_thresholds_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected), changed_parameters=unexpected)
    changed_fields = set(change_map) & set(PEAK_SHAVING_FIELDS)
    if not changed_fields:
        block("no_peak_shaving_thresholds_change",
              "No proposed 0x1130/4 threshold field change is present; change "
              "either threshold or both, with the complete atomic block")
    last_verified = original_value if current_value is None else current_value
    for label, value in (("original", original_value),
                         ("last_verified_applied", last_verified),
                         ("proposed", proposed_value)):
        ok, reason = validate_peak_shaving_values(value)
        if not ok:
            accepted_original_seed = bool(
                class_b_restore and
                label in ("original", "last_verified_applied") and
                isinstance(value, Mapping) and
                dict(value) == original_mapping)
            if accepted_original_seed:
                continue
            if label in ("original", "last_verified_applied") and \
                    isinstance(value, Mapping) and value:
                block("peak_shaving_threshold_restoration_not_established",
                      f"{label} 0x1130/4 thresholds are outside the documented "
                      f"manufacturer-safe writable range [{PEAK_SHAVING_MIN_W},"
                      f"{PEAK_SHAVING_MAX_W}] W ({reason}); exact restoration "
                      "is not established and no threshold write may be executed",
                      value=dict(value), reason=reason)
            else:
                block("peak_shaving_threshold_values_not_allowed",
                      f"{label} 0x1130/4 values invalid: {reason}")
    if isinstance(proposed_value, Mapping) and \
            isinstance(last_verified, Mapping):
        for field in PEAK_SHAVING_FIELDS:
            proposed_field = proposed_value.get(field)
            current_field = last_verified.get(field)
            if field not in changed_fields:
                if proposed_field != current_field:
                    block(
                        "peak_shaving_thresholds_change_set_contradiction",
                        "Proposed 0x1130/4 block changes a threshold that is "
                        "missing from the changed-field set; the complete atomic "
                        "command must preserve the unchanged threshold from the "
                        "verified current state",
                        field=field, proposed=proposed_field,
                        last_verified_applied=current_field)
                continue
            change_entry = change_map.get(field)
            if proposed_field == current_field:
                block(
                    "peak_shaving_thresholds_change_set_contradiction",
                    "Changed-field set lists a 0x1130/4 threshold whose proposed "
                    "value equals the last verified state",
                    field=field, proposed=proposed_field,
                    last_verified_applied=current_field)
            if isinstance(change_entry, Mapping):
                if "original" in change_entry and \
                        change_entry.get("original") != current_field:
                    block(
                        "peak_shaving_thresholds_change_set_contradiction",
                        "Changed-field original value contradicts last verified "
                        "0x1130/4 threshold state",
                        field=field, change_original=change_entry.get("original"),
                        last_verified_applied=current_field)
                if "proposed" in change_entry and \
                        change_entry.get("proposed") != proposed_field:
                    block(
                        "peak_shaving_thresholds_change_set_contradiction",
                        "Changed-field proposed value contradicts proposed "
                        "0x1130/4 threshold block",
                        field=field, change_proposed=change_entry.get("proposed"),
                        proposed=proposed_field)
                if "captured_original" in change_entry and \
                        isinstance(original_value, Mapping) and \
                        change_entry.get("captured_original") != \
                        original_value.get(field):
                    block(
                        "peak_shaving_thresholds_change_set_contradiction",
                        "Changed-field captured original value contradicts "
                        "captured original 0x1130/4 threshold block",
                        field=field,
                        change_captured_original=change_entry.get(
                            "captured_original"),
                        captured_original=original_value.get(field))
    if isinstance(proposed_value, Mapping) and \
            validate_peak_shaving_values(proposed_value)[0]:
        scope = authorization.scope_for(PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH) \
            if authorization is not None else None
        if scope is not None and scope.kind == "peak_shaving_thresholds":
            ok, reason = scope.validate_peak_shaving_scope_values(proposed_value)
            if not ok:
                block("peak_shaving_thresholds_proposed_outside_authorized_bounds",
                      "Proposed 0x1130/4 block is outside authorization bounds: "
                      f"{reason}")
        if action == "restore" and class_b_restore:
            block("peak_shaving_thresholds_retained_class_b",
                  "Restoration classification B restores the original operating "
                  "mode only and retains configured Peak Shaving thresholds; "
                  "no 0x1130/4 threshold restoration write is permitted.")
        elif action == "restore":
            if proposed_value != original_value:
                block("restoration_value_must_equal_captured_original",
                      "Restoration must write the exact captured original 0x1130/4 block")
        elif proposed_value == last_verified:
            block("peak_shaving_thresholds_no_change",
                  "Proposed 0x1130/4 block equals last verified state; no write needed")

    capability = evidence.get("capability_evidence") or {}
    config = evidence.get("configuration_readback") or {}
    remote1 = parse_mask_evidence(capability.get("remote1_mask"))
    if not _mask_supports_address(remote1, 0x1100, PEAK_SHAVING_ADDRESS,
                                  PEAK_SHAVING_WIDTH):
        block("remote1_mask_missing_or_unsupported",
              "remote1_mask is missing/invalid or does not declare 0x1130-0x1133 supported")
    persisted = peak_shaving_values_from_config(config)
    missing_persisted = [field for field, value in persisted.items()
                         if value is None]
    if missing_persisted:
        block("peak_shaving_thresholds_readback_missing",
              "Persisted 0x1130/4 threshold readback is incomplete; cannot verify current state",
              missing=missing_persisted)
    else:
        verified_at = parse_timestamp(current_verified_at)
        persisted_record = config.get(PEAK_SHAVING_FIELDS[0])
        persisted_at = parse_timestamp(
            persisted_record.get("observed_at")
            if isinstance(persisted_record, Mapping) else None)
        stale_persisted = bool(
            verified_at is not None and persisted_at is not None and
            persisted_at <= verified_at)
        if action == "restore":
            if persisted not in (last_verified, proposed_value):
                if stale_persisted:
                    warn("persisted_peak_shaving_thresholds_evidence_stale",
                         "Persisted 0x1130/4 readback predates the last verified "
                         "physical command; fresh pre-write gateway readback will "
                         "verify the live configuration before restoration",
                         persisted=persisted, last_verified_applied=last_verified,
                         restoration_target=proposed_value)
                else:
                    block("unexpected_physical_peak_shaving_thresholds_difference",
                          "Current persisted 0x1130/4 readback differs from last "
                          "verified applied state and from capture/restoration target",
                          persisted=persisted, last_verified_applied=last_verified,
                          restoration_target=proposed_value)
        elif persisted != last_verified:
            if stale_persisted:
                warn("persisted_peak_shaving_thresholds_evidence_stale",
                     "Persisted 0x1130/4 readback predates the last verified "
                     "physical command; fresh pre-write gateway readback will "
                     "verify the live configuration",
                     persisted=persisted, last_verified_applied=last_verified)
            else:
                block("persisted_peak_shaving_thresholds_mismatch",
                      "Current persisted 0x1130/4 readback does not match last "
                      "verified state",
                      persisted=persisted, last_verified_applied=last_verified,
                      snapshot_original=original_value)

    warn("peak_shaving_thresholds_persistence_and_direction_notes",
         "0x1130/4 is one atomic four-word block: two high-word-first U32 values "
         "at 0x1130/2 and 0x1132/2. Direction is reconciled from firmware and "
         "documents: 0x1130 (Threshold 1) is the grid import/purchase (buy) "
         "limit that triggers battery discharge; 0x1132 (Threshold 2) is the "
         "grid export/sell limit that triggers battery charge; 2021 "
         "Discharge/Charge names describe those battery actions and match "
         "V1.41/V1.43 max import/export. Immediate handler frame sends P5=+threshold1 "
         "with fixed +/-10/15/20 kW limits, while mode-4 runtime builder sends "
         "P5=-threshold1 with model-scaled Pmax; threshold writes therefore stay "
         "ordered in verified Self-use mode 0 before mode 4. Thresholds persist "
         "in NVM (0xB30/0x2B30) and mode 0 does not clear them. Actual electrical "
         "transient timing and response remain subject to supervised commissioning.")

    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode_measurement = frame.measurements.get("energy_management_mode")
    mode_value = mode_measurement.value if mode_measurement and mode_measurement.usable else None
    threshold_mode_applicability = device_function_mode_applicability(
        "peak_shaving_thresholds", mode_value, device_id=device_id,
        firmware=firmware, protocol_version=protocol_version)
    if action == "apply" and threshold_mode_applicability != APPLICABLE:
        block("peak_shaving_thresholds_require_self_use_mode_order",
              "Peak Shaving thresholds must be written in verified Self-use mode 0 "
              "before entering mode 4; writing 0x1130/4 while Passive/Peak Shaving "
              "or another mode is active can override the runtime control frame "
              "with a different P4/P5 sign/limit construction. Current mode "
              f"{mode_value!r} is not verified applicable for this exact device.",
              observed_mode=mode_value,
              mode_applicability=threshold_mode_applicability)
    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established")
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved. Word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only; "
                 "runtime configuration unverified), not an established "
                 "unconditional charging prohibition and not treated as harmless; "
                 "other bit meanings remain unresolved. This command does not "
                 "alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    original_valid = peak_shaving_values_in_manufacturer_range(original_value)
    restoration_classification = (
        "B_persistent_threshold_change_accepted_mode_only_restore"
        if class_b_restore else
        ("A_exact_mode_and_thresholds_writable"
         if original_valid and action in ("apply", "restore")
         else "C_not_established_infeasible_or_unverified_original")
    )
    restore_order = (
        ["restore_original_operating_mode_only",
         "retain_configured_persistent_thresholds_no_threshold_write"]
        if class_b_restore else
        ["restore_original_mode_before_thresholds",
         "write_exact_original_thresholds_if_restorable"])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": "0x1130/4 FC16 Peak Shaving atomic thresholds block",
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "state_tracking": {
            "immutable_original": original_value,
            "last_verified_applied": last_verified,
            "persisted_observed": persisted,
            "proposed": proposed_value,
            "action": action,
            "observed_mode": mode_value,
            "persistent_configuration_accepted": bool(
                persistent_configuration_accepted),
            "persistent_retention_selected": bool(retention_selected),
            "class_b_restore": class_b_restore,
            "restoration_classification": restoration_classification,
        },
        "mode_threshold_ordering": {
            "required_apply_order": [
                "verified_self_use_mode_0",
                "write_atomic_thresholds_block_0x1130_4",
                "verify_immediate_readback",
                "enter_peak_shaving_mode_4",
            ],
            "required_restore_order": restore_order,
            "threshold_write_while_mode4_allowed": False,
            "physical_threshold_writes_enabled": bool(physical_threshold_writes_enabled),
        },
        "note": ("Command-specific preflight for exact atomic four-word FC16 "
                 "0x1130/4 block. Manufacturer-safe range is 100..65535 W per "
                 "threshold (not the firmware internal 655000 comparison). "
                 "Physical threshold writes require the documented operator "
                 "decision; under accepted classification B the original "
                 "operating mode is restored and configured thresholds are "
                 "retained; exact restoration of observed [0,0,0,0] is not "
                 "claimed."),
    }


def build_peak_shaving_thresholds_plan(
        device_id: str, firmware: str, *, proposed: Mapping[str, Any],
        current: Mapping[str, Any], protocol_version: str | None = None,
        gateway_channel: str | None = None, slave_id: int | None = None,
        persistent_configuration_accepted: bool = False,
        persistent_retention_selected: bool | None = None,
) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError(
            "Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    ok, reason = validate_peak_shaving_values(proposed)
    if not ok:
        raise PhysicalCommandError(
            f"Proposed 0x1130/4 Peak Shaving block invalid: {reason}")
    if not isinstance(current, Mapping) or set(current) != set(PEAK_SHAVING_FIELDS):
        raise PhysicalCommandError(
            "Current 0x1130/4 Peak Shaving block is incomplete")
    for field in PEAK_SHAVING_FIELDS:
        value = current.get(field)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise PhysicalCommandError(
                f"Current 0x1130/4 {field} must be integer or null")
    words = encode_peak_shaving_block(proposed)
    current_complete = all(
        isinstance(current.get(field), int) and
        not isinstance(current.get(field), bool)
        for field in PEAK_SHAVING_FIELDS)
    current_valid = bool(
        current_complete and
        peak_shaving_values_in_manufacturer_range(current))
    retention_selected = (not current_valid
                          if persistent_retention_selected is None
                          else bool(persistent_retention_selected))
    class_b_restore = bool(
        persistent_configuration_accepted and current_complete and
        retention_selected)
    restore_words = encode_peak_shaving_block(current) if current_valid else None
    restoration_classification = (
        "B_persistent_threshold_change_accepted_mode_only_restore"
        if class_b_restore else
        ("A_exact_mode_and_thresholds" if current_valid else
         "C_not_established_infeasible_for_observed_original"))
    restoration_action = (
        {
            "action": "restore_original_operating_mode_only_retain_configured_thresholds",
            "restore_value": None,
            "restore_raw_words": None,
            "expected_readback": None,
            "retain_configured_thresholds": True,
            "threshold_restoration_performed": False,
            "original_values_preserved": {
                field: current.get(field) for field in PEAK_SHAVING_FIELDS},
            "exact_restoration_established": False,
            "restoration_classification": restoration_classification,
            "requires_mode_restored_first": True,
            "persistent_configuration_accepted": True,
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        } if class_b_restore else
        {
            "action": "write_captured_original_peak_shaving_thresholds_0x1130_4",
            "restore_value": dict(current),
            "restore_raw_words": restore_words,
            "expected_readback": (
                {"raw_words": restore_words, "decoded": dict(current)}
                if restore_words is not None else None),
            "exact_restoration_established": bool(current_valid),
            "restoration_classification": restoration_classification,
            "requires_mode_restored_first": True,
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        })
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": PEAK_SHAVING_COMMAND_TYPE,
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": PEAK_SHAVING_ADDRESS,
        "register_width": PEAK_SHAVING_WIDTH,
        "register_hex": "0x1130",
        "proposed_value": dict(proposed),
        "raw_encoded_words": words,
        "encoding": (
            "one atomic four-word block at 0x1130-0x1133: two unsigned "
            "32-bit high-word-first values in W"),
        "unit": "W",
        "original_value": dict(current),
        "expected_readback": {"raw_words": list(words), "decoded": dict(proposed)},
        "expected_electrical_response": (
            "Peak Shaving mode documentation describes limiting maximum grid "
            "purchase power and starting battery discharge when import exceeds "
            "the configured maximum. Firmware/doc reconciliation: 0x1130/2 is "
            "the grid import/purchase (buy) limit / battery discharge threshold; "
            "0x1132/2 is the grid export/sell limit / battery charge threshold. "
            "2021 Discharge/Charge names and V1.41/V1.43 max import/export names "
            "describe the same directions by battery action and grid direction."),
        "documented_sources": [
            "SOFAR V1.41/V1.43 section 5.10 peak-shaving fields (max grid import 0x1130 / max grid export 0x1132)",
            "SOFAR 2021-10-14 PDF rows 1130-1133 (Peak_Shaving_Discharge_Threshold / Charge_Threshold describing buy/sell limits)",
            "HYD manual V13.2 section 7.3.5 (max purchase power; excess import starts battery discharge)",
            "Static V120005/V112351 ARM handler 0x1130/4 (file 0x23744/0x221C4); Mode-4 runtime P4=threshold2 (positive/export), P5=-threshold1 (import)",
        ],
        "write_group": {
            "selected_register_address": PEAK_SHAVING_ADDRESS,
            "selected_width": PEAK_SHAVING_WIDTH,
            "registers": "0x1130-0x1133",
            "register_order": [
                "0x1130/2 Threshold 1 grid import/purchase (buy) limit U32 high-word-first",
                "0x1132/2 Threshold 2 grid export/sell limit U32 high-word-first",
            ],
            "field_semantics": {
                field: dict(PEAK_SHAVING_FIELD_SEMANTICS[field])
                for field in PEAK_SHAVING_FIELDS},
            "configuration_classification": "persistent_nonvolatile_thresholds",
            "basis": ("firmware accepts only exact 0x1130/4; 0x1130/2 or "
                      "0x1132/2 individual writes are rejected; both "
                      "thresholds are written atomically"),
            "manufacturer_safe_range_w": [
                PEAK_SHAVING_MIN_W, PEAK_SHAVING_MAX_W],
            "firmware_internal_comparison_upper_w": 655000,
            "firmware_handler_persistence": (
                "On successful ACK, both U32 values persist in redundant NVM "
                "at offsets 0xB30 and 0x2B30 (V120) / same offsets (V112). "
                "Mode 0 restoration clears runtime P4/P5 but does not clear "
                "stored thresholds."),
            "immediate_vs_runtime_ordering": {
                "immediate_handler_frame": (
                    "[Bup=+fixed_limit, Blo=-fixed_limit, Gdes=0, "
                    "P4=threshold2, P5=+threshold1] where fixed limit is "
                    "+20000/15000/10000 W from state byte 0x20/0x15/0x10"),
                "runtime_mode4_frame": (
                    "[Bup=+Pmax, Blo=-Pmax, Gdes=0, P4=threshold2, "
                    "P5=-threshold1] with Pmax from model table/base voltage"),
                "required_order": (
                    "write thresholds in verified Self-use mode 0, verify "
                    "readback, then enter mode 4; do not write thresholds "
                    "while mode 4 is active"),
                "restore_order": (
                    "restore original operating mode only and retain configured "
                    "persistent thresholds under classification B"
                    if class_b_restore else
                    "restore original mode first, then restore original "
                    "thresholds if restorable"),
            },
            "partial_failure_semantics": (
                "The handler updates RAM (0x20001084 V120 / 0x04000080 V112) "
                "and the runtime control record before sending; ACK failure "
                "returns exception 4 and skips NVM persistence, so RAM and "
                "NVM can diverge until reboot/reload."),
            "unknown_state_byte": (
                "Unrecognized limit-state byte leaves stack limit values "
                "uninitialized in the inspected disassembly."),
        },
        "required_authorization": {
            "scope": "peak_shaving_thresholds_0x1130_4",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or confirmations false",
            "Peak Shaving physical threshold writes unavailable pending documented operator decision",
            "authorization lacks exact 0x1130/4 manufacturer-safe bounds",
            ("original captured thresholds outside 100..65535 W without accepted classification B decision"
             if not class_b_restore else
             "classification B mode-only restore attempted to write thresholds instead of retaining them"),
            "current mode is not verified Self-use 0",
            "any other proposed parameter change or partial single-threshold write",
            "pre-write fresh 0x1130/4 readback does not match current verified block",
            "remote1 mask missing/unsupported for 0x1130-0x1133",
            "fault/BMS protection or required fresh electrical evidence missing/active",
            "gateway timeout/uncertain outcome; no automatic retry",
            "post-write readback mismatch",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": restoration_action,
        "persistent_configuration_accepted": bool(
            persistent_configuration_accepted),
        "persistent_retention_selected": bool(retention_selected),
        "restoration_classification": restoration_classification,
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def evaluate_remote_on_off_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    current_value: Any = None, current_verified_at: str | None = None,
    action: str = "apply", now: datetime | None = None,
) -> dict[str, Any]:
    """Command-specific safety/evidence preflight for exact FC16 0x1104/1."""
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        scope = authorization.scope_for(REMOTE_ON_OFF_ADDRESS,
                                        REMOTE_ON_OFF_WIDTH)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                scope is None or scope.kind != "remote_on_off":
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not include exact 0x1104/1 "
                  "remote on/off scope")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")

    unexpected = sorted(set(changes) - {REMOTE_ON_OFF_FIELD})
    if unexpected:
        block("only_remote_on_off_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected), changed_parameters=unexpected)
    if REMOTE_ON_OFF_FIELD not in changes:
        block("no_remote_on_off_change",
              "No proposed 0x1104 remote on/off change is present")
    last_verified = original_value if current_value is None else current_value
    for label, value in (("original", original_value),
                         ("last_verified_applied", last_verified),
                         ("proposed", proposed_value)):
        ok, reason = validate_remote_on_off_value(value)
        if not ok:
            block("remote_on_off_value_not_allowed",
                  f"{label} 0x1104 value invalid: {reason}")
    restoring_from_operational_stop = bool(
        action == "restore" and original_value == 1 and
        last_verified == 0 and proposed_value == 1)
    if restoring_from_operational_stop:
        warn("restore_from_remote_operational_stop_documented_remote_restart_unverified",
             "Manufacturer documentation documents the 0x1104 power on/off "
             "control and the local LCD Advanced Settings - Switch On/Off - "
             "Switch On recovery path (manual V13.2 sections 7.4.3 item 10 and "
             "8.1.1), but does not explicitly guarantee continued RS485 "
             "communication or remote restart availability while the inverter "
             "is operationally stopped. ARI commissioning on 2026-12-19 "
             "observed RS485 and remote power-on restore working while stopped; "
             "keep local LCD recovery and independent electrical shutdown "
             "available as safeguards for other devices/modes/faults.")
    if action == "apply" and proposed_value == 0:
        warn("remote_on_off_power_off_rs485_continuity_unverified",
             "Power off is an operational stop, not electrical isolation. "
             "ARI commissioning on 2026-12-19 observed continued RS485/FC03 "
             "communication while stopped, but other devices/modes are not "
             "assumed to share this behavior; prepare the independent local LCD "
             "Switch On/Off recovery path and independent electrical shutdown "
             "before applying.")
    if not blockers:
        if not scope.validate_words([proposed_value]):
            block("remote_on_off_proposed_outside_authorized_bounds",
                  "Proposed 0x1104 value is outside the authorization scope")
        if action == "restore":
            if proposed_value != original_value:
                block("restoration_value_must_equal_captured_original",
                      "Restoration must write the exact captured original 0x1104 value")
        elif proposed_value == last_verified:
            block("remote_on_off_no_change",
                  "Proposed 0x1104 value equals last verified state; no write needed")

    capability = evidence.get("capability_evidence") or {}
    config = evidence.get("configuration_readback") or {}
    remote1 = parse_mask_evidence(capability.get("remote1_mask"))
    if not _mask_supports_address(remote1, 0x1100, REMOTE_ON_OFF_ADDRESS,
                                  REMOTE_ON_OFF_WIDTH):
        block("remote1_mask_missing_or_unsupported",
              "remote1_mask is missing/invalid or does not declare 0x1104 supported")
    persisted = remote_on_off_value_from_config(config)
    record = config.get(REMOTE_ON_OFF_FIELD)
    if record is None:
        record = config.get("remote_on_off_control")
    persisted_observed_at = (record.get("observed_at")
                             if isinstance(record, Mapping) else None)
    if persisted is None:
        block("remote_on_off_readback_missing",
              "Persisted 0x1104 readback is missing; cannot verify current state")
    else:
        verified_at = parse_timestamp(current_verified_at)
        persisted_at = parse_timestamp(persisted_observed_at)
        stale_persisted = (verified_at is not None and persisted_at is not None
                           and persisted_at <= verified_at)
        if action == "restore":
            if persisted not in (last_verified, proposed_value):
                if stale_persisted:
                    warn("persisted_remote_on_off_evidence_stale",
                         "Persisted 0x1104 readback predates the last verified "
                         "physical command; fresh pre-write gateway readback will "
                         "verify the live configuration before restoration",
                         persisted=persisted, last_verified_applied=last_verified,
                         restoration_target=proposed_value)
                else:
                    block("unexpected_physical_remote_on_off_difference",
                          "Current persisted 0x1104 readback differs from last "
                          "verified applied state and from capture/restoration target",
                          persisted=persisted, last_verified_applied=last_verified,
                          restoration_target=proposed_value)
        elif persisted != last_verified:
            if stale_persisted:
                warn("persisted_remote_on_off_evidence_stale",
                     "Persisted 0x1104 readback predates the last verified "
                     "physical command; fresh pre-write gateway readback will "
                     "verify the live configuration",
                     persisted=persisted, last_verified_applied=last_verified)
            else:
                block("persisted_remote_on_off_mismatch",
                      "Current published 0x1104 readback does not match last "
                      "verified state",
                      persisted=persisted, last_verified_applied=last_verified,
                      snapshot_original=original_value)

    warn("remote_on_off_grouping_and_address_notes",
         "0x1104 is documented as single-word U16 {0 power off, 1 power on} in "
         "2021/V1.22/V1.41/V1.43 and physically reads [1] on ARI/Labor. The "
         "V1.22 write note prints 0x10A5 (apparent documentation typo vs readable "
         "0x1104). ARI V120005/01.36 Self-use FC16 0x1104/1 acceptance, "
         "immediate FC03 readback and exact restoration were verified on "
         "2026-12-19; other firmware/modes remain unverified.")
    warn("remote_on_off_not_electrical_isolation",
         "0x1104 is a remote operational power on/off control, not electrical "
         "isolation or a protection setting. It must never be presented as "
         "independent electrical shutdown; grid-code profile and mandatory "
         "protections are not modified.")
    warn("remote_on_off_interactions_unverified",
         "Interaction/priority with Passive scheduling, feed-in limitation, "
         "real-time 0x1105/5 regulation and battery BMS limits remains "
         "unverified outside the commissioned ARI Self-use stop/restore path.")

    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        if restoring_from_operational_stop:
            warn("restore_from_operational_stop_not_grid_connected",
                 "Restoring captured original 0x1104=1 (power on) from verified "
                 "operational stop 0x1104=0; inverter operating state "
                 f"{state_value!r} is not grid-connected code 2. Grid-connected "
                 "state 2 is an apply-time precondition and is not required for "
                 "this power-on restoration; authorization, mask, fault/BMS, "
                 "freshness and fresh pre-write 0x1104 readback remain required.",
                 observed_state=state_value)
        else:
            block("operating_state_not_grid_connected",
                  f"Inverter operating state {state_value!r} is not documented "
                  "on-grid code 2")
    mode_measurement = frame.measurements.get("energy_management_mode")
    mode_value = mode_measurement.value if mode_measurement and mode_measurement.usable else None
    mode_applicability = device_function_mode_applicability(
        "remote_on_off", mode_value, device_id=device_id, firmware=firmware,
        protocol_version=protocol_version)
    if mode_value not in (0, 3):
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is outside Self-use/Passive scope")
    elif action == "apply" and mode_applicability != APPLICABLE:
        block("operating_mode_applicability_not_verified",
              f"Remote on/off applicability in verified operating mode "
              f"{mode_value!r} is not verified; no write permitted without "
              "mode-specific commissioning evidence.",
              observed_mode=mode_value, mode_applicability=mode_applicability)
    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = list(fault_value.get("active") or [])
        unknown_active = list(fault_value.get("unknown_active") or [])
        expected_remote_shutdown = []
        if restoring_from_operational_stop:
            expected_remote_shutdown = [
                item for item in active
                if isinstance(item, Mapping) and
                item.get("fault_number") == 162 and
                item.get("name") == "RemoteShutdown"]
            if expected_remote_shutdown:
                active = [item for item in active
                          if not (isinstance(item, Mapping) and
                                  item.get("fault_number") == 162 and
                                  item.get("name") == "RemoteShutdown")]
                warn("expected_remote_shutdown_fault_162_present_on_restore",
                     "V1.22 fault map fault 162 RemoteShutdown is active while "
                     "restoring captured original power on 0x1104=1 from "
                     "verified operational stop; this documented remote-shutdown "
                     "indication is expected for the intentional stop (observed "
                     "on ARI 2026-12-19 and cleared after restore) and excluded "
                     "from the restore blocker only for this stopped-state "
                     "restore. Any other active/unmapped fault bit still aborts.",
                     expected_faults=expected_remote_shutdown)
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20],
                  expected_remote_shutdown=expected_remote_shutdown[:5])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established")
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved. Word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only; "
                 "runtime configuration unverified), not an established "
                 "unconditional charging prohibition and not treated as harmless; "
                 "other bit meanings remain unresolved. This command does not "
                 "alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": "0x1104/1 FC16 remote on/off control",
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "state_tracking": {
            "immutable_original": original_value,
            "last_verified_applied": last_verified,
            "persisted_observed": persisted,
            "proposed": proposed_value,
            "action": action,
            "restoring_from_operational_stop": restoring_from_operational_stop,
        },
        "restoration_from_operational_stop": (
            restoring_from_operational_stop),
        "note": ("Command-specific preflight for exact single-word FC16 0x1104 "
                 "remote on/off value {0 power off, 1 power on}. This is an "
                 "operational stop/start control, not electrical isolation or a "
                 "protection setting. Restoration of original 0x1104=1 from a "
                 "verified operational stop 0x1104=0 does not require on-grid "
                 "state 2 because that is an apply-time precondition; all other "
                 "authorization, readback, freshness and fault/BMS protections "
                 "remain in force. ARI V120005/01.36 Self-use FC16 0x1104/1 "
                 "acceptance, immediate readback and exact restoration were "
                 "physically verified on 2026-12-19; expected fault 162 "
                 "RemoteShutdown appeared only while intentionally stopped and "
                 "cleared after restore, while any other active/unmapped fault "
                 "still blocks. Other firmware/modes remain unverified."),
    }


def build_remote_on_off_plan(device_id: str, firmware: str, *,
                             proposed: int, current: int,
                             protocol_version: str | None = None,
                             gateway_channel: str | None = None,
                             slave_id: int | None = None) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    for label, value in (("Proposed", proposed), ("Current", current)):
        ok, reason = validate_remote_on_off_value(value)
        if not ok:
            raise PhysicalCommandError(f"{label} 0x1104 value invalid: {reason}")
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_remote_on_off_control",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": REMOTE_ON_OFF_ADDRESS,
        "register_width": REMOTE_ON_OFF_WIDTH,
        "register_hex": "0x1104",
        "proposed_value": {REMOTE_ON_OFF_FIELD: proposed},
        "raw_encoded_words": [proposed],
        "encoding": "U16 0 power off / 1 power on",
        "unit": "mode",
        "original_value": {REMOTE_ON_OFF_FIELD: current},
        "expected_readback": {
            "raw_words": [proposed],
            "decoded": {REMOTE_ON_OFF_FIELD: proposed}},
        "expected_electrical_response": (
            "Remote power off stops inverter power conversion/export as an "
            "operational stop and power on resumes autonomous conversion. ARI "
            "commissioning on 2026-12-19 observed fault 162 RemoteShutdown only "
            "while intentionally stopped and cleared after exact 0→1 restore; "
            "any other or unmapped fault remains unexpected and blocking. This "
            "is not electrical isolation; actual timing/recovery remains "
            "supervised."),
        "documented_sources": [
            "SOFAR 2021-10-14 PDF Remote Control 0x1104",
            "SOFAR G3 V1.22 sheet 3 row 610 Remote_On_Off_Control",
            "SOFAR V1.41/V1.43 remote control tables",
        ],
        "write_group": {
            "selected_register_address": REMOTE_ON_OFF_ADDRESS,
            "selected_width": REMOTE_ON_OFF_WIDTH,
            "registers": "0x1104",
            "basis": ("single documented U16 register; V1.22 write note address "
                      "0x10A5 is treated as an apparent typo, not a write target; "
                      "exact original value restoration"),
            "documentation_typo_note": "V1.22 row 610 write note says 0x10A5",
        },
        "required_authorization": {
            "scope": "remote_on_off_0x1104_1",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or confirmations false",
            "authorization lacks exact 0x1104 {0,1} scope",
            "pre-write fresh 0x1104 readback does not match current verified value",
            "remote1 mask missing/unsupported for 0x1104",
            "any other proposed parameter change",
            "fault/BMS protection or required fresh electrical evidence missing/active",
            "verified operating mode not Self-use for apply",
            "gateway timeout/uncertain outcome; no automatic retry",
            "post-write readback mismatch",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_remote_on_off_0x1104",
            "restore_value": current,
            "expected_readback": {REMOTE_ON_OFF_FIELD: current},
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def evaluate_remote_power_block_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    protocol_version: str | None = None,
    gateway_channel: str | None = None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    current_value: Any = None, current_verified_at: str | None = None,
    action: str = "apply", now: datetime | None = None,
) -> dict[str, Any]:
    """Conservative preflight for exact FC16 0x1105/5 remote power block."""
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        _identity_blockers(
            block, authorization, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            gateway_channel=gateway_channel)
        scope = authorization.scope_for(
            REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH)
        if authorization.function_code != COMMAND_FUNCTION_CODE or \
                scope is None or scope.kind != "remote_power_block":
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not include exact 0x1105/5 remote "
                  "power block scope")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        block("physical_target_identity_mismatch",
              "Physical command target device_id and firmware must be configured")
    elif authorization is None and (
            not isinstance(device_id, str) or not device_id.strip()):
        block("physical_target_identity_mismatch",
              "Physical command target identity is invalid")

    unexpected = sorted(set(changes) - set(REMOTE_POWER_FIELDS))
    if unexpected:
        block("only_remote_power_block_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected), changed_parameters=unexpected)
    if not any(key in changes for key in REMOTE_POWER_FIELDS):
        block("no_remote_power_block_change",
              "No proposed 0x1105/5 remote power-block change is present")
    last_verified = original_value if current_value is None else current_value
    for label, value in (("original", original_value),
                         ("last_verified_applied", last_verified),
                         ("proposed", proposed_value)):
        ok, reason = validate_remote_power_values(value)
        if not ok:
            block("remote_power_value_not_allowed",
                  f"{label} 0x1105/5 values invalid: {reason}")
    if not blockers:
        scope_ok, scope_reason = scope.validate_remote_power_values(proposed_value)
        if not scope_ok:
            block("remote_power_proposed_outside_authorized_bounds",
                  f"Proposed 0x1105/5 block is outside authorization bounds: {scope_reason}")
        if action == "restore":
            if proposed_value != original_value:
                block("restoration_value_must_equal_captured_original",
                      "Restoration must write the exact captured original 0x1105/5 block")
        elif proposed_value == last_verified:
            block("remote_power_no_change",
                  "Proposed 0x1105/5 block equals last verified state; no write needed")

    capability = evidence.get("capability_evidence") or {}
    config = evidence.get("configuration_readback") or {}
    remote1 = parse_mask_evidence(capability.get("remote1_mask"))
    if not _mask_supports_address(remote1, 0x1100, 0x1105, 5):
        block("remote1_mask_missing_or_unsupported",
              "remote1_mask is missing/invalid or does not declare 0x1105-0x1109 supported")
    persisted = remote_power_values_from_config(config)
    persisted_times = []
    for evidence_key in REMOTE_POWER_EVIDENCE_KEYS.values():
        record = config.get(evidence_key)
        if isinstance(record, Mapping):
            parsed = parse_timestamp(record.get("observed_at"))
            if parsed is not None:
                persisted_times.append(parsed)
    persisted_observed_at = (max(persisted_times).isoformat()
                             if persisted_times else None)
    missing_persisted = [field for field, value in persisted.items() if value is None]
    if missing_persisted:
        block("remote_power_readback_missing",
              "Persisted 0x1105/5 readback is incomplete; cannot verify current state",
              missing=missing_persisted)
    else:
        verified_at = parse_timestamp(current_verified_at)
        persisted_at = parse_timestamp(persisted_observed_at)
        stale_persisted = (verified_at is not None and persisted_at is not None
                           and persisted_at <= verified_at)
        if action == "restore":
            if persisted not in (last_verified, proposed_value):
                if stale_persisted:
                    warn("persisted_remote_power_evidence_stale",
                         "Persisted 0x1105/5 readback predates the last verified "
                         "physical command; fresh pre-write gateway readback will "
                         "verify the live configuration before restoration",
                         persisted=persisted, last_verified_applied=last_verified,
                         restoration_target=proposed_value,
                         persisted_observed_at=persisted_observed_at,
                         current_verified_at=current_verified_at,
                         snapshot_original=original_value)
                else:
                    block("unexpected_physical_remote_power_difference",
                          "Current persisted 0x1105/5 readback differs from last "
                          "verified applied state and from capture/restoration target",
                          persisted=persisted, last_verified_applied=last_verified,
                          restoration_target=proposed_value, snapshot_original=original_value,
                          persisted_observed_at=persisted_observed_at)
        elif persisted != last_verified:
            # Production diagnostics do not continuously read 0x1105-0x1109.
            # A persisted readback older than the last verified physical
            # command is stale evidence, not proof of an external change.
            # The mandatory fresh gateway FC03 pre-write readback still
            # verifies the live device against last_verified before any write.
            if stale_persisted:
                warn("persisted_remote_power_evidence_stale",
                     "Persisted 0x1105/5 readback predates the last verified "
                     "physical command; fresh pre-write gateway readback will "
                     "verify the live configuration",
                     persisted=persisted, last_verified_applied=last_verified,
                     persisted_observed_at=persisted_observed_at,
                     current_verified_at=current_verified_at,
                     snapshot_original=original_value)
            else:
                block("persisted_remote_power_mismatch",
                      "Current published 0x1105/5 readback does not match last verified state",
                      persisted=persisted, last_verified_applied=last_verified,
                      snapshot_original=original_value,
                      persisted_observed_at=persisted_observed_at,
                      current_verified_at=current_verified_at)

    if action == "apply" and isinstance(proposed_value, Mapping) and \
            isinstance(last_verified, Mapping):
        flags = proposed_value.get("power_control_flags")
        if isinstance(flags, int) and not isinstance(flags, bool):
            if not flags & 0x0001:
                for field in ("active_export_limit_raw", "active_import_limit_raw"):
                    if proposed_value.get(field) != last_verified.get(field):
                        block("inactive_active_limit_changed",
                              f"{field} cannot change while 0x1105 bit0 active control is clear",
                              field=field)
            if not flags & 0x0002:
                for field in ("reactive_power_setpoint_raw", "power_factor_setpoint_raw"):
                    if proposed_value.get(field) != last_verified.get(field):
                        block("inactive_reactive_target_changed",
                              f"{field} cannot change while 0x1105 bit1 reactive control is clear",
                              field=field)
            elif not flags & 0x0004:
                if proposed_value.get("power_factor_setpoint_raw") != \
                        last_verified.get("power_factor_setpoint_raw"):
                    block("inactive_pf_target_changed",
                          "power_factor_setpoint_raw cannot change while 0x1105 bit2 "
                          "selects reactive-Q mode")
            elif flags & 0x0004:
                if proposed_value.get("reactive_power_setpoint_raw") != \
                        last_verified.get("reactive_power_setpoint_raw"):
                    block("inactive_power_factor_mode_target_changed",
                          "reactive_power_setpoint_raw cannot change while 0x1105 "
                          "bit2 selects power-factor mode")

    # Fresh electrical telemetry, operating mode dependency and protections.
    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = _required_control_measurements(frame, warn)
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode = frame.measurements.get("energy_management_mode")
    mode_value = mode.value if mode and mode.usable else None
    allowed_modes = (0, 3)
    if mode_value not in allowed_modes:
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is not in the reviewed "
              f"remote-power commissioning scope {allowed_modes}")
    elif action == "apply" and isinstance(proposed_value, Mapping) and \
            isinstance(last_verified, Mapping):
        proposed_flags = proposed_value.get("power_control_flags")
        last_flags = last_verified.get("power_control_flags")
        flags_changed = proposed_flags != last_flags
        required_functions: list[str] = []
        if proposed_value.get("power_factor_setpoint_raw") != \
                last_verified.get("power_factor_setpoint_raw"):
            required_functions.append("power_factor_target")
        if proposed_value.get("reactive_power_setpoint_raw") != \
                last_verified.get("reactive_power_setpoint_raw"):
            required_functions.append("reactive_power_target")
        if proposed_value.get("active_export_limit_raw") != \
                last_verified.get("active_export_limit_raw"):
            required_functions.append("active_output_limit")
        if proposed_value.get("active_import_limit_raw") != \
                last_verified.get("active_import_limit_raw"):
            required_functions.append("active_input_limit")
        if flags_changed:
            bits = 0
            for flags in (proposed_flags, last_flags):
                if isinstance(flags, int) and not isinstance(flags, bool):
                    bits |= flags
            if bits & 0x0001:
                required_functions.extend((
                    "active_output_limit", "active_input_limit"))
            if bits & 0x0002:
                required_functions.append(
                    "power_factor_target" if bits & 0x0004
                    else "reactive_power_target")
        for function_id in dict.fromkeys(required_functions):
            applicability = device_function_mode_applicability(
                function_id, mode_value, device_id=device_id,
                firmware=firmware, protocol_version=protocol_version)
            if applicability != APPLICABLE:
                block("operating_mode_applicability_not_verified",
                      f"{function_id} applicability in verified operating mode "
                      f"{mode_value!r} is not verified for this exact "
                      "device/firmware; no write permitted without "
                      "mode-specific commissioning evidence.",
                      observed_mode=mode_value, function_id=function_id,
                      mode_applicability=applicability)
    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established",
                  read_word_count=read_words,
                  supported_fault_words=supported_words)
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set and preserved; word-0 bit 12 / "
                 "combined bit 28 is firmware-identified as 'Battery "
                 "low-temperature charging indication' (firmware defaults only, "
                 "runtime configuration unverified; other bits unresolved). This "
                 "command does not alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": "0x1105/5 FC16 flags/export/import/reactive-Q/PF block",
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "state_tracking": {
            "immutable_original": original_value,
            "last_verified_applied": last_verified,
            "persisted_observed": persisted,
            "proposed": proposed_value,
            "action": action,
        },
        "operating_mode_dependency": (
            "Documentation describes 0x1105-0x110B as an independent real-time "
            "Power Scheduling block gated by 0x1105 enable bits without a stated "
            "Passive-mode requirement. Applicability is resolved per exact "
            "device/firmware verified mode: ARI V120005/01.36 Passive mode-3 "
            "power-factor is physically verified; reactive-Q/active limits in "
            "Passive and all Labor Passive combinations remain fail-closed. "
            "Restoration of captured originals remains permitted."),
        "flags_enable_contract": {
            "bit0": "active power output/input percentage limits enable",
            "bit1": "reactive power enable",
            "bit2": "reactive mode: 0 = reactive-Q target 0x1108, 1 = PF target 0x1109",
            "higher_bits": "unresolved/version-dependent; not written",
        },
        "note": ("Smallest contiguous reviewed block covering flags, active "
                 "export/import limits, reactive-Q and PF targets. 0x110A/0x110B "
                 "remain out of scope and read-only. Device/firmware/mode "
                 "applicability and commissioning evidence are resolved from "
                 "the shared capability model; ARI Passive power-factor is "
                 "verified by 2026-12-30 evidence while other unlisted "
                 "combinations remain fail-closed."),
    }


def build_remote_power_block_plan(device_id: str, firmware: str, *,
                                  proposed: Mapping[str, Any],
                                  current: Mapping[str, Any],
                                  protocol_version: str | None = None,
                                  gateway_channel: str | None = None,
                                  slave_id: int | None = None) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    ok, reason = validate_remote_power_values(proposed)
    if not ok:
        raise PhysicalCommandError(f"Proposed 0x1105/5 block invalid: {reason}")
    ok, reason = validate_remote_power_values(current)
    if not ok:
        raise PhysicalCommandError(f"Current 0x1105/5 block invalid: {reason}")
    words = encode_remote_power_block(proposed)
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_remote_power_block",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": REMOTE_POWER_BLOCK_ADDRESS,
        "register_width": REMOTE_POWER_BLOCK_WIDTH,
        "register_hex": "0x1105",
        "proposed_value": dict(proposed),
        "raw_encoded_words": words,
        "encoding": (
            "five U16/I16 words at 0x1105-0x1109: Power_Control U16 flags, "
            "Active_Power_Export_Limit U16 x0.1%, Active_Power_Import_Limit "
            "U16 x0.1%, Reactive_Power_Setting I16 x0.1%, Power_Factor_Setting "
            "I16 x0.01 p.u."),
        "unit": "flags/% raw/raw/p.u.",
        "original_value": dict(current),
        "expected_readback": {"raw_words": list(words), "decoded": dict(proposed)},
        "expected_electrical_response": (
            "Reactive Q (0x1108) or PF (0x1109) target may change aggregate "
            "reactive/AC power at the inverter end when 0x1105 bit1 is set; "
            "active import/export percentages (0x1106/0x1107) limit aggregate "
            "active power only when bit0 is set. These are aggregate controls, "
            "not per-phase active-power or battery-charge dispatch. Measure PCC "
            "phases/total, inverter AC, battery/PV/DC-bus and grid import before "
            "and after; verify grid-code limits remain satisfied."),
        "documented_sources": [
            "SOFAR G3 V1.22 sheet 3 rows 611-615; 2021 PDF 0x1105-0x1109",
            "SOFAR G3 V1.17/V1.22 contiguous remote-control range write note",
            "SOFAR G3 V1.43 [Power Scheduling] 0x1105 length-4 FC16 example",
        ],
        "write_group": {
            "selected_register_address": 0x1105,
            "selected_width": 5,
            "registers": "0x1105-0x1109",
            "basis": ("smallest contiguous block covering enable flags and the "
                      "three prioritized targets; preserves all untouched neighbor "
                      "words atomically; exact V120005/01.36 5-word acceptance must "
                      "be confirmed by supervised commissioning"),
            "excluded": "0x110A-0x110B ramp/response remain read-only/out of scope",
        },
        "required_authorization": {
            "scope": "remote_power_block_0x1105_5",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or confirmations false",
            "authorization lacks exact 0x1105/5 block bounds",
            "pre-write fresh 0x1105/5 readback does not match current verified block",
            "remote1 mask missing/unsupported for 0x1105-0x1109",
            "operating mode is not verified Self-use (apply) or not 0/3 (restore)",
            "fault/BMS protection or required fresh electrical evidence missing/active",
            "inactive control field changed or unknown flag bits requested",
            "gateway timeout/uncertain outcome; no automatic retry",
            "post-write readback mismatch",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_remote_power_block_0x1105_5",
            "restore_value": dict(current),
            "expected_readback": {"raw_words": encode_remote_power_block(current),
                                  "decoded": dict(current)},
            "disables_remote_control_first": True,
            "ordered_before_passive_schedule_or_mode_restore": True,
            "software_rollback_not_electrical_shutdown": True,
            "supervised_recovery_required": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def build_physical_command_plan(device_id: str, firmware: str, *, value: int,
                                original_value: int,
                                register_address: int = COMMAND_REGISTER_ADDRESS,
                                register_width: int | None = None,
                                protocol_version: str | None = None,
                                gateway_channel: str | None = None,
                                slave_id: int | None = None,
                                allowed_mode_values: Any = None
                                ) -> dict[str, Any]:
    """Return the exact reviewed plan for a supported physical command."""
    identity = {
        "protocol_version": protocol_version,
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
    }
    if register_address == OPERATING_MODE_REGISTER_ADDRESS:
        return build_physical_operating_mode_plan(
            device_id, firmware, value=value, original_value=original_value,
            allowed_mode_values=allowed_mode_values, **identity)
    if register_address == PASSIVE_SCHEDULE_REGISTER_ADDRESS:
        extended = (
            register_width == PASSIVE_EXTENDED_REGISTER_WIDTH or
            (register_width is None and isinstance(value, Mapping) and
             any(field in value for field in PASSIVE_EXTENDED_FIELDS[3:])))
        if extended:
            return build_passive_schedule_extended_plan(
                device_id, firmware, proposed_schedule=value,
                current_schedule=original_value, **identity)
        return build_passive_schedule_plan(
            device_id, firmware, proposed_schedule=value,
            current_schedule=original_value, **identity)
    if register_address == REMOTE_POWER_BLOCK_ADDRESS:
        return build_remote_power_block_plan(
            device_id, firmware, proposed=value, current=original_value,
            **identity)
    if register_address == FEED_IN_LIMIT_ADDRESS:
        return build_feed_in_limit_plan(
            device_id, firmware, proposed=value, current=original_value,
            **identity)
    if register_address == REMOTE_ON_OFF_ADDRESS:
        return build_remote_on_off_plan(
            device_id, firmware, proposed=value, current=original_value,
            **identity)
    if register_address == PEAK_SHAVING_ADDRESS:
        return build_peak_shaving_thresholds_plan(
            device_id, firmware, proposed=value, current=original_value,
            **identity)
    if register_address != COMMAND_REGISTER_ADDRESS:
        raise PhysicalCommandError(
            "Physical command register must be exact 0x1038, 0x1104, 0x1110, "
            "0x1187, 0x1105, 0x1023 or 0x1130")
    if isinstance(value, bool) or value not in COMMAND_ALLOWED_VALUES:
        raise PhysicalCommandError("Unbalanced Support value must be 0 or 1")
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip():
        raise PhysicalCommandError("Plan identity requires configured device_id and firmware")
    protocol_version = protocol_version or PHYSICAL_PROTOCOL_VERSION
    gateway_channel = gateway_channel or PHYSICAL_CHANNEL
    slave_id = slave_id if slave_id is not None else PHYSICAL_SLAVE_ID
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_unbalanced_support_mode",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "transport": "remote_rtu",
        "gateway_channel": gateway_channel,
        "slave_id": slave_id,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": COMMAND_REGISTER_ADDRESS,
        "register_width": COMMAND_REGISTER_WIDTH,
        "register_hex": "0x1038",
        "proposed_value": {"unbalanced_support": value},
        "raw_encoded_words": [value],
        "encoding": "U16 0 disabled / 1 enabled",
        "unit": "mode",
        "original_value": {"unbalanced_support": original_value},
        "expected_readback": {"raw_words": [value],
                              "decoded": {"unbalanced_support": value}},
        "expected_electrical_response": (
            "Per-phase inverter AC current/output response may change under "
            "unbalanced AC load/PCC conditions; LOAD/PCC/inverter AC/battery/PV/"
            "DC-bus measurements are captured before/after. Exact response is "
            "not guaranteed by documentation."),
        "required_authorization": {
            "scope": "single_experiment_physical_write",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or operator/shutdown confirmations false",
            "pre-write fresh 0x1038 readback != captured original",
            "flash/mask evidence missing or 0x1038 unsupported",
            "Parallel Control 0x1035 != 0",
            "any active/unmapped fault bit or BMS protection bit",
            "stale/missing required electrical measurement or operating state != 2",
            "gateway busy/unavailable/timeout or any write outcome uncertain",
            "post-write readback mismatch or any non-0x1038 proposal change",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_unbalanced_support_0x1038",
            "restore_value": original_value,
            "expected_readback": {"unbalanced_support": original_value},
            "software_rollback_not_electrical_shutdown": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


__all__ = [
    "PHYSICAL_DEVICE_ID", "PHYSICAL_FIRMWARE", "PHYSICAL_PROTOCOL_VERSION",
    "PHYSICAL_CHANNEL", "PHYSICAL_SLAVE_ID", "COMMAND_REGISTER_ADDRESS",
    "COMMAND_REGISTER_WIDTH", "COMMAND_FUNCTION_CODE", "COMMAND_ALLOWED_VALUES",
    "OPERATING_MODE_REGISTER_ADDRESS", "OPERATING_MODE_REGISTER_WIDTH",
    "OPERATING_MODE_ALLOWED_VALUES", "OPERATING_MODE_BASE_ALLOWED_VALUES",
    "PASSIVE_SCHEDULE_REGISTER_ADDRESS",
    "PASSIVE_SCHEDULE_REGISTER_WIDTH", "PASSIVE_SCHEDULE_FIELDS",
    "PASSIVE_SCHEDULE_MAX_ABS_W", "PASSIVE_EXTENDED_REGISTER_ADDRESS",
    "PASSIVE_EXTENDED_REGISTER_WIDTH", "PASSIVE_EXTENDED_FIELDS",
    "PASSIVE_EXTENDED_MAX_ABS_W", "PASSIVE_EXTENDED_POLICY",
    "REMOTE_POWER_BLOCK_ADDRESS",
    "REMOTE_POWER_BLOCK_WIDTH", "REMOTE_POWER_FIELDS",
    "REMOTE_POWER_MAX_BOUNDS", "REMOTE_ON_OFF_ADDRESS",
    "REMOTE_ON_OFF_WIDTH", "REMOTE_ON_OFF_FIELD",
    "REMOTE_ON_OFF_ALLOWED_VALUES",
    "FEED_IN_LIMIT_ADDRESS",
    "FEED_IN_LIMIT_WIDTH", "FEED_IN_LIMIT_FIELDS",
    "FEED_IN_LIMIT_MAX_BOUNDS", "FEED_IN_LIMIT_REVIEWED_MODES",
    "FEED_IN_LIMIT_UNRESOLVED_MODES", "PEAK_SHAVING_ADDRESS",
    "PEAK_SHAVING_WIDTH", "PEAK_SHAVING_FIELDS", "PEAK_SHAVING_MIN_W",
    "PEAK_SHAVING_MAX_W", "PEAK_SHAVING_MAX_BOUNDS",
    "PEAK_SHAVING_COMMAND_ID", "PEAK_SHAVING_COMMAND_TYPE",
    "SUPPORTED_COMMAND_POLICIES",
    "MAX_AUTHORIZATION_VALIDITY_S", "MAX_SESSION_COMMANDS",
    "MAX_SESSION_DURATION_S", "DEFAULT_SESSION_COMMANDS",
    "DEFAULT_SESSION_DURATION_S", "DEFAULT_AUTHORIZATION_VALIDITY_S",
    "RESTORATION_VALIDITY_ALLOWANCE_S", "LEGACY_EXPERIMENTAL_POLICY",
    "RESTORATION_MAX_COMMANDS",
    "RESTORATION_MAX_SESSION_DURATION_S", "RESTORATION_MAX_VALIDITY_S",
    "PhysicalCommandScope", "parse_physical_command_scope",
    "COMMAND_EXECUTION_CLASSIFICATION", "AUTHORIZATION_ENV",
    "DEFAULT_AUTHORIZATION_FILE", "PhysicalCommandError",
    "PhysicalCommandTransportError", "PhysicalCommandAuthorization",
    "authorization_path", "validate_command_token_file",
    "load_physical_command_authorization", "command_policy_for",
    "PhysicalCommandClient", "exact_changes_summary",
    "evaluate_unbalanced_support_preflight",
    "evaluate_operating_mode_preflight",
    "evaluate_passive_schedule_preflight",
    "evaluate_remote_power_block_preflight",
    "validate_remote_power_values", "encode_remote_power_block",
    "decode_remote_power_block", "remote_power_values_from_config",
    "validate_feed_in_limit_values", "encode_feed_in_limit_block",
    "decode_feed_in_limit_block", "feed_in_limit_values_from_config",
    "evaluate_feed_in_limit_preflight", "build_feed_in_limit_plan",
    "validate_peak_shaving_values", "encode_peak_shaving_block",
    "decode_peak_shaving_block", "peak_shaving_values_in_manufacturer_range",
    "peak_shaving_values_from_config", "evaluate_peak_shaving_thresholds_preflight",
    "build_peak_shaving_thresholds_plan",
    "validate_remote_on_off_value", "remote_on_off_value_from_config",
    "evaluate_remote_on_off_preflight", "build_remote_on_off_plan",
    "build_physical_operating_mode_plan", "build_passive_schedule_plan",
    "build_passive_schedule_extended_plan",
    "build_remote_power_block_plan", "build_physical_command_plan",
]
