"""Verified Fixed Passive settings capture for Viewer → EMS transfer.

Only fresh, raw-word-verified persisted FC03 readback values are eligible.
Proposals, stale observations, unsupported modes/timeouts and out-of-bounds or
unsigned values are rejected.  This module never polls a device and never
writes a register.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from ari_sofar.control.capabilities import (
    capability_for_scope, resolve_control_capabilities,
    resolve_firmware_profile,
)
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.device_ids import PRODUCTION_DEVICE_IDS
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now
from ari_sofar.ems_controller.config import (
    ControllerConfigError, controller_device_identity,
)
from ari_sofar.ems_controller.desired import (
    DesiredConfigError, validate_desired_payload,
)

TRANSFER_CONTRACT = "ems_transfer_candidate_v1"
TRANSFER_DIGEST_VERSION = "semantic_v2"
DEFAULT_MAX_AGE_S = 60.0
TRANSFER_REQUIRED_COMMANDS = ("operating_mode", "passive_schedule")

# (candidate key, persisted configuration key, register width)
_TRANSFER_FIELDS = (
    ("mode", "energy_management_mode", 1),
    ("gdes_w", "passive_manual_gdes", 2),
    ("blo_w", "passive_battery_min", 2),
    ("bup_w", "passive_battery_max", 2),
    ("timeout_s", "passive_timeout", 1),
    ("timeout_action", "passive_timeout_action", 1),
)
_REJECT_KIND_TOKENS = ("proposal", "preview", "review", "simulated", "plan")


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _signed_i32_value(raw: list[int]) -> int:
    value = (raw[0] << 16) | raw[1]
    return value - 0x100000000 if value >= 0x80000000 else value


def _authorization_context(active_session: bool,
                           context: Mapping[str, Any] | None) -> dict[str, Any]:
    """Canonical non-volatile authorization context for the confirmation digest.

    Only stable session identity/obligation context is included; timestamp,
    sequence, measurement/snapshot identifiers and evidence age are excluded.
    """
    normalized: dict[str, Any] = {
        "active_manual_session": bool(active_session),
    }
    if isinstance(context, Mapping):
        normalized["manual_session_id"] = (
            context.get("session_id") if active_session else None)
        normalized["restoration_obligation"] = bool(
            context.get("restoration_obligation")) if active_session else False
    return normalized


def _identity_transfer_capability(device_id: str) -> dict[str, Any]:
    """Fail-closed identity capability when no device configuration is given."""
    blockers: list[str] = []
    expected = None
    try:
        expected = controller_device_identity(device_id)
    except ControllerConfigError:
        blockers.append("unsupported_transfer_device")
    return {
        "device_id": device_id,
        "source": "reviewed_device_identity",
        "expected_controller_identity": expected,
        "required_commands": list(TRANSFER_REQUIRED_COMMANDS),
        "ready": not blockers,
        "blockers": blockers,
    }


def resolve_transfer_capability(device,
                                evidence: Mapping[str, Any] | None = None
                                ) -> dict[str, Any]:
    """Resolve per-device capability checks for the Fixed Passive profile.

    This is a shadow-reference transfer only: it checks that the device is a
    reviewed production identity whose firmware profile and explicit device
    configuration support operating mode and Passive schedule, and that any
    persisted capability mask does not declare those registers unsupported.
    It never grants physical write authority or requires a live write transport.
    """
    device_id = str(getattr(device, "id", "") or "").strip()
    blockers: list[str] = []
    expected = None
    try:
        expected = controller_device_identity(device_id)
    except ControllerConfigError:
        blockers.append("unsupported_transfer_device")
    if device_id not in PRODUCTION_DEVICE_IDS and \
            "unsupported_transfer_device" not in blockers:
        blockers.append("unsupported_transfer_device")
    firmware = str(getattr(device, "firmware", "") or "").strip()
    protocol = str(getattr(device, "protocol_version", "") or "").strip()
    profile = resolve_firmware_profile(device)
    effective_protocol = protocol or profile.protocol_version
    if expected is not None and (
            firmware != expected["firmware"] or
            effective_protocol != expected["protocol_version"]):
        blockers.append("device_identity_mismatch")
    if not profile.command_profile_supported:
        blockers.append("firmware_command_profile_unverified")
    for command_id in TRANSFER_REQUIRED_COMMANDS:
        if command_id not in profile.implemented_commands:
            blockers.append(f"firmware_capability_missing_{command_id}")
    control_enabled = bool(getattr(device, "control_enabled", True))
    if not control_enabled:
        blockers.append("device_control_disabled")
    raw_commissioned = getattr(device, "control_commissioned_commands", None)
    commissioned = (None if raw_commissioned is None
                    else tuple(raw_commissioned))
    if commissioned is not None:
        for command_id in TRANSFER_REQUIRED_COMMANDS:
            if command_id not in commissioned:
                blockers.append(
                    f"device_capability_not_commissioned_{command_id}")
    capabilities = resolve_control_capabilities(device, evidence)
    commands: dict[str, dict[str, Any]] = {}
    for command_id in TRANSFER_REQUIRED_COMMANDS:
        info = capability_for_scope(capabilities, command_id) or {}
        mask = info.get("capability_mask")
        if mask == "declared_unsupported":
            blockers.append(f"capability_mask_unsupported_{command_id}")
        if info and (
                not info.get("implemented") or
                not info.get("firmware_registered") or
                not info.get("firmware_supported")):
            blockers.append(f"firmware_capability_unavailable_{command_id}")
        commands[command_id] = {
            "implemented": bool(info.get("implemented")),
            "firmware_registered": bool(info.get("firmware_registered")),
            "firmware_supported": bool(info.get("firmware_supported")),
            "commissioned": bool(info.get("commissioned")),
            "capability_mask": mask,
            "status": info.get("status"),
        }
    unique = list(dict.fromkeys(blockers))
    return {
        "device_id": device_id or None,
        "source": "per_device_capability_resolution",
        "firmware": firmware or None,
        "protocol_version": protocol or None,
        "expected_controller_identity": expected,
        "firmware_profile": profile.id,
        "command_profile_supported": bool(profile.command_profile_supported),
        "control_enabled": control_enabled,
        "commissioned_commands": (None if commissioned is None
                                  else list(commissioned)),
        "required_commands": list(TRANSFER_REQUIRED_COMMANDS),
        "commands": commands,
        "ready": not unique,
        "blockers": unique,
    }


def build_transfer_candidate(evidence: Mapping[str, Any], *,
                             device_id: str,
                             now: datetime | None = None,
                             max_age_s: float = DEFAULT_MAX_AGE_S,
                             uncertain_writes: bool = False,
                             active_session: bool = False,
                             authorization_context: Mapping[str, Any] | None = None,
                             capability: Mapping[str, Any] | None = None
                             ) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    blockers: list[str] = []
    capability_info = (dict(capability) if isinstance(capability, Mapping)
                       else _identity_transfer_capability(device_id))
    if capability_info.get("device_id") not in (None, device_id):
        blockers.append("transfer_device_capability_mismatch")
    if not capability_info.get("ready"):
        blockers.extend(str(item) for item in
                        capability_info.get("blockers") or [])
    if uncertain_writes:
        blockers.append("uncertain_physical_writes_present")
    config = (evidence or {}).get("configuration_readback") or {}
    if not isinstance(config, Mapping):
        config = {}
    values: dict[str, int] = {}
    field_evidence: dict[str, dict[str, Any]] = {}
    for key, source_key, width in _TRANSFER_FIELDS:
        record = config.get(source_key)
        if not isinstance(record, Mapping):
            blockers.append(f"missing_evidence_{key}")
            continue
        value = record.get("value")
        if isinstance(value, bool) or not isinstance(value, int):
            blockers.append(f"invalid_value_{key}")
            continue
        raw = record.get("raw_words")
        if not isinstance(raw, (list, tuple)) or len(raw) != width or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in raw):
            blockers.append(f"missing_raw_words_{key}")
            continue
        raw = list(raw)
        decoded_raw = _signed_i32_value(raw) if width == 2 else raw[0]
        if decoded_raw != value:
            blockers.append(f"raw_word_value_mismatch_{key}")
            continue
        kind = str(record.get("kind") or "").lower()
        if not kind or any(token in kind for token in _REJECT_KIND_TOKENS):
            blockers.append(f"unverified_evidence_kind_{key}")
            continue
        observed = _parse_time(record.get("observed_at"))
        if observed is None:
            blockers.append(f"missing_timestamp_{key}")
            continue
        age_s = (current - observed).total_seconds()
        if age_s < 0 or age_s > float(max_age_s):
            blockers.append(f"stale_evidence_{key}")
            continue
        values[key] = value
        field_evidence[key] = {
            "value": value,
            "observed_at": observed.isoformat(),
            "age_s": round(age_s, 3),
            "raw_words": raw,
            "kind": record.get("kind"),
            "snapshot_id": record.get("snapshot_id"),
            "measurement_id": record.get("measurement_id"),
            "measurement_ids": record.get("measurement_ids"),
            "sequence": record.get("sequence"),
        }
    if values.get("mode") is not None and values["mode"] != 3:
        blockers.append("mode_not_fixed_passive")
    if values.get("timeout_s") is not None or values.get("timeout_action") is not None:
        if values.get("timeout_s") != 0 or values.get("timeout_action") != 0:
            blockers.append("timeout_action_incompatible")
    if len(values) == len(_TRANSFER_FIELDS):
        try:
            validated = validate_desired_payload(values)
            values = validated
        except DesiredConfigError as exc:
            blockers.append("configuration_rejected:" + str(exc))
    unique_blockers = list(dict.fromkeys(blockers))
    ready = not unique_blockers and len(values) == len(_TRANSFER_FIELDS)
    context_value = _authorization_context(active_session, authorization_context)
    digest = None
    if ready:
        # Semantic confirmation digest: authoritative values + raw words +
        # identity/profile + stable authorization context.  Continuously
        # refreshed observation timestamps, snapshot/measurement IDs and
        # acquisition sequence numbers are deliberately excluded so refreshed
        # evidence for unchanged settings stays confirmable; any genuine value,
        # raw-word, identity or context change invalidates it.
        payload = {
            "contract": TRANSFER_CONTRACT,
            "digest_version": TRANSFER_DIGEST_VERSION,
            "device_id": device_id,
            "profile": "fixed_passive",
            "source": "persisted_verified_fc03_readback",
            "values": values,
            "raw_words": {
                key: field_evidence[key]["raw_words"]
                for key in sorted(field_evidence)
            },
            "authorization_context": context_value,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "contract": TRANSFER_CONTRACT,
        "digest_version": TRANSFER_DIGEST_VERSION,
        "device_id": device_id,
        "profile": "fixed_passive",
        "ready": ready,
        "blockers": unique_blockers,
        "values": values if ready else None,
        "partial_values": dict(values),
        "evidence": field_evidence,
        "max_age_s": float(max_age_s),
        "source": "persisted_verified_fc03_readback",
        "capability": capability_info,
        "active_manual_session": bool(active_session),
        "authorization_context": context_value,
        "uncertain_physical_writes": bool(uncertain_writes),
        "digest": digest,
        "shadow_reference_only": True,
        "physical_write_capability": False,
        "physical_transmission": False,
        "restoration_obligations_unchanged": True,
        "note": ("Only verified raw-word FC03 readback values are eligible; "
                 "proposals, stale data or unsupported settings are refused."),
    }


def blocker_message(code: str) -> str:
    """Return one concise operator message for a transfer blocker code."""
    code = str(code or "")
    if code.startswith("stale_evidence_"):
        return "Some verified settings are stale. Refresh the preview and try again."
    if code.startswith("missing_evidence_") or code.startswith("invalid_value_") or \
            code.startswith("missing_raw_words_") or \
            code.startswith("raw_word_value_mismatch_") or \
            code.startswith("missing_timestamp_") or \
            code.startswith("unverified_evidence_kind_"):
        return "Fresh verified readback is required for all six settings."
    if code.startswith("configuration_rejected"):
        return "Settings are outside the reviewed Fixed Passive bounds."
    if code == "mode_not_fixed_passive":
        return "Manual operating mode is not Fixed Passive (mode 3)."
    if code == "timeout_action_incompatible":
        return "Timeout and timeout action must both be 0 for Fixed Passive."
    if code == "uncertain_physical_writes_present":
        return "Unresolved physical writes must be reconciled before transfer."
    if code == "unsupported_transfer_device":
        return "Transfer is supported only for reviewed ARI and Labor production inverters."
    if code == "transfer_device_capability_mismatch":
        return "Transfer capability data does not match the selected inverter."
    if code == "device_identity_mismatch":
        return "Selected inverter identity does not match its reviewed firmware/protocol profile."
    if code == "device_control_disabled":
        return "Control is disabled for this inverter in configuration."
    if code.startswith("device_capability_not_commissioned_") or \
            code.startswith("firmware_capability_missing_") or \
            code.startswith("firmware_capability_unavailable_"):
        return "This inverter is not configured for the required Passive settings capability."
    if code == "firmware_command_profile_unverified":
        return "The selected inverter firmware/profile is not verified for Passive settings."
    if code.startswith("capability_mask_unsupported_"):
        return "The inverter capability mask does not report the required Passive registers."
    if code == "ems_controller_device_mismatch":
        return "EMS Controller is configured for a different inverter; no profile change was made."
    if code == "ems_controller_profile_mismatch":
        return "EMS Controller profile does not match Fixed Passive; no profile change was made."
    if code == "ems_controller_configuration_auth_unavailable":
        return "EMS Controller configuration authorization is not available for this inverter."
    if code == "ems_controller_not_configured":
        return "EMS Controller is not configured for this Viewer."
    if code == "ems_controller_offline":
        return "EMS Controller is offline. No profile change was made."
    if code == "candidate_changed_or_stale":
        return "Settings changed after this preview. Review the refreshed settings before confirming."
    if code == "stale_unverified_or_unsupported_settings":
        return "Current settings are stale, unverified, or unsupported. Review the refreshed settings."
    if code.startswith("evidence_read_failed"):
        return "Verified settings could not be read. Refresh the preview and try again."
    return "Transfer is unavailable until the preview is valid."


def capture_candidate_from_runtime(runtime, device, *,
                                   now: datetime | None = None,
                                   max_age_s: float = DEFAULT_MAX_AGE_S
                                   ) -> dict[str, Any]:
    active_session = False
    uncertain = False
    session_state: Mapping[str, Any] | None = None
    manager = getattr(runtime, "interactive_control", None)
    if manager is not None and hasattr(manager, "session_transfer_state"):
        state = manager.session_transfer_state(device.id)
        if isinstance(state, Mapping):
            session_state = state
            active_session = bool(state.get("active"))
            uncertain = bool(state.get("uncertain_writes"))
    try:
        from .shared_frame import OwnerFrame, shared, overlay
        queries = getattr(runtime, "queries", None)
        if shared(device) and queries is None:
            evidence = {"configuration_readback": {}, "capability_evidence": {}}
        else:
            evidence = read_persisted_control_evidence(queries.path, device.id)
        if shared(device):
            options = (getattr(runtime, "ems_config", None) or
                       default_disabled_config()).validation.validation_options()
            options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
            frame = OwnerFrame(runtime, device).frame_for_device(
                device, now=iso_now(), validation_options=options)
            evidence = overlay(evidence, frame)
    except Exception as exc:
        return build_transfer_candidate(
            {}, device_id=device.id, now=now, max_age_s=max_age_s,
            uncertain_writes=True, active_session=active_session,
            authorization_context=session_state,
            capability=resolve_transfer_capability(device, {})) | {
            "blockers": [f"evidence_read_failed:{type(exc).__name__}"],
        }
    return build_transfer_candidate(
        evidence, device_id=device.id, now=now, max_age_s=max_age_s,
        uncertain_writes=uncertain, active_session=active_session,
        authorization_context=session_state,
        capability=resolve_transfer_capability(device, evidence))
