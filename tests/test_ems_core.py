"""Synthetic regression coverage for EMS measurement/strategy/constraint core."""
from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path

import pytest

from ari_sofar.ems.analysis import analyze_phase_powers, build_frame, validate_frame
from ari_sofar.ems.config import (EmsConfig, EmsLimits, default_disabled_config,
                                  load_ems_config, validate_ems_database_separation)
from ari_sofar.ems.constraints import apply_constraints
from ari_sofar.ems.models import ControlTarget, StrategyDecision
from ari_sofar.ems.normalize import normalize_channels
from ari_sofar.ems.simulator import (SimulatedPassiveController, decode_i32,
                                     decode_passive_setpoints, encode_i32,
                                     encode_passive_setpoints)
from ari_sofar.ems.strategies import STRATEGIES, StrategyEngine

ROOT = Path(__file__).parents[1]
TZ = "+00:00"
TS = "2026-01-01T00:00:01+00:00"
OBS = "2026-01-01T00:00:00+00:00"


def channel(value, *, observed_at=OBS, quality="valid", unit=None, **extra):
    record = {"value": value, "observed_at": observed_at, "quality": quality}
    if unit is not None:
        record["unit"] = unit
    record.update(extra)
    return record


def base_channels(**overrides):
    values = {
        "pcc_l1_active_power_w": channel(100),
        "pcc_l2_active_power_w": channel(-500),
        "pcc_l3_active_power_w": channel(100),
        "pcc_active_power_total_w": channel(-300),
        "inverter_l1_active_power_w": channel(20),
        "inverter_l2_active_power_w": channel(-30),
        "inverter_l3_active_power_w": channel(60),
        "inverter_active_power_total_w": channel(50),
        "l1_voltage_v": channel(230),
        "l2_voltage_v": channel(229),
        "l3_voltage_v": channel(231),
        "l1_current_a": channel(1.0),
        "l2_current_a": channel(2.0),
        "l3_current_a": channel(1.5),
        "battery_power_w": channel(120),
        "battery_voltage_v": channel(52.0),
        "battery_current_a": channel(2.3),
        "battery_soc_pct": channel(55),
        "battery_soh_pct": channel(98),
        "battery_temperature_c": channel(25),
        "pv_power_w": channel(180),
        "dc_bus_voltage_v": channel(380),
        "inverter_operating_state": channel(2),
        "fault_indicators": channel({"active": [], "unknown_active": []}),
    }
    values.update(overrides)
    return values


def make_frame(channels=None, **kwargs):
    options = {"max_age_s": 5.0}
    options.update(kwargs.pop("validation_options", {}))
    return build_frame(
        device_id=kwargs.pop("device_id", "inverter_home"),
        device_name=kwargs.pop("device_name", "Home synthetic"),
        source=kwargs.pop("source", "synthetic"),
        channels=channels if channels is not None else base_channels(),
        cycle_id=kwargs.pop("cycle_id", "cycle-1"),
        cycle_started_at=kwargs.pop("cycle_started_at", "2026-01-01T00:00:00+00:00"),
        cycle_completed_at=kwargs.pop("cycle_completed_at", TS),
        reference_time=kwargs.pop("reference_time", TS),
        metadata=kwargs.pop("metadata", {"cycle_complete": True}),
        capabilities=kwargs.pop("capabilities", {}),
        validation_options=options,
        sign_conversion=kwargs.pop("sign_conversion", False),
        **kwargs)


def limits(**overrides):
    values = dict(max_charge_w=1000, max_discharge_w=1000,
                  max_grid_import_w=2000, max_grid_export_w=2000)
    values.update(overrides)
    return EmsLimits(**values)


