"""Read-only canonical Activity Log over persisted control/physical evidence.

The audit database stores two hash-chained event streams plus physical command
rows.  The Activity Log keeps every original identity and hash, folds the
per-command physical-audit bookkeeping events into the canonical command row,
and adds independently observed operating-state/fault transitions from the
persisted measurement database.  Nothing here transmits to, or writes to, a
device or database.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterable, Mapping

from ari_sofar.ems.models import parse_timestamp


ACTIVITY_CONTRACT = "interactive_activity_log_v1"
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 200
MEASUREMENT_LINK_WINDOW_SECONDS = 300
MAX_ACTIVITY_EXPORT_EVENTS = 5000

CATEGORY_LABELS = {
    "session": "Session",
    "authorization": "Authorization",
    "configuration": "Configuration / proposal",
    "review": "Command review",
    "apply": "Apply request (software)",
    "restore": "Restore request (software)",
    "physical_command": "Physical command",
    "command_refusal": "Command refusal",
    "restoration": "Restoration",
    "acquisition": "Acquisition hold",
    "recovery": "Recovery",
    "observed_state": "Observed inverter state",
    "fault": "Observed fault",
    "warning": "Warning",
    "other": "Other audit event",
}

RESULT_LABELS = {
    "verified": "Verified",
    "failed": "Failed",
    "rejected": "Rejected / refused",
    "unverified": "Unverified / uncertain",
    "warning": "Warning",
    "info": "Informational",
}

EVENT_CLASS_LABELS = {
    "physical_command": "Physical command",
    "physical_event": "Physical audit event",
    "software_event": "Software audit event",
    "observed_state": "Observed measurement",
}

LAYER_LABELS = {
    "physical": "Physical",
    "software": "Software",
    "observed": "Independently observed",
}

CONTROL_CATEGORIES = {
    "interactive_control_session_requested": "session",
    "interactive_control_session_ended": "session",
    "interactive_control_proposal_updated": "configuration",
    "interactive_control_research_envelope_updated": "configuration",
    "interactive_control_command_reviewed": "review",
    "interactive_control_apply_requested": "apply",
    "interactive_control_restore_requested": "restore",
    "interactive_control_continuous_acquisition_started": "acquisition",
    "interactive_control_continuous_acquisition_stopped": "acquisition",
    "interactive_control_preset_started": "apply",
    "interactive_control_preset_stage_started": "apply",
    "interactive_control_preset_stage_completed": "apply",
    "interactive_control_preset_completed": "apply",
    "interactive_control_preset_failed": "apply",
    "interactive_control_preset_cancelled": "apply",
    "interactive_control_preset_cancel_requested": "apply",
}

PHYSICAL_CATEGORIES = {
    "physical_session_original_snapshot_preserved": "session",
    "physical_restoration_sequence_completed": "restoration",
    "physical_command_refused": "command_refusal",
    "physical_restoration_authorization_renewed": "authorization",
    "physical_recovery_original_reconciled": "recovery",
    "physical_recovery_write_prepared": "recovery",
    "physical_recovery_write_verified": "recovery",
}

COMMAND_EVENT_TYPES = {
    "physical_command_attempt_prepared",
    "physical_command_completed",
    "physical_command_verification_recorded",
}

REGISTER_REG = {
    "prepare_operating_mode_transition": "0x1110",
    "prepare_combined_passive_target": "0x1187",
    "prepare_remote_power_block": "0x1105",
    "prepare_feed_in_limit_block": "0x1023",
    "prepare_remote_on_off_control": "0x1104",
    "prepare_unbalanced_support_mode": "0x1038",
}


def _json(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _dict(value: Any) -> dict[str, Any]:
    parsed = _json(value)
    return parsed if isinstance(parsed, dict) else {}


def _list(value: Any) -> list[Any]:
    parsed = _json(value)
    return parsed if isinstance(parsed, list) else []


def _labelize(value: str) -> str:
    return str(value or "").replace("_", " ").strip().capitalize()


def _result_heuristic(status: Any = None, *, error_category: Any = None,
                      outcome_unknown: bool = False) -> str:
    text = str(status or "").upper()
    error = str(error_category or "").lower()
    if outcome_unknown or "OUTCOME_UNKNOWN" in text or "UNCERTAIN" in text:
        return "unverified"
    if "REFUS" in text or "BLOCKED" in text or "REJECT" in text:
        return "rejected"
    if "FAIL" in text or "EXCEPTION" in text or error in (
            "modbus_exception", "transport_error", "timeout"):
        return "failed"
    if "VERIFIED" in text or "VERIFIED_READBACK" in text:
        return "verified"
    if "WARN" in text or "UNVERIFIED" in text or "UNKNOWN" in text:
        return "warning" if "WARN" in text else "unverified"
    if error:
        return "rejected"
    return "info"


def _control_result(event_type: str, payload: Mapping[str, Any]) -> str:
    status = payload.get("status")
    result_classification = str(payload.get("result_classification") or "")
    error_category = payload.get("error_category")
    outcome_unknown = bool(payload.get("outcome_unknown"))
    if event_type == "interactive_control_restore_requested" and \
            str(status or "").upper() == "ALREADY_ORIGINAL_NO_WRITE":
        return "verified"
    if event_type in ("interactive_control_apply_requested",
                      "interactive_control_restore_requested"):
        if result_classification == "verified_readback":
            return "verified"
        return _result_heuristic(status, error_category=error_category,
                                 outcome_unknown=outcome_unknown)
    if event_type in ("interactive_control_command_reviewed",):
        blockers = payload.get("blocker_codes") or []
        if payload.get("status") in ("REFUSED", "rejected"):
            return "rejected"
        return "info"
    if event_type == "interactive_control_proposal_updated":
        return "info"
    if event_type.startswith("interactive_control_preset_"):
        lowered = str(status or "").lower()
        if lowered in ("verified", "completed", "succeeded"):
            return "verified"
        if lowered in ("failed", "error"):
            return "failed"
        if lowered in ("cancelled", "cancel_requested"):
            return "info"
        if lowered in ("refused", "blocked", "failed_precondition"):
            return "rejected"
    return _result_heuristic(status, error_category=error_category,
                             outcome_unknown=outcome_unknown)


def _command_result(command: Mapping[str, Any]) -> str:
    tx = command.get("transmission_result") or {}
    readback = command.get("readback") or {}
    if not command.get("physical_transmission"):
        return "rejected"
    outcome = str(tx.get("outcome") or "").lower()
    error_category = tx.get("error_category")
    exception_code = tx.get("modbus_exception_code")
    if exception_code is not None or "exception" in outcome:
        return "failed"
    if tx.get("outcome_unknown"):
        return "unverified"
    if error_category in ("modbus_exception", "transport_error", "timeout"):
        return "failed"
    match = readback.get("match")
    if match is None:
        match = tx.get("readback_match")
    acknowledged = bool(tx.get("write_acknowledged")) or outcome.startswith(
        "write_acknowledged")
    if (outcome == "write_acknowledged_readback_verified" or
            (acknowledged and match is True)):
        return "verified"
    if tx.get("request_status") == "failure" and not acknowledged:
        return "failed"
    return "unverified"


def _physical_event_result(event_type: str, payload: Mapping[str, Any]) -> str:
    status = payload.get("status")
    if event_type == "physical_command_refused":
        return "rejected"
    if event_type == "physical_restoration_sequence_completed":
        if payload.get("restoration_verified") is True:
            return "verified"
        if payload.get("error_category") or "FAIL" in str(status or "").upper():
            return "failed"
    if event_type == "physical_recovery_write_verified":
        return "verified"
    if event_type == "physical_recovery_original_reconciled":
        return "verified"
    if event_type in ("physical_session_original_snapshot_preserved",
                      "physical_restoration_authorization_renewed",
                      "physical_recovery_write_prepared"):
        return "info"
    return _result_heuristic(status, error_category=payload.get("error_category"),
                             outcome_unknown=bool(payload.get("outcome_unknown")))


def _changes_between(old: Any, new: Any) -> list[dict[str, Any]]:
    if isinstance(old, dict) and isinstance(new, dict):
        keys = list(dict.fromkeys([*old.keys(), *new.keys()]))
        changes = []
        for key in keys:
            if old.get(key) != new.get(key):
                changes.append({"field": key, "old": old.get(key),
                                "new": new.get(key)})
        return changes
    if old != new:
        return [{"field": "value", "old": old, "new": new}]
    return []


def _command_change_label(changes: list[dict[str, Any]]) -> str:
    labels = {
        "energy_storage_mode": "Mode",
        "blo_w": "Blo",
        "bup_w": "Bup",
        "gdes_w": "Gdes",
        "unbalanced_support": "Unbalanced support",
        "remote_on_off": "Remote on/off",
        "active_export_limit_raw": "Export limit raw",
        "active_import_limit_raw": "Import limit raw",
        "power_control_flags": "Power control flags",
        "reactive_power_setpoint_raw": "Reactive setpoint raw",
        "power_factor_setpoint_raw": "PF setpoint raw",
    }
    watts = {"blo_w", "bup_w", "gdes_w"}
    parts = []
    for item in changes:
        field = str(item.get("field") or "value")
        old = item.get("old")
        new = item.get("new")
        old_text = "—" if old is None else str(old)
        new_text = "—" if new is None else str(new)
        suffix = " W" if field in watts else ""
        parts.append(f"{labels.get(field, field.replace('_', ' '))} "
                     f"{old_text} → {new_text}{suffix}")
    return ", ".join(parts)


def _normalize_changes(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Mapping):
        return []
    result = []
    for field, item in value.items():
        if isinstance(item, Mapping):
            old = item.get("original", item.get("captured_original",
                                                item.get("old")))
            new = item.get("proposed", item.get("new"))
            entry = {"field": field, "old": old, "new": new}
            if "captured_original" in item:
                entry["captured_original"] = item.get("captured_original")
            result.append(entry)
        else:
            result.append({"field": field, "old": None, "new": item})
    return result


def _collect_warnings(payloads: Iterable[Mapping[str, Any] | None]) -> list[str]:
    warnings: list[str] = []
    for payload in payloads:
        if not isinstance(payload, Mapping):
            continue
        for key in ("warnings",):
            value = payload.get(key)
            if isinstance(value, list):
                for item in value:
                    text = (item.get("message") or item.get("detail") or item.get("code")
                            if isinstance(item, Mapping) else item)
                    if text and str(text) not in warnings:
                        warnings.append(str(text))
        preflight = payload.get("preflight")
        if isinstance(preflight, Mapping):
            for item in preflight.get("warnings") or []:
                text = (item.get("message") or item.get("detail") or item.get("code")
                        if isinstance(item, Mapping) else item)
                if text and str(text) not in warnings:
                    warnings.append(str(text))
    return warnings


def _collect_blockers(payload: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(payload, Mapping):
        return []
    blockers: list[str] = []
    for key in ("blocker_codes", "applicable_blocker_codes", "restriction_codes"):
        for item in payload.get(key) or []:
            if item is not None and str(item) not in blockers:
                blockers.append(str(item))
    for item in payload.get("blockers") or []:
        text = (item.get("code") or item.get("detail") or item.get("message")
                if isinstance(item, Mapping) else item)
        if text is not None and str(text) not in blockers:
            blockers.append(str(text))
    return blockers


def _register_hex(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return f"0x{int(value):04X}"
    except (TypeError, ValueError):
        return str(value)


def _session_authorization(session: Mapping[str, Any] | None) -> dict[str, Any]:
    auth = (session or {}).get("authorization")
    return auth if isinstance(auth, dict) else {}


def _session_fields(session: Mapping[str, Any] | None) -> dict[str, Any]:
    session = session or {}
    auth = _session_authorization(session)
    return {
        "session_id": session.get("session_id"),
        "session_status": session.get("status"),
        "session_started_at": session.get("started_at"),
        "session_finished_at": session.get("finished_at"),
        "operator": session.get("operator"),
        "firmware": session.get("firmware"),
        "experiment_id": auth.get("experiment_id"),
        "experimental_policy": auth.get("experimental_policy"),
    }


def _base_event(*, activity_id: str, created_at: str | None,
                device_id: str, device_name: str | None,
                event_class: str, layer: str, category: str,
                event_type: str, result: str, label: str, summary: str,
                physical_transmission: bool,
                source_table: str, source_id: Any,
                session: Mapping[str, Any] | None,
                payload: Mapping[str, Any],
                details: Mapping[str, Any],
                sequence: int | None = None,
                previous_hash: str | None = None,
                entry_hash: str | None = None) -> dict[str, Any]:
    session_info = _session_fields(session)
    event = {
        "activity_id": activity_id,
        "created_at": created_at,
        "timestamp": created_at,
        "device_id": device_id,
        "device_name": device_name or device_id,
        "event_class": event_class,
        "event_class_label": EVENT_CLASS_LABELS.get(event_class, event_class),
        "layer": layer,
        "layer_label": LAYER_LABELS.get(layer, layer),
        "category": category,
        "category_label": CATEGORY_LABELS.get(category, _labelize(category)),
        "event_type": event_type,
        "event_type_label": _labelize(event_type),
        "result": result,
        "result_label": RESULT_LABELS.get(result, _labelize(result)),
        "physical_transmission": bool(physical_transmission),
        "label": label or _labelize(event_type),
        "summary": summary or label or _labelize(event_type),
        "source_table": source_table,
        "source_id": source_id,
        "audit_chain": source_table,
        "sequence": sequence,
        "previous_hash": previous_hash,
        "entry_hash": entry_hash,
        "session_id": session_info.get("session_id"),
        "session_status": session_info.get("session_status"),
        "session_started_at": session_info.get("session_started_at"),
        "session_finished_at": session_info.get("session_finished_at"),
        "operator": session_info.get("operator"),
        "firmware": session_info.get("firmware"),
        "experiment_id": session_info.get("experiment_id"),
        "experimental_policy": session_info.get("experimental_policy"),
        "register_address": None,
        "register_hex": None,
        "register_width": None,
        "function_code": None,
        "old_values": None,
        "new_values": None,
        "changes": [],
        "raw_words": [],
        "raw_encoded_words": [],
        "readback_match": None,
        "modbus_acknowledged": None,
        "modbus_exception_code": None,
        "warnings": [],
        "blockers": [],
        "payload": dict(payload or {}),
        "details": dict(details or {}),
        "measurement_history": None,
    }
    return event


def _related_public(event: Mapping[str, Any]) -> dict[str, Any]:
    payload = event.get("payload") or {}
    return {
        "table": "physical_audit_events",
        "event_id": event.get("event_id"),
        "session_id": event.get("session_id"),
        "sequence": event.get("sequence"),
        "created_at": event.get("created_at"),
        "event_type": event.get("event_type"),
        "display_label": payload.get("display_label"),
        "summary": payload.get("summary"),
        "physical_transmission": bool(payload.get("physical_transmission", False)),
        "previous_hash": event.get("previous_hash"),
        "entry_hash": event.get("entry_hash"),
        "payload": payload,
    }


def _command_event(command: Mapping[str, Any], related: list[dict[str, Any]],
                   session: Mapping[str, Any] | None,
                   device_name: str | None) -> dict[str, Any]:
    payload = command.get("payload") or {}
    validation = command.get("validation_result") or {}
    transmission = command.get("transmission_result") or {}
    readback = command.get("readback") or {}
    restoration = command.get("restoration_outcome") or {}
    completed = next((item for item in related
                      if item.get("event_type") == "physical_command_completed"), None)
    verification = next((item for item in related
                         if item.get("event_type") ==
                         "physical_command_verification_recorded"), None)
    prepared = next((item for item in related
                     if item.get("event_type") ==
                     "physical_command_attempt_prepared"), None)
    completed_payload = (completed or {}).get("payload") or {}
    verification_payload = (verification or {}).get("payload") or {}
    verification_record = verification_payload.get("verification_record") or {}
    result = _command_result(command)
    register_address = payload.get("register_address")
    register_hex = payload.get("register_hex") or _register_hex(register_address)
    register_width = payload.get("register_width")
    function_code = payload.get("function_code")
    old_values = payload.get("original_value")
    new_values = payload.get("proposed_value")
    if old_values is None and prepared is not None:
        old_values = ((prepared.get("payload") or {}).get("command") or {}).get(
            "original_value")
    if new_values is None and prepared is not None:
        new_values = ((prepared.get("payload") or {}).get("command") or {}).get(
            "proposed_value")
    prepared_payload = (prepared or {}).get("payload") or {}
    pre_write_readback = prepared_payload.get("pre_write_readback")
    if not isinstance(pre_write_readback, Mapping):
        pre_write_readback = {}
    pre_write_value = pre_write_readback.get("decoded")
    if pre_write_value is None:
        pre_write_value = pre_write_readback.get("value")
    if pre_write_value is not None:
        old_values = pre_write_value
    if new_values is None and pre_write_value is not None:
        new_values = payload.get("expected_readback", {}).get("decoded") if isinstance(
            payload.get("expected_readback"), Mapping) else None
    changes = _normalize_changes(completed_payload.get("parameter_changes"))
    if not changes:
        changes = _changes_between(old_values, new_values)
    raw_words = readback.get("raw_words")
    if not isinstance(raw_words, list):
        raw_words = transmission.get("readback_raw_words") or []
    raw_encoded_words = payload.get("raw_encoded_words")
    if not isinstance(raw_encoded_words, list):
        raw_encoded_words = []
    exception_code = transmission.get("modbus_exception_code")
    acknowledged = bool(transmission.get("write_acknowledged")) or (
        transmission.get("outcome") in ("write_acknowledged_readback_verified",
                                        "write_acknowledged"))
    match = readback.get("match")
    if match is None:
        match = transmission.get("readback_match")
    if match is None:
        match = verification_record.get("readback_match")
    label = None
    summary = None
    if result == "verified":
        completed_label = (completed_payload.get("display_label") or
                           completed_payload.get("change_label") or "")
        derived_label = _command_change_label(changes)
        generic_labels = {
            "Physical apply verified", "Physical write verified",
            "Command verification recorded", "Physical command verified",
        }
        if completed_label and completed_label not in generic_labels:
            label = completed_label
        else:
            label = derived_label or f"{_labelize(command.get('command_type'))} verified"
        summary = (completed_payload.get("summary") or
                   f"Physical {_labelize(command.get('command_type'))} on "
                   f"{register_hex or 'register'} acknowledged; immediate readback verified")
    elif result == "failed":
        label = f"Physical command failed · {register_hex}" if register_hex \
            else "Physical command failed"
        detail = transmission.get("error_message") or transmission.get("error_category")
        if exception_code is not None:
            detail = f"Modbus exception 0x{int(exception_code):02X}"
        summary = completed_payload.get("summary") or "Physical command failed"
        if detail:
            summary = f"{summary}: {detail}"
    elif result == "unverified":
        label = f"Physical command unverified · {register_hex}" if register_hex \
            else "Physical command unverified"
        summary = completed_payload.get("summary") or (
            "Physical transmission outcome or readback verification is unconfirmed")
    else:
        label = completed_payload.get("display_label") or _labelize(
            command.get("command_type"))
        summary = completed_payload.get("summary") or _labelize(
            command.get("command_type"))

    execution = verification_payload.get("timing") or verification_record.get("execution_timing")
    if isinstance(execution, Mapping) and isinstance(execution.get("total_s"), (int, float)):
        summary += f" · {execution['total_s']:.2f} s"
    warnings = _collect_warnings([
        validation, validation.get("preflight") if isinstance(validation, Mapping) else None,
        completed_payload, verification_record,
        *[item.get("payload") for item in related],
    ])
    blockers = _collect_blockers(validation) + _collect_blockers(
        verification_payload.get("verification_record"))
    blockers = list(dict.fromkeys(blockers))
    related_public = [_related_public(item) for item in sorted(
        related, key=lambda item: (item.get("sequence") or 0,
                                   item.get("created_at") or ""))]
    details = {
        "record_class": "physical_command",
        "source_table": "physical_commands",
        "command_audit_id": command.get("command_audit_id"),
        "command_id": command.get("command_id"),
        "command_type": command.get("command_type"),
        "command_type_label": _labelize(command.get("command_type")),
        "register": {
            "address": register_address,
            "hex": register_hex,
            "width": register_width,
            "function_code": function_code,
            "slave_id": payload.get("slave_id"),
            "gateway_channel": payload.get("gateway_channel") or
                transmission.get("channel"),
            "transport": payload.get("transport"),
            "protocol_version": payload.get("protocol_version") or
                transmission.get("protocol_version"),
        },
        "old_values": old_values,
        "new_values": new_values,
        "changes": changes,
        "pre_write_readback": pre_write_readback or None,
        "recorded_captured_original_value": payload.get("original_value"),
        "raw_encoded_words": raw_encoded_words,
        "expected_readback": payload.get("expected_readback"),
        "encoding": payload.get("encoding"),
        "restoration_action": payload.get("restoration_action"),
        "timeout_policy": payload.get("timeout_policy"),
        "validation_result": validation,
        "preflight": validation.get("preflight") if isinstance(validation, Mapping) else None,
        "transmission": transmission,
        "modbus_acknowledgement": {
            "acknowledged": acknowledged,
            "write_acknowledged": transmission.get("write_acknowledged"),
            "outcome": transmission.get("outcome"),
            "request_status": transmission.get("request_status"),
            "communication_outcome": transmission.get("communication_outcome"),
            "outcome_unknown": transmission.get("outcome_unknown"),
            "no_automatic_retry": transmission.get("no_automatic_retry", True),
            "exception_code": exception_code,
            "exception_category": transmission.get("error_category"),
            "exception_message": transmission.get("error_message"),
        },
        "readback": readback,
        "verification_record": verification_record or None,
        "electrical_before": command.get("electrical_before"),
        "electrical_after": command.get("electrical_after"),
        "restoration_outcome": restoration,
        "timing": transmission.get("timing") or verification_payload.get("timing"),
        "execution_timing": execution,
        "warnings": warnings,
        "blockers": blockers,
        "related_audit_events": related_public,
        "raw_physical_command_record": {
            "command_audit_id": command.get("command_audit_id"),
            "session_id": command.get("session_id"),
            "recorded_at": command.get("recorded_at"),
            "command_id": command.get("command_id"),
            "command_type": command.get("command_type"),
            "device_id": command.get("device_id"),
            "firmware": command.get("firmware"),
            "physical_transmission": bool(command.get("physical_transmission")),
            "execution_classification": command.get("execution_classification"),
        },
    }
    event = _base_event(
        activity_id=f"physical_command:{command.get('command_audit_id')}",
        created_at=command.get("recorded_at"),
        device_id=command.get("device_id") or (session or {}).get("device_id"),
        device_name=device_name,
        event_class="physical_command",
        layer="physical",
        category="physical_command",
        event_type=command.get("command_type") or "physical_command",
        result=result,
        label=label,
        summary=summary,
        physical_transmission=bool(command.get("physical_transmission")),
        source_table="physical_commands",
        source_id=command.get("command_audit_id"),
        session={**(session or {}), "session_id": command.get("session_id")},
        payload=payload,
        details=details,
        sequence=command.get("command_audit_id"),
        previous_hash=None,
        entry_hash=None,
    )
    event.update({
        "command_type": command.get("command_type"),
        "command_id": command.get("command_id"),
        "register_address": register_address,
        "register_hex": register_hex,
        "register_width": register_width,
        "function_code": function_code,
        "old_values": old_values,
        "new_values": new_values,
        "changes": changes,
        "raw_words": raw_words,
        "raw_encoded_words": raw_encoded_words,
        "readback_match": match,
        "modbus_acknowledged": acknowledged,
        "modbus_exception_code": exception_code,
        "warnings": warnings,
        "blockers": blockers,
        "audit_event_ids": [item.get("event_id") for item in related],
        "audit_event_hashes": [
            {"event_id": item.get("event_id"),
             "sequence": item.get("sequence"),
             "entry_hash": item.get("entry_hash"),
             "previous_hash": item.get("previous_hash")}
            for item in related
        ],
        "restoration_sequence": False,
    })
    event["details"]["related_event_types"] = [
        item.get("event_type") for item in related]
    return event


def _physical_standalone_event(event: Mapping[str, Any],
                               session: Mapping[str, Any] | None,
                               device_name: str | None) -> dict[str, Any]:
    payload = event.get("payload") or {}
    event_type = event.get("event_type") or "physical_event"
    category = PHYSICAL_CATEGORIES.get(event_type)
    if category is None:
        lowered = event_type.lower()
        if "fault" in lowered:
            category = "fault"
        elif "warning" in lowered:
            category = "warning"
        else:
            category = "other"
    result = _physical_event_result(event_type, payload)
    label = payload.get("display_label") or payload.get("summary") or _labelize(event_type)
    summary = payload.get("summary") or label
    if event_type == "physical_session_original_snapshot_preserved" and not payload.get("display_label"):
        label = "Session original snapshot preserved"
        summary = ("Immutable captured original configuration snapshot preserved "
                   "for this physical session")
    if event_type == "physical_restoration_sequence_completed":
        if payload.get("restoration_verified") is True:
            label = payload.get("display_label") or "Physical restoration verified"
            summary = payload.get("summary") or (
                "Captured original configuration restored and verified")
    sequence_timing = None
    steps = payload.get("restoration_steps")
    if steps and isinstance(steps, list) and isinstance(steps[-1], Mapping):
        last = steps[-1].get("timing")
        # Preparation is cumulative from restore() entry, including earlier
        # steps. The envelope's total_s alone covers only the final step.
        if isinstance(last, Mapping) and all(isinstance(last.get(k), (int, float))
                                             for k in ("request_preparation_s", "total_s")):
            duration = round(last["request_preparation_s"] + last["total_s"], 3)
            sequence_timing = {"restore_through_last_step_s": duration}
            summary += f" · {duration:.2f} s"
    raw_restored = payload.get("restored_original_values")
    old_values = payload.get("original_values")
    new_values = raw_restored if raw_restored is not None else payload.get("current_verified_values")
    changes = _changes_between(old_values, new_values) if (
        old_values is not None and new_values is not None) else []
    warnings = _collect_warnings([payload])
    blockers = _collect_blockers(payload)
    details = {
        "record_class": "physical_event",
        "execution_timing": sequence_timing,
        "source_table": "physical_audit_events",
        "event_id": event.get("event_id"),
        "sequence": event.get("sequence"),
        "event_type": event_type,
        "payload": payload,
        "original_values": old_values,
        "restored_or_current_values": new_values,
        "changes": changes,
        "restoration_steps": payload.get("restoration_steps"),
        "restoration_plan": payload.get("restoration_plan"),
        "completed_steps": payload.get("completed_steps"),
        "restoration_verified": payload.get("restoration_verified"),
        "original_raw_words": payload.get("original_raw_words"),
        "current_verified_values": payload.get("current_verified_values"),
        "warnings": warnings,
        "blockers": blockers,
        "audit_identity": {
            "table": "physical_audit_events",
            "event_id": event.get("event_id"),
            "sequence": event.get("sequence"),
            "previous_hash": event.get("previous_hash"),
            "entry_hash": event.get("entry_hash"),
        },
    }
    result_event = _base_event(
        activity_id=f"physical_event:{event.get('event_id')}",
        created_at=event.get("created_at"),
        device_id=event.get("device_id") or (session or {}).get("device_id"),
        device_name=device_name,
        event_class="physical_event",
        layer="physical",
        category=category,
        event_type=event_type,
        result=result,
        label=label,
        summary=summary,
        physical_transmission=bool(payload.get("physical_transmission", False)),
        source_table="physical_audit_events",
        source_id=event.get("event_id"),
        session={**(session or {}), "session_id": event.get("session_id")},
        payload=payload,
        details=details,
        sequence=event.get("sequence"),
        previous_hash=event.get("previous_hash"),
        entry_hash=event.get("entry_hash"),
    )
    result_event.update({
        "old_values": old_values,
        "new_values": new_values,
        "changes": changes,
        "warnings": warnings,
        "blockers": blockers,
        "restoration_sequence": event_type == "physical_restoration_sequence_completed",
    })
    if event_type == "physical_command_refused":
        result_event["details"]["refusal_action"] = payload.get("action")
        result_event["details"]["error_category"] = payload.get("error_category")
    return result_event


def _control_event(event: Mapping[str, Any], session: Mapping[str, Any] | None,
                   device_name: str | None) -> dict[str, Any]:
    payload = event.get("payload") or {}
    event_type = event.get("event_type") or "control_event"
    category = CONTROL_CATEGORIES.get(event_type)
    if category is None:
        lowered = event_type.lower()
        if "fault" in lowered:
            category = "fault"
        elif "warning" in lowered:
            category = "warning"
        else:
            category = "other"
    result = _control_result(event_type, payload)
    label = payload.get("display_label") or payload.get("summary") or _labelize(event_type)
    summary = payload.get("summary") or label
    if event_type == "interactive_control_session_ended" and \
            "no physical command transmitted" in str(summary).lower():
        summary = "Interactive control session ended; this event transmitted no command"
    changes = _normalize_changes(payload.get("changes"))
    if not changes and isinstance(payload.get("changed_values"), Mapping):
        changes = [{"field": key, "old": None, "new": value}
                   for key, value in payload["changed_values"].items()]
    old_values = None
    new_values = payload.get("proposed_values")
    if changes and any(item.get("old") is not None for item in changes):
        old_values = {item["field"]: item.get("old") for item in changes}
    if changes and new_values is None:
        new_values = {item["field"]: item.get("new") for item in changes}
    commands = payload.get("commands") if isinstance(payload.get("commands"), list) else []
    first_command = commands[0] if commands and isinstance(commands[0], Mapping) else {}
    register_address = first_command.get("register_address")
    register_hex = first_command.get("register_hex") or _register_hex(register_address)
    register_width = first_command.get("register_width")
    raw_encoded_words = first_command.get("raw_encoded_words") or []
    warnings = _collect_warnings([payload])
    blockers = _collect_blockers(payload)
    pre_write = payload.get("pre_write_readback") or {}
    if not isinstance(pre_write, Mapping):
        pre_write = {}
    readback_match = payload.get("readback_match")
    if readback_match is None and payload.get("verification_record") is not None:
        record = payload.get("verification_record")
        if isinstance(record, Mapping):
            readback_match = record.get("readback_match")
    readback = payload.get("readback")
    details = {
        "record_class": "software_event",
        "source_table": "control_audit_events",
        "event_id": event.get("event_id"),
        "sequence": event.get("sequence"),
        "event_type": event_type,
        "payload": payload,
        "changes": changes,
        "old_values": old_values,
        "new_values": new_values,
        "commands": commands,
        "register": {
            "address": register_address,
            "hex": register_hex,
            "width": register_width,
            "function_code": first_command.get("function_code") or
                payload.get("function_code"),
        },
        "pre_write_readback": pre_write or None,
        "readback": readback,
        "result_classification": payload.get("result_classification"),
        "status": payload.get("status"),
        "error_category": payload.get("error_category"),
        "error_message": payload.get("error_message"),
        "execution_classification": payload.get("execution_classification"),
        "step_statuses": payload.get("step_statuses"),
        "timing": payload.get("timing"),
        "warnings": warnings,
        "blockers": blockers,
        "audit_identity": {
            "table": "control_audit_events",
            "event_id": event.get("event_id"),
            "sequence": event.get("sequence"),
            "previous_hash": event.get("previous_hash"),
            "entry_hash": event.get("entry_hash"),
        },
    }
    result_event = _base_event(
        activity_id=f"control_event:{event.get('event_id')}",
        created_at=event.get("created_at"),
        device_id=event.get("device_id") or (session or {}).get("device_id"),
        device_name=device_name,
        event_class="software_event",
        layer="software",
        category=category,
        event_type=event_type,
        result=result,
        label=label,
        summary=summary,
        physical_transmission=bool(payload.get("physical_transmission", False)),
        source_table="control_audit_events",
        source_id=event.get("event_id"),
        session={**(session or {}), "session_id": event.get("session_id")},
        payload=payload,
        details=details,
        sequence=event.get("sequence"),
        previous_hash=event.get("previous_hash"),
        entry_hash=event.get("entry_hash"),
    )
    result_event.update({
        "register_address": register_address,
        "register_hex": register_hex,
        "register_width": register_width,
        "old_values": old_values,
        "new_values": new_values,
        "changes": changes,
        "raw_words": pre_write.get("raw_words") if isinstance(pre_write, Mapping) else [],
        "raw_encoded_words": raw_encoded_words,
        "readback_match": readback_match,
        "modbus_acknowledged": payload.get("write_acknowledged"),
        "modbus_exception_code": payload.get("modbus_exception_code"),
        "warnings": warnings,
        "blockers": blockers,
        "restoration_sequence": event_type == "interactive_control_restore_requested",
    })
    return result_event


def build_audit_events(snapshot: Mapping[str, Any],
                       devices_by_id: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Canonicalize audit rows; fold per-command physical events into command rows."""
    sessions = {item["session_id"]: item for item in snapshot.get("sessions") or []}
    commands = list(snapshot.get("physical_commands") or [])
    physical_events = list(snapshot.get("physical_events") or [])
    control_events = list(snapshot.get("control_events") or [])

    def device_name(device_id: str | None) -> str | None:
        device = devices_by_id.get(device_id)
        return (device or {}).get("name") if isinstance(device, Mapping) else None

    cmd_by_request: dict[tuple[str, str], dict[str, Any]] = {}
    cmd_by_command_id: dict[tuple[str, str], dict[str, Any]] = {}
    for command in commands:
        session_id = command.get("session_id")
        tx = command.get("transmission_result") or {}
        payload = command.get("payload") or {}
        request_id = tx.get("request_id") or payload.get("request_id")
        if request_id:
            cmd_by_request[(session_id, str(request_id))] = command
        command_id = command.get("command_id") or payload.get("command_id")
        if command_id:
            cmd_by_command_id[(session_id, str(command_id))] = command

    related: dict[int, list[dict[str, Any]]] = {id(item): [] for item in commands}
    suppressed: set[Any] = set()
    current_request: dict[str, str] = {}
    current_command: dict[str, dict[str, Any]] = {}
    for event in sorted(physical_events, key=lambda item: (
            item.get("session_id") or "", item.get("sequence") or 0,
            item.get("created_at") or "")):
        session_id = event.get("session_id") or ""
        event_type = event.get("event_type")
        payload = event.get("payload") or {}
        request_id = payload.get("request_id")
        if event_type == "physical_command_attempt_prepared":
            if request_id:
                current_request[session_id] = str(request_id)
            command = None
            if request_id:
                command = cmd_by_request.get((session_id, str(request_id)))
            if command is None:
                command_id = (payload.get("command") or {}).get("command_id")
                if command_id:
                    command = cmd_by_command_id.get((session_id, str(command_id)))
            if command is not None:
                current_command[session_id] = command
                related[id(command)].append(event)
                suppressed.add(event.get("event_id"))
                continue
        elif event_type in COMMAND_EVENT_TYPES:
            command = None
            if request_id:
                current_request[session_id] = str(request_id)
                command = cmd_by_request.get((session_id, str(request_id)))
            if command is None:
                active_request = current_request.get(session_id)
                if active_request:
                    command = cmd_by_request.get((session_id, active_request))
            if command is None:
                command = current_command.get(session_id)
            if command is not None and event.get("event_id") not in suppressed:
                # Guard against assigning a verification event twice when
                # malformed/duplicated rows share a sequence context.
                if event_type == "physical_command_completed":
                    current_command[session_id] = command
                related[id(command)].append(event)
                suppressed.add(event.get("event_id"))
                continue

    events: list[dict[str, Any]] = []
    for command in commands:
        session = sessions.get(command.get("session_id"))
        events.append(_command_event(
            command, related.get(id(command), []), session,
            device_name(command.get("device_id"))))
    for event in sorted(physical_events, key=lambda item: (
            item.get("created_at") or "", item.get("sequence") or 0,
            item.get("event_id") or 0)):
        if event.get("event_id") in suppressed:
            continue
        session = sessions.get(event.get("session_id"))
        events.append(_physical_standalone_event(
            event, session, device_name(event.get("device_id"))))
    for event in sorted(control_events, key=lambda item: (
            item.get("created_at") or "", item.get("sequence") or 0,
            item.get("event_id") or 0)):
        session = sessions.get(event.get("session_id"))
        events.append(_control_event(
            event, session, device_name(event.get("device_id"))))
    return events


