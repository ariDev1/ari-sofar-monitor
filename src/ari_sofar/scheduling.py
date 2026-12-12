"""Deadline-aware scheduling for optional documented measurements.

Only explicitly reviewed optional measurements are supported. Operating state
(0x0404/1) is the first; the internal DC-bus candidate is not activated. The
scheduler never displaces the essential AC/PV/battery sequence and never creates
a persisted block for a decision that did not result in a request.
"""
from collections import deque
from dataclasses import dataclass
import time

STATES = ("disabled", "not_due", "due", "deferred_for_electrical_priority",
          "requested", "communication_failed", "decode_failed",
          "storage_failed", "acquired")
POLICIES = ("catalogue", "disabled", "every_cycle", "fixed_interval",
            "adaptive")
FALLBACK_LATENCY_S = 0.15
LATENCY_HISTORY = 10
LATENCY_WINDOW_S = 120.0
FAILURE_PENALTY_WINDOW_S = 30.0


@dataclass(frozen=True)
class OptionalMeasurement:
    name: str
    address: int
    count: int
    definition_id: str


STATE_MEASUREMENT = OptionalMeasurement(
    "state", 0x0404, 1, "inverter_operating_state")


class StateScheduler:
    """Per-device policy and runtime diagnostics; decisions are not persisted."""

    def __init__(self, device, catalogue, *, clock=time.monotonic):
        self.device = device
        self.catalogue = catalogue
        self.measurement = STATE_MEASUREMENT
        self.clock = clock
        self.policy = device.state_policy
        self.interval = device.state_interval_s
        self.margin = device.state_margin_s
        self.factor = device.state_latency_factor
        self.max_deferrals = device.state_max_deferrals
        if self.policy == "fixed_interval" and (self.interval is None
                                                or self.interval <= 0):
            raise ValueError("fixed_interval state policy requires a positive interval")
        self.last_attempt = None
        self.last_success_at = None
        self.last_failure_at = None
        self.last_failure_status = None
        self.consecutive_deferrals = 0
        self.latencies = deque(maxlen=LATENCY_HISTORY)
        self.recent_failure = False
        self.last_decision = {"policy": self.policy, "status": "disabled",
                              "request": False, "deferrals": 0}
        self.last_result = None
        self.enabled = self._is_enabled()
        if self.enabled and catalogue.at(self.measurement.address) is None:
            raise ValueError("State scheduling requires the documented 0x0404 definition")

    def _is_enabled(self):
        if self.policy == "disabled":
            return False
        if self.policy == "catalogue":
            return self.catalogue.id == "sofar_hyd_g3_v03"
        return True

    def _due(self, now):
        if not self.enabled:
            return False
        if self.policy in ("catalogue", "every_cycle", "adaptive"):
            return True
        if self.policy == "fixed_interval":
            return (self.last_attempt is None
                    or now - self.last_attempt >= self.interval)
        return False

    def _recent_latencies(self, now):
        """Bounded count and age window; old outliers cannot suppress forever."""
        return [latency for measured_at, latency in self.latencies
                if now - measured_at <= LATENCY_WINDOW_S]

    def _failure_penalty(self, now):
        """Bounded link penalty; local decode failures are not latency evidence."""
        if self.last_failure_at is None:
            return 0.0
        if now - self.last_failure_at > FAILURE_PENALTY_WINDOW_S:
            return 0.0
        if self.last_failure_status == "decode_failed":
            return 0.0
        recent = self._recent_latencies(now)
        latency = max(recent) if recent else FALLBACK_LATENCY_S
        return latency * self.factor

    def _estimate(self, now):
        recent = self._recent_latencies(now)
        latency = max(recent) if recent else FALLBACK_LATENCY_S
        return latency * self.factor + self.margin + self._failure_penalty(now)

    def decide(self, now, next_deadline, *, metadata_reserve=0.0):
        decision = {"policy": self.policy, "now": now,
                    "next_deadline": next_deadline,
                    "deferrals": self.consecutive_deferrals,
                    "state_age_s": (now - self.last_success_at
                                    if self.last_success_at is not None else None)}
        if not self.enabled:
            decision.update(status="disabled", request=False)
            self.last_decision = decision
            return decision
        if not self._due(now):
            decision.update(status="not_due", request=False)
            self.last_decision = decision
            return decision
        if self.policy in ("catalogue", "every_cycle"):
            decision.update(status="due", request=True)
            self.last_decision = decision
            return decision
        if self.policy == "fixed_interval":
            decision.update(status="due", request=True,
                            interval_s=self.interval)
            self.last_decision = decision
            return decision
        # Adaptive: require enough margin for a conservative latency estimate
        # plus a simultaneous metadata reservation. The prediction is not a
        # guarantee that the optional request completes before the deadline.
        remaining = (next_deadline - now) if next_deadline is not None else 0.0
        recent = self._recent_latencies(now)
        estimate = self._estimate(now)
        threshold_reached = self.consecutive_deferrals >= self.max_deferrals
        # The threshold is diagnostic only. It may stop reserving time for
        # metadata, but it never waives the conservative state-latency estimate
        # or the electrical deadline requirement.
        applied_reserve = 0.0 if threshold_reached else max(0.0, metadata_reserve)
        total_estimate = estimate + applied_reserve
        decision.update(
            remaining_s=remaining, estimate_s=total_estimate,
            latency_samples=len(recent), recent_failure=self.recent_failure,
            failure_penalty_s=self._failure_penalty(now),
            failure_penalty_expired=bool(
                self.last_failure_at is not None and
                now - self.last_failure_at > FAILURE_PENALTY_WINDOW_S),
            last_failure_status=self.last_failure_status,
            state_age_s=(now - self.last_success_at
                         if self.last_success_at is not None else None),
            deferral_threshold_reached=threshold_reached,
            metadata_reserve_s=max(0.0, metadata_reserve),
            metadata_reserve_applied_s=applied_reserve)
        if remaining > total_estimate:
            decision.update(status="due", request=True)
        else:
            self.consecutive_deferrals += 1
            decision.update(status="deferred_for_electrical_priority",
                            request=False, deferrals=self.consecutive_deferrals,
                            deferral_threshold_reached=(
                                self.consecutive_deferrals >= self.max_deferrals))
        self.last_decision = decision
        return decision

    def record_attempt(self, now):
        self.last_attempt = now
        self.consecutive_deferrals = 0
        self.last_decision = {**self.last_decision, "status": "requested"}

    def record_result(self, status, latency_ms=None):
        if status not in ("acquired", "communication_failed", "decode_failed",
                          "storage_failed"):
            raise ValueError("Invalid state acquisition status")
        self.last_result = {"status": status,
                            "latency_ms": latency_ms,
                            "at": self.clock()}
        now = self.clock()
        if status == "acquired":
            if latency_ms is not None:
                self.latencies.append((now, float(latency_ms) / 1000.0))
            self.last_success_at = now
            self.last_failure_at = None
            self.last_failure_status = None
            self.recent_failure = False
            self.consecutive_deferrals = 0
        else:
            self.last_failure_at = now
            self.last_failure_status = status
            self.recent_failure = True
