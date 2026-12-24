"""Persistent operational System Log and live event service.

The Activity Log remains the canonical read-only view over immutable control/
physical audit chains and persisted measurements.  This module extends that
evidence into an operator-facing System Log:

* Existing audit, physical-command and observed-transition records are mapped
  into structured System Log events at query time (never duplicated into a new
  audit store).
* Application, acquisition, communication, gateway and storage events that
  have no existing durable home are written to a small dedicated SQLite store,
  ``ari-sofar-system-log.sqlite``.  It is separate from the measurement DB and
  the hash-chained control-audit DB so its bounded retention (inheriting
  ``retention_hours`` plus an optional SQLite+WAL+SHM size budget) can never
  delete or alter authoritative evidence.
* Recording uses a bounded queue and a background writer thread so a slow disk,
  browser or logging failure can never block acquisition or control.
* Duplicate/suppressible operational problems are aggregated with preserved
  occurrence counts and first/last occurrence timestamps.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import logging
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import threading
import time
from typing import Any, Iterable, Mapping
import uuid

from ari_sofar.observability import redact_text
from ari_sofar.ems.models import parse_timestamp

SYSTEM_LOG_CONTRACT = "system_log_v1"
SYSTEM_LOG_SCHEMA_VERSION = 1
DEFAULT_SYSTEM_LOG_MAX_SIZE_MB = 50
MAX_SYSTEM_LOG_SIZE_MB = 102400
RETENTION_CHECK_INTERVAL_S = 900.0
SIZE_CHECK_EVENT_INTERVAL = 64
SIZE_CHECK_TIME_INTERVAL_S = 5.0
MAX_PAGE_SIZE = 500
DEFAULT_PAGE_SIZE = 200
MAX_SCAN_EVENTS = 8000
MAX_EXPORT_EVENTS = 5000
AGGREGATION_WINDOW_S = 10.0
RETENTION_DELETE_BATCH = 500
RETENTION_SIZE_BATCH_MAX = 512
RETENTION_MAX_BATCHES = 200


def _file_bytes(path: str | Path) -> int:
    try:
        return max(0, int(Path(path).stat().st_size))
    except OSError:
        return 0


def storage_file_usage(path: str | Path) -> dict[str, Any]:
    """Return main SQLite, WAL and SHM bytes without creating files."""
    main = Path(str(path))
    wal = Path(str(path) + "-wal")
    shm = Path(str(path) + "-shm")
    main_bytes = _file_bytes(main)
    wal_bytes = _file_bytes(wal)
    shm_bytes = _file_bytes(shm)
    return {
        "exists": main.is_file(),
        "main_bytes": main_bytes,
        "wal_bytes": wal_bytes,
        "shm_bytes": shm_bytes,
        "total_bytes": main_bytes + wal_bytes + shm_bytes,
    }


def _validate_retention_hours(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("retention_hours must be a positive integer or None")
    return value


def _validate_max_size_mb(value: Any) -> float:
    if value is None:
        value = DEFAULT_SYSTEM_LOG_MAX_SIZE_MB
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("system_log_max_size_mb must be a positive number")
    number = float(value)
    if not number > 0 or number != number or number == float("inf"):
        raise ValueError("system_log_max_size_mb must be a positive finite number")
    if number > MAX_SYSTEM_LOG_SIZE_MB:
        raise ValueError(
            f"system_log_max_size_mb must not exceed {MAX_SYSTEM_LOG_SIZE_MB} MB")
    return value if isinstance(value, int) else number

SEVERITIES = ("DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL")
SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}

CATEGORY_LABELS = {
    "system": "System",
    "communication": "Communication",
    "inverter": "Inverter",
    "control": "Control",
    "battery_bms": "Battery / BMS",
    "meter_pcc": "Meter / PCC",
    "faults_protection": "Faults & protection",
    "acquisition": "Acquisition",
    "gateway_transport": "Gateway / transport",
    "storage": "Storage",
}

PROVENANCE_LABELS = {
    "inverter_reported": "Inverter-reported",
    "bms_reported": "BMS-reported",
    "meter_reported": "Meter-reported",
    "operator_action": "Operator action",
    "application": "Monitoring application",
    "transport": "Communication transport",
    "gateway": "Gateway",
    "derived_state_transition": "Derived state transition",
    "existing_audit_record": "Existing audit record",
}

SOURCE_DEFAULT = "Application"
_SECRET_KEY_RE = re.compile(
    r"(?i)(password|passwd|token|secret|credential|authorization|cookie|api_key|private_key)")
_EVENT_RE = re.compile(r"(?:^|\s)event=([A-Za-z0-9_.:-]+)")
_DEVICE_RE = re.compile(r"(?:^|\s)device=([A-Za-z0-9_.:-]+)")
_CATEGORY_RE = re.compile(r"(?:^|\s)category=([A-Za-z0-9_.:-]+)")
_LIMIT_RE = re.compile(r"(?:^|\s)remaining_cycles=([A-Za-z0-9_.:-]+)")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json(value: Any) -> str:
    return json.dumps(_sanitize(value), sort_keys=True, separators=(",", ":"),
                      default=str)


def _load_json(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _sanitize(value: Any) -> Any:
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if _SECRET_KEY_RE.search(str(key)):
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = _sanitize(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    text = str(value)
    parsed = parse_timestamp(text)
    if parsed is None:
        return None
    return parsed.isoformat()


def normalize_severity(value: Any) -> str:
    if isinstance(value, bool):
        return "INFO"
    if isinstance(value, (int, float)):
        if value >= logging.CRITICAL:
            return "CRITICAL"
        if value >= logging.ERROR:
            return "ERROR"
        if value >= logging.WARNING:
            return "WARNING"
        if value >= logging.INFO:
            return "INFO"
        return "DEBUG"
    text = str(value or "INFO").strip().upper()
    if text in ("WARN", "WARNING"):
        return "WARNING"
    if text in ("ERR", "ERROR", "FAIL", "FAILED"):
        return "ERROR"
    if text in ("CRIT", "CRITICAL", "FATAL"):
        return "CRITICAL"
    if text in ("OK", "SUCCESS", "VERIFIED", "RECOVERED"):
        return "SUCCESS"
    if text in ("DEBUG", "TRACE", "DIAGNOSTIC"):
        return "DEBUG"
    return "INFO" if text not in SEVERITY_RANK else text


def _register_hex(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return f"0x{int(value):04X}"
    except (TypeError, ValueError):
        return str(value)


def make_event(*, event_type: str, message: str, category: str,
               severity: str = "INFO", source: str = SOURCE_DEFAULT,
               provenance: str = "application",
               timestamp_utc: str | None = None,
               observation_timestamp: str | None = None,
               ingestion_timestamp: str | None = None,
               device_id: str | None = None, device_name: str | None = None,
               previous_value: Any = None, requested_value: Any = None,
               observed_value: Any = None, unit: str | None = None,
               register_address: Any = None, function_code: Any = None,
               verification_status: str | None = None,
               session_id: str | None = None,
               correlation_id: str | None = None,
               evidence_reference: str | None = None,
               metadata: Mapping[str, Any] | None = None,
               details: Mapping[str, Any] | None = None,
               event_id: str | None = None,
               aggregation_key: str | None = None) -> dict[str, Any]:
    now = _now_iso()
    timestamp = _iso(timestamp_utc) or now
    observation = _iso(observation_timestamp) or timestamp
    ingestion = _iso(ingestion_timestamp) or now
    severity_text = normalize_severity(severity)
    category_key = str(category or "system").lower()
    if category_key not in CATEGORY_LABELS:
        category_key = "system"
    event = {
        "event_id": event_id or str(uuid.uuid4()),
        "timestamp_utc": timestamp,
        "observation_timestamp": observation,
        "ingestion_timestamp": ingestion,
        "device_id": device_id,
        "device_name": device_name or device_id,
        "severity": severity_text,
        "category": category_key,
        "category_label": CATEGORY_LABELS.get(category_key, category_key),
        "source": str(source or SOURCE_DEFAULT),
        "event_type": str(event_type or "system_event"),
        "message": redact_text(str(message or "")),
        "previous_value": _sanitize(previous_value),
        "requested_value": _sanitize(requested_value),
        "observed_value": _sanitize(observed_value),
        "unit": unit,
        "register_address": (int(register_address)
                             if isinstance(register_address, int) and
                             not isinstance(register_address, bool) else None),
        "register_hex": _register_hex(register_address),
        "function_code": (int(function_code)
                          if isinstance(function_code, int) and
                          not isinstance(function_code, bool) else None),
        "verification_status": verification_status,
        "session_id": session_id,
        "correlation_id": correlation_id,
        "evidence_reference": evidence_reference,
        "provenance": provenance,
        "provenance_label": PROVENANCE_LABELS.get(provenance, provenance),
        "metadata": _sanitize(dict(metadata or {})),
        "details": _sanitize(dict(details or {})),
        "occurrence_count": 1,
        "first_occurrence_utc": timestamp,
        "last_occurrence_utc": timestamp,
        "aggregation_key": aggregation_key,
    }
    return event


def normalize_event(event: Mapping[str, Any]) -> dict[str, Any]:
    normalized = make_event(
        event_type=str(event.get("event_type") or "system_event"),
        message=str(event.get("message") or event.get("summary") or ""),
        category=str(event.get("category") or "system"),
        severity=event.get("severity"),
        source=str(event.get("source") or SOURCE_DEFAULT),
        provenance=str(event.get("provenance") or "application"),
        timestamp_utc=event.get("timestamp_utc") or event.get("timestamp"),
        observation_timestamp=(event.get("observation_timestamp") or
                               event.get("timestamp_utc") or event.get("timestamp")),
        ingestion_timestamp=event.get("ingestion_timestamp"),
        device_id=event.get("device_id"),
        device_name=event.get("device_name"),
        previous_value=event.get("previous_value"),
        requested_value=event.get("requested_value"),
        observed_value=event.get("observed_value"),
        unit=event.get("unit"),
        register_address=event.get("register_address"),
        function_code=event.get("function_code"),
        verification_status=event.get("verification_status"),
        session_id=event.get("session_id"),
        correlation_id=event.get("correlation_id"),
        evidence_reference=event.get("evidence_reference"),
        metadata=event.get("metadata") if isinstance(event.get("metadata"), Mapping) else {},
        details=event.get("details") if isinstance(event.get("details"), Mapping) else {},
        event_id=event.get("event_id"),
        aggregation_key=event.get("aggregation_key"),
    )
    for key in ("occurrence_count", "first_occurrence_utc", "last_occurrence_utc"):
        if key in event and event.get(key) is not None:
            normalized[key] = event.get(key)
    if "seq" in event and event.get("seq") is not None:
        normalized["seq"] = event.get("seq")
    return normalized


class SystemLogStore:
    """Small retained SQLite store for operational events only."""

    def __init__(self, path: str | Path, *, read_only: bool = False):
        self.path = str(path)
        self.read_only = bool(read_only)
        if read_only:
            database = Path(path)
            uri = database.resolve().as_uri()
            separator = "&" if "?" in uri else "?"
            self.db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                                      timeout=15, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA busy_timeout=15000")
            self.db.execute("PRAGMA query_only=ON")
            return
        database = Path(path)
        database.parent.mkdir(parents=True, exist_ok=True)
        new_database = (not database.exists() or
                        database.stat().st_size == 0)
        self.db = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=15000")
        if new_database:
            # Incremental auto-vacuum lets bounded retention reclaim freed pages
            # without a frequent blocking full VACUUM.
            self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA wal_autocheckpoint=1000")
        self._initialize()

    def _initialize(self) -> None:
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS system_log_schema_info(version INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS system_log_events(
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              event_id TEXT NOT NULL UNIQUE,
              timestamp_utc TEXT NOT NULL,
              observation_timestamp TEXT,
              ingestion_timestamp TEXT NOT NULL,
              device_id TEXT,
              device_name TEXT,
              severity TEXT NOT NULL,
              category TEXT NOT NULL,
              source TEXT NOT NULL,
              event_type TEXT NOT NULL,
              message TEXT NOT NULL,
              previous_value_json TEXT,
              requested_value_json TEXT,
              observed_value_json TEXT,
              unit TEXT,
              register_address INTEGER,
              register_hex TEXT,
              function_code INTEGER,
              verification_status TEXT,
              session_id TEXT,
              correlation_id TEXT,
              evidence_reference TEXT,
              provenance TEXT,
              metadata_json TEXT,
              details_json TEXT,
              occurrence_count INTEGER NOT NULL DEFAULT 1,
              first_occurrence_utc TEXT,
              last_occurrence_utc TEXT,
              aggregation_key TEXT
            );
            CREATE INDEX IF NOT EXISTS system_log_time
              ON system_log_events(timestamp_utc, seq);
            CREATE INDEX IF NOT EXISTS system_log_device_time
              ON system_log_events(device_id, timestamp_utc, seq);
            CREATE INDEX IF NOT EXISTS system_log_severity_time
              ON system_log_events(severity, timestamp_utc, seq);
            CREATE INDEX IF NOT EXISTS system_log_category_time
              ON system_log_events(category, timestamp_utc, seq);
            CREATE INDEX IF NOT EXISTS system_log_source_time
              ON system_log_events(source, timestamp_utc, seq);
            CREATE INDEX IF NOT EXISTS system_log_aggregation
              ON system_log_events(aggregation_key);
        """)
        row = self.db.execute(
            "SELECT version FROM system_log_schema_info LIMIT 1").fetchone()
        if row is None:
            self.db.execute("INSERT INTO system_log_schema_info VALUES (?)",
                            (SYSTEM_LOG_SCHEMA_VERSION,))
            self.db.commit()
        elif int(row[0]) != SYSTEM_LOG_SCHEMA_VERSION:
            version = int(row[0])
            self.db.close()
            raise RuntimeError(f"Unsupported system log schema version {version}")

    def close(self) -> None:
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    def append_event(self, event: Mapping[str, Any]) -> None:
        values = normalize_event(event)
        self.db.execute(
            """INSERT OR IGNORE INTO system_log_events(
               event_id,timestamp_utc,observation_timestamp,ingestion_timestamp,
               device_id,device_name,severity,category,source,event_type,message,
               previous_value_json,requested_value_json,observed_value_json,unit,
               register_address,register_hex,function_code,verification_status,
               session_id,correlation_id,evidence_reference,provenance,
               metadata_json,details_json,occurrence_count,first_occurrence_utc,
               last_occurrence_utc,aggregation_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (values["event_id"], values["timestamp_utc"],
             values.get("observation_timestamp"), values["ingestion_timestamp"],
             values.get("device_id"), values.get("device_name"),
             values["severity"], values["category"], values["source"],
             values["event_type"], values["message"],
             _safe_json(values.get("previous_value")),
             _safe_json(values.get("requested_value")),
             _safe_json(values.get("observed_value")),
             values.get("unit"), values.get("register_address"),
             values.get("register_hex"), values.get("function_code"),
             values.get("verification_status"), values.get("session_id"),
             values.get("correlation_id"), values.get("evidence_reference"),
             values.get("provenance"), _safe_json(values.get("metadata")),
             _safe_json(values.get("details")), int(values.get("occurrence_count", 1)),
             values.get("first_occurrence_utc"), values.get("last_occurrence_utc"),
             values.get("aggregation_key")))
        self.db.commit()

    def update_aggregate(self, event_id: str, occurrence_count: int,
                         last_occurrence_utc: str, message: str,
                         metadata: Mapping[str, Any] | None = None) -> bool:
        metadata_text = None if metadata is None else _safe_json(metadata)
        if metadata_text is None:
            cursor = self.db.execute(
                """UPDATE system_log_events SET occurrence_count=?,
                   last_occurrence_utc=?,message=? WHERE event_id=?""",
                (int(occurrence_count), last_occurrence_utc,
                 redact_text(message), event_id))
        else:
            cursor = self.db.execute(
                """UPDATE system_log_events SET occurrence_count=?,
                   last_occurrence_utc=?,message=?,metadata_json=? WHERE event_id=?""",
                (int(occurrence_count), last_occurrence_utc,
                 redact_text(message), metadata_text, event_id))
        self.db.commit()
        return bool(cursor.rowcount)

    def storage_bytes(self) -> dict[str, Any]:
        return storage_file_usage(self.path)

    def _reclaim_space(self) -> dict[str, Any]:
        """Non-blocking WAL checkpoint and incremental reclaim (never VACUUM).

        A concurrent reader holding a WAL snapshot prevents WAL truncation.
        The checkpoint uses ``busy_timeout=0`` so the writer never stalls and
        reports ``blocked`` instead of looping over repeated deletes while the
        WAL cannot shrink. The caller stops size pruning until a later check.
        """
        info: dict[str, Any] = {
            "checkpointed": False,
            "blocked": False,
            "vacuumed": False,
            "error": None,
        }
        try:
            self.db.commit()
        except sqlite3.Error:
            pass
        try:
            self.db.execute("PRAGMA busy_timeout=0")
            try:
                row = self.db.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            except sqlite3.Error as exc:
                info["blocked"] = True
                info["error"] = redact_text(f"{type(exc).__name__}: {exc}")
                return info
            if row is not None and int(row[0] or 0) != 0:
                info["blocked"] = True
                return info
            info["checkpointed"] = True
            try:
                self.db.execute("PRAGMA incremental_vacuum").fetchall()
                info["vacuumed"] = True
            except sqlite3.Error as exc:
                # A busy vacuum is non-fatal; deleted pages remain reusable on
                # the SQLite freelist. Avoid repeated blocking work.
                info["error"] = redact_text(f"{type(exc).__name__}: {exc}")
            try:
                row = self.db.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            except sqlite3.Error as exc:
                info["blocked"] = True
                info["error"] = redact_text(f"{type(exc).__name__}: {exc}")
                return info
            if row is not None and int(row[0] or 0) != 0:
                info["blocked"] = True
                return info
        finally:
            try:
                self.db.execute("PRAGMA busy_timeout=15000")
            except sqlite3.Error:
                pass
            try:
                self.db.commit()
            except sqlite3.Error:
                pass
        return info

    def _delete_older_than_batched(
            self, cutoff_utc: str, *,
            batch_size: int = RETENTION_DELETE_BATCH,
            max_batches: int = RETENTION_MAX_BATCHES
    ) -> tuple[int, int, bool]:
        """Delete expired operational rows in bounded transactions.

        Each batch is independently committed/reclaimed so a large retention
        backlog never holds one long write transaction. The policy remains
        oldest-first deletion of only the dedicated System Log table.
        """
        removed_total = 0
        batches = 0
        truncated = False
        size = max(1, int(batch_size))
        for _ in range(max(1, int(max_batches))):
            cursor = self.db.execute(
                """DELETE FROM system_log_events WHERE seq IN (
                     SELECT seq FROM system_log_events
                     WHERE timestamp_utc < ?
                     ORDER BY timestamp_utc ASC, seq ASC LIMIT ?)""",
                (cutoff_utc, size))
            self.db.commit()
            removed = int(cursor.rowcount or 0)
            if removed == 0:
                break
            removed_total += removed
            batches += 1
            if removed < size:
                break
        else:
            truncated = bool(self.db.execute(
                "SELECT 1 FROM system_log_events WHERE timestamp_utc<? LIMIT 1",
                (cutoff_utc,)).fetchone())
        return removed_total, batches, truncated

    def prune(self, cutoff_utc: str) -> int:
        removed, _batches, _truncated = self._delete_older_than_batched(cutoff_utc)
        return removed

    def enforce_limits(self, *, time_cutoff_utc: str | None = None,
                       max_size_bytes: int | None = None,
                       now_utc: str | None = None) -> dict[str, Any]:
        """Enforce temporal retention and bounded SQLite+WAL+SHM storage.

        Deletes only dedicated operational events, oldest first, in bounded
        batches. Pages are reclaimed with WAL checkpoint + incremental_vacuum
        under size pressure; no full VACUUM is executed automatically.
        """
        before = self.storage_bytes()
        result: dict[str, Any] = {
            "checked_at_utc": now_utc or _now_iso(),
            "time_cutoff_utc": time_cutoff_utc,
            "max_size_bytes": max_size_bytes,
            "storage_before": before,
            "time_pruned_events": 0,
            "time_prune_batches": 0,
            "time_prune_truncated": False,
            "size_pruned_events": 0,
            "size_prune_batches": 0,
            "pruned_events": 0,
            "reclaimed_pages": False,
            "wal_checkpoint_blocked": False,
            "reclaim_stopped_reason": None,
            "budget_satisfied": True,
            "stored_events": None,
            "storage_after": before,
        }
        if time_cutoff_utc:
            removed, batches, truncated = self._delete_older_than_batched(
                time_cutoff_utc)
            result["time_pruned_events"] = removed
            result["time_prune_batches"] = batches
            result["time_prune_truncated"] = truncated
        current = self.storage_bytes()
        if max_size_bytes is not None and max_size_bytes > 0 and \
                current["total_bytes"] > max_size_bytes:
            reclaim = self._reclaim_space()
            result["reclaimed_pages"] = bool(
                result["reclaimed_pages"] or reclaim["checkpointed"] or
                reclaim["vacuumed"])
            if reclaim["blocked"]:
                result["wal_checkpoint_blocked"] = True
                result["reclaim_stopped_reason"] = "wal_checkpoint_blocked"
            current = self.storage_bytes()
            if not reclaim["blocked"]:
                remaining = self.count()
                for _ in range(RETENTION_MAX_BATCHES):
                    if current["total_bytes"] <= max_size_bytes:
                        break
                    if remaining == 0:
                        reclaim = self._reclaim_space()
                        result["reclaimed_pages"] = bool(
                            result["reclaimed_pages"] or reclaim["checkpointed"] or
                            reclaim["vacuumed"])
                        if reclaim["blocked"]:
                            result["wal_checkpoint_blocked"] = True
                            result["reclaim_stopped_reason"] = "wal_checkpoint_blocked"
                        current = self.storage_bytes()
                        break
                    # Adaptive small batch (capped) avoids overshooting the
                    # budget while keeping every delete transaction bounded.
                    batch = min(
                        RETENTION_SIZE_BATCH_MAX,
                        max(32, max(1, remaining // 10)))
                    cursor = self.db.execute(
                        """DELETE FROM system_log_events WHERE seq IN (
                             SELECT seq FROM system_log_events
                             ORDER BY timestamp_utc ASC, seq ASC LIMIT ?)""",
                        (batch,))
                    self.db.commit()
                    removed = int(cursor.rowcount or 0)
                    remaining = max(0, remaining - removed)
                    result["size_pruned_events"] += removed
                    result["size_prune_batches"] += 1
                    reclaim = self._reclaim_space()
                    result["reclaimed_pages"] = bool(
                        result["reclaimed_pages"] or reclaim["checkpointed"] or
                        reclaim["vacuumed"])
                    if reclaim["blocked"]:
                        result["wal_checkpoint_blocked"] = True
                        result["reclaim_stopped_reason"] = "wal_checkpoint_blocked"
                        current = self.storage_bytes()
                        break
                    current = self.storage_bytes()
                    if removed == 0:
                        break
        result["pruned_events"] = (result["time_pruned_events"] +
                                   result["size_pruned_events"])
        result["storage_after"] = current
        result["stored_events"] = self.count()
        result["budget_satisfied"] = (
            max_size_bytes is None or max_size_bytes <= 0 or
            current["total_bytes"] <= max_size_bytes)
        return result

    def _row_event(self, row: sqlite3.Row) -> dict[str, Any]:
        event = {
            "event_id": row["event_id"],
            "seq": row["seq"],
            "timestamp_utc": row["timestamp_utc"],
            "observation_timestamp": row["observation_timestamp"],
            "ingestion_timestamp": row["ingestion_timestamp"],
            "device_id": row["device_id"],
            "device_name": row["device_name"],
            "severity": row["severity"],
            "category": row["category"],
            "category_label": CATEGORY_LABELS.get(row["category"], row["category"]),
            "source": row["source"],
            "event_type": row["event_type"],
            "message": row["message"],
            "previous_value": _load_json(row["previous_value_json"]),
            "requested_value": _load_json(row["requested_value_json"]),
            "observed_value": _load_json(row["observed_value_json"]),
            "unit": row["unit"],
            "register_address": row["register_address"],
            "register_hex": row["register_hex"] or _register_hex(row["register_address"]),
            "function_code": row["function_code"],
            "verification_status": row["verification_status"],
            "session_id": row["session_id"],
            "correlation_id": row["correlation_id"],
            "evidence_reference": row["evidence_reference"],
            "provenance": row["provenance"],
            "provenance_label": PROVENANCE_LABELS.get(
                row["provenance"], row["provenance"]),
            "metadata": _load_json(row["metadata_json"], {}) or {},
            "details": _load_json(row["details_json"], {}) or {},
            "occurrence_count": row["occurrence_count"] or 1,
            "first_occurrence_utc": row["first_occurrence_utc"] or row["timestamp_utc"],
            "last_occurrence_utc": row["last_occurrence_utc"] or row["timestamp_utc"],
            "aggregation_key": row["aggregation_key"],
        }
        return event

    @staticmethod
    def _event_filter(*, start: str | None = None, end: str | None = None,
                      device_ids: list[str] | None = None,
                      severities: list[str] | None = None,
                      categories: list[str] | None = None,
                      sources: list[str] | None = None,
                      search: str | None = None,
                      session_id: str | None = None,
                      before: str | None = None,
                      before_event_id: str | None = None,
                      after: str | None = None,
                      after_event_id: str | None = None
                      ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start:
            clauses.append("timestamp_utc>=?")
            params.append(start)
        if end:
            clauses.append("timestamp_utc<=?")
            params.append(end)
        if device_ids is not None:
            if not device_ids:
                clauses.append("device_id IS NULL")
            else:
                clauses.append("device_id IN (" + ",".join("?" for _ in device_ids) + ")")
                params.extend(device_ids)
        if severities:
            clauses.append("severity IN (" + ",".join("?" for _ in severities) + ")")
            params.extend(severities)
        if categories:
            clauses.append("category IN (" + ",".join("?" for _ in categories) + ")")
            params.extend(categories)
        if sources:
            lowered = [str(item).lower() for item in sources]
            clauses.append("LOWER(source) IN (" + ",".join("?" for _ in lowered) + ")")
            params.extend(lowered)
        if session_id:
            clauses.append("session_id=?")
            params.append(session_id)
        if search:
            # Match the same fields as Python _matches(), with literal
            # substring semantics (wildcards escaped).
            case_sql = "CASE category " + " ".join(
                "WHEN ? THEN ?" for _ in CATEGORY_LABELS
            ) + " ELSE category END"
            case_params: list[Any] = []
            for key, label in CATEGORY_LABELS.items():
                case_params.extend((key, label))
            haystack = (
                "LOWER(message || ' ' || event_type || ' ' || source || ' ' || "
                "category || ' ' || " + case_sql + " || ' ' || "
                "COALESCE(device_name,'') || ' ' || COALESCE(device_id,'') || "
                "' ' || COALESCE(verification_status,'') || ' ' || "
                "COALESCE(register_hex,''))")
            escaped = (str(search).strip().lower()
                       .replace("\\", "\\\\").replace("%", "\\%")
                       .replace("_", "\\_"))
            clauses.append(f"{haystack} LIKE ? ESCAPE '\\'")
            params.extend(case_params)
            params.append(f"%{escaped}%")
        if before:
            if before_event_id:
                clauses.append(
                    "(timestamp_utc<? OR (timestamp_utc=? AND event_id<?))")
                params.extend((before, before, before_event_id))
            else:
                clauses.append("timestamp_utc<?")
                params.append(before)
        if after:
            if after_event_id:
                clauses.append(
                    "(timestamp_utc>? OR (timestamp_utc=? AND event_id>?))")
                params.extend((after, after, after_event_id))
            else:
                clauses.append("timestamp_utc>?")
                params.append(after)
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    def list_events(self, *, start: str | None = None, end: str | None = None,
                    device_ids: list[str] | None = None,
                    severities: list[str] | None = None,
                    categories: list[str] | None = None,
                    sources: list[str] | None = None,
                    search: str | None = None,
                    session_id: str | None = None,
                    before: str | None = None,
                    before_event_id: str | None = None,
                    after: str | None = None,
                    after_event_id: str | None = None,
                    limit: int = MAX_SCAN_EVENTS,
                    order: str = "desc") -> tuple[list[dict[str, Any]], bool]:
        where, params = self._event_filter(
            start=start, end=end, device_ids=device_ids,
            severities=severities, categories=categories, sources=sources,
            search=search, session_id=session_id,
            before=before, before_event_id=before_event_id,
            after=after, after_event_id=after_event_id)
        direction = "ASC" if str(order).lower() == "asc" else "DESC"
        bounded = max(1, min(int(limit), MAX_SCAN_EVENTS))
        rows = self.db.execute(
            f"""SELECT * FROM system_log_events {where}
                ORDER BY timestamp_utc {direction}, event_id {direction}
                LIMIT ?""", (*params, bounded + 1)).fetchall()
        truncated = len(rows) > bounded
        return [self._row_event(row) for row in rows[:bounded]], truncated

    def count_events(self, *, start: str | None = None, end: str | None = None,
                     device_ids: list[str] | None = None,
                     severities: list[str] | None = None,
                     categories: list[str] | None = None,
                     sources: list[str] | None = None,
                     search: str | None = None,
                     session_id: str | None = None,
                     before: str | None = None,
                     before_event_id: str | None = None,
                     after: str | None = None,
                     after_event_id: str | None = None) -> int:
        where, params = self._event_filter(
            start=start, end=end, device_ids=device_ids,
            severities=severities, categories=categories, sources=sources,
            search=search, session_id=session_id,
            before=before, before_event_id=before_event_id,
            after=after, after_event_id=after_event_id)
        try:
            row = self.db.execute(
                f"SELECT count(*) FROM system_log_events {where}", params).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0

    def count(self) -> int:
        try:
            return int(self.db.execute(
                "SELECT count(*) FROM system_log_events").fetchone()[0])
        except sqlite3.Error:
            return 0

    def range(self) -> dict[str, Any]:
        try:
            row = self.db.execute(
                "SELECT min(timestamp_utc),max(timestamp_utc),count(*) "
                "FROM system_log_events").fetchone()
        except sqlite3.Error:
            row = None
        return {"oldest": row[0] if row else None,
                "newest": row[1] if row else None,
                "count": int(row[2]) if row and row[2] is not None else 0}


class SystemLogRecorder:
    """Non-blocking bounded-queue writer and live-event aggregator."""

    def __init__(self, path: str | Path, *,
                 retention_hours: int | None = None,
                 max_size_mb: int | float = DEFAULT_SYSTEM_LOG_MAX_SIZE_MB,
                 queue_size: int = 1024,
                 aggregation_window_s: float = AGGREGATION_WINDOW_S,
                 on_message=None):
        self.path = str(path)
        self.retention_hours = _validate_retention_hours(retention_hours)
        self.max_size_mb = _validate_max_size_mb(max_size_mb)
        self.max_size_bytes = max(1, int(float(self.max_size_mb) * 1024 * 1024))
        self.aggregation_window_s = float(aggregation_window_s)
        self._queue: queue.Queue = queue.Queue(maxsize=max(8, int(queue_size)))
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._pending = 0
        self._dropped = 0
        self._storage_error: str | None = None
        self._retention_error: str | None = None
        self._pruned_removed = 0
        self._last_retention_check_monotonic = 0.0
        self._last_retention_check_at: str | None = None
        self._last_size_check_monotonic = 0.0
        self._last_size_check_at: str | None = None
        self._last_retention_result: dict[str, Any] | None = None
        self._on_message = on_message
        self._aggregates: dict[str, dict[str, Any]] = {}
        self._seen_ids: OrderedDict[str, None] = OrderedDict()
        self._started = False
        self._closed = False
        self._writer = threading.Thread(target=self._writer_loop,
                                        name="sofar-system-log", daemon=True)

    def _notify(self, message: Mapping[str, Any]) -> None:
        callback = self._on_message
        if callback is None:
            return
        try:
            callback(dict(message))
        except Exception:
            # A subscriber/transport failure must never break recording.
            pass

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._writer.start()

    def _drop_oldest_for_space(self) -> None:
        try:
            self._queue.get_nowait()
            self._queue.task_done()
        except queue.Empty:
            return
        with self._lock:
            self._pending = max(0, self._pending - 1)
            self._dropped += 1
        self._notify({"type": "overflow", "dropped": self._dropped,
                      "message": "System Log writer queue overflow; oldest pending event dropped"})

    def _enqueue(self, operation: str, event: dict[str, Any]) -> None:
        self.start()
        item = (operation, dict(event))
        while True:
            try:
                self._queue.put_nowait(item)
                with self._lock:
                    self._pending += 1
                    self._condition.notify_all()
                return
            except queue.Full:
                self._drop_oldest_for_space()

    def _remember_id(self, event_id: str) -> bool:
        if event_id in self._seen_ids:
            return False
        self._seen_ids[event_id] = None
        while len(self._seen_ids) > 8192:
            self._seen_ids.popitem(last=False)
        return True

    def record(self, event: Mapping[str, Any]) -> dict[str, Any]:
        values = normalize_event(event)
        aggregation_key = values.get("aggregation_key")
        now_mono = time.monotonic()
        with self._lock:
            existing = (self._aggregates.get(aggregation_key)
                        if aggregation_key else None)
            if existing is not None:
                last_ts = existing.get("_last_monotonic", 0.0)
                if now_mono - last_ts <= self.aggregation_window_s:
                    base_message = existing["metadata"].get("base_message") or existing["message"]
                    count = int(existing.get("occurrence_count", 1)) + 1
                    existing["occurrence_count"] = count
                    existing["last_occurrence_utc"] = values["timestamp_utc"]
                    existing["message"] = f"{base_message} (repeated {count} times)"
                    existing["metadata"]["base_message"] = base_message
                    existing["metadata"]["occurrence_count"] = count
                    existing["metadata"]["last_occurrence_utc"] = values["timestamp_utc"]
                    existing["_last_monotonic"] = now_mono
                    updated = {k: v for k, v in existing.items()
                               if not k.startswith("_")}
                    operation = "update"
                    result = updated
                else:
                    existing = None
            if existing is None:
                values["metadata"]["base_message"] = values["message"]
                if aggregation_key:
                    values["_last_monotonic"] = now_mono
                    self._aggregates[aggregation_key] = values
                    result = {k: v for k, v in values.items()
                              if not k.startswith("_")}
                else:
                    result = values
                if not self._remember_id(result["event_id"]):
                    return result
                operation = "append"
        self._enqueue(operation, result)
        self._notify({"type": "event_update" if operation == "update" else "event",
                      "event": result})
        return result

    def set_retention_hours(self, hours: int | None) -> None:
        """Follow runtime changes to the inherited retention_hours policy."""
        with self._lock:
            self.retention_hours = _validate_retention_hours(hours)

    def _time_cutoff(self, now: datetime) -> str | None:
        with self._lock:
            hours = self.retention_hours
        if hours is None:
            return None
        return (now.astimezone(timezone.utc) -
                timedelta(hours=hours)).isoformat()

    def prune_due(self, *, force: bool = False, now: datetime | None = None) -> None:
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            mono = time.monotonic()
            if not force and \
                    mono - self._last_retention_check_monotonic < RETENTION_CHECK_INTERVAL_S:
                return
            self._last_retention_check_monotonic = mono
        self._enqueue("retention", {"now": current.isoformat(), "include_time": True})

    def _run_retention(self, store: SystemLogStore, now: datetime,
                       *, include_time: bool = True) -> dict[str, Any]:
        cutoff = self._time_cutoff(now) if include_time else None
        result = store.enforce_limits(
            time_cutoff_utc=cutoff, max_size_bytes=self.max_size_bytes,
            now_utc=now.isoformat())
        with self._lock:
            self._last_retention_result = result
            self._pruned_removed += int(result.get("pruned_events", 0))
            self._retention_error = None
            if include_time:
                self._last_retention_check_at = now.isoformat()
                self._last_retention_check_monotonic = time.monotonic()
        if result.get("pruned_events") or not result.get("budget_satisfied", True):
            self._notify_health()
        return result

    def flush(self, timeout: float = 5.0) -> bool:
        if not self._started:
            return True
        deadline = time.monotonic() + max(0.0, float(timeout))

        def wait_pending() -> bool:
            with self._condition:
                while self._pending > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._condition.wait(min(0.05, remaining))
                return True

        if not wait_pending():
            return False
        # Queueing the barrier only once the queue is empty guarantees space,
        # so a flush never displaces a pending event and finalizes any size
        # budget enforcement after the last queued event.
        if not self._closed:
            try:
                self._queue.put_nowait(("barrier", {}))
            except queue.Full:
                return wait_pending()
            with self._lock:
                self._pending += 1
                self._condition.notify_all()
            return wait_pending()
        return True

    def health(self) -> dict[str, Any]:
        with self._lock:
            pending = self._pending
            dropped = self._dropped
            storage_error = self._storage_error
            retention_error = self._retention_error
            pruned = self._pruned_removed
            last_result = self._last_retention_result
            last_check = self._last_retention_check_at
            last_size_check = self._last_size_check_at
        try:
            depth = self._queue.qsize()
        except Exception:
            depth = pending
        usage = storage_file_usage(self.path)
        with self._lock:
            retention_hours = self.retention_hours
        return {
            "retention_hours": retention_hours,
            "retention_inherits": "retention_hours",
            "max_size_mb": self.max_size_mb,
            "max_size_bytes": self.max_size_bytes,
            "storage_bytes": usage,
            "over_budget": usage["total_bytes"] > self.max_size_bytes,
            "last_retention_check_at": last_check,
            "last_size_check_at": last_size_check,
            "last_retention_result": last_result,
            "retention_check_interval_s": RETENTION_CHECK_INTERVAL_S,
            "size_check_event_interval": SIZE_CHECK_EVENT_INTERVAL,
            "size_check_time_interval_s": SIZE_CHECK_TIME_INTERVAL_S,
            "queue_depth": depth,
            "pending": pending,
            "dropped_events": dropped,
            "storage_error": storage_error,
            "retention_error": retention_error,
            "pruned_events": pruned,
            "writer_started": self._started,
        }

    def _writer_loop(self) -> None:
        store: SystemLogStore | None = None
        appends_since_size_check = 0
        payload_bytes_since_check = 0
        try:
            try:
                store = SystemLogStore(self.path)
            except Exception as exc:
                with self._lock:
                    self._storage_error = redact_text(f"{type(exc).__name__}: {exc}")
                self._notify_health()
            while True:
                try:
                    item = self._queue.get(timeout=30.0)
                except queue.Empty:
                    item = False
                if item is None:
                    break
                if item is False:
                    if store is not None:
                        mono = time.monotonic()
                        with self._lock:
                            due = (mono - self._last_retention_check_monotonic >=
                                   RETENTION_CHECK_INTERVAL_S)
                        if due:
                            try:
                                self._run_retention(
                                    store, datetime.now(timezone.utc),
                                    include_time=True)
                            except Exception as exc:
                                with self._lock:
                                    self._retention_error = redact_text(
                                        f"{type(exc).__name__}: {exc}")
                                self._notify_health()
                    continue
                try:
                    operation, payload = item
                    if operation == "append" and store is not None:
                        try:
                            store.append_event(payload)
                            appends_since_size_check += 1
                            payload_bytes_since_check += len(json.dumps(
                                payload, default=str).encode("utf-8"))
                        except Exception as exc:
                            with self._lock:
                                self._storage_error = redact_text(
                                    f"{type(exc).__name__}: {exc}")
                            self._notify_health()
                    elif operation == "update" and store is not None:
                        try:
                            updated = store.update_aggregate(
                                payload["event_id"], payload["occurrence_count"],
                                payload["last_occurrence_utc"], payload["message"],
                                payload.get("metadata"))
                            if not updated:
                                store.append_event(payload)
                        except Exception as exc:
                            with self._lock:
                                self._storage_error = redact_text(
                                    f"{type(exc).__name__}: {exc}")
                            self._notify_health()
                    elif operation == "retention" and store is not None:
                        now = parse_timestamp(payload.get("now")) or \
                            datetime.now(timezone.utc)
                        try:
                            self._run_retention(
                                store, now.astimezone(timezone.utc),
                                include_time=bool(payload.get("include_time", True)))
                        except Exception as exc:
                            with self._lock:
                                self._retention_error = redact_text(
                                    f"{type(exc).__name__}: {exc}")
                            self._notify_health()
                    elif operation == "barrier" and store is not None:
                        try:
                            if store.storage_bytes()["total_bytes"] > self.max_size_bytes:
                                self._run_retention(
                                    store, datetime.now(timezone.utc),
                                    include_time=False)
                                with self._lock:
                                    self._last_size_check_at = _now_iso()
                                    self._last_size_check_monotonic = time.monotonic()
                        except Exception as exc:
                            with self._lock:
                                self._retention_error = redact_text(
                                    f"{type(exc).__name__}: {exc}")
                            self._notify_health()
                    if store is not None:
                        mono = time.monotonic()
                        with self._lock:
                            time_retention_due = (
                                mono - self._last_retention_check_monotonic >=
                                RETENTION_CHECK_INTERVAL_S)
                            size_check_due = (
                                appends_since_size_check >= SIZE_CHECK_EVENT_INTERVAL or
                                (appends_since_size_check > 0 and
                                 payload_bytes_since_check >= 256 * 1024) or
                                (appends_since_size_check > 0 and
                                 mono - self._last_size_check_monotonic >=
                                 SIZE_CHECK_TIME_INTERVAL_S))
                        if time_retention_due:
                            try:
                                self._run_retention(
                                    store, datetime.now(timezone.utc),
                                    include_time=True)
                                appends_since_size_check = 0
                                payload_bytes_since_check = 0
                                with self._lock:
                                    self._last_size_check_at = _now_iso()
                                    self._last_size_check_monotonic = time.monotonic()
                            except Exception as exc:
                                with self._lock:
                                    self._retention_error = redact_text(
                                        f"{type(exc).__name__}: {exc}")
                                self._notify_health()
                        elif size_check_due:
                            try:
                                self._run_retention(
                                    store, datetime.now(timezone.utc),
                                    include_time=False)
                                appends_since_size_check = 0
                                payload_bytes_since_check = 0
                                with self._lock:
                                    self._last_size_check_at = _now_iso()
                                    self._last_size_check_monotonic = time.monotonic()
                            except Exception as exc:
                                with self._lock:
                                    self._retention_error = redact_text(
                                        f"{type(exc).__name__}: {exc}")
                                self._notify_health()
                finally:
                    self._queue.task_done()
                    with self._lock:
                        self._pending = max(0, self._pending - 1)
                        self._condition.notify_all()
        finally:
            if store is not None:
                store.close()

    def _notify_health(self) -> None:
        try:
            self._notify({"type": "health", "health": self.health()})
        except Exception:
            pass

    def close(self) -> None:
        if not self._started or self._closed:
            return
        self.flush(timeout=5.0)
        self._closed = True
        try:
            self._queue.put(None, timeout=2.0)
        except queue.Full:
            self._drop_oldest_for_space()
            try:
                self._queue.put(None, timeout=1.0)
            except queue.Full:
                pass
        self._writer.join(timeout=5.0)


def _audit_path(runtime) -> Path:
    config = getattr(runtime, "ems_config", None)
    if config is not None and getattr(config, "database", None):
        return Path(config.database).with_name("ari-sofar-control-audit.sqlite")
    return Path(runtime.queries.path).with_name("ari-sofar-control-audit.sqlite")


def _devices_for(runtime, device_ids: list[str] | None) -> list[dict[str, str]]:
    configured = [{"id": device.id, "name": getattr(device, "name", device.id)}
                  for device in getattr(runtime.settings, "devices", ())]
    if not device_ids:
        return configured
    wanted = set(device_ids)
    selected = [item for item in configured if item["id"] in wanted]
    missing = [item for item in device_ids if item not in {d["id"] for d in configured}]
    if missing:
        raise KeyError(f"Unknown device: {missing[0]}")
    return selected


def _state_interpretation(value: Any) -> str:
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        return "unknown state code"
    if numeric == 2:
        return "grid-connected (documented for the applicable G3 register map)"
    return f"undocumented state code {numeric} (preserved)"


def _specific_blocker_reasons(details: Mapping[str, Any],
                              event: Mapping[str, Any]) -> str:
    """Return the concrete blocker detail text for a refused/failed command."""
    payload = details.get("payload") if isinstance(details, Mapping) else None
    candidates: list[Mapping[str, Any]] = []
    verification_candidates: list[Mapping[str, Any]] = []
    if isinstance(payload, Mapping):
        for source in (
                payload.get("blockers"),
                (payload.get("preflight") or {}).get("blockers")
                if isinstance(payload.get("preflight"), Mapping) else None,
                (payload.get("verification_record") or {}).get("blockers")
                if isinstance(payload.get("verification_record"), Mapping) else None):
            if isinstance(source, list):
                candidates.extend(item for item in source if isinstance(item, Mapping))
        verification = payload.get("verification_record")
        timing = None
        if isinstance(verification, Mapping):
            timing = (verification.get("execution_timing") or
                      verification.get("timing"))
        if timing is None and isinstance(payload.get("timing"), Mapping):
            timing = payload.get("timing")
        waits = timing.get("preflight_waits") if isinstance(timing, Mapping) else None
        if isinstance(waits, list) and waits:
            last_wait = waits[-1] if isinstance(waits[-1], Mapping) else {}
            for item in last_wait.get("freshness_blockers") or ():
                if not isinstance(item, Mapping):
                    continue
                measurement = item.get("measurement")
                if not measurement:
                    continue
                quality = str(item.get("quality") or "not control-usable")
                detail = (f"Required measurement {measurement} is "
                          f"{quality} for control")
                if quality == "unsupported":
                    detail = (f"Required measurement {measurement} is unsupported "
                              "by the capability mask for control")
                verification_candidates.append({"detail": detail,
                                                "measurement": measurement})
        if not candidates:
            candidates.extend(verification_candidates)
    for source in (details.get("blockers") if isinstance(details, Mapping) else None,
                   event.get("blockers")):
        if isinstance(source, list):
            candidates.extend(item for item in source if isinstance(item, Mapping))
    reasons: list[str] = []
    for item in candidates:
        detail = (item.get("detail") or item.get("message") or
                  item.get("reason") or item.get("code"))
        if not detail:
            continue
        text = " ".join(str(detail).split())
        measurement = item.get("measurement")
        quality = item.get("quality")
        if measurement and str(measurement) not in text:
            text += f" ({measurement})"
        if (quality and str(quality).lower() not in text.lower() and
                "unsupported" not in text.lower()):
            text += f" (quality: {quality})"
        if text not in reasons:
            reasons.append(text)
    if not reasons:
        blockers = details.get("blockers") if isinstance(details, Mapping) else None
        if not blockers:
            blockers = event.get("blockers")
        if isinstance(blockers, list):
            reasons = list(dict.fromkeys(
                " ".join(str(item).split()) for item in blockers if item))
    return "; ".join(reasons[:6])


def _refusal_message(details: Mapping[str, Any], event: Mapping[str, Any],
                     original_event_type: str, reason: str) -> str:
    payload = details.get("payload") if isinstance(details, Mapping) else {}
    action = (details.get("refusal_action") if isinstance(details, Mapping) else None)
    if not action and isinstance(payload, Mapping):
        action = payload.get("action")
    if not action:
        action = "restore" if "restore" in original_event_type else "apply"
    label = "Restoration refused" if action == "restore" else "Apply refused"
    register = event.get("register_hex")
    if not register and isinstance(details, Mapping):
        register_info = details.get("register")
        if isinstance(register_info, Mapping):
            register = register_info.get("hex")
    if not register and isinstance(payload, Mapping):
        command = payload.get("command")
        if isinstance(command, Mapping):
            register = command.get("register_hex")
    if register:
        label += f" ({register})"
    return f"{label}: {reason}"


def _map_activity_event(event: Mapping[str, Any]) -> dict[str, Any]:
    original_event_type = event.get("event_type") or "activity_event"
    event_type = original_event_type
    event_class = event.get("event_class")
    result = event.get("result") or "info"
    created = event.get("created_at")
    device_id = event.get("device_id")
    device_name = event.get("device_name")
    details = event.get("details") if isinstance(event.get("details"), Mapping) else {}
    details_payload = (details.get("payload")
                       if isinstance(details.get("payload"), Mapping) else {})
    result_classification = details.get("result_classification")
    if result_classification is None:
        result_classification = details_payload.get("result_classification")
    category = "control"
    source = "Control"
    provenance = "existing_audit_record"
    verification = None
    severity = "INFO"
    if result == "verified":
        severity = "SUCCESS"
    elif result in ("failed", "rejected"):
        severity = "ERROR"
    elif result in ("unverified", "warning"):
        severity = "WARNING"
    if event_class == "physical_command":
        provenance = "operator_action"
        readback_match = event.get("readback_match")
        if result == "verified" and readback_match is True:
            verification = "verified"
            event_type = "command_verified"
        elif result == "verified":
            verification = "unverified_readback"
            severity = "WARNING"
            event_type = "command_readback_unverified"
        elif result == "failed":
            verification = "failed"
            event_type = "command_failed"
        elif result == "rejected":
            verification = "rejected"
            event_type = "command_rejected"
        elif result == "unverified":
            verification = "uncertain"
            event_type = "command_outcome_uncertain"
        else:
            verification = "observed"
            event_type = "command_observed"
    elif original_event_type in (
            "interactive_control_apply_requested",
            "interactive_control_restore_requested",
            "interactive_control_continuous_acquisition_started",
            "interactive_control_continuous_acquisition_stopped"):
        if original_event_type in (
                "interactive_control_continuous_acquisition_started",
                "interactive_control_continuous_acquisition_stopped"):
            category = "acquisition"
            source = "Control"
            verification = result
            event_type = ("acquisition_hold_started" if "started" in original_event_type
                          else "acquisition_hold_stopped")
        elif result == "verified":
            verification_record = details.get("verification_record")
            record_match = (verification_record.get("readback_match")
                            if isinstance(verification_record, Mapping) else None)
            readback = details.get("readback")
            readback_match = (readback.get("match")
                              if isinstance(readback, Mapping) else None)
            explicit_matches = [value for value in (
                event.get("readback_match"), record_match, readback_match)
                if isinstance(value, bool)]
            if explicit_matches and any(value is False for value in explicit_matches):
                verification = "verified_without_readback_match"
                severity = "WARNING"
                event_type = "command_readback_unverified"
            else:
                status_value = str(
                    details.get("status") or details_payload.get("status") or "").upper()
                zero_write = (
                    status_value == "ALREADY_ORIGINAL_NO_WRITE" or
                    str(result_classification or "") == "already_original_no_write")
                verified_readback = (
                    any(value is True for value in explicit_matches) or
                    str(result_classification or "") == "verified_readback" or
                    zero_write)
                if verified_readback:
                    verification = ("verified_no_write" if zero_write
                                    else "verified_readback")
                    event_type = ("restoration_verified" if "restore" in original_event_type
                                  else "command_verified")
                else:
                    verification = "verified_without_readback_match"
                    severity = "WARNING"
                    event_type = "command_readback_unverified"
        elif result == "rejected":
            verification = "rejected"
            event_type = ("restoration_failed" if "restore" in original_event_type
                          else "command_rejected")
        elif result == "failed":
            verification = "failed"
            event_type = ("restoration_failed" if "restore" in original_event_type
                          else "command_failed")
        elif result == "unverified":
            verification = "uncertain"
            event_type = "command_outcome_uncertain"
        else:
            verification = "requested"
            event_type = ("restoration_initiated" if "restore" in original_event_type
                          else "command_requested")
    elif original_event_type == "interactive_control_command_reviewed":
        verification = "reviewed"
        severity = "INFO"
        event_type = "command_reviewed"
    elif original_event_type == "interactive_control_proposal_updated":
        verification = "proposed"
        event_type = "command_proposed"
    elif original_event_type in ("interactive_control_session_requested",
                                 "interactive_control_session_ended"):
        verification = "session_lifecycle"
        event_type = ("control_session_requested"
                      if original_event_type.endswith("requested")
                      else "control_session_completed")
    elif original_event_type == "physical_session_original_snapshot_preserved":
        verification = "captured"
        event_type = "control_original_snapshot_preserved"
    elif original_event_type == "physical_restoration_sequence_completed":
        verification = "restored" if result == "verified" else result
        event_type = ("restoration_verified" if result == "verified"
                      else "restoration_failed")
    elif original_event_type == "physical_recovery_write_verified":
        verification = "verified"
        event_type = "reconciliation_verified"
    elif original_event_type == "physical_recovery_original_reconciled":
        verification = "reconciled"
        event_type = "reconciliation_completed"
    elif original_event_type == "physical_command_refused":
        category = "control"
        verification = "rejected"
        event_type = "command_rejected"
    elif original_event_type.startswith("interactive_control_preset_"):
        preset_map = {
            "interactive_control_preset_started": (
                "control_preset_started", "preset_started", "INFO"),
            "interactive_control_preset_stage_started": (
                "control_preset_stage_started", "preset_stage_started", "INFO"),
            "interactive_control_preset_stage_completed": (
                "control_preset_stage_verified", "preset_stage_verified", "SUCCESS"),
            "interactive_control_preset_completed": (
                "control_preset_completed", "preset_verified", "SUCCESS"),
            "interactive_control_preset_failed": (
                "control_preset_failed", "preset_failed", "ERROR"),
            "interactive_control_preset_cancelled": (
                "control_preset_cancelled", "preset_cancelled", "WARNING"),
            "interactive_control_preset_cancel_requested": (
                "control_preset_cancel_requested", "preset_cancel_requested", "INFO"),
        }
        mapped = preset_map.get(original_event_type)
        if mapped is not None:
            event_type, verification, mapped_severity = mapped
            severity = mapped_severity
            if original_event_type == "interactive_control_preset_stage_completed" \
                    and result != "verified":
                severity = "WARNING"
            elif original_event_type == "interactive_control_preset_completed" \
                    and result != "verified":
                severity = "WARNING"
        else:
            event_type = "control_preset_event"
            verification = result
    old_values = event.get("old_values")
    new_values = event.get("new_values")
    changes = event.get("changes") if isinstance(event.get("changes"), list) else []
    observed = None
    if isinstance(details.get("readback"), Mapping):
        observed = details["readback"].get("value")
        if observed is None:
            observed = details["readback"].get("decoded")
    if observed is None and isinstance(details.get("restored_or_current_values"), Mapping):
        observed = details.get("restored_or_current_values")
    unit = None
    if len(changes) == 1 and isinstance(changes[0], Mapping):
        field = str(changes[0].get("field") or "")
        if field.endswith("_w"):
            unit = "W"
        elif field.endswith("_a"):
            unit = "A"
        elif field.endswith("_v"):
            unit = "V"
    message = event.get("summary") or event.get("label") or event_type
    if original_event_type == "interactive_control_session_ended" and \
            "no physical command transmitted" in str(message).lower():
        message = "Interactive control session ended; this event transmitted no command"
    if old_values is not None or new_values is not None:
        parts = []
        if changes:
            for item in changes[:8]:
                if isinstance(item, Mapping) and (
                        item.get("old") is not None or item.get("new") is not None):
                    parts.append(f"{item.get('field')}: {item.get('old')} → {item.get('new')}")
        if parts:
            message = f"{message} ({'; '.join(parts)})"
    blocker_reason = _specific_blocker_reasons(details, event)
    if blocker_reason and result in ("rejected", "failed"):
        message = _refusal_message(
            details, event, original_event_type, blocker_reason)
    return make_event(
        event_id=f"activity:{event.get('activity_id')}",
        event_type=event_type,
        message=message,
        category=category,
        severity=severity,
        source=source,
        provenance=provenance,
        timestamp_utc=created,
        observation_timestamp=created,
        ingestion_timestamp=created,
        device_id=device_id,
        device_name=device_name,
        previous_value=old_values,
        requested_value=new_values,
        observed_value=observed,
        unit=unit,
        register_address=event.get("register_address"),
        function_code=event.get("function_code"),
        verification_status=verification,
        session_id=event.get("session_id"),
        correlation_id=event.get("activity_id"),
        evidence_reference=f"{event.get('source_table')}:{event.get('source_id')}",
        metadata={
            "activity_id": event.get("activity_id"),
            "original_activity_event_type": original_event_type,
            "event_class": event_class,
            "layer": event.get("layer"),
            "result": result,
            "physical_transmission": bool(event.get("physical_transmission")),
            "readback_match": event.get("readback_match"),
            "modbus_acknowledged": event.get("modbus_acknowledged"),
            "modbus_exception_code": event.get("modbus_exception_code"),
            "register_hex": event.get("register_hex"),
            "register_width": event.get("register_width"),
            "source_table": event.get("source_table"),
            "source_id": event.get("source_id"),
            "audit_chain": event.get("audit_chain"),
            "sequence": event.get("sequence"),
            "entry_hash": event.get("entry_hash"),
            "previous_hash": event.get("previous_hash"),
            "command_type": event.get("command_type"),
            "old_values": old_values,
            "new_values": new_values,
            "changes": changes,
            "blocker_reason": blocker_reason or None,
        },
        details={"activity_details": details},
    )


def _load_audit_events(runtime, devices: list[dict[str, str]],
                       start: str | None, end: str | None) -> list[dict[str, Any]]:
    from ari_sofar.control import activity as activity_module
    from ari_sofar.control.audit import ControlAuditStore
    path = _audit_path(runtime)
    if not path.is_file() or not devices:
        return []
    snapshot = {"sessions": [], "control_events": [], "physical_events": [],
                "physical_commands": []}
    try:
        store = ControlAuditStore(path, read_only=True)
        try:
            snapshot = store.activity_snapshot(
                [item["id"] for item in devices], start_at=start, end_at=end)
        finally:
            store.close()
        activity_events = activity_module.build_audit_events(
            snapshot, {item["id"]: item for item in devices})
    except (sqlite3.Error, OSError, ValueError):
        return []
    return [_map_activity_event(item) for item in activity_events]


def _state_event(device_id: str, device_name: str, row: Mapping[str, Any]) -> dict[str, Any]:
    previous = row.get("previous_value")
    observed = row.get("value")
    new_name = _state_interpretation(observed)
    old_name = _state_interpretation(previous)
    if observed == 2 and previous != 2:
        event_type = "inverter_grid_connected"
        severity = "SUCCESS"
        message = f"Inverter operating state {previous} → 2: grid-connected"
    elif previous == 2 and observed != 2:
        event_type = "inverter_grid_disconnected"
        severity = "WARNING"
        message = (f"Inverter operating state 2 → {observed}: left grid-connected "
                   f"({new_name})")
    else:
        event_type = "inverter_operating_state_changed"
        severity = "WARNING" if observed != 2 else "INFO"
        message = f"Inverter operating state {previous} → {observed}: {new_name}"
    return make_event(
        event_id=(f"observed_state:{device_id}:{row.get('measurement_id')}:"
                  f"{row.get('previous_measurement_id')}"),
        event_type=event_type,
        message=message,
        category="inverter",
        severity=severity,
        source="Inverter",
        provenance="derived_state_transition",
        timestamp_utc=row.get("response_received_at"),
        observation_timestamp=row.get("response_received_at"),
        device_id=device_id,
        device_name=device_name,
        previous_value=previous,
        observed_value=observed,
        unit="code",
        verification_status="observed_readback",
        evidence_reference=(f"measurement:{row.get('measurement_id')} "
                            f"cycle:{row.get('cycle_id')}"),
        metadata={
            "physical_transition_time": None,
            "previous_state_interpretation": old_name,
            "observed_state_interpretation": new_name,
            "previous_measurement_id": row.get("previous_measurement_id"),
            "previous_cycle_id": row.get("previous_cycle_id"),
            "measurement_id": row.get("measurement_id"),
            "cycle_id": row.get("cycle_id"),
            "previous_raw_words": row.get("previous_raw_words") or [],
            "raw_words": row.get("raw_words") or [],
            "catalogue_id": row.get("catalogue_id"),
            "catalogue_version": row.get("catalogue_version"),
            "semantic_status": row.get("semantic_status"),
        },
        details={"measurement_history": {
            "available": True,
            "timestamp": row.get("response_received_at"),
            "device_id": device_id,
            "measurement_id": row.get("measurement_id"),
            "cycle_id": row.get("cycle_id"),
            "window_seconds": 300,
            "exact_stored_measurement": True,
        }},
    )


def _fault_entries(faults: Mapping[str, Any]) -> dict[tuple[int, int], dict[str, Any]]:
    entries = {}
    for key, interpreted in (("active", True), ("unknown_active", False)):
        for item in faults.get(key) or []:
            if not isinstance(item, Mapping):
                continue
            try:
                address = int(item.get("address"))
                bit = int(item.get("bit"))
            except (TypeError, ValueError):
                continue
            entries[(address, bit)] = {**dict(item), "interpreted": bool(
                item.get("interpreted", interpreted))}
    return entries


def _fault_event(device_id: str, device_name: str, row: Mapping[str, Any],
                 item: Mapping[str, Any], direction: str) -> dict[str, Any]:
    address = item.get("address")
    bit = item.get("bit")
    name = item.get("name") or "Undocumented fault bit"
    description = item.get("description") or ""
    fault_number = item.get("fault_number")
    meter_related = "meter" in f"{name} {description}".lower()
    category = "meter_pcc" if meter_related else "faults_protection"
    if direction == "asserted":
        severity = "ERROR" if item.get("interpreted") else "WARNING"
        event_type = ("meter_fault_asserted" if meter_related
                      else "inverter_fault_asserted")
        message = (f"Fault asserted: {name} "
                   f"(bit {address}:{bit}, ID {fault_number})")
        if description:
            message += f" — {description}"
        verification = "observed_active_bit"
        observed = 1
        previous = 0
    else:
        severity = "SUCCESS"
        event_type = ("meter_fault_cleared" if meter_related
                      else "inverter_fault_cleared")
        message = (f"Fault cleared: {name} "
                   f"(bit {address}:{bit}, ID {fault_number})")
        verification = "observed_cleared_bit"
        observed = 0
        previous = 1
    return make_event(
        event_id=(f"fault:{device_id}:{row.get('snapshot_id')}:"
                  f"{row.get('parameter_id')}:{direction}:{address}:{bit}"),
        event_type=event_type,
        message=message,
        category=category,
        severity=severity,
        source="Meter" if meter_related else "Inverter",
        provenance="inverter_reported",
        timestamp_utc=(row.get("response_received_at") or row.get("started_at")),
        observation_timestamp=(row.get("response_received_at") or
                               row.get("started_at")),
        device_id=device_id,
        device_name=device_name,
        previous_value=previous,
        observed_value=observed,
        unit="bit",
        register_address=address,
        verification_status=verification,
        evidence_reference=(f"auxiliary_snapshot:{row.get('snapshot_id')}:"
                            f"{row.get('parameter_id')}"),
        metadata={
            "fault_number": fault_number,
            "name": name,
            "description": description,
            "interpreted": bool(item.get("interpreted")),
            "address": address,
            "register_hex": _register_hex(address),
            "bit": bit,
            "fault_map_version": fault_map_version(row),
            "fault_map_source": row.get("fault_map_source"),
            "firmware_applicability": row.get("firmware_applicability"),
            "raw_words": row.get("raw_words") or [],
            "snapshot_id": row.get("snapshot_id"),
            "parameter_id": row.get("parameter_id"),
        },
        details={"raw_fault_entry": _sanitize(dict(item)),
                 "measurement_history": {
                     "available": True,
                     "timestamp": row.get("response_received_at") or
                                  row.get("started_at"),
                     "device_id": device_id,
                     "snapshot_id": row.get("snapshot_id"),
                     "window_seconds": 300,
                     "exact_stored_measurement": False,
                 }},
    )


def fault_map_version(row: Mapping[str, Any]) -> Any:
    faults = row.get("_faults") or {}
    return faults.get("map_version")


def _fault_rows(queries_path: str | Path | None,
                devices: list[dict[str, str]],
                start: str | None, end: str | None,
                limit: int = 6000, *, boundary_before: str | None = None,
                ) -> tuple[list[dict[str, Any]], bool]:
    if not queries_path or not Path(queries_path).is_file() or not devices:
        return [], False
    ids = [item["id"] for item in devices]
    placeholders = ",".join("?" for _ in ids)
    try:
        uri = Path(queries_path).resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                             timeout=10, check_same_thread=False)
        db.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error):
        return [], False
    try:
        rows = db.execute(
            f"""SELECT s.snapshot_id,s.device_id,s.started_at,b.parameter_id,
                       b.block_id,b.raw_words_json,
                       COALESCE(b.response_received_at,b.request_started_at) AS observed_at,
                       v.value_json
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.kind='diagnostics_fault_status'
                  AND s.device_id IN ({placeholders})
                  AND b.parameter_id LIKE 'fault_words%'
                  AND b.outcome='success'
                  AND b.raw_words_json IS NOT NULL
                  AND v.value_json IS NOT NULL
                  AND (? IS NULL OR COALESCE(b.response_received_at,
                       b.request_started_at)>=?)
                  AND (? IS NULL OR COALESCE(b.response_received_at,
                       b.request_started_at)<=?)
                ORDER BY observed_at DESC,b.block_id DESC
                LIMIT ?""",
            (*ids, start, start, end, end, max(1, int(limit)) + 1)).fetchall()
        truncated = len(rows) > max(1, int(limit))
        selected = [dict(row) for row in rows[:max(1, int(limit))]]
        if selected:
            selected.reverse()
            boundary_rows = []
            boundary_at = boundary_before
            if boundary_at is None and selected:
                boundary_at = selected[0].get("observed_at")
            if boundary_at:
                for row in db.execute(
                        f"""WITH ranked AS (
                              SELECT s.snapshot_id,s.device_id,s.started_at,
                                     b.parameter_id,b.block_id,b.raw_words_json,
                                     COALESCE(b.response_received_at,
                                       b.request_started_at) AS observed_at,
                                     v.value_json,
                                     ROW_NUMBER() OVER (
                                       PARTITION BY s.device_id,b.parameter_id
                                       ORDER BY COALESCE(b.response_received_at,
                                         b.request_started_at) DESC,
                                         b.block_id DESC) AS rn
                              FROM auxiliary_snapshots s
                              JOIN auxiliary_blocks b
                                ON b.snapshot_id=s.snapshot_id
                              JOIN auxiliary_values v ON v.block_id=b.block_id
                              WHERE s.kind='diagnostics_fault_status'
                                AND s.device_id IN ({placeholders})
                                AND b.parameter_id LIKE 'fault_words%'
                                AND b.outcome='success'
                                AND b.raw_words_json IS NOT NULL
                                AND v.value_json IS NOT NULL
                                AND COALESCE(b.response_received_at,
                                     b.request_started_at)<?)
                            SELECT * FROM ranked WHERE rn=1""",
                        (*ids, boundary_at)):
                    item = dict(row)
                    item["_boundary"] = True
                    boundary_rows.append(item)
            return boundary_rows + selected, truncated
        return selected, truncated
    except sqlite3.Error:
        return [], False
    finally:
        db.close()


def _derive_fault_events(queries_path, devices, start, end,
                         *, with_status: bool = False):
    names = {item["id"]: item.get("name") for item in devices}
    rows, truncated = _fault_rows(queries_path, devices, start, end)
    state: dict[tuple[str, str], dict[tuple[int, int], dict[str, Any]]] = {}
    events: list[dict[str, Any]] = []
    for row in rows:
        value = _load_json(row.get("value_json"), {}) or {}
        faults = value.get("faults") if isinstance(value, Mapping) else None
        if not isinstance(faults, Mapping):
            continue
        current = _fault_entries(faults)
        key = (row["device_id"], row["parameter_id"])
        previous = state.get(key)
        observed = row.get("observed_at") or row.get("started_at")
        row["raw_words"] = _load_json(row.get("raw_words_json"), []) or []
        row["fault_map_source"] = faults.get("fault_map_source")
        row["firmware_applicability"] = value.get("firmware_applicability")
        row["_faults"] = faults
        in_window = ((start is None or (observed and observed >= start)) and
                     (end is None or (observed and observed <= end)))
        # Boundary rows are fetched to establish prior state; they never emit
        # a duplicate event at the edge of a time window.
        if row.get("_boundary"):
            state[key] = current
            continue
        if previous is None:
            if in_window:
                for item_key, item in sorted(current.items()):
                    events.append(_fault_event(
                        row["device_id"], names.get(row["device_id"]),
                        row, item, "asserted"))
        else:
            if in_window:
                for item_key, item in sorted(current.items()):
                    if item_key not in previous:
                        events.append(_fault_event(
                            row["device_id"], names.get(row["device_id"]),
                            row, item, "asserted"))
                for item_key, item in sorted(previous.items()):
                    if item_key not in current:
                        events.append(_fault_event(
                            row["device_id"], names.get(row["device_id"]),
                            row, item, "cleared"))
        state[key] = current
    return (events, truncated) if with_status else events


STATE_QUERY_LIMIT = 2000


def _derive_state_events(queries_path, devices, start, end,
                         *, with_status: bool = False):
    if not queries_path or not Path(queries_path).is_file() or not devices:
        return ([], False) if with_status else []
    names = {item["id"]: item.get("name") for item in devices}
    ids = [item["id"] for item in devices]
    try:
        uri = Path(queries_path).resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                             timeout=10, check_same_thread=False)
        db.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error):
        return ([], False) if with_status else []
    events: list[dict[str, Any]] = []
    truncated = False
    try:
        for device_id in ids:
            try:
                rows = db.execute(
                    """SELECT m.measurement_id,m.cycle_id,m.response_received_at,
                              m.value,m.raw_words_json,m.catalogue_id,
                              m.catalogue_version,m.semantic_status
                       FROM measurements m
                       JOIN cycles c ON c.cycle_id=m.cycle_id
                       WHERE m.device_id=?
                         AND m.name='inverter_operating_state'
                         AND c.completed_at IS NOT NULL
                         AND (? IS NULL OR m.response_received_at>=?)
                         AND (? IS NULL OR m.response_received_at<=?)
                       ORDER BY m.response_received_at DESC,m.measurement_id DESC
                       LIMIT ?""",
                    (device_id, start, start, end, end,
                     STATE_QUERY_LIMIT + 1)).fetchall()
            except sqlite3.Error:
                continue
            if len(rows) > STATE_QUERY_LIMIT:
                truncated = True
                rows = rows[:STATE_QUERY_LIMIT]
            if not rows:
                continue
            rows = list(reversed(rows))
            first = rows[0]
            previous_row = db.execute(
                """SELECT m.measurement_id,m.cycle_id,m.response_received_at,
                          m.value,m.raw_words_json
                   FROM measurements m
                   JOIN cycles c ON c.cycle_id=m.cycle_id
                   WHERE m.device_id=?
                     AND m.name='inverter_operating_state'
                     AND c.completed_at IS NOT NULL
                     AND (m.response_received_at<? OR
                          (m.response_received_at=? AND m.measurement_id<?))
                   ORDER BY m.response_received_at DESC,m.measurement_id DESC
                   LIMIT 1""",
                (device_id, first["response_received_at"],
                 first["response_received_at"],
                 first["measurement_id"])).fetchone()
            for row in rows:
                if previous_row is not None:
                    previous_value = previous_row["value"]
                    if (previous_value is not None and row["value"] is not None
                            and row["value"] != previous_value):
                        item = dict(row)
                        item["raw_words"] = _load_json(
                            item.get("raw_words_json"), []) or []
                        item["previous_value"] = previous_value
                        item["previous_measurement_id"] = previous_row["measurement_id"]
                        item["previous_cycle_id"] = previous_row["cycle_id"]
                        item["previous_response_received_at"] = \
                            previous_row["response_received_at"]
                        item["previous_raw_words"] = _load_json(
                            previous_row["raw_words_json"], []) or []
                        events.append(_state_event(
                            device_id, names.get(device_id), item))
                previous_row = row
    except sqlite3.Error:
        pass
    finally:
        db.close()
    return (events, truncated) if with_status else events


CONFIG_PARAMETER_SPECS = {
    "energy_storage_mode": {
        "category": "inverter", "event_type": "inverter_operating_mode_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1110, "unit": "mode", "severity": "INFO",
        "label": "Operating mode", "function_code": None,
    },
    "passive_setpoints": {
        "category": "control", "event_type": "inverter_passive_schedule_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1187, "unit": "W", "severity": "INFO",
        "label": "Passive schedule", "function_code": None,
    },
    "passive_scheduling_block": {
        "category": "control", "event_type": "inverter_passive_schedule_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1187, "unit": "W", "severity": "INFO",
        "label": "Passive scheduling block", "function_code": None,
    },
    "passive_timeout_group": {
        "category": "control", "event_type": "inverter_passive_timeout_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1184, "unit": "s", "severity": "INFO",
        "label": "Passive timeout", "function_code": None,
    },
    "remote_on_off_control": {
        "category": "control", "event_type": "inverter_remote_on_off_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1104, "unit": "mode", "severity": "INFO",
        "label": "Remote on/off", "function_code": None,
    },
    "unbalanced_support": {
        "category": "control", "event_type": "inverter_unbalanced_support_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1038, "unit": "mode", "severity": "INFO",
        "label": "Unbalanced Support", "function_code": None,
    },
    "export_limitation_mode": {
        "category": "control", "event_type": "inverter_feed_in_mode_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1023, "unit": "mode", "severity": "INFO",
        "label": "Feed-in limitation mode", "function_code": None,
    },
    "export_power_limit": {
        "category": "control", "event_type": "inverter_feed_in_limit_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1024, "unit": "W", "severity": "INFO",
        "label": "Feed-in power limit", "function_code": None,
    },
    "power_control_flags": {
        "category": "control", "event_type": "inverter_remote_power_flags_changed",
        "source": "Inverter", "provenance": "derived_state_transition",
        "address": 0x1105, "unit": "flags", "severity": "INFO",
        "label": "Remote power control flags", "function_code": None,
    },
    "pcc_measurement_source_mode": {
        "category": "meter_pcc", "event_type": "meter_pcc_source_mode_changed",
        "source": "Meter", "provenance": "derived_state_transition",
        "address": 0x1060, "unit": "mode", "severity": "INFO",
        "label": "PCC measurement source", "function_code": None,
    },
    "ct_ratio": {
        "category": "meter_pcc", "event_type": "meter_ct_ratio_changed",
        "source": "Meter", "provenance": "derived_state_transition",
        "address": 0x1062, "unit": "ratio", "severity": "INFO",
        "label": "CT ratio", "function_code": None,
    },
}


def _extract_aux_value(parameter_id: str, value: Any) -> Any:
    if isinstance(value, Mapping) and isinstance(value.get("fields"), Mapping):
        fields = value["fields"]
        if parameter_id in fields and isinstance(fields[parameter_id], Mapping):
            field = fields[parameter_id]
            raw = field.get("raw_words")
            decoded = field.get("value")
            if raw is not None or decoded is not None:
                return {"value": decoded, "raw_words": raw, "unit": field.get("unit")}
        return {key: (item.get("value") if isinstance(item, Mapping) else item)
                for key, item in fields.items() if isinstance(item, Mapping)}
    if isinstance(value, Mapping) and "value" in value:
        return {"value": value.get("value"), "raw_words": value.get("raw_words")}
    return value


def _derive_config_events(queries_path, devices, start, end,
                          *, with_status: bool = False):
    if not queries_path or not Path(queries_path).is_file() or not devices:
        return ([], False) if with_status else []
    names = {item["id"]: item.get("name") for item in devices}
    ids = [item["id"] for item in devices]
    placeholders = ",".join("?" for _ in ids)
    params = list(CONFIG_PARAMETER_SPECS)
    param_placeholders = ",".join("?" for _ in params)
    try:
        uri = Path(queries_path).resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                             timeout=10, check_same_thread=False)
        db.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error):
        return ([], False) if with_status else []
    events: list[dict[str, Any]] = []
    truncated = False
    try:
        rows = db.execute(
            f"""SELECT b.block_id,b.parameter_id,b.raw_words_json,s.device_id,
                       COALESCE(b.response_received_at,b.request_started_at) AS observed_at,
                       v.value_json,s.snapshot_id
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id IN ({placeholders})
                  AND b.parameter_id IN ({param_placeholders})
                  AND b.outcome='success'
                  AND v.value_json IS NOT NULL
                  AND (? IS NULL OR COALESCE(b.response_received_at,
                       b.request_started_at)>=?)
                  AND (? IS NULL OR COALESCE(b.response_received_at,
                       b.request_started_at)<=?)
                ORDER BY observed_at DESC,b.block_id DESC
                LIMIT 6001""",
            (*ids, *params, start, start, end, end)).fetchall()
        if len(rows) > 6000:
            truncated = True
            rows = rows[:6000]
        rows = [dict(row) for row in reversed(rows)]
        boundary_rows = []
        if rows:
            boundary_at = start or rows[0]["observed_at"]
            if boundary_at:
                boundary_rows = [dict(row) for row in db.execute(
                    f"""WITH ranked AS (
                          SELECT b.block_id,b.parameter_id,b.raw_words_json,
                                 s.device_id,
                                 COALESCE(b.response_received_at,
                                   b.request_started_at) AS observed_at,
                                 v.value_json,s.snapshot_id,
                                 ROW_NUMBER() OVER (
                                   PARTITION BY s.device_id,b.parameter_id
                                   ORDER BY COALESCE(b.response_received_at,
                                     b.request_started_at) DESC,
                                     b.block_id DESC) AS rn
                          FROM auxiliary_snapshots s
                          JOIN auxiliary_blocks b
                            ON b.snapshot_id=s.snapshot_id
                          JOIN auxiliary_values v ON v.block_id=b.block_id
                          WHERE s.device_id IN ({placeholders})
                            AND b.parameter_id IN ({param_placeholders})
                            AND b.outcome='success'
                            AND v.value_json IS NOT NULL
                            AND COALESCE(b.response_received_at,
                                 b.request_started_at)<?)
                        SELECT * FROM ranked WHERE rn=1""",
                    (*ids, *params, boundary_at)).fetchall()]
    except sqlite3.Error:
        rows = []
        boundary_rows = []
    finally:
        db.close()
    previous_state: dict[tuple[str, str], Any] = {}
    for row in boundary_rows:
        parameter_id = row["parameter_id"]
        key = (row["device_id"], parameter_id)
        value = _load_json(row["value_json"], None)
        previous_state[key] = _extract_aux_value(parameter_id, value)
    for row in rows:
        parameter_id = row["parameter_id"]
        spec = CONFIG_PARAMETER_SPECS[parameter_id]
        value = _load_json(row["value_json"], None)
        extracted = _extract_aux_value(parameter_id, value)
        key = (row["device_id"], parameter_id)
        previous = previous_state.get(key)
        observed_at = row["observed_at"]
        in_window = ((start is None or (observed_at and observed_at >= start)) and
                     (end is None or (observed_at and observed_at <= end)))
        if previous is not None and extracted != previous and in_window:
            summary = extracted
            if isinstance(extracted, Mapping):
                summary = {k: v for k, v in extracted.items() if k != "raw_words"}
            events.append(make_event(
                event_id=f"observed_config:{row['device_id']}:{parameter_id}:{row['block_id']}",
                event_type=spec["event_type"],
                message=(f"Observed {spec['label']} changed: "
                         f"{previous} → {summary}"),
                category=spec["category"],
                severity=spec["severity"],
                source=spec["source"],
                provenance=spec["provenance"],
                timestamp_utc=observed_at,
                observation_timestamp=observed_at,
                device_id=row["device_id"],
                device_name=names.get(row["device_id"]),
                previous_value=previous,
                observed_value=extracted,
                unit=spec["unit"],
                register_address=spec["address"],
                verification_status="observed_readback",
                evidence_reference=(f"auxiliary_block:{row['block_id']} "
                                    f"snapshot:{row['snapshot_id']}"),
                metadata={
                    "parameter_id": parameter_id,
                    "register_hex": _register_hex(spec["address"]),
                    "raw_words": _load_json(row["raw_words_json"], []) or [],
                    "snapshot_id": row["snapshot_id"],
                    "block_id": row["block_id"],
                    "note": ("Observed persisted readback change; not proof of "
                             "a command transmission or exact physical transition time"),
                },
                details={"measurement_history": {
                    "available": True,
                    "timestamp": observed_at,
                    "device_id": row["device_id"],
                    "snapshot_id": row["snapshot_id"],
                    "window_seconds": 300,
                    "exact_stored_measurement": False,
                }},
            ))
        previous_state[key] = extracted
    return (events, truncated) if with_status else events


BMS_BLOCK_PARAMETERS = ("bms_realtime", "bms_alarms", "battery_current_limits")


def _extract_bms_fields(parameter_id: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    fields = value.get("fields") if isinstance(value.get("fields"), Mapping) else {}
    if fields:
        return {key: item for key, item in fields.items() if isinstance(item, Mapping)}
    return {}


def _derive_bms_events(queries_path, devices, start, end,
                       *, with_status: bool = False):
    if not queries_path or not Path(queries_path).is_file() or not devices:
        return ([], False) if with_status else []
    names = {item["id"]: item.get("name") for item in devices}
    ids = [item["id"] for item in devices]
    placeholders = ",".join("?" for _ in ids)
    params = ",".join("?" for _ in BMS_BLOCK_PARAMETERS)
    try:
        uri = Path(queries_path).resolve().as_uri()
        separator = "&" if "?" in uri else "?"
        db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                             timeout=10, check_same_thread=False)
        db.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error):
        return ([], False) if with_status else []
    truncated = False
    boundary_rows = []
    try:
        rows = db.execute(
            f"""SELECT b.block_id,b.parameter_id,b.outcome,b.error,b.raw_words_json,
                       s.device_id,s.snapshot_id,
                       COALESCE(b.response_received_at,b.request_started_at) AS observed_at,
                       v.value_json
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id IN ({placeholders})
                  AND (b.parameter_id IN ({params})
                       OR s.kind IN ('diagnostics_bms','diagnostics_battery_limits'))
                  AND (? IS NULL OR COALESCE(b.response_received_at,
                       b.request_started_at)>=?)
                  AND (? IS NULL OR COALESCE(b.response_received_at,
                       b.request_started_at)<=?)
                ORDER BY observed_at DESC,b.block_id DESC
                LIMIT 6001""",
            (*ids, *BMS_BLOCK_PARAMETERS, start, start, end, end)).fetchall()
        if len(rows) > 6000:
            truncated = True
            rows = rows[:6000]
        rows = [dict(row) for row in reversed(rows)]
        if rows:
            boundary_at = start or rows[0]["observed_at"]
            if boundary_at:
                boundary_rows = [dict(row) for row in db.execute(
                    f"""WITH ranked AS (
                          SELECT b.block_id,b.parameter_id,b.outcome,b.error,
                                 b.raw_words_json,s.device_id,s.snapshot_id,
                                 COALESCE(b.response_received_at,
                                   b.request_started_at) AS observed_at,
                                 v.value_json,
                                 ROW_NUMBER() OVER (
                                   PARTITION BY s.device_id,b.parameter_id
                                   ORDER BY COALESCE(b.response_received_at,
                                     b.request_started_at) DESC,
                                     b.block_id DESC) AS rn
                          FROM auxiliary_snapshots s
                          JOIN auxiliary_blocks b
                            ON b.snapshot_id=s.snapshot_id
                          LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                          WHERE s.device_id IN ({placeholders})
                            AND (b.parameter_id IN ({params})
                                 OR s.kind IN ('diagnostics_bms',
                                     'diagnostics_battery_limits'))
                            AND COALESCE(b.response_received_at,
                                 b.request_started_at)<?)
                        SELECT * FROM ranked WHERE rn=1""",
                    (*ids, *BMS_BLOCK_PARAMETERS, boundary_at)).fetchall()]
    except sqlite3.Error:
        rows = []
        boundary_rows = []
    finally:
        db.close()
    for item in boundary_rows:
        item["_boundary"] = True
    events: list[dict[str, Any]] = []
    comm_state: dict[tuple[str, str], str] = {}
    last_values: dict[tuple[str, str], dict[str, Any]] = {}
    last_limits: dict[str, dict[str, Any]] = {}
    for row in list(boundary_rows) + list(rows):
        device_id = row["device_id"]
        parameter_id = row["parameter_id"]
        observed_at = row["observed_at"]
        in_window = (
            not row.get("_boundary") and
            (start is None or (observed_at and observed_at >= start)) and
            (end is None or (observed_at and observed_at <= end)))
        outcome = "success" if row["outcome"] == "success" else "failure"
        state_key = (device_id, parameter_id)
        previous_state = comm_state.get(state_key)
        if parameter_id in ("bms_realtime", "bms_alarms"):
            if outcome == "success" and previous_state in (None, "failure"):
                event_type = "bms_communication_established" if previous_state is None \
                    else "bms_communication_restored"
                severity = "INFO" if previous_state is None else "SUCCESS"
                if in_window:
                    events.append(make_event(
                        event_id=(f"bms_comm:{device_id}:{parameter_id}:"
                                  f"{row['block_id']}:up"),
                        event_type=event_type,
                        message=(f"BMS communication established ({parameter_id})"
                                 if previous_state is None else
                                 f"BMS communication restored ({parameter_id})"),
                        category="battery_bms", severity=severity,
                        source="BMS", provenance="bms_reported",
                        timestamp_utc=observed_at, observation_timestamp=observed_at,
                        device_id=device_id, device_name=names.get(device_id),
                        verification_status="observed_readback",
                        evidence_reference=(f"auxiliary_block:{row['block_id']} "
                                            f"snapshot:{row['snapshot_id']}"),
                        metadata={"parameter_id": parameter_id,
                                  "snapshot_id": row["snapshot_id"],
                                  "block_id": row["block_id"]},
                        details={}))
            elif outcome != "success" and previous_state in (None, "success"):
                event_type = ("bms_communication_failed" if previous_state is None
                              else "bms_communication_lost")
                if in_window:
                    events.append(make_event(
                        event_id=(f"bms_comm:{device_id}:{parameter_id}:"
                                  f"{row['block_id']}:down"),
                        event_type=event_type,
                        message=(f"BMS communication failure ({parameter_id})"
                                 if previous_state is None else
                                 f"BMS communication lost ({parameter_id})"),
                        category="battery_bms", severity="WARNING",
                        source="BMS", provenance="bms_reported",
                        timestamp_utc=observed_at, observation_timestamp=observed_at,
                        device_id=device_id, device_name=names.get(device_id),
                        verification_status="observed_failed_request",
                        evidence_reference=(f"auxiliary_block:{row['block_id']} "
                                            f"snapshot:{row['snapshot_id']}"),
                        metadata={"parameter_id": parameter_id,
                                  "error": redact_text(row["error"] or ""),
                                  "snapshot_id": row["snapshot_id"],
                                  "block_id": row["block_id"]}))
            comm_state[state_key] = outcome
        if outcome != "success":
            continue
        value = _load_json(row["value_json"], None)
        fields = _extract_bms_fields(parameter_id, value)
        if parameter_id == "bms_realtime" and fields:
            protection = {
                key: item.get("raw_words", item.get("value"))
                for key, item in fields.items()
                if key.startswith("bms_protection")
            }
            previous_protection = last_values.get(state_key)
            if previous_protection is not None and protection != previous_protection:
                if in_window:
                    def nonzero(mapping):
                        return any(bool(v) for v in mapping.values())
                    severity = ("CRITICAL" if nonzero(protection) else "SUCCESS")
                    events.append(make_event(
                        event_id=(f"bms_protection:{device_id}:{row['block_id']}"),
                        event_type="bms_protection_state_changed",
                        message=("BMS protection words changed "
                                 f"{previous_protection} → {protection}"),
                        category="battery_bms", severity=severity,
                        source="BMS", provenance="bms_reported",
                        timestamp_utc=observed_at, observation_timestamp=observed_at,
                        device_id=device_id, device_name=names.get(device_id),
                        previous_value=previous_protection,
                        observed_value=protection, unit="raw_words",
                        verification_status="observed_readback",
                        evidence_reference=(f"auxiliary_block:{row['block_id']}"),
                        metadata={
                            "parameter_id": parameter_id,
                            "raw_words": _load_json(row["raw_words_json"], []) or [],
                            "register_address": 0x900E,
                            "protection_words": dict(protection),
                            "semantics": "bit meanings unresolved; raw words preserved",
                        }))
            last_values[state_key] = protection
        elif parameter_id == "bms_alarms" and value is not None:
            alarms_value = None
            if fields and "bms_alarms" in fields:
                alarms_value = fields["bms_alarms"].get("value")
            if alarms_value is None:
                alarms_value = value.get("value") if isinstance(value, Mapping) else value
            raw_words = _load_json(row["raw_words_json"], []) or []
            previous_alarm = last_values.get(state_key)
            if previous_alarm is not None and (
                    previous_alarm.get("value") != alarms_value or
                    previous_alarm.get("raw_words") != raw_words):
                if in_window:
                    severity = "WARNING" if alarms_value else "SUCCESS"
                    events.append(make_event(
                        event_id=f"bms_alarm:{device_id}:{row['block_id']}",
                        event_type=("bms_warning_changed" if alarms_value else
                                    "bms_warning_cleared"),
                        message=("BMS alarm register changed "
                                 f"{previous_alarm.get('value')} → {alarms_value} "
                                 f"(raw {raw_words}; bit meanings unresolved)"),
                        category="battery_bms", severity=severity,
                        source="BMS", provenance="bms_reported",
                        timestamp_utc=observed_at, observation_timestamp=observed_at,
                        device_id=device_id, device_name=names.get(device_id),
                        previous_value=previous_alarm,
                        observed_value={"value": alarms_value, "raw_words": raw_words},
                        unit="bitmask",
                        verification_status="observed_readback",
                        evidence_reference=f"auxiliary_block:{row['block_id']}",
                        metadata={
                            "parameter_id": parameter_id,
                            "register_address": 0x9016,
                            "register_hex": "0x9016",
                            "raw_words": raw_words,
                            "bit_meanings": "unverified; no specific bit interpretation inferred",
                        }))
            last_values[state_key] = {"value": alarms_value, "raw_words": raw_words}
        elif parameter_id == "battery_current_limits" and fields:
            limits = {
                "charge_limit_a": fields.get("battery_charge_current_limit", {}).get("value"),
                "discharge_limit_a": fields.get("battery_discharge_current_limit", {}).get("value"),
            }
            previous_limits = last_limits.get(device_id)
            if previous_limits is not None and limits != previous_limits:
                if in_window:
                    events.append(make_event(
                        event_id=(f"battery_limits:{device_id}:{row['block_id']}"),
                        event_type="battery_current_limit_changed",
                        message=("Reported battery current limits changed: "
                                 f"{previous_limits} → {limits}"),
                        category="battery_bms", severity="INFO",
                        source="Inverter", provenance="inverter_reported",
                        timestamp_utc=observed_at, observation_timestamp=observed_at,
                        device_id=device_id, device_name=names.get(device_id),
                        previous_value=previous_limits, observed_value=limits,
                        unit="A", register_address=0x0644,
                        verification_status="observed_readback",
                        evidence_reference=f"auxiliary_block:{row['block_id']}",
                        metadata={
                            "parameter_id": parameter_id,
                            "note": ("Reported inverter/pack limit readback change; "
                                     "not a confirmed BMS permission or command"),
                            "raw_words": _load_json(row["raw_words_json"], []) or [],
                        }))
            last_limits[device_id] = limits
    return (events, truncated) if with_status else events


def _meter_session_events(runtime, devices, start, end) -> list[dict[str, Any]]:
    queries = getattr(runtime, "meter_queries", None)
    meters = getattr(runtime, "meters", ()) or ()
    if queries is None or not getattr(queries, "available", False):
        return []
    events: list[dict[str, Any]] = []
    for meter in meters:
        meter_id = getattr(meter, "meter_id", None)
        installation_id = getattr(meter, "installation_id", None)
        if not meter_id:
            continue
        if installation_id and devices and installation_id not in {d["id"] for d in devices}:
            continue
        try:
            sessions = queries.sessions(meter_id, limit=50)
        except Exception:
            sessions = []
        for session in sessions:
            for suffix, field, severity, label in (
                    ("started", "started_at", "INFO", "Meter capture session started"),
                    ("stopped", "ended_at", "SUCCESS", "Meter capture session stopped")):
                timestamp = session.get(field)
                if not timestamp:
                    continue
                if start and timestamp < start:
                    continue
                if end and timestamp > end:
                    continue
                events.append(make_event(
                    event_id=f"meter_session:{meter_id}:{session.get('session_id')}:{suffix}",
                    event_type=f"meter_session_{suffix}",
                    message=(f"{label} · meter {meter_id}"
                             f" · source {session.get('source_label') or 'unknown'}"),
                    category="meter_pcc", severity=severity,
                    source="Meter", provenance="meter_reported",
                    timestamp_utc=timestamp, observation_timestamp=timestamp,
                    device_id=installation_id,
                    device_name=next((d["name"] for d in devices
                                      if d["id"] == installation_id), installation_id),
                    verification_status="meter_capture_metadata",
                    evidence_reference=f"meter_session:{meter_id}:{session.get('session_id')}",
                    metadata={
                        "meter_id": meter_id,
                        "session_id": session.get("session_id"),
                        "mode": session.get("mode"),
                        "source_label": session.get("source_label"),
                        "diagnostics": session.get("diagnostics"),
                    }))
    return events


def derive_observed_events_with_status(
        runtime, devices: list[dict[str, str]],
        start: str | None, end: str | None) -> tuple[list[dict[str, Any]], bool]:
    queries_path = getattr(getattr(runtime, "queries", None), "path", None)
    events: list[dict[str, Any]] = []
    truncated = False
    for derive, kwargs in (
            (_derive_state_events, {}),
            (_derive_fault_events, {}),
            (_derive_config_events, {}),
            (_derive_bms_events, {})):
        items, was_truncated = derive(
            queries_path, devices, start, end, with_status=True, **kwargs)
        events.extend(items)
        truncated = truncated or was_truncated
    events.extend(_meter_session_events(runtime, devices, start, end))
    return events, truncated


def derive_observed_events(runtime, devices: list[dict[str, str]],
                           start: str | None, end: str | None) -> list[dict[str, Any]]:
    events, _truncated = derive_observed_events_with_status(
        runtime, devices, start, end)
    return events


def _sort_key(event: Mapping[str, Any]) -> tuple[float, str]:
    parsed = parse_timestamp(event.get("timestamp_utc"))
    time_key = parsed.timestamp() if parsed is not None else float("-inf")
    return time_key, str(event.get("event_id") or "")


def _split_filter(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = str(value).split(",")
    result = []
    for item in raw_items:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def _normalize_device_filter(runtime, values: Iterable[str]) -> tuple[list[str] | None, bool]:
    configured = {device.id for device in getattr(runtime.settings, "devices", ())}
    requested = []
    for value in values:
        text = str(value).strip()
        if not text:
            continue
        if text.lower() in ("all", "*"):
            return None, False
        if text.lower() in ("system", "system-wide", "system_wide", "__system__"):
            requested.append("__system__")
            continue
        for part in text.split(","):
            part = part.strip()
            if not part:
                continue
            if part.lower() in ("all", "*"):
                return None, False
            if part.lower() in ("system", "system-wide", "system_wide", "__system__"):
                requested.append("__system__")
            elif part not in configured:
                raise KeyError(f"Unknown device: {part}")
            elif part not in requested:
                requested.append(part)
    if not requested:
        return None, False
    system_only = requested == ["__system__"]
    if "__system__" in requested:
        requested = [item for item in requested if item != "__system__"]
    return requested, system_only


def _matches(event: Mapping[str, Any], *, device_ids: list[str] | None,
             system_only: bool, severities: set[str],
             categories: set[str], sources: set[str],
             search: str | None) -> bool:
    if system_only:
        if event.get("device_id"):
            return False
    elif device_ids is not None:
        if event.get("device_id") not in device_ids:
            return False
    if severities and event.get("severity") not in severities:
        return False
    if categories and event.get("category") not in categories:
        return False
    if sources and str(event.get("source") or "").lower() not in sources:
        return False
    if search:
        haystack = " ".join(str(value) for value in (
            event.get("message"), event.get("event_type"), event.get("source"),
            event.get("category"), event.get("category_label"),
            event.get("device_name"), event.get("device_id"),
            event.get("verification_status"), event.get("register_hex"),
        ) if value is not None).lower()
        if search not in haystack:
            return False
    return True


def collect_events(runtime, *, device_ids: list[str] | None = None,
                   start: str | None = None, end: str | None = None,
                   severity: str | None = None,
                   min_severity: str | None = None,
                   category: str | None = None,
                   source: str | None = None,
                   search: str | None = None,
                   session_id: str | None = None,
                   before: str | None = None,
                   before_event_id: str | None = None,
                   after: str | None = None,
                   after_event_id: str | None = None,
                   order: str = "desc", page: int = 1,
                   page_size: int = DEFAULT_PAGE_SIZE,
                   allowed_devices: list[str] | None = None,
                   export_all: bool = False) -> dict[str, Any]:
    configured = getattr(runtime.settings, "devices", ())
    all_devices = [{"id": d.id, "name": getattr(d, "name", d.id)}
                   for d in configured]
    if allowed_devices is not None:
        valid_ids = {item.id for item in configured}
        if any(item not in valid_ids for item in allowed_devices):
            raise KeyError("Unknown device")
        selected_devices = _devices_for(runtime, list(allowed_devices))
        device_scope = [item["id"] for item in selected_devices]
        system_only = False
    elif device_ids is not None:
        scope, system_only = _normalize_device_filter(runtime, device_ids)
        if system_only:
            selected_devices = []
            device_scope = []
        elif scope is None:
            selected_devices = list(all_devices)
            device_scope = None
        else:
            selected_devices = _devices_for(runtime, scope)
            device_scope = [item["id"] for item in selected_devices]
    else:
        selected_devices = list(all_devices)
        device_scope = None
        system_only = False

    severity_filter = {normalize_severity(item) for item in _split_filter(severity)}
    if min_severity:
        minimum = normalize_severity(min_severity)
        minimum_rank = SEVERITY_RANK.get(minimum, 0)
        severity_filter = {name for name in SEVERITIES
                           if SEVERITY_RANK[name] >= minimum_rank}
    categories_filter = set(_split_filter(category))
    sources_filter = {item.lower() for item in _split_filter(source)}
    search_text = (search or "").strip().lower() or None
    descending = str(order or "desc").lower() != "asc"

    events_by_id: dict[str, dict[str, Any]] = {}
    persisted_ids: set[str] = set()
    persisted_count = 0
    truncated = False
    service = getattr(runtime, "system_log", None)
    store_path = getattr(service, "path", None)
    if store_path and Path(store_path).is_file():
        try:
            store = SystemLogStore(store_path, read_only=True)
            try:
                store_device_ids = ([] if system_only else device_scope)
                filter_kwargs = dict(
                    start=start, end=end, device_ids=store_device_ids,
                    severities=sorted(severity_filter),
                    categories=sorted(categories_filter),
                    sources=sorted(sources_filter), search=search_text,
                    session_id=session_id, before=before,
                    before_event_id=before_event_id, after=after,
                    after_event_id=after_event_id)
                persisted, persisted_truncated = store.list_events(
                    **filter_kwargs, limit=MAX_SCAN_EVENTS,
                    order="asc" if not descending else "desc")
                persisted_count = store.count_events(**filter_kwargs)
                truncated = truncated or persisted_truncated
                for event in persisted:
                    persisted_ids.add(event["event_id"])
                    events_by_id[event["event_id"]] = event
            finally:
                store.close()
        except (sqlite3.Error, OSError):
            truncated = True
    audit_events = _load_audit_events(runtime, selected_devices, start, end)
    for event in audit_events:
        if event["event_id"] not in persisted_ids:
            events_by_id.setdefault(event["event_id"], event)
    derived, derived_truncated = derive_observed_events_with_status(
        runtime, selected_devices, start, end)
    truncated = truncated or derived_truncated
    for event in derived:
        if event["event_id"] not in persisted_ids:
            events_by_id.setdefault(event["event_id"], event)

    start_ts = parse_timestamp(start) if start else None
    end_ts = parse_timestamp(end) if end else None
    before_cursor = (_sort_key({"timestamp_utc": before,
                                "event_id": before_event_id or ""})
                     if before else None)
    after_cursor = (_sort_key({"timestamp_utc": after,
                               "event_id": after_event_id or ""})
                    if after else None)

    def in_scope(event: Mapping[str, Any]) -> bool:
        if session_id and event.get("session_id") != session_id:
            return False
        if not _matches(event, device_ids=device_scope, system_only=system_only,
                        severities=severity_filter, categories=categories_filter,
                        sources=sources_filter, search=search_text):
            return False
        event_ts = parse_timestamp(event.get("timestamp_utc"))
        if start_ts is not None and (event_ts is None or event_ts < start_ts):
            return False
        if end_ts is not None and (event_ts is None or event_ts > end_ts):
            return False
        key = _sort_key(event)
        if before_cursor is not None and not key < before_cursor:
            return False
        if after_cursor is not None and not key > after_cursor:
            return False
        return True

    events = [event for event in events_by_id.values() if in_scope(event)]
    extra_count = sum(1 for event in events
                      if event.get("event_id") not in persisted_ids)
    total = persisted_count + extra_count if persisted_count or persisted_ids else len(events)
    events.sort(key=_sort_key, reverse=descending)
    page_size_value = max(1, min(int(page_size or DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE))
    page_value = max(1, int(page or 1))
    if before or after:
        page_value = 1
    total_pages = (total + page_size_value - 1) // page_size_value if total else 0
    start_index = 0 if export_all else (page_value - 1) * page_size_value
    if export_all:
        if total > MAX_EXPORT_EVENTS:
            raise ValueError(
                f"Export exceeds bounded limit of {MAX_EXPORT_EVENTS} events; "
                "narrow the filters or time range")
        if truncated:
            raise ValueError(
                "Export history is truncated by the bounded scan; narrow the "
                "filters or time range")
        page_events = events[:MAX_EXPORT_EVENTS]
        total_pages = 1 if total else 0
    else:
        page_events = events[start_index:start_index + page_size_value]
    return {
        "contract": SYSTEM_LOG_CONTRACT,
        "read_only": True,
        "generated_at": _now_iso(),
        "devices": all_devices,
        "filters": {
            "device_ids": device_scope if not system_only else ["system"],
            "system_only": system_only,
            "severities": sorted(severity_filter),
            "categories": sorted(categories_filter),
            "sources": sorted(sources_filter),
            "search": search_text,
            "session_id": session_id,
            "start": start,
            "end": end,
            "before": before,
            "after": after,
            "order": "desc" if descending else "asc",
        },
        "events": page_events,
        "pagination": {
            "page": page_value,
            "page_size": page_size_value,
            "total": total,
            "total_pages": total_pages,
            "has_more": start_index + len(page_events) < total,
            "has_previous": page_value > 1,
            "oldest_included": page_events[-1] if page_events else None,
            "newest_included": page_events[0] if page_events else None,
        },
        "total": total,
        "page": page_value,
        "page_size": page_size_value,
        "total_pages": total_pages,
        "has_more": start_index + len(page_events) < total,
        "has_previous": page_value > 1,
        "history_truncated": truncated,
        "facets": {
            "category_labels": CATEGORY_LABELS,
            "provenance_labels": PROVENANCE_LABELS,
            "severities": list(SEVERITIES),
            "counts": {
                "by_severity": dict(Counter(
                    item.get("severity") for item in events if item.get("severity"))),
                "by_category": dict(Counter(
                    item.get("category") for item in events if item.get("category"))),
                "by_source": dict(Counter(
                    item.get("source") for item in events if item.get("source"))),
            },
        },
        "health": service.health() if service is not None and hasattr(service, "health") else {
            "storage_error": None, "retention_error": None, "dropped_events": 0,
        },
        "note": ("System Log combines existing persisted audit/measurement "
                 "evidence with retained operational events. Observed changes "
                 "are not exact physical transition times; no device request "
                 "is made by opening, filtering or exporting this view."),
    }


def _unsafe_csv_cell(value: Any) -> str:
    text = _csv_value(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    return str(value)


CSV_COLUMNS = (
    "timestamp_utc", "observation_timestamp", "ingestion_timestamp",
    "severity", "category", "device_id", "device_name", "source",
    "event_type", "message", "previous_value", "requested_value",
    "observed_value", "unit", "register_address", "register_hex",
    "function_code", "verification_status", "session_id", "correlation_id",
    "evidence_reference", "provenance", "occurrence_count",
    "first_occurrence_utc", "last_occurrence_utc", "metadata_json",
    "details_json",
)


def export_events(events: list[dict[str, Any]], format_name: str) -> tuple[str, str, str]:
    normalized = str(format_name or "txt").lower()
    if len(events) > MAX_EXPORT_EVENTS:
        raise ValueError(
            f"Export exceeds bounded limit of {MAX_EXPORT_EVENTS} events; "
            "narrow the filters or time range")
    if normalized == "jsonl":
        text = "\n".join(json.dumps(_sanitize(item), ensure_ascii=False,
                                    sort_keys=True, separators=(",", ":"),
                                    default=str) for item in events)
        return text + ("\n" if text else ""), "application/x-ndjson", "jsonl"
    if normalized == "csv":
        stream = io.StringIO()
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        for item in events:
            row = {
                **{key: item.get(key) for key in CSV_COLUMNS if key not in
                   ("metadata_json", "details_json")},
                "metadata_json": item.get("metadata"),
                "details_json": item.get("details"),
            }
            writer.writerow([_unsafe_csv_cell(row.get(key)) for key in CSV_COLUMNS])
        return stream.getvalue(), "text/csv; charset=utf-8", "csv"
    lines = ["# ARI SOFAR Monitor System Log (UTC timestamps)", ""]
    for item in events:
        device = item.get("device_name") or item.get("device_id") or "System"
        lines.append(
            f"{item.get('timestamp_utc')} | {item.get('severity')} | "
            f"{device} | {item.get('source')} | {item.get('message')}")
        structured = []
        for key in ("category", "event_type", "previous_value", "requested_value",
                    "observed_value", "unit", "register_hex", "function_code",
                    "verification_status", "session_id", "correlation_id",
                    "evidence_reference", "occurrence_count"):
            value = item.get(key)
            if value not in (None, "", [], {}):
                structured.append(f"{key}={_csv_value(value)}")
        if structured:
            lines.append("  " + " ".join(structured))
    return (("\n".join(lines) + "\n" if events else "\n".join(lines)),
            "text/plain; charset=utf-8", "txt")


class SystemLogService:
    """Runtime service: recorder, live broadcasting and incremental DB polling."""

    def __init__(self, path: str | Path, *,
                 retention_hours: int | None = None,
                 max_size_mb: int | float = DEFAULT_SYSTEM_LOG_MAX_SIZE_MB,
                 on_message=None, queue_size: int = 1024,
                 aggregation_window_s: float = AGGREGATION_WINDOW_S):
        self.path = str(path)
        self.retention_hours = _validate_retention_hours(retention_hours)
        self.max_size_mb = _validate_max_size_mb(max_size_mb)
        self.max_size_bytes = max(1, int(float(self.max_size_mb) * 1024 * 1024))
        self.on_message = on_message
        self._lock = threading.RLock()
        self._recorder = SystemLogRecorder(
            self.path, retention_hours=self.retention_hours,
            max_size_mb=self.max_size_mb,
            queue_size=queue_size,
            aggregation_window_s=aggregation_window_s,
            on_message=self._recorder_message)
        self._derived_seen: OrderedDict[str, None] = OrderedDict()
        self._started = False
        self._poll_lock = threading.Lock()
        self._state_cursor = 0
        self._aux_cursor = 0
        self._last_state: dict[str, Any] = {}
        self._last_faults: dict[tuple[str, str], dict[tuple[int, int], dict[str, Any]]] = {}
        self._last_config: dict[tuple[str, str], Any] = {}
        self._last_bms_state: dict[tuple[str, str], str] = {}
        self._last_bms_values: dict[tuple[str, str], Any] = {}
        self._last_limits: dict[str, Any] = {}
        self._meter_seen: set[str] = set()
        self._published_audit_ids: OrderedDict[str, None] = OrderedDict()
        self._poll_initialized = False
        self._logged_retention_error: str | None = None
        self._stale_since: dict[str, float] = {}
        self._stale_reported: dict[str, bool] = {}
        self._last_success: dict[str, float] = {}

    def _recorder_message(self, message: Mapping[str, Any]) -> None:
        kind = message.get("type")
        if kind in ("event", "event_update", "overflow", "health") and self.on_message:
            try:
                self.on_message(dict(message))
            except Exception:
                pass

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            try:
                # Create/validate schema before serving reads so a concurrent
                # first request never observes a half-initialized SQLite file.
                SystemLogStore(self.path).close()
            except Exception:
                # The writer reports storage failure through health without
                # raising into service startup or acquisition.
                pass
            self._recorder.start()
            self._recorder.prune_due(force=True)

    def close(self) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
        self._recorder.close()

    def flush(self, timeout: float = 5.0) -> bool:
        return self._recorder.flush(timeout=timeout)

    def health(self) -> dict[str, Any]:
        health = self._recorder.health()
        health["store_path_present"] = Path(self.path).is_file()
        try:
            if Path(self.path).is_file():
                store = SystemLogStore(self.path, read_only=True)
                try:
                    health["stored_events"] = store.count()
                    health["range"] = store.range()
                finally:
                    store.close()
            else:
                health["stored_events"] = 0
                health["range"] = {"oldest": None, "newest": None, "count": 0}
        except Exception as exc:
            health["storage_error"] = redact_text(f"{type(exc).__name__}: {exc}")
        return health

    def record_event(self, event: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return self._recorder.record(event)
        except Exception:
            return normalize_event(event)

    def record(self, *, event_type: str, message: str, category: str,
               severity: str = "INFO", source: str = SOURCE_DEFAULT,
               provenance: str = "application", **kwargs: Any) -> dict[str, Any]:
        return self.record_event(make_event(
            event_type=event_type, message=message, category=category,
            severity=severity, source=source, provenance=provenance, **kwargs))

    def broadcast_derived(self, event: Mapping[str, Any]) -> None:
        event_id = event.get("event_id")
        if not event_id:
            return
        with self._lock:
            if event_id in self._derived_seen:
                return
            self._derived_seen[event_id] = None
            while len(self._derived_seen) > 10000:
                self._derived_seen.popitem(last=False)
        if self.on_message:
            try:
                self.on_message({"type": "event", "event": dict(event)})
            except Exception:
                pass

    def publish_audit_changes(self, runtime, device_ids: list[str] | None = None,
                              *, start_at: str | None = None,
                              end_at: str | None = None) -> list[dict[str, Any]]:
        """Broadcast newly persisted control/physical audit events to live clients."""
        configured = [{"id": d.id, "name": getattr(d, "name", d.id)}
                      for d in getattr(runtime.settings, "devices", ())]
        if device_ids is not None:
            configured = _devices_for(runtime, list(device_ids))
        events = _load_audit_events(runtime, configured, start_at, end_at)
        published = []
        with self._lock:
            for event in events:
                event_id = event.get("event_id")
                if not event_id or event_id in self._published_audit_ids:
                    continue
                self._published_audit_ids[event_id] = None
                while len(self._published_audit_ids) > 10000:
                    self._published_audit_ids.popitem(last=False)
                published.append(event)
        for event in published:
            self.broadcast_derived(event)
        return published

    def prune_now(self, now: datetime | None = None) -> None:
        self._recorder.prune_due(force=True, now=now)

    def set_retention_hours(self, hours: int | None) -> None:
        with self._lock:
            self.retention_hours = _validate_retention_hours(hours)
        self._recorder.set_retention_hours(hours)

    # ---- incremental persisted-evidence polling --------------------------
    def _connect_ro(self, path: str) -> sqlite3.Connection | None:
        if not path or not Path(path).is_file():
            return None
        try:
            uri = Path(path).resolve().as_uri()
            separator = "&" if "?" in uri else "?"
            db = sqlite3.connect(f"{uri}{separator}mode=ro", uri=True,
                                 timeout=10, check_same_thread=False)
            db.row_factory = sqlite3.Row
            return db
        except (OSError, sqlite3.Error):
            return None

    def _initialize_poll_state(self, runtime) -> None:
        queries_path = getattr(getattr(runtime, "queries", None), "path", None)
        db = self._connect_ro(queries_path) if queries_path else None
        if db is None:
            self._poll_initialized = True
            return
        try:
            for device in getattr(runtime.settings, "devices", ()):
                row = db.execute(
                    """SELECT measurement_id,value FROM measurements
                       WHERE device_id=? AND name='inverter_operating_state'
                       ORDER BY measurement_id DESC LIMIT 1""",
                    (device.id,)).fetchone()
                if row is not None:
                    self._state_cursor = max(self._state_cursor, int(row["measurement_id"]))
                    self._last_state[device.id] = row["value"]
                aux_row = db.execute(
                    "SELECT COALESCE(MAX(block_id),0) FROM auxiliary_blocks").fetchone()
                self._aux_cursor = max(self._aux_cursor, int(aux_row[0] or 0))
            # Establish previous fault/config/BMS state from successful rows.
            fault_rows = db.execute(
                """SELECT s.device_id,b.parameter_id,b.block_id,v.value_json
                   FROM auxiliary_snapshots s
                   JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                   JOIN auxiliary_values v ON v.block_id=b.block_id
                   WHERE s.kind='diagnostics_fault_status'
                     AND b.parameter_id LIKE 'fault_words%'
                     AND b.outcome='success'
                   ORDER BY s.device_id,b.parameter_id,b.block_id""").fetchall()
            for row in fault_rows:
                value = _load_json(row["value_json"], {}) or {}
                faults = value.get("faults") if isinstance(value, Mapping) else None
                if isinstance(faults, Mapping):
                    self._last_faults[(row["device_id"], row["parameter_id"])] = \
                        _fault_entries(faults)
            config_rows = db.execute(
                f"""SELECT s.device_id,b.parameter_id,b.block_id,v.value_json
                    FROM auxiliary_snapshots s
                    JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                    JOIN auxiliary_values v ON v.block_id=b.block_id
                    WHERE b.parameter_id IN
                      ({','.join('?' for _ in CONFIG_PARAMETER_SPECS)})
                      AND b.outcome='success'
                    ORDER BY s.device_id,b.parameter_id,b.block_id""",
                tuple(CONFIG_PARAMETER_SPECS)).fetchall()
            for row in config_rows:
                self._last_config[(row["device_id"], row["parameter_id"])] = \
                    _extract_aux_value(row["parameter_id"],
                                       _load_json(row["value_json"], None))
            bms_rows = db.execute(
                """SELECT s.device_id,b.parameter_id,b.block_id,b.outcome,
                          b.raw_words_json,v.value_json
                   FROM auxiliary_snapshots s
                   JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                   LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                   WHERE b.parameter_id IN ('bms_realtime','bms_alarms',
                                            'battery_current_limits')
                   ORDER BY s.device_id,b.parameter_id,b.block_id""").fetchall()
            for row in bms_rows:
                key = (row["device_id"], row["parameter_id"])
                outcome = "success" if row["outcome"] == "success" else "failure"
                self._last_bms_state[key] = outcome
                if outcome != "success" or row["value_json"] is None:
                    continue
                value = _load_json(row["value_json"], None)
                fields = _extract_bms_fields(row["parameter_id"], value)
                if row["parameter_id"] == "bms_realtime":
                    self._last_bms_values[key] = {
                        k: v.get("raw_words", v.get("value"))
                        for k, v in fields.items() if k.startswith("bms_protection")}
                elif row["parameter_id"] == "bms_alarms":
                    alarms_value = (fields.get("bms_alarms") or {}).get(
                        "value", value.get("value") if isinstance(value, Mapping) else value)
                    self._last_bms_values[key] = {
                        "value": alarms_value,
                        "raw_words": _load_json(row["raw_words_json"], []) or []}
                elif row["parameter_id"] == "battery_current_limits":
                    self._last_limits[row["device_id"]] = {
                        "charge_limit_a": fields.get("battery_charge_current_limit", {}).get("value"),
                        "discharge_limit_a": fields.get("battery_discharge_current_limit", {}).get("value")}
        except sqlite3.Error:
            pass
        finally:
            db.close()
        self._poll_initialized = True

    def poll_runtime(self, runtime) -> list[dict[str, Any]]:
        with self._poll_lock:
            if not self._poll_initialized:
                self._initialize_poll_state(runtime)
                return []
            queries_path = getattr(getattr(runtime, "queries", None), "path", None)
            db = self._connect_ro(queries_path) if queries_path else None
            if db is None:
                return []
            names = {device.id: getattr(device, "name", device.id)
                     for device in getattr(runtime.settings, "devices", ())}
            new_events: list[dict[str, Any]] = []
            try:
                state_rows = db.execute(
                    """SELECT m.measurement_id,m.cycle_id,m.device_id,
                              m.response_received_at,m.value,m.raw_words_json,
                              m.catalogue_id,m.catalogue_version,m.semantic_status
                       FROM measurements m
                       JOIN cycles c ON c.cycle_id=m.cycle_id
                       WHERE m.name='inverter_operating_state'
                         AND m.measurement_id>?
                         AND c.completed_at IS NOT NULL
                       ORDER BY m.measurement_id LIMIT 500""",
                    (self._state_cursor,)).fetchall()
                for row in state_rows:
                    device_id = row["device_id"]
                    value = row["value"]
                    previous = self._last_state.get(device_id)
                    if previous is not None and value != previous:
                        event = _state_event(device_id, names.get(device_id), {
                            "measurement_id": row["measurement_id"],
                            "cycle_id": row["cycle_id"],
                            "response_received_at": row["response_received_at"],
                            "value": value,
                            "previous_value": previous,
                            "previous_measurement_id": None,
                            "previous_cycle_id": None,
                            "raw_words": _load_json(row["raw_words_json"], []) or [],
                            "previous_raw_words": [],
                            "catalogue_id": row["catalogue_id"],
                            "catalogue_version": row["catalogue_version"],
                            "semantic_status": row["semantic_status"],
                        })
                        new_events.append(event)
                    self._last_state[device_id] = value
                    self._state_cursor = max(self._state_cursor, int(row["measurement_id"]))
                aux_rows = db.execute(
                    """SELECT b.block_id,b.parameter_id,b.outcome,b.error,
                              b.raw_words_json,
                              COALESCE(b.response_received_at,b.request_started_at) AS observed_at,
                              s.device_id,s.snapshot_id,s.kind,v.value_json
                       FROM auxiliary_snapshots s
                       JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                       LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                       WHERE b.block_id>?
                       ORDER BY b.block_id LIMIT 1000""",
                    (self._aux_cursor,)).fetchall()
                for row in aux_rows:
                    device_id = row["device_id"]
                    parameter_id = row["parameter_id"]
                    observed_at = row["observed_at"]
                    self._aux_cursor = max(self._aux_cursor, int(row["block_id"]))
                    if parameter_id.startswith("fault_words") and row["kind"] == "diagnostics_fault_status" \
                            and row["outcome"] == "success" and row["value_json"]:
                        value = _load_json(row["value_json"], {}) or {}
                        faults = value.get("faults") if isinstance(value, Mapping) else None
                        if not isinstance(faults, Mapping):
                            continue
                        current = _fault_entries(faults)
                        key = (device_id, parameter_id)
                        previous = self._last_faults.get(key)
                        row_dict = dict(row)
                        row_dict["raw_words"] = _load_json(row["raw_words_json"], []) or []
                        row_dict["fault_map_source"] = faults.get("fault_map_source")
                        row_dict["firmware_applicability"] = value.get("firmware_applicability")
                        row_dict["_faults"] = faults
                        if previous is None:
                            for item_key, item in sorted(current.items()):
                                new_events.append(_fault_event(
                                    device_id, names.get(device_id), row_dict,
                                    item, "asserted"))
                        else:
                            for item_key, item in sorted(current.items()):
                                if item_key not in previous:
                                    new_events.append(_fault_event(
                                        device_id, names.get(device_id), row_dict,
                                        item, "asserted"))
                            for item_key, item in sorted(previous.items()):
                                if item_key not in current:
                                    new_events.append(_fault_event(
                                        device_id, names.get(device_id), row_dict,
                                        item, "cleared"))
                        self._last_faults[key] = current
                    elif parameter_id in CONFIG_PARAMETER_SPECS and row["outcome"] == "success" \
                            and row["value_json"]:
                        value = _load_json(row["value_json"], None)
                        extracted = _extract_aux_value(parameter_id, value)
                        key = (device_id, parameter_id)
                        previous = self._last_config.get(key)
                        if previous is not None and extracted != previous:
                            spec = CONFIG_PARAMETER_SPECS[parameter_id]
                            summary = extracted
                            if isinstance(extracted, Mapping):
                                summary = {k: v for k, v in extracted.items()
                                           if k != "raw_words"}
                            new_events.append(make_event(
                                event_id=f"observed_config:{device_id}:{parameter_id}:{row['block_id']}",
                                event_type=spec["event_type"],
                                message=(f"Observed {spec['label']} changed: "
                                         f"{previous} → {summary}"),
                                category=spec["category"], severity=spec["severity"],
                                source=spec["source"], provenance=spec["provenance"],
                                timestamp_utc=observed_at,
                                observation_timestamp=observed_at,
                                device_id=device_id, device_name=names.get(device_id),
                                previous_value=previous, observed_value=extracted,
                                unit=spec["unit"], register_address=spec["address"],
                                verification_status="observed_readback",
                                evidence_reference=f"auxiliary_block:{row['block_id']}",
                                metadata={
                                    "parameter_id": parameter_id,
                                    "register_hex": _register_hex(spec["address"]),
                                    "raw_words": _load_json(row["raw_words_json"], []) or [],
                                    "snapshot_id": row["snapshot_id"],
                                    "block_id": row["block_id"],
                                }))
                        self._last_config[key] = extracted
                    elif parameter_id in BMS_BLOCK_PARAMETERS or \
                            row["kind"] in ("diagnostics_bms", "diagnostics_battery_limits"):
                        outcome = "success" if row["outcome"] == "success" else "failure"
                        key = (device_id, parameter_id)
                        previous_state = self._last_bms_state.get(key)
                        if parameter_id in ("bms_realtime", "bms_alarms"):
                            if outcome == "success" and previous_state in (None, "failure"):
                                new_events.append(make_event(
                                    event_id=f"bms_comm:{device_id}:{parameter_id}:{row['block_id']}:up",
                                    event_type=("bms_communication_established"
                                                if previous_state is None else
                                                "bms_communication_restored"),
                                    message=("BMS communication established" if previous_state is None
                                             else "BMS communication restored") +
                                            f" ({parameter_id})",
                                    category="battery_bms",
                                    severity="INFO" if previous_state is None else "SUCCESS",
                                    source="BMS", provenance="bms_reported",
                                    timestamp_utc=observed_at,
                                    observation_timestamp=observed_at,
                                    device_id=device_id, device_name=names.get(device_id),
                                    verification_status="observed_readback",
                                    evidence_reference=f"auxiliary_block:{row['block_id']}",
                                    metadata={"parameter_id": parameter_id}))
                            elif outcome != "success" and previous_state in (None, "success"):
                                new_events.append(make_event(
                                    event_id=f"bms_comm:{device_id}:{parameter_id}:{row['block_id']}:down",
                                    event_type=("bms_communication_failed"
                                                if previous_state is None else
                                                "bms_communication_lost"),
                                    message=("BMS communication failure" if previous_state is None
                                             else "BMS communication lost") +
                                            f" ({parameter_id})",
                                    category="battery_bms", severity="WARNING",
                                    source="BMS", provenance="bms_reported",
                                    timestamp_utc=observed_at,
                                    observation_timestamp=observed_at,
                                    device_id=device_id, device_name=names.get(device_id),
                                    verification_status="observed_failed_request",
                                    evidence_reference=f"auxiliary_block:{row['block_id']}",
                                    metadata={"parameter_id": parameter_id,
                                              "error": redact_text(row["error"] or "")}))
                        self._last_bms_state[key] = outcome
                        if outcome != "success" or not row["value_json"]:
                            continue
                        value = _load_json(row["value_json"], None)
                        fields = _extract_bms_fields(parameter_id, value)
                        if parameter_id == "bms_realtime" and fields:
                            protection = {
                                k: v.get("raw_words", v.get("value"))
                                for k, v in fields.items() if k.startswith("bms_protection")}
                            previous_protection = self._last_bms_values.get(key)
                            if previous_protection is not None and protection != previous_protection:
                                nonzero = any(bool(v) for v in protection.values())
                                new_events.append(make_event(
                                    event_id=f"bms_protection:{device_id}:{row['block_id']}",
                                    event_type="bms_protection_state_changed",
                                    message=(f"BMS protection words changed "
                                             f"{previous_protection} → {protection}"),
                                    category="battery_bms",
                                    severity="CRITICAL" if nonzero else "SUCCESS",
                                    source="BMS", provenance="bms_reported",
                                    timestamp_utc=observed_at,
                                    observation_timestamp=observed_at,
                                    device_id=device_id, device_name=names.get(device_id),
                                    previous_value=previous_protection,
                                    observed_value=protection, unit="raw_words",
                                    verification_status="observed_readback",
                                    evidence_reference=f"auxiliary_block:{row['block_id']}",
                                    metadata={"parameter_id": parameter_id,
                                              "semantics": "bit meanings unresolved; raw words preserved"}))
                            self._last_bms_values[key] = protection
                        elif parameter_id == "bms_alarms" and value is not None:
                            alarms_value = (fields.get("bms_alarms") or {}).get(
                                "value", value.get("value") if isinstance(value, Mapping) else value)
                            raw_words = _load_json(row["raw_words_json"], []) or []
                            previous_alarm = self._last_bms_values.get(key)
                            if previous_alarm is not None and (
                                    previous_alarm.get("value") != alarms_value or
                                    previous_alarm.get("raw_words") != raw_words):
                                new_events.append(make_event(
                                    event_id=f"bms_alarm:{device_id}:{row['block_id']}",
                                    event_type=("bms_warning_changed" if alarms_value
                                                else "bms_warning_cleared"),
                                    message=(f"BMS alarm register changed "
                                             f"{previous_alarm.get('value')} → {alarms_value} "
                                             f"(raw {raw_words}; bit meanings unresolved)"),
                                    category="battery_bms",
                                    severity="WARNING" if alarms_value else "SUCCESS",
                                    source="BMS", provenance="bms_reported",
                                    timestamp_utc=observed_at,
                                    observation_timestamp=observed_at,
                                    device_id=device_id, device_name=names.get(device_id),
                                    previous_value=previous_alarm,
                                    observed_value={"value": alarms_value, "raw_words": raw_words},
                                    unit="bitmask",
                                    verification_status="observed_readback",
                                    evidence_reference=f"auxiliary_block:{row['block_id']}",
                                    metadata={"parameter_id": parameter_id,
                                              "register_address": 0x9016,
                                              "raw_words": raw_words}))
                            self._last_bms_values[key] = {"value": alarms_value,
                                                          "raw_words": raw_words}
                        elif parameter_id == "battery_current_limits" and fields:
                            limits = {
                                "charge_limit_a": fields.get("battery_charge_current_limit", {}).get("value"),
                                "discharge_limit_a": fields.get("battery_discharge_current_limit", {}).get("value")}
                            previous_limits = self._last_limits.get(device_id)
                            if previous_limits is not None and limits != previous_limits:
                                new_events.append(make_event(
                                    event_id=f"battery_limits:{device_id}:{row['block_id']}",
                                    event_type="battery_current_limit_changed",
                                    message=(f"Reported battery current limits changed: "
                                             f"{previous_limits} → {limits}"),
                                    category="battery_bms", severity="INFO",
                                    source="Inverter", provenance="inverter_reported",
                                    timestamp_utc=observed_at,
                                    observation_timestamp=observed_at,
                                    device_id=device_id, device_name=names.get(device_id),
                                    previous_value=previous_limits, observed_value=limits,
                                    unit="A", register_address=0x0644,
                                    verification_status="observed_readback",
                                    evidence_reference=f"auxiliary_block:{row['block_id']}",
                                    metadata={"parameter_id": parameter_id}))
                            self._last_limits[device_id] = limits
            except sqlite3.Error:
                pass
            finally:
                db.close()
            for event in new_events:
                self.broadcast_derived(event)
            return new_events

    def tick(self, runtime) -> None:
        """Cheap monitor task: observed transitions, retention state, pruning."""
        try:
            self.poll_runtime(runtime)
        except Exception:
            pass
        try:
            retention = getattr(runtime, "retention", None)
            if retention is not None and hasattr(retention, "state"):
                error = getattr(retention, "state", {}).get("last_error")
                if error and error != self._logged_retention_error:
                    self._logged_retention_error = str(error)
                    self.record_event(make_event(
                        event_type="retention_failure",
                        message=f"Measurement retention cleanup failed: {redact_text(error)}",
                        category="storage", severity="WARNING",
                        source="Retention", provenance="application",
                        device_id=None,
                        aggregation_key="storage:retention_failure",
                        metadata={"consecutive_failures": getattr(
                            retention, "state", {}).get("consecutive_failures")}))
                elif not error and self._logged_retention_error is not None:
                    previous = self._logged_retention_error
                    self._logged_retention_error = None
                    self.record_event(make_event(
                        event_type="retention_recovered",
                        message="Measurement retention cleanup recovered after previous failure",
                        category="storage", severity="SUCCESS",
                        source="Retention", provenance="application",
                        device_id=None,
                        metadata={"previous_error": redact_text(previous)}))
        except Exception:
            pass
        try:
            self._recorder.prune_due()
        except Exception:
            pass


# ---- Read-only storage overview (bounded, no new persistence) ----

_MIN_PHYSICAL_GROWTH_OBSERVATION_S = 600.0
_MAX_STORAGE_OBSERVATION_SAMPLES = 16
_MIN_STORAGE_OBSERVATION_SPACING_S = 60.0
_MAX_STORAGE_OBSERVATION_TRACKS = 32
_storage_observation_lock = threading.Lock()
_storage_observations: OrderedDict[
    str, list[tuple[float, str, int, int]]
] = OrderedDict()


def _sqlite_header_is_wal(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            header = stream.read(20)
    except OSError:
        return False
    return len(header) >= 20 and header[18] == 2 and header[19] == 2


class _StorageReadOnlyInspectionUnavailable(Exception):
    """Raised when safe no-side-effect read-only inspection is not possible."""


def _open_storage_sqlite_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing SQLite file read-only without creating sidecars.

    A WAL header does not imply immutability: another process may be actively
    writing the database or have removed/not yet created the SHM sidecar.
    Opening a WAL database read-only without its SHM sidecar can create the
    sidecar, and immutable-mode reads are unsafe for databases that may be
    modified. In that case no SQLite connection is opened; callers report sizes
    from stat() and mark occupancy temporarily unavailable.
    """
    shm = Path(str(path) + "-shm")
    if _sqlite_header_is_wal(path) and not shm.is_file():
        raise _StorageReadOnlyInspectionUnavailable(
            "wal_database_shm_sidecar_absent")
    uri = path.resolve().as_uri()
    separator = "&" if "?" in uri else "?"
    uri = f"{uri}{separator}mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=5, check_same_thread=False)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA busy_timeout=2000")
    except sqlite3.Error:
        db.close()
        raise
    return db


