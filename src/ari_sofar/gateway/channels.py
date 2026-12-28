"""Serial channel ownership and request execution for the ARI gateway.

The gateway owns one ModbusRtuTransport session per configured serial channel,
reuses its FC03/CRC/timing/quarantine implementation directly, and never
retries a failed physical register request.
"""
from __future__ import annotations

import threading
import time

from ..transport.errors import (TransportCancelledError,
                                TransportModbusExceptionError, TransportError)
from ..transport.modbus_rtu import ModbusRtuTransport, RECOVERY_WINDOW_S
from ..transport.errors import classify_transport_exception
from .config import GatewayChannelConfig


class GatewayChannelManagerClosed(RuntimeError):
    pass


class GatewayChannel:
    def __init__(self, config: GatewayChannelConfig, *,
                 channel_wait_timeout_s: float = 0.0,
                 serial_factory=None, write_rule=None, write_rules=None):
        self.config = config
        self.channel_wait_timeout_s = float(channel_wait_timeout_s)
        self._serial_factory = serial_factory
        if write_rules is not None:
            self._write_rules = tuple(write_rules)
        elif write_rule is not None:
            self._write_rules = (write_rule,)
        else:
            self._write_rules = ()
        self._write_rule = self._write_rules[0] if self._write_rules else None
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._transport: ModbusRtuTransport | None = None
        self._recovery_until = 0.0
        self._last_failure_category: str | None = None
        self._last_failure_message: str | None = None
        self._last_success_at: float | None = None
        self._last_failure_at: float | None = None
        self._closed = False
        self.statistics = {
            "requests": 0,
            "successful": 0,
            "failed": 0,
            "busy_rejections": 0,
            "recovery_rejections": 0,
            "command_write_requests": 0,
            "command_write_acknowledged": 0,
            "command_write_failed": 0,
            "command_readback_requests": 0,
            "command_readback_successful": 0,
            "command_readback_failed": 0,
            "command_ownership_rejections": 0,
        }

    def _timing_base(self, *, serial_call_ms: float | None = None,
                     channel_wait_ms: float = 0.0,
                     processing_ms: float = 0.0,
                     diagnostics: dict | None = None) -> dict:
        diag = diagnostics or {}
        effective_gap_ms = round(self.config.effective_min_gap_s * 1000.0, 3)
        return {
            "gateway_processing_ms": round(processing_ms, 3),
            "channel_wait_ms": round(channel_wait_ms, 3),
            "serial_latency_ms": (None if serial_call_ms is None
                                  else round(serial_call_ms, 3)),
            "serial_response_latency_ms": diag.get("last_response_latency_ms"),
            "configured_min_gap_ms": self.config.serial_min_gap_ms,
            "effective_min_gap_ms": diag.get("effective_min_gap_ms",
                                              effective_gap_ms),
            "observed_host_gap_ms": diag.get("last_host_observed_gap_ms"),
            "serial_min_gap_ms": self.config.serial_min_gap_ms,
            "serial_timeout_s": self.config.serial_timeout_s,
            "gateway_handling_ms": (
                round(max(0.0, processing_ms - (serial_call_ms or 0.0)
                          - channel_wait_ms), 3)),
        }

    def _new_transport(self) -> ModbusRtuTransport:
        write_allowlist = ()
        allow_writes = False
        if self._write_rules:
            allow_writes = True
            write_allowlist = tuple(rule.range_key for rule in self._write_rules)
        return ModbusRtuTransport(
            self.config.serial_path,
            slave_id=self.config.slave_id,
            serial_baud=self.config.serial_baud,
            serial_bytesize=self.config.serial_bytesize,
            serial_parity=self.config.serial_parity,
            serial_stopbits=self.config.serial_stopbits,
            serial_timeout_s=self.config.serial_timeout_s,
            serial_min_gap_ms=self.config.serial_min_gap_ms,
            serial_xonxoff=self.config.serial_xonxoff,
            serial_rtscts=self.config.serial_rtscts,
            serial_dsrdtr=self.config.serial_dsrdtr,
            allow_writes=allow_writes,
            write_allowlist=write_allowlist,
            allow_fc06=False,
            serial_factory=self._serial_factory)

    def _command_failure(self, category: str, message: str, *, timing: dict,
                         physical_transmission: bool = False,
                         serial_transmission: bool = False,
                         write_acknowledged: bool = False,
                         outcome_unknown: bool = False,
                         outcome: str = "not_transmitted",
                         raw_bytes_hex: str | None = None,
                         raw_request_hex: str | None = None,
                         raw_response_hex: str | None = None,
                         modbus_exception_code: int | None = None,
                         quarantined: bool = False,
                         recovery_remaining_ms: float | None = None) -> dict:
        result = {
            "request_status": "failure",
            "error_category": category,
            "error_message": message,
            "outcome": outcome,
            "outcome_unknown": bool(outcome_unknown),
            "write_acknowledged": bool(write_acknowledged),
            "applied": False,
            "physical_transmission": bool(physical_transmission),
            "serial_transmission": bool(serial_transmission),
            "quarantined": bool(quarantined),
            "timing": timing,
            "serial_parameters": self.config.serial_parameters(),
        }
        for key, value in (
                ("raw_bytes_hex", raw_bytes_hex),
                ("raw_request_hex", raw_request_hex),
                ("raw_response_hex", raw_response_hex),
                ("modbus_exception_code", modbus_exception_code)):
            if value is not None:
                result[key] = value
        if recovery_remaining_ms is not None:
            result["recovery_remaining_ms"] = round(
                max(0.0, recovery_remaining_ms), 3)
        return result

    def _failure(self, category: str, message: str, *, timing: dict,
                 error_category: str | None = None, raw_bytes_hex: str | None = None,
                 modbus_exception_code: int | None = None,
                 quarantined: bool = False,
                 recovery_remaining_ms: float | None = None) -> dict:
        result = {
            "request_status": "failure",
            "error_category": error_category or category,
            "error_message": message,
            "quarantined": bool(quarantined),
            "timing": timing,
            "serial_parameters": self.config.serial_parameters(),
        }
        if raw_bytes_hex is not None:
            result["raw_bytes_hex"] = raw_bytes_hex
        if modbus_exception_code is not None:
            result["modbus_exception_code"] = modbus_exception_code
        if recovery_remaining_ms is not None:
            result["recovery_remaining_ms"] = round(max(0.0, recovery_remaining_ms), 3)
        return result

    def _map_transport_exception(self, exc: BaseException) -> tuple[str, str, str | None, int | None]:
        if isinstance(exc, TransportError):
            category = exc.category
        else:
            category = classify_transport_exception(exc)
        name = type(exc).__name__
        message = f"{name}: {exc}"
        raw_bytes = getattr(exc, "raw_bytes", None)
        raw_hex = getattr(exc, "raw_hex", None)
        if isinstance(raw_bytes, (bytes, bytearray)):
            raw_hex = bytes(raw_bytes).hex(" ").upper()
        elif not isinstance(raw_hex, str):
            raw_hex = None
        code = getattr(exc, "exception_code", None)
        if not isinstance(code, int):
            code = None
        return category, message, raw_hex, code

    def execute(self, *, slave_id: int, register_address: int,
                quantity: int) -> dict:
        processing_started = time.monotonic()
        if not self.config.allows_slave(slave_id):
            return self._failure(
                "slave_not_allowed", "Requested slave is not authorized for this channel",
                timing=self._timing_base(
                    processing_ms=(time.monotonic() - processing_started) * 1000.0))
        if not self.config.allows_register_read(slave_id, register_address, quantity):
            return self._failure(
                "register_not_allowed",
                "Requested register interval is outside the authorized allowlist",
                timing=self._timing_base(
                    processing_ms=(time.monotonic() - processing_started) * 1000.0))
        wait_started = time.monotonic()
        if self.channel_wait_timeout_s <= 0:
            acquired = self._lock.acquire(blocking=False)
        else:
            acquired = self._lock.acquire(timeout=self.channel_wait_timeout_s)
        channel_wait_ms = (time.monotonic() - wait_started) * 1000.0
        if not acquired:
            with self._state_lock:
                self.statistics["busy_rejections"] += 1
            return self._failure(
                "gateway_busy", "Serial channel has an active transaction",
                timing=self._timing_base(
                    channel_wait_ms=channel_wait_ms,
                    processing_ms=(time.monotonic() - processing_started) * 1000.0))
        try:
            with self._state_lock:
                if self._closed:
                    return self._failure(
                        "connection_lost", "Gateway channel is shutting down",
                        timing=self._timing_base(
                            channel_wait_ms=channel_wait_ms,
                            processing_ms=(time.monotonic() - processing_started) * 1000.0))
                self.statistics["requests"] += 1
            now = time.monotonic()
            if now < self._recovery_until:
                with self._state_lock:
                    self.statistics["recovery_rejections"] += 1
                remaining_ms = (self._recovery_until - now) * 1000.0
                return self._failure(
                    "connection_lost",
                    "Serial channel is quarantined for conservative recovery; "
                    "no request was transmitted",
                    timing=self._timing_base(
                        channel_wait_ms=channel_wait_ms,
                        processing_ms=(time.monotonic() - processing_started) * 1000.0),
                    quarantined=True, recovery_remaining_ms=remaining_ms)
            diagnostics = None
            if self._transport is None:
                try:
                    self._transport = self._new_transport()
                except Exception as exc:
                    category, message, raw_hex, code = \
                        self._map_transport_exception(exc)
                    failure_at = time.monotonic()
                    with self._state_lock:
                        self.statistics["failed"] += 1
                        self._last_failure_category = category
                        self._last_failure_message = message
                        self._last_failure_at = failure_at
                    return self._failure(
                        category, message,
                        timing=self._timing_base(
                            channel_wait_ms=channel_wait_ms,
                            processing_ms=(failure_at - processing_started) * 1000.0),
                        raw_bytes_hex=raw_hex, modbus_exception_code=code)
                diagnostics = self._transport.diagnostics()
            serial_started = time.monotonic()
            try:
                words = self._transport.read_holding_registers(
                    register_address, quantity)
            except Exception as exc:
                failure_at = time.monotonic()
                serial_call_ms = (failure_at - serial_started) * 1000.0
                diagnostics = self._transport.diagnostics()
                category, message, raw_hex, code = \
                    self._map_transport_exception(exc)
                quarantined = isinstance(exc, TransportCancelledError) or \
                    diagnostics.get("quarantined", False)
                if quarantined:
                    self._transport.disconnect()
                    self._transport = None
                    self._recovery_until = failure_at + max(
                        self.config.effective_min_gap_s,
                        self.config.recovery_window_s, RECOVERY_WINDOW_S)
                with self._state_lock:
                    self.statistics["failed"] += 1
                    self._last_failure_category = category
                    self._last_failure_message = message
                    self._last_failure_at = failure_at
                timing = self._timing_base(
                    serial_call_ms=serial_call_ms,
                    channel_wait_ms=channel_wait_ms,
                    processing_ms=(failure_at - processing_started) * 1000.0,
                    diagnostics=diagnostics)
                remaining = max(0.0, self._recovery_until - failure_at) * 1000.0 \
                    if quarantined else None
                return self._failure(
                    category, message, timing=timing,
                    raw_bytes_hex=raw_hex, modbus_exception_code=code,
                    quarantined=quarantined,
                    recovery_remaining_ms=remaining)
            completed = time.monotonic()
            serial_call_ms = (completed - serial_started) * 1000.0
            diagnostics = self._transport.diagnostics()
            with self._state_lock:
                self.statistics["successful"] += 1
                self._last_success_at = completed
                self._last_failure_category = None
                self._last_failure_message = None
                self._recovery_until = 0.0
            return {
                "request_status": "success",
                "communication_outcome": "success",
                "raw_words": list(words),
                "timing": self._timing_base(
                    serial_call_ms=serial_call_ms,
                    channel_wait_ms=channel_wait_ms,
                    processing_ms=(completed - processing_started) * 1000.0,
                    diagnostics=diagnostics),
                "serial_parameters": self.config.serial_parameters(),
            }
        finally:
            self._lock.release()

    def _rule_for(self, register_address: int, width: int):
        for rule in self._write_rules:
            if rule.register_address == register_address and rule.width == width:
                return rule
        return None

    def _validate_command_request(self, *, slave_id: int, register_address: int,
                                  width: int, function_code: int | None = None,
                                  words=None, credential_mode: str | None = None):
        if not self._write_rules:
            return "command_not_configured", "Command channel is not configured"
        if slave_id != self.config.slave_id or slave_id != 1:
            return "slave_not_allowed", "Command slave is not authorized"
        rule = self._rule_for(register_address, width)
        if rule is None:
            return "register_not_allowed", "Command register/width is outside the exact allowlist"
        if credential_mode is not None:
            is_selector = rule.kind == "pcu_selector"
            if credential_mode in ("commissioning_control",
                                   "pcu_telemetry_control"):
                allowed = is_selector
            elif credential_mode in ("manual_control", "autonomous_control"):
                allowed = not is_selector
            else:
                allowed = False
            if not allowed:
                return ("command_credential_scope_mismatch",
                        "Command rule is not authorized for this credential scope")
        if function_code is not None:
            if function_code != rule.function_code or function_code != 16:
                return "function_not_allowed", "Only reviewed FC16 is permitted"
            if not isinstance(words, (list, tuple)) or len(words) != width:
                return "invalid_request", "FC16 words must match exact width"
            if not rule.validate_words(words):
                if rule.kind == "passive_schedule":
                    return "value_not_allowed", (
                        "FC16 six-word passive schedule is outside the exact "
                        f"authorized bounds/order for 0x{register_address:04X}")
                if rule.kind == "passive_schedule_extended":
                    return "value_not_allowed", (
                        "FC16 ten-word extended passive schedule is outside the "
                        f"exact authorized bounds/order for 0x{register_address:04X}")
                if rule.kind == "remote_power_block":
                    return "value_not_allowed", (
                        "FC16 five-word remote power block is outside the exact "
                        f"authorized flags/field bounds for 0x{register_address:04X}")
                if rule.kind == "peak_shaving_thresholds":
                    return "value_not_allowed", (
                        "FC16 four-word Peak Shaving thresholds block is outside "
                        f"the exact authorized bounds for 0x{register_address:04X}")
                return "value_not_allowed", (
                    f"FC16 value is outside the exact "
                    f"{set(rule.allowed_values)} allowlist for "
                    f"0x{register_address:04X}")
        return None

    def _command_lock(self, started: float):
        wait_started = time.monotonic()
        if self.channel_wait_timeout_s <= 0:
            acquired = self._lock.acquire(blocking=False)
        else:
            acquired = self._lock.acquire(timeout=self.channel_wait_timeout_s)
        wait_ms = (time.monotonic() - wait_started) * 1000.0
        if not acquired:
            return None, wait_ms
        return True, wait_ms

    def _command_common_failure(self, started: float, wait_ms: float,
                                *, operation: str):
        with self._state_lock:
            if self._closed:
                return self._command_failure(
                    "gateway_unavailable", "Gateway channel is shutting down",
                    timing=self._timing_base(
                        channel_wait_ms=wait_ms,
                        processing_ms=(time.monotonic() - started) * 1000.0))
            now = time.monotonic()
            if now < self._recovery_until:
                self.statistics["recovery_rejections"] += 1
                remaining_ms = (self._recovery_until - now) * 1000.0
                return self._command_failure(
                    "gateway_busy",
                    "Serial channel is quarantined for conservative recovery; "
                    "no command request was transmitted",
                    timing=self._timing_base(
                        channel_wait_ms=wait_ms,
                        processing_ms=(now - started) * 1000.0),
                    quarantined=True, recovery_remaining_ms=remaining_ms)
        return None

    def _quarantine_after_command_failure(self, exc: BaseException,
                                          failure_at: float) -> bool:
        diagnostics = self._transport.diagnostics() if self._transport else {}
        quarantined = (not isinstance(exc, TransportModbusExceptionError) or
                       isinstance(exc, TransportCancelledError) or
                       diagnostics.get("quarantined", False))
        if quarantined and self._transport is not None:
            try:
                self._transport.disconnect()
            except Exception:
                pass
            self._transport = None
            self._recovery_until = failure_at + max(
                self.config.effective_min_gap_s,
                self.config.recovery_window_s, RECOVERY_WINDOW_S)
        return quarantined

    @staticmethod
    def _ownership_rejection(validator):
        if not callable(validator):
            return None
        try:
            rejected = validator()
        except Exception as exc:  # noqa: BLE001 - fail closed
            return ("command_ownership_invalid",
                    f"Command ownership validation failed: {type(exc).__name__}")
        if rejected is None:
            return None
        if isinstance(rejected, tuple) and rejected:
            category = str(rejected[0] or "command_ownership_invalid")
            message = (str(rejected[1]) if len(rejected) > 1 and rejected[1]
                       else "Command ownership validation rejected the request")
            return category, message
        return ("command_ownership_invalid",
                "Command ownership validation rejected the request")

    def execute_command_readback(self, *, slave_id: int,
                                 register_address: int, quantity: int,
                                 ownership_validator=None,
                                 credential_mode: str | None = None) -> dict:
        started = time.monotonic()
        invalid = self._validate_command_request(
            slave_id=slave_id, register_address=register_address, width=quantity,
            credential_mode=credential_mode)
        if invalid is not None:
            category, message = invalid
            return self._command_failure(
                category, message,
                timing=self._timing_base(
                    processing_ms=(time.monotonic() - started) * 1000.0))
        acquired, wait_ms = self._command_lock(started)
        if not acquired:
            with self._state_lock:
                self.statistics["busy_rejections"] += 1
            return self._command_failure(
                "gateway_busy", "Serial channel has an active transaction",
                timing=self._timing_base(
                    channel_wait_ms=wait_ms,
                    processing_ms=(time.monotonic() - started) * 1000.0))
        try:
            common = self._command_common_failure(started, wait_ms, operation="readback")
            if common is not None:
                return common
            try:
                if self._transport is None:
                    self._transport = self._new_transport()
                # Ownership is validated immediately before physical dispatch,
                # under the exclusive channel lock.
                rejected = self._ownership_rejection(ownership_validator)
                if rejected is not None:
                    category, message = rejected
                    with self._state_lock:
                        self.statistics["command_ownership_rejections"] += 1
                    return self._command_failure(
                        category, message,
                        timing=self._timing_base(
                            channel_wait_ms=wait_ms,
                            processing_ms=(time.monotonic() - started) * 1000.0))
                with self._state_lock:
                    self.statistics["command_readback_requests"] += 1
                serial_started = time.monotonic()
                words = self._transport.read_holding_registers(register_address, quantity)
            except Exception as exc:
                failure_at = time.monotonic()
                diagnostics = (self._transport.diagnostics()
                               if self._transport is not None else {})
                category, message, raw_hex, code = self._map_transport_exception(exc)
                quarantined = self._quarantine_after_command_failure(exc, failure_at)
                with self._state_lock:
                    self.statistics["command_readback_failed"] += 1
                    self._last_failure_category = category
                    self._last_failure_message = message
                remaining = max(0.0, self._recovery_until - failure_at) * 1000.0 \
                    if quarantined else None
                return self._command_failure(
                    category, message,
                    timing=self._timing_base(
                        channel_wait_ms=wait_ms,
                        processing_ms=(failure_at - started) * 1000.0,
                        diagnostics=diagnostics),
                    serial_transmission=True, outcome="readback_failed",
                    outcome_unknown=quarantined, raw_bytes_hex=raw_hex,
                    modbus_exception_code=code, quarantined=quarantined,
                    recovery_remaining_ms=remaining)
            completed = time.monotonic()
            diagnostics = self._transport.diagnostics()
            with self._state_lock:
                self.statistics["command_readback_successful"] += 1
                self._last_success_at = completed
                self._recovery_until = 0.0
            return {
                "request_status": "success",
                "communication_outcome": "success",
                "raw_words": list(words),
                "serial_transmission": True,
                "physical_transmission": False,
                "timing": self._timing_base(
                    serial_call_ms=(completed - serial_started) * 1000.0,
                    channel_wait_ms=wait_ms,
                    processing_ms=(completed - started) * 1000.0,
                    diagnostics=diagnostics),
                "serial_parameters": self.config.serial_parameters(),
            }
        finally:
            self._lock.release()

    def execute_command_write(self, *, slave_id: int, register_address: int,
                              function_code: int, words: list[int],
                              readback_address: int,
                              readback_quantity: int = 1,
                              ownership_validator=None,
                              credential_mode: str | None = None) -> dict:
        started = time.monotonic()
        invalid = self._validate_command_request(
            slave_id=slave_id, register_address=register_address,
            width=len(words) if isinstance(words, (list, tuple)) else -1,
            function_code=function_code, words=words,
            credential_mode=credential_mode)
        if invalid is not None:
            category, message = invalid
            return self._command_failure(
                category, message,
                timing=self._timing_base(
                    processing_ms=(time.monotonic() - started) * 1000.0))
        # Readback is the same exact command register; no arbitrary read address.
        invalid_readback = self._validate_command_request(
            slave_id=slave_id, register_address=readback_address,
            width=readback_quantity, credential_mode=credential_mode)
        if invalid_readback is not None:
            category, message = invalid_readback
            return self._command_failure(
                category, message,
                timing=self._timing_base(
                    processing_ms=(time.monotonic() - started) * 1000.0))
        acquired, wait_ms = self._command_lock(started)
        if not acquired:
            with self._state_lock:
                self.statistics["busy_rejections"] += 1
            return self._command_failure(
                "gateway_busy", "Serial channel has an active transaction",
                timing=self._timing_base(
                    channel_wait_ms=wait_ms,
                    processing_ms=(time.monotonic() - started) * 1000.0))
        try:
            common = self._command_common_failure(started, wait_ms, operation="write")
            if common is not None:
                return common
            serial_started = time.monotonic()
            try:
                if self._transport is None:
                    self._transport = self._new_transport()
                # Authoritative ownership validation immediately before the
                # physical FC16 dispatch, while holding the channel lock.
                rejected = self._ownership_rejection(ownership_validator)
                if rejected is not None:
                    category, message = rejected
                    with self._state_lock:
                        self.statistics["command_ownership_rejections"] += 1
                    return self._command_failure(
                        category, message,
                        timing=self._timing_base(
                            channel_wait_ms=wait_ms,
                            processing_ms=(time.monotonic() - started) * 1000.0))
                with self._state_lock:
                    self.statistics["command_write_requests"] += 1
                serial_started = time.monotonic()
                write_result = self._transport.write_multiple_registers(
                    register_address, list(words))
            except Exception as exc:
                failure_at = time.monotonic()
                diagnostics = (self._transport.diagnostics()
                               if self._transport is not None else {})
                category, message, raw_hex, code = self._map_transport_exception(exc)
                serial_attempted = bool(getattr(exc, "serial_write_attempted", False))
                raw_request_hex = getattr(exc, "raw_request_hex", None)
                raw_response_hex = getattr(exc, "raw_response_hex", None)
                if raw_response_hex is None and isinstance(
                        getattr(exc, "raw_bytes", None), (bytes, bytearray)):
                    raw_response_hex = bytes(exc.raw_bytes).hex(" ").upper()
                quarantined = self._quarantine_after_command_failure(exc, failure_at)
                modbus_exception = isinstance(exc, TransportModbusExceptionError)
                if modbus_exception:
                    outcome = "modbus_exception"
                    outcome_unknown = False
                elif serial_attempted:
                    outcome = "unknown_execution_outcome"
                    outcome_unknown = True
                else:
                    outcome = "not_transmitted"
                    outcome_unknown = False
                with self._state_lock:
                    self.statistics["command_write_failed"] += 1
                    self._last_failure_category = category
                    self._last_failure_message = message
                    self._last_failure_at = failure_at
                remaining = max(0.0, self._recovery_until - failure_at) * 1000.0 \
                    if quarantined else None
                return self._command_failure(
                    category, message,
                    timing=self._timing_base(
                        serial_call_ms=(failure_at - serial_started) * 1000.0,
                        channel_wait_ms=wait_ms,
                        processing_ms=(failure_at - started) * 1000.0,
                        diagnostics=diagnostics),
                    physical_transmission=serial_attempted,
                    serial_transmission=serial_attempted,
                    outcome=outcome, outcome_unknown=outcome_unknown,
                    raw_request_hex=raw_request_hex,
                    raw_response_hex=raw_response_hex,
                    raw_bytes_hex=raw_hex,
                    modbus_exception_code=code, quarantined=quarantined,
                    recovery_remaining_ms=remaining)
            write_at = time.monotonic()
            try:
                write_diag = self._transport.diagnostics()
            except Exception as exc:
                with self._state_lock:
                    self.statistics["command_readback_failed"] += 1
                    self._last_failure_category = "gateway_internal_error"
                    self._last_failure_message = (
                        f"Write acknowledged but post-write diagnostics failed: "
                        f"{type(exc).__name__}: {exc}")
                return self._command_failure(
                    "gateway_internal_error",
                    f"Write acknowledged but post-write diagnostics failed: "
                    f"{type(exc).__name__}: {exc}",
                    timing=self._timing_base(
                        serial_call_ms=(time.monotonic() - serial_started) * 1000.0,
                        channel_wait_ms=wait_ms,
                        processing_ms=(time.monotonic() - started) * 1000.0),
                    physical_transmission=True, serial_transmission=True,
                    write_acknowledged=True, outcome="readback_failed",
                    outcome_unknown=True,
                    raw_request_hex=write_result.get("raw_request_hex"),
                    raw_response_hex=write_result.get("raw_response_hex"),
                    quarantined=True)
            with self._state_lock:
                self.statistics["command_write_acknowledged"] += 1
            # Immediate exact-register readback under the same channel lock.
            try:
                readback_words = self._transport.read_holding_registers(
                    readback_address, readback_quantity)
            except Exception as exc:
                failure_at = time.monotonic()
                diagnostics = (self._transport.diagnostics()
                               if self._transport is not None else {})
                category, message, raw_hex, code = self._map_transport_exception(exc)
                self._quarantine_after_command_failure(exc, failure_at)
                with self._state_lock:
                    self.statistics["command_readback_failed"] += 1
                    self._last_failure_category = category
                    self._last_failure_message = message
                    self._last_failure_at = failure_at
                return self._command_failure(
                    category, f"Write acknowledged but readback failed: {message}",
                    timing=self._timing_base(
                        serial_call_ms=(failure_at - started) * 1000.0,
                        channel_wait_ms=wait_ms,
                        processing_ms=(failure_at - started) * 1000.0,
                        diagnostics=diagnostics),
                    physical_transmission=True, serial_transmission=True,
                    write_acknowledged=True, outcome="readback_failed",
                    outcome_unknown=True,
                    raw_request_hex=write_result.get("raw_request_hex"),
                    raw_response_hex=write_result.get("raw_response_hex"),
                    raw_bytes_hex=raw_hex, modbus_exception_code=code,
                    quarantined=True)
            completed = time.monotonic()
            try:
                diagnostics = self._transport.diagnostics()
            except Exception as exc:
                with self._state_lock:
                    self.statistics["command_readback_failed"] += 1
                    self._last_failure_category = "gateway_internal_error"
                    self._last_failure_message = (
                        f"Write and readback acknowledged but diagnostics "
                        f"failed: {type(exc).__name__}: {exc}")
                return self._command_failure(
                    "gateway_internal_error",
                    f"Write and readback acknowledged but diagnostics failed: "
                    f"{type(exc).__name__}: {exc}",
                    timing=self._timing_base(
                        serial_call_ms=(time.monotonic() - serial_started) * 1000.0,
                        channel_wait_ms=wait_ms,
                        processing_ms=(time.monotonic() - started) * 1000.0),
                    physical_transmission=True, serial_transmission=True,
                    write_acknowledged=True, outcome="readback_failed",
                    outcome_unknown=True,
                    raw_request_hex=write_result.get("raw_request_hex"),
                    raw_response_hex=write_result.get("raw_response_hex"),
                    quarantined=True)
            with self._state_lock:
                self.statistics["command_readback_successful"] += 1
                self._last_success_at = completed
                self._last_failure_category = None
                self._last_failure_message = None
                self._recovery_until = 0.0
            timing = self._timing_base(
                serial_call_ms=(completed - serial_started) * 1000.0,
                channel_wait_ms=wait_ms,
                processing_ms=(completed - started) * 1000.0,
                diagnostics=diagnostics)
            timing.update({
                "write_transmission_ack_ms": round(
                    (write_at - serial_started) * 1000.0, 3),
                "readback_verified_ms": round(
                    (completed - write_at) * 1000.0, 3),
            })
            return {
                "request_status": "success",
                "communication_outcome": "success",
                "outcome": "write_acknowledged_readback_verified",
                "outcome_unknown": False,
                "write_acknowledged": True,
                "applied": True,
                "function_code": 16,
                "register_address": register_address,
                "quantity": len(words),
                "words": list(words),
                "raw_request_hex": write_result.get("raw_request_hex"),
                "raw_response_hex": write_result.get("raw_response_hex"),
                "readback_address": readback_address,
                "readback_quantity": readback_quantity,
                "readback_raw_words": list(readback_words),
                "readback_match": list(readback_words) == list(words),
                "physical_transmission": True,
                "serial_transmission": True,
                "timing": timing,
                "serial_parameters": self.config.serial_parameters(),
            }
        finally:
            self._lock.release()

    def cancel_current(self) -> None:
        transport = self._transport
        if transport is not None:
            transport.cancel()

    def close(self, *, timeout_s: float | None = None) -> None:
        with self._state_lock:
            self._closed = True
        timeout = 6.0 if timeout_s is None else max(0.0, float(timeout_s))
        acquired = self._lock.acquire(timeout=timeout)
        if not acquired:
            self.cancel_current()
            acquired = self._lock.acquire(timeout=max(0.1, timeout))
        if not acquired:
            # Ownership is deliberately not released while an operation could
            # still be executing; report this only via diagnostics state.
            with self._state_lock:
                self._last_failure_message = (
                    "Gateway shutdown timed out waiting for in-flight operation")
            return
        try:
            if self._transport is not None:
                self._transport.disconnect()
                self._transport = None
        finally:
            self._lock.release()

    def status_snapshot(self) -> dict:
        with self._state_lock:
            stats = dict(self.statistics)
            transport = self._transport
            busy = self._lock.locked()
            recover_remaining = max(0.0, self._recovery_until - time.monotonic()) * 1000.0
            snapshot = {
                "channel": self.config.id,
                "serial_parameters": self.config.serial_parameters(),
                "authorized_slave_ids": list(self.config.slave_ids),
                "allowlist_interval_count": len(self.config.allowlist),
                "command_write_rule": (
                    {"register_address": self._write_rule.register_address,
                     "width": self._write_rule.width,
                     "function_code": self._write_rule.function_code,
                     "allowed_values": list(self._write_rule.allowed_values)}
                    if self._write_rule is not None else None),
                "command_write_rules": [
                    rule.to_public_dict() for rule in self._write_rules],
                "command_write_rule_count": len(self._write_rules),
                "session_active": transport is not None,
                "busy": busy,
                "recovering": recover_remaining > 0,
                "recovery_remaining_ms": round(recover_remaining, 3),
                "quarantined": recover_remaining > 0,
                "last_failure_category": self._last_failure_category,
                "last_failure_message": self._last_failure_message,
                "last_failure_age_s": (
                    None if self._last_failure_at is None else
                    round(max(0.0, time.monotonic() - self._last_failure_at), 3)),
                "last_success_age_s": (
                    None if self._last_success_at is None else
                    round(max(0.0, time.monotonic() - self._last_success_at), 3)),
                "statistics": stats,
            }
        return snapshot


