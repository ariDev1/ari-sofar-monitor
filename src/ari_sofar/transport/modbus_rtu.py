"""Native read-only Modbus RTU transport (function code 03 only).

The transport owns one point-to-point serial channel. It emits only reviewed
FC03 read requests, enforces the experimental minimum inter-request gap at the
transport boundary, validates complete frames and never retries a request.
pyserial is an optional dependency and is imported only when a session opens.

Timing enforced here is host-observed monotonic timing. It is deliberately
distinct from actual electrical wire timing and from the inverter's internal
response latency.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import errno
import fcntl
import hashlib
import math
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
from typing import Any

from .base import RegisterTransport
from .channel import canonical_serial_path
from .errors import (
    TransportCancelledError,
    TransportConfigurationError,
    TransportConnectionError,
    TransportConnectionLostError,
    TransportDependencyError,
    TransportDeviceUnavailableError,
    TransportInvalidResponseError,
    TransportModbusExceptionError,
    TransportOwnershipError,
    TransportProtocolError,
    TransportSerialPermissionError,
    TransportError,
    TransportTimeoutError,
)

FUNCTION_READ_HOLDING_REGISTERS = 0x03
FUNCTION_READ_HOLDING_EXCEPTION = 0x83
FUNCTION_WRITE_SINGLE_REGISTER = 0x06
FUNCTION_WRITE_SINGLE_EXCEPTION = 0x86
FUNCTION_WRITE_MULTIPLE_REGISTERS = 0x10
FUNCTION_WRITE_MULTIPLE_EXCEPTION = 0x90
MAX_WRITE_QUANTITY = 123
MIN_SLAVE_ID = 1
MAX_SLAVE_ID = 247
MAX_REGISTER_ADDRESS = 0xFFFF
MAX_READ_QUANTITY = 125
MIN_RTU_GAP_MS = 20.0
# Conservative recovery window after a failed/quarantined transaction.  The
# commissioning 100 ms late-byte observation window is diagnostic evidence,
# not proof that no later response can arrive; see docs/modbus-rtu.md.
RECOVERY_WINDOW_S = 0.1
READ_SLICE_S = 0.05
MAX_TRAILING_BYTES = 1024

EXCEPTION_NAMES = {
    0x01: "illegal function",
    0x02: "illegal data address",
    0x03: "illegal data value",
    0x04: "server device failure",
    0x05: "acknowledge",
    0x06: "server device busy",
    0x08: "memory parity error",
    0x0A: "gateway path unavailable",
    0x0B: "gateway target device failed to respond",
}


def crc16_modbus(data: bytes) -> int:
    """Modbus CRC-16: initial 0xFFFF, reflected polynomial 0xA001."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def crc16(data: bytes) -> int:
    return crc16_modbus(data)


def crc_bytes(data: bytes) -> bytes:
    """CRC bytes in standard Modbus wire order (low byte first)."""
    return crc16_modbus(data).to_bytes(2, "little")


def _annotate(exc: Exception, raw: bytes) -> Exception:
    exc.raw_bytes = bytes(raw)
    exc.raw_hex = bytes(raw).hex(" ").upper()
    return exc


def validate_rtu_parameters(*, address: str, slave_id: int, serial_baud: int,
                            serial_bytesize: int, serial_parity: str,
                            serial_stopbits,
                            serial_timeout_s: float,
                            serial_min_gap_ms: float,
                            serial_xonxoff: bool = False,
                            serial_rtscts: bool = False,
                            serial_dsrdtr: bool = False,
                            require_address: bool = True) -> None:
    """Validate static RTU configuration without touching a serial device."""
    if not isinstance(address, str):
        raise TransportConfigurationError("address must be a string")
    if not address.strip():
        if require_address:
            raise TransportConfigurationError(
                "address must be a non-empty serial device path")
    elif (address == "SET_LOCALLY" or not address.startswith("/")
            or "://" in address):
        raise TransportConfigurationError(
            "modbus_rtu address must be an absolute serial device path "
            "(for example /dev/serial/by-id/...); network addresses and "
            "placeholder values are not reinterpreted as serial paths")
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
            not MIN_SLAVE_ID <= slave_id <= MAX_SLAVE_ID:
        raise TransportConfigurationError(
            "slave_id must be an integer 1..247 (broadcast address 0 is rejected)")
    if isinstance(serial_baud, bool) or not isinstance(serial_baud, int) or \
            not 300 <= serial_baud <= 4_000_000:
        raise TransportConfigurationError(
            "serial_baud must be an integer in 300..4000000")
    if isinstance(serial_bytesize, bool) or not isinstance(serial_bytesize, int) \
            or serial_bytesize not in (5, 6, 7, 8):
        raise TransportConfigurationError("serial_bytesize must be 5, 6, 7 or 8")
    if not isinstance(serial_parity, str) or serial_parity not in ("N", "E", "O", "M", "S"):
        raise TransportConfigurationError(
            "serial_parity must be one of N, E, O, M or S")
    if isinstance(serial_stopbits, bool) or not isinstance(serial_stopbits, (int, float)) \
            or not math.isfinite(serial_stopbits) \
            or serial_stopbits not in (1, 1.5, 2):
        raise TransportConfigurationError("serial_stopbits must be 1, 1.5 or 2")
    if isinstance(serial_timeout_s, bool) or \
            not isinstance(serial_timeout_s, (int, float)) or \
            not math.isfinite(serial_timeout_s) or serial_timeout_s <= 0:
        raise TransportConfigurationError(
            "serial_timeout_s must be a positive finite number")
    if isinstance(serial_min_gap_ms, bool) or \
            not isinstance(serial_min_gap_ms, (int, float)) or \
            not math.isfinite(serial_min_gap_ms) or \
            serial_min_gap_ms < MIN_RTU_GAP_MS:
        raise TransportConfigurationError(
            f"serial_min_gap_ms must be at least {MIN_RTU_GAP_MS:g} ms for "
            "the SOFAR RTU profile")
    for name, value in (("serial_xonxoff", serial_xonxoff),
                        ("serial_rtscts", serial_rtscts),
                        ("serial_dsrdtr", serial_dsrdtr)):
        if not isinstance(value, bool):
            raise TransportConfigurationError(f"{name} must be a boolean")
        if value:
            raise TransportConfigurationError(
                f"{name} flow control is not supported by the verified "
                "SOFAR RTU profile")


def build_fc03_request(register_addr: int, quantity: int,
                       slave_id: int = 1) -> bytes:
    """Construct one FC03 request frame with low-byte-first CRC."""
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
            not MIN_SLAVE_ID <= slave_id <= MAX_SLAVE_ID:
        raise TransportConfigurationError(
            "slave_id must be an integer 1..247 (broadcast address 0 is rejected)")
    if isinstance(register_addr, bool) or not isinstance(register_addr, int) or \
            not 0 <= register_addr <= MAX_REGISTER_ADDRESS:
        raise TransportConfigurationError(
            "register address must be an integer 0..65535")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or \
            not 1 <= quantity <= MAX_READ_QUANTITY:
        raise TransportConfigurationError(
            "register quantity must be an integer 1..125")
    if register_addr + quantity > MAX_REGISTER_ADDRESS + 1:
        raise TransportConfigurationError(
            "register address plus quantity exceeds the 16-bit register space")
    body = bytes((slave_id, FUNCTION_READ_HOLDING_REGISTERS)) + \
        register_addr.to_bytes(2, "big") + quantity.to_bytes(2, "big")
    return body + crc_bytes(body)