def _empty_storage_entry() -> dict[str, Any]:
    return {
        "exists": False,
        "main_bytes": 0,
        "wal_bytes": 0,
        "shm_bytes": 0,
        "total_bytes": 0,
        "allocated_main_bytes": 0,
        "filesystem_footprint_bytes": 0,
        "page_size": None,
        "page_count": 0,
        "freelist_count": 0,
        "allocated_pages_bytes": 0,
        "reusable_bytes": 0,
        "freelist_bytes": 0,
        "estimated_occupied_bytes": 0,
        "journal_mode": None,
        "auto_vacuum": None,
        "occupancy_status": "absent",
        "occupancy_reason": "database_file_absent",
    }


def _sqlite_storage_entry(path: Path | None) -> dict[str, Any]:
    """Return cheap file plus SQLite header/freelist accounting.

    Only page_count/page_size/freelist_count/auto_vacuum/journal_mode pragmas
    are used; dbstat is never scanned during Viewer operation.
    """
    if path is None:
        return _empty_storage_entry()
    usage = storage_file_usage(path)
    if not usage["exists"]:
        return _empty_storage_entry()
    entry: dict[str, Any] = {
        **usage,
        "allocated_main_bytes": usage["main_bytes"],
        "filesystem_footprint_bytes": usage["total_bytes"],
        "page_size": None,
        "page_count": None,
        "freelist_count": None,
        "allocated_pages_bytes": None,
        "reusable_bytes": None,
        "freelist_bytes": None,
        "estimated_occupied_bytes": None,
        "journal_mode": None,
        "auto_vacuum": None,
        "occupancy_status": "unavailable",
        "occupancy_reason": None,
    }
    try:
        db = _open_storage_sqlite_readonly(path)
        try:
            def pragma_int(name: str) -> int | None:
                row = db.execute(f"PRAGMA {name}").fetchone()
                if row is None or row[0] is None:
                    return None
                try:
                    return int(row[0])
                except (TypeError, ValueError):
                    return None
            page_size = pragma_int("page_size")
            page_count = pragma_int("page_count")
            freelist_count = pragma_int("freelist_count")
            auto_vacuum = pragma_int("auto_vacuum")
            row = db.execute("PRAGMA journal_mode").fetchone()
            journal_mode = (
                str(row[0]).lower()
                if row is not None and row[0] is not None else None)
        finally:
            db.close()
    except _StorageReadOnlyInspectionUnavailable:
        entry["occupancy_reason"] = (
            "wal_database_shm_sidecar_absent_read_only_inspection_unavailable")
        return entry
    except (OSError, sqlite3.Error):
        entry["occupancy_reason"] = "sqlite_read_only_inspection_failed"
        return entry
    allocated_pages = (
        page_size * page_count
        if page_size is not None and page_count is not None else None)
    reusable = (
        page_size * freelist_count
        if page_size is not None and freelist_count is not None else None)
    occupied = (
        max(0, allocated_pages - reusable)
        if allocated_pages is not None and reusable is not None else None)
    entry.update({
        "page_size": page_size,
        "page_count": page_count,
        "freelist_count": freelist_count,
        "allocated_pages_bytes": allocated_pages,
        "reusable_bytes": reusable,
        "freelist_bytes": reusable,
        "estimated_occupied_bytes": occupied,
        "journal_mode": journal_mode,
        "auto_vacuum": auto_vacuum,
        "occupancy_status": (
            "estimated" if occupied is not None else "unavailable"),
        "occupancy_reason": (
            None if occupied is not None else "sqlite_occupancy_unavailable"),
    })
    return entry


