"""Optional read-only Emonio P3 measurement source for the EMS controller.

This module implements the documented/verified Emonio P3 Modbus/TCP measurement
contract using only the Python standard library.  It is read-only by
construction: the protocol code can issue only function code 0x03 against the
four 16-register measurement blocks, and no write/configuration/selector/scan
operation exists.  The acquisition worker runs on its own thread and socket so
slow, unavailable or malformed Emonio responses can never block the EMS
controller, inverter acquisition or authenticated status API.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import math
import socket
import struct
import threading
import time
from typing import Any, Callable, Mapping

from . import SERVICE_NAME, VERSION

EMONIO_MEASUREMENT_CONTRACT = "ari_sofar_emonio_measurement_v1"
EMONIO_REGISTER_MAP_ID = "P3-3.0.79-verified"
EMONIO_REGISTER_COUNT = 16
EMONIO_READ_FUNCTION = 0x03
EMONIO_BLOCKS: tuple[tuple[str, int], ...] = (
    ("A", 0),
    ("B", 100),
    ("C", 200),
    ("TOTAL", 300),
)
EMONIO_FIELDS: tuple[tuple[str, int], ...] = (
    ("vrms", 0),
    ("irms", 2),
    ("p", 4),
    ("q", 6),
    ("s", 8),
    ("frequency", 10),
    ("energy", 12),
    ("pf", 14),
)


class EmonioProtocolError(ValueError):
    """Raised when an Emonio Modbus/TCP response violates the read contract."""


class EmonioModbusException(EmonioProtocolError):
    """Raised for a Modbus exception response (function 0x83)."""

    def __init__(self, exception_code: int) -> None:
        self.exception_code = int(exception_code)
        super().__init__(f"Modbus exception code {self.exception_code}")


class EmonioDecodeError(ValueError):
    """Raised when a measurement block cannot be decoded safely."""


def _utc_iso(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def build_read_request(transaction_id: int, unit_id: int,
                       start_register: int, quantity: int = 16) -> bytes:
    """Build one read-only Modbus/TCP FC03 measurement-block request."""
    for name, value, low, high in (
        ("transaction_id", transaction_id, 0, 0xFFFF),
        ("unit_id", unit_id, 0, 0xFF),
        ("start_register", start_register, 0, 0xFFFF),
        ("quantity", quantity, 1, 125),
    ):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer")
        if not low <= value <= high:
            raise ValueError(f"{name} must be {low}..{high}")
    if start_register + quantity - 1 > 0xFFFF:
        raise ValueError("requested register range exceeds 65535")
    pdu = struct.pack(">BHH", EMONIO_READ_FUNCTION, start_register, quantity)
    return struct.pack(">HHHB", transaction_id, 0, len(pdu) + 1,
                       unit_id) + pdu


def parse_read_response(frame: bytes, *, transaction_id: int, unit_id: int,
                        quantity: int) -> tuple[int, ...]:
    """Validate one FC03 response and return its unsigned 16-bit words."""
    if not isinstance(frame, (bytes, bytearray)):
        raise EmonioProtocolError("response must be bytes")
    if len(frame) < 9:
        raise EmonioProtocolError("truncated response")
    tx, protocol, length, actual_unit = struct.unpack(">HHHB", bytes(frame[:7]))
    if tx != transaction_id:
        raise EmonioProtocolError("transaction id mismatch")
    if protocol != 0:
        raise EmonioProtocolError("protocol id mismatch")
    if actual_unit != unit_id:
        raise EmonioProtocolError("unit id mismatch")
    if length < 3:
        raise EmonioProtocolError("response length field too small")
    if len(frame) != 6 + length:
        raise EmonioProtocolError("response length mismatch")
    function = frame[7]
    if function == 0x83:
        if len(frame) != 9:
            raise EmonioProtocolError("invalid exception response length")
        raise EmonioModbusException(frame[8])
    if function != EMONIO_READ_FUNCTION:
        raise EmonioProtocolError("function code mismatch")
    byte_count = frame[8]
    expected_bytes = quantity * 2
    if byte_count != expected_bytes:
        raise EmonioProtocolError("byte count mismatch")
    if len(frame) != 9 + expected_bytes:
        raise EmonioProtocolError("truncated register payload")
    return struct.unpack(">" + "H" * quantity, bytes(frame[9:]))


def decode_cdab_float(low_word: int, high_word: int) -> float:
    """Decode the verified CDAB word order (low word at lower address)."""
    for value in (low_word, high_word):
        if isinstance(value, bool) or not isinstance(value, int) or not \
                0 <= value <= 0xFFFF:
            raise EmonioDecodeError("register words must be 0..65535")
    return struct.unpack(">f", struct.pack(">HH", high_word, low_word))[0]


def decode_measurement_block(words: tuple[int, ...] | list[int]) -> dict[str, float]:
    """Decode one 16-register block, preserving signed P/Q and rejecting NaN."""
    if len(words) != EMONIO_REGISTER_COUNT:
        raise EmonioDecodeError(
            f"expected {EMONIO_REGISTER_COUNT} registers, got {len(words)}")
    decoded: dict[str, float] = {}
    for field, offset in EMONIO_FIELDS:
        value = decode_cdab_float(words[offset], words[offset + 1])
        if not math.isfinite(value):
            raise EmonioDecodeError(f"non-finite required value: {field}")
        decoded[field] = value
    return decoded


def validate_measurements(
        blocks: Mapping[str, Mapping[str, float]]
) -> tuple[str, tuple[str, ...], dict[str, float]]:
    """Return quality, explicit warnings and phase-sum residuals.

    Signed active/reactive power values are never inverted or clamped.  Only
    structural/intrinsic range warnings degrade a sample; residuals are always
    preserved as calculated values without inventing a warning threshold.
    """
    warnings: list[str] = []
    for phase in ("A", "B", "C", "TOTAL"):
        values = blocks[phase]
        for field in ("vrms", "irms", "p", "q", "s", "frequency", "energy", "pf"):
            if not math.isfinite(float(values[field])):
                warnings.append(f"{phase}_{field.upper()}_NON_FINITE")
        if float(values["vrms"]) < 0.0:
            warnings.append(f"{phase}_VRMS_NEGATIVE")
        if float(values["irms"]) < 0.0:
            warnings.append(f"{phase}_IRMS_NEGATIVE")
        if float(values["s"]) < 0.0:
            warnings.append(f"{phase}_S_NEGATIVE")
        pf = float(values["pf"])
        if not -1.0 <= pf <= 1.0:
            warnings.append(f"{phase}_PF_OUT_OF_RANGE")
    sum_p = sum(float(blocks[phase]["p"]) for phase in ("A", "B", "C"))
    sum_q = sum(float(blocks[phase]["q"]) for phase in ("A", "B", "C"))
    sum_s = sum(float(blocks[phase]["s"]) for phase in ("A", "B", "C"))
    derived = {
        "sum_p": sum_p,
        "sum_q": sum_q,
        "sum_s": sum_s,
        "delta_p": float(blocks["TOTAL"]["p"]) - sum_p,
        "delta_q": float(blocks["TOTAL"]["q"]) - sum_q,
        "delta_s": float(blocks["TOTAL"]["s"]) - sum_s,
    }
    quality = "DEGRADED" if warnings else "VALID"
    return quality, tuple(warnings), derived


class EmonioModbusClient:
    """Persistent read-only Modbus/TCP FC03 client for one Emonio device."""

    def __init__(self, config: Any, *, socket_factory: Callable[..., Any] | None = None):
        self.config = config
        self._socket_factory = socket_factory or (
            lambda host, port, timeout: socket.create_connection(
                (host, port), timeout=timeout))
        self._lock = threading.Lock()
        self._socket: Any | None = None
        self._transaction_id = 0
        self.connections_opened = 0

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._socket is not None

    def connect(self) -> None:
        with self._lock:
            if self._socket is not None:
                return
            sock = self._socket_factory(
                self.config.address, self.config.port, self.config.timeout_s)
            try:
                sock.settimeout(self.config.timeout_s)
            except Exception:
                try:
                    sock.close()
                except OSError:
                    pass
                raise
            self._socket = sock
            self.connections_opened += 1

    def close(self) -> None:
        with self._lock:
            sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def _next_transaction_id(self) -> int:
        with self._lock:
            self._transaction_id = (self._transaction_id + 1) & 0xFFFF
            return self._transaction_id

    @staticmethod
    def _recv_exact(sock: Any, size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            chunk = sock.recv(size - len(chunks))
            if not chunk:
                raise ConnectionError("Modbus connection closed")
            chunks.extend(chunk)
        return bytes(chunks)

    def read_measurement_block(self, start_register: int,
                               quantity: int = EMONIO_REGISTER_COUNT
                               ) -> tuple[int, ...]:
        """Read one measurement block using FC03 only; never retries itself."""
        self.connect()
        with self._lock:
            sock = self._socket
        if sock is None:
            raise ConnectionError("Modbus connection is not open")
        transaction_id = self._next_transaction_id()
        request = build_read_request(
            transaction_id, self.config.unit_id, start_register, quantity)
        sock.sendall(request)
        header = self._recv_exact(sock, 7)
        length = int.from_bytes(header[4:6], "big")
        if length < 2 or length > 260:
            raise ConnectionError("invalid Modbus/TCP length field")
        body = self._recv_exact(sock, length - 1)
        return parse_read_response(
            header + body,
            transaction_id=transaction_id,
            unit_id=self.config.unit_id,
            quantity=quantity,
        )


class EmonioMeasurementService:
    """Own the optional single-device Emonio acquisition worker and snapshot."""

    WORKER_NAME = "emonio-measurement"

    def __init__(self, config: Any | None, *, emit: Callable | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 client_factory: Callable[[Any], Any] | None = None):
        self._config = config
        self._emit_callback = emit
        self._clock = clock
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._client_factory = client_factory or (
            lambda cfg: EmonioModbusClient(cfg))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._client = None
        if config is not None and getattr(config, "enabled", False):
            self._client = self._client_factory(config)
        self._state = (
            "STARTING" if config is not None and getattr(config, "enabled", False)
            else "DISABLED")
        self._cycle_id = 0
        self._cycles_total = 0
        self._valid_cycles = 0
        self._degraded_cycles = 0
        self._failed_cycles = 0
        self._timeouts = 0
        self._transport_errors = 0
        self._protocol_errors = 0
        self._modbus_exceptions = 0
        self._decode_errors = 0
        self._internal_errors = 0
        self._reconnects = 0
        self._consecutive_failures = 0
        self._last_attempt_at: str | None = None
        self._last_success_at: str | None = None
        self._last_recovery_at: str | None = None
        self._last_attempt_outcome = "never"
        self._last_failure: dict[str, Any] | None = None
        self._latest_sample: dict[str, Any] | None = None
        self._latest_mono: float | None = None

    def _emit(self, event: str, severity: str,
              details: Mapping[str, Any] | None = None) -> None:
        if self._emit_callback is None:
            return
        try:
            self._emit_callback(event, severity, dict(details or {}))
        except Exception:
            pass

    @property
    def worker_alive(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> bool:
        cfg = self._config
        if cfg is None or not getattr(cfg, "enabled", False):
            return False
        with self._lock:
            if self._closed:
                return False
            if self._thread is not None and self._thread.is_alive():
                return True
            if self._client is None:
                self._client = self._client_factory(cfg)
            self._stop = threading.Event()
            self._state = "STARTING"
            thread = threading.Thread(
                target=self._run, name=self.WORKER_NAME, daemon=True)
            self._thread = thread
            try:
                thread.start()
            except Exception:
                self._thread = None
                raise
        self._emit("emonio_measurement_started", "info", {
            "device_id": cfg.id,
            "measurement_point": cfg.measurement_point,
            "poll_interval_s": cfg.poll_interval_s,
            "timeout_s": cfg.timeout_s,
            "read_only": True,
            "physical_write_capability": False,
        })
        return True

    def _run(self) -> None:
        cfg = self._config
        assert cfg is not None
        stop_event = self._stop
        poll = float(cfg.poll_interval_s)
        backoff = list(cfg.reconnect_backoff_s)
        deadline = self._clock()
        backoff_index = 0
        try:
            while not stop_event.is_set():
                wait = deadline - self._clock()
                if wait > 0 and stop_event.wait(wait):
                    break
                if stop_event.is_set():
                    break
                started = self._clock()
                schedule_lag_ms = max(0.0, (started - deadline) * 1000.0)
                ok = self.run_cycle(schedule_lag_ms=schedule_lag_ms)
                if stop_event.is_set():
                    break
                if ok:
                    backoff_index = 0
                    deadline = deadline + poll
                    if deadline <= self._clock():
                        deadline = self._clock() + poll
                else:
                    delay = backoff[min(backoff_index, len(backoff) - 1)]
                    backoff_index += 1
                    deadline = self._clock() + delay
        finally:
            try:
                with self._lock:
                    client = self._client
                if client is not None:
                    client.close()
            except Exception:
                pass
            with self._lock:
                if self._thread is threading.current_thread():
                    self._state = "STOPPED" if self._closed else "OFFLINE"

    def _failure_kind(self, exc: BaseException) -> str:
        if isinstance(exc, EmonioModbusException):
            return "MODBUS_EXCEPTION"
        if isinstance(exc, EmonioProtocolError):
            return "PROTOCOL"
        if isinstance(exc, EmonioDecodeError):
            return "DECODE"
        if isinstance(exc, (socket.timeout, TimeoutError)):
            return "TIMEOUT"
        if isinstance(exc, (OSError, ConnectionError)):
            return "TRANSPORT"
        return "INTERNAL"

    def run_cycle(self, *, schedule_lag_ms: float = 0.0) -> bool:
        """Perform one bounded read-only measurement cycle (thread or tests).

        The method is safe to call directly before/without starting the thread.
        It never holds ``_lock`` across socket I/O, so status reads remain
        non-blocking even when a device hangs.
        """
        cfg = self._config
        if cfg is None or not getattr(cfg, "enabled", False):
            return False
        now_at = _utc_iso(self._wall_clock)
        with self._lock:
            if self._closed:
                return False
            self._cycle_id += 1
            cycle_id = self._cycle_id
            self._cycles_total += 1
            self._last_attempt_at = now_at
            client = self._client
            if client is None:
                self._client = self._client_factory(cfg)
                client = self._client
        started_mono_ns = time.monotonic_ns()
        started_at = _utc_iso(self._wall_clock)
        blocks: dict[str, dict[str, Any]] = {}
        current_block = "CONNECT"
        try:
            for phase, base in EMONIO_BLOCKS:
                current_block = phase
                request_started_at = _utc_iso(self._wall_clock)
                words = client.read_measurement_block(
                    base, EMONIO_REGISTER_COUNT)
                acquired_mono_ns = time.monotonic_ns()
                acquired_at = _utc_iso(self._wall_clock)
                decoded = decode_measurement_block(words)
                blocks[phase] = {
                    **decoded,
                    "request_started_at": request_started_at,
                    "acquired_at": acquired_at,
                    "response_received_at": acquired_at,
                    "acquired_monotonic_ns": acquired_mono_ns,
                    "raw_words": [int(word) for word in words],
                }
            quality, warnings, derived = validate_measurements({
                phase: {field: blocks[phase][field]
                        for field, _ in EMONIO_FIELDS}
                for phase in ("A", "B", "C", "TOTAL")
            })
            completed_mono_ns = time.monotonic_ns()
            completed_at = _utc_iso(self._wall_clock)
            sample = {
                "identity": {
                    "device_id": cfg.id,
                    "firmware_version": cfg.firmware_version,
                    "measurement_point": cfg.measurement_point,
                    "phase_mapping": cfg.phase_mapping,
                    "sign_convention": cfg.sign_convention,
                    "transport": "modbus_tcp_fc03",
                    "register_map": cfg.register_map,
                    "acquisition_owner": SERVICE_NAME,
                },
                "cycle_id": cycle_id,
                "started_at": started_at,
                "completed_at": completed_at,
                "started_monotonic_ns": started_mono_ns,
                "completed_monotonic_ns": completed_mono_ns,
                "cycle_span_ms": (completed_mono_ns - started_mono_ns) / 1e6,
                "schedule_lag_ms": float(schedule_lag_ms),
                "quality": quality,
                "warnings": list(warnings),
                "phases": {phase: blocks[phase]
                           for phase in ("A", "B", "C")},
                "total": blocks["TOTAL"],
                "derived": derived,
            }
            with self._lock:
                previous_state = self._state
                previous_failures = self._consecutive_failures
                if previous_failures > 0:
                    self._reconnects += 1
                    self._last_recovery_at = completed_at
                self._consecutive_failures = 0
                self._last_success_at = completed_at
                self._last_attempt_outcome = "success"
                self._latest_sample = copy.deepcopy(sample)
                self._latest_mono = self._clock()
                if quality == "DEGRADED":
                    self._degraded_cycles += 1
                    self._state = "DEGRADED"
                else:
                    self._valid_cycles += 1
                    self._state = "ONLINE"
                state = self._state
            if previous_failures > 0:
                self._emit("emonio_measurement_recovered", "info", {
                    "device_id": cfg.id,
                    "cycle_id": cycle_id,
                    "previous_failures": previous_failures,
                    "quality": quality,
                    "state": state,
                    "read_only": True,
                })
            elif previous_state not in ("ONLINE", "DEGRADED"):
                self._emit("emonio_measurement_online", "info", {
                    "device_id": cfg.id,
                    "cycle_id": cycle_id,
                    "quality": quality,
                    "state": state,
                    "read_only": True,
                })
            return True
        except Exception as exc:
            kind = self._failure_kind(exc)
            detail = str(exc) or type(exc).__name__
            failure = {
                "cycle_id": cycle_id,
                "block": current_block,
                "kind": kind,
                "detail": detail[:300],
                "occurred_at": _utc_iso(self._wall_clock),
            }
            if isinstance(exc, EmonioModbusException):
                failure["exception_code"] = exc.exception_code
            try:
                with self._lock:
                    client = self._client
                if client is not None:
                    client.close()
            except Exception:
                pass
            with self._lock:
                previous_state = self._state
                self._failed_cycles += 1
                self._consecutive_failures += 1
                if kind == "TIMEOUT":
                    self._timeouts += 1
                elif kind == "PROTOCOL":
                    self._protocol_errors += 1
                elif kind == "MODBUS_EXCEPTION":
                    self._modbus_exceptions += 1
                elif kind == "DECODE":
                    self._decode_errors += 1
                elif kind == "INTERNAL":
                    self._internal_errors += 1
                else:
                    self._transport_errors += 1
                self._state = "OFFLINE"
                self._last_attempt_outcome = "failed"
                self._last_failure = dict(failure)
                consecutive = self._consecutive_failures
            if previous_state not in ("OFFLINE",) or consecutive == 1:
                self._emit("emonio_measurement_failed", "warning", {
                    "device_id": cfg.id,
                    **failure,
                    "consecutive_failures": consecutive,
                    "read_only": True,
                    "physical_write_capability": False,
                })
            return False

    def snapshot(self) -> dict[str, Any]:
        """Return the latest read-only snapshot without any network or file I/O."""
        with self._lock:
            cfg = self._config
            configured = cfg is not None
            enabled = bool(cfg is not None and getattr(cfg, "enabled", False))
            now = self._clock()
            latest = copy.deepcopy(self._latest_sample)
            sample_age = (None if self._latest_mono is None else
                          round(max(0.0, now - self._latest_mono), 3))
            raw_state = self._state
            max_age = float(cfg.max_age_s) if cfg is not None else None
            if not configured:
                state = "DISABLED"
                stale_reason = "not_configured"
            elif not enabled:
                state = "DISABLED"
                stale_reason = "disabled_by_configuration"
            elif self._closed:
                state = "STOPPED"
                stale_reason = "worker_stopped"
            elif raw_state == "OFFLINE":
                state = "OFFLINE"
                stale_reason = "communication_failed"
            elif latest is not None and sample_age is not None and \
                    max_age is not None and sample_age > max_age and \
                    raw_state in ("ONLINE", "DEGRADED", "STARTING"):
                state = "STALE"
                stale_reason = "max_age_exceeded"
            elif latest is None:
                state = raw_state
                stale_reason = "no_sample"
            else:
                state = raw_state
                if sample_age is not None and max_age is not None and \
                        sample_age > max_age:
                    stale_reason = "max_age_exceeded"
                elif state not in ("ONLINE", "DEGRADED"):
                    stale_reason = "not_online"
                else:
                    stale_reason = None
            fresh = bool(
                configured and enabled and not self._closed and
                latest is not None and state in ("ONLINE", "DEGRADED") and
                sample_age is not None and max_age is not None and
                sample_age <= max_age)
            stale = bool(latest is not None and not fresh)
            if not fresh and stale_reason is None:
                stale_reason = "not_fresh"
            client = self._client
            assigned = None
            if cfg is not None:
                assigned = {
                    "id": cfg.id,
                    "address": cfg.address,
                    "port": cfg.port,
                    "unit_id": cfg.unit_id,
                    "firmware_version": cfg.firmware_version,
                    "measurement_point": cfg.measurement_point,
                    "phase_mapping": cfg.phase_mapping,
                    "sign_convention": cfg.sign_convention,
                }
            communication = None
            if cfg is not None:
                communication = {
                    "transport": "modbus_tcp_fc03",
                    "read_only": True,
                    "poll_interval_s": cfg.poll_interval_s,
                    "timeout_s": cfg.timeout_s,
                    "max_age_s": cfg.max_age_s,
                    "reconnect_backoff_s": list(cfg.reconnect_backoff_s),
                    "register_map": cfg.register_map,
                    "register_count": EMONIO_REGISTER_COUNT,
                    "word_order": "CDAB",
                    "block_bases": {name: base for name, base in EMONIO_BLOCKS},
                    "fields": {name: offset for name, offset in EMONIO_FIELDS},
                }
            successful = self._valid_cycles + self._degraded_cycles
            return {
                "contract": EMONIO_MEASUREMENT_CONTRACT,
                "service": SERVICE_NAME,
                "service_version": VERSION,
                "acquisition_owner": SERVICE_NAME,
                "configured": configured,
                "enabled": enabled,
                "transport": "modbus_tcp_fc03",
                "read_only": True,
                "physical_write_capability": False,
                "physical_transmission": False,
                "single_assigned_device": True,
                "state": state,
                "fresh": fresh,
                "stale": stale,
                "stale_reason": stale_reason,
                "sample_age_s": sample_age,
                "worker_running": self.worker_alive,
                "assigned_device": assigned,
                "communication": communication,
                "acquisition": {
                    "cycle_id": self._cycle_id,
                    "cycles_total": self._cycles_total,
                    "successful_cycles": successful,
                    "valid_cycles": self._valid_cycles,
                    "degraded_cycles": self._degraded_cycles,
                    "failed_cycles": self._failed_cycles,
                    "timeouts": self._timeouts,
                    "transport_errors": self._transport_errors,
                    "protocol_errors": self._protocol_errors,
                    "modbus_exceptions": self._modbus_exceptions,
                    "decode_errors": self._decode_errors,
                    "internal_errors": self._internal_errors,
                    "connections_opened": int(
                        getattr(client, "connections_opened", 0) or 0),
                    "reconnects": self._reconnects,
                    "consecutive_failures": self._consecutive_failures,
                    "last_attempt_outcome": self._last_attempt_outcome,
                    "last_attempt_at": self._last_attempt_at,
                    "last_success_at": self._last_success_at,
                    "last_recovery_at": self._last_recovery_at,
                    "last_failure": (copy.deepcopy(self._last_failure)
                                     if self._last_failure else None),
                },
                "latest_sample": latest,
            }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            thread = self._thread
            client = self._client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if thread is not None and thread.ident is not None and \
                thread is not threading.current_thread():
            timeout = 2.0
            cfg = self._config
            if cfg is not None:
                timeout = max(2.0, min(10.0, float(cfg.timeout_s) + 2.0))
            thread.join(timeout=timeout)
        with self._lock:
            if self._thread is thread and not (thread and thread.is_alive()):
                self._thread = None
