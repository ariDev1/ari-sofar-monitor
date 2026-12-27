"""Phase 8.7A focused EMS recovery-integrity regressions.

All gateways, ownership leases, snapshots and on-demand responses are
synthetic in-memory fixtures. No serial port, gateway, inverter, production
configuration/database or service is touched.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_FAULT, STATE_RECOVERING, STATE_RECOVERY_REQUIRED,
)
from ari_sofar.ems_controller.snapshot_client import (
    LocalAcquisitionReadClient, SnapshotReadClient,
)
from test_ems_autonomous_execution import FakeAutonomousGateway, FakeOwnership
from test_ems_controller import FakeClock, ReadOnlyFakeTransport
from test_ems_phase8_2a import (
    _config_for, _rewrite_persisted_state, _snapshot_config,
)


def _manager(config, gateway, ownership, clock):
    return ShadowController(
        config, transport=ReadOnlyFakeTransport(),
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        clock=clock.monotonic, wall_clock=clock.wall)


def test_no_write_restart_recoveries_do_not_exhaust_restart_write_budget(
        tmp_path):
    name = "no-write-recovery-budget"
    base = _config_for(tmp_path / name)
    config = replace(
        base, execution=replace(base.execution, max_writes_per_boot=8))
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        assert writes_before == 2
    finally:
        controller.close()

    # Match the persisted live-state shape: 7/8 total writes consumed and
    # 6/8 restart-recovery writes recorded, while the inverter profile already
    # matches the desired Fixed Passive target.
    _rewrite_persisted_state(
        config, STATE_ACTIVE,
        write_count_boot=7,
        restart_recovery_writes=6,
        ownership_held=False,
        gateway_ownership=None,
    )

    observed = []
    for _ in range(3):
        ownership = FakeOwnership()
        restarted = _manager(config, gateway, ownership, clock)
        try:
            recovered = restarted.execution.recover_on_start()
            observed.append({
                "state": recovered["state"],
                "reason": recovered["reason"],
                "restart_recovery_writes":
                    recovered["restart_recovery_writes"],
                "write_count_boot": recovered["write_count_boot"],
            })
        finally:
            restarted.close()

    assert [item["state"] for item in observed] == [STATE_ACTIVE] * 3, observed
    assert [item["restart_recovery_writes"] for item in observed] == [6, 6, 6], observed
    assert [item["write_count_boot"] for item in observed] == [7, 7, 7], observed
    assert len(gateway.write_attempts) == writes_before


def test_failed_physical_restart_recovery_write_is_counted_without_retry(
        tmp_path):
    name = "failed-recovery-write-count"
    base = _config_for(tmp_path / name)
    config = replace(
        base, execution=replace(base.execution, max_writes_per_boot=8))
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert started["execution"]["write_count_boot"] == 2
        assert started["execution"]["restart_recovery_writes"] == 0

        gateway.write_mode = "readback_mismatch"
        gateway.set_schedule(0, 0, 0)
        gateway.blocks[0x0404] = [1]
        transition = controller.execution.supervise()
        assert transition["state"] == STATE_RECOVERING
        gateway.blocks[0x0404] = [2]
        failed = controller.execution.supervise()
        assert failed["state"] == STATE_RECOVERY_REQUIRED
        assert failed["unresolved_write"] is not None
        assert failed["write_count_boot"] == 3
        assert failed["restart_recovery_writes"] == 1
        attempts = len(gateway.write_attempts)
        assert attempts == 3
        # No automatic retry after the uncertain recovery write.
        controller.execution.supervise()
        assert len(gateway.write_attempts) == attempts
    finally:
        controller.close()


def test_normal_recovery_cannot_consume_restoration_write_reserve(tmp_path):
    name = "restoration-reserve"
    base = _config_for(tmp_path / name)
    config = replace(
        base, execution=replace(base.execution, max_writes_per_boot=4))
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller = _manager(config, gateway, FakeOwnership(), clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert len(gateway.write_attempts) == 2
        assert started["execution"]["write_count_boot"] == 2

        # Simulate an inverter restart with RAM-only schedule loss. Reapplying
        # Fixed Passive would need one normal write; two writes must remain
        # reserved for restoring the captured mode-0/original schedule state.
        gateway.set_schedule(0, 0, 0)
        gateway.blocks[0x0404] = [1]
        transition = controller.execution.supervise()
        assert transition["state"] == STATE_RECOVERING
        assert len(gateway.write_attempts) == 2

        gateway.blocks[0x0404] = [2]
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT, blocked
        assert blocked["reason"] == "write_budget_reserved_for_restoration"
        assert blocked["write_count_boot"] == 2
        assert len(gateway.write_attempts) == 2

        # The reserved budget still completes the explicit operator restore.
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert gateway.mode() == 0
        assert gateway.schedule() == {
            "gdes_w": 0, "blo_w": 0, "bup_w": 0}
        assert restored["execution"]["write_count_boot"] <= 4
    finally:
        controller.close()


def _partial_snapshot(clock):
    now = clock.wall().isoformat()
    supported = list(range(0x0405, 0x0411))
    unsupported = list(range(0x0411, 0x0417))
    return {
        "device_id": "inverter_home",
        "sequence": 10,
        "generated_at": now,
        "gateway": {
            "channel": "inverter_1",
            "slave_id": 1,
            "gateway_session_id": "gateway-session-10",
        },
        "read_only": True,
        "physical_write_capability": False,
        "blocks": {
            "fault_words_1_18": {
                "name": "fault_words_1_18",
                "address": 0x0405,
                "count": 18,
                "outcome": "unsupported_by_mask",
                "fresh": False,
                "raw_words": None,
                "error_category": "unsupported_by_mask",
                "error": "Not requested: partial mask",
                "capability_status": "unsupported",
                "capability_mask": {
                    "partial": True,
                    "supported_addresses": supported,
                    "unsupported_addresses": unsupported,
                },
                "supported_addresses": supported,
                "unsupported_addresses": unsupported,
                "max_age_s": 12.5,
                "observed_sequence": 10,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": "gateway-session-10",
                    "gateway_channel": "inverter_1",
                    "gateway_slave_id": 1,
                    "acquisition_sequence": 10,
                },
            },
        },
    }


class _IdentitySnapshotSource:
    def __init__(self, clock):
        self.clock = clock
        self.request_calls = []
        self.request_ids = []
        self.mutate_result = None

    def fetch_snapshot(self):
        return _partial_snapshot(self.clock)

    def request_read(self, address, quantity, *, timeout_s=4.0,
                     request_id=None):
        self.request_calls.append((address, quantity))
        self.request_ids.append(request_id)
        now = self.clock.wall().isoformat()
        result = {
            "request_status": "success",
            "request_id": request_id,
            "address": address,
            "quantity": quantity,
            "raw_words": [0] * quantity,
            "outcome": "success",
            "error": None,
            "error_category": None,
            "request_started_at": now,
            "response_received_at": now,
            "latency_ms": 1.0,
            "source": "local_acquisition",
            "snapshot_sequence": 10,
            "provenance": {
                "source": "local_acquisition",
                "device_id": "inverter_home",
                "gateway_session_id": "gateway-session-10",
                "gateway_channel": "inverter_1",
                "gateway_slave_id": 1,
                "acquisition_sequence": 10,
            },
        }
        if self.mutate_result is not None:
            self.mutate_result(result)
        return result

    def close(self):
        pass


def _mutate_request_id(result):
    result["request_id"] = "wrong-request-id"


def _mutate_address(result):
    result["address"] = 0x0404


def _mutate_quantity(result):
    result["quantity"] = result["quantity"] - 1


def _mutate_device_provenance(result):
    result["provenance"]["device_id"] = "inverter_lab"


def _mutate_missing_device_provenance(result):
    result["provenance"].pop("device_id", None)


def _mutate_gateway_session(result):
    result["provenance"]["gateway_session_id"] = "gateway-session-other"


def _mutate_missing_gateway_session(result):
    result["provenance"].pop("gateway_session_id", None)


@pytest.mark.parametrize("mutator,expected_message", [
    (_mutate_request_id, "request_id"),
    (_mutate_address, "address"),
    (_mutate_quantity, "quantity"),
    (_mutate_device_provenance, "device provenance"),
    (_mutate_missing_device_provenance, "device provenance"),
    (_mutate_gateway_session, "gateway session"),
    (_mutate_missing_gateway_session, "gateway session"),
])
def test_partial_mask_on_demand_binds_request_address_device_and_session(
        tmp_path, mutator, expected_message):
    config = _snapshot_config(tmp_path / expected_message.replace(" ", "-"),
                               "partial-identity")
    clock = FakeClock()
    source = _IdentitySnapshotSource(clock)
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        valid = adapter.read(0x0405, 12)
        assert valid.ok is True, valid
        assert valid.raw_words == [0] * 12
        assert source.request_ids[-1]
        assert source.request_calls == [(0x0405, 12)]

        source.mutate_result = mutator
        rejected = adapter.read(0x0405, 12)
        assert rejected.ok is False
        assert rejected.raw_words is None
        assert rejected.category == "invalid_response"
        assert expected_message in (rejected.message or "")
    finally:
        adapter.close()


class _DirectOnDemandProxy:
    def __init__(self, clock):
        self.clock = clock
        self.expected_device_id = "inverter_home"
        self.mutate_result = None

    def request_read(self, address, quantity, *, timeout_s=4.0,
                     request_id=None):
        now = self.clock.wall().isoformat()
        result = {
            "request_status": "success",
            "request_id": request_id,
            "address": address,
            "quantity": quantity,
            "raw_words": [3] * quantity,
            "request_started_at": now,
            "response_received_at": now,
            "latency_ms": 1.0,
            "snapshot_sequence": 10,
            "provenance": {
                "source": "local_acquisition",
                "device_id": "inverter_home",
                "gateway_session_id": "gateway-session-10",
            },
        }
        if self.mutate_result is not None:
            self.mutate_result(result)
        return result

    def close(self):
        pass


@pytest.mark.parametrize("mutator,expected_message", [
    (_mutate_request_id, "request_id"),
    (_mutate_address, "address"),
    (_mutate_quantity, "quantity"),
    (_mutate_device_provenance, "device provenance"),
    (_mutate_missing_device_provenance, "device provenance"),
    (_mutate_gateway_session, "gateway session"),
    (_mutate_missing_gateway_session, "gateway session"),
])
def test_direct_on_demand_binds_request_address_device_and_session(
        tmp_path, mutator, expected_message):
    config = _snapshot_config(tmp_path / ("direct-" + expected_message.replace(
        " ", "-")), "direct-identity")
    clock = FakeClock()
    proxy = _DirectOnDemandProxy(clock)
    adapter = LocalAcquisitionReadClient(
        config.snapshot, client=proxy, clock=clock.monotonic,
        wall_clock=clock.wall, expected_device_id="inverter_home",
        expected_gateway_session_id="gateway-session-10")
    valid = adapter.read(0x1110, 1)
    assert valid.ok is True, valid
    assert valid.raw_words == [3]

    proxy.mutate_result = mutator
    rejected = adapter.read(0x1110, 1)
    assert rejected.ok is False
    assert rejected.raw_words is None
    assert rejected.category == "invalid_response"
    assert expected_message in (rejected.message or "")