def _storage_growth_estimate(
        samples: list[tuple[float, str, int, int]]) -> dict[str, Any]:
    base = {
        "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
        "basis": (
            "bounded_in_memory_delta_of_allocated_main_file_bytes_over_"
            "observed_interval"),
    }
    if not samples:
        return {
            **base,
            "status": "unavailable",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "observation_count": 0,
            "window_started_at": None,
            "window_latest_at": None,
            "note": "No in-memory observations are available yet.",
        }
    earliest = samples[0]
    latest = samples[-1]
    elapsed = max(0.0, float(latest[0]) - float(earliest[0]))
    metadata = {
        **base,
        "elapsed_seconds": round(elapsed, 3),
        "observation_count": len(samples),
        "window_started_at": earliest[1],
        "window_latest_at": latest[1],
    }
    if elapsed < _MIN_PHYSICAL_GROWTH_OBSERVATION_S:
        return {
            **metadata,
            "status": "collecting",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "note": (
                "Collecting bounded in-memory observations; physical growth "
                "will be reported after at least "
                f"{int(_MIN_PHYSICAL_GROWTH_OBSERVATION_S)} seconds."),
        }
    hours = elapsed / 3600.0
    main_growth = (latest[2] - earliest[2]) / hours
    footprint_growth = (latest[3] - earliest[3]) / hours
    return {
        **metadata,
        "status": "estimated",
        "growth_bytes_per_hour": round(main_growth, 3),
        "footprint_growth_bytes_per_hour": round(footprint_growth, 3),
        "note": (
            "Observed physical allocated-main-file delta over the in-memory "
            "observation window; not a logical data-generation rate."),
    }


