"""Non-destructive recovery inventory, capacity planning and restore rehearsal.

This module is intentionally separate from production acquisition/control
paths.  Read-only inventory uses ``stat``/file-header reads and SQLite
``mode=ro&immutable=1`` connections for main-file metadata only; it never
creates WAL/SHM sidecars and never modifies the inspected files.  Backup,
validation and rehearsal operations require explicit paths and only create
new destinations.  SQLite snapshots use the existing online backup API from
:mod:`ari_sofar.backup`; they never copy live WAL files naively and never
run maintenance SQL against a source database.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import sys
from typing import Any

from . import __version__ as APPLICATION_VERSION
from .backup import (
    BackupError,
    check_database,
    create_backup,
    restore_backup,
)
from .revision import running_manifest
from .storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly, sqlite_header_is_wal,
)

MANIFEST_FORMAT = "ari-sofar-recovery-manifest/1"
INVENTORY_FORMAT = "ari-sofar-recovery-inventory/1"
CAPACITY_FORMAT = "ari-sofar-recovery-capacity/1"
VALIDATION_FORMAT = "ari-sofar-recovery-validation/1"
PERMISSIONS_FORMAT = "ari-sofar-recovery-permissions/1"
REHEARSAL_FORMAT = "ari-sofar-restore-rehearsal/1"
BACKUP_METADATA_FORMAT = "ari-sofar-sqlite-backup/1"
SQLITE_MAGIC = b"SQLite format 3\x00"

DEFAULT_MIN_RESERVE_BYTES = 1024 ** 3
DEFAULT_RESERVE_FRACTION = 0.05
ROLE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

# Explicit complete-scope role profiles.  A production backup manifest must
# declare one of these profiles (or an explicit required_roles/complete scope);
# validation otherwise fails closed rather than reporting an incomplete set ok.
RECOVERY_PROFILES: dict[str, tuple[str, ...]] = {
    "workstation_viewer": (
        "measurement_db",
        "ems_research_db",
        "control_audit_db",
        "system_log_db",
        "config",
        "ems_config",
        "acquisition_state",
        "retention_state",
        "control_recovery_snapshots",
        "control_profiles",
        "runtime_manifest",
        "systemd_user_units",
        "ssh_config",
        "tokens",
    ),
    "omarchy_control": (
        "gateway_config",
        "gateway_tokens",
        "local_acquisition_config",
        "local_acquisition_tokens",
        "local_acquisition_state",
        "summaries_db",
        "energy_state",
        "protection_state",
        "local_acquisition_events",
        "local_acquisition_sessions",
        "pcu_dual_restoration_journal",
        "pcu_dual_trial_ledger",
        "pcu_dual_last_verified",
        "ems_controller_config",
        "ems_controller_tokens",
        "ems_controller_execution_state",
        "ems_controller_original_snapshot",
        "ems_controller_events",
        "systemd_user_units",
    ),
}


def profile_required_roles(profile: str) -> tuple[str, ...]:
    if profile not in RECOVERY_PROFILES:
        raise RecoveryError(
            f"Unknown recovery profile {profile!r}; known profiles: "
            + ", ".join(sorted(RECOVERY_PROFILES)))
    return RECOVERY_PROFILES[profile]


def _package_versions() -> dict[str, str | None]:
    from importlib import metadata
    result: dict[str, str | None] = {}
    for name in ("ari-sofar-monitor", "aiohttp", "pyserial", "pysolarmanv5"):
        try:
            result[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            result[name] = None
    return result


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _default_provenance() -> dict[str, Any]:
    manifest = running_manifest()
    source_root = (Path(manifest.get("source_root")).expanduser()
                   if isinstance(manifest, Mapping) and
                   manifest.get("source_root") else None)
    dependency_source = None
    if source_root is not None and (source_root / "pyproject.toml").is_file():
        dependency_source = source_root / "pyproject.toml"
    else:
        fallback = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if fallback.is_file():
            dependency_source = fallback
    dependency_fingerprint = None
    if dependency_source is not None:
        dependency_fingerprint = "sha256:" + _sha256_file(dependency_source)
    venv_material = {
        "python_version": sys.version,
        "packages": _package_versions(),
    }
    venv_fingerprint = "sha256:" + hashlib.sha256(
        json.dumps(venv_material, sort_keys=True, separators=(",", ":"))
        .encode("utf-8")).hexdigest()
    return {
        "application_version": APPLICATION_VERSION,
        "deployment_revision": (
            manifest.get("revision") if isinstance(manifest, Mapping) else None),
        "deployment_id": (
            manifest.get("deployment_id") if isinstance(manifest, Mapping)
            else None),
        "revision_source": (
            "deployment_manifest" if isinstance(manifest, Mapping)
            else "unmanaged"),
        "dependency_fingerprint": dependency_fingerprint,
        "venv_fingerprint": venv_fingerprint,
        "python_version": sys.version.split()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "packages": _package_versions(),
    }


class RecoveryError(RuntimeError):
    """Base error for non-destructive recovery tooling."""


class RecoveryCapacityError(RecoveryError):
    """Destination does not have enough free space for the requested set."""


class RecoveryValidationError(RecoveryError):
    """A backup manifest or restored set failed validation."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalise_items(items: Mapping[str, Any] | Iterable[tuple[str, Any]]) -> list[tuple[str, Path]]:
    raw = list(items.items()) if isinstance(items, Mapping) else list(items)
    normalised: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for role, path in raw:
        role = str(role)
        if not ROLE_PATTERN.match(role):
            raise RecoveryError(f"Invalid asset role: {role!r}")
        if role in seen:
            raise RecoveryError(f"Duplicate asset role: {role!r}")
        seen.add(role)
        normalised.append((role, Path(path).expanduser()))
    if not normalised:
        raise RecoveryError("At least one recovery asset is required")
    return normalised


