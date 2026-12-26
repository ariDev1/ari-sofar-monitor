"""Offline one-shot PCU population/identity/telemetry investigation transaction.

This module prepares the bounded selector-switch investigation without enabling
any live selector write.  It is intentionally transport-agnostic and refuses to
run unless explicitly constructed in offline mode; the production acquisition
transport remains FC03-only and no API endpoint, gateway command rule or live
write credential is added here.

The transaction is a state machine:

* capture the original selector and require it to be PCU 1;
* read the aggregate online PCU population (0x6004/1) and require >= 2;
* capture PCU 1 identity (0x6010/11), state/temperatures (0x6020/3) and
  electrical data (0x602C/4);
* issue at most one FC16 selector write to PCU 2 (0x6044/1 = [2]);
* verify selector readback and an independently returned identity, then
  capture PCU 2 state/temperatures and electrical data;
* issue at most one restoration FC16 write to the original selector and verify
  selector readback plus original module identity.

Every read/write request, raw word, error and timestamp is retained.  No
operation is automatically retried.  Stale responses, identity mismatches,
interrupted transactions and restoration failures transition explicitly into a
restore-once verification path.
"""
from __future__ import annotations

from datetime import datetime, timezone
import time
import uuid
from typing import Any, Callable, Mapping

from ..measurements import BlockResult

PCU_INVESTIGATION_CONTRACT = "ari_sofar_pcu_investigation_v1"

PCU_POPULATION_ADDRESS = 0x6004
PCU_POPULATION_COUNT = 1
PCU_IDENTITY_ADDRESS = 0x6010
PCU_IDENTITY_COUNT = 11
PCU_STATE_TEMPERATURE_ADDRESS = 0x6020
PCU_STATE_TEMPERATURE_COUNT = 3
PCU_ELECTRICAL_ADDRESS = 0x602C
PCU_ELECTRICAL_COUNT = 4
PCU_SELECTOR_ADDRESS = 0x6044
PCU_SELECTOR_COUNT = 1
PCU_SELECTOR_FUNCTION_CODE = 16

PCU_STATE_LABELS = {
    0: "Update", 1: "Check", 2: "Normal", 3: "Active",
    4: "Fault", 5: "Permanent fault",
}

PRE_TRANSMISSION_WRITE_CATEGORIES = frozenset({
    "invalid_request", "configuration_error", "register_not_allowed",
    "function_not_allowed", "value_not_allowed", "slave_not_allowed",
    "channel_not_allowed", "device_not_allowed", "firmware_not_allowed",
    "protocol_not_allowed", "gateway_unavailable", "gateway_busy",
    "ownership_paused", "command_ownership_invalid", "authentication_error",
    "forbidden_client", "rate_limited", "not_configured",
    "command_not_configured", "write_not_authorized",
})


class PcuInvestigationError(RuntimeError):
    """Invalid offline transaction request or unsupported live use."""


class PcuInvestigationInterrupted(Exception):
    """Controlled synthetic interruption used by offline fault-injection."""


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return _utc(value).isoformat() if value is not None else None