def _record_storage_observation(
        path: Path | None, entry: Mapping[str, Any],
        *, now_monotonic: float, now_utc: datetime) -> dict[str, Any]:
    if path is None or not entry.get("exists"):
        return {
            "status": "absent",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": 0,
            "window_started_at": None,
            "window_latest_at": None,
            "basis": "database_file_not_present",
            "note": "No database file exists at this location.",
        }
    key = str(path.resolve())
    sample = (
        float(now_monotonic), now_utc.isoformat(),
        int(entry["main_bytes"]), int(entry["total_bytes"]))
    with _storage_observation_lock:
        samples = list(_storage_observations.pop(key, []))
        if not samples:
            samples = [sample]
        elif abs(samples[-1][0] - sample[0]) < 1e-9:
            # Same observation instant: keep the newest byte counts without
            # disturbing the baseline sample.
            samples[-1] = sample
        elif sample[0] < samples[-1][0]:
            # Defensive: never let a backwards clock reorder observations.
            samples = [item for item in samples if item[0] <= sample[0]]
            samples.append(sample)
        elif (sample[0] - samples[-1][0] >=
              _MIN_STORAGE_OBSERVATION_SPACING_S):
            samples.append(sample)
        # Calls closer than the bounded sample spacing do not replace the
        # baseline/latest sample, so frequent Viewer polling cannot prevent
        # sufficient elapsed-time observation.
        samples = samples[-_MAX_STORAGE_OBSERVATION_SAMPLES:]
        _storage_observations[key] = samples
        _storage_observations.move_to_end(key)
        while len(_storage_observations) > _MAX_STORAGE_OBSERVATION_TRACKS:
            _storage_observations.popitem(last=False)
        snapshot = list(samples)
    return _storage_growth_estimate(snapshot)