_STATE_TRANSITION_CACHE: OrderedDict[
    tuple[str, str], tuple[Any, list[dict[str, Any]]]] = OrderedDict()
_STATE_TRANSITION_CACHE_LIMIT = 8


def _state_path_signature(path: Path):
    parts = []
    for candidate in (path, Path(str(path) + "-wal")):
        try:
            stat = candidate.stat()
            parts.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
        except OSError:
            parts.append(None)
    return tuple(parts)


def operating_state_transitions(
        queries_path: str | Path | None, device_id: str,
        start_at: str | None = None, end_at: str | None = None,
        *, limit: int = 500) -> tuple[list[dict[str, Any]], bool]:
    """Bounded chronological operating-state transitions for one device.

    The transition list is derived from immutable stored measurements with a
    covering partial index and cached by database file signature, so repeated
    Activity/System Log queries do not rescan the full measurement history.
    """
    if not queries_path:
        return [], False
    path = Path(queries_path)
    if not path.is_file():
        return [], False
    try:
        resolved = str(path.resolve())
    except OSError:
        return [], False
    key = (resolved, str(device_id))
    signature = _state_path_signature(path)
    cached = _STATE_TRANSITION_CACHE.get(key)
    if cached is not None and cached[0] == signature:
        transitions = cached[1]
        _STATE_TRANSITION_CACHE.move_to_end(key)
    else:
        try:
            uri = path.resolve().as_uri()
            separator = "&" if "?" in uri else "?"
            db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                                 timeout=10, check_same_thread=False)
        except (OSError, sqlite3.Error):
            return [], False
        try:
            db.row_factory = sqlite3.Row
            max_row = db.execute(
                """SELECT measurement_id FROM measurements
                   INDEXED BY measurements_latest
                   WHERE device_id=? AND name='inverter_operating_state'
                   ORDER BY measurement_id DESC LIMIT 1""",
                (device_id,)).fetchone()
            if max_row is None:
                transitions = []
            else:
                max_id = int(max_row["measurement_id"])
                transition_rows = db.execute(
                    """WITH relevant AS (
                         SELECT m.measurement_id,m.cycle_id,
                                m.response_received_at,m.value
                         FROM measurements m
                         INDEXED BY measurements_operating_state_time
                         JOIN cycles c ON c.cycle_id=m.cycle_id
                         WHERE m.device_id=?
                           AND m.name='inverter_operating_state'
                           AND c.completed_at IS NOT NULL
                           AND m.measurement_id<=?
                       ),
                       state_rows AS (
                         SELECT *,
                           LAG(value) OVER (
                             ORDER BY response_received_at,measurement_id
                           ) AS previous_value,
                           LAG(measurement_id) OVER (
                             ORDER BY response_received_at,measurement_id
                           ) AS previous_measurement_id,
                           LAG(cycle_id) OVER (
                             ORDER BY response_received_at,measurement_id
                           ) AS previous_cycle_id,
                           LAG(response_received_at) OVER (
                             ORDER BY response_received_at,measurement_id
                           ) AS previous_response_received_at
                         FROM relevant
                       )
                       SELECT * FROM state_rows
                       WHERE previous_value IS NOT NULL AND value IS NOT NULL
                         AND value != previous_value
                       ORDER BY response_received_at,measurement_id""",
                    (device_id, max_id)).fetchall()
                ids = set()
                for row in transition_rows:
                    ids.add(int(row["measurement_id"]))
                    if row["previous_measurement_id"] is not None:
                        ids.add(int(row["previous_measurement_id"]))
                details = {}
                if ids:
                    ordered_ids = sorted(ids)
                    for start in range(0, len(ordered_ids), 500):
                        chunk = ordered_ids[start:start + 500]
                        placeholders = ",".join("?" for _ in chunk)
                        for row in db.execute(
                                f"""SELECT measurement_id,cycle_id,
                                           response_received_at,value,unit,
                                           raw_words_json,catalogue_id,
                                           catalogue_version,semantic_status
                                    FROM measurements
                                    WHERE measurement_id IN ({placeholders})""",
                                chunk):
                            details[int(row["measurement_id"])] = dict(row)
                transitions = []
                for row in transition_rows:
                    current = details.get(int(row["measurement_id"]), {})
                    previous = details.get(
                        int(row["previous_measurement_id"]), {}) if \
                        row["previous_measurement_id"] is not None else {}
                    transitions.append({
                        "measurement_id": row["measurement_id"],
                        "cycle_id": row["cycle_id"],
                        "response_received_at": row["response_received_at"],
                        "value": row["value"],
                        "unit": current.get("unit"),
                        "raw_words_json": current.get("raw_words_json"),
                        "catalogue_id": current.get("catalogue_id"),
                        "catalogue_version": current.get("catalogue_version"),
                        "semantic_status": current.get("semantic_status"),
                        "previous_value": row["previous_value"],
                        "previous_measurement_id": row["previous_measurement_id"],
                        "previous_cycle_id": row["previous_cycle_id"],
                        "previous_response_received_at":
                            row["previous_response_received_at"],
                        "previous_raw_words_json":
                            previous.get("raw_words_json"),
                    })
            after_signature = _state_path_signature(path)
            if after_signature == signature:
                _STATE_TRANSITION_CACHE[key] = (signature, transitions)
                _STATE_TRANSITION_CACHE.move_to_end(key)
                while len(_STATE_TRANSITION_CACHE) > _STATE_TRANSITION_CACHE_LIMIT:
                    _STATE_TRANSITION_CACHE.popitem(last=False)
        except sqlite3.Error:
            return [], False
        finally:
            db.close()
    start_ts = parse_timestamp(start_at) if start_at else None
    end_ts = parse_timestamp(end_at) if end_at else None
    filtered = []
    for item in transitions:
        observed = parse_timestamp(item.get("response_received_at"))
        if start_ts is not None and (observed is None or observed < start_ts):
            continue
        if end_ts is not None and (observed is None or observed > end_ts):
            continue
        filtered.append(item)
    bound = max(1, int(limit))
    truncated = len(filtered) > bound
    selected = filtered[-bound:] if truncated else filtered
    return [dict(item) for item in selected], truncated


