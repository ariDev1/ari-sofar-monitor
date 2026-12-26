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
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True, timeout=timeout)
    connection.row_factory = sqlite3.Row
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


def _schema_report(connection: sqlite3.Connection) -> dict[str, Any]:
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    indexes = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
    missing_tables = [name for name in REQUIRED_TABLES if name not in tables]
    try:
        row = connection.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
        version = row[0] if row else None
    except sqlite3.Error:
        version = None
    required = REQUIRED_INDEXES_BY_VERSION.get(version)
    missing_indexes = ([name for name in required if name not in indexes]
                       if required is not None else [])
    return {
        "schema_version": version,
        "missing_tables": missing_tables,
        "required_indexes_known_for_schema": required is not None,
        "missing_indexes": missing_indexes,
        "table_count": len(tables),
        "index_count": len(indexes),
    }


def check_database(path: str | os.PathLike[str], *,
                   full: bool = False,
                   foreign_keys: bool = True) -> dict[str, Any]:
    """Run configurable SQLite integrity/schema checks.

    ``quick_check`` is cheaper than ``integrity_check`` (it skips full index
    cross-checking); ``foreign_key_check`` scans declared relationships and can
    be expensive on very large databases. Neither is run automatically at
    application startup.
    """
    started = time.perf_counter()
    database = Path(path).expanduser()
    report: dict[str, Any] = {
        "database": str(database),
        "checks": {},
        "warnings": [],
        "ok": False,
    }
    if not database.is_file():
        raise BackupError(f"Database does not exist or is not a file: {database}")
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
        schema = _schema_report(connection)
        report["schema"] = schema
        schema_ok = (not schema["missing_tables"] and
                     schema["required_indexes_known_for_schema"] and
                     not schema["missing_indexes"] and
                     schema["schema_version"] is not None)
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
        if schema["schema_version"] not in REQUIRED_INDEXES_BY_VERSION:
            report["warnings"].append(
                f"Schema version {schema['schema_version']} has no known "
                "required-index list in this application")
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
                raise BackupError(
                    "Source database changed during clean main-file snapshot; "
                    "retry with the service stopped or sidecars present")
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


def create_backup(source: str | os.PathLike[str],
                  destination: str | os.PathLike[str], *,
                  full_check: bool = False,
                  metadata_extra: dict[str, Any] | None = None,
                  reserve_bytes: int | None = None,
                  minimum_reserve_bytes: int = DEFAULT_MIN_RESERVE_BYTES,
                  reserve_fraction: float = DEFAULT_RESERVE_FRACTION
                  ) -> dict[str, Any]:
    """Create and verify an atomic private backup of a SQLite database."""
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(f"Source database does not exist or is not a file: {source_path}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Source and destination must be different files")
    # Refuse before creating any temp/destination/metadata file.
    _require_capacity(
        source_path, destination_path, operation="backup",
        reserve_bytes=reserve_bytes,
        minimum_reserve_bytes=minimum_reserve_bytes,
        reserve_fraction=reserve_fraction)
    metadata_path = Path(str(destination_path) + ".backup.json")
    temporary = _write_private_temp(destination_path)
    metadata_temp = _write_private_temp(metadata_path)
    destination_created = metadata_created = False
    try:
        _copy_snapshot(source_path, temporary)
        os.chmod(temporary, 0o600)
        verification = check_database(temporary, full=full_check, foreign_keys=True)
        if not verification["ok"]:
            raise BackupError(
                "Backup verification failed: " +
                json.dumps(verification["checks"], sort_keys=True))
        metadata = {
            "format": "ari-sofar-sqlite-backup/1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_database": str(source_path),
            "backup_database": str(destination_path),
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
                         "backup_database", "schema_version", "bytes",
                         "verification", "sqlite_version", "restore_policy",
                         "note"}
            conflicts = sorted(protected & set(metadata_extra))
            if conflicts:
                raise BackupError(
                    "metadata_extra may not replace protected fields: "
                    + ", ".join(conflicts))
            metadata.update(metadata_extra)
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
        metadata["elapsed_seconds"] = round(time.perf_counter() - started, 4)
        # Keep the link creation atomic and clean temp files/sidecars.
        temporary.unlink(missing_ok=True)
        metadata_temp.unlink(missing_ok=True)
        _cleanup_sidecars(temporary)
        _cleanup_sidecars(metadata_temp)
        return metadata
    except BaseException:
        for path in (temporary, metadata_temp):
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
                   reserve_fraction: float = DEFAULT_RESERVE_FRACTION
                   ) -> dict[str, Any]:
    """Restore a verified backup into a NEW path; never replaces an existing DB."""
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(f"Backup source does not exist or is not a file: {source_path}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Restore source and destination must be different files")
    _require_capacity(
        source_path, destination_path, operation="restore",
        reserve_bytes=reserve_bytes,
        minimum_reserve_bytes=minimum_reserve_bytes,
        reserve_fraction=reserve_fraction)
    verification = check_database(source_path, full=full_check, foreign_keys=True)
    if not verification["ok"]:
        raise BackupError(
            "Restore source failed verification; refusing to restore: " +
            json.dumps(verification["checks"], sort_keys=True))
    temporary = _write_private_temp(destination_path)
    created = False
    try:
        _copy_snapshot(source_path, temporary)
        os.chmod(temporary, 0o600)
        restored_check = check_database(temporary, full=full_check, foreign_keys=True)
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
