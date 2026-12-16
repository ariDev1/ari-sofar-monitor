"""Single-owner serial transaction coordination for future physical control.

The selected architecture is one serial transaction owner (the ARI gateway
process).  Normal FC03 acquisition reads and a future restricted command session
share that owner; a command session must first reserve the channel exclusively
and coordinate a pause of the normal acquisition gate.  This module is
transport-agnostic and never opens a serial port: tests inject a synthetic
backend.  Production deployment remains read-only in Phase 6.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable
import uuid

from ari_sofar.acquisition_control import AcquisitionControl, AcquisitionPaused


class PhysicalCoordinationError(RuntimeError):
    """Serial coordination failure; never reported as a device communication failure."""


class ChannelReservedForControl(PhysicalCoordinationError):
    """Normal read refused because an exclusive control reservation is active."""


class PhysicalControlReservationRequired(PhysicalCoordinationError):
    """A write/control transaction requires the active exclusive lease."""


class AcquisitionDrainTimeout(PhysicalCoordinationError):
    """Normal acquisition did not become quiescent within the bounded wait."""


@dataclass
class ControlChannelReservation:
    lease_id: str
    channel_id: str
    session_id: str
    owner_id: str
    acquired_monotonic_s: float
    expires_monotonic_s: float
    ttl_s: float
    released: bool = False
    acquisition_pause_owned_by_reservation: bool = False

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        current = time.monotonic() if now is None else float(now)
        return {
            "lease_id": self.lease_id,
            "channel_id": self.channel_id,
            "session_id": self.session_id,
            "owner_id": self.owner_id,
            "acquired_monotonic_s": round(self.acquired_monotonic_s, 6),
            "expires_monotonic_s": round(self.expires_monotonic_s, 6),
            "ttl_s": self.ttl_s,
            "remaining_s": round(max(0.0, self.expires_monotonic_s - current), 3),
            "released": self.released,
            "expired": current >= self.expires_monotonic_s,
            "acquisition_pause_owned_by_reservation": (
                self.acquisition_pause_owned_by_reservation),
        }


class SingleOwnerChannelCoordinator:
    """Coordinate exclusive control reservation and acquisition pause/resume.

    ``backend`` is the single serial-owning transaction executor (in the future
    gateway integration, the existing gateway channel/transport owner).  It must
    provide ``read_holding_registers(address, quantity)`` and optionally
    ``write_multiple_registers(address, words)``.  No path, serial, socket or
    network configuration is accepted here.
    """

    def __init__(self, *, channel_id: str, backend: Any,
                 acquisition_control: AcquisitionControl | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 default_ttl_s: float = 60.0,
                 pause_wait_timeout_s: float = 2.0):
        if not isinstance(channel_id, str) or not channel_id.strip():
            raise PhysicalCoordinationError("channel_id is required")
        if backend is None or not callable(getattr(
                backend, "read_holding_registers", None)):
            raise PhysicalCoordinationError(
                "backend must expose the single-owner read_holding_registers method")
        if isinstance(default_ttl_s, bool) or \
                not isinstance(default_ttl_s, (int, float)) or default_ttl_s <= 0:
            raise PhysicalCoordinationError("default_ttl_s must be positive")
        if isinstance(pause_wait_timeout_s, bool) or \
                not isinstance(pause_wait_timeout_s, (int, float)) or \
                pause_wait_timeout_s <= 0:
            raise PhysicalCoordinationError("pause_wait_timeout_s must be positive")
        self.channel_id = channel_id
        self.backend = backend
        self.acquisition_control = acquisition_control
        self.clock = clock
        self.default_ttl_s = float(default_ttl_s)
        self.pause_wait_timeout_s = float(pause_wait_timeout_s)
        self._condition = threading.Condition(threading.RLock())
        self._closed = False
        self._pending_reservation: str | None = None
        self._active: ControlChannelReservation | None = None
        self._in_flight_reads = 0
        self._in_flight_writes = 0
        self.events: list[dict[str, Any]] = []
        self.statistics = {
            "reads": 0,
            "writes": 0,
            "rejected_reads_reserved": 0,
            "rejected_writes_without_lease": 0,
            "reservations_acquired": 0,
            "reservations_released": 0,
            "reservations_expired": 0,
            "acquisition_paused_by_coordinator": 0,
            "acquisition_resumed_by_coordinator": 0,
            "drain_timeouts": 0,
        }

    def _event(self, kind: str, **detail: Any) -> None:
        self.events.append({
            "timestamp_monotonic_s": round(self.clock(), 6),
            "event": kind, **detail,
            "physical_transmission": False,
        })

    def _now(self, now: float | None) -> float:
        return self.clock() if now is None else float(now)

    def _release_locked(self, reservation: ControlChannelReservation,
                        *, status: str) -> bool:
        if reservation.released:
            return False
        reservation.released = True
        self._active = None
        self.statistics["reservations_released"] += 1
        if status == "expired":
            self.statistics["reservations_expired"] += 1
        self._event("control_reservation_released", lease_id=reservation.lease_id,
                    session_id=reservation.session_id, status=status)
        return reservation.acquisition_pause_owned_by_reservation

    def _prune_locked(self, now: float | None = None) -> bool:
        current = self._now(now)
        if self._active is not None and current >= self._active.expires_monotonic_s:
            return self._release_locked(self._active, status="expired")
        return False

    def _resume_if_owned(self, resume_acquisition: bool) -> None:
        if resume_acquisition and self.acquisition_control is not None and \
                not self.acquisition_control.requested:
            self.acquisition_control.request_resume()
            with self._condition:
                self.statistics["acquisition_resumed_by_coordinator"] += 1
            self._event("acquisition_resume_requested")

    def _check_not_closed_locked(self) -> None:
        if self._closed:
            raise PhysicalCoordinationError("Single-owner coordinator is closed")

    def _active_lease_locked(self, lease_id: str, now: float | None = None
                             ) -> ControlChannelReservation:
        expired_resume = self._prune_locked(now)
        if expired_resume:
            # Resume outside the condition lock in callers via this flag is
            # unnecessary for a refused write; handle in try/finally below.
            pass
        reservation = self._active
        if reservation is None or reservation.released or \
                reservation.lease_id != lease_id:
            raise PhysicalControlReservationRequired(
                "No active matching exclusive physical control reservation")
        return reservation

    def reserve_control_channel(
        self, *, session_id: str, owner_id: str,
        ttl_s: float | None = None, now: float | None = None,
    ) -> ControlChannelReservation:
        if not isinstance(session_id, str) or not session_id.strip():
            raise PhysicalCoordinationError("session_id is required")
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise PhysicalCoordinationError("owner_id is required")
        ttl = self.default_ttl_s if ttl_s is None else float(ttl_s)
        if ttl <= 0:
            raise PhysicalCoordinationError("reservation ttl_s must be positive")
        current = self._now(now)
        resume_expired = False
        with self._condition:
            self._check_not_closed_locked()
            resume_expired = self._prune_locked(current)
            if self._active is not None:
                raise PhysicalCoordinationError(
                    "Channel already has an active exclusive control reservation")
            if self._pending_reservation is not None:
                raise PhysicalCoordinationError(
                    "Another exclusive control reservation is pending")
            self._pending_reservation = session_id
            had_requested = (self.acquisition_control.requested
                             if self.acquisition_control is not None else None)
            if self.acquisition_control is not None and had_requested:
                self.acquisition_control.request_pause()
                self.statistics["acquisition_paused_by_coordinator"] += 1
                self._event("acquisition_pause_requested", session_id=session_id)
        self._resume_if_owned(resume_expired)
        deadline = current + self.pause_wait_timeout_s
        drained = False
        try:
            while True:
                with self._condition:
                    self._check_not_closed_locked()
                    coordinator_reads = self._in_flight_reads
                    control_inflight = (
                        self.acquisition_control.snapshot().get("in_flight", 0)
                        if self.acquisition_control is not None else 0)
                    if coordinator_reads == 0 and control_inflight == 0:
                        drained = True
                        break
                    remaining = deadline - self._now(None)
                    if remaining <= 0:
                        break
                    self._condition.wait(min(0.05, remaining))
            if not drained:
                with self._condition:
                    self._pending_reservation = None
                    self.statistics["drain_timeouts"] += 1
                if self.acquisition_control is not None and had_requested:
                    self.acquisition_control.request_resume()
                    with self._condition:
                        self.statistics["acquisition_resumed_by_coordinator"] += 1
                    self._event("acquisition_resume_after_drain_timeout")
                raise AcquisitionDrainTimeout(
                    "Acquisition did not become quiescent within the bounded wait")
            with self._condition:
                self._check_not_closed_locked()
                acquire_time = self._now(now)
                lease = ControlChannelReservation(
                    lease_id=str(uuid.uuid4()),
                    channel_id=self.channel_id,
                    session_id=session_id, owner_id=owner_id,
                    acquired_monotonic_s=acquire_time,
                    expires_monotonic_s=acquire_time + ttl,
                    ttl_s=ttl,
                    acquisition_pause_owned_by_reservation=bool(
                        self.acquisition_control is not None and had_requested))
                self._active = lease
                self._pending_reservation = None
                self.statistics["reservations_acquired"] += 1
                self._event("control_reservation_acquired",
                            lease_id=lease.lease_id, session_id=session_id,
                            owner_id=owner_id, ttl_s=ttl)
                self._condition.notify_all()
                return lease
        except BaseException:
            with self._condition:
                if self._pending_reservation == session_id:
                    self._pending_reservation = None
                self._condition.notify_all()
            raise

    def release_control_reservation(self, lease_id: str, *,
                                    now: float | None = None) -> dict[str, Any]:
        resume = False
        with self._condition:
            current = self._now(now)
            if self._active is None:
                return {"released": True, "already_inactive": True}
            if self._active.lease_id != lease_id:
                raise PhysicalControlReservationRequired(
                    "Cannot release another session's control reservation")
            if self._in_flight_writes > 0:
                raise PhysicalCoordinationError(
                    "Cannot release reservation while a control transaction is in flight")
            expired_resume = self._prune_locked(current)
            if self._active is not None:
                reservation = self._active
                resume = self._release_locked(reservation, status="released")
                result = reservation.to_dict(current)
            else:
                result = {"released": True, "expired": True,
                          "lease_id": lease_id}
            self._condition.notify_all()
        self._resume_if_owned(bool(resume or expired_resume))
        return result

    def execute_read(self, address: int, quantity: int) -> list[int]:
        with self._condition:
            self._check_not_closed_locked()
            current = self._now(None)
            resume = self._prune_locked(current)
            if resume:
                # Cannot resume inside the lock; flag and do after.
                pass
            if self._active is not None or self._pending_reservation is not None:
                self.statistics["rejected_reads_reserved"] += 1
                raise ChannelReservedForControl(
                    "Serial channel is reserved/being reserved for physical control; "
                    "normal acquisition read was not transmitted")
            self._in_flight_reads += 1
        self._resume_if_owned(resume)
        began_control_request = False
        if self.acquisition_control is not None:
            try:
                self.acquisition_control.begin_request()
                began_control_request = True
            except AcquisitionPaused:
                with self._condition:
                    self._in_flight_reads -= 1
                    self._condition.notify_all()
                raise
        try:
            words = self.backend.read_holding_registers(address, quantity)
            with self._condition:
                self.statistics["reads"] += 1
            return list(words)
        finally:
            if began_control_request:
                self.acquisition_control.end_request()
            with self._condition:
                self._in_flight_reads -= 1
                self._condition.notify_all()

    def execute_write(self, lease_id: str, address: int, words: list[int],
                      *, now: float | None = None) -> dict[str, Any]:
        if not isinstance(words, (list, tuple)) or not words:
            raise PhysicalCoordinationError("Write words are required")
        expired_resume = False
        error: Exception | None = None
        write = None
        with self._condition:
            self._check_not_closed_locked()
            current = self._now(now)
            expired_resume = self._prune_locked(current)
            reservation = self._active
            if reservation is None or reservation.lease_id != lease_id:
                self.statistics["rejected_writes_without_lease"] += 1
                error = PhysicalControlReservationRequired(
                    "Physical control write requires the active exclusive lease")
            else:
                write = getattr(self.backend, "write_multiple_registers", None)
                if not callable(write):
                    error = PhysicalCoordinationError(
                        "Backend does not implement guarded write_multiple_registers")
                elif self._in_flight_reads > 0:
                    error = PhysicalCoordinationError(
                        "Unexpected in-flight read during exclusive control")
                else:
                    self._in_flight_writes += 1
                    self._event("control_write_dispatched", lease_id=lease_id,
                                address=address, width=len(words))
        if error is not None:
            self._resume_if_owned(expired_resume)
            raise error
        self._resume_if_owned(expired_resume)
        try:
            result = write(address, list(words))
            with self._condition:
                self.statistics["writes"] += 1
            return result
        finally:
            with self._condition:
                self._in_flight_writes -= 1
                self._condition.notify_all()

    def close(self, *, resume_acquisition: bool = True) -> None:
        resume = False
        with self._condition:
            self._closed = True
            if self._active is not None:
                resume = self._release_locked(self._active, status="closed")
            self._pending_reservation = None
            if resume_acquisition and self.acquisition_control is not None and \
                    not self.acquisition_control.requested:
                resume = True
            self._condition.notify_all()
        self._resume_if_owned(bool(resume))

    def status_snapshot(self) -> dict[str, Any]:
        with self._condition:
            current = self._now(None)
            if self._active is not None and \
                    current >= self._active.expires_monotonic_s:
                pass
            active = (self._active.to_dict(current)
                      if self._active is not None else None)
            return {
                "channel_id": self.channel_id,
                "single_owner": True,
                "closed": self._closed,
                "reservation_pending": self._pending_reservation is not None,
                "active_reservation": active,
                "in_flight_reads": self._in_flight_reads,
                "in_flight_writes": self._in_flight_writes,
                "statistics": dict(self.statistics),
                "acquisition_control": (
                    self.acquisition_control.snapshot()
                    if self.acquisition_control is not None else None),
                "physical_transmission": False,
            }
