"""Bounded, research-only FC03 configuration probe.

This module is deliberately not imported by the production worker, web service
or any scheduled job. It implements the exact documented request plan authorized
for the ARI/Labor regulation investigation and is intended to run only under
exclusive ``ServiceOwnership`` when the operational service is not running.

Rules enforced here:

* function code 03 reads only through the existing transport interface;
* fixed address/count allowlist from the reviewed plan, never a scan;
* one initial attempt and at most one retry for a non-Modbus transient failure;
* no retry of a confirmed Modbus exception;
* one bounded individual fallback after an exception on the grouped
  ``0x1069/3`` request;
* capability masks remain unchanged and are preserved alongside every result;
* explicit, address-specific research exceptions are limited to ``0x1060`` and
  ``0x1069``-``0x106B`` and are recorded as nonpersistent run-time exceptions;
* raw words are committed before decoding; local decode/storage failures are
  kept distinct from communication outcomes;
* every attempt is returned in an auditable ledger.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import uuid

from .acquisition import _serialized_channel
from .acquisition_control import AcquisitionPaused
from .auxiliary import (decode_auxiliary, load_auxiliary, mask_self_bits_set,
                        mask_supports)
from .measurements import BlockResult

RESEARCH_DECODER_VERSION = "ari-sofar-targeted-research/0.1.0"
RESEARCH_CATALOGUE_VERSION = "0.6.0-candidate7"
RESEARCH_CATALOGUE = "registers/sofar_g3_aux_122_candidate7.toml"
RESEARCH_KIND = "targeted_regulation_research"


@dataclass(frozen=True)
class ProbeRequest:
    """One exact authorized FC03 request and optional fallback requests."""

    name: str
    address: int
    count: int
    definition_ids: tuple[str, ...]
    documentation_reference: str
    mask_definition: str | None = None
    mask_address: int | None = None
    mask_exception: bool = False
    fallback: tuple["ProbeRequest", ...] = ()


def _single(name, definition_id, address, reference, *, mask_definition=None,
            mask_address=None, mask_exception=False):
    return ProbeRequest(name, address, 1, (definition_id,), reference,
                        mask_definition, mask_address, mask_exception)


PCC_POWER_GROUP = ProbeRequest(
    "pcc_power_group", 0x1069, 3,
    ("pcc_power_deviation", "pcc_input_power_control", "pcc_input_limit_power"),
    "SOFAR G3 V1.22 sheet 3 rows 569-571; manual V13.2 §7.4.3 items 12-13",
    "config_battery_mask", 0x1040, True,
    (
        _single("pcc_power_deviation", "pcc_power_deviation", 0x1069,
                "SOFAR G3 V1.22 sheet 3 row 569, PCCPowerDeviation",
                mask_definition="config_battery_mask", mask_address=0x1040,
                mask_exception=True),
        _single("pcc_input_power_control", "pcc_input_power_control", 0x106A,
                "SOFAR G3 V1.22 sheet 3 row 570, PCCInputPowerControl",
                mask_definition="config_battery_mask", mask_address=0x1040,
                mask_exception=True),
        _single("pcc_input_limit_power", "pcc_input_limit_power", 0x106B,
                "SOFAR G3 V1.22 sheet 3 row 571, PCCInputLimitPower",
                mask_definition="config_battery_mask", mask_address=0x1040,
                mask_exception=True),
    ))

PCC_SOURCE_REQUESTS = (
    _single("pcc_measurement_source_mode", "pcc_measurement_source_mode", 0x1060,
            "SOFAR G3 V1.22 sheet 3 row 560, PCCSampleMode; 2021 PDF Basic Configuration",
            mask_definition="config_battery_mask", mask_address=0x1040,
            mask_exception=True),
    _single("ct_ratio", "ct_ratio", 0x1062,
            "SOFAR G3 V1.22 sheet 3 row 562, CT_rate",
            mask_definition="config_battery_mask", mask_address=0x1040),
)

EPS_REQUEST = _single(
    "eps_control", "eps_control", 0x1029,
    "SOFAR G3 V1.22 sheet 3 row 512, EPS_Control; 2021 PDF 0x1029",
    mask_definition="config_basic_mask", mask_address=0x1000)

INPUT_CHANNEL_DEFINITIONS = (
    ("input_type_channel0_config", 0x1011),
    ("input_type_channel1_config", 0x1012),
    ("input_type_channel2_config", 0x1013),
    ("input_type_channel3_config", 0x1014),
)

COUNTRY_MASK_REQUEST = ProbeRequest(
    "core1_capability_mask", 0x2000, 4, ("core1_capability_mask",),
    "SOFAR G3 V1.22 sheet 3 row 725, AddressMask_Config_Core1; 2021 PDF 0x2000-0x2003")

COUNTRY_PROFILE_REQUESTS = (
    _single("country_code", "country_code", 0x2004,
            "SOFAR G3 V1.22 sheet 3 row 726, Country_Code; 2021 PDF 0x2004"),
    _single("safety_version", "safety_version", 0x2005,
            "SOFAR G3 V1.22 sheet 3 row 727, Safety_Version; 2021 PDF 0x2005"),
)

REGULATION_REFRESH_REQUESTS = (
    _single("export_limitation_mode", "export_limitation_mode", 0x1023,
            "SOFAR G3 V1.22 sheet 3 row 506; 2021 PDF 0x1023",
            mask_definition="config_basic_mask", mask_address=0x1000),
    _single("export_power_limit", "export_power_limit", 0x1024,
            "SOFAR G3 V1.22 sheet 3 row 507; 2021 PDF 0x1024",
            mask_definition="config_basic_mask", mask_address=0x1000),
    _single("parallel_control", "parallel_control", 0x1035,
            "SOFAR G3 V1.22 sheet 3 row 524; 2021 PDF 0x1035",
            mask_definition="config_basic_mask", mask_address=0x1000),
    _single("unbalanced_support", "unbalanced_support", 0x1038,
            "SOFAR G3 V1.22 sheet 3 row 527; 2021 PDF 0x1038",
            mask_definition="config_basic_mask", mask_address=0x1000),
    _single("bms_communication_protocol", "bms_communication_protocol", 0x1046,
            "SOFAR G3 V1.22 sheet 3 row 538, BatConfig_Potocol",
            mask_definition="config_battery_mask", mask_address=0x1040),
    _single("battery_max_charge_current", "battery_max_charge_current", 0x104B,
            "SOFAR G3 V1.22 sheet 3 row 543, BatConfig_Current_Charge_Limit",
            mask_definition="config_battery_mask", mask_address=0x1040),
    _single("battery_max_discharge_current", "battery_max_discharge_current", 0x104C,
            "SOFAR G3 V1.22 sheet 3 row 544, BatConfig_Current_Discharge_Limit",
            mask_definition="config_battery_mask", mask_address=0x1040),
    _single("battery_depth_of_discharge", "battery_depth_of_discharge", 0x104D,
            "SOFAR G3 V1.22 sheet 3 row 545, BatConfig_Depth_of_Discharge",
            mask_definition="config_battery_mask", mask_address=0x1040),
    _single("battery_end_of_discharge", "battery_end_of_discharge", 0x104E,
            "SOFAR G3 V1.22 sheet 3 row 546, BatConfig_End_of_Discharge",
            mask_definition="config_battery_mask", mask_address=0x1040),
    _single("power_control_flags", "power_control_flags", 0x1105,
            "SOFAR G3 V1.22 sheet 3 row 611, Power_Control; 2021 PDF 0x1105",
            mask_definition="remote_control_mask", mask_address=0x1100),
    _single("active_export_limit", "active_export_limit", 0x1106,
            "SOFAR G3 V1.22 sheet 3 row 612, Active_Power_Export_Limit",
            mask_definition="remote_control_mask", mask_address=0x1100),
    _single("active_import_limit", "active_import_limit", 0x1107,
            "SOFAR G3 V1.22 sheet 3 row 613, Active_Power_Import_Limit",
            mask_definition="remote_control_mask", mask_address=0x1100),
    _single("reactive_power_setpoint", "reactive_power_setpoint", 0x1108,
            "SOFAR G3 V1.22 sheet 3 row 614, Reactive_Power_Setting",
            mask_definition="remote_control_mask", mask_address=0x1100),
    _single("power_factor_setpoint", "power_factor_setpoint", 0x1109,
            "SOFAR G3 V1.22 sheet 3 row 615, Power_Factor_Setting",
            mask_definition="remote_control_mask", mask_address=0x1100),
    _single("energy_storage_mode", "energy_storage_mode", 0x1110,
            "SOFAR G3 V1.22 sheet 3 row 620, Energy_Storage_Mode_Control",
            mask_definition="remote_control_mask", mask_address=0x1100),
)

PLAN_NAMES = ("pcc_regulation", "pcc_source", "eps", "input_channels",
              "country_profile", "regulation_refresh")
EXPLICIT_MASK_EXCEPTION_ADDRESSES = frozenset({0x1060, 0x1069, 0x106A, 0x106B})


def load_research_catalogue(path=RESEARCH_CATALOGUE):
    path = Path(path)
    if not path.is_file():
        from .resources import bundled_asset_path
        path = bundled_asset_path(RESEARCH_CATALOGUE) or path
    catalogue = load_auxiliary(path)
    if (catalogue.id != "sofar_g3_aux_122_research" or
            catalogue.version != RESEARCH_CATALOGUE_VERSION):
        raise ValueError(
            f"Targeted research requires sofar_g3_aux_122_research@"
            f"{RESEARCH_CATALOGUE_VERSION}")
    return catalogue


def validate_research_catalogue(catalogue):
    definitions = {d.id: d for d in catalogue.definitions}
    required = {
        "config_basic_mask", "config_battery_mask", "remote_control_mask",
        "pcc_power_deviation", "pcc_input_power_control", "pcc_input_limit_power",
        "pcc_measurement_source_mode", "ct_ratio", "eps_control",
        "input_type_channel0_config", "input_type_channel1_config",
        "input_type_channel2_config", "input_type_channel3_config",
        "core1_capability_mask", "country_code", "safety_version",
        "export_limitation_mode", "export_power_limit", "parallel_control",
        "unbalanced_support", "bms_communication_protocol",
        "battery_max_charge_current", "battery_max_discharge_current",
        "battery_depth_of_discharge", "battery_end_of_discharge",
        "power_control_flags", "active_export_limit", "active_import_limit",
        "reactive_power_setpoint", "power_factor_setpoint", "energy_storage_mode",
    }
    missing = required - set(definitions)
    if missing:
        raise ValueError(f"Missing targeted research definitions: {sorted(missing)}")
    for request in _all_static_requests():
        if request.address + request.count > 0x10000 or request.count <= 0:
            raise ValueError("Invalid targeted request range")
        if request.mask_exception and request.address not in EXPLICIT_MASK_EXCEPTION_ADDRESSES:
            raise ValueError("Mask exception is outside the explicit authorized scope")
        if request.mask_exception and request.count != 1 and request.name != "pcc_power_group":
            raise ValueError("Mask exception word count is outside the authorized scope")
        for definition_id in request.definition_ids:
            definition = definitions.get(definition_id)
            if definition is None:
                raise ValueError(f"Missing definition {definition_id}")
            if not (request.address <= definition.address and
                    definition.address + definition.count <=
                    request.address + request.count):
                raise ValueError(f"Definition {definition_id} outside request block")
    return definitions


def _all_static_requests():
    requests = [PCC_POWER_GROUP, *PCC_POWER_GROUP.fallback, *PCC_SOURCE_REQUESTS,
                EPS_REQUEST, COUNTRY_MASK_REQUEST, *COUNTRY_PROFILE_REQUESTS,
                *REGULATION_REFRESH_REQUESTS]
    return tuple(requests)


def _modbus_exception(exc):
    name = type(exc).__name__
    text = str(exc)
    lower = f"{name}: {text}".lower()
    known = {
        "illegaladdress": 2, "illegaldataaddress": 2,
        "illegalfunction": 1, "illegaldataaccess": 2, "illegaldatavalue": 3,
        "slavedevicefailure": 4, "serverdevicefailure": 4,
        "gatewaypathunavailable": 10, "gatewaytargetfailed": 11,
    }
    code = None
    for key, value in known.items():
        if key in name.lower():
            code = value
            break
    is_exception = (
        code is not None or "modbus exception" in lower or
        "illegaladdress" in lower or "illegal address" in lower or
        "illegaldataaddress" in lower or "exception response" in lower)
    if not is_exception:
        return None, None
    if code is None:
        for key, value in known.items():
            if key in lower:
                code = value
                break
    return text or name, code


def latest_stored_mask(store, device_id, definition_id):
    """Return latest stored successful mask evidence without any request."""
    row = store.db.execute(
        """SELECT b.raw_words_json,b.response_received_at,b.start_address,
                  s.snapshot_id,s.started_at
           FROM auxiliary_snapshots s
           JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
           WHERE s.device_id=? AND b.parameter_id=? AND b.outcome='success'
             AND b.raw_words_json IS NOT NULL
           ORDER BY s.started_at DESC,b.block_id DESC LIMIT 1""",
        (device_id, definition_id)).fetchone()
    if row is None:
        return None
    raw = tuple(json.loads(row[0]))
    if len(raw) != 4 or any(not isinstance(w, int) or not 0 <= w <= 65535 for w in raw):
        return None
    return {"raw_words": raw, "observed_at": row[1] or row[4],
            "snapshot_id": row[3], "start_address": row[2],
            "definition_id": definition_id}


def _mask_evidence_payload(evidence, mask_address, target_address, count):
    if evidence is None:
        return {"status": "mask_unavailable", "supported": None,
                "raw_words": None}
    raw = tuple(evidence["raw_words"])
    valid = mask_self_bits_set(raw, mask_address)
    if not valid:
        supported = None
        status = "mask_invalid_self_bits_clear"
    else:
        supported = all(mask_supports(raw, mask_address, target_address + i)
                        for i in range(count))
        status = "declared_supported" if supported else "declared_unsupported"
    return {"status": status, "supported": supported,
            "raw_words": list(raw), "snapshot_id": evidence["snapshot_id"],
            "observed_at": evidence["observed_at"],
            "start_address": evidence["start_address"],
            "definition_id": evidence["definition_id"]}



def authorized_request_pairs(plans=PLAN_NAMES):
    """Exact (address, word_count) pairs authorized by the selected plans."""
    pairs = set()
    def add(request):
        pairs.add((request.address, request.count))
        for fallback in request.fallback:
            add(fallback)
    if "pcc_regulation" in plans:
        add(PCC_POWER_GROUP)
    if "pcc_source" in plans:
        for request in PCC_SOURCE_REQUESTS:
            add(request)
    if "eps" in plans:
        add(EPS_REQUEST)
    if "input_channels" in plans:
        pairs.update({(0x1011, 4), (0x1011, 1), (0x1012, 1),
                      (0x1013, 1), (0x1014, 1)})
    if "country_profile" in plans:
        add(COUNTRY_MASK_REQUEST)
        for request in COUNTRY_PROFILE_REQUESTS:
            add(request)
    if "regulation_refresh" in plans:
        for request in REGULATION_REFRESH_REQUESTS:
            add(request)
    return frozenset(pairs)


class ProbeAllowlistTransport:
    """Expose only approved FC03 reads; no write or scan method exists."""

    def __init__(self, inner, allowed_pairs, calls=None):
        self._inner = inner
        self._allowed = frozenset(allowed_pairs)
        self._calls = calls if calls is not None else []

    def read_holding_registers(self, address, count):
        if (address, count) not in self._allowed:
            raise ValueError("Request outside the bounded targeted research plan")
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


def _read_attempt(device, transport, store, snapshot_id, request, *,
                  address, count, parameter_name, attempt_number,
                  ledger, plan_name, mask_payload):
    requested = datetime.now(timezone.utc)
    outcome = None
    error = None
    raw = None
    exception_text = None
    exception_code = None
    with _serialized_channel(device):
        requested = datetime.now(timezone.utc)
        start = time.monotonic()
        try:
            words = tuple(transport.read_holding_registers(address, count))
        except AcquisitionPaused:
            raise
        except Exception as exc:
            response_at = datetime.now(timezone.utc)
            latency = (time.monotonic() - start) * 1000
            exception_text, exception_code = _modbus_exception(exc)
            outcome = "communication_error"
            error = f"{type(exc).__name__}: {exc}"
        else:
            response_at = datetime.now(timezone.utc)
            latency = (time.monotonic() - start) * 1000
            raw = words
            if len(words) != count:
                outcome = "malformed_response"
                error = f"Expected {count} words, received {len(words)}"
            else:
                outcome = "success"
    block = BlockResult(parameter_name, address, count, requested, response_at,
                        latency, raw, outcome, error)
    block_id = store.add_auxiliary_block(snapshot_id, parameter_name, block)
    entry = {
        "device_id": device.id,
        "plan": plan_name,
        "parameter_id": parameter_name,
        "request_name": request.name if request is not None else parameter_name,
        "function_code": 3,
        "start_address": address,
        "register_count": count,
        "request_started_at": requested.isoformat(),
        "response_received_at": response_at.isoformat(),
        "response_duration_ms": latency,
        "attempt": attempt_number,
        "outcome": outcome,
        "error": error,
        "modbus_exception": exception_text,
        "modbus_exception_code": exception_code,
        "modbus_exception_code_note": (
            "derived from transport exception name; raw RTU exception frame is not exposed by transport"
            if exception_code is not None else None),
        "raw_words": list(raw) if raw is not None else None,
        "capability_mask": mask_payload,
        "documentation_reference": (request.documentation_reference
                                    if request is not None else None),
        "semantic_qualification": "read_only_candidate_unvalidated",
        "block_id": block_id,
        "snapshot_id": snapshot_id,
        "acquisition_result": outcome,
    }
    if outcome == "success":
        try:
            payload = {
                "block": parameter_name,
                "device_id": device.id,
                "plan": plan_name,
                "address": address,
                "count": count,
                "function_code": 3,
                "raw_words": list(raw),
                "fields": _decode_fields(request, address, raw, mask_payload),
                "capability_mask": mask_payload,
                "exception_to_mask_restriction": bool(
                    mask_payload.get("exception_applied")),
                "documentation_reference": request.documentation_reference,
                "semantic_qualification": "read_only_candidate_unvalidated",
                "decoder_version": RESEARCH_DECODER_VERSION,
            }
            store.add_auxiliary_value(
                block_id, payload, "mixed",
                f"targeted_regulation_research/{plan_name}",
                "documented_unverified", request.documentation_reference,
                RESEARCH_DECODER_VERSION)
            entry["decoded_payload"] = payload
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            store.set_auxiliary_decode_outcome(block_id, "error", message)
            entry["decode_error"] = message
    ledger.add(**entry)
    return entry


def _decode_fields(request, address, raw, mask_payload):
    definitions = getattr(request, "_definitions", None)
    # Definitions are attached by the caller through a small lookup wrapper.
    if definitions is None:
        definitions = {}
    fields = {}
    for definition_id in request.definition_ids:
        definition = definitions.get(definition_id)
        if definition is None:
            raise ValueError(f"Missing definition {definition_id}")
        offset = definition.address - address
        if offset < 0 or offset + definition.count > len(raw):
            raise ValueError("Definition outside response block")
        words = raw[offset:offset + definition.count]
        decoded = decode_auxiliary(definition, words)
        fields[definition_id] = {
            "parameter_id": definition.id,
            "address": definition.address,
            "word_offset": offset,
            "word_count": definition.count,
            "raw_words": list(words),
            "decoded_candidate": decoded["value"],
            "interpretation": decoded["interpretation"],
            "decode_status": decoded["status"],
            "unit": definition.unit,
            "scale": definition.scale,
            "data_type": definition.data_type,
            "access": definition.access,
            "definition_source": definition.source,
            "firmware_applicability": definition.applicability,
            "semantic_status": "documented_unverified",
            "capability_status": mask_payload["status"],
            "exception_applied": bool(mask_payload.get("exception_applied")),
        }
    return fields


def _with_definitions(request, definitions):
    """Return a shallow wrapper carrying catalogue definitions for decoding."""
    return _RequestWithDefinitions(request, definitions)


class _RequestWithDefinitions:
    def __init__(self, request, definitions):
        self._request = request
        self._definitions = definitions
        self.name = request.name
        self.address = request.address
        self.count = request.count
        self.definition_ids = request.definition_ids
        self.documentation_reference = request.documentation_reference
        self.mask_definition = request.mask_definition
        self.mask_address = request.mask_address
        self.mask_exception = request.mask_exception
        self.fallback = request.fallback


def _skip_entry(device, store, snapshot_id, request, mask_payload, ledger,
                plan_name, *, address=None, count=None, parameter_name=None,
                reason="unsupported_by_mask", detail=None):
    addr = request.address if address is None else address
    cnt = request.count if count is None else count
    name = request.name if parameter_name is None else parameter_name
    at = datetime.now(timezone.utc)
    block = BlockResult(name, addr, cnt, at, None, None, None, reason,
                        detail or f"Not requested: {reason}")
    block_id = store.add_auxiliary_block(snapshot_id, name, block)
    entry = {
        "device_id": device.id, "plan": plan_name, "parameter_id": name,
        "request_name": request.name, "function_code": 3,
        "start_address": addr, "register_count": cnt,
        "request_started_at": at.isoformat(), "response_received_at": None,
        "response_duration_ms": None, "attempt": 0,
        "outcome": reason, "error": detail or f"Not requested: {reason}",
        "modbus_exception": None, "modbus_exception_code": None,
        "raw_words": None, "capability_mask": mask_payload,
        "documentation_reference": request.documentation_reference,
        "semantic_qualification": "not_requested",
        "block_id": block_id, "snapshot_id": snapshot_id,
        "acquisition_result": reason,
    }
    ledger.add(**entry)
    return entry


def _execute_request(device, transport, store, snapshot_id, request, *,
                     definitions, ledger, plan_name, mask_payload_fn,
                     allow_retry=True, attempt_prefix=""):
    mask_payload = mask_payload_fn(request)
    if request.mask_exception:
        mask_payload = {**mask_payload,
                        "exception_authorized": True,
                        "exception_applied": mask_payload.get("supported") is not True,
                        "exception_scope": "explicit_bounded_targeted_research_only"}
    if (request.mask_definition is not None and not request.mask_exception and
            mask_payload.get("supported") is not True):
        status = mask_payload["status"]
        reason = ("mask_unavailable" if status == "mask_unavailable" else
                  "capability_unknown" if status == "mask_invalid_self_bits_clear" else
                  "unsupported_by_mask")
        return [_skip_entry(
            device, store, snapshot_id, request, mask_payload, ledger, plan_name,
            reason=reason,
            parameter_name=f"{attempt_prefix}{request.name}")]
    wrapped = _with_definitions(request, definitions)
    first = _read_attempt(
        device, transport, store, snapshot_id, wrapped,
        address=request.address, count=request.count,
        parameter_name=f"{attempt_prefix}{request.name}", attempt_number=1,
        ledger=ledger, plan_name=plan_name, mask_payload=mask_payload)
    attempts = [first]
    transient = (first["outcome"] == "communication_error" and
                 first["modbus_exception"] is None)
    if allow_retry and transient:
        second = _read_attempt(
            device, transport, store, snapshot_id, wrapped,
            address=request.address, count=request.count,
            parameter_name=f"{attempt_prefix}{request.name}_retry1",
            attempt_number=2, ledger=ledger, plan_name=plan_name,
            mask_payload=mask_payload)
        attempts.append(second)
    return attempts


def _mask_for_request_factory(store, device, mask_cache):
    def get(request):
        if request.mask_definition is None or request.mask_address is None:
            return {"status": "not_mask_gated", "supported": None,
                    "raw_words": None}
        key = request.mask_definition
        if key not in mask_cache:
            mask_cache[key] = latest_stored_mask(store, device.id, key)
        evidence = mask_cache[key]
        payload = _mask_evidence_payload(
            evidence, request.mask_address, request.address, request.count)
        payload["exception_applied"] = False
        return payload
    return get


def _run_country_profile(device, transport, store, snapshot_id, definitions,
                          ledger, plan_name):
    fresh_mask = None
    mask_payload_base = {"status": "fresh_mask_not_acquired", "supported": None,
                         "raw_words": None, "exception_applied": False}
    attempts = _execute_request(
        device, transport, store, snapshot_id, COUNTRY_MASK_REQUEST,
        definitions=definitions, ledger=ledger, plan_name=plan_name,
        mask_payload_fn=lambda _r: mask_payload_base)
    first = attempts[0]
    if first["outcome"] != "success":
        return
    raw = tuple(first["raw_words"])
    if not mask_self_bits_set(raw, 0x2000):
        status = "mask_invalid_self_bits_clear"
    else:
        status = "mask_valid"
    fresh_mask = {"raw_words": raw, "status": status,
                  "snapshot_id": snapshot_id,
                  "observed_at": first["response_received_at"],
                  "start_address": 0x2000,
                  "definition_id": "core1_capability_mask"}
    for request in COUNTRY_PROFILE_REQUESTS:
        if status != "mask_valid":
            mask_payload = {
                "status": status, "supported": None, "raw_words": list(raw),
                "snapshot_id": snapshot_id,
                "observed_at": first["response_received_at"],
                "start_address": 0x2000,
                "definition_id": "core1_capability_mask",
                "exception_applied": False,
            }
            _skip_entry(device, store, snapshot_id, request, mask_payload,
                        ledger, plan_name, reason="capability_unknown",
                        detail="Not requested: 0x2000 mask unavailable or invalid")
            continue
        supported = mask_supports(raw, 0x2000, request.address)
        mask_payload = {
            "status": "declared_supported" if supported else "declared_unsupported",
            "supported": supported, "raw_words": list(raw),
            "snapshot_id": snapshot_id,
            "observed_at": first["response_received_at"],
            "start_address": 0x2000,
            "definition_id": "core1_capability_mask",
            "exception_applied": False,
        }
        if not supported:
            _skip_entry(device, store, snapshot_id, request, mask_payload,
                        ledger, plan_name, reason="unsupported_by_mask",
                        detail="Not requested: 0x2000 mask declares the address unsupported")
            continue
        _execute_request(
            device, transport, store, snapshot_id, request,
            definitions=definitions, ledger=ledger, plan_name=plan_name,
            mask_payload_fn=lambda _r, p=mask_payload: dict(p))


def _run_input_channels(device, transport, store, snapshot_id, definitions,
                        ledger, plan_name, mask_for):
    # Reuse stored basic mask and evaluate each documented channel address.
    evidence = latest_stored_mask(store, device.id, "config_basic_mask")
    base = _mask_evidence_payload(evidence, 0x1000, 0x1011, 4)
    if base.get("supported") is True:
        request = ProbeRequest(
            "input_type_channels0_3_config", 0x1011, 4,
            tuple(definition_id for definition_id, _ in INPUT_CHANNEL_DEFINITIONS),
            "SOFAR G3 V1.22 sheet 3 row 503; 2021 PDF Basic Configuration 0x1011-0x1020",
            "config_basic_mask", 0x1000)
        _execute_request(
            device, transport, store, snapshot_id, request,
            definitions=definitions, ledger=ledger, plan_name=plan_name,
            mask_payload_fn=mask_for)
        return
    # Labor-style mask: read only individually supported documented addresses.
    for definition_id, address in INPUT_CHANNEL_DEFINITIONS:
        request = _single(
            definition_id, definition_id, address,
            "SOFAR G3 V1.22 sheet 3 row 503; 2021 PDF Basic Configuration 0x1011-0x1020",
            mask_definition="config_basic_mask", mask_address=0x1000)
        _execute_request(
            device, transport, store, snapshot_id, request,
            definitions=definitions, ledger=ledger, plan_name=plan_name,
            mask_payload_fn=mask_for)


def run_device_probe(device, transport, store, catalogue, *, plans=PLAN_NAMES,
                     clock=None):
    """Execute one bounded targeted research sequence against one device.

    Caller must hold exclusive ServiceOwnership and must not run while the
    operational acquisition service owns the channel.
    """
    definitions = validate_research_catalogue(catalogue)
    if any(plan not in PLAN_NAMES for plan in plans):
        raise ValueError("Unknown targeted research plan")
    snapshot_id = str(uuid.uuid4())
    started = datetime.now(timezone.utc).isoformat()
    store.begin_auxiliary(snapshot_id, device.id, RESEARCH_KIND, started,
                          catalogue.id, catalogue.version,
                          RESEARCH_DECODER_VERSION,
                          compatibility_status="documented_unverified",
                          status="in_progress")
    ledger = _Ledger()
    mask_cache = {}
    mask_for = _mask_for_request_factory(store, device, mask_cache)
    status = "completed"
    try:
        for plan in plans:
            if plan == "pcc_regulation":
                attempts = _execute_request(
                    device, transport, store, snapshot_id, PCC_POWER_GROUP,
                    definitions=definitions, ledger=ledger, plan_name=plan,
                    mask_payload_fn=mask_for)
                last = attempts[-1]
                if last["outcome"] != "success" and last["modbus_exception"] is not None:
                    for fallback in PCC_POWER_GROUP.fallback:
                        _execute_request(
                            device, transport, store, snapshot_id, fallback,
                            definitions=definitions, ledger=ledger,
                            plan_name=plan, mask_payload_fn=mask_for)
            elif plan == "pcc_source":
                for request in PCC_SOURCE_REQUESTS:
                    _execute_request(
                        device, transport, store, snapshot_id, request,
                        definitions=definitions, ledger=ledger,
                        plan_name=plan, mask_payload_fn=mask_for)
            elif plan == "eps":
                _execute_request(
                    device, transport, store, snapshot_id, EPS_REQUEST,
                    definitions=definitions, ledger=ledger, plan_name=plan,
                    mask_payload_fn=mask_for)
            elif plan == "input_channels":
                _run_input_channels(device, transport, store, snapshot_id,
                                    definitions, ledger, plan, mask_for)
            elif plan == "country_profile":
                _run_country_profile(device, transport, store, snapshot_id,
                                      definitions, ledger, plan)
            elif plan == "regulation_refresh":
                for request in REGULATION_REFRESH_REQUESTS:
                    _execute_request(
                        device, transport, store, snapshot_id, request,
                        definitions=definitions, ledger=ledger,
                        plan_name=plan, mask_payload_fn=mask_for)
    except BaseException:
        status = "interrupted"
        raise
    finally:
        if any(entry["outcome"] not in ("success",) for entry in ledger.entries):
            if status == "completed":
                status = "partial"
        store.finish_auxiliary(snapshot_id,
                               datetime.now(timezone.utc).isoformat(),
                               status=status)
    return snapshot_id, ledger.entries
