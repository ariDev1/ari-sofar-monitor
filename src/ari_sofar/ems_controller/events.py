"""Bounded, owner-only, hash-chained local event journal for the controller."""
from __future__ import annotations

from collections import deque
import copy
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

    # Bounded recent-row cache for O(limit) tail/cursor reads.  The public
    # contract exposes at most 1000 rows per read; keeping a slightly larger
    # contiguous tail allows steady-state deltas and recent pagination without
    # opening or parsing historical segments.  Older cursors fall back to the
    # full retained scan.
    TAIL_CACHE_ROWS = 1024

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
        self._tail_rows: deque[dict[str, Any]] = deque(
            maxlen=self.TAIL_CACHE_ROWS)
        self._tail_complete = False
        self._recovery_report: dict[str, Any] = {
            "corruption_detected": False,
            "skipped_corrupt_lines": 0,
            "skipped_corrupt_bytes": 0,
            "truncated_tail_repaired": False,
            "truncated_tail_bytes": 0,
            "truncation_count": 0,
            "corrupt_tail_segment_rotated": False,
            "corrupt_tail_new_segments": 0,
            "new_segments_created": 0,
            "rotated_out_segments": 0,
            "segments_scanned": 0,
            "pending_tail_corruption": False,
            "pending_tail_kind": None,
            "pending_tail_bytes": 0,
            "last_recovery_action": None,
        }
        self._load_tail()

    def _segment_path(self, index: int) -> Path:
        return self.directory / f"events-{index:06d}.jsonl"

    def _segments(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        return sorted(self.directory.glob("events-*.jsonl"),
                      key=lambda path: path.name)

    @staticmethod
    def _valid_sequence(value: Any) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    @staticmethod
    def _valid_hash(value: Any) -> str | None:
        if not isinstance(value, str) or len(value) != 64:
            return None
        if any(ch not in "0123456789abcdef" for ch in value):
            return None
        return value

    @classmethod
    def _parse_row_line(cls, raw: bytes) -> dict[str, Any] | None:
        try:
            text = raw.decode("utf-8")
            row = json.loads(text)
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(row, dict):
            return None
        if row.get("contract") != CONTROLLER_CONTRACT:
            return None
        if cls._valid_sequence(row.get("sequence")) is None:
            return None
        chain_hash = cls._valid_hash(row.get("hash"))
        prev_hash = cls._valid_hash(row.get("prev_hash"))
        if chain_hash is None or prev_hash is None:
            return None
        payload = {key: value for key, value in row.items() if key != "hash"}
        try:
            expected = hashlib.sha256(
                _canonical(payload).encode("utf-8")).hexdigest()
        except (TypeError, ValueError):
            return None
        if chain_hash != expected:
            return None
        return row

    @staticmethod
    def _last_line_info(path: Path) -> dict[str, Any]:
        """Return a bounded description of the last physical line in a file."""
        try:
            size = path.stat().st_size
        except OSError:
            return {"state": "missing", "size": 0}
        if size <= 0:
            return {"state": "empty", "size": 0}
        try:
            with path.open("rb") as stream:
                stream.seek(size - 1)
                tail_byte = stream.read(1)
                if tail_byte != b"\n":
                    # Locate the last complete newline boundary without reading
                    # the entire active segment.
                    end = size
                    last_nl = -1
                    chunk = 65536
                    while end > 0:
                        start = max(0, end - chunk)
                        stream.seek(start)
                        data = stream.read(end - start)
                        index = data.rfind(b"\n")
                        if index != -1:
                            last_nl = start + index
                            break
                        end = start
                    truncate_to = last_nl + 1
                    return {
                        "state": "partial",
                        "size": size,
                        "truncate_to": truncate_to,
                        "partial_bytes": size - truncate_to,
                    }
                # Ends with a newline: inspect the final non-empty line.
                end = size - 1
                start = 0
                chunk = 65536
                found = False
                while end > 0:
                    start = max(0, end - chunk)
                    stream.seek(start)
                    data = stream.read(end - start)
                    index = data.rfind(b"\n")
                    if index != -1:
                        start = start + index + 1
                        found = True
                        break
                    end = start
                if not found:
                    start = 0
                stream.seek(start)
                line = stream.read(size - 1 - start)
        except OSError:
            return {"state": "missing", "size": 0}
        if not line.strip():
            return {"state": "clean", "size": size, "line_bytes": len(line)}
        row = EventLog._parse_row_line(line)
        if row is None:
            return {
                "state": "corrupt_complete",
                "size": size,
                "line_bytes": len(line) + 1,
            }
        return {
            "state": "clean",
            "size": size,
            "line_bytes": len(line) + 1,
            "sequence": row.get("sequence"),
        }

    def _load_tail(self) -> None:
        """Load the newest valid rows into the bounded tail cache.

        Segments are scanned newest-to-oldest from the final line backwards so
        the hash-chain head is restored from the last valid newline-terminated
        record even when the newest segment is empty or corrupt.  Corrupt lines
        and trailing incomplete data are counted and exposed in
        :attr:`recovery_report` rather than silently ignored.
        """
        segments = self._segments()
        if not segments:
            self._tail_complete = True
            return
        collected_rev: list[dict[str, Any]] = []
        found_head = False
        corrupt_lines = 0
        corrupt_bytes = 0
        for path in reversed(segments):
            try:
                data = path.read_bytes()
            except OSError:
                continue
            self._recovery_report["segments_scanned"] += 1
            parts = data.split(b"\n")
            ends_with_newline = data.endswith(b"\n")
            for index in range(len(parts) - 1, -1, -1):
                raw = parts[index]
                has_newline = index < len(parts) - 1
                if index == len(parts) - 1 and raw == b"":
                    continue
                if raw == b"":
                    # Blank separator line: ignore without hiding evidence.
                    continue
                if index == len(parts) - 1 and not ends_with_newline:
                    # Incomplete trailing line without newline: never treat as
                    # a committed record even if its bytes happen to parse.
                    corrupt_lines += 1
                    corrupt_bytes += len(raw)
                    continue
                row = self._parse_row_line(raw)
                if row is None:
                    corrupt_lines += 1
                    corrupt_bytes += len(raw) + (1 if has_newline else 0)
                    continue
                if not found_head:
                    self._sequence = row["sequence"]
                    self._last_hash = row["hash"]
                    found_head = True
                    collected_rev.append(row)
                else:
                    newest_seq = collected_rev[0]["sequence"]
                    oldest_seq = collected_rev[-1]["sequence"]
                    if row["sequence"] > newest_seq:
                        # An older physical line (or repeated segment) claims
                        # a newer sequence than the newest parsed row: treat
                        # the lower out-of-order rows as corrupt and restore
                        # the strictly higher chain head.
                        corrupt_lines += len(collected_rev)
                        corrupt_bytes += sum(
                            len(json.dumps(item, sort_keys=True,
                                           separators=(",", ":"),
                                           ensure_ascii=True).encode("utf-8"))
                            for item in collected_rev)
                        collected_rev.clear()
                        self._sequence = row["sequence"]
                        self._last_hash = row["hash"]
                        collected_rev.append(row)
                    elif row["sequence"] >= oldest_seq:
                        corrupt_lines += 1
                        corrupt_bytes += len(raw) + (
                            1 if has_newline else 0)
                        continue
                    elif (row["sequence"] == oldest_seq - 1 and
                          row["hash"] != collected_rev[-1].get("prev_hash")):
                        corrupt_lines += 1
                        corrupt_bytes += len(raw) + (
                            1 if has_newline else 0)
                        continue
                    else:
                        collected_rev.append(row)
                if len(collected_rev) >= self._tail_rows.maxlen:
                    break
            if len(collected_rev) >= self._tail_rows.maxlen:
                break
        if collected_rev:
            self._tail_rows.extend(reversed(collected_rev))
        self._tail_complete = len(collected_rev) < self._tail_rows.maxlen
        if corrupt_lines:
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["skipped_corrupt_lines"] += corrupt_lines
            self._recovery_report["skipped_corrupt_bytes"] += corrupt_bytes
        newest = segments[-1]
        info = self._last_line_info(newest)
        if info["state"] == "partial":
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["pending_tail_corruption"] = True
            self._recovery_report["pending_tail_kind"] = "partial"
            self._recovery_report["pending_tail_bytes"] = int(
                info.get("partial_bytes") or 0)
        elif info["state"] == "corrupt_complete":
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["pending_tail_corruption"] = True
            self._recovery_report["pending_tail_kind"] = "corrupt_complete"
            self._recovery_report["pending_tail_bytes"] = int(
                info.get("line_bytes") or 0)

    @staticmethod
    def _first_sequence_in_file(path: Path) -> int | None:
        try:
            data = path.read_bytes()
        except OSError:
            return None
        for raw in data.split(b"\n"):
            if not raw:
                continue
            row = EventLog._parse_row_line(raw)
            if row is not None:
                return row["sequence"]
        return None

    def _prune_tail_cache_to_retained(self) -> None:
        """Drop cached rows from segments that were rotated out."""
        segments = self._segments()
        if not segments:
            self._tail_rows.clear()
            self._tail_complete = True
            return
        oldest = None
        for segment in segments:
            oldest = self._first_sequence_in_file(segment)
            if oldest is not None:
                break
        if oldest is None:
            # No retained segment has a valid row; cached rows from deleted
            # segments must not remain visible.
            self._tail_rows.clear()
            self._tail_complete = True
            return
        while self._tail_rows:
            head = self._valid_sequence(self._tail_rows[0].get("sequence"))
            if head is not None and head < oldest:
                self._tail_rows.popleft()
            else:
                break
        if len(self._tail_rows) < self._tail_rows.maxlen:
            # We cannot prove completeness after pruning an incomplete cache.
            self._tail_complete = False

    def _ensure_directory(self) -> None:
        if self._directory_created and self.directory.is_dir():
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            self.directory.chmod(0o700)
        except OSError:
            pass
        self._directory_created = True

    def _fsync_directory(self) -> None:
        if os.name != "posix":
            return
        fd = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            fd = os.open(self.directory, flags)
            os.fsync(fd)
        except OSError:
            pass
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    @staticmethod
    def _write_all(fd: int, data: bytes) -> None:
        offset = 0
        total = len(data)
        while offset < total:
            written = os.write(fd, data[offset:])
            if not isinstance(written, int) or written <= 0:
                raise OSError("short write while appending event record")
            offset += written

    def _active_segment(self) -> Path:
        segments = self._segments()
        if not segments:
            return self._segment_path(1)
        return segments[-1]

    def _next_segment_path(self) -> Path:
        segments = self._segments()
        if segments:
            try:
                last_index = int(segments[-1].stem.split("-")[1])
            except (IndexError, ValueError):
                last_index = 0
        else:
            last_index = 0
        return self._segment_path(last_index + 1)

    def _repair_or_rotate_tail(self, active: Path) -> bool:
        """Handle an incomplete/corrupt trailing line before append.

        Returns True when the caller must write the new event into a fresh
        segment because the active segment ends in a complete corrupt line.
        """
        if not active.exists():
            return False
        info = self._last_line_info(active)
        state = info.get("state")
        if state == "partial":
            truncate_to = int(info.get("truncate_to") or 0)
            partial_bytes = int(info.get("partial_bytes") or 0)
            fd = os.open(active, os.O_RDWR)
            try:
                os.ftruncate(fd, truncate_to)
                if self.fsync:
                    os.fsync(fd)
            finally:
                os.close(fd)
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["truncated_tail_repaired"] = True
            self._recovery_report["truncated_tail_bytes"] += partial_bytes
            self._recovery_report["truncation_count"] += 1
            self._recovery_report["last_recovery_action"] = (
                "truncated_incomplete_tail")
            self._recovery_report["pending_tail_corruption"] = False
            self._recovery_report["pending_tail_kind"] = None
            self._recovery_report["pending_tail_bytes"] = 0
            # Truncating a partial tail can reveal a complete corrupt line
            # immediately before it; inspect again so the new event is never
            # concatenated onto corrupt evidence.
            return self._repair_or_rotate_tail(active)
        if state == "corrupt_complete":
            if not (self._recovery_report.get("pending_tail_corruption") and
                    self._recovery_report.get("pending_tail_kind") ==
                    "corrupt_complete"):
                self._recovery_report["skipped_corrupt_lines"] += 1
                self._recovery_report["skipped_corrupt_bytes"] += int(
                    info.get("line_bytes") or 0)
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["corrupt_tail_segment_rotated"] = True
            self._recovery_report["corrupt_tail_new_segments"] += 1
            self._recovery_report["last_recovery_action"] = (
                "new_segment_after_corrupt_tail")
            self._recovery_report["pending_tail_corruption"] = False
            self._recovery_report["pending_tail_kind"] = None
            self._recovery_report["pending_tail_bytes"] = 0
            return True
        if state in ("clean", "empty"):
            self._recovery_report["pending_tail_corruption"] = False
            self._recovery_report["pending_tail_kind"] = None
            self._recovery_report["pending_tail_bytes"] = 0
        return False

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
            active = self._active_segment()
            force_new_segment = self._repair_or_rotate_tail(active)
            if force_new_segment:
                path = self._next_segment_path()
            else:
                try:
                    size = active.stat().st_size if active.exists() else 0
                except OSError:
                    size = 0
                if size == 0 or size + len(encoded) <= self.max_bytes:
                    path = active
                else:
                    path = self._next_segment_path()
            created = not path.exists()
            original_size = None
            if not created:
                try:
                    original_size = path.stat().st_size
                except OSError:
                    original_size = None
            fd = None
            try:
                if created:
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                                 0o600)
                else:
                    fd = os.open(path, os.O_WRONLY | os.O_APPEND)
                self._write_all(fd, encoded)
                if self.fsync:
                    os.fsync(fd)
            except BaseException:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    fd = None
                if created:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                elif original_size is not None:
                    # Roll back only the bytes belonging to this failed append;
                    # older evidence in the segment is preserved.
                    rollback_fd = None
                    try:
                        rollback_fd = os.open(path, os.O_RDWR)
                        os.ftruncate(rollback_fd, original_size)
                        if self.fsync:
                            os.fsync(rollback_fd)
                    except OSError:
                        pass
                    finally:
                        if rollback_fd is not None:
                            try:
                                os.close(rollback_fd)
                            except OSError:
                                pass
                raise
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            try:
                path.chmod(0o600)
            except OSError:
                pass
            if created:
                self._recovery_report["new_segments_created"] += 1
                self._fsync_directory()
            # Rotation deletion happens only after the new event is written
            # and fsynced, so a failed write can never remove old evidence.
            rotated_out = 0
            segments_after = self._segments()
            while len(segments_after) > self.max_files:
                oldest = segments_after.pop(0)
                try:
                    oldest.unlink()
                    rotated_out += 1
                except OSError:
                    pass
            if rotated_out:
                self._recovery_report["rotated_out_segments"] += rotated_out
                self._tail_complete = False
                self._prune_tail_cache_to_retained()
            self._sequence = next_sequence
            self._last_hash = record["hash"]
            # Store an isolated copy so callers mutating the returned record
            # cannot corrupt the retained tail cache.
            if len(self._tail_rows) >= self._tail_rows.maxlen:
                self._tail_complete = False
            self._tail_rows.append(copy.deepcopy(record))
            return record

    def _tail_read(self, *, limit: int, after_sequence: int | None,
                   before_sequence: int | None,
                   newest_first: bool) -> list[dict[str, Any]] | None:
        """Serve a read from the bounded tail cache when provably complete.

        Returns None when the request must fall back to the retained segment
        scan (an older cursor, or a partial cache with ambiguous history).
        """
        tail = self._tail_rows
        if not tail:
            return None

        def matches(row: dict[str, Any]) -> bool:
            sequence = row.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int):
                return False
            if after_sequence is not None and sequence <= after_sequence:
                return False
            if before_sequence is not None and sequence >= before_sequence:
                return False
            return True

        if after_sequence is not None:
            head_sequence = self._valid_sequence(tail[0].get("sequence"))
            if head_sequence is None or after_sequence < head_sequence - 1:
                return None
            selected = [row for row in tail if matches(row)]
            if not selected:
                return []
            if newest_first:
                selected = selected[-limit:]
                selected.reverse()
            else:
                selected = selected[:limit]
            return [copy.deepcopy(row) for row in selected]

        selected = [row for row in tail if matches(row)]
        if before_sequence is not None:
            if len(selected) < limit and not self._tail_complete:
                return None
            selected = selected[-limit:]
        else:
            if len(selected) < limit and not self._tail_complete:
                return None
            selected = selected[-limit:]
        if newest_first:
            selected.reverse()
        return [copy.deepcopy(row) for row in selected]

    def _scan_read(self, *, limit: int, after_sequence: int | None,
                   before_sequence: int | None,
                   newest_first: bool) -> list[dict[str, Any]]:
        # Forward cursor reads return the earliest bounded page after the
        # cursor so callers can paginate without silently skipping events;
        # initial/descending reads keep the newest bounded page.
        earliest_page = after_sequence is not None and not newest_first
        if earliest_page:
            rows: deque[dict[str, Any]] | list[dict[str, Any]] = []
        else:
            rows = deque(maxlen=limit)
        last_sequence: int | None = None
        for path in self._segments():
            try:
                data = path.read_bytes()
            except OSError:
                continue
            for raw in data.split(b"\n"):
                if not raw:
                    continue
                row = self._parse_row_line(raw)
                if row is None:
                    continue
                sequence = row.get("sequence")
                if not isinstance(sequence, int) or isinstance(sequence, bool):
                    continue
                if last_sequence is not None and sequence <= last_sequence:
                    # Ignore duplicate/out-of-order forged lines so segment
                    # reads preserve strict sequence monotonicity.
                    continue
                last_sequence = sequence
                if after_sequence is not None and sequence <= after_sequence:
                    continue
                if before_sequence is not None and sequence >= before_sequence:
                    continue
                if earliest_page:
                    rows.append(row)
                    if len(rows) >= limit:
                        break
                else:
                    rows.append(row)
            if earliest_page and len(rows) >= limit:
                break
        result = list(rows)
        if newest_first:
            result.reverse()
        return result

    def read(self, *, limit: int = 200, after_sequence: int | None = None,
             before_sequence: int | None = None,
             newest_first: bool = False) -> list[dict[str, Any]]:
        """Read bounded retained events with optional stable sequence cursors.

        Sequences are monotonically increasing across rotated segments.  The
        reader never fabricates missing rows: if older segments were pruned,
        the returned sequence range simply starts later and callers can report
        the retained gap explicitly.

        ``after_sequence`` reads return the earliest bounded page after the
        cursor (ascending) so delta callers can page forward without skipping
        retained rows; unflagged reads and ``before_sequence`` retain the
        newest bounded page semantics.  Recent tail/cursor reads are served
        from the in-memory tail cache in O(limit); older cursors fall back to
        the retained segment scan.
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
        with self._lock:
            cached = self._tail_read(
                limit=limit, after_sequence=after_sequence,
                before_sequence=before_sequence, newest_first=newest_first)
            if cached is not None:
                return cached
            return self._scan_read(
                limit=limit, after_sequence=after_sequence,
                before_sequence=before_sequence, newest_first=newest_first)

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

    @property
    def recovery_report(self) -> dict[str, Any]:
        """Explicit corruption/repair status for crash-tail recovery."""
        with self._lock:
            return copy.deepcopy(self._recovery_report)

    @property
    def recovery_status(self) -> dict[str, Any]:
        """Alias for :attr:`recovery_report`."""
        return self.recovery_report

    @property
    def corruption_report(self) -> dict[str, Any]:
        """Alias for :attr:`recovery_report`."""
        return self.recovery_report
