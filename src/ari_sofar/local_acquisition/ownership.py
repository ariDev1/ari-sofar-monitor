"""Durable local acquisition/control ownership lease coordination.

The lease file is owner-only and guarded by an advisory file lock.  It defines
exclusive ownership between the local acquisition owner, manual control and
future autonomous control reservations.  It grants no physical write
capability: the EMS/controller remains write-disabled in shadow mode.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import threading
import uuid
from typing import Any, Callable

LOCAL_ACQUISITION = "local_acquisition"
MANUAL_CONTROL = "manual_control"
AUTONOMOUS_CONTROL = "autonomous_control"
DIAGNOSTICS_RESERVED = "diagnostics_reserved"
VALID_MODES = frozenset({
    LOCAL_ACQUISITION, MANUAL_CONTROL, AUTONOMOUS_CONTROL,
    DIAGNOSTICS_RESERVED,
})
CONTROL_MODES = frozenset({MANUAL_CONTROL, AUTONOMOUS_CONTROL,
                           DIAGNOSTICS_RESERVED})


class OwnershipError(RuntimeError):
    """Ownership coordination failure, never a device communication failure."""


class OwnershipConflictError(OwnershipError):
    """An active lease owned by another owner/mode already exists."""


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class AcquisitionOwnership:
    """Owner-only lease store shared by local acquisition and future control."""

    def __init__(self, path: str | Path, *,
                 wall_clock: Callable[[], datetime] | None = None):
        self.path = Path(path).expanduser()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._mutation_generation = 0

    @property
    def mutation_generation(self) -> int:
        """In-memory counter incremented on every durable lease mutation.

        Lets an owner cache a validated lease decision without re-opening the
        ownership file per block, while still noticing a lease acquired or
        released through this process immediately (including handover).
        """
        return self._mutation_generation

    def _now(self) -> datetime:
        value = self._wall_clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _read_locked(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        if data.get("mode") not in VALID_MODES:
            return None
        expires = _parse(data.get("expires_at"))
        if expires is None or expires <= self._now():
            return None
        return data

    def _write_locked(self, data: dict[str, Any] | None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            pass
        if data is None:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self._mutation_generation += 1
            return
        payload = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
        temp = self.path.with_name(f".{self.path.name}.tmp.{os.getpid()}")
        fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        try:
            write_all(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, self.path)
        self._mutation_generation += 1

    def _with_lock(self, callback):
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                return callback()
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _file_signature_locked(self) -> tuple[int, int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (int(stat.st_mtime_ns), int(stat.st_size), int(stat.st_ino))

    def _public(self, lease: dict[str, Any] | None) -> dict[str, Any] | None:
        if lease is None:
            return None
        result = dict(lease)
        result["write_authority"] = False
        return result

    def current(self) -> dict[str, Any] | None:
        with self._lock:
            def read():
                lease = self._read_locked()
                return self._public(lease)
            return self._with_lock(read)

    def current_with_signature(
            self, *, expected_owner_id: str | None = None
    ) -> tuple[dict[str, Any], tuple[int, int, int] | None]:
        """Read current status and its file signature under the same file lock."""
        with self._lock:
            def read():
                lease = self._read_locked()
                status = self.status_for_lease(
                    lease, expected_owner_id=expected_owner_id)
                return status, self._file_signature_locked()
            return self._with_lock(read)

    def acquire(self, mode: str, owner_id: str, *, ttl_s: float = 30.0,
                reason: str | None = None) -> dict[str, Any]:
        if mode not in VALID_MODES:
            raise OwnershipError(f"Unsupported ownership mode: {mode!r}")
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise OwnershipError("owner_id is required")
        if not isinstance(ttl_s, (int, float)) or isinstance(ttl_s, bool) \
                or ttl_s <= 0 or ttl_s > 3600:
            raise OwnershipError("ttl_s must be in (0, 3600]")

        def mutate():
            existing = self._read_locked()
            now = self._now()
            if existing is not None:
                same = (existing.get("owner_id") == owner_id and
                        existing.get("mode") == mode)
                if same:
                    existing["expires_at"] = (
                        now + timedelta(seconds=float(ttl_s))).isoformat()
                    existing["renewed_at"] = now.isoformat()
                    existing["reason"] = reason or existing.get("reason")
                    self._write_locked(existing)
                    return self._public(existing)
                # The same autonomous owner may switch atomically to the
                # existing manual pause lease for a protected command
                # transaction, and back to its autonomous session lease when
                # the transaction ends.  No other owner can share or steal the
                # lease, and competing owners still conflict.
                if existing.get("owner_id") == owner_id and \
                        existing.get("mode") in CONTROL_MODES and \
                        mode in CONTROL_MODES:
                    existing["mode"] = mode
                    existing["expires_at"] = (
                        now + timedelta(seconds=float(ttl_s))).isoformat()
                    existing["renewed_at"] = now.isoformat()
                    existing["ttl_s"] = float(ttl_s)
                    existing["reason"] = reason or existing.get("reason")
                    existing["write_authority"] = False
                    self._write_locked(existing)
                    return self._public(existing)
                # Manual/autonomous/diagnostic control explicitly preempts the
                # local acquisition lease; local acquisition must yield.
                if existing.get("mode") == LOCAL_ACQUISITION and \
                        mode in CONTROL_MODES:
                    pass
                else:
                    raise OwnershipConflictError(
                        "Active acquisition ownership lease held by "
                        f"{existing.get('mode')}:{existing.get('owner_id')}")
            lease = {
                "lease_id": str(uuid.uuid4()),
                "mode": mode,
                "owner_id": owner_id,
                "acquired_at": now.isoformat(),
                "renewed_at": now.isoformat(),
                "expires_at": (now + timedelta(seconds=float(ttl_s))).isoformat(),
                "ttl_s": float(ttl_s),
                "reason": reason,
                "preempted_local_acquisition": bool(
                    existing is not None and
                    existing.get("mode") == LOCAL_ACQUISITION),
                "write_authority": False,
            }
            self._write_locked(lease)
            return self._public(lease)

        return self._with_lock(mutate)

    def release(self, owner_id: str, mode: str | None = None) -> bool:
        def mutate():
            existing = self._read_locked()
            if existing is None:
                return False
            if existing.get("owner_id") != owner_id:
                raise OwnershipConflictError(
                    "Cannot release a lease owned by another owner")
            if mode is not None and existing.get("mode") != mode:
                raise OwnershipConflictError("Ownership mode mismatch on release")
            self._write_locked(None)
            return True

        return self._with_lock(mutate)

    def ensure_local_state(self, owner_id: str, *, ttl_s: float = 30.0,
                           renew_margin_s: float | None = None
                           ) -> tuple[dict[str, Any] | None, bool,
                                      tuple[int, int, int] | None]:
        """Acquire/validate local lease and return its exact file signature."""
        if renew_margin_s is None:
            margin = float(ttl_s) * 0.5
        else:
            if isinstance(renew_margin_s, bool) or \
                    not isinstance(renew_margin_s, (int, float)) or \
                    renew_margin_s < 0:
                raise OwnershipError(
                    "renew_margin_s must be a non-negative number")
            margin = min(float(renew_margin_s), float(ttl_s))

        def mutate():
            existing = self._read_locked()
            now = self._now()
            if existing is None:
                lease = {
                    "lease_id": str(uuid.uuid4()),
                    "mode": LOCAL_ACQUISITION,
                    "owner_id": owner_id,
                    "acquired_at": now.isoformat(),
                    "renewed_at": now.isoformat(),
                    "expires_at": (now + timedelta(seconds=float(ttl_s))).isoformat(),
                    "ttl_s": float(ttl_s),
                    "reason": "local acquisition owner",
                    "write_authority": False,
                }
                self._write_locked(lease)
                return (self._public(lease), True,
                        self._file_signature_locked())
            if existing.get("mode") == LOCAL_ACQUISITION and \
                    existing.get("owner_id") == owner_id:
                expires = _parse(existing.get("expires_at"))
                if expires is not None and \
                        (expires - now).total_seconds() > margin:
                    return (self._public(existing), True,
                            self._file_signature_locked())
                existing["expires_at"] = (
                    now + timedelta(seconds=float(ttl_s))).isoformat()
                existing["renewed_at"] = now.isoformat()
                existing["ttl_s"] = float(ttl_s)
                self._write_locked(existing)
                return (self._public(existing), True,
                        self._file_signature_locked())
            # Command-only autonomous ownership does not interrupt normal
            # read-only local acquisition / Viewer measurement snapshots.
            # The gateway serializes individual FC03/FC16 transactions and
            # independently enforces the command lease before dispatch.
            if existing.get("mode") == AUTONOMOUS_CONTROL:
                return (self._public(existing), True,
                        self._file_signature_locked())
            return (self._public(existing), False,
                    self._file_signature_locked())

        return self._with_lock(mutate)

    def ensure_local(self, owner_id: str, *, ttl_s: float = 30.0,
                     renew_margin_s: float | None = None
                     ) -> tuple[dict[str, Any] | None, bool]:
        """Acquire/validate local acquisition lease; renew only near expiry."""
        lease, allowed, _signature = self.ensure_local_state(
            owner_id, ttl_s=ttl_s, renew_margin_s=renew_margin_s)
        return lease, allowed

    def allows_local_acquisition(self, owner_id: str) -> bool:
        def read():
            existing = self._read_locked()
            if existing is None:
                return True
            return (
                (existing.get("mode") == LOCAL_ACQUISITION and
                 existing.get("owner_id") == owner_id) or
                existing.get("mode") == AUTONOMOUS_CONTROL)
        return self._with_lock(read)

    @staticmethod
    def status_for_lease(lease: dict[str, Any] | None, *,
                         expected_owner_id: str | None = None
                         ) -> dict[str, Any]:
        if lease is not None:
            lease = dict(lease)
            lease["write_authority"] = False
        local_allowed = bool(
            lease is None or lease.get("mode") == AUTONOMOUS_CONTROL or
            (lease.get("mode") == LOCAL_ACQUISITION and
             (expected_owner_id is None or
              lease.get("owner_id") == expected_owner_id)))
        return {
            "active": lease is not None,
            "lease": lease,
            "local_acquisition_allowed": local_allowed,
            "local_acquisition_paused_for_manual": bool(
                lease is not None and lease.get("mode") in (
                    MANUAL_CONTROL, DIAGNOSTICS_RESERVED)),
            "control_reservation_active": bool(
                lease is not None and lease.get("mode") in CONTROL_MODES),
            "write_authority": False,
        }

    def status(self) -> dict[str, Any]:
        return self.status_for_lease(self.current())
from ..private_fs import write_all
