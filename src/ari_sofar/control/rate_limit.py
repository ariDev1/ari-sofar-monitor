"""Conservative write-endurance/rate policy and duplicate suppression.

The manufacturer marks Passive setpoints volatile but whether the block is
EEPROM-backed is unresolved.  The future physical write interval is independent
of the 1 s EMS decision interval and is conservatively rate-limited.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Mapping


@dataclass(frozen=True)
class WriteRatePolicy:
    min_command_interval_s: float = 5.0
    max_commands_per_minute: int = 6
    max_session_commands: int = 50
    target_change_threshold_w: float = 10.0
    duplicate_suppression_window_s: float = 30.0
    endurance_resolved: bool = False
    allow_high_frequency: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_command_interval_s": self.min_command_interval_s,
            "max_commands_per_minute": self.max_commands_per_minute,
            "max_session_commands": self.max_session_commands,
            "target_change_threshold_w": self.target_change_threshold_w,
            "duplicate_suppression_window_s": self.duplicate_suppression_window_s,
            "endurance_resolved": self.endurance_resolved,
            "allow_high_frequency": self.allow_high_frequency,
            "ems_decision_interval_independent": True,
            "note": ("Volatile/EEPROM endurance unresolved; conservative rate "
                     "limits apply and high-frequency writes are forbidden"),
        }


class WriteRateLimiter:
    def __init__(self, policy: WriteRatePolicy | None = None):
        self.policy = policy or WriteRatePolicy()
        self.last_command_at: dict[str, float] = {}
        self.last_values: dict[str, dict[str, float]] = {}
        self.command_times: list[float] = []
        self.decisions: list[dict[str, Any]] = []
        self.session_command_count = 0
        self.session_id: str | None = None

    def forget_session(self, session_id: str) -> None:
        if self.session_id == session_id:
            self.last_command_at.clear()
            self.last_values.clear()
            self.command_times.clear()
            self.session_command_count = 0

    @staticmethod
    def _values(plan) -> dict[str, float]:
        proposed = plan.proposed_value
        if isinstance(proposed, Mapping):
            return {key: float(value) for key, value in proposed.items()
                    if isinstance(value, (int, float)) and not isinstance(value, bool)}
        if isinstance(proposed, (int, float)) and not isinstance(proposed, bool):
            return {"value": float(proposed)}
        return {}

    def _is_duplicate(self, key: str, values: Mapping[str, float]) -> bool:
        previous = self.last_values.get(key)
        if not previous:
            return False
        if set(previous) != set(values):
            return False
        for field, value in values.items():
            if field.endswith("_w") or field in ("gdes_w", "blo_w", "bup_w"):
                if abs(value - previous[field]) > self.policy.target_change_threshold_w:
                    return False
            elif value != previous[field]:
                return False
        return True

    def evaluate(self, plan, *, now: float | None = None,
                 session_id: str | None = None, record: bool = False
                 ) -> dict[str, Any]:
        current = time.monotonic() if now is None else float(now)
        if session_id is not None and session_id != self.session_id:
            self.session_id = session_id
            self.session_command_count = 0
            self.command_times.clear()
            self.last_command_at.clear()
            self.last_values.clear()
        key = f"{plan.register_address}:{plan.register_width}"
        values = self._values(plan)
        reasons: list[str] = []
        allowed = True
        suppressed = False
        if not self.policy.allow_high_frequency and self.policy.min_command_interval_s < 1.0:
            allowed = False; reasons.append("unresolved_endurance_forbids_high_frequency")
        last = self.last_command_at.get(key)
        if last is not None and current - last < self.policy.min_command_interval_s:
            allowed = False; reasons.append("minimum_command_interval_not_elapsed")
        if self._is_duplicate(key, values) and last is not None and \
                current - last <= self.policy.duplicate_suppression_window_s:
            allowed = False; suppressed = True
            reasons.append("duplicate_or_subthreshold_change_suppressed")
        recent = [stamp for stamp in self.command_times if current - stamp < 60.0]
        if len(recent) >= self.policy.max_commands_per_minute:
            allowed = False; reasons.append("max_commands_per_minute_exceeded")
        if self.session_command_count >= self.policy.max_session_commands:
            allowed = False; reasons.append("session_command_budget_exhausted")
        if not values:
            allowed = False; reasons.append("plan_has_no_plain_numeric_target")
        decision = {
            "allowed": allowed,
            "duplicate_suppressed": suppressed,
            "reasons": reasons,
            "session_id": self.session_id,
            "command_key": key,
            "values": values,
            "policy": self.policy.to_dict(),
            "physical_transmission": False,
            "simulated_only": True,
            "recorded": False,
        }
        if record and allowed:
            self.last_command_at[key] = current
            self.last_values[key] = values
            self.command_times.append(current)
            self.session_command_count += 1
            decision["recorded"] = True
        self.decisions.append(dict(decision))
        return decision

    def check_and_record(self, plan, *, now: float | None = None,
                         session_id: str | None = None) -> dict[str, Any]:
        return self.evaluate(plan, now=now, session_id=session_id, record=True)
