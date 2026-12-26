"""Bounded, owner-only, hash-chained local event journal for the controller."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

from . import CONTROLLER_CONTRACT, VERSION


def _utc_iso(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _safe_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _safe_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_json(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)


class EventLog:
    """Append-only JSONL segments bounded by size, file count and optional fsync."""

    def __init__(self, directory: str | Path, *, max_bytes: int = 8 * 1024 * 1024,
                 max_files: int = 8, fsync: bool = True,
                 wall_clock: Callable[[], datetime] | None = None,
                 monotonic_clock: Callable[[], float] | None = None):
        if max_bytes < 128 or max_files < 1:
            raise ValueError("Invalid event log bounds")
        self.directory = Path(directory).expanduser()
        self.max_bytes = int(max_bytes)
        self.max_files = int(max_files)
        self.fsync = bool(fsync)
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._monotonic_clock = monotonic_clock or (lambda: 0.0)
        self._lock = threading.RLock()
        self._sequence = 0
        self._last_hash = "0" * 64
        self._directory_created = False
        self._load_tail()

    def _segment_path(self, index: int) -> Path:
        return self.directory / f"events-{index:06d}.jsonl"

    def _segments(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        return sorted(self.directory.glob("events-*.jsonl"),
                      key=lambda path: path.name)

    def _load_tail(self) -> None:
        segments = self._segments()
        if not segments:
            return
        try:
            with segments[-1].open("r", encoding="utf-8") as stream:
                lines = [line for line in stream.read().splitlines() if line]
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("sequence"), int):
                    self._sequence = row["sequence"]
                    if isinstance(row.get("hash"), str):
                        self._last_hash = row["hash"]
                    return
        except OSError:
            return

    def _ensure_directory(self) -> None:
        if self._directory_created and self.directory.is_dir():
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            self.directory.chmod(0o700)
        except OSError:
            pass
        self._directory_created = True

    def _active_segment(self) -> Path:
        segments = self._segments()
        if not segments:
            return self._segment_path(1)
        return segments[-1]

    def _rotate_if_needed(self, path: Path, next_line_bytes: int) -> Path:
        try:
            size = path.stat().st_size if path.exists() else 0
        except OSError:
            size = 0
        if size == 0 or size + next_line_bytes <= self.max_bytes:
            return path
        segments = self._segments()
        if segments:
            last_index = int(segments[-1].stem.split("-")[1])
        else:
            last_index = 0
        new_path = self._segment_path(last_index + 1)
        # Enforce file count bound before writing the new segment.
        all_paths = segments + [new_path]
        while len(all_paths) > self.max_files:
            oldest = all_paths.pop(0)
            try:
                oldest.unlink()
            except OSError:
                pass
        return new_path

    def append(self, event: str, *, severity: str = "info",
               details: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._ensure_directory()
            timestamp = _utc_iso(self._wall_clock)
            next_sequence = self._sequence + 1
            base = {
                "contract": CONTROLLER_CONTRACT,
                "service_version": VERSION,
                "sequence": next_sequence,
                "timestamp": timestamp,
                "monotonic_s": round(float(self._monotonic_clock()), 6),
                "event": str(event),
                "severity": str(severity),
                "details": _safe_json(dict(details or {})),
                "prev_hash": self._last_hash,
            }
            digest = hashlib.sha256(_canonical(base).encode("utf-8")).hexdigest()
            record = dict(base)
            record["hash"] = digest
            line = json.dumps(record, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=True) + "\n"
            encoded = line.encode("utf-8")
            if len(encoded) > self.max_bytes:
                # Truncate oversized detail rather than cross the segment bound.
                record["details"] = {"truncated": True}
                base["details"] = {"truncated": True}
                digest = hashlib.sha256(_canonical(base).encode("utf-8")).hexdigest()
                record["hash"] = digest
                line = json.dumps(record, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=True) + "\n"
                encoded = line.encode("utf-8")
            path = self._active_segment()
            path = self._rotate_if_needed(path, len(encoded))
            fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            try:
                os.write(fd, encoded)
                if self.fsync:
                    os.fsync(fd)
            finally:
                os.close(fd)
            try:
                path.chmod(0o600)
            except OSError:
                pass
            self._sequence = next_sequence
            self._last_hash = record["hash"]
            return record

    def read(self, *, limit: int = 200, after_sequence: int | None = None,
             before_sequence: int | None = None,
             newest_first: bool = False) -> list[dict[str, Any]]:
        """Read bounded retained events with optional stable sequence cursors.

        Sequences are monotonically increasing across rotated segments.  The
        reader never fabricates missing rows: if older segments were pruned,
        the returned sequence range simply starts later and callers can report
        the retained gap explicitly.
        """
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        limit = max(1, min(limit, 1000))
        for name, value in (("after_sequence", after_sequence),
                            ("before_sequence", before_sequence)):
            if value is not None and (
                    isinstance(value, bool) or not isinstance(value, int) or
                    value < 0):
                raise ValueError(f"{name} must be a non-negative integer")
        from collections import deque
        with self._lock:
            rows: deque[dict[str, Any]] = deque(maxlen=limit)
            for path in self._segments():
                try:
                    with path.open("r", encoding="utf-8") as stream:
                        lines = stream.read().splitlines()
                except OSError:
                    continue
                for line in lines:
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    sequence = row.get("sequence")
                    if isinstance(sequence, int):
                        if after_sequence is not None and sequence <= after_sequence:
                            continue
                        if before_sequence is not None and sequence >= before_sequence:
                            continue
                    rows.append(row)
            result = list(rows)
            if newest_first:
                result.reverse()
            return result

    def storage_bytes(self) -> int:
        total = 0
        for path in self._segments():
            try:
                total += path.stat().st_size
            except OSError:
                pass
        return total

    @property
    def last_hash(self) -> str:
        with self._lock:
            return self._last_hash

    @property
    def sequence(self) -> int:
        with self._lock:
            return self._sequence
