"""Serial channel ownership and request execution for the ARI gateway.

The gateway owns one ModbusRtuTransport session per configured serial channel,
reuses its FC03/CRC/timing/quarantine implementation directly, and never
retries a failed physical register request.
"""
from __future__ import annotations

import threading
import time

from ..transport.errors import TransportCancelledError, TransportError
from ..transport.modbus_rtu import (ModbusRtuTransport, RECOVERY_WINDOW_S,
                                    reset_channel_timing_for_tests)
from ..transport.errors import classify_transport_exception
from .config import GatewayChannelConfig


class GatewayChannelManagerClosed(RuntimeError):
    pass


class GatewayChannel:
    def __init__(self, config: GatewayChannelConfig, *,
                 channel_wait_timeout_s: float = 0.0,
                 serial_factory=None):
        self.config = config
        self.channel_wait_timeout_s = float(channel_wait_timeout_s)
        self._serial_factory = serial_factory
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
                    self._transport = ModbusRtuTransport(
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
                        serial_factory=self._serial_factory)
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
        self.channels = {
            channel_id: GatewayChannel(
                channel, channel_wait_timeout_s=config.server.channel_wait_timeout_s,
                serial_factory=factories.get(channel_id))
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

    def status(self) -> list[dict]:
        return [channel.status_snapshot() for channel in self.channels.values()]

    def close(self, *, timeout_s: float | None = None) -> None:
        self._closed = True
        for channel in self.channels.values():
            channel.close(timeout_s=timeout_s)