def _observed_state_events(queries_path: str | Path | None,
                           devices: list[Mapping[str, Any]],
                           start_at: str | None, end_at: str | None,
                           *, limit: int = 500,
                           with_status: bool = False):
    """Bounded observed-state transitions/fault evidence in the requested range.

    State transitions use the indexed measurement history range and one
    preceding-row lookup instead of a full-history window function. Fault
    snapshots are date-bounded in SQL and newest-first before the bound so a
    long history cannot silently omit recent evidence.
    """
    if not queries_path:
        return ([], False) if with_status else []
    path = Path(queries_path)
    if not path.is_file():
        return ([], False) if with_status else []
    events: list[dict[str, Any]] = []
    truncated = False
    try:
        uri = path.resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                             timeout=10, check_same_thread=False)
    except (OSError, sqlite3.Error):
        return ([], False) if with_status else []
    state_limit = max(1, int(limit))
    try:
        db.row_factory = sqlite3.Row
        for device in devices:
            device_id = device.get("id")
            if not device_id:
                continue
            rows, was_truncated = operating_state_transitions(
                queries_path, device_id, start_at, end_at, limit=state_limit)
            truncated = truncated or was_truncated
            for row in rows:
                previous_value = row["previous_value"]
                previous_measurement_id = row["previous_measurement_id"]
                previous_cycle_id = row["previous_cycle_id"]
                previous_response_received_at = row["previous_response_received_at"]
                prev_words = _list(row.get("previous_raw_words_json")) or []
                raw_words = _list(row.get("raw_words_json")) or []
                observed_at = row["response_received_at"]
                payload = {
                    "previous_value": previous_value,
                    "observed_value": row["value"],
                    "physical_transition_time": None,
                    "previous_measurement": {
                        "measurement_id": previous_measurement_id,
                        "cycle_id": previous_cycle_id,
                        "response_received_at": previous_response_received_at,
                        "raw_words": prev_words,
                    },
                    "first_observed_measurement": {
                        "measurement_id": row["measurement_id"],
                        "cycle_id": row["cycle_id"],
                        "response_received_at": observed_at,
                        "raw_words": raw_words,
                        "catalogue_id": row["catalogue_id"],
                        "catalogue_version": row["catalogue_version"],
                        "semantic_status": row["semantic_status"],
                    },
                }
                event = _base_event(
                    activity_id=(f"observed_state:{device_id}:"
                                 f"{row['measurement_id']}:"
                                 f"{previous_measurement_id}"),
                    created_at=observed_at,
                    device_id=device_id,
                    device_name=device.get("name"),
                    event_class="observed_state",
                    layer="observed",
                    category="observed_state",
                    event_type="observed_operating_state_transition",
                    result="info",
                    label=(f"Observed operating state {previous_value} → "
                           f"{row['value']}"),
                    summary=("Independently observed inverter operating-state change "
                             "in stored measurements; physical transition time is "
                             "not known"),
                    physical_transmission=False,
                    source_table="measurements",
                    source_id=row["measurement_id"],
                    session=None,
                    payload=payload,
                    details={
                        "record_class": "observed_measurement",
                        "source_table": "measurements",
                        "measurement_id": row["measurement_id"],
                        "cycle_id": row["cycle_id"],
                        "previous_measurement_id": previous_measurement_id,
                        "previous_cycle_id": previous_cycle_id,
                        "previous_value": previous_value,
                        "observed_value": row["value"],
                        "unit": row["unit"],
                        "raw_words": raw_words,
                        "previous_raw_words": prev_words,
                        "previous_observed_at": previous_response_received_at,
                        "first_observed_at": observed_at,
                        "physical_transition_time": None,
                        "catalogue_id": row["catalogue_id"],
                        "catalogue_version": row["catalogue_version"],
                        "semantic_status": row["semantic_status"],
                        "measurement_history": {
                            "available": True,
                            "measurement_id": row["measurement_id"],
                            "cycle_id": row["cycle_id"],
                            "timestamp": observed_at,
                        },
                    },
                    sequence=row["measurement_id"],
                )
                event["measurement_history"] = {
                    "available": True,
                    "timestamp": observed_at,
                    "device_id": device_id,
                    "measurement_id": row["measurement_id"],
                    "cycle_id": row["cycle_id"],
                    "window_seconds": MEASUREMENT_LINK_WINDOW_SECONDS,
                    "exact_stored_measurement": True,
                }
                events.append(event)
        # Observed active/unknown fault bits from persisted diagnostic snapshots.
        ids = [item["id"] for item in devices if item.get("id")]
        try:
            if ids:
                rows = db.execute("""
                    SELECT s.snapshot_id,s.device_id,s.started_at,b.parameter_id,
                           b.raw_words_json,b.response_received_at,v.value_json,
                           b.block_id
                    FROM auxiliary_snapshots s
                    JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                    JOIN auxiliary_values v ON v.block_id=b.block_id
                    WHERE s.kind='diagnostics_fault_status'
                      AND s.device_id IN (%s)
                      AND b.parameter_id LIKE 'fault_words%%'
                      AND b.outcome='success'
                      AND b.raw_words_json IS NOT NULL
                      AND json_valid(v.value_json)
                      AND (
                        COALESCE(json_array_length(json_extract(
                          v.value_json,'$.faults.active')),0)>0 OR
                        COALESCE(json_array_length(json_extract(
                          v.value_json,'$.faults.unknown_active')),0)>0)
                      AND (? IS NULL OR b.response_received_at>=?)
                      AND (? IS NULL OR b.response_received_at<=?)
                    ORDER BY b.response_received_at DESC,b.block_id DESC
                    LIMIT ?
                """ % ",".join("?" for _ in ids),
                    (*ids, start_at, start_at, end_at, end_at, 4001)).fetchall()
            else:
                rows = []
        except sqlite3.Error:
            rows = []
        if len(rows) > 4000:
            truncated = True
            rows = rows[:4000]
        devices_by_id = {item.get("id"): item for item in devices}
        for row in rows:
            value = _dict(row["value_json"])
            faults = value.get("faults")
            if not isinstance(faults, Mapping):
                continue
            active = faults.get("active") or []
            unknown = faults.get("unknown_active") or []
            if not active and not unknown:
                continue
            observed_at = (row["response_received_at"] or row["started_at"])
            raw_words = _list(row["raw_words_json"]) or []
            device = devices_by_id.get(row["device_id"]) or {"id": row["device_id"]}
            payload = {
                "snapshot_id": row["snapshot_id"],
                "parameter_id": row["parameter_id"],
                "raw_words": raw_words,
                "active_faults": active,
                "unknown_active_bits": unknown,
                "fault_map_version": faults.get("map_version"),
                "fault_map_source": faults.get("fault_map_source"),
            }
            label = ("Observed active fault bits" if active
                     else "Observed unknown active fault bits")
            event = _base_event(
                activity_id=(f"observed_fault:{row['device_id']}:"
                             f"{row['snapshot_id']}:{row['parameter_id']}"),
                created_at=observed_at,
                device_id=row["device_id"],
                device_name=device.get("name"),
                event_class="observed_state",
                layer="observed",
                category="fault" if active else "warning",
                event_type="observed_fault_status",
                result="warning",
                label=label,
                summary=(f"Persisted fault-status words {row['parameter_id']} contain "
                         f"{len(active)} active and {len(unknown)} unknown active bit(s); "
                         "firmware fault-map applicability remains explicit"),
                physical_transmission=False,
                source_table="auxiliary_snapshots",
                source_id=row["snapshot_id"],
                session=None,
                payload=payload,
                details={
                    "record_class": "observed_measurement",
                    "snapshot_id": row["snapshot_id"],
                    "parameter_id": row["parameter_id"],
                    "raw_words": raw_words,
                    "active_faults": active,
                    "unknown_active_bits": unknown,
                    "fault_map_version": faults.get("map_version"),
                    "fault_map_source": faults.get("fault_map_source"),
                    "fault_map_limitations": value.get("firmware_applicability"),
                    "measurement_history": {
                        "available": True,
                        "timestamp": observed_at,
                    },
                },
            )
            event["measurement_history"] = {
                "available": True,
                "timestamp": observed_at,
                "device_id": row["device_id"],
                "snapshot_id": row["snapshot_id"],
                "window_seconds": MEASUREMENT_LINK_WINDOW_SECONDS,
                "exact_stored_measurement": False,
            }
            event["raw_words"] = raw_words
            events.append(event)
    finally:
        db.close()
    return (events, truncated) if with_status else events