def _logical_generation_unavailable() -> dict[str, Any]:
    return {
        "status": "unavailable",
        "bytes_per_hour": None,
        "basis": "logical_ingest_bytes_not_tracked",
        "note": (
            "Logical data generation is not derived from SQLite allocation or "
            "freelist reuse; physical main-file growth is observed separately."),
    }


def _retention_policy(*, configured_hours: Any, automatic_pruning: bool,
                      policy: str, **extra: Any) -> dict[str, Any]:
    return {
        "configured_hours": configured_hours,
        "automatic_pruning": bool(automatic_pruning),
        "policy": policy,
        **extra,
    }


def _read_system_log_metadata(path: Path) -> dict[str, Any]:
    result = {"oldest": None, "newest": None, "count": 0}
    if not path.is_file():
        return result
    try:
        db = _open_storage_sqlite_readonly(path)
        try:
            row = db.execute(
                "SELECT min(timestamp_utc),max(timestamp_utc),count(*) "
                "FROM system_log_events").fetchone()
        finally:
            db.close()
    except (OSError, sqlite3.Error, _StorageReadOnlyInspectionUnavailable):
        return result
    if row is not None:
        result.update({
            "oldest": row[0], "newest": row[1],
            "count": int(row[2]) if row[2] is not None else 0,
        })
    return result


