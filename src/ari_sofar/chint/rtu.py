"""Passive Modbus RTU observation.

This module parses bytes that an external receive-only tap already captured.
It never constructs a request, opens a writable serial handle or exposes a
transmit method. Request/response association is observational only: a matched
pair is evidence of traffic seen on the bus, not proof of successful meter
function outside the observed exchange.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable


def crc16(data: bytes) -> int:
    """Modbus CRC-16, polynomial 0xA001, initial value 0xFFFF."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def crc_bytes(data: bytes) -> bytes:
    return crc16(data).to_bytes(2, "little")


@dataclass(frozen=True)
class ParsedFrame:
    seq: int
    direction: str
    observed_at: datetime
    raw: bytes
    status: str
    crc_valid: bool
    slave: int | None = None
    function_code: int | None = None
    start_address: int | None = None
    register_count: int | None = None
    byte_count: int | None = None
    words: tuple[int, ...] | None = None
    exception_code: int | None = None
    error: str | None = None

    @property
    def raw_hex(self) -> str:
        return self.raw.hex(" ").upper()


@dataclass(frozen=True)
class Exchange:
    request: ParsedFrame | None
    response: ParsedFrame | None
    outcome: str
    exception_code: int | None = None
    start_address: int | None = None
    register_count: int | None = None
    duplicate: bool = False
    error: str | None = None
    latency_ms: float | None = None

    @property
    def meter_id_slave(self) -> int | None:
        frame = self.request or self.response
        return frame.slave if frame else None


def _words(data: bytes) -> tuple[int, ...]:
    if len(data) % 2:
        raise ValueError("Odd FC03 response byte count")
    return tuple(int.from_bytes(data[index:index + 2], "big")
                 for index in range(0, len(data), 2))


def parse_frame(direction: str, observed_at: datetime, raw: bytes,
                seq: int = 0) -> ParsedFrame:
    """Parse one candidate frame without ever repairing its bytes."""
    if direction not in ("request", "response"):
        raise ValueError("direction must be request or response")
    raw = bytes(raw)
    if not raw:
        return ParsedFrame(seq, direction, observed_at, raw, "partial", False,
                           error="empty frame")
    slave = raw[0]
    if len(raw) < 2:
        return ParsedFrame(seq, direction, observed_at, raw, "partial", False,
                           slave=slave, error="missing function code")
    function_code = raw[1]
    base_function = function_code & 0x7F

    if direction == "request":
        if base_function != 3:
            return ParsedFrame(seq, direction, observed_at, raw, "malformed", False,
                               slave=slave, function_code=function_code,
                               error="unsupported or unobservable function code")
        if len(raw) < 8:
            return ParsedFrame(seq, direction, observed_at, raw, "partial", False,
                               slave=slave, function_code=function_code,
                               error="short FC03 request")
        if len(raw) > 8:
            return ParsedFrame(seq, direction, observed_at, raw, "malformed", False,
                               slave=slave, function_code=function_code,
                               error="trailing bytes after FC03 request")
        start = int.from_bytes(raw[2:4], "big")
        count = int.from_bytes(raw[4:6], "big")
        crc_ok = crc16(raw[:-2]) == int.from_bytes(raw[-2:], "little")
        return ParsedFrame(seq, direction, observed_at, raw,
                           "complete" if crc_ok else "crc_error", crc_ok,
                           slave=slave, function_code=function_code,
                           start_address=start, register_count=count,
                           error=None if crc_ok else "CRC mismatch")

    if function_code & 0x80:
        if len(raw) < 5:
            return ParsedFrame(seq, direction, observed_at, raw, "partial", False,
                               slave=slave, function_code=function_code,
                               error="short exception response")
        crc_ok = crc16(raw[:-2]) == int.from_bytes(raw[-2:], "little")
        extra = len(raw) > 5
        return ParsedFrame(seq, direction, observed_at, raw,
                           ("malformed" if extra else
                            "complete" if crc_ok else "crc_error"), crc_ok,
                           slave=slave, function_code=function_code,
                           exception_code=raw[2],
                           error=("trailing bytes after exception response" if extra
                                  else None if crc_ok else "CRC mismatch"))
    if base_function != 3:
        return ParsedFrame(seq, direction, observed_at, raw, "malformed", False,
                           slave=slave, function_code=function_code,
                           error="unsupported or unobservable function code")
    if len(raw) < 3:
        return ParsedFrame(seq, direction, observed_at, raw, "partial", False,
                           slave=slave, function_code=function_code,
                           error="short FC03 response")
    byte_count = raw[2]
    expected = 5 + byte_count
    if byte_count % 2 or byte_count > 250:
        return ParsedFrame(seq, direction, observed_at, raw, "malformed", False,
                           slave=slave, function_code=function_code,
                           byte_count=byte_count,
                           error="invalid FC03 byte count")
    if len(raw) < expected:
        return ParsedFrame(seq, direction, observed_at, raw, "partial", False,
                           slave=slave, function_code=function_code,
                           byte_count=byte_count,
                           error="short FC03 response payload")
    if len(raw) > expected:
        return ParsedFrame(seq, direction, observed_at, raw, "malformed", False,
                           slave=slave, function_code=function_code,
                           byte_count=byte_count,
                           error="trailing bytes after FC03 response")
    crc_ok = crc16(raw[:-2]) == int.from_bytes(raw[-2:], "little")
    words = _words(raw[3:-2])
    return ParsedFrame(seq, direction, observed_at, raw,
                       "complete" if crc_ok else "crc_error", crc_ok,
                       slave=slave, function_code=function_code,
                       byte_count=byte_count,
                       words=words if crc_ok else None,
                       error=None if crc_ok else "CRC mismatch")


