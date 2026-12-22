#!/usr/bin/env python3
"""Offline adaptive EMS controller design and replay simulator (research only).

This module is a deterministic, standard-library research model.  It never
opens a transport, device, gateway, service or production database and never
transmits a command.  It is deliberately NOT integrated into the Viewer or any
runtime control path.

Evidence boundary
-----------------
Only SOFAR-reported measurements and reviewed/reviewed manual commands already
investigated in this repository are modelled:
  * Passive mode 3 plus the six-word 0x1187 schedule (Gdes/Blo/Bup);
  * measured SOFAR battery/inverter/PCC/PV/load/SOC/temperature registers;
  * observed zero-PV ARI triggered Blo tracking and Labor Passive Blo=50;
  * prior no-physical-control design constraints.

The controller is a supervisory layer around the inverter's internal Passive
loop.  It designs setpoints and safety decisions offline; it does not perform
automatic physical experiments.  Plant profiles used for closed-loop scenario
simulation are synthetic surrogates parameterised from SOFAR-reported data
(with explicit labels), not independent calibrated physical models.  No
Emonio or other external meter data is used.

Architecture summary
--------------------
1. Safety/interlock layer: stale/missing telemetry, faults, BMS permission,
   SOC/voltage/current/temperature and manual ownership take precedence over
   every optimisation objective.  Decisions are fail-safe proposals only.
2. Measurement/observer layer: explicit sign/unit conversion, freshness,
   quantisation/deadband and history/state classification (Self-use,
   pre-trigger low branch, post-trigger Blo tracking, transition, unknown).
3. Policy layer: Pareto-aware constrained optimisation.  Under zero PV and a
   capacitive LOAD, supported SOFAR authority is coupled (Blo moves battery,
   inverter AC and reported PCC together; Gdes has no measured zero-PV
   post-trigger active authority; Bup was not binding in tested states).  The
   model therefore exposes the charge-vs-grid-import trade-off instead of
   pretending an independent two-axis solution exists.
4. Actuation adapter (offline): emits reviewed schedule/mode proposals with
   change-only writes, deadband/hysteresis, minimum dwell, slew limit, write
   budget and no automatic retries.  A real deployment would require separate
   authorization, single-owner arbitration, a controller-side lease/watchdog
   and independent electrical protection; stored Passive timeout 0/0 is
   disabled and cannot be relied on.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field, asdict
import json
import math
import random
import statistics
from typing import Any, Iterable

CONTRACT = "adaptive_ems_offline_model_v1"


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def quantize(value: float, step: float = 10.0) -> float:
    return round(value / step) * step


@dataclass(frozen=True)
class Limits:
    """Conservative design/configuration envelope, not a device claim."""
    max_charge_w: float = 300.0
    min_soc_pct: float = 20.0
    max_soc_pct: float = 90.0
    max_battery_temp_c: float = 45.0
    min_battery_voltage_v: float | None = None
    max_battery_voltage_v: float | None = None
    max_charge_current_a: float | None = None
    # Operational policy: maximum predicted/accepted SOFAR-reported grid import.
    import_budget_w: float = 100.0
    charge_deadband_w: float = 15.0
    import_deadband_w: float = 20.0
    grid_quantization_w: float = 10.0
    measurement_uncertainty_w: float = 20.0
    max_step_w: float = 50.0
    min_dwell_s: float = 60.0
    max_writes_per_hour: int = 6
    telemetry_max_age_s: float = 5.0
    comm_loss_fallback_s: float = 60.0
    low_branch_settle_s: float = 20.0
    tracking_settle_s: float = 8.0
    low_branch_cap_w: float = 35.0
    tracking_tolerance_w: float = 35.0
    policy_filter_samples: int = 5
    decision_hysteresis_w: float = 30.0


@dataclass(frozen=True)
class Measurement:
    timestamp_s: float
    battery_power_w: float | None = None
    battery_voltage_v: float | None = None
    battery_current_a: float | None = None
    battery_soc_pct: float | None = None
    battery_temperature_c: float | None = None
    inverter_active_power_w: float | None = None
    pcc_raw_active_power_w: float | None = None
    load_power_w: float | None = None
    pv_power_w: float | None = None
    dc_bus_voltage_v: float | None = None
    operating_state: int | None = None
    mode: int | None = None
    gdes_w: float | None = None
    blo_w: float | None = None
    bup_w: float | None = None
    fault_active: bool = False
    bms_protection_active: bool = False
    bms_charge_permission: bool | None = True
    bms_charge_current_limit_a: float | None = None
    stale_s: float = 0.0
    communication_ok: bool = True

    @property
    def grid_import_w(self) -> float | None:
        if self.pcc_raw_active_power_w is None:
            return None
        # SOFAR raw PCC: positive = export, negative = import in reviewed
        # catalogue/decoder convention; normalize once here.
        return -self.pcc_raw_active_power_w


@dataclass(frozen=True)
class CommandState:
    mode: int = 0
    gdes_w: float = 0.0
    blo_w: float = 0.0
    bup_w: float = 400.0
    commanded_at_s: float | None = None
    last_verified: bool = True


@dataclass
class Decision:
    timestamp_s: float
    action: str
    reason: str
    proposed_mode: int | None = None
    proposed_gdes_w: float | None = None
    proposed_blo_w: float | None = None
    proposed_bup_w: float | None = None
    state_class: str = "unknown"
    measured_battery_w: float | None = None
    measured_import_w: float | None = None
    predicted_import_w: float | None = None
    target_charge_w: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        return asdict(self)


class Observer:
    """Freshness, safety qualification and Passive branch classification."""

    def __init__(self, limits: Limits):
        self.limits = limits
        self.last_valid: Measurement | None = None
        self.stale_since: float | None = None
        self.valid_since_command_s: float | None = None
        self.last_command_key: tuple[Any, ...] | None = None
        self.last_tracking_seen = False

    def _quality_problems(self, m: Measurement) -> list[str]:
        problems: list[str] = []
        if not m.communication_ok:
            problems.append("communication_unavailable")
        if m.stale_s > self.limits.telemetry_max_age_s:
            problems.append("telemetry_stale")
        if m.fault_active:
            problems.append("fault_active")
        if m.bms_protection_active:
            problems.append("bms_protection_active")
        if m.bms_charge_permission is False:
            problems.append("bms_charge_permission_denied")
        if (m.bms_charge_permission is None and
                m.bms_charge_current_limit_a is None):
            problems.append("bms_charge_permission_unknown")
        if m.battery_soc_pct is None:
            problems.append("battery_soc_missing")
        elif m.battery_soc_pct >= self.limits.max_soc_pct:
            problems.append("battery_soc_at_or_above_max")
        elif m.battery_soc_pct < self.limits.min_soc_pct:
            # Below reserve is not itself a charging fault: charging is allowed
            # to recover the reserve, but discharge is forbidden by policy.
            pass
        if m.battery_temperature_c is None:
            problems.append("battery_temperature_missing")
        elif m.battery_temperature_c >= self.limits.max_battery_temp_c:
            problems.append("battery_temperature_high")
        if m.battery_voltage_v is None:
            problems.append("battery_voltage_missing")
        elif self.limits.min_battery_voltage_v is not None and \
                m.battery_voltage_v < self.limits.min_battery_voltage_v:
            problems.append("battery_voltage_low")
        elif self.limits.max_battery_voltage_v is not None and \
                m.battery_voltage_v > self.limits.max_battery_voltage_v:
            problems.append("battery_voltage_high")
        if m.battery_power_w is None:
            problems.append("battery_power_missing")
        if m.pcc_raw_active_power_w is None:
            problems.append("pcc_power_missing")
        if m.pv_power_w is None:
            problems.append("pv_power_missing")
        return problems

    def classify(self, m: Measurement, command: CommandState) -> tuple[str, list[str]]:
        problems = self._quality_problems(m)
        if problems:
            return "unsafe_or_stale", problems
        key = (m.mode, m.gdes_w, m.blo_w, m.bup_w)
        if key != self.last_command_key:
            self.last_command_key = key
            self.valid_since_command_s = m.timestamp_s
        since = (self.valid_since_command_s if self.valid_since_command_s is not None
                 else m.timestamp_s)
        age = m.timestamp_s - since
        if m.mode == 0:
            self.last_tracking_seen = False
            return "self_use", []
        if m.mode != 3:
            return "non_passive_mode", []
        if command.blo_w is None or m.blo_w is None:
            return "passive_schedule_missing", []
        blo = float(m.blo_w)
        bat = float(m.battery_power_w)
        pv = float(m.pv_power_w or 0.0)
        if blo >= 60.0:
            if abs(bat - blo) <= self.limits.tracking_tolerance_w and age >= self.limits.tracking_settle_s:
                self.last_tracking_seen = True
                return "passive_tracking", []
            if bat <= self.limits.low_branch_cap_w and \
                    bat < blo - self.limits.tracking_tolerance_w and \
                    age >= self.limits.low_branch_settle_s:
                return "passive_low_branch", []
        elif blo >= 0.0:
            if self.last_tracking_seen and age >= self.limits.tracking_settle_s:
                return "passive_tracking", []
            if age >= self.limits.low_branch_settle_s:
                if blo <= 10.0 and abs(bat) <= 20.0:
                    return "passive_tracking" if self.last_tracking_seen else "passive_low_branch", []
                if abs(bat - blo) <= self.limits.tracking_tolerance_w:
                    self.last_tracking_seen = True
                    return "passive_tracking", []
                return "passive_low_branch", []
        elif blo < 0.0:
            if age >= self.limits.tracking_settle_s and bat <= min(-20.0, blo + 80.0):
                self.last_tracking_seen = True
                return "passive_tracking", []
            return "passive_transition", []
        if pv > 0.5:
            return "passive_pv_supported_unmodelled", []
        return "passive_transition", []


class AdaptiveEMSController:
    """Offline supervisory controller; emits proposals, never writes."""

    def __init__(self, limits: Limits | None = None, *,
                 allow_commissioning_activation: bool = False):
        self.limits = limits or Limits()
        self.observer = Observer(self.limits)
        self.command = CommandState()
        self.allow_commissioning_activation = allow_commissioning_activation
        self._activation_probe_used = False
        self._write_times: deque[float] = deque()
        self._dwell_blocked_until: float | None = None
        self._stale_since: float | None = None
        self._fault_latched = False
        self._fault_reason: str | None = None
        self._last_safe_proposed = False
        # Bounded online estimate of d(SOFAR import)/d(Blo), initialised
        # conservatively at 1.0 from recorded zero-PV ARI tracking (0.99) and
        # unit-coupled energy intuition.  Updated only after verified settled
        # transitions; clamped to [0, 1.5].
        self.import_slope = 1.0
        self._pending_slope_anchor: tuple[float, float, float] | None = None
        self._last_step_time: float | None = None
        self._battery_history: deque[float] = deque(maxlen=self.limits.policy_filter_samples)
        self._import_history: deque[float] = deque(maxlen=self.limits.policy_filter_samples)

    def note_manual_override(self) -> None:
        pass

    def reset_fault_latch(self, operator_confirmed: bool) -> None:
        if operator_confirmed:
            self._fault_latched = False
            self._fault_reason = None

    def _writes_in_last_hour(self, now_s: float) -> int:
        cutoff = now_s - 3600.0
        while self._write_times and self._write_times[0] < cutoff:
            self._write_times.popleft()
        return len(self._write_times)

    def _can_write(self, now_s: float) -> tuple[bool, str]:
        if self._writes_in_last_hour(now_s) >= self.limits.max_writes_per_hour:
            return False, "write_endurance_budget_exhausted"
        if self._dwell_blocked_until is not None and now_s < self._dwell_blocked_until:
            return False, "minimum_dwell_active"
        return True, "ok"

    def _register_write(self, now_s: float) -> None:
        self._write_times.append(now_s)
        self._dwell_blocked_until = now_s + self.limits.min_dwell_s

    def _predicted_import(self, candidate_blo: float,
                          measured_import: float | None,
                          current_blo: float) -> float | None:
        if measured_import is None:
            return None
        delta = candidate_blo - current_blo
        return max(0.0, measured_import + self.import_slope * delta)

    def _choose_target_charge(self, measured_battery: float,
                              measured_import: float | None,
                              current_blo: float) -> tuple[float, float | None, str]:
        """Choose max charge within import budget; expose infeasibility."""
        budget = self.limits.import_budget_w
        max_charge = min(self.limits.max_charge_w, 400.0)
        # Conservative uncertainty margin: require predicted import not exceed
        # budget unless the budget itself is below measurement resolution, in
        # which case hold the zero-charge end of the feasible set.
        margin = min(self.limits.measurement_uncertainty_w,
                     max(0.0, budget * 0.25))
        allowed = budget - margin
        if measured_import is None:
            return 0.0, None, "grid_import_unavailable_conservative_zero"
        feasible: list[tuple[float, float]] = []
        candidate = 0.0
        while candidate <= max_charge + 1e-9:
            predicted = self._predicted_import(candidate, measured_import, current_blo)
            if predicted is not None and predicted <= allowed + 1e-6:
                feasible.append((candidate, predicted))
            candidate += 1.0
        if not feasible:
            return 0.0, self._predicted_import(0.0, measured_import, current_blo), \
                "no_charge_feasible_within_import_budget"
        # Prefer the highest charge; tie-break lower predicted import.
        target, pred = max(feasible, key=lambda item: (item[0], -item[1]))
        reason = ("max_charge_within_import_budget" if target > 0.0
                  else "zero_charge_is_only_feasible_point")
        if target == 0.0 and max_charge > 0.0:
            reason = "positive_charge_infeasible_within_import_budget"
        return target, pred, reason

    def step(self, measurement: Measurement, *, manual_override: bool = False) -> Decision:
        state_class, problems = self.observer.classify(measurement, self.command)
        measured_battery = measurement.battery_power_w
        measured_import = measurement.grid_import_w

        if manual_override:
            return Decision(
                timestamp_s=measurement.timestamp_s, action="YIELD_MANUAL",
                reason="operator_manual_override_active", state_class=state_class,
                measured_battery_w=measured_battery,
                measured_import_w=measured_import,
                detail={"controller_writes_forbidden": True})

        if self._fault_latched:
            return Decision(
                timestamp_s=measurement.timestamp_s, action="LOCKOUT_HOLD",
                reason=self._fault_reason or "safety_lockout", state_class=state_class,
                measured_battery_w=measured_battery,
                measured_import_w=measured_import)

        if problems:
            now = measurement.timestamp_s
            if self._stale_since is None:
                self._stale_since = now
            # Immediate fault/BMS violations are never delayed by a lease.
            immediate = [p for p in problems if p not in (
                "telemetry_stale", "communication_unavailable")]
            stale_duration = now - self._stale_since
            if immediate or stale_duration >= self.limits.comm_loss_fallback_s:
                reason = immediate[0] if immediate else "communication_loss_timeout"
                self._fault_latched = True
                self._fault_reason = reason
                return Decision(
                    timestamp_s=now, action="REQUEST_SAFE_FALLBACK",
                    reason=reason, state_class=state_class,
                    measured_battery_w=measured_battery,
                    measured_import_w=measured_import,
                    proposed_mode=0, proposed_blo_w=0.0, proposed_bup_w=0.0,
                    detail={"problems": problems, "stale_duration_s": stale_duration,
                            "note": ("Stored Passive timeout 0/0 is disabled; "
                                     "controller/operator restoration and "
                                     "independent electrical protection are "
                                     "required. No automatic physical action.")})
            return Decision(
                timestamp_s=now, action="HOLD_DEGRADED",
                reason="telemetry_stale_or_communication_unavailable",
                state_class=state_class, measured_battery_w=measured_battery,
                measured_import_w=measured_import,
                detail={"problems": problems, "stale_duration_s": stale_duration})
        self._stale_since = None

        # Active-mode management: without Passive mode the schedule is inert.
        if measurement.mode != 3:
            if measurement.mode == 0 and self.command.mode == 0 and \
                    self.command.blo_w == 0 and not self._activation_probe_used:
                can_write, why = self._can_write(measurement.timestamp_s)
                if can_write:
                    self._register_write(measurement.timestamp_s)
                    self.command = CommandState(
                        mode=3, gdes_w=0.0, blo_w=0.0, bup_w=400.0,
                        commanded_at_s=measurement.timestamp_s)
                    return Decision(
                        timestamp_s=measurement.timestamp_s,
                        action="PROPOSE_MODE_PASSIVE", reason="enable_authorized_passive_control",
                        proposed_mode=3, state_class=state_class,
                        measured_battery_w=measured_battery,
                        measured_import_w=measured_import,
                        detail={"gdes_w": 0.0, "blo_w": 0.0, "bup_w": 400.0,
                                "requires_operator_authorization": True})
                return Decision(measurement.timestamp_s, "HOLD", why,
                                state_class=state_class,
                                measured_battery_w=measured_battery,
                                measured_import_w=measured_import)
            return Decision(
                timestamp_s=measurement.timestamp_s, action="HOLD",
                reason="awaiting_passive_mode_or_commissioning",
                state_class=state_class, measured_battery_w=measured_battery,
                measured_import_w=measured_import)

        if state_class == "passive_low_branch":
            if (measured_battery is not None and measured_battery > self.limits.low_branch_cap_w):
                return Decision(measurement.timestamp_s, "HOLD",
                                "low_branch_unexpected_charge",
                                state_class=state_class,
                                measured_battery_w=measured_battery,
                                measured_import_w=measured_import)
            if self.allow_commissioning_activation and not self._activation_probe_used:
                # Explicit operator-enabled commissioning probe only; never
                # automatic in Viewer.  It is bounded by configured limits and
                # is not retried.
                probe_blo = min(max(300.0, float(self.command.blo_w or 0.0)),
                                min(400.0, self.limits.max_charge_w))
                can_write, why = self._can_write(measurement.timestamp_s)
                if can_write:
                    self._activation_probe_used = True
                    self._register_write(measurement.timestamp_s)
                    self._pending_slope_anchor = (
                        measurement.timestamp_s,
                        float(self.command.blo_w or 0.0),
                        measured_import if measured_import is not None else 0.0)
                    self.command = CommandState(
                        mode=3, gdes_w=0.0, blo_w=probe_blo, bup_w=400.0,
                        commanded_at_s=measurement.timestamp_s)
                    return Decision(
                        timestamp_s=measurement.timestamp_s,
                        action="COMMISSIONING_TRIGGER_PROBE",
                        reason="explicit_bounded_activation_probe",
                        proposed_mode=3, proposed_gdes_w=0.0,
                        proposed_blo_w=probe_blo, proposed_bup_w=400.0,
                        state_class=state_class,
                        measured_battery_w=measured_battery,
                        measured_import_w=measured_import,
                        detail={"one_shot": True, "operator_authorized": True})
                return Decision(measurement.timestamp_s, "HOLD", why,
                                state_class=state_class,
                                measured_battery_w=measured_battery,
                                measured_import_w=measured_import)
            return Decision(
                timestamp_s=measurement.timestamp_s, action="HOLD_LOW_BRANCH",
                reason="state_dependent_authority_unconfirmed_no_repeated_probe",
                state_class=state_class, measured_battery_w=measured_battery,
                measured_import_w=measured_import,
                detail={"note": ("Observed pre-trigger ARI branch charges only "
                                 "~0-25 W independently of Blo/Gdes; Blo write "
                                 "does not guarantee tracking. No automatic "
                                 "repeat/probe is performed.")})

        if state_class != "passive_tracking":
            return Decision(
                timestamp_s=measurement.timestamp_s, action="HOLD",
                reason=f"state_not_tracking:{state_class}", state_class=state_class,
                measured_battery_w=measured_battery,
                measured_import_w=measured_import)

        # Update bounded local import slope from a settled verified action.
        if self._last_step_time is not None and \
                measurement.timestamp_s - self._last_step_time >= self.limits.tracking_settle_s and \
                self._pending_slope_anchor is not None and measured_import is not None:
            anchor_t, anchor_blo, anchor_import = self._pending_slope_anchor
            current_blo = float(measurement.blo_w or self.command.blo_w or 0.0)
            delta_blo = current_blo - anchor_blo
            if abs(delta_blo) >= self.limits.grid_quantization_w and \
                    measurement.timestamp_s - anchor_t >= self.limits.tracking_settle_s:
                observed_slope = (measured_import - anchor_import) / delta_blo
                if math.isfinite(observed_slope):
                    self.import_slope = clamp(
                        0.7 * self.import_slope + 0.3 * observed_slope, 0.0, 1.5)
                self._pending_slope_anchor = None

        current_blo = float(measurement.blo_w if measurement.blo_w is not None
                            else self.command.blo_w)
        assert measured_battery is not None and measured_import is not None
        self._battery_history.append(measured_battery)
        self._import_history.append(measured_import)
        smooth_battery = statistics.fmean(self._battery_history)
        smooth_import = statistics.fmean(self._import_history)
        target, predicted, reason = self._choose_target_charge(
            smooth_battery, smooth_import, current_blo)
        target = quantize(target, self.limits.grid_quantization_w)
        target = clamp(target, 0.0, min(self.limits.max_charge_w, 400.0))

        # Deadband/hysteresis and minimum step prevent chatter.
        delta_needed = target - current_blo
        if abs(delta_needed) < max(self.limits.charge_deadband_w,
                                   self.limits.decision_hysteresis_w,
                                   self.limits.grid_quantization_w) or \
                abs(delta_needed) < self.limits.import_deadband_w * 0.5:
            return Decision(
                timestamp_s=measurement.timestamp_s, action="HOLD",
                reason="within_deadband", state_class=state_class,
                measured_battery_w=measured_battery,
                measured_import_w=measured_import,
                predicted_import_w=self._predicted_import(target, smooth_import, current_blo),
                target_charge_w=target,
                detail={"delta_w": delta_needed, "policy_reason": reason})

        step = clamp(delta_needed, -self.limits.max_step_w, self.limits.max_step_w)
        new_blo = clamp(current_blo + step, 0.0, min(self.limits.max_charge_w, 400.0))
        new_blo = clamp(quantize(new_blo, self.limits.grid_quantization_w),
                        0.0, min(self.limits.max_charge_w, 400.0))
        # Never increase charge while predicted import is over budget margin.
        margin = min(self.limits.measurement_uncertainty_w,
                     max(0.0, self.limits.import_budget_w * 0.25))
        pred_new = self._predicted_import(new_blo, smooth_import, current_blo)
        if new_blo > current_blo and pred_new is not None and \
                pred_new > self.limits.import_budget_w - margin + 1e-6:
            # reduce to feasible boundary instead of overshooting
            feasible_hi = current_blo
            lo, hi = current_blo, new_blo
            for _ in range(24):
                mid = (lo + hi) / 2.0
                pm = self._predicted_import(mid, smooth_import, current_blo)
                if pm is not None and pm <= self.limits.import_budget_w - margin:
                    lo = mid
                else:
                    hi = mid
            new_blo = max(0.0, math.floor(lo / self.limits.grid_quantization_w) *
                         self.limits.grid_quantization_w)
            new_blo = quantize(new_blo, self.limits.grid_quantization_w)
        if abs(new_blo - current_blo) < self.limits.grid_quantization_w:
            return Decision(
                timestamp_s=measurement.timestamp_s, action="HOLD",
                reason="grid_quantization_limit", state_class=state_class,
                measured_battery_w=measured_battery,
                measured_import_w=measured_import,
                predicted_import_w=pred_new, target_charge_w=target)

        can_write, why = self._can_write(measurement.timestamp_s)
        if not can_write:
            return Decision(
                timestamp_s=measurement.timestamp_s, action="HOLD", reason=why,
                state_class=state_class, measured_battery_w=measured_battery,
                measured_import_w=measured_import,
                predicted_import_w=pred_new, target_charge_w=target)

        self._register_write(measurement.timestamp_s)
        self._pending_slope_anchor = (
            measurement.timestamp_s, current_blo, smooth_import)
        self._last_step_time = measurement.timestamp_s
        self.command = CommandState(
            mode=3, gdes_w=0.0, blo_w=new_blo, bup_w=400.0,
            commanded_at_s=measurement.timestamp_s)
        return Decision(
            timestamp_s=measurement.timestamp_s, action="PROPOSE_SCHEDULE",
            reason=reason, proposed_mode=3, proposed_gdes_w=0.0,
            proposed_blo_w=new_blo, proposed_bup_w=400.0,
            state_class=state_class, measured_battery_w=measured_battery,
            measured_import_w=measured_import, predicted_import_w=pred_new,
            target_charge_w=target,
            detail={"previous_blo_w": current_blo,
                    "step_w": new_blo - current_blo,
                    "import_slope_est": self.import_slope,
                    "requires_operator_authorization": True})

    def apply_verified_command(self, *, mode: int, gdes_w: float,
                               blo_w: float, bup_w: float, timestamp_s: float) -> None:
        """Re-sync companion state after an externally verified command."""
        self.command = CommandState(mode=mode, gdes_w=gdes_w, blo_w=blo_w,
                                    bup_w=bup_w, commanded_at_s=timestamp_s)


# --------------------------- offline plant models ---------------------------

@dataclass
class PlantProfile:
    name: str
    label: str
    baseline_import_w: float = 0.0
    import_slope: float = 1.0
    battery_slope: float = 1.0
    battery_offset_w: float = 0.0
    low_branch_charge_w: float = 15.0
    low_branch_import_w: float = 58.0
    trigger_blo_w: float | None = None
    noise_w: float = 0.0
    quantization_w: float = 10.0
    load_w: float = 240.0
    source_basis: str = "synthetic surrogate"


ARI_PROFILE = PlantProfile(
    name="ari_triggered_zero_pv",
    label="ARI-like triggered zero-PV Passive surrogate",
    baseline_import_w=52.1,
    import_slope=0.9975,
    battery_slope=1.0,
    battery_offset_w=0.0,
    low_branch_charge_w=15.0,
    low_branch_import_w=58.0,
    source_basis=(
        "SOFAR-reported 2026-12-22 ARI post-trigger intervals "
        "(battery≈Blo slope 0.9996; import≈52.1+0.9975*Blo); synthetic "
        "surrogate, not calibrated physical meter."))

LABOR_PROFILE = PlantProfile(
    name="labor_observed_50w",
    label="Labor-like zero-PV Passive surrogate anchored at observed Blo=50",
    baseline_import_w=-50.0,
    import_slope=1.0,
    battery_slope=1.0,
    battery_offset_w=0.0,
    low_branch_charge_w=45.0,
    low_branch_import_w=0.0,
    source_basis=(
        "SOFAR-reported 2026-12-22 Labor Passive Blo=50/Gdes0/400 "
        "(battery≈46 W reported, ~0.12 A, inverter −30 W, raw PCC≈0 W). "
        "The synthetic profile is anchored to import=0 at Blo=50 and uses "
        "unit slope above 50 W; only the Blo=50 point is observed, so this "
        "extension is illustrative, not a physical calibration."))


class SurrogatePlant:
    """Deterministic synthetic plant for offline replay scenarios."""

    def __init__(self, profile: PlantProfile, *, seed: int = 7,
                 start_triggered: bool = True):
        self.profile = profile
        self.rng = random.Random(seed)
        self.triggered = start_triggered
        self.mode = 0
        self.gdes_w = 0.0
        self.blo_w = 0.0
        self.bup_w = 400.0
        self.pending: tuple[float, tuple[int, float, float, float]] | None = None
        self.load_w = profile.load_w
        self.soc = 60.0
        self.temp_c = 23.0
        self.fault_active = False
        self.bms_protection = False
        self.bms_permission = True
        self.comm_ok = True
        self.custom_charge_w: float | None = None
        self.custom_import_w: float | None = None

    def command(self, decision: Decision) -> None:
        if decision.action in ("PROPOSE_MODE_PASSIVE", "PROPOSE_SCHEDULE",
                               "COMMISSIONING_TRIGGER_PROBE"):
            mode = decision.proposed_mode if decision.proposed_mode is not None else 3
            gdes = decision.proposed_gdes_w if decision.proposed_gdes_w is not None else 0.0
            blo = decision.proposed_blo_w if decision.proposed_blo_w is not None else self.blo_w
            bup = decision.proposed_bup_w if decision.proposed_bup_w is not None else self.bup_w
            self.pending = (decision.timestamp_s + 2.0, (mode, gdes, blo, bup))
        elif decision.action == "REQUEST_SAFE_FALLBACK":
            self.pending = (decision.timestamp_s + 2.0, (0, 0.0, 0.0, 0.0))

    def _apply_pending(self, now_s: float) -> None:
        if self.pending and now_s >= self.pending[0]:
            mode, gdes, blo, bup = self.pending[1]
            if mode != self.mode and self.mode == 3 and mode == 0:
                self.triggered = False
            elif mode == 3 and self.mode != 3:
                # A fresh Passive entry on the observed ARI device started in
                # the history-gated low branch until a high-Blo trigger.
                self.triggered = self.profile.trigger_blo_w is None
            self.mode, self.gdes_w, self.blo_w, self.bup_w = mode, gdes, blo, bup
            self.pending = None

    def measure(self, now_s: float, *, stale_s: float = 0.0) -> Measurement:
        self._apply_pending(now_s)
        p = self.profile
        if self.mode != 3:
            battery = quantize(0.0, p.quantization_w)
            import_w = quantize(152.0 if p.name.startswith("ari") else 0.0,
                                p.quantization_w)
        elif self.triggered:
            target = clamp(self.blo_w, 0.0, self.bup_w)
            battery = p.battery_offset_w + p.battery_slope * target
            import_w = max(0.0, p.baseline_import_w + p.import_slope * target)
        else:
            battery = p.low_branch_charge_w
            import_w = p.low_branch_import_w
            if p.trigger_blo_w is not None and self.blo_w >= p.trigger_blo_w:
                self.triggered = True
                target = clamp(self.blo_w, 0.0, self.bup_w)
                battery = p.battery_offset_w + p.battery_slope * target
                import_w = max(0.0, p.baseline_import_w + p.import_slope * target)
        if self.custom_charge_w is not None:
            battery = self.custom_charge_w
        if self.custom_import_w is not None:
            import_w = self.custom_import_w
        noise = 0.0
        if p.noise_w:
            noise = self.rng.uniform(-p.noise_w, p.noise_w)
        battery = quantize(battery + noise, p.quantization_w)
        import_w = quantize(max(0.0, import_w + noise), p.quantization_w)
        return Measurement(
            timestamp_s=now_s,
            battery_power_w=battery,
            battery_voltage_v=400.0,
            battery_current_a=round(battery / 400.0, 3),
            battery_soc_pct=self.soc,
            battery_temperature_c=self.temp_c,
            inverter_active_power_w=quantize(-0.99 * battery, p.quantization_w),
            pcc_raw_active_power_w=-import_w,
            load_power_w=self.load_w,
            pv_power_w=0.0,
            dc_bus_voltage_v=680.0,
            operating_state=2,
            mode=self.mode,
            gdes_w=self.gdes_w,
            blo_w=self.blo_w,
            bup_w=self.bup_w,
            fault_active=self.fault_active,
            bms_protection_active=self.bms_protection,
            bms_charge_permission=self.bms_permission,
            bms_charge_current_limit_a=1.33 if self.bms_permission else 0.0,
            stale_s=stale_s,
            communication_ok=self.comm_ok)


@dataclass
class SimulationResult:
    scenario: str
    profile: str
    budget_w: float
    duration_s: float
    steps: int
    final_mode: int
    final_blo_w: float
    actions: list[dict[str, Any]]
    action_counts: dict[str, int]
    reason_counts: dict[str, int]
    writes: int
    sustained_charge_w: float
    mean_import_w: float
    max_import_w: float
    mean_battery_charge_w: float
    charge_cycles: int
    over_budget_cycles: int
    final_state: str
    notes: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        data["actions_tail"] = self.actions[-12:]
        data["actions_count"] = len(self.actions)
        data.pop("actions", None)
        return data


def simulate_scenario(name: str, profile: PlantProfile, *,
                      budget_w: float, duration_s: float = 600.0,
                      dt_s: float = 1.0, limits_kwargs: dict[str, Any] | None = None,
                      allow_activation: bool = False,
                      start_triggered: bool = True,
                      event_at_s: dict[float, str] | None = None,
                      seed: int = 7) -> SimulationResult:
    kwargs = dict(limits_kwargs or {})
    kwargs.setdefault("import_budget_w", budget_w)
    limits = Limits(**kwargs)
    controller = AdaptiveEMSController(
        limits, allow_commissioning_activation=allow_activation)
    plant = SurrogatePlant(profile, seed=seed, start_triggered=start_triggered)
    # Companion state starts in Passive tracking at blo=0 after an external
    # commissioning step; scenario time zero is the supervisory loop start.
    if start_triggered:
        plant.mode = 3
        plant.blo_w = 0.0
        plant.bup_w = 400.0
        controller.apply_verified_command(mode=3, gdes_w=0.0, blo_w=0.0,
                                          bup_w=400.0, timestamp_s=0.0)
        controller.observer.last_tracking_seen = True
        controller.observer.valid_since_command_s = -limits.tracking_settle_s
    actions: list[dict[str, Any]] = []
    action_counts: dict[str, int] = {}
    reason_counts: dict[str, int] = {}
    last_logged: tuple[Any, ...] | None = None
    measurements: list[Measurement] = []
    stale_s = 0.0
    events = event_at_s or {}
    fired: set[float] = set()
    step_count = max(1, int(duration_s / dt_s) + 1)
    for index in range(step_count):
        now = index * dt_s
        for event_time, event_name in list(events.items()):
            if event_time <= now and event_time not in fired:
                fired.add(event_time)
                if event_name == "fault":
                    plant.fault_active = True
                elif event_name == "bms_protection":
                    plant.bms_protection = True
                elif event_name == "bms_permission_denied":
                    plant.bms_permission = False
                elif event_name == "high_soc":
                    plant.soc = limits.max_soc_pct
                elif event_name == "high_temperature":
                    plant.temp_c = limits.max_battery_temp_c + 1.0
                elif event_name == "comm_loss":
                    plant.comm_ok = False
                elif event_name == "stale_telemetry":
                    stale_s = limits.telemetry_max_age_s + 1.0
        manual = "manual" in events.values() and now >= min(
            t for t, n in events.items() if n == "manual")
        measurement = plant.measure(now, stale_s=stale_s)
        measurements.append(measurement)
        decision = controller.step(measurement, manual_override=manual)
        action_counts[decision.action] = action_counts.get(decision.action, 0) + 1
        reason_counts[decision.reason] = reason_counts.get(decision.reason, 0) + 1
        signature = (decision.action, decision.reason,
                     decision.proposed_mode, decision.proposed_blo_w,
                     decision.state_class)
        if signature != last_logged and decision.action not in ("HOLD",):
            actions.append(decision.public())
            last_logged = signature
        plant.command(decision)
    # Post-run metrics (exclude first 30 s warm-up).
    tail = [m for m in measurements if m.timestamp_s >= 30.0]
    if not tail:
        tail = measurements
    imports = [m.grid_import_w for m in tail if m.grid_import_w is not None]
    batteries = [m.battery_power_w for m in tail if m.battery_power_w is not None]
    charges = [b for b in batteries if b is not None and b > 0.0]
    over = sum(1 for value in imports if value > budget_w + limits.grid_quantization_w)
    writes = sum(1 for a in actions if a["action"] in (
        "PROPOSE_MODE_PASSIVE", "PROPOSE_SCHEDULE",
        "COMMISSIONING_TRIGGER_PROBE", "REQUEST_SAFE_FALLBACK"))
    final_state = controller.observer.classify(measurements[-1], controller.command)[0]
    return SimulationResult(
        scenario=name, profile=profile.name, budget_w=budget_w,
        duration_s=duration_s, steps=len(measurements),
        final_mode=plant.mode, final_blo_w=plant.blo_w,
        actions=actions, action_counts=action_counts,
        reason_counts=reason_counts, writes=writes,
        sustained_charge_w=round(statistics.fmean(charges), 3) if charges else 0.0,
        mean_import_w=round(statistics.fmean(imports), 3) if imports else 0.0,
        max_import_w=round(max(imports), 3) if imports else 0.0,
        mean_battery_charge_w=round(statistics.fmean(batteries), 3) if batteries else 0.0,
        charge_cycles=len(charges),
        over_budget_cycles=over,
        final_state=final_state)


def pareto_frontier(profile: PlantProfile, *, max_charge_w: float = 300.0,
                    step_w: float = 10.0) -> list[dict[str, Any]]:
    points = []
    value = 0.0
    while value <= max_charge_w + 1e-9:
        if profile.trigger_blo_w is not None:
            charge = profile.low_branch_charge_w
            grid_import = profile.low_branch_import_w
        else:
            charge = profile.battery_offset_w + profile.battery_slope * value
            grid_import = max(0.0, profile.baseline_import_w +
                              profile.import_slope * value)
        points.append({
            "blo_w": value, "battery_charge_w": round(charge, 3),
            "grid_import_w": round(grid_import, 3)})
        value += step_w
    return points


def run_scenarios() -> dict[str, Any]:
    results: list[SimulationResult] = []
    ari_triggered_profile = PlantProfile(**{
        **asdict(ARI_PROFILE), "trigger_blo_w": None})
    results.append(simulate_scenario(
        "labor_like_budget_60w", LABOR_PROFILE, budget_w=60.0,
        duration_s=900.0, limits_kwargs={"min_dwell_s": 60.0}))
    results.append(simulate_scenario(
        "ari_like_budget_180w", ari_triggered_profile, budget_w=180.0,
        duration_s=900.0))
    results.append(simulate_scenario(
        "ari_like_budget_0w_infeasible", ari_triggered_profile, budget_w=0.0,
        duration_s=300.0))
    latched = PlantProfile(**{
        **asdict(ari_triggered_profile), "trigger_blo_w": 300.0})
    results.append(simulate_scenario(
        "ari_low_branch_activation_required", latched,
        budget_w=150.0, duration_s=600.0, start_triggered=False,
        allow_activation=False))
    results.append(simulate_scenario(
        "ari_low_branch_explicit_probe", latched,
        budget_w=150.0, duration_s=900.0, start_triggered=False,
        allow_activation=True))
    noisy_ari = PlantProfile(**{**asdict(ari_triggered_profile), "noise_w": 20.0})
    results.append(simulate_scenario(
        "ari_noisy_write_endurance", noisy_ari, budget_w=180.0,
        duration_s=3600.0, seed=11))
    results.append(simulate_scenario(
        "ari_fault_fallback", ari_triggered_profile, budget_w=180.0,
        duration_s=300.0, event_at_s={120.0: "fault"}))
    results.append(simulate_scenario(
        "ari_comm_loss_fallback", ari_triggered_profile, budget_w=180.0,
        duration_s=300.0, event_at_s={120.0: "comm_loss"}))
    results.append(simulate_scenario(
        "ari_manual_override", ari_triggered_profile, budget_w=180.0,
        duration_s=300.0, event_at_s={120.0: "manual"}))
    return {
        "contract": CONTRACT,
        "offline_only": True,
        "physical_control": False,
        "profiles": {"ari": asdict(ARI_PROFILE), "labor": asdict(LABOR_PROFILE)},
        "pareto": {
            "ari_triggered_zero_pv": pareto_frontier(ari_triggered_profile),
            "labor_observed_50w": pareto_frontier(LABOR_PROFILE),
        },
        "scenarios": [r.public() for r in results],
    }


def replay_evidence_summary(bundle_dirs: list[str]) -> dict[str, Any]:
    """Read-only shadow analysis of preserved bundles using the observer model.

    Uses `analyze_ari_manual_dec22.py` (read-only) to reconstruct intervals;
    it does not apply any proposed action or claim physical effect.
    """
    import importlib.util
    from pathlib import Path
    analyzer_path = Path(__file__).resolve().parents[1] / "measurement" / \
        "analyze_ari_manual_dec22.py"
    spec = importlib.util.spec_from_file_location("manual_dec22_analyzer",
                                                  analyzer_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    report = module.analyze([Path(b) for b in bundle_dirs])
    limits = Limits()
    state_counts: dict[str, int] = {}
    observer_agreements = 0
    passive_intervals = 0
    for interval in report["intervals"]:
        if interval["device_id"] != "inverter_home":
            continue
        command = interval["command"]
        summary = interval["summary"]
        if command.get("mode") is not None:
            state_class = ("self_use_mode0" if command["mode"] == 0
                           else f"mode_{command['mode']}")
        elif command.get("gdes_w") is None:
            state_class = "other_manual_intervention"
        elif interval.get("restoration_schedule"):
            state_class = "restoration_schedule"
        elif interval["tracking"]:
            state_class = "passive_tracking"
        elif interval["low_branch"]:
            state_class = "passive_low_branch"
        else:
            state_class = "passive_transition"
        state_counts[state_class] = state_counts.get(state_class, 0) + 1
        if command.get("gdes_w") is not None and not interval.get(
                "restoration_schedule"):
            passive_intervals += 1
            # Validate observer against the settled interval mean, with the
            # command start timestamp and one settle interval respected.
            observer = Observer(limits)
            bat = summary["battery1_power"]["mean"] if summary["battery1_power"] else None
            imp = summary["pcc_active_power_total"]["mean"] if summary["pcc_active_power_total"] else None
            m0 = Measurement(
                timestamp_s=0.0, battery_power_w=bat,
                battery_voltage_v=summary["battery1_voltage"]["mean"] if summary["battery1_voltage"] else 400.0,
                battery_soc_pct=summary["battery1_soc"]["mean"] if summary["battery1_soc"] else 60.0,
                battery_temperature_c=summary["battery1_temperature"]["mean"] if summary["battery1_temperature"] else 23.0,
                inverter_active_power_w=summary["inverter_active_power_total"]["mean"] if summary["inverter_active_power_total"] else None,
                pcc_raw_active_power_w=imp,
                load_power_w=summary["load_active_power_total"]["mean"] if summary["load_active_power_total"] else None,
                pv_power_w=summary["pv_power"]["mean"] if summary["pv_power"] else 0.0,
                mode=3, gdes_w=float(command.get("gdes_w") or 0.0),
                blo_w=float(command.get("blo_w") or 0.0),
                bup_w=float(command.get("bup_w") or 400.0))
            cmd = CommandState(mode=3, gdes_w=float(command.get("gdes_w") or 0.0),
                               blo_w=float(command.get("blo_w") or 0.0),
                               bup_w=float(command.get("bup_w") or 400.0))
            observer.last_tracking_seen = bool(interval["tracking"])
            observer.classify(m0, cmd)
            age = max(summary["duration_s"], limits.low_branch_settle_s + 1.0)
            obs_state, _ = observer.classify(
                Measurement(**{**m0.__dict__, "timestamp_s": age}), cmd)
            if (obs_state == "passive_tracking" and interval["tracking"]) or \
                    (obs_state == "passive_low_branch" and interval["low_branch"]):
                observer_agreements += 1
    return {
        "contract": "adaptive_ems_shadow_replay_v1",
        "read_only": True,
        "physical_control": False,
        "physical_transmission": False,
        "note": ("Shadow observer/state-classification replay only; no "
                 "controller action was applied and no counterfactual physical "
                 "effect is claimed from the recorded intervals."),
        "data_window": report["data_window"],
        "intervals_ari": sum(state_counts.values()),
        "passive_intervals_ari": passive_intervals,
        "state_class_counts": state_counts,
        "observer_agreements_passive": observer_agreements,
        "tracking_model": report["tracking_model"],
        "post_trigger_gdes": report["post_trigger_gdes"].get(
            "within_group_slope_span_ge_100w"),
        "labor_passive_50w": report["labor_passive_50w"],
        "latest_sessions": [
            {"session_id": s["session_id"], "status": s["status"],
             "started_at_utc": s["started_at_utc"],
             "finished_at_utc": s["finished_at_utc"],
             "commands": len(s["commands"])}
            for s in report["latest_post_edaf858_sessions"]],
        "audit_restoration": report["audit_inventory"]["restoration"],
        "last_audited_states": report["audit_inventory"]["last_audited_states_at_cutoff"],
    }

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", action="store_true",
                        help="Run deterministic offline closed-loop scenarios")
    parser.add_argument("--pareto", action="store_true",
                        help="Print only the synthetic profile Pareto frontiers")
    parser.add_argument("--replay-evidence", nargs="*", default=None,
                        help="Read-only shadow observer replay over preserved bundles")
    parser.add_argument("--output", help="Optional JSON output path outside Git")
    args = parser.parse_args()
    if args.replay_evidence is not None:
        bundles = args.replay_evidence or [
            ".private-evidence/latest-manual-experiments-20261222T20261222T175123Z",
            ".private-evidence/latest-manual-experiments-20261222T20261222T182332Z-post-edad858",
        ]
        payload = replay_evidence_summary(bundles)
    else:
        payload = run_scenarios()
        if args.pareto:
            payload = {"contract": CONTRACT, "offline_only": True,
                       "pareto": payload["pareto"]}
    text = json.dumps(payload, indent=2, sort_keys=False)
    if args.output:
        from pathlib import Path
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
