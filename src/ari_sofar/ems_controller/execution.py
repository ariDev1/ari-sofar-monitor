"""Phase 5A autonomous Fixed Passive execution and ownership lifecycle.

Safety boundary:
* execution is disabled by default and additionally requires an owner-only
  autonomous authorization file whose commissioning gates explicitly resolve
  the outstanding BMS/watchdog/restart/failure-mode questions;
* only Fixed Passive mode 3, the six-word 0x1187/6 block, and the optional
  authorized 0x1023/2 feed-in limitation and five-word 0x1105/5 remote power
  blocks are writeable via exact gateway rules; timeout/action 0x1184/2 is
  never written;
* writes are change-only, fresh-readback verified after every command, never
  automatically retried after an uncertain outcome, and bounded by a per-boot
  budget/cooldown;
* autonomous ownership is a durable local-owner lease with
  ``autonomous_control`` mode; manual control yields/release is explicit and
  failed handover never overwrites another owner's lease;
* the captured original restoration snapshot is immutable and persisted
  owner-only with a digest before any autonomous write.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import math
import os
from pathlib import Path
import socket
import ssl
import threading
import time
import uuid
from typing import Any, Callable, Mapping

from ..private_fs import write_all
from . import CONTROLLER_CONTRACT
from ..gateway.ownership import (
    CommandOwnershipClient, CommandOwnershipClientError,
)
from ..gateway.security import load_owner_only_token
from ..local_acquisition import SNAPSHOT_CONTRACT
from ..local_acquisition.client import SnapshotClient, SnapshotClientError
from .config import (
    EXECUTION_MODE_PERMANENT, EXECUTION_MODE_SUPERVISED, FIXED_PASSIVE,
    ExecutionConfig, EmsControllerConfig, controller_device_identity,
)
from .client import (
    READ_RETRY_ATTEMPTS, READ_RETRY_BACKOFF_S, READ_RETRYABLE_CATEGORIES,
    ReadOutcome, read_outcome_with_retry,
)
from .desired import DesiredConfigError, validate_desired_payload
from .plan import (
    BLOCK_SPECS, MASK_SPECS, decode_block, full_block_supported,
    mask_self_bits_set, mask_words_valid, supported_runs,
)
from .timestamp_integrity import outcome_timestamp_check
from ..control.bms import evaluate_charging_eligibility
from ..control.operating_modes import (
    APPLICABLE as MODE_APPLICABLE,
    device_function_mode_applicability,
    device_function_mode_qualification,
    peak_shaving_mode4_identity_supported,
)
from ..control.fault_coverage import build_fault_coverage_policy
from ..control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    interpret_bms_low_temperature_indication,
)

EXECUTION_SCHEMA_V1 = "ari_sofar_ems_controller_execution_v1"
# Legacy v1 schema remains accepted for migration/compatibility; new state is
# written as checksummed v2.
EXECUTION_SCHEMA = EXECUTION_SCHEMA_V1
EXECUTION_SCHEMA_V2 = "ari_sofar_ems_controller_execution_v2"
ORIGINAL_SNAPSHOT_SCHEMA = "ari_sofar_ems_controller_original_v1"
AUTONOMOUS_AUTHORIZATION_SCHEMA = (
    "ari_sofar_ems_controller_autonomous_authorization_v1"
)
SUPERVISED_COMMISSIONING_AUTHORIZATION_SCHEMA = (
    "ari_sofar_ems_controller_supervised_commissioning_authorization_v1"
)
AUTONOMOUS_OWNERSHIP_MODE = "autonomous_control"

STATE_MONITORING = "monitoring"
STATE_STARTING = "starting"
STATE_ACTIVATING = "activating"
STATE_ACTIVE = "active_regulation"
STATE_PAUSED = "paused"
STATE_MANUAL_OWNERSHIP = "manual_ownership"
STATE_RECOVERING = "recovering"
STATE_COMMUNICATION_LOST = "communication_lost"
STATE_FAULT = "fault"
STATE_RECOVERY_REQUIRED = "recovery_required"
STATE_RESTORING = "restoring"

STATE_LABELS = {
    STATE_MONITORING: "Monitoring",
    STATE_STARTING: "Starting",
    STATE_ACTIVATING: "Activating",
    STATE_ACTIVE: "Active regulation",
    STATE_PAUSED: "Paused",
    STATE_MANUAL_OWNERSHIP: "Manual ownership",
    STATE_RECOVERING: "Recovering",
    STATE_COMMUNICATION_LOST: "Communication lost",
    STATE_FAULT: "Fault / blocked",
    STATE_RECOVERY_REQUIRED: "Recovery required",
    STATE_RESTORING: "Restoring",
}

REQUIRED_COMMISSIONING_GATES = (
    "bms_alarm_bit28_resolved",
    "bms_protection_and_limits_verified",
    "passive_watchdog_disabled_failure_mode_accepted",
    "inverter_restart_behavior_verified",
    "communication_loss_behavior_verified",
    "controller_restart_recovery_verified",
    "independent_electrical_shutdown_ready",
    "operator_commissioning_approved",
)
PERMANENT_UNATTENDED_COMMISSIONING_GATES = REQUIRED_COMMISSIONING_GATES
SUPERVISED_COMMISSIONING_GATES = (
    "operator_present_direct_supervision",
    "single_bounded_activation_attempt_accepted",
    "continuous_battery_protection_monitoring_accepted",
    "manual_stop_and_restore_ready",
)
SUPERVISED_COMMISSIONING_REQUIREMENTS_REMAINING = (
    "Maintain direct operator supervision for the entire bounded activation "
    "window and be ready to execute Stop & Restore immediately.",
    "Confirm one single bounded Start EMS attempt only; no automatic retry, "
    "communication-loss recovery write or unattended reactivation occurs.",
    "Continuously monitor battery temperature/SOC/power and BMS protection/"
    "alarm words; any monitoring violation blocks writes and requires "
    "explicit operator action.",
    "Verify the captured original restoration snapshot and Stop & Restore "
    "readback path before commissioning; timeout/action 0x1184/2 remains "
    "untouched and battery/BMS preflight protections remain enforced.",
)
PERMANENT_UNATTENDED_REQUIREMENTS_REMAINING = (
    "Validate BMS charging eligibility using documented 0x9016 word-0 bit 12 "
    "/ combined U32 bit 28 low-temperature indication semantics together with "
    "actual protection words, unknown-alarm clearance, identified BMS "
    "firmware, temperature above the low-temperature charging boundary and "
    "fresh dynamic/configured current limits; genuine protection conditions "
    "remain fail-closed.",
    "Validate BMS protection, dynamic permission and operating-limit "
    "override behaviour with 0x1187/6 Blo/Bup targets, including 0x0644/"
    "0x0645 dynamic current limits and measured battery power.",
    "Define and verify communication-loss/controller-crash behavior while "
    "Passive timeout/action remains 0/0 disabled (no firmware fallback).",
    "Perform a supervised inverter power-cycle test to verify persisted mode "
    "and RAM-only schedule recovery.",
    "Confirm whether independent electrical/PCC feedback is required in "
    "addition to readback verification.",
    "Complete all permanent unattended commissioning gates and separate "
    "owner-only autonomous authorization/write credentials.",
)
COMMISSIONING_REQUIREMENTS_REMAINING = (
    "BMS 0x9016 word-0 bit 12 (mask 0x1000; combined U32 bit 28) is "
    "firmware-identified as 'Battery low-temperature charging indication' "
    "(firmware defaults: V010033 activate <=5.0 C / release >10.9 C; "
    "V010012 activate <=5.0 C / release >5.9 C). Verify the actual runtime "
    "BMS temperature thresholds/configuration, temperature-dependent "
    "current-limit/permission behavior at and above/below the indication, "
    "and whether the flag can remain set during permitted charging; raw "
    "bit 28 alone is not treated as harmless or as a proven unconditional "
    "charge prohibition, so autonomous execution stays blocked until "
    "verified.",
    "Validate BMS protection, dynamic permission and operating-limit "
    "override behaviour with 0x1187/6 Blo/Bup targets, including the "
    "relationship between the low-temperature charging indication, 0x0644/"
    "0x0645 dynamic current limits and measured battery power.",
    "Define and verify communication-loss/controller-crash behavior while "
    "Passive timeout/action remains 0/0 disabled (no firmware fallback).",
    "Perform a supervised inverter power-cycle test to verify persisted mode "
    "and RAM-only schedule recovery.",
    "Confirm whether independent electrical/PCC feedback is required in "
    "addition to readback verification.",
)
REQUIRED_LOCAL_BLOCKS = (
    ("energy_storage_mode", 0x1110, 1),
    ("passive_schedule", 0x1187, 6),
    ("passive_timeout_action", 0x1184, 2),
    ("operating_state", 0x0404, 1),
    ("battery_status", 0x0604, 6),
    ("fault_words_1_18", 0x0405, 18),
    ("fault_words_19_30", 0x0432, 12),
    ("bms_realtime", 0x900E, 8),
    ("bms_alarms", 0x9016, 2),
    ("bms_version", 0x900B, 1),
    ("battery_current_limits", 0x0644, 2),
)
REQUIRED_MASKS = (
    ("realtime_sysinfo_mask", 0x0400, 4),
    ("battery_totals_mask", 0x0640, 4),
    ("bms_system_mask", 0x9000, 4),
    ("remote_control_mask", 0x1100, 4),
    ("remote3_mask", 0x1180, 4),
)
# Blockers that describe temporarily unavailable evidence rather than a
# confirmed unsafe inverter state or configuration mismatch.  They enter a
# bounded recoverable degradation path (no writes, ownership retained) and
# only become terminal after communication_loss_limit consecutive failures.
_TRANSIENT_EVIDENCE_BLOCKER_PREFIXES = (
    "communication_unavailable:",
    "evidence_read_failed:",
    "mask_unavailable:",
    "fault_coverage_mask_unavailable:",
    "stale_evidence:",
)
_TRANSIENT_EVIDENCE_CATEGORIES = frozenset({
    "capability_unknown",
    "communication_error",
    "connection_error",
    "connection_lost",
    "gateway_busy",
    "gateway_timeout",
    "gateway_unavailable",
    "mask_not_acquired",
    "mask_unacquired",
    "network_timeout",
    "not_acquired",
    "on_demand_failed",
    "on_demand_timeout",
    "snapshot_block_failed",
    "snapshot_stale",
    "snapshot_unavailable",
    "timeout",
})
_TRANSIENT_EVIDENCE_BLOCKERS = frozenset({
    "battery_limit_voltage_unavailable",
    "battery_soc_missing",
    "battery_telemetry_missing",
    "battery_temperature_missing",
    "bms_alarm_status_unknown",
    "bms_cell_temperature_missing",
    "bms_protection_status_unknown",
    "capability_masks_not_usable",
    "evidence_generation_incoherent",
    "operating_state_missing",
    "required_configuration_evidence_missing",
})
# Ownership API/lease transport failures are temporary communication loss,
# never immediate ownership conflicts, authorization failures or safety faults.
_OWNERSHIP_TRANSIENT_TRANSPORT_CATEGORIES = frozenset({
    "snapshot_unavailable",
    "snapshot_stale",
    "network_timeout",
    "transport_error",
    "connection_error",
    "connection_lost",
    "timeout",
    "gateway_unavailable",
    "gateway_timeout",
    "gateway_busy",
})
_OWNERSHIP_CONTROL_HISTORY_EVENTS = frozenset({
    "ownership_acquired_for_control",
    "ownership_released_for_control",
})
_OWNERSHIP_HISTORY_PAGE_LIMIT = 1000
_OWNERSHIP_HISTORY_MAX_PAGES = 10
WRITE_ENDPOINT = "/v1/command/" + "write"
WRITE_PROTOCOL = "ari-rtu-gateway/1"
MAX_RESPONSE_BYTES = 262144
# Maximum ordered restoration steps for the only writable blocks (mode plus
# six-word Passive schedule): used only as a fail-closed fallback when the
# captured original/desired profile is unavailable for exact calculation.
MAX_RESTORATION_WRITE_STEPS = 3


class AutonomousAuthorizationError(ValueError):
    def __init__(self, message: str, *, category: str = "authorization_invalid",
                 blockers: list[str] | None = None):
        super().__init__(message)
        self.category = category
        self.blockers = list(blockers or [])


class CommandTransactionError(RuntimeError):
    """Fail-closed refusal before a protected physical command dispatch."""

    def __init__(self, message: str, *, category: str,
                 blockers: list[str] | None = None):
        super().__init__(message)
        self.category = category
        self.blockers = list(blockers or [category])


def _utc_iso(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _fsync_directory(path: Path) -> None:
    """Fsync a directory; failures propagate so callers fail closed."""
    if os.name != "posix":
        return
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        os.fsync(fd)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    encoded = (json.dumps(dict(payload), sort_keys=True, indent=2,
                          ensure_ascii=True) + "\n").encode("utf-8")
    temp = path.with_name(
        f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        write_all(fd, encoded)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        temp.chmod(0o600)
    except OSError:
        pass
    os.replace(temp, path)
    _fsync_directory(path.parent)


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        dict(payload), sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")).hexdigest()


def _state_checksum(payload: Mapping[str, Any]) -> str:
    checksum_payload = {key: value for key, value in payload.items()
                        if key != "state_checksum"}
    return _canonical_digest(checksum_payload)


def encode_i32(value: int) -> list[int]:
    if isinstance(value, bool) or not isinstance(value, int) or \
            not -2147483648 <= value <= 2147483647:
        raise ValueError("signed 32-bit integer required")
    raw = value & 0xFFFFFFFF
    return [(raw >> 16) & 0xFFFF, raw & 0xFFFF]


def decode_i32(words: list[int]) -> int:
    raw = (int(words[0]) << 16) | int(words[1])
    return raw - 0x100000000 if raw >= 0x80000000 else raw


def encode_schedule(values: Mapping[str, Any]) -> list[int]:
    return (encode_i32(int(values["gdes_w"])) +
            encode_i32(int(values["blo_w"])) +
            encode_i32(int(values["bup_w"])))
def decode_schedule(words: list[int]) -> dict[str, int]:
    if not isinstance(words, list) or len(words) != 6:
        raise ValueError("schedule requires six words")
    return {
        "gdes_w": decode_i32(words[0:2]),
        "blo_w": decode_i32(words[2:4]),
        "bup_w": decode_i32(words[4:6]),
    }


def bms_safety_blockers(protection: Mapping[str, Any] | None) -> list[str]:
    """Fail-closed BMS status blockers using documented alarm semantics.

    The firmware-identified 0x9016 word-0 bit 12 / combined U32 bit 28 is the
    low-temperature charging indication, not a blocker by itself.  Full
    charging eligibility still requires fresh identified BMS firmware, clear
    protection words, no unknown alarm bits, minimum temperature above the
    low-temperature charging boundary and adequate dynamic/configured current
    limits through :func:`evaluate_charging_eligibility` in preflight.
    """
    if not isinstance(protection, Mapping):
        return ["bms_status_missing"]
    blockers: list[str] = []
    p0 = protection.get("bms_protection_0_raw")
    p1 = protection.get("bms_protection_1_raw")
    if p0 is None or p1 is None:
        blockers.append("bms_protection_status_unknown")
    elif p0 or p1:
        blockers.append("bms_protection_active")
    alarms = protection.get("bms_alarms_raw")
    if alarms is None:
        blockers.append("bms_alarm_status_unknown")
    elif isinstance(alarms, bool) or not isinstance(alarms, int):
        blockers.append("bms_alarm_status_invalid")
    elif alarms:
        known_low_temperature_mask = 1 << 28
        if alarms < 0 or (alarms & ~known_low_temperature_mask):
            blockers.append("bms_alarm_bits_unresolved")
    return blockers


def supervised_charging_eligibility(
    snapshot: Mapping[str, Any],
    desired: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate charging eligibility from one fresh snapshot.

    Shared by supervised and permanent Fixed Passive execution: clear BMS
    protection words, alarm-bit classification that treats the documented
    low-temperature bit as an indication while preserving unknown alarm
    blockers, identified BMS firmware, available temperature above the
    low-temperature charging protection boundary, and fresh dynamic/configured
    current limits containing the proposed fixed-passive charge current.
    """
    protection = (snapshot.get("protection")
                  if isinstance(snapshot.get("protection"), Mapping) else {})
    battery = (snapshot.get("battery")
               if isinstance(snapshot.get("battery"), Mapping) else {})
    desired = desired if isinstance(desired, Mapping) else {}
    blo = desired.get("blo_w")
    bup = desired.get("bup_w")
    values = [value for value in (blo, bup)
              if isinstance(value, (int, float)) and
              not isinstance(value, bool)]
    proposed_charge_power_w = max([0.0, *[float(value) for value in values]]) \
        if values else None
    firmware = protection.get("bms_firmware")
    bms_version_raw = protection.get("bms_version_raw")
    if bms_version_raw is None and isinstance(firmware, Mapping):
        bms_version_raw = firmware.get("raw_version_code")
    return evaluate_charging_eligibility(
        protection_0_raw=protection.get("bms_protection_0_raw"),
        protection_1_raw=protection.get("bms_protection_1_raw"),
        alarm_raw=protection.get("bms_alarms_raw"),
        alarm_words=protection.get("bms_alarm_words"),
        bms_version_raw=bms_version_raw,
        battery_temperature_c=(
            battery.get("temperature_c")
            if battery.get("temperature_c") is not None
            else protection.get("battery_temperature_c")),
        cell_temperature_c=protection.get("bms_cell_temperature_c"),
        battery_voltage_v=(
            battery.get("voltage_v")
            if battery.get("voltage_v") is not None
            else protection.get("battery_voltage_v")),
        dynamic_charge_current_limit_a=protection.get(
            "battery_charge_current_limit_a"),
        configured_charge_current_limit_a=protection.get(
            "battery_configured_charge_current_limit_a"),
        proposed_charge_power_w=proposed_charge_power_w,
    )


def _owner_only_file(path: Path) -> Path:
    resolved = path.expanduser()
    try:
        info = resolved.lstat()
    except OSError as exc:
        raise AutonomousAuthorizationError(
            f"file is missing or unreadable: {resolved.name}",
            category="authorization_missing") from exc
    if not resolved.is_file():
        raise AutonomousAuthorizationError(
            f"not a regular file: {resolved.name}",
            category="authorization_invalid")
    if info.st_mode & 0o077:
        raise AutonomousAuthorizationError(
            f"file permissions are too open: {resolved.name}",
            category="authorization_invalid")
    return resolved


_REMOTE_POWER_BLOCK_REVIEWED_BOUNDS = {
    "active_export_limit_w": (0, 1000),
    "active_import_limit_w": (0, 1000),
    "reactive_power_setting": (-100, 100),
    "power_factor_setting": (-100, 100),
}
_REMOTE_POWER_BLOCK_OPTIONAL_BOUNDS = {
    "power_control_flags": (0, 7),
}
_REMOTE_POWER_BLOCK_MIN_PF_MAGNITUDE = 80
_PEAK_SHAVING_THRESHOLDS_REVIEWED_BOUNDS = {
    "threshold_1_w": (100, 65535),
    "threshold_2_w": (100, 65535),
}


def _signed_i16_value(word: int) -> int:
    return word - 0x10000 if word >= 0x8000 else word


def _normalize_peak_shaving_thresholds_scope(
        scope: Mapping[str, Any], *, label: str) -> dict[str, Any]:
    bounds = scope.get("bounds")
    if (scope.get("register_address") != 0x1130 or
            scope.get("width") != 4 or
            scope.get("function_code") != 16 or
            not isinstance(bounds, Mapping)):
        raise AutonomousAuthorizationError(
            f"{label} peak_shaving_thresholds scope must be exact 0x1130/4 "
            "FC16 with explicit bounds",
            category="authorization_scope_mismatch")
    required = set(_PEAK_SHAVING_THRESHOLDS_REVIEWED_BOUNDS)
    if set(bounds) != required:
        raise AutonomousAuthorizationError(
            f"{label} peak_shaving_thresholds scope bounds must define exactly "
            + ", ".join(sorted(required)),
            category="authorization_scope_mismatch")
    normalized_bounds: dict[str, list[int]] = {}
    for key, (review_low, review_high) in \
            _PEAK_SHAVING_THRESHOLDS_REVIEWED_BOUNDS.items():
        pair = bounds.get(key)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise AutonomousAuthorizationError(
                f"{label} peak_shaving_thresholds bound {key} must be "
                "[min,max]",
                category="authorization_scope_mismatch")
        low, high = pair
        if isinstance(low, bool) or isinstance(high, bool) or \
                not isinstance(low, int) or not isinstance(high, int):
            raise AutonomousAuthorizationError(
                f"{label} peak_shaving_thresholds bound {key} must be "
                "integers",
                category="authorization_scope_mismatch")
        if low < review_low or high > review_high or low > high:
            raise AutonomousAuthorizationError(
                f"{label} peak_shaving_thresholds bound {key} outside "
                "reviewed envelope",
                category="authorization_scope_mismatch")
        normalized_bounds[key] = [low, high]
    return {
        "kind": "peak_shaving_thresholds",
        "register_address": 0x1130,
        "width": 4,
        "function_code": 16,
        "bounds": normalized_bounds,
    }


def _normalize_remote_power_block_scope(
        scope: Mapping[str, Any], *, label: str) -> dict[str, Any]:
    bounds = scope.get("bounds")
    if (scope.get("register_address") != 0x1105 or
            scope.get("width") != 5 or
            scope.get("function_code") != 16 or
            not isinstance(bounds, Mapping)):
        raise AutonomousAuthorizationError(
            f"{label} remote_power_block scope must be exact 0x1105/5 FC16 "
            "with explicit bounds",
            category="authorization_scope_mismatch")
    required = set(_REMOTE_POWER_BLOCK_REVIEWED_BOUNDS)
    allowed = required | set(_REMOTE_POWER_BLOCK_OPTIONAL_BOUNDS)
    if not required <= set(bounds) or not set(bounds) <= allowed:
        raise AutonomousAuthorizationError(
            f"{label} remote_power_block scope bounds must define exactly "
            + ", ".join(sorted(required)),
            category="authorization_scope_mismatch")
    normalized_bounds: dict[str, list[int]] = {}
    for key, (review_low, review_high) in {
            **_REMOTE_POWER_BLOCK_REVIEWED_BOUNDS,
            **_REMOTE_POWER_BLOCK_OPTIONAL_BOUNDS}.items():
        if key not in bounds:
            continue
        pair = bounds.get(key)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise AutonomousAuthorizationError(
                f"{label} remote_power_block bound {key} must be [min,max]",
                category="authorization_scope_mismatch")
        low, high = pair
        if isinstance(low, bool) or isinstance(high, bool) or \
                not isinstance(low, int) or not isinstance(high, int):
            raise AutonomousAuthorizationError(
                f"{label} remote_power_block bound {key} must be integers",
                category="authorization_scope_mismatch")
        if low < review_low or high > review_high or low > high:
            raise AutonomousAuthorizationError(
                f"{label} remote_power_block bound {key} outside reviewed "
                "envelope",
                category="authorization_scope_mismatch")
        normalized_bounds[key] = [low, high]
    return {
        "kind": "remote_power_block",
        "register_address": 0x1105,
        "width": 5,
        "function_code": 16,
        "bounds": normalized_bounds,
    }


def load_autonomous_authorization(config: EmsControllerConfig, *,
                                  now: datetime | None = None
                                  ) -> dict[str, Any]:
    """Load and validate the dedicated owner-only autonomous authorization."""
    execution = config.execution
    if not execution.enabled:
        raise AutonomousAuthorizationError(
            "autonomous execution is disabled by configuration",
            category="execution_disabled")
    path = config.resolved_authorization_file
    if not path:
        raise AutonomousAuthorizationError(
            "autonomous authorization_file is not configured",
            category="authorization_missing")
    try:
        file_path = _owner_only_file(Path(path))
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except AutonomousAuthorizationError:
        raise
    except (OSError, ValueError) as exc:
        raise AutonomousAuthorizationError(
            f"cannot read autonomous authorization: {exc}",
            category="authorization_invalid") from exc
    if not isinstance(data, Mapping):
        raise AutonomousAuthorizationError(
            "autonomous authorization must be a JSON object",
            category="authorization_invalid")
    allowed = {
        "schema", "device_id", "firmware", "protocol_version",
        "gateway_channel", "slave_id", "profile", "issued_at", "expires_at",
        "scopes", "restoration_allowed_modes", "limits",
        "commissioning_gate", "max_commands",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise AutonomousAuthorizationError(
            "unsupported authorization field(s): " + ", ".join(unknown),
            category="authorization_invalid")
    if data.get("schema") != AUTONOMOUS_AUTHORIZATION_SCHEMA:
        raise AutonomousAuthorizationError(
            "unsupported autonomous authorization schema",
            category="authorization_invalid")
    device_identity = controller_device_identity(config.device_id)
    expected_identity = {
        "device_id": config.device_id,
        "firmware": device_identity["firmware"],
        "protocol_version": device_identity["protocol_version"],
        "gateway_channel": config.gateway.channel,
        "slave_id": config.gateway.slave_id,
    }
    for key, expected in expected_identity.items():
        if data.get(key) != expected:
            raise AutonomousAuthorizationError(
                f"autonomous authorization {key} does not match device "
                "identity/binding",
                category="authorization_identity_mismatch")
    if data.get("profile") != "fixed_passive":
        raise AutonomousAuthorizationError(
            "autonomous authorization profile must be fixed_passive",
            category="authorization_invalid")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    issued = _parse_iso(data.get("issued_at"))
    if issued is None:
        raise AutonomousAuthorizationError(
            "autonomous authorization issued_at is required",
            category="authorization_invalid")
    expires = _parse_iso(data.get("expires_at"))
    if expires is None:
        raise AutonomousAuthorizationError(
            "autonomous authorization expires_at is required",
            category="authorization_invalid")
    if current < issued or current >= expires:
        raise AutonomousAuthorizationError(
            "autonomous authorization is not currently valid",
            category="authorization_expired")
    modes = data.get("restoration_allowed_modes")
    if not isinstance(modes, list) or not modes or any(
            isinstance(mode, bool) or mode not in (0, 3) for mode in modes):
        raise AutonomousAuthorizationError(
            "restoration_allowed_modes must be a non-empty subset of [0, 3]",
            category="authorization_invalid")
    scopes = data.get("scopes")
    if not isinstance(scopes, list) or len(scopes) not in (2, 3, 4, 5):
        raise AutonomousAuthorizationError(
            "autonomous authorization must define two to five scopes "
            "(operating_mode, passive_schedule, optional feed_in_limit, "
            "optional remote_power_block, optional peak_shaving_thresholds)",
            category="authorization_invalid")
    normalized_scopes: list[dict[str, Any]] = []
    seen_scope_kinds: set[str] = set()
    for scope in scopes:
        if not isinstance(scope, Mapping):
            raise AutonomousAuthorizationError(
                "authorization scope must be an object",
                category="authorization_invalid")
        kind = scope.get("kind")
        if isinstance(kind, str):
            if kind in seen_scope_kinds:
                raise AutonomousAuthorizationError(
                    f"duplicate authorization scope kind: {kind!r}",
                    category="authorization_scope_mismatch")
            seen_scope_kinds.add(kind)
        if kind == "operating_mode":
            values = scope.get("allowed_values")
            if (scope.get("register_address") != 0x1110 or
                    scope.get("width") != 1 or
                    scope.get("function_code") != 16 or
                    not isinstance(values, (list, tuple)) or
                    any(isinstance(value, bool) or not isinstance(value, int)
                        for value in values) or
                    sorted(values) not in ([0, 3], [0, 3, 4])):
                raise AutonomousAuthorizationError(
                    "operating_mode scope must be exact 0x1110/1 FC16 "
                    "{0,3} or {0,3,4}",
                    category="authorization_scope_mismatch")
            normalized_scopes.append({
                "kind": "operating_mode", "register_address": 0x1110,
                "width": 1, "function_code": 16,
                "allowed_values": sorted(values),
            })
        elif kind == "passive_schedule":
            bounds = scope.get("bounds")
            if (scope.get("register_address") != 0x1187 or
                    scope.get("width") != 6 or
                    scope.get("function_code") != 16 or
                    scope.get("require_blo_le_bup", True) is not True or
                    not isinstance(bounds, Mapping)):
                raise AutonomousAuthorizationError(
                    "passive_schedule scope must be exact 0x1187/6 FC16 with "
                    "explicit bounds and Blo<=Bup",
                    category="authorization_scope_mismatch")
            allowed_bounds = {
                "gdes_w": (-500, 400), "blo_w": (-200, 400),
                "bup_w": (0, 400),
            }
            normalized_bounds: dict[str, list[int]] = {}
            for key, (review_low, review_high) in allowed_bounds.items():
                pair = bounds.get(key)
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise AutonomousAuthorizationError(
                        f"schedule bound {key} must be [min,max]",
                        category="authorization_scope_mismatch")
                low, high = pair
                if isinstance(low, bool) or isinstance(high, bool) or \
                        not isinstance(low, int) or not isinstance(high, int):
                    raise AutonomousAuthorizationError(
                        f"schedule bound {key} must be integers",
                        category="authorization_scope_mismatch")
                if low < review_low or high > review_high or low > high:
                    raise AutonomousAuthorizationError(
                        f"schedule bound {key} outside reviewed Fixed Passive "
                        "envelope",
                        category="authorization_scope_mismatch")
                normalized_bounds[key] = [low, high]
            normalized_scopes.append({
                "kind": "passive_schedule", "register_address": 0x1187,
                "width": 6, "function_code": 16,
                "bounds": normalized_bounds, "require_blo_le_bup": True,
            })
        elif kind == "feed_in_limit":
            bounds = scope.get("bounds")
            if (scope.get("register_address") != 0x1023 or
                    scope.get("width") != 2 or
                    scope.get("function_code") != 16 or
                    not isinstance(bounds, Mapping)):
                raise AutonomousAuthorizationError(
                    "feed_in_limit scope must be exact 0x1023/2 FC16 with "
                    "explicit bounds",
                    category="authorization_scope_mismatch")
            allowed_bounds = {
                "feed_in_limitation_mode": (0, 1),
                "feed_in_power_limit_w": (0, 500),
            }
            if set(bounds) != set(allowed_bounds):
                raise AutonomousAuthorizationError(
                    "feed_in_limit scope bounds must define exactly "
                    "feed_in_limitation_mode and feed_in_power_limit_w",
                    category="authorization_scope_mismatch")
            normalized_bounds = {}
            for key, (review_low, review_high) in allowed_bounds.items():
                pair = bounds.get(key)
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise AutonomousAuthorizationError(
                        f"feed_in_limit bound {key} must be [min,max]",
                        category="authorization_scope_mismatch")
                low, high = pair
                if isinstance(low, bool) or isinstance(high, bool) or \
                        not isinstance(low, int) or not isinstance(high, int):
                    raise AutonomousAuthorizationError(
                        f"feed_in_limit bound {key} must be integers",
                        category="authorization_scope_mismatch")
                if low < review_low or high > review_high or low > high:
                    raise AutonomousAuthorizationError(
                        f"feed_in_limit bound {key} outside reviewed envelope",
                        category="authorization_scope_mismatch")
                if key == "feed_in_power_limit_w" and (
                        low % 100 != 0 or high % 100 != 0):
                    raise AutonomousAuthorizationError(
                        "feed_in_limit power bounds must be multiples of 100 W",
                        category="authorization_scope_mismatch")
                normalized_bounds[key] = [low, high]
            normalized_scopes.append({
                "kind": "feed_in_limit", "register_address": 0x1023,
                "width": 2, "function_code": 16,
                "bounds": normalized_bounds,
            })
        elif kind == "remote_power_block":
            normalized_scopes.append(
                _normalize_remote_power_block_scope(scope, label="autonomous"))
        elif kind == "peak_shaving_thresholds":
            normalized_scopes.append(
                _normalize_peak_shaving_thresholds_scope(
                    scope, label="autonomous"))
        else:
            raise AutonomousAuthorizationError(
                f"unsupported autonomous command scope: {kind!r}",
                category="authorization_scope_mismatch")
    if not {"operating_mode", "passive_schedule"} <= seen_scope_kinds:
        raise AutonomousAuthorizationError(
            "autonomous authorization must include operating_mode and "
            "passive_schedule scopes",
            category="authorization_invalid")
    limits = data.get("limits")
    if not isinstance(limits, Mapping):
        raise AutonomousAuthorizationError(
            "autonomous authorization limits are required",
            category="authorization_invalid")
    allowed_limits = {
        "soc_min_pct", "soc_max_pct", "battery_temp_min_c",
        "battery_temp_max_c", "max_charge_power_w",
        "max_discharge_power_w",
    }
    if set(limits) != allowed_limits:
        raise AutonomousAuthorizationError(
            "autonomous authorization limits must define exactly "
            + ", ".join(sorted(allowed_limits)),
            category="authorization_invalid")
    normalized_limits: dict[str, float] = {}
    for key in allowed_limits:
        value = limits.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AutonomousAuthorizationError(
                f"authorization limit {key} must be numeric",
                category="authorization_invalid")
        normalized_limits[key] = float(value)
    if not (0 <= normalized_limits["soc_min_pct"] <
            normalized_limits["soc_max_pct"] <= 100):
        raise AutonomousAuthorizationError(
            "authorization SOC limits must satisfy 0 <= min < max <= 100",
            category="authorization_invalid")
    if normalized_limits["battery_temp_min_c"] >= \
            normalized_limits["battery_temp_max_c"]:
        raise AutonomousAuthorizationError(
            "authorization battery temperature limits must have min < max",
            category="authorization_invalid")
    if normalized_limits["max_charge_power_w"] <= 0 or \
            normalized_limits["max_discharge_power_w"] <= 0:
        raise AutonomousAuthorizationError(
            "authorization battery power limits must be positive",
            category="authorization_invalid")
    gate = data.get("commissioning_gate")
    if not isinstance(gate, Mapping):
        raise AutonomousAuthorizationError(
            "autonomous authorization commissioning_gate is required",
            category="commissioning_requirements_unresolved",
            blockers=list(REQUIRED_COMMISSIONING_GATES))
    gate_blockers = [name for name in REQUIRED_COMMISSIONING_GATES
                     if gate.get(name) is not True]
    if gate_blockers:
        raise AutonomousAuthorizationError(
            "outstanding autonomous commissioning requirements are unresolved: "
            + ", ".join(gate_blockers),
            category="commissioning_requirements_unresolved",
            blockers=gate_blockers)
    max_commands = data.get("max_commands", 32)
    if isinstance(max_commands, bool) or not isinstance(max_commands, int) or \
            not 1 <= max_commands <= 256:
        raise AutonomousAuthorizationError(
            "max_commands must be an integer 1..256",
            category="authorization_invalid")
    return {
        "mode": EXECUTION_MODE_PERMANENT,
        "authorization_sha256": _canonical_digest(dict(data)),
        "issued_at": issued.isoformat(),
        "expires_at": expires.isoformat(),
        "scopes": normalized_scopes,
        "restoration_allowed_modes": sorted(int(mode) for mode in modes),
        "limits": normalized_limits,
        "max_commands": max_commands,
        "commissioning_gate": {key: True for key in
                               REQUIRED_COMMISSIONING_GATES},
    }


def load_supervised_commissioning_authorization(
        config: EmsControllerConfig, *, now: datetime | None = None
) -> dict[str, Any]:
    """Load the separate explicit operator-supervised commissioning grant.

    This schema is intentionally distinct from permanent unattended
    authorization: its gates cover operator presence, a single bounded
    activation attempt, continuous battery/protection monitoring and manual
    Stop & Restore.  Runtime battery/BMS preflight blockers are still enforced
    by the execution path and can never be waived by this authorization.
    """
    execution = config.execution
    if not execution.enabled:
        raise AutonomousAuthorizationError(
            "execution is disabled by configuration",
            category="execution_disabled")
    if execution.mode != EXECUTION_MODE_SUPERVISED:
        raise AutonomousAuthorizationError(
            "supervised commissioning authorization requires execution.mode="
            "'supervised_commissioning'",
            category="authorization_invalid")
    path = config.resolved_authorization_file
    if not path:
        raise AutonomousAuthorizationError(
            "supervised authorization_file is not configured",
            category="authorization_missing")
    try:
        file_path = _owner_only_file(Path(path))
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except AutonomousAuthorizationError:
        raise
    except (OSError, ValueError) as exc:
        raise AutonomousAuthorizationError(
            f"cannot read supervised authorization: {exc}",
            category="authorization_invalid") from exc
    if not isinstance(data, Mapping):
        raise AutonomousAuthorizationError(
            "supervised authorization must be a JSON object",
            category="authorization_invalid")
    allowed = {
        "schema", "authorization_id", "operator_id", "device_id", "firmware",
        "protocol_version", "gateway_channel", "slave_id", "profile",
        "issued_at", "expires_at", "scopes", "restoration_allowed_modes",
        "limits", "supervised_commissioning_gate", "max_commands",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise AutonomousAuthorizationError(
            "unsupported supervised authorization field(s): "
            + ", ".join(unknown), category="authorization_invalid")
    if data.get("schema") != SUPERVISED_COMMISSIONING_AUTHORIZATION_SCHEMA:
        raise AutonomousAuthorizationError(
            "unsupported supervised commissioning authorization schema",
            category="authorization_invalid")
    authorization_id = data.get("authorization_id")
    operator_id = data.get("operator_id")
    if not isinstance(authorization_id, str) or not authorization_id.strip():
        raise AutonomousAuthorizationError(
            "supervised authorization_id is required",
            category="authorization_invalid")
    if not isinstance(operator_id, str) or not operator_id.strip():
        raise AutonomousAuthorizationError(
            "supervised operator_id is required",
            category="authorization_invalid")
    device_identity = controller_device_identity(config.device_id)
    expected_identity = {
        "device_id": config.device_id,
        "firmware": device_identity["firmware"],
        "protocol_version": device_identity["protocol_version"],
        "gateway_channel": config.gateway.channel,
        "slave_id": config.gateway.slave_id,
    }
    for key, expected in expected_identity.items():
        if data.get(key) != expected:
            raise AutonomousAuthorizationError(
                f"supervised authorization {key} does not match device "
                "identity/binding",
                category="authorization_identity_mismatch")
    if data.get("profile") != "fixed_passive":
        raise AutonomousAuthorizationError(
            "supervised authorization profile must be fixed_passive",
            category="authorization_invalid")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    issued = _parse_iso(data.get("issued_at"))
    expires = _parse_iso(data.get("expires_at"))
    if issued is None or expires is None:
        raise AutonomousAuthorizationError(
            "supervised authorization issued_at/expires_at are required",
            category="authorization_invalid")
    if expires <= issued:
        raise AutonomousAuthorizationError(
            "supervised authorization expires_at must be after issued_at",
            category="authorization_invalid")
    if current < issued or current >= expires:
        raise AutonomousAuthorizationError(
            "supervised authorization is not currently valid",
            category="authorization_expired")
    modes = data.get("restoration_allowed_modes")
    if not isinstance(modes, list) or not modes or any(
            isinstance(mode, bool) or mode not in (0, 3) for mode in modes):
        raise AutonomousAuthorizationError(
            "restoration_allowed_modes must be a non-empty subset of [0, 3]",
            category="authorization_invalid")
    scopes = data.get("scopes")
    if not isinstance(scopes, list) or len(scopes) not in (2, 3, 4, 5):
        raise AutonomousAuthorizationError(
            "supervised authorization must define two to five scopes "
            "(operating_mode, passive_schedule, optional feed_in_limit, "
            "optional remote_power_block, optional peak_shaving_thresholds)",
            category="authorization_invalid")
    normalized_scopes: list[dict[str, Any]] = []
    seen_scope_kinds: set[str] = set()
    for scope in scopes:
        if not isinstance(scope, Mapping):
            raise AutonomousAuthorizationError(
                "supervised authorization scope must be an object",
                category="authorization_invalid")
        kind = scope.get("kind")
        if isinstance(kind, str):
            if kind in seen_scope_kinds:
                raise AutonomousAuthorizationError(
                    f"duplicate supervised authorization scope kind: {kind!r}",
                    category="authorization_scope_mismatch")
            seen_scope_kinds.add(kind)
        if kind == "operating_mode":
            values = scope.get("allowed_values")
            if (scope.get("register_address") != 0x1110 or
                    scope.get("width") != 1 or
                    scope.get("function_code") != 16 or
                    not isinstance(values, (list, tuple)) or
                    any(isinstance(value, bool) or not isinstance(value, int)
                        for value in values) or
                    sorted(values) not in ([0, 3], [0, 3, 4])):
                raise AutonomousAuthorizationError(
                    "operating_mode scope must be exact 0x1110/1 FC16 "
                    "{0,3} or {0,3,4}",
                    category="authorization_scope_mismatch")
            normalized_scopes.append({
                "kind": "operating_mode", "register_address": 0x1110,
                "width": 1, "function_code": 16,
                "allowed_values": sorted(values),
            })
        elif kind == "passive_schedule":
            bounds = scope.get("bounds")
            if (scope.get("register_address") != 0x1187 or
                    scope.get("width") != 6 or
                    scope.get("function_code") != 16 or
                    scope.get("require_blo_le_bup", True) is not True or
                    not isinstance(bounds, Mapping)):
                raise AutonomousAuthorizationError(
                    "passive_schedule scope must be exact 0x1187/6 FC16 with "
                    "explicit bounds and Blo<=Bup",
                    category="authorization_scope_mismatch")
            allowed_bounds = {
                "gdes_w": (-500, 400), "blo_w": (-200, 400),
                "bup_w": (0, 400)}
            normalized_bounds: dict[str, list[int]] = {}
            for key, (review_low, review_high) in allowed_bounds.items():
                pair = bounds.get(key)
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise AutonomousAuthorizationError(
                        f"schedule bound {key} must be [min,max]",
                        category="authorization_scope_mismatch")
                low, high = pair
                if isinstance(low, bool) or isinstance(high, bool) or \
                        not isinstance(low, int) or not isinstance(high, int):
                    raise AutonomousAuthorizationError(
                        f"schedule bound {key} must be integers",
                        category="authorization_scope_mismatch")
                if low < review_low or high > review_high or low > high:
                    raise AutonomousAuthorizationError(
                        f"schedule bound {key} outside reviewed Fixed Passive "
                        "envelope", category="authorization_scope_mismatch")
                normalized_bounds[key] = [low, high]
            normalized_scopes.append({
                "kind": "passive_schedule", "register_address": 0x1187,
                "width": 6, "function_code": 16,
                "bounds": normalized_bounds, "require_blo_le_bup": True})
        elif kind == "feed_in_limit":
            bounds = scope.get("bounds")
            if (scope.get("register_address") != 0x1023 or
                    scope.get("width") != 2 or
                    scope.get("function_code") != 16 or
                    not isinstance(bounds, Mapping)):
                raise AutonomousAuthorizationError(
                    "feed_in_limit scope must be exact 0x1023/2 FC16 with "
                    "explicit bounds",
                    category="authorization_scope_mismatch")
            allowed_bounds = {
                "feed_in_limitation_mode": (0, 1),
                "feed_in_power_limit_w": (0, 500),
            }
            if set(bounds) != set(allowed_bounds):
                raise AutonomousAuthorizationError(
                    "feed_in_limit scope bounds must define exactly "
                    "feed_in_limitation_mode and feed_in_power_limit_w",
                    category="authorization_scope_mismatch")
            normalized_bounds = {}
            for key, (review_low, review_high) in allowed_bounds.items():
                pair = bounds.get(key)
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise AutonomousAuthorizationError(
                        f"feed_in_limit bound {key} must be [min,max]",
                        category="authorization_scope_mismatch")
                low, high = pair
                if isinstance(low, bool) or isinstance(high, bool) or \
                        not isinstance(low, int) or not isinstance(high, int):
                    raise AutonomousAuthorizationError(
                        f"feed_in_limit bound {key} must be integers",
                        category="authorization_scope_mismatch")
                if low < review_low or high > review_high or low > high:
                    raise AutonomousAuthorizationError(
                        f"feed_in_limit bound {key} outside reviewed envelope",
                        category="authorization_scope_mismatch")
                if key == "feed_in_power_limit_w" and (
                        low % 100 != 0 or high % 100 != 0):
                    raise AutonomousAuthorizationError(
                        "feed_in_limit power bounds must be multiples of 100 W",
                        category="authorization_scope_mismatch")
                normalized_bounds[key] = [low, high]
            normalized_scopes.append({
                "kind": "feed_in_limit", "register_address": 0x1023,
                "width": 2, "function_code": 16,
                "bounds": normalized_bounds,
            })
        elif kind == "remote_power_block":
            normalized_scopes.append(
                _normalize_remote_power_block_scope(scope, label="supervised"))
        elif kind == "peak_shaving_thresholds":
            normalized_scopes.append(
                _normalize_peak_shaving_thresholds_scope(
                    scope, label="supervised"))
        else:
            raise AutonomousAuthorizationError(
                f"unsupported supervised command scope: {kind!r}",
                category="authorization_scope_mismatch")
    if not {"operating_mode", "passive_schedule"} <= seen_scope_kinds:
        raise AutonomousAuthorizationError(
            "supervised authorization must include operating_mode and "
            "passive_schedule scopes",
            category="authorization_invalid")
    limits = data.get("limits")
    if not isinstance(limits, Mapping):
        raise AutonomousAuthorizationError(
            "supervised authorization limits are required",
            category="authorization_invalid")
    allowed_limits = {
        "soc_min_pct", "soc_max_pct", "battery_temp_min_c",
        "battery_temp_max_c", "max_charge_power_w", "max_discharge_power_w"}
    if set(limits) != allowed_limits:
        raise AutonomousAuthorizationError(
            "supervised authorization limits must define exactly "
            + ", ".join(sorted(allowed_limits)),
            category="authorization_invalid")
    normalized_limits: dict[str, float] = {}
    for key in allowed_limits:
        value = limits.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AutonomousAuthorizationError(
                f"authorization limit {key} must be numeric",
                category="authorization_invalid")
        normalized_limits[key] = float(value)
    if not (0 <= normalized_limits["soc_min_pct"] <
            normalized_limits["soc_max_pct"] <= 100):
        raise AutonomousAuthorizationError(
            "authorization SOC limits must satisfy 0 <= min < max <= 100",
            category="authorization_invalid")
    if normalized_limits["battery_temp_min_c"] >= \
            normalized_limits["battery_temp_max_c"]:
        raise AutonomousAuthorizationError(
            "authorization battery temperature limits must have min < max",
            category="authorization_invalid")
    if normalized_limits["max_charge_power_w"] <= 0 or \
            normalized_limits["max_discharge_power_w"] <= 0:
        raise AutonomousAuthorizationError(
            "authorization battery power limits must be positive",
            category="authorization_invalid")
    gate = data.get("supervised_commissioning_gate")
    if not isinstance(gate, Mapping):
        raise AutonomousAuthorizationError(
            "supervised_commissioning_gate is required",
            category="supervised_commissioning_requirements_unresolved",
            blockers=list(SUPERVISED_COMMISSIONING_GATES))
    unknown_gate = sorted(set(gate) - set(SUPERVISED_COMMISSIONING_GATES))
    if unknown_gate:
        raise AutonomousAuthorizationError(
            "unsupported supervised commissioning gate field(s): "
            + ", ".join(unknown_gate), category="authorization_invalid")
    gate_blockers = [name for name in SUPERVISED_COMMISSIONING_GATES
                     if gate.get(name) is not True]
    if gate_blockers:
        raise AutonomousAuthorizationError(
            "outstanding supervised commissioning requirements are unresolved: "
            + ", ".join(gate_blockers),
            category="supervised_commissioning_requirements_unresolved",
            blockers=gate_blockers)
    max_commands = data.get("max_commands", 4)
    if isinstance(max_commands, bool) or not isinstance(max_commands, int) or \
            not 1 <= max_commands <= 32:
        raise AutonomousAuthorizationError(
            "max_commands must be an integer 1..32 for supervised "
            "commissioning", category="authorization_invalid")
    return {
        "mode": EXECUTION_MODE_SUPERVISED,
        "authorization_id": authorization_id.strip(),
        "operator_id": operator_id.strip(),
        "authorization_sha256": _canonical_digest(dict(data)),
        "issued_at": issued.isoformat(),
        "expires_at": expires.isoformat(),
        "scopes": normalized_scopes,
        "restoration_allowed_modes": sorted(int(mode) for mode in modes),
        "limits": normalized_limits,
        "max_commands": max_commands,
        "commissioning_gate": {key: True for key in
                               SUPERVISED_COMMISSIONING_GATES},
        "single_activation_attempt": True,
        "unattended_reactivation_allowed": False,
    }


def load_execution_authorization(config: EmsControllerConfig, *,
                                 now: datetime | None = None
                                 ) -> dict[str, Any]:
    if config.execution.mode == EXECUTION_MODE_SUPERVISED:
        return load_supervised_commissioning_authorization(config, now=now)
    return load_autonomous_authorization(config, now=now)


def _scope_words_valid(scope: Mapping[str, Any], words: list[int]) -> bool:
    if not isinstance(words, list) or len(words) != scope.get("width") or any(
            isinstance(word, bool) or not isinstance(word, int) or
            not 0 <= word <= 0xFFFF for word in words):
        return False
    if scope["kind"] == "operating_mode":
        return len(words) == 1 and words[0] in scope.get("allowed_values", [])
    if scope["kind"] == "passive_schedule":
        if len(words) != 6:
            return False
        values = decode_schedule(words)
        bounds = scope.get("bounds") or {}
        for key, (low, high) in bounds.items():
            if not low <= values[key] <= high:
                return False
        return values["blo_w"] <= values["bup_w"]
    if scope["kind"] == "feed_in_limit":
        if scope.get("width") != 2 or len(words) != 2:
            return False
        mode_raw, power_raw = words
        bounds = scope.get("bounds") or {}
        mode_bounds = bounds.get("feed_in_limitation_mode")
        power_bounds = bounds.get("feed_in_power_limit_w")
        if (not isinstance(mode_bounds, (list, tuple)) or
                len(mode_bounds) != 2 or
                not isinstance(power_bounds, (list, tuple)) or
                len(power_bounds) != 2):
            return False
        mode_low, mode_high = mode_bounds
        power_low, power_high = power_bounds
        if any(isinstance(value, bool) or not isinstance(value, int)
               for value in (mode_low, mode_high, power_low, power_high)):
            return False
        if mode_raw not in (0, 1):
            return False
        power_w = power_raw * 100
        if power_w % 100 != 0 or not 0 <= power_w <= 500:
            return False
        return (mode_low <= mode_raw <= mode_high and
                power_low <= power_w <= power_high)
    if scope["kind"] == "remote_power_block":
        if scope.get("width") != 5 or len(words) != 5:
            return False
        flags, export_raw, import_raw, q_word, pf_word = words
        q_value = _signed_i16_value(q_word)
        pf_value = _signed_i16_value(pf_word)
        bounds = scope.get("bounds") or {}
        required = set(_REMOTE_POWER_BLOCK_REVIEWED_BOUNDS)
        allowed = required | set(_REMOTE_POWER_BLOCK_OPTIONAL_BOUNDS)
        if not isinstance(bounds, Mapping) or not required <= set(bounds) \
                or not set(bounds) <= allowed:
            return False
        parsed_bounds: dict[str, tuple[int, int]] = {}
        for key, pair in bounds.items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return False
            low, high = pair
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                return False
            parsed_bounds[key] = (low, high)
        if not (0 <= export_raw <= 1000 and
                parsed_bounds["active_export_limit_w"][0] <= export_raw <=
                parsed_bounds["active_export_limit_w"][1]):
            return False
        if not (0 <= import_raw <= 1000 and
                parsed_bounds["active_import_limit_w"][0] <= import_raw <=
                parsed_bounds["active_import_limit_w"][1]):
            return False
        if not (-100 <= q_value <= 100 and
                parsed_bounds["reactive_power_setting"][0] <= q_value <=
                parsed_bounds["reactive_power_setting"][1]):
            return False
        if not (-100 <= pf_value <= 100 and
                parsed_bounds["power_factor_setting"][0] <= pf_value <=
                parsed_bounds["power_factor_setting"][1]):
            return False
        if "power_control_flags" in parsed_bounds and not (
                parsed_bounds["power_control_flags"][0] <= flags <=
                parsed_bounds["power_control_flags"][1]):
            return False
        if flags & ~0x0007:
            return False
        pf_mode = bool(flags & 0x0004)
        reactive_enabled = bool(flags & 0x0002)
        q_mode = reactive_enabled and not pf_mode
        if pf_mode and not reactive_enabled:
            return False
        if pf_mode:
            if q_value != 0:
                return False
        elif q_mode:
            if pf_value != 100:
                return False
        else:
            if q_value != 0 or pf_value != 100:
                return False
        if abs(pf_value) < _REMOTE_POWER_BLOCK_MIN_PF_MAGNITUDE:
            return False
        return True
    if scope["kind"] == "peak_shaving_thresholds":
        if scope.get("width") != 4 or len(words) != 4:
            return False
        threshold_1 = (words[0] << 16) | words[1]
        threshold_2 = (words[2] << 16) | words[3]
        bounds = scope.get("bounds")
        required = set(_PEAK_SHAVING_THRESHOLDS_REVIEWED_BOUNDS)
        if not isinstance(bounds, Mapping) or set(bounds) != required:
            return False
        parsed_bounds: dict[str, tuple[int, int]] = {}
        for key, pair in bounds.items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return False
            low, high = pair
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                return False
            parsed_bounds[key] = (low, high)
        for key, value in (("threshold_1_w", threshold_1),
                           ("threshold_2_w", threshold_2)):
            if not 100 <= value <= 65535:
                return False
            low, high = parsed_bounds[key]
            if not low <= value <= high:
                return False
        return True
    return False


class AutonomousGatewayWriteClient:
    """Narrow exact-scope HTTP writer for the local ARI gateway.

    Only the mode 3 FC16, six-word Passive schedule FC16, optional two-word
    feed-in limit FC16, optional five-word remote power block FC16, and
    optional four-word Peak Shaving threshold FC16 command rules can be
    represented.  One request is attempted per call; there is no retry and no
    generic endpoint or serial access.
    """

    def __init__(self, config: EmsControllerConfig, authorization: Mapping[str, Any],
                 *, token_file: str | None = None, network_timeout_s: float = 4.0):
        self.config = config
        self.device_identity = controller_device_identity(config.device_id)
        self._scope_lock = threading.RLock()
        self._authorization_sha256: str | None = None
        self.authorization_refresh_count = 0
        self.scopes: dict[str, dict[str, Any]] = {}
        self.refresh_authorization(authorization)
        self.address = config.gateway.address
        self.port = int(config.gateway.port)
        self.channel = config.gateway.channel
        self.slave_id = int(config.gateway.slave_id)
        self.use_tls = bool(config.gateway.use_tls)
        self.ca_file = config.gateway.ca_file
        self.network_timeout_s = max(
            4.0, float(config.gateway.network_timeout_s))
        if self.use_tls is False and self.address not in (
                "127.0.0.1", "::1", "localhost"):
            raise AutonomousAuthorizationError(
                "plaintext autonomous gateway endpoint must be loopback",
                category="authorization_invalid")
        token_path = token_file or config.resolved_write_token_file
        if not token_path:
            raise AutonomousAuthorizationError(
                "autonomous write credential file is not configured",
                category="authorization_missing")
        try:
            load_owner_only_token(token_path)
            self._token = load_owner_only_token(token_path)
        except Exception as exc:
            raise AutonomousAuthorizationError(
                f"autonomous write credential invalid: {exc}",
                category="authorization_invalid") from exc
        self._ssl_context = None
        if self.use_tls:
            try:
                self._ssl_context = ssl.create_default_context(
                    cafile=self.ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise AutonomousAuthorizationError(
                    f"autonomous write TLS configuration invalid: {exc}",
                    category="authorization_invalid") from exc
        try:
            self._ownership_client = CommandOwnershipClient(
                address=self.address, port=self.port,
                device_id=self.config.device_id,
                firmware=self.device_identity["firmware"],
                protocol_version=self.device_identity["protocol_version"],
                gateway_channel=self.channel,
                slave_id=self.slave_id, token=self._token,
                use_tls=self.use_tls, ca_file=self.ca_file,
                network_timeout_s=self.network_timeout_s)
        except CommandOwnershipClientError as exc:
            raise AutonomousAuthorizationError(
                f"autonomous command ownership client invalid: {exc}",
                category="authorization_invalid") from exc
        self._ownership: dict[str, Any] | None = None

    @staticmethod
    def _authorization_digest(authorization: Mapping[str, Any]) -> str:
        digest = authorization.get("authorization_sha256")
        if isinstance(digest, str) and digest:
            return digest
        scopes = authorization.get("scopes") or []
        return hashlib.sha256(json.dumps(
            scopes, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def refresh_authorization(self, authorization: Mapping[str, Any]) -> bool:
        """Refresh exact command scopes only when the grant digest changes."""
        digest = self._authorization_digest(authorization)
        with self._scope_lock:
            if digest == self._authorization_sha256:
                return False
            self.scopes = {
                scope["kind"]: scope for scope in authorization["scopes"]}
            self._authorization_sha256 = digest
            self.authorization_refresh_count += 1
            return True

    def _scope_for_command(self, register_address: int, words: list[int]
                           ) -> dict[str, Any] | None:
        with self._scope_lock:
            if register_address == 0x1110 and len(words) == 1:
                return self.scopes.get("operating_mode")
            if register_address == 0x1187 and len(words) == 6:
                return self.scopes.get("passive_schedule")
            if register_address == 0x1023 and len(words) == 2:
                return self.scopes.get("feed_in_limit")
            if register_address == 0x1105 and len(words) == 5:
                return self.scopes.get("remote_power_block")
            if register_address == 0x1130 and len(words) == 4:
                return self.scopes.get("peak_shaving_thresholds")
        return None

    def acquire_command_ownership(self, owner_id: str, *, ttl_s: float,
                                  reason: str | None = None) -> dict[str, Any]:
        try:
            envelope = self._ownership_client.acquire(
                mode=AUTONOMOUS_OWNERSHIP_MODE, owner_id=owner_id,
                ttl_s=ttl_s, reason=reason)
        except CommandOwnershipClientError as exc:
            raise
        lease = dict(envelope["ownership"])
        self._ownership = {
            key: lease.get(key) for key in (
                "lease_id", "channel", "slave_id", "device_id", "firmware",
                "protocol_version", "mode", "owner_id", "ttl_s",
                "acquired_at", "renewed_at", "remaining_s")
        }
        return envelope

    def renew_command_ownership(self, owner_id: str, *, ttl_s: float,
                                reason: str | None = None) -> dict[str, Any]:
        if self._ownership is not None and \
                self._ownership.get("owner_id") != owner_id:
            raise CommandOwnershipClientError(
                "Autonomous command ownership owner mismatch",
                category="command_ownership_mismatch")
        # A same-owner/same-mode gateway acquire renews the active lease in
        # place.  If the prior lease had already expired and was pruned, the
        # gateway issues a fresh lease_id; callers still perform fresh
        # readback/preflight before any write, while old lease commands fail
        # closed with command_ownership_expired.
        return self.acquire_command_ownership(
            owner_id, ttl_s=ttl_s, reason=reason)

    def release_command_ownership(self, *, reason: str | None = None
                                  ) -> dict[str, Any] | None:
        if self._ownership is None:
            return None
        lease = dict(self._ownership)
        try:
            envelope = self._ownership_client.release(
                lease_id=lease["lease_id"], owner_id=lease["owner_id"],
                mode=lease["mode"], reason=reason)
        except CommandOwnershipClientError as exc:
            raise
        self._ownership = None
        return envelope

    @property
    def ownership(self) -> dict[str, Any] | None:
        return dict(self._ownership) if self._ownership is not None else None

    @staticmethod
    def _truthy_flag(envelope: Mapping[str, Any], key: str) -> bool | None:
        value = envelope.get(key)
        return value if isinstance(value, bool) else None

    def status(self) -> dict[str, Any]:
        return self._ownership_client.status()

    def write_words(self, register_address: int, words: list[int], *,
                    request_id: str | None = None,
                    nonce: str | None = None) -> dict[str, Any]:
        scope = self._scope_for_command(register_address, words)
        if scope is None:
            return {
                "request_status": "failure", "error_category": "scope_not_allowed",
                "error_message": "autonomous command scope not allowed",
                "physical_transmission": False, "outcome_unknown": False,
                "write_acknowledged": False,
            }
        if not _scope_words_valid(scope, list(words)):
            return {
                "request_status": "failure", "error_category": "value_not_allowed",
                "error_message": "autonomous command outside reviewed scope/bounds",
                "physical_transmission": False, "outcome_unknown": False,
                "write_acknowledged": False,
            }
        if self._ownership is None:
            return {
                "request_status": "failure",
                "error_category": "command_ownership_required",
                "error_message": "autonomous gateway command ownership lease is required",
                "physical_transmission": False, "outcome_unknown": False,
                "write_acknowledged": False,
            }
        request_id = request_id or str(uuid.uuid4())
        nonce = nonce or str(uuid.uuid4())
        payload = {
            "protocol": WRITE_PROTOCOL,
            "request_id": request_id,
            "nonce": nonce,
            "device_id": self.config.device_id,
            "firmware": self.device_identity["firmware"],
            "protocol_version": self.device_identity["protocol_version"],
            "channel": self.channel,
            "slave_id": self.slave_id,
            "register_address": register_address,
            "quantity": len(words),
            "function_code": 16,
            "words": list(words),
            "ownership": {
                "lease_id": str(self._ownership["lease_id"]),
                "owner_id": str(self._ownership["owner_id"]),
                "mode": str(self._ownership["mode"]),
            },
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Connection": "close",
        }
        connection = None
        sent = False
        status = None
        raw = b""
        try:
            if self.use_tls:
                connection = http.client.HTTPSConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s,
                    context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s)
            connection.request("POST", WRITE_ENDPOINT, body=body, headers=headers)
            sent = True
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            return {
                "request_status": "failure", "error_category": "network_timeout",
                "error_message": f"autonomous gateway timeout: {exc}",
                "physical_transmission": None if sent else False,
                "outcome_unknown": bool(sent), "write_acknowledged": False,
            }
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            return {
                "request_status": "failure", "error_category": "transport_error",
                "error_message": (f"autonomous gateway transport failure: "
                                  f"{type(exc).__name__}: {exc}"),
                "physical_transmission": None if sent else False,
                "outcome_unknown": bool(sent), "write_acknowledged": False,
            }
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if len(raw) > MAX_RESPONSE_BYTES:
            return {
                "request_status": "failure", "error_category": "invalid_response",
                "error_message": "autonomous gateway response exceeded bound",
                "physical_transmission": None, "outcome_unknown": True,
                "write_acknowledged": False,
            }
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {
                "request_status": "failure", "error_category": "invalid_response",
                "error_message": "autonomous gateway returned invalid JSON",
                "physical_transmission": None, "outcome_unknown": bool(sent),
                "write_acknowledged": False, "status": status,
            }
        if not isinstance(envelope, dict):
            return {
                "request_status": "failure", "error_category": "invalid_response",
                "error_message": "autonomous gateway response is not an object",
                "physical_transmission": None, "outcome_unknown": True,
                "write_acknowledged": False, "status": status,
            }
        if envelope.get("request_status") != "success":
            return {
                **envelope,
                "request_status": "failure",
                "outcome_unknown": bool(envelope.get("outcome_unknown")),
                "physical_transmission": self._truthy_flag(
                    envelope, "physical_transmission"),
                "write_acknowledged": self._truthy_flag(
                    envelope, "write_acknowledged"),
            }
        if envelope.get("protocol") != WRITE_PROTOCOL or \
                envelope.get("request_id") != request_id or \
                envelope.get("operation") != "write" or \
                envelope.get("function_code") != 16 or \
                envelope.get("register_address") != register_address or \
                envelope.get("quantity") != len(words) or \
                envelope.get("words") != list(words) or \
                envelope.get("write_acknowledged") is not True or \
                envelope.get("physical_transmission") is not True:
            return {
                "request_status": "failure",
                "error_category": "invalid_response",
                "error_message": "autonomous gateway write response failed exact verification",
                "physical_transmission": True, "outcome_unknown": True,
                "write_acknowledged": True, "envelope": envelope,
            }
        readback = envelope.get("readback_raw_words")
        if not isinstance(readback, list) or len(readback) != len(words) or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in readback):
            return {
                "request_status": "failure",
                "error_category": "invalid_response",
                "error_message": "autonomous gateway write response lacks valid immediate readback",
                "physical_transmission": True, "outcome_unknown": True,
                "write_acknowledged": True, "envelope": envelope,
            }
        return envelope


class LocalOwnershipAdapter:
    """Local acquisition owner autonomous_control lease adapter."""

    def __init__(self, config: EmsControllerConfig):
        execution = config.execution
        token_file = config.resolved_ownership_token_file
        if not token_file:
            raise AutonomousAuthorizationError(
                "ownership token file is not configured",
                category="ownership_unavailable")
        try:
            self._client = SnapshotClient(
                execution.ownership_address,
                port=execution.ownership_port, token_file=token_file,
                use_tls=False, network_timeout_s=4.0)
        except Exception as exc:
            raise AutonomousAuthorizationError(
                f"ownership client unavailable: {exc}",
                category="ownership_unavailable") from exc

    def acquire(self, owner_id: str, *, ttl_s: float, reason: str) -> dict[str, Any]:
        return self._client.acquire_ownership(
            AUTONOMOUS_OWNERSHIP_MODE, owner_id, ttl_s=ttl_s,
            reason=reason, wait_timeout_s=3.0)

    def pause_for_command(self, owner_id: str, *, ttl_s: float, reason: str,
                          wait_timeout_s: float = 3.0) -> dict[str, Any]:
        """Switch this autonomous owner to the existing manual pause lease.

        The local owner waits for any in-flight acquisition request to drain
        before pausing, and rejects queued on-demand reads with
        ownership_paused.  Competing owners still conflict atomically.
        """
        return self._client.acquire_ownership(
            "manual_control", owner_id, ttl_s=ttl_s, reason=reason,
            wait_timeout_s=wait_timeout_s)

    def resume_after_command(self, owner_id: str, *, ttl_s: float,
                             reason: str) -> dict[str, Any]:
        """Restore the autonomous session lease and resume acquisition."""
        return self._client.acquire_ownership(
            AUTONOMOUS_OWNERSHIP_MODE, owner_id, ttl_s=ttl_s,
            reason=reason, wait_timeout_s=3.0)

    def release(self, owner_id: str) -> dict[str, Any]:
        return self._client.release_ownership(owner_id, AUTONOMOUS_OWNERSHIP_MODE)

    def ownership_status(self) -> dict[str, Any]:
        return self._client.ownership()

    def ownership_events(self, *, limit: int = 1000,
                         before_sequence: int | None = None,
                         newest_first: bool = True) -> dict[str, Any]:
        """Read owner control-ownership history without any device I/O."""
        return self._client.fetch_events(
            limit=limit, before_sequence=before_sequence,
            newest_first=newest_first)

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


class OriginalSnapshotStore:
    """Immutable owner-only original restoration snapshot with digest."""

    def __init__(self, path: Path, *, device_id: str):
        self.path = path
        self.device_id = device_id
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.is_file():
                return None
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if not isinstance(data, dict) or \
                    data.get("schema") != ORIGINAL_SNAPSHOT_SCHEMA or \
                    data.get("device_id") != self.device_id:
                return None
            digest = data.get("capture_sha256")
            payload = {key: value for key, value in data.items()
                       if key != "capture_sha256"}
            if not isinstance(digest, str) or digest != _canonical_digest(payload):
                return None
            original = data.get("original")
            if not isinstance(original, dict):
                return None
            return dict(data)

    def save(self, snapshot: Mapping[str, Any], *, captured_at: str,
             source: str) -> dict[str, Any]:
        with self._lock:
            payload = {
                "schema": ORIGINAL_SNAPSHOT_SCHEMA,
                "device_id": self.device_id,
                "profile": "fixed_passive",
                "captured_at": captured_at,
                "source": source,
                "original": dict(snapshot),
            }
            payload["capture_sha256"] = _canonical_digest(payload)
            _atomic_json(self.path, payload)
            return payload


class AutonomousExecutionManager:
    """Fixed Passive autonomous execution FSM, ownership and restoration."""

    def __init__(self, config: EmsControllerConfig, *,
                 desired_provider: Callable[[], Mapping[str, Any]],
                 desired_writer: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
                 emit: Callable[[str, str, Mapping[str, Any]], None],
                 read_client: Any | None = None,
                 writer: Any | None = None,
                 ownership: Any | None = None,
                 transaction_read_client: Any | None = None,
                 readiness_read_client: Any | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None):
        self.config = config
        self.execution_config = config.execution
        self._desired_provider = desired_provider
        self._desired_writer = desired_writer
        self._emit_callback = emit
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._read_client = read_client
        self._read_client_external = read_client is not None
        self._transaction_read_client = transaction_read_client
        self._readiness_read_client_configured = readiness_read_client
        self._readiness_read_client_instance: Any | None = None
        self._command_transaction_active = False
        self._transaction_snapshot: dict[str, Any] | None = None
        self._writer = writer
        self._ownership = ownership
        self._lock = threading.RLock()
        self._closed = False
        state_dir = Path(config.state_dir).expanduser()
        self.state_path = state_dir / "execution.json"
        self.original_store = OriginalSnapshotStore(
            state_dir / "original-snapshot.json",
            device_id=config.device_id)
        self._persist_failed = False
        self._persistence_failure: dict[str, Any] | None = None
        self._state_corrupt = False
        self._state_corruption: dict[str, Any] | None = None
        self._state_loaded_existing = False
        self._state_migrated_legacy = False
        self._corrupt_persist_event_emitted = False
        self._inflight_write: dict[str, Any] | None = None
        self._state = self._load_state()
        self._write_count_boot = int(self._state.get("write_count_boot", 0))
        self._restart_write_count = int(
            self._state.get("restart_recovery_writes", 0))
        self._write_history: list[str] = [
            str(item) for item in (self._state.get("write_history") or [])
            if isinstance(item, str) and item
        ]
        self._last_write_mono: float | None = None
        self._last_write_at: str | None = self._state.get("last_write_at")
        self._last_verified_actual: dict[str, Any] | None = \
            self._state.get("last_verified_actual")
        self._last_verified_at: str | None = self._state.get("last_verified_at")
        self._last_profile_write_verified_at: str | None = None
        self._last_verified_operating_state: int | None = (
            (self._state.get("last_verified_actual") or {}).get(
                "operating_state"))
        self._comm_failures = 0
        self._last_counted_failure_mono: float | None = None
        self._communication_degraded_since_mono: float | None = None
        self._unresolved_write = self._state.get("unresolved_write")
        self._last_successful_supervision_at: str | None = \
            self._state.get("last_successful_supervision_at")
        self._last_execution_verified_at: str | None = \
            self._state.get("last_execution_verified_at")
        self._last_ownership_renewal_at: str | None = \
            self._state.get("last_ownership_renewal_at")
        self._last_communication_failure_at: str | None = \
            self._state.get("last_communication_failure_at")
        self._communication_degraded_since: str | None = \
            self._state.get("communication_degraded_since")
        self._last_successful_supervision_mono: float | None = None
        self._last_execution_verified_mono: float | None = None
        self._last_ownership_renewal_mono: float | None = None
        self._last_communication_failure_mono: float | None = None
        self._original = self.original_store.load()
        self._original_error: str | None = None
        if self._original is not None:
            original = self._original.get("original") or {}
            if not self._validate_original_snapshot_dict(original):
                self._original_error = "restoration_snapshot_invalid"
                self._original = None
        orphan_original_snapshot = False
        if not self._state_corrupt:
            stored_original_digest = self._state.get("original_snapshot_digest")
            if stored_original_digest and self._original is None:
                self._original_error = "restoration_snapshot_corrupt"
            elif stored_original_digest and self._original is not None and \
                    stored_original_digest != \
                    self._original.get("capture_sha256"):
                self._original_error = "restoration_snapshot_digest_mismatch"
                self._original = None
            elif self._original is not None and not stored_original_digest:
                # A valid captured original snapshot exists without a matching
                # execution-state digest (for example after removal of a
                # corrupt execution.json).  Never silently discard it or
                # overwrite it; adopt it as a fail-closed restoration
                # obligation that requires explicit read-only reconciliation.
                orphan_original_snapshot = True

        changed = False
        if not self._state_corrupt and orphan_original_snapshot:
            self._state = self._default_state()
            self._state.update({
                "state": STATE_RECOVERY_REQUIRED,
                "reason": "orphan_original_snapshot_requires_reconciliation",
                "execution_mode": self.execution_config.mode,
                "last_preflight_blockers": [
                    "orphan_original_snapshot", "recovery_required",
                    "restoration_failed"],
                "ownership_held": False,
                "gateway_ownership": None,
                "restoration_required": True,
                "restoration_verified": False,
                "restoration_failed": True,
                "restoration_failure": {
                    "category": "orphan_original_snapshot",
                    "message": (
                        "Valid original restoration snapshot exists without "
                        "execution-state provenance; explicit read-only "
                        "reconciliation or fresh-preflight restoration is "
                        "required"),
                    "recorded_at": _utc_iso(self.wall_clock),
                    "no_automatic_retry": True,
                    "evidence_preserved": True,
                },
                "original_snapshot_digest":
                    self._original.get("capture_sha256"),
            })
            self._unresolved_write = None
            changed = True
            self._emit("execution_orphan_original_snapshot_detected", "error", {
                "state": STATE_RECOVERY_REQUIRED,
                "original_snapshot_digest":
                    self._original.get("capture_sha256"),
                "restoration_required": True,
                "restoration_failed": True,
                "fail_closed": True,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
        if self._state_corrupt:
            # Never trust or overwrite corrupted state: keep the corrupt file
            # as evidence, enter a visible fail-closed recovery state and block
            # every new physical operation.
            self._state = self._default_state()
            self._state.update({
                "state": STATE_RECOVERY_REQUIRED,
                "reason": "execution_state_corrupt",
                "execution_mode": self.execution_config.mode,
                "last_preflight_blockers": [
                    "execution_state_corrupt", "recovery_required"],
                "state_corruption": dict(self._state_corruption or {}),
                "ownership_held": False,
                "gateway_ownership": None,
            })
            if self._original is not None:
                self._state["restoration_required"] = True
                self._state["restoration_verified"] = False
                self._state["original_snapshot_digest"] = \
                    self._original.get("capture_sha256")
            self._unresolved_write = None
            self._write_count_boot = 0
            self._restart_write_count = 0
            self._last_verified_actual = None
            self._last_verified_at = None
            self._last_verified_operating_state = None
            self._emit("execution_state_corrupt", "error", {
                **dict(self._state_corruption or {}),
                "fail_closed": True,
                "physical_operations_blocked": True,
                "state": STATE_RECOVERY_REQUIRED,
            })
        else:
            if not self._state.get("execution_mode"):
                self._state["execution_mode"] = self.execution_config.mode
            if self._state.get("state") in (STATE_MONITORING, STATE_PAUSED) \
                    and not self._state.get("supervised_attempt"):
                self._state["execution_mode"] = self.execution_config.mode
            previous_state = self._state.get("state")
            previous_ownership = bool(self._state.get("ownership_held"))
            previous_gateway = self._state.get("gateway_ownership")
            previous_reason = self._state.get("reason")
            # A process restart never retains live local/gateway leases.
            self._state["ownership_held"] = False
            self._state["gateway_ownership"] = None
            if previous_ownership or previous_gateway is not None:
                changed = True
            supervised = (
                self._state.get("execution_mode") ==
                EXECUTION_MODE_SUPERVISED or
                self.execution_config.mode == EXECUTION_MODE_SUPERVISED)
            if previous_state == STATE_RESTORING:
                self._record_restoration_failure_state(
                    "controller_restarted_during_restoration",
                    "Controller restarted while restoration was in progress; "
                    "restoration is unverified and no automatic retry occurs",
                    crash_during_restoring=True)
                self._state["state"] = STATE_RECOVERY_REQUIRED
                self._state["reason"] = \
                    "controller_restarted_during_restoration"
                self._state["last_preflight_blockers"] = [
                    "recovery_required", "restoration_failed"]
                changed = True
            elif supervised and previous_state in (
                    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_RECOVERING,
                    STATE_ACTIVATING, STATE_STARTING):
                # Supervised commissioning never auto-recovers or reactivates:
                # an operator must inspect and explicitly Stop & Restore or
                # issue a fresh authorization/attempt.
                self._state["state"] = STATE_FAULT
                self._state["reason"] = (
                    "supervised_session_interrupted_no_automatic_reactivation")
                changed = changed or (
                    previous_state != STATE_FAULT or
                    previous_reason != self._state["reason"])
            elif previous_state == STATE_STARTING:
                self._state["state"] = STATE_RECOVERY_REQUIRED
                self._state["reason"] = "controller_restarted_during_start"
                self._state["last_preflight_blockers"] = [
                    "recovery_required", "controller_restarted_during_start"]
                changed = True
            elif previous_state == STATE_ACTIVATING:
                # Activation may have completed verified writes before the
                # crash; recover only through fresh preflight/change-only.
                self._state["state"] = STATE_RECOVERING
                self._state["reason"] = "controller_restarted_recovery_pending"
                changed = True
            elif previous_state in (
                    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_RECOVERING):
                # Ordinary service restart/crash: do not restore or replay
                # writes blindly; recover via fresh preflight on next tick.
                self._state["state"] = STATE_RECOVERING
                self._state["reason"] = "controller_restarted_recovery_pending"
                changed = True
            elif previous_state in (
                    STATE_MONITORING, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
                    STATE_FAULT, STATE_RECOVERY_REQUIRED):
                pass
            else:
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "unknown_persisted_execution_state"
                self._state["last_preflight_blockers"] = [
                    "unknown_persisted_execution_state"]
                changed = True
            marker = self._state.get("inflight_write")
            if marker is not None:
                converted = self._unresolved_from_inflight_marker(marker)
                if converted is None:
                    self._state_corrupt = True
                    self._state_corruption = {
                        "category": "inflight_write_marker_invalid",
                        "reason": "inflight_write_marker_invalid",
                        "path_name": self.state_path.name,
                        "detected_at": _utc_iso(self.wall_clock),
                        "error_class": "StateIntegrityError",
                        "message": "Persisted inflight write marker is invalid",
                        "fail_closed": True,
                        "physical_operations_blocked": True,
                        "evidence_preserved": True,
                    }
                    self._state = self._default_state()
                    self._state.update({
                        "state": STATE_RECOVERY_REQUIRED,
                        "reason": "inflight_write_marker_invalid",
                        "execution_mode": self.execution_config.mode,
                        "last_preflight_blockers": [
                            "execution_state_corrupt", "recovery_required"],
                        "state_corruption": dict(self._state_corruption),
                        "ownership_held": False,
                        "gateway_ownership": None,
                    })
                    if self._original is not None:
                        self._state["restoration_required"] = True
                        self._state["original_snapshot_digest"] = \
                            self._original.get("capture_sha256")
                    self._unresolved_write = None
                    self._emit("execution_state_corrupt", "error", {
                        **dict(self._state_corruption),
                        "fail_closed": True,
                        "physical_operations_blocked": True,
                        "state": STATE_RECOVERY_REQUIRED,
                    })
                else:
                    self._unresolved_write = converted
                    self._state["inflight_write"] = None
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = (
                        "inflight_physical_write_requires_reconciliation")
                    self._state["last_preflight_blockers"] = [
                        "recovery_required"]
                    self._inflight_write = None
                    changed = True
                    self._emit("autonomous_inflight_write_requires_reconciliation",
                               "error", {
                        **converted,
                        "restoration_obligation_preserved": True,
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
            if self._unresolved_write and not self._state_corrupt:
                self._state["state"] = STATE_RECOVERY_REQUIRED
                self._state["reason"] = (
                    "unresolved_physical_write_requires_reconciliation")
                self._state["last_preflight_blockers"] = [
                    "recovery_required"]
                changed = True
            if self._state_migrated_legacy:
                changed = True
            if changed and previous_state != self._state.get("state") and \
                    not self._state_corrupt:
                self._emit("execution_state_restart_normalized", "warning", {
                    "previous_state": previous_state,
                    "state": self._state.get("state"),
                    "reason": self._state.get("reason"),
                    "ownership_cleared": True,
                    "restoration_required": bool(
                        self._state.get("restoration_required")),
                    "restoration_failed": bool(
                        self._state.get("restoration_failed")),
                    "no_automatic_retry": True,
                    "physical_transmission": False,
                })
            if changed and not self._state_corrupt:
                self._persist()

    def _emit(self, event: str, severity: str = "info",
              details: Mapping[str, Any] | None = None) -> None:
        try:
            self._emit_callback(event, severity, details or {})
        except Exception:
            pass

    def _record_restoration_failure_state(
            self, category: str, message: str, **extra: Any
    ) -> dict[str, Any]:
        failure = {
            "category": category,
            "message": message,
            "recorded_at": _utc_iso(self.wall_clock),
            "no_automatic_retry": True,
            **extra,
        }
        self._state["restoration_failed"] = True
        self._state["restoration_failure"] = failure
        self._state["restoration_required"] = True
        self._state["restoration_verified"] = False
        return failure

    def _unresolved_from_inflight_marker(
            self, marker: Any) -> dict[str, Any] | None:
        if not isinstance(marker, Mapping):
            return None
        address = marker.get("register_address")
        words = marker.get("expected_words")
        if isinstance(address, bool) or not isinstance(address, int) or \
                not isinstance(words, list) or not words or any(
                    isinstance(word, bool) or not isinstance(word, int) or
                    not 0 <= word <= 0xFFFF for word in words):
            return None
        pre_words = marker.get("pre_write_words")
        if pre_words is not None and (
                not isinstance(pre_words, list) or any(
                    isinstance(word, bool) or not isinstance(word, int) or
                    not 0 <= word <= 0xFFFF for word in pre_words)):
            return None
        return {
            "register_address": address,
            "register_hex": f"0x{address:04X}",
            "register_width": len(words),
            "expected_words": list(words),
            "pre_write_words": list(pre_words) if pre_words is not None else None,
            "request_id": str(marker.get("request_id") or ""),
            "error_category": "inflight_write_interrupted_on_restart",
            "message": (
                "Controller restarted with a durable pre-dispatch inflight "
                "write marker; physical outcome requires read-only "
                "reconciliation and no automatic retry is permitted"),
            "recorded_at": _utc_iso(self.wall_clock),
            "transmission": {
                "source": "durable_inflight_write_marker",
                "interrupted_phase": marker.get("phase"),
                "marker_created_at": marker.get("created_at"),
                "authorization_sha256": marker.get("authorization_sha256"),
            },
            "source": "inflight_write_marker_on_restart",
            "no_automatic_retry": True,
        }

    def _default_state(self) -> dict[str, Any]:
        return {
            "schema": EXECUTION_SCHEMA_V2,
            "device_id": self.config.device_id,
            "profile": "fixed_passive",
            "execution_mode": self.execution_config.mode,
            "active_profile": None,
            "state": STATE_MONITORING,
            "reason": "shadow_monitoring" if not self.execution_config.enabled
            else "execution_configured_not_started",
            "generation": 0,
            "owner_id": None,
            "ownership_held": False,
            "gateway_ownership": None,
            "original_snapshot_digest": None,
            "restoration_required": False,
            "restoration_verified": False,
            "restoration_failed": False,
            "restoration_failure": None,
            "last_restoration_verified_at": None,
            "feed_in_limit_restoration": None,
            "feed_in_limit_restoration_required": False,
            "feed_in_limit_restoration_verified": False,
            "power_factor_restoration": None,
            "power_factor_restoration_required": False,
            "power_factor_restoration_verified": False,
            "peak_shaving_restoration": None,
            "peak_shaving_restoration_required": False,
            "peak_shaving_restoration_verified": False,
            "operating_mode_restoration": None,
            "operating_mode_restoration_required": False,
            "operating_mode_restoration_verified": False,
            "unresolved_write": None,
            "inflight_write": None,
            "last_verified_actual": None,
            "last_verified_at": None,
            "last_successful_supervision_at": None,
            "last_execution_verified_at": None,
            "last_ownership_renewal_at": None,
            "last_communication_failure_at": None,
            "communication_degraded_since": None,
            "local_ownership_lease": None,
            "verified_ownership_continuity": None,
            "last_preflight_blockers": [],
            "write_count_boot": 0,
            "write_history": [],
            "last_write_at": None,
            "restart_recovery_writes": 0,
            "authorization_sha256": None,
            "authorization_write_count": 0,
            "last_authorization_sha256": None,
            "supervised_attempt": None,
            "supervised_monitor": {
                "checks": 0,
                "last_checked_at": None,
                "last_blockers": [],
                "battery_temperature_c": None,
                "battery_soc_pct": None,
                "battery_power_w": None,
                "bms_protection_0_raw": None,
                "bms_protection_1_raw": None,
                "bms_alarms_raw": None,
                "bms_flag_set": None,
                "bms_operator_message": None,
            },
        }

    def _mark_state_corrupt(self, category: str, message: str,
                            *, error_class: str = "StateIntegrityError",
                            raw: bytes | None = None) -> dict[str, Any]:
        self._state_corrupt = True
        info = {
            "category": category,
            "reason": category,
            "path_name": self.state_path.name,
            "detected_at": _utc_iso(self.wall_clock),
            "error_class": error_class,
            "message": message,
            "fail_closed": True,
            "physical_operations_blocked": True,
            "evidence_preserved": bool(raw is not None),
            "evidence_path_name": self.state_path.name,
            "byte_length": len(raw) if raw is not None else None,
        }
        self._state_corruption = info
        return info

    def _load_state(self) -> dict[str, Any]:
        try:
            exists = self.state_path.exists()
        except OSError as exc:
            info = self._mark_state_corrupt(
                "execution_state_stat_failed",
                f"{type(exc).__name__}: {exc}"[:300],
                error_class=type(exc).__name__)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        if not exists:
            self._state_loaded_existing = False
            return self._default_state()
        self._state_loaded_existing = True
        raw: bytes | None = None
        try:
            if not self.state_path.is_file():
                raise OSError("execution state path is not a regular file")
            raw = self.state_path.read_bytes()
        except OSError as exc:
            info = self._mark_state_corrupt(
                "execution_state_unreadable",
                f"{type(exc).__name__}: {exc}"[:300],
                error_class=type(exc).__name__, raw=raw)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        if not raw or not raw.strip():
            info = self._mark_state_corrupt(
                "execution_state_empty",
                "Execution state file exists but is empty", raw=raw)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            category = ("execution_state_truncated"
                        if not raw.rstrip().endswith(
                            (b"}", b"]", b"\"", b"0", b"1", b"2", b"3",
                             b"4", b"5", b"6", b"7", b"8", b"9"))
                        else "execution_state_invalid_json")
            info = self._mark_state_corrupt(
                category, f"{type(exc).__name__}: {exc}"[:300],
                error_class=type(exc).__name__, raw=raw)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        if not isinstance(data, dict):
            info = self._mark_state_corrupt(
                "execution_state_invalid_schema",
                "Execution state root must be a JSON object", raw=raw)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        schema = data.get("schema")
        if schema == EXECUTION_SCHEMA_V2:
            checksum = data.get("state_checksum")
            if not isinstance(checksum, str) or \
                    checksum != _state_checksum(data):
                info = self._mark_state_corrupt(
                    "execution_state_checksum_mismatch",
                    "Execution state checksum is missing or does not match",
                    raw=raw)
                return {"state": STATE_RECOVERY_REQUIRED,
                        "state_corruption": info}
        elif schema == EXECUTION_SCHEMA_V1:
            # Legacy v1 state without checksum is accepted for migration.
            if "state_checksum" in data and data.get("state_checksum") != \
                    _state_checksum(data):
                info = self._mark_state_corrupt(
                    "execution_state_checksum_mismatch",
                    "Legacy execution state checksum does not match", raw=raw)
                return {"state": STATE_RECOVERY_REQUIRED,
                        "state_corruption": info}
            self._state_migrated_legacy = True
        else:
            info = self._mark_state_corrupt(
                "execution_state_unsupported_schema",
                f"Unsupported execution state schema: {schema!r}", raw=raw)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        if data.get("device_id") != self.config.device_id:
            info = self._mark_state_corrupt(
                "execution_state_device_mismatch",
                "Execution state device_id does not match this controller",
                raw=raw)
            return {"state": STATE_RECOVERY_REQUIRED,
                    "state_corruption": info}
        base = self._default_state()
        base.update(data)
        return base

    def _persist(self) -> bool:
        if self._state_corrupt:
            # Keep corrupt evidence intact; fail closed without overwriting.
            if not self._corrupt_persist_event_emitted:
                self._corrupt_persist_event_emitted = True
                self._emit("execution_state_persist_blocked_corrupt", "error", {
                    **dict(self._state_corruption or {}),
                    "fail_closed": True,
                    "physical_operations_blocked": True,
                })
            return False
        self._state["schema"] = EXECUTION_SCHEMA_V2
        self._state["write_count_boot"] = self._write_count_boot
        self._state["write_history"] = list(self._write_history)
        self._state["last_write_at"] = self._last_write_at
        self._state["restart_recovery_writes"] = self._restart_write_count
        self._state["unresolved_write"] = self._unresolved_write
        self._state["inflight_write"] = self._inflight_write
        self._state["last_verified_actual"] = self._last_verified_actual
        self._state["last_verified_at"] = self._last_verified_at
        self._state["last_successful_supervision_at"] = \
            self._last_successful_supervision_at
        self._state["last_execution_verified_at"] = \
            self._last_execution_verified_at
        self._state["last_ownership_renewal_at"] = \
            self._last_ownership_renewal_at
        self._state["last_communication_failure_at"] = \
            self._last_communication_failure_at
        self._state["communication_degraded_since"] = \
            self._communication_degraded_since
        if self._original is not None:
            self._state["original_snapshot_digest"] = \
                self._original.get("capture_sha256")
        self._state["updated_at"] = _utc_iso(self.wall_clock)
        self._state["state_checksum"] = _state_checksum(self._state)
        try:
            _atomic_json(self.state_path, self._state)
        except Exception as exc:
            self._record_persist_failure(exc)
            return False
        # In-process persistence failure latch stays fail-closed for the
        # lifetime of this process even if a later write succeeds; no state is
        # promoted to active/verified while latched.
        return True

    def _record_persist_failure(self, exc: BaseException) -> None:
        previous = self._persistence_failure
        failure = {
            "error_class": type(exc).__name__,
            "category": "execution_state_persist_failed",
            "message": f"{type(exc).__name__}: {exc}"[:300],
            "path_name": self.state_path.name,
            "failed_at": _utc_iso(self.wall_clock),
            "fail_closed": True,
            "physical_operations_blocked": True,
        }
        self._persist_failed = True
        self._persistence_failure = failure
        # Safety-critical persistence failure is fail-closed regardless of the
        # current state (including recovering/communication_lost), so a later
        # supervision tick cannot promote ACTIVE while latched.
        self._state["state"] = STATE_FAULT
        self._state["reason"] = "state_persistence_failed"
        self._state["last_preflight_blockers"] = ["state_persistence_failed"]
        if self._state.get("ownership_held"):
            try:
                self._ownership_release(
                    "state_persistence_failed", best_effort=True)
            except Exception:
                self._state["ownership_held"] = False
                self._state["gateway_ownership"] = None
        if previous is None or previous.get("error_class") != \
                failure["error_class"]:
            self._emit("execution_state_persist_failed", "error", {
                **failure,
                "safety_critical": True,
                "state": self._state.get("state"),
                "physical_transmission": False,
            })

    def _supervision_max_age_s(self) -> float:
        """Maximum accepted supervision/verification evidence age.

        Documented contract: supervision evidence may be at most two verify
        intervals old or the configured acquisition freshness window,
        whichever is longer, to tolerate one bounded delayed supervision cycle
        without accepting stale active readiness.
        """
        return max(
            2.0 * float(self.execution_config.verify_interval_s),
            float(self.config.freshness_max_age_s))

    def _mark_ownership_continuity_verified(self, verified_at: str) -> None:
        local = self._state.get("local_ownership_lease")
        gateway = self._state.get("gateway_ownership")
        self._state["verified_ownership_continuity"] = {
            "verified_at": verified_at,
            "owner_id": self._state.get("owner_id"),
            "local_lease": dict(local) if isinstance(local, Mapping) else None,
            "gateway_lease": (
                dict(gateway) if isinstance(gateway, Mapping) else None),
            "gateway_command_ownership_enforced": bool(
                self._gateway_ownership_supported()),
        }

    def _mark_supervision_success(self, *, execution_verified: bool = True
                                  ) -> None:
        self._comm_failures = 0
        self._last_counted_failure_mono = None
        self._communication_degraded_since = None
        self._communication_degraded_since_mono = None
        self._state["communication_degraded_since"] = None
        now_iso = _utc_iso(self.wall_clock)
        now_mono = self.clock()
        self._last_successful_supervision_at = now_iso
        self._last_successful_supervision_mono = now_mono
        self._state["last_successful_supervision_at"] = now_iso
        if execution_verified:
            self._last_execution_verified_at = now_iso
            self._last_execution_verified_mono = now_mono
            self._state["last_execution_verified_at"] = now_iso
        self._mark_ownership_continuity_verified(now_iso)

    def _mark_execution_verified(self) -> None:
        now_iso = _utc_iso(self.wall_clock)
        self._last_execution_verified_at = now_iso
        self._last_execution_verified_mono = self.clock()
        self._state["last_execution_verified_at"] = now_iso

    def _mark_ownership_renewal(self) -> None:
        now_iso = _utc_iso(self.wall_clock)
        self._last_ownership_renewal_at = now_iso
        self._last_ownership_renewal_mono = self.clock()
        self._state["last_ownership_renewal_at"] = now_iso

    def _mark_communication_failure(self) -> None:
        now_iso = _utc_iso(self.wall_clock)
        now_mono = self.clock()
        self._last_communication_failure_at = now_iso
        self._last_communication_failure_mono = now_mono
        self._state["last_communication_failure_at"] = now_iso
        if not self._communication_degraded_since:
            self._communication_degraded_since = now_iso
            self._communication_degraded_since_mono = now_mono
            self._state["communication_degraded_since"] = now_iso

    def _restoration_obligation_present(self) -> bool:
        """True when any independent restoration obligation remains active."""
        return bool(
            self._state.get("restoration_required") or
            self._state.get("feed_in_limit_restoration_required") or
            self._state.get("power_factor_restoration_required") or
            self._state.get("peak_shaving_restoration_required") or
            self._state.get("operating_mode_restoration_required"))

    def _restoration_obligation_valid(self) -> bool:
        """True only when a validated original snapshot is the active obligation."""
        return bool(
            self._original is not None and
            self._state.get("restoration_required") is True and
            not self._original_error and
            self._state.get("original_snapshot_digest") ==
            self._original.get("capture_sha256"))

    def _supervision_status(
            self, authorization: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        state = self._state.get("state", STATE_MONITORING)
        max_age = self._supervision_max_age_s()
        age_s = None
        if self._last_successful_supervision_mono is not None:
            age_s = round(max(
                0.0, self.clock() - self._last_successful_supervision_mono), 3)
        fresh = bool(age_s is not None and age_s <= max_age)
        auth_valid = bool(
            authorization.get("valid")
            if isinstance(authorization, Mapping) else False)
        ownership_held = bool(self._state.get("ownership_held"))
        unresolved = bool(self._unresolved_write)
        restoration_failed = bool(self._state.get("restoration_failed"))
        blockers: list[str] = []
        if state != STATE_ACTIVE:
            blockers.append("state_not_active")
        if not fresh:
            blockers.append("supervision_stale" if age_s is not None
                            else "supervision_unavailable")
        if not auth_valid:
            blockers.append("authorization_invalid")
        if not ownership_held:
            blockers.append("ownership_not_held")
        if unresolved:
            blockers.append("unresolved_write")
        if restoration_failed:
            blockers.append("restoration_failed")
        if state == STATE_ACTIVE and not self._restoration_obligation_valid():
            blockers.append("restoration_obligation_missing")
        if self._state_corrupt:
            blockers.append("execution_state_corrupt")
        if self._persist_failed:
            blockers.append("state_persistence_failed")
        if self._state.get("restoration_failure") is not None:
            if not restoration_failed:
                blockers.append("restoration_failed")
        healthy = bool(not blockers)
        return {
            "healthy": healthy,
            "fresh": fresh,
            "age_s": age_s,
            "max_age_s": max_age,
            "last_successful_at": self._last_successful_supervision_at,
            "last_execution_verified_at": self._last_execution_verified_at,
            "last_ownership_renewal_at": self._last_ownership_renewal_at,
            "last_communication_failure_at":
                self._last_communication_failure_at,
            "blockers": blockers,
        }

    def _optional_operation_readiness(
            self, authorization: Mapping[str, Any] | None,
            supervision: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        state = self._state.get("state", STATE_MONITORING)
        authorization = authorization or {}
        supervision = dict(supervision or self._supervision_status(
            authorization))
        auth_valid = bool(authorization.get("valid"))
        ownership_held = bool(self._state.get("ownership_held"))
        unresolved = bool(self._unresolved_write)
        restoration_failed = bool(self._state.get("restoration_failed"))
        restoration_obligation_valid = self._restoration_obligation_valid()
        active_regulation = state == STATE_ACTIVE and not self._state_corrupt
        regulation_confirmed = bool(
            active_regulation and supervision.get("fresh") and auth_valid and
            ownership_held and not unresolved and not restoration_failed and
            restoration_obligation_valid and
            not self._state_corrupt and not self._persist_failed)
        blockers: list[str] = []

        def add(blocker: str) -> None:
            if blocker not in blockers:
                blockers.append(blocker)

        if not active_regulation:
            add("state_not_active")
        if not supervision.get("fresh"):
            add("supervision_stale"
                if supervision.get("age_s") is not None
                else "supervision_unavailable")
        if not auth_valid:
            add("authorization_invalid")
        if not ownership_held:
            add("ownership_not_held")
        if unresolved:
            add("unresolved_write")
        if restoration_failed:
            add("restoration_failed")
        if not restoration_obligation_valid:
            add("restoration_obligation_missing")
        if self._state_corrupt:
            add("execution_state_corrupt")
        if self._persist_failed:
            add("state_persistence_failed")
        recovery_obligation_present = bool(
            unresolved or restoration_failed or self._state_corrupt or
            state in (STATE_RECOVERY_REQUIRED, STATE_RECOVERING,
                      STATE_RESTORING))
        return {
            "contract": "ems_optional_operation_readiness_v1",
            "evaluated_at": _utc_iso(self.wall_clock),
            "ready": bool(regulation_confirmed and not blockers),
            "blockers": blockers,
            "state": state,
            "active_regulation": active_regulation,
            "regulation_confirmed": regulation_confirmed,
            "authorization_valid": auth_valid,
            "ownership_held": ownership_held,
            "ownership_mode": (
                AUTONOMOUS_OWNERSHIP_MODE if ownership_held else None),
            "owner_id": self._state.get("owner_id"),
            "generation": int(self._state.get("generation", 0)),
            "supervision": dict(supervision),
            "last_successful_supervision_at":
                self._last_successful_supervision_at,
            "supervision_max_age_s": self._supervision_max_age_s(),
            # A normal outstanding restoration obligation is expected while
            # active regulation is verified and is deliberately allowed here.
            "normal_restoration_obligation_present": bool(
                restoration_obligation_valid),
            "recovery_obligation_present": recovery_obligation_present,
            "unresolved_write": unresolved,
            "restoration_failed": restoration_failed,
        }

    def _persistence_blocked_result(self) -> dict[str, Any] | None:
        if self._state_corrupt:
            return self._blocked_result(
                "execution_state_corrupt",
                "Persisted execution state is corrupt/invalid; fail-closed "
                "recovery is required and no physical operation is permitted",
                ["execution_state_corrupt", "recovery_required"])
        if self._persist_failed:
            return self._blocked_result(
                "state_persistence_failed",
                "Safety-critical execution state persistence failed; new "
                "physical operations/activation are blocked",
                ["state_persistence_failed"])
        return None

    def _refresh_writer_authorization(
            self, authorization: Mapping[str, Any]) -> None:
        refresh = getattr(self._writer, "refresh_authorization", None)
        if callable(refresh):
            refresh(authorization)

    def _ensure_authorization(self) -> dict[str, Any]:
        authorization = load_execution_authorization(
            self.config, now=self.wall_clock())
        self._refresh_writer_authorization(authorization)
        return authorization

    def _mode_requirements(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        if self.execution_config.mode == EXECUTION_MODE_SUPERVISED:
            return (SUPERVISED_COMMISSIONING_GATES,
                    SUPERVISED_COMMISSIONING_REQUIREMENTS_REMAINING)
        return (PERMANENT_UNATTENDED_COMMISSIONING_GATES,
                PERMANENT_UNATTENDED_REQUIREMENTS_REMAINING)

    def _is_supervised_session(self) -> bool:
        return bool(
            self.execution_config.mode == EXECUTION_MODE_SUPERVISED or
            self._state.get("execution_mode") == EXECUTION_MODE_SUPERVISED)

    def _supervised_attempt(self) -> dict[str, Any] | None:
        value = self._state.get("supervised_attempt")
        return dict(value) if isinstance(value, Mapping) else None

    def _supervised_attempt_consumed(self,
                                     authorization: Mapping[str, Any] | None
                                     ) -> bool:
        attempt = self._supervised_attempt()
        if attempt is None or authorization is None:
            return False
        return bool(
            attempt.get("consumed") is True and
            attempt.get("authorization_sha256") ==
            authorization.get("authorization_sha256"))

    def _update_supervised_attempt(self, **fields: Any) -> None:
        if not isinstance(self._state.get("supervised_attempt"), Mapping):
            return
        self._state["supervised_attempt"] = {
            **dict(self._state["supervised_attempt"]), **fields}

    def _supervised_monitor_snapshot(self,
                                     snapshot: Mapping[str, Any]) -> dict[str, Any]:
        battery = snapshot.get("battery") if isinstance(
            snapshot.get("battery"), Mapping) else {}
        protection = snapshot.get("protection") if isinstance(
            snapshot.get("protection"), Mapping) else {}
        low_temperature = protection.get("bms_low_temperature_charging")
        if not isinstance(low_temperature, Mapping):
            low_temperature = interpret_bms_low_temperature_indication(
                protection.get("bms_alarms_raw"),
                battery_temperature_c=battery.get("temperature_c"))
        thresholds = low_temperature.get("thresholds")
        eligibility = protection.get("charging_eligibility")
        if not isinstance(eligibility, Mapping):
            eligibility = supervised_charging_eligibility(
                snapshot, {"gdes_w": 0, "blo_w": 100, "bup_w": 400})
        eligibility_summary = {
            key: eligibility.get(key) for key in (
                "contract", "status", "eligible",
                "verified_bms_charging_permission",
                "charging_prohibition_confirmed",
                "low_temperature_indication_only",
                "low_temperature_charging_indication_active",
                "firmware_identified", "alarm_unknown_bits",
                "minimum_cell_temperature_c",
                "minimum_cell_temperature_threshold_c",
                "cell_temperature_c", "battery_temperature_c",
                "battery_voltage_v", "dynamic_charge_current_limit_a",
                "configured_charge_current_limit_a",
                "proposed_charge_power_w", "approximate_charge_current_a",
                "blockers", "warnings", "permission_basis")
        }
        return {
            "battery_temperature_c": battery.get("temperature_c"),
            "battery_soc_pct": battery.get("soc_pct"),
            "battery_power_w": battery.get("power_w"),
            "bms_protection_0_raw": protection.get("bms_protection_0_raw"),
            "bms_protection_1_raw": protection.get("bms_protection_1_raw"),
            "bms_alarms_raw": protection.get("bms_alarms_raw"),
            "bms_version_raw": protection.get("bms_version_raw"),
            "bms_firmware": (
                (low_temperature.get("firmware") or {}).get("firmware")
                if isinstance(low_temperature.get("firmware"), Mapping)
                else None),
            "bms_cell_temperature_c": protection.get(
                "bms_cell_temperature_c"),
            "bms_charge_current_limit_a": protection.get(
                "battery_charge_current_limit_a"),
            "bms_flag_set": low_temperature.get("flag_set"),
            "bms_operator_message": low_temperature.get("operator_message"),
            "bms_temperature_thresholds_defaults_only": thresholds,
            "bms_temperature_thresholds_runtime_verified": False,
            "charging_eligibility": eligibility_summary,
        }

    def _authorization_summary(self) -> dict[str, Any]:
        mode = self.execution_config.mode
        gates, requirements = self._mode_requirements()
        attempt = self._supervised_attempt()
        attempt_consumed = bool(
            attempt and attempt.get("consumed") and
            attempt.get("authorization_sha256") ==
            self._state.get("last_authorization_sha256"))
        if not self.execution_config.enabled:
            return {
                "mode": mode,
                "configured": bool(self.execution_config.authorization_file),
                "valid": False,
                "category": "execution_disabled",
                "blockers": ["execution_disabled"],
                "commissioning_blockers": list(gates),
                "authorization_sha256": None,
                "supervised_commissioning": (
                    mode == EXECUTION_MODE_SUPERVISED),
                "single_activation_attempt_consumed": attempt_consumed,
            }
        try:
            auth = self._ensure_authorization()
        except AutonomousAuthorizationError as exc:
            gate_category = (
                "supervised_commissioning_requirements_unresolved"
                if mode == EXECUTION_MODE_SUPERVISED else
                "commissioning_requirements_unresolved")
            return {
                "mode": mode,
                "configured": True,
                "valid": False,
                "category": exc.category,
                "blockers": list(exc.blockers or [exc.category]),
                "commissioning_blockers": (
                    list(exc.blockers) if exc.category == gate_category else
                    list(gates)),
                "permanent_unattended_blockers": list(
                    PERMANENT_UNATTENDED_COMMISSIONING_GATES),
                "authorization_sha256": None,
                "message": str(exc),
                "supervised_commissioning": (
                    mode == EXECUTION_MODE_SUPERVISED),
                "single_activation_attempt_consumed": attempt_consumed,
            }
        consumed = self._supervised_attempt_consumed(auth)
        summary = {
            "mode": auth.get("mode", mode),
            "configured": True,
            "valid": True,
            "category": None,
            "blockers": [],
            "commissioning_blockers": [],
            "authorization_sha256": auth["authorization_sha256"],
            "issued_at": auth["issued_at"],
            "expires_at": auth["expires_at"],
            "limits": dict(auth["limits"]),
            "scopes": [scope["kind"] for scope in auth["scopes"]],
            "supervised_commissioning": (
                auth.get("mode") == EXECUTION_MODE_SUPERVISED),
            "single_activation_attempt_consumed": consumed,
        }
        if auth.get("mode") == EXECUTION_MODE_SUPERVISED:
            summary.update({
                "authorization_id": auth["authorization_id"],
                "operator_id": auth["operator_id"],
                "supervised_commissioning_gate": dict(
                    auth["commissioning_gate"]),
                "supervised_commissioning_blockers": [],
                "permanent_unattended_blockers": list(
                    PERMANENT_UNATTENDED_COMMISSIONING_GATES),
                "single_activation_attempt": True,
                "unattended_reactivation_allowed": False,
            })
        return summary

    def _default_read_client(self) -> Any:
        if self.config.source == "snapshot" and \
                self.config.snapshot is not None:
            from .snapshot_client import LocalAcquisitionReadClient
            return LocalAcquisitionReadClient(
                self.config.snapshot, clock=self.clock,
                wall_clock=self.wall_clock,
                max_age_s=self.config.freshness_max_age_s,
                expected_device_id=self.config.device_id)
        from .client import GatewayReadClient
        return GatewayReadClient(self.config.gateway)

    def _readiness_read_client(self) -> Any:
        if self._readiness_read_client_instance is not None:
            return self._readiness_read_client_instance
        if self._readiness_read_client_configured is not None:
            self._readiness_read_client_instance = \
                self._readiness_read_client_configured
        elif self._read_client_external:
            if self._read_client is None:
                self._read_client = self._default_read_client()
            self._readiness_read_client_instance = self._read_client
        elif self.config.source == "snapshot" and \
                self.config.snapshot is not None:
            from .snapshot_client import SnapshotReadClient
            self._readiness_read_client_instance = SnapshotReadClient(
                self.config.snapshot, clock=self.clock,
                wall_clock=self.wall_clock,
                expected_device_id=self.config.device_id)
        else:
            if self._read_client is None:
                self._read_client = self._default_read_client()
            self._readiness_read_client_instance = self._read_client
        return self._readiness_read_client_instance

    def _default_transaction_read_client(self) -> Any:
        if self._transaction_read_client is not None:
            return self._transaction_read_client
        if self._read_client_external:
            return self._read_client
        if self._read_client is None:
            self._read_client = self._default_read_client()
        # During a protected command transaction the local acquisition owner
        # is paused and drained, so direct gateway FC03 reads cannot compete
        # with acquisition.  Normal preflight/monitoring continues to use the
        # local-acquisition read path outside the transaction.
        from .client import GatewayReadClient
        self._transaction_read_client = GatewayReadClient(
            self.config.gateway)
        return self._transaction_read_client

    def _ensure_clients(self, authorization: Mapping[str, Any] | None = None
                        ) -> tuple[Any, Any]:
        if self._read_client is None:
            self._read_client = self._default_read_client()
        if self._writer is None:
            if authorization is None:
                authorization = self._ensure_authorization()
            self._writer = AutonomousGatewayWriteClient(
                self.config, authorization)
        if self._ownership is None:
            self._ownership = LocalOwnershipAdapter(self.config)
        return self._read_client, self._writer

    def _read_single(self, address: int, quantity: int, *,
                     read_client: Any | None = None,
                     max_age_s: float | None = None):
        if read_client is not None:
            active_client = read_client
        else:
            if self._read_client is None:
                self._read_client = self._default_read_client()
            active_client = (self._default_transaction_read_client()
                             if self._command_transaction_active
                             else self._read_client)

        def read_attempt() -> ReadOutcome:
            try:
                outcome = active_client.read(address, quantity)
            except Exception as exc:
                return ReadOutcome(
                    False, None, "communication_error",
                    f"{type(exc).__name__}: {exc}",
                    retryable_communication_error=True)
            if isinstance(outcome, Mapping):
                outcome = ReadOutcome(
                    bool(outcome.get("ok")), outcome.get("raw_words"),
                    outcome.get("category"), outcome.get("message"),
                    exception_code=outcome.get("exception_code"),
                    retryable_communication_error=bool(
                        outcome.get("retryable_communication_error")),
                    source=outcome.get("source"),
                    request_started_at=outcome.get("request_started_at"),
                    response_received_at=outcome.get("response_received_at"),
                    latency_ms=outcome.get("latency_ms"),
                    snapshot_sequence=outcome.get("snapshot_sequence"),
                    age_s=outcome.get("age_s"),
                    provenance=(dict(outcome["provenance"])
                                if isinstance(outcome.get("provenance"), Mapping)
                                else None),
                    snapshot_generation=outcome.get("snapshot_generation"))
            return outcome

        if getattr(active_client, "handles_transient_read_retry", False):
            outcome = read_attempt()
        else:
            discard = getattr(active_client, "discard_cached_snapshot", None)
            outcome = read_outcome_with_retry(
                read_attempt,
                on_retry=discard if callable(discard) else None)
        if outcome.ok:
            check = outcome_timestamp_check(
                outcome, now=self.wall_clock(),
                max_age_s=(self.config.freshness_max_age_s
                           if max_age_s is None else max_age_s),
                label="read response_received_at",
                invalid_category="snapshot_invalid_response",
                stale_category="snapshot_stale",
                require_timestamp=False)
            if check is not None and not check.ok:
                return ReadOutcome(
                    False, None,
                    check.category or "snapshot_invalid_response",
                    str(check.message or "read timestamp invalid"),
                    retryable_communication_error=False,
                    source=outcome.source,
                    request_started_at=outcome.request_started_at,
                    response_received_at=outcome.response_received_at,
                    latency_ms=outcome.latency_ms,
                    snapshot_sequence=outcome.snapshot_sequence,
                    snapshot_generation=getattr(
                        outcome, "snapshot_generation", None),
                    age_s=check.age_s,
                    provenance=(dict(outcome.provenance)
                                if outcome.provenance is not None else None))
        return outcome

    def _read_feed_in_limit_direct(self) -> Any:
        """Fresh direct-gateway FC03 read of 0x1023/2; never snapshot fallback."""
        direct_client = self._default_transaction_read_client()
        reset_connection = getattr(direct_client, "reset_connection", None)
        if callable(reset_connection):
            reset_connection()
        return self._read_single(0x1023, 2, read_client=direct_client)

    def _read_power_factor_block_direct(self) -> Any:
        """Fresh direct-gateway FC03 read of 0x1105/5; never snapshot fallback."""
        direct_client = self._default_transaction_read_client()
        reset_connection = getattr(direct_client, "reset_connection", None)
        if callable(reset_connection):
            reset_connection()
        return self._read_single(0x1105, 5, read_client=direct_client)

    def _read_peak_shaving_block_direct(self) -> Any:
        """Fresh direct-gateway FC03 read of 0x1130/4; never snapshot fallback."""
        direct_client = self._default_transaction_read_client()
        reset_connection = getattr(direct_client, "reset_connection", None)
        if callable(reset_connection):
            reset_connection()
        return self._read_single(0x1130, 4, read_client=direct_client)

    def _read_operating_mode_direct(self) -> Any:
        """Fresh direct-gateway FC03 read of 0x1110/1; never snapshot fallback."""
        direct_client = self._default_transaction_read_client()
        reset_connection = getattr(direct_client, "reset_connection", None)
        if callable(reset_connection):
            reset_connection()
        return self._read_single(0x1110, 1, read_client=direct_client)

    @staticmethod
    def _timestamp_failure_blocker(outcome: Any, name: str) -> str | None:
        """Map timestamp-invalid read failures to explicit evidence blockers."""
        category = str(getattr(outcome, "category", "") or "")
        message = str(getattr(outcome, "message", "") or "")
        timestamp_terms = (
            "timestamp", "response_received_at", "request_started_at",
            "generated_at", "max_age_s", "future")
        if category == "snapshot_stale" and any(
                term in message for term in timestamp_terms + ("age",)):
            return f"stale_evidence:{name}"
        if category in ("snapshot_invalid_response", "invalid_response") and \
                any(term in message for term in timestamp_terms):
            return f"invalid_evidence:{name}"
        return None

    @staticmethod
    def _fault_mask_evidence(mask_words: Any) -> dict[str, Any] | None:
        if not mask_words_valid(mask_words) or \
                not mask_self_bits_set(mask_words, 0x0400):
            return None
        expected: list[int] = []
        supported: set[int] = set()
        for block_name in ("fault_words_1_18", "fault_words_19_30"):
            spec = BLOCK_SPECS[block_name]
            expected.extend(range(spec.address, spec.address + spec.count))
            for run_address, run_count in supported_runs(
                    spec, mask_words, 0x0400):
                supported.update(range(run_address, run_address + run_count))
        unsupported = [address for address in expected
                       if address not in supported]
        return {
            "address": 0x0400,
            "raw_words": list(mask_words),
            "self_bits_valid": True,
            "supported_fault_words": len(supported),
            "unsupported_fault_words": [
                f"0x{address:04X}" for address in unsupported],
        }

    @staticmethod
    def _is_communication_read_error(category: str) -> bool:
        return category in (
            "communication_error", "timeout", "connection_lost",
            "connection_error", "gateway_unavailable", "gateway_timeout",
            "network_timeout", "gateway_busy")

    @staticmethod
    def _is_transient_evidence_blocker(
            snapshot: Mapping[str, Any], blocker: str
    ) -> bool:
        failure_categories = snapshot.get("read_failure_categories")
        failure_categories = (
            failure_categories if isinstance(failure_categories, Mapping) else {})
        if any(blocker.startswith(prefix)
               for prefix in _TRANSIENT_EVIDENCE_BLOCKER_PREFIXES):
            if blocker.startswith(("evidence_read_failed:",
                                   "mask_unavailable:")):
                name = blocker.split(":", 1)[1]
                categories = failure_categories.get(name)
                if isinstance(categories, str):
                    categories = [categories]
                if categories and any(
                        str(category) not in _TRANSIENT_EVIDENCE_CATEGORIES
                        for category in categories):
                    # Authorization/configuration/refusal errors are not
                    # temporary missing evidence; fail closed terminally.
                    return False
            return True
        if blocker == "battery_current_limit_missing_or_stale":
            protection = snapshot.get("protection")
            if isinstance(protection, Mapping):
                configured = protection.get(
                    "battery_configured_charge_current_limit_a")
                if configured is not None:
                    if isinstance(configured, bool) or \
                            not isinstance(configured, (int, float)) or \
                            not float(configured) > 0.0:
                        # A populated but invalid/non-positive configured
                        # limit is a confirmed configuration safety blocker.
                        return False
                charge_limit = protection.get(
                    "battery_charge_current_limit_a")
                if isinstance(charge_limit, (int, float)) and \
                        not isinstance(charge_limit, bool) and \
                        float(charge_limit) <= 0.0:
                    # A fresh observed zero/negative dynamic charge limit is
                    # a confirmed safety/protection condition, not missing
                    # evidence.
                    return False
            return True
        if blocker == "fault_word_coverage_incomplete":
            coverage = snapshot.get("fault_coverage")
            if not isinstance(coverage, Mapping):
                return False
            supported = coverage.get("supported_fault_word_count")
            read_words = coverage.get("read_supported_fault_word_count")
            if coverage.get("mask_evidence") is None:
                return True
            if isinstance(supported, int) and supported < 24:
                return False
            if isinstance(supported, int) and \
                    isinstance(read_words, int) and read_words < supported:
                return True
            return False
        if blocker in _TRANSIENT_EVIDENCE_BLOCKERS:
            return True
        if blocker == "timeout_action_precondition":
            return bool(
                snapshot.get("timeout_s") is None or
                snapshot.get("timeout_action") is None)
        if blocker == "inverter_not_on_grid_operating_state_2":
            return snapshot.get("operating_state") is None
        if blocker == "bms_firmware_identification_missing":
            protection = snapshot.get("protection")
            return bool(
                isinstance(protection, Mapping) and
                protection.get("bms_version_raw") is None)
        return False

    @classmethod
    def _is_transient_evidence_degradation(
            cls, snapshot: Mapping[str, Any], blockers: list[str]
    ) -> bool:
        """True only when every blocker is temporary missing/stale evidence.

        Confirmed safety failures, unsupported capability/config mismatches,
        authorization/restoration failures and malformed evidence remain
        terminal and never become recoverable degradation.
        """
        if not blockers:
            return False
        return all(cls._is_transient_evidence_blocker(snapshot, blocker)
                   for blocker in blockers)

    @classmethod
    def _is_recoverable_off_grid_transition(
            cls, snapshot: Mapping[str, Any], blockers: list[str]
    ) -> bool:
        """True only when the sole non-transient blocker is confirmed off-grid.

        A transient communication/read error can coexist with a confirmed
        operating-state transition; that remains recoverable instead of
        becoming a terminal fault.  Any confirmed safety/configuration blocker
        alongside it still makes the result terminal.
        """
        operating_state = snapshot.get("operating_state")
        if operating_state is None or isinstance(operating_state, bool) or \
                operating_state == 2:
            return False
        non_transient = [
            blocker for blocker in blockers
            if not cls._is_transient_evidence_blocker(snapshot, blocker)]
        return bool(non_transient) and set(non_transient) <= {
            "inverter_not_on_grid_operating_state_2"}

    @staticmethod
    def _snapshot_read_retryable(
            snapshot: Mapping[str, Any], blockers: list[str],
            comm_failure: bool) -> bool:
        """Retry whole snapshot reads only for transient missing evidence."""
        if not blockers:
            return False
        failures = snapshot.get("read_failure_categories")
        if not isinstance(failures, Mapping) or not failures:
            return False
        categories: list[str] = []
        for value in failures.values():
            if isinstance(value, str):
                categories.append(value)
            elif isinstance(value, (list, tuple, set)):
                categories.extend(str(item) for item in value)
        if not categories:
            return False
        return all(category in READ_RETRYABLE_CATEGORIES
                   for category in categories)

    def _read_fresh_snapshot(
            self, *, read_client: Any | None = None
    ) -> tuple[dict[str, Any], list[str], bool]:
        result: tuple[dict[str, Any], list[str], bool] | None = None
        for attempt in range(READ_RETRY_ATTEMPTS):
            if read_client is not None:
                session = getattr(read_client, "stable_snapshot", None)
                if callable(session):
                    with session():
                        result = self._read_fresh_snapshot_inner(
                            read_client=read_client)
                else:
                    result = self._read_fresh_snapshot_inner(
                        read_client=read_client)
            else:
                result = self._read_fresh_snapshot_inner(read_client=None)
            snapshot, blockers, comm_failure = result
            if attempt >= READ_RETRY_ATTEMPTS - 1 or \
                    not self._snapshot_read_retryable(
                        snapshot, blockers, comm_failure):
                return result
            discard = getattr(read_client, "discard_cached_snapshot", None)
            if callable(discard):
                discard()
            delay = READ_RETRY_BACKOFF_S[min(
                attempt, len(READ_RETRY_BACKOFF_S) - 1)
            ] if READ_RETRY_BACKOFF_S else 0.0
            if delay > 0:
                time.sleep(delay)
        return result  # pragma: no cover - loop always returns

    def _read_fresh_snapshot_inner(
            self, *, read_client: Any | None = None
    ) -> tuple[dict[str, Any], list[str], bool]:
        blockers: list[str] = []
        comm_failure = False
        raw_blocks: dict[str, Any] = {}
        decoded_blocks: dict[str, Any] = {}
        block_response_received_at: dict[str, str] = {}
        read_failure_categories: dict[str, list[str]] = {}
        masks: dict[str, list[int]] = {}
        fault_supported_read_words = 0
        snapshot_generations: set[int] = set()
        on_demand_generations: set[int] = set()
        snapshot_generation_unknown = False
        on_demand_generation_unknown = False

        def note_failure(name: str, category: str) -> None:
            categories = read_failure_categories.setdefault(name, [])
            if category not in categories:
                categories.append(category)

        def note_generation(outcome: Any) -> None:
            nonlocal snapshot_generation_unknown
            nonlocal on_demand_generation_unknown
            generation = getattr(outcome, "snapshot_generation", None)
            source = getattr(outcome, "source", None)
            known = isinstance(generation, int) and \
                not isinstance(generation, bool)
            if source == "local_acquisition_on_demand":
                if known:
                    on_demand_generations.add(generation)
                else:
                    on_demand_generation_unknown = True
                return
            if known:
                snapshot_generations.add(generation)
            elif source == "local_acquisition_snapshot":
                snapshot_generation_unknown = True

        # Masks first: fault blocks may require mask-supported sub-ranges.
        for name, address, count in REQUIRED_MASKS:
            outcome = self._read_single(
                address, count, read_client=read_client,
                max_age_s=self.config.mask_max_age_s)
            note_generation(outcome)
            if not outcome.ok:
                category = str(outcome.category or "read_failed")
                note_failure(name, category)
                is_comm = bool(outcome.retryable_communication_error) or \
                    self._is_communication_read_error(category)
                comm_failure = comm_failure or is_comm
                timestamp_blocker = self._timestamp_failure_blocker(
                    outcome, name)
                blockers.append(
                    timestamp_blocker or
                    f"{'communication_unavailable' if is_comm else 'mask_unavailable'}:{name}")
                continue
            words = outcome.raw_words
            if not mask_words_valid(words) or \
                    not mask_self_bits_set(words, address):
                blockers.append(f"mask_invalid:{name}")
                continue
            masks[name] = list(words)
        if "remote_control_mask" in masks and \
                "energy_storage_mode" in BLOCK_SPECS:
            if not full_block_supported(
                    BLOCK_SPECS["energy_storage_mode"],
                    masks["remote_control_mask"], 0x1100):
                blockers.append("mask_unsupported:energy_storage_mode")
        if "remote3_mask" in masks:
            for block_name in ("passive_schedule", "passive_timeout_action"):
                if not full_block_supported(
                        BLOCK_SPECS[block_name], masks["remote3_mask"], 0x1180):
                    blockers.append(f"mask_unsupported:{block_name}")
        if "bms_system_mask" in masks:
            for block_name in ("bms_realtime", "bms_alarms"):
                if not full_block_supported(
                        BLOCK_SPECS[block_name], masks["bms_system_mask"], 0x9000):
                    blockers.append(f"mask_unsupported:{block_name}")
        if "realtime_sysinfo_mask" in masks and \
                not full_block_supported(
                    BLOCK_SPECS["operating_state"],
                    masks["realtime_sysinfo_mask"], 0x0400):
            blockers.append("mask_unsupported:operating_state")
        if "battery_totals_mask" in masks and not full_block_supported(
                BLOCK_SPECS["battery_current_limits"],
                masks["battery_totals_mask"], 0x0640):
            blockers.append("mask_unsupported:battery_current_limits")

        for name, address, count in REQUIRED_LOCAL_BLOCKS:
            spec = BLOCK_SPECS[name]
            if spec.allow_partial_mask:
                mask_name = spec.mask_name
                mask_words = (masks.get(mask_name)
                              if mask_name is not None else None)
                if mask_words is None:
                    blockers.append(
                        f"fault_coverage_mask_unavailable:{name}")
                    continue
                mask_base = MASK_SPECS[mask_name].address
                runs = supported_runs(spec, mask_words, mask_base)
                if not runs:
                    blockers.append(f"fault_evidence_unavailable:{name}")
                    continue
                if runs != ((address, count),):
                    raw_by_address: dict[str, int] = {}
                    block_ok = True
                    for run_address, run_count in runs:
                        outcome = self._read_single(
                            run_address, run_count, read_client=read_client)
                        note_generation(outcome)
                        if not outcome.ok:
                            category = str(outcome.category or "read_failed")
                            note_failure(name, category)
                            is_comm = bool(
                                outcome.retryable_communication_error) or \
                                self._is_communication_read_error(category)
                            comm_failure = comm_failure or is_comm
                            timestamp_blocker = self._timestamp_failure_blocker(
                                outcome, name)
                            blockers.append(
                                timestamp_blocker or
                                f"{'communication_unavailable' if is_comm else 'evidence_read_failed'}:{name}")
                            block_ok = False
                            if is_comm:
                                break
                            continue
                        words = outcome.raw_words
                        if not isinstance(words, list) or \
                                len(words) != run_count or any(
                                    isinstance(word, bool) or
                                    not isinstance(word, int) or
                                    not 0 <= word <= 0xFFFF
                                    for word in words):
                            blockers.append(f"invalid_evidence:{name}")
                            block_ok = False
                            continue
                        for offset, word in enumerate(words):
                            raw_by_address[str(run_address + offset)] = word
                    unsupported_words = [
                        f"0x{address + offset:04X}"
                        for offset in range(count)
                        if str(address + offset) not in raw_by_address
                    ]
                    metadata = {
                        "supported_word_count": len(raw_by_address),
                        "expected_word_count": count,
                        "unsupported_word_count": len(unsupported_words),
                        "unsupported_words": unsupported_words,
                        "firmware_unsupported_words_absent_by_capability_mask": bool(
                            unsupported_words),
                        "unsupported_words_treated_as_zero": False,
                        "supported_fault_words_complete": bool(block_ok),
                    }
                    fault_supported_read_words += len(raw_by_address)
                    if block_ok:
                        try:
                            decoded = decode_block(spec, raw_by_address)
                        except Exception:
                            blockers.append(f"invalid_evidence:{name}")
                            continue
                        decoded.update(metadata)
                        raw_blocks[name] = dict(raw_by_address)
                        decoded_blocks[name] = decoded
                    elif raw_by_address:
                        # Preserve any active/unknown supported fault bits
                        # observed, but incomplete coverage remains blocked.
                        try:
                            partial_decoded = decode_block(
                                spec, raw_by_address)
                            partial_decoded.update(metadata)
                            decoded_blocks[name] = partial_decoded
                        except Exception:
                            pass
                    continue
            outcome = self._read_single(
                address, count, read_client=read_client)
            note_generation(outcome)
            if not outcome.ok:
                category = str(outcome.category or "read_failed")
                note_failure(name, category)
                is_comm = bool(outcome.retryable_communication_error) or \
                    self._is_communication_read_error(category)
                comm_failure = comm_failure or is_comm
                timestamp_blocker = self._timestamp_failure_blocker(
                    outcome, name)
                blockers.append(
                    timestamp_blocker or
                    f"{'communication_unavailable' if is_comm else 'evidence_read_failed'}:{name}")
                continue
            words = outcome.raw_words
            try:
                decoded = decode_block(spec, words)
            except Exception:
                blockers.append(f"invalid_evidence:{name}")
                continue
            if spec.kind == "fault":
                decoded.update({
                    "supported_word_count": count,
                    "expected_word_count": count,
                    "unsupported_word_count": 0,
                    "unsupported_words": [],
                    "firmware_unsupported_words_absent_by_capability_mask": False,
                    "unsupported_words_treated_as_zero": False,
                    "supported_fault_words_complete": True,
                })
                fault_supported_read_words += count
            raw_blocks[name] = list(words) if isinstance(words, list) else words
            decoded_blocks[name] = decoded
            if isinstance(outcome.response_received_at, str):
                block_response_received_at[name] = outcome.response_received_at

        fault_mask_evidence = self._fault_mask_evidence(
            masks.get("realtime_sysinfo_mask"))
        coverage_policy = build_fault_coverage_policy(
            mask_evidence=fault_mask_evidence,
            read_word_count=fault_supported_read_words,
            firmware_map_applicability_verified=False)
        supported_fault_total = (
            fault_mask_evidence.get("supported_fault_words")
            if isinstance(fault_mask_evidence, Mapping) else None)
        coverage_complete = bool(
            fault_mask_evidence is not None and
            isinstance(supported_fault_total, int) and
            fault_supported_read_words >= 24 and
            fault_supported_read_words >= supported_fault_total)
        if not coverage_complete:
            blockers.append("fault_word_coverage_incomplete")
        fault_coverage = {
            "mask_evidence": (dict(fault_mask_evidence)
                              if isinstance(fault_mask_evidence, Mapping)
                              else None),
            "supported_fault_word_count": supported_fault_total,
            "read_supported_fault_word_count": fault_supported_read_words,
            "expected_map_word_count": 30,
            "minimum_supported_fault_words_required": 24,
            "unsupported_fault_words": (
                list(fault_mask_evidence["unsupported_fault_words"])
                if isinstance(fault_mask_evidence, Mapping) else []),
            "mask_unsupported_words_absent_by_capability_mask": bool(
                fault_mask_evidence),
            "mask_unsupported_words_not_required": bool(
                fault_mask_evidence),
            "unsupported_words_treated_as_zero": False,
            "unsupported_not_proof_of_fault_free": True,
            "mask_supported_words_complete": coverage_complete,
            "coverage_policy": coverage_policy,
            "firmware_map_applicability_unverified": True,
        }
        mode_dec = decoded_blocks.get("energy_storage_mode") or {}
        schedule_dec = decoded_blocks.get("passive_schedule") or {}
        timeout_dec = decoded_blocks.get("passive_timeout_action") or {}
        operating_dec = decoded_blocks.get("operating_state") or {}
        battery_dec = decoded_blocks.get("battery_status") or {}
        bms_dec = decoded_blocks.get("bms_realtime") or {}
        alarms_dec = decoded_blocks.get("bms_alarms") or {}
        version_dec = decoded_blocks.get("bms_version") or {}
        limits_dec = decoded_blocks.get("battery_current_limits") or {}
        raw_version = version_dec.get("raw_version_code")
        fault_count = 0
        for block_name in ("fault_words_1_18", "fault_words_19_30"):
            fault = decoded_blocks.get(block_name) or {}
            fault_count += int(fault.get("active_count", 0))
            fault_count += int(fault.get("unknown_active_count", 0))
        protection = None
        if bms_dec or alarms_dec or version_dec or limits_dec:
            low_temperature = interpret_bms_low_temperature_indication(
                raw_blocks.get("bms_alarms") or alarms_dec.get("alarms_raw"),
                bms_version_raw=raw_version,
                battery_temperature_c=battery_dec.get("temperature_c"))
            protection = {
                "bms_protection_0_raw": bms_dec.get("protection_0_raw"),
                "bms_protection_1_raw": bms_dec.get("protection_1_raw"),
                "bms_protection_nonzero": bms_dec.get("protection_nonzero"),
                "bms_alarms_raw": alarms_dec.get("alarms_raw"),
                "bms_alarms_nonzero": alarms_dec.get("nonzero"),
                "bms_alarm_words": raw_blocks.get("bms_alarms"),
                "bms_version_raw": raw_version,
                "bms_cell_temperature_c": bms_dec.get(
                    "cell_average_temperature_c"),
                "bms_low_temperature_charging": low_temperature,
                "bms_low_temperature_charging_message": (
                    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE
                    if low_temperature["flag_set"] else None),
                "bms_firmware": low_temperature["firmware"],
                "battery_temperature_c": battery_dec.get("temperature_c"),
                "battery_voltage_v": battery_dec.get("voltage_v"),
                "battery_charge_current_limit_a": limits_dec.get(
                    "charge_current_limit_a"),
                "battery_discharge_current_limit_a": limits_dec.get(
                    "discharge_current_limit_a"),
            }
        # Snapshot-backed masks/blocks must all belong to the single pinned
        # snapshot generation.  Partial-mask on-demand reads are explicit
        # fresh reads serialized by the local owner; they may legitimately
        # complete in the same or a later owner cycle while the snapshot
        # session remains pinned.  They still require a known generation that
        # is not older than the pinned snapshot, and all timestamps/freshness
        # checks above remain mandatory.
        snapshot_generation = (
            next(iter(snapshot_generations))
            if len(snapshot_generations) == 1 else None)
        snapshot_evidence_coherent = (
            len(snapshot_generations) <= 1 and
            not snapshot_generation_unknown)
        on_demand_evidence_coherent = (
            not on_demand_generation_unknown and
            (not on_demand_generations or (
                snapshot_generation is not None and
                all(generation >= snapshot_generation
                    for generation in on_demand_generations))))
        evidence_coherent = (
            snapshot_evidence_coherent and on_demand_evidence_coherent)
        if not evidence_coherent:
            blockers.append("evidence_generation_incoherent")
        snapshot = {
            "observed_at": _utc_iso(self.wall_clock),
            "evidence_coherent": evidence_coherent,
            "evidence_generation": (
                snapshot_generation if evidence_coherent else None),
            "evidence_generations": sorted(snapshot_generations),
            "snapshot_generation": snapshot_generation,
            "on_demand_generations": sorted(on_demand_generations),
            "read_failure_categories": dict(read_failure_categories),
            "mode": mode_dec.get("mode"),
            "mode_raw": raw_blocks.get("energy_storage_mode"),
            "gdes_w": schedule_dec.get("gdes_w"),
            "blo_w": schedule_dec.get("blo_w"),
            "bup_w": schedule_dec.get("bup_w"),
            "schedule_raw": raw_blocks.get("passive_schedule"),
            "timeout_s": timeout_dec.get("timeout_s"),
            "timeout_action": timeout_dec.get("timeout_action"),
            "timeout_raw": raw_blocks.get("passive_timeout_action"),
            "operating_state": operating_dec.get("operating_state"),
            "battery": battery_dec or None,
            "protection": protection,
            "fault_count": fault_count,
            "fault_coverage": fault_coverage,
            "masks_valid": len(masks) == len(REQUIRED_MASKS),
            "raw_blocks": raw_blocks,
            "decoded_blocks": decoded_blocks,
            "block_response_received_at": block_response_received_at,
        }
        eligibility = supervised_charging_eligibility(
            snapshot, self._active_profile())
        if isinstance(protection, dict):
            protection["charging_eligibility"] = eligibility
        blockers.extend(eligibility["blockers"])
        if fault_count:
            blockers.append("inverter_fault_present")
        if snapshot["mode"] is None or snapshot["gdes_w"] is None or \
                snapshot["timeout_s"] is None or \
                snapshot["timeout_action"] is None:
            blockers.append("required_configuration_evidence_missing")
        if snapshot["timeout_s"] != 0 or snapshot["timeout_action"] != 0:
            blockers.append("timeout_action_precondition")
        if snapshot["operating_state"] is None:
            blockers.append("operating_state_missing")
        if not battery_dec:
            blockers.append("battery_telemetry_missing")
        return snapshot, list(dict.fromkeys(blockers)), comm_failure

    def _battery_limit_blockers(self, snapshot: Mapping[str, Any],
                                authorization: Mapping[str, Any]) -> list[str]:
        battery = snapshot.get("battery")
        if not isinstance(battery, Mapping):
            return ["battery_telemetry_missing"]
        limits = authorization.get("limits") or {}
        blockers: list[str] = []
        soc = battery.get("soc_pct")
        temp = battery.get("temperature_c")
        if not isinstance(soc, (int, float)) or isinstance(soc, bool):
            blockers.append("battery_soc_missing")
        elif not limits["soc_min_pct"] <= float(soc) <= limits["soc_max_pct"]:
            blockers.append("battery_soc_out_of_bounds")
        if not isinstance(temp, (int, float)) or isinstance(temp, bool):
            blockers.append("battery_temperature_missing")
        elif not limits["battery_temp_min_c"] <= float(temp) <= \
                limits["battery_temp_max_c"]:
            blockers.append("battery_temperature_out_of_bounds")
        power = battery.get("power_w")
        if isinstance(power, (int, float)) and not isinstance(power, bool):
            if float(power) > limits["max_charge_power_w"]:
                blockers.append("battery_charge_power_limit_exceeded")
            if float(power) < -limits["max_discharge_power_w"]:
                blockers.append("battery_discharge_power_limit_exceeded")
        return blockers

    @staticmethod
    def _validate_original_snapshot_dict(original: Any) -> bool:
        if not isinstance(original, Mapping):
            return False
        required = ("mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                    "timeout_action")
        for key in required:
            value = original.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                return False
        if original["mode"] not in (0, 3):
            return False
        if original["timeout_s"] != 0 or original["timeout_action"] != 0:
            return False
        if original["blo_w"] > original["bup_w"]:
            return False
        if not -2147483648 <= original["gdes_w"] <= 2147483647 or \
                not -2147483648 <= original["blo_w"] <= 2147483647 or \
                not -2147483648 <= original["bup_w"] <= 2147483647:
            return False
        return True

    def _normalize_external_original(self, payload: Mapping[str, Any]
                                     ) -> dict[str, Any] | None:
        raw = payload.get("original_snapshot")
        if raw is None:
            return None
        if not isinstance(raw, Mapping):
            raise ValueError("original_snapshot must be an object")
        values = raw.get("original") if isinstance(raw.get("original"), Mapping) else raw
        original = {}
        for key in ("mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                    "timeout_action"):
            value = values.get(key)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"original_snapshot.{key} must be an integer")
            original[key] = value
        if not self._validate_original_snapshot_dict(original):
            raise ValueError("original_snapshot is outside reviewed restoration scope")
        raw_words = values.get("raw_words")
        if not isinstance(raw_words, Mapping):
            raw_words = {}
        schedule_words = raw_words.get("schedule")
        if not isinstance(schedule_words, list) or len(schedule_words) != 6:
            schedule_words = encode_schedule(original)
        timeout_words = raw_words.get("timeout")
        if not isinstance(timeout_words, list) or len(timeout_words) != 2:
            timeout_words = [original["timeout_s"], original["timeout_action"]]
        mode_words = raw_words.get("mode")
        if not isinstance(mode_words, list) or len(mode_words) != 1:
            mode_words = [original["mode"]]
        return {
            **original,
            "raw_words": {
                "mode": list(mode_words),
                "schedule": list(schedule_words),
                "timeout": list(timeout_words),
            },
            "source": str(values.get("source") or "transferred_manual_snapshot"),
        }

    def _snapshot_original_from_read(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        original = {
            "mode": snapshot["mode"],
            "gdes_w": snapshot["gdes_w"],
            "blo_w": snapshot["blo_w"],
            "bup_w": snapshot["bup_w"],
            "timeout_s": snapshot["timeout_s"],
            "timeout_action": snapshot["timeout_action"],
            "raw_words": {
                "mode": list(snapshot.get("mode_raw") or []),
                "schedule": list(snapshot.get("schedule_raw") or []),
                "timeout": list(snapshot.get("timeout_raw") or []),
            },
            "operating_state": snapshot.get("operating_state"),
            "source": "fresh_direct_gateway_readback_before_first_autonomous_write",
        }
        if not self._validate_original_snapshot_dict(original):
            raise ValueError("current settings are outside reviewed restoration scope")
        return original

    def _persist_original(self, original: Mapping[str, Any], *, source: str
                          ) -> dict[str, Any]:
        record = self.original_store.save(
            original, captured_at=_utc_iso(self.wall_clock), source=source)
        self._original = record
        self._original_error = None
        self._state["original_snapshot_digest"] = record["capture_sha256"]
        self._state["restoration_required"] = True
        self._state["restoration_verified"] = False
        self._emit("autonomous_original_snapshot_persisted", "info", {
            "capture_sha256": record["capture_sha256"],
            "source": source,
            "original": dict(record["original"]),
            "restoration_obligation_preserved": True,
            "physical_transmission": False,
        })
        return record

    def _gateway_ownership_supported(self) -> bool:
        return callable(getattr(
            self._writer, "acquire_command_ownership", None)) and callable(
                getattr(self._writer, "release_command_ownership", None))

    @staticmethod
    def _gateway_lease_summary(lease: Mapping[str, Any] | None
                               ) -> dict[str, Any] | None:
        if not isinstance(lease, Mapping):
            return None
        return {
            key: lease.get(key) for key in (
                "lease_id", "channel", "slave_id", "device_id", "firmware",
                "protocol_version", "mode", "owner_id", "ttl_s",
                "acquired_at", "renewed_at", "remaining_s")
        }

    @staticmethod
    def _local_lease_summary(result: Mapping[str, Any] | None
                             ) -> dict[str, Any] | None:
        if not isinstance(result, Mapping):
            return None
        ownership = result.get("ownership")
        lease = (ownership.get("lease")
                 if isinstance(ownership, Mapping) else None)
        if not isinstance(lease, Mapping):
            return None
        return {
            key: lease.get(key) for key in (
                "lease_id", "mode", "owner_id", "acquired_at", "renewed_at",
                "expires_at", "ttl_s")
        }

    def _ownership_acquire(self, *, generation: int, reason: str) -> dict[str, Any]:
        if self._ownership is None:
            self._ownership = LocalOwnershipAdapter(self.config)
        owner_id = f"ems-autonomous:{self.config.device_id}:{generation}"
        result = self._ownership.acquire(
            owner_id, ttl_s=self.execution_config.ownership_ttl_s,
            reason=reason)
        gateway_lease = None
        if self._gateway_ownership_supported():
            try:
                gateway_envelope = self._writer.acquire_command_ownership(
                    owner_id,
                    ttl_s=self.execution_config.ownership_ttl_s,
                    reason=reason)
                gateway_lease = self._gateway_lease_summary(
                    gateway_envelope.get("ownership"))
            except Exception:
                try:
                    self._ownership.release(owner_id)
                except Exception:
                    pass
                raise
        self._state["owner_id"] = owner_id
        self._state["ownership_held"] = True
        self._state["ownership_acquired_at"] = _utc_iso(self.wall_clock)
        self._state["local_ownership_lease"] = \
            self._local_lease_summary(result)
        self._state["gateway_ownership"] = gateway_lease
        self._state["ownership_last_error"] = None
        self._mark_ownership_renewal()
        self._emit("autonomous_ownership_acquired", "info", {
            "owner_id": owner_id, "mode": AUTONOMOUS_OWNERSHIP_MODE,
            "reason": reason, "lease": result,
            "gateway_lease": gateway_lease,
            "gateway_command_ownership_enforced": bool(
                self._gateway_ownership_supported()),
            "write_authority": False,
        })
        return result

    def _ownership_renew(self, reason: str) -> dict[str, Any]:
        owner_id = self._state.get("owner_id")
        if not owner_id or not self._state.get("ownership_held"):
            raise AutonomousAuthorizationError(
                "autonomous ownership lease is not held",
                category="ownership_conflict")
        if self._ownership is None:
            self._ownership = LocalOwnershipAdapter(self.config)
        result = self._ownership.acquire(
            owner_id, ttl_s=float(self.execution_config.ownership_ttl_s),
            reason=reason)
        self._state["local_ownership_lease"] = \
            self._local_lease_summary(result)
        if self._gateway_ownership_supported():
            renew = getattr(self._writer, "renew_command_ownership", None)
            if callable(renew):
                gateway_envelope = renew(
                    owner_id,
                    ttl_s=self.execution_config.ownership_ttl_s,
                    reason=reason)
            else:
                gateway_envelope = self._writer.acquire_command_ownership(
                    owner_id,
                    ttl_s=self.execution_config.ownership_ttl_s,
                    reason=reason)
            self._state["gateway_ownership"] = self._gateway_lease_summary(
                gateway_envelope.get("ownership"))
        self._state["ownership_held"] = True
        self._state["ownership_last_error"] = None
        self._mark_ownership_renewal()
        return result

    def _ownership_lease_valid_for_active(self) -> tuple[bool, str | None]:
        owner_id = self._state.get("owner_id")
        if not owner_id or not self._state.get("ownership_held"):
            return False, "ownership_not_held"
        if self._gateway_ownership_supported():
            lease = self._state.get("gateway_ownership")
            if not isinstance(lease, Mapping) or not lease.get("lease_id") or \
                    lease.get("owner_id") != owner_id:
                return False, "gateway_command_ownership_missing"
        return True, None

    def _ownership_release(self, reason: str, *, best_effort: bool = False
                           ) -> bool:
        owner_id = self._state.get("owner_id")
        if not owner_id or not self._state.get("ownership_held"):
            return True
        if self._ownership is None:
            self._ownership = LocalOwnershipAdapter(self.config)
        if self._gateway_ownership_supported() and \
                self._state.get("gateway_ownership"):
            try:
                self._writer.release_command_ownership(reason=reason)
            except Exception as exc:
                category = str(getattr(exc, "category", "") or "")
                # If the gateway lease is already expired/revoked/missing or
                # belongs to another owner after expiry, our command authority
                # is already gone; allow the local reservation to be released
                # so an explicit manual handover is not left blocked. Generic
                # transport/release failures still keep ownership intact.
                if category not in (
                        "command_ownership_missing",
                        "command_ownership_revoked",
                        "command_ownership_expired",
                        "command_ownership_mismatch"):
                    self._state["ownership_last_error"] = (
                        f"{type(exc).__name__}: {exc}"[:300])
                    self._emit("autonomous_ownership_release_failed",
                               "warning", {
                        "owner_id": owner_id,
                        "scope": "gateway_command_ownership",
                        "error": self._state["ownership_last_error"],
                    })
                    return False
                self._emit("autonomous_gateway_ownership_already_lost",
                           "warning", {
                    "owner_id": owner_id, "category": category,
                    "reason": reason,
                })
            self._state["gateway_ownership"] = None
            self._state["gateway_ownership_released_at"] = _utc_iso(
                self.wall_clock)
        try:
            self._ownership.release(owner_id)
        except Exception as exc:
            self._state["ownership_last_error"] = (
                f"{type(exc).__name__}: {exc}"[:300])
            self._emit("autonomous_ownership_release_failed", "warning", {
                "owner_id": owner_id, "error": self._state["ownership_last_error"],
            })
            if best_effort:
                return False
            return False
        self._state["ownership_held"] = False
        self._state["local_ownership_lease"] = None
        self._state["verified_ownership_continuity"] = None
        self._state["ownership_released_at"] = _utc_iso(self.wall_clock)
        self._emit("autonomous_ownership_released", "info", {
            "owner_id": owner_id, "reason": reason,
        })
        return True

    def _authorization_scope(self, authorization: Mapping[str, Any],
                             register_address: int) -> dict[str, Any] | None:
        for scope in authorization.get("scopes", []):
            if scope.get("register_address") == register_address:
                return scope
        return None

    @staticmethod
    def _authorization_max_commands(
            authorization: Mapping[str, Any]) -> int | None:
        limit = authorization.get("max_commands")
        if isinstance(limit, int) and not isinstance(limit, bool):
            return int(limit)
        return None

    def _authorization_used_commands(
            self, authorization: Mapping[str, Any]) -> int:
        digest = authorization.get("authorization_sha256")
        if digest != self._state.get("authorization_sha256"):
            return 0
        try:
            return max(0, int(
                self._state.get("authorization_write_count", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def _revalidate_command_authorization(
            self, authorization: Mapping[str, Any], *,
            restoration: bool) -> dict[str, Any]:
        passed_sha = authorization.get("authorization_sha256")
        try:
            fresh = self._ensure_authorization()
        except AutonomousAuthorizationError as exc:
            stored = self._state.get("supervised_restoration_authorization")
            if restoration and self._is_supervised_session() and \
                    isinstance(stored, Mapping) and \
                    stored.get("mode") == EXECUTION_MODE_SUPERVISED and \
                    stored.get("authorization_sha256") == passed_sha and \
                    exc.category in ("authorization_expired",
                                     "authorization_missing"):
                return dict(authorization)
            raise CommandTransactionError(
                str(exc), category=exc.category,
                blockers=exc.blockers or [exc.category]) from exc
        if passed_sha and fresh.get("authorization_sha256") != passed_sha:
            raise CommandTransactionError(
                "Authorization changed before command dispatch",
                category="authorization_changed",
                blockers=["authorization_changed"])
        return fresh

    def _begin_command_transaction(
            self, authorization: Mapping[str, Any], *,
            register_address: int, words: list[int],
            desired: Mapping[str, Any] | None,
            restoration_target: Mapping[str, Any] | None,
            restoration_write: bool = False
    ) -> dict[str, Any]:
        if self._state_corrupt:
            raise CommandTransactionError(
                "Persisted execution state is corrupt; physical operations are blocked",
                category="execution_state_corrupt",
                blockers=["execution_state_corrupt", "recovery_required"])
        if self._persist_failed:
            raise CommandTransactionError(
                "Safety-critical execution state persistence failed; command "
                "dispatch is blocked",
                category="state_persistence_failed",
                blockers=["state_persistence_failed"])
        owner_id = self._state.get("owner_id")
        if not self._state.get("ownership_held") or not owner_id:
            raise CommandTransactionError(
                "Autonomous ownership is not held",
                category="command_ownership_required")
        if self._writer is None or self._ownership is None:
            self._ensure_clients(authorization)
        pause = getattr(self._ownership, "pause_for_command", None)
        resume = getattr(self._ownership, "resume_after_command", None)
        paused = False
        transaction: dict[str, Any] = {
            "owner_id": owner_id, "paused": False,
            "register_address": register_address,
        }
        if callable(pause):
            try:
                status = pause(
                    owner_id,
                    ttl_s=float(self.execution_config.ownership_ttl_s),
                    reason=(f"Protected autonomous command "
                            f"0x{register_address:04X}"),
                    wait_timeout_s=3.0)
            except Exception as exc:
                category = str(
                    getattr(exc, "category", None) or
                    "command_transaction_reservation_failed")
                raise CommandTransactionError(
                    f"Could not reserve exclusive acquisition for command: {exc}",
                    category="command_transaction_reservation_failed",
                    blockers=[category]) from exc
            paused = True
            transaction["paused"] = True
            self._mark_ownership_renewal()
            ownership_status = (status.get("ownership")
                                if isinstance(status, Mapping) else None)
            handover = (ownership_status.get("handover")
                        if isinstance(ownership_status, Mapping) else None)
            lease = (ownership_status.get("lease")
                     if isinstance(ownership_status, Mapping) else None)
            if isinstance(handover, Mapping) and \
                    handover.get("local_acquisition_yielded") is not True:
                self._end_command_transaction(
                    transaction, reason="reservation_not_yielded")
                raise CommandTransactionError(
                    "Local acquisition did not yield for command transaction",
                    category="command_transaction_reservation_failed",
                    blockers=["local_acquisition_not_yielded"])
            if isinstance(lease, Mapping) and \
                    lease.get("mode") != "manual_control":
                self._end_command_transaction(
                    transaction, reason="reservation_lease_mode_mismatch")
                raise CommandTransactionError(
                    "Command transaction did not acquire the pause lease",
                    category="command_transaction_reservation_failed",
                    blockers=["pause_lease_mode_mismatch"])
        self._command_transaction_active = True
        self._transaction_snapshot = transaction
        try:
            # The protected transaction reads through the direct gateway
            # client after local acquisition is paused.  Drop any idle cached
            # keep-alive socket first: the gateway may have closed it while
            # the controller was monitoring, and a stale first read would
            # otherwise make realtime_sysinfo_mask/fault coverage unavailable
            # even though the next read would reconnect.  This is a local
            # socket reset before the single bounded preflight, not a retry or
            # a protection bypass.
            transaction_read_client = self._default_transaction_read_client()
            reset_connection = getattr(transaction_read_client,
                                       "reset_connection", None)
            if callable(reset_connection):
                reset_connection()
            # Revalidate independent gateway command ownership immediately
            # before the protected dispatch.
            if self._gateway_ownership_supported():
                renew = getattr(self._writer, "renew_command_ownership", None)
                if not callable(renew):
                    raise CommandTransactionError(
                        "Gateway command ownership cannot be revalidated",
                        category="command_ownership_required",
                        blockers=["command_ownership_required"])
                envelope = renew(
                    owner_id,
                    ttl_s=float(self.execution_config.ownership_ttl_s),
                    reason=(f"Protected autonomous command "
                            f"0x{register_address:04X}"))
                lease = (envelope.get("ownership")
                         if isinstance(envelope, Mapping) else None)
                self._state["gateway_ownership"] = \
                    self._gateway_lease_summary(lease)
                self._mark_ownership_renewal()
            effective_authorization = self._revalidate_command_authorization(
                authorization,
                restoration=(restoration_target is not None or
                             restoration_write))
            scope = self._authorization_scope(
                effective_authorization, register_address)
            if scope is None or not _scope_words_valid(scope, list(words)):
                raise CommandTransactionError(
                    "Autonomous command is outside the reviewed scope/bounds",
                    category="command_scope_or_value_rejected",
                    blockers=["command_scope_or_value_rejected"])
            snapshot, read_blockers, _comm_failure = \
                self._read_fresh_snapshot()
            desired_effective = (dict(desired) if desired is not None
                                 else self._current_desired())
            blockers = self._preflight(
                snapshot, read_blockers, effective_authorization,
                desired_effective, restoration_target=restoration_target)
            if blockers:
                raise CommandTransactionError(
                    "Fresh preflight blocked protected command dispatch",
                    category="command_transaction_preflight_blocked",
                    blockers=blockers)
            transaction["authorization"] = effective_authorization
            transaction["snapshot"] = snapshot
            self._emit("autonomous_command_transaction_reserved", "info", {
                "owner_id": owner_id,
                "register_address": register_address,
                "register_hex": f"0x{register_address:04X}",
                "local_acquisition_paused": paused,
                "in_flight_acquisition_drained": paused,
                "ownership_revalidated": True,
                "authorization_revalidated": True,
                "fresh_preflight_ok": True,
                "no_automatic_retry": True,
                "physical_transmission": False,
            })
            return transaction
        except Exception as exc:
            self._end_command_transaction(
                transaction, reason="command_transaction_blocked")
            if isinstance(exc, CommandTransactionError):
                raise
            category = str(
                getattr(exc, "category", None) or
                "command_transaction_failed")
            raise CommandTransactionError(
                f"Command transaction reservation failed: {exc}",
                category=category, blockers=[category]) from exc

    def _end_command_transaction(self, transaction: Mapping[str, Any], *,
                                 reason: str) -> bool:
        owner_id = transaction.get("owner_id")
        paused = bool(transaction.get("paused"))
        resumed = True
        error_category: str | None = None
        resume = getattr(self._ownership, "resume_after_command", None)
        if paused and callable(resume):
            try:
                resume(
                    owner_id,
                    ttl_s=float(self.execution_config.ownership_ttl_s),
                    reason=f"Resume acquisition after {reason}")
                self._mark_ownership_renewal()
            except Exception as exc:
                resumed = False
                error_category = str(
                    getattr(exc, "category", None) or
                    f"{type(exc).__name__}: {exc}"[:300])
                self._state["ownership_last_error"] = error_category
        self._command_transaction_active = False
        self._transaction_snapshot = None
        self._emit("autonomous_command_transaction_released",
                   "info" if resumed else "error", {
            "owner_id": owner_id,
            "reason": reason,
            "local_acquisition_paused": paused,
            "local_acquisition_resumed": resumed,
            "error_category": error_category,
            "no_automatic_retry": True,
            "physical_transmission": False,
        })
        return resumed

    @staticmethod
    def _profile_write_steps(current: Mapping[str, Any],
                             desired: Mapping[str, Any]) -> int:
        steps = 0
        if current.get("mode") != desired.get("mode"):
            steps += 1
        if any(current.get(key) != desired.get(key)
               for key in ("gdes_w", "blo_w", "bup_w")):
            steps += 1
        return steps

    def _restoration_write_reserve_from(
            self, original_record: Mapping[str, Any] | None,
            desired: Mapping[str, Any] | None, *,
            restoration_required: bool,
            active_profile: Mapping[str, Any] | None) -> int:
        configured_min = getattr(
            self.execution_config, "restoration_write_reserve", None)
        if isinstance(configured_min, bool) or not isinstance(configured_min, int) \
                or configured_min < 1:
            configured_min = None

        def reserve_at_least(value: int) -> int:
            return max(value, configured_min) if configured_min is not None else value

        original_doc = (original_record
                        if isinstance(original_record, Mapping) else None)
        original = (original_doc.get("original")
                    if isinstance(original_doc, Mapping) else None)
        if not isinstance(original, Mapping) or \
                not self._validate_original_snapshot_dict(original):
            return reserve_at_least(MAX_RESTORATION_WRITE_STEPS)
        try:
            # A draft cannot free a live restoration slot. Protect both
            # the existing obligation and the proposed post-write state.
            targets = [desired] if desired is not None else []
            if restoration_required or not targets:
                if active_profile is not None:
                    targets.append(active_profile)
                elif not targets:
                    return reserve_at_least(MAX_RESTORATION_WRITE_STEPS)
            computed = max(len(self._restoration_steps(target, original))
                           for target in targets)
            return reserve_at_least(computed)
        except Exception:
            # Restoration planning must remain fail-closed without breaking
            # status publication when synthetic/planner errors occur.
            return reserve_at_least(MAX_RESTORATION_WRITE_STEPS)

    def _restoration_write_reserve(
            self, desired: Mapping[str, Any] | None = None) -> int:
        """Guaranteed write slots retained for the captured restore plan.

        Normal commands may use only the budget above this reserve; explicit
        Stop & Restore writes may consume the reserved slots.
        """
        original_doc = (self._original
                        if isinstance(self._original, Mapping) else None)
        return self._restoration_write_reserve_from(
            original_doc, desired,
            restoration_required=bool(
                self._state.get("restoration_required")),
            active_profile=self._stored_active_profile())

    def _write_history_in_window(self) -> list[str]:
        window = max(0.0, float(getattr(self.execution_config, "write_window_s", 3600.0)))
        now = self.wall_clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_epoch = now.astimezone(timezone.utc).timestamp()
        kept: list[str] = []
        for raw in self._write_history:
            try:
                stamp = datetime.fromisoformat(
                    str(raw).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                age = now_epoch - stamp.astimezone(timezone.utc).timestamp()
            except ValueError:
                continue
            if -1.0 <= age <= window:
                kept.append(str(raw))
        self._write_history = kept
        return list(kept)

    def _write_cooldown_remaining_s(self) -> float:
        cooldown = max(0.0, float(
            getattr(self.execution_config, "write_cooldown_s", 0.0)))
        if cooldown <= 0:
            return 0.0
        if self._last_write_at is None:
            return 0.0
        now = self.wall_clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_epoch = now.astimezone(timezone.utc).timestamp()
        try:
            stamp = datetime.fromisoformat(
                str(self._last_write_at).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            elapsed = now_epoch - stamp.astimezone(timezone.utc).timestamp()
        except (ValueError, OverflowError):
            return cooldown
        if elapsed < 0:
            # Invalid future persisted timestamp keeps the cooldown active.
            return cooldown
        return max(0.0, cooldown - elapsed)

    def _write_management_status(
            self, desired: Mapping[str, Any] | None = None) -> dict[str, Any]:
        mode = getattr(self.execution_config, "write_management_mode", "per_boot_legacy")
        max_writes = int(self.execution_config.max_writes_per_boot)
        reserve = self._restoration_write_reserve(desired)
        window_s = float(getattr(self.execution_config, "write_window_s", 3600.0))
        max_normal = int(getattr(self.execution_config, "max_normal_writes_per_window", 60))
        history = self._write_history_in_window()
        in_window = len(history)
        if mode == "per_boot_legacy":
            headroom = max(0, max_writes - self._write_count_boot - reserve)
            next_available_at = None
        else:
            headroom = max(0, max_normal - in_window)
            next_available_at = None
            if history and headroom == 0:
                try:
                    stamps = []
                    for raw in history:
                        stamp = datetime.fromisoformat(
                            str(raw).replace("Z", "+00:00"))
                        if stamp.tzinfo is None:
                            stamp = stamp.replace(tzinfo=timezone.utc)
                        stamps.append(stamp.astimezone(timezone.utc))
                    next_available_at = (
                        min(stamps).timestamp() + window_s)
                    next_available_at = datetime.fromtimestamp(
                        next_available_at, timezone.utc).isoformat()
                except (ValueError, OverflowError):
                    next_available_at = None
        return {
            "mode": mode,
            "window_s": window_s,
            "max_normal_writes_per_window": max_normal,
            "normal_writes_in_window": in_window,
            "normal_write_headroom": headroom,
            "next_headroom_at": next_available_at,
            "restoration_write_reserve": reserve,
            "restoration_writes_bypass_normal_window": (
                mode == "rolling_window"),
            "legacy_max_writes_per_boot": max_writes,
            "write_count_boot": self._write_count_boot,
            "write_cooldown_s": self.execution_config.write_cooldown_s,
            "write_cooldown_remaining_s": round(
                self._write_cooldown_remaining_s(), 3),
        }

    def _normal_write_budget_blocker(
            self, needed: int = 1,
            desired: Mapping[str, Any] | None = None,
            *, reserve: int | None = None) -> dict[str, Any] | None:
        mode = getattr(self.execution_config, "write_management_mode",
                       "per_boot_legacy")
        max_writes = int(self.execution_config.max_writes_per_boot)
        if mode == "per_boot_legacy":
            if reserve is None:
                reserve = self._restoration_write_reserve(desired)
            if self._write_count_boot + needed + reserve > max_writes:
                return {
                    "error_category":
                        "write_budget_reserved_for_restoration",
                    "physical_transmission": False,
                    "message": (
                        "Per-boot autonomous write budget cannot perform "
                        f"{needed} normal write(s) while preserving the "
                        f"guaranteed {reserve}-write restoration reserve "
                        f"({self._write_count_boot}/{max_writes} used); "
                        "no write sent"),
                }
            return None
        history = self._write_history_in_window()
        max_normal = int(
            getattr(self.execution_config, "max_normal_writes_per_window", 60))
        if len(history) + needed > max_normal:
            return {
                "error_category": "write_rate_window_exceeded",
                "physical_transmission": False,
                "retry_later": True,
                "message": (
                    f"Normal write rate window allows {max_normal} write(s) "
                    f"per {getattr(self.execution_config, "write_window_s", 3600.0):g} s; "
                    f"{len(history)} already used and {needed} requested; "
                    "restoration remains available; no write sent"),
            }
        return None

    def _prewrite_plan_blocker(
            self, authorization: Mapping[str, Any],
            desired: Mapping[str, Any], snapshot: Mapping[str, Any],
            original_record: Mapping[str, Any] | None
            ) -> dict[str, Any] | None:
        """Validate a change-only activation plan before any durable change.

        The caller may pass a prospective original-snapshot record so a
        deterministic budget/authorization/scope refusal can be reported
        without capturing a new obligation or entering FAULT.
        """
        current = dict(snapshot)
        timeout_ok = current.get("timeout_s") == 0 and \
            current.get("timeout_action") == 0
        if not timeout_ok:
            return {
                "error_category": "timeout_action_precondition",
                "physical_transmission": False,
                "message": "Stored Passive timeout/action is not 0/0; no write sent",
            }
        needed = self._profile_write_steps(current, desired)
        if not needed:
            return None
        reserve = self._restoration_write_reserve_from(
            original_record, desired, restoration_required=True,
            active_profile=self._stored_active_profile())
        budget_blocker = self._normal_write_budget_blocker(
            needed, desired, reserve=reserve)
        if budget_blocker is not None:
            return budget_blocker
        authorization_limit = self._authorization_max_commands(authorization)
        if authorization_limit is not None:
            authorization_used = self._authorization_used_commands(authorization)
            if authorization_used >= authorization_limit:
                return {
                    "error_category": "authorization_command_limit_exhausted",
                    "physical_transmission": False,
                    "message": (
                        "Authorization command limit is exhausted; no write sent"),
                }
            if authorization_used + needed + reserve > authorization_limit:
                return {
                    "error_category": (
                        "authorization_command_limit_reserved_for_restoration"),
                    "physical_transmission": False,
                    "message": (
                        "Authorization command limit cannot perform "
                        f"{needed} normal write(s) while preserving the "
                        "guaranteed "
                        f"{reserve}-command restoration reserve "
                        f"({authorization_used}/{authorization_limit} used); "
                        "no write sent"),
                }
        original = (original_record.get("original")
                    if isinstance(original_record, Mapping) else None)
        if not self._validate_original_snapshot_dict(original):
            return {
                "error_category": "restoration_snapshot_invalid",
                "physical_transmission": False,
                "message": "Cannot validate the restoration plan before activation",
            }
        if original["mode"] not in authorization.get(
                "restoration_allowed_modes", []):
            return {
                "error_category": "restoration_mode_not_authorized",
                "physical_transmission": False,
                "message": "Original mode is outside restoration authorization",
            }
        for direction, steps in (
                ("activation", self._restoration_steps(current, desired)),
                ("restoration", self._restoration_steps(desired, original))):
            for step in steps:
                scope = self._authorization_scope(
                    authorization, step["address"])
                if scope is None or not _scope_words_valid(
                        scope, step["words"]):
                    return {
                        "error_category": "command_scope_or_value_rejected",
                        "physical_transmission": False,
                        "message": (f"{direction} step {step['kind']} outside "
                                    "authorized scope. No write sent."),
                    }
        return None

    def _write_words(self, authorization: Mapping[str, Any], register_address: int,
                     words: list[int], *, pre_write_words: list[int] | None,
                     desired: Mapping[str, Any] | None = None,
                     restoration_target: Mapping[str, Any] | None = None,
                     request_id: str | None = None,
                     enforce_cooldown: bool = False,
                     restoration_write: bool = False) -> dict[str, Any]:
        if self._state_corrupt:
            return {
                "request_status": "failure",
                "error_category": "execution_state_corrupt",
                "message": "Persisted execution state is corrupt; no write sent",
                "physical_transmission": False,
                "outcome_unknown": False,
            }
        if self._persist_failed:
            return {
                "request_status": "failure",
                "error_category": "state_persistence_failed",
                "message": "Safety-critical state persistence failed; no write sent",
                "physical_transmission": False,
                "outcome_unknown": False,
            }
        if self._inflight_write is not None:
            return {
                "request_status": "failure",
                "error_category": "inflight_write_present",
                "message": "A durable inflight write marker is already present; no new write sent",
                "physical_transmission": False,
                "outcome_unknown": False,
            }
        scope = self._authorization_scope(authorization, register_address)
        if scope is None or not _scope_words_valid(scope, list(words)):
            return {
                "request_status": "failure",
                "error_category": "command_scope_or_value_rejected",
                "message": "Autonomous command is outside the reviewed scope/bounds",
                "physical_transmission": False,
            }
        max_writes = int(self.execution_config.max_writes_per_boot)
        restore_reserve: int | None = None
        if restoration_target is None and not restoration_write:
            budget_blocker = self._normal_write_budget_blocker(1, desired)
            if budget_blocker is not None:
                return {
                    "request_status": "failure",
                    **budget_blocker,
                }
            restore_reserve = self._restoration_write_reserve(desired)
        elif getattr(self.execution_config, "write_management_mode", "per_boot_legacy") == "per_boot_legacy" \
                and self._write_count_boot >= max_writes:
            return {
                "request_status": "failure",
                "error_category": "write_budget_exhausted",
                "message": "Per-boot autonomous write budget is exhausted",
                "physical_transmission": False,
            }
        authorization_digest = authorization.get("authorization_sha256")
        if authorization_digest != self._state.get("authorization_sha256"):
            self._state["authorization_sha256"] = authorization_digest
            self._state["authorization_write_count"] = 0
        authorization_limit = self._authorization_max_commands(authorization)
        if authorization_limit is not None:
            authorization_used = int(
                self._state.get("authorization_write_count", 0))
            if authorization_used >= authorization_limit:
                return {
                    "request_status": "failure",
                    "error_category": "authorization_command_limit_exhausted",
                    "message": ("Authorization command limit is exhausted; "
                                "no further write is permitted"),
                    "physical_transmission": False,
                }
            if restoration_target is None and not restoration_write:
                if restore_reserve is None:
                    restore_reserve = self._restoration_write_reserve(desired)
                if authorization_used + 1 + restore_reserve > \
                        authorization_limit:
                    return {
                        "request_status": "failure",
                        "error_category": (
                            "authorization_command_limit_reserved_for_"
                            "restoration"),
                        "message": (
                            "Authorization command limit reserves "
                            f"{restore_reserve} command(s) for restoration; "
                            "normal write refused"),
                        "physical_transmission": False,
                    }
        if enforce_cooldown and self._last_write_mono is not None and \
                self.clock() - self._last_write_mono < \
                self.execution_config.write_cooldown_s:
            return {
                "request_status": "failure",
                "error_category": "write_cooldown_active",
                "message": "Autonomous write cooldown is still active",
                "physical_transmission": False,
                "retry_later": True,
            }
        if self._writer is None:
            self._writer = AutonomousGatewayWriteClient(
                self.config, authorization)
        request_id = request_id or str(uuid.uuid4())
        nonce = str(uuid.uuid4())
        try:
            transaction = self._begin_command_transaction(
                authorization, register_address=register_address,
                words=list(words), desired=desired,
                restoration_target=restoration_target,
                restoration_write=restoration_write)
        except CommandTransactionError as exc:
            self._emit("autonomous_command_transaction_blocked", "warning", {
                "register_address": register_address,
                "register_hex": f"0x{register_address:04X}",
                "error_category": exc.category,
                "blockers": list(exc.blockers),
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return {
                "request_status": "failure",
                "error_category": exc.category,
                "message": str(exc),
                "blockers": list(exc.blockers),
                "physical_transmission": False,
                "outcome_unknown": False,
            }
        try:
            self._refresh_writer_authorization(transaction["authorization"])
            return self._dispatch_command_words(
                transaction["authorization"], register_address, words,
                pre_write_words=pre_write_words, request_id=request_id,
                nonce=nonce,
                track_normal_window=(
                    restoration_target is None and not restoration_write))
        finally:
            self._end_command_transaction(
                transaction,
                reason=f"command_0x{register_address:04X}_complete")

    def _dispatch_command_words(
            self, authorization: Mapping[str, Any], register_address: int,
            words: list[int], *, pre_write_words: list[int] | None,
            request_id: str, nonce: str,
            track_normal_window: bool = True) -> dict[str, Any]:
        marker = {
            "register_address": register_address,
            "register_hex": f"0x{register_address:04X}",
            "register_width": len(words),
            "expected_words": list(words),
            "pre_write_words": (list(pre_write_words)
                                if pre_write_words is not None else None),
            "request_id": request_id,
            "nonce": nonce,
            "phase": "pre_dispatch",
            "created_at": _utc_iso(self.wall_clock),
            "authorization_sha256": authorization.get("authorization_sha256"),
            "no_automatic_retry": True,
        }
        # Durable pre-dispatch marker: a crash before/after dispatch or before
        # final verified state persistence always recovers conservatively into
        # unresolved_write/recovery_required (never blind retry).
        self._inflight_write = marker
        if not self._persist():
            self._inflight_write = None
            return {
                "request_status": "failure",
                "error_category": "state_persistence_failed",
                "message": (
                    "Could not durably persist the pre-dispatch inflight write "
                    "marker; no command was sent"),
                "physical_transmission": False,
                "outcome_unknown": False,
                "no_automatic_retry": True,
                "persistence_failed": True,
            }
        try:
            result = self._writer.write_words(
                register_address, list(words), request_id=request_id,
                nonce=nonce)
        except Exception as exc:
            result = {
                "request_status": "failure",
                "error_category": "write_outcome_unknown",
                "error_message": f"{type(exc).__name__}: {exc}",
                "physical_transmission": True,
                "outcome_unknown": True,
                "write_acknowledged": True,
            }
        if isinstance(result, Mapping):
            self._inflight_write["phase"] = "writer_result_received"
        self._write_count_boot += 1
        if track_normal_window:
            self._write_history.append(_utc_iso(self.wall_clock))
            self._write_history = [
                stamp for stamp in self._write_history_in_window()]
        self._state["authorization_write_count"] = (
            int(self._state.get("authorization_write_count", 0)) + 1)
        self._last_write_mono = self.clock()
        self._last_write_at = _utc_iso(self.wall_clock)
        if not isinstance(result, Mapping):
            result = {
                "request_status": "failure",
                "error_category": "invalid_response",
                "error_message": "Autonomous writer returned invalid result",
                "physical_transmission": True,
                "outcome_unknown": True,
                "write_acknowledged": True,
            }
        success = (result.get("request_status") == "success" and
                   result.get("words") == list(words) if "words" in result else
                   result.get("request_status") == "success")
        acknowledged = bool(result.get("write_acknowledged") is True)
        transmitted = result.get("physical_transmission")
        outcome_unknown = bool(
            result.get("outcome_unknown") or
            (result.get("request_status") != "success" and
             (acknowledged or transmitted is True)))
        if success:
            readback = result.get("readback_raw_words")
            if not isinstance(readback, list) or readback != list(words):
                self._register_unresolved_write(
                    register_address, words, pre_write_words, request_id,
                    "readback_mismatch",
                    "Immediate gateway readback does not match written words",
                    transmission=dict(result))
                return {
                    "request_status": "failure",
                    "error_category": "readback_mismatch",
                    "message": "Immediate readback did not match the written value; no retry",
                    "physical_transmission": True,
                }
            # Independent fresh read after the command (never trust only the
            # write envelope's readback).  This remains inside the protected
            # transaction while local acquisition is paused/drained.
            outcome = self._read_single(register_address, len(words))
            if not outcome.ok or outcome.raw_words != list(words):
                self._register_unresolved_write(
                    register_address, words, pre_write_words, request_id,
                    "fresh_readback_failed",
                    "Fresh readback after command failed or did not match",
                    transmission=dict(result))
                return {
                    "request_status": "failure",
                    "error_category": "fresh_readback_failed",
                    "message": "Fresh readback after command failed; no retry",
                    "physical_transmission": True,
                }
            self._mark_execution_verified()
            self._emit("autonomous_command_verified", "info", {
                "register_address": register_address,
                "register_hex": f"0x{register_address:04X}",
                "words": list(words),
                "request_id": request_id,
                "immediate_readback_raw_words": list(readback),
                "fresh_readback_raw_words": list(outcome.raw_words or []),
                "write_count_boot": self._write_count_boot,
                "physical_transmission": True,
                "no_automatic_retry": True,
            })
            # Clear the durable inflight marker only together with the
            # verified command result being durably persisted.
            self._inflight_write = None
            if not self._persist():
                record = self._unresolved_from_inflight_marker(marker) or {
                    "register_address": register_address,
                    "register_hex": f"0x{register_address:04X}",
                    "register_width": len(words),
                    "expected_words": list(words),
                    "pre_write_words": (
                        list(pre_write_words)
                        if pre_write_words is not None else None),
                    "request_id": request_id,
                    "transmission": {},
                    "no_automatic_retry": True,
                }
                record["error_category"] = \
                    "state_persistence_failed_after_verified_write"
                record["message"] = (
                    "Verified write result could not be durably persisted; "
                    "fail-closed reconciliation required")
                self._unresolved_write = record
                self._state["state"] = STATE_RECOVERY_REQUIRED
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "recovery_required", "state_persistence_failed"]
                return {
                    "request_status": "failure",
                    "error_category": "state_persistence_failed",
                    "message": record["message"],
                    "physical_transmission": True,
                    "outcome_unknown": False,
                    "no_automatic_retry": True,
                    "persistence_failed": True,
                }
            return result
        category = str(result.get("error_category") or "command_failed")
        message = str(result.get("error_message") or category)
        if outcome_unknown or acknowledged or transmitted is True:
            self._register_unresolved_write(
                register_address, words, pre_write_words, request_id,
                category, message, transmission=dict(result))
        else:
            self._inflight_write = None
            persisted = self._persist()
            self._emit("autonomous_command_refused", "warning", {
                "register_address": register_address,
                "register_hex": f"0x{register_address:04X}",
                "words": list(words),
                "error_category": category,
                "error_message": message,
                "physical_transmission": False,
                "no_automatic_retry": True,
                "persistence_failed": not persisted,
            })
            if not persisted:
                return {
                    "request_status": "failure",
                    "error_category": "state_persistence_failed",
                    "message": (
                        f"Command {category} but state persistence failed; "
                        "fail-closed blocking applied"),
                    "original_error_category": category,
                    "physical_transmission": False,
                    "outcome_unknown": False,
                    "no_automatic_retry": True,
                    "persistence_failed": True,
                }
        return {
            "request_status": "failure",
            "error_category": category,
            "message": message,
            "physical_transmission": transmitted,
            "outcome_unknown": outcome_unknown,
        }

    def _register_unresolved_write(self, register_address: int,
                                   expected_words: list[int],
                                   pre_write_words: list[int] | None,
                                   request_id: str, category: str,
                                   message: str,
                                   transmission: Mapping[str, Any] | None = None
                                   ) -> None:
        marker = dict(self._inflight_write or {})
        if marker:
            marker.setdefault("phase", "unverified")
            transmission = {
                **dict(transmission or {}),
                "inflight_marker": marker,
            }
        self._unresolved_write = {
            "register_address": register_address,
            "register_hex": f"0x{register_address:04X}",
            "register_width": len(expected_words),
            "expected_words": list(expected_words),
            "pre_write_words": (list(pre_write_words)
                                if pre_write_words is not None else None),
            "request_id": request_id,
            "error_category": category,
            "message": message,
            "recorded_at": _utc_iso(self.wall_clock),
            "transmission": dict(transmission or {}),
            "no_automatic_retry": True,
        }
        self._inflight_write = None
        self._state["state"] = STATE_RECOVERY_REQUIRED
        self._state["reason"] = "physical_write_outcome_unknown_or_unverified"
        self._state["last_preflight_blockers"] = ["recovery_required"]
        self._emit("autonomous_write_outcome_uncertain_no_retry", "error", {
            **dict(self._unresolved_write),
            "restoration_obligation_preserved": True,
        })
        self._persist()

    def _device_identity(self) -> tuple[str, str, str] | None:
        try:
            identity = controller_device_identity(self.config.device_id)
        except Exception:
            return None
        return (
            self.config.device_id,
            str(identity.get("firmware") or ""),
            str(identity.get("protocol_version") or ""),
        )

    def _function_mode_applicability(self, function_id: str,
                                     mode: Any) -> tuple[str, dict[str, Any] | None]:
        identity = self._device_identity()
        if identity is None:
            return "applicability_not_verified", None
        device_id, firmware, protocol_version = identity
        applicability = device_function_mode_applicability(
            function_id, mode, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version)
        qualification = device_function_mode_qualification(
            function_id, mode, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version)
        return applicability, qualification

    def _execution_applicability_mode(self) -> int | None:
        try:
            profile = self._stored_active_profile() or self._current_desired()
        except Exception:
            return None
        mode = profile.get("mode") if isinstance(profile, Mapping) else None
        return mode if isinstance(mode, int) and not isinstance(mode, bool) \
            else None

    def _profile_matches(self, snapshot: Mapping[str, Any],
                         desired: Mapping[str, Any]) -> bool:
        return all(snapshot.get(key) == desired.get(key) for key in (
            "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
            "timeout_action"))

    def _profile_differences(self, snapshot: Mapping[str, Any],
                             desired: Mapping[str, Any]) -> list[str]:
        return [key for key in ("mode", "gdes_w", "blo_w", "bup_w",
                                "timeout_s", "timeout_action")
                if snapshot.get(key) != desired.get(key)]

    def _profile_evidence_precedes_verified_write(
            self, snapshot: Mapping[str, Any],
            desired: Mapping[str, Any]) -> bool:
        """True only when differing profile evidence predates our own write.

        A local-acquisition snapshot published before a protected activation
        write can still be served for a short period after the direct readback
        has verified the new profile.  That is not an external operator change.
        Missing or post-write evidence is never ignored, so genuine external
        changes remain fail-closed/yield-to-manual and safety preflight is
        always evaluated first.
        """
        verified_at = _parse_iso(self._last_profile_write_verified_at)
        if verified_at is None:
            return False
        differences = self._profile_differences(snapshot, desired)
        if not differences:
            return False
        timestamps = snapshot.get("block_response_received_at")
        if not isinstance(timestamps, Mapping):
            return False
        field_blocks = {
            "mode": "energy_storage_mode",
            "gdes_w": "passive_schedule",
            "blo_w": "passive_schedule",
            "bup_w": "passive_schedule",
            "timeout_s": "passive_timeout_action",
            "timeout_action": "passive_timeout_action",
        }
        blocks = {field_blocks[key] for key in differences}
        evidence_times = []
        for name in blocks:
            parsed = _parse_iso(timestamps.get(name))
            if parsed is None:
                return False
            evidence_times.append(parsed)
        return all(evidence_at <= verified_at
                   for evidence_at in evidence_times)

    def _non_authorization_preflight_blockers(
            self, snapshot: Mapping[str, Any],
            desired: Mapping[str, Any]) -> list[str]:
        blockers: list[str] = []
        eligibility = supervised_charging_eligibility(snapshot, desired)
        protection = snapshot.get("protection")
        if isinstance(protection, dict):
            protection["charging_eligibility"] = eligibility
        blockers.extend(eligibility["blockers"])
        if snapshot.get("fault_count"):
            blockers.append("inverter_fault_present")
        if snapshot.get("timeout_s") != 0 or \
                snapshot.get("timeout_action") != 0:
            blockers.append("timeout_action_precondition")
        if not snapshot.get("masks_valid"):
            blockers.append("capability_masks_not_usable")
        if snapshot.get("operating_state") != 2:
            blockers.append("inverter_not_on_grid_operating_state_2")
        try:
            validate_desired_payload(desired)
        except DesiredConfigError as exc:
            blockers.append("desired_profile_invalid:" + str(exc))
        if desired.get("mode") != 3:
            blockers.append("desired_mode_not_fixed_passive")
        if self._original_error:
            blockers.append(self._original_error)
        return list(dict.fromkeys(blockers))

    def _preflight(self, snapshot: Mapping[str, Any],
                   read_blockers: list[str],
                   authorization: Mapping[str, Any],
                   desired: Mapping[str, Any],
                   *, restoration_target: Mapping[str, Any] | None = None
                   ) -> list[str]:
        blockers = list(read_blockers)
        blockers.extend(self._battery_limit_blockers(snapshot, authorization))
        blockers.extend(self._non_authorization_preflight_blockers(
            snapshot, desired))
        if restoration_target is not None:
            if not self._validate_original_snapshot_dict(restoration_target):
                blockers.append("restoration_snapshot_invalid")
            elif restoration_target.get("mode") not in \
                    authorization.get("restoration_allowed_modes", []):
                blockers.append("restoration_mode_not_authorized")
        return list(dict.fromkeys(blockers))

    def _apply_desired_profile(self, authorization: Mapping[str, Any],
                               desired: Mapping[str, Any],
                               snapshot: Mapping[str, Any],
                               *, enforce_cooldown: bool = False
                               ) -> tuple[bool, dict[str, Any], dict[str, Any]]:
        """Change-only ordered activation (mode 3 then six-word schedule)."""
        current = dict(snapshot)
        transmitted = False

        def combine(result: Mapping[str, Any]) -> dict[str, Any]:
            nonlocal transmitted
            if result.get("physical_transmission") is True:
                transmitted = True
            payload = dict(result)
            if transmitted:
                payload["physical_transmission"] = True
            return payload

        blocker = self._prewrite_plan_blocker(
            authorization, desired, current, self._original)
        if blocker is not None:
            return False, current, blocker
        cooldown_remaining = self._write_cooldown_remaining_s()
        if cooldown_remaining > 0:
            return False, current, {
                "error_category": "write_cooldown_active",
                "message": (
                    "Write cooldown is still active; wait "
                    f"{cooldown_remaining:.1f} s and review again"),
                "physical_transmission": False,
                "retry_later": True,
                "retry_after_s": round(cooldown_remaining, 3),
            }
        if current.get("mode") != desired["mode"]:
            result = combine(self._write_words(
                authorization, 0x1110, [desired["mode"]],
                pre_write_words=current.get("mode_raw"),
                desired=desired,
                enforce_cooldown=False))
            if result.get("request_status") != "success":
                return False, current, result
            read = self._read_single(0x1110, 1)
            if not read.ok or read.raw_words != [desired["mode"]]:
                self._register_unresolved_write(
                    0x1110, [desired["mode"]], current.get("mode_raw"),
                    result.get("request_id", str(uuid.uuid4())),
                    "mode_readback_failed",
                    "Fresh mode readback failed after command")
                return False, current, {
                    "error_category": "fresh_readback_failed",
                    "physical_transmission": transmitted,
                    "message": "Fresh mode readback failed after command; no retry",
                }
            current["mode"] = desired["mode"]
            current["mode_raw"] = [desired["mode"]]
        if current.get("mode") != 3:
            return False, current, {
                "error_category": "mode_3_not_verified",
                "physical_transmission": transmitted,
                "message": "Passive schedule write refused because mode 3 is not verified",
            }
        if any(current.get(key) != desired[key]
               for key in ("gdes_w", "blo_w", "bup_w")):
            words = encode_schedule(desired)
            result = combine(self._write_words(
                authorization, 0x1187, words,
                pre_write_words=current.get("schedule_raw"),
                desired=desired,
                enforce_cooldown=False))
            if result.get("request_status") != "success":
                return False, current, result
            read = self._read_single(0x1187, 6)
            if not read.ok or read.raw_words != words:
                self._register_unresolved_write(
                    0x1187, words, current.get("schedule_raw"),
                    result.get("request_id", str(uuid.uuid4())),
                    "schedule_readback_failed",
                    "Fresh schedule readback failed after command")
                return False, current, {
                    "error_category": "fresh_readback_failed",
                    "physical_transmission": transmitted,
                    "message": "Fresh schedule readback failed after command; no retry",
                }
            current.update(decode_schedule(words))
            current["schedule_raw"] = list(words)
        if not self._profile_matches(current, desired):
            return False, current, {
                "error_category": "profile_verification_failed",
                "physical_transmission": transmitted,
                "message": "Fresh readback does not match the desired profile",
            }
        self._last_profile_write_verified_at = _utc_iso(self.wall_clock)
        return True, current, {
            "request_status": "success",
            "physical_transmission": transmitted,
        }

    def _result(self, request_status: str, *, error_category: str | None = None,
                message: str, **extra: Any) -> dict[str, Any]:
        payload = {
            "request_status": request_status,
            "error_category": error_category,
            "message": message,
            "state": self._state.get("state"),
            "execution": self.status(),
            "physical_write_capability": bool(
                self.execution_config.configured),
        }
        payload.update(extra)
        return payload

    def _blocked_result(self, category: str, message: str,
                        blockers: list[str] | None = None, **extra: Any
                        ) -> dict[str, Any]:
        return self._result(
            "failure", error_category=category, message=message,
            blockers=list(dict.fromkeys(blockers or [])),
            physical_transmission=False, **extra)

    def _validate_ready(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not self.execution_config.enabled:
            return None, self._blocked_result(
                "execution_disabled",
                "Autonomous execution is disabled by configuration",
                ["execution_disabled"])
        persistence_blocked = self._persistence_blocked_result()
        if persistence_blocked is not None:
            return None, persistence_blocked
        try:
            authorization = self._ensure_authorization()
        except AutonomousAuthorizationError as exc:
            return None, self._blocked_result(
                exc.category, str(exc), exc.blockers or [exc.category])
        if self._unresolved_write:
            return None, self._blocked_result(
                "recovery_required",
                "An unresolved physical write must be reconciled before new writes",
                ["recovery_required"])
        if self._state.get("restoration_failed"):
            return None, self._blocked_result(
                "recovery_required",
                "A restoration failure requires read-only reconciliation or "
                "explicit fresh-preflight restoration before new writes",
                ["recovery_required", "restoration_failed"])
        if self._state.get("state") == STATE_RECOVERY_REQUIRED:
            return None, self._blocked_result(
                "recovery_required",
                "Recovery is required before new activation/transfer",
                ["recovery_required"])
        if self._original_error:
            return None, self._blocked_result(
                self._original_error,
                "Captured original restoration snapshot is missing or invalid",
                [self._original_error])
        return authorization, None

    def _restoration_authorization(
            self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not self.execution_config.enabled:
            return None, self._blocked_result(
                "execution_disabled",
                "Execution is disabled by configuration",
                ["execution_disabled"])
        persistence_blocked = self._persistence_blocked_result()
        if persistence_blocked is not None:
            return None, persistence_blocked
        try:
            authorization = self._ensure_authorization()
        except AutonomousAuthorizationError as exc:
            stored = self._state.get("supervised_restoration_authorization")
            if self._is_supervised_session() and \
                    isinstance(stored, Mapping) and \
                    stored.get("mode") == EXECUTION_MODE_SUPERVISED and \
                    self._original is not None and \
                    self._state.get("restoration_required") and \
                    exc.category in (
                        "authorization_expired", "authorization_missing"):
                authorization = dict(stored)
            else:
                return None, self._blocked_result(
                    exc.category, str(exc), exc.blockers or [exc.category])
        if self._unresolved_write:
            return None, self._blocked_result(
                "recovery_required",
                "An unresolved physical write must be reconciled before new writes",
                ["recovery_required"])
        if self._original_error:
            return None, self._blocked_result(
                self._original_error,
                "Captured original restoration snapshot is missing or invalid",
                [self._original_error])
        return authorization, None

    def _current_desired(self) -> dict[str, int]:
        desired = dict(self._desired_provider())
        return validate_desired_payload(desired)

    @staticmethod
    def _validated_profile(value: Any) -> dict[str, int] | None:
        if not isinstance(value, Mapping):
            return None
        try:
            return validate_desired_payload(value)
        except DesiredConfigError:
            return None

    def _stored_active_profile(self) -> dict[str, int] | None:
        """Return the last explicitly activated profile, never pending edits.

        Older states without the additive field fall back to the last verified
        profile when it is a complete reviewed Fixed Passive target.  This
        prevents a saved-but-not-activated desired reference from being adopted
        silently after a restart.
        """
        stored = self._validated_profile(self._state.get("active_profile"))
        if stored is not None:
            return stored
        if not self._state.get("restoration_required"):
            # A verified last-actual observation is only compatibility
            # evidence for a legacy active process that still owns an
            # original restoration obligation.  After Stop & Restore clears
            # the obligation and active_profile, last_verified_actual is the
            # restored/manual physical state, not an activated EMS target.
            return None
        state = self._state.get("state")
        if state in (
                STATE_ACTIVE, STATE_RECOVERING, STATE_COMMUNICATION_LOST,
                STATE_MANUAL_OWNERSHIP, STATE_STARTING, STATE_ACTIVATING,
                STATE_RESTORING) and isinstance(
                    self._last_verified_actual, Mapping):
            candidate = {
                key: self._last_verified_actual.get(key) for key in (
                    "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                    "timeout_action")
            }
            return self._validated_profile(candidate)
        return None

    def _active_profile(self) -> dict[str, int]:
        stored = self._stored_active_profile()
        return stored if stored is not None else self._current_desired()

    def _required_active_profile(self) -> dict[str, int]:
        """Return verified active-process evidence or fail closed.

        Used by active supervision/recovery/activation paths where falling back
        to the stored desired reference could silently adopt a pending edit.
        """
        stored = self._stored_active_profile()
        if stored is not None:
            return stored
        if self._state.get("restoration_required"):
            raise DesiredConfigError(
                "active_profile_unavailable: active profile evidence is "
                "missing; pending reference cannot be adopted automatically")
        return self._current_desired()

    def _start_target_profile(self) -> dict[str, int]:
        """Return the stored desired reference for explicit operator Start.

        Deliberate operator selection of EMS (from Local or Manual) always
        activates the persistent stored desired reference.  Automatic
        recovery and supervision use the previously verified active profile
        through ``_stored_active_profile``/``_required_active_profile`` and
        never call this operator-selection selector.
        """
        return self._current_desired()

    def start_ems(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            payload = dict(payload or {})
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            supervised = (
                authorization.get("mode") == EXECUTION_MODE_SUPERVISED)
            if supervised and self._supervised_attempt_consumed(authorization):
                return self._blocked_result(
                    "supervised_activation_already_attempted",
                    "Single supervised activation attempt for this "
                    "authorization was already consumed; no retry or "
                    "unattended reactivation is permitted. A fresh explicit "
                    "operator authorization is required.",
                    ["supervised_activation_already_attempted"])
            if self._state.get("state") == STATE_ACTIVE:
                return self._result(
                    "success", message="EMS is already active; no change needed",
                    no_change=True)
            if self._state.get("state") in (
                    STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING,
                    STATE_RECOVERING, STATE_COMMUNICATION_LOST):
                current_state = self._state.get("state")
                return self._blocked_result(
                    "execution_state_invalid",
                    f"Start EMS is refused from non-terminal state "
                    f"{current_state!r}; no write was sent",
                    [f"state_{current_state}"])
            try:
                desired = self._start_target_profile()
                if "desired" in payload and validate_desired_payload(
                        payload["desired"]) != desired:
                    return self._blocked_result(
                        "start_target_mismatch",
                        "Start cannot override the selected profile. Review the "
                        "stored reference and use explicit activation for changes.",
                        ["start_target_mismatch"])
            except DesiredConfigError as exc:
                if str(exc).startswith("active_profile_unavailable"):
                    return self._blocked_result(
                        "active_profile_unavailable", str(exc),
                        ["active_profile_unavailable"])
                return self._blocked_result(
                    "desired_profile_invalid", str(exc))
            except (KeyError, TypeError) as exc:
                return self._blocked_result(
                    "desired_profile_invalid", str(exc))
            if supervised and desired != FIXED_PASSIVE:
                return self._blocked_result(
                    "desired_profile_invalid",
                    "Supervised commissioning supports only the reviewed "
                    "Fixed Passive 0/100/400 profile; use permanent "
                    "autonomous mode for a reviewed changed reference",
                    ["desired_profile_not_fixed_passive"])
            old_state = self._state.get("state")
            old_owner = self._state.get("owner_id")
            old_ownership_held = bool(self._state.get("ownership_held"))
            old_reason = self._state.get("reason")
            generation = int(self._state.get("generation", 0)) + 1
            self._state["state"] = STATE_STARTING
            self._state["reason"] = (
                "supervised_start_ems_requested" if supervised else
                "start_ems_requested")
            self._state["execution_mode"] = authorization.get(
                "mode", EXECUTION_MODE_PERMANENT)
            self._state["generation"] = generation
            self._state["last_authorization_sha256"] = \
                authorization["authorization_sha256"]
            if supervised:
                self._state["authorization_sha256"] = \
                    authorization["authorization_sha256"]
                self._state["authorization_write_count"] = 0
                # Persist only the bounded restoration scope captured from the
                # explicit operator authorization so an authorization that
                # expires during the supervised session cannot prevent the
                # mandatory Stop & Restore of captured original settings.
                self._state["supervised_restoration_authorization"] = {
                    "mode": EXECUTION_MODE_SUPERVISED,
                    "authorization_id": authorization.get("authorization_id"),
                    "operator_id": authorization.get("operator_id"),
                    "authorization_sha256":
                        authorization["authorization_sha256"],
                    "scopes": [dict(scope)
                               for scope in authorization["scopes"]],
                    "restoration_allowed_modes": list(
                        authorization["restoration_allowed_modes"]),
                    "limits": dict(authorization["limits"]),
                    "max_commands": authorization.get("max_commands"),
                }
                attempt_id = uuid.uuid4().hex
                self._state["supervised_attempt"] = {
                    "attempt_id": attempt_id,
                    "authorization_id": authorization.get("authorization_id"),
                    "authorization_sha256":
                        authorization["authorization_sha256"],
                    "operator_id": authorization.get("operator_id"),
                    "consumed": True,
                    "state": "starting",
                    "started_at": _utc_iso(self.wall_clock),
                    "max_commands": authorization.get("max_commands"),
                    "single_activation_attempt": True,
                    "no_automatic_retry": True,
                    "unattended_reactivation_allowed": False,
                    "physical_transmission": False,
                    "restoration_required": False,
                    "desired": dict(desired),
                }
                self._state["supervised_monitor"] = {
                    **self._default_state()["supervised_monitor"],
                }
                self._emit("supervised_commissioning_attempt_started", "info", {
                    "attempt_id": attempt_id,
                    "authorization_id": authorization.get("authorization_id"),
                    "operator_id": authorization.get("operator_id"),
                    "single_activation_attempt": True,
                    "no_automatic_retry": True,
                    "unattended_reactivation_allowed": False,
                    "physical_transmission": False,
                })
            if not self._persist():
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                return self._blocked_result(
                    "state_persistence_failed",
                    "Start request state could not be durably persisted; "
                    "ownership was not acquired and no write was sent",
                    ["state_persistence_failed"])
            acquired = False
            try:
                self._ensure_clients(authorization)
                self._ownership_acquire(
                    generation=generation, reason="Start EMS autonomous lease")
                acquired = True
            except Exception as exc:
                # Failed handover leaves any existing ownership intact.
                category = getattr(exc, "category", None) or "ownership_conflict"
                if isinstance(exc, SnapshotClientError):
                    category = exc.category
                self._state["state"] = old_state or STATE_MONITORING
                self._state["reason"] = "ownership_handover_failed"
                self._state["owner_id"] = old_owner
                self._state["ownership_held"] = old_ownership_held
                self._state["last_preflight_blockers"] = [category]
                if supervised:
                    self._update_supervised_attempt(
                        state="ownership_handover_failed",
                        failed_at=_utc_iso(self.wall_clock),
                        error_category=category,
                        physical_transmission=False)
                self._persist()
                self._emit("autonomous_handover_failed", "warning", {
                    "category": category, "message": str(exc),
                    "existing_ownership_preserved": True,
                })
                return self._blocked_result(
                    category,
                    "Could not acquire autonomous ownership; existing ownership "
                    "was left intact and no write was sent",
                    [category])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            blockers = self._preflight(
                snapshot, read_blockers, authorization, desired)
            if blockers:
                if comm_failure and supervised:
                    # Supervised commissioning never auto-recovers/reactivates.
                    self._state["state"] = STATE_COMMUNICATION_LOST
                    self._state["reason"] = "start_preflight_communication_failed"
                elif comm_failure:
                    # Autonomous start preflight failed before any original
                    # snapshot/obligation exists.  Do not enter auto-recoverable
                    # communication_lost (which could later declare ACTIVE
                    # without a restoration obligation); fail closed to FAULT.
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "start_preflight_communication_failed"
                else:
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "start_preflight_blocked"
                self._state["last_preflight_blockers"] = blockers
                if supervised:
                    self._update_supervised_attempt(
                        state="preflight_blocked",
                        failed_at=_utc_iso(self.wall_clock),
                        error_category="preflight_blocked",
                        blockers=list(blockers),
                        physical_transmission=False)
                    self._state["supervised_monitor"] = {
                        **self._state.get("supervised_monitor", {}),
                        **self._supervised_monitor_snapshot(snapshot),
                        "last_checked_at": _utc_iso(self.wall_clock),
                        "last_blockers": list(blockers),
                    }
                self._ownership_release("start_preflight_blocked", best_effort=True)
                self._persist()
                self._emit("autonomous_start_blocked", "warning", {
                    "blockers": blockers,
                    "physical_transmission": False,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Start EMS blocked by fresh preflight/safety requirements",
                    blockers)
            needs_new_original = (
                self._original is None or
                not self._state.get("restoration_required"))
            pending_original: Mapping[str, Any] | None = None
            candidate_original_record = self._original
            if needs_new_original:
                try:
                    pending_original = self._snapshot_original_from_read(snapshot)
                except ValueError as exc:
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "original_snapshot_invalid"
                    if supervised:
                        self._update_supervised_attempt(
                            state="original_snapshot_invalid",
                            failed_at=_utc_iso(self.wall_clock),
                            error_category="original_snapshot_invalid",
                            physical_transmission=False)
                    self._ownership_release("original_snapshot_invalid", best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "original_snapshot_invalid", str(exc))
                candidate_original_record = {"original": pending_original}
            if not supervised:
                blocker = self._prewrite_plan_blocker(
                    authorization, desired, snapshot,
                    candidate_original_record)
                if blocker is not None and \
                        blocker.get("error_category") in (
                            "write_budget_reserved_for_restoration",
                            "write_rate_window_exceeded"):
                    category = str(
                        blocker.get("error_category") or "activation_blocked")
                    self._ownership_release(category, best_effort=True)
                    self._state["state"] = old_state or STATE_MONITORING
                    self._state["reason"] = old_reason or category
                    self._state["last_preflight_blockers"] = [category]
                    self._state["owner_id"] = old_owner
                    self._state["ownership_held"] = old_ownership_held
                    if not self._persist():
                        self._state["state"] = STATE_FAULT
                        self._state["reason"] = "state_persistence_failed"
                        self._state["last_preflight_blockers"] = [
                            "state_persistence_failed"]
                        return self._blocked_result(
                            "state_persistence_failed",
                            "Start precheck refusal state could not be "
                            "durably persisted; no write was sent",
                            ["state_persistence_failed"])
                    self._emit("autonomous_start_blocked", "warning", {
                        "blockers": [category],
                        "message": str(blocker.get("message") or ""),
                        "physical_transmission": False,
                    })
                    return self._blocked_result(
                        category,
                        str(blocker.get("message") or "Start blocked"),
                        [category])
            if needs_new_original:
                try:
                    self._persist_original(
                        pending_original, source="start_ems_before_write")
                except OSError as exc:
                    self._record_persist_failure(exc)
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    self._ownership_release(
                        "original_snapshot_persist_failed", best_effort=True)
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Could not durably persist the original restoration "
                        "snapshot; activation blocked and no write was sent",
                        ["state_persistence_failed"])
            self._state["state"] = STATE_ACTIVATING
            self._state["reason"] = "activating_fixed_passive"
            if not self._persist():
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                self._ownership_release(
                    "activation_state_persist_failed", best_effort=True)
                return self._blocked_result(
                    "state_persistence_failed",
                    "Activating state could not be durably persisted; "
                    "no write was sent",
                    ["state_persistence_failed"])
            profile_was_matching = self._profile_matches(snapshot, desired)
            ok, current, apply_result = self._apply_desired_profile(
                authorization, desired, snapshot)
            if not ok:
                if self._unresolved_write:
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                else:
                    self._state["state"] = STATE_FAULT
                self._state["reason"] = str(
                    apply_result.get("error_category") or "activation_failed")
                self._state["last_preflight_blockers"] = [
                    str(apply_result.get("error_category") or "activation_failed")]
                self._last_verified_actual = self._public_actual(current)
                if supervised:
                    self._update_supervised_attempt(
                        state="activation_failed",
                        failed_at=_utc_iso(self.wall_clock),
                        error_category=str(
                            apply_result.get("error_category") or
                            "activation_failed"),
                        physical_transmission=bool(
                            apply_result.get("physical_transmission")),
                        restoration_required=bool(
                            self._state.get("restoration_required")))
                self._ownership_release("activation_failed", best_effort=True)
                self._persist()
                self._emit("autonomous_activation_failed", "error", {
                    "error_category": apply_result.get("error_category"),
                    "message": apply_result.get("message"),
                    "physical_transmission": bool(
                        apply_result.get("physical_transmission")),
                })
                return self._blocked_result(
                    str(apply_result.get("error_category") or "activation_failed"),
                    str(apply_result.get("message") or "Activation failed"),
                    [str(apply_result.get("error_category") or "activation_failed")])
            self._state["state"] = STATE_ACTIVE
            self._state["reason"] = (
                "active_fixed_passive_supervised" if supervised else
                "active_fixed_passive")
            self._state["active_profile"] = dict(desired)
            self._state["ownership_held"] = True
            self._state["restoration_required"] = True
            self._state["last_preflight_blockers"] = []
            self._last_verified_actual = self._public_actual(current)
            self._last_verified_at = _utc_iso(self.wall_clock)
            self._last_verified_operating_state = current.get("operating_state")
            self._mark_supervision_success()
            if supervised:
                monitor = self._supervised_monitor_snapshot(snapshot)
                monitor["checks"] = 1
                monitor["last_checked_at"] = _utc_iso(self.wall_clock)
                monitor["last_blockers"] = []
                self._state["supervised_monitor"] = monitor
                self._update_supervised_attempt(
                    state="succeeded",
                    activated_at=_utc_iso(self.wall_clock),
                    original_snapshot_digest=(
                        self._original or {}).get("capture_sha256"),
                    restoration_required=True,
                    changed=not profile_was_matching,
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            if not self._persist():
                # Activation was verified but durable state persistence failed:
                # fail closed and do not claim healthy active regulation.
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                self._ownership_release(
                    "activation_state_persist_failed", best_effort=True)
                return self._blocked_result(
                    "state_persistence_failed",
                    "Activation state could not be durably persisted; "
                    "fail-closed blocking applied",
                    ["state_persistence_failed"],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            self._emit("autonomous_ems_activated", "info", {
                "state": STATE_ACTIVE,
                "execution_mode": authorization.get(
                    "mode", EXECUTION_MODE_PERMANENT),
                "desired": dict(desired),
                "original_snapshot_digest": (
                    self._original or {}).get("capture_sha256"),
                "change_only": True,
                "physical_transmission": bool(
                    apply_result.get("physical_transmission")),
                "message": (
                    "Supervised commissioning Fixed Passive EMS active "
                    "(single bounded attempt, readback verified, operator "
                    "supervision required, restoration obligation preserved)"
                    if supervised else
                    "Autonomous Fixed Passive EMS active (change-only, "
                    "readback verified, restoration obligation preserved)"),
            })
            if supervised:
                self._emit("supervised_ems_activated", "warning", {
                    "state": STATE_ACTIVE,
                    "execution_mode": EXECUTION_MODE_SUPERVISED,
                    "operator_id": authorization.get("operator_id"),
                    "authorization_id": authorization.get("authorization_id"),
                    "single_activation_attempt": True,
                    "no_automatic_retry": True,
                    "unattended_reactivation_allowed": False,
                    "continuous_battery_and_protection_monitoring": True,
                    "restoration_required": True,
                    "physical_transmission": bool(
                        apply_result.get("physical_transmission")),
                })
            return self._result(
                "success",
                message=(
                    "Supervised commissioning EMS started; Fixed Passive "
                    "profile active, readback verified and continuous "
                    "monitoring active"
                    if supervised else
                    "EMS started; Fixed Passive profile active and verified"),
                execution_mode=authorization.get(
                    "mode", EXECUTION_MODE_PERMANENT),
                changed=not profile_was_matching,
                no_change=profile_was_matching,
                physical_transmission=bool(
                    apply_result.get("physical_transmission")),
                snapshot=self._public_actual(current))

    def transfer_and_activate(self, payload: Mapping[str, Any] | None = None
                              ) -> dict[str, Any]:
        with self._lock:
            payload = dict(payload or {})
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if authorization.get("mode") == EXECUTION_MODE_SUPERVISED:
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning mode supports only Start EMS "
                    "and Stop & Restore; Transfer & Activate is not available",
                    ["supervised_commissioning_only_supports_start"])
            if self._state.get("state") in (
                    STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING,
                    STATE_RECOVERING, STATE_COMMUNICATION_LOST):
                current_state = self._state.get("state")
                return self._blocked_result(
                    "execution_state_invalid",
                    f"Transfer & Activate is refused from non-terminal state "
                    f"{current_state!r}; no write was sent",
                    [f"state_{current_state}"])
            try:
                desired = (validate_desired_payload(payload["desired"])
                           if "desired" in payload else self._current_desired())
            except (DesiredConfigError, KeyError, TypeError) as exc:
                return self._blocked_result(
                    "desired_profile_invalid", str(exc))
            try:
                transferred_original = self._normalize_external_original(payload)
            except ValueError as exc:
                return self._blocked_result(
                    "original_snapshot_invalid", str(exc))
            existing_original = self._original
            if existing_original is not None and \
                    self._state.get("restoration_required") and \
                    transferred_original is not None:
                # Preserve the existing durable restoration obligation if it
                # differs; never silently replace it.
                existing_values = existing_original.get("original") or {}
                if any(existing_values.get(key) != transferred_original.get(key)
                       for key in ("mode", "gdes_w", "blo_w", "bup_w",
                                   "timeout_s", "timeout_action")):
                    return self._blocked_result(
                        "restoration_snapshot_conflict",
                        "Existing durable restoration obligation differs from "
                        "the transferred manual snapshot; preserve or explicitly "
                        "reconcile it first",
                        ["restoration_snapshot_conflict"])
            old_state = self._state.get("state")
            old_owner = self._state.get("owner_id")
            old_ownership_held = bool(self._state.get("ownership_held"))
            old_reason = self._state.get("reason")
            generation = int(self._state.get("generation", 0)) + 1
            self._state["state"] = STATE_STARTING
            self._state["reason"] = "transfer_and_activate_requested"
            self._state["generation"] = generation
            self._state["last_authorization_sha256"] = \
                authorization["authorization_sha256"]
            if not self._persist():
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                return self._blocked_result(
                    "state_persistence_failed",
                    "Transfer request state could not be durably persisted; "
                    "ownership was not acquired and no write was sent",
                    ["state_persistence_failed"])
            try:
                self._ensure_clients(authorization)
                self._ownership_acquire(
                    generation=generation,
                    reason="Transfer & Activate manual settings and ownership")
            except Exception as exc:
                category = getattr(exc, "category", None) or "ownership_conflict"
                if isinstance(exc, SnapshotClientError):
                    category = exc.category
                self._state["state"] = old_state or STATE_MONITORING
                self._state["reason"] = "ownership_handover_failed"
                self._state["owner_id"] = old_owner
                self._state["ownership_held"] = old_ownership_held
                self._state["last_preflight_blockers"] = [category]
                self._persist()
                self._emit("autonomous_handover_failed", "warning", {
                    "category": category, "message": str(exc),
                    "existing_ownership_preserved": True,
                    "operation": "transfer_and_activate",
                })
                return self._blocked_result(
                    category,
                    "Could not hand over ownership for Transfer & Activate; "
                    "existing ownership was left intact and no write was sent",
                    [category])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            blockers = self._preflight(
                snapshot, read_blockers, authorization, desired)
            if blockers:
                # Pre-activation preflight failure has no verified active
                # regulation/original snapshot yet; never use auto-recoverable
                # communication_lost here.
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "transfer_preflight_blocked"
                self._state["last_preflight_blockers"] = blockers
                self._ownership_release("transfer_preflight_blocked",
                                        best_effort=True)
                self._persist()
                return self._blocked_result(
                    "preflight_blocked",
                    "Transfer & Activate blocked by fresh preflight/safety "
                    "requirements",
                    blockers)
            # Persist original restoration obligation before any write.  If
            # manual transfer provides one and there is no pending immutable
            # obligation, adopt it without intermediate restoration.  Validate
            # the complete pre-write plan first so a deterministic refusal
            # cannot overwrite the original snapshot or enter FAULT.
            needs_new_original = (
                self._original is None or
                not self._state.get("restoration_required"))
            candidate_original: Mapping[str, Any] | None = None
            candidate_original_record = self._original
            original_source = "transfer_and_activate_pre_write_readback"
            if needs_new_original:
                if transferred_original is not None:
                    original = {
                        **{key: transferred_original[key] for key in (
                            "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                            "timeout_action")},
                        "raw_words": transferred_original["raw_words"],
                        "source": "transferred_manual_restoration_snapshot",
                    }
                    try:
                        candidate_original = self._normalize_external_original(
                            {"original_snapshot": original})
                    except ValueError as exc:
                        self._state["state"] = STATE_FAULT
                        self._ownership_release("original_snapshot_invalid",
                                                best_effort=True)
                        self._persist()
                        return self._blocked_result(
                            "original_snapshot_invalid", str(exc))
                    original_source = "transferred_manual_restoration_snapshot"
                else:
                    try:
                        candidate_original = self._snapshot_original_from_read(
                            snapshot)
                    except ValueError as exc:
                        self._state["state"] = STATE_FAULT
                        self._ownership_release("original_snapshot_invalid",
                                                best_effort=True)
                        self._persist()
                        return self._blocked_result(
                            "original_snapshot_invalid", str(exc))
                candidate_original_record = {"original": candidate_original}
            blocker = self._prewrite_plan_blocker(
                authorization, desired, snapshot, candidate_original_record)
            if blocker is not None and \
                    blocker.get("error_category") in (
                        "write_budget_reserved_for_restoration",
                        "write_rate_window_exceeded"):
                category = str(
                    blocker.get("error_category") or "activation_blocked")
                self._ownership_release(category, best_effort=True)
                self._state["state"] = old_state or STATE_MONITORING
                self._state["reason"] = old_reason or category
                self._state["last_preflight_blockers"] = [category]
                self._state["owner_id"] = old_owner
                self._state["ownership_held"] = old_ownership_held
                if not self._persist():
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Transfer precheck refusal state could not be durably "
                        "persisted; no write was sent",
                        ["state_persistence_failed"])
                self._emit("autonomous_start_blocked", "warning", {
                    "blockers": [category],
                    "message": str(blocker.get("message") or ""),
                    "operation": "transfer_and_activate",
                    "physical_transmission": False,
                })
                return self._blocked_result(
                    category,
                    str(blocker.get("message") or "Transfer blocked"),
                    [category])
            if needs_new_original:
                try:
                    self._persist_original(
                        candidate_original, source=original_source)
                except OSError as exc:
                    self._record_persist_failure(exc)
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "state_persistence_failed"
                    self._ownership_release(
                        "transfer_original_persist_failed", best_effort=True)
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Could not durably persist the original restoration "
                        "snapshot; no write was sent",
                        ["state_persistence_failed"])
            self._state["state"] = STATE_ACTIVATING
            self._state["reason"] = "transfer_and_activate_fixed_passive"
            if not self._persist():
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                self._ownership_release(
                    "transfer_state_persist_failed", best_effort=True)
                return self._blocked_result(
                    "state_persistence_failed",
                    "Transfer activating state could not be durably persisted; "
                    "no write was sent",
                    ["state_persistence_failed"])
            no_change = self._profile_matches(snapshot, desired)
            ok, current, apply_result = self._apply_desired_profile(
                authorization, desired, snapshot)
            if not ok:
                self._state["state"] = (
                    STATE_RECOVERY_REQUIRED if self._unresolved_write else
                    STATE_FAULT)
                self._state["reason"] = str(
                    apply_result.get("error_category") or "activation_failed")
                self._state["last_preflight_blockers"] = [
                    str(apply_result.get("error_category") or "activation_failed")]
                self._last_verified_actual = self._public_actual(current)
                self._ownership_release("transfer_activation_failed",
                                        best_effort=True)
                self._persist()
                return self._blocked_result(
                    str(apply_result.get("error_category") or "activation_failed"),
                    str(apply_result.get("message") or "Activation failed"),
                    [str(apply_result.get("error_category") or "activation_failed")])
            self._state["state"] = STATE_ACTIVE
            self._state["reason"] = "active_fixed_passive"
            self._state["active_profile"] = dict(desired)
            self._state["ownership_held"] = True
            self._state["restoration_required"] = True
            self._state["last_preflight_blockers"] = []
            self._last_verified_actual = self._public_actual(current)
            self._last_verified_at = _utc_iso(self.wall_clock)
            self._last_verified_operating_state = current.get("operating_state")
            self._mark_supervision_success()
            if not self._persist():
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                self._ownership_release(
                    "transfer_state_persist_failed", best_effort=True)
                return self._blocked_result(
                    "state_persistence_failed",
                    "Transfer & Activate state could not be durably persisted; "
                    "fail-closed blocking applied",
                    ["state_persistence_failed"],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            self._emit("autonomous_manual_transfer_activated", "info", {
                "state": STATE_ACTIVE,
                "desired": dict(desired),
                "original_snapshot_digest": (
                    self._original or {}).get("capture_sha256"),
                "no_intermediate_restoration": True,
                "change_only": True,
                "no_change": no_change,
                "physical_transmission": bool(
                    apply_result.get("physical_transmission")),
                "message": ("Verified manual settings transferred to autonomous "
                            "Fixed Passive operation without intermediate "
                            "restoration; original obligation preserved"),
            })
            return self._result(
                "success",
                message=("Transfer & Activate complete; autonomous Fixed Passive "
                         "active with original restoration obligation preserved"),
                no_change=no_change,
                changed=not no_change,
                physical_transmission=bool(
                    apply_result.get("physical_transmission")),
                original_snapshot_digest=(
                    self._original or {}).get("capture_sha256"),
                snapshot=self._public_actual(current))

    @staticmethod
    def _profile_plan_changes(current: Mapping[str, Any],
                              target: Mapping[str, Any]) -> list[dict[str, Any]]:
        changes = []
        for key in ("mode", "gdes_w", "blo_w", "bup_w",
                    "timeout_s", "timeout_action"):
            if current.get(key) != target.get(key):
                changes.append({
                    "field": key,
                    "current": current.get(key),
                    "target": target.get(key),
                })
        return changes

    def _profile_preview_digest(self, active_profile: Mapping[str, Any],
                                target_profile: Mapping[str, Any]) -> str:
        payload = {
            "contract": "ems_controller_profile_preview_v1",
            "device_id": self.config.device_id,
            "active_profile": dict(active_profile),
            "target_profile": dict(target_profile),
        }
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _restoration_preview(self) -> dict[str, Any]:
        original_doc = self._original if isinstance(self._original, Mapping) else None
        original = (original_doc.get("original")
                    if isinstance(original_doc, Mapping) else None)
        if not isinstance(original, Mapping) or \
                not self._validate_original_snapshot_dict(original):
            return {
                "available": False,
                "reason": "no_original_snapshot",
                "destination": None,
                "steps": [],
                "step_count": 0,
                "no_automatic_retry": True,
            }
        destination = {key: original.get(key) for key in (
            "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
            "timeout_action")}
        current = self._stored_active_profile()
        if current is None and isinstance(self._last_verified_actual, Mapping):
            candidate = {}
            for key in ("mode", "gdes_w", "blo_w", "bup_w",
                        "timeout_s", "timeout_action"):
                value = self._last_verified_actual.get(key)
                if isinstance(value, bool) or not isinstance(value, int):
                    candidate = None
                    break
                candidate[key] = value
            if candidate is not None:
                try:
                    current = validate_desired_payload(candidate)
                except DesiredConfigError:
                    current = None
        steps_payload = []
        if current is not None:
            try:
                for step in self._restoration_steps(current, original):
                    words = list(step.get("words") or [])
                    item = {
                        "kind": step.get("kind"),
                        "target": step.get("target"),
                        "register_address": step.get("address"),
                        "register_hex": f"0x{int(step.get('address', 0)):04X}",
                        "words": words,
                    }
                    if step.get("kind") == "schedule" and len(words) == 6:
                        item["values"] = decode_schedule(words)
                    elif step.get("kind") == "mode" and len(words) == 1:
                        item["values"] = {"mode": words[0]}
                    steps_payload.append(item)
            except Exception:
                steps_payload = []
        available = bool(
            self._state.get("restoration_required") and
            not self._unresolved_write and not self._persist_failed and
            not self._state_corrupt)
        return {
            "available": available,
            "reason": None if available else (
                "unresolved_write" if self._unresolved_write else
                "restoration_not_required" if not self._state.get(
                    "restoration_required") else
                "state_persistence_failed" if self._persist_failed else
                "execution_state_corrupt"),
            "destination": destination,
            "current_profile": dict(current) if current is not None else None,
            "steps": steps_payload,
            "step_count": len(steps_payload),
            "changes": self._profile_plan_changes(
                current or {}, destination),
            "original_snapshot_digest": original_doc.get("capture_sha256"),
            "no_automatic_retry": True,
            "preview_only": True,
        }

    def preview_profile_apply(self, payload: Mapping[str, Any] | None = None
                              ) -> dict[str, Any]:
        """Read-only review of an in-place automatic profile change."""
        with self._lock:
            payload = dict(payload or {})
            allowed = {"profile", "expected_active"}
            unknown = sorted(set(payload) - allowed)
            if unknown:
                return self._blocked_result(
                    "invalid_request",
                    "Unsupported profile preview field(s): " +
                    ", ".join(unknown), ["invalid_request"])
            try:
                target = validate_desired_payload(payload.get("profile"))
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "desired_profile_invalid", str(exc),
                    ["desired_profile_invalid"])
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning supports only Start EMS and "
                    "Stop & Restore; profile apply requires permanent "
                    "autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Profile preview/apply requires verified active autonomous "
                    f"regulation (current state {state!r})",
                    [f"state_{state}"])
            try:
                active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            if "expected_active" in payload:
                try:
                    expected = validate_desired_payload(
                        payload.get("expected_active"))
                except DesiredConfigError as exc:
                    return self._blocked_result(
                        "active_profile_confirmation_invalid", str(exc),
                        ["active_profile_confirmation_invalid"])
                if expected != active:
                    return self._blocked_result(
                        "active_profile_changed",
                        "The active profile changed since review; refresh "
                        "before applying", ["active_profile_changed"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for profile apply: "
                    f"{lease_reason or 'ownership_not_held'}; no write was sent",
                    [lease_reason or "ownership_not_held"])
            snapshot, read_blockers, _comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            blockers = list(read_blockers)
            if not self._profile_matches(snapshot, active):
                blockers.append("external_operator_change_detected")
            blockers.extend(self._preflight(
                snapshot, [], authorization, target))
            blocker = self._prewrite_plan_blocker(
                authorization, target, snapshot, self._original)
            if blocker is not None:
                category = str(blocker.get("error_category") or
                               "preflight_blocked")
                blockers.append(category)
            blockers = list(dict.fromkeys(blockers))
            changes = self._profile_plan_changes(active, target)
            return {
                "contract": "ems_controller_profile_preview_v1",
                "request_status": "success",
                "ready": not blockers,
                "blockers": blockers,
                "blocker_reason": blocker if blocker is not None else None,
                "active_profile": dict(active),
                "target_profile": dict(target),
                "changes": changes,
                "no_change": not changes,
                "write_impact": {
                    "physical_writes_required": (
                        1 if any(item["field"] in (
                            "gdes_w", "blo_w", "bup_w") for item in changes)
                        else 0),
                    "change_only": True,
                    "manual_takeover_required": False,
                    "operating_mode_change_required": False,
                    "intermediate_restore_required": False,
                    "continues_automatic_regulation": True,
                    "write_management": self._write_management_status(),
                },
                "restoration_preview": self._restoration_preview(),
                "preview_digest": self._profile_preview_digest(active, target),
                "physical_transmission": False,
                "no_automatic_retry": True,
                "message": (
                    "Profile change is ready for explicit confirmation"
                    if not blockers else
                    "Profile change is blocked; review the listed reasons"),
            }

    def apply_profile(self, payload: Mapping[str, Any] | None = None
                      ) -> dict[str, Any]:
        """Apply a confirmed profile in place while automatic regulation stays active."""
        with self._lock:
            payload = dict(payload or {})
            allowed = {"profile", "expected_active", "preview_digest",
                       "confirm", "profile_name"}
            unknown = sorted(set(payload) - allowed)
            if unknown:
                return self._blocked_result(
                    "invalid_request",
                    "Unsupported profile apply field(s): " +
                    ", ".join(unknown), ["invalid_request"])
            if payload.get("confirm") is not True:
                return self._blocked_result(
                    "profile_confirmation_required",
                    "Explicit confirmation is required after reviewing the "
                    "profile change", ["profile_confirmation_required"])
            try:
                target = validate_desired_payload(payload.get("profile"))
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "desired_profile_invalid", str(exc),
                    ["desired_profile_invalid"])
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning supports only Start EMS and "
                    "Stop & Restore; profile apply requires permanent "
                    "autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Profile apply requires verified active autonomous "
                    f"regulation (current state {state!r})",
                    [f"state_{state}"])
            try:
                active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            if "expected_active" in payload:
                try:
                    expected = validate_desired_payload(
                        payload.get("expected_active"))
                except DesiredConfigError as exc:
                    return self._blocked_result(
                        "active_profile_confirmation_invalid", str(exc),
                        ["active_profile_confirmation_invalid"])
                if expected != active:
                    return self._blocked_result(
                        "active_profile_changed",
                        "The active profile changed since review; refresh and "
                        "review again", ["active_profile_changed"])
            expected_digest = self._profile_preview_digest(active, target)
            if not isinstance(payload.get("preview_digest"), str) or \
                    not hmac.compare_digest(
                        str(payload.get("preview_digest")), expected_digest):
                return self._blocked_result(
                    "profile_review_stale",
                    "Profile review is missing or outdated; review the change "
                    "again before confirmation", ["profile_review_stale"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for profile apply: "
                    f"{lease_reason or 'ownership_not_held'}; no write was sent",
                    [lease_reason or "ownership_not_held"])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            if not self._profile_matches(snapshot, active):
                return self._blocked_result(
                    "external_operator_change_detected",
                    "Current inverter settings differ from the active applied "
                    "reference; use Manual Control to reconcile and never "
                    "overwrite an external change automatically",
                    ["external_operator_change_detected"])
            blockers = self._preflight(
                snapshot, read_blockers, authorization, target)
            if blockers:
                self._emit("autonomous_profile_apply_blocked", "warning", {
                    "error_category": "preflight_blocked",
                    "blockers": list(blockers),
                    "active_profile": dict(active),
                    "target_profile": dict(target),
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Profile apply blocked by fresh preflight/safety "
                    "requirements; no write was sent", blockers)
            changes = self._profile_plan_changes(active, target)
            if not changes:
                self._state["active_profile"] = dict(active)
                self._last_verified_actual = self._public_actual(snapshot)
                self._last_verified_at = _utc_iso(self.wall_clock)
                self._last_verified_operating_state = snapshot.get(
                    "operating_state")
                self._mark_supervision_success()
                if not self._persist():
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Profile verification state could not be durably "
                        "persisted; fail-closed blocking applied",
                        ["state_persistence_failed"])
                return self._result(
                    "success",
                    message="Active profile already matches; no write sent",
                    no_change=True, changed=False,
                    physical_transmission=False,
                    active_profile=dict(active),
                    previous_active_profile=dict(active),
                    snapshot=self._public_actual(snapshot))
            writes_before = self._write_count_boot
            ok, current, apply_result = self._apply_desired_profile(
                authorization, target, snapshot)
            performed_writes = max(0, self._write_count_boot - writes_before)
            if not ok:
                category = str(
                    apply_result.get("error_category") or
                    "profile_apply_failed")
                message = str(apply_result.get("message") or category)
                if self._unresolved_write:
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = category
                    self._state["last_preflight_blockers"] = [category]
                    if self._state.get("ownership_held"):
                        self._ownership_release(
                            "profile_apply_failed", best_effort=True)
                elif performed_writes:
                    self._state["last_preflight_blockers"] = [category]
                self._persist()
                self._emit("autonomous_profile_apply_blocked", "warning", {
                    "error_category": category,
                    "message": message,
                    "blockers": [category],
                    "active_profile": dict(active),
                    "target_profile": dict(target),
                    "write_count_boot": self._write_count_boot,
                    "performed_writes": performed_writes,
                    "physical_transmission": bool(
                        apply_result.get("physical_transmission")),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure", error_category=category, message=message,
                    blockers=[category],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            desired_persist_error = None
            if self._desired_writer is not None:
                try:
                    self._desired_writer(target)
                except Exception as exc:
                    desired_persist_error = (
                        f"{type(exc).__name__}: {exc}"[:300])
            if desired_persist_error is not None:
                self._state["active_profile"] = dict(target)
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "stored_reference_persist_failed"
                self._state["last_preflight_blockers"] = [
                    "stored_reference_persist_failed"]
                self._last_verified_actual = self._public_actual(current)
                self._last_verified_at = _utc_iso(self.wall_clock)
                self._last_verified_operating_state = current.get(
                    "operating_state")
                self._persist()
                self._emit("autonomous_profile_applied_persist_failed",
                           "error", {
                    "error": desired_persist_error,
                    "active_profile": dict(target),
                    "physical_transmission": bool(
                        apply_result.get("physical_transmission")),
                    "fail_closed": True,
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure",
                    error_category="stored_reference_persist_failed",
                    message=(
                        "Profile was verified on the inverter but stored "
                        "reference persistence failed; fail-closed state "
                        "requires explicit recovery"),
                    blockers=["stored_reference_persist_failed"],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")),
                    active_profile=dict(target))
            self._state["state"] = STATE_ACTIVE
            self._state["reason"] = "active_profile_applied_in_place"
            self._state["active_profile"] = dict(target)
            self._state["last_preflight_blockers"] = []
            self._last_verified_actual = self._public_actual(current)
            self._last_verified_at = _utc_iso(self.wall_clock)
            self._last_verified_operating_state = current.get(
                "operating_state")
            self._mark_supervision_success()
            if not self._persist():
                return self._result(
                    "failure",
                    error_category="state_persistence_failed",
                    message="Applied profile state could not be durably "
                            "persisted; fail-closed blocking applied",
                    blockers=["state_persistence_failed"],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            self._emit("autonomous_profile_applied", "info", {
                "state": STATE_ACTIVE,
                "previous_active_profile": dict(active),
                "active_profile": dict(target),
                "profile_name": payload.get("profile_name"),
                "change_only": True,
                "performed_writes": performed_writes,
                "write_count_boot": self._write_count_boot,
                "manual_takeover_required": False,
                "operating_mode_change_required": False,
                "intermediate_restore_required": False,
                "restoration_required": bool(
                    self._state.get("restoration_required")),
                "original_snapshot_digest": (
                    self._original or {}).get("capture_sha256"),
                "physical_transmission": bool(
                    apply_result.get("physical_transmission")),
                "message": (
                    "Operating profile applied in place and readback verified; "
                    "automatic regulation continues with restoration obligation "
                    "preserved"),
            })
            return self._result(
                "success",
                message=(
                    "Operating profile applied in place and verified; "
                    "automatic regulation continues without manual takeover"),
                no_change=False,
                changed=True,
                physical_transmission=bool(
                    apply_result.get("physical_transmission")),
                active_profile=dict(target),
                previous_active_profile=dict(active),
                profile_name=payload.get("profile_name"),
                performed_writes=performed_writes,
                manual_takeover_required=False,
                operating_mode_change_required=False,
                intermediate_restore_required=False,
                continues_automatic_regulation=True,
                write_count_boot=self._write_count_boot,
                original_snapshot_digest=(
                    self._original or {}).get("capture_sha256"),
                snapshot=self._public_actual(current))

    def activate_reference(self, payload: Mapping[str, Any] | None = None
                           ) -> dict[str, Any]:
        """Explicitly activate the stored desired reference while active.

        The stored desired reference is a draft until this explicit operator
        action.  Activation uses the same fresh preflight, ownership renewal,
        change-only writes, per-boot/authorization budget and restoration
        reserve as every other autonomous write.  It never changes the
        captured original restoration obligation.
        """
        with self._lock:
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning mode supports only Start EMS "
                    "and Stop & Restore; activate-reference is only for "
                    "permanent autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Activate reference requires verified active autonomous "
                    "regulation; use Start EMS or Manual Control / return to "
                    f"autonomous from state {state!r}",
                    [f"state_{state}"])
            try:
                desired = self._current_desired()
            except (DesiredConfigError, KeyError, TypeError) as exc:
                return self._blocked_result(
                    "desired_profile_invalid", str(exc))
            # Compare the operator's confirmed values with the same local
            # copy used for dispatch, even if another editor saves later.
            expected = self._validated_profile((payload or {}).get("expected_desired"))
            if expected != desired:
                return self._blocked_result(
                    "reference_confirmation_mismatch",
                    "Refresh and confirm the current stored reference before activation.",
                    ["reference_confirmation_mismatch"])
            try:
                previous_active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for reference "
                    f"activation: {lease_reason or 'ownership_not_held'}; no "
                    "write was sent",
                    [lease_reason or "ownership_not_held"])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            if not self._profile_matches(snapshot, previous_active):
                return self._blocked_result(
                    "external_operator_change_detected",
                    "Current inverter settings differ from the active applied "
                    "reference; use Manual Control to reconcile and never "
                    "overwrite an external change automatically",
                    ["external_operator_change_detected"])
            blockers = self._preflight(
                snapshot, read_blockers, authorization, desired)
            if blockers:
                self._emit("autonomous_reference_activation_blocked",
                           "warning", {
                    "error_category": "preflight_blocked",
                    "blockers": list(blockers),
                    "active_profile": dict(previous_active),
                    "stored_desired": dict(desired),
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Activate reference blocked by fresh preflight/safety "
                    "requirements; no write was sent",
                    blockers)
            if desired == previous_active:
                if not self._profile_matches(snapshot, previous_active):
                    return self._blocked_result(
                        "external_operator_change_detected",
                        "Current inverter settings differ from the active "
                        "reference; no automatic overwrite was sent",
                        ["external_operator_change_detected"])
                self._state["active_profile"] = dict(previous_active)
                self._last_verified_actual = self._public_actual(snapshot)
                self._last_verified_at = _utc_iso(self.wall_clock)
                self._last_verified_operating_state = snapshot.get(
                    "operating_state")
                self._mark_supervision_success()
                if not self._persist():
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Reference verification state could not be durably "
                        "persisted; fail-closed blocking applied",
                        ["state_persistence_failed"])
                return self._result(
                    "success",
                    message="Stored reference is already active; no write sent",
                    no_change=True, changed=False,
                    physical_transmission=False,
                    active_profile=dict(previous_active),
                    snapshot=self._public_actual(snapshot))
            writes_before = self._write_count_boot
            ok, current, apply_result = self._apply_desired_profile(
                authorization, desired, snapshot)
            performed_writes = max(0, self._write_count_boot - writes_before)
            if not ok:
                category = str(
                    apply_result.get("error_category") or
                    "reference_activation_failed")
                message = str(apply_result.get("message") or category)
                if self._unresolved_write:
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = category
                    self._state["last_preflight_blockers"] = [category]
                    if self._state.get("ownership_held"):
                        self._ownership_release(
                            "reference_activation_failed", best_effort=True)
                elif performed_writes:
                    self._state["last_preflight_blockers"] = [category]
                self._persist()
                self._emit("autonomous_reference_activation_blocked",
                           "warning", {
                    "error_category": category,
                    "message": message,
                    "blockers": [category],
                    "active_profile": dict(previous_active),
                    "stored_desired": dict(desired),
                    "write_count_boot": self._write_count_boot,
                    "performed_writes": performed_writes,
                    "physical_transmission": bool(
                        apply_result.get("physical_transmission")),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure", error_category=category, message=message,
                    blockers=[category],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            self._state["state"] = STATE_ACTIVE
            self._state["reason"] = (
                "active_fixed_passive_reference_activated"
                if performed_writes else
                "active_fixed_passive_reference_adopted")
            self._state["active_profile"] = dict(desired)
            self._state["last_preflight_blockers"] = []
            self._last_verified_actual = self._public_actual(current)
            self._last_verified_at = _utc_iso(self.wall_clock)
            self._last_verified_operating_state = current.get(
                "operating_state")
            self._mark_supervision_success()
            if not self._persist():
                return self._result(
                    "failure",
                    error_category="state_persistence_failed",
                    message="Reference activation state could not be durably "
                            "persisted; fail-closed blocking applied",
                    blockers=["state_persistence_failed"],
                    physical_transmission=bool(
                        apply_result.get("physical_transmission")))
            self._emit("autonomous_reference_activated", "info", {
                "state": STATE_ACTIVE,
                "previous_active_profile": dict(previous_active),
                "active_profile": dict(desired),
                "change_only": True,
                "performed_writes": performed_writes,
                "write_count_boot": self._write_count_boot,
                "restoration_required": bool(
                    self._state.get("restoration_required")),
                "original_snapshot_digest": (
                    self._original or {}).get("capture_sha256"),
                "physical_transmission": bool(
                    apply_result.get("physical_transmission")),
                "message": (
                    "Stored Fixed Passive reference activated with verified "
                    "change-only write; restoration obligation preserved"),
            })
            return self._result(
                "success",
                message=(
                    "Stored Fixed Passive reference activated and verified; "
                    "restoration obligation preserved"
                    if performed_writes else
                    "Current inverter settings already match the stored "
                    "reference; adopted without a write"),
                no_change=performed_writes == 0,
                changed=performed_writes > 0,
                physical_transmission=bool(
                    apply_result.get("physical_transmission")),
                active_profile=dict(desired),
                previous_active_profile=dict(previous_active),
                write_count_boot=self._write_count_boot,
                original_snapshot_digest=(
                    self._original or {}).get("capture_sha256"),
                snapshot=self._public_actual(current))

    def pause_ems(self) -> dict[str, Any]:
        with self._lock:
            persistence_blocked = self._persistence_blocked_result()
            if persistence_blocked is not None:
                return persistence_blocked
            state = self._state.get("state")
            if state == STATE_RECOVERY_REQUIRED or self._unresolved_write or \
                    self._state.get("restoration_failed"):
                blockers = ["recovery_required"]
                if self._state.get("restoration_failed"):
                    blockers.append("restoration_failed")
                return self._blocked_result(
                    "recovery_required",
                    "Pause refused while unresolved recovery/restoration "
                    "failure requires reconciliation",
                    blockers)
            if state in (STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING):
                return self._blocked_result(
                    "execution_state_invalid",
                    f"Pause refused during transitional state {state!r}",
                    [f"state_{state}"])
            if state in (STATE_PAUSED, STATE_MONITORING):
                return self._result(
                    "success", message="EMS is already paused/monitoring",
                    no_change=True)
            released = self._ownership_release("operator_pause_ems",
                                               best_effort=False)
            if not released:
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "ownership_release_failed"
                self._persist()
                return self._blocked_result(
                    "ownership_release_failed",
                    "Could not release autonomous ownership; existing ownership "
                    "left intact, no settings changed",
                    ["ownership_release_failed"])
            self._state["state"] = STATE_PAUSED
            self._state["reason"] = "paused_by_operator"
            self._state["last_preflight_blockers"] = []
            self._persist()
            self._emit("autonomous_ems_paused", "info", {
                "reason": "operator_pause_ems",
                "settings_changed": False,
                "restoration_obligation_preserved": bool(
                    self._state.get("restoration_required")),
                "physical_transmission": False,
            })
            return self._result(
                "success",
                message="EMS paused; settings unchanged and restoration "
                        "obligation preserved",
                settings_changed=False, physical_transmission=False)

    def _manual_handover_ownership_blockers(self) -> list[str]:
        """Read-only ownership conflict/status blockers for monitoring handover."""
        blockers: list[str] = []
        local_blockers, _ = self._readiness_local_ownership_blockers()
        gateway_blockers, _ = self._readiness_gateway_ownership_blockers()
        for blocker in (*local_blockers, *gateway_blockers):
            if blocker not in blockers:
                blockers.append(blocker)
        return blockers

    def manual_control(self) -> dict[str, Any]:
        with self._lock:
            persistence_blocked = self._persistence_blocked_result()
            if persistence_blocked is not None:
                return persistence_blocked
            state = self._state.get("state")
            if state in (STATE_RECOVERY_REQUIRED, STATE_FAULT) or \
                    self._unresolved_write or \
                    self._state.get("restoration_failed"):
                blockers = ["recovery_required"]
                if state == STATE_FAULT:
                    blockers.append("state_fault")
                if self._state.get("restoration_failed"):
                    blockers.append("restoration_failed")
                return self._blocked_result(
                    "recovery_required",
                    "Manual handover requires recovery/restoration "
                    "reconciliation first",
                    blockers)
            if state in (STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING):
                return self._blocked_result(
                    "execution_state_invalid",
                    f"Manual handover refused during transitional state "
                    f"{state!r}",
                    [f"state_{state}"])
            if state == STATE_MONITORING:
                ownership_blockers = \
                    self._manual_handover_ownership_blockers()
                if ownership_blockers:
                    conflict = any(
                        blocker in (
                            "ownership_conflict",
                            "gateway_command_ownership_conflict")
                        for blocker in ownership_blockers)
                    return self._blocked_result(
                        "ownership_conflict" if conflict
                        else ownership_blockers[0],
                        "Manual handover blocked by ownership conflict or "
                        "unavailable ownership status; no write was sent",
                        ownership_blockers)
            if self._state.get("ownership_held"):
                # Persist the handover intent before releasing the lease so an
                # interruption between release and final state persistence can
                # never leave durable ACTIVE state that auto-reactivates on
                # restart. Ownership itself remains held until release returns.
                self._state["state"] = STATE_MANUAL_OWNERSHIP
                self._state["reason"] = "manual_control_handover_pending"
                if not self._persist():
                    return self._persistence_blocked_result() or \
                        self._blocked_result(
                            "state_persistence_failed",
                            "Manual handover intent could not be durably "
                            "persisted; no write was sent",
                            ["state_persistence_failed"])
                if not self._ownership_release("manual_control_handover",
                                               best_effort=False):
                    # Existing ownership remains intact; explicit fail-closed
                    # state, never claim handover completed.
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "manual_handover_release_failed"
                    self._persist()
                    return self._blocked_result(
                        "ownership_release_failed",
                        "Manual handover failed; autonomous ownership remains "
                        "intact and no write was sent",
                        ["ownership_release_failed"])
            self._state["state"] = STATE_MANUAL_OWNERSHIP
            self._state["reason"] = "manual_control_handover_ready"
            self._state["last_preflight_blockers"] = []
            if not self._persist():
                return self._persistence_blocked_result() or \
                    self._blocked_result(
                        "state_persistence_failed",
                        "Manual handover state could not be durably persisted; "
                        "no write was performed",
                        ["state_persistence_failed"])
            self._emit("autonomous_manual_handover_ready", "info", {
                "autonomous_writes_stopped": True,
                "ownership_released": not bool(
                    self._state.get("ownership_held")),
                "restoration_obligation_preserved": bool(
                    self._state.get("restoration_required")),
                "physical_transmission": False,
            })
            return self._result(
                "success",
                message="Manual ownership ready; autonomous writes stopped and "
                        "ownership released to Inverter Control",
                manual_handover_ready=True,
                physical_transmission=False)

    def release_manual_ownership(self) -> dict[str, Any]:
        """Release idle manual ownership to clean Local monitoring, no writes."""
        with self._lock:
            persistence_blocked = self._persistence_blocked_result()
            if persistence_blocked is not None:
                return persistence_blocked
            if self._unresolved_write:
                return self._blocked_result(
                    "recovery_required",
                    "Cannot release manual ownership while an unresolved "
                    "physical write requires reconciliation",
                    ["recovery_required", "unresolved_write"])
            if self._state.get("restoration_failed"):
                return self._blocked_result(
                    "restoration_failed",
                    "Cannot release manual ownership while restoration "
                    "failure reconciliation/restoration is outstanding",
                    ["recovery_required", "restoration_failed"])
            if self._restoration_obligation_present():
                return self._blocked_result(
                    "restoration_obligation_active",
                    "Cannot release manual ownership to Local while "
                    "restoration obligations remain; resolve restoration first",
                    ["restoration_obligation_active"])
            state = self._state.get("state")
            if state != STATE_MANUAL_OWNERSHIP:
                return self._blocked_result(
                    "not_in_manual_ownership",
                    f"Manual ownership release requires manual_ownership state; "
                    f"current state is {state!r}",
                    [f"state_{state}"])
            if self._state.get("ownership_held") or \
                    self._state.get("gateway_ownership"):
                return self._blocked_result(
                    "ownership_active",
                    "Cannot release manual ownership while controller "
                    "ownership is still held",
                    ["ownership_active"])
            ownership_blockers = self._manual_handover_ownership_blockers()
            if ownership_blockers:
                conflict = any(
                    blocker in (
                        "ownership_conflict",
                        "gateway_command_ownership_conflict")
                    for blocker in ownership_blockers)
                return self._blocked_result(
                    "ownership_conflict" if conflict else ownership_blockers[0],
                    "Cannot release manual ownership while an ownership lease "
                    "remains active or ownership status is unavailable",
                    ownership_blockers)
            self._state["state"] = STATE_MONITORING
            self._state["reason"] = "manual_ownership_released_to_local"
            self._state["active_profile"] = None
            self._state["last_preflight_blockers"] = []
            self._state["ownership_held"] = False
            self._state["gateway_ownership"] = None
            if not self._persist():
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "state_persistence_failed"
                self._state["last_preflight_blockers"] = [
                    "state_persistence_failed"]
                return self._persistence_blocked_result() or \
                    self._blocked_result(
                        "state_persistence_failed",
                        "Manual ownership release state could not be durably "
                        "persisted; fail-closed blocking applied",
                        ["state_persistence_failed"])
            self._emit("autonomous_manual_ownership_released_to_local", "info", {
                "state": STATE_MONITORING,
                "reason": "manual_ownership_released_to_local",
                "physical_transmission": False,
                "restoration_obligation_preserved": False,
                "no_automatic_retry": True,
            })
            return self._result(
                "success",
                message=(
                    "Idle manual ownership released to clean Local monitoring; "
                    "no inverter write was performed"),
                physical_transmission=False)

    @staticmethod
    def _feed_in_limit_target(payload: Any) -> tuple[dict[str, int], list[int]]:
        if not isinstance(payload, Mapping):
            raise ValueError("feed-in limit payload must be an object")
        unknown = sorted(set(payload) - {"mode", "power_w"})
        if unknown:
            raise ValueError(
                "Unsupported feed-in limit field(s): " + ", ".join(unknown))
        mode = payload.get("mode")
        power_w = payload.get("power_w")
        if isinstance(mode, bool) or not isinstance(mode, int):
            raise ValueError("mode must be an integer 0 or 1")
        if isinstance(power_w, bool) or not isinstance(power_w, int):
            raise ValueError("power_w must be an integer")
        if mode not in (0, 1):
            raise ValueError("mode must be 0 or 1")
        if power_w < 0 or power_w > 500 or power_w % 100 != 0:
            raise ValueError("power_w must be 0..500 W in 100 W steps")
        return {"mode": mode, "power_w": power_w}, [
            mode, power_w // 100]

    @staticmethod
    def _feed_in_limit_words_valid(raw_words: Any) -> bool:
        return bool(
            isinstance(raw_words, (list, tuple)) and len(raw_words) == 2 and
            all(not isinstance(word, bool) and isinstance(word, int) and
                0 <= word <= 0xFFFF for word in raw_words))

    def _feed_in_limit_restoration_record(
            self) -> tuple[dict[str, Any] | None, list[int] | None]:
        record = self._state.get("feed_in_limit_restoration")
        if not isinstance(record, Mapping):
            return None, None
        if record.get("register_address") not in (None, 0x1023):
            return None, None
        if record.get("width") not in (None, 2):
            return None, None
        words = record.get("raw_words")
        if not self._feed_in_limit_words_valid(words):
            return None, None
        return dict(record), [int(word) for word in words]

    def _capture_feed_in_limit_restoration(
            self, pre_write_words: list[int], written_words: list[int]
    ) -> dict[str, Any]:
        record = {
            "register_address": 0x1023,
            "register_hex": "0x1023",
            "width": 2,
            "raw_words": list(pre_write_words),
            "pre_write_words": list(pre_write_words),
            "written_words": list(written_words),
            "captured_at": _utc_iso(self.wall_clock),
            "source": "fresh_direct_gateway_readback_before_feed_in_limit_write",
            "no_automatic_retry": True,
        }
        self._state["feed_in_limit_restoration"] = record
        self._state["feed_in_limit_restoration_required"] = True
        self._state["feed_in_limit_restoration_verified"] = False
        return record

    def _feed_in_limit_restore_profile(self) -> dict[str, int]:
        active = self._stored_active_profile()
        if active is not None:
            return active
        return self._current_desired()

    def apply_feed_in_limit(self, payload: Mapping[str, Any] | None = None
                            ) -> dict[str, Any]:
        """Apply one guarded 0x1023/2 feed-in limitation block."""
        with self._lock:
            try:
                desired, words = self._feed_in_limit_target(
                    dict(payload or {}) if isinstance(payload, Mapping)
                    else payload)
            except (TypeError, ValueError) as exc:
                return self._blocked_result(
                    "feed_in_limit_value_not_allowed", str(exc),
                    ["feed_in_limit_value_not_allowed"])
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning supports only Start EMS and "
                    "Stop & Restore; feed-in limitation apply requires "
                    "permanent autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            scope = self._authorization_scope(authorization, 0x1023)
            if scope is None or scope.get("kind") != "feed_in_limit":
                return self._blocked_result(
                    "feed_in_limit_scope_missing",
                    "Authorization does not include the feed_in_limit scope",
                    ["feed_in_limit_scope_missing"])
            if not _scope_words_valid(scope, list(words)):
                return self._blocked_result(
                    "feed_in_limit_value_not_allowed",
                    "Feed-in limitation value is outside the authorized "
                    "scope bounds",
                    ["feed_in_limit_value_not_allowed"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Feed-in limitation apply requires verified active "
                    f"autonomous regulation (current state {state!r})",
                    [f"state_{state}"])
            if self._state.get("feed_in_limit_restoration_required"):
                return self._blocked_result(
                    "feed_in_limit_restoration_required",
                    "Restore the existing captured feed-in limitation value "
                    "before applying another write",
                    ["feed_in_limit_restoration_required"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for feed-in "
                    f"limitation apply: {lease_reason or 'ownership_not_held'}; "
                    "no write was sent",
                    [lease_reason or "ownership_not_held"])
            try:
                active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            if not self._profile_matches(snapshot, active):
                return self._blocked_result(
                    "external_operator_change_detected",
                    "Current inverter settings differ from the active applied "
                    "reference; use Manual Control to reconcile and never "
                    "overwrite an external change automatically",
                    ["external_operator_change_detected"])
            mode_value = active.get("mode")
            applicability, qualification = self._function_mode_applicability(
                "feed_in_limit", mode_value)
            if applicability != MODE_APPLICABLE:
                return self._blocked_result(
                    "operating_mode_applicability_not_verified",
                    "Feed-in limitation is not verified applicable in the "
                    f"current device/firmware operating mode {mode_value!r}; "
                    "no write was sent",
                    ["operating_mode_applicability_not_verified"])
            mode_warnings = []
            if qualification and qualification.get("experimental"):
                mode_warnings.append(
                    "feed_in_limit_passive_electrical_effectiveness_unverified")
            blockers = self._preflight(
                snapshot, read_blockers, authorization, active)
            if blockers:
                self._emit("autonomous_feed_in_limit_blocked", "warning", {
                    "error_category": "preflight_blocked",
                    "blockers": list(blockers),
                    "desired": desired,
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Feed-in limitation apply blocked by fresh preflight/"
                    "safety requirements; no write was sent", blockers)
            pre = self._read_feed_in_limit_direct()
            if not pre.ok or not self._feed_in_limit_words_valid(
                    pre.raw_words):
                return self._blocked_result(
                    "feed_in_limit_readback_unavailable",
                    "Fresh pre-write FC03 readback of 0x1023/2 was not "
                    "available; no write was sent",
                    ["feed_in_limit_readback_unavailable"])
            pre_words = [int(word) for word in pre.raw_words]
            if not _scope_words_valid(scope, list(pre_words)):
                return self._blocked_result(
                    "feed_in_limit_restoration_target_invalid",
                    "Current 0x1023/2 value is outside the authorized scope; "
                    "cannot capture a valid restoration target",
                    ["feed_in_limit_restoration_target_invalid"])
            if pre_words == list(words):
                return self._result(
                    "success",
                    message="Feed-in limitation already matches; no write sent",
                    no_change=True, changed=False,
                    physical_transmission=False,
                    desired=desired, raw_words=list(words),
                    written_words=list(words),
                    feed_in_limit_restoration_required=bool(
                        self._state.get("feed_in_limit_restoration_required")))
            previous_feed_state = {
                key: copy.deepcopy(self._state.get(key))
                for key in (
                    "feed_in_limit_restoration",
                    "feed_in_limit_restoration_required",
                    "feed_in_limit_restoration_verified")
            }
            record = self._capture_feed_in_limit_restoration(pre_words, words)
            if not self._persist():
                for key, value in previous_feed_state.items():
                    self._state[key] = value
                return self._blocked_result(
                    "state_persistence_failed",
                    "Feed-in limitation restoration target could not be "
                    "durably persisted; no write was sent",
                    ["state_persistence_failed"])
            result = self._write_words(
                authorization, 0x1023, list(words),
                pre_write_words=pre_words, desired=active,
                restoration_target=None, enforce_cooldown=False)
            if result.get("request_status") != "success":
                category = str(
                    result.get("error_category") or
                    "feed_in_limit_apply_failed")
                message = str(result.get("message") or category)
                if self._unresolved_write is None and \
                        result.get("physical_transmission") is not True:
                    for key, value in previous_feed_state.items():
                        self._state[key] = value
                if self._unresolved_write is not None and \
                        self._state.get("ownership_held"):
                    self._ownership_release(
                        "feed_in_limit_apply_failed", best_effort=True)
                self._persist()
                self._emit("autonomous_feed_in_limit_blocked", "warning", {
                    "error_category": category,
                    "message": message,
                    "blockers": [category],
                    "desired": desired,
                    "raw_words": list(words),
                    "physical_transmission": bool(
                        result.get("physical_transmission")),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure", error_category=category, message=message,
                    blockers=[category],
                    physical_transmission=bool(
                        result.get("physical_transmission")))
            self._state["last_preflight_blockers"] = []
            self._persist()
            self._emit("autonomous_feed_in_limit_applied", "info", {
                "register_address": 0x1023,
                "register_hex": "0x1023",
                "desired": desired,
                "raw_words": list(words),
                "previous_words": pre_words,
                "feed_in_limit_restoration": dict(record),
                "warnings": list(mode_warnings),
                "writes_sent": 1,
                "write_count_boot": self._write_count_boot,
                "no_automatic_retry": True,
                "physical_transmission": True,
                "message": "Feed-in limitation applied and readback verified",
            })
            return self._result(
                "success",
                message="Feed-in limitation applied and readback verified",
                desired=desired, raw_words=list(words),
                written_words=list(words), previous_words=pre_words,
                readback_raw_words=result.get("readback_raw_words"),
                feed_in_limit_restoration=dict(record),
                feed_in_limit_restoration_required=True,
                warnings=list(mode_warnings),
                physical_transmission=bool(
                    result.get("physical_transmission")))

    def restore_feed_in_limit(self, payload: Mapping[str, Any] | None = None
                              ) -> dict[str, Any]:
        """Restore the captured pre-write 0x1023/2 feed-in block explicitly."""
        with self._lock:
            authorization, blocked = self._restoration_authorization()
            if blocked is not None:
                return blocked
            if self._unresolved_write:
                return self._blocked_result(
                    "recovery_required",
                    "Feed-in restoration refused while an unresolved write "
                    "requires operator reconciliation; no automatic retry",
                    ["recovery_required"])
            if not self._state.get("feed_in_limit_restoration_required"):
                return self._blocked_result(
                    "feed_in_limit_restoration_not_required",
                    "No captured feed-in limitation restoration obligation "
                    "is present",
                    ["feed_in_limit_restoration_not_required"])
            record, target_words = self._feed_in_limit_restoration_record()
            if record is None or target_words is None:
                return self._blocked_result(
                    "feed_in_limit_restoration_snapshot_invalid",
                    "Captured feed-in limitation restoration snapshot is "
                    "missing or invalid",
                    ["feed_in_limit_restoration_snapshot_invalid"])
            scope = self._authorization_scope(authorization, 0x1023)
            if scope is None or scope.get("kind") != "feed_in_limit":
                return self._blocked_result(
                    "feed_in_limit_scope_missing",
                    "Authorization does not include the feed_in_limit scope",
                    ["feed_in_limit_scope_missing"])
            if not _scope_words_valid(scope, list(target_words)):
                return self._blocked_result(
                    "feed_in_limit_value_not_allowed",
                    "Captured feed-in limitation restoration value is outside "
                    "the authorized scope bounds",
                    ["feed_in_limit_value_not_allowed"])
            state = self._state.get("state")
            allowed_states = (
                STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
                STATE_COMMUNICATION_LOST, STATE_FAULT)
            if state not in allowed_states:
                return self._blocked_result(
                    "restoration_state_invalid",
                    "Feed-in limitation restore is not available from state "
                    f"{state!r}",
                    ["restoration_state_invalid"])
            acquired_here = False
            if not self._state.get("ownership_held"):
                generation = int(self._state.get("generation", 0)) + 1
                self._state["generation"] = generation
                try:
                    self._ensure_clients(authorization)
                    self._ownership_acquire(
                        generation=generation,
                        reason="Feed-in limitation restoration ownership")
                    acquired_here = True
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._persist()
                    self._emit("autonomous_feed_in_limit_restore_blocked",
                               "warning", {
                        "category": category, "message": str(exc),
                        "existing_ownership_preserved": True,
                        "physical_transmission": False,
                    })
                    return self._blocked_result(
                        category,
                        "Feed-in limitation restore could not acquire "
                        "exclusive ownership; existing ownership was left "
                        "intact and no write was sent",
                        [category])
            else:
                try:
                    self._ownership_renew(
                        "Feed-in limitation restoration ownership renewal")
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._state["last_preflight_blockers"] = [category]
                    self._persist()
                    return self._blocked_result(
                        category,
                        "Feed-in limitation restore could not renew exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            try:
                try:
                    profile = self._feed_in_limit_restore_profile()
                except DesiredConfigError as exc:
                    if acquired_here:
                        self._ownership_release(
                            "feed_in_limit_restoration_profile_invalid",
                            best_effort=True)
                    return self._blocked_result(
                        "desired_profile_invalid", str(exc),
                        ["desired_profile_invalid"])
                snapshot, read_blockers, comm_failure = \
                    self._read_fresh_snapshot(
                        read_client=self._readiness_read_client())
                if comm_failure:
                    self._mark_communication_failure()
                blockers = self._preflight(
                    snapshot, read_blockers, authorization, profile)
                if blockers:
                    self._state["last_preflight_blockers"] = blockers
                    self._state["reason"] = \
                        "feed_in_limit_restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "feed_in_limit_restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "preflight_blocked",
                        "Feed-in limitation restore blocked by fresh "
                        "preflight/safety requirements; no write was sent",
                        blockers)
                pre = self._read_feed_in_limit_direct()
                if not pre.ok or not self._feed_in_limit_words_valid(
                        pre.raw_words):
                    if acquired_here:
                        self._ownership_release(
                            "feed_in_limit_restoration_readback_unavailable",
                            best_effort=True)
                    return self._blocked_result(
                        "feed_in_limit_readback_unavailable",
                        "Fresh pre-restore FC03 readback of 0x1023/2 was not "
                        "available; no write was sent",
                        ["feed_in_limit_readback_unavailable"])
                pre_words = [int(word) for word in pre.raw_words]
                result = None
                if pre_words != list(target_words):
                    result = self._write_words(
                        authorization, 0x1023, list(target_words),
                        pre_write_words=pre_words, desired=profile,
                        restoration_target=None, restoration_write=True)
                    if result.get("request_status") != "success":
                        category = str(
                            result.get("error_category") or
                            "feed_in_limit_restoration_failed")
                        message = str(result.get("message") or category)
                        self._state["last_preflight_blockers"] = [category]
                        self._state["reason"] = category
                        if acquired_here or self._unresolved_write is not None:
                            self._ownership_release(
                                "feed_in_limit_restoration_failed",
                                best_effort=True)
                        self._persist()
                        self._emit(
                            "autonomous_feed_in_limit_restore_blocked",
                            "warning", {
                                "error_category": category,
                                "message": message,
                                "blockers": [category],
                                "target_words": list(target_words),
                                "physical_transmission": bool(
                                    result.get("physical_transmission")),
                                "no_automatic_retry": True,
                            })
                        return self._result(
                            "failure", error_category=category,
                            message=message, blockers=[category],
                            physical_transmission=bool(
                                result.get("physical_transmission")))
                    final = self._read_feed_in_limit_direct()
                    if not final.ok or \
                            [int(w) for w in (final.raw_words or [])] != \
                            list(target_words):
                        self._register_unresolved_write(
                            0x1023, list(target_words), pre_words,
                            str(uuid.uuid4()),
                            "restoration_fresh_readback_failed",
                            "Fresh feed-in restoration readback failed "
                            "after command")
                        if acquired_here or self._state.get("ownership_held"):
                            self._ownership_release(
                                "feed_in_limit_restoration_readback_failed",
                                best_effort=True)
                        return self._blocked_result(
                            "restoration_readback_failed",
                            "Fresh readback after feed-in restoration "
                            "command failed; no retry",
                            ["restoration_readback_failed"])
                now_iso = _utc_iso(self.wall_clock)
                updated_record = dict(record)
                updated_record["verified"] = True
                updated_record["restored_at"] = now_iso
                self._state["feed_in_limit_restoration"] = updated_record
                self._state["feed_in_limit_restoration_required"] = False
                self._state["feed_in_limit_restoration_verified"] = True
                self._state["last_preflight_blockers"] = []
                self._mark_execution_verified()
                if acquired_here:
                    self._ownership_release(
                        "feed_in_limit_restoration_complete",
                        best_effort=True)
                if not self._persist():
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Feed-in restoration was verified but its state could "
                        "not be durably persisted; fail-closed blocking "
                        "applied",
                        ["state_persistence_failed"],
                        physical_transmission=bool(
                            result.get("physical_transmission")
                            if isinstance(result, Mapping) else False))
                self._emit("autonomous_feed_in_limit_restored", "info", {
                    "register_address": 0x1023,
                    "register_hex": "0x1023",
                    "restored_words": list(target_words),
                    "previous_words": pre_words,
                    "feed_in_limit_restoration": updated_record,
                    "physical_transmission": bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False),
                    "no_automatic_retry": True,
                    "message": "Feed-in limitation restored and verified",
                })
                return self._result(
                    "success",
                    message="Feed-in limitation restored and verified",
                    restored_words=list(target_words),
                    previous_words=pre_words,
                    readback_raw_words=(
                        (result or {}).get("readback_raw_words")
                        if isinstance(result, Mapping) else
                        list(target_words)),
                    feed_in_limit_restoration=updated_record,
                    feed_in_limit_restoration_required=False,
                    feed_in_limit_restoration_verified=True,
                    physical_transmission=bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False))
            except Exception as exc:
                if acquired_here or self._state.get("ownership_held"):
                    self._ownership_release(
                        "feed_in_limit_restoration_exception",
                        best_effort=True)
                self._state["last_preflight_blockers"] = [
                    "feed_in_limit_restoration_exception"]
                self._state["reason"] = "feed_in_limit_restoration_exception"
                self._persist()
                self._emit(
                    "autonomous_feed_in_limit_restore_blocked", "warning", {
                        "error_category":
                            "feed_in_limit_restoration_exception",
                        "message": f"{type(exc).__name__}: {exc}"[:300],
                        "existing_restoration_obligation_preserved": True,
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
                return self._blocked_result(
                    "feed_in_limit_restoration_exception",
                    f"Feed-in limitation restore failed: "
                    f"{type(exc).__name__}: {exc}"[:300],
                    ["feed_in_limit_restoration_exception"])

    @staticmethod
    def _power_factor_target(payload: Any) -> tuple[dict[str, Any], int]:
        if not isinstance(payload, Mapping):
            raise ValueError("power factor payload must be an object")
        unknown = sorted(set(payload) - {
            "power_factor", "power_factor_pu", "reactive_mode"})
        if unknown:
            raise ValueError(
                "Unsupported power factor field(s): " + ", ".join(unknown))
        if "power_factor" in payload and "power_factor_pu" in payload:
            raise ValueError(
                "Specify only one of power_factor or power_factor_pu")
        value = (payload.get("power_factor")
                 if "power_factor" in payload
                 else payload.get("power_factor_pu"))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("power_factor must be numeric p.u.")
        power_factor = float(value)
        if not math.isfinite(power_factor):
            raise ValueError("power_factor must be finite")
        reactive_mode = payload.get("reactive_mode", "pf")
        if reactive_mode is not None:
            if not isinstance(reactive_mode, str) or \
                    reactive_mode.strip().lower() not in (
                        "pf", "power_factor", "power-factor",
                        "pf_mode", "pf-mode"):
                raise ValueError(
                    "reactive_mode must select PF mode for apply-power-factor")
        raw = int(round(power_factor * 100.0))
        if abs(raw) < _REMOTE_POWER_BLOCK_MIN_PF_MAGNITUDE or abs(raw) > 100:
            raise ValueError(
                "power_factor must be within 0.80..1.00 p.u. magnitude")
        desired = {
            "power_factor": power_factor,
            "power_factor_raw": raw,
            "reactive_mode": "pf",
        }
        return desired, raw

    @staticmethod
    def _power_factor_words_valid(raw_words: Any) -> bool:
        return bool(
            isinstance(raw_words, (list, tuple)) and len(raw_words) == 5 and
            all(not isinstance(word, bool) and isinstance(word, int) and
                0 <= word <= 0xFFFF for word in raw_words))

    def _power_factor_restoration_record(
            self) -> tuple[dict[str, Any] | None, list[int] | None]:
        record = self._state.get("power_factor_restoration")
        if not isinstance(record, Mapping):
            return None, None
        if record.get("register_address") not in (None, 0x1105):
            return None, None
        if record.get("width") not in (None, 5):
            return None, None
        words = record.get("raw_words")
        if not self._power_factor_words_valid(words):
            return None, None
        return dict(record), [int(word) for word in words]

    def _capture_power_factor_restoration(
            self, pre_write_words: list[int], written_words: list[int]
    ) -> dict[str, Any]:
        record = {
            "register_address": 0x1105,
            "register_hex": "0x1105",
            "width": 5,
            "raw_words": list(pre_write_words),
            "pre_write_words": list(pre_write_words),
            "written_words": list(written_words),
            "captured_at": _utc_iso(self.wall_clock),
            "source": "fresh_direct_gateway_readback_before_power_factor_write",
            "no_automatic_retry": True,
        }
        self._state["power_factor_restoration"] = record
        self._state["power_factor_restoration_required"] = True
        self._state["power_factor_restoration_verified"] = False
        return record

    def _power_factor_restore_profile(self) -> dict[str, int]:
        active = self._stored_active_profile()
        if active is not None:
            return active
        return self._current_desired()

    def apply_power_factor(self, payload: Mapping[str, Any] | None = None
                           ) -> dict[str, Any]:
        """Apply one guarded 0x1105/5 PF-mode remote power block."""
        with self._lock:
            try:
                desired, raw_pf = self._power_factor_target(
                    dict(payload or {}) if isinstance(payload, Mapping)
                    else payload)
            except (TypeError, ValueError) as exc:
                return self._blocked_result(
                    "power_factor_value_not_allowed", str(exc),
                    ["power_factor_value_not_allowed"])
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning supports only Start EMS and "
                    "Stop & Restore; power factor apply requires permanent "
                    "autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            scope = self._authorization_scope(authorization, 0x1105)
            if scope is None or scope.get("kind") != "remote_power_block":
                return self._blocked_result(
                    "power_factor_scope_missing",
                    "Authorization does not include the remote_power_block "
                    "scope",
                    ["power_factor_scope_missing"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Power factor apply requires verified active autonomous "
                    f"regulation (current state {state!r})",
                    [f"state_{state}"])
            if self._state.get("power_factor_restoration_required"):
                return self._blocked_result(
                    "power_factor_restoration_required",
                    "Restore the existing captured remote power block before "
                    "applying another power factor write",
                    ["power_factor_restoration_required"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for power factor "
                    f"apply: {lease_reason or 'ownership_not_held'}; no write "
                    "was sent",
                    [lease_reason or "ownership_not_held"])
            try:
                active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            if not self._profile_matches(snapshot, active):
                return self._blocked_result(
                    "external_operator_change_detected",
                    "Current inverter settings differ from the active applied "
                    "reference; use Manual Control to reconcile and never "
                    "overwrite an external change automatically",
                    ["external_operator_change_detected"])
            mode_value = active.get("mode")
            applicability, _qualification = self._function_mode_applicability(
                "power_factor_target", mode_value)
            if applicability != MODE_APPLICABLE:
                return self._blocked_result(
                    "operating_mode_applicability_not_verified",
                    "Power-factor target is not verified applicable in the "
                    f"current device/firmware operating mode {mode_value!r}; "
                    "no write was sent",
                    ["operating_mode_applicability_not_verified"])
            blockers = self._preflight(
                snapshot, read_blockers, authorization, active)
            if blockers:
                self._emit("autonomous_power_factor_blocked", "warning", {
                    "error_category": "preflight_blocked",
                    "blockers": list(blockers),
                    "desired": desired,
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Power factor apply blocked by fresh preflight/safety "
                    "requirements; no write was sent", blockers)
            pre = self._read_power_factor_block_direct()
            if not pre.ok or not self._power_factor_words_valid(pre.raw_words):
                return self._blocked_result(
                    "power_factor_readback_unavailable",
                    "Fresh pre-write FC03 readback of 0x1105/5 was not "
                    "available; no write was sent",
                    ["power_factor_readback_unavailable"])
            pre_words = [int(word) for word in pre.raw_words]
            if not _scope_words_valid(scope, list(pre_words)):
                return self._blocked_result(
                    "power_factor_restoration_target_invalid",
                    "Current 0x1105/5 value is outside the authorized scope; "
                    "cannot capture a valid restoration target",
                    ["power_factor_restoration_target_invalid"])
            words = [0x0006, pre_words[1], pre_words[2], pre_words[3],
                     raw_pf & 0xFFFF]
            if not _scope_words_valid(scope, list(words)):
                return self._blocked_result(
                    "power_factor_value_not_allowed",
                    "Constructed PF-mode 0x1105/5 block is outside the "
                    "authorized remote_power_block scope bounds/consistency",
                    ["power_factor_value_not_allowed"])
            if pre_words == list(words):
                return self._result(
                    "success",
                    message="Power factor already matches; no write sent",
                    no_change=True, changed=False,
                    physical_transmission=False,
                    desired=desired, raw_words=list(words),
                    written_words=list(words),
                    power_factor_restoration_required=bool(
                        self._state.get("power_factor_restoration_required")))
            previous_pf_state = {
                key: copy.deepcopy(self._state.get(key))
                for key in (
                    "power_factor_restoration",
                    "power_factor_restoration_required",
                    "power_factor_restoration_verified")
            }
            record = self._capture_power_factor_restoration(pre_words, words)
            if not self._persist():
                for key, value in previous_pf_state.items():
                    self._state[key] = value
                return self._blocked_result(
                    "state_persistence_failed",
                    "Remote power block restoration target could not be "
                    "durably persisted; no write was sent",
                    ["state_persistence_failed"])
            result = self._write_words(
                authorization, 0x1105, list(words),
                pre_write_words=pre_words, desired=active,
                restoration_target=None, enforce_cooldown=False)
            if result.get("request_status") != "success":
                category = str(
                    result.get("error_category") or
                    "power_factor_apply_failed")
                message = str(result.get("message") or category)
                if self._unresolved_write is None and \
                        result.get("physical_transmission") is not True:
                    for key, value in previous_pf_state.items():
                        self._state[key] = value
                if self._unresolved_write is not None and \
                        self._state.get("ownership_held"):
                    self._ownership_release(
                        "power_factor_apply_failed", best_effort=True)
                self._persist()
                self._emit("autonomous_power_factor_blocked", "warning", {
                    "error_category": category,
                    "message": message,
                    "blockers": [category],
                    "desired": desired,
                    "raw_words": list(words),
                    "physical_transmission": bool(
                        result.get("physical_transmission")),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure", error_category=category, message=message,
                    blockers=[category],
                    physical_transmission=bool(
                        result.get("physical_transmission")))
            self._state["last_preflight_blockers"] = []
            self._persist()
            self._emit("autonomous_power_factor_applied", "info", {
                "register_address": 0x1105,
                "register_hex": "0x1105",
                "desired": desired,
                "raw_words": list(words),
                "previous_words": pre_words,
                "power_factor_restoration": dict(record),
                "writes_sent": 1,
                "write_count_boot": self._write_count_boot,
                "no_automatic_retry": True,
                "physical_transmission": True,
                "message": "Power factor applied and readback verified",
            })
            return self._result(
                "success",
                message="Power factor applied and readback verified",
                desired=desired, raw_words=list(words),
                written_words=list(words), previous_words=pre_words,
                readback_raw_words=result.get("readback_raw_words"),
                power_factor_restoration=dict(record),
                power_factor_restoration_required=True,
                physical_transmission=bool(
                    result.get("physical_transmission")))

    def restore_power_factor(self, payload: Mapping[str, Any] | None = None
                             ) -> dict[str, Any]:
        """Restore the captured pre-write 0x1105/5 remote power block."""
        with self._lock:
            authorization, blocked = self._restoration_authorization()
            if blocked is not None:
                return blocked
            if self._unresolved_write:
                return self._blocked_result(
                    "recovery_required",
                    "Power factor restoration refused while an unresolved "
                    "write requires operator reconciliation; no automatic "
                    "retry",
                    ["recovery_required"])
            if not self._state.get("power_factor_restoration_required"):
                return self._blocked_result(
                    "power_factor_restoration_not_required",
                    "No captured remote power block restoration obligation "
                    "is present",
                    ["power_factor_restoration_not_required"])
            record, target_words = self._power_factor_restoration_record()
            if record is None or target_words is None:
                return self._blocked_result(
                    "power_factor_restoration_snapshot_invalid",
                    "Captured remote power block restoration snapshot is "
                    "missing or invalid",
                    ["power_factor_restoration_snapshot_invalid"])
            scope = self._authorization_scope(authorization, 0x1105)
            if scope is None or scope.get("kind") != "remote_power_block":
                return self._blocked_result(
                    "power_factor_scope_missing",
                    "Authorization does not include the remote_power_block "
                    "scope",
                    ["power_factor_scope_missing"])
            if not _scope_words_valid(scope, list(target_words)):
                return self._blocked_result(
                    "power_factor_value_not_allowed",
                    "Captured remote power block restoration value is "
                    "outside the authorized scope bounds",
                    ["power_factor_value_not_allowed"])
            state = self._state.get("state")
            allowed_states = (
                STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
                STATE_COMMUNICATION_LOST, STATE_FAULT)
            if state not in allowed_states:
                return self._blocked_result(
                    "restoration_state_invalid",
                    "Power factor restore is not available from state "
                    f"{state!r}",
                    ["restoration_state_invalid"])
            acquired_here = False
            if not self._state.get("ownership_held"):
                generation = int(self._state.get("generation", 0)) + 1
                self._state["generation"] = generation
                try:
                    self._ensure_clients(authorization)
                    self._ownership_acquire(
                        generation=generation,
                        reason="Power factor restoration ownership")
                    acquired_here = True
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._persist()
                    self._emit("autonomous_power_factor_restore_blocked",
                               "warning", {
                        "category": category, "message": str(exc),
                        "existing_ownership_preserved": True,
                        "physical_transmission": False,
                    })
                    return self._blocked_result(
                        category,
                        "Power factor restore could not acquire exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            else:
                try:
                    self._ownership_renew(
                        "Power factor restoration ownership renewal")
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._state["last_preflight_blockers"] = [category]
                    self._persist()
                    return self._blocked_result(
                        category,
                        "Power factor restore could not renew exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            try:
                try:
                    profile = self._power_factor_restore_profile()
                except DesiredConfigError as exc:
                    if acquired_here:
                        self._ownership_release(
                            "power_factor_restoration_profile_invalid",
                            best_effort=True)
                    return self._blocked_result(
                        "desired_profile_invalid", str(exc),
                        ["desired_profile_invalid"])
                snapshot, read_blockers, comm_failure = \
                    self._read_fresh_snapshot(
                        read_client=self._readiness_read_client())
                if comm_failure:
                    self._mark_communication_failure()
                blockers = self._preflight(
                    snapshot, read_blockers, authorization, profile)
                if blockers:
                    self._state["last_preflight_blockers"] = blockers
                    self._state["reason"] = \
                        "power_factor_restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "power_factor_restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "preflight_blocked",
                        "Power factor restore blocked by fresh preflight/"
                        "safety requirements; no write was sent", blockers)
                pre = self._read_power_factor_block_direct()
                if not pre.ok or not self._power_factor_words_valid(
                        pre.raw_words):
                    if acquired_here:
                        self._ownership_release(
                            "power_factor_restoration_readback_unavailable",
                            best_effort=True)
                    return self._blocked_result(
                        "power_factor_readback_unavailable",
                        "Fresh pre-restore FC03 readback of 0x1105/5 was not "
                        "available; no write was sent",
                        ["power_factor_readback_unavailable"])
                pre_words = [int(word) for word in pre.raw_words]
                result = None
                if pre_words != list(target_words):
                    result = self._write_words(
                        authorization, 0x1105, list(target_words),
                        pre_write_words=pre_words, desired=profile,
                        restoration_target=None, restoration_write=True)
                    if result.get("request_status") != "success":
                        category = str(
                            result.get("error_category") or
                            "power_factor_restoration_failed")
                        message = str(result.get("message") or category)
                        self._state["last_preflight_blockers"] = [category]
                        self._state["reason"] = category
                        if acquired_here or self._unresolved_write is not None:
                            self._ownership_release(
                                "power_factor_restoration_failed",
                                best_effort=True)
                        self._persist()
                        self._emit(
                            "autonomous_power_factor_restore_blocked",
                            "warning", {
                                "error_category": category,
                                "message": message,
                                "blockers": [category],
                                "target_words": list(target_words),
                                "physical_transmission": bool(
                                    result.get("physical_transmission")),
                                "no_automatic_retry": True,
                            })
                        return self._result(
                            "failure", error_category=category,
                            message=message, blockers=[category],
                            physical_transmission=bool(
                                result.get("physical_transmission")))
                    final = self._read_power_factor_block_direct()
                    if not final.ok or \
                            [int(w) for w in (final.raw_words or [])] != \
                            list(target_words):
                        self._register_unresolved_write(
                            0x1105, list(target_words), pre_words,
                            str(uuid.uuid4()),
                            "restoration_fresh_readback_failed",
                            "Fresh power factor restoration readback failed "
                            "after command")
                        if acquired_here or self._state.get("ownership_held"):
                            self._ownership_release(
                                "power_factor_restoration_readback_failed",
                                best_effort=True)
                        return self._blocked_result(
                            "restoration_readback_failed",
                            "Fresh readback after power factor restoration "
                            "command failed; no retry",
                            ["restoration_readback_failed"])
                now_iso = _utc_iso(self.wall_clock)
                updated_record = dict(record)
                updated_record["verified"] = True
                updated_record["restored_at"] = now_iso
                self._state["power_factor_restoration"] = updated_record
                self._state["power_factor_restoration_required"] = False
                self._state["power_factor_restoration_verified"] = True
                self._state["last_preflight_blockers"] = []
                self._mark_execution_verified()
                if acquired_here:
                    self._ownership_release(
                        "power_factor_restoration_complete",
                        best_effort=True)
                if not self._persist():
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Power factor restoration was verified but its state "
                        "could not be durably persisted; fail-closed blocking "
                        "applied",
                        ["state_persistence_failed"],
                        physical_transmission=bool(
                            result.get("physical_transmission")
                            if isinstance(result, Mapping) else False))
                self._emit("autonomous_power_factor_restored", "info", {
                    "register_address": 0x1105,
                    "register_hex": "0x1105",
                    "restored_words": list(target_words),
                    "previous_words": pre_words,
                    "power_factor_restoration": updated_record,
                    "physical_transmission": bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False),
                    "no_automatic_retry": True,
                    "message": "Power factor restored and verified",
                })
                return self._result(
                    "success",
                    message="Power factor restored and verified",
                    restored_words=list(target_words),
                    previous_words=pre_words,
                    readback_raw_words=(
                        (result or {}).get("readback_raw_words")
                        if isinstance(result, Mapping) else
                        list(target_words)),
                    power_factor_restoration=updated_record,
                    power_factor_restoration_required=False,
                    power_factor_restoration_verified=True,
                    physical_transmission=bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False))
            except Exception as exc:
                if acquired_here or self._state.get("ownership_held"):
                    self._ownership_release(
                        "power_factor_restoration_exception",
                        best_effort=True)
                self._state["last_preflight_blockers"] = [
                    "power_factor_restoration_exception"]
                self._state["reason"] = "power_factor_restoration_exception"
                self._persist()
                self._emit(
                    "autonomous_power_factor_restore_blocked", "warning", {
                        "error_category": "power_factor_restoration_exception",
                        "message": f"{type(exc).__name__}: {exc}"[:300],
                        "existing_restoration_obligation_preserved": True,
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
                return self._blocked_result(
                    "power_factor_restoration_exception",
                    f"Power factor restore failed: "
                    f"{type(exc).__name__}: {exc}"[:300],
                    ["power_factor_restoration_exception"])

    @staticmethod
    def _peak_shaving_thresholds_target(payload: Any
                                        ) -> tuple[dict[str, int], list[int]]:
        if not isinstance(payload, Mapping):
            raise ValueError("peak shaving payload must be an object")
        unknown = sorted(set(payload) - {"threshold_1_w", "threshold_2_w"})
        if unknown:
            raise ValueError(
                "Unsupported peak shaving field(s): " + ", ".join(unknown))
        threshold_1 = payload.get("threshold_1_w")
        threshold_2 = payload.get("threshold_2_w")
        for name, value in (("threshold_1_w", threshold_1),
                            ("threshold_2_w", threshold_2)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer W")
            if value < 0 or value > 0xFFFFFFFF:
                raise ValueError(
                    f"{name} must be within 0..4294967295 W raw range")
        desired = {
            "threshold_1_w": threshold_1,
            "threshold_2_w": threshold_2,
        }
        words = [
            threshold_1 >> 16, threshold_1 & 0xFFFF,
            threshold_2 >> 16, threshold_2 & 0xFFFF,
        ]
        return desired, words

    @staticmethod
    def _peak_shaving_words_valid(raw_words: Any) -> bool:
        return bool(
            isinstance(raw_words, (list, tuple)) and len(raw_words) == 4 and
            all(not isinstance(word, bool) and isinstance(word, int) and
                0 <= word <= 0xFFFF for word in raw_words))

    @staticmethod
    def _peak_shaving_words_in_manufacturer_range(raw_words: Any) -> bool:
        if not AutonomousExecutionManager._peak_shaving_words_valid(
                raw_words):
            return False
        words = [int(word) for word in raw_words]
        threshold_1 = (words[0] << 16) | words[1]
        threshold_2 = (words[2] << 16) | words[3]
        return (100 <= threshold_1 <= 65535 and
                100 <= threshold_2 <= 65535)

    def _peak_shaving_restoration_record(
            self) -> tuple[dict[str, Any] | None, list[int] | None]:
        record = self._state.get("peak_shaving_restoration")
        if not isinstance(record, Mapping):
            return None, None
        if record.get("register_address") not in (None, 0x1130):
            return None, None
        if record.get("width") not in (None, 4):
            return None, None
        words = record.get("raw_words")
        if not self._peak_shaving_words_valid(words):
            return None, None
        return dict(record), [int(word) for word in words]

    def _capture_peak_shaving_restoration(
            self, pre_write_words: list[int], written_words: list[int]
    ) -> dict[str, Any]:
        record = {
            "register_address": 0x1130,
            "register_hex": "0x1130",
            "width": 4,
            "raw_words": list(pre_write_words),
            "pre_write_words": list(pre_write_words),
            "written_words": list(written_words),
            "captured_at": _utc_iso(self.wall_clock),
            "source": (
                "fresh_direct_gateway_readback_before_peak_shaving_write"),
            "no_automatic_retry": True,
        }
        self._state["peak_shaving_restoration"] = record
        self._state["peak_shaving_restoration_required"] = True
        self._state["peak_shaving_restoration_verified"] = False
        return record

    def _peak_shaving_restore_profile(self) -> dict[str, int]:
        active = self._stored_active_profile()
        if active is not None:
            return active
        return self._current_desired()

    def apply_peak_shaving_thresholds(
            self, payload: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Apply one guarded 0x1130/4 Peak Shaving threshold block."""
        with self._lock:
            try:
                desired, words = self._peak_shaving_thresholds_target(
                    dict(payload or {}) if isinstance(payload, Mapping)
                    else payload)
            except (TypeError, ValueError) as exc:
                return self._blocked_result(
                    "peak_shaving_thresholds_value_not_allowed", str(exc),
                    ["peak_shaving_thresholds_value_not_allowed"])
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning supports only Start EMS and "
                    "Stop & Restore; Peak Shaving apply requires permanent "
                    "autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            scope = self._authorization_scope(authorization, 0x1130)
            if scope is None or scope.get("kind") != "peak_shaving_thresholds":
                return self._blocked_result(
                    "peak_shaving_thresholds_scope_missing",
                    "Authorization does not include the "
                    "peak_shaving_thresholds scope",
                    ["peak_shaving_thresholds_scope_missing"])
            if not _scope_words_valid(scope, list(words)):
                return self._blocked_result(
                    "peak_shaving_thresholds_value_not_allowed",
                    "Peak Shaving thresholds are outside the authorized "
                    "scope bounds",
                    ["peak_shaving_thresholds_value_not_allowed"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Peak Shaving apply requires verified active autonomous "
                    f"regulation (current state {state!r})",
                    [f"state_{state}"])
            if self._state.get("peak_shaving_restoration_required"):
                return self._blocked_result(
                    "peak_shaving_thresholds_restoration_required",
                    "Restore the existing captured Peak Shaving threshold "
                    "block before applying another write",
                    ["peak_shaving_thresholds_restoration_required"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for Peak Shaving "
                    f"apply: {lease_reason or 'ownership_not_held'}; no write "
                    "was sent",
                    [lease_reason or "ownership_not_held"])
            try:
                active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            if not self._profile_matches(snapshot, active):
                return self._blocked_result(
                    "external_operator_change_detected",
                    "Current inverter settings differ from the active applied "
                    "reference; use Manual Control to reconcile and never "
                    "overwrite an external change automatically",
                    ["external_operator_change_detected"])
            mode_value = active.get("mode")
            applicability, _qualification = self._function_mode_applicability(
                "peak_shaving_thresholds", mode_value)
            if applicability != MODE_APPLICABLE:
                return self._blocked_result(
                    "peak_shaving_thresholds_require_self_use_mode_order",
                    "Peak Shaving threshold writes are not applicable in the "
                    f"current device/firmware operating mode {mode_value!r}; "
                    "thresholds must be written in verified Self-use mode 0 "
                    "before entering mode 4. No write was sent",
                    ["peak_shaving_thresholds_require_self_use_mode_order"])
            blockers = self._preflight(
                snapshot, read_blockers, authorization, active)
            if blockers:
                self._emit("autonomous_peak_shaving_blocked", "warning", {
                    "error_category": "preflight_blocked",
                    "blockers": list(blockers),
                    "desired": desired,
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Peak Shaving apply blocked by fresh preflight/safety "
                    "requirements; no write was sent", blockers)
            pre = self._read_peak_shaving_block_direct()
            if not pre.ok or not self._peak_shaving_words_valid(
                    pre.raw_words):
                return self._blocked_result(
                    "peak_shaving_thresholds_readback_unavailable",
                    "Fresh pre-write FC03 readback of 0x1130/4 was not "
                    "available; no write was sent",
                    ["peak_shaving_thresholds_readback_unavailable"])
            pre_words = [int(word) for word in pre.raw_words]
            warnings = []
            if active.get("mode") != 4:
                warnings.append("peak_shaving_mode_not_4_informational")
            if pre_words == list(words):
                return self._result(
                    "success",
                    message="Peak Shaving thresholds already match; no write "
                            "sent",
                    no_change=True, changed=False,
                    physical_transmission=False,
                    desired=desired, raw_words=list(words),
                    written_words=list(words), warnings=list(warnings),
                    peak_shaving_restoration_required=bool(
                        self._state.get(
                            "peak_shaving_restoration_required")))
            previous_peak_state = {
                key: copy.deepcopy(self._state.get(key))
                for key in (
                    "peak_shaving_restoration",
                    "peak_shaving_restoration_required",
                    "peak_shaving_restoration_verified")
            }
            record = self._capture_peak_shaving_restoration(pre_words, words)
            if not self._persist():
                for key, value in previous_peak_state.items():
                    self._state[key] = value
                return self._blocked_result(
                    "state_persistence_failed",
                    "Peak Shaving restoration target could not be durably "
                    "persisted; no write was sent",
                    ["state_persistence_failed"])
            result = self._write_words(
                authorization, 0x1130, list(words),
                pre_write_words=pre_words, desired=active,
                restoration_target=None, enforce_cooldown=False)
            if result.get("request_status") != "success":
                category = str(
                    result.get("error_category") or
                    "peak_shaving_thresholds_apply_failed")
                message = str(result.get("message") or category)
                if self._unresolved_write is None and \
                        result.get("physical_transmission") is not True:
                    for key, value in previous_peak_state.items():
                        self._state[key] = value
                if self._unresolved_write is not None and \
                        self._state.get("ownership_held"):
                    self._ownership_release(
                        "peak_shaving_thresholds_apply_failed",
                        best_effort=True)
                self._persist()
                self._emit("autonomous_peak_shaving_blocked", "warning", {
                    "error_category": category,
                    "message": message,
                    "blockers": [category],
                    "desired": desired,
                    "raw_words": list(words),
                    "warnings": list(warnings),
                    "physical_transmission": bool(
                        result.get("physical_transmission")),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure", error_category=category, message=message,
                    blockers=[category], warnings=list(warnings),
                    physical_transmission=bool(
                        result.get("physical_transmission")))
            self._state["last_preflight_blockers"] = []
            self._persist()
            self._emit("autonomous_peak_shaving_applied", "info", {
                "register_address": 0x1130,
                "register_hex": "0x1130",
                "desired": desired,
                "raw_words": list(words),
                "previous_words": pre_words,
                "peak_shaving_restoration": dict(record),
                "warnings": list(warnings),
                "writes_sent": 1,
                "write_count_boot": self._write_count_boot,
                "no_automatic_retry": True,
                "physical_transmission": True,
                "message": "Peak Shaving thresholds applied and readback "
                           "verified",
            })
            return self._result(
                "success",
                message="Peak Shaving thresholds applied and readback "
                        "verified",
                desired=desired, raw_words=list(words),
                written_words=list(words), previous_words=pre_words,
                readback_raw_words=result.get("readback_raw_words"),
                warnings=list(warnings),
                peak_shaving_restoration=dict(record),
                peak_shaving_restoration_required=True,
                physical_transmission=bool(
                    result.get("physical_transmission")))

    def restore_peak_shaving_thresholds(
            self, payload: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Restore the captured pre-write 0x1130/4 threshold block."""
        with self._lock:
            authorization, blocked = self._restoration_authorization()
            if blocked is not None:
                return blocked
            if self._unresolved_write:
                return self._blocked_result(
                    "recovery_required",
                    "Peak Shaving restoration refused while an unresolved "
                    "write requires operator reconciliation; no automatic "
                    "retry",
                    ["recovery_required"])
            if not self._state.get("peak_shaving_restoration_required"):
                return self._blocked_result(
                    "peak_shaving_thresholds_restoration_not_required",
                    "No captured Peak Shaving threshold restoration "
                    "obligation is present",
                    ["peak_shaving_thresholds_restoration_not_required"])
            record, target_words = self._peak_shaving_restoration_record()
            if record is None or target_words is None:
                return self._blocked_result(
                    "peak_shaving_thresholds_restoration_snapshot_invalid",
                    "Captured Peak Shaving threshold restoration snapshot is "
                    "missing or invalid",
                    ["peak_shaving_thresholds_restoration_snapshot_invalid"])
            scope = self._authorization_scope(authorization, 0x1130)
            if scope is None or scope.get("kind") != "peak_shaving_thresholds":
                return self._blocked_result(
                    "peak_shaving_thresholds_scope_missing",
                    "Authorization does not include the "
                    "peak_shaving_thresholds scope",
                    ["peak_shaving_thresholds_scope_missing"])
            if not _scope_words_valid(scope, list(target_words)):
                return self._blocked_result(
                    "peak_shaving_thresholds_value_not_allowed",
                    "Captured Peak Shaving threshold restoration value is "
                    "outside the authorized scope bounds",
                    ["peak_shaving_thresholds_value_not_allowed"])
            state = self._state.get("state")
            allowed_states = (
                STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
                STATE_COMMUNICATION_LOST, STATE_FAULT)
            if state not in allowed_states:
                return self._blocked_result(
                    "restoration_state_invalid",
                    "Peak Shaving restore is not available from state "
                    f"{state!r}",
                    ["restoration_state_invalid"])
            acquired_here = False
            if not self._state.get("ownership_held"):
                generation = int(self._state.get("generation", 0)) + 1
                self._state["generation"] = generation
                try:
                    self._ensure_clients(authorization)
                    self._ownership_acquire(
                        generation=generation,
                        reason="Peak Shaving restoration ownership")
                    acquired_here = True
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._persist()
                    self._emit("autonomous_peak_shaving_restore_blocked",
                               "warning", {
                        "category": category, "message": str(exc),
                        "existing_ownership_preserved": True,
                        "physical_transmission": False,
                    })
                    return self._blocked_result(
                        category,
                        "Peak Shaving restore could not acquire exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            else:
                try:
                    self._ownership_renew(
                        "Peak Shaving restoration ownership renewal")
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._state["last_preflight_blockers"] = [category]
                    self._persist()
                    return self._blocked_result(
                        category,
                        "Peak Shaving restore could not renew exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            try:
                try:
                    profile = self._peak_shaving_restore_profile()
                except DesiredConfigError as exc:
                    if acquired_here:
                        self._ownership_release(
                            "peak_shaving_restoration_profile_invalid",
                            best_effort=True)
                    return self._blocked_result(
                        "desired_profile_invalid", str(exc),
                        ["desired_profile_invalid"])
                snapshot, read_blockers, comm_failure = \
                    self._read_fresh_snapshot(
                        read_client=self._readiness_read_client())
                if comm_failure:
                    self._mark_communication_failure()
                blockers = self._preflight(
                    snapshot, read_blockers, authorization, profile)
                if blockers:
                    self._state["last_preflight_blockers"] = blockers
                    self._state["reason"] = \
                        "peak_shaving_thresholds_restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "peak_shaving_thresholds_restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "preflight_blocked",
                        "Peak Shaving restore blocked by fresh preflight/"
                        "safety requirements; no write was sent", blockers)
                pre = self._read_peak_shaving_block_direct()
                if not pre.ok or not self._peak_shaving_words_valid(
                        pre.raw_words):
                    if acquired_here:
                        self._ownership_release(
                            "peak_shaving_thresholds_restoration_readback_unavailable",
                            best_effort=True)
                    return self._blocked_result(
                        "peak_shaving_thresholds_readback_unavailable",
                        "Fresh pre-restore FC03 readback of 0x1130/4 was not "
                        "available; no write was sent",
                        ["peak_shaving_thresholds_readback_unavailable"])
                pre_words = [int(word) for word in pre.raw_words]
                result = None
                if pre_words != list(target_words):
                    result = self._write_words(
                        authorization, 0x1130, list(target_words),
                        pre_write_words=pre_words, desired=profile,
                        restoration_target=None, restoration_write=True)
                    if result.get("request_status") != "success":
                        category = str(
                            result.get("error_category") or
                            "peak_shaving_thresholds_restoration_failed")
                        message = str(result.get("message") or category)
                        self._state["last_preflight_blockers"] = [category]
                        self._state["reason"] = category
                        if acquired_here or self._unresolved_write is not None:
                            self._ownership_release(
                                "peak_shaving_thresholds_restoration_failed",
                                best_effort=True)
                        self._persist()
                        self._emit(
                            "autonomous_peak_shaving_restore_blocked",
                            "warning", {
                                "error_category": category,
                                "message": message,
                                "blockers": [category],
                                "target_words": list(target_words),
                                "physical_transmission": bool(
                                    result.get("physical_transmission")),
                                "no_automatic_retry": True,
                            })
                        return self._result(
                            "failure", error_category=category,
                            message=message, blockers=[category],
                            physical_transmission=bool(
                                result.get("physical_transmission")))
                    final = self._read_peak_shaving_block_direct()
                    if not final.ok or \
                            [int(w) for w in (final.raw_words or [])] != \
                            list(target_words):
                        self._register_unresolved_write(
                            0x1130, list(target_words), pre_words,
                            str(uuid.uuid4()),
                            "restoration_fresh_readback_failed",
                            "Fresh Peak Shaving restoration readback failed "
                            "after command")
                        if acquired_here or self._state.get("ownership_held"):
                            self._ownership_release(
                                "peak_shaving_thresholds_restoration_readback_failed",
                                best_effort=True)
                        return self._blocked_result(
                            "restoration_readback_failed",
                            "Fresh readback after Peak Shaving restoration "
                            "command failed; no retry",
                            ["restoration_readback_failed"])
                now_iso = _utc_iso(self.wall_clock)
                updated_record = dict(record)
                updated_record["verified"] = True
                updated_record["restored_at"] = now_iso
                self._state["peak_shaving_restoration"] = updated_record
                self._state["peak_shaving_restoration_required"] = False
                self._state["peak_shaving_restoration_verified"] = True
                self._state["last_preflight_blockers"] = []
                self._mark_execution_verified()
                if acquired_here:
                    self._ownership_release(
                        "peak_shaving_restoration_complete",
                        best_effort=True)
                if not self._persist():
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Peak Shaving restoration was verified but its state "
                        "could not be durably persisted; fail-closed blocking "
                        "applied",
                        ["state_persistence_failed"],
                        physical_transmission=bool(
                            result.get("physical_transmission")
                            if isinstance(result, Mapping) else False))
                self._emit("autonomous_peak_shaving_restored", "info", {
                    "register_address": 0x1130,
                    "register_hex": "0x1130",
                    "restored_words": list(target_words),
                    "previous_words": pre_words,
                    "peak_shaving_restoration": updated_record,
                    "physical_transmission": bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False),
                    "no_automatic_retry": True,
                    "message": "Peak Shaving thresholds restored and verified",
                })
                return self._result(
                    "success",
                    message="Peak Shaving thresholds restored and verified",
                    restored_words=list(target_words),
                    previous_words=pre_words,
                    readback_raw_words=(
                        (result or {}).get("readback_raw_words")
                        if isinstance(result, Mapping) else
                        list(target_words)),
                    peak_shaving_restoration=updated_record,
                    peak_shaving_restoration_required=False,
                    peak_shaving_restoration_verified=True,
                    physical_transmission=bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False))
            except Exception as exc:
                if acquired_here or self._state.get("ownership_held"):
                    self._ownership_release(
                        "peak_shaving_thresholds_restoration_exception",
                        best_effort=True)
                self._state["last_preflight_blockers"] = [
                    "peak_shaving_thresholds_restoration_exception"]
                self._state["reason"] = \
                    "peak_shaving_thresholds_restoration_exception"
                self._persist()
                self._emit(
                    "autonomous_peak_shaving_restore_blocked", "warning", {
                        "error_category": (
                            "peak_shaving_thresholds_restoration_exception"),
                        "message": f"{type(exc).__name__}: {exc}"[:300],
                        "existing_restoration_obligation_preserved": True,
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
                return self._blocked_result(
                    "peak_shaving_thresholds_restoration_exception",
                    f"Peak Shaving restore failed: "
                    f"{type(exc).__name__}: {exc}"[:300],
                    ["peak_shaving_thresholds_restoration_exception"])

    @staticmethod
    def _operating_mode_target(payload: Any
                               ) -> tuple[dict[str, int], list[int]]:
        if not isinstance(payload, Mapping):
            raise ValueError("operating mode payload must be an object")
        unknown = sorted(set(payload) - {"mode"})
        if unknown:
            raise ValueError(
                "Unsupported operating mode field(s): " + ", ".join(unknown))
        mode = payload.get("mode")
        if isinstance(mode, bool) or not isinstance(mode, int):
            raise ValueError("mode must be an integer in {0, 3, 4}")
        if mode not in (0, 3, 4):
            raise ValueError("mode must be one of 0, 3, or 4")
        return {"mode": mode}, [mode]

    @staticmethod
    def _operating_mode_words_valid(raw_words: Any) -> bool:
        return bool(
            isinstance(raw_words, (list, tuple)) and len(raw_words) == 1 and
            not isinstance(raw_words[0], bool) and
            isinstance(raw_words[0], int) and
            0 <= raw_words[0] <= 0xFFFF)

    def _operating_mode_restoration_record(
            self) -> tuple[dict[str, Any] | None, list[int] | None]:
        record = self._state.get("operating_mode_restoration")
        if not isinstance(record, Mapping):
            return None, None
        if record.get("register_address") not in (None, 0x1110):
            return None, None
        if record.get("width") not in (None, 1):
            return None, None
        words = record.get("raw_words")
        if not self._operating_mode_words_valid(words):
            return None, None
        return dict(record), [int(words[0])]

    def _capture_operating_mode_restoration(
            self, pre_write_words: list[int], written_words: list[int]
    ) -> dict[str, Any]:
        record = {
            "register_address": 0x1110,
            "register_hex": "0x1110",
            "width": 1,
            "raw_words": list(pre_write_words),
            "pre_write_words": list(pre_write_words),
            "written_words": list(written_words),
            "captured_at": _utc_iso(self.wall_clock),
            "source": (
                "fresh_direct_gateway_readback_before_operating_mode_write"),
            "no_automatic_retry": True,
        }
        self._state["operating_mode_restoration"] = record
        self._state["operating_mode_restoration_required"] = True
        self._state["operating_mode_restoration_verified"] = False
        return record

    def _operating_mode_restore_profile(self) -> dict[str, int]:
        active = self._stored_active_profile()
        if active is not None:
            return active
        return self._current_desired()

    def set_operating_mode(
            self, payload: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Set one guarded 0x1110/1 operating mode register value."""
        with self._lock:
            try:
                desired, words = self._operating_mode_target(
                    dict(payload or {}) if isinstance(payload, Mapping)
                    else payload)
            except (TypeError, ValueError) as exc:
                return self._blocked_result(
                    "operating_mode_value_not_allowed", str(exc),
                    ["operating_mode_value_not_allowed"])
            authorization, blocked = self._validate_ready()
            if blocked is not None:
                return blocked
            if self._is_supervised_session():
                return self._blocked_result(
                    "supervised_commissioning_only_supports_start",
                    "Supervised commissioning supports only Start EMS and "
                    "Stop & Restore; operating mode apply requires permanent "
                    "autonomous regulation",
                    ["supervised_commissioning_only_supports_start"])
            scope = self._authorization_scope(authorization, 0x1110)
            if scope is None or scope.get("kind") != "operating_mode":
                return self._blocked_result(
                    "operating_mode_scope_missing",
                    "Authorization does not include the operating_mode scope",
                    ["operating_mode_scope_missing"])
            if not _scope_words_valid(scope, list(words)):
                return self._blocked_result(
                    "operating_mode_value_not_allowed",
                    "Operating mode is outside the authorized scope "
                    "allowed_values",
                    ["operating_mode_value_not_allowed"])
            state = self._state.get("state")
            if state != STATE_ACTIVE:
                return self._blocked_result(
                    "execution_state_invalid",
                    "Operating mode apply requires verified active autonomous "
                    f"regulation (current state {state!r})",
                    [f"state_{state}"])
            if self._state.get("operating_mode_restoration_required"):
                return self._blocked_result(
                    "operating_mode_restoration_required",
                    "Restore the existing captured operating mode before "
                    "applying another write",
                    ["operating_mode_restoration_required"])
            lease_ok, lease_reason = self._ownership_lease_valid_for_active()
            if not lease_ok:
                return self._blocked_result(
                    "ownership_conflict",
                    "Autonomous ownership lease is not valid for operating "
                    f"mode apply: {lease_reason or 'ownership_not_held'}; no "
                    "write was sent",
                    [lease_reason or "ownership_not_held"])
            try:
                active = self._required_active_profile()
            except DesiredConfigError as exc:
                return self._blocked_result(
                    "active_profile_unavailable", str(exc),
                    ["active_profile_unavailable"])
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            if not self._profile_matches(snapshot, active):
                return self._blocked_result(
                    "external_operator_change_detected",
                    "Current inverter settings differ from the active applied "
                    "reference; use Manual Control to reconcile and never "
                    "overwrite an external change automatically",
                    ["external_operator_change_detected"])
            target_mode = desired.get("mode")
            if target_mode == 4:
                identity = self._device_identity()
                if identity is None or not peak_shaving_mode4_identity_supported(
                        device_id=identity[0], firmware=identity[1],
                        protocol_version=identity[2]):
                    return self._blocked_result(
                        "operating_mode_peak_shaving_4_not_supported_for_device",
                        "Peak Shaving mode 4 is restricted to reviewed exact "
                        "device/firmware/protocol identities with commissioned "
                        "operating_mode; no write was sent",
                        ["operating_mode_peak_shaving_4_not_supported_for_device"])
                peak_read = self._read_peak_shaving_block_direct()
                if not peak_read.ok or not \
                        self._peak_shaving_words_in_manufacturer_range(
                            peak_read.raw_words):
                    return self._blocked_result(
                        "peak_shaving_mode_4_requires_configured_thresholds",
                        "Peak Shaving mode 4 requires configured 0x1130/4 "
                        "thresholds within manufacturer-safe 100..65535 W "
                        "(configure thresholds in verified Self-use mode 0 "
                        "before entering mode 4); no write was sent",
                        ["peak_shaving_mode_4_requires_configured_thresholds"])
            blockers = self._preflight(
                snapshot, read_blockers, authorization, active)
            if blockers:
                self._emit("autonomous_operating_mode_blocked", "warning", {
                    "error_category": "preflight_blocked",
                    "blockers": list(blockers),
                    "desired": desired,
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "preflight_blocked",
                    "Operating mode apply blocked by fresh preflight/safety "
                    "requirements; no write was sent", blockers)
            pre = self._read_operating_mode_direct()
            if not pre.ok or not self._operating_mode_words_valid(
                    pre.raw_words):
                return self._blocked_result(
                    "operating_mode_readback_unavailable",
                    "Fresh pre-write FC03 readback of 0x1110/1 was not "
                    "available; no write was sent",
                    ["operating_mode_readback_unavailable"])
            pre_words = [int(pre.raw_words[0])]
            if pre_words == list(words):
                return self._result(
                    "success",
                    message="Operating mode already matches; no write sent",
                    no_change=True, changed=False,
                    physical_transmission=False,
                    desired=desired, raw_words=list(words),
                    written_words=list(words),
                    operating_mode_restoration_required=bool(
                        self._state.get(
                            "operating_mode_restoration_required")))
            previous_mode_state = {
                key: copy.deepcopy(self._state.get(key))
                for key in (
                    "operating_mode_restoration",
                    "operating_mode_restoration_required",
                    "operating_mode_restoration_verified")
            }
            record = self._capture_operating_mode_restoration(
                pre_words, words)
            if not self._persist():
                for key, value in previous_mode_state.items():
                    self._state[key] = value
                return self._blocked_result(
                    "state_persistence_failed",
                    "Operating mode restoration target could not be durably "
                    "persisted; no write was sent",
                    ["state_persistence_failed"])
            result = self._write_words(
                authorization, 0x1110, list(words),
                pre_write_words=pre_words, desired=active,
                restoration_target=None, enforce_cooldown=False)
            if result.get("request_status") != "success":
                category = str(
                    result.get("error_category") or
                    "operating_mode_apply_failed")
                message = str(result.get("message") or category)
                if self._unresolved_write is None and \
                        result.get("physical_transmission") is not True:
                    for key, value in previous_mode_state.items():
                        self._state[key] = value
                if self._unresolved_write is not None and \
                        self._state.get("ownership_held"):
                    self._ownership_release(
                        "operating_mode_apply_failed", best_effort=True)
                self._persist()
                self._emit("autonomous_operating_mode_blocked", "warning", {
                    "error_category": category,
                    "message": message,
                    "blockers": [category],
                    "desired": desired,
                    "raw_words": list(words),
                    "physical_transmission": bool(
                        result.get("physical_transmission")),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "failure", error_category=category, message=message,
                    blockers=[category],
                    physical_transmission=bool(
                        result.get("physical_transmission")))
            self._state["last_preflight_blockers"] = []
            self._persist()
            self._emit("autonomous_operating_mode_applied", "info", {
                "register_address": 0x1110,
                "register_hex": "0x1110",
                "desired": desired,
                "raw_words": list(words),
                "previous_words": pre_words,
                "operating_mode_restoration": dict(record),
                "writes_sent": 1,
                "write_count_boot": self._write_count_boot,
                "no_automatic_retry": True,
                "physical_transmission": True,
                "message": "Operating mode applied and readback verified",
            })
            return self._result(
                "success",
                message="Operating mode applied and readback verified",
                desired=desired, raw_words=list(words),
                written_words=list(words), previous_words=pre_words,
                readback_raw_words=result.get("readback_raw_words"),
                operating_mode_restoration=dict(record),
                operating_mode_restoration_required=True,
                physical_transmission=bool(
                    result.get("physical_transmission")))

    def restore_operating_mode(
            self, payload: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Restore the captured pre-write 0x1110/1 operating mode value."""
        with self._lock:
            authorization, blocked = self._restoration_authorization()
            if blocked is not None:
                return blocked
            if self._unresolved_write:
                return self._blocked_result(
                    "recovery_required",
                    "Operating mode restoration refused while an unresolved "
                    "write requires operator reconciliation; no automatic "
                    "retry",
                    ["recovery_required"])
            if not self._state.get("operating_mode_restoration_required"):
                return self._blocked_result(
                    "operating_mode_restoration_not_required",
                    "No captured operating mode restoration obligation is "
                    "present",
                    ["operating_mode_restoration_not_required"])
            record, target_words = self._operating_mode_restoration_record()
            if record is None or target_words is None:
                return self._blocked_result(
                    "operating_mode_restoration_snapshot_invalid",
                    "Captured operating mode restoration snapshot is missing "
                    "or invalid",
                    ["operating_mode_restoration_snapshot_invalid"])
            scope = self._authorization_scope(authorization, 0x1110)
            if scope is None or scope.get("kind") != "operating_mode":
                return self._blocked_result(
                    "operating_mode_scope_missing",
                    "Authorization does not include the operating_mode scope",
                    ["operating_mode_scope_missing"])
            if not _scope_words_valid(scope, list(target_words)):
                return self._blocked_result(
                    "operating_mode_value_not_allowed",
                    "Captured operating mode restoration value is outside the "
                    "authorized scope allowed_values",
                    ["operating_mode_value_not_allowed"])
            state = self._state.get("state")
            allowed_states = (
                STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
                STATE_COMMUNICATION_LOST, STATE_FAULT)
            if state not in allowed_states:
                return self._blocked_result(
                    "restoration_state_invalid",
                    "Operating mode restore is not available from state "
                    f"{state!r}",
                    ["restoration_state_invalid"])
            acquired_here = False
            if not self._state.get("ownership_held"):
                generation = int(self._state.get("generation", 0)) + 1
                self._state["generation"] = generation
                try:
                    self._ensure_clients(authorization)
                    self._ownership_acquire(
                        generation=generation,
                        reason="Operating mode restoration ownership")
                    acquired_here = True
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._persist()
                    self._emit("autonomous_operating_mode_restore_blocked",
                               "warning", {
                        "category": category, "message": str(exc),
                        "existing_ownership_preserved": True,
                        "physical_transmission": False,
                    })
                    return self._blocked_result(
                        category,
                        "Operating mode restore could not acquire exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            else:
                try:
                    self._ownership_renew(
                        "Operating mode restoration ownership renewal")
                except Exception as exc:
                    category = (
                        getattr(exc, "category", None) or
                        "ownership_conflict")
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._state["last_preflight_blockers"] = [category]
                    self._persist()
                    return self._blocked_result(
                        category,
                        "Operating mode restore could not renew exclusive "
                        "ownership; existing ownership was left intact and no "
                        "write was sent",
                        [category])
            try:
                try:
                    profile = self._operating_mode_restore_profile()
                except DesiredConfigError as exc:
                    if acquired_here:
                        self._ownership_release(
                            "operating_mode_restoration_profile_invalid",
                            best_effort=True)
                    return self._blocked_result(
                        "desired_profile_invalid", str(exc),
                        ["desired_profile_invalid"])
                snapshot, read_blockers, comm_failure = \
                    self._read_fresh_snapshot(
                        read_client=self._readiness_read_client())
                if comm_failure:
                    self._mark_communication_failure()
                blockers = self._preflight(
                    snapshot, read_blockers, authorization, profile)
                if blockers:
                    self._state["last_preflight_blockers"] = blockers
                    self._state["reason"] = \
                        "operating_mode_restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "operating_mode_restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "preflight_blocked",
                        "Operating mode restore blocked by fresh preflight/"
                        "safety requirements; no write was sent", blockers)
                pre = self._read_operating_mode_direct()
                if not pre.ok or not self._operating_mode_words_valid(
                        pre.raw_words):
                    if acquired_here:
                        self._ownership_release(
                            "operating_mode_restoration_readback_unavailable",
                            best_effort=True)
                    return self._blocked_result(
                        "operating_mode_readback_unavailable",
                        "Fresh pre-restore FC03 readback of 0x1110/1 was not "
                        "available; no write was sent",
                        ["operating_mode_readback_unavailable"])
                pre_words = [int(pre.raw_words[0])]
                result = None
                if pre_words != list(target_words):
                    result = self._write_words(
                        authorization, 0x1110, list(target_words),
                        pre_write_words=pre_words, desired=profile,
                        restoration_target=None, restoration_write=True)
                    if result.get("request_status") != "success":
                        category = str(
                            result.get("error_category") or
                            "operating_mode_restoration_failed")
                        message = str(result.get("message") or category)
                        self._state["last_preflight_blockers"] = [category]
                        self._state["reason"] = category
                        if acquired_here or self._unresolved_write is not None:
                            self._ownership_release(
                                "operating_mode_restoration_failed",
                                best_effort=True)
                        self._persist()
                        self._emit(
                            "autonomous_operating_mode_restore_blocked",
                            "warning", {
                                "error_category": category,
                                "message": message,
                                "blockers": [category],
                                "target_words": list(target_words),
                                "physical_transmission": bool(
                                    result.get("physical_transmission")),
                                "no_automatic_retry": True,
                            })
                        return self._result(
                            "failure", error_category=category,
                            message=message, blockers=[category],
                            physical_transmission=bool(
                                result.get("physical_transmission")))
                    final = self._read_operating_mode_direct()
                    if not final.ok or \
                            not self._operating_mode_words_valid(
                                final.raw_words) or \
                            [int(final.raw_words[0])] != \
                            list(target_words):
                        self._register_unresolved_write(
                            0x1110, list(target_words), pre_words,
                            str(uuid.uuid4()),
                            "restoration_fresh_readback_failed",
                            "Fresh operating mode restoration readback "
                            "failed after command")
                        if acquired_here or self._state.get("ownership_held"):
                            self._ownership_release(
                                "operating_mode_restoration_readback_failed",
                                best_effort=True)
                        return self._blocked_result(
                            "restoration_readback_failed",
                            "Fresh readback after operating mode restoration "
                            "command failed; no retry",
                            ["restoration_readback_failed"])
                now_iso = _utc_iso(self.wall_clock)
                updated_record = dict(record)
                updated_record["verified"] = True
                updated_record["restored_at"] = now_iso
                self._state["operating_mode_restoration"] = updated_record
                self._state["operating_mode_restoration_required"] = False
                self._state["operating_mode_restoration_verified"] = True
                self._state["last_preflight_blockers"] = []
                self._mark_execution_verified()
                if acquired_here:
                    self._ownership_release(
                        "operating_mode_restoration_complete",
                        best_effort=True)
                if not self._persist():
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Operating mode restoration was verified but its "
                        "state could not be durably persisted; fail-closed "
                        "blocking applied",
                        ["state_persistence_failed"],
                        physical_transmission=bool(
                            result.get("physical_transmission")
                            if isinstance(result, Mapping) else False))
                self._emit("autonomous_operating_mode_restored", "info", {
                    "register_address": 0x1110,
                    "register_hex": "0x1110",
                    "restored_words": list(target_words),
                    "previous_words": pre_words,
                    "operating_mode_restoration": updated_record,
                    "physical_transmission": bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False),
                    "no_automatic_retry": True,
                    "message": "Operating mode restored and verified",
                })
                return self._result(
                    "success",
                    message="Operating mode restored and verified",
                    restored_words=list(target_words),
                    previous_words=pre_words,
                    readback_raw_words=(
                        (result or {}).get("readback_raw_words")
                        if isinstance(result, Mapping) else
                        list(target_words)),
                    operating_mode_restoration=updated_record,
                    operating_mode_restoration_required=False,
                    operating_mode_restoration_verified=True,
                    physical_transmission=bool(
                        result.get("physical_transmission")
                        if isinstance(result, Mapping) else False))
            except Exception as exc:
                if acquired_here or self._state.get("ownership_held"):
                    self._ownership_release(
                        "operating_mode_restoration_exception",
                        best_effort=True)
                self._state["last_preflight_blockers"] = [
                    "operating_mode_restoration_exception"]
                self._state["reason"] = "operating_mode_restoration_exception"
                self._persist()
                self._emit(
                    "autonomous_operating_mode_restore_blocked", "warning", {
                        "error_category": (
                            "operating_mode_restoration_exception"),
                        "message": f"{type(exc).__name__}: {exc}"[:300],
                        "existing_restoration_obligation_preserved": True,
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
                return self._blocked_result(
                    "operating_mode_restoration_exception",
                    f"Operating mode restore failed: "
                    f"{type(exc).__name__}: {exc}"[:300],
                    ["operating_mode_restoration_exception"])

    def _restoration_steps(self, current: Mapping[str, Any],
                           original: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Plan restoration against the simulated intermediate inverter state.

        A Passive schedule write is only valid while mode 3 is active. If the
        original mode is 0 and the current mode is already 0 while the
        schedule differs, the planner must temporarily enter mode 3, restore
        the schedule and then explicitly return to mode 0. Planning from the
        pre-schedule mode instead would leave the inverter in mode 3.
        """
        steps: list[dict[str, Any]] = []
        schedule_differs = any(current.get(key) != original[key]
                               for key in ("gdes_w", "blo_w", "bup_w"))
        original_mode = int(original["mode"])
        effective_mode = current.get("mode")
        schedule_words = original.get("raw_words", {}).get("schedule") or \
            encode_schedule(original)
        if schedule_words != encode_schedule(original):
            schedule_words = encode_schedule(original)
        if schedule_differs:
            if effective_mode != 3:
                steps.append({
                    "kind": "mode", "address": 0x1110, "words": [3],
                    "target": (
                        "mode_3_for_restore" if original_mode == 3
                        else "mode_3_for_schedule_restore"),
                })
                effective_mode = 3
            steps.append({"kind": "schedule", "address": 0x1187,
                          "words": list(schedule_words),
                          "target": "restore_schedule"})
        if effective_mode != original_mode:
            steps.append({
                "kind": "mode", "address": 0x1110,
                "words": [original_mode],
                "target": (
                    "mode_3_for_restore" if original_mode == 3
                    else "restore_original_mode"),
            })
        return steps

    def stop_and_restore(self, payload: Mapping[str, Any] | None = None
                         ) -> dict[str, Any]:
        with self._lock:
            payload = dict(payload or {})
            authorization, blocked = self._restoration_authorization()
            if blocked is not None:
                return blocked
            if self._unresolved_write:
                return self._blocked_result(
                    "recovery_required",
                    "Stop & Restore refused while an unresolved write requires "
                    "operator reconciliation; no automatic retry",
                    ["recovery_required"])
            state = self._state.get("state")
            restoration_failed = bool(self._state.get("restoration_failed"))
            if state == STATE_RECOVERY_REQUIRED and not restoration_failed:
                return self._blocked_result(
                    "recovery_required",
                    "Stop & Restore refused while recovery requires operator "
                    "reconciliation",
                    ["recovery_required"])
            passive_restore_required = bool(
                self._state.get("restoration_required"))
            feed_in_restore_required = bool(
                self._state.get("feed_in_limit_restoration_required"))
            power_factor_restore_required = bool(
                self._state.get("power_factor_restoration_required"))
            peak_shaving_restore_required = bool(
                self._state.get("peak_shaving_restoration_required"))
            operating_mode_restore_required = bool(
                self._state.get("operating_mode_restoration_required"))
            if self._original is None or not (
                    passive_restore_required or feed_in_restore_required or
                    power_factor_restore_required or
                    peak_shaving_restore_required or
                    operating_mode_restore_required):
                return self._blocked_result(
                    "restoration_snapshot_unavailable",
                    "No captured original restoration obligation is available",
                    ["restoration_snapshot_unavailable"])
            original = dict(self._original.get("original") or {})
            if not self._validate_original_snapshot_dict(original):
                return self._blocked_result(
                    "restoration_snapshot_invalid",
                    "Captured original restoration snapshot is invalid",
                    ["restoration_snapshot_invalid"])
            operating_mode_record: dict[str, Any] | None = None
            operating_mode_target_words: list[int] | None = None
            if operating_mode_restore_required:
                operating_mode_record, operating_mode_target_words = \
                    self._operating_mode_restoration_record()
                if operating_mode_record is None or \
                        operating_mode_target_words is None:
                    return self._blocked_result(
                        "operating_mode_restoration_snapshot_invalid",
                        "Captured operating mode restoration snapshot is "
                        "missing or invalid",
                        ["operating_mode_restoration_snapshot_invalid"])
                operating_mode_scope = self._authorization_scope(
                    authorization, 0x1110)
                if operating_mode_scope is None or \
                        operating_mode_scope.get("kind") != "operating_mode":
                    return self._blocked_result(
                        "operating_mode_scope_missing",
                        "Authorization does not include the operating_mode "
                        "scope required to restore the captured mode",
                        ["operating_mode_scope_missing"])
                if not _scope_words_valid(
                        operating_mode_scope,
                        list(operating_mode_target_words)):
                    return self._blocked_result(
                        "operating_mode_value_not_allowed",
                        "Captured operating mode restoration value is outside "
                        "the authorized scope allowed_values",
                        ["operating_mode_value_not_allowed"])
            power_factor_record: dict[str, Any] | None = None
            power_factor_target_words: list[int] | None = None
            if power_factor_restore_required:
                power_factor_record, power_factor_target_words = \
                    self._power_factor_restoration_record()
                if power_factor_record is None or \
                        power_factor_target_words is None:
                    return self._blocked_result(
                        "power_factor_restoration_snapshot_invalid",
                        "Captured remote power block restoration snapshot is "
                        "missing or invalid",
                        ["power_factor_restoration_snapshot_invalid"])
                power_factor_scope = self._authorization_scope(
                    authorization, 0x1105)
                if power_factor_scope is None or \
                        power_factor_scope.get("kind") != "remote_power_block":
                    return self._blocked_result(
                        "power_factor_scope_missing",
                        "Authorization does not include the remote_power_block "
                        "scope required to restore the captured block",
                        ["power_factor_scope_missing"])
                if not _scope_words_valid(
                        power_factor_scope, list(power_factor_target_words)):
                    return self._blocked_result(
                        "power_factor_value_not_allowed",
                        "Captured remote power block restoration value is "
                        "outside the authorized scope bounds",
                        ["power_factor_value_not_allowed"])
            peak_shaving_record: dict[str, Any] | None = None
            peak_shaving_target_words: list[int] | None = None
            if peak_shaving_restore_required:
                peak_shaving_record, peak_shaving_target_words = \
                    self._peak_shaving_restoration_record()
                if peak_shaving_record is None or \
                        peak_shaving_target_words is None:
                    return self._blocked_result(
                        "peak_shaving_thresholds_restoration_snapshot_invalid",
                        "Captured Peak Shaving threshold restoration snapshot "
                        "is missing or invalid",
                        ["peak_shaving_thresholds_restoration_snapshot_invalid"])
                peak_shaving_scope = self._authorization_scope(
                    authorization, 0x1130)
                if peak_shaving_scope is None or \
                        peak_shaving_scope.get("kind") != \
                        "peak_shaving_thresholds":
                    return self._blocked_result(
                        "peak_shaving_thresholds_scope_missing",
                        "Authorization does not include the "
                        "peak_shaving_thresholds scope required to restore "
                        "the captured block",
                        ["peak_shaving_thresholds_scope_missing"])
                if not _scope_words_valid(
                        peak_shaving_scope,
                        list(peak_shaving_target_words)):
                    return self._blocked_result(
                        "peak_shaving_thresholds_value_not_allowed",
                        "Captured Peak Shaving threshold restoration value is "
                        "outside the authorized scope bounds",
                        ["peak_shaving_thresholds_value_not_allowed"])
            feed_in_record: dict[str, Any] | None = None
            feed_in_target_words: list[int] | None = None
            if feed_in_restore_required:
                feed_in_record, feed_in_target_words = \
                    self._feed_in_limit_restoration_record()
                if feed_in_record is None or feed_in_target_words is None:
                    return self._blocked_result(
                        "feed_in_limit_restoration_snapshot_invalid",
                        "Captured feed-in limitation restoration snapshot is "
                        "missing or invalid",
                        ["feed_in_limit_restoration_snapshot_invalid"])
                feed_scope = self._authorization_scope(authorization, 0x1023)
                if feed_scope is None or \
                        feed_scope.get("kind") != "feed_in_limit":
                    return self._blocked_result(
                        "feed_in_limit_scope_missing",
                        "Authorization does not include the feed_in_limit "
                        "scope required to restore the captured value",
                        ["feed_in_limit_scope_missing"])
                if not _scope_words_valid(
                        feed_scope, list(feed_in_target_words)):
                    return self._blocked_result(
                        "feed_in_limit_value_not_allowed",
                        "Captured feed-in limitation restoration value is "
                        "outside the authorized scope bounds",
                        ["feed_in_limit_value_not_allowed"])
            allowed_states = (
                STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
                STATE_COMMUNICATION_LOST, STATE_FAULT)
            if restoration_failed:
                allowed_states = allowed_states + (STATE_RECOVERY_REQUIRED,)
            if state not in allowed_states:
                return self._blocked_result(
                    "restoration_state_invalid",
                    f"Stop & Restore is not available from state {state!r}",
                    ["restoration_state_invalid"])
            acquired_here = False
            if not self._state.get("ownership_held"):
                generation = int(self._state.get("generation", 0)) + 1
                self._state["generation"] = generation
                try:
                    self._ensure_clients(authorization)
                    self._ownership_acquire(
                        generation=generation,
                        reason="Stop & Restore autonomous ownership")
                    acquired_here = True
                except Exception as exc:
                    category = getattr(exc, "category", None) or "ownership_conflict"
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._persist()
                    self._emit("autonomous_restoration_ownership_conflict",
                               "warning", {
                        "category": category, "message": str(exc),
                        "existing_ownership_preserved": True,
                    })
                    return self._blocked_result(
                        category,
                        "Stop & Restore could not acquire exclusive ownership; "
                        "existing ownership was left intact and no write was sent",
                        [category])
            else:
                try:
                    self._ownership_renew(
                        "Stop & Restore autonomous ownership renewal")
                except Exception as exc:
                    category = getattr(exc, "category", None) or "ownership_conflict"
                    if isinstance(exc, SnapshotClientError):
                        category = exc.category
                    self._state["last_preflight_blockers"] = [category]
                    self._persist()
                    self._emit("autonomous_restoration_ownership_conflict",
                               "warning", {
                        "category": category, "message": str(exc),
                        "existing_ownership_preserved": True,
                    })
                    return self._blocked_result(
                        category,
                        "Stop & Restore could not renew exclusive ownership; "
                        "existing ownership was left intact and no write was sent",
                        [category])
            try:
                snapshot, read_blockers, comm_failure = \
                    self._read_fresh_snapshot(
                        read_client=self._readiness_read_client())
                if comm_failure:
                    self._mark_communication_failure()
                restoration_desired = {
                    "mode": 3, "gdes_w": original["gdes_w"],
                    "blo_w": original["blo_w"], "bup_w": original["bup_w"],
                    "timeout_s": 0, "timeout_action": 0,
                }
                if passive_restore_required:
                    preflight_desired = restoration_desired
                    preflight_target = original
                else:
                    try:
                        preflight_desired = \
                            self._feed_in_limit_restore_profile()
                    except DesiredConfigError as exc:
                        if acquired_here:
                            self._ownership_release(
                                "restoration_profile_invalid",
                                best_effort=True)
                        return self._blocked_result(
                            "desired_profile_invalid", str(exc),
                            ["desired_profile_invalid"])
                    preflight_target = None
                blockers = self._preflight(
                    snapshot, read_blockers, authorization,
                    preflight_desired, restoration_target=preflight_target)
                read_failure = bool(
                    comm_failure or
                    snapshot.get("evidence_coherent") is False or
                    any(str(item).startswith((
                        "communication_unavailable", "evidence_read_failed",
                        "stale_evidence", "invalid_evidence",
                        "required_configuration_evidence_missing",
                        "evidence_generation_incoherent"))
                        for item in read_blockers))
                timeout_values_present = (
                    isinstance(snapshot.get("timeout_s"), int) and
                    not isinstance(snapshot.get("timeout_s"), bool) and
                    isinstance(snapshot.get("timeout_action"), int) and
                    not isinstance(snapshot.get("timeout_action"), bool))
                timeout_action_mismatch = bool(
                    passive_restore_required and
                    not read_failure and timeout_values_present and
                    (snapshot.get("timeout_s") != original["timeout_s"] or
                     snapshot.get("timeout_action") !=
                     original["timeout_action"]))
                if read_failure or (
                        passive_restore_required and
                        not timeout_values_present):
                    # Transient communication/read failure is not a stored
                    # timeout/action mismatch.  Do not create a durable
                    # restoration_failed record; report preflight/read block.
                    self._state["last_preflight_blockers"] = blockers or [
                        "restoration_preflight_read_failed"]
                    self._state["reason"] = "restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "restoration_preflight_blocked",
                        "Stop & Restore blocked by current communication/read "
                        "failure; no restoration_failed classification was "
                        "recorded and no write was sent",
                        blockers or ["restoration_preflight_read_failed"])
                if timeout_action_mismatch:
                    self._record_restoration_failure_state(
                        "restoration_timeout_action_mismatch",
                        "Stored timeout/action differs from captured original; "
                        "this scope is never written",
                        observed_timeout_s=snapshot.get("timeout_s"),
                        observed_timeout_action=snapshot.get("timeout_action"),
                        expected_timeout_s=original["timeout_s"],
                        expected_timeout_action=original["timeout_action"])
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = "restoration_timeout_action_mismatch"
                    self._state["last_preflight_blockers"] = [
                        "restoration_timeout_action_mismatch",
                        "restoration_failed"]
                    if self._state.get("ownership_held"):
                        self._ownership_release(
                            "restoration_timeout_action_mismatch",
                            best_effort=True)
                    self._persist()
                    self._emit("autonomous_restoration_failed", "error", {
                        "error_category":
                            "restoration_timeout_action_mismatch",
                        "restoration_failure": dict(
                            self._state.get("restoration_failure") or {}),
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
                    return self._blocked_result(
                        "restoration_timeout_action_mismatch",
                        "Stored timeout/action differs from captured original; "
                        "this scope is never written and requires operator recovery",
                        ["restoration_timeout_action_mismatch",
                         "restoration_failed"])
                if blockers:
                    self._state["last_preflight_blockers"] = blockers
                    self._state["reason"] = "restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        "restoration_preflight_blocked",
                        "Stop & Restore blocked by fresh preflight/safety "
                        "requirements; no write was sent",
                        blockers)
                current = dict(snapshot)
                operating_mode_write_needed = False
                current_operating_mode_words: list[int] | None = None
                if operating_mode_restore_required:
                    mode_read = self._read_operating_mode_direct()
                    if not mode_read.ok or not \
                            self._operating_mode_words_valid(
                                mode_read.raw_words):
                        self._state["last_preflight_blockers"] = [
                            "operating_mode_readback_unavailable"]
                        self._state["reason"] = (
                            "operating_mode_restoration_preflight_blocked")
                        if acquired_here:
                            self._ownership_release(
                                "operating_mode_restoration_readback_"
                                "unavailable", best_effort=True)
                        self._persist()
                        return self._blocked_result(
                            "operating_mode_readback_unavailable",
                            "Fresh pre-restore FC03 readback of 0x1110/1 was "
                            "not available; no write was sent",
                            ["operating_mode_readback_unavailable"])
                    current_operating_mode_words = [
                        int(mode_read.raw_words[0])]
                    operating_mode_write_needed = (
                        current_operating_mode_words !=
                        list(operating_mode_target_words))
                planning_current = dict(current)
                if operating_mode_restore_required:
                    planning_current["mode"] = int(
                        operating_mode_target_words[0])
                    planning_current["mode_raw"] = list(
                        operating_mode_target_words)
                steps = (self._restoration_steps(planning_current, original)
                         if passive_restore_required else [])
                power_factor_write_needed = False
                current_power_factor_words: list[int] | None = None
                if power_factor_restore_required:
                    pf_read = self._read_power_factor_block_direct()
                    if not pf_read.ok or not \
                            self._power_factor_words_valid(pf_read.raw_words):
                        self._state["last_preflight_blockers"] = [
                            "power_factor_readback_unavailable"]
                        self._state["reason"] = \
                            "power_factor_restoration_preflight_blocked"
                        if acquired_here:
                            self._ownership_release(
                                "power_factor_restoration_readback_unavailable",
                                best_effort=True)
                        self._persist()
                        return self._blocked_result(
                            "power_factor_readback_unavailable",
                            "Fresh pre-restore FC03 readback of 0x1105/5 was "
                            "not available; no write was sent",
                            ["power_factor_readback_unavailable"])
                    current_power_factor_words = [
                        int(word) for word in pf_read.raw_words]
                    power_factor_write_needed = (
                        current_power_factor_words !=
                        list(power_factor_target_words))
                peak_shaving_write_needed = False
                current_peak_shaving_words: list[int] | None = None
                if peak_shaving_restore_required:
                    peak_read = self._read_peak_shaving_block_direct()
                    if not peak_read.ok or not \
                            self._peak_shaving_words_valid(
                                peak_read.raw_words):
                        self._state["last_preflight_blockers"] = [
                            "peak_shaving_thresholds_readback_unavailable"]
                        self._state["reason"] = (
                            "peak_shaving_thresholds_restoration_preflight_"
                            "blocked")
                        if acquired_here:
                            self._ownership_release(
                                "peak_shaving_thresholds_restoration_"
                                "readback_unavailable",
                                best_effort=True)
                        self._persist()
                        return self._blocked_result(
                            "peak_shaving_thresholds_readback_unavailable",
                            "Fresh pre-restore FC03 readback of 0x1130/4 was "
                            "not available; no write was sent",
                            ["peak_shaving_thresholds_readback_unavailable"])
                    current_peak_shaving_words = [
                        int(word) for word in peak_read.raw_words]
                    peak_shaving_write_needed = (
                        current_peak_shaving_words !=
                        list(peak_shaving_target_words))
                feed_in_write_needed = False
                current_feed_in_words: list[int] | None = None
                if feed_in_restore_required:
                    feed_read = self._read_feed_in_limit_direct()
                    if not feed_read.ok or not \
                            self._feed_in_limit_words_valid(
                                feed_read.raw_words):
                        self._state["last_preflight_blockers"] = [
                            "feed_in_limit_readback_unavailable"]
                        self._state["reason"] = \
                            "feed_in_limit_restoration_preflight_blocked"
                        if acquired_here:
                            self._ownership_release(
                                "feed_in_limit_restoration_readback_unavailable",
                                best_effort=True)
                        self._persist()
                        return self._blocked_result(
                            "feed_in_limit_readback_unavailable",
                            "Fresh pre-restore FC03 readback of 0x1023/2 was "
                            "not available; no write was sent",
                            ["feed_in_limit_readback_unavailable"])
                    current_feed_in_words = [
                        int(word) for word in feed_read.raw_words]
                    feed_in_write_needed = (
                        current_feed_in_words !=
                        list(feed_in_target_words))
                required_writes = len(steps) + (
                    1 if operating_mode_write_needed else 0) + (
                    1 if feed_in_write_needed else 0) + (
                    1 if power_factor_write_needed else 0) + (
                    1 if peak_shaving_write_needed else 0)
                max_writes = int(self.execution_config.max_writes_per_boot)
                boot_remaining = max(0, max_writes - self._write_count_boot)
                authorization_limit = self._authorization_max_commands(
                    authorization)
                authorization_remaining = (
                    None if authorization_limit is None else max(
                        0, authorization_limit -
                        self._authorization_used_commands(authorization)))
                reserve_blocker: tuple[str, str] | None = None
                if getattr(self.execution_config, "write_management_mode", "per_boot_legacy") == \
                        "per_boot_legacy" and required_writes > boot_remaining:
                    reserve_blocker = (
                        "write_budget_exhausted",
                        f"Restoration requires {required_writes} write(s) "
                        f"but only {boot_remaining} per-boot slot(s) remain; "
                        "no write sent")
                if reserve_blocker is None and \
                        authorization_remaining is not None and \
                        required_writes > authorization_remaining:
                    reserve_blocker = (
                        "authorization_command_limit_exhausted",
                        f"Restoration requires {required_writes} command(s) "
                        f"but only {authorization_remaining} authorization "
                        "command(s) remain; no write sent")
                if reserve_blocker is not None:
                    category, message = reserve_blocker
                    self._state["last_preflight_blockers"] = [category]
                    self._state["reason"] = "restoration_preflight_blocked"
                    if acquired_here:
                        self._ownership_release(
                            "restoration_preflight_blocked",
                            best_effort=True)
                    self._persist()
                    return self._blocked_result(
                        category, message, [category])
                self._state["state"] = STATE_RESTORING
                self._state["reason"] = "ordered_restoration_in_progress"
                if not self._persist():
                    self._state["state"] = STATE_FAULT
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    self._ownership_release(
                        "restoration_state_persist_failed",
                        best_effort=True)
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Restoring state could not be durably persisted; "
                        "no write was sent",
                        ["state_persistence_failed"])
                completed_steps: list[dict[str, Any]] = []
                if operating_mode_restore_required:
                    if operating_mode_write_needed:
                        operating_mode_result = self._write_words(
                            authorization, 0x1110,
                            list(operating_mode_target_words),
                            pre_write_words=current_operating_mode_words,
                            desired=(
                                restoration_desired
                                if passive_restore_required
                                else preflight_desired),
                            restoration_target=(
                                original if passive_restore_required
                                else None),
                            restoration_write=True)
                        if operating_mode_result.get("request_status") != \
                                "success":
                            mode_category = str(
                                operating_mode_result.get("error_category") or
                                "operating_mode_restoration_failed")
                            self._state["state"] = (
                                STATE_RECOVERY_REQUIRED
                                if self._unresolved_write else STATE_FAULT)
                            self._state["reason"] = mode_category
                            self._state["last_preflight_blockers"] = [
                                mode_category]
                            if acquired_here or self._state.get(
                                    "ownership_held"):
                                self._ownership_release(
                                    "operating_mode_restoration_failed",
                                    best_effort=True)
                            self._persist()
                            self._emit(
                                "autonomous_operating_mode_restore_blocked",
                                "error", {
                                    "error_category": mode_category,
                                    "message": str(
                                        operating_mode_result.get("message")
                                        or mode_category),
                                    "blockers": [mode_category],
                                    "target_words": list(
                                        operating_mode_target_words),
                                    "physical_transmission": bool(
                                        operating_mode_result.get(
                                            "physical_transmission")),
                                    "no_automatic_retry": True,
                                })
                            return self._blocked_result(
                                mode_category,
                                "Operating mode restoration failed; no "
                                "automatic retry; operator reconciliation "
                                "required",
                                [mode_category],
                                completed_steps=completed_steps)
                        current["mode"] = int(
                            operating_mode_target_words[0])
                        current["mode_raw"] = list(
                            operating_mode_target_words)
                        completed_steps.append({
                            "kind": "operating_mode",
                            "address": 0x1110,
                            "words": list(operating_mode_target_words),
                            "target": "restore_operating_mode",
                        })
                    updated_operating_mode_record = dict(
                        operating_mode_record)
                    updated_operating_mode_record["verified"] = True
                    updated_operating_mode_record["restored_at"] = \
                        _utc_iso(self.wall_clock)
                    self._state["operating_mode_restoration"] = \
                        updated_operating_mode_record
                    self._state["operating_mode_restoration_required"] = \
                        False
                    self._state["operating_mode_restoration_verified"] = \
                        True
                    operating_mode_record = updated_operating_mode_record
                if peak_shaving_restore_required:
                    if peak_shaving_write_needed:
                        peak_shaving_result = self._write_words(
                            authorization, 0x1130,
                            list(peak_shaving_target_words),
                            pre_write_words=current_peak_shaving_words,
                            desired=(
                                restoration_desired
                                if passive_restore_required
                                else preflight_desired),
                            restoration_target=(
                                original if passive_restore_required
                                else None),
                            restoration_write=True)
                        if peak_shaving_result.get("request_status") != \
                                "success":
                            peak_category = str(
                                peak_shaving_result.get("error_category") or
                                "peak_shaving_thresholds_restoration_failed")
                            self._state["state"] = (
                                STATE_RECOVERY_REQUIRED
                                if self._unresolved_write else STATE_FAULT)
                            self._state["reason"] = peak_category
                            self._state["last_preflight_blockers"] = [
                                peak_category]
                            if acquired_here or self._state.get(
                                    "ownership_held"):
                                self._ownership_release(
                                    "peak_shaving_thresholds_restoration_"
                                    "failed",
                                    best_effort=True)
                            self._persist()
                            self._emit(
                                "autonomous_peak_shaving_restore_blocked",
                                "error", {
                                    "error_category": peak_category,
                                    "message": str(
                                        peak_shaving_result.get("message") or
                                        peak_category),
                                    "blockers": [peak_category],
                                    "target_words": list(
                                        peak_shaving_target_words),
                                    "physical_transmission": bool(
                                        peak_shaving_result.get(
                                            "physical_transmission")),
                                    "no_automatic_retry": True,
                                })
                            return self._blocked_result(
                                peak_category,
                                "Peak Shaving threshold restoration failed; no "
                                "automatic retry; operator reconciliation "
                                "required",
                                [peak_category],
                                completed_steps=completed_steps)
                        completed_steps.append({
                            "kind": "peak_shaving_thresholds",
                            "address": 0x1130,
                            "words": list(peak_shaving_target_words),
                            "target": "restore_peak_shaving_thresholds",
                        })
                    updated_peak_shaving_record = dict(peak_shaving_record)
                    updated_peak_shaving_record["verified"] = True
                    updated_peak_shaving_record["restored_at"] = \
                        _utc_iso(self.wall_clock)
                    self._state["peak_shaving_restoration"] = \
                        updated_peak_shaving_record
                    self._state["peak_shaving_restoration_required"] = False
                    self._state["peak_shaving_restoration_verified"] = True
                    peak_shaving_record = updated_peak_shaving_record
                if power_factor_restore_required:
                    if power_factor_write_needed:
                        power_factor_result = self._write_words(
                            authorization, 0x1105,
                            list(power_factor_target_words),
                            pre_write_words=current_power_factor_words,
                            desired=(
                                restoration_desired
                                if passive_restore_required
                                else preflight_desired),
                            restoration_target=(
                                original if passive_restore_required
                                else None),
                            restoration_write=True)
                        if power_factor_result.get("request_status") != \
                                "success":
                            pf_category = str(
                                power_factor_result.get("error_category") or
                                "power_factor_restoration_failed")
                            self._state["state"] = (
                                STATE_RECOVERY_REQUIRED
                                if self._unresolved_write else STATE_FAULT)
                            self._state["reason"] = pf_category
                            self._state["last_preflight_blockers"] = [
                                pf_category]
                            if acquired_here or self._state.get(
                                    "ownership_held"):
                                self._ownership_release(
                                    "power_factor_restoration_failed",
                                    best_effort=True)
                            self._persist()
                            self._emit(
                                "autonomous_power_factor_restore_blocked",
                                "error", {
                                    "error_category": pf_category,
                                    "message": str(
                                        power_factor_result.get("message") or
                                        pf_category),
                                    "blockers": [pf_category],
                                    "target_words": list(
                                        power_factor_target_words),
                                    "physical_transmission": bool(
                                        power_factor_result.get(
                                            "physical_transmission")),
                                    "no_automatic_retry": True,
                                })
                            return self._blocked_result(
                                pf_category,
                                "Power factor restoration failed; no automatic "
                                "retry; operator reconciliation required",
                                [pf_category],
                                completed_steps=completed_steps)
                        completed_steps.append({
                            "kind": "power_factor",
                            "address": 0x1105,
                            "words": list(power_factor_target_words),
                            "target": "restore_power_factor",
                        })
                    updated_power_factor_record = dict(power_factor_record)
                    updated_power_factor_record["verified"] = True
                    updated_power_factor_record["restored_at"] = \
                        _utc_iso(self.wall_clock)
                    self._state["power_factor_restoration"] = \
                        updated_power_factor_record
                    self._state["power_factor_restoration_required"] = False
                    self._state["power_factor_restoration_verified"] = True
                    power_factor_record = updated_power_factor_record
                if feed_in_restore_required:
                    if feed_in_write_needed:
                        feed_in_result = self._write_words(
                            authorization, 0x1023,
                            list(feed_in_target_words),
                            pre_write_words=current_feed_in_words,
                            desired=(
                                restoration_desired
                                if passive_restore_required
                                else preflight_desired),
                            restoration_target=(
                                original if passive_restore_required
                                else None),
                            restoration_write=True)
                        if feed_in_result.get("request_status") != "success":
                            feed_category = str(
                                feed_in_result.get("error_category") or
                                "feed_in_limit_restoration_failed")
                            self._state["state"] = (
                                STATE_RECOVERY_REQUIRED
                                if self._unresolved_write else STATE_FAULT)
                            self._state["reason"] = feed_category
                            self._state["last_preflight_blockers"] = [
                                feed_category]
                            if acquired_here or self._state.get(
                                    "ownership_held"):
                                self._ownership_release(
                                    "feed_in_limit_restoration_failed",
                                    best_effort=True)
                            self._persist()
                            self._emit(
                                "autonomous_feed_in_limit_restore_blocked",
                                "error", {
                                    "error_category": feed_category,
                                    "message": str(
                                        feed_in_result.get("message") or
                                        feed_category),
                                    "blockers": [feed_category],
                                    "target_words": list(
                                        feed_in_target_words),
                                    "physical_transmission": bool(
                                        feed_in_result.get(
                                            "physical_transmission")),
                                    "no_automatic_retry": True,
                                })
                            return self._blocked_result(
                                feed_category,
                                "Feed-in limitation restoration failed; no "
                                "automatic retry; operator reconciliation "
                                "required",
                                [feed_category],
                                completed_steps=completed_steps)
                        completed_steps.append({
                            "kind": "feed_in_limit",
                            "address": 0x1023,
                            "words": list(feed_in_target_words),
                            "target": "restore_feed_in_limit",
                        })
                    updated_feed_record = dict(feed_in_record)
                    updated_feed_record["verified"] = True
                    updated_feed_record["restored_at"] = \
                        _utc_iso(self.wall_clock)
                    self._state["feed_in_limit_restoration"] = \
                        updated_feed_record
                    self._state["feed_in_limit_restoration_required"] = False
                    self._state["feed_in_limit_restoration_verified"] = True
                    feed_in_record = updated_feed_record
                for step in steps:
                    result = self._write_words(
                        authorization, step["address"], step["words"],
                        pre_write_words=(current.get("mode_raw") if
                                         step["address"] == 0x1110 else
                                         current.get("schedule_raw")),
                        desired=restoration_desired,
                        restoration_target=original)
                    if result.get("request_status") != "success":
                        category = str(
                            result.get("error_category") or "restoration_failed")
                        self._state["state"] = (
                            STATE_RECOVERY_REQUIRED if self._unresolved_write
                            else STATE_FAULT)
                        self._state["reason"] = category
                        self._state["last_preflight_blockers"] = [category]
                        self._last_verified_actual = self._public_actual(current)
                        if acquired_here or self._state.get("ownership_held"):
                            self._ownership_release(
                                "restoration_failed", best_effort=True)
                        self._persist()
                        self._emit("autonomous_restoration_failed", "error", {
                            "error_category": category,
                            "completed_steps": completed_steps,
                            "no_automatic_retry": True,
                            "physical_transmission": bool(
                                result.get("physical_transmission")),
                        })
                        return self._blocked_result(
                            category,
                            "Restoration failed; no automatic retry; operator "
                            "reconciliation required",
                            [category], completed_steps=completed_steps)
                    if step["address"] == 0x1110:
                        current["mode"] = step["words"][0]
                        current["mode_raw"] = list(step["words"])
                    else:
                        current.update(decode_schedule(step["words"]))
                        current["schedule_raw"] = list(step["words"])
                    read = self._read_single(
                        step["address"], len(step["words"]))
                    if not read.ok or read.raw_words != step["words"]:
                        self._register_unresolved_write(
                            step["address"], step["words"],
                            current.get("mode_raw")
                            if step["address"] == 0x1110 else
                            current.get("schedule_raw"),
                            str(uuid.uuid4()), "restoration_fresh_readback_failed",
                            "Fresh restoration readback failed after command")
                        if acquired_here or self._state.get("ownership_held"):
                            self._ownership_release(
                                "restoration_readback_failed",
                                best_effort=True)
                        return self._blocked_result(
                            "restoration_readback_failed",
                            "Fresh readback after restoration command failed; "
                            "no retry",
                            ["restoration_readback_failed"],
                            completed_steps=completed_steps)
                    completed_steps.append(dict(step))
                if passive_restore_required:
                    final = self._read_single(0x1110, 1)
                    final_schedule = self._read_single(0x1187, 6)
                    final_timeout = self._read_single(0x1184, 2)
                    final_ok = (
                        final.ok and final.raw_words == [original["mode"]] and
                        final_schedule.ok and
                        final_schedule.raw_words == encode_schedule(original) and
                        final_timeout.ok and
                        final_timeout.raw_words == [original["timeout_s"],
                                                    original["timeout_action"]])
                    if not final_ok:
                        self._record_restoration_failure_state(
                            "restoration_final_readback_failed",
                            "Final restoration verification failed after writes",
                            completed_steps=list(completed_steps),
                            final_mode_verified=bool(
                                final.ok and
                                final.raw_words == [original["mode"]]),
                            final_schedule_verified=bool(
                                final_schedule.ok and
                                final_schedule.raw_words ==
                                encode_schedule(original)),
                            final_timeout_verified=bool(
                                final_timeout.ok and
                                final_timeout.raw_words == [
                                    original["timeout_s"],
                                    original["timeout_action"]]))
                        self._state["state"] = STATE_RECOVERY_REQUIRED
                        self._state["reason"] = \
                            "restoration_final_readback_failed"
                        self._state["last_preflight_blockers"] = [
                            "restoration_final_readback_failed",
                            "restoration_failed"]
                        if self._state.get("ownership_held"):
                            self._ownership_release(
                                "restoration_final_readback_failed",
                                best_effort=True)
                        self._persist()
                        self._emit("autonomous_restoration_failed", "error", {
                            "error_category":
                                "restoration_final_readback_failed",
                            "restoration_failure": dict(
                                self._state.get("restoration_failure") or {}),
                            "completed_steps": completed_steps,
                            "no_automatic_retry": True,
                        })
                        return self._blocked_result(
                            "restoration_final_readback_failed",
                            "Final restoration verification failed; no retry",
                            ["restoration_final_readback_failed"],
                            completed_steps=completed_steps)
                self._state["state"] = STATE_MONITORING
                self._state["reason"] = "restored_and_stopped"
                self._state["active_profile"] = None
                if passive_restore_required:
                    self._state["restoration_required"] = False
                    self._state["restoration_verified"] = True
                    self._state["restoration_failed"] = False
                    self._state["restoration_failure"] = None
                    self._state["last_restoration_verified_at"] = \
                        _utc_iso(self.wall_clock)
                self._state["last_preflight_blockers"] = []
                self._last_verified_actual = self._public_actual(current)
                self._last_verified_at = _utc_iso(self.wall_clock)
                self._last_verified_operating_state = current.get(
                    "operating_state")
                self._mark_execution_verified()
                if passive_restore_required and isinstance(
                        self._state.get("supervised_attempt"), Mapping):
                    self._update_supervised_attempt(
                        state="restored",
                        restored_at=_utc_iso(self.wall_clock),
                        restoration_verified=True,
                        restoration_required=False,
                        restoration_physical_transmission=bool(completed_steps),
                        final_restored_original={
                            key: original.get(key) for key in (
                                "mode", "gdes_w", "blo_w", "bup_w",
                                "timeout_s", "timeout_action")})
                self._ownership_release("stop_and_restore_complete",
                                        best_effort=True)
                if not self._persist():
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = "state_persistence_failed"
                    self._state["last_preflight_blockers"] = [
                        "state_persistence_failed"]
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Restoration was verified but its state could not be "
                        "durably persisted; fail-closed blocking applied",
                        ["state_persistence_failed"],
                        completed_steps=completed_steps,
                        physical_transmission=bool(completed_steps))
                self._emit("autonomous_restoration_verified", "info", {
                    "steps": completed_steps,
                    "final_readback_verified": True,
                    "restored_original": {
                        key: original.get(key) for key in (
                            "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                            "timeout_action")},
                    "original_snapshot_digest": (
                        self._original or {}).get("capture_sha256"),
                    "operating_mode_restoration": operating_mode_record,
                    "operating_mode_restoration_verified": bool(
                        self._state.get(
                            "operating_mode_restoration_verified")),
                    "feed_in_limit_restoration": feed_in_record,
                    "feed_in_limit_restoration_verified": bool(
                        self._state.get(
                            "feed_in_limit_restoration_verified")),
                    "power_factor_restoration": power_factor_record,
                    "power_factor_restoration_verified": bool(
                        self._state.get(
                            "power_factor_restoration_verified")),
                    "peak_shaving_restoration": peak_shaving_record,
                    "peak_shaving_restoration_verified": bool(
                        self._state.get(
                            "peak_shaving_restoration_verified")),
                    "physical_transmission": bool(completed_steps),
                    "no_automatic_retry": True,
                })
                return self._result(
                    "success",
                    message="Original configuration restored and freshly verified; EMS stopped",
                    restored_verified=True,
                    operating_mode_restoration=operating_mode_record,
                    operating_mode_restoration_required=bool(
                        self._state.get(
                            "operating_mode_restoration_required")),
                    operating_mode_restoration_verified=bool(
                        self._state.get(
                            "operating_mode_restoration_verified")),
                    feed_in_limit_restoration=feed_in_record,
                    feed_in_limit_restoration_required=bool(
                        self._state.get(
                            "feed_in_limit_restoration_required")),
                    feed_in_limit_restoration_verified=bool(
                        self._state.get(
                            "feed_in_limit_restoration_verified")),
                    power_factor_restoration=power_factor_record,
                    power_factor_restoration_required=bool(
                        self._state.get(
                            "power_factor_restoration_required")),
                    power_factor_restoration_verified=bool(
                        self._state.get(
                            "power_factor_restoration_verified")),
                    peak_shaving_restoration=peak_shaving_record,
                    peak_shaving_restoration_required=bool(
                        self._state.get(
                            "peak_shaving_restoration_required")),
                    peak_shaving_restoration_verified=bool(
                        self._state.get(
                            "peak_shaving_restoration_verified")),
                    completed_steps=completed_steps,
                    no_automatic_retry=True,
                    physical_transmission=bool(completed_steps))
            except Exception as exc:
                if passive_restore_required:
                    self._record_restoration_failure_state(
                        "restoration_exception",
                        f"{type(exc).__name__}: {exc}"[:300],
                        exception_class=type(exc).__name__)
                if self._state.get("ownership_held"):
                    self._ownership_release("restoration_exception",
                                            best_effort=True)
                self._state["state"] = (
                    STATE_RECOVERY_REQUIRED if passive_restore_required
                    else STATE_FAULT)
                self._state["reason"] = "restoration_exception"
                self._state["last_preflight_blockers"] = [
                    "restoration_exception", f"{type(exc).__name__}"]
                self._persist()
                self._emit("autonomous_restoration_failed", "error", {
                    "error_category": "restoration_exception",
                    "exception_class": type(exc).__name__,
                    "restoration_failure": dict(
                        self._state.get("restoration_failure") or {}),
                    "message": str(exc)[:300],
                    "no_automatic_retry": True,
                })
                return self._blocked_result(
                    "restoration_exception",
                    "Restoration raised an unexpected error; no automatic retry",
                    ["restoration_exception", type(exc).__name__])

    def _public_actual(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: snapshot.get(key) for key in (
                "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                "timeout_action", "operating_state", "observed_at")
        } | {
            "mode_raw": snapshot.get("mode_raw"),
            "schedule_raw": snapshot.get("schedule_raw"),
            "timeout_raw": snapshot.get("timeout_raw"),
        }

    def _supervise_supervised(self) -> dict[str, Any]:
        """Continuous read-only battery/protection monitoring for supervised mode.

        This path never writes, never retries and never automatically recovers
        or reactivates.  Any safety communication/measurement violation stops
        writes, releases ownership and preserves the restoration obligation for
        explicit operator Stop & Restore.
        """
        if self._persist_failed:
            return self.status()
        state = self._state.get("state")
        if state != STATE_ACTIVE:
            return self.status()
        try:
            active_profile = self._required_active_profile()
        except DesiredConfigError as exc:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "active_profile_unavailable"
            self._state["last_preflight_blockers"] = [
                "active_profile_unavailable"]
            self._ownership_release("active_profile_unavailable",
                                    best_effort=True)
            self._persist()
            self._emit("supervised_monitoring_blocked", "error", {
                "error_category": "active_profile_unavailable",
                "message": str(exc),
                "blockers": ["active_profile_unavailable"],
                "writes_sent": 0,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        try:
            authorization = self._ensure_authorization()
        except AutonomousAuthorizationError as exc:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "supervised_authorization_invalid"
            self._state["last_preflight_blockers"] = (
                list(exc.blockers) if exc.blockers else [exc.category])
            if self._state.get("ownership_held"):
                self._ownership_release("supervised_authorization_invalid",
                                        best_effort=True)
            self._persist()
            self._emit("supervised_monitoring_blocked", "error", {
                "error_category": exc.category,
                "blockers": self._state["last_preflight_blockers"],
                "writes_sent": 0,
                "no_automatic_retry": True,
                "unattended_reactivation_allowed": False,
                "physical_transmission": False,
            })
            return self.status()
        try:
            self._ownership_renew("supervised commissioning monitoring lease")
        except Exception as exc:
            category = getattr(exc, "category", None) or "ownership_conflict"
            if isinstance(exc, SnapshotClientError) and \
                    exc.category == "ownership_conflict" or \
                    "conflict" in category.lower() or \
                    "held by" in str(exc).lower():
                self._state["state"] = STATE_MANUAL_OWNERSHIP
                self._state["reason"] = (
                    "ownership_conflict_or_manual_takeover")
                self._state["ownership_held"] = False
                self._state["gateway_ownership"] = None
                self._state["last_preflight_blockers"] = [category]
                try:
                    if self._ownership is not None:
                        self._ownership.release(str(
                            self._state.get("owner_id")))
                except Exception:
                    pass
            else:
                self._state["state"] = STATE_FAULT
                self._state["reason"] = (
                    "supervised_monitoring_ownership_renewal_failed")
                self._state["last_preflight_blockers"] = [category]
                self._ownership_release("supervised_monitoring_stopped",
                                        best_effort=True)
            self._persist()
            self._emit("supervised_monitoring_blocked", "warning", {
                "error_category": category,
                "blockers": [category],
                "writes_sent": 0,
                "no_automatic_retry": True,
                "unattended_reactivation_allowed": False,
                "physical_transmission": False,
            })
            return self.status()
        # Continuous monitoring uses the validated local-acquisition snapshot
        # rather than sixteen sequential on-demand reads.  The snapshot reader
        # enforces block freshness/age and remains read-only; avoiding the
        # blocking on-demand chain keeps the controller status API responsive
        # while regulation is active.
        snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
            read_client=self._readiness_read_client())
        if comm_failure:
            self._mark_communication_failure()
        blockers = self._preflight(
            snapshot, read_blockers, authorization, active_profile)
        monitor = self._supervised_monitor_snapshot(snapshot)
        previous_monitor = dict(self._state.get("supervised_monitor") or {})
        monitor["checks"] = int(previous_monitor.get("checks", 0)) + 1
        monitor["last_checked_at"] = _utc_iso(self.wall_clock)
        monitor["last_blockers"] = list(blockers)
        monitor["monitoring_active"] = not bool(blockers)
        self._state["supervised_monitor"] = monitor
        if blockers:
            battery_protection = list(dict.fromkeys(
                self._battery_limit_blockers(snapshot, authorization) +
                supervised_charging_eligibility(
                    snapshot, active_profile).get("blockers", [])))
            self._state["state"] = (
                STATE_COMMUNICATION_LOST if comm_failure else STATE_FAULT)
            self._state["reason"] = (
                "supervised_communication_lost_no_automatic_recovery"
                if comm_failure else
                "supervised_battery_or_protection_monitoring_blocked")
            self._state["last_preflight_blockers"] = blockers
            self._ownership_release("supervised_monitoring_blocked",
                                    best_effort=True)
            self._persist()
            self._emit("supervised_monitoring_blocked", "error", {
                "blockers": blockers,
                "battery_protection_blockers": battery_protection,
                "monitor": monitor,
                "writes_sent": 0,
                "automatic_restoration_performed": False,
                "no_automatic_retry": True,
                "unattended_reactivation_allowed": False,
                "restoration_obligation_preserved": bool(
                    self._state.get("restoration_required")),
                "physical_transmission": False,
            })
            return self.status()
        if not self._profile_matches(snapshot, active_profile):
            if self._profile_evidence_precedes_verified_write(
                    snapshot, active_profile):
                previous_reason = self._state.get("reason")
                self._state["state"] = STATE_ACTIVE
                self._state["reason"] = (
                    "supervised_waiting_for_post_write_snapshot")
                self._persist()
                if previous_reason != self._state["reason"]:
                    self._emit("supervised_prewrite_snapshot_ignored", "info", {
                        "differences": self._profile_differences(
                            snapshot, active_profile),
                        "observed": self._public_actual(snapshot),
                        "desired": dict(active_profile),
                        "profile_write_verified_at":
                            self._last_profile_write_verified_at,
                        "block_response_received_at": dict(
                            snapshot.get("block_response_received_at") or {}),
                        "ownership_released": False,
                        "restoration_obligation_preserved": bool(
                            self._state.get("restoration_required")),
                        "writes_sent": 0,
                        "no_automatic_retry": True,
                        "physical_transmission": False,
                    })
                return self.status()
            self._state["state"] = STATE_MANUAL_OWNERSHIP
            self._state["reason"] = "external_operator_change_detected"
            self._state["last_preflight_blockers"] = [
                "external_operator_change_detected"]
            self._last_verified_actual = self._public_actual(snapshot)
            self._ownership_release("external_operator_change",
                                    best_effort=True)
            self._persist()
            self._emit("external_operator_change_detected", "warning", {
                "differences": self._profile_differences(
                    snapshot, active_profile),
                "observed": self._public_actual(snapshot),
                "desired": dict(active_profile),
                "restoration_obligation_preserved": bool(
                    self._state.get("restoration_required")),
                "writes_sent": 0,
                "no_automatic_retry": True,
                "physical_transmission": False,
            })
            return self.status()
        self._last_verified_actual = self._public_actual(snapshot)
        self._last_verified_at = _utc_iso(self.wall_clock)
        self._last_verified_operating_state = snapshot.get("operating_state")
        self._state["state"] = STATE_ACTIVE
        self._state["reason"] = "supervised_fixed_passive_verified_unchanged"
        self._state["active_profile"] = dict(active_profile)
        self._state["last_preflight_blockers"] = []
        self._mark_supervision_success()
        self._persist()
        return self.status()

    def _degradation_limit(self) -> int:
        try:
            limit = int(self.execution_config.communication_loss_limit)
        except (TypeError, ValueError):
            limit = 1
        return max(1, limit)

    def _recovery_retry_interval_s(self) -> float:
        configured = float(getattr(
            self.execution_config, "recovery_retry_interval_s", 10.0))
        # Keep recovery probes frequent enough to renew leases comfortably
        # within the ownership TTL; this is a bounded interval independent of
        # the shadow controller's unrelated communication backoff.
        ttl = float(self.execution_config.ownership_ttl_s)
        lease_safe = max(1.0, ttl / 3.0)
        return max(1.0, min(configured, lease_safe))

    def _recovery_grace_s(self) -> float:
        try:
            return max(0.0, float(getattr(
                self.execution_config, "recovery_grace_s", 35.0)))
        except (TypeError, ValueError):
            return 35.0

    def _communication_degraded_elapsed_s(self) -> float:
        if self._communication_degraded_since_mono is not None:
            return max(0.0, self.clock() -
                       self._communication_degraded_since_mono)
        parsed = _parse_iso(self._communication_degraded_since)
        if parsed is None:
            return 0.0
        now = self.wall_clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
        return max(0.0, (now - parsed).total_seconds())

    def supervision_loop_interval_s(self) -> float | None:
        """Bounded loop delay for active/recovering safety supervision.

        Returns ``None`` when autonomous safety supervision is not active so
        the caller retains the normal shadow polling/backoff cadence.
        """
        with self._lock:
            if not self.execution_config.enabled:
                return None
            state = self._state.get("state")
            if state == STATE_ACTIVE:
                desired = float(self.execution_config.verify_interval_s)
            elif state in (STATE_COMMUNICATION_LOST, STATE_RECOVERING):
                desired = self._recovery_retry_interval_s()
            else:
                return None
            ttl = float(self.execution_config.ownership_ttl_s)
            lease_safe = max(1.0, ttl / 3.0)
            return max(1.0, min(desired, lease_safe))

    def _enter_or_continue_degradation(
            self, *, reason: str, blockers: list[str],
            degraded_state: str, exhausted_reason: str,
            emit_event: bool = True,
    ) -> dict[str, Any]:
        """Bounded fail-closed degradation without releasing ownership/writes.

        Writes are not dispatched while in this state, restoration obligations
        and write counters remain untouched, and ownership is retained until
        either complete coherent matching evidence recovers supervision or the
        configured consecutive-failure limit is exhausted.
        """
        previous_state = self._state.get("state")
        previous_reason = self._state.get("reason")
        normalized = list(dict.fromkeys(blockers))
        self._mark_communication_failure()
        now_mono = self.clock()
        count_interval = self._recovery_retry_interval_s()
        should_count = bool(
            self._comm_failures == 0 or
            self._last_counted_failure_mono is None or
            now_mono - self._last_counted_failure_mono >=
            count_interval - 1e-9)
        if should_count:
            self._comm_failures += 1
            self._last_counted_failure_mono = now_mono
        limit = self._degradation_limit()
        degraded_elapsed = self._communication_degraded_elapsed_s()
        grace_s = self._recovery_grace_s()
        limit_reached = self._comm_failures >= limit
        self._state["last_preflight_blockers"] = normalized
        # A short transient staleness must be tolerated for at least the
        # configured recovery grace window even if retries are observed faster
        # than the bounded interval; confirmed safety/configuration faults
        # never enter this transient path and still fail closed immediately.
        if limit_reached and degraded_elapsed >= grace_s:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = exhausted_reason
            self._ownership_release(exhausted_reason, best_effort=True)
            self._persist()
            self._emit("autonomous_degradation_limit_exceeded", "error", {
                "reason": exhausted_reason,
                "degradation_reason": reason,
                "consecutive_failures": self._comm_failures,
                "limit": limit,
                "degraded_elapsed_s": round(degraded_elapsed, 3),
                "recovery_retry_interval_s": count_interval,
                "recovery_grace_s": grace_s,
                "blockers": list(normalized),
                "state": STATE_FAULT,
                "ownership_released": not bool(
                    self._state.get("ownership_held")),
                "writes_sent": 0,
                "physical_transmission": False,
                "no_automatic_retry": True,
                "restoration_obligation_preserved": bool(
                    self._state.get("restoration_required")),
            })
            return self.status()
        self._state["state"] = degraded_state
        self._state["reason"] = reason
        self._persist()
        entering = previous_state == STATE_ACTIVE or (
            previous_state == STATE_RECOVERING and
            previous_reason not in (
                "recovery_evidence_degraded",
                "recovery_communication_lost"))
        if emit_event and entering:
            communication_reason = reason in (
                "communication_lost", "recovery_communication_lost",
                "ownership_renewal_unavailable",
                "recovery_ownership_renewal_unavailable",
                "ownership_history_unavailable")
            event = ("autonomous_communication_lost"
                     if communication_reason else
                     "autonomous_evidence_degraded")
            details = {
                "consecutive_failures": self._comm_failures,
                "limit": limit,
                "degraded_elapsed_s": round(degraded_elapsed, 3),
                "recovery_retry_interval_s": count_interval,
                "recovery_grace_s": grace_s,
                "blockers": list(normalized),
                "writes_sent": 0,
                "writes_suspended": True,
                "regulation_confirmed": False,
                "passive_watchdog_timeout_s": 0,
                "firmware_fallback_expected": False,
                "restoration_obligation_preserved": bool(
                    self._state.get("restoration_required")),
                "physical_transmission": False,
            }
            if communication_reason:
                details["message"] = (
                    "Communication lost; autonomous writes stopped. Stored "
                    "Passive timeout 0/0 disables firmware fallback; inverter "
                    "may hold last RAM schedule.")
            else:
                details["message"] = (
                    "Temporary acquisition evidence degradation/mask "
                    "reacquisition; autonomous writes suspended and "
                    "regulation unconfirmed until complete coherent matching "
                    "evidence is validated.")
            self._emit(event, "warning", details)
        return self.status()

    def record_supervision_failure(
            self, error_class: str, *,
            error_category: str | None = None,
            message: str | None = None) -> dict[str, Any]:
        """Fail closed when the controller cannot complete supervision.

        Called by the controller when execution.supervise() raises.  It never
        writes to the inverter and releases autonomous ownership so a failed
        supervision loop cannot appear active.
        """
        with self._lock:
            category = str(error_category or error_class or
                           "supervision_exception")
            now_iso = _utc_iso(self.wall_clock)
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "supervision_exception"
            self._state["last_preflight_blockers"] = [category]
            self._state["last_supervision_exception"] = {
                "error_class": error_class,
                "error_category": category,
                "message": (message or "")[:300],
                "recorded_at": now_iso,
                "fail_closed": True,
                "no_automatic_retry": True,
            }
            if self._state.get("ownership_held"):
                self._ownership_release(
                    "supervision_exception", best_effort=True)
            self._persist()
            self._emit("autonomous_supervision_failed", "error", {
                "error_class": error_class,
                "error_category": category,
                "message": (message or "")[:300],
                "state": STATE_FAULT,
                "fail_closed": True,
                "ownership_released": not bool(
                    self._state.get("ownership_held")),
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()

    def supervise(self) -> dict[str, Any]:
        """One autonomous supervision cycle; no write when unchanged/safe."""
        with self._lock:
            if self._closed or not self.execution_config.enabled:
                return self.status()
            if self._persist_failed:
                return self.status()
            if self._is_supervised_session():
                return self._supervise_supervised()
            state = self._state.get("state")
            if state in (STATE_MONITORING, STATE_PAUSED,
                         STATE_MANUAL_OWNERSHIP, STATE_FAULT):
                return self.status()
            if state == STATE_RECOVERY_REQUIRED:
                return self.status()
            try:
                authorization = self._ensure_authorization()
            except AutonomousAuthorizationError as exc:
                self._state["state"] = STATE_FAULT
                self._state["reason"] = exc.category
                self._state["last_preflight_blockers"] = (
                    list(exc.blockers) if exc.blockers else [exc.category])
                if self._state.get("ownership_held"):
                    self._ownership_release("authorization_invalid",
                                            best_effort=True)
                self._persist()
                return self.status()
            if state == STATE_RECOVERING:
                return self._supervise_recovery(authorization)
            if state == STATE_COMMUNICATION_LOST:
                return self._supervise_communication_recovery(authorization)
            if state != STATE_ACTIVE:
                return self.status()
            try:
                active_profile = self._required_active_profile()
            except DesiredConfigError as exc:
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "active_profile_unavailable"
                self._state["last_preflight_blockers"] = [
                    "active_profile_unavailable"]
                self._ownership_release("active_profile_unavailable",
                                        best_effort=True)
                self._persist()
                self._emit("autonomous_supervision_blocked", "error", {
                    "blockers": ["active_profile_unavailable"],
                    "message": str(exc),
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self.status()
            # Renew local + independent gateway command ownership; conflict
            # means another owner (e.g. operator manual control) has priority
            # -> yield without writing.
            try:
                self._ownership_renew("autonomous supervision lease renewal")
            except Exception as exc:
                category = self._ownership_error_category(exc)
                if self._is_ownership_conflict(exc, category):
                    self._state["state"] = STATE_MANUAL_OWNERSHIP
                    self._state["reason"] = "ownership_conflict_or_manual_takeover"
                    self._state["ownership_held"] = False
                    self._state["gateway_ownership"] = None
                    self._state["last_preflight_blockers"] = [category]
                    # Best-effort release of our local reservation only; never
                    # touch another owner's gateway lease.
                    try:
                        if self._ownership is not None:
                            self._ownership.release(str(
                                self._state.get("owner_id")))
                    except Exception:
                        pass
                    self._persist()
                    self._emit("autonomous_yielded_to_manual_ownership",
                               "warning", {
                        "category": category, "message": str(exc),
                        "physical_transmission": False,
                    })
                    return self.status()
                if self._is_transient_ownership_failure(exc, category):
                    return self._enter_or_continue_degradation(
                        reason="ownership_renewal_unavailable",
                        blockers=[category],
                        degraded_state=STATE_COMMUNICATION_LOST,
                        exhausted_reason="communication_lost_limit_exceeded")
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "ownership_renewal_failed"
                self._state["last_preflight_blockers"] = [category]
                self._ownership_release("ownership_renewal_failed",
                                        best_effort=True)
                self._persist()
                self._emit("autonomous_ownership_renewal_failed", "error", {
                    "category": category, "message": str(exc),
                    "state": STATE_FAULT, "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                return self.status()
            # Continuous supervision uses the validated local-acquisition
            # snapshot instead of sixteen sequential blocking on-demand reads.
            # The snapshot reader enforces block freshness/age and remains
            # read-only; avoiding the blocking on-demand chain keeps the
            # background status publication fresh and protection monitoring on
            # the configured cadence.
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            blockers = self._preflight(
                snapshot, read_blockers, authorization, active_profile)
            if blockers and self._is_transient_evidence_degradation(
                    snapshot, blockers):
                return self._enter_or_continue_degradation(
                    reason=("communication_lost" if comm_failure
                            else "evidence_degraded"),
                    blockers=blockers,
                    degraded_state=STATE_COMMUNICATION_LOST,
                    exhausted_reason=(
                        "communication_lost_limit_exceeded"
                        if comm_failure else
                        "evidence_degradation_limit_exceeded"))
            actual_op_state = snapshot.get("operating_state")
            last_op_state = self._last_verified_operating_state
            confirmed_transition = bool(
                last_op_state is not None and actual_op_state is not None and
                actual_op_state != last_op_state)
            recoverable_transition = bool(
                confirmed_transition and
                (not blockers or self._is_recoverable_off_grid_transition(
                    snapshot, blockers)))
            if recoverable_transition:
                self._state["state"] = STATE_RECOVERING
                self._state["reason"] = "inverter_restart_or_state_transition_detected"
                self._state["last_preflight_blockers"] = []
                self._persist()
                self._emit("inverter_restart_or_state_transition_detected",
                           "warning", {
                    "previous_operating_state": last_op_state,
                    "observed_operating_state": actual_op_state,
                    "observed_mode": snapshot.get("mode"),
                    "observed_schedule": {
                        key: snapshot.get(key)
                        for key in ("gdes_w", "blo_w", "bup_w")},
                    "physical_transmission": False,
                })
                return self._supervise_recovery(
                    authorization, snapshot=snapshot,
                    read_blockers=read_blockers)
            if comm_failure and blockers:
                # A transient communication/read error must not mask a
                # confirmed safety or configuration failure read from another
                # complete block in the same snapshot.
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "supervision_preflight_blocked"
                self._state["last_preflight_blockers"] = blockers
                self._ownership_release("supervision_preflight_blocked",
                                        best_effort=True)
                self._persist()
                self._emit("autonomous_supervision_blocked", "error", {
                    "blockers": blockers,
                    "physical_transmission": False,
                })
                return self.status()
            if comm_failure:
                return self._enter_or_continue_degradation(
                    reason="communication_lost",
                    blockers=(list(blockers) or list(read_blockers) or
                              ["communication_unavailable"]),
                    degraded_state=STATE_COMMUNICATION_LOST,
                    exhausted_reason="communication_lost_limit_exceeded")
            if blockers:
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "supervision_preflight_blocked"
                self._state["last_preflight_blockers"] = blockers
                self._ownership_release("supervision_preflight_blocked",
                                        best_effort=True)
                self._persist()
                self._emit("autonomous_supervision_blocked", "error", {
                    "blockers": blockers,
                    "physical_transmission": False,
                })
                return self.status()
            if not self._profile_matches(snapshot, active_profile):
                # Divergence from the last explicitly activated profile
                # without an operating-state transition while no manual lease
                # is active is an external operator change: yield, record and
                # never overwrite it.  A saved-but-pending desired reference
                # is not an external change.
                self._state["state"] = STATE_MANUAL_OWNERSHIP
                self._state["reason"] = "external_operator_change_detected"
                self._state["last_preflight_blockers"] = [
                    "external_operator_change_detected"]
                self._last_verified_actual = self._public_actual(snapshot)
                self._ownership_release("external_operator_change",
                                        best_effort=True)
                self._persist()
                self._emit("external_operator_change_detected", "warning", {
                    "differences": self._profile_differences(
                        snapshot, active_profile),
                    "observed": self._public_actual(snapshot),
                    "desired": dict(active_profile),
                    "active_profile": dict(active_profile),
                    "stored_desired": dict(self._current_desired()),
                    "restoration_obligation_preserved": bool(
                        self._state.get("restoration_required")),
                    "physical_transmission": False,
                })
                return self.status()
            # Exact match: zero writes; refresh verified state.
            self._last_verified_actual = self._public_actual(snapshot)
            self._last_verified_at = _utc_iso(self.wall_clock)
            self._last_verified_operating_state = actual_op_state
            self._state["state"] = STATE_ACTIVE
            self._state["reason"] = "active_fixed_passive_verified_unchanged"
            self._state["active_profile"] = dict(active_profile)
            self._state["last_preflight_blockers"] = []
            self._mark_supervision_success()
            self._persist()
            return self.status()

    def _supervise_recovery(self, authorization: Mapping[str, Any], *,
                            snapshot: Mapping[str, Any] | None = None,
                            read_blockers: list[str] | None = None
                            ) -> dict[str, Any]:
        if self._persist_failed:
            return self.status()
        desired = self._stored_active_profile()
        issue = None
        if not self._restoration_obligation_valid():
            issue = "restoration_obligation_missing"
        elif desired is None:
            issue = "active_profile_unavailable"
        if issue:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = issue
            self._state["last_preflight_blockers"] = [issue]
            if self._state.get("ownership_held"):
                self._ownership_release(issue, best_effort=True)
            self._persist()
            self._emit("autonomous_recovery_blocked", "error", {
                "error_category": issue,
                "state": STATE_FAULT,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        if snapshot is None:
            try:
                self._ensure_clients(authorization)
                if not self._state.get("ownership_held"):
                    generation = int(self._state.get("generation", 0)) + 1
                    self._state["generation"] = generation
                    self._ownership_acquire(
                        generation=generation,
                        reason="controller_restart_recovery")
                else:
                    self._ownership_renew(
                        "controller_restart_recovery_renewal")
            except Exception as exc:
                category = self._ownership_error_category(exc)
                if self._is_transient_ownership_failure(exc, category):
                    return self._enter_or_continue_degradation(
                        reason="recovery_ownership_renewal_unavailable",
                        blockers=[category],
                        degraded_state=STATE_RECOVERING,
                        exhausted_reason=(
                            "recovery_communication_limit_exceeded"))
                self._state["state"] = STATE_FAULT
                self._state["reason"] = "recovery_ownership_handover_failed"
                self._state["last_preflight_blockers"] = [category]
                self._persist()
                return self.status()
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
        else:
            comm_failure = False
        blockers = self._preflight(
            snapshot, read_blockers or [], authorization, desired)
        if blockers and self._is_transient_evidence_degradation(
                snapshot, blockers):
            return self._enter_or_continue_degradation(
                reason=("recovery_communication_lost" if comm_failure
                        else "recovery_evidence_degraded"),
                blockers=blockers,
                degraded_state=STATE_RECOVERING,
                exhausted_reason=(
                    "recovery_communication_limit_exceeded"
                    if comm_failure else
                    "recovery_evidence_limit_exceeded"))
        if blockers and self._is_recoverable_off_grid_transition(
                snapshot, blockers):
            has_transient = any(
                self._is_transient_evidence_blocker(snapshot, blocker)
                for blocker in blockers)
            if comm_failure or has_transient:
                return self._enter_or_continue_degradation(
                    reason=("recovery_communication_lost" if comm_failure
                            else "recovery_evidence_degraded"),
                    blockers=blockers,
                    degraded_state=STATE_RECOVERING,
                    exhausted_reason=(
                        "recovery_communication_limit_exceeded"
                        if comm_failure else
                        "recovery_evidence_limit_exceeded"))
            self._state["state"] = STATE_RECOVERING
            self._state["reason"] = "recovery_preflight_blocked"
            self._state["last_preflight_blockers"] = blockers
            self._persist()
            return self.status()
        if comm_failure and blockers:
            # Confirmed safety/configuration failure read alongside a
            # transient read failure remains terminal, not degradation.
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "recovery_preflight_blocked"
            self._state["last_preflight_blockers"] = blockers
            self._ownership_release("recovery_preflight_blocked",
                                    best_effort=True)
            self._persist()
            return self.status()
        if comm_failure:
            return self._enter_or_continue_degradation(
                reason="recovery_communication_lost",
                blockers=(list(blockers) or list(read_blockers or []) or
                          ["communication_unavailable"]),
                degraded_state=STATE_RECOVERING,
                exhausted_reason="recovery_communication_limit_exceeded")
        if blockers:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "recovery_preflight_blocked"
            self._state["last_preflight_blockers"] = blockers
            self._ownership_release("recovery_preflight_blocked",
                                    best_effort=True)
            self._persist()
            return self.status()
        profile_matches = self._profile_matches(snapshot, desired)
        if not profile_matches and \
                getattr(self.execution_config, "write_management_mode", "per_boot_legacy") == \
                "per_boot_legacy" and \
                self._restart_write_count >= \
                self.execution_config.max_writes_per_boot:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "restart_recovery_write_budget_exhausted"
            self._state["last_preflight_blockers"] = [
                "restart_recovery_write_budget_exhausted"]
            self._ownership_release("restart_budget_exhausted",
                                    best_effort=True)
            self._persist()
            return self.status()
        enforce_cooldown = bool(
            self._last_write_mono is not None and
            self.execution_config.write_cooldown_s > 0)
        writes_before = self._write_count_boot
        ok, current, apply_result = self._apply_desired_profile(
            authorization, desired, snapshot,
            enforce_cooldown=enforce_cooldown)
        # Count only physical recovery writes, including a write that
        # transmitted but then failed verification; a verified matching
        # profile completes recovery with zero writes and consumes no budget.
        performed_writes = max(0, self._write_count_boot - writes_before)
        if performed_writes:
            self._restart_write_count += performed_writes
        if not ok:
            if apply_result.get("error_category") in (
                    "write_cooldown_active", "write_rate_window_exceeded"):
                self._state["state"] = STATE_RECOVERING
                self._state["reason"] = (
                    "recovery_write_cooldown_active"
                    if apply_result.get("error_category") ==
                    "write_cooldown_active" else
                    "recovery_write_rate_limited")
                self._persist()
                return self.status()
            self._state["state"] = (
                STATE_RECOVERY_REQUIRED if self._unresolved_write else STATE_FAULT)
            self._state["reason"] = str(
                apply_result.get("error_category") or "recovery_failed")
            self._state["last_preflight_blockers"] = [
                str(apply_result.get("error_category") or "recovery_failed")]
            self._last_verified_actual = self._public_actual(current)
            self._ownership_release("recovery_failed", best_effort=True)
            self._persist()
            return self.status()
        self._state["state"] = STATE_ACTIVE
        self._state["reason"] = "recovered_fixed_passive_verified"
        self._state["active_profile"] = dict(desired)
        self._state["last_preflight_blockers"] = []
        self._last_verified_actual = self._public_actual(current)
        self._last_verified_at = _utc_iso(self.wall_clock)
        self._last_verified_operating_state = current.get("operating_state")
        self._mark_supervision_success()
        self._persist()
        self._emit("autonomous_recovery_verified", "info", {
            "state": STATE_ACTIVE,
            "restart_recovery_writes": self._restart_write_count,
            "original_snapshot_preserved": True,
            "physical_transmission": bool(
                apply_result.get("physical_transmission")),
        })
        return self.status()

    @staticmethod
    def _ownership_error_category(exc: BaseException) -> str:
        category = getattr(exc, "category", None)
        if isinstance(exc, (SnapshotClientError,
                            CommandOwnershipClientError)):
            category = exc.category
        if category:
            return str(category)
        if isinstance(exc, (TimeoutError, ConnectionError, OSError,
                            http.client.HTTPException, socket.timeout)):
            return "transport_error"
        return "ownership_renewal_error"

    @staticmethod
    def _is_ownership_conflict(exc: BaseException, category: str) -> bool:
        return bool(
            category == "ownership_conflict" or
            "conflict" in category.lower() or
            "held by" in str(exc).lower() or
            (isinstance(exc, SnapshotClientError) and
             exc.category == "ownership_conflict"))

    @classmethod
    def _is_transient_ownership_failure(
            cls, exc: BaseException, category: str) -> bool:
        if cls._is_ownership_conflict(exc, category):
            return False
        if category in _OWNERSHIP_TRANSIENT_TRANSPORT_CATEGORIES:
            return True
        return bool(
            category in ("transport_error", "ownership_renewal_error") and
            isinstance(exc, (TimeoutError, ConnectionError, OSError,
                             http.client.HTTPException, socket.timeout)))

    @staticmethod
    def _ownership_history_event_verdict(
            event: str, details: Mapping[str, Any],
            owner_id: str | None) -> str:
        """Classify one retained owner event as clear, takeover or uncertain."""
        if event in _OWNERSHIP_CONTROL_HISTORY_EVENTS:
            mode = details.get("mode")
            event_owner = details.get("owner_id")
            if not isinstance(mode, str) or not isinstance(event_owner, str) \
                    or not mode or not event_owner:
                return "uncertain"
            if event_owner == owner_id and mode == AUTONOMOUS_OWNERSHIP_MODE:
                return "clear"
            return "takeover"
        if event == "ownership_yielded":
            lease = details.get("lease")
            if not isinstance(lease, Mapping):
                return "uncertain"
            mode = lease.get("mode")
            event_owner = lease.get("owner_id")
            if not isinstance(mode, str) or not isinstance(event_owner, str) \
                    or not mode or not event_owner:
                return "uncertain"
            if event_owner == owner_id and mode == AUTONOMOUS_OWNERSHIP_MODE:
                return "clear"
            return "takeover"
        return "clear"

    @staticmethod
    def _ownership_history_row_verdict(
            row: Mapping[str, Any]) -> tuple[str | None, str | None]:
        """Validate one retained owner event row's integrity/hash chain data.

        Returns ``(error_category, None)`` when corrupted/unverifiable, or
        ``(None, event)`` for a well-formed hash-chained row.
        """
        if not isinstance(row, Mapping):
            return "ownership_history_invalid_response", None
        if row.get("contract") != CONTROLLER_CONTRACT:
            return "ownership_history_corrupted", None
        sequence = row.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or \
                sequence < 1:
            return "ownership_history_sequence_invalid", None
        if _parse_iso(row.get("timestamp")) is None:
            return "ownership_history_timestamp_invalid", None
        if not isinstance(row.get("event"), str) or not row.get("event"):
            return "ownership_history_invalid_response", None
        details = row.get("details")
        if details is not None and not isinstance(details, Mapping):
            return "ownership_history_corrupted", None
        for key in ("hash", "prev_hash"):
            digest = row.get(key)
            if not isinstance(digest, str) or len(digest) != 64 or \
                    any(ch not in "0123456789abcdef" for ch in digest):
                return "ownership_history_corrupted", None
        try:
            expected = _canonical_digest({
                key: value for key, value in row.items() if key != "hash"})
        except (TypeError, ValueError):
            return "ownership_history_corrupted", None
        if row.get("hash") != expected:
            return "ownership_history_corrupted", None
        return None, str(row.get("event"))

    def _last_verified_supervision_start(
            self) -> tuple[str | None, dict[str, Any]]:
        """Earliest valid last-verified supervision anchor for recovery."""
        candidates: list[tuple[datetime, str, str]] = []
        for key in ("last_successful_supervision_at",
                    "last_execution_verified_at"):
            raw = self._state.get(key)
            parsed = _parse_iso(raw)
            if parsed is not None:
                candidates.append((parsed, str(raw), key))
        if not candidates:
            return None, {
                "category": "ownership_history_supervision_anchor_missing"}
        parsed, raw, key = min(candidates, key=lambda item: item[0])
        now = self.wall_clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
        if parsed > now:
            return None, {
                "category": "ownership_history_supervision_anchor_invalid",
                "source": key,
            }
        return raw, {"source": key}

    def _inspect_ownership_history_since(
            self, started_at: str | None,
            owner_id: str | None) -> tuple[str, dict[str, Any]]:
        """Verify complete, intact, non-empty owner history since supervision.

        The retained hash-chained owner event journal must be non-empty, cover
        the entire interval from the last verified supervision through the
        current history head with contiguous sequences and valid hash links,
        and contain no conflicting/manual control ownership event in that
        interval.  Empty, incomplete, discontinuous, corrupted or otherwise
        unverifiable history returns ``uncertain`` and never authorizes
        automatic recovery.
        """
        start = _parse_iso(started_at)
        if start is None:
            return "uncertain", {
                "category": "ownership_history_start_unknown",
                "started_at": started_at,
            }
        if not isinstance(owner_id, str) or not owner_id:
            return "uncertain", {
                "category": "ownership_history_owner_unknown"}
        method = getattr(self._ownership, "ownership_events", None)
        if not callable(method):
            return "uncertain", {
                "category": "ownership_history_unavailable"}
        before_sequence: int | None = None
        linked_newer_row: Mapping[str, Any] | None = None
        inspected = 0
        for _page in range(_OWNERSHIP_HISTORY_MAX_PAGES):
            envelope = method(
                limit=_OWNERSHIP_HISTORY_PAGE_LIMIT,
                before_sequence=before_sequence, newest_first=True)
            if not isinstance(envelope, Mapping) or \
                    envelope.get("contract") != SNAPSHOT_CONTRACT or \
                    envelope.get("read_only") is not True or \
                    not isinstance(envelope.get("events"), list):
                return "uncertain", {
                    "category": "ownership_history_invalid_response"}
            rows = envelope["events"]
            count = envelope.get("count")
            if isinstance(count, bool) or not isinstance(count, int) or \
                    count != len(rows):
                return "uncertain", {
                    "category": "ownership_history_invalid_response"}
            if len(rows) > _OWNERSHIP_HISTORY_PAGE_LIMIT:
                return "uncertain", {
                    "category": "ownership_history_invalid_response"}
            if not rows:
                return "uncertain", {
                    "category": ("ownership_history_empty" if inspected == 0
                                 else "ownership_history_incomplete"),
                    "events_inspected": inspected,
                }
            previous_in_page: Mapping[str, Any] | None = None
            for row in rows:
                verdict, event = self._ownership_history_row_verdict(row)
                if verdict is not None:
                    return "uncertain", {
                        "category": verdict,
                        "sequence": (row.get("sequence")
                                     if isinstance(row, Mapping) else None),
                    }
                sequence = int(row["sequence"])
                row_ts = _parse_iso(row.get("timestamp"))
                if row_ts is None:  # pragma: no cover - validated above
                    return "uncertain", {
                        "category": "ownership_history_timestamp_invalid"}
                if previous_in_page is not None:
                    older_sequence = previous_in_page.get("sequence")
                    if sequence >= older_sequence or \
                            sequence != older_sequence - 1:
                        return "uncertain", {
                            "category": "ownership_history_discontinuous",
                            "newer_sequence": older_sequence,
                            "older_sequence": sequence,
                        }
                    if previous_in_page.get("prev_hash") != row.get("hash"):
                        return "uncertain", {
                            "category": "ownership_history_corrupted",
                            "sequence": sequence,
                        }
                elif linked_newer_row is not None:
                    linked_sequence = linked_newer_row.get("sequence")
                    if sequence >= linked_sequence or \
                            sequence != linked_sequence - 1:
                        return "uncertain", {
                            "category": "ownership_history_discontinuous",
                            "newer_sequence": linked_sequence,
                            "older_sequence": sequence,
                        }
                    if linked_newer_row.get("prev_hash") != row.get("hash"):
                        return "uncertain", {
                            "category": "ownership_history_corrupted",
                            "sequence": sequence,
                        }
                if row_ts <= start:
                    if row_ts == start:
                        inspected += 1
                        details = row.get("details")
                        details = (details if isinstance(details, Mapping)
                                   else {})
                        verdict_kind = self._ownership_history_event_verdict(
                            event or "", details, owner_id)
                        if verdict_kind == "takeover":
                            lease = details.get("lease")
                            event_owner = details.get("owner_id")
                            if event_owner is None and \
                                    isinstance(lease, Mapping):
                                event_owner = lease.get("owner_id")
                            return "takeover", {
                                "category": "ownership_conflict_history",
                                "event": event,
                                "event_owner_id": event_owner,
                                "timestamp": row.get("timestamp"),
                                "sequence": sequence,
                            }
                        if verdict_kind == "uncertain":
                            return "uncertain", {
                                "category":
                                    "ownership_history_event_uncertain",
                                "event": event,
                                "timestamp": row.get("timestamp"),
                                "sequence": sequence,
                            }
                    return "clear", {
                        "events_inspected": inspected,
                        "anchor_timestamp": row.get("timestamp"),
                        "anchor_sequence": sequence,
                        "retained_window_verified": True,
                        "history_head_sequence": (
                            int(envelope["events"][0]["sequence"])),
                    }
                inspected += 1
                details = row.get("details")
                details = details if isinstance(details, Mapping) else {}
                verdict_kind = self._ownership_history_event_verdict(
                    event or "", details, owner_id)
                if verdict_kind == "takeover":
                    lease = details.get("lease")
                    event_owner = details.get("owner_id")
                    if event_owner is None and isinstance(lease, Mapping):
                        event_owner = lease.get("owner_id")
                    return "takeover", {
                        "category": "ownership_conflict_history",
                        "event": event,
                        "event_owner_id": event_owner,
                        "timestamp": row.get("timestamp"),
                        "sequence": sequence,
                    }
                if verdict_kind == "uncertain":
                    return "uncertain", {
                        "category": "ownership_history_event_uncertain",
                        "event": event,
                        "timestamp": row.get("timestamp"),
                        "sequence": sequence,
                    }
                previous_in_page = row
            if len(rows) < _OWNERSHIP_HISTORY_PAGE_LIMIT:
                # Retained history ended before reaching the last verified
                # supervision boundary: coverage is incomplete/unverifiable.
                return "uncertain", {
                    "category": "ownership_history_incomplete",
                    "events_inspected": inspected,
                }
            oldest_sequence = int(rows[-1]["sequence"])
            if before_sequence is not None and \
                    oldest_sequence >= before_sequence:
                return "uncertain", {
                    "category": "ownership_history_discontinuous",
                    "before_sequence": before_sequence,
                    "oldest_sequence": oldest_sequence,
                }
            before_sequence = oldest_sequence
            linked_newer_row = rows[-1]
        return "uncertain", {
            "category": "ownership_history_page_limit",
            "events_inspected": inspected,
        }

    def _inspect_ownership_continuity_evidence(
            self, owner_id: str | None) -> tuple[str, dict[str, Any]]:
        """Require proven continuity of both original ownership leases.

        Missing original leases are never accepted solely on the basis of the
        event journal because failed event appends cannot be ruled out.  Both
        the local owner lease and (when enforced) the gateway command lease
        must be present in authoritative status with their original verified
        lease identity and acquisition time unchanged.
        """
        if not isinstance(owner_id, str) or not owner_id:
            return "uncertain", {
                "category": "ownership_continuity_owner_unknown"}
        anchor = self._state.get("verified_ownership_continuity")
        evidence: dict[str, Any] = {
            "local": "not_available", "gateway": "not_available"}
        status_method = getattr(self._ownership, "ownership_status", None)
        if not callable(status_method):
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "local",
                "reason": "status_unavailable",
            }
        envelope = status_method()
        if not isinstance(envelope, Mapping):
            return "uncertain", {
                "category": "ownership_continuity_invalid_response",
                "scope": "local"}
        status = (envelope.get("ownership")
                  if isinstance(envelope.get("ownership"), Mapping)
                  else envelope)
        if not isinstance(status, Mapping):
            return "uncertain", {
                "category": "ownership_continuity_invalid_response",
                "scope": "local"}
        active = status.get("active")
        lease = status.get("lease")
        if active is not None and not isinstance(active, bool):
            return "uncertain", {
                "category": "ownership_continuity_invalid_response",
                "scope": "local"}
        if lease is not None and not isinstance(lease, Mapping):
            return "uncertain", {
                "category": "ownership_continuity_invalid_response",
                "scope": "local"}
        if not (active is True or lease is not None):
            return "uncertain", {
                "category": "ownership_continuity_missing",
                "scope": "local",
                "reason": "original_local_lease_absent",
            }
        if not isinstance(lease, Mapping):
            return "uncertain", {
                "category": "ownership_continuity_invalid_response",
                "scope": "local"}
        mode = lease.get("mode")
        lease_owner = lease.get("owner_id")
        if not isinstance(mode, str) or \
                not isinstance(lease_owner, str) or not mode or \
                not lease_owner:
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "local"}
        if mode != AUTONOMOUS_OWNERSHIP_MODE or \
                lease_owner != owner_id:
            return "takeover", {
                "category": "ownership_conflict",
                "event": "ownership_status",
                "event_owner_id": lease_owner,
                "mode": mode,
            }
        lease_id = lease.get("lease_id")
        if not isinstance(lease_id, str) or not lease_id:
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "local",
            }
        anchor_local = (
            anchor.get("local_lease")
            if isinstance(anchor, Mapping) else None)
        if not isinstance(anchor_local, Mapping) or \
                not isinstance(anchor_local.get("lease_id"), str) or \
                not anchor_local.get("lease_id"):
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "local",
                "reason": "verified_local_anchor_missing",
            }
        if anchor_local.get("owner_id") != owner_id or \
                anchor_local.get("mode") != \
                AUTONOMOUS_OWNERSHIP_MODE:
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "local",
                "reason": "verified_local_anchor_mismatch",
            }
        if anchor_local.get("lease_id") != lease_id:
            return "uncertain", {
                "category": "ownership_continuity_discontinuous",
                "scope": "local",
                "anchor_lease_id": anchor_local.get("lease_id"),
                "current_lease_id": lease_id,
            }
        anchor_acquired = anchor_local.get("acquired_at")
        current_acquired = lease.get("acquired_at")
        if isinstance(anchor_acquired, str) and \
                anchor_acquired and \
                isinstance(current_acquired, str) and \
                current_acquired and \
                anchor_acquired != current_acquired:
            return "uncertain", {
                "category": "ownership_continuity_discontinuous",
                "scope": "local",
                "reason": "acquired_at_changed",
            }
        evidence["local"] = "continuity_verified"
        writer_status = getattr(self._writer, "status", None)
        if self._gateway_ownership_supported():
            if not callable(writer_status):
                return "uncertain", {
                    "category": "ownership_continuity_unverifiable",
                    "scope": "gateway",
                    "reason": "status_unavailable",
                }
            envelope = writer_status()
            ownership = (envelope.get("ownership")
                         if isinstance(envelope, Mapping) else None)
            if not isinstance(ownership, Mapping):
                return "uncertain", {
                    "category": "ownership_continuity_invalid_response",
                    "scope": "gateway"}
            if ownership.get("ownership_enforced") is not True:
                return "uncertain", {
                    "category": "ownership_continuity_unverifiable",
                    "scope": "gateway",
                    "reason": "ownership_not_enforced",
                }
            active_leases = ownership.get("active_leases")
            if active_leases is None and \
                    isinstance(ownership.get("active"), Mapping):
                active_leases = list(ownership["active"].values())
            if not isinstance(active_leases, list) or any(
                    not isinstance(item, Mapping)
                    for item in active_leases):
                return "uncertain", {
                    "category": "ownership_continuity_invalid_response",
                    "scope": "gateway"}
            channel = self.config.gateway.channel
            slave_id = int(self.config.gateway.slave_id)
            relevant = [
                lease for lease in active_leases
                if (lease.get("channel") in (None, channel) and
                    lease.get("slave_id") in (None, slave_id) and
                    lease.get("device_id") in (None, self.config.device_id))
            ]
            conflicts = [
                lease for lease in relevant
                if lease.get("owner_id") != owner_id or
                lease.get("mode") != AUTONOMOUS_OWNERSHIP_MODE]
            if conflicts:
                conflicting = conflicts[0]
                return "takeover", {
                    "category": "ownership_conflict",
                    "event": "gateway_ownership_status",
                    "event_owner_id": conflicting.get("owner_id"),
                    "mode": conflicting.get("mode"),
                }
            own_leases = [
                lease for lease in relevant
                if lease.get("owner_id") == owner_id and
                lease.get("mode") == AUTONOMOUS_OWNERSHIP_MODE]
            if not own_leases:
                return "uncertain", {
                    "category": "ownership_continuity_missing",
                    "scope": "gateway",
                    "reason": "original_gateway_lease_absent",
                }
            if len(own_leases) > 1:
                return "uncertain", {
                    "category": "ownership_continuity_unverifiable",
                    "scope": "gateway",
                    "reason": "multiple_active_controller_leases",
                }
            lease = own_leases[0]
            lease_id = lease.get("lease_id")
            if not isinstance(lease_id, str) or not lease_id:
                return "uncertain", {
                    "category": "ownership_continuity_unverifiable",
                    "scope": "gateway",
                }
            anchor_gateway = (
                anchor.get("gateway_lease")
                if isinstance(anchor, Mapping) else None)
            if not isinstance(anchor_gateway, Mapping) or \
                    not isinstance(anchor_gateway.get("lease_id"), str) \
                    or not anchor_gateway.get("lease_id"):
                return "uncertain", {
                    "category": "ownership_continuity_unverifiable",
                    "scope": "gateway",
                    "reason": "verified_gateway_anchor_missing",
                }
            if anchor_gateway.get("owner_id") != owner_id or \
                    anchor_gateway.get("mode") != \
                    AUTONOMOUS_OWNERSHIP_MODE:
                return "uncertain", {
                    "category": "ownership_continuity_unverifiable",
                    "scope": "gateway",
                    "reason": "verified_gateway_anchor_mismatch",
                }
            if anchor_gateway.get("lease_id") != lease_id:
                return "uncertain", {
                    "category": "ownership_continuity_discontinuous",
                    "scope": "gateway",
                    "anchor_lease_id": anchor_gateway.get("lease_id"),
                    "current_lease_id": lease_id,
                }
            anchor_acquired = anchor_gateway.get("acquired_at")
            current_acquired = lease.get("acquired_at")
            if isinstance(anchor_acquired, str) and \
                    anchor_acquired and \
                    isinstance(current_acquired, str) and \
                    current_acquired and \
                    anchor_acquired != current_acquired:
                return "uncertain", {
                    "category": "ownership_continuity_discontinuous",
                    "scope": "gateway",
                    "reason": "acquired_at_changed",
                }
            evidence["gateway"] = "continuity_verified"
        if evidence["local"] != "continuity_verified":
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "local",
            }
        if self._gateway_ownership_supported() and \
                evidence["gateway"] != "continuity_verified":
            return "uncertain", {
                "category": "ownership_continuity_unverifiable",
                "scope": "gateway",
            }
        return "clear", evidence

    def _block_communication_recovery_history_uncertain(
            self, category: str, message: str) -> dict[str, Any]:
        self._state["state"] = STATE_FAULT
        self._state["reason"] = (
            "communication_recovery_ownership_history_uncertain")
        self._state["last_preflight_blockers"] = [category]
        if self._state.get("ownership_held"):
            self._ownership_release("ownership_history_uncertain",
                                    best_effort=True)
        self._persist()
        self._emit("autonomous_ownership_history_uncertain", "error", {
            "category": category, "message": message[:300],
            "state": STATE_FAULT, "physical_transmission": False,
            "no_automatic_retry": True,
        })
        return self.status()

    def _verify_communication_recovery_ownership_history(
            self, authorization: Mapping[str, Any], *,
            verify_continuity: bool = True
    ) -> dict[str, Any] | None:
        started_at, start_info = self._last_verified_supervision_start()
        if started_at is None:
            return self._block_communication_recovery_history_uncertain(
                str(start_info.get("category") or
                    "ownership_history_supervision_anchor_missing"),
                "Last verified supervision anchor is unavailable")
        try:
            if self._ownership is None:
                self._ensure_clients(authorization)
            verdict, info = self._inspect_ownership_history_since(
                started_at, self._state.get("owner_id"))
            if verdict == "takeover":
                return self._yield_to_manual_on_ownership_conflict(
                    str(info.get("category") or "ownership_conflict_history"),
                    ("Control ownership takeover detected during communication "
                     f"loss: {info.get('event')} "
                     f"owner={info.get('event_owner_id')}"),
                    reason=("ownership_conflict_or_manual_takeover_during_"
                            "communication_loss"))
            if verdict == "uncertain":
                return self._block_communication_recovery_history_uncertain(
                    str(info.get("category") or
                        "ownership_history_uncertain"),
                    "Control ownership history could not be verified after "
                    "communication loss")
            if verify_continuity:
                continuity, continuity_info = \
                    self._inspect_ownership_continuity_evidence(
                        self._state.get("owner_id"))
                if continuity == "takeover":
                    return self._yield_to_manual_on_ownership_conflict(
                        str(continuity_info.get("category") or
                            "ownership_conflict_history"),
                        ("Authoritative ownership continuity shows takeover "
                         f"owner={continuity_info.get('event_owner_id')} "
                         f"mode={continuity_info.get('mode')}"),
                        reason=("ownership_conflict_or_manual_takeover_during_"
                                "communication_loss"))
                if continuity == "uncertain":
                    return self._block_communication_recovery_history_uncertain(
                        str(continuity_info.get("category") or
                            "ownership_continuity_unverifiable"),
                        "Authoritative ownership continuity could not be "
                        "verified after communication loss")
        except Exception as exc:
            category = self._ownership_error_category(exc)
            if self._is_ownership_conflict(exc, category):
                return self._yield_to_manual_on_ownership_conflict(
                    category, str(exc),
                    reason=("ownership_conflict_or_manual_takeover_during_"
                            "communication_loss"))
            if self._is_transient_ownership_failure(exc, category):
                return self._enter_or_continue_degradation(
                    reason="ownership_history_unavailable",
                    blockers=[category],
                    degraded_state=STATE_COMMUNICATION_LOST,
                    exhausted_reason="communication_lost_limit_exceeded")
            return self._block_communication_recovery_history_uncertain(
                category, f"{type(exc).__name__}: {exc}")
        return None

    def _yield_to_manual_on_ownership_conflict(
            self, category: str, message: str, *, reason: str) -> dict[str, Any]:
        self._state["state"] = STATE_MANUAL_OWNERSHIP
        self._state["reason"] = reason
        self._state["ownership_held"] = False
        self._state["gateway_ownership"] = None
        self._state["last_preflight_blockers"] = [category]
        try:
            if self._ownership is not None:
                self._ownership.release(str(self._state.get("owner_id")))
        except Exception:
            pass
        self._persist()
        self._emit("autonomous_yielded_to_manual_ownership", "warning", {
            "category": category, "message": message, "reason": reason,
            "physical_transmission": False,
        })
        return self.status()

    def _renew_communication_recovery_ownership(
            self, authorization: Mapping[str, Any], reason: str
    ) -> dict[str, Any] | None:
        try:
            if not self._state.get("ownership_held"):
                self._ensure_clients(authorization)
                generation = int(self._state.get("generation", 0)) + 1
                self._state["generation"] = generation
                self._ownership_acquire(
                    generation=generation,
                    reason=f"{reason} fresh lease acquire")
            else:
                self._ownership_renew(f"{reason} lease renewal")
        except Exception as exc:
            category = self._ownership_error_category(exc)
            if self._is_ownership_conflict(exc, category):
                return self._yield_to_manual_on_ownership_conflict(
                    category, str(exc),
                    reason=("ownership_conflict_or_manual_takeover_during_"
                            "communication_loss"))
            if self._is_transient_ownership_failure(exc, category):
                return self._enter_or_continue_degradation(
                    reason="ownership_renewal_unavailable",
                    blockers=[category],
                    degraded_state=STATE_COMMUNICATION_LOST,
                    exhausted_reason="communication_lost_limit_exceeded")
            self._state["state"] = STATE_FAULT
            self._state["reason"] = (
                "communication_recovery_ownership_renewal_failed")
            self._state["last_preflight_blockers"] = [category]
            self._ownership_release(
                "communication_recovery_ownership_failed", best_effort=True)
            self._persist()
            self._emit("autonomous_ownership_renewal_failed", "error", {
                "category": category, "message": str(exc),
                "state": STATE_FAULT, "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        return None

    def _supervise_communication_recovery(self, authorization: Mapping[str, Any]
                                          ) -> dict[str, Any]:
        if self._persist_failed:
            return self.status()
        if not self._restoration_obligation_valid():
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "restoration_obligation_missing"
            self._state["last_preflight_blockers"] = [
                "restoration_obligation_missing"]
            if self._state.get("ownership_held"):
                self._ownership_release("restoration_obligation_missing",
                                        best_effort=True)
            self._persist()
            self._emit("autonomous_communication_recovery_blocked", "error", {
                "error_category": "restoration_obligation_missing",
                "state": STATE_FAULT,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        try:
            active_profile = self._required_active_profile()
        except DesiredConfigError as exc:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "active_profile_unavailable"
            self._state["last_preflight_blockers"] = [
                "active_profile_unavailable"]
            if self._state.get("ownership_held"):
                self._ownership_release("active_profile_unavailable",
                                        best_effort=True)
            self._persist()
            self._emit("autonomous_communication_recovery_blocked", "error", {
                "error_category": "active_profile_unavailable",
                "message": str(exc),
                "state": STATE_FAULT,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        # Verify retained owner control-ownership history before renewing or
        # reading: any manual/conflicting takeover during the outage blocks
        # automatic activation, and unavailable/uncertain history stays
        # blocked rather than guessing authority.
        failed = self._verify_communication_recovery_ownership_history(
            authorization)
        if failed is not None:
            return failed
        # EMS-12: every communication-loss recovery attempt renews/verifies
        # local + gateway ownership before reading, and never reports ACTIVE
        # without valid leases.
        failed = self._renew_communication_recovery_ownership(
            authorization, "communication_loss_recovery")
        if failed is not None:
            return failed
        snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
            read_client=self._readiness_read_client())
        blockers = self._preflight(
            snapshot, read_blockers, authorization, active_profile)
        if blockers and self._is_transient_evidence_degradation(
                snapshot, blockers):
            return self._enter_or_continue_degradation(
                reason=("communication_lost" if comm_failure
                        else "evidence_degraded"),
                blockers=blockers,
                degraded_state=STATE_COMMUNICATION_LOST,
                exhausted_reason=(
                    "communication_lost_limit_exceeded" if comm_failure
                    else "evidence_degradation_limit_exceeded"))
        actual_op_state = snapshot.get("operating_state")
        last_op_state = self._last_verified_operating_state
        confirmed_transition = bool(
            last_op_state is not None and actual_op_state is not None and
            actual_op_state != last_op_state)
        recoverable_transition = bool(
            confirmed_transition and
            (not blockers or self._is_recoverable_off_grid_transition(
                snapshot, blockers)))
        if recoverable_transition:
            self._state["state"] = STATE_RECOVERING
            self._state["reason"] = "communication_recovery_state_transition"
            self._persist()
            return self._supervise_recovery(
                authorization, snapshot=snapshot,
                read_blockers=read_blockers)
        if comm_failure and blockers:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "communication_recovery_preflight_blocked"
            self._state["last_preflight_blockers"] = blockers
            self._ownership_release("communication_recovery_blocked",
                                    best_effort=True)
            self._persist()
            return self.status()
        if comm_failure:
            return self._enter_or_continue_degradation(
                reason="communication_lost",
                blockers=(list(blockers) or list(read_blockers) or
                          ["communication_unavailable"]),
                degraded_state=STATE_COMMUNICATION_LOST,
                exhausted_reason="communication_lost_limit_exceeded")
        if blockers:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "communication_recovery_preflight_blocked"
            self._state["last_preflight_blockers"] = blockers
            self._ownership_release("communication_recovery_blocked",
                                    best_effort=True)
            self._persist()
            return self.status()
        if not self._profile_matches(snapshot, active_profile):
            self._state["state"] = STATE_MANUAL_OWNERSHIP
            self._state["reason"] = "external_operator_change_detected"
            self._state["last_preflight_blockers"] = [
                "external_operator_change_detected"]
            self._ownership_release("external_operator_change",
                                    best_effort=True)
            self._persist()
            self._emit("external_operator_change_detected", "warning", {
                "differences": self._profile_differences(
                    snapshot, active_profile),
                "observed": self._public_actual(snapshot),
                "active_profile": dict(active_profile),
                "stored_desired": dict(self._current_desired()),
                "physical_transmission": False,
            })
            return self.status()
        if not self._restoration_obligation_valid():
            self._state["state"] = STATE_FAULT
            self._state["reason"] = "restoration_obligation_missing"
            self._state["last_preflight_blockers"] = [
                "restoration_obligation_missing"]
            if self._state.get("ownership_held"):
                self._ownership_release("restoration_obligation_missing",
                                        best_effort=True)
            self._persist()
            self._emit("autonomous_communication_recovery_blocked", "error", {
                "error_category": "restoration_obligation_missing",
                "state": STATE_FAULT,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        # Final ownership validation immediately before reporting ACTIVE.
        failed = self._renew_communication_recovery_ownership(
            authorization, "communication_loss_recovery_final_verify")
        if failed is not None:
            return failed
        lease_ok, lease_reason = self._ownership_lease_valid_for_active()
        if not lease_ok:
            self._state["state"] = STATE_FAULT
            self._state["reason"] = lease_reason or "ownership_invalid"
            self._state["last_preflight_blockers"] = [
                lease_reason or "ownership_invalid"]
            self._ownership_release("communication_recovery_lease_invalid",
                                    best_effort=True)
            self._persist()
            self._emit("autonomous_communication_recovery_blocked", "error", {
                "error_category": lease_reason or "ownership_invalid",
                "state": STATE_FAULT,
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self.status()
        # Re-verify the complete ownership history and both original lease
        # continuity through the final instant before reporting ACTIVE (covers
        # any takeover or lease replacement during this recovery tick after
        # the initial checks).
        failed = self._verify_communication_recovery_ownership_history(
            authorization, verify_continuity=True)
        if failed is not None:
            return failed
        self._state["state"] = STATE_ACTIVE
        self._state["reason"] = "communication_recovered_verified_unchanged"
        self._state["active_profile"] = dict(active_profile)
        self._state["last_preflight_blockers"] = []
        self._last_verified_actual = self._public_actual(snapshot)
        self._last_verified_at = _utc_iso(self.wall_clock)
        self._last_verified_operating_state = actual_op_state
        self._mark_supervision_success()
        self._persist()
        self._emit("autonomous_communication_recovered", "info", {
            "state": STATE_ACTIVE, "writes_sent": 0,
            "ownership_reverified": True,
            "physical_transmission": False,
        })
        return self.status()

    def recover_on_start(self) -> dict[str, Any]:
        """Explicit startup recovery check; no blind write/replay."""
        with self._lock:
            if not self.execution_config.enabled:
                return self.status()
            if self._persist_failed:
                return self.status()
            if self._is_supervised_session():
                # Supervised commissioning never automatically recovers or
                # reactivates after restart; operator must inspect and
                # explicitly Stop & Restore or issue a fresh authorization.
                return self.status()
            if self._unresolved_write:
                self._state["state"] = STATE_RECOVERY_REQUIRED
                self._state["reason"] = "unresolved_write_recovery_required"
                self._persist()
                return self.status()
            if self._state.get("state") == STATE_RECOVERING:
                authorization, blocked = self._validate_ready()
                if authorization is not None:
                    return self._supervise_recovery(authorization)
            return self.status()

    def _preserve_corrupt_state_evidence(self) -> str:
        """Copy corrupt execution.json bytes to a new owner-only evidence file."""
        if not self.state_path.is_file():
            raise OSError("corrupt execution state file is no longer present")
        raw = self.state_path.read_bytes()
        stamp = _utc_iso(self.wall_clock).replace("+00:00", "Z")
        safe_stamp = "".join(ch if ch.isalnum() else "" for ch in stamp)
        evidence = self.state_path.with_name(
            f"{self.state_path.name}.corrupt-{safe_stamp}-{os.getpid()}")
        descriptor = os.open(
            evidence, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(descriptor, raw)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _fsync_directory(evidence.parent)
        return evidence.name

    def _recover_corrupt_state(self, payload: Mapping[str, Any]
                               ) -> dict[str, Any]:
        """Explicit operator-gated recovery from corrupt execution state.

        The corrupt file is preserved as new owner-only evidence before the
        clean fail-closed state is written.  If a valid original restoration
        snapshot exists it becomes an explicit restoration obligation requiring
        read-only reconciliation/fresh-preflight restoration; otherwise the
        controller remains paused/monitoring with no active physical writes.
        """
        info = dict(self._state_corruption or {})
        if payload.get("corruption_recovery") is not True:
            return self._blocked_result(
                "corruption_recovery_acknowledgement_required",
                "Corrupt execution state requires explicit "
                "{'corruption_recovery': true, 'confirm': true}; corrupt "
                "evidence is preserved and no physical operation is permitted",
                ["corruption_recovery_acknowledgement_required"],
                state_corruption=info,
                evidence_preserved=True)
        if payload.get("confirm") is not True:
            return self._blocked_result(
                "corruption_recovery_confirmation_required",
                "Corrupt execution state recovery requires explicit confirm=true",
                ["corruption_recovery_confirmation_required"],
                state_corruption=info,
                evidence_preserved=True)
        try:
            evidence_name = self._preserve_corrupt_state_evidence()
        except OSError as exc:
            return self._blocked_result(
                "corruption_evidence_preservation_failed",
                f"Could not preserve corrupt execution state evidence: {exc}; "
                "state remains fail-closed",
                ["corruption_evidence_preservation_failed"],
                state_corruption=info)
        previous_state = self._state
        previous_corrupt = self._state_corrupt
        previous_corruption = self._state_corruption
        previous_unresolved = self._unresolved_write
        previous_inflight = self._inflight_write
        new_state = self._default_state()
        new_state["execution_mode"] = self.execution_config.mode
        new_state["ownership_held"] = False
        new_state["gateway_ownership"] = None
        new_state["state_corruption_recovery"] = {
            "recovered_at": _utc_iso(self.wall_clock),
            "evidence_file_name": evidence_name,
            "prior_category": info.get("category"),
            "prior_reason": info.get("reason"),
        }
        original_present = bool(self._original is not None and
                                not self._original_error)
        if original_present:
            digest = self._original.get("capture_sha256")
            new_state.update({
                "state": STATE_RECOVERY_REQUIRED,
                "reason": "corruption_recovery_requires_restoration_verification",
                "last_preflight_blockers": [
                    "recovery_required", "restoration_failed"],
                "restoration_required": True,
                "restoration_verified": False,
                "restoration_failed": True,
                "restoration_failure": {
                    "category":
                        "corruption_recovery_requires_restoration_verification",
                    "message": (
                        "Execution state was corrupt; the preserved original "
                        "snapshot is now an explicit restoration obligation "
                        "requiring read-only reconciliation or fresh-preflight "
                        "Stop & Restore"),
                    "recorded_at": _utc_iso(self.wall_clock),
                    "no_automatic_retry": True,
                    "corruption_evidence_file": evidence_name,
                },
                "original_snapshot_digest": digest,
            })
        else:
            new_state.update({
                "state": STATE_PAUSED,
                "reason": "corruption_recovered_no_original_snapshot",
                "last_preflight_blockers": [],
                "restoration_required": False,
                "restoration_verified": False,
                "restoration_failed": False,
            })
        self._state = new_state
        self._unresolved_write = None
        self._inflight_write = None
        self._write_count_boot = 0
        self._restart_write_count = 0
        self._last_verified_actual = None
        self._last_verified_at = None
        self._last_successful_supervision_at = None
        self._last_successful_supervision_mono = None
        self._last_execution_verified_at = None
        self._last_execution_verified_mono = None
        self._last_ownership_renewal_at = None
        self._last_ownership_renewal_mono = None
        self._last_communication_failure_at = None
        self._last_communication_failure_mono = None
        self._state_corrupt = False
        self._state_corruption = None
        if not self._persist():
            self._state = previous_state
            self._state_corrupt = previous_corrupt
            self._state_corruption = previous_corruption
            self._unresolved_write = previous_unresolved
            self._inflight_write = previous_inflight
            return self._blocked_result(
                "state_persistence_failed",
                "Corruption recovery state could not be durably persisted; "
                "corrupt evidence remains and state stays fail-closed",
                ["state_persistence_failed"],
                corruption_evidence_file=evidence_name)
        self._emit("execution_state_corruption_recovered", "warning", {
            "corruption_evidence_file": evidence_name,
            "prior_category": info.get("category"),
            "prior_reason": info.get("reason"),
            "restoration_obligation_created": original_present,
            "state": self._state.get("state"),
            "reason": self._state.get("reason"),
            "physical_transmission": False,
            "no_automatic_retry": True,
            "next_step": (
                "read_only_restoration_reconciliation_or_stop_restore"
                if original_present else "operator_review_before_new_start"),
        })
        return self._result(
            "success",
            message=(
                "Corrupt execution state preserved and recovered into an "
                "explicit read-only restoration obligation; no physical "
                "write was sent"
                if original_present else
                "Corrupt execution state preserved and recovered to paused "
                "monitoring with no original restoration snapshot; no "
                "physical write was sent"),
            corruption_evidence_file=evidence_name,
            restoration_required=original_present,
            restoration_failed=original_present,
            state_corruption_recovery=dict(
                new_state.get("state_corruption_recovery") or {}),
            physical_transmission=False,
            no_automatic_retry=True)

    def reconcile(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Read-only reconciliation of an uncertain write/restoration failure.

        Never writes to the inverter.  A restoration failure without an
        unresolved write is verified against the captured original snapshot;
        only an explicit confirmation that fresh read-only evidence matches
        the original clears the obligation.
        """
        with self._lock:
            payload = dict(payload or {})
            if self._state_corrupt:
                return self._recover_corrupt_state(payload)
            persistence_blocked = self._persistence_blocked_result()
            if persistence_blocked is not None:
                return persistence_blocked
            restoration_failed = bool(self._state.get("restoration_failed"))
            if not self._unresolved_write and not restoration_failed:
                if self._state.get("state") == STATE_RECOVERY_REQUIRED:
                    if payload.get("confirm") is not True:
                        return self._blocked_result(
                            "reconciliation_confirmation_required",
                            "Restart recovery state has no unresolved write or "
                            "restoration failure; confirm read-only "
                            "reconciliation to clear it without any write",
                            ["reconciliation_confirmation_required"],
                            state=self._state.get("state"),
                            reason=self._state.get("reason"),
                            restoration_required=bool(self._state.get(
                                "restoration_required")))
                    previous_state = self._state.get("state")
                    previous_reason = self._state.get("reason")
                    self._state["state"] = STATE_PAUSED
                    self._state["reason"] = \
                        "restart_recovery_reconciled_read_only"
                    self._state["last_preflight_blockers"] = []
                    if self._state.get("ownership_held"):
                        self._ownership_release(
                            "restart_recovery_reconciled", best_effort=True)
                    if not self._persist():
                        self._state["state"] = previous_state
                        self._state["reason"] = previous_reason
                        return self._blocked_result(
                            "state_persistence_failed",
                            "Restart recovery reconciliation could not be "
                            "durably persisted; no physical write permitted",
                            ["state_persistence_failed"])
                    self._emit(
                        "autonomous_restart_recovery_reconciled_read_only",
                        "info", {
                            "previous_state": previous_state,
                            "previous_reason": previous_reason,
                            "state": STATE_PAUSED,
                            "physical_transmission": False,
                            "no_automatic_retry": True,
                        })
                    return self._result(
                        "success",
                        message="Restart recovery reconciled read-only; EMS "
                                "paused and no automatic retry/write performed",
                        restoration_required=bool(self._state.get(
                            "restoration_required")),
                        no_automatic_retry=True,
                        physical_transmission=False)
                return self._result(
                    "success",
                    message="No unresolved physical write or restoration "
                            "failure to reconcile",
                    no_change=True)
            if self._unresolved_write:
                record = dict(self._unresolved_write)
                outcome = self._read_single(
                    int(record["register_address"]),
                    int(record["register_width"]))
                if not outcome.ok:
                    return self._blocked_result(
                        "reconciliation_read_failed",
                        "Fresh read-only reconciliation failed; unresolved "
                        "write remains",
                        ["reconciliation_read_failed"])
                words = list(outcome.raw_words or [])
                expected = list(record.get("expected_words") or [])
                matched = words == expected
                if payload.get("confirm") is not True:
                    return self._blocked_result(
                        "reconciliation_confirmation_required",
                        "Read-only reconciliation completed; confirm after "
                        "review to clear the unresolved write state",
                        ["reconciliation_confirmation_required"],
                        observed_words=words, expected_words=expected,
                        matched_expected=matched)
                previous_state = self._state.get("state")
                previous_reason = self._state.get("reason")
                previous_blockers = list(
                    self._state.get("last_preflight_blockers") or [])
                self._emit("autonomous_write_reconciled_read_only", "info", {
                    **record,
                    "observed_words": words,
                    "matched_expected": matched,
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                })
                self._unresolved_write = None
                self._state["unresolved_write"] = None
                if restoration_failed:
                    self._state["state"] = STATE_RECOVERY_REQUIRED
                    self._state["reason"] = (
                        "restoration_failure_requires_reconciliation")
                    self._state["last_preflight_blockers"] = [
                        "recovery_required", "restoration_failed"]
                else:
                    self._state["state"] = STATE_PAUSED
                    self._state["reason"] = \
                        "unresolved_write_reconciled_read_only"
                    self._state["last_preflight_blockers"] = []
                self._last_verified_actual = self._public_actual({
                    "mode": None, "gdes_w": None, "blo_w": None,
                    "bup_w": None, "timeout_s": None, "timeout_action": None,
                    "operating_state": None,
                    "observed_at": _utc_iso(self.wall_clock),
                    "mode_raw": None, "schedule_raw": None,
                    "timeout_raw": None,
                })
                if self._state.get("ownership_held"):
                    self._ownership_release("reconciled", best_effort=True)
                if not self._persist():
                    self._unresolved_write = record
                    self._state["unresolved_write"] = record
                    self._state["state"] = previous_state
                    self._state["reason"] = previous_reason
                    self._state["last_preflight_blockers"] = previous_blockers
                    return self._blocked_result(
                        "state_persistence_failed",
                        "Reconciliation state could not be durably persisted; "
                        "unresolved write remains and no physical write is permitted",
                        ["state_persistence_failed"])
                return self._result(
                    "success",
                    message=(
                        "Unresolved write reconciled read-only; restoration "
                        "failure reconciliation remains required"
                        if restoration_failed else
                        "Unresolved write reconciled read-only; EMS paused "
                        "and no automatic retry performed"),
                    observed_words=words, expected_words=expected,
                    matched_expected=matched, no_automatic_retry=True,
                    physical_transmission=False)
            # No unresolved write: read-only fresh verification against the
            # captured original restoration snapshot.
            if self._original is None or \
                    not self._state.get("restoration_required"):
                return self._blocked_result(
                    "restoration_snapshot_unavailable",
                    "No captured original restoration obligation is available "
                    "for read-only reconciliation",
                    ["restoration_snapshot_unavailable"])
            original = dict(self._original.get("original") or {})
            if not self._validate_original_snapshot_dict(original):
                return self._blocked_result(
                    "restoration_snapshot_invalid",
                    "Captured original restoration snapshot is invalid",
                    ["restoration_snapshot_invalid"])
            if self._state.get("ownership_held"):
                self._ownership_release(
                    "restoration_reconciliation_read_only",
                    best_effort=True)
            snapshot, read_blockers, comm_failure = self._read_fresh_snapshot(
                read_client=self._readiness_read_client())
            if comm_failure:
                self._mark_communication_failure()
            fields = ("mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                      "timeout_action")
            observed = {key: snapshot.get(key) for key in fields}
            expected_original = {key: original.get(key) for key in fields}
            read_error_prefixes = (
                "communication_unavailable", "evidence_read_failed",
                "stale_evidence", "invalid_evidence",
                "required_configuration_evidence_missing",
                "fault_coverage_mask_unavailable",
                "fault_evidence_unavailable",
                "evidence_generation_incoherent")
            read_failed = bool(
                comm_failure or
                snapshot.get("evidence_coherent") is False or
                any(observed[key] is None for key in fields) or
                any(str(blocker).startswith(read_error_prefixes)
                    for blocker in read_blockers))
            if read_failed:
                self._persist()
                return self._blocked_result(
                    "reconciliation_read_failed",
                    "Fresh read-only restoration verification failed; "
                    "restoration failure obligation remains",
                    ["reconciliation_read_failed"],
                    observed_fields=observed,
                    original_fields=expected_original,
                    read_blockers=list(read_blockers),
                    obligation_preserved=True)
            matched_original = all(
                observed[key] == expected_original[key] for key in fields)
            if payload.get("confirm") is not True:
                return self._blocked_result(
                    "reconciliation_confirmation_required",
                    "Read-only restoration verification completed; confirm "
                    "after review to clear the restoration failure state",
                    ["reconciliation_confirmation_required"],
                    observed_fields=observed,
                    original_fields=expected_original,
                    matched_original=matched_original,
                    restoration_failed=True,
                    obligation_preserved=True)
            if not matched_original:
                self._persist()
                return self._blocked_result(
                    "restoration_reconciliation_mismatch",
                    "Fresh read-only values do not match the captured original "
                    "snapshot; restoration failure obligation preserved and "
                    "no write was sent. Explicit fresh-preflight Stop & Restore "
                    "remains available.",
                    ["restoration_reconciliation_mismatch",
                     "restoration_failed"],
                    observed_fields=observed,
                    original_fields=expected_original,
                    matched_original=False,
                    restoration_failed=True,
                    obligation_preserved=True,
                    next_step="stop-restore")
            previous = {
                key: copy.copy(self._state.get(key)) for key in (
                    "state", "reason", "restoration_failed",
                    "restoration_failure", "restoration_required",
                    "restoration_verified", "last_restoration_verified_at",
                    "last_preflight_blockers", "active_profile")
            }
            previous_actual = self._last_verified_actual
            previous_verified_at = self._last_verified_at
            previous_verified_op = self._last_verified_operating_state
            now_iso = _utc_iso(self.wall_clock)
            self._state["restoration_failed"] = False
            self._state["restoration_failure"] = None
            self._state["active_profile"] = None
            self._state["restoration_required"] = False
            self._state["restoration_verified"] = True
            self._state["last_restoration_verified_at"] = now_iso
            self._state["state"] = STATE_MONITORING
            self._state["reason"] = \
                "restoration_failure_reconciled_read_only"
            self._state["last_preflight_blockers"] = []
            self._last_verified_actual = self._public_actual(snapshot)
            self._last_verified_at = now_iso
            self._last_verified_operating_state = snapshot.get(
                "operating_state")
            if isinstance(self._state.get("supervised_attempt"), Mapping):
                self._update_supervised_attempt(
                    state="restored",
                    restored_at=now_iso,
                    restoration_verified=True,
                    restoration_required=False,
                    restoration_failure_reconciled_read_only=True)
            if not self._persist():
                for key, value in previous.items():
                    self._state[key] = value
                self._last_verified_actual = previous_actual
                self._last_verified_at = previous_verified_at
                self._last_verified_operating_state = previous_verified_op
                return self._blocked_result(
                    "state_persistence_failed",
                    "Restoration reconciliation state could not be durably "
                    "persisted; restoration failure obligation remains",
                    ["state_persistence_failed"],
                    obligation_preserved=True)
            self._emit("autonomous_restoration_reconciled_read_only", "info", {
                "observed_fields": observed,
                "original_fields": expected_original,
                "matched_original": True,
                "restoration_verified": True,
                "restoration_required": False,
                "original_snapshot_digest": (
                    self._original or {}).get("capture_sha256"),
                "physical_transmission": False,
                "no_automatic_retry": True,
            })
            return self._result(
                "success",
                message="Restoration failure reconciled read-only: fresh "
                        "readback matches the captured original snapshot; "
                        "restoration obligation cleared and EMS monitoring",
                observed_fields=observed,
                original_fields=expected_original,
                matched_original=True,
                restoration_verified=True,
                no_automatic_retry=True,
                physical_transmission=False)

    def execute_action(self, action: str, payload: Mapping[str, Any] | None = None
                       ) -> dict[str, Any]:
        with self._lock:
            if self._persist_failed and not self._state_corrupt:
                return self._persistence_blocked_result() or self._blocked_result(
                    "state_persistence_failed",
                    "Safety-critical state persistence failed; no action allowed",
                    ["state_persistence_failed"])
        if action == "start":
            return self.start_ems(payload)
        if action == "preview-profile":
            return self.preview_profile_apply(payload)
        if action == "apply-profile":
            return self.apply_profile(payload)
        if action == "activate-reference":
            return self.activate_reference(payload)
        if action == "transfer-activate":
            return self.transfer_and_activate(payload)
        if action == "pause":
            return self.pause_ems()
        if action == "manual-control":
            return self.manual_control()
        if action == "apply-feed-in-limit":
            return self.apply_feed_in_limit(payload)
        if action == "restore-feed-in-limit":
            return self.restore_feed_in_limit(payload)
        if action == "apply-power-factor":
            return self.apply_power_factor(payload)
        if action == "restore-power-factor":
            return self.restore_power_factor(payload)
        if action == "apply-peak-shaving-thresholds":
            return self.apply_peak_shaving_thresholds(payload)
        if action == "restore-peak-shaving-thresholds":
            return self.restore_peak_shaving_thresholds(payload)
        if action == "set-operating-mode":
            return self.set_operating_mode(payload)
        if action == "restore-operating-mode":
            return self.restore_operating_mode(payload)
        if action == "release-manual-ownership":
            return self.release_manual_ownership()
        if action == "stop-restore":
            return self.stop_and_restore(payload)
        if action == "reconcile":
            return self.reconcile(payload)
        return self._blocked_result(
            "unknown_action", f"Unsupported EMS action: {action!r}",
            ["unknown_action"])

    def _readiness_local_ownership_blockers(
            self) -> tuple[list[str], dict[str, Any] | None]:
        blockers: list[str] = []
        status: dict[str, Any] | None = None
        method = getattr(self._ownership, "ownership_status", None)
        try:
            if callable(method):
                envelope = method()
                status = (envelope.get("ownership")
                          if isinstance(envelope, Mapping) and
                          isinstance(envelope.get("ownership"), Mapping)
                          else envelope)
            elif self._ownership is None and self.config.source == "snapshot":
                token_file = self.config.resolved_ownership_token_file
                if token_file:
                    client = SnapshotClient(
                        self.config.execution.ownership_address,
                        port=self.config.execution.ownership_port,
                        token_file=token_file, use_tls=False,
                        network_timeout_s=4.0)
                    try:
                        envelope = client.ownership()
                    finally:
                        client.close()
                    status = (envelope.get("ownership")
                              if isinstance(envelope, Mapping) and
                              isinstance(envelope.get("ownership"), Mapping)
                              else envelope)
        except Exception as exc:
            blockers.append("local_ownership_status_unavailable")
            return blockers, {
                "error_category": str(
                    getattr(exc, "category", None) or
                    "ownership_status_unavailable"),
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }
        if not isinstance(status, Mapping):
            return blockers, None
        lease = status.get("lease")
        lease_mode = (lease.get("mode")
                      if isinstance(lease, Mapping) else None)
        lease_owner = (lease.get("owner_id")
                       if isinstance(lease, Mapping) else None)
        own_controller_autonomous = bool(
            lease_mode == AUTONOMOUS_OWNERSHIP_MODE and
            self._state.get("ownership_held") and
            lease_owner == self._state.get("owner_id"))
        if status.get("local_acquisition_paused_for_manual") is True or \
                (lease_mode in ("manual_control", "diagnostics_reserved",
                                "autonomous_control") and
                 not own_controller_autonomous):
            blockers.append("ownership_conflict")
        return blockers, {
            "lease_mode": lease_mode,
            "local_acquisition_allowed": status.get(
                "local_acquisition_allowed"),
            "local_acquisition_paused_for_manual": status.get(
                "local_acquisition_paused_for_manual"),
            "control_reservation_active": status.get(
                "control_reservation_active"),
        }

    def _readiness_gateway_ownership_blockers(
            self) -> tuple[list[str], dict[str, Any] | None]:
        blockers: list[str] = []
        envelope: dict[str, Any] | None = None
        method = getattr(self._writer, "status", None)
        try:
            if callable(method):
                envelope = method()
            elif self._writer is None and self.config.source == "snapshot" and \
                    self.config.execution.enabled and \
                    self.config.resolved_write_token_file:
                token_file = self.config.resolved_write_token_file
                device_identity = controller_device_identity(
                    self.config.device_id)
                client = CommandOwnershipClient(
                    address=self.config.gateway.address,
                    port=self.config.gateway.port,
                    device_id=self.config.device_id,
                    firmware=device_identity["firmware"],
                    protocol_version=device_identity["protocol_version"],
                    gateway_channel=self.config.gateway.channel,
                    slave_id=self.config.gateway.slave_id,
                    token_file=token_file,
                    use_tls=self.config.gateway.use_tls,
                    ca_file=self.config.gateway.ca_file,
                    network_timeout_s=max(
                        4.0, float(self.config.gateway.network_timeout_s)))
                envelope = client.status()
        except Exception as exc:
            blockers.append("gateway_ownership_status_unavailable")
            return blockers, {
                "error_category": str(
                    getattr(exc, "category", None) or
                    "ownership_status_unavailable"),
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }
        if not isinstance(envelope, Mapping):
            return blockers, None
        ownership = envelope.get("ownership")
        if not isinstance(ownership, Mapping):
            return blockers, None
        active_leases = ownership.get("active_leases")
        active = list(active_leases) if isinstance(active_leases, list) else []
        controller_owner = self._state.get("owner_id")
        own_controller_lease = []
        conflicting_leases = []
        for lease in active:
            if isinstance(lease, Mapping) and \
                    self._state.get("ownership_held") and \
                    lease.get("owner_id") == controller_owner and \
                    lease.get("mode") == AUTONOMOUS_OWNERSHIP_MODE:
                own_controller_lease.append(lease)
            else:
                conflicting_leases.append(lease)
        if ownership.get("ownership_enforced") is True and conflicting_leases:
            blockers.append("gateway_command_ownership_conflict")
        return blockers, {
            "active_lease_count": len(active),
            "active_owner_ids": [
                lease.get("owner_id") for lease in active
                if isinstance(lease, Mapping)],
            "own_controller_lease_active": bool(own_controller_lease),
            "conflicting_lease_count": len(conflicting_leases),
            "ownership_enforced": ownership.get("ownership_enforced"),
            "statistics": ownership.get("statistics"),
        }

    def _evaluate_start_readiness(
            self, summary: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Evaluate all start preconditions without ownership/auth mutation."""
        summary = dict(summary or {})
        evaluated_at = _utc_iso(self.wall_clock)
        if not self.execution_config.enabled:
            return {
                "read_only": True,
                "evaluated": False,
                "ready": False,
                "blockers": ["execution_disabled"],
                "authorization_blockers": ["execution_disabled"],
                "state_blockers": [],
                "ownership_blockers": [],
                "preflight_blockers": [],
                "fault_coverage": None,
                "unsupported_fault_words_treated_as_zero": False,
                "authorization_consumed": False,
                "ownership_acquired": False,
                "evaluated_at": evaluated_at,
            }
        authorization_blockers: list[str] = []
        state_blockers: list[str] = []
        ownership_blockers: list[str] = []
        preflight_blockers: list[str] = []
        authorization: dict[str, Any] | None = None
        try:
            authorization = self._ensure_authorization()
        except AutonomousAuthorizationError as exc:
            authorization_blockers.append(exc.category)
            for blocker in (exc.blockers or []):
                if blocker not in authorization_blockers:
                    authorization_blockers.append(str(blocker))
        if summary and summary.get("valid") is False:
            category = summary.get("category")
            if isinstance(category, str) and category and \
                    category not in authorization_blockers:
                authorization_blockers.insert(0, category)
        if authorization is not None:
            supervised = (
                authorization.get("mode") == EXECUTION_MODE_SUPERVISED)
            if supervised and self._supervised_attempt_consumed(authorization):
                state_blockers.append("single_activation_attempt_consumed")
        if self._unresolved_write:
            state_blockers.append("recovery_required")
        if self._state.get("restoration_failed"):
            state_blockers.append("recovery_required")
            state_blockers.append("restoration_failed")
        if self._state_corrupt:
            state_blockers.append("execution_state_corrupt")
            state_blockers.append("recovery_required")
        if self._persist_failed:
            state_blockers.append("state_persistence_failed")
        if self._original_error:
            state_blockers.append(self._original_error)
        state = self._state.get("state")
        if state == STATE_ACTIVE:
            state_blockers.append("already_active")
        elif state == STATE_RECOVERY_REQUIRED:
            state_blockers.append("recovery_required")
        elif state in (STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING,
                       STATE_RECOVERING, STATE_COMMUNICATION_LOST):
            state_blockers.append("execution_state_invalid")
        local_blockers, local_ownership = \
            self._readiness_local_ownership_blockers()
        gateway_blockers, gateway_ownership = \
            self._readiness_gateway_ownership_blockers()
        ownership_blockers.extend(local_blockers)
        ownership_blockers.extend(gateway_blockers)
        fault_coverage = None
        evidence_observed_at = None
        charging_eligibility = None
        evidence_source = (
            "local_acquisition_snapshot"
            if self.config.source == "snapshot"
            else "gateway_fc03_read")
        try:
            desired = self._start_target_profile()
            snapshot, read_blockers, _comm_failure = \
                self._read_fresh_snapshot(
                    read_client=self._readiness_read_client())
            if authorization is not None:
                preflight_blockers = self._preflight(
                    snapshot, read_blockers, authorization, desired)
            else:
                preflight_blockers = list(read_blockers) + \
                    self._non_authorization_preflight_blockers(
                        snapshot, desired)
            if authorization is not None and not preflight_blockers:
                original_record = None
                if self._original is not None and \
                        self._state.get("restoration_required"):
                    original_record = self._original
                else:
                    try:
                        original_record = {
                            "original":
                                self._snapshot_original_from_read(snapshot)}
                    except ValueError:
                        original_record = None
                if original_record is not None:
                    blocker = self._prewrite_plan_blocker(
                        authorization, desired, snapshot, original_record)
                    if blocker is not None and \
                            blocker.get("error_category") in (
                                "write_budget_reserved_for_restoration",
                                "write_rate_window_exceeded"):
                        preflight_blockers = [
                            str(blocker.get("error_category") or
                                "preflight_blocked")]
            fault_coverage = snapshot.get("fault_coverage")
            evidence_observed_at = snapshot.get("observed_at")
            protection = snapshot.get("protection")
            if isinstance(protection, Mapping):
                charging_eligibility = protection.get("charging_eligibility")
        except DesiredConfigError as exc:
            preflight_blockers.append(
                str(exc).split(":", 1)[0].strip() or
                "desired_profile_invalid")
            evidence_observed_at = _utc_iso(self.wall_clock)
        except Exception as exc:
            preflight_blockers.append("readiness_evaluation_failed")
            evidence_observed_at = _utc_iso(self.wall_clock)
            fault_coverage = {
                "evaluation_error": f"{type(exc).__name__}: {exc}"[:300],
            }
        all_blockers: list[str] = []
        for group in (authorization_blockers, state_blockers,
                      ownership_blockers, preflight_blockers):
            for blocker in group:
                if blocker not in all_blockers:
                    all_blockers.append(blocker)
        fault_warnings: list[str] = []
        if isinstance(fault_coverage, Mapping):
            policy = fault_coverage.get("coverage_policy")
            if isinstance(policy, Mapping):
                fault_warnings.extend(
                    str(item) for item in (policy.get("blockers") or []))
        return {
            "read_only": True,
            "evaluated": True,
            "ready": bool(not all_blockers),
            "blockers": all_blockers,
            "authorization_blockers": list(dict.fromkeys(
                authorization_blockers)),
            "state_blockers": list(dict.fromkeys(state_blockers)),
            "ownership_blockers": list(dict.fromkeys(ownership_blockers)),
            "preflight_blockers": list(dict.fromkeys(preflight_blockers)),
            "fault_coverage": (dict(fault_coverage)
                               if isinstance(fault_coverage, Mapping)
                               else None),
            "firmware_unsupported_fault_words": (
                list(fault_coverage.get("unsupported_fault_words") or [])
                if isinstance(fault_coverage, Mapping) else []),
            "unsupported_fault_words_not_required": bool(
                isinstance(fault_coverage, Mapping) and
                fault_coverage.get(
                    "mask_unsupported_words_not_required")),
            "unsupported_fault_words_treated_as_zero": False,
            "warnings": list(dict.fromkeys(fault_warnings)),
            "local_ownership": local_ownership,
            "gateway_ownership": gateway_ownership,
            "charging_eligibility": (
                dict(charging_eligibility)
                if isinstance(charging_eligibility, Mapping) else None),
            "evidence_source": evidence_source,
            "evidence_observed_at": evidence_observed_at,
            "authorization_consumed": False,
            "ownership_acquired": False,
            "evaluated_at": evaluated_at,
        }

    def _actions_status(self, summary: Mapping[str, Any],
                        readiness: Mapping[str, Any] | None = None
                        ) -> dict[str, Any]:
        configured = bool(self.execution_config.enabled and summary.get("valid"))
        state = self._state.get("state")
        reason = None
        base_blockers: list[str] = []
        if not configured:
            reason = (summary.get("category") or "execution_disabled")
            base_blockers.extend(
                summary.get("blockers") or
                summary.get("commissioning_blockers") or [reason])
            if reason not in base_blockers:
                base_blockers.insert(0, reason)
        supervised = bool(summary.get("supervised_commissioning"))
        attempt_consumed = bool(
            summary.get("single_activation_attempt_consumed"))
        def action(available: bool, why: str | None = None,
                   blockers: list[str] | None = None) -> dict[str, Any]:
            payload = {
                "available": bool(available),
                "reason": None if available else why,
            }
            if blockers is not None:
                payload["blockers"] = list(dict.fromkeys(blockers))
            return payload
        persistence_blocked = bool(self._persist_failed or self._state_corrupt)
        restoration_failed = bool(self._state.get("restoration_failed"))
        restoration_obligation_active = bool(
            self._state.get("restoration_required") or
            self._state.get("feed_in_limit_restoration_required") or
            self._state.get("power_factor_restoration_required") or
            self._state.get("peak_shaving_restoration_required") or
            self._state.get("operating_mode_restoration_required"))
        release_ownership_blockers = list(
            (readiness or {}).get("ownership_blockers") or [])
        release_manual_reason = None
        if not configured:
            release_manual_reason = reason or "execution_disabled"
        elif persistence_blocked:
            release_manual_reason = reason or "state_persistence_failed"
        elif self._unresolved_write:
            release_manual_reason = "recovery_required"
        elif restoration_failed:
            release_manual_reason = "restoration_failed"
        elif restoration_obligation_active:
            release_manual_reason = "restoration_obligation_active"
        elif state != STATE_MANUAL_OWNERSHIP:
            release_manual_reason = "not_in_manual_ownership"
        elif self._state.get("ownership_held") or \
                self._state.get("gateway_ownership"):
            release_manual_reason = "ownership_active"
        elif release_ownership_blockers:
            release_manual_reason = (
                "ownership_conflict"
                if any(item in (
                    "ownership_conflict",
                    "gateway_command_ownership_conflict")
                    for item in release_ownership_blockers)
                else release_ownership_blockers[0])
        start_blocked_states = (
            STATE_ACTIVE, STATE_RECOVERY_REQUIRED, STATE_STARTING,
            STATE_ACTIVATING, STATE_RESTORING, STATE_RECOVERING,
            STATE_COMMUNICATION_LOST)
        if configured and supervised and attempt_consumed and \
                state not in (STATE_ACTIVE, STATE_RECOVERY_REQUIRED):
            reason = "single_activation_attempt_consumed"
            base_blockers.append("single_activation_attempt_consumed")
        elif configured and state in start_blocked_states:
            reason = "already_active_or_recovery_required"
            base_blockers.append(
                "already_active" if state == STATE_ACTIVE
                else "recovery_required")
        if restoration_failed:
            base_blockers.append("restoration_failed")
            reason = reason or "recovery_required"
        if self._state_corrupt:
            base_blockers.append("execution_state_corrupt")
            reason = reason or "execution_state_corrupt"
        if self._persist_failed:
            base_blockers.append("state_persistence_failed")
            reason = reason or "state_persistence_failed"
        readiness_blockers = list(
            (readiness or {}).get("blockers") or [])
        start_blockers: list[str] = []
        for blocker in base_blockers + readiness_blockers:
            if blocker not in start_blockers:
                start_blockers.append(blocker)
        readiness_ready = bool(
            readiness and readiness.get("evaluated") and
            readiness.get("ready"))
        start_available = (
            configured and state not in start_blocked_states and
            not restoration_failed and not persistence_blocked and
            not (supervised and attempt_consumed) and
            readiness_ready)
        start_reason = reason or (
            "preflight_blocked" if readiness_blockers
            else "already_active_or_recovery_required")
        stop_restore_states = (
            STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
            STATE_COMMUNICATION_LOST, STATE_FAULT)
        if restoration_failed and not self._unresolved_write:
            stop_restore_states = stop_restore_states + (
                STATE_RECOVERY_REQUIRED,)
        try:
            pending_target = self._current_desired()
            pending_reference = self._active_profile() != pending_target
        except Exception:
            pending_reference = False
        if supervised:
            activate_reference_reason = (
                "supervised_commissioning_only_supports_start")
        elif not configured:
            activate_reference_reason = reason or "execution_disabled"
        elif persistence_blocked:
            activate_reference_reason = reason or "state_persistence_failed"
        elif state != STATE_ACTIVE:
            activate_reference_reason = (
                "not_active: use Start EMS or return to autonomous regulation")
        elif not pending_reference:
            activate_reference_reason = "no_pending_reference_change"
        elif restoration_failed:
            activate_reference_reason = "restoration_failed"
        elif self._normal_write_budget_blocker(1, pending_target) is not None:
            activate_reference_reason = str(
                self._normal_write_budget_blocker(
                    1, pending_target).get("error_category"))
        else:
            activate_reference_reason = None
        manual_control_states = (
            STATE_ACTIVE, STATE_PAUSED, STATE_RECOVERING,
            STATE_COMMUNICATION_LOST, STATE_MONITORING)
        if state == STATE_MONITORING:
            if readiness is not None:
                monitoring_ownership_blockers = list(
                    readiness.get("ownership_blockers") or [])
            else:
                monitoring_ownership_blockers = \
                    self._manual_handover_ownership_blockers()
        else:
            monitoring_ownership_blockers = []
        manual_control_available = (
            configured and state in manual_control_states and
            not restoration_failed and not persistence_blocked and
            not self._unresolved_write and
            not (state == STATE_MONITORING and
                 bool(monitoring_ownership_blockers)))
        manual_control_reason = reason or "not_active"
        manual_control_blockers: list[str] | None = None
        if not manual_control_available and state == STATE_MONITORING:
            if self._unresolved_write:
                manual_control_reason = "recovery_required"
                manual_control_blockers = ["recovery_required"]
            elif restoration_failed:
                manual_control_reason = "recovery_required"
                manual_control_blockers = [
                    "recovery_required", "restoration_failed"]
            elif persistence_blocked or not configured:
                pass
            elif monitoring_ownership_blockers:
                conflict = any(
                    blocker in (
                        "ownership_conflict",
                        "gateway_command_ownership_conflict")
                    for blocker in monitoring_ownership_blockers)
                manual_control_reason = (
                    "ownership_conflict" if conflict
                    else monitoring_ownership_blockers[0])
                manual_control_blockers = list(
                    monitoring_ownership_blockers)
        summary_scopes = summary.get("scopes")
        if not isinstance(summary_scopes, (list, tuple, set)):
            summary_scopes = []
        feed_scope_present = "feed_in_limit" in summary_scopes
        feed_restore_required = bool(
            self._state.get("feed_in_limit_restoration_required"))
        feed_apply_reason: str | None = None
        feed_apply_blockers: list[str] = []
        if not configured:
            feed_apply_reason = reason or "execution_disabled"
            feed_apply_blockers = list(
                base_blockers or [feed_apply_reason])
        elif supervised:
            feed_apply_reason = "supervised_commissioning_only_supports_start"
            feed_apply_blockers = [feed_apply_reason]
        elif persistence_blocked:
            feed_apply_reason = reason or "state_persistence_failed"
            feed_apply_blockers = [feed_apply_reason]
        elif self._unresolved_write:
            feed_apply_reason = "recovery_required"
            feed_apply_blockers = ["recovery_required"]
        elif restoration_failed:
            feed_apply_reason = "recovery_required"
            feed_apply_blockers = ["recovery_required", "restoration_failed"]
        elif state != STATE_ACTIVE:
            feed_apply_reason = reason or "not_active"
            feed_apply_blockers = [feed_apply_reason]
        elif not feed_scope_present:
            feed_apply_reason = "feed_in_limit_scope_missing"
            feed_apply_blockers = [feed_apply_reason]
        elif feed_restore_required:
            feed_apply_reason = "feed_in_limit_restoration_required"
            feed_apply_blockers = [feed_apply_reason]
        else:
            try:
                feed_active_target = self._required_active_profile()
            except Exception:
                feed_active_target = None
            if feed_active_target is not None:
                budget_blocker = self._normal_write_budget_blocker(
                    1, feed_active_target)
                if budget_blocker is not None:
                    feed_apply_reason = str(
                        budget_blocker.get("error_category") or
                        "preflight_blocked")
                    feed_apply_blockers = [feed_apply_reason]
        feed_apply_available = feed_apply_reason is None
        feed_apply_warnings: list[str] = []
        if feed_apply_available:
            feed_mode = self._execution_applicability_mode()
            feed_applicability, feed_qualification = \
                self._function_mode_applicability("feed_in_limit", feed_mode)
            if feed_applicability != MODE_APPLICABLE:
                feed_apply_available = False
                feed_apply_reason = "operating_mode_applicability_not_verified"
                feed_apply_blockers = [feed_apply_reason]
            elif feed_qualification and feed_qualification.get("experimental"):
                feed_apply_warnings.append(
                    "feed_in_limit_passive_electrical_effectiveness_unverified")
        remote_power_scope_present = "remote_power_block" in summary_scopes
        power_factor_restore_required = bool(
            self._state.get("power_factor_restoration_required"))
        power_factor_apply_reason: str | None = None
        power_factor_apply_blockers: list[str] = []
        if not configured:
            power_factor_apply_reason = reason or "execution_disabled"
            power_factor_apply_blockers = list(
                base_blockers or [power_factor_apply_reason])
        elif supervised:
            power_factor_apply_reason = \
                "supervised_commissioning_only_supports_start"
            power_factor_apply_blockers = [power_factor_apply_reason]
        elif persistence_blocked:
            power_factor_apply_reason = reason or "state_persistence_failed"
            power_factor_apply_blockers = [power_factor_apply_reason]
        elif self._unresolved_write:
            power_factor_apply_reason = "recovery_required"
            power_factor_apply_blockers = ["recovery_required"]
        elif restoration_failed:
            power_factor_apply_reason = "recovery_required"
            power_factor_apply_blockers = [
                "recovery_required", "restoration_failed"]
        elif state != STATE_ACTIVE:
            power_factor_apply_reason = reason or "not_active"
            power_factor_apply_blockers = [power_factor_apply_reason]
        elif not remote_power_scope_present:
            power_factor_apply_reason = "power_factor_scope_missing"
            power_factor_apply_blockers = [power_factor_apply_reason]
        elif power_factor_restore_required:
            power_factor_apply_reason = "power_factor_restoration_required"
            power_factor_apply_blockers = [power_factor_apply_reason]
        else:
            try:
                pf_active_target = self._required_active_profile()
            except Exception:
                pf_active_target = None
            if pf_active_target is not None:
                budget_blocker = self._normal_write_budget_blocker(
                    1, pf_active_target)
                if budget_blocker is not None:
                    power_factor_apply_reason = str(
                        budget_blocker.get("error_category") or
                        "preflight_blocked")
                    power_factor_apply_blockers = [power_factor_apply_reason]
        power_factor_apply_available = power_factor_apply_reason is None
        if power_factor_apply_available:
            pf_mode = self._execution_applicability_mode()
            pf_applicability, _pf_qualification = \
                self._function_mode_applicability("power_factor_target", pf_mode)
            if pf_applicability != MODE_APPLICABLE:
                power_factor_apply_available = False
                power_factor_apply_reason = (
                    "operating_mode_applicability_not_verified")
                power_factor_apply_blockers = [power_factor_apply_reason]
        feed_restore_states = (
            STATE_ACTIVE, STATE_PAUSED, STATE_MANUAL_OWNERSHIP,
            STATE_COMMUNICATION_LOST, STATE_FAULT)
        feed_restore_reason: str | None = None
        feed_restore_blockers: list[str] = []
        if not configured:
            feed_restore_reason = reason or "execution_disabled"
            feed_restore_blockers = list(
                base_blockers or [feed_restore_reason])
        elif persistence_blocked:
            feed_restore_reason = reason or "state_persistence_failed"
            feed_restore_blockers = [feed_restore_reason]
        elif self._unresolved_write:
            feed_restore_reason = "recovery_required"
            feed_restore_blockers = ["recovery_required"]
        elif not feed_restore_required:
            feed_restore_reason = "feed_in_limit_restoration_not_required"
            feed_restore_blockers = [feed_restore_reason]
        elif not feed_scope_present:
            feed_restore_reason = "feed_in_limit_scope_missing"
            feed_restore_blockers = [feed_restore_reason]
        else:
            feed_record, feed_target_words = \
                self._feed_in_limit_restoration_record()
            if feed_record is None or feed_target_words is None:
                feed_restore_reason = \
                    "feed_in_limit_restoration_snapshot_invalid"
                feed_restore_blockers = [feed_restore_reason]
            elif state not in feed_restore_states:
                feed_restore_reason = "restoration_state_invalid"
                feed_restore_blockers = [feed_restore_reason]
        feed_restore_available = feed_restore_reason is None
        power_factor_restore_reason: str | None = None
        power_factor_restore_blockers: list[str] = []
        if not configured:
            power_factor_restore_reason = reason or "execution_disabled"
            power_factor_restore_blockers = list(
                base_blockers or [power_factor_restore_reason])
        elif persistence_blocked:
            power_factor_restore_reason = reason or "state_persistence_failed"
            power_factor_restore_blockers = [power_factor_restore_reason]
        elif self._unresolved_write:
            power_factor_restore_reason = "recovery_required"
            power_factor_restore_blockers = ["recovery_required"]
        elif not power_factor_restore_required:
            power_factor_restore_reason = \
                "power_factor_restoration_not_required"
            power_factor_restore_blockers = [power_factor_restore_reason]
        elif not remote_power_scope_present:
            power_factor_restore_reason = "power_factor_scope_missing"
            power_factor_restore_blockers = [power_factor_restore_reason]
        else:
            pf_record, pf_target_words = \
                self._power_factor_restoration_record()
            if pf_record is None or pf_target_words is None:
                power_factor_restore_reason = \
                    "power_factor_restoration_snapshot_invalid"
                power_factor_restore_blockers = [power_factor_restore_reason]
            elif state not in feed_restore_states:
                power_factor_restore_reason = "restoration_state_invalid"
                power_factor_restore_blockers = [power_factor_restore_reason]
        power_factor_restore_available = power_factor_restore_reason is None
        peak_shaving_scope_present = \
            "peak_shaving_thresholds" in summary_scopes
        peak_shaving_restore_required = bool(
            self._state.get("peak_shaving_restoration_required"))
        peak_shaving_apply_reason: str | None = None
        peak_shaving_apply_blockers: list[str] = []
        if not configured:
            peak_shaving_apply_reason = reason or "execution_disabled"
            peak_shaving_apply_blockers = list(
                base_blockers or [peak_shaving_apply_reason])
        elif supervised:
            peak_shaving_apply_reason = \
                "supervised_commissioning_only_supports_start"
            peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        elif persistence_blocked:
            peak_shaving_apply_reason = reason or "state_persistence_failed"
            peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        elif self._unresolved_write:
            peak_shaving_apply_reason = "recovery_required"
            peak_shaving_apply_blockers = ["recovery_required"]
        elif restoration_failed:
            peak_shaving_apply_reason = "recovery_required"
            peak_shaving_apply_blockers = [
                "recovery_required", "restoration_failed"]
        elif state != STATE_ACTIVE:
            peak_shaving_apply_reason = reason or "not_active"
            peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        elif not peak_shaving_scope_present:
            peak_shaving_apply_reason = \
                "peak_shaving_thresholds_scope_missing"
            peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        elif peak_shaving_restore_required:
            peak_shaving_apply_reason = \
                "peak_shaving_thresholds_restoration_required"
            peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        else:
            try:
                peak_active_target = self._required_active_profile()
            except Exception:
                peak_active_target = None
            if peak_active_target is not None:
                budget_blocker = self._normal_write_budget_blocker(
                    1, peak_active_target)
                if budget_blocker is not None:
                    peak_shaving_apply_reason = str(
                        budget_blocker.get("error_category") or
                        "preflight_blocked")
                    peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        peak_shaving_apply_available = peak_shaving_apply_reason is None
        if peak_shaving_apply_available:
            peak_mode = self._execution_applicability_mode()
            peak_applicability, _peak_qualification = \
                self._function_mode_applicability(
                    "peak_shaving_thresholds", peak_mode)
            if peak_applicability != MODE_APPLICABLE:
                peak_shaving_apply_available = False
                peak_shaving_apply_reason = (
                    "peak_shaving_thresholds_require_self_use_mode_order")
                peak_shaving_apply_blockers = [peak_shaving_apply_reason]
        peak_shaving_restore_reason: str | None = None
        peak_shaving_restore_blockers: list[str] = []
        if not configured:
            peak_shaving_restore_reason = reason or "execution_disabled"
            peak_shaving_restore_blockers = list(
                base_blockers or [peak_shaving_restore_reason])
        elif persistence_blocked:
            peak_shaving_restore_reason = reason or "state_persistence_failed"
            peak_shaving_restore_blockers = [peak_shaving_restore_reason]
        elif self._unresolved_write:
            peak_shaving_restore_reason = "recovery_required"
            peak_shaving_restore_blockers = ["recovery_required"]
        elif not peak_shaving_restore_required:
            peak_shaving_restore_reason = \
                "peak_shaving_thresholds_restoration_not_required"
            peak_shaving_restore_blockers = [peak_shaving_restore_reason]
        elif not peak_shaving_scope_present:
            peak_shaving_restore_reason = \
                "peak_shaving_thresholds_scope_missing"
            peak_shaving_restore_blockers = [peak_shaving_restore_reason]
        else:
            peak_record, peak_target_words = \
                self._peak_shaving_restoration_record()
            if peak_record is None or peak_target_words is None:
                peak_shaving_restore_reason = \
                    "peak_shaving_thresholds_restoration_snapshot_invalid"
                peak_shaving_restore_blockers = [
                    peak_shaving_restore_reason]
            elif state not in feed_restore_states:
                peak_shaving_restore_reason = "restoration_state_invalid"
                peak_shaving_restore_blockers = [
                    peak_shaving_restore_reason]
        peak_shaving_restore_available = peak_shaving_restore_reason is None
        peak_shaving_apply_action = action(
            peak_shaving_apply_available, peak_shaving_apply_reason,
            peak_shaving_apply_blockers)
        try:
            peak_mode_profile = (
                self._stored_active_profile() or self._current_desired())
            peak_current_mode = peak_mode_profile.get("mode")
        except Exception:
            peak_current_mode = None
        peak_shaving_apply_action["warnings"] = (
            [] if peak_current_mode == 4
            else ["peak_shaving_mode_not_4_informational"])
        operating_mode_scope_present = "operating_mode" in summary_scopes
        operating_mode_restore_required = bool(
            self._state.get("operating_mode_restoration_required"))
        operating_mode_apply_reason: str | None = None
        operating_mode_apply_blockers: list[str] = []
        if not configured:
            operating_mode_apply_reason = reason or "execution_disabled"
            operating_mode_apply_blockers = list(
                base_blockers or [operating_mode_apply_reason])
        elif supervised:
            operating_mode_apply_reason = \
                "supervised_commissioning_only_supports_start"
            operating_mode_apply_blockers = [operating_mode_apply_reason]
        elif persistence_blocked:
            operating_mode_apply_reason = reason or "state_persistence_failed"
            operating_mode_apply_blockers = [operating_mode_apply_reason]
        elif self._unresolved_write:
            operating_mode_apply_reason = "recovery_required"
            operating_mode_apply_blockers = ["recovery_required"]
        elif restoration_failed:
            operating_mode_apply_reason = "recovery_required"
            operating_mode_apply_blockers = [
                "recovery_required", "restoration_failed"]
        elif state != STATE_ACTIVE:
            operating_mode_apply_reason = reason or "not_active"
            operating_mode_apply_blockers = [operating_mode_apply_reason]
        elif not operating_mode_scope_present:
            operating_mode_apply_reason = "operating_mode_scope_missing"
            operating_mode_apply_blockers = [operating_mode_apply_reason]
        elif operating_mode_restore_required:
            operating_mode_apply_reason = \
                "operating_mode_restoration_required"
            operating_mode_apply_blockers = [operating_mode_apply_reason]
        else:
            try:
                mode_active_target = self._required_active_profile()
            except Exception:
                mode_active_target = None
            if mode_active_target is not None:
                budget_blocker = self._normal_write_budget_blocker(
                    1, mode_active_target)
                if budget_blocker is not None:
                    operating_mode_apply_reason = str(
                        budget_blocker.get("error_category") or
                        "preflight_blocked")
                    operating_mode_apply_blockers = [
                        operating_mode_apply_reason]
        operating_mode_apply_available = operating_mode_apply_reason is None
        operating_mode_restore_reason: str | None = None
        operating_mode_restore_blockers: list[str] = []
        if not configured:
            operating_mode_restore_reason = reason or "execution_disabled"
            operating_mode_restore_blockers = list(
                base_blockers or [operating_mode_restore_reason])
        elif persistence_blocked:
            operating_mode_restore_reason = (
                reason or "state_persistence_failed")
            operating_mode_restore_blockers = [
                operating_mode_restore_reason]
        elif self._unresolved_write:
            operating_mode_restore_reason = "recovery_required"
            operating_mode_restore_blockers = ["recovery_required"]
        elif not operating_mode_restore_required:
            operating_mode_restore_reason = \
                "operating_mode_restoration_not_required"
            operating_mode_restore_blockers = [
                operating_mode_restore_reason]
        elif not operating_mode_scope_present:
            operating_mode_restore_reason = "operating_mode_scope_missing"
            operating_mode_restore_blockers = [
                operating_mode_restore_reason]
        else:
            mode_record, mode_target_words = \
                self._operating_mode_restoration_record()
            if mode_record is None or mode_target_words is None:
                operating_mode_restore_reason = \
                    "operating_mode_restoration_snapshot_invalid"
                operating_mode_restore_blockers = [
                    operating_mode_restore_reason]
            elif state not in feed_restore_states:
                operating_mode_restore_reason = "restoration_state_invalid"
                operating_mode_restore_blockers = [
                    operating_mode_restore_reason]
        operating_mode_restore_available = (
            operating_mode_restore_reason is None)
        feed_apply_action = action(
            feed_apply_available, feed_apply_reason, feed_apply_blockers)
        if feed_apply_warnings:
            feed_apply_action["warnings"] = list(feed_apply_warnings)
        return {
            "start": action(
                start_available, start_reason, start_blockers or None),
            "apply-profile": action(
                configured and state == STATE_ACTIVE and
                not restoration_failed and not persistence_blocked and
                not supervised,
                "supervised_commissioning_only_supports_start"
                if supervised else (reason or "not_active")),
            "preview-profile": action(
                configured and state == STATE_ACTIVE and
                not restoration_failed and not persistence_blocked and
                not supervised,
                "supervised_commissioning_only_supports_start"
                if supervised else (reason or "not_active")),
            "activate-reference": action(
                activate_reference_reason is None,
                activate_reference_reason),
            "transfer-activate": action(
                (not supervised) and configured and
                state not in start_blocked_states and
                not restoration_failed and not persistence_blocked,
                "supervised_commissioning_only_supports_start"
                if supervised else
                (reason or "already_active_or_recovery_required")),
            "pause": action(
                configured and state in (
                    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_RECOVERING)
                and state != STATE_RECOVERY_REQUIRED and
                not restoration_failed and not persistence_blocked,
                reason or "not_active"),
            "manual-control": action(
                manual_control_available, manual_control_reason,
                manual_control_blockers),
            "apply-feed-in-limit": feed_apply_action,
            "restore-feed-in-limit": action(
                feed_restore_available, feed_restore_reason,
                feed_restore_blockers),
            "apply-power-factor": action(
                power_factor_apply_available, power_factor_apply_reason,
                power_factor_apply_blockers),
            "restore-power-factor": action(
                power_factor_restore_available, power_factor_restore_reason,
                power_factor_restore_blockers),
            "apply-peak-shaving-thresholds": peak_shaving_apply_action,
            "restore-peak-shaving-thresholds": action(
                peak_shaving_restore_available, peak_shaving_restore_reason,
                peak_shaving_restore_blockers),
            "set-operating-mode": action(
                operating_mode_apply_available, operating_mode_apply_reason,
                operating_mode_apply_blockers),
            "restore-operating-mode": action(
                operating_mode_restore_available,
                operating_mode_restore_reason,
                operating_mode_restore_blockers),
            "release-manual-ownership": action(
                release_manual_reason is None,
                release_manual_reason,
                release_ownership_blockers or None),
            "stop-restore": action(
                configured and bool(self._original) and
                (self._state.get("restoration_required") or
                 self._state.get("feed_in_limit_restoration_required") or
                 self._state.get("power_factor_restoration_required") or
                 self._state.get("peak_shaving_restoration_required") or
                 self._state.get("operating_mode_restoration_required")) and
                not self._unresolved_write and
                not persistence_blocked and
                state in stop_restore_states,
                reason or "restoration_not_available"),
            "reconcile": action(
                bool(not persistence_blocked and (
                    self._unresolved_write or
                    state == STATE_RECOVERY_REQUIRED or
                    restoration_failed)),
                "no_unresolved_write"),
        }

    @staticmethod
    def _status_tone(state: str) -> str:
        if state in (STATE_ACTIVE, STATE_MONITORING):
            return "good"
        if state in (STATE_PAUSED, STATE_MANUAL_OWNERSHIP):
            return "warning"
        if state in (STATE_RECOVERING, STATE_COMMUNICATION_LOST,
                     STATE_FAULT, STATE_RECOVERY_REQUIRED):
            return "danger"
        return "warning"

    def _current_status_presentation(
            self, readiness: Mapping[str, Any], state: str
    ) -> dict[str, Any]:
        attempt = self._supervised_attempt() or {}
        reason = self._state.get("reason")
        historical_interrupted = bool(
            state == STATE_FAULT and
            reason in (
                "supervised_session_interrupted_no_automatic_reactivation",
                "start_preflight_blocked", "activation_failed") and
            not self._state.get("restoration_required") and
            not self._unresolved_write and
            not self._state.get("ownership_held") and
            attempt.get("consumed") is True and
            attempt.get("physical_transmission") is False)
        blockers = list(readiness.get("blockers") or [])
        if historical_interrupted:
            ready = bool(readiness.get("ready"))
            return {
                "state": STATE_MONITORING if ready else "blocked",
                "state_label": "Ready" if ready else "Blocked",
                "tone": "good" if ready else "danger",
                "historical_only": True,
                "historical_state": state,
                "historical_state_label": STATE_LABELS.get(state, state),
                "historical_reason": reason,
                "historical_attempt": {
                    "attempt_id": attempt.get("attempt_id"),
                    "state": attempt.get("state"),
                    "authorization_id": attempt.get("authorization_id"),
                    "consumed": bool(attempt.get("consumed")),
                    "physical_transmission": attempt.get(
                        "physical_transmission"),
                    "failed_at": attempt.get("failed_at"),
                    "error_category": attempt.get("error_category"),
                },
                "summary": (
                    "Previous supervised attempt failed before physical "
                    "transmission; no active restoration or unresolved write. "
                    "Current non-mutating preflight is ready."
                    if ready else
                    "Previous supervised attempt is historical; current "
                    "non-mutating preflight is blocked or not ready."
                ),
                "current_blockers": blockers,
            }
        return {
            "state": state,
            "state_label": STATE_LABELS.get(state, state),
            "tone": self._status_tone(state),
            "historical_only": False,
            "historical_state": state,
            "historical_state_label": STATE_LABELS.get(state, state),
            "historical_reason": reason,
            "summary": None,
            "current_blockers": blockers,
        }

    def status(self) -> dict[str, Any]:
        authorization = self._authorization_summary()
        readiness = self._evaluate_start_readiness(authorization)
        desired = dict(self._desired_provider())
        active_profile = self._stored_active_profile()
        pending_reference_fields = [
            key for key in (
                "mode", "gdes_w", "blo_w", "bup_w", "timeout_s",
                "timeout_action")
            if active_profile is not None and
            active_profile.get(key) != desired.get(key)
        ]
        original = self._original.get("original") if self._original else None
        state = self._state.get("state", STATE_MONITORING)
        supervised = self._is_supervised_session()
        mode_gates, mode_requirements = self._mode_requirements()
        current_status = self._current_status_presentation(readiness, state)
        current_state = current_status.get("state")
        current_monitor = dict(self._state.get("supervised_monitor") or {})
        historical_monitor_eligibility = dict(
            current_monitor.get("charging_eligibility") or {})
        current_eligibility = readiness.get("charging_eligibility")
        monitor_historical = bool(current_status.get("historical_only")) or \
            state not in (STATE_ACTIVE, STATE_STARTING, STATE_ACTIVATING,
                          STATE_RESTORING)
        supervision = self._supervision_status(authorization)
        optional_operation_readiness = self._optional_operation_readiness(
            authorization, supervision)
        active_regulation = bool(
            state == STATE_ACTIVE and not self._state_corrupt)
        regulation_confirmed = bool(
            optional_operation_readiness.get("regulation_confirmed"))
        restoration_failure = self._state.get("restoration_failure")
        restoration_required = bool(
            self._state.get("restoration_required"))
        restoration_reserve = (
            self._restoration_write_reserve()
            if restoration_required else 0)
        max_writes = int(self.execution_config.max_writes_per_boot)
        write_management = self._write_management_status()
        normal_write_headroom = int(
            write_management.get("normal_write_headroom", 0))
        return {
            "contract": "ems_controller_execution_v1",
            "enabled": bool(self.execution_config.enabled),
            "configured": bool(authorization.get("valid")),
            "authorization": authorization,
            "start_readiness": readiness,
            "current_blockers": list(readiness.get("blockers") or []),
            "current_status": current_status,
            "persisted_state": state,
            "persisted_state_label": STATE_LABELS.get(state, state),
            "persisted_reason": self._state.get("reason"),
            "execution_mode": self.execution_config.mode,
            "supervised_commissioning": supervised,
            "supervised_commissioning_requirements": list(
                SUPERVISED_COMMISSIONING_REQUIREMENTS_REMAINING),
            "supervised_commissioning_gates_required": list(
                SUPERVISED_COMMISSIONING_GATES),
            "permanent_unattended_requirements_remaining": list(
                PERMANENT_UNATTENDED_REQUIREMENTS_REMAINING),
            "permanent_unattended_gates_required": list(
                PERMANENT_UNATTENDED_COMMISSIONING_GATES),
            "supervised_attempt": self._supervised_attempt(),
            "single_activation_attempt_consumed": bool(
                authorization.get("single_activation_attempt_consumed")),
            "supervised_monitor": current_monitor,
            "supervised_monitor_scope": (
                "historical_previous_attempt" if monitor_historical
                else "current_attempt"),
            "state": state,
            "state_label": STATE_LABELS.get(state, state),
            "reason": self._state.get("reason"),
            "desired": dict(desired),
            "active_profile": (
                dict(active_profile) if active_profile is not None else None),
            "pending_reference_change": bool(pending_reference_fields),
            "pending_reference_change_fields": pending_reference_fields,
            "shadow_monitoring": current_state in (
                STATE_MONITORING, STATE_PAUSED, STATE_MANUAL_OWNERSHIP),
            # EMS-04: truthful active flag.  Transitional/restoring states are
            # never reported as active regulation.
            "active_regulation": active_regulation,
            "regulation_confirmed": regulation_confirmed,
            "supervision": supervision,
            "supervision_max_age_s": self._supervision_max_age_s(),
            "communication_recovery": {
                "retry_interval_s": self._recovery_retry_interval_s(),
                "grace_s": self._recovery_grace_s(),
                "limit": self._degradation_limit(),
                "consecutive_failures": self._comm_failures,
                "limit_reached": bool(
                    self._comm_failures >= self._degradation_limit()),
                "degraded_since": self._communication_degraded_since,
                "degraded_elapsed_s": round(
                    self._communication_degraded_elapsed_s(), 3),
            },
            "last_successful_supervision_at":
                self._last_successful_supervision_at,
            "last_execution_verified_at": self._last_execution_verified_at,
            "last_ownership_renewal_at": self._last_ownership_renewal_at,
            "last_communication_failure_at":
                self._last_communication_failure_at,
            "optional_operation_readiness": optional_operation_readiness,
            "paused": current_state == STATE_PAUSED,
            "manual_ownership": current_state == STATE_MANUAL_OWNERSHIP,
            "recovery_required": current_state in (
                STATE_RECOVERY_REQUIRED, STATE_FAULT,
                STATE_COMMUNICATION_LOST, STATE_RECOVERING),
            "persisted_recovery_required": state in (
                STATE_RECOVERY_REQUIRED, STATE_FAULT,
                STATE_COMMUNICATION_LOST, STATE_RECOVERING),
            "restoration_failed": bool(
                self._state.get("restoration_failed")),
            "restoration_failure": (
                dict(restoration_failure)
                if isinstance(restoration_failure, Mapping) else None),
            "inflight_write": (
                dict(self._inflight_write)
                if isinstance(self._inflight_write, Mapping) else None),
            "state_persistence": {
                "ok": not self._persist_failed,
                "failed": bool(self._persist_failed),
                "failure": (
                    dict(self._persistence_failure)
                    if isinstance(self._persistence_failure, Mapping)
                    else None),
            },
            "state_persistence_failed": bool(self._persist_failed),
            "execution_state_corrupt": bool(self._state_corrupt),
            "state_corruption": (
                dict(self._state_corruption)
                if isinstance(self._state_corruption, Mapping) else None),
            "ownership": {
                "held": bool(self._state.get("ownership_held")),
                "mode": AUTONOMOUS_OWNERSHIP_MODE,
                "owner_id": self._state.get("owner_id"),
                "acquired_at": self._state.get("ownership_acquired_at"),
                "released_at": self._state.get("ownership_released_at"),
                "gateway_lease": (
                    dict(self._state.get("gateway_ownership"))
                    if isinstance(self._state.get("gateway_ownership"), Mapping)
                    else None),
                "gateway_lease_released_at": self._state.get(
                    "gateway_ownership_released_at"),
                "last_error": self._state.get("ownership_last_error"),
            },
            "original_snapshot": {
                "present": self._original is not None,
                "digest": ((self._original or {}).get("capture_sha256")),
                "captured_at": ((self._original or {}).get("captured_at")),
                "source": ((self._original or {}).get("source")),
                "original": dict(original) if isinstance(original, dict) else None,
                "error": self._original_error,
            },
            "restoration_required": restoration_required,
            "restoration_preview": self._restoration_preview(),
            "restoration_verified": bool(
                self._state.get("restoration_verified")),
            "last_restoration_verified_at": self._state.get(
                "last_restoration_verified_at"),
            "feed_in_limit_restoration": (
                dict(self._state.get("feed_in_limit_restoration"))
                if isinstance(
                    self._state.get("feed_in_limit_restoration"), Mapping)
                else None),
            "feed_in_limit_restoration_required": bool(
                self._state.get("feed_in_limit_restoration_required")),
            "feed_in_limit_restoration_verified": bool(
                self._state.get("feed_in_limit_restoration_verified")),
            "power_factor_restoration": (
                dict(self._state.get("power_factor_restoration"))
                if isinstance(
                    self._state.get("power_factor_restoration"), Mapping)
                else None),
            "power_factor_restoration_required": bool(
                self._state.get("power_factor_restoration_required")),
            "power_factor_restoration_verified": bool(
                self._state.get("power_factor_restoration_verified")),
            "peak_shaving_restoration": (
                dict(self._state.get("peak_shaving_restoration"))
                if isinstance(
                    self._state.get("peak_shaving_restoration"), Mapping)
                else None),
            "peak_shaving_restoration_required": bool(
                self._state.get("peak_shaving_restoration_required")),
            "peak_shaving_restoration_verified": bool(
                self._state.get("peak_shaving_restoration_verified")),
            "operating_mode_restoration": (
                dict(self._state.get("operating_mode_restoration"))
                if isinstance(
                    self._state.get("operating_mode_restoration"), Mapping)
                else None),
            "operating_mode_restoration_required": bool(
                self._state.get("operating_mode_restoration_required")),
            "operating_mode_restoration_verified": bool(
                self._state.get("operating_mode_restoration_verified")),
            "unresolved_write": dict(self._unresolved_write)
            if self._unresolved_write else None,
            "last_verified_actual": self._last_verified_actual,
            "last_verified_at": self._last_verified_at,
            "last_preflight_blockers": list(
                self._state.get("last_preflight_blockers") or []),
            "restoration_write_reserve": restoration_reserve,
            "write_count_boot": self._write_count_boot,
            "max_writes_per_boot": max_writes,
            "normal_write_headroom": normal_write_headroom,
            "write_management": write_management,
            "write_cooldown_s": self.execution_config.write_cooldown_s,
            "restart_recovery_writes": self._restart_write_count,
            "restart_recovery_writes_note": (
                "Current code increments this counter only for actual physical "
                "recovery writes; historical persisted values may include "
                "pre-Phase-8.7 zero-write recovery increments and are not reset "
                "automatically"),
            "bms_alarm_bit28_policy": (
                "block_permanent_unattended_execution_until_resolved; "
                "supervised commissioning uses shared temperature/current/"
                "firmware eligibility"),
            "bms_charging_eligibility": dict(
                current_eligibility
                if isinstance(current_eligibility, Mapping)
                else historical_monitor_eligibility),
            "bms_charging_eligibility_scope": (
                "current_readiness"
                if isinstance(current_eligibility, Mapping)
                else "historical_previous_attempt"),
            "bms_charging_eligibility_evaluated_at": (
                readiness.get("evaluated_at")
                if isinstance(current_eligibility, Mapping) else
                current_monitor.get("last_checked_at")),
            "historical_supervised_monitor_eligibility": (
                historical_monitor_eligibility),
            "bms_low_temperature_flag_interpretation": (
                BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE),
            "bms_low_temperature_flag_safety": (
                "indication_only_not_confirmed_prohibition; supervised "
                "eligibility requires identified firmware, clear BMS "
                "protections, no unknown alarm bits, minimum cell/battery "
                "temperature above 0 C and fresh positive dynamic charge "
                "limit covering proposed current; permanent unattended "
                "blocker preserved"),
            "passive_watchdog_behavior": (
                "stored timeout/action 0/0 disabled; no automatic firmware "
                "fallback assumed on communication/controller loss"),
            "commissioning_requirements_remaining": list(mode_requirements),
            "commissioning_gates_required": list(mode_gates),
            "actions": self._actions_status(authorization, readiness),
            "physical_write_capability": bool(
                self.execution_config.configured),
        }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            # Ordinary service stop/restart never restores the inverter; it
            # releases ownership so local acquisition/manual coordination can
            # resume while the inverter retains its last verified settings.
            if self._state.get("ownership_held"):
                self._ownership_release("controller_service_stop",
                                        best_effort=True)
            self._persist()
            close = getattr(self._ownership, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            for client in (self._read_client, self._transaction_read_client,
                           self._readiness_read_client_instance):
                close = getattr(client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            self._closed = True