def _expected_length(direction: str, buffer: bytearray) -> int | None:
    if len(buffer) < 2:
        return None
    function_code = buffer[1]
    if direction == "request":
        return 8 if (function_code & 0x7F) == 3 and not function_code & 0x80 else None
    if function_code & 0x80:
        return 5
    if (function_code & 0x7F) != 3:
        return None
    if len(buffer) < 3:
        return None
    byte_count = buffer[2]
    if byte_count % 2 or byte_count > 250:
        return None
    return 5 + byte_count


@dataclass
class _Pending:
    request: ParsedFrame
    duplicate: bool


class PassiveRtuReceiver:
    """Receive-only observation pipeline with no transmission method.

    Bytes must come from an external tap. A local decode/framing failure is
    recorded as communication evidence, never converted into a physical meter
    failure or a fabricated measurement.
    """

    def __init__(self, *, inter_frame_gap_s: float = 0.05,
                 response_timeout_s: float = 0.5,
                 duplicate_window_s: float = 0.5):
        if inter_frame_gap_s <= 0 or response_timeout_s <= 0 or duplicate_window_s < 0:
            raise ValueError("invalid passive timing configuration")
        self.inter_frame_gap_s = inter_frame_gap_s
        self.response_timeout_s = response_timeout_s
        self.duplicate_window_s = duplicate_window_s
        self._buffers: dict[str, tuple[bytearray, datetime]] = {}
        self._pending: list[_Pending] = []
        self.frames: list[ParsedFrame] = []
        self.exchanges: list[Exchange] = []
        self._sequence = 0

    def _next_seq(self) -> int:
        self._sequence += 1
        return self._sequence

    def feed(self, observed_at: datetime, direction: str,
             data: bytes) -> tuple[list[ParsedFrame], list[Exchange]]:
        """Accept one timestamped byte chunk from a receive-only source."""
        if direction not in ("request", "response"):
            raise ValueError("direction must be request or response")
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("data must be bytes")
        before_frames, before_exchanges = len(self.frames), len(self.exchanges)
        buffer, last_at = self._buffers.get(direction, (bytearray(), observed_at))
        if buffer and (observed_at - last_at).total_seconds() > self.inter_frame_gap_s:
            self._flush_buffer(direction, observed_at)
            buffer = bytearray()
        buffer.extend(data)
        self._buffers[direction] = (buffer, observed_at)
        self._consume(direction, observed_at, final=False)
        self.expire(observed_at)
        return (self.frames[before_frames:], self.exchanges[before_exchanges:])

    def _consume(self, direction: str, at: datetime, *, final: bool):
        if direction not in self._buffers:
            return
        buffer, _ = self._buffers[direction]
        while buffer:
            expected = _expected_length(direction, buffer)
            if expected is None:
                # An unknown function cannot be length-delimited. Keep bytes
                # until the next silent gap or the end of the capture.
                if len(buffer) < 8 and not final:
                    return
                self._emit(direction, at, bytes(buffer))
                buffer.clear()
                return
            if len(buffer) < expected:
                if final:
                    self._emit(direction, at, bytes(buffer))
                    buffer.clear()
                return
            raw = bytes(buffer[:expected])
            del buffer[:expected]
            self._emit(direction, at, raw)

    def _flush_buffer(self, direction: str, at: datetime):
        buffer, _ = self._buffers.get(direction, (bytearray(), at))
        if buffer:
            self._emit(direction, at, bytes(buffer))
            buffer.clear()

    def _emit(self, direction: str, at: datetime, raw: bytes):
        frame = parse_frame(direction, at, raw, self._next_seq())
        self.frames.append(frame)
        self._associate(frame)

    def _associate(self, frame: ParsedFrame):
        if frame.direction == "request":
            duplicate = any(
                pending.request.slave == frame.slave and
                pending.request.function_code == frame.function_code and
                pending.request.raw == frame.raw and
                abs((frame.observed_at - pending.request.observed_at).total_seconds())
                <= self.duplicate_window_s
                for pending in self._pending)
            duplicate = duplicate or any(
                previous.direction == "request" and previous.raw == frame.raw and
                previous.slave == frame.slave and
                previous.function_code == frame.function_code and
                previous is not frame and
                abs((frame.observed_at - previous.observed_at).total_seconds())
                <= self.duplicate_window_s
                for previous in self.frames[-25:])
            self._pending.append(_Pending(frame, duplicate))
            return
        self.expire(frame.observed_at)
        candidates = [pending for pending in self._pending
                      if pending.request.slave == frame.slave and
                      (pending.request.function_code == frame.function_code or
                       (frame.function_code or 0) & 0x80 and
                       pending.request.function_code ==
                       ((frame.function_code or 0) & 0x7F))]
        match = None
        if candidates and frame.words is not None:
            # A serial master should not issue a later request before the
            # previous response, but a missing response can leave stale
            # pending entries. Match by the response payload length first.
            exact = [pending for pending in candidates
                     if pending.request.register_count == len(frame.words)]
            match = exact[0] if exact else None
        if match is None and candidates:
            match = candidates[0]
        if match is None:
            self.exchanges.append(Exchange(None, frame, "unmatched_response",
                                           duplicate=False,
                                           error="no observed request matched this response"))
            return
        self._pending.remove(match)
        request = match.request
        if request.status == "crc_error":
            outcome = "request_crc_error"
        elif frame.status == "crc_error":
            outcome = "response_crc_error"
        elif frame.status == "malformed":
            outcome = "malformed_response"
        elif frame.status == "partial":
            outcome = "partial_response"
        elif (frame.function_code or 0) & 0x80:
            outcome = "exception"
        elif (request.start_address is None or request.register_count is None or
              frame.words is None or len(frame.words) != request.register_count):
            outcome = "length_mismatch"
        else:
            outcome = "success"
        latency = (frame.observed_at - request.observed_at).total_seconds() * 1000.0
        self.exchanges.append(Exchange(
            request, frame, outcome,
            exception_code=frame.exception_code,
            start_address=request.start_address,
            register_count=request.register_count,
            duplicate=match.duplicate,
            latency_ms=latency if latency >= 0 else None,
            error=None if outcome in ("success", "exception")
            else frame.error or request.error or "response did not satisfy the request"))

    def expire(self, now: datetime | None = None):
        """Close pending requests whose observed response window has elapsed."""
        if not self._pending:
            return
        now = now or max((frame.observed_at for frame in self.frames), default=None)
        if now is None:
            return
        remaining = []
        for pending in self._pending:
            if (now - pending.request.observed_at).total_seconds() > self.response_timeout_s:
                self.exchanges.append(Exchange(
                    pending.request, None, "timeout",
                    start_address=pending.request.start_address,
                    register_count=pending.request.register_count,
                    duplicate=pending.duplicate,
                    error="no response observed within the passive timeout"))
            else:
                remaining.append(pending)
        self._pending = remaining

    def flush(self, at: datetime | None = None):
        """Flush partial buffers and close remaining pending requests."""
        at = at or max((last for _, last in self._buffers.values()),
                       default=None) or max(
                           (frame.observed_at for frame in self.frames), default=None)
        if at is None:
            return
        for direction in tuple(self._buffers):
            self._flush_buffer(direction, at)
        self._consume("request", at, final=True)
        self._consume("response", at, final=True)
        self.expire(at + _seconds(self.response_timeout_s + 1))

    @property
    def pending_request_count(self) -> int:
        return len(self._pending)

    def diagnostics(self) -> dict:
        frames = self.frames
        exchanges = self.exchanges
        return {
            "frames": len(frames),
            "requests": sum(f.direction == "request" for f in frames),
            "responses": sum(f.direction == "response" for f in frames),
            "crc_errors": sum(f.status == "crc_error" for f in frames),
            "malformed_frames": sum(f.status == "malformed" for f in frames),
            "partial_frames": sum(f.status == "partial" for f in frames),
            "exchanges": len(exchanges),
            "successful_exchanges": sum(e.outcome == "success" for e in exchanges),
            "exceptions": sum(e.outcome == "exception" for e in exchanges),
            "timeouts": sum(e.outcome == "timeout" for e in exchanges),
            "unmatched_responses": sum(e.outcome == "unmatched_response"
                                       for e in exchanges),
            "length_mismatches": sum(e.outcome == "length_mismatch"
                                     for e in exchanges),
            "duplicates": sum(e.duplicate for e in exchanges),
            "pending_requests": self.pending_request_count,
            "passive_receive_only": True,
            "transmit_capability": "absent",
        }


class ReceiveOnlyTap:
    """Thin adapter for a read-only byte source.

    The wrapped object must expose ``read``. ``write`` is refused here as a
    second structural barrier; passive operation does not require or open a
    writable serial handle.
    """

    def __init__(self, source):
        self._source = source

    def read(self, size: int = 1) -> bytes:
        return self._source.read(size)

    def write(self, data: bytes):
        raise PermissionError("passive receive-only interface: transmission is disabled")


def _seconds(value: float):
    from datetime import timedelta
    return timedelta(seconds=value)


def iter_capture_records(records: Iterable[dict]):
    """Validate a replay record without transmitting anything."""
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Capture record must be an object")
        direction = record.get("direction")
        if direction not in ("request", "response"):
            raise ValueError("Capture direction must be request or response")
        at = record.get("observed_at")
        if isinstance(at, str):
            at = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if not isinstance(at, datetime) or at.tzinfo is None:
            raise ValueError("Capture timestamp requires a UTC offset")
        raw_hex = record.get("hex")
        if not isinstance(raw_hex, str):
            raise ValueError("Capture frame requires a hex string")
        raw = bytes.fromhex(raw_hex.replace(" ", ""))
        yield at, direction, raw
