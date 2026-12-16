"""Deterministic EMS strategy interface and initial research strategies.

Strategies receive only normalized frames, capabilities, configured limits and
previous strategy state. They have no transport reference and cannot write to
an inverter.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Mapping

from .analysis import analyze_frame_phases
from .config import EmsLimits
from .constraints import apply_constraints
from .models import (ControlTarget, MeasurementFrame, StrategyDecision,
                     ValidatedDecision, iso_now)


def _limitations(frame: MeasurementFrame) -> list[str]:
    items: list[str] = []
    validation = frame.validation
    if validation is not None:
        for warning in validation.warnings:
            if warning not in items:
                items.append(warning)
        for issue in validation.issues:
            if issue["code"] in ("missing_bms_limits", "missing_operating_state"):
                text = ("bms_battery_limits_missing_not_invented"
                        if issue["code"] == "missing_bms_limits"
                        else "operating_state_missing")
                if text not in items:
                    items.append(text)
    return items


def _permitted_battery_bounds(frame: MeasurementFrame,
                              limits: EmsLimits) -> tuple[int, int, list[str]]:
    """Strategy-level permitted bounds; constraints remain authoritative."""
    limitations: list[str] = []
    charge = int(limits.max_charge_w)
    discharge = int(limits.max_discharge_w)
    bms_charge = frame.usable_value("battery_charge_limit_w")
    bms_discharge = frame.usable_value("battery_discharge_limit_w")
    if bms_charge is None or bms_discharge is None:
        limitations.append("bms_battery_limits_missing_proposed_research_bounds_only")
    else:
        if bms_charge >= 0:
            charge = min(charge, int(bms_charge))
        else:
            limitations.append("bms_charge_limit_invalid_proposed_research_bound_only")
        if bms_discharge >= 0:
            discharge = min(discharge, int(bms_discharge))
        else:
            limitations.append("bms_discharge_limit_invalid_proposed_research_bound_only")
    return -discharge, charge, limitations


def _unavailable(strategy_id: str, version: str, device_id: str,
                 timestamp: str, reason: str, objective: str,
                 frame: MeasurementFrame, *inputs: str,
                 limitations: list[str] | None = None) -> StrategyDecision:
    return StrategyDecision(
        strategy_id=strategy_id, strategy_version=version, device_id=device_id,
        decision_timestamp=timestamp, validity_status="unavailable",
        reason=reason, objective=objective, proposed=None,
        input_measurements=frame.input_reference(*inputs),
        limitations=list(dict.fromkeys((limitations or []) + _limitations(frame))),
        diagnostic={"frame_status": frame.validation.status if frame.validation else None,
                    "cycle_id": frame.cycle_id})


class Strategy:
    strategy_id = ""
    strategy_version = "1.0.0"
    objective = ""

    def _frame_unusable_reason(self, frame: MeasurementFrame) -> str | None:
        validation = frame.validation
        if validation is None:
            return None
        if validation.status in ("invalid", "unavailable"):
            return (f"measurement frame is {validation.status}; strategy cannot "
                    "produce a valid decision")
        return None

    def evaluate(self, frame: MeasurementFrame, *, capabilities: Mapping[str, Any],
                 limits: EmsLimits, config: Mapping[str, Any],
                 previous_state: Mapping[str, Any] | None = None,
                 timestamp: str | None = None) -> StrategyDecision:
        raise NotImplementedError


class ObserveAutonomousStrategy(Strategy):
    strategy_id = "observe_autonomous"
    strategy_version = "1.0.0"
    objective = "Observe and characterize autonomous inverter behaviour without generating commands"

    def evaluate(self, frame, *, capabilities, limits, config, previous_state=None,
                 timestamp=None):
        stamp = timestamp or iso_now()
        unusable = self._frame_unusable_reason(frame)
        if unusable:
            return _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                unusable, self.objective, frame, "pcc_active_power_total_w", "battery_power_w")
        state = dict(previous_state or {})
        seen = int(state.get("observations_seen", 0)) + 1
        next_state = {"observations_seen": seen, "last_cycle_id": frame.cycle_id}
        validation = frame.validation
        if validation is not None and validation.status == "unavailable":
            decision = _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                "measurement frame has no usable observations",
                self.objective, frame, "pcc_active_power_total_w",
                "battery_power_w")
            decision.next_state = next_state
            return decision
        limitations = _limitations(frame)
        validity = "valid_with_limitations" if limitations else "valid"
        diagnostic = {
            "observations_seen": seen,
            "cycle_id": frame.cycle_id,
            "energy_management_mode": frame.usable_value("energy_management_mode"),
            "inverter_operating_state": frame.usable_value("inverter_operating_state"),
            "pcc_active_power_total_w": frame.usable_value("pcc_active_power_total_w"),
            "battery_power_w": frame.usable_value("battery_power_w"),
            "pv_power_w": frame.usable_value("pv_power_w"),
            "note": "reference observation; no control target proposed",
        }
        return StrategyDecision(
            strategy_id=self.strategy_id, strategy_version=self.strategy_version,
            device_id=frame.device_id, decision_timestamp=stamp,
            validity_status=validity,
            reason="recorded autonomous operating conditions; no command generated",
            objective=self.objective, proposed=None,
            input_measurements=frame.input_reference(
                "energy_management_mode", "inverter_operating_state",
                "pcc_active_power_total_w", "battery_power_w", "pv_power_w"),
            limitations=limitations, diagnostic=diagnostic, next_state=next_state)


class ZeroPccStrategy(Strategy):
    strategy_id = "zero_pcc"
    strategy_version = "1.0.0"
    objective = "Maintain a requested aggregate PCC active power near the configured target (default 0 W)"

    def evaluate(self, frame, *, capabilities, limits, config, previous_state=None,
                 timestamp=None):
        stamp = timestamp or iso_now()
        unusable = self._frame_unusable_reason(frame)
        if unusable:
            return _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                unusable, self.objective, frame, "pcc_active_power_total_w", "pcc_l1_active_power_w", "pcc_l2_active_power_w", "pcc_l3_active_power_w")
        target = int(config.get("target_w", 0))
        total = frame.usable_value("pcc_active_power_total_w")
        basis = "reported_pcc_active_power_total_w"
        if total is None:
            phases = [frame.usable_value(f"pcc_{phase}_active_power_w")
                      for phase in ("l1", "l2", "l3")]
            if all(value is not None for value in phases):
                total = sum(phases)
                basis = "calculated_sum_of_three_pcc_phase_active_powers"
            else:
                return _unavailable(
                    self.strategy_id, self.strategy_version, frame.device_id, stamp,
                    "aggregate PCC active power unavailable (reported total and "
                    "complete three-phase PCC values missing)",
                    self.objective, frame, "pcc_active_power_total_w",
                    "pcc_l1_active_power_w", "pcc_l2_active_power_w",
                    "pcc_l3_active_power_w")
        blo, bup, bound_limitations = _permitted_battery_bounds(frame, limits)
        limitations = list(dict.fromkeys(
            _limitations(frame) + bound_limitations + [
                "zero_aggregate_pcc_does_not_imply_zero_phase_power",
                "passive_control_effect_not_physically_validated"]))
        validation = frame.validation
        validity = ("valid_with_limitations"
                    if limitations or (validation and validation.status != "valid")
                    or basis != "reported_pcc_active_power_total_w" else "valid")
        return StrategyDecision(
            strategy_id=self.strategy_id, strategy_version=self.strategy_version,
            device_id=frame.device_id, decision_timestamp=stamp,
            validity_status=validity,
            reason=(f"propose aggregate PCC target {target} W (normalized import-"
                    "positive convention) with permitted battery interval"),
            objective=self.objective,
            proposed=ControlTarget(gdes_w=target, blo_w=blo, bup_w=bup),
            input_measurements=frame.input_reference(
                "pcc_active_power_total_w", "pcc_l1_active_power_w",
                "pcc_l2_active_power_w", "pcc_l3_active_power_w",
                "battery_power_w", "battery_soc_pct",
                "battery_charge_limit_w", "battery_discharge_limit_w"),
            limitations=limitations,
            diagnostic={"observed_aggregate_pcc_w": total,
                        "observed_basis": basis,
                        "target_w": target,
                        "target_convention": "normalized import-positive Gdes",
                        "boundary": "aggregate PCC only; no per-phase command"})


class ChargeOnlyStrategy(Strategy):
    strategy_id = "charge_only"
    strategy_version = "1.0.0"
    objective = "Investigate prioritized battery charging while requesting no battery discharge"

    def evaluate(self, frame, *, capabilities, limits, config, previous_state=None,
                 timestamp=None):
        stamp = timestamp or iso_now()
        unusable = self._frame_unusable_reason(frame)
        if unusable:
            return _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                unusable, self.objective, frame, "battery_power_w", "battery_soc_pct", "pcc_active_power_total_w")
        target_grid = int(config.get("target_grid_w", 0))
        _blo, bup, bound_limitations = _permitted_battery_bounds(frame, limits)
        if bup < 0:
            bup = 0
        limitations = list(dict.fromkeys(
            _limitations(frame) + bound_limitations + [
                "charge_only_interval_does_not_guarantee_actual_charging",
                "grid_import_pv_availability_inverter_and_bms_constraints_remain",
                "battery_discharge_prevented_only_as_requested_interval"]))
        return StrategyDecision(
            strategy_id=self.strategy_id, strategy_version=self.strategy_version,
            device_id=frame.device_id, decision_timestamp=stamp,
            validity_status="valid_with_limitations",
            reason=("propose charge-prioritized interval Blo=0 W and non-negative "
                    f"Bup; configurable Gdes target {target_grid} W"),
            objective=self.objective,
            proposed=ControlTarget(gdes_w=target_grid, blo_w=0, bup_w=bup),
            input_measurements=frame.input_reference(
                "battery_power_w", "battery_soc_pct", "battery_temperature_c",
                "battery_charge_limit_w", "pcc_active_power_total_w",
                "pv_power_w"),
            limitations=limitations,
            diagnostic={"requested_battery_interval_w": {"blo": 0, "bup": bup},
                        "target_grid_w": target_grid,
                        "convention": "Gdes positive import; battery positive charge",
                        "does_not_guarantee_charge": True})


class FixedBatteryPowerStrategy(Strategy):
    strategy_id = "fixed_battery_power"
    strategy_version = "1.0.0"
    objective = ("Research hypothesis: investigate documented equal Blo/Bup battery "
                 "bounds; equal bounds do not guarantee fixed physical battery power")

    def evaluate(self, frame, *, capabilities, limits, config, previous_state=None,
                 timestamp=None):
        stamp = timestamp or iso_now()
        unusable = self._frame_unusable_reason(frame)
        if unusable:
            return _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                unusable, self.objective, frame, "battery_power_w", "battery_soc_pct", "battery_temperature_c")
        target_grid = int(config.get("target_grid_w", 0))
        power = int(config.get("battery_power_w", 0))
        limitations = list(dict.fromkeys(
            _limitations(frame) + [
                "equal_bounds_fixed_power_unverified_research_hypothesis",
                "does_not_guarantee_fixed_physical_battery_power",
                "battery_bms_grid_and_inverter_limits_may_change_actual_power"]))
        return StrategyDecision(
            strategy_id=self.strategy_id, strategy_version=self.strategy_version,
            device_id=frame.device_id, decision_timestamp=stamp,
            validity_status="valid_with_limitations",
            reason=("research hypothesis: propose equal Blo=Bup bounds for the "
                    f"documented interval interpretation; requested {power} W"),
            objective=self.objective,
            proposed=ControlTarget(gdes_w=target_grid, blo_w=power, bup_w=power),
            input_measurements=frame.input_reference(
                "battery_power_w", "battery_voltage_v", "battery_soc_pct",
                "battery_temperature_c", "battery_charge_limit_w",
                "battery_discharge_limit_w"),
            limitations=limitations,
            diagnostic={"requested_battery_power_w": power,
                        "target_grid_w": target_grid,
                        "hypothesis": "equal_lower_upper_bounds",
                        "verified_sofar_behaviour": False})


class PhaseAwareResearchStrategy(Strategy):
    strategy_id = "phase_aware_research"
    strategy_version = "1.0.0"
    objective = ("Evaluate individual phase active powers and phase cancellation; "
                 "never fabricate independent per-phase inverter commands")

    def evaluate(self, frame, *, capabilities, limits, config, previous_state=None,
                 timestamp=None):
        stamp = timestamp or iso_now()
        unusable = self._frame_unusable_reason(frame)
        if unusable:
            return _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                unusable, self.objective, frame, "pcc_l1_active_power_w", "pcc_l2_active_power_w", "pcc_l3_active_power_w")
        noise = float(config.get("noise_threshold_w", 10.0))
        analysis = analyze_frame_phases(frame, noise_threshold_w=noise)
        inputs = frame.input_reference(
            "pcc_l1_active_power_w", "pcc_l2_active_power_w",
            "pcc_l3_active_power_w")
        if analysis["status"] != "ok":
            return _unavailable(
                self.strategy_id, self.strategy_version, frame.device_id, stamp,
                "three-phase PCC active powers unavailable/invalid; analysis-only "
                "metrics cannot be calculated", self.objective, frame,
                "pcc_l1_active_power_w", "pcc_l2_active_power_w",
                "pcc_l3_active_power_w")
        diagnostic = {
            "phase_analysis": analysis,
            "phase_analysis_role": "diagnostic_descriptive_only",
            "aggregate_target_supported": "gdes_blo_bup_only",
            "independent_per_phase_commands_supported": False,
        }
        limitations = list(dict.fromkeys(
            _limitations(frame) + [
                "phase_cancellation_is_descriptive_not_efficiency_or_generation",
                "pcc_phase_boundary_not_inverter_terminal_power",
                "no_independent_per_phase_inverter_command_available"]))
        if "aggregate_target_w" in config:
            target = int(config["aggregate_target_w"])
            blo, bup, bound_limitations = _permitted_battery_bounds(frame, limits)
            limitations = list(dict.fromkeys(limitations + bound_limitations + [
                "aggregate_target_only_no_per_phase_commands"]))
            return StrategyDecision(
                strategy_id=self.strategy_id, strategy_version=self.strategy_version,
                device_id=frame.device_id, decision_timestamp=stamp,
                validity_status="valid_with_limitations",
                reason=("phase-aware analysis available; proposes aggregate PCC "
                        f"target {target} W only, never per-phase commands"),
                objective=self.objective,
                proposed=ControlTarget(gdes_w=target, blo_w=blo, bup_w=bup),
                input_measurements=inputs, limitations=limitations,
                diagnostic=diagnostic)
        return StrategyDecision(
            strategy_id=self.strategy_id, strategy_version=self.strategy_version,
            device_id=frame.device_id, decision_timestamp=stamp,
            validity_status="analysis_only",
            reason=("phase-aware diagnostic analysis only; no meaningful "
                    "per-phase or aggregate control target configured"),
            objective=self.objective, proposed=None,
            input_measurements=inputs, limitations=limitations,
            diagnostic=diagnostic)


STRATEGIES: dict[str, Strategy] = {
    "observe_autonomous": ObserveAutonomousStrategy(),
    "zero_pcc": ZeroPccStrategy(),
    "charge_only": ChargeOnlyStrategy(),
    "fixed_battery_power": FixedBatteryPowerStrategy(),
    "phase_aware_research": PhaseAwareResearchStrategy(),
}


class StrategyEngine:
    """Run multiple deterministic strategies on one frame and validate targets."""

    def __init__(self, strategies: Mapping[str, Strategy] | None = None):
        self.strategies = dict(strategies or STRATEGIES)

    def run(self, frame: MeasurementFrame, strategy_ids, limits: EmsLimits,
            strategy_configs: Mapping[str, Mapping[str, Any]] | None = None,
            *, previous_states: Mapping[str, Mapping[str, Any]] | None = None,
            timestamp: str | None = None,
            measure_timing: bool = True) -> tuple[list[ValidatedDecision], dict[str, dict[str, Any]]]:
        configs = strategy_configs or {}
        states = previous_states or {}
        stamp = timestamp or iso_now()
        results: list[ValidatedDecision] = []
        next_states: dict[str, dict[str, Any]] = {}
        for strategy_id in strategy_ids:
            if strategy_id not in self.strategies:
                raise ValueError(f"Unknown EMS strategy {strategy_id!r}")
            strategy = self.strategies[strategy_id]
            started = time.perf_counter()
            decision = strategy.evaluate(
                frame, capabilities=frame.capabilities, limits=limits,
                config=dict(configs.get(strategy_id) or {}),
                previous_state=states.get(strategy_id), timestamp=stamp)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            decision.computational_ms = round(elapsed_ms, 4) if measure_timing else None
            constraint = apply_constraints(decision, frame, limits)
            effective = (constraint.adjusted
                         if constraint.status in ("accepted", "constraint_adjusted")
                         else None)
            if constraint.status == "rejected":
                validity = "invalid"
            else:
                validity = decision.validity_status
            limitations = list(dict.fromkeys(
                list(decision.limitations) + list(constraint.limitations)))
            validated = ValidatedDecision(
                decision=decision, constraint=constraint,
                effective_target=effective, validity_status=validity,
                limitations=limitations)
            results.append(validated)
            if decision.next_state is not None:
                next_states[strategy_id] = dict(decision.next_state)
        return results, next_states
