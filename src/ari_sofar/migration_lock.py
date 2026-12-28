"""Local migration ownership serialization for SQLite schema upgrades.

POSIX advisory locks coordinate local threads/processes using the same local
filesystem; they do not claim cross-workstation coordination.  SQLite's own
``BEGIN IMMEDIATE`` transaction remains the authoritative schema-change
serialization and the schema version is re-read after ownership is acquired.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import threading
import time

MIGRATION_LOCK_TIMEOUT_S = float(os.environ.get("ARI_SOFAR_MIGRATION_LOCK_TIMEOUT", "30"))
_LOCK_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


class MigrationLockError(RuntimeError):
    """Clear diagnostic when local migration ownership cannot be acquired."""


@contextmanager
def migration_ownership(database_path, *, timeout: float | None = None):
    if timeout is None:
        timeout = MIGRATION_LOCK_TIMEOUT_S
    canonical = str(Path(database_path).expanduser().resolve(strict=False))
    with _LOCK_GUARD:
        thread_lock = _THREAD_LOCKS.setdefault(canonical, threading.Lock())
    deadline = time.monotonic() + max(0.0, float(timeout))
    acquired = thread_lock.acquire(timeout=max(0.0, deadline - time.monotonic()))
    if not acquired:
        raise MigrationLockError(
            f"Timed out waiting for local database migration ownership for "
            f"{canonical} after {timeout:g} s; another local process/thread is "
            "initializing or migrating the schema. No schema change was made.")
    lock_dir = Path(tempfile.gettempdir()) / (
        f"ari-sofar-monitor-migration-locks-{os.getuid()}")
    lock_path = lock_dir / (
        hashlib.sha256(canonical.encode("utf-8")).hexdigest() + ".lock")
    fd = None
    locked = False
    try:
        try:
            lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            dir_info = lock_dir.lstat()
            if (not stat.S_ISDIR(dir_info.st_mode) or
                    stat.S_ISLNK(dir_info.st_mode) or
                    dir_info.st_uid != os.getuid() or
                    stat.S_IMODE(dir_info.st_mode) & 0o077):
                raise MigrationLockError(
                    f"Migration lock directory {lock_dir} is not a private "
                    "owner-only directory")
            flags = (os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) |
                     getattr(os, "O_NOFOLLOW", 0))
            fd = os.open(lock_path, flags, 0o600)
            file_info = os.fstat(fd)
            if not stat.S_ISREG(file_info.st_mode) or \
                    file_info.st_uid != os.getuid():
                raise MigrationLockError(
                    f"Migration lock {lock_path} is not an owner regular file")
        except MigrationLockError:
            raise
        except OSError as exc:
            raise MigrationLockError(
                f"Unable to create local migration ownership lock for {canonical}: "
                f"{exc}; no schema change was made.") from exc
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise MigrationLockError(
                        f"Timed out waiting for local database migration ownership "
                        f"for {canonical} after {timeout:g} s; another local process "
                        "is initializing or migrating the schema. No schema change "
                        "was made.")
                time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
            except OSError as exc:
                raise MigrationLockError(
                    f"Unable to acquire local migration ownership lock for "
                    f"{canonical}: {exc}; no schema change was made.") from exc
        yield
    finally:
        if fd is not None:
            if locked:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        thread_lock.release()