def _read_control_audit_metadata(path: Path) -> dict[str, Any]:
    result = {"count": 0, "oldest": None, "newest": None}
    if not path.is_file():
        return result
    try:
        db = _open_storage_sqlite_readonly(path)
        try:
            row = db.execute(
                "SELECT count(*),min(started_at),max(started_at) "
                "FROM control_sessions").fetchone()
        finally:
            db.close()
    except (OSError, sqlite3.Error, _StorageReadOnlyInspectionUnavailable):
        return result
    if row is not None:
        result.update({
            "count": int(row[0] or 0),
            "oldest": row[1], "newest": row[2],
        })
    return result


def storage_overview(runtime, *, now_monotonic: float | None = None,
                     now_utc: datetime | None = None) -> dict[str, Any]:
    """Read-only operational, EMS research and measurement storage overview."""
    settings = runtime.settings
    retention_policy = getattr(runtime, "retention", None)
    retention_hours = _validate_retention_hours(
        getattr(retention_policy, "hours",
                getattr(settings, "retention_hours", None)))
    max_size_mb = _validate_max_size_mb(
        getattr(settings, "system_log_max_size_mb",
                 DEFAULT_SYSTEM_LOG_MAX_SIZE_MB))
    max_size_bytes = max(1, int(float(max_size_mb) * 1024 * 1024))
    measurement_path = Path(runtime.queries.path)
    system_log_path = Path(runtime.system_log.path)
    control_audit_path = _audit_path(runtime)
    ems_config = getattr(runtime, "ems_config", None)
    ems_runner = getattr(runtime, "ems_runner", None)
    ems_database_value = (
        getattr(ems_runner, "store_path", None)
        if ems_runner is not None else None) or (
        getattr(ems_config, "database", None)
        if ems_config is not None else None)
    ems_path = Path(ems_database_value) if ems_database_value else None
    ems_retention_hours = (
        getattr(ems_config, "retention_hours", None)
        if ems_config is not None else None)
    ems_enabled = bool(getattr(ems_config, "enabled", False))
    ems_mode = (
        getattr(ems_config, "effective_mode", None)
        or getattr(ems_config, "mode", None))
    ems_automatic_pruning = bool(
        ems_enabled and ems_mode == "shadow" and
        isinstance(ems_retention_hours, (int, float)) and
        not isinstance(ems_retention_hours, bool) and
        ems_retention_hours > 0)

    mono_now = time.monotonic() if now_monotonic is None else float(now_monotonic)
    wall_now = (datetime.now(timezone.utc) if now_utc is None
                else now_utc.astimezone(timezone.utc))

    measurement_entry = _sqlite_storage_entry(measurement_path)
    ems_entry = _sqlite_storage_entry(ems_path)
    control_entry = _sqlite_storage_entry(control_audit_path)
    system_entry = _sqlite_storage_entry(system_log_path)

    observation_inputs = (
        (measurement_entry, measurement_path),
        (ems_entry, ems_path),
        (control_entry, control_audit_path),
        (system_entry, system_log_path),
    )
    for entry, path in observation_inputs:
        growth = _record_storage_observation(
            path, entry, now_monotonic=mono_now, now_utc=wall_now)
        entry["physical_growth"] = growth
        entry["logical_generation"] = _logical_generation_unavailable()
        entry["estimated_growth_per_hour_bytes"] = (
            growth.get("growth_bytes_per_hour"))
        entry["estimated_steady_state_bytes"] = None
        entry["estimate_basis"] = growth.get("basis")
        entry["estimate_status"] = growth.get("status")

    measurement_entry.update({
        "role": "measurement",
        "retention_hours": retention_hours,
        "automatic_pruning": retention_hours is not None,
        "retention": _retention_policy(
            configured_hours=retention_hours,
            automatic_pruning=retention_hours is not None,
            policy=(
                "measurement history older than the configured hours is "
                "automatically pruned; latest device knowledge is preserved"
                if retention_hours is not None else
                "measurement retention unlimited; no time-based pruning"),
            latest_device_knowledge_preserved=True),
    })
    ems_entry.update({
        "role": "ems_research",
        "database_configured": ems_path is not None,
        "retention_hours": ems_retention_hours,
        "automatic_pruning": ems_automatic_pruning,
        "retention": _retention_policy(
            configured_hours=ems_retention_hours,
            automatic_pruning=ems_automatic_pruning,
            policy=(
                "EMS shadow research sessions older than the configured "
                "hours are pruned automatically; annotated or overlapping "
                "sessions are preserved"
                if ems_automatic_pruning else
                "EMS research retention configured, but automatic pruning "
                "does not apply while the EMS research subsystem is disabled"),
            annotated_sessions_preserved=True),
    })
    control_entry.update({
        "role": "control_audit",
        "immutable_not_auto_pruned": True,
        "retention_hours": None,
        "automatic_pruning": False,
        "retention": _retention_policy(
            configured_hours=None,
            automatic_pruning=False,
            policy=("immutable hash-chained control/physical audit history; "
                    "never automatically pruned"),
            immutable=True),
    })
    system_entry.update({
        "role": "system_log",
        "retention_hours": retention_hours,
        "automatic_pruning": True,
        "inherits_retention_hours": True,
        "max_size_mb": max_size_mb,
        "max_size_bytes": max_size_bytes,
        "budget_satisfied": system_entry["total_bytes"] <= max_size_bytes,
        "retention": _retention_policy(
            configured_hours=retention_hours,
            automatic_pruning=True,
            policy=(
                "operational events older than the inherited retention hours "
                "or beyond the configured size budget are pruned automatically; "
                "measurement and audit evidence is never deleted"),
            inherits_measurement_retention=True,
            max_size_bytes=max_size_bytes,
            max_size_mb=max_size_mb),
    })

    system_range = _read_system_log_metadata(system_log_path)
    stored_events = int(system_range.get("count", 0))
    system_entry.update({
        "stored_events": stored_events,
        "oldest_event_utc": system_range.get("oldest"),
        "newest_event_utc": system_range.get("newest"),
    })
    # Return the cached last retention result without creating the store.
    try:
        system_health = runtime.system_log.health()
    except Exception:
        system_health = None

    audit_range = _read_control_audit_metadata(control_audit_path)
    control_entry.update({
        "session_count": audit_range.get("count"),
        "oldest_session_utc": audit_range.get("oldest"),
        "newest_session_utc": audit_range.get("newest"),
    })

    entries = (
        ("measurement_database", measurement_entry),
        ("ems_research_database", ems_entry),
        ("control_audit_database", control_entry),
        ("system_log_database", system_entry),
    )
    try:
        filesystem_usage = shutil.disk_usage(
            measurement_path.resolve().parent)
        filesystem = {
            "available_bytes": int(filesystem_usage.free),
            "free_bytes": int(filesystem_usage.free),
            "used_bytes": int(filesystem_usage.used),
            "total_bytes": int(filesystem_usage.total),
            "level": "warning" if filesystem_usage.free < 512 * 1024 * 1024
            else "ok",
        }
    except OSError:
        filesystem = {
            "available_bytes": None,
            "free_bytes": None,
            "used_bytes": None,
            "total_bytes": None,
            "level": "unavailable",
        }

    total_main = sum(int(item["main_bytes"]) for _key, item in entries)
    total_wal = sum(int(item["wal_bytes"]) for _key, item in entries)
    total_shm = sum(int(item["shm_bytes"]) for _key, item in entries)
    total_all = total_main + total_wal + total_shm
    occupied_values = [
        item.get("estimated_occupied_bytes") for _key, item in entries]
    total_occupied = (
        sum(int(value) for value in occupied_values)
        if all(value is not None for value in occupied_values) else None)
    reusable_values = [item.get("reusable_bytes") for _key, item in entries]
    total_reusable = (
        sum(int(value) for value in reusable_values)
        if all(value is not None for value in reusable_values) else None)
    filesystem["monitored_database_footprint_bytes"] = total_all

    present = [item for _key, item in entries if item.get("exists")]
    present_statuses = [
        item["physical_growth"]["status"] for item in present]
    if not present:
        combined_growth = {
            "status": "unavailable",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": 0,
            "basis": "no_database_files_present",
            "note": "No monitored database files are present.",
        }
    elif present_statuses and all(
            status == "estimated" for status in present_statuses):
        elapsed_values = [
            item["physical_growth"].get("elapsed_seconds") or 0.0
            for item in present]
        combined_growth = {
            "status": "estimated",
            "growth_bytes_per_hour": round(sum(
                float(item["physical_growth"]["growth_bytes_per_hour"])
                for item in present), 3),
            "footprint_growth_bytes_per_hour": round(sum(
                float(item["physical_growth"][
                    "footprint_growth_bytes_per_hour"])
                for item in present), 3),
            "elapsed_seconds": round(min(elapsed_values), 3),
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": sum(
                int(item["physical_growth"].get("observation_count") or 0)
                for item in present),
            "basis": (
                "sum_of_bounded_in_memory_deltas_of_allocated_main_file_bytes"),
            "note": (
                "Observed physical allocated-main-file growth across all "
                "present monitored databases; logical data generation is "
                "reported separately."),
        }
    elif any(status == "collecting" for status in present_statuses):
        elapsed_values = [
            item["physical_growth"].get("elapsed_seconds") or 0.0
            for item in present]
        combined_growth = {
            "status": "collecting",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": round(min(elapsed_values), 3),
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": sum(
                int(item["physical_growth"].get("observation_count") or 0)
                for item in present),
            "basis": (
                "bounded_in_memory_delta_of_allocated_main_file_bytes_over_"
                "observed_interval"),
            "note": (
                "Collecting bounded in-memory observations for all present "
                "databases; no growth rate is extrapolated yet."),
        }
    else:
        combined_growth = {
            "status": "unavailable",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": 0,
            "basis": "insufficient_valid_observations",
            "note": "Physical file growth is unavailable.",
        }
    logical_generation = _logical_generation_unavailable()

    payload: dict[str, Any] = {
        "contract": "storage_overview_v1",
        "read_only": True,
        "generated_at": _now_iso(),
        "retention": {
            "measurement_retention_hours": retention_hours,
            "system_log_retention_hours": retention_hours,
            "system_log_inherits_measurement_retention": True,
            "system_log_max_size_mb": max_size_mb,
            "system_log_max_size_bytes": max_size_bytes,
            "measurement_retention_unlimited": retention_hours is None,
            "system_log_automatic_pruning": True,
            "ems_retention_hours": ems_retention_hours,
            "ems_automatic_pruning": ems_automatic_pruning,
            "control_audit_retention": "immutable_not_auto_pruned",
            "control_audit_automatic_pruning": False,
        },
        "wal_shm": {
            "main_bytes": total_main,
            "wal_bytes": total_wal,
            "shm_bytes": total_shm,
            "wal_plus_shm_bytes": total_wal + total_shm,
            "total_bytes": total_all,
        },
        "filesystem": filesystem,
        "physical_growth": combined_growth,
        "logical_generation": logical_generation,
        "physical_growth_per_hour_bytes": combined_growth.get(
            "growth_bytes_per_hour"),
        "logical_generation_per_hour_bytes": None,
        "estimated_growth_per_hour_bytes": combined_growth.get(
            "growth_bytes_per_hour"),
        "estimate_status": combined_growth.get("status"),
        "estimate_basis": combined_growth.get("basis"),
        "estimated_steady_state_bytes": None,
        "estimated_steady_state_status": "unavailable",
        "estimated_steady_state_scope": (
            "not estimated from allocated file size or short observation "
            "windows; per-database occupied bytes, WAL/SHM and configured "
            "retention policies are reported instead"),
        "totals": {
            "monitored_database_count": len(entries),
            "main_bytes": total_main,
            "wal_bytes": total_wal,
            "shm_bytes": total_shm,
            "total_bytes": total_all,
            "monitored_database_footprint_bytes": total_all,
            "estimated_occupied_bytes": total_occupied,
            "reusable_bytes": total_reusable,
            "available_filesystem_bytes": filesystem["available_bytes"],
            "physical_growth_per_hour_bytes": combined_growth.get(
                "growth_bytes_per_hour"),
            "logical_generation_per_hour_bytes": None,
            "estimated_growth_per_hour_bytes": combined_growth.get(
                "growth_bytes_per_hour"),
            "estimated_steady_state_bytes": None,
        },
        "system_log_health": system_health,
        "safety": {
            "measurement_records_duplicated": False,
            "automatic_archives_or_backups_created": False,
            "system_log_retention_deletes_only_operational_events": True,
            "control_audit_immutable_not_deleted": True,
            "growth_observations_persisted": False,
            "database_files_created": False,
        },
    }
    for key, entry in entries:
        payload[key] = entry
    return payload