def _validate_write_addr_qty(register_addr: int, quantity: int) -> None:
    if isinstance(register_addr, bool) or not isinstance(register_addr, int) or \
            not 0 <= register_addr <= MAX_REGISTER_ADDRESS:
        raise TransportConfigurationError(
            "register address must be an integer 0..65535")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or \
            not 1 <= quantity <= MAX_WRITE_QUANTITY:
        raise TransportConfigurationError(
            f"write register quantity must be an integer 1..{MAX_WRITE_QUANTITY}")
    if register_addr + quantity > MAX_REGISTER_ADDRESS + 1:
        raise TransportConfigurationError(
            "register address plus quantity exceeds the 16-bit register space")


def _validate_slave_id(slave_id: int) -> None:
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
            not MIN_SLAVE_ID <= slave_id <= MAX_SLAVE_ID:
        raise TransportConfigurationError(
            "slave_id must be an integer 1..247 (broadcast address 0 is rejected)")


def build_fc16_request(register_addr: int, words, slave_id: int = 1) -> bytes:
    """Construct one Modbus FC16 write-multiple-registers request frame."""
    _validate_slave_id(slave_id)
    if not isinstance(words, (list, tuple)):
        raise TransportConfigurationError("FC16 register words must be a list/tuple")
    _validate_write_addr_qty(register_addr, len(words))
    normalized = []
    for word in words:
        if isinstance(word, bool) or not isinstance(word, int) or \
                not 0 <= word <= 0xFFFF:
            raise TransportConfigurationError(
                "FC16 register words must be unsigned 16-bit integers")
        normalized.append(word)
    byte_count = 2 * len(normalized)
    body = (bytes((slave_id, FUNCTION_WRITE_MULTIPLE_REGISTERS)) +
            register_addr.to_bytes(2, "big") +
            len(normalized).to_bytes(2, "big") +
            bytes((byte_count,)) +
            b"".join(word.to_bytes(2, "big") for word in normalized))
    return body + crc_bytes(body)


def build_fc06_request(register_addr: int, value: int,
                       slave_id: int = 1) -> bytes:
    """Construct one Modbus FC06 write-single-register request frame."""
    _validate_slave_id(slave_id)
    _validate_write_addr_qty(register_addr, 1)
    if isinstance(value, bool) or not isinstance(value, int) or \
            not 0 <= value <= 0xFFFF:
        raise TransportConfigurationError(
            "FC06 register value must be an unsigned 16-bit integer")
    body = (bytes((slave_id, FUNCTION_WRITE_SINGLE_REGISTER)) +
            register_addr.to_bytes(2, "big") + value.to_bytes(2, "big"))
    return body + crc_bytes(body)


def _parse_exception_frame(raw: bytes, *, slave_id: int, function_code: int,
                           label: str) -> None:
    if raw[0] != slave_id:
        raise _annotate(TransportProtocolError(
            f"unexpected slave address {raw[0]}; expected {slave_id}"), raw)
    if len(raw) != 5:
        raise _annotate(TransportInvalidResponseError(
            f"invalid Modbus exception response length for {label}"), raw)
    expected_crc = crc16_modbus(raw[:-2])
    received_crc = int.from_bytes(raw[-2:], "little")
    if expected_crc != received_crc:
        raise _annotate(TransportProtocolError(
            f"Modbus RTU CRC mismatch: expected 0x{expected_crc:04X}, "
            f"received 0x{received_crc:04X}"), raw)
    code = raw[2]
    name = EXCEPTION_NAMES.get(code, "unknown exception")
    raise _annotate(TransportModbusExceptionError(
        f"Modbus exception response for FC{function_code:02X}: code 0x{code:02X} ({name})",
        exception_code=code), raw)


def parse_fc16_response(raw: bytes, *, slave_id: int, register_addr: int,
                        quantity: int) -> dict:
    """Validate one complete FC16 response; return echoed target metadata."""
    raw = bytes(raw)
    _validate_slave_id(slave_id)
    _validate_write_addr_qty(register_addr, quantity)
    if len(raw) < 2:
        raise _annotate(TransportInvalidResponseError(
            f"incomplete Modbus RTU response: {len(raw)} byte(s)"), raw)
    if raw[0] != slave_id:
        raise _annotate(TransportProtocolError(
            f"unexpected slave address {raw[0]}; expected {slave_id}"), raw)
    function = raw[1]
    if function == FUNCTION_WRITE_MULTIPLE_EXCEPTION:
        _parse_exception_frame(raw, slave_id=slave_id,
                               function_code=FUNCTION_WRITE_MULTIPLE_REGISTERS,
                               label="FC16")
    if function != FUNCTION_WRITE_MULTIPLE_REGISTERS:
        raise _annotate(TransportProtocolError(
            f"unexpected function code 0x{function:02X}; expected 0x10 or 0x90"),
            raw)
    if len(raw) < 8:
        raise _annotate(TransportInvalidResponseError(
            f"truncated FC16 response: received {len(raw)} of 8 expected bytes"),
            raw)
    if len(raw) > 8:
        raise _annotate(TransportInvalidResponseError(
            f"unexpected trailing bytes after FC16 response: received "
            f"{len(raw)} bytes, expected 8"), raw)
    expected_crc = crc16_modbus(raw[:-2])
    received_crc = int.from_bytes(raw[-2:], "little")
    if expected_crc != received_crc:
        raise _annotate(TransportProtocolError(
            f"Modbus RTU CRC mismatch: expected 0x{expected_crc:04X}, "
            f"received 0x{received_crc:04X}"), raw)
    echoed_addr = int.from_bytes(raw[2:4], "big")
    echoed_qty = int.from_bytes(raw[4:6], "big")
    if echoed_addr != register_addr or echoed_qty != quantity:
        raise _annotate(TransportInvalidResponseError(
            f"FC16 response echo mismatch: address 0x{echoed_addr:04X}/"
            f"{echoed_qty} != requested 0x{register_addr:04X}/{quantity}"), raw)
    return {
        "slave_id": slave_id, "function_code": FUNCTION_WRITE_MULTIPLE_REGISTERS,
        "register_address": echoed_addr, "quantity": echoed_qty,
        "raw_bytes": raw, "raw_hex": raw.hex(" ").upper(),
    }


def parse_fc06_response(raw: bytes, *, slave_id: int, register_addr: int,
                        value: int) -> dict:
    """Validate one complete FC06 response; return echoed target metadata."""
    raw = bytes(raw)
    _validate_slave_id(slave_id)
    _validate_write_addr_qty(register_addr, 1)
    if isinstance(value, bool) or not isinstance(value, int) or             not 0 <= value <= 0xFFFF:
        raise TransportConfigurationError(
            "FC06 register value must be an unsigned 16-bit integer")
    if len(raw) < 2:
        raise _annotate(TransportInvalidResponseError(
            f"incomplete Modbus RTU response: {len(raw)} byte(s)"), raw)
    if raw[0] != slave_id:
        raise _annotate(TransportProtocolError(
            f"unexpected slave address {raw[0]}; expected {slave_id}"), raw)
    function = raw[1]
    if function == FUNCTION_WRITE_SINGLE_EXCEPTION:
        _parse_exception_frame(raw, slave_id=slave_id,
                               function_code=FUNCTION_WRITE_SINGLE_REGISTER,
                               label="FC06")
    if function != FUNCTION_WRITE_SINGLE_REGISTER:
        raise _annotate(TransportProtocolError(
            f"unexpected function code 0x{function:02X}; expected 0x06 or 0x86"),
            raw)
    if len(raw) != 8:
        raise _annotate(TransportInvalidResponseError(
            f"invalid FC06 response length {len(raw)}; expected 8"), raw)
    expected_crc = crc16_modbus(raw[:-2])
    received_crc = int.from_bytes(raw[-2:], "little")
    if expected_crc != received_crc:
        raise _annotate(TransportProtocolError(
            f"Modbus RTU CRC mismatch: expected 0x{expected_crc:04X}, "
            f"received 0x{received_crc:04X}"), raw)
    echoed_addr = int.from_bytes(raw[2:4], "big")
    echoed_value = int.from_bytes(raw[4:6], "big")
    if echoed_addr != register_addr or echoed_value != value:
        raise _annotate(TransportInvalidResponseError(
            f"FC06 response echo mismatch: address 0x{echoed_addr:04X} "
            f"value 0x{echoed_value:04X} != requested 0x{register_addr:04X} "
            f"value 0x{value:04X}"), raw)
    return {
        "slave_id": slave_id, "function_code": FUNCTION_WRITE_SINGLE_REGISTER,
        "register_address": echoed_addr, "value": echoed_value,
        "raw_bytes": raw, "raw_hex": raw.hex(" ").upper(),
    }


