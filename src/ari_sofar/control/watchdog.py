"""Simulated watchdog and failure policy for future Passive Mode control.

Manufacturer timeout/action semantics are documented only as:
timeout seconds (0 disables), action 0 forces standby, action 1 restores the
energy-storage mode before entering Passive.  Physical expiry behaviour is not
verified; this module simulates documented possibilities only and never claims
a physical safe state.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ari_sofar.ems.models import iso_now


@dataclass
class SimulatedWatchdog:
    timeout_s: int = 0
    fallback_action: int = 0
    clock: Callable[[], float] | None = None
    previous_storage_mode: int = 0
    current_storage_mode: str = "autonomous_self_use"
    active: bool = False
    last_heartbeat: float | None = None
    events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self):
        if isinstance(self.timeout_s, bool) or not isinstance(self.timeout_s, int):
            raise ValueError("timeout_s must be an integer number of seconds")
        if not 0 <= self.timeout_s <= 65535:
            raise ValueError("timeout_s must be 0..65535 seconds")
        if self.fallback_action not in (0, 1):
            raise ValueError("fallback_action must be 0 (force standby) or 1 (restore previous mode)")
        if self.clock is None:
            import time
            self.clock = time.monotonic

    def _event(self, kind: str, **detail):
        event = {
            "timestamp_monotonic_s": self.now(),
            "recorded_at": iso_now(),
            "event": kind,
            "timeout_s": self.timeout_s,
            "fallback_action": self.fallback_action,
            "simulated_only": True,
            "physical_transmission": False,
            **detail,
        }
        self.events.append(event)
        return event

    def now(self) -> float:
        return float(self.clock())

    def configure(self, *, timeout_s: int, fallback_action: int,
                  previous_storage_mode: int = 0) -> dict[str, Any]:
        SimulatedWatchdog(timeout_s=timeout_s, fallback_action=fallback_action)
        if previous_storage_mode not in (0, 1, 2, 3, 4):
            raise ValueError("previous_storage_mode must be documented mode code")
        self.timeout_s = timeout_s
        self.fallback_action = fallback_action
        self.previous_storage_mode = previous_storage_mode
        return self._event("configured", enabled=timeout_s > 0)

    def arm(self, now: float | None = None) -> dict[str, Any]:
        self.active = True
        self.last_heartbeat = self.now() if now is None else float(now)
        return self._event("armed", enabled=self.timeout_s > 0)

    def heartbeat(self, now: float | None = None, *,
                  designated_control_command: bool = True) -> dict[str, Any]:
        current = self.now() if now is None else float(now)
        if not self.active:
            return self._event("heartbeat_ignored_not_armed")
        self.last_heartbeat = current
        return self._event("heartbeat",
                           designated_control_command=designated_control_command,
                           note=("Whether all Modbus traffic resets the physical "
                                 "watchdog is unverified; simulation models only "
                                 "designated control traffic when selected"))

    def tick(self, now: float | None = None) -> dict[str, Any] | None:
        if not self.active or self.timeout_s <= 0 or self.last_heartbeat is None:
            return None
        current = self.now() if now is None else float(now)
        elapsed = current - self.last_heartbeat
        if elapsed < self.timeout_s:
            return None
        if self.fallback_action == 1:
            destination = "previous_energy_storage_mode"
            resulting_mode = self.previous_storage_mode
        else:
            destination = "standby"
            resulting_mode = None
        self.active = False
        self.current_storage_mode = destination
        return self._event(
            "timeout_fallback", elapsed_s=round(elapsed, 3),
            destination=destination, resulting_mode=resulting_mode,
            physical_behaviour_unverified=True,
            note=("Simulated documented possibility only; standby or restored "
                  "mode is not physically verified"))

    def expire_controller(self, *, reason: str = "controller_process_terminated"
                          ) -> dict[str, Any]:
        self.active = False
        return self._event("controller_lost", reason=reason,
                           physical_behaviour_unverified=True)

    def disarm(self, reason: str = "normal_shutdown") -> dict[str, Any]:
        self.active = False
        return self._event("disarmed", reason=reason)

    def snapshot(self) -> dict[str, Any]:
        return {
            "timeout_s": self.timeout_s,
            "fallback_action": self.fallback_action,
            "active": self.active,
            "last_heartbeat": self.last_heartbeat,
            "current_storage_mode": self.current_storage_mode,
            "events": [dict(event) for event in self.events],
            "physical_behaviour_unverified": True,
        }
