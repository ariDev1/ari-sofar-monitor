"""Phase 6 physical ARI commissioning preparation tests (synthetic/offline only).

No test opens a serial port, sends a physical Modbus write, restarts a service,
migrates a database or performs a physical ownership handover.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

import pytest

from ari_sofar.acquisition_control import AcquisitionControl, AcquisitionPaused
from ari_sofar.command.coordination import (
    AcquisitionDrainTimeout, ChannelReservedForControl,
    PhysicalCoordinationError, PhysicalControlReservationRequired,
    SingleOwnerChannelCoordinator,
)
from ari_sofar.command.physical import (
    ARI_DEVICE_ID, ARI_FIRMWARE, ARI_PROTOCOL_VERSION, ARI_SERIAL_PATH_PREFIX,
    ARI_SLAVE_ID, MAX_PHYSICAL_SESSION_DURATION_S, PHASE6_PHYSICAL_EXECUTION_AVAILABLE,
    PHYSICAL_ENVIRONMENT, PHYSICAL_PREPARATION_CLASSIFICATION,
    PhysicalCommandPolicy, PhysicalCommissioningError,
    PhysicalExecutionDisabledError, PhysicalOperatorAuthorization,
    build_physical_restoration_plan, build_physical_snapshot_from_readback,
    capture_persisted_physical_snapshot,
    evaluate_physical_commissioning_preflight, validate_physical_authorization,
    validate_physical_grant, verify_physical_snapshot,
)
from ari_sofar.command.physical_config import load_physical_commissioning_config
from ari_sofar.command.physical_gateway import PhysicalCommandGatewayRuntime
from ari_sofar.command.policy import REVIEWED_BENCH_GROUPS
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.commands import prepare_command_plan
from ari_sofar.control.fault_coverage import build_fault_coverage_policy
from ari_sofar.control.gateway_auth import WriteAuthorizationGrant
from ari_sofar.control.models import CommandType
from ari_sofar.ems.models import parse_timestamp
from ari_sofar.gateway.config import (GatewayChannelConfig, GatewayConfig,
                                      GatewayServerConfig, GatewayAllowInterval)
from ari_sofar.gateway.protocol import (PROTOCOL_VERSION as READ_PROTOCOL,
                                        READ_ENDPOINT, STATUS_ENDPOINT)
from ari_sofar.transport.errors import TransportTimeoutError

ROOT = Path(__file__).parents[1]
TEST_SERIAL = "/dev/serial/by-id/usb-FTDI_PHASE6_TEST_PLACEHOLDER-if00-port0"


def make_policy(**overrides):
    params = dict(gateway_channel="inverter_1",
                  expected_serial_path=TEST_SERIAL)
    params.update(overrides)
    return PhysicalCommandPolicy(**params)


def make_authorization(now=None, **overrides):
    current = now or datetime.now(timezone.utc)
    params = dict(
        authorization_id="phase6-auth-1", operator="bench-operator",
        device_id=ARI_DEVICE_ID, firmware=ARI_FIRMWARE,
        protocol_version=ARI_PROTOCOL_VERSION,
        gateway_channel="inverter_1", expected_serial_path=TEST_SERIAL,
        experiment_id="phase6-preparation", scope="single_experiment_physical_write",
        issued_at=(current - timedelta(seconds=10)).isoformat(),
        expires_at=(current + timedelta(minutes=5)).isoformat(),
        max_commands=8, max_session_duration_s=300,
        max_gdes_w=500, max_battery_w=500,
        physical_execution_authorized=False, preparation_only=True,
        revoked=False)
    params.update(overrides)
    return PhysicalOperatorAuthorization(**params)


def make_grant(now=None, **overrides):
    current = now or datetime.now(timezone.utc)
    params = dict(
        grant_id="phase6-grant-1", device_id=ARI_DEVICE_ID,
        slave_id=ARI_SLAVE_ID, session_id="phase6-session-1",
        function_codes=(16,),
        register_ranges=tuple(group.range_key
                              for group in REVIEWED_BENCH_GROUPS.values()),
        value_ranges={
            "gdes_w": (-500, 500), "blo_w": (-500, 500), "bup_w": (-500, 500),
            "timeout_s": (0, 65535), "timeout_action": (0, 1),
            "energy_storage_mode": (0, 3),
        },
        issued_at=(current - timedelta(seconds=10)).isoformat(),
        expires_at=(current + timedelta(minutes=5)).isoformat(),
        max_commands=8, max_rate_per_minute=6,
        operator="bench-operator", experiment_id="phase6-preparation",
        revoked=False)
    params.update(overrides)
    return WriteAuthorizationGrant(**params)


def make_plan(command_type=CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
              device_id=ARI_DEVICE_ID, firmware=ARI_FIRMWARE,
              transport="remote_rtu", **kwargs):
    if command_type == CommandType.PREPARE_COMBINED_PASSIVE_TARGET:
        kwargs = {"gdes_w": 0, "blo_w": 100, "bup_w": 100, **kwargs}
    elif command_type == CommandType.PREPARE_COMBINED_BATTERY_BOUNDS:
        kwargs = {"blo_w": 100, "bup_w": 200, **kwargs}
    elif command_type == CommandType.PREPARE_WATCHDOG_CONFIGURATION:
        kwargs = {"timeout_s": 300, "timeout_action": 0, **kwargs}
    elif command_type == CommandType.PREPARE_OPERATING_MODE_TRANSITION:
        kwargs = {"mode": 3, **kwargs}
    return prepare_command_plan(
        command_type, device_id=device_id, firmware=firmware,
        transport=transport, **kwargs)


def make_snapshot(**overrides):
    params = dict(
        energy_storage_mode=0, timeout_s=0, timeout_action=0,
        gdes_w=0, blo_w=0, bup_w=0,
        raw_words={0x1110: [0], 0x1184: [0, 0], 0x1187: [0, 0, 0, 0, 0, 0]})
    params.update(overrides)
    return build_physical_snapshot_from_readback(
        params, device_id=ARI_DEVICE_ID, firmware=ARI_FIRMWARE,
        protocol_version=ARI_PROTOCOL_VERSION)


def _make_gateway_config(tmp_path, *, token_path=None, serial_path=TEST_SERIAL):
    token_path = token_path or tmp_path / "gateway-read.token"
    if not Path(token_path).exists():
        Path(token_path).write_text("read-only-production-token")
        Path(token_path).chmod(0o600)
    channel = GatewayChannelConfig(
        id="inverter_1", serial_path=serial_path,
        slave_ids=(1,),
        allowlist=(
            GatewayAllowInterval(1, 0x1100, 4),
            GatewayAllowInterval(1, 0x1110, 1),
            GatewayAllowInterval(1, 0x1180, 4),
            GatewayAllowInterval(1, 0x1184, 2),
            GatewayAllowInterval(1, 0x1187, 6),
        ))
    server = GatewayServerConfig(
        bind_address="127.0.0.1", port=8080, protocol_version=READ_PROTOCOL,
        token_file=str(token_path), allowed_clients=("127.0.0.1/32",))
    return GatewayConfig(server=server, channels={"inverter_1": channel})


def _write_physical_config(tmp_path, gateway_config, **overrides):
    command_token = tmp_path / "physical-command.token"
    if not command_token.exists():
        command_token.write_text("phase6-command-token-placeholder")
        command_token.chmod(0o600)
    values = dict(
        environment=f'"{PHYSICAL_ENVIRONMENT}"',
        preparation_only="true", execution_enabled="false",
        device_id='"inverter_home"', firmware='"V120005"',
        protocol_version='"01.36"', slave_id="1",
        gateway_channel='"inverter_1"',
        expected_serial_path=f'"{TEST_SERIAL}"',
        allowed_groups="[" + ", ".join(f'"{name}"' for name in REVIEWED_BENCH_GROUPS) + "]",
        allow_fc06="false",
        command_token_file=f'"{command_token}"')
    values.update(overrides)
    config = tmp_path / f"physical-{uuid.uuid4().hex}.toml"
    lines = ["[physical]"] + [f"{key} = {value}" for key, value in values.items()]
    config.write_text("\n".join(lines) + "\n")
    return config, command_token


# ---- Physical policy, authorization and grant validation -------------------

def test_phase6_physical_policy_exact_ari_identity_and_groups():
    policy = make_policy()
    assert policy.device_id == "inverter_home"
    assert policy.firmware == "V120005"
    assert policy.protocol_version == "01.36"
    assert policy.slave_id == 1
    assert policy.expected_serial_path.startswith(ARI_SERIAL_PATH_PREFIX)
    assert PHASE6_PHYSICAL_EXECUTION_AVAILABLE is False
    summary = policy.summary()
    assert summary["physical_execution_available"] is False
    assert summary["allow_fc06"] is False
    assert summary["phase6_preparation_only"] is True
    assert summary["bench_isolation_preserved"] is True

    plans = {
        "combined_passive_target": make_plan(),
        "battery_bounds": make_plan(
            CommandType.PREPARE_COMBINED_BATTERY_BOUNDS),
        "timeout_fallback": make_plan(
            CommandType.PREPARE_WATCHDOG_CONFIGURATION),
        "energy_storage_mode": make_plan(
            CommandType.PREPARE_OPERATING_MODE_TRANSITION),
    }
    for expected_group, plan in plans.items():
        assert policy.validate_plan(plan).name == expected_group
    for address, width in ((0x1110, 1), (0x1184, 2), (0x1187, 6)):
        policy.validate_readback(address, width)
    with pytest.raises(PhysicalCommissioningError):
        policy.validate_readback(0x1104, 1)
    with pytest.raises(PhysicalCommissioningError):
        policy.validate_readback(0x1187, 2)

    # Another configured identity is accepted by its own policy but a plan
    # for a different device/firmware is refused by the selected policy.
    labor_plan = make_plan(device_id="inverter_lab", firmware="V112351")
    with pytest.raises(PhysicalCommissioningError):
        policy.validate_plan(labor_plan)
    with pytest.raises(PhysicalCommissioningError):
        policy.validate_plan(make_plan(firmware="V112351"))
    labor_policy = PhysicalCommandPolicy(
        gateway_channel="inverter_1", expected_serial_path=TEST_SERIAL,
        device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")
    assert labor_policy.validate_plan(labor_plan).name == "combined_passive_target"
    assert PhysicalCommandPolicy(
        gateway_channel="inverter_1", expected_serial_path=TEST_SERIAL,
        slave_id=2).slave_id == 2
    with pytest.raises(PhysicalCommissioningError):
        PhysicalCommandPolicy(gateway_channel="inverter_1",
                              expected_serial_path="/dev/ttyUSB0")
    with pytest.raises(PhysicalCommissioningError):
        PhysicalCommandPolicy(gateway_channel="inverter_1",
                              expected_serial_path="/dev/pts/1")
    with pytest.raises(PhysicalCommissioningError):
        PhysicalCommandPolicy(gateway_channel="inverter_1",
                              expected_serial_path=TEST_SERIAL + "*")
    with pytest.raises(PhysicalCommissioningError):
        PhysicalCommandPolicy(gateway_channel="inverter_1",
                              expected_serial_path=TEST_SERIAL,
                              allow_fc06=True)

    arbitrary = make_plan().to_dict()
    arbitrary["register_address"] = 0x1104
    arbitrary["register_width"] = 1
    partial = make_plan().to_dict()
    partial["register_width"] = 2
    bad_transport = make_plan(transport="virtual_serial_bench")
    fc06 = make_plan(CommandType.PREPARE_OPERATING_MODE_TRANSITION).to_dict()
    fc06["function_code"] = 6
    read_plan = prepare_command_plan(
        CommandType.READ_CURRENT_CONTROL_CONFIGURATION,
        device_id=ARI_DEVICE_ID, firmware=ARI_FIRMWARE,
        transport="remote_rtu").to_dict()
    for bad in (arbitrary, partial, bad_transport, fc06, read_plan):
        with pytest.raises(PhysicalCommissioningError):
            policy.validate_plan(bad)
    policy.validate_serial_binding(
        actual_serial_path=TEST_SERIAL, actual_channel="inverter_1")
    with pytest.raises(PhysicalCommissioningError):
        policy.validate_serial_binding(
            actual_serial_path=TEST_SERIAL, actual_channel="inverter_2")
    with pytest.raises(PhysicalCommissioningError):
        policy.validate_serial_binding(
            actual_serial_path="/dev/ttyUSB0", actual_channel="inverter_1")


def test_phase6_authorization_expiry_revocation_and_grant_limits():
    policy = make_policy()
    now = datetime.now(timezone.utc)
    auth = make_authorization(now)
    validated = validate_physical_authorization(auth, policy, now=now)
    assert validated["physical_execution_authorized"] is False
    assert validated["preparation_only"] is True
    assert validated["physical_transmission"] is False
    assert validated["device_id"] == ARI_DEVICE_ID

    expired = make_authorization(
        issued_at=(now - timedelta(minutes=20)).isoformat(),
        expires_at=(now - timedelta(minutes=10)).isoformat())
    with pytest.raises(PhysicalCommissioningError) as exc_info:
        validate_physical_authorization(expired, policy, now=now)
    assert "expired" in str(exc_info.value).lower()
    revoked = make_authorization(now, revoked=True)
    with pytest.raises(PhysicalCommissioningError):
        validate_physical_authorization(revoked, policy, now=now)
    for override in (
            {"device_id": "inverter_lab"},
            {"firmware": "V112351"},
            {"protocol_version": "01.08"},
            {"gateway_channel": "inverter_2"},
            {"expected_serial_path": "/dev/ttyUSB0"},
            {"expires_at": (now + timedelta(hours=2)).isoformat()},
            {"max_commands": 51},
            {"max_session_duration_s": MAX_PHYSICAL_SESSION_DURATION_S + 1},
            {"max_gdes_w": 10001}):
        with pytest.raises(PhysicalCommissioningError):
            validate_physical_authorization(
                make_authorization(now, **override), policy, now=now)
    with pytest.raises(PhysicalExecutionDisabledError):
        validate_physical_authorization(
            make_authorization(now, physical_execution_authorized=True),
            policy, now=now)
    with pytest.raises(PhysicalExecutionDisabledError):
        validate_physical_authorization(
            make_authorization(now, preparation_only=False), policy, now=now)

    grant = make_grant(now)
    assert validate_physical_grant(grant, policy)["device_id"] == ARI_DEVICE_ID
    # The gateway grant envelope covers the full 180-minute interactive
    # session plus 15-minute restoration allowance.
    from ari_sofar.command.policy import MAX_GRANT_VALIDITY_S
    assert MAX_GRANT_VALIDITY_S == 11700.0
    long_grant = make_grant(
        now, expires_at=(now + timedelta(seconds=MAX_GRANT_VALIDITY_S - 10)).isoformat())
    assert validate_physical_grant(long_grant, policy)["device_id"] == ARI_DEVICE_ID
    for override in (
            {"device_id": "inverter_lab"},
            {"slave_id": 2},
            {"function_codes": (6,)},
            {"function_codes": (16, 6)},
            {"register_ranges": ((0x1187, 6),)},
            {"register_ranges": ((0x1187, 6), (0x1104, 1))},
            {"revoked": True},
            {"max_rate_per_minute": 7},
            {"expires_at": (now + timedelta(seconds=MAX_GRANT_VALIDITY_S + 1)).isoformat()}):
        params = dict(override)
        with pytest.raises(PhysicalCommissioningError):
            validate_physical_grant(make_grant(now, **params), policy)


# ---- Snapshot integrity, restoration planning and preflight ----------------

def test_phase6_snapshot_integrity_and_restoration_plan():
    snapshot = make_snapshot(
        timeout_s=300, timeout_action=0,
        gdes_w=0, blo_w=100, bup_w=200,
        raw_words={0x1110: [0], 0x1184: [300, 0],
                   0x1187: [0, 0, 0, 100, 0, 200]})
    assert snapshot["physical_transmission"] is False
    assert snapshot["device_id"] == ARI_DEVICE_ID
    assert snapshot["integrity_sha256"]
    assert verify_physical_snapshot(snapshot)["integrity_sha256"] == \
        snapshot["integrity_sha256"]
    plan = build_physical_restoration_plan(snapshot)
    assert [step["address_raw"] if "address_raw" in step else step["address"]
            for step in plan["required_restoration_order"]] == [
                0x1184, 0x1187, 0x1110]
    assert plan["expected_readback"] == {
        "energy_storage_mode": 0, "timeout_s": 300, "timeout_action": 0,
        "gdes_w": 0, "blo_w": 100, "bup_w": 200}
    assert plan["executable"] is False
    assert plan["physical_transmission"] is False
    assert plan["snapshot_integrity_sha256"] == snapshot["integrity_sha256"]
    assert plan["restoration_order_physically_unverified"] is True

    tampered_value = dict(snapshot)
    tampered_value["gdes_w"] = 50
    with pytest.raises(PhysicalCommissioningError):
        verify_physical_snapshot(tampered_value)
    tampered_raw = dict(snapshot)
    tampered_raw["raw_words"] = dict(snapshot["raw_words"])
    tampered_raw["raw_words"]["0x1187"] = [0, 0, 0, 200, 0, 100]
    with pytest.raises(PhysicalCommissioningError):
        verify_physical_snapshot(tampered_raw)
    with pytest.raises(PhysicalCommissioningError):
        make_snapshot(raw_words={0x1110: [0], 0x1184: [0, 0],
                                 0x1187: [0, 0, 0, 0, 0]})
    with pytest.raises(PhysicalCommissioningError):
        make_snapshot(blo_w=200, bup_w=100,
                      raw_words={0x1110: [0], 0x1184: [0, 0],
                                 0x1187: [0, 0, 0, 200, 0, 100]})
    lab_snapshot = build_physical_snapshot_from_readback(
        {"energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
         "gdes_w": 0, "blo_w": 0, "bup_w": 0,
         "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}},
        device_id="inverter_lab", firmware="V112351",
        protocol_version="01.08")
    assert lab_snapshot["device_id"] == "inverter_lab"
    assert lab_snapshot["firmware"] == "V112351"
    assert lab_snapshot["protocol_version"] == "01.08"
    with pytest.raises(PhysicalCommissioningError):
        build_physical_snapshot_from_readback(
            {"energy_storage_mode": 0, "timeout_s": 0, "timeout_action": 0,
             "gdes_w": 0, "blo_w": 0, "bup_w": 0,
             "raw_words": {0x1110: [0], 0x1184: [0, 0], 0x1187: [0] * 6}},
            device_id="", firmware="V120005", protocol_version="01.36")


def test_phase6_mode_only_self_use_restoration_plan_writes_only_mode_register():
    snapshot = make_snapshot(
        energy_storage_mode=3, timeout_s=300, timeout_action=0,
        gdes_w=0, blo_w=100, bup_w=200,
        raw_words={0x1110: [3], 0x1184: [300, 0],
                   0x1187: [0, 0, 0, 100, 0, 200]})
    plan = build_physical_restoration_plan(
        snapshot, restoration_destination="mode_only_self_use")
    assert plan["restoration_destination"] == "mode_only_self_use"
    assert plan["mode_only_self_use"] is True
    assert plan["expected_readback"] == {"energy_storage_mode": 0}
    assert "gdes_w" not in plan["expected_readback"]
    assert "timeout_s" not in plan["expected_readback"]
    steps = plan["required_restoration_order"]
    assert len(steps) == 1
    assert steps[0]["registers"] == "0x1110 length 1"
    assert steps[0]["address"] == 0x1110
    assert steps[0]["register_address"] == 0x1110
    assert steps[0]["width"] == 1
    assert steps[0]["expected_readback"] == {"energy_storage_mode": 0}
    assert plan["physical_transmission"] is False
    with pytest.raises(PhysicalCommissioningError):
        build_physical_restoration_plan(
            snapshot, restoration_destination="not_a_destination")


def test_phase6_persisted_snapshot_extractor_is_read_only_and_raw_preserving(tmp_path):
    db_path = tmp_path / "snapshot.sqlite"
    db = sqlite3.connect(db_path)
    db.executescript("""
      CREATE TABLE auxiliary_snapshots(snapshot_id TEXT PRIMARY KEY,
        device_id TEXT, kind TEXT);
      CREATE TABLE auxiliary_blocks(block_id INTEGER PRIMARY KEY,
        snapshot_id TEXT, parameter_id TEXT, start_address INTEGER,
        register_count INTEGER, response_received_at TEXT, outcome TEXT,
        decode_outcome TEXT, raw_words_json TEXT);
    """)
    db.execute("INSERT INTO auxiliary_snapshots VALUES('s1','inverter_home','test')")
    db.executemany(
        "INSERT INTO auxiliary_blocks(parameter_id,start_address,register_count,"
        "response_received_at,outcome,decode_outcome,raw_words_json,snapshot_id) "
        "VALUES(?,?,?,?,?,?,?,?)",
        [
            ("passive_timeout_group", 0x1184, 2, "2026-12-16T21:59:04+00:00",
             "success", "success", "[120, 0]", "s1"),
            ("passive_setpoints", 0x1187, 6, "2026-12-16T21:59:05+00:00",
             "success", "success", "[0, 0, 0, 100, 0, 200]", "s1"),
            ("energy_storage_mode", 0x1110, 1, "2026-12-16T21:59:03+00:00",
             "success", "success", "[0]", "s1"),
        ])
    db.commit()
    db.close()
    snapshot = capture_persisted_physical_snapshot(db_path)
    assert snapshot["device_id"] == ARI_DEVICE_ID
    assert snapshot["timeout_s"] == 120
    assert snapshot["blo_w"] == 100 and snapshot["bup_w"] == 200
    assert snapshot["raw_words"]["0x1187"] == [0, 0, 0, 100, 0, 200]
    assert snapshot["provenance"]["database_read_only"] is True
    verify_physical_snapshot(snapshot)
    with pytest.raises(PhysicalCommissioningError):
        capture_persisted_physical_snapshot(db_path, device_id="inverter_lab")


def test_phase6_physical_preflight_stays_not_ready_and_names_remaining_blockers():
    policy = make_policy()
    now = datetime.now(timezone.utc)
    snapshot = make_snapshot()
    mask_evidence = {
        "address": 0x0400, "self_bits_valid": True,
        "supported_fault_words": 24,
        "unsupported_fault_words": [f"0x{address:04X}"
                                    for address in range(0x0411, 0x0417)],
    }
    fault_policy = build_fault_coverage_policy(
        mask_evidence=mask_evidence, read_word_count=24,
        firmware="V120005", protocol_version="01.36")
    assert fault_policy["coverage_decision"] == (
        "mask_supported_words_complete_firmware_map_applicability_unverified")
    assert fault_policy["mask_unsupported_words_absent_by_capability_mask"] is True
    assert fault_policy["mask_unsupported_words_not_required"] is True
    assert fault_policy["mask_unsupported_words_treated_as_zero"] is False
    assert fault_policy["fault_free_allowed"] is False
    assert "fault_map_firmware_applicability_unverified" in fault_policy["blockers"]
    verified_policy = build_fault_coverage_policy(
        mask_evidence=mask_evidence, read_word_count=24,
        firmware_map_applicability_verified=True)
    assert verified_policy["fault_free_allowed"] is True

    readiness = {
        "overall_status": "BLOCKED_BY_BMS",
        "blockers": [
            {"code": "bms_charge_permission_unknown"},
            {"code": "bms_discharge_permission_unknown"},
            {"code": "bms_alarm_status_unknown"},
        ],
    }
    result = evaluate_physical_commissioning_preflight(
        policy=policy, authorization=make_authorization(now),
        grant=make_grant(now), snapshot=snapshot,
        readiness_report=readiness, fault_coverage_policy=fault_policy, now=now)
    assert result["status"] == "NOT_READY"
    assert result["physical_execution_available"] is False
    assert result["physical_transmission"] is False
    codes = set(result["blocker_codes"])
    for expected in (
            "phase6_physical_execution_disabled",
            "bms_operating_envelope_not_approved",
            "fault_coverage_not_approved",
            "independent_emoni_validation_pending",
            "physical_watchdog_unverified",
            "physical_restoration_unverified",
            "operator_not_on_site",
            "independent_shutdown_not_ready",
            "readiness_bms_charge_permission_unknown"):
        assert expected in codes, (expected, sorted(codes))
    # Even with every operator/manufacturer prerequisite marked supplied, the
    # Phase 6 execution gate still refuses execution.
    armed_preflight = evaluate_physical_commissioning_preflight(
        policy=policy, authorization=make_authorization(now),
        grant=make_grant(now), snapshot=snapshot,
        readiness_report={"overall_status": "READY", "blockers": []},
        fault_coverage_policy=verified_policy,
        emonio_validation={"pcc_sign_verified": True,
                           "phase_mapping_verified": True},
        bms_operating_envelope_approved=True,
        physical_watchdog_verified=True, physical_restoration_verified=True,
        operator_on_site=True, independent_shutdown_ready=True, now=now)
    assert armed_preflight["status"] == "NOT_READY"
    assert armed_preflight["blocker_codes"] == [
        "phase6_physical_execution_disabled"]


# ---- Physical gateway disabled/unavailable and audit -----------------------

def test_phase6_physical_gateway_execution_disabled_by_default_and_audited(tmp_path):
    policy = make_policy()
    now = datetime.now(timezone.utc)
    audit = ControlAuditStore(tmp_path / "physical-prep-audit.sqlite")
    try:
        with pytest.raises(PhysicalExecutionDisabledError):
            PhysicalCommandGatewayRuntime(
                policy=policy, authorization=make_authorization(now),
                grant=make_grant(now), execution_enabled=True,
                audit_store=audit)
        runtime = PhysicalCommandGatewayRuntime(
            policy=policy, authorization=make_authorization(now),
            grant=make_grant(now), audit_store=audit,
            wall_clock=lambda: now, clock=lambda: 100.0)
        prepared_session = runtime.prepare_session()
        assert prepared_session["status"] == "PREPARED_NOT_EXECUTABLE"
        assert prepared_session["physical_execution_available"] is False
        assert prepared_session["physical_transmission"] is False
        assert prepared_session["execution_classification"] == (
            PHYSICAL_PREPARATION_CLASSIFICATION)
        assert runtime.audit_session_id
        result = runtime.request_execution(
            make_plan(), nonce="nonce-1", request_id="prep-1")
        assert result["request_status"] == "failure"
        assert result["error_category"] == "physical_execution_disabled"
        assert result["executed"] is False
        assert result["serial_transmission"] is False
        assert result["physical_transmission"] is False
        assert result["prepared_intent"]["device_id"] == ARI_DEVICE_ID
        assert result["prepared_intent"]["raw_encoded_words"] == [
            0, 0, 0, 100, 0, 100]
        assert result["prepared_intent"]["no_automatic_retry"] is True
        assert result["execution_attempt_refused"] is True
        assert result["reason"].startswith("physical_execution_disabled_phase6")
        assert runtime.status_snapshot()["prepared_count"] == 1
        assert runtime.status_snapshot()["physical_execution_available"] is False
        # Audit records are explicitly physical preparation, never physical
        # transmission or bench execution.
        assert audit.verify_chain(runtime.audit_session_id) is True
        events = audit.events(runtime.audit_session_id)
        assert any(event["event_type"] == "physical_commissioning_plan_prepared"
                   for event in events)
        for event in events:
            assert event["payload"].get("physical_transmission") is False
            classification = event["payload"].get("execution_classification")
            if classification is not None:
                assert classification == PHYSICAL_PREPARATION_CLASSIFICATION
        rows = audit.commands(runtime.audit_session_id)
        assert len(rows) == 1
        assert rows[0]["execution_classification"] == (
            PHYSICAL_PREPARATION_CLASSIFICATION)
        assert rows[0]["physical_transmission"] is False
        runtime.close()
        assert audit.session(runtime.audit_session_id)["status"] == (
            "PREPARED_NOT_EXECUTABLE")
        # Existing audit rule still rejects literal physical_inverter and any
        # physical_transmission=true payload.
        with pytest.raises(ValueError):
            audit.begin_session(device_id=ARI_DEVICE_ID, firmware=ARI_FIRMWARE,
                                operator="op",
                                execution_classification="physical_inverter")
        with pytest.raises(ValueError):
            audit.record_event(runtime.audit_session_id, "bad",
                               {"physical_transmission": True})
    finally:
        audit.close()


def test_phase6_physical_gateway_rejects_unauthorized_expired_replay_and_budget():
    policy = make_policy()
    now = datetime.now(timezone.utc)
    state = {"wall": now, "mono": 100.0}
    runtime = PhysicalCommandGatewayRuntime(
        policy=policy,
        authorization=make_authorization(now, max_commands=2),
        grant=make_grant(now, max_commands=8),
        wall_clock=lambda: state["wall"], clock=lambda: state["mono"])
    assert runtime.prepare_session()["status"] == "PREPARED_NOT_EXECUTABLE"
    # First valid plan: prepared intent only, execution disabled.
    first = runtime.submit_write(make_plan(
        CommandType.PREPARE_WATCHDOG_CONFIGURATION,
        timeout_s=300, timeout_action=0), nonce="n-1", request_id="r-1")
    assert first["error_category"] == "physical_execution_disabled"
    state["mono"] += 10.0
    second = runtime.submit_write(make_plan(), nonce="n-2", request_id="r-2")
    assert second["error_category"] == "physical_execution_disabled"
    state["mono"] += 10.0
    third = runtime.submit_write(make_plan(
        CommandType.PREPARE_OPERATING_MODE_TRANSITION),
        nonce="n-3", request_id="r-3")
    assert third["error_category"] == "command_budget_exhausted"
    assert "prepared_intent" not in third
    # Replay nonce and request id conflict are rejected without execution.
    replay = runtime.submit_write(make_plan(), nonce="n-1", request_id="r-4")
    assert replay["error_category"] == "replay_nonce_detected"
    conflict = runtime.submit_write(make_plan(
        CommandType.PREPARE_OPERATING_MODE_TRANSITION),
        nonce="n-5", request_id="r-1")
    assert conflict["error_category"] == "request_id_conflict"
    # Policy/authorization/plan rejections do not emit prepared intents.
    bad_labor = runtime.submit_write(
        make_plan(device_id="inverter_lab", firmware="V112351"),
        nonce="n-6", request_id="r-6")
    assert bad_labor["error_category"] in (
        "physical_policy_or_authorization_rejected", "command_not_authorized")
    assert "prepared_intent" not in bad_labor
    bad_value = runtime.submit_write(
        make_plan(CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
                  gdes_w=900, blo_w=0, bup_w=100),
        nonce="n-7", request_id="r-7")
    assert bad_value["error_category"] == "command_not_authorized"
    # Authorization expiration is checked on every preparation request.
    state["wall"] = now + timedelta(minutes=6)
    expired = runtime.submit_write(
        make_plan(CommandType.PREPARE_WATCHDOG_CONFIGURATION),
        nonce="n-8", request_id="r-8")
    assert expired["error_category"] == (
        "physical_policy_or_authorization_rejected")
    assert "expired" in expired["error_message"].lower()
    assert runtime.status_snapshot()["physical_transmission"] is False


# ---- Single-owner serial coordination and acquisition pause/resume --------

class FakeSerialBackend:
    def __init__(self):
        self.reads = []
        self.writes = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.fail_write = None
        self.read_started = threading.Event()
        self.release_read = threading.Event()

    def read_holding_registers(self, address, quantity):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        self.read_started.set()
        try:
            if not self.release_read.is_set():
                self.release_read.wait(1.0)
            self.reads.append((address, quantity))
            return [0] * quantity
        finally:
            self.in_flight -= 1

    def write_multiple_registers(self, address, words):
        if self.fail_write == "timeout":
            raise TransportTimeoutError("synthetic write timeout outcome unknown")
        self.writes.append((address, list(words)))
        return {"request_status": "success", "address": address,
                "words": list(words), "physical_transmission": False}


def test_phase6_single_owner_coordination_pause_reserve_write_and_resume():
    backend = FakeSerialBackend()
    backend.release_read.set()
    control = AcquisitionControl("inverter_home", requested=True)
    clock = {"t": 100.0}
    coordinator = SingleOwnerChannelCoordinator(
        channel_id="inverter_1", backend=backend,
        acquisition_control=control, clock=lambda: clock["t"],
        default_ttl_s=30.0, pause_wait_timeout_s=0.5)
    assert coordinator.execute_read(0x0480, 2) == [0, 0]
    assert control.requested is True
    lease = coordinator.reserve_control_channel(
        session_id="session-1", owner_id="operator-1")
    assert control.requested is False
    assert lease.acquisition_pause_owned_by_reservation is True
    reads_before = len(backend.reads)
    with pytest.raises(ChannelReservedForControl):
        coordinator.execute_read(0x0480, 2)
    assert len(backend.reads) == reads_before
    with pytest.raises(PhysicalControlReservationRequired):
        coordinator.execute_write("wrong-lease", 0x1187, [0] * 6)
    assert backend.writes == []
    with pytest.raises(PhysicalCoordinationError):
        coordinator.reserve_control_channel(
            session_id="session-2", owner_id="operator-2")
    result = coordinator.execute_write(lease.lease_id, 0x1187, [0] * 6)
    assert result["request_status"] == "success"
    assert backend.writes == [(0x1187, [0] * 6)]
    released = coordinator.release_control_reservation(lease.lease_id)
    assert released["released"] is True
    assert control.requested is True  # monitoring resumes reliably
    assert coordinator.execute_read(0x0480, 2) == [0, 0]
    assert control.requested is True
    status = coordinator.status_snapshot()
    assert status["single_owner"] is True
    assert status["active_reservation"] is None
    assert status["statistics"]["reads"] == 2
    assert status["statistics"]["writes"] == 1
    assert status["statistics"]["reservations_acquired"] == 1
    assert status["statistics"]["reservations_released"] == 1
    assert status["statistics"]["acquisition_resumed_by_coordinator"] >= 1
    assert backend.max_in_flight == 1


def test_phase6_coordination_drain_timeout_ttl_expiry_and_write_unknown_no_retry():
    backend = FakeSerialBackend()
    backend.release_read.clear()
    control = AcquisitionControl("inverter_home", requested=True)
    coordinator = SingleOwnerChannelCoordinator(
        channel_id="inverter_1", backend=backend,
        acquisition_control=control, default_ttl_s=5.0,
        pause_wait_timeout_s=0.08)
    reader = threading.Thread(
        target=lambda: coordinator.execute_read(0x0480, 2), daemon=True)
    reader.start()
    assert backend.read_started.wait(1.0)
    with pytest.raises(AcquisitionDrainTimeout):
        coordinator.reserve_control_channel(
            session_id="session-drain", owner_id="operator")
    assert control.requested is True  # timeout restored acquisition request
    backend.release_read.set()
    reader.join(2.0)
    assert not reader.is_alive()

    clock = {"t": 200.0}
    coordinator.clock = lambda: clock["t"]
    lease = coordinator.reserve_control_channel(
        session_id="session-ttl", owner_id="operator", ttl_s=5.0)
    assert control.requested is False
    clock["t"] += 6.0  # reservation expiry is fail-closed
    with pytest.raises(PhysicalControlReservationRequired):
        coordinator.execute_write(lease.lease_id, 0x1110, [3])
    assert control.requested is True  # expired reservation resumes monitoring
    assert coordinator.status_snapshot()["statistics"]["reservations_expired"] == 1

    # Communication-loss/unknown write outcome: no automatic retry; reservation
    # remains active for explicit operator reconciliation and release resumes.
    lease2 = coordinator.reserve_control_channel(
        session_id="session-timeout", owner_id="operator", ttl_s=30.0)
    backend.fail_write = "timeout"
    with pytest.raises(TransportTimeoutError):
        coordinator.execute_write(lease2.lease_id, 0x1187, [0] * 6)
    assert backend.writes == []
    assert coordinator.status_snapshot()["in_flight_writes"] == 0
    assert coordinator.status_snapshot()["active_reservation"]["lease_id"] == \
        lease2.lease_id
    coordinator.release_control_reservation(lease2.lease_id)
    assert control.requested is True


# ---- Physical config loader, bench isolation and production boundary ------

def test_phase6_physical_config_loader_requires_disabled_bounded_ari_binding(tmp_path):
    gateway_config = _make_gateway_config(tmp_path)
    config_path, token_file = _write_physical_config(tmp_path, gateway_config)
    loaded = load_physical_commissioning_config(
        config_path, gateway_config=gateway_config)
    assert loaded.policy.device_id == ARI_DEVICE_ID
    assert loaded.policy.firmware == ARI_FIRMWARE
    assert loaded.policy.protocol_version == ARI_PROTOCOL_VERSION
    assert loaded.execution_enabled is False
    assert loaded.preparation_only is True
    assert loaded.physical_execution_available is False
    assert loaded.expected_serial_path == TEST_SERIAL
    assert loaded.command_token_file == str(token_file.resolve())

    # Execution cannot be enabled during Phase 6.
    bad, _ = _write_physical_config(
        tmp_path, gateway_config, execution_enabled="true")
    with pytest.raises(PhysicalExecutionDisabledError):
        load_physical_commissioning_config(bad, gateway_config=gateway_config)
    bad, _ = _write_physical_config(
        tmp_path, gateway_config, preparation_only="false")
    with pytest.raises(PhysicalExecutionDisabledError):
        load_physical_commissioning_config(bad, gateway_config=gateway_config)
    # Configured per-device identity/firmware/protocol are accepted.
    for overrides, expected in (
            ({"device_id": '"inverter_lab"'}, ("inverter_lab", "V120005", "01.36")),
            ({"firmware": '"V112351"'}, ("inverter_home", "V112351", "01.36")),
            ({"protocol_version": '"01.08"'}, ("inverter_home", "V120005", "01.08"))):
        custom, _ = _write_physical_config(tmp_path, gateway_config, **overrides)
        loaded_custom = load_physical_commissioning_config(
            custom, gateway_config=gateway_config)
        assert (loaded_custom.policy.device_id,
                loaded_custom.policy.firmware,
                loaded_custom.policy.protocol_version) == expected
    # Serial path, channel/slave binding, environment and token separation.
    for overrides in (
            {"slave_id": "2"},
            {"expected_serial_path": '"/dev/ttyUSB0"'},
            {"gateway_channel": '"missing_channel"'},
            {"environment": '"virtual_serial_bench"'},
            {"command_token_file": f'"{gateway_config.server.token_file}"'}):
        bad, _ = _write_physical_config(tmp_path, gateway_config, **overrides)
        with pytest.raises((PhysicalCommissioningError, PhysicalExecutionDisabledError)):
            load_physical_commissioning_config(
                bad, gateway_config=gateway_config)
    # Missing reviewed readback interval in existing gateway allowlist fails.
    incomplete = GatewayChannelConfig(
        id="inverter_1", serial_path=TEST_SERIAL, slave_ids=(1,),
        allowlist=(GatewayAllowInterval(1, 0x1110, 1),))
    incomplete_config = GatewayConfig(
        server=gateway_config.server, channels={"inverter_1": incomplete})
    with pytest.raises(PhysicalCommissioningError):
        load_physical_commissioning_config(
            config_path, gateway_config=incomplete_config)
    # Token file must be owner-only; loose permissions fail.
    token_file.chmod(0o644)
    with pytest.raises(PhysicalCommissioningError):
        load_physical_commissioning_config(
            config_path, gateway_config=gateway_config)


def test_phase6_preparation_modules_have_no_serial_or_transport_daylight():
    checked = 0
    for name in ("physical.py", "physical_config.py", "physical_gateway.py",
                 "coordination.py"):
        path = ROOT / "src/ari_sofar/command" / name
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        forbidden_imports = ("serial", "pyserial", "socket", "subprocess",
                             "ari_sofar.transport.modbus_rtu",
                             "ari_sofar.transport.remote_rtu")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == item or alias.name.startswith(item + ".")
                        for item in forbidden_imports), (name, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not any(
                    module == item or module.startswith(item + ".")
                    for item in forbidden_imports), (name, module)
        for forbidden_text in ("pyserial", "ModbusRtuTransport(",
                               "serial.Serial(", "open_serial",
                               "/dev/ttyUSB", "/dev/ttyACM"):
            assert forbidden_text not in text, (name, forbidden_text)
        checked += 1
    assert checked == 4
    # Standard production config and example remain untouched read-only.
    assert not (ROOT / "config.physical.toml").exists()


def test_phase6_production_gateway_still_rejects_writes_and_only_reads(tmp_path):
    from ari_sofar.gateway.server import create_gateway_app
    from test_remote_rtu import (SerialFactory, _channel, _http_request,
                                 _make_token, running_gateway)
    token = _make_token(tmp_path, "phase6-production-read-token")
    channel = _channel(
        path=f"/dev/fake-phase6-production-{uuid.uuid4().hex}",
        allowlist=None)
    serial_factory = SerialFactory()
    with running_gateway(
            tmp_path, channels={"inverter_1": channel}, token_path=token,
            serial_factories={"inverter_1": serial_factory}) as gateway:
        production_app = create_gateway_app(
            gateway["config"], token=gateway["token"])
        routes = {route.resource.canonical
                  for route in production_app.router.routes()}
        assert routes == {READ_ENDPOINT, STATUS_ENDPOINT}
        write_body = {
            "protocol": "ari-rtu-command-gateway/1",
            "request_id": "phase6-write-1", "session_id": "phase6-session",
            "operation": "write", "device_id": ARI_DEVICE_ID,
            "firmware": ARI_FIRMWARE, "slave_id": 1,
            "command": make_plan().to_dict(),
        }
        for path in ("/v1/command", "/v1/command/session",
                     "/v1/write-holding-registers", "/write"):
            status, _envelope, raw = _http_request(
                gateway["port"], "POST", path, body=write_body,
                token=gateway["token"])
            assert status in (404, 405), (path, status, raw)
        status, status_envelope, _ = _http_request(
            gateway["port"], "GET", STATUS_ENDPOINT, token=gateway["token"])
        assert status == 200 and status_envelope["request_status"] == "success"
        read_body = {
            "protocol": READ_PROTOCOL, "request_id": "phase6-read-1",
            "channel": "inverter_1", "slave_id": 1,
            "register_address": 0x0404, "quantity": 4,
        }
        status, envelope, _ = _http_request(
            gateway["port"], "POST", READ_ENDPOINT, body=read_body,
            token=gateway["token"])
        assert status == 200 and envelope["request_status"] == "success"
        serial_requests = serial_factory.instances[0].writes
        assert serial_requests
        assert all(request[1] == 0x03 for request in serial_requests)
        assert all(request[1] not in (0x06, 0x10) for request in serial_requests)
        # Physical preparation config loader never touches a real serial device;
        # it accepts only exact serial-by-id binding to the existing channel.
        gateway_config = _make_gateway_config(tmp_path, token_path=token)
        config_path, _ = _write_physical_config(tmp_path, gateway_config)
        loaded = load_physical_commissioning_config(
            config_path, gateway_config=gateway_config)
        assert loaded.physical_execution_available is False


# ---- ARI V1.41/V1.43 ten-register 100 W candidate (synthetic PTY only) ---

def test_phase6_ari_100w_v141_ten_register_bench_sequence():
    from ari_sofar.command.bench_slave import VirtualSerialBench
    from ari_sofar.ems.simulator import (decode_passive_scheduling,
                                         encode_passive_scheduling)
    from ari_sofar.transport.modbus_rtu import ModbusRtuTransport

    target_words = encode_passive_scheduling(0, 100, 100, -500, 500)
    assert target_words == [0, 0, 0, 100, 0, 100, 65535, 65036, 0, 500]
    assert decode_passive_scheduling(target_words) == {
        "gdes_w": 0, "blo_w": 100, "bup_w": 100,
        "allowed_feed_in_w": -500, "allowed_grid_import_w": 500,
    }
    with VirtualSerialBench() as bench:
        assert bench.bank.read_configuration()["allowed_feed_in_w"] == 0
        assert bench.bank.read_configuration()["allowed_grid_import_w"] == 0
        transport = ModbusRtuTransport(
            bench.slave_path, slave_id=1, serial_timeout_s=0.3,
            allow_writes=True,
            write_allowlist=((0x1110, 1), (0x1184, 2), (0x1187, 10)))
        try:
            # Activation: bounded timeout/action -> 10-word schedule -> mode 3.
            transport.write_multiple_registers(0x1184, [30, 0])
            transport.write_multiple_registers(0x1187, target_words)
            assert transport.read_holding_registers(0x1187, 10) == target_words
            transport.write_multiple_registers(0x1110, [3])
            assert bench.bank.get_u16(0x1110) == 3
            assert bench.bank.physical_state["battery_power_w"] == 100.0
            # Watchdog refresh: unchanged 10-word target write and readback.
            assert transport.read_holding_registers(0x1187, 10) == target_words
            transport.write_multiple_registers(0x1187, target_words)
            # Restoration: timeout -> schedule -> mode, each read back.
            transport.write_multiple_registers(0x1184, [0, 0])
            transport.write_multiple_registers(0x1187, [0] * 10)
            transport.write_multiple_registers(0x1110, [0])
            assert transport.read_holding_registers(0x1110, 1) == [0]
            assert transport.read_holding_registers(0x1184, 2) == [0, 0]
            assert transport.read_holding_registers(0x1187, 10) == [0] * 10
            # Exact allowlist still rejects partial/expanded write targets.
            with pytest.raises(Exception):
                transport.write_multiple_registers(0x1187, [0] * 8)
            with pytest.raises(Exception):
                transport.write_multiple_registers(0x118D, [0, 0, 0, 0])
        finally:
            transport.disconnect()
        configuration = bench.bank.read_configuration()
        assert configuration["energy_storage_mode"] == 0
        assert configuration["timeout_s"] == 0
        assert configuration["timeout_action"] == 0
        assert configuration["gdes_w"] == 0
        assert configuration["blo_w"] == 0
        assert configuration["bup_w"] == 0
        assert configuration["allowed_feed_in_w"] == 0
        assert configuration["allowed_grid_import_w"] == 0
        assert bench.slave.requests
        assert all(item["parsed_request"].get("crc_valid")
                   for item in bench.slave.requests)
        assert all(item["physical_transmission"] is False
                   and item["execution_classification"] == "virtual_serial_bench"
                   for item in bench.slave.requests)
        writes = [item for item in bench.slave.requests
                  if item["parsed_request"].get("function_code") == 0x10]
        assert len(writes) == 7  # 3 activation + 1 refresh + 3 restoration
        assert all(item["parsed_request"]["register_address"] != 0x118D
                   and item["parsed_request"]["register_address"] != 0x118F
                   for item in writes)


def test_phase6_ari_100w_watchdog_refresh_and_standby_fallback_bench():
    from ari_sofar.command.bench_slave import VirtualSerialBench
    from ari_sofar.ems.simulator import encode_passive_scheduling
    from ari_sofar.transport.modbus_rtu import ModbusRtuTransport

    clock = {"t": 1000.0}
    target_words = encode_passive_scheduling(0, 100, 100, -500, 500)
    with VirtualSerialBench(clock=lambda: clock["t"]) as bench:
        transport = ModbusRtuTransport(
            bench.slave_path, slave_id=1, serial_timeout_s=0.3,
            allow_writes=True,
            write_allowlist=((0x1110, 1), (0x1184, 2), (0x1187, 10)))
        try:
            transport.write_multiple_registers(0x1184, [30, 0])
            transport.write_multiple_registers(0x1187, target_words)
            transport.write_multiple_registers(0x1110, [3])
            assert bench.slave.emulated_watchdog_tick() is None
            clock["t"] = 1029.0
            assert bench.slave.emulated_watchdog_tick() is None
            transport.write_multiple_registers(0x1187, target_words)
            clock["t"] = 1058.0
            assert bench.slave.emulated_watchdog_tick() is None
            clock["t"] = 1060.0
            event = bench.slave.emulated_watchdog_tick()
            assert event["fallback_action"] == 0
            assert event["destination"] == "standby_emulated"
            assert event["emulated_inverter_watchdog"] is True
            assert event["physical_behaviour_unverified"] is True
            transport.write_multiple_registers(0x1184, [0, 0])
            transport.write_multiple_registers(0x1187, [0] * 10)
            transport.write_multiple_registers(0x1110, [0])
        finally:
            transport.disconnect()
