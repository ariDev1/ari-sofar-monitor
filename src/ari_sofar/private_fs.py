"""Owner-only filesystem permission helpers.

Synthetic evidence, configuration, state, log and SQLite databases must not be
readable by other local users.  These helpers create private directories/files
with restrictive permissions, secure SQLite sidecars, and provide an explicit
operator-reviewed audit/remediation path for existing private paths.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Iterable

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
SQLITE_SIDECAR_SUFFIXES = ("", "-wal", "-shm", "-journal")


class PermissionAuditError(RuntimeError):
    """Invalid permission audit/remediation request."""


def ensure_private_parent(path: str | Path) -> Path:
    """Create a missing parent directory with owner-only mode.

    Existing directories are never chmodded implicitly (that could alter a
    shared operator directory such as a repository root).
    """
    parent = Path(path).expanduser().parent
    if not parent.exists():
        parent.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
        try:
            parent.chmod(PRIVATE_DIR_MODE)
        except OSError:
            pass
    return parent


def ensure_private_dir(path: str | Path) -> Path:
    """Create a directory owner-only if missing, without changing existing dirs."""
    target = Path(path).expanduser()
    if not target.exists():
        target.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
        try:
            target.chmod(PRIVATE_DIR_MODE)
        except OSError:
            pass
    return target


def write_all(fd: int, data: bytes) -> None:
    """Write all bytes to an open file descriptor, rejecting short writes."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if not isinstance(written, int) or written <= 0:
            raise OSError("short write while persisting private file")
        view = view[written:]


def secure_private_file(path: str | Path, mode: int = PRIVATE_FILE_MODE) -> None:
    """Best-effort chmod of a private regular file (never follows symlinks)."""
    target = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), flags)
    except OSError:
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return
        if stat.S_IMODE(info.st_mode) == mode:
            return
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def create_private_file(path: str | Path, *,
                        mode: int = PRIVATE_FILE_MODE) -> Path:
    """Create an empty owner-only file if absent (never truncates existing)."""
    target = Path(path).expanduser()
    ensure_private_parent(target)
    try:
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                     mode)
    except FileExistsError:
        return target
    try:
        os.fchmod(fd, mode)
    finally:
        os.close(fd)
    return target


def secure_sqlite_files(database_path: str | Path,
                        mode: int = PRIVATE_FILE_MODE) -> None:
    """Restrict a SQLite main file and all sidecars to owner-only mode."""
    base = str(Path(database_path).expanduser())
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        secure_private_file(base + suffix, mode)


def secure_path_if_created(path: str | Path, existed: bool,
                           mode: int = PRIVATE_FILE_MODE) -> None:
    if not existed:
        secure_private_file(path, mode)


