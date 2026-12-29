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
from collections.abc import Mapping as MappingABC
import csv
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import io
import json
import logging
import os
from pathlib import Path
import queue
import re
import sqlite3

from ari_sofar.private_fs import (create_private_file, ensure_private_parent,
                                 secure_sqlite_files)
import threading
import time
from typing import Any, Callable, Iterable, Mapping
import uuid

from ari_sofar.observability import redact_text
from ari_sofar.ems.models import parse_timestamp
from .bms import derive_battery_power_limit
from .firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    bms_firmware_profile,
    interpret_bms_low_temperature_indication,
)

SYSTEM_LOG_CONTRACT = "system_log_v1"
SYSTEM_LOG_SCHEMA_VERSION = 1
from ari_sofar.storage_support import open_sqlite_readonly
from .storage_support import (
    DEFAULT_SYSTEM_LOG_MAX_SIZE_MB, MAX_SYSTEM_LOG_SIZE_MB,
    control_audit_path as _audit_path, file_bytes as _file_bytes,
    now_iso as _now_iso, storage_file_usage,
    validate_max_size_mb as _validate_max_size_mb,
    validate_retention_hours as _validate_retention_hours,
)

RETENTION_CHECK_INTERVAL_S = 900.0

from .storage_overview import (
    _MAX_STORAGE_OBSERVATION_SAMPLES, _MAX_STORAGE_OBSERVATION_TRACKS,
    _MIN_PHYSICAL_GROWTH_OBSERVATION_S, _MIN_STORAGE_OBSERVATION_SPACING_S,
    _StorageReadOnlyInspectionUnavailable, _empty_storage_entry,
    _logical_generation_unavailable, _open_storage_sqlite_readonly,
    _read_control_audit_metadata, _read_system_log_metadata,
    _record_storage_observation, _retention_policy,
    _sqlite_header_is_wal, _sqlite_storage_entry, _storage_growth_estimate,
    _storage_observation_lock, _storage_observations, storage_overview,
)
SIZE_CHECK_EVENT_INTERVAL = 64
SIZE_CHECK_TIME_INTERVAL_S = 5.0
MAX_PAGE_SIZE = 500
DEFAULT_PAGE_SIZE = 200
MAX_SCAN_EVENTS = 8000
MAX_EXPORT_EVENTS = 5000
AGGREGATION_WINDOW_S = 10.0
STORE_OPEN_RETRY_BASE_S = 0.2
STORE_OPEN_RETRY_MAX_S = 30.0
RETENTION_DELETE_BATCH = 500
RETENTION_SIZE_BATCH_MAX = 512
RETENTION_MAX_BATCHES = 200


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
    "pcu": "PCU acquisition / commissioning",
    "viewer": "Viewer",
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
    "local_acquisition": "Omarchy local acquisition",
    "ems_controller": "EMS controller",
    "viewer": "Viewer",
    "remote_retained_event": "Retained remote event",
}

SOURCE_DEFAULT = "Application"
_SECRET_KEY_RE = re.compile(
    r"(?i)(password|passwd|token|secret|credential|authorization|cookie|api_key|private_key)")
_EVENT_RE = re.compile(r"(?:^|\s)event=([A-Za-z0-9_.:-]+)")
_DEVICE_RE = re.compile(r"(?:^|\s)device=([A-Za-z0-9_.:-]+)")
_CATEGORY_RE = re.compile(r"(?:^|\s)category=([A-Za-z0-9_.:-]+)")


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


@lru_cache(maxsize=16384)
def _is_secret_key(key: str) -> bool:
    return bool(_SECRET_KEY_RE.search(key))


@lru_cache(maxsize=16384)
def _redact_cached(text: str) -> str:
    return redact_text(text)


def _sanitize(value: Any) -> Any:
    value_type = type(value)
    if value_type is dict or isinstance(value, MappingABC):
        result = {}
        for key, item in value.items():
            key_text = key if type(key) is str else str(key)
            if _is_secret_key(key_text):
                result[key_text] = "[REDACTED]"
            else:
                result[key_text] = _sanitize(item)
        return result
    if value_type is list or value_type is tuple:
        return [_sanitize(item) for item in value]
    if value_type is str:
        return _redact_cached(value)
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
            self.db = open_sqlite_readonly(
                database, timeout=15, check_same_thread=False,
                row_factory=sqlite3.Row, busy_timeout_ms=15000)
            return
        database = Path(path)
        ensure_private_parent(database)
        new_database = (not database.exists() or
                        database.stat().st_size == 0)
        if new_database:
            create_private_file(database)
        self.db = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        secure_sqlite_files(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=15000")
        if new_database:
            # Incremental auto-vacuum lets bounded retention reclaim freed pages
            # without a frequent blocking full VACUUM.
            self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA wal_autocheckpoint=1000")
        self._initialize()
        secure_sqlite_files(self.path)

    def _commit(self):
        self.db.commit()
        secure_sqlite_files(self.path)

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
            self._commit()
        elif int(row[0]) != SYSTEM_LOG_SCHEMA_VERSION:
            version = int(row[0])
            self.db.close()
            raise RuntimeError(f"Unsupported system log schema version {version}")

    def close(self) -> None:
        try:
            self.db.close()
        except sqlite3.Error:
            pass
        finally:
            if not self.read_only:
                secure_sqlite_files(self.path)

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
        self._commit()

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
        self._commit()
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
            self._commit()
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
                self._commit()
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
            self._commit()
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
                    self._commit()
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
        self._dropped_storage = 0
        self._last_dropped_reason: str | None = None
        self._storage_error: str | None = None
        self._store_open = False
        self._store_state = "initializing"
        self._store_open_failures = 0
        self._store_open_consecutive_failures = 0
        self._store_open_retries = 0
        self._store_next_retry_mono: float | None = None
        self._store_recovery_count = 0
        self._last_store_success_at: str | None = None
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
        dropped_event = False
        try:
            oldest = self._queue.get_nowait()
            self._queue.task_done()
            dropped_event = (
                isinstance(oldest, tuple) and oldest and
                oldest[0] in ("append", "update"))
        except queue.Empty:
            return
        with self._lock:
            self._pending = max(0, self._pending - 1)
            if dropped_event:
                self._dropped += 1
                self._last_dropped_reason = "writer_queue_overflow"
            elif self._last_dropped_reason is None:
                self._last_dropped_reason = "writer_queue_overflow_control"
            dropped = self._dropped
        self._notify({"type": "overflow", "dropped": dropped,
                      "message": "System Log writer queue overflow; oldest pending item dropped"})

    def _enqueue(self, operation: str, event: dict[str, Any]) -> None:
        self.start()
        item = (operation, dict(event))
        while True:
            with self._lock:
                try:
                    self._queue.put_nowait(item)
                    self._pending += 1
                    self._condition.notify_all()
                    return
                except queue.Full:
                    pass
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
            dropped_storage = self._dropped_storage
            last_dropped_reason = self._last_dropped_reason
            storage_error = self._storage_error
            retention_error = self._retention_error
            pruned = self._pruned_removed
            last_result = self._last_retention_result
            last_check = self._last_retention_check_at
            last_size_check = self._last_size_check_at
            store_open = self._store_open
            store_state = self._store_state
            open_failures = self._store_open_failures
            open_consecutive = self._store_open_consecutive_failures
            open_retries = self._store_open_retries
            next_retry = self._store_next_retry_mono
            recovery_count = self._store_recovery_count
            last_success_at = self._last_store_success_at
        try:
            depth = self._queue.qsize()
        except Exception:
            depth = pending
        usage = storage_file_usage(self.path)
        with self._lock:
            retention_hours = self.retention_hours
        next_retry_in_s = (
            None if store_open or next_retry is None
            else round(max(0.0, float(next_retry) - time.monotonic()), 3))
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
            "dropped_storage_events": dropped_storage,
            "last_dropped_reason": last_dropped_reason,
            "storage_error": storage_error,
            "store_available": bool(store_open and store_state == "available"),
            "store_open": bool(store_open),
            "store_state": store_state,
            "store_open_failures": open_failures,
            "store_open_consecutive_failures": open_consecutive,
            "store_open_retries": open_retries,
            "store_next_retry_in_s": next_retry_in_s,
            "store_recovery_count": recovery_count,
            "recovery_count": recovery_count,
            "last_store_success_at": last_success_at,
            "retention_error": retention_error,
            "pruned_events": pruned,
            "writer_started": self._started,
        }

    def _attempt_store_open(self, *, initial: bool) -> SystemLogStore | None:
        with self._lock:
            if not initial:
                self._store_open_retries += 1
            self._store_next_retry_mono = None
        try:
            store = SystemLogStore(self.path)
        except Exception as exc:
            error_text = redact_text(f"{type(exc).__name__}: {exc}")
            with self._lock:
                self._store_open_failures += 1
                self._store_open_consecutive_failures += 1
                self._storage_error = error_text
                self._store_open = False
                self._store_state = "open_failed"
                failures = self._store_open_consecutive_failures
                delay = min(
                    STORE_OPEN_RETRY_MAX_S,
                    STORE_OPEN_RETRY_BASE_S * (2 ** min(failures - 1, 16)))
                self._store_next_retry_mono = time.monotonic() + delay
            self._notify_health()
            return None
        with self._lock:
            recovered = bool(
                self._store_open_failures or self._storage_error is not None or
                self._store_state in ("open_failed", "degraded", "unavailable"))
            self._store_open = True
            self._store_state = "available"
            self._storage_error = None
            self._store_open_consecutive_failures = 0
            self._store_next_retry_mono = None
            self._last_store_success_at = _now_iso()
            if recovered:
                self._store_recovery_count += 1
        if recovered:
            self._notify_health()
        return store

    def _mark_store_success(self) -> None:
        notify = False
        with self._lock:
            previous_error = self._storage_error
            recovered = bool(
                previous_error is not None or self._store_state != "available")
            self._store_open = True
            self._store_state = "available"
            self._storage_error = None
            self._last_store_success_at = _now_iso()
            if recovered:
                self._store_recovery_count += 1
                notify = True
        if notify:
            self._notify_health()

    def _record_storage_event_failure(self, error_text: str) -> None:
        detail = redact_text(error_text)
        with self._lock:
            self._storage_error = detail
            self._dropped += 1
            self._dropped_storage += 1
            self._last_dropped_reason = detail
            if self._store_open:
                self._store_state = "degraded"
        self._notify_health()

    def _discard_failed_store(self, store: SystemLogStore) -> None:
        try:
            store.close()
        except Exception:
            pass
        with self._lock:
            self._store_open = False
            self._store_state = "degraded"
            self._store_next_retry_mono = time.monotonic() + (
                STORE_OPEN_RETRY_BASE_S)

    def _record_unavailable_drop(self) -> None:
        with self._lock:
            error_text = self._storage_error or "System Log store unavailable"
            reason = redact_text(f"store_unavailable: {error_text}")
            self._dropped += 1
            self._dropped_storage += 1
            self._last_dropped_reason = reason
        self._notify_health()

    def _writer_loop(self) -> None:
        store: SystemLogStore | None = None
        appends_since_size_check = 0
        payload_bytes_since_check = 0
        try:
            store = self._attempt_store_open(initial=True)
            while True:
                if store is None:
                    with self._lock:
                        next_retry = self._store_next_retry_mono
                    if next_retry is not None:
                        remaining = float(next_retry) - time.monotonic()
                        if remaining <= 0.0:
                            store = self._attempt_store_open(initial=False)
                            continue
                        timeout = max(0.01, min(30.0, remaining))
                    else:
                        timeout = 30.0
                else:
                    timeout = 30.0
                try:
                    item = self._queue.get(timeout=timeout)
                except queue.Empty:
                    if store is None:
                        with self._lock:
                            next_retry = self._store_next_retry_mono
                        if next_retry is not None and \
                                time.monotonic() >= float(next_retry):
                            store = self._attempt_store_open(initial=False)
                        continue
                    # Idle timeout: let the worker perform its periodic
                    # retention maintenance without blocking an item.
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
                    if store is None:
                        with self._lock:
                            next_retry = self._store_next_retry_mono
                        if next_retry is not None and \
                                time.monotonic() >= float(next_retry):
                            store = self._attempt_store_open(initial=False)
                    if operation in ("append", "update") and store is None:
                        with self._lock:
                            degraded = self._store_state == "degraded"
                        if degraded:
                            # An append/update failure may leave a broken
                            # connection; attempt a bounded reopen before
                            # deciding this event must be dropped.
                            store = self._attempt_store_open(initial=False)
                    if operation in ("append", "update") and store is None:
                        self._record_unavailable_drop()
                    elif operation == "append" and store is not None:
                        try:
                            store.append_event(payload)
                            appends_since_size_check += 1
                            payload_bytes_since_check += len(json.dumps(
                                payload, default=str).encode("utf-8"))
                        except Exception as exc:
                            self._record_storage_event_failure(
                                f"{type(exc).__name__}: {exc}")
                            store = self._discard_failed_store(store)
                        else:
                            self._mark_store_success()
                    elif operation == "update" and store is not None:
                        try:
                            updated = store.update_aggregate(
                                payload["event_id"], payload["occurrence_count"],
                                payload["last_occurrence_utc"], payload["message"],
                                payload.get("metadata"))
                            if not updated:
                                store.append_event(payload)
                        except Exception as exc:
                            self._record_storage_event_failure(
                                f"{type(exc).__name__}: {exc}")
                            store = self._discard_failed_store(store)
                        else:
                            self._mark_store_success()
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
            with self._lock:
                self._store_open = False
                if self._store_state not in ("open_failed", "degraded"):
                    self._store_state = "closed"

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


def _map_activity_event(event: Mapping[str, Any], *,
                        compact: bool = False) -> dict[str, Any]:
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
        previous_value=None if compact else old_values,
        requested_value=None if compact else new_values,
        observed_value=None if compact else observed,
        unit=unit,
        register_address=event.get("register_address"),
        function_code=event.get("function_code"),
        verification_status=verification,
        session_id=event.get("session_id"),
        correlation_id=event.get("activity_id"),
        evidence_reference=f"{event.get('source_table')}:{event.get('source_id')}",
        metadata={} if compact else {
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
        details={} if compact else {"activity_details": details},
    )


_AUDIT_COMPACT_EVENT_CACHE: OrderedDict[
    tuple[Any, ...], tuple[list[dict[str, Any]], dict[str, str], str | None]
] = OrderedDict()
_AUDIT_COMPACT_EVENT_CACHE_LIMIT = 4
_AUDIT_COMPACT_EVENT_CACHE_LOCK = threading.Lock()


def _load_audit_events_with_status(
        runtime, devices: list[dict[str, str]],
        start: str | None, end: str | None
) -> tuple[list[dict[str, Any]], str | None]:
    from ari_sofar.control import activity as activity_module
    from ari_sofar.control.audit import ControlAuditStore
    path = _audit_path(runtime)
    if not path.is_file() or not devices:
        return [], None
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
    except (sqlite3.Error, OSError, ValueError) as exc:
        return [], redact_text(f"{type(exc).__name__}: {exc}")
    return ([_map_activity_event(item) for item in activity_events], None)


