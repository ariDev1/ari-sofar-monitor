"""Shared read-only SQLite sidecar guard and storage helpers.

SQLite WAL-mode databases require their ``-shm`` shared-memory sidecar for
concurrent readers.  Opening a cleanly closed/cleaned WAL-mode database with a
plain ``mode=ro`` connection causes SQLite to create ``-wal``/``-shm`` sidecars
as a filesystem side effect.  Read-only query and inspection paths must never
mutate the filesystem, so this module refuses such opens explicitly and lets
callers report an unavailable/empty result without creating any file.

``immutable=1`` is never used when a live ``-wal`` exists because it would
silently ignore active WAL frames.  It is used only as an explicit opt-in for
a cleanly closed WAL-header main file with no ``-wal``/``-shm`` sidecars at
all; callers that must report occupancy/inspection unavailable for any
missing sidecar disable that fallback.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
from typing import Any

WAL_DATABASE_SHM_SIDECAR_ABSENT = "wal_database_shm_sidecar_absent"


def database_identity(path: str | Path) -> str:
    """Stable non-reversible identity for a configured SQLite database path."""
    canonical = str(Path(path).expanduser().resolve(strict=False))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ReadOnlySqliteUnavailable(sqlite3.OperationalError):
    """A read-only SQLite open was refused to avoid creating sidecars."""

    def __init__(self, reason: str = WAL_DATABASE_SHM_SIDECAR_ABSENT,
                 message: str | None = None):
        self.reason = reason
        super().__init__(message or (
            f"{reason}: WAL-mode SQLite database has no -shm sidecar; "
            "read-only access refused without creating sidecars"))


def sqlite_header_is_wal(path: str | Path) -> bool:
    """Return True when the SQLite header declares WAL journal mode.

    SQLite stores the file-format write/read versions at header bytes 18 and
    19; value 2 on both indicates WAL mode.
    """
    try:
        with Path(path).open("rb") as stream:
            header = stream.read(20)
    except OSError:
        return False
    return len(header) >= 20 and header[18] == 2 and header[19] == 2


def _cleanly_closed_wal_main_file(path: Path) -> bool:
    """True for a WAL-header database with no sidecar-files present at all.

    With both ``-wal`` and ``-shm`` absent, all committed frames are in the
    complete main file.  This is not a live WAL database.  A clean-closed main
    file can be read with SQLite's immutable read-only mode without creating
    sidecars; a present ``-wal`` without ``-shm`` is never treated this way.
    """
    return (
        sqlite_header_is_wal(path)
        and not Path(str(path) + "-wal").exists()
        and not Path(str(path) + "-shm").exists()
    )


def read_only_sqlite_unavailable_reason(
        path: str | Path, *,
        allow_clean_closed_immutable: bool = False) -> str | None:
    """Return the refusal reason for a path, or None when safe to open.

    A live WAL-mode database requires BOTH ``-wal`` and ``-shm`` sidecars to be
    present before a plain ``mode=ro`` open is safe: an existing ``-shm`` with
    no ``-wal`` causes SQLite read-only open to recreate ``-wal`` as a side
    effect, just as a missing ``-shm`` does.  Only the complete absence of both
    sidecars can be treated as an optional cleanly closed main-file read.
    """
    target = Path(path)
    if sqlite_header_is_wal(target):
        wal = Path(str(target) + "-wal")
        shm = Path(str(target) + "-shm")
        if wal.is_file() and shm.is_file():
            return None
        if allow_clean_closed_immutable and not wal.exists() and not shm.exists():
            return None
        return WAL_DATABASE_SHM_SIDECAR_ABSENT
    return None


def require_read_only_sqlite_safe(
        path: str | Path, *,
        allow_clean_closed_immutable: bool = False) -> None:
    """Raise ReadOnlySqliteUnavailable when a read-only open would create files."""
    reason = read_only_sqlite_unavailable_reason(
        path, allow_clean_closed_immutable=allow_clean_closed_immutable)
    if reason is not None:
        raise ReadOnlySqliteUnavailable(reason)


def open_sqlite_readonly(
        path: str | Path, *,
        timeout: float = 5.0,
        check_same_thread: bool = False,
        row_factory: Any = None,
        query_only: bool = True,
        busy_timeout_ms: int = 2000,
        allow_clean_closed_immutable: bool = True) -> sqlite3.Connection:
    """Open an existing SQLite database read-only with the sidecar guard.

    Refuses WAL-mode files without a present ``-shm`` sidecar before SQLite
    opens the path, so neither ``-wal`` nor ``-shm`` can be created.  A
    cleanly closed WAL-header main file with no ``-wal``/``-shm`` sidecars can
    optionally be read with SQLite ``immutable=1`` (no live WAL exists and no
    files are created); callers that must report occupancy/inspection as
    unavailable for any sidecar absence pass
    ``allow_clean_closed_immutable=False``.
    """
    target = Path(path)
    require_read_only_sqlite_safe(
        target, allow_clean_closed_immutable=allow_clean_closed_immutable)
    clean_closed = (
        allow_clean_closed_immutable and
        _cleanly_closed_wal_main_file(target)
    )
    uri = target.resolve().as_uri()
    separator = "&" if "?" in uri else "?"
    if clean_closed:
        query = "mode=ro&immutable=1"
    else:
        query = "mode=ro"
    connection = sqlite3.connect(
        f"{uri}{separator}{query}", uri=True, timeout=timeout,
        check_same_thread=check_same_thread)
    try:
        if row_factory is not None:
            connection.row_factory = row_factory
        connection.execute(f"PRAGMA busy_timeout={max(0, int(busy_timeout_ms))}")
        if query_only:
            connection.execute("PRAGMA query_only=ON")
    except BaseException:
        connection.close()
        raise
    return connection
