"""Out-of-process restoration of an unresolved physical session.

Only the existing gateway owns RS485. The live monitor is paused and drained
through its public acquisition API before each gateway command; it is resumed
in a finally block. This tool is intentionally never invoked by acquisition.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.request import Request, urlopen
import uuid

from ari_sofar.command.unbalanced_support import (
    PhysicalCommandClient, load_physical_command_authorization,
    validate_command_token_file, evaluate_operating_mode_preflight,
    evaluate_passive_schedule_preflight,
    REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH,
    REMOTE_POWER_FIELDS, RESTORATION_MAX_COMMANDS,
    PASSIVE_EXTENDED_FIELDS, PASSIVE_EXTENDED_REGISTER_WIDTH,
    decode_remote_power_block, encode_remote_power_block,
    evaluate_remote_power_block_preflight, validate_remote_power_values,
    FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH, FEED_IN_LIMIT_FIELDS,
    decode_feed_in_limit_block, encode_feed_in_limit_block,
    evaluate_feed_in_limit_preflight, validate_feed_in_limit_values,
    REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH, REMOTE_ON_OFF_FIELD,
    REMOTE_ON_OFF_ALLOWED_VALUES, validate_remote_on_off_value,
    evaluate_remote_on_off_preflight,
    PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH, PEAK_SHAVING_FIELDS,
    decode_peak_shaving_block, encode_peak_shaving_block,
    evaluate_peak_shaving_thresholds_preflight,
    peak_shaving_values_in_manufacturer_range,
    validate_peak_shaving_values,
    COMMAND_REGISTER_ADDRESS, COMMAND_REGISTER_WIDTH,
    COMMAND_ALLOWED_VALUES, evaluate_unbalanced_support_preflight,
)
from ari_sofar.command.physical import verify_physical_snapshot
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.device_ids import ARI_DEVICE_ID, LABOR_DEVICE_ID
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.mode_evidence import apply_mode_evidence
from ari_sofar.control.operating_modes import (
    OPERATING_MODE_BASE_VALUES, OPERATING_MODE_PEAK_SHAVING_VALUES,
    peak_shaving_mode4_supported,
)
from ari_sofar.devices import get_device, load_settings
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.config import load_ems_config
from ari_sofar.ems.models import iso_now
from ari_sofar.ems.simulator import (
    encode_passive_scheduling, encode_passive_setpoints,
)
from ari_sofar.web.queries import EvidenceQueries


class RecoveryRefused(RuntimeError):
    """No physical write should be sent (or a result needs operator reconciliation)."""


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


def _api(base, method, path, body=None):
    request = Request(base.rstrip("/") + path, method=method,
                      data=(json.dumps(body).encode() if body is not None else None),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=40) as response:
        return json.load(response)


def _fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _atomic_new(path, payload):
    path = Path(path)
    if path.exists():
        raise RecoveryRefused("Recovery evidence already exists; never overwrite it")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(payload, stream, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    _fsync_directory(path.parent)


def _journal(path, entry):
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _new_journal(path, entry):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _captured_remote_original(capture) -> dict[str, int] | None:
    """Return captured 0x1105/5 original when complete (old/partial omit it)."""
    original = capture.get("original_values") or {}
    complete = all(field in original and original.get(field) is not None
                   for field in REMOTE_POWER_FIELDS)
    if not complete:
        if (capture.get("remote_power_block_used") or
                "remote_power_block" in (capture.get("restoration_obligations") or ())):
            raise RecoveryRefused(
                "Captured original remote power block is incomplete for an "
                "audited restoration obligation")
        return None
    remote = {field: original.get(field) for field in REMOTE_POWER_FIELDS}
    ok, reason = validate_remote_power_values(remote)
    if not ok:
        raise RecoveryRefused(f"Captured remote power block is invalid: {reason}")
    return remote


def _captured_feed_in_original(capture) -> dict[str, int] | None:
    """Return captured 0x1023/2 original only when the session used it."""
    if not capture.get("feed_in_limit_used"):
        return None
    original = capture.get("original_values") or {}
    if not all(field in original and original.get(field) is not None
               for field in FEED_IN_LIMIT_FIELDS):
        raise RecoveryRefused(
            "Captured original feed-in limit fields are incomplete for an "
            "audited restoration obligation")
    values = {field: original.get(field) for field in FEED_IN_LIMIT_FIELDS}
    ok, reason = validate_feed_in_limit_values(values)
    if not ok:
        raise RecoveryRefused(f"Captured feed-in limit block is invalid: {reason}")
    return values


def _captured_remote_on_off_original(capture) -> dict[str, int] | None:
    """Return captured 0x1104 original only when the session used it."""
    if not capture.get("remote_on_off_used"):
        return None
    original = capture.get("original_values") or {}
    value = original.get(REMOTE_ON_OFF_FIELD)
    ok, reason = validate_remote_on_off_value(value)
    if not ok:
        raise RecoveryRefused(
            f"Captured remote on/off original is invalid: {reason}")
    return {REMOTE_ON_OFF_FIELD: int(value)}


def _captured_unbalanced_original(capture) -> dict[str, int] | None:
    """Return captured 0x1038 original only when obligated/used."""
    if not capture.get("unbalanced_support_used"):
        return None
    original = capture.get("original_values") or {}
    value = original.get("unbalanced_support")
    if isinstance(value, bool) or value not in COMMAND_ALLOWED_VALUES:
        raise RecoveryRefused(
            "Captured original Unbalanced Support value is incomplete or invalid")
    return {"unbalanced_support": int(value)}


def _capture_peak_shaving_class_b(capture) -> bool:
    return bool(
        capture.get("peak_shaving_persistent_configuration_accepted") and
        str(capture.get("peak_restoration_classification") or "").startswith(
            "B_"))


def _capture_peak_shaving_retention_selected(capture) -> bool:
    if "peak_shaving_persistent_retention_selected" in capture:
        return bool(capture.get("peak_shaving_persistent_retention_selected"))
    return _capture_peak_shaving_class_b(capture)


def _captured_peak_shaving_original(capture) -> dict[str, int] | None:
    """Return captured 0x1130/4 thresholds only when the session used them.

    Accepted classification-B sessions restore the original operating mode only
    and intentionally retain configured persistent thresholds; no threshold
    scope or restore step is returned.
    """
    if not capture.get("peak_shaving_thresholds_used"):
        return None
    if _capture_peak_shaving_class_b(capture):
        return None
    original = capture.get("original_values") or {}
    if not all(field in original and original.get(field) is not None
               for field in PEAK_SHAVING_FIELDS):
        raise RecoveryRefused(
            "Captured original Peak Shaving thresholds are incomplete for an "
            "audited restoration obligation")
    values = {field: original.get(field) for field in PEAK_SHAVING_FIELDS}
    if not peak_shaving_values_in_manufacturer_range(values):
        raise RecoveryRefused(
            "Captured Peak Shaving thresholds are outside manufacturer-safe "
            "100..65535 W; exact restoration is not established (classification C)")
    ok, reason = validate_peak_shaving_values(values)
    if not ok:
        raise RecoveryRefused(
            f"Captured Peak Shaving threshold block is invalid: {reason}")
    return values


def _capture_operating_mode_allowed_values(capture) -> tuple[int, ...]:
    """Return the capture-bound mode scope (base {0,3} or reviewed {0,3,4})."""
    original = capture.get("original_values") or {}
    current = capture.get("current_verified_values") or original
    original_mode = original.get("energy_storage_mode")
    current_mode = current.get("energy_storage_mode")
    class_b = str(
        capture.get("peak_restoration_classification") or "").startswith("B_")
    mode4_involved = bool(
        original_mode == 4 or current_mode == 4 or class_b)
    device_id = str(capture.get("device_id") or "")
    firmware = capture.get("firmware") or (
        "V120005" if device_id == ARI_DEVICE_ID else
        "V112351" if device_id == LABOR_DEVICE_ID else "")
    protocol = capture.get("protocol_version") or (
        "01.36" if device_id == ARI_DEVICE_ID else
        "01.08" if device_id == LABOR_DEVICE_ID else "")
    if mode4_involved and peak_shaving_mode4_supported(
            device_id=device_id, firmware=firmware, protocol_version=protocol,
            control_enabled=True,
            commissioned_commands=("operating_mode",)):
        return tuple(OPERATING_MODE_PEAK_SHAVING_VALUES)
    return tuple(OPERATING_MODE_BASE_VALUES)


def _capture_schedule_fields(capture) -> tuple[str, ...]:
    return (PASSIVE_EXTENDED_FIELDS if capture.get("extended_schedule_used")
            else ("gdes_w", "blo_w", "bup_w"))


def _capture_exact_original(capture) -> dict[str, int]:
    original = capture["original_values"]
    fields = _capture_schedule_fields(capture)
    exact = {"energy_storage_mode": original["energy_storage_mode"]}
    for key in fields:
        if key not in original or original.get(key) is None:
            raise RecoveryRefused(
                f"Captured original extended schedule field {key} is missing")
        exact[key] = original[key]
    remote = _captured_remote_original(capture)
    if remote is not None:
        exact.update(remote)
    feed_in = _captured_feed_in_original(capture)
    if feed_in is not None:
        exact.update(feed_in)
    peak = _captured_peak_shaving_original(capture)
    if peak is not None:
        exact.update(peak)
    remote_on_off = _captured_remote_on_off_original(capture)
    if remote_on_off is not None:
        exact.update(remote_on_off)
    unbalanced = _captured_unbalanced_original(capture)
    if unbalanced is not None:
        exact.update(unbalanced)
    return exact


def load_capture(path):
    path = Path(path)
    if path.stat().st_mode & 0o077:
        raise RecoveryRefused("Capture permissions must be owner-only")
    capture = json.loads(path.read_text())
    digest = capture.pop("capture_sha256")
    try:
        if digest != _digest(capture):
            raise RecoveryRefused("Captured session digest mismatch")
        if capture.get("contract") != "ari_restoration_recovery_snapshot_v1":
            raise RecoveryRefused("Unknown captured session contract")
        original = capture["original_values"]
        snapshot = verify_physical_snapshot(capture["physical_snapshot"])
        device_id = capture.get("device_id")
        if (not isinstance(device_id, str) or not device_id.strip() or
                snapshot.get("device_id") not in (None, device_id) or
                snapshot["integrity_sha256"] != capture["snapshot_integrity_sha256"] or
                any(snapshot.get(key) != original.get(key) for key in
                    ("energy_storage_mode", "gdes_w", "blo_w", "bup_w")) or
                any(original.get(key) is None for key in
                    ("energy_storage_mode", "gdes_w", "blo_w", "bup_w"))):
            raise RecoveryRefused("Captured identity/original incomplete")
        if "peak_shaving_persistent_configuration_accepted" in capture and \
                not isinstance(capture.get(
                    "peak_shaving_persistent_configuration_accepted"), bool):
            raise RecoveryRefused(
                "Captured Peak Shaving persistence acceptance must be boolean")
        if "peak_restoration_classification" in capture and \
                not isinstance(capture.get(
                    "peak_restoration_classification"), str):
            raise RecoveryRefused(
                "Captured Peak Shaving restoration classification must be text")
        if "peak_shaving_persistent_retention_selected" in capture and \
                not isinstance(capture.get(
                    "peak_shaving_persistent_retention_selected"), bool):
            raise RecoveryRefused(
                "Captured Peak Shaving retention selection must be boolean")
        _captured_remote_original(capture)
        _captured_feed_in_original(capture)
        _captured_peak_shaving_original(capture)
        _captured_remote_on_off_original(capture)
        _captured_unbalanced_original(capture)
        if capture.get("extended_schedule_used"):
            original = capture.get("original_values") or {}
            for field in PASSIVE_EXTENDED_FIELDS:
                if isinstance(original.get(field), bool) or \
                        not isinstance(original.get(field), int):
                    raise RecoveryRefused(
                        f"Captured extended schedule original {field} is invalid")
        return capture
    finally:
        capture["capture_sha256"] = digest


def _live_session(base, capture):
    device_id = capture["device_id"]
    state = _api(base, "GET",
                 f"/api/v1/ems/devices/{device_id}/control")
    session = state.get("session") or {}
    if (session.get("session_id") != capture["session_id"] or
            session.get("audit_session_id") != capture["audit_session_id"] or
            session.get("snapshot_integrity_sha256") !=
            capture["snapshot_integrity_sha256"] or
            session.get("original_values") != capture["original_values"]):
        raise RecoveryRefused("Running session no longer matches immutable capture")
    return state


def derive_verified_from_audit(capture, store):
    """Reconstruct last verified mode/schedule from persisted physical proof.

    Capture files are written before the first write, so after a process
    interruption the original snapshot alone does not identify the current
    changed values. Only hash-chained commands that were physically
    transmitted and had a matching immediate FC03 readback contribute.
    """
    verified = dict(capture.get("current_verified_values")
                    or capture["original_values"])
    for command in store.physical_commands(capture["audit_session_id"]):
        readback = command.get("readback") or {}
        if not command.get("physical_transmission") or \
                readback.get("match") is not True:
            continue
        register = readback.get("register_address")
        if register == 0x1187:
            decoded = readback.get("decoded") or readback.get("value")
            if isinstance(decoded, Mapping):
                for field in PASSIVE_EXTENDED_FIELDS:
                    if field in decoded:
                        verified[field] = decoded[field]
                if "allowed_feed_in_w" in decoded or \
                        "allowed_grid_import_w" in decoded:
                    verified["extended_schedule_used"] = True
        elif register == REMOTE_POWER_BLOCK_ADDRESS:
            decoded = readback.get("decoded") or readback.get("value")
            if not isinstance(decoded, Mapping):
                raw_words = readback.get("raw_words")
                try:
                    decoded = decode_remote_power_block(raw_words)
                except Exception:
                    decoded = None
            if isinstance(decoded, Mapping):
                for field in REMOTE_POWER_FIELDS:
                    value = decoded.get(field)
                    if isinstance(value, int) and not isinstance(value, bool):
                        verified[field] = value
        elif register == FEED_IN_LIMIT_ADDRESS:
            decoded = readback.get("decoded") or readback.get("value")
            if not isinstance(decoded, Mapping):
                raw_words = readback.get("raw_words")
                try:
                    decoded = decode_feed_in_limit_block(raw_words)
                except Exception:
                    decoded = None
            if isinstance(decoded, Mapping):
                for field in FEED_IN_LIMIT_FIELDS:
                    value = decoded.get(field)
                    if isinstance(value, int) and not isinstance(value, bool):
                        verified[field] = value
        elif register == PEAK_SHAVING_ADDRESS:
            decoded = readback.get("decoded") or readback.get("value")
            if not isinstance(decoded, Mapping):
                raw_words = readback.get("raw_words")
                try:
                    decoded = decode_peak_shaving_block(raw_words)
                except Exception:
                    decoded = None
            if isinstance(decoded, Mapping):
                for field in PEAK_SHAVING_FIELDS:
                    value = decoded.get(field)
                    if isinstance(value, int) and not isinstance(value, bool):
                        verified[field] = value
        elif register == REMOTE_ON_OFF_ADDRESS:
            value = readback.get("value")
            if not isinstance(value, int) or isinstance(value, bool):
                raw_words = readback.get("raw_words")
                if isinstance(raw_words, list) and len(raw_words) == 1:
                    value = raw_words[0]
            if not isinstance(value, bool) and value in REMOTE_ON_OFF_ALLOWED_VALUES:
                verified[REMOTE_ON_OFF_FIELD] = int(value)
        elif register == 0x1110:
            value = readback.get("value")
            if isinstance(value, int) and not isinstance(value, bool):
                verified["energy_storage_mode"] = value
        elif register == COMMAND_REGISTER_ADDRESS:
            value = readback.get("value")
            if not isinstance(value, int) or isinstance(value, bool):
                raw_words = readback.get("raw_words")
                if isinstance(raw_words, list) and len(raw_words) == 1:
                    value = raw_words[0]
            if not isinstance(value, bool) and value in COMMAND_ALLOWED_VALUES:
                verified["unbalanced_support"] = int(value)
    return verified


def _family_for_register(register, width=None) -> str | None:
    if register == 0x1110:
        return "operating_mode"
    if register == 0x1187:
        return ("passive_schedule_extended"
                if width == PASSIVE_EXTENDED_REGISTER_WIDTH
                else "passive_schedule")
    if register == REMOTE_POWER_BLOCK_ADDRESS:
        return "remote_power_block"
    if register == FEED_IN_LIMIT_ADDRESS:
        return "feed_in_limit"
    if register == REMOTE_ON_OFF_ADDRESS:
        return "remote_on_off"
    if register == PEAK_SHAVING_ADDRESS:
        return "peak_shaving_thresholds"
    if register == COMMAND_REGISTER_ADDRESS:
        return "unbalanced_support"
    return None


def _family_default_width(family: str | None) -> int | None:
    return {
        "operating_mode": 1,
        "passive_schedule": 6,
        "passive_schedule_extended": PASSIVE_EXTENDED_REGISTER_WIDTH,
        "remote_power_block": REMOTE_POWER_BLOCK_WIDTH,
        "feed_in_limit": FEED_IN_LIMIT_WIDTH,
        "remote_on_off": REMOTE_ON_OFF_WIDTH,
        "peak_shaving_thresholds": PEAK_SHAVING_WIDTH,
        "unbalanced_support": COMMAND_REGISTER_WIDTH,
    }.get(family)


def _family_for_command_type(command_type: str | None) -> str | None:
    return {
        "prepare_operating_mode_transition": "operating_mode",
        "prepare_combined_passive_target": "passive_schedule",
        "prepare_extended_passive_scheduling_block": "passive_schedule_extended",
        "prepare_remote_power_block": "remote_power_block",
        "prepare_ac_feed_in_limit_block": "feed_in_limit",
        "prepare_remote_on_off_control": "remote_on_off",
        "prepare_peak_shaving_thresholds_block": "peak_shaving_thresholds",
        "prepare_unbalanced_support_mode": "unbalanced_support",
        "prepare_unbalanced_support": "unbalanced_support",
    }.get(str(command_type or ""))


def _command_family_details(command: Mapping[str, Any]
                            ) -> tuple[str | None, int | None, int | None]:
    """Extract the reviewed register family from one audit command/event row."""
    if not isinstance(command, Mapping):
        return None, None, None
    register = width = None
    containers = [
        command.get("readback"),
        command.get("transmission_result"),
        command.get("simulated_transmission_result"),
        command.get("payload"),
        command,
    ]
    for container in containers:
        if not isinstance(container, Mapping):
            continue
        if register is None:
            candidate = container.get("register_address")
            if candidate is None:
                candidate = container.get("address")
            if isinstance(candidate, int) and not isinstance(candidate, bool) and \
                    0 <= candidate <= 0xFFFF:
                register = candidate
        if width is None:
            candidate = container.get("register_width")
            if candidate is None:
                candidate = container.get("width")
            if candidate is None:
                candidate = container.get("quantity")
            if isinstance(candidate, int) and not isinstance(candidate, bool) and \
                    candidate > 0:
                width = candidate
        if register is not None and width is not None:
            break
    command_type = command.get("command_type")
    if command_type is None:
        payload = command.get("payload")
        if isinstance(payload, Mapping):
            command_type = payload.get("command_type")
    family_hint = _family_for_command_type(command_type)
    if register is None and family_hint is not None:
        register = {
            "operating_mode": 0x1110,
            "passive_schedule": 0x1187,
            "passive_schedule_extended": 0x1187,
            "remote_power_block": REMOTE_POWER_BLOCK_ADDRESS,
            "feed_in_limit": FEED_IN_LIMIT_ADDRESS,
            "remote_on_off": REMOTE_ON_OFF_ADDRESS,
            "peak_shaving_thresholds": PEAK_SHAVING_ADDRESS,
            "unbalanced_support": COMMAND_REGISTER_ADDRESS,
        }.get(family_hint)
    if register == 0x1187 and width is None:
        readback = command.get("readback")
        payload = command.get("payload")
        for container in (readback, payload):
            if not isinstance(container, Mapping):
                continue
            raw_words = container.get("raw_words")
            if isinstance(raw_words, (list, tuple)) and len(raw_words) in (6, 10):
                width = len(raw_words)
                break
            decoded = container.get("decoded")
            if isinstance(decoded, Mapping) and (
                    "allowed_feed_in_w" in decoded or
                    "allowed_grid_import_w" in decoded):
                width = PASSIVE_EXTENDED_REGISTER_WIDTH
                break
    if width is None and family_hint is not None:
        width = _family_default_width(family_hint)
    family = _family_for_register(register, width) if register is not None else None
    if family is None and family_hint is not None:
        family = family_hint
    if width is None and family is not None:
        width = _family_default_width(family)
    if register is None and family is not None:
        register = {
            "operating_mode": 0x1110,
            "passive_schedule": 0x1187,
            "passive_schedule_extended": 0x1187,
            "remote_power_block": REMOTE_POWER_BLOCK_ADDRESS,
            "feed_in_limit": FEED_IN_LIMIT_ADDRESS,
            "remote_on_off": REMOTE_ON_OFF_ADDRESS,
            "peak_shaving_thresholds": PEAK_SHAVING_ADDRESS,
            "unbalanced_support": COMMAND_REGISTER_ADDRESS,
        }.get(family)
    return family, register, width


def _evidence_family_details(payload: Mapping[str, Any]
                             ) -> tuple[str | None, int | None, int | None]:
    if not isinstance(payload, Mapping):
        return None, None, None
    command = payload.get("command")
    if isinstance(command, Mapping):
        return _command_family_details(command)
    register = payload.get("register_address")
    if register is None:
        register = payload.get("address")
    width = payload.get("register_width")
    if width is None:
        width = payload.get("width")
    if width is None:
        width = payload.get("quantity")
    if register is not None and width is None:
        family = _family_for_register(register, width)
        width = _family_default_width(family)
    family = _family_for_register(register, width) if register is not None else None
    if family is None:
        family = _family_for_command_type(payload.get("command_type"))
        if register is None and family is not None:
            register = {
                "operating_mode": 0x1110,
                "passive_schedule": 0x1187,
                "passive_schedule_extended": 0x1187,
                "remote_power_block": REMOTE_POWER_BLOCK_ADDRESS,
                "feed_in_limit": FEED_IN_LIMIT_ADDRESS,
                "remote_on_off": REMOTE_ON_OFF_ADDRESS,
                "peak_shaving_thresholds": PEAK_SHAVING_ADDRESS,
                "unbalanced_support": COMMAND_REGISTER_ADDRESS,
            }.get(family)
        if width is None:
            width = _family_default_width(family)
    return family, register, width


def _capture_obligation_families(capture: Mapping[str, Any],
                                 verified: Mapping[str, Any] | None = None
                                 ) -> set[str]:
    """Obligations evidenced by capture ORIGINAL settings/differences and flags.

    Capture flags are treated as one additional signal only; immutable audit
    evidence is merged separately by derive_restoration_obligations_from_audit.
    """
    families: set[str] = set()
    if capture.get("extended_schedule_used"):
        families.add("passive_schedule_extended")
    if capture.get("feed_in_limit_used"):
        families.add("feed_in_limit")
    if capture.get("remote_on_off_used"):
        families.add("remote_on_off")
    if capture.get("peak_shaving_thresholds_used"):
        families.add("peak_shaving_thresholds")
    if capture.get("unbalanced_support_used"):
        families.add("unbalanced_support")
    if capture.get("remote_power_block_used"):
        families.add("remote_power_block")
    original = capture.get("original_values") or {}
    current = (verified if verified is not None else
               (capture.get("current_verified_values") or original))
    if isinstance(original, Mapping) and isinstance(current, Mapping):
        if any(original.get(field) != current.get(field)
               for field in ("allowed_feed_in_w", "allowed_grid_import_w")):
            families.add("passive_schedule_extended")
        if any(original.get(field) != current.get(field)
               for field in REMOTE_POWER_FIELDS):
            families.add("remote_power_block")
        if any(original.get(field) != current.get(field)
               for field in FEED_IN_LIMIT_FIELDS):
            families.add("feed_in_limit")
        if original.get(REMOTE_ON_OFF_FIELD) != current.get(REMOTE_ON_OFF_FIELD):
            families.add("remote_on_off")
        if any(original.get(field) != current.get(field)
               for field in PEAK_SHAVING_FIELDS):
            families.add("peak_shaving_thresholds")
        if original.get("unbalanced_support") != current.get("unbalanced_support"):
            families.add("unbalanced_support")
    return families


def _effective_capture(capture: Mapping[str, Any],
                       obligations: Mapping[str, Any]) -> dict[str, Any]:
    effective = dict(capture)
    families = set(obligations.get("families") or ())
    effective["extended_schedule_used"] = bool(
        capture.get("extended_schedule_used") or
        "passive_schedule_extended" in families)
    effective["feed_in_limit_used"] = bool(
        capture.get("feed_in_limit_used") or "feed_in_limit" in families)
    effective["remote_on_off_used"] = bool(
        capture.get("remote_on_off_used") or "remote_on_off" in families)
    effective["peak_shaving_thresholds_used"] = bool(
        capture.get("peak_shaving_thresholds_used") or
        "peak_shaving_thresholds" in families)
    effective["unbalanced_support_used"] = bool(
        capture.get("unbalanced_support_used") or
        "unbalanced_support" in families)
    effective["remote_power_block_used"] = bool(
        capture.get("remote_power_block_used") or
        "remote_power_block" in families)
    effective["restoration_obligations"] = sorted(families)
    effective["obligation_evidence_at"] = dict(
        obligations.get("family_evidence_at") or {})
    return effective


def derive_restoration_obligations_from_audit(
        capture: Mapping[str, Any], store) -> dict[str, Any]:
    """Derive every restoration register family touched per immutable audit.

    Sources are persisted physical audit commands and hash-chained physical
    events (attempt-prepared, completed, recovery writes), plus captured
    original settings. Mutable capture flags are only a conservative fallback,
    never the sole authority. Returns verified values, family obligations,
    per-family latest attempt timestamps and unresolved uncertain writes.
    """
    audit_session_id = capture["audit_session_id"]
    verified = derive_verified_from_audit(capture, store)
    families = set(_capture_obligation_families(capture, verified))
    attempted_at: dict[str, str] = {}
    command_at: dict[str, str] = {}
    uncertain: dict[tuple[int, int], dict[str, Any]] = {}

    def note_attempt(family, timestamp):
        if family and timestamp:
            previous = attempted_at.get(family)
            if previous is None or str(timestamp) > str(previous):
                attempted_at[family] = str(timestamp)

    def note_command(family, timestamp):
        if family and timestamp:
            previous = command_at.get(family)
            if previous is None or str(timestamp) > str(previous):
                command_at[family] = str(timestamp)

    def uncertain_entry(family, register, width, *, status, error_category,
                        recorded_at, action="unknown", source="audit"):
        return {
            "register_address": register,
            "register_width": width,
            "family": family,
            "action": action,
            "status": status,
            "error_category": error_category,
            "recorded_at": recorded_at,
            "source": source,
            "physical_transmission": True,
            "outcome_unknown": status == "PHYSICAL_WRITE_OUTCOME_UNKNOWN",
            "no_automatic_retry": True,
        }

    for row in store.physical_commands(audit_session_id):
        family, register, width = _command_family_details(row)
        if family is None:
            continue
        families.add(family)
        recorded_at = row.get("recorded_at")
        note_command(family, recorded_at)
        readback = row.get("readback")
        readback = readback if isinstance(readback, Mapping) else {}
        transmission = row.get("transmission_result")
        transmission = transmission if isinstance(transmission, Mapping) else {}
        physical = bool(row.get("physical_transmission") or
                        transmission.get("physical_transmission") is True)
        outcome_unknown = bool(transmission.get("outcome_unknown") is True)
        match = readback.get("match")
        key = (int(register), int(width)) if register is not None and width else None
        if key is None:
            continue
        if match is True and physical:
            uncertain.pop(key, None)
        elif outcome_unknown or match is False or (physical and match is not True):
            action = str(row.get("payload", {}).get("action")
                         if isinstance(row.get("payload"), Mapping) else
                         row.get("action") or "unknown")
            category = str(transmission.get("error_category") or
                           ("readback_mismatch" if match is False else
                            "unknown"))
            status = ("PHYSICAL_WRITE_OUTCOME_UNKNOWN" if outcome_unknown else
                      "PHYSICAL_READBACK_MISMATCH" if match is False else
                      "PHYSICAL_WRITE_FAILED_OR_UNCERTAIN")
            uncertain[key] = uncertain_entry(
                family, int(register), int(width), status=status,
                error_category=category, recorded_at=recorded_at,
                action=action, source="physical_command")
        elif not physical and not outcome_unknown and match is True:
            uncertain.pop(key, None)

    pending_attempts: dict[str, tuple[str, int, int, str]] = {}
    events = store.physical_events(audit_session_id)
    for event in events:
        event_type = event.get("event_type")
        payload = event.get("payload")
        payload = payload if isinstance(payload, Mapping) else {}
        created_at = event.get("created_at")
        request_id = payload.get("request_id")
        if event_type == "physical_command_attempt_prepared":
            family, register, width = _evidence_family_details(payload)
            if family is None:
                continue
            families.add(family)
            note_attempt(family, created_at)
            if request_id and register is not None and width is not None:
                pending_attempts[str(request_id)] = (
                    family, int(register), int(width), str(created_at))
        elif event_type == "physical_command_completed":
            family, register, width = _evidence_family_details(payload)
            attempt = pending_attempts.pop(str(request_id), None) \
                if request_id else None
            if family is None and attempt is not None:
                family, register, width = attempt[0], attempt[1], attempt[2]
            if family is None or register is None or width is None:
                continue
            families.add(family)
            readback = payload.get("readback")
            readback = readback if isinstance(readback, Mapping) else {}
            physical = payload.get("physical_transmission") is True
            outcome_unknown = payload.get("outcome_unknown") is True
            match = readback.get("match")
            key = (int(register), int(width))
            if match is True and physical:
                uncertain.pop(key, None)
            elif outcome_unknown or match is False or (physical and match is not True):
                uncertain[key] = uncertain_entry(
                    family, int(register), int(width),
                    status=("PHYSICAL_WRITE_OUTCOME_UNKNOWN" if outcome_unknown
                            else "PHYSICAL_READBACK_MISMATCH" if match is False
                            else "PHYSICAL_WRITE_FAILED_OR_UNCERTAIN"),
                    error_category=str(payload.get("error_category") or
                                       ("readback_mismatch" if match is False
                                        else "unknown")),
                    recorded_at=created_at,
                    action=str(payload.get("action") or "unknown"),
                    source="physical_event")
        elif event_type in (
                "physical_recovery_write_prepared",
                "physical_recovery_write_verified",
                "physical_recovery_write_failed_or_uncertain",
                "physical_recovery_readback_mismatch"):
            family, register, width = _evidence_family_details(payload)
            if family is None or register is None or width is None:
                continue
            families.add(family)
            note_attempt(family, created_at)
            key = (int(register), int(width))
            if event_type in ("physical_recovery_write_verified",):
                uncertain.pop(key, None)
            else:
                uncertain[key] = uncertain_entry(
                    family, int(register), int(width),
                    status=("PHYSICAL_WRITE_OUTCOME_UNKNOWN"
                            if payload.get("outcome_unknown") is True
                            else "PHYSICAL_WRITE_FAILED_OR_UNCERTAIN"),
                    error_category=str(payload.get("error_category") or
                                       "unknown"),
                    recorded_at=created_at, action="restore",
                    source="recovery_event")
    for request_id, (family, register, width, created_at) in pending_attempts.items():
        families.add(family)
        note_attempt(family, created_at)
        key = (int(register), int(width))
        if key not in uncertain:
            uncertain[key] = uncertain_entry(
                family, int(register), int(width),
                status="ATTEMPT_WITHOUT_COMPLETED_OUTCOME",
                error_category="outcome_unknown", recorded_at=created_at,
                source="physical_event")
    family_evidence_at = {}
    for family in families:
        family_evidence_at[family] = (attempted_at.get(family) or
                                      command_at.get(family))
    return {
        "verified": verified,
        "families": sorted(families),
        "family_evidence_at": family_evidence_at,
        "uncertain_writes": list(uncertain.values()),
    }


def prepare_authorization(capture, *, template_path, authorization_path,
                          operator, operator_on_site,
                          independent_shutdown_ready,
                          explicit_write_authorization, audit_path=None):
    """Create an owner-only exact-original grant; never transmit a command.

    When ``audit_path`` is supplied, restoration families/scopes are derived
    from the immutable audit chain rather than capture flags alone.
    """
    if (not operator_on_site or not independent_shutdown_ready or
            not explicit_write_authorization or not operator or len(operator) > 200):
        raise RecoveryRefused("Explicit on-site, independent-shutdown and write confirmations required")
    if audit_path is not None:
        audit_path = Path(audit_path)
        if not audit_path.is_file():
            raise RecoveryRefused("Existing audit database missing")
        store = ControlAuditStore(audit_path, read_only=True)
        try:
            if not store.verify_chain(capture["audit_session_id"]) or \
                    not store.verify_physical_chain(capture["audit_session_id"]):
                raise RecoveryRefused("Audit chain invalid")
            obligations = derive_restoration_obligations_from_audit(capture, store)
        finally:
            store.close()
    else:
        obligations = {
            "families": sorted(_capture_obligation_families(
                capture, capture.get("current_verified_values") or
                capture.get("original_values"))),
            "family_evidence_at": {},
            "uncertain_writes": [],
        }
    capture = _effective_capture(capture, obligations)
    template_path = Path(template_path)
    if template_path.stat().st_mode & 0o077:
        raise RecoveryRefused("Template must be owner-only")
    template = json.loads(template_path.read_text())
    required_template = {"gateway_address", "gateway_port", "gateway_channel",
                         "expected_serial_path", "command_token_file"}
    optional_template = {"device_id", "firmware", "protocol_version"}
    if not required_template.issubset(template) or \
            set(template) - required_template - optional_template:
        raise RecoveryRefused("Unexpected gateway template fields")
    validate_command_token_file(template["command_token_file"])
    original = capture["original_values"]
    schedule_fields = _capture_schedule_fields(capture)
    keys = ("energy_storage_mode", *schedule_fields)
    exact = {key: original[key] for key in keys}
    remote = _captured_remote_original(capture)
    if remote is not None:
        exact.update(remote)
    feed_in = _captured_feed_in_original(capture)
    if feed_in is not None:
        exact.update(feed_in)
    peak = _captured_peak_shaving_original(capture)
    if peak is not None:
        exact.update(peak)
    remote_on_off = _captured_remote_on_off_original(capture)
    if remote_on_off is not None:
        exact.update(remote_on_off)
    unbalanced = _captured_unbalanced_original(capture)
    if unbalanced is not None:
        exact.update(unbalanced)
    allowed_modes = _capture_operating_mode_allowed_values(capture)
    if exact["energy_storage_mode"] not in allowed_modes or any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in exact.values()):
        raise RecoveryRefused("Original has invalid mode or schedule words")
    extended = bool(capture.get("extended_schedule_used"))
    allowed_commands = [
        {"kind": "operating_mode", "register_address": 0x1110,
         "width": 1, "function_code": 16,
         "allowed_values": list(allowed_modes)},
        {"kind": ("passive_schedule_extended" if extended
                  else "passive_schedule"),
         "register_address": 0x1187,
         "width": (PASSIVE_EXTENDED_REGISTER_WIDTH if extended else 6),
         "function_code": 16,
         **{f"{name[:-2]}_{side}_w": exact[name]
            for name in schedule_fields for side in ("min", "max")},
         "require_blo_le_bup": True},
    ]
    if remote is not None:
        allowed_commands.append({
            "kind": "remote_power_block",
            "register_address": REMOTE_POWER_BLOCK_ADDRESS,
            "width": REMOTE_POWER_BLOCK_WIDTH, "function_code": 16,
            "field_bounds": {
                field: [remote[field], remote[field]]
                for field in REMOTE_POWER_FIELDS}})
    if feed_in is not None:
        allowed_commands.append({
            "kind": "feed_in_limit",
            "register_address": FEED_IN_LIMIT_ADDRESS,
            "width": FEED_IN_LIMIT_WIDTH, "function_code": 16,
            "field_bounds": {
                field: [feed_in[field], feed_in[field]]
                for field in FEED_IN_LIMIT_FIELDS}})
    if peak is not None:
        allowed_commands.append({
            "kind": "peak_shaving_thresholds",
            "register_address": PEAK_SHAVING_ADDRESS,
            "width": PEAK_SHAVING_WIDTH, "function_code": 16,
            "field_bounds": {
                field: [peak[field], peak[field]]
                for field in PEAK_SHAVING_FIELDS}})
    if remote_on_off is not None:
        allowed_commands.append({
            "kind": "remote_on_off",
            "register_address": REMOTE_ON_OFF_ADDRESS,
            "width": REMOTE_ON_OFF_WIDTH, "function_code": 16,
            "allowed_values": list(REMOTE_ON_OFF_ALLOWED_VALUES)})
    if unbalanced is not None:
        allowed_commands.append({
            "kind": "unbalanced_support",
            "register_address": COMMAND_REGISTER_ADDRESS,
            "width": COMMAND_REGISTER_WIDTH, "function_code": 16,
            "allowed_values": list(COMMAND_ALLOWED_VALUES)})
    device_id = capture.get("device_id")
    firmware = capture.get("firmware")
    protocol_version = capture.get("protocol_version")
    if not firmware or not protocol_version:
        if device_id == ARI_DEVICE_ID:
            firmware = firmware or "V120005"
            protocol_version = protocol_version or "01.36"
        elif device_id == LABOR_DEVICE_ID:
            firmware = firmware or "V112351"
            protocol_version = protocol_version or "01.08"
        else:
            raise RecoveryRefused(
                "Capture lacks device firmware/protocol identity for authorization")
    for key, expected in (("device_id", device_id), ("firmware", firmware),
                          ("protocol_version", protocol_version)):
        if template.get(key) is not None and template[key] != expected:
            raise RecoveryRefused(
                f"Gateway template {key} does not match captured device")
    template = {key: value for key, value in template.items()
                if key not in ("device_id", "firmware", "protocol_version")}
    verified_for_budget = capture.get("current_verified_values") or original
    schedule_changed_for_budget = any(
        verified_for_budget.get(field) != original.get(field)
        for field in schedule_fields)
    temporary_passive_for_budget = bool(
        schedule_changed_for_budget and
        verified_for_budget.get("energy_storage_mode") != 3 and
        original.get("energy_storage_mode") != 3)
    now = datetime.now(timezone.utc)
    auth = {
        **template, "authorization_id": "restoration-" + uuid.uuid4().hex,
        "operator": operator, "experiment_id": "recovery-" + capture["session_id"],
        "device_id": device_id, "firmware": firmware,
        "protocol_version": protocol_version, "purpose": "restore_only",
        "recovery_session_id": capture["session_id"],
        "recovery_snapshot_sha256": capture["snapshot_integrity_sha256"],
        "recovery_original": exact,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=15)).isoformat(),
        "max_commands": (RESTORATION_MAX_COMMANDS +
                         (1 if remote is not None else 0) +
                         (1 if feed_in is not None else 0) +
                         (1 if peak is not None else 0) +
                         (1 if remote_on_off is not None else 0) +
                         (1 if unbalanced is not None else 0) +
                         (1 if temporary_passive_for_budget else 0)),
        "max_session_duration_s": 600,
        "operator_on_site": True, "independent_shutdown_ready": True,
        "explicit_write_authorization": True, "function_code": 16,
        "allowed_commands": allowed_commands}
    _atomic_new(authorization_path, auth)
    validated = load_physical_command_authorization(authorization_path)
    if validated.purpose != "restore_only":
        raise RecoveryRefused("Restoration grant failed validation")
    return validated


def _gate(base, device_id: str, *, pause):
    path = f"/api/v1/devices/{device_id}/acquisition"
    if pause:
        before = _api(base, "GET", path)
        if before.get("requested") is not True:
            raise RecoveryRefused("Acquisition was already paused; ownership is unresolved")
        _api(base, "PUT", path, {"action": "pause"})
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            current = _api(base, "GET", path)
            if (current.get("requested") is False and
                    current.get("actual") == "paused" and
                    current.get("in_flight") == 0):
                return
            time.sleep(0.05)
        _api(base, "PUT", path, {"action": "resume"})
        raise RecoveryRefused("Acquisition did not pause and drain")
    else:
        _api(base, "PUT", path, {"action": "resume"})


class _SharedSnapshotOwnershipHandover:
    """Per-command local-acquisition manual lease for shared_snapshot devices."""

    def __init__(self, device):
        self.device = device
        self._client = None
        self._owner_id = None

    def acquire(self, owner_id: str, *, ttl_s: float, reason: str):
        if self._client is not None:
            raise RecoveryRefused("Local acquisition ownership lease is already held")
        from ari_sofar.local_acquisition.client import SnapshotClient
        client = SnapshotClient(
            getattr(self.device, "address", "127.0.0.1") or "127.0.0.1",
            port=int(getattr(self.device, "port", 18082) or 18082),
            token_file=getattr(self.device, "token_file", None),
            use_tls=bool(getattr(self.device, "use_tls", False)),
            ca_file=getattr(self.device, "ca_file", None),
            network_timeout_s=max(1.0, float(
                getattr(self.device, "network_timeout_s", 4.0) or 4.0)),
            expected_device_id=str(getattr(self.device, "id", "") or ""))
        try:
            result = client.acquire_ownership(
                "manual_control", owner_id, ttl_s=ttl_s, reason=reason,
                wait_timeout_s=3.0)
        except Exception:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            raise
        self._client = client
        self._owner_id = owner_id
        return result

    def release(self, owner_id: str | None = None):
        client, owner = self._client, self._owner_id
        if client is None:
            return None
        if owner_id is not None and owner_id != owner:
            raise RecoveryRefused(
                "Local acquisition ownership release owner mismatch")
        try:
            return client.release_ownership(owner, "manual_control")
        finally:
            self._client = None
            self._owner_id = None
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass


def production_local_ownership(config_path, *,
                               device_id: str = ARI_DEVICE_ID):
    """Return the shared-snapshot local-owner handover for recovery, if any."""
    settings = load_settings(config_path)
    device = get_device(settings, device_id)
    if getattr(device, "transport", None) != "shared_snapshot":
        return None
    return _SharedSnapshotOwnershipHandover(device)


def production_preflight(base, *, config_path, ems_config_path,
                         device_id: str = ARI_DEVICE_ID):
    """Re-use the command's exact safety evaluation with worker-refresh evidence."""
    settings = load_settings(config_path)
    ems = load_ems_config(ems_config_path)
    device = get_device(settings, device_id)
    queries = EvidenceQueries(settings.database)

    def check(address, capture, auth):
        if capture.get("device_id") != device.id or \
                auth.device_id != device.id or \
                (auth.firmware != (getattr(device, "firmware", "") or "") or
                 (getattr(device, "protocol_version", "") and
                  auth.protocol_version != device.protocol_version) or
                 (device.gateway_channel and
                  auth.gateway_channel != device.gateway_channel)):
            raise RecoveryRefused(
                "Configured physical target identity differs from captured device")
        if ((str(device.address).strip() not in ("", "SET_LOCALLY") and
             str(device.address).strip() != auth.gateway_address) or
                device.port != auth.gateway_port or
                (device.token_file and
                 Path(device.token_file).resolve() ==
                 Path(auth.command_token_file).resolve())):
            raise RecoveryRefused("Gateway endpoint or credential separation differs from active device")
        response = _api(base, "POST",
                        f"/api/v1/ems/devices/{device.id}/control/preflight-verification",
                        {"iterations": 1, "restoration_iterations": 0,
                         "refresh_wait_s": 15})
        if (response.get("request_status") != "success" or
                not response.get("all_telemetry_fresh")):
            raise RecoveryRefused("Single-owner read-only preflight acquisition not fresh")
        options = ems.validation.validation_options()
        options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
        if getattr(device, "transport", None) == "shared_snapshot":
            from ari_sofar.control.shared_frame import OwnerFrame, overlay
            from ari_sofar.runtime import load_device_catalogue
            catalogue = load_device_catalogue(settings, device, config_path)
            runtime = SimpleNamespace(
                queries=queries, catalogues={device.id: catalogue})
            frame = OwnerFrame(runtime, device, partial=True).frame_for_device(
                device, now=iso_now(), validation_options=options)
            owner_session = (
                frame.metadata.get("owner_session")
                if isinstance(getattr(frame, "metadata", None), Mapping)
                else None)
            if isinstance(owner_session, str) and owner_session.strip():
                capture["_recovery_preflight_gateway_session_id"] = \
                    owner_session.strip()
            evidence = overlay(
                read_persisted_control_evidence(queries.path, device.id),
                frame)
        else:
            frame = ProductionMeasurementAdapter(queries).frame_for_device(
                device, now=iso_now(), validation_options=options)
            evidence = read_persisted_control_evidence(
                queries.path, device.id)
        recovery_mode = capture.get("recovery_verified_mode_readback")
        if isinstance(recovery_mode, Mapping):
            apply_mode_evidence(
                frame, verified=recovery_mode,
                last_change_at=recovery_mode.get("observed_at"))
        original = capture["original_values"]
        verified = capture["current_verified_values"]
        if address == REMOTE_POWER_BLOCK_ADDRESS:
            remote_original = {field: original[field]
                               for field in REMOTE_POWER_FIELDS}
            remote_current = {field: verified[field]
                              for field in REMOTE_POWER_FIELDS}
            result = evaluate_remote_power_block_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                original_value=remote_original,
                proposed_value=remote_original,
                current_value=remote_current,
                changes={field: {"original": remote_current[field],
                                 "proposed": remote_original[field]}
                         for field in REMOTE_POWER_FIELDS
                         if remote_current[field] != remote_original[field]},
                action="restore")
        elif address == FEED_IN_LIMIT_ADDRESS:
            feed_original = {field: original[field]
                             for field in FEED_IN_LIMIT_FIELDS}
            feed_current = {field: verified[field]
                            for field in FEED_IN_LIMIT_FIELDS}
            result = evaluate_feed_in_limit_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                original_value=feed_original,
                proposed_value=feed_original,
                current_value=feed_current,
                changes={field: {"original": feed_current[field],
                                 "proposed": feed_original[field]}
                         for field in FEED_IN_LIMIT_FIELDS
                         if feed_current[field] != feed_original[field]},
                action="restore")
        elif address == PEAK_SHAVING_ADDRESS:
            peak_original = {field: original[field]
                             for field in PEAK_SHAVING_FIELDS}
            peak_current = {field: verified[field]
                            for field in PEAK_SHAVING_FIELDS}
            result = evaluate_peak_shaving_thresholds_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                original_value=peak_original,
                proposed_value=peak_original,
                current_value=peak_current,
                changes={field: {"original": peak_current[field],
                                 "proposed": peak_original[field]}
                         for field in PEAK_SHAVING_FIELDS
                         if peak_current[field] != peak_original[field]},
                action="restore")
        elif address == REMOTE_ON_OFF_ADDRESS:
            remote_on_off_original = original[REMOTE_ON_OFF_FIELD]
            remote_on_off_current = verified[REMOTE_ON_OFF_FIELD]
            result = evaluate_remote_on_off_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                original_value=remote_on_off_original,
                proposed_value=remote_on_off_original,
                current_value=remote_on_off_current,
                changes={REMOTE_ON_OFF_FIELD: {
                    "original": remote_on_off_current,
                    "proposed": remote_on_off_original}},
                action="restore")
        elif address == COMMAND_REGISTER_ADDRESS:
            unbalanced_original = original["unbalanced_support"]
            unbalanced_current = verified["unbalanced_support"]
            result = evaluate_unbalanced_support_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                original_value=unbalanced_original,
                proposed_value=unbalanced_original,
                current_value=unbalanced_current,
                changes={"unbalanced_support": {
                    "original": unbalanced_current,
                    "proposed": unbalanced_original}},
                action="restore")
        elif address == 0x1187:
            ext_scope = auth.scope_for(0x1187, PASSIVE_EXTENDED_REGISTER_WIDTH)
            extended = bool(capture.get("extended_schedule_used") or
                            (ext_scope is not None and
                             ext_scope.kind == "passive_schedule_extended"))
            fields = (PASSIVE_EXTENDED_FIELDS if extended
                      else ("gdes_w", "blo_w", "bup_w"))
            current = {key: verified[key] for key in fields}
            target = {key: original[key] for key in current}
            result = evaluate_passive_schedule_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                current_value=current, proposed_value=target,
                original_value=target, current_mode=3,
                changes={key: {"original": current[key], "proposed": target[key]}
                         for key in current if current[key] != target[key]},
                action="restore", extended=extended)
        else:
            result = evaluate_operating_mode_preflight(
                frame=frame, evidence=evidence, device_id=device.id,
                firmware=getattr(device, "firmware", "") or "",
                protocol_version=getattr(device, "protocol_version", "") or None,
                gateway_channel=getattr(device, "gateway_channel", "") or None,
                authorization=auth,
                original_value=original["energy_storage_mode"],
                proposed_value=original["energy_storage_mode"],
                current_value=verified["energy_storage_mode"], action="restore",
                allowed_mode_values=_capture_operating_mode_allowed_values(capture),
                changes={"energy_storage_mode": {
                    "original": verified["energy_storage_mode"],
                    "proposed": original["energy_storage_mode"]}})
        if not result["ready"]:
            raise RecoveryRefused(
                "Command-specific restoration preflight blocked: " +
                ",".join(result["blocker_codes"]))
    return check