def test_sign_normalization_preserves_original_and_documents_every_conversion():
    source = normalize_channels({
        "pcc_active_power_total": {"value": 300, "unit": "W", "observed_at": OBS},
        "pcc_active_power_l1": {"value": -50, "unit": "W", "observed_at": OBS},
        "inverter_active_power_total": {"value": 250, "unit": "W", "observed_at": OBS},
        "inverter_active_power_l1": {"value": 80, "unit": "W", "observed_at": OBS},
        "battery1_power": {"value": 120, "unit": "W", "observed_at": OBS},
        "pv1_power": {"value": 180, "unit": "W", "observed_at": OBS},
    }, reference_time=TS, source="synthetic")
    # SOFAR PCC telemetry convention positive export is inverted to normalized
    # PCC positive import; original value/conversion are preserved.
    pcc = source["pcc_active_power_total_w"]
    assert pcc.value == -300 and pcc.raw_value == 300
    assert "inverted to normalized positive import/negative export" in pcc.sign_conversion
    assert pcc.provenance["sign_multiplier"] == -1
    assert source["pcc_l1_active_power_w"].value == 50
    assert source["inverter_active_power_total_w"].value == 250
    assert source["inverter_active_power_total_w"].raw_value == 250
    assert source["l1_active_power_w"].value == 80
    # Battery and PV signs already match normalized conventions.
    assert source["battery_power_w"].value == 120
    assert source["battery_power_w"].provenance["sign_multiplier"] == 1
    assert source["pv1_power_w"].value == 180
    # Missing normalized channels remain explicit missing placeholders.
    assert source["pcc_l2_active_power_w"].quality == "missing"
    assert source["pcc_l2_active_power_w"].value is None


def test_measurement_validation_distinguishes_missing_unsupported_stale_invalid():
    channels = base_channels(
        pcc_l2_active_power_w=channel(None, quality="unsupported",
                                      capability_status="unsupported"),
        pcc_l3_active_power_w=channel(100, observed_at="2025-12-31T23:59:50+00:00"),
        l1_voltage_v=channel(1000),
        l2_current_a=channel(900),
        battery_soc_pct=channel(150),
        battery_power_w=channel(float("nan")),
        pv_power_w=channel(100, quality="invalid"),
    )
    frame = make_frame(channels, validation_options={"max_age_s": 5.0})
    assert frame.validation.status == "degraded"
    assert "pcc_l2_active_power_w" in frame.measurements
    assert frame.measurements["pcc_l2_active_power_w"].quality == "unsupported"
    assert frame.measurements["pcc_l2_active_power_w"].value is None
    assert frame.measurements["pcc_l3_active_power_w"].quality == "stale"
    assert "pcc_l3_active_power_w" in frame.validation.stale_measurements
    assert frame.measurements["l1_voltage_v"].quality == "invalid"
    assert frame.measurements["l2_current_a"].quality == "invalid"
    assert frame.measurements["battery_soc_pct"].quality == "invalid"
    assert frame.measurements["battery_power_w"].quality == "invalid"
    codes = {issue["code"] for issue in frame.validation.issues}
    assert {"unsupported_measurement", "stale_measurement",
            "implausible_voltage", "implausible_current",
            "implausible_percentage", "invalid_numerical_value"} <= codes
    assert frame.timing["non_simultaneous_channels"] is True
    assert frame.measurements["pcc_l3_active_power_w"].age_s == pytest.approx(11.0)

    # Missing mandatory measurement is explicitly reported, not zero.
    missing = make_frame(base_channels(pcc_active_power_total_w=channel(None, quality="missing")))
    assert "pcc_active_power_total_w" in missing.validation.missing_mandatory
    assert missing.usable_value("pcc_active_power_total_w") is None
    assert any(issue["code"] == "missing_mandatory_measurement"
               for issue in missing.validation.issues)

    # Identity mismatch and invalid timestamp ordering make the frame invalid.
    mismatch = validate_frame(make_frame(), expected_device_id="other_device")
    assert mismatch.validation.status == "invalid"
    assert "identity_mismatch" in mismatch.validation.errors
    bad_time = make_frame(cycle_started_at="2026-01-01T00:00:10+00:00",
                          cycle_completed_at="2026-01-01T00:00:01+00:00")
    assert bad_time.validation.status == "invalid"
    assert "cycle_timestamp_order_invalid" in bad_time.validation.errors
    bad_ts = make_frame(reference_time="not-a-timestamp")
    assert bad_ts.validation.status == "invalid"
    assert "invalid_reference_timestamp" in bad_ts.validation.errors


