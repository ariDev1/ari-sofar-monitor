"""Phase 8.7D restoration sequencing integrity regressions (AUD-19).

Synthetic in-memory/temporary fixtures only. No production configuration,
database, service, serial port, gateway, inverter, physical command,
deployment or /mnt access is used.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pytest

from ari_sofar.ems_controller.config import FIXED_PASSIVE
from ari_sofar.ems_controller.execution import (
    MAX_RESTORATION_WRITE_STEPS, STATE_ACTIVE, STATE_FAULT, STATE_MONITORING,
    STATE_RECOVERING, decode_schedule, encode_schedule,
)
from test_ems_autonomous_execution import FakeAutonomousGateway, FakeOwnership
from test_ems_controller import FakeClock
from test_ems_phase8_2a import _config_for
from test_ems_recovery_integrity import _manager


SCHEDULE_A = {"gdes_w": 0, "blo_w": 0, "bup_w": 0}
SCHEDULE_B = {"gdes_w": -100, "blo_w": 50, "bup_w": 200}


def _profile(mode: int, schedule: dict[str, int]) -> dict[str, int]:
    return {
        "mode": int(mode),
        "gdes_w": int(schedule["gdes_w"]),
        "blo_w": int(schedule["blo_w"]),
        "bup_w": int(schedule["bup_w"]),
        "timeout_s": 0,
        "timeout_action": 0,
    }


def _set_gateway_profile(gateway: FakeAutonomousGateway,
                         mode: int, schedule: dict[str, int]) -> None:
    gateway.blocks[0x1110] = [int(mode)]
    gateway.set_schedule(
        int(schedule["gdes_w"]), int(schedule["blo_w"]),
        int(schedule["bup_w"]))


def _write_authorization_max_commands(config, max_commands: int) -> None:
    path = Path(config.resolved_authorization_file)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["max_commands"] = int(max_commands)
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)


def test_aud19_restoration_steps_simulate_intermediate_mode_and_reserve(
        tmp_path):
    config = _config_for(tmp_path / "planner")
    clock = FakeClock()
    controller = _manager(config, FakeAutonomousGateway(), FakeOwnership(),
                          clock)
    try:
        execution = controller.execution
        for original_mode in (0, 3):
            for original_schedule in (SCHEDULE_A, SCHEDULE_B):
                original = _profile(original_mode, original_schedule)
                execution._original = {"original": original}
                for current_mode in (0, 1, 2, 3, 4):
                    for current_schedule in (SCHEDULE_A, SCHEDULE_B):
                        current = _profile(current_mode, current_schedule)
                        steps = execution._restoration_steps(current, original)
                        assert len(steps) <= MAX_RESTORATION_WRITE_STEPS
                        simulated_mode = current_mode
                        simulated_schedule = dict(current_schedule)
                        for step in steps:
                            if step["address"] == 0x1110:
                                assert step["words"] == [
                                    step["words"][0]]
                                assert step["words"][0] in (0, 3)
                                assert step["words"][0] != simulated_mode
                                simulated_mode = step["words"][0]
                            elif step["address"] == 0x1187:
                                assert simulated_mode == 3
                                decoded = decode_schedule(step["words"])
                                assert decoded == original_schedule
                                assert step["words"] == encode_schedule(
                                    original_schedule)
                                simulated_schedule = decoded
                            else:
                                raise AssertionError(step)
                        assert simulated_mode == original_mode, (
                            current_mode, current_schedule, steps)
                        assert simulated_schedule == original_schedule
                        # The reserve calculation must equal the exact
                        # simulated restoration plan for the reached target.
                        reserve = execution._restoration_write_reserve(current)
                        assert reserve == len(steps), (
                            original_mode, current_mode, steps, reserve)
                        assert reserve <= MAX_RESTORATION_WRITE_STEPS
        # Invalid/missing original snapshot fails closed to the maximum bound.
        execution._original = {"original": {"mode": 0}}
        assert execution._restoration_write_reserve(
            _profile(3, SCHEDULE_B)) == MAX_RESTORATION_WRITE_STEPS
    finally:
        controller.close()


@pytest.mark.parametrize("original_mode", [0, 3])
@pytest.mark.parametrize("original_schedule", [SCHEDULE_A, SCHEDULE_B],
                         ids=["orig_sched_a", "orig_sched_b"])
@pytest.mark.parametrize("current_mode", [0, 1, 2, 3, 4])
@pytest.mark.parametrize("current_schedule_kind", ["same", "different"])
def test_aud19_stop_restore_final_readback_all_supported_combinations(
        tmp_path, original_mode, original_schedule, current_mode,
        current_schedule_kind):
    # AUD-19 reproduction: original mode 0, current mode 0, differing
    # schedule must still return to mode 0 and verify final readback.
    other_schedule = (SCHEDULE_B if original_schedule == SCHEDULE_A
                      else SCHEDULE_A)
    current_schedule = (original_schedule
                        if current_schedule_kind == "same" else other_schedule)
    config = _config_for(
        tmp_path / f"restore-{original_mode}-{original_schedule['gdes_w']}-"
                   f"{original_schedule['blo_w']}-{current_mode}-"
                   f"{current_schedule_kind}")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    _set_gateway_profile(gateway, original_mode, original_schedule)
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert controller.execution_status()["state"] == STATE_ACTIVE
        assert controller.execution_status()["restoration_required"] is True
        _set_gateway_profile(gateway, current_mode, current_schedule)
        writes_before = len(gateway.write_attempts)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert restored.get("restored_verified") is True
        restore_writes = gateway.write_attempts[writes_before:]
        expected = controller.execution._restoration_steps(
            _profile(current_mode, current_schedule),
            _profile(original_mode, original_schedule))
        assert restore_writes == [
            (step["address"], step["words"]) for step in expected]
        assert all(address != 0x1184 for address, _ in restore_writes)
        assert gateway.mode() == original_mode
        assert gateway.schedule() == original_schedule
        status = controller.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["restoration_required"] is False
        assert status["restoration_verified"] is True
        assert status["last_verified_actual"]["mode"] == original_mode
        assert status["last_verified_actual"]["gdes_w"] == \
            original_schedule["gdes_w"]
        assert status["last_verified_actual"]["blo_w"] == \
            original_schedule["blo_w"]
        assert status["last_verified_actual"]["bup_w"] == \
            original_schedule["bup_w"]
    finally:
        controller.close()


def test_aud19_restoration_budget_precheck_prevents_partial_writes(tmp_path):
    # AUD-19 three-step restoration (mode 0 -> mode 3 -> schedule -> mode 0)
    # needs three free per-boot slots; with only two free it must fail closed
    # before any restoration write and preserve the obligation.
    config = _config_for(tmp_path / "insufficient-budget")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=4))
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert len(gateway.write_attempts) == 2
        # Current mode 0 with schedule differing from original requires the
        # three-step AUD-19 plan, but only two per-boot slots remain.
        _set_gateway_profile(gateway, 0, SCHEDULE_B)
        attempts_before = len(gateway.write_attempts)
        blocked = controller.stop_and_restore_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "write_budget_exhausted"
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        # With sufficient budget the exact same three-step restore succeeds.
    finally:
        controller.close()

    config = _config_for(tmp_path / "sufficient-budget")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=5))
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert len(gateway.write_attempts) == 2
        _set_gateway_profile(gateway, 0, SCHEDULE_B)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_writes = gateway.write_attempts[2:]
        assert [address for address, _ in restore_writes] == [
            0x1110, 0x1187, 0x1110]
        assert restore_writes[0][1] == [3]
        assert restore_writes[1][1] == encode_schedule(SCHEDULE_A)
        assert restore_writes[2][1] == [0]
        assert gateway.mode() == 0
        assert gateway.schedule() == SCHEDULE_A
        status = controller.execution_status()
        assert status["restoration_verified"] is True
        assert status["write_count_boot"] == 5
    finally:
        controller.close()


def test_aud19_authorization_command_limit_preserves_restoration_reserve(
        tmp_path):
    # Activation uses 2 commands and restoration needs 2 more commands;
    # a 4-command authorization has exactly zero normal-command slack.
    config = _config_for(tmp_path / "auth-reserve")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=10))
    _write_authorization_max_commands(config, 4)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert len(gateway.write_attempts) == 2
        assert controller.execution._state["authorization_write_count"] == 2

        # Attempt a normal recovery write: it would leave only one command
        # for the two-write restoration plan and must be refused before any
        # transmission, preserving the authorization restoration reserve.
        gateway.set_schedule(0, 50, 200)
        gateway.blocks[0x0404] = [1]
        recovering = controller.execution.supervise()
        assert recovering["state"] == STATE_RECOVERING
        gateway.blocks[0x0404] = [2]
        attempts_before = len(gateway.write_attempts)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT, blocked
        assert blocked["reason"] == (
            "authorization_command_limit_reserved_for_restoration")
        assert len(gateway.write_attempts) == attempts_before
        assert controller.execution._state[
            "authorization_write_count"] == 2

        # The reserved authorization commands still complete the two-write
        # ordered restoration (schedule while mode 3, then original mode 0).
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_writes = gateway.write_attempts[attempts_before:]
        assert [address for address, _ in restore_writes] == [0x1187, 0x1110]
        assert gateway.mode() == 0
        assert gateway.schedule() == SCHEDULE_A
        status = controller.execution_status()
        assert status["restoration_verified"] is True
        assert controller.execution._state["authorization_write_count"] == 4
        assert len(gateway.write_attempts) == 4
    finally:
        controller.close()


def test_aud19_authorization_limit_too_small_blocks_activation_before_write(
        tmp_path):
    # Authorization max_commands=3 cannot cover activation (2 writes) plus
    # the guaranteed 2-write restoration reserve; fail before any write.
    config = _config_for(tmp_path / "auth-too-small")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=10))
    _write_authorization_max_commands(config, 3)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        failed = controller.start_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == (
            "authorization_command_limit_reserved_for_restoration")
        assert gateway.write_attempts == []
        assert gateway.mode() == 0
        assert gateway.schedule() == SCHEDULE_A
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert controller.execution._state["authorization_write_count"] == 0
    finally:
        controller.close()


def test_aud19_authorization_restoration_precheck_no_partial_restore(tmp_path):
    # Even if persisted authorization usage leaves fewer commands than the
    # exact restoration plan, Stop & Restore fails before its first write.
    config = _config_for(tmp_path / "auth-restore-precheck")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=10))
    _write_authorization_max_commands(config, 4)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        assert controller.start_ems()["request_status"] == "success"
        # Simulate legacy/persisted usage that already consumed one reserved
        # slot without sending any extra physical command.
        execution = controller.execution
        execution._state["authorization_write_count"] = 3
        assert execution._persist() is True
        _set_gateway_profile(gateway, 3, SCHEDULE_B)
        attempts_before = len(gateway.write_attempts)
        blocked = controller.stop_and_restore_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == (
            "authorization_command_limit_exhausted")
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
    finally:
        controller.close()


def test_aud19_authorization_three_step_restore_precheck_and_sufficient_budget(
        tmp_path):
    # Authorization max_commands=4 covers activation (2) plus the normal
    # 2-command reserve, but an externally changed mode-0/differing-schedule
    # state needs the 3-write AUD-19 plan. It must fail before any write.
    config = _config_for(tmp_path / "auth-three-fail")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=10))
    _write_authorization_max_commands(config, 4)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert len(gateway.write_attempts) == 2
        _set_gateway_profile(gateway, 0, SCHEDULE_B)
        attempts_before = len(gateway.write_attempts)
        blocked = controller.stop_and_restore_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == (
            "authorization_command_limit_exhausted")
        assert len(gateway.write_attempts) == attempts_before
        status = controller.execution_status()
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
    finally:
        controller.close()

    # With max_commands=5 the same observed state completes all three
    # ordered writes and verifies the final original mode/schedule readback.
    config = _config_for(tmp_path / "auth-three-succeed")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=10))
    _write_authorization_max_commands(config, 5)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert len(gateway.write_attempts) == 2
        _set_gateway_profile(gateway, 0, SCHEDULE_B)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        restore_writes = gateway.write_attempts[2:]
        assert [address for address, _ in restore_writes] == [
            0x1110, 0x1187, 0x1110]
        assert restore_writes[0][1] == [3]
        assert restore_writes[1][1] == encode_schedule(SCHEDULE_A)
        assert restore_writes[2][1] == [0]
        assert gateway.mode() == 0
        assert gateway.schedule() == SCHEDULE_A
        status = controller.execution_status()
        assert status["restoration_verified"] is True
        assert controller.execution._state["authorization_write_count"] == 5
    finally:
        controller.close()


def test_aud19_authorization_digest_change_resets_reserve_accounting(tmp_path):
    config = _config_for(tmp_path / "auth-digest-reset")
    config = replace(
        config, execution=replace(config.execution, max_writes_per_boot=10))
    _write_authorization_max_commands(config, 4)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert len(gateway.write_attempts) == 2
        assert controller.execution._state["authorization_write_count"] == 2
        # A new authorization file (new digest, max_commands=5) resets the
        # authorization command counter before reserve accounting.
        _write_authorization_max_commands(config, 5)
        gateway.set_schedule(0, 50, 200)
        gateway.blocks[0x0404] = [1]
        assert controller.execution.supervise()["state"] == STATE_RECOVERING
        gateway.blocks[0x0404] = [2]
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE, recovered
        assert len(gateway.write_attempts) == 3
        assert controller.execution._state["authorization_write_count"] == 1
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert len(gateway.write_attempts) == 5
        assert gateway.mode() == 0
        assert gateway.schedule() == SCHEDULE_A
        assert controller.execution._state["authorization_write_count"] == 3
    finally:
        controller.close()
