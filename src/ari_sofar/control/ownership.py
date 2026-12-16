"""Control ownership model and offline conflict registry.

This is a conceptual extension of the local ServiceOwnership lock for future
control sessions.  It does not open serial ports, transports or OS service
locks and never competes with the running production acquisition worker.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Any
import uuid

from ari_sofar.ems.models import iso_now

READ_ONLY_MONITORING = "read_only_monitoring"
EMS_SHADOW = "ems_shadow"
DIAGNOSTIC_READ = "diagnostic_read"
PHYSICAL_COMMAND = "physical_command"
OPERATOR_AUTHORIZATION = "operator_authorization"
SIMULATED_CONTROL = "simulated_control"
BENCH_CONTROL = "bench_control"
VALID_MODES = frozenset({
    READ_ONLY_MONITORING, EMS_SHADOW, DIAGNOSTIC_READ, PHYSICAL_COMMAND,
    OPERATOR_AUTHORIZATION, SIMULATED_CONTROL, BENCH_CONTROL,
})
COMMAND_MODES = frozenset({PHYSICAL_COMMAND, SIMULATED_CONTROL, BENCH_CONTROL})


class ControlOwnershipError(RuntimeError):
    """Ownership conflict; never reported as a device communication failure."""


@dataclass
class OwnershipLease:
    lease_id: str
    device_id: str
    mode: str
    owner_id: str
    session_id: str | None
    acquired_monotonic: float
    expires_monotonic: float
    acquired_at: str
    released: bool = False

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        current = time.monotonic() if now is None else now
        return {
            "lease_id": self.lease_id, "device_id": self.device_id,
            "mode": self.mode, "owner_id": self.owner_id,
            "session_id": self.session_id,
            "acquired_at": self.acquired_at,
            "remaining_s": max(0.0, round(self.expires_monotonic - current, 3)),
            "released": self.released,
            "expired": current >= self.expires_monotonic,
        }


class ControlOwnershipRegistry:
    """Thread-safe offline registry for control/diagnostic ownership tests."""

    def __init__(self):
        self._lock = threading.RLock()
        self._leases: dict[str, list[OwnershipLease]] = {}
        self.events: list[dict[str, Any]] = []

    def _prune(self, now: float) -> None:
        for device_id, leases in list(self._leases.items()):
            active = []
            for lease in leases:
                if lease.released or now >= lease.expires_monotonic:
                    if not lease.released:
                        lease.released = True
                        self.events.append({
                            "event": "lease_expired", "device_id": device_id,
                            "lease_id": lease.lease_id, "mode": lease.mode})
                else:
                    active.append(lease)
            if active:
                self._leases[device_id] = active
            else:
                self._leases.pop(device_id, None)

    def acquire(self, device_id: str, mode: str, *, owner_id: str,
                session_id: str | None = None, ttl_s: float = 30.0,
                now: float | None = None,
                monitor_owns_channel: bool = False,
                operator_authorization_id: str | None = None
                ) -> OwnershipLease:
        if mode not in VALID_MODES:
            raise ControlOwnershipError(f"Unsupported ownership mode: {mode!r}")
        if not owner_id:
            raise ControlOwnershipError("owner_id is required")
        if ttl_s <= 0:
            raise ControlOwnershipError("ownership lease ttl_s must be positive")
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            self._prune(current)
            active = self._leases.get(device_id, [])
            if mode in COMMAND_MODES:
                if monitor_owns_channel:
                    self.events.append({
                        "event": "conflict", "device_id": device_id,
                        "mode": mode, "reason": "read_only_monitoring_owns_channel"})
                    raise ControlOwnershipError(
                        "Exclusive channel ownership cannot be acquired while the "
                        "normal monitoring acquisition channel is active; a "
                        "coordinated handover is required")
                conflicting = [lease for lease in active if lease.mode != OPERATOR_AUTHORIZATION]
                if conflicting:
                    self.events.append({
                        "event": "conflict", "device_id": device_id, "mode": mode,
                        "reason": "another_controller_active"})
                    raise ControlOwnershipError(
                        "Another controller already owns this device: " +
                        ", ".join(f"{lease.mode}:{lease.owner_id}" for lease in conflicting))
                if any(lease.mode in COMMAND_MODES for lease in active):
                    raise ControlOwnershipError("Only one physical/simulated controller is permitted")
            elif any(lease.mode in COMMAND_MODES for lease in active):
                self.events.append({
                    "event": "conflict", "device_id": device_id, "mode": mode,
                    "reason": "command_controller_active"})
                raise ControlOwnershipError(
                    "Read-only ownership cannot join an active command controller")
            if mode == PHYSICAL_COMMAND and not operator_authorization_id:
                raise ControlOwnershipError(
                    "Physical command ownership requires an active operator authorization")
            lease = OwnershipLease(
                lease_id=str(uuid.uuid4()), device_id=device_id, mode=mode,
                owner_id=owner_id, session_id=session_id,
                acquired_monotonic=current, expires_monotonic=current + float(ttl_s),
                acquired_at=iso_now())
            self._leases.setdefault(device_id, []).append(lease)
            self.events.append({
                "event": "acquired", "device_id": device_id,
                "lease_id": lease.lease_id, "mode": mode,
                "owner_id": owner_id, "session_id": session_id,
                "operator_authorization_id": operator_authorization_id})
            return lease

    def release(self, lease: OwnershipLease, *, now: float | None = None) -> None:
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            if lease.released:
                return
            lease.released = True
            self.events.append({
                "event": "released", "device_id": lease.device_id,
                "lease_id": lease.lease_id, "mode": lease.mode})
            self._prune(current)

    def assert_active(self, lease: OwnershipLease, *, device_id: str | None = None,
                      allowed_modes: set[str] | frozenset[str] | None = None,
                      now: float | None = None) -> None:
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            self._prune(current)
            if lease.released or current >= lease.expires_monotonic:
                raise ControlOwnershipError("Ownership lease is released or expired")
            if device_id is not None and lease.device_id != device_id:
                raise ControlOwnershipError("Ownership lease device mismatch")
            if allowed_modes is not None and lease.mode not in allowed_modes:
                raise ControlOwnershipError(
                    f"Ownership mode {lease.mode!r} is not authorized for this operation")
            if lease not in self._leases.get(lease.device_id, []):
                raise ControlOwnershipError("Ownership lease is not active in registry")

    def active_leases(self, device_id: str | None = None,
                      now: float | None = None) -> list[dict[str, Any]]:
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            self._prune(current)
            if device_id is not None:
                leases = self._leases.get(device_id, [])
            else:
                leases = [lease for items in self._leases.values() for lease in items]
            return [lease.to_dict(current) for lease in leases]

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        with self._lock:
            self._prune(time.monotonic() if now is None else float(now))
            return {
                "active": {device: [lease.to_dict(now) for lease in leases]
                           for device, leases in self._leases.items()},
                "events": [dict(event) for event in self.events],
                "physical_transmission": False,
                "simulated_only": True,
            }