def audit_permissions(paths: Iterable[str | Path]) -> dict:
    """Inspect explicit private paths for group/other permission bits.

    This function is read-only and never changes anything.
    """
    findings: list[dict] = []
    errors: list[dict] = []
    inspected = 0
    for raw in paths:
        path = Path(raw).expanduser()
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append({
                "path": str(path),
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        inspected += 1
        if stat.S_ISLNK(info.st_mode):
            findings.append({
                "path": str(path), "exists": True, "kind": "symlink",
                "mode": None, "exposed": False,
                "reason": "symlink_not_followed",
                "group_or_other_readable": False,
                "group_or_other_writable": False,
            })
            continue
        mode = stat.S_IMODE(info.st_mode)
        expected = PRIVATE_DIR_MODE if stat.S_ISDIR(info.st_mode) else PRIVATE_FILE_MODE
        exposed = bool(mode & 0o077)
        if exposed:
            findings.append({
                "path": str(path), "exists": True,
                "kind": "directory" if stat.S_ISDIR(info.st_mode) else "file",
                "mode": f"{mode:04o}",
                "expected_mode": f"{expected:04o}",
                "exposed": exposed,
                "group_or_other_readable": bool(mode & 0o044),
                "group_or_other_writable": bool(mode & 0o022),
            })
    return {
        "contract": "ari_sofar_permission_audit_v1",
        "inspected": inspected,
        "compliant": not findings and not errors,
        "findings": findings,
        "errors": errors,
        "private_file_mode": f"{PRIVATE_FILE_MODE:04o}",
        "private_dir_mode": f"{PRIVATE_DIR_MODE:04o}",
    }


def remediate_permissions(paths: Iterable[str | Path], *,
                          confirm: bool = False) -> dict:
    """Tighten explicitly listed private paths only after explicit confirmation."""
    if not confirm:
        return {
            "contract": "ari_sofar_permission_remediation_v1",
            "confirmed": False,
            "changed": [],
            "skipped": [],
            "note": ("No files were changed. Re-run with explicit confirmation "
                     "(--confirm) after reviewing the audit findings."),
        }
    changed: list[dict] = []
    skipped: list[dict] = []
    for raw in paths:
        path = Path(raw).expanduser()
        try:
            info = path.lstat()
        except OSError:
            skipped.append({"path": str(path), "reason": "missing"})
            continue
        if stat.S_ISLNK(info.st_mode):
            skipped.append({"path": str(path), "reason": "symlink_not_followed"})
            continue
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            skipped.append({"path": str(path), "reason": "not_regular_or_directory"})
            continue
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | \
            getattr(os, "O_CLOEXEC", 0)
        if stat.S_ISDIR(info.st_mode):
            flags |= getattr(os, "O_DIRECTORY", 0)
        fd = None
        try:
            fd = os.open(str(path), flags)
            opened = os.fstat(fd)
            if stat.S_ISDIR(opened.st_mode) and stat.S_ISDIR(info.st_mode):
                target_mode = PRIVATE_DIR_MODE
            elif stat.S_ISREG(opened.st_mode) and stat.S_ISREG(info.st_mode):
                target_mode = (0o700 if opened.st_mode & 0o100
                               else PRIVATE_FILE_MODE)
            else:
                skipped.append({
                    "path": str(path),
                    "reason": "path_type_changed_during_remediation"})
                continue
            before = stat.S_IMODE(opened.st_mode)
            if before == target_mode:
                continue
            os.fchmod(fd, target_mode)
        except OSError as exc:
            skipped.append({"path": str(path),
                            "reason": f"{type(exc).__name__}: {exc}"})
            continue
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        changed.append({
            "path": str(path),
            "before": f"{before:04o}",
            "after": f"{target_mode:04o}",
        })
    return {
        "contract": "ari_sofar_permission_remediation_v1",
        "confirmed": True,
        "changed": changed,
        "skipped": skipped,
        "changed_count": len(changed),
    }


def private_paths_for_config(config_path: str | Path, *,
                             state_dir: str | Path | None = None,
                             database: str | Path | None = None,
                             ems_database: str | Path | None = None,
                             extra: Iterable[str | Path] = ()) -> list[Path]:
    """Collect conventional private paths for an explicit audit invocation.

    Only paths belonging to the application configuration/state are included;
    callers can supply additional paths explicitly.
    """
    config = Path(config_path).expanduser()
    paths: list[Path] = [config]
    parent = config.parent
    for name in ("config.ems.toml", "config.gateway.toml",
                 "config.local-acquisition.toml", "config.ems-controller.toml",
                 "config.ems-controller.snapshot.toml"):
        candidate = parent / name
        if candidate.exists():
            paths.append(candidate)
    if state_dir is not None:
        state = Path(state_dir).expanduser()
        if state.exists():
            paths.append(state)
            for child in sorted(state.rglob("*")):
                # Skip large snapshot payload trees that are intentionally
                # readable only via their parent; still audit manifests and
                # top-level state files.
                if "deployments" in child.parts or "venvs" in child.parts:
                    if child.parent.name not in ("deployments", "venvs"):
                        continue
                if child.is_file() or child.is_dir():
                    paths.append(child)
    if database is not None:
        base = str(Path(database).expanduser())
        for suffix in SQLITE_SIDECAR_SUFFIXES:
            paths.append(Path(base + suffix))
        paths.append(Path(base + ".retention-state.json"))
    if ems_database is not None:
        base = str(Path(ems_database).expanduser())
        for suffix in SQLITE_SIDECAR_SUFFIXES:
            paths.append(Path(base + suffix))
    for item in extra:
        paths.append(Path(item).expanduser())
    # De-duplicate preserving order.
    seen: set[str] = set()
    result = []
    for item in paths:
        key = str(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result