def test_conflicting_power_measurements_incomplete_cycle_and_faults_detected():
    conflict = make_frame(base_channels(
        pcc_active_power_total_w=channel(-100),
        pcc_l1_active_power_w=channel(100),
        pcc_l2_active_power_w=channel(-500),
        pcc_l3_active_power_w=channel(100),
    ))
    flag = conflict.validation.conflict_flags["pcc_total_vs_phase_sum"]
    assert flag["reported_total_w"] == -100
    assert flag["phase_sum_w"] == -300
    assert flag["exceeds_tolerance"] is True
    assert "conflicting_power_measurements" in conflict.validation.warnings
    incomplete = make_frame(metadata={"cycle_complete": False})
    assert incomplete.validation.cycle_complete is False
    assert "incomplete_acquisition_cycle" in incomplete.validation.warnings
    faulted = make_frame(base_channels(fault_indicators=channel({"active": ["GridOVP"]})))
    assert "active_fault_or_warning" in faulted.validation.warnings


def test_phase_analysis_exact_example_and_noise_threshold():
    result = analyze_phase_powers(100, -500, 100, noise_threshold_w=10)
    assert result["status"] == "ok"
    assert result["p_total_w"] == -300
    assert result["p_import_w"] == 200
    assert result["p_export_w"] == 500
    assert result["p_absolute_w"] == 700
    assert result["p_opposing_w"] == 200
    assert result["p_phase_spread_w"] == 600
    assert result["phase_cancellation"] == pytest.approx(4 / 7)
    assert result["cancellation_available"] is True
    assert result["simultaneous_import_export"] is True
    # Strictly greater than noise threshold; zero-power noise behaviour.
    below = analyze_phase_powers(5, -5, 0, noise_threshold_w=10)
    assert below["phase_cancellation"] is None
    assert below["cancellation_available"] is False
    assert below["cancellation_status"] == "unavailable_below_noise_threshold"
    at = analyze_phase_powers(10, 0, 0, noise_threshold_w=10)
    assert at["phase_cancellation"] is None
    above = analyze_phase_powers(10.1, 0, 0, noise_threshold_w=10)
    assert above["cancellation_available"] is True
    assert above["phase_cancellation"] == pytest.approx(0.0)
    opposing = analyze_phase_powers(-100, 100, 0, noise_threshold_w=0)
    assert opposing["phase_cancellation"] == pytest.approx(1.0)
    unavailable = analyze_phase_powers(None, 100, -50)
    assert unavailable["status"] == "unavailable"
    assert unavailable["p_total_w"] is None
    assert unavailable["phase_cancellation"] is None
    with pytest.raises(ValueError, match="noise_threshold_w"):
        analyze_phase_powers(1, 2, 3, noise_threshold_w=-1)
    with pytest.raises(ValueError, match="noise_threshold_w"):
        analyze_phase_powers(1, 2, 3, noise_threshold_w=math.nan)


