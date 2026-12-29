"""Phase 6 per-device physical commissioning preparation policy (execution disabled).

This module prepares the configured inverter identity, firmware/protocol
applicability, serial-device binding, operator authorization, command
allowlist, snapshot integrity and restoration plan for a future explicitly
authorized physical experiment.  It never opens a serial port or transmits a
command.  Physical execution remains unavailable in Phase 6 unless a later
phase explicitly changes the reviewed deployment gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from ari_sofar.control.gateway_auth import WriteAuthorizationGrant
from ari_sofar.device_ids import ARI_DEVICE_ID
from ari_sofar.control.models import CommandType
from ari_sofar.control.restoration import (
    ControlConfigurationSnapshot, build_restoration_plan,
    capture_original_configuration, validate_restoration_destination,
)
from ari_sofar.ems.models import I32_MAX, I32_MIN, parse_timestamp
from ari_sofar.ems.simulator import decode_i32, decode_passive_setpoints

from .policy import (BenchCommandPolicy, REVIEWED_BENCH_GROUPS,
                     MAX_GRANT_VALIDITY_S)
from ari_sofar.storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
)

ARI_MODEL = "HYD 10KTL-3PH"
ARI_FIRMWARE = "V120005"
ARI_PROTOCOL_VERSION = "01.36"
ARI_SLAVE_ID = 1
ARI_SERIAL_PATH_PREFIX = "/dev/serial/by-id/"

PHYSICAL_ENVIRONMENT = "physical_inverter_commissioning"
PHYSICAL_PREPARATION_CLASSIFICATION = "physical_inverter_preparation"
PHYSICAL_EXECUTION_CLASSIFICATION = "physical_inverter_commissioning"
PHASE6_PHYSICAL_EXECUTION_AVAILABLE = False
MAX_PHYSICAL_AUTHORIZATION_VALIDITY_S = 900.0
MAX_PHYSICAL_SESSION_DURATION_S = 600
MAX_PHYSICAL_OPERATOR_POWER_W = 10000
MAX_PHYSICAL_COMMANDS = 50

PHYSICAL_READBACK_REGISTERS = ((0x1110, 1), (0x1184, 2), (0x1187, 6))
PHYSICAL_SNAPSHOT_RAW_KEYS = ((0x1110, 1), (0x1184, 2), (0x1187, 6))


class PhysicalCommissioningError(ValueError):
    """Invalid physical commissioning preparation configuration or request."""


class PhysicalExecutionDisabledError(PhysicalCommissioningError):
    """Physical execution is deliberately unavailable during Phase 6."""


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class PhysicalCommandPolicy:
    device_id: str = ARI_DEVICE_ID
    firmware: str = ARI_FIRMWARE
    protocol_version: str = ARI_PROTOCOL_VERSION
    slave_id: int = ARI_SLAVE_ID
    gateway_channel: str = ""
    expected_serial_path: str = ""
    allowed_groups: tuple[str, ...] = tuple(REVIEWED_BENCH_GROUPS)
    allow_fc06: bool = False
    environment: str = PHYSICAL_ENVIRONMENT
    model: str = ARI_MODEL

    def __post_init__(self):
        for field, limit in (("device_id", 128), ("firmware", 128),
                             ("protocol_version", 64), ("model", 128)):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise PhysicalCommissioningError(
                    f"Physical commissioning policy requires bounded non-empty {field}")
        if isinstance(self.slave_id, bool) or not isinstance(self.slave_id, int) or \
                not 1 <= self.slave_id <= 247:
            raise PhysicalCommissioningError(
                "Physical commissioning policy requires slave_id 1..247")
        if not isinstance(self.gateway_channel, str) or \
                not self.gateway_channel.strip() or len(self.gateway_channel) > 128:
            raise PhysicalCommissioningError(
                "Physical commissioning requires an exact existing gateway_channel")
        path = self.expected_serial_path
        if not isinstance(path, str) or not path.strip():
            raise PhysicalCommissioningError(
                "Physical commissioning requires an exact expected_serial_path")
        if not path.startswith(ARI_SERIAL_PATH_PREFIX):
            raise PhysicalCommissioningError(
                "Physical commission serial binding must be an exact persistent "
                f"{ARI_SERIAL_PATH_PREFIX}... path; PTY, ttyUSB fallback and wildcard "
                "selection are forbidden")
        if any(char in path for char in "*?[]") or ".." in path or \
                not path.split(ARI_SERIAL_PATH_PREFIX, 1)[1].strip():
            raise PhysicalCommissioningError(
                "Physical serial binding must not contain wildcard/traversal patterns")
        if not isinstance(self.allowed_groups, (list, tuple)) or \
                not self.allowed_groups:
            raise PhysicalCommissioningError(
                "Physical commissioning allowed_groups must be non-empty")
        if any(group not in REVIEWED_BENCH_GROUPS for group in self.allowed_groups):
            raise PhysicalCommissioningError(
                "Physical commissioning command group is outside the reviewed allowlist")
        if self.allow_fc06 is not False:
            raise PhysicalCommissioningError(
                "FC06 is not approved for physical commissioning in Phase 6; "
                "manufacturer function-code evidence requires FC16 or explicit approval")
        if self.environment != PHYSICAL_ENVIRONMENT:
            raise PhysicalCommissioningError(
                "Physical commissioning must explicitly declare "
                f"environment={PHYSICAL_ENVIRONMENT!r}")

    @property
    def allowed_ranges(self) -> frozenset[tuple[int, int]]:
        return frozenset(
            REVIEWED_BENCH_GROUPS[name].range_key for name in self.allowed_groups)

    def validate_device_identity(self, *, device_id: Any, firmware: Any,
                                 protocol_version: Any, slave_id: Any) -> None:
        if device_id != self.device_id:
            raise PhysicalCommissioningError(
                f"Physical commission device {device_id!r} is not authorized; "
                f"only {self.device_id!r} is permitted")
        if firmware != self.firmware:
            raise PhysicalCommissioningError(
                f"Physical commission firmware {firmware!r} != {self.firmware!r}")
        if protocol_version != self.protocol_version:
            raise PhysicalCommissioningError(
                f"Physical commission protocol {protocol_version!r} != "
                f"{self.protocol_version!r}")
        if isinstance(slave_id, bool) or slave_id != self.slave_id:
            raise PhysicalCommissioningError(
                f"Physical commission slave_id {slave_id!r} != {self.slave_id!r}")

    def validate_serial_binding(self, *, actual_serial_path: Any,
                                actual_channel: Any) -> None:
        if not isinstance(actual_channel, str) or actual_channel != self.gateway_channel:
            raise PhysicalCommissioningError(
                "Serial binding channel mismatch; no automatic channel selection")
        if not isinstance(actual_serial_path, str) or \
                actual_serial_path != self.expected_serial_path:
            raise PhysicalCommissioningError(
                "Serial binding path mismatch; exact persistent serial-by-id "
                "binding is required and fallback is forbidden")

    def validate_plan(self, plan: Mapping[str, Any] | Any):
        if hasattr(plan, "to_dict"):
            data = plan.to_dict()
        elif isinstance(plan, Mapping):
            data = dict(plan)
        else:
            raise PhysicalCommissioningError("Command plan must be a mapping")
        if data.get("read_only") is True or data.get(
                "command_type") == CommandType.READ_CURRENT_CONTROL_CONFIGURATION.value:
            raise PhysicalCommissioningError(
                "Read configuration plans are not physical write commands")
        try:
            BenchCommandPolicy._check_plan_mapping(data)
        except Exception as exc:
            raise PhysicalCommissioningError(str(exc)) from exc
        if data.get("prepared_only") is not True:
            raise PhysicalCommissioningError("Command plan must keep prepared_only=true")
        command_type = data.get("command_type")
        group = None
        for candidate in REVIEWED_BENCH_GROUPS.values():
            if command_type in candidate.command_types:
                group = candidate
                break
        if group is None:
            raise PhysicalCommissioningError(
                f"Unsupported physical command type {command_type!r}")
        if group.name not in self.allowed_groups:
            raise PhysicalCommissioningError(
                f"Physical command group {group.name!r} is not enabled")
        if data.get("device_id") != self.device_id or \
                data.get("firmware") != self.firmware:
            raise PhysicalCommissioningError(
                "Command plan identity does not match configured commissioning target")
        if data.get("register_address") != group.address or \
                data.get("register_width") != group.width:
            raise PhysicalCommissioningError(
                f"Physical command needs exact {group.name} target "
                f"0x{group.address:04X}/{group.width}")
        if data.get("function_code") != 16:
            raise PhysicalCommissioningError(
                "Physical commissioning permits FC16 only in Phase 6")
        try:
            BenchCommandPolicy._verify_encoding(data, group)
        except Exception as exc:
            raise PhysicalCommissioningError(str(exc)) from exc
        if data.get("transport") not in (None, "remote_rtu", PHYSICAL_ENVIRONMENT):
            raise PhysicalCommissioningError(
                "Physical command plan transport must be the configured remote_rtu gateway path")
        return group

    def validate_readback(self, address: Any, width: Any) -> None:
        if (address, width) not in PHYSICAL_READBACK_REGISTERS:
            raise PhysicalCommissioningError(
                f"Physical readback 0x{address!r}/{width!r} is outside the exact "
                "reviewed groups")

    def summary(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "device_id": self.device_id,
            "model": self.model,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "slave_id": self.slave_id,
            "gateway_channel": self.gateway_channel,
            "expected_serial_path": self.expected_serial_path,
            "allowed_groups": list(self.allowed_groups),
            "allow_fc06": False,
            "physical_execution_available": PHASE6_PHYSICAL_EXECUTION_AVAILABLE,
            "phase6_preparation_only": True,
            "bench_isolation_preserved": True,
        }


@dataclass(frozen=True)
class PhysicalOperatorAuthorization:
    authorization_id: str
    operator: str
    device_id: str
    firmware: str
    protocol_version: str
    gateway_channel: str
    expected_serial_path: str
    experiment_id: str
    scope: str
    issued_at: str
    expires_at: str
    max_commands: int
    max_session_duration_s: int
    max_gdes_w: int
    max_battery_w: int
    physical_execution_authorized: bool = False
    preparation_only: bool = True
    revoked: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "operator": self.operator,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "gateway_channel": self.gateway_channel,
            "expected_serial_path": self.expected_serial_path,
            "experiment_id": self.experiment_id,
            "scope": self.scope,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "max_commands": self.max_commands,
            "max_session_duration_s": self.max_session_duration_s,
            "max_gdes_w": self.max_gdes_w,
            "max_battery_w": self.max_battery_w,
            "physical_execution_authorized": False,
            "preparation_only": bool(self.preparation_only),
            "revoked": bool(self.revoked),
            "physical_transmission": False,
        }


def validate_physical_authorization(
    authorization: PhysicalOperatorAuthorization | Mapping[str, Any],
    policy: PhysicalCommandPolicy,
    *,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    data = (authorization.to_public_dict()
            if hasattr(authorization, "to_public_dict")
            else dict(authorization or {}))
    required = (
        "authorization_id", "operator", "device_id", "firmware",
        "protocol_version", "gateway_channel", "expected_serial_path",
        "experiment_id", "scope", "issued_at", "expires_at", "max_commands",
        "max_session_duration_s", "max_gdes_w", "max_battery_w")
    missing = [key for key in required if key not in data]
    if missing:
        raise PhysicalCommissioningError(
            "Physical authorization missing field(s): " + ", ".join(missing))
    if not isinstance(data["authorization_id"], str) or \
            not data["authorization_id"].strip():
        raise PhysicalCommissioningError("authorization_id is required")
    if not isinstance(data["experiment_id"], str) or \
            not data["experiment_id"].strip():
        raise PhysicalCommissioningError("experiment_id is required")
    if not isinstance(data["operator"], str) or not data["operator"].strip():
        raise PhysicalCommissioningError("operator is required")
    policy.validate_device_identity(
        device_id=data["device_id"], firmware=data["firmware"],
        protocol_version=data["protocol_version"], slave_id=policy.slave_id)
    if data["gateway_channel"] != policy.gateway_channel or \
            data["expected_serial_path"] != policy.expected_serial_path:
        raise PhysicalCommissioningError(
            "Physical authorization serial/channel binding mismatch")
    if data.get("revoked"):
        raise PhysicalCommissioningError("Physical authorization is revoked")
    if data.get("physical_execution_authorized") is True or \
            getattr(authorization, "physical_execution_authorized", False) is True:
        raise PhysicalExecutionDisabledError(
            "Physical execution authorization cannot be represented as granted "
            "during Phase 6 preparation")
    if data.get("preparation_only") is not True or \
            getattr(authorization, "preparation_only", True) is not True:
        raise PhysicalExecutionDisabledError(
            "Phase 6 authorizations are preparation-only")
    issued = parse_timestamp(data["issued_at"])
    expires = parse_timestamp(data["expires_at"])
    current = (parse_timestamp(now) if isinstance(now, str)
               else now if isinstance(now, datetime)
               else datetime.now(timezone.utc))
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if issued is None or expires is None or expires <= issued:
        raise PhysicalCommissioningError("Authorization timestamps are invalid")
    if (expires - issued).total_seconds() > MAX_PHYSICAL_AUTHORIZATION_VALIDITY_S:
        raise PhysicalCommissioningError(
            "Physical authorization validity exceeds short-lived maximum")
    if current < issued:
        raise PhysicalCommissioningError("Physical authorization is not yet valid")
    if current >= expires:
        raise PhysicalCommissioningError("Physical authorization is expired")
    max_commands = data["max_commands"]
    if isinstance(max_commands, bool) or not isinstance(max_commands, int) or \
            not 1 <= max_commands <= MAX_PHYSICAL_COMMANDS:
        raise PhysicalCommissioningError(
            f"max_commands must be an integer 1..{MAX_PHYSICAL_COMMANDS}")
    duration = data["max_session_duration_s"]
    if isinstance(duration, bool) or not isinstance(duration, int) or \
            not 1 <= duration <= MAX_PHYSICAL_SESSION_DURATION_S:
        raise PhysicalCommissioningError(
            f"max_session_duration_s must be an integer 1.."
            f"{MAX_PHYSICAL_SESSION_DURATION_S}")
    for field_name in ("max_gdes_w", "max_battery_w"):
        value = data[field_name]
        if isinstance(value, bool) or not isinstance(value, int) or \
                not 0 <= value <= MAX_PHYSICAL_OPERATOR_POWER_W:
            raise PhysicalCommissioningError(
                f"{field_name} must be an integer 0..{MAX_PHYSICAL_OPERATOR_POWER_W}")
    return {
        **data,
        "physical_execution_authorized": False,
        "preparation_only": True,
        "validated_at": current.isoformat(),
        "physical_transmission": False,
        "remaining_s": round((expires - current).total_seconds(), 3),
    }


def validate_physical_grant(grant: WriteAuthorizationGrant | Mapping[str, Any],
                            policy: PhysicalCommandPolicy) -> dict[str, Any]:
    if hasattr(grant, "to_public_dict"):
        data = grant.to_public_dict()
    elif hasattr(grant, "to_dict"):
        data = grant.to_dict()
    else:
        data = dict(grant or {})
    if data.get("device_id") != policy.device_id:
        raise PhysicalCommissioningError("Physical grant device mismatch")
    if data.get("slave_id") != policy.slave_id:
        raise PhysicalCommissioningError("Physical grant slave_id mismatch")
    if data.get("revoked"):
        raise PhysicalCommissioningError("Physical grant is revoked")
    function_codes = tuple(data.get("function_codes") or ())
    if function_codes != (16,):
        raise PhysicalCommissioningError(
            "Physical grant must authorize FC16 only")
    ranges = tuple(tuple(item) for item in data.get("register_ranges") or ())
    if not ranges or any(item not in policy.allowed_ranges for item in ranges):
        raise PhysicalCommissioningError(
            "Physical grant register range outside reviewed policy allowlist")
    required_ranges = set(policy.allowed_ranges)
    if not required_ranges.issubset(set(ranges)):
        raise PhysicalCommissioningError(
            "Physical grant must explicitly cover each enabled reviewed group")
    issued = parse_timestamp(data.get("issued_at"))
    expires = parse_timestamp(data.get("expires_at"))
    if issued is None or expires is None or expires <= issued:
        raise PhysicalCommissioningError("Physical grant timestamps invalid")
    if (expires - issued).total_seconds() > MAX_GRANT_VALIDITY_S:
        raise PhysicalCommissioningError(
            f"Physical grant validity exceeds short-lived maximum ({MAX_GRANT_VALIDITY_S:g} s)")
    max_commands = data.get("max_commands")
    if isinstance(max_commands, bool) or not isinstance(max_commands, int) or \
            not 1 <= max_commands <= MAX_PHYSICAL_COMMANDS:
        raise PhysicalCommissioningError("Physical grant max_commands invalid")
    max_rate = data.get("max_rate_per_minute")
    if isinstance(max_rate, bool) or not isinstance(max_rate, int) or \
            not 1 <= max_rate <= 6:
        raise PhysicalCommissioningError(
            "Physical grant max_rate_per_minute must be 1..6")
    return dict(data)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)


def _normalize_raw_words(raw_words: Mapping[Any, Any]) -> dict[int, list[int]]:
    if not isinstance(raw_words, Mapping):
        raise PhysicalCommissioningError("Snapshot raw_words mapping is required")
    normalized: dict[int, list[int]] = {}
    for key, value in raw_words.items():
        if isinstance(key, str):
            try:
                address = int(key, 16) if key.lower().startswith("0x") else int(key)
            except ValueError as exc:
                raise PhysicalCommissioningError(
                    f"Invalid snapshot raw_words address {key!r}") from exc
        elif isinstance(key, int) and not isinstance(key, bool):
            address = key
        else:
            raise PhysicalCommissioningError("Invalid snapshot raw_words address")
        if not isinstance(value, (list, tuple)) or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in value):
            raise PhysicalCommissioningError(
                "Snapshot raw words must be unsigned 16-bit integers")
        if address in normalized:
            raise PhysicalCommissioningError("Duplicate snapshot raw_words address")
        normalized[address] = list(value)
    for address, width in PHYSICAL_SNAPSHOT_RAW_KEYS:
        words = normalized.get(address)
        if words is None or len(words) != width:
            raise PhysicalCommissioningError(
                f"Snapshot missing exact raw words for 0x{address:04X}/{width}")
    if set(normalized) != {address for address, _ in PHYSICAL_SNAPSHOT_RAW_KEYS}:
        raise PhysicalCommissioningError(
            "Snapshot contains unreviewed raw register address")
    return normalized


def _snapshot_core(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "device_id": payload["device_id"],
        "firmware": payload["firmware"],
        "protocol_version": payload["protocol_version"],
        "values": {
            "energy_storage_mode": payload["energy_storage_mode"],
            "timeout_s": payload["timeout_s"],
            "timeout_action": payload["timeout_action"],
            "gdes_w": payload["gdes_w"],
            "blo_w": payload["blo_w"],
            "bup_w": payload["bup_w"],
        },
        "raw_words": {f"0x{address:04X}": list(words)
                      for address, words in sorted(
                          _normalize_raw_words(payload["raw_words"]).items())},
    }


def _snapshot_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        _canonical_json(_snapshot_core(payload)).encode("utf-8")).hexdigest()


def build_physical_snapshot_from_readback(
    readback: Mapping[str, Any], *, device_id: str = ARI_DEVICE_ID,
    firmware: str = ARI_FIRMWARE, protocol_version: str = ARI_PROTOCOL_VERSION,
    captured_at: str | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(device_id, str) or not device_id.strip() or \
            not isinstance(firmware, str) or not firmware.strip() or \
            not isinstance(protocol_version, str) or not protocol_version.strip():
        raise PhysicalCommissioningError(
            "Snapshot requires configured device_id, firmware and protocol_version")
    required = ("energy_storage_mode", "timeout_s", "timeout_action",
                "gdes_w", "blo_w", "bup_w", "raw_words")
    missing = [key for key in required if key not in readback]
    if missing:
        raise PhysicalCommissioningError(
            "Snapshot readback missing field(s): " + ", ".join(missing))
    raw = _normalize_raw_words(readback["raw_words"])
    mode = readback["energy_storage_mode"]
    timeout = readback["timeout_s"]
    action = readback["timeout_action"]
    gdes = readback["gdes_w"]
    blo = readback["blo_w"]
    bup = readback["bup_w"]
    for name, value, low, high in (
            ("energy_storage_mode", mode, 0, 4),
            ("timeout_s", timeout, 0, 65535),
            ("timeout_action", action, 0, 1),
            ("gdes_w", gdes, I32_MIN, I32_MAX),
            ("blo_w", blo, I32_MIN, I32_MAX),
            ("bup_w", bup, I32_MIN, I32_MAX)):
        if isinstance(value, bool) or not isinstance(value, int) or \
                not low <= value <= high:
            raise PhysicalCommissioningError(
                f"Snapshot {name} outside documented range")
    if blo > bup:
        raise PhysicalCommissioningError("Snapshot Blo > Bup is invalid")
    if raw[0x1110] != [mode] or raw[0x1184] != [timeout, action]:
        raise PhysicalCommissioningError(
            "Snapshot raw words do not match mode/timeout values")
    if (decode_passive_setpoints(raw[0x1187]) !=
            {"gdes_w": gdes, "blo_w": blo, "bup_w": bup}):
        raise PhysicalCommissioningError(
            "Snapshot raw setpoint words do not match decoded values")
    original = capture_original_configuration(
        {
            "energy_storage_mode": mode, "timeout_s": timeout,
            "timeout_action": action, "gdes_w": gdes, "blo_w": blo,
            "bup_w": bup, "raw_words": {
                f"0x{address:04X}": list(words)
                for address, words in sorted(raw.items())},
        },
        device_id=device_id, firmware=firmware,
        captured_at=captured_at or _iso_now(),
        provenance={
            **dict(provenance or {}),
            "protocol_version": protocol_version,
            "physical_execution": False,
            "read_only_snapshot": True,
            "raw_register_evidence_preserved": True,
        })
    snapshot = {
        **original.to_dict(),
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "energy_storage_mode": mode,
        "timeout_s": timeout,
        "timeout_action": action,
        "gdes_w": gdes, "blo_w": blo, "bup_w": bup,
        "raw_words": {f"0x{address:04X}": list(words)
                      for address, words in sorted(raw.items())},
        "physical_transmission": False,
        "prepared_only": True,
    }
    snapshot["integrity_sha256"] = _snapshot_digest(snapshot)
    return snapshot


def verify_physical_snapshot(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(snapshot, Mapping):
        raise PhysicalCommissioningError("Snapshot must be a mapping")
    required = ("device_id", "firmware", "protocol_version",
                "energy_storage_mode", "timeout_s", "timeout_action",
                "gdes_w", "blo_w", "bup_w", "raw_words", "integrity_sha256")
    missing = [key for key in required if key not in snapshot]
    if missing:
        raise PhysicalCommissioningError(
            "Snapshot missing field(s): " + ", ".join(missing))
    expected = _snapshot_digest(snapshot)
    if not isinstance(snapshot["integrity_sha256"], str) or \
            snapshot["integrity_sha256"] != expected:
        raise PhysicalCommissioningError(
            "Snapshot integrity_sha256 mismatch; snapshot was modified or corrupt")
    # Re-run complete value/raw consistency validation.
    validated = build_physical_snapshot_from_readback(
        {
            "energy_storage_mode": snapshot["energy_storage_mode"],
            "timeout_s": snapshot["timeout_s"],
            "timeout_action": snapshot["timeout_action"],
            "gdes_w": snapshot["gdes_w"], "blo_w": snapshot["blo_w"],
            "bup_w": snapshot["bup_w"], "raw_words": snapshot["raw_words"],
        },
        device_id=snapshot["device_id"], firmware=snapshot["firmware"],
        protocol_version=snapshot["protocol_version"],
        captured_at=snapshot.get("captured_at"))
    if validated["integrity_sha256"] != expected:
        raise PhysicalCommissioningError("Snapshot verification digest mismatch")
    return dict(snapshot)


def build_physical_restoration_plan(
        snapshot: Mapping[str, Any],
        restoration_destination: str = "captured_original"
) -> dict[str, Any]:
    snapshot = verify_physical_snapshot(snapshot)
    try:
        destination = validate_restoration_destination(restoration_destination)
    except ValueError as exc:
        raise PhysicalCommissioningError(str(exc)) from exc
    original = ControlConfigurationSnapshot(
        snapshot_id=snapshot.get("snapshot_id", "physical-snapshot"),
        device_id=snapshot["device_id"], firmware=snapshot["firmware"],
        captured_at=snapshot.get("captured_at") or _iso_now(),
        energy_storage_mode=snapshot["energy_storage_mode"],
        passive_manual_gdes_w=snapshot["gdes_w"],
        passive_manual_blo_w=snapshot["blo_w"],
        passive_manual_bup_w=snapshot["bup_w"],
        passive_timeout_s=snapshot["timeout_s"],
        passive_timeout_action=snapshot["timeout_action"],
        power_control_flags=None, active_export_limit_pct=None,
        active_import_limit_pct=None, remote_on_off=None,
        inverter_operating_state=2,
        raw_register_evidence=dict(snapshot["raw_words"]),
        provenance={
            "source": "physical_commissioning_read_only_snapshot",
            "integrity_sha256": snapshot["integrity_sha256"],
            "physical_transmission": False,
        },
        restoration_destination=destination)
    try:
        plan = build_restoration_plan(
            original, restoration_destination=destination)
    except ValueError as exc:
        raise PhysicalCommissioningError(str(exc)) from exc
    if destination == "mode_only_self_use":
        expected_steps = (
            ("0x1110 length 1", 0x1110, 1),
        )
    else:
        expected_steps = (
            ("0x1184 length 2", 0x1184, 2),
            ("0x1187 length 6", 0x1187, 6),
            ("0x1110 length 1", 0x1110, 1),
        )
    steps = plan.get("required_restoration_order", [])
    if len(steps) != len(expected_steps):
        raise PhysicalCommissioningError("Restoration plan step count mismatch")
    enriched_steps = []
    for step, (register_label, address, width) in zip(steps, expected_steps):
        if step.get("registers") != register_label:
            raise PhysicalCommissioningError(
                "Restoration plan order is not timeout -> setpoints -> mode"
                if destination != "mode_only_self_use" else
                "Mode-only restoration plan must contain only 0x1110 mode step")
        enriched_steps.append({
            **dict(step),
            "address": address, "width": width,
            "register_address": address, "register_width": width,
        })
    plan["required_restoration_order"] = enriched_steps
    plan.update({
        "snapshot_integrity_sha256": snapshot["integrity_sha256"],
        "restoration_destination": destination,
        "prepared_only": True,
        "executable": False,
        "physical_execution_available": False,
        "phase6_preparation_only": True,
        "physical_transmission": False,
        "operator_note": (
            "Software restoration plan only; not physical verification and not "
            "independent electrical shutdown"),
    })
    return plan


def capture_persisted_physical_snapshot(
    database: str | Path, *, device_id: str = ARI_DEVICE_ID,
    firmware: str = ARI_FIRMWARE, protocol_version: str = ARI_PROTOCOL_VERSION,
    captured_at: str | None = None,
) -> dict[str, Any]:
    """Read the latest raw control registers from persisted SQLite, read-only."""
    if not isinstance(device_id, str) or not device_id.strip():
        raise PhysicalCommissioningError(
            "Persisted physical snapshot requires an explicit device_id")
    path = Path(database)
    if not path.is_file():
        raise PhysicalCommissioningError("Production database is unavailable")
    try:
        db = open_sqlite_readonly(path, timeout=10, busy_timeout_ms=10000)
    except ReadOnlySqliteUnavailable as exc:
        raise PhysicalCommissioningError(
            f"Production database read-only access unavailable: {exc}") from exc
    try:
        required = (
            ("passive_timeout_group", 0x1184, 2),
            ("passive_setpoints", 0x1187, 6),
            ("energy_storage_mode", 0x1110, 1),
        )
        raw: dict[int, list[int]] = {}
        evidence: dict[str, Any] = {}
        for parameter_id, address, width in required:
            row = db.execute(
                """SELECT b.raw_words_json, b.response_received_at,
                          b.block_id, s.snapshot_id, s.kind
                   FROM auxiliary_blocks b
                   JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                   WHERE s.device_id=? AND b.parameter_id=?
                     AND b.outcome='success' AND b.decode_outcome='success'
                     AND b.start_address=? AND b.register_count=?
                   ORDER BY b.response_received_at DESC, b.block_id DESC
                   LIMIT 1""",
                (device_id, parameter_id, address, width)).fetchone()
            if row is None or row[0] is None:
                raise PhysicalCommissioningError(
                    f"Persisted snapshot missing {parameter_id} "
                    f"0x{address:04X}/{width}")
            words = json.loads(row[0])
            if not isinstance(words, list) or len(words) != width:
                raise PhysicalCommissioningError(
                    f"Persisted snapshot raw words invalid for {parameter_id}")
            raw[address] = [int(word) & 0xFFFF for word in words]
            evidence[parameter_id] = {
                "address": f"0x{address:04X}", "width": width,
                "observed_at": row[1], "block_id": row[2],
                "snapshot_id": row[3], "kind": row[4],
                "raw_words": list(raw[address]),
            }
        mode = raw[0x1110][0]
        timeout, action = raw[0x1184]
        setpoints = decode_passive_setpoints(raw[0x1187])
        return build_physical_snapshot_from_readback(
            {
                "energy_storage_mode": mode, "timeout_s": timeout,
                "timeout_action": action, "gdes_w": setpoints["gdes_w"],
                "blo_w": setpoints["blo_w"], "bup_w": setpoints["bup_w"],
                "raw_words": raw,
            },
            device_id=device_id, firmware=firmware,
            protocol_version=protocol_version,
            captured_at=captured_at,
            provenance={
                "source": "production_sqlite_read_only_latest_auxiliary_blocks",
                "database_read_only": True,
                "physical_transmission": False,
                "block_evidence": evidence,
            })
    finally:
        db.close()


def evaluate_physical_commissioning_preflight(
    *,
    policy: PhysicalCommandPolicy,
    authorization: PhysicalOperatorAuthorization | Mapping[str, Any],
    grant: WriteAuthorizationGrant | Mapping[str, Any],
    snapshot: Mapping[str, Any] | None,
    readiness_report: Mapping[str, Any] | Any | None,
    fault_coverage_policy: Mapping[str, Any] | None = None,
    emonio_validation: Mapping[str, Any] | None = None,
    bms_operating_envelope_approved: bool = False,
    physical_watchdog_verified: bool = False,
    physical_restoration_verified: bool = False,
    operator_on_site: bool = False,
    independent_shutdown_ready: bool = False,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    blockers: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}

    def block(code: str, detail: str, **evidence) -> None:
        blockers.append({"code": code, "detail": detail, **evidence})

    if not PHASE6_PHYSICAL_EXECUTION_AVAILABLE:
        block("phase6_physical_execution_disabled",
              "Phase 6 is preparation-only; physical execution is unavailable "
              "until a separately authorized commissioning phase")
    try:
        checks["authorization"] = validate_physical_authorization(
            authorization, policy, now=now)
    except Exception as exc:
        block("physical_authorization_invalid", str(exc))
    try:
        checks["grant"] = validate_physical_grant(grant, policy)
    except Exception as exc:
        block("physical_grant_invalid", str(exc))
    if snapshot is None:
        block("configuration_snapshot_missing",
              "A verified original control configuration snapshot is required")
        checks["snapshot"] = None
    else:
        try:
            verified = verify_physical_snapshot(snapshot)
            checks["snapshot"] = {
                "integrity_sha256": verified["integrity_sha256"],
                "captured_at": verified.get("captured_at"),
                "values": {
                    key: verified[key] for key in (
                        "energy_storage_mode", "timeout_s", "timeout_action",
                        "gdes_w", "blo_w", "bup_w")},
                "raw_evidence_preserved": True,
            }
            plan = build_physical_restoration_plan(verified)
            checks["restoration_plan_prepared"] = True
            checks["restoration_steps"] = [
                {"address": hex(step["address"]), "width": step["width"],
                 "action": step["action"]}
                for step in plan["required_restoration_order"]]
        except Exception as exc:
            block("configuration_snapshot_invalid", str(exc))
            checks["snapshot"] = None
    report = (readiness_report.to_dict()
              if hasattr(readiness_report, "to_dict")
              else dict(readiness_report or {}))
    readiness_status = report.get("overall_status")
    checks["readiness_status"] = readiness_status
    if readiness_status != "READY":
        for item in report.get("blockers", []):
            code = item.get("code") if isinstance(item, Mapping) else None
            if code:
                block(f"readiness_{code}",
                      "Readiness blocker remains unresolved")
        if not report.get("blockers"):
            block("readiness_not_ready",
                  f"Control readiness status is {readiness_status!r}")
    if not bms_operating_envelope_approved:
        block("bms_operating_envelope_not_approved",
              "Authoritative BMS charge/discharge permission and approved "
              "operating envelope are not established")
    fault = dict(fault_coverage_policy or {})
    checks["fault_coverage"] = fault
    if not fault.get("fault_free_allowed"):
        block("fault_coverage_not_approved",
              "Fault coverage policy requires manufacturer-confirmed "
              "firmware fault-map applicability and fresh supported words",
              reasons=fault.get("blockers") or ["fault_coverage_unknown"])
    emonio = dict(emonio_validation or {})
    checks["emonio_validation"] = emonio
    if not (emonio.get("pcc_sign_verified") is True and
            emonio.get("phase_mapping_verified") is True):
        block("independent_emoni_validation_pending",
              "Independent Emonio PCC sign/phase/CT validation is pending")
    if not physical_watchdog_verified:
        block("physical_watchdog_unverified",
              "Physical timeout/fallback watchdog behaviour has not been demonstrated")
    if not physical_restoration_verified:
        block("physical_restoration_unverified",
              "Physical restoration to autonomous self-use has not been demonstrated")
    if not operator_on_site:
        block("operator_not_on_site",
              "A qualified operator must be present for the supervised experiment")
    if not independent_shutdown_ready:
        block("independent_shutdown_not_ready",
              "Independent electrical shutdown/isolation arrangement is not confirmed")
    status = ("NOT_READY" if blockers else "PREPARED_NOT_EXECUTABLE")
    return {
        "status": status,
        "physical_execution_available": False,
        "phase6_preparation_only": True,
        "physical_transmission": False,
        "policy": policy.summary(),
        "checks": checks,
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "note": ("This preflight never authorizes or performs a physical write; "
                 "Phase 6 cannot execute the experiment"),
    }