def recover(capture, *, base, authorization_path, audit_path, journal_path,
            preflight_check, local_ownership=None):
    """Execute at most two exact-original FC16 commands under fresh checks.

    ``preflight_check`` must return a fresh, command-specific safety evaluation
    or raise. It is intentionally injected for offline/synthetic verification.
    ``local_ownership``, when supplied for shared_snapshot installations, is
    acquired for each protected command window after fresh preflight and before
    the direct gateway readback/write, then released before Viewer acquisition
    is resumed.
    """
    state = _live_session(base, capture)
    if state.get("physical_write_authorized"):
        raise RecoveryRefused("Experimental write authorization is still active")
    auth = load_physical_command_authorization(authorization_path)
    audit_path = Path(audit_path)
    if not audit_path.is_file():
        raise RecoveryRefused("Existing audit database missing")
    store = ControlAuditStore(audit_path)
    try:
        if not store.verify_chain(capture["audit_session_id"]) or \
                not store.verify_physical_chain(capture["audit_session_id"]):
            raise RecoveryRefused("Audit chain invalid")
        obligations = derive_restoration_obligations_from_audit(capture, store)
    finally:
        store.close()
    capture = _effective_capture(dict(capture), obligations)
    capture["current_verified_values"] = dict(obligations["verified"])
    exact = _capture_exact_original(capture)
    if (auth is None or auth.purpose != "restore_only" or
            auth.recovery_session_id != capture["session_id"] or
            auth.recovery_snapshot_sha256 != capture["snapshot_integrity_sha256"] or
            auth.recovery_original != exact):
        raise RecoveryRefused(
            "Restoration-only grant is not bound to this captured session or "
            "audit-derived restoration obligations; prepare a fresh grant with "
            "the immutable audit evidence")
    client = PhysicalCommandClient(
        address=auth.gateway_address, port=auth.gateway_port,
        gateway_channel=auth.gateway_channel, slave_id=1,
        device_id=auth.device_id, firmware=auth.firmware,
        protocol_version=auth.protocol_version,
        token_file=auth.command_token_file,
        command_scopes=auth.command_scopes)
    extended = bool(capture.get("extended_schedule_used"))
    if extended:
        expected_schedule = encode_passive_scheduling(
            exact["gdes_w"], exact["blo_w"], exact["bup_w"],
            exact["allowed_feed_in_w"], exact["allowed_grid_import_w"])
        schedule_width = PASSIVE_EXTENDED_REGISTER_WIDTH
    else:
        expected_schedule = encode_passive_setpoints(
            exact["gdes_w"], exact["blo_w"], exact["bup_w"])
        schedule_width = 6
    verified = capture["current_verified_values"]
    steps = []
    post_verify_steps: dict[int, list[tuple[str, int, int, list[int]]]] = {}
    remote = _captured_remote_original(capture)
    if remote is not None:
        verified_remote = {field: verified.get(field)
                           for field in REMOTE_POWER_FIELDS}
        if any(isinstance(value, bool) or not isinstance(value, int)
               for value in verified_remote.values()):
            raise RecoveryRefused(
                "Verified remote power block is incomplete; cannot reconcile")
        try:
            expected_before_remote = encode_remote_power_block(verified_remote)
            target_remote = encode_remote_power_block(remote)
        except Exception as exc:
            raise RecoveryRefused(
                f"Remote power block cannot be encoded for restoration: {exc}") from exc
        steps.append((REMOTE_POWER_BLOCK_ADDRESS, REMOTE_POWER_BLOCK_WIDTH,
                      expected_before_remote, target_remote))
    feed_in = _captured_feed_in_original(capture)
    if feed_in is not None:
        verified_feed = {field: verified.get(field)
                         for field in FEED_IN_LIMIT_FIELDS}
        if any(isinstance(value, bool) or not isinstance(value, int)
               for value in verified_feed.values()):
            raise RecoveryRefused(
                "Verified feed-in limit block is incomplete; cannot reconcile")
        try:
            expected_before_feed = encode_feed_in_limit_block(verified_feed)
            target_feed = encode_feed_in_limit_block(feed_in)
        except Exception as exc:
            raise RecoveryRefused(
                f"Feed-in limit block cannot be encoded for restoration: {exc}") from exc
        steps.append((FEED_IN_LIMIT_ADDRESS, FEED_IN_LIMIT_WIDTH,
                      expected_before_feed, target_feed))
    peak = _captured_peak_shaving_original(capture)
    peak_step = None
    if peak is not None:
        verified_peak = {field: verified.get(field)
                         for field in PEAK_SHAVING_FIELDS}
        if not peak_shaving_values_in_manufacturer_range(verified_peak):
            raise RecoveryRefused(
                "Verified Peak Shaving threshold state is incomplete or "
                "outside manufacturer-safe range; cannot reconcile")
        try:
            expected_before_peak = encode_peak_shaving_block(verified_peak)
            target_peak = encode_peak_shaving_block(peak)
        except Exception as exc:
            raise RecoveryRefused(
                f"Peak Shaving thresholds cannot be encoded for restoration: {exc}") from exc
        peak_step = (PEAK_SHAVING_ADDRESS, PEAK_SHAVING_WIDTH,
                     expected_before_peak, target_peak)
    remote_on_off = _captured_remote_on_off_original(capture)
    restoring_from_remote_stop = False
    remote_on_off_step_index = None
    if remote_on_off is not None:
        verified_remote_on_off = verified.get(REMOTE_ON_OFF_FIELD)
        if verified_remote_on_off not in REMOTE_ON_OFF_ALLOWED_VALUES:
            raise RecoveryRefused(
                "Verified remote on/off value is incomplete; cannot reconcile")
        target_remote_on_off = remote_on_off[REMOTE_ON_OFF_FIELD]
        restoring_from_remote_stop = bool(
            verified_remote_on_off == 0 and target_remote_on_off == 1)
        remote_on_off_step_index = len(steps)
        steps.append((REMOTE_ON_OFF_ADDRESS, REMOTE_ON_OFF_WIDTH,
                      [int(verified_remote_on_off)],
                      [int(target_remote_on_off)]))
    unbalanced = _captured_unbalanced_original(capture)
    unbalanced_step = None
    if unbalanced is not None:
        verified_unbalanced = verified.get("unbalanced_support")
        if (isinstance(verified_unbalanced, bool) or
                verified_unbalanced not in COMMAND_ALLOWED_VALUES):
            raise RecoveryRefused(
                "Verified Unbalanced Support state is incomplete; cannot reconcile")
        unbalanced_step = (
            COMMAND_REGISTER_ADDRESS, COMMAND_REGISTER_WIDTH,
            [int(verified_unbalanced)],
            [int(unbalanced["unbalanced_support"])])
    if extended:
        verified_schedule = encode_passive_scheduling(
            verified["gdes_w"], verified["blo_w"], verified["bup_w"],
            verified.get("allowed_feed_in_w", exact["allowed_feed_in_w"]),
            verified.get("allowed_grid_import_w", exact["allowed_grid_import_w"]))
    else:
        verified_schedule = encode_passive_setpoints(
            verified["gdes_w"], verified["blo_w"], verified["bup_w"])
    schedule_changed = verified_schedule != expected_schedule
    original_mode = exact["energy_storage_mode"]
    verified_mode = verified["energy_storage_mode"]
    schedule_step = (0x1187, schedule_width, verified_schedule,
                     expected_schedule)
    mode_step = (0x1110, 1, [verified_mode], [original_mode])
    if restoring_from_remote_stop:
        # Power-on restoration from an operational stop must not require
        # unchanged schedule/mode preflights that assume grid-connected state 2.
        # Include verification-only readbacks for unchanged families in the
        # same paused serial window so restoration still proves every family.
        if verified_schedule != expected_schedule:
            steps.append(schedule_step)
        else:
            if remote_on_off_step_index is not None:
                post_verify_steps.setdefault(
                    remote_on_off_step_index, []).append(
                    ("passive_schedule", 0x1187, schedule_width,
                     list(expected_schedule)))
        if verified["energy_storage_mode"] != exact["energy_storage_mode"]:
            steps.append(mode_step)
        else:
            if remote_on_off_step_index is not None:
                post_verify_steps.setdefault(
                    remote_on_off_step_index, []).append(
                    ("operating_mode", 0x1110, 1,
                     [int(exact["energy_storage_mode"])]))
    else:
        if schedule_changed and verified_mode != 3:
            if original_mode == 3:
                # Restore Passive first; it is also the schedule prerequisite.
                steps.append((0x1110, 1, [verified_mode], [3]))
                steps.append(schedule_step)
                steps.append(mode_step)
            else:
                # Schedule writes require Passive mode. Insert an explicit
                # temporary Passive transition before restoring the schedule
                # and the captured original Self-use/other mode.
                steps.append((0x1110, 1, [verified_mode], [3]))
                steps.append(schedule_step)
                steps.append((0x1110, 1, [3], [original_mode]))
        else:
            steps.extend([schedule_step, mode_step])
    if peak_step is not None:
        # Ordered after mode restoration by design.
        steps.append(peak_step)
    if unbalanced_step is not None:
        steps.append(unbalanced_step)
    _atomic_new(journal_path, {
        "contract": "ari_restoration_recovery_attempt_v1",
        "session_id": capture["session_id"],
        "device_id": capture["device_id"],
        "capture_sha256": capture["capture_sha256"],
        "authorization_id": auth.authorization_id,
        "status": "started", "physical_transmission": False})
    journal_events = str(journal_path) + ".events.jsonl"
    _new_journal(journal_events, {"event": "recovery_started",
                                  "at": datetime.now(timezone.utc).isoformat()})
    acquired_ownership = False
    owner_id = (
        f"recovery-restoration:{capture['session_id']}:"
        f"{uuid.uuid4().hex[:8]}")
    ownership_ttl_s = min(
        3600.0,
        max(120.0, float(auth.max_session_duration_s) + 60.0))
    acquire_ownership = getattr(client, "acquire_ownership", None)
    if callable(acquire_ownership):
        try:
            acquire_ownership(
                owner_id=owner_id, mode="manual_control",
                ttl_s=ownership_ttl_s,
                reason="explicit restoration recovery")
            acquired_ownership = True
        except Exception as exc:
            _journal(journal_events, {
                "event": "recovery_ownership_handover_failed",
                "error": str(exc),
                "error_category": getattr(exc, "category", type(exc).__name__),
                "at": datetime.now(timezone.utc).isoformat()})
            raise RecoveryRefused(
                f"Gateway command ownership handover failed: {exc}") from exc
    try:
        try:
            _recover_steps(
                capture, base=base, audit_path=audit_path,
                authorization_path=authorization_path, auth=auth,
                client=client, steps=steps, expected_schedule=expected_schedule,
                verified=verified, preflight_check=preflight_check,
                journal_events=journal_events,
                post_verify_steps=post_verify_steps,
                local_ownership=local_ownership,
                local_ownership_owner_id=owner_id,
                local_ownership_ttl_s=ownership_ttl_s)
        except RecoveryRefused as exc:
            _journal(journal_events, {
                "event": "recovery_stopped_or_failed", "error": str(exc),
                "at": datetime.now(timezone.utc).isoformat()})
            raise
    finally:
        if acquired_ownership:
            release_ownership = getattr(client, "release_ownership", None)
            if callable(release_ownership):
                try:
                    release_ownership(reason="restoration recovery finished")
                except Exception:
                    pass
    _journal(journal_events, {"event": "restoration_physically_verified",
                              "at": datetime.now(timezone.utc).isoformat()})
    retained_candidate = {
        field: verified.get(field) for field in PEAK_SHAVING_FIELDS}
    retain_event_required = bool(
        _capture_peak_shaving_class_b(capture) and
        (capture.get("peak_shaving_thresholds_used") or
         (_capture_peak_shaving_retention_selected(capture) and
          peak_shaving_values_in_manufacturer_range(retained_candidate))))
    if retain_event_required:
        original = capture["original_values"]
        retained = retained_candidate
        if not peak_shaving_values_in_manufacturer_range(retained):
            raise RecoveryRefused(
                "Classification-B retained Peak Shaving thresholds are "
                "incomplete/outside manufacturer-safe range")
        retention = {
            "classification": capture.get("peak_restoration_classification"),
            "persistent_configuration_accepted": True,
            "persistent_retention_selected": _capture_peak_shaving_retention_selected(
                capture),
            "decision_reference": capture.get(
                "peak_shaving_decision_reference"),
            "mode_restoration_performed": True,
            "original_mode_verified": True,
            "original_thresholds": {
                field: original.get(field) for field in PEAK_SHAVING_FIELDS},
            "retained_thresholds": dict(retained),
            "threshold_restoration_performed": False,
            "threshold_write_issued": False,
            "persistent_configuration_distinct_from_experimental_commands": True,
            "physical_transmission": False,
        }
        _journal(journal_events, {
            "event": "persistent_peak_shaving_thresholds_retained",
            "at": datetime.now(timezone.utc).isoformat(),
            **retention})
        store = ControlAuditStore(Path(audit_path))
        try:
            store.record_physical_event(
                capture["audit_session_id"],
                "persistent_peak_shaving_thresholds_retained",
                {**retention,
                 "restoration_verified": True,
                 "summary": ("Classification B recovery: original operating "
                             "mode restored and persistent thresholds retained"),
                 "display_label": "Persistent thresholds retained"})
        finally:
            store.close()
    current_auth = load_physical_command_authorization(authorization_path)
    if current_auth is not None and current_auth.authorization_id == auth.authorization_id:
        Path(authorization_path).unlink()
        _journal(journal_events, {
            "event": "restoration_authorization_revoked",
            "authorization_id": auth.authorization_id,
            "at": datetime.now(timezone.utc).isoformat()})
    return True