def _parse_ts(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return _utc(value)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return _utc(parsed)


def _i16(word: int) -> int:
    word = int(word) & 0xFFFF
    return word - 0x10000 if word >= 0x8000 else word


def decode_pcu_identity(raw: list[int]) -> dict[str, Any]:
    words = [int(word) & 0xFFFF for word in raw]
    module_id = words[0] if words else None
    serial_words = words[1:11] if len(words) >= 11 else words[1:]
    data = bytearray()
    for word in serial_words:
        data.append((word >> 8) & 0xFF)
        data.append(word & 0xFF)
    trimmed = bytes(data).rstrip(b"\x00")
    serial_ascii = None
    if trimmed and all(0x20 <= byte < 0x7F for byte in trimmed):
        serial_ascii = trimmed.decode("ascii")
    return {
        "module_id": module_id,
        "serial_words": serial_words,
        "serial_bytes_hex": bytes(data).hex(" ").upper(),
        "serial_ascii": serial_ascii,
        "serial_decode_status": "candidate_ascii_high_byte_first",
        "serial_type_note": (
            "V1.39/V1.22 table define ASCII high-byte-first; V1.22 update log "
            "mentions ASCII->U16 for PCU SN, so raw words remain authoritative"),
    }


def decode_pcu_state_temperature(raw: list[int]) -> dict[str, Any]:
    state = int(raw[0]) & 0xFFFF if len(raw) > 0 else None
    return {
        "state_code": state,
        "state_label": PCU_STATE_LABELS.get(state),
        "internal_temperature_c": (
            float(raw[1]) if len(raw) > 1 else None),
        "radiator1_temperature_c": (
            float(_i16(raw[2])) if len(raw) > 2 else None),
    }


def decode_pcu_electrical(raw: list[int]) -> dict[str, Any]:
    return {
        "hv_voltage_v": round(int(raw[0]) * 0.1, 3) if len(raw) > 0 else None,
        "lv_voltage_v": round(int(raw[1]) * 0.1, 3) if len(raw) > 1 else None,
        "lv_current_a": (
            round(_i16(raw[2]) * 0.1, 3) if len(raw) > 2 else None),
        "lv_power_w": (
            round(_i16(raw[3]) * 10.0, 3) if len(raw) > 3 else None),
    }


def _read_payload(result: Any) -> dict[str, Any]:
    if result is None:
        return {
            "raw_words": None, "outcome": "communication_error",
            "error": "no read result", "error_category": "missing_response",
            "request_started_at": None, "response_received_at": None,
            "latency_ms": None,
        }
    if isinstance(result, BlockResult):
        return {
            "raw_words": list(result.raw) if result.raw is not None else None,
            "outcome": result.outcome,
            "error": result.error,
            "error_category": result.error_category,
            "request_started_at": result.request_started_at,
            "response_received_at": result.response_received_at,
            "latency_ms": result.latency_ms,
        }
    if isinstance(result, Mapping):
        if "raw_words" in result or "raw" in result or "outcome" in result \
                or "request_status" in result:
            raw = result.get("raw_words", result.get("raw"))
            outcome = result.get("outcome")
            if outcome is None:
                outcome = ("success" if result.get("request_status") in (None, "success")
                           and raw is not None else "communication_error")
            return {
                "raw_words": list(raw) if isinstance(raw, (list, tuple)) else None,
                "outcome": outcome,
                "error": result.get("error", result.get("error_message")),
                "error_category": result.get("error_category"),
                "request_started_at": result.get("request_started_at"),
                "response_received_at": result.get("response_received_at"),
                "latency_ms": result.get("latency_ms"),
            }
    if isinstance(result, (list, tuple)):
        return {
            "raw_words": [int(word) for word in result],
            "outcome": "success", "error": None, "error_category": None,
            "request_started_at": None, "response_received_at": None,
            "latency_ms": None,
        }
    return {
        "raw_words": None, "outcome": "invalid_response",
        "error": f"unsupported read result type {type(result).__name__}",
        "error_category": "invalid_response",
        "request_started_at": None, "response_received_at": None,
        "latency_ms": None,
    }


def _write_payload(result: Any, error: BaseException | None) -> dict[str, Any]:
    if error is not None:
        category = getattr(error, "gateway_error_category", None)
        if not isinstance(category, str) or not category:
            category = getattr(error, "category", None)
        if not isinstance(category, str) or not category:
            category = ("communication_error" if isinstance(error, TimeoutError)
                        else "write_error")
        serial_attempted = getattr(error, "serial_write_attempted", None)
        definitely_not_transmitted = False
        if serial_attempted is False:
            definitely_not_transmitted = True
        elif category in PRE_TRANSMISSION_WRITE_CATEGORIES:
            definitely_not_transmitted = True
        return {
            "outcome": "write_failed",
            "write_acknowledged": False,
            "outcome_unknown": not definitely_not_transmitted,
            "error": f"{type(error).__name__}: {error}",
            "error_category": category,
            "definitely_not_transmitted": definitely_not_transmitted,
            "raw_request_hex": getattr(error, "raw_request_hex", None),
            "raw_response_hex": getattr(error, "raw_response_hex", None),
            "raw_bytes_hex": getattr(error, "raw_hex", None),
            "modbus_exception_code": getattr(error, "exception_code", None),
        }
    if isinstance(result, Mapping):
        request_status = result.get("request_status")
        outcome = result.get("outcome")
        acknowledged = result.get("write_acknowledged")
        success = (
            request_status == "success" and acknowledged is not False
            and outcome not in ("write_failed", "not_transmitted",
                                "unknown_execution_outcome", "readback_failed",
                                "modbus_exception")
        )
        if request_status is None and acknowledged is None and outcome is None:
            success = True
        category = result.get("error_category")
        definitely_not_transmitted = (
            outcome == "not_transmitted" or
            (not success and result.get("serial_transmission") is False and
             result.get("physical_transmission") is False and
             category in PRE_TRANSMISSION_WRITE_CATEGORIES) or
            (not success and category in PRE_TRANSMISSION_WRITE_CATEGORIES)
        )
        return {
            "outcome": outcome if outcome is not None else (
                "write_acknowledged" if success else "write_failed"),
            "write_acknowledged": bool(acknowledged) if acknowledged is not None
            else bool(success),
            "outcome_unknown": bool(result.get("outcome_unknown",
                                               not success and
                                               not definitely_not_transmitted)),
            "error": result.get("error_message", result.get("error")),
            "error_category": category,
            "definitely_not_transmitted": bool(definitely_not_transmitted),
            "raw_request_hex": result.get("raw_request_hex"),
            "raw_response_hex": result.get("raw_response_hex"),
            "raw_bytes_hex": result.get("raw_bytes_hex"),
            "modbus_exception_code": result.get("modbus_exception_code"),
            "readback_raw_words": result.get("readback_raw_words"),
            "readback_match": result.get("readback_match"),
            "success": success,
        }
    # A transport returning None normally has acknowledged the single FC16
    # response frame.  Any lower-level failure raises instead.
    return {
        "outcome": "write_acknowledged",
        "write_acknowledged": True,
        "outcome_unknown": False,
        "error": None,
        "error_category": None,
        "definitely_not_transmitted": False,
        "raw_request_hex": None,
        "raw_response_hex": None,
        "raw_bytes_hex": None,
        "modbus_exception_code": None,
        "readback_raw_words": None,
        "readback_match": None,
        "success": True,
    }


class PcuInvestigationTransaction:
    """Offline-only one-shot PCU selector/identity/telemetry state machine."""

    STAGES = (
        "original_selector",
        "population",
        "module1_identity",
        "module1_state_temperature",
        "module1_electrical",
        "select_pcu2",
        "pcu2_selector",
        "pcu2_identity",
        "pcu2_state_temperature",
        "pcu2_electrical",
    )

    def __init__(self, *, transport: Any | None = None,
                 reader: Callable[[int, int], Any] | None = None,
                 write_selector: Callable[[int], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 transaction_id: str | None = None,
                 original_selector: int = 1,
                 target_selector: int = 2,
                 min_population: int = 2,
                 offline: bool = True,
                 live_authorization: Any | None = None,
                 before_step: Callable[[dict[str, Any]], None] | None = None,
                 after_step: Callable[[dict[str, Any], dict[str, Any]], None] | None = None):
        if offline is not True:
            validator = getattr(live_authorization, "allows_live_write", None)
            if live_authorization is None or not callable(validator) or \
                    validator() is not True:
                raise PcuInvestigationError(
                    "live selector writes are not authorized; a fresh dedicated "
                    "PCU commissioning authorization is required")
        if transport is None and reader is None:
            raise PcuInvestigationError(
                "offline PCU investigation requires an injected synthetic transport "
                "or reader callback")
        if not (1 <= int(original_selector) <= 32):
            raise PcuInvestigationError("original_selector must be 1..32")
        if not (1 <= int(target_selector) <= 32):
            raise PcuInvestigationError("target_selector must be 1..32")
        if int(original_selector) == int(target_selector):
            raise PcuInvestigationError("target_selector must differ from original")
        self.transport = transport
        self._reader = reader
        self._write_selector = write_selector
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.offline = bool(offline)
        self.live_authorization = live_authorization
        self.live_selector_write_authorized = not self.offline
        prefix = "pcu-offline" if self.offline else "pcu-live"
        self.transaction_id = transaction_id or f"{prefix}-{uuid.uuid4()}"
        self.original_selector = int(original_selector)
        self.target_selector = int(target_selector)
        self.min_population = max(2, int(min_population))
        self._before_step = before_step
        self._after_step = after_step

        self._started_at = _utc(self.wall_clock())
        self._completed_at: datetime | None = None
        self._stage_index = 0
        self._done = False
        self._result: dict[str, Any] | None = None
        self._steps: list[dict[str, Any]] = []
        self._errors: list[dict[str, Any]] = []
        self._warnings: list[dict[str, Any]] = []
        self._selector_writes: list[dict[str, Any]] = []
        self._modules: dict[str, dict[str, Any]] = {}
        self._action_counter = 0
        self._capture_counter = 0
        self._original_value: int | None = None
        self._population_value: int | None = None
        self._abort_outcome: str | None = None
        self._abort_detail: str | None = None
        self._interrupted_reason: str | None = None
        self._restoration_unavailable = False
        self._selector_may_be_changed = False
        self._target_write_attempted = False
        self._target_write_ok = False
        self._target_write_at: datetime | None = None
        self._restore_phase = False
        self._restore_write_attempted = False
        self._restore_write_ok = False
        self._restore_write_at: datetime | None = None
        self._restore_selector_checked = False
        self._restore_selector_ok: bool | None = None
        self._restore_identity_checked = False
        self._restore_identity_ok: bool | None = None
        self._last_response_at: datetime | None = None
        self._verification: dict[str, Any] = {
            "population_verified": False,
            "module_1_identity_captured": False,
            "target_selector_verified": False,
            "target_identity_independent": False,
            "target_identity_distinct_from_original": False,
            "target_telemetry_captured": False,
            "original_selector_after_restore": None,
            "original_identity_after_restore_matches": None,
            "sequential": True,
            "simultaneous": False,
        }

    # -- public inspection ---------------------------------------------------
    @property
    def done(self) -> bool:
        return self._done

    @property
    def result(self) -> dict[str, Any] | None:
        return self._result

    @property
    def write_selector(self):
        return self._write_selector

    def before_step(self, action: dict[str, Any]) -> None:
        if self._before_step is not None:
            self._before_step(action)

    def next_action(self) -> dict[str, Any] | None:
        if self._done:
            return None
        if self._restore_phase or self._abort_outcome is not None:
            return self._next_restore_action()
        stage = self.STAGES[self._stage_index]
        if stage == "original_selector":
            return self._read_action(stage, PCU_SELECTOR_ADDRESS,
                                     PCU_SELECTOR_COUNT)
        if stage == "population":
            return self._read_action(stage, PCU_POPULATION_ADDRESS,
                                     PCU_POPULATION_COUNT)
        if stage == "pcu2_selector":
            return self._read_action(stage, PCU_SELECTOR_ADDRESS,
                                     PCU_SELECTOR_COUNT)
        if stage in ("module1_identity", "pcu2_identity"):
            return self._read_action(stage, PCU_IDENTITY_ADDRESS,
                                     PCU_IDENTITY_COUNT)
        if stage in ("module1_state_temperature", "pcu2_state_temperature"):
            return self._read_action(stage, PCU_STATE_TEMPERATURE_ADDRESS,
                                     PCU_STATE_TEMPERATURE_COUNT)
        if stage in ("module1_electrical", "pcu2_electrical"):
            return self._read_action(stage, PCU_ELECTRICAL_ADDRESS,
                                     PCU_ELECTRICAL_COUNT)
        if stage == "select_pcu2":
            return self._write_action(stage, self.target_selector)
        # All forward stages consumed -> transition to restoration/success.
        self._begin_restore()
        return self._next_restore_action()

    def _read_action(self, name: str, address: int,
                     quantity: int) -> dict[str, Any]:
        self._action_counter += 1
        return {
            "step": self._action_counter, "name": name,
            "operation": "fc03_read", "address": int(address),
            "quantity": int(quantity), "offline": True,
        }

    def _write_action(self, name: str, value: int) -> dict[str, Any]:
        self._action_counter += 1
        return {
            "step": self._action_counter, "name": name,
            "operation": "fc16_write", "address": PCU_SELECTOR_ADDRESS,
            "quantity": 1, "function_code": PCU_SELECTOR_FUNCTION_CODE,
            "words": [int(value)], "offline": True,
        }

    # -- execution -----------------------------------------------------------
    def _perform_action(self, action: dict[str, Any]) -> tuple[Any, BaseException | None,
                                                               datetime, datetime,
                                                               float]:
        request_at = _utc(self.wall_clock())
        started = self.clock()
        error: BaseException | None = None
        result: Any = None
        try:
            if action["operation"] == "fc03_read":
                if self._reader is not None:
                    result = self._reader(action["address"], action["quantity"])
                else:
                    result = self.transport.read_holding_registers(
                        action["address"], action["quantity"])
            else:
                value = action["words"][0]
                if self._write_selector is not None:
                    result = self._write_selector(value)
                else:
                    writer = getattr(self.transport, "write_multiple_registers", None)
                    if not callable(writer):
                        raise PcuInvestigationError(
                            "offline transport has no write_multiple_registers")
                    result = writer(action["address"], list(action["words"]))
        except BaseException as exc:  # handled explicitly; restoration still runs
            error = exc if isinstance(exc, Exception) else None
            if error is None:
                raise
        response_at = _utc(self.wall_clock())
        latency_ms = round(max(0.0, self.clock() - started) * 1000.0, 3)
        return result, error, request_at, response_at, latency_ms

    def run(self) -> dict[str, Any]:
        """Execute the offline transaction once, including restore-once path."""
        while not self._done:
            action = self.next_action()
            if action is None:
                break
            try:
                self.before_step(action)
            except Exception as exc:
                self.interrupt(
                    f"pre_dispatch_blocked: {type(exc).__name__}: {exc}")
                continue
            result, error, request_at, response_at, latency = \
                self._perform_action(action)
            try:
                self.apply_result(
                    action, result=result if action["operation"] == "fc03_read" else None,
                    write_result=(result if action["operation"] == "fc16_write" else None),
                    error=error, request_started_at=request_at,
                    response_received_at=response_at, latency_ms=latency)
            except PcuInvestigationInterrupted as exc:
                self.interrupt(f"{type(exc).__name__}: {exc}")
                continue
            if self._after_step is not None and not self._done:
                try:
                    self._after_step(action, self._steps[-1])
                except Exception as exc:
                    self.interrupt(f"{type(exc).__name__}: {exc}")
        return self.result or self._finalize()

    # -- result application --------------------------------------------------
    def apply_result(self, action: dict[str, Any], *, result: Any = None,
                     error: BaseException | None = None,
                     request_started_at: Any = None,
                     response_received_at: Any = None,
                     latency_ms: float | None = None,
                     write_result: Any = None) -> None:
        if self._done:
            return
        if action["operation"] == "fc03_read":
            self._apply_read(action, result=result, error=error,
                             request_started_at=request_started_at,
                             response_received_at=response_received_at,
                             latency_ms=latency_ms)
        else:
            self._apply_write(action, write_result=write_result, error=error,
                              request_started_at=request_started_at,
                              response_received_at=response_received_at,
                              latency_ms=latency_ms)

    def _record_step(self, action: dict[str, Any], entry: dict[str, Any]) -> None:
        self._steps.append(entry)

    def _base_entry(self, action: dict[str, Any], request_at: datetime | None,
                    response_at: datetime | None,
                    latency_ms: float | None) -> dict[str, Any]:
        return {
            "step": int(action.get("step") or 0),
            "name": action["name"],
            "operation": action["operation"],
            "address": int(action["address"]),
            "quantity": int(action["quantity"]),
            "request_id": f"{self.transaction_id}-{action['name']}",
            "request_started_at": _iso(request_at),
            "response_received_at": _iso(response_at),
            "latency_ms": latency_ms,
            "offline_only": True,
        }

    def _apply_read(self, action: dict[str, Any], *, result: Any,
                    error: BaseException | None, request_started_at: Any,
                    response_received_at: Any, latency_ms: float | None) -> None:
        payload = _read_payload(result)
        payload_req = _parse_ts(payload.get("request_started_at"))
        payload_resp = _parse_ts(payload.get("response_received_at"))
        req_at = payload_req or _parse_ts(request_started_at)
        resp_at = payload_resp or _parse_ts(response_received_at)
        generated_req = req_at is None
        generated_resp = resp_at is None
        if req_at is None:
            req_at = _utc(self.wall_clock())
        if resp_at is None:
            resp_at = req_at
        entry = self._base_entry(action, req_at, resp_at, latency_ms
                                 if latency_ms is not None
                                 else payload.get("latency_ms"))
        entry["raw_words"] = payload.get("raw_words")
        if error is not None:
            entry["outcome"] = "communication_error"
            entry["error"] = f"{type(error).__name__}: {error}"
            entry["error_category"] = getattr(error, "category", None) or \
                "communication_error"
        else:
            entry["outcome"] = payload.get("outcome") or "communication_error"
            entry["error"] = payload.get("error")
            entry["error_category"] = payload.get("error_category")

        raw = payload.get("raw_words")
        failure_category = None
        failure_detail = None
        if entry["outcome"] != "success":
            failure_category = entry.get("error_category") or "communication_error"
            failure_detail = entry.get("error") or "read failed"
        elif raw is None or len(raw) != int(action["quantity"]):
            failure_category = "invalid_response"
            failure_detail = (
                f"expected {action['quantity']} raw words, got "
                f"{None if raw is None else len(raw)}")
        stale_reason = self._stale_reason(action, req_at, resp_at,
                                          generated_req, generated_resp)
        if stale_reason is not None and failure_category is None:
            failure_category = "stale_response"
            failure_detail = stale_reason
        if failure_category is not None:
            entry["outcome"] = failure_category
            entry["error"] = failure_detail
            entry["error_category"] = failure_category

        name = action["name"]
        if name in ("restored_selector", "restored_identity"):
            self._record_step(action, entry)
            self._apply_restore_read(name, entry, raw, failure_category)
            return

        self._record_step(action, entry)
        if failure_category is not None:
            self._fail(failure_category, failure_detail or "read failure")
            return
        self._last_response_at = resp_at
        self._handle_forward_read(name, entry, raw, req_at, resp_at)

    def _stale_reason(self, action: dict[str, Any], req_at: datetime,
                      resp_at: datetime, generated_req: bool,
                      generated_resp: bool) -> str | None:
        if resp_at < req_at:
            return "response_received_at precedes request_started_at"
        if self._last_response_at is not None and \
                req_at < self._last_response_at and not generated_req:
            return "request_started_at precedes previous completed response"
        reference_at = None
        if action["name"] in ("pcu2_selector", "pcu2_identity",
                              "pcu2_state_temperature", "pcu2_electrical"):
            reference_at = self._target_write_at
        elif action["name"] in ("restored_selector", "restored_identity"):
            reference_at = self._restore_write_at or self._target_write_at
        if reference_at is not None and not generated_resp:
            if req_at < reference_at or resp_at < reference_at:
                return "response predates the selector write completion"
        return None

    def _handle_forward_read(self, name: str, entry: dict[str, Any],
                             raw: list[int], req_at: datetime,
                             resp_at: datetime) -> None:
        if name == "original_selector":
            self._original_value = int(raw[0]) & 0xFFFF
            if self._original_value != self.original_selector:
                self._fail(
                    "selector_mismatch",
                    f"original selector {self._original_value} != expected "
                    f"{self.original_selector}")
                return
            self._stage_index += 1
            return
        if name == "population":
            self._population_value = int(raw[0]) & 0xFFFF
            if self._population_value > 32:
                self._fail("population_invalid",
                           f"online PCU count {self._population_value} > 32")
                return
            if self._population_value < self.min_population:
                self._fail(
                    "population_insufficient",
                    f"online PCU count {self._population_value} < required "
                    f"{self.min_population}")
                return
            self._verification["population_verified"] = True
            self._stage_index += 1
            return
        if name == "module1_identity":
            identity = self._store_identity(self.original_selector, entry, raw)
            module = self._module(self.original_selector)
            if identity["module_id"] != self.original_selector:
                self._fail(
                    "identity_mismatch",
                    f"PCU 1 identity module_id {identity['module_id']} != "
                    f"selector {self.original_selector}")
                return
            self._verification["module_1_identity_captured"] = True
            self._stage_index += 1
            return
        if name == "module1_state_temperature":
            self._store_state_temperature(self.original_selector, entry, raw)
            self._stage_index += 1
            return
        if name == "module1_electrical":
            self._store_electrical(self.original_selector, entry, raw)
            self._stage_index += 1
            return
        if name == "pcu2_selector":
            value = int(raw[0]) & 0xFFFF
            if value != self.target_selector:
                self._fail(
                    "selector_mismatch",
                    f"target selector readback {value} != {self.target_selector}")
                return
            self._verification["target_selector_verified"] = True
            self._stage_index += 1
            return
        if name == "pcu2_identity":
            identity = self._store_identity(self.target_selector, entry, raw)
            original = self._modules.get(str(self.original_selector), {})
            original_identity = original.get("identity") or {}
            if identity["module_id"] != self.target_selector:
                self._fail(
                    "identity_mismatch",
                    f"PCU 2 identity module_id {identity['module_id']} != "
                    f"selector {self.target_selector}")
                return
            original_words = original_identity.get("raw_words")
            if identity.get("raw_words") == original_words or \
                    identity.get("serial_words") == original_identity.get(
                        "serial_words"):
                self._fail(
                    "identity_mismatch",
                    "PCU 2 identity is identical to PCU 1 (stale or unapplied "
                    "selection; selector/PCU ID echo alone is insufficient)")
                return
            self._verification["target_identity_independent"] = True
            self._verification["target_identity_distinct_from_original"] = True
            self._stage_index += 1
            return
        if name == "pcu2_state_temperature":
            self._store_state_temperature(self.target_selector, entry, raw)
            self._stage_index += 1
            return
        if name == "pcu2_electrical":
            self._store_electrical(self.target_selector, entry, raw)
            self._verification["target_telemetry_captured"] = True
            self._stage_index += 1
            self._begin_restore()
            return
        self._fail("internal_error", f"unexpected forward read action {name}")

    def _apply_write(self, action: dict[str, Any], *, write_result: Any,
                     error: BaseException | None, request_started_at: Any,
                     response_received_at: Any,
                     latency_ms: float | None) -> None:
        payload = _write_payload(write_result, error)
        req_at = _parse_ts(request_started_at) or _utc(self.wall_clock())
        resp_at = _parse_ts(response_received_at) or req_at
        entry = self._base_entry(action, req_at, resp_at, latency_ms)
        entry.update({
            "function_code": PCU_SELECTOR_FUNCTION_CODE,
            "words": list(action["words"]),
            "write_acknowledged": bool(payload["write_acknowledged"]),
            "outcome": payload.get("outcome") if payload.get("success")
            else ("write_failed" if error is not None else (payload.get("outcome") or "write_failed")),
            "outcome_unknown": bool(payload.get("outcome_unknown")),
            "error": payload.get("error"),
            "error_category": payload.get("error_category"),
            "raw_request_hex": payload.get("raw_request_hex"),
            "raw_response_hex": payload.get("raw_response_hex"),
            "raw_bytes_hex": payload.get("raw_bytes_hex"),
            "modbus_exception_code": payload.get("modbus_exception_code"),
            "readback_raw_words": payload.get("readback_raw_words"),
            "readback_match": payload.get("readback_match"),
        })
        write_ok = bool(payload.get("success"))
        if write_ok:
            entry["outcome"] = payload.get("outcome") or "write_acknowledged"
        self._record_step(action, entry)
        self._selector_writes.append(dict(entry))
        name = action["name"]
        if name == "select_pcu2":
            self._target_write_attempted = True
            self._target_write_ok = write_ok
            if write_ok:
                self._target_write_at = resp_at
                self._selector_may_be_changed = True
                self._last_response_at = resp_at
                self._stage_index += 1
                return
            category = payload.get("error_category") or "selector_write_failed"
            if payload.get("definitely_not_transmitted"):
                self._fail(category, payload.get("error") or
                           "target selector write was not transmitted")
                return
            self._selector_may_be_changed = True
            self._target_write_at = resp_at
            self._fail("selector_write_uncertain",
                       payload.get("error") or
                       "target selector write outcome uncertain; restore-once "
                       "verification required")
            return
        if name == "restore_original_selector":
            self._restore_write_attempted = True
            self._restore_write_ok = write_ok
            self._restore_write_at = resp_at
            if write_ok:
                self._last_response_at = resp_at
            else:
                self._record_error(
                    payload.get("error_category") or "restoration_write_failed",
                    payload.get("error") or "restore selector write failed")
            # Verification reads always follow exactly one restore attempt.
            return
        self._fail("internal_error", f"unexpected write action {name}")

    def _apply_restore_read(self, name: str, entry: dict[str, Any],
                            raw: list[int] | None,
                            failure_category: str | None) -> None:
        if name == "restored_selector":
            self._restore_selector_checked = True
            ok = failure_category is None and int(raw[0]) & 0xFFFF == \
                self.original_selector
            self._restore_selector_ok = bool(ok)
            self._verification["original_selector_after_restore"] = bool(ok)
            if not ok and failure_category is None:
                self._record_error(
                    "restoration_selector_mismatch",
                    f"selector after restore {int(raw[0]) & 0xFFFF} != "
                    f"{self.original_selector}")
            elif failure_category is not None:
                self._record_error(failure_category,
                                   entry.get("error") or "restore selector read failed")
            return
        if name == "restored_identity":
            self._restore_identity_checked = True
            original = self._modules.get(str(self.original_selector), {})
            original_identity = original.get("identity") or {}
            decoded = decode_pcu_identity(raw) if raw is not None else {}
            ok = (
                failure_category is None and raw is not None and
                decoded.get("module_id") == self.original_selector and
                original_identity.get("raw_words") is not None and
                list(raw) == list(original_identity.get("raw_words") or [])
            )
            self._restore_identity_ok = bool(ok)
            self._verification["original_identity_after_restore_matches"] = bool(ok)
            if not ok and failure_category is None:
                self._record_error(
                    "restoration_identity_mismatch",
                    "original module identity after restore does not match PCU 1 "
                    "identity captured before selection")
            elif failure_category is not None:
                self._record_error(failure_category,
                                   entry.get("error") or "restore identity read failed")
            self._finalize()

    # -- stores --------------------------------------------------------------
    def _module(self, selector: int) -> dict[str, Any]:
        key = str(int(selector))
        module = self._modules.setdefault(key, {
            "selector": int(selector),
            "module_key": int(selector),
            "captured": False,
            "capture_order": [],
            "captured_at": None,
        })
        return module

    def _block_entry(self, entry: dict[str, Any], raw: list[int]) -> dict[str, Any]:
        return {
            "address": entry["address"],
            "quantity": entry["quantity"],
            "raw_words": list(raw),
            "outcome": "success",
            "request_started_at": entry["request_started_at"],
            "response_received_at": entry["response_received_at"],
            "latency_ms": entry["latency_ms"],
            "request_id": entry["request_id"],
        }

    def _mark_capture(self, module: dict[str, Any],
                      entry: dict[str, Any]) -> None:
        self._capture_counter += 1
        module["capture_order"].append(self._capture_counter)
        module["captured_at"] = entry["response_received_at"]
        module["captured"] = True

    def _store_identity(self, selector: int, entry: dict[str, Any],
                        raw: list[int]) -> dict[str, Any]:
        module = self._module(selector)
        block = self._block_entry(entry, raw)
        block.update(decode_pcu_identity(raw))
        module["identity"] = block
        self._mark_capture(module, entry)
        return block

    def _store_state_temperature(self, selector: int, entry: dict[str, Any],
                                 raw: list[int]) -> dict[str, Any]:
        module = self._module(selector)
        block = self._block_entry(entry, raw)
        block.update(decode_pcu_state_temperature(raw))
        module["state_temperature"] = block
        self._mark_capture(module, entry)
        return block

    def _store_electrical(self, selector: int, entry: dict[str, Any],
                          raw: list[int]) -> dict[str, Any]:
        module = self._module(selector)
        block = self._block_entry(entry, raw)
        block.update(decode_pcu_electrical(raw))
        module["electrical"] = block
        self._mark_capture(module, entry)
        return block

    # -- failure / restoration / finalize ------------------------------------
    def _record_error(self, category: str, detail: str) -> None:
        item = {"category": category, "detail": detail}
        if item not in self._errors:
            self._errors.append(item)

    def _fail(self, category: str, detail: str) -> None:
        self._record_error(category, detail)
        if self._abort_outcome is None:
            self._abort_outcome = category
            self._abort_detail = detail
        self._begin_restore()

    def _begin_restore(self) -> None:
        self._restore_phase = True
        if not self._selector_may_be_changed and \
                not self._target_write_attempted:
            self._finalize()
            return

    def _next_restore_action(self) -> dict[str, Any] | None:
        if self._done:
            return None
        if self._restoration_unavailable:
            self._finalize()
            return None
        if self._selector_may_be_changed and not self._restore_write_attempted:
            return self._write_action("restore_original_selector",
                                      self.original_selector)
        verify_needed = (self._selector_may_be_changed or
                         self._restore_write_attempted or
                         self._target_write_attempted)
        if verify_needed and not self._restore_selector_checked:
            return self._read_action("restored_selector",
                                     PCU_SELECTOR_ADDRESS,
                                     PCU_SELECTOR_COUNT)
        if verify_needed and not self._restore_identity_checked:
            return self._read_action("restored_identity",
                                     PCU_IDENTITY_ADDRESS,
                                     PCU_IDENTITY_COUNT)
        self._finalize()
        return None

    def interrupt(self, reason: str, *, can_restore: bool = True) -> None:
        """Explicitly abandon forward work; preserve restore-once obligation."""
        if self._done:
            return
        self._interrupted_reason = reason
        self._record_error("interrupted", reason)
        if self._abort_outcome is None:
            self._abort_outcome = "interrupted"
            self._abort_detail = reason
        if self._selector_may_be_changed:
            if can_restore:
                self._begin_restore()
            else:
                self._restoration_unavailable = True
                self._finalize()
        elif not self._restore_phase:
            self._finalize()

    def _finalize(self) -> dict[str, Any]:
        if self._done and self._result is not None:
            return self._result
        self._completed_at = _utc(self.wall_clock())
        restoration_verified = bool(
            self._restore_selector_ok is True and
            self._restore_identity_ok is True)
        restoration_obligation = bool(self._selector_may_be_changed)
        restoration_required = bool(
            restoration_obligation and not restoration_verified)
        if self._restoration_unavailable:
            outcome = "interrupted"
        elif self._abort_outcome is not None:
            restoration_failed = bool(
                restoration_obligation and
                (self._restore_write_attempted or
                 self._restore_selector_checked or
                 self._restore_identity_checked) and
                not restoration_verified)
            outcome = "restoration_failure" if restoration_failed \
                else self._abort_outcome
        else:
            outcome = "success" if (
                restoration_verified and self._restore_write_attempted and
                self._restore_write_ok and
                self._verification["target_selector_verified"] and
                self._verification["target_identity_independent"] and
                self._verification["target_telemetry_captured"] and
                self._verification["module_1_identity_captured"]) \
                else "restoration_failure"
        if outcome == "restoration_failure" and not restoration_required and \
                self._selector_may_be_changed and not restoration_verified:
            restoration_required = True
        ok = (outcome == "success" and restoration_verified and
              not restoration_required)
        if outcome != "success" and not self._errors:
            self._record_error(outcome, self._abort_detail or outcome)
        result = {
            "contract": PCU_INVESTIGATION_CONTRACT,
            "transaction_id": self.transaction_id,
            "offline": self.offline,
            "live_selector_write_authorized": self.live_selector_write_authorized,
            "authorization_id": getattr(
                self.live_authorization, "authorization_id", None),
            "started_at": _iso(self._started_at),
            "completed_at": _iso(self._completed_at),
            "outcome": outcome,
            "ok": ok,
            "original_selector": self._original_value
            if self._original_value is not None else self.original_selector,
            "expected_original_selector": self.original_selector,
            "target_selector": self.target_selector,
            "population": self._population_value,
            "modules": {key: dict(value)
                        for key, value in sorted(self._modules.items(),
                                                 key=lambda item: int(item[0]))},
            "steps": list(self._steps),
            "selector_writes": list(self._selector_writes),
            "selector_write_count": len(self._selector_writes),
            "selector_write_acknowledged_count": sum(
                1 for item in self._selector_writes
                if item.get("write_acknowledged")),
            "verification": dict(self._verification),
            "restoration_required": restoration_required,
            "restoration_verified": restoration_verified,
            "restoration_unavailable": self._restoration_unavailable,
            "interrupted": bool(self._interrupted_reason is not None or
                                outcome == "interrupted"),
            "interrupted_reason": self._interrupted_reason,
            "sequential": True,
            "simultaneous": False,
            "capture_mode": "sequential_one_shot",
            "raw_evidence_preserved": True,
            "errors": list(self._errors),
            "warnings": list(self._warnings),
        }
        self._result = result
        self._done = True
        return result
