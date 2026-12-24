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
from ari_sofar.ems_controller.desired import (
    DesiredConfigError, validate_desired_payload,
)

TRANSFER_CONTRACT = "ems_transfer_candidate_v1"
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


def build_transfer_candidate(evidence: Mapping[str, Any], *,
                             device_id: str,
                             now: datetime | None = None,
                             max_age_s: float = DEFAULT_MAX_AGE_S,
                             uncertain_writes: bool = False,
                             active_session: bool = False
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
        age_s = max(0.0, (current - observed).total_seconds())
        if age_s > float(max_age_s):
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
    digest = None
    if ready:
        payload = {
            "values": values,
            "evidence": {
                key: {
                    "observed_at": field_evidence[key]["observed_at"],
                    "raw_words": field_evidence[key]["raw_words"],
                    "kind": field_evidence[key]["kind"],
                }
                for key in sorted(field_evidence)
            },
            "device_id": device_id,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "contract": TRANSFER_CONTRACT,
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
        "uncertain_physical_writes": bool(uncertain_writes),
        "digest": digest,
        "shadow_reference_only": True,
        "physical_write_capability": False,
        "physical_transmission": False,
        "restoration_obligations_unchanged": True,
        "note": ("Only verified raw-word FC03 readback values are eligible; "
                 "proposals, stale data or unsupported settings are refused."),
    }


def capture_candidate_from_runtime(runtime, device, *,
                                   now: datetime | None = None,
                                   max_age_s: float = DEFAULT_MAX_AGE_S
                                   ) -> dict[str, Any]:
    active_session = False
    uncertain = False
    manager = getattr(runtime, "interactive_control", None)
    if manager is not None and hasattr(manager, "session_transfer_state"):
        state = manager.session_transfer_state(device.id)
        active_session = bool(state.get("active"))
        uncertain = bool(state.get("uncertain_writes"))
    try:
        evidence = read_persisted_control_evidence(
            runtime.queries.path, device.id)
    except Exception as exc:
        return build_transfer_candidate(
            {}, device_id=device.id, now=now, max_age_s=max_age_s,
            uncertain_writes=True, active_session=active_session) | {
            "blockers": [f"evidence_read_failed:{type(exc).__name__}"],
        }
    return build_transfer_candidate(
        evidence, device_id=device.id, now=now, max_age_s=max_age_s,
        uncertain_writes=uncertain, active_session=active_session)