def _measurement_ranges(queries_path: str | Path | None,
                        device_ids: Iterable[str]) -> dict[str, tuple[str | None, str | None]]:
    ranges: dict[str, tuple[str | None, str | None]] = {}
    if not queries_path:
        return ranges
    path = Path(queries_path)
    if not path.is_file():
        return ranges
    try:
        uri = path.resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                             timeout=10, check_same_thread=False)
    except (OSError, sqlite3.Error):
        return ranges
    try:
        for device_id in dict.fromkeys(device_ids):
            try:
                row = db.execute(
                    """SELECT MIN(response_received_at),MAX(response_received_at)
                       FROM measurements WHERE device_id=?""",
                    (device_id,)).fetchone()
            except sqlite3.Error:
                row = None
            ranges[device_id] = (row[0], row[1]) if row else (None, None)
    finally:
        db.close()
    return ranges


def annotate_measurement_history(events: list[dict[str, Any]],
                                 queries_path: str | Path | None) -> None:
    device_ids = [item.get("device_id") for item in events if item.get("device_id")]
    ranges = _measurement_ranges(queries_path, device_ids)
    for event in events:
        if isinstance(event.get("measurement_history"), dict) and \
                event["measurement_history"].get("available") is True:
            continue
        device_id = event.get("device_id")
        timestamp = event.get("created_at")
        available = False
        if device_id and timestamp and parse_timestamp(timestamp) is not None:
            first, last = ranges.get(device_id, (None, None))
            if first and last:
                try:
                    margin = timedelta(seconds=MEASUREMENT_LINK_WINDOW_SECONDS)
                    observed = parse_timestamp(timestamp)
                    lower = parse_timestamp(first)
                    upper = parse_timestamp(last)
                    available = bool(lower and upper and observed and
                                     lower - margin <= observed <= upper + margin)
                except (TypeError, ValueError):
                    available = False
        event["measurement_history"] = {
            "available": available,
            "timestamp": timestamp,
            "device_id": device_id,
            "window_seconds": MEASUREMENT_LINK_WINDOW_SECONDS,
            "exact_stored_measurement": False,
        }


