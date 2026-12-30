"""Focused synthetic tests for supervised ARI EMS commissioning mode.

All gateways, ownership leases, snapshot acquisition and authorizations are
loopback/in-memory/temporary fixtures. No serial port, real gateway, inverter,
production database/config/service is touched.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import copy
import json
from pathlib import Path
import subprocess
import threading
import time

import pytest

from ari_sofar.ems_controller.client import ReadOutcome
from ari_sofar.ems_controller.config import (
    ControllerConfigError, EXECUTION_MODE_PERMANENT,
    EXECUTION_MODE_SUPERVISED, FIXED_PASSIVE, load_controller_config,
)
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    AutonomousAuthorizationError,
    PERMANENT_UNATTENDED_COMMISSIONING_GATES,
    PERMANENT_UNATTENDED_REQUIREMENTS_REMAINING,
    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_FAULT,
    STATE_MANUAL_OWNERSHIP, STATE_MONITORING, STATE_PAUSED,
    STATE_RECOVERY_REQUIRED,
    SUPERVISED_COMMISSIONING_AUTHORIZATION_SCHEMA,
    SUPERVISED_COMMISSIONING_GATES,
    SUPERVISED_COMMISSIONING_REQUIREMENTS_REMAINING,
    encode_schedule, load_execution_authorization,
)
from ari_sofar.ems_controller.snapshot_client import SnapshotReadClient
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, FakeOwnership,
)
from test_ems_controller import FakeClock
from test_shared_acquisition import (
    FakeReadTransport, _OwnerSnapshotClient, _owner,
)

ROOT = Path(__file__).parents[1]


def _supervised_authorization_payload(*, gates: dict | None = None,
                                      authorization_id: str = "sup-1",
                                      operator_id: str = "operator-a",
                                      operator_present: bool = True) -> dict:
    gate_values = {name: True for name in SUPERVISED_COMMISSIONING_GATES}
    if not operator_present:
        gate_values["operator_present_direct_supervision"] = False
    if gates:
        gate_values.update(gates)
    return {
        "schema": SUPERVISED_COMMISSIONING_AUTHORIZATION_SCHEMA,
        "authorization_id": authorization_id,
        "operator_id": operator_id,
        "device_id": "inverter_home",
        "firmware": "V120005",
        "protocol_version": "01.36",
        "gateway_channel": "inverter_1",
        "slave_id": 1,
        "profile": "fixed_passive",
        "issued_at": "2026-12-01T00:00:00+00:00",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "restoration_allowed_modes": [0, 3],
        "scopes": [
            {"kind": "operating_mode", "register_address": 0x1110,
             "width": 1, "function_code": 16, "allowed_values": [0, 3]},
            {"kind": "passive_schedule", "register_address": 0x1187,
             "width": 6, "function_code": 16, "require_blo_le_bup": True,
             "bounds": {"gdes_w": [-500, 400], "blo_w": [-200, 400],
                        "bup_w": [0, 400]}},
        ],
        "limits": {
            "soc_min_pct": 10, "soc_max_pct": 90,
            "battery_temp_min_c": 0, "battery_temp_max_c": 45,
            "max_charge_power_w": 400, "max_discharge_power_w": 400,
        },
        "supervised_commissioning_gate": gate_values,
        "max_commands": 4,
    }


def _write_supervised_config(tmp_path: Path, *,
                             gates: dict | None = None,
                             authorization_id: str = "sup-1",
                             source: str = "gateway",
                             snapshot_port: int = 28082,
                             api_enabled: bool = False) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    read_token = tmp_path / "gateway.token"
    read_token.write_text("read-token")
    read_token.chmod(0o600)
    write_token = tmp_path / "commissioning-write.token"
    write_token.write_text("commissioning-write-token")
    write_token.chmod(0o600)
    ownership_token = tmp_path / "ownership.token"
    ownership_token.write_text("ownership-token")
    ownership_token.chmod(0o600)
    auth = tmp_path / "supervised-authorization.json"
    auth.write_text(json.dumps(_supervised_authorization_payload(
        gates=gates, authorization_id=authorization_id)))
    auth.chmod(0o600)
    api_token = tmp_path / "api.token"
    api_token.write_text("api-token")
    api_token.chmod(0o600)
    config_token = tmp_path / "configuration.token"
    config_token.write_text("configuration-token")
    config_token.chmod(0o600)
    snapshot_block = ""
    if source == "snapshot":
        snapshot_block = f'''
[snapshot]
address = "127.0.0.1"
port = {snapshot_port}
token_file = "{tmp_path / 'api.token'}"
use_tls = false
network_timeout_s = 4.0
'''
    path = tmp_path / "controller.toml"
    path.write_text(f'''enabled = true
device_id = "inverter_home"
profile = "fixed_passive"
source = "{source}"
poll_interval_s = 1.0
freshness_max_age_s = 30.0
mask_refresh_s = 300.0
mask_max_age_s = 360.0
comm_backoff_s = [1.0, 2.0, 5.0, 10.0, 30.0]
state_persist_interval_s = 60.0
state_dir = "{tmp_path / 'controller-state'}"

[desired]
mode = 3
gdes_w = 0
blo_w = 100
bup_w = 400
timeout_s = 0
timeout_action = 0

[gateway]
address = "127.0.0.1"
port = 18080
channel = "inverter_1"
slave_id = 1
token_file = "{read_token}"
use_tls = false
network_timeout_s = 4.0
{snapshot_block}
[execution]
enabled = true
mode = "supervised_commissioning"
authorization_file = "{auth}"
write_token_file = "{write_token}"
ownership_address = "127.0.0.1"
ownership_port = 18082
ownership_token_file = "{ownership_token}"
ownership_ttl_s = 30.0
write_cooldown_s = 0.0
max_writes_per_boot = 10
verify_interval_s = 1.0
startup_preflight_timeout_s = 10.0
communication_loss_limit = 3

[api]
enabled = {str(api_enabled).lower()}
bind_address = "127.0.0.1"
port = 18090
token_file = "{api_token}"
configuration_token_file = "{config_token}"

[event_log]
max_bytes = 1048576
max_files = 4
fsync = false
''', encoding="utf-8")
    return path


def _supervised_controller(tmp_path: Path, *,
                           gateway: FakeAutonomousGateway | None = None,
                           ownership: FakeOwnership | None = None,
                           gates: dict | None = None,
                           authorization_id: str = "sup-1",
                           source: str = "gateway",
                           clock: FakeClock | None = None):
    gateway = gateway or FakeAutonomousGateway()
    ownership = ownership or FakeOwnership()
    config = load_controller_config(_write_supervised_config(
        tmp_path, gates=gates, authorization_id=authorization_id,
        source=source))
    clock = clock or FakeClock()
    controller = ShadowController(
        config, transport=__import__("test_ems_controller").ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    return controller, gateway, ownership, clock


class SimulatedCommandTransport:
    """Simulated command transport over the local snapshot's register words.

    No network/serial transport is opened; write acknowledgements and immediate
    readback are represented in-memory and update the same words consumed by
    the local acquisition snapshot owner.
    """

    def __init__(self, words: dict[int, int]):
        self.words = words
        self.reads: list[tuple[int, int]] = []
        self.write_attempts: list[tuple[int, list[int]]] = []
        self.writes: list[tuple[int, list[int]]] = []
        self._lease: dict | None = None

    def read(self, address: int, count: int) -> ReadOutcome:
        self.reads.append((address, count))
        return ReadOutcome(True, [self.words.get(address + offset, 0)
                                  for offset in range(count)])

    def write_words(self, register_address: int, words: list[int], *,
                    request_id: str | None = None,
                    nonce: str | None = None) -> dict:
        words = list(words)
        self.write_attempts.append((register_address, words))
        for offset, word in enumerate(words):
            self.words[register_address + offset] = word
        self.writes.append((register_address, words))
        return {
            "request_status": "success",
            "protocol": "ari-rtu-gateway/1",
            "request_id": request_id,
            "operation": "write",
            "function_code": 16,
            "register_address": register_address,
            "quantity": len(words),
            "words": words,
            "write_acknowledged": True,
            "physical_transmission": True,
            "readback_raw_words": words,
        }

    def acquire_command_ownership(self, owner_id: str, *, ttl_s: float,
                                  reason: str | None = None) -> dict:
        self._lease = {
            "lease_id": "sim-lease-1", "owner_id": owner_id,
            "mode": "autonomous_control", "ttl_s": ttl_s,
            "channel": "inverter_1", "slave_id": 1,
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36",
        }
        return {"ownership": dict(self._lease)}

    def renew_command_ownership(self, owner_id: str, *, ttl_s: float,
                                reason: str | None = None) -> dict:
        return self.acquire_command_ownership(
            owner_id, ttl_s=ttl_s, reason=reason)

    def release_command_ownership(self, *, reason: str | None = None) -> dict:
        self._lease = None
        return {"ownership": {"released": True}}


def test_supervised_config_authorization_and_requirement_separation(tmp_path):
    example = load_controller_config(ROOT / "config.ems-controller.example.toml")
    assert example.execution.mode == EXECUTION_MODE_PERMANENT
    assert example.execution.enabled is False
    assert example.public_dict()["execution"]["mode"] == \
        EXECUTION_MODE_PERMANENT

    controller, gateway, ownership, _ = _supervised_controller(tmp_path / "ok")
    try:
        auth = load_execution_authorization(controller.config)
        assert auth["mode"] == EXECUTION_MODE_SUPERVISED
        assert auth["operator_id"] == "operator-a"
        assert auth["authorization_id"] == "sup-1"
        assert auth["single_activation_attempt"] is True
        assert auth["unattended_reactivation_allowed"] is False
        status = controller.execution_status()
        assert status["execution_mode"] == EXECUTION_MODE_SUPERVISED
        assert status["supervised_commissioning"] is True
        assert status["enabled"] is True
        assert status["configured"] is True
        assert status["authorization"]["mode"] == EXECUTION_MODE_SUPERVISED
        assert status["authorization"]["operator_id"] == "operator-a"
        assert status["authorization"]["supervised_commissioning_blockers"] == []
        assert status["permanent_unattended_gates_required"] == list(
            PERMANENT_UNATTENDED_COMMISSIONING_GATES)
        assert status["permanent_unattended_requirements_remaining"] == list(
            PERMANENT_UNATTENDED_REQUIREMENTS_REMAINING)
        assert status["supervised_commissioning_requirements"] == list(
            SUPERVISED_COMMISSIONING_REQUIREMENTS_REMAINING)
        assert status["supervised_commissioning_gates_required"] == list(
            SUPERVISED_COMMISSIONING_GATES)
        # Supervised gates are separate from permanent unattended gates; the
        # latter remain visible and are not falsely marked satisfied.
        assert not (set(status["supervised_commissioning_gates_required"]) &
                    set(status["permanent_unattended_gates_required"]))
        assert gateway.write_attempts == []
        assert ownership.history == []
    finally:
        controller.close()

    # Missing supervised supervision gate fails closed without writes.
    missing, gateway2, ownership2, _ = _supervised_controller(
        tmp_path / "missing", gates={"operator_present_direct_supervision": False})
    try:
        status = missing.execution_status()
        assert status["configured"] is False
        assert status["authorization"]["category"] == \
            "supervised_commissioning_requirements_unresolved"
        assert "operator_present_direct_supervision" in \
            status["authorization"]["commissioning_blockers"]
        result = missing.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == \
            "supervised_commissioning_requirements_unresolved"
        assert "operator_present_direct_supervision" in result["blockers"]
        assert gateway2.write_attempts == []
        assert ownership2.history == []
    finally:
        missing.close()

    # A permanent schema cannot satisfy supervised mode (and vice versa).
    bad = tmp_path / "wrong-schema"
    bad.mkdir()
    path = _write_supervised_config(bad)
    auth_path = bad / "supervised-authorization.json"
    data = json.loads(auth_path.read_text())
    data["schema"] = "ari_sofar_ems_controller_autonomous_authorization_v1"
    auth_path.write_text(json.dumps(data))
    controller_bad = ShadowController(
        load_controller_config(path),
        transport=__import__("test_ems_controller").ReadOnlyFakeTransport(),
        execution_reader=FakeAutonomousGateway(),
        execution_writer=FakeAutonomousGateway(),
        execution_ownership=FakeOwnership(), clock=FakeClock().monotonic,
        wall_clock=FakeClock().wall)
    try:
        result = controller_bad.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "authorization_invalid"
    finally:
        controller_bad.close()

    invalid_mode = tmp_path / "invalid-mode"
    invalid_mode.mkdir()
    path2 = _write_supervised_config(invalid_mode)
    path2.write_text(path2.read_text().replace(
        'mode = "supervised_commissioning"', 'mode = "unsafe"'))
    with pytest.raises(ControllerConfigError):
        load_controller_config(path2)


def test_supervised_single_attempt_continuous_monitoring_and_restore(tmp_path):
    controller, gateway, ownership, _ = _supervised_controller(tmp_path)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert started["execution_mode"] == EXECUTION_MODE_SUPERVISED
        # The activation summary/audit must report actual physical transmission
        # consistently with the verified gateway writes (not default false).
        assert started["physical_transmission"] is True
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        assert [(addr, words) for addr, words in gateway.writes] == [
            (0x1110, [3]), (0x1187, encode_schedule(FIXED_PASSIVE))]
        assert all(addr != 0x1184 for addr, _ in gateway.writes)
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["supervised_attempt"]["consumed"] is True
        assert status["supervised_attempt"]["state"] == "succeeded"
        assert status["supervised_attempt"]["authorization_id"] == "sup-1"
        assert status["supervised_attempt"]["operator_id"] == "operator-a"
        assert status["supervised_attempt"]["physical_transmission"] is True
        assert status["write_count_boot"] == 2
        activation_events = [
            event for event in controller.events(limit=100)["events"]
            if event["event"] in (
                "supervised_ems_activated", "autonomous_ems_activated",
                "autonomous_command_verified")]
        assert activation_events
        assert all(event["details"]["physical_transmission"] is True
                   for event in activation_events)
        assert status["single_activation_attempt_consumed"] is True
        assert status["supervised_monitor"]["checks"] == 1
        assert status["supervised_monitor"]["battery_temperature_c"] == 7
        assert status["supervised_monitor"]["bms_protection_0_raw"] == 0
        assert status["supervised_monitor"]["bms_protection_1_raw"] == 0
        assert status["supervised_monitor"]["bms_alarms_raw"] == 0
        assert status["restoration_required"] is True
        original = json.loads(
            (tmp_path / "controller-state" / "original-snapshot.json").read_text())
        assert original["original"]["mode"] == 0
        assert original["original"]["gdes_w"] == 0
        assert original["original"]["blo_w"] == 0
        assert original["original"]["bup_w"] == 0

        # Continuous safe monitoring: zero writes, no reactivation.
        writes_before = len(gateway.write_attempts)
        monitored = controller.execution.supervise()
        assert monitored["state"] == STATE_ACTIVE
        assert monitored["supervised_monitor"]["checks"] == 2
        assert monitored["supervised_monitor"]["monitoring_active"] is True
        assert len(gateway.write_attempts) == writes_before

        # Battery safety violation is detected and stops writes with no
        # automatic retry/reactivation; restoration obligation remains.
        gateway.blocks[0x0604] = [4000, 0, 0, 60, 70, 99]
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "supervised_battery_or_protection_monitoring_blocked"
        assert "battery_temperature_out_of_bounds" in \
            blocked["last_preflight_blockers"]
        assert blocked["supervised_monitor"]["monitoring_active"] is False
        assert blocked["ownership"]["held"] is False
        assert ownership.holder is None
        assert len(gateway.write_attempts) == writes_before
        assert blocked["restoration_required"] is True
        events = [e["event"] for e in controller.events(limit=100)["events"]]
        assert "supervised_monitoring_blocked" in events
        assert "autonomous_command_verified" in events

        # Further supervision does nothing automatically.
        assert controller.execution.supervise()["state"] == STATE_FAULT
        assert len(gateway.write_attempts) == writes_before

        # Restore requires a safe fresh preflight (battery temp back in range).
        gateway.blocks[0x0604] = [4000, 0, 0, 7, 70, 99]
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_writes = gateway.writes[writes_before:]
        assert [addr for addr, _ in restore_writes] == [0x1187, 0x1110]
        assert restore_writes[0][1] == encode_schedule(
            {"gdes_w": 0, "blo_w": 0, "bup_w": 0})
        assert restore_writes[1][1] == [0]
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        final = controller.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert final["supervised_attempt"]["state"] == "restored"
        assert final["supervised_attempt"]["restoration_verified"] is True
        assert final["ownership"]["held"] is False
        assert ownership.holder is None

        # Reusing the same explicit authorization cannot start a second
        # supervised attempt.
        retry = controller.start_ems()
        assert retry["request_status"] == "failure"
        assert retry["error_category"] == \
            "supervised_activation_already_attempted"
        assert "supervised_activation_already_attempted" in retry["blockers"]
        assert len(gateway.write_attempts) == writes_before + 2
        assert controller.execution_status()["actions"]["start"]["available"] \
            is False
        assert controller.execution_status()["actions"]["start"]["reason"] == \
            "single_activation_attempt_consumed"
    finally:
        controller.close()


def test_supervised_low_temperature_eligibility_and_genuine_blockers(tmp_path):
    # Actual ARI conditions: known V010033 firmware, low-temperature indication
    # bit 12/28 asserted, BMS protection words 0/0, cell/battery temperature
    # 7 C, fresh dynamic charge limit 2.66 A covering the fixed 0/100/400 target.
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x9016] = [4096, 0]
    gateway.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 0, 0]
    controller, gateway, ownership, _ = _supervised_controller(
        tmp_path / "low-temp-eligible", gateway=gateway)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "success", result
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        monitor = status["supervised_monitor"]
        assert monitor["bms_firmware"] == "V010033"
        assert monitor["bms_cell_temperature_c"] == 7.0
        assert monitor["bms_flag_set"] is True
        eligibility = monitor["charging_eligibility"]
        assert eligibility["eligible"] is True
        assert eligibility["status"] == "eligible"
        assert eligibility["low_temperature_indication_only"] is True
        assert eligibility["charging_prohibition_confirmed"] is False
        assert eligibility["minimum_cell_temperature_c"] == 7.0
        assert eligibility["dynamic_charge_current_limit_a"] == 2.66
        assert eligibility["approximate_charge_current_a"] == 1.0
        assert eligibility["blockers"] == []
        assert "bms_low_temperature_charging_indication" in eligibility["warnings"]
        # Continuous monitoring remains eligible; no extra writes.
        writes_after_start = len(gateway.write_attempts)
        assert controller.execution.supervise()["state"] == STATE_ACTIVE
        assert len(gateway.write_attempts) == writes_after_start
    finally:
        controller.close()

    # 5.0 C is the indication activation threshold, not a 10.9 C charging
    # permission gate: charging remains eligible above the 0 C protection floor.
    gateway_5c = FakeAutonomousGateway()
    gateway_5c.blocks[0x9016] = [4096, 0]
    gateway_5c.blocks[0x0604] = [4000, 0, 0, 5, 70, 99]
    gateway_5c.blocks[0x900E] = [70, 4000, 0, 50, 70, 99, 0, 0]
    controller_5c, _, _, _ = _supervised_controller(
        tmp_path / "low-temp-5c", gateway=gateway_5c)
    try:
        assert controller_5c.start_ems()["request_status"] == "success"
        eligibility_5c = controller_5c.execution_status()[
            "supervised_monitor"]["charging_eligibility"]
        assert eligibility_5c["eligible"] is True
        assert eligibility_5c["minimum_cell_temperature_c"] == 5.0
    finally:
        controller_5c.close()

    # Missing BMS firmware identification blocks low-temperature eligibility.
    gateway_no_fw = FakeAutonomousGateway()
    gateway_no_fw.blocks[0x9016] = [4096, 0]
    gateway_no_fw.blocks[0x900B] = [0]
    controller_no_fw, gateway_no_fw, ownership_no_fw, _ = _supervised_controller(
        tmp_path / "bms-no-firmware", gateway=gateway_no_fw)
    try:
        blocked = controller_no_fw.start_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "preflight_blocked"
        assert "bms_firmware_identification_missing" in blocked["blockers"]
        assert gateway_no_fw.write_attempts == []
        assert ownership_no_fw.holder is None
    finally:
        controller_no_fw.close()

    # Unknown alarm bits remain blockers even when bit 12/28 is the known
    # low-temperature indication.
    gateway_unknown = FakeAutonomousGateway()
    gateway_unknown.blocks[0x9016] = [4096 | 8192, 0]
    controller_unknown, gateway_unknown, ownership_unknown, _ = _supervised_controller(
        tmp_path / "bms-unknown-alarm", gateway=gateway_unknown)
    try:
        blocked = controller_unknown.start_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "preflight_blocked"
        assert "bms_alarm_bits_unresolved" in blocked["blockers"]
        assert "bms_alarm_bit28_unresolved" not in blocked["blockers"]
        assert gateway_unknown.write_attempts == []
        assert ownership_unknown.holder is None
        status = controller_unknown.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["supervised_attempt"]["consumed"] is True
        assert status["supervised_attempt"]["state"] == "preflight_blocked"
        assert status["restoration_required"] is False
        again = controller_unknown.start_ems()
        assert again["request_status"] == "failure"
        assert again["error_category"] == \
            "supervised_activation_already_attempted"
        assert gateway_unknown.write_attempts == []
    finally:
        controller_unknown.close()

    # Genuine BMS protection bits remain blockers.
    gateway_protection = FakeAutonomousGateway()
    gateway_protection.blocks[0x9016] = [4096, 0]
    gateway_protection.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
    controller_protection, gateway_protection, ownership_protection, _ = \
        _supervised_controller(tmp_path / "bms-protection",
                               gateway=gateway_protection)
    try:
        blocked = controller_protection.start_ems()
        assert blocked["request_status"] == "failure"
        assert "bms_protection_active" in blocked["blockers"]
        assert gateway_protection.write_attempts == []
        assert ownership_protection.holder is None
    finally:
        controller_protection.close()

    # At or below 0 C the manufacturer low-temperature charging boundary blocks.
    gateway_cold = FakeAutonomousGateway()
    gateway_cold.blocks[0x9016] = [4096, 0]
    gateway_cold.blocks[0x0604] = [4000, 0, 0, 0, 70, 99]
    gateway_cold.blocks[0x900E] = [70, 4000, 0, 0, 70, 99, 0, 0]
    controller_cold, gateway_cold, ownership_cold, _ = _supervised_controller(
        tmp_path / "bms-cold", gateway=gateway_cold)
    try:
        blocked = controller_cold.start_ems()
        assert blocked["request_status"] == "failure"
        assert "bms_cell_temperature_below_charging_minimum" in blocked["blockers"]
        assert gateway_cold.write_attempts == []
        assert ownership_cold.holder is None
    finally:
        controller_cold.close()

    # Dynamic charge current limit: zero/denied blocks, and a positive limit
    # below the proposed fixed-profile current blocks.
    gateway_zero_limit = FakeAutonomousGateway()
    gateway_zero_limit.blocks[0x9016] = [4096, 0]
    gateway_zero_limit.blocks[0x0644] = [0, 1333]
    controller_zero, gateway_zero, ownership_zero, _ = _supervised_controller(
        tmp_path / "bms-zero-current-limit", gateway=gateway_zero_limit)
    try:
        blocked = controller_zero.start_ems()
        assert blocked["request_status"] == "failure"
        assert "battery_current_limit_missing_or_stale" in blocked["blockers"]
        assert gateway_zero.write_attempts == []
        assert ownership_zero.holder is None
    finally:
        controller_zero.close()

    gateway_small_limit = FakeAutonomousGateway()
    gateway_small_limit.blocks[0x9016] = [4096, 0]
    gateway_small_limit.blocks[0x0644] = [50, 1333]
    controller_small, gateway_small, ownership_small, _ = _supervised_controller(
        tmp_path / "bms-small-current-limit", gateway=gateway_small_limit)
    try:
        blocked = controller_small.start_ems()
        assert blocked["request_status"] == "failure"
        assert "proposed_battery_current_exceeds_limit" in blocked["blockers"]
        assert gateway_small.write_attempts == []
        assert ownership_small.holder is None
    finally:
        controller_small.close()

    # Battery temperature authorization violation also fails closed before
    # ownership/write.
    gateway_battery = FakeAutonomousGateway()
    gateway_battery.blocks[0x0604] = [4000, 0, 0, 60, 70, 99]
    controller_battery, gateway_battery, ownership_battery, _ = \
        _supervised_controller(tmp_path / "battery-temp",
                               gateway=gateway_battery)
    try:
        result = controller_battery.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "preflight_blocked"
        assert "battery_temperature_out_of_bounds" in result["blockers"]
        assert gateway_battery.write_attempts == []
        assert ownership_battery.holder is None
    finally:
        controller_battery.close()

    # Continuous monitoring detects an unknown alarm/protection change while
    # active and stops writes without automatic retry/restore.
    gateway_monitor = FakeAutonomousGateway()
    gateway_monitor.blocks[0x9016] = [4096, 0]
    controller_monitor, gateway_monitor, ownership_monitor, _ = \
        _supervised_controller(tmp_path / "monitor-bms",
                               gateway=gateway_monitor)
    try:
        assert controller_monitor.start_ems()["request_status"] == "success"
        writes_before = len(gateway_monitor.write_attempts)
        gateway_monitor.blocks[0x9016] = [4096 | 8192, 0]
        status = controller_monitor.execution.supervise()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == \
            "supervised_battery_or_protection_monitoring_blocked"
        assert "bms_alarm_bits_unresolved" in status["last_preflight_blockers"]
        assert len(gateway_monitor.write_attempts) == writes_before
        assert ownership_monitor.holder is None
        assert status["restoration_required"] is True
    finally:
        controller_monitor.close()


def _mask_words_for(base: int, supported_addresses) -> list[int]:
    value = 0
    for offset in range(4):
        value |= 1 << offset
    for address in supported_addresses:
        value |= 1 << (address - base)
    return [(value >> (16 * (3 - index))) & 0xFFFF
            for index in range(4)]


def _partial_fault_gateway() -> FakeAutonomousGateway:
    gateway = FakeAutonomousGateway()
    supported = (
        [0x0404] +
        list(range(0x0405, 0x0411)) +
        list(range(0x0432, 0x043E)))
    gateway.blocks[0x0400] = _mask_words_for(0x0400, supported)
    gateway.blocks[0x0405] = [0] * 18
    gateway.blocks[0x0432] = [0] * 12
    return gateway


def test_supervised_partial_fault_mask_reads_supported_ranges_and_readiness(
        tmp_path):
    gateway = _partial_fault_gateway()
    controller, gateway, ownership, _ = _supervised_controller(
        tmp_path / "partial-mask", gateway=gateway)
    try:
        status = controller.execution_status()
        readiness = status["start_readiness"]
        assert status["actions"]["start"]["available"] is True
        assert readiness["evaluated"] is True
        assert readiness["ready"] is True
        assert readiness["blockers"] == []
        coverage = readiness["fault_coverage"]
        assert coverage["supported_fault_word_count"] == 24
        assert coverage["read_supported_fault_word_count"] == 24
        assert coverage["unsupported_fault_words"] == [
            "0x0411", "0x0412", "0x0413", "0x0414", "0x0415", "0x0416"]
        assert coverage["mask_unsupported_words_not_required"] is True
        assert coverage["unsupported_words_treated_as_zero"] is False
        assert readiness["firmware_unsupported_fault_words"] == [
            "0x0411", "0x0412", "0x0413", "0x0414", "0x0415", "0x0416"]
        assert readiness["unsupported_fault_words_treated_as_zero"] is False
        assert status["single_activation_attempt_consumed"] is False
        assert status["supervised_attempt"] is None
        assert gateway.write_attempts == []
        assert ownership.history == []

        # Fault detection on a mask-supported word remains active.
        gateway.blocks[0x0405] = [1] + [0] * 17
        blocked_status = controller.execution_status()
        assert blocked_status["actions"]["start"]["available"] is False
        assert "inverter_fault_present" in \
            blocked_status["start_readiness"]["blockers"]
        assert "inverter_fault_present" in \
            blocked_status["actions"]["start"]["blockers"]
        assert gateway.write_attempts == []
        assert blocked_status["single_activation_attempt_consumed"] is False
        gateway.blocks[0x0405] = [0] * 18

        reads_before = list(gateway.reads)
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        new_reads = gateway.reads[len(reads_before):]
        assert (0x0405, 12) in new_reads
        assert (0x0432, 12) in new_reads
        assert (0x0405, 18) not in new_reads
    finally:
        controller.close()


def test_supervised_partial_fault_mask_distinguishes_supported_read_failures(
        tmp_path):
    class FaultReadFailureGateway(FakeAutonomousGateway):
        def read(self, address, count):
            if address == 0x0405:
                self.reads.append((address, count))
                return ReadOutcome(
                    False, None, "timeout",
                    "synthetic supported fault read timeout",
                    retryable_communication_error=True)
            return super().read(address, count)

    gateway_fail = _partial_fault_gateway()
    gateway_fail.__class__ = FaultReadFailureGateway
    controller_fail, _, _, _ = _supervised_controller(
        tmp_path / "partial-fail", gateway=gateway_fail)
    try:
        status = controller_fail.execution_status()
        readiness = status["start_readiness"]
        assert status["actions"]["start"]["available"] is False
        assert "communication_unavailable:fault_words_1_18" in \
            readiness["preflight_blockers"]
        assert "fault_word_coverage_incomplete" in \
            readiness["preflight_blockers"]
        assert "mask_unsupported:fault_words_1_18" not in \
            readiness["preflight_blockers"]
        assert readiness["firmware_unsupported_fault_words"] == [
            "0x0411", "0x0412", "0x0413", "0x0414", "0x0415", "0x0416"]
        assert status["single_activation_attempt_consumed"] is False
        assert gateway_fail.write_attempts == []
    finally:
        controller_fail.close()

    class FaultReadStaleGateway(FakeAutonomousGateway):
        def read(self, address, count):
            if address == 0x0405:
                self.reads.append((address, count))
                return ReadOutcome(
                    True, [0] * count, age_s=999.0,
                    source="synthetic_stale")
            return super().read(address, count)

    gateway_stale = _partial_fault_gateway()
    gateway_stale.__class__ = FaultReadStaleGateway
    controller_stale, _, _, _ = _supervised_controller(
        tmp_path / "partial-stale", gateway=gateway_stale)
    try:
        status = controller_stale.execution_status()
        readiness = status["start_readiness"]
        assert status["actions"]["start"]["available"] is False
        assert "stale_evidence:fault_words_1_18" in \
            readiness["preflight_blockers"]
        assert "fault_word_coverage_incomplete" in \
            readiness["preflight_blockers"]
        assert "mask_unsupported:fault_words_1_18" not in \
            readiness["preflight_blockers"]
        assert status["single_activation_attempt_consumed"] is False
        assert gateway_stale.write_attempts == []
    finally:
        controller_stale.close()


def test_supervised_start_readiness_aggregates_all_blockers_read_only(
        tmp_path):
    gateway = _partial_fault_gateway()
    gateway.blocks[0x0604] = [4000, 0, 0, 60, 70, 99]
    gateway.blocks[0x1184] = [1, 0]
    gateway.blocks[0x900E] = [70, 4000, 0, 7, 70, 99, 1, 0]
    controller, _, ownership, _ = _supervised_controller(
        tmp_path / "all-blockers", gateway=gateway)
    execution_path = Path(controller.config.state_dir) / "execution.json"
    assert not execution_path.exists()
    try:
        first = controller.execution_status()
        second = controller.execution_status()
        readiness = second["start_readiness"]
        blockers = readiness["blockers"]
        assert first["start_readiness"]["blockers"] == blockers
        assert second["actions"]["start"]["available"] is False
        assert second["actions"]["start"]["reason"] == "preflight_blocked"
        assert second["actions"]["start"]["blockers"] == blockers
        assert "battery_temperature_out_of_bounds" in blockers
        assert "bms_protection_active" in blockers
        assert "timeout_action_precondition" in blockers
        assert "fault_word_coverage_incomplete" not in blockers
        assert "mask_unsupported:fault_words_1_18" not in blockers
        assert "battery_temperature_out_of_bounds" in \
            readiness["preflight_blockers"]
        assert second["single_activation_attempt_consumed"] is False
        assert second["supervised_attempt"] is None
        assert gateway.write_attempts == []
        assert ownership.history == []
        assert not execution_path.exists()
    finally:
        controller.close()


def test_supervised_start_readiness_reports_ownership_conflict(tmp_path):
    class ConflictOwnership(FakeOwnership):
        def ownership_status(self):
            return {
                "contract": "ari_sofar_local_acquisition_snapshot_v1",
                "ownership": {
                    "lease": {
                        "mode": "manual_control",
                        "owner_id": "manual-session",
                    },
                    "local_acquisition_allowed": False,
                    "local_acquisition_paused_for_manual": True,
                    "control_reservation_active": True,
                    "write_authority": False,
                },
            }

    ownership = ConflictOwnership()
    controller, gateway, _, _ = _supervised_controller(
        tmp_path / "ownership-conflict",
        gateway=_partial_fault_gateway(), ownership=ownership)
    try:
        status = controller.execution_status()
        readiness = status["start_readiness"]
        assert status["actions"]["start"]["available"] is False
        assert "ownership_conflict" in readiness["ownership_blockers"]
        assert "ownership_conflict" in readiness["blockers"]
        assert "ownership_conflict" in status["actions"]["start"]["blockers"]
        assert ownership.history == []
        assert gateway.write_attempts == []
        assert status["single_activation_attempt_consumed"] is False
    finally:
        controller.close()


def test_supervised_historical_failed_attempt_is_distinct_from_current_readiness(
        tmp_path):
    gateway = _partial_fault_gateway()
    gateway.fail_read = True
    controller, gateway, ownership, clock = _supervised_controller(
        tmp_path / "historical-failed", gateway=gateway)
    try:
        failed = controller.start_ems()
        assert failed["request_status"] == "failure", failed
        failed_exec = controller.execution_status()
        assert failed_exec["state"] == STATE_COMMUNICATION_LOST
        attempt = failed_exec["supervised_attempt"]
        assert attempt["state"] == "preflight_blocked"
        assert attempt["consumed"] is True
        assert attempt["physical_transmission"] is False
        config = controller.config
    finally:
        controller.close()

    gateway.fail_read = False
    auth_path = Path(config.execution.authorization_file)
    fresh_auth = json.loads(auth_path.read_text())
    fresh_auth["authorization_id"] = "sup-fresh"
    auth_path.write_text(json.dumps(fresh_auth))
    auth_path.chmod(0o600)
    restarted = ShadowController(
        config, transport=__import__("test_ems_controller").ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(), clock=clock.monotonic,
        wall_clock=clock.wall)
    execution_path = Path(config.state_dir) / "execution.json"
    before_bytes = execution_path.read_bytes()
    try:
        status = restarted.execution_status()
        current = status["current_status"]
        assert status["state"] == STATE_FAULT
        assert status["persisted_state"] == STATE_FAULT
        assert status["reason"] == \
            "supervised_session_interrupted_no_automatic_reactivation"
        assert current["state"] == STATE_MONITORING
        assert current["state_label"] == "Ready"
        assert current["tone"] == "good"
        assert current["historical_only"] is True
        assert current["historical_state"] == STATE_FAULT
        assert current["historical_reason"] == \
            "supervised_session_interrupted_no_automatic_reactivation"
        assert current["historical_attempt"]["state"] == "preflight_blocked"
        assert current["historical_attempt"]["consumed"] is True
        assert current["historical_attempt"]["physical_transmission"] is False
        assert status["start_readiness"]["ready"] is True
        assert status["start_readiness"]["blockers"] == []
        assert status["actions"]["start"]["available"] is True
        assert status["single_activation_attempt_consumed"] is False
        assert status["supervised_attempt"]["consumed"] is True
        assert status["supervised_attempt"]["authorization_id"] == "sup-1"
        assert status["recovery_required"] is False
        assert status["persisted_recovery_required"] is True
        assert status["bms_charging_eligibility"]["eligible"] is True
        assert status["bms_charging_eligibility"]["status"] == "eligible"
        assert status["bms_charging_eligibility_scope"] == \
            "current_readiness"
        assert status["supervised_monitor_scope"] == \
            "historical_previous_attempt"
        assert status["bms_charging_eligibility"][
            "blockers"] == []
        assert status["historical_supervised_monitor_eligibility"][
            "status"] == "blocked"
        assert gateway.write_attempts == []
        assert execution_path.read_bytes() == before_bytes
        # Repeated read-only status evaluation does not consume the fresh
        # authorization or alter persisted audit/execution evidence.
        second = restarted.execution_status()
        assert second["actions"]["start"]["available"] is True
        assert second["single_activation_attempt_consumed"] is False
        assert execution_path.read_bytes() == before_bytes
        assert auth_path.read_bytes() != b""
    finally:
        restarted.close()


def test_supervised_restart_and_communication_loss_never_auto_reactivate(
        tmp_path):
    controller, gateway, ownership, clock = _supervised_controller(
        tmp_path / "restart")
    original_path = tmp_path / "restart" / "controller-state" / \
        "original-snapshot.json"
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        digest = json.loads(original_path.read_text())["capture_sha256"]
        writes_after_start = len(gateway.write_attempts)
        # Communication loss in supervised mode stops writes and never enters
        # automatic recovery/reactivation.
        gateway.fail_read = True
        lost = controller.execution.supervise()
        assert lost["state"] == STATE_COMMUNICATION_LOST
        assert lost["reason"] == \
            "supervised_communication_lost_no_automatic_recovery"
        assert len(gateway.write_attempts) == writes_after_start
        assert ownership.holder is None
        gateway.fail_read = False
        # Even after communication returns, supervise does not reactivate.
        again = controller.execution.supervise()
        assert again["state"] == STATE_COMMUNICATION_LOST
        assert len(gateway.write_attempts) == writes_after_start
        assert again["restoration_required"] is True
        # Explicit Stop & Restore remains available and restores original.
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert json.loads(original_path.read_text())["capture_sha256"] == digest
    finally:
        controller.close()

    # Controller restart while supervised-active: no automatic recovery write.
    controller2, gateway2, ownership2, clock2 = _supervised_controller(
        tmp_path / "restart-active")
    try:
        assert controller2.start_ems()["request_status"] == "success"
        writes_after_start = len(gateway2.write_attempts)
        config = controller2.config
        controller2.close()
    except Exception:
        controller2.close()
        raise
    restarted = ShadowController(
        config, transport=__import__("test_ems_controller").ReadOnlyFakeTransport(),
        execution_reader=gateway2, execution_writer=gateway2,
        execution_ownership=FakeOwnership(), clock=clock2.monotonic,
        wall_clock=clock2.wall)
    try:
        status = restarted.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == \
            "supervised_session_interrupted_no_automatic_reactivation"
        assert status["restoration_required"] is True
        assert status["ownership"]["held"] is False
        assert status["current_status"]["state"] == STATE_FAULT
        assert status["current_status"]["historical_only"] is False
        assert status["current_status"]["tone"] == "danger"
        assert status["recovery_required"] is True
        assert restarted.execution.supervise()["state"] == STATE_FAULT
        assert restarted.execution.recover_on_start()["state"] == STATE_FAULT
        assert len(gateway2.write_attempts) == writes_after_start
        restored = restarted.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert gateway2.mode() == 0
    finally:
        restarted.close()


def test_supervised_end_to_end_acquisition_snapshots_and_simulated_transport(
        tmp_path):
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    clock = FakeClock()
    transport = FakeReadTransport()
    # ARI original state before supervised commissioning: mode 0, zero schedule,
    # clear BMS alarm/protection words, safe battery temperature.
    transport.words[0x1110] = 0
    for address in range(0x1187, 0x118D):
        transport.words[address] = 0
    transport.words[0x0404] = 2
    transport.words[0x9014] = 0
    transport.words[0x9015] = 0
    transport.words[0x9016] = 4096
    transport.words[0x9017] = 0
    transport.words[0x900B] = 10033
    transport.words[0x0607] = 7
    owner, _ = _owner(owner_dir, transport, clock, poll_interval_s=1.0,
                      mode_interval_s=5.0, battery_limits_interval_s=5.0,
                      passive_fault_bms_interval_s=10.0)
    owner.run_cycle()

    sim = SimulatedCommandTransport(transport.words)
    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    config = load_controller_config(_write_supervised_config(
        controller_dir, source="snapshot", snapshot_port=18082))
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=_OwnerSnapshotClient(owner),
        clock=clock.monotonic, wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_reader=sim, execution_writer=sim,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        initial = controller.run_cycle()
        assert initial["overall_status"] == "differs"
        assert initial["configuration"]["actual"]["mode"] == 0
        assert initial["configuration"]["actual"]["blo_w"] == 0
        assert initial["acquisition"]["source"] == "snapshot"
        assert initial["acquisition"]["snapshot"]["sequence"] == 1

        started = controller.start_ems()
        assert started["request_status"] == "success", started
        report_protection = controller.status()["evidence"]["protection"]
        assert report_protection["bms_firmware"]["firmware"] == "V010033"
        assert report_protection["bms_cell_temperature_c"] == 7.0
        assert report_protection["bms_alarms_raw"] == 0x10000000
        assert report_protection["charging_eligibility"]["eligible"] is True
        assert report_protection["charging_eligibility"][
            "low_temperature_indication_only"] is True
        assert [(addr, words) for addr, words in sim.writes] == [
            (0x1110, [3]), (0x1187, encode_schedule(FIXED_PASSIVE))]
        assert sim.write_attempts == sim.writes
        assert sim.reads.count((0x1110, 1)) >= 2
        assert sim.reads.count((0x1187, 6)) >= 2
        assert sim._lease is not None
        assert controller.execution_status()["state"] == STATE_ACTIVE
        original = json.loads(
            (controller_dir / "controller-state" /
             "original-snapshot.json").read_text())
        assert original["original"]["mode"] == 0
        assert original["original"]["blo_w"] == 0
        assert original["original"]["bup_w"] == 0

        # Owner produces the next real acquisition snapshot from the updated
        # simulated transport words; controller consumes it and verifies.
        clock.advance(11.0)
        owner.run_cycle()
        matched = controller.run_cycle()
        assert matched["overall_status"] == "matches"
        assert matched["configuration"]["status"] == "matches"
        assert matched["evidence"]["blocks"]["energy_storage_mode"]["decoded"][
            "mode"] == 3
        assert matched["evidence"]["blocks"]["passive_schedule"]["decoded"] == {
            "gdes_w": 0, "blo_w": 100, "bup_w": 400,
            "word_order": "high_first"}
        writes_after_activation = len(sim.write_attempts)
        monitored = controller.execution.supervise()
        assert monitored["state"] == STATE_ACTIVE
        assert monitored["supervised_monitor"]["checks"] >= 2
        assert len(sim.write_attempts) == writes_after_activation

        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_writes = sim.writes[writes_after_activation:]
        assert [addr for addr, _ in restore_writes] == [0x1187, 0x1110]
        assert restore_writes[0][1] == encode_schedule(
            {"gdes_w": 0, "blo_w": 0, "bup_w": 0})
        assert restore_writes[1][1] == [0]
        assert all(addr != 0x1184 for addr, _ in sim.writes)
        assert sim._lease is None
        clock.advance(11.0)
        owner.run_cycle()
        final = controller.run_cycle()
        assert final["configuration"]["actual"]["mode"] == 0
        assert final["configuration"]["actual"]["blo_w"] == 0
        assert final["configuration"]["actual"]["bup_w"] == 0
        final_exec = controller.execution_status()
        assert final_exec["state"] == STATE_MONITORING
        assert final_exec["restoration_required"] is False
        assert final_exec["restoration_verified"] is True
        assert final_exec["supervised_attempt"]["state"] == "restored"
    finally:
        controller.close()
        owner.close()


def test_supervised_post_activation_stale_snapshot_does_not_fake_manual_ownership(
        tmp_path):
    """A pre-write local snapshot must not trigger manual ownership after activation.

    Activation verifies the new schedule through fresh direct readback.  The
    local-acquisition snapshot may still contain the pre-write schedule until
    its next cycle publishes or until the snapshot cache expires.  Supervision
    must not classify that older evidence as an external operator change.
    Genuine post-write external changes must still yield to manual ownership.
    """
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    clock = FakeClock()
    transport = FakeReadTransport()
    transport.words[0x1110] = 0
    for address in range(0x1187, 0x118D):
        transport.words[address] = 0
    transport.words[0x0404] = 2
    transport.words[0x9014] = 0
    transport.words[0x9015] = 0
    transport.words[0x9016] = 4096
    transport.words[0x9017] = 0
    transport.words[0x900B] = 10033
    transport.words[0x0607] = 7
    owner, _ = _owner(owner_dir, transport, clock, poll_interval_s=1.0,
                      mode_interval_s=5.0, battery_limits_interval_s=5.0,
                      passive_fault_bms_interval_s=10.0)
    owner.run_cycle()

    class ClockedOwnerSnapshotClient(_OwnerSnapshotClient):
        def fetch_snapshot(self):
            snapshot = copy.deepcopy(self.owner.snapshot())
            stamp = snapshot.get("cycle_completed_at")
            for block in (snapshot.get("blocks") or {}).values():
                if isinstance(block, dict) and block.get("response_received_at"):
                    block["response_received_at"] = stamp
            return snapshot

    clock.advance(1.0)
    sim = SimulatedCommandTransport(transport.words)
    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    config = load_controller_config(_write_supervised_config(
        controller_dir, source="snapshot", snapshot_port=18082))
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=ClockedOwnerSnapshotClient(owner),
        clock=clock.monotonic, wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_reader=sim, execution_writer=sim,
        execution_ownership=ownership, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        activation_writes = list(sim.write_attempts)
        assert activation_writes
        assert controller.execution_status()["state"] == STATE_ACTIVE

        # The local acquisition owner has not published another snapshot yet,
        # so its snapshot still carries the pre-activation schedule.
        report = controller.run_cycle()
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE, status
        assert status["ownership"]["held"] is True
        assert ownership.holder is not None
        assert status["restoration_required"] is True
        assert status["unresolved_write"] is None
        assert len(sim.write_attempts) == len(activation_writes)
        assert report["configuration"]["status"] == "differs"
        events = [event["event"] for event in
                  controller.events(limit=200)["events"]]
        assert "external_operator_change_detected" not in events
        assert "supervised_prewrite_snapshot_ignored" in events

        # Once local acquisition publishes post-write evidence, supervision
        # verifies the exact profile with zero additional writes.
        clock.advance(11.0)
        owner.run_cycle()
        matched = controller.run_cycle()
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["reason"] == "supervised_fixed_passive_verified_unchanged"
        assert status["ownership"]["held"] is True
        assert status["restoration_required"] is True
        assert status["last_verified_actual"]["schedule_raw"] == [0, 0, 0, 100, 0, 400]
        assert matched["configuration"]["status"] == "matches"
        assert len(sim.write_attempts) == len(activation_writes)

        # A genuine external change observed after activation still yields to
        # manual ownership without overwriting it; restoration stays required.
        external = encode_schedule({"gdes_w": -10, "blo_w": 90, "bup_w": 350})
        for offset, word in enumerate(external):
            transport.words[0x1187 + offset] = word
        clock.advance(11.0)
        owner.run_cycle()
        controller.run_cycle()
        status = controller.execution_status()
        assert status["state"] == STATE_MANUAL_OWNERSHIP
        assert status["reason"] == "external_operator_change_detected"
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["restoration_required"] is True
        assert len(sim.write_attempts) == len(activation_writes)
        events = [event["event"] for event in
                  controller.events(limit=200)["events"]]
        assert "external_operator_change_detected" in events
    finally:
        controller.close()
        owner.close()


def test_permanent_active_monitor_uses_snapshot_reader(tmp_path):
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    clock = FakeClock()
    transport = FakeReadTransport()
    transport.words[0x1110] = 0
    for address in range(0x1187, 0x118D):
        transport.words[address] = 0
    transport.words[0x9016] = 4096
    transport.words[0x9017] = 0
    owner, _ = _owner(owner_dir, transport, clock)
    owner.run_cycle()
    sim = SimulatedCommandTransport(transport.words)
    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    config_path = _write_supervised_config(
        controller_dir, source="snapshot", snapshot_port=18082)
    config_path.write_text(config_path.read_text().replace(
        'mode = "supervised_commissioning"', 'mode = "permanent_autonomous"'))
    auth_path = controller_dir / "supervised-authorization.json"
    supervised_auth = json.loads(auth_path.read_text())
    permanent_auth = {
        key: supervised_auth[key] for key in (
            "device_id", "firmware", "protocol_version", "gateway_channel",
            "slave_id", "profile", "issued_at", "expires_at", "scopes",
            "restoration_allowed_modes", "limits")
    }
    permanent_auth.update({
        "schema": "ari_sofar_ems_controller_autonomous_authorization_v1",
        "commissioning_gate": {
            name: True for name in (
                "bms_alarm_bit28_resolved",
                "bms_protection_and_limits_verified",
                "passive_watchdog_disabled_failure_mode_accepted",
                "inverter_restart_behavior_verified",
                "communication_loss_behavior_verified",
                "controller_restart_recovery_verified",
                "independent_electrical_shutdown_ready",
                "operator_commissioning_approved",
            )},
        "max_commands": 32,
    })
    auth_path.write_text(json.dumps(permanent_auth))
    config = load_controller_config(config_path)
    owner_client = _OwnerSnapshotClient(owner)
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=owner_client, clock=clock.monotonic,
        wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_reader=sim, execution_writer=sim,
        execution_ownership=ownership,
        execution_transaction_reader=sim,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        clock.advance(11.0)
        owner.run_cycle()
        sim.reads.clear()
        fetches_before = owner_client.fetch_count
        monitored = controller.execution.supervise()
        assert monitored["state"] == STATE_ACTIVE
        assert sim.reads == []
        assert owner_client.fetch_count > fetches_before
        assert monitored["ownership"]["held"] is True
        assert monitored["restoration_required"] is True
    finally:
        controller.close()
        owner.close()


def test_supervised_active_monitor_uses_snapshot_reader(
        tmp_path):
    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    clock = FakeClock()
    transport = FakeReadTransport()
    transport.words[0x1110] = 0
    for address in range(0x1187, 0x118D):
        transport.words[address] = 0
    transport.words[0x9016] = 4096
    transport.words[0x9017] = 0
    owner, _ = _owner(owner_dir, transport, clock)
    owner.run_cycle()
    sim = SimulatedCommandTransport(transport.words)
    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    config = load_controller_config(_write_supervised_config(
        controller_dir, source="snapshot", snapshot_port=18082))
    owner_client = _OwnerSnapshotClient(owner)
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=owner_client, clock=clock.monotonic,
        wall_clock=clock.wall)
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_reader=sim, execution_writer=sim,
        execution_ownership=FakeOwnership(),
        execution_transaction_reader=sim,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        clock.advance(11.0)
        owner.run_cycle()
        sim.reads.clear()
        fetches_before = owner_client.fetch_count
        monitored = controller.execution.supervise()
        assert monitored["state"] == STATE_ACTIVE
        assert monitored["supervised_monitor"]["checks"] >= 1
        assert sim.reads == []
        assert owner_client.fetch_count > fetches_before
        # The shared snapshot path is also exposed read-only; the active
        # session/ownership/restoration state is unchanged by status.
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["ownership"]["held"] is True
        assert status["restoration_required"] is True
        assert status["current_status"]["historical_only"] is False
        assert "ownership_conflict" not in status["start_readiness"]["blockers"]
        assert "gateway_command_ownership_conflict" not in \
            status["start_readiness"]["blockers"]
    finally:
        controller.close()
        owner.close()


def test_supervised_authorization_expiry_still_allows_stop_restore(tmp_path):
    controller, gateway, ownership, _ = _supervised_controller(
        tmp_path / "expiry")
    try:
        assert controller.start_ems()["request_status"] == "success"
        writes_after_start = len(gateway.write_attempts)
        auth_path = tmp_path / "expiry" / "supervised-authorization.json"
        data = json.loads(auth_path.read_text())
        data["expires_at"] = "2026-12-02T00:00:00+00:00"
        auth_path.write_text(json.dumps(data))
        # Monitoring stops writes on authorization expiry without automatic
        # recovery/reactivation.
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == "supervised_authorization_invalid"
        assert len(gateway.write_attempts) == writes_after_start
        assert ownership.holder is None
        # Explicit Stop & Restore remains safe using the captured original
        # settings and the bounded restoration scope recorded at start.
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert all(addr != 0x1184 for addr, _ in gateway.writes)
    finally:
        controller.close()


class _RealClock:
    def monotonic(self):
        return time.monotonic()

    def wall(self):
        return datetime.now(timezone.utc)


class _ContentionChannel:
    def __init__(self):
        self.lock = threading.Lock()
        self.overlaps = 0


class _ContentionAcquisitionTransport:
    def __init__(self, words, channel):
        self.words = words
        self.channel = channel
        self.calls = []
        self.disconnected = False

    def read_holding_registers(self, address, quantity):
        if not self.channel.lock.acquire(blocking=False):
            self.channel.overlaps += 1
            raise TimeoutError("synthetic acquisition serial overlap")
        try:
            self.calls.append((address, quantity))
            time.sleep(0.03)
            return [self.words.get(address + offset, 0)
                    for offset in range(quantity)]
        finally:
            self.channel.lock.release()

    def write_holding_register(self, *args, **kwargs):
        raise AssertionError("local acquisition must never write")

    def write_multiple_registers(self, *args, **kwargs):
        raise AssertionError("local acquisition must never write")

    def disconnect(self):
        self.disconnected = True


class _ContentionGateway:
    """Non-blocking gateway/serial fixture shared with local acquisition."""

    def __init__(self, words, channel):
        self.words = words
        self.channel = channel
        self.reads = []
        self.write_attempts = []
        self.writes = []
        self.gateway_busy = 0
        self.renew_calls = []
        self.fail_next_write = False
        self._lease = None

    def read(self, address, count):
        if not self.channel.lock.acquire(blocking=False):
            self.gateway_busy += 1
            return ReadOutcome(
                False, None, "gateway_busy",
                "Serial channel has an active transaction",
                retryable_communication_error=True)
        try:
            self.reads.append((address, count))
            return ReadOutcome(
                True, [self.words.get(address + offset, 0)
                       for offset in range(count)])
        finally:
            self.channel.lock.release()

    def write_words(self, register_address, words, *, request_id=None,
                    nonce=None):
        words = list(words)
        self.write_attempts.append((register_address, words))
        if self.fail_next_write:
            self.fail_next_write = False
            return {
                "request_status": "failure",
                "error_category": "synthetic_write_refused",
                "error_message": "synthetic pre-dispatch refusal",
                "physical_transmission": False,
                "outcome_unknown": False,
                "write_acknowledged": False,
            }
        if not self.channel.lock.acquire(blocking=False):
            self.gateway_busy += 1
            return {
                "request_status": "failure",
                "error_category": "gateway_busy",
                "error_message": "Serial channel has an active transaction",
                "physical_transmission": False,
                "outcome_unknown": False,
                "write_acknowledged": False,
            }
        try:
            time.sleep(0.005)
            for offset, word in enumerate(words):
                self.words[register_address + offset] = word
            readback = [self.words.get(register_address + offset, 0)
                        for offset in range(len(words))]
            self.writes.append((register_address, words))
        finally:
            self.channel.lock.release()
        return {
            "request_status": "success",
            "protocol": "ari-rtu-gateway/1",
            "request_id": request_id,
            "operation": "write",
            "function_code": 16,
            "register_address": register_address,
            "quantity": len(words),
            "words": words,
            "write_acknowledged": True,
            "physical_transmission": True,
            "readback_raw_words": readback,
        }

    def acquire_command_ownership(self, owner_id, *, ttl_s, reason=None):
        self._lease = {
            "lease_id": "contention-lease-1", "owner_id": owner_id,
            "mode": "autonomous_control", "ttl_s": ttl_s,
            "channel": "inverter_1", "slave_id": 1,
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36",
        }
        return {"ownership": dict(self._lease)}

    def renew_command_ownership(self, owner_id, *, ttl_s, reason=None):
        self.renew_calls.append(owner_id)
        if self._lease is None or self._lease.get("owner_id") != owner_id:
            raise RuntimeError("gateway command ownership conflict")
        return self.acquire_command_ownership(
            owner_id, ttl_s=ttl_s, reason=reason)

    def release_command_ownership(self, *, reason=None):
        self._lease = None
        return {"ownership": {"released": True}}


class _ContentionHarness:
    def __init__(self, tmp_path):
        from ari_sofar.local_acquisition.api import LocalAcquisitionApi

        self.clock = _RealClock()
        self.words = FakeReadTransport().words
        self.words[0x1110] = 0
        for address in range(0x1187, 0x118D):
            self.words[address] = 0
        self.words[0x9016] = 4096
        self.words[0x9017] = 0
        self.channel = _ContentionChannel()
        self.acquisition_transport = _ContentionAcquisitionTransport(
            self.words, self.channel)
        self.acquisition_transport.diagnostics = lambda: {
            "last_gateway_session_id": "contention-gateway-session"}
        owner_dir = tmp_path / "owner"
        owner_dir.mkdir()
        self.owner, _ = _owner(
            owner_dir, self.acquisition_transport, self.clock,
            poll_interval_s=0.5, cycle_budget_s=0.5,
            max_control_blocks_per_cycle=20,
            state_interval_s=0.5, dc_bus_interval_s=0.5,
            mode_interval_s=0.5, battery_limits_interval_s=0.5,
            passive_fault_bms_interval_s=0.5)
        self.api = LocalAcquisitionApi(
            replace(self.owner.config.api, port=0), self.owner).start()
        self.stop_event = threading.Event()
        self.owner_thread = threading.Thread(
            target=self.owner.run_forever,
            kwargs={"stop_event": self.stop_event}, daemon=True)
        self.owner_thread.start()
        required_blocks = (
            "energy_storage_mode", "passive_schedule",
            "passive_timeout_action", "operating_state",
            "fault_words_1_18", "fault_words_19_30", "bms_realtime",
            "bms_alarms", "bms_version", "battery_current_limits",
            "realtime_sysinfo_mask", "battery_totals_mask",
            "bms_system_mask", "remote_control_mask", "remote3_mask")

        def snapshot_ready():
            snapshot = self.owner.snapshot()
            blocks = snapshot.get("blocks") or {}
            return snapshot["sequence"] >= 1 and all(
                (blocks.get(name) or {}).get("fresh")
                for name in required_blocks)

        self._wait(snapshot_ready)
        controller_dir = tmp_path / "controller"
        controller_dir.mkdir()
        config = load_controller_config(_write_supervised_config(
            controller_dir, source="snapshot",
            snapshot_port=self.api.port))
        token_file = self.owner.config.api.token_file
        config = replace(
            config,
            snapshot=replace(config.snapshot, port=self.api.port,
                             token_file=token_file),
            execution=replace(config.execution,
                              ownership_port=self.api.port,
                              ownership_token_file=token_file))
        self.gateway = _ContentionGateway(self.words, self.channel)
        self.controller = ShadowController(
            config, client=SnapshotReadClient(config.snapshot),
            execution_writer=self.gateway,
            execution_transaction_reader=self.gateway,
            clock=self.clock.monotonic, wall_clock=self.clock.wall)

    @staticmethod
    def _wait(predicate, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def close(self):
        try:
            self.controller.close()
        finally:
            self.api.stop()
            self.stop_event.set()
            self.owner_thread.join(3.0)
            self.owner.close()


def test_same_owner_autonomous_command_pause_drains_inflight_and_resumes(
        tmp_path):
    from ari_sofar.local_acquisition.ownership import (
        AUTONOMOUS_CONTROL, MANUAL_CONTROL,
    )

    clock = FakeClock()
    entered = threading.Event()
    release = threading.Event()

    class BlockingTransport(FakeReadTransport):
        def read_holding_registers(self, address, quantity):
            if not entered.is_set():
                entered.set()
                assert release.wait(2.0)
            return super().read_holding_registers(address, quantity)

    transport = BlockingTransport()
    (tmp_path / "owner").mkdir()
    owner, _ = _owner(tmp_path / "owner", transport, clock)
    owner_id = "ems-autonomous:inverter_home:1"
    owner.ownership.acquire(
        AUTONOMOUS_CONTROL, owner_id, ttl_s=30.0,
        reason="autonomous session")
    cycle_result = {}

    def run_cycle():
        cycle_result["snapshot"] = owner.run_cycle()

    cycle_thread = threading.Thread(target=run_cycle)
    cycle_thread.start()
    assert entered.wait(2.0)
    assert owner._gateway_busy is True
    pause_result = {}

    def pause():
        pause_result["status"] = owner.acquire_control_ownership(
            MANUAL_CONTROL, owner_id, ttl_s=30.0,
            reason="protected command", wait_timeout_s=3.0)

    pause_thread = threading.Thread(target=pause)
    pause_thread.start()
    time.sleep(0.05)
    assert pause_thread.is_alive()  # in-flight acquisition read is draining
    release.set()
    cycle_thread.join(3.0)
    pause_thread.join(3.0)
    assert not cycle_thread.is_alive() and not pause_thread.is_alive()
    status = pause_result["status"]
    assert status["handover"]["local_acquisition_yielded"] is True
    assert status["lease"]["mode"] == MANUAL_CONTROL
    assert owner.snapshot()["paused_for_ownership"] is True
    calls_paused = len(transport.calls)
    clock.advance(1.0)
    paused_cycle = owner.run_cycle()
    assert paused_cycle["paused_for_ownership"] is True
    assert len(transport.calls) == calls_paused
    resumed_status = owner.acquire_control_ownership(
        AUTONOMOUS_CONTROL, owner_id, ttl_s=30.0,
        reason="resume after protected command")
    assert resumed_status["handover"]["local_acquisition_continues"] is True
    assert resumed_status["lease"]["mode"] == AUTONOMOUS_CONTROL
    assert owner.snapshot()["paused_for_ownership"] is False
    clock.advance(1.0)
    resumed_cycle = owner.run_cycle()
    assert resumed_cycle["paused_for_ownership"] is False
    assert len(transport.calls) > calls_paused
    events = [event["event"] for event in owner.events(limit=100)["events"]]
    assert "ownership_resumed" in events
    owner.close()


def test_autonomous_command_transaction_pauses_drains_resumes_under_contention(
        tmp_path):
    harness = _ContentionHarness(tmp_path)
    try:
        started = harness.controller.start_ems()
        assert started["request_status"] == "success", started
        assert harness.gateway.gateway_busy == 0
        assert harness.channel.overlaps == 0
        assert harness.gateway.renew_calls
        assert harness.gateway.writes == [
            (0x1110, [3]), (0x1187, encode_schedule(FIXED_PASSIVE))]
        assert harness.gateway.write_attempts == harness.gateway.writes
        # Acquisition ran between commands and remains active under the
        # long-lived autonomous session lease after each transaction resumes.
        local = harness.owner.snapshot()
        assert local["paused_for_ownership"] is False
        assert local["ownership"]["lease"]["mode"] == "autonomous_control"
        calls_after_start = len(harness.acquisition_transport.calls)
        assert harness._wait(
            lambda: len(harness.acquisition_transport.calls) >
            calls_after_start, timeout=2.0)
        events = harness.controller.events(limit=300)["events"]
        reserved = [event for event in events
                    if event["event"] ==
                    "autonomous_command_transaction_reserved"]
        released = [event for event in events
                    if event["event"] ==
                    "autonomous_command_transaction_released"]
        assert len(reserved) >= 2 and len(released) >= 2
        for event in reserved:
            details = event["details"]
            assert details["local_acquisition_paused"] is True
            assert details["in_flight_acquisition_drained"] is True
            assert details["ownership_revalidated"] is True
            assert details["authorization_revalidated"] is True
            assert details["fresh_preflight_ok"] is True
        for event in released:
            assert event["details"]["local_acquisition_resumed"] is True
        # Restore also dispatches under protected transactions while ongoing
        # acquisition contention is active.
        restored = harness.controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert harness.gateway.gateway_busy == 0
        assert harness.channel.overlaps == 0
        def restore_lease_mode():
            ownership = harness.owner.snapshot().get("ownership") or {}
            lease = ownership.get("lease") or {}
            return lease.get("mode")

        assert harness._wait(
            lambda: restore_lease_mode() == "local_acquisition", timeout=2.0)
        calls_after_restore = len(harness.acquisition_transport.calls)
        assert harness._wait(
            lambda: len(harness.acquisition_transport.calls) >
            calls_after_restore, timeout=2.0)
    finally:
        harness.close()


def test_autonomous_command_transaction_resumes_acquisition_on_failure(
        tmp_path):
    harness = _ContentionHarness(tmp_path)
    try:
        harness.gateway.fail_next_write = True
        started = harness.controller.start_ems()
        assert started["request_status"] == "failure", started
        assert started["error_category"] == "synthetic_write_refused"
        assert harness.gateway.writes == []
        releases = [event for event in
                    harness.controller.events(limit=300)["events"]
                    if event["event"] ==
                    "autonomous_command_transaction_released"]
        assert releases
        assert releases[-1]["details"]["local_acquisition_resumed"] is True
        def lease_mode():
            ownership = harness.owner.snapshot().get("ownership") or {}
            lease = ownership.get("lease") or {}
            return lease.get("mode")

        assert harness._wait(
            lambda: lease_mode() == "local_acquisition", timeout=2.0)
        assert harness.owner.snapshot()["paused_for_ownership"] is False
        calls = len(harness.acquisition_transport.calls)
        assert harness._wait(
            lambda: len(harness.acquisition_transport.calls) > calls,
            timeout=2.0)
        assert harness.channel.overlaps == 0
        assert harness.gateway.gateway_busy == 0
    finally:
        harness.close()


def test_supervised_execution_reads_use_local_acquisition_proxy(
        tmp_path, monkeypatch):
    from ari_sofar.ems_controller import client as client_module
    from ari_sofar.ems_controller import snapshot_client as snapshot_module

    clock = FakeClock()
    transport = FakeReadTransport()
    transport.words[0x1110] = 0
    for address in range(0x1187, 0x118D):
        transport.words[address] = 0
    transport.words[0x9016] = 4096
    transport.words[0x9017] = 0
    sim = SimulatedCommandTransport(transport.words)
    proxy_requests: list[tuple[int, int]] = []

    class OnDemandProxy:
        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            proxy_requests.append((address, quantity))
            now = clock.wall().isoformat()
            return {
                "request_status": "success",
                "request_id": request_id,
                "address": address,
                "quantity": quantity,
                "raw_words": [transport.words.get(address + offset, 0)
                              for offset in range(quantity)],
                "outcome": "success",
                "error": None,
                "error_category": None,
                "request_started_at": now,
                "response_received_at": now,
                "latency_ms": 1.0,
                "source": "local_acquisition",
                "snapshot_sequence": 1,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": "gateway-session-1",
                },
            }

        def close(self):
            pass

    proxy = OnDemandProxy()
    monkeypatch.setattr(
        snapshot_module, "SnapshotClient", lambda *args, **kwargs: proxy)

    def fail_direct_gateway(*args, **kwargs):
        raise AssertionError(
            "supervised execution must not perform direct gateway reads")

    monkeypatch.setattr(
        client_module.GatewayReadClient, "__init__", fail_direct_gateway)
    monkeypatch.setattr(
        client_module.GatewayReadClient, "read", fail_direct_gateway)

    controller_dir = tmp_path / "controller"
    controller_dir.mkdir()
    config = load_controller_config(_write_supervised_config(
        controller_dir, source="snapshot", snapshot_port=18082))
    from ari_sofar.ems_controller.execution import (
        REQUIRED_LOCAL_BLOCKS, REQUIRED_MASKS,
    )

    class StaticSnapshotClient:
        def __init__(self):
            self.fetch_count = 0

        def fetch_snapshot(self):
            self.fetch_count += 1
            now = clock.wall().isoformat()
            blocks = {}
            for name, address, count in (
                    REQUIRED_LOCAL_BLOCKS + REQUIRED_MASKS):
                blocks[name] = {
                    "name": name, "address": address, "count": count,
                    "outcome": "success", "fresh": True,
                    "raw_words": [transport.words.get(address + offset, 0)
                                  for offset in range(count)],
                    "request_started_at": now, "response_received_at": now,
                    "latency_ms": 1.0, "observed_sequence": 1,
                    "max_age_s": 60.0,
                    "provenance": {"source": "local_acquisition"},
                }
            return {
                "device_id": "inverter_home", "sequence": 1,
                "generated_at": now, "read_only": True,
                "physical_write_capability": False, "blocks": blocks,
            }

        def request_read(self, *args, **kwargs):
            raise AssertionError("snapshot reader must not use on-demand reads")

        def close(self):
            pass

    static_snapshot = StaticSnapshotClient()
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=static_snapshot,
        clock=clock.monotonic, wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_writer=sim, execution_ownership=ownership,
        execution_transaction_reader=sim,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert [(address, words) for address, words in sim.writes] == [
            (0x1110, [3]), (0x1187, encode_schedule(FIXED_PASSIVE))]
        # EMS-03: preflight uses the coherent snapshot reader (not sequential
        # on-demand reads); direct-read proxy is only post-write verification.
        assert static_snapshot.fetch_count == 1
        requested = set(proxy_requests)
        assert (0x1110, 1) in requested
        assert (0x1187, 6) in requested
        assert (0x900B, 1) not in requested
        assert (0x0400, 4) not in requested
        assert (0x1110, 1) in sim.reads
        assert (0x1187, 6) in sim.reads
        assert controller.execution_status()["state"] == STATE_ACTIVE
        clock.advance(1.0)
        monitored = controller.execution.supervise()
        assert monitored["state"] == STATE_ACTIVE
        assert monitored["supervised_monitor"]["checks"] == 2
        assert static_snapshot.fetch_count == 2
        assert sim._lease is not None
    finally:
        controller.close()


def test_supervised_restoration_resets_stale_transaction_gateway_connection(
        tmp_path):
    """Regression for the two failed live Stop & Restore attempts.

    The protected transaction reuses its cached GatewayReadClient.  If the
    gateway closes that idle keep-alive socket between activation and later
    restoration, the first preflight read (realtime_sysinfo_mask 0x0400) must
    not fail on the stale socket while every later read reconnects.  A fresh
    read-only socket is established after ownership pause, with the same
    protection/readback checks and no command retry.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import socket

    from ari_sofar.ems_controller.client import GatewayReadClient

    gateway = FakeAutonomousGateway()

    class FakeGatewayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            return

        def setup(self):
            super().setup()
            with self.server.lock:  # type: ignore[attr-defined]
                self.server.next_conn += 1  # type: ignore[attr-defined]
                self.conn_id = self.server.next_conn  # type: ignore[attr-defined]
                self.server.connections.add(self.connection)  # type: ignore[attr-defined]

        def finish(self):
            try:
                super().finish()
            finally:
                with self.server.lock:  # type: ignore[attr-defined]
                    self.server.connections.discard(self.connection)  # type: ignore[attr-defined]

        def do_POST(self):  # noqa: N802
            if self.path != "/v1/read-holding-registers":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                self.send_error(400)
                return
            address = int(payload.get("register_address"))
            quantity = int(payload.get("quantity"))
            outcome = self.server.gateway.read(address, quantity)  # type: ignore[attr-defined]
            with self.server.lock:  # type: ignore[attr-defined]
                self.server.requests.append((self.conn_id, address, quantity))  # type: ignore[attr-defined]
            envelope = {
                "protocol": "ari-rtu-gateway/1",
                "request_status": "success" if outcome.ok else "failure",
                "communication_outcome": "success" if outcome.ok else "failure",
                "request_id": payload.get("request_id"),
                "gateway_session_id": "synthetic-stale-session",
                "channel": payload.get("channel"),
                "slave_id": payload.get("slave_id"),
                "register_address": address,
                "quantity": quantity,
                "raw_words": (outcome.raw_words if outcome.ok else None),
            }
            if not outcome.ok:
                envelope["error_category"] = outcome.category or "communication_error"
                envelope["error_message"] = outcome.message or "synthetic failure"
            encoded = json.dumps(envelope, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGatewayHandler)
    server.daemon_threads = True
    server.gateway = gateway  # type: ignore[attr-defined]
    server.requests = []  # type: ignore[attr-defined]
    server.connections = set()  # type: ignore[attr-defined]
    server.next_conn = 0  # type: ignore[attr-defined]
    server.lock = threading.Lock()  # type: ignore[attr-defined]

    def drop_connections():
        with server.lock:  # type: ignore[attr-defined]
            connections = list(server.connections)  # type: ignore[attr-defined]
            server.connections.clear()  # type: ignore[attr-defined]
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass

    server_thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05},
        daemon=True)
    server_thread.start()

    class PausingOwnership(FakeOwnership):
        def pause_for_command(self, owner_id, *, ttl_s, reason,
                              wait_timeout_s=3.0):
            assert self.holder == owner_id
            self.mode = "manual_control"
            self.history.append(("pause", owner_id, reason))
            return {"request_status": "success", "ownership": {
                "lease": {"mode": "manual_control", "owner_id": owner_id,
                          "write_authority": False},
                "handover": {"local_acquisition_yielded": True,
                             "mode": "manual_control", "owner_id": owner_id},
                "local_acquisition_allowed": False,
            }}

        def resume_after_command(self, owner_id, *, ttl_s, reason):
            assert self.holder == owner_id
            self.mode = "autonomous_control"
            self.history.append(("resume", owner_id, reason))
            return {"request_status": "success", "ownership": {
                "lease": {"mode": "autonomous_control", "owner_id": owner_id,
                          "write_authority": False},
                "local_acquisition_allowed": True,
            }}

    ownership = PausingOwnership()
    config_path = _write_supervised_config(tmp_path, source="gateway")
    config = load_controller_config(config_path)
    config = replace(
        config, gateway=replace(config.gateway,
                                port=server.server_address[1]))
    transaction_client = GatewayReadClient(config.gateway)
    clock = FakeClock()
    controller = ShadowController(
        config, transport=__import__("test_ems_controller").ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        execution_transaction_reader=transaction_client,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert gateway.mode() == 3
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 100, "bup_w": 400}
        activation_connections = {
            conn_id for conn_id, _address, _quantity in server.requests}
        # Simulate the gateway closing the idle keep-alive connection left by
        # the activation transaction (the client socket is now stale).
        drop_connections()
        time.sleep(0.05)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored["physical_transmission"] is True
        assert gateway.mode() == 0
        assert gateway.schedule() == {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
        restoration_writes = gateway.writes[-2:]
        assert restoration_writes == [
            (0x1187, encode_schedule({"gdes_w": 0, "blo_w": 0, "bup_w": 0})),
            (0x1110, [0]),
        ]
        # The first restoration preflight read is on a fresh connection and
        # reaches the realtime capability mask (not a silent stale-socket
        # failure followed by reconnect on later blocks).
        restoration_requests = [
            item for item in server.requests
            if item[0] not in activation_connections]
        assert restoration_requests
        assert restoration_requests[0][1] == 0x0400
        assert restoration_requests[0][2] == 4
        assert any(item[0] > max(activation_connections)
                   for item in restoration_requests)
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert status["unresolved_write"] is None
        assert any(item[0] == "pause" for item in ownership.history)
        assert any(item[0] == "resume" for item in ownership.history)
    finally:
        drop_connections()
        server.shutdown()
        server.server_close()
        server_thread.join(2.0)
        controller.close()


def test_supervised_frontend_javascript_module_loading_and_mode_contract():
    js_dir = ROOT / "src/ari_sofar/web/frontend/js"
    for path in sorted(js_dir.glob("*.js")):
        result = subprocess.run(
            ["node", "--input-type=module", "--check"],
            input=path.read_text(encoding="utf-8"), text=True,
            capture_output=True)
        assert result.returncode == 0, (path.name, result.stderr)
    ems_js = (js_dir / "ems-controller.js").read_text(encoding="utf-8")
    assert "supervised_commissioning" in ems_js
    assert "Start Supervised EMS" in ems_js
    assert "single_activation_attempt_consumed" in ems_js
    assert "supervised_activation_already_attempted" in ems_js
    assert "Supervised commissioning" in ems_js
    assert "Permanent unattended" in ems_js
    assert "ems-start-blockers" in ems_js
    assert "Preflight conditions are not met" in ems_js
    assert "Firmware-unsupported fault words" in ems_js
    assert "current_status" in ems_js
    assert "ems-previous-attempt" in ems_js
    assert "Previous failed attempt (historical)" in ems_js
    assert "Current charging eligibility" in ems_js
    assert "not itself a confirmed charging prohibition" in ems_js
    assert "ems-controller-title" in ems_js
    assert "ems-controller-subtitle" in ems_js
    assert "ems-ownership-summary" in ems_js
    assert "Control ownership: autonomous EMS controller" in ems_js
    assert "Control ownership: manual control active" in ems_js
    assert "ems-controller-transient-timeout" in ems_js
    assert "ems-controller-persistent-timeout" in ems_js
    assert "Transient Viewer status timeout" in ems_js
    assert "Start restrictions during active regulation" in ems_js
    assert "ems-controller-stale-publication" in ems_js
    assert "staleControls && !emergency" in ems_js
    assert "emergency: true" in ems_js
    assert "emergency Stop & Restore remains available with live controller validation" in ems_js
    index_html = (js_dir.parent / "index.html").read_text(encoding="utf-8")
    assert "ems-controller-title" in index_html
    assert "ems-controller-subtitle" in index_html
    assert "Omarchy shadow" not in index_html


def test_supervised_operating_mode_scope_allows_optional_mode_4(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_supervised_authorization_payload()["scopes"])

    def config_with_mode_values(name: str, values: list[int]) -> Path:
        _write_supervised_config(tmp_path / name)
        auth_path = tmp_path / name / "supervised-authorization.json"
        payload = json.loads(auth_path.read_text())
        payload["scopes"] = [
            dict(base_scopes[0], allowed_values=values), *base_scopes[1:]]
        auth_path.write_text(json.dumps(payload))
        auth_path.chmod(0o600)
        return load_controller_config(tmp_path / name / "controller.toml")

    for name, values, expected in (
            ("mode-0-3", [0, 3], [0, 3]),
            ("mode-0-3-4", [0, 3, 4], [0, 3, 4])):
        auth = load_execution_authorization(
            config_with_mode_values(name, values), now=now)
        assert auth["scopes"][0]["kind"] == "operating_mode"
        assert auth["scopes"][0]["allowed_values"] == expected

    for index, values in enumerate((
            [0, 4], [3, 4], [0, 3, 4, 5], [0, 3, True], "not-a-list")):
        config = config_with_mode_values(f"invalid-{index}", values)
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_execution_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"


def test_supervised_feed_in_limit_scope_parses_and_validates(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = _supervised_authorization_payload()["scopes"]
    feed_scope = {
        "kind": "feed_in_limit",
        "register_address": 0x1023,
        "width": 2,
        "function_code": 16,
        "bounds": {
            "feed_in_limitation_mode": [0, 1],
            "feed_in_power_limit_w": [0, 500],
        },
    }

    def config_with_scopes(path: Path, scopes: list[dict]) -> Path:
        _write_supervised_config(path)
        auth_path = path / "supervised-authorization.json"
        payload = json.loads(auth_path.read_text())
        payload["scopes"] = scopes
        auth_path.write_text(json.dumps(payload))
        auth_path.chmod(0o600)
        return load_controller_config(path / "controller.toml")

    base_config = config_with_scopes(tmp_path / "base", list(base_scopes))
    base_auth = load_execution_authorization(base_config, now=now)
    assert [scope["kind"] for scope in base_auth["scopes"]] == [
        "operating_mode", "passive_schedule"]
    assert base_auth["scopes"] == base_scopes

    extended_config = config_with_scopes(
        tmp_path / "extended", list(base_scopes) + [feed_scope])
    extended_auth = load_execution_authorization(extended_config, now=now)
    assert [scope["kind"] for scope in extended_auth["scopes"]] == [
        "operating_mode", "passive_schedule", "feed_in_limit"]
    assert extended_auth["scopes"][2] == feed_scope

    invalid_bounds = [
        {"feed_in_limitation_mode": [0, 2],
         "feed_in_power_limit_w": [0, 500]},
        {"feed_in_limitation_mode": [0, 3],
         "feed_in_power_limit_w": [0, 500]},
        {"feed_in_limitation_mode": [0, 1],
         "feed_in_power_limit_w": [-100, 500]},
        {"feed_in_limitation_mode": [0, 1],
         "feed_in_power_limit_w": [0, 600]},
        {"feed_in_limitation_mode": [0, 1],
         "feed_in_power_limit_w": [0, 150]},
        {"feed_in_limitation_mode": [0, 1]},
        {"feed_in_limitation_mode": [0, 1],
         "feed_in_power_limit_w": [0, 500], "extra": [0, 1]},
        None,
    ]
    for index, bounds in enumerate(invalid_bounds):
        scope = dict(feed_scope, bounds=bounds)
        config = config_with_scopes(
            tmp_path / f"bounds-{index}",
            list(base_scopes) + [scope])
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_execution_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"

    invalid_shapes = [
        ("one", [base_scopes[0]], "authorization_invalid"),
        ("missing-schedule", [base_scopes[0], feed_scope],
         "authorization_invalid"),
        ("duplicate", list(base_scopes) + [base_scopes[1]],
         "authorization_scope_mismatch"),
        ("unknown", list(base_scopes) + [{"kind": "unknown_scope"}],
         "authorization_scope_mismatch"),
    ]
    for name, scopes, category in invalid_shapes:
        config = config_with_scopes(tmp_path / name, scopes)
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_execution_authorization(config, now=now)
        assert exc_info.value.category == category, name


def test_supervised_remote_power_block_scope_parses_and_validates(tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_supervised_authorization_payload()["scopes"])
    remote_scope = {
        "kind": "remote_power_block",
        "register_address": 0x1105,
        "width": 5,
        "function_code": 16,
        "bounds": {
            "active_export_limit_w": [0, 1000],
            "active_import_limit_w": [0, 1000],
            "reactive_power_setting": [-100, 100],
            "power_factor_setting": [-100, 100],
        },
    }

    def config_with_scopes(path: Path, scopes: list[dict]) -> Path:
        _write_supervised_config(path)
        auth_path = path / "supervised-authorization.json"
        payload = json.loads(auth_path.read_text())
        payload["scopes"] = scopes
        auth_path.write_text(json.dumps(payload))
        auth_path.chmod(0o600)
        return load_controller_config(path / "controller.toml")

    for name, scopes in (
            ("remote-three", base_scopes + [remote_scope]),
            ("remote-four", base_scopes + [remote_scope, {
                "kind": "feed_in_limit",
                "register_address": 0x1023,
                "width": 2,
                "function_code": 16,
                "bounds": {
                    "feed_in_limitation_mode": [0, 1],
                    "feed_in_power_limit_w": [0, 500],
                },
            }])):
        config = config_with_scopes(tmp_path / name, scopes)
        auth = load_execution_authorization(config, now=now)
        assert [scope["kind"] for scope in auth["scopes"]] == [
            scope["kind"] for scope in scopes]
        parsed = [scope for scope in auth["scopes"]
                  if scope["kind"] == "remote_power_block"]
        assert parsed == [remote_scope]

    for index, bounds in enumerate((
            {**remote_scope["bounds"], "active_export_limit_w": [0, 1001]},
            {**remote_scope["bounds"], "reactive_power_setting": [-101, 100]},
            {**remote_scope["bounds"], "power_factor_setting": [-100, 101]},
            {**remote_scope["bounds"], "power_control_flags": [0, 8]},
            {k: v for k, v in remote_scope["bounds"].items()
             if k != "active_import_limit_w"},
            {**remote_scope["bounds"], "extra": [0, 1]})):
        scope = dict(remote_scope, bounds=bounds)
        config = config_with_scopes(
            tmp_path / f"remote-invalid-{index}", base_scopes + [scope])
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_execution_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"

    bad_shape = dict(remote_scope, width=4)
    config = config_with_scopes(
        tmp_path / "remote-bad-shape", base_scopes + [bad_shape])
    with pytest.raises(AutonomousAuthorizationError) as exc_info:
        load_execution_authorization(config, now=now)
    assert exc_info.value.category == "authorization_scope_mismatch"


def test_supervised_peak_shaving_thresholds_scope_parses_and_validates(
        tmp_path):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    base_scopes = list(_supervised_authorization_payload()["scopes"])
    peak_scope = {
        "kind": "peak_shaving_thresholds",
        "register_address": 0x1130,
        "width": 4,
        "function_code": 16,
        "bounds": {
            "threshold_1_w": [100, 65535],
            "threshold_2_w": [100, 65535],
        },
    }

    def config_with_scopes(path: Path, scopes: list[dict]) -> Path:
        _write_supervised_config(path)
        auth_path = path / "supervised-authorization.json"
        payload = json.loads(auth_path.read_text())
        payload["scopes"] = scopes
        auth_path.write_text(json.dumps(payload))
        auth_path.chmod(0o600)
        return load_controller_config(path / "controller.toml")

    config = config_with_scopes(
        tmp_path / "peak-three", base_scopes + [peak_scope])
    auth = load_execution_authorization(config, now=now)
    assert [scope["kind"] for scope in auth["scopes"]] == [
        "operating_mode", "passive_schedule", "peak_shaving_thresholds"]
    assert auth["scopes"][2] == peak_scope

    for index, bounds in enumerate((
            {"threshold_1_w": [99, 65535],
             "threshold_2_w": [100, 65535]},
            {"threshold_1_w": [100, 65536],
             "threshold_2_w": [100, 65535]},
            {"threshold_1_w": [100, 65535]},
            {"threshold_1_w": [100, 65535],
             "threshold_2_w": [100, 65535], "extra": [100, 65535]},
            None)):
        scope = dict(peak_scope, bounds=bounds)
        config = config_with_scopes(
            tmp_path / f"peak-invalid-{index}",
            base_scopes + [scope])
        with pytest.raises(AutonomousAuthorizationError) as exc_info:
            load_execution_authorization(config, now=now)
        assert exc_info.value.category == "authorization_scope_mismatch"