def _load_audit_events_compact_with_status(
        runtime, devices: list[dict[str, str]],
        start: str | None, end: str | None
) -> tuple[list[dict[str, Any]], dict[str, str], str | None]:
    """Stream audit sessions into lightweight events for System Log paging.

    Full event details are hydrated later only for the returned page (or all
    events on export).  This avoids materialising every historical audit
    payload at once while preserving filter, facet, order and provenance
    semantics.
    """
    from ari_sofar.control import activity as activity_module
    from ari_sofar.control.audit import ControlAuditStore
    path = _audit_path(runtime)
    if not path.is_file() or not devices:
        return [], {}, None
    try:
        signature = activity_module._state_path_signature(path)
    except OSError:
        signature = None
    cache_key = (
        str(path.resolve()), start, end,
        tuple((item["id"], item.get("name")) for item in devices), signature)
    with _AUDIT_COMPACT_EVENT_CACHE_LOCK:
        cached = _AUDIT_COMPACT_EVENT_CACHE.get(cache_key)
        if cached is not None:
            _AUDIT_COMPACT_EVENT_CACHE.move_to_end(cache_key)
            events, sessions, error = cached
            return list(events), dict(sessions), error
    device_ids = [item["id"] for item in devices]
    devices_by_id = {item["id"]: item for item in devices}
    events: list[dict[str, Any]] = []
    event_sessions: dict[str, str] = {}
    try:
        store = ControlAuditStore(path, read_only=True)
        try:
            for session in store.activity_sessions(device_ids):
                session_id = session["session_id"]
                snapshot = store.activity_snapshot(
                    device_ids, start_at=start, end_at=end,
                    session_ids=[session_id])
                canonical = activity_module.build_audit_events(
                    snapshot, devices_by_id)
                for item in canonical:
                    event = _map_activity_event(item, compact=True)
                    events.append(event)
                    event_sessions[event["event_id"]] = session_id
        finally:
            store.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        return [], {}, redact_text(f"{type(exc).__name__}: {exc}")
    if signature is not None:
        with _AUDIT_COMPACT_EVENT_CACHE_LOCK:
            _AUDIT_COMPACT_EVENT_CACHE[cache_key] = (
                list(events), dict(event_sessions), None)
            _AUDIT_COMPACT_EVENT_CACHE.move_to_end(cache_key)
            while len(_AUDIT_COMPACT_EVENT_CACHE) > \
                    _AUDIT_COMPACT_EVENT_CACHE_LIMIT:
                _AUDIT_COMPACT_EVENT_CACHE.popitem(last=False)
    return events, event_sessions, None


def _hydrate_audit_events(
        runtime, devices: list[dict[str, str]],
        start: str | None, end: str | None,
        wanted_by_session: Mapping[str, set[str]]) -> dict[str, dict[str, Any]]:
    from ari_sofar.control import activity as activity_module
    from ari_sofar.control.audit import ControlAuditStore
    path = _audit_path(runtime)
    result: dict[str, dict[str, Any]] = {}
    if not path.is_file() or not wanted_by_session:
        return result
    device_ids = [item["id"] for item in devices]
    devices_by_id = {item["id"]: item for item in devices}
    try:
        store = ControlAuditStore(path, read_only=True)
        try:
            for session_id in sorted(wanted_by_session):
                wanted = wanted_by_session[session_id]
                if not wanted:
                    continue
                snapshot = store.activity_snapshot(
                    device_ids, start_at=start, end_at=end,
                    session_ids=[session_id])
                canonical = activity_module.build_audit_events(
                    snapshot, devices_by_id)
                for item in canonical:
                    event_id = f"activity:{item.get('activity_id')}"
                    if event_id in wanted:
                        result[event_id] = _map_activity_event(item)
        finally:
            store.close()
    except (sqlite3.Error, OSError, ValueError):
        return result
    return result


def _load_audit_events(runtime, devices: list[dict[str, str]],
                       start: str | None, end: str | None) -> list[dict[str, Any]]:
    events, _error = _load_audit_events_with_status(
        runtime, devices, start, end)
    return events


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
        db = open_sqlite_readonly(
            Path(queries_path), timeout=10, check_same_thread=False,
            row_factory=sqlite3.Row, busy_timeout_ms=10000)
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
            if boundary_at is None and (start is not None or truncated):
                boundary_at = selected[0].get("observed_at")
            if boundary_at:
                keys = sorted({
                    (row["device_id"], row["parameter_id"])
                    for row in selected})
                for device_id, parameter_id in keys:
                    row = db.execute(
                        """SELECT s.snapshot_id,s.device_id,s.started_at,
                                  b.parameter_id,b.block_id,b.raw_words_json,
                                  COALESCE(b.response_received_at,
                                    b.request_started_at) AS observed_at,
                                  v.value_json
                           FROM auxiliary_blocks b
                           JOIN auxiliary_snapshots s
                             ON s.snapshot_id=b.snapshot_id
                           JOIN auxiliary_values v ON v.block_id=b.block_id
                           WHERE b.parameter_id=? AND s.device_id=?
                             AND s.kind='diagnostics_fault_status'
                             AND b.outcome='success'
                             AND b.raw_words_json IS NOT NULL
                             AND v.value_json IS NOT NULL
                             AND COALESCE(b.response_received_at,
                                  b.request_started_at) < ?
                           ORDER BY b.response_received_at DESC,
                                    b.block_id DESC LIMIT 1""",
                        (parameter_id, device_id, boundary_at)).fetchone()
                    if row is not None:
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
    from ari_sofar.control.activity import operating_state_transitions
    events: list[dict[str, Any]] = []
    truncated = False
    for device in devices:
        device_id = device.get("id")
        if not device_id:
            continue
        rows, was_truncated = operating_state_transitions(
            queries_path, device_id, start, end, limit=STATE_QUERY_LIMIT)
        truncated = truncated or was_truncated
        for row in rows:
            item = dict(row)
            item["raw_words"] = _load_json(
                item.get("raw_words_json"), []) or []
            item["previous_raw_words"] = _load_json(
                item.get("previous_raw_words_json"), []) or []
            events.append(_state_event(
                device_id, device.get("name"), item))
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


