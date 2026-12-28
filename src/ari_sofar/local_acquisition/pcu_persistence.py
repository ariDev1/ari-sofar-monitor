"""Owner-only atomic persistence of the last verified dual-PCU investigation.

Only a compact, validated successful one-shot capture is persisted.  This is
not a continuous measurement database: the file is written atomically once
when a verified dual-PCU investigation completes, reloaded at startup, and
never rewritten by the normal acquisition loop.  Historical captures remain
qualified as ``last_verified`` in the Viewer and are never integrated as live
energy samples.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import threading
from typing import Any, Callable, Mapping

from .pcu_investigation import (
    PCU_ELECTRICAL_ADDRESS,
    PCU_ELECTRICAL_COUNT,
    PCU_IDENTITY_ADDRESS,
    PCU_IDENTITY_COUNT,
    PCU_INVESTIGATION_CONTRACT,
    PCU_POPULATION_ADDRESS,
    PCU_POPULATION_COUNT,
    PCU_SELECTOR_ADDRESS,
    PCU_STATE_TEMPERATURE_ADDRESS,
    PCU_STATE_TEMPERATURE_COUNT,
    decode_pcu_electrical,
    decode_pcu_identity,
    decode_pcu_state_temperature,
)

PCU_COMMISSIONING_RESULT_CONTRACT = "ari_sofar_pcu_commissioning_v1"
PCU_LAST_VERIFIED_SCHEMA = "ari_sofar_pcu_last_verified_v1"
PCU_LAST_VERIFIED_FILENAME = "pcu-investigation-last-verified.json"
PCU_LAST_VERIFIED_MAX_BYTES = 512 * 1024
PCU_DUAL_LAST_VERIFIED_SCHEMA = "ari_sofar_pcu_dual_last_verified_v1"
PCU_DUAL_LAST_VERIFIED_FILENAME = "pcu-dual-last-verified.json"
PCU_DUAL_LAST_VERIFIED_MAX_BYTES = 256 * 1024
PCU_SELECTED_IDENTITY_CONTRACT = "ari_sofar_pcu_selected_identity_v1"
PCU_SELECTED_IDENTITY_SCHEMA = "ari_sofar_pcu_selected_identity_v1"
PCU_SELECTED_IDENTITY_FILENAME = "pcu-selected-identity.json"
PCU_SELECTED_IDENTITY_MAX_BYTES = 64 * 1024

VERIFIED_CONTRACTS = frozenset({
    PCU_INVESTIGATION_CONTRACT,
    PCU_COMMISSIONING_RESULT_CONTRACT,
})

_BLOCK_FIELDS = {
    "identity": (
        "address", "quantity", "raw_words", "outcome",
        "request_started_at", "response_received_at", "latency_ms",
        "request_id", "module_id", "serial_words", "serial_bytes_hex",
        "serial_ascii", "serial_decode_status", "serial_type_note",
    ),
    "state_temperature": (
        "address", "quantity", "raw_words", "outcome",
        "request_started_at", "response_received_at", "latency_ms",
        "request_id", "state_code", "state_label",
        "internal_temperature_c", "radiator1_temperature_c",
    ),
    "electrical": (
        "address", "quantity", "raw_words", "outcome",
        "request_started_at", "response_received_at", "latency_ms",
        "request_id", "hv_voltage_v", "lv_voltage_v",
        "lv_current_a", "lv_power_w",
    ),
}

_RESULT_FIELDS = (
    "contract", "transaction_id", "authorization_id", "offline",
    "live_selector_write_authorized", "started_at", "completed_at",
    "outcome", "ok", "original_selector", "expected_original_selector",
    "target_selector", "population", "capture_mode", "sequential",
    "simultaneous", "raw_evidence_preserved", "restoration_required",
    "restoration_verified", "restoration_unavailable", "interrupted",
    "interrupted_reason", "selector_write_count",
    "selector_write_acknowledged_count", "selector_writes",
    "verification", "modules", "errors", "warnings",
)


class PcuPersistenceError(ValueError):
    """Corrupt, incompatible or identity-mismatched persisted capture."""

    def __init__(self, message: str, *, category: str = "pcu_persistence_error"):
        super().__init__(message)
        self.category = category


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(dict(payload), sort_keys=True, separators=(",", ":"),
                   ensure_ascii=True).encode("utf-8")).hexdigest()


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _parse_timestamp(value: Any, name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PcuPersistenceError(f"{name} must be a timestamp",
                                  category="invalid_evidence")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise PcuPersistenceError(f"{name} is not a valid timestamp",
                                  category="invalid_evidence") from exc
    if parsed.tzinfo is None:
        raise PcuPersistenceError(f"{name} must include a timezone offset",
                                  category="invalid_evidence")
    return parsed.astimezone(timezone.utc)


def _require_bool(value: Any, name: str, expected: bool) -> bool:
    if value is not expected:
        raise PcuPersistenceError(
            f"{name} must be {str(expected).lower()}",
            category="incompatible_evidence")
    return value


def _require_int(value: Any, name: str, *,
                 minimum: int | None = None,
                 maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PcuPersistenceError(f"{name} must be an integer",
                                  category="invalid_evidence")
    if minimum is not None and value < minimum:
        raise PcuPersistenceError(f"{name} must be >= {minimum}",
                                  category="invalid_evidence")
    if maximum is not None and value > maximum:
        raise PcuPersistenceError(f"{name} must be <= {maximum}",
                                  category="invalid_evidence")
    return value


def _require_words(raw: Any, name: str, count: int) -> list[int]:
    if not isinstance(raw, list) or len(raw) != count:
        raise PcuPersistenceError(
            f"{name} requires exactly {count} raw words",
            category="invalid_evidence")
    words: list[int] = []
    for index, word in enumerate(raw):
        if isinstance(word, bool) or not isinstance(word, int) or \
                not 0 <= word <= 0xFFFF:
            raise PcuPersistenceError(
                f"{name} raw word {index} is not a U16 word",
                category="invalid_evidence")
        words.append(word)
    return words


def _validate_timing(block: Mapping[str, Any], name: str) -> tuple[datetime, datetime]:
    request_at = _parse_timestamp(block.get("request_started_at"),
                                  f"{name}.request_started_at")
    response_at = _parse_timestamp(block.get("response_received_at"),
                                   f"{name}.response_received_at")
    if response_at < request_at:
        raise PcuPersistenceError(
            f"{name} response predates request", category="invalid_evidence")
    latency = block.get("latency_ms")
    if latency is not None:
        if isinstance(latency, bool) or not isinstance(latency, (int, float)) or \
                not math.isfinite(float(latency)) or float(latency) < 0:
            raise PcuPersistenceError(
                f"{name}.latency_ms must be non-negative and finite",
                category="invalid_evidence")
    return request_at, response_at


def _validate_block(block: Any, *, kind: str, module_key: int,
                    name: str) -> dict[str, Any]:
    if not isinstance(block, Mapping):
        raise PcuPersistenceError(f"{name} must be an object",
                                  category="invalid_evidence")
    expected_address, expected_count = {
        "identity": (PCU_IDENTITY_ADDRESS, PCU_IDENTITY_COUNT),
        "state_temperature": (PCU_STATE_TEMPERATURE_ADDRESS,
                              PCU_STATE_TEMPERATURE_COUNT),
        "electrical": (PCU_ELECTRICAL_ADDRESS, PCU_ELECTRICAL_COUNT),
    }[kind]
    if block.get("outcome") != "success":
        raise PcuPersistenceError(f"{name} outcome is not success",
                                  category="incompatible_evidence")
    if block.get("address") != expected_address or \
            block.get("quantity") != expected_count:
        raise PcuPersistenceError(
            f"{name} address/quantity does not match the reviewed block",
            category="incompatible_evidence")
    raw = _require_words(block.get("raw_words"), name, expected_count)
    _validate_timing(block, name)
    if kind == "identity":
        decoded = decode_pcu_identity(raw)
        if decoded.get("module_id") != module_key:
            raise PcuPersistenceError(
                f"{name} module_id does not match selector {module_key}",
                category="identity_mismatch")
        implied_key = decoded.get("module_id")
        if block.get("module_id") != implied_key or implied_key != module_key:
            raise PcuPersistenceError(
                f"{name} identity contradicts module selector",
                category="identity_mismatch")
        for field in ("serial_words", "serial_bytes_hex", "serial_ascii",
                      "serial_decode_status", "serial_type_note"):
            if block.get(field) != decoded.get(field):
                raise PcuPersistenceError(
                    f"{name}.{field} does not match raw identity words",
                    category="identity_mismatch")
        serial = block.get("serial_ascii")
        if not isinstance(serial, str) or not serial.strip():
            raise PcuPersistenceError(
                f"{name} has no decodable module serial identity",
                category="identity_mismatch")
    elif kind == "state_temperature":
        decoded = decode_pcu_state_temperature(raw)
        for field, expected in decoded.items():
            if block.get(field) != expected:
                raise PcuPersistenceError(
                    f"{name}.{field} does not match raw measurements",
                    category="invalid_evidence")
    else:
        decoded = decode_pcu_electrical(raw)
        for field, expected in decoded.items():
            if block.get(field) != expected:
                raise PcuPersistenceError(
                    f"{name}.{field} does not match raw measurements",
                    category="invalid_evidence")
    return {field: block.get(field) for field in _BLOCK_FIELDS[kind]}


def _validate_module(key: str, module: Any) -> dict[str, Any]:
    module_key = int(key)
    if not isinstance(module, Mapping):
        raise PcuPersistenceError(f"module {key} must be an object",
                                  category="invalid_evidence")
    if module.get("selector") != module_key or \
            module.get("module_key") != module_key:
        raise PcuPersistenceError(
            f"module {key} selector/module_key mismatch",
            category="identity_mismatch")
    _require_bool(module.get("captured"), f"modules.{key}.captured", True)
    captured_at = _parse_timestamp(module.get("captured_at"),
                                   f"modules.{key}.captured_at")
    capture_order = module.get("capture_order")
    if not isinstance(capture_order, list) or not capture_order or any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in capture_order):
        raise PcuPersistenceError(
            f"modules.{key}.capture_order must be a non-empty integer list",
            category="invalid_evidence")
    identity = _validate_block(
        module.get("identity"), kind="identity", module_key=module_key,
        name=f"modules.{key}.identity")
    state = _validate_block(
        module.get("state_temperature"), kind="state_temperature",
        module_key=module_key, name=f"modules.{key}.state_temperature")
    electrical = _validate_block(
        module.get("electrical"), kind="electrical", module_key=module_key,
        name=f"modules.{key}.electrical")
    identity_req, identity_resp = _validate_timing(
        identity, f"modules.{key}.identity")
    state_req, state_resp = _validate_timing(
        state, f"modules.{key}.state_temperature")
    electrical_req, electrical_resp = _validate_timing(
        electrical, f"modules.{key}.electrical")
    if identity_resp > state_req or state_resp > electrical_req:
        raise PcuPersistenceError(
            f"module {key} block timestamps are not sequential",
            category="invalid_evidence")
    if electrical_resp != captured_at:
        raise PcuPersistenceError(
            f"module {key} captured_at does not match its final capture timestamp",
            category="invalid_evidence")
    return {
        "selector": module_key,
        "module_key": module_key,
        "captured": True,
        "capture_order": list(capture_order),
        "captured_at": module.get("captured_at"),
        "identity": identity,
        "state_temperature": state,
        "electrical": electrical,
    }


def _validate_selector_writes(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    if result.get("selector_write_count") != 2 or \
            result.get("selector_write_acknowledged_count") != 2:
        raise PcuPersistenceError(
            "verified capture requires exactly two acknowledged selector writes",
            category="incompatible_evidence")
    writes = result.get("selector_writes")
    if not isinstance(writes, list) or len(writes) != 2:
        raise PcuPersistenceError(
            "verified capture requires two selector write records",
            category="incompatible_evidence")
    expected = (
        ("select_pcu2", [2]),
        ("restore_original_selector", [1]),
    )
    compact: list[dict[str, Any]] = []
    for index, (entry, (name, words)) in enumerate(zip(writes, expected)):
        if not isinstance(entry, Mapping):
            raise PcuPersistenceError(
                f"selector write {index} must be an object",
                category="invalid_evidence")
        if entry.get("name") != name or entry.get("words") != words or \
                entry.get("address") != PCU_SELECTOR_ADDRESS or \
                entry.get("quantity") != 1 or \
                entry.get("function_code") != 16:
            raise PcuPersistenceError(
                f"selector write {index} is not the exact reviewed {name} write",
                category="incompatible_evidence")
        if entry.get("write_acknowledged") is not True or \
                entry.get("outcome_unknown") is not False or \
                entry.get("error") is not None:
            raise PcuPersistenceError(
                f"selector write {index} was not cleanly acknowledged",
                category="incompatible_evidence")
        _validate_timing(entry, f"selector_writes[{index}]")
        compact.append(json.loads(json.dumps(dict(entry))))
    if _parse_timestamp(compact[0]["response_received_at"],
                        "selector_writes[0].response_received_at") > \
            _parse_timestamp(compact[1]["request_started_at"],
                             "selector_writes[1].request_started_at"):
        raise PcuPersistenceError(
            "selector write timestamps are not sequential",
            category="invalid_evidence")
    return compact


def normalize_verified_pcu_investigation(
        result: Any) -> dict[str, Any]:
    """Validate and return the compact successful verified capture only."""
    if not isinstance(result, Mapping):
        raise PcuPersistenceError("result must be an object",
                                  category="invalid_evidence")
    if result.get("contract") not in VERIFIED_CONTRACTS:
        raise PcuPersistenceError(
            "unsupported PCU investigation contract",
            category="incompatible_contract")
    _require_bool(result.get("ok"), "result.ok", True)
    if result.get("outcome") != "success":
        raise PcuPersistenceError(
            "only outcome=success may be persisted",
            category="incompatible_evidence")
    _require_bool(result.get("restoration_verified"),
                  "result.restoration_verified", True)
    _require_bool(result.get("restoration_required"),
                  "result.restoration_required", False)
    _require_bool(result.get("interrupted"), "result.interrupted", False)
    _require_bool(result.get("sequential"), "result.sequential", True)
    _require_bool(result.get("simultaneous"), "result.simultaneous", False)
    _require_bool(result.get("raw_evidence_preserved"),
                  "result.raw_evidence_preserved", True)
    if result.get("capture_mode") != "sequential_one_shot":
        raise PcuPersistenceError(
            "capture_mode must be sequential_one_shot",
            category="incompatible_evidence")
    if result.get("original_selector") != 1 or \
            result.get("expected_original_selector") != 1 or \
            result.get("target_selector") != 2:
        raise PcuPersistenceError(
            "verified capture must be original selector 1 -> target 2",
            category="incompatible_evidence")
    population = _require_int(result.get("population"), "result.population",
                              minimum=2, maximum=32)
    transaction_id = result.get("transaction_id")
    if not isinstance(transaction_id, str) or not transaction_id.strip():
        raise PcuPersistenceError("transaction_id is required",
                                  category="invalid_evidence")
    authorization_id = result.get("authorization_id")
    if authorization_id is not None and (
            not isinstance(authorization_id, str) or
            not authorization_id.strip()):
        raise PcuPersistenceError("authorization_id is invalid",
                                  category="invalid_evidence")
    started_at = _parse_timestamp(result.get("started_at"),
                                  "result.started_at")
    completed_at = _parse_timestamp(result.get("completed_at"),
                                    "result.completed_at")
    if completed_at < started_at:
        raise PcuPersistenceError("completed_at predates started_at",
                                  category="invalid_evidence")
    errors = result.get("errors")
    if not isinstance(errors, list) or errors:
        raise PcuPersistenceError(
            "verified capture must not contain errors",
            category="incompatible_evidence")
    warnings = result.get("warnings", [])
    if not isinstance(warnings, list):
        raise PcuPersistenceError("warnings must be a list",
                                  category="invalid_evidence")
    verification = result.get("verification")
    if not isinstance(verification, Mapping):
        raise PcuPersistenceError("verification metadata is required",
                                  category="incompatible_evidence")
    for flag in (
            "population_verified", "module_1_identity_captured",
            "target_selector_verified", "target_identity_independent",
            "target_identity_distinct_from_original",
            "target_telemetry_captured", "original_selector_after_restore",
            "original_identity_after_restore_matches"):
        if verification.get(flag) is not True:
            raise PcuPersistenceError(
                f"verification flag {flag} is not true",
                category="incompatible_evidence")
    if verification.get("sequential") is not True or \
            verification.get("simultaneous") is not False:
        raise PcuPersistenceError(
            "verification sequential/simultaneous qualification invalid",
            category="incompatible_evidence")
    modules = result.get("modules")
    if not isinstance(modules, Mapping) or set(modules) != {"1", "2"}:
        raise PcuPersistenceError(
            "verified capture requires exactly modules 1 and 2",
            category="incompatible_evidence")
    module1 = _validate_module("1", modules.get("1"))
    module2 = _validate_module("2", modules.get("2"))
    if module1["identity"]["serial_ascii"] == \
            module2["identity"]["serial_ascii"] or \
            module1["identity"]["raw_words"] == \
            module2["identity"]["raw_words"]:
        raise PcuPersistenceError(
            "module identities are not distinct",
            category="identity_mismatch")
    module1_first = _parse_timestamp(
        module1["identity"]["request_started_at"],
        "modules.1.identity.request_started_at")
    module2_last = _parse_timestamp(
        module2["electrical"]["response_received_at"],
        "modules.2.electrical.response_received_at")
    if module1_first > module2_last:
        raise PcuPersistenceError(
            "module capture timestamps are inverted",
            category="invalid_evidence")
    if max(module1["capture_order"]) >= min(module2["capture_order"]):
        raise PcuPersistenceError(
            "module capture order is not sequential 1 then 2",
            category="invalid_evidence")
    if _parse_timestamp(module1["electrical"]["response_received_at"],
                        "modules.1.electrical.response_received_at") > \
            _parse_timestamp(module2["identity"]["request_started_at"],
                             "modules.2.identity.request_started_at"):
        raise PcuPersistenceError(
            "module 2 identity predates module 1 capture completion",
            category="invalid_evidence")
    selector_writes = _validate_selector_writes(result)
    compact: dict[str, Any] = {
        "contract": result.get("contract"),
        "transaction_id": transaction_id,
        "authorization_id": authorization_id,
        "offline": bool(result.get("offline")),
        "live_selector_write_authorized": bool(
            result.get("live_selector_write_authorized")),
        "started_at": result.get("started_at"),
        "completed_at": result.get("completed_at"),
        "outcome": "success",
        "ok": True,
        "original_selector": 1,
        "expected_original_selector": 1,
        "target_selector": 2,
        "population": population,
        "capture_mode": "sequential_one_shot",
        "sequential": True,
        "simultaneous": False,
        "raw_evidence_preserved": True,
        "restoration_required": False,
        "restoration_verified": True,
        "restoration_unavailable": bool(result.get("restoration_unavailable")),
        "interrupted": False,
        "interrupted_reason": result.get("interrupted_reason"),
        "selector_write_count": 2,
        "selector_write_acknowledged_count": 2,
        "selector_writes": selector_writes,
        "verification": json.loads(json.dumps(dict(verification))),
        "modules": {"1": module1, "2": module2},
        "errors": [],
        "warnings": json.loads(json.dumps(warnings)),
    }
    if "request_status" in result:
        compact["request_status"] = result.get("request_status")
    # Ensure only the compact result fields are kept.
    unknown = sorted(set(compact) - set(_RESULT_FIELDS) - {"request_status"})
    if unknown:
        raise PcuPersistenceError(
            "unsupported compact result field(s): " + ", ".join(unknown),
            category="incompatible_evidence")
    return compact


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


class PcuLastVerifiedStore:
    """Atomic owner-only store for one compact verified PCU capture."""

    def __init__(self, path: str | Path, *, device_id: str,
                 gateway_channel: str, slave_id: int,
                 firmware: str | None = None,
                 protocol_version: str | None = None,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self.device_id = str(device_id)
        self.gateway_channel = str(gateway_channel)
        self.slave_id = int(slave_id)
        self.firmware = firmware
        self.protocol_version = protocol_version
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._write_count = 0

    @property
    def write_count(self) -> int:
        with self._lock:
            return self._write_count

    def _device_identity(self) -> dict[str, Any]:
        identity: dict[str, Any] = {
            "device_id": self.device_id,
            "gateway_channel": self.gateway_channel,
            "slave_id": self.slave_id,
        }
        if self.firmware:
            identity["firmware"] = self.firmware
        if self.protocol_version:
            identity["protocol_version"] = self.protocol_version
        return identity

    def save_result(self, result: Mapping[str, Any]) -> dict[str, Any]:
        compact = normalize_verified_pcu_investigation(result)
        payload: dict[str, Any] = {
            "schema": PCU_LAST_VERIFIED_SCHEMA,
            "device_id": self.device_id,
            "device_identity": self._device_identity(),
            "persisted_at": _utc_iso(self._wall_clock()),
            "result": compact,
        }
        payload["result_sha256"] = _canonical_digest(compact)
        payload["record_sha256"] = _canonical_digest(payload)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            encoded = (json.dumps(payload, sort_keys=True, indent=2,
                                  ensure_ascii=True) + "\n").encode("utf-8")
            if len(encoded) > PCU_LAST_VERIFIED_MAX_BYTES:
                raise PcuPersistenceError(
                    "compact PCU capture exceeds bounded file size",
                    category="incompatible_evidence")
            temp = self.path.with_name(
                f".{self.path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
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
            os.replace(temp, self.path)
            _fsync_directory(self.path.parent)
            self._write_count += 1
        return compact

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.exists() and not self.path.is_symlink():
                return None
            try:
                info = self.path.lstat()
            except OSError as exc:
                raise PcuPersistenceError(
                    f"cannot stat persisted PCU capture: {exc}",
                    category="corrupt_file") from exc
            if not stat.S_ISREG(info.st_mode):
                raise PcuPersistenceError(
                    "persisted PCU capture must be a regular file",
                    category="corrupt_file")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise PcuPersistenceError(
                    "persisted PCU capture must be owner-only (0600)",
                    category="permissions")
            if info.st_size > PCU_LAST_VERIFIED_MAX_BYTES:
                raise PcuPersistenceError(
                    "persisted PCU capture exceeds bounded size",
                    category="corrupt_file")
            try:
                raw = self.path.read_text(encoding="utf-8")
                data = json.loads(raw)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise PcuPersistenceError(
                    f"persisted PCU capture is unreadable or corrupt: {exc}",
                    category="corrupt_file") from exc
            if not isinstance(data, dict) or \
                    data.get("schema") != PCU_LAST_VERIFIED_SCHEMA:
                raise PcuPersistenceError(
                    "persisted PCU capture schema is incompatible",
                    category="incompatible_schema")
            digest = data.get("record_sha256")
            unsigned = {key: value for key, value in data.items()
                        if key != "record_sha256"}
            if not isinstance(digest, str) or \
                    digest != _canonical_digest(unsigned):
                raise PcuPersistenceError(
                    "persisted PCU capture record checksum failed",
                    category="integrity_mismatch")
            if data.get("device_id") != self.device_id:
                raise PcuPersistenceError(
                    "persisted PCU capture device_id does not match this acquisition",
                    category="identity_mismatch")
            identity = data.get("device_identity")
            if not isinstance(identity, Mapping) or \
                    identity.get("device_id") != self.device_id or \
                    identity.get("gateway_channel") != self.gateway_channel or \
                    identity.get("slave_id") != self.slave_id:
                raise PcuPersistenceError(
                    "persisted PCU capture device identity does not match configuration",
                    category="identity_mismatch")
            if self.firmware is not None and \
                    identity.get("firmware") not in (None, self.firmware):
                raise PcuPersistenceError(
                    "persisted PCU capture firmware identity mismatch",
                    category="identity_mismatch")
            if self.protocol_version is not None and \
                    identity.get("protocol_version") not in (
                        None, self.protocol_version):
                raise PcuPersistenceError(
                    "persisted PCU capture protocol identity mismatch",
                    category="identity_mismatch")
            result = data.get("result")
            result_digest = data.get("result_sha256")
            if not isinstance(result, Mapping) or \
                    not isinstance(result_digest, str) or \
                    result_digest != _canonical_digest(result):
                raise PcuPersistenceError(
                    "persisted PCU capture result checksum failed",
                    category="integrity_mismatch")
            normalized = normalize_verified_pcu_investigation(result)
            if normalized != dict(result):
                raise PcuPersistenceError(
                    "persisted PCU capture contains non-canonical or extra fields",
                    category="incompatible_schema")
            return normalized


def _optional_latency(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or \
            not math.isfinite(float(value)) or float(value) < 0:
        raise PcuPersistenceError(
            f"{name} must be non-negative and finite",
            category="invalid_evidence")
    return round(float(value), 3)


def build_pcu_selected_identity_result(
        *,
        selector_before_raw: Any, selector_after_raw: Any,
        selector_before_request_started_at: Any,
        selector_before_response_received_at: Any,
        selector_after_request_started_at: Any,
        selector_after_response_received_at: Any,
        population_raw_words: Any,
        population_request_started_at: Any,
        population_response_received_at: Any,
        identity_raw_words: Any,
        identity_request_started_at: Any,
        identity_response_received_at: Any,
        population_latency_ms: Any = None,
        identity_latency_ms: Any = None,
        gateway_session_id: Any = None,
        sequence: Any = None,
        verified_at: Any = None) -> dict[str, Any]:
    """Build canonical read-only selected-module identity evidence."""
    decoded = decode_pcu_identity(list(identity_raw_words or []))
    result = {
        "contract": PCU_SELECTED_IDENTITY_CONTRACT,
        "outcome": "success",
        "ok": True,
        "verified": True,
        "read_only": True,
        "no_selector_write": True,
        "selector_bracketed": True,
        "population_verified": True,
        "serial_identity_verified": True,
        "verified_at": verified_at,
        "selector": (selector_before_raw[0]
                     if isinstance(selector_before_raw, (list, tuple))
                     and len(selector_before_raw) == 1 else None),
        "selector_before_raw": selector_before_raw,
        "selector_after_raw": selector_after_raw,
        "selector_before_request_started_at":
            selector_before_request_started_at,
        "selector_before_response_received_at":
            selector_before_response_received_at,
        "selector_after_request_started_at":
            selector_after_request_started_at,
        "selector_after_response_received_at":
            selector_after_response_received_at,
        "population": (population_raw_words[0]
                       if isinstance(population_raw_words, (list, tuple))
                       and len(population_raw_words) == 1 else None),
        "population_address": PCU_POPULATION_ADDRESS,
        "population_quantity": PCU_POPULATION_COUNT,
        "population_raw_words": population_raw_words,
        "population_request_started_at": population_request_started_at,
        "population_response_received_at": population_response_received_at,
        "population_latency_ms": population_latency_ms,
        "module_id": decoded.get("module_id"),
        "identity_address": PCU_IDENTITY_ADDRESS,
        "identity_quantity": PCU_IDENTITY_COUNT,
        "identity_raw_words": identity_raw_words,
        "identity_request_started_at": identity_request_started_at,
        "identity_response_received_at": identity_response_received_at,
        "identity_latency_ms": identity_latency_ms,
        "serial_words": decoded.get("serial_words"),
        "serial_bytes_hex": decoded.get("serial_bytes_hex"),
        "serial_ascii": decoded.get("serial_ascii"),
        "serial_decode_status": decoded.get("serial_decode_status"),
        "serial_type_note": decoded.get("serial_type_note"),
        "gateway_session_id": gateway_session_id,
        "sequence": sequence,
    }
    return normalize_pcu_selected_identity_result(result)


def normalize_pcu_selected_identity_result(result: Any) -> dict[str, Any]:
    """Validate one read-only selected-module identity verification record."""
    if not isinstance(result, Mapping):
        raise PcuPersistenceError(
            "selected PCU identity result must be an object",
            category="invalid_evidence")
    if result.get("contract") != PCU_SELECTED_IDENTITY_CONTRACT or \
            result.get("outcome") != "success":
        raise PcuPersistenceError(
            "selected PCU identity contract/outcome is invalid",
            category="incompatible_contract")
    for flag in ("ok", "verified", "read_only", "no_selector_write",
                 "selector_bracketed", "population_verified",
                 "serial_identity_verified"):
        _require_bool(result.get(flag), f"result.{flag}", True)
    selector_before = _require_words(
        result.get("selector_before_raw"), "selector_before_raw", 1)
    selector_after = _require_words(
        result.get("selector_after_raw"), "selector_after_raw", 1)
    selector = _require_int(result.get("selector"), "selector",
                            minimum=1, maximum=32)
    if selector_before != [selector] or selector_after != [selector]:
        raise PcuPersistenceError(
            "selected PCU selector bracket does not match selector",
            category="identity_mismatch")
    population_words = _require_words(
        result.get("population_raw_words"), "population_raw_words", 1)
    population = _require_int(result.get("population"), "population",
                              minimum=1, maximum=32)
    if population_words != [population] or population < selector:
        raise PcuPersistenceError(
            "selected PCU population is invalid for selector",
            category="invalid_evidence")
    if result.get("population_address") != PCU_POPULATION_ADDRESS or \
            result.get("population_quantity") != PCU_POPULATION_COUNT:
        raise PcuPersistenceError(
            "selected PCU population address/quantity mismatch",
            category="incompatible_evidence")
    identity_words = _require_words(
        result.get("identity_raw_words"), "identity_raw_words",
        PCU_IDENTITY_COUNT)
    decoded = decode_pcu_identity(identity_words)
    module_id = _require_int(result.get("module_id"), "module_id",
                             minimum=1, maximum=32)
    if module_id != selector or decoded.get("module_id") != module_id:
        raise PcuPersistenceError(
            "selected PCU identity module_id does not match selector",
            category="identity_mismatch")
    if result.get("identity_address") != PCU_IDENTITY_ADDRESS or \
            result.get("identity_quantity") != PCU_IDENTITY_COUNT:
        raise PcuPersistenceError(
            "selected PCU identity address/quantity mismatch",
            category="incompatible_evidence")
    serial = decoded.get("serial_ascii")
    if not isinstance(serial, str) or not serial.strip():
        raise PcuPersistenceError(
            "selected PCU identity serial is missing or non-printable",
            category="identity_mismatch")
    for key in ("serial_words", "serial_bytes_hex", "serial_ascii",
                "serial_decode_status", "serial_type_note"):
        if result.get(key) != decoded.get(key):
            raise PcuPersistenceError(
                f"selected PCU identity {key} contradicts raw words",
                category="identity_mismatch")

    before_req = _parse_timestamp(
        result.get("selector_before_request_started_at"),
        "selector_before_request_started_at")
    before_resp = _parse_timestamp(
        result.get("selector_before_response_received_at"),
        "selector_before_response_received_at")
    pop_req = _parse_timestamp(
        result.get("population_request_started_at"),
        "population_request_started_at")
    pop_resp = _parse_timestamp(
        result.get("population_response_received_at"),
        "population_response_received_at")
    identity_req = _parse_timestamp(
        result.get("identity_request_started_at"),
        "identity_request_started_at")
    identity_resp = _parse_timestamp(
        result.get("identity_response_received_at"),
        "identity_response_received_at")
    after_req = _parse_timestamp(
        result.get("selector_after_request_started_at"),
        "selector_after_request_started_at")
    after_resp = _parse_timestamp(
        result.get("selector_after_response_received_at"),
        "selector_after_response_received_at")
    verified_at = _parse_timestamp(result.get("verified_at"),
                                   "verified_at")
    if not (before_req <= before_resp <= pop_req <= pop_resp <=
            identity_req <= identity_resp <= after_req <= after_resp <=
            verified_at):
        raise PcuPersistenceError(
            "selected PCU identity timestamps are not monotonic/sequential",
            category="invalid_evidence")
    population_latency = _optional_latency(
        result.get("population_latency_ms"), "population_latency_ms")
    identity_latency = _optional_latency(
        result.get("identity_latency_ms"), "identity_latency_ms")
    session = result.get("gateway_session_id")
    if session is not None and (not isinstance(session, str) or
                                not session.strip()):
        raise PcuPersistenceError(
            "gateway_session_id must be a non-empty string or null",
            category="invalid_evidence")
    sequence = result.get("sequence")
    if sequence is not None:
        _require_int(sequence, "sequence", minimum=0)
    canonical = {
        "contract": PCU_SELECTED_IDENTITY_CONTRACT,
        "outcome": "success",
        "ok": True,
        "verified": True,
        "read_only": True,
        "no_selector_write": True,
        "selector_bracketed": True,
        "population_verified": True,
        "serial_identity_verified": True,
        "verified_at": result.get("verified_at"),
        "selector": selector,
        "selector_before_raw": selector_before,
        "selector_after_raw": selector_after,
        "selector_before_request_started_at":
            result.get("selector_before_request_started_at"),
        "selector_before_response_received_at":
            result.get("selector_before_response_received_at"),
        "selector_after_request_started_at":
            result.get("selector_after_request_started_at"),
        "selector_after_response_received_at":
            result.get("selector_after_response_received_at"),
        "population": population,
        "population_address": PCU_POPULATION_ADDRESS,
        "population_quantity": PCU_POPULATION_COUNT,
        "population_raw_words": population_words,
        "population_request_started_at":
            result.get("population_request_started_at"),
        "population_response_received_at":
            result.get("population_response_received_at"),
        "population_latency_ms": population_latency,
        "module_id": module_id,
        "identity_address": PCU_IDENTITY_ADDRESS,
        "identity_quantity": PCU_IDENTITY_COUNT,
        "identity_raw_words": identity_words,
        "identity_request_started_at":
            result.get("identity_request_started_at"),
        "identity_response_received_at":
            result.get("identity_response_received_at"),
        "identity_latency_ms": identity_latency,
        "serial_words": decoded.get("serial_words"),
        "serial_bytes_hex": decoded.get("serial_bytes_hex"),
        "serial_ascii": serial,
        "serial_decode_status": decoded.get("serial_decode_status"),
        "serial_type_note": decoded.get("serial_type_note"),
        "gateway_session_id": session,
        "sequence": sequence,
    }
    return canonical


class PcuSelectedIdentityStore:
    """Atomic owner-only store for the latest read-only selected PCU identity."""

    def __init__(self, path: str | Path, *, device_id: str,
                 gateway_channel: str, slave_id: int,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self.device_id = str(device_id)
        self.gateway_channel = str(gateway_channel)
        self.slave_id = int(slave_id)
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._write_count = 0

    @property
    def write_count(self) -> int:
        with self._lock:
            return self._write_count

    def _device_identity(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "gateway_channel": self.gateway_channel,
            "slave_id": self.slave_id,
        }

    def save_result(self, result: Mapping[str, Any]) -> dict[str, Any]:
        compact = normalize_pcu_selected_identity_result(result)
        payload: dict[str, Any] = {
            "schema": PCU_SELECTED_IDENTITY_SCHEMA,
            "device_id": self.device_id,
            "device_identity": self._device_identity(),
            "persisted_at": _utc_iso(self._wall_clock()),
            "result": compact,
        }
        payload["result_sha256"] = _canonical_digest(compact)
        payload["record_sha256"] = _canonical_digest(payload)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            encoded = (json.dumps(payload, sort_keys=True, indent=2,
                                  ensure_ascii=True) + "\n").encode("utf-8")
            if len(encoded) > PCU_SELECTED_IDENTITY_MAX_BYTES:
                raise PcuPersistenceError(
                    "selected PCU identity exceeds bounded file size",
                    category="incompatible_evidence")
            temp = self.path.with_name(
                f".{self.path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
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
            os.replace(temp, self.path)
            _fsync_directory(self.path.parent)
            self._write_count += 1
        return compact

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.exists() and not self.path.is_symlink():
                return None
            try:
                info = self.path.lstat()
            except OSError as exc:
                raise PcuPersistenceError(
                    f"cannot stat selected PCU identity: {exc}",
                    category="corrupt_file") from exc
            if not stat.S_ISREG(info.st_mode):
                raise PcuPersistenceError(
                    "selected PCU identity must be a regular file",
                    category="corrupt_file")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise PcuPersistenceError(
                    "selected PCU identity must be owner-only (0600)",
                    category="permissions")
            if info.st_size > PCU_SELECTED_IDENTITY_MAX_BYTES:
                raise PcuPersistenceError(
                    "selected PCU identity exceeds bounded size",
                    category="corrupt_file")
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise PcuPersistenceError(
                    f"selected PCU identity is unreadable or corrupt: {exc}",
                    category="corrupt_file") from exc
            if not isinstance(data, dict) or \
                    data.get("schema") != PCU_SELECTED_IDENTITY_SCHEMA:
                raise PcuPersistenceError(
                    "selected PCU identity schema is incompatible",
                    category="incompatible_schema")
            digest = data.get("record_sha256")
            unsigned = {key: value for key, value in data.items()
                        if key != "record_sha256"}
            if not isinstance(digest, str) or \
                    digest != _canonical_digest(unsigned):
                raise PcuPersistenceError(
                    "selected PCU identity record checksum failed",
                    category="integrity_mismatch")
            if data.get("device_id") != self.device_id:
                raise PcuPersistenceError(
                    "selected PCU identity device_id does not match",
                    category="identity_mismatch")
            identity = data.get("device_identity")
            if not isinstance(identity, Mapping) or \
                    identity.get("device_id") != self.device_id or \
                    identity.get("gateway_channel") != self.gateway_channel or \
                    identity.get("slave_id") != self.slave_id:
                raise PcuPersistenceError(
                    "selected PCU identity device identity does not match",
                    category="identity_mismatch")
            result = data.get("result")
            result_digest = data.get("result_sha256")
            if not isinstance(result, Mapping) or \
                    not isinstance(result_digest, str) or \
                    result_digest != _canonical_digest(result):
                raise PcuPersistenceError(
                    "selected PCU identity result checksum failed",
                    category="integrity_mismatch")
            normalized = normalize_pcu_selected_identity_result(result)
            if normalized != dict(result):
                raise PcuPersistenceError(
                    "selected PCU identity contains non-canonical or extra fields",
                    category="incompatible_schema")
            return normalized


_DUAL_BLOCK_SPECS = {
    "identity": (
        PCU_IDENTITY_ADDRESS, PCU_IDENTITY_COUNT, decode_pcu_identity,
    ),
    "state_temperature": (
        PCU_STATE_TEMPERATURE_ADDRESS, PCU_STATE_TEMPERATURE_COUNT,
        decode_pcu_state_temperature,
    ),
    "electrical": (
        PCU_ELECTRICAL_ADDRESS, PCU_ELECTRICAL_COUNT, decode_pcu_electrical,
    ),
}


def _normalize_dual_block(block: Any, kind: str,
                          module_key: int) -> tuple[dict[str, Any], datetime, datetime]:
    if not isinstance(block, Mapping):
        raise PcuPersistenceError(
            f"automatic module {module_key} {kind} block must be an object",
            category="invalid_evidence")
    if block.get("outcome") != "success":
        raise PcuPersistenceError(
            f"automatic module {module_key} {kind} outcome is not success",
            category="incompatible_evidence")
    address, count, decode = _DUAL_BLOCK_SPECS[kind]
    raw = _require_words(block.get("raw_words"),
                         f"module{module_key}.{kind}", count)
    req_at, resp_at = _validate_timing(block, f"module{module_key}.{kind}")
    decoded = decode(raw)
    if kind == "identity":
        if decoded.get("module_id") != module_key:
            raise PcuPersistenceError(
                f"automatic module {module_key} identity contradicts selector",
                category="identity_mismatch")
        serial = decoded.get("serial_ascii")
        if not isinstance(serial, str) or not serial.strip():
            raise PcuPersistenceError(
                f"automatic module {module_key} has no decodable serial identity",
                category="identity_mismatch")
    canonical: dict[str, Any] = {
        "address": address,
        "quantity": count,
        "raw_words": raw,
        "outcome": "success",
        "request_started_at": block.get("request_started_at"),
        "response_received_at": block.get("response_received_at"),
        "latency_ms": block.get("latency_ms"),
    }
    if block.get("request_id") is not None:
        canonical["request_id"] = str(block.get("request_id"))
    canonical.update(decoded)
    return canonical, req_at, resp_at


def _validate_dual_write(payload: Any, expected_value: int,
                         name: str) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise PcuPersistenceError(
            f"{name} write record is missing", category="invalid_evidence")
    if payload.get("success") is not True or \
            payload.get("write_acknowledged") is not True or \
            payload.get("outcome_unknown") is not False or \
            payload.get("serial_write_attempted") is not True or \
            payload.get("readback_match") is not True or \
            payload.get("readback_raw_words") != [expected_value] or \
            payload.get("error") is not None:
        raise PcuPersistenceError(
            f"{name} write was not acknowledged with verified readback",
            category="incompatible_evidence")
    if payload.get("outcome") not in (
            "write_acknowledged", "write_acknowledged_readback_verified"):
        raise PcuPersistenceError(
            f"{name} write outcome is not acknowledged",
            category="incompatible_evidence")
    req_at, resp_at = _validate_timing(payload, f"{name}.write")
    if resp_at < req_at:
        raise PcuPersistenceError(
            f"{name} write response predates request", category="invalid_evidence")
    return {
        "success": True,
        "outcome": payload.get("outcome"),
        "write_acknowledged": True,
        "outcome_unknown": False,
        "serial_write_attempted": True,
        "readback_raw_words": [expected_value],
        "readback_match": True,
        "error": None,
        "error_category": payload.get("error_category"),
        "request_started_at": payload.get("request_started_at"),
        "response_received_at": payload.get("response_received_at"),
        "latency_ms": payload.get("latency_ms"),
    }


def normalize_verified_pcu_dual_capture(capture: Any) -> dict[str, Any]:
    """Validate the compact last automatic identity- and restoration-verified
    PCU 2 capture. Only raw-validated measurements are accepted."""
    if not isinstance(capture, Mapping):
        raise PcuPersistenceError("automatic PCU capture must be an object",
                                  category="invalid_evidence")
    if capture.get("module") != 2 or capture.get("selector") != 2:
        raise PcuPersistenceError(
            "automatic PCU capture must be module/selector 2",
            category="identity_mismatch")
    transaction_id = capture.get("transaction_id")
    if not isinstance(transaction_id, str) or not transaction_id.strip():
        raise PcuPersistenceError("automatic PCU transaction_id is required",
                                  category="invalid_evidence")
    captured_at = _parse_timestamp(capture.get("captured_at"),
                                   "capture.captured_at")
    identity, identity_req, identity_resp = _normalize_dual_block(
        capture.get("identity"), "identity", 2)
    state, state_req, state_resp = _normalize_dual_block(
        capture.get("state_temperature"), "state_temperature", 2)
    electrical, electrical_req, electrical_resp = _normalize_dual_block(
        capture.get("electrical"), "electrical", 2)
    if identity_resp > state_req or state_resp > electrical_req:
        raise PcuPersistenceError(
            "automatic module 2 block timestamps are not sequential",
            category="invalid_evidence")
    if electrical_resp != captured_at:
        raise PcuPersistenceError(
            "automatic PCU captured_at does not match electrical response timestamp",
            category="invalid_evidence")
    restoration = capture.get("restoration")
    if not isinstance(restoration, Mapping):
        raise PcuPersistenceError("automatic PCU restoration evidence is required",
                                  category="incompatible_evidence")
    journal = restoration.get("journal")
    if not isinstance(journal, Mapping):
        raise PcuPersistenceError("automatic PCU restoration journal is required",
                                  category="incompatible_evidence")
    if journal.get("status") != "completed" or \
            journal.get("transaction_id") != transaction_id:
        raise PcuPersistenceError(
            "automatic PCU restoration journal is not completed for this transaction",
            category="incompatible_evidence")
    _require_bool(journal.get("restoration_required"),
                  "restoration.journal.restoration_required", False)
    _require_bool(journal.get("restoration_verified"),
                  "restoration.journal.restoration_verified", True)
    if journal.get("original_selector") != 1 or \
            journal.get("target_selector") != 2:
        raise PcuPersistenceError(
            "automatic PCU restoration must be original selector 1 -> target 2",
            category="incompatible_evidence")
    attempts = _require_int(journal.get("restore_attempts"),
                            "restoration.journal.restore_attempts",
                            minimum=1, maximum=1)
    completed_at = _parse_timestamp(journal.get("completed_at"),
                                    "restoration.journal.completed_at")
    if completed_at < electrical_resp:
        raise PcuPersistenceError(
            "restoration completed before PCU 2 capture response",
            category="invalid_evidence")
    original_raw = _require_words(
        journal.get("original_pcu1_identity_raw_words"),
        "restoration.journal.original_pcu1_identity_raw_words",
        PCU_IDENTITY_COUNT)
    original_identity = decode_pcu_identity(original_raw)
    if original_identity.get("module_id") != 1 or \
            not original_identity.get("serial_ascii"):
        raise PcuPersistenceError(
            "original PCU 1 identity is invalid",
            category="identity_mismatch")
    selector_after_restore = _require_words(
        restoration.get("selector_after_restore_raw_words"),
        "restoration.selector_after_restore_raw_words", 1)
    if selector_after_restore != [1]:
        raise PcuPersistenceError(
            "restoration selector after restore is not [1]",
            category="incompatible_evidence")
    if restoration.get("selector_after_select_raw_words") not in (None, [2]):
        raise PcuPersistenceError(
            "target selector after select is not [2]",
            category="incompatible_evidence")
    if restoration.get("selector_before_restore_raw_words") not in (None, [2]):
        raise PcuPersistenceError(
            "selector before restore is not [2]",
            category="incompatible_evidence")
    identity_after_raw = _require_words(
        restoration.get("identity_after_restore_raw_words"),
        "restoration.identity_after_restore_raw_words", PCU_IDENTITY_COUNT)
    identity_after = decode_pcu_identity(identity_after_raw)
    if identity_after.get("module_id") != 1 or \
            identity_after_raw[1:] != original_raw[1:]:
        raise PcuPersistenceError(
            "PCU 1 identity after restore does not match original",
            category="identity_mismatch")
    select_write = _validate_dual_write(
        restoration.get("select_write"), 2, "select_pcu2")
    restore_write = _validate_dual_write(
        restoration.get("restore_write"), 1, "restore_pcu1")
    if _parse_timestamp(select_write["response_received_at"],
                        "select_pcu2.write.response_received_at") > \
            _parse_timestamp(restore_write["request_started_at"],
                             "restore_pcu1.write.request_started_at"):
        raise PcuPersistenceError(
            "selector write timestamps are not sequential",
            category="invalid_evidence")
    if _parse_timestamp(restore_write["response_received_at"],
                        "restore_pcu1.write.response_received_at") > completed_at:
        raise PcuPersistenceError(
            "restoration completion predates restore write",
            category="invalid_evidence")
    capture_order = capture.get("capture_order", [1, 2, 3])
    if not isinstance(capture_order, list) or not capture_order or any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in capture_order):
        raise PcuPersistenceError(
            "automatic PCU capture_order must be a non-empty integer list",
            category="invalid_evidence")
    return {
        "module": 2,
        "selector": 2,
        "transaction_id": transaction_id,
        "capture_order": list(capture_order),
        "captured_at": electrical["response_received_at"],
        "identity": identity,
        "state_temperature": state,
        "electrical": electrical,
        "calculated_lv_vi_w": round(
            float(electrical["lv_voltage_v"]) *
            float(electrical["lv_current_a"]), 4),
        "restoration": {
            "journal": {
                "status": "completed",
                "transaction_id": transaction_id,
                "restoration_required": False,
                "restoration_verified": True,
                "original_selector": 1,
                "target_selector": 2,
                "original_pcu1_identity_raw_words": original_raw,
                "restore_attempts": attempts,
                "completed_at": journal.get("completed_at"),
            },
            "selector_after_select_raw_words": [2] if restoration.get(
                "selector_after_select_raw_words") == [2] else None,
            "selector_before_restore_raw_words": [2] if restoration.get(
                "selector_before_restore_raw_words") == [2] else None,
            "selector_after_restore_raw_words": [1],
            "identity_after_restore_raw_words": identity_after_raw,
            "select_write": select_write,
            "restore_write": restore_write,
            "restoration_verified": True,
            "restoration_required": False,
        },
    }


class PcuDualLastVerifiedStore:
    """Atomic owner-only store for the latest verified automatic PCU 2 capture."""

    def __init__(self, path: str | Path, *, device_id: str,
                 gateway_channel: str, slave_id: int,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self.device_id = str(device_id)
        self.gateway_channel = str(gateway_channel)
        self.slave_id = int(slave_id)
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._write_count = 0

    @property
    def write_count(self) -> int:
        with self._lock:
            return self._write_count

    def _device_identity(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "gateway_channel": self.gateway_channel,
            "slave_id": self.slave_id,
        }

    def save_capture(self, capture: Mapping[str, Any]) -> dict[str, Any]:
        compact = normalize_verified_pcu_dual_capture(capture)
        payload: dict[str, Any] = {
            "schema": PCU_DUAL_LAST_VERIFIED_SCHEMA,
            "device_id": self.device_id,
            "device_identity": self._device_identity(),
            "persisted_at": _utc_iso(self._wall_clock()),
            "capture": compact,
        }
        payload["capture_sha256"] = _canonical_digest(compact)
        payload["record_sha256"] = _canonical_digest(payload)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            encoded = (json.dumps(payload, sort_keys=True, indent=2,
                                  ensure_ascii=True) + "\n").encode("utf-8")
            if len(encoded) > PCU_DUAL_LAST_VERIFIED_MAX_BYTES:
                raise PcuPersistenceError(
                    "automatic PCU capture exceeds bounded file size",
                    category="incompatible_evidence")
            temp = self.path.with_name(
                f".{self.path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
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
            os.replace(temp, self.path)
            _fsync_directory(self.path.parent)
            self._write_count += 1
        return compact

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.exists() and not self.path.is_symlink():
                return None
            try:
                info = self.path.lstat()
            except OSError as exc:
                raise PcuPersistenceError(
                    f"cannot stat automatic PCU capture: {exc}",
                    category="corrupt_file") from exc
            if not stat.S_ISREG(info.st_mode):
                raise PcuPersistenceError(
                    "automatic PCU capture must be a regular file",
                    category="corrupt_file")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise PcuPersistenceError(
                    "automatic PCU capture must be owner-only (0600)",
                    category="permissions")
            if info.st_size > PCU_DUAL_LAST_VERIFIED_MAX_BYTES:
                raise PcuPersistenceError(
                    "automatic PCU capture exceeds bounded size",
                    category="corrupt_file")
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise PcuPersistenceError(
                    f"automatic PCU capture unreadable or corrupt: {exc}",
                    category="corrupt_file") from exc
            if not isinstance(data, dict) or \
                    data.get("schema") != PCU_DUAL_LAST_VERIFIED_SCHEMA:
                raise PcuPersistenceError(
                    "automatic PCU capture schema is incompatible",
                    category="incompatible_schema")
            digest = data.get("record_sha256")
            unsigned = {key: value for key, value in data.items()
                        if key != "record_sha256"}
            if not isinstance(digest, str) or \
                    digest != _canonical_digest(unsigned):
                raise PcuPersistenceError(
                    "automatic PCU capture checksum failed",
                    category="integrity_mismatch")
            if data.get("device_id") != self.device_id or \
                    data.get("device_identity") != self._device_identity():
                raise PcuPersistenceError(
                    "automatic PCU capture device identity mismatch",
                    category="identity_mismatch")
            capture = data.get("capture")
            capture_digest = data.get("capture_sha256")
            if not isinstance(capture, Mapping) or \
                    not isinstance(capture_digest, str) or \
                    capture_digest != _canonical_digest(capture):
                raise PcuPersistenceError(
                    "automatic PCU capture payload checksum failed",
                    category="integrity_mismatch")
            normalized = normalize_verified_pcu_dual_capture(capture)
            if normalized != dict(capture):
                raise PcuPersistenceError(
                    "automatic PCU capture contains non-canonical or extra fields",
                    category="incompatible_schema")
            return normalized
from ..private_fs import write_all
