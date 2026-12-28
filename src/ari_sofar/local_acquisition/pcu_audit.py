"""Durable append-only hash-chained audit journal for PCU selector writes.

Every physical selector write attempt (reserved before transmission), its
result/ack/readback/failure and subsequent restoration verification/failure is
recorded as a fixed-schema, sequence-numbered, SHA-256 chained JSONL entry.
The journal is owner-only (0600), fsynced per append and directory-fsynced on
creation.  It is a read-only evidence source for System Log projection; it
never grants or widens selector authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
import fcntl
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

from ..observability import redact_text


_PCU_FILE_LOCKS: dict[str, dict[str, Any]] = {}
_PCU_FILE_LOCKS_GUARD = threading.Lock()


@contextmanager
def pcu_file_lock(path: str | Path):
    """Reentrant in-process plus cross-process advisory lock for PCU state."""
    key = str(Path(path).expanduser().resolve())
    with _PCU_FILE_LOCKS_GUARD:
        entry = _PCU_FILE_LOCKS.setdefault(
            key, {"rlock": threading.RLock(), "depth": 0, "fd": None})
    with entry["rlock"]:
        if entry["depth"] == 0:
            lock_path = Path(key + ".lock")
            lock_path.parent.mkdir(
                parents=True, exist_ok=True, mode=0o700)
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(lock_path), flags, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except BaseException:
                os.close(fd)
                raise
            entry["fd"] = fd
        entry["depth"] += 1
        try:
            yield
        finally:
            entry["depth"] -= 1
            if entry["depth"] == 0:
                fd = entry["fd"]
                entry["fd"] = None
                if fd is not None:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    finally:
                        os.close(fd)


def locked_journal_method(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with pcu_file_lock(self.path):
            return method(self, *args, **kwargs)
    return wrapper

PCU_SELECTOR_AUDIT_CONTRACT = "ari_sofar_pcu_selector_audit_v1"
PCU_SELECTOR_AUDIT_MAX_TEXT = 256
PCU_SELECTOR_AUDIT_MAX_WORDS = 8
PCU_SELECTOR_AUDIT_MAX_HEX = 256
PCU_SELECTOR_AUDIT_ZERO_HASH = "0" * 64

PCU_SELECTOR_AUDIT_FIELDS = (
    "contract",
    "sequence",
    "timestamp",
    "source",
    "event",
    "transaction_id",
    "action",
    "selector",
    "outcome",
    "write_acknowledged",
    "outcome_unknown",
    "definitely_not_transmitted",
    "serial_write_attempted",
    "readback_raw_words",
    "readback_match",
    "raw_request_hex",
    "raw_response_hex",
    "error",
    "error_category",
    "stage",
    "selector_raw_words",
    "selector_matches_original",
    "identity_matches_original",
    "restoration_required",
    "restoration_verified",
    "prev_hash",
    "hash",
)

_FIELD_DEFAULTS: dict[str, Any] = {
    "transaction_id": None,
    "action": None,
    "selector": None,
    "outcome": None,
    "write_acknowledged": None,
    "outcome_unknown": None,
    "definitely_not_transmitted": None,
    "serial_write_attempted": None,
    "readback_raw_words": None,
    "readback_match": None,
    "raw_request_hex": None,
    "raw_response_hex": None,
    "error": None,
    "error_category": None,
    "stage": None,
    "selector_raw_words": None,
    "selector_matches_original": None,
    "identity_matches_original": None,
    "restoration_required": None,
    "restoration_verified": None,
}

_INPUT_FIELDS = frozenset(PCU_SELECTOR_AUDIT_FIELDS) - {
    "contract", "sequence", "timestamp", "prev_hash", "hash"}


class PcuSelectorAuditError(RuntimeError):
    """Explicit selector audit journal failure/corruption category."""

    def __init__(self, message: str, *,
                 category: str = "selector_audit_unavailable",
                 report: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.category = category
        self.report = dict(report or {})
        self.serial_write_attempted = False
        self.outcome_unknown = False


def _utc(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _bounded_text(value: Any, limit: int = PCU_SELECTOR_AUDIT_MAX_TEXT,
                  *, redact: bool = True) -> str | None:
    if value is None:
        return None
    text = str(value)
    if redact:
        text = redact_text(text)
    text = text.replace("\r", " ").replace("\n", " ")
    if len(text) > limit:
        text = text[:limit]
    return text


def _bounded_words(value: Any) -> list[int] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        return None
    words: list[int] = []
    for item in list(value)[:PCU_SELECTOR_AUDIT_MAX_WORDS]:
        if isinstance(item, bool) or not isinstance(item, int) or \
                not 0 <= item <= 0xFFFF:
            return None
        words.append(int(item))
    return words


def _bounded_hex(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    if len(text) > PCU_SELECTOR_AUDIT_MAX_HEX:
        text = text[:PCU_SELECTOR_AUDIT_MAX_HEX]
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in text):
        return None
    return text


def _canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)


def _entry_digest(entry: Mapping[str, Any]) -> str:
    payload = {key: value for key, value in entry.items() if key != "hash"}
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


class PcuSelectorAuditJournal:
    """Owner-only durable hash-chained selector audit JSONL journal."""

    def __init__(self, path: str | Path, *,
                 wall_clock: Callable[[], datetime] | None = None,
                 fsync: bool = True,
                 on_entry: Callable[[Mapping[str, Any]], None] | None = None):
        self.path = Path(path).expanduser()
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.fsync = bool(fsync)
        self.on_entry = on_entry
        self._lock = threading.RLock()
        self._sequence = 0
        self._last_hash = PCU_SELECTOR_AUDIT_ZERO_HASH
        self._recovery_report: dict[str, Any] = {
            "corruption_detected": False,
            "corrupt_lines": 0,
            "skipped_bytes": 0,
            "pending_corrupt_lines": 0,
            "pending_truncated_tail_bytes": 0,
            "truncated_tail_repaired": False,
            "truncated_tail_bytes": 0,
            "last_recovery_action": None,
        }
        self._load_existing()

    def _fsync_directory(self) -> None:
        if os.name != "posix":
            return
        fd = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            fd = os.open(self.path.parent, flags)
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
                raise OSError("short write while appending selector audit")
            offset += written

    def _scan_file(self, *, keep_entries: bool = False) -> dict[str, Any]:
        report: dict[str, Any] = {
            "exists": self.path.is_file(),
            "ok": True,
            "entry_count": 0,
            "last_sequence": 0,
            "last_hash": PCU_SELECTOR_AUDIT_ZERO_HASH,
            "errors": [],
            "corrupt_lines": 0,
            "skipped_bytes": 0,
            "truncated_tail_bytes": 0,
            "truncate_to": None,
            "corrupt_tail": False,
            "entries": [],
        }
        if not self.path.is_file():
            return report
        try:
            data = self.path.read_bytes()
        except OSError as exc:
            report["ok"] = False
            report["errors"].append(f"unreadable: {type(exc).__name__}: {exc}")
            return report
        if not data:
            return report
        parts = data.split(b"\n")
        ends_with_newline = data.endswith(b"\n")
        expected_sequence = 1
        expected_prev = PCU_SELECTOR_AUDIT_ZERO_HASH
        entries: list[dict[str, Any]] = []
        for index, raw in enumerate(parts):
            is_last = index == len(parts) - 1
            has_newline = index < len(parts) - 1
            if is_last and raw == b"":
                continue
            if is_last and not ends_with_newline:
                # Incomplete trailing bytes are never treated as a record.
                report["truncated_tail_bytes"] = len(raw)
                report["skipped_bytes"] += len(raw)
                report["truncate_to"] = len(data) - len(raw)
                report["ok"] = False
                report["errors"].append(
                    f"line {index + 1}: incomplete trailing bytes "
                    f"({len(raw)} bytes without newline)")
                break
            raw_bytes = len(raw) + (1 if has_newline else 0)
            try:
                row = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                report["ok"] = False
                report["corrupt_lines"] += 1
                report["skipped_bytes"] += raw_bytes
                report["corrupt_tail"] = True
                report["errors"].append(
                    f"line {index + 1}: invalid JSON ({type(exc).__name__})")
                break
            error = self._validate_row(
                row, expected_sequence=expected_sequence,
                expected_prev=expected_prev)
            if error is not None:
                report["ok"] = False
                report["corrupt_lines"] += 1
                report["skipped_bytes"] += raw_bytes
                report["corrupt_tail"] = True
                report["errors"].append(f"line {index + 1}: {error}")
                break
            expected_sequence += 1
            expected_prev = row["hash"]
            report["entry_count"] += 1
            report["last_sequence"] = row["sequence"]
            report["last_hash"] = row["hash"]
            if keep_entries:
                entries.append(dict(row))
        if keep_entries:
            report["entries"] = entries
        return report

    @staticmethod
    def _validate_row(row: Any, *, expected_sequence: int,
                      expected_prev: str) -> str | None:
        if not isinstance(row, dict):
            return "entry must be a JSON object"
        keys = set(row)
        expected_keys = set(PCU_SELECTOR_AUDIT_FIELDS)
        if keys != expected_keys:
            missing = sorted(expected_keys - keys)
            extra = sorted(keys - expected_keys)
            return (f"schema mismatch (missing={missing}, extra={extra})")
        if row.get("contract") != PCU_SELECTOR_AUDIT_CONTRACT:
            return "contract mismatch"
        sequence = row.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or \
                sequence != expected_sequence:
            return (f"sequence mismatch (expected {expected_sequence}, "
                    f"got {sequence!r})")
        if row.get("prev_hash") != expected_prev:
            return "prev_hash chain mismatch"
        digest = row.get("hash")
        if not isinstance(digest, str) or digest != _entry_digest(row):
            return "hash mismatch"
        return None

    def _load_existing(self) -> None:
        report = self._scan_file(keep_entries=False)
        self._sequence = int(report.get("last_sequence") or 0)
        self._last_hash = str(
            report.get("last_hash") or PCU_SELECTOR_AUDIT_ZERO_HASH)
        if report.get("truncated_tail_bytes"):
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["pending_truncated_tail_bytes"] = int(
                report["truncated_tail_bytes"])
        if report.get("corrupt_lines"):
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["pending_corrupt_lines"] = int(
                report["corrupt_lines"])
            self._recovery_report["skipped_bytes"] = int(
                report.get("skipped_bytes") or 0)

    def _truncate_incomplete_tail(self, truncate_to: int,
                                  bytes_removed: int) -> None:
        fd = os.open(self.path, os.O_RDWR)
        try:
            os.ftruncate(fd, int(truncate_to))
            if self.fsync:
                os.fsync(fd)
        finally:
            os.close(fd)
        self._recovery_report["corruption_detected"] = True
        self._recovery_report["truncated_tail_repaired"] = True
        self._recovery_report["pending_truncated_tail_bytes"] = 0
        self._recovery_report["truncated_tail_bytes"] = int(
            self._recovery_report.get("truncated_tail_bytes") or 0) + int(
                bytes_removed)
        self._recovery_report["last_recovery_action"] = (
            "truncated_incomplete_tail")

    def _prepare_chain_for_append(self) -> dict[str, Any]:
        report = self._scan_file(keep_entries=False)
        if report.get("corrupt_lines"):
            self._recovery_report["corruption_detected"] = True
            self._recovery_report["pending_corrupt_lines"] = int(
                report["corrupt_lines"])
            self._recovery_report["corrupt_lines"] = int(
                report["corrupt_lines"])
            self._recovery_report["skipped_bytes"] = int(
                report.get("skipped_bytes") or 0)
            raise PcuSelectorAuditError(
                "selector audit journal has corrupt complete entry; refusing "
                "to concatenate new records",
                category="selector_audit_corrupt",
                report=report)
        if report.get("truncated_tail_bytes"):
            truncate_to = report.get("truncate_to")
            if not isinstance(truncate_to, int) or truncate_to < 0:
                raise PcuSelectorAuditError(
                    "selector audit journal trailing bytes cannot be safely "
                    "repaired", category="selector_audit_corrupt",
                    report=report)
            self._truncate_incomplete_tail(
                truncate_to, int(report["truncated_tail_bytes"]))
            report = self._scan_file(keep_entries=False)
            if report.get("corrupt_lines") or report.get("errors") and \
                    report.get("truncated_tail_bytes"):
                raise PcuSelectorAuditError(
                    "selector audit journal remains corrupt after tail repair",
                    category="selector_audit_corrupt", report=report)
        self._sequence = int(report.get("last_sequence") or 0)
        self._last_hash = str(
            report.get("last_hash") or PCU_SELECTOR_AUDIT_ZERO_HASH)
        return report

    def _sanitize_fields(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        unknown = set(fields) - _INPUT_FIELDS
        if unknown:
            raise ValueError(
                f"unsupported selector audit fields: {sorted(unknown)}")
        values = dict(_FIELD_DEFAULTS)
        values.update(fields)
        event = _bounded_text(values.get("event"), 128)
        source = _bounded_text(values.get("source"), 128)
        if not event:
            raise ValueError("selector audit event is required")
        if not source:
            raise ValueError("selector audit source is required")
        selector = values.get("selector")
        if selector is not None and (
                isinstance(selector, bool) or selector not in (1, 2) or
                not isinstance(selector, int)):
            raise ValueError("selector audit selector must be 1, 2 or null")
        for key in ("write_acknowledged", "outcome_unknown",
                    "definitely_not_transmitted", "serial_write_attempted",
                    "readback_match", "selector_matches_original",
                    "identity_matches_original", "restoration_required",
                    "restoration_verified"):
            value = values.get(key)
            if value is not None and not isinstance(value, bool):
                raise ValueError(
                    f"selector audit field {key} must be a boolean or null")
        return {
            "source": source,
            "event": event,
            "transaction_id": _bounded_text(values.get("transaction_id"), 160),
            "action": _bounded_text(values.get("action"), 128),
            "selector": selector,
            "outcome": _bounded_text(values.get("outcome"), 128),
            "write_acknowledged": values.get("write_acknowledged"),
            "outcome_unknown": values.get("outcome_unknown"),
            "definitely_not_transmitted": values.get(
                "definitely_not_transmitted"),
            "serial_write_attempted": values.get("serial_write_attempted"),
            "readback_raw_words": _bounded_words(
                values.get("readback_raw_words")),
            "readback_match": values.get("readback_match"),
            "raw_request_hex": _bounded_hex(values.get("raw_request_hex")),
            "raw_response_hex": _bounded_hex(values.get("raw_response_hex")),
            "error": _bounded_text(values.get("error"), 256),
            "error_category": _bounded_text(values.get("error_category"), 128),
            "stage": _bounded_text(values.get("stage"), 128),
            "selector_raw_words": _bounded_words(
                values.get("selector_raw_words")),
            "selector_matches_original": values.get(
                "selector_matches_original"),
            "identity_matches_original": values.get(
                "identity_matches_original"),
            "restoration_required": values.get("restoration_required"),
            "restoration_verified": values.get("restoration_verified"),
        }

    @locked_journal_method
    def append(self, **fields: Any) -> dict[str, Any]:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                report = self._prepare_chain_for_append()
                sanitized = self._sanitize_fields(fields)
                sequence = int(report.get("last_sequence") or 0) + 1
                prev_hash = str(
                    report.get("last_hash") or PCU_SELECTOR_AUDIT_ZERO_HASH)
                entry = {
                    "contract": PCU_SELECTOR_AUDIT_CONTRACT,
                    "sequence": sequence,
                    "timestamp": _utc(self.wall_clock()).isoformat(),
                    "source": sanitized["source"],
                    "event": sanitized["event"],
                    "transaction_id": sanitized["transaction_id"],
                    "action": sanitized["action"],
                    "selector": sanitized["selector"],
                    "outcome": sanitized["outcome"],
                    "write_acknowledged": sanitized["write_acknowledged"],
                    "outcome_unknown": sanitized["outcome_unknown"],
                    "definitely_not_transmitted": sanitized[
                        "definitely_not_transmitted"],
                    "serial_write_attempted": sanitized[
                        "serial_write_attempted"],
                    "readback_raw_words": sanitized["readback_raw_words"],
                    "readback_match": sanitized["readback_match"],
                    "raw_request_hex": sanitized["raw_request_hex"],
                    "raw_response_hex": sanitized["raw_response_hex"],
                    "error": sanitized["error"],
                    "error_category": sanitized["error_category"],
                    "stage": sanitized["stage"],
                    "selector_raw_words": sanitized["selector_raw_words"],
                    "selector_matches_original": sanitized[
                        "selector_matches_original"],
                    "identity_matches_original": sanitized[
                        "identity_matches_original"],
                    "restoration_required": sanitized[
                        "restoration_required"],
                    "restoration_verified": sanitized[
                        "restoration_verified"],
                    "prev_hash": prev_hash,
                    "hash": "",
                }
                entry["hash"] = _entry_digest(entry)
                encoded = (_canonical(entry) + "\n").encode("utf-8")
                existed = self.path.exists()
                original_size = self.path.stat().st_size if existed else 0
                created = (not existed) or original_size == 0
                fd = None
                try:
                    fd = os.open(
                        self.path,
                        os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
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
                    if created and not existed:
                        try:
                            self.path.unlink()
                        except OSError:
                            pass
                    elif existed:
                        rollback_fd = None
                        try:
                            rollback_fd = os.open(self.path, os.O_RDWR)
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
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
                if created:
                    self._fsync_directory()
                self._sequence = int(entry["sequence"])
                self._last_hash = str(entry["hash"])
                self._recovery_report["last_recovery_action"] = (
                    "append_ok")
            except PcuSelectorAuditError:
                raise
            except OSError:
                raise
            except Exception as exc:
                raise PcuSelectorAuditError(
                    f"selector audit append failed: {type(exc).__name__}: {exc}",
                    category="selector_audit_invalid") from exc
            result = dict(entry)
        callback = self.on_entry
        if callable(callback):
            try:
                callback(dict(result))
            except Exception:
                pass
        return result

    def verify(self) -> dict[str, Any]:
        """Read-only full verification of sequence/hash chain and tail."""
        with self._lock:
            report = self._scan_file(keep_entries=False)
        report["recovery_report"] = dict(self._recovery_report)
        return report

    def read(self, *, limit: int = 200,
             after_sequence: int | None = None) -> list[dict[str, Any]]:
        """Bounded read of the valid prefix with optional sequence cursor."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        limit = min(limit, 1000)
        if after_sequence is not None and (
                isinstance(after_sequence, bool) or
                not isinstance(after_sequence, int) or after_sequence < 0):
            raise ValueError("after_sequence must be a non-negative integer")
        with self._lock:
            report = self._scan_file(keep_entries=True)
        result = []
        for row in report.get("entries", []):
            if after_sequence is not None and row["sequence"] <= after_sequence:
                continue
            result.append(dict(row))
            if len(result) >= limit:
                break
        return result

    @property
    def recovery_report(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._recovery_report)

    @property
    def sequence(self) -> int:
        with self._lock:
            return self._sequence

    @property
    def last_hash(self) -> str:
        with self._lock:
            return self._last_hash