def test_strategies_are_deterministic_independent_and_cover_all_initial_algorithms():
    frame = make_frame()
    cfg = EmsConfig(enabled=True, mode="shadow", decision_interval_s=1.0,
                    database="/tmp/ems-test.sqlite", retention_hours=1,
                    limits=limits(), devices={},
                    strategies={
                        "zero_pcc": {"target_w": 5},
                        "charge_only": {"target_grid_w": -10},
                        "fixed_battery_power": {"target_grid_w": 0,
                                                "battery_power_w": 400},
                        "phase_aware_research": {"noise_threshold_w": 10},
                    })
    engine = StrategyEngine()
    ids = list(STRATEGIES)
    first, states1 = engine.run(frame, ids, cfg.limits, cfg.strategies,
                                timestamp=TS, measure_timing=False)
    second, states2 = engine.run(frame, ids, cfg.limits, cfg.strategies,
                                 timestamp=TS, measure_timing=False)
    assert [item.to_dict() for item in first] == [item.to_dict() for item in second]
    assert states1 == states2
    reversed_results, _ = engine.run(frame, list(reversed(ids)), cfg.limits,
                                     cfg.strategies, timestamp=TS,
                                     measure_timing=False)
    by_id = {item.decision.strategy_id: item for item in first}
    reverse_by_id = {item.decision.strategy_id: item for item in reversed_results}
    assert {key: item.to_dict() for key, item in by_id.items()} == {
        key: item.to_dict() for key, item in reverse_by_id.items()}

    observe = by_id["observe_autonomous"]
    assert observe.decision.proposed is None
    assert observe.decision.validity_status in ("valid", "valid_with_limitations")
    assert observe.decision.next_state == {"observations_seen": 1, "last_cycle_id": "cycle-1"}
    # Stateful observation is deterministic for a supplied previous state.
    stateful, next_states = engine.run(
        frame, ["observe_autonomous"], cfg.limits, cfg.strategies,
        previous_states={"observe_autonomous": {"observations_seen": 4}},
        timestamp=TS, measure_timing=False)
    assert stateful[0].decision.next_state["observations_seen"] == 5
    assert next_states["observe_autonomous"]["observations_seen"] == 5

    zero = by_id["zero_pcc"]
    assert zero.decision.proposed == ControlTarget(gdes_w=5, blo_w=-1000, bup_w=1000)
    assert zero.effective_target == ControlTarget(gdes_w=5, blo_w=-1000, bup_w=1000)
    assert zero.constraint.status == "accepted"
    assert "zero_aggregate_pcc_does_not_imply_zero_phase_power" in zero.limitations

    charge = by_id["charge_only"]
    assert charge.decision.proposed == ControlTarget(gdes_w=-10, blo_w=0, bup_w=1000)
    assert charge.effective_target == ControlTarget(gdes_w=-10, blo_w=0, bup_w=1000)
    assert any("does_not_guarantee_actual_charging" in item for item in charge.limitations)
    assert "grid_import_pv_availability_inverter_and_bms_constraints_remain" in charge.limitations

    fixed = by_id["fixed_battery_power"]
    assert fixed.decision.proposed == ControlTarget(gdes_w=0, blo_w=400, bup_w=400)
    assert fixed.constraint.status == "accepted"
    assert "equal_bounds_fixed_power_unverified_research_hypothesis" in fixed.limitations

    phase = by_id["phase_aware_research"]
    assert phase.decision.validity_status == "analysis_only"
    assert phase.decision.proposed is None
    assert phase.constraint.status == "analysis_only"
    analysis = phase.decision.diagnostic["phase_analysis"]
    assert analysis["p_total_w"] == -300
    assert analysis["phase_cancellation"] == pytest.approx(4 / 7)
    assert phase.decision.diagnostic["independent_per_phase_commands_supported"] is False

    # Aggregate target only when explicitly configured; never per-phase target.
    cfg_agg = replace(cfg, strategies={**cfg.strategies,
        "phase_aware_research": {"noise_threshold_w": 10, "aggregate_target_w": 0}})
    agg, _ = engine.run(frame, ["phase_aware_research"], cfg_agg.limits,
                        cfg_agg.strategies, timestamp=TS, measure_timing=False)
    assert agg[0].effective_target.gdes_w == 0
    assert "aggregate_target_only_no_per_phase_commands" in agg[0].limitations


def test_insufficient_or_invalid_frame_produces_explicit_unavailable_or_invalid():
    empty = build_frame(device_id="dev", device_name="Dev", source="synthetic",
                        channels={}, reference_time=TS, generated_at=TS,
                        validation_options={"max_age_s": 5})
    assert empty.validation.status == "unavailable"
    engine = StrategyEngine()
    results, _ = engine.run(empty, list(STRATEGIES), limits(), {}, timestamp=TS,
                            measure_timing=False)
    for validated in results:
        assert validated.decision.validity_status == "unavailable"
        assert validated.decision.proposed is None
        assert validated.constraint.status in ("not_applicable", "rejected")
        assert validated.effective_target is None

    invalid = make_frame(device_id="")
    assert invalid.validation.status == "invalid"
    results2, _ = engine.run(invalid, list(STRATEGIES), limits(), {},
                             timestamp=TS, measure_timing=False)
    assert all(item.decision.validity_status == "unavailable" and
               item.effective_target is None for item in results2)

    # Missing phase PCC data makes phase strategy unavailable; zero_pcc cannot
    # fabricate aggregate/phase values; analysis-only is not a command.
    no_phases = make_frame(base_channels(
        pcc_l2_active_power_w=channel(None, quality="missing"),
        pcc_active_power_total_w=channel(None, quality="missing")))
    no_phases, _ = engine.run(no_phases, ["zero_pcc", "phase_aware_research"],
                              limits(), {}, timestamp=TS, measure_timing=False)
    assert {item.decision.strategy_id: item.decision.validity_status
            for item in no_phases} == {"zero_pcc": "unavailable",
                                       "phase_aware_research": "unavailable"}