class GatewayChannelManager:
    def __init__(self, config, *, serial_factories: dict | None = None):
        self.config = config
        factories = serial_factories or {}
        command = getattr(config, "command", None)
        self.channels = {
            channel_id: GatewayChannel(
                channel, channel_wait_timeout_s=config.server.channel_wait_timeout_s,
                serial_factory=factories.get(channel_id),
                write_rules=(command.rules
                             if command is not None and command.channel == channel_id
                             else None))
            for channel_id, channel in config.channels.items()
        }
        self._closed = False

    def channel(self, channel_id: str) -> GatewayChannel | None:
        return self.channels.get(channel_id)

    def execute(self, *, channel_id: str, slave_id: int,
                register_address: int, quantity: int) -> dict:
        if self._closed:
            raise GatewayChannelManagerClosed("Gateway channel manager is closed")
        channel = self.channels.get(channel_id)
        if channel is None:
            raise KeyError(channel_id)
        return channel.execute(slave_id=slave_id,
                               register_address=register_address,
                               quantity=quantity)

    def execute_command_readback(self, *, channel_id: str, slave_id: int,
                                 register_address: int, quantity: int,
                                 ownership_validator=None,
                                 credential_mode: str | None = None) -> dict:
        if self._closed:
            raise GatewayChannelManagerClosed("Gateway channel manager is closed")
        channel = self.channels.get(channel_id)
        if channel is None:
            raise KeyError(channel_id)
        return channel.execute_command_readback(
            slave_id=slave_id, register_address=register_address,
            quantity=quantity, ownership_validator=ownership_validator,
            credential_mode=credential_mode)

    def execute_command_write(self, *, channel_id: str, slave_id: int,
                              register_address: int, function_code: int,
                              words: list[int], readback_address: int,
                              readback_quantity: int = 1,
                              ownership_validator=None,
                              credential_mode: str | None = None) -> dict:
        if self._closed:
            raise GatewayChannelManagerClosed("Gateway channel manager is closed")
        channel = self.channels.get(channel_id)
        if channel is None:
            raise KeyError(channel_id)
        return channel.execute_command_write(
            slave_id=slave_id, register_address=register_address,
            function_code=function_code, words=words,
            readback_address=readback_address,
            readback_quantity=readback_quantity,
            ownership_validator=ownership_validator,
            credential_mode=credential_mode)

    def status(self) -> list[dict]:
        return [channel.status_snapshot() for channel in self.channels.values()]

    def close(self, *, timeout_s: float | None = None) -> None:
        self._closed = True
        for channel in self.channels.values():
            channel.close(timeout_s=timeout_s)