def _load_current_recovery_authorization(
        authorization_path, auth,
        capture: Mapping[str, Any]):
    """Reload and validate the restoration grant immediately before use."""
    current_auth = load_physical_command_authorization(authorization_path)
    if current_auth is None:
        raise RecoveryRefused(
            "Restoration grant was removed, changed, or revoked")
    now = datetime.now(timezone.utc)
    try:
        issued = datetime.fromisoformat(current_auth.issued_at)
        expires = datetime.fromisoformat(current_auth.expires_at)
        if issued.tzinfo is None:
            issued = issued.replace(tzinfo=timezone.utc)
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
    except (AttributeError, TypeError, ValueError):
        raise RecoveryRefused(
            "Restoration grant timestamps are invalid or missing")
    if (current_auth.authorization_id != auth.authorization_id or
            current_auth.purpose != "restore_only" or
            current_auth.recovery_session_id != capture.get("session_id") or
            current_auth.recovery_snapshot_sha256 !=
            capture.get("snapshot_integrity_sha256") or
            current_auth.recovery_original != auth.recovery_original or
            now >= expires.astimezone(timezone.utc) or
            (now - issued.astimezone(timezone.utc)).total_seconds() >
            current_auth.max_session_duration_s):
        raise RecoveryRefused(
            "Restoration grant expired, changed, revoked, or exceeded its "
            "own duration")
    return current_auth