def test_operational_constraints_clamp_reject_and_handle_unknown_feasibility():
    # Research limits clamp Gdes and battery bounds; BMS limits further clamp
    # when available and are never invented when missing.
    frame = make_frame(base_channels(
        battery_charge_limit_w=channel(500),
        battery_discharge_limit_w=channel(400),
    ))
    decision = StrategyDecision(
        strategy_id="zero_pcc", strategy_version="1.0.0", device_id="inverter_home",
        decision_timestamp=TS, validity_status="valid",
        reason="test", objective="test",
        proposed=ControlTarget(gdes_w=9999, blo_w=-9999, bup_w=9999))
    result = apply_constraints(decision, frame, limits())
    assert result.status == "constraint_adjusted"
    assert result.adjusted == ControlTarget(gdes_w=2000, blo_w=-400, bup_w=500)
    assert result.checks["blo_le_bup"] is True
    reasons = {item["reason"] for item in result.adjustments}
    assert {"research_grid_import_limit_clamp",
            "research_battery_discharge_limit_clamp",
            "available_bms_discharge_limit_clamp",
            "available_bms_charge_limit_clamp"} <= reasons
    assert result.feasibility == "within_research_limits"

    # Export clamp is negative normalized Gdes.
    export_frame = make_frame()
    export_dec = replace(decision, proposed=ControlTarget(gdes_w=-9999,
                                                         blo_w=0, bup_w=0))
    export_result = apply_constraints(export_dec, export_frame, limits())
    assert export_result.adjusted.gdes_w == -2000
    assert export_result.adjustments[0]["reason"] == "research_grid_export_limit_clamp"
    assert export_result.feasibility.startswith("unknown_")

    # Blo > Bup is rejected rather than swapped.
    bad_order = replace(decision, proposed=ControlTarget(gdes_w=0, blo_w=100,
                                                         bup_w=-100))
    rejected = apply_constraints(bad_order, frame, limits())
    assert rejected.status == "rejected"
    assert rejected.adjusted is None
    assert "Blo must be <= Bup" in rejected.reason

    # Non-finite / non-integer / out-of-I32 values are rejected.
    for target in (ControlTarget(gdes_w=math.nan, blo_w=0, bup_w=0),
                   ControlTarget(gdes_w=10.5, blo_w=0, bup_w=0),
                   ControlTarget(gdes_w=2**40, blo_w=0, bup_w=0),
                   ControlTarget(gdes_w=0, blo_w=0, bup_w=None)):
        result = apply_constraints(replace(decision, proposed=target), frame, limits())
        assert result.status == "rejected", target

    # SOC upper bound blocks charging but allows discharge; lower bound reverses.
    high_soc = make_frame(base_channels(battery_soc_pct=channel(96)))
    charge_dec = replace(decision, proposed=ControlTarget(gdes_w=0, blo_w=-200,
                                                          bup_w=500))
    high_result = apply_constraints(charge_dec, high_soc, limits(soc_max_pct=95))
    assert high_result.adjusted == ControlTarget(gdes_w=0, blo_w=-200, bup_w=0)
    assert any(item["reason"] == "soc_at_or_above_max_charge_blocked"
               for item in high_result.adjustments)
    low_soc = make_frame(base_channels(battery_soc_pct=channel(5)))
    discharge_dec = replace(decision, proposed=ControlTarget(gdes_w=0, blo_w=-500,
                                                             bup_w=200))
    low_result = apply_constraints(discharge_dec, low_soc, limits(soc_min_pct=10))
    assert low_result.adjusted == ControlTarget(gdes_w=0, blo_w=0, bup_w=200)

    # Fault/operating state/temperature reject control decisions.
    for bad_frame in (
        make_frame(base_channels(fault_indicators=channel({"active": ["Fault"]}))),
        make_frame(base_channels(inverter_operating_state=channel(3))),
        make_frame(base_channels(battery_temperature_c=channel(60))),
    ):
        result = apply_constraints(charge_dec, bad_frame,
                                   limits(battery_max_temperature_c=45))
        assert result.status == "rejected"
        assert result.adjusted is None

    # Missing battery limits remain explicit unknown feasibility, never invented.
    missing_limits_frame = make_frame()
    result = apply_constraints(charge_dec, missing_limits_frame, limits())
    assert result.status == "accepted"
    assert result.feasibility == "unknown_bms_battery_limits_missing"
    assert "bms_battery_limits_missing_not_invented" in result.limitations
    # Stale/missing fault indicators are also explicit unknown feasibility.
    stale_fault_channels = base_channels()
    stale_fault_channels["fault_indicators"] = channel(
        {"active": [], "unknown_active": []},
        observed_at="2025-12-31T23:00:00+00:00")
    stale_fault_frame = make_frame(stale_fault_channels)
    result = apply_constraints(charge_dec, stale_fault_frame, limits())
    assert result.feasibility == "unknown_bms_battery_limits_missing_and_fault_indicators_unavailable"
    assert "fault_indicators_missing_or_stale" in result.limitations


