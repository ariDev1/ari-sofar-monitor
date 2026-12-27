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

from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now
from ari_sofar.ems_controller.desired import (
    DesiredConfigError, validate_desired_payload,
)

TRANSFER_CONTRACT = "ems_transfer_candidate_v1"
TRANSFER_DIGEST_VERSION = "semantic_v2"
DEFAULT_MAX_AGE_S = 60.0
ARI_DEVICE_ID = "inverter_home"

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


def build_transfer_candidate(evidence: Mapping[str, Any], *,
                             device_id: str,
                             now: datetime | None = None,
                             max_age_s: float = DEFAULT_MAX_AGE_S,
                             uncertain_writes: bool = False,
                             active_session: bool = False,
                             authorization_context: Mapping[str, Any] | None = None
                             ) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    blockers: list[str] = []
    if device_id != ARI_DEVICE_ID:
        blockers.append("device_not_ari_inverter_home")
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
    if code == "device_not_ari_inverter_home":
        return "Transfer is supported only for the ARI inverter."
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
            authorization_context=session_state) | {
            "blockers": [f"evidence_read_failed:{type(exc).__name__}"],
        }
    return build_transfer_candidate(
        evidence, device_id=device.id, now=now, max_age_s=max_age_s,
        uncertain_writes=uncertain, active_session=active_session,
        authorization_context=session_state)
