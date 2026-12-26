"""Safe SQLite backup, integrity verification and offline restore helpers.

Uses SQLite's online backup API so a consistent snapshot can be taken from a
WAL-mode database while acquisition is writing.  A backup is never a naive
file copy of an active WAL database and an existing destination is never
overwritten silently.  These commands inspect evidence integrity only; they do
not claim physical measurement accuracy.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from typing import Any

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


def _sidecars(path: Path) -> tuple[Path, Path]:
    return (Path(str(path) + "-wal"), Path(str(path) + "-shm"))


def _destination_conflicts(path: Path) -> list[Path]:
    path = Path(path)
    candidates = [path, *_sidecars(path),
                  Path(str(path) + ".backup.json")]
    return [candidate for candidate in candidates if candidate.exists()]
    # Kept intentionally conservative: even a leftover sidecar protects data.


def _ro_connect(path: Path, timeout: float = 30.0) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=timeout)
    connection.row_factory = sqlite3.Row
    return connection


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
                  metadata_extra: dict[str, Any] | None = None
                  ) -> dict[str, Any]:
    """Create and verify an atomic private backup of a SQLite database."""
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(f"Source database does not exist or is not a file: {source_path}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Source and destination must be different files")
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
        # Keep the link creation atomic and clean temp files.
        temporary.unlink(missing_ok=True)
        metadata_temp.unlink(missing_ok=True)
        return metadata
    except BaseException:
        for path in (temporary, metadata_temp):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        if metadata_created:
            metadata_path.unlink(missing_ok=True)
        if destination_created:
            destination_path.unlink(missing_ok=True)
        raise


def restore_backup(source: str | os.PathLike[str],
                   destination: str | os.PathLike[str], *,
                   full_check: bool = True) -> dict[str, Any]:
    """Restore a verified backup into a NEW path; never replaces an existing DB."""
    started = time.perf_counter()
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise BackupError(f"Backup source does not exist or is not a file: {source_path}")
    destination_path = _destination_path(destination)
    if destination_path.resolve(strict=False) == source_path:
        raise BackupError("Restore source and destination must be different files")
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
        if created:
            destination_path.unlink(missing_ok=True)
        raise