def test_signed_i32_encoding_decoding_and_simulation_scenarios():
    assert encode_i32(500) == [0x0000, 0x01F4]
    assert encode_i32(-500) == [0xFFFF, 0xFE0C]
    assert encode_i32(0) == [0x0000, 0x0000]
    assert decode_i32([0x0000, 0x01F4]) == 500
    assert decode_i32([0xFFFF, 0xFE0C]) == -500
    assert decode_i32([0x0000, 0x0000]) == 0
    assert decode_i32([0x8000, 0x0000]) == -2147483648
    assert decode_i32([0x7FFF, 0xFFFF]) == 2147483647
    assert encode_passive_setpoints(100, -200, 300) == (
        [0x0000, 0x0064, 0xFFFF, 0xFF38, 0x0000, 0x012C])
    assert decode_passive_setpoints(encode_passive_setpoints(-200, 0, 500)) == {
        "gdes_w": -200, "blo_w": 0, "bup_w": 500}
    for bad in (True, 1.5, "500", 2**31, -2**31 - 1):
        with pytest.raises(ValueError):
            encode_i32(bad)
    for bad in ([1], [1, 2, 3], [65536, 0], [-1, 0], [True, 0], "ab"):
        with pytest.raises(ValueError):
            decode_i32(bad)

    engine = StrategyEngine()
    frame = make_frame()
    validated, _ = engine.run(
        frame, ["zero_pcc", "observe_autonomous"], limits(),
        {"zero_pcc": {"target_w": 0}}, timestamp=TS, measure_timing=False)
    zero = next(item for item in validated if item.decision.strategy_id == "zero_pcc")
    observe = next(item for item in validated if item.decision.strategy_id == "observe_autonomous")
    sim = SimulatedPassiveController(timeout_s=300, timeout_action=1,
                                     previous_mode=0)
    accepted = sim.apply(zero)
    assert accepted.status == "accepted"
    assert accepted.command_simulation_only is True
    assert accepted.physical_transmission is False
    assert accepted.simulated_raw_words == encode_passive_setpoints(0, -1000, 1000)
    assert accepted.simulated_readback["decoded"] == {
        "gdes_w": 0, "blo_w": -1000, "bup_w": 1000}
    assert sim.apply(observe).status == "not_applicable"
    assert sim.apply(zero, scenario="timeout").status == "timeout"
    assert sim.apply(zero, scenario="stale").code == "stale_measurement_conditions"
    assert sim.apply(zero, measurement_age_s=10, max_measurement_age_s=5).code == (
        "stale_measurement_conditions")
    assert sim.apply(zero, scenario="unsupported").code == "unsupported_capability"
    mismatch = sim.apply(zero, scenario="readback_mismatch")
    assert mismatch.status == "readback_mismatch"
    assert "bup_w" in mismatch.simulated_readback["mismatch_fields"]
    fallback = sim.apply(zero, scenario="fallback")
    assert fallback.status == "fallback_transition"
    assert fallback.fallback_transition["to"] == "previous_energy_storage_mode"
    assert fallback.fallback_transition["timeout_action"] == 1
    sim.lose_authority()
    assert sim.apply(zero).status == "control_authority_lost"
    # Unsupported capability with a fresh controller.
    assert SimulatedPassiveController(passive_mode_supported=False).apply(
        zero).code == "unsupported_capability"
    # Explicit invalid target range reaching the simulator is rejected.
    bad_validated = replace(zero, effective_target=ControlTarget(
        gdes_w=0, blo_w=100, bup_w=-100))
    assert SimulatedPassiveController().apply(bad_validated).code == (
        "invalid_parameter_range")
    bad_validated2 = replace(zero, effective_target=ControlTarget(
        gdes_w=2**31, blo_w=0, bup_w=0))
    assert SimulatedPassiveController().apply(bad_validated2).code == (
        "invalid_parameter_range")