# ---- Python logging bridge (application-owned allowlisted events only) ----

_LOGGING_EVENT_MAP = {
    "schema_migration": ("storage", "INFO", "Storage", "storage_migration"),
    "migration_ownership_failure": ("storage", "ERROR", "Storage", "storage_migration_ownership_failure"),
    "cycle_raw_persist_failure": ("storage", "ERROR", "Storage", "storage_write_failure"),
    "acquisition_storage_error": ("storage", "ERROR", "Storage", "storage_write_failure"),
    "metadata_step_failure": ("acquisition", "WARNING", "Acquisition", "metadata_acquisition_failure"),
    "diagnostics_step_failure": ("acquisition", "WARNING", "Acquisition", "diagnostics_acquisition_failure"),
    "control_mode_step_failure": ("acquisition", "WARNING", "Acquisition", "control_acquisition_failure"),
    "disconnect_failure": ("communication", "WARNING", "Transport", "transport_disconnect_failure"),
    "disconnect_fallback_failure": ("communication", "DEBUG", "Transport", "transport_disconnect_fallback_failure"),
    "transport_startup_failure": ("gateway_transport", "WARNING", "Transport", "transport_startup_failure"),
    "identity_verification_blocked": ("communication", "ERROR", "Identity", "identity_verification_blocked"),
    "ems_shadow_failure": ("system", "ERROR", "Application", "ems_shadow_failure"),
    "ems_startup_failure": ("system", "ERROR", "Application", "ems_startup_failure"),
    "ems_retention_prune_failure": ("storage", "ERROR", "Retention", "ems_retention_prune_failure"),
    "worker_no_active_interface": ("acquisition", "INFO", "Acquisition", "worker_no_active_interface"),
}