def _private_file_mode_ok(mode: int, *, max_mode: int = 0o600) -> bool:
    """True when a file has no group/other bits or unexpected owner bits."""
    return stat.S_IMODE(mode) & ~max_mode == 0


def _private_dir_mode_ok(mode: int, *, max_mode: int = 0o700) -> bool:
    return stat.S_IMODE(mode) & ~max_mode == 0


def _mode_text(mode: int) -> str:
    return f"{stat.S_IMODE(mode):04o}"


def _header_bytes(path: Path, count: int = 20) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(count)
    except OSError:
        return b""


def _is_sqlite_file(path: Path) -> bool:
    return _header_bytes(path, len(SQLITE_MAGIC)) == SQLITE_MAGIC


def _header_uses_wal(path: Path) -> bool:
    header = _header_bytes(path, 20)
    return len(header) >= 20 and (header[18] == 2 or header[19] == 2)


def _sidecar_info(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists():
            st = sidecar.stat()
            result[suffix[1:]] = {
                "path": str(sidecar),
                "exists": True,
                "size_bytes": st.st_size,
                "mode": _mode_text(st.st_mode),
                "private_mode_ok": _private_file_mode_ok(stat.S_IMODE(st.st_mode)),
                "mtime_utc": datetime.fromtimestamp(
                    st.st_mtime, timezone.utc).isoformat(),
            }
        else:
            result[suffix[1:]] = {
                "path": str(sidecar),
                "exists": False,
                "size_bytes": 0,
                "mode": None,
                "private_mode_ok": None,
                "mtime_utc": None,
            }
    return result


def _read_sqlite_metadata_immutable(path: Path) -> dict[str, Any]:
    """Read SQLite metadata without creating sidecars or ignoring live WAL.

    A cleanly closed WAL-header main file with neither sidecar (or a rollback
    journal database) can safely use ``immutable=1`` main-file metadata.
    A live WAL database with both sidecars is read through the guarded
    read-only WAL connection so committed WAL frames are included (no new
    files are created; existing SHM lock metadata may be touched by SQLite).
    A WAL database with incomplete sidecars is reported unavailable instead of
    reading stale main-file-only metadata with ``immutable=1``.
    """
    header_wal = sqlite_header_is_wal(path)
    wal = Path(str(path) + "-wal")
    shm = Path(str(path) + "-shm")
    clean_closed_wal = (
        header_wal and not wal.exists() and not shm.exists())
    live_wal = header_wal and wal.is_file() and shm.is_file()
    if header_wal and not clean_closed_wal and not live_wal:
        return {
            "metadata_source": "wal_sidecar_unavailable_read_only",
            "side_effects": "none_no_sqlite_open_performed",
            "error": "wal_database_shm_sidecar_absent",
        }
    metadata_source = (
        "live_wal_read_only_includes_wal" if live_wal else
        "main_file_immutable_read_only_ignores_wal")
    side_effects = (
        "no_new_sidecars_existing_shm_read_locks_may_update"
        if live_wal else "none_expected_no_sidecars_created")
    connection: sqlite3.Connection | None = None
    try:
        if live_wal:
            connection = open_sqlite_readonly(
                path, timeout=5.0, busy_timeout_ms=5000,
                allow_clean_closed_immutable=False)
        else:
            uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
            connection = sqlite3.connect(uri, uri=True, timeout=5.0)
            connection.execute("PRAGMA query_only=ON")
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        page_count = connection.execute("PRAGMA page_count").fetchone()[0]
        freelist_count = connection.execute("PRAGMA freelist_count").fetchone()[0]
        auto_vacuum = connection.execute("PRAGMA auto_vacuum").fetchone()[0]
        schema_version = None
        try:
            row = connection.execute(
                "SELECT version FROM schema_info LIMIT 1").fetchone()
            schema_version = row[0] if row else None
        except sqlite3.Error:
            schema_version = None
        return {
            "metadata_source": metadata_source,
            "side_effects": side_effects,
            "page_size": page_size,
            "page_count": page_count,
            "allocated_bytes": page_size * page_count,
            "freelist_pages": freelist_count,
            "freelist_bytes": page_size * freelist_count,
            "freelist_percent": round(
                (100.0 * freelist_count / page_count), 2) if page_count else 0.0,
            "auto_vacuum": auto_vacuum,
            "schema_version": schema_version,
        }
    except ReadOnlySqliteUnavailable as exc:
        return {
            "metadata_source": metadata_source,
            "side_effects": side_effects,
            "error": exc.reason,
        }
    except sqlite3.Error as exc:
        return {
            "metadata_source": metadata_source,
            "side_effects": side_effects,
            "error": str(exc),
        }
    finally:
        if connection is not None:
            connection.close()


def inspect_recovery_path(
        path: str | os.PathLike[str], *,
        role: str | None = None,
        read_database: bool = True) -> dict[str, Any]:
    """Return stat/header/safe-SQLite-metadata for one path (no writes)."""
    target = Path(path).expanduser()
    record: dict[str, Any] = {
        "role": role,
        "path": str(target),
        "exists": target.exists(),
        "is_symlink": target.is_symlink(),
    }
    if not target.exists():
        return record
    st = target.stat()
    mode = stat.S_IMODE(st.st_mode)
    is_file = target.is_file()
    is_dir = target.is_dir()
    record.update({
        "is_file": is_file,
        "is_dir": is_dir,
        "size_bytes": st.st_size,
        "mode": _mode_text(mode),
        "mode_bits": mode,
        "private_mode_ok": (
            _private_file_mode_ok(mode) if is_file else
            _private_dir_mode_ok(mode) if is_dir else False),
        "mtime_utc": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
    })
    if is_file and _is_sqlite_file(target):
        record["sqlite"] = {
            "header_journal_mode": "wal" if _header_uses_wal(target) else "rollback",
            "wal": None,
            "shm": None,
        }
        if read_database:
            record["sqlite"].update(_read_sqlite_metadata_immutable(target))
        sides = _sidecar_info(target)
        record["sqlite"]["wal"] = sides["wal"]
        record["sqlite"]["shm"] = sides["shm"]
    return record


def inventory_paths(
        items: Mapping[str, Any] | Iterable[tuple[str, Any]], *,
        read_database: bool = True) -> dict[str, Any]:
    """Build a sanitized metadata inventory for explicitly listed assets."""
    entries = [
        inspect_recovery_path(path, role=role, read_database=read_database)
        for role, path in _normalise_items(items)
    ]
    missing = [entry["role"] for entry in entries if not entry.get("exists")]
    unsafe_modes = []
    for entry in entries:
        if not entry.get("exists"):
            continue
        if not entry.get("private_mode_ok", False):
            unsafe_modes.append({
                "role": entry["role"],
                "path": entry["path"],
                "kind": "dir" if entry.get("is_dir") else "file",
                "mode": entry["mode"],
            })
        sqlite_meta = entry.get("sqlite")
        if isinstance(sqlite_meta, dict):
            for sidecar in ("wal", "shm"):
                side = sqlite_meta.get(sidecar)
                if isinstance(side, dict) and side.get("exists") and not side.get("private_mode_ok"):
                    unsafe_modes.append({
                        "role": f"{entry['role']}:{sidecar}",
                        "path": side["path"],
                        "kind": "file",
                        "mode": side["mode"],
                    })
    return {
        "format": INVENTORY_FORMAT,
        "observed_at": _utc_now(),
        "read_only": True,
        "summary": {
            "item_count": len(entries),
            "missing_count": len(missing),
            "missing_roles": missing,
            "unsafe_private_mode_count": len(unsafe_modes),
        },
        "unsafe_private_modes": unsafe_modes,
        "items": entries,
    }


def audit_private_permissions(
        items: Mapping[str, Any] | Iterable[tuple[str, Any]], *,
        require_existing: bool = True,
        max_file_mode: int = 0o600,
        max_dir_mode: int = 0o700) -> dict[str, Any]:
    """Check that listed private files/directories have no group/other bits."""
    violations: list[dict[str, Any]] = []
    missing: list[str] = []
    checked: list[dict[str, Any]] = []
    for role, path in _normalise_items(items):
        target = Path(path).expanduser()
        if not target.exists():
            missing.append(role)
            continue
        st = target.lstat()
        mode = stat.S_IMODE(st.st_mode)
        is_symlink = stat.S_ISLNK(st.st_mode)
        is_dir = stat.S_ISDIR(st.st_mode)
        is_file = stat.S_ISREG(st.st_mode)
        expected = max_dir_mode if is_dir else max_file_mode
        allowed = bool(
            not is_symlink and
            ((is_dir and _private_dir_mode_ok(mode, max_mode=max_dir_mode)) or
             (is_file and _private_file_mode_ok(mode, max_mode=max_file_mode))))
        item = {
            "role": role,
            "path": str(target),
            "mode": _mode_text(mode),
            "kind": "symlink" if is_symlink else "dir" if is_dir else "file" if is_file else "other",
            "ok": allowed,
        }
        checked.append(item)
        if not allowed:
            violations.append({
                **item,
                "reason": "symlink_not_allowed" if is_symlink else "unsafe_private_mode",
                "expected_mode_subset_of": _mode_text(expected),
            })
    ok = not violations and (bool(missing) is False if require_existing else True)
    if require_existing and missing:
        ok = False
    return {
        "format": PERMISSIONS_FORMAT,
        "checked_at": _utc_now(),
        "ok": ok,
        "violations": violations,
        "missing": missing,
        "checked": checked,
    }


def _existing_ancestor(path: Path) -> Path:
    candidate = path
    while not candidate.exists():
        if candidate.parent == candidate:
            break
        candidate = candidate.parent
    return candidate


def estimate_backup_capacity(
        sources: Mapping[str, Any] | Iterable[tuple[str, Any]],
        destination_dir: str | os.PathLike[str], *,
        reserve_bytes: int | None = None,
        minimum_reserve_bytes: int = DEFAULT_MIN_RESERVE_BYTES,
        reserve_fraction: float = DEFAULT_RESERVE_FRACTION,
        working_bytes: int = 0,
        available_bytes: int | None = None,
        total_bytes: int | None = None) -> dict[str, Any]:
    """Estimate output/required bytes and destination free space (no writes).

    SQLite output estimates conservatively include the full main-file size
    (never relying on file-copy semantics) plus any current WAL bytes.  The
    default reserve policy is the greater of ``minimum_reserve_bytes`` and
    ``reserve_fraction`` of the destination filesystem total.
    """
    if working_bytes < 0:
        raise RecoveryError("working_bytes must be >= 0")
    if reserve_fraction < 0:
        raise RecoveryError("reserve_fraction must be >= 0")
    items = _normalise_items(sources)
    destination = Path(destination_dir).expanduser()
    if destination.exists() and not destination.is_dir():
        raise RecoveryError(
            f"Backup destination is not a directory: {destination}")
    parent = destination
    if not destination.exists():
        parent = destination.parent
        if not parent.exists():
            parent = _existing_ancestor(parent)
    if not parent.exists():
        raise RecoveryError("Destination parent directory does not exist")
    disk = shutil.disk_usage(parent)
    available = int(disk.free if available_bytes is None else available_bytes)
    total = int(disk.total if total_bytes is None else total_bytes)
    source_records: list[dict[str, Any]] = []
    total_output = 0
    for role, source in items:
        resolved = source.resolve()
        if not resolved.is_file():
            raise RecoveryError(
                f"Source asset {role!r} does not exist or is not a file: {source}")
        source_st = resolved.stat()
        wal = Path(str(resolved) + "-wal")
        wal_bytes = wal.stat().st_size if wal.exists() else 0
        kind = "file"
        estimated = source_st.st_size
        allocated = None
        if _is_sqlite_file(resolved):
            kind = "sqlite"
            meta = _read_sqlite_metadata_immutable(resolved)
            allocated = meta.get("allocated_bytes")
            if isinstance(allocated, int):
                estimated = max(source_st.st_size, allocated)
            else:
                estimated = source_st.st_size
            estimated += wal_bytes
        total_output += int(estimated)
        source_records.append({
            "role": role,
            "path": str(resolved),
            "kind": kind,
            "source_bytes": source_st.st_size,
            "wal_bytes": wal_bytes,
            "allocated_bytes": allocated,
            "estimated_output_bytes": int(estimated),
            "source_device": source_st.st_dev,
        })
    if reserve_bytes is None:
        reserve = max(int(minimum_reserve_bytes),
                      int(total * reserve_fraction))
        reserve_source = "policy_max_minimum_or_fraction"
    else:
        reserve = int(reserve_bytes)
        if reserve < 0:
            raise RecoveryError("reserve_bytes must be >= 0")
        reserve_source = "explicit"
    required = total_output + int(working_bytes) + reserve
    shortfall = max(0, required - available)
    dest_dev = parent.stat().st_dev
    source_devs = sorted({record["source_device"] for record in source_records})
    same_filesystem = dest_dev in source_devs
    for record in source_records:
        record.pop("source_device", None)
    return {
        "format": CAPACITY_FORMAT,
        "calculated_at": _utc_now(),
        "destination": str(destination),
        "destination_exists": destination.exists(),
        "destination_parent": str(parent),
        "sources": source_records,
        "total_output_bytes": total_output,
        "working_bytes": int(working_bytes),
        "reserve_bytes": reserve,
        "reserve_policy": {
            "source": reserve_source,
            "minimum_reserve_bytes": int(minimum_reserve_bytes),
            "reserve_fraction": reserve_fraction,
        },
        "required_bytes": required,
        "available_bytes": available,
        "total_filesystem_bytes": total,
        "shortfall_bytes": shortfall,
        "sufficient": shortfall == 0,
        "independent_filesystem": not same_filesystem,
        "same_filesystem_as_any_source": same_filesystem,
    }


def require_backup_capacity(
        sources: Mapping[str, Any] | Iterable[tuple[str, Any]],
        destination_dir: str | os.PathLike[str], **kwargs: Any) -> dict[str, Any]:
    """Return a capacity plan or refuse before any file/directory is created."""
    plan = estimate_backup_capacity(sources, destination_dir, **kwargs)
    if not plan["sufficient"]:
        raise RecoveryCapacityError(
            "Insufficient destination space: required "
            f"{plan['required_bytes']} bytes, available "
            f"{plan['available_bytes']} bytes, shortfall "
            f"{plan['shortfall_bytes']} bytes "
            f"(output {plan['total_output_bytes']} + working "
            f"{plan['working_bytes']} + reserve {plan['reserve_bytes']})")
    return plan


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _copy_plain_private(source: Path, destination: Path) -> dict[str, Any]:
    """Atomically copy a plain file to a new private destination."""
    if destination.exists() or destination.is_symlink():
        raise RecoveryError(
            f"Destination already exists; refusing to overwrite: {destination}")
    token = f"{os.getpid()}-{secrets.token_hex(6)}"
    temporary = destination.with_name(f".{destination.name}.{token}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    digest = hashlib.sha256()
    size = 0
    created = False
    try:
        with source.open("rb") as reader, os.fdopen(descriptor, "wb") as writer:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        os.chmod(temporary, 0o600)
        try:
            os.link(temporary, destination)
        except FileExistsError as exc:
            raise RecoveryError(
                f"Destination already exists; refusing to overwrite: {destination}") from exc
        except OSError as exc:
            raise RecoveryError(
                "Destination filesystem does not support no-overwrite hard "
                f"links; refusing plain-file copy: {destination}") from exc
        created = True
        temporary.unlink(missing_ok=True)
        _fsync_directory(destination.parent)
        return {
            "bytes": size,
            "sha256": digest.hexdigest(),
            "mode": _mode_text(destination.stat().st_mode),
        }
    finally:
        if not created:
            temporary.unlink(missing_ok=True)


def _write_json_new(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists() or path.is_symlink():
        raise RecoveryError(
            f"Destination already exists; refusing to overwrite: {path}")
    token = f"{os.getpid()}-{secrets.token_hex(6)}"
    temporary = path.with_name(f".{path.name}.{token}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        try:
            os.link(temporary, path)
        except FileExistsError as exc:
            raise RecoveryError(
                f"Destination already exists; refusing to overwrite: {path}") from exc
        except OSError as exc:
            raise RecoveryError(
                "Destination filesystem does not support no-overwrite hard "
                f"links; refusing JSON publish: {path}") from exc
        temporary.unlink(missing_ok=True)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _destination_dir_new(destination: str | os.PathLike[str]) -> Path:
    path = Path(destination).expanduser()
    if path.exists() or path.is_symlink():
        raise RecoveryError(
            f"Destination already exists; use a new directory: {path}")
    if not path.parent.is_dir():
        raise RecoveryError(
            f"Destination parent directory does not exist: {path.parent}")
    return path


def create_backup_set(
        sources: Mapping[str, Any] | Iterable[tuple[str, Any]],
        destination_dir: str | os.PathLike[str], *,
        full_check: bool = False,
        require_independent_filesystem: bool = False,
        profile: str | None = None,
        required_roles: Iterable[str] | None = None,
        declare_complete_scope: bool = False,
        provenance: Mapping[str, Any] | None = None,
        **capacity_options: Any) -> dict[str, Any]:
    """Create a verified backup set with explicit complete/incomplete scope."""
    items = _normalise_items(sources)
    role_names = {role for role, _path in items}
    required: set[str] = set()
    if profile is not None:
        required.update(profile_required_roles(profile))
    if required_roles is not None:
        required.update(str(role) for role in required_roles)
    if declare_complete_scope and not required:
        required.update(role_names)
    complete = bool(required)
    missing_inputs = sorted(required - role_names)
    if missing_inputs:
        raise RecoveryError(
            "Required recovery role(s) missing from sources: "
            + ", ".join(missing_inputs))
    destination = _destination_dir_new(destination_dir)
    plan = require_backup_capacity(items, destination, **capacity_options)
    if require_independent_filesystem and not plan["independent_filesystem"]:
        raise RecoveryError(
            "Destination is on the same filesystem as a source; an independent "
            "backup destination is required")
    provenance_doc = _default_provenance()
    if provenance is not None:
        if not isinstance(provenance, Mapping):
            raise RecoveryError("provenance must be a mapping")
        provenance_doc.update(dict(provenance))
    destination.mkdir(mode=0o700)
    os.chmod(destination, 0o700)
    created: list[Path] = []
    entries: list[dict[str, Any]] = []
    try:
        for role, source in sorted(items, key=lambda item: item[0]):
            resolved = source.resolve()
            if not resolved.is_file():
                raise RecoveryError(
                    f"Source asset {role!r} does not exist or is not a file: {source}")
            if _is_sqlite_file(resolved):
                backup_name = f"{role}.sqlite"
                backup_path = destination / backup_name
                nested_capacity = {
                    key: capacity_options[key]
                    for key in ("reserve_bytes", "minimum_reserve_bytes",
                                "reserve_fraction")
                    if key in capacity_options
                }
                metadata = create_backup(
                    source, backup_path, full_check=full_check,
                    **nested_capacity,
                    metadata_extra={
                        "application_version":
                            provenance_doc.get("application_version"),
                        "deployment_revision":
                            provenance_doc.get("deployment_revision"),
                        "deployment_id": provenance_doc.get("deployment_id"),
                        "dependency_fingerprint":
                            provenance_doc.get("dependency_fingerprint"),
                        "venv_fingerprint":
                            provenance_doc.get("venv_fingerprint"),
                    })
                metadata_path = Path(str(backup_path) + ".backup.json")
                created.append(metadata_path)
                created.append(backup_path)
                entry = {
                    "role": role,
                    "kind": "sqlite",
                    "source_path": str(resolved),
                    "source_bytes": resolved.stat().st_size,
                    "backup_file": backup_name,
                    "backup_metadata_file": metadata_path.name,
                    "bytes": backup_path.stat().st_size,
                    "sha256": _sha256_file(backup_path),
                    "schema_version": metadata["schema_version"],
                    "verification_ok": bool(metadata["verification"]["ok"]),
                    "mode": _mode_text(backup_path.stat().st_mode),
                }
            else:
                suffix = resolved.suffix
                if not suffix or len(suffix) > 10 or not re.match(r"^\.[A-Za-z0-9._-]+$", suffix):
                    suffix = ".bin"
                backup_name = f"{role}{suffix}"
                backup_path = destination / backup_name
                copied = _copy_plain_private(resolved, backup_path)
                created.append(backup_path)
                entry = {
                    "role": role,
                    "kind": "file",
                    "source_path": str(resolved),
                    "source_bytes": resolved.stat().st_size,
                    "backup_file": backup_name,
                    "bytes": copied["bytes"],
                    "sha256": copied["sha256"],
                    "mode": copied["mode"],
                }
            entries.append(entry)
        manifest = {
            "format": MANIFEST_FORMAT,
            "created_at": _utc_now(),
            "manifest_file": "RECOVERY-MANIFEST.json",
            "scope": {
                "complete": complete,
                "profile": profile,
                "required_roles": sorted(required),
            },
            "provenance": provenance_doc,
            "sqlite_version": sqlite3.sqlite_version,
            "entries": entries,
            "capacity_check": {
                "required_bytes": plan["required_bytes"],
                "available_bytes": plan["available_bytes"],
                "reserve_bytes": plan["reserve_bytes"],
                "independent_filesystem": plan["independent_filesystem"],
            },
            "restore_policy": (
                "Restore only to new paths with the service stopped; verify "
                "integrity and evidence/audit hashes before swapping files; "
                "keep physical control disabled until separately authorized."),
            "note": (
                "Manifest contains metadata and hashes only, not credential or "
                "measurement contents. Credential files remain owner-only."),
        }
        manifest_path = destination / "RECOVERY-MANIFEST.json"
        _write_json_new(manifest_path, manifest)
        created.append(manifest_path)
        _fsync_directory(destination)
        result = dict(manifest)
        result["manifest_path"] = str(manifest_path)
        return result
    except BaseException:
        for path in reversed(created):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            destination.rmdir()
        except OSError:
            pass
        raise


def _safe_manifest_path(manifest_dir: Path, relative: str) -> Path | None:
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.parts:
        return None
    return manifest_dir / candidate


def validate_backup_set(
        manifest_path: str | os.PathLike[str], *,
        required_roles: Iterable[str] = (),
        profile: str | None = None,
        require_complete: bool = True,
        verify_hashes: bool = True,
        strict_modes: bool = True,
        run_database_checks: bool = False,
        full_check: bool = False) -> dict[str, Any]:
    """Validate a recovery manifest and every referenced backup/file."""
    path = Path(manifest_path).expanduser()
    errors: list[str] = []
    warnings: list[str] = []
    entries_report: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "format": VALIDATION_FORMAT,
        "checked_at": _utc_now(),
        "manifest": str(path),
        "ok": False,
        "errors": errors,
        "warnings": warnings,
        "entries": entries_report,
        "roles": [],
        "missing_roles": [],
    }
    if not path.is_file():
        errors.append("manifest_missing")
        return report
    if strict_modes and not _private_file_mode_ok(stat.S_IMODE(path.stat().st_mode)):
        errors.append(f"manifest_mode_not_private:{_mode_text(path.stat().st_mode)}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        errors.append(f"manifest_unreadable:{exc}")
        return report
    if not isinstance(manifest, dict):
        errors.append("manifest_not_object")
        return report
    if manifest.get("format") != MANIFEST_FORMAT:
        errors.append(f"manifest_format_invalid:{manifest.get('format')!r}")
    scope = manifest.get("scope")
    scope = scope if isinstance(scope, dict) else {}
    declared_required = scope.get("required_roles")
    declared_required_set = (
        {str(item) for item in declared_required}
        if isinstance(declared_required, list) else set())
    requested_required = {str(role) for role in required_roles}
    if profile is not None:
        try:
            requested_required.update(profile_required_roles(profile))
        except RecoveryError as exc:
            errors.append(f"profile_invalid:{exc}")
    complete_scope = bool(scope.get("complete") is True and
                          declared_required_set)
    report["scope"] = {
        "complete": complete_scope,
        "profile": scope.get("profile"),
        "declared_required_roles": sorted(declared_required_set),
        "requested_required_roles": sorted(requested_required),
    }
    if require_complete and not complete_scope:
        errors.append("manifest_scope_not_complete")
    if complete_scope and requested_required - declared_required_set:
        errors.append(
            "requested_roles_not_declared_in_complete_scope:"
            + ",".join(sorted(requested_required - declared_required_set)))
    effective_required = requested_required or declared_required_set
    manifest_dir = path.parent
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not entries:
        errors.append("manifest_entries_missing")
        entries = []
    seen_roles: set[str] = set()
    for index, entry in enumerate(entries):
        label = f"entry[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{label}:not_object")
            continue
        role = entry.get("role")
        if not isinstance(role, str) or not ROLE_PATTERN.match(role):
            errors.append(f"{label}:invalid_role")
            continue
        if role in seen_roles:
            errors.append(f"{role}:duplicate_role")
            continue
        seen_roles.add(role)
        kind = entry.get("kind")
        if kind not in ("sqlite", "file"):
            errors.append(f"{role}:invalid_kind:{kind!r}")
            continue
        backup_rel = entry.get("backup_file")
        if not isinstance(backup_rel, str):
            errors.append(f"{role}:backup_file_missing")
            continue
        backup_path = _safe_manifest_path(manifest_dir, backup_rel)
        if backup_path is None:
            errors.append(f"{role}:unsafe_backup_path")
            continue
        item_report: dict[str, Any] = {
            "role": role,
            "kind": kind,
            "backup_file": backup_rel,
            "ok": True,
        }
        entries_report.append(item_report)
        if not backup_path.is_file() or backup_path.is_symlink():
            item_report["ok"] = False
            errors.append(f"{role}:backup_file_missing_or_symlink")
            continue
        backup_mode = stat.S_IMODE(backup_path.stat().st_mode)
        item_report["mode"] = _mode_text(backup_mode)
        if strict_modes and not _private_file_mode_ok(backup_mode):
            item_report["ok"] = False
            errors.append(f"{role}:backup_mode_not_private:{_mode_text(backup_mode)}")
        expected_bytes = entry.get("bytes")
        actual_bytes = backup_path.stat().st_size
        if not isinstance(expected_bytes, int) or expected_bytes != actual_bytes:
            item_report["ok"] = False
            errors.append(
                f"{role}:size_mismatch:expected={expected_bytes}:actual={actual_bytes}")
        expected_sha = entry.get("sha256")
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            item_report["ok"] = False
            errors.append(f"{role}:sha256_missing_or_invalid")
        elif verify_hashes:
            actual_sha = _sha256_file(backup_path)
            item_report["sha256_ok"] = (actual_sha == expected_sha)
            if actual_sha != expected_sha:
                item_report["ok"] = False
                errors.append(f"{role}:sha256_mismatch")
        if kind == "sqlite":
            metadata_name = entry.get("backup_metadata_file")
            if not isinstance(metadata_name, str):
                item_report["ok"] = False
                errors.append(f"{role}:backup_metadata_missing")
            else:
                metadata_path = _safe_manifest_path(manifest_dir, metadata_name)
                if metadata_path is None or not metadata_path.is_file() or metadata_path.is_symlink():
                    item_report["ok"] = False
                    errors.append(f"{role}:backup_metadata_file_missing")
                else:
                    if strict_modes and not _private_file_mode_ok(
                            stat.S_IMODE(metadata_path.stat().st_mode)):
                        item_report["ok"] = False
                        errors.append(f"{role}:metadata_mode_not_private")
                    try:
                        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    except (OSError, UnicodeError, json.JSONDecodeError):
                        metadata = None
                        item_report["ok"] = False
                        errors.append(f"{role}:backup_metadata_unreadable")
                    if isinstance(metadata, dict):
                        if metadata.get("format") != BACKUP_METADATA_FORMAT:
                            item_report["ok"] = False
                            errors.append(f"{role}:backup_metadata_format_invalid")
                        if metadata.get("bytes") != actual_bytes:
                            item_report["ok"] = False
                            errors.append(f"{role}:metadata_size_mismatch")
                        if metadata.get("schema_version") != entry.get("schema_version"):
                            item_report["ok"] = False
                            errors.append(f"{role}:metadata_schema_mismatch")
                        verification = metadata.get("verification")
                        if not isinstance(verification, dict) or verification.get("ok") is not True:
                            item_report["ok"] = False
                            errors.append(f"{role}:metadata_verification_not_ok")
            if run_database_checks:
                try:
                    check = check_database(backup_path, full=full_check, foreign_keys=True)
                except BackupError as exc:
                    item_report["ok"] = False
                    errors.append(f"{role}:database_check_error:{exc}")
                else:
                    item_report["database_check_ok"] = bool(check.get("ok"))
                    if not check.get("ok"):
                        item_report["ok"] = False
                        errors.append(f"{role}:database_check_failed")
    missing_required = sorted(effective_required - seen_roles)
    report["missing_roles"] = missing_required
    for role in missing_required:
        errors.append(f"{role}:missing_from_manifest")
    report["roles"] = sorted(seen_roles)
    provenance = manifest.get("provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    required_provenance = (
        "application_version", "deployment_revision", "deployment_id",
        "dependency_fingerprint", "venv_fingerprint", "sqlite_version")
    missing_provenance = [
        key for key in required_provenance if key not in provenance]
    report["provenance"] = dict(provenance)
    if require_complete and missing_provenance:
        for key in missing_provenance:
            errors.append(f"manifest_provenance_missing:{key}")
    report["ok"] = not errors
    return report


def rehearse_restore_set(
        manifest_path: str | os.PathLike[str],
        destination_dir: str | os.PathLike[str], *,
        full_check: bool = True,
        require_independent_filesystem: bool = False,
        profile: str | None = None,
        required_roles: Iterable[str] = (),
        require_complete: bool = True,
        **capacity_options: Any) -> dict[str, Any]:
    """Restore a validated manifest into a new directory and verify hashes.

    Never overwrites an existing destination and never writes to the manifest
    directory or source backup files.
    """
    manifest_file = Path(manifest_path).expanduser()
    validation = validate_backup_set(
        manifest_file, required_roles=required_roles, profile=profile,
        require_complete=require_complete, verify_hashes=True,
        strict_modes=True)
    if not validation["ok"]:
        raise RecoveryValidationError(
            "Backup manifest validation failed: " + "; ".join(validation["errors"]))
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest_dir = manifest_file.parent
    entries = manifest["entries"]
    backup_sources: list[tuple[str, Path]] = []
    for entry in entries:
        source = _safe_manifest_path(manifest_dir, entry["backup_file"])
        if source is None:
            raise RecoveryValidationError(
                f"Unsafe backup path for {entry['role']}")
        backup_sources.append((entry["role"], source))
    destination = _destination_dir_new(destination_dir)
    plan = require_backup_capacity(backup_sources, destination, **capacity_options)
    if require_independent_filesystem and not plan["independent_filesystem"]:
        raise RecoveryError(
            "Restore rehearsal destination is on the same filesystem as the "
            "backup set; an independent destination is required")
    destination.mkdir(mode=0o700)
    os.chmod(destination, 0o700)
    created: list[Path] = []
    restored_entries: list[dict[str, Any]] = []
    try:
        for entry in entries:
            role = entry["role"]
            source = _safe_manifest_path(manifest_dir, entry["backup_file"])
            assert source is not None
            if entry["kind"] == "sqlite":
                restored_rel = f"{role}.sqlite"
                restored_path = destination / restored_rel
                nested_capacity = {
                    key: capacity_options[key]
                    for key in ("reserve_bytes", "minimum_reserve_bytes",
                                "reserve_fraction")
                    if key in capacity_options
                }
                restore_report = restore_backup(
                    source, restored_path, full_check=full_check,
                    **nested_capacity)
                created.append(restored_path)
                restored_sha = _sha256_file(restored_path)
                restored_meta = _read_sqlite_metadata_immutable(restored_path)
                restored_mode = stat.S_IMODE(restored_path.stat().st_mode)
                item = {
                    "role": role,
                    "kind": "sqlite",
                    "restored_file": restored_rel,
                    "bytes": restored_path.stat().st_size,
                    "sha256": restored_sha,
                    "byte_identical_to_backup": restored_sha == entry["sha256"],
                    "mode": _mode_text(restored_mode),
                    "private_mode_ok": _private_file_mode_ok(restored_mode),
                    "schema_version": restore_report.get("schema_version"),
                    "verification_ok": bool(
                        restore_report.get("verification", {}).get("ok")),
                    "page_count": restored_meta.get("page_count"),
                    "freelist_pages": restored_meta.get("freelist_pages"),
                }
            else:
                restored_rel = entry["backup_file"]
                restored_path = destination / restored_rel
                copied = _copy_plain_private(source, restored_path)
                created.append(restored_path)
                item = {
                    "role": role,
                    "kind": "file",
                    "restored_file": restored_rel,
                    "bytes": copied["bytes"],
                    "sha256": copied["sha256"],
                    "byte_identical_to_backup": copied["sha256"] == entry["sha256"],
                    "mode": copied["mode"],
                    "private_mode_ok": _private_file_mode_ok(
                        restored_path.stat().st_mode),
                }
            if not item["private_mode_ok"]:
                item["ok"] = False
            elif item["kind"] == "sqlite":
                item["ok"] = bool(item["verification_ok"])
            else:
                item["ok"] = bool(item["byte_identical_to_backup"])
            restored_entries.append(item)
        report = {
            "format": REHEARSAL_FORMAT,
            "completed_at": _utc_now(),
            "manifest": str(manifest_file),
            "destination": str(destination),
            "validation_ok": validation["ok"],
            "capacity_check": {
                "required_bytes": plan["required_bytes"],
                "available_bytes": plan["available_bytes"],
                "reserve_bytes": plan["reserve_bytes"],
                "independent_filesystem": plan["independent_filesystem"],
            },
            "entries": restored_entries,
            "ok": all(item.get("ok") for item in restored_entries),
        }
        report_path = destination / "RESTORE-REHEARSAL-REPORT.json"
        _write_json_new(report_path, report)
        created.append(report_path)
        _fsync_directory(destination)
        result = dict(report)
        result["report_path"] = str(report_path)
        return result
    except BaseException:
        for path in reversed(created):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            destination.rmdir()
        except OSError:
            pass
        raise


def _parse_asset_argument(value: str) -> tuple[str, Path]:
    if "=" not in value:
        raise argparse.ArgumentTypeError(
            "Asset must be ROLE=PATH, for example main=/path/to/store.sqlite")
    role, raw_path = value.split("=", 1)
    if not role or not raw_path:
        raise argparse.ArgumentTypeError("Asset must be ROLE=PATH")
    return role, Path(raw_path)


def _add_capacity_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reserve-bytes", type=int, default=None)
    parser.add_argument("--minimum-reserve-bytes", type=int,
                        default=DEFAULT_MIN_RESERVE_BYTES)
    parser.add_argument("--reserve-fraction", type=float,
                        default=DEFAULT_RESERVE_FRACTION)
    parser.add_argument("--working-bytes", type=int, default=0)
    parser.add_argument("--available-bytes", type=int, default=None,
                        help="Override free-space measurement (testing/planning only)")
    parser.add_argument("--total-bytes", type=int, default=None,
                        help="Override filesystem total-size measurement (testing/planning only)")
    parser.add_argument("--require-independent", action="store_true",
                        help="Refuse when destination shares a filesystem with a source")


def _capacity_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "reserve_bytes": args.reserve_bytes,
        "minimum_reserve_bytes": args.minimum_reserve_bytes,
        "reserve_fraction": args.reserve_fraction,
        "working_bytes": args.working_bytes,
        "available_bytes": args.available_bytes,
        "total_bytes": args.total_bytes,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ari_sofar.recovery",
        description="Non-destructive recovery inventory, capacity, manifest "
                    "validation and restore-rehearsal tooling.")
    subcommands = parser.add_subparsers(dest="command", required=True)

    inventory_parser = subcommands.add_parser(
        "inventory", help="Inspect explicit paths read-only")
    inventory_parser.add_argument("--item", action="append", required=True,
                                  type=_parse_asset_argument, metavar="ROLE=PATH")
    inventory_parser.add_argument("--no-db-metadata", action="store_true")

    capacity_parser = subcommands.add_parser(
        "capacity", help="Calculate/refuse backup capacity without writing")
    capacity_parser.add_argument("--destination", required=True)
    capacity_parser.add_argument("--source", action="append", required=True,
                                 type=_parse_asset_argument, metavar="ROLE=PATH")
    _add_capacity_options(capacity_parser)

    validate_parser = subcommands.add_parser(
        "validate", help="Validate a backup manifest set")
    validate_parser.add_argument("--manifest", required=True)
    validate_parser.add_argument("--required-role", action="append", default=[])
    validate_parser.add_argument("--profile",
                                 choices=sorted(RECOVERY_PROFILES),
                                 default=None)
    validate_parser.add_argument("--allow-incomplete", action="store_true")
    validate_parser.add_argument("--full-check", action="store_true")
    validate_parser.add_argument("--skip-hashes", action="store_true")
    validate_parser.add_argument("--allow-unsafe-modes", action="store_true")

    backup_parser = subcommands.add_parser(
        "backup-set", help="Create a new verified backup set and manifest")
    backup_parser.add_argument("--destination", required=True)
    backup_parser.add_argument("--source", action="append", required=True,
                               type=_parse_asset_argument, metavar="ROLE=PATH")
    backup_parser.add_argument("--profile",
                               choices=sorted(RECOVERY_PROFILES),
                               default=None)
    backup_parser.add_argument("--required-role", action="append", default=[])
    backup_parser.add_argument("--declare-complete", action="store_true")
    backup_parser.add_argument("--full-check", action="store_true")
    _add_capacity_options(backup_parser)

    rehearsal_parser = subcommands.add_parser(
        "rehearsal", help="Restore a manifest into a new directory and verify")
    rehearsal_parser.add_argument("--manifest", required=True)
    rehearsal_parser.add_argument("--destination", required=True)
    rehearsal_parser.add_argument("--profile",
                                  choices=sorted(RECOVERY_PROFILES),
                                  default=None)
    rehearsal_parser.add_argument("--allow-incomplete", action="store_true")
    rehearsal_parser.add_argument("--quick", action="store_true")
    _add_capacity_options(rehearsal_parser)

    permissions_parser = subcommands.add_parser(
        "permissions", help="Check private file/directory mode sets")
    permissions_parser.add_argument("--item", action="append", required=True,
                                    type=_parse_asset_argument, metavar="ROLE=PATH")
    permissions_parser.add_argument("--allow-missing", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "inventory":
            result = inventory_paths(
                args.item, read_database=not args.no_db_metadata)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 1 if result["summary"]["missing_count"] else 0
        if args.command == "capacity":
            plan = estimate_backup_capacity(
                args.source, args.destination, **_capacity_kwargs(args))
            print(json.dumps(plan, indent=2, sort_keys=True))
            return 0 if plan["sufficient"] else 2
        if args.command == "validate":
            report = validate_backup_set(
                args.manifest,
                required_roles=args.required_role,
                profile=args.profile,
                require_complete=not args.allow_incomplete,
                verify_hashes=not args.skip_hashes,
                strict_modes=not args.allow_unsafe_modes,
                run_database_checks=args.full_check,
                full_check=args.full_check)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["ok"] else 2
        if args.command == "backup-set":
            result = create_backup_set(
                args.source, args.destination,
                full_check=args.full_check,
                require_independent_filesystem=args.require_independent,
                profile=args.profile,
                required_roles=args.required_role,
                declare_complete_scope=args.declare_complete,
                **_capacity_kwargs(args))
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        if args.command == "rehearsal":
            result = rehearse_restore_set(
                args.manifest, args.destination,
                full_check=not args.quick,
                require_independent_filesystem=args.require_independent,
                profile=args.profile,
                require_complete=not args.allow_incomplete,
                **_capacity_kwargs(args))
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 2
        if args.command == "permissions":
            report = audit_private_permissions(
                args.item, require_existing=not args.allow_missing)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["ok"] else 2
    except (RecoveryError, BackupError, OSError) as exc:
        print(f"recovery error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