def parse_fc03_response(raw: bytes, *, slave_id: int, quantity: int) -> list[int]:
    """Validate one complete FC03 response and return original unsigned words.

    No zero substitution or byte repair occurs.  Raised exceptions preserve
    the available raw response bytes in ``raw_bytes`` / ``raw_hex``.
    """
    raw = bytes(raw)
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
            not MIN_SLAVE_ID <= slave_id <= MAX_SLAVE_ID:
        raise TransportConfigurationError(
            "slave_id must be an integer 1..247 (broadcast address 0 is rejected)")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or \
            not 1 <= quantity <= MAX_READ_QUANTITY:
        raise TransportConfigurationError(
            "register quantity must be an integer 1..125")
    try:
        if len(raw) < 2:
            raise _annotate(TransportInvalidResponseError(
                f"incomplete Modbus RTU response: {len(raw)} byte(s)"), raw)
        if raw[0] != slave_id:
            raise _annotate(TransportProtocolError(
                f"unexpected slave address {raw[0]}; expected {slave_id}"), raw)
        function = raw[1]
        if function == FUNCTION_READ_HOLDING_EXCEPTION:
            if len(raw) < 5:
                raise _annotate(TransportInvalidResponseError(
                    "incomplete Modbus exception response"), raw)
            if len(raw) > 5:
                raise _annotate(TransportInvalidResponseError(
                    "unexpected trailing bytes after Modbus exception response"), raw)
            expected_crc = crc16_modbus(raw[:-2])
            received_crc = int.from_bytes(raw[-2:], "little")
            if expected_crc != received_crc:
                raise _annotate(TransportProtocolError(
                    f"Modbus RTU CRC mismatch: expected 0x{expected_crc:04X}, "
                    f"received 0x{received_crc:04X}"), raw)
            code = raw[2]
            name = EXCEPTION_NAMES.get(code, "unknown exception")
            raise _annotate(TransportModbusExceptionError(
                f"Modbus exception response for FC03: code 0x{code:02X} ({name})",
                exception_code=code), raw)
        if function != FUNCTION_READ_HOLDING_REGISTERS:
            raise _annotate(TransportProtocolError(
                f"unexpected function code 0x{function:02X}; expected 0x03 or 0x83"),
                raw)
        if len(raw) < 3:
            raise _annotate(TransportInvalidResponseError(
                "incomplete FC03 response: missing byte count"), raw)
        byte_count = raw[2]
        expected_byte_count = quantity * 2
        if byte_count != expected_byte_count:
            raise _annotate(TransportInvalidResponseError(
                f"invalid FC03 byte count {byte_count}; expected "
                f"{expected_byte_count} for {quantity} register(s)"), raw)
        expected_length = 5 + byte_count
        if len(raw) < expected_length:
            raise _annotate(TransportInvalidResponseError(
                f"truncated FC03 response: received {len(raw)} of "
                f"{expected_length} expected bytes"), raw)
        if len(raw) > expected_length:
            raise _annotate(TransportInvalidResponseError(
                f"unexpected trailing bytes after FC03 response: received "
                f"{len(raw)} bytes, expected {expected_length}"), raw)
        expected_crc = crc16_modbus(raw[:-2])
        received_crc = int.from_bytes(raw[-2:], "little")
        if expected_crc != received_crc:
            raise _annotate(TransportProtocolError(
                f"Modbus RTU CRC mismatch: expected 0x{expected_crc:04X}, "
                f"received 0x{received_crc:04X}"), raw)
        data = raw[3:-2]
        return [int.from_bytes(data[offset:offset + 2], "big")
                for offset in range(0, len(data), 2)]
    except Exception as exc:
        if not hasattr(exc, "raw_bytes"):
            _annotate(exc, raw)
        raise


build_request = build_fc03_request
parse_response = parse_fc03_response


@dataclass
class _ChannelRuntime:
    last_completion: float | None = None
    last_failure: float | None = None


@dataclass
class _Diagnostics:
    transactions: int = 0
    successful_transactions: int = 0
    timeouts: int = 0
    crc_errors: int = 0
    protocol_errors: int = 0
    invalid_responses: int = 0
    modbus_exceptions: int = 0
    ownership_errors: int = 0
    connection_lost: int = 0
    cancelled: int = 0
    recovery_events: int = 0
    write_transactions: int = 0
    successful_writes: int = 0
    write_timeouts: int = 0
    write_crc_errors: int = 0
    write_protocol_errors: int = 0
    write_invalid_responses: int = 0
    write_modbus_exceptions: int = 0
    last_write_request_hex: str | None = None
    last_write_response_hex: str | None = None
    last_write_latency_ms: float | None = None
    observed_gaps_ms: deque = field(default_factory=lambda: deque(maxlen=32))
    last_host_observed_gap_ms: float | None = None
    last_response_latency_ms: float | None = None
    last_total_operation_ms: float | None = None
    last_error: str | None = None


_runtime_guard = threading.Lock()
_channel_runtimes: dict[str, _ChannelRuntime] = {}
_session_locks_guard = threading.Lock()
_session_locks: dict[str, threading.Lock] = {}


def reset_channel_timing_for_tests(path: str | None = None) -> None:
    """Clear host-observed channel timing state (offline tests only)."""
    with _runtime_guard:
        if path is None:
            _channel_runtimes.clear()
        else:
            _channel_runtimes.pop(canonical_serial_path(path), None)


def _channel_runtime(key: str) -> _ChannelRuntime:
    with _runtime_guard:
        return _channel_runtimes.setdefault(key, _ChannelRuntime())


def _load_pyserial():
    try:
        import serial  # type: ignore
    except ImportError as exc:  # pragma: no cover - exercised without extra
        raise TransportDependencyError(
            "The native Modbus RTU transport requires the optional pyserial "
            "dependency. Install it with: pip install -e '.[rtu]' "
            "(or pip install 'ari-sofar-monitor[rtu]')") from exc
    return serial


def _exception_name(exc: BaseException) -> str:
    return type(exc).__name__