def _canonical_config_value(parameter_id: str, value: Any) -> Any:
    """Return the decoded semantic configuration value for change detection.

    The same persisted parameter may arrive as a scalar or as a structured
    block/field mapping depending on the diagnostic catalogue or source.  Raw
    words, field wrappers and unit metadata are preserved as evidence but do
    not by themselves constitute a configuration change.  Genuine decoded
    value changes still compare unequal.
    """
    if isinstance(value, Mapping):
        fields = value.get("fields")
        if isinstance(fields, Mapping):
            if parameter_id in fields:
                field = fields[parameter_id]
                if isinstance(field, Mapping) and "value" in field:
                    return _canonical_config_value(parameter_id, field.get("value"))
                if isinstance(field, Mapping):
                    raw = field.get("raw_words")
                    return ("raw_words", tuple(raw)) if isinstance(raw, (list, tuple)) else None
                return _canonical_config_value(parameter_id, field)
            return {
                str(key): _canonical_config_value(str(key), item)
                for key, item in sorted(fields.items(),
                                        key=lambda pair: str(pair[0]))
            }
        if "value" in value:
            return _canonical_config_value(parameter_id, value.get("value"))
        if "raw_words" in value and isinstance(value.get("raw_words"), (list, tuple)):
            return ("raw_words", tuple(value.get("raw_words")))
        return {
            str(key): _canonical_config_value(str(key), item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key) not in ("block", "address", "count", "kind", "unit",
                                "scale", "data_type", "semantic_status",
                                "sign_status", "definition_source",
                                "firmware_applicability", "decoder_version",
                                "raw_words", "parameter_id", "word_offset",
                                "word_count")
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_config_value(parameter_id, item) for item in value]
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
        db = open_sqlite_readonly(
            Path(queries_path), timeout=10, check_same_thread=False,
            row_factory=sqlite3.Row, busy_timeout_ms=10000)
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
        if rows and (start is not None or truncated):
            boundary_at = rows[0]["observed_at"]
            if boundary_at:
                keys = sorted({
                    (row["device_id"], row["parameter_id"]) for row in rows})
                for device_id, parameter_id in keys:
                    row = db.execute(
                        """SELECT b.block_id,b.parameter_id,b.raw_words_json,
                                  s.device_id,
                                  COALESCE(b.response_received_at,
                                    b.request_started_at) AS observed_at,
                                  v.value_json,s.snapshot_id
                           FROM auxiliary_blocks b
                           JOIN auxiliary_snapshots s
                             ON s.snapshot_id=b.snapshot_id
                           JOIN auxiliary_values v ON v.block_id=b.block_id
                           WHERE b.parameter_id=? AND s.device_id=?
                             AND b.outcome='success'
                             AND v.value_json IS NOT NULL
                             AND COALESCE(b.response_received_at,
                                  b.request_started_at) < ?
                           ORDER BY b.response_received_at DESC,
                                    b.block_id DESC LIMIT 1""",
                        (parameter_id, device_id, boundary_at)).fetchone()
                    if row is not None:
                        boundary_rows.append(dict(row))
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
        previous_state[key] = _canonical_config_value(parameter_id, value)
    for row in rows:
        parameter_id = row["parameter_id"]
        spec = CONFIG_PARAMETER_SPECS[parameter_id]
        value = _load_json(row["value_json"], None)
        extracted = _extract_aux_value(parameter_id, value)
        canonical = _canonical_config_value(parameter_id, value)
        key = (row["device_id"], parameter_id)
        previous = previous_state.get(key)
        observed_at = row["observed_at"]
        in_window = ((start is None or (observed_at and observed_at >= start)) and
                     (end is None or (observed_at and observed_at <= end)))
        if previous is not None and canonical != previous and in_window:
            events.append(make_event(
                event_id=f"observed_config:{row['device_id']}:{parameter_id}:{row['block_id']}",
                event_type=spec["event_type"],
                message=(f"Observed {spec['label']} changed: "
                         f"{previous} → {canonical}"),
                category=spec["category"],
                severity=spec["severity"],
                source=spec["source"],
                provenance=spec["provenance"],
                timestamp_utc=observed_at,
                observation_timestamp=observed_at,
                device_id=row["device_id"],
                device_name=names.get(row["device_id"]),
                previous_value=previous,
                observed_value=canonical,
                unit=spec["unit"],
                register_address=spec["address"],
                verification_status="observed_readback",
                evidence_reference=(f"auxiliary_block:{row['block_id']} "
                                    f"snapshot:{row['snapshot_id']}"),
                metadata={
                    "parameter_id": parameter_id,
                    "register_hex": _register_hex(spec["address"]),
                    "raw_words": _load_json(row["raw_words_json"], []) or [],
                    "raw_value_evidence": extracted,
                    "comparison_basis": "canonical_decoded_value_ignores_scalar_vs_structured_wrapper",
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
        previous_state[key] = canonical
    return (events, truncated) if with_status else events


BMS_BLOCK_PARAMETERS = ("bms_realtime", "bms_alarms", "battery_current_limits")


def _extract_bms_fields(parameter_id: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    fields = value.get("fields") if isinstance(value.get("fields"), Mapping) else {}
    if fields:
        return {key: item for key, item in fields.items() if isinstance(item, Mapping)}
    return {}


def _safe_loads(value):
    if value is None:
        return None
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _latest_bms_aux_doc(db, device_id, parameter_id, observed_at):
    try:
        row = db.execute(
            """SELECT b.raw_words_json,v.value_json,
                      COALESCE(b.response_received_at,
                               b.request_started_at) AS observed_at
               FROM auxiliary_snapshots s
               JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
               JOIN auxiliary_values v ON v.block_id=b.block_id
               WHERE s.device_id=? AND b.parameter_id=?
                 AND b.outcome='success' AND b.decode_outcome='success'
                 AND (? IS NULL OR COALESCE(b.response_received_at,
                      b.request_started_at)<=?)
               ORDER BY COALESCE(b.response_received_at,
                                 b.request_started_at) DESC,b.block_id DESC
               LIMIT 1""", (device_id, parameter_id, observed_at,
                            observed_at)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    return {
        "raw_words": _safe_loads(row["raw_words_json"]),
        "value": _safe_loads(row["value_json"]),
        "observed_at": row["observed_at"],
    }


def _latest_battery_measurement(db, device_id, name, observed_at):
    try:
        row = db.execute(
            """SELECT value,raw_words_json,response_received_at
               FROM measurements
               WHERE device_id=? AND name=? AND value IS NOT NULL
                 AND (? IS NULL OR response_received_at<=?)
               ORDER BY response_received_at DESC,measurement_id DESC
               LIMIT 1""", (device_id, name, observed_at,
                            observed_at)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    return {
        "value": row["value"],
        "raw_words": _safe_loads(row["raw_words_json"]),
        "observed_at": row["response_received_at"],
    }


def _doc_field_value(doc, parameter_id, field_id):
    if not isinstance(doc, Mapping):
        return None, None
    value = doc.get("value")
    if isinstance(value, Mapping):
        fields = value.get("fields")
        if isinstance(fields, Mapping):
            field = fields.get(field_id) or fields.get(parameter_id)
            if field is None and len(fields) == 1:
                field = next(iter(fields.values()))
            if isinstance(field, Mapping):
                return field.get("value"), field.get("raw_words")
    return value if not isinstance(value, Mapping) else None, doc.get("raw_words")


def _power_brief(candidate):
    if not isinstance(candidate, Mapping):
        return None
    return {
        "current_limit_a": candidate.get("current_limit_a"),
        "battery_voltage_v": candidate.get("battery_voltage_v"),
        "raw_product_w": candidate.get("raw_product_w"),
        "unmodified_power_limit_w": candidate.get("unmodified_power_limit_w"),
        "conservative_power_limit_w": candidate.get("conservative_power_limit_w"),
        "validation_status": candidate.get("validation_status"),
        "usable_for_control": bool(candidate.get("usable_for_control")),
        "reasons": list(candidate.get("reasons") or ()),
    }


def _bms_environment_context(db, device_id, observed_at):
    """Correlate persisted temperature/voltage/dynamic-limit evidence safely."""
    version_doc = _latest_bms_aux_doc(db, device_id, "bms_version",
                                      observed_at)
    raw_version = None
    if version_doc is not None:
        raw_version = version_doc.get("raw_words")
        if raw_version is None:
            raw_version = version_doc.get("value")
        if isinstance(raw_version, Mapping):
            raw_version = raw_version.get("value")
    profile = bms_firmware_profile(raw_version)

    realtime_doc = _latest_bms_aux_doc(db, device_id, "bms_realtime",
                                       observed_at)
    bms_cell_temp = None
    bms_cell_temp_raw = None
    if realtime_doc is not None:
        bms_cell_temp, bms_cell_temp_raw = _doc_field_value(
            realtime_doc, "bms_realtime", "bms_cell_average_temperature")

    temp_measurement = _latest_battery_measurement(
        db, device_id, "battery1_temperature", observed_at)
    voltage_measurement = _latest_battery_measurement(
        db, device_id, "battery1_voltage", observed_at)
    battery_temp = (temp_measurement.get("value")
                    if temp_measurement else None)
    battery_voltage = (voltage_measurement.get("value")
                       if voltage_measurement else None)

    limits_doc = _latest_bms_aux_doc(
        db, device_id, "battery_current_limits", observed_at)
    charge_limit = None
    discharge_limit = None
    charge_limit_raw = None
    discharge_limit_raw = None
    limits_observed_at = None
    if limits_doc is not None:
        limits_observed_at = limits_doc.get("observed_at")
        charge_limit, charge_limit_raw = _doc_field_value(
            limits_doc, "battery_current_limits",
            "battery_charge_current_limit")
        discharge_limit, discharge_limit_raw = _doc_field_value(
            limits_doc, "battery_current_limits",
            "battery_discharge_current_limit")
        raw_words = limits_doc.get("raw_words")
        if isinstance(raw_words, (list, tuple)) and len(raw_words) >= 2:
            if charge_limit_raw is None:
                charge_limit_raw = [raw_words[0]]
            if discharge_limit_raw is None:
                discharge_limit_raw = [raw_words[1]]
            if charge_limit is None and isinstance(raw_words[0], int):
                charge_limit = round(raw_words[0] * 0.01, 10)
            if discharge_limit is None and isinstance(raw_words[1], int):
                discharge_limit = round(raw_words[1] * 0.01, 10)

    def candidate(limit_a, raw_words):
        if limit_a is None:
            return None
        voltage_at = (voltage_measurement.get("observed_at")
                      if voltage_measurement else None)
        return derive_battery_power_limit(
            limit_a, battery_voltage,
            current_observed_at=limits_observed_at,
            voltage_observed_at=voltage_at,
            reference_time=observed_at or limits_observed_at or voltage_at,
            semantics_verified=False,
            voltage_boundary_verified=False,
            units_verified=False,
            current_provenance={
                "source": "diagnostic_0x0644_current_limit",
                "raw_words": raw_words,
                "dynamic_bms_authority": "unverified",
            },
            voltage_provenance={
                "source": "measured_inverter_battery_interface_voltage",
                "measurement": "battery1_voltage",
                "observed_at": voltage_at,
            })

    charge_power = candidate(charge_limit, charge_limit_raw)
    discharge_power = candidate(discharge_limit, discharge_limit_raw)
    return {
        "bms_firmware": profile,
        "raw_version_code": profile.get("raw_version_code"),
        "battery_temperature_c": battery_temp,
        "battery_temperature_observed_at": (
            temp_measurement.get("observed_at") if temp_measurement else None),
        "battery_temperature_source": (
            "measured_inverter_battery_interface_temperature"),
        "bms_cell_average_temperature": (
            {"value": bms_cell_temp, "raw_words": bms_cell_temp_raw,
             "scale_status": "unresolved_firmware_dependent_diagnostic_scale",
             "observed_at": (realtime_doc.get("observed_at")
                             if realtime_doc else None)}
            if bms_cell_temp is not None or bms_cell_temp_raw is not None
            else None),
        "battery_voltage_v": battery_voltage,
        "battery_voltage_observed_at": (
            voltage_measurement.get("observed_at")
            if voltage_measurement else None),
        "dynamic_current_limits": {
            "charge_limit_a": charge_limit,
            "discharge_limit_a": discharge_limit,
            "charge_raw_words": charge_limit_raw,
            "discharge_raw_words": discharge_limit_raw,
            "observed_at": limits_observed_at,
            "authority": "documented_unverified_not_bms_permission",
        },
        "equivalent_power": {
            "charge": _power_brief(charge_power),
            "discharge": _power_brief(discharge_power),
            "formula": (
                "P_raw = U_battery * I_limit; conservative candidate = "
                "0.9 * P_raw; display candidate only"),
        },
    }


def _bms_transition_metadata(db, device_id, observed_at, raw_words,
                             alarms_value):
    context = _bms_environment_context(db, device_id, observed_at)
    interpretation = interpret_bms_low_temperature_indication(
        raw_words, alarm_u32=alarms_value,
        bms_version_raw=context.get("raw_version_code"),
        battery_temperature_c=context.get("battery_temperature_c"))
    context.update({
        "bms_low_temperature_charging": interpretation,
        "bms_low_temperature_charging_message": (
            BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE
            if interpretation["flag_set"] else None),
        "operator_message": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
        "flag_set": interpretation["flag_set"],
        "raw_evidence_preserved": True,
    })
    return context


def _derive_bms_events(queries_path, devices, start, end,
                       *, with_status: bool = False):
    if not queries_path or not Path(queries_path).is_file() or not devices:
        return ([], False) if with_status else []
    names = {item["id"]: item.get("name") for item in devices}
    ids = [item["id"] for item in devices]
    placeholders = ",".join("?" for _ in ids)
    params = ",".join("?" for _ in BMS_BLOCK_PARAMETERS)
    try:
        db = open_sqlite_readonly(
            Path(queries_path), timeout=10, check_same_thread=False,
            row_factory=sqlite3.Row, busy_timeout_ms=10000)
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
        if rows and (start is not None or truncated):
            boundary_at = rows[0]["observed_at"]
            if boundary_at:
                keys = sorted({
                    (row["device_id"], row["parameter_id"]) for row in rows})
                for device_id, parameter_id in keys:
                    row = db.execute(
                        """SELECT b.block_id,b.parameter_id,b.outcome,b.error,
                                  b.raw_words_json,s.device_id,s.snapshot_id,
                                  COALESCE(b.response_received_at,
                                    b.request_started_at) AS observed_at,
                                  v.value_json
                           FROM auxiliary_blocks b
                           JOIN auxiliary_snapshots s
                             ON s.snapshot_id=b.snapshot_id
                           LEFT JOIN auxiliary_values v
                             ON v.block_id=b.block_id
                           WHERE b.parameter_id=? AND s.device_id=?
                             AND COALESCE(b.response_received_at,
                                  b.request_started_at) < ?
                           ORDER BY b.response_received_at DESC,
                                    b.block_id DESC LIMIT 1""",
                        (parameter_id, device_id, boundary_at)).fetchone()
                    if row is not None:
                        boundary_rows.append(dict(row))
    except sqlite3.Error:
        rows = []
        boundary_rows = []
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
                            "semantics": (
                                "raw words preserved; bit 12/28 low-temperature "
                                "indication meaning is in 0x9016, other "
                                "protection-bit meanings unresolved"),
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
                    context = _bms_transition_metadata(
                        db, device_id, observed_at, raw_words, alarms_value)
                    interpretation = context["bms_low_temperature_charging"]
                    previous_interp = interpret_bms_low_temperature_indication(
                        previous_alarm.get("raw_words"),
                        alarm_u32=previous_alarm.get("value"))
                    previous_flag = bool(previous_interp.get("flag_set"))
                    current_flag = bool(interpretation.get("flag_set"))
                    transition_kind = (
                        "low_temperature_charging_indication_asserted"
                        if current_flag and not previous_flag else
                        "low_temperature_charging_indication_cleared"
                        if previous_flag and not current_flag else
                        "bms_alarm_register_changed")
                    message = (
                        f"BMS alarm register changed "
                        f"{previous_alarm.get('value')} → {alarms_value} "
                        f"(raw {raw_words}; ")
                    if current_flag:
                        message += (f"{BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE}; "
                                    "other bit meanings unresolved)")
                    else:
                        message += ("word-0 bit 12 / combined bit 28 = "
                                    f"{BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE}; "
                                    "other bit meanings unresolved)")
                    events.append(make_event(
                        event_id=f"bms_alarm:{device_id}:{row['block_id']}",
                        event_type=("bms_warning_changed" if alarms_value else
                                    "bms_warning_cleared"),
                        message=message,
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
                            "bit_meanings": (
                                "word-0 bit 12 / combined U32 bit 28 = "
                                "Battery low-temperature charging indication; "
                                "other bits unresolved; zero not alarm-free"),
                            "transition_kind": transition_kind,
                            "previous_flag_set": previous_flag,
                            **context,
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
                            **_bms_environment_context(
                                db, device_id, observed_at),
                        }))
            last_limits[device_id] = limits
    db.close()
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


_DERIVED_EVENT_CACHE: OrderedDict[
    tuple[Any, ...], tuple[list[dict[str, Any]], bool]] = OrderedDict()
_DERIVED_EVENT_CACHE_LIMIT = 8
_AUX_DERIVED_EVENT_CACHE: OrderedDict[
    tuple[Any, ...], tuple[list[dict[str, Any]], bool]] = OrderedDict()
_AUX_DERIVED_EVENT_CACHE_LIMIT = 24
_AUX_DERIVED_EVENT_CACHE_LOCK = threading.Lock()
_AUX_SOURCE_VERSION_STATE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_AUX_SOURCE_VERSION_LIMIT = 16


def _aux_source_versions(path: Path) -> dict[str, int] | None:
    """Per-source version tokens updated incrementally from new aux rows.

    Measurement acquisition writes continuously, so whole-file signatures
    cannot cache derived diagnostic events.  Instead, only rows with ids above
    the last seen watermark are inspected and increment the affected source
    version when they match that source's evidence predicate.  Retention
    deletion or database replacement invalidates all source versions.
    """
    try:
        db = open_sqlite_readonly(
            path, timeout=5, check_same_thread=False, busy_timeout_ms=5000)
    except (OSError, sqlite3.Error):
        return None
    try:
        row = db.execute(
            """SELECT
                 (SELECT COALESCE(MAX(block_id),0) FROM auxiliary_blocks),
                 (SELECT COUNT(*) FROM auxiliary_blocks),
                 (SELECT COALESCE(MAX(value_id),0) FROM auxiliary_values),
                 (SELECT COUNT(*) FROM auxiliary_values),
                 (SELECT COALESCE(MAX(rowid),0) FROM auxiliary_snapshots),
                 (SELECT COUNT(*) FROM auxiliary_snapshots)""").fetchone()
        if not row:
            return None
        block_max, block_count, value_max, value_count, snap_max, snap_count = \
            tuple(int(value or 0) for value in row)
        key = str(path.resolve())
        with _AUX_DERIVED_EVENT_CACHE_LOCK:
            state = _AUX_SOURCE_VERSION_STATE.get(key)
            if state is None or block_count < state["block_count"] or \
                    value_count < state["value_count"] or \
                    snap_count < state["snapshot_count"] or \
                    block_max < state["block_max"] or \
                    value_max < state["value_max"]:
                versions = {"fault": 0, "config": 0, "bms": 0}
                if state is not None:
                    for name in versions:
                        versions[name] = int(state["versions"][name]) + 1
                else:
                    versions = {name: 1 for name in versions}
                state = {
                    "versions": versions,
                    "block_max": block_max,
                    "block_count": block_count,
                    "value_max": value_max,
                    "value_count": value_count,
                    "snap_max": snap_max,
                    "snapshot_count": snap_count,
                }
                _AUX_SOURCE_VERSION_STATE[key] = state
                _AUX_SOURCE_VERSION_STATE.move_to_end(key)
                while len(_AUX_SOURCE_VERSION_STATE) > \
                        _AUX_SOURCE_VERSION_LIMIT:
                    _AUX_SOURCE_VERSION_STATE.popitem(last=False)
                return dict(versions)
            versions = dict(state["versions"])
            new_blocks = db.execute(
                """SELECT b.parameter_id,b.outcome,s.kind,s.device_id
                   FROM auxiliary_blocks b CROSS JOIN auxiliary_snapshots s
                   WHERE s.snapshot_id=b.snapshot_id AND b.block_id>?""",
                (state["block_max"],)).fetchall()
            new_values = db.execute(
                """SELECT b.parameter_id,b.outcome,s.kind,s.device_id
                   FROM auxiliary_values v CROSS JOIN auxiliary_blocks b
                   CROSS JOIN auxiliary_snapshots s
                   WHERE b.block_id=v.block_id
                     AND s.snapshot_id=b.snapshot_id AND v.value_id>?""",
                (state["value_max"],)).fetchall()
            for parameter_id, outcome, kind, _device_id in (
                    [*new_blocks, *new_values]):
                if kind == "diagnostics_fault_status" and \
                        str(parameter_id).startswith("fault_words") and \
                        outcome == "success":
                    versions["fault"] += 1
                if parameter_id in CONFIG_PARAMETER_SPECS and \
                        outcome == "success":
                    versions["config"] += 1
                if parameter_id in BMS_BLOCK_PARAMETERS or kind in (
                        "diagnostics_bms", "diagnostics_battery_limits"):
                    versions["bms"] += 1
            state.update({
                "versions": versions,
                "block_max": max(block_max, int(state["block_max"])),
                "block_count": block_count,
                "value_max": max(value_max, int(state["value_max"])),
                "value_count": value_count,
                "snap_max": max(snap_max, int(state["snap_max"])),
                "snapshot_count": snap_count,
            })
            _AUX_SOURCE_VERSION_STATE.move_to_end(key)
            return dict(versions)
    except (sqlite3.Error, TypeError, ValueError):
        return None
    finally:
        db.close()


def derive_observed_events_with_status(
        runtime, devices: list[dict[str, str]],
        start: str | None, end: str | None) -> tuple[list[dict[str, Any]], bool]:
    queries_path = getattr(getattr(runtime, "queries", None), "path", None)
    events: list[dict[str, Any]] = []
    truncated = False
    state_items, state_truncated = _derive_state_events(
        queries_path, devices, start, end, with_status=True)
    events.extend(state_items)
    truncated = truncated or state_truncated

    path = Path(queries_path) if queries_path else None
    versions = None
    cache_prefix = None
    if path is not None and path.is_file() and \
            getattr(runtime, "meter_queries", None) is None and \
            not getattr(runtime, "meters", ()):
        try:
            versions = _aux_source_versions(path)
            if versions is not None:
                cache_prefix = (
                    str(path.resolve()), start, end,
                    tuple((item.get("id"), item.get("name"))
                          for item in devices))
        except OSError:
            versions = None
            cache_prefix = None
    for source, derive in (
            ("fault", _derive_fault_events),
            ("config", _derive_config_events),
            ("bms", _derive_bms_events)):
        cache_key = None
        if cache_prefix is not None and versions is not None:
            cache_key = (*cache_prefix, source, versions[source])
            with _AUX_DERIVED_EVENT_CACHE_LOCK:
                cached = _AUX_DERIVED_EVENT_CACHE.get(cache_key)
                if cached is not None:
                    _AUX_DERIVED_EVENT_CACHE.move_to_end(cache_key)
                    events.extend(cached[0])
                    truncated = truncated or cached[1]
                    continue
        items, was_truncated = derive(
            queries_path, devices, start, end, with_status=True)
        events.extend(items)
        truncated = truncated or was_truncated
        if cache_key is not None:
            with _AUX_DERIVED_EVENT_CACHE_LOCK:
                _AUX_DERIVED_EVENT_CACHE[cache_key] = (
                    list(items), was_truncated)
                _AUX_DERIVED_EVENT_CACHE.move_to_end(cache_key)
                while len(_AUX_DERIVED_EVENT_CACHE) > \
                        _AUX_DERIVED_EVENT_CACHE_LIMIT:
                    _AUX_DERIVED_EVENT_CACHE.popitem(last=False)
    events.extend(_meter_session_events(runtime, devices, start, end))
    return events, truncated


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



# ---- failure-layer classification and retained remote event projection -----

REMOTE_EVENT_CACHE_TTL_S = 2.0
REMOTE_EVENT_FAILURE_CACHE_TTL_S = 5.0
REMOTE_EVENT_CACHE_MAX_ITEMS = 20000
REMOTE_DELTA_LIMIT = 500
REMOTE_DELTA_MAX_PAGES = 12
REMOTE_ONDEMAND_PAGE_LIMIT = 1000
REMOTE_ONDEMAND_MAX_PAGES = 12
REMOTE_ONDEMAND_MAX_EVENTS = 10000
REMOTE_STREAM_STATE_MAX_SOURCES = 32
REMOTE_STREAM_MAX_GAPS = 100


def classify_transport_failure(transport: Any, error_category: Any,
                               error_text: Any, *, device: Any = None,
                               default_source: str | None = None) -> dict[str, Any]:
    """Classify one transport/block failure without overclaiming its layer.

    Serial/Modbus failures returned by a gateway are kept distinct from
    gateway, snapshot, SSH-tunnel and Viewer failures.  When the evidence is
    only a wrapped transport message, the original message remains attached
    and the most specific supported layer is reported.
    """
    category = str(error_category or "")
    text = str(error_text or "")
    lower = text.lower()
    transport_name = str(transport or "")
    gateway_categories = {
        "gateway_unavailable", "gateway_timeout", "gateway_busy",
        "authentication_error", "tls_error", "network_timeout",
        "gateway_protocol_error", "unsupported_protocol",
    }
    gateway_events = {
        "gateway_unavailable": "gateway_unavailable",
        "gateway_timeout": "gateway_timeout",
        "gateway_busy": "gateway_busy",
        "authentication_error": "gateway_authentication_failure",
        "tls_error": "gateway_tls_failure",
        "network_timeout": "gateway_network_timeout",
        "gateway_protocol_error": "gateway_protocol_failure",
        "unsupported_protocol": "gateway_protocol_failure",
    }
    serial_timeout = (
        "timeout" in category.lower() or "timeout" in lower or
        "timed out" in lower)
    serial_invalid = (
        category in ("invalid_response", "malformed_response") or
        "invalid response" in lower or "malformed" in lower or
        "incomplete modbus" in lower)
    serial_protocol = (
        category in ("protocol_error", "modbus_exception") or
        "modbus exception" in lower or "crc" in lower or "protocol" in lower)
    quarantined = "quarantin" in lower
    serial_like = serial_timeout or serial_invalid or serial_protocol or \
        "modbus rtu response timeout" in lower or "incomplete modbus rtu" in lower

    def result(category_out: str, source: str, event_type: str, title: str,
               severity: str, layer: str, route: str | None = None):
        return {
            "category": category_out, "source": source,
            "event_type": event_type, "title": title,
            "severity": severity, "failure_layer": layer,
            "transport_path": route or transport_name or None,
        }

    if transport_name == "shared_snapshot":
        if "snapshot request timeout" in lower or category in (
                "snapshot_timeout", "snapshot_unavailable") and "timeout" in lower:
            return result("communication", "Snapshot", "snapshot_timeout",
                          "Snapshot request timeout", "WARNING", "snapshot",
                          "ssh_forwarded_loopback")
        if category in ("snapshot_auth_error", "snapshot_authentication_failed") or \
                "snapshot authentication" in lower or "authentication_required" in lower:
            return result("communication", "Snapshot", "snapshot_authentication_failure",
                          "Snapshot authentication failure", "ERROR", "snapshot",
                          "ssh_forwarded_loopback")
        if category in ("snapshot_invalid_response", "snapshot_identity_mismatch") or \
                "snapshot returned invalid json" in lower or \
                "snapshot response" in lower or "identity mismatch" in lower:
            return result("communication", "Snapshot", "snapshot_invalid_response",
                          "Snapshot invalid response", "WARNING", "snapshot",
                          "ssh_forwarded_loopback")
        # Unwrap the inner transport failure propagated through the snapshot.
        if serial_like:
            if quarantined:
                return result("communication", "Serial", "transport_quarantined",
                              "Transport quarantined", "WARNING", "serial",
                              "shared_snapshot_to_local_gateway")
            if category == "modbus_exception" or "modbus exception" in lower:
                return result("communication", "Serial", "communication_modbus_exception",
                              "Modbus exception", "ERROR", "serial",
                              "shared_snapshot_to_local_gateway")
            if serial_timeout:
                return result("communication", "Serial", "communication_timeout",
                              "Serial response timeout", "WARNING", "serial",
                              "shared_snapshot_to_local_gateway")
            if serial_protocol:
                return result("communication", "Serial", "communication_crc_failure",
                              "CRC/protocol failure", "WARNING", "serial",
                              "shared_snapshot_to_local_gateway")
            return result("communication", "Serial", "communication_invalid_response",
                          "Serial invalid response", "WARNING", "serial",
                          "shared_snapshot_to_local_gateway")
        if any(token in lower for token in (
                "transportgatewayunavailable", "gateway unavailable",
                "gateway timeout", "gateway_busy", "gateway busy",
                "gateway authentication", "tls_error", "network timeout")):
            if "gateway_busy" in category or "gateway busy" in lower:
                event_type, title = "gateway_busy", "Gateway busy"
            elif "gateway_timeout" in category or "gateway timeout" in lower:
                event_type, title = "gateway_timeout", "Gateway timeout"
            elif "tls" in category or "tls" in lower:
                event_type, title = "gateway_tls_failure", "Gateway TLS failure"
            elif "auth" in category or "auth" in lower:
                event_type, title = "gateway_authentication_failure", "Gateway authentication failure"
            else:
                event_type, title = "gateway_unavailable", "Gateway unavailable"
            return result("gateway_transport", "Gateway", event_type, title,
                          "ERROR", "gateway",
                          "shared_snapshot_to_local_gateway")
        if "snapshot request failed" in lower or "snapshot unavailable" in lower or \
                any(token in lower for token in (
                    "connectionreset", "connection reset", "connectionrefused",
                    "connection refused", "remotedisconnected", "broken pipe")):
            return result("communication", "Snapshot", "snapshot_unavailable",
                          "Snapshot connection failure", "ERROR", "snapshot",
                          "ssh_forwarded_loopback")
        if category == "snapshot_stale" or "stale" in lower:
            return result("communication", "Snapshot", "snapshot_stale",
                          "Snapshot stale block", "WARNING", "snapshot",
                          "shared_snapshot_to_local_gateway")
        return result("communication", "Snapshot", "snapshot_failure",
                      "Snapshot failure", "WARNING", "snapshot",
                      "shared_snapshot_to_local_gateway")

    if transport_name == "remote_rtu":
        if category in gateway_categories:
            return result("gateway_transport", "Gateway",
                          gateway_events.get(category, "gateway_transport_failure"),
                          gateway_events.get(category, "gateway transport failure").replace("_", " ").title(),
                          "ERROR", "gateway")
        if category in ("connection_lost", "connection_error", "device_unavailable") or \
                any(token in lower for token in (
                    "remotedisconnected", "connection reset", "connectionreset",
                    "broken pipe", "connection refused", "connectionrefused",
                    "tunnel")) and str(getattr(device, "address", "") or "") in (
                        "127.0.0.1", "::1", "localhost"):
            return result("gateway_transport", "SSH tunnel", "ssh_tunnel_failure",
                          "SSH tunnel/gateway connection interrupted", "ERROR",
                          "ssh", "loopback_ssh_tunnel_to_gateway")
        if quarantined:
            return result("communication", "Serial", "transport_quarantined",
                          "Transport quarantined", "WARNING", "serial",
                          "remote_gateway_serial")
        if category == "modbus_exception" or "modbus exception" in lower:
            return result("communication", "Serial", "communication_modbus_exception",
                          "Modbus exception", "ERROR", "serial",
                          "remote_gateway_serial")
        if serial_timeout:
            return result("communication", "Serial", "communication_timeout",
                          "Serial response timeout", "WARNING", "serial",
                          "remote_gateway_serial")
        if serial_invalid:
            return result("communication", "Serial", "communication_invalid_response",
                          "Serial invalid response", "WARNING", "serial",
                          "remote_gateway_serial")
        if serial_protocol:
            return result("communication", "Serial", "communication_crc_failure",
                          "CRC/protocol failure", "WARNING", "serial",
                          "remote_gateway_serial")
        if category in ("connection_lost", "connection_error", "device_unavailable"):
            return result("gateway_transport", "Gateway", "gateway_connection_lost",
                          "Gateway connection interrupted", "ERROR", "gateway")
        return result("communication", "Serial", "communication_failure",
                      "Serial communication failure", "WARNING", "serial",
                      "remote_gateway_serial")

    if transport_name in ("local_acquisition_gateway", "local_gateway"):
        if category in gateway_categories:
            return result("gateway_transport", "Gateway",
                          gateway_events.get(category, "gateway_transport_failure"),
                          gateway_events.get(category, "gateway transport failure").replace("_", " ").title(),
                          "ERROR", "gateway", "local_gateway")
        if quarantined:
            return result("communication", "Serial", "transport_quarantined",
                          "Transport quarantined", "WARNING", "serial",
                          "local_gateway_serial")
        if category == "modbus_exception" or "modbus exception" in lower:
            return result("communication", "Serial", "communication_modbus_exception",
                          "Modbus exception", "ERROR", "serial",
                          "local_gateway_serial")
        if serial_timeout:
            return result("communication", "Serial", "communication_timeout",
                          "Serial response timeout", "WARNING", "serial",
                          "local_gateway_serial")
        if serial_invalid:
            return result("communication", "Serial", "communication_invalid_response",
                          "Serial invalid response", "WARNING", "serial",
                          "local_gateway_serial")
        if serial_protocol:
            return result("communication", "Serial", "communication_crc_failure",
                          "CRC/protocol failure", "WARNING", "serial",
                          "local_gateway_serial")
        return result("communication", "Serial", "communication_failure",
                      "Serial communication failure", "WARNING", "serial",
                      "local_gateway_serial")

    if transport_name in ("modbus_rtu", "rs485"):
        if category == "modbus_exception":
            return result("communication", "Serial", "communication_modbus_exception",
                          "Modbus exception", "ERROR", "serial", "direct_rs485")
        if "timeout" in category.lower() or "timeout" in lower:
            return result("communication", "Serial", "communication_timeout",
                          "Serial response timeout", "WARNING", "serial", "direct_rs485")
        if category in ("invalid_response", "malformed_response") or "invalid response" in lower:
            return result("communication", "Serial", "communication_invalid_response",
                          "Serial invalid response", "WARNING", "serial", "direct_rs485")
        if category == "protocol_error" or "crc" in lower or "protocol" in lower:
            return result("communication", "Serial", "communication_crc_failure",
                          "CRC/protocol failure", "WARNING", "serial", "direct_rs485")
        return result("communication", "Serial", "communication_failure",
                      "Serial communication failure", "WARNING", "serial", "direct_rs485")

    if transport_name == "solarman_v5":
        if "timeout" in category.lower() or "timeout" in lower:
            return result("communication", "Solarman", "communication_timeout",
                          "Solarman response timeout", "WARNING", "network",
                          "solarman_logger")
        if category in ("invalid_response", "protocol_error") or "crc" in lower:
            return result("communication", "Solarman", "communication_protocol_failure",
                          "Solarman protocol failure", "WARNING", "network",
                          "solarman_logger")
        return result("communication", "Solarman", "communication_failure",
                      "Solarman communication failure", "WARNING", "network",
                      "solarman_logger")

    # Cross-process EMS controller or generic communication client.
    if category.startswith("snapshot") or "snapshot" in lower:
        return result("communication", "Snapshot",
                      "snapshot_timeout" if "timeout" in lower or "timeout" in category else
                      "snapshot_unavailable",
                      "Snapshot failure", "WARNING", "snapshot",
                      "ems_controller_snapshot_client")
    if category in gateway_categories:
        return result("gateway_transport", "Gateway",
                      gateway_events.get(category, "gateway_transport_failure"),
                      gateway_events.get(category, "gateway transport failure").replace("_", " ").title(),
                      "ERROR", "gateway")
    if serial_like:
        return result("communication", "Serial",
                      "communication_timeout" if serial_timeout else
                      "communication_invalid_response" if serial_invalid else
                      "communication_modbus_exception" if category == "modbus_exception" else
                      "communication_crc_failure",
                      "Serial communication failure", "WARNING", "serial")
    source = default_source or "Communication"
    return result("communication", source, "communication_failure",
                  "Communication failure", "WARNING", "communication")


_EXCEPTION_PREFIX_RE = re.compile(
    r"^\s*(?:[A-Za-z_][\w.]*(?:Error|Exception)):\s*")
_EMPTY_RAW_BYTES_RE = re.compile(r"\s*\[raw_bytes_hex=\s*\]\s*$", re.I)


_EXCEPTION_CHAIN_RE = re.compile(
    r"(?:[A-Za-z_][\w.]*(?:Error|Exception):\s*)+")


def display_transport_error_text(error: Any) -> str:
    """Return concise human display text while raw evidence keeps full detail."""
    text = redact_text(str(error or "")).strip()
    while _EXCEPTION_PREFIX_RE.match(text):
        text = _EXCEPTION_PREFIX_RE.sub("", text, count=1)
    text = _EMPTY_RAW_BYTES_RE.sub("", text).strip()
    return text


def clean_display_message(message: Any, source: Any = None) -> str:
    """Normalize presentation-only duplication without altering raw evidence."""
    text = str(message or "")
    text = _EXCEPTION_CHAIN_RE.sub("", text)
    text = _EMPTY_RAW_BYTES_RE.sub("", text).strip()
    source_text = str(source or "").strip()
    if source_text:
        repeated = f"{source_text} {source_text} "
        if text.startswith(repeated):
            text = source_text + " " + text[len(repeated):]
    return text


def _remote_severity(raw: Mapping[str, Any], default: str = "INFO") -> str:
    return normalize_severity(raw.get("severity") or default)


def _remote_message_title(name: str) -> str:
    return " ".join(part.capitalize() for part in str(name).split("_") if part)


_LOCAL_CONFIG_BLOCKS = {
    "energy_storage_mode": (
        "inverter", "Inverter", "inverter_operating_mode_changed", "INFO",
        "Operating mode", "mode", 0x1110),
    "passive_timeout_action": (
        "control", "Inverter", "inverter_passive_timeout_changed", "INFO",
        "Passive timeout", "s", 0x1184),
    "passive_schedule": (
        "control", "Inverter", "inverter_passive_schedule_changed", "INFO",
        "Passive schedule", "W", 0x1187),
    "passive_scheduling_block": (
        "control", "Inverter", "inverter_passive_schedule_changed", "INFO",
        "Passive scheduling block", "W", 0x1187),
    "passive_setpoints": (
        "control", "Inverter", "inverter_passive_schedule_changed", "INFO",
        "Passive schedule", "W", 0x1187),
    "battery_current_limits": (
        "battery_bms", "Inverter", "battery_current_limit_changed", "INFO",
        "Reported battery current limit", "A", 0x0644),
}


def _project_local_acquisition_events(
        rows: Iterable[Mapping[str, Any]], device: Any, *,
        received_at: Any) -> list[dict[str, Any]]:
    device_id = getattr(device, "id", None) or "inverter_home"
    device_name = getattr(device, "name", None) or device_id
    events: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        sequence = raw.get("sequence")
        chain_hash = str(raw.get("hash") or "")
        timestamp = raw.get("timestamp")
        if not timestamp:
            continue
        event_id = (f"omarchy_local_acquisition:{device_id}:{sequence or 'na'}:"
                    f"{chain_hash[:16] or 'nohash'}")
        received = received_at(event_id)
        name = str(raw.get("event") or "local_acquisition_event")
        details = raw.get("details") if isinstance(raw.get("details"), Mapping) else {}
        severity = _remote_severity(raw)
        category = "acquisition"
        source = "Omarchy local acquisition"
        event_type = name
        message = _remote_message_title(name)
        aggregation_key = None
        verification = "observed_event"
        observation_ts = timestamp
        metadata: dict[str, Any] = {
            "source_system": "omarchy_local_acquisition",
            "remote_sequence": sequence,
            "remote_hash": chain_hash or None,
            "remote_prev_hash": raw.get("prev_hash"),
            "remote_contract": raw.get("contract"),
            "remote_service_version": raw.get("service_version"),
            "remote_event": name,
            "remote_details": dict(details),
            "reception_metadata_persistence":
                "ram_only_between_viewer_restarts",
        }
        projected_details: dict[str, Any] = {"remote_details": dict(details)}
        previous_value = None
        observed_value = None
        register_address = None
        function_code = None
        if name == "ownership_acquired_for_control":
            renewal = "renewal" in str(details.get("reason") or "").lower()
            category = "control"
            event_type = ("local_acquisition_lease_renewal" if renewal
                          else "local_acquisition_ownership_acquired")
            if renewal:
                severity = "DEBUG"
                message = (f"Routine acquisition lease renewal ({details.get('mode')} · "
                           f"{details.get('owner_id')})")
                aggregation_key = (
                    f"local_acq:lease_renewal:{details.get('mode')}:"
                    f"{details.get('owner_id')}")
                metadata["aggregation_window_s"] = 120.0
                metadata["routine_renewal"] = True
            else:
                message = (f"Local acquisition ownership acquired for control: "
                           f"{details.get('mode')} by {details.get('owner_id')}"
                           + (f" ({details.get('reason')})" if details.get("reason") else ""))
        elif name == "ownership_released_for_control":
            category = "control"
            event_type = "local_acquisition_ownership_released"
            message = (f"Local acquisition ownership released for control: "
                       f"{details.get('mode')} ({details.get('owner_id')})")
        elif name == "ownership_yielded":
            category = "control"
            event_type = "local_acquisition_ownership_yielded"
            message = ("Local acquisition yielded to another ownership lease: "
                       + str(details.get("reason") or details.get("owner_id") or "lease preempted"))
        elif name == "ownership_resumed":
            category = "control"
            event_type = "local_acquisition_ownership_resumed"
            message = ("Local acquisition resumed after ownership lease: "
                       + str(details.get("reason") or details.get("owner_id") or "lease released"))
        elif name in ("local_acquisition_started", "local_acquisition_stopped"):
            category = "system"
            severity = "SUCCESS" if name.endswith("started") else "INFO"
            message = ("Local acquisition owner started" if name.endswith("started")
                       else "Local acquisition owner stopped")
        elif name.startswith("pcu_commissioning_"):
            category = "pcu"
            source = "PCU commissioning"
            event_type = name
            message = _remote_message_title(name)
            if details.get("outcome") or details.get("ok") is not None:
                message += (f" · outcome={details.get('outcome')}"
                            f" · ok={details.get('ok')}")
            if details.get("error_category"):
                message += f" · {details.get('error_category')}"
            if details.get("blockers"):
                message += f" · blockers={len(details.get('blockers') or [])}"
        elif name == "pcu_selector_audit":
            category = "pcu"
            source = "PCU selector audit"
            audit_event = str(details.get("audit_event") or "selector_audit")
            event_type = f"pcu_selector_audit_{audit_event}"
            audit_sequence = details.get("audit_sequence")
            audit_hash = details.get("audit_hash")
            audit_prev_hash = details.get("audit_prev_hash")
            parts = [f"PCU selector audit {audit_event}",
                     f"source={details.get('audit_source') or '—'}"]
            if details.get("transaction_id"):
                parts.append(f"transaction={details.get('transaction_id')}")
            if details.get("action"):
                parts.append(f"action={details.get('action')}")
            if details.get("selector") is not None:
                parts.append(f"selector={details.get('selector')}")
            if details.get("outcome"):
                parts.append(f"outcome={details.get('outcome')}")
            if details.get("stage"):
                parts.append(f"stage={details.get('stage')}")
            if details.get("write_acknowledged") is not None:
                parts.append(
                    f"acknowledged={details.get('write_acknowledged')}")
            if details.get("outcome_unknown") is not None:
                parts.append(f"outcome_unknown={details.get('outcome_unknown')}")
            if details.get("restoration_verified") is not None:
                parts.append(
                    f"restoration_verified={details.get('restoration_verified')}")
            if details.get("error_category"):
                parts.append(f"error_category={details.get('error_category')}")
            message = " · ".join(parts)
            observed_value = details.get("outcome") or details.get("stage")
            for key in (
                    "audit_contract", "audit_event", "audit_sequence",
                    "audit_hash", "audit_prev_hash", "audit_source",
                    "transaction_id", "action", "selector", "outcome",
                    "write_acknowledged", "outcome_unknown",
                    "definitely_not_transmitted", "serial_write_attempted",
                    "readback_raw_words", "readback_match", "stage",
                    "selector_raw_words", "selector_matches_original",
                    "identity_matches_original", "restoration_required",
                    "restoration_verified", "error_category", "error"):
                if key in details:
                    projected_details[key] = details.get(key)
            metadata.update({
                "audit_sequence": audit_sequence,
                "audit_hash": audit_hash,
                "audit_prev_hash": audit_prev_hash,
                "audit_event": audit_event,
                "audit_source": details.get("audit_source"),
            })
        elif name.startswith("pcu_"):
            category = "pcu"
            source = ("PCU commissioning" if "restoration" in name else
                      "PCU acquisition")
            event_type = name
            if name == "pcu_investigation_queued":
                message = (f"PCU investigation queued · transaction "
                           f"{details.get('transaction_id') or '—'} · "
                           f"{'offline' if details.get('offline', True) else 'live'}")
            elif name == "pcu_investigation_completed":
                message = (f"PCU investigation completed · outcome="
                           f"{details.get('outcome')} · restoration_verified="
                           f"{details.get('restoration_verified')}")
            elif name == "pcu_investigation_failed":
                message = (f"PCU investigation failed · outcome="
                           f"{details.get('outcome')} · errors={len(details.get('errors') or [])}")
            elif name == "pcu_restoration_required":
                message = "PCU selector restoration required (durable obligation pending)"
            elif name == "pcu_selector_inconsistent":
                message = "PCU selector readback inconsistent before/after measurement"
            elif name == "pcu_dual_scheduler_blocked":
                message = f"Automatic PCU scheduler blocked: {details.get('reason')}"
            else:
                message = _remote_message_title(name)
            observed_value = details.get("outcome") or details.get("reason")
        elif name in ("block_communication_changed", "block_initial_unavailable"):
            block = details.get("block") or "block"
            classification = classify_transport_failure(
                "local_acquisition_gateway",
                details.get("error_category"),
                details.get("error") or "", device=device)
            category = classification["category"]
            source = classification["source"]
            event_type = classification["event_type"]
            severity = classification["severity"]
            outcome = str(details.get("outcome") or "")
            previous_outcome = details.get("previous_outcome")
            display_error = display_transport_error_text(
                details.get("error"))
            if outcome == "success":
                # Recovery transitions are healthy operational successes, not
                # warning communication failures.
                event_type = "communication_restored"
                severity = "SUCCESS"
                message = (f"{block} communication restored"
                           + (f" ({previous_outcome} → success)"
                              if previous_outcome else ""))
                verification = "observed_readback"
            elif name == "block_initial_unavailable":
                message = (f"{block} initially unavailable: "
                           f"{details.get('error_category') or outcome}")
                if display_error:
                    message += f" · {display_error}"
            else:
                message = (f"{block} communication changed: "
                           f"{previous_outcome} → {outcome}")
                if display_error:
                    message += f" · {display_error}"
                verification = "observed_failed_request"
            register_address = details.get("address")
            aggregation_key = (
                f"remote_comm:{device_id}:{event_type}:{block}:"
                f"{details.get('address')}")
            observation_ts = details.get("response_received_at") or details.get(
                "generated_at") or timestamp
            metadata.update({
                "block_name": block,
                "failure_layer": classification["failure_layer"],
                "transport_path": classification["transport_path"],
                "outcome": details.get("outcome"),
                "previous_outcome": details.get("previous_outcome"),
                "error_category": details.get("error_category"),
                "error": details.get("error"),
                "display_error": display_error or None,
                "technical_error_preserved": bool(details.get("error")),
                "snapshot_sequence": details.get("snapshot_sequence"),
                "request_started_at": details.get("request_started_at"),
                "response_received_at": details.get("response_received_at"),
            })
            previous_value = details.get("previous_outcome")
            observed_value = details.get("outcome")
        elif name == "state_or_protection_changed":
            block = str(details.get("block") or "")
            raw_words = details.get("raw_words")
            previous_raw = details.get("previous_raw_words")
            observation_ts = details.get("response_received_at") or details.get(
                "generated_at") or timestamp
            if block == "bms_alarms":
                category, source, event_type, severity = (
                    "battery_bms", "BMS", "bms_alarm_word_changed", "WARNING")
                message = (f"BMS alarm register changed {previous_raw} → {raw_words} "
                           "(raw words preserved; bit meanings unresolved)")
            elif block == "bms_realtime":
                category, source, event_type, severity = (
                    "battery_bms", "BMS", "bms_protection_word_changed", "WARNING")
                message = (f"BMS protection words changed {previous_raw} → "
                           f"{raw_words} (raw words preserved)")
            elif block.startswith("fault_words"):
                category, source, event_type, severity = (
                    "faults_protection", "Inverter",
                    "inverter_fault_word_changed", "WARNING")
                message = (f"Inverter {block} changed {previous_raw} → {raw_words} "
                           "(raw words preserved; see decoded fault evidence)")
            elif block in _LOCAL_CONFIG_BLOCKS:
                category, source, event_type, severity, label, unit, address = \
                    _LOCAL_CONFIG_BLOCKS[block]
                message = (f"Observed {label} changed: {previous_raw} → {raw_words} "
                           "(raw words preserved)")
                register_address = address
            else:
                category, source, event_type, severity = (
                    "system", "Omarchy local acquisition",
                    "configuration_block_changed", "INFO")
                message = (f"{block or 'configuration block'} changed "
                           f"{previous_raw} → {raw_words}")
            previous_value = previous_raw
            observed_value = raw_words
            metadata.update({
                "block_name": block,
                "address": details.get("address"),
                "count": details.get("count"),
                "failure_layer": "firmware_readback",
                "snapshot_sequence": details.get("snapshot_sequence"),
                "request_started_at": details.get("request_started_at"),
                "response_received_at": details.get("response_received_at"),
                "raw_words": raw_words,
                "previous_raw_words": previous_raw,
                "raw_evidence_preserved": True,
            })
        elif name == "measurement_changed":
            channel = str(details.get("channel") or "")
            observation_ts = details.get("response_received_at") or details.get(
                "generated_at") or timestamp
            category = "inverter"
            source = "Inverter"
            event_type = "inverter_operating_state_changed"
            previous_value = details.get("previous_value")
            observed_value = details.get("value")
            message = (f"Operating state readback changed: {previous_value} → "
                       f"{observed_value}")
            metadata.update({
                "channel": channel,
                "failure_layer": "firmware_readback",
                "snapshot_sequence": details.get("snapshot_sequence"),
                "unit": details.get("unit"),
            })
        else:
            message = _remote_message_title(name)
            if details.get("reason"):
                message += f": {details.get('reason')}"
        events.append(make_event(
            event_id=event_id,
            event_type=event_type,
            message=message,
            category=category,
            severity=severity,
            source=source,
            provenance="local_acquisition",
            timestamp_utc=timestamp,
            observation_timestamp=observation_ts,
            ingestion_timestamp=received,
            device_id=device_id if device_id else None,
            device_name=device_name if device_id else None,
            previous_value=previous_value,
            observed_value=observed_value,
            unit=details.get("unit") if isinstance(details, Mapping) else None,
            register_address=register_address,
            function_code=function_code,
            verification_status=verification,
            evidence_reference=(
                f"omarchy_local_acquisition:events:{sequence or 'na'}:"
                f"{chain_hash[:16] or 'nohash'}"),
            metadata=metadata,
            details=projected_details,
            aggregation_key=aggregation_key,
        ))
    return events


_EMS_EVENT_OVERRIDES = {
    "controller_started": ("system", "controller", "success", "Controller started"),
    "controller_stopped": ("system", "controller", "info", "Controller stopped"),
    "communication_lost": ("communication", "communication", "warning",
                           "EMS controller communication lost"),
    "communication_recovered": ("communication", "communication", "success",
                                "EMS controller communication recovered"),
    "autonomous_communication_lost": ("communication", "communication", "warning",
                                      "Autonomous supervision communication lost"),
    "autonomous_communication_recovered": ("communication", "communication", "success",
                                           "Autonomous supervision communication recovered"),
    "status_changed": ("system", "controller", "info", "Controller status changed"),
    "desired_configuration_updated": ("control", "configuration", "info",
                                      "EMS desired configuration changed"),
    "ems_profile_transferred": ("control", "configuration", "info",
                                "EMS profile transferred"),
    "state_persistence_failed": ("storage", "controller", "warning",
                                 "EMS controller state persistence failed"),
}
_EMS_CONTROL_EVENTS = {
    "autonomous_original_snapshot_persisted",
    "autonomous_ownership_acquired", "autonomous_ownership_released",
    "autonomous_ownership_release_failed", "autonomous_gateway_ownership_already_lost",
    "autonomous_command_transaction_reserved", "autonomous_command_transaction_released",
    "autonomous_command_transaction_blocked", "autonomous_command_verified",
    "autonomous_command_refused", "autonomous_write_outcome_uncertain_no_retry",
    "supervised_commissioning_attempt_started", "autonomous_handover_failed",
    "autonomous_start_blocked", "autonomous_activation_failed",
    "autonomous_ems_activated", "supervised_ems_activated",
    "autonomous_manual_transfer_activated", "autonomous_ems_paused",
    "autonomous_manual_handover_ready", "autonomous_restoration_ownership_conflict",
    "autonomous_restoration_failed", "autonomous_restoration_verified",
    "supervised_monitoring_blocked", "supervised_prewrite_snapshot_ignored",
    "external_operator_change_detected", "autonomous_yielded_to_manual_ownership",
    "autonomous_supervision_blocked", "autonomous_recovery_verified",
    "autonomous_write_reconciled_read_only", "autonomous_writes_stopped",
    "inverter_restart_or_state_transition_detected",
}
_EMS_SOURCE_OVERRIDES = {
    "snapshot_unavailable": "Snapshot", "snapshot_stale": "Snapshot",
    "snapshot_invalid_response": "Snapshot", "snapshot_auth_error": "Snapshot",
    "gateway_unavailable": "Gateway", "gateway_timeout": "Gateway",
    "gateway_busy": "Gateway", "timeout": "Serial",
    "connection_lost": "SSH tunnel", "connection_error": "SSH tunnel",
}


def _project_ems_controller_events(
        rows: Iterable[Mapping[str, Any]], *, device_id: str | None,
        device_name: str | None, received_at: Any) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        sequence = raw.get("sequence")
        chain_hash = str(raw.get("hash") or "")
        timestamp = raw.get("timestamp")
        if not timestamp:
            continue
        event_id = (f"ems_controller:{sequence or 'na'}:"
                    f"{chain_hash[:16] or 'nohash'}")
        received = received_at(event_id)
        name = str(raw.get("event") or "ems_controller_event")
        details = raw.get("details") if isinstance(raw.get("details"), Mapping) else {}
        severity = _remote_severity(raw)
        event_device = details.get("device_id") or device_id
        category = "control"
        source = "EMS controller"
        event_type = name
        message = _remote_message_title(name)
        aggregation_key = None
        verification = "observed_event"
        metadata: dict[str, Any] = {
            "source_system": "ems_controller",
            "remote_sequence": sequence,
            "remote_hash": chain_hash or None,
            "remote_prev_hash": raw.get("prev_hash"),
            "remote_contract": raw.get("contract"),
            "remote_service_version": raw.get("service_version"),
            "remote_event": name,
            "remote_details": dict(details),
            "reception_metadata_persistence":
                "ram_only_between_viewer_restarts",
        }
        previous_value = None
        observed_value = None
        if name in _EMS_EVENT_OVERRIDES:
            category, kind, sev_default, title = _EMS_EVENT_OVERRIDES[name]
            event_type = f"ems_controller_{name}"
            severity = _remote_severity(raw, sev_default.upper())
            if name in ("communication_lost", "autonomous_communication_lost"):
                cat = str(details.get("category") or "")
                source = _EMS_SOURCE_OVERRIDES.get(cat)
                if source is None:
                    cls = classify_transport_failure(
                        "ems_controller_client", cat,
                        details.get("message") or "")
                    source = cls["source"]
                    category = cls["category"]
                    event_type = f"ems_controller_{cls['event_type']}"
                    metadata["failure_layer"] = cls["failure_layer"]
                    metadata["transport_path"] = cls["transport_path"]
                else:
                    metadata["failure_layer"] = {
                        "Snapshot": "snapshot", "Gateway": "gateway",
                        "Serial": "serial", "SSH tunnel": "ssh",
                    }.get(source, "communication")
                    if source == "Snapshot":
                        category = "communication"
                    elif source in ("Gateway", "SSH tunnel"):
                        category = "gateway_transport"
                    else:
                        category = "communication"
                    metadata["source_category"] = cat
                message = (f"EMS controller {title.lower()}: "
                           f"{cat or 'communication error'}"
                           + (f" · {details.get('message')}" if details.get("message") else ""))
                aggregation_key = (f"remote_comm:ems_controller:{event_type}:"
                                   f"{cat}:{details.get('message')}")
            elif name == "status_changed":
                message = (f"Controller status changed: overall="
                           f"{details.get('overall_status')} · configuration="
                           f"{details.get('configuration_status')}")
                observed_value = {
                    "overall_status": details.get("overall_status"),
                    "configuration_status": details.get("configuration_status"),
                }
            elif name == "desired_configuration_updated":
                previous_value = details.get("previous")
                observed_value = details.get("desired")
                message = str(details.get("message") or
                              f"EMS desired configuration changed: {previous_value} → {observed_value}")
            elif name == "ems_profile_transferred":
                message = ("EMS profile transferred to controller desired reference"
                           + (f" · {details.get('reason')}" if details.get("reason") else ""))
            elif name == "state_persistence_failed":
                category = "storage"
                source = "EMS controller"
                message = (f"EMS controller state persistence failed: "
                           f"{details.get('error') or 'unknown error'}")
            else:
                if details.get("message"):
                    message = str(details.get("message"))
                elif name == "communication_recovered":
                    message = "EMS controller communication recovered"
                elif name == "communication_lost":
                    message = "EMS controller communication lost"
            metadata["event_group"] = kind
        elif name in _EMS_CONTROL_EVENTS:
            category = "control"
            source = "EMS controller"
            event_type = name
            if name in ("autonomous_restoration_verified", "autonomous_recovery_verified",
                        "autonomous_ems_activated", "autonomous_command_verified"):
                severity = "SUCCESS"
            elif any(token in name for token in ("failed", "blocked", "uncertain",
                                                 "conflict")):
                severity = _remote_severity(raw, "ERROR") if raw.get("severity") else "ERROR"
            else:
                severity = _remote_severity(raw, "INFO")
            detail_message = details.get("message") or details.get("reason")
            if detail_message:
                message = f"{_remote_message_title(name)}: {detail_message}"
            else:
                message = _remote_message_title(name)
            if details.get("state"):
                message += f" · state={details.get('state')}"
            if name in ("autonomous_communication_lost",) and details.get("category"):
                metadata["source_category"] = details.get("category")
        else:
            source = "EMS controller"
            message = _remote_message_title(name)
            if details.get("message") or details.get("reason"):
                message += f": {details.get('message') or details.get('reason')}"
        events.append(make_event(
            event_id=event_id,
            event_type=event_type,
            message=message,
            category=category,
            severity=severity,
            source=source,
            provenance="ems_controller",
            timestamp_utc=timestamp,
            observation_timestamp=timestamp,
            ingestion_timestamp=received,
            device_id=event_device,
            device_name=(device_name if event_device == device_id else
                         details.get("device_id")),
            previous_value=previous_value,
            observed_value=observed_value,
            verification_status=verification,
            evidence_reference=(
                f"ems_controller:events:{sequence or 'na'}:"
                f"{chain_hash[:16] or 'nohash'}"),
            metadata=metadata,
            details={"remote_details": dict(details)},
            aggregation_key=aggregation_key,
        ))
    return events


def _sequence_gap_summary(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    sequences = sorted({
        int(row.get("sequence")) for row in rows
        if isinstance(row, Mapping) and
        isinstance(row.get("sequence"), int) and
        not isinstance(row.get("sequence"), bool)
    })
    gaps = []
    for previous, current in zip(sequences, sequences[1:]):
        if current > previous + 1:
            gaps.append({"after_sequence": previous, "before_sequence": current,
                         "missing_count": current - previous - 1})
    return {
        "oldest_sequence": sequences[0] if sequences else None,
        "newest_sequence": sequences[-1] if sequences else None,
        "sequence_gaps": gaps,
        "pruned_before_retained": bool(sequences and sequences[0] > 1),
    }


def _aggregate_projected_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not events:
        return events
    ordered = sorted(events, key=_sort_key)
    result: list[dict[str, Any]] = []
    active: dict[str, dict[str, Any]] = {}
    for event in ordered:
        key = event.get("aggregation_key")
        window = float((event.get("metadata") or {}).get(
            "aggregation_window_s") or AGGREGATION_WINDOW_S)
        existing = active.get(key) if key else None
        current_ts = parse_timestamp(event.get("timestamp_utc"))
        existing_ts = parse_timestamp(
            existing.get("last_occurrence_utc")) if existing else None
        if existing is not None and current_ts is not None and \
                existing_ts is not None and \
                0 <= (current_ts - existing_ts).total_seconds() <= window:
            count = int(existing.get("occurrence_count") or 1) + 1
            meta = existing.setdefault("metadata", {})
            base_message = meta.get("base_message") or existing.get("message")
            existing["occurrence_count"] = count
            existing["last_occurrence_utc"] = event.get("timestamp_utc")
            existing["message"] = f"{base_message} (repeated {count} times)"
            meta["base_message"] = base_message
            meta["occurrence_count"] = count
            meta["last_occurrence_utc"] = event.get("timestamp_utc")
            ids = meta.setdefault("aggregated_event_ids", [existing.get("event_id")])
            if len(ids) < 100:
                ids.append(event.get("event_id"))
            continue
        meta = event.setdefault("metadata", {})
        meta["base_message"] = event.get("message")
        meta["occurrence_count"] = 1
        meta["first_occurrence_utc"] = event.get("timestamp_utc")
        meta["last_occurrence_utc"] = event.get("timestamp_utc")
        result.append(event)
        if key:
            active[key] = event
    return result


def _local_snapshot_interface_for_events(device: Any):
    interfaces = tuple(getattr(device, "interfaces", ()) or ())
    active_id = getattr(device, "active_interface", None)
    candidates = [
        interface for interface in interfaces
        if getattr(interface, "enabled", False) and
        getattr(interface, "transport", None) == "shared_snapshot"
    ]
    if active_id:
        for interface in candidates:
            if getattr(interface, "id", None) == active_id:
                return interface
    if candidates:
        return candidates[0]
    if getattr(device, "transport", None) == "shared_snapshot":
        return device
    return None


def _remote_source_status(
        key: str, label: str, *, status: str, available: bool,
        rows: list[Mapping[str, Any]] | None = None,
        error: str | None = None, note: str | None = None,
        fetched_at: str | None = None, bounded_limit: int | None = None,
        extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    rows = list(rows or [])
    times = [str(row.get("timestamp")) for row in rows
             if isinstance(row, Mapping) and row.get("timestamp")]
    result = {
        "source": key,
        "label": label,
        "status": status,
        "available": bool(available),
        "event_count": len(rows),
        "oldest_occurrence_utc": min(times) if times else None,
        "newest_occurrence_utc": max(times) if times else None,
        "bounded_limit": bounded_limit,
        "truncated_by_limit": bool(
            bounded_limit is not None and len(rows) >= bounded_limit),
        "last_attempt_utc": fetched_at or _now_iso(),
        "error": redact_text(str(error)) if error else None,
        "note": note,
    }
    result.update(_sequence_gap_summary(rows))
    if extra:
        result.update(extra)
    return result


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
    persisted_range = {"oldest": None, "newest": None, "count": 0}
    store_error = None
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
                persisted_range = store.range()
                truncated = truncated or persisted_truncated
                for event in persisted:
                    persisted_ids.add(event["event_id"])
                    events_by_id[event["event_id"]] = event
            finally:
                store.close()
        except (sqlite3.Error, OSError) as exc:
            truncated = True
            store_error = redact_text(f"{type(exc).__name__}: {exc}")
    audit_sessions: dict[str, str] = {}
    if export_all:
        audit_events, audit_error = _load_audit_events_with_status(
            runtime, selected_devices, start, end)
    else:
        audit_events, audit_sessions, audit_error = \
            _load_audit_events_compact_with_status(
                runtime, selected_devices, start, end)
    for event in audit_events:
        if event["event_id"] not in persisted_ids:
            events_by_id.setdefault(event["event_id"], event)
    derived, derived_truncated = derive_observed_events_with_status(
        runtime, selected_devices, start, end)
    truncated = truncated or derived_truncated
    for event in derived:
        if event["event_id"] not in persisted_ids:
            events_by_id.setdefault(event["event_id"], event)
    remote_events: list[dict[str, Any]] = []
    remote_statuses: list[dict[str, Any]] = []
    if service is not None and hasattr(service, "remote_events"):
        try:
            remote_events, remote_statuses = service.remote_events(runtime)
        except Exception as exc:
            remote_statuses = [_remote_source_status(
                "remote_sources", "Retained remote sources",
                status="unavailable", available=False, rows=[],
                error=f"{type(exc).__name__}: {exc}",
                note="Retained remote event history could not be retrieved.")]
    for event in remote_events:
        if event["event_id"] not in persisted_ids:
            events_by_id.setdefault(event["event_id"], event)
    source_statuses: list[dict[str, Any]] = []
    audit_path = _audit_path(runtime)
    source_statuses.append({
        "source": "operational_store",
        "label": "Viewer operational System Log store",
        "status": "available" if store_error is None else "unavailable",
        "available": store_error is None,
        "event_count": persisted_count,
        "oldest_occurrence_utc": persisted_range.get("oldest"),
        "newest_occurrence_utc": persisted_range.get("newest"),
        "last_attempt_utc": _now_iso(),
        "error": store_error,
        "note": "Bounded retained Viewer operational events; no measurement logging.",
    })
    audit_configured = audit_path.is_file()
    audit_available = audit_configured and audit_error is None
    audit_status = (
        "not_configured" if not audit_configured else
        "available" if audit_available else "unavailable")
    source_statuses.append({
        "source": "audit_chains",
        "label": "Hash-chained control / physical command audit",
        "status": audit_status,
        "available": audit_available,
        "event_count": len(audit_events),
        "last_attempt_utc": _now_iso(),
        "error": audit_error,
        "note": "Immutable command/physical audit projected read-only at query time.",
    })
    source_statuses.append({
        "source": "gateway_command_audit",
        "label": "Gateway communication / command audit",
        "status": audit_status,
        "available": audit_available,
        "event_count": len(audit_events),
        "last_attempt_utc": _now_iso(),
        "error": audit_error,
        "note": ("Hash-chained control/physical command audit and Viewer-observed "
                 "gateway/serial/SSH communication events are integrated; separate "
                 "gateway process internal logs are not streamed."),
    })
    source_statuses.append({
        "source": "viewer",
        "label": "Viewer application and API",
        "status": "available" if store_error is None else "unavailable",
        "available": store_error is None,
        "event_count": sum(1 for event in events_by_id.values()
                           if event.get("source") == "Viewer"),
        "last_attempt_utc": _now_iso(),
        "error": store_error,
        "note": "Viewer lifecycle/API failures and application events.",
    })
    source_statuses.append({
        "source": "observed_evidence",
        "label": "Existing measurement / auxiliary evidence",
        "status": "available",
        "available": True,
        "event_count": len(derived),
        "truncated_by_limit": bool(derived_truncated),
        "last_attempt_utc": _now_iso(),
        "error": None,
        "note": "Derived transitions from existing persisted evidence only.",
    })
    source_statuses.append({
        "source": "gateway_internal_log",
        "label": "Gateway process internal log",
        "status": "limited_history",
        "available": False,
        "event_count": 0,
        "last_attempt_utc": _now_iso(),
        "error": None,
        "note": ("Separate gateway process internal logs are not streamed; "
                 "gateway communication effects and the hash-chained command "
                 "audit are integrated instead."),
    })
    source_statuses.extend(remote_statuses)
    history_gaps: list[dict[str, Any]] = []
    seen_gap_keys: set[tuple[Any, str]] = set()
    for status in source_statuses:
        source_key = status.get("source")
        gap_owner = status.get("gap_owner") or source_key
        label = status.get("label") or source_key
        def add_gap(kind: str, **fields) -> None:
            key = (gap_owner, kind)
            if key in seen_gap_keys:
                return
            seen_gap_keys.add(key)
            history_gaps.append({
                "source": gap_owner, "label": label, "kind": kind,
                **fields,
            })
        if status.get("status") == "unavailable":
            add_gap("unavailable_history", severity="warning",
                    classification="acquisition_failure",
                    message=status.get("error") or status.get("note") or
                    "History unavailable")
        if status.get("truncated_by_limit"):
            available = bool(status.get("available")) and not status.get("error")
            add_gap(
                "bounded_retention_gap",
                severity="info" if available else "warning",
                classification=("retention_boundary" if available else
                                "acquisition_failure"),
                retention_only=available, acquisition_failure=not available,
                message=(f"Remote history retrieval is bounded "
                         f"({status.get('truncated_reason') or 'bounded cap'}; "
                         f"limit {status.get('bounded_limit')} retained events); "
                         "this is a retention/retrieval window boundary, not a "
                         "live acquisition failure. Older retained events "
                         "require narrower retrieval or pagination."))
        if status.get("sequence_gaps"):
            add_gap("sequence_gap", severity="warning",
                    classification="event_sequence_gap",
                    message=(f"Retained event sequence gaps: "
                             f"{len(status.get('sequence_gaps'))} gap(s)"))
        if status.get("pruned_before_retained"):
            add_gap(
                "earlier_history_retention", severity="info",
                classification="retention_boundary", retention_only=True,
                acquisition_failure=False,
                message=(f"Retained event log begins at sequence "
                         f"{status.get('oldest_sequence')}; earlier events "
                         "were rotated/pruned by the retention window, not a "
                         "live acquisition failure."))
        if status.get("status") == "limited_history":
            add_gap("limited_history", severity="info",
                    classification="limited_history",
                    message=status.get("note") or "Source provides limited history")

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

    def presentation_event(event: Mapping[str, Any]) -> dict[str, Any]:
        item = dict(event)
        cleaned = clean_display_message(item.get("message"),
                                        item.get("source"))
        if cleaned != item.get("message"):
            item["message"] = cleaned
            meta = dict(item.get("metadata") or {})
            meta["message_display_normalized"] = True
            item["metadata"] = meta
        return item
    events = [presentation_event(event)
              for event in events_by_id.values() if in_scope(event)]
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
    if not export_all and audit_sessions and page_events:
        wanted_by_session: dict[str, set[str]] = {}
        for event in page_events:
            event_id = event.get("event_id")
            session_id = audit_sessions.get(event_id)
            if session_id:
                wanted_by_session.setdefault(session_id, set()).add(event_id)
        if wanted_by_session:
            hydrated = _hydrate_audit_events(
                runtime, selected_devices, start, end, wanted_by_session)
            if hydrated:
                page_events = [
                    presentation_event(hydrated[event["event_id"]])
                    if event.get("event_id") in hydrated else event
                    for event in page_events]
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
        "source_status": source_statuses,
        "history_gaps": history_gaps,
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
                 "is made by opening, filtering or exporting this view. "
                 "Viewer remote reception metadata and projection cache are "
                 "RAM-only between Viewer restarts."),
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
        self._remote_cache: dict[str, dict[str, Any]] = {}
        self._remote_received: OrderedDict[str, str] = OrderedDict()
        self._remote_published: OrderedDict[str, None] = OrderedDict()
        self._remote_last_poll_mono: float | None = None
        self._remote_stream_states: OrderedDict[str, dict[str, Any]] = OrderedDict()

    # ---- retained remote event projection (RAM-only, no duplicate store) --
    def _remote_stream_state(self, key: str) -> dict[str, Any]:
        with self._lock:
            state = self._remote_stream_states.get(key)
            if state is None:
                state = {
                    "last_sequence": None,
                    "initialized": False,
                    "sequence_gaps": [],
                    "pruned_before_retained": False,
                    "last_poll_utc": None,
                    "last_success_utc": None,
                    "last_error": None,
                    "catch_up_pending": False,
                    "pages_last_poll": 0,
                    "rows_last_poll": 0,
                    "reception_metadata_persistence":
                        "ram_only_between_viewer_restarts",
                }
                self._remote_stream_states[key] = state
            self._remote_stream_states.move_to_end(key)
            while len(self._remote_stream_states) > REMOTE_STREAM_STATE_MAX_SOURCES:
                self._remote_stream_states.popitem(last=False)
            return state

    def _record_stream_gap(self, state: dict[str, Any],
                           after_sequence: int, before_sequence: int) -> None:
        missing = int(before_sequence) - int(after_sequence) - 1
        if missing <= 0:
            return
        gap = {"after_sequence": int(after_sequence),
               "before_sequence": int(before_sequence),
               "missing_count": missing}
        gaps = state.setdefault("sequence_gaps", [])
        if gap not in gaps:
            gaps.append(gap)
            if len(gaps) > REMOTE_STREAM_MAX_GAPS:
                del gaps[:-REMOTE_STREAM_MAX_GAPS]

    def _merge_stream_status(self, key: str,
                             status: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self._remote_stream_states.get(key)
            if state is None:
                return status
            state = dict(state)
            state_gaps = list(state.get("sequence_gaps") or [])
        gaps = list(status.get("sequence_gaps") or [])
        for gap in state_gaps:
            if gap not in gaps:
                gaps.append(gap)
        gaps.sort(key=lambda item: (
            int(item.get("after_sequence") or 0),
            int(item.get("before_sequence") or 0)))
        if gaps:
            status["sequence_gaps"] = gaps
        if state.get("pruned_before_retained"):
            status["pruned_before_retained"] = True
        status["stream_cursor_sequence"] = state.get("last_sequence")
        status["stream_catch_up_pending"] = bool(state.get("catch_up_pending"))
        status["stream_last_poll_utc"] = state.get("last_poll_utc")
        status["reception_metadata_persistence"] = (
            "ram_only_between_viewer_restarts")
        status["stream_state_persistence"] = (
            "ram_only_between_viewer_restarts")
        if state.get("last_error"):
            status["stream_last_error"] = state.get("last_error")
        return status

    @staticmethod
    def _delta_rows(rows: Iterable[Any], cursor: int) -> list[dict[str, Any]]:
        """Return valid retained rows strictly after cursor in sequence order."""
        by_sequence: dict[int, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            sequence = row.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int):
                continue
            if sequence <= cursor or sequence in by_sequence:
                continue
            by_sequence[sequence] = dict(row)
        return [by_sequence[sequence] for sequence in sorted(by_sequence)]

    def _fetch_local_delta_page(self, device: Any, *,
                                after_sequence: int | None,
                                limit: int,
                                before_sequence: int | None = None
                                ) -> list[Mapping[str, Any]]:
        interface = _local_snapshot_interface_for_events(device)
        if interface is None:
            raise RuntimeError("no shared_snapshot interface with retained events")
        token_file = getattr(interface, "token_file", None)
        if not token_file:
            raise RuntimeError("owner-only snapshot/events token file is not configured")
        from ari_sofar.local_acquisition.client import SnapshotClient
        client = SnapshotClient(
            getattr(interface, "address", None) or "127.0.0.1",
            port=int(getattr(interface, "port", None) or 18082),
            token_file=token_file,
            use_tls=bool(getattr(interface, "use_tls", False)),
            ca_file=getattr(interface, "ca_file", None),
            network_timeout_s=float(
                getattr(interface, "network_timeout_s", 4.0) or 4.0),
            expected_device_id=device.id)
        try:
            payload = client.fetch_events(
                limit=int(limit), after_sequence=after_sequence,
                before_sequence=before_sequence, newest_first=False)
        finally:
            client.close()
        if not isinstance(payload, Mapping):
            raise RuntimeError("events response must be a JSON object")
        return [row for row in (payload.get("events") or [])
                if isinstance(row, Mapping)]

    def _fetch_ems_delta_page(self, runtime, *,
                              after_sequence: int | None,
                              limit: int,
                              before_sequence: int | None = None
                              ) -> list[Mapping[str, Any]]:
        proxy = getattr(runtime, "ems_controller_proxy", None)
        config = getattr(proxy, "config", None) if proxy is not None else None
        if proxy is None or not getattr(config, "enabled", False) or \
                not hasattr(proxy, "events_payload"):
            raise RuntimeError("EMS controller event proxy is not configured")
        kwargs: dict[str, Any] = {"limit": int(limit)}
        if after_sequence is not None:
            kwargs["after_sequence"] = int(after_sequence)
        if before_sequence is not None:
            kwargs["before_sequence"] = int(before_sequence)
        payload = proxy.events_payload(**kwargs)
        if not isinstance(payload, Mapping) or payload.get("online") is not True:
            error = None
            if isinstance(payload, Mapping):
                err = payload.get("error")
                error = (err.get("message") if isinstance(err, Mapping)
                         else str(err or "EMS controller event history unavailable"))
            raise RuntimeError(error or "EMS controller event history unavailable")
        return [row for row in (payload.get("events") or [])
                if isinstance(row, Mapping)]

    def _commit_stream_state(self, key: str, state: Mapping[str, Any]) -> None:
        with self._lock:
            live = self._remote_stream_state(key)
            live.clear()
            live.update(state)

    def _collect_retained_pages(self, *, fetcher) -> tuple[
            list[Mapping[str, Any]], dict[str, Any]]:
        """Fetch all retained events with bounded cursor pagination.

        The first call uses the existing unflagged newest-page semantics so
        the common small-history path stays one request and existing callers
        remain compatible.  When that page is full, earlier/forward pages are
        recovered with the existing ``after_sequence`` cursor until the full
        retained range is covered (a short/empty page or cursor reaching the
        oldest sequence in the initial newest page), or an explicit
        page/event cap is hit.  Any cap hit, no-progress/duplicate full page
        or invalid full page is reported as a truncated boundary rather than
        treated as complete; collected rows are returned in ascending sequence
        order.  At the exact event cap a one-row confirmation probe
        distinguishes a complete retained range from genuinely older omitted
        rows.
        """
        collected_by_sequence: dict[int, Mapping[str, Any]] = {}
        pages = 0
        last_page_full = False
        truncated_reason: str | None = None
        initial_min: int | None = None
        probe_fetched = False

        def _valid_rows(rows: list[Any], *, after: int | None
                        ) -> list[tuple[int, Mapping[str, Any]]]:
            page_seen: set[int] = set()
            valid: list[tuple[int, Mapping[str, Any]]] = []
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                sequence = row.get("sequence")
                if isinstance(sequence, bool) or \
                        not isinstance(sequence, int) or sequence < 0:
                    continue
                if after is not None and sequence <= after:
                    continue
                if sequence in page_seen:
                    continue
                page_seen.add(sequence)
                valid.append((sequence, row))
            valid.sort(key=lambda item: item[0])
            return valid

        if REMOTE_ONDEMAND_MAX_PAGES <= 0 or \
                REMOTE_ONDEMAND_MAX_EVENTS <= 0:
            return [], {
                "page_limit": REMOTE_ONDEMAND_PAGE_LIMIT,
                "pages_fetched": 0,
                "max_pages": REMOTE_ONDEMAND_MAX_PAGES,
                "max_events": REMOTE_ONDEMAND_MAX_EVENTS,
                "cursor_field": "after_sequence",
                "complete": False,
                "truncated_reason": "event_cap",
                "last_page_full": False,
                "probe_fetched": False,
            }
        rows = list(fetcher(
            after_sequence=None, before_sequence=None,
            limit=REMOTE_ONDEMAND_PAGE_LIMIT))
        pages = 1
        last_page_full = len(rows) >= REMOTE_ONDEMAND_PAGE_LIMIT
        valid = _valid_rows(rows, after=None)
        for sequence, row in valid:
            if len(collected_by_sequence) >= REMOTE_ONDEMAND_MAX_EVENTS:
                truncated_reason = "event_cap"
                break
            collected_by_sequence[sequence] = row
        if valid:
            initial_min = min(sequence for sequence, _row in valid)
        if last_page_full and not valid:
            truncated_reason = "invalid_full_page"
        elif truncated_reason is None and last_page_full:
            forward_cursor = 0
            while (pages < REMOTE_ONDEMAND_MAX_PAGES and
                   len(collected_by_sequence) < REMOTE_ONDEMAND_MAX_EVENTS):
                page_rows = list(fetcher(
                    after_sequence=forward_cursor,
                    before_sequence=None,
                    limit=REMOTE_ONDEMAND_PAGE_LIMIT))
                pages += 1
                last_page_full = (
                    len(page_rows) >= REMOTE_ONDEMAND_PAGE_LIMIT)
                page_valid = _valid_rows(page_rows, after=forward_cursor)
                if not page_valid:
                    if last_page_full:
                        truncated_reason = "no_progress_full_page"
                    break
                raw_max = max(sequence for sequence, _row in page_valid)
                for sequence, row in page_valid:
                    if sequence in collected_by_sequence:
                        continue
                    if len(collected_by_sequence) >= \
                            REMOTE_ONDEMAND_MAX_EVENTS:
                        truncated_reason = "event_cap"
                        break
                    collected_by_sequence[sequence] = row
                if truncated_reason == "event_cap":
                    break
                if raw_max <= forward_cursor:
                    if last_page_full:
                        truncated_reason = "no_progress_full_page"
                    break
                forward_cursor = raw_max
                if not last_page_full:
                    break
                if pages >= REMOTE_ONDEMAND_MAX_PAGES and (
                        initial_min is None or
                        forward_cursor < initial_min - 1):
                    truncated_reason = "page_cap"
                    break
            if truncated_reason is None and \
                    pages >= REMOTE_ONDEMAND_MAX_PAGES and last_page_full and \
                    (initial_min is None or
                     forward_cursor < initial_min - 1):
                truncated_reason = "page_cap"
            if truncated_reason is None and \
                    len(collected_by_sequence) >= \
                    REMOTE_ONDEMAND_MAX_EVENTS and last_page_full:
                # The last page was full at the event cap; confirm whether
                # any additional retained row exists after the highest
                # collected sequence before declaring truncation/complete.
                max_collected = max(collected_by_sequence)
                probe = list(fetcher(
                    after_sequence=max_collected,
                    before_sequence=None, limit=1))
                probe_fetched = True
                if _valid_rows(probe, after=max_collected):
                    truncated_reason = "event_cap"
        collected = [collected_by_sequence[sequence]
                     for sequence in sorted(collected_by_sequence)]
        pagination = {
            "page_limit": REMOTE_ONDEMAND_PAGE_LIMIT,
            "pages_fetched": pages,
            "max_pages": REMOTE_ONDEMAND_MAX_PAGES,
            "max_events": REMOTE_ONDEMAND_MAX_EVENTS,
            "cursor_field": "after_sequence",
            "complete": truncated_reason is None,
            "truncated_reason": truncated_reason,
            "last_page_full": bool(last_page_full),
            "probe_fetched": bool(probe_fetched),
        }
        return collected, pagination

    def _poll_delta_pages(self, key: str, *, fetcher,
                          projector: Callable[..., Any] | None = None
                          ) -> list[Any]:
        """Bounded per-source cursor poll with explicit gap detection.

        The first poll establishes a sequence baseline without replaying old
        retained history (the browser's HTTP query owns full history).  Later
        polls request only rows after the last processed sequence, paging
        bounded forward if needed; any sequence skip is recorded explicitly.
        The cursor advances only after optional projection succeeds, so a
        projection failure never drops events permanently.
        """
        with self._lock:
            live = self._remote_stream_state(key)
            state = dict(live)
            state["sequence_gaps"] = list(live.get("sequence_gaps") or [])
        now = _now_iso()
        state["last_poll_utc"] = now
        collected: list[Mapping[str, Any]] = []
        try:
            cursor = state.get("last_sequence")
            if not state.get("initialized") or cursor is None:
                rows = fetcher(after_sequence=None, limit=1)
                baseline = [row.get("sequence") for row in rows
                            if isinstance(row.get("sequence"), int) and
                            not isinstance(row.get("sequence"), bool)]
                state["last_sequence"] = max(baseline) if baseline else 0
                state["initialized"] = True
                state["catch_up_pending"] = False
                state["pages_last_poll"] = 1
                state["rows_last_poll"] = 0
                state["last_success_utc"] = now
                state["last_error"] = None
                self._commit_stream_state(key, state)
                return []
            cursor = int(cursor)
            pages = 0
            last_page_full = False
            while pages < REMOTE_DELTA_MAX_PAGES:
                rows = fetcher(after_sequence=cursor,
                               limit=REMOTE_DELTA_LIMIT)
                pages += 1
                page_rows = self._delta_rows(rows, cursor)
                last_page_full = len(rows) >= REMOTE_DELTA_LIMIT
                if not page_rows:
                    break
                previous = cursor
                for row in page_rows:
                    sequence = int(row["sequence"])
                    if sequence > previous + 1:
                        self._record_stream_gap(state, previous, sequence)
                    previous = sequence
                collected.extend(page_rows)
                cursor = int(page_rows[-1]["sequence"])
                state["last_sequence"] = cursor
                if not last_page_full:
                    break
            projected = (projector(collected) if projector is not None
                         else collected)
            state["catch_up_pending"] = bool(
                last_page_full and pages >= REMOTE_DELTA_MAX_PAGES)
            state["pages_last_poll"] = pages
            state["rows_last_poll"] = len(collected)
            state["last_success_utc"] = _now_iso()
            state["last_error"] = None
            self._commit_stream_state(key, state)
            return projected
        except Exception as exc:
            with self._lock:
                live = self._remote_stream_state(key)
                live["last_error"] = redact_text(
                    f"{type(exc).__name__}: {exc}")
                live["last_poll_utc"] = _now_iso()
            return []

    def _poll_local_acquisition_delta(self, runtime) -> list[dict[str, Any]]:
        devices = list(getattr(runtime.settings, "devices", ()) or ())
        device = next((item for item in devices
                       if getattr(item, "id", None) == "inverter_home"), None)
        if device is None:
            return []
        interface = _local_snapshot_interface_for_events(device)
        if interface is None or not getattr(interface, "token_file", None):
            return []
        key = f"local_acquisition:{getattr(device, 'id', 'unknown')}"

        def project(rows):
            return _project_local_acquisition_events(
                rows, device, received_at=self._remote_received_at)

        return self._poll_delta_pages(
            key,
            fetcher=lambda *, after_sequence, limit: self._fetch_local_delta_page(
                device, after_sequence=after_sequence, limit=limit),
            projector=project)

    def _poll_ems_controller_delta(self, runtime) -> list[dict[str, Any]]:
        proxy = getattr(runtime, "ems_controller_proxy", None)
        config = getattr(proxy, "config", None) if proxy is not None else None
        if proxy is None or not getattr(config, "enabled", False) or \
                not hasattr(proxy, "events_payload"):
            return []
        devices = list(getattr(runtime.settings, "devices", ()) or ())
        device = next((item for item in devices
                       if getattr(item, "id", None) == "inverter_home"), None)
        default_device = device or (devices[0] if devices else None)

        def project(rows):
            return _project_ems_controller_events(
                rows,
                device_id=getattr(default_device, "id", None),
                device_name=getattr(default_device, "name", None),
                received_at=self._remote_received_at)

        return self._poll_delta_pages(
            "ems_controller",
            fetcher=lambda *, after_sequence, limit: self._fetch_ems_delta_page(
                runtime, after_sequence=after_sequence, limit=limit),
            projector=project)

    def _remote_received_at(self, event_id: str) -> str:
        with self._lock:
            existing = self._remote_received.get(event_id)
            if existing:
                return existing
            now = _now_iso()
            self._remote_received[event_id] = now
            while len(self._remote_received) > REMOTE_EVENT_CACHE_MAX_ITEMS:
                self._remote_received.popitem(last=False)
            return now

    def _remote_cache_get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._remote_cache.get(key)
        if entry is None:
            return None
        ttl = (REMOTE_EVENT_FAILURE_CACHE_TTL_S if entry.get("failure")
               else REMOTE_EVENT_CACHE_TTL_S)
        if time.monotonic() - float(entry.get("mono") or 0.0) <= ttl:
            return entry
        return None

    def _remote_cache_put(self, key: str, *, rows: list[Mapping[str, Any]],
                          status: dict[str, Any], failure: bool) -> None:
        with self._lock:
            self._remote_cache[key] = {
                "mono": time.monotonic(), "rows": [dict(row) for row in rows],
                "status": dict(status), "failure": bool(failure),
            }

    def _fetch_local_acquisition_remote(
            self, runtime, device: Any) -> tuple[list[Mapping[str, Any]], dict[str, Any], Any]:
        key = f"local_acquisition:{getattr(device, 'id', 'unknown')}"
        cached = self._remote_cache_get(key)
        if cached is not None:
            return cached["rows"], cached["status"], device
        now = _now_iso()
        interface = _local_snapshot_interface_for_events(device)
        if interface is None:
            status = _remote_source_status(
                "omarchy_local_acquisition",
                "Omarchy local acquisition / PCU events",
                status="not_configured", available=False, rows=[],
                note="No shared_snapshot interface with retained event access is configured.",
                fetched_at=now,
                extra={"device_id": getattr(device, "id", None)})
            return [], status, device
        token_file = getattr(interface, "token_file", None)
        if not token_file:
            status = _remote_source_status(
                "omarchy_local_acquisition",
                "Omarchy local acquisition / PCU events",
                status="unavailable", available=False,
                error="owner-only snapshot/events token file is not configured",
                fetched_at=now,
                extra={"device_id": getattr(device, "id", None)})
            self._remote_cache_put(key, rows=[], status=status, failure=True)
            return [], status, device
        try:
            rows, pagination = self._collect_retained_pages(
                fetcher=lambda *, after_sequence, before_sequence, limit:
                    self._fetch_local_delta_page(
                        device, after_sequence=after_sequence,
                        before_sequence=before_sequence, limit=limit))
            truncated = not pagination["complete"]
            status = _remote_source_status(
                "omarchy_local_acquisition",
                "Omarchy local acquisition / PCU events",
                status="available", available=True, rows=rows,
                fetched_at=now, bounded_limit=REMOTE_ONDEMAND_MAX_EVENTS,
                note=("Retained Omarchy local-acquisition EventLog read through the "
                      "authenticated loopback/SSH-tunnel endpoint with bounded "
                      "multi-page sequence-cursor pagination; projected at query "
                      "time without duplicating raw storage. Viewer reception "
                      "metadata and projection cache are RAM-only between Viewer "
                      "restarts."),
                extra={"device_id": getattr(device, "id", None),
                       "transport_path": "ssh_forwarded_loopback",
                       "acquisition_failure": False,
                       "history_window": "bounded_multi_page_remote_event_read",
                       "pagination": pagination,
                       "truncated_by_limit": truncated,
                       "truncated_reason": pagination.get("truncated_reason"),
                       "reception_metadata_persistence":
                           "ram_only_between_viewer_restarts",
                       "projection_cache_persistence":
                           "ram_only_between_viewer_restarts"})
            self._remote_cache_put(key, rows=rows, status=status, failure=False)
            return rows, status, device
        except Exception as exc:
            status = _remote_source_status(
                "omarchy_local_acquisition",
                "Omarchy local acquisition / PCU events",
                status="unavailable", available=False, rows=[], error=str(exc),
                fetched_at=now,
                note=("Retained remote event history is currently unavailable; "
                      "local persisted evidence remains complete. Viewer "
                      "reception metadata and projection cache are RAM-only "
                      "between Viewer restarts."),
                extra={"device_id": getattr(device, "id", None),
                       "transport_path": "ssh_forwarded_loopback",
                       "reception_metadata_persistence":
                           "ram_only_between_viewer_restarts",
                       "projection_cache_persistence":
                           "ram_only_between_viewer_restarts"})
            self._remote_cache_put(key, rows=[], status=status, failure=True)
            return [], status, device

    def _fetch_ems_controller_remote(
            self, runtime) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
        key = "ems_controller"
        cached = self._remote_cache_get(key)
        if cached is not None:
            return cached["rows"], cached["status"]
        now = _now_iso()
        proxy = getattr(runtime, "ems_controller_proxy", None)
        config = getattr(proxy, "config", None) if proxy is not None else None
        if proxy is None or not getattr(config, "enabled", False) or \
                not hasattr(proxy, "events_payload"):
            status = _remote_source_status(
                "ems_controller", "Autonomous EMS controller events",
                status="not_configured", available=False, rows=[],
                note="EMS controller event proxy is not configured for this Viewer.",
                fetched_at=now)
            return [], status
        try:
            rows, pagination = self._collect_retained_pages(
                fetcher=lambda *, after_sequence, before_sequence, limit:
                    self._fetch_ems_delta_page(
                        runtime, after_sequence=after_sequence,
                        before_sequence=before_sequence, limit=limit))
            truncated = not pagination["complete"]
            status = _remote_source_status(
                "ems_controller", "Autonomous EMS controller events",
                status="available", available=True, rows=rows,
                fetched_at=now, bounded_limit=REMOTE_ONDEMAND_MAX_EVENTS,
                note=("Retained EMS controller EventLog read through the authenticated "
                      "controller proxy with bounded multi-page sequence-cursor "
                      "pagination; projected at query time without duplicating raw "
                      "storage. Viewer reception metadata and projection cache are "
                      "RAM-only between Viewer restarts."),
                extra={"transport_path": "ssh_forwarded_loopback",
                       "pagination": pagination,
                       "truncated_by_limit": truncated,
                       "truncated_reason": pagination.get("truncated_reason"),
                       "reception_metadata_persistence":
                           "ram_only_between_viewer_restarts",
                       "projection_cache_persistence":
                           "ram_only_between_viewer_restarts"})
            self._remote_cache_put(key, rows=rows, status=status, failure=False)
            return rows, status
        except Exception as exc:
            status = _remote_source_status(
                "ems_controller", "Autonomous EMS controller events",
                status="unavailable", available=False, rows=[], error=str(exc),
                fetched_at=now,
                note=("Retained controller event history is currently unavailable; "
                      "other sources remain available. Viewer reception metadata "
                      "and projection cache are RAM-only between Viewer restarts."),
                extra={"transport_path": "ssh_forwarded_loopback",
                       "reception_metadata_persistence":
                           "ram_only_between_viewer_restarts",
                       "projection_cache_persistence":
                           "ram_only_between_viewer_restarts"})
            self._remote_cache_put(key, rows=[], status=status, failure=True)
            return [], status

    def remote_events(self, runtime, *, force: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if force:
            with self._lock:
                self._remote_cache.clear()
        projected: list[dict[str, Any]] = []
        statuses: list[dict[str, Any]] = []
        devices = list(getattr(runtime.settings, "devices", ()) or ())
        for device in devices:
            if getattr(device, "id", None) != "inverter_home":
                continue
            rows, status, device_obj = self._fetch_local_acquisition_remote(runtime, device)
            statuses.append(self._merge_stream_status(
                f"local_acquisition:{getattr(device, 'id', 'unknown')}", status))
            projected.extend(_project_local_acquisition_events(
                rows, device_obj, received_at=self._remote_received_at))
        if not any(getattr(d, "id", None) == "inverter_home" for d in devices):
            statuses.append(_remote_source_status(
                "omarchy_local_acquisition",
                "Omarchy local acquisition / PCU events",
                status="not_configured", available=False, rows=[],
                note="No ARI device is configured for local-acquisition retained events."))
        default_device = next((d for d in devices
                               if getattr(d, "id", None) == "inverter_home"),
                              devices[0] if devices else None)
        ems_rows, ems_status = self._fetch_ems_controller_remote(runtime)
        statuses.append(self._merge_stream_status("ems_controller", ems_status))
        projected.extend(_project_ems_controller_events(
            ems_rows,
            device_id=getattr(default_device, "id", None),
            device_name=getattr(default_device, "name", None),
            received_at=self._remote_received_at))
        # PCU acquisition/commissioning is sourced from the retained Omarchy
        # local-acquisition event log; expose its status explicitly so filters
        # and gaps remain clear even when no PCU events occurred in the window.
        local_status = next((st for st in statuses if st["source"] ==
                             "omarchy_local_acquisition"), None)
        pcu_count = sum(1 for event in projected if event.get("category") == "pcu")
        pcu_status = dict(local_status) if local_status is not None else {
            "source": "pcu_acquisition_commissioning", "label": "PCU acquisition / commissioning",
            "status": "not_configured", "available": False, "event_count": 0,
            "oldest_occurrence_utc": None, "newest_occurrence_utc": None,
            "error": None, "note": "No retained PCU source configured.",
        }
        pcu_status["source"] = "pcu_acquisition_commissioning"
        pcu_status["label"] = "PCU acquisition / commissioning"
        pcu_status["derived_from"] = "omarchy_local_acquisition"
        pcu_status["gap_owner"] = "omarchy_local_acquisition"
        pcu_status["acquisition_failure"] = False
        pcu_status["event_count"] = pcu_count
        pcu_status["note"] = (
            "Projected from retained Omarchy local-acquisition EventLog events "
            "including PCU selector audit entries (sequence/hash/prev_hash "
            "preserved in details). Authoritative selector audit journals remain "
            "local durable hash chains and require separate verification; "
            "projection is bounded by the retained EventLog window and Viewer "
            "reception metadata is RAM-only between Viewer restarts.")
        pcu_status["selector_audit_authoritative_source"] = (
            "local_acquisition_selector_audit_journal")
        pcu_status["selector_audit_projection_limit"] = (
            "retained_local_acquisition_event_log_window")
        statuses.append(pcu_status)
        return _aggregate_projected_events(projected), statuses

    def poll_remote_events(self, runtime, *, force: bool = False) -> list[dict[str, Any]]:
        """Poll retained remote sources at a bounded cadence and publish new events.

        Events are kept only in RAM between queries; no second event store or
        measurement log is created.  The browser's bounded HTTP catch-up also
        retrieves everything that occurred while the workstation was offline.
        """
        if not force and not getattr(runtime, "system_log_subscribers", None):
            # On-demand queries still retrieve full retained remote history;
            # avoid continuous remote polling while no live client is attached.
            return []
        now_mono = time.monotonic()
        with self._lock:
            last = self._remote_last_poll_mono
            if not force and last is not None and now_mono - last < 5.0:
                return []
            self._remote_last_poll_mono = now_mono
        projected: list[dict[str, Any]] = []
        try:
            local_events = self._poll_local_acquisition_delta(runtime)
            if local_events:
                projected.extend(local_events)
            ems_events = self._poll_ems_controller_delta(runtime)
            if ems_events:
                projected.extend(ems_events)
            events = _aggregate_projected_events(projected)
        except Exception:
            return []
        new_events: list[dict[str, Any]] = []
        with self._lock:
            for event in events:
                event_id = event.get("event_id")
                if not event_id or event_id in self._remote_published:
                    continue
                self._remote_published[event_id] = None
                new_events.append(event)
            while len(self._remote_published) > REMOTE_EVENT_CACHE_MAX_ITEMS:
                self._remote_published.popitem(last=False)
        subscribers = bool(getattr(runtime, "system_log_subscribers", None))
        if subscribers and new_events:
            for event in new_events[-100:]:
                self.broadcast_derived(event)
        return new_events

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
            return open_sqlite_readonly(
                Path(path), timeout=10, check_same_thread=False,
                row_factory=sqlite3.Row, busy_timeout_ms=10000)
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
                    _canonical_config_value(
                        row["parameter_id"],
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
                        canonical = _canonical_config_value(parameter_id, value)
                        key = (device_id, parameter_id)
                        previous = self._last_config.get(key)
                        if previous is not None and canonical != previous:
                            spec = CONFIG_PARAMETER_SPECS[parameter_id]
                            new_events.append(make_event(
                                event_id=f"observed_config:{device_id}:{parameter_id}:{row['block_id']}",
                                event_type=spec["event_type"],
                                message=(f"Observed {spec['label']} changed: "
                                         f"{previous} → {canonical}"),
                                category=spec["category"], severity=spec["severity"],
                                source=spec["source"], provenance=spec["provenance"],
                                timestamp_utc=observed_at,
                                observation_timestamp=observed_at,
                                device_id=device_id, device_name=names.get(device_id),
                                previous_value=previous, observed_value=canonical,
                                unit=spec["unit"], register_address=spec["address"],
                                verification_status="observed_readback",
                                evidence_reference=f"auxiliary_block:{row['block_id']}",
                                metadata={
                                    "parameter_id": parameter_id,
                                    "register_hex": _register_hex(spec["address"]),
                                    "raw_words": _load_json(row["raw_words_json"], []) or [],
                                    "raw_value_evidence": extracted,
                                    "comparison_basis": "canonical_decoded_value_ignores_scalar_vs_structured_wrapper",
                                    "snapshot_id": row["snapshot_id"],
                                    "block_id": row["block_id"],
                                }))
                        self._last_config[key] = canonical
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
                                              "semantics": (
                                                  "raw words preserved; bit "
                                                  "12/28 low-temperature "
                                                  "indication meaning is in "
                                                  "0x9016, other "
                                                  "protection-bit meanings "
                                                  "unresolved")}))
                            self._last_bms_values[key] = protection
                        elif parameter_id == "bms_alarms" and value is not None:
                            alarms_value = (fields.get("bms_alarms") or {}).get(
                                "value", value.get("value") if isinstance(value, Mapping) else value)
                            raw_words = _load_json(row["raw_words_json"], []) or []
                            previous_alarm = self._last_bms_values.get(key)
                            if previous_alarm is not None and (
                                    previous_alarm.get("value") != alarms_value or
                                    previous_alarm.get("raw_words") != raw_words):
                                context = _bms_transition_metadata(
                                    db, device_id, observed_at, raw_words,
                                    alarms_value)
                                interpretation = context[
                                    "bms_low_temperature_charging"]
                                previous_interp = \
                                    interpret_bms_low_temperature_indication(
                                        previous_alarm.get("raw_words"),
                                        alarm_u32=previous_alarm.get("value"))
                                previous_flag = bool(
                                    previous_interp.get("flag_set"))
                                current_flag = bool(
                                    interpretation.get("flag_set"))
                                transition_kind = (
                                    "low_temperature_charging_indication_asserted"
                                    if current_flag and not previous_flag else
                                    "low_temperature_charging_indication_cleared"
                                    if previous_flag and not current_flag else
                                    "bms_alarm_register_changed")
                                message = (
                                    f"BMS alarm register changed "
                                    f"{previous_alarm.get('value')} → {alarms_value} "
                                    f"(raw {raw_words}; ")
                                if current_flag:
                                    message += (
                                        f"{BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE}; "
                                        "other bit meanings unresolved)")
                                else:
                                    message += (
                                        "word-0 bit 12 / combined bit 28 = "
                                        f"{BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE}; "
                                        "other bit meanings unresolved)")
                                new_events.append(make_event(
                                    event_id=f"bms_alarm:{device_id}:{row['block_id']}",
                                    event_type=("bms_warning_changed" if alarms_value
                                                else "bms_warning_cleared"),
                                    message=message,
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
                                    metadata={
                                        "parameter_id": parameter_id,
                                        "register_address": 0x9016,
                                        "register_hex": "0x9016",
                                        "raw_words": raw_words,
                                        "bit_meanings": (
                                            "word-0 bit 12 / combined U32 bit "
                                            "28 = Battery low-temperature "
                                            "charging indication; other bits "
                                            "unresolved; zero not alarm-free"),
                                        "transition_kind": transition_kind,
                                        "previous_flag_set": previous_flag,
                                        **context,
                                    }))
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
                                    metadata={
                                        "parameter_id": parameter_id,
                                        "note": ("Reported inverter/pack limit "
                                                 "readback change; not a "
                                                 "confirmed BMS permission or "
                                                 "command"),
                                        "raw_words": (_load_json(
                                            row["raw_words_json"], []) or []),
                                        **_bms_environment_context(
                                            db, device_id, observed_at),
                                    }))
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
        try:
            self.poll_remote_events(runtime)
        except Exception:
            pass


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
