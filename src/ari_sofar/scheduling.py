"""Deadline-aware scheduling for explicitly reviewed optional measurements.

Operating state (0x0404/1) and the internal DC-bus candidate (0x06CC/1) are the
only supported optional measurements. The scheduler never displaces the
essential AC/PV/battery sequence and never creates evidence for a deferral.
"""
from collections import deque
from dataclasses import dataclass
import time

from .auxiliary import mask_self_bits_set, mask_supports

FALLBACK_LATENCY_S = 0.15
LATENCY_HISTORY = 10
LATENCY_WINDOW_S = 120.0
FAILURE_PENALTY_WINDOW_S = 30.0
MASK_ADDRESS = 0x06C0


@dataclass(frozen=True)
class OptionalMeasurement:
    name: str
    address: int
    count: int
    definition_id: str


STATE_MEASUREMENT = OptionalMeasurement(
    "state", 0x0404, 1, "inverter_operating_state")
DC_BUS_MEASUREMENT = OptionalMeasurement(
    "dc_bus_voltage", 0x06CC, 1, "dc_bus_voltage")


class OptionalScheduler:
    """Per-measurement policy, latency/freshness and runtime diagnostics."""

    requires_mask = False

    def __init__(self, device, catalogue, measurement, *, policy, interval,
                 margin, factor, max_deferrals, clock=time.monotonic):
        self.device = device
        self.catalogue = catalogue
        self.measurement = measurement
        self.clock = clock
        self.policy = policy
        self.interval = interval
        self.margin = margin
        self.factor = factor
        self.max_deferrals = max_deferrals
        if policy == "fixed_interval" and (interval is None or interval <= 0):
            raise ValueError("fixed_interval policy requires a positive interval")
        self.last_attempt = None
        self.last_success_at = None
        self.last_failure_at = None
        self.last_failure_status = None
        self.consecutive_deferrals = 0
        self.latencies = deque(maxlen=LATENCY_HISTORY)
        self.recent_failure = False
        self.mask_words = None
        self.mask_observed_at = None
        self.mask_status = "not_acquired"
        self.last_decision = {"policy": policy, "status": "disabled",
                              "request": False, "deferrals": 0}
        self.last_result = None
        self.enabled = self._is_enabled()
        if self.enabled and catalogue.at(measurement.address) is None:
            raise ValueError(
                f"{measurement.name} scheduling requires the documented "
                f"0x{measurement.address:04X} definition")

    def _is_enabled(self):
        return self.policy != "disabled"

    def set_mask(self, words, observed_at=None):
        self.mask_words = tuple(words)
        self.mask_observed_at = observed_at
        if len(self.mask_words) != 4:
            self.mask_status = "capability_unknown"
            return
        try:
            usable = mask_self_bits_set(self.mask_words, MASK_ADDRESS)
        except ValueError:
            usable = False
        if not usable:
            self.mask_status = "capability_unknown"
            return
        self.mask_status = ("supported" if self._mask_allows() else
                            "mask_declared_unsupported")

    def set_capability_unknown(self):
        self.mask_status = "capability_unknown"

    def invalidate_capability(self):
        self.mask_words = None
        self.mask_observed_at = None
        self.mask_status = "not_acquired"

    def _mask_allows(self):
        if self.mask_words is None or len(self.mask_words) != 4:
            return False
        try:
            if not mask_self_bits_set(self.mask_words, MASK_ADDRESS):
                return False
        except ValueError:
            return False
        return mask_supports(self.mask_words, MASK_ADDRESS,
                             self.measurement.address)

    def _due(self, now):
        if not self.enabled:
            return False
        if self.policy in ("catalogue", "every_cycle"):
            return True
        if self.policy == "adaptive":
            return (self.interval is None or self.last_attempt is None
                    or now - self.last_attempt >= self.interval)
        if self.policy == "fixed_interval":
            return (self.last_attempt is None
                    or now - self.last_attempt >= self.interval)
        return False

    def _recent_latencies(self, now):
        return [latency for measured_at, latency in self.latencies
                if now - measured_at <= LATENCY_WINDOW_S]

    def _failure_penalty(self, now):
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

    def _capability_decision(self):
        if not self.requires_mask:
            return None
        if self.mask_words is None:
            return "capability_unknown"
        return None if self._mask_allows() else "mask_declared_unsupported"

    def decide(self, now, next_deadline, *, metadata_reserve=0.0):
        decision = {"policy": self.policy, "now": now,
                    "next_deadline": next_deadline,
                    "deferrals": self.consecutive_deferrals,
                    "measurement": self.measurement.name,
                    "state_age_s": (now - self.last_success_at
                                    if self.last_success_at is not None else None)}
        if not self.enabled:
            decision.update(status="disabled", request=False)
            self.last_decision = decision
            return decision
        capability = self._capability_decision()
        if capability:
            decision.update(status=capability, request=False,
                            mask_status=self.mask_status)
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
        remaining = (next_deadline - now) if next_deadline is not None else 0.0
        recent = self._recent_latencies(now)
        estimate = self._estimate(now)
        threshold_reached = self.consecutive_deferrals >= self.max_deferrals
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
            deferral_threshold_reached=threshold_reached,
            metadata_reserve_s=max(0.0, metadata_reserve),
            metadata_reserve_applied_s=applied_reserve,
            mask_status=self.mask_status)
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

    def control_refresh_due(self, deadline_s, *, now=None):
        """Return True sufficiently ahead of a control freshness deadline.

        Uses the measurement's own latency estimate plus a 40% deadline safety
        margin (minimum 1.5 s) so refreshes complete before expiry rather than
        merely touching the threshold.
        """
        if not self.enabled:
            return False
        current = self.clock() if now is None else float(now)
        if self.last_success_at is None:
            return True
        deadline = float(deadline_s)
        if deadline <= 0:
            return True
        # Aim to complete by 40% of the freshness deadline, leaving a 60%
        # margin for scheduling/queue latency and production cadence.
        duration = max(0.25, self._estimate(current))
        start_age = max(0.25, deadline * 0.4 - duration)
        return (current - self.last_success_at) >= start_age

    def record_attempt(self, now):
        self.last_attempt = now
        self.consecutive_deferrals = 0
        self.last_decision = {**self.last_decision, "status": "requested"}

    def record_result(self, status, latency_ms=None):
        if status not in ("acquired", "communication_failed", "decode_failed",
                          "storage_failed"):
            raise ValueError("Invalid optional acquisition status")
        self.last_result = {"status": status, "latency_ms": latency_ms,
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


class StateScheduler(OptionalScheduler):
    def __init__(self, device, catalogue, *, clock=time.monotonic):
        super().__init__(
            device, catalogue, STATE_MEASUREMENT,
            policy=device.state_policy, interval=device.state_interval_s,
            margin=device.state_margin_s, factor=device.state_latency_factor,
            max_deferrals=device.state_max_deferrals, clock=clock)
        self.enabled = self._is_enabled()

    def _is_enabled(self):
        if self.policy == "disabled":
            return False
        if self.policy == "catalogue":
            return self.catalogue.id == "sofar_hyd_g3_v03"
        return True


class DcBusScheduler(OptionalScheduler):
    requires_mask = True

    def __init__(self, device, catalogue, *, clock=time.monotonic):
        super().__init__(
            device, catalogue, DC_BUS_MEASUREMENT,
            policy=device.dc_bus_policy, interval=device.dc_bus_interval_s,
            margin=device.dc_bus_margin_s,
            factor=device.dc_bus_latency_factor,
            max_deferrals=device.dc_bus_max_deferrals, clock=clock)