def map_serial_exception(exc: BaseException, *, opening: bool) -> Exception:
    """Map pyserial/OS exceptions into the application transport taxonomy."""
    if isinstance(exc, Exception) and hasattr(exc, "category"):
        return exc
    name = _exception_name(exc)
    message = str(exc)
    lowered = message.lower()
    errno_value = getattr(exc, "errno", None)
    if isinstance(exc, TransportError):
        return exc
    if isinstance(exc, PermissionError) or errno_value in (errno.EACCES, errno.EPERM) \
            or "permission denied" in lowered:
        return TransportSerialPermissionError(
            f"Serial permission denied: {name}: {message}")
    if isinstance(exc, (ConnectionResetError, BrokenPipeError)) or \
            errno_value in (errno.EIO, errno.ENXIO, errno.ENODEV) or \
            "input/output error" in lowered or "device disconnected" in lowered or \
            "device reports readiness" in lowered:
        return TransportConnectionLostError(
            f"Serial connection lost: {name}: {message}")
    if errno_value == errno.EBUSY or "exclusively lock" in lowered or \
            "multiple access" in lowered or "resource temporarily unavailable" in lowered:
        return TransportOwnershipError(
            f"Serial device ownership conflict: {name}: {message}")
    if isinstance(exc, FileNotFoundError) or errno_value == errno.ENOENT or \
            "no such file" in lowered:
        return TransportDeviceUnavailableError(
            f"Serial device unavailable: {name}: {message}")
    if name == "SerialTimeoutException" or "timeout" in name.lower() or \
            isinstance(exc, TimeoutError):
        return TransportTimeoutError(
            f"Modbus RTU serial operation timed out: {name}: {message}")
    if isinstance(exc, OSError):
        if opening:
            return TransportConnectionError(
                f"Serial device open error: {name}: {message}")
        return TransportConnectionLostError(
            f"Serial connection error: {name}: {message}")
    if isinstance(exc, ValueError):
        return TransportConfigurationError(
            f"Invalid serial configuration: {name}: {message}")
    return TransportConnectionError(
        f"Modbus RTU serial error: {name}: {message}")


@dataclass
class _SerialJob:
    operation: Any
    done: threading.Event = field(default_factory=threading.Event)
    outcome: dict = field(default_factory=dict)


class _SerialWorker:
    """Persistent daemon worker for bounded serial calls.

    One fixed worker is created lazily per transport role (I/O and close) and
    reused for every transaction, replacing per-read/write/flush/close thread
    creation. The worker remains daemon so a broken serial handle that ignores
    close/timeout cannot block process exit; a timed-out call is abandoned and
    the transport is quarantined, never retried.
    """

    def __init__(self, name: str):
        self.name = name
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_requested = False

    def submit(self, operation) -> _SerialJob:
        job = _SerialJob(operation)
        with self._lock:
            if self._stop_requested:
                raise RuntimeError("serial worker is stopped")
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name=self.name, daemon=True)
                self._thread.start()
        self._queue.put(job)
        return job

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            try:
                item.outcome["value"] = item.operation()
            except BaseException as exc:  # preserved and mapped by caller
                item.outcome["error"] = exc
            finally:
                item.done.set()

    def stop(self, timeout: float = 0.05) -> None:
        with self._lock:
            self._stop_requested = True
            thread = self._thread
        if thread is None:
            return
        self._queue.put(None)
        if thread is not threading.current_thread():
            thread.join(timeout)