class SystemLogHandler(logging.Handler):
    """Allowlisted, sanitized bridge from existing Python logging."""

    def __init__(self, service: SystemLogService, device_names: Mapping[str, str] | None = None):
        super().__init__(level=logging.DEBUG)
        self.service = service
        self.device_names = dict(device_names or {})

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            match = _EVENT_RE.search(message)
            if not match:
                return
            event_name = match.group(1)
            mapped = _LOGGING_EVENT_MAP.get(event_name)
            if mapped is None:
                return
            category, severity, source, event_type = mapped
            device_match = _DEVICE_RE.search(message)
            device_id = device_match.group(1) if device_match else None
            category_match = _CATEGORY_RE.search(message)
            severity_text = severity
            if record.levelno >= logging.CRITICAL:
                severity_text = "CRITICAL"
            elif record.levelno >= logging.ERROR and severity in ("WARNING", "INFO"):
                severity_text = "ERROR"
            event = make_event(
                event_type=event_type,
                message=redact_text(message),
                category=category,
                severity=severity_text,
                source=source,
                provenance="application",
                timestamp_utc=datetime.fromtimestamp(record.created, timezone.utc),
                ingestion_timestamp=_now_iso(),
                device_id=device_id,
                device_name=self.device_names.get(device_id) if device_id else None,
                verification_status="observed_event",
                evidence_reference=f"log:{record.name}:{event_name}",
                metadata={
                    "logger": record.name,
                    "log_event": event_name,
                    "level": record.levelname,
                    "category_detail": category_match.group(1) if category_match else None,
                    "error_class": message.rsplit("error_class=", 1)[-1]
                    if "error_class=" in message else None,
                },
                aggregation_key=(f"log:{event_name}:{device_id}"
                                 if event_name in ("diagnostics_step_failure",
                                                   "metadata_step_failure",
                                                   "cycle_raw_persist_failure",
                                                   "acquisition_storage_error",
                                                   "transport_startup_failure")
                                 else None))
            self.service.record_event(event)
        except Exception:
            # Logging must never affect acquisition, transport or storage.
            pass
