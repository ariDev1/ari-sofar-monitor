"""Bounded, read-only external-control / Passive Mode research diagnostic.

This module is deliberately not imported by the production worker, web service,
scheduler, diagnostics or metadata discovery. It supports only the fixed,
reviewed FC03 request plan defined below and never exposes a write operation.

Rules enforced here:

* function code 03 reads only through the existing transport contract;
* both Remote-control capability masks (0x1100, 0x1180) are read first and
  their original words/self-bit validity are preserved; a masked follow-up is
  requested only when every word it covers is declared supported;
* unsupported_by_mask, mask_unavailable, capability_unknown, success with zero
  words, malformed_response, Modbus exception and communication failure remain
  distinct outcomes;
* no retry and no automatic polling; a conservative minimum interval separates
  physical requests;
* raw words are committed to the auxiliary evidence tables before decoding;
* manufacturer ``RW`` documentation never grants application write permission;
* this module has no scan, selector read/write or configuration-write path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from pathlib import Path
import time
import tomllib
import uuid

from .acquisition import _serialized_channel
from .acquisition_control import AcquisitionPaused
from .auxiliary import (decode_auxiliary, load_auxiliary, mask_self_bits_set,
                        mask_supports)
from .measurements import BlockResult
from .transport.errors import (TransportModbusExceptionError,
                               classify_transport_exception,
                               transport_error_detail)

EMS_CATALOGUE = "registers/sofar_hyd_g3_ems_research.toml"
EMS_CATALOGUE_ID = "sofar_hyd_g3_ems_research"
EMS_CATALOGUE_VERSION = "0.1.0"
EMS_KIND = "ems_control_diagnostic"
EMS_DECODER_VERSION = "ari-sofar-ems-research/0.1.0"
DEFAULT_MIN_REQUEST_INTERVAL_S = 0.25
MIN_CONSERVATIVE_REQUEST_INTERVAL_S = 0.05
_COMMUNICATION_ERROR_CATEGORIES = frozenset({
    "connection_error", "connection_lost", "timeout", "device_unavailable",
    "gateway_unavailable", "network_timeout", "gateway_timeout", "gateway_busy",
})


@dataclass(frozen=True)
class EmsRequest:
    """One exact documented FC03 request in the fixed diagnostic plan."""

    name: str
    address: int
    count: int
    definition_id: str
    documentation_reference: str
    mask_definition: str | None = None
    mask_address: int | None = None


REMOTE1_MASK_REQUEST = EmsRequest(
    "remote_control_mask", 0x1100, 4, "remote_control_mask",
    "SOFAR G3 V1.22 row 609 AddressMask_Config_Remote1; 2021 PDF 0x1100-0x1103")

REMOTE3_MASK_REQUEST = EmsRequest(
    "remote3_mask", 0x1180, 4, "remote3_mask",
    "SOFAR G3 V1.22 row 653 AddressMask_Config_Remote3; 2021 PDF 0x1180-0x1183")

_FOLLOWUP_REQUESTS = (
    EmsRequest(
        "remote_on_off_control", 0x1104, 1, "remote_on_off_control",
        "SOFAR G3 V1.22 row 610 Remote_On_Off_Control; 2021 PDF row 1104",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "power_control_flags", 0x1105, 1, "power_control_flags",
        "SOFAR G3 V1.22 row 611 Power_Control; 2021 PDF row 1105",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "active_export_limit", 0x1106, 1, "active_export_limit",
        "SOFAR G3 V1.22 row 612 Active_Power_Export_Limit; 2021 PDF row 1106",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "active_import_limit", 0x1107, 1, "active_import_limit",
        "SOFAR G3 V1.22 row 613 Active_Power_Import_Limit; 2021 PDF row 1107",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "reactive_power_setpoint", 0x1108, 1, "reactive_power_setpoint",
        "SOFAR G3 V1.22 row 614 Reactive_Power_Setting; 2021 PDF row 1108",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "power_factor_setpoint", 0x1109, 1, "power_factor_setpoint",
        "SOFAR G3 V1.22 row 615 Power_Factor_Setting; 2021 PDF row 1109",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "active_power_limit_speed", 0x110A, 1, "active_power_limit_speed",
        "SOFAR G3 V1.22 row 616 Active_Power_Limit_Speed; 2021 PDF row 110A",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "reactive_power_response_time", 0x110B, 1, "reactive_power_response_time",
        "SOFAR G3 V1.22 row 617 Reactive_Power_Response_Time; 2021 PDF row 110B",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "svg_fixed_reactive_power_setting", 0x110C, 1,
        "svg_fixed_reactive_power_setting",
        "SOFAR G3 V1.22 row 618 SVG_Fixed_Reactive_Power_Setting; absent in 2021 PDF",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "energy_storage_mode", 0x1110, 1, "energy_storage_mode",
        "SOFAR G3 V1.22 row 620 Energy_Storage_Mode_Control; 2021 PDF row 1110",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "timed_control_enable", 0x1112, 1, "timed_control_enable",
        "SOFAR G3 V1.22 row 622 Timing_On_Off_Control; 2021 PDF row 1112",
        "remote_control_mask", 0x1100),
    EmsRequest(
        "passive_timeout", 0x1184, 1, "passive_timeout",
        "SOFAR G3 V1.22 row 654 Passive_Timeout; 2021 PDF row 1184",
        "remote3_mask", 0x1180),
    EmsRequest(
        "passive_timeout_action", 0x1185, 1, "passive_timeout_action",
        "SOFAR G3 V1.22 row 655 Passive_Timeout_Action; 2021 PDF row 1185",
        "remote3_mask", 0x1180),
    EmsRequest(
        "passive_manual_gdes", 0x1187, 2, "passive_manual_gdes",
        "SOFAR G3 V1.22 row 657 Passive_Manual_Gdes; 2021 PDF row 1187",
        "remote3_mask", 0x1180),
    EmsRequest(
        "passive_battery_min", 0x1189, 2, "passive_battery_min",
        "SOFAR G3 V1.22 row 659 Passive_Manual_Blo; 2021 PDF row 1189",
        "remote3_mask", 0x1180),
    EmsRequest(
        "passive_battery_max", 0x118B, 2, "passive_battery_max",
        "SOFAR G3 V1.22 row 661 Passive_Manual_Bup; 2021 PDF row 118B",
        "remote3_mask", 0x1180),
)

REVIEWED_REQUESTS = (REMOTE1_MASK_REQUEST, REMOTE3_MASK_REQUEST,
                     *_FOLLOWUP_REQUESTS)
_MASK_REQUESTS = (REMOTE1_MASK_REQUEST, REMOTE3_MASK_REQUEST)
_REQUEST_BY_NAME = {request.name: request for request in REVIEWED_REQUESTS}
_REQUIRED_DEFINITION_IDS = frozenset(r.definition_id for r in REVIEWED_REQUESTS)
# 2021-only scheduler/manual Gdz definitions are retained in the catalogue as
# unresolved research information but are never requested by this plan.
_LEGACY_2021_DEFINITION_IDS = frozenset({
    "legacy_passive_manual_gdzup", "legacy_passive_manual_gdzlo",
    "legacy_passive_scheduler_gdes_ante", "legacy_passive_scheduler_blo_ante",
    "legacy_passive_scheduler_bup_ante", "legacy_passive_scheduler_gdzup_ante",
    "legacy_passive_scheduler_gdzlo_ante", "legacy_passive_scheduler_gdes_post",
    "legacy_passive_scheduler_blo_post", "legacy_passive_scheduler_bup_post",
    "legacy_passive_scheduler_gdzup_post", "legacy_passive_scheduler_gdzlo_post",
    "legacy_passive_scheduler_start_time", "legacy_passive_scheduler_duration",
    "legacy_passive_scheduler_management_mode",
})


def load_ems_catalogue(path: str | Path = EMS_CATALOGUE):
    """Load and validate the separate disabled-by-default research catalogue."""
    path = Path(path)
    if not path.is_file():
        from .resources import bundled_asset_path
        path = bundled_asset_path(EMS_CATALOGUE) or path
    with path.open("rb") as stream:
        raw = tomllib.load(stream)
    if (raw.get("catalogue_id") != EMS_CATALOGUE_ID or
            raw.get("version") != EMS_CATALOGUE_VERSION):
        raise ValueError(
            f"EMS research requires {EMS_CATALOGUE_ID}@{EMS_CATALOGUE_VERSION}")
    if raw.get("research_only") is not True:
        raise ValueError("EMS catalogue must declare research_only = true")
    if raw.get("enabled_by_default") is not False:
        raise ValueError("EMS catalogue must declare enabled_by_default = false")
    if raw.get("application_write_permission") is not False:
        raise ValueError("EMS catalogue must declare application_write_permission = false")
    if raw.get("protocol_function_code") != 3:
        raise ValueError("EMS research catalogue permits function code 03 only")
    if "extends" in raw:
        raise ValueError("EMS research catalogue must remain independent (no extends)")
    catalogue = load_auxiliary(path)
    validate_ems_catalogue(catalogue)
    return catalogue


def validate_ems_catalogue(catalogue):
    if (catalogue.id != EMS_CATALOGUE_ID or
            catalogue.version != EMS_CATALOGUE_VERSION):
        raise ValueError("Unexpected EMS research catalogue identity/version")
    definitions = {definition.id: definition for definition in catalogue.definitions}
    missing = _REQUIRED_DEFINITION_IDS - set(definitions)
    if missing:
        raise ValueError(f"Missing EMS research definitions: {sorted(missing)}")
    for definition in catalogue.definitions:
        if definition.access not in ("R", "RW"):
            raise ValueError(f"{definition.id}: invalid documented access label")
    missing_legacy = _LEGACY_2021_DEFINITION_IDS - set(definitions)
    if missing_legacy:
        raise ValueError(
            f"Missing unresolved 2021-only EMS definitions: {sorted(missing_legacy)}")
    for request in REVIEWED_REQUESTS:
        if not 0 <= request.address <= 0xFFFF or request.count <= 0:
            raise ValueError("Invalid EMS research request range")
        if request.address + request.count > 0x10000:
            raise ValueError("EMS research request exceeds register space")
        definition = definitions.get(request.definition_id)
        if definition is None:
            raise ValueError(f"Missing definition {request.definition_id}")
        if (definition.address != request.address or
                definition.count != request.count):
            raise ValueError(f"Definition {request.definition_id} does not match plan")
        if request.mask_definition is not None:
            mask_definition = definitions.get(request.mask_definition)
            if (mask_definition is None or mask_definition.address != request.mask_address
                    or mask_definition.count != 4
                    or mask_definition.data_type != "MASK64"):
                raise ValueError(f"Invalid mask definition for {request.name}")
    return definitions


def authorized_request_pairs():
    """Exact (address, word_count) pairs authorized by the fixed EMS plan."""
    return frozenset((request.address, request.count)
                     for request in REVIEWED_REQUESTS)


def request_plan_document():
    """Serializable offline description of the fixed read-only plan."""
    return {
        "research_only": True,
        "function_code": 3,
        "writes_permitted": 0,
        "application_write_permission": False,
        "catalogue": EMS_CATALOGUE_ID,
        "catalogue_version": EMS_CATALOGUE_VERSION,
        "decoder_version": EMS_DECODER_VERSION,
        "default_min_request_interval_s": DEFAULT_MIN_REQUEST_INTERVAL_S,
        "minimum_conservative_request_interval_s":
            MIN_CONSERVATIVE_REQUEST_INTERVAL_S,
        "requests": [
            {
                "name": request.name,
                "address": request.address,
                "address_hex": f"0x{request.address:04X}",
                "count": request.count,
                "definition_id": request.definition_id,
                "mask_definition": request.mask_definition,
                "mask_address": request.mask_address,
                "documentation_reference": request.documentation_reference,
            }
            for request in REVIEWED_REQUESTS
        ],
        "legacy_2021_only_definitions_not_requested": sorted(
            _LEGACY_2021_DEFINITION_IDS),
    }


class EmsAllowlistTransport:
    """Expose only approved FC03 reads; no write or scan method exists."""

    def __init__(self, inner, allowed_pairs, calls=None):
        self._inner = inner
        self._allowed = frozenset(allowed_pairs)
        self._calls = calls if calls is not None else []

    def read_holding_registers(self, address, count):
        if (address, count) not in self._allowed:
            raise ValueError("Request outside the bounded EMS research plan")
        self._calls.append((address, count))
        return self._inner.read_holding_registers(address, count)

    def disconnect(self):
        self._inner.disconnect()


class _Ledger:
    def __init__(self):
        self.entries = []

    def add(self, **entry):
        self.entries.append(entry)
        return entry


def _modbus_exception(exc):
    """Return (is_modbus_exception, text, code) without inventing a frame."""
    code = getattr(exc, "exception_code", None)
    if not isinstance(code, int) or isinstance(code, bool):
        code = None
    name = type(exc).__name__
    text = transport_error_detail(exc)
    lower = f"{name}: {exc}".lower()
    known = {
        "illegaladdress": 2, "illegaldataaddress": 2,
        "illegalfunction": 1, "illegaldataaccess": 2, "illegaldatavalue": 3,
        "slavedevicefailure": 4, "serverdevicefailure": 4,
        "gatewaypathunavailable": 10, "gatewaytargetfailed": 11,
    }
    if code is None:
        for key, value in known.items():
            if key in name.lower():
                code = value
                break
    is_exception = (
        isinstance(exc, TransportModbusExceptionError) or code is not None or
        "modbus exception" in lower or "illegaladdress" in lower or
        "illegal address" in lower or "illegaldataaddress" in lower or
        "exception response" in lower)
    if not is_exception:
        return False, None, None
    if code is None:
        for key, value in known.items():
            if key in lower:
                code = value
                break
    return True, text or name, code


def _mask_evidence(entry, mask_definition, mask_address, target_address, count):
    """Preserve original mask words and distinguish unavailable/invalid/unsupported."""
    if entry["outcome"] != "success":
        return {
            "status": "mask_unavailable",
            "supported": None,
            "raw_words": entry.get("raw_words"),
            "mask_read_outcome": entry["outcome"],
            "mask_read_error": entry.get("error"),
            "snapshot_id": entry["snapshot_id"],
            "observed_at": entry.get("response_received_at"),
            "start_address": mask_address,
            "definition_id": mask_definition,
        }
    raw = tuple(entry["raw_words"])
    if len(raw) != 4:
        return {
            "status": "mask_unavailable",
            "supported": None,
            "raw_words": list(raw),
            "mask_read_outcome": "malformed_response",
            "mask_read_error": entry.get("error"),
            "snapshot_id": entry["snapshot_id"],
            "observed_at": entry.get("response_received_at"),
            "start_address": mask_address,
            "definition_id": mask_definition,
        }
    if not mask_self_bits_set(raw, mask_address):
        return {
            "status": "mask_invalid_self_bits_clear",
            "supported": None,
            "raw_words": list(raw),
            "snapshot_id": entry["snapshot_id"],
            "observed_at": entry.get("response_received_at"),
            "start_address": mask_address,
            "definition_id": mask_definition,
        }
    supported = all(mask_supports(raw, mask_address, target_address + offset)
                    for offset in range(count))
    return {
        "status": "declared_supported" if supported else "declared_unsupported",
        "supported": supported,
        "raw_words": list(raw),
        "snapshot_id": entry["snapshot_id"],
        "observed_at": entry.get("response_received_at"),
        "start_address": mask_address,
        "definition_id": mask_definition,
    }


def _pace(clock, sleeper, state, min_interval):
    if state["last_completed"] is None:
        return 0.0
    now = clock()
    wait = min_interval - (now - state["last_completed"])
    if wait <= 0:
        return 0.0
    sleeper(wait)
    return wait


def _read_once(device, transport, store, snapshot_id, definitions, request, *,
               mask_payload, state, clock, sleeper, min_interval, ledger):
    wait = _pace(clock, sleeper, state, min_interval)
    requested = datetime.now(timezone.utc)
    start = clock()
    outcome = None
    error = None
    raw = None
    exception_text = None
    exception_code = None
    transport_error_category = None
    with _serialized_channel(device):
        requested = datetime.now(timezone.utc)
        start = clock()
        try:
            words = tuple(transport.read_holding_registers(request.address,
                                                           request.count))
        except AcquisitionPaused:
            raise
        except Exception as exc:
            response_at = datetime.now(timezone.utc)
            latency = (clock() - start) * 1000
            is_exception, exception_text, exception_code = _modbus_exception(exc)
            transport_error_category = classify_transport_exception(exc)
            if is_exception:
                outcome = "modbus_exception"
            elif transport_error_category in _COMMUNICATION_ERROR_CATEGORIES:
                outcome = "communication_error"
            else:
                outcome = "transport_error"
            error = transport_error_detail(exc)
        else:
            response_at = datetime.now(timezone.utc)
            latency = (clock() - start) * 1000
            raw = words
            if len(words) != request.count:
                outcome = "malformed_response"
                error = (f"Expected {request.count} words, "
                         f"received {len(words)}")
            else:
                outcome = "success"
        state["last_completed"] = clock()
    block = BlockResult(request.name, request.address, request.count, requested,
                        response_at, latency, raw, outcome, error)
    block_id = store.add_auxiliary_block(snapshot_id, request.name, block)
    entry = {
        "device_id": device.id,
        "parameter_id": request.name,
        "request_name": request.name,
        "function_code": 3,
        "start_address": request.address,
        "register_count": request.count,
        "request_started_at": requested.isoformat(),
        "response_received_at": response_at.isoformat(),
        "response_duration_ms": latency,
        "rate_limit_wait_ms": round(wait * 1000, 3),
        "outcome": outcome,
        "error": error,
        "modbus_exception": exception_text,
        "modbus_exception_code": exception_code,
        "transport_error_category": transport_error_category,
        "raw_words": list(raw) if raw is not None else None,
        "capability_mask": mask_payload,
        "documentation_reference": request.documentation_reference,
        "semantic_qualification": "read_only_candidate_unvalidated",
        "block_id": block_id,
        "snapshot_id": snapshot_id,
        "acquisition_result": outcome,
    }
    if outcome == "success":
        definition = definitions[request.definition_id]
        try:
            decoded = decode_auxiliary(definition, raw)
            field = {
                "parameter_id": definition.id,
                "address": definition.address,
                "word_offset": 0,
                "word_count": definition.count,
                "raw_words": list(raw),
                "decoded_candidate": decoded["value"],
                "interpretation": decoded["interpretation"],
                "decode_status": decoded["status"],
                "unit": definition.unit,
                "scale": definition.scale,
                "data_type": definition.data_type,
                "word_order": definition.word_order,
                "access": definition.access,
                "definition_source": definition.source,
                "firmware_applicability": definition.applicability,
                "semantic_status": "documented_unverified",
                "capability_status": mask_payload["status"],
            }
            payload = {
                "block": request.name,
                "device_id": device.id,
                "address": request.address,
                "count": request.count,
                "function_code": 3,
                "raw_words": list(raw),
                "fields": {definition.id: field},
                "capability_mask": mask_payload,
                "documentation_reference": request.documentation_reference,
                "semantic_qualification": "read_only_candidate_unvalidated",
                "decoder_version": EMS_DECODER_VERSION,
            }
            store.add_auxiliary_value(
                block_id, payload, definition.unit, decoded["interpretation"],
                "documented_unverified", definition.source, EMS_DECODER_VERSION)
            entry["decoded_payload"] = payload
            entry["decoded_candidate"] = decoded["value"]
            entry["interpretation"] = decoded["interpretation"]
            entry["decode_status"] = decoded["status"]
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            store.set_auxiliary_decode_outcome(block_id, "error", message)
            entry["decode_error"] = message
    return ledger.add(**entry)


def _skip_entry(device, store, snapshot_id, request, mask_payload, ledger,
                reason, detail):
    at = datetime.now(timezone.utc)
    block = BlockResult(request.name, request.address, request.count, at, None,
                        None, None, reason, detail)
    block_id = store.add_auxiliary_block(snapshot_id, request.name, block)
    entry = {
        "device_id": device.id,
        "parameter_id": request.name,
        "request_name": request.name,
        "function_code": 3,
        "start_address": request.address,
        "register_count": request.count,
        "request_started_at": at.isoformat(),
        "response_received_at": None,
        "response_duration_ms": None,
        "rate_limit_wait_ms": 0.0,
        "outcome": reason,
        "error": detail,
        "modbus_exception": None,
        "modbus_exception_code": None,
        "transport_error_category": None,
        "raw_words": None,
        "capability_mask": mask_payload,
        "documentation_reference": request.documentation_reference,
        "semantic_qualification": "not_requested",
        "block_id": block_id,
        "snapshot_id": snapshot_id,
        "acquisition_result": reason,
    }
    ledger.add(**entry)
    return entry


def outcome_counts(entries):
    """Deterministic outcome counts for a diagnostic ledger."""
    counts = {}
    for entry in entries:
        outcome = entry["outcome"]
        counts[outcome] = counts.get(outcome, 0) + 1
    return dict(sorted(counts.items()))


def run_ems_diagnostic(device, transport, store, catalogue, *,
                       clock=time.monotonic, sleeper=time.sleep,
                       min_request_interval_s=DEFAULT_MIN_REQUEST_INTERVAL_S):
    """Execute the fixed read-only EMS plan against one device.

    Caller must hold exclusive ``ServiceOwnership`` and must not run while the
    operational acquisition service owns the channel. This function performs
    one bounded attempt per reviewed request and never retries.
    """
    if (isinstance(min_request_interval_s, bool) or
            not isinstance(min_request_interval_s, (int, float)) or
            not math.isfinite(min_request_interval_s) or
            min_request_interval_s < MIN_CONSERVATIVE_REQUEST_INTERVAL_S):
        raise ValueError(
            "min_request_interval_s must be at least "
            f"{MIN_CONSERVATIVE_REQUEST_INTERVAL_S} s for conservative EMS diagnostics")
    definitions = validate_ems_catalogue(catalogue)
    guarded = (transport if isinstance(transport, EmsAllowlistTransport)
               else EmsAllowlistTransport(transport, authorized_request_pairs()))
    snapshot_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc).isoformat()
    store.begin_auxiliary(snapshot_id, device.id, EMS_KIND, started,
                          catalogue.id, catalogue.version,
                          EMS_DECODER_VERSION,
                          compatibility_status="documented_unverified",
                          status="in_progress")
    ledger = _Ledger()
    state = {"last_completed": None}
    status = "completed"
    try:
        mask_entries = {}
        for request in _MASK_REQUESTS:
            mask_payload = {
                "status": "mask_read",
                "supported": None,
                "raw_words": None,
                "snapshot_id": snapshot_id,
                "start_address": request.address,
                "definition_id": request.definition_id,
            }
            entry = _read_once(
                device, guarded, store, snapshot_id, definitions, request,
                mask_payload=mask_payload, state=state, clock=clock,
                sleeper=sleeper, min_interval=min_request_interval_s,
                ledger=ledger)
            if entry["outcome"] == "success":
                raw = tuple(entry["raw_words"])
                mask_payload = {
                    "status": ("mask_valid" if mask_self_bits_set(
                        raw, request.address) else "mask_invalid_self_bits_clear"),
                    "supported": None,
                    "raw_words": list(raw),
                    "snapshot_id": snapshot_id,
                    "observed_at": entry["response_received_at"],
                    "start_address": request.address,
                    "definition_id": request.definition_id,
                }
                entry["capability_mask"] = mask_payload
                if "decoded_payload" in entry:
                    entry["decoded_payload"]["capability_mask"] = mask_payload
            mask_entries[request.definition_id] = entry
        mask_evidence = {}
        for request in _MASK_REQUESTS:
            mask_definition = definitions[request.definition_id]
            # Placeholder target only selects the mask base; per-request target
            # evaluation happens below with exact address/count.
            mask_evidence[request.definition_id] = {
                "entry": mask_entries[request.definition_id],
                "definition": mask_definition,
                "address": request.address,
            }
        for request in _FOLLOWUP_REQUESTS:
            evidence_record = mask_evidence[request.mask_definition]
            mask_payload = _mask_evidence(
                evidence_record["entry"], request.mask_definition,
                request.mask_address, request.address, request.count)
            if mask_payload["status"] != "declared_supported":
                reason = ("mask_unavailable"
                          if mask_payload["status"] == "mask_unavailable"
                          else "capability_unknown"
                          if mask_payload["status"] == "mask_invalid_self_bits_clear"
                          else "unsupported_by_mask")
                detail = {
                    "mask_unavailable": "Not requested: capability mask read did not succeed",
                    "capability_unknown": "Not requested: capability mask self-bits are invalid",
                    "unsupported_by_mask": "Not requested: capability mask declares an address unsupported",
                }[reason]
                _skip_entry(device, store, snapshot_id, request, mask_payload,
                            ledger, reason, detail)
                continue
            _read_once(
                device, guarded, store, snapshot_id, definitions, request,
                mask_payload=mask_payload, state=state, clock=clock,
                sleeper=sleeper, min_interval=min_request_interval_s,
                ledger=ledger)
    except BaseException:
        status = "interrupted"
        raise
    finally:
        if any(entry["outcome"] != "success" for entry in ledger.entries):
            if status == "completed":
                status = "partial"
        store.finish_auxiliary(snapshot_id,
                               datetime.now(timezone.utc).isoformat(),
                               status=status)
    return snapshot_id, ledger.entries