class ModbusRtuTransport(RegisterTransport):
    """FC03-only native Modbus RTU adapter owning one serial channel session."""

    def __init__(self, address: str, *, slave_id: int = 1,
                 serial_baud: int = 9600, serial_bytesize: int = 8,
                 serial_parity: str = "N", serial_stopbits=1,
                 serial_timeout_s: float = 1.0,
                 serial_min_gap_ms: float = MIN_RTU_GAP_MS,
                 serial_xonxoff: bool = False, serial_rtscts: bool = False,
                 serial_dsrdtr: bool = False,
                 allow_writes: bool = False, write_allowlist=(),
                 allow_fc06: bool = False,
                 serial_factory=None, cancel_event=None,
                 open_now: bool = True, **aliases):
        alias_map = {
            "baudrate": "serial_baud", "baud_rate": "serial_baud",
            "bytesize": "serial_bytesize", "parity": "serial_parity",
            "stopbits": "serial_stopbits", "timeout": "serial_timeout_s",
            "timeout_s": "serial_timeout_s", "min_gap_ms": "serial_min_gap_ms",
        }
        values = {
            "serial_baud": serial_baud, "serial_bytesize": serial_bytesize,
            "serial_parity": serial_parity, "serial_stopbits": serial_stopbits,
            "serial_timeout_s": serial_timeout_s,
            "serial_min_gap_ms": serial_min_gap_ms,
        }
        for alias, value in aliases.items():
            target = alias_map.get(alias)
            if target is None:
                raise TypeError(f"unexpected ModbusRtuTransport argument {alias!r}")
            values[target] = value
        serial_baud = values["serial_baud"]
        serial_bytesize = values["serial_bytesize"]
        serial_parity = values["serial_parity"]
        serial_stopbits = values["serial_stopbits"]
        serial_timeout_s = values["serial_timeout_s"]
        serial_min_gap_ms = values["serial_min_gap_ms"]
        validate_rtu_parameters(
            address=address, slave_id=slave_id, serial_baud=serial_baud,
            serial_bytesize=serial_bytesize, serial_parity=serial_parity,
            serial_stopbits=serial_stopbits, serial_timeout_s=serial_timeout_s,
            serial_min_gap_ms=serial_min_gap_ms, serial_xonxoff=serial_xonxoff,
            serial_rtscts=serial_rtscts, serial_dsrdtr=serial_dsrdtr)
        if not isinstance(allow_writes, bool) or not isinstance(allow_fc06, bool):
            raise TransportConfigurationError("allow_writes/allow_fc06 must be booleans")
        normalized_allowlist = set()
        if write_allowlist is None:
            write_allowlist = ()
        try:
            for item in write_allowlist:
                if (not isinstance(item, (list, tuple)) or len(item) != 2):
                    raise ValueError
                addr, count = item
                _validate_write_addr_qty(addr, count)
                normalized_allowlist.add((addr, count))
        except (TypeError, ValueError, TransportConfigurationError) as exc:
            raise TransportConfigurationError(
                "write_allowlist must contain exact (address, quantity) pairs") from exc
        if allow_writes and not normalized_allowlist:
            raise TransportConfigurationError(
                "write_allowlist is required when allow_writes is enabled")
        if not allow_writes and normalized_allowlist:
            raise TransportConfigurationError(
                "write_allowlist requires explicit allow_writes=true")
        if allow_fc06 and not allow_writes:
            raise TransportConfigurationError(
                "allow_fc06 requires explicit allow_writes=true")
        self.allow_writes = allow_writes
        self.allow_fc06 = allow_fc06
        self.write_allowlist = frozenset(normalized_allowlist)
        self.address = address
        self.slave_id = slave_id
        self.serial_baud = serial_baud
        self.serial_bytesize = serial_bytesize
        self.serial_parity = serial_parity
        self.serial_stopbits = serial_stopbits
        self.serial_timeout_s = float(serial_timeout_s)
        self.serial_min_gap_ms = float(serial_min_gap_ms)
        self.serial_xonxoff = serial_xonxoff
        self.serial_rtscts = serial_rtscts
        self.serial_dsrdtr = serial_dsrdtr
        self._serial_factory = serial_factory
        self._cancel_event = cancel_event if cancel_event is not None else threading.Event()
        self._canonical_path = canonical_serial_path(address)
        # A parity bit adds one bit to the UART character frame.
        parity_bits = 0 if serial_parity == "N" else 1
        bits_per_character = 1 + serial_bytesize + parity_bits + float(serial_stopbits)
        self._character_time_s = bits_per_character / float(serial_baud)
        self._required_frame_gap_s = max(3.5 * self._character_time_s, 0.00175)
        self.effective_min_gap_s = max(self.serial_min_gap_ms / 1000.0,
                                       self._required_frame_gap_s)
        self._runtime = _channel_runtime(self._canonical_path)
        self._diagnostics = _Diagnostics()
        self._serial = None
        self._connected = False
        self._disconnected = False
        self._quarantined = False
        self._quarantine_reason = None
        self._transaction_lock = threading.Lock()
        self._state_lock = threading.Lock()
        # Fixed per-transport workers (threads created lazily on first use).
        worker_suffix = hashlib.sha256(
            self._canonical_path.encode()).hexdigest()[:8]
        self._io_worker = _SerialWorker(f"modbus-rtu-io-{worker_suffix}")
        self._close_worker = _SerialWorker(f"modbus-rtu-close-{worker_suffix}")
        self._workers_stopped = False
        self._session_thread_lock = None
        self._session_lock_fd = None
        self._session_lock_path = None
        self._acquire_session_ownership()
        try:
            if open_now:
                self._open_serial()
        except BaseException:
            self._release_session_ownership()
            raise

    # ---- ownership --------------------------------------------------------
    def _acquire_session_ownership(self) -> None:
        with _session_locks_guard:
            lock = _session_locks.setdefault(self._canonical_path, threading.Lock())
        if not lock.acquire(blocking=False):
            self._diagnostics.ownership_errors += 1
            raise TransportOwnershipError(
                f"Serial channel {self.address} is already owned by an active "
                "transport session in this process")
        self._session_thread_lock = lock
        lock_dir = Path(tempfile.gettempdir()) / "ari-sofar-monitor-rtu-locks"
        lock_path = lock_dir / (
            hashlib.sha256(self._canonical_path.encode()).hexdigest() + ".lock")
        try:
            lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            lock.release()
            self._session_thread_lock = None
            self._diagnostics.ownership_errors += 1
            raise TransportOwnershipError(
                f"Unable to create local serial ownership lock: {exc}") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            lock.release()
            self._session_thread_lock = None
            self._diagnostics.ownership_errors += 1
            raise TransportOwnershipError(
                f"Serial channel {self.address} (resolved {self._canonical_path}) "
                "is already owned by another local process") from exc
        except BaseException:
            os.close(fd)
            lock.release()
            self._session_thread_lock = None
            raise
        self._session_lock_fd = fd
        self._session_lock_path = lock_path

    def _release_session_ownership(self) -> None:
        fd, self._session_lock_fd = self._session_lock_fd, None
        self._session_lock_path = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        lock, self._session_thread_lock = self._session_thread_lock, None
        if lock is not None:
            lock.release()

    # ---- serial session ---------------------------------------------------
    def _open_serial(self) -> None:
        self._check_cancelled()
        kwargs = {
            "port": self.address,
            "baudrate": self.serial_baud,
            "bytesize": self.serial_bytesize,
            "parity": self.serial_parity,
            "stopbits": self.serial_stopbits,
            "timeout": self.serial_timeout_s,
            "write_timeout": self.serial_timeout_s,
            "xonxoff": False,
            "rtscts": False,
            "dsrdtr": False,
            "exclusive": True,
        }
        try:
            if self._serial_factory is not None:
                serial_port = self._serial_factory(**kwargs)
            else:
                serial_module = _load_pyserial()
                serial_port = serial_module.Serial(**kwargs)
        except BaseException as exc:
            mapped = map_serial_exception(exc, opening=True)
            if isinstance(mapped, Exception):
                raise mapped from exc
            raise
        self._serial = serial_port
        self._connected = True
        self._disconnected = False
        self._tioclex_applied = self._apply_tioclex(serial_port)

    @staticmethod
    def _apply_tioclex(serial_port) -> bool:
        """Best-effort explicit Linux kernel TIOCEXCL in addition to flock.

        pyserial exclusive=True itself uses advisory flock on the serial fd;
        it does not issue the TIOCEXCL ioctl. This explicit ioctl is best-effort
        and skipped for fakes/non-Linux/non-tty handles.
        """
        if os.name != "posix":
            return False
        try:
            import fcntl
            import termios
            tioclex = getattr(termios, "TIOCEXCL", None)
            fileno = getattr(serial_port, "fileno", None)
            if tioclex is None or not callable(fileno):
                return False
            fd = fileno()
            if not isinstance(fd, int) or fd < 0:
                return False
            fcntl.ioctl(fd, tioclex)
            return True
        except (ImportError, OSError, ValueError, TypeError, AttributeError):
            return False

    def _close_serial_quietly(self) -> None:
        serial_port, self._serial = self._serial, None
        self._connected = False
        if serial_port is None:
            return
        if getattr(self, "_tioclex_applied", False):
            try:
                import fcntl
                import termios
                tiocnxcl = getattr(termios, "TIOCNXCL", None)
                fileno = getattr(serial_port, "fileno", None)
                fd = fileno() if callable(fileno) else None
                if tiocnxcl is not None and isinstance(fd, int) and fd >= 0:
                    fcntl.ioctl(fd, tiocnxcl)
            except (ImportError, OSError, ValueError, TypeError, AttributeError):
                pass
            finally:
                self._tioclex_applied = False
        def closer():
            try:
                serial_port.close()
            except Exception:
                pass

        try:
            job = self._close_worker.submit(closer)
        except RuntimeError:
            # Worker already stopped (idempotent shutdown path only).
            closer()
            return
        job.done.wait(max(0.05, min(self.serial_timeout_s, 0.5)))

    def _quarantine(self, reason: str) -> None:
        self._quarantined = True
        self._quarantine_reason = reason
        self._close_serial_quietly()
        self._diagnostics.recovery_events += 1

    def _check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            self._diagnostics.cancelled += 1
            raise TransportCancelledError("Modbus RTU operation cancelled")

    def cancel(self) -> None:
        """Request cancellation of an in-flight or planned serial operation."""
        self._cancel_event.set()
        serial_port = self._serial
        if serial_port is not None:
            cancel_read = getattr(serial_port, "cancel_read", None)
            if callable(cancel_read):
                try:
                    cancel_read()
                except Exception:
                    pass

    # ---- timing / bounded operations -------------------------------------
    def _wait_until(self, deadline: float) -> None:
        while True:
            self._check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            wait = min(remaining, 0.01)
            wait_method = getattr(self._cancel_event, "wait", None)
            if callable(wait_method):
                wait_method(wait)
            else:
                time.sleep(wait)

    def _wait_for_gap(self) -> tuple[float, float | None]:
        with _runtime_guard:
            last_completion = self._runtime.last_completion
            last_failure = self._runtime.last_failure
        deadline = 0.0
        if last_completion is not None:
            deadline = max(deadline, last_completion + self.effective_min_gap_s)
        if last_failure is not None:
            recovery = max(self.effective_min_gap_s, RECOVERY_WINDOW_S)
            deadline = max(deadline, last_failure + recovery)
        self._wait_until(deadline)
        started = time.monotonic()
        observed = ((started - last_completion) * 1000.0
                    if last_completion is not None else None)
        return started, observed

    def _record_completion(self, *, failed: bool) -> None:
        now = time.monotonic()
        with _runtime_guard:
            self._runtime.last_completion = now
            if failed:
                self._runtime.last_failure = now
            else:
                self._runtime.last_failure = None

    def _wait_serial_job(self, job: _SerialJob, *, timeout: float,
                         label: str, read: bool = False):
        """Await a persistent-worker job with a monotonic bound/cancel checks."""
        deadline = time.monotonic() + max(0.0, timeout)
        while not job.done.is_set():
            if self._cancel_event is not None and self._cancel_event.is_set():
                self._diagnostics.cancelled += 1
                self._close_serial_quietly()
                raise TransportCancelledError(
                    f"Modbus RTU {label} cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._close_serial_quietly()
                if read:
                    return self._READ_DEADLINE
                raise TransportTimeoutError(
                    f"Modbus RTU {label} exceeded the bounded "
                    f"{timeout:g} s serial timeout")
            job.done.wait(min(remaining, 0.01))
        if "error" in job.outcome:
            exc = job.outcome["error"]
            mapped = map_serial_exception(exc, opening=False)
            if isinstance(mapped, Exception):
                raise mapped from exc
            raise exc
        return job.outcome.get("value")

    def _bounded_io(self, label: str, operation, timeout: float):
        """Run write/flush on the persistent I/O worker with a hard bound."""
        job = self._io_worker.submit(operation)
        return self._wait_serial_job(job, timeout=timeout, label=label)

    def _set_timeout(self, value: float) -> None:
        serial_port = self._serial
        if serial_port is not None:
            try:
                serial_port.timeout = value
            except Exception:
                pass

    def _read_nowait(self, limit: int = MAX_TRAILING_BYTES) -> bytes:
        """Read already-available bytes without discarding or waiting."""
        serial_port = self._serial
        if serial_port is None:
            return b""
        collected = bytearray()
        original_timeout = getattr(serial_port, "timeout", None)
        self._set_timeout(0)
        try:
            while len(collected) < limit:
                in_waiting = getattr(serial_port, "in_waiting", 0)
                try:
                    available = int(in_waiting)
                except (TypeError, ValueError):
                    available = 0
                size = (min(available, limit - len(collected))
                        if available > 0 else 1)
                chunk = self._bounded_read(serial_port, size, 0.02)
                if chunk is self._READ_DEADLINE:
                    raise TransportTimeoutError(
                        "bounded non-blocking serial read exceeded its "
                        "shutdown/observation window")
                if not chunk:
                    break
                collected.extend(chunk)
        except Exception as exc:
            mapped = map_serial_exception(exc, opening=False)
            if collected:
                _annotate(mapped, bytes(collected))
            raise mapped from exc
        finally:
            if original_timeout is not None:
                self._set_timeout(original_timeout)
        return bytes(collected)

    # ---- FC03 transaction -------------------------------------------------
    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        request = build_fc03_request(register_addr, quantity, self.slave_id)
        if not self._transaction_lock.acquire(blocking=False):
            raise TransportOwnershipError(
                "Overlapping Modbus RTU requests on the same transport are forbidden")
        try:
            if self._disconnected:
                raise TransportConnectionLostError(
                    "Modbus RTU transport session is disconnected")
            if self._quarantined:
                raise TransportConnectionLostError(
                    "Modbus RTU session is quarantined after a failed transaction; "
                    "no automatic retry is performed ("
                    f"{self._quarantine_reason})")
            if self._serial is None:
                if self._quarantined:
                    raise TransportConnectionLostError(
                        "Modbus RTU session is quarantined")
                self._open_serial()
            self._check_cancelled()
            operation_started = time.monotonic()
            self._diagnostics.transactions += 1
            failed = False
            error_to_record = None
            try:
                _, observed_gap_ms = self._wait_for_gap()
                if observed_gap_ms is not None:
                    self._diagnostics.last_host_observed_gap_ms = observed_gap_ms
                    self._diagnostics.observed_gaps_ms.append(observed_gap_ms)
                # Never silently flush unexplained bytes.  Pending bytes before a
                # new request indicate a late/unsolicited frame: fail closed.
                unsolicited = self._read_nowait()
                if unsolicited:
                    raise _annotate(TransportProtocolError(
                        "unexpected unsolicited/late bytes before FC03 request; "
                        "stream association cannot be established"), unsolicited)
                serial_port = self._serial
                if serial_port is None:
                    raise TransportConnectionLostError(
                        "Modbus RTU serial session is closed")
                self._check_cancelled()
                written = self._bounded_io(
                    "write", lambda: serial_port.write(request),
                    self.serial_timeout_s)
                if isinstance(written, int) and written != len(request):
                    raise TransportTimeoutError(
                        f"bounded FC03 write incomplete: {written} of "
                        f"{len(request)} bytes")
                flush = getattr(serial_port, "flush", None)
                if callable(flush):
                    self._bounded_io("flush", flush, self.serial_timeout_s)
                raw = self._receive_response(quantity)
                words = parse_fc03_response(
                    raw, slave_id=self.slave_id, quantity=quantity)
                self._diagnostics.successful_transactions += 1
                self._diagnostics.last_error = None
                return words
            except TransportCancelledError as exc:
                failed = True
                error_to_record = exc
                self._diagnostics.cancelled += 1
                raise
            except TransportTimeoutError as exc:
                failed = True
                error_to_record = exc
                self._diagnostics.timeouts += 1
                raise
            except TransportModbusExceptionError as exc:
                failed = True
                error_to_record = exc
                self._diagnostics.modbus_exceptions += 1
                raise
            except TransportInvalidResponseError as exc:
                failed = True
                error_to_record = exc
                self._diagnostics.invalid_responses += 1
                raise
            except TransportProtocolError as exc:
                failed = True
                error_to_record = exc
                if "CRC" in str(exc):
                    self._diagnostics.crc_errors += 1
                else:
                    self._diagnostics.protocol_errors += 1
                raise
            except TransportConnectionLostError as exc:
                failed = True
                error_to_record = exc
                self._diagnostics.connection_lost += 1
                raise
            except Exception as exc:
                failed = True
                error_to_record = exc
                raise
            finally:
                self._record_completion(failed=failed)
                self._diagnostics.last_total_operation_ms = round(
                    (time.monotonic() - operation_started) * 1000.0, 3)
                if failed:
                    reason = (f"{type(error_to_record).__name__}: {error_to_record}"
                              if error_to_record is not None else "transaction failure")
                    self._diagnostics.last_error = reason
                    # A valid Modbus exception is a complete, unambiguous frame;
                    # keep the synchronized session open (after the recovery gap)
                    # while all framing/timeout/late-byte failures quarantine it.
                    if not isinstance(error_to_record,
                                      TransportModbusExceptionError):
                        self._quarantine(reason)
        finally:
            self._transaction_lock.release()

    _READ_DEADLINE = object()

    def _bounded_read(self, serial_port, size: int, timeout_s: float):
        """Read a bounded chunk on the persistent I/O worker."""
        job = self._io_worker.submit(lambda: serial_port.read(size))
        value = self._wait_serial_job(
            job, timeout=timeout_s, label="read", read=True)
        if value is self._READ_DEADLINE:
            return value
        return value if value is not None else b""

    def _stop_workers(self) -> None:
        if self._workers_stopped:
            return
        self._workers_stopped = True
        self._io_worker.stop(0.05)
        self._close_worker.stop(0.05)

    def _receive_response(self, quantity: int) -> bytes:
        serial_port = self._serial
        if serial_port is None:
            raise TransportConnectionLostError(
                "Modbus RTU serial session is closed")
        buffer = bytearray()
        deadline = time.monotonic() + self.serial_timeout_s
        expected_length = None
        response_started = time.monotonic()
        while True:
            self._check_cancelled()
            if len(buffer) >= 2 and expected_length is None:
                function = buffer[1]
                if function == FUNCTION_READ_HOLDING_EXCEPTION:
                    expected_length = 5
                elif function == FUNCTION_READ_HOLDING_REGISTERS:
                    if len(buffer) >= 3:
                        byte_count = buffer[2]
                        if (byte_count % 2 or byte_count > 250 or
                                byte_count != quantity * 2):
                            trailing = self._drain_available_tolerant()
                            if trailing:
                                buffer.extend(trailing)
                            raise _annotate(TransportInvalidResponseError(
                                f"invalid FC03 response byte count {byte_count}; "
                                f"expected {quantity * 2}"), bytes(buffer))
                        expected_length = 5 + byte_count
                else:
                    trailing = self._drain_available_tolerant()
                    if trailing:
                        buffer.extend(trailing)
                    raise _annotate(TransportProtocolError(
                        f"unexpected function code 0x{function:02X} in response"),
                        bytes(buffer))
            if expected_length is not None and len(buffer) >= expected_length:
                break
            if expected_length is not None and len(buffer) > expected_length:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if expected_length is not None:
                need = max(1, expected_length - len(buffer))
            elif len(buffer) >= 2:
                need = 1
            else:
                need = 2 - len(buffer)
            self._set_timeout(min(remaining, READ_SLICE_S))
            slice_started = time.monotonic()
            try:
                chunk = self._bounded_read(
                    serial_port, min(need, 64), remaining)
            except Exception as exc:
                mapped = exc if isinstance(exc, TransportError) else \
                    map_serial_exception(exc, opening=False)
                if buffer:
                    _annotate(mapped, bytes(buffer))
                raise mapped from exc
            if chunk is self._READ_DEADLINE:
                break
            if chunk:
                buffer.extend(chunk if isinstance(chunk, (bytes, bytearray))
                              else bytes(chunk))
                continue
            # A non-blocking fake or an unexpectedly early return must not turn
            # into a busy loop.  Real pyserial already waited for its timeout.
            if time.monotonic() - slice_started < 0.001:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(0.002, remaining))
        self._diagnostics.last_response_latency_ms = round(
            (time.monotonic() - response_started) * 1000.0, 3)
        if len(buffer) == 0:
            timeout = TransportTimeoutError(
                f"Modbus RTU response timeout after {self.serial_timeout_s:g} s")
            raise _annotate(timeout, b"")
        if expected_length is not None and len(buffer) >= expected_length:
            trailing = self._drain_available_tolerant()
            if trailing:
                buffer.extend(trailing)
            return bytes(buffer)
        if len(buffer) > 0:
            trailing = self._drain_available_tolerant()
            if trailing:
                buffer.extend(trailing)
            raise _annotate(TransportInvalidResponseError(
                f"incomplete Modbus RTU response: received {len(buffer)} "
                "byte(s) before the response deadline"), bytes(buffer))
        timeout = TransportTimeoutError(
            f"Modbus RTU response timeout after {self.serial_timeout_s:g} s")
        raise _annotate(timeout, b"")

    def _drain_available_tolerant(self) -> bytes:
        try:
            return self._read_nowait()
        except Exception:
            return b""

    # ---- restricted write transactions (bench/gateway only) --------------
    def _write_exchange(self, *, request: bytes, function_code: int,
                        parser, label: str) -> dict:
        if not self.allow_writes:
            raise TransportConfigurationError(
                "Modbus RTU write operations are not enabled on this transport")
        if not self._transaction_lock.acquire(blocking=False):
            raise TransportOwnershipError(
                "Overlapping Modbus RTU requests on the same transport are forbidden")
        try:
            if self._disconnected:
                raise TransportConnectionLostError(
                    "Modbus RTU transport session is disconnected")
            if self._quarantined:
                raise TransportConnectionLostError(
                    "Modbus RTU session is quarantined after a failed transaction; "
                    "no automatic retry is performed ("
                    f"{self._quarantine_reason})")
            if self._serial is None:
                if self._quarantined:
                    raise TransportConnectionLostError(
                        "Modbus RTU session is quarantined")
                self._open_serial()
            self._check_cancelled()
            operation_started = time.monotonic()
            self._diagnostics.transactions += 1
            self._diagnostics.write_transactions += 1
            request_hex = request.hex(" ").upper()
            response_hex = None
            self._diagnostics.last_write_request_hex = request_hex
            self._diagnostics.last_write_response_hex = None
            failed = False
            error_to_record = None
            serial_write_attempted = False
            try:
                _, observed_gap_ms = self._wait_for_gap()
                if observed_gap_ms is not None:
                    self._diagnostics.last_host_observed_gap_ms = observed_gap_ms
                    self._diagnostics.observed_gaps_ms.append(observed_gap_ms)
                unsolicited = self._read_nowait()
                if unsolicited:
                    raise _annotate(TransportProtocolError(
                        "unexpected unsolicited/late bytes before write request; "
                        "stream association cannot be established"), unsolicited)
                serial_port = self._serial
                if serial_port is None:
                    raise TransportConnectionLostError(
                        "Modbus RTU serial session is closed")
                self._check_cancelled()
                serial_write_attempted = True
                written = self._bounded_io(
                    "write", lambda: serial_port.write(request),
                    self.serial_timeout_s)
                if isinstance(written, int) and written != len(request):
                    raise TransportTimeoutError(
                        f"bounded {label} write incomplete: {written} of "
                        f"{len(request)} bytes")
                flush = getattr(serial_port, "flush", None)
                if callable(flush):
                    self._bounded_io("flush", flush, self.serial_timeout_s)
                raw = self._receive_write_response(function_code)
                response_hex = raw.hex(" ").upper()
                self._diagnostics.last_write_response_hex = response_hex
                parsed = parser(raw)
                parsed["raw_request_hex"] = request_hex
                parsed["raw_response_hex"] = response_hex
                parsed["latency_ms"] = round(
                    (time.monotonic() - operation_started) * 1000.0, 3)
                self._diagnostics.successful_transactions += 1
                self._diagnostics.successful_writes += 1
                self._diagnostics.last_write_latency_ms = parsed["latency_ms"]
                self._diagnostics.last_error = None
                return parsed
            except TransportCancelledError as exc:
                failed = True; error_to_record = exc
                self._diagnostics.cancelled += 1; raise
            except TransportTimeoutError as exc:
                failed = True; error_to_record = exc
                self._diagnostics.timeouts += 1
                self._diagnostics.write_timeouts += 1; raise
            except TransportModbusExceptionError as exc:
                failed = True; error_to_record = exc
                self._diagnostics.modbus_exceptions += 1
                self._diagnostics.write_modbus_exceptions += 1; raise
            except TransportInvalidResponseError as exc:
                failed = True; error_to_record = exc
                self._diagnostics.invalid_responses += 1
                self._diagnostics.write_invalid_responses += 1; raise
            except TransportProtocolError as exc:
                failed = True; error_to_record = exc
                if "CRC" in str(exc):
                    self._diagnostics.crc_errors += 1
                    self._diagnostics.write_crc_errors += 1
                else:
                    self._diagnostics.protocol_errors += 1
                    self._diagnostics.write_protocol_errors += 1
                raise
            except TransportConnectionLostError as exc:
                failed = True; error_to_record = exc
                self._diagnostics.connection_lost += 1; raise
            except Exception as exc:
                failed = True; error_to_record = exc; raise
            finally:
                self._record_completion(failed=failed)
                self._diagnostics.last_total_operation_ms = round(
                    (time.monotonic() - operation_started) * 1000.0, 3)
                if failed:
                    reason = (f"{type(error_to_record).__name__}: {error_to_record}"
                              if error_to_record is not None else "transaction failure")
                    self._diagnostics.last_error = reason
                    if error_to_record is not None:
                        try:
                            error_to_record.raw_request_hex = request_hex
                            error_to_record.raw_response_hex = response_hex
                            error_to_record.serial_write_attempted = serial_write_attempted
                        except Exception:
                            pass
                    if not isinstance(error_to_record,
                                      TransportModbusExceptionError):
                        self._quarantine(reason)
        finally:
            self._transaction_lock.release()

    def _receive_write_response(self, function_code: int) -> bytes:
        serial_port = self._serial
        if serial_port is None:
            raise TransportConnectionLostError(
                "Modbus RTU serial session is closed")
        buffer = bytearray()
        deadline = time.monotonic() + self.serial_timeout_s
        expected_length = None
        exception_function = function_code | 0x80
        response_started = time.monotonic()
        while True:
            self._check_cancelled()
            if len(buffer) >= 2 and expected_length is None:
                function = buffer[1]
                if function == exception_function:
                    expected_length = 5
                elif function == function_code:
                    expected_length = 8
                else:
                    trailing = self._drain_available_tolerant()
                    if trailing:
                        buffer.extend(trailing)
                    raise _annotate(TransportProtocolError(
                        f"unexpected function code 0x{function:02X} in write response"),
                        bytes(buffer))
            if expected_length is not None and len(buffer) >= expected_length:
                break
            if expected_length is not None and len(buffer) > expected_length:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if expected_length is not None:
                need = max(1, expected_length - len(buffer))
            elif len(buffer) >= 2:
                need = 1
            else:
                need = 2 - len(buffer)
            self._set_timeout(min(remaining, READ_SLICE_S))
            slice_started = time.monotonic()
            try:
                chunk = self._bounded_read(serial_port, min(need, 64), remaining)
            except Exception as exc:
                mapped = exc if isinstance(exc, TransportError) else \
                    map_serial_exception(exc, opening=False)
                if buffer:
                    _annotate(mapped, bytes(buffer))
                raise mapped from exc
            if chunk is self._READ_DEADLINE:
                break
            if chunk:
                buffer.extend(chunk if isinstance(chunk, (bytes, bytearray))
                              else bytes(chunk))
                continue
            if time.monotonic() - slice_started < 0.001:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(0.002, remaining))
        self._diagnostics.last_response_latency_ms = round(
            (time.monotonic() - response_started) * 1000.0, 3)
        if len(buffer) == 0:
            timeout = TransportTimeoutError(
                f"Modbus RTU response timeout after {self.serial_timeout_s:g} s")
            raise _annotate(timeout, b"")
        if expected_length is not None and len(buffer) >= expected_length:
            trailing = self._drain_available_tolerant()
            if trailing:
                buffer.extend(trailing)
            return bytes(buffer)
        if len(buffer) > 0:
            trailing = self._drain_available_tolerant()
            if trailing:
                buffer.extend(trailing)
            raise _annotate(TransportInvalidResponseError(
                f"incomplete Modbus RTU write response: received {len(buffer)} "
                "byte(s) before the response deadline"), bytes(buffer))
        timeout = TransportTimeoutError(
            f"Modbus RTU response timeout after {self.serial_timeout_s:g} s")
        raise _annotate(timeout, b"")

    def write_multiple_registers(self, register_addr: int, words) -> dict:
        """Execute one FC16 request within the explicit write allowlist."""
        if not self.allow_writes:
            raise TransportConfigurationError(
                "Modbus RTU write operations are not enabled on this transport")
        if not isinstance(words, (list, tuple)) or not words:
            raise TransportConfigurationError("FC16 requires at least one register word")
        _validate_write_addr_qty(register_addr, len(words))
        if (register_addr, len(words)) not in self.write_allowlist:
            raise TransportConfigurationError(
                f"Write target 0x{register_addr:04X}/{len(words)} is outside the "
                "explicit transport write allowlist")
        request = build_fc16_request(register_addr, list(words), self.slave_id)
        return self._write_exchange(
            request=request, function_code=FUNCTION_WRITE_MULTIPLE_REGISTERS,
            parser=lambda raw: parse_fc16_response(
                raw, slave_id=self.slave_id, register_addr=register_addr,
                quantity=len(words)),
            label="FC16")

    def write_single_register(self, register_addr: int, value: int) -> dict:
        """Execute one FC06 request only when explicitly enabled and allowlisted."""
        if not self.allow_writes:
            raise TransportConfigurationError(
                "Modbus RTU write operations are not enabled on this transport")
        if not self.allow_fc06:
            raise TransportConfigurationError(
                "FC06 writes are not explicitly permitted on this transport")
        _validate_write_addr_qty(register_addr, 1)
        if (register_addr, 1) not in self.write_allowlist:
            raise TransportConfigurationError(
                f"Write target 0x{register_addr:04X}/1 is outside the "
                "explicit transport write allowlist")
        request = build_fc06_request(register_addr, value, self.slave_id)
        return self._write_exchange(
            request=request, function_code=FUNCTION_WRITE_SINGLE_REGISTER,
            parser=lambda raw: parse_fc06_response(
                raw, slave_id=self.slave_id, register_addr=register_addr,
                value=value),
            label="FC06")

    # ---- teardown / diagnostics ------------------------------------------
    def disconnect(self) -> None:
        """Idempotent session teardown; releases ownership after close."""
        with self._state_lock:
            if self._disconnected and self._session_lock_fd is None and \
                    self._session_thread_lock is None:
                return
            self._disconnected = True
            self._close_serial_quietly()
            self._stop_workers()
            self._release_session_ownership()

    def diagnostics(self) -> dict:
        diag = self._diagnostics
        return {
            "transport": "modbus_rtu",
            "address": self.address,
            "resolved_serial_path": self._canonical_path,
            "slave_id": self.slave_id,
            "serial_baud": self.serial_baud,
            "serial_bytesize": self.serial_bytesize,
            "serial_parity": self.serial_parity,
            "serial_stopbits": self.serial_stopbits,
            "serial_timeout_s": self.serial_timeout_s,
            "configured_min_gap_ms": self.serial_min_gap_ms,
            "required_frame_gap_ms": round(self._required_frame_gap_s * 1000.0, 3),
            "effective_min_gap_ms": round(self.effective_min_gap_s * 1000.0, 3),
            "timing_basis": "host_observed_monotonic",
            "timing_note": (
                "Host-observed request/response completion timing; not measured "
                "electrical wire timing or inverter internal processing latency"),
            "transactions": diag.transactions,
            "successful_transactions": diag.successful_transactions,
            "write_transactions": diag.write_transactions,
            "successful_writes": diag.successful_writes,
            "write_timeouts": diag.write_timeouts,
            "write_crc_errors": diag.write_crc_errors,
            "write_protocol_errors": diag.write_protocol_errors,
            "write_invalid_responses": diag.write_invalid_responses,
            "write_modbus_exceptions": diag.write_modbus_exceptions,
            "last_write_request_hex": diag.last_write_request_hex,
            "last_write_response_hex": diag.last_write_response_hex,
            "last_write_latency_ms": diag.last_write_latency_ms,
            "allow_writes": self.allow_writes,
            "allow_fc06": self.allow_fc06,
            "write_allowlist": sorted([list(item) for item in self.write_allowlist]),
            "timeouts": diag.timeouts,
            "crc_errors": diag.crc_errors,
            "protocol_errors": diag.protocol_errors,
            "invalid_responses": diag.invalid_responses,
            "modbus_exceptions": diag.modbus_exceptions,
            "ownership_errors": diag.ownership_errors,
            "connection_lost": diag.connection_lost,
            "cancelled": diag.cancelled,
            "recovery_events": diag.recovery_events,
            "last_host_observed_gap_ms": diag.last_host_observed_gap_ms,
            "observed_gaps_ms": list(diag.observed_gaps_ms),
            "last_response_latency_ms": diag.last_response_latency_ms,
            "last_total_operation_ms": diag.last_total_operation_ms,
            "last_error": diag.last_error,
            "quarantined": self._quarantined,
            "quarantine_reason": self._quarantine_reason,
            "connected": self._connected,
            "disconnected": self._disconnected,
            "tioclex_applied": getattr(self, "_tioclex_applied", False),
            "pyserial_exclusive_flag_uses_flock": True,
            "pyserial_optional_dependency": True,
        }

    @property
    def configured_min_gap_ms(self) -> float:
        return self.serial_min_gap_ms

    @property
    def effective_min_gap_ms(self) -> float:
        return self.effective_min_gap_s * 1000.0

    def statistics(self) -> dict:
        return self.diagnostics()

    @property
    def last_timing(self) -> dict:
        diag = self.diagnostics()
        return {key: diag[key] for key in (
            "configured_min_gap_ms", "effective_min_gap_ms",
            "last_host_observed_gap_ms", "last_response_latency_ms",
            "last_total_operation_ms", "timing_basis", "timing_note")}