def _recover_steps(capture, *, base, audit_path, authorization_path, auth,
                   client, steps, expected_schedule, verified,
                   preflight_check, journal_events,
                   post_verify_steps=None, local_ownership=None,
                   local_ownership_owner_id=None,
                   local_ownership_ttl_s=None):
    post_verify_steps = post_verify_steps or {}
    schedule_restored = not any(
        address == 0x1187 and list(target) == list(expected_schedule) and
        list(expected_before) != list(expected_schedule)
        for address, _width, expected_before, target in steps)
    for step_index, (address, width, expected_before, target) in enumerate(steps):
        current_auth = _load_current_recovery_authorization(
            authorization_path, auth, capture)
        _live_session(base, capture)
        preflight_check(address, capture, current_auth)
        paused = False
        local_acquired = False
        try:
            _gate(base, capture["device_id"], pause=True)
            paused = True
            if local_ownership is not None:
                try:
                    local_ownership.acquire(
                        local_ownership_owner_id,
                        ttl_s=local_ownership_ttl_s,
                        reason=("explicit restoration recovery "
                                f"0x{address:04X}"))
                except Exception as exc:
                    _journal(journal_events, {
                        "event": "recovery_local_ownership_handover_failed",
                        "address": address,
                        "error": str(exc),
                        "error_category": getattr(
                            exc, "category", type(exc).__name__),
                        "at": datetime.now(timezone.utc).isoformat()})
                    raise RecoveryRefused(
                        "Local acquisition ownership handover failed: "
                        f"{exc}") from exc
                local_acquired = True
                _journal(journal_events, {
                    "event": "recovery_local_ownership_acquired",
                    "address": address,
                    "mode": "manual_control",
                    "at": datetime.now(timezone.utc).isoformat()})
            current_auth = _load_current_recovery_authorization(
                authorization_path, auth, capture)
            _live_session(base, capture)
            before = client.readback(register_address=address, register_width=width)
            owner_session = capture.get("_recovery_preflight_gateway_session_id")
            if owner_session and before.get("gateway_session_id") != owner_session:
                raise RecoveryRefused(
                    "Gateway session changed since preflight; refusing write")
            raw = before["raw_words"]
            if raw != expected_before and raw != target:
                raise RecoveryRefused(
                    f"Pre-write 0x{address:04X} does not match verified state or original")
            if address == 0x1187 and raw != target and \
                    verified["energy_storage_mode"] != 3:
                raise RecoveryRefused("Schedule restoration requires verified Passive mode")
            if raw != target:
                current_auth = _load_current_recovery_authorization(
                    authorization_path, auth, capture)
                _journal(journal_events, {"event": "write_prepared",
                                          "address": address, "target": target,
                                          "at": datetime.now(timezone.utc).isoformat()})
                store = ControlAuditStore(audit_path)
                try:
                    store.record_physical_event(
                        capture["audit_session_id"],
                        "physical_recovery_write_prepared",
                        {"address": address, "width": width,
                         "expected_before": expected_before, "target": target,
                         "authorization_id": auth.authorization_id,
                         "physical_transmission": False})
                finally:
                    store.close()
                try:
                    outcome = client.write_words(
                        target, register_address=address, register_width=width)
                except Exception as exc:
                    _journal(journal_events, {
                        "event": "write_failed_or_uncertain",
                        "address": address, "target": target,
                        "error_category": getattr(exc, "category", type(exc).__name__),
                        "outcome_unknown": bool(getattr(exc, "outcome_unknown", False)),
                        "at": datetime.now(timezone.utc).isoformat()})
                    store = ControlAuditStore(audit_path)
                    try:
                        store.record_physical_event(
                            capture["audit_session_id"],
                            "physical_recovery_write_failed_or_uncertain",
                            {"address": address, "width": width, "target": target,
                             "error_category": getattr(exc, "category", type(exc).__name__),
                             "outcome_unknown": bool(getattr(exc, "outcome_unknown", False)),
                             "write_acknowledged": bool(getattr(
                                 exc, "write_acknowledged", False)),
                             "physical_transmission": bool(getattr(
                                 exc, "physical_transmission", False)),
                             "authorization_id": auth.authorization_id,
                             "no_automatic_retry": True})
                    finally:
                        store.close()
                    raise RecoveryRefused(
                        f"0x{address:04X} write failed or outcome uncertain; "
                        f"no retry transmitted: {exc}") from exc
                if outcome.get("readback_raw_words") != target or \
                        outcome.get("readback_match") is not True:
                    _journal(journal_events, {
                        "event": "write_readback_mismatch",
                        "address": address, "target": target,
                        "readback_raw_words": outcome.get("readback_raw_words"),
                        "request_id": outcome.get("request_id"),
                        "at": datetime.now(timezone.utc).isoformat()})
                    store = ControlAuditStore(audit_path)
                    try:
                        store.record_physical_event(
                            capture["audit_session_id"],
                            "physical_recovery_readback_mismatch",
                            {"address": address, "width": width, "target": target,
                             "readback_raw_words": outcome.get("readback_raw_words"),
                             "request_id": outcome.get("request_id"),
                             "authorization_id": auth.authorization_id,
                             "physical_transmission": True,
                             "no_automatic_retry": True})
                    finally:
                        store.close()
                    raise RecoveryRefused(
                        f"0x{address:04X} gateway immediate FC03 verification failed")
                _journal(journal_events, {"event": "write_verified",
                                          "address": address, "target": target,
                                          "request_id": outcome.get("request_id"),
                                          "at": datetime.now(timezone.utc).isoformat()})
                store = ControlAuditStore(audit_path)
                try:
                    store.record_physical_event(
                        capture["audit_session_id"], "physical_recovery_write_verified",
                        {"address": address, "width": width, "target": target,
                         "request_id": outcome.get("request_id"),
                         "physical_transmission": True})
                finally:
                    store.close()
            after = client.readback(register_address=address, register_width=width)
            if after["raw_words"] != target:
                raise RecoveryRefused(f"0x{address:04X} final readback differs")
            if address == 0x1187 and list(target) == list(expected_schedule):
                schedule_restored = True
            if address == 0x1110:
                if schedule_restored:
                    schedule_after_mode = client.readback(
                        register_address=0x1187,
                        register_width=len(expected_schedule))
                    if schedule_after_mode["raw_words"] != expected_schedule:
                        raise RecoveryRefused(
                            "Schedule changed after Self-use transition")
                mode_observed_at = datetime.now(timezone.utc).isoformat()
                mode_value = int(target[0])
                verified["energy_storage_mode"] = mode_value
                capture["current_verified_values"] = dict(verified)
                capture["recovery_verified_mode_readback"] = {
                    "value": mode_value,
                    "observed_at": mode_observed_at,
                    "source": "fresh_gateway_fc03_recovery_readback",
                    "raw_words": [mode_value],
                }
            _journal(journal_events, {"event": "step_readback_verified",
                                      "address": address, "target": target,
                                      "at": datetime.now(timezone.utc).isoformat()})
            for label, verify_address, verify_width, verify_target in \
                    post_verify_steps.get(step_index, []):
                check = client.readback(
                    register_address=verify_address,
                    register_width=verify_width)
                if list(check.get("raw_words") or []) != list(verify_target):
                    raise RecoveryRefused(
                        f"Fresh {label} verification readback at "
                        f"0x{verify_address:04X} differs from captured original")
                _journal(journal_events, {
                    "event": "post_step_readback_verified",
                    "family": label,
                    "address": verify_address,
                    "target": verify_target,
                    "at": datetime.now(timezone.utc).isoformat()})
        finally:
            if local_acquired:
                try:
                    local_ownership.release(local_ownership_owner_id)
                except Exception as exc:
                    _journal(journal_events, {
                        "event": "recovery_local_ownership_release_failed",
                        "address": address,
                        "error": str(exc),
                        "error_category": getattr(
                            exc, "category", type(exc).__name__),
                        "at": datetime.now(timezone.utc).isoformat()})
                else:
                    _journal(journal_events, {
                        "event": "recovery_local_ownership_released",
                        "address": address,
                        "at": datetime.now(timezone.utc).isoformat()})
            if paused:
                _gate(base, capture["device_id"], pause=False)