def test_ems_config_disabled_by_default_strict_modes_and_required_limits(tmp_path):
    default = default_disabled_config()
    assert default.enabled is False and default.effective_mode == "disabled"
    example = load_ems_config(ROOT / "config.ems.example.toml")
    assert example.enabled is False
    assert example.mode == "shadow"
    assert example.effective_mode == "disabled"
    assert example.limits.max_charge_w == 2000
    assert set(example.devices) == {"inverter_home", "inverter_lab"}
    assert "phase_aware_research" in example.devices["inverter_home"].strategies

    def write_config(text):
        path = tmp_path / f"ems-{abs(hash(text))}.toml"
        path.write_text(text, encoding="utf-8")
        return path

    base = f'''
[ems]
enabled = true
mode = "shadow"
decision_interval_s = 1.0
database = "{tmp_path / 'ems.sqlite'}"
retention_hours = 24
[ems.limits]
max_charge_w = 1000
max_discharge_w = 1000
max_grid_import_w = 2000
max_grid_export_w = 2000
[ems.devices.inverter_home]
enabled = true
strategies = ["observe_autonomous", "zero_pcc"]
'''
    loaded = load_ems_config(write_config(base))
    assert loaded.enabled and loaded.effective_mode == "shadow"
    # Legacy recording_mode remains accepted and ignored for existing private
    # production-compatible configurations after recording removal.
    legacy = load_ems_config(write_config(base.replace(
        "retention_hours = 24", 'retention_hours = 24\nrecording_mode = "manual"')))
    assert legacy.enabled and legacy.effective_mode == "shadow"
    assert not hasattr(legacy, "recording_mode")
    for forbidden_mode in ("active", "control", "write", "physical", "auto"):
        with pytest.raises(ValueError, match="shadow"):
            load_ems_config(write_config(base.replace('mode = "shadow"',
                                     f'mode = "{forbidden_mode}"')))
    # Missing or invalid limits never silently default to unrestricted.
    with pytest.raises(ValueError, match="limits"):
        load_ems_config(write_config(base.split("[ems.limits]")[0]))
    for bad_limit in ("max_charge_w = 0", "max_charge_w = -1",
                      "max_charge_w = inf", "max_charge_w = nan",
                      "max_charge_w = 1.5"):
        with pytest.raises(ValueError):
            load_ems_config(write_config(base.replace("max_charge_w = 1000",
                                                      bad_limit)))
    with pytest.raises(ValueError, match="unknown|Unknown"):
        load_ems_config(write_config(base.replace(
            '"observe_autonomous", "zero_pcc"', '"observe_autonomous", "mystery"')))
    with pytest.raises(ValueError, match="unsupported option"):
        load_ems_config(write_config(base + '\n[ems.strategies.zero_pcc]\n'
                                            'write_enabled = true\n'))
    with pytest.raises(ValueError, match="separate"):
        validate_ems_database_separation(loaded, tmp_path / "ems.sqlite")
    validate_ems_database_separation(loaded, tmp_path / "production.sqlite")
