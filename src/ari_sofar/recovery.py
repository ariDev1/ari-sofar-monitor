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
        # Persistent control/recovery state and authorization evidence.
        "restoration_attempt",
        "restoration_attempt_events",
        "unresolved_session_recovery",
        "authorization_templates",
        "authorization_records",
        # Exact catalogue files and active/previous deployment metadata.
        "catalogues",
        "deployment_manifests",
        "deployment_active_metadata",
        "deployment_previous_metadata",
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
        "pcu_dual_selector_audit",
        "pcu_commissioning_selector_audit",
        "pcu_commissioning_restoration_journal",
        "pcu_commissioning_authorization",
        "pcu_last_verified",
        "local_acquisition_ownership",
        "local_acquisition_authorization",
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


def _safe_member_path(relative: str) -> bool:
    """Validate a manifest-relative directory member path."""
    if not isinstance(relative, str) or not relative:
        return False
    if relative.startswith("/") or "\\" in relative or "\x00" in relative:
        return False
    parts = relative.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _directory_aggregate_sha(members: Sequence[Mapping[str, Any]]) -> str:
    digest = hashlib.sha256()
    for member in sorted(members, key=lambda item: str(item.get("path", ""))):
        record = {
            "path": member.get("path"),
            "kind": member.get("kind"),
            "bytes": member.get("bytes"),
            "mode": member.get("mode"),
            "sha256": member.get("sha256"),
        }
        digest.update(json.dumps(
            record, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _scan_directory_tree(
        root: Path, *, hash_files: bool = True) -> dict[str, Any]:
    """Scan a directory tree without following symlinks or special files."""
    try:
        root_stat = root.lstat()
    except OSError as exc:
        raise RecoveryError(f"Directory asset unavailable: {root}: {exc}") from exc
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        raise RecoveryError(
            f"Directory asset must be a non-symlink directory: {root}")
    members: list[dict[str, Any]] = []
    total_bytes = 0

    def walk(directory: Path, prefix: str) -> None:
        nonlocal total_bytes
        try:
            entries = sorted(os.scandir(directory),
                             key=lambda entry: entry.name)
        except OSError as exc:
            raise RecoveryError(
                f"Directory asset unreadable: {directory}: {exc}") from exc
        for entry in entries:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            if not _safe_member_path(rel):
                raise RecoveryError(
                    f"Unsafe path in directory asset: {rel!r}")
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise RecoveryError(
                    f"Directory asset member unreadable: {rel}: {exc}") from exc
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISLNK(info.st_mode):
                raise RecoveryError(
                    f"Symlinks are not allowed in directory assets: {rel}")
            if stat.S_ISDIR(info.st_mode):
                members.append({
                    "path": rel,
                    "kind": "dir",
                    "bytes": 0,
                    "sha256": None,
                    "mode": _mode_text(mode),
                })
                walk(Path(entry.path), rel)
            elif stat.S_ISREG(info.st_mode):
                path = Path(entry.path)
                digest = _sha256_file(path) if hash_files else None
                members.append({
                    "path": rel,
                    "kind": "file",
                    "bytes": int(info.st_size),
                    "sha256": digest,
                    "mode": _mode_text(mode),
                })
                total_bytes += int(info.st_size)
            else:
                raise RecoveryError(
                    f"Unsupported non-regular entry in directory asset: {rel}")
    walk(root, "")
    members.sort(key=lambda item: item["path"])
    return {
        "members": members,
        "bytes": total_bytes,
        "sha256": _directory_aggregate_sha(members),
        "root_mode": _mode_text(root_stat.st_mode),
    }


def _remove_tree(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _copy_directory_private(
        source: Path, destination: Path) -> dict[str, Any]:
    """Copy a directory tree to a NEW private destination (no overwrite)."""
    source_stat = source.lstat()
    if stat.S_ISLNK(source_stat.st_mode) or not stat.S_ISDIR(source_stat.st_mode):
        raise RecoveryError(
            f"Directory asset must be a non-symlink directory: {source}")
    if destination.exists() or destination.is_symlink():
        raise RecoveryError(
            f"Destination already exists; refusing to overwrite: {destination}")
    if not destination.parent.is_dir():
        raise RecoveryError(
            f"Destination parent directory does not exist: {destination.parent}")
    try:
        os.mkdir(destination, 0o700)
    except FileExistsError as exc:
        raise RecoveryError(
            f"Destination already exists; refusing to overwrite: {destination}") from exc
    except OSError as exc:
        raise RecoveryError(
            f"Cannot create private directory destination {destination}: {exc}") from exc
    members: list[dict[str, Any]] = []
    total_bytes = 0

    def copy_dir(src: Path, dst: Path, prefix: str) -> None:
        nonlocal total_bytes
        entries = sorted(os.scandir(src), key=lambda entry: entry.name)
        for entry in entries:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            if not _safe_member_path(rel):
                raise RecoveryError(
                    f"Unsafe path in directory asset: {rel!r}")
            info = entry.stat(follow_symlinks=False)
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISLNK(info.st_mode):
                raise RecoveryError(
                    f"Symlinks are not allowed in directory assets: {rel}")
            target = dst / rel
            if stat.S_ISDIR(info.st_mode):
                final_mode = (mode if _private_dir_mode_ok(mode) else 0o700)
                os.mkdir(target, 0o700)
                members.append({
                    "path": rel,
                    "kind": "dir",
                    "bytes": 0,
                    "sha256": None,
                    "mode": _mode_text(final_mode),
                })
                copy_dir(Path(entry.path), dst, rel)
                os.chmod(target, final_mode)
                _fsync_directory(target)
            elif stat.S_ISREG(info.st_mode):
                final_mode = (mode if _private_file_mode_ok(mode) else 0o600)
                descriptor = os.open(
                    target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                digest = hashlib.sha256()
                size = 0
                with Path(entry.path).open("rb") as reader, \
                        os.fdopen(descriptor, "wb") as writer:
                    while True:
                        chunk = reader.read(1024 * 1024)
                        if not chunk:
                            break
                        writer.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
                os.chmod(target, final_mode)
                members.append({
                    "path": rel,
                    "kind": "file",
                    "bytes": size,
                    "sha256": digest.hexdigest(),
                    "mode": _mode_text(final_mode),
                })
                total_bytes += size
            else:
                raise RecoveryError(
                    f"Unsupported non-regular entry in directory asset: {rel}")

    try:
        copy_dir(source, destination, "")
        root_mode = (stat.S_IMODE(source_stat.st_mode)
                     if _private_dir_mode_ok(source_stat.st_mode) else 0o700)
        os.chmod(destination, root_mode)
        _fsync_directory(destination)
    except BaseException:
        _remove_tree(destination)
        raise
    members.sort(key=lambda item: item["path"])
    return {
        "members": members,
        "bytes": total_bytes,
        "sha256": _directory_aggregate_sha(members),
        "mode": _mode_text(destination.stat().st_mode),
    }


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
        if source.is_symlink():
            raise RecoveryError(
                f"Source asset {role!r} is a symlink; refusing: {source}")
        resolved = source.resolve()
        if not resolved.exists():
            raise RecoveryError(
                f"Source asset {role!r} does not exist: {source}")
        source_st = resolved.stat()
        if resolved.is_dir():
            tree = _scan_directory_tree(resolved, hash_files=False)
            kind = "directory"
            estimated = int(tree["bytes"])
            total_output += estimated
            source_records.append({
                "role": role,
                "path": str(resolved),
                "kind": kind,
                "source_bytes": estimated,
                "member_count": len(tree["members"]),
                "wal_bytes": 0,
                "allocated_bytes": None,
                "estimated_output_bytes": estimated,
                "source_device": source_st.st_dev,
            })
            continue
        if not resolved.is_file():
            raise RecoveryError(
                f"Source asset {role!r} is not a regular file or directory: "
                f"{source}")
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
        store_kinds: Mapping[str, str] | None = None,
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
    explicit_kinds = {
        str(role): str(kind) for role, kind in (store_kinds or {}).items()}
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
            if source.is_symlink():
                raise RecoveryError(
                    f"Source asset {role!r} is a symlink; refusing: {source}")
            resolved = source.resolve()
            if resolved.is_dir():
                backup_name = role
                backup_path = destination / backup_name
                copied_tree = _copy_directory_private(resolved, backup_path)
                created.append(backup_path)
                entry = {
                    "role": role,
                    "kind": "directory",
                    "source_path": str(resolved),
                    "source_bytes": copied_tree["bytes"],
                    "backup_file": backup_name,
                    "bytes": copied_tree["bytes"],
                    "sha256": copied_tree["sha256"],
                    "mode": copied_tree["mode"],
                    "member_count": len(copied_tree["members"]),
                    "members": copied_tree["members"],
                }
                entries.append(entry)
                continue
            if not resolved.is_file():
                raise RecoveryError(
                    f"Source asset {role!r} does not exist or is not a regular "
                    f"file/directory: {source}")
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
                    store_kind=explicit_kinds.get(role),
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
                    "store_kind": metadata.get("store_kind"),
                    "store_version": metadata.get("store_version"),
                    "version": metadata.get("version"),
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
            _remove_tree(path)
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


# ---------------------------------------------------------------------------
# Automated application-level integrity verification
# ---------------------------------------------------------------------------

_PCU_DUAL_JOURNAL_CONTRACT = "ari_sofar_pcu_dual_restoration_journal_v1"
_PCU_DUAL_TRIAL_SCHEMA = "ari_sofar_pcu_dual_trial_v1"
_PCU_SELECTOR_JOURNAL_SCHEMA = "ari_sofar_pcu_selector_restoration_journal_v1"
_PCU_LAST_VERIFIED_SCHEMA = "ari_sofar_pcu_last_verified_v1"
_PCU_DUAL_LAST_VERIFIED_SCHEMA = "ari_sofar_pcu_dual_last_verified_v1"
_EMS_EXECUTION_SCHEMAS = {
    "ari_sofar_ems_controller_execution_v1",
    "ari_sofar_ems_controller_execution_v2",
}
_EMS_ORIGINAL_SNAPSHOT_SCHEMA = "ari_sofar_ems_controller_original_v1"
_RECOVERY_CAPTURE_CONTRACT = "ari_restoration_recovery_snapshot_v1"
_RECOVERY_ATTEMPT_CONTRACT = "ari_restoration_recovery_attempt_v1"

_SELECTOR_AUDIT_ROLES = frozenset({
    "pcu_dual_selector_audit", "pcu_commissioning_selector_audit"})
_SELECTOR_AUDIT_NAMES = frozenset({
    "pcu-dual-selector-audit.jsonl",
    "pcu-commissioning-selector-audit.jsonl",
})

_ARTIFACT_ROLE_KINDS = {
    "pcu_dual_restoration_journal": "pcu_dual_restoration_journal",
    "pcu_dual_trial_ledger": "pcu_dual_trial_ledger",
    "pcu_commissioning_restoration_journal":
        "pcu_commissioning_restoration_journal",
    "pcu_dual_selector_audit": "pcu_selector_audit",
    "pcu_commissioning_selector_audit": "pcu_selector_audit",
    "pcu_last_verified": "pcu_last_verified",
    "pcu_dual_last_verified": "pcu_dual_last_verified",
    "ems_controller_execution_state": "ems_execution_state",
    "ems_controller_original_snapshot": "ems_original_snapshot",
    "unresolved_session_recovery": "unresolved_recovery_capture",
    "restoration_attempt": "restoration_attempt",
    "restoration_attempt_events": "restoration_attempt_events",
    "local_acquisition_ownership": "ownership_state",
}
_ARTIFACT_FILENAME_KINDS = {
    "pcu-dual-restoration.json": "pcu_dual_restoration_journal",
    "pcu-dual-trial.json": "pcu_dual_trial_ledger",
    "pcu-selector-restoration.json": "pcu_commissioning_restoration_journal",
    "pcu-dual-selector-audit.jsonl": "pcu_selector_audit",
    "pcu-commissioning-selector-audit.jsonl": "pcu_selector_audit",
    "pcu-investigation-last-verified.json": "pcu_last_verified",
    "pcu-dual-last-verified.json": "pcu_dual_last_verified",
    "execution.json": "ems_execution_state",
    "original-snapshot.json": "ems_original_snapshot",
    "restoration-attempt.json": "restoration_attempt",
    "restoration-attempt.json.events.jsonl": "restoration_attempt_events",
    "unresolved-session-recovery.json": "unresolved_recovery_capture",
    "ownership.json": "ownership_state",
}
_CONTRACT_KINDS = {
    _PCU_DUAL_JOURNAL_CONTRACT: "pcu_dual_restoration_journal",
    _EMS_ORIGINAL_SNAPSHOT_SCHEMA: "ems_original_snapshot",
    _RECOVERY_CAPTURE_CONTRACT: "unresolved_recovery_capture",
    _RECOVERY_ATTEMPT_CONTRACT: "restoration_attempt",
}
_SCHEMA_KINDS = {
    _PCU_DUAL_TRIAL_SCHEMA: "pcu_dual_trial_ledger",
    _PCU_SELECTOR_JOURNAL_SCHEMA: "pcu_commissioning_restoration_journal",
    _PCU_LAST_VERIFIED_SCHEMA: "pcu_last_verified",
    _PCU_DUAL_LAST_VERIFIED_SCHEMA: "pcu_dual_last_verified",
    "ari_sofar_ems_controller_execution_v1": "ems_execution_state",
    "ari_sofar_ems_controller_execution_v2": "ems_execution_state",
}
_EXPECTED_ARTIFACT_IDENTIFIER = {
    "pcu_dual_restoration_journal": (
        "contract", {_PCU_DUAL_JOURNAL_CONTRACT}),
    "pcu_dual_trial_ledger": ("schema", {_PCU_DUAL_TRIAL_SCHEMA}),
    "pcu_commissioning_restoration_journal": (
        "schema", {_PCU_SELECTOR_JOURNAL_SCHEMA}),
    "pcu_last_verified": ("schema", {_PCU_LAST_VERIFIED_SCHEMA}),
    "pcu_dual_last_verified": (
        "schema", {_PCU_DUAL_LAST_VERIFIED_SCHEMA}),
    "ems_execution_state": ("schema", _EMS_EXECUTION_SCHEMAS),
    "ems_original_snapshot": (
        "schema", {_EMS_ORIGINAL_SNAPSHOT_SCHEMA}),
    "unresolved_recovery_capture": (
        "contract", {_RECOVERY_CAPTURE_CONTRACT}),
    "restoration_attempt": ("contract", {_RECOVERY_ATTEMPT_CONTRACT}),
}


def _canonical_digest(payload: Mapping[str, Any], *,
                      ensure_ascii: bool = True) -> str:
    return hashlib.sha256(
        json.dumps(dict(payload), sort_keys=True, separators=(",", ":"),
                   ensure_ascii=ensure_ascii).encode("utf-8")).hexdigest()


def _verify_control_audit_chains(path: Path) -> dict[str, Any]:
    """Verify every control + physical audit chain read-only."""
    result: dict[str, Any] = {
        "kind": "control_audit_chains",
        "path": str(path),
        "ok": False,
        "session_count": 0,
        "sessions": [],
        "errors": [],
    }
    try:
        from .control.audit import ControlAuditStore
        store = ControlAuditStore(path, read_only=True)
    except Exception as exc:  # noqa: BLE001 - report fail-closed
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        return result
    try:
        try:
            rows = store.db.execute(
                "SELECT session_id FROM control_sessions "
                "ORDER BY session_id").fetchall()
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"session_list_failed:{type(exc).__name__}: {exc}")
            return result
        ok = True
        for row in rows:
            session_id = row[0]
            session_report: dict[str, Any] = {
                "session_id": session_id,
                "chain_ok": False,
                "physical_chain_ok": False,
            }
            try:
                chain_ok = bool(store.verify_chain(session_id))
                physical_ok = bool(store.verify_physical_chain(session_id))
            except Exception as exc:  # noqa: BLE001
                chain_ok = physical_ok = False
                session_report["error"] = f"{type(exc).__name__}: {exc}"
            session_report["chain_ok"] = chain_ok
            session_report["physical_chain_ok"] = physical_ok
            if not (chain_ok and physical_ok):
                ok = False
                result["errors"].append(
                    f"audit_chain_invalid:{session_id}")
            result["sessions"].append(session_report)
        result["session_count"] = len(result["sessions"])
        result["ok"] = bool(ok and not result["errors"])
        return result
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001
            pass


def _verify_selector_audit_journal(path: Path, *, role: str | None) -> dict[str, Any]:
    """Verify a PCU selector audit JSONL chain read-only."""
    result: dict[str, Any] = {
        "kind": "pcu_selector_audit",
        "role": role,
        "path": str(path),
        "ok": False,
        "entry_count": 0,
        "sequence": 0,
        "last_sequence": 0,
        "last_hash": None,
        "errors": [],
        "recovery": None,
        "recovery_report": None,
    }
    try:
        from .local_acquisition.pcu_audit import PcuSelectorAuditJournal
        journal = PcuSelectorAuditJournal(path)
        verify_report = journal.verify()
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        return result
    recovery = (verify_report.get("recovery_report") or
                journal.recovery_report)
    errors = [str(item) for item in verify_report.get("errors") or []]
    ok = bool(
        verify_report.get("ok") is True and
        not verify_report.get("truncated_tail_bytes") and
        not verify_report.get("corrupt_lines"))
    expected_source = {
        "pcu_dual_selector_audit": "pcu_dual",
        "pcu_commissioning_selector_audit": "pcu_commissioning",
    }.get(str(role))
    if ok and expected_source:
        try:
            entries = journal.read(limit=1000)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"selector_audit_read_failed:{type(exc).__name__}: {exc}")
            ok = False
        else:
            mismatched = [
                entry.get("source") for entry in entries
                if entry.get("source") and entry.get("source") != expected_source]
            if mismatched:
                errors.append(
                    f"selector_audit_source_mismatch:expected={expected_source}:"
                    f"actual={sorted(set(str(item) for item in mismatched))}")
                ok = False
    result.update({
        "ok": ok,
        "entry_count": int(verify_report.get("entry_count") or 0),
        "sequence": int(verify_report.get("last_sequence") or 0),
        "last_sequence": int(verify_report.get("last_sequence") or 0),
        "last_hash": verify_report.get("last_hash"),
        "errors": errors,
        "corrupt_lines": int(verify_report.get("corrupt_lines") or 0),
        "truncated_tail_bytes": int(
            verify_report.get("truncated_tail_bytes") or 0),
        "recovery": recovery,
        "recovery_report": recovery,
        "verify": verify_report,
    })
    return result


def _verify_artifact_json(
        path: Path, *, role: str | None, kind: str,
        data: dict[str, Any]) -> dict[str, Any]:
    report: dict[str, Any] = {
        "kind": kind,
        "role": role,
        "path": str(path),
        "ok": False,
        "errors": [],
    }
    expected = _EXPECTED_ARTIFACT_IDENTIFIER.get(kind)
    if expected is not None:
        field, accepted = expected
        value = data.get(field)
        if value not in accepted:
            report["errors"].append(
                f"{field}_mismatch:expected={sorted(accepted)!r}:actual={value!r}")
            return report
    if kind == "pcu_dual_restoration_journal":
        checksum = data.get("sha256")
        payload = {key: value for key, value in data.items() if key != "sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
            report["errors"].append("sha256_checksum_mismatch")
            return report
        report.update({
            "transaction_id": data.get("transaction_id"),
            "status": data.get("status"),
            "restoration_required": bool(data.get("restoration_required")),
            "restoration_verified": bool(data.get("restoration_verified")),
            "preserved_obligation": bool(
                data.get("restoration_required") or
                not data.get("restoration_verified")),
        })
    elif kind == "pcu_dual_trial_ledger":
        checksum = data.get("sha256")
        payload = {key: value for key, value in data.items() if key != "sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
            report["errors"].append("sha256_checksum_mismatch")
            return report
        report.update({
            "status": data.get("status"),
            "transactions_started": data.get("transactions_started"),
            "physical_selector_writes": data.get("physical_selector_writes"),
            "restoration_reserved": bool(data.get("restoration_reserved")),
        })
    elif kind == "pcu_commissioning_restoration_journal":
        checksum = data.get("record_sha256")
        payload = {key: value for key, value in data.items()
                   if key != "record_sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(
                payload, ensure_ascii=False):
            report["errors"].append("record_sha256_checksum_mismatch")
            return report
        report.update({
            "transaction_id": data.get("transaction_id"),
            "status": data.get("status"),
            "restoration_required": bool(data.get("restoration_required")),
            "restoration_verified": bool(data.get("restoration_verified")),
            "selector_writes_used": data.get("selector_writes_used"),
            "preserved_obligation": bool(
                data.get("restoration_required") or
                not data.get("restoration_verified")),
        })
    elif kind == "pcu_last_verified":
        checksum = data.get("record_sha256")
        payload = {key: value for key, value in data.items()
                   if key != "record_sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
            report["errors"].append("record_sha256_checksum_mismatch")
            return report
        if "result" in data and "result_sha256" in data:
            if data.get("result_sha256") != _canonical_digest(
                    data["result"] if isinstance(data["result"], Mapping) else {}):
                report["errors"].append("result_sha256_checksum_mismatch")
                return report
        report.update({
            "schema": data.get("schema"),
            "device_id": data.get("device_id"),
            "persisted_at": data.get("persisted_at"),
            "record_sha256": checksum,
        })
    elif kind == "pcu_dual_last_verified":
        checksum = data.get("record_sha256")
        payload = {key: value for key, value in data.items()
                   if key != "record_sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
            report["errors"].append("record_sha256_checksum_mismatch")
            return report
        if "capture" in data and "capture_sha256" in data:
            if data.get("capture_sha256") != _canonical_digest(
                    data["capture"] if isinstance(data["capture"], Mapping) else {}):
                report["errors"].append("capture_sha256_checksum_mismatch")
                return report
        report.update({
            "schema": data.get("schema"),
            "device_id": data.get("device_id"),
            "persisted_at": data.get("persisted_at"),
            "record_sha256": checksum,
        })
    elif kind == "ems_execution_state":
        schema = data.get("schema")
        checksum_field_present = "state_checksum" in data
        checksum = data.get("state_checksum")
        if schema == "ari_sofar_ems_controller_execution_v2" and \
                not checksum_field_present:
            report["errors"].append("state_checksum_missing")
            return report
        if checksum_field_present:
            payload = {key: value for key, value in data.items()
                       if key != "state_checksum"}
            if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
                report["errors"].append("state_checksum_mismatch")
                return report
        report.update({
            "schema": schema,
            "state": data.get("state"),
            "restoration_required": data.get("restoration_required"),
            "restoration_verified": data.get("restoration_verified"),
            "restoration_failed": data.get("restoration_failed"),
            "original_snapshot_digest": data.get("original_snapshot_digest"),
            "unresolved_write_present": data.get("unresolved_write") is not None,
            "preserved_obligation": bool(
                data.get("restoration_required") or
                data.get("unresolved_write") is not None or
                data.get("restoration_failed")),
        })
    elif kind == "ems_original_snapshot":
        checksum = data.get("capture_sha256")
        payload = {key: value for key, value in data.items()
                   if key != "capture_sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
            report["errors"].append("capture_sha256_checksum_mismatch")
            return report
        report.update({
            "schema": data.get("schema"),
            "device_id": data.get("device_id"),
            "capture_sha256": checksum,
            "captured_at": data.get("captured_at"),
            "source": data.get("source"),
            "original_present": isinstance(data.get("original"), Mapping),
        })
    elif kind == "unresolved_recovery_capture":
        checksum = data.get("capture_sha256")
        payload = {key: value for key, value in data.items()
                   if key != "capture_sha256"}
        if not isinstance(checksum, str) or checksum != _canonical_digest(payload):
            report["errors"].append("capture_sha256_checksum_mismatch")
            return report
        obligations = data.get("restoration_obligations")
        valid_obligations = (
            isinstance(obligations, list) and len(obligations) > 0 and
            all(isinstance(item, str) and item.strip() for item in obligations))
        if not valid_obligations:
            report["errors"].append(
                "restoration_obligations_missing_or_invalid")
        report.update({
            "session_id": data.get("session_id"),
            "audit_session_id": data.get("audit_session_id"),
            "device_id": data.get("device_id"),
            "capture_sha256": checksum,
            "preserved_obligations": list(obligations)
                if isinstance(obligations, list) else [],
            "obligation_preserved": bool(valid_obligations),
        })
    elif kind == "restoration_attempt":
        if not isinstance(data.get("status"), str) or not data.get("status"):
            report["errors"].append("restoration_attempt_status_missing")
            return report
        obligations = data.get("restoration_obligations")
        explicit_obligations = (
            isinstance(obligations, list) and len(obligations) > 0)
        report.update({
            "session_id": data.get("session_id"),
            "device_id": data.get("device_id"),
            "status": data.get("status"),
            "capture_sha256": data.get("capture_sha256"),
            "preserved_obligations": list(obligations)
                if isinstance(obligations, list) else [],
            "obligation_preserved": bool(
                explicit_obligations or data.get("status") not in (
                    "completed", "verified", "aborted_no_selector_write")),
        })
    report["ok"] = not report["errors"]
    return report


def _verify_restoration_json_artifact(
        path: Path, *, role: str | None = None) -> dict[str, Any] | None:
    """Verify recognized restoration/obligation artifacts (read-only)."""
    name = path.name
    role_name = str(role) if role is not None else None
    expected_kind = (
        _ARTIFACT_ROLE_KINDS.get(role_name) if role_name else None
    ) or _ARTIFACT_FILENAME_KINDS.get(name)
    if role_name in _SELECTOR_AUDIT_ROLES or name in _SELECTOR_AUDIT_NAMES:
        return _verify_selector_audit_journal(path, role=role_name)
    if expected_kind == "pcu_selector_audit":
        return _verify_selector_audit_journal(path, role=role_name)
    if expected_kind == "restoration_attempt_events":
        report: dict[str, Any] = {
            "kind": expected_kind,
            "role": role_name,
            "path": str(path),
            "ok": False,
            "event_count": 0,
            "errors": [],
        }
        try:
            raw = path.read_bytes()
            events = []
            for index, line in enumerate(raw.splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    report["errors"].append(f"line {index}: invalid JSON: {exc}")
                    return report
                if not isinstance(item, dict):
                    report["errors"].append(f"line {index}: not a JSON object")
                    return report
                events.append(item)
        except OSError as exc:
            report["errors"].append(f"unreadable: {exc}")
            return report
        report["event_count"] = len(events)
        report["last_event"] = events[-1].get("event") if events else None
        report["ok"] = not report["errors"]
        return report
    # Only inspect JSON/JSONL-looking candidates or explicitly recognized roles.
    if expected_kind is None and path.suffix.lower() not in (".json", ".jsonl"):
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        if expected_kind is not None or path.suffix.lower() in (".json", ".jsonl"):
            return {
                "kind": expected_kind,
                "role": role_name,
                "path": str(path),
                "ok": False,
                "errors": [f"unreadable:{type(exc).__name__}: {exc}"],
            }
        return None
    if not raw.strip():
        if expected_kind is not None:
            return {
                "kind": expected_kind,
                "role": role_name,
                "path": str(path),
                "ok": False,
                "errors": ["empty_artifact"],
            }
        return None
    try:
        data = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        if expected_kind is not None:
            return {
                "kind": expected_kind,
                "role": role_name,
                "path": str(path),
                "ok": False,
                "errors": [f"invalid_json:{exc}"],
            }
        return None
    if not isinstance(data, dict):
        if expected_kind is not None:
            return {
                "kind": expected_kind,
                "role": role_name,
                "path": str(path),
                "ok": False,
                "errors": ["artifact_not_object"],
            }
        return None
    content_kind = None
    contract = data.get("contract")
    if isinstance(contract, str):
        content_kind = _CONTRACT_KINDS.get(contract)
    if content_kind is None:
        schema = data.get("schema")
        if isinstance(schema, str):
            content_kind = _SCHEMA_KINDS.get(schema)
    if expected_kind is None and content_kind is None:
        return None
    kind = content_kind or expected_kind
    if expected_kind is not None and content_kind is not None and \
            expected_kind != content_kind:
        return {
            "kind": expected_kind,
            "role": role_name,
            "path": str(path),
            "ok": False,
            "errors": [
                f"artifact_kind_mismatch:expected={expected_kind}:actual={content_kind}"],
        }
    if kind == "ownership_state":
        return {
            "kind": kind,
            "role": role_name,
            "path": str(path),
            "ok": True,
            "mode": data.get("mode"),
            "owner_id": data.get("owner_id"),
            "expires_at": data.get("expires_at"),
            "errors": [],
        }
    if kind is None:
        return None
    return _verify_artifact_json(path, role=role_name, kind=kind, data=data)


def _verify_directory_directory_artifacts(
        root: Path, *, role: str) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    for member in _scan_directory_tree(root, hash_files=False)["members"]:
        if member.get("kind") != "file":
            continue
        rel = member["path"]
        if not rel.lower().endswith((".json", ".jsonl")):
            continue
        artifact = _verify_restoration_json_artifact(
            root / rel, role=None)
        if artifact is not None:
            artifact["directory_role"] = role
            artifact["member_path"] = rel
            reports.append(artifact)
    return reports


def _summarize_artifact_reports(
        reports: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    audit_chains = [
        dict(item) for item in reports
        if item.get("kind") in ("control_audit_chains", "pcu_selector_audit")]
    obligations = [
        dict(item) for item in reports
        if item.get("kind") not in ("control_audit_chains", "pcu_selector_audit")]
    return {
        "audit_chain_checks": audit_chains,
        "restoration_artifact_checks": obligations,
        "all_ok": all(bool(item.get("ok")) for item in reports),
    }


def validate_backup_set(
        manifest_path: str | os.PathLike[str], *,
        required_roles: Iterable[str] = (),
        profile: str | None = None,
        require_complete: bool = True,
        verify_hashes: bool = True,
        strict_modes: bool = True,
        run_database_checks: bool | None = None,
        full_check: bool = False,
        run_audit_checks: bool | None = None) -> dict[str, Any]:
    """Validate a recovery manifest and every referenced backup/file/directory.

    When database checks are requested, known and generic SQLite stores are
    verified structurally (quick/full integrity + foreign keys + schema).
    ``full_check=True`` implies database and audit/journal checks unless
    explicitly disabled. Audit/journal/restoration-obligation checks run
    automatically when ``run_audit_checks`` is true (defaults to
    ``run_database_checks``).
    """
    if run_database_checks is None:
        run_database_checks = bool(full_check)
    if run_audit_checks is None:
        run_audit_checks = bool(run_database_checks)
    path = Path(manifest_path).expanduser()
    errors: list[str] = []
    warnings: list[str] = []
    entries_report: list[dict[str, Any]] = []
    artifact_reports: list[dict[str, Any]] = []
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
        "audit_chain_checks": [],
        "restoration_artifact_checks": [],
        "restoration_obligations": [],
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
        if kind not in ("sqlite", "file", "directory"):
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
        if kind == "directory":
            if not backup_path.is_dir() or backup_path.is_symlink():
                item_report["ok"] = False
                errors.append(f"{role}:backup_directory_missing_or_symlink")
                continue
            backup_mode = stat.S_IMODE(backup_path.stat().st_mode)
            item_report["mode"] = _mode_text(backup_mode)
            if strict_modes and not _private_dir_mode_ok(backup_mode):
                item_report["ok"] = False
                errors.append(
                    f"{role}:backup_mode_not_private:{_mode_text(backup_mode)}")
            if isinstance(entry.get("mode"), str) and \
                    entry.get("mode") != _mode_text(backup_mode):
                item_report["ok"] = False
                errors.append(f"{role}:root_mode_mismatch")
            manifest_members = entry.get("members")
            if not isinstance(manifest_members, list):
                item_report["ok"] = False
                errors.append(f"{role}:directory_members_missing")
                manifest_members = []
            expected_by_path: dict[str, dict[str, Any]] = {}
            member_reports: list[dict[str, Any]] = []
            for member in manifest_members:
                if not isinstance(member, dict):
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_member_invalid")
                    continue
                rel = member.get("path")
                if not _safe_member_path(rel):
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_member_unsafe_path:{rel!r}")
                    continue
                if rel in expected_by_path:
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_member_duplicate:{rel}")
                    continue
                member_kind = member.get("kind")
                if member_kind not in ("file", "dir"):
                    item_report["ok"] = False
                    errors.append(
                        f"{role}:directory_member_invalid_kind:{rel}")
                    continue
                size = member.get("bytes")
                if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_member_invalid_size:{rel}")
                    size = -1
                mode_text = member.get("mode")
                try:
                    member_mode = int(str(mode_text), 8)
                except (TypeError, ValueError):
                    member_mode = -1
                if member_mode < 0:
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_member_invalid_mode:{rel}")
                else:
                    private_ok = (
                        _private_file_mode_ok(member_mode)
                        if member_kind == "file" else
                        _private_dir_mode_ok(member_mode))
                    if strict_modes and not private_ok:
                        item_report["ok"] = False
                        errors.append(
                            f"{role}:directory_member_mode_not_private:{rel}")
                member_sha = member.get("sha256")
                if member_kind == "file" and (
                        not isinstance(member_sha, str) or
                        len(member_sha) != 64):
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_member_sha_invalid:{rel}")
                expected_by_path[rel] = member
                member_reports.append({
                    "path": rel,
                    "kind": member_kind,
                    "bytes": size,
                    "sha256": member_sha,
                    "mode": mode_text,
                    "ok": True,
                })
            item_report["members"] = member_reports
            member_by_path = {item["path"]: item for item in member_reports}
            expected_bytes = entry.get("bytes")
            expected_sha = entry.get("sha256")
            if not isinstance(expected_bytes, int):
                item_report["ok"] = False
                errors.append(f"{role}:directory_size_missing_or_invalid")
            if not isinstance(expected_sha, str) or len(expected_sha) != 64:
                item_report["ok"] = False
                errors.append(f"{role}:sha256_missing_or_invalid")
            elif expected_sha != _directory_aggregate_sha(
                    list(expected_by_path.values())):
                item_report["ok"] = False
                errors.append(f"{role}:directory_manifest_sha256_mismatch")
            try:
                actual_tree = _scan_directory_tree(
                    backup_path, hash_files=verify_hashes)
            except RecoveryError as exc:
                item_report["ok"] = False
                errors.append(f"{role}:directory_scan_error:{exc}")
                actual_tree = {"members": [], "bytes": 0, "sha256": None}
            actual_by_path = {
                member["path"]: member for member in actual_tree["members"]}
            expected_paths = set(expected_by_path)
            actual_paths = set(actual_by_path)
            for missing_path in sorted(expected_paths - actual_paths):
                item_report["ok"] = False
                if missing_path in member_by_path:
                    member_by_path[missing_path]["ok"] = False
                errors.append(
                    f"{role}:directory_member_missing:{missing_path}")
            for extra_path in sorted(actual_paths - expected_paths):
                item_report["ok"] = False
                errors.append(
                    f"{role}:directory_member_extra:{extra_path}")
            for rel in sorted(expected_paths & actual_paths):
                expected_member = expected_by_path[rel]
                actual_member = actual_by_path[rel]
                report_member = member_by_path.get(rel)
                member_ok = True
                if expected_member.get("kind") != actual_member.get("kind"):
                    member_ok = False
                    errors.append(
                        f"{role}:directory_member_kind_mismatch:{rel}")
                if expected_member.get("bytes") != actual_member.get("bytes"):
                    member_ok = False
                    errors.append(
                        f"{role}:directory_member_size_mismatch:{rel}")
                if expected_member.get("mode") != actual_member.get("mode"):
                    member_ok = False
                    errors.append(
                        f"{role}:directory_member_mode_mismatch:{rel}")
                if strict_modes:
                    actual_member_mode = int(actual_member["mode"], 8)
                    private_ok = (
                        _private_file_mode_ok(actual_member_mode)
                        if actual_member.get("kind") == "file" else
                        _private_dir_mode_ok(actual_member_mode))
                    if not private_ok:
                        member_ok = False
                        errors.append(
                            f"{role}:directory_member_mode_not_private:{rel}")
                if verify_hashes and \
                        expected_member.get("kind") == "file":
                    if expected_member.get("sha256") != actual_member.get("sha256"):
                        member_ok = False
                        errors.append(
                            f"{role}:directory_member_hash_mismatch:{rel}")
                if not member_ok and report_member is not None:
                    report_member["ok"] = False
                    item_report["ok"] = False
            if isinstance(expected_bytes, int) and \
                    expected_bytes != actual_tree["bytes"]:
                item_report["ok"] = False
                errors.append(
                    f"{role}:size_mismatch:expected={expected_bytes}:"
                    f"actual={actual_tree['bytes']}")
            if verify_hashes and isinstance(expected_sha, str) and \
                    len(expected_sha) == 64 and \
                    actual_tree.get("sha256") != expected_sha:
                # Member-level mismatches are reported above; keep the
                # aggregate mismatch explicit as well for tampered trees.
                if not any(error.startswith(
                        f"{role}:directory_member_") for error in errors):
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_sha256_mismatch")
            if run_audit_checks:
                try:
                    dir_artifacts = _verify_directory_directory_artifacts(
                        backup_path, role=role)
                except RecoveryError as exc:
                    item_report["ok"] = False
                    errors.append(f"{role}:directory_artifact_scan_error:{exc}")
                    dir_artifacts = []
                if dir_artifacts:
                    item_report["restoration_artifacts"] = dir_artifacts
                    artifact_reports.extend(dir_artifacts)
                    if not all(item.get("ok") for item in dir_artifacts):
                        item_report["ok"] = False
                        errors.append(f"{role}:directory_artifact_check_failed")
            continue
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
            entry_store_kind = entry.get("store_kind")
            metadata_store_kind = None
            item_report["store_kind"] = entry_store_kind
            item_report["store_version"] = entry.get("store_version")
            item_report["version"] = entry.get("version", entry.get("store_version"))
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
                        metadata_store_kind = metadata.get("store_kind")
                        if entry_store_kind is not None or metadata_store_kind is not None:
                            if metadata_store_kind != entry_store_kind:
                                item_report["ok"] = False
                                errors.append(f"{role}:metadata_store_kind_mismatch")
                        if metadata.get("store_version") != entry.get("store_version"):
                            item_report["ok"] = False
                            errors.append(f"{role}:metadata_store_version_mismatch")
                        verification = metadata.get("verification")
                        if not isinstance(verification, dict) or verification.get("ok") is not True:
                            item_report["ok"] = False
                            errors.append(f"{role}:metadata_verification_not_ok")
            effective_kind = entry_store_kind or metadata_store_kind
            if run_database_checks:
                try:
                    check = check_database(
                        backup_path, full=full_check, foreign_keys=True,
                        store_kind=effective_kind)
                except BackupError as exc:
                    item_report["ok"] = False
                    errors.append(f"{role}:database_check_error:{exc}")
                else:
                    item_report["database_check_ok"] = bool(check.get("ok"))
                    item_report["store_kind"] = check.get("store_kind")
                    item_report["store_version"] = check.get("store_version")
                    item_report["version"] = check.get("version")
                    item_report["database_check"] = {
                        "ok": bool(check.get("ok")),
                        "store_kind": check.get("store_kind"),
                        "store_version": check.get("store_version"),
                        "schema": check.get("schema"),
                        "checks": {
                            name: bool(detail.get("ok"))
                            for name, detail in (check.get("checks") or {}).items()
                            if isinstance(detail, dict)
                        },
                    }
                    if not check.get("ok"):
                        item_report["ok"] = False
                        errors.append(f"{role}:database_check_failed")
                    effective_kind = check.get("store_kind") or effective_kind
            if run_audit_checks and effective_kind is None:
                try:
                    probe = check_database(
                        backup_path, full=False, foreign_keys=False)
                    effective_kind = probe.get("store_kind")
                except BackupError:
                    effective_kind = None
            if run_audit_checks and effective_kind == "control_audit":
                chain_report = _verify_control_audit_chains(backup_path)
                chain_report["role"] = role
                item_report["control_audit_chains"] = chain_report
                artifact_reports.append(chain_report)
                if not chain_report["ok"]:
                    item_report["ok"] = False
                    errors.append(f"{role}:control_audit_chain_check_failed")
        if run_audit_checks:
            artifact = _verify_restoration_json_artifact(
                backup_path, role=role)
            if artifact is not None:
                item_report["restoration_artifact"] = artifact
                artifact_reports.append(artifact)
                if not artifact.get("ok"):
                    item_report["ok"] = False
                    errors.append(f"{role}:restoration_artifact_check_failed")
    missing_required = sorted(effective_required - seen_roles)
    report["missing_roles"] = missing_required
    for role in missing_required:
        errors.append(f"{role}:missing_from_manifest")
    report["roles"] = sorted(seen_roles)
    summarized = _summarize_artifact_reports(artifact_reports)
    report["audit_chain_checks"] = summarized["audit_chain_checks"]
    report["restoration_artifact_checks"] = summarized[
        "restoration_artifact_checks"]
    report["restoration_obligations"] = [
        {
            "role": item.get("role"),
            "kind": item.get("kind"),
            "path": item.get("path"),
            "ok": item.get("ok"),
            "obligation": {
                key: value for key, value in item.items()
                if key not in (
                    "role", "kind", "path", "ok", "errors", "verify",
                    "recovery", "recovery_report", "directory_role",
                    "member_path")
            },
        }
        for item in summarized["restoration_artifact_checks"]
    ]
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
    directory or source backup files. Database integrity, audit hash chains,
    recovery journals/obligations and directory member hashes/modes are checked
    for both the backup set and the restored copies.
    """
    manifest_file = Path(manifest_path).expanduser()
    validation = validate_backup_set(
        manifest_file, required_roles=required_roles, profile=profile,
        require_complete=require_complete, verify_hashes=True,
        strict_modes=True, run_database_checks=True,
        full_check=full_check, run_audit_checks=True)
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
    restore_errors: list[str] = []
    restored_artifacts: list[dict[str, Any]] = []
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
                    store_kind=entry.get("store_kind"),
                    **nested_capacity)
                created.append(restored_path)
                restored_sha = _sha256_file(restored_path)
                restored_meta = _read_sqlite_metadata_immutable(restored_path)
                restored_mode = stat.S_IMODE(restored_path.stat().st_mode)
                restored_check = restore_report.get("verification", {})
                item = {
                    "role": role,
                    "kind": "sqlite",
                    "restored_file": restored_rel,
                    "bytes": restored_path.stat().st_size,
                    "sha256": restored_sha,
                    "byte_identical_to_backup": restored_sha == entry["sha256"],
                    "mode": _mode_text(restored_mode),
                    "private_mode_ok": _private_file_mode_ok(restored_mode),
                    "store_kind": restore_report.get("store_kind"),
                    "store_version": restore_report.get("store_version"),
                    "version": restore_report.get("version"),
                    "schema_version": restore_report.get("schema_version"),
                    "verification_ok": bool(restored_check.get("ok")),
                    "database_check": {
                        "ok": bool(restored_check.get("ok")),
                        "store_kind": restored_check.get("store_kind"),
                        "store_version": restored_check.get("store_version"),
                        "checks": {
                            name: bool(detail.get("ok"))
                            for name, detail in (restored_check.get("checks") or {}).items()
                            if isinstance(detail, dict)
                        },
                    },
                    "page_count": restored_meta.get("page_count"),
                    "freelist_pages": restored_meta.get("freelist_pages"),
                }
                if item["store_kind"] == "control_audit":
                    chain_report = _verify_control_audit_chains(restored_path)
                    chain_report["role"] = role
                    item["control_audit_chains"] = chain_report
                    restored_artifacts.append(chain_report)
                    if not chain_report["ok"]:
                        restore_errors.append(
                            f"{role}:control_audit_chain_check_failed")
            elif entry["kind"] == "directory":
                restored_rel = entry["backup_file"]
                restored_path = _safe_manifest_path(destination, restored_rel)
                if restored_path is None:
                    raise RecoveryValidationError(
                        f"Unsafe restored path for {role}")
                copied_tree = _copy_directory_private(source, restored_path)
                created.append(restored_path)
                restored_root_mode = stat.S_IMODE(
                    restored_path.stat().st_mode)
                expected_members = {
                    member["path"]: member
                    for member in entry.get("members", [])
                    if isinstance(member, dict) and isinstance(
                        member.get("path"), str)
                }
                actual_members = {
                    member["path"]: member for member in copied_tree["members"]}
                member_reports: list[dict[str, Any]] = []
                members_ok = True
                expected_paths = set(expected_members)
                actual_paths = set(actual_members)
                for rel in sorted(expected_paths - actual_paths):
                    members_ok = False
                    restore_errors.append(
                        f"{role}:restored_directory_member_missing:{rel}")
                    member_reports.append({
                        "path": rel,
                        "kind": expected_members[rel].get("kind"),
                        "ok": False,
                        "byte_identical_to_backup": False,
                        "reason": "missing",
                    })
                for rel in sorted(actual_paths - expected_paths):
                    members_ok = False
                    restore_errors.append(
                        f"{role}:restored_directory_member_extra:{rel}")
                    member_reports.append({
                        "path": rel,
                        "kind": actual_members[rel].get("kind"),
                        "ok": False,
                        "byte_identical_to_backup": False,
                        "reason": "extra",
                    })
                for rel in sorted(expected_paths & actual_paths):
                    expected_member = expected_members[rel]
                    actual_member = actual_members[rel]
                    byte_equal = (
                        expected_member.get("kind") != "file" or
                        expected_member.get("sha256") == actual_member.get("sha256"))
                    size_equal = (
                        expected_member.get("bytes") == actual_member.get("bytes"))
                    mode_equal = (
                        expected_member.get("mode") == actual_member.get("mode"))
                    kind_equal = (
                        expected_member.get("kind") == actual_member.get("kind"))
                    member_ok = bool(
                        byte_equal and size_equal and mode_equal and kind_equal)
                    if not member_ok:
                        members_ok = False
                        restore_errors.append(
                            f"{role}:restored_directory_member_mismatch:{rel}")
                    member_reports.append({
                        "path": rel,
                        "kind": actual_member.get("kind"),
                        "bytes": actual_member.get("bytes"),
                        "sha256": actual_member.get("sha256"),
                        "mode": actual_member.get("mode"),
                        "byte_identical_to_backup": bool(byte_equal),
                        "size_match": bool(size_equal),
                        "mode_match": bool(mode_equal),
                        "kind_match": bool(kind_equal),
                        "ok": member_ok,
                    })
                item = {
                    "role": role,
                    "kind": "directory",
                    "restored_file": restored_rel,
                    "bytes": copied_tree["bytes"],
                    "sha256": copied_tree["sha256"],
                    "byte_identical_to_backup":
                        copied_tree["sha256"] == entry["sha256"],
                    "mode": copied_tree["mode"],
                    "private_mode_ok": _private_dir_mode_ok(
                        restored_root_mode),
                    "member_count": len(copied_tree["members"]),
                    "members": member_reports,
                    "members_ok": members_ok,
                }
                if not _private_dir_mode_ok(restored_root_mode):
                    restore_errors.append(
                        f"{role}:restored_directory_mode_not_private")
                    item["private_mode_ok"] = False
                try:
                    dir_artifacts = _verify_directory_directory_artifacts(
                        restored_path, role=role)
                except RecoveryError as exc:
                    dir_artifacts = []
                    restore_errors.append(
                        f"{role}:restored_directory_artifact_scan_error:{exc}")
                if dir_artifacts:
                    item["restoration_artifacts"] = dir_artifacts
                    restored_artifacts.extend(dir_artifacts)
                    if not all(artifact.get("ok") for artifact in dir_artifacts):
                        restore_errors.append(
                            f"{role}:restored_directory_artifact_check_failed")
                        item["artifact_check_ok"] = False
            else:
                restored_rel = entry["backup_file"]
                restored_path = _safe_manifest_path(destination, restored_rel)
                if restored_path is None:
                    raise RecoveryValidationError(
                        f"Unsafe restored path for {role}")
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
            # Verify recognized restoration/obligation artifacts on the
            # restored copy as well as the backup copy.
            if entry["kind"] != "directory":
                artifact = _verify_restoration_json_artifact(
                    restored_path, role=role)
                if artifact is not None:
                    item["restoration_artifact"] = artifact
                    restored_artifacts.append(artifact)
                    if not artifact.get("ok"):
                        restore_errors.append(
                            f"{role}:restored_artifact_check_failed")
            if not item["private_mode_ok"]:
                item["ok"] = False
            elif item["kind"] == "sqlite":
                item["ok"] = bool(
                    item["verification_ok"] and
                    item["byte_identical_to_backup"])
            elif item["kind"] == "directory":
                item["ok"] = bool(
                    item["byte_identical_to_backup"] and
                    item.get("members_ok", True) and
                    item.get("artifact_check_ok", True) and
                    not any(
                        error.startswith(f"{role}:")
                        for error in restore_errors))
            else:
                item["ok"] = bool(item["byte_identical_to_backup"])
                if "restoration_artifact" in item and \
                        not item["restoration_artifact"].get("ok"):
                    item["ok"] = False
            if "control_audit_chains" in item and \
                    not item["control_audit_chains"].get("ok"):
                item["ok"] = False
            restored_entries.append(item)
        summarized = _summarize_artifact_reports(restored_artifacts)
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
            "audit_chain_checks": summarized["audit_chain_checks"],
            "restoration_artifact_checks": summarized[
                "restoration_artifact_checks"],
            "restoration_obligations": [
                {
                    "role": item.get("role"),
                    "kind": item.get("kind"),
                    "path": item.get("path"),
                    "ok": item.get("ok"),
                    "obligation": {
                        key: value for key, value in item.items()
                        if key not in (
                            "role", "kind", "path", "ok", "errors", "verify",
                            "recovery", "recovery_report", "directory_role",
                            "member_path")
                    },
                }
                for item in summarized["restoration_artifact_checks"]
            ],
            "errors": restore_errors,
            "entries": restored_entries,
            "ok": bool(
                not restore_errors and
                all(item.get("ok") for item in restored_entries)),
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
            _remove_tree(path)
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


def _parse_store_kind_argument(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise argparse.ArgumentTypeError(
            "Store kind must be ROLE=KIND, for example misc=generic")
    role, kind = value.split("=", 1)
    if not role or not kind or not ROLE_PATTERN.match(role):
        raise argparse.ArgumentTypeError("Store kind must be ROLE=KIND")
    return role, kind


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

    verify_parser = subcommands.add_parser(
        "verify", help="Verify a manifest set including databases, audit "
                       "chains and restoration journals")
    verify_parser.add_argument("--manifest", required=True)
    verify_parser.add_argument("--required-role", action="append", default=[])
    verify_parser.add_argument("--profile",
                               choices=sorted(RECOVERY_PROFILES),
                               default=None)
    verify_parser.add_argument("--allow-incomplete", action="store_true")
    verify_parser.add_argument("--quick", action="store_true",
                               help="Use quick_check instead of full integrity_check")
    verify_parser.add_argument("--allow-unsafe-modes", action="store_true")

    backup_parser = subcommands.add_parser(
        "backup-set", help="Create a new verified backup set and manifest")
    backup_parser.add_argument("--destination", required=True)
    backup_parser.add_argument("--source", action="append", required=True,
                               type=_parse_asset_argument, metavar="ROLE=PATH")
    backup_parser.add_argument("--profile",
                               choices=sorted(RECOVERY_PROFILES),
                               default=None)
    backup_parser.add_argument("--required-role", action="append", default=[])
    backup_parser.add_argument("--store-kind", action="append", default=[],
                               type=_parse_store_kind_argument,
                               metavar="ROLE=KIND")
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
        if args.command == "verify":
            report = validate_backup_set(
                args.manifest,
                required_roles=args.required_role,
                profile=args.profile,
                require_complete=not args.allow_incomplete,
                verify_hashes=True,
                strict_modes=not args.allow_unsafe_modes,
                run_database_checks=True,
                full_check=not args.quick,
                run_audit_checks=True)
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
                store_kinds=dict(args.store_kind),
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
