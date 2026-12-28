"""Safe SQLite backup, integrity verification and offline restore helpers.

Uses SQLite's online backup API so a consistent snapshot can be taken from a
WAL-mode database while acquisition is writing.  A backup is never a naive
file copy of an active WAL database and an existing destination is never
overwritten silently.  These commands inspect evidence integrity only; they do
not claim physical measurement accuracy.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import time
from typing import Any

from .storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly, sqlite_header_is_wal,
)

REQUIRED_TABLES = (
    "schema_info", "cycles", "blocks", "measurements", "provenance_audit",
    "auxiliary_snapshots", "auxiliary_blocks", "auxiliary_values",
)
REQUIRED_INDEXES_BY_VERSION = {
    8: (
        "cycles_device_time", "blocks_cycle", "blocks_device_name_latest",
        "blocks_device_outcome_latest", "measurements_block_lookup",
        "measurements_history", "measurements_cycle",
        "auxiliary_device_history", "blocks_device_name_time",
    ),
    9: (
        "cycles_device_time", "blocks_cycle", "blocks_device_name_latest",
        "blocks_device_outcome_latest", "measurements_block_lookup",
        "measurements_history", "measurements_cycle",
        "auxiliary_device_history", "blocks_device_name_time",
        "measurements_latest", "blocks_calculated_series",
        "blocks_device_block_desc", "cycles_started_at",
        "auxiliary_blocks_snapshot", "auxiliary_blocks_control_latest",
    ),
}

# Known companion/evidence stores backed up by the complete host recovery set.
# Measurement stores keep the strict schema v8/v9 table/index contract above;
# the other known stores validate their version table and required tables.
# ``generic`` (or another explicitly declared kind) allows a structurally valid
# SQLite store with no known application schema to pass integrity/FK checks.
KNOWN_STORE_KINDS = (
    "measurement",
    "system_log",
    "control_audit",
    "ems_research",
    "summaries",
    "recording",
    "meter",
)

_KNOWN_STORE_SCHEMAS: dict[str, dict[str, Any]] = {
    "system_log": {
        "version_table": "system_log_schema_info",
        "required_tables": ("system_log_schema_info", "system_log_events"),
        "expected_version": 1,
    },
    "control_audit": {
        "version_table": "control_audit_schema_info",
        "required_tables": (
            "control_audit_schema_info", "control_sessions",
            "control_audit_events", "physical_audit_events",
            "physical_commands",
        ),
        "expected_version": 1,
    },
    "ems_research": {
        "version_table": "ems_schema_info",
        "required_tables": (
            "ems_schema_info", "ems_sessions", "ems_frames", "ems_decisions",
        ),
        "expected_version": 1,
    },
    "summaries": {
        "version_table": None,
        "required_tables": ("summary_meta", "summary_rows"),
        "expected_version": None,
    },
    "recording": {
        "version_table": None,
        "required_tables": (
            "recording_meta", "recording_cycles", "recording_blocks",
            "recording_measurements", "recording_energy_state",
        ),
        "expected_version": None,
    },
    "meter": {
        "version_table": "meter_schema_info",
        "required_tables": (
            "meter_schema_info", "meter_sources", "capture_sessions",
            "frames", "exchanges", "observations",
        ),
        "expected_version": 1,
    },
}


def _valid_store_kind(value: Any) -> bool:
    return (
        isinstance(value, str) and bool(value.strip()) and
        len(value) <= 64 and
        all(ch.isalnum() or ch in "_.-" for ch in value) and
        value[0].isalnum()
    )


def _detect_store_kind(tables: set[str]) -> str:
    """Return the known store kind inferred from tables, or ``unknown``."""
    if "schema_info" in tables and bool(
            tables & {"cycles", "blocks", "measurements", "provenance_audit",
                      "auxiliary_snapshots"}):
        return "measurement"
    if tables & {"system_log_schema_info", "system_log_events"}:
        return "system_log"
    if tables & {
            "control_audit_schema_info", "control_sessions",
            "control_audit_events", "physical_audit_events",
            "physical_commands"}:
        return "control_audit"
    if tables & {"ems_schema_info", "ems_sessions", "ems_frames",
                 "ems_decisions"}:
        return "ems_research"
    if tables & {"summary_meta", "summary_rows"}:
        return "summaries"
    if "recording_meta" in tables or any(
            table.startswith("recording_") for table in tables):
        return "recording"
    if tables & {"meter_schema_info", "meter_sources"}:
        return "meter"
    return "unknown"


def _meta_version(connection: sqlite3.Connection, table: str | None,
                  key: str) -> Any:
    if not table:
        return None
    for column in (key, "value"):
        try:
            row = connection.execute(
                f'SELECT {column} FROM {table} WHERE key=? LIMIT 1',
                (key,)).fetchone()
        except sqlite3.Error:
            continue
        if row is not None and row[0] is not None:
            return row[0]
    return None


def _store_version(connection: sqlite3.Connection, kind: str) -> Any:
    schema = _KNOWN_STORE_SCHEMAS.get(kind)
    if kind == "measurement":
        try:
            row = connection.execute(
                "SELECT version FROM schema_info LIMIT 1").fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None
    if not schema:
        return None
    version_table = schema.get("version_table")
    if version_table:
        try:
            row = connection.execute(
                f"SELECT version FROM {version_table} LIMIT 1").fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None
    if kind == "summaries":
        return (_meta_version(connection, "summary_meta", "schema_version") or
                _meta_version(connection, "summary_meta", "schema"))
    if kind == "recording":
        return _meta_version(connection, "recording_meta", "schema")
    return None


class BackupError(RuntimeError):
    """Backup/restore/check failure with a clear operator-facing message."""


# Matches the recovery capacity policy: reserve the greater of a fixed floor
# and a fraction of the destination filesystem total.
DEFAULT_MIN_RESERVE_BYTES = 1024 ** 3
DEFAULT_RESERVE_FRACTION = 0.05
COMPACTION_FORMAT = "ari-sofar-sqlite-compaction/1"


def _capacity_plan(
        source: Path, destination: Path, *, operation: str,
        reserve_bytes: int | None = None,
        minimum_reserve_bytes: int = DEFAULT_MIN_RESERVE_BYTES,
        reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
        working_bytes: int = 0) -> dict[str, Any]:
    """Estimate required destination space without creating any file.

    Conservative output size is the full source main-file bytes plus any
    current WAL bytes.  The default reserve is
    ``max(minimum_reserve_bytes, reserve_fraction * filesystem_total)``.
    """
    if isinstance(working_bytes, bool) or not isinstance(working_bytes, int) \
            or working_bytes < 0:
        raise BackupError("working_bytes must be a non-negative integer")
    if (isinstance(reserve_fraction, bool) or
            not isinstance(reserve_fraction, (int, float)) or
            not math.isfinite(float(reserve_fraction)) or
            reserve_fraction < 0):
        raise BackupError("reserve_fraction must be a non-negative finite number")
    if (isinstance(minimum_reserve_bytes, bool) or
            not isinstance(minimum_reserve_bytes, int) or
            minimum_reserve_bytes < 0):
        raise BackupError("minimum_reserve_bytes must be a non-negative integer")
    if reserve_bytes is not None and (
            isinstance(reserve_bytes, bool) or
            not isinstance(reserve_bytes, int) or reserve_bytes < 0):
        raise BackupError("reserve_bytes must be a non-negative integer")
    source_main = source.stat().st_size
    wal_path = Path(str(source) + "-wal")
    wal_bytes = wal_path.stat().st_size if wal_path.is_file() else 0
    estimated_output = int(source_main) + int(wal_bytes)
    try:
        disk = shutil.disk_usage(destination.parent)
    except OSError as exc:
        raise BackupError(
            f"Cannot determine destination free space for {operation} at "
            f"{destination.parent}: {exc}") from exc
    available = int(disk.free)
    total = int(disk.total)
    if reserve_bytes is None:
        reserve = max(int(minimum_reserve_bytes),
                      int(total * float(reserve_fraction)))
        reserve_source = "policy_max_minimum_or_fraction"
    else:
        reserve = int(reserve_bytes)
        reserve_source = "explicit"
    required = estimated_output + int(working_bytes) + reserve
    shortfall = max(0, required - available)
    return {
        "operation": operation,
        "destination": str(destination),
        "source_main_bytes": int(source_main),
        "source_wal_bytes": int(wal_bytes),
        "estimated_output_bytes": estimated_output,
        "working_bytes": int(working_bytes),
        "reserve_bytes": reserve,
        "reserve_policy": {
            "source": reserve_source,
            "minimum_reserve_bytes": int(minimum_reserve_bytes),
            "reserve_fraction": float(reserve_fraction),
        },
        "required_bytes": required,
        "available_bytes": available,
        "filesystem_total_bytes": total,
        "shortfall_bytes": shortfall,
        "sufficient": shortfall == 0,
    }


def _require_capacity(source: Path, destination: Path, *, operation: str,
                      **options: Any) -> dict[str, Any]:
    plan = _capacity_plan(source, destination, operation=operation,
                          **options)
    if not plan["sufficient"]:
        raise BackupError(
            f"Insufficient destination space for {operation}: required "
            f"{plan['required_bytes']} bytes "
            f"(estimated output {plan['estimated_output_bytes']} + working "
            f"{plan['working_bytes']} + reserve {plan['reserve_bytes']}), "
            f"available {plan['available_bytes']} bytes, shortfall "
            f"{plan['shortfall_bytes']} bytes. No files were created. Use an "
            "external or alternate destination with sufficient free space, or "
            "free capacity with operator-approved offline maintenance.")
    return plan


def _sidecars(path: Path) -> tuple[Path, Path]:
    return (Path(str(path) + "-wal"), Path(str(path) + "-shm"))


def _destination_conflicts(path: Path) -> list[Path]:
    path = Path(path)
    candidates = [path, *_sidecars(path),
                  Path(str(path) + ".backup.json")]
    return [candidate for candidate in candidates if candidate.exists()]
    # Kept intentionally conservative: even a leftover sidecar protects data.


def _reject_source_sidecar_destination(source: Path, destination: Path,
                                       operation: str) -> None:
    reserved = {
        source,
        Path(str(source) + "-wal"),
        Path(str(source) + "-shm"),
        Path(str(source) + "-journal"),
    }
    resolved = destination.resolve(strict=False)
    if any(resolved == candidate.resolve(strict=False)
           for candidate in reserved):
        raise BackupError(
            f"{operation} destination collides with the source database or "
            "one of its SQLite sidecar paths")


def _wal_sidecars(path: Path) -> tuple[Path, Path]:
    return (Path(str(path) + "-wal"), Path(str(path) + "-shm"))


def _cleanup_sidecars(path: Path) -> None:
    for sidecar in _wal_sidecars(path):
        try:
            sidecar.unlink(missing_ok=True)
        except OSError:
            pass


def _is_clean_closed_wal(path: Path) -> bool:
    """True for a WAL-header file with no current -wal/-shm sidecars.

    Such a database has no uncheckpointed WAL frames; opening it with normal
    SQLite read-only would create sidecars, so backup/check use a conservative
    main-file-only path without modifying the source.
    """
    if not sqlite_header_is_wal(path):
        return False
    wal, shm = _wal_sidecars(path)
    return not wal.exists() and not shm.exists()


def _wait_for_transient_shm(path: Path, timeout: float = 0.5) -> None:
    """Allow a concurrent SQLite writer's sidecar creation race to settle.

    A writer opening a WAL database can briefly create ``-wal`` just before or
    while ``-shm`` appears; backup/check must neither fail on that transient
    race nor create sidecars itself.  A genuinely partial/static sidecar state
    still fails closed after the bounded wait.
    """
    wal, shm = _wal_sidecars(path)
    if not wal.is_file() or shm.is_file():
        return
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if shm.is_file() or not wal.exists():
            return
        time.sleep(0.005)


def _ro_connect(path: Path, timeout: float = 30.0) -> sqlite3.Connection:
    """Open read-only through the sidecar guard.

    For an explicitly clean-closed WAL-header database (no -wal and no -shm)
    SQLite read-only would create sidecars.  Backup/check may read the complete
    main file with immutable=1 only in this no-WAL case (never for a live DB
    with a WAL); all other opens refuse a missing SHM sidecar explicitly.
    """
    try:
        connection = open_sqlite_readonly(path, timeout=timeout,
                                          row_factory=sqlite3.Row,
                                          busy_timeout_ms=int(timeout * 1000))
        return connection
    except ReadOnlySqliteUnavailable:
        _wait_for_transient_shm(path)
        try:
            connection = open_sqlite_readonly(
                path, timeout=timeout, row_factory=sqlite3.Row,
                busy_timeout_ms=int(timeout * 1000),
                allow_clean_closed_immutable=False)
            return connection
        except ReadOnlySqliteUnavailable:
            if not _is_clean_closed_wal(path):
                raise
    wal, shm = _wal_sidecars(path)
    if wal.exists() or shm.exists():
        raise BackupError(
            "Database changed while opening clean WAL snapshot; retry check")
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True, timeout=timeout)
    connection.row_factory = sqlite3.Row
    if wal.exists() or shm.exists():
        connection.close()
        raise BackupError(
            "Database changed during immutable WAL read; refusing torn check")
    return connection


def _normalize_snapshot(path: Path) -> None:
    """Convert a temporary snapshot to rollback-journal mode and clean sidecars.

    Backup copies inherit the source header journal-mode bytes.  Storing the
    snapshot as journal_mode=DELETE makes the backup self-contained (readable
    without WAL/SHM sidecars) and prevents read-only checks from creating them.
    """
    connection = sqlite3.connect(str(path), timeout=30)
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.commit()
    finally:
        connection.close()
    _cleanup_sidecars(path)


def _schema_report(
        connection: sqlite3.Connection, *,
        explicit_store_kind: str | None = None) -> dict[str, Any]:
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    indexes = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
    detected_kind = _detect_store_kind(tables)
    if explicit_store_kind is not None:
        # An explicit override may identify an otherwise unknown/generic
        # store, but must never bypass a detected known application schema
        # (for example hiding missing measurement schema indexes as generic).
        if detected_kind != "unknown" and explicit_store_kind != detected_kind:
            raise BackupError(
                f"Explicit store_kind {explicit_store_kind!r} conflicts with "
                f"detected known store schema {detected_kind!r}; refusing "
                "to bypass strict schema validation")
        kind = explicit_store_kind
    elif detected_kind != "unknown":
        kind = detected_kind
    else:
        kind = "unknown"
    if kind == "measurement":
        missing_tables = [name for name in REQUIRED_TABLES if name not in tables]
        version = _store_version(connection, "measurement")
        required_indexes = REQUIRED_INDEXES_BY_VERSION.get(version)
        missing_indexes = (
            [name for name in required_indexes if name not in indexes]
            if required_indexes is not None else [])
        return {
            "store_kind": kind,
            "store_version": version,
            "version": version,
            "schema_version": version,
            "detected_store_kind": detected_kind,
            "missing_tables": missing_tables,
            "required_indexes_known_for_schema": required_indexes is not None,
            "missing_indexes": missing_indexes,
            "table_count": len(tables),
            "index_count": len(indexes),
        }
    if kind in _KNOWN_STORE_SCHEMAS:
        spec = _KNOWN_STORE_SCHEMAS[kind]
        missing_tables = [
            name for name in spec["required_tables"] if name not in tables]
        version = _store_version(connection, kind)
        expected = spec.get("expected_version")
        if spec.get("version_table") is None:
            version_ok = expected is None or version == expected
        else:
            version_ok = version is not None and (
                expected is None or version == expected)
        return {
            "store_kind": kind,
            "store_version": version,
            "version": version,
            "schema_version": version,
            "detected_store_kind": detected_kind,
            "missing_tables": missing_tables,
            "required_indexes_known_for_schema": True,
            "missing_indexes": [],
            "expected_version": expected,
            "version_ok": bool(version_ok),
            "table_count": len(tables),
            "index_count": len(indexes),
        }
    # Explicit generic (or explicitly named) store: no application schema
    # contract is imposed, but raw structural integrity/foreign keys still are.
    return {
        "store_kind": kind,
        "store_version": None,
        "version": None,
        "schema_version": None,
        "detected_store_kind": detected_kind,
        "missing_tables": [],
        "required_indexes_known_for_schema": True,
        "missing_indexes": [],
        "version_ok": True,
        "table_count": len(tables),
        "index_count": len(indexes),
    }


def _schema_ok(schema: dict[str, Any]) -> bool:
    kind = schema.get("store_kind")
    if kind == "unknown":
        return False
    if kind == "measurement":
        return bool(
            not schema["missing_tables"] and
            schema["required_indexes_known_for_schema"] and
            not schema["missing_indexes"] and
            schema["schema_version"] is not None)
    if kind in _KNOWN_STORE_SCHEMAS:
        return bool(not schema["missing_tables"] and
                    schema.get("version_ok", True))
    return bool(not schema["missing_tables"] and schema.get("version_ok", True))


def check_database(path: str | os.PathLike[str], *,
                   full: bool = False,
                   foreign_keys: bool = True,
                   store_kind: str | None = None) -> dict[str, Any]:
    """Run configurable SQLite integrity/schema checks.

    ``quick_check`` is cheaper than ``integrity_check`` (it skips full index
    cross-checking); ``foreign_key_check`` scans declared relationships and can
    be expensive on very large databases. Neither is run automatically at
    application startup.

    Known companion stores (System Log, control audit, EMS research, summaries,
    local recording sessions and CHINT meter evidence) are detected and
    validated against their own schemas. An unknown valid SQLite store may be
    checked by passing an explicit ``store_kind`` (for example ``"generic"``),
    which restricts verification to structural integrity/foreign-key checks.
    """
    started = time.perf_counter()
    database = Path(path).expanduser()
    report: dict[str, Any] = {
        "database": str(database),
        "store_kind": None,
        "store_version": None,
        "version": None,
        "checks": {},
        "warnings": [],
        "ok": False,
    }
    if not database.is_file():
        raise BackupError(f"Database does not exist or is not a file: {database}")
    if store_kind is not None and not _valid_store_kind(store_kind):
        raise BackupError(f"Invalid store_kind: {store_kind!r}")
    try:
        connection = _ro_connect(database)
    except ReadOnlySqliteUnavailable as exc:
        raise BackupError(
            f"Read-only database inspection unavailable: {exc}") from exc
    except sqlite3.Error as exc:
        raise BackupError(f"Cannot open database read-only: {exc}") from exc
    try:
        check_name = "integrity_check" if full else "quick_check"
        try:
            rows = connection.execute(f"PRAGMA {check_name}").fetchall()
            results = [str(row[0]) for row in rows]
        except sqlite3.Error as exc:
            raise BackupError(f"{check_name} failed: {exc}") from exc
        integrity_ok = results == ["ok"]
        report["checks"][check_name] = {
            "ok": integrity_ok,
            "results": results[:20],
            "result_count": len(results),
            "cost_note": ("Full B-tree and index consistency verification; "
                          "expensive on large databases" if full else
                          "Quick B-tree consistency check; cheaper than full "
                          "integrity_check"),
        }
        schema = _schema_report(connection, explicit_store_kind=store_kind)
        report["schema"] = schema
        report["store_kind"] = schema["store_kind"]
        report["store_version"] = schema["store_version"]
        report["version"] = schema["store_version"]
        schema_ok = _schema_ok(schema)
        report["checks"]["schema_and_indexes"] = {
            "ok": schema_ok,
            "cost_note": "Reads sqlite_master/schema_info only; negligible cost",
        }
        foreign_keys_ok = True
        if foreign_keys:
            try:
                violations = connection.execute("PRAGMA foreign_key_check").fetchall()
                foreign_keys_ok = not violations
                report["checks"]["foreign_key_check"] = {
                    "ok": foreign_keys_ok,
                    "violations": [list(row)[:4] for row in violations[:20]],
                    "violation_count": len(violations),
                    "cost_note": ("Scans rows and parent-key lookups for declared "
                                  "foreign keys; can be expensive on large databases"),
                }
            except sqlite3.Error as exc:
                foreign_keys_ok = False
                report["checks"]["foreign_key_check"] = {
                    "ok": False, "error": str(exc),
                    "cost_note": "Foreign-key validation failed to execute",
                }
        report["ok"] = bool(integrity_ok and schema_ok and foreign_keys_ok)
        if schema["store_kind"] == "unknown":
            report["warnings"].append(
                "Unknown SQLite store schema; pass an explicit store_kind to "
                "validate a structurally generic store")
        elif schema["store_kind"] == "measurement" and \
                schema["schema_version"] not in REQUIRED_INDEXES_BY_VERSION:
            report["warnings"].append(
                f"Schema version {schema['schema_version']} has no known "
                "required-index list in this application")
        elif schema.get("missing_tables"):
            report["warnings"].append(
                "Missing required tables for store kind "
                f"{schema['store_kind']}: " + ", ".join(schema["missing_tables"]))
        report["elapsed_seconds"] = round(time.perf_counter() - started, 4)
        return report
    finally:
        connection.close()


def _write_private_temp(destination: Path) -> Path:
    token = f"{os.getpid()}-{secrets.token_hex(6)}"
    temporary = destination.with_name(f".{destination.name}.{token}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    return temporary


def _link_no_overwrite(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
    except FileExistsError as exc:
        raise BackupError(
            f"Destination already exists; refusing to overwrite: {destination}") from exc
    except OSError:
        # Fallback for filesystems without hard links: O_EXCL create then copy
        # bytes would lose the SQLite snapshot guarantee, so refuse instead.
        raise


def _copy_snapshot(source: Path, temporary: Path) -> None:
    """Write a consistent snapshot of ``source`` into private ``temporary``.

    Live WAL databases (with -shm) use the SQLite online backup API.  A
    clean-closed WAL-header database (no -wal/-shm) is copied main-file-only
    with source-stat/concurrent-sidecar checks so no source sidecars are
    created; an explicit -wal without -shm is refused as unsafe.
    """
    if sqlite_header_is_wal(source):
        wal, shm = _wal_sidecars(source)
        if not shm.is_file():
            _wait_for_transient_shm(source)
            if not shm.is_file() and wal.exists():
                raise BackupError(
                    "Source WAL-mode database has a -wal sidecar but no -shm "
                    "sidecar; refusing unsafe read-only snapshot without "
                    "creating sidecars")
            before = source.stat()
            with source.open("rb") as reader, temporary.open("wb") as writer:
                while True:
                    chunk = reader.read(1024 * 1024)
                    if not chunk:
                        break
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            after = source.stat()
            if (after.st_size != before.st_size or
                    after.st_mtime_ns != before.st_mtime_ns or
                    wal.exists() or shm.exists()):
                # A concurrent writer may have opened the clean-closed WAL
                # database just as the main-file copy started. Give its live
                # sidecars a brief bounded chance to appear, then use the
                # read-only online backup API; never publish a torn main copy.
                deadline = time.monotonic() + 0.25
                while time.monotonic() < deadline:
                    if wal.is_file() and shm.is_file():
                        break
                    time.sleep(0.005)
                if not (wal.is_file() and shm.is_file()):
                    raise BackupError(
                        "Source database changed during clean main-file "
                        "snapshot; retry with the service stopped or sidecars "
                        "present")
                with temporary.open("wb") as writer:
                    writer.flush()
                    os.fsync(writer.fileno())
                _cleanup_sidecars(temporary)
            else:
                _normalize_snapshot(temporary)
                return
    source_connection = _ro_connect(source)
    destination_connection = sqlite3.connect(str(temporary), timeout=30)
    try:
        # SQLite online backup API: consistent snapshot including committed WAL
        # frames, without modifying or checkpointing the source database.
        source_connection.backup(destination_connection)
        destination_connection.commit()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite backup failed: {exc}") from exc
    finally:
        destination_connection.close()
        source_connection.close()
    _normalize_snapshot(temporary)


def _is_backup_artifact(path: Path) -> bool:
    metadata_path = Path(str(path) + ".backup.json")
    if not metadata_path.is_file():
        return False
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return bool(
        isinstance(metadata, dict) and
        metadata.get("format") == "ari-sofar-sqlite-backup/1")


def _copy_backup_artifact(source: Path, temporary: Path) -> bool:
    """Byte-copy a self-contained verified backup artifact without rewriting.

    Returns False (so the caller uses the online API path) unless the source is
    a backup artifact with a self-contained rollback-journal header and no
    sidecars. Source stats are checked before/after to refuse concurrent change.
    """
    if not _is_backup_artifact(source):
        return False
    wal, shm = _wal_sidecars(source)
    if sqlite_header_is_wal(source) or wal.exists() or shm.exists():
        return False
    before = source.stat()
    with source.open("rb") as reader, temporary.open("wb") as writer:
        while True:
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            writer.write(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    after = source.stat()
    if (after.st_size != before.st_size or
            after.st_mtime_ns != before.st_mtime_ns or
            wal.exists() or shm.exists()):
        raise BackupError(
            "Backup artifact changed during restore copy; refusing torn copy")
    os.chmod(temporary, 0o600)
    return True


def _destination_path(destination: str | os.PathLike[str]) -> Path:
    path = Path(destination).expanduser()
    if path.exists() or str(path).endswith(os.sep):
        raise BackupError(
            f"Destination already exists; refusing to overwrite: {path}")
    conflicts = _destination_conflicts(path)
    if conflicts:
        raise BackupError(
            f"Destination or SQLite sidecar already exists; refusing to overwrite: "
            f"{', '.join(str(item) for item in conflicts)}")
    if not path.parent.is_dir():
        raise BackupError(f"Destination directory does not exist: {path.parent}")
    return path


def _metadata_store_kind(path: Path) -> str | None:
    metadata_path = Path(str(path) + ".backup.json")
    if not metadata_path.is_file():
        return None
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(metadata, dict):
        return None
    kind = metadata.get("store_kind")
    if isinstance(kind, str) and _valid_store_kind(kind):
        return kind
    return None


def create_backup(source: str | os.PathLike[str],
                  destination: str | os.PathLike[str], *,
                  full_check: bool = False,
                  metadata_extra: dict[str, Any] | None = None,
                  reserve_bytes: int | None = None,
                  minimum_reserve_bytes: int = DEFAULT_MIN_RESERVE_BYTES,
                  reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
                  store_kind: str | None = None
                  ) -> dict[str, Any]:
    """Create and verify an atomic private backup of a SQLite database."""
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(f"Source database does not exist or is not a file: {source_path}")
    if store_kind is not None and not _valid_store_kind(store_kind):
        raise BackupError(f"Invalid store_kind: {store_kind!r}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Source and destination must be different files")
    _reject_source_sidecar_destination(source_path, destination_path, "Backup")
    # Refuse before creating any temp/destination/metadata file.
    _require_capacity(
        source_path, destination_path, operation="backup",
        reserve_bytes=reserve_bytes,
        minimum_reserve_bytes=minimum_reserve_bytes,
        reserve_fraction=reserve_fraction)
    metadata_path = Path(str(destination_path) + ".backup.json")
    temporary = _write_private_temp(destination_path)
    metadata_temp = None
    destination_created = metadata_created = False
    try:
        metadata_temp = _write_private_temp(metadata_path)
        _copy_snapshot(source_path, temporary)
        os.chmod(temporary, 0o600)
        verification = check_database(
            temporary, full=full_check, foreign_keys=True,
            store_kind=store_kind)
        if not verification["ok"]:
            raise BackupError(
                "Backup verification failed: " +
                json.dumps(verification["checks"], sort_keys=True))
        metadata = {
            "format": "ari-sofar-sqlite-backup/1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_database": str(source_path),
            "backup_database": str(destination_path),
            "store_kind": verification.get("store_kind"),
            "store_version": verification.get("store_version"),
            "version": verification.get("version"),
            "schema_version": verification["schema"]["schema_version"],
            "bytes": temporary.stat().st_size,
            "verification": verification,
            "sqlite_version": sqlite3.sqlite_version,
            "restore_policy": (
                "Restore only to a new destination after stopping the service; "
                "never overwrite a running database. Back up config.toml, "
                "retention-state and acquisition-state sidecars separately."),
            "note": ("Integrity verification checks database structure and "
                     "stored evidence relationships, not physical measurement accuracy."),
        }
        if metadata_extra is not None:
            if not isinstance(metadata_extra, dict):
                raise BackupError("metadata_extra must be a dictionary")
            protected = {"format", "created_at", "source_database",
                         "backup_database", "store_kind", "store_version",
                         "version", "schema_version", "bytes",
                         "verification", "sqlite_version", "restore_policy",
                         "note"}
            conflicts = sorted(protected & set(metadata_extra))
            if conflicts:
                raise BackupError(
                    "metadata_extra may not replace protected fields: "
                    + ", ".join(conflicts))
            metadata.update(metadata_extra)
        metadata["elapsed_seconds"] = round(time.perf_counter() - started, 4)
        with metadata_temp.open("w", encoding="utf-8") as handle:
            json.dump(metadata, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(metadata_temp, 0o600)
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        _link_no_overwrite(temporary, destination_path)
        destination_created = True
        _link_no_overwrite(metadata_temp, metadata_path)
        metadata_created = True
        # Keep the link creation atomic and clean temp files/sidecars.
        temporary.unlink(missing_ok=True)
        metadata_temp.unlink(missing_ok=True)
        _cleanup_sidecars(temporary)
        _cleanup_sidecars(metadata_temp)
        return metadata
    except BaseException:
        for path in (temporary, metadata_temp):
            if path is None:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            _cleanup_sidecars(path)
        if metadata_created:
            metadata_path.unlink(missing_ok=True)
        if destination_created:
            destination_path.unlink(missing_ok=True)
        raise


def _evidence_sha256(connection: sqlite3.Connection) -> str:
    """Deterministic digest of all user table rows and table definitions."""
    digest = hashlib.sha256()
    tables = [
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")
    ]
    for table in tables:
        definition = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        digest.update(json.dumps(
            ["table", table, definition[0] if definition else None],
            sort_keys=True, separators=(",", ":")).encode("utf-8"))
        columns = [row[1] for row in connection.execute(
            f'PRAGMA table_info("{table}")')]
        if not columns:
            continue
        quoted = ",".join(f'"{column}"' for column in columns)
        order = ",".join(f'"{column}"' for column in columns)
        digest.update(json.dumps(
            ["columns", columns], sort_keys=True,
            separators=(",", ":")).encode("utf-8"))
        for row in connection.execute(
                f'SELECT {quoted} FROM "{table}" ORDER BY {order}'):
            digest.update(json.dumps(
                list(row), default=str, separators=(",", ":")).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def _vacuum_temp_note() -> str:
    return (
        "Online backup and VACUUM execute only against the private temporary "
        "copy; SQLite VACUUM requires writable temporary storage in addition "
        "to the destination working copy. The source database is never opened "
        "for writing and is never VACUUM-compacted in place.")


def compact_database(source: str | os.PathLike[str],
                     destination: str | os.PathLike[str], *,
                     full_check: bool = True,
                     reserve_bytes: int | None = None,
                     minimum_reserve_bytes: int = DEFAULT_MIN_RESERVE_BYTES,
                     reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
                     working_bytes: int | None = None,
                     enable_incremental_auto_vacuum: bool = False,
                     ) -> dict[str, Any]:
    """Operator-approved offline compaction to a NEW private destination.

    Builds a consistent snapshot with the online backup API (read-only source),
    runs VACUUM only on that private temporary copy, verifies integrity,
    foreign keys, schema and evidence equality, then publishes atomically with
    mode 0600.  Never overwrites an existing destination and never modifies,
    checkpoints or VACUUMs the source database.  No automatic caller runs this
    against a live database: invocation is an explicit operator maintenance
    action after a verified backup.
    """
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(
            f"Source database does not exist or is not a file: {source_path}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Source and destination must be different files")
    _reject_source_sidecar_destination(
        source_path, destination_path, "Compaction")
    main_before = source_path.stat()
    wal_before_path = Path(str(source_path) + "-wal")
    wal_before = (wal_before_path.stat().st_size
                  if wal_before_path.is_file() else 0)
    estimated = int(main_before.st_size) + int(wal_before)
    if working_bytes is None:
        # VACUUM needs working space for a rebuilt copy in addition to the
        # final published destination.
        working = estimated
    else:
        working = int(working_bytes)
    capacity = _require_capacity(
        source_path, destination_path, operation="compaction",
        reserve_bytes=reserve_bytes,
        minimum_reserve_bytes=minimum_reserve_bytes,
        reserve_fraction=reserve_fraction,
        working_bytes=working)
    # VACUUM with temp_store=FILE uses SQLite's temporary storage filesystem,
    # which may differ from the destination filesystem (for example a small
    # tmpfs /tmp). Preflight it before creating any destination/temp file.
    temp_root = Path(
        os.environ.get("SQLITE_TMPDIR") or os.environ.get("TMPDIR") or
        tempfile.gettempdir()).expanduser()
    try:
        temp_disk = shutil.disk_usage(temp_root)
    except OSError as exc:
        raise BackupError(
            f"Cannot determine SQLite temporary storage capacity at "
            f"{temp_root}: {exc}") from exc
    if reserve_bytes is None:
        temp_reserve = max(int(minimum_reserve_bytes),
                           int(temp_disk.total * float(reserve_fraction)))
    else:
        temp_reserve = int(reserve_bytes)
    temp_required = int(working) + int(temp_reserve)
    temp_available = int(temp_disk.free)
    if temp_available < temp_required:
        raise BackupError(
            "Insufficient SQLite temporary storage space for compaction: "
            f"required {temp_required} bytes (working {working} + reserve "
            f"{temp_reserve}), available {temp_available} bytes at "
            f"{temp_root}. No files were created. Set SQLITE_TMPDIR/TMPDIR to "
            "a filesystem with sufficient free space or free capacity.")
    temporary = _write_private_temp(destination_path)
    published = False
    try:
        _copy_snapshot(source_path, temporary)
        os.chmod(temporary, 0o600)
        connection = sqlite3.connect(str(temporary), timeout=30)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=30000")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA temp_store=FILE")
            auto_vacuum_before = connection.execute(
                "PRAGMA auto_vacuum").fetchone()[0]
            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
            page_count_before = connection.execute(
                "PRAGMA page_count").fetchone()[0]
            freelist_before = connection.execute(
                "PRAGMA freelist_count").fetchone()[0]
            evidence_before = _evidence_sha256(connection)
            if enable_incremental_auto_vacuum and auto_vacuum_before != 2:
                connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
            # VACUUM on the private temporary snapshot only; requires writable
            # SQLite temporary storage in addition to destination capacity.
            connection.execute("VACUUM")
            connection.commit()
            evidence_after = _evidence_sha256(connection)
            if evidence_after != evidence_before:
                raise BackupError(
                    "Compaction evidence digest mismatch; refusing publish")
            auto_vacuum_after = connection.execute(
                "PRAGMA auto_vacuum").fetchone()[0]
            page_count_after = connection.execute(
                "PRAGMA page_count").fetchone()[0]
            freelist_after = connection.execute(
                "PRAGMA freelist_count").fetchone()[0]
        finally:
            connection.close()
        _cleanup_sidecars(temporary)
        verification = check_database(
            temporary, full=full_check, foreign_keys=True)
        if not verification["ok"]:
            raise BackupError(
                "Compacted database verification failed: " +
                json.dumps(verification["checks"], sort_keys=True))
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        compacted_bytes = temporary.stat().st_size
        _link_no_overwrite(temporary, destination_path)
        published = True
        temporary.unlink(missing_ok=True)
        _cleanup_sidecars(temporary)
        main_after = source_path.stat()
        source_unchanged = (
            main_after.st_size == main_before.st_size and
            main_after.st_mtime_ns == main_before.st_mtime_ns and
            (wal_before_path.stat().st_size
             if wal_before_path.is_file() else 0) == wal_before)
        return {
            "format": COMPACTION_FORMAT,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_database": str(source_path),
            "destination_database": str(destination_path),
            "schema_version": verification["schema"]["schema_version"],
            "source_bytes": int(main_before.st_size),
            "source_wal_bytes": int(wal_before),
            "estimated_source_bytes": estimated,
            "compacted_bytes": int(compacted_bytes),
            "reclaimed_bytes": max(0, estimated - int(compacted_bytes)),
            "page_size": int(page_size),
            "page_count_before": int(page_count_before),
            "page_count_after": int(page_count_after),
            "freelist_pages_before": int(freelist_before),
            "freelist_pages_after": int(freelist_after),
            "auto_vacuum_before": int(auto_vacuum_before),
            "auto_vacuum_after": int(auto_vacuum_after),
            "evidence_sha256_before": evidence_before,
            "evidence_sha256_after": evidence_after,
            "evidence_unchanged": evidence_before == evidence_after,
            "verification": verification,
            "capacity_check": capacity,
            "temp_storage_check": {
                "root": str(temp_root),
                "available_bytes": temp_available,
                "required_bytes": temp_required,
                "working_bytes": int(working),
                "reserve_bytes": temp_reserve,
            },
            "source_unchanged": source_unchanged,
            "published_without_overwrite": True,
            "sqlite_version": sqlite3.sqlite_version,
            "vacuum_requires_writable_temp": True,
            "vacuum_note": _vacuum_temp_note(),
            "note": (
                "Operator-approved offline compaction only; destination is a "
                "new verified copy and the source database was not modified."),
            "elapsed_seconds": round(time.perf_counter() - started, 4),
        }
    except BaseException:
        if not published:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            _cleanup_sidecars(temporary)
        raise


def restore_backup(source: str | os.PathLike[str],
                   destination: str | os.PathLike[str], *,
                   full_check: bool = True,
                   reserve_bytes: int | None = None,
                   minimum_reserve_bytes: int = DEFAULT_MIN_RESERVE_BYTES,
                   reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
                   store_kind: str | None = None
                   ) -> dict[str, Any]:
    """Restore a verified backup into a NEW path; never replaces an existing DB."""
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(f"Backup source does not exist or is not a file: {source_path}")
    if store_kind is not None and not _valid_store_kind(store_kind):
        raise BackupError(f"Invalid store_kind: {store_kind!r}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Restore source and destination must be different files")
    _reject_source_sidecar_destination(
        source_path, destination_path, "Restore")
    _require_capacity(
        source_path, destination_path, operation="restore",
        reserve_bytes=reserve_bytes,
        minimum_reserve_bytes=minimum_reserve_bytes,
        reserve_fraction=reserve_fraction)
    if store_kind is None:
        store_kind = _metadata_store_kind(source_path)
    verification = check_database(
        source_path, full=full_check, foreign_keys=True, store_kind=store_kind)
    if not verification["ok"]:
        raise BackupError(
            "Restore source failed verification; refusing to restore: " +
            json.dumps(verification["checks"], sort_keys=True))
    temporary = _write_private_temp(destination_path)
    created = False
    try:
        if not _copy_backup_artifact(source_path, temporary):
            _copy_snapshot(source_path, temporary)
        os.chmod(temporary, 0o600)
        restored_check = check_database(
            temporary, full=full_check, foreign_keys=True,
            store_kind=store_kind)
        if not restored_check["ok"]:
            raise BackupError("Restored database failed verification")
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        _link_no_overwrite(temporary, destination_path)
        created = True
        temporary.unlink(missing_ok=True)
        _cleanup_sidecars(temporary)
        return {
            "format": "ari-sofar-sqlite-restore/1",
            "source_backup": str(source_path),
            "destination_database": str(destination_path),
            "store_kind": restored_check.get("store_kind"),
            "store_version": restored_check.get("store_version"),
            "version": restored_check.get("version"),
            "schema_version": restored_check["schema"]["schema_version"],
            "bytes": destination_path.stat().st_size,
            "verification": restored_check,
            "elapsed_seconds": round(time.perf_counter() - started, 4),
            "note": ("Restored to a new path only. If replacing an installation, "
                     "stop the service and follow the documented offline sidecar "
                     "procedure; this command never overwrites an existing database."),
        }
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        _cleanup_sidecars(temporary)
        if created:
            destination_path.unlink(missing_ok=True)
        raise

# Descriptive aliases for operator tooling/tests; same offline compaction API.
compact_sqlite_database = compact_database
reclaim_database = compact_database