def build_observed_events(queries_path: str | Path | None,
                          devices: list[Mapping[str, Any]],
                          start_at: str | None, end_at: str | None) -> list[dict[str, Any]]:
    return _observed_state_events(queries_path, devices, start_at, end_at)


def build_observed_events_with_status(
        queries_path: str | Path | None,
        devices: list[Mapping[str, Any]],
        start_at: str | None, end_at: str | None,
        *, limit: int = 500) -> tuple[list[dict[str, Any]], bool]:
    return _observed_state_events(queries_path, devices, start_at, end_at,
                                  limit=limit, with_status=True)


def _sort_value(event: Mapping[str, Any]) -> tuple[Any, int, str]:
    timestamp = parse_timestamp(event.get("created_at"))
    time_key = timestamp.timestamp() if timestamp is not None else float("-inf")
    source_order = {
        "control_audit_events": 1,
        "physical_audit_events": 2,
        "physical_commands": 3,
        "measurements": 4,
        "auxiliary_snapshots": 5,
    }.get(event.get("source_table"), 9)
    tie = f"{event.get('activity_id') or ''}"
    return time_key, source_order, tie


def _parse_filter(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = [str(value)]
    items: list[str] = []
    for item in raw_items:
        for part in str(item).split(","):
            part = part.strip()
            if part and part not in items:
                items.append(part)
    return items


def filter_activity_events(events: list[dict[str, Any]], *,
                           session_id: str | None = None,
                           category: str | Iterable[str] | None = None,
                           result: str | Iterable[str] | None = None,
                           event_class: str | Iterable[str] | None = None,
                           search: str | None = None,
                           order: str = "desc") -> list[dict[str, Any]]:
    base = list(events)
    if session_id:
        base = [item for item in base if item.get("session_id") == session_id]
    categories_filter = set(_parse_filter(category))
    results_filter = set(_parse_filter(result))
    classes_filter = set(_parse_filter(event_class))
    search_term = (search or "").strip().lower()
    filtered = base
    if categories_filter:
        filtered = [item for item in filtered if item.get("category") in categories_filter]
    if results_filter:
        filtered = [item for item in filtered if item.get("result") in results_filter]
    if classes_filter:
        filtered = [item for item in filtered if item.get("event_class") in classes_filter]
    if search_term:
        def matches(item: Mapping[str, Any]) -> bool:
            haystack = " ".join(str(value) for value in (
                item.get("label"), item.get("summary"), item.get("event_type"),
                item.get("device_id"), item.get("device_name"),
                item.get("session_id"), item.get("category"), item.get("result"),
                item.get("register_hex"), item.get("command_type"),
            ) if value is not None).lower()
            return search_term in haystack
        filtered = [item for item in filtered if matches(item)]
    descending = str(order or "desc").lower() != "asc"
    filtered.sort(key=_sort_value, reverse=descending)
    return filtered


def activity_payload(events: list[dict[str, Any]],
                     sessions: list[dict[str, Any]],
                     devices: list[Mapping[str, Any]],
                     *, start: str | None = None, end: str | None = None,
                     session_id: str | None = None,
                     category: str | Iterable[str] | None = None,
                     result: str | Iterable[str] | None = None,
                     event_class: str | Iterable[str] | None = None,
                     search: str | None = None,
                     page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
                     order: str = "desc",
                     selected_device: str | None = None,
                     history_truncated: bool = False) -> dict[str, Any]:
    device_map = {item.get("id"): item for item in devices}
    session_map = {item["session_id"]: item for item in sessions}
    # Session facets always contain every persisted session for the selected
    # devices, including completed sessions and sessions outside a date filter.
    counts_by_session: Counter = Counter()
    commands_by_session: Counter = Counter()
    verified_by_session: Counter = Counter()
    rejected_by_session: Counter = Counter()
    for event in events:
        sid = event.get("session_id")
        if sid:
            counts_by_session[sid] += 1
            if event.get("event_class") == "physical_command":
                commands_by_session[sid] += 1
                if event.get("result") == "verified":
                    verified_by_session[sid] += 1
            if event.get("result") == "rejected":
                rejected_by_session[sid] += 1

    session_facets = []
    for session in sorted(sessions, key=lambda item: (
            item.get("started_at") or "", item.get("session_id") or ""),
            reverse=True):
        auth = _session_authorization(session)
        session_facets.append({
            "session_id": session.get("session_id"),
            "device_id": session.get("device_id"),
            "device_name": (device_map.get(session.get("device_id")) or {}).get(
                "name") or session.get("device_id"),
            "started_at": session.get("started_at"),
            "finished_at": session.get("finished_at"),
            "status": session.get("status"),
            "firmware": session.get("firmware"),
            "operator": session.get("operator"),
            "experiment_id": auth.get("experiment_id"),
            "experimental_policy": auth.get("experimental_policy"),
            "event_count": counts_by_session.get(session.get("session_id"), 0),
            "physical_command_count": commands_by_session.get(
                session.get("session_id"), 0),
            "verified_physical_command_count": verified_by_session.get(
                session.get("session_id"), 0),
            "rejected_event_count": rejected_by_session.get(
                session.get("session_id"), 0),
        })

    # Apply device/date scope already encoded in events.  Session filter is
    # applied before category/result facets so options reflect the session.
    base = list(events)
    if session_id:
        base = [item for item in base if item.get("session_id") == session_id]
    categories_filter = set(_parse_filter(category))
    results_filter = set(_parse_filter(result))
    classes_filter = set(_parse_filter(event_class))
    search_term = (search or "").strip().lower()

    category_counts = Counter(item.get("category") for item in base if item.get("category"))
    result_counts = Counter(item.get("result") for item in base if item.get("result"))
    class_counts = Counter(item.get("event_class") for item in base if item.get("event_class"))

    filtered = filter_activity_events(
        events, session_id=session_id, category=category, result=result,
        event_class=event_class, search=search, order=order)
    descending = str(order or "desc").lower() != "asc"
    total = len(filtered)
    page_size_value = max(1, min(int(page_size or DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE))
    page_value = max(1, int(page or 1))
    total_pages = (total + page_size_value - 1) // page_size_value if total else 0
    start_index = (page_value - 1) * page_size_value
    page_events = filtered[start_index:start_index + page_size_value]
    has_more = start_index + len(page_events) < total
    has_previous = page_value > 1 and bool(filtered)
    return {
        "contract": ACTIVITY_CONTRACT,
        "read_only": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "device_id": selected_device,
        "devices": [{
            "id": item.get("id"),
            "name": item.get("name") or item.get("id"),
        } for item in devices],
        "start": start,
        "end": end,
        "filters": {
            "device_id": selected_device,
            "session_id": session_id or None,
            "categories": sorted(categories_filter),
            "results": sorted(results_filter),
            "event_classes": sorted(classes_filter),
            "search": search or None,
            "order": "desc" if descending else "asc",
        },
        "events": page_events,
        "pagination": {
            "page": page_value,
            "page_size": page_size_value,
            "total": total,
            "total_pages": total_pages,
            "has_more": has_more,
            "has_previous": has_previous,
        },
        "total": total,
        "page": page_value,
        "page_size": page_size_value,
        "total_pages": total_pages,
        "has_more": has_more,
        "has_previous": has_previous,
        "facets": {
            "sessions": session_facets,
            "categories": dict(sorted(category_counts.items())),
            "results": dict(sorted(result_counts.items())),
            "event_classes": dict(sorted(class_counts.items())),
            "category_labels": CATEGORY_LABELS,
            "result_labels": RESULT_LABELS,
            "event_class_labels": EVENT_CLASS_LABELS,
            "layer_labels": LAYER_LABELS,
        },
        "physical_transmission": any(
            bool(item.get("physical_transmission")) for item in page_events),
        "history_truncated": bool(history_truncated),
        "note": ("Activity Log is a read-only normalized view of persisted audit, "
                 "physical-command and measurement records. It never transmits to "
                 "or writes to a device and does not replace original audit chains."),
    }


CSV_COLUMNS = [
    "created_at_utc", "device_id", "device_name", "session_id", "session_status",
    "experiment_id", "event_class", "layer", "category", "event_type", "result",
    "physical_transmission", "label", "summary", "command_type", "register_hex",
    "register_address", "register_width", "function_code", "old_values",
    "new_values", "changes", "raw_encoded_words", "raw_words", "readback_match",
    "modbus_acknowledged", "modbus_exception_code", "audit_chain", "source_table",
    "source_id", "sequence", "entry_hash", "previous_hash", "warnings", "blockers",
    "measurement_history_available", "details_json",
]


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    return str(value)


def export_events(events: list[dict[str, Any]], format_name: str) -> tuple[str, str, str]:
    """Return (text, content_type, extension) for CSV or JSONL export."""
    normalized = format_name.lower()
    if normalized == "jsonl":
        lines = [json.dumps(item, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), default=str)
                 for item in events]
        return ("\n".join(lines) + ("\n" if lines else ""),
                "application/x-ndjson", "jsonl")
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for item in events:
        row = {
            "created_at_utc": item.get("created_at"),
            "device_id": item.get("device_id"),
            "device_name": item.get("device_name"),
            "session_id": item.get("session_id"),
            "session_status": item.get("session_status"),
            "experiment_id": item.get("experiment_id"),
            "event_class": item.get("event_class"),
            "layer": item.get("layer"),
            "category": item.get("category"),
            "event_type": item.get("event_type"),
            "result": item.get("result"),
            "physical_transmission": item.get("physical_transmission"),
            "label": item.get("label"),
            "summary": item.get("summary"),
            "command_type": item.get("command_type"),
            "register_hex": item.get("register_hex"),
            "register_address": item.get("register_address"),
            "register_width": item.get("register_width"),
            "function_code": item.get("function_code"),
            "old_values": item.get("old_values"),
            "new_values": item.get("new_values"),
            "changes": item.get("changes"),
            "raw_encoded_words": item.get("raw_encoded_words"),
            "raw_words": item.get("raw_words"),
            "readback_match": item.get("readback_match"),
            "modbus_acknowledged": item.get("modbus_acknowledged"),
            "modbus_exception_code": item.get("modbus_exception_code"),
            "audit_chain": item.get("audit_chain"),
            "source_table": item.get("source_table"),
            "source_id": item.get("source_id"),
            "sequence": item.get("sequence"),
            "entry_hash": item.get("entry_hash"),
            "previous_hash": item.get("previous_hash"),
            "warnings": item.get("warnings"),
            "blockers": item.get("blockers"),
            "measurement_history_available": (
                item.get("measurement_history") or {}).get("available"),
            "details_json": item.get("details"),
        }
        writer.writerow([_csv_cell(row.get(column)) for column in CSV_COLUMNS])
    return stream.getvalue(), "text/csv; charset=utf-8", "csv"
