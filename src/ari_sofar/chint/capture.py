"""Bounded receive-only CHINT DTSU666 passive capture utility.

The utility reads bytes from an already isolated, hardware receive-only tap
(or a file/pipe replay source).  It never opens a writable serial handle,
never constructs Modbus requests and never transmits bytes.  Captured frames
are written as timestamped JSONL records in the exact format accepted by the
existing CHINT replay pipeline::

    {"observed_at": "...+00:00", "direction": "request|response", "hex": "..."}

A companion raw-chunk JSONL preserves every read byte before frame
reconstruction, including malformed or unclassified traffic.  Capture is
bounded by time, frame count and byte count; the hard maxima match the
physical-integration procedure (10 minutes / 500 frames).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import select
import sys
from typing import Callable, Iterable

from .rtu import parse_frame

MAX_CAPTURE_SECONDS = 600.0
MAX_CAPTURE_FRAMES = 500
MAX_CAPTURE_BYTES = 16 * 1024 * 1024


class CaptureError(RuntimeError):
    """Invalid capture configuration or source error."""


@dataclass(frozen=True)
class CaptureLimits:
    max_seconds: float = MAX_CAPTURE_SECONDS
    max_frames: int = MAX_CAPTURE_FRAMES
    max_bytes: int = 1024 * 1024
    inter_frame_gap_s: float = 0.02
    read_timeout_s: float = 0.2

    def validate(self) -> None:
        if not 0 < float(self.max_seconds) <= MAX_CAPTURE_SECONDS:
            raise ValueError(
                f"max_seconds must be in (0, {MAX_CAPTURE_SECONDS:g}]")
        if not 0 < int(self.max_frames) <= MAX_CAPTURE_FRAMES:
            raise ValueError(
                f"max_frames must be in (0, {MAX_CAPTURE_FRAMES}]")
        if not 0 < int(self.max_bytes) <= MAX_CAPTURE_BYTES:
            raise ValueError(
                f"max_bytes must be in (0, {MAX_CAPTURE_BYTES}]")
        if not 0 < float(self.inter_frame_gap_s) <= 5.0:
            raise ValueError("inter_frame_gap_s must be in (0, 5]")
        if not 0 < float(self.read_timeout_s) <= 5.0:
            raise ValueError("read_timeout_s must be in (0, 5]")


class ReceiveOnlyByteSource:
    """Read-only byte source with no transmit method.

    A ``write`` method is deliberately defined only to raise ``PermissionError``
    so accidental calls fail structurally and visibly; no transport or serial
    write API is ever invoked by this module.
    """

    def read_chunk(self, timeout_s: float, size: int = 4096) -> bytes | None:
        raise NotImplementedError

    def read(self, size: int = 1) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def write(self, data: bytes):  # pragma: no cover - structural refusal
        raise PermissionError("receive-only capture source: transmission is disabled")

    def send(self, data: bytes):  # pragma: no cover - structural refusal
        raise PermissionError("receive-only capture source: transmission is disabled")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


class ReadOnlyFdSource(ReceiveOnlyByteSource):
    """Read an already-isolated serial/path source through an O_RDONLY fd.

    Serial parameters are optional and configure *input* termios settings only;
    no write or flush-output operation is ever called.  Hardware TX must be
    physically disabled before using this with a real RS485 tap.
    """

    def __init__(self, path: str, *, fd: int | None = None, close_fd: bool = True):
        self.path = str(path)
        self._close_fd = bool(close_fd)
        self._closed = False
        if fd is None:
            if self.path == "-":
                self._fd = sys.stdin.buffer.fileno()
                self._close_fd = False
            else:
                flags = os.O_RDONLY | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_NONBLOCK", 0)
                try:
                    self._fd = os.open(self.path, flags)
                except OSError as exc:
                    raise CaptureError(f"cannot open read-only source: {exc}") from exc
        else:
            self._fd = int(fd)

    @property
    def fileno(self) -> int:
        return self._fd

    def configure_tty(self, *, baud: int | None = None, parity: str | None = None,
                      bytesize: int | None = None, stopbits: int | None = None) -> None:
        if all(value is None for value in (baud, parity, bytesize, stopbits)):
            return
        try:
            import termios
        except ImportError as exc:  # pragma: no cover - non-POSIX
            raise CaptureError("termios is unavailable on this platform") from exc
        if baud is None or parity is None or bytesize is None or stopbits is None:
            raise ValueError("configure_tty requires baud, parity, bytesize and stopbits together")
        baud_map = {
            1200: termios.B1200, 2400: termios.B2400, 4800: termios.B4800,
            9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
            57600: termios.B57600, 115200: termios.B115200,
        }
        if baud not in baud_map:
            raise ValueError(f"unsupported baud rate: {baud}")
        if parity not in ("N", "E", "O"):
            raise ValueError("parity must be N, E or O")
        if bytesize not in (5, 6, 7, 8):
            raise ValueError("bytesize must be 5..8")
        if stopbits not in (1, 2):
            raise ValueError("stopbits must be 1 or 2")
        try:
            attrs = termios.tcgetattr(self._fd)
        except OSError as exc:
            raise CaptureError(f"source is not a configurable tty: {exc}") from exc
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        # Raw input: no software flow control, no translation; output flags are
        # left untouched because this module never transmits.
        iflag &= ~(termios.IXON | termios.IXOFF | termios.IXANY |
                   termios.ICRNL | termios.INLCR | termios.IGNCR |
                   termios.ISTRIP | termios.BRKINT | termios.PARMRK)
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.PARODD |
                   termios.CSTOPB | termios.CRTSCTS)
        cflag |= termios.CREAD | termios.CLOCAL
        cflag |= {5: termios.CS5, 6: termios.CS6, 7: termios.CS7, 8: termios.CS8}[bytesize]
        if parity in ("E", "O"):
            cflag |= termios.PARENB
            if parity == "O":
                cflag |= termios.PARODD
        if stopbits == 2:
            cflag |= termios.CSTOPB
        speed = baud_map[baud]
        termios.tcsetattr(self._fd, termios.TCSANOW,
                          [iflag, oflag, cflag, lflag, speed, speed, cc])

    def read_chunk(self, timeout_s: float, size: int = 4096) -> bytes | None:
        if self._closed:
            return b""
        try:
            ready, _, _ = select.select([self._fd], [], [], max(0.0, timeout_s))
        except (OSError, ValueError) as exc:
            raise CaptureError(f"capture source select failed: {exc}") from exc
        if not ready:
            return None
        try:
            data = os.read(self._fd, max(1, int(size)))
        except BlockingIOError:
            return None
        except OSError as exc:
            raise CaptureError(f"capture source read failed: {exc}") from exc
        return data

    def read(self, size: int = 1) -> bytes:
        data = os.read(self._fd, max(1, int(size)))
        return data

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._close_fd:
            try:
                os.close(self._fd)
            except OSError:
                pass


def open_read_only_source(path: str, *, baud: int | None = None,
                         parity: str | None = None, bytesize: int | None = None,
                         stopbits: int | None = None) -> ReadOnlyFdSource:
    source = ReadOnlyFdSource(path)
    try:
        source.configure_tty(baud=baud, parity=parity, bytesize=bytesize,
                             stopbits=stopbits)
    except BaseException:
        source.close()
        raise
    return source


class PassiveFrameAssembler:
    """Split a raw combined RS485 byte stream into timestamped RTU frames.

    Frames are extracted only when a complete CRC-valid request or response is
    visible.  Leftover bytes are flushed as unclassified evidence after the
    configured silent gap or at end of capture; raw bytes are always preserved
    by the capture utility's companion raw-chunk file.
    """

    def __init__(self, *, inter_frame_gap_s: float = 0.02,
                 max_buffer_bytes: int = 4096):
        if inter_frame_gap_s <= 0 or max_buffer_bytes <= 0:
            raise ValueError("invalid assembler timing/buffer limit")
        self.inter_frame_gap_s = float(inter_frame_gap_s)
        self.max_buffer_bytes = int(max_buffer_bytes)
        self._buffer = bytearray()
        self._last_at: datetime | None = None
        self._first_at: datetime | None = None

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def feed(self, observed_at: datetime, data: bytes) -> list[dict]:
        if observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware")
        data = bytes(data)
        emitted: list[dict] = []
        if not data:
            return emitted
        if (self._buffer and self._last_at is not None and
                (observed_at - self._last_at).total_seconds() >
                self.inter_frame_gap_s):
            emitted.extend(self._flush(self._last_at))
        if not self._buffer:
            self._first_at = observed_at
        self._last_at = observed_at
        self._buffer.extend(data)
        while self._buffer:
            extracted = self._try_extract(observed_at)
            if extracted is None:
                break
            emitted.append(extracted)
        if len(self._buffer) >= self.max_buffer_bytes:
            emitted.extend(self._flush(observed_at))
        return emitted

    def flush(self, at: datetime | None = None) -> list[dict]:
        if not self._buffer:
            return []
        when = at or self._last_at or self._first_at
        return self._flush(when)

    def _try_extract(self, at: datetime) -> dict | None:
        buf = self._buffer
        if len(buf) < 2:
            return None
        function = buf[1]
        base_function = function & 0x7F
        # A valid FC03 request has exactly 8 bytes and CRC over the first 6.
        if len(buf) >= 8 and base_function == 3 and not (function & 0x80):
            raw8 = bytes(buf[:8])
            parsed = parse_frame("request", at, raw8)
            if parsed.status == "complete" and parsed.crc_valid:
                del buf[:8]
                return self._record(at, "request", raw8, "crc_valid_request")
        # Responses: exception FC 0x83 (5 bytes) or FC03 with byte count.
        expected = None
        if function & 0x80:
            expected = 5
        elif base_function == 3 and len(buf) >= 3:
            byte_count = buf[2]
            if byte_count % 2 == 0 and 0 <= byte_count <= 250:
                expected = 5 + byte_count
        if expected is not None and len(buf) >= expected:
            raw = bytes(buf[:expected])
            parsed = parse_frame("response", at, raw)
            if parsed.status == "complete" and parsed.crc_valid:
                del buf[:expected]
                return self._record(at, "response", raw, "crc_valid_response")
        return None

    def _flush(self, at: datetime) -> list[dict]:
        if not self._buffer:
            return []
        raw = bytes(self._buffer)
        self._buffer.clear()
        self._first_at = None
        self._last_at = None
        if len(raw) < 2:
            return [self._record(at, "request", raw, "unclassified_short_frame")]
        function = raw[1]
        base_function = function & 0x7F
        # Best-effort direction only to preserve malformed bytes in the replay
        # stream; classification explicitly says this is not CRC-validated.
        if function & 0x80:
            direction = "response"
            classification = "unclassified_heuristic_exception"
        elif len(raw) == 8 and base_function == 3:
            direction = "request"
            classification = "unclassified_heuristic_request_length"
        elif base_function == 3 and len(raw) >= 5:
            direction = "response"
            classification = "unclassified_heuristic_response_length"
        else:
            direction = "request"
            classification = "unclassified_unknown_function"
        return [self._record(at, direction, raw, classification)]

    @staticmethod
    def _record(at: datetime, direction: str, raw: bytes,
                classification: str) -> dict:
        return {
            "observed_at": at.isoformat(),
            "direction": direction,
            "hex": raw.hex(" ").upper(),
            "classification": classification,
        }


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _source_read_chunk(source, timeout_s: float, size: int) -> bytes | None:
    if hasattr(source, "read_chunk"):
        try:
            return source.read_chunk(timeout_s, size)
        except TypeError:
            return source.read_chunk(timeout_s)
    # Minimal read-only file-like source: timeout is not applicable to
    # regular in-memory sources, but an empty read still means EOF.
    reader = getattr(source, "read", None)
    if reader is None:
        raise CaptureError("source exposes neither read_chunk nor read")
    try:
        data = reader(size)
    except TypeError:
        data = reader(size=size)
    return data


def capture_stream(source, output_path: str | Path, *,
                   raw_output_path: str | Path | None = None,
                   limits: CaptureLimits | None = None,
                   clock: Callable[[], datetime] | None = None,
                   source_label: str | None = None) -> dict:
    """Capture bounded receive-only bytes into replay-compatible JSONL."""
    limits = limits or CaptureLimits()
    limits.validate()
    clock = clock or _default_clock
    output_path = Path(output_path)
    if output_path.exists():
        raise CaptureError(f"capture output already exists: {output_path}")
    if raw_output_path is None:
        raw_output_path = Path(str(output_path) + ".raw.jsonl")
    raw_output_path = Path(raw_output_path)
    if raw_output_path.exists():
        raise CaptureError(f"raw capture output already exists: {raw_output_path}")
    if raw_output_path == output_path:
        raise ValueError("raw-output and output must be different paths")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    raw_output_path.parent.mkdir(parents=True, exist_ok=True)

    assembler = PassiveFrameAssembler(
        inter_frame_gap_s=limits.inter_frame_gap_s)
    started = clock()
    if started.tzinfo is None:
        raise ValueError("clock must return timezone-aware UTC timestamps")
    bytes_read = 0
    chunks_read = 0
    frames_written = 0
    by_direction = {"request": 0, "response": 0}
    unclassified = 0
    stopped_reason = "eof"
    pending_after_stop = 0

    def write_replay(handle, record: dict) -> bool:
        nonlocal frames_written, unclassified
        if frames_written >= limits.max_frames:
            return False
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        frames_written += 1
        direction = record["direction"]
        by_direction[direction] = by_direction.get(direction, 0) + 1
        if record.get("classification", "").startswith("unclassified"):
            unclassified += 1
        return True

    with output_path.open("x", encoding="utf-8") as out, \
            raw_output_path.open("x", encoding="utf-8") as raw_out:
        try:
            while True:
                now = clock()
                if (now - started).total_seconds() >= limits.max_seconds:
                    stopped_reason = "max_seconds"
                    break
                remaining_bytes = limits.max_bytes - bytes_read
                if remaining_bytes <= 0:
                    stopped_reason = "max_bytes"
                    break
                remaining_time = max(0.0, limits.max_seconds -
                                     (now - started).total_seconds())
                timeout = min(limits.read_timeout_s, max(0.05, remaining_time))
                data = _source_read_chunk(
                    source, timeout, min(4096, remaining_bytes))
                if data is None:
                    # Timeout or no data yet: also flush a stale partial frame.
                    if assembler.pending_bytes:
                        stamp = clock()
                        emitted = assembler.flush(stamp)
                        for record in emitted:
                            if not write_replay(out, record):
                                stopped_reason = "max_frames"
                                break
                        if stopped_reason == "max_frames":
                            break
                    continue
                data = bytes(data)
                if not data:
                    stopped_reason = "eof"
                    for record in assembler.flush(clock()):
                        if not write_replay(out, record):
                            stopped_reason = "max_frames"
                            break
                    break
                if len(data) > remaining_bytes:
                    data = data[:remaining_bytes]
                    hit_byte_limit = True
                else:
                    hit_byte_limit = False
                at = clock()
                chunks_read += 1
                bytes_read += len(data)
                raw_out.write(json.dumps({
                    "observed_at": at.isoformat(),
                    "hex": data.hex(" ").upper(),
                }, sort_keys=True) + "\n")
                raw_out.flush()
                for record in assembler.feed(at, data):
                    if not write_replay(out, record):
                        stopped_reason = "max_frames"
                        break
                if stopped_reason == "max_frames":
                    break
                if hit_byte_limit:
                    for record in assembler.flush(at):
                        if not write_replay(out, record):
                            stopped_reason = "max_frames"
                            break
                    if stopped_reason != "max_frames":
                        stopped_reason = "max_bytes"
                    break
        finally:
            pending_after_stop = assembler.pending_bytes
            close = getattr(source, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:
                    pass
            ended = clock()
    return {
        "contract": "chint_passive_capture_v1",
        "receive_only": True,
        "transmit_capability": "absent",
        "source_label": source_label,
        "output": str(output_path),
        "raw_output": str(raw_output_path),
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "limits": {
            "max_seconds": limits.max_seconds,
            "max_frames": limits.max_frames,
            "max_bytes": limits.max_bytes,
            "inter_frame_gap_s": limits.inter_frame_gap_s,
            "read_timeout_s": limits.read_timeout_s,
        },
        "bytes_read": bytes_read,
        "chunks_read": chunks_read,
        "frames_written": frames_written,
        "frames_by_direction": by_direction,
        "unclassified_frames": unclassified,
        "pending_bytes_after_stop": pending_after_stop,
        "stopped_reason": stopped_reason,
        "note": ("Receive-only passive capture; raw chunks are preserved before "
                 "frame reconstruction. No Modbus request or transmission was "
                 "performed by this utility."),
    }


def capture_records_from_chunks(chunks: Iterable[tuple[datetime, bytes]], *,
                                limits: CaptureLimits | None = None) -> dict:
    """Pure helper for tests/offline conversion of timestamped byte chunks.

    Returns replay records and raw chunks without any clock/IO dependency.
    """
    limits = limits or CaptureLimits()
    limits.validate()
    assembler = PassiveFrameAssembler(
        inter_frame_gap_s=limits.inter_frame_gap_s)
    records: list[dict] = []
    raw_chunks: list[dict] = []
    bytes_read = 0
    stopped_reason = "eof"
    first_at: datetime | None = None
    for at, data in chunks:
        if at.tzinfo is None:
            raise ValueError("chunk timestamp must be timezone-aware")
        if first_at is None:
            first_at = at
        if (at - first_at).total_seconds() >= limits.max_seconds:
            stopped_reason = "max_seconds"
            break
        if len(records) >= limits.max_frames:
            stopped_reason = "max_frames"
            break
        if bytes_read >= limits.max_bytes:
            stopped_reason = "max_bytes"
            break
        data = bytes(data)[:limits.max_bytes - bytes_read]
        if not data:
            continue
        raw_chunks.append({"observed_at": at.isoformat(),
                           "hex": data.hex(" ").upper()})
        bytes_read += len(data)
        for record in assembler.feed(at, data):
            if len(records) >= limits.max_frames:
                stopped_reason = "max_frames"
                break
            records.append(record)
        if stopped_reason == "max_frames":
            break
    if stopped_reason == "eof":
        for record in assembler.flush():
            if len(records) >= limits.max_frames:
                stopped_reason = "max_frames"
                break
            records.append(record)
    return {
        "records": records,
        "raw_chunks": raw_chunks,
        "bytes_read": bytes_read,
        "stopped_reason": stopped_reason,
        "pending_bytes_after_stop": assembler.pending_bytes,
        "receive_only": True,
        "transmit_capability": "absent",
    }
