"""Interactive control session, review and independently authorized physical execution.

Read-only acquisition remains FC03-only and independent. Physical inverter
writes require a separate explicit owner authorization, device/firmware/scope
binding, reviewed command plan, fresh preflight and gateway policy; this module
orchestrates that workflow, hash-chained audit evidence, immediate readback and
restoration/reconciliation. Session/review/state queries remain read-only.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Mapping, Sequence

from ari_sofar.control import progress

from ari_sofar.control.research_policy import (
    EXPERIMENTAL_POLICY_DEFINITIONS, EXPERIMENTAL_POLICY_ORDER,
    REMOTE_POWER_DISPLAY, REMOTE_POWER_EVIDENCE_KEYS,
    RESEARCH_ENERGY_MAX_GAP_S, RESEARCH_ENERGY_SAMPLE_LIMIT,
    RESEARCH_GRID_IMPORT_CRITERIA, RESEARCH_RESTORATION_TRACKED_KEYS,
    RESEARCH_SETTLING_WINDOW_S, _append_research_sample,
    _archive_breach_tracking, _default_research_envelope,
    _ensure_research_envelope, _experimental_policy_info,
    _finite_number_or_none, _integrate_research_samples,
    _new_research_energy_sample, _normalized_record_usable,
    _public_experimental_policies,
    _research_energy_values, _research_observation_active,
    _research_values_from_live, _session_experimental_policy,
)

from ari_sofar.control.parameter_specs import (
    AC_PROPOSAL_BY_KEY, AC_PROPOSAL_KEYS, AC_REGULATION_BY_KEY,
    AC_REGULATION_SETTINGS, CATEGORY_LABELS, LIVE_METRIC_NAMES,
    LIVE_NORMALIZED_NAMES, PARAMETER_BY_KEY, PARAMETERS,
)

from ari_sofar.device_ids import ARI_DEVICE_ID, LABOR_DEVICE_ID
from ari_sofar.devices import (
    CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL,
    CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE,
    CONTROL_RESTORATION_DESTINATIONS,
    DEFAULT_CONTROL_RESTORATION_DESTINATION,
)
from ari_sofar.command.physical import (
    ARI_FIRMWARE, ARI_PROTOCOL_VERSION,
    PhysicalCommissioningError, build_physical_restoration_plan,
    build_physical_snapshot_from_readback,
)
from ari_sofar.command.unbalanced_support import (
    COMMAND_ALLOWED_VALUES, COMMAND_EXECUTION_CLASSIFICATION,
    COMMAND_FUNCTION_CODE, COMMAND_REGISTER_ADDRESS, COMMAND_REGISTER_WIDTH,
    DEFAULT_EXPERIMENTAL_POLICY, EXPERIMENTAL_POLICY_VALUES,
    EXPERIMENTAL_POLICY_BATTERY_CHARGING_NO_ADDITIONAL_GRID,
    EXPERIMENTAL_POLICY_INVERTER_CHARACTERIZATION, LEGACY_EXPERIMENTAL_POLICY,
    normalize_experimental_policy,
    MAX_AUTHORIZATION_VALIDITY_S, MAX_SESSION_COMMANDS, MAX_SESSION_DURATION_S,
    DEFAULT_SESSION_COMMANDS, DEFAULT_SESSION_DURATION_S,
    DEFAULT_AUTHORIZATION_VALIDITY_S, RESTORATION_VALIDITY_ALLOWANCE_S,
    RESTORATION_MAX_COMMANDS, RESTORATION_MAX_SESSION_DURATION_S,
    RESTORATION_MAX_VALIDITY_S,
    OPERATING_MODE_ALLOWED_VALUES, OPERATING_MODE_BASE_ALLOWED_VALUES,
    OPERATING_MODE_REGISTER_ADDRESS,
    OPERATING_MODE_REGISTER_WIDTH, PASSIVE_SCHEDULE_FIELDS,
    PASSIVE_SCHEDULE_REGISTER_ADDRESS, PASSIVE_SCHEDULE_REGISTER_WIDTH,
    PASSIVE_EXTENDED_FIELDS, PASSIVE_EXTENDED_POLICY,
    PASSIVE_EXTENDED_REGISTER_ADDRESS, PASSIVE_EXTENDED_REGISTER_WIDTH,
    PASSIVE_EXTENDED_MAX_ABS_W,
    PHYSICAL_CHANNEL, PHYSICAL_DEVICE_ID, PHYSICAL_FIRMWARE,
    PHYSICAL_PROTOCOL_VERSION, PHYSICAL_SLAVE_ID,
    REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH, REMOTE_POWER_FIELDS,
    REMOTE_POWER_MAX_BOUNDS, SUPPORTED_COMMAND_POLICIES,
    REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH, REMOTE_ON_OFF_FIELD,
    REMOTE_ON_OFF_ALLOWED_VALUES,
    FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH, FEED_IN_LIMIT_FIELDS,
    FEED_IN_LIMIT_MAX_BOUNDS, FEED_IN_LIMIT_MAX_POWER_RAW,
    PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH, PEAK_SHAVING_FIELDS,
    PEAK_SHAVING_MAX_BOUNDS, PEAK_SHAVING_MIN_W, PEAK_SHAVING_MAX_W,
    PEAK_SHAVING_COMMAND_ID, PEAK_SHAVING_COMMAND_TYPE,
    PEAK_SHAVING_FIELD_SEMANTICS,
    PhysicalCommandClient, PhysicalCommandError,
    PhysicalCommandTransportError, authorization_path, authorization_path_for,
    build_physical_command_plan, build_remote_power_block_plan,
    build_feed_in_limit_plan, build_remote_on_off_plan,
    build_peak_shaving_thresholds_plan,
    decode_remote_power_block, decode_feed_in_limit_block,
    decode_peak_shaving_block,
    encode_remote_power_block, encode_feed_in_limit_block,
    encode_peak_shaving_block,
    evaluate_operating_mode_preflight,
    evaluate_passive_schedule_preflight,
    evaluate_remote_power_block_preflight, evaluate_feed_in_limit_preflight,
    evaluate_remote_on_off_preflight,
    evaluate_peak_shaving_thresholds_preflight,
    evaluate_unbalanced_support_preflight, exact_changes_summary,
    load_physical_command_authorization, remote_power_values_from_config,
    feed_in_limit_values_from_config, remote_on_off_value_from_config,
    peak_shaving_values_from_config, peak_shaving_values_in_manufacturer_range,
    validate_command_token_file, validate_remote_power_values,
    validate_feed_in_limit_values, validate_remote_on_off_value,
    validate_peak_shaving_values,
)
from ari_sofar.command.authorization_template import (
    authorization_template_candidates,
    authorization_template_directory,
    read_authorization_template,
)
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.capabilities import (
    COMMAND_DEFINITIONS, capability_for_scope, resolve_control_capabilities,
    resolve_firmware_profile)
from ari_sofar.control.gateway_capability import (
    gateway_status_command_capability, unwrap_gateway_probe_result)
from ari_sofar.control.commands import prepare_command_plan
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.firmware_semantics import (
    control_applicability_notes, feed_in_mode_interpretation,
    firmware_semantics_summary, interpret_register)
from ari_sofar.control.inventory import control_function_inventory
from ari_sofar.control.models import CommandType
from ari_sofar.control.mode_evidence import (
    apply_mode_evidence, verified_mode_record,
)
from ari_sofar.control.operating_modes import (
    OPERATING_MODE_BASE_VALUES, OPERATING_MODE_PEAK_SHAVING_VALUES,
    device_operating_mode_allowed_values,
    device_peak_shaving_mode4_supported,
)
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.storage_support import (
    control_audit_path as _control_audit_path,
)
from ari_sofar.control.registers import (mask_self_bits_set,
                        mask_supports_address, parse_mask_evidence)
from ari_sofar.control.shared_frame import adapter_for, shared, overlay, manual_guard
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.ems.reporting import frame_metrics
from ari_sofar.ems.simulator import (
    decode_passive_scheduling, decode_passive_setpoints,
    encode_passive_scheduling, encode_passive_setpoints,
)
from ari_sofar.observability import redact_text

_LOGGER = logging.getLogger("ari_sofar.control.interactive")
INTERACTIVE_CONTRACT = "interactive_physical_control_v1"
RECOVERY_CAPTURE_PERSISTENCE_ERROR = "recovery_capture_persistence_failed"


class RecoveryCapturePersistenceError(RuntimeError):
    """Durable recovery capture update/creation failed."""
AUTHORIZATION_REQUEST_CONTRACT = "interactive_authorization_v2"
AUTHORIZATION_REQUEST_FIELDS = (
    "operator", "experiment_id", "max_commands", "max_session_duration_s",
    "validity_s", "experimental_policy", "extended_passive_schedule",
    "feed_in_limit", "remote_on_off", "peak_shaving_thresholds",
    "peak_shaving_mode",
    "operator_on_site", "independent_shutdown_ready",
    "explicit_write_authorization",
)
# The V1.41/V1.43 0x118D/0x118F physical semantics remain unresolved. The
# authorization UI must not offer the ten-word scope until both this flag is
# explicitly cleared by verified evidence and the deployed gateway advertises
# an exact extended command rule.
EXTENDED_PASSIVE_SEMANTICS_RESOLVED = False
REMOTE_POWER_KEYS = tuple(REMOTE_POWER_FIELDS)
EXTENDED_SCHEDULE_KEYS = ("allowed_feed_in_w", "allowed_grid_import_w")
FEED_IN_LIMIT_KEYS = tuple(FEED_IN_LIMIT_FIELDS)
PEAK_SHAVING_KEYS = tuple(PEAK_SHAVING_FIELDS)


def _operating_mode_scope(authorization):
    if authorization is None:
        return None
    scope = authorization.scope_for(
        OPERATING_MODE_REGISTER_ADDRESS, OPERATING_MODE_REGISTER_WIDTH)
    if scope is None or scope.kind != "operating_mode":
        return None
    return scope


def _operating_mode_scope_has(authorization, required_values) -> bool:
    scope = _operating_mode_scope(authorization)
    if scope is None:
        return False
    return set(required_values).issubset(set(scope.allowed_values))


def _authorization_operating_mode_scope_ok(
        authorization, *, device_modes, original_mode=None,
        current_mode=None, proposed_mode=None) -> tuple[bool, str | None]:
    scope = _operating_mode_scope(authorization)
    if scope is None:
        return False, "Active authorization lacks an exact 0x1110 operating mode scope."
    scope_values = set(scope.allowed_values)
    allowed_device_modes = set(device_modes)
    required = set(OPERATING_MODE_BASE_VALUES)
    involved = {value for value in (original_mode, current_mode, proposed_mode)
                if isinstance(value, int) and not isinstance(value, bool)}
    if 4 in involved:
        required.add(4)
    if not required.issubset(scope_values):
        return False, ("Active authorization operating mode scope "
                       f"{sorted(scope_values)} does not include required values "
                       f"{sorted(required)}"
                       + ("; mode 4 requires explicit allowed_values [0,3,4]"
                          if 4 in required else ""))
    if not scope_values.issubset(allowed_device_modes):
        return False, ("Active authorization operating mode scope "
                       f"{sorted(scope_values)} exceeds this device's reviewed "
                       f"mode support {sorted(allowed_device_modes)}")
    return True, None


def _gateway_mode_values(capability: Mapping[str, Any] | None) -> set[int]:
    if not isinstance(capability, Mapping):
        return set()
    rule = capability.get("gateway_rule")
    if not isinstance(rule, Mapping):
        return set()
    values = rule.get("allowed_values")
    if not isinstance(values, (list, tuple)):
        return set()
    return {int(value) for value in values
            if isinstance(value, int) and not isinstance(value, bool)}


def _physical_gateway_device(device):
    """Device identity with gateway endpoint fields from the write target.

    For shared_snapshot devices the active interface carries the snapshot
    endpoint/token; gateway status probes and capability identity checks must
    instead use the configured remote_rtu interface while preserving device
    identity/firmware for rule matching.
    """
    target = _physical_gateway_target(device)
    if target is device:
        return device
    try:
        from dataclasses import replace as _dc_replace
        return _dc_replace(
            device, address=getattr(target, "address", ""),
            port=getattr(target, "port", device.port),
            gateway_channel=getattr(target, "gateway_channel", ""),
            token_file=getattr(target, "token_file", None),
            use_tls=getattr(target, "use_tls", device.use_tls),
            ca_file=getattr(target, "ca_file", None),
            network_timeout_s=getattr(
                target, "network_timeout_s", device.network_timeout_s),
            slave_id=getattr(target, "slave_id", device.slave_id))
    except Exception:
        from types import SimpleNamespace
        data = dict(vars(device)) if hasattr(device, "__dict__") else {}
        for key in ("address", "port", "gateway_channel", "token_file",
                    "use_tls", "ca_file", "network_timeout_s", "slave_id"):
            data[key] = getattr(target, key, data.get(key))
        return SimpleNamespace(**data)


def _device_protocol_version(device) -> str:
    explicit = str(getattr(device, "protocol_version", "") or "").strip()
    if explicit:
        return explicit
    return resolve_firmware_profile(device).protocol_version or ""


def _device_firmware(device) -> str:
    configured = str(getattr(device, "firmware", "") or "").strip()
    if configured:
        return configured
    return resolve_firmware_profile(device).firmware or ""


def _shared_snapshot_remote_interface(device):
    """Configured direct remote_rtu interface paired with shared_snapshot."""
    if str(getattr(device, "transport", "") or "") != "shared_snapshot":
        return None
    interfaces = getattr(device, "interfaces", ()) or ()
    candidates = []
    for item in interfaces:
        if getattr(item, "transport", None) != "remote_rtu" or \
                not bool(getattr(item, "enabled", True)):
            continue
        port = getattr(item, "port", None)
        if not str(getattr(item, "address", "") or "").strip() or \
                isinstance(port, bool) or not isinstance(port, int) or \
                not 1 <= port <= 65535 or \
                not str(getattr(item, "gateway_channel", "") or "").strip():
            continue
        candidates.append(item)
    return candidates[0] if len(candidates) == 1 else None


def _physical_gateway_target(device):
    """Gateway transport target for physical commands.

    With shared_snapshot active, writes still use the existing authenticated
    gateway command path via the configured remote_rtu interface; the local
    acquisition owner yields through the ownership lease instead of changing
    configuration or restarting services.
    """
    remote = _shared_snapshot_remote_interface(device)
    return remote if remote is not None else device


EXECUTION_CLASSIFICATION = "physical_inverter_preparation"
PHYSICAL_COMMAND_POLICIES = (
    {
        "command_type": "prepare_unbalanced_support_mode",
        "parameter": "unbalanced_support",
        "register_address": COMMAND_REGISTER_ADDRESS,
        "register_hex": "0x1038",
        "width": COMMAND_REGISTER_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": list(COMMAND_ALLOWED_VALUES),
        "command_category": "ac_power_regulation",
    },
    {
        "command_type": "prepare_operating_mode_transition",
        "parameter": "energy_storage_mode",
        "register_address": OPERATING_MODE_REGISTER_ADDRESS,
        "register_hex": "0x1110",
        "width": OPERATING_MODE_REGISTER_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": list(OPERATING_MODE_ALLOWED_VALUES),
        "command_category": "operating_mode_selection",
    },
    {
        "command_type": "prepare_combined_passive_target",
        "parameter": "passive_schedule",
        "register_address": PASSIVE_SCHEDULE_REGISTER_ADDRESS,
        "register_hex": "0x1187",
        "width": PASSIVE_SCHEDULE_REGISTER_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": [],
        "command_category": "passive_scheduling",
    },
    {
        "command_type": "prepare_remote_power_block",
        "parameter": "remote_power_block",
        "register_address": REMOTE_POWER_BLOCK_ADDRESS,
        "register_hex": "0x1105",
        "width": REMOTE_POWER_BLOCK_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": [],
        "fields": list(REMOTE_POWER_KEYS),
        "command_category": "ac_power_regulation",
    },
    {
        "command_type": "prepare_feed_in_limit_block",
        "parameter": "feed_in_limit_block",
        "register_address": FEED_IN_LIMIT_ADDRESS,
        "register_hex": "0x1023",
        "width": FEED_IN_LIMIT_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": [],
        "fields": list(FEED_IN_LIMIT_FIELDS),
        "command_category": "ac_power_regulation",
    },
    {
        "command_type": "prepare_remote_on_off_control",
        "parameter": REMOTE_ON_OFF_FIELD,
        "register_address": REMOTE_ON_OFF_ADDRESS,
        "register_hex": "0x1104",
        "width": REMOTE_ON_OFF_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": list(REMOTE_ON_OFF_ALLOWED_VALUES),
        "command_category": "ac_power_regulation",
    },
    {
        "command_type": PEAK_SHAVING_COMMAND_TYPE,
        "parameter": "peak_shaving_thresholds",
        "register_address": PEAK_SHAVING_ADDRESS,
        "register_hex": "0x1130",
        "width": PEAK_SHAVING_WIDTH,
        "function_code": COMMAND_FUNCTION_CODE,
        "allowed_values": [],
        "fields": list(PEAK_SHAVING_KEYS),
        "command_category": "ac_power_regulation",
    },
)
MAX_RECOVERY_WAIT_S = 120.0
RESTORATION_TIME_RESERVE_S = 60.0
RESTORATION_WARNING_S = 600.0
DEFAULT_RESTORE_RECOVERY_WAIT_S = 90.0
DEFAULT_APPLY_RECOVERY_WAIT_S = 20.0
DEFAULT_POST_WRITE_REFRESH_WAIT_S = 25.0
# After the acquisition gate has drained, shared-snapshot preflight is
# rebuilt before local/gateway command ownership handover and pre-write
# readback. The reserve only has to cover that short dispatch tail.
DISPATCH_FRESHNESS_RESERVE_S = 1.0
DISPATCH_PREFLIGHT_MAX_ATTEMPTS = 4
CONTROL_ACQUISITION_OPTIONAL = ("state", "dc_bus_voltage")
# Required measurements refreshed by an essential electrical/optional cycle.
# Diagnostic-derived evidence (faults, BMS, mode, passive config) is excluded.
ELECTRICAL_ONLY_FRESHNESS_MEASUREMENTS = frozenset({
    "pcc_active_power_total_w", "pcc_l1_active_power_w",
    "pcc_l2_active_power_w", "pcc_l3_active_power_w",
    "inverter_active_power_total_w", "l1_active_power_w",
    "l2_active_power_w", "l3_active_power_w",
    "battery_power_w", "battery_voltage_v", "battery_current_a",
    "battery_soc_pct", "battery_temperature_c", "pv_power_w",
    "dc_bus_voltage_v", "inverter_operating_state",
    "load_active_power_total_w",
})
CONTROL_ACQUISITION_DIAGNOSTICS = (
    "fault_status", "bms", "energy_storage_mode",
    "passive_configuration", "passive_scheduling", "battery_limits")
POST_WRITE_REFRESH_OPTIONAL = CONTROL_ACQUISITION_OPTIONAL
POST_WRITE_REFRESH_DIAGNOSTICS = CONTROL_ACQUISITION_DIAGNOSTICS
# Command-specific minimal preflight diagnostics. Each entry is restricted to
# already-reviewed plans/blocks; no register or write scope is expanded.
# Schedule preflight needs fresh electrical/fault/BMS protection evidence plus
# the Passive timeout/action and 0x1187/6 readback (passive_configuration).
# Mode preflight additionally needs fresh 0x1110 plus stored Passive schedule
# fields; passive_scheduling_block (0x1187/10) already carries Gdes/Blo/Bup and
# the preserved read-only 0x118D/0x118F fields, so duplicate blocks are omitted.
COMMAND_PREFLIGHT_ACQUISITION = {
    PASSIVE_SCHEDULE_REGISTER_ADDRESS: {
        "diagnostics_plans": ("fault_status", "bms", "passive_configuration",
                              "battery_limits", "battery_configured_limits"),
        "diagnostic_blocks": {},
    },
    OPERATING_MODE_REGISTER_ADDRESS: {
        "diagnostics_plans": (
            "fault_status", "bms", "energy_storage_mode",
            "passive_configuration", "passive_scheduling"),
        "diagnostic_blocks": {
            "passive_configuration": ("passive_timeout_group",),
            "passive_scheduling": ("passive_scheduling_block",),
        },
    },
    COMMAND_REGISTER_ADDRESS: {
        "diagnostics_plans": ("fault_status", "bms", "energy_storage_mode"),
        "diagnostic_blocks": {},
    },
    REMOTE_POWER_BLOCK_ADDRESS: {
        "diagnostics_plans": ("fault_status", "bms", "energy_storage_mode"),
        "diagnostic_blocks": {},
    },
    FEED_IN_LIMIT_ADDRESS: {
        "diagnostics_plans": ("fault_status", "bms", "energy_storage_mode"),
        "diagnostic_blocks": {},
    },
    REMOTE_ON_OFF_ADDRESS: {
        "diagnostics_plans": ("fault_status", "bms", "energy_storage_mode",
                              "remote_on_off"),
        "diagnostic_blocks": {},
    },
    PEAK_SHAVING_ADDRESS: {
        "diagnostics_plans": ("fault_status", "bms", "energy_storage_mode"),
        "diagnostic_blocks": {},
    },
}
REMOTE_POWER_BLOCK_COMMAND_TYPE = "prepare_remote_power_block"
REMOTE_POWER_BLOCK_CATEGORY = "ac_power_regulation"
REVIEWED_BUP_MAX_CHARGE_W = 400
# Reviewed manual Passive schedule envelope for ARI delta-capacitor/LOAD
# charging experiments. Gdes: + import / - export; Blo: + charge / - discharge;
# Bup: 0..400 W maximum charging (Blo <= Bup enforced everywhere).
REVIEWED_SCHEDULE_BOUNDS = {
    "gdes_w": (-500, 400),
    "blo_w": (-200, 400),
    "bup_w": (0, REVIEWED_BUP_MAX_CHARGE_W),
}


def gateway_status_supports_extended_schedule(
        status: Any, *, device=None) -> bool:
    """Return True only when a gateway status payload advertises the exact
    reviewed ten-word 0x1187/10 extended command rule for this device."""
    status, _metadata = unwrap_gateway_probe_result(status)
    if not isinstance(status, Mapping):
        return False
    command = status.get("command")
    if not isinstance(command, Mapping):
        command = status if "rules" in status else None
    if not isinstance(command, Mapping) or command.get("configured") is False:
        return False
    if device is not None:
        expected_identity = {
            "device_id": getattr(device, "id", None),
            "firmware": getattr(device, "firmware", None),
            "channel": getattr(_physical_gateway_target(device), "gateway_channel", None),
        }
        for key, expected in expected_identity.items():
            observed = command.get(key)
            if expected and observed is not None and observed != expected:
                return False
    rules = command.get("rules")
    if not isinstance(rules, (list, tuple)):
        return False
    for rule in rules:
        if not isinstance(rule, Mapping):
            continue
        if (rule.get("register_address") == PASSIVE_EXTENDED_REGISTER_ADDRESS and
                rule.get("width") == PASSIVE_EXTENDED_REGISTER_WIDTH and
                rule.get("function_code") == 16 and
                rule.get("kind") == "passive_schedule_extended"):
            return True
    return False


def _extended_schedule_bounds(limits: Mapping[str, int]) -> dict[str, tuple[int, int]]:
    bounds = _schedule_bounds(limits)
    max_abs = min(PASSIVE_EXTENDED_MAX_ABS_W,
                  max(int(limits.get("max_grid_import_w", 0)),
                      int(limits.get("max_grid_export_w", 0))))
    for field in EXTENDED_SCHEDULE_KEYS:
        bounds[field] = (-max_abs, max_abs)
    return bounds


def _schedule_bounds(limits: Mapping[str, int]) -> dict[str, tuple[int, int]]:
    """Clipped reviewed schedule bounds subject to configured EMS limits."""
    gdes_low, gdes_high = REVIEWED_SCHEDULE_BOUNDS["gdes_w"]
    blo_low, blo_high = REVIEWED_SCHEDULE_BOUNDS["blo_w"]
    bup_low, bup_high = REVIEWED_SCHEDULE_BOUNDS["bup_w"]
    return {
        "gdes_w": (
            max(-int(limits["max_grid_export_w"]), gdes_low),
            min(int(limits["max_grid_import_w"]), gdes_high)),
        "blo_w": (
            max(-int(limits["max_discharge_w"]), blo_low),
            min(int(limits["max_charge_w"]), blo_high)),
        "bup_w": (
            bup_low,
            min(int(limits["max_charge_w"]), bup_high)),
    }


REVIEWED_PASSIVE_CHARGING_WINDOWS = (
    {"id": "0_0_100", "label": "0/0/100 W",
     "gdes_w": 0, "blo_w": 0, "bup_w": 100},
    {"id": "0_0_200", "label": "0/0/200 W",
     "gdes_w": 0, "blo_w": 0, "bup_w": 200},
    {"id": "0_0_300", "label": "0/0/300 W",
     "gdes_w": 0, "blo_w": 0, "bup_w": 300},
    {"id": "0_0_400", "label": "0/0/400 W",
     "gdes_w": 0, "blo_w": 0, "bup_w": 400},
)
RETRYABLE_FRESHNESS_BLOCKER_CODES = frozenset({
    "required_measurement_not_control_fresh",
    "energy_management_mode_evidence_superseded",
    "passive_schedule_readback_stale",
    "persisted_passive_schedule_mismatch",
    "battery_limit_voltage_unavailable",
    "battery_current_limit_missing_or_stale",
})

def _dispatch_required_measurements(frame, *, is_schedule: bool,
                                    action: str, proposed_value) -> set[str]:
    from ..command.unbalanced_support import _required_control_measurements
    required = set(_required_control_measurements(
        frame, lambda *args, **kwargs: None))
    if is_schedule and action != "restore" and \
            isinstance(proposed_value, Mapping):
        if max(proposed_value.get("blo_w", 0),
               proposed_value.get("bup_w", 0)) > 0:
            required.update(("battery_charge_limit_a",
                             "battery_configured_charge_limit_a"))
        if proposed_value.get("blo_w", 0) < 0:
            required.update(("battery_discharge_limit_a",
                             "battery_configured_discharge_limit_a"))
    return required


def _retryable_evidence(blockers):
    missing = {item.get("measurement") for item in blockers
               if item.get("code") == "required_measurement_not_control_fresh"
               and item.get("classification") in (None, "unknown", "stale", "missing",
                                                   "display_usable", "research_usable")}
    derived = {"operating_state_not_grid_connected": "inverter_operating_state",
               "fault_evidence_missing": "fault_indicators",
               "bms_protection_evidence_missing": "bms_alarm_raw"}
    return bool(blockers) and all(
        item.get("code") in RETRYABLE_FRESHNESS_BLOCKER_CODES or
        derived.get(item.get("code"), "") in missing for item in blockers)


GATEWAY_REJECTION_CATEGORIES = frozenset({
    "gateway_capability_unavailable", "command_not_configured",
    "device_not_allowed", "firmware_not_allowed", "protocol_not_allowed",
    "channel_not_allowed", "slave_not_allowed", "register_not_allowed",
    "value_not_allowed", "function_not_allowed", "rate_limited",
    "request_id_conflict", "duplicate_in_flight", "replay_nonce_detected",
    "unauthorized", "authentication_error", "forbidden_client",
    "payload_too_large", "invalid_request", "invalid_json",
})
COMMUNICATION_FAILURE_CATEGORIES = frozenset({
    "network_timeout", "timeout", "transport_error", "connection_error",
    "connection_lost", "device_unavailable", "gateway_unavailable",
    "gateway_timeout", "gateway_busy", "invalid_response", "protocol_error",
    "gateway_internal_error", "uncertain_write_readback_failed",
})


def _classify_physical_outcome(outcome: Mapping[str, Any]) -> str:
    """Classify a command outcome into the commissioning failure taxonomy."""
    status = str(outcome.get("status") or "")
    error_category = str(outcome.get("error_category") or "")
    transmission = outcome.get("transmission_result")
    transmission = transmission if isinstance(transmission, Mapping) else {}
    readback = outcome.get("readback")
    readback = readback if isinstance(readback, Mapping) else {}
    if status == "ALREADY_ORIGINAL_NO_WRITE":
        return "already_original_no_write"
    if status == "PHYSICAL_READBACK_MISMATCH" or error_category == "readback_mismatch":
        return "readback_mismatch"
    if (error_category == "modbus_exception" or
            transmission.get("error_category") == "modbus_exception" or
            transmission.get("modbus_exception_code") is not None):
        return "inverter_rejection"
    if outcome.get("request_status") == "success" and \
            outcome.get("physical_transmission") is True and \
            readback.get("match") is True:
        return "verified_readback"
    if (error_category in GATEWAY_REJECTION_CATEGORIES or
            str(outcome.get("readback_error_category") or "") in
            GATEWAY_REJECTION_CATEGORIES):
        return "gateway_refusal"
    if (error_category in COMMUNICATION_FAILURE_CATEGORIES or
            transmission.get("error_category") in
            COMMUNICATION_FAILURE_CATEGORIES or
            outcome.get("outcome_unknown") is True):
        return "communication_failure"
    if outcome.get("physical_transmission") is not True and \
            not outcome.get("executed"):
        return "software_refusal"
    if outcome.get("request_status") == "failure":
        return "communication_failure"
    return "verified_readback"


def _physical_verification_record(outcome: Mapping[str, Any], device=None
                                  ) -> dict[str, Any]:
    plan = outcome.get("command")
    plan = plan if isinstance(plan, Mapping) else {}
    transmission = outcome.get("transmission_result")
    transmission = transmission if isinstance(transmission, Mapping) else {}
    preflight = outcome.get("preflight")
    preflight = preflight if isinstance(preflight, Mapping) else {}
    readback = outcome.get("readback")
    readback = readback if isinstance(readback, Mapping) else None
    gateway_fields = (
        "request_status", "error_category", "error_message", "outcome",
        "outcome_unknown", "write_acknowledged", "applied",
        "physical_transmission", "serial_transmission",
        "raw_request_hex", "raw_response_hex", "modbus_exception_code",
        "quarantined", "recovery_remaining_ms", "gateway_session_id",
    )
    gateway_response = {
        key: transmission.get(key) for key in gateway_fields
        if key in transmission
    }
    if isinstance(transmission.get("timing"), Mapping):
        gateway_response["timing"] = dict(transmission["timing"])
    exception_code = transmission.get("modbus_exception_code")
    if exception_code is None:
        exception_code = outcome.get("modbus_exception_code")
    return {
        "contract": "physical_command_verification_v1",
        "result_classification": outcome.get("result_classification"),
        "selected_inverter": {
            "device_id": plan.get("device_id") or getattr(device, "id", None),
            "firmware": plan.get("firmware") or getattr(device, "firmware", None),
            "protocol_version": (plan.get("protocol_version") or
                                 getattr(device, "protocol_version", None)),
            "gateway_channel": (plan.get("gateway_channel") or
                                (getattr(_physical_gateway_target(device), "gateway_channel", None) or None)),
            "slave_id": (plan.get("slave_id") if plan.get("slave_id") is not None
                         else getattr(_physical_gateway_target(device), "slave_id", None)),
        },
        "verified_operating_mode_before": outcome.get(
            "verified_operating_mode_before"),
        "verified_operating_mode_after": outcome.get(
            "verified_operating_mode_after"),
        "proposed_value": plan.get("proposed_value"),
        "encoded_words": plan.get("raw_encoded_words"),
        "register_address": outcome.get(
            "register_address", plan.get("register_address")),
        "register_width": outcome.get(
            "register_width", plan.get("register_width")),
        "gateway_response": gateway_response,
        "modbus_acknowledgment": bool(
            transmission.get("write_acknowledged") is True or
            outcome.get("write_acknowledged") is True),
        "modbus_exception": exception_code,
        "modbus_exception_category": (
            "modbus_exception" if (
                outcome.get("error_category") == "modbus_exception" or
                transmission.get("error_category") == "modbus_exception")
            else None),
        "pre_write_readback": outcome.get("pre_write_readback"),
        "immediate_readback": readback,
        "readback_match": (readback.get("match")
                           if isinstance(readback, Mapping) else None),
        "execution_timing": outcome.get("timing"),
        "preflight_status": preflight.get("status"),
        "preflight_blocker_codes": list(preflight.get("blocker_codes") or []),
        "outcome_unknown": bool(outcome.get("outcome_unknown")),
        "no_automatic_retry": True,
        "requested_at": outcome.get("requested_at"),
    }

def _theme_limit_values(ems_config) -> dict[str, int]:
    cfg = ems_config or default_disabled_config()
    limits = cfg.limits
    return {
        "max_charge_w": int(limits.max_charge_w),
        "max_discharge_w": int(limits.max_discharge_w),
        "max_grid_import_w": int(limits.max_grid_import_w),
        "max_grid_export_w": int(limits.max_grid_export_w),
    }


def _device_by_id(runtime, device_id: str):
    device = next((item for item in runtime.settings.devices
                   if item.id == device_id), None)
    if device is None:
        raise KeyError("Unknown device")
    return device


def _viewer_frame(runtime, device, *, partial=False):
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    return adapter_for(runtime, device, partial=partial).frame_for_device(
        device, now=iso_now(), validation_options=options)


CONTROL_SUMMARY_OMITTED_KEYS = frozenset({
    "capabilities", "control_capabilities", "firmware_semantics",
    "firmware_control_applicability", "control_function_inventory",
    "ac_power_regulation", "ac_power_regulation_note",
    "command_readiness", "restrictions", "categories", "confirmations",
    "recent_events", "passive_charging_windows", "notes",
})
CONTROL_SUMMARY_MANUAL_OMITTED_KEYS = frozenset({
    "authorization_setup", "control_capabilities",
    "experimental_policy_info",
})


def _control_state_summary(payload: Mapping[str, Any],
                           live_summary: Mapping[str, Any]) -> dict[str, Any]:
    """Build a compact periodic-refresh view without static/detail tables.

    The full state endpoint remains the compatibility contract for actions,
    initial load and advanced views. Dynamic safety evidence (session,
    authorization, command permission, restoration, readiness, live values)
    is always built fresh and included; no dynamic field is served from cache.
    """
    result = {
        key: value for key, value in payload.items()
        if key not in CONTROL_SUMMARY_OMITTED_KEYS
    }
    manual = payload.get("manual_research")
    if isinstance(manual, Mapping):
        compact_manual = {
            key: value for key, value in manual.items()
            if key not in CONTROL_SUMMARY_MANUAL_OMITTED_KEYS
        }
        live_block = compact_manual.get("live")
        if isinstance(live_block, Mapping):
            compact_live = dict(live_block)
            normalized = live_block.get("normalized")
            keep_normalized = (
                "battery_power_w", "pcc_active_power_total_w",
                "pcc_total_w", "inverter_active_power_total_w",
                "pv_power_w",
            )
            if isinstance(normalized, Mapping):
                compact_live["normalized"] = {
                    key: normalized[key] for key in keep_normalized
                    if key in normalized
                }
            # Derived reactive estimates, computed compatibility aliases and
            # full normalized provenance tables are detail-only; summary keeps
            # the values that the periodic control workspace renders and the
            # timestamp/cycle.
            compact_live.pop("derived_reactive_estimates", None)
            compact_live.pop("computed", None)
            compact_manual["live"] = compact_live
        result["manual_research"] = compact_manual
    session = result.get("session")
    if isinstance(session, Mapping):
        # Experiment baseline sample arrays are display/detail-only and can be
        # large during a long session; restore and safety fields stay fresh.
        compact_session = {
            key: value for key, value in session.items()
            if key not in ("baseline", "baseline_metrics")
        }
        result["session"] = compact_session
    result["summary"] = True
    result["live"] = dict(live_summary)
    result["summary_omitted_keys"] = sorted(CONTROL_SUMMARY_OMITTED_KEYS)
    return result


def _build_readiness(runtime, device, *, evidence=None, frame=None) -> dict[str, Any]:
    if frame is None:
        frame = _viewer_frame(runtime, device)
    if evidence is None:
        evidence = read_persisted_control_evidence(runtime.queries.path, device.id)
    evidence = overlay(evidence, frame)
    ownership_status = ("monitoring_acquisition_active"
                        if getattr(runtime, "ownership", None) is not None
                        else "not_established")
    report = evaluate_control_readiness(
        frame, policy=DEFAULT_FRESHNESS_POLICY, device=device,
        transport=getattr(device, "transport", None),
        firmware=getattr(device, "firmware", None),
        capability_evidence=evidence.get("capability_evidence") or {},
        operator_authorization=None,
        ownership_status=ownership_status,
        configuration_readback=evidence.get("configuration_readback") or {},
        watchdog_status={"status": "unverified", "physical_verification": False},
        restoration_plan_status={
            "status": "not_prepared",
            "note": "interactive preview captures a persisted snapshot separately",
        },
        required_measurements=(
            "pcc_active_power_total_w", "battery_power_w",
            "battery_voltage_v", "battery_current_a", "battery_soc_pct",
            "battery_temperature_c", "dc_bus_voltage_v",
            "inverter_operating_state", "energy_management_mode",
            "fault_indicators"))
    payload = report.to_dict()
    payload.update({
        "contract": "ems_control_readiness_v1",
        "configuration_readback_evidence": evidence.get("configuration_readback") or {},
        "capability_evidence_provenance": evidence.get("provenance") or {},
        "persisted_evidence_read_only": True,
    })
    return payload


@progress.measured("live_snapshot")
def _fresh_normalized_value(live: Mapping[str, Any], name: str):
    record = (live.get("normalized") or {}).get(name)
    if isinstance(record, Mapping):
        if not _normalized_record_usable(record):
            return None
        return record.get("value")
    return None


def _fresh_live_metrics(live: Mapping[str, Any]) -> dict[str, Any]:
    values = _research_values_from_live(live)
    computed = live.get("computed") or {}
    result = {key: (values[key] if key in values else computed.get(key))
              for key in LIVE_METRIC_NAMES}
    phase_inputs = (
        "pcc_active_power_total_w", "pcc_l1_active_power_w",
        "pcc_l2_active_power_w", "pcc_l3_active_power_w",
        "l1_active_power_w", "l2_active_power_w", "l3_active_power_w",
    )
    if any(_fresh_normalized_value(live, name) is None
           for name in phase_inputs):
        for key in (
                "pcc_positive_phase_power_w", "pcc_negative_phase_power_w",
                "pcc_opposing_power_w", "pcc_phase_spread_w",
                "phase_cancellation", "phase_cancellation_status",
                "simultaneous_import_export"):
            result[key] = None
    return result


def _live_payload(runtime, device, *, frame=None) -> dict[str, Any]:
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    if frame is None:
        adapter = adapter_for(runtime, device)
        frame = adapter.frame_for_device(device, now=iso_now(),
                                         validation_options=options)
    noise = 10.0
    if config is not None:
        phase_cfg = config.strategy_config("phase_aware_research")
        if "noise_threshold_w" in phase_cfg:
            noise = float(phase_cfg["noise_threshold_w"])
    metrics = frame_metrics(frame, noise_threshold_w=noise)
    normalized: dict[str, Any] = {}
    raw: dict[str, Any] = {}
    for name in LIVE_NORMALIZED_NAMES:
        measurement = frame.measurements.get(name)
        if measurement is None:
            normalized[name] = {"value": None, "unit": None,
                                "quality": "missing", "observed_at": None}
            raw[name] = None
            continue
        normalized[name] = {
            "value": measurement.value,
            "unit": measurement.unit,
            "quality": measurement.quality,
            "control_fresh": DEFAULT_FRESHNESS_POLICY.classify(
                measurement, name, reference_time=iso_now()).usable_for_control,
            "observed_at": measurement.observed_at,
            "cycle_id": measurement.cycle_id,
            "measurement_id": measurement.measurement_id,
            "source": measurement.source,
            "semantic_status": measurement.provenance.get("record", {}).get(
                "semantic_status") if isinstance(measurement.provenance, Mapping) else None,
            "sign_status": measurement.provenance.get("record", {}).get(
                "sign_status") if isinstance(measurement.provenance, Mapping) else None,
            "sign_conversion": measurement.sign_conversion,
            "raw_value": measurement.raw_value,
        }
        record = (measurement.provenance or {}).get("record") or {}
        if not isinstance(record, Mapping):
            record = {}
        raw[name] = {
            "raw_value": measurement.raw_value,
            "raw_address": record.get("raw_address"),
            "raw_words": record.get("raw_words"),
            "source_channel": (measurement.provenance or {}).get(
                "source_channel") if isinstance(measurement.provenance, Mapping) else None,
            "sign_multiplier": (measurement.provenance or {}).get(
                "sign_multiplier") if isinstance(measurement.provenance, Mapping) else None,
            "sign_conversion": measurement.sign_conversion,
            "observed_at": measurement.observed_at,
            "quality": measurement.quality,
            "source": measurement.source,
        }
    computed = _fresh_live_metrics({
        "normalized": normalized,
        "computed": {name: metrics.get(name) for name in LIVE_METRIC_NAMES},
    })
    computed["phase_analysis"] = metrics.get("phase_analysis")
    derived_entries = {}
    try:
        if shared(device):
            source_derived = frame.metadata.get("owner_derived") or {}
        else:
            latest = runtime.queries.latest(device.id)
            source_derived = latest.get("derived") if isinstance(latest, Mapping) else {}
    except Exception:
        source_derived = {}
    if isinstance(source_derived, Mapping):
        for name in (
                "inverter_estimated_reactive_power_l1",
                "inverter_estimated_reactive_power_l2",
                "inverter_estimated_reactive_power_l3",
                "pcc_estimated_reactive_power_l1",
                "pcc_estimated_reactive_power_l2",
                "pcc_estimated_reactive_power_l3"):
            entry = source_derived.get(name)
            if isinstance(entry, Mapping):
                derived_entries[name] = {
                    key: entry.get(key) for key in
                    ("value", "unit", "sign_status", "withheld",
                     "withheld_reason", "estimate_status",
                     "calculation_eligibility")
                    if key in entry}
    phase_analysis_value = metrics.get("phase_analysis")
    if any(
            not (isinstance(normalized.get(name), Mapping) and
                 _normalized_record_usable(normalized.get(name)))
            for name in (
                "pcc_active_power_total_w", "pcc_l1_active_power_w",
                "pcc_l2_active_power_w", "pcc_l3_active_power_w")):
        phase_analysis_value = None
    computed["phase_analysis"] = phase_analysis_value
    return {
        "timestamp": frame.cycle_completed_at or frame.reference_time,
        "cycle_id": frame.cycle_id,
        "cycle_started_at": frame.cycle_started_at,
        "cycle_completed_at": frame.cycle_completed_at,
        "validation_status": frame.validation.status if frame.validation else None,
        "normalized": normalized,
        "raw": raw,
        "computed": computed,
        "derived": derived_entries,
        "phase_analysis": phase_analysis_value,
        "metadata": {
            "source": frame.source,
            "sign_conventions": {
                "pcc": "normalized + import / − export (SOFAR raw inverted)",
                "battery": "normalized + charge / − discharge",
                "inverter_ac": "normalized + delivered towards AC system",
            },
            "raw_and_normalized_separate": True,
            "phase_cancellation_note": (
                "Opposing/negative phase power is descriptive; it does not "
                "prove energy origin or experimental transfer."),
        },
    }


def _evaluate_research_grid_import(session: dict[str, Any],
                                   live: Mapping[str, Any],
                                   live_values: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(session, dict):
        session = dict(session)
    envelope = _ensure_research_envelope(session)
    policy = _session_experimental_policy(session)
    policy_info = _experimental_policy_info(policy)
    strict_acceptance = bool(policy_info["strict_grid_import_acceptance"])
    baseline_total = float(envelope.get("baseline_total_import_w") or 0.0)
    baseline_phases = [float(value) for value in
                       (envelope.get("baseline_phase_import_w") or [0.0, 0.0, 0.0])]
    total_margin = float(envelope["total_margin_w"])
    phase_margin = float(envelope["phase_margin_w"])
    rolling_total_margin = float(envelope["rolling_total_margin_w"])
    rolling_phase_margin = float(envelope["rolling_phase_margin_w"])
    energy_margin_wh = float(envelope["energy_margin_wh"])
    pcc_total = _finite_number_or_none(live_values.get("pcc_total_w"))
    phases = [_finite_number_or_none(live_values.get(key)) for key in (
        "pcc_l1_active_power_w", "pcc_l2_active_power_w",
        "pcc_l3_active_power_w")]
    total_limit = baseline_total + total_margin
    phase_limits = [base + phase_margin for base in baseline_phases]
    rolling_total_limit = baseline_total + rolling_total_margin
    rolling_phase_limits = [base + rolling_phase_margin for base in baseline_phases]
    # Experimental grid-import criteria apply only after a verified physical
    # setting differs from the captured original baseline. Under the strict
    # battery-charging policy they are acceptance abort criteria; under the
    # inverter-characterization policy the same flows and reference margins are
    # measured and recorded without blocking changes. Baseline acquisition is
    # never treated as experimental acceptance evidence. Mandatory
    # electrical/BMS/freshness protections remain separate and unchanged.
    observation_active = _research_observation_active(session)
    window_samples = ((session.get("research_window_samples") or [])
                      if observation_active else [])
    last_three = window_samples[-3:] if len(window_samples) >= 3 else []
    rolling_total_mean = None
    rolling_phase_means: list[float | None] = [None, None, None]
    if len(last_three) == 3:
        totals = [_finite_number_or_none(
            (item.get("values") or {}).get("pcc_total_w")) for item in last_three]
        if all(value is not None for value in totals):
            rolling_total_mean = sum(totals) / 3.0
        for index, key in enumerate(("pcc_l1_active_power_w",
                                     "pcc_l2_active_power_w",
                                     "pcc_l3_active_power_w")):
            values3 = [_finite_number_or_none(
                (item.get("values") or {}).get(key)) for item in last_three]
            if all(value is not None for value in values3):
                rolling_phase_means[index] = sum(values3) / 3.0
    window_energy = _integrate_research_samples(window_samples)
    window_import_wh = window_energy["energy_wh"]["grid_import_power_w"]
    window_export_wh = window_energy["energy_wh"]["grid_export_power_w"]
    window_net_wh = window_energy["grid_energy"]["net_wh"]
    baseline_equiv_wh = baseline_total * window_energy["duration_s"] / 3600.0
    energy_limit_wh = round(baseline_equiv_wh + energy_margin_wh, 6)
    additional_import_wh = round(window_import_wh - baseline_equiv_wh, 6)

    row_specs = [
        ("grid_import_total_threshold", "PCC total import", "instantaneous",
         "PCC total instantaneous import <= baseline total + total margin",
         "W", pcc_total, total_limit, baseline_total, total_margin,
         (f"PCC total import {pcc_total:.1f} W exceeds {total_limit:.1f} W"
          if pcc_total is not None else None)),
        *[
            (f"grid_import_phase_l{index + 1}_threshold",
             f"PCC L{index + 1} import", "instantaneous",
             f"PCC L{index + 1} instantaneous import <= baseline L{index + 1} + phase margin",
             "W", phases[index], phase_limits[index], baseline_phases[index],
             phase_margin,
             (f"PCC L{index + 1} import {phases[index]:.1f} W exceeds "
              f"{phase_limits[index]:.1f} W" if phases[index] is not None else None))
            for index in range(3)
        ],
        ("grid_import_total_rolling3", "PCC total 3-sample rolling mean",
         "3-sample rolling mean",
         "3-sample mean PCC total import <= baseline total + rolling total margin",
         "W", rolling_total_mean, rolling_total_limit, baseline_total,
         rolling_total_margin,
         (f"3-sample mean PCC total import {rolling_total_mean:.1f} W "
          f"exceeds {rolling_total_limit:.1f} W"
          if rolling_total_mean is not None else None)),
        *[
            (f"grid_import_phase_l{index + 1}_rolling3",
             f"PCC L{index + 1} 3-sample rolling mean",
             "3-sample rolling mean",
             f"3-sample mean PCC L{index + 1} import <= baseline L{index + 1} + rolling phase margin",
             "W", rolling_phase_means[index], rolling_phase_limits[index],
             baseline_phases[index], rolling_phase_margin,
             (f"3-sample mean PCC L{index + 1} import "
              f"{rolling_phase_means[index]:.1f} W exceeds "
              f"{rolling_phase_limits[index]:.1f} W"
              if rolling_phase_means[index] is not None else None))
            for index in range(3)
        ],
        ("grid_import_energy_threshold", "Window gross grid import energy",
         "window integrated energy",
         "Sample-integrated gross grid import <= baseline-equivalent + energy margin",
         "Wh", window_import_wh, energy_limit_wh, round(baseline_equiv_wh, 6),
         energy_margin_wh,
         (f"Window sample-integrated grid import {window_import_wh:.4f} Wh "
          f"exceeds {energy_limit_wh:.4f} Wh")),
    ]
    now_dt = (parse_timestamp(live.get("timestamp"))
              or parse_timestamp(iso_now()) or datetime.now(timezone.utc))
    now_iso = now_dt.isoformat()
    tracking_key = ("research_breach_tracking" if strict_acceptance
                    else "research_characterization_tracking")
    tracking = session.setdefault(tracking_key, {})
    if not isinstance(tracking, dict):
        tracking = {}
        session[tracking_key] = tracking
    rows: list[dict[str, Any]] = []
    breaches: list[dict[str, Any]] = []
    observed_above_reference: list[dict[str, Any]] = []
    for (code, label, interval, criterion, unit, actual, threshold, baseline,
         margin, detail) in row_specs:
        energy_row = code == "grid_import_energy_threshold"
        applicable = actual is not None and (
            not energy_row or window_energy["covered_s"] > 0.0)
        currently_exceeded = bool(observation_active and applicable and
                                  actual > threshold)
        if observation_active and applicable:
            entry = tracking.get(code) if isinstance(tracking.get(code), dict) else {}
            entry = dict(entry)
            if currently_exceeded:
                if strict_acceptance:
                    entry.setdefault("first_exceeded_at", now_iso)
                    entry["last_exceeded_at"] = now_iso
                    entry["currently_exceeded"] = True
                else:
                    entry.setdefault("first_observed_at", now_iso)
                    entry["last_observed_at"] = now_iso
                    entry["currently_above_reference"] = True
                tracking[code] = entry
            elif entry:
                if strict_acceptance:
                    if entry.get("currently_exceeded"):
                        entry["cleared_at"] = now_iso
                    entry["currently_exceeded"] = False
                else:
                    if entry.get("currently_above_reference"):
                        entry["cleared_at"] = now_iso
                    entry["currently_above_reference"] = False
                tracking[code] = entry
        else:
            entry = tracking.get(code) if isinstance(tracking.get(code), dict) else {}
            entry = dict(entry)
            if entry:
                if strict_acceptance:
                    entry["currently_exceeded"] = False
                else:
                    entry["currently_above_reference"] = False
                tracking[code] = entry
        if strict_acceptance:
            ever_exceeded = bool(entry.get("first_exceeded_at"))
            if not observation_active:
                status = "baseline phase (not evaluated)"
                violation_state = "not_evaluated"
            elif not applicable:
                status = ("awaiting samples" if energy_row or actual is None
                          else "insufficient data")
                violation_state = "not_evaluated"
            elif currently_exceeded:
                status = "currently exceeded"
                violation_state = "current"
            elif ever_exceeded:
                status = "previously exceeded; now within threshold"
                violation_state = "historical_only"
            else:
                status = "within threshold"
                violation_state = "none"
            row = {
                "code": code, "label": label, "criterion": criterion,
                "interval": interval, "unit": unit,
                "actual": (round(actual, 4) if actual is not None else None),
                "threshold": (round(threshold, 4) if threshold is not None else None),
                "baseline": (round(baseline, 4) if baseline is not None else None),
                "margin": margin,
                "evaluated": bool(observation_active and applicable),
                "currently_exceeded": currently_exceeded,
                "observed_above_reference": currently_exceeded,
                "current_violation": currently_exceeded,
                "historical_violation": ever_exceeded,
                "previously_exceeded": bool(ever_exceeded and not currently_exceeded),
                "violation_state": violation_state,
                "status": status,
                "first_exceeded_at": entry.get("first_exceeded_at"),
                "last_exceeded_at": entry.get("last_exceeded_at"),
                "cleared_at": entry.get("cleared_at"),
                "first_observed_at": entry.get("first_exceeded_at"),
            }
            rows.append(row)
            if currently_exceeded:
                breach = {
                    "code": code,
                    "detail": detail,
                    "first_exceeded_at": entry.get("first_exceeded_at"),
                    "interval": interval,
                    "criterion": criterion,
                    "baseline": row["baseline"],
                    "threshold": row["threshold"],
                    "current_violation": True,
                    "historical_violation": ever_exceeded,
                }
                if energy_row:
                    breach["value_wh"] = round(actual, 4)
                    breach["limit_wh"] = round(threshold, 4)
                else:
                    breach["value_w"] = round(actual, 3)
                    breach["limit_w"] = round(threshold, 3)
                breaches.append(breach)
        else:
            ever_observed = bool(entry.get("first_observed_at"))
            if not observation_active:
                status = "baseline phase (not evaluated)"
                violation_state = "not_evaluated"
            elif not applicable:
                status = ("awaiting samples" if energy_row or actual is None
                          else "insufficient data")
                violation_state = "not_evaluated"
            elif currently_exceeded:
                status = "above strict reference — informational (not blocking)"
                violation_state = "informational_above_reference"
            elif ever_observed:
                status = "previously above reference; now within — informational"
                violation_state = "informational_historical"
            else:
                status = "within strict reference — informational"
                violation_state = "none"
            row = {
                "code": code, "label": label, "criterion": criterion,
                "interval": interval, "unit": unit,
                "actual": (round(actual, 4) if actual is not None else None),
                "threshold": (round(threshold, 4) if threshold is not None else None),
                "baseline": (round(baseline, 4) if baseline is not None else None),
                "margin": margin,
                "evaluated": bool(observation_active and applicable),
                "currently_exceeded": False,
                "observed_above_reference": currently_exceeded,
                "current_violation": False,
                "historical_violation": False,
                "previously_exceeded": False,
                "violation_state": violation_state,
                "status": status,
                "first_exceeded_at": None,
                "last_exceeded_at": None,
                "cleared_at": entry.get("cleared_at"),
                "first_observed_at": entry.get("first_observed_at"),
                "last_observed_at": entry.get("last_observed_at"),
            }
            rows.append(row)
            if currently_exceeded:
                observed_above_reference.append({
                    "code": code,
                    "detail": detail,
                    "interval": interval,
                    "criterion": criterion,
                    "baseline": row["baseline"],
                    "threshold": row["threshold"],
                    "first_observed_at": entry.get("first_observed_at"),
                    **({"value_wh": round(actual, 4),
                        "limit_wh": round(threshold, 4)} if energy_row else
                       {"value_w": round(actual, 3),
                        "limit_w": round(threshold, 3)}),
                })

    baseline_samples = session.get("research_baseline_samples") or []
    baseline_energy = _integrate_research_samples(baseline_samples)
    verified_at = parse_timestamp(session.get("current_verified_at"))
    since_verified = None
    if verified_at is not None:
        since_verified = max(0.0, (now_dt - verified_at).total_seconds())
    settling_active = bool(
        observation_active and since_verified is not None and
        since_verified < RESEARCH_SETTLING_WINDOW_S)
    workflow_phase = ("baseline" if not observation_active else
                      "settling" if settling_active else "observing")
    return {
        "enabled": True,
        "baseline_total_import_w": round(baseline_total, 3),
        "baseline_phase_import_w": [round(v, 3) for v in baseline_phases],
        "thresholds": {
            "total_import_w": round(total_limit, 3),
            "phase_import_w": [round(v, 3) for v in phase_limits],
            "rolling_total_import_w": round(rolling_total_limit, 3),
            "rolling_phase_import_w": [round(v, 3) for v in rolling_phase_limits],
            "window_import_energy_wh": energy_limit_wh,
            "baseline_equivalent_import_wh": round(baseline_equiv_wh, 6),
        },
        "current": {
            "at": iso_now(), "pcc_total_w": pcc_total,
            "pcc_phase_w": phases,
            "instantaneous_import_w": (round(max(0.0, pcc_total), 3)
                                       if pcc_total is not None else None),
            "instantaneous_export_w": (round(max(0.0, -pcc_total), 3)
                                       if pcc_total is not None else None),
            "rolling_total_w": (round(rolling_total_mean, 3)
                                if rolling_total_mean is not None else None),
            "rolling_phase_w": [round(v, 3) if v is not None else None
                                for v in rolling_phase_means],
            "window_grid_import_wh": window_import_wh,
            "window_gross_import_wh": window_import_wh,
            "window_gross_export_wh": window_export_wh,
            "window_net_grid_wh": window_net_wh,
            "baseline_equivalent_import_wh": round(baseline_equiv_wh, 6),
            "additional_import_wh": additional_import_wh,
            "window_duration_s": window_energy["duration_s"],
            "window_covered_s": window_energy["covered_s"],
            "window_sample_count": window_energy["sample_count"],
        },
        "energy": {
            "window": {
                "gross_import_wh": window_import_wh,
                "gross_export_wh": window_export_wh,
                "net_grid_wh": window_net_wh,
                "baseline_equivalent_import_wh": round(baseline_equiv_wh, 6),
                "additional_import_vs_baseline_wh": additional_import_wh,
                "duration_s": window_energy["duration_s"],
                "covered_s": window_energy["covered_s"],
                "sample_count": window_energy["sample_count"],
            },
        },
        "observation": {
            "active": observation_active,
            "phase": "experimental" if observation_active else "baseline",
            "workflow_phase": workflow_phase,
            "settling_active": settling_active,
            "settling_window_s": RESEARCH_SETTLING_WINDOW_S,
            "since_verified_s": (round(since_verified, 3)
                                 if since_verified is not None else None),
            "last_verified_at": session.get("current_verified_at"),
            "baseline_sample_count": len(baseline_samples),
            "baseline_started_at": baseline_energy["started_at"],
            "baseline_ended_at": baseline_energy["ended_at"],
            "baseline_duration_s": baseline_energy["duration_s"],
            "baseline_covered_s": baseline_energy["covered_s"],
            "observation_sample_count": len(window_samples),
            "observation_started_at": (
                session.get("research_window_started_at") or
                window_energy["started_at"]),
            "observation_ended_at": window_energy["ended_at"],
            "observation_duration_s": window_energy["duration_s"],
            "observation_covered_s": window_energy["covered_s"],
        },
        "policy": policy,
        "policy_label": policy_info["label"],
        "criteria_mode": policy_info["criteria_mode"],
        "strict_grid_import_acceptance": strict_acceptance,
        "criteria_enforced": strict_acceptance,
        "blocks_increases_on_breach": bool(policy_info["blocks_increases_on_breach"]),
        "criteria_are_abort_criteria": bool(policy_info["criteria_are_abort_criteria"]),
        "breach": bool(breaches) if strict_acceptance else False,
        "breaches": breaches if strict_acceptance else [],
        "observed_above_reference": observed_above_reference,
        "criteria_rows": rows,
        "explanation": (
            "These are experimental abort criteria relative to the captured "
            "baseline, not an inverter protection or inverter fault. If the "
            "experiment intentionally imports from the grid, the operator can "
            "adjust them within the bounded envelope in Advanced before the "
            "next session." if strict_acceptance else
            "These strict baseline-relative reference margins are recorded for "
            "observation under the Inverter characterization policy. They are "
            "not abort criteria, never block setting changes, and are not "
            "inverter or electrical protections. Mandatory electrical, BMS, "
            "freshness and gateway preflight protections remain unchanged."),
        "not_an_inverter_protection": True,
        "criteria": {
            "total_margin_w": total_margin,
            "phase_margin_w": phase_margin,
            "rolling_total_margin_w": rolling_total_margin,
            "rolling_phase_margin_w": rolling_phase_margin,
            "energy_margin_wh": energy_margin_wh,
            "policy": policy,
            "policy_label": policy_info["label"],
            "hard_limits": {name: {"min": spec["min"], "max": spec["max"],
                                   "unit": spec["unit"]}
                            for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items()},
        },
    }


def _actual_number(record: Mapping[str, Any] | None):
    if not isinstance(record, Mapping):
        return None
    value = record.get("value")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _raw_hex(words: Any) -> list[str] | None:
    if not isinstance(words, (list, tuple)):
        return None
    return [f"0x{int(word) & 0xFFFF:04X}" for word in words]


def _mask_info(evidence: Mapping[str, Any], mask_name: str | None,
               mask_address: int | None, address: int | None,
               width: int | None) -> dict[str, Any]:
    result = {
        "name": mask_name, "address_hex": (f"0x{mask_address:04X}"
                                           if mask_address is not None else None),
        "supported": None, "status": "not_applicable" if mask_name is None else "missing",
        "raw_words": None, "observed_at": None, "self_bits_valid": None,
    }
    if mask_name is None or mask_address is None or address is None:
        result["status"] = "not_applicable"
        return result
    capability = evidence.get("capability_evidence") or {}
    raw = capability.get(mask_name)
    provenance = (capability.get("provenance") or {}).get(mask_name) or {}
    words = parse_mask_evidence(raw)
    if words is not None:
        result["raw_words"] = list(words)
    if isinstance(provenance, Mapping):
        result["observed_at"] = provenance.get("observed_at")
    if words is None:
        return result
    self_bits = mask_self_bits_set(words)
    result["self_bits_valid"] = self_bits
    if not self_bits:
        result["status"] = "invalid_self_bits_clear"
        return result
    supported = mask_supports_address(words, mask_address, address, width or 1)
    result["supported"] = bool(supported)
    result["status"] = "declared_supported" if supported else "declared_unsupported"
    return result


def _actual_snapshot(record: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        return {"value": None, "raw_words": None, "raw_hex": None,
                "observed_at": None, "source": None, "block": None,
                "semantic_status": None}
    raw_words = record.get("raw_words")
    return {
        "value": _actual_number(record),
        "raw_words": list(raw_words) if isinstance(raw_words, (list, tuple)) else None,
        "raw_hex": _raw_hex(raw_words),
        "observed_at": record.get("observed_at"),
        "source": record.get("kind"),
        "block": record.get("block"),
        "semantic_status": record.get("semantic_status"),
        "interpretation": record.get("interpretation"),
    }


def _ac_proposal_bounds(spec: Mapping[str, Any], limits: Mapping[str, int]
                        ) -> dict[str, Any]:
    key = spec["key"]
    if key == "feed_in_limitation_mode":
        return {"min": 0, "max": 1, "step": 1,
                "note": ("only reviewed modes 0 disabled and 1 default feed-in; "
                         "unresolved modes 2/3 are not offered")}
    if key == "feed_in_power_limit_w":
        max_grid = max(int(limits.get("max_grid_import_w", 0)),
                       int(limits.get("max_grid_export_w", 0)))
        bounded = max(0, (max_grid // 100) * 100)
        return {"min": 0, "max": bounded, "step": 100,
                "note": (f"operator proposal limited to 0..{bounded} W in "
                         "multiples of 100 W by EMS research grid limits; not "
                         "manufacturer BMS or grid permission")}
    if key == "unbalanced_support":
        return {"min": 0, "max": 1, "step": 1,
                "note": "0 disabled, 1 enabled (documented enum)"}
    return {"min": spec["documented_range"].get("min"),
            "max": spec["documented_range"].get("max"), "step": 1,
            "note": "read-only; no operator proposal"}


def _public_ac_regulation(spec: Mapping[str, Any], record: Mapping[str, Any] | None,
                          proposed, active_session: bool,
                          ari_record: Mapping[str, Any] | None,
                          labor_record: Mapping[str, Any] | None,
                          ari_evidence: Mapping[str, Any],
                          labor_evidence: Mapping[str, Any],
                          limits: Mapping[str, int]) -> dict[str, Any]:
    snapshot = _actual_snapshot(record)
    ari_snapshot = _actual_snapshot(ari_record)
    labor_snapshot = _actual_snapshot(labor_record)
    mask = _mask_info(ari_evidence, spec.get("mask_name"), spec.get("mask_address"),
                      spec.get("address"), spec.get("width"))
    labor_mask = _mask_info(labor_evidence, spec.get("mask_name"),
                            spec.get("mask_address"), spec.get("address"),
                            spec.get("width"))
    mask_allows_proposal = mask["supported"] is not False
    proposal_editable = bool(spec.get("proposal_editable") and
                             snapshot["value"] is not None and
                             mask_allows_proposal)
    bounds = _ac_proposal_bounds(spec, limits)
    reasons = [spec["restriction"]]
    if mask["status"] == "declared_unsupported":
        reasons.append("capability mask declares this address unsupported on ARI")
    if snapshot["value"] is None:
        reasons.append("no persisted physical readback is available; no proposal or restoration value is fabricated")
    if not spec.get("proposal_editable"):
        status = "read_only"
    elif proposal_editable:
        status = "restricted_preparation_only"
    else:
        status = "read_only_missing_readback_or_mask_unsupported"
    return {
        "key": spec["key"],
        "label": spec["label"],
        "register": spec["register"],
        "address_hex": (f"0x{spec['address']:04X}"
                        if spec.get("address") is not None else None),
        "address": spec.get("address"),
        "width": spec.get("width"),
        "data_type": spec["data_type"],
        "scale": spec["scale"],
        "unit": spec["unit"],
        "word_order": spec.get("word_order", (
            "single register" if spec.get("width") == 1
            else "high word first (project protocol convention; confirm for V120005/01.36)"
            if spec.get("width") == 2 else None)),
        "access": spec.get("access", (
            "RW documented in manufacturer protocol; FC03 read-only and no physical write in this viewer")),
        "documented_range": dict(spec["documented_range"]),
        "documented_meaning": spec["documented_meaning"],
        "evidence_source": spec["evidence_source"],
        "firmware_applicability": spec["firmware_applicability"],
        "capability_mask": mask,
        "labor_capability_mask": labor_mask,
        "actual_physical_value": snapshot["value"],
        "actual_raw_words": snapshot["raw_words"],
        "actual_raw_hex": snapshot["raw_hex"],
        "actual_observed_at": snapshot["observed_at"],
        "actual_source": snapshot["source"],
        "actual_block": snapshot["block"],
        "actual_semantic_status": snapshot["semantic_status"],
        "ari_actual_physical_value": ari_snapshot["value"],
        "ari_actual_raw_words": ari_snapshot["raw_words"],
        "ari_actual_raw_hex": ari_snapshot["raw_hex"],
        "ari_actual_observed_at": ari_snapshot["observed_at"],
        "labor_actual_physical_value": labor_snapshot["value"],
        "labor_actual_raw_words": labor_snapshot["raw_words"],
        "labor_actual_raw_hex": labor_snapshot["raw_hex"],
        "labor_actual_observed_at": labor_snapshot["observed_at"],
        "proposed_value": (proposed if proposal_editable else None),
        "proposal_editable": proposal_editable,
        "proposal_kind": spec.get("proposal_kind"),
        "choices": spec.get("choices"),
        "proposal_bounds": bounds,
        "latest_verified_readback": {
            "value": snapshot["value"], "raw_words": snapshot["raw_words"],
            "raw_hex": snapshot["raw_hex"], "observed_at": snapshot["observed_at"],
            "source": snapshot["source"], "block": snapshot["block"],
            "semantic_status": snapshot["semantic_status"],
            "freshness_note": ("latest persisted physical FC03 readback; read-only "
                               "evidence, not proof of write capability"),
        },
        "read_only": not proposal_editable,
        "command_availability": {
            "physical_executable": False,
            "proposal_editable": proposal_editable,
            "review_available": bool(proposal_editable and active_session),
            "status": status,
            "category": "ac_power_regulation",
            "reasons": reasons,
        },
        "restriction": spec["restriction"],
    }


AUTHORIZATION_SUPERSEDED_RESTRICTION_CODES = (
    "physical_command_gateway_not_deployed",
    "interactive_transport_execution_not_implemented",
    "operator_authorization_not_granted",
)


def _filter_restrictions_for_authorization(
        restrictions: list[dict[str, Any]], physical_authorization
) -> list[dict[str, Any]]:
    """Remove pre-deployment restriction placeholders once owner authorization exists."""
    if physical_authorization is None:
        return restrictions
    return [item for item in restrictions
            if item.get("code") not in AUTHORIZATION_SUPERSEDED_RESTRICTION_CODES]


def _restriction_entries(readiness: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = [
        {
            "code": "firmware_write_width_unverified",
            "category": "missing_firmware_documentation",
            "detail": ("ARI V120005/01.36 physically reads the ten-word 0x1187-0x1190 "
                       "block. The reviewed physical scheduling command resolves this to the "
                       "six-word 0x1187/6 FC16 Gdes/Blo/Bup block (V1.22/2021/community "
                       "evidence); the later V1.41/V1.43 ten-word extension adds ambiguous "
                       "0x118D/0x118F sign/scope and is preserved read-only, never written."),
        },
        {
            "code": "timeout_action_semantics_conflict",
            "category": "missing_firmware_documentation",
            "detail": ("Timeout action 1 is described as restore previous mode in "
                       "V1.22/2021 and Hold last state in V1.41/V1.43; timeout "
                       "watchdog reset frames and physical fallback remain unverified."),
        },
        {
            "code": "allowed_feed_in_import_semantics_conflict",
            "category": "missing_firmware_documentation",
            "detail": ("0x118D/0x118F actual physical readback is 0 W each, but "
                       "V1.41/V1.43 labels/sign scope conflict with the 2021 "
                       "Gdzup/Gdzlo descriptions and community bound usage."),
        },
        {
            "code": "register_endurance_unverified",
            "category": "unverified_command_semantics",
            "detail": ("V1.22 marks passive setpoints volatile; newer documents omit "
                       "it; community power-loss tests are not manufacturer endurance proof."),
        },
        {
            "code": "passive_retains_phase_regulation_unverified",
            "category": "unverified_command_semantics",
            "detail": ("Whether Passive Mode retains Unbalanced Support 0x1038 "
                       "individual-phase behavior and how aggregate Gdes/Blo/Bup "
                       "interact with it is not documented."),
        },
        {
            "code": "operator_authorization_not_granted",
            "category": "missing_operator_authorization",
            "detail": ("No short-lived device-specific operator authorization, grant, "
                       "bounded power envelope or independent electrical shutdown "
                       "confirmation is present. A viewer session is not physical authorization."),
        },
        {
            "code": "independent_emoni_validation_pending",
            "category": "missing_independent_validation",
            "detail": ("Independent Emonio P3 PCC sign, phase mapping and CT "
                       "orientation validation is not recorded as complete."),
        },
        {
            "code": "bms_alarm_bit_meanings_missing",
            "category": "missing_diagnostic_documentation",
            "detail": ("BMS alarm raw 0x9016=[4096,0] word-0 bit 12 / combined bit 28 is "
                       "set and firmware-identified as 'Battery low-temperature charging "
                       "indication' (firmware-default hysteresis only; runtime thresholds "
                       "unverified). Fresh snapshots show battery charging at +90…+140 W "
                       "while this bit remains set, so it is not an established "
                       "unconditional charging prohibition and not treated as harmless. "
                       "Other alarm bit meanings are unresolved; the alarm is preserved, "
                       "not suppressed; external-control permission remains unverified."),
        },
        {
            "code": "fault_map_applicability_unverified",
            "category": "missing_diagnostic_documentation",
            "detail": ("24/30 V1.22 fault words are mask-supported and read zero; "
                       "0x0411-0x0416 are mask-unsupported and V1.22 map applicability "
                       "to V120005/01.36 is unverified; not proof of fault-free."),
        },
        {
            "code": "bms_charge_discharge_permission_unknown",
            "category": "unverified_battery_permission",
            "detail": ("No validated BMS charge/discharge permission or enable register "
                       "exists in reviewed evidence; observed autonomous charging does "
                       "not establish external-control permission."),
        },
        {
            "code": "dynamic_bms_limits_unverified",
            "category": "unverified_battery_permission",
            "detail": ("Pack current limits 0x0644/0x0645 (2.66 A charge / 13.33 A "
                       "discharge) and configured limits 35/35 A are not verified "
                       "authoritative dynamic BMS control limits."),
        },
        {
            "code": "bms_communication_status_unknown",
            "category": "unverified_battery_permission",
            "detail": ("No validated BMS communication-status register; raw BMS "
                       "realtime/protection/alarm semantics remain partly unresolved."),
        },
        {
            "code": "mode_write_function_code_and_transition_semantics_unverified",
            "category": "missing_firmware_documentation",
            "detail": ("0x1110 is a single documented U16 mode register "
                       "(0 self-use, 3 Passive, 4 Peak Shaving), but FC06 vs FC16 "
                       "support, mode-activation precedence/reset behavior and "
                       "Peak Shaving behavior on V120005/01.36 are not manufacturer-confirmed."),
        },
        {
            "code": "restoration_order_physically_unverified",
            "category": "unverified_command_semantics",
            "detail": ("The ordered restoration preview (timeout/action, Passive "
                       "setpoints, mode plus AC-regulation candidates) is a "
                       "software plan only; physical order, partial-write "
                       "outcomes and readback confirmation are unverified."),
        },
        {
            "code": "feed_in_limitation_mode_semantics_conflict",
            "category": "missing_firmware_documentation",
            "detail": ("0x1023 enum conflicts across revisions: 2021 0/1/2 "
                       "(disabled/default anti-backflow/average-power), V1.22 "
                       "adds 3 phase-power, V1.41/V1.43 0/1/2/3 (disabled/default/"
                       "total-power/phase-power); manual V13.2 Disable/Three-phase/"
                       "Feed-in Limit labels lack an explicit enum mapping."),
        },
        {
            "code": "feed_in_power_limit_type_range_conflict",
            "category": "missing_firmware_documentation",
            "detail": ("0x1024 is documented as U16 x100 W [0,65535] in 2021/V1.22 "
                       "but I16 x0.1 kW [-32768,32767] in V1.41/V1.43; 0x1023/0x1024 "
                       "are grouped (device ignores either written alone per "
                       "sofar-modbus) and V120005/01.36 write applicability is unverified."),
        },
        {
            "code": "unbalanced_support_effectiveness_unverified",
            "category": "unverified_command_semantics",
            "detail": ("0x1038 is read as 1 enabled on ARI and Labor and the "
                       "Parallel Control=0 prerequisite is satisfied on both, but "
                       "manual V13.2 describes per-phase output-current response "
                       "for local loads/zero-export, not a signed per-phase active-"
                       "power target; phase/CT correlation, effective operation, "
                       "Passive/Peak Shaving retention and the app FAIL cause are unresolved."),
        },
        {
            "code": "pcc_purchase_control_capability_mask_unsupported",
            "category": "missing_firmware_documentation",
            "detail": ("0x106A/0x106B (PCC Purchase Control enable / max purchase "
                       "power) are documented as RW in V1.22 and V1.41/V1.43 and "
                       "a bounded research FC03 read returned [0,0], but the "
                       "config-battery capability mask declares both addresses "
                       "unsupported; write availability and firmware applicability are unverified."),
        },
        {
            "code": "pcc_power_bias_read_only_calibration",
            "category": "missing_firmware_documentation",
            "detail": ("0x1069 PCC Power Bias is a V1.22-only PCC acquisition "
                       "calibration (-300..300 W), absent from V1.41/V1.43, and "
                       "the capability mask declares it unsupported; it stays "
                       "read-only and must not be used to falsify PCC measurements "
                       "or bypass export restrictions."),
        },
        {
            "code": "peak_shaving_parameters_unverified",
            "category": "missing_firmware_documentation",
            "detail": ("Peak Shaving 0x1130/4 thresholds are mask-supported and "
                       "static V120005/V112351 ARM handlers exist, but 2021 names "
                       "conflict with V1.41/V1.43 max grid import/export "
                       "descriptions, immediate P5 sign/fixed limits differ from "
                       "the mode-4 runtime builder, and 0x1134/1 and 0x1135/1 "
                       "are mask-unsupported on both devices and never requested."),
        },
        {
            "code": "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
            "category": "unverified_command_semantics",
            "detail": ("Physical Peak Shaving threshold writes remain "
                       "unavailable pending a separate documented operator "
                       "decision: thresholds persist in redundant NVM and mode 0 "
                       "restoration does not clear them."),
        },
        {
            "code": "peak_shaving_threshold_restoration_not_established",
            "category": "unverified_command_semantics",
            "detail": ("Both sites last showed original 0x1130/4 thresholds "
                       "[0,0,0,0] W, below the documented active range "
                       "[100,65535] W; V120005 rejects either threshold <100 W "
                       "and no documented zero/disable restore operation exists, "
                       "so exact restoration classification is C (not established)."),
        },
        {
            "code": "mode_peak_shaving_behavior_unverified",
            "category": "unverified_command_semantics",
            "detail": ("Mode 4 Peak Shaving is documented as an alternative "
                       "autonomous grid-purchase-limiting algorithm (manual V13.2 "
                       "section 7.3.5); its interaction with delta capacitors, "
                       "Unbalanced Support, existing phase asymmetry and V120005/01.36 "
                       "has not been physically verified."),
        },
        {
            "code": "self_use_deadband_not_externally_configurable",
            "category": "unverified_command_semantics",
            "detail": ("Manual V13.2 section 7.3.1 documents a 100 W PV-vs-load "
                       "power-difference deadband for self-use battery charge/"
                       "discharge; no Modbus register or readback for configuring "
                       "or reading it was found in 2021/V1.22/V1.41/V1.43."),
        },
    ]
    by_code = {item["code"] for item in entries}
    category_map = {
        "bms_charge_permission_unknown": "unverified_battery_permission",
        "bms_charge_permission_denied": "confirmed_electrical_restriction",
        "bms_discharge_permission_unknown": "unverified_battery_permission",
        "bms_discharge_permission_denied": "confirmed_electrical_restriction",
        "dynamic_bms_charge_limit_candidate_unverified": "unverified_battery_permission",
        "dynamic_bms_discharge_limit_candidate_unverified": "unverified_battery_permission",
        "bms_alarm_status_unknown": "missing_diagnostic_documentation",
        "bms_alarm_status_stale": "measurement_not_control_usable",
        "bms_protection_active": "confirmed_electrical_restriction",
        "fault_status_unknown": "missing_diagnostic_documentation",
        "confirmed_fault_active": "confirmed_electrical_restriction",
        "fault_information_stale": "measurement_not_control_usable",
        "control_ownership_not_exclusive": "missing_implementation",
        "watchdog_not_verified": "unverified_command_semantics",
        "restoration_plan_not_ready": "unverified_command_semantics",
    }
    for blocker in readiness.get("blockers") or []:
        code = str(blocker.get("code") or "")
        if not code or code in by_code:
            continue
        category = category_map.get(code)
        if category is None:
            if code.startswith(("required_measurement", "capability", "remote")) or \
                    "stale" in code:
                category = "measurement_not_control_usable"
            else:
                category = "unverified_command_semantics"
        detail = str(blocker.get("detail") or code)
        if code == "bms_alarm_status_unknown":
            detail = ("BMS alarm/protection status is unknown or unresolved. "
                      "Raw 0x9016 word-0 bit 12 / combined bit 28 is set and "
                      "firmware-identified as 'Battery low-temperature charging "
                      "indication' with firmware-default hysteresis only; observed "
                      "+90…+140 W battery charging shows it is not an established "
                      "unconditional charging prohibition, not treated as harmless, "
                      "and runtime thresholds/permission/other bits remain unverified.")
        entries.append({
            "code": code, "category": category, "detail": detail,
            "status": blocker.get("status"),
            "readiness_evidence": blocker.get("evidence") or {},
        })
    return entries


def _actual_records(evidence: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    config = evidence.get("configuration_readback") or {}
    records = {}
    for key, spec in PARAMETER_BY_KEY.items():
        evidence_key = spec["evidence_key"]
        record = config.get(evidence_key)
        if record is None and key == "energy_storage_mode":
            record = config.get("energy_management_mode")
        records[key] = record or {}
    return records


def _actual_int(record: Mapping[str, Any] | None) -> int | None:
    if not isinstance(record, Mapping):
        return None
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _remote_power_engineering(field: str, raw):
    if raw is None:
        return None
    spec = REMOTE_POWER_DISPLAY[field]
    if field == "power_control_flags":
        return int(raw)
    value = raw * spec["scale"]
    return round(float(value), 4)


def _remote_power_original(evidence: Mapping[str, Any]) -> dict[str, int | None]:
    return remote_power_values_from_config(
        evidence.get("configuration_readback") or {})


def _remote_power_observed_at(evidence: Mapping[str, Any],
                              field: str) -> str | None:
    config = evidence.get("configuration_readback") or {}
    record = config.get(REMOTE_POWER_EVIDENCE_KEYS[field])
    return record.get("observed_at") if isinstance(record, Mapping) else None


def _session_original_remote_power(
        session: Mapping[str, Any] | None) -> dict[str, int] | None:
    """Return complete captured remote block when present and valid."""
    if not isinstance(session, Mapping):
        return None
    original = session.get("original") or {}
    values = {field: original.get(field) for field in REMOTE_POWER_KEYS}
    if not all(isinstance(value, int) and not isinstance(value, bool)
               for value in values.values()):
        return None
    ok, _reason = validate_remote_power_values(values)
    return values if ok else None


def _session_uses_extended_schedule(session: Mapping[str, Any]) -> bool:
    if session.get("extended_schedule_used"):
        return True
    original = session.get("original") or {}
    current = session.get("current_verified") or original
    return any(original.get(field) != current.get(field)
               for field in EXTENDED_SCHEDULE_KEYS)


def _session_uses_feed_in_limit(session: Mapping[str, Any]) -> bool:
    if session.get("feed_in_limit_used"):
        return True
    original = session.get("original") or {}
    current = session.get("current_verified") or original
    return any(original.get(field) != current.get(field)
               for field in FEED_IN_LIMIT_KEYS)


def _session_original_feed_in_limit(
        session: Mapping[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(session, Mapping) or not _session_uses_feed_in_limit(session):
        return None
    original = session.get("original") or {}
    values = {field: original.get(field) for field in FEED_IN_LIMIT_KEYS}
    if not all(isinstance(value, int) and not isinstance(value, bool)
               for value in values.values()):
        return None
    ok, _reason = validate_feed_in_limit_values(values)
    return values if ok else None


def _peak_shaving_complete_integer_values(values: Any) -> bool:
    if not isinstance(values, Mapping):
        return False
    return all(
        isinstance(values.get(field), int) and
        not isinstance(values.get(field), bool)
        for field in PEAK_SHAVING_KEYS)


def _session_peak_shaving_class_b(session: Mapping[str, Any] | None) -> bool:
    if not isinstance(session, Mapping):
        return False
    return bool(
        session.get("peak_shaving_persistent_configuration_accepted") and
        str(session.get("peak_restoration_classification") or "").startswith(
            "B_"))


def _device_restoration_destination(device: Any) -> str:
    value = getattr(device, "control_restoration_destination",
                    DEFAULT_CONTROL_RESTORATION_DESTINATION)
    if value not in CONTROL_RESTORATION_DESTINATIONS:
        return DEFAULT_CONTROL_RESTORATION_DESTINATION
    return value


def _session_restoration_destination(
        session: Mapping[str, Any] | None) -> str:
    if isinstance(session, Mapping):
        value = session.get("restoration_destination")
        if value in CONTROL_RESTORATION_DESTINATIONS:
            return value
    return DEFAULT_CONTROL_RESTORATION_DESTINATION


def _session_mode_only_self_use(session: Mapping[str, Any] | None) -> bool:
    return _session_restoration_destination(session) == \
        CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE


def _session_peak_shaving_retention_selected(
        session: Mapping[str, Any] | None) -> bool:
    if not isinstance(session, Mapping):
        return False
    if "peak_shaving_persistent_retention_selected" in session:
        return bool(session.get(
            "peak_shaving_persistent_retention_selected"))
    # Historical sessions did not store the explicit flag; preserve their
    # recorded decision without retroactively changing it.
    return _session_peak_shaving_class_b(session)


def _authorization_selects_peak_persistent_retention(authorization) -> bool:
    if authorization is None:
        return False
    scope = authorization.scope_for(PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH)
    return bool(scope is not None and scope.kind == "peak_shaving_thresholds")


def _peak_shaving_restoration_classification(
        original: Any, *, persistent_accepted: bool,
        explicit_retention_selected: bool) -> str:
    """Resolve A/B/C without changing historical recorded decisions.

    Explicit persistent retention selected in an authorized session under an
    accepted device decision is classification B even when the captured
    original thresholds are themselves within the writable range.  Exact
    restoration (A) remains for valid originals when retention was not
    explicitly selected.
    """
    complete = _peak_shaving_complete_integer_values(original)
    valid = bool(
        complete and peak_shaving_values_in_manufacturer_range(original))
    if persistent_accepted and complete and explicit_retention_selected:
        return "B_persistent_threshold_change_accepted_mode_only_restore"
    if valid:
        return "A_exact_mode_and_thresholds_restorable_if_mode_also_restored"
    if not complete:
        return "C_original_threshold_readback_missing"
    return "C_not_established_observed_original_outside_writable_range"


def _session_uses_peak_shaving_thresholds(
        session: Mapping[str, Any]) -> bool:
    if session.get("peak_shaving_thresholds_used"):
        return True
    original = session.get("original") or {}
    current = session.get("current_verified") or original
    if any(original.get(field) != current.get(field)
           for field in PEAK_SHAVING_KEYS):
        return True
    return any(
        isinstance(item, Mapping) and
        item.get("register_address") == PEAK_SHAVING_ADDRESS and
        item.get("register_width") == PEAK_SHAVING_WIDTH
        for item in session.get("uncertain_physical_writes") or ())


def _session_original_peak_shaving_thresholds(
        session: Mapping[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(session, Mapping) or \
            not _session_uses_peak_shaving_thresholds(session):
        return None
    if _session_peak_shaving_class_b(session):
        # Accepted classification B intentionally retains configured thresholds;
        # no threshold restoration write is included in restore-only grants.
        return None
    original = session.get("original") or {}
    values = {field: original.get(field) for field in PEAK_SHAVING_KEYS}
    if not peak_shaving_values_in_manufacturer_range(values):
        return None
    return values


def _session_uses_remote_on_off(session: Mapping[str, Any]) -> bool:
    if session.get("remote_on_off_used"):
        return True
    original = session.get("original") or {}
    current = session.get("current_verified") or original
    return original.get(REMOTE_ON_OFF_FIELD) != current.get(REMOTE_ON_OFF_FIELD)


def _session_original_remote_on_off(
        session: Mapping[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(session, Mapping) or \
            not _session_uses_remote_on_off(session):
        return None
    original = session.get("original") or {}
    value = original.get(REMOTE_ON_OFF_FIELD)
    ok, _reason = validate_remote_on_off_value(value)
    return {REMOTE_ON_OFF_FIELD: int(value)} if ok else None


def _session_uses_unbalanced(session: Mapping[str, Any]) -> bool:
    explicit = session.get("unbalanced_support_used")
    if explicit:
        return True
    original = session.get("original") or {}
    current = session.get("current_verified") or original
    if original.get("unbalanced_support") != current.get("unbalanced_support"):
        return True
    return any(
        isinstance(item, Mapping) and
        item.get("register_address") == COMMAND_REGISTER_ADDRESS
        for item in session.get("uncertain_physical_writes") or ())


def _session_restoration_exact(session: Mapping[str, Any]) -> dict[str, int]:
    """Exact original restoration binding; remote/feed-in blocks only if captured."""
    original = session.get("original") or {}
    fields = (PASSIVE_EXTENDED_FIELDS if _session_uses_extended_schedule(session)
              else PASSIVE_SCHEDULE_FIELDS)
    exact = {
        key: original.get(key)
        for key in ("energy_storage_mode", *fields)}
    if _session_mode_only_self_use(session):
        # The destination is Self-use (0) mode-only. The captured schedule
        # values remain bound as immutable session evidence; the restore-only
        # authorization binds target mode 0.
        exact["energy_storage_mode"] = 0
    if _session_uses_unbalanced(session):
        exact["unbalanced_support"] = original.get("unbalanced_support")
    remote = _session_original_remote_power(session)
    if remote is not None:
        exact.update(remote)
    feed_in = _session_original_feed_in_limit(session)
    if feed_in is not None:
        exact.update(feed_in)
    peak = _session_original_peak_shaving_thresholds(session)
    if peak is not None:
        exact.update(peak)
    remote_on_off = _session_original_remote_on_off(session)
    if remote_on_off is not None:
        exact.update(remote_on_off)
    return exact


def _restoration_step_kinds(original: Mapping[str, Any],
                            current: Mapping[str, Any], *,
                            peak_class_b_restore: bool = False,
                            restoration_destination: str = (
                                CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL)
                            ) -> list[str]:
    """Ordered restoration step kinds including a required temporary Passive step.

    A schedule write requires verified Passive mode. If a session was switched
    back to Self-use while the non-original schedule remained, restoration
    therefore needs an explicit temporary Passive write before restoring the
    schedule block and finally the captured original mode. For
    mode_only_self_use the core destination is only mode 0: no schedule or
    timeout step is planned.
    """
    kinds: list[str] = []
    if any(original.get(field) != current.get(field)
           for field in REMOTE_POWER_KEYS):
        kinds.append("remote_power_block")
    if any(original.get(field) != current.get(field)
           for field in FEED_IN_LIMIT_KEYS):
        kinds.append("feed_in_limit")
    if original.get(REMOTE_ON_OFF_FIELD) != current.get(REMOTE_ON_OFF_FIELD):
        kinds.append("remote_on_off")
    if restoration_destination == \
            CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE:
        if current.get("energy_storage_mode") != 0:
            kinds.append("operating_mode")
    else:
        schedule_changed = any(
            original.get(field) != current.get(field)
            for field in PASSIVE_EXTENDED_FIELDS)
        original_mode = original.get("energy_storage_mode")
        current_mode = current.get("energy_storage_mode")
        mode_changed = original_mode != current_mode
        if schedule_changed:
            if current_mode != 3:
                if original_mode == 3:
                    # Restoring the original Passive mode itself satisfies the
                    # schedule prerequisite; the schedule then needs no further mode step.
                    kinds.append("operating_mode")
                    kinds.append("passive_schedule")
                else:
                    kinds.append("operating_mode_temporary_passive")
                    kinds.append("passive_schedule")
                    kinds.append("operating_mode")
            else:
                kinds.append("passive_schedule")
                if mode_changed:
                    kinds.append("operating_mode")
        elif mode_changed:
            kinds.append("operating_mode")
    if (not peak_class_b_restore and
            any(original.get(field) != current.get(field)
                for field in PEAK_SHAVING_KEYS)):
        # Exact threshold restoration (classification A) is ordered after any
        # mode restoration. Classification B intentionally retains thresholds.
        kinds.append("peak_shaving_thresholds")
    if original.get("unbalanced_support") != current.get("unbalanced_support"):
        kinds.append("unbalanced_support")
    return kinds


def _effective_feed_in_limit_bounds(
        limits: Mapping[str, int] | None = None) -> dict[str, list[int]]:
    """Effective reviewed bounds, preserving the EMS research grid cap."""
    max_feed_w = FEED_IN_LIMIT_MAX_BOUNDS["feed_in_power_limit_w"][1]
    if isinstance(limits, Mapping):
        max_grid = max(int(limits.get("max_grid_import_w", 0)),
                       int(limits.get("max_grid_export_w", 0)))
        max_feed_w = min(max_feed_w, max(0, (max_grid // 100) * 100))
    return {
        "feed_in_limitation_mode": list(
            FEED_IN_LIMIT_MAX_BOUNDS["feed_in_limitation_mode"]),
        "feed_in_power_limit_w": [0, max_feed_w],
    }


def _feed_in_limit_scope_bounds(
        authorization,
        limits: Mapping[str, int] | None = None
        ) -> tuple[dict[str, list[int]], str]:
    if authorization is not None:
        scope = authorization.scope_for(FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH)
        if scope is not None and scope.kind == "feed_in_limit":
            return ({field: list(bounds)
                     for field, bounds in scope.bounds_dict.items()},
                    "active_authorization_scope")
    return (_effective_feed_in_limit_bounds(limits),
            "reviewed_documentary_and_ems_research_bounds")


def _public_feed_in_limit_control(
        evidence: Mapping[str, Any], session: Mapping[str, Any] | None,
        authorization, proposed_values: Mapping[str, Any] | None = None,
        capabilities: Mapping[str, Any] | None = None,
        *, limits: Mapping[str, int] | None = None
) -> dict[str, Any]:
    actual = feed_in_limit_values_from_config(
        evidence.get("configuration_readback") or {})
    original = (dict(session.get("original") or {}) if session else dict(actual))
    current = ((session.get("current_verified") or original)
               if session else original)
    proposed = (dict(proposed_values or {}) if proposed_values is not None
                else dict(original if session else actual))
    bounds, bounds_source = _feed_in_limit_scope_bounds(authorization, limits)
    scope = (authorization.scope_for(FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH)
             if authorization is not None else None)
    available = bool(scope is not None and scope.kind == "feed_in_limit")
    complete = all(isinstance(actual.get(field), int)
                   for field in FEED_IN_LIMIT_KEYS)
    capability_command = next(
        (item for item in (capabilities or {}).get("commands") or ()
         if item.get("id") == "feed_in_limit"), None) or {}
    capability_function = next(
        (item for item in (capabilities or {}).get("functions") or ()
         if item.get("id") == "feed_in_limit"), None) or {}
    feed_in_capability_dimensions = {
        "software_implemented": bool(capability_command.get(
            "software_implemented", capability_command.get("implemented", False))),
        "gateway_capability_available": capability_command.get(
            "gateway_capability_available"),
        "gateway_capability_status": capability_command.get(
            "gateway_capability_status"),
        "gateway_capability_reason": capability_command.get(
            "gateway_capability_reason"),
        "gateway_capability_observed_at": capability_command.get(
            "gateway_capability_observed_at"),
        "operating_mode_applicability_verified": bool(
            capability_function.get("operating_mode_applicability_verified")),
        "operating_mode_applicability": capability_function.get(
            "current_mode_applicability"),
        "physical_commissioning_completed": bool(capability_command.get(
            "physical_commissioning_completed")),
        "physical_command_verified": bool(capability_command.get(
            "physical_command_verified")),
        "restoration_verified": bool(capability_command.get(
            "restoration_verified")),
        "physical_commissioning_status": capability_command.get(
            "physical_commissioning_status"),
        "active_authorization_available": available,
        "operating_mode_qualification": capability_function.get(
            "operating_mode_qualification"),
        "operating_mode_qualifications": capability_function.get(
            "operating_mode_qualifications") or {},
    }
    return {
        "register_address": FEED_IN_LIMIT_ADDRESS,
        "register_hex": "0x1023",
        "width": FEED_IN_LIMIT_WIDTH,
        "registers": "0x1023-0x1024",
        "fields": list(FEED_IN_LIMIT_KEYS),
        "actual": actual,
        "original": {field: original.get(field) for field in FEED_IN_LIMIT_KEYS},
        "current_verified": {field: current.get(field)
                             for field in FEED_IN_LIMIT_KEYS},
        "proposed": {field: proposed.get(field) for field in FEED_IN_LIMIT_KEYS},
        "bounds": bounds,
        "field_bounds_source": bounds_source,
        "authorized_bounds": ({field: list(bounds)
                               for field, bounds in scope.bounds_dict.items()}
                              if available else None),
        "available": available,
        "physical_readback_complete": complete,
        "mode_choices": [
            {"value": 0, "label": "0 · Disabled (all revisions)"},
            {"value": 1, "label": "1 · Default feed-in / anti-backflow (all revisions)"},
        ],
        "power_scale_w": 100,
        "power_step_w": 100,
        **feed_in_capability_dimensions,
        "status": ("implemented_ready_for_supervised_commissioning"
                   if available else
                   ("gateway_support_unavailable"
                    if feed_in_capability_dimensions[
                        "gateway_capability_available"] is False else
                    "unavailable_without_explicit_feed_in_limit_scope")),
        "semantics_note": (
            "0x1023/2 atomic block. Only reviewed modes 0 (disabled) and 1 "
            "(default feed-in/anti-backflow) are available; unresolved modes "
            "2/3 are not exposed. Power restricted to non-negative multiples "
            "of 100 W with raw 0..32767 so U16 x100 W and I16 x0.1 kW are "
            "identical. Grid-code profile/protections are never modified."),
        "physical_executable": False,
        "note": (
            "Physically command/readback/restore verified on ARI "
            "V120005/01.36 Self-use and in explicitly qualified ARI Passive "
            "mode; Passive electrical effectiveness is unverified and this is "
            "not proven curtailment. Evidence is not inherited by other "
            "devices or firmware versions. Requires deployed gateway support, "
            "explicit feed_in_limit authorization scope, a verified applicable "
            "mode for this exact device/firmware and exact original two-word "
            "restoration."
            if feed_in_capability_dimensions.get(
                "physical_command_verified") else
            "Supervised control ready; no ARI-specific physical commissioning "
            "evidence is inherited. Requires deployed gateway support, "
            "commissioned feed_in_limit function, explicit authorization scope, "
            "a verified applicable mode for this device/firmware and exact "
            "original two-word restoration."),
    }


def _peak_shaving_scope_bounds(authorization
                                ) -> tuple[dict[str, list[int]], str]:
    if authorization is not None:
        scope = authorization.scope_for(PEAK_SHAVING_ADDRESS,
                                        PEAK_SHAVING_WIDTH)
        if scope is not None and scope.kind == "peak_shaving_thresholds":
            return ({field: list(bounds)
                     for field, bounds in scope.bounds_dict.items()},
                    "active_authorization_scope")
    return ({field: list(bounds)
             for field, bounds in PEAK_SHAVING_MAX_BOUNDS.items()},
            "reviewed_manufacturer_safe_bounds")


def _public_peak_shaving_control(
        evidence: Mapping[str, Any], session: Mapping[str, Any] | None,
        authorization, proposed_values: Mapping[str, Any] | None = None,
        capabilities: Mapping[str, Any] | None = None,
        *, physical_writes_enabled: bool = False,
        current_mode: int | None = None,
        persistent_configuration_accepted: bool = False,
        decision_reference: str | None = None,
) -> dict[str, Any]:
    config = evidence.get("configuration_readback") or {}
    actual = peak_shaving_values_from_config(config)
    original = (dict(session.get("original") or {}) if session else
                dict(actual))
    current = ((session.get("current_verified") or original)
               if session else original)
    proposed = (dict(proposed_values or {}) if proposed_values is not None
                else dict(original if session else actual))
    bounds, bounds_source = _peak_shaving_scope_bounds(authorization)
    scope = (authorization.scope_for(PEAK_SHAVING_ADDRESS,
                                     PEAK_SHAVING_WIDTH)
             if authorization is not None else None)
    available = bool(
        scope is not None and scope.kind == "peak_shaving_thresholds")
    capability_command = next(
        (item for item in (capabilities or {}).get("commands") or ()
         if item.get("id") == PEAK_SHAVING_COMMAND_ID), None) or {}
    capability_function = next(
        (item for item in (capabilities or {}).get("functions") or ()
         if item.get("id") == "peak_shaving_thresholds"), None) or {}
    gateway_available = capability_command.get("gateway_capability_available")
    gateway_status = capability_command.get("gateway_capability_status")
    gateway_reason = capability_command.get("gateway_capability_reason")
    software_implemented = bool(capability_command.get(
        "software_implemented", capability_command.get("implemented", False)))
    commissioned = bool(capability_command.get(
        "physical_commissioning_completed"))
    fields = []
    for index, field in enumerate(PEAK_SHAVING_KEYS):
        record = config.get(field)
        record = record if isinstance(record, Mapping) else {}
        semantics = PEAK_SHAVING_FIELD_SEMANTICS.get(field, {})
        fields.append({
            "key": field,
            "label": f"{semantics.get('short_label', f'Threshold {index + 1}')} "
                     f"(0x{PEAK_SHAVING_ADDRESS + index * 2:04X}/2)",
            "short_label": semantics.get("short_label"),
            "semantic": dict(semantics),
            "register": f"0x{PEAK_SHAVING_ADDRESS + index * 2:04X}/2",
            "address": PEAK_SHAVING_ADDRESS + index * 2,
            "width": 2,
            "data_type": "U32",
            "unit": "W",
            "word_order": "high_word_first",
            "actual": actual.get(field),
            "actual_raw_words": record.get("raw_words"),
            "actual_observed_at": record.get("observed_at"),
            "original": original.get(field),
            "current_verified": current.get(field),
            "proposed": proposed.get(field),
            "bounds": bounds.get(field, list(PEAK_SHAVING_MAX_BOUNDS[field])),
        })
    complete = all(isinstance(actual.get(field), int)
                   for field in PEAK_SHAVING_KEYS)
    original_complete = _peak_shaving_complete_integer_values(original)
    original_valid = bool(
        original_complete and
        peak_shaving_values_in_manufacturer_range(original))
    if isinstance(session, Mapping):
        retention_selected = _session_peak_shaving_retention_selected(session)
        class_b_restore = _session_peak_shaving_class_b(session)
    else:
        retention_selected = bool(persistent_configuration_accepted and
                                  original_complete)
        class_b_restore = bool(persistent_configuration_accepted and
                               original_complete)
    restoration_classification = _peak_shaving_restoration_classification(
        original, persistent_accepted=bool(persistent_configuration_accepted),
        explicit_retention_selected=retention_selected)
    if isinstance(session, Mapping):
        recorded = str(session.get("peak_restoration_classification") or "")
        if recorded:
            restoration_classification = recorded
            class_b_restore = recorded.startswith("B_")
    if class_b_restore:
        exact_restoration_possible = False
        restoration_note = (
            "Documented operator decision "
            f"({decision_reference or 'accepted'}) accepts persistent Peak "
            "Shaving threshold configuration under classification B: restoration "
            "restores the captured original operating mode only and intentionally "
            "retains the configured thresholds. Original captured thresholds "
            + ", ".join(f"{field}={original.get(field)}"
                        for field in PEAK_SHAVING_KEYS)
            + " W are preserved in session and audit history; exact threshold "
              "restoration is not performed/claimed and no threshold write is "
              "performed during mode restoration.")
    elif original_valid:
        exact_restoration_possible = True
        restoration_note = (
            "Captured original thresholds are within the documented writable "
            "range; exact restoration also requires restoring the original "
            "operating mode and mode/threshold ordering, with physical "
            "threshold writes still gated by a documented operator decision.")
    elif not original_complete:
        exact_restoration_possible = False
        restoration_note = (
            "Original thresholds were not captured from persisted readback; "
            "no restoration value is fabricated.")
    else:
        exact_restoration_possible = False
        restoration_note = (
            "Observed original thresholds "
            + ", ".join(f"{field}={original.get(field)}" for field in PEAK_SHAVING_KEYS)
            + " W are outside the documented manufacturer-safe writable range "
            f"[{PEAK_SHAVING_MIN_W}, {PEAK_SHAVING_MAX_W}] W. V120005 rejects "
            "values <100 W; mode 0 restoration clears only runtime P4/P5 and "
            "does not clear NVM thresholds, so exact restoration is not "
            "established.")
    physical_available = bool(
        physical_writes_enabled and available and software_implemented and
        commissioned and gateway_available is True)
    if not physical_writes_enabled:
        unavailable_reason = (
            "Physical Peak Shaving threshold writes are unavailable pending a "
            "separate documented operator decision (persistent NVM config; "
            "exact restoration of observed original 0/0 is not established).")
    elif not software_implemented:
        unavailable_reason = "Peak Shaving threshold command is not implemented."
    elif not commissioned:
        unavailable_reason = "Peak Shaving threshold command is not physically commissioned for this device."
    elif gateway_available is not True:
        unavailable_reason = (
            "Gateway support unavailable: " +
            str(gateway_reason or gateway_status or
                "deployed gateway lacks exact 0x1130/4 rule"))
    elif not available:
        unavailable_reason = (
            "No active explicit peak_shaving_thresholds 0x1130/4 authorization scope.")
    else:
        unavailable_reason = None
    return {
        "register_address": PEAK_SHAVING_ADDRESS,
        "register_hex": "0x1130",
        "width": PEAK_SHAVING_WIDTH,
        "registers": "0x1130-0x1133",
        "fields": fields,
        "field_keys": list(PEAK_SHAVING_KEYS),
        "actual": actual,
        "original": {field: original.get(field) for field in PEAK_SHAVING_KEYS},
        "current_verified": {field: current.get(field)
                             for field in PEAK_SHAVING_KEYS},
        "proposed": {field: proposed.get(field)
                     for field in PEAK_SHAVING_KEYS},
        "bounds": bounds,
        "bounds_source": bounds_source,
        "authorized_bounds": ({field: list(bounds)
                               for field, bounds in scope.bounds_dict.items()}
                              if available else None),
        "visible_min_w": PEAK_SHAVING_MIN_W,
        "visible_max_w": PEAK_SHAVING_MAX_W,
        "manufacturer_safe_range_note": (
            "Validated range 100..65535 W per threshold from V1.41/V1.43. "
            "Internal firmware comparison accepts up to 655000 W, which is not "
            "a manufacturer-safe UI/write bound."),
        "direction_sign_note": (
            "Direction reconciled from firmware/documents: Threshold 1 "
            "(0x1130/2) is the grid import/purchase (buy) limit and triggers "
            "battery discharge when import exceeds it; Threshold 2 (0x1132/2) "
            "is the grid export/sell limit and triggers battery charge when "
            "export exceeds it. 2021 Peak_Shaving_Discharge_Threshold / "
            "Charge_Threshold names describe those battery actions; "
            "V1.41/V1.43 max grid import/export and HYD manual V13.2 section "
            "7.3.5 maximum purchase power agree on grid direction. Actual "
            "electrical transient timing/response remains supervised-test "
            "subject."),
        "persistence_note": (
            "Thresholds persist in redundant NVM (0xB30 and 0x2B30). Mode 0 "
            "restoration clears runtime P4/P5 only and does not clear stored "
            "thresholds. Immediate handler frame uses P5=+threshold1 and fixed "
            "+/-10/15/20 kW limits; runtime mode 4 uses P5=-threshold1 and "
            "model-scaled Pmax."),
        "mode_threshold_ordering_note": (
            "Configure thresholds in verified Self-use (mode 0) before "
            "entering Peak Shaving (mode 4). Do not write 0x1130/4 while mode 4 "
            "is active. ARI observed/persisted thresholds are 100/100 W with "
            "accepted classification-B persistence and retain configured "
            "thresholds on mode-only restore; Labor observed 0/0 W is not "
            "exactly restorable and threshold writes remain unavailable "
            "pending a separate operator decision."),
        "current_mode": current_mode,
        "physical_readback_complete": complete,
        "original_snapshot_complete": original_complete,
        "software_implemented": software_implemented,
        "gateway_capability_available": gateway_available,
        "gateway_capability_status": gateway_status,
        "gateway_capability_reason": gateway_reason,
        "gateway_capability_observed_at": capability_command.get(
            "gateway_capability_observed_at"),
        "operating_mode_applicability_verified": bool(
            capability_function.get("operating_mode_applicability_verified")),
        "operating_mode_applicability": capability_function.get(
            "current_mode_applicability"),
        "physical_commissioning_completed": commissioned,
        "physical_command_verified": bool(capability_command.get(
            "physical_command_verified")),
        "restoration_verified": bool(capability_command.get(
            "restoration_verified")),
        "available": available,
        "active_authorization_available": available,
        "physical_threshold_writes_available": physical_available,
        "physical_threshold_writes_enabled_by_operator_decision": bool(
            physical_writes_enabled),
        "persistent_configuration_accepted": bool(
            persistent_configuration_accepted),
        "persistent_configuration_decision_reference": decision_reference,
        "restoration_classification": restoration_classification,
        "persistent_retention_selected": bool(
            retention_selected or class_b_restore),
        "restoration_scope": (
            "original_operating_mode_only_persistent_thresholds_retained"
            if class_b_restore else
            "original_operating_mode_and_thresholds"),
        "persistent_thresholds_retained_on_restore": bool(class_b_restore),
        "threshold_write_unavailable_reason": unavailable_reason,
        "restoration": {
            "classification": restoration_classification,
            "exact_restoration_possible": exact_restoration_possible,
            "note": restoration_note,
            "original": {field: original.get(field)
                         for field in PEAK_SHAVING_KEYS},
            "configured": {field: current.get(field)
                           for field in PEAK_SHAVING_KEYS},
            "mode_restore_exact": True,
            "threshold_restore_exact": bool(original_valid),
            "mode_only_restore": bool(class_b_restore),
            "retains_configured_thresholds": bool(class_b_restore),
            "persistent_configuration_accepted": bool(
                persistent_configuration_accepted),
            "decision_reference": decision_reference,
            "mode_restore_does_not_clear_thresholds": True,
            "ordered_after_mode_restore": not bool(class_b_restore),
        },
        "physical_executable": False,
        "status": (
            "implemented_ready_for_supervised_commissioning"
            if physical_available else
            ("unavailable_pending_operator_decision"
             if not physical_writes_enabled else "unavailable")),
        "note": (
            "Peak Shaving mode 4 selection/restoration and exact atomic "
            "0x1130/4 threshold group implemented. ARI 2026-12-30 Passive-3 "
            "to Peak-4 set/readback/restore was physically verified with "
            "thresholds and Passive schedule unchanged; actual Peak Shaving "
            "electrical response remains untested. Persisted thresholds are "
            "100/100 W on ARI with accepted classification-B persistence and "
            "0/0 W on Labor where exact restoration is not established and "
            "threshold writes remain unavailable pending a separate operator "
            "decision. 0x1134/0x1135 remain mask-unsupported and are never "
            "exposed."),
    }


def _remote_on_off_scope_bounds(authorization) -> tuple[list[int], str]:
    if authorization is not None:
        scope = authorization.scope_for(REMOTE_ON_OFF_ADDRESS,
                                        REMOTE_ON_OFF_WIDTH)
        if scope is not None and scope.kind == "remote_on_off":
            return list(scope.allowed_values), "active_authorization_scope"
    return list(REMOTE_ON_OFF_ALLOWED_VALUES), "reviewed_documentary_bounds"


def _public_remote_on_off_control(
        evidence: Mapping[str, Any], session: Mapping[str, Any] | None,
        authorization, proposed_values: Mapping[str, Any] | None = None,
        capabilities: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    config = evidence.get("configuration_readback") or {}
    actual = remote_on_off_value_from_config(config)
    record = config.get(REMOTE_ON_OFF_FIELD)
    if record is None:
        record = config.get("remote_on_off_control")
    actual_observed_at = (record.get("observed_at")
                          if isinstance(record, Mapping) else None)
    actual_raw_words = (record.get("raw_words")
                        if isinstance(record, Mapping) else None)
    original = (dict(session.get("original") or {}) if session else
                {REMOTE_ON_OFF_FIELD: actual})
    current = ((session.get("current_verified") or original)
               if session else original)
    proposed = (dict(proposed_values or {}) if proposed_values is not None
                else dict(original if session else
                          {REMOTE_ON_OFF_FIELD: actual}))
    bounds, bounds_source = _remote_on_off_scope_bounds(authorization)
    scope = (authorization.scope_for(REMOTE_ON_OFF_ADDRESS,
                                     REMOTE_ON_OFF_WIDTH)
             if authorization is not None else None)
    available = bool(scope is not None and scope.kind == "remote_on_off")
    capability_command = next(
        (item for item in (capabilities or {}).get("commands") or ()
         if item.get("id") == "remote_on_off"), None) or {}
    capability_function = next(
        (item for item in (capabilities or {}).get("functions") or ()
         if item.get("id") == "remote_on_off"), None) or {}
    commissioned = bool(capability_command.get(
        "physical_commissioning_completed"))
    physical_verified = bool(capability_command.get(
        "physical_command_verified"))
    return {
        "register_address": REMOTE_ON_OFF_ADDRESS,
        "register_hex": "0x1104",
        "width": REMOTE_ON_OFF_WIDTH,
        "fields": [REMOTE_ON_OFF_FIELD],
        "actual": actual,
        "actual_raw_words": (list(actual_raw_words)
                             if isinstance(actual_raw_words, (list, tuple))
                             else None),
        "actual_observed_at": actual_observed_at,
        "original": {REMOTE_ON_OFF_FIELD:
                     original.get(REMOTE_ON_OFF_FIELD)},
        "current_verified": {REMOTE_ON_OFF_FIELD:
                             current.get(REMOTE_ON_OFF_FIELD)},
        "proposed": {REMOTE_ON_OFF_FIELD:
                     proposed.get(REMOTE_ON_OFF_FIELD)},
        "bounds": bounds,
        "bounds_source": bounds_source,
        "authorized_bounds": bounds if available else None,
        "available": available,
        "physical_readback_complete": isinstance(actual, int),
        "value_choices": [
            {"value": 0, "label": "0 · Power off (operational stop only)"},
            {"value": 1, "label": "1 · Power on"},
        ],
        "software_implemented": bool(capability_command.get(
            "software_implemented", capability_command.get("implemented", False))),
        "gateway_capability_available": capability_command.get(
            "gateway_capability_available"),
        "gateway_capability_status": capability_command.get(
            "gateway_capability_status"),
        "gateway_capability_reason": capability_command.get(
            "gateway_capability_reason"),
        "gateway_capability_observed_at": capability_command.get(
            "gateway_capability_observed_at"),
        "operating_mode_applicability_verified": bool(
            capability_function.get("operating_mode_applicability_verified")),
        "operating_mode_applicability": capability_function.get(
            "current_mode_applicability"),
        "physical_commissioning_completed": commissioned,
        "physical_command_verified": physical_verified,
        "restoration_verified": bool(capability_command.get(
            "restoration_verified")),
        "physical_commissioning_status": capability_command.get(
            "physical_commissioning_status"),
        "active_authorization_available": available,
        "status": ("physically_commissioned"
                   if available and physical_verified else
                   "implemented_ready_for_supervised_commissioning"
                   if available and commissioned else
                   "implemented_ready_for_supervised_commissioning"
                   if available else
                   ("gateway_support_unavailable"
                    if capability_command.get("gateway_capability_available")
                    is False else
                    "unavailable_without_explicit_remote_on_off_scope")),
        "semantics_note": (
            "Single-word U16 0x1104: 0 power off, 1 power on. V1.22 prints "
            "write address 0x10A5 (apparent typo vs readable 0x1104). This is "
            "an operational stop/start control, not electrical isolation or a "
            "protection setting. On ARI V120005/01.36 Self-use, FC16 "
            "acceptance, immediate FC03 readback and exact restoration are "
            "verified; expected fault 162 RemoteShutdown appears only during "
            "the intentional stopped interval and clears after restore. Other "
            "active/unmapped faults continue to block, and Passive/other modes "
            "remain unverified."),
        "physical_executable": False,
        "note": ("Physically command/readback verified and restored on ARI "
                 "V120005/01.36 Self-use (session "
                 "90fd69d8-8db6-4225-b5bb-5f31e8318bfa); expected fault 162 "
                 "RemoteShutdown cleared after exact 0→1 restore. This ARI "
                 "evidence is not inherited by other devices or firmware "
                 "versions. Still requires exact deployed gateway rule, "
                 "explicit remote_on_off opt-in scope, verified Self-use mode, "
                 "full protections and exact original value restoration; never "
                 "electrical isolation."
                 if physical_verified else
                 "Commissioned for supervised control on this device without "
                 "inherited ARI physical evidence. Requires exact deployed "
                 "gateway rule, explicit remote_on_off opt-in scope, verified "
                 "Self-use mode, full protections, immediate readback and exact "
                 "original value restoration; never electrical isolation."
                 if commissioned else
                 "Not commissioned; kept in the collapsed Commissioning "
                 "section. Requires exact deployed gateway rule, explicit "
                 "remote_on_off opt-in scope, verified Self-use mode and exact "
                 "original value restoration."),
    }


def _remote_power_scope_bounds(authorization) -> tuple[dict[str, list[int]], str]:
    if authorization is not None:
        scope = authorization.scope_for(
            REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH)
        if scope is not None and scope.kind == "remote_power_block":
            return ({field: list(bounds)
                     for field, bounds in scope.bounds_dict.items()},
                    "active_authorization_scope")
    return ({field: list(bounds)
             for field, bounds in REMOTE_POWER_MAX_BOUNDS.items()},
            "reviewed_documentary_bounds")


def _public_remote_power_control(evidence: Mapping[str, Any],
                                 session: Mapping[str, Any] | None,
                                 authorization,
                                 proposed_values: Mapping[str, Any] | None = None
                                 ) -> dict[str, Any]:
    actual = _remote_power_original(evidence)
    original = (dict(session.get("original") or {}) if session else
                dict(actual))
    current = ((session.get("current_verified") or original)
               if session else original)
    proposed = (dict(proposed_values or {}) if proposed_values is not None
                else dict(original if session else actual))
    bounds, bounds_source = _remote_power_scope_bounds(authorization)
    fields = []
    for field in REMOTE_POWER_KEYS:
        spec = REMOTE_POWER_DISPLAY[field]
        fields.append({
            "key": field,
            "label": spec["label"],
            "unit": spec["unit"],
            "scale": spec["scale"],
            "signed": spec["signed"],
            "detail": spec["detail"],
            "actual_raw": actual.get(field),
            "actual_value": _remote_power_engineering(field, actual.get(field)),
            "observed_at": _remote_power_observed_at(evidence, field),
            "original_raw": original.get(field),
            "current_verified_raw": current.get(field),
            "proposed_raw": proposed.get(field),
            "proposed_value": _remote_power_engineering(field, proposed.get(field)),
            "bounds_raw": bounds.get(field),
        })
    complete = all(isinstance(actual.get(field), int) for field in REMOTE_POWER_KEYS)
    original_complete = all(isinstance(original.get(field), int)
                            for field in REMOTE_POWER_KEYS)
    return {
        "register_address": REMOTE_POWER_BLOCK_ADDRESS,
        "register_hex": "0x1105",
        "width": REMOTE_POWER_BLOCK_WIDTH,
        "registers": "0x1105-0x1109",
        "fields": fields,
        "field_bounds_source": bounds_source,
        "authorization_bounds": (
            {field: list(b) for field, b in authorization.scope_for(
                REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH).bounds_dict.items()}
            if authorization is not None and authorization.scope_for(
                REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH) is not None
            else None),
        "physical_readback_complete": complete,
        "original_snapshot_complete": original_complete,
        "mode_dependency_note": (
            "Documentation describes 0x1105-0x110B as an independent real-time "
            "control block gated by 0x1105 flags. Applicability is resolved per "
            "exact device/firmware verified mode: ARI Passive mode-3 "
            "power-factor is physically verified; Q/active limits in Passive "
            "and all Labor Passive combinations remain fail-closed."),
        "flags_contract": (
            "bit0 active output/input percentage limits; bit1 reactive enable; "
            "bit2 reactive mode 0=Q target / 1=PF target; higher bits not written"),
        "write_scope": "one atomic contiguous FC16 0x1105/5 block, exact original restore",
        "physical_executable": False,
        "note": (
            "0x110A/0x110B are read-only/out of scope. The five-word block covers "
            "enable flags, export/import limits, reactive-Q and PF targets; "
            "5-word V120005/01.36 acceptance requires supervised commissioning."),
    }


def _public_parameter(runtime, spec, record, proposed, active_session):
    value = _actual_int(record)
    raw_words = record.get("raw_words") if isinstance(record, Mapping) else None
    result = {
        "key": spec["key"],
        "label": spec["label"],
        "register": spec["register"],
        "address_hex": f"0x{spec['address']:04X}",
        "address": spec["address"],
        "width": spec["width"],
        "data_type": spec["data_type"],
        "unit": spec["unit"],
        "sign_convention": spec["sign_convention"],
        "documented_range": spec["documented_range"],
        "range_evidence": spec["range_evidence"],
        "evidence_source": spec["evidence_source"],
        "proposal_editable": bool(spec["proposal_editable"]),
        "proposal_kind": spec["proposal_kind"],
        "choices": spec.get("choices"),
        "actual_physical_value": value,
        "actual_raw_words": list(raw_words) if isinstance(raw_words, (list, tuple)) else None,
        "actual_raw_hex": _raw_hex(raw_words),
        "actual_observed_at": record.get("observed_at"),
        "actual_source": record.get("kind"),
        "actual_semantic_status": record.get("semantic_status"),
        "actual_sign_status": record.get("sign_status"),
        "proposed_value": proposed,
        "latest_verified_readback": {
            "value": value,
            "raw_words": list(raw_words) if isinstance(raw_words, (list, tuple)) else None,
            "raw_hex": _raw_hex(raw_words),
            "observed_at": record.get("observed_at"),
            "source": record.get("kind"),
            "block": record.get("block"),
            "semantic_status": record.get("semantic_status"),
            "freshness_note": "latest persisted physical FC03 readback; not proof of a pending command",
        },
        "command_availability": {
            "physical_executable": False,
            "review_available": bool(active_session),
            "proposal_editable": bool(spec["proposal_editable"]),
            "status": "restricted_preparation_only" if spec["proposal_editable"] else "read_only",
            "category": ("operating_mode_selection" if spec["key"] == "energy_storage_mode"
                         else "passive_scheduling"),
            "reasons": [spec["restriction"]],
        },
        "restriction": spec["restriction"],
        "read_only": not spec["proposal_editable"],
    }
    if spec["proposal_editable"]:
        low, high = _proposal_bounds(
            spec, _theme_limit_values(getattr(runtime, "ems_config", None)))
        result["proposal_bounds"] = {"min": low, "max": high}
    return result


def _proposal_bounds(spec: Mapping[str, Any], limits: Mapping[str, int]) -> tuple[int, int]:
    key = spec["key"]
    if key == "energy_storage_mode":
        return 0, 4
    if key == "timeout_s":
        return 0, 65535
    if key == "timeout_action":
        return 0, 1
    if key in REVIEWED_SCHEDULE_BOUNDS:
        return _schedule_bounds(limits)[key]
    if key in EXTENDED_SCHEDULE_KEYS:
        return _extended_schedule_bounds(limits)[key]
    return spec["documented_range"]["min"], spec["documented_range"]["max"]


def _ac_records(evidence: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    config = evidence.get("configuration_readback") or {}
    result = {}
    for key, spec in AC_REGULATION_BY_KEY.items():
        evidence_key = spec.get("evidence_key")
        result[key] = (config.get(evidence_key) if evidence_key else None) or {}
    return result


def _command_readiness(restrictions: list[dict[str, Any]],
                       session: Mapping[str, Any] | None = None,
                       records: Mapping[str, Any] | None = None,
                       ac_records: Mapping[str, Any] | None = None
                       ) -> list[dict[str, Any]]:
    by_code = {item["code"]: item for item in restrictions}
    common_categories = {
        "confirmed_electrical_restriction", "unverified_battery_permission",
        "missing_diagnostic_documentation", "measurement_not_control_usable",
    }
    common_codes: list[str] = []
    for item in restrictions:
        code = item["code"]
        if code == "restoration_plan_not_ready":
            continue
        if item.get("category") in common_categories:
            common_codes.append(code)
    for code in ("control_ownership_not_exclusive",
                 "physical_command_gateway_not_deployed",
                 "interactive_transport_execution_not_implemented",
                 "operator_authorization_not_granted",
                 "register_endurance_unverified"):
        if code in by_code and code not in common_codes:
            common_codes.append(code)

    definitions = (
        {
            "category": "operating_mode_selection",
            "label": "Operating-mode selection",
            "registers": ["0x1110/1"],
            "specific_codes": [
                "mode_write_function_code_and_transition_semantics_unverified",
                "passive_retains_phase_regulation_unverified",
                "mode_peak_shaving_behavior_unverified",
                "peak_shaving_threshold_restoration_not_established",
                "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
                "restoration_order_physically_unverified",
                "independent_emoni_validation_pending",
            ],
            "conditional_codes": [
                {"code": "watchdog_not_verified",
                 "when": "entering Passive Mode or configuring the watchdog/timeout"},
            ],
            "resolved_prerequisites": [
                "0x1110 is a single documented U16 register; the 0x1187 six/ten-word block-width issue does not apply to mode selection itself",
                "documented mode values exposed: 0 self-use, 3 Passive, 4 Peak Shaving; persisted ARI/Labor readback is 0 self-use",
                "single-word FC16 candidate encoding can be reviewed without any physical transmission",
            ],
            "missing_evidence": [
                "manufacturer confirmation of FC06/FC16 support, activation precedence and reset semantics for 0x1110 on V120005/01.36",
                "physical verification that Passive/Peak Shaving transitions and restoration behave as expected with the delta capacitor installation",
                "write-capable gateway/credential + single-owner handover, short-lived device-specific operator authorization and electrical safety prerequisites",
            ],
            "notes": ("This category is genuinely narrower than Passive scheduling: "
                      "the six/ten-word Passive block and timeout-action conflict are "
                      "not prerequisites for a single 0x1110 write. Physical execution "
                      "still remains blocked."),
        },
        {
            "category": "passive_scheduling",
            "label": "Passive scheduling and watchdog",
            "registers": ["0x1184/2", "0x1187/6 or 0x1187/10", "0x118D/2", "0x118F/2"],
            "specific_codes": [
                "firmware_write_width_unverified",
                "timeout_action_semantics_conflict",
                "allowed_feed_in_import_semantics_conflict",
                "passive_retains_phase_regulation_unverified",
                "watchdog_not_verified",
                "restoration_order_physically_unverified",
                "independent_emoni_validation_pending",
            ],
            "conditional_codes": [],
            "resolved_prerequisites": [
                "remote3 capability mask supports 0x1184-0x118F on ARI and Labor",
                "persisted physical FC03 readbacks exist for 0x1184/2, 0x1187/6, 0x1187/10, 0x118D/2 and 0x118F/2",
                "six-word and ten-word candidate encodings are both shown for review and neither width is assumed",
            ],
            "missing_evidence": [
                "manufacturer-confirmed V120005/01.36 Passive write width/FC16 grouping/order (six-word 0x1187/6 vs ten-word 0x1187/10)",
                "physical confirmation of timeout fallback/watchdog behavior and timeout-action 1 meaning",
                "confirmed 0x118D/0x118F sign/scope and whether Passive retains Unbalanced Support individual-phase behavior",
                "write-capable gateway/credential + ownership handover, authorization and safety prerequisites",
            ],
            "notes": ("Both six-word and ten-word scheduling candidates remain "
                      "unverified. No physical write is available."),
        },
        {
            "category": "ac_power_regulation",
            "label": "AC power regulation settings",
            "registers": ["0x1023/1 + 0x1024/1", "0x1038/1", "0x1069/1",
                          "0x106A/0x106B", "0x1104/1", "0x1130-0x1135"],
            "specific_codes": [
                "feed_in_limitation_mode_semantics_conflict",
                "feed_in_power_limit_type_range_conflict",
                "unbalanced_support_effectiveness_unverified",
                "pcc_purchase_control_capability_mask_unsupported",
                "pcc_power_bias_read_only_calibration",
                "peak_shaving_parameters_unverified",
                "peak_shaving_threshold_restoration_not_established",
                "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
                "mode_peak_shaving_behavior_unverified",
                "restoration_order_physically_unverified",
                "independent_emoni_validation_pending",
            ],
            "conditional_codes": [
                {"code": "passive_retains_phase_regulation_unverified",
                 "when": "evaluating Unbalanced Support while Passive Mode is selected"},
            ],
            "resolved_prerequisites": [
                "config_basic_mask supports 0x1023/2, 0x1024/1 and 0x1038/1 on both ARI and Labor",
                "Parallel Control 0x1035=0 is physically read on both devices, resolving the manual's 'parallel disabled' prerequisite for Unbalanced Support",
                "ARI 0x1060=1 (power meter selected) and CT ratio 0x1062=40 are known configured values; physical CT phase/orientation correlation remains unverified",
                "persisted physical readbacks: ARI/Labor 0x1023=0, 0x1024=0, 0x1038=1, 0x1069-0x106B=[0,0,0]",
                "remote on/off 0x1104/1 is software-implemented behind explicit remote_on_off opt-in and exact gateway rule; production gateway rule is not deployed and physical commissioning remains pending",
                "PCC Power Bias remains read-only; peak-shaving parameters are not exposed as executable controls",
            ],
            "missing_evidence": [
                "manufacturer-confirmed mapping of V1.41/V1.43 0x1023 modes (default/total/phase power) and 0x1024 type/range to V120005/01.36",
                "physical verification of Unbalanced Support per-phase response, phase/CT correlation, and retention in Passive/Peak Shaving",
                "write applicability for mask-unsupported 0x106A/0x106B and read/verification for 0x1130-0x1135 (0x1134/0x1135 mask-unsupported)",
                "write-capable gateway/credential + ownership handover, authorization and safety prerequisites",
            ],
            "notes": ("PCC Power Bias is a calibration setting and stays read-only. "
                      "0x106A/0x106B and Peak Shaving parameters are displayed but not "
                      "exposed as editable proposals while mask/readback and semantics "
                      "remain unresolved."),
        },
        {
            "category": "configuration_restoration",
            "label": "Configuration restoration",
            "registers": ["0x1184/2", "0x1187/6 (and 10-word preview)",
                          "0x1110/1", "0x1104/1", "AC-regulation original candidates"],
            "specific_codes": [
                "firmware_write_width_unverified",
                "timeout_action_semantics_conflict",
                "allowed_feed_in_import_semantics_conflict",
                "feed_in_limitation_mode_semantics_conflict",
                "feed_in_power_limit_type_range_conflict",
                "unbalanced_support_effectiveness_unverified",
                "mode_write_function_code_and_transition_semantics_unverified",
                "passive_retains_phase_regulation_unverified",
                "peak_shaving_threshold_restoration_not_established",
                "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
                "watchdog_not_verified",
                "restoration_order_physically_unverified",
            ],
            "conditional_codes": [],
            "resolved_prerequisites": [
                "interactive session captures persisted original values/raw words and a SHA-256 integrity digest",
                "ordered restoration preview is generated (timeout/action -> Passive setpoints -> mode, plus AC-regulation candidates)",
                "restoration does not depend on the Emonio experimental acceptance validation to return the inverter to its captured autonomous configuration",
            ],
            "missing_evidence": [
                "physical verification of restoration order, partial-write handling and actual readback after each step",
                "manufacturer-confirmed write width/grouping/function code for V120005/01.36",
                "write-capable gateway/credential + ownership handover and operator authorization; independent electrical shutdown remains required",
            ],
            "notes": ("Restoration is not subject to the independent Emonio sign/"
                      "phase experiment-validation prerequisite, but still requires "
                      "electrical protection, gateway authorization, firmware write "
                      "verification and operator authorization."),
        },
    )
    session_active = bool(session)
    snapshot_complete = bool(session and session.get("snapshot_complete"))
    result = []
    for definition in definitions:
        codes = list(common_codes)
        for code in definition["specific_codes"]:
            if code in by_code and code not in codes:
                codes.append(code)
        # Only include conditional blockers when their referenced code exists.
        conditional = [item for item in definition["conditional_codes"]
                       if item["code"] in by_code]
        blockers = [by_code[code] for code in codes if code in by_code]
        resolved = list(definition["resolved_prerequisites"])
        if definition["category"] == "configuration_restoration":
            resolved[0] = ("active interactive session has captured the original "
                           "snapshot and integrity digest" if snapshot_complete else
                           "session snapshot capture is available when a control "
                           "session is requested")
        result.append({
            "category": definition["category"],
            "label": definition["label"],
            "registers": definition["registers"],
            "status": "blocked" if blockers or conditional else "ready",
            "physical_executable": False,
            "physical_transmission": False,
            "applicable_blocker_codes": [item["code"] for item in blockers],
            "blockers": blockers,
            "conditional_blockers": conditional,
            "resolved_prerequisites": resolved,
            "missing_evidence": definition["missing_evidence"],
            "notes": definition["notes"],
        })
    return result


def _scope_capability_available(capabilities: Mapping[str, Any],
                                scope: Mapping[str, Any]) -> bool:
    kind = scope.get("kind")
    command = capability_for_scope(capabilities, str(kind))
    if not command:
        return False
    if command.get("available"):
        return True
    if command.get("gateway_capability_available") is False:
        return False
    if kind == "passive_schedule_extended":
        extended = capabilities.get("extended_passive_schedule") or {}
        return bool(extended.get("available"))
    if kind in ("feed_in_limit", "remote_on_off",
                "peak_shaving_thresholds"):
        if command.get("gateway_capability_available") is not True:
            return False
        return bool(
            command.get("implemented") and
            command.get("firmware_registered") and
            command.get("firmware_supported") and
            command.get("transport_supported") and
            command.get("capability_mask") != "declared_unsupported")
    return False


class InteractiveControlManager:
    """Thread-safe in-memory session manager with separate audit persistence."""

    def __init__(self, runtime, *, physical_authorization_path=None,
                 physical_client_factory=None,
                 physical_post_write_wait_s: float = 3.5,
                 physical_refresh_wait_s: float = DEFAULT_POST_WRITE_REFRESH_WAIT_S,
                 physical_apply_recovery_wait_s: float = DEFAULT_APPLY_RECOVERY_WAIT_S):
        self.runtime = runtime
        # _lock only guards short in-memory session snapshots/mutations.
        # Mutating control operations serialize per device so slow gateway,
        # preflight or worker waits on one inverter cannot block another.
        # Physical-channel locks preserve exclusive ownership if two device
        # definitions ever reference the same channel key.
        self._lock = threading.RLock()
        self._command_locks_guard = threading.Lock()
        self._command_locks: dict[str, threading.RLock] = {}
        self._channel_locks_guard = threading.Lock()
        self._channel_locks: dict[tuple, threading.RLock] = {}
        self._lifecycle_condition = threading.Condition(threading.RLock())
        self._shutting_down = False
        self._shutdown_started_at: str | None = None
        self._shutdown_completed_at: str | None = None
        self._active_control_operations = 0
        self._active_physical_dispatches: dict[str, dict[str, Any]] = {}
        self._shutdown_drain_timeout_s = 5.0
        self._audit_lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self.physical_authorization_path = physical_authorization_path
        self.physical_authorization_template_path = None
        self.extended_schedule_semantics_resolved = (
            EXTENDED_PASSIVE_SEMANTICS_RESOLVED)
        # Separate documented operator decision gate for persistent Peak
        # Shaving threshold writes. Default False keeps them unavailable even
        # if every other authorization/capability condition were satisfied.
        self.allow_peak_shaving_threshold_writes = False
        self.gateway_command_capability_probe = None
        self.physical_client_factory = physical_client_factory
        self.physical_post_write_wait_s = max(
            0.0, float(physical_post_write_wait_s))
        self.physical_refresh_wait_s = max(
            0.0, min(float(physical_refresh_wait_s), MAX_RECOVERY_WAIT_S))
        self.physical_apply_recovery_wait_s = max(
            0.0, min(float(physical_apply_recovery_wait_s), MAX_RECOVERY_WAIT_S))
        self.physical_recovery_poll_s = 0.5
        self._load_unresolved_recovery_sessions()

    def _command_lock_for(self, device_id: str) -> threading.RLock:
        """Return the stable per-device command lock for one inverter."""
        key = str(device_id or "")
        with self._command_locks_guard:
            lock = self._command_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._command_locks[key] = lock
            return lock

    @staticmethod
    def _physical_channel_key(device):
        """Canonical channel identity without importing transport modules."""
        interfaces = getattr(device, "interfaces", ())
        if interfaces:
            active = getattr(device, "active_interface", None)
            if active in (None, "none"):
                return None
            target = next((item for item in interfaces
                           if getattr(item, "id", None) == active), None)
            if target is None:
                return None
        else:
            if getattr(device, "active_interface", None) == "none":
                return None
            target = device
        if getattr(target, "transport", None) == "shared_snapshot":
            remote = _shared_snapshot_remote_interface(device)
            if remote is not None:
                target = remote
        transport = getattr(target, "transport", None)
        if transport == "modbus_rtu":
            address = str(getattr(target, "address", "") or "").strip()
            if not address:
                return ("modbus_rtu", "")
            expanded = os.path.expanduser(address)
            return ("modbus_rtu",
                    os.path.normpath(os.path.realpath(expanded)))
        if transport == "remote_rtu":
            return ("remote_rtu",
                    str(getattr(target, "address", "") or "").strip().lower(),
                    getattr(target, "port", None),
                    str(getattr(target, "gateway_channel", "") or "").strip())
        return (getattr(target, "address", None),
                getattr(target, "port", None),
                getattr(target, "logger_serial", None))

    def _physical_channel_lock_for(self, device) -> threading.RLock:
        """Return the exclusive physical-channel lock for one device.

        The configuration rejects duplicate active channels; keying by the
        canonical channel identity also preserves exclusive ownership for
        synthetic or future configurations that alias one physical channel.
        """
        try:
            key = self._physical_channel_key(device)
        except Exception:
            key = None
        if not key:
            key = ("device", getattr(device, "id", None))
        with self._channel_locks_guard:
            lock = self._channel_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._channel_locks[key] = lock
            return lock

    @contextmanager
    def _control_operation(self, device_id: str):
        """Admit one mutating control request under shutdown and per-device rules.

        The shutdown check happens before waiting on the per-device lock so a
        new request is refused promptly even while another operation for the
        same inverter is in flight.
        """
        with self._lifecycle_condition:
            if self._shutting_down:
                early_refusal = True
            else:
                early_refusal = False
        if early_refusal:
            yield False
            return
        lock = self._command_lock_for(device_id)
        with progress.command_lock(lock):
            with self._lifecycle_condition:
                admitted = not self._shutting_down
                if admitted:
                    self._active_control_operations += 1
            try:
                yield admitted
            finally:
                if admitted:
                    with self._lifecycle_condition:
                        self._active_control_operations = max(
                            0, self._active_control_operations - 1)
                        self._lifecycle_condition.notify_all()

    def is_shutting_down(self) -> bool:
        with self._lifecycle_condition:
            return self._shutting_down

    def _shutdown_command_refusal(self, action: str | None = None) -> dict[str, Any]:
        message = (
            "Service shutdown is in progress; no new control command or "
            "physical write was admitted.")
        result = {
            "request_status": "failure",
            "error_category": "service_shutting_down",
            "status": "REFUSED_SERVICE_SHUTTING_DOWN",
            "requested_at": iso_now(),
            "executed": False,
            "applied": False,
            "physical_transmission": False,
            "physical_write_authorized": False,
            "no_automatic_retry": True,
            "shutting_down": True,
            "blockers": [{
                "code": "service_shutting_down",
                "detail": message,
            }],
            "error_message": message,
            "message": message,
        }
        if action:
            result["action"] = action
        return result

    def begin_shutdown(self, *, reason: str = "service_shutdown") -> dict[str, Any]:
        """Stop admitting new control commands; never fabricate restoration."""
        with self._lifecycle_condition:
            first = not self._shutting_down
            self._shutting_down = True
            if first:
                self._shutdown_started_at = iso_now()
            self._lifecycle_condition.notify_all()
        if first:
            # Release bounded preflight refresh waits promptly. Paused
            # acquisition controls were already requested by the runtime.
            for control in (getattr(self.runtime, "controls", {}) or {}).values():
                clear = getattr(control, "clear_priority_refresh", None)
                if callable(clear):
                    try:
                        clear()
                    except Exception:
                        pass
            _LOGGER.info("event=control_shutdown_requested reason=%s",
                         redact_text(str(reason or "service_shutdown")))
        return self.shutdown_status()

    def shutdown_status(self) -> dict[str, Any]:
        with self._lifecycle_condition:
            status = {
                "shutting_down": bool(self._shutting_down),
                "started_at": self._shutdown_started_at,
                "completed_at": self._shutdown_completed_at,
                "active_control_operations": int(
                    self._active_control_operations),
                "active_physical_dispatches": len(
                    self._active_physical_dispatches),
            }
        with self._lock:
            unresolved = []
            for session in self._sessions.values():
                differences = self._restoration_differences(session)
                uncertain = self._uncertain_writes(session)
                if (differences or uncertain or
                        session.get("recovery_requires_reconciliation")):
                    unresolved.append({
                        "device_id": session.get("device_id"),
                        "session_id": session.get("session_id"),
                        "restoration_required": bool(differences or uncertain),
                        "uncertain_write_count": len(uncertain),
                        "recovery_requires_reconciliation": bool(
                            session.get("recovery_requires_reconciliation")),
                    })
        status["unresolved_restoration_sessions"] = unresolved
        return status

    def wait_for_shutdown_drain(
            self, timeout_s: float | None = None) -> dict[str, Any]:
        """Boundedly wait for in-flight work without inventing outcomes.

        Physical dispatches are allowed to finish their write/readback/audit
        path. If the bounded drain expires, any still-active admitted dispatch
        is marked uncertain and left for explicit recovery; no automatic retry
        or automatic restoration is issued.
        """
        timeout = (self._shutdown_drain_timeout_s if timeout_s is None
                   else max(0.0, float(timeout_s)))
        deadline = time.monotonic() + timeout
        interrupted: list[dict[str, Any]] = []
        timed_out = False
        with self._lifecycle_condition:
            while self._active_physical_dispatches:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                self._lifecycle_condition.wait(min(0.05, remaining))
            if self._active_physical_dispatches:
                for token in list(self._active_physical_dispatches):
                    record = self._active_physical_dispatches.pop(token, None)
                    if record is not None:
                        interrupted.append(record)
            # Give non-dispatched preflight requests a brief chance to abort;
            # they cannot transmit after the shutdown flag is set.
            control_deadline = min(deadline, time.monotonic() + 0.5)
            while self._active_control_operations > 0:
                remaining = control_deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._lifecycle_condition.wait(min(0.05, remaining))
            if not self._active_physical_dispatches and \
                    self._active_control_operations == 0:
                self._shutdown_completed_at = iso_now()
            self._lifecycle_condition.notify_all()
        for record in interrupted:
            self._mark_dispatch_interrupted(
                record,
                reason=("Service shutdown drain timeout interrupted an "
                        "in-flight physical command"),
                status="PHYSICAL_WRITE_OUTCOME_UNKNOWN",
                error_category="service_shutdown_interrupted")
        status = self.shutdown_status()
        status["drain_timed_out"] = bool(timed_out or interrupted)
        status["interrupted_dispatches"] = len(interrupted)
        return status

    def _register_physical_dispatch(
            self, device, session, *, action: str, register: int, width: int,
            request_id: str, proposed_value: Any,
            last_verified_value: Any) -> str:
        token = f"{device.id}:{uuid.uuid4().hex}"
        record = {
            "token": token,
            "device_id": device.id,
            "session_id": session.get("session_id"),
            "session": session,
            "action": action,
            "register_address": register,
            "register_width": width,
            "request_id": request_id,
            "proposed_value": (
                dict(proposed_value)
                if isinstance(proposed_value, Mapping)
                else proposed_value),
            "last_verified_value": (
                dict(last_verified_value)
                if isinstance(last_verified_value, Mapping)
                else last_verified_value),
            "started_at": iso_now(),
        }
        with self._lifecycle_condition:
            self._active_physical_dispatches[token] = record
        return token

    def _finish_physical_dispatch(self, token: str | None, *,
                                  error: BaseException | None = None) -> None:
        if not token:
            return
        with self._lifecycle_condition:
            record = self._active_physical_dispatches.pop(token, None)
            self._lifecycle_condition.notify_all()
        if record is not None and error is not None:
            self._mark_dispatch_interrupted(
                record,
                reason=(f"Physical dispatch raised after admission: "
                        f"{type(error).__name__}: {redact_text(str(error))}"),
                status="PHYSICAL_WRITE_OUTCOME_UNKNOWN",
                error_category="physical_command_interrupted")

    def _mark_dispatch_interrupted(
            self, record: Mapping[str, Any], *, reason: str, status: str,
            error_category: str) -> None:
        session = record.get("session")
        if not isinstance(session, dict):
            return
        action = str(record.get("action") or "unknown")
        request_id = record.get("request_id")
        register = int(record.get("register_address") or 0)
        width = int(record.get("register_width") or 0)
        transmission = {
            "request_status": "failure",
            "error_category": error_category,
            "error_message": reason,
            "request_id": request_id,
            "physical_transmission": True,
            "outcome_unknown": True,
            "write_acknowledged": False,
        }
        with self._lock:
            self._register_uncertain_write(
                session, register=register, width=width, action=action,
                status=status, error_category=error_category,
                proposed_value=record.get("proposed_value"),
                last_verified_value=record.get("last_verified_value"),
                readback=None, transmission=transmission)
            session["last_shutdown_interruption"] = {
                "request_id": request_id,
                "action": action,
                "register_address": register,
                "register_width": width,
                "status": status,
                "reason": reason,
                "recorded_at": iso_now(),
            }
        try:
            self._physical_audit_event(
                session, "physical_command_shutdown_interrupted", {
                    "action": action,
                    "request_id": request_id,
                    "status": status,
                    "error_category": error_category,
                    "register_address": register,
                    "register_width": width,
                    "physical_transmission": True,
                    "outcome_unknown": True,
                    "write_acknowledged": False,
                    "reason": reason,
                    "summary": ("Physical command interrupted by service "
                                "shutdown; outcome uncertain; no automatic retry"),
                    "display_label": "Physical write interrupted by shutdown",
                    "execution_classification":
                        COMMAND_EXECUTION_CLASSIFICATION,
                })
        except Exception:
            pass

    @staticmethod
    def _peak_shaving_decision(device) -> dict[str, Any]:
        accepted = bool(getattr(
            device, "control_peak_shaving_persistent_configuration_accepted",
            False))
        reference = str(getattr(
            device, "control_peak_shaving_decision_reference", "") or "").strip()
        return {
            "persistent_configuration_accepted": bool(accepted and reference),
            "accepted_flag": accepted,
            "decision_reference": reference or None,
        }

    def _peak_shaving_writes_enabled(self, device) -> bool:
        if bool(getattr(self, "allow_peak_shaving_threshold_writes", False)):
            return True
        return bool(self._peak_shaving_decision(device)[
            "persistent_configuration_accepted"])

    def _recovery_capture_paths(self):
        private_dir = Path(self.runtime.queries.path).parent / "control-recovery-snapshots"
        paths = list(private_dir.glob("*.json")) if private_dir.is_dir() else []
        current = (Path.home() / ".local/state/ari-sofar-monitor/"
                   "unresolved-session-recovery.json")
        if current.is_file():
            paths.append(current)
        return paths

    def _load_unresolved_recovery_sessions(self):
        """Recover original snapshots, not physical state, after service failure.

        A recovered session never authorizes experimental Apply. Readback-based
        reconciliation is mandatory before it can be finished.
        """
        from ari_sofar.command.recovery import (
            derive_restoration_obligations_from_audit, load_capture)
        audit_path = _control_audit_path(self.runtime)
        if not audit_path.is_file():
            return
        store = self._open_audit()
        try:
            for path in self._recovery_capture_paths():
                capture = load_capture(path)
                audit = store.session(capture["audit_session_id"])
                if audit is None or audit.get("status") != "in_progress" or \
                        audit.get("device_id") != capture["device_id"]:
                    continue
                if not store.verify_chain(capture["audit_session_id"]):
                    raise ValueError("Unresolved physical control audit chain invalid")
                if capture["device_id"] in self._sessions:
                    raise ValueError("Multiple unresolved sessions for one device")
                original = dict(capture["original_values"])
                physical_commands = store.physical_commands(capture["audit_session_id"])
                obligations = derive_restoration_obligations_from_audit(
                    capture, store)
                verified = dict(obligations["verified"])
                obligated_families = set(obligations["families"])
                session = {
                    "session_id": capture["session_id"],
                    "audit_session_id": capture["audit_session_id"],
                    "device_id": capture["device_id"],
                    "firmware": capture.get("firmware"),
                    "protocol_version": capture.get("protocol_version"),
                    "operator": audit.get("operator") or "owner-on-site",
                    "experiment_id": "restoration-reconciliation",
                    "note": "Recovered immutable session; physical state requires fresh reconciliation",
                    "experimental_policy": _session_experimental_policy({
                        "experimental_policy": capture.get("experimental_policy")}),
                    "status": "recovered_pending_readback",
                    "started_at": capture["started_at"],
                    "original": original,
                    "original_raw_words": capture["original_raw_words"],
                    "original_observed_at": capture["original_observed_at"],
                    "original_remote_power": {
                        field: original.get(field) for field in REMOTE_POWER_KEYS},
                    "remote_power_snapshot_sha256": capture.get(
                        "remote_power_snapshot_sha256"),
                    "extended_original": {
                        "allowed_feed_in_w": original.get("allowed_feed_in_w"),
                        "allowed_grid_import_w": original.get("allowed_grid_import_w"),
                        "remote_power_control": {
                            field: original.get(field)
                            for field in REMOTE_POWER_KEYS}},
                    "original_ac_power_regulation": {
                        key: original.get(key) for key in AC_PROPOSAL_KEYS},
                    "feed_in_limit_used": bool(
                        capture.get("feed_in_limit_used") or
                        "feed_in_limit" in obligated_families),
                    "remote_on_off_used": bool(
                        capture.get("remote_on_off_used") or
                        "remote_on_off" in obligated_families),
                    "peak_shaving_thresholds_used": bool(
                        capture.get("peak_shaving_thresholds_used") or
                        "peak_shaving_thresholds" in obligated_families),
                    "extended_schedule_used": bool(
                        capture.get("extended_schedule_used") or
                        "passive_schedule_extended" in obligated_families),
                    "unbalanced_support_used": bool(
                        capture.get("unbalanced_support_used") or
                        "unbalanced_support" in obligated_families),
                    "restoration_obligations": sorted(obligated_families),
                    "restoration_obligation_evidence_at": dict(
                        obligations.get("family_evidence_at") or {}),
                    "restoration_destination": (
                        capture.get("restoration_destination")
                        if capture.get("restoration_destination") in
                        CONTROL_RESTORATION_DESTINATIONS else
                        CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL),
                    "peak_shaving_persistent_configuration_accepted": bool(
                        capture.get("peak_shaving_persistent_configuration_accepted")),
                    "peak_shaving_persistent_retention_selected": bool(
                        capture.get(
                            "peak_shaving_persistent_retention_selected",
                            _session_peak_shaving_class_b(capture))),
                    "peak_shaving_decision_reference": capture.get(
                        "peak_shaving_decision_reference"),
                    "peak_restoration_classification": capture.get(
                        "peak_restoration_classification"),
                    "snapshot_complete": True,
                    "snapshot_integrity_sha256": capture["snapshot_integrity_sha256"],
                    "physical_snapshot": capture["physical_snapshot"],
                    "restoration_plan": capture.get("restoration_plan_preview"),
                    "proposed": dict(original),
                    "current_verified": verified,
                    "current_verified_at": capture.get("current_verified_at"),
                    "physical_execution": capture.get("physical_execution") or (
                        {"authorization_id": "recovered-expired",
                         "started_at": capture["started_at"],
                         "command_count": len(physical_commands)}
                        if physical_commands else None),
                    "baseline": None, "baseline_metrics": {},
                    "last_review": None, "last_apply": None, "last_restore": None,
                    "ownership": {"status": "recovered_pending_readback",
                                  "exclusive_control_ownership": False},
                    "recovery_capture_path": str(path),
                    "recovery_requires_reconciliation": True,
                    "uncertain_physical_writes": [
                        dict(item) for item in
                        (obligations.get("uncertain_writes") or [])
                        if isinstance(item, Mapping)],
                }
                self._sessions[capture["device_id"]] = session
        finally:
            store.close()

    def _device(self, device_id: str):
        try:
            return _device_by_id(self.runtime, device_id)
        except KeyError as exc:
            raise ValueError("Unknown device") from exc

    def _forbidden(self, device) -> dict[str, Any] | None:
        if not bool(getattr(device, "control_enabled", True)):
            reason = str(getattr(device, "control_disabled_reason", "") or "").strip()
            return {
                "control_allowed": False,
                "reason": reason or (
                    f"Physical control is disabled for {getattr(device, 'name', device.id)} "
                    "in device configuration"),
            }
        return None

    @progress.measured("gateway_probe")
    def _probe_gateway_capability_result(self, device):
        probe = getattr(self, "gateway_command_capability_probe", None)
        if probe is None:
            return None
        try:
            return probe(_physical_gateway_device(device))
        except Exception as exc:
            return {
                "probe_status": "probe_failed",
                "observed_at": iso_now(),
                "error": f"gateway_capability_probe_failed:{type(exc).__name__}",
                "status": None,
            }

    def _gateway_command_capabilities(self, device, probe_result=None):
        if probe_result is None:
            return None
        gateway_device = _physical_gateway_device(device)
        return {
            definition.id: gateway_status_command_capability(
                probe_result, definition.id, device=gateway_device)
            for definition in COMMAND_DEFINITIONS
        }

    @staticmethod
    def _gateway_probe_public(probe_result):
        if probe_result is None:
            return {
                "probe_status": "not_verified",
                "observed_at": None,
                "error": "deployed_gateway_command_capability_probe_not_configured",
            }
        _status, metadata = unwrap_gateway_probe_result(probe_result)
        return {
            "probe_status": metadata.get("probe_status") or "unknown",
            "observed_at": metadata.get("observed_at"),
            "error": metadata.get("error"),
        }

    def _gateway_capability_for_command(self, device, command_id: str):
        probe_result = self._probe_gateway_capability_result(device)
        if probe_result is None:
            if command_id in ("feed_in_limit", "remote_on_off",
                              "peak_shaving_thresholds"):
                return {
                    "available": False,
                    "status": "not_verified",
                    "reason": "deployed_gateway_command_rule_not_verified",
                    "probe_status": "not_verified",
                    "observed_at": None,
                    "gateway_rule": None,
                }
            return {
                "available": None,
                "status": "not_verified",
                "reason": "deployed_gateway_command_rule_not_verified",
                "probe_status": "not_verified",
                "observed_at": None,
                "gateway_rule": None,
            }
        return gateway_status_command_capability(
            probe_result, command_id,
            device=_physical_gateway_device(device))

    @staticmethod
    def _authorization_kinds(authorization):
        if authorization is None:
            return set()
        return {scope.kind for scope in authorization.command_scopes}

    def _capabilities_for(self, device, evidence=None, *,
                          current_operating_mode=None, authorization=None,
                          _probe_result=None):
        probe_result = (_probe_result if _probe_result is not None
                        else self._probe_gateway_capability_result(device))
        gateway_commands = self._gateway_command_capabilities(
            device, probe_result)
        extended = self._extended_schedule_authorization_capability(
            device, _probe_result=probe_result)
        capabilities = resolve_control_capabilities(
            device, evidence,
            extended_available=bool(extended.get("available")),
            current_operating_mode=current_operating_mode,
            gateway_commands=gateway_commands,
            active_authorization_kinds=self._authorization_kinds(authorization))
        capabilities["extended_passive_schedule"] = extended
        capabilities["gateway_capability_probe"] = {
            **self._gateway_probe_public(probe_result),
            "commands": {
                command_id: {
                    key: info.get(key) for key in
                    ("available", "status", "reason", "observed_at")
                }
                for command_id, info in (gateway_commands or {}).items()
            },
        }
        capabilities["feed_in_limit"] = (
            self._feed_in_limit_authorization_capability(
                device, capabilities=capabilities,
                authorization=authorization))
        capabilities["remote_on_off"] = (
            self._remote_on_off_authorization_capability(
                device, capabilities=capabilities,
                authorization=authorization))
        capabilities["peak_shaving_mode"] = (
            self._peak_shaving_mode_authorization_capability(
                device, capabilities=capabilities))
        return capabilities

    def _open_audit(self) -> ControlAuditStore:
        return ControlAuditStore(_control_audit_path(self.runtime))

    @progress.measured("audit")
    def _record_event(self, session: Mapping[str, Any], event_type: str,
                      payload: Mapping[str, Any]) -> None:
        audit_session_id = session.get("audit_session_id")
        if not audit_session_id:
            return
        with self._audit_lock:
            store = self._open_audit()
            try:
                store.record_event(audit_session_id, event_type,
                                   {**dict(payload), "physical_transmission": False,
                                    "execution_classification": EXECUTION_CLASSIFICATION})
            finally:
                store.close()

    def _recent_events(self, device_id: str) -> list[dict[str, Any]]:
        path = _control_audit_path(self.runtime)
        if not path.is_file():
            return []
        store = ControlAuditStore(path, read_only=True)
        try:
            rows = store.recent_device_events(device_id, limit=20)
        except Exception:
            rows = []
        finally:
            store.close()
        return rows

    def _evidence_pair(self, device):
        current = read_persisted_control_evidence(self.runtime.queries.path, device.id)
        if device.id == ARI_DEVICE_ID:
            ari = current
            labor = read_persisted_control_evidence(self.runtime.queries.path,
                                                    LABOR_DEVICE_ID)
        elif device.id == LABOR_DEVICE_ID:
            labor = current
            ari = read_persisted_control_evidence(self.runtime.queries.path,
                                                  ARI_DEVICE_ID)
        else:
            ari = current
            labor = read_persisted_control_evidence(self.runtime.queries.path,
                                                    LABOR_DEVICE_ID)
        return current, ari, labor

    def _verified_mode_for_device(self, device) -> int | None:
        evidence, _ari, _labor = self._evidence_pair(device)
        records = _actual_records(evidence)
        mode = _actual_int(records.get("energy_storage_mode"))
        with self._lock:
            session = self._sessions.get(device.id)
            if isinstance(session, Mapping):
                session_mode = (session.get("current_verified") or {}).get(
                    "energy_storage_mode")
                if isinstance(session_mode, int) and not isinstance(
                        session_mode, bool):
                    mode = session_mode
        return mode

    def session_transfer_state(self, device_id: str) -> dict[str, Any]:
        """Read-only session state relevant to Viewer -> EMS transfer.

        Never mutates session, obligations or physical state.  An active
        session's restoration obligations remain untouched by a shadow profile
        transfer; unresolved uncertain writes make transfer ineligible.
        """
        with self._lock:
            session = self._sessions.get(device_id)
            if session is None:
                return {"active": False, "uncertain_writes": False,
                        "status": None, "restoration_obligation": None}
            restoration_plan = session.get("restoration_plan") or {}
            return {
                "active": True,
                "status": session.get("status"),
                "uncertain_writes": bool(self._uncertain_writes(session)),
                "requires_reconciliation": bool(
                    self._uncertain_writes(session)),
                "restoration_obligation": bool(
                    restoration_plan.get("steps") or
                    self._restoration_differences(session)),
                "session_id": session.get("session_id"),
            }

    def manual_release_blockers(self, device_id: str) -> list[str]:
        """Read-only blockers for releasing idle manual ownership to Local."""
        device = self._device(device_id)
        with self._lock:
            session = self._sessions.get(device.id)
            if not isinstance(session, Mapping):
                return []
            uncertain = self._uncertain_writes(session)
            differences = self._restoration_differences(session)
            if uncertain:
                return ["unresolved_manual_write"]
            if differences or session.get("recovery_requires_reconciliation"):
                return ["manual_restoration_required"]
            return ["manual_session_active"]

    def manual_restoration_snapshot(self, device_id: str
                                    ) -> dict[str, Any] | None:
        """Return the active manual session's immutable restoration snapshot.

        Read-only: used by Transfer & Activate to preserve the operator's
        original restoration obligation on the autonomous controller without
        performing an intermediate manual restoration.
        """
        with self._lock:
            session = self._sessions.get(device_id)
            if not isinstance(session, Mapping):
                return None
            original = session.get("original") or {}
            keys = ("energy_storage_mode", "gdes_w", "blo_w", "bup_w",
                    "timeout_s", "timeout_action")
            if not all(isinstance(original.get(key), int) and
                       not isinstance(original.get(key), bool)
                       for key in keys):
                return None
            mode = original["energy_storage_mode"]
            gdes = original["gdes_w"]
            blo = original["blo_w"]
            bup = original["bup_w"]
            timeout = original["timeout_s"]
            action = original["timeout_action"]
            schedule_raw = encode_passive_setpoints(gdes, blo, bup)
            return {
                "session_id": session.get("session_id"),
                "status": session.get("status"),
                "original_snapshot": {
                    "mode": mode, "gdes_w": gdes, "blo_w": blo,
                    "bup_w": bup, "timeout_s": timeout,
                    "timeout_action": action,
                    "raw_words": {
                        "mode": [mode],
                        "schedule": list(schedule_raw),
                        "timeout": [timeout, action],
                    },
                    "source": "manual_inverter_control_original_snapshot",
                },
                "current_verified": {
                    key: (session.get("current_verified") or {}).get(key)
                    for key in keys
                },
                "restoration_required": bool(
                    (session.get("restoration_plan") or {}).get("steps") or
                    self._restoration_differences(session)),
                "physical_transmission": False,
            }

    @progress.measured("state", "Updating control state")
    def state(self, device_id: str, *, summary: bool = False) -> dict[str, Any]:
        device = self._device(device_id)
        forbidden = self._forbidden(device)
        evidence, ari_evidence, labor_evidence = self._evidence_pair(device)
        device_protocol = _device_protocol_version(device)
        device_firmware = _device_firmware(device)
        records = _actual_records(evidence)
        ac_records = _ac_records(evidence)
        ari_ac_records = _ac_records(ari_evidence)
        labor_ac_records = _ac_records(labor_evidence)
        config = getattr(self.runtime, "ems_config", None) or default_disabled_config()
        options = config.validation.validation_options()
        options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
        adapter = adapter_for(self.runtime, device)
        frame = adapter.frame_for_device(device, now=iso_now(),
                                         validation_options=options)
        evidence = overlay(evidence, frame)
        if shared(device):
            if device.id == ARI_DEVICE_ID:
                ari_evidence = evidence
            elif device.id == LABOR_DEVICE_ID:
                labor_evidence = evidence
        records = _actual_records(evidence)
        readiness = _build_readiness(self.runtime, device,
                                     evidence=evidence, frame=frame)
        live = _live_payload(self.runtime, device, frame=frame)
        restrictions = _restriction_entries(readiness)
        limits = _theme_limit_values(getattr(self.runtime, "ems_config", None))
        schedule_bounds = _schedule_bounds(limits)
        physical_authorization, physical_auth_error, physical_auth_error_info = \
            self._physical_authorization_for_detail(device)
        restrictions = _filter_restrictions_for_authorization(
            restrictions, physical_authorization)
        # The authorization-setup summary and manual-research control payload
        # use the same capabilities arguments; resolve in the verified mode.
        manual_research_capabilities = self._capabilities_for(
            device, authorization=physical_authorization,
            current_operating_mode=_actual_int(
                records.get("energy_storage_mode")))
        recent_events = self._recent_events(device.id)
        manual_research = None
        with self._lock:
            session = self._sessions.get(device.id)
            if session is not None:
                _ensure_research_envelope(session)
                if _research_observation_active(session):
                    _append_research_sample(
                        session, live, list_key="research_energy_samples")
                    _append_research_sample(
                        session, live, list_key="research_window_samples")
                else:
                    # Baseline acquisition is separate from experimental
                    # observation and never accumulates into abort windows.
                    _append_research_sample(
                        session, live, list_key="research_baseline_samples")
                if (not self.is_shutting_down() and
                        physical_authorization is not None):
                    self._ensure_session_continuous_hold(
                        device, session,
                        authorization=physical_authorization)
                manual_research = self._manual_research_payload(
                    device, session, live, physical_authorization,
                    physical_auth_error,
                    auth_error_info=physical_auth_error_info,
                    actual_physical_mode=_actual_int(
                        records.get("energy_storage_mode")),
                    capabilities=manual_research_capabilities,
                    recent_events=recent_events,
                    include_static=not summary)
                proposed_values = dict(session["proposed"])
                if physical_authorization is not None:
                    scope_labels = [
                        (f"0x{scope.register_address:04X}/{scope.register_width} "
                         + (f"{list(scope.allowed_values)}"
                            if scope.allowed_values else
                            str({f: list(b) for f, b in scope.bounds_dict.items()})))
                        for scope in physical_authorization.command_scopes]
                    session["physical_authorization_public"] = {
                        "granted": True,
                        "physical_write_authorized": True,
                        "authorization": physical_authorization.to_public_dict(),
                        "reason": ("Short-lived owner-only explicit physical "
                                   "authorization is active for exact scopes: "
                                   + "; ".join(scope_labels)),
                    }
                else:
                    session.pop("physical_authorization_public", None)
                session_public = self._session_public(session)
            else:
                proposed_values = {key: _actual_int(records.get(key))
                                   for key in PARAMETER_BY_KEY}
                for key in AC_PROPOSAL_KEYS:
                    proposed_values[key] = _actual_number(ac_records.get(key))
                proposed_values.update(_remote_power_original(evidence))
                proposed_values[REMOTE_ON_OFF_FIELD] = \
                    remote_on_off_value_from_config(
                        evidence.get("configuration_readback") or {})
                session_public = None
                manual_research = self._manual_research_payload(
                    device, None, live, physical_authorization,
                    physical_auth_error,
                    auth_error_info=physical_auth_error_info,
                    actual_physical_mode=_actual_int(
                        records.get("energy_storage_mode")),
                    capabilities=manual_research_capabilities,
                    recent_events=recent_events,
                    include_static=not summary)
        verified_mode_for_capabilities = _actual_int(
            records.get("energy_storage_mode"))
        if isinstance(session, Mapping):
            session_mode = (session.get("current_verified") or {}).get(
                "energy_storage_mode")
            if isinstance(session_mode, int) and not isinstance(session_mode, bool):
                verified_mode_for_capabilities = session_mode
        capabilities = self._capabilities_for(
            device, evidence, current_operating_mode=verified_mode_for_capabilities,
            authorization=physical_authorization)
        parameters = [
            _public_parameter(self.runtime, spec, records.get(spec["key"]),
                              proposed_values.get(spec["key"]),
                              bool(session_public))
            for spec in PARAMETERS
        ]
        ac_power_regulation = []
        command_readiness = []
        firmware_semantics = {}
        inventory = {}
        if not summary:
            ac_power_regulation = [
                _public_ac_regulation(
                    spec, ac_records.get(spec["key"]),
                    proposed_values.get(spec["key"]), bool(session_public),
                    ari_ac_records.get(spec["key"]),
                    labor_ac_records.get(spec["key"]),
                    ari_evidence, labor_evidence, limits)
                for spec in AC_REGULATION_SETTINGS
            ]
            command_readiness = _command_readiness(
                restrictions, session, records, ac_records)
            # Firmware-aware interpretation metadata is additive only; raw
            # values and existing command gates are unchanged.
            firmware_semantics = firmware_semantics_summary(device)
            for entry in ac_power_regulation:
                address = entry.get("address")
                if address is None:
                    continue
                entry["firmware_interpretation"] = {
                    "selected_device": interpret_register(
                        device_firmware, device_protocol, address,
                        entry.get("actual_raw_words")),
                    "ari": interpret_register(
                        "V120005", "01.36", address,
                        entry.get("ari_actual_raw_words")),
                    "labor": interpret_register(
                        "V112351", "01.08", address,
                        entry.get("labor_actual_raw_words")),
                }
                if entry.get("key") == "feed_in_limitation_mode":
                    entry["mode_interpretations"] = {
                        "ari": feed_in_mode_interpretation(
                            entry.get("ari_actual_physical_value") or 0),
                        "labor": feed_in_mode_interpretation(
                            entry.get("labor_actual_physical_value") or 0),
                    }
            inventory = control_function_inventory(
                device=device, capabilities=capabilities,
                firmware_semantics=firmware_semantics)
        summary_metrics = _fresh_live_metrics(live)
        for key in ("battery_voltage_v", "battery_current_a",
                    "pv1_power_w", "pv2_power_w", "load_power_w",
                    "load_active_power_total_w", "load_l1_active_power_w",
                    "load_l2_active_power_w", "load_l3_active_power_w"):
            summary_metrics[key] = _fresh_normalized_value(live, key)
        live_summary = {
            "timestamp": live["timestamp"],
            "cycle_id": live["cycle_id"],
            "metrics": summary_metrics,
        }
        if physical_authorization is not None:
            active_scope = physical_authorization.command_scopes[0]
            active_policy = SUPPORTED_COMMAND_POLICIES[
                active_scope.register_address]
            active_address = active_scope.register_address
            active_values = list(active_scope.allowed_values)
            active_parameter = active_policy["parameter"]
            active_category = {
                COMMAND_REGISTER_ADDRESS: "ac_power_regulation",
                OPERATING_MODE_REGISTER_ADDRESS: "operating_mode_selection",
                PASSIVE_SCHEDULE_REGISTER_ADDRESS: "passive_scheduling",
                REMOTE_POWER_BLOCK_ADDRESS: "ac_power_regulation",
                FEED_IN_LIMIT_ADDRESS: "ac_power_regulation",
                REMOTE_ON_OFF_ADDRESS: "ac_power_regulation",
                PEAK_SHAVING_ADDRESS: "ac_power_regulation",
            }[active_address]
            active_width = active_scope.register_width
            active_scope_public = active_scope.to_public_dict()
            device_channel = str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "")
            device_slave = getattr(_physical_gateway_target(device), "slave_id", PHYSICAL_SLAVE_ID)
            authorized_commands = [
                {**scope.to_public_dict(),
                 "device_id": device.id,
                 "firmware": device_firmware,
                 "protocol_version": device_protocol,
                 "gateway_channel": device_channel,
                 "slave_id": device_slave,
                 "command_type": {
                     COMMAND_REGISTER_ADDRESS: "prepare_unbalanced_support_mode",
                     OPERATING_MODE_REGISTER_ADDRESS: "prepare_operating_mode_transition",
                     PASSIVE_SCHEDULE_REGISTER_ADDRESS: (
                         "prepare_extended_passive_scheduling_block"
                         if scope.kind == "passive_schedule_extended"
                         else "prepare_combined_passive_target"),
                     REMOTE_POWER_BLOCK_ADDRESS: REMOTE_POWER_BLOCK_COMMAND_TYPE,
                     FEED_IN_LIMIT_ADDRESS: "prepare_ac_feed_in_limit_block",
                     REMOTE_ON_OFF_ADDRESS: "prepare_remote_on_off_control",
                     PEAK_SHAVING_ADDRESS: PEAK_SHAVING_COMMAND_TYPE,
                 }[scope.register_address],
                 "command_category": {
                     COMMAND_REGISTER_ADDRESS: "ac_power_regulation",
                     OPERATING_MODE_REGISTER_ADDRESS: "operating_mode_selection",
                     PASSIVE_SCHEDULE_REGISTER_ADDRESS: "passive_scheduling",
                     REMOTE_POWER_BLOCK_ADDRESS: "ac_power_regulation",
                     FEED_IN_LIMIT_ADDRESS: "ac_power_regulation",
                     REMOTE_ON_OFF_ADDRESS: "ac_power_regulation",
                     PEAK_SHAVING_ADDRESS: "ac_power_regulation",
                 }[scope.register_address]}
                for scope in physical_authorization.command_scopes]
        else:
            active_address = COMMAND_REGISTER_ADDRESS
            active_values = list(COMMAND_ALLOWED_VALUES)
            active_parameter = "unbalanced_support"
            active_category = "ac_power_regulation"
            active_width = 1
            active_scope_public = None
            device_channel = str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "")
            device_slave = getattr(_physical_gateway_target(device), "slave_id", PHYSICAL_SLAVE_ID)
            authorized_commands = []
            for policy in PHYSICAL_COMMAND_POLICIES:
                command_id = {
                    COMMAND_REGISTER_ADDRESS: "unbalanced_support",
                    OPERATING_MODE_REGISTER_ADDRESS: "operating_mode",
                    PASSIVE_SCHEDULE_REGISTER_ADDRESS: "passive_schedule",
                    REMOTE_POWER_BLOCK_ADDRESS: "remote_power_block",
                    FEED_IN_LIMIT_ADDRESS: "feed_in_limit",
                    REMOTE_ON_OFF_ADDRESS: "remote_on_off",
                    PEAK_SHAVING_ADDRESS: PEAK_SHAVING_COMMAND_ID,
                }.get(policy["register_address"])
                entry = {**policy}
                if policy["register_address"] == OPERATING_MODE_REGISTER_ADDRESS:
                    entry["allowed_values"] = list(
                        device_operating_mode_allowed_values(device))
                entry.update({
                    "device_id": device.id,
                    "firmware": device_firmware,
                    "protocol_version": device_protocol,
                    "gateway_channel": device_channel,
                    "slave_id": device_slave,
                    "available": bool(next(
                        (item for item in capabilities["commands"]
                         if item["id"] == command_id), {}).get(
                             "available", False)),
                })
                authorized_commands.append(entry)
        state_payload = {
            "contract": INTERACTIVE_CONTRACT,
            "research_only": True,
            "restoration_destination": (
                _session_restoration_destination(session)
                if isinstance(session, Mapping) else
                _device_restoration_destination(device)),
            "control_restoration_destination": (
                _session_restoration_destination(session)
                if isinstance(session, Mapping) else
                _device_restoration_destination(device)),
            "passive_charging_windows": {
                "gdes_w": 0,
                "blo_w": 0,
                "gdes_min_w": schedule_bounds["gdes_w"][0],
                "gdes_max_w": schedule_bounds["gdes_w"][1],
                "blo_min_w": schedule_bounds["blo_w"][0],
                "blo_max_w": schedule_bounds["blo_w"][1],
                "reviewed_bup_min_w": schedule_bounds["bup_w"][0],
                "reviewed_bup_max_w": schedule_bounds["bup_w"][1],
                "windows": [dict(item) for item in REVIEWED_PASSIVE_CHARGING_WINDOWS],
                "note": ("Prepared progressive Passive charging windows keep Gdes=0 W "
                         "and Blo=0 W; manual six-word 0x1187/6 controls expose Gdes "
                         f"{schedule_bounds['gdes_w'][0]}..{schedule_bounds['gdes_w'][1]} W, "
                         f"Blo {schedule_bounds['blo_w'][0]}..{schedule_bounds['blo_w'][1]} W and "
                         f"Bup {schedule_bounds['bup_w'][0]}..{schedule_bounds['bup_w'][1]} W "
                         "(Blo <= Bup) subject to active authorization bounds, BMS/current "
                         "limits and unchanged electrical protections."),
            },
            "manual_research": manual_research,
            "physical_control_locked": physical_authorization is None,
            "physical_write_authorized": physical_authorization is not None,
            "physical_transmission": False,
            "physical_command": {
                "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
                "authorized": physical_authorization is not None,
                "authorization_error": physical_auth_error,
                "authorization": (physical_authorization.to_public_dict()
                                  if physical_authorization is not None else None),
                "allowed_command": {
                    "device_id": device.id,
                    "firmware": device_firmware,
                    "protocol_version": device_protocol,
                    "gateway_channel": str(getattr(_physical_gateway_target(device), "gateway_channel", "") or ""),
                    "slave_id": getattr(_physical_gateway_target(device), "slave_id", PHYSICAL_SLAVE_ID),
                    "register_address": active_address,
                    "register_hex": f"0x{active_address:04X}",
                    "parameter": active_parameter,
                    "command_category": active_category,
                    "width": active_width,
                    "function_code": COMMAND_FUNCTION_CODE,
                    "allowed_values": active_values,
                    "scope": active_scope_public,
                },
                "allowed_commands": authorized_commands,
                "other_commands": "prepared_only_or_refused",
                "session_execution": (session.get("physical_execution")
                                      if session else None),
            },
            "device_id": device.id,
            "device_name": device.name,
            "model": getattr(device, "model", None),
            "firmware": device_firmware,
            "protocol_version": device_protocol or None,
            "control_allowed": forbidden is None,
            "control_forbidden_reason": forbidden["reason"] if forbidden else None,
            "control_enabled": bool(getattr(device, "control_enabled", True)),
            "control_capabilities": capabilities,
            "capabilities": capabilities,
            "firmware_semantics": firmware_semantics,
            "firmware_control_applicability": control_applicability_notes(
                device_firmware, device_protocol),
            "control_function_inventory": inventory,
            "parameters": parameters,
            "ac_power_regulation": ac_power_regulation,
            "remote_power_control": _public_remote_power_control(
                evidence, session, physical_authorization, proposed_values),
            "feed_in_limit_control": _public_feed_in_limit_control(
                evidence, session, physical_authorization, proposed_values,
                capabilities, limits=limits),
            "remote_on_off_control": _public_remote_on_off_control(
                evidence, session, physical_authorization, proposed_values,
                capabilities),
            "peak_shaving_control": _public_peak_shaving_control(
                evidence, session, physical_authorization, proposed_values,
                capabilities,
                physical_writes_enabled=self._peak_shaving_writes_enabled(device),
                current_mode=verified_mode_for_capabilities,
                persistent_configuration_accepted=self._peak_shaving_decision(
                    device)["persistent_configuration_accepted"],
                decision_reference=self._peak_shaving_decision(
                    device)["decision_reference"]),
            "ac_power_regulation_note": (
                "AC Power Regulation settings from manual V13.2 and protocol "
                "revisions. ARI and Labor actual readbacks are shown separately. "
                "Only mask-supported settings with verified persisted readbacks "
                "offer preparation-only proposals; PCC Power Bias is always "
                "read-only and must never be used to falsify PCC measurements or "
                "bypass export restrictions. Peak Shaving parameters without "
                "actual readback or with mask-unsupported addresses are read-only."),
            "command_readiness": command_readiness,
            "restrictions": restrictions,
            "categories": [
                {"key": key, "label": label}
                for key, label in CATEGORY_LABELS.items()
            ],
            "confirmations": {
                "unbalanced_support_0x1038": (
                    "read raw [1] enabled on ARI and Labor; Parallel Control "
                    "0x1035=0 on both; effective individual-phase behavior in "
                    "Self-use/Passive/Peak Shaving is unverified"),
                "operating_mode_0x1110": (
                    "ARI/Labor read 0 Self-use or 3 Passive as applicable; "
                    "verified physical command policy is FC16 0x1110 values "
                    "{0,3}, plus explicit device-specific {0,3,4} for accepted "
                    "reviewed ARI/Labor Mode 4 (ARI 2026-12-30 Passive-3 <-> "
                    "Peak-4 set/restore verified; thresholds and schedule "
                    "unchanged; electrical Peak Shaving response untested). "
                    "Entering Passive uses the stored schedule (zeros are active "
                    "setpoints, not neutral), timeout=0 disables automatic "
                    "fallback, restoration to 0 is an explicit inverse write, "
                    "and BMS/fault protections remain required"),
                "passive_schedule_0x1187": (
                    "Reviewed physical scheduling block is six-word 0x1187/6 FC16 "
                    "Gdes/Blo/Bup within explicit authorized bounds and requires "
                    "verified Passive Mode 3 first; ten-word 0x118D-0x1190 extension "
                    "is read-only preserved and not written. Watchdog timeout/action "
                    "remains stored 0/0 disabled/inert with no automatic fallback; "
                    "Gdes=0 targets zero grid exchange but does not guarantee zero "
                    "actual grid import. Restoration preserves original schedule "
                    "while Passive remains active then restores Self-use mode; if "
                    "schedule write fails verify unchanged schedule and restore "
                    "Self-use safely."),
                "delta_capacitors": "permanently connected; do not disconnect",
                "battery_charging_while_alarm_bit28_set_observed": True,
                "battery_charging_while_alarm_bit28_set_note": (
                    "Fresh snapshots show +90…+140 W charging with 0x9016 "
                    "word-0 bit 12 / combined bit 28 set. Firmware research "
                    "identifies this as 'Battery low-temperature charging "
                    "indication' with firmware-default hysteresis (not runtime "
                    "configuration). It is not an established unconditional "
                    "charging prohibition, not treated as harmless, and its "
                    "runtime permission interaction remains unverified."),
                "energy_origin_note": (
                    "Do not classify ordinary grid-powered battery charging as "
                    "successful experimental energy transfer. Do not infer energy "
                    "origin from individual negative phase readings alone; evaluate "
                    "the complete measured active-power balance using PCC phases/"
                    "total, experimental load/DC input, inverter AC phases/total, "
                    "PV contribution and DC battery power."),
                "confirmed_electrical_restrictions": (
                    [item for item in restrictions
                     if item.get("category") == "confirmed_electrical_restriction"]
                    or ["None confirmed in the latest physical snapshot; supported "
                        "fault words read zero, while BMS alarm word-0 bit 12 / "
                        "combined bit 28 ('Battery low-temperature charging "
                        "indication') is not treated as harmless or as an "
                        "unconditional charging prohibition."]),
            },
            "live": live,
            "live_summary": live_summary,
            "session": session_public,
            "session_active": session_public is not None,
            "recent_events": recent_events,
            "readiness": {
                "overall_status": readiness.get("overall_status"),
                "readiness_reasons": readiness.get("readiness_reasons") or [],
                "physical_control_locked": physical_authorization is None,
                "physical_write_authorized": physical_authorization is not None,
                "physical_transmission": False,
                "blockers": readiness.get("blockers") or [],
            },
            "notes": [
                "Editing a proposed value never transmits a physical command.",
                "Physical apply and restore remain restricted until command-specific "
                "firmware, electrical protection, authorization and gateway prerequisites "
                "are satisfied; see command_readiness per category.",
                "Delta capacitors must remain connected; software rollback is not "
                "an independent electrical shutdown.",
            ],
        }
        if summary:
            state_payload = _control_state_summary(state_payload, live_summary)
        return state_payload

    def _restoration_differences(self, session: Mapping[str, Any]) -> dict[str, Any]:
        original = session.get("original") or {}
        current = session.get("current_verified") or original
        mode_only = _session_mode_only_self_use(session)
        retained = set(PEAK_SHAVING_KEYS) if _session_peak_shaving_class_b(
            session) else set()
        if mode_only:
            # Mode-only destination restores Self-use (0) and never writes
            # Gdes/Blo/Bup or timeout/action; those values remain intentionally
            # unrestored and must not block session end.
            retained.update({
                "timeout_s", "timeout_action", "gdes_w", "blo_w", "bup_w",
                "allowed_feed_in_w", "allowed_grid_import_w",
            })
        differences = {}
        for key in RESEARCH_RESTORATION_TRACKED_KEYS:
            if key in retained:
                continue
            target = 0 if mode_only and key == "energy_storage_mode" \
                else original.get(key)
            if target != current.get(key):
                differences[key] = {"original": target,
                                    "current_verified": current.get(key)}
        return differences

    @staticmethod
    def _uncertain_writes(session: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        if not isinstance(session, Mapping):
            return []
        return [dict(item) for item in session.get("uncertain_physical_writes") or []
                if isinstance(item, Mapping)]

    @classmethod
    def _has_uncertain_writes(cls, session: Mapping[str, Any] | None) -> bool:
        return bool(cls._uncertain_writes(session))

    def _session_zero_physical_transmission_closure(
            self, session: Mapping[str, Any] | None) -> bool:
        """True only when a session can close safely without any restoration write.

        This is deliberately narrower than "no verified settings difference":
        any attempted/physical command count, transmission/uncertain audit row,
        uncertain write, unresolved recovery reconciliation or changed tracked
        value keeps the normal authorization/restoration protections in force.
        """
        if not isinstance(session, Mapping):
            return False
        if session.get("recovery_requires_reconciliation"):
            return False
        if self._restoration_differences(session):
            return False
        if self._uncertain_writes(session):
            return False
        for execution_key in ("physical_execution", "restoration_execution"):
            execution = session.get(execution_key)
            if execution is None:
                continue
            if not isinstance(execution, Mapping):
                return False
            count = execution.get("command_count", 0)
            if isinstance(count, bool) or not isinstance(count, int) or count != 0:
                return False
        for flag in ("remote_on_off_used", "feed_in_limit_used",
                     "extended_schedule_used", "peak_shaving_thresholds_used"):
            if bool(session.get(flag)):
                return False
        audit_session_id = session.get("audit_session_id")
        if audit_session_id:
            audit_path = Path(_control_audit_path(self.runtime))
            if not audit_path.is_file():
                return False
            try:
                store = self._open_audit()
                try:
                    if store.session(audit_session_id) is None:
                        return False
                    for row in store.physical_commands(audit_session_id):
                        if row.get("physical_transmission") is True:
                            return False
                        transmission = row.get("transmission_result")
                        if isinstance(transmission, str):
                            try:
                                transmission = json.loads(transmission)
                            except (TypeError, ValueError):
                                transmission = {}
                        if isinstance(transmission, Mapping) and \
                                transmission.get("outcome_unknown") is True:
                            return False
                finally:
                    store.close()
            except Exception:
                return False
        return True

    def _register_uncertain_write(
            self, session: dict[str, Any], *, register: int, width: int,
            action: str, status: str, error_category: str | None,
            proposed_value: Any, last_verified_value: Any,
            readback: Any = None, transmission: Any = None) -> None:
        entry = {
            "register_address": register,
            "register_width": width,
            "action": action,
            "status": status,
            "error_category": error_category,
            "proposed_value": proposed_value,
            "last_verified_value": last_verified_value,
            "readback": readback,
            "physical_transmission": bool(
                (transmission or {}).get("physical_transmission", False)),
            "outcome_unknown": bool((transmission or {}).get("outcome_unknown", False)),
            "recorded_at": iso_now(),
            "no_automatic_retry": True,
        }
        with self._lock:
            existing = [
                item for item in session.get("uncertain_physical_writes") or []
                if not (isinstance(item, Mapping) and
                        item.get("register_address") == register and
                        item.get("register_width") == width)]
            existing.append(entry)
            session["uncertain_physical_writes"] = existing

    def _clear_uncertain_write(
            self, session: dict[str, Any], register: int, width: int) -> None:
        with self._lock:
            session["uncertain_physical_writes"] = [
                item for item in session.get("uncertain_physical_writes") or []
                if not (isinstance(item, Mapping) and
                        item.get("register_address") == register and
                        item.get("register_width") == width)]

    def _restoration_steps_needed(self, session: Mapping[str, Any]) -> int:
        original = session.get("original") or {}
        current = session.get("current_verified") or original
        return len(_restoration_step_kinds(
            original, current,
            peak_class_b_restore=_session_peak_shaving_class_b(session),
            restoration_destination=_session_restoration_destination(session)))

    def _command_budget_breakdown(self, session: Mapping[str, Any] | None,
                                  authorization) -> dict[str, Any]:
        """Authoritative command budget split for the operator header.

        ``commands_remaining`` retains its historical meaning (authorized total
        minus consumed). The explicit experimental/restoration split reflects
        the restoration writes required by the current verified state. Each
        Apply still re-evaluates the projected post-proposal restoration
        reserve in the backend preflight.
        """
        if authorization is None:
            return {
                "available": False,
                "purpose": None,
                "total_authorized": None,
                "commands_consumed": 0,
                "commands_available_for_experiments": 0,
                "commands_reserved_for_restoration": 0,
                "restoration_commands_required": 0,
                "total_remaining_capacity": 0,
                "commands_remaining": 0,
                "restoration_only": False,
                "reservation_active": False,
                "reserve_basis": "no_authorization",
                "note": "No active physical command authorization.",
            }
        restoration_grant = authorization.purpose == "restore_only"
        total = min(int(authorization.max_commands), MAX_SESSION_COMMANDS)
        execution_key = ("restoration_execution" if restoration_grant
                         else "physical_execution")
        execution = ((session or {}).get(execution_key) or {})
        consumed = int(execution.get("command_count", 0)) if session else 0
        remaining = max(0, total - consumed)
        required = (self._restoration_steps_needed(session)
                    if session is not None else 0)
        if restoration_grant:
            reserved = remaining
            experimental = 0
            reserve_basis = "restoration_only_grant"
        else:
            reserved = min(required, remaining)
            experimental = max(0, remaining - required)
            reserve_basis = "current_restoration_plan"
        reservation_active = bool(
            remaining > 0 and
            (restoration_grant or (required > 0 and experimental == 0)))
        return {
            "available": True,
            "purpose": authorization.purpose,
            "total_authorized": total,
            "commands_consumed": consumed,
            "commands_available_for_experiments": experimental,
            "commands_reserved_for_restoration": reserved,
            "restoration_commands_required": required,
            "total_remaining_capacity": remaining,
            "commands_remaining": remaining,
            "restoration_only": bool(restoration_grant or (
                session is not None and required > 0 and
                experimental == 0 and remaining > 0)),
            "reservation_active": reservation_active,
            "reserve_basis": reserve_basis,
            "note": (
                "Commands reserved for restoration are derived from the "
                "current verified state; every Apply rechecks the projected "
                "post-proposal restoration reserve and all mandatory backend "
                "preflight checks."),
        }

    def _command_permission_payload(
            self, device, session: Mapping[str, Any] | None, authorization,
            auth_error, *,
            budget: Mapping[str, Any],
            restoration: Mapping[str, Any],
            capabilities: Mapping[str, Any],
            now: datetime) -> dict[str, Any]:
        """Backend-authoritative pre-Apply/Restore permission summary.

        This exposes only definitive restrictions already known to the backend.
        A non-blocked Apply remains subject to the unchanged mandatory backend
        preflight. Restore is never blocked by an experimental budget/authority
        restriction here; the explicit restoration-only authorization workflow
        remains available from the frontend.
        """
        forbidden = self._forbidden(device)
        write_path = capabilities.get("write_path") or capabilities.get(
            "transport") or {}
        write_available = bool(
            write_path.get("available", capabilities.get(
                "transport", {}).get("available", False)))

        def block(code: str, reason: str) -> dict[str, str]:
            return {"code": code, "reason": reason}

        apply_block = None
        if forbidden is not None:
            apply_block = block(
                "control_forbidden",
                forbidden.get("reason") or
                "Physical control is unavailable for this inverter.")
        elif not write_available:
            reason = str(write_path.get("reason") or
                         capabilities.get("transport", {}).get("reason") or
                         "no verified physical write transport")
            apply_block = block(
                "physical_write_unavailable",
                "Physical writes are unavailable: " +
                reason.replace("_", " ") + ".")
        elif session is None:
            if authorization is None:
                if auth_error:
                    apply_block = block(
                        "physical_authorization_invalid",
                        "Authorization file is invalid: " + str(auth_error))
                else:
                    apply_block = block(
                        "authorization_required",
                        "Authorization and an active session are required.")
            else:
                apply_block = block(
                    "session_inactive",
                    "Start the session to enable experimental Apply controls.")
        elif session.get("recovery_requires_reconciliation"):
            apply_block = block(
                "recovered_session_restoration_only",
                "Recovered session requires fresh readback reconciliation; "
                "experimental Apply is disabled.")
        elif self._has_uncertain_writes(session):
            apply_block = block(
                "uncertain_physical_write_requires_reconciliation",
                "Uncertain physical write requires reconciliation; "
                "Restore & finish remains available.")
        elif authorization is None:
            apply_block = block(
                "physical_authorization_invalid" if auth_error
                else "physical_authorization_missing",
                ("Authorization is invalid or expired. "
                 "Restore & finish remains available.")
                if auth_error else
                ("Authorization is missing or expired. "
                 "Restore & finish remains available."))
        elif authorization.purpose == "restore_only":
            apply_block = block(
                "restoration_only_authorization",
                "Restoration-only authorization — experimental Apply is disabled.")
        else:
            execution = session.get("physical_execution") or {}
            bound = (not execution.get("authorization_id") or
                     execution.get("authorization_id") ==
                     authorization.authorization_id)
            if not bound:
                apply_block = block(
                    "physical_authorization_session_mismatch",
                    "Authorization is bound to a different session. "
                    "Restore & finish remains available.")
            else:
                started = parse_timestamp(
                    execution.get("started_at") or session.get("started_at"))
                limit_duration = min(
                    int(authorization.max_session_duration_s),
                    MAX_SESSION_DURATION_S)
                elapsed = ((now - started).total_seconds()
                           if started is not None else None)
                expires = parse_timestamp(authorization.expires_at)
                auth_remaining = ((expires - now).total_seconds()
                                  if expires is not None else None)
                session_remaining = (limit_duration - elapsed
                                     if elapsed is not None else None)
                time_remaining = min(
                    value for value in (auth_remaining, session_remaining)
                    if value is not None) if (
                        auth_remaining is not None or
                        session_remaining is not None) else None
                if elapsed is not None and elapsed > limit_duration:
                    apply_block = block(
                        "physical_session_duration_exceeded",
                        "Session duration reached — experimental Apply "
                        "stopped; Restore & finish remains available.")
                elif (time_remaining is not None and
                      time_remaining <= RESTORATION_TIME_RESERVE_S):
                    apply_block = block(
                        "restoration_time_reserved",
                        "Restoration time reserve: insufficient session or "
                        "authorization time remains for an experimental change.")
                elif (budget.get("commands_consumed", 0) >=
                      (budget.get("total_authorized") or 0)):
                    apply_block = block(
                        "physical_command_budget_exhausted",
                        "Command budget exhausted — restoration required.")
                elif budget.get(
                        "commands_available_for_experiments", 0) <= 0:
                    if (restoration.get("required") or
                            budget.get("commands_reserved_for_restoration", 0) > 0):
                        apply_block = block(
                            "restoration_command_budget_reserved",
                            "Remaining command budget is reserved for "
                            "restoration — restoration only.")
                    else:
                        apply_block = block(
                            "physical_command_budget_exhausted",
                            "Command budget exhausted.")

        restore_block = None
        if forbidden is not None:
            restore_block = block(
                "control_forbidden",
                forbidden.get("reason") or
                "Physical control is unavailable for this inverter.")
        elif not write_available:
            reason = str(write_path.get("reason") or
                         capabilities.get("transport", {}).get("reason") or
                         "no verified physical write transport")
            restore_block = block(
                "physical_write_unavailable",
                "Physical writes are unavailable: " +
                reason.replace("_", " ") + ".")
        elif session is None:
            restore_block = block(
                "session_inactive",
                "No active session to restore and finish.")

        scopes = []
        if authorization is not None:
            labels = {
                "unbalanced_support": "Unbalanced Support",
                "operating_mode": "Operating mode",
                "passive_schedule": "Passive schedule",
                "passive_schedule_extended": "Extended Passive schedule",
                "remote_power_block": "Inverter AC regulation block",
                "feed_in_limit": "Feed-in limitation",
                "remote_on_off": "Remote on/off",
                "peak_shaving_thresholds": "Peak Shaving thresholds",
            }
            for scope in authorization.command_scopes:
                scopes.append({
                    "kind": scope.kind,
                    "label": labels.get(scope.kind, scope.kind.replace("_", " ")),
                    "register_hex": f"0x{scope.register_address:04X}",
                    "width": scope.register_width,
                })
        return {
            "apply": {
                "blocked": apply_block is not None,
                "allowed_subject_to_preflight": apply_block is None,
                "preflight_required": True,
                "blocker_code": (apply_block or {}).get("code"),
                "reason": ((apply_block or {}).get("reason") or
                           "Available subject to command preflight."),
            },
            "restore": {
                "blocked": restore_block is not None,
                "allowed_subject_to_preflight": restore_block is None,
                "preflight_required": True,
                "blocker_code": (restore_block or {}).get("code"),
                "reason": ((restore_block or {}).get("reason") or
                           "Available subject to restoration authorization "
                           "and readback preflight."),
                "requires_renewal": bool(
                    restoration.get("renewal_available")),
            },
            "effective_scopes": scopes,
        }

    @staticmethod
    def _command_duration(outcome: Mapping[str, Any],
                          action: str) -> tuple[float | None, str | None]:
        timing = outcome.get("timing")
        if not isinstance(timing, Mapping):
            return None, None
        total = timing.get("total_s")
        prep = timing.get("request_preparation_s")
        total_ok = isinstance(total, (int, float)) and not isinstance(total, bool)
        prep_ok = isinstance(prep, (int, float)) and not isinstance(prep, bool)
        if action == "restore" and total_ok and prep_ok:
            return round(float(prep) + float(total), 3), (
                "restoration_request_preparation_plus_total")
        if total_ok:
            return round(float(total), 3), "total_s"
        return None, None

    def _latest_command_from_outcome(self, action: str,
                                     outcome: Mapping[str, Any]) -> dict[str, Any]:
        status = str(outcome.get("status") or "")
        request_status = str(outcome.get("request_status") or "")
        error_category = outcome.get("error_category")
        result_classification = outcome.get("result_classification")
        readback = outcome.get("readback")
        readback = readback if isinstance(readback, Mapping) else {}
        readback_match = readback.get("match")
        physical_transmission = bool(outcome.get("physical_transmission"))
        executed = bool(outcome.get("executed"))
        outcome_unknown = bool(outcome.get("outcome_unknown")) or \
            "OUTCOME_UNKNOWN" in status
        blockers = [dict(item) for item in outcome.get("blockers") or []
                    if isinstance(item, Mapping)]
        blocker_codes = [str(item.get("code")) for item in blockers
                         if item.get("code")]
        if status == "ALREADY_ORIGINAL_NO_WRITE":
            kind = "already_original"
        elif (outcome_unknown or status == "PHYSICAL_READBACK_MISMATCH" or
              error_category == "readback_mismatch"):
            kind = "uncertain"
        elif request_status == "success":
            kind = "verified"
        elif physical_transmission or executed:
            kind = "failed"
        else:
            kind = "refused"
        labels = {
            ("apply", "verified"): "Applied · readback verified",
            ("restore", "verified"): "Restoration verified · readback verified",
            ("apply", "already_original"): "Already original · no write",
            ("restore", "already_original"): "Already original · no write",
            ("apply", "uncertain"): "Outcome uncertain · verify readback",
            ("restore", "uncertain"): "Restoration outcome uncertain · verify readback",
            ("apply", "failed"): "Command failed · verify readback",
            ("restore", "failed"): "Restoration failed · verify readback",
            ("apply", "refused"): "Refused · no command sent",
            ("restore", "refused"): "Restoration refused · no command sent",
        }
        duration_s, duration_basis = self._command_duration(outcome, action)
        return {
            "available": True,
            "action": action,
            "outcome": kind,
            "label": labels.get((action, kind), kind.replace("_", " ")),
            "status": status or None,
            "request_status": request_status or None,
            "error_category": error_category,
            "result_classification": result_classification,
            "message": outcome.get("message") or outcome.get("error_message"),
            "blockers": blockers,
            "blocker_codes": blocker_codes,
            "executed": executed,
            "physical_transmission": physical_transmission,
            "outcome_unknown": outcome_unknown,
            "readback_match": readback_match,
            "requested_at": outcome.get("requested_at"),
            "duration_s": duration_s,
            "duration_basis": duration_basis,
            "timing": dict(outcome.get("timing")) if isinstance(
                outcome.get("timing"), Mapping) else None,
        }

    @staticmethod
    def _fallback_command_from_events(
            recent_events: Sequence[Mapping[str, Any]] | None
    ) -> tuple[str, dict[str, Any]] | None:
        if not recent_events:
            return None
        success_statuses = {
            "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED",
            "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED",
            "ALREADY_ORIGINAL_NO_WRITE",
        }
        for event in recent_events:
            if not isinstance(event, Mapping):
                continue
            event_type = event.get("event_type")
            payload = event.get("payload")
            payload = payload if isinstance(payload, Mapping) else {}
            if event_type == "interactive_control_apply_requested":
                status = str(payload.get("status") or "")
                synthetic = {
                    "request_status": ("success" if status in success_statuses
                                       else "failure"),
                    "status": status,
                    "error_category": payload.get("error_category"),
                    "result_classification": payload.get(
                        "result_classification"),
                    "message": payload.get("error_message"),
                    "blockers": payload.get("blockers") or [],
                    "executed": bool(payload.get("executed")),
                    "physical_transmission": bool(
                        status == "PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED"),
                    "timing": payload.get("timing"),
                }
                return "apply", synthetic
            if event_type == "interactive_control_restore_requested":
                status = str(payload.get("status") or "")
                synthetic = {
                    "request_status": ("success" if status in success_statuses
                                       else "failure"),
                    "status": status,
                    "error_category": payload.get("error_category"),
                    "result_classification": payload.get(
                        "result_classification"),
                    "message": payload.get("summary"),
                    "blockers": [
                        {"code": code} for code in
                        (payload.get("blocker_codes") or []) if code],
                    "executed": bool(payload.get("executed")),
                    "physical_transmission": bool(
                        status in success_statuses and
                        status != "ALREADY_ORIGINAL_NO_WRITE"),
                    "restoration_verified": bool(
                        status in (
                            "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED",
                            "ALREADY_ORIGINAL_NO_WRITE")),
                    "timing": payload.get("timing"),
                    "requested_at": event.get("created_at"),
                }
                return "restore", synthetic
            if event_type in (
                    "physical_restoration_sequence_completed",
                    "physical_restoration_sequence_failed"):
                status = str(payload.get("status") or "")
                completed = (event_type ==
                             "physical_restoration_sequence_completed")
                synthetic = {
                    "request_status": "success" if completed else "failure",
                    "status": status,
                    "result_classification": payload.get(
                        "result_classification"),
                    "restoration_verified": bool(
                        payload.get("restoration_verified")),
                    "physical_transmission": bool(
                        payload.get("physical_transmission")),
                    "executed": bool(payload.get("physical_transmission")),
                    "message": payload.get("summary"),
                    "blockers": [],
                    "timing": payload.get("timing"),
                    "requested_at": event.get("created_at"),
                }
                return "restore", synthetic
        return None

    def _latest_command_payload(
            self, session: Mapping[str, Any] | None,
            recent_events: Sequence[Mapping[str, Any]] | None = None
    ) -> dict[str, Any]:
        candidates = []
        if isinstance(session, Mapping):
            for action, key in (("apply", "last_apply"),
                                ("restore", "last_restore")):
                outcome = session.get(key)
                if not isinstance(outcome, Mapping):
                    continue
                stamp = parse_timestamp(outcome.get("requested_at"))
                if stamp is None:
                    stamp = datetime.min.replace(tzinfo=timezone.utc)
                candidates.append((stamp, 1 if action == "restore" else 0,
                                   action, outcome))
        if candidates:
            _stamp, _order, action, outcome = max(
                candidates, key=lambda item: (item[0], item[1]))
            return self._latest_command_from_outcome(action, outcome)
        fallback = (self._fallback_command_from_events(recent_events)
                    if session is None else None)
        if fallback is not None:
            action, outcome = fallback
            return self._latest_command_from_outcome(action, outcome)
        return {
            "available": False,
            "action": None,
            "outcome": None,
            "label": "No command yet",
            "status": None,
            "request_status": None,
            "error_category": None,
            "result_classification": None,
            "message": None,
            "blockers": [],
            "blocker_codes": [],
            "executed": False,
            "physical_transmission": False,
            "outcome_unknown": False,
            "readback_match": None,
            "requested_at": None,
            "duration_s": None,
            "duration_basis": None,
            "timing": None,
        }

    def _operator_status_payload(
            self, device, session: Mapping[str, Any] | None, authorization,
            auth_error, *,
            budget: Mapping[str, Any],
            permission: Mapping[str, Any],
            restoration: Mapping[str, Any],
            latest_command: Mapping[str, Any],
            guard: Mapping[str, Any] | None = None) -> dict[str, Any]:
        forbidden = self._forbidden(device)
        experimental = budget.get("commands_available_for_experiments", 0)
        reserved = budget.get("commands_reserved_for_restoration", 0)
        latest_outcome = latest_command.get("outcome")
        latest_action = latest_command.get("action")
        guard = guard if isinstance(guard, Mapping) else {}

        def payload(state, label, detail, tone):
            return {
                "contract": "control_operator_status_v1",
                "state": state,
                "label": label,
                "detail": detail,
                "tone": tone,
            }

        if forbidden is not None:
            return payload(
                "forbidden", "Control unavailable",
                forbidden.get("reason") or
                "Physical control is unavailable for this inverter.", "danger")
        if guard.get("blocked"):
            guard_reason = str(
                guard.get("reason") or
                "EMS handover required before manual control.")
            if session is None:
                return payload(
                    "manual_handover_required", "Manual takeover required",
                    guard_reason + " Then authorize and start a manual session.",
                    "warning")
            if not (restoration.get("required") and
                    (restoration.get("restore_available") or
                     restoration.get("renewal_available"))):
                return payload(
                    "active_blocked", "Manual takeover required",
                    guard_reason, "warning")
        if session is None:
            if authorization is not None:
                if authorization.purpose == "restore_only":
                    return payload(
                        "restoration_only", "Restoration only",
                        f"{experimental} experimental commands available · "
                        f"{reserved} reserved for restoration.", "warning")
                return payload(
                    "authorized_inactive", "Authorized — session inactive",
                    "Start the session to unlock controls and begin an "
                    "authorized experiment.", "accent")
            if (latest_action == "restore" and latest_outcome == "verified"):
                return payload(
                    "restoration_verified",
                    "Restoration successfully verified",
                    "Captured original configuration was restored and "
                    "verified by immediate readback.", "good")
            if auth_error:
                return payload(
                    "locked", "Locked — authorization required",
                    "Authorization file invalid: " + str(auth_error),
                    "neutral")
            return payload(
                "locked", "Locked — authorization required",
                "Authorize and start a session to enable experimental commands.",
                "neutral")

        renewal_reason = restoration.get("renewal_reason")
        renewal_messages = {
            "command_budget_exhausted": (
                "Original settings differ and the command budget is "
                "exhausted. Authorize restoration only to restore and finish."),
            "authorization_invalid_or_expired": (
                "Original settings differ and the authorization is invalid or "
                "expired. Authorize restoration only to restore and finish."),
            "authorization_missing": (
                "Original settings differ and no authorization is present. "
                "Authorize restoration only to restore and finish."),
            "session_time_or_authorization_expired": (
                "Original settings differ and session/authorization time is "
                "exhausted. Authorize restoration only to restore and finish."),
            "gateway_unavailable": (
                "Gateway status is temporarily unavailable; restoration "
                "authorization could not yet be validated."),
        }
        if latest_outcome in ("uncertain", "failed"):
            return payload(
                "failed_or_uncertain", "Failed or uncertain command outcome",
                latest_command.get("message") or
                "Verify physical readback and restore if required.",
                "danger")
        if restoration.get("required") and restoration.get("renewal_available"):
            return payload(
                "restoration_required", "Restoration required",
                renewal_messages.get(
                    renewal_reason,
                    "Original settings differ and require restoration "
                    "authorization before the session can finish."),
                "warning")
        if authorization is not None and authorization.purpose == "restore_only":
            return payload(
                "restoration_only", "Restoration only",
                f"{experimental} experimental commands available · "
                f"{reserved} reserved for restoration. Restore & finish "
                "remains available.", "warning")
        if budget.get("restoration_only") and restoration.get("required"):
            return payload(
                "restoration_only", "Restoration only",
                f"{experimental} experimental commands available · "
                f"{reserved} reserved for restoration. Restore & finish "
                "remains available.", "warning")
        if (latest_action == "restore" and
                latest_outcome in ("verified", "already_original") and
                not restoration.get("required")):
            return payload(
                "restoration_verified",
                "Restoration successfully verified",
                "Exact captured original configuration restored and verified "
                "by immediate readback.", "good")
        if permission.get("apply", {}).get("blocked"):
            return payload(
                "active_blocked", "Active — command temporarily blocked",
                permission.get("apply", {}).get("reason") or
                "Backend command permission is temporarily blocked.",
                "warning")
        return payload(
            "active_available",
            "Active — commands available subject to preflight",
            "Each Apply rechecks electrical readiness, protections, "
            "authorization and restoration reserve.", "accent")

    def _authorization_can_complete_restoration(
        self, session: Mapping[str, Any] | None,
        authorization, now: datetime | None = None,
    ) -> bool:
        if session is None or authorization is None:
            return False
        steps = self._restoration_steps_needed(session)
        uncertain = self._has_uncertain_writes(session)
        if steps <= 0 and not uncertain:
            return False
        now = now or datetime.now(timezone.utc)
        if authorization.purpose == "restore_only":
            exact = _session_restoration_exact(session)
            if (authorization.recovery_session_id != session.get("session_id") or
                    authorization.recovery_snapshot_sha256 !=
                    session.get("snapshot_integrity_sha256") or
                    authorization.recovery_original != exact):
                return False
            execution = session.get("restoration_execution") or {}
        else:
            execution = session.get("physical_execution") or {}
        if execution.get("authorization_id") != authorization.authorization_id:
            return False
        count = int(execution.get("command_count", 0))
        command_limit = min(int(authorization.max_commands),
                            MAX_SESSION_COMMANDS)
        if steps > 0 and count + steps > command_limit:
            return False
        expires = parse_timestamp(authorization.expires_at)
        started = parse_timestamp(execution.get("started_at"))
        if expires is None or started is None:
            return False
        if authorization.purpose == "restore_only":
            duration_limit = min(int(authorization.max_session_duration_s),
                                 MAX_SESSION_DURATION_S)
            remaining = min(
                (expires - now).total_seconds(),
                duration_limit - (now - started).total_seconds())
        else:
            # Experimental authorization validity covers the selected session
            # duration plus a bounded restoration allowance. Restoration
            # remains available through that allowance after the operational
            # session duration; experimental Apply still stops at the session
            # duration / reserve.
            remaining = (expires - now).total_seconds()
        return remaining > RESTORATION_TIME_RESERVE_S

    def _restoration_renewal_state(self, session, authorization, auth_error,
                                   auth_error_info=None):
        if (session is None or not session.get("snapshot_complete") or
                not session.get("snapshot_integrity_sha256") or
                (not self._restoration_differences(session) and
                 not self._has_uncertain_writes(session))):
            return False, None
        now = datetime.now(timezone.utc)
        if self._authorization_can_complete_restoration(
                session, authorization, now):
            return False, None
        if auth_error is not None:
            if isinstance(auth_error_info, Mapping) and \
                    auth_error_info.get("category") == "gateway_status_unavailable":
                return False, "gateway_unavailable"
            return True, "authorization_invalid_or_expired"
        if authorization is None:
            return True, "authorization_missing"
        if authorization.purpose == "restore_only":
            exact = _session_restoration_exact(session)
            if (authorization.recovery_session_id != session.get("session_id") or
                    authorization.recovery_snapshot_sha256 !=
                    session.get("snapshot_integrity_sha256") or
                    authorization.recovery_original != exact):
                return True, "authorization_invalid_or_expired"
            execution = session.get("restoration_execution") or {}
        else:
            execution = session.get("physical_execution") or {}
        steps = self._restoration_steps_needed(session)
        command_limit = min(int(authorization.max_commands),
                            MAX_SESSION_COMMANDS)
        if (int(execution.get("command_count", 0)) + steps >
                command_limit):
            return True, "command_budget_exhausted"
        return True, "session_time_or_authorization_expired"

    def _authorization_template_candidates(self, device=None) -> tuple[Path, ...]:
        if self.physical_authorization_template_path is not None:
            return (Path(self.physical_authorization_template_path).expanduser(),)
        device_id = getattr(device, "id", None)
        if not device_id:
            return (authorization_template_directory(
                authorization_base=self.physical_authorization_path) /
                "physical-authorization-template.json",)
        return authorization_template_candidates(
            str(device_id),
            authorization_base=self.physical_authorization_path)

    def _authorization_template_file(self, device=None) -> Path:
        candidates = self._authorization_template_candidates(device)
        existing = [path for path in candidates if path.is_file()]
        if existing:
            return existing[0]
        device_id = getattr(device, "id", None)
        if str(device_id) == ARI_DEVICE_ID and len(candidates) > 1:
            # Preserve the historical ARI default filename when neither file
            # exists yet; canonical device-specific naming remains supported.
            return candidates[-1]
        return candidates[0]

    def _load_authorization_template(self, device=None) -> dict[str, Any]:
        device_id = getattr(device, "id", None)
        candidates = self._authorization_template_candidates(device)
        existing = [path for path in candidates if path.is_file()]
        if not existing:
            expected = ", ".join(str(path) for path in candidates)
            selected = str(device_id) if device_id else "unknown device"
            raise PhysicalCommandError(
                "Physical authorization template is not configured on this "
                f"workstation for selected inverter {selected!r}. Expected "
                f"workstation-local template: {expected}. Create a local "
                "owner-only template for this inverter; do not copy an active "
                "authorization file.")
        active_path = (authorization_path_for(device.id,
                                              self.physical_authorization_path)
                       if device is not None else None)
        if active_path is not None:
            active_resolved = active_path.expanduser().resolve(strict=False)
            if any(path.expanduser().resolve(strict=False) == active_resolved
                   for path in existing):
                raise PhysicalCommandError(
                    "Physical authorization template must be separate from the "
                    "active authorization file")
        template_device = (_physical_gateway_device(device)
                           if device is not None else None)
        loaded = []
        for path in existing:
            loaded.append((path, read_authorization_template(
                path, device=template_device,
                expected_device_id=(str(device_id) if device_id else None))))
        if len(loaded) > 1:
            first = loaded[0][1]
            if any(payload != first for _path, payload in loaded[1:]):
                paths = ", ".join(str(path) for path, _payload in loaded)
                raise PhysicalCommandError(
                    "Conflicting physical authorization templates for selected "
                    f"inverter {str(device_id)!r} on this workstation: {paths}. "
                    "Remove the obsolete duplicate or set an explicit template "
                    "path.")
            # Identical duplicate files are unambiguous; use canonical first.
        return dict(loaded[0][1])

    def _extended_schedule_authorization_capability(
            self, device=None, *, _probe_result=None) -> dict[str, Any]:
        semantics_resolved = bool(getattr(
            self, "extended_schedule_semantics_resolved",
            EXTENDED_PASSIVE_SEMANTICS_RESOLVED))
        probe_result = (_probe_result if _probe_result is not None
                        else self._probe_gateway_capability_result(device))
        gateway_verified = False
        gateway_status = "not_verified"
        gateway_reason = "deployed_gateway_extended_command_rule_not_verified"
        if probe_result is not None and device is not None:
            if isinstance(probe_result, bool):
                gateway_verified = probe_result
                gateway_status = ("verified_supported" if gateway_verified
                                  else "verified_unsupported")
            else:
                capability = gateway_status_command_capability(
                    probe_result, "passive_schedule_extended",
                    device=_physical_gateway_device(device))
                gateway_verified = bool(capability.get("available"))
                gateway_status = capability.get("status") or "not_verified"
                if not gateway_verified:
                    gateway_reason = (
                        capability.get("reason") or
                        "deployed_gateway_does_not_advertise_ten_word_extended_command_rule")
        reasons = []
        if not semantics_resolved:
            reasons.append("ten_word_0x118D_0x118F_physical_semantics_unresolved")
        if not gateway_verified:
            reasons.append(gateway_reason)
        available = bool(semantics_resolved and gateway_verified)
        return {
            "field_supported": True,
            "explicit_opt_in": True,
            "default_enabled": False,
            "physical_semantics_resolved": semantics_resolved,
            "gateway_rule_verified": gateway_verified,
            "gateway_status": gateway_status,
            "available": available,
            "offered": available,
            "status": ("available" if available else
                       "unsupported" if not semantics_resolved else
                       "unavailable"),
            "reason": "; ".join(reasons) if reasons else None,
        }

    def _feed_in_limit_authorization_capability(
            self, device=None, *, capabilities=None, authorization=None
            ) -> dict[str, Any]:
        available = False
        reasons: list[str] = []
        capabilities = (capabilities if isinstance(capabilities, Mapping)
                        else (self._capabilities_for(
                            device, authorization=authorization)
                              if device is not None else {}))
        command = next((item for item in capabilities.get("commands") or ()
                        if item.get("id") == "feed_in_limit"), None) or {}
        function = next((item for item in capabilities.get("functions") or ()
                         if item.get("id") == "feed_in_limit"), None) or {}
        gateway_available = command.get("gateway_capability_available")
        gateway_status = command.get("gateway_capability_status")
        gateway_reason = command.get("gateway_capability_reason")
        gateway_observed_at = command.get("gateway_capability_observed_at")
        if device is None:
            reasons.append("device_required")
        elif not bool(getattr(device, "control_enabled", True)):
            reasons.append("control_disabled_for_device")
        elif not command.get("firmware_supported"):
            reasons.append("firmware_command_support_unverified")
        elif not command.get("implemented"):
            reasons.append("command_not_implemented")
        elif not command.get("firmware_registered"):
            reasons.append("firmware_profile_does_not_define_command")
        elif not command.get("transport_supported"):
            reasons.append("physical_write_transport_unavailable")
        elif command.get("capability_mask") == "declared_unsupported":
            reasons.append("capability_mask_declares_register_unsupported")
        elif not command.get("commissioned"):
            reasons.append("device_not_physically_commissioned")
        elif gateway_available is not True:
            reasons.append("Gateway support unavailable: " + str(
                gateway_reason or gateway_status or "deployed_gateway_command_rule_not_verified"))
        else:
            available = True
        return {
            "field_supported": True,
            "explicit_opt_in": True,
            "default_enabled": False,
            "software_implemented": bool(command.get("software_implemented")),
            "gateway_capability_available": bool(gateway_available),
            "gateway_capability_status": gateway_status,
            "gateway_capability_reason": gateway_reason,
            "gateway_capability_observed_at": gateway_observed_at,
            "gateway_rule_verified": gateway_available is True,
            "operating_mode_applicability_verified": bool(
                function.get("operating_mode_applicability_verified")),
            "physical_commissioning_completed": bool(
                command.get("physical_commissioning_completed")),
            "physical_command_verified": bool(
                command.get("physical_command_verified")),
            "restoration_verified": bool(
                command.get("restoration_verified")),
            "active_authorization_available": bool(
                command.get("active_authorization_available")),
            "operating_mode_qualification": function.get(
                "operating_mode_qualification"),
            "operating_mode_qualifications": function.get(
                "operating_mode_qualifications") or {},
            "bounds": _effective_feed_in_limit_bounds(
                _theme_limit_values(getattr(self.runtime, "ems_config", None))),
            "bounds_source": "reviewed_documentary_and_ems_research_bounds",
            "available": available,
            "offered": available,
            "status": "available" if available else "unavailable",
            "gateway_message": ("Gateway support available" if available
                                else "Gateway support unavailable"),
            "reason": "; ".join(reasons) if reasons else None,
            "physical_commissioning_status": command.get(
                "physical_commissioning_status"),
            "semantics_note": (
                "Exact atomic 0x1023/2 block; power restricted to the displayed "
                "effective 100 W-step bounds (preserving existing EMS research "
                "limit). Only reviewed modes 0 disabled and 1 default "
                "feed-in/anti-backflow are available; unresolved modes 2/3 are "
                "not offered. ARI Passive is available only as an explicitly "
                "qualified experimental control: command/readback/restore "
                "verified, electrical effectiveness unverified, not proven "
                "curtailment."),
        }

    def _remote_on_off_authorization_capability(
            self, device=None, *, capabilities=None, authorization=None
            ) -> dict[str, Any]:
        available = False
        reasons: list[str] = []
        capabilities = (capabilities if isinstance(capabilities, Mapping)
                        else (self._capabilities_for(
                            device, authorization=authorization)
                              if device is not None else {}))
        command = next((item for item in capabilities.get("commands") or ()
                        if item.get("id") == "remote_on_off"), None) or {}
        function = next((item for item in capabilities.get("functions") or ()
                         if item.get("id") == "remote_on_off"), None) or {}
        gateway_available = command.get("gateway_capability_available")
        gateway_status = command.get("gateway_capability_status")
        gateway_reason = command.get("gateway_capability_reason")
        gateway_observed_at = command.get("gateway_capability_observed_at")
        if device is None:
            reasons.append("device_required")
        elif not bool(getattr(device, "control_enabled", True)):
            reasons.append("control_disabled_for_device")
        elif not command.get("firmware_supported"):
            reasons.append("firmware_command_support_unverified")
        elif not command.get("implemented"):
            reasons.append("command_not_implemented")
        elif not command.get("firmware_registered"):
            reasons.append("firmware_profile_does_not_define_command")
        elif not command.get("transport_supported"):
            reasons.append("physical_write_transport_unavailable")
        elif command.get("capability_mask") == "declared_unsupported":
            reasons.append("capability_mask_declares_register_unsupported")
        elif not command.get("commissioned"):
            reasons.append("device_not_physically_commissioned")
        elif gateway_available is not True:
            reasons.append("Gateway support unavailable: " + str(
                gateway_reason or gateway_status or
                "deployed_gateway_command_rule_not_verified"))
        else:
            available = True
        commissioned = bool(command.get("physical_commissioning_completed"))
        return {
            "field_supported": True,
            "explicit_opt_in": True,
            "default_enabled": False,
            "software_implemented": bool(command.get("software_implemented")),
            "gateway_capability_available": bool(gateway_available),
            "gateway_capability_status": gateway_status,
            "gateway_capability_reason": gateway_reason,
            "gateway_capability_observed_at": gateway_observed_at,
            "gateway_rule_verified": gateway_available is True,
            "operating_mode_applicability_verified": bool(
                function.get("operating_mode_applicability_verified")),
            "physical_commissioning_completed": commissioned,
            "active_authorization_available": bool(
                command.get("active_authorization_available")),
            "available": available,
            "offered": available,
            "status": "available" if available else "unavailable",
            "gateway_message": ("Gateway support available" if available
                                else "Gateway support unavailable"),
            "reason": "; ".join(reasons) if reasons else None,
            "physical_commissioning_status": (
                "physically_commissioned" if commissioned
                else "not_physically_commissioned"),
            "semantics_note": (
                "Single-word U16 0x1104 {0 power off, 1 power on}. V1.22 "
                "write note address 0x10A5 is an apparent typo. ARI "
                "V120005/01.36 Self-use FC16 acceptance, immediate readback, "
                "exact restoration and expected fault 162 RemoteShutdown "
                "clearance are physically verified; other faults still block "
                "and other modes/devices remain unverified. Operational power "
                "control only, never electrical isolation."),
        }

    def _peak_shaving_mode_authorization_capability(
            self, device=None, *, capabilities: Mapping[str, Any] | None = None
            ) -> dict[str, Any]:
        """Explicit per-session Mode 4 authorization capability (reviewed devices)."""
        reasons: list[str] = []
        if device is None:
            reasons.append("device_required")
            command = {}
        else:
            if not device_peak_shaving_mode4_supported(device):
                reasons.append(
                    "peak_shaving_mode_4_requires_reviewed_exact_identity_"
                    "and_commissioned_operating_mode")
            capabilities = (capabilities if isinstance(capabilities, Mapping)
                            else self._capabilities_for(device))
            command = next(
                (item for item in capabilities.get("commands") or ()
                 if item.get("id") == "operating_mode"), None) or {}
            if not command.get("firmware_supported"):
                reasons.append("firmware_command_support_unverified")
            elif not command.get("implemented"):
                reasons.append("command_not_implemented")
            elif not command.get("firmware_registered"):
                reasons.append("firmware_profile_does_not_define_command")
            elif not command.get("transport_supported"):
                reasons.append("physical_write_transport_unavailable")
            elif command.get("capability_mask") == "declared_unsupported":
                reasons.append("capability_mask_declares_register_unsupported")
            elif not command.get("commissioned"):
                reasons.append("device_not_physically_commissioned")
            elif command.get("gateway_capability_available") is not True:
                reasons.append("Gateway support unavailable: " + str(
                    command.get("gateway_capability_reason") or
                    command.get("gateway_capability_status") or
                    "deployed_gateway_operating_mode_rule_not_verified"))
            elif 4 not in _gateway_mode_values(command):
                reasons.append(
                    "deployed gateway 0x1110 rule does not include explicit "
                    "mode 4 allowed value 4")
        available = not reasons
        gateway_rule = command.get("gateway_rule") if isinstance(command, Mapping) else None
        return {
            "field_supported": True,
            "explicit_opt_in": True,
            "default_enabled": False,
            "device_supported": bool(
                device_peak_shaving_mode4_supported(device)
                if device is not None else False),
            "firmware_supported": bool(command.get("firmware_supported")),
            "commissioned": bool(command.get("commissioned")),
            "gateway_capability_available": bool(
                command.get("gateway_capability_available") is True),
            "gateway_rule_verified": bool(
                command.get("gateway_capability_available") is True and
                4 in _gateway_mode_values(command)),
            "gateway_rule": dict(gateway_rule) if isinstance(gateway_rule, Mapping) else None,
            "available": available,
            "offered": available,
            "status": "available" if available else "unavailable",
            "reason": "; ".join(dict.fromkeys(reasons)) if reasons else None,
            "semantics_note": (
                "Explicit mode 4 opt-in widens this session's 0x1110 scope to "
                "allowed_values [0,3,4] only for a configured/commissioned "
                "reviewed device (ARI V120005/01.36 or Labor V112351/01.08) "
                "with a verified gateway rule containing mode 4; "
                "uncommissioned devices remain restricted to [0,3]."),
        }

    def _peak_shaving_authorization_capability(
            self, device=None, *, capabilities=None, authorization=None
            ) -> dict[str, Any]:
        available = False
        reasons: list[str] = []
        capabilities = (capabilities if isinstance(capabilities, Mapping)
                        else (self._capabilities_for(
                            device, authorization=authorization)
                              if device is not None else {}))
        command = next((item for item in capabilities.get("commands") or ()
                        if item.get("id") == PEAK_SHAVING_COMMAND_ID), None) or {}
        function = next((item for item in capabilities.get("functions") or ()
                         if item.get("id") == "peak_shaving_thresholds"), None) or {}
        gateway_available = command.get("gateway_capability_available")
        gateway_status = command.get("gateway_capability_status")
        gateway_reason = command.get("gateway_capability_reason")
        gateway_observed_at = command.get("gateway_capability_observed_at")
        decision = self._peak_shaving_decision(device) if device is not None else {
            "persistent_configuration_accepted": False,
            "decision_reference": None}
        if not self._peak_shaving_writes_enabled(device):
            reasons.append(
                "physical_peak_shaving_threshold_writes_unavailable_pending_operator_decision")
        elif device is None:
            reasons.append("device_required")
        elif not bool(getattr(device, "control_enabled", True)):
            reasons.append("control_disabled_for_device")
        elif not command.get("firmware_supported"):
            reasons.append("firmware_command_support_unverified")
        elif not command.get("implemented"):
            reasons.append("command_not_implemented")
        elif not command.get("firmware_registered"):
            reasons.append("firmware_profile_does_not_define_command")
        elif not command.get("transport_supported"):
            reasons.append("physical_write_transport_unavailable")
        elif command.get("capability_mask") == "declared_unsupported":
            reasons.append("capability_mask_declares_register_unsupported")
        elif not command.get("commissioned"):
            reasons.append("device_not_physically_commissioned")
        elif gateway_available is not True:
            reasons.append("Gateway support unavailable: " + str(
                gateway_reason or gateway_status or
                "deployed_gateway_command_rule_not_verified"))
        else:
            available = True
        commissioned = bool(command.get("physical_commissioning_completed"))
        return {
            "field_supported": True,
            "explicit_opt_in": True,
            "default_enabled": False,
            "software_implemented": bool(command.get("software_implemented")),
            "gateway_capability_available": bool(gateway_available),
            "gateway_capability_status": gateway_status,
            "gateway_capability_reason": gateway_reason,
            "gateway_capability_observed_at": gateway_observed_at,
            "gateway_rule_verified": gateway_available is True,
            "operating_mode_applicability_verified": bool(
                function.get("operating_mode_applicability_verified")),
            "physical_commissioning_completed": commissioned,
            "active_authorization_available": bool(
                command.get("active_authorization_available")),
            "persistent_configuration_accepted": bool(
                decision["persistent_configuration_accepted"]),
            "persistent_configuration_decision_reference": (
                decision["decision_reference"]),
            "restoration_classification": (
                "B_persistent_threshold_change_accepted_mode_only_restore"
                if decision["persistent_configuration_accepted"] else
                "A_or_C_per_captured_original"),
            "available": available,
            "offered": available,
            "status": "available" if available else "unavailable",
            "gateway_message": ("Gateway support available" if available
                                else "Gateway support unavailable"),
            "reason": "; ".join(reasons) if reasons else None,
            "physical_commissioning_status": command.get(
                "physical_commissioning_status"),
            "semantics_note": (
                "One atomic four-word 0x1130/4 block; manufacturer-safe range "
                "100..65535 W per threshold. Persistent configuration under "
                "accepted classification B restores the original operating "
                "mode and retains configured thresholds; original observed "
                "[0,0,0,0] is preserved in audit history and is not written back."),
        }

    def _authorization_setup_status(
            self, device=None, *, authorization=None,
            capabilities: Mapping[str, Any] | None = None,
            current_operating_mode: Any = None) -> dict[str, Any]:
        limits = {
            "max_commands": MAX_SESSION_COMMANDS,
            "max_session_duration_s": MAX_SESSION_DURATION_S,
            "max_validity_s": MAX_AUTHORIZATION_VALIDITY_S,
            "max_session_duration_minutes": MAX_SESSION_DURATION_S // 60,
            "restoration_allowance_s": RESTORATION_VALIDITY_ALLOWANCE_S,
        }
        defaults = {
            "operator": "owner-on-site",
            "experiment_id": "manual-research-control",
            "max_commands": DEFAULT_SESSION_COMMANDS,
            "max_session_duration_s": DEFAULT_SESSION_DURATION_S,
            "session_duration_minutes": DEFAULT_SESSION_DURATION_S // 60,
            "validity_s": int(DEFAULT_AUTHORIZATION_VALIDITY_S),
        }
        schedule_bounds = _schedule_bounds(_theme_limit_values(
            getattr(self.runtime, "ems_config", None)))
        device_mode_values = (device_operating_mode_allowed_values(device)
                              if device is not None else
                              OPERATING_MODE_BASE_VALUES)
        scopes = [
            {"kind": "operating_mode", "register_hex": "0x1110", "width": 1,
             "allowed_values": list(device_mode_values)},
            {"kind": "passive_schedule", "register_hex": "0x1187", "width": 6,
             "bounds": {field: list(schedule_bounds[field])
                        for field in PASSIVE_SCHEDULE_FIELDS},
             "require_blo_le_bup": True},
            {"kind": "remote_power_block", "register_hex": "0x1105",
             "register_address": REMOTE_POWER_BLOCK_ADDRESS,
             "width": REMOTE_POWER_BLOCK_WIDTH,
             "fields": list(REMOTE_POWER_KEYS),
             "field_bounds": {field: list(REMOTE_POWER_MAX_BOUNDS[field])
                              for field in REMOTE_POWER_KEYS}},
            {"kind": "peak_shaving_thresholds", "register_hex": "0x1130",
             "register_address": PEAK_SHAVING_ADDRESS,
             "width": PEAK_SHAVING_WIDTH,
             "fields": list(PEAK_SHAVING_KEYS),
             "field_bounds": {field: list(PEAK_SHAVING_MAX_BOUNDS[field])
                              for field in PEAK_SHAVING_KEYS}},
        ]
        template_candidates = [
            str(path) for path in self._authorization_template_candidates(device)]
        configured_path = None
        try:
            template = self._load_authorization_template(device)
            configured_path = str(self._authorization_template_file(device))
            validate_command_token_file(template["command_token_file"])
            configured = True
            error = None
        except PhysicalCommandError as exc:
            configured = False
            error = str(exc)
        if device is not None and current_operating_mode is not None and (
                capabilities is None or
                capabilities.get("current_operating_mode") !=
                current_operating_mode):
            # Authorization capability context must resolve in the verified
            # operating mode instead of silently reporting mode applicability
            # as unverified for every device.
            capabilities = self._capabilities_for(
                device, authorization=authorization,
                current_operating_mode=current_operating_mode)
        elif capabilities is None:
            capabilities = self._capabilities_for(
                device, authorization=authorization)
        scopes = [
            scope for scope in scopes
            if _scope_capability_available(capabilities, scope)
        ]
        return {
            "configured": configured,
            "error": error,
            "authorization_template": {
                "workstation_local": True,
                "configured": configured,
                "selected_device_id": getattr(device, "id", None),
                "configured_path": configured_path,
                "expected_paths": template_candidates,
                "note": (
                    "Template is local to this workstation/service user; the "
                    "selected inverter identity is matched separately. Operator "
                    "physical location is confirmed explicitly per authorization "
                    "and is not inferred from workstation identity."),
            },
            "limits": limits,
            "defaults": defaults,
            "scopes": scopes,
            "control_capabilities": capabilities,
            "transport_write_available": bool(
                capabilities["transport"]["available"]),
            "transport_reason": capabilities["transport"].get("reason"),
            "transport_requirements": list(
                capabilities["transport"].get("requirements") or []),
            "authorization_contract": AUTHORIZATION_REQUEST_CONTRACT,
            "request_fields": list(AUTHORIZATION_REQUEST_FIELDS),
            "extended_passive_schedule": (
                self._extended_schedule_authorization_capability(device)),
            "feed_in_limit": capabilities.get("feed_in_limit") or (
                self._feed_in_limit_authorization_capability(
                    device, capabilities=capabilities)),
            "remote_on_off": capabilities.get("remote_on_off") or (
                self._remote_on_off_authorization_capability(
                    device, capabilities=capabilities)),
            "peak_shaving_thresholds": capabilities.get("peak_shaving_thresholds") or (
                self._peak_shaving_authorization_capability(
                    device, capabilities=capabilities)),
            "peak_shaving_mode": capabilities.get("peak_shaving_mode") or (
                self._peak_shaving_mode_authorization_capability(
                    device, capabilities=capabilities)),
            "default_experimental_policy": DEFAULT_EXPERIMENTAL_POLICY,
            "experimental_policies": _public_experimental_policies(),
            "restoration_allowance_s": RESTORATION_VALIDITY_ALLOWANCE_S,
            "restoration_warning_s": RESTORATION_WARNING_S,
            "safety_requirements": [
                "operator_on_site", "independent_shutdown_ready",
                "explicit_write_authorization",
            ],
        }

    def create_physical_authorization(self, device_id: str,
                                      body: Mapping[str, Any] | None = None,
                                      *, restore_only: bool = False
                                      ) -> dict[str, Any]:
        """Create authorization under per-device serialization."""
        try:
            device = self._device(device_id)
        except ValueError as exc:
            return {"request_status": "failure", "error_category": "unknown_device",
                    "error_message": str(exc)}
        with self._control_operation(device.id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("authorization")
            return self._create_physical_authorization_locked(
                device_id, body, restore_only=restore_only)

    def _create_physical_authorization_locked(
            self, device_id: str,
            body: Mapping[str, Any] | None = None,
            *, restore_only: bool = False) -> dict[str, Any]:
        """Create the short-lived owner-only authorization from explicit operator confirmations."""
        try:
            device = self._device(device_id)
        except ValueError as exc:
            return {"request_status": "failure", "error_category": "unknown_device",
                    "error_message": str(exc)}
        forbidden = self._forbidden(device)
        if forbidden:
            return {"request_status": "failure", "error_category": "control_forbidden",
                    "error_message": forbidden["reason"], "state": self.state(device_id)}
        capabilities = self._capabilities_for(device)
        if not capabilities["transport"]["available"] or \
                not capabilities["available_commands"]:
            transport = capabilities["transport"]
            if not transport["available"]:
                message = (
                    f"Physical writes are unavailable on {device.name}: "
                    f"{transport.get('reason') or 'no verified write transport'}. "
                    + ("Requirements: " + "; ".join(
                        transport.get("requirements") or [])
                       if transport.get("requirements") else ""))
            else:
                message = (
                    f"No control command is physically commissioned for {device.name} "
                    f"(firmware {_device_firmware(device)} / protocol "
                    f"{_device_protocol_version(device)}).")
            return {"request_status": "failure",
                    "error_category": "control_unavailable",
                    "error_message": message,
                    "control_capabilities": capabilities,
                    "state": self.state(device_id)}
        body = dict(body or {})
        allowed = {"operator", "experiment_id", "max_commands",
                   "max_session_duration_s", "validity_s",
                   "experimental_policy", "extended_passive_schedule",
                   "feed_in_limit", "remote_on_off",
                   "peak_shaving_thresholds", "peak_shaving_mode",
                   "operator_on_site", "independent_shutdown_ready",
                   "explicit_write_authorization"}
        unknown = sorted(set(body) - allowed)
        if unknown:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "Unknown authorization field(s): " + ", ".join(unknown),
                    "state": self.state(device_id)}
        for key in ("operator_on_site", "independent_shutdown_ready",
                    "explicit_write_authorization"):
            if body.get(key) is not True:
                return {"request_status": "failure", "error_category": "invalid_request",
                        "error_message": f"Explicit {key}=true confirmation is required",
                        "state": self.state(device_id)}
        operator = body.get("operator") or "owner-on-site"
        experiment_id = body.get("experiment_id") or "manual-research-control"
        include_extended_schedule = body.get("extended_passive_schedule", False)
        if not isinstance(include_extended_schedule, bool):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "extended_passive_schedule must be boolean",
                    "state": self.state(device_id)}
        if restore_only and include_extended_schedule:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": ("Restoration authorization is derived "
                                      "from the captured session; "
                                      "extended_passive_schedule cannot be set "
                                      "on a restoration-only request"),
                    "state": self.state(device_id)}
        include_feed_in_limit = body.get("feed_in_limit", False)
        if not isinstance(include_feed_in_limit, bool):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "feed_in_limit must be boolean",
                    "state": self.state(device_id)}
        if restore_only and include_feed_in_limit:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": ("Restoration authorization is derived "
                                      "from the captured session; feed_in_limit "
                                      "cannot be set on a restoration-only request"),
                    "state": self.state(device_id)}
        feed_in_capability = None
        if include_feed_in_limit and not restore_only:
            feed_in_capability = self._feed_in_limit_authorization_capability(
                device)
            if not feed_in_capability["available"]:
                reason = feed_in_capability.get("reason") or (
                    "feed-in limitation is not available for this device")
                return {"request_status": "failure",
                        "error_category": "feed_in_limit_unavailable",
                        "error_message": (
                            "Feed-in limitation is not available for "
                            "authorization: " + reason),
                        "feed_in_limit": feed_in_capability,
                        "state": self.state(device_id)}
        include_remote_on_off = body.get("remote_on_off", False)
        if not isinstance(include_remote_on_off, bool):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "remote_on_off must be boolean",
                    "state": self.state(device_id)}
        if restore_only and include_remote_on_off:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": ("Restoration authorization is derived "
                                      "from the captured session; remote_on_off "
                                      "cannot be set on a restoration-only request"),
                    "state": self.state(device_id)}
        remote_on_off_capability = None
        if include_remote_on_off and not restore_only:
            remote_on_off_capability = (
                self._remote_on_off_authorization_capability(device))
            if not remote_on_off_capability["available"]:
                reason = remote_on_off_capability.get("reason") or (
                    "remote on/off control is not available for this device")
                return {"request_status": "failure",
                        "error_category": "remote_on_off_unavailable",
                        "error_message": (
                            "Remote on/off control is not available for "
                            "authorization: " + reason),
                        "remote_on_off": remote_on_off_capability,
                        "state": self.state(device_id)}
        include_peak_shaving = body.get("peak_shaving_thresholds", False)
        if not isinstance(include_peak_shaving, bool):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "peak_shaving_thresholds must be boolean",
                    "state": self.state(device_id)}
        if restore_only and include_peak_shaving:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": ("Restoration authorization is derived "
                                      "from the captured session; "
                                      "peak_shaving_thresholds cannot be set "
                                      "on a restoration-only request"),
                    "state": self.state(device_id)}
        peak_shaving_capability = None
        if include_peak_shaving and not restore_only:
            peak_shaving_capability = (
                self._peak_shaving_authorization_capability(
                    device, capabilities=capabilities))
            if not peak_shaving_capability["available"]:
                reason = peak_shaving_capability.get("reason") or (
                    "Peak Shaving thresholds are not available for this device")
                return {"request_status": "failure",
                        "error_category": "peak_shaving_thresholds_unavailable",
                        "error_message": (
                            "Peak Shaving thresholds are not available for "
                            "authorization: " + reason),
                        "peak_shaving_thresholds": peak_shaving_capability,
                        "state": self.state(device_id)}
        raw_peak_mode = body.get("peak_shaving_mode", None)
        if raw_peak_mode is not None and not isinstance(raw_peak_mode, bool):
            return {"request_status": "failure",
                    "error_category": "invalid_request",
                    "error_message": "peak_shaving_mode must be boolean",
                    "state": self.state(device_id)}
        if restore_only and raw_peak_mode is True:
            return {"request_status": "failure",
                    "error_category": "invalid_request",
                    "error_message": ("Restoration authorization is derived "
                                      "from the captured session; "
                                      "peak_shaving_mode cannot be set on a "
                                      "restoration-only request"),
                    "state": self.state(device_id)}
        explicit_peak_mode = raw_peak_mode is not None
        # Operating-mode selection/restoration (0,3,4) and persistent
        # threshold modification (0x1130/4) are independent authorization
        # capabilities. Requesting one must never silently grant the other.
        include_peak_shaving_mode = bool(raw_peak_mode) if explicit_peak_mode else False
        peak_shaving_mode_capability = None
        if not restore_only and include_peak_shaving_mode:
            peak_shaving_mode_capability = (
                self._peak_shaving_mode_authorization_capability(
                    device, capabilities=capabilities))
            if not peak_shaving_mode_capability["available"]:
                reason = peak_shaving_mode_capability.get("reason") or (
                    "Peak Shaving mode 4 is not available for this device")
                return {"request_status": "failure",
                        "error_category": "peak_shaving_mode_unavailable",
                        "error_message": (
                            "Peak Shaving mode 4 is not available for "
                            "authorization: " + reason),
                        "peak_shaving_mode": peak_shaving_mode_capability,
                        "state": self.state(device_id)}
        extended_capability = None
        if include_extended_schedule and not restore_only:
            extended_capability = self._extended_schedule_authorization_capability(
                device)
            if not extended_capability["available"]:
                reason = extended_capability.get("reason") or (
                    "extended ten-word scheduling is not verified as deployable")
                return {"request_status": "failure",
                        "error_category": "extended_passive_schedule_unavailable",
                        "error_message": (
                            "Extended ten-word Passive scheduling is not "
                            "available for authorization: " + reason),
                        "extended_passive_schedule": extended_capability,
                        "state": self.state(device_id)}
        try:
            experimental_policy = normalize_experimental_policy(
                body.get("experimental_policy"),
                default=DEFAULT_EXPERIMENTAL_POLICY)
        except ValueError as exc:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": str(exc), "state": self.state(device_id)}
        for key, value in (("operator", operator), ("experiment_id", experiment_id)):
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                return {"request_status": "failure", "error_category": "invalid_request",
                        "error_message": f"{key} must be bounded non-empty text",
                        "state": self.state(device_id)}
        def bounded_int(key, minimum, maximum, default):
            raw = body.get(key, default)
            if isinstance(raw, bool) or not isinstance(raw, int) or not minimum <= raw <= maximum:
                raise ValueError(f"{key} must be an integer within {minimum}..{maximum}")
            return raw
        try:
            max_commands = bounded_int("max_commands", 1, MAX_SESSION_COMMANDS,
                                       DEFAULT_SESSION_COMMANDS)
            raw_duration = body.get("max_session_duration_s",
                                    DEFAULT_SESSION_DURATION_S)
            if isinstance(raw_duration, bool) or not isinstance(raw_duration, int) or \
                    not 1 <= raw_duration <= MAX_SESSION_DURATION_S:
                raise ValueError(
                    "max_session_duration_s must be an integer within 1.."
                    f"{MAX_SESSION_DURATION_S} seconds "
                    f"(1..{MAX_SESSION_DURATION_S // 60} minutes)")
            max_session_duration_s = raw_duration
            raw_validity = body.get("validity_s")
            if raw_validity is None:
                # Derive a bounded validity covering the selected duration plus
                # the restoration allowance; the operator does not manage raw
                # validity seconds separately.
                validity_s = min(
                    float(MAX_AUTHORIZATION_VALIDITY_S),
                    float(max_session_duration_s) +
                    RESTORATION_VALIDITY_ALLOWANCE_S)
            else:
                if isinstance(raw_validity, bool) or \
                        not isinstance(raw_validity, (int, float)) or \
                        not math.isfinite(float(raw_validity)) or \
                        not 1 <= float(raw_validity) <= MAX_AUTHORIZATION_VALIDITY_S:
                    raise ValueError(
                        "validity_s must be within 1.."
                        f"{MAX_AUTHORIZATION_VALIDITY_S:g} seconds "
                        f"(up to {int(MAX_AUTHORIZATION_VALIDITY_S // 60)} minutes: "
                        f"{MAX_SESSION_DURATION_S // 60} min session + "
                        f"{int(RESTORATION_VALIDITY_ALLOWANCE_S // 60)} min restoration allowance)")
                validity_s = float(raw_validity)
        except ValueError as exc:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": str(exc), "state": self.state(device_id)}
        # The outer per-device command lock already serializes session and
        # authorization mutations for this inverter. Do not hold the global
        # session lock across template/token file I/O and authorization writes.
        with self._command_lock_for(device.id):
            session = self._sessions.get(device.id)
            if session is not None and not restore_only:
                return {"request_status": "failure", "error_category": "session_active",
                        "error_message": "Finish the active session before replacing authorization",
                        "state": self.state(device_id)}
            if restore_only:
                if (session is None or
                        not session.get("snapshot_complete") or
                        not session.get("snapshot_integrity_sha256") or
                        (not self._restoration_differences(session) and
                         not self._has_uncertain_writes(session))):
                    return {"request_status": "failure", "error_category": "recovery_not_required",
                            "error_message": "Restoration-only renewal requires an unresolved physical session",
                            "state": self.state(device_id)}
                restore_schedule_fields = (
                    PASSIVE_EXTENDED_FIELDS
                    if _session_uses_extended_schedule(session)
                    else PASSIVE_SCHEDULE_FIELDS)
                original_restore = {
                    key: session["original"].get(key)
                    for key in ("energy_storage_mode", *restore_schedule_fields)}
                if _session_mode_only_self_use(session):
                    original_restore["energy_storage_mode"] = 0
                if _session_uses_unbalanced(session):
                    original_restore["unbalanced_support"] = session["original"].get(
                        "unbalanced_support")
                captured_remote = _session_original_remote_power(session)
                if captured_remote is not None:
                    original_restore.update(captured_remote)
                captured_feed_in = _session_original_feed_in_limit(session)
                if captured_feed_in is not None:
                    original_restore.update(captured_feed_in)
                captured_remote_on_off = _session_original_remote_on_off(session)
                if captured_remote_on_off is not None:
                    original_restore.update(captured_remote_on_off)
                captured_peak = _session_original_peak_shaving_thresholds(session)
                if captured_peak is not None:
                    original_restore.update(captured_peak)
                device_mode_values = device_operating_mode_allowed_values(device)
                if (original_restore["energy_storage_mode"] not in device_mode_values or
                        any(isinstance(v, bool) or not isinstance(v, int)
                            for v in original_restore.values())):
                    return {"request_status": "failure",
                            "error_category": "invalid_restoration_snapshot",
                            "error_message": "Captured original is incomplete",
                            "state": self.state(device_id)}
                schedule_changed = any(
                    (session.get("current_verified") or session["original"]).get(
                        field) != session["original"].get(field)
                    for field in PASSIVE_EXTENDED_FIELDS)
                current_verified_mode = (
                    session.get("current_verified") or session["original"]
                ).get("energy_storage_mode")
                original_mode = session["original"].get("energy_storage_mode")
                temporary_passive_step = int(
                    schedule_changed and current_verified_mode != 3 and
                    original_mode != 3)
                max_commands = (
                    RESTORATION_MAX_COMMANDS +
                    (1 if captured_remote is not None else 0) +
                    (1 if captured_feed_in is not None else 0) +
                    (1 if captured_remote_on_off is not None else 0) +
                    (1 if captured_peak is not None else 0) +
                    (1 if _session_uses_unbalanced(session) else 0) +
                    temporary_passive_step)
                max_session_duration_s = RESTORATION_MAX_SESSION_DURATION_S
                validity_s = min(validity_s, RESTORATION_MAX_VALIDITY_S)
                if "experimental_policy" not in body:
                    experimental_policy = _session_experimental_policy(session)
            else:
                minimum_validity_s = min(
                    float(MAX_AUTHORIZATION_VALIDITY_S),
                    float(max_session_duration_s) +
                    RESTORATION_VALIDITY_ALLOWANCE_S)
                if validity_s < minimum_validity_s:
                    return {"request_status": "failure",
                            "error_category": "invalid_request",
                            "error_message": (
                                "validity_s must cover the selected session "
                                "duration plus the bounded restoration allowance "
                                f"(at least {minimum_validity_s:g} seconds)"),
                            "state": self.state(device_id)}
            try:
                template = self._load_authorization_template(device)
                validate_command_token_file(template["command_token_file"])
            except PhysicalCommandError as exc:
                return {"request_status": "failure",
                        "error_category": "authorization_template_unavailable",
                        "error_message": str(exc), "state": self.state(device_id)}
            path = authorization_path_for(device.id,
                                          self.physical_authorization_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            now = datetime.now(timezone.utc)
            issued_at = now.isoformat()
            expires_at = (now + timedelta(seconds=validity_s)).isoformat()
            limits_for_auth = _theme_limit_values(
                getattr(self.runtime, "ems_config", None))
            schedule_bounds = _schedule_bounds(limits_for_auth)
            extended_bounds = _extended_schedule_bounds(limits_for_auth)
            device_mode_values = device_operating_mode_allowed_values(device)
            session_mode_values = (
                list(device_mode_values) if include_peak_shaving_mode
                else list(OPERATING_MODE_BASE_ALLOWED_VALUES))
            experiment_allowed_commands = [
                {"kind": "operating_mode",
                 "register_address": OPERATING_MODE_REGISTER_ADDRESS,
                 "width": OPERATING_MODE_REGISTER_WIDTH,
                 "function_code": COMMAND_FUNCTION_CODE,
                 "allowed_values": session_mode_values},
                {"kind": "passive_schedule",
                 "register_address": PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                 "width": PASSIVE_SCHEDULE_REGISTER_WIDTH,
                 "function_code": COMMAND_FUNCTION_CODE,
                 "gdes_min_w": schedule_bounds["gdes_w"][0],
                 "gdes_max_w": schedule_bounds["gdes_w"][1],
                 "blo_min_w": schedule_bounds["blo_w"][0],
                 "blo_max_w": schedule_bounds["blo_w"][1],
                 "bup_min_w": schedule_bounds["bup_w"][0],
                 "bup_max_w": schedule_bounds["bup_w"][1],
                 "require_blo_le_bup": True},
                {"kind": "remote_power_block",
                 "register_address": REMOTE_POWER_BLOCK_ADDRESS,
                 "width": REMOTE_POWER_BLOCK_WIDTH,
                 "function_code": COMMAND_FUNCTION_CODE,
                 "field_bounds": {
                     field: list(REMOTE_POWER_MAX_BOUNDS[field])
                     for field in REMOTE_POWER_KEYS}},
            ]
            if (include_extended_schedule and not restore_only and
                    extended_capability is not None and
                    extended_capability["available"]):
                experiment_allowed_commands.append({
                    "kind": "passive_schedule_extended",
                    "register_address": PASSIVE_EXTENDED_REGISTER_ADDRESS,
                    "width": PASSIVE_EXTENDED_REGISTER_WIDTH,
                    "function_code": COMMAND_FUNCTION_CODE,
                    **{f"{field[:-2]}_{side}_w": extended_bounds[field][0 if side == "min" else 1]
                       for field in PASSIVE_EXTENDED_FIELDS
                       for side in ("min", "max")},
                    "require_blo_le_bup": True,
                })
            if (include_feed_in_limit and not restore_only and
                    feed_in_capability is not None and
                    feed_in_capability["available"]):
                max_grid_w = max(int(limits_for_auth.get("max_grid_import_w", 0)),
                                 int(limits_for_auth.get("max_grid_export_w", 0)))
                max_feed_w = min(
                    FEED_IN_LIMIT_MAX_BOUNDS["feed_in_power_limit_w"][1],
                    max(0, (max_grid_w // 100) * 100))
                experiment_allowed_commands.append({
                    "kind": "feed_in_limit",
                    "register_address": FEED_IN_LIMIT_ADDRESS,
                    "width": FEED_IN_LIMIT_WIDTH,
                    "function_code": COMMAND_FUNCTION_CODE,
                    "field_bounds": {
                        "feed_in_limitation_mode": [0, 1],
                        "feed_in_power_limit_w": [0, max_feed_w],
                    },
                })
            if (include_remote_on_off and not restore_only and
                    remote_on_off_capability is not None and
                    remote_on_off_capability["available"]):
                experiment_allowed_commands.append({
                    "kind": "remote_on_off",
                    "register_address": REMOTE_ON_OFF_ADDRESS,
                    "width": REMOTE_ON_OFF_WIDTH,
                    "function_code": COMMAND_FUNCTION_CODE,
                    "allowed_values": list(REMOTE_ON_OFF_ALLOWED_VALUES),
                })
            if (include_peak_shaving and not restore_only and
                    peak_shaving_capability is not None and
                    peak_shaving_capability["available"]):
                experiment_allowed_commands.append({
                    "kind": "peak_shaving_thresholds",
                    "register_address": PEAK_SHAVING_ADDRESS,
                    "width": PEAK_SHAVING_WIDTH,
                    "function_code": COMMAND_FUNCTION_CODE,
                    "field_bounds": {
                        field: list(PEAK_SHAVING_MAX_BOUNDS[field])
                        for field in PEAK_SHAVING_KEYS},
                })
            experiment_allowed_commands = [
                scope for scope in experiment_allowed_commands
                if _scope_capability_available(capabilities, scope)
            ]
            if not restore_only and not experiment_allowed_commands:
                return {"request_status": "failure",
                        "error_category": "control_unavailable",
                        "error_message": (
                            f"No authorized control scope is available and "
                            f"commissioned for {device.name}."),
                        "control_capabilities": capabilities,
                        "state": self.state(device_id)}
            target = _physical_gateway_target(device)
            device_channel = (template.get("gateway_channel") or
                              getattr(target, "gateway_channel", "") or "")
            authorization = {
                "authorization_id": f"manual-control-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}",
                "operator": operator.strip(),
                "experiment_id": experiment_id.strip(),
                "device_id": device.id,
                "firmware": _device_firmware(device),
                "protocol_version": _device_protocol_version(device),
                "gateway_channel": device_channel,
                "gateway_address": template.get("gateway_address",
                                                getattr(target, "address", "127.0.0.1")),
                "gateway_port": template.get("gateway_port",
                                             getattr(target, "port", 18080)),
                "expected_serial_path": template["expected_serial_path"],
                "command_token_file": str(Path(template["command_token_file"]).expanduser()),
                "issued_at": issued_at,
                "expires_at": expires_at,
                "max_commands": max_commands,
                "max_session_duration_s": max_session_duration_s,
                "experimental_policy": experimental_policy,
                "operator_on_site": True,
                "independent_shutdown_ready": True,
                "explicit_write_authorization": True,
                "function_code": COMMAND_FUNCTION_CODE,
                "allowed_commands": experiment_allowed_commands,
            }
            if restore_only:
                restore_extended = _session_uses_extended_schedule(session)
                restore_fields = (PASSIVE_EXTENDED_FIELDS
                                  if restore_extended else PASSIVE_SCHEDULE_FIELDS)
                restore_scopes = [
                    {"kind": "operating_mode",
                     "register_address": OPERATING_MODE_REGISTER_ADDRESS,
                     "width": 1, "function_code": COMMAND_FUNCTION_CODE,
                     "allowed_values": list(
                         device_operating_mode_allowed_values(device))},
                    {"kind": ("passive_schedule_extended" if restore_extended
                              else "passive_schedule"),
                     "register_address": PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                     "width": (PASSIVE_EXTENDED_REGISTER_WIDTH
                               if restore_extended else
                               PASSIVE_SCHEDULE_REGISTER_WIDTH),
                     "function_code": COMMAND_FUNCTION_CODE,
                     **{f"{field[:-2]}_{side}_w": original_restore[field]
                        for field in restore_fields
                        for side in ("min", "max")},
                     "require_blo_le_bup": True},
                ]
                if captured_remote is not None:
                    restore_scopes.append({
                        "kind": "remote_power_block",
                        "register_address": REMOTE_POWER_BLOCK_ADDRESS,
                        "width": REMOTE_POWER_BLOCK_WIDTH,
                        "function_code": COMMAND_FUNCTION_CODE,
                        "field_bounds": {
                            field: [captured_remote[field],
                                    captured_remote[field]]
                            for field in REMOTE_POWER_KEYS}})
                if captured_feed_in is not None:
                    restore_scopes.append({
                        "kind": "feed_in_limit",
                        "register_address": FEED_IN_LIMIT_ADDRESS,
                        "width": FEED_IN_LIMIT_WIDTH,
                        "function_code": COMMAND_FUNCTION_CODE,
                        "field_bounds": {
                            field: [captured_feed_in[field],
                                    captured_feed_in[field]]
                            for field in FEED_IN_LIMIT_FIELDS}})
                if captured_remote_on_off is not None:
                    restore_scopes.append({
                        "kind": "remote_on_off",
                        "register_address": REMOTE_ON_OFF_ADDRESS,
                        "width": REMOTE_ON_OFF_WIDTH,
                        "function_code": COMMAND_FUNCTION_CODE,
                        "allowed_values": list(REMOTE_ON_OFF_ALLOWED_VALUES)})
                if captured_peak is not None:
                    restore_scopes.append({
                        "kind": "peak_shaving_thresholds",
                        "register_address": PEAK_SHAVING_ADDRESS,
                        "width": PEAK_SHAVING_WIDTH,
                        "function_code": COMMAND_FUNCTION_CODE,
                        "field_bounds": {
                            field: [captured_peak[field], captured_peak[field]]
                            for field in PEAK_SHAVING_KEYS}})
                if _session_uses_unbalanced(session):
                    restore_unbalanced = original_restore.get("unbalanced_support")
                    if restore_unbalanced not in COMMAND_ALLOWED_VALUES:
                        return {"request_status": "failure",
                                "error_category": "invalid_restoration_snapshot",
                                "error_message": "Captured original is incomplete",
                                "state": self.state(device_id)}
                    restore_scopes.append({
                        "kind": "unbalanced_support",
                        "register_address": COMMAND_REGISTER_ADDRESS,
                        "width": COMMAND_REGISTER_WIDTH,
                        "function_code": COMMAND_FUNCTION_CODE,
                        "allowed_values": list(COMMAND_ALLOWED_VALUES)})
                authorization.update({
                    "purpose": "restore_only",
                    "recovery_session_id": session["session_id"],
                    "recovery_snapshot_sha256": session["snapshot_integrity_sha256"],
                    "recovery_original": original_restore,
                    "max_commands": max_commands,
                    "max_session_duration_s": RESTORATION_MAX_SESSION_DURATION_S,
                    "allowed_commands": restore_scopes,
                })
            temp_path = path.with_name(path.name + f".tmp-{uuid.uuid4().hex}")
            try:
                fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(authorization, handle, indent=2)
                    handle.write("\n")
                validated = load_physical_command_authorization(
                    temp_path, now=now,
                    expected_device_id=device.id,
                    expected_firmware=_device_firmware(device),
                    expected_protocol_version=_device_protocol_version(device),
                    expected_gateway_channel=device_channel or None,
                    expected_slave_id=getattr(_physical_gateway_target(device), "slave_id", 1))
                if validated is None:
                    raise PhysicalCommandError("Authorization validation failed")
                os.replace(temp_path, path)
                os.chmod(path, 0o600)
                public = validated.to_public_dict()
            except (OSError, PhysicalCommandError) as exc:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return {"request_status": "failure",
                        "error_category": "authorization_create_failed",
                        "error_message": str(exc), "state": self.state(device_id)}
        if restore_only:
            with self._lock:
                session.setdefault("restoration_authorization_history", []).append(
                    dict(session.get("restoration_execution") or {}))
                session["restoration_execution"] = {
                    "authorization_id": public["authorization_id"],
                    "started_at": iso_now(), "command_count": 0}
            self._physical_audit_event(session, "physical_restoration_authorization_renewed", {
                "authorization_id": public["authorization_id"],
                "session_id": session["session_id"],
                "snapshot_sha256": session["snapshot_integrity_sha256"],
                "purpose": "restore_only", "physical_transmission": False,
                "summary": "Explicit restoration-only authorization renewed",
            })
        return {"request_status": "success", "authorization": public,
                "authorization_setup": self._authorization_setup_status(
                    device,
                    current_operating_mode=self._verified_mode_for_device(device)),
                "state": self.state(device_id)}

    def create_restoration_authorization(self, device_id: str,
                                         body: Mapping[str, Any] | None = None):
        return self.create_physical_authorization(
            device_id, body, restore_only=True)

    def revoke_physical_authorization(self, device_id: str) -> dict[str, Any]:
        try:
            device = self._device(device_id)
        except ValueError as exc:
            return {"request_status": "failure", "error_category": "unknown_device",
                    "error_message": str(exc)}
        with self._control_operation(device.id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("authorization_revoke")
            return self._revoke_physical_authorization_locked(device, device_id)

    def _revoke_physical_authorization_locked(
            self, device, device_id: str) -> dict[str, Any]:
        forbidden = self._forbidden(device)
        if forbidden:
            return {"request_status": "failure", "error_category": "control_forbidden",
                    "error_message": forbidden["reason"], "state": self.state(device_id)}
        with self._lock:
            if device.id in self._sessions:
                return {"request_status": "failure", "error_category": "session_active",
                        "error_message": "Use Restore and finish to end the active session",
                        "state": self.state(device_id)}
        path = authorization_path_for(device.id,
                                      self.physical_authorization_path)
        removed = False
        try:
            if path.exists():
                path.unlink()
                removed = True
        except OSError as exc:
            return {"request_status": "failure",
                    "error_category": "authorization_revoke_failed",
                    "error_message": str(exc), "state": self.state(device_id)}
        return {"request_status": "success", "removed": removed,
                "state": self.state(device_id)}

    def _ensure_session_continuous_hold(
            self, device, session: dict[str, Any], *, authorization=None):
        """Start/keep the deadline-aware control hold for an authorized session."""
        if authorization is None:
            authorization, _ = self._physical_authorization_for(device)
        if authorization is None:
            return session.get("continuous_hold")
        control = self._active_acquisition_control(device.id)
        if control is None or not hasattr(control, "start_control_hold"):
            return session.get("continuous_hold")
        now = datetime.now(timezone.utc)
        expires = parse_timestamp(authorization.expires_at)
        remaining = ((expires - now).total_seconds()
                     if expires is not None else 0.0)
        if remaining <= 0:
            return session.get("continuous_hold")
        existing = None
        if hasattr(control, "control_hold_snapshot"):
            existing = control.control_hold_snapshot()
        if existing and existing.get("active") and \
                existing.get("reason") == "research_session":
            return existing
        duration = max(1.0, min(float(MAX_AUTHORIZATION_VALIDITY_S), remaining))
        try:
            hold = control.start_control_hold(
                duration,
                force_optional=CONTROL_ACQUISITION_OPTIONAL,
                diagnostics_plans=CONTROL_ACQUISITION_DIAGNOSTICS,
                reason="research_session")
        except Exception as exc:
            session["continuous_hold_error"] = f"{type(exc).__name__}: {exc}"
            return session.get("continuous_hold")
        session["continuous_hold_generation"] = hold.get("generation")
        session["continuous_hold_started"] = True
        session["continuous_hold_error"] = None
        self._record_event(session, "interactive_control_continuous_acquisition_started", {
            "status": "active", "reason": "research_session",
            "control_hold": hold,
            "summary": "Continuous deadline-aware control acquisition started for authorized session",
            "display_label": "Continuous acquisition started",
            "physical_transmission": False,
        })
        return hold

    def _manual_research_payload(self, device, session: Mapping[str, Any] | None,
                                 live: Mapping[str, Any],
                                 authorization, auth_error,
                                 auth_error_info: Mapping[str, Any] | None = None,
                                 actual_physical_mode: int | None = None,
                                 capabilities: Mapping[str, Any] | None = None,
                                 recent_events: Sequence[Mapping[str, Any]] | None = None,
                                 include_static: bool = True
                                 ) -> dict[str, Any]:
        if capabilities is None or (
                actual_physical_mode is not None and
                capabilities.get("current_operating_mode") !=
                actual_physical_mode):
            capabilities = self._capabilities_for(
                device, authorization=authorization,
                current_operating_mode=actual_physical_mode)
        now = datetime.now(timezone.utc)
        control = self._active_acquisition_control(device.id)
        hold = (control.control_hold_snapshot()
                if control is not None and hasattr(control, "control_hold_snapshot")
                else None)
        hold_remaining = None
        if hold and hold.get("active") and hold.get("expires_at"):
            expires = parse_timestamp(hold["expires_at"])
            if expires is not None:
                hold_remaining = max(0.0, round((expires - now).total_seconds(), 3))
        auth_error_category = (
            auth_error_info.get("category")
            if auth_error is not None and isinstance(auth_error_info, Mapping)
            else None)
        gateway_status_unavailable = (
            auth_error_category == "gateway_status_unavailable")
        authorization_payload: dict[str, Any] = {
            "granted": authorization is not None,
            "error": auth_error,
            "error_category": auth_error_category,
            "gateway_unavailable": gateway_status_unavailable,
            "authorization_id": (authorization.authorization_id
                                 if authorization is not None else None),
            "purpose": (authorization.purpose if authorization else None),
            "experimental_policy": (
                authorization.experimental_policy if authorization else None),
            "expires_at": (authorization.expires_at
                           if authorization is not None else None),
            "remaining_s": None,
            "validity_limit_s": None,
            "max_commands": None,
            "commands_used": 0,
            "commands_remaining": 0,
            "commands_available_for_experiments": 0,
            "commands_reserved_for_restoration": 0,
            "restoration_commands_required": 0,
            "total_remaining_capacity": 0,
            "restoration_only": False,
            "session_duration_limit_s": None,
            "session_remaining_s": None,
            "session_authorization_bound": None,
            "restoration_warning_s": RESTORATION_WARNING_S,
            "restoration_allowance_s": RESTORATION_VALIDITY_ALLOWANCE_S,
        }
        if authorization is not None:
            expires = parse_timestamp(authorization.expires_at)
            remaining = ((expires - now).total_seconds()
                         if expires is not None else None)
            restoration_only = authorization.purpose == "restore_only"
            max_commands = min(int(authorization.max_commands), MAX_SESSION_COMMANDS)
            session_limit = min(int(authorization.max_session_duration_s),
                                MAX_SESSION_DURATION_S)
            execution_key = ("restoration_execution" if restoration_only
                             else "physical_execution")
            execution = ((session or {}).get(execution_key) or {})
            commands_used = int(execution.get("command_count", 0)) if session else 0
            session_remaining = None
            if session:
                started = parse_timestamp(
                    execution.get("started_at") or session.get("started_at"))
                if started is not None:
                    session_remaining = max(0.0, round(
                        session_limit - (now - started).total_seconds(), 3))
            if restoration_only:
                exact = _session_restoration_exact(session)
                bound = bool(
                    session is not None and
                    authorization.recovery_session_id == session.get("session_id") and
                    authorization.recovery_snapshot_sha256 ==
                    session.get("snapshot_integrity_sha256") and
                    authorization.recovery_original == exact and
                    execution.get("authorization_id") ==
                    authorization.authorization_id)
            else:
                bound = (
                    (lambda value: (
                        True if not value.get("authorization_id") else
                        value.get("authorization_id") ==
                        authorization.authorization_id))(
                        (session or {}).get("physical_execution") or {})
                    if session else None)
            authorization_payload.update({
                "remaining_s": (None if remaining is None else
                                max(0.0, round(remaining, 3))),
                "validity_limit_s": (RESTORATION_MAX_VALIDITY_S
                                     if restoration_only
                                     else MAX_AUTHORIZATION_VALIDITY_S),
                "max_commands": max_commands,
                "commands_used": commands_used,
                "commands_remaining": max(0, max_commands - commands_used),
                "session_duration_limit_s": session_limit,
                "session_remaining_s": session_remaining,
                "session_authorization_bound": bound,
            })
        values = _research_values_from_live(live)
        schedule_bounds = _schedule_bounds(_theme_limit_values(
            getattr(self.runtime, "ems_config", None)))
        active_schedule_scope = (
            authorization.scope_for(PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                                    PASSIVE_SCHEDULE_REGISTER_WIDTH)
            if authorization is not None else None)
        authorized_schedule_bounds = (
            {field: list(active_schedule_scope.bounds_dict[field])
             for field in PASSIVE_SCHEDULE_FIELDS}
            if active_schedule_scope is not None and
            active_schedule_scope.kind == "passive_schedule" else None)
        active_extended_schedule_scope = (
            authorization.scope_for(PASSIVE_EXTENDED_REGISTER_ADDRESS,
                                    PASSIVE_EXTENDED_REGISTER_WIDTH)
            if authorization is not None else None)
        if active_extended_schedule_scope is not None and \
                active_extended_schedule_scope.kind != "passive_schedule_extended":
            active_extended_schedule_scope = None
        authorized_extended_schedule_bounds = (
            {field: list(active_extended_schedule_scope.bounds_dict[field])
             for field in PASSIVE_EXTENDED_FIELDS}
            if active_extended_schedule_scope is not None else None)
        extended_schedule_bounds = _extended_schedule_bounds(
            _theme_limit_values(getattr(self.runtime, "ems_config", None)))
        envelope = None
        evaluation = None
        session_energy = None
        window_energy = None
        restoration = {
            "required": False, "verified_original": False,
            "restore_available": False, "last_restore_status": None,
            "restoration_plan": None, "current_verified_values": None,
            "original_values": None, "renewal_available": False,
            "renewal_reason": None,
            "destination": (
                _session_restoration_destination(session) if session is not None
                else _device_restoration_destination(device)),
            "destination_label": (
                "Self-use (0), mode only"
                if (session is not None and _session_mode_only_self_use(session))
                or (session is None and _device_restoration_destination(device) ==
                    CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE)
                else "Captured original"),
        }
        renewal_available = False
        renewal_reason = None
        if session is not None:
            active_policy = _session_experimental_policy(session)
        elif authorization is not None:
            active_policy = normalize_experimental_policy(
                authorization.experimental_policy,
                default=DEFAULT_EXPERIMENTAL_POLICY)
        else:
            active_policy = DEFAULT_EXPERIMENTAL_POLICY
        active_policy_info = _experimental_policy_info(active_policy)
        if session is not None:
            envelope = _ensure_research_envelope(dict(session))
            session["research_envelope"] = envelope
            evaluation = _evaluate_research_grid_import(session, live, values)
            session_energy = _integrate_research_samples(
                session.get("research_energy_samples") or [])
            window_energy = _integrate_research_samples(
                session.get("research_window_samples") or [])
            original = session.get("original") or {}
            current = session.get("current_verified") or original
            differences = self._restoration_differences(session)
            uncertain_writes = self._uncertain_writes(session)
            last_restore = session.get("last_restore") or {}
            renewal_available, renewal_reason = (
                self._restoration_renewal_state(
                    session, authorization, auth_error,
                    auth_error_info=auth_error_info))
            restoration = {
                "required": bool(differences or uncertain_writes),
                "verified_original": not bool(differences or uncertain_writes),
                "restore_available": self._authorization_can_complete_restoration(
                    session, authorization, now),
                "destination": _session_restoration_destination(session),
                "destination_label": (
                    "Self-use (0), mode only"
                    if _session_mode_only_self_use(session)
                    else "Captured original"),
                "authorization_error_category": auth_error_category,
                "gateway_unavailable": gateway_status_unavailable,
                "differences": differences,
                "uncertain_writes": [
                    {key: item.get(key) for key in (
                        "register_address", "register_width", "action", "status",
                        "error_category", "proposed_value", "recorded_at")}
                    for item in uncertain_writes],
                "requires_reconciliation": bool(uncertain_writes),
                "last_restore_status": last_restore.get("status"),
                "restoration_verified": last_restore.get(
                    "restoration_verified"),
                "last_restore": {key: last_restore.get(key) for key in
                                 ("status", "request_status", "physical_transmission",
                                  "message", "current_verified_values")},
                "restoration_plan": session.get("restoration_plan"),
                "current_verified_values": dict(current),
                "original_values": dict(original),
                "renewal_available": renewal_available,
                "renewal_reason": renewal_reason,
                "persistent_configuration_accepted": bool(
                    session.get("peak_shaving_persistent_configuration_accepted")),
                "persistent_configuration_decision_reference": session.get(
                    "peak_shaving_decision_reference"),
                "peak_restoration_classification": session.get(
                    "peak_restoration_classification"),
                "persistent_retention_selected": bool(
                    _session_peak_shaving_retention_selected(session)),
                "persistent_thresholds_retained": bool(
                    _session_peak_shaving_class_b(session) and
                    any(current.get(field) != original.get(field)
                        for field in PEAK_SHAVING_KEYS)),
            }
        command_budget = self._command_budget_breakdown(session, authorization)
        if authorization is not None:
            authorization_payload.update({
                "commands_available_for_experiments":
                    command_budget["commands_available_for_experiments"],
                "commands_reserved_for_restoration":
                    command_budget["commands_reserved_for_restoration"],
                "restoration_commands_required":
                    command_budget["restoration_commands_required"],
                "total_remaining_capacity":
                    command_budget["total_remaining_capacity"],
                "restoration_only": command_budget["restoration_only"],
            })
        guard = manual_guard(self.runtime, device)
        command_permission = self._command_permission_payload(
            device, session, authorization, auth_error,
            budget=command_budget, restoration=restoration,
            capabilities=capabilities, now=now)
        if guard.get("blocked"):
            command_permission["apply"].update(
                blocked=True, allowed_subject_to_preflight=False,
                blocker_code="manual_handover_required", reason=guard["reason"])
        latest_command = self._latest_command_payload(session, recent_events)
        operator_status = self._operator_status_payload(
            device, session, authorization, auth_error,
            budget=command_budget, permission=command_permission,
            restoration=restoration, latest_command=latest_command,
            guard=guard)
        payload = {
            "contract": "manual_research_control_v1",
            "ems_guard": guard,
            "device_id": device.id,
            "restoration_destination": (
                _session_restoration_destination(session)
                if session is not None else
                _device_restoration_destination(device)),
            "restoration_destination_label": (
                "Self-use (0), mode only"
                if (session is not None and _session_mode_only_self_use(session))
                or (session is None and _device_restoration_destination(device) ==
                    CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE)
                else "Captured original"),
            "session_active": session is not None,
            "session_id": session.get("session_id") if session else None,
            "experimental_policy": active_policy,
            "experimental_policy_info": active_policy_info,
            "physical_write_authorized": authorization is not None,
            "authorization": authorization_payload,
            "command_budget": command_budget,
            "command_permission": command_permission,
            "latest_command": latest_command,
            "operator_status": operator_status,
            "restoration_renewal_available": renewal_available,
            "restoration_renewal_reason": renewal_reason,
            "continuous_acquisition": {
                "available": control is not None,
                "active": bool(hold and hold.get("active")),
                "remaining_s": hold_remaining,
                "control_hold": hold,
                "reason": "research_session",
                "note": ("Continuous deadline-aware acquisition is held for the "
                         "authorized research session; mandatory electrical "
                         "protections and freshness thresholds remain unchanged."),
            },
            "bup_control": {
                "min_w": schedule_bounds["bup_w"][0],
                "max_w": schedule_bounds["bup_w"][1],
                "step_w": 1, "gdes_w": 0, "blo_w": 0,
                "current_verified_bup_w": (
                    ((session or {}).get("current_verified") or {}).get("bup_w")
                    if session else None),
            },
            "schedule_control": {
                "step_w": 1,
                "fields": list(PASSIVE_SCHEDULE_FIELDS),
                "bounds": {field: list(schedule_bounds[field])
                           for field in PASSIVE_SCHEDULE_FIELDS},
                "authorized_bounds": authorized_schedule_bounds,
                "current_verified": {
                    field: (((session or {}).get("current_verified") or {})
                            .get(field) if session else None)
                    for field in PASSIVE_SCHEDULE_FIELDS},
                "semantics": {
                    "gdes_w": "positive = grid import / negative = grid export",
                    "blo_w": "positive = battery charging / negative = discharging",
                    "bup_w": "positive = maximum battery charging (0..400 W reviewed)",
                    "ordering": "Blo <= Bup enforced; exact six-word FC16 0x1187/6 only",
                },
            },
            "extended_schedule_control": {
                "available": active_extended_schedule_scope is not None,
                "fields": list(PASSIVE_EXTENDED_FIELDS),
                "bounds": {field: list(extended_schedule_bounds[field])
                           for field in PASSIVE_EXTENDED_FIELDS},
                "authorized_bounds": authorized_extended_schedule_bounds,
                "current_verified": {
                    field: (((session or {}).get("current_verified") or {})
                            .get(field) if session else None)
                    for field in PASSIVE_EXTENDED_FIELDS},
                "block_width": PASSIVE_EXTENDED_REGISTER_WIDTH,
                "register_hex": "0x1187",
                "sign_semantics_conflict": (
                    "V1.41/V1.43 label allowed feed-in (0x118D) and allowed grid "
                    "import (0x118F) as signed I32 W (+ import / - export); "
                    "2021/community upper/lower-bound usage conflicts. Written "
                    "values are preserved exactly; commissioning requires measured "
                    "sign/scope verification."),
                "status": ("implemented_ready_for_supervised_commissioning"
                           if active_extended_schedule_scope is not None
                           else "unsupported_or_withheld_without_explicit_extended_scope"),
            },
            "mode_control": {
                "options": [{"value": 0, "label": "Self-use"},
                            {"value": 3, "label": "Passive"},
                            {"value": 4, "label": "Peak Shaving"}],
                "current_verified_mode": (
                    ((session or {}).get("current_verified") or {}).get(
                        "energy_storage_mode") if session else None),
                "actual_physical_mode": actual_physical_mode,
            },
            "live": {
                "values": values,
                "normalized": live.get("normalized"),
                "computed": {key: live.get("computed", {}).get(key)
                             for key in ("pcc_total_w", "pcc_l1_active_power_w",
                                         "pcc_l2_active_power_w",
                                         "pcc_l3_active_power_w",
                                         "inverter_active_power_total_w",
                                         "inverter_l1_active_power_w",
                                         "inverter_l2_active_power_w",
                                         "inverter_l3_active_power_w",
                                         "battery_power_w", "pv_power_w",
                                         "dc_bus_voltage_v")},
                "derived_reactive_estimates": live.get("derived") or {},
                "timestamp": live.get("timestamp"),
                "cycle_id": live.get("cycle_id"),
            },
            "integrated_energy": {
                "session": session_energy,
                "current_setting": window_energy,
                "units": "Wh",
                "basis": ("trapezoidal integration of viewer samples; "
                          "current_setting resets after each verified physical command"),
            },
            "grid_import_criteria": {
                "policy": active_policy,
                "policy_label": active_policy_info["label"],
                "criteria_mode": active_policy_info["criteria_mode"],
                "strict_grid_import_acceptance":
                    active_policy_info["strict_grid_import_acceptance"],
                "blocks_increases_on_breach":
                    active_policy_info["blocks_increases_on_breach"],
                "envelope": envelope,
                "evaluation": evaluation,
                "note": (
                    "Experimental baseline-relative acceptance criteria apply "
                    "strictly; they are not electrical protections. Increases in "
                    "Gdes/Blo/Bup are blocked while breached. Mandatory electrical/"
                    "BMS/freshness protections remain unchanged."
                    if active_policy_info["strict_grid_import_acceptance"] else
                    "Inverter characterization: grid-import/export flows and "
                    "reference margins are recorded as observations and never "
                    "block changes. Mandatory electrical/BMS/freshness protections "
                    "and reviewed physical command bounds remain unchanged."),
            },
            "restoration": restoration,
        }
        if include_static:
            payload["authorization_setup"] = self._authorization_setup_status(
                device, authorization=authorization,
                capabilities=capabilities,
                current_operating_mode=actual_physical_mode)
            payload["control_capabilities"] = capabilities
        return payload

    def _session_public(self, session: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "session_id": session["session_id"],
            "audit_session_id": session.get("audit_session_id"),
            "device_id": session["device_id"],
            "firmware": session.get("firmware"),
            "protocol_version": session.get("protocol_version"),
            "operator": session["operator"],
            "experiment_id": session["experiment_id"],
            "experimental_policy": _session_experimental_policy(session),
            "experimental_policy_info": _experimental_policy_info(
                _session_experimental_policy(session)),
            "restoration_destination": _session_restoration_destination(session),
            "restoration_destination_label": (
                "Self-use (0), mode only"
                if _session_mode_only_self_use(session)
                else "Captured original"),
            "note": session.get("note", ""),
            "status": session["status"],
            "started_at": session["started_at"],
            "original_values": dict(session["original"]),
            "current_verified_values": dict(
                session.get("current_verified") or session["original"]),
            "current_verified_at": session.get("current_verified_at"),
            "original_raw_words": dict(session["original_raw_words"]),
            "original_observed_at": dict(session["original_observed_at"]),
            "extended_original_values": dict(session["extended_original"]),
            "original_ac_power_regulation": dict(session.get("original_ac_power_regulation") or {}),
            "ac_power_regulation_snapshot_sha256": session.get(
                "ac_power_regulation_snapshot_sha256"),
            "original_remote_power": dict(session.get("original_remote_power") or {}),
            "remote_power_snapshot_sha256": session.get(
                "remote_power_snapshot_sha256"),
            "feed_in_limit_used": bool(session.get("feed_in_limit_used")),
            "remote_on_off_used": bool(session.get("remote_on_off_used")),
            "peak_shaving_thresholds_used": bool(
                session.get("peak_shaving_thresholds_used")),
            "peak_shaving_persistent_configuration_accepted": bool(
                session.get("peak_shaving_persistent_configuration_accepted")),
            "peak_shaving_persistent_retention_selected": bool(
                _session_peak_shaving_retention_selected(session)),
            "peak_shaving_decision_reference": session.get(
                "peak_shaving_decision_reference"),
            "peak_restoration_classification": session.get(
                "peak_restoration_classification"),
            "extended_schedule_used": bool(session.get("extended_schedule_used")),
            "unbalanced_support_used": bool(
                session.get("unbalanced_support_used")),
            "restoration_obligations": list(
                session.get("restoration_obligations") or []),
            "restoration_obligation_evidence_at": dict(
                session.get("restoration_obligation_evidence_at") or {}),
            "snapshot_complete": bool(session.get("snapshot_complete")),
            "snapshot_integrity_sha256": session.get("snapshot_integrity_sha256"),
            "physical_snapshot": session.get("physical_snapshot"),
            "restoration_plan_preview": session.get("restoration_plan"),
            "proposed_values": dict(session["proposed"]),
            "baseline": session.get("baseline"),
            "baseline_metrics": session.get("baseline_metrics"),
            "last_review": session.get("last_review"),
            "last_apply": session.get("last_apply"),
            "last_restore": session.get("last_restore"),
            "ownership": session.get("ownership"),
            "physical_transmission": False,
            "execution_enabled": bool(session.get("physical_execution")),
            "recovery_requires_reconciliation": bool(
                session.get("recovery_requires_reconciliation")),
            "uncertain_physical_writes": [
                dict(item) for item in (
                    session.get("uncertain_physical_writes") or [])
                if isinstance(item, Mapping)],
            "physical_execution": session.get("physical_execution"),
            "research_violation_history": list(
                session.get("research_violation_history") or []),
            "authorization": session.get("physical_authorization_public") or {
                "granted": False,
                "physical_write_authorized": False,
                "reason": "No short-lived operator authorization/grant present; "
                          "viewer session is not physical authorization",
            },
        }

    def request_session(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        device = self._device(device_id)
        device_firmware = _device_firmware(device)
        protocol = _device_protocol_version(device)
        forbidden = self._forbidden(device)
        if forbidden:
            return {"request_status": "failure", "error_category": "control_forbidden",
                    "error_message": forbidden["reason"], "state": self.state(device_id)}
        if self.is_shutting_down():
            return self._shutdown_command_refusal("request_session")
        body = dict(body or {})
        operator = body.get("operator") or "viewer-operator"
        experiment_id = body.get("experiment_id") or "interactive-research"
        note = body.get("note") or ""
        if not all(isinstance(value, str) and len(value) <= 200
                   for value in (operator, experiment_id, note)):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "error_message": "operator, experiment_id and note must be bounded text",
                    "state": self.state(device_id)}
        requested_policy = None
        if "experimental_policy" in body:
            try:
                requested_policy = normalize_experimental_policy(
                    body.get("experimental_policy"))
            except ValueError as exc:
                return {"request_status": "failure",
                        "error_category": "invalid_request",
                        "error_message": str(exc),
                        "state": self.state(device_id)}
        physical_authorization, _ = self._physical_authorization_for(device)
        if physical_authorization is not None:
            authorized_policy = normalize_experimental_policy(
                physical_authorization.experimental_policy,
                default=DEFAULT_EXPERIMENTAL_POLICY)
            if requested_policy is not None and requested_policy != authorized_policy:
                return {"request_status": "failure",
                        "error_category": "experimental_policy_mismatch",
                        "error_message": (
                            "Requested experimental policy does not match the "
                            "active physical authorization; select the policy "
                            "before authorizing or finish the current session."),
                        "state": self.state(device_id)}
            experimental_policy = authorized_policy
        else:
            experimental_policy = (requested_policy or
                                   DEFAULT_EXPERIMENTAL_POLICY)
        policy_info = _experimental_policy_info(experimental_policy)
        restoration_destination = _device_restoration_destination(device)
        mode_only_destination = restoration_destination == \
            CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE
        with self._control_operation(device.id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("request_session")
            with self._lock:
                already_active = device.id in self._sessions
            if already_active:
                return {"request_status": "failure",
                        "error_category": "session_already_active",
                        "error_message": "An interactive control session is already active for this device",
                        "state": self.state(device_id)}
            evidence = read_persisted_control_evidence(self.runtime.queries.path, device.id)
            options = (getattr(self.runtime, "ems_config", None) or
                       default_disabled_config()).validation.validation_options()
            options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
            frame = adapter_for(self.runtime, device).frame_for_device(
                device, now=iso_now(), validation_options=options)
            evidence = overlay(evidence, frame)
            records = _actual_records(evidence)
            ac_records = _ac_records(evidence)
            readiness = _build_readiness(self.runtime, device, evidence=evidence, frame=frame)
            live = _live_payload(self.runtime, device, frame=frame)
            original = {key: _actual_int(records.get(key)) for key in PARAMETER_BY_KEY}
            for key in AC_PROPOSAL_KEYS:
                original[key] = _actual_number(ac_records.get(key))
            original_raw = {
                key: (list(records[key].get("raw_words"))
                      if isinstance(records.get(key), Mapping) and
                      isinstance(records[key].get("raw_words"), (list, tuple)) else None)
                for key in PARAMETER_BY_KEY
            }
            for key in AC_PROPOSAL_KEYS:
                record = ac_records.get(key)
                original_raw[key] = (list(record.get("raw_words"))
                                     if isinstance(record, Mapping) and
                                     isinstance(record.get("raw_words"), (list, tuple))
                                     else None)
            original_observed = {
                key: records[key].get("observed_at") if isinstance(records.get(key), Mapping) else None
                for key in PARAMETER_BY_KEY
            }
            for key in AC_PROPOSAL_KEYS:
                record = ac_records.get(key)
                original_observed[key] = (record.get("observed_at")
                                          if isinstance(record, Mapping) else None)
            remote_original = _remote_power_original(evidence)
            for field in REMOTE_POWER_KEYS:
                original[field] = remote_original.get(field)
                raw_value = remote_original.get(field)
                if raw_value is not None:
                    if field in ("reactive_power_setpoint_raw",
                                 "power_factor_setpoint_raw"):
                        word = raw_value & 0xFFFF
                    else:
                        word = raw_value
                    original_raw[field] = [word]
                else:
                    original_raw[field] = None
                original_observed[field] = _remote_power_observed_at(
                    evidence, field)
            config_readback = evidence.get("configuration_readback") or {}
            remote_on_off_original = remote_on_off_value_from_config(
                config_readback)
            original[REMOTE_ON_OFF_FIELD] = remote_on_off_original
            remote_on_off_record = (
                config_readback.get(REMOTE_ON_OFF_FIELD) or
                config_readback.get("remote_on_off_control"))
            if remote_on_off_original is not None:
                raw_words = (remote_on_off_record.get("raw_words")
                             if isinstance(remote_on_off_record, Mapping)
                             else None)
                original_raw[REMOTE_ON_OFF_FIELD] = (
                    list(raw_words) if isinstance(raw_words, (list, tuple))
                    and len(raw_words) == 1 else [remote_on_off_original])
            else:
                original_raw[REMOTE_ON_OFF_FIELD] = None
            original_observed[REMOTE_ON_OFF_FIELD] = (
                remote_on_off_record.get("observed_at")
                if isinstance(remote_on_off_record, Mapping) else None)
            peak_original = peak_shaving_values_from_config(config_readback)
            peak_persistent_decision = self._peak_shaving_decision(device)
            peak_persistent_retention_selected = bool(
                peak_persistent_decision["persistent_configuration_accepted"] and
                _authorization_selects_peak_persistent_retention(
                    physical_authorization))
            peak_restoration_classification = (
                _peak_shaving_restoration_classification(
                    peak_original,
                    persistent_accepted=bool(
                        peak_persistent_decision[
                            "persistent_configuration_accepted"]),
                    explicit_retention_selected=(
                        peak_persistent_retention_selected)))
            peak_class_b_restore = peak_restoration_classification.startswith("B_")
            for field in PEAK_SHAVING_KEYS:
                original[field] = peak_original.get(field)
                record = config_readback.get(field)
                if peak_original.get(field) is not None:
                    raw_words = (record.get("raw_words")
                                 if isinstance(record, Mapping) else None)
                    if isinstance(raw_words, (list, tuple)) and len(raw_words) == 2:
                        original_raw[field] = list(raw_words)
                    else:
                        value = int(peak_original[field])
                        original_raw[field] = [
                            (value >> 16) & 0xFFFF, value & 0xFFFF]
                else:
                    original_raw[field] = None
                original_observed[field] = (
                    record.get("observed_at")
                    if isinstance(record, Mapping) else None)
            original_remote = {field: original.get(field)
                               for field in REMOTE_POWER_KEYS}
            original_ac = {key: original.get(key) for key in AC_PROPOSAL_KEYS}
            ac_snapshot_payload = {
                "values": original_ac,
                "raw_words": {key: original_raw.get(key) for key in AC_PROPOSAL_KEYS},
                "observed_at": {key: original_observed.get(key) for key in AC_PROPOSAL_KEYS},
            }
            ac_snapshot_sha256 = hashlib.sha256(
                json.dumps(ac_snapshot_payload, sort_keys=True, separators=(",", ":"))
                .encode("utf-8")).hexdigest()
            remote_snapshot_sha256 = hashlib.sha256(
                json.dumps({
                    "values": original_remote,
                    "raw_words": {field: original_raw.get(field)
                                  for field in REMOTE_POWER_KEYS},
                    "observed_at": {field: original_observed.get(field)
                                    for field in REMOTE_POWER_KEYS},
                }, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            extended_original = {
                "allowed_feed_in_w": original.get("allowed_feed_in_w"),
                "allowed_grid_import_w": original.get("allowed_grid_import_w"),
                "ac_power_regulation": original_ac,
                "remote_power_control": original_remote,
            }
            base_keys = ("energy_storage_mode", "timeout_s", "timeout_action",
                         "gdes_w", "blo_w", "bup_w")
            snapshot_complete = all(isinstance(original.get(key), int) for key in base_keys)
            physical_snapshot = None
            restoration_plan = None
            snapshot_error = None
            if snapshot_complete:
                try:
                    raw_words = {
                        0x1110: [original["energy_storage_mode"]],
                        0x1184: [original["timeout_s"], original["timeout_action"]],
                        0x1187: encode_passive_setpoints(
                            original["gdes_w"], original["blo_w"], original["bup_w"]),
                    }
                    physical_snapshot = build_physical_snapshot_from_readback(
                        {
                            "energy_storage_mode": original["energy_storage_mode"],
                            "timeout_s": original["timeout_s"],
                            "timeout_action": original["timeout_action"],
                            "gdes_w": original["gdes_w"],
                            "blo_w": original["blo_w"], "bup_w": original["bup_w"],
                            "raw_words": raw_words,
                        },
                        device_id=device.id,
                        firmware=device_firmware,
                        protocol_version=protocol,
                        captured_at=iso_now(),
                        provenance={
                            "source": "interactive_persisted_fc03_readback",
                            "read_only_snapshot": True,
                            "physical_transmission": False,
                        })
                    restoration_plan = build_physical_restoration_plan(
                        physical_snapshot,
                        restoration_destination=restoration_destination)
                    if (not mode_only_destination and
                            extended_original["allowed_feed_in_w"] is not None and
                            extended_original["allowed_grid_import_w"] is not None):
                        restoration_plan["extended_schedule_candidate"] = {
                            "register_address": 0x1187, "register_width": 10,
                            "register_hex": "0x1187",
                            "raw_encoded_words": encode_passive_scheduling(
                                original["gdes_w"], original["blo_w"],
                                original["bup_w"],
                                extended_original["allowed_feed_in_w"],
                                extended_original["allowed_grid_import_w"]),
                            "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                            "note": "10-word alternative candidate; do not assume six-word or ten-word write width",
                        }
                    ac_restore = {
                        "snapshot_sha256": ac_snapshot_sha256,
                        "original_values": dict(original_ac),
                        "order_physically_unverified": True,
                        "prepared_only": True,
                        "executable": False,
                        "physical_transmission": False,
                        "candidates": [],
                        "note": ("AC-regulation original values captured for "
                                 "restoration preview only; ordering relative to "
                                 "timeout/setpoints/mode is unverified and no candidate executes."),
                    }
                    if isinstance(original.get("unbalanced_support"), int):
                        restoration_plan.setdefault("expected_readback", {})[
                            "unbalanced_support"] = original["unbalanced_support"]
                        ac_restore["candidates"].append({
                            "action": "restore_unbalanced_support_0x1038",
                            "register_address": 0x1038, "register_width": 1,
                            "register_hex": "0x1038",
                            "raw_encoded_words": [original["unbalanced_support"]],
                            "expected_readback": {
                                "unbalanced_support": original["unbalanced_support"]},
                            "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                            "executable": False, "physical_transmission": False,
                            "order_physically_unverified": True,
                        })
                    if isinstance(original.get("feed_in_limitation_mode"), int) and \
                            isinstance(original.get("feed_in_power_limit_w"), int):
                        if original["feed_in_power_limit_w"] % 100 != 0:
                            raise ValueError("Captured feed-in power limit is not a multiple of 100 W")
                        raw_ac = [original["feed_in_limitation_mode"],
                                  original["feed_in_power_limit_w"] // 100]
                        restoration_plan.setdefault("expected_readback", {}).update({
                            "feed_in_limitation_mode": original["feed_in_limitation_mode"],
                            "feed_in_power_limit_w": original["feed_in_power_limit_w"],
                        })
                        ac_restore["candidates"].append({
                            "action": "restore_feed_in_limitation_block_0x1023",
                            "register_address": 0x1023, "register_width": 2,
                            "register_hex": "0x1023",
                            "raw_encoded_words": raw_ac,
                            "expected_readback": {
                                "feed_in_limitation_mode": original["feed_in_limitation_mode"],
                                "feed_in_power_limit_w": original["feed_in_power_limit_w"],
                            },
                            "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                            "executable": False, "physical_transmission": False,
                            "order_physically_unverified": True,
                        })
                    peak_original_values = {
                        field: original.get(field) for field in PEAK_SHAVING_KEYS}
                    if peak_class_b_restore:
                        restoration_plan["peak_shaving_thresholds_restoration"] = {
                            "register_address": PEAK_SHAVING_ADDRESS,
                            "register_width": PEAK_SHAVING_WIDTH,
                            "register_hex": "0x1130",
                            "original": dict(peak_original_values),
                            "configured": dict(peak_original_values),
                            "classification": peak_restoration_classification,
                            "exact_restoration_possible": False,
                            "mode_only_restore": True,
                            "retain_configured_thresholds": True,
                            "persistent_configuration_accepted": True,
                            "persistent_retention_selected": True,
                            "decision_reference": peak_persistent_decision[
                                "decision_reference"],
                            "threshold_restoration_performed": False,
                            "note": ("Accepted operator decision classifies this "
                                     "configuration as B: restore the original "
                                     "operating mode only and retain configured "
                                     "persistent Peak Shaving thresholds. "
                                     "Original captured values remain preserved "
                                     "in the session and audit history; no "
                                     "threshold write is planned."),
                            "executable": False,
                            "physical_transmission": False,
                            "supervised_recovery_required": True,
                        }
                    elif peak_shaving_values_in_manufacturer_range(
                            peak_original_values):
                        peak_words = encode_peak_shaving_block(
                            peak_original_values)
                        restoration_plan.setdefault("expected_readback", {}).update(
                            peak_original_values)
                        ac_restore["candidates"].append({
                            "action": "restore_peak_shaving_thresholds_0x1130",
                            "register_address": PEAK_SHAVING_ADDRESS,
                            "register_width": PEAK_SHAVING_WIDTH,
                            "register_hex": "0x1130",
                            "raw_encoded_words": peak_words,
                            "expected_readback": dict(peak_original_values),
                            "ordered_after_mode_restore": True,
                            "physical_threshold_writes_enabled_by_operator_decision": bool(
                                self._peak_shaving_writes_enabled(device)),
                            "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                            "executable": False, "physical_transmission": False,
                            "order_physically_unverified": True,
                        })
                    else:
                        restoration_plan["peak_shaving_thresholds_restoration"] = {
                            "register_address": PEAK_SHAVING_ADDRESS,
                            "register_width": PEAK_SHAVING_WIDTH,
                            "register_hex": "0x1130",
                            "original": dict(peak_original_values),
                            "exact_restoration_possible": False,
                            "classification": (
                                "C_not_established_original_outside_writable_range"
                                if all(isinstance(peak_original_values.get(f), int)
                                       for f in PEAK_SHAVING_KEYS)
                                else "C_original_readback_missing"),
                            "note": ("Observed/original 0x1130/4 thresholds are "
                                     "outside the documented manufacturer-safe "
                                     "writable range [100,65535] W or were not "
                                     "captured; exact restoration is not "
                                     "established and this configuration is "
                                     "preserved read-only."),
                            "executable": False,
                            "physical_transmission": False,
                            "supervised_recovery_required": True,
                        }
                    restoration_plan["ac_power_regulation_restoration"] = ac_restore
                    if isinstance(original.get(REMOTE_ON_OFF_FIELD), int):
                        restoration_plan.setdefault("expected_readback", {})[
                            REMOTE_ON_OFF_FIELD] = original[REMOTE_ON_OFF_FIELD]
                        restoration_plan["remote_on_off_restoration"] = {
                            "register_address": REMOTE_ON_OFF_ADDRESS,
                            "register_width": REMOTE_ON_OFF_WIDTH,
                            "register_hex": "0x1104",
                            "raw_encoded_words": [original[REMOTE_ON_OFF_FIELD]],
                            "decoded": {REMOTE_ON_OFF_FIELD:
                                        original[REMOTE_ON_OFF_FIELD]},
                            "note": ("Restore exact original 0x1104 remote on/off "
                                     "value after remote power block/feed-in and "
                                     "before schedule/mode where present; "
                                     "operational power control only, not "
                                     "electrical isolation."),
                            "executable": False,
                            "physical_transmission": False,
                            "order_physically_unverified": True,
                            "supervised_recovery_required": True,
                        }
                    if all(isinstance(original.get(field), int)
                           for field in REMOTE_POWER_KEYS):
                        remote_words = encode_remote_power_block(original_remote)
                        restoration_plan["remote_power_block_restoration"] = {
                            "register_address": REMOTE_POWER_BLOCK_ADDRESS,
                            "register_width": REMOTE_POWER_BLOCK_WIDTH,
                            "register_hex": "0x1105",
                            "raw_encoded_words": remote_words,
                            "decoded": dict(original_remote),
                            "snapshot_sha256": remote_snapshot_sha256,
                            "restore_order": 0,
                            "note": ("Restore exact original 0x1105/5 block "
                                     "first to disable remote control, then "
                                     "restore Passive schedule/mode if changed."),
                            "executable": False,
                            "physical_transmission": False,
                            "supervised_recovery_required": True,
                        }
                    restoration_plan["order_physically_unverified"] = True
                except (PhysicalCommissioningError, ValueError) as exc:
                    snapshot_complete = False
                    snapshot_error = str(exc)
            restrictions = _restriction_entries(readiness)
            baseline_metrics = _fresh_live_metrics(live)
            for key in ("battery_voltage_v", "battery_current_a",
                        "pv1_power_w", "pv2_power_w", "load_power_w",
                        "load_active_power_total_w", "load_l1_active_power_w",
                        "load_l2_active_power_w", "load_l3_active_power_w"):
                baseline_metrics[key] = _fresh_normalized_value(live, key)
            started_at = iso_now()
            audit_session_id = None
            try:
                store = self._open_audit()
                try:
                    audit_session_id = store.begin_session(
                        device_id=device.id,
                        firmware=device_firmware,
                        operator=operator,
                        authorization={
                            "authorization_id": "interactive-preparation-session",
                            "operator": operator,
                            "experiment_id": experiment_id,
                            "physical_execution_authorized": False,
                            "preparation_only": True,
                        },
                        started_at=started_at,
                        execution_classification=EXECUTION_CLASSIFICATION)
                    store.record_event(audit_session_id, "interactive_control_session_requested", {
                        "device_id": device.id,
                        "firmware": device_firmware,
                        "protocol_version": protocol,
                        "operator": operator,
                        "experiment_id": experiment_id,
                        "note": note,
                        "experimental_policy": experimental_policy,
                        "experimental_policy_label": policy_info["label"],
                        "criteria_mode": policy_info["criteria_mode"],
                        "snapshot_complete": snapshot_complete,
                        "snapshot_integrity_sha256": (physical_snapshot or {}).get(
                            "integrity_sha256"),
                        "snapshot_error": snapshot_error,
                        "restoration_destination": restoration_destination,
                        "restriction_codes": [item["code"] for item in restrictions],
                        "summary": "Control session requested (preparation/review only; no physical writes)",
                        "display_label": "Session requested",
                        "physical_transmission": False,
                        "execution_classification": EXECUTION_CLASSIFICATION,
                    })
                finally:
                    store.close()
            except Exception as exc:
                return {"request_status": "failure",
                        "error_category": "audit_store_unavailable",
                        "error_message": f"{type(exc).__name__}: {exc}",
                        "state": self.state(device_id)}
            session = {
                "session_id": str(uuid.uuid4()),
                "audit_session_id": audit_session_id,
                "device_id": device.id,
                "firmware": device_firmware,
                "protocol_version": protocol,
                "operator": operator,
                "experiment_id": experiment_id,
                "note": note,
                "experimental_policy": experimental_policy,
                "status": "active_preparation_only",
                "started_at": started_at,
                "restoration_destination": restoration_destination,
                "peak_shaving_persistent_configuration_accepted": bool(
                    peak_persistent_decision[
                        "persistent_configuration_accepted"]),
                "peak_shaving_decision_reference": (
                    peak_persistent_decision["decision_reference"]),
                "peak_restoration_classification": (
                    peak_restoration_classification),
                "peak_shaving_persistent_retention_selected": bool(
                    peak_persistent_retention_selected),
                "original": original,
                "original_raw_words": original_raw,
                "original_observed_at": original_observed,
                "original_ac_power_regulation": original_ac,
                "ac_power_regulation_snapshot_sha256": ac_snapshot_sha256,
                "original_remote_power": original_remote,
                "remote_power_snapshot_sha256": remote_snapshot_sha256,
                "extended_original": extended_original,
                "snapshot_complete": snapshot_complete,
                "snapshot_error": snapshot_error,
                "snapshot_integrity_sha256": (physical_snapshot or {}).get("integrity_sha256"),
                "physical_snapshot": physical_snapshot,
                "restoration_plan": restoration_plan,
                "proposed": {
                    **{key: (original.get(key) if original.get(key) is not None else 0)
                       for key in PARAMETER_BY_KEY},
                    **{key: original.get(key) for key in AC_PROPOSAL_KEYS},
                    **{key: original.get(key) for key in REMOTE_POWER_KEYS},
                    REMOTE_ON_OFF_FIELD: original.get(REMOTE_ON_OFF_FIELD),
                    **{key: original.get(key) for key in PEAK_SHAVING_KEYS},
                },
                "baseline": {
                    "captured_at": live["timestamp"],
                    "cycle_id": live["cycle_id"],
                    "metrics": live["computed"],
                    "normalized": live["normalized"],
                    "raw": live["raw"],
                },
                "baseline_metrics": baseline_metrics,
                "last_review": None,
                "last_apply": None,
                "last_restore": None,
                "uncertain_physical_writes": [],
                "ownership": {
                    "status": "monitoring_acquisition_active",
                    "exclusive_control_ownership": False,
                    "physical_handover_performed": False,
                    "note": "Production monitoring remains the single active channel owner; "
                            "no second Modbus master or serial port was opened.",
                },
            }
            session["current_verified"] = dict(original)
            session["current_verified_at"] = started_at
            session["research_envelope"] = _default_research_envelope(session)
            initial_sample = _new_research_energy_sample(
                live, at=started_at, cycle_id=live.get("cycle_id"))
            session["research_baseline_samples"] = [dict(initial_sample)]
            session["research_energy_samples"] = []
            session["research_window_samples"] = []
            session["research_window_started_at"] = None
            session["research_breach_tracking"] = {}
            if session["snapshot_complete"] and session["physical_snapshot"]:
                from ari_sofar.command.recovery import _atomic_new, _digest
                capture = {
                    "contract": "ari_restoration_recovery_snapshot_v1",
                    "captured_at": started_at,
                    "session_id": session["session_id"],
                    "audit_session_id": session["audit_session_id"],
                    "device_id": device.id,
                    "firmware": device_firmware,
                    "protocol_version": protocol,
                    "started_at": started_at,
                    "experimental_policy": experimental_policy,
                    "restoration_destination": restoration_destination,
                    "extended_schedule_used": False,
                    "feed_in_limit_used": False,
                    "remote_on_off_used": False,
                    "peak_shaving_thresholds_used": False,
                    "peak_shaving_persistent_configuration_accepted": bool(
                        peak_persistent_decision[
                            "persistent_configuration_accepted"]),
                    "peak_shaving_persistent_retention_selected": bool(
                        peak_persistent_retention_selected),
                    "peak_shaving_decision_reference": (
                        peak_persistent_decision["decision_reference"]),
                    "peak_restoration_classification": (
                        peak_restoration_classification),
                    "original_values": dict(original),
                    "original_raw_words": dict(original_raw),
                    "original_observed_at": dict(original_observed),
                    "original_remote_power": dict(original_remote),
                    "remote_power_snapshot_sha256": remote_snapshot_sha256,
                    "original_ac_power_regulation": dict(original_ac),
                    "ac_power_regulation_snapshot_sha256": ac_snapshot_sha256,
                    "current_verified_values": dict(original),
                    "current_verified_at": started_at,
                    "snapshot_integrity_sha256": session["snapshot_integrity_sha256"],
                    "physical_snapshot": session["physical_snapshot"],
                    "physical_execution": None,
                    "restoration_plan_preview": restoration_plan,
                }
                capture["capture_sha256"] = _digest(capture)
                capture_path = (Path(self.runtime.queries.path).parent /
                                "control-recovery-snapshots" /
                                (session["session_id"] + ".json"))
                _atomic_new(capture_path, capture)
                self._physical_audit_event(
                    session, "physical_session_original_snapshot_preserved",
                    {"snapshot_sha256": session["snapshot_integrity_sha256"],
                     "original_values": dict(original),
                     "original_raw_words": dict(original_raw),
                     "capture_sha256": capture["capture_sha256"],
                     "peak_shaving_persistent_configuration_accepted": bool(
                         peak_persistent_decision[
                             "persistent_configuration_accepted"]),
                     "peak_shaving_persistent_retention_selected": bool(
                         peak_persistent_retention_selected),
                     "peak_shaving_decision_reference": (
                         peak_persistent_decision["decision_reference"]),
                     "peak_restoration_classification": (
                         peak_restoration_classification),
                     "restoration_destination": restoration_destination,
                     "physical_transmission": False})
            self._ensure_session_continuous_hold(device, session)
            with self._lock:
                self._sessions[device.id] = session
                session_public = self._session_public(session)
        return {"request_status": "success", "session": session_public,
                "state": self.state(device_id)}

    def _require_session(self, device_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        device = self._device(device_id)
        forbidden = self._forbidden(device)
        if forbidden:
            raise ValueError(forbidden["reason"])
        session = self._sessions.get(device.id)
        if session is None:
            raise ValueError("No active interactive control session; request a session first")
        progress.stage(session_id=session.get("session_id"))
        return device, session

    def propose(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("propose")
            error = None
            with self._lock:
                try:
                    device, session = self._require_session(device_id)
                except ValueError as exc:
                    error = exc
            if error is not None:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(error), "state": self.state(device_id)}
            values = body.get("values") if isinstance(body, Mapping) else None
            if not isinstance(values, Mapping) or not values:
                return {"request_status": "failure", "error_category": "invalid_request",
                        "error_message": "values mapping is required",
                        "state": self.state(device_id)}
            limits = _theme_limit_values(getattr(self.runtime, "ems_config", None))
            active_authorization, _ = self._physical_authorization_for(device)
            extended_scope = (
                active_authorization.scope_for(
                    PASSIVE_EXTENDED_REGISTER_ADDRESS,
                    PASSIVE_EXTENDED_REGISTER_WIDTH)
                if active_authorization is not None else None)
            if extended_scope is not None and \
                    extended_scope.kind != "passive_schedule_extended":
                extended_scope = None
            with self._lock:
                proposed = dict(session["proposed"])
                original_snapshot = dict(session["original"])
                current_snapshot = dict(
                    session.get("current_verified") or original_snapshot)
            errors = []
            for key, raw_value in values.items():
                spec = PARAMETER_BY_KEY.get(key)
                remote_key = key in REMOTE_POWER_KEYS
                remote_on_off_key = key == REMOTE_ON_OFF_FIELD
                peak_key = key in PEAK_SHAVING_KEYS
                ac_spec = (None if (remote_key or remote_on_off_key or peak_key) else
                           AC_REGULATION_BY_KEY.get(key) if spec is None else None)
                if spec is None and ac_spec is None and not remote_key and \
                        not remote_on_off_key and not peak_key:
                    errors.append(f"unknown parameter {key!r}")
                    continue
                if isinstance(raw_value, bool) or not isinstance(raw_value, int):
                    errors.append(f"{key} must be an integer")
                    continue
                if peak_key:
                    if original_snapshot.get(key) is None and not all(
                            original_snapshot.get(field) is not None
                            for field in PEAK_SHAVING_KEYS):
                        errors.append(
                            f"{key} has no verified original threshold readback; "
                            "cannot prepare a proposal or restoration value")
                        continue
                    low, high = PEAK_SHAVING_MAX_BOUNDS[key]
                    if not low <= raw_value <= high:
                        errors.append(
                            f"{key}={raw_value} outside manufacturer-safe range "
                            f"[{low}, {high}] W (atomic 0x1130/4 block)")
                        continue
                    proposed[key] = raw_value
                    continue
                if remote_on_off_key:
                    if original_snapshot.get(key) is None:
                        errors.append(
                            f"{key} has no verified original remote on/off readback; "
                            "cannot prepare a proposal or restoration value")
                        continue
                    ok_value, reason_value = validate_remote_on_off_value(raw_value)
                    if not ok_value:
                        errors.append(
                            f"{key}={raw_value} invalid: {reason_value}")
                        continue
                    proposed[key] = raw_value
                    continue
                if remote_key:
                    if original_snapshot.get(key) is None:
                        errors.append(
                            f"{key} has no verified original remote-power readback; "
                            "cannot prepare a proposal or restoration value")
                        continue
                    proposed[key] = raw_value
                    continue
                if key in EXTENDED_SCHEDULE_KEYS and extended_scope is not None:
                    if original_snapshot.get(key) is None:
                        errors.append(
                            f"{key} has no verified original extended schedule "
                            "readback; cannot prepare a proposal")
                        continue
                    bounds = extended_scope.bounds_dict.get(key)
                    if bounds is None or not bounds[0] <= raw_value <= bounds[1]:
                        errors.append(
                            f"{key}={raw_value} outside active extended schedule "
                            f"authorization bounds {bounds}")
                        continue
                    proposed[key] = raw_value
                    continue
                if ac_spec is not None:
                    if not ac_spec["proposal_editable"]:
                        current = original_snapshot.get(key)
                        if raw_value != current:
                            errors.append(f"{key} is read-only: {ac_spec['restriction']}")
                        continue
                    original_value = original_snapshot.get(key)
                    if original_value is None:
                        errors.append(
                            f"{key} has no verified original physical readback; "
                            "cannot prepare a proposal or restoration value")
                        continue
                    bounds = _ac_proposal_bounds(ac_spec, limits)
                    low, high = bounds["min"], bounds["max"]
                    if low is None or high is None or not low <= raw_value <= high:
                        errors.append(
                            f"{key}={raw_value} outside operator proposal range "
                            f"[{low}, {high}] ({bounds['note']})")
                        continue
                    if key == "feed_in_power_limit_w" and raw_value % 100 != 0:
                        errors.append(
                            f"{key}={raw_value} must be a multiple of 100 W "
                            "(documented register scale 100 W / 0.1 kW)")
                        continue
                    proposed[key] = raw_value
                    continue
                if not spec["proposal_editable"]:
                    current = original_snapshot.get(key)
                    if raw_value != current:
                        errors.append(f"{key} is read-only: {spec['restriction']}")
                    continue
                low, high = _proposal_bounds(spec, limits)
                if not low <= raw_value <= high:
                    errors.append(
                        f"{key}={raw_value} outside operator proposal range [{low}, {high}] "
                        "(EMS configured research limits; not manufacturer BMS permission)")
                    continue
                if key == "energy_storage_mode" and raw_value not in (0, 3, 4):
                    errors.append(
                        "energy_storage_mode proposal is restricted to 0 self-use, "
                        "3 Passive or 4 Peak Shaving")
                    continue
                proposed[key] = raw_value
            if proposed.get("blo_w", 0) > proposed.get("bup_w", 0):
                errors.append("Blo must be <= Bup")
            if any(key in PEAK_SHAVING_KEYS for key in values):
                peak_proposal = {field: proposed.get(field)
                                 for field in PEAK_SHAVING_KEYS}
                ok_peak, reason_peak = validate_peak_shaving_values(
                    peak_proposal)
                if not ok_peak:
                    errors.append(
                        "0x1130/4 Peak Shaving thresholds proposal invalid "
                        f"(atomic four-word block requires both thresholds): {reason_peak}")
            if any(key in REMOTE_POWER_KEYS for key in values):
                remote_values = {field: proposed.get(field)
                                 for field in REMOTE_POWER_KEYS}
                ok, reason = validate_remote_power_values(remote_values)
                if not ok:
                    errors.append(
                        f"0x1105/5 remote power block proposal invalid: {reason}")
            if errors:
                return {"request_status": "failure",
                        "error_category": "proposal_validation_failed",
                        "error_message": "; ".join(errors),
                        "errors": errors, "state": self.state(device_id)}
            changed = {key: value for key, value in proposed.items()
                       if value != current_snapshot.get(key)}
            with self._lock:
                session["proposed"] = proposed
                session["last_review"] = None
            self._record_event(session, "interactive_control_proposal_updated", {
                "changed_values": changed,
                "proposed_values": proposed,
                "summary": "Proposed values updated (no physical command transmitted)",
                "display_label": "Proposal updated",
                "physical_transmission": False,
            })
        return {"request_status": "success",
                "proposed_values": dict(proposed),
                "changed_values": changed,
                "state": self.state(device_id)}

    def _command_review(self, device, session, restrictions,
                        physical_authorization=None) -> dict[str, Any]:
        original = session["original"]
        current_verified = session.get("current_verified") or dict(original)
        proposed = session["proposed"]
        peak_decision = self._peak_shaving_decision(device)
        peak_writes_enabled = self._peak_shaving_writes_enabled(device)
        peak_original_snapshot = {
            field: original.get(field) for field in PEAK_SHAVING_KEYS}
        peak_original_in_range = bool(
            _peak_shaving_complete_integer_values(peak_original_snapshot) and
            peak_shaving_values_in_manufacturer_range(peak_original_snapshot))
        peak_class_b_restore = _session_peak_shaving_class_b(session)
        device_mode_values = device_operating_mode_allowed_values(device)
        mode_write_supported = bool(
            device_peak_shaving_mode4_supported(device) and
            4 in device_mode_values)
        commands = []
        firmware = _device_firmware(device)
        protocol = _device_protocol_version(device)
        identity_kwargs = {
            "protocol_version": protocol or None,
            "gateway_channel": str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
            "slave_id": getattr(_physical_gateway_target(device), "slave_id", None),
        }
        editable_keys = (tuple(PARAMETER_BY_KEY) + tuple(AC_PROPOSAL_KEYS)
                         + tuple(REMOTE_POWER_KEYS) + (REMOTE_ON_OFF_FIELD,)
                         + PEAK_SHAVING_KEYS)
        changes = {key: {"original": current_verified.get(key),
                         "proposed": proposed.get(key),
                         "captured_original": original.get(key)}
                   for key in editable_keys
                   if proposed.get(key) != current_verified.get(key)}
        readiness = _command_readiness(restrictions, session)
        readiness_by_category = {item["category"]: item for item in readiness}
        restrictions_by_code = {item["code"]: item for item in restrictions}

        def category_restrictions(category):
            entry = readiness_by_category.get(category) or {}
            return [code for code in entry.get("applicable_blocker_codes", [])
                    if code in restrictions_by_code]

        def add_plan(plan_dict, *, width_candidate, command_category,
                     extra_restrictions=None):
            plan_dict = dict(plan_dict)
            plan_dict.update({
                "executable": False,
                "physical_transmission": False,
                "prepared_only": True,
                "command_category": command_category,
                "category": command_category,
                "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                "write_width_verified": False,
                "width_candidate": width_candidate,
                "restrictions": list(
                    extra_restrictions if extra_restrictions is not None
                    else category_restrictions(command_category)),
                "record_kind": "interactive_physical_control_command_review",
            })
            commands.append(plan_dict)

        if proposed.get("energy_storage_mode") != current_verified.get("energy_storage_mode"):
            plan = prepare_command_plan(
                CommandType.PREPARE_OPERATING_MODE_TRANSITION,
                device_id=device.id, firmware=firmware, transport="remote_rtu",
                mode=proposed["energy_storage_mode"],
                allow_unverified_peak_shaving=True)
            extra = category_restrictions("operating_mode_selection")
            if proposed["energy_storage_mode"] == 3 and \
                    "watchdog_not_verified" in restrictions_by_code and \
                    "watchdog_not_verified" not in extra:
                extra.append("watchdog_not_verified")
            add_plan(plan.to_dict(), width_candidate="single_register_fc16",
                     command_category="operating_mode_selection",
                     extra_restrictions=extra)
        if proposed.get("timeout_s") != current_verified.get("timeout_s") or \
                proposed.get("timeout_action") != current_verified.get("timeout_action"):
            plan = prepare_command_plan(
                CommandType.PREPARE_WATCHDOG_CONFIGURATION,
                device_id=device.id, firmware=firmware, transport="remote_rtu",
                timeout_s=proposed["timeout_s"],
                timeout_action=proposed["timeout_action"])
            add_plan(plan.to_dict(), width_candidate="two_word_timeout_group_fc16",
                     command_category="passive_scheduling")
        extended_scope_review = (
            physical_authorization.scope_for(
                PASSIVE_EXTENDED_REGISTER_ADDRESS,
                PASSIVE_EXTENDED_REGISTER_WIDTH)
            if physical_authorization is not None else None)
        six_scope_review = (
            physical_authorization.scope_for(
                PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                PASSIVE_SCHEDULE_REGISTER_WIDTH)
            if physical_authorization is not None else None)
        use_extended_scope = bool(
            extended_scope_review is not None and
            extended_scope_review.kind == "passive_schedule_extended" and
            (six_scope_review is None or any(
                proposed.get(field) != current_verified.get(field)
                for field in EXTENDED_SCHEDULE_KEYS)))
        setpoint_changed = any(
            proposed.get(key) != current_verified.get(key)
            for key in PASSIVE_EXTENDED_FIELDS)
        if setpoint_changed:
            if use_extended_scope:
                extended_proposed = {field: proposed.get(field)
                                     for field in PASSIVE_EXTENDED_FIELDS}
                extended_current = {field: current_verified.get(field)
                                    for field in PASSIVE_EXTENDED_FIELDS}
                try:
                    plan = build_physical_command_plan(
                        device.id, firmware, value=extended_proposed,
                        original_value=extended_current,
                        register_address=PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                        register_width=PASSIVE_EXTENDED_REGISTER_WIDTH,
                        **identity_kwargs)
                except PhysicalCommandError as exc:
                    commands.append({
                        "command_id": str(uuid.uuid4()),
                        "command_type": "prepare_extended_passive_scheduling_block",
                        "command_category": "passive_scheduling",
                        "category": "passive_scheduling",
                        "device_id": device.id, "firmware": firmware,
                        "register_address": 0x1187, "register_width": 10,
                        "prepared_only": True, "physical_transmission": False,
                        "executable": False,
                        "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                        "width_candidate": "ten_word_v141_v143",
                        "status": "invalid_extended_passive_schedule",
                        "restrictions": [str(exc)],
                    })
                else:
                    add_plan(plan, width_candidate="ten_word_v141_v143",
                             command_category="passive_scheduling",
                             extra_restrictions=[
                                 "exact_ten_word_extended_passive_scope",
                                 "extended_fields_sign_semantics_conflict"])
            else:
                gdes = proposed["gdes_w"]
                blo = proposed["blo_w"]
                bup = proposed["bup_w"]
                six = prepare_command_plan(
                    CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
                    device_id=device.id, firmware=firmware, transport="remote_rtu",
                    gdes_w=gdes, blo_w=blo, bup_w=bup)
                add_plan(six.to_dict(),
                         width_candidate="six_word_v122_community",
                         command_category="passive_scheduling")
                feed = original.get("allowed_feed_in_w")
                imp = original.get("allowed_grid_import_w")
                if isinstance(feed, int) and isinstance(imp, int):
                    words = encode_passive_scheduling(gdes, blo, bup, feed, imp)
                    ten = {
                        "command_id": str(uuid.uuid4()),
                        "command_type": "prepare_extended_passive_scheduling_block",
                        "device_id": device.id,
                        "firmware": firmware,
                        "protocol_version": _device_protocol_version(device),
                        "transport": "remote_rtu",
                        "function_code": 16,
                        "register_address": 0x1187,
                        "register_width": 10,
                        "register_hex": "0x1187",
                        "proposed_value": {
                            "gdes_w": gdes, "blo_w": blo, "bup_w": bup,
                            "allowed_feed_in_w": feed,
                            "allowed_grid_import_w": imp,
                        },
                        "raw_encoded_words": words,
                        "encoding": "five high-word-first signed I32 fields: Gdes, Blo, Bup, Allowed feed-in, Allowed grid import",
                        "unit": "W",
                        "expected_readback": {
                            "raw_words": list(words),
                            "decoded": {
                                "gdes_w": gdes, "blo_w": blo, "bup_w": bup,
                                "allowed_feed_in_w": feed,
                                "allowed_grid_import_w": imp,
                            },
                        },
                        "documented_source": "SOFAR V1.41/V1.43 section 5.12; actual physical read 0x1187/10 acquired",
                    }
                    add_plan(ten, width_candidate="ten_word_v141_v143",
                             command_category="passive_scheduling")
                else:
                    commands.append({
                        "command_id": str(uuid.uuid4()),
                        "command_type": "prepare_extended_passive_scheduling_block",
                        "command_category": "passive_scheduling",
                        "category": "passive_scheduling",
                        "device_id": device.id, "firmware": firmware,
                        "register_address": 0x1187, "register_width": 10,
                        "prepared_only": True, "physical_transmission": False,
                        "executable": False,
                        "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                        "width_candidate": "ten_word_v141_v143",
                        "status": "unavailable_missing_original_extended_values",
                        "restrictions": ["missing_original_extended_values",
                                         "firmware_write_width_unverified"],
                    })
        feed_mode_changed = (
            proposed.get("feed_in_limitation_mode") !=
            current_verified.get("feed_in_limitation_mode"))
        feed_power_changed = (
            proposed.get("feed_in_power_limit_w") !=
            current_verified.get("feed_in_power_limit_w"))
        if feed_mode_changed or feed_power_changed:
            mode_value = proposed.get("feed_in_limitation_mode")
            power_value = proposed.get("feed_in_power_limit_w")
            if not isinstance(mode_value, int) or not isinstance(power_value, int):
                commands.append({
                    "command_id": str(uuid.uuid4()),
                    "command_type": "prepare_ac_feed_in_limit_block",
                    "command_category": "ac_power_regulation",
                    "category": "ac_power_regulation",
                    "device_id": device.id, "firmware": firmware,
                    "register_address": 0x1023, "register_width": 2,
                    "prepared_only": True, "physical_transmission": False,
                    "executable": False,
                    "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                    "width_candidate": "two_word_feed_in_limit_block_fc16",
                    "status": "unavailable_missing_original_feed_in_values",
                    "restrictions": ["missing_original_feed_in_values"],
                })
            elif power_value % 100 != 0:
                commands.append({
                    "command_id": str(uuid.uuid4()),
                    "command_type": "prepare_ac_feed_in_limit_block",
                    "command_category": "ac_power_regulation",
                    "category": "ac_power_regulation",
                    "device_id": device.id, "firmware": firmware,
                    "register_address": 0x1023, "register_width": 2,
                    "prepared_only": True, "physical_transmission": False,
                    "executable": False,
                    "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                    "width_candidate": "two_word_feed_in_limit_block_fc16",
                    "status": "invalid_power_not_multiple_of_100_w",
                    "restrictions": ["feed_in_power_limit_type_range_conflict"],
                })
            else:
                feed_in_current = {field: current_verified.get(field)
                                   for field in FEED_IN_LIMIT_FIELDS}
                feed_in_proposed = {
                    "feed_in_limitation_mode": mode_value,
                    "feed_in_power_limit_w": power_value,
                }
                try:
                    plan = build_feed_in_limit_plan(
                        device.id, firmware,
                        proposed=feed_in_proposed,
                        current=feed_in_current,
                        **identity_kwargs)
                except PhysicalCommandError as exc:
                    commands.append({
                        "command_id": str(uuid.uuid4()),
                        "command_type": "prepare_feed_in_limit_block",
                        "command_category": "ac_power_regulation",
                        "category": "ac_power_regulation",
                        "device_id": device.id, "firmware": firmware,
                        "register_address": 0x1023, "register_width": 2,
                        "prepared_only": True, "physical_transmission": False,
                        "executable": False,
                        "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                        "width_candidate": "two_word_feed_in_limit_block_fc16",
                        "status": "invalid_feed_in_limit_block",
                        "restrictions": [str(exc)],
                    })
                else:
                    plan["command_type"] = "prepare_ac_feed_in_limit_block"
                    plan["documented_source"] = (
                        "SOFAR 2021/V1.22/V1.41/V1.43; manual V13.2 section "
                        "7.4.3 item 3; sofar-modbus 0.34 grouped write note")
                    add_plan(
                        plan,
                        width_candidate="two_word_feed_in_limit_block_fc16",
                        command_category="ac_power_regulation",
                        extra_restrictions=["exact_two_word_feed_in_limit_scope"])
        remote_on_off_changed = (
            proposed.get(REMOTE_ON_OFF_FIELD) !=
            current_verified.get(REMOTE_ON_OFF_FIELD))
        if remote_on_off_changed:
            value = proposed.get(REMOTE_ON_OFF_FIELD)
            current_value = current_verified.get(REMOTE_ON_OFF_FIELD)
            try:
                plan = build_remote_on_off_plan(
                    device.id, firmware, proposed=value,
                    current=current_value, **identity_kwargs)
            except PhysicalCommandError as exc:
                commands.append({
                    "command_id": str(uuid.uuid4()),
                    "command_type": "prepare_remote_on_off_control",
                    "command_category": "ac_power_regulation",
                    "category": "ac_power_regulation",
                    "device_id": device.id, "firmware": firmware,
                    "register_address": REMOTE_ON_OFF_ADDRESS,
                    "register_width": REMOTE_ON_OFF_WIDTH,
                    "prepared_only": True, "physical_transmission": False,
                    "executable": False,
                    "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                    "width_candidate": "single_register_fc16",
                    "status": "invalid_remote_on_off",
                    "restrictions": [str(exc)],
                })
            else:
                add_plan(
                    plan,
                    width_candidate="single_register_fc16",
                    command_category="ac_power_regulation",
                    extra_restrictions=[
                        "exact_remote_on_off_scope",
                        "remote_on_off_not_electrical_isolation",
                        "remote_on_off_expected_fault_162_only_while_stopped"])
        peak_changed = any(
            proposed.get(field) != current_verified.get(field)
            for field in PEAK_SHAVING_KEYS)
        peak_gateway_capability = None
        if peak_changed:
            peak_current = {field: current_verified.get(field)
                            for field in PEAK_SHAVING_KEYS}
            peak_proposed = {field: proposed.get(field)
                             for field in PEAK_SHAVING_KEYS}
            try:
                plan = build_peak_shaving_thresholds_plan(
                    device.id, firmware, proposed=peak_proposed,
                    current=peak_current, **identity_kwargs,
                    persistent_configuration_accepted=bool(
                        peak_decision["persistent_configuration_accepted"]),
                    persistent_retention_selected=bool(
                        peak_class_b_restore))
            except PhysicalCommandError as exc:
                commands.append({
                    "command_id": str(uuid.uuid4()),
                    "command_type": PEAK_SHAVING_COMMAND_TYPE,
                    "command_category": "ac_power_regulation",
                    "category": "ac_power_regulation",
                    "device_id": device.id, "firmware": firmware,
                    "register_address": PEAK_SHAVING_ADDRESS,
                    "register_width": PEAK_SHAVING_WIDTH,
                    "prepared_only": True, "physical_transmission": False,
                    "executable": False,
                    "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                    "width_candidate": "four_word_peak_shaving_thresholds_block_fc16",
                    "status": "invalid_peak_shaving_thresholds_block",
                    "restrictions": [str(exc)],
                })
            else:
                peak_extra_restrictions = [
                    "exact_four_word_peak_shaving_thresholds_scope",
                    "peak_shaving_mode_threshold_ordering_self_use_before_mode4"]
                if not peak_writes_enabled:
                    peak_extra_restrictions.append(
                        "peak_shaving_threshold_writes_unavailable_pending_operator_decision")
                if peak_class_b_restore:
                    peak_extra_restrictions.append(
                        "peak_shaving_class_b_restore_original_mode_retain_persistent_thresholds")
                elif not peak_original_in_range:
                    peak_extra_restrictions.append(
                        "peak_shaving_threshold_restoration_not_established_for_observed_zero")
                add_plan(
                    plan,
                    width_candidate="four_word_peak_shaving_thresholds_block_fc16",
                    command_category="ac_power_regulation",
                    extra_restrictions=peak_extra_restrictions)
        if proposed.get("unbalanced_support") != current_verified.get("unbalanced_support"):
            value = proposed.get("unbalanced_support")
            command = {
                "command_id": str(uuid.uuid4()),
                "command_type": "prepare_unbalanced_support_mode",
                "device_id": device.id, "firmware": firmware,
                "protocol_version": _device_protocol_version(device),
                "transport": "remote_rtu",
                "function_code": 16,
                "register_address": 0x1038, "register_width": 1,
                "register_hex": "0x1038",
                "proposed_value": {"unbalanced_support": value},
                "raw_encoded_words": [value],
                "encoding": "U16 0 disabled / 1 enabled",
                "unit": "mode",
                "expected_readback": {
                    "raw_words": [value],
                    "decoded": {"unbalanced_support": value},
                },
                "documented_source": (
                    "SOFAR 2021 PDF Basic Configuration; V1.22 row 527; "
                    "V1.41/V1.43 section 4.1; manual V13.2 item 11"),
            }
            add_plan(command, width_candidate="single_register_fc16",
                     command_category="ac_power_regulation")
        remote_changed = any(
            proposed.get(field) != current_verified.get(field)
            for field in REMOTE_POWER_KEYS)
        if remote_changed:
            remote_current = {field: current_verified.get(field)
                              for field in REMOTE_POWER_KEYS}
            remote_proposed = {field: proposed.get(field)
                               for field in REMOTE_POWER_KEYS}
            try:
                words = encode_remote_power_block(remote_proposed)
                plan = build_remote_power_block_plan(
                    device.id, firmware, proposed=remote_proposed,
                    current=remote_current, **identity_kwargs)
            except PhysicalCommandError as exc:
                commands.append({
                    "command_id": str(uuid.uuid4()),
                    "command_type": REMOTE_POWER_BLOCK_COMMAND_TYPE,
                    "command_category": "ac_power_regulation",
                    "category": "ac_power_regulation",
                    "device_id": device.id, "firmware": firmware,
                    "register_address": REMOTE_POWER_BLOCK_ADDRESS,
                    "register_width": REMOTE_POWER_BLOCK_WIDTH,
                    "prepared_only": True, "physical_transmission": False,
                    "executable": False,
                    "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                    "width_candidate": "five_word_remote_power_block_fc16",
                    "status": "invalid_remote_power_block",
                    "restrictions": [str(exc)],
                })
            else:
                add_plan(
                    plan,
                    width_candidate="five_word_remote_power_block_fc16",
                    command_category="ac_power_regulation",
                    extra_restrictions=["exact_five_word_remote_power_scope"])
        only_unbalanced = set(changes) == {"unbalanced_support"}
        only_mode = set(changes) == {"energy_storage_mode"}
        only_schedule = (bool(changes) and
                         set(changes).issubset(set(PASSIVE_EXTENDED_FIELDS)))
        only_remote_power = bool(changes) and set(changes).issubset(
            set(REMOTE_POWER_KEYS))
        only_feed_in_limit = bool(changes) and set(changes).issubset(
            set(FEED_IN_LIMIT_KEYS))
        only_remote_on_off = bool(changes) and set(changes) == {
            REMOTE_ON_OFF_FIELD}
        only_peak_shaving = bool(changes) and set(changes).issubset(
            set(PEAK_SHAVING_KEYS))
        exact_unbalanced = bool(
            physical_authorization is not None and only_unbalanced and
            physical_authorization.has_scope(
                COMMAND_REGISTER_ADDRESS, COMMAND_REGISTER_WIDTH,
                COMMAND_ALLOWED_VALUES) and
            len(commands) == 1 and
            commands[0].get("command_type") == "prepare_unbalanced_support_mode" and
            commands[0].get("function_code") == COMMAND_FUNCTION_CODE and
            commands[0].get("register_address") == COMMAND_REGISTER_ADDRESS and
            commands[0].get("register_width") == COMMAND_REGISTER_WIDTH and
            commands[0].get("raw_encoded_words") in ([0], [1]))
        proposed_mode_value = proposed.get("energy_storage_mode")
        mode_scope_ok, mode_scope_reason = _authorization_operating_mode_scope_ok(
            physical_authorization,
            device_modes=device_mode_values,
            original_mode=current_verified.get("energy_storage_mode"),
            current_mode=current_verified.get("energy_storage_mode"),
            proposed_mode=proposed_mode_value)
        gateway_operating_mode_capability = (
            self._gateway_capability_for_command(device, "operating_mode")
            if only_mode else None)
        gateway_mode4_rule_ok = bool(
            isinstance(gateway_operating_mode_capability, Mapping) and
            gateway_operating_mode_capability.get("available") is not False and
            4 in _gateway_mode_values(gateway_operating_mode_capability))
        mode4_gateway_ok = bool(
            proposed_mode_value != 4 or gateway_mode4_rule_ok)
        exact_mode = bool(
            physical_authorization is not None and only_mode and
            proposed_mode_value in device_mode_values and
            not (proposed_mode_value == 4 and not mode_write_supported) and
            mode_scope_ok and mode4_gateway_ok and
            len(commands) == 1 and
            commands[0].get("command_type") == "prepare_operating_mode_transition" and
            commands[0].get("function_code") == COMMAND_FUNCTION_CODE and
            commands[0].get("register_address") == OPERATING_MODE_REGISTER_ADDRESS and
            commands[0].get("register_width") == OPERATING_MODE_REGISTER_WIDTH and
            commands[0].get("raw_encoded_words") in (
                ([0], [3], [4]) if mode_write_supported else ([0], [3])))
        extended_schedule_scope = (
            physical_authorization.scope_for(
                PASSIVE_EXTENDED_REGISTER_ADDRESS,
                PASSIVE_EXTENDED_REGISTER_WIDTH)
            if physical_authorization is not None else None)
        six_schedule_scope = (
            physical_authorization.scope_for(
                PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                PASSIVE_SCHEDULE_REGISTER_WIDTH)
            if physical_authorization is not None else None)
        use_extended_schedule = bool(
            extended_schedule_scope is not None and
            extended_schedule_scope.kind == "passive_schedule_extended" and
            (six_schedule_scope is None or any(
                proposed.get(field) != current_verified.get(field)
                for field in EXTENDED_SCHEDULE_KEYS)))
        schedule_scope = (extended_schedule_scope if use_extended_schedule
                          else six_schedule_scope)
        schedule_fields = (PASSIVE_EXTENDED_FIELDS if use_extended_schedule
                           else PASSIVE_SCHEDULE_FIELDS)
        schedule_width = (PASSIVE_EXTENDED_REGISTER_WIDTH
                          if use_extended_schedule else
                          PASSIVE_SCHEDULE_REGISTER_WIDTH)
        schedule_kind = ("passive_schedule_extended" if use_extended_schedule
                         else "passive_schedule")
        schedule_command_types = {
            "prepare_combined_passive_target",
            "prepare_extended_passive_scheduling_block"}
        schedule_commands = [
            item for item in commands
            if item.get("command_type") in schedule_command_types
            and item.get("register_address") == PASSIVE_SCHEDULE_REGISTER_ADDRESS
            and item.get("register_width") == schedule_width]
        proposed_schedule = {field: proposed.get(field)
                             for field in schedule_fields}
        schedule_bounds_ok = False
        schedule_bounds_reason = None
        if schedule_scope is not None:
            schedule_bounds_ok, schedule_bounds_reason = \
                schedule_scope.validate_schedule_values(proposed_schedule)
        exact_schedule = bool(
            physical_authorization is not None and only_schedule and
            schedule_scope is not None and schedule_scope.kind == schedule_kind and
            schedule_bounds_ok and len(schedule_commands) == 1 and
            schedule_commands[0].get("function_code") == COMMAND_FUNCTION_CODE)
        remote_scope = (physical_authorization.scope_for(
            REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH)
            if physical_authorization is not None else None)
        remote_commands = [
            item for item in commands
            if item.get("command_type") == REMOTE_POWER_BLOCK_COMMAND_TYPE
            and item.get("register_address") == REMOTE_POWER_BLOCK_ADDRESS
            and item.get("register_width") == REMOTE_POWER_BLOCK_WIDTH]
        proposed_remote = {field: proposed.get(field)
                           for field in REMOTE_POWER_KEYS}
        remote_bounds_ok = False
        remote_bounds_reason = None
        if remote_scope is not None and remote_scope.kind == "remote_power_block":
            remote_bounds_ok, remote_bounds_reason = \
                remote_scope.validate_remote_power_values(proposed_remote)
        exact_remote_power = bool(
            physical_authorization is not None and only_remote_power and
            remote_scope is not None and remote_scope.kind == "remote_power_block" and
            remote_bounds_ok and len(remote_commands) == 1 and
            remote_commands[0].get("function_code") == COMMAND_FUNCTION_CODE)
        feed_in_scope = (physical_authorization.scope_for(
            FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH)
            if physical_authorization is not None else None)
        feed_in_commands = [
            item for item in commands
            if item.get("command_type") == "prepare_ac_feed_in_limit_block"
            and item.get("register_address") == FEED_IN_LIMIT_ADDRESS
            and item.get("register_width") == FEED_IN_LIMIT_WIDTH]
        proposed_feed_in = {field: proposed.get(field)
                            for field in FEED_IN_LIMIT_FIELDS}
        feed_in_bounds_ok = False
        feed_in_bounds_reason = None
        if feed_in_scope is not None and feed_in_scope.kind == "feed_in_limit":
            feed_in_bounds_ok, feed_in_bounds_reason = \
                feed_in_scope.validate_feed_in_limit_values(proposed_feed_in)
        feed_in_gateway_capability = (
            self._gateway_capability_for_command(device, "feed_in_limit")
            if only_feed_in_limit else None)
        feed_in_gateway_available = bool(
            feed_in_gateway_capability is not None and
            feed_in_gateway_capability.get("available") is True)
        exact_feed_in_limit = bool(
            physical_authorization is not None and only_feed_in_limit and
            feed_in_gateway_available and
            feed_in_scope is not None and feed_in_scope.kind == "feed_in_limit" and
            feed_in_bounds_ok and len(feed_in_commands) == 1 and
            feed_in_commands[0].get("function_code") == COMMAND_FUNCTION_CODE)
        remote_on_off_scope = (physical_authorization.scope_for(
            REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH)
            if physical_authorization is not None else None)
        remote_on_off_commands = [
            item for item in commands
            if item.get("command_type") == "prepare_remote_on_off_control"
            and item.get("register_address") == REMOTE_ON_OFF_ADDRESS
            and item.get("register_width") == REMOTE_ON_OFF_WIDTH]
        proposed_remote_on_off = proposed.get(REMOTE_ON_OFF_FIELD)
        remote_on_off_value_ok = validate_remote_on_off_value(
            proposed_remote_on_off)[0]
        remote_on_off_bounds_ok = bool(
            remote_on_off_value_ok and
            remote_on_off_scope is not None and
            remote_on_off_scope.kind == "remote_on_off" and
            remote_on_off_scope.validate_words([proposed_remote_on_off]))
        remote_on_off_gateway_capability = (
            self._gateway_capability_for_command(device, "remote_on_off")
            if only_remote_on_off else None)
        remote_on_off_gateway_available = bool(
            remote_on_off_gateway_capability is not None and
            remote_on_off_gateway_capability.get("available") is True)
        exact_remote_on_off = bool(
            physical_authorization is not None and only_remote_on_off and
            remote_on_off_gateway_available and
            remote_on_off_scope is not None and
            remote_on_off_scope.kind == "remote_on_off" and
            remote_on_off_bounds_ok and len(remote_on_off_commands) == 1 and
            remote_on_off_commands[0].get("function_code") == COMMAND_FUNCTION_CODE)
        peak_scope = (physical_authorization.scope_for(
            PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH)
            if physical_authorization is not None else None)
        peak_commands = [
            item for item in commands
            if item.get("command_type") == PEAK_SHAVING_COMMAND_TYPE
            and item.get("register_address") == PEAK_SHAVING_ADDRESS
            and item.get("register_width") == PEAK_SHAVING_WIDTH]
        proposed_peak = {field: proposed.get(field)
                         for field in PEAK_SHAVING_KEYS}
        peak_bounds_ok = bool(
            peak_scope is not None and
            peak_scope.kind == "peak_shaving_thresholds")
        peak_bounds_reason = None
        if peak_scope is not None and peak_scope.kind == "peak_shaving_thresholds":
            peak_bounds_ok, peak_bounds_reason = \
                peak_scope.validate_peak_shaving_scope_values(proposed_peak)
        peak_values_ok = validate_peak_shaving_values(proposed_peak)[0]
        peak_current_snapshot = {
            field: current_verified.get(field) for field in PEAK_SHAVING_KEYS}
        peak_current_in_range = peak_shaving_values_in_manufacturer_range(
            peak_current_snapshot)
        peak_state_allowed = bool(
            peak_current_in_range or
            (peak_class_b_restore and
             peak_current_snapshot == peak_original_snapshot))
        peak_profile = resolve_firmware_profile(device)
        peak_firmware_supported = bool(
            peak_profile.command_profile_supported and
            PEAK_SHAVING_COMMAND_ID in peak_profile.implemented_commands)
        peak_gateway_capability = (
            self._gateway_capability_for_command(
                device, PEAK_SHAVING_COMMAND_ID)
            if only_peak_shaving else None)
        peak_gateway_available = bool(
            peak_gateway_capability is not None and
            peak_gateway_capability.get("available") is True)
        exact_peak_shaving = bool(
            physical_authorization is not None and only_peak_shaving and
            peak_writes_enabled and
            peak_firmware_supported and peak_gateway_available and
            peak_scope is not None and
            peak_scope.kind == "peak_shaving_thresholds" and
            peak_bounds_ok and peak_values_ok and peak_state_allowed and
            len(peak_commands) == 1 and
            peak_commands[0].get("function_code") == COMMAND_FUNCTION_CODE)
        physical_executable = bool(
            exact_unbalanced or exact_mode or exact_schedule or
            exact_remote_power or exact_feed_in_limit or exact_remote_on_off or
            exact_peak_shaving)
        non_executable_reasons = []
        if not physical_executable:
            if physical_authorization is None:
                non_executable_reasons.append(
                    "No active short-lived physical authorization file is present or valid.")
            elif only_remote_power:
                if remote_scope is None or remote_scope.kind != "remote_power_block":
                    non_executable_reasons.append(
                        "Active authorization lacks the exact 0x1105/5 remote power block scope.")
                elif not remote_bounds_ok:
                    non_executable_reasons.append(
                        "Proposed 0x1105/5 values are outside the active authorization "
                        f"bounds ({remote_bounds_reason}).")
                elif len(remote_commands) != 1:
                    non_executable_reasons.append(
                        "Proposal did not resolve to one exact five-word 0x1105/5 command.")
                else:
                    non_executable_reasons.append(
                        "Remote power block command is not in the exact reviewed scope.")
            elif only_feed_in_limit:
                if not feed_in_gateway_available:
                    non_executable_reasons.append(
                        "Gateway support unavailable: " + str(
                            (feed_in_gateway_capability or {}).get("reason") or
                            "deployed gateway does not advertise the exact "
                            "0x1023/2 feed-in limitation command rule."))
                elif feed_in_scope is None or feed_in_scope.kind != "feed_in_limit":
                    non_executable_reasons.append(
                        "Active authorization lacks the exact 0x1023/2 feed-in "
                        "limitation block scope.")
                elif not feed_in_bounds_ok:
                    non_executable_reasons.append(
                        "Proposed 0x1023/2 values are outside the active authorization "
                        f"bounds ({feed_in_bounds_reason}).")
                elif len(feed_in_commands) != 1:
                    non_executable_reasons.append(
                        "Proposal did not resolve to one exact two-word 0x1023/2 command.")
                else:
                    non_executable_reasons.append(
                        "Feed-in limitation command is not in the exact reviewed scope.")
            elif only_remote_on_off:
                if not remote_on_off_gateway_available:
                    non_executable_reasons.append(
                        "Gateway support unavailable: " + str(
                            (remote_on_off_gateway_capability or {}).get("reason") or
                            "deployed gateway does not advertise the exact "
                            "0x1104/1 remote on/off command rule."))
                elif remote_on_off_scope is None or \
                        remote_on_off_scope.kind != "remote_on_off":
                    non_executable_reasons.append(
                        "Active authorization lacks the exact 0x1104/1 remote "
                        "on/off scope.")
                elif not remote_on_off_bounds_ok:
                    non_executable_reasons.append(
                        "Proposed 0x1104 value is outside the active authorization "
                        "scope.")
                elif len(remote_on_off_commands) != 1:
                    non_executable_reasons.append(
                        "Proposal did not resolve to one exact single-word 0x1104 command.")
                else:
                    non_executable_reasons.append(
                        "Remote on/off command is not in the exact reviewed scope.")
            elif only_peak_shaving:
                if not peak_writes_enabled:
                    non_executable_reasons.append(
                        "Peak Shaving physical threshold writes are unavailable "
                        "pending a separate documented operator decision; "
                        "thresholds persist in NVM and exact restoration of "
                        "observed original 0/0 is not established.")
                elif not peak_firmware_supported:
                    non_executable_reasons.append(
                        "Firmware profile does not define the exact 0x1130/4 "
                        "Peak Shaving thresholds command.")
                elif not peak_gateway_available:
                    non_executable_reasons.append(
                        "Gateway support unavailable: " + str(
                            (peak_gateway_capability or {}).get("reason") or
                            "deployed gateway does not advertise the exact "
                            "0x1130/4 Peak Shaving thresholds command rule."))
                elif peak_scope is None or \
                        peak_scope.kind != "peak_shaving_thresholds":
                    non_executable_reasons.append(
                        "Active authorization lacks the exact 0x1130/4 Peak "
                        "Shaving thresholds block scope.")
                elif not peak_bounds_ok:
                    non_executable_reasons.append(
                        "Proposed 0x1130/4 values are outside the active "
                        f"authorization bounds ({peak_bounds_reason}).")
                elif not peak_state_allowed:
                    non_executable_reasons.append(
                        "Observed/captured original 0x1130/4 thresholds are "
                        "outside manufacturer-safe 100..65535 W; exact "
                        "restoration is not established and no accepted "
                        "classification B decision covers this device.")
                elif len(peak_commands) != 1:
                    non_executable_reasons.append(
                        "Proposal did not resolve to one exact four-word "
                        "0x1130/4 command (both thresholds are required).")
                else:
                    non_executable_reasons.append(
                        "Peak Shaving threshold command is not in the exact "
                        "reviewed executable scope.")
            elif only_schedule:
                scope_label = (f"0x1187/{schedule_width}")
                if schedule_scope is None or schedule_scope.kind != schedule_kind:
                    non_executable_reasons.append(
                        f"Active authorization lacks the exact {scope_label} passive schedule scope.")
                elif not schedule_bounds_ok:
                    non_executable_reasons.append(
                        "Proposed passive schedule values are outside the active authorization "
                        f"bounds ({schedule_bounds_reason}).")
                elif len(schedule_commands) != 1:
                    non_executable_reasons.append(
                        f"Proposal did not resolve to one exact {scope_label} command.")
                else:
                    non_executable_reasons.append(
                        "Passive schedule command is not in the exact reviewed executable scope.")
            elif only_mode:
                if proposed_mode_value == 4 and not mode_write_supported:
                    non_executable_reasons.append(
                        "Peak Shaving mode 4 is restricted to an explicitly "
                        "configured/commissioned reviewed identity (ARI "
                        "V120005/01.36 or Labor V112351/01.08) with accepted "
                        "classification-B persistent configuration.")
                elif proposed_mode_value not in device_mode_values:
                    non_executable_reasons.append(
                        "Proposed operating-mode value is outside this device's "
                        f"reviewed command scope {list(device_mode_values)}.")
                elif not mode_scope_ok:
                    non_executable_reasons.append(mode_scope_reason or
                        "Operating-mode command is outside the active authorization scope.")
                elif proposed_mode_value == 4 and not gateway_mode4_rule_ok:
                    non_executable_reasons.append(
                        "Gateway support unavailable: deployed 0x1110 rule does "
                        "not include explicit mode 4 allowed value 4.")
                else:
                    non_executable_reasons.append(
                        "Operating-mode command is outside the active authorization scope.")
            elif only_unbalanced:
                non_executable_reasons.append(
                    "Unbalanced Support command is outside the active authorization scope.")
            else:
                non_executable_reasons.append(
                    "Proposal must contain exactly one reviewed command: Passive schedule, "
                    "operating mode, or Unbalanced Support.")
            if not commands:
                non_executable_reasons.append("No changed command was generated.")
        if physical_executable:
            target_command = (
                schedule_commands[0] if exact_schedule else
                feed_in_commands[0] if exact_feed_in_limit else
                remote_on_off_commands[0] if exact_remote_on_off else
                peak_commands[0] if exact_peak_shaving else commands[0])
            target_command["executable"] = True
            target_command["physical_transmission"] = False
            target_command["physical_execution_available"] = True
            if exact_unbalanced:
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code != "unbalanced_support_effectiveness_unverified"
                ]
                target_command["command_specific_note"] = (
                    "Exact authorized physical command candidate: FC16 0x1038 {0,1}; "
                    "requires active owner-only authorization, fresh pre-write readback, "
                    "command-specific safety preflight and immediate readback verification.")
            elif exact_mode:
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in (
                        "mode_write_function_code_and_transition_semantics_unverified",
                        "mode_peak_shaving_behavior_unverified",
                        "peak_shaving_parameters_unverified",
                        "peak_shaving_threshold_restoration_not_established",
                        "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
                        "watchdog_not_verified",
                    )
                ]
                if proposed_mode_value == 4:
                    target_command["command_specific_note"] = (
                        "Exact authorized physical command candidate: FC16 0x1110 "
                        "mode 4 Peak Shaving for an explicitly configured "
                        "reviewed identity (ARI V120005/01.36 or Labor "
                        "V112351/01.08). Thresholds must already be configured "
                        "within manufacturer-safe 100..65535 W in verified Self-use "
                        "mode 0; fresh pre-write 0x1110 readback, gateway rule "
                        "including mode 4, BMS/fault/telemetry preflight and "
                        "immediate readback verification [4] are required. "
                        "Restore original operating mode only and retain persistent "
                        "thresholds under classification B.")
                else:
                    target_command["command_specific_note"] = (
                        "Exact authorized physical command candidate: FC16 0x1110 "
                        f"{sorted(device_mode_values)}; "
                        "stored Passive schedule/timeout/fallback/restoration and BMS/fault "
                        "preflight, fresh pre-write 0x1110 readback and immediate readback "
                        "verification are required; 0x1038 acceptance is not a prerequisite.")
            elif exact_remote_power:
                target_command["firmware_write_applicability"] = (
                    "reviewed contiguous five-word 0x1105/5 block selected for "
                    f"supervised {_device_firmware(device)}/{_device_protocol_version(device)} "
                    "commissioning; exact 5-word acceptance "
                    "is confirmed only by the supervised command/readback")
                target_command["write_width_verified"] = False
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in (
                        "feed_in_limitation_mode_semantics_conflict",
                        "feed_in_power_limit_type_range_conflict",
                        "unbalanced_support_effectiveness_unverified",
                        "pcc_purchase_control_capability_mask_unsupported",
                        "pcc_power_bias_read_only_calibration",
                        "peak_shaving_parameters_unverified",
                        "mode_peak_shaving_behavior_unverified",
                    )
                ]
                target_command["command_specific_note"] = (
                    "Exact authorized physical command candidate: FC16 0x1105/5 "
                    "flags/export/import/reactive-Q/PF block; Self-use/on-grid "
                    "preflight, fresh 0x1105/5 readback and immediate readback "
                    "verification required; 0x110A/0x110B excluded; restore exact "
                    "original five-word block first.")
            elif exact_feed_in_limit:
                target_command["firmware_write_applicability"] = (
                    "reviewed two-word 0x1023/2 feed-in limitation block selected "
                    f"for supervised {_device_firmware(device)}/{_device_protocol_version(device)} "
                    "commissioning; exact two-word acceptance is confirmed only by "
                    "the supervised command/readback")
                target_command["write_width_verified"] = False
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in (
                        "feed_in_limitation_mode_semantics_conflict",
                        "feed_in_power_limit_type_range_conflict",
                        "unbalanced_support_effectiveness_unverified",
                        "pcc_purchase_control_capability_mask_unsupported",
                        "pcc_power_bias_read_only_calibration",
                        "peak_shaving_parameters_unverified",
                        "mode_peak_shaving_behavior_unverified",
                    )
                ]
                target_command["command_specific_note"] = (
                    "Exact authorized physical command candidate: FC16 0x1023/2 "
                    "feed-in limitation mode/power block; fresh 0x1023/2 readback "
                    "and immediate readback verification required; grid-code "
                    "profile and mandatory protections unchanged; restore exact "
                    "original two-word block.")
            elif exact_peak_shaving:
                target_command["firmware_write_applicability"] = (
                    "reviewed atomic four-word 0x1130/4 Peak Shaving thresholds "
                    f"block selected for supervised {_device_firmware(device)}/{_device_protocol_version(device)} "
                    "commissioning; exact four-word acceptance is confirmed "
                    "only by the supervised command/readback")
                target_command["write_width_verified"] = False
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in (
                        "feed_in_limitation_mode_semantics_conflict",
                        "feed_in_power_limit_type_range_conflict",
                        "unbalanced_support_effectiveness_unverified",
                        "pcc_purchase_control_capability_mask_unsupported",
                        "pcc_power_bias_read_only_calibration",
                        "peak_shaving_parameters_unverified",
                        "mode_peak_shaving_behavior_unverified",
                        "peak_shaving_threshold_restoration_not_established",
                        "peak_shaving_threshold_writes_unavailable_pending_operator_decision",
                    )
                ]
                if peak_class_b_restore:
                    target_command["command_specific_note"] = (
                        "Exact authorized persistent configuration candidate: "
                        "FC16 0x1130/4 atomic import/export threshold block "
                        "within manufacturer-safe 100..65535 W; 0x1130 is grid "
                        "import (buy) limit and 0x1132 is grid export (sell) "
                        "limit. Must be written in verified Self-use mode 0 "
                        "before entering Peak Shaving mode 4; restore the "
                        "original operating mode only and intentionally retain "
                        "configured thresholds under accepted classification B. "
                        "Original observed values remain in audit history.")
                else:
                    target_command["command_specific_note"] = (
                        "Exact authorized physical command candidate: FC16 0x1130/4 "
                        "atomic import/export threshold block within "
                        "manufacturer-safe 100..65535 W; 0x1130 is grid import "
                        "(buy) limit and 0x1132 is grid export (sell) limit. "
                        "Must be written in verified Self-use mode 0 before "
                        "entering Peak Shaving mode 4; fresh 0x1130/4 readback "
                        "and immediate readback verification required; restore "
                        "exact original configuration when original thresholds "
                        "are within the writable range.")
            elif exact_remote_on_off:
                ari_remote_verified = bool(
                    str(getattr(device, "id", "") or "") == ARI_DEVICE_ID and
                    _device_firmware(device) == ARI_FIRMWARE and
                    _device_protocol_version(device) == ARI_PROTOCOL_VERSION)
                target_command["firmware_write_applicability"] = (
                    ("reviewed single-word 0x1104/1 remote on/off control; FC16 "
                     "single-word acceptance, immediate readback and exact "
                     "restoration verified on ARI V120005/01.36 Self-use "
                     "2026-12-19")
                    if ari_remote_verified else
                    ("reviewed single-word 0x1104/1 remote on/off control selected "
                     f"for supervised {_device_firmware(device)}/{_device_protocol_version(device)} "
                     "commissioning; FC16 acceptance and grouping are confirmed "
                     "only by the supervised command/readback"))
                target_command["write_width_verified"] = ari_remote_verified
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in (
                        "feed_in_limitation_mode_semantics_conflict",
                        "feed_in_power_limit_type_range_conflict",
                        "unbalanced_support_effectiveness_unverified",
                        "pcc_purchase_control_capability_mask_unsupported",
                        "pcc_power_bias_read_only_calibration",
                        "peak_shaving_parameters_unverified",
                        "mode_peak_shaving_behavior_unverified",
                    )
                ]
                target_command["command_specific_note"] = (
                    "Exact authorized physical command candidate: FC16 0x1104/1 "
                    "power off (0) / power on (1). Operational stop/start control "
                    "only, not electrical isolation; require fresh 0x1104 "
                    "readback, immediate readback verification, protected on-grid "
                    "state and exact original value restoration. Expected "
                    "RemoteShutdown fault 162 may appear only while intentionally "
                    "stopped and must clear after restore; any other fault "
                    "remains unexpected. V1.22 0x10A5 write note is treated as "
                    "an apparent typo.")
            elif target_command.get("register_width") == PASSIVE_EXTENDED_REGISTER_WIDTH:
                target_command["firmware_write_applicability"] = (
                    "reviewed ten-word 0x1187/10 extended block selected by explicit "
                    f"authorization for supervised {_device_firmware(device)}/{_device_protocol_version(device)} "
                    "commissioning; exact "
                    "10-word acceptance and 0x118D/0x118F sign/scope require measured "
                    "confirmation")
                target_command["write_width_verified"] = False
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in ("watchdog_not_verified",)
                ]
                target_command["command_specific_note"] = (
                    "Exact authorized physical command candidate: FC16 0x1187/10 "
                    "ten-word Gdes/Blo/Bup/allowed feed-in/allowed grid import block "
                    "within authorized bounds; 0x118D/0x118F sign/scope conflict "
                    "remains unresolved; Passive watchdog remains stored 0/0 "
                    "disabled/inert and no automatic fallback is assumed; Gdes=0 "
                    "target does not guarantee zero actual grid import.")
            else:
                target_command["firmware_write_applicability"] = (
                    f"reviewed six-word 0x1187/6 selected for "
                    f"{_device_firmware(device)}/{_device_protocol_version(device)}")
                target_command["write_width_verified"] = True
                target_command["restrictions"] = [
                    code for code in target_command.get("restrictions", [])
                    if code not in (
                        "firmware_write_width_unverified",
                        "allowed_feed_in_import_semantics_conflict",
                        "watchdog_not_verified",
                    )
                ]
                target_command["command_specific_note"] = (
                    "Exact authorized physical command candidate: FC16 0x1187/6 "
                    "six-word Gdes/Blo/Bup block within authorized bounds; ten-word "
                    "0x1187/10 extension remains read-only/not executed; Passive "
                    "watchdog remains stored 0/0 disabled/inert and no automatic "
                    "fallback is assumed; Gdes=0 target does not guarantee zero actual "
                    "grid import.")
        status = "no_changes" if not commands else (
            "authorized_review_available" if physical_executable else
            "prepared_review_only")
        active_categories = []
        for command in commands:
            category = command.get("command_category")
            if category and category not in active_categories:
                active_categories.append(category)
        applicable_codes = []
        for category in active_categories:
            for code in (readiness_by_category.get(category) or {}).get(
                    "applicable_blocker_codes", []):
                if code not in applicable_codes:
                    applicable_codes.append(code)
        applicable_blockers = [restrictions_by_code[code]
                               for code in applicable_codes
                               if code in restrictions_by_code]
        review = {
            "review_id": str(uuid.uuid4()),
            "reviewed_at": iso_now(),
            "session_id": session.get("session_id"),
            "device_id": getattr(device, "id", None),
            "status": status,
            "feed_in_limit_gateway_capability": feed_in_gateway_capability,
            "remote_on_off_gateway_capability": remote_on_off_gateway_capability,
            "peak_shaving_gateway_capability": peak_gateway_capability,
            "changes": changes,
            "changed_categories": active_categories,
            "commands": commands,
            "command_count": len(commands),
            "restoration_plan": session.get("restoration_plan"),
            "restrictions": list(restrictions),
            "blocker_codes": [item["code"] for item in restrictions],
            "applicable_blocker_codes": applicable_codes,
            "applicable_blockers": applicable_blockers,
            "command_readiness": readiness,
            "physical_execution_available": physical_executable,
            "physical_transmission": False,
            "executable": physical_executable,
            "non_executable_reasons": non_executable_reasons,
            "status_reason": ("; ".join(non_executable_reasons)
                              if non_executable_reasons else None),
            "no_automatic_retry": True,
            "note": ("Review only. There is no unrestricted write interface and no "
                     "physical command is transmitted by review. Only the exact "
                     "authorized 0x1038/1 FC16 {0,1}, 0x1110/1 FC16 {0,3} "
                     "(or explicitly configured ARI {0,3,4}), "
                     "six-word 0x1187/6 FC16 Gdes/Blo/Bup block, explicitly "
                     "authorized ten-word 0x1187/10 extended block, contiguous "
                     "five-word 0x1105/5 remote-power block, explicitly authorized "
                     "two-word 0x1023/2 feed-in limitation block or explicitly "
                     "authorized single-word 0x1104 remote on/off control or "
                     "explicitly enabled atomic 0x1130/4 Peak Shaving thresholds "
                     "block can be executable; 0x110A/0x110B and other AC-regulation writes remain "
                     "prepared-only/refused. Apply one "
                     "reviewed command at a time; restoration preserves captured "
                     "original words and ordering."),
        }
        return review

    def review(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        review_started = time.perf_counter()
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("review")
            error = None
            with self._lock:
                try:
                    device, session = self._require_session(device_id)
                except ValueError as exc:
                    error = exc
            if error is not None:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(error), "state": self.state(device_id)}
            evidence = read_persisted_control_evidence(
                self.runtime.queries.path, device.id)
            frame = _viewer_frame(self.runtime, device)
            evidence = overlay(evidence, frame)
            readiness = _build_readiness(self.runtime, device, evidence=evidence, frame=frame)
            physical_authorization, _ = self._physical_authorization_for(device)
            restrictions = _filter_restrictions_for_authorization(
                _restriction_entries(readiness), physical_authorization)
            review = self._command_review(
                device, session, restrictions,
                physical_authorization=physical_authorization)
            review["timing"] = {
                "review_s": round(time.perf_counter() - review_started, 3),
                "completed_at": iso_now(),
                "scope": ("persisted evidence read, readiness/restriction "
                          "evaluation and command review; no transport I/O"),
            }
            with self._lock:
                session["last_review"] = review
            self._record_event(session, "interactive_control_command_reviewed", {
                "review_id": review["review_id"],
                "status": review["status"],
                "changes": review["changes"],
                "commands": [
                    {"command_type": item.get("command_type"),
                     "command_category": item.get("command_category"),
                     "register_address": item.get("register_address"),
                     "register_width": item.get("register_width"),
                     "raw_encoded_words": item.get("raw_encoded_words"),
                     "width_candidate": item.get("width_candidate")}
                    for item in review["commands"]
                ],
                "changed_categories": review.get("changed_categories") or [],
                "blocker_codes": review["blocker_codes"],
                "applicable_blocker_codes": review.get("applicable_blocker_codes") or [],
                "summary": "Proposed command reviewed (preparation only, not transmitted)",
                "display_label": "Command reviewed",
                "physical_transmission": False,
            })
        return {"request_status": "success", "review": review,
                "state": self.state(device_id)}

    def _physical_authorization_for(self, device):
        """Return (authorization, error_text) bound to this exact device."""
        authorization, error_text, _error_info = \
            self._physical_authorization_for_detail(device)
        return authorization, error_text

    def _physical_authorization_for_detail(self, device):
        """Return (authorization, error_text, error_info) bound to this device.

        ``error_info["category"]`` distinguishes a transient gateway status
        probe failure (``gateway_status_unavailable``) from an actually invalid
        or mismatched authorization (``physical_authorization_rejected``).
        """
        def rejected(message, *, category="physical_authorization_rejected",
                     **extra):
            return None, message, {"category": category, **extra}

        if not bool(getattr(device, "control_enabled", True)):
            return rejected(getattr(device, "control_disabled_reason", "") or
                            "Physical control is disabled for this inverter")
        path = authorization_path_for(device.id, self.physical_authorization_path)
        try:
            authorization = load_physical_command_authorization(path)
        except PhysicalCommandError as exc:
            return rejected(str(exc))
        if authorization is None:
            return None, None, None
        expected_firmware = _device_firmware(device)
        expected_protocol = _device_protocol_version(device)
        if authorization.device_id != device.id:
            return rejected(
                "Physical authorization is bound to a different inverter "
                f"({authorization.device_id}), not {device.id}")
        if authorization.firmware != expected_firmware or \
                authorization.protocol_version != expected_protocol:
            return rejected(
                "Physical authorization identity does not match selected inverter "
                f"{device.id} {expected_firmware}/{expected_protocol}")
        capabilities = self._capabilities_for(device)
        transport = capabilities.get("transport") or {}
        if not transport.get("available"):
            return rejected(
                f"Physical write transport for {device.name} is unavailable: "
                f"{transport.get('reason') or 'no verified write path'}. " +
                ("Requirements: " + "; ".join(
                    transport.get("requirements") or [])
                 if transport.get("requirements") else ""))
        for scope in authorization.command_scopes:
            command = capability_for_scope(capabilities, scope.kind)
            blocking_reasons = set((command or {}).get("reasons") or [])
            allowed_explicit_scope = bool(
                command is not None and command.get("implemented") and
                command.get("firmware_registered") and
                command.get("transport_supported") and
                command.get("capability_mask") != "declared_unsupported")
            extended_unverified_other_device = bool(
                scope.kind == "passive_schedule_extended" and
                not command.get("commissioned") if command else False)
            firmware_supported = bool(
                command is not None and command.get("firmware_supported"))
            allowed_explicit_scope = bool(allowed_explicit_scope and
                                          firmware_supported)
            gateway_required_ok = bool(
                command is not None and
                command.get("gateway_capability_available") is not False and
                (scope.kind not in ("feed_in_limit", "remote_on_off") or
                 command.get("gateway_capability_available") is True))
            explicit_uncommissioned_allowed = bool(
                scope.kind in ("passive_schedule_extended", "feed_in_limit",
                               "unbalanced_support", "remote_on_off") and
                firmware_supported and command is not None and
                command.get("implemented") and
                command.get("firmware_registered") and
                command.get("transport_supported") and
                command.get("capability_mask") != "declared_unsupported" and
                gateway_required_ok)
            effective_blocking = set(blocking_reasons)
            if explicit_uncommissioned_allowed:
                effective_blocking.discard("device_not_physically_commissioned")
            gateway_status = (command or {}).get("gateway_capability_status")
            gateway_reason = (command or {}).get("gateway_capability_reason")
            if not gateway_required_ok and gateway_status == "probe_failed":
                detail = (
                    f"Gateway status temporarily unavailable while verifying "
                    f"physical authorization scope {scope.kind} for {device.name}: "
                    f"{gateway_reason or 'gateway_status_probe_failed'}")
                return rejected(
                    detail, category="gateway_status_unavailable",
                    status="probe_failed", scope_kind=scope.kind,
                    gateway_capability_status=gateway_status,
                    gateway_capability_reason=gateway_reason)
            if (not allowed_explicit_scope or not gateway_required_ok or
                    effective_blocking & {
                    "device_not_physically_commissioned",
                    "firmware_profile_does_not_define_command",
                    "firmware_command_support_unverified",
                    "command_not_implemented_for_physical_execution",
                    "capability_mask_declares_register_unsupported",
                    "control_disabled_for_device"} or
                    (extended_unverified_other_device and not firmware_supported)):
                reason = "; ".join((command or {}).get("reasons") or []) or \
                    "command_not_commissioned_for_device"
                if not gateway_required_ok:
                    reason = ("Gateway support unavailable: " + str(
                        (command or {}).get("gateway_capability_reason") or
                        "deployed gateway command rule missing"))
                return rejected(
                    f"Physical authorization scope {scope.kind} is not "
                    f"available/commissioned for {device.name}: {reason}",
                    scope_kind=scope.kind)
        target = _physical_gateway_target(device)
        read_token_file = getattr(target, "token_file", None)
        if read_token_file:
            try:
                if Path(authorization.command_token_file).resolve() == \
                        Path(read_token_file).resolve():
                    return rejected(
                        "Physical command token file must be separate "
                        "from the production read token file")
            except OSError:
                pass
        try:
            validate_command_token_file(authorization.command_token_file)
        except PhysicalCommandError as exc:
            return rejected(str(exc))
        configured_address = str(getattr(target, "address", "") or "").strip()
        configured_port = getattr(target, "port", None)
        if configured_address and configured_address != "SET_LOCALLY" and \
                configured_address != authorization.gateway_address:
            return rejected(
                f"Physical authorization gateway_address does not "
                f"match the configured {device.name} gateway endpoint")
        if isinstance(configured_port, int) and configured_port != authorization.gateway_port:
            return rejected(
                f"Physical authorization gateway_port does not match "
                f"the configured {device.name} gateway endpoint")
        configured_channel = str(getattr(target, "gateway_channel", "") or "")
        if configured_channel and configured_channel != authorization.gateway_channel:
            return rejected(
                f"Physical authorization gateway_channel does not match "
                f"the configured {device.name} remote_rtu channel")
        configured_slave = getattr(target, "slave_id", 1)
        if configured_slave != 1:
            return rejected(
                f"Configured {device.name} slave_id must match authorization slave_id")
        return authorization, None, None

    @progress.measured("frame")
    def _fresh_frame_for_physical(self, device):
        return _viewer_frame(self.runtime, device, partial=True)

    def _apply_session_mode_evidence(self, frame, session) -> None:
        if not isinstance(session, Mapping):
            return
        apply_mode_evidence(
            frame,
            verified=session.get("verified_operating_mode_evidence"),
            last_change_at=session.get("last_operating_mode_change_at"))

    def _record_verified_mode_evidence(
            self, session: dict[str, Any], value: int, observed_at: str, *,
            source: str, request_id: str | None = None,
            raw_words: Sequence[int] | None = None) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            return
        record = verified_mode_record(
            value, observed_at, source=source, request_id=request_id,
            raw_words=list(raw_words) if isinstance(raw_words, (list, tuple))
            else None)
        with self._lock:
            generation = int(session.get("mode_evidence_generation", 0)) + 1
            record["generation"] = generation
            session["verified_operating_mode_evidence"] = record
            session["last_operating_mode_change_at"] = observed_at
            session["mode_evidence_generation"] = generation

    def _physical_client_for(self, device, authorization):
        if self.physical_client_factory is not None:
            return self.physical_client_factory(authorization)
        target = _physical_gateway_target(device)
        configured_address = str(getattr(target, "address", "") or "").strip()
        configured_port = getattr(target, "port", None)
        if configured_address and configured_address != "SET_LOCALLY" and \
                configured_address != authorization.gateway_address:
            raise PhysicalCommandError(
                f"Configured {device.name} gateway endpoint does not match the "
                "physical authorization")
        if isinstance(configured_port, int) and configured_port != authorization.gateway_port:
            raise PhysicalCommandError(
                f"Configured {device.name} gateway port does not match the "
                "physical authorization")
        configured_channel = str(getattr(target, "gateway_channel", "") or "")
        if configured_channel and \
                configured_channel != authorization.gateway_channel:
            raise PhysicalCommandError(
                f"Configured {device.name} gateway channel does not match the "
                "physical authorization")
        read_token_file = getattr(target, "token_file", None)
        if read_token_file and Path(read_token_file).resolve() == \
                Path(authorization.command_token_file).resolve():
            raise PhysicalCommandError(
                "Physical command token file must be separate from the read token file")
        return PhysicalCommandClient(
            address=authorization.gateway_address,
            port=authorization.gateway_port,
            gateway_channel=authorization.gateway_channel,
            slave_id=getattr(target, "slave_id", PHYSICAL_SLAVE_ID),
            device_id=device.id,
            firmware=_device_firmware(device),
            protocol_version=_device_protocol_version(device),
            token_file=authorization.command_token_file,
            command_scopes=authorization.command_scopes,
            use_tls=bool(getattr(target, "use_tls", False)),
            ca_file=getattr(target, "ca_file", None),
            network_timeout_s=max(4.0, float(getattr(target, "network_timeout_s", 4.0))),
        )

    def _local_ownership_client(self, device):
        if str(getattr(device, "transport", "") or "") != "shared_snapshot":
            return None
        from ari_sofar.local_acquisition.client import SnapshotClient
        try:
            return SnapshotClient(
                getattr(device, "address", "127.0.0.1"),
                port=int(getattr(device, "port", 18082) or 18082),
                token_file=getattr(device, "token_file", None),
                use_tls=bool(getattr(device, "use_tls", False)),
                ca_file=getattr(device, "ca_file", None),
                network_timeout_s=max(1.0, float(
                    getattr(device, "network_timeout_s", 4.0))),
                expected_device_id=device.id)
        except Exception as exc:
            raise PhysicalCommandError(
                f"Local acquisition ownership client unavailable: {exc}") from exc

    def _acquire_local_ownership(self, device, session):
        client = self._local_ownership_client(device)
        if client is None:
            return None
        session_id = (session or {}).get("session_id") or device.id
        owner_id = f"viewer-manual-control:{session_id}:{uuid.uuid4().hex[:8]}"
        try:
            result = client.acquire_ownership(
                "manual_control", owner_id, ttl_s=120.0,
                reason="manual Inverter Control physical command handover",
                wait_timeout_s=3.0)
        except Exception as exc:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            raise PhysicalCommandError(
                f"Local acquisition ownership handover failed: {exc}") from exc
        return {
            "client": client, "mode": "manual_control", "owner_id": owner_id,
            "result": result,
        }

    def _release_local_ownership(self, handover) -> None:
        if not isinstance(handover, Mapping):
            return
        client = handover.get("client")
        owner_id = handover.get("owner_id")
        mode = handover.get("mode")
        try:
            if client is not None and owner_id:
                client.release_ownership(owner_id, mode)
        except Exception:
            pass
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def _acquire_gateway_command_ownership(self, client, device, session,
                                           reason: str):
        acquire = getattr(client, "acquire_ownership", None)
        if not callable(acquire):
            # Injected synthetic clients without ownership endpoints retain
            # their legacy unit-test contract.
            return None
        session_id = (session or {}).get("session_id") or getattr(
            device, "id", "manual")
        owner_id = (
            f"viewer-manual-control-gateway:{session_id}:"
            f"{uuid.uuid4().hex[:8]}")
        try:
            result = acquire(
                owner_id=owner_id, mode="manual_control", ttl_s=120.0,
                reason=reason)
        except Exception as exc:
            raise PhysicalCommandError(
                f"Gateway command ownership handover failed: {exc}") from exc
        return {
            "client": client, "mode": "manual_control",
            "owner_id": owner_id, "result": result,
        }

    def _release_gateway_command_ownership(self, ownership) -> None:
        if not isinstance(ownership, Mapping):
            return
        client = ownership.get("client")
        release = getattr(client, "release_ownership", None)
        if not callable(release):
            return
        try:
            release(reason="manual control command complete")
        except Exception:
            pass

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        """Persist a rename/replace directory entry where supported."""
        if os.name != "posix":
            return
        flags = os.O_RDONLY
        directory_flag = getattr(os, "O_DIRECTORY", 0)
        fd = None
        try:
            fd = os.open(path, flags | directory_flag)
            os.fsync(fd)
        except OSError:
            # Filesystem/directory fsync may be unsupported; the data file
            # itself was already fsynced before the atomic replace.
            pass
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _mark_recovery_capture(self, session: Mapping[str, Any],
                               field: str) -> Path:
        """Durably update one recovery-capture flag; raise on any failure.

        The capture is read, validated, rewritten to an owner-only temporary
        file, fsynced, atomically replaced and the parent directory fsynced.
        Callers must report failures explicitly rather than silently leaving a
        stale mutable flag as the only recovery evidence.
        """
        capture_path = (Path(self.runtime.queries.path).parent /
                        "control-recovery-snapshots" /
                        (str(session.get("session_id")) + ".json"))
        if not capture_path.is_file():
            raise RecoveryCapturePersistenceError(
                f"Recovery capture is missing: {capture_path.name}")
        temp = capture_path.with_name(
            capture_path.name + f".tmp-{uuid.uuid4().hex}")
        try:
            from ari_sofar.command.recovery import _digest, load_capture
            try:
                mode = capture_path.stat().st_mode
            except OSError as exc:
                raise ValueError(f"recovery capture stat failed: {exc}") from exc
            if mode & 0o077:
                raise ValueError("recovery capture permissions must be owner-only")
            try:
                load_capture(capture_path)
            except Exception as exc:
                raise ValueError(
                    f"recovery capture validation failed: {exc}") from exc
            data = json.loads(capture_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("recovery capture must be a JSON object")
            digest = data.pop("capture_sha256", None)
            if not isinstance(digest, str) or not digest:
                raise ValueError("recovery capture digest is missing")
            if not hmac.compare_digest(digest, _digest(data)):
                raise ValueError("recovery capture digest mismatch")
            data[field] = True
            data["capture_sha256"] = _digest(data)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, capture_path)
            os.chmod(capture_path, 0o600)
            self._fsync_directory(capture_path.parent)
            return capture_path
        except (OSError, ValueError, TypeError) as exc:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise RecoveryCapturePersistenceError(
                f"Recovery capture update failed for {field}: "
                f"{type(exc).__name__}: {exc}") from exc

    def _mark_recovery_capture_extended(self, session: Mapping[str, Any]) -> None:
        """Record that the captured session uses the ten-word schedule path."""
        self._mark_recovery_capture(session, "extended_schedule_used")

    def _mark_recovery_capture_feed_in(self, session: Mapping[str, Any]) -> None:
        """Record that the captured session uses the feed-in limit path."""
        self._mark_recovery_capture(session, "feed_in_limit_used")

    def _mark_recovery_capture_remote_on_off(
            self, session: Mapping[str, Any]) -> None:
        """Record that the captured session uses the 0x1104 remote on/off path."""
        self._mark_recovery_capture(session, "remote_on_off_used")

    def _mark_recovery_capture_peak_shaving(
            self, session: Mapping[str, Any]) -> None:
        """Record that the captured session uses the 0x1130/4 threshold path."""
        self._mark_recovery_capture(session, "peak_shaving_thresholds_used")

    @progress.measured("audit")
    def _physical_audit_event(self, session, event_type: str,
                              payload: Mapping[str, Any]) -> None:
        audit_session_id = session.get("audit_session_id")
        if not audit_session_id:
            return
        store = self._open_audit()
        try:
            store.record_physical_event(audit_session_id, event_type, payload)
        finally:
            store.close()

    def _acquire_acquisition_gate(self, device_id: str):
        if getattr(self.runtime, "ownership", None) is None:
            return None, False, "no_active_monitor_worker"
        control = (getattr(self.runtime, "controls", {}) or {}).get(device_id)
        if control is None:
            return None, False, "no_acquisition_control"
        if not control.requested:
            return None, False, "already_paused_by_operator"
        control.request_pause()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snapshot = control.snapshot()
            if (not snapshot.get("requested") and
                    snapshot.get("in_flight", 0) == 0 and
                    snapshot.get("actual") == "paused"):
                return control, True, "paused_and_drained"
            time.sleep(0.05)
        control.request_resume()
        raise PhysicalCommandError(
            "Acquisition did not pause/drain within the bounded wait; no write was transmitted")

    def _release_acquisition_gate(self, control, should_resume: bool) -> None:
        if control is not None and should_resume:
            control.request_resume()

    def _active_acquisition_control(self, device_id: str):
        """Return the live worker gate only when monitoring acquisition is active."""
        if getattr(self.runtime, "ownership", None) is None:
            return None
        control = (getattr(self.runtime, "controls", {}) or {}).get(device_id)
        if control is None:
            return None
        if not bool(getattr(control, "requested", True)):
            # Never silently resume an operator-paused acquisition gate.
            return None
        return control

    def _request_control_acquisition(self, control, *, reason: str,
                                     wait_s: float | None = None,
                                     diagnostics_plans: Sequence[str] | None = None,
                                     diagnostic_blocks: Mapping[str, Sequence[str]] | None = None,
                                     force_optional: Sequence[str] | None = None):
        """Actively acquire control-required telemetry via the worker.

        ``diagnostics_plans``/``diagnostic_blocks`` allow command-specific
        preflight scope while preserving the single-owner priority-refresh
        protocol and all freshness/protection checks.
        """
        wait = self.physical_refresh_wait_s if wait_s is None else max(
            0.0, min(float(wait_s), MAX_RECOVERY_WAIT_S))
        plans = tuple(CONTROL_ACQUISITION_DIAGNOSTICS
                      if diagnostics_plans is None else diagnostics_plans)
        optional = tuple(CONTROL_ACQUISITION_OPTIONAL
                         if force_optional is None else force_optional)
        blocks = {str(plan): list(names)
                  for plan, names in (diagnostic_blocks or {}).items()
                  if isinstance(plan, str) and names}
        result = {
            "requested": False,
            "reason": reason,
            "completed": False,
            "timed_out": False,
            "requested_optional": list(optional),
            "requested_diagnostics": list(plans),
            "requested_diagnostic_blocks": blocks,
            "waited_s": 0.0,
            "pending_optional": [],
            "pending_diagnostics": [],
            "pending_diagnostic_blocks": {},
            "note": "No active monitor acquisition control; refresh not requested",
        }
        if control is None or not hasattr(control, "request_priority_refresh"):
            return result
        # A previous asynchronous post-write refresh must never inflate or
        # delay the next command preflight's narrower diagnostic request.
        if reason.startswith("preflight:") and hasattr(
                control, "priority_refresh_snapshot") and hasattr(
                control, "clear_priority_refresh"):
            try:
                existing = control.priority_refresh_snapshot()
                if existing.get("pending") and existing.get("reason") == "post_write":
                    control.clear_priority_refresh(existing.get("generation"))
            except Exception:
                pass
        started = time.monotonic()
        request_kwargs = {
            "force_optional": optional,
            "diagnostics_plans": plans,
            "reason": reason,
        }
        if blocks:
            request_kwargs["diagnostic_blocks"] = blocks
        try:
            req = control.request_priority_refresh(**request_kwargs)
        except TypeError:
            # Backward compatibility with minimal acquisition-control doubles.
            request_kwargs.pop("diagnostic_blocks", None)
            req = control.request_priority_refresh(**request_kwargs)
        generation = req.get("generation")
        if hasattr(control, "wait_for_priority_refresh"):
            current = control.wait_for_priority_refresh(generation, wait)
        else:
            deadline = started + wait
            while True:
                current = control.priority_refresh_snapshot()
                if not current.get("pending") or time.monotonic() >= deadline:
                    break
                time.sleep(min(0.1, max(0.01, self.physical_recovery_poll_s / 5.0)))
        waited = time.monotonic() - started
        current = control.priority_refresh_snapshot()
        pending = bool(current.get("pending"))
        if pending:
            control.clear_priority_refresh(generation)
            current = control.priority_refresh_snapshot()
        return {
            "requested": True,
            "reason": reason,
            "generation": generation,
            "completed": not pending,
            "timed_out": pending,
            "requested_optional": list(optional),
            "requested_diagnostics": list(plans),
            "requested_diagnostic_blocks": blocks,
            "waited_s": round(waited, 3),
            "pending_optional": list(current.get("remaining_optional") or []),
            "pending_diagnostics": list(current.get("remaining_diagnostics") or []),
            "pending_diagnostic_blocks": current.get("diagnostic_blocks") or {},
            "requested_at": req.get("requested_at"),
            "completed_at": current.get("completed_at"),
            "diagnostic_observations": dict(
                current.get("observations") or {}),
            "note": ("Fresh acquisition via existing single-owner worker was "
                     "requested without relaxing thresholds or protections"),
        }

    def _refresh_control_acquisition_for_device(self, device, *, reason: str,
                                                wait_s: float | None = None):
        control = self._active_acquisition_control(device.id)
        return self._request_control_acquisition(
            control, reason=reason, wait_s=wait_s)

    def _request_post_write_telemetry_refresh(self, control):
        """Prioritize fresh control telemetry after a verified physical write.

        Request through the single-owner worker without blocking the physical
        apply response for the full diagnostics refresh budget. The worker
        continues the priority refresh asynchronously; every subsequent
        preflight/restore still requests and enforces fresh telemetry with
        unchanged thresholds and protections.
        """
        result = {
            "requested": False,
            "reason": "post_write",
            "completed": False,
            "timed_out": False,
            "requested_optional": list(CONTROL_ACQUISITION_OPTIONAL),
            "requested_diagnostics": list(CONTROL_ACQUISITION_DIAGNOSTICS),
            "waited_s": 0.0,
            "pending_optional": [],
            "pending_diagnostics": [],
            "note": "No active monitor acquisition control; refresh not requested",
        }
        if control is None or not hasattr(control, "request_priority_refresh"):
            return result
        started = time.monotonic()
        req = control.request_priority_refresh(
            force_optional=CONTROL_ACQUISITION_OPTIONAL,
            diagnostics_plans=CONTROL_ACQUISITION_DIAGNOSTICS,
            reason="post_write")
        current = (control.priority_refresh_snapshot()
                   if hasattr(control, "priority_refresh_snapshot") else {})
        pending = bool(current.get("pending"))
        return {
            "requested": True,
            "reason": "post_write",
            "generation": req.get("generation"),
            "completed": not pending,
            "timed_out": False,
            "requested_optional": list(CONTROL_ACQUISITION_OPTIONAL),
            "requested_diagnostics": list(CONTROL_ACQUISITION_DIAGNOSTICS),
            "waited_s": round(time.monotonic() - started, 3),
            "pending_optional": list(current.get("remaining_optional") or []),
            "pending_diagnostics": list(current.get("remaining_diagnostics") or []),
            "requested_at": req.get("requested_at"),
            "completed_at": current.get("completed_at"),
            "note": ("Fresh acquisition requested asynchronously via existing "
                     "single-owner worker; protections and freshness thresholds "
                     "remain unchanged"),
        }

    def _wait_for_post_write_cycle(self, device, previous_cycle_id):
        """Return immediately after verified readback; never block on telemetry.

        The post-write refresh is prioritized asynchronously through the
        single-owner worker. The apply/restore response reports the immediate
        persisted snapshot and whether a new cycle was already visible without
        waiting for acquisition to finish.
        """
        live = _live_payload(self.runtime, device)
        new_cycle = bool(live.get("cycle_id") and
                         live.get("cycle_id") != previous_cycle_id)
        return live, new_cycle

    @staticmethod
    def _electrical_snapshot(live: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "timestamp": live.get("timestamp"),
            "cycle_id": live.get("cycle_id"),
            "metrics": live.get("computed"),
            "normalized": live.get("normalized"),
            "raw": live.get("raw"),
        }

    def _physical_preflight(self, device, session, authorization, *,
                            original_value, proposed_value, changes,
                            current_value=None, current_mode=None,
                            action: str = "apply",
                            register_address: int | None = None):
        frame = self._fresh_frame_for_physical(device)
        self._apply_session_mode_evidence(frame, session)
        with progress.timed("evidence"):
            evidence = read_persisted_control_evidence(
                self.runtime.queries.path, device.id)
        evidence = overlay(evidence, frame)
        if register_address is not None:
            register = register_address
        elif authorization is not None:
            register = authorization.command_scopes[0].register_address
        else:
            register = COMMAND_REGISTER_ADDRESS
        if register == OPERATING_MODE_REGISTER_ADDRESS:
            preflight = evaluate_operating_mode_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value,
                current_verified_at=session.get("current_verified_at"),
                action=action,
                allowed_mode_values=device_operating_mode_allowed_values(device))
        elif register == PASSIVE_SCHEDULE_REGISTER_ADDRESS:
            extended = bool(
                isinstance(proposed_value, Mapping) and
                any(field in proposed_value for field in EXTENDED_SCHEDULE_KEYS))
            preflight = evaluate_passive_schedule_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization,
                current_value=(current_value if current_value is not None
                               else original_value),
                proposed_value=proposed_value, changes=changes, action=action,
                current_mode=current_mode, original_value=original_value,
                current_verified_at=session.get("current_verified_at"),
                extended=extended)
        elif register == REMOTE_POWER_BLOCK_ADDRESS:
            preflight = evaluate_remote_power_block_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value,
                current_verified_at=session.get("current_verified_at"),
                action=action)
        elif register == FEED_IN_LIMIT_ADDRESS:
            preflight = evaluate_feed_in_limit_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value,
                current_verified_at=session.get("current_verified_at"),
                action=action)
        elif register == REMOTE_ON_OFF_ADDRESS:
            preflight = evaluate_remote_on_off_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value,
                current_verified_at=session.get("current_verified_at"),
                action=action)
        elif register == PEAK_SHAVING_ADDRESS:
            preflight = evaluate_peak_shaving_thresholds_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value,
                current_verified_at=session.get("current_verified_at"),
                action=action,
                physical_threshold_writes_enabled=self._peak_shaving_writes_enabled(
                    device),
                persistent_configuration_accepted=bool(
                    self._peak_shaving_decision(device)[
                        "persistent_configuration_accepted"]),
                persistent_retention_selected=bool(
                    _session_peak_shaving_class_b(session)))
        else:
            preflight = evaluate_unbalanced_support_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=_device_firmware(device),
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                authorization=authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value, action=action)
        self._apply_mode_evidence_preflight_blockers(preflight, frame)
        return preflight, frame

    @staticmethod
    def _apply_mode_evidence_preflight_blockers(preflight, frame) -> None:
        measurement = frame.measurements.get("energy_management_mode")
        provenance = (measurement.provenance
                      if measurement is not None and isinstance(
                          measurement.provenance, Mapping) else {})
        status = provenance.get("mode_evidence_status")
        if status not in ("conflict", "superseded"):
            return
        blockers = preflight.setdefault("blockers", [])
        codes = preflight.setdefault("blocker_codes", [])
        if status == "conflict":
            detail = provenance.get("conflict") or {}
            code = "energy_management_mode_conflicting_evidence"
            message = (
                "Verified operating-mode readback conflicts with newer cached "
                "mode telemetry; fresh confirmation is required before any "
                "write.")
        else:
            detail = provenance.get("superseded") or {}
            code = "energy_management_mode_evidence_superseded"
            message = (
                "Cached operating-mode evidence predates the last verified "
                "mode write; fresh confirmation is required before the next "
                "command.")
        if code not in codes:
            blockers.append({"code": code, "detail": message, **detail})
            codes.append(code)
        preflight["ready"] = False
        preflight["physical_execution_available"] = False
        preflight["status"] = "BLOCKED"

    def _readback_with_scope(self, client, register: int, width: int):
        if hasattr(client, "write_words"):
            return client.readback(register_address=register,
                                   register_width=width)
        try:
            return client.readback(register_address=register,
                                   register_width=width)
        except TypeError:
            return client.readback()

    @staticmethod
    def _format_value(value):
        if isinstance(value, Mapping):
            if any(key in value for key in EXTENDED_SCHEDULE_KEYS):
                fields = PASSIVE_EXTENDED_FIELDS
            elif any(key in value for key in PASSIVE_SCHEDULE_FIELDS):
                fields = PASSIVE_SCHEDULE_FIELDS
            elif any(key in value for key in FEED_IN_LIMIT_KEYS):
                fields = FEED_IN_LIMIT_FIELDS
            elif any(key in value for key in PEAK_SHAVING_KEYS):
                fields = PEAK_SHAVING_KEYS
            else:
                fields = REMOTE_POWER_KEYS
            return ",".join(f"{key}={value.get(key)}"
                            for key in fields if key in value)
        return str(value)

    def _execute_physical_command(
        self, device, session, authorization, *, proposed_value,
        action: str, changes: Mapping[str, Any], review=None,
        register_address: int | None = None,
        register_width: int | None = None,
        recovery_wait_s: float = 0.0,
        review_timing_s: float | None = None,
        request_preparation_s: float = 0.0,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        timing: dict[str, Any] = {
            "contract": "physical_command_timing_v1",
            "action": action,
            "review_s": (None if review_timing_s is None
                         else round(float(review_timing_s), 3)),
            "request_preparation_s": round(
                max(0.0, float(request_preparation_s or 0.0)), 3),
            "preflight_waits": [],
            "preflight_s": 0.0,
            "pre_write_readback_s": 0.0,
            "write_s": 0.0,
            "readback_s": 0.0,
            "post_write_refresh_s": 0.0,
            "post_write_cycle_wait_s": 0.0,
        }
        with self._lock:
            mode_before = ((session.get("current_verified") or
                            session.get("original") or {})
                           .get("energy_storage_mode"))
        dispatch_tracker: dict[str, Any] = {}
        try:
            outcome = self._execute_physical_command_body(
                device, session, authorization, proposed_value=proposed_value,
                action=action, changes=changes, review=review,
                register_address=register_address,
                register_width=register_width,
                recovery_wait_s=recovery_wait_s, timing=timing,
                dispatch_tracker=dispatch_tracker)
            timing["total_s"] = round(time.perf_counter() - started, 3)
            timing.update(progress.operation_timing())
            outcome = dict(outcome)
            with self._lock:
                mode_after = ((session.get("current_verified") or
                               session.get("original") or {})
                              .get("energy_storage_mode"))
            outcome["timing"] = timing
            outcome["verified_operating_mode_before"] = mode_before
            outcome["verified_operating_mode_after"] = mode_after
            classification = _classify_physical_outcome(outcome)
            outcome["result_classification"] = classification
            outcome["verification_record"] = _physical_verification_record(
                outcome, device)
            self._physical_audit_event(
                session, "physical_command_verification_recorded", {
                    "action": action,
                    "status": outcome.get("status"),
                    "result_classification": classification,
                    "verification_record": outcome["verification_record"],
                    "timing": timing,
                    "summary": (f"Physical {action} {classification}: "
                                f"{outcome.get('status')}"),
                    "display_label": "Command verification recorded",
                    "physical_transmission": bool(
                        outcome.get("physical_transmission")),
                    "execution_classification":
                        COMMAND_EXECUTION_CLASSIFICATION,
                })
        except BaseException as exc:
            release_gate_callback = dispatch_tracker.get("release_gate")
            if callable(release_gate_callback):
                with contextlib.suppress(Exception):
                    release_gate_callback()
            self._finish_physical_dispatch(dispatch_tracker.get("token"),
                                           error=exc)
            raise
        self._finish_physical_dispatch(dispatch_tracker.get("token"))
        return outcome

    def _persist_verified_passive_schedule_readback(
            self, device, readback_words: Sequence[int]) -> dict[str, Any]:
        """Persist immediate gateway FC03 readback of 0x1187 Passive setpoints.

        Raw words are stored before decoded engineering values using the
        existing additive auxiliary-evidence tables so Viewer -> EMS transfer
        and later preflight/session capture see the freshly verified values.
        No write permission is implied; the caller path remains gated.
        """
        words = [int(word) for word in readback_words]
        if len(words) not in (6, PASSIVE_EXTENDED_REGISTER_WIDTH):
            return {"persisted": False,
                    "error": "passive_schedule_readback_requires_6_or_10_words"}
        decoded = decode_passive_setpoints(words[:6])
        observed = datetime.now(timezone.utc)
        snapshot_id = str(uuid.uuid4())
        key = "passive_setpoints"
        field_names = (
            ("passive_manual_gdes", 0, decoded["gdes_w"], words[0:2]),
            ("passive_battery_min", 2, decoded["blo_w"], words[2:4]),
            ("passive_battery_max", 4, decoded["bup_w"], words[4:6]),
        )
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                observed.isoformat(), "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            fields_payload = {}
            for field_id, offset, value, pair in field_names:
                fields_payload[field_id] = {
                    "parameter_id": field_id,
                    "address": PASSIVE_SCHEDULE_REGISTER_ADDRESS + offset,
                    "word_offset": offset, "word_count": 2,
                    "raw_words": list(pair),
                    "decoded_candidate": value, "value": value,
                    "unit": "W", "scale": 1, "data_type": "I32",
                    "word_order": "high_first",
                    "access": "R",
                    "definition_source": (
                        "Immediate gateway FC03 readback after verified "
                        "0x1187 Passive schedule command"),
                    "firmware_applicability": (
                        f"{_device_firmware(device)}/"
                        f"{_device_protocol_version(device)}"),
                    "semantic_status": "documented_unverified",
                    "sign_status": "documented_sign_convention",
                }
            block = BlockResult(
                name=key, address=PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                count=len(words),
                request_started_at=observed, response_received_at=observed,
                latency_ms=None, raw=tuple(words), outcome="success")
            block_id = store.add_auxiliary_block(snapshot_id, key, block)
            payload = {
                "block": key, "device_id": device.id,
                "address": PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                "count": len(words), "function_code": 3,
                "raw_words": words,
                "fields": fields_payload,
            }
            store.add_auxiliary_value(
                block_id, payload, "mixed", "physical_command_readback",
                "documented_unverified",
                "gateway immediate FC03 readback after FC16 verified write",
                "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": observed.isoformat(), "raw_words": words,
                    "decoded": decoded}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _persist_verified_remote_power_readback(
            self, device, readback_words: Sequence[int]) -> dict[str, Any]:
        """Persist immediate gateway FC03 readback of 0x1105/5 as evidence.

        Raw words are stored before decoded engineering values using the
        existing additive auxiliary-evidence tables. This keeps subsequent
        command preflight configuration consistency current without expanding
        any acquisition allowlist or waiting for a diagnostics refresh.
        """
        words = [int(word) for word in readback_words]
        decoded = decode_remote_power_block(words)
        observed = datetime.now(timezone.utc)
        snapshot_id = str(uuid.uuid4())
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                observed.isoformat(), "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            for index, field in enumerate(REMOTE_POWER_KEYS):
                key = REMOTE_POWER_EVIDENCE_KEYS[field]
                address = REMOTE_POWER_BLOCK_ADDRESS + index
                word = words[index]
                unit = REMOTE_POWER_DISPLAY[field]["unit"]
                scale = REMOTE_POWER_DISPLAY[field]["scale"]
                value = _remote_power_engineering(field, decoded[field])
                block = BlockResult(
                    name=key, address=address, count=1,
                    request_started_at=observed, response_received_at=observed,
                    latency_ms=None, raw=(word,), outcome="success")
                block_id = store.add_auxiliary_block(snapshot_id, key, block)
                payload = {
                    "block": key, "device_id": device.id, "address": address,
                    "count": 1, "function_code": 3, "raw_words": [word],
                    "fields": {key: {
                        "parameter_id": key, "address": address, "word_offset": 0,
                        "word_count": 1, "raw_words": [word],
                        "decoded_candidate": value, "value": value,
                        "unit": unit, "scale": scale,
                        "data_type": ("I16" if field in (
                            "reactive_power_setpoint_raw",
                            "power_factor_setpoint_raw") else "U16"),
                        "access": "R",
                        "definition_source": ("Immediate gateway FC03 readback after "
                                              "verified physical command"),
                        "firmware_applicability": (
                            f"{_device_firmware(device)}/"
                            f"{_device_protocol_version(device)}"),
                        "semantic_status": "documented_unverified",
                    }},
                }
                store.add_auxiliary_value(
                    block_id, payload, unit, "physical_command_readback",
                    "documented_unverified",
                    "gateway immediate FC03 readback after FC16 verified write",
                    "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": observed.isoformat(), "raw_words": words}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _persist_verified_feed_in_limit_readback(
            self, device, readback_words: Sequence[int]) -> dict[str, Any]:
        """Persist immediate gateway FC03 readback of 0x1023/2 as evidence.

        Raw words are stored before decoded values using the existing additive
        auxiliary-evidence tables so later preflight/session capture and the
        viewer's actual readback reflect the verified physical state.
        """
        words = [int(word) for word in readback_words]
        decoded = decode_feed_in_limit_block(words)
        observed = datetime.now(timezone.utc)
        snapshot_id = str(uuid.uuid4())
        entries = (
            ("export_limitation_mode", 0x1023, words[0],
             decoded["feed_in_limitation_mode"], "mode", 1, "U16"),
            ("export_power_limit", 0x1024, words[1],
             decoded["feed_in_power_limit_w"], "W", 100, "U16"),
        )
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                observed.isoformat(), "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            for key, address, word, value, unit, scale, data_type in entries:
                block = BlockResult(
                    name=key, address=address, count=1,
                    request_started_at=observed, response_received_at=observed,
                    latency_ms=None, raw=(word,), outcome="success")
                block_id = store.add_auxiliary_block(snapshot_id, key, block)
                payload = {
                    "block": key, "device_id": device.id, "address": address,
                    "count": 1, "function_code": 3, "raw_words": [word],
                    "fields": {key: {
                        "parameter_id": key, "address": address, "word_offset": 0,
                        "word_count": 1, "raw_words": [word],
                        "decoded_candidate": value, "value": value,
                        "unit": unit, "scale": scale, "data_type": data_type,
                        "access": "R",
                        "definition_source": ("Immediate gateway FC03 readback after "
                                              "verified physical command"),
                        "firmware_applicability": (
                            f"{_device_firmware(device)}/"
                            f"{_device_protocol_version(device)}"),
                        "semantic_status": "documented_unverified",
                    }},
                }
                store.add_auxiliary_value(
                    block_id, payload, unit, "physical_command_readback",
                    "documented_unverified",
                    "gateway immediate FC03 readback after FC16 verified write",
                    "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": observed.isoformat(), "raw_words": words,
                    "decoded": decoded}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _persist_verified_peak_shaving_readback(
            self, device, readback_words: Sequence[int]) -> dict[str, Any]:
        """Persist immediate gateway FC03 readback of 0x1130/4 as evidence.

        Raw words are stored before decoded values using the existing additive
        auxiliary-evidence tables so later preflight/session capture reflects
        the verified physical state. No production write permission is implied
        by this helper; the caller path remains gated.
        """
        words = [int(word) for word in readback_words]
        if len(words) != PEAK_SHAVING_WIDTH:
            return {"persisted": False,
                    "error": "peak_shaving_readback_requires_four_words"}
        decoded = decode_peak_shaving_block(words)
        observed = datetime.now(timezone.utc)
        snapshot_id = str(uuid.uuid4())
        key = "peak_shaving_thresholds"
        field_names = (
            ("peak_shaving_max_import_power_w", 0,
             decoded[PEAK_SHAVING_KEYS[0]], words[0:2]),
            ("peak_shaving_max_export_power_w", 2,
             decoded[PEAK_SHAVING_KEYS[1]], words[2:4]),
        )
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                observed.isoformat(), "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            fields_payload = {}
            for field_id, offset, value, pair in field_names:
                fields_payload[field_id] = {
                    "parameter_id": field_id,
                    "address": PEAK_SHAVING_ADDRESS + offset,
                    "word_offset": offset, "word_count": 2,
                    "raw_words": list(pair),
                    "decoded_candidate": value, "value": value,
                    "unit": "W", "scale": 1, "data_type": "U32",
                    "word_order": "high_first",
                    "access": "R",
                    "definition_source": (
                        "Immediate gateway FC03 readback after verified "
                        "0x1130/4 physical command"),
                    "firmware_applicability": (
                        f"{_device_firmware(device)}/"
                        f"{_device_protocol_version(device)}"),
                    "semantic_status": "documented_unverified",
                    "sign_status": "direction_sign_unconfirmed",
                }
            block = BlockResult(
                name=key, address=PEAK_SHAVING_ADDRESS,
                count=PEAK_SHAVING_WIDTH,
                request_started_at=observed, response_received_at=observed,
                latency_ms=None, raw=tuple(words), outcome="success")
            block_id = store.add_auxiliary_block(snapshot_id, key, block)
            payload = {
                "block": key, "device_id": device.id,
                "address": PEAK_SHAVING_ADDRESS,
                "count": PEAK_SHAVING_WIDTH, "function_code": 3,
                "raw_words": words,
                "fields": fields_payload,
            }
            store.add_auxiliary_value(
                block_id, payload, "mixed", "physical_command_readback",
                "documented_unverified",
                "gateway immediate FC03 readback after FC16 verified write",
                "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": observed.isoformat(), "raw_words": words,
                    "decoded": decoded}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _persist_verified_operating_mode_readback(
            self, device, readback_words: Sequence[int], *,
            observed_at: str | None = None) -> dict[str, Any]:
        """Persist immediate FC03 mode readback as authoritative telemetry."""
        words = [int(word) for word in readback_words]
        if len(words) != OPERATING_MODE_REGISTER_WIDTH:
            return {"persisted": False,
                    "error": "operating_mode_readback_requires_one_word"}
        value = words[0]
        if value not in device_operating_mode_allowed_values(device):
            return {"persisted": False,
                    "error": f"operating_mode_readback_invalid:{value}"}
        observed = parse_timestamp(observed_at) if observed_at else None
        if observed is None:
            observed = datetime.now(timezone.utc)
        timestamp = observed.isoformat()
        snapshot_id = str(uuid.uuid4())
        key = "energy_storage_mode"
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                timestamp, "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            block = BlockResult(
                name=key, address=OPERATING_MODE_REGISTER_ADDRESS, count=1,
                request_started_at=observed, response_received_at=observed,
                latency_ms=None, raw=(value,), outcome="success")
            block_id = store.add_auxiliary_block(snapshot_id, key, block)
            store.add_auxiliary_value(
                block_id, value, "mode", "physical_command_readback",
                "documented_unverified",
                "gateway immediate FC03 readback after FC16 verified mode command",
                "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, timestamp, status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": timestamp, "raw_words": words,
                    "decoded": value}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _persist_verified_remote_on_off_readback(
            self, device, readback_words: Sequence[int]) -> dict[str, Any]:
        """Persist immediate gateway FC03 readback of 0x1104 as evidence."""
        words = [int(word) for word in readback_words]
        if len(words) != REMOTE_ON_OFF_WIDTH:
            return {"persisted": False,
                    "error": "remote_on_off_readback_requires_one_word"}
        ok, reason = validate_remote_on_off_value(words[0])
        if not ok:
            return {"persisted": False,
                    "error": f"remote_on_off_readback_invalid:{reason}"}
        value = int(words[0])
        decoded = {REMOTE_ON_OFF_FIELD: value}
        observed = datetime.now(timezone.utc)
        snapshot_id = str(uuid.uuid4())
        key = "remote_on_off_control"
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                observed.isoformat(), "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            block = BlockResult(
                name=key, address=REMOTE_ON_OFF_ADDRESS, count=1,
                request_started_at=observed, response_received_at=observed,
                latency_ms=None, raw=(value,), outcome="success")
            block_id = store.add_auxiliary_block(snapshot_id, key, block)
            payload = {
                "block": key, "device_id": device.id,
                "address": REMOTE_ON_OFF_ADDRESS,
                "count": 1, "function_code": 3, "raw_words": [value],
                "fields": {key: {
                    "parameter_id": key, "address": REMOTE_ON_OFF_ADDRESS,
                    "word_offset": 0, "word_count": 1, "raw_words": [value],
                    "decoded_candidate": value, "value": value,
                    "unit": "mode", "scale": 1, "data_type": "U16",
                    "access": "R",
                    "definition_source": ("Immediate gateway FC03 readback after "
                                          "verified physical command"),
                    "firmware_applicability": (
                        f"{_device_firmware(device)}/"
                        f"{_device_protocol_version(device)}"),
                    "semantic_status": "documented_unverified",
                }},
            }
            store.add_auxiliary_value(
                block_id, payload, "mode", "physical_command_readback",
                "documented_unverified",
                "gateway immediate FC03 readback after FC16 verified write",
                "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": observed.isoformat(), "raw_words": words,
                    "decoded": decoded}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _persist_verified_unbalanced_support_readback(
            self, device, readback_words: Sequence[int]) -> dict[str, Any]:
        """Persist immediate gateway FC03 readback of 0x1038 as evidence."""
        words = [int(word) for word in readback_words]
        if len(words) != COMMAND_REGISTER_WIDTH:
            return {"persisted": False,
                    "error": "unbalanced_support_readback_requires_one_word"}
        if isinstance(words[0], bool) or words[0] not in COMMAND_ALLOWED_VALUES:
            return {"persisted": False,
                    "error": f"unbalanced_support_readback_invalid:{words[0]}"}
        value = int(words[0])
        observed = datetime.now(timezone.utc)
        snapshot_id = str(uuid.uuid4())
        key = "unbalanced_support"
        try:
            from ari_sofar.measurements import BlockResult
            from ari_sofar.storage import Store
        except Exception as exc:  # pragma: no cover - import safety
            return {"persisted": False, "error": f"{type(exc).__name__}: {exc}"}
        store = Store(self.runtime.queries.path)
        try:
            store.begin_auxiliary(
                snapshot_id, device.id, "physical_command_verified_readback",
                observed.isoformat(), "sofar_g3_aux_122_research",
                "physical-command-readback-v1",
                "ari-sofar-physical-command-readback/1.0.0",
                compatibility_status="documented_unverified", status="in_progress")
            block = BlockResult(
                name=key, address=COMMAND_REGISTER_ADDRESS,
                count=COMMAND_REGISTER_WIDTH,
                request_started_at=observed, response_received_at=observed,
                latency_ms=None, raw=(value,), outcome="success")
            block_id = store.add_auxiliary_block(snapshot_id, key, block)
            payload = {
                "block": key, "device_id": device.id,
                "address": COMMAND_REGISTER_ADDRESS,
                "count": COMMAND_REGISTER_WIDTH, "function_code": 3,
                "raw_words": [value], "value": value,
                "fields": {key: {
                    "parameter_id": key, "address": COMMAND_REGISTER_ADDRESS,
                    "word_offset": 0, "word_count": 1, "raw_words": [value],
                    "decoded_candidate": value, "value": value,
                    "unit": "mode", "scale": 1, "data_type": "U16",
                    "access": "R",
                    "definition_source": ("Immediate gateway FC03 readback after "
                                          "verified physical command"),
                    "firmware_applicability": (
                        f"{_device_firmware(device)}/"
                        f"{_device_protocol_version(device)}"),
                    "semantic_status": "documented_unverified",
                }},
            }
            store.add_auxiliary_value(
                block_id, payload, "mode", "physical_command_readback",
                "documented_unverified",
                "gateway immediate FC03 readback after FC16 verified write",
                "ari-sofar-physical-command-readback/1.0.0")
            store.finish_auxiliary(snapshot_id, observed.isoformat(), status="completed")
            return {"persisted": True, "snapshot_id": snapshot_id,
                    "observed_at": observed.isoformat(), "raw_words": words,
                    "decoded": {key: value}}
        except Exception as exc:
            try:
                store.finish_auxiliary(snapshot_id, iso_now(), status="failed")
            except Exception:
                pass
            return {"persisted": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        finally:
            store.close()

    def _execute_physical_command_body(
        self, device, session, authorization, *, proposed_value,
        action: str, changes: Mapping[str, Any], review=None,
        register_address: int | None = None,
        register_width: int | None = None,
        recovery_wait_s: float = 0.0,
        timing: dict[str, Any] | None = None,
        dispatch_tracker: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        requested_at = iso_now()
        initial_session_id = session.get("session_id")
        initial_audit_session_id = session.get("audit_session_id")
        if register_address is not None:
            register = register_address
        elif authorization is not None:
            register = authorization.command_scopes[0].register_address
        else:
            register = COMMAND_REGISTER_ADDRESS
        is_schedule = register == PASSIVE_SCHEDULE_REGISTER_ADDRESS
        is_remote_power = register == REMOTE_POWER_BLOCK_ADDRESS
        is_feed_in_limit = register == FEED_IN_LIMIT_ADDRESS
        is_remote_on_off = register == REMOTE_ON_OFF_ADDRESS
        is_peak_shaving = register == PEAK_SHAVING_ADDRESS
        is_operating_mode = register == OPERATING_MODE_REGISTER_ADDRESS
        device_mode_values = device_operating_mode_allowed_values(device)
        if is_schedule and register_width is None and authorization is not None:
            schedule_scope_for_width = authorization.scope_for(
                register, PASSIVE_EXTENDED_REGISTER_WIDTH)
            if schedule_scope_for_width is not None and \
                    schedule_scope_for_width.kind == "passive_schedule_extended" and \
                    authorization.scope_for(register, PASSIVE_SCHEDULE_REGISTER_WIDTH) is None:
                register_width = PASSIVE_EXTENDED_REGISTER_WIDTH
        if is_schedule and register_width == PASSIVE_EXTENDED_REGISTER_WIDTH:
            policy = PASSIVE_EXTENDED_POLICY
            extended_schedule = True
            schedule_fields = PASSIVE_EXTENDED_FIELDS
        elif is_schedule and register_width is None:
            policy = SUPPORTED_COMMAND_POLICIES[register]
            extended_schedule = False
            schedule_fields = PASSIVE_SCHEDULE_FIELDS
        else:
            policy = (PASSIVE_EXTENDED_POLICY if is_schedule else
                      SUPPORTED_COMMAND_POLICIES[register])
            extended_schedule = False
            schedule_fields = PASSIVE_SCHEDULE_FIELDS
        parameter = policy["parameter"]
        allowed_values = policy.get("allowed_values") or ()
        if is_operating_mode:
            allowed_values = device_mode_values
        register_hex = policy["hex"]
        width = (register_width if register_width is not None
                 else policy["width"])
        if is_schedule and width == PASSIVE_EXTENDED_REGISTER_WIDTH:
            extended_schedule = True
            schedule_fields = PASSIVE_EXTENDED_FIELDS
            policy = PASSIVE_EXTENDED_POLICY
            parameter = policy["parameter"]
        is_block = (is_schedule or is_remote_power or is_feed_in_limit or
                    is_peak_shaving)
        command_type = {
            COMMAND_REGISTER_ADDRESS: "prepare_unbalanced_support_mode",
            OPERATING_MODE_REGISTER_ADDRESS: "prepare_operating_mode_transition",
            PASSIVE_SCHEDULE_REGISTER_ADDRESS: (
                "prepare_extended_passive_scheduling_block"
                if extended_schedule else "prepare_combined_passive_target"),
            REMOTE_POWER_BLOCK_ADDRESS: REMOTE_POWER_BLOCK_COMMAND_TYPE,
            FEED_IN_LIMIT_ADDRESS: "prepare_ac_feed_in_limit_block",
            REMOTE_ON_OFF_ADDRESS: "prepare_remote_on_off_control",
            PEAK_SHAVING_ADDRESS: PEAK_SHAVING_COMMAND_TYPE,
        }[register]
        apply_category = {
            COMMAND_REGISTER_ADDRESS: "ac_power_regulation",
            OPERATING_MODE_REGISTER_ADDRESS: "operating_mode_selection",
            PASSIVE_SCHEDULE_REGISTER_ADDRESS: "passive_scheduling",
            REMOTE_POWER_BLOCK_ADDRESS: "ac_power_regulation",
            FEED_IN_LIMIT_ADDRESS: "ac_power_regulation",
            REMOTE_ON_OFF_ADDRESS: "ac_power_regulation",
            PEAK_SHAVING_ADDRESS: "ac_power_regulation",
        }[register]
        outcome_category = apply_category if action == "apply" else "configuration_restoration"
        if timing is not None:
            timing.update({
                "command_type": command_type,
                "register_hex": register_hex,
                "register_width": width,
                "command_category": apply_category,
            })
        with self._lock:
            current_verified = dict(
                session.get("current_verified") or session["original"])
            original_snapshot = dict(session["original"])
        block_fields = (schedule_fields if is_schedule else
                        REMOTE_POWER_KEYS if is_remote_power else
                        FEED_IN_LIMIT_FIELDS if is_feed_in_limit else
                        PEAK_SHAVING_KEYS if is_peak_shaving else ())
        if is_block:
            current_value = {field: current_verified.get(field)
                             for field in block_fields}
            proposed_value = {field: (proposed_value or {}).get(field)
                              if isinstance(proposed_value, Mapping) else None
                              for field in block_fields}
            original_value = {field: original_snapshot.get(field)
                              for field in block_fields}
        else:
            original_value = original_snapshot.get(parameter)
            current_value = current_verified.get(parameter)
        try:
            plan = build_physical_command_plan(
                device.id, _device_firmware(device),
                value=proposed_value, original_value=(
                    current_value if is_block else original_value),
                register_address=register, register_width=width,
                protocol_version=_device_protocol_version(device) or None,
                gateway_channel=str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None,
                slave_id=getattr(_physical_gateway_target(device), "slave_id", None),
                allowed_mode_values=device_mode_values)
        except PhysicalCommandError as exc:
            fallback_words = []
            if is_schedule and isinstance(proposed_value, Mapping):
                try:
                    if extended_schedule:
                        fallback_words = encode_passive_scheduling(
                            proposed_value.get("gdes_w"),
                            proposed_value.get("blo_w"),
                            proposed_value.get("bup_w"),
                            proposed_value.get("allowed_feed_in_w"),
                            proposed_value.get("allowed_grid_import_w"))
                    else:
                        fallback_words = encode_passive_setpoints(
                            proposed_value.get("gdes_w"),
                            proposed_value.get("blo_w"),
                            proposed_value.get("bup_w"))
                except Exception:
                    fallback_words = []
            elif is_remote_power and isinstance(proposed_value, Mapping):
                try:
                    fallback_words = encode_remote_power_block(proposed_value)
                except Exception:
                    fallback_words = []
            elif is_feed_in_limit and isinstance(proposed_value, Mapping):
                try:
                    fallback_words = encode_feed_in_limit_block(proposed_value)
                except Exception:
                    fallback_words = []
            elif is_peak_shaving and isinstance(proposed_value, Mapping):
                try:
                    fallback_words = encode_peak_shaving_block(proposed_value)
                except Exception:
                    fallback_words = []
            plan = {
                "command_id": str(uuid.uuid4()),
                "command_type": command_type,
                "device_id": device.id,
                "firmware": getattr(device, "firmware", ""),
                "register_address": register,
                "register_width": width,
                "function_code": COMMAND_FUNCTION_CODE,
                "raw_encoded_words": ([proposed_value] if not is_block
                                      else fallback_words),
                "proposed_value": (
                    {field: proposed_value.get(field) for field in block_fields}
                    if is_block else {parameter: proposed_value}),
                "original_value": (
                    {field: current_value.get(field) for field in block_fields}
                    if is_block else {parameter: original_value}),
                "prepared_only": True,
                "executable": False,
                "physical_transmission": False,
                "validation_error": str(exc),
                "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
            }
        if review is not None:
            matching = [item for item in review.get("commands") or []
                        if item.get("command_type") == command_type
                        and item.get("register_address") == register
                        and item.get("register_width") == width]
            if len(matching) == 1:
                plan["command_id"] = matching[0].get("command_id", plan["command_id"])
        progress.stage("Reading persisted telemetry")
        live_before = _live_payload(self.runtime, device)
        electrical_before = self._electrical_snapshot(live_before)

        def refused(status: str, category: str, message: str,
                    *, blockers, preflight=None, extra=None) -> dict[str, Any]:
            result = {
                "request_status": "failure",
                "error_category": category,
                "requested_at": requested_at,
                "status": status,
                "executed": False,
                "applied": False,
                "physical_transmission": False,
                "physical_write_authorized": False,
                "command_category": outcome_category,
                "command": plan,
                "preflight": preflight,
                "blockers": list(blockers),
                "electrical_before": electrical_before,
                "message": message,
                "no_automatic_retry": True,
            }
            if extra:
                result.update(extra)
            refusal_extra = dict(extra or {})
            self._physical_audit_event(session, "physical_command_refused", {
                "action": action, "status": status,
                "error_category": category,
                "error_message": message,
                "blocker_codes": [item.get("code") for item in blockers
                                  if isinstance(item, Mapping)],
                "blockers": [dict(item) for item in blockers
                             if isinstance(item, Mapping)],
                "readback_error_category": refusal_extra.get(
                    "readback_error_category"),
                "pre_write_readback": refusal_extra.get("pre_write_readback"),
                "command": plan,
                "authorization_id": (authorization.authorization_id
                                     if authorization else None),
                "summary": f"Physical {action} refused ({status}); no write transmitted",
                "display_label": "Physical command refused",
                "physical_transmission": False,
                "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
            })
            return result

        if action != "restore":
            guard = manual_guard(self.runtime, device)
            if guard.get("blocked"):
                return refused(
                    "REFUSED_LOCAL_ACQUISITION_HANDOVER",
                    "manual_handover_required", guard["reason"],
                    blockers=[{"code": "manual_handover_required",
                               "detail": guard["reason"]}])

        def authorization_mismatch(
                candidate, *, current_verified_snapshot, original_snapshot):
            if candidate.purpose != "restore_only":
                session_policy = _session_experimental_policy(session)
                auth_policy = normalize_experimental_policy(
                    candidate.experimental_policy,
                    default=DEFAULT_EXPERIMENTAL_POLICY)
                if session_policy != auth_policy:
                    return (
                        "REFUSED_AUTHORIZATION_INVALID",
                        "physical_authorization_rejected",
                        "Session experimental policy does not match the active physical authorization",
                        [{
                            "code": "experimental_policy_mismatch",
                            "detail": (
                                f"session policy {session_policy!r} != authorization "
                                f"policy {auth_policy!r}; finish and start a new "
                                "session with matching authorization")}])
            if candidate.purpose == "restore_only":
                if (action != "restore" or
                        candidate.recovery_session_id != session.get("session_id") or
                        candidate.recovery_snapshot_sha256 !=
                        session.get("snapshot_integrity_sha256") or
                        candidate.recovery_original != _session_restoration_exact(
                            session)):
                    return (
                        "REFUSED_AUTHORIZATION_INVALID",
                        "physical_authorization_rejected",
                        "Restoration-only authorization cannot execute experimental changes",
                        [{"code": "restoration_only_scope_mismatch",
                          "detail": "Immutable session/original mismatch"}])
                if register == OPERATING_MODE_REGISTER_ADDRESS:
                    expected = candidate.recovery_original[
                        "energy_storage_mode"]
                elif is_remote_power:
                    expected = {
                        field: candidate.recovery_original.get(field)
                        for field in REMOTE_POWER_KEYS}
                elif is_feed_in_limit:
                    expected = {
                        field: candidate.recovery_original.get(field)
                        for field in FEED_IN_LIMIT_FIELDS}
                elif is_peak_shaving:
                    expected = {
                        field: candidate.recovery_original.get(field)
                        for field in PEAK_SHAVING_KEYS}
                elif is_remote_on_off:
                    expected = candidate.recovery_original.get(
                        REMOTE_ON_OFF_FIELD)
                elif register == COMMAND_REGISTER_ADDRESS and not is_block:
                    expected = candidate.recovery_original.get(
                        "unbalanced_support")
                else:
                    expected = {field: candidate.recovery_original[field]
                                for field in block_fields}
                temporary_passive_restore = bool(
                    register == OPERATING_MODE_REGISTER_ADDRESS and
                    action == "restore" and expected != 3 and
                    proposed_value == 3 and
                    current_verified_snapshot.get("energy_storage_mode") != 3 and
                    any(current_verified_snapshot.get(field) !=
                        candidate.recovery_original.get(field)
                        for field in PASSIVE_EXTENDED_FIELDS))
                if proposed_value != expected and not temporary_passive_restore:
                    return (
                        "REFUSED_AUTHORIZATION_INVALID",
                        "physical_authorization_rejected",
                        "Restoration-only authorization permits captured original values only",
                        [{"code": "restoration_only_value_mismatch",
                          "detail": "Proposed value differs from captured original"}])
            scope = (candidate.scope_for(register, width)
                     if is_block else None)
            if is_schedule:
                expected_kind = ("passive_schedule_extended"
                                 if extended_schedule else "passive_schedule")
                scope_ok = bool(scope is not None and
                                scope.kind == expected_kind)
            elif is_remote_power:
                scope_ok = bool(
                    scope is not None and
                    scope.kind == "remote_power_block" and
                    scope.validate_remote_power_values(proposed_value)[0])
            elif is_feed_in_limit:
                scope_ok = bool(
                    scope is not None and
                    scope.kind == "feed_in_limit" and
                    scope.validate_feed_in_limit_values(proposed_value)[0])
            elif is_peak_shaving:
                scope_ok = bool(
                    scope is not None and
                    scope.kind == "peak_shaving_thresholds" and
                    scope.validate_peak_shaving_scope_values(proposed_value)[0] and
                    peak_shaving_values_in_manufacturer_range(proposed_value))
            elif is_remote_on_off:
                remote_on_off_scope = candidate.scope_for(
                    REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH)
                scope_ok = bool(
                    candidate.has_scope(
                        REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH,
                        REMOTE_ON_OFF_ALLOWED_VALUES) and
                    validate_remote_on_off_value(proposed_value)[0] and
                    remote_on_off_scope is not None and
                    remote_on_off_scope.kind == "remote_on_off")
            elif is_operating_mode:
                scope_ok, _mode_scope_reason = (
                    _authorization_operating_mode_scope_ok(
                        candidate, device_modes=device_mode_values,
                        original_mode=original_snapshot.get(
                            "energy_storage_mode"),
                        current_mode=current_verified_snapshot.get(
                            "energy_storage_mode"),
                        proposed_mode=proposed_value))
            else:
                scope_ok = candidate.has_scope(
                    register, width, allowed_values)
            if not scope_ok:
                return (
                    "REFUSED_AUTHORIZATION_INVALID",
                    "physical_authorization_rejected",
                    f"Active authorization scope does not match command {register_hex}/{width}",
                    [{"code": "physical_authorization_scope_mismatch",
                      "detail": "Authorization register/value scope mismatch"}])
            return None

        if self.is_shutting_down():
            return refused(
                "REFUSED_SERVICE_SHUTTING_DOWN",
                "service_shutting_down",
                "Service shutdown is in progress; no physical command was transmitted.",
                blockers=[{"code": "service_shutting_down",
                           "detail": ("New physical commands are refused while "
                                      "the service is shutting down")}])
        if authorization is None:
            return refused(
                "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                "physical_execution_restricted",
                "No valid short-lived explicit physical write authorization is present; "
                "no write was transmitted.",
                blockers=[{"code": "physical_authorization_missing",
                           "detail": "Explicit owner write confirmation is required"}])

        # Reload immediately so an expired/replaced/revoked file fails closed.
        try:
            reloaded = load_physical_command_authorization(
                authorization_path_for(device.id,
                                       self.physical_authorization_path),
                expected_device_id=device.id,
                expected_firmware=_device_firmware(device),
                expected_protocol_version=_device_protocol_version(device),
                expected_gateway_channel=(
                    str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None))
        except PhysicalCommandError as exc:
            return refused(
                "REFUSED_AUTHORIZATION_INVALID",
                "physical_authorization_rejected", str(exc),
                blockers=[{"code": "physical_authorization_invalid", "detail": str(exc)}])
        if (reloaded is None or
                reloaded.authorization_id != authorization.authorization_id or
                reloaded != authorization):
            return refused(
                "REFUSED_AUTHORIZATION_INVALID",
                "physical_authorization_rejected",
                "Physical authorization file changed or disappeared before transmission",
                blockers=[{"code": "physical_authorization_changed",
                           "detail": "Authorization must remain unchanged for the session"}])
        authorization = reloaded
        mismatch = authorization_mismatch(
            authorization, current_verified_snapshot=current_verified,
            original_snapshot=original_snapshot)
        if mismatch is not None:
            status, category, message, blockers = mismatch
            return refused(status, category, message, blockers=blockers)
        gateway_command_id = (
            "passive_schedule_extended"
            if is_schedule and extended_schedule else
            "passive_schedule" if is_schedule else
            PEAK_SHAVING_COMMAND_ID if is_peak_shaving else
            "feed_in_limit" if is_feed_in_limit else
            "remote_on_off" if is_remote_on_off else
            "remote_power_block" if is_remote_power else
            {OPERATING_MODE_REGISTER_ADDRESS: "operating_mode",
             COMMAND_REGISTER_ADDRESS: "unbalanced_support"}.get(register))
        if gateway_command_id is not None:
            progress.stage("Checking gateway capability")
            gateway_capability = self._gateway_capability_for_command(
                device, gateway_command_id)
            gateway_unavailable = bool(
                gateway_capability.get("available") is False or
                (gateway_command_id in ("feed_in_limit", "remote_on_off",
                                        PEAK_SHAVING_COMMAND_ID) and
                 gateway_capability.get("available") is not True))
            if gateway_unavailable:
                detail = ("Gateway support unavailable: " + str(
                    gateway_capability.get("reason") or
                    "deployed gateway command rule missing"))
                return refused(
                    "REFUSED_GATEWAY_CAPABILITY_UNAVAILABLE",
                    "gateway_capability_unavailable",
                    "Gateway support unavailable; no write was transmitted.",
                    blockers=[{"code": "gateway_capability_unavailable",
                               "detail": detail}],
                    extra={"gateway_capability": gateway_capability})
            if (gateway_command_id == "operating_mode" and
                    proposed_value == 4 and
                    4 not in _gateway_mode_values(gateway_capability)):
                return refused(
                    "REFUSED_GATEWAY_CAPABILITY_UNAVAILABLE",
                    "gateway_capability_unavailable",
                    "Deployed gateway 0x1110 rule does not include explicit "
                    "mode 4 allowed value 4; no write was transmitted.",
                    blockers=[{
                        "code": "gateway_mode_4_rule_missing",
                        "detail": ("Gateway operating_mode rule allowed_values "
                                   "must include 4 for device mode-4 activation")}],
                    extra={"gateway_capability": gateway_capability})

        with self._lock:
            execution_key = ("restoration_execution"
                             if authorization.purpose == "restore_only"
                             else "physical_execution")
            physical_state = session.setdefault(execution_key, {
                "authorization_id": authorization.authorization_id,
                "started_at": requested_at,
                "command_count": 0,
            })
            bound_authorization_id = physical_state.get("authorization_id")
            count = int(physical_state.get("command_count", 0))
            started = parse_timestamp(physical_state.get("started_at"))
        if bound_authorization_id != authorization.authorization_id:
            return refused(
                "REFUSED_AUTHORIZATION_INVALID",
                "physical_authorization_rejected",
                "Active session is bound to a different physical authorization",
                blockers=[{"code": "physical_authorization_session_mismatch",
                           "detail": "Request a new viewer session for a new authorization"}])
        now_dt = datetime.now(timezone.utc)
        elapsed = ((now_dt - started).total_seconds()
                   if started is not None else float("inf"))
        limit_commands = min(authorization.max_commands, MAX_SESSION_COMMANDS)
        limit_duration = min(authorization.max_session_duration_s,
                             MAX_SESSION_DURATION_S)
        if action == "apply":
            projected = dict(current_verified)
            if is_block:
                projected.update(proposed_value)
            elif register == OPERATING_MODE_REGISTER_ADDRESS:
                projected["energy_storage_mode"] = proposed_value
            original_snapshot = session["original"]
            reserve = len(_restoration_step_kinds(
                original_snapshot, projected,
                peak_class_b_restore=_session_peak_shaving_class_b(session),
                restoration_destination=_session_restoration_destination(
                    session)))
            if count + 1 + reserve > limit_commands:
                return refused(
                    "REFUSED_RESTORATION_BUDGET_RESERVED",
                    "physical_authorization_rejected",
                    "Command would consume a physical write needed for restoration",
                    blockers=[{"code": "restoration_command_budget_reserved",
                               "detail": f"{reserve} restoration write(s) reserved"}])
        if count >= limit_commands:
            return refused(
                "REFUSED_COMMAND_BUDGET_EXHAUSTED",
                "physical_authorization_rejected",
                f"Physical command budget exhausted ({count}/{limit_commands})",
                blockers=[{"code": "physical_command_budget_exhausted",
                           "detail": f"{count} of {limit_commands} commands used"}])
        restore_grace_s = (
            RESTORATION_VALIDITY_ALLOWANCE_S
            if action == "restore" and authorization.purpose != "restore_only"
            else 0.0)
        if elapsed > limit_duration + restore_grace_s:
            return refused(
                "REFUSED_SESSION_DURATION_EXCEEDED",
                "physical_authorization_rejected",
                "Physical session duration limit exceeded",
                blockers=[{"code": "physical_session_duration_exceeded",
                           "detail": f"elapsed {elapsed:.1f}s > {limit_duration + restore_grace_s}s"}])
        if action == "apply":
            expires_at = parse_timestamp(authorization.expires_at)
            remaining_authorization = (
                (expires_at - now_dt).total_seconds()
                if expires_at is not None else 0.0)
            remaining_session = limit_duration - elapsed
            if min(remaining_authorization, remaining_session) <= \
                    RESTORATION_TIME_RESERVE_S:
                return refused(
                    "REFUSED_RESTORATION_TIME_RESERVED",
                    "physical_authorization_rejected",
                    "Insufficient authorization/session time remains to reserve restoration",
                    blockers=[{
                        "code": "restoration_time_reserved",
                        "detail": (f"Require > {RESTORATION_TIME_RESERVE_S:g} s "
                                   "remaining for restoration; request a fresh "
                                   "authorization or Restore and finish")}])

        recovery_wait_requested = max(0.0, min(float(recovery_wait_s or 0.0),
                                               MAX_RECOVERY_WAIT_S))
        wait_started = time.monotonic()
        preflight_started = time.perf_counter()
        attempts = 0
        initial_blocker_codes = None
        capability_unsupported_blockers = False
        preflight = None
        frame = None
        acquisition_control = self._active_acquisition_control(device.id)
        last_control_acquisition = None
        preflight_spec = COMMAND_PREFLIGHT_ACQUISITION.get(
            register, {"diagnostics_plans": CONTROL_ACQUISITION_DIAGNOSTICS,
                       "diagnostic_blocks": {}})
        preflight_plans = tuple(preflight_spec.get("diagnostics_plans") or ())
        if action == "restore" and register == PASSIVE_SCHEDULE_REGISTER_ADDRESS:
            preflight_plans = tuple(
                name for name in preflight_plans
                if name not in ("battery_limits", "battery_configured_limits"))
        if is_remote_power:
            preflight_plans = tuple(preflight_plans)
        if is_schedule and extended_schedule:
            preflight_plans = tuple(dict.fromkeys(
                (*preflight_plans, "passive_scheduling")))
        preflight_blocks = dict(preflight_spec.get("diagnostic_blocks") or {})
        initial_evidence_source = None
        refresh_plans = preflight_plans
        refresh_blocks = preflight_blocks
        while True:
            if self.is_shutting_down():
                break
            # First evaluate the already persisted telemetry through the
            # unchanged fail-closed freshness/protection policy. Only when
            # command-required evidence is missing or stale request fresh
            # acquisition through the existing single-owner worker.
            remaining_budget = recovery_wait_requested - (
                time.monotonic() - wait_started)
            if shared(device) and attempts >= 2:
                break
            if attempts > 0 and recovery_wait_requested > 0 and \
                    remaining_budget <= 0:
                break
            refresh_wait = (min(self.physical_refresh_wait_s,
                                max(0.0, remaining_budget))
                            if recovery_wait_requested > 0 else
                            self.physical_refresh_wait_s)
            refresh_elapsed = 0.0
            if attempts == 0:
                last_control_acquisition = {
                    "requested": False,
                    "reason": "preflight_existing_fresh_evidence",
                    "completed": True,
                    "timed_out": False,
                    "requested_diagnostics": list(preflight_plans),
                    "requested_diagnostic_blocks": dict(preflight_blocks),
                    "requested_optional": list(CONTROL_ACQUISITION_OPTIONAL),
                    "waited_s": 0.0,
                }
                evidence_source = ("owner_snapshot" if shared(device) else "existing_fresh_persisted_evidence")
            elif shared(device):
                # Fetch one newer publication through the sole owner. Never
                # wake a direct serial worker or retry a physical command.
                progress.stage("Waiting for fresh owner measurements")
                refresh_started = time.perf_counter()
                time.sleep(min(refresh_wait, float(getattr(device, "poll_interval", 1.0))))
                refresh_elapsed = time.perf_counter() - refresh_started
                last_control_acquisition = dict(requested=True, completed=True,
                    waited_s=refresh_elapsed, reason="bounded_owner_refetch")
                evidence_source = "owner_snapshot_refetch"
            else:
                progress.stage("Refreshing required measurements")
                refresh_started = time.perf_counter()
                last_control_acquisition = self._request_control_acquisition(
                    acquisition_control, reason=f"preflight:{action}",
                    wait_s=refresh_wait, diagnostics_plans=refresh_plans,
                    diagnostic_blocks=refresh_blocks)
                refresh_elapsed = time.perf_counter() - refresh_started
                evidence_source = "fresh_priority_acquisition"
            progress.stage("Checking telemetry freshness")
            evaluation_started = time.perf_counter()
            attempt_wall_start = iso_now()
            component_before = progress.timing_values()
            preflight, frame = self._physical_preflight(
                device, session, authorization, original_value=original_value,
                proposed_value=proposed_value, changes=changes,
                current_value=current_value,
                current_mode=current_verified.get("energy_storage_mode"),
                action=action, register_address=register)
            evaluation_elapsed = time.perf_counter() - evaluation_started
            component_after = progress.timing_values()
            component_s = {
                name: round(max(0.0, component_after.get(name, 0.0) -
                                component_before.get(name, 0.0)), 4)
                for name in ("frame", "evidence")
            }
            validation_s = round(max(
                0.0, evaluation_elapsed - component_s["frame"] -
                component_s["evidence"]), 4)
            freshness_blockers = []
            for item in preflight.get("blockers") or []:
                if not isinstance(item, Mapping) or item.get(
                        "code") != "required_measurement_not_control_fresh":
                    continue
                name = item.get("measurement")
                measurement = (frame.measurements.get(name)
                               if frame is not None and name else None)
                evaluation = (DEFAULT_FRESHNESS_POLICY.classify(
                    measurement, name, reference_time=frame.reference_time)
                    if measurement is not None and frame is not None else None)
                observed = measurement.observed_at if measurement else None
                observed_ts = parse_timestamp(observed) if observed else None
                attempt_ts = parse_timestamp(attempt_wall_start)
                freshness_blockers.append({
                    "measurement": name,
                    "quality": measurement.quality if measurement else "missing",
                    "classification": (evaluation.classification
                                       if evaluation is not None else None),
                    "observed_at": observed,
                    "cycle_id": measurement.cycle_id if measurement else None,
                    "measurement_id": (measurement.measurement_id
                                       if measurement else None),
                    "block_id": measurement.block_id if measurement else None,
                    "source": measurement.source if measurement else None,
                    "age_at_frame_reference_s": (
                        round(measurement.age_s, 3)
                        if measurement is not None and
                        measurement.age_s is not None else None),
                    "age_at_attempt_start_s": (
                        round((attempt_ts - observed_ts).total_seconds(), 3)
                        if attempt_ts is not None and observed_ts is not None
                        else None),
                    "control_max_age_s": (
                        DEFAULT_FRESHNESS_POLICY.rule_for(name).control_max_age_s
                        if name else None),
                })
            attempts += 1
            if initial_evidence_source is None:
                initial_evidence_source = evidence_source
            if any(
                    item.get("classification") == "unsupported" or
                    item.get("quality") == "unsupported"
                    for item in (
                        *freshness_blockers,
                        *(blocker for blocker in (preflight.get("blockers") or [])
                          if isinstance(blocker, Mapping)))):
                capability_unsupported_blockers = True
            blocker_codes = [item.get("code") for item in preflight.get("blockers") or []]
            if timing is not None:
                timing["preflight_waits"].append({
                    "attempt": attempts,
                    "check": f"preflight_acquisition:{action}",
                    "evidence_source": evidence_source,
                    "acquisition_requested": bool(
                        last_control_acquisition.get("requested")),
                    "acquisition_reason": (
                        f"preflight:{action}"
                        if last_control_acquisition.get("requested") else None),
                    "requested_diagnostics": list(
                        last_control_acquisition.get("requested_diagnostics") or []),
                    "requested_diagnostic_blocks": dict(
                        last_control_acquisition.get(
                            "requested_diagnostic_blocks") or {}),
                    "requested_optional": list(
                        last_control_acquisition.get("requested_optional") or []),
                    "waited_s": round(refresh_elapsed, 3),
                    "acquisition_reported_waited_s": (
                        last_control_acquisition.get("waited_s")),
                    "completed": bool(last_control_acquisition.get("completed")),
                    "timed_out": bool(last_control_acquisition.get("timed_out")),
                    "preflight_evaluation_s": round(evaluation_elapsed, 3),
                    "preflight_frame_s": component_s["frame"],
                    "preflight_evidence_s": component_s["evidence"],
                    "preflight_validation_s": validation_s,
                    "attempt_reference_time": attempt_wall_start,
                    "frame_reference_time": (
                        frame.reference_time if frame is not None else None),
                    "freshness_blockers": freshness_blockers,
                    "diagnostic_observations": (
                        last_control_acquisition.get(
                            "diagnostic_observations") or {}),
                    "ready": bool(preflight.get("ready")),
                    "blocker_codes": blocker_codes,
                    "next_refresh_diagnostics": list(refresh_plans),
                    "next_refresh_diagnostic_blocks": dict(refresh_blocks),
                })
            if preflight.get("ready"):
                break
            if initial_blocker_codes is None:
                initial_blocker_codes = blocker_codes
            if not _retryable_evidence(preflight["blockers"]):
                break
            # An explicit capability-mask unsupported result cannot become
            # control-usable by refreshing acquisition; fail fast with the
            # specific reason instead of waiting/retrying over a slow link.
            if capability_unsupported_blockers:
                break
            # If every remaining blocker is electrical/optional telemetry
            # freshness, a new essential cycle refreshes it without repeating
            # reviewed diagnostics that just completed. Any other blocker
            # (including diagnostic-derived or blocked diagnostic evidence)
            # retains the full requested plan.
            only_electrical_freshness = bool(
                freshness_blockers and
                all(code == "required_measurement_not_control_fresh"
                    for code in blocker_codes) and
                all(item.get("measurement") in
                    ELECTRICAL_ONLY_FRESHNESS_MEASUREMENTS
                    for item in freshness_blockers))
            refresh_plans = () if only_electrical_freshness else preflight_plans
            refresh_blocks = {} if only_electrical_freshness else preflight_blocks
            if timing is not None:
                timing["preflight_waits"][-1]["next_refresh_diagnostics"] = list(
                    refresh_plans)
                timing["preflight_waits"][-1][
                    "next_refresh_diagnostic_blocks"] = dict(refresh_blocks)
                timing["preflight_waits"][-1][
                    "diagnostic_fetch_skipped_as_fresh"] = (
                        only_electrical_freshness)
            if attempts >= 2:
                if recovery_wait_requested <= 0:
                    break
                remaining = (recovery_wait_requested -
                             (time.monotonic() - wait_started))
                if remaining <= 0:
                    break
                if acquisition_control is None or not last_control_acquisition.get(
                        "requested"):
                    time.sleep(min(max(0.01, self.physical_recovery_poll_s), remaining))
                else:
                    time.sleep(min(0.05, remaining))
        if timing is not None:
            timing["preflight_s"] = round(
                time.perf_counter() - preflight_started, 3)
            timing["preflight_initial_evidence_source"] = initial_evidence_source
        recovery_wait_info = {
            "requested_s": recovery_wait_requested,
            "waited_s": round(max(0.0, time.monotonic() - wait_started), 3),
            "attempts": attempts,
            "initial_evidence_source": initial_evidence_source,
            "initial_blocker_codes": initial_blocker_codes or [],
            "only_freshness_blockers_retried": bool(
                initial_blocker_codes and all(
                    code in RETRYABLE_FRESHNESS_BLOCKER_CODES
                    for code in initial_blocker_codes) and
                not capability_unsupported_blockers),
            "capability_unsupported_not_retried": bool(
                capability_unsupported_blockers),
            "protections_bypassed": False,
            "last_control_acquisition": last_control_acquisition,
        }
        if self.is_shutting_down():
            return refused(
                "REFUSED_SERVICE_SHUTTING_DOWN",
                "service_shutting_down",
                "Service shutdown is in progress; no physical command was transmitted.",
                blockers=[{"code": "service_shutting_down",
                           "detail": ("New physical commands are refused while "
                                      "the service is shutting down")}],
                preflight=preflight,
                extra={"recovery_wait": recovery_wait_info})
        if not preflight["ready"]:
            return refused(
                "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                "physical_execution_restricted",
                "Command-specific physical preflight blocked the write; no write was transmitted.",
                blockers=preflight["blockers"], preflight=preflight,
                extra={"recovery_wait": recovery_wait_info})

        if action != "restore":
            guard = manual_guard(self.runtime, device)
            if guard.get("blocked"):
                return refused(
                    "REFUSED_LOCAL_ACQUISITION_HANDOVER",
                    "manual_handover_required", guard["reason"],
                    blockers=[{"code": "manual_handover_required",
                               "detail": guard["reason"]}],
                    preflight=preflight)
        client_setup_started = time.perf_counter()
        try:
            client = self._physical_client_for(device, authorization)
        except (PhysicalCommandError, OSError, ValueError) as exc:
            if timing is not None:
                timing["client_setup_s"] = round(
                    time.perf_counter() - client_setup_started, 3)
            return refused(
                "REFUSED_GATEWAY_CLIENT_UNAVAILABLE",
                "physical_command_client_unavailable", str(exc),
                blockers=[{"code": "physical_command_client_unavailable",
                           "detail": str(exc)}], preflight=preflight,
                extra={"recovery_wait": recovery_wait_info})
        if timing is not None:
            timing["client_setup_s"] = round(
                time.perf_counter() - client_setup_started, 3)

        # Pause/drain monitoring before the fresh pre-write readback and keep
        # the single serial owner quiet until write+readback finishes. This
        # avoids gateway_busy races and preserves exact channel ownership.
        progress.stage("Waiting for communication channel")
        gate_pause_started = time.perf_counter()
        channel_lock = self._physical_channel_lock_for(device)
        channel_lock.acquire()
        try:
            control, should_resume, gate_note = \
                self._acquire_acquisition_gate(device.id)
        except BaseException:
            channel_lock.release()
            raise
        if timing is not None:
            timing["gate_pause_s"] = round(
                time.perf_counter() - gate_pause_started, 3)
        gate_released = False
        channel_lock_released = False
        local_handover = None
        command_ownership = None

        def release_gate():
            nonlocal gate_released, channel_lock_released, local_handover
            nonlocal command_ownership
            if command_ownership is not None:
                self._release_gateway_command_ownership(command_ownership)
                command_ownership = None
            if local_handover is not None:
                try:
                    self._release_local_ownership(local_handover)
                except Exception:
                    pass
                local_handover = None
            if not gate_released:
                try:
                    self._release_acquisition_gate(control, should_resume)
                finally:
                    gate_released = True
            if not channel_lock_released:
                try:
                    channel_lock.release()
                finally:
                    channel_lock_released = True

        if isinstance(dispatch_tracker, dict):
            dispatch_tracker["release_gate"] = release_gate
        try:
            if self.is_shutting_down():
                release_gate()
                return refused(
                    "REFUSED_SERVICE_SHUTTING_DOWN",
                    "service_shutting_down",
                    "Service shutdown is in progress; no physical command was transmitted.",
                    blockers=[{"code": "service_shutting_down",
                               "detail": ("New physical commands are refused "
                                          "while the service is shutting down")}],
                    preflight=preflight,
                    extra={"recovery_wait": recovery_wait_info})
            if shared(device):
                # The monitor pause/drain can consume most of the short
                # control freshness window while the local-acquisition owner
                # keeps publishing fresh snapshots. Rebuild the command
                # preflight from that owner snapshot after the gate is held so
                # the final freshness check covers only ownership handover and
                # pre-write readback. Optional control telemetry (for example
                # dc_bus_voltage_v, polled every few seconds) can still be
                # between owner cycles on the first post-pause publication;
                # retry a bounded number of times for freshness-only blockers.
                progress.stage(
                    "Revalidating telemetry after acquisition pause")
                dispatch_preflight_started = time.perf_counter()
                dispatch_preflight_attempts = 0
                dispatch_preflight_sleep_s = 0.0
                margin_blockers = []
                fresh_preflight = {}
                fresh_frame = None
                poll_interval = 1.0
                try:
                    poll_interval = float(getattr(device, "poll_interval", 1.0))
                except (TypeError, ValueError):
                    pass
                retry_sleep_s = min(1.0, max(0.1, poll_interval))
                while True:
                    dispatch_preflight_attempts += 1
                    fresh_preflight, fresh_frame = self._physical_preflight(
                        device, session, authorization,
                        original_value=original_value,
                        proposed_value=proposed_value, changes=changes,
                        current_value=current_value,
                        current_mode=current_verified.get("energy_storage_mode"),
                        action=action, register_address=register)
                    margin_blockers = []
                    if fresh_preflight.get("ready"):
                        required = _dispatch_required_measurements(
                            fresh_frame, is_schedule=is_schedule, action=action,
                            proposed_value=proposed_value)
                        future_reference = (
                            datetime.now(timezone.utc) +
                            timedelta(seconds=DISPATCH_FRESHNESS_RESERVE_S))
                        fresh_future = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
                            fresh_frame,
                            reference_time=future_reference.isoformat())
                        expiring = sorted(
                            name for name in required
                            if name not in fresh_future or
                            not fresh_future[name].usable_for_control)
                        if expiring:
                            fresh_preflight = dict(fresh_preflight)
                            fresh_preflight["ready"] = False
                            fresh_preflight["status"] = (
                                "RETRYING_DISPATCH_FRESHNESS")
                            margin_blockers = [{
                                "code": "required_measurement_not_control_fresh",
                                "measurement": name,
                                "detail": (
                                    "Fresh owner telemetry remains "
                                    "control-usable now but expires within the "
                                    "post-pause ownership handover/dispatch "
                                    "reserve "
                                    f"({DISPATCH_FRESHNESS_RESERVE_S:g}s)"),
                                "classification": "stale",
                            } for name in expiring]
                            fresh_preflight["blockers"] = list(
                                fresh_preflight.get("blockers") or ()) + (
                                margin_blockers)
                            fresh_preflight["blocker_codes"] = list(dict.fromkeys([
                                *(fresh_preflight.get("blocker_codes") or ()),
                                *(item["code"] for item in margin_blockers)]))
                    if fresh_preflight.get("ready"):
                        break
                    retryable_post_pause = bool(
                        fresh_preflight.get("blockers") and
                        all(
                            isinstance(item, Mapping) and
                            item.get("code") == (
                                "required_measurement_not_control_fresh") and
                            item.get("classification") != "unsupported" and
                            item.get("quality") != "unsupported"
                            for item in fresh_preflight.get("blockers") or ()))
                    if (not retryable_post_pause or
                            dispatch_preflight_attempts >=
                            DISPATCH_PREFLIGHT_MAX_ATTEMPTS):
                        break
                    time.sleep(retry_sleep_s)
                    dispatch_preflight_sleep_s += retry_sleep_s
                dispatch_preflight_elapsed = round(
                    time.perf_counter() - dispatch_preflight_started, 3)
                if timing is not None:
                    timing["dispatch_preflight_s"] = dispatch_preflight_elapsed
                    timing["dispatch_preflight_attempts"] = (
                        dispatch_preflight_attempts)
                    timing["dispatch_preflight_sleep_s"] = round(
                        dispatch_preflight_sleep_s, 3)
                    timing["dispatch_preflight_reserve_s"] = (
                        DISPATCH_FRESHNESS_RESERVE_S)
                    timing["dispatch_preflight_margin_blockers"] = list(
                        margin_blockers)
                if not fresh_preflight.get("ready"):
                    release_gate()
                    return refused(
                        "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                        "physical_execution_restricted",
                        "Post-pause freshness revalidation blocked the write; "
                        "no write was transmitted.",
                        blockers=fresh_preflight.get("blockers") or [],
                        preflight=fresh_preflight,
                        extra={"recovery_wait": recovery_wait_info,
                               "revalidated_after_pause": True})
                preflight = fresh_preflight
                frame = fresh_frame
            # Manual/autonomous handover: local acquisition must yield the
            # shared channel before the direct gateway readback/write.
            handover_started = time.perf_counter()
            try:
                local_handover = self._acquire_local_ownership(device, session)
            except PhysicalCommandError as exc:
                if timing is not None:
                    timing["local_ownership_handover_s"] = round(
                        time.perf_counter() - handover_started, 3)
                release_gate()
                return refused(
                    "REFUSED_LOCAL_ACQUISITION_HANDOVER",
                    "local_acquisition_ownership_handover_failed", str(exc),
                    blockers=[{"code": "local_acquisition_ownership_handover_failed",
                               "detail": str(exc)}],
                    preflight=preflight,
                    extra={"recovery_wait": recovery_wait_info})
            if timing is not None:
                timing["local_ownership_handover_s"] = round(
                    time.perf_counter() - handover_started, 3)
                timing["local_ownership_handover"] = (
                    None if local_handover is None else
                    {"mode": local_handover.get("mode"),
                     "owner_id": local_handover.get("owner_id"),
                     "local_acquisition_yielded": True})
            # Independent gateway command ownership is acquired before any
            # pre-write command readback and released after command readback.
            ownership_started = time.perf_counter()
            try:
                command_ownership = self._acquire_gateway_command_ownership(
                    client, device, session,
                    "manual Inverter Control physical command")
            except PhysicalCommandError as exc:
                if timing is not None:
                    timing["gateway_command_ownership_handover_s"] = round(
                        time.perf_counter() - ownership_started, 3)
                release_gate()
                return refused(
                    "REFUSED_GATEWAY_COMMAND_OWNERSHIP",
                    "gateway_command_ownership_handover_failed", str(exc),
                    blockers=[{"code": "gateway_command_ownership_handover_failed",
                               "detail": str(exc)}],
                    preflight=preflight,
                    extra={"recovery_wait": recovery_wait_info})
            if timing is not None:
                timing["gateway_command_ownership_handover_s"] = round(
                    time.perf_counter() - ownership_started, 3)
                timing["gateway_command_ownership"] = (
                    None if command_ownership is None else
                    {"mode": command_ownership.get("mode"),
                     "owner_id": command_ownership.get("owner_id")})
            # Fresh live readback immediately before transmission. No write yet.
            progress.stage("Reading current register values")
            pre_readback_started = time.perf_counter()
            try:
                pre_readback = self._readback_with_scope(client, register, width)
                if shared(device):
                    owner_session = frame.metadata.get("owner_session")
                    if not owner_session or pre_readback.get("gateway_session_id") != owner_session:
                        raise PhysicalCommandError("Gateway session changed since preflight")
                    if is_schedule:
                        mode_scope = (
                            authorization.scope_for(
                                OPERATING_MODE_REGISTER_ADDRESS,
                                OPERATING_MODE_REGISTER_WIDTH)
                            if authorization is not None else None)
                        if mode_scope is not None:
                            mode_check = self._readback_with_scope(
                                client, OPERATING_MODE_REGISTER_ADDRESS, 1)
                            if (mode_check.get("gateway_session_id") != owner_session or
                                    mode_check.get("raw_words") != [3]):
                                raise PhysicalCommandError("Current Passive mode not verified")
                        else:
                            mode_measurement = frame.measurements.get(
                                "energy_management_mode")
                            if (mode_measurement is None or
                                    not mode_measurement.usable or
                                    mode_measurement.value != 3):
                                raise PhysicalCommandError(
                                    "Current Passive mode not verified")
            except (PhysicalCommandTransportError, PhysicalCommandError) as exc:
                if timing is not None:
                    timing["pre_write_readback_s"] = round(
                        time.perf_counter() - pre_readback_started, 3)
                release_gate()
                return refused(
                    "REFUSED_PREWRITE_READBACK_FAILED",
                    "prewrite_readback_failed",
                    f"Fresh pre-write {register_hex} readback failed: {exc}",
                    blockers=[{"code": "prewrite_readback_failed",
                               "detail": str(exc)}], preflight=preflight,
                    extra={"readback_error_category": getattr(exc, "category", None),
                           "recovery_wait": recovery_wait_info})
            pre_write_observed_at = iso_now()
            if timing is not None:
                timing["pre_write_readback_s"] = round(
                    time.perf_counter() - pre_readback_started, 3)
                timing["pre_write_readback_raw_words"] = (
                    list(pre_readback.get("raw_words") or [])
                    if isinstance(pre_readback, Mapping) else [])
        except BaseException:
            release_gate()
            raise
        current_words = pre_readback.get("raw_words")
        valid_words = (isinstance(current_words, list) and len(current_words) == width
                       and all(isinstance(w, int) and not isinstance(w, bool)
                               and 0 <= w <= 0xFFFF for w in current_words))
        current_scalar = None
        current_block = None
        if valid_words and is_schedule:
            try:
                current_block = (decode_passive_scheduling(current_words)
                                 if extended_schedule else
                                 decode_passive_setpoints(current_words))
            except ValueError:
                valid_words = False
        elif valid_words and is_remote_power:
            try:
                current_block = decode_remote_power_block(current_words)
                current_block_ok, _reason = validate_remote_power_values(
                    current_block)
                if not current_block_ok:
                    valid_words = False
            except (PhysicalCommandError, ValueError):
                valid_words = False
        elif valid_words and is_feed_in_limit:
            try:
                current_block = decode_feed_in_limit_block(current_words)
                current_block_ok, _reason = validate_feed_in_limit_values(
                    current_block)
                if not current_block_ok:
                    valid_words = False
            except (PhysicalCommandError, ValueError):
                valid_words = False
        elif valid_words and is_peak_shaving:
            try:
                current_block = decode_peak_shaving_block(current_words)
                current_block_ok, _reason = validate_peak_shaving_values(
                    current_block)
                if not current_block_ok:
                    original_peak = {
                        field: (session.get("original") or {}).get(field)
                        for field in PEAK_SHAVING_KEYS}
                    current_verified_peak = (
                        {field: current_value.get(field)
                         for field in PEAK_SHAVING_KEYS}
                        if isinstance(current_value, Mapping) else None)
                    accepted_original_seed = bool(
                        action == "apply" and
                        _session_peak_shaving_class_b(session) and
                        current_block == original_peak and
                        current_block == current_verified_peak)
                    if not accepted_original_seed:
                        valid_words = False
            except (PhysicalCommandError, ValueError):
                valid_words = False
        elif valid_words:
            current_scalar = current_words[0]
        if not valid_words or (
                not is_block and current_scalar not in allowed_values):
            release_gate()
            return refused(
                "REFUSED_PREWRITE_READBACK_FAILED",
                "prewrite_readback_invalid",
                f"Fresh pre-write {register_hex} readback is invalid or outside exact scope",
                blockers=[{"code": "prewrite_readback_invalid",
                           "detail": "Pre-write readback not in exact allowlist/encoding"}],
                preflight=preflight, extra={"recovery_wait": recovery_wait_info})
        prewrite_info = (
            {"raw_words": list(current_words), "decoded": current_block,
             "value": current_block}
            if is_block else
            {"raw_words": list(current_words), "value": current_scalar})
        if not is_block:
            if action == "apply" and current_scalar != current_value:
                release_gate()
                return refused(
                    "REFUSED_PREWRITE_READBACK_MISMATCH",
                    "prewrite_readback_mismatch",
                    f"Pre-write {register_hex} readback {current_scalar} != last "
                    f"verified applied value {current_value}",
                    blockers=[{"code": "prewrite_readback_mismatch",
                               "detail": "Device value changed since last verified applied state"}],
                    preflight=preflight,
                    extra={"pre_write_readback": prewrite_info,
                           "recovery_wait": recovery_wait_info})
            if action == "restore" and current_scalar == proposed_value:
                persisted_readback = None
                if register == OPERATING_MODE_REGISTER_ADDRESS:
                    persisted_readback = self._persist_verified_operating_mode_readback(
                        device, current_words, observed_at=pre_write_observed_at)
                    self._record_verified_mode_evidence(
                        session, current_scalar, pre_write_observed_at,
                        source="fresh_gateway_fc03_prewrite_readback",
                        raw_words=current_words)
                release_gate()
                return {
                    "request_status": "success",
                    "error_category": None,
                    "status": "ALREADY_ORIGINAL_NO_WRITE",
                    "requested_at": requested_at,
                    "executed": False,
                    "applied": False,
                    "physical_transmission": False,
                    "physical_write_authorized": True,
                    "command_category": outcome_category,
                    "command": plan,
                    "preflight": preflight,
                    "pre_write_readback": prewrite_info,
                    "persisted_readback": persisted_readback,
                    "electrical_before": electrical_before,
                    "electrical_after": electrical_before,
                    "recovery_wait": recovery_wait_info,
                    "message": (f"Fresh readback already equals original restoration "
                                f"target {proposed_value}; no restoration write was "
                                "needed or transmitted."),
                    "no_automatic_retry": True,
                }
            if action == "restore" and current_scalar != current_value:
                release_gate()
                return refused(
                    "REFUSED_PREWRITE_READBACK_MISMATCH",
                    "prewrite_readback_mismatch",
                    f"Pre-write {register_hex} readback {current_scalar} != last "
                    f"verified applied value {current_value}",
                    blockers=[{"code": "prewrite_readback_mismatch",
                               "detail": "Device value changed since last verified applied state"}],
                    preflight=preflight,
                    extra={"pre_write_readback": prewrite_info,
                           "recovery_wait": recovery_wait_info})
        else:
            block_label = ("remote power" if is_remote_power else
                           "feed-in limit" if is_feed_in_limit else
                           "Peak Shaving thresholds" if is_peak_shaving
                           else "schedule")
            if action == "apply" and current_block != current_value:
                release_gate()
                return refused(
                    "REFUSED_PREWRITE_READBACK_MISMATCH",
                    "prewrite_readback_mismatch",
                    f"Pre-write {register_hex} readback {current_block} != current "
                    f"verified {block_label} {current_value}",
                    blockers=[{"code": "prewrite_readback_mismatch",
                               "detail": f"Device {block_label} block changed since current verified state"}],
                    preflight=preflight,
                    extra={"pre_write_readback": prewrite_info,
                           "recovery_wait": recovery_wait_info})
            if action == "restore":
                if current_block == proposed_value:
                    release_gate()
                    return {
                        "request_status": "success",
                        "error_category": None,
                        "status": "ALREADY_ORIGINAL_NO_WRITE",
                        "requested_at": requested_at,
                        "executed": False,
                        "applied": False,
                        "physical_transmission": False,
                        "physical_write_authorized": True,
                        "command_category": outcome_category,
                        "command": plan,
                        "preflight": preflight,
                        "pre_write_readback": prewrite_info,
                        "electrical_before": electrical_before,
                        "electrical_after": electrical_before,
                        "recovery_wait": recovery_wait_info,
                        "message": (f"Fresh readback already equals captured original "
                                    f"{block_label} {proposed_value}; no restoration "
                                    "write was needed or transmitted."),
                        "no_automatic_retry": True,
                    }
                if current_block != current_value:
                    release_gate()
                    return refused(
                        "REFUSED_PREWRITE_READBACK_MISMATCH",
                        "prewrite_readback_mismatch",
                        f"Pre-write {register_hex} readback {current_block} != current "
                        f"verified {block_label} {current_value}",
                        blockers=[{"code": "prewrite_readback_mismatch",
                                   "detail": f"Device {block_label} block changed since current verified state"}],
                        preflight=preflight,
                        extra={"pre_write_readback": prewrite_info,
                               "recovery_wait": recovery_wait_info})

        desired_words = (
            encode_passive_scheduling(
                proposed_value["gdes_w"], proposed_value["blo_w"],
                proposed_value["bup_w"],
                proposed_value["allowed_feed_in_w"],
                proposed_value["allowed_grid_import_w"])
            if is_schedule and extended_schedule else
            encode_passive_setpoints(
                proposed_value["gdes_w"], proposed_value["blo_w"],
                proposed_value["bup_w"])
            if is_schedule else
            encode_remote_power_block(proposed_value)
            if is_remote_power else
            encode_feed_in_limit_block(proposed_value)
            if is_feed_in_limit else
            encode_peak_shaving_block(proposed_value)
            if is_peak_shaving else [proposed_value])
        nonce = str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        progress.stage("Capturing pre-write telemetry")
        live_attempt = _live_payload(self.runtime, device, frame=frame)
        attempt_before = self._electrical_snapshot(live_attempt)

        # Dispatch boundary: revalidate the on-disk authorization, session
        # identity and fresh execution/expiry/restoration reserve immediately
        # before the write is admitted. The count increment is atomic with
        # this validation so a slow preflight cannot stale-admit a write.
        progress.stage("Revalidating authorization")
        try:
            dispatch_authorization = load_physical_command_authorization(
                authorization_path_for(device.id,
                                       self.physical_authorization_path),
                expected_device_id=device.id,
                expected_firmware=_device_firmware(device),
                expected_protocol_version=_device_protocol_version(device),
                expected_gateway_channel=(
                    str(getattr(_physical_gateway_target(device), "gateway_channel", "") or "") or None))
        except PhysicalCommandError as exc:
            release_gate()
            return refused(
                "REFUSED_AUTHORIZATION_INVALID",
                "physical_authorization_rejected", str(exc),
                blockers=[{"code": "physical_authorization_invalid",
                           "detail": str(exc)}],
                preflight=preflight,
                extra={"recovery_wait": recovery_wait_info})
        if (dispatch_authorization is None or
                dispatch_authorization.authorization_id !=
                authorization.authorization_id or
                dispatch_authorization != authorization):
            release_gate()
            return refused(
                "REFUSED_AUTHORIZATION_INVALID",
                "physical_authorization_rejected",
                "Physical authorization file changed or disappeared before transmission",
                blockers=[{"code": "physical_authorization_changed",
                           "detail": "Authorization must remain unchanged for the session"}],
                preflight=preflight,
                extra={"recovery_wait": recovery_wait_info})
        dispatch_refusal = None
        with self._lock:
            active_session = self._sessions.get(device.id)
            if self.is_shutting_down():
                dispatch_refusal = (
                    "REFUSED_SERVICE_SHUTTING_DOWN",
                    "service_shutting_down",
                    "Service shutdown is in progress; no physical command was transmitted.",
                    [{"code": "service_shutting_down",
                      "detail": ("New physical commands are refused while "
                                 "the service is shutting down")}])
            elif (active_session is not session or
                    session.get("session_id") != initial_session_id or
                    session.get("audit_session_id") != initial_audit_session_id or
                    session.get("device_id") != device.id or
                    session.get("status") == "ended"):
                dispatch_refusal = (
                    "REFUSED_SESSION_IDENTITY_CHANGED",
                    "session_or_control_error",
                    "Active session changed or ended before physical transmission",
                    [{"code": "session_identity_changed",
                      "detail": ("The active session no longer matches the "
                                 "session that prepared this command")}])
            else:
                execution_key = ("restoration_execution"
                                 if dispatch_authorization.purpose ==
                                 "restore_only" else "physical_execution")
                dispatch_state = session.get(execution_key)
                if (not isinstance(dispatch_state, Mapping) or
                        dispatch_state.get("authorization_id") !=
                        dispatch_authorization.authorization_id):
                    dispatch_refusal = (
                        "REFUSED_AUTHORIZATION_INVALID",
                        "physical_authorization_rejected",
                        "Active session is bound to a different physical authorization",
                        [{"code": "physical_authorization_session_mismatch",
                          "detail": "Request a new viewer session for a new authorization"}])
                else:
                    current_snapshot = dict(
                        session.get("current_verified") or session["original"])
                    original_snapshot_now = dict(session["original"])
                    mismatch = authorization_mismatch(
                        dispatch_authorization,
                        current_verified_snapshot=current_snapshot,
                        original_snapshot=original_snapshot_now)
                    if mismatch is not None:
                        dispatch_refusal = mismatch
                    else:
                        fresh_count = dispatch_state.get("command_count", 0)
                        if (isinstance(fresh_count, bool) or
                                not isinstance(fresh_count, int) or
                                fresh_count < 0):
                            dispatch_refusal = (
                                "REFUSED_AUTHORIZATION_INVALID",
                                "physical_authorization_rejected",
                                "Physical command count state is invalid",
                                [{"code": "physical_command_count_invalid",
                                  "detail": "Execution state command_count is invalid"}])
                        else:
                            started_at = parse_timestamp(
                                dispatch_state.get("started_at"))
                            now_dispatch = datetime.now(timezone.utc)
                            elapsed = (
                                (now_dispatch - started_at).total_seconds()
                                if started_at is not None else float("inf"))
                            limit_commands = min(
                                int(dispatch_authorization.max_commands),
                                MAX_SESSION_COMMANDS)
                            limit_duration = min(
                                int(dispatch_authorization.max_session_duration_s),
                                MAX_SESSION_DURATION_S)
                            if action == "apply":
                                projected = dict(current_snapshot)
                                if is_block:
                                    projected.update(proposed_value)
                                elif register == OPERATING_MODE_REGISTER_ADDRESS:
                                    projected["energy_storage_mode"] = proposed_value
                                reserve = len(_restoration_step_kinds(
                                    original_snapshot_now, projected,
                                    peak_class_b_restore=_session_peak_shaving_class_b(
                                        session),
                                    restoration_destination=_session_restoration_destination(
                                        session)))
                                if fresh_count + 1 + reserve > limit_commands:
                                    dispatch_refusal = (
                                        "REFUSED_RESTORATION_BUDGET_RESERVED",
                                        "physical_authorization_rejected",
                                        "Command would consume a physical write needed for restoration",
                                        [{"code": "restoration_command_budget_reserved",
                                          "detail": f"{reserve} restoration write(s) reserved"}])
                            if (dispatch_refusal is None and
                                    fresh_count >= limit_commands):
                                dispatch_refusal = (
                                    "REFUSED_COMMAND_BUDGET_EXHAUSTED",
                                    "physical_authorization_rejected",
                                    f"Physical command budget exhausted ({fresh_count}/{limit_commands})",
                                    [{"code": "physical_command_budget_exhausted",
                                      "detail": f"{fresh_count} of {limit_commands} commands used"}])
                            if dispatch_refusal is None:
                                restore_grace_s = (
                                    RESTORATION_VALIDITY_ALLOWANCE_S
                                    if action == "restore" and
                                    dispatch_authorization.purpose !=
                                    "restore_only" else 0.0)
                                if elapsed > limit_duration + restore_grace_s:
                                    dispatch_refusal = (
                                        "REFUSED_SESSION_DURATION_EXCEEDED",
                                        "physical_authorization_rejected",
                                        "Physical session duration limit exceeded",
                                        [{"code": "physical_session_duration_exceeded",
                                          "detail": (
                                              f"elapsed {elapsed:.1f}s > "
                                              f"{limit_duration + restore_grace_s}s")}])
                            if (dispatch_refusal is None and
                                    action == "apply"):
                                expires_at = parse_timestamp(
                                    dispatch_authorization.expires_at)
                                remaining_authorization = (
                                    (expires_at - now_dispatch).total_seconds()
                                    if expires_at is not None else 0.0)
                                remaining_session = limit_duration - elapsed
                                if (min(remaining_authorization, remaining_session)
                                        <= RESTORATION_TIME_RESERVE_S):
                                    dispatch_refusal = (
                                        "REFUSED_RESTORATION_TIME_RESERVED",
                                        "physical_authorization_rejected",
                                        "Insufficient authorization/session time remains to reserve restoration",
                                        [{
                                            "code": "restoration_time_reserved",
                                            "detail": (
                                                f"Require > {RESTORATION_TIME_RESERVE_S:g} s "
                                                "remaining for restoration; request a fresh "
                                                "authorization or Restore and finish")}])
                            if dispatch_refusal is None:
                                required = _dispatch_required_measurements(
                                    frame, is_schedule=is_schedule, action=action,
                                    proposed_value=proposed_value)
                                fresh = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
                                    frame, reference_time=iso_now())
                                expired = sorted(k for k in required
                                                 if k not in fresh or not fresh[k].usable_for_control)
                                if expired:
                                    dispatch_refusal = (
                                        "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                                        "control_evidence_expired", "Evidence expired during handover",
                                        [{"code": "control_evidence_expired", "measurement": k}
                                         for k in expired])
                            if dispatch_refusal is None:
                                dispatch_state["command_count"] = fresh_count + 1
                                authorization = dispatch_authorization
                                if dispatch_tracker is not None:
                                    token = self._register_physical_dispatch(
                                        device, session, action=action,
                                        register=register, width=width,
                                        request_id=request_id,
                                        proposed_value=proposed_value,
                                        last_verified_value=(
                                            current_block if is_block
                                            else current_value))
                                    dispatch_tracker["token"] = token
        if dispatch_refusal is not None:
            status, category, message, blockers = dispatch_refusal
            release_gate()
            return refused(
                status, category, message, blockers=blockers,
                preflight=preflight,
                extra={"recovery_wait": recovery_wait_info})
        progress.stage("Recording command attempt")
        self._physical_audit_event(session, "physical_command_attempt_prepared", {
            "action": action,
            "request_id": request_id,
            "nonce": nonce,
            "command": plan,
            "authorization": authorization.to_public_dict(),
            "preflight": preflight,
            "pre_write_readback": prewrite_info,
            "electrical_before": attempt_before,
            "acquisition_gate": gate_note,
            "recovery_wait": recovery_wait_info,
            "summary": (f"Physical {action} prepared for {register_hex}: "
                        f"{self._format_value(current_block if is_block else current_scalar)}"
                        f" -> {self._format_value(proposed_value)}"),
            "display_label": "Physical write prepared",
            "physical_transmission": False,
            "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
        })
        # Dispatch boundary. Cancellation after this point finishes the
        # admitted command and its readback, never another stage.
        envelope = None
        error = None
        progress.stage("Transmitting command · acknowledgement and readback")
        write_started = time.perf_counter()
        try:
            try:
                if hasattr(client, "write_words"):
                    envelope = client.write_words(
                        desired_words, register_address=register,
                        register_width=width, nonce=nonce, request_id=request_id)
                elif is_block:
                    raise PhysicalCommandError(
                        "Physical client does not support exact block writes")
                else:
                    envelope = client.write(proposed_value, nonce=nonce,
                                            request_id=request_id)
            except PhysicalCommandTransportError as exc:
                error = exc
            except PhysicalCommandError as exc:
                error = PhysicalCommandTransportError(
                    str(exc), category="client_validation_error",
                    physical_transmission=False, outcome_unknown=False,
                    write_acknowledged=False)
            except Exception as exc:
                # Never turn an unexpected post-dispatch client failure into
                # an unaudited 500 or a silent success; outcome is uncertain.
                error = PhysicalCommandTransportError(
                    f"Unexpected physical command client failure: "
                    f"{type(exc).__name__}: {exc}",
                    category="client_internal_error",
                    physical_transmission=True, outcome_unknown=True,
                    write_acknowledged=False)
        finally:
            if timing is not None:
                timing["write_s"] = round(time.perf_counter() - write_started, 3)
                if isinstance(envelope, Mapping) and isinstance(
                        envelope.get("timing"), Mapping):
                    timing["gateway_timing"] = dict(envelope.get("timing"))
            release_gate()

        if error is not None:
            progress.stage("Recording communication failure")
            transmission = error.envelope or {
                "request_status": "failure",
                "error_category": error.category,
                "error_message": str(error),
                "physical_transmission": bool(error.physical_transmission),
                "outcome_unknown": bool(error.outcome_unknown),
                "write_acknowledged": bool(error.write_acknowledged),
                "request_id": request_id,
            }
            actual_transmission = bool(
                error.physical_transmission if error.physical_transmission is not None
                else transmission.get("physical_transmission", False))
            live_after = _live_payload(self.runtime, device)
            electrical_after = self._electrical_snapshot(live_after)
            outcome = {
                "request_status": "failure",
                "error_category": error.category,
                "requested_at": requested_at,
                "status": ("PHYSICAL_WRITE_OUTCOME_UNKNOWN"
                           if error.outcome_unknown else "PHYSICAL_WRITE_FAILED"),
                "executed": bool(error.write_acknowledged),
                "applied": False,
                "physical_transmission": actual_transmission,
                "serial_transmission": bool(transmission.get("serial_transmission", False)),
                "outcome_unknown": bool(error.outcome_unknown),
                "write_acknowledged": bool(error.write_acknowledged),
                "physical_write_authorized": True,
                "command_category": outcome_category,
                "command": plan,
                "preflight": preflight,
                "pre_write_readback": prewrite_info,
                "transmission_result": transmission,
                "readback": None,
                "electrical_before": electrical_before,
                "electrical_after": electrical_after,
                "recovery_wait": recovery_wait_info,
                "message": ("Physical write failed or outcome is uncertain; "
                            "no automatic retry was performed. " + str(error)),
                "no_automatic_retry": True,
            }
            if actual_transmission or outcome["outcome_unknown"]:
                self._register_uncertain_write(
                    session, register=register, width=width,
                    action=action, status=outcome["status"],
                    error_category=error.category,
                    proposed_value=proposed_value,
                    last_verified_value=(
                        current_block if is_block else current_value),
                    readback=None, transmission=transmission)
            self._record_physical_command_audit(
                session, plan, preflight, transmission, None,
                electrical_before, electrical_after, actual_transmission)
            self._physical_audit_event(session, "physical_command_completed", {
                "action": action, "request_id": request_id,
                "status": outcome["status"],
                "error_category": error.category,
                "physical_transmission": actual_transmission,
                "outcome_unknown": outcome["outcome_unknown"],
                "write_acknowledged": outcome["write_acknowledged"],
                "transmission_result": transmission,
                "summary": (f"Physical {action} failed/uncertain; no retry"),
                "display_label": "Physical write failed",
                "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
            })
            return outcome

        progress.stage("Requesting post-write telemetry")
        post_refresh_started = time.perf_counter()
        if shared(device):
            telemetry_refresh = {
                "requested": False,
                "reason": "shared_snapshot_owner_publication",
                "completed": True,
                "timed_out": False,
                "requested_optional": [],
                "requested_diagnostics": [],
                "waited_s": 0.0,
                "pending_optional": [],
                "pending_diagnostics": [],
                "note": ("Shared-snapshot owner publication refreshes "
                         "independently; no Viewer worker priority or "
                         "on-demand reads were requested."),
            }
        else:
            telemetry_refresh = self._request_post_write_telemetry_refresh(control)
        if timing is not None:
            timing["post_write_refresh_s"] = round(
                time.perf_counter() - post_refresh_started, 3)
            timing["post_write_refresh_requested"] = bool(
                telemetry_refresh.get("requested"))
            timing["post_write_refresh_pending"] = bool(
                telemetry_refresh.get("requested") and
                not telemetry_refresh.get("completed"))
            timing["post_write_refresh_pending_diagnostics"] = list(
                telemetry_refresh.get("pending_diagnostics") or [])
        progress.stage("Verifying register readback")
        readback_verify_started = time.perf_counter()
        readback_words = envelope.get("readback_raw_words")
        readback_valid = (isinstance(readback_words, list) and
                          len(readback_words) == width and
                          all(isinstance(w, int) and not isinstance(w, bool) and
                              0 <= w <= 0xFFFF for w in readback_words))
        if is_schedule:
            try:
                readback_decoded = (
                    decode_passive_scheduling(readback_words)
                    if readback_valid and extended_schedule else
                    decode_passive_setpoints(readback_words)
                    if readback_valid else None)
            except ValueError:
                readback_decoded = None
            readback_match = bool(envelope.get("readback_match")) and \
                readback_words == desired_words and readback_decoded == proposed_value
            readback_value = readback_decoded
        elif is_remote_power:
            try:
                readback_decoded = (decode_remote_power_block(readback_words)
                                    if readback_valid else None)
            except PhysicalCommandError:
                readback_decoded = None
            readback_match = bool(envelope.get("readback_match")) and \
                readback_words == desired_words and readback_decoded == proposed_value
            readback_value = readback_decoded
        elif is_feed_in_limit:
            try:
                readback_decoded = (decode_feed_in_limit_block(readback_words)
                                    if readback_valid else None)
            except PhysicalCommandError:
                readback_decoded = None
            readback_match = bool(envelope.get("readback_match")) and \
                readback_words == desired_words and readback_decoded == proposed_value
            readback_value = readback_decoded
        elif is_peak_shaving:
            try:
                readback_decoded = (decode_peak_shaving_block(readback_words)
                                    if readback_valid else None)
            except PhysicalCommandError:
                readback_decoded = None
            readback_match = bool(envelope.get("readback_match")) and \
                readback_words == desired_words and \
                readback_decoded == proposed_value
            readback_value = readback_decoded
        else:
            readback_scalar = (readback_words[0]
                               if readback_valid and len(readback_words) == 1
                               else None)
            readback_match = bool(envelope.get("readback_match")) and \
                readback_words == desired_words and readback_scalar == proposed_value
            readback_value = readback_scalar
        if timing is not None:
            timing["readback_s"] = round(
                time.perf_counter() - readback_verify_started, 3)
            timing["readback_verification_s"] = timing["readback_s"]
            timing["readback_timing_note"] = (
                "The gateway executes FC16 write and immediate FC03 readback "
                "atomically in the write HTTP call; write_s includes that "
                "combined gateway call and readback_s is local response "
                "decode/verification.")
        # Resume polling only after the acquisition gate has been released.
        progress.stage("Reading post-write telemetry")
        cycle_wait_started = time.perf_counter()
        live_after, new_cycle_observed = self._wait_for_post_write_cycle(
            device, live_before.get("cycle_id"))
        if timing is not None:
            timing["post_write_cycle_wait_s"] = round(
                time.perf_counter() - cycle_wait_started, 3)
        electrical_after = self._electrical_snapshot(live_after)
        readback = {
            "register_address": register,
            "raw_words": list(readback_words) if isinstance(readback_words, list) else None,
            "value": readback_value,
            "expected_value": proposed_value,
            "match": readback_match,
            "observed_at": iso_now(),
            "source": "gateway_immediate_fc03_readback_after_fc16",
            "physical_transmission": True,
        }
        if is_block:
            readback["decoded"] = readback_value
            readback["register_width"] = width
        progress.stage("Recording readback evidence")
        self._record_physical_command_audit(
            session, plan, preflight, envelope, readback,
            electrical_before, electrical_after, True)
        if not readback_match:
            outcome = {
                "request_status": "failure",
                "error_category": "readback_mismatch",
                "requested_at": requested_at,
                "status": "PHYSICAL_READBACK_MISMATCH",
                "executed": True,
                "applied": False,
                "write_acknowledged": True,
                "physical_transmission": True,
                "physical_write_authorized": True,
                "command_category": outcome_category,
                "command": plan,
                "preflight": preflight,
                "pre_write_readback": prewrite_info,
                "transmission_result": envelope,
                "readback": readback,
                "electrical_before": electrical_before,
                "electrical_after": electrical_after,
                "new_cycle_observed_after_write": new_cycle_observed,
                "recovery_wait": recovery_wait_info,
                "telemetry_refresh": telemetry_refresh,
                "message": ("FC16 write was acknowledged but immediate readback "
                            "does not match the written value; no automatic retry/restore"),
                "no_automatic_retry": True,
            }
            self._register_uncertain_write(
                session, register=register, width=width,
                action=action, status=outcome["status"],
                error_category=outcome["error_category"],
                proposed_value=proposed_value,
                last_verified_value=(
                    current_block if is_block else current_value),
                readback=readback, transmission=envelope)
            self._physical_audit_event(session, "physical_command_completed", {
                "action": action, "request_id": request_id,
                "status": outcome["status"], "physical_transmission": True,
                "write_acknowledged": True, "readback": readback,
                "summary": "Physical write acknowledged but readback mismatch",
                "display_label": "Readback mismatch",
                "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
            })
            return outcome

        persisted_readback = None
        if is_schedule:
            persisted_readback = self._persist_verified_passive_schedule_readback(
                device, readback_words)
        elif is_remote_power:
            persisted_readback = self._persist_verified_remote_power_readback(
                device, readback_words)
        elif is_feed_in_limit:
            persisted_readback = self._persist_verified_feed_in_limit_readback(
                device, readback_words)
        elif is_remote_on_off:
            persisted_readback = \
                self._persist_verified_remote_on_off_readback(
                    device, readback_words)
        elif is_peak_shaving:
            persisted_readback = \
                self._persist_verified_peak_shaving_readback(
                    device, readback_words)
        elif register == OPERATING_MODE_REGISTER_ADDRESS:
            persisted_readback = \
                self._persist_verified_operating_mode_readback(
                    device, readback_words,
                    observed_at=readback["observed_at"])
        elif register == COMMAND_REGISTER_ADDRESS:
            persisted_readback = \
                self._persist_verified_unbalanced_support_readback(
                    device, readback_words)
        # Update current verified state only after readback matches.
        updated_verified = dict(current_verified)
        if is_block:
            for field in block_fields:
                updated_verified[field] = proposed_value[field]
        else:
            updated_verified[parameter] = proposed_value
        with self._lock:
            archived_violations = _archive_breach_tracking(
                session,
                "verified physical setting change" if action == "apply"
                else "configuration restoration")
            session["current_verified"] = updated_verified
            session["current_verified_at"] = iso_now()
            if register == OPERATING_MODE_REGISTER_ADDRESS:
                self._record_verified_mode_evidence(
                    session, proposed_value, readback["observed_at"],
                    source=readback["source"], request_id=request_id,
                    raw_words=readback_words)
            session["uncertain_physical_writes"] = [
                item for item in session.get("uncertain_physical_writes") or []
                if not (isinstance(item, Mapping) and
                        item.get("register_address") == register and
                        item.get("register_width") == width)]
            capture_flags = []
            if is_schedule and extended_schedule:
                session["extended_schedule_used"] = True
                capture_flags.append("extended_schedule_used")
            if is_feed_in_limit:
                session["feed_in_limit_used"] = True
                capture_flags.append("feed_in_limit_used")
            if is_remote_on_off:
                session["remote_on_off_used"] = True
                capture_flags.append("remote_on_off_used")
            if is_peak_shaving:
                session["peak_shaving_thresholds_used"] = True
                capture_flags.append("peak_shaving_thresholds_used")
            session["research_window_started_at"] = iso_now()
            session["research_window_samples"] = []
            session["research_breach_tracking"] = {}
        capture_updates = {}
        capture_errors = []
        for field in capture_flags:
            try:
                capture_path = self._mark_recovery_capture(session, field)
            except RecoveryCapturePersistenceError as exc:
                error_text = str(exc)
                capture_updates[field] = {
                    "persisted": False,
                    "error": error_text,
                }
                capture_errors.append(error_text)
            else:
                capture_updates[field] = {
                    "persisted": True,
                    "capture": capture_path.name,
                }
        if capture_errors:
            with self._lock:
                session["recovery_capture_persistence_error"] = " | ".join(
                    capture_errors)
            self._physical_audit_event(
                session, RECOVERY_CAPTURE_PERSISTENCE_ERROR, {
                    "action": action,
                    "request_id": request_id,
                    "status": "failed",
                    "register_hex": register_hex,
                    "capture_updates": capture_updates,
                    "errors": list(capture_errors),
                    "physical_transmission": True,
                    "write_acknowledged": True,
                    "summary": ("Verified physical write completed but durable "
                                "recovery capture update failed"),
                    "display_label": "Recovery capture persistence failed",
                    "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
                })
        outcome = {
            "request_status": "success",
            "error_category": None,
            "requested_at": requested_at,
            "status": ("PHYSICAL_WRITE_ACKNOWLEDGED_AND_READBACK_VERIFIED"
                       if action == "apply" else
                       "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED"),
            "executed": True,
            "applied": True,
            "write_acknowledged": True,
            "physical_transmission": True,
            "physical_write_authorized": True,
            "command_category": outcome_category,
            "command": plan,
            "preflight": preflight,
            "pre_write_readback": prewrite_info,
            "transmission_result": envelope,
            "readback": readback,
            "electrical_before": electrical_before,
            "electrical_after": electrical_after,
            "new_cycle_observed_after_write": new_cycle_observed,
            "recovery_wait": recovery_wait_info,
            "telemetry_refresh": telemetry_refresh,
            "authorization": authorization.to_public_dict(),
            "current_verified_values": dict(updated_verified),
            "persisted_readback": persisted_readback,
            "recovery_capture_updates": capture_updates,
            "recovery_capture_persistence_error": (
                " | ".join(capture_errors) if capture_errors else None),
            "message": (f"FC16 write {register_hex} "
                        f"{self._format_value(current_block if is_block else current_scalar)}"
                        f" -> {self._format_value(proposed_value)} "
                        "acknowledged and immediate readback verified."
                        + (" WARNING: durable recovery capture update failed; "
                           "audit-derived recovery obligations remain "
                           "authoritative." if capture_errors else "")),
            "no_automatic_retry": True,
        }
        if is_schedule:
            parameter_changes = {
                field: {"from": (current_block or {}).get(field),
                        "to": proposed_value[field]}
                for field in block_fields
                if (current_block or {}).get(field) != proposed_value[field]}
            label_parts = []
            for field, title in (("gdes_w", "Gdes"), ("blo_w", "Blo"),
                                 ("bup_w", "Bup"),
                                 ("allowed_feed_in_w", "Allowed feed-in"),
                                 ("allowed_grid_import_w", "Allowed grid import")):
                if field in parameter_changes:
                    label_parts.append(
                        f"{title} {parameter_changes[field]['from']} → "
                        f"{parameter_changes[field]['to']} W")
            change_text = ", ".join(label_parts)
        elif is_remote_power:
            parameter_changes = {
                field: {"from": (current_block or {}).get(field),
                        "to": proposed_value[field]}
                for field in REMOTE_POWER_KEYS
                if (current_block or {}).get(field) != proposed_value[field]}
            label_parts = []
            for field in REMOTE_POWER_KEYS:
                if field in parameter_changes:
                    label_parts.append(
                        f"{REMOTE_POWER_DISPLAY[field]['label']} "
                        f"{parameter_changes[field]['from']} → "
                        f"{proposed_value[field]} raw")
            change_text = ", ".join(label_parts)
        elif is_feed_in_limit:
            parameter_changes = {
                field: {"from": (current_block or {}).get(field),
                        "to": proposed_value[field]}
                for field in FEED_IN_LIMIT_FIELDS
                if (current_block or {}).get(field) != proposed_value[field]}
            label_parts = []
            if "feed_in_limitation_mode" in parameter_changes:
                label_parts.append(
                    f"Feed-in mode {parameter_changes['feed_in_limitation_mode']['from']} → "
                    f"{proposed_value['feed_in_limitation_mode']}")
            if "feed_in_power_limit_w" in parameter_changes:
                label_parts.append(
                    f"Feed-in power {parameter_changes['feed_in_power_limit_w']['from']} → "
                    f"{proposed_value['feed_in_power_limit_w']} W")
            change_text = ", ".join(label_parts)
        elif is_peak_shaving:
            parameter_changes = {
                field: {"from": (current_block or {}).get(field),
                        "to": proposed_value[field]}
                for field in PEAK_SHAVING_KEYS
                if (current_block or {}).get(field) != proposed_value[field]}
            change_text = ", ".join(
                f"Threshold {index + 1} "
                f"{(current_block or {}).get(field)} → {proposed_value[field]} W"
                for index, field in enumerate(PEAK_SHAVING_KEYS)
                if field in parameter_changes)
        else:
            parameter_changes = {
                parameter: {"from": current_scalar, "to": proposed_value}}
            title = {"energy_storage_mode": "Mode",
                     "unbalanced_support": "Unbalanced Support",
                     REMOTE_ON_OFF_FIELD: "Remote on/off"}.get(
                         parameter, parameter)
            change_text = f"{title} {current_scalar} → {proposed_value}"
        marker_label = (f"Restore {change_text}" if action == "restore"
                        else change_text) or (
                            "Physical restore verified" if action == "restore"
                            else "Physical apply verified")
        self._physical_audit_event(session, "physical_command_completed", {
            "action": action, "request_id": request_id,
            "status": outcome["status"], "physical_transmission": True,
            "write_acknowledged": True, "readback": readback,
            "experimental_policy": _session_experimental_policy(session),
            "archived_violation_entries": archived_violations,
            "electrical_after": electrical_after,
            "authorization": authorization.to_public_dict(),
            "recovery_wait": recovery_wait_info,
            "register_hex": register_hex,
            "recovery_capture_updates": capture_updates,
            "recovery_capture_persistence_error": (
                " | ".join(capture_errors) if capture_errors else None),
            "parameter_changes": parameter_changes,
            "change_label": change_text,
            "summary": (f"Physical {action} {register_hex} acknowledged and verified"
                        + (f": {change_text}" if change_text else "")),
            "display_label": marker_label,
            "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
        })
        return outcome

    def _execute_physical_unbalanced_support(
        self, device, session, authorization, *, proposed_value: int,
        action: str, changes: Mapping[str, Any], review=None,
    ) -> dict[str, Any]:
        """Backward-compatible wrapper for exact 0x1038 execution."""
        return self._execute_physical_command(
            device, session, authorization, proposed_value=proposed_value,
            action=action, changes=changes, review=review,
            register_address=COMMAND_REGISTER_ADDRESS)

    @progress.measured("audit")
    def _record_physical_command_audit(self, session, plan, preflight,
                                       transmission, readback,
                                       electrical_before, electrical_after,
                                       physical_transmission: bool) -> None:
        audit_session_id = session.get("audit_session_id")
        if not audit_session_id:
            return
        store = self._open_audit()
        try:
            store.record_physical_command(
                audit_session_id, command=plan,
                validation_result={"preflight": preflight},
                transmission_result=transmission, readback=readback,
                electrical_before=electrical_before,
                electrical_after=electrical_after,
                physical_transmission=physical_transmission,
                execution_classification=COMMAND_EXECUTION_CLASSIFICATION)
        finally:
            store.close()

    def apply(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        apply_started = time.perf_counter()
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("apply")
            error = None
            with self._lock:
                try:
                    device, session = self._require_session(device_id)
                except ValueError as exc:
                    error = exc
            if error is not None:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(error), "state": self.state(device_id)}
            if session.get("recovery_requires_reconciliation"):
                return {"request_status": "failure",
                        "error_category": "recovered_session_restoration_only",
                        "physical_transmission": False,
                        "error_message": "Recovered session requires physical reconciliation; experimental Apply forbidden",
                        "state": self.state(device_id)}
            # Every physical apply must carry the exact current session and
            # reviewed-command identifiers. Never fall back to an unbound
            # apply or a stale/missing review from another tab/device.
            request_body = body if isinstance(body, Mapping) else {}
            expected_review_id = request_body.get("expected_review_id")
            expected_session_id = request_body.get("expected_session_id")
            expected_device_id = request_body.get("expected_device_id")
            current_review = session.get("last_review")
            current_review = current_review if isinstance(current_review, Mapping) else {}
            binding_error = None
            if not isinstance(expected_review_id, str) or not expected_review_id.strip():
                binding_error = "expected_review_id is required; review the current proposal before apply."
            elif not isinstance(expected_session_id, str) or not expected_session_id.strip():
                binding_error = "expected_session_id is required; review and apply within the active session."
            elif expected_review_id != current_review.get("review_id"):
                binding_error = "Session or review changed. Review again."
            elif expected_session_id != session.get("session_id"):
                binding_error = "Session or review changed. Review again."
            elif (expected_device_id is not None and
                  expected_device_id != device.id):
                binding_error = "Reviewed command does not belong to the selected device."
            elif (current_review.get("session_id") is not None and
                  current_review.get("session_id") != session.get("session_id")) or (
                    current_review.get("device_id") is not None and
                    current_review.get("device_id") != device.id):
                binding_error = "Session or review binding does not match the selected device."
            if binding_error is not None:
                return {
                    "request_status": "failure",
                    "status": "REFUSED_REVIEW_SESSION_BINDING_INVALID",
                    "physical_transmission": False,
                    "executed": False,
                    "applied": False,
                    "physical_write_authorized": False,
                    "error_category": "review_changed",
                    "error_message": binding_error,
                    "blockers": [{
                        "code": "review_session_binding_invalid",
                        "detail": binding_error,
                    }],
                    "state": self.state(device_id),
                }
            # Fresh command-specific telemetry is acquired inside the physical
            # command preflight loop. Do not issue a redundant full-plan
            # refresh here before evaluating readiness/review state.
            _auth_probe, _ = self._physical_authorization_for(device)
            if _auth_probe is not None and _auth_probe.purpose == "restore_only":
                return {"request_status": "failure",
                        "error_category": "restoration_only_authorization",
                        "error_message": "This authorization permits Restore only; Apply is disabled",
                        "physical_transmission": False,
                        "state": self.state(device_id)}
            evidence = read_persisted_control_evidence(self.runtime.queries.path, device.id)
            frame = _viewer_frame(self.runtime, device)
            evidence = overlay(evidence, frame)
            readiness = _build_readiness(self.runtime, device, evidence=evidence, frame=frame)
            restrictions = _filter_restrictions_for_authorization(
                _restriction_entries(readiness), _auth_probe)
            records = _actual_records(evidence)
            ac_records = _ac_records(evidence)
            command_readiness = _command_readiness(
                restrictions, session, records, ac_records)
            with self._lock:
                review = session.get("last_review")
            review_timing_s = None
            if isinstance(review, Mapping) and isinstance(
                    review.get("timing"), Mapping):
                raw_review_s = review["timing"].get("review_s")
                if isinstance(raw_review_s, (int, float)) and not isinstance(
                        raw_review_s, bool):
                    review_timing_s = float(raw_review_s)
            if review is None or review.get("status") == "no_changes":
                fallback_review_started = time.perf_counter()
                fallback_authorization, _ = self._physical_authorization_for(device)
                review = self._command_review(
                    device, session, restrictions,
                    physical_authorization=fallback_authorization)
                review_timing_s = time.perf_counter() - fallback_review_started
                review["timing"] = {
                    "review_s": round(review_timing_s, 3),
                    "completed_at": iso_now(),
                    "scope": ("fallback review generated inside apply from "
                              "persisted evidence; no transport I/O"),
                }
                with self._lock:
                    session["last_review"] = review
            applicable_codes = list(review.get("applicable_blocker_codes") or [])
            if not applicable_codes:
                applicable_codes = [item["code"] for item in restrictions]
            applicable_set = set(applicable_codes)
            applicable_blockers = [item for item in restrictions
                                   if item["code"] in applicable_set]
            live = _live_payload(self.runtime, device)
            electrical_before = {
                "timestamp": live["timestamp"], "cycle_id": live["cycle_id"],
                "metrics": live["computed"], "normalized": live["normalized"],
                "raw": live["raw"],
            }
            authorization, auth_error = self._physical_authorization_for(device)
            if authorization is not None or auth_error is not None:
                with self._lock:
                    current_verified = dict(
                        session.get("current_verified") or session["original"])
                    proposed_snapshot = dict(session["proposed"])
                changes = exact_changes_summary(current_verified, proposed_snapshot)
                if authorization is None:
                    outcome = {
                        "request_status": "failure",
                        "error_category": "physical_authorization_rejected",
                        "requested_at": iso_now(),
                        "status": "REFUSED_AUTHORIZATION_INVALID",
                        "executed": False,
                        "applied": False,
                        "physical_transmission": False,
                        "physical_write_authorized": False,
                        "command_category": "ac_power_regulation",
                        "blockers": [{"code": "physical_authorization_invalid",
                                      "detail": auth_error or "authorization invalid"}],
                        "electrical_before": electrical_before,
                        "message": ("Physical authorization is invalid; no write was "
                                    "transmitted. " + (auth_error or "")),
                        "no_automatic_retry": True,
                    }
                    self._physical_audit_event(session, "physical_command_refused", {
                        "action": "apply", "status": outcome["status"],
                        "error_category": outcome["error_category"],
                        "physical_transmission": False,
                        "summary": "Physical apply refused: authorization invalid",
                        "display_label": "Physical command refused",
                        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
                    })
                else:
                    executable_commands = [item for item in review.get("commands") or []
                                           if item.get("executable") is True]
                    changed_keys = set(changes)
                    schedule_changed = bool(
                        changed_keys & set(PASSIVE_EXTENDED_FIELDS))
                    register_width = None
                    if len(executable_commands) == 1:
                        register = executable_commands[0].get("register_address")
                        register_width = executable_commands[0].get("register_width")
                    elif authorization.has_scope(
                            PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                            PASSIVE_EXTENDED_REGISTER_WIDTH) and schedule_changed:
                        register = PASSIVE_SCHEDULE_REGISTER_ADDRESS
                        register_width = PASSIVE_EXTENDED_REGISTER_WIDTH
                    elif authorization.has_scope(
                            PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                            PASSIVE_SCHEDULE_REGISTER_WIDTH) and schedule_changed:
                        register = PASSIVE_SCHEDULE_REGISTER_ADDRESS
                        register_width = PASSIVE_SCHEDULE_REGISTER_WIDTH
                    elif _operating_mode_scope_has(
                            authorization, OPERATING_MODE_BASE_VALUES) and \
                            "energy_storage_mode" in changed_keys:
                        register = OPERATING_MODE_REGISTER_ADDRESS
                    elif authorization.has_scope(
                            COMMAND_REGISTER_ADDRESS, COMMAND_REGISTER_WIDTH,
                            COMMAND_ALLOWED_VALUES) and \
                            "unbalanced_support" in changed_keys:
                        register = COMMAND_REGISTER_ADDRESS
                    elif authorization.scope_for(
                            REMOTE_POWER_BLOCK_ADDRESS,
                            REMOTE_POWER_BLOCK_WIDTH) is not None and \
                            changed_keys & set(REMOTE_POWER_KEYS):
                        register = REMOTE_POWER_BLOCK_ADDRESS
                    elif authorization.scope_for(
                            FEED_IN_LIMIT_ADDRESS,
                            FEED_IN_LIMIT_WIDTH) is not None and \
                            changed_keys & set(FEED_IN_LIMIT_KEYS):
                        register = FEED_IN_LIMIT_ADDRESS
                        register_width = FEED_IN_LIMIT_WIDTH
                    elif authorization.scope_for(
                            PEAK_SHAVING_ADDRESS,
                            PEAK_SHAVING_WIDTH) is not None and \
                            changed_keys & set(PEAK_SHAVING_KEYS):
                        register = PEAK_SHAVING_ADDRESS
                        register_width = PEAK_SHAVING_WIDTH
                    elif authorization.has_scope(
                            REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH,
                            REMOTE_ON_OFF_ALLOWED_VALUES) and \
                            REMOTE_ON_OFF_FIELD in changed_keys:
                        register = REMOTE_ON_OFF_ADDRESS
                        register_width = REMOTE_ON_OFF_WIDTH
                    elif len(authorization.command_scopes) == 1:
                        register = authorization.command_scopes[0].register_address
                        register_width = authorization.command_scopes[0].register_width
                    else:
                        register = PASSIVE_SCHEDULE_REGISTER_ADDRESS
                    if register == PASSIVE_SCHEDULE_REGISTER_ADDRESS:
                        schedule_fields_for_apply = (
                            PASSIVE_EXTENDED_FIELDS
                            if register_width == PASSIVE_EXTENDED_REGISTER_WIDTH or
                            (register_width is None and
                             bool(changed_keys & set(EXTENDED_SCHEDULE_KEYS)))
                            else PASSIVE_SCHEDULE_FIELDS)
                        if register_width is None:
                            register_width = (
                                PASSIVE_EXTENDED_REGISTER_WIDTH
                                if schedule_fields_for_apply == PASSIVE_EXTENDED_FIELDS
                                else PASSIVE_SCHEDULE_REGISTER_WIDTH)
                        proposed_payload = {
                            field: proposed_snapshot.get(field)
                            for field in schedule_fields_for_apply}
                    elif register == REMOTE_POWER_BLOCK_ADDRESS:
                        proposed_payload = {
                            field: proposed_snapshot.get(field)
                            for field in REMOTE_POWER_KEYS}
                    elif register == FEED_IN_LIMIT_ADDRESS:
                        proposed_payload = {
                            field: proposed_snapshot.get(field)
                            for field in FEED_IN_LIMIT_FIELDS}
                    elif register == PEAK_SHAVING_ADDRESS:
                        proposed_payload = {
                            field: proposed_snapshot.get(field)
                            for field in PEAK_SHAVING_KEYS}
                    elif register == REMOTE_ON_OFF_ADDRESS:
                        proposed_payload = proposed_snapshot.get(
                            REMOTE_ON_OFF_FIELD)
                    elif register == OPERATING_MODE_REGISTER_ADDRESS:
                        proposed_payload = proposed_snapshot.get(
                            "energy_storage_mode")
                    elif register == COMMAND_REGISTER_ADDRESS:
                        proposed_payload = proposed_snapshot.get(
                            "unbalanced_support")
                    else:
                        proposed_payload = None
                    recovery_wait = self.physical_apply_recovery_wait_s
                    if body and isinstance(body, Mapping) and "recovery_wait_s" in body:
                        try:
                            recovery_wait = float(body.get("recovery_wait_s"))
                        except (TypeError, ValueError):
                            recovery_wait = self.physical_apply_recovery_wait_s
                    execute_started = time.perf_counter()
                    outcome = self._execute_physical_command(
                        device, session, authorization,
                        proposed_value=proposed_payload,
                        action="apply", changes=changes, review=review,
                        register_address=register,
                        register_width=register_width,
                        recovery_wait_s=recovery_wait,
                        review_timing_s=review_timing_s,
                        request_preparation_s=(
                            execute_started - apply_started))
                with self._lock:
                    session["last_apply"] = outcome
                self._record_event(session, "interactive_control_apply_requested", {
                    "review_id": review.get("review_id"),
                    "status": outcome.get("status"),
                    "error_category": outcome.get("error_category"),
                    "error_message": outcome.get("message"),
                    "executed": bool(outcome.get("executed")),
                    "result_classification": outcome.get("result_classification"),
                    "timing": outcome.get("timing"),
                    "verification_record_contract": (
                        (outcome.get("verification_record") or {}).get("contract")
                        if isinstance(outcome.get("verification_record"), Mapping)
                        else None),
                    "blocker_codes": [item.get("code") for item in outcome.get("blockers") or []
                                      if isinstance(item, Mapping)],
                    "blockers": [dict(item) for item in outcome.get("blockers") or []
                                 if isinstance(item, Mapping)],
                    "readback_error_category": outcome.get("readback_error_category"),
                    "pre_write_readback": outcome.get("pre_write_readback"),
                    "changed_categories": review.get("changed_categories") or [],
                    "changes": review.get("changes"),
                    "commands": [
                        {"command_type": item.get("command_type"),
                         "command_category": item.get("command_category"),
                         "register_address": item.get("register_address"),
                         "register_width": item.get("register_width"),
                         "raw_encoded_words": item.get("raw_encoded_words"),
                         "width_candidate": item.get("width_candidate")}
                        for item in review.get("commands") or []
                    ],
                    "electrical_before": electrical_before,
                    "summary": (f"Physical apply {outcome.get('status')}; "
                                f"physical_transmission={bool(outcome.get('physical_transmission'))}"),
                    "display_label": ("Physical apply verified"
                                      if outcome.get("executed") else
                                      "Physical apply refused/failed"),
                    "physical_transmission": False,
                })
                return {**outcome, "state": self.state(device_id)}
            requested_at = iso_now()
            outcome = {
                "request_status": "failure",
                "error_category": "physical_execution_restricted",
                "requested_at": requested_at,
                "executed": False,
                "physical_transmission": False,
                "physical_write_authorized": False,
                "status": "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                "review": review,
                "changed_categories": review.get("changed_categories") or [],
                "command_readiness": command_readiness,
                "applicable_blocker_codes": applicable_codes,
                "blockers": applicable_blockers,
                "electrical_before": electrical_before,
                "message": ("Proposed command was NOT transmitted. Exact unresolved "
                            "command-specific prerequisites are listed in blockers."),
            }
            if review.get("status") == "no_changes":
                outcome.update({
                    "error_category": "no_proposed_changes",
                    "status": "NO_CHANGES",
                    "message": "No proposed parameter differs from the current verified configuration.",
                })
            with self._lock:
                session["last_apply"] = outcome
            self._record_event(session, "interactive_control_apply_requested", {
                "review_id": review.get("review_id"),
                "status": outcome["status"],
                "error_category": outcome["error_category"],
                "error_message": outcome.get("message"),
                "executed": False,
                "physical_transmission": False,
                "blocker_codes": applicable_codes,
                "blockers": [dict(item) for item in applicable_blockers
                             if isinstance(item, Mapping)],
                "changed_categories": review.get("changed_categories") or [],
                "command_readiness": command_readiness,
                "changes": review.get("changes"),
                "commands": [
                    {"command_type": item.get("command_type"),
                     "command_category": item.get("command_category"),
                     "register_address": item.get("register_address"),
                     "register_width": item.get("register_width"),
                     "raw_encoded_words": item.get("raw_encoded_words"),
                     "width_candidate": item.get("width_candidate")}
                    for item in review.get("commands") or []
                ],
                "electrical_before": electrical_before,
                "summary": (f"Apply refused ({outcome['status']}); no physical command transmitted"),
                "display_label": "Apply refused (no write)",
                "physical_transmission": False,
            })
            audit_commands = []
            try:
                store = self._open_audit()
                try:
                    for command in review.get("commands") or []:
                        if not isinstance(command, Mapping):
                            continue
                        payload = dict(command)
                        payload.setdefault("record_kind",
                                           "interactive_physical_control_command_review")
                        payload["physical_transmission"] = False
                        payload["execution_classification"] = EXECUTION_CLASSIFICATION
                        row_id = store.record_command(
                            session["audit_session_id"], command=payload,
                            validation_result={
                                "status": outcome["status"],
                                "executed": False,
                                "blocker_codes": applicable_codes,
                                "command_readiness": command_readiness,
                                "firmware_write_applicability": f"unverified for {_device_firmware(device)}/{_device_protocol_version(device)}",
                            },
                            simulated_transmission_result={
                                "status": "not_transmitted",
                                "physical_transmission": False,
                                "blockers": applicable_codes,
                            },
                            simulated_readback=None,
                            execution_classification=EXECUTION_CLASSIFICATION)
                        audit_commands.append(row_id)
                finally:
                    store.close()
            except Exception as exc:
                outcome["audit_command_error"] = f"{type(exc).__name__}: {exc}"
            outcome["audit_command_ids"] = audit_commands
        return {**outcome, "state": self.state(device_id)}

    @staticmethod
    def _decode_uncertain_readback(register: int, width: int, words: Any,
                                   *, allowed_mode_values: Any = None):
        if not isinstance(words, list) or len(words) != width or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in words):
            raise PhysicalCommandError(
                "Fresh reconciliation readback words are invalid")
        if register == PASSIVE_SCHEDULE_REGISTER_ADDRESS and width == 6:
            return decode_passive_setpoints(words)
        if register == PASSIVE_SCHEDULE_REGISTER_ADDRESS and width == 10:
            return decode_passive_scheduling(words)
        if register == REMOTE_POWER_BLOCK_ADDRESS and width == REMOTE_POWER_BLOCK_WIDTH:
            decoded = decode_remote_power_block(words)
            ok, reason = validate_remote_power_values(decoded)
            if not ok:
                raise PhysicalCommandError(
                    f"Fresh remote power readback is invalid: {reason}")
            return decoded
        if register == FEED_IN_LIMIT_ADDRESS and width == FEED_IN_LIMIT_WIDTH:
            decoded = decode_feed_in_limit_block(words)
            ok, reason = validate_feed_in_limit_values(decoded)
            if not ok:
                raise PhysicalCommandError(
                    f"Fresh feed-in limit readback is invalid: {reason}")
            return decoded
        if register == PEAK_SHAVING_ADDRESS and width == PEAK_SHAVING_WIDTH:
            decoded = decode_peak_shaving_block(words)
            if not peak_shaving_values_in_manufacturer_range(decoded):
                raise PhysicalCommandError(
                    "Fresh 0x1130/4 readback is outside manufacturer-safe "
                    "100..65535 W and cannot confirm a writable threshold block")
            return decoded
        if width == 1 and register == REMOTE_ON_OFF_ADDRESS:
            ok, reason = validate_remote_on_off_value(words[0])
            if not ok:
                raise PhysicalCommandError(
                    f"Fresh 0x1104 readback is invalid: {reason}")
            return words[0]
        if width == 1 and register == OPERATING_MODE_REGISTER_ADDRESS:
            allowed_modes = (tuple(sorted(allowed_mode_values))
                             if allowed_mode_values is not None else
                             tuple(OPERATING_MODE_BASE_ALLOWED_VALUES))
            if allowed_modes not in (
                    tuple(sorted(OPERATING_MODE_BASE_ALLOWED_VALUES)),
                    tuple(sorted(OPERATING_MODE_ALLOWED_VALUES))):
                raise PhysicalCommandError(
                    "Fresh 0x1110 reconciliation allowed modes are invalid")
            if words[0] not in allowed_modes:
                raise PhysicalCommandError(
                    f"Fresh 0x1110 readback {words[0]} is outside "
                    f"{set(allowed_modes)}")
            return words[0]
        if width == 1 and register == COMMAND_REGISTER_ADDRESS:
            if words[0] not in COMMAND_ALLOWED_VALUES:
                raise PhysicalCommandError(
                    f"Fresh 0x1038 readback {words[0]} is outside {{0, 1}}")
            return words[0]
        raise PhysicalCommandError(
            f"Unsupported reconciliation readback {register:#06x}/{width}")

    def _reconcile_uncertain_writes(self, device, session, authorization):
        """Fresh read-only gateway reconciliation before restoration/finish.

        A failed or uncertain physical write never counts as restored merely
        because the in-memory last-verified state is unchanged. Before any
        restoration write, an exact fresh FC03 readback is compared with the
        live device for every uncertain register; the result updates the
        session's observed current state and is hash-chained into the audit.
        No write or automatic retry occurs in this step.
        """
        with self._lock:
            uncertain = self._uncertain_writes(session)
        if not uncertain:
            return {"attempted": False, "reconciled": True, "entries": []}
        try:
            client = self._physical_client_for(device, authorization)
        except (PhysicalCommandError, OSError, ValueError) as exc:
            return {
                "attempted": True, "reconciled": False,
                "error_category": "physical_command_client_unavailable",
                "error_message": str(exc), "entries": [],
            }
        channel_lock = self._physical_channel_lock_for(device)
        channel_lock.acquire()
        try:
            control, should_resume, gate_note = \
                self._acquire_acquisition_gate(device.id)
        except BaseException:
            channel_lock.release()
            raise
        gate_released = False
        channel_lock_released = False
        local_handover = None
        command_ownership = None

        def release_gate():
            nonlocal gate_released, channel_lock_released, local_handover
            nonlocal command_ownership
            if command_ownership is not None:
                self._release_gateway_command_ownership(command_ownership)
                command_ownership = None
            if local_handover is not None:
                try:
                    self._release_local_ownership(local_handover)
                except Exception:
                    pass
                local_handover = None
            if not gate_released:
                try:
                    self._release_acquisition_gate(control, should_resume)
                finally:
                    gate_released = True
            if not channel_lock_released:
                try:
                    channel_lock.release()
                finally:
                    channel_lock_released = True

        entries = []
        try:
            try:
                local_handover = self._acquire_local_ownership(device, session)
            except PhysicalCommandError as exc:
                return {
                    "attempted": True, "reconciled": False,
                    "error_category": "local_acquisition_ownership_handover_failed",
                    "error_message": str(exc), "entries": [],
                    "no_automatic_retry": True,
                }
            try:
                command_ownership = self._acquire_gateway_command_ownership(
                    client, device, session,
                    "manual read-only uncertain-write reconciliation")
            except PhysicalCommandError as exc:
                return {
                    "attempted": True, "reconciled": False,
                    "error_category": "gateway_command_ownership_handover_failed",
                    "error_message": str(exc), "entries": [],
                    "no_automatic_retry": True,
                }
            for item in uncertain:
                register = int(item.get("register_address"))
                width = int(item.get("register_width"))
                observed_at = iso_now()
                try:
                    readback = self._readback_with_scope(client, register, width)
                    words = readback.get("raw_words")
                    decoded = self._decode_uncertain_readback(
                        register, width, words,
                        allowed_mode_values=device_operating_mode_allowed_values(
                            device))
                except (PhysicalCommandTransportError, PhysicalCommandError,
                        ValueError, KeyError, TypeError) as exc:
                    return {
                        "attempted": True, "reconciled": False,
                        "error_category": "uncertain_write_readback_failed",
                        "readback_error_category": getattr(exc, "category", None),
                        "error_message": str(exc),
                        "entries": entries,
                        "acquisition_gate": gate_note,
                        "no_automatic_retry": True,
                    }
                with self._lock:
                    updated = dict(
                        session.get("current_verified") or
                        session.get("original") or {})
                    if isinstance(decoded, Mapping):
                        for key, value in decoded.items():
                            updated[key] = value
                    elif register == OPERATING_MODE_REGISTER_ADDRESS:
                        updated["energy_storage_mode"] = decoded
                    elif register == COMMAND_REGISTER_ADDRESS:
                        updated["unbalanced_support"] = decoded
                    elif register == REMOTE_ON_OFF_ADDRESS:
                        updated[REMOTE_ON_OFF_FIELD] = decoded
                    session["current_verified"] = updated
                    session["last_reconciled_at"] = observed_at
                    session["uncertain_physical_writes"] = [
                        pending for pending in (
                            session.get("uncertain_physical_writes") or [])
                        if not (isinstance(pending, Mapping) and
                                pending.get("register_address") == register and
                                pending.get("register_width") == width)]
                if register == OPERATING_MODE_REGISTER_ADDRESS and \
                        isinstance(decoded, int) and not isinstance(decoded, bool):
                    self._persist_verified_operating_mode_readback(
                        device, words, observed_at=observed_at)
                    self._record_verified_mode_evidence(
                        session, decoded, observed_at,
                        source="fresh_gateway_fc03_reconciliation_readback",
                        raw_words=words)
                entries.append({
                    "register_address": register,
                    "register_width": width,
                    "raw_words": list(words),
                    "decoded": decoded,
                    "observed_at": observed_at,
                    "source": "fresh_gateway_fc03_reconciliation_readback",
                    "physical_transmission": False,
                })
        finally:
            release_gate()
        reconciliation = {
            "attempted": True, "reconciled": True, "entries": entries,
            "acquisition_gate": gate_note,
            "physical_transmission": False,
            "no_automatic_retry": True,
        }
        self._physical_audit_event(
            session, "physical_uncertain_write_reconciled", {
                **reconciliation,
                "summary": ("Fresh read-only gateway readback reconciled "
                            "uncertain physical write state"),
                "display_label": "Uncertain write reconciled (read-only)",
                "physical_transmission": False,
                "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
            })
        return reconciliation

    def restore(self, device_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        restore_started = time.perf_counter()
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("restore")
            error = None
            with self._lock:
                try:
                    device, session = self._require_session(device_id)
                except ValueError as exc:
                    error = exc
            if error is not None:
                return {"request_status": "failure", "error_category": "session_or_control_error",
                        "error_message": str(error), "state": self.state(device_id)}
            recovery_wait_s = DEFAULT_RESTORE_RECOVERY_WAIT_S
            if isinstance(body, Mapping) and "recovery_wait_s" in body:
                try:
                    recovery_wait_s = float(body.get("recovery_wait_s"))
                except (TypeError, ValueError):
                    recovery_wait_s = DEFAULT_RESTORE_RECOVERY_WAIT_S
            recovery_wait_s = max(0.0, min(recovery_wait_s, MAX_RECOVERY_WAIT_S))
            with self._lock:
                plan = session.get("restoration_plan")
                snapshot_error = session.get("snapshot_error")
                zero_transmission_closure = \
                    self._session_zero_physical_transmission_closure(session)
                original_snapshot = dict(session.get("original") or {})
                current_verified_snapshot = dict(
                    session.get("current_verified") or original_snapshot)
            if plan is None:
                plan = {
                    "status": "not_prepared",
                    "reason": snapshot_error or "original snapshot incomplete",
                    "physical_transmission": False,
                    "executable": False,
                    "order_physically_unverified": True,
                }
            peak_class_b_retention_only = bool(
                _session_peak_shaving_class_b(session) and
                not self._restoration_differences(session) and
                not self._has_uncertain_writes(session) and
                any((current_verified_snapshot.get(field) !=
                     original_snapshot.get(field))
                    for field in PEAK_SHAVING_KEYS))
            if peak_class_b_retention_only:
                peak_original_snapshot = {
                    field: original_snapshot.get(field)
                    for field in PEAK_SHAVING_KEYS}
                peak_current_snapshot = {
                    field: current_verified_snapshot.get(field)
                    for field in PEAK_SHAVING_KEYS}
                persistent_payload = {
                    "classification": (
                        session.get("peak_restoration_classification") or
                        "B_persistent_threshold_change_accepted_mode_only_restore"),
                    "persistent_configuration_accepted": True,
                    "decision_reference": session.get(
                        "peak_shaving_decision_reference"),
                    "mode_restoration_performed": False,
                    "original_mode_verified": True,
                    "original_thresholds": dict(peak_original_snapshot),
                    "retained_thresholds": dict(peak_current_snapshot),
                    "threshold_restoration_performed": False,
                    "threshold_write_issued": False,
                    "persistent_configuration_distinct_from_experimental_commands": True,
                }
                outcome = {
                    "request_status": "success",
                    "error_category": None,
                    "status": "ORIGINAL_MODE_VERIFIED_PERSISTENT_THRESHOLDS_RETAINED",
                    "requested_at": iso_now(),
                    "executed": False,
                    "applied": False,
                    "physical_transmission": False,
                    "physical_write_authorized": False,
                    "command_category": "configuration_restoration",
                    "restoration_plan": plan,
                    "restoration_verified": True,
                    "result_classification": (
                        "persistent_configuration_retained_mode_already_original"),
                    "restoration_scope": (
                        "original_operating_mode_only_persistent_thresholds_retained"),
                    "persistent_thresholds_retained": True,
                    "retained_threshold_values": dict(peak_current_snapshot),
                    "original_threshold_values": dict(peak_original_snapshot),
                    "persistent_threshold_configuration": persistent_payload,
                    "steps": [],
                    "current_verified_values": dict(current_verified_snapshot),
                    "original_values": dict(original_snapshot),
                    "recovery_wait_s": recovery_wait_s,
                    "uncertain_write_reconciliation": {
                        "attempted": False, "reconciled": True, "entries": []},
                    "blockers": [],
                    "message": (
                        "Original operating mode is verified; configured "
                        "persistent Peak Shaving thresholds are intentionally "
                        "retained under accepted classification B and no "
                        "physical write or authorization renewal was required."),
                    "no_automatic_retry": True,
                }
                with self._lock:
                    session["last_restore"] = outcome
                self._record_event(session, "interactive_control_restore_requested", {
                    "status": outcome["status"],
                    "executed": False,
                    "result_classification": outcome["result_classification"],
                    "physical_transmission": False,
                    "restoration_scope": outcome["restoration_scope"],
                    "persistent_thresholds_retained": True,
                    "retained_threshold_values": dict(peak_current_snapshot),
                    "original_threshold_values": dict(peak_original_snapshot),
                    "persistent_threshold_configuration": persistent_payload,
                    "blocker_codes": [],
                    "summary": ("Classification B restore: original mode "
                                "verified; persistent thresholds retained"),
                    "display_label": "Persistent thresholds retained",
                })
                self._physical_audit_event(
                    session, "persistent_peak_shaving_thresholds_retained", {
                        **persistent_payload,
                        "restoration_verified": True,
                        "physical_transmission": False,
                        "summary": ("Classification B restoration: original "
                                    "mode verified and persistent thresholds "
                                    "retained without physical write"),
                        "display_label": "Persistent thresholds retained",
                        "execution_classification":
                            COMMAND_EXECUTION_CLASSIFICATION,
                    })
                return {**outcome, "state": self.state(device_id)}
            if zero_transmission_closure:
                # A session with demonstrably zero physical transmissions and
                # no uncertain/changed state needs no authorization validation,
                # gateway probe or physical restoration write to close safely.
                outcome = {
                    "request_status": "success",
                    "error_category": None,
                    "status": "ALREADY_ORIGINAL_NO_WRITE",
                    "requested_at": iso_now(),
                    "executed": False,
                    "applied": False,
                    "physical_transmission": False,
                    "physical_write_authorized": False,
                    "command_category": "configuration_restoration",
                    "restoration_plan": plan,
                    "restoration_verified": True,
                    "restoration_write_required": False,
                    "restoration_write_attempted": False,
                    "zero_physical_transmissions": True,
                    "result_classification": "already_original_no_write",
                    "steps": [],
                    "current_verified_values": current_verified_snapshot,
                    "original_values": original_snapshot,
                    "recovery_wait_s": recovery_wait_s,
                    "uncertain_write_reconciliation": {
                        "attempted": False, "reconciled": True, "entries": []},
                    "blockers": [],
                    "message": (
                        "No physical command was transmitted in this session and "
                        "no uncertain or unresolved physical state exists; original "
                        "configuration is preserved. The session can close without "
                        "authorization revalidation or a physical restoration write."),
                    "no_automatic_retry": True,
                }
                with self._lock:
                    session["last_restore"] = outcome
                self._record_event(session, "interactive_control_restore_requested", {
                    "status": outcome["status"],
                    "executed": False,
                    "physical_transmission": False,
                    "restoration_write_required": False,
                    "restoration_write_attempted": False,
                    "zero_physical_transmissions": True,
                    "blocker_codes": [],
                    "summary": ("Restore: preparation-only zero-transmission session; "
                                "no write required"),
                    "display_label": "Already original",
                    "physical_transmission": False,
                })
                return {**outcome, "state": self.state(device_id)}
            # Fresh command-specific telemetry is acquired inside each
            # restoration step preflight; no redundant full-plan refresh here.
            progress.stage("Validating restoration authorization")
            _auth_probe, _ = self._physical_authorization_for(device)
            evidence = read_persisted_control_evidence(self.runtime.queries.path, device.id)
            frame = _viewer_frame(self.runtime, device)
            evidence = overlay(evidence, frame)
            readiness = _build_readiness(self.runtime, device, evidence=evidence, frame=frame)
            restrictions = _filter_restrictions_for_authorization(
                _restriction_entries(readiness), _auth_probe)
            records = _actual_records(evidence)
            ac_records = _ac_records(evidence)
            command_readiness = _command_readiness(
                restrictions, session, records, ac_records)
            restoration_entry = next(
                (item for item in command_readiness
                 if item["category"] == "configuration_restoration"), None)
            restoration_codes = (restoration_entry or {}).get(
                "applicable_blocker_codes") or [item["code"] for item in restrictions]
            restoration_set = set(restoration_codes)
            restoration_blockers = [item for item in restrictions
                                    if item["code"] in restoration_set]
            authorization, auth_error, auth_error_info = \
                self._physical_authorization_for_detail(device)
            if authorization is not None or auth_error is not None:
                if authorization is None:
                    error_info = dict(auth_error_info or {})
                    if error_info.get("category") == "gateway_status_unavailable":
                        requires_restoration = bool(
                            self._restoration_differences(session) or
                            self._uncertain_writes(session))
                        blocker_detail = auth_error or (
                            "Gateway status temporarily unavailable")
                        outcome = {
                            "request_status": "failure",
                            "error_category": "gateway_status_unavailable",
                            "status": "REFUSED_GATEWAY_UNAVAILABLE",
                            "requested_at": iso_now(),
                            "executed": False,
                            "applied": False,
                            "physical_transmission": False,
                            "physical_write_authorized": False,
                            "command_category": "configuration_restoration",
                            "restoration_plan": plan,
                            "restoration_verified": False,
                            "restoration_required": requires_restoration,
                            "restoration_write_attempted": False,
                            "restoration_authorization_required": False,
                            "restoration_renewal_available": False,
                            "restoration_renewal_reason": "gateway_unavailable",
                            "authorization_error_category": error_info.get("category"),
                            "transient_gateway_unavailable": True,
                            "retryable": True,
                            "blockers": [{
                                "code": "gateway_status_temporarily_unavailable",
                                "detail": blocker_detail}],
                            "message": (
                                "Gateway status is temporarily unavailable; "
                                "authorization was not rejected and no "
                                "restoration write was transmitted. " +
                                ("Original settings remain unrestored; retry "
                                 "Restore & finish when the gateway is reachable. "
                                 if requires_restoration else
                                 "No restoration write was required; retry or finish "
                                 "the session when the gateway is reachable. ") +
                                blocker_detail),
                            "no_automatic_retry": True,
                        }
                        self._physical_audit_event(
                            session, "physical_command_refused", {
                                "action": "restore", "status": outcome["status"],
                                "error_category": outcome["error_category"],
                                "physical_transmission": False,
                                "retryable": True,
                                "summary": ("Physical restore blocked: gateway "
                                            "status temporarily unavailable"),
                                "display_label": "Physical command deferred",
                                "execution_classification":
                                    COMMAND_EXECUTION_CLASSIFICATION,
                            })
                        with self._lock:
                            session["last_restore"] = outcome
                        return {**outcome, "state": self.state(device_id)}
                    renewal_available, renewal_reason = (
                        self._restoration_renewal_state(
                            session, None, auth_error,
                            auth_error_info=auth_error_info))
                    outcome = {
                        "request_status": "failure",
                        "error_category": "physical_authorization_rejected",
                        "status": "REFUSED_AUTHORIZATION_INVALID",
                        "requested_at": iso_now(),
                        "executed": False,
                        "applied": False,
                        "physical_transmission": False,
                        "physical_write_authorized": False,
                        "command_category": "configuration_restoration",
                        "restoration_plan": plan,
                        "restoration_authorization_required": renewal_available,
                        "restoration_renewal_available": renewal_available,
                        "restoration_renewal_reason": renewal_reason,
                        "authorization_error_category": (
                            error_info.get("category") or
                            "physical_authorization_rejected"),
                        "transient_gateway_unavailable": False,
                        "blockers": [{"code": "physical_authorization_invalid",
                                      "detail": auth_error or "authorization invalid"}],
                        "message": (
                            ("Experimental authorization is expired or unavailable "
                             "while original settings are not restored. Use Restore "
                             "and finish to request restoration-only authorization; "
                             "experimental changes remain disabled. No write was "
                             "transmitted. ")
                            if renewal_available else
                            "Physical authorization is invalid; no restoration "
                            "write was transmitted. ") + (auth_error or ""),
                        "no_automatic_retry": True,
                    }
                    self._physical_audit_event(session, "physical_command_refused", {
                        "action": "restore", "status": outcome["status"],
                        "error_category": outcome["error_category"],
                        "physical_transmission": False,
                        "summary": "Physical restore refused: authorization invalid",
                        "display_label": "Physical command refused",
                        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
                    })
                    with self._lock:
                        session["last_restore"] = outcome
                    return {**outcome, "state": self.state(device_id)}

                with self._lock:
                    original = dict(session["original"])
                    current_verified = dict(
                        session.get("current_verified") or original)

                if self._has_uncertain_writes(session):
                    progress.stage("Reconciling uncertain writes")
                reconciliation = self._reconcile_uncertain_writes(
                    device, session, authorization)
                if not reconciliation.get("reconciled"):
                    blocker = {
                        "code": "uncertain_write_readback_failed",
                        "detail": reconciliation.get("error_message") or
                                  "Fresh read-only readback failed",
                    }
                    outcome = {
                        "request_status": "failure",
                        "error_category": "uncertain_write_readback_failed",
                        "status": "REFUSED_UNCERTAIN_WRITE_READBACK_FAILED",
                        "requested_at": iso_now(),
                        "executed": False,
                        "applied": False,
                        "physical_transmission": False,
                        "physical_write_authorized": True,
                        "command_category": "configuration_restoration",
                        "restoration_plan": plan,
                        "restoration_verified": False,
                        "uncertain_write_reconciliation": reconciliation,
                        "readback_error_category": reconciliation.get(
                            "readback_error_category"),
                        "blockers": [blocker],
                        "message": ("Uncertain physical write could not be "
                                    "reconciled by fresh readback; no restoration "
                                    "write was transmitted and no automatic retry "
                                    "was performed."),
                        "no_automatic_retry": True,
                    }
                    with self._lock:
                        session["last_restore"] = outcome
                    self._physical_audit_event(
                        session, "physical_command_refused", {
                            "action": "restore",
                            "status": outcome["status"],
                            "error_category": outcome["error_category"],
                            "blocker_codes": ["uncertain_write_readback_failed"],
                            "blockers": [blocker],
                            "uncertain_write_reconciliation": reconciliation,
                            "summary": ("Physical restore refused: uncertain "
                                        "write reconciliation readback failed"),
                            "display_label": "Physical command refused",
                            "physical_transmission": False,
                            "execution_classification":
                                COMMAND_EXECUTION_CLASSIFICATION,
                        })
                    self._record_event(
                        session, "interactive_control_restore_requested", {
                            "status": outcome["status"],
                            "executed": False,
                            "error_category": outcome["error_category"],
                            "physical_transmission": False,
                            "blocker_codes": ["uncertain_write_readback_failed"],
                            "summary": ("Physical restore refused: uncertain "
                                        "write readback failed"),
                            "display_label": "Physical restore refused",
                            "physical_transmission": False,
                        })
                    return {**outcome, "state": self.state(device_id)}
                with self._lock:
                    current_verified = dict(
                        session.get("current_verified") or original)

                steps_plan = []
                missing_scopes = []
                invalid_original = []
                mode_only_destination = _session_mode_only_self_use(session)
                schedule_changed = any(
                    current_verified.get(field) != original.get(field)
                    for field in PASSIVE_EXTENDED_FIELDS)
                schedule_step = None
                if schedule_changed and not mode_only_destination:
                    extended_scope = authorization.scope_for(
                        PASSIVE_EXTENDED_REGISTER_ADDRESS,
                        PASSIVE_EXTENDED_REGISTER_WIDTH)
                    six_scope = authorization.scope_for(
                        PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                        PASSIVE_SCHEDULE_REGISTER_WIDTH)
                    extended_changed = any(
                        current_verified.get(field) != original.get(field)
                        for field in EXTENDED_SCHEDULE_KEYS)
                    use_extended_restore = bool(
                        extended_changed or
                        (extended_scope is not None and
                         extended_scope.kind == "passive_schedule_extended" and
                         _session_uses_extended_schedule(session) and
                         six_scope is None))
                    if use_extended_restore:
                        scope = extended_scope
                        restore_fields = PASSIVE_EXTENDED_FIELDS
                        restore_width = PASSIVE_EXTENDED_REGISTER_WIDTH
                        restore_kind = "passive_schedule_extended"
                        restore_label = "0x1187/10 extended schedule scope"
                    else:
                        scope = six_scope
                        restore_fields = PASSIVE_SCHEDULE_FIELDS
                        restore_width = PASSIVE_SCHEDULE_REGISTER_WIDTH
                        restore_kind = "passive_schedule"
                        restore_label = "0x1187/6 schedule scope"
                    original_block = {field: original.get(field)
                                      for field in restore_fields}
                    if scope is None or scope.kind != restore_kind:
                        missing_scopes.append(restore_label)
                    else:
                        ok, reason = scope.validate_schedule_values(original_block)
                        if not ok:
                            invalid_original.append(
                                f"captured original schedule outside authorized bounds: {reason}")
                    schedule_step = {
                        "kind": "passive_schedule",
                        "register_address": PASSIVE_SCHEDULE_REGISTER_ADDRESS,
                        "register_width": restore_width,
                        "parameter": ("passive_schedule_extended"
                                      if use_extended_restore else
                                      "passive_schedule"),
                        "proposed_value": original_block,
                        "current_value": {field: current_verified.get(field)
                                          for field in restore_fields},
                    }
                current_mode = current_verified.get("energy_storage_mode")
                original_mode = original.get("energy_storage_mode")
                mode_scope_missing = False

                device_mode_values = device_operating_mode_allowed_values(device)

                def append_mode_step(target_mode: int, *,
                                     temporary: bool = False) -> None:
                    nonlocal mode_scope_missing
                    scope_ok, scope_reason = _authorization_operating_mode_scope_ok(
                        authorization, device_modes=device_mode_values,
                        original_mode=original_mode, current_mode=current_mode,
                        proposed_mode=target_mode)
                    if not scope_ok:
                        if not mode_scope_missing:
                            missing_scopes.append(
                                "0x1110/1 operating mode scope" +
                                (" (required to enter Passive before schedule restoration)"
                                 if temporary else "") +
                                (f": {scope_reason}" if scope_reason else ""))
                            mode_scope_missing = True
                    validation_mode = 0 if mode_only_destination else original_mode
                    if not temporary and (
                            isinstance(validation_mode, bool) or
                            validation_mode not in device_mode_values):
                        message = ("captured original 0x1110 mode is "
                                   f"missing/outside {set(device_mode_values)}"
                                   if not mode_only_destination else
                                   "restoration destination 0x1110 mode 0 is "
                                   f"outside {set(device_mode_values)}")
                        if message not in invalid_original:
                            invalid_original.append(message)
                    steps_plan.append({
                        "kind": "operating_mode",
                        "register_address": OPERATING_MODE_REGISTER_ADDRESS,
                        "register_width": OPERATING_MODE_REGISTER_WIDTH,
                        "parameter": "energy_storage_mode",
                        "proposed_value": target_mode,
                        "current_value": current_mode,
                        "temporary_restoration_prerequisite": temporary,
                    })

                if mode_only_destination:
                    # Destination Self-use (0) mode-only: only 0x1110=0 is
                    # written; Gdes/Blo/Bup and timeout/action are not written.
                    if current_mode != 0:
                        append_mode_step(0)
                elif schedule_changed:
                    if current_mode != 3:
                        if original_mode == 3:
                            # Restore the captured Passive mode first; it is
                            # also the required schedule prerequisite.
                            append_mode_step(3)
                            steps_plan.append(schedule_step)
                        else:
                            append_mode_step(3, temporary=True)
                            steps_plan.append(schedule_step)
                            append_mode_step(original_mode)
                    else:
                        steps_plan.append(schedule_step)
                        if original_mode != current_mode:
                            append_mode_step(original_mode)
                elif original_mode != current_mode:
                    append_mode_step(original_mode)
                unbalanced_changed = (
                    current_verified.get("unbalanced_support") !=
                    original.get("unbalanced_support"))
                if unbalanced_changed:
                    if not authorization.has_scope(
                            COMMAND_REGISTER_ADDRESS, COMMAND_REGISTER_WIDTH,
                            COMMAND_ALLOWED_VALUES):
                        missing_scopes.append("0x1038/1 unbalanced support scope")
                    original_unbalanced = original.get("unbalanced_support")
                    if isinstance(original_unbalanced, bool) or \
                            original_unbalanced not in COMMAND_ALLOWED_VALUES:
                        invalid_original.append(
                            "captured original 0x1038 value is missing/outside {0,1}")
                    steps_plan.append({
                        "kind": "unbalanced_support",
                        "register_address": COMMAND_REGISTER_ADDRESS,
                        "register_width": COMMAND_REGISTER_WIDTH,
                        "parameter": "unbalanced_support",
                        "proposed_value": original_unbalanced,
                        "current_value": current_verified.get("unbalanced_support"),
                    })
                peak_original_snapshot = {
                    field: original.get(field) for field in PEAK_SHAVING_KEYS}
                peak_current_snapshot = {
                    field: current_verified.get(field)
                    for field in PEAK_SHAVING_KEYS}
                peak_class_b_restore = _session_peak_shaving_class_b(session)
                peak_changed = (
                    peak_current_snapshot != peak_original_snapshot)
                peak_retained_class_b = bool(
                    peak_class_b_restore and
                    _peak_shaving_complete_integer_values(
                        peak_original_snapshot))
                if peak_changed and not peak_class_b_restore:
                    peak_scope_for_restore = authorization.scope_for(
                        PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH)
                    original_peak = {
                        field: original.get(field)
                        for field in PEAK_SHAVING_KEYS}
                    if peak_scope_for_restore is None or \
                            peak_scope_for_restore.kind != "peak_shaving_thresholds":
                        missing_scopes.append(
                            "0x1130/4 Peak Shaving thresholds scope")
                    elif not peak_shaving_values_in_manufacturer_range(
                            original_peak):
                        invalid_original.append(
                            "captured original Peak Shaving thresholds are "
                            "outside manufacturer-safe 100..65535 W; exact "
                            "restoration is not established (classification C)")
                    else:
                        ok, reason = \
                            peak_scope_for_restore.validate_peak_shaving_scope_values(
                                original_peak)
                        if not ok:
                            invalid_original.append(
                                "captured original Peak Shaving thresholds "
                                f"outside authorized bounds: {reason}")
                    # Ordered after any mode restoration step above.
                    steps_plan.append({
                        "kind": "peak_shaving_thresholds",
                        "register_address": PEAK_SHAVING_ADDRESS,
                        "register_width": PEAK_SHAVING_WIDTH,
                        "parameter": "peak_shaving_thresholds",
                        "proposed_value": original_peak,
                        "current_value": {
                            field: current_verified.get(field)
                            for field in PEAK_SHAVING_KEYS},
                        "ordered_after_mode_restore": True,
                    })
                remote_changed = any(
                    current_verified.get(field) != original.get(field)
                    for field in REMOTE_POWER_KEYS)
                if remote_changed:
                    remote_scope = authorization.scope_for(
                        REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH)
                    original_remote = {
                        field: original.get(field) for field in REMOTE_POWER_KEYS}
                    if remote_scope is None or \
                            remote_scope.kind != "remote_power_block":
                        missing_scopes.append("0x1105/5 remote power block scope")
                    else:
                        ok, reason = remote_scope.validate_remote_power_values(
                            original_remote)
                        if not ok:
                            invalid_original.append(
                                f"captured original remote power block outside authorized bounds: {reason}")
                    steps_plan.insert(0, {
                        "kind": "remote_power_block",
                        "register_address": REMOTE_POWER_BLOCK_ADDRESS,
                        "register_width": REMOTE_POWER_BLOCK_WIDTH,
                        "parameter": "remote_power_block",
                        "proposed_value": original_remote,
                        "current_value": {
                            field: current_verified.get(field)
                            for field in REMOTE_POWER_KEYS},
                    })
                feed_in_changed = any(
                    current_verified.get(field) != original.get(field)
                    for field in FEED_IN_LIMIT_KEYS)
                if feed_in_changed:
                    feed_in_scope_for_restore = authorization.scope_for(
                        FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH)
                    original_feed_in = {
                        field: original.get(field)
                        for field in FEED_IN_LIMIT_FIELDS}
                    if feed_in_scope_for_restore is None or \
                            feed_in_scope_for_restore.kind != "feed_in_limit":
                        missing_scopes.append("0x1023/2 feed-in limit scope")
                    else:
                        ok, reason = \
                            feed_in_scope_for_restore.validate_feed_in_limit_values(
                                original_feed_in)
                        if not ok:
                            invalid_original.append(
                                "captured original feed-in limit block outside "
                                f"authorized bounds: {reason}")
                    feed_in_step = {
                        "kind": "feed_in_limit",
                        "register_address": FEED_IN_LIMIT_ADDRESS,
                        "register_width": FEED_IN_LIMIT_WIDTH,
                        "parameter": "feed_in_limit_block",
                        "proposed_value": original_feed_in,
                        "current_value": {
                            field: current_verified.get(field)
                            for field in FEED_IN_LIMIT_FIELDS},
                    }
                    insert_at = 1 if remote_changed else 0
                    steps_plan.insert(insert_at, feed_in_step)
                remote_on_off_changed = (
                    current_verified.get(REMOTE_ON_OFF_FIELD) !=
                    original.get(REMOTE_ON_OFF_FIELD))
                if remote_on_off_changed:
                    remote_on_off_scope_for_restore = authorization.scope_for(
                        REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH)
                    original_remote_on_off = original.get(REMOTE_ON_OFF_FIELD)
                    if remote_on_off_scope_for_restore is None or \
                            remote_on_off_scope_for_restore.kind != "remote_on_off":
                        missing_scopes.append("0x1104/1 remote on/off scope")
                    elif not validate_remote_on_off_value(
                            original_remote_on_off)[0] or \
                            not remote_on_off_scope_for_restore.validate_words(
                                [original_remote_on_off]):
                        invalid_original.append(
                            "captured original remote on/off value is invalid")
                    remote_on_off_step = {
                        "kind": "remote_on_off",
                        "register_address": REMOTE_ON_OFF_ADDRESS,
                        "register_width": REMOTE_ON_OFF_WIDTH,
                        "parameter": REMOTE_ON_OFF_FIELD,
                        "proposed_value": original_remote_on_off,
                        "current_value": current_verified.get(
                            REMOTE_ON_OFF_FIELD),
                    }
                    insert_at = ((1 if remote_changed else 0) +
                                 (1 if feed_in_changed else 0))
                    steps_plan.insert(insert_at, remote_on_off_step)

                if not steps_plan:
                    if peak_retained_class_b:
                        persistent_payload = {
                            "classification": (
                                session.get("peak_restoration_classification") or
                                "B_persistent_threshold_change_accepted_mode_only_restore"),
                            "persistent_configuration_accepted": True,
                            "decision_reference": session.get(
                                "peak_shaving_decision_reference"),
                            "mode_restoration_performed": False,
                            "original_mode_verified": True,
                            "original_thresholds": dict(peak_original_snapshot),
                            "retained_thresholds": dict(peak_current_snapshot),
                            "threshold_restoration_performed": False,
                            "threshold_write_issued": False,
                            "persistent_configuration_distinct_from_experimental_commands": True,
                        }
                        outcome = {
                            "request_status": "success",
                            "error_category": None,
                            "status": ("ORIGINAL_MODE_VERIFIED_PERSISTENT_THRESHOLDS_RETAINED"
                                       if not reconciliation.get("attempted") else
                                       "ORIGINAL_MODE_VERIFIED_PERSISTENT_THRESHOLDS_RETAINED_RECONCILED"),
                            "requested_at": iso_now(),
                            "executed": False,
                            "applied": False,
                            "physical_transmission": False,
                            "physical_write_authorized": True,
                            "command_category": "configuration_restoration",
                            "restoration_plan": plan,
                            "restoration_verified": True,
                            "restoration_destination": (
                                _session_restoration_destination(session)),
                            "result_classification": (
                                "persistent_configuration_retained_mode_already_original"),
                            "restoration_scope": (
                                "original_operating_mode_only_persistent_thresholds_retained"),
                            "persistent_thresholds_retained": True,
                            "retained_threshold_values": dict(peak_current_snapshot),
                            "original_threshold_values": dict(peak_original_snapshot),
                            "persistent_threshold_configuration": persistent_payload,
                            "steps": [],
                            "current_verified_values": dict(current_verified),
                            "original_values": dict(original),
                            "recovery_wait_s": recovery_wait_s,
                            "uncertain_write_reconciliation": reconciliation,
                            "message": (
                                "Original operating mode already matches captured "
                                "original; configured persistent Peak Shaving "
                                "thresholds are intentionally retained under "
                                "accepted classification B and no physical write "
                                "was required."),
                            "no_automatic_retry": True,
                        }
                        with self._lock:
                            session["last_restore"] = outcome
                        self._record_event(session, "interactive_control_restore_requested", {
                            "status": outcome["status"],
                            "executed": False,
                            "result_classification": outcome.get(
                                "result_classification"),
                            "physical_transmission": False,
                            "restoration_scope": outcome["restoration_scope"],
                            "persistent_thresholds_retained": True,
                            "retained_threshold_values": dict(peak_current_snapshot),
                            "original_threshold_values": dict(peak_original_snapshot),
                            "persistent_threshold_configuration": persistent_payload,
                            "summary": ("Persistent Peak Shaving thresholds "
                                        "retained; original operating mode "
                                        "already verified; no write transmitted"),
                            "display_label": "Persistent thresholds retained",
                        })
                        self._physical_audit_event(
                            session, "persistent_peak_shaving_thresholds_retained", {
                                **persistent_payload,
                                "restoration_verified": True,
                                "physical_transmission": False,
                                "summary": ("Classification B restoration: "
                                            "original mode verified and "
                                            "persistent thresholds retained"),
                                "display_label": "Persistent thresholds retained",
                                "execution_classification":
                                    COMMAND_EXECUTION_CLASSIFICATION,
                            })
                        return {**outcome, "state": self.state(device_id)}
                    outcome = {
                        "request_status": "success",
                        "error_category": None,
                        "status": "ALREADY_ORIGINAL_NO_WRITE",
                        "requested_at": iso_now(),
                        "executed": False,
                        "applied": False,
                        "physical_transmission": False,
                        "physical_write_authorized": True,
                        "command_category": "configuration_restoration",
                        "restoration_plan": plan,
                        "restoration_verified": True,
                        "restoration_destination": (
                            _session_restoration_destination(session)),
                        "restoration_scope": (
                            "self_use_mode_only" if mode_only_destination
                            else "captured_original"),
                        "result_classification": "already_original_no_write",
                        "steps": [],
                        "current_verified_values": dict(current_verified),
                        "original_values": dict(original),
                        "recovery_wait_s": recovery_wait_s,
                        "uncertain_write_reconciliation": reconciliation,
                        "message": (
                            "Fresh readback reconciled the uncertain physical write; "
                            "configuration matches captured original. No write needed."
                            if reconciliation.get("attempted") else
                            ("Current verified operating mode already equals "
                             "destination Self-use (0) mode-only. No write needed."
                             if mode_only_destination else
                             "Current verified configuration already equals captured original.")),
                        "no_automatic_retry": True,
                    }
                    with self._lock:
                        session["last_restore"] = outcome
                    self._record_event(session, "interactive_control_restore_requested", {
                        "status": outcome["status"],
                        "executed": False,
                        "result_classification": outcome.get(
                            "result_classification"),
                        "physical_transmission": False,
                        "summary": "Restore: already original; no write transmitted",
                        "display_label": "Already original",
                    })
                    return {**outcome, "state": self.state(device_id)}

                if missing_scopes or invalid_original:
                    blockers = []
                    if missing_scopes:
                        blockers.append({
                            "code": "physical_authorization_scope_mismatch",
                            "detail": "Restoration requires authorized scopes: " +
                                      ", ".join(missing_scopes)})
                    for detail in invalid_original:
                        blockers.append({
                            "code": "captured_original_restoration_value_invalid",
                            "detail": detail})
                    outcome = {
                        "request_status": "failure",
                        "error_category": "physical_execution_restricted",
                        "status": "REFUSED_PRECONDITIONS_NOT_SATISFIED",
                        "requested_at": iso_now(),
                        "executed": False,
                        "applied": False,
                        "physical_transmission": False,
                        "physical_write_authorized": False,
                        "command_category": "configuration_restoration",
                        "restoration_plan": plan,
                        "restoration_steps": steps_plan,
                        "blockers": blockers,
                        "message": "No restoration write was transmitted.",
                        "no_automatic_retry": True,
                    }
                    with self._lock:
                        session["last_restore"] = outcome
                    self._record_event(session, "interactive_control_restore_requested", {
                        "status": outcome["status"],
                        "executed": False,
                        "physical_transmission": False,
                        "blocker_codes": [item["code"] for item in blockers],
                        "summary": "Physical restore refused before transmission",
                        "display_label": "Physical restore refused",
                        "physical_transmission": False,
                    })
                    return {**outcome, "state": self.state(device_id)}

                step_outcomes = []
                completed_steps = []
                for index, step in enumerate(steps_plan, 1):
                    progress.stage("Preparing restoration", step=index,
                                   steps=len(steps_plan), kind=step["kind"])
                    register = step["register_address"]
                    width = step["register_width"]
                    if step["kind"] == "passive_schedule":
                        proposed_value = dict(step["proposed_value"])
                        current_value = dict(step["current_value"])
                        step_fields = (PASSIVE_EXTENDED_FIELDS
                                       if width == PASSIVE_EXTENDED_REGISTER_WIDTH
                                       else PASSIVE_SCHEDULE_FIELDS)
                        changes = {field: {"original": current_value.get(field),
                                           "proposed": proposed_value.get(field)}
                                   for field in step_fields
                                   if current_value.get(field) != proposed_value.get(field)}
                    elif step["kind"] == "remote_power_block":
                        proposed_value = dict(step["proposed_value"])
                        current_value = dict(step["current_value"])
                        changes = {field: {"original": current_value.get(field),
                                           "proposed": proposed_value.get(field)}
                                   for field in REMOTE_POWER_KEYS
                                   if current_value.get(field) != proposed_value.get(field)}
                    elif step["kind"] == "feed_in_limit":
                        proposed_value = dict(step["proposed_value"])
                        current_value = dict(step["current_value"])
                        changes = {field: {"original": current_value.get(field),
                                           "proposed": proposed_value.get(field)}
                                   for field in FEED_IN_LIMIT_FIELDS
                                   if current_value.get(field) != proposed_value.get(field)}
                    elif step["kind"] == "remote_on_off":
                        proposed_value = step["proposed_value"]
                        current_value = step["current_value"]
                        changes = {REMOTE_ON_OFF_FIELD: {
                            "original": current_value,
                            "proposed": proposed_value}}
                    elif step["kind"] == "peak_shaving_thresholds":
                        proposed_value = dict(step["proposed_value"])
                        current_value = dict(step["current_value"])
                        changes = {field: {
                            "original": current_value.get(field),
                            "proposed": proposed_value.get(field)}
                            for field in PEAK_SHAVING_KEYS
                            if current_value.get(field) != proposed_value.get(field)}
                    else:
                        proposed_value = step["proposed_value"]
                        current_value = step["current_value"]
                        parameter = step["parameter"]
                        changes = {parameter: {
                            "original": current_verified.get(parameter),
                            "proposed": proposed_value}}
                    step_execute_started = time.perf_counter()
                    step_outcome = self._execute_physical_command(
                        device, session, authorization,
                        proposed_value=proposed_value,
                        action="restore", changes=changes, review=None,
                        register_address=register,
                        register_width=width,
                        recovery_wait_s=recovery_wait_s,
                        review_timing_s=None,
                        request_preparation_s=(
                            step_execute_started - restore_started))
                    step_outcomes.append({
                        "kind": step["kind"],
                        "register_address": register,
                        "register_width": width,
                        "temporary_restoration_prerequisite": bool(
                            step.get("temporary_restoration_prerequisite")),
                        "status": step_outcome.get("status"),
                        "request_status": step_outcome.get("request_status"),
                        "executed": step_outcome.get("executed"),
                        "applied": step_outcome.get("applied"),
                        "physical_transmission": step_outcome.get(
                            "physical_transmission"),
                        "write_acknowledged": step_outcome.get("write_acknowledged"),
                        "error_category": step_outcome.get("error_category"),
                        "result_classification": step_outcome.get(
                            "result_classification"),
                        "verification_record": step_outcome.get(
                            "verification_record"),
                        "message": step_outcome.get("message"),
                        "readback": step_outcome.get("readback"),
                        "pre_write_readback": step_outcome.get("pre_write_readback"),
                        "command": step_outcome.get("command"),
                        "preflight": step_outcome.get("preflight"),
                        "transmission_result": step_outcome.get("transmission_result"),
                        "blockers": step_outcome.get("blockers") or [],
                        "recovery_wait": step_outcome.get("recovery_wait"),
                        "timing": step_outcome.get("timing"),
                        "telemetry_refresh": step_outcome.get("telemetry_refresh"),
                        "new_cycle_observed_after_write": step_outcome.get(
                            "new_cycle_observed_after_write"),
                    })
                    if step_outcome.get("request_status") != "success":
                        # Stop on the first refused/failed/uncertain step; no blind retry.
                        outcome = dict(step_outcome)
                        outcome["restoration_plan"] = plan
                        outcome["restoration_steps"] = step_outcomes
                        outcome["completed_steps"] = completed_steps
                        outcome["partial_restore"] = bool(completed_steps)
                        outcome["restoration_verified"] = False
                        if reconciliation.get("attempted"):
                            outcome["uncertain_write_reconciliation"] = reconciliation
                        with self._lock:
                            outcome["current_verified_values"] = dict(
                                session.get("current_verified") or original)
                            session["last_restore"] = outcome
                            snapshot_integrity_sha256 = session.get(
                                "snapshot_integrity_sha256")
                        self._record_event(session, "interactive_control_restore_requested", {
                            "status": outcome.get("status"),
                            "executed": bool(outcome.get("executed")),
                            "error_category": outcome.get("error_category"),
                            "snapshot_integrity_sha256": snapshot_integrity_sha256,
                            "command_category": "configuration_restoration",
                            "blocker_codes": [item.get("code") for item in
                                              outcome.get("blockers") or []
                                              if isinstance(item, Mapping)],
                            "step_statuses": [
                                {"kind": item["kind"], "status": item["status"],
                                 "result_classification": item.get(
                                     "result_classification")}
                                for item in step_outcomes],
                            "result_classification": outcome.get(
                                "result_classification"),
                            "timing": outcome.get("timing"),
                            "summary": (f"Physical restore {outcome.get('status')} "
                                        f"(step {len(step_outcomes)}/{len(steps_plan)}); "
                                        f"physical_transmission={bool(outcome.get('physical_transmission'))}"),
                            "display_label": ("Physical restore refused/failed"
                                              if not outcome.get("executed") else
                                              "Physical restore partial/failed"),
                            "physical_transmission": False,
                        })
                        self._physical_audit_event(
                            session, "physical_restoration_sequence_failed", {
                                "status": outcome.get("status"),
                                "error_category": outcome.get("error_category"),
                                "result_classification": outcome.get(
                                    "result_classification"),
                                "restoration_verified": False,
                                "partial_restore": bool(completed_steps),
                                "completed_steps": completed_steps,
                                "restoration_steps": step_outcomes,
                                "timing": outcome.get("timing"),
                                "uncertain_write_reconciliation":
                                    reconciliation if reconciliation.get(
                                        "attempted") else None,
                                "summary": ("Physical restoration sequence "
                                            "stopped without automatic retry"),
                                "display_label": "Physical restoration failed/partial",
                                "physical_transmission": bool(
                                    outcome.get("physical_transmission")),
                                "execution_classification":
                                    COMMAND_EXECUTION_CLASSIFICATION,
                            })
                        return {**outcome, "state": self.state(device_id)}
                    # Update current verified state for completed restoration step,
                    # including ALREADY_ORIGINAL_NO_WRITE where device already matches.
                    with self._lock:
                        updated = dict(session.get("current_verified") or original)
                        if step["kind"] == "passive_schedule":
                            step_fields = (
                                PASSIVE_EXTENDED_FIELDS
                                if width == PASSIVE_EXTENDED_REGISTER_WIDTH
                                else PASSIVE_SCHEDULE_FIELDS)
                            for field in step_fields:
                                updated[field] = step["proposed_value"][field]
                        elif step["kind"] == "remote_power_block":
                            for field in REMOTE_POWER_KEYS:
                                updated[field] = step["proposed_value"][field]
                        elif step["kind"] == "feed_in_limit":
                            for field in FEED_IN_LIMIT_KEYS:
                                updated[field] = step["proposed_value"][field]
                        elif step["kind"] == "remote_on_off":
                            updated[REMOTE_ON_OFF_FIELD] = \
                                step["proposed_value"]
                        elif step["kind"] == "peak_shaving_thresholds":
                            for field in PEAK_SHAVING_KEYS:
                                updated[field] = step["proposed_value"][field]
                        else:
                            updated[step["parameter"]] = step["proposed_value"]
                        _archive_breach_tracking(
                            session, "configuration restoration step")
                        session["current_verified"] = updated
                        session["current_verified_at"] = iso_now()
                        session["research_breach_tracking"] = {}
                    completed_steps.append({
                        "kind": step["kind"],
                        "register_address": register,
                        "status": step_outcome.get("status"),
                        "readback": step_outcome.get("readback"),
                        "physical_transmission": step_outcome.get(
                            "physical_transmission"),
                    })

                # All steps succeeded: use the last step outcome as the top-level
                # result while attaching full ordered restoration evidence.
                outcome = dict(step_outcome)
                outcome["restoration_plan"] = plan
                outcome["restoration_steps"] = step_outcomes
                outcome["completed_steps"] = completed_steps
                outcome["partial_restore"] = False
                outcome["restoration_verified"] = True
                outcome["restored_original_values"] = dict(original)
                outcome["original_values"] = dict(original)
                outcome["restoration_destination"] = (
                    _session_restoration_destination(session))
                if mode_only_destination:
                    outcome["restoration_scope"] = "self_use_mode_only"
                    outcome["destination_values"] = {
                        "energy_storage_mode": 0}
                    outcome["schedule_restoration_performed"] = False
                    outcome["timeout_restoration_performed"] = False
                persistent_payload = None
                if peak_retained_class_b:
                    persistent_payload = {
                        "classification": (
                            session.get("peak_restoration_classification") or
                            "B_persistent_threshold_change_accepted_mode_only_restore"),
                        "persistent_configuration_accepted": True,
                        "decision_reference": session.get(
                            "peak_shaving_decision_reference"),
                        "mode_restoration_performed": any(
                            item.get("kind") == "operating_mode" and
                            item.get("executed") is True
                            for item in step_outcomes),
                        "original_mode_verified": True,
                        "original_thresholds": dict(peak_original_snapshot),
                        "retained_thresholds": dict(peak_current_snapshot),
                        "threshold_restoration_performed": False,
                        "threshold_write_issued": False,
                        "persistent_configuration_distinct_from_experimental_commands": True,
                    }
                    outcome.update({
                        "restoration_scope": (
                            "original_operating_mode_only_persistent_thresholds_retained"),
                        "persistent_thresholds_retained": True,
                        "retained_threshold_values": dict(peak_current_snapshot),
                        "original_threshold_values": dict(peak_original_snapshot),
                        "persistent_threshold_configuration": persistent_payload,
                    })
                if reconciliation.get("attempted"):
                    outcome["uncertain_write_reconciliation"] = reconciliation
                with self._lock:
                    outcome["current_verified_values"] = dict(
                        session.get("current_verified") or original)
                    snapshot_integrity_sha256 = session.get(
                        "snapshot_integrity_sha256")
                outcome["recovery_wait_s"] = recovery_wait_s
                outcome["physical_transmission"] = any(
                    bool(item.get("physical_transmission")) for item in step_outcomes)
                outcome["executed"] = any(bool(item.get("executed"))
                                          for item in step_outcomes)
                outcome["applied"] = True
                outcome["status"] = (
                    "PHYSICAL_RESTORATION_ACKNOWLEDGED_AND_READBACK_VERIFIED"
                    if any(item.get("executed") for item in step_outcomes) else
                    "ALREADY_ORIGINAL_NO_WRITE")
                if not any(item.get("executed") for item in step_outcomes):
                    outcome["result_classification"] = "already_original_no_write"
                outcome["message"] = (
                    f"Ordered restoration sequence verified ({len(step_outcomes)} step(s)): " +
                    ("Self-use (0) mode-only destination restored with mode "
                     "readback verification; Gdes/Blo/Bup and timeout/action "
                     "were not written."
                     if mode_only_destination else
                     "original operating mode restored with readback verification; "
                     "configured persistent Peak Shaving thresholds retained under "
                     "accepted classification B with original values preserved in audit history."
                     if peak_retained_class_b else
                     "exact original remote-power/scheduling/mode words restored with "
                     "readback verification."))
                with self._lock:
                    session["last_restore"] = outcome
                self._record_event(session, "interactive_control_restore_requested", {
                    "status": outcome.get("status"),
                    "executed": bool(outcome.get("executed")),
                    "error_category": outcome.get("error_category"),
                    "snapshot_integrity_sha256": snapshot_integrity_sha256,
                    "command_category": "configuration_restoration",
                    "blocker_codes": [],
                    "step_statuses": [
                        {"kind": item["kind"], "status": item["status"],
                         "result_classification": item.get(
                             "result_classification")}
                        for item in step_outcomes],
                    "result_classification": outcome.get(
                        "result_classification"),
                    "timing": outcome.get("timing"),
                    "recovery_wait_s": recovery_wait_s,
                    "restoration_scope": outcome.get("restoration_scope"),
                    "persistent_thresholds_retained": bool(
                        outcome.get("persistent_thresholds_retained")),
                    "retained_threshold_values": outcome.get(
                        "retained_threshold_values"),
                    "persistent_threshold_configuration": outcome.get(
                        "persistent_threshold_configuration"),
                    "summary": (f"Physical restore {outcome.get('status')}; "
                                f"physical_transmission={bool(outcome.get('physical_transmission'))}"),
                    "display_label": (
                        "Self-use (0) mode-only verified"
                        if outcome.get("restoration_scope") ==
                        "self_use_mode_only" else
                        "Original mode restored · thresholds retained"
                        if outcome.get("persistent_thresholds_retained") else
                        "Physical restore verified"
                        if outcome.get("executed") else
                        "Already original"),
                    "physical_transmission": False,
                })
                if persistent_payload is not None:
                    self._physical_audit_event(
                        session, "persistent_peak_shaving_thresholds_retained", {
                            **persistent_payload,
                            "restoration_verified": True,
                            "physical_transmission": bool(
                                outcome.get("physical_transmission")),
                            "summary": ("Classification B restoration: original "
                                        "operating mode restored and configured "
                                        "persistent thresholds retained"),
                            "display_label": "Persistent thresholds retained",
                            "execution_classification":
                                COMMAND_EXECUTION_CLASSIFICATION,
                        })
                self._physical_audit_event(
                    session, "physical_restoration_sequence_completed", {
                        "status": outcome.get("status"),
                        "result_classification": outcome.get(
                            "result_classification"),
                        "restoration_verified": True,
                        "restoration_plan": plan,
                        "restoration_steps": step_outcomes,
                        "completed_steps": completed_steps,
                        "restored_original_values": dict(original),
                        "current_verified_values": outcome.get(
                            "current_verified_values"),
                        "timing": outcome.get("timing"),
                        "uncertain_write_reconciliation":
                            reconciliation if reconciliation.get(
                                "attempted") else None,
                        "summary": (
                            "Self-use (0) mode-only destination restored and "
                            "verified with mode readback"
                            if mode_only_destination else
                            "Exact captured original configuration "
                            "restored and verified"),
                        "display_label": (
                            "Self-use (0) mode-only verified"
                            if mode_only_destination else
                            "Physical restoration verified"),
                        "restoration_destination": (
                            _session_restoration_destination(session)),
                        "physical_transmission": bool(
                            outcome.get("physical_transmission")),
                        "execution_classification":
                            COMMAND_EXECUTION_CLASSIFICATION,
                    })
                return {**outcome, "state": self.state(device_id)}

            result = {
                "request_status": "failure",
                "error_category": "physical_execution_restricted",
                "status": "PREPARED_RESTORATION_NOT_EXECUTED",
                "requested_at": iso_now(),
                "executed": False,
                "physical_transmission": False,
                "physical_write_authorized": False,
                "command_category": "configuration_restoration",
                "command_readiness": command_readiness,
                "applicable_blocker_codes": restoration_codes,
                "restoration_plan": plan,
                "blockers": restoration_blockers,
                "message": ("Restoration plan prepared from captured original configuration; "
                            "no physical write was transmitted. Exact command-specific "
                            "restoration blockers are listed."),
            }
            with self._lock:
                session["last_restore"] = result
                snapshot_integrity_sha256 = session.get("snapshot_integrity_sha256")
                ac_snapshot_sha256 = session.get(
                    "ac_power_regulation_snapshot_sha256")
            self._record_event(session, "interactive_control_restore_requested", {
                "status": result["status"],
                "executed": False,
                "physical_transmission": False,
                "snapshot_integrity_sha256": snapshot_integrity_sha256,
                "ac_power_regulation_snapshot_sha256": ac_snapshot_sha256,
                "command_category": "configuration_restoration",
                "command_readiness": command_readiness,
                "blocker_codes": restoration_codes,
                "summary": "Original configuration restoration plan prepared (not executed)",
                "display_label": "Restore preview",
                "physical_transmission": False,
            })
        return {**result, "state": self.state(device_id)}

    def update_research_envelope(self, device_id: str,
                                 body: Mapping[str, Any] | None = None
                                 ) -> dict[str, Any]:
        """Update bounded experimental grid-import criteria inside a session."""
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal(
                    "update_research_envelope")
            error = None
            with self._lock:
                try:
                    device, session = self._require_session(device_id)
                except ValueError as exc:
                    error = exc
            if error is not None:
                return {"request_status": "failure",
                        "error_category": "session_or_control_error",
                        "error_message": str(error), "state": self.state(device_id)}
            body = body if isinstance(body, Mapping) else {}
            if "experimental_policy" in body:
                return {"request_status": "failure",
                        "error_category": "experimental_policy_fixed",
                        "error_message": (
                            "The experimental policy is fixed when the "
                            "authorization and session are created; finish the "
                            "session before selecting a different policy."),
                        "state": self.state(device_id)}
            allowed = set(RESEARCH_GRID_IMPORT_CRITERIA) | {"recapture_baseline", "note"}
            unknown = sorted(set(body) - allowed)
            if unknown:
                return {"request_status": "failure", "error_category": "invalid_request",
                        "error_message": "Unknown research criterion field(s): " +
                                         ", ".join(unknown),
                        "state": self.state(device_id)}
            with self._lock:
                envelope = _ensure_research_envelope(session)
                before = dict(envelope)
            updates = {}
            for name, spec in RESEARCH_GRID_IMPORT_CRITERIA.items():
                if name not in body:
                    continue
                raw = body[name]
                if isinstance(raw, bool) or not isinstance(raw, (int, float)) or \
                        not math.isfinite(float(raw)):
                    return {"request_status": "failure", "error_category": "invalid_request",
                            "error_message": f"{name} must be a finite number",
                            "state": self.state(device_id)}
                value = float(raw)
                if not spec["min"] <= value <= spec["max"]:
                    return {"request_status": "failure", "error_category": "invalid_request",
                            "error_message": f"{name} must be within "
                                             f"{spec['min']:g}..{spec['max']:g} "
                                             f"{spec['unit']}",
                            "state": self.state(device_id)}
                updates[name] = value
            recapture = body.get("recapture_baseline", False)
            if recapture is not False and recapture is not True:
                return {"request_status": "failure", "error_category": "invalid_request",
                        "error_message": "recapture_baseline must be boolean",
                        "state": self.state(device_id)}
            if recapture:
                live = _live_payload(self.runtime, device)
                values = _research_values_from_live(live)
                captured_dt = parse_timestamp(live.get("timestamp")) or \
                    datetime.now(timezone.utc)
                captured_at = captured_dt.isoformat()
                with self._lock:
                    active_samples = (
                        session.get("research_window_samples") or []
                        if _research_observation_active(session) else
                        session.get("research_baseline_samples") or [])
                    recent = []
                    for sample in reversed(active_samples):
                        sample_ts = parse_timestamp(sample.get("at"))
                        if sample_ts is None:
                            continue
                        if captured_dt.timestamp() - sample_ts.timestamp() > 10.0:
                            continue
                        recent.append(sample)
                    recent.reverse()
                # Average the recent stored interval when available; a single
                # fresh live sample is used only when no interval exists yet.
                totals = []
                phase_values: list[list[float]] = [[], [], []]
                for sample in recent:
                    sample_values = sample.get("values") or {}
                    sample_total = _finite_number_or_none(
                        sample_values.get("pcc_total_w"))
                    sample_phases = [
                        _finite_number_or_none(sample_values.get(key))
                        for key in ("pcc_l1_active_power_w",
                                    "pcc_l2_active_power_w",
                                    "pcc_l3_active_power_w")]
                    if sample_total is not None:
                        totals.append(max(0.0, sample_total))
                    for index, value in enumerate(sample_phases):
                        if value is not None:
                            phase_values[index].append(max(0.0, value))
                if totals:
                    total = sum(totals) / len(totals)
                    phases = [sum(items) / len(items) if items else None
                              for items in phase_values]
                    baseline_start = recent[0].get("at")
                    baseline_end = recent[-1].get("at")
                    baseline_duration = 0.0
                    start_ts = parse_timestamp(baseline_start)
                    end_ts = parse_timestamp(baseline_end)
                    if start_ts is not None and end_ts is not None:
                        baseline_duration = max(
                            0.0, (end_ts - start_ts).total_seconds())
                    sample_count = len(recent)
                else:
                    total = _finite_number_or_none(values.get("pcc_total_w"))
                    phases = [_finite_number_or_none(values.get(key)) for key in (
                        "pcc_l1_active_power_w", "pcc_l2_active_power_w",
                        "pcc_l3_active_power_w")]
                    baseline_start = baseline_end = captured_at
                    baseline_duration = 0.0
                    sample_count = 1
                if total is None or any(value is None for value in phases):
                    return {"request_status": "failure",
                            "error_category": "baseline_unavailable",
                            "error_message": "Current PCC baseline measurements are unavailable",
                            "state": self.state(device_id)}
                updates["baseline_total_import_w"] = round(max(0.0, total), 3)
                updates["baseline_phase_import_w"] = [
                    round(max(0.0, value), 3) for value in phases]
                updates["baseline_captured_at"] = captured_at
                updates["baseline_window_started_at"] = baseline_start
                updates["baseline_window_ended_at"] = baseline_end
                updates["baseline_window_duration_s"] = round(baseline_duration, 3)
                updates["baseline_sample_count"] = sample_count
            with self._lock:
                archived = _archive_breach_tracking(
                    session,
                    "research baseline recapture or criteria update")
                envelope.update(updates)
                envelope["enabled"] = True
                session["research_breach_tracking"] = {}
                after_snapshot = {key: envelope.get(key) for key in envelope}
                before_snapshot = {key: before.get(key) for key in envelope}
            self._record_event(session, "interactive_control_research_envelope_updated", {
                "before": before_snapshot,
                "after": after_snapshot,
                "updates": updates,
                "experimental_policy": _session_experimental_policy(session),
                "archived_violation_entries": archived,
                "summary": "Experimental grid-import criteria updated inside session envelope",
                "display_label": "Research criteria updated",
                "physical_transmission": False,
            })
        return {"request_status": "success", "envelope": dict(envelope),
                "state": self.state(device_id)}

    def observation_acquisition(self, device_id: str,
                                body: Mapping[str, Any] | None = None
                                ) -> dict[str, Any]:
        """Start/stop bounded sustained on-demand control acquisition (read-only)."""
        try:
            device = self._device(device_id)
        except KeyError:
            return {"request_status": "failure", "error_category": "unknown_device",
                    "read_only": True, "physical_transmission": False}
        control = self._active_acquisition_control(device.id)
        if control is None or not hasattr(control, "start_control_hold"):
            return {
                "request_status": "failure",
                "error_category": "control_acquisition_unavailable",
                "message": "No active acquisition worker/control is available",
                "read_only": True,
                "physical_transmission": False,
            }
        body = body if isinstance(body, Mapping) else {}
        action = body.get("action", "start")
        if action == "stop":
            hold = control.stop_control_hold(body.get("generation"))
            return {
                "request_status": "success",
                "contract": "control_observation_acquisition_v1",
                "read_only": True,
                "physical_transmission": False,
                "device_id": device.id,
                "action": "stop",
                "control_hold": hold,
            }
        if self.is_shutting_down():
            return {
                **self._shutdown_command_refusal("observation_acquisition"),
                "read_only": True,
                "device_id": device.id,
            }
        if action != "start":
            return {"request_status": "failure", "error_category": "invalid_request",
                    "message": "action must be start or stop",
                    "read_only": True, "physical_transmission": False}
        try:
            duration_s = float(body.get("duration_s", 35.0))
        except (TypeError, ValueError):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "message": "duration_s must be numeric",
                    "read_only": True, "physical_transmission": False}
        try:
            hold = control.start_control_hold(
                duration_s,
                force_optional=CONTROL_ACQUISITION_OPTIONAL,
                diagnostics_plans=CONTROL_ACQUISITION_DIAGNOSTICS,
                reason=str(body.get("reason", "observation"))[:120])
        except Exception as exc:
            return {"request_status": "failure", "error_category": "invalid_request",
                    "message": str(exc), "read_only": True,
                    "physical_transmission": False}
        return {
            "request_status": "success",
            "contract": "control_observation_acquisition_v1",
            "read_only": True,
            "physical_transmission": False,
            "device_id": device.id,
            "action": "start",
            "control_hold": hold,
            "requested_optional": list(CONTROL_ACQUISITION_OPTIONAL),
            "requested_diagnostics": list(CONTROL_ACQUISITION_DIAGNOSTICS),
            "note": ("Sustained on-demand control acquisition active for the bounded "
                     "observation period; freshness thresholds, protections and "
                     "normal adaptive resume semantics remain unchanged."),
        }

    def verify_control_preflight(self, device_id: str,
                                 body: Mapping[str, Any] | None = None
                                 ) -> dict[str, Any]:
        """Read-only production verification of on-demand control acquisition.

        Never opens a physical command client and never transmits a write.  For
        each requested iteration it actively asks the existing acquisition
        worker for all control-required telemetry, then evaluates the same
        operating-mode preflight functions used by apply/restore.
        """
        try:
            device = self._device(device_id)
        except KeyError:
            return {"request_status": "failure", "error_category": "unknown_device",
                    "message": "Unknown device", "physical_transmission": False}
        if self.is_shutting_down():
            return {
                **self._shutdown_command_refusal("verify_control_preflight"),
                "device_id": device.id,
                "read_only": True,
            }
        body = body if isinstance(body, Mapping) else {}
        try:
            iterations = int(body.get("iterations", 20))
            restoration_iterations = int(body.get("restoration_iterations", 3))
            wait_s = float(body.get("refresh_wait_s", self.physical_refresh_wait_s))
        except (TypeError, ValueError):
            return {"request_status": "failure", "error_category": "invalid_request",
                    "message": "iterations/restoration_iterations/refresh_wait_s must be numeric",
                    "physical_transmission": False}
        iterations = max(1, min(iterations, 50))
        restoration_iterations = max(0, min(restoration_iterations, 20))
        wait_s = max(0.5, min(wait_s, MAX_RECOVERY_WAIT_S))
        control = self._active_acquisition_control(device.id)
        if control is None:
            return {
                "request_status": "failure",
                "error_category": "control_acquisition_unavailable",
                "message": ("No active acquisition worker/control is available; "
                            "cannot request fresh control telemetry"),
                "physical_transmission": False,
                "read_only": True,
            }

        mode_spec = COMMAND_PREFLIGHT_ACQUISITION[
            OPERATING_MODE_REGISTER_ADDRESS]

        def evaluate_once(kind: str, *, action: str, original: int,
                          proposed: int, current_value: int) -> dict[str, Any]:
            started = time.monotonic()
            if shared(device):
                acquisition = {
                    "requested": False,
                    "reason": f"shared_snapshot_owner_publication:{kind}",
                    "completed": True,
                    "timed_out": False,
                    "requested_optional": [],
                    "requested_diagnostics": [],
                    "waited_s": 0.0,
                    "pending_optional": [],
                    "pending_diagnostics": [],
                    "note": ("Shared-snapshot owner publication supplies "
                             "fresh telemetry without Viewer worker "
                             "on-demand reads."),
                }
            else:
                acquisition = self._request_control_acquisition(
                    control, reason=f"verify:{kind}", wait_s=wait_s,
                    diagnostics_plans=tuple(mode_spec["diagnostics_plans"]),
                    diagnostic_blocks=dict(mode_spec["diagnostic_blocks"]))
            with self._lock:
                active_session = self._sessions.get(device.id)
            frame = self._fresh_frame_for_physical(device)
            self._apply_session_mode_evidence(frame, active_session)
            evidence = read_persisted_control_evidence(
                self.runtime.queries.path, device.id)
            evidence = overlay(evidence, frame)
            changes = {"energy_storage_mode": {
                "original": current_value, "proposed": proposed}}
            preflight = evaluate_operating_mode_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                authorization=None, original_value=original,
                proposed_value=proposed, changes=changes,
                current_value=current_value, action=action,
                allowed_mode_values=device_operating_mode_allowed_values(device))
            freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
                frame, reference_time=frame.reference_time)
            measurements = {}
            for name in preflight.get("required_measurements") or ():
                evaluation = freshness.get(name)
                measurement = frame.measurements.get(name)
                measurements[name] = {
                    "actual_acquisition_timestamp": (
                        evaluation.observed_at if evaluation else
                        (measurement.observed_at if measurement else None)),
                    "age_s_at_preflight": (
                        None if evaluation is None or evaluation.age_s is None
                        else round(float(evaluation.age_s), 3)),
                    "required_freshness_threshold_s": (
                        evaluation.max_age_control_s if evaluation else None),
                    "usable_for_control": bool(
                        evaluation.usable_for_control if evaluation else False),
                    "quality": evaluation.quality if evaluation else (
                        measurement.quality if measurement else "missing"),
                    "classification": (
                        evaluation.classification if evaluation else "unknown"),
                }
            blocker_codes = list(preflight.get("blocker_codes") or [])
            freshness_blockers = [
                code for code in blocker_codes if code in (
                    "required_measurement_not_control_fresh",
                    "passive_schedule_readback_stale")]
            non_authorization_blockers = [
                code for code in blocker_codes
                if code != "physical_authorization_missing"]
            telemetry_fresh = (
                all(item["usable_for_control"]
                    for item in measurements.values()) and
                not freshness_blockers)
            total_duration = time.monotonic() - started
            return {
                "kind": kind,
                "action": action,
                "evaluated_at": iso_now(),
                "frame_reference_time": frame.reference_time,
                "frame_cycle_id": getattr(frame, "cycle_id", None),
                "acquisition_duration_s": acquisition.get("waited_s"),
                "evaluation_duration_s": round(total_duration, 3),
                "control_acquisition": acquisition,
                "required_measurements": measurements,
                "telemetry_fresh": telemetry_fresh,
                "freshness_blocker_codes": freshness_blockers,
                "preflight_status": preflight.get("status"),
                "preflight_ready": bool(preflight.get("ready")),
                "preflight_blocker_codes": blocker_codes,
                "preflight_non_authorization_blockers": non_authorization_blockers,
                "preflight_authorization_note": (
                    "Read-only verification supplies no physical write "
                    "authorization; physical_authorization_missing is expected."),
            }

        results = []
        for index in range(iterations):
            item = evaluate_once(
                f"mode_apply_{index + 1}", action="apply",
                original=0, proposed=3, current_value=0)
            results.append(item)
        restoration_results = []
        for index in range(restoration_iterations):
            item = evaluate_once(
                f"mode_restore_{index + 1}", action="restore",
                original=0, proposed=0, current_value=3)
            restoration_results.append(item)

        # Confirm the worker returns to normal adaptive acquisition with no
        # lingering on-demand priority request.
        before_cycle = _live_payload(self.runtime, device).get("cycle_id")
        wait_s_normal = max(0.5, min(3.0, float(device.poll_interval) * 2.0))
        deadline = time.monotonic() + wait_s_normal
        after_cycle = before_cycle
        if shared(device):
            pending_after = False
            if hasattr(control, "priority_refresh_pending"):
                pending_after = bool(control.priority_refresh_pending())
            snapshot_after = (control.snapshot()
                              if hasattr(control, "snapshot") else {})
            normal_resumed = bool(
                not pending_after and
                snapshot_after.get("actual") in (None, "online", "resuming"))
        else:
            while time.monotonic() < deadline:
                after_cycle = _live_payload(self.runtime, device).get("cycle_id")
                if after_cycle and after_cycle != before_cycle:
                    break
                time.sleep(0.1)
            pending_after = False
            if hasattr(control, "priority_refresh_pending"):
                pending_after = bool(control.priority_refresh_pending())
            snapshot_after = (control.snapshot()
                              if hasattr(control, "snapshot") else {})
            normal_resumed = bool(
                after_cycle and after_cycle != before_cycle and
                not pending_after and
                snapshot_after.get("actual") in (None, "online", "resuming"))
        all_results = results + restoration_results
        return {
            "request_status": "success",
            "contract": "control_acquisition_preflight_verification_v1",
            "read_only": True,
            "physical_transmission": False,
            "device_id": device.id,
            "iterations": iterations,
            "restoration_iterations": restoration_iterations,
            "all_telemetry_fresh": all(
                item["telemetry_fresh"] for item in all_results),
            "all_preflight_non_authorization_ready": all(
                not item["preflight_non_authorization_blockers"]
                for item in all_results),
            "normal_acquisition_resumed": normal_resumed,
            "normal_acquisition_observation": {
                "cycle_before": before_cycle,
                "cycle_after": after_cycle,
                "priority_refresh_pending_after": pending_after,
                "acquisition_state_after": snapshot_after.get("actual"),
            },
            "results": results,
            "restoration_results": restoration_results,
        }

    def reconcile_restored_session(self, device_id: str) -> dict[str, Any]:
        """Fresh read-only confirmation of every applicable restoration family."""
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal(
                    "reconcile_restored_session")
            with self._lock:
                try:
                    device, session = self._require_session(device_id)
                except ValueError as exc:
                    return {"request_status": "failure",
                            "error_category": "session_or_control_error",
                            "error_message": str(exc)}
                if not session.get("recovery_requires_reconciliation"):
                    return {"request_status": "failure",
                            "error_category": "reconciliation_not_required"}
            control = self._active_acquisition_control(device.id)
            if control is None:
                return {"request_status": "failure",
                        "error_category": "acquisition_unavailable"}
            spec = COMMAND_PREFLIGHT_ACQUISITION[OPERATING_MODE_REGISTER_ADDRESS]
            refresh_plans = list(spec["diagnostics_plans"])
            refresh_blocks = {
                name: list(blocks)
                for name, blocks in (spec.get("diagnostic_blocks") or {}).items()}
            if _session_uses_remote_on_off(session):
                if "remote_on_off" not in refresh_plans:
                    refresh_plans.append("remote_on_off")
            if (_session_uses_peak_shaving_thresholds(session) and
                    not _session_peak_shaving_class_b(session)):
                if "tou_timed_peak" not in refresh_plans:
                    refresh_plans.append("tou_timed_peak")
                refresh_blocks.setdefault("tou_timed_peak", [])
                if "peak_shaving_thresholds" not in refresh_blocks["tou_timed_peak"]:
                    refresh_blocks["tou_timed_peak"].append(
                        "peak_shaving_thresholds")
            progress.stage("Refreshing required measurements")
            if shared(device):
                refreshed = {
                    "requested": False,
                    "reason": "shared_snapshot_owner_publication",
                    "completed": True,
                    "timed_out": False,
                    "requested_optional": [],
                    "requested_diagnostics": [],
                    "waited_s": 0.0,
                    "pending_optional": [],
                    "pending_diagnostics": [],
                    "note": ("Shared-snapshot owner publication supplies "
                             "fresh telemetry without Viewer worker "
                             "on-demand reads."),
                }
            else:
                refreshed = self._request_control_acquisition(
                    control, reason="reconcile:restored_original",
                    diagnostics_plans=tuple(refresh_plans),
                    diagnostic_blocks=refresh_blocks)
            if not refreshed.get("completed"):
                return {"request_status": "failure",
                        "error_category": "physical_readback_refresh_incomplete",
                        "acquisition": refreshed}
            evidence = read_persisted_control_evidence(
                self.runtime.queries.path, device.id)
            if shared(device):
                evidence = overlay(evidence, _viewer_frame(self.runtime, device))
            config = evidence.get("configuration_readback") or {}
            records = _actual_records(evidence)
            ac_records = _ac_records(evidence)
            original = session["original"]
            obligation_at = dict(
                session.get("restoration_obligation_evidence_at") or {})
            observed: dict[str, dict[str, Any]] = {}
            verified_families: list[str] = []
            now_dt = datetime.now(timezone.utc)

            def failure(family, name, *, reason, expected, actual=None,
                        record=None, raw=None, observed_at=None, age=None,
                        raw_expected=None):
                return {
                    "request_status": "failure",
                    "error_category": "physical_original_not_verified",
                    "family": family,
                    "parameter": name,
                    "actual": actual,
                    "expected": expected,
                    "reason": reason,
                    "age_s": age,
                    "observed_at": observed_at,
                    "required_observed_after": obligation_at.get(family),
                    "raw_words_match": (
                        raw == raw_expected if raw_expected is not None else None),
                    "evidence_present": bool(record),
                    "snapshot_sha256": session.get("snapshot_integrity_sha256"),
                    "physical_transmission": False,
                    "no_automatic_retry": True,
                    "message": (
                        "Fresh read-only verification did not prove the "
                        "captured original for this restoration register family; "
                        "restoration remains unresolved."),
                    "state": self.state(device_id),
                }

            def check_record(family, name, record, expected_value,
                             expected_raw, *, actual_value=None):
                if expected_value is None:
                    return failure(family, name, reason="missing_captured_original",
                                   expected=None, record=record)
                if not isinstance(record, Mapping) or not record:
                    return failure(family, name, reason="missing_evidence",
                                   expected=expected_value)
                observed_at = record.get("observed_at")
                parsed_at = parse_timestamp(observed_at)
                age = ((now_dt - parsed_at).total_seconds()
                       if parsed_at is not None else None)
                if parsed_at is None or age is None or age < -1.0 or age > 60.0:
                    return failure(family, name, reason="missing_or_stale_evidence",
                                   expected=expected_value,
                                   record=record,
                                   observed_at=observed_at, age=age)
                required_after = obligation_at.get(family)
                required_dt = (parse_timestamp(required_after)
                               if required_after else None)
                if required_dt is not None and parsed_at < required_dt:
                    return failure(
                        family, name, reason="evidence_predates_audit_attempt",
                        expected=expected_value, record=record,
                        observed_at=observed_at, age=age)
                actual = (_actual_int(record) if actual_value is None
                          else actual_value)
                raw = (record.get("raw_words")
                       if isinstance(record, Mapping) else None)
                if actual != expected_value:
                    return failure(family, name, reason="value_mismatch",
                                   expected=expected_value, actual=actual,
                                   record=record, raw=raw, observed_at=observed_at,
                                   age=age, raw_expected=expected_raw)
                if expected_raw is not None and list(raw or []) != list(expected_raw):
                    return failure(family, name, reason="raw_words_mismatch",
                                   expected=expected_value, actual=actual,
                                   record=record, raw=raw, observed_at=observed_at,
                                   age=age, raw_expected=expected_raw)
                observed[name] = {
                    "value": actual,
                    "observed_at": observed_at,
                    "raw_words": raw,
                    "family": family,
                }
                return None

            mode_only_reconcile = _session_mode_only_self_use(session)
            schedule_fields = (
                PASSIVE_EXTENDED_FIELDS if
                _session_uses_extended_schedule(session)
                else PASSIVE_SCHEDULE_FIELDS)
            extended_schedule = _session_uses_extended_schedule(session)
            schedule_family = ("passive_schedule_extended"
                               if extended_schedule else "passive_schedule")
            if mode_only_reconcile:
                core_names = ("energy_storage_mode",)
            else:
                core_names = ("energy_storage_mode", "timeout_s",
                              "timeout_action", *schedule_fields)
            for name in core_names:
                family = ("operating_mode" if name == "energy_storage_mode"
                          else schedule_family)
                expected_value = (
                    0 if mode_only_reconcile and
                    name == "energy_storage_mode" else original.get(name))
                expected_raw = (
                    [0] if mode_only_reconcile and
                    name == "energy_storage_mode" else
                    session["original_raw_words"].get(name))
                error = check_record(
                    family, name, records.get(name), expected_value,
                    expected_raw)
                if error is not None:
                    return error
            verified_families.append("operating_mode")
            if not mode_only_reconcile:
                verified_families.append(schedule_family)

            remote_expected = _session_original_remote_power(session)
            remote_obligated = bool(
                "remote_power_block" in (
                    session.get("restoration_obligations") or ()) or
                session.get("remote_power_block_used"))
            if remote_expected is not None and remote_obligated:
                remote_actual = remote_power_values_from_config(config)
                for name in REMOTE_POWER_KEYS:
                    record = config.get(REMOTE_POWER_EVIDENCE_KEYS[name])
                    error = check_record(
                        "remote_power_block", name, record,
                        remote_expected.get(name),
                        session["original_raw_words"].get(name),
                        actual_value=remote_actual.get(name))
                    if error is not None:
                        return error
                verified_families.append("remote_power_block")

            if _session_uses_feed_in_limit(session):
                feed_actual = feed_in_limit_values_from_config(config)
                for name in FEED_IN_LIMIT_FIELDS:
                    error = check_record(
                        "feed_in_limit", name, ac_records.get(name),
                        original.get(name),
                        session["original_raw_words"].get(name),
                        actual_value=feed_actual.get(name))
                    if error is not None:
                        return error
                verified_families.append("feed_in_limit")

            if _session_uses_remote_on_off(session):
                record = (config.get(REMOTE_ON_OFF_FIELD) or
                          config.get("remote_on_off_control"))
                actual = remote_on_off_value_from_config(config)
                error = check_record(
                    "remote_on_off", REMOTE_ON_OFF_FIELD, record,
                    original.get(REMOTE_ON_OFF_FIELD),
                    session["original_raw_words"].get(REMOTE_ON_OFF_FIELD),
                    actual_value=actual)
                if error is not None:
                    return error
                verified_families.append("remote_on_off")

            retained_peak: dict[str, int] = {}
            if _session_uses_peak_shaving_thresholds(session):
                if _session_peak_shaving_class_b(session):
                    prior = session.get("current_verified") or {}
                    retained_peak = {
                        field: prior.get(field) for field in PEAK_SHAVING_KEYS
                        if isinstance(prior.get(field), int) and
                        not isinstance(prior.get(field), bool)}
                    if not peak_shaving_values_in_manufacturer_range(retained_peak):
                        return failure(
                            "peak_shaving_thresholds",
                            "peak_shaving_thresholds",
                            reason="retained_thresholds_not_established",
                            expected=dict(retained_peak))
                    expected_peak = dict(retained_peak)
                else:
                    expected_peak = {
                        field: original.get(field)
                        for field in PEAK_SHAVING_KEYS}
                    if not peak_shaving_values_in_manufacturer_range(expected_peak):
                        return failure(
                            "peak_shaving_thresholds",
                            "peak_shaving_thresholds",
                            reason="original_thresholds_not_restorable",
                            expected=expected_peak)
                peak_actual = peak_shaving_values_from_config(config)
                for field in PEAK_SHAVING_KEYS:
                    expected_value = expected_peak[field]
                    expected_raw = session["original_raw_words"].get(field)
                    if (_session_peak_shaving_class_b(session) or
                            expected_raw is None):
                        expected_raw = [
                            (int(expected_value) >> 16) & 0xFFFF,
                            int(expected_value) & 0xFFFF]
                    error = check_record(
                        "peak_shaving_thresholds", field, config.get(field),
                        expected_value, expected_raw,
                        actual_value=peak_actual.get(field))
                    if error is not None:
                        return error
                verified_families.append("peak_shaving_thresholds")

            if _session_uses_unbalanced(session):
                error = check_record(
                    "unbalanced_support", "unbalanced_support",
                    ac_records.get("unbalanced_support"),
                    original.get("unbalanced_support"),
                    session["original_raw_words"].get("unbalanced_support"))
                if error is not None:
                    return error
                verified_families.append("unbalanced_support")

            self._physical_audit_event(session, "physical_recovery_original_reconciled", {
                "observed": observed,
                "verified_families": sorted(set(verified_families)),
                "snapshot_sha256": session["snapshot_integrity_sha256"],
                "physical_transmission": False,
                "summary": ("Fresh worker FC03 readbacks equal immutable "
                            "captured originals for all applicable register families"),
            })
            with self._lock:
                if mode_only_reconcile:
                    updated = dict(session.get("current_verified") or original)
                    updated["energy_storage_mode"] = 0
                else:
                    updated = dict(original)
                updated.update(retained_peak)
                session["current_verified"] = updated
                session["current_verified_at"] = iso_now()
                session["uncertain_physical_writes"] = []
                session["recovery_requires_reconciliation"] = False
                session["status"] = (
                    "recovered_original_mode_persistent_thresholds_retained"
                    if retained_peak else
                    "recovered_self_use_mode_only"
                    if mode_only_reconcile else
                    "recovered_original_verified")
            return {"request_status": "success",
                    "restoration_verified": True,
                    "restoration_destination": (
                        _session_restoration_destination(session)),
                    "verified_families": sorted(set(verified_families)),
                    "persistent_thresholds_retained": bool(retained_peak),
                    "retained_threshold_values": retained_peak or None,
                    "physical_transmission": False,
                    "state": self.state(device_id)}

    def end_session(self, device_id: str,
                    body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._control_operation(device_id) as admitted:
            if not admitted:
                return self._shutdown_command_refusal("end_session")
            device = self._device(device_id)
            session = None
            with self._lock:
                session = self._sessions.get(device.id)
                if session is not None:
                    progress.stage(session_id=session.get("session_id"))
                    differences = self._restoration_differences(session)
                    uncertain_writes = self._uncertain_writes(session)
                    if not differences and not uncertain_writes and not session.get(
                            "recovery_requires_reconciliation"):
                        self._sessions.pop(device.id, None)
                        session["status"] = "ended"
                else:
                    differences = None
                    uncertain_writes = []
            if session is None:
                return {"request_status": "failure", "error_category": "session_not_active",
                        "error_message": "No active interactive control session",
                        "state": self.state(device_id)}
            if uncertain_writes:
                return {
                    "request_status": "failure",
                    "error_category": "uncertain_physical_write_requires_reconciliation",
                    "status": "REFUSED_UNCERTAIN_PHYSICAL_WRITE",
                    "error_message": ("An uncertain physical write is unresolved; Restore "
                                      "and finish must reconcile it by fresh readback "
                                      "and verify exact original values before ending "
                                      "the session"),
                    "differences": differences,
                    "uncertain_writes": uncertain_writes,
                    "state": self.state(device_id),
                }
            if differences or session.get("recovery_requires_reconciliation"):
                return {
                    "request_status": "failure",
                    "error_category": "unrestored_settings",
                    "status": "REFUSED_UNRESTORED_SETTINGS",
                    "error_message": ("Original configuration is not restored; "
                                      "physical reconciliation is required before ending the session"),
                    "differences": differences,
                    "state": self.state(device_id),
                }
            generation = session.get("continuous_hold_generation")
            control = (getattr(self.runtime, "controls", {}) or {}).get(device.id)
            if control is not None and hasattr(control, "stop_control_hold"):
                try:
                    stopped_hold = control.stop_control_hold(generation)
                    self._record_event(
                        session, "interactive_control_continuous_acquisition_stopped", {
                            "status": "stopped",
                            "control_hold": stopped_hold,
                            "summary": "Continuous research acquisition hold stopped at session end",
                            "display_label": "Continuous acquisition stopped",
                            "physical_transmission": False,
                        })
                except Exception as exc:
                    with self._lock:
                        session["continuous_hold_stop_error"] = (
                            f"{type(exc).__name__}: {exc}")
            physical_command_count = 0
            for execution_key in ("physical_execution", "restoration_execution"):
                execution = session.get(execution_key)
                if isinstance(execution, Mapping):
                    count = execution.get("command_count", 0)
                    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                        physical_command_count += count
            session_summary = (
                "Interactive control session ended after completed restoration "
                "verification; this event transmitted no command"
                if physical_command_count > 0 else
                "Interactive control session ended; this event transmitted no command")
            self._record_event(session, "interactive_control_session_ended", {
                "status": "ended",
                "summary": session_summary,
                "display_label": "Session ended",
                "physical_transmission": False,
            })
            audit_session_id = session.get("audit_session_id")
            if audit_session_id:
                store = self._open_audit()
                try:
                    store.finish_session(audit_session_id,
                                         status=("ended_after_physical_restoration"
                                                 if session.get("physical_execution")
                                                 else "ended_preparation_only"))
                finally:
                    store.close()
            with self._lock:
                result = {"request_status": "success",
                          "session": self._session_public(session),
                          "physical_transmission": False}
            if isinstance(body, Mapping) and body.get("revoke_authorization") is True:
                path = authorization_path_for(device.id,
                                              self.physical_authorization_path)
                try:
                    removed = path.exists()
                    if removed:
                        path.unlink()
                    result["authorization_revoked"] = removed
                except OSError as exc:
                    result["authorization_revoke_error"] = str(exc)
        return {**result, "state": self.state(device_id)}


def control_events(runtime, device_id: str, *, start: str | None = None,
                   end: str | None = None, limit: int = 500) -> dict[str, Any]:
    device = _device_by_id(runtime, device_id)
    path = _control_audit_path(runtime)
    events: list[dict[str, Any]] = []
    if path.is_file():
        store = ControlAuditStore(path)
        try:
            events = store.device_events(device.id, start_at=start, end_at=end,
                                         limit=limit)
        finally:
            store.close()
    return {
        "contract": "interactive_control_events_v1",
        "device_id": device.id,
        "start": start, "end": end,
        "events": events,
        "physical_transmission": any(bool(item.get("physical_transmission"))
                                     for item in events),
        "note": ("Command/session events are separate audit markers, not "
                 "measurements; electrical measurements remain unchanged."),
    }


def activity_log(runtime, device_ids: list[str] | tuple[str, ...] | None = None,
                 *, start: str | None = None, end: str | None = None,
                 session_id: str | None = None,
                 category: str | None = None, result: str | None = None,
                 event_class: str | None = None, search: str | None = None,
                 page: int = 1, page_size: int = 25, order: str = "desc",
                 format: str | None = None) -> dict[str, Any] | tuple[str, str, str]:
    """Read-only Activity Log over persisted control/physical/measurement evidence."""
    from ari_sofar.control import activity as activity_module

    configured = list(getattr(runtime.settings, "devices", ()) or ())
    requested = [str(item) for item in (device_ids or []) if item]
    if requested:
        known = {device.id for device in configured}
        missing = [item for item in requested if item not in known]
        if missing:
            raise KeyError(f"Unknown device: {missing[0]}")
        selected = [device for device in configured if device.id in set(requested)]
    else:
        selected = configured
    devices = [{"id": device.id, "name": getattr(device, "name", device.id)}
               for device in selected]
    device_map = {item["id"]: item for item in devices}
    path = _control_audit_path(runtime)
    snapshot: dict[str, Any] = {
        "sessions": [], "control_events": [], "physical_events": [],
        "physical_commands": [],
    }
    if path.is_file():
        store = ControlAuditStore(path, read_only=True)
        try:
            snapshot = store.activity_snapshot(
                [item["id"] for item in devices], start_at=start, end_at=end)
        finally:
            store.close()
    events = activity_module.build_audit_events(snapshot, device_map)
    history_truncated = False
    # Observed measurement/fault events never carry a control session_id; when
    # a session filter is active they cannot match, so skip that query and the
    # measurement-link range lookup entirely.
    if not session_id:
        observed, history_truncated = activity_module.build_observed_events_with_status(
            getattr(getattr(runtime, "queries", None), "path", None),
            devices, start, end)
        events.extend(observed)
    activity_module.annotate_measurement_history(
        events, getattr(getattr(runtime, "queries", None), "path", None))
    if format in ("csv", "jsonl"):
        filtered = activity_module.filter_activity_events(
            events, session_id=session_id, category=category, result=result,
            event_class=event_class, search=search, order=order)
        if len(filtered) > activity_module.MAX_ACTIVITY_EXPORT_EVENTS:
            raise ValueError(
                f"Export exceeds bounded limit of "
                f"{activity_module.MAX_ACTIVITY_EXPORT_EVENTS} events; "
                "narrow the filters or time range")
        return activity_module.export_events(filtered, format)
    selected_device = devices[0]["id"] if len(devices) == 1 else "all"
    return activity_module.activity_payload(
        events, snapshot.get("sessions") or [], devices,
        start=start, end=end, session_id=session_id, category=category,
        result=result, event_class=event_class, search=search,
        page=page, page_size=page_size, order=order,
        selected_device=selected_device,
        history_truncated=history_truncated)


__all__ = [
    "INTERACTIVE_CONTRACT", "PARAMETERS", "AC_REGULATION_SETTINGS",
    "InteractiveControlManager", "control_events",
]
