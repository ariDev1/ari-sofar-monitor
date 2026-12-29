"""Phase 4 control readiness, restricted command planning and simulation tests.

All tests are synthetic/offline. No test opens a serial port, gateway or
physical inverter; every command/audit result asserts physical_transmission
is false.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.bms import derive_battery_power_limit, evaluate_bms
from ari_sofar.control.commands import (decode_plan_readback, prepare_command_plan,
                                        prepare_combined_passive_plan)
from ari_sofar.control.faults import (classify_bms_alarm_status,
                                      classify_fault_status)
from ari_sofar.control.freshness import (DEFAULT_FRESHNESS_POLICY,
                                         FreshnessPolicy)
from ari_sofar.control.gateway_auth import (SimulatedWriteGateway,
                                            WRITE_CREDENTIAL_SCOPE,
                                            WriteAuthorizationGrant,
                                            WriteCredential)
from ari_sofar.control.models import (CommandPlan, CommandType,
                                      ControlSessionState, FreshnessClass,
                                      OperatorAuthorization)
from ari_sofar.control.ownership import (ControlOwnershipError,
                                         ControlOwnershipRegistry,
                                         PHYSICAL_COMMAND, READ_ONLY_MONITORING,
                                         SIMULATED_CONTROL)
from ari_sofar.control.rate_limit import WriteRateLimiter, WriteRatePolicy
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.reconciliation import SimulatedCommandExecutor
from ari_sofar.control.registers import (PASSIVE_CONTROL_REGISTERS,
                                         validate_reviewed_write_target)
from ari_sofar.control.restoration import (build_restoration_plan,
                                           capture_original_configuration,
                                           simulate_restoration)
from ari_sofar.control.sandbox import (SimulatedControlSession,
                                       default_simulation_grant)
from ari_sofar.control.simulated_transport import (SimulatedReadError,
                                                   SimulatedRegisterBank)
from ari_sofar.control.state_machine import (ControlSessionStateMachine,
                                             InvalidStateTransition)
from ari_sofar.control.watchdog import SimulatedWatchdog
from ari_sofar.ems.analysis import build_frame
from ari_sofar.ems.adapter import SyntheticMeasurementAdapter
from ari_sofar.ems.models import Measurement, iso_now

ROOT = Path(__file__).parents[1]
CAPS = {"remote1_mask": [15, 65535, 65535, 4095],
        "remote3_mask": [0, 1023, 65535, 65535]}


def channel(value, *, unit="", observed_at=None, quality="valid", **extra):
    return {"value": value, "unit": unit,
            "observed_at": observed_at or datetime.now(timezone.utc).isoformat(),
            "quality": quality, "cycle_id": "cycle-1", **extra}


def ready_channels(now=None, **overrides):
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    values = {
        "pcc_active_power_total": channel(-400.0, unit="W", observed_at=stamp),
        "pcc_active_power_l1": channel(-100.0, unit="W", observed_at=stamp),
        "pcc_active_power_l2": channel(-200.0, unit="W", observed_at=stamp),
        "pcc_active_power_l3": channel(-100.0, unit="W", observed_at=stamp),
        "inverter_active_power_total": channel(50.0, unit="W", observed_at=stamp),
        "battery1_voltage": channel(400.0, unit="V", observed_at=stamp),
        "battery1_current": channel(0.2, unit="A", observed_at=stamp),
        "battery1_power": channel(80.0, unit="W", observed_at=stamp),
        "battery1_soc": channel(55.0, unit="%", observed_at=stamp),
        "battery1_temperature": channel(25.0, unit="°C", observed_at=stamp),
        "dc_bus_voltage": channel(670.0, unit="V", observed_at=stamp),
        "inverter_operating_state": channel(2, observed_at=stamp),
        "energy_management_mode": channel(0, unit="mode", observed_at=stamp),
        "fault_indicators": channel({
            "active": [], "unknown_active": [], "read_word_count": 30,
            "coverage_complete": True,
            "map_version": "sofar-g3-v1.22-faults/1"}, observed_at=stamp),
        "bms_protection_state": channel({
            "status": "confirmed_clear", "bit_meanings_status": "documented"},
            observed_at=stamp),
        "battery_charge_limit_w": channel(500.0, unit="W", observed_at=stamp),
        "battery_discharge_limit_w": channel(500.0, unit="W", observed_at=stamp),
        "bms_charge_permission": channel("permitted", observed_at=stamp),
        "bms_discharge_permission": channel("permitted", observed_at=stamp),
        "bms_communication_status": channel("communicating", observed_at=stamp),
    }
    values.update(overrides)
    return values


def ready_frame(now=None, *, metadata=None, validation_options=None, **overrides):
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    meta = {
        "device_model": "HYD synthetic", "device_firmware": "V120005",
        "cycle_complete": True, "cycle_communication_outcome": "success",
        **(metadata or {}),
    }
    options = {"freshness_policy": DEFAULT_FRESHNESS_POLICY}
    options.update(validation_options or {})
    return build_frame(
        device_id="inverter_home", device_name="ARI synthetic",
        source="synthetic_test", channels=ready_channels(now, **overrides),
        cycle_id="cycle-1", cycle_started_at=stamp, cycle_completed_at=stamp,
        reference_time=stamp, generated_at=stamp, metadata=meta,
        capabilities={"catalogue": "sofar_hyd_g3"},
        validation_options=options)


def make_authorization(now=None, **overrides):
    current = now or datetime.now(timezone.utc)
    data = dict(
        authorization_id="auth-1", operator="test-operator",
        device_id="inverter_home", experiment_id="ari-sim-1",
        scope="single_experiment_write",
        issued_at=(current - timedelta(minutes=1)).isoformat(),
        expires_at=(current + timedelta(minutes=5)).isoformat(),
        max_commands=20, max_gdes_w=500, max_battery_w=500)
    data.update(overrides)
    return OperatorAuthorization(**data)


def ready_report(frame=None, **kwargs):
    frame = frame or ready_frame()
    options = dict(
        device={"id": "inverter_home", "firmware": "V120005",
                "transport": "remote_rtu"},
        capability_evidence=CAPS, operator_authorization=make_authorization(),
        ownership_status="simulated_exclusive",
        watchdog_status="simulation_verified",
        restoration_plan_status="prepared")
    options.update(kwargs)
    return evaluate_control_readiness(frame, **options)


# ---- readiness, freshness, BMS and fault classification --------------------

def test_ready_control_readiness_is_read_only_and_not_write_authorization():
    report = ready_report()
    assert report.overall_status == "READY", [b.to_dict() for b in report.blockers]
    data = report.to_dict()
    assert data["physical_control_locked"] is True
    assert data["physical_transmission"] is False
    assert data["physical_write_authorized"] is False
    assert data["operator_authorization"]["physical_write_authorized"] is False
    assert data["identity"]["device_id"] == "inverter_home"
    assert data["register_capability_evidence"]["remote1_mask"]["all_required_supported"]
    assert data["register_capability_evidence"]["remote3_mask"]["all_required_supported"]


def test_missing_or_stale_safety_measurement_blocks_readiness_with_specific_status():
    now = datetime.now(timezone.utc)
    stale = (now - timedelta(seconds=120)).isoformat()
    frame = ready_frame(
        now, fault_indicators=channel({
            "active": [], "unknown_active": [], "read_word_count": 30,
            "coverage_complete": True}, observed_at=stale))
    report = ready_report(frame)
    assert report.overall_status == "STALE"
    codes = {blocker.code for blocker in report.blockers}
    assert "required_measurement_not_control_usable_fault_indicators" in codes
    assert "fault_information_stale" in codes
    # Missing BMS permission is never inferred from a power limit.
    missing_perm = ready_frame(now, bms_charge_permission=channel(None, quality="missing"))
    report = ready_report(missing_perm)
    assert report.overall_status in ("BLOCKED_BY_BMS", "UNKNOWN")
    assert any(blocker.code.startswith("bms_charge_permission_") for blocker in report.blockers)
    # Missing mandatory electrical measurement fails closed.
    missing_measurement = ready_frame(now, pcc_active_power_total=channel(None, quality="missing"))
    report = ready_report(missing_measurement)
    assert report.overall_status != "READY"
    assert any("pcc_active_power_total_w" in blocker.code for blocker in report.blockers)


def test_readiness_device_identity_firmware_raw_capability_and_ownership_fail_closed():
    frame = ready_frame()
    mismatch = evaluate_control_readiness(
        frame, device={"id": "other_inverter", "firmware": "V120005",
                       "transport": "remote_rtu"},
        capability_evidence=CAPS, ownership_status="simulated_exclusive",
        watchdog_status="verified", restoration_plan_status="ready")
    # Ownership evidence must belong to same device; device metadata mismatch
    # is visible in identity and ready fixture device_id remains frame identity.
    assert mismatch.identity["device_id"] == "inverter_home"
    missing_fw = ready_report(firmware="")
    assert missing_fw.overall_status != "READY"
    assert any(blocker.code == "firmware_identity_missing" for blocker in missing_fw.blockers)
    missing_caps = ready_report(capability_evidence={})
    assert missing_caps.overall_status == "UNSUPPORTED"
    assert any(blocker.category == "capability" for blocker in missing_caps.blockers)
    ownership = ready_report(ownership_status="monitoring_acquisition_active")
    assert ownership.overall_status == "BLOCKED_BY_OWNERSHIP"
    assert any(blocker.code == "control_ownership_not_exclusive"
               for blocker in ownership.blockers)
    watchdog = ready_report(watchdog_status="unverified")
    assert watchdog.overall_status != "READY"
    assert any(blocker.category == "watchdog" for blocker in watchdog.blockers)
    restoration = ready_report(restoration_plan_status="not_prepared")
    assert restoration.overall_status != "READY"
    assert any(blocker.category == "restoration" for blocker in restoration.blockers)


def test_measurement_specific_freshness_policy_classifies_display_research_control():
    policy = DEFAULT_FRESHNESS_POLICY
    now = datetime.now(timezone.utc).isoformat()
    def measurement(name, value, age_s, quality="valid"):
        return Measurement(name=name, value=value, unit="", quality=quality,
                           observed_at=now, age_s=age_s, source="test")
    fresh = policy.classify(measurement("pcc_active_power_total_w", 100, 1.0),
                            "pcc_active_power_total_w", reference_time=now)
    assert fresh.classification == FreshnessClass.CONTROL_USABLE.value
    assert fresh.usable_for_control and fresh.usable_for_research and fresh.usable_for_display
    research = policy.classify(measurement("pcc_active_power_total_w", 100, 20.0),
                               "pcc_active_power_total_w", reference_time=now)
    assert research.classification == FreshnessClass.RESEARCH_USABLE.value
    assert not research.usable_for_control and research.usable_for_research
    stale = policy.classify(measurement("pcc_active_power_total_w", 100, 400.0),
                            "pcc_active_power_total_w", reference_time=now)
    assert stale.classification == FreshnessClass.STALE.value
    assert not stale.usable_for_display
    # Slower diagnostic fault evidence has a different control deadline than
    # fast electrical data, while still being stale beyond its own tier.
    fault_research = policy.classify(measurement("fault_indicators", {}, 20.0),
                                     "fault_indicators", reference_time=now)
    assert fault_research.classification == FreshnessClass.RESEARCH_USABLE.value
    fault_control = policy.classify(measurement("fault_indicators", {}, 10.0),
                                    "fault_indicators", reference_time=now)
    assert fault_control.classification == FreshnessClass.CONTROL_USABLE.value
    static = policy.classify(measurement("battery_configured_charge_limit_a", 35, 86400.0),
                             "battery_configured_charge_limit_a", reference_time=now)
    assert static.usable_for_control
    unsupported = policy.classify(measurement("battery_charge_limit_w", None, 0.0,
                                              quality="unsupported"),
                                  "battery_charge_limit_w", reference_time=now)
    assert unsupported.classification == FreshnessClass.UNSUPPORTED.value
    missing = policy.classify(measurement("battery_charge_limit_w", None, None,
                                          quality="missing"),
                              "battery_charge_limit_w", reference_time=now)
    assert missing.classification == FreshnessClass.UNKNOWN.value
    no_timestamp = policy.classify(
        Measurement(name="pcc_active_power_total_w", value=100, unit="W",
                    quality="valid", source="test"),
        "pcc_active_power_total_w", reference_time=now)
    assert no_timestamp.classification == FreshnessClass.UNKNOWN.value


def test_fault_and_bms_alarm_classification_preserves_unknown_and_stale():
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    def frame_with(**overrides):
        return ready_frame(now, **overrides)
    freshness = DEFAULT_FRESHNESS_POLICY
    clean = frame_with()
    result = classify_fault_status(clean, freshness.evaluate_frame(clean))
    assert result["status"] == "confirmed_fault_free"
    active = frame_with(fault_indicators=channel({
        "active": [{"fault_number": 1, "name": "GridOVP"}],
        "unknown_active": [], "read_word_count": 30, "coverage_complete": True},
        observed_at=stamp))
    assert classify_fault_status(active, freshness.evaluate_frame(active))["status"] == "confirmed_fault"
    unresolved = frame_with(fault_indicators=channel({
        "active": [], "unknown_active": [{"fault_number": 999, "bit": 3}],
        "read_word_count": 30, "coverage_complete": True}, observed_at=stamp))
    result = classify_fault_status(unresolved, freshness.evaluate_frame(unresolved))
    assert result["status"] == "unknown_fault_status"
    assert result["unknown_active"]
    partial = frame_with(fault_indicators=channel({
        "active": [], "unknown_active": [], "read_word_count": 12,
        "coverage_complete": False}, observed_at=stamp))
    assert classify_fault_status(partial, freshness.evaluate_frame(partial))["status"] == "unknown_fault_status"
    stale = frame_with(fault_indicators=channel({
        "active": [], "unknown_active": [], "read_word_count": 30,
        "coverage_complete": True},
        observed_at=(now - timedelta(seconds=60)).isoformat()))
    assert classify_fault_status(stale, freshness.evaluate_frame(stale))["status"] == "stale_fault_information"
    unsupported = frame_with(fault_indicators=channel(None, quality="unsupported",
                                                      observed_at=stamp))
    assert classify_fault_status(unsupported, freshness.evaluate_frame(unsupported))["status"] == "unsupported_fault_information"
    raw = frame_with(bms_protection_state=channel(None, quality="missing"),
                     bms_alarm_raw=channel({"protection_words": {"bms_protection_0": [0]}},
                                           observed_at=stamp))
    result = classify_bms_alarm_status(raw, freshness.evaluate_frame(raw))
    assert result["status"] == "unknown"
    assert result["bit_meanings_status"] == "unresolved"
    clear = classify_bms_alarm_status(clean, freshness.evaluate_frame(clean))
    assert clear["status"] == "confirmed_clear"
    faulted = frame_with(bms_protection_state=channel({"status": "active"}))
    assert classify_bms_alarm_status(faulted, freshness.evaluate_frame(faulted))["status"] == "confirmed_fault"


def test_dynamic_bms_power_derivation_requires_verified_semantics_and_timestamps():
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    verified = derive_battery_power_limit(
        20.0, 400.0, current_observed_at=stamp, voltage_observed_at=stamp,
        reference_time=stamp, semantics_verified=True,
        voltage_boundary_verified=True, units_verified=True, safety_factor=0.9)
    assert verified["raw_product_w"] == 8000.0
    assert verified["conservative_power_limit_w"] == 7200.0
    assert verified["usable_for_control"] is True
    assert verified["validation_status"] == "verified_derived_candidate"
    unverified = derive_battery_power_limit(
        20.0, 400.0, current_observed_at=stamp, voltage_observed_at=stamp,
        reference_time=stamp)
    assert unverified["usable_for_control"] is False
    assert unverified["conservative_power_limit_w"] == 7200.0
    assert unverified["validation_status"] == "derived_candidate_semantics_unverified"
    assert "current_limit_semantics_unverified" in unverified["reasons"]
    skew = derive_battery_power_limit(
        20.0, 400.0,
        current_observed_at=stamp,
        voltage_observed_at=(now - timedelta(seconds=30)).isoformat(),
        reference_time=stamp, semantics_verified=True,
        voltage_boundary_verified=True, units_verified=True)
    assert skew["usable_for_control"] is False
    assert skew["validation_status"] == "timestamps_not_contemporaneous"
    missing = derive_battery_power_limit(
        None, 400.0, current_observed_at=stamp, voltage_observed_at=stamp,
        reference_time=stamp)
    assert missing["usable_for_control"] is False
    # Current-limit evidence in a frame must stay a non-control-usable candidate
    # when authoritative BMS power limits are missing.
    frame = ready_frame(
        now, battery_charge_limit_w=channel(None, quality="missing"),
        battery_discharge_limit_w=channel(None, quality="missing"),
        battery_charge_limit_a=channel(10.0, unit="A", observed_at=stamp),
        battery_discharge_limit_a=channel(10.0, unit="A", observed_at=stamp))
    bms = evaluate_bms(frame, DEFAULT_FRESHNESS_POLICY.evaluate_frame(frame))
    assert bms["charge_limit"]["usable_for_control"] is False
    assert bms["charge_limit"]["status"] == "candidate_unverified"
    assert bms["charge_limit"]["derived_candidate"]["conservative_power_limit_w"] > 0
    assert bms["charge_permission"]["status"] == "permitted"
    # Configured inverter-held limit is kept separate from dynamic permission.
    frame2 = ready_frame(
        now, battery_charge_limit_w=channel(None, quality="missing"),
        battery_configured_charge_limit_a=channel(35.0, unit="A"))
    bms2 = evaluate_bms(frame2, DEFAULT_FRESHNESS_POLICY.evaluate_frame(frame2))
    assert bms2["charge_limit"]["configured_context"]["value_a"] == 35.0
    assert bms2["charge_limit"]["usable_for_control"] is False


# ---- command model, encoding, allowlist, authorization ---------------------

def test_command_encoding_vectors_validation_and_restricted_allowlist():
    plan = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=0, blo_w=100, bup_w=100)
    assert plan.raw_encoded_words == [0x0000, 0x0000, 0x0000, 0x0064, 0x0000, 0x0064]
    assert plan.executable is False and plan.physical_transmission is False
    assert plan.prepared_only is True
    assert decode_plan_readback(plan) == {"gdes_w": 0, "blo_w": 100, "bup_w": 100}
    vectors = {100: [0x0000, 0x0064], -100: [0xFFFF, 0xFF9C],
               500: [0x0000, 0x01F4], -500: [0xFFFF, 0xFE0C]}
    for value, words in vectors.items():
        gdes_plan = prepare_command_plan(
            CommandType.PREPARE_GDES, device_id="inverter_home",
            firmware="V120005", transport="remote_rtu", gdes_w=value)
        assert gdes_plan.raw_encoded_words == words
        assert gdes_plan.function_code == 16
        assert gdes_plan.executable is False
    with pytest.raises(ValueError):
        prepare_combined_passive_plan(
            device_id="inverter_home", gdes_w=0, blo_w=200, bup_w=100)
    for bad in (10.5, True, 2147483648, -2147483649, "100"):
        with pytest.raises(ValueError):
            prepare_command_plan(CommandType.PREPARE_GDES,
                                 device_id="inverter_home", gdes_w=bad)
    with pytest.raises(ValueError):
        validate_reviewed_write_target(0x1000, 1, 16)
    with pytest.raises(ValueError):
        validate_reviewed_write_target(0x118D, 2, 16)
    with pytest.raises(ValueError):
        validate_reviewed_write_target(0x1110, 3, 16)
    with pytest.raises(ValueError):
        validate_reviewed_write_target(0x1110, 1, 3)
    with pytest.raises(ValueError):
        validate_reviewed_write_target(0x1110, 1, 4)
    fc06 = validate_reviewed_write_target(0x1110, 1, 6)
    assert fc06["allowed_target"] is True and fc06["executable"] is False
    assert "fc06_not_documented_as_supported_for_i32_or_grouped_block" in fc06["reasons"]
    assert "manufacturer_write_function_code_not_explicitly_documented" in plan.disallowed_reasons
    assert "passive_mode_activation_sequence_unverified" in plan.disallowed_reasons


def test_all_initial_command_types_and_restoration_order_are_prepared_only():
    common = {"device_id": "inverter_home", "firmware": "V120005",
              "transport": "remote_rtu"}
    read_plan = prepare_command_plan(
        CommandType.READ_CURRENT_CONTROL_CONFIGURATION, **common)
    assert read_plan.function_code == 3 and read_plan.read_only is True
    assert read_plan.physical_transmission is False
    assert len(read_plan.write_group["registers"]) >= 10
    for command, kwargs in [
        (CommandType.PREPARE_BLO, {"blo_w": 100}),
        (CommandType.PREPARE_BUP, {"bup_w": 100}),
        (CommandType.PREPARE_WATCHDOG_CONFIGURATION,
         {"timeout_s": 300, "timeout_action": 1}),
        (CommandType.PREPARE_FALLBACK_CONFIGURATION,
         {"timeout_s": 300, "timeout_action": 0}),
        (CommandType.PREPARE_OPERATING_MODE_TRANSITION, {"mode": 3}),
    ]:
        plan = prepare_command_plan(command, **common, **kwargs)
        assert plan.executable is False
        assert plan.physical_transmission is False
        assert plan.required_authorization["physical_write_authorized"] is False
        assert plan.timeout_policy["blind_retry"] is False
    with pytest.raises(ValueError):
        prepare_command_plan(CommandType.PREPARE_OPERATING_MODE_TRANSITION,
                             **common, mode=2)
    original = {
        "energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 0, "bup_w": 0}
    restore = prepare_command_plan(
        CommandType.PREPARE_RESTORE_ORIGINAL_CONFIGURATION,
        **common, original_configuration=original)
    assert restore.executable is False
    assert [step["order"] for step in restore.steps] == [1, 2, 3]
    assert [step["address"] for step in restore.steps] == [0x1184, 0x1187, 0x1110]
    with pytest.raises(ValueError):
        prepare_command_plan(
            CommandType.PREPARE_RESTORE_ORIGINAL_CONFIGURATION, **common,
            original_configuration=None)


# ---- ownership, gateway authorization, rate limiting -----------------------

def test_control_ownership_rejects_competing_controllers_and_monitor_conflict():
    registry = ControlOwnershipRegistry()
    monitor = registry.acquire("inverter_home", READ_ONLY_MONITORING,
                               owner_id="monitor", ttl_s=30)
    with pytest.raises(ControlOwnershipError):
        registry.acquire("inverter_home", SIMULATED_CONTROL,
                         owner_id="controller", monitor_owns_channel=True)
    registry.release(monitor)
    lease = registry.acquire("inverter_home", SIMULATED_CONTROL,
                             owner_id="controller", session_id="s1", ttl_s=30)
    with pytest.raises(ControlOwnershipError):
        registry.acquire("inverter_home", SIMULATED_CONTROL,
                         owner_id="controller-2", session_id="s2", ttl_s=30)
    with pytest.raises(ControlOwnershipError):
        registry.acquire("inverter_home", READ_ONLY_MONITORING,
                         owner_id="diagnostic", ttl_s=30)
    with pytest.raises(ControlOwnershipError):
        registry.acquire("inverter_home", PHYSICAL_COMMAND,
                         owner_id="physical", operator_authorization_id=None,
                         ttl_s=30)
    registry.assert_active(lease, device_id="inverter_home",
                           allowed_modes={SIMULATED_CONTROL})
    registry.release(lease)
    with pytest.raises(ControlOwnershipError):
        registry.assert_active(lease, device_id="inverter_home")
    # A physical request is rejected while the normal monitor owns the channel.
    with pytest.raises(ControlOwnershipError):
        registry.acquire("inverter_home", PHYSICAL_COMMAND,
                         owner_id="physical", operator_authorization_id="auth-1",
                         monitor_owns_channel=True, ttl_s=30)


def _gateway_fixture():
    now = datetime.now(timezone.utc)
    registry = ControlOwnershipRegistry()
    lease = registry.acquire("inverter_home", SIMULATED_CONTROL,
                             owner_id="controller", session_id="s1", ttl_s=60)
    grant = WriteAuthorizationGrant(
        grant_id="g1", device_id="inverter_home", slave_id=1,
        session_id="s1", function_codes=(16,),
        register_ranges=((0x1187, 6),),
        value_ranges={"gdes_w": (-500, 500), "blo_w": (-500, 500),
                      "bup_w": (-500, 500)},
        issued_at=(now - timedelta(minutes=1)).isoformat(),
        expires_at=(now + timedelta(minutes=5)).isoformat(),
        max_commands=2, max_rate_per_minute=2,
        operator="operator", experiment_id="exp")
    credential = WriteCredential(key_id="write-key", scope=WRITE_CREDENTIAL_SCOPE,
                                 secret="write-secret")
    gateway = SimulatedWriteGateway(registry)
    plan = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=0, blo_w=100, bup_w=100)
    return now, registry, lease, grant, credential, gateway, plan


def test_gateway_authorization_requires_write_credential_grant_range_rate_ownership_and_nonce():
    now, registry, lease, grant, credential, gateway, plan = _gateway_fixture()
    read_credential = WriteCredential("read-key", "read_only", "read-secret")
    decision = gateway.submit(
        plan, grant=grant, credential=read_credential,
        presented_secret="read-secret", ownership_lease=lease,
        nonce="n0", slave_id=1, now=now.isoformat())
    assert not decision.accepted
    assert decision.reason == "read_credential_cannot_authorize_write"
    accepted = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n1", slave_id=1, now=now.isoformat())
    assert accepted.accepted and not accepted.physical_transmission
    replay = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n1", slave_id=1, now=now.isoformat())
    assert not replay.accepted and replay.reason == "missing_or_replayed_nonce"
    wrong_slave = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n3", slave_id=2, now=now.isoformat())
    assert not wrong_slave.accepted and wrong_slave.reason == "device_or_slave_not_authorized"
    # Wrong register range in a different plan is rejected.
    other = prepare_command_plan(
        CommandType.PREPARE_WATCHDOG_CONFIGURATION,
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        timeout_s=60, timeout_action=1)
    rejected_range = gateway.submit(
        other, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n4", slave_id=1, now=now.isoformat())
    assert not rejected_range.accepted and rejected_range.reason == "register_range_not_authorized"
    # Out-of-range value.
    out_of_range = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=0, blo_w=100, bup_w=900)
    rejected_value = gateway.submit(
        out_of_range, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n5", slave_id=1, now=now.isoformat())
    assert not rejected_value.accepted and rejected_value.reason == "value_outside_authorized_range"
    # Expired grant.
    expired_grant = WriteAuthorizationGrant(**{
        **grant.__dict__, "expires_at": (now - timedelta(seconds=1)).isoformat()})
    expired = gateway.submit(
        plan, grant=expired_grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n6", slave_id=1, now=now.isoformat())
    assert not expired.accepted and expired.reason == "write_grant_expired_or_invalid"
    # Session budget exhausted after two accepted commands (n1 + one more).
    second = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n7", slave_id=1, now=now.isoformat())
    assert second.accepted
    third = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n8", slave_id=1, now=now.isoformat())
    assert not third.accepted and third.reason == "session_command_budget_exhausted"


def test_gateway_rejects_revoked_or_physical_mode_and_allows_simulation_only():
    now, registry, lease, grant, credential, gateway, plan = _gateway_fixture()
    # A physical-category lease is rejected by the Phase 4 simulation gateway.
    physical_registry = ControlOwnershipRegistry()
    physical_lease = physical_registry.acquire(
        "inverter_home", PHYSICAL_COMMAND, owner_id="physical",
        operator_authorization_id="auth-1", ttl_s=60)
    gateway.ownership = physical_registry
    decision = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=physical_lease,
        nonce="n9", slave_id=1, now=now.isoformat())
    assert not decision.accepted
    assert decision.reason == "physical_ownership_forbidden_phase4_simulation_only"
    revoked = WriteAuthorizationGrant(**{**grant.__dict__, "revoked": True})
    gateway2 = SimulatedWriteGateway(registry)
    rejected = gateway2.submit(
        plan, grant=revoked, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="n10", slave_id=1, now=now.isoformat())
    assert not rejected.accepted and rejected.reason == "write_grant_revoked"


def test_write_rate_limiter_suppresses_duplicates_and_enforces_frequency_and_budget():
    limiter = WriteRateLimiter(WriteRatePolicy(
        min_command_interval_s=5.0, max_commands_per_minute=2,
        max_session_commands=3, target_change_threshold_w=10.0))
    plan = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=0, blo_w=100, bup_w=100)
    first = limiter.check_and_record(plan, now=100.0, session_id="s1")
    assert first["allowed"] and first["recorded"]
    too_soon = limiter.evaluate(plan, now=101.0, session_id="s1")
    assert not too_soon["allowed"]
    assert "minimum_command_interval_not_elapsed" in too_soon["reasons"]
    duplicate = limiter.evaluate(plan, now=110.0, session_id="s1")
    assert not duplicate["allowed"] and duplicate["duplicate_suppressed"]
    changed_small = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=5, blo_w=105, bup_w=105)
    subthreshold = limiter.evaluate(changed_small, now=110.0, session_id="s1")
    assert not subthreshold["allowed"] and subthreshold["duplicate_suppressed"]
    changed = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=20, blo_w=120, bup_w=120)
    second = limiter.check_and_record(changed, now=120.0, session_id="s1")
    assert second["allowed"]
    third = limiter.check_and_record(changed, now=130.0, session_id="s1")
    assert not third["allowed"]
    assert ("duplicate_or_subthreshold_change_suppressed" in third["reasons"]
            or "max_commands_per_minute_exceeded" in third["reasons"])
    high_frequency = WriteRateLimiter(WriteRatePolicy(min_command_interval_s=0.5))
    decision = high_frequency.evaluate(plan, now=100.0, session_id="s")
    assert not decision["allowed"]
    assert "unresolved_endurance_forbids_high_frequency" in decision["reasons"]


# ---- state machine, watchdog, reconciliation, restoration -----------------

def test_state_machine_requires_all_stages_and_exposes_failure_states():
    sm = ControlSessionStateMachine(simulated_only=True, session_id="sim")
    assert sm.state == ControlSessionState.DISABLED
    sm.start_preflight({"overall_status": "BLOCKED_BY_BMS",
                        "blockers": [{"code": "bms_limit"}]})
    assert sm.state == ControlSessionState.FAULT
    sm2 = ControlSessionStateMachine(simulated_only=True, session_id="sim2")
    sm2.evidence["device_id"] = "inverter_home"
    assert sm2.start_preflight({"overall_status": "READY"}) == ControlSessionState.READY
    with pytest.raises(InvalidStateTransition):
        sm2.arm(make_authorization(), ownership_acquired=False)
    assert sm2.state == ControlSessionState.READY
    sm2.arm(make_authorization(), ownership_acquired=True)
    assert sm2.state == ControlSessionState.ARMED
    sm2.begin_activation()
    sm2.record_transmission({"outcome": "accepted", "physical_transmission": False})
    with pytest.raises(InvalidStateTransition):
        sm2.complete_activation()  # no readback/state proof
    sm2.record_readback(matched=True, expected={"a": 1}, observed={"a": 1})
    with pytest.raises(InvalidStateTransition):
        sm2.complete_activation()  # no independent state confirmation
    sm2.confirm_operating_state(confirmed=True, evidence={"operating_state": 2})
    assert sm2.complete_activation() == ControlSessionState.ACTIVE
    sm2.begin_restoring({"snapshot": "orig"})
    sm2.record_restoration_step(True, {"step": 1})
    with pytest.raises(InvalidStateTransition):
        sm2.complete_restoration(autonomous_confirmed=False)
    assert sm2.state == ControlSessionState.RESTORATION_FAILED
    # Physical transmission is rejected explicitly by the state machine.
    sm3 = ControlSessionStateMachine(session_id="sim3")
    sm3.evidence["device_id"] = "inverter_home"
    sm3.start_preflight({"overall_status": "READY"})
    sm3.arm(make_authorization(), ownership_acquired=True)
    sm3.begin_activation()
    with pytest.raises(InvalidStateTransition):
        sm3.record_transmission({"outcome": "accepted", "physical_transmission": True})
    assert sm3.state == ControlSessionState.FAULT
    assert sm3.history[-1]["detail"]["reason"] == "physical_transmission_forbidden"
    with pytest.raises(ValueError):
        ControlSessionStateMachine(simulated_only=False)
    # Authorization expiry is an explicit failure state.
    sm4 = ControlSessionStateMachine(session_id="sim4")
    sm4.evidence["device_id"] = "inverter_home"
    sm4.start_preflight({"overall_status": "READY"})
    expired = make_authorization(
        issued_at="2000-01-01T00:00:00+00:00",
        expires_at="2000-01-01T00:01:00+00:00")
    with pytest.raises(InvalidStateTransition):
        sm4.arm(expired, ownership_acquired=True)
    assert sm4.state == ControlSessionState.AUTHORIZATION_EXPIRED


def test_simulated_watchdog_disable_timeout_fallbacks_and_controller_loss():
    disabled = SimulatedWatchdog(timeout_s=0, fallback_action=0, clock=lambda: 0.0)
    disabled.arm(0.0)
    assert disabled.tick(1000.0) is None
    standby = SimulatedWatchdog(timeout_s=10, fallback_action=0,
                                clock=lambda: 0.0, previous_storage_mode=0)
    standby.arm(0.0)
    standby.heartbeat(5.0)
    assert standby.tick(14.9) is None
    event = standby.tick(15.0)
    assert event["event"] == "timeout_fallback"
    assert event["destination"] == "standby"
    assert event["physical_behaviour_unverified"] is True
    restore = SimulatedWatchdog(timeout_s=10, fallback_action=1,
                                clock=lambda: 0.0, previous_storage_mode=2)
    restore.arm(0.0)
    event = restore.tick(10.0)
    assert event["destination"] == "previous_energy_storage_mode"
    assert event["resulting_mode"] == 2
    lost = SimulatedWatchdog(timeout_s=10, fallback_action=1, clock=lambda: 0.0)
    lost.arm(0.0)
    assert lost.expire_controller()["event"] == "controller_lost"
    assert not lost.active
    with pytest.raises(ValueError):
        SimulatedWatchdog(timeout_s=-1)
    with pytest.raises(ValueError):
        SimulatedWatchdog(timeout_s=10, fallback_action=2)


def test_command_reconciliation_delayed_updates_mismatch_timeout_and_no_blind_retry():
    plan = prepare_combined_passive_plan(
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        gdes_w=0, blo_w=100, bup_w=100)
    delayed = SimulatedRegisterBank(delay_readback_writes=2,
                                    apply_physical_effect=True)
    executor = SimulatedCommandExecutor(delayed, max_readback_polls=4)
    state_probe = lambda: {
        "operating_state_confirmed": delayed.physical_state["operating_state"] == 2,
        "operating_state": 2}
    feedback = lambda: {"observed": True, "consistent": True}
    ok = executor.execute(plan, authorized=True, state_probe=state_probe,
                          physical_feedback_probe=feedback)
    assert ok["status"] == "simulated_verified"
    assert all(ok["stages"].values())
    clamp = SimulatedRegisterBank(clamp_overrides={"bup_w": 200})
    clamped = SimulatedCommandExecutor(clamp).execute(
        plan, authorized=True, state_probe=lambda: {"operating_state_confirmed": True})
    assert clamped["status"] == "readback_mismatch"
    assert clamped["stages"]["register_readback_matched"] is False
    timeout = SimulatedRegisterBank(fault_mode="timeout_unknown_execution",
                                    apply_before_timeout=True)
    timed = SimulatedCommandExecutor(timeout).execute(
        plan, authorized=True, state_probe=lambda: {"operating_state_confirmed": True})
    assert timed["status"] == "timeout_unknown_execution_outcome"
    assert timed["timeout_outcome_unknown"] is True
    assert timed["retry_performed"] is False
    assert timed["blind_retry_prohibited"] is True
    exception = SimulatedRegisterBank(fault_mode="modbus_exception")
    exc = SimulatedCommandExecutor(exception).execute(plan, authorized=True)
    assert exc["status"] == "modbus_exception" and exc["exception_code"] == 2
    malformed = SimulatedRegisterBank(fault_mode="malformed_response")
    bad = SimulatedCommandExecutor(malformed).execute(plan, authorized=True)
    assert bad["status"] == "malformed_response"
    no_state = SimulatedCommandExecutor(SimulatedRegisterBank()).execute(plan, authorized=True)
    assert no_state["status"] == "state_not_confirmed"
    inconsistent = SimulatedCommandExecutor(SimulatedRegisterBank()).execute(
        plan, authorized=True, state_probe=lambda: {"operating_state_confirmed": True},
        physical_feedback_probe=lambda: {"observed": True, "consistent": False})
    assert inconsistent["status"] == "inconsistent_physical_measurements"
    unauthorized = SimulatedCommandExecutor(SimulatedRegisterBank()).execute(
        plan, authorized=False)
    assert unauthorized["status"] == "authorization_required"
    read_only = prepare_command_plan(
        CommandType.READ_CURRENT_CONTROL_CONFIGURATION,
        device_id="inverter_home", firmware="V120005", transport="remote_rtu")
    rejected = SimulatedCommandExecutor(SimulatedRegisterBank()).execute(
        read_only, authorized=True)
    assert rejected["status"] == "invalid_plan"


def test_mode_only_self_use_restoration_plan_and_verification():
    bank = SimulatedRegisterBank(registers={0x1110: 3, 0x1184: 0, 0x1185: 0})
    bank.set_i32(0x1187, 0)
    bank.set_i32(0x1189, 100)
    bank.set_i32(0x118B, 400)
    snapshot = capture_original_configuration(
        bank.read_configuration(), device_id="inverter_lab",
        firmware="V112351", restoration_destination="mode_only_self_use")
    plan = build_restoration_plan(snapshot, planned_changes=[
        {"energy_storage_mode": 0}, {"bup_w": 300}])
    assert plan["restoration_destination"] == "mode_only_self_use"
    assert plan["mode_only_self_use"] is True
    assert plan["expected_readback"] == {"energy_storage_mode": 0}
    assert "timeout_s" not in plan["expected_readback"]
    assert "gdes_w" not in plan["expected_readback"]
    assert [step["registers"] for step in plan["required_restoration_order"]] == [
        "0x1110 length 1"]
    assert plan["required_restoration_order"][0]["expected_readback"] == {
        "energy_storage_mode": 0}
    assert plan["required_restoration_order"][0]["address"] == 0x1110

    with pytest.raises(ValueError):
        build_restoration_plan(snapshot, restoration_destination="bogus")

    # Change the Passive schedule and timeout-independent state; mode-only
    # restoration writes ONLY 0x1110=0 and leaves schedule untouched.
    bank.set_i32(0x1187, 25)
    bank.set_i32(0x1189, 0)
    bank.set_i32(0x118B, 200)
    bank.exchanges.clear()
    restored = simulate_restoration(snapshot, bank)
    assert restored["verified"] is True
    assert restored["status"] == "restored_verified"
    assert restored["restoration_destination"] == "mode_only_self_use"
    assert restored["physical_transmission"] is False
    accepted = [item for item in bank.exchanges
                if item.get("function_code") == 16 and
                item.get("outcome") == "accepted"]
    assert [(item["address"], item["words"]) for item in accepted] == [
        (0x1110, [0])]
    configuration = bank.read_configuration()
    assert configuration["energy_storage_mode"] == 0
    assert (configuration["gdes_w"], configuration["blo_w"],
            configuration["bup_w"]) == (25, 0, 200)
    assert configuration["timeout_s"] == 0
    assert configuration["timeout_action"] == 0

    # Captured-original default behaviour remains unchanged (all three blocks).
    default_snapshot = capture_original_configuration(
        bank.read_configuration(), device_id="inverter_lab",
        firmware="V112351")
    default_plan = build_restoration_plan(default_snapshot)
    assert default_plan["restoration_destination"] == "captured_original"
    assert [step["registers"] for step in
            default_plan["required_restoration_order"]] == [
        "0x1184 length 2", "0x1187 length 6", "0x1110 length 1"]
    assert "timeout_s" in default_plan["expected_readback"]
    assert "gdes_w" in default_plan["expected_readback"]


def test_restoration_snapshot_plan_and_simulated_restore_success_and_failure():
    bank = SimulatedRegisterBank()
    snapshot = capture_original_configuration(
        bank.read_configuration(), device_id="inverter_home",
        firmware="V120005", provenance={"test": True})
    assert snapshot.energy_storage_mode == 0
    assert snapshot.passive_timeout_s == 0
    plan = build_restoration_plan(snapshot, planned_changes=[
        {"energy_storage_mode": 3}, {"bup_w": 100}])
    assert plan["expected_restored_operating_state"] == 2
    assert len(plan["required_restoration_order"]) == 3
    assert plan["physical_transmission"] is False
    assert "not a substitute" in plan["software_rollback_disclaimer"]
    with pytest.raises(ValueError):
        capture_original_configuration({"energy_storage_mode": 0},
                                       device_id="inverter_home", firmware="V120005")
    # Change registers, then restore and verify.
    bank.apply_simulated_write(address=0x1187, function_code=16,
                               words=[0, 0, 0, 100, 0, 100], plan=None)
    bank.apply_simulated_write(address=0x1110, function_code=16,
                               words=[3], plan=None)
    restored = simulate_restoration(snapshot, bank)
    assert restored["verified"] is True
    assert restored["status"] == "restored_verified"
    assert restored["physical_transmission"] is False
    assert bank.read_configuration()["energy_storage_mode"] == 0
    bank.fault_mode = "communication_lost"
    failed = simulate_restoration(snapshot, bank)
    assert failed["verified"] is False
    assert failed["status"] == "restoration_failed"


# ---- audit, end-to-end simulation and separation ---------------------------

def test_control_audit_store_redacts_secrets_and_detects_tampering(tmp_path):
    store = ControlAuditStore(tmp_path / "control-audit.sqlite")
    try:
        session = store.begin_session(
            device_id="inverter_home", firmware="V120005",
            operator="operator", authorization={
                "authorization_id": "auth-1", "token": "do-not-log",
                "physical_transmission": False})
        stored = store.session(session)
        assert stored["authorization"]["token"] == "[REDACTED]"
        store.record_event(session, "prepared", {
            "command": "test", "secret_value": "hidden",
            "physical_transmission": False})
        with pytest.raises(ValueError):
            store.record_event(session, "bad", {"physical_transmission": True})
        with pytest.raises(ValueError):
            store.record_event(session, "bad_kind",
                               {"record_kind": "ems_shadow_decision"})
        plan = prepare_combined_passive_plan(
            device_id="inverter_home", firmware="V120005",
            transport="remote_rtu", gdes_w=0, blo_w=100, bup_w=100)
        store.record_command(session, command=plan,
                             validation_result={"valid": True},
                             simulated_transmission_result={
                                 "accepted": True, "physical_transmission": False},
                             simulated_readback={"bup_w": 100},
                             state_transitions=[{"to": "ACTIVATING"}])
        store.finish_session(session, status="completed")
        assert store.verify_chain(session) is True
        events = store.events(session)
        assert all(event["payload"]["physical_transmission"] is False
                   for event in events)
        assert events[0]["payload"]["secret_value"] == "[REDACTED]"
        assert store.commands(session)[0]["physical_transmission"] is False
        assert store.commands(session)[0]["payload"]["record_kind"] == "simulated_control_command"
        # Tampering a stored event breaks the chain.
        store.db.execute(
            "UPDATE control_audit_events SET payload_json=? WHERE sequence=1",
            (json.dumps({"physical_transmission": False, "tampered": True}),))
        store.db.commit()
        assert store.verify_chain(session) is False
    finally:
        store.close()


def _sim_session(tmp_path, **kwargs):
    frame = kwargs.pop("frame", None) or ready_frame()
    bank = kwargs.pop("bank", None) or SimulatedRegisterBank()
    snapshot = kwargs.pop("snapshot", None)
    if snapshot is None:
        snapshot = capture_original_configuration(
            bank.read_configuration(), device_id="inverter_home",
            firmware="V120005")
    audit = ControlAuditStore(tmp_path / "control-audit.sqlite")
    watchdog = kwargs.pop("watchdog", None)
    if watchdog is None:
        watchdog = SimulatedWatchdog(timeout_s=60, fallback_action=1,
                                     clock=lambda: 1000.0)
    session = SimulatedControlSession(
        frame=frame, device_id="inverter_home", firmware="V120005",
        transport="remote_rtu", capability_evidence=CAPS,
        operator_authorization=kwargs.pop("auth") if "auth" in kwargs else make_authorization(),
        ownership_registry=kwargs.pop("ownership_registry", ControlOwnershipRegistry()),
        rate_limiter=kwargs.pop("rate_limiter", WriteRateLimiter(WriteRatePolicy(
            min_command_interval_s=5.0))),
        audit_store=audit, simulated_device=bank, watchdog=watchdog,
        snapshot=snapshot, **kwargs)
    return session, audit, bank


def test_complete_simulated_control_session_and_failure_scenarios(tmp_path):
    session, audit, bank = _sim_session(tmp_path / "happy")
    result = session.run(target={"gdes_w": 0, "blo_w": 100, "bup_w": 100},
                         enter_passive=True)
    try:
        assert result["status"] == "COMPLETED_AUTONOMOUS", result
        assert result["state"] == "AUTONOMOUS"
        assert result["audit_chain_valid"] is True
        assert result["physical_transmission"] is False
        assert len(result["commands"]) == 3
        assert all(command["physical_transmission"] is False
                   for command in result["commands"])
        assert all(command["execution"]["status"] == "simulated_verified"
                   for command in result["commands"])
        assert bank.read_configuration()["energy_storage_mode"] == 0
        audit_session = result["audit_session_id"]
        assert audit.commands(audit_session)
        assert audit.verify_chain(audit_session)
        transitions = [event["action"] for event in result["state_history"]]
        assert "armed" in transitions and "activated" in transitions
        assert "restored_autonomous" in transitions
    finally:
        audit.close()
    for scenario, expected in [
        ("timeout", "COMMUNICATION_LOST"),
        ("modbus_exception", "FAULT"),
        ("malformed_response", "FAULT"),
        ("readback_mismatch", "READBACK_MISMATCH"),
        ("unexpected_state", "FAULT"),
        ("authorization_expired", "ARMING_REJECTED"),
        ("watchdog_timeout", "WATCHDOG_TIMEOUT"),
        ("restoration_failed", "RESTORATION_FAILED"),
    ]:
        session, audit, _bank = _sim_session(tmp_path / scenario)
        try:
            result = session.run(
                target={"gdes_w": 0, "blo_w": 100, "bup_w": 100},
                failure_scenario=scenario)
            assert result["status"] == expected, (scenario, result["status"], result)
            assert result["physical_transmission"] is False
            assert result["state"] == expected if expected in {
                "COMMUNICATION_LOST", "READBACK_MISMATCH", "AUTHORIZATION_EXPIRED",
                "WATCHDOG_TIMEOUT", "RESTORATION_FAILED"} else True
            if scenario == "timeout":
                assert result["commands"][0]["execution"]["retry_performed"] is False
                assert result["commands"][0]["execution"]["timeout_outcome_unknown"] is True
        finally:
            audit.close()


def test_simulated_session_blocks_on_readiness_and_ownership_conflict(tmp_path):
    now = datetime.now(timezone.utc)
    stale = ready_frame(now, fault_indicators=channel({
        "active": [], "unknown_active": [], "read_word_count": 30,
        "coverage_complete": True},
        observed_at=(now - timedelta(seconds=120)).isoformat()))
    session, audit, _bank = _sim_session(tmp_path / "stale", frame=stale)
    try:
        result = session.run()
        assert result["status"] == "STALE"
        assert result["physical_transmission"] is False
        assert session.state_machine.state == ControlSessionState.FAULT
    finally:
        audit.close()
    registry = ControlOwnershipRegistry()
    registry.acquire("inverter_home", READ_ONLY_MONITORING, owner_id="monitor", ttl_s=60)
    session, audit, _bank = _sim_session(tmp_path / "conflict",
                                          ownership_registry=registry)
    try:
        result = session.run()
        assert result["status"] == "BLOCKED_BY_OWNERSHIP"
        assert result["physical_transmission"] is False
    finally:
        audit.close()


def test_control_package_is_transport_free_and_has_no_physical_write_path():
    control_dir = ROOT / "src/ari_sofar/control"
    forbidden_imports = (
        "ari_sofar.transport", "ari_sofar.acquisition", "ari_sofar.gateway",
        "socket", "pyserial", "serial", "pymodbus", "http.client",
        "urllib.request", "subprocess",
    )
    forbidden_attributes = {
        "write_holding_register", "write_multiple_registers", "write_registers",
        "write_coil", "write_single_register",
    }
    checked = 0
    for path in sorted(control_dir.glob("*.py")):
        if path.name == "api.py":
            # Web JSON response layer only; still must not import transport.
            pass
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(alias.name == item or alias.name.startswith(item + ".")
                                   for item in forbidden_imports), (path, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not any(module == item or module.startswith(item + ".")
                               for item in forbidden_imports), (path, module)
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute):
                    assert func.attr not in forbidden_attributes, (path, func.attr)
                elif isinstance(func, ast.Name):
                    assert func.id not in forbidden_attributes, (path, func.id)
        checked += 1
    assert checked >= 10


def test_control_readiness_api_is_get_only_read_only_and_locked(tmp_path):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from ari_sofar.devices import Settings
    from ari_sofar.web.application import create_app
    from test_ems_runtime import (BASE_TIME, CATALOGUE, build_production_db,
                                  synthetic_device)
    production = tmp_path / "production.sqlite"
    home = synthetic_device("inverter_home", "ARI synthetic")
    build_production_db(production, [home], offsets=(0, 1), start=BASE_TIME)
    before_size = production.stat().st_size
    settings = Settings(str(production),
                        str(ROOT / "registers/sofar_hyd_g3.toml"), (home,))
    app = create_app(settings, {home.id: CATALOGUE}, str(production),
                     start_workers=False)

    async def scenario():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            for path in (
                    f"/api/v1/ems/devices/{home.id}/control-readiness",
                    f"/api/v1/control/readiness/{home.id}"):
                response = await client.get(path)
                assert response.status == 200
                data = await response.json()
                assert data["contract"] == "ems_control_readiness_v1"
                assert data["physical_control_locked"] is True
                assert data["physical_write_authorized"] is False
                assert data["physical_transmission"] is False
                assert data["device_id"] == home.id
                assert data["overall_status"] != "READY"
                assert data["persisted_evidence_read_only"] is True
                assert "measurement_freshness" in data and "blockers" in data
                assert "battery_charge_limit_w" in data["measurement_freshness"]
            assert (await client.post(
                f"/api/v1/ems/devices/{home.id}/control-readiness")).status == 405
            assert (await client.put(
                f"/api/v1/control/readiness/{home.id}")).status == 405
            assert (await client.get(
                "/api/v1/ems/devices/unknown/control-readiness")).status == 404
            # No control/write endpoint was added.
            assert (await client.post("/api/v1/control/write")).status == 404
        finally:
            await client.close()

    asyncio.run(scenario())
    assert production.stat().st_size == before_size
    assert not (tmp_path / "ems.sqlite").exists()


def test_gateway_authentication_failure_termination_and_unexpected_mode_feedback(tmp_path):
    now, registry, lease, grant, credential, gateway, plan = _gateway_fixture()
    failed = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="wrong-secret", ownership_lease=lease,
        nonce="bad-auth-1", slave_id=1, now=now.isoformat())
    assert not failed.accepted
    assert failed.reason == "write_credential_authentication_failed"
    gateway.terminate()
    unavailable = gateway.submit(
        plan, grant=grant, credential=credential,
        presented_secret="write-secret", ownership_lease=lease,
        nonce="terminated-1", slave_id=1, now=now.isoformat())
    assert not unavailable.accepted
    assert unavailable.reason == "simulated_gateway_unavailable"
    assert unavailable.physical_transmission is False
    bank = SimulatedRegisterBank()
    mode_plan = prepare_command_plan(
        CommandType.PREPARE_OPERATING_MODE_TRANSITION,
        device_id="inverter_home", firmware="V120005", transport="remote_rtu",
        mode=3)
    unexpected = SimulatedCommandExecutor(bank).execute(
        mode_plan, authorized=True,
        state_probe=lambda: {"operating_state_confirmed": True,
                             "unexpected_mode": True})
    assert unexpected["status"] == "unexpected_operating_state"
    assert unexpected["stages"]["operating_state_confirmed"] is False
    session, audit, _bank = _sim_session(tmp_path)
    try:
        result = session.run(failure_scenario="gateway_terminated")
        assert result["status"] == "GATEWAY_REJECTED"
        assert result["physical_transmission"] is False
        assert result["commands"] == []
    finally:
        audit.close()


def test_adapter_maps_configured_limits_fault_coverage_bms_raw_and_persisted_capability(tmp_path):
    from datetime import timedelta
    from ari_sofar.measurements import BlockResult
    from ari_sofar.storage import Store
    from ari_sofar.web.queries import EvidenceQueries
    from ari_sofar.ems.adapter import ProductionMeasurementAdapter
    from ari_sofar.control.evidence import read_persisted_control_evidence
    from test_ems_runtime import (BASE_TIME, build_production_db,
                                  synthetic_device)
    production = tmp_path / "production.sqlite"
    device = synthetic_device("inverter_aux", "Aux synthetic")
    build_production_db(production, [device], offsets=(0,), start=BASE_TIME)
    at = BASE_TIME + timedelta(seconds=1)
    store = Store(production)
    try:
        def snapshot(sid, kind):
            store.begin_auxiliary(sid, device.id, kind, at.isoformat(),
                                  "candidate6", "0.5.0-candidate6",
                                  "test-decoder", status="completed")
        def block(sid, parameter_id, address, count):
            return store.add_auxiliary_block(
                sid, parameter_id,
                BlockResult(parameter_id, address, count, at, at, 1,
                            tuple([0] * count), "success"))
        snapshot("meta", "device_metadata")
        for parameter_id, address, value in (
                ("battery_max_charge_current", 0x104B, 35.0),
                ("battery_max_discharge_current", 0x104C, 14.0)):
            bid = block("meta", parameter_id, address, 1)
            store.add_auxiliary_value(bid, value, "A", "test", "documented_unverified",
                                      "synthetic", "test-decoder")
        snapshot("faults", "diagnostics_fault_status")
        for parameter_id, address, count in (
                ("fault_words_1_18_0405", 0x0405, 18),
                ("fault_words_19_30", 0x0432, 12)):
            bid = block("faults", parameter_id, address, count)
            store.add_auxiliary_value(bid, {
                "faults": {"active": [], "unknown_active": [],
                           "read_word_count": count,
                           "inactive_documented": count * 16}},
                "diagnostic_block", "extended_diagnostics/fault",
                "documented_unverified", "synthetic", "test-decoder")
        snapshot("bms", "diagnostics_bms")
        bid = block("bms", "bms_realtime", 0x900E, 8)
        store.add_auxiliary_value(bid, {
            "fields": {
                "bms_protection_0": {"raw_words": [0]},
                "bms_protection_1": {"raw_words": [0]},
            }}, "mixed", "extended_diagnostics/bms", "documented_unverified",
            "synthetic", "test-decoder")
        snapshot("bounded", "bounded_research")
        bid = block("bounded", "remote_control_mask", 0x1100, 4)
        store.add_auxiliary_value(bid, "0x000FFFFFFFFF0FFF", "mask", "test",
                                  "documented_unverified", "synthetic",
                                  "test-decoder")
        for sid in ("meta", "faults", "bms", "bounded"):
            store.finish_auxiliary(sid, at.isoformat(), status="completed")
    finally:
        store.close()
    adapter = ProductionMeasurementAdapter(EvidenceQueries(production))
    frame = adapter.frame_for_device(
        device, now=(BASE_TIME + timedelta(seconds=2)).isoformat(),
        validation_options={"freshness_policy": DEFAULT_FRESHNESS_POLICY})
    assert frame.usable_value("battery_configured_charge_limit_a") == 35.0
    assert frame.usable_value("battery_configured_discharge_limit_a") == 14.0
    faults = frame.measurements["fault_indicators"].value
    assert faults["coverage_complete"] is True
    assert faults["read_word_count"] == 30
    assert frame.measurements["bms_alarm_raw"].value["bit_meanings_status"] == "unresolved"
    evidence = read_persisted_control_evidence(production, device.id)
    assert evidence["capability_evidence"]["remote1_mask"] == "0x000FFFFFFFFF0FFF"
    assert evidence["capability_evidence"]["remote3_mask"] is None
