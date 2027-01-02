"""Phase 8.2A WP-01/WP-02 synthetic EMS safety/recovery regression tests.

All gateways, ownership adapters, snapshots and authorizations are in-memory
or temporary isolated fixtures. No serial port, production database/config,
service, network device or physical write is exercised.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import types

import pytest

from ari_sofar.ems_controller import execution as execution_module
from ari_sofar.ems_controller.client import ReadOutcome
from ari_sofar.ems_controller.config import (
    EXECUTION_MODE_PERMANENT, EXECUTION_MODE_SUPERVISED, FIXED_PASSIVE,
    SnapshotSourceConfig, load_controller_config,
)
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    EXECUTION_SCHEMA_V1, EXECUTION_SCHEMA_V2, REQUIRED_LOCAL_BLOCKS,
    REQUIRED_MASKS, STATE_ACTIVE, STATE_ACTIVATING,
    STATE_COMMUNICATION_LOST, STATE_FAULT, STATE_MANUAL_OWNERSHIP,
    STATE_MONITORING, STATE_PAUSED, STATE_RECOVERING,
    STATE_RECOVERY_REQUIRED, STATE_RESTORING, STATE_STARTING,
    encode_schedule,
)
from ari_sofar.ems_controller.snapshot_client import SnapshotReadClient
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, FakeOwnership, _controller,
    _write_controller_config,
)
from test_ems_controller import FakeClock, _snapshot_controller


class _SyntheticCrash(BaseException):
    """Simulates an abrupt process crash escaping normal exception handlers."""


class _OwnedFakeGateway(FakeAutonomousGateway):
    """Fake gateway with independent gateway command-ownership endpoints."""

    def __init__(self, *, write_mode: str | None = None):
        super().__init__(write_mode=write_mode)
        self.gateway_lease: dict | None = None
        self.gateway_acquires: list[tuple] = []
        self.gateway_renews: list[tuple] = []
        self.gateway_releases: list[tuple] = []
        self.gateway_renew_returns_missing = False
        self.gateway_renew_conflict = False

    def acquire_command_ownership(self, owner_id: str, *, ttl_s: float,
                                  reason: str | None = None) -> dict:
        self.gateway_acquires.append((owner_id, ttl_s, reason))
        self.gateway_lease = {
            "lease_id": f"gw-lease-{len(self.gateway_acquires)}",
            "owner_id": owner_id, "mode": "autonomous_control",
            "ttl_s": ttl_s, "channel": "inverter_1", "slave_id": 1,
            "device_id": "inverter_home", "firmware": "V120005",
            "protocol_version": "01.36",
        }
        return {"ownership": dict(self.gateway_lease)}

    def renew_command_ownership(self, owner_id: str, *, ttl_s: float,
                                reason: str | None = None) -> dict:
        self.gateway_renews.append((owner_id, ttl_s, reason))
        if self.gateway_renew_conflict:
            raise execution_module.CommandOwnershipClientError(
                "gateway lease held by another owner",
                category="command_ownership_conflict")
        if self.gateway_renew_returns_missing:
            return {"ownership": None}
        if self.gateway_lease is None or \
                self.gateway_lease.get("owner_id") != owner_id:
            return self.acquire_command_ownership(
                owner_id, ttl_s=ttl_s, reason=reason)
        return {"ownership": dict(self.gateway_lease)}

    def release_command_ownership(self, *, reason: str | None = None) -> dict:
        self.gateway_releases.append((reason,))
        self.gateway_lease = None
        return {"ownership": {"released": True}}

    def status(self) -> dict:
        lease = (dict(self.gateway_lease)
                 if isinstance(self.gateway_lease, dict) else None)
        active_leases = [lease] if lease is not None else []
        active = ({lease["channel"]: lease}
                  if lease is not None and lease.get("channel")
                  else {})
        return {
            "protocol": "ari-rtu-gateway/1",
            "request_status": "success",
            "operation": "ownership_status",
            "ownership": {
                "ownership_enforced": True,
                "active_leases": active_leases,
                "active": active,
            },
        }


class _StaticSnapshotClient:
    """Fast coherent snapshot source used for EMS-03 preflight tests."""

    def __init__(self, clock, words: dict[int, int], *, sequence: int = 1):
        self.clock = clock
        self.words = words
        self.sequence = sequence
        self.fetch_count = 0
        self.gateway_session_id = "gateway-session-1"

    def fetch_snapshot(self) -> dict:
        self.fetch_count += 1
        now = self.clock.wall().isoformat()
        blocks = {}
        for name, address, count in REQUIRED_LOCAL_BLOCKS + REQUIRED_MASKS:
            blocks[name] = {
                "name": name, "address": address, "count": count,
                "outcome": "success", "fresh": True,
                "raw_words": [self.words.get(address + offset, 0)
                              for offset in range(count)],
                "request_started_at": now, "response_received_at": now,
                "latency_ms": 1.0, "observed_sequence": self.sequence,
                "max_age_s": 60.0,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": self.gateway_session_id,
                },
            }
        return {
            "device_id": "inverter_home", "sequence": self.sequence,
            "generated_at": now, "read_only": True,
            "gateway": {"gateway_session_id": self.gateway_session_id},
            "physical_write_capability": False, "blocks": blocks,
        }

    def request_read(self, *args, **kwargs):
        raise AssertionError("snapshot reader must not use on-demand reads")

    def close(self):
        pass


def _new_controller(config, *, gateway=None, ownership=None, clock=None,
                    client=None, transaction_reader=None,
                    readiness_reader=None):
    gateway = gateway or FakeAutonomousGateway()
    ownership = ownership or FakeOwnership()
    clock = clock or FakeClock()
    kwargs = {
        "transport": __import__("test_ems_controller").ReadOnlyFakeTransport(),
        "execution_reader": gateway,
        "execution_writer": gateway,
        "execution_ownership": ownership,
        "clock": clock.monotonic,
        "wall_clock": clock.wall,
    }
    if client is not None:
        kwargs["client"] = client
        kwargs.pop("execution_reader", None)
    if transaction_reader is not None:
        kwargs["execution_transaction_reader"] = transaction_reader
    if readiness_reader is not None:
        kwargs["execution_readiness_reader"] = readiness_reader
    controller = ShadowController(config, **kwargs)
    return controller, gateway, ownership, clock


def _config_for(tmp_path: Path, name: str = "case"):
    path = _write_controller_config(tmp_path / name)
    return load_controller_config(path)


def _snapshot_config(tmp_path: Path, name: str = "snapshot"):
    config = _config_for(tmp_path, name)
    token = tmp_path / name / "snapshot.token"
    token.write_text("synthetic-snapshot-token")
    token.chmod(0o600)
    return replace(
        config, source="snapshot",
        snapshot=SnapshotSourceConfig(
            address="127.0.0.1", port=18082, token_file=str(token),
            use_tls=False, network_timeout_s=0.5))


def _gateway_words(gateway) -> dict[int, int]:
    words: dict[int, int] = {}
    for address, values in gateway.blocks.items():
        if isinstance(values, list):
            for offset, word in enumerate(values):
                words[address + offset] = word
        else:
            words[address] = values
    return words


def _seed_state(controller, state: str, **fields) -> None:
    execution = controller.execution
    execution._state["state"] = state
    execution._state.update(fields)
    assert execution._persist() is True


def _rewrite_persisted_state(config, state: str, **fields) -> None:
    path = Path(config.state_dir) / "execution.json"
    data = json.loads(path.read_text())
    data.update({
        "schema": EXECUTION_SCHEMA_V2,
        "state": state,
        **fields,
    })
    data["state_checksum"] = execution_module._state_checksum(data)
    path.write_text(json.dumps(data))


# ---------------------------------------------------------------------------
# WP-01 EMS-02 / EMS-04: truthful status and publication freshness
# ---------------------------------------------------------------------------

def test_active_flag_matrix_and_optional_operation_readiness(tmp_path):
    controller, gateway, ownership, clock = _controller(tmp_path / "matrix")
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["active_regulation"] is True
        assert status["regulation_confirmed"] is True
        assert status["restoration_required"] is True
        assert status["restoration_failed"] is False
        assert status["supervision"]["healthy"] is True
        assert status["supervision"]["fresh"] is True
        assert status["supervision"]["age_s"] == 0.0
        assert status["supervision"]["max_age_s"] == max(
            2.0 * controller.config.execution.verify_interval_s,
            controller.config.freshness_max_age_s)
        assert status["supervision"]["last_successful_at"]
        assert status["supervision"]["last_execution_verified_at"]
        assert status["supervision"]["last_ownership_renewal_at"]
        assert status["last_successful_supervision_at"]
        readiness = status["optional_operation_readiness"]
        assert readiness["contract"] == "ems_optional_operation_readiness_v1"
        assert readiness["evaluated_at"]
        assert readiness["ready"] is True
        assert readiness["blockers"] == []
        assert readiness["state"] == STATE_ACTIVE
        assert readiness["active_regulation"] is True
        assert readiness["regulation_confirmed"] is True
        assert readiness["authorization_valid"] is True
        assert readiness["ownership_held"] is True
        assert readiness["ownership_mode"] == "autonomous_control"
        assert readiness["owner_id"] == ownership.holder
        assert readiness["generation"] == 1
        assert readiness["supervision"] == status["supervision"]
        assert readiness["last_successful_supervision_at"] == \
            status["last_successful_supervision_at"]
        assert readiness["supervision_max_age_s"] == max(
            2.0 * controller.config.execution.verify_interval_s,
            controller.config.freshness_max_age_s)
        # Normal outstanding restoration obligation is allowed while active.
        assert readiness["normal_restoration_obligation_present"] is True
        assert readiness["recovery_obligation_present"] is False
        assert readiness["unresolved_write"] is False
        assert readiness["restoration_failed"] is False
        assert "physical_write_capability" not in readiness

        # Stale supervision fails readiness closed while state stays active.
        clock.advance(status["supervision"]["max_age_s"] + 1.0)
        stale = controller.execution_status()
        assert stale["active_regulation"] is True
        assert stale["regulation_confirmed"] is False
        assert stale["supervision"]["fresh"] is False
        assert stale["supervision"]["healthy"] is False
        assert "supervision_stale" in stale["supervision"]["blockers"]
        stale_readiness = stale["optional_operation_readiness"]
        assert stale_readiness["ready"] is False
        assert "supervision_stale" in stale_readiness["blockers"]

        # Fresh supervision restores health/readiness.
        monitored = controller.execution.supervise()
        assert monitored["state"] == STATE_ACTIVE
        assert monitored["supervision"]["healthy"] is True
        assert monitored["optional_operation_readiness"]["ready"] is True
        assert len(gateway.write_attempts) == 2
    finally:
        controller.close()

    # Every transitional/non-active persisted state reports false active flag.
    for non_active in (
            STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING, STATE_FAULT,
            STATE_COMMUNICATION_LOST, STATE_RECOVERING, STATE_MANUAL_OWNERSHIP,
            STATE_PAUSED, STATE_RECOVERY_REQUIRED, STATE_MONITORING):
        case = tmp_path / f"state-{non_active}"
        c, g, o, clk = _controller(case)
        try:
            _seed_state(c, non_active, reason="synthetic_non_active_state",
                        ownership_held=False)
            st = c.execution_status()
            assert st["state"] == non_active
            assert st["active_regulation"] is False, non_active
            assert st["regulation_confirmed"] is False, non_active
            readiness = st["optional_operation_readiness"]
            assert readiness["contract"] == \
                "ems_optional_operation_readiness_v1"
            assert readiness["ready"] is False, non_active
            assert readiness["active_regulation"] is False
            assert readiness["regulation_confirmed"] is False
            assert "state_not_active" in readiness["blockers"]
            assert "physical_write_capability" not in readiness
        finally:
            c.close()


def test_optional_readiness_fails_closed_for_auth_ownership_unresolved_and_failure(
        tmp_path):
    # Deleted authorization file invalidates readiness even while active.
    controller, gateway, ownership, clock = _controller(tmp_path / "auth")
    try:
        assert controller.start_ems()["request_status"] == "success"
        (tmp_path / "auth" / "autonomous-authorization.json").unlink()
        status = controller.execution_status()
        assert status["active_regulation"] is True
        assert status["optional_operation_readiness"]["ready"] is False
        assert "authorization_invalid" in \
            status["optional_operation_readiness"]["blockers"]
        assert status["supervision"]["healthy"] is False
    finally:
        controller.close()

    # Unresolved write / restoration failure are fail-closed.
    c2, g2, o2, clk2 = _controller(tmp_path / "unresolved")
    try:
        assert c2.start_ems()["request_status"] == "success"
        c2.execution._unresolved_write = {
            "register_address": 0x1187, "register_width": 6,
            "expected_words": encode_schedule(FIXED_PASSIVE),
            "pre_write_words": None, "request_id": "synthetic",
            "error_category": "synthetic_unresolved", "message": "test",
            "recorded_at": "2026-12-26T00:00:00+00:00",
            "transmission": {}, "no_automatic_retry": True,
        }
        c2.execution._state["state"] = STATE_RECOVERY_REQUIRED
        st = c2.execution_status()
        assert st["active_regulation"] is False
        readiness = st["optional_operation_readiness"]
        assert readiness["ready"] is False
        assert readiness["unresolved_write"] is True
        assert readiness["recovery_obligation_present"] is True
        assert "unresolved_write" in readiness["blockers"]
    finally:
        c2.close()

    c3, g3, o3, clk3 = _controller(tmp_path / "restoration-failed")
    try:
        assert c3.start_ems()["request_status"] == "success"
        c3.execution._state["state"] = STATE_RECOVERY_REQUIRED
        c3.execution._record_restoration_failure_state(
            "synthetic_restoration_failure", "synthetic test")
        st = c3.execution_status()
        assert st["active_regulation"] is False
        assert st["restoration_failed"] is True
        assert st["restoration_failure"]["category"] == \
            "synthetic_restoration_failure"
        readiness = st["optional_operation_readiness"]
        assert readiness["ready"] is False
        assert readiness["restoration_failed"] is True
        assert readiness["recovery_obligation_present"] is True
        assert "restoration_failed" in readiness["blockers"]
    finally:
        c3.close()


def test_snapshot_refresh_preserves_execution_evaluation_freshness(tmp_path):
    controller, client, clock = _snapshot_controller(
        tmp_path, poll_interval_s=10.0, freshness_max_age_s=15.0, age_s=6.0)
    try:
        report = controller.run_cycle()
        pub = report["status_publication"]
        execution_evaluated_at = pub["execution_status_evaluated_at"]
        assert execution_evaluated_at
        assert pub["execution_status_fresh"] is True
        assert pub["execution_status_stale"] is False
        assert pub["execution_status_evaluated_age_s"] == 0.0
        # Config publication refresh stays fresh across periodic refreshes,
        # while execution status retains its older evaluation timestamp.
        clock.advance(11.0)
        refreshed = controller.refresh_snapshot_publication()
        assert refreshed["status_publication"]["fresh"] is True
        assert refreshed["status_publication"]["source"] == "snapshot_refresh"
        assert refreshed["status_publication"]["execution_status_fresh"] \
            is True
        assert refreshed["status_publication"]["execution_status_evaluated_at"] \
            == execution_evaluated_at
        # Advance past execution supervision max age (max(2*10, 15) = 20 s)
        # then refresh only publication: execution must be explicitly stale.
        clock.advance(10.1)
        refreshed = controller.refresh_snapshot_publication()
        pub2 = refreshed["status_publication"]
        assert pub2["fresh"] is True
        assert pub2["age_s"] == 0.0
        assert pub2["execution_status_evaluated_at"] == \
            execution_evaluated_at
        assert pub2["execution_status_evaluated_age_s"] == 21.1
        assert pub2["execution_status_max_age_s"] == 20.0
        assert pub2["execution_status_fresh"] is False
        assert pub2["execution_status_stale"] is True
        assert pub2["execution_status_stale_reason"] == \
            "execution_status_age_exceeded"
        # GET /v1/execution uses published_execution_status; /v1/status uses
        # status(); neither may make stale execution evidence look fresh.
        published_exec = controller.published_execution_status()
        assert published_exec["status_publication"]["fresh"] is True
        assert published_exec["status_publication"][
            "execution_status_fresh"] is False
        assert published_exec["status_publication"][
            "execution_status_evaluated_at"] == execution_evaluated_at
        status_view = controller.status()
        assert status_view["status_publication"]["fresh"] is True
        assert status_view["status_publication"][
            "execution_status_fresh"] is False
        assert status_view["status_publication"][
            "execution_status_stale"] is True
    finally:
        controller.close()


# ---------------------------------------------------------------------------
# WP-01 EMS-03: snapshot-reader preflight and bounded failure cleanup
# ---------------------------------------------------------------------------

def test_snapshot_preflight_uses_coherent_snapshot_not_slow_on_demand(
        tmp_path, monkeypatch):
    from ari_sofar.ems_controller import snapshot_client as snapshot_module

    config = _snapshot_config(tmp_path, "ems03")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    # Unsafe battery temperature makes preflight fail closed.
    gateway.blocks[0x0604] = [4000, 0, 0, 60, 70, 99]
    slow_requests: list[tuple[int, int]] = []

    class SlowOnDemandProxy:
        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            slow_requests.append((address, quantity))
            # Synthetic slow serial on-demand read.
            import time as _time
            _time.sleep(0.2)
            return {
                "request_status": "success",
                "raw_words": [gateway.blocks.get(address + offset, 0)
                              for offset in range(quantity)],
                "request_started_at": clock.wall().isoformat(),
                "response_received_at": clock.wall().isoformat(),
                "latency_ms": 200.0, "snapshot_sequence": 1,
                "provenance": {"source": "slow_on_demand"},
            }

        def close(self):
            pass

    monkeypatch.setattr(
        snapshot_module, "SnapshotClient",
        lambda *args, **kwargs: SlowOnDemandProxy())
    snapshot_source = _StaticSnapshotClient(
        clock, _gateway_words(gateway))
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=snapshot_source, clock=clock.monotonic,
        wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        execution_transaction_reader=gateway,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        import time as _time
        started = _time.monotonic()
        result = controller.start_ems()
        elapsed = _time.monotonic() - started
        assert result["request_status"] == "failure"
        assert result["error_category"] == "preflight_blocked"
        assert slow_requests == []
        assert snapshot_source.fetch_count == 1
        # Bounded preflight despite a slow on-demand proxy that would require
        # ~16 * 0.2 s if sequential on-demand reads were used.
        assert elapsed < 1.0
        # Ownership acquired for Start must be released on preflight failure.
        assert ownership.holder is None
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["ownership"]["held"] is False
        assert status["active_regulation"] is False
        assert gateway.write_attempts == []
    finally:
        controller.close()


def test_snapshot_reader_partial_mask_supported_runs_use_on_demand(
        tmp_path):
    config = _snapshot_config(tmp_path, "partial-mask")
    clock = FakeClock()
    now = clock.wall().isoformat()
    supported = list(range(0x0405, 0x0411))
    unsupported = list(range(0x0411, 0x0417))

    class PartialSnapshotSource:
        def __init__(self):
            self.calls = []
            self.request_read_calls = []

        def fetch_snapshot(self):
            return {
                "device_id": "inverter_home", "sequence": 10,
                "generated_at": now, "read_only": True,
                "gateway": {"gateway_session_id": "gateway-session-10"},
                "physical_write_capability": False,
                "blocks": {
                    "fault_words_1_18": {
                        "name": "fault_words_1_18", "address": 0x0405,
                        "count": 18, "outcome": "unsupported_by_mask",
                        "fresh": False, "raw_words": None,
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
                            "acquisition_sequence": 10,
                        },
                    },
                },
            }

        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            self.request_read_calls.append((address, quantity))
            assert address == 0x0405 and quantity == 12
            return {
                "request_status": "success",
                "request_id": request_id,
                "address": address,
                "quantity": quantity,
                "raw_words": [0] * quantity,
                "request_started_at": now,
                "response_received_at": now,
                "latency_ms": 42.0,
                "snapshot_sequence": 10,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": "gateway-session-10",
                    "acquisition_sequence": 10,
                },
            }

        def close(self):
            pass

    source = PartialSnapshotSource()
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        outcome = adapter.read(0x0405, 12)
        assert outcome.ok is True
        assert outcome.raw_words == [0] * 12
        assert outcome.source == "local_acquisition_on_demand"
        assert source.request_read_calls == [(0x0405, 12)]

        # Requests that include unsupported addresses are never forwarded.
        before = list(source.request_read_calls)
        for address, quantity in ((0x0405, 18), (0x0411, 6),
                                  (0x040D, 6)):
            failed = adapter.read(address, quantity)
            assert failed.ok is False
            assert failed.raw_words is None
            assert source.request_read_calls == before
    finally:
        adapter.close()


def test_controller_preflight_partial_fault_mask_uses_supported_run_only(
        tmp_path):
    config = _snapshot_config(tmp_path, "partial-fault-preflight")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    # ARI-style mask: 12 of 18 fault words 1-18 supported, all 12 words
    # 19-30 supported. Actual profile already matches Fixed Passive desired.
    gateway.blocks[0x0400] = [16383, 65473, 1409, 65535]
    gateway.blocks[0x1110] = [3]
    gateway.blocks[0x1184] = [0, 0]
    gateway.set_schedule(0, 100, 400)
    supported = list(range(0x0405, 0x0411))
    unsupported = list(range(0x0411, 0x0417))

    class PartialFaultSnapshot(_StaticSnapshotClient):
        def __init__(self):
            super().__init__(clock, _gateway_words(gateway))
            self.request_read_calls: list[tuple[int, int]] = []

        def fetch_snapshot(self):
            snapshot = super().fetch_snapshot()
            block = snapshot["blocks"]["fault_words_1_18"]
            block.update({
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
            })
            return snapshot

        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            self.request_read_calls.append((address, quantity))
            if not all(item in supported
                       for item in range(address, address + quantity)):
                raise AssertionError(
                    f"unsupported fault range requested: {address:#06x}/{quantity}")
            return {
                "request_status": "success",
                "request_id": request_id,
                "address": address,
                "quantity": quantity,
                "raw_words": [0] * quantity,
                "request_started_at": clock.wall().isoformat(),
                "response_received_at": clock.wall().isoformat(),
                "latency_ms": 1.0,
                "snapshot_sequence": 1,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": self.gateway_session_id,
                },
            }

    source = PartialFaultSnapshot()
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=adapter,
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        execution_transaction_reader=gateway,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "success", result
        assert source.request_read_calls
        assert source.request_read_calls == \
            [(0x0405, 12)] * len(source.request_read_calls)
        assert gateway.write_attempts == []
        assert gateway.writes == []
        status = controller.execution_status()
        assert status["state"] == STATE_ACTIVE
        assert status["active_regulation"] is True
        assert status["last_preflight_blockers"] == []
        assert status["original_snapshot"]["present"] is True
        assert status["restoration_required"] is True
        # Shadow supervision cycle also uses only the supported fault run.
        report = controller.run_cycle()
        assert report["overall_status"] == "matches"
        assert all(item in supported
                   for address, quantity in source.request_read_calls
                   for item in range(address, address + quantity))
        assert source.request_read_calls
        assert gateway.write_attempts == []
    finally:
        controller.close()


def test_stop_restore_preflight_uses_snapshot_reader(tmp_path, monkeypatch):
    from ari_sofar.ems_controller import snapshot_client as snapshot_module

    config = _snapshot_config(tmp_path, "ems03-restore")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    slow_requests: list[tuple[int, int]] = []

    class SlowOnDemandProxy:
        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            slow_requests.append((address, quantity))
            return {
                "request_status": "success",
                "raw_words": [gateway.blocks.get(address + offset, 0)
                              for offset in range(quantity)],
                "request_started_at": clock.wall().isoformat(),
                "response_received_at": clock.wall().isoformat(),
                "latency_ms": 1.0, "snapshot_sequence": 1,
                "provenance": {"source": "slow_on_demand"},
            }

        def close(self):
            pass

    monkeypatch.setattr(
        snapshot_module, "SnapshotClient",
        lambda *args, **kwargs: SlowOnDemandProxy())
    snapshot_source = _StaticSnapshotClient(
        clock, _gateway_words(gateway))
    snapshot_adapter = SnapshotReadClient(
        config.snapshot, client=snapshot_source, clock=clock.monotonic,
        wall_clock=clock.wall)
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=snapshot_adapter,
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        execution_transaction_reader=gateway,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        # Local snapshot source reflects post-activation words for restore
        # preflight (no on-demand reads should be required).
        snapshot_source.words.update({0x1110: 3})
        for offset, word in enumerate(encode_schedule(FIXED_PASSIVE)):
            snapshot_source.words[0x1187 + offset] = word
        clock.advance(1.0)
        slow_requests.clear()
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        assert slow_requests == []
        assert gateway.mode() == 0
    finally:
        controller.close()


# ---------------------------------------------------------------------------
# WP-01 EMS-09: supervision exceptions fail closed
# ---------------------------------------------------------------------------

def test_supervision_exception_is_emitted_and_fails_closed(tmp_path):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems09")
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert ownership.holder is not None
        writes_before = len(gateway.write_attempts)

        def explode():
            raise RuntimeError("synthetic supervision failure")

        controller.execution.supervise = explode
        report = controller.run_cycle()
        assert report["execution"]["state"] == STATE_FAULT
        assert report["execution"]["active_regulation"] is False
        assert report["execution"]["optional_operation_readiness"]["ready"] \
            is False
        assert ownership.holder is None
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == "supervision_exception"
        assert status["ownership"]["held"] is False
        assert status["active_regulation"] is False
        assert "supervision_exception" in \
            status["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        events = controller.events(limit=200)["events"]
        error_events = [
            event for event in events
            if event["event"] == "execution_supervision_failed"]
        assert error_events
        details = error_events[-1]["details"]
        assert details["error_class"] == "RuntimeError"
        assert details["error_category"] == "supervision_exception"
        assert details["fail_closed"] is True
        fail_closed_events = [
            event for event in events
            if event["event"] == "autonomous_supervision_failed"]
        assert fail_closed_events
        assert fail_closed_events[-1]["severity"] == "error"
    finally:
        controller.close()


# ---------------------------------------------------------------------------
# WP-01 EMS-12: communication-loss recovery ownership and leases
# ---------------------------------------------------------------------------

def test_communication_recovery_yields_to_manual_takeover_and_never_activates(
        tmp_path):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems12a")
    try:
        assert controller.start_ems()["request_status"] == "success"
        gateway.fail_read = True
        lost = controller.execution.supervise()
        assert lost["state"] == STATE_COMMUNICATION_LOST
        assert lost["supervision"]["last_communication_failure_at"]
        assert controller.execution_status()["supervision"][
            "last_communication_failure_at"]
        writes_before = len(gateway.write_attempts)
        # Manual operator takeover during the outage.
        ownership.holder = "operator-manual"
        ownership.mode = "manual_control"
        gateway.fail_read = False
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_MANUAL_OWNERSHIP
        assert recovered["active_regulation"] is False
        assert recovered["ownership"]["held"] is False
        assert recovered["ownership"]["owner_id"] is None or \
            recovered["ownership"]["held"] is False
        assert "ownership" in recovered["reason"] or \
            recovered["reason"] == \
            "ownership_conflict_or_manual_takeover_during_communication_loss"
        assert "ownership_conflict" in recovered["last_preflight_blockers"]
        assert ownership.holder == "operator-manual"
        assert len(gateway.write_attempts) == writes_before
        events = [e["event"] for e in controller.events(limit=200)["events"]]
        assert "autonomous_yielded_to_manual_ownership" in events
    finally:
        ownership.holder = None
        controller.close()


def test_communication_recovery_rejects_missing_original_local_lease(tmp_path):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems12b")
    try:
        assert controller.start_ems()["request_status"] == "success"
        gateway.fail_read = True
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        writes_before = len(gateway.write_attempts)
        # Simulate lease expiry during an outage longer than ownership_ttl_s.
        ownership.holder = None
        ownership.mode = None
        clock.advance(31.0)
        gateway.fail_read = False
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["regulation_confirmed"] is False
        assert blocked["ownership"]["held"] is False
        assert ownership.holder is None
        assert "ownership_continuity_missing" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert blocked["restoration_required"] is True
        assert blocked["restoration_verified"] is False
    finally:
        controller.close()


def test_communication_recovery_requires_valid_gateway_lease_before_active(
        tmp_path):
    gateway = _OwnedFakeGateway()
    controller, gateway, ownership, clock = _controller(
        tmp_path / "ems12c", gateway=gateway)
    try:
        assert controller.start_ems()["request_status"] == "success"
        assert gateway.gateway_lease is not None
        gateway.fail_read = True
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        gateway.fail_read = False
        # Gateway renew reports the lease missing: recovery must fail closed,
        # never report ACTIVE without a valid gateway lease.
        gateway.gateway_renew_returns_missing = True
        writes_before = len(gateway.write_attempts)
        failed = controller.execution.supervise()
        assert failed["state"] == STATE_FAULT
        assert failed["active_regulation"] is False
        assert failed["ownership"]["held"] is False
        assert len(gateway.write_attempts) == writes_before
        assert "gateway_command_ownership_missing" in \
            failed["last_preflight_blockers"]
    finally:
        controller.close()

    # Gateway conflict during recovery yields to manual ownership.
    g2 = _OwnedFakeGateway()
    c2, g2, o2, clk2 = _controller(tmp_path / "ems12d", gateway=g2)
    try:
        assert c2.start_ems()["request_status"] == "success"
        g2.fail_read = True
        assert c2.execution.supervise()["state"] == STATE_COMMUNICATION_LOST
        g2.fail_read = False
        g2.gateway_renew_conflict = True
        yielded = c2.execution.supervise()
        assert yielded["state"] == STATE_MANUAL_OWNERSHIP
        assert yielded["active_regulation"] is False
        assert yielded["ownership"]["held"] is False
        assert o2.holder is None
    finally:
        c2.close()


# ---------------------------------------------------------------------------
# WP-02 EMS-05: restart normalization matrix
# ---------------------------------------------------------------------------

def test_restart_normalization_matrix(tmp_path):
    expectations = {
        STATE_STARTING: (STATE_RECOVERY_REQUIRED,
                         "controller_restarted_during_start"),
        STATE_ACTIVATING: (STATE_RECOVERING,
                           "controller_restarted_recovery_pending"),
        STATE_RESTORING: (STATE_RECOVERY_REQUIRED,
                          "controller_restarted_during_restoration"),
        STATE_ACTIVE: (STATE_RECOVERING,
                       "controller_restarted_recovery_pending"),
        STATE_COMMUNICATION_LOST: (STATE_RECOVERING,
                                   "controller_restarted_recovery_pending"),
        STATE_RECOVERING: (STATE_RECOVERING,
                           "controller_restarted_recovery_pending"),
        STATE_FAULT: (STATE_FAULT, None),
        STATE_MONITORING: (STATE_MONITORING, None),
        STATE_PAUSED: (STATE_PAUSED, None),
        STATE_MANUAL_OWNERSHIP: (STATE_MANUAL_OWNERSHIP, None),
        STATE_RECOVERY_REQUIRED: (STATE_RECOVERY_REQUIRED, None),
    }
    for persisted_state, (expected_state, expected_reason) in \
            expectations.items():
        case = tmp_path / f"restart-{persisted_state}"
        c1, g1, o1, clk1 = _controller(case)
        try:
            if persisted_state in (STATE_ACTIVE, STATE_RESTORING,
                                   STATE_ACTIVATING):
                # Ensure original restoration obligation exists for restore
                # reachability checks.
                assert c1.start_ems()["request_status"] == "success"
        finally:
            c1.close()
        _rewrite_persisted_state(
            c1.config, persisted_state,
            reason="synthetic_persisted_reason",
            ownership_held=True,
            owner_id="ems-autonomous:inverter_home:7",
            gateway_ownership={"lease_id": "stale-lease"})
        c2, g2, o2, clk2 = _new_controller(c1.config)
        try:
            status = c2.execution_status()
            assert status["state"] == expected_state, (
                persisted_state, status["state"], status["reason"])
            if expected_reason is not None:
                assert status["reason"] == expected_reason
            assert status["active_regulation"] is False
            assert status["ownership"]["held"] is False
            assert status["ownership"]["gateway_lease"] is None
            assert o2.holder is None
            # No writes on restart/normalization.
            assert g2.write_attempts == []
            if persisted_state == STATE_RESTORING:
                assert status["restoration_failed"] is True
                assert status["restoration_failure"]["category"] == \
                    "controller_restarted_during_restoration"
                assert status["restoration_required"] is True
                assert status["restoration_verified"] is False
            if persisted_state in (
                    STATE_STARTING, STATE_ACTIVATING, STATE_RESTORING):
                # Start/Transfer are blocked while recovery is unresolved.
                blocked = c2.start_ems()
                assert blocked["request_status"] == "failure"
                assert blocked["error_category"] in (
                    "recovery_required", "execution_state_invalid")
                blocked_t = c2.transfer_and_activate_ems()
                assert blocked_t["request_status"] == "failure"
                assert blocked_t["error_category"] in (
                    "recovery_required", "execution_state_invalid")
                assert g2.write_attempts == []
            # Every persisted state has a deterministic non-stuck status.
            assert status["state"] in (
                STATE_RECOVERY_REQUIRED, STATE_RECOVERING, STATE_FAULT,
                STATE_MONITORING, STATE_PAUSED, STATE_MANUAL_OWNERSHIP)
        finally:
            c2.close()


def test_restart_starting_is_reconcilable_read_only(tmp_path):
    c1, g1, o1, clk1 = _controller(tmp_path / "starting-reconcile")
    try:
        _seed_state(c1, STATE_STARTING, reason="synthetic_starting")
    finally:
        c1.close()
    _rewrite_persisted_state(
        c1.config, STATE_STARTING, reason="synthetic_starting",
        ownership_held=False)
    c2, g2, o2, clk2 = _new_controller(c1.config)
    try:
        status = c2.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["reason"] == "controller_restarted_during_start"
        assert status["active_regulation"] is False
        # Reconcile requires explicit confirmation and never writes.
        need_confirm = c2.reconcile_ems({})
        assert need_confirm["request_status"] == "failure"
        assert need_confirm["error_category"] == \
            "reconciliation_confirmation_required"
        reconciled = c2.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success"
        assert reconciled["physical_transmission"] is False
        assert g2.write_attempts == []
        after = c2.execution_status()
        assert after["state"] in (STATE_PAUSED, STATE_MONITORING)
        assert after["reason"] == "restart_recovery_reconciled_read_only"
    finally:
        c2.close()


def test_supervised_persisted_restart_remains_fault_no_auto_reactivation(
        tmp_path):
    from test_supervised_ems_commissioning import _supervised_controller

    controller, gateway, ownership, clock = _supervised_controller(
        tmp_path / "supervised-restart")
    try:
        assert controller.start_ems()["request_status"] == "success"
        config = controller.config
    finally:
        controller.close()
    # Simulate persisted activating/starting states under supervised mode.
    for persisted in (STATE_STARTING, STATE_ACTIVATING):
        path = Path(config.state_dir) / "execution.json"
        data = json.loads(path.read_text())
        data["state"] = persisted
        data["state_checksum"] = execution_module._state_checksum(data)
        path.write_text(json.dumps(data))
        restarted, g2, o2, clk2 = _new_controller(config)
        try:
            status = restarted.execution_status()
            assert status["state"] == STATE_FAULT
            assert status["reason"] == \
                "supervised_session_interrupted_no_automatic_reactivation"
            assert status["active_regulation"] is False
            assert restarted.execution.supervise()["state"] == STATE_FAULT
            assert restarted.execution.recover_on_start()["state"] == \
                STATE_FAULT
            assert g2.write_attempts == []
        finally:
            restarted.close()


# ---------------------------------------------------------------------------
# WP-02 EMS-06: restoration failure durability, bypass refusal, reconcile
# ---------------------------------------------------------------------------

def test_restoration_timeout_mismatch_persists_failure_and_releases_ownership(
        tmp_path, monkeypatch):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems06a")
    try:
        assert controller.start_ems()["request_status"] == "success"
        writes_before = len(gateway.write_attempts)

        def mismatch_snapshot(*, read_client=None):
            snapshot = {
                "mode": 3, "mode_raw": [3],
                "gdes_w": 0, "blo_w": 100, "bup_w": 400,
                "schedule_raw": encode_schedule(FIXED_PASSIVE),
                "timeout_s": 1, "timeout_action": 0,
                "timeout_raw": [1, 0], "operating_state": 2,
                "battery": {"soc_pct": 70, "temperature_c": 25,
                            "voltage_v": 52.0, "power_w": 0},
                "protection": {
                    "bms_protection_0_raw": 0,
                    "bms_protection_1_raw": 0,
                    "bms_alarms_raw": 0,
                    "bms_version_raw": 10033,
                    "bms_cell_temperature_c": 25,
                    "battery_voltage_v": 52.0,
                    "battery_charge_current_limit_a": 2.66,
                    "battery_configured_charge_current_limit_a": 13.33,
                },
                "fault_count": 0, "masks_valid": True,
                "observed_at": clock.wall().isoformat(),
                "block_response_received_at": {},
            }
            return snapshot, [], False

        monkeypatch.setattr(
            controller.execution, "_read_fresh_snapshot", mismatch_snapshot)
        failed = controller.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == \
            "restoration_timeout_action_mismatch"
        assert len(gateway.write_attempts) == writes_before
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["restoration_failed"] is True
        assert status["restoration_failure"]["category"] == \
            "restoration_timeout_action_mismatch"
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["active_regulation"] is False
        # Fresh readback matches current mode 3 but original is mode 0, plus
        # timeout/action mismatch is preserved fail-closed.
        mismatch = controller.reconcile_ems({"confirm": True})
        assert mismatch["request_status"] == "failure"
        assert mismatch["error_category"] == \
            "restoration_reconciliation_mismatch"
        assert mismatch["obligation_preserved"] is True
        assert mismatch["physical_transmission"] is False
        assert len(gateway.write_attempts) == writes_before
        # Start/Transfer/pause/manual cannot bypass the failure.
        for op in (controller.start_ems, controller.transfer_and_activate_ems,
                   controller.pause_ems, controller.manual_control_ems):
            blocked = op()
            assert blocked["request_status"] == "failure"
            assert blocked["error_category"] in (
                "recovery_required", "execution_state_invalid")
        assert len(gateway.write_attempts) == writes_before
        assert status["restoration_failed"] is True
    finally:
        controller.close()


def test_final_restoration_readback_failure_is_durable_and_reconcilable(
        tmp_path, monkeypatch):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems06b")
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_read = gateway.read
        mode0_reads = {"count": 0}
        fail_final = {"active": True}

        def flaky_read(address, count):
            if fail_final["active"] and address == 0x1110 and \
                    gateway.blocks[0x1110] == [0]:
                mode0_reads["count"] += 1
                # Count 1: dispatch fresh readback; count 2: step readback;
                # from count 3 onward fail every bounded read-only retry
                # attempt during final restoration verification.
                if mode0_reads["count"] >= 3:
                    return ReadOutcome(
                        False, None, "timeout",
                        "synthetic persistent final restoration readback "
                        "failure",
                        retryable_communication_error=True)
            return original_read(address, count)

        monkeypatch.setattr(gateway, "read", flaky_read)
        failed = controller.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == \
            "restoration_final_readback_failed"
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["restoration_failed"] is True
        assert status["restoration_failure"]["category"] == \
            "restoration_final_readback_failed"
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["active_regulation"] is False
        assert controller.start_ems()["request_status"] == "failure"
        assert controller.transfer_and_activate_ems()[
            "request_status"] == "failure"
        assert controller.pause_ems()["request_status"] == "failure"
        assert controller.manual_control_ems()["request_status"] == "failure"
        writes_before = len(gateway.write_attempts)
        # Confirm required; read-only evidence matches captured original.
        fail_final["active"] = False
        confirm = controller.reconcile_ems({})
        assert confirm["request_status"] == "failure"
        assert confirm["error_category"] == \
            "reconciliation_confirmation_required"
        assert confirm["matched_original"] is True
        reconciled = controller.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success", reconciled
        assert reconciled["matched_original"] is True
        assert reconciled["physical_transmission"] is False
        assert len(gateway.write_attempts) == writes_before
        final = controller.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["restoration_failed"] is False
        assert final["restoration_failure"] is None
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert final["last_restoration_verified_at"]
    finally:
        controller.close()


def test_transient_final_restoration_readback_timeout_retries_read_only(
        tmp_path, monkeypatch):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems06d")
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_read = gateway.read
        mode0_reads = {"count": 0}

        def flaky_read(address, count):
            if address == 0x1110 and gateway.blocks[0x1110] == [0]:
                mode0_reads["count"] += 1
                # One transient timeout during final verification is bounded
                # read-only retry, not a restoration failure or blind write.
                if mode0_reads["count"] == 3:
                    return ReadOutcome(
                        False, None, "timeout",
                        "synthetic single final restoration readback timeout",
                        retryable_communication_error=True)
            return original_read(address, count)

        monkeypatch.setattr(gateway, "read", flaky_read)
        result = controller.stop_and_restore_ems()
        assert result["request_status"] == "success", result
        final = controller.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["restoration_failed"] is False
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert gateway.mode() == 0
    finally:
        controller.close()


def test_restoration_exception_persists_failure_and_allows_explicit_next_step(
        tmp_path, monkeypatch):
    controller, gateway, ownership, clock = _controller(tmp_path / "ems06c")
    try:
        assert controller.start_ems()["request_status"] == "success"
        original_steps = controller.execution._restoration_steps

        def explode(*args, **kwargs):
            raise RuntimeError("synthetic restoration exception")

        monkeypatch.setattr(
            controller.execution, "_restoration_steps", explode)
        failed = controller.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "restoration_exception"
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["restoration_failed"] is True
        assert status["restoration_failure"]["category"] == \
            "restoration_exception"
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["active_regulation"] is False
        assert controller.start_ems()["request_status"] == "failure"
        assert status["actions"]["stop-restore"]["available"] is True
        assert status["actions"]["reconcile"]["available"] is True
        # Explicit fresh-preflight restoration remains reachable and clears
        # the durable failure only after verified readback.
        monkeypatch.setattr(
            controller.execution, "_restoration_steps", original_steps)
        restored = controller.stop_and_restore_ems()
        assert restored["request_status"] == "success", restored
        final = controller.execution_status()
        assert final["state"] == STATE_MONITORING
        assert final["restoration_failed"] is False
        assert final["restoration_required"] is False
        assert final["restoration_verified"] is True
        assert gateway.mode() == 0
    finally:
        controller.close()


# ---------------------------------------------------------------------------
# WP-02 EMS-07: checksummed state, corruption and persistence failures
# ---------------------------------------------------------------------------

def test_absent_state_is_clean_and_legacy_v1_is_accepted_and_migrated(tmp_path):
    # Absent fresh install is not corruption and creates no execution state.
    config = _config_for(tmp_path, "fresh")
    c, g, o, clk = _new_controller(config)
    try:
        status = c.execution_status()
        assert status["state"] == STATE_MONITORING
        assert status["execution_state_corrupt"] is False
        assert not (Path(config.state_dir) / "execution.json").exists()
    finally:
        c.close()

    # Legacy valid v1 state remains loadable and is migrated to v2 checksum.
    c1, g1, o1, clk1 = _controller(tmp_path / "legacy")
    try:
        assert c1.start_ems()["request_status"] == "success"
        path = Path(c1.config.state_dir) / "execution.json"
        data = json.loads(path.read_text())
        data["schema"] = EXECUTION_SCHEMA_V1
        data.pop("state_checksum", None)
        data["state"] = STATE_ACTIVE
        data["reason"] = "legacy_active_state"
        path.write_text(json.dumps(data))
        config_legacy = c1.config
    finally:
        # Preserve the hand-written legacy file during controller close.
        path = Path(c1.config.state_dir) / "execution.json"
        saved = path.read_text()
        c1.execution._state_corrupt = True  # prevent close overwrite
        c1.close()
        c1.execution._state_corrupt = False
        path.write_text(saved)
    c2, g2, o2, clk2 = _new_controller(config_legacy)
    try:
        status = c2.execution_status()
        assert status["execution_state_corrupt"] is False
        assert status["state"] == STATE_RECOVERING
        assert status["original_snapshot"]["present"] is True
        migrated = json.loads(path.read_text())
        assert migrated["schema"] == EXECUTION_SCHEMA_V2
        assert migrated["state_checksum"] == \
            execution_module._state_checksum(migrated)
    finally:
        c2.close()


@pytest.mark.parametrize("case_name,payload", [
    ("empty", b""),
    ("truncated", b'{"schema": "ari_sofar_ems_controller_execution_v2"'),
    ("invalid-json", b"not-json-at-all"),
    ("wrong-schema", json.dumps({
        "schema": "unsupported_schema", "device_id": "inverter_home"}).encode()),
    ("wrong-device", json.dumps({
        "schema": EXECUTION_SCHEMA_V1, "device_id": "inverter_lab"}).encode()),
    ("checksum-mismatch", json.dumps({
        "schema": EXECUTION_SCHEMA_V2, "device_id": "inverter_home",
        "state": STATE_MONITORING, "state_checksum": "0" * 64}).encode()),
])
def test_corrupt_existing_state_never_becomes_clean_default(
        tmp_path, case_name, payload):
    config = _config_for(tmp_path, f"corrupt-{case_name}")
    state_dir = Path(config.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "execution.json"
    state_path.write_bytes(payload)
    c, g, o, clk = _new_controller(config)
    try:
        status = c.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["reason"] == "execution_state_corrupt"
        assert status["active_regulation"] is False
        assert status["execution_state_corrupt"] is True
        assert status["state_corruption"]["category"]
        assert status["state_corruption"]["physical_operations_blocked"] is True
        assert status["ownership"]["held"] is False
        events = c.events(limit=100)["events"]
        corrupt_events = [
            e for e in events if e["event"] == "execution_state_corrupt"]
        assert corrupt_events
        assert corrupt_events[-1]["severity"] == "error"
        for op in (c.start_ems, c.transfer_and_activate_ems,
                   c.stop_and_restore_ems, c.pause_ems,
                   c.manual_control_ems):
            result = op()
            assert result["request_status"] == "failure"
            assert result["error_category"] in (
                "execution_state_corrupt", "recovery_required")
        assert g.write_attempts == []
        assert o.history == []
        # Original corrupt bytes are preserved (never overwritten clean).
        assert state_path.read_bytes() == payload
    finally:
        c.close()
    assert state_path.read_bytes() == payload


def test_safety_critical_persist_failure_blocks_activation_and_fails_closed(
        tmp_path, monkeypatch):
    # Fail the very first state persistence (Start request state).
    controller, gateway, ownership, clock = _controller(
        tmp_path / "persist-start")
    original_atomic = execution_module._atomic_json

    def fail_all(path, payload):
        raise OSError("synthetic disk full")

    monkeypatch.setattr(execution_module, "_atomic_json", fail_all)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "state_persistence_failed"
        assert gateway.write_attempts == []
        assert ownership.history == []
        status = controller.execution_status()
        assert status["active_regulation"] is False
        assert status["state_persistence"]["failed"] is True
        assert status["state_persistence_failed"] is True
        assert status["state_persistence"]["failure"]["error_class"] == \
            "OSError"
        events = controller.events(limit=100)["events"]
        assert any(e["event"] == "execution_state_persist_failed"
                   for e in events)
        # Recovery of persistence health is visible; ops blocked while failed.
        assert controller.start_ems()["error_category"] in (
            "state_persistence_failed", "recovery_required")
        monkeypatch.setattr(execution_module, "_atomic_json", original_atomic)
    finally:
        controller.close()

    # Pre-dispatch marker persistence failure must abort before writer call.
    c2, g2, o2, clk2 = _controller(tmp_path / "persist-marker")

    def fail_marker_only(path, payload):
        if isinstance(payload, dict) and payload.get("inflight_write"):
            raise OSError("synthetic marker persist failure")
        return original_atomic(path, payload)

    monkeypatch.setattr(execution_module, "_atomic_json", fail_marker_only)
    try:
        result = c2.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "state_persistence_failed"
        assert g2.write_attempts == []
        assert o2.holder is None
        assert c2.execution_status()["state_persistence_failed"] is True
    finally:
        monkeypatch.setattr(execution_module, "_atomic_json", original_atomic)
        c2.close()

    # Directory fsync failures propagate and are handled fail-closed.
    monkeypatch.setattr(
        execution_module, "_fsync_directory",
        lambda path: (_ for _ in ()).throw(OSError("synthetic dir fsync failed")))
    c3, g3, o3, clk3 = _controller(tmp_path / "persist-fsync")
    try:
        result = c3.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "state_persistence_failed"
        assert g3.write_attempts == []
        assert c3.execution_status()["state_persistence_failed"] is True
    finally:
        c3.close()


def test_persist_failure_during_active_supervision_fails_closed(tmp_path,
                                                                monkeypatch):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "persist-active")
    original_atomic = execution_module._atomic_json
    try:
        assert controller.start_ems()["request_status"] == "success"
        writes_before = len(gateway.write_attempts)

        def fail(path, payload):
            raise OSError("synthetic active persist failure")

        monkeypatch.setattr(execution_module, "_atomic_json", fail)
        status = controller.execution.supervise()
        assert status["state"] == STATE_FAULT
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["state_persistence_failed"] is True
        assert len(gateway.write_attempts) == writes_before
        blocked = controller.start_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] in (
            "state_persistence_failed", "recovery_required")
        assert len(gateway.write_attempts) == writes_before
    finally:
        monkeypatch.setattr(execution_module, "_atomic_json", original_atomic)
        controller.close()


def test_inflight_marker_crash_before_and_after_dispatch_recovers_unresolved(
        tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "inflight-pre")
    state_path = Path(controller.config.state_dir) / "execution.json"
    observed_marker = {}
    original_write = gateway.write_words

    def crash_before_dispatch(register_address, words, **kwargs):
        on_disk = json.loads(state_path.read_text())
        observed_marker.update(on_disk.get("inflight_write") or {})
        raise _SyntheticCrash("synthetic crash before writer dispatch")

    gateway.write_words = crash_before_dispatch
    try:
        with pytest.raises(_SyntheticCrash):
            controller.start_ems()
    finally:
        gateway.write_words = original_write
        # Prevent close cleanup from destroying the crash evidence.
        controller.execution._closed = True
        controller._closed = True
        controller.close()
    assert observed_marker["register_address"] == 0x1110
    assert observed_marker["expected_words"] == [3]
    assert observed_marker["phase"] == "pre_dispatch"
    on_disk = json.loads(state_path.read_text())
    assert on_disk["inflight_write"] is not None
    assert on_disk["state_checksum"] == \
        execution_module._state_checksum(on_disk)

    restarted, g2, o2, clk2 = _new_controller(controller.config)
    try:
        status = restarted.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["active_regulation"] is False
        assert status["unresolved_write"]["error_category"] == \
            "inflight_write_interrupted_on_restart"
        assert status["unresolved_write"]["register_address"] == 0x1110
        assert status["ownership"]["held"] is False
        assert o2.holder is None
        assert g2.write_attempts == []
        assert restarted.start_ems()["request_status"] == "failure"
        assert restarted.transfer_and_activate_ems()[
            "request_status"] == "failure"
        # Read-only reconciliation: require confirm, no write, clear state.
        require = restarted.reconcile_ems({})
        assert require["request_status"] == "failure"
        assert require["error_category"] == \
            "reconciliation_confirmation_required"
        reconciled = restarted.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success", reconciled
        assert reconciled["physical_transmission"] is False
        assert g2.write_attempts == []
        after = restarted.execution_status()
        assert after["unresolved_write"] is None
        assert after["state"] == STATE_PAUSED
    finally:
        restarted.close()

    # Crash after physical dispatch but before acknowledgement/readback: the
    # pre-dispatch marker still recovers to unresolved read-only reconcile.
    c3, g3, o3, clk3 = _controller(tmp_path / "inflight-post")
    state3 = Path(c3.config.state_dir) / "execution.json"
    orig3 = g3.write_words

    def apply_then_crash(register_address, words, **kwargs):
        g3.blocks[register_address] = list(words)
        g3.write_attempts.append((register_address, list(words)))
        assert json.loads(state3.read_text())["inflight_write"] is not None
        raise _SyntheticCrash("synthetic crash after write before ack")

    g3.write_words = apply_then_crash
    try:
        with pytest.raises(_SyntheticCrash):
            c3.start_ems()
    finally:
        g3.write_words = orig3
        c3.execution._closed = True
        c3._closed = True
        c3.close()
    restarted3, g4, o4, clk4 = _new_controller(c3.config, gateway=g3)
    try:
        status = restarted3.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["unresolved_write"]["error_category"] == \
            "inflight_write_interrupted_on_restart"
        writes_before = len(g3.write_attempts)
        reconciled = restarted3.reconcile_ems({"confirm": True})
        assert reconciled["request_status"] == "success", reconciled
        assert reconciled["observed_words"] == [3]
        assert reconciled["matched_expected"] is True
        assert reconciled["physical_transmission"] is False
        assert len(g3.write_attempts) == writes_before
        assert restarted3.execution_status()["state"] == STATE_PAUSED
    finally:
        restarted3.close()


# ---------------------------------------------------------------------------
# Phase 8.2A independent-review corrections
# ---------------------------------------------------------------------------

def test_failed_start_comm_loss_does_not_auto_activate_without_obligation(
        tmp_path):
    gateway = FakeAutonomousGateway()
    gateway.fail_read = True
    controller, gateway, ownership, clock = _controller(
        tmp_path / "failed-start-comm", gateway=gateway)
    try:
        failed = controller.start_ems()
        assert failed["request_status"] == "failure"
        status = controller.execution_status()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == "start_preflight_communication_failed"
        assert status["active_regulation"] is False
        assert status["original_snapshot"]["present"] is False
        assert status["restoration_required"] is False
        assert status["ownership"]["held"] is False
        assert ownership.holder is None

        # Recovering communication must not promote FAULT to ACTIVE requiring
        # no original snapshot; supervision returns the fault without writes.
        gateway.fail_read = False
        writes_before = len(gateway.write_attempts)
        supervised = controller.execution.supervise()
        assert supervised["state"] == STATE_FAULT
        assert supervised["active_regulation"] is False
        assert len(gateway.write_attempts) == writes_before

        # Even if communication_lost is forced without an obligation (legacy
        # corrupted/edge state), communication recovery refuses ACTIVE.
        execution = controller.execution
        execution._state["state"] = STATE_COMMUNICATION_LOST
        execution._state["reason"] = "synthetic_comm_lost_without_obligation"
        execution._state["restoration_required"] = False
        execution._original = None
        execution._persist()
        blocked = execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == "restoration_obligation_missing"
        assert blocked["active_regulation"] is False
        assert blocked["optional_operation_readiness"]["ready"] is False
        assert "restoration_obligation_missing" in \
            blocked["optional_operation_readiness"]["blockers"]
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_stop_restore_preflight_comm_failure_not_restoration_failed(tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "restore-comm")
    try:
        assert controller.start_ems()["request_status"] == "success"
        writes_before = len(gateway.write_attempts)
        gateway.fail_read = True
        failed = controller.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "restoration_preflight_blocked"
        assert "restoration_timeout_action_mismatch" not in [
            str(item) for item in failed.get("blockers", [])]
        status = controller.execution_status()
        assert status["restoration_failed"] is False
        assert status["restoration_failure"] is None
        assert status["restoration_required"] is True
        assert status["state"] != STATE_RECOVERY_REQUIRED or \
            status["restoration_failed"] is False
        assert len(gateway.write_attempts) == writes_before
        assert gateway.mode() == 3
    finally:
        controller.close()


def test_corrupt_state_explicit_recovery_preserves_evidence_and_reaches_restore(
        tmp_path):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "corrupt-recover")
    try:
        assert controller.start_ems()["request_status"] == "success"
        config = controller.config
    finally:
        controller.close()
    state_path = Path(config.state_dir) / "execution.json"
    corrupt_bytes = b'{"schema":"ari_sofar_ems_controller_execution_v2","broken":'
    state_path.write_bytes(corrupt_bytes)
    restarted, gateway2, ownership2, clock2 = _new_controller(
        config, gateway=gateway)
    writes_before = len(gateway2.write_attempts)
    try:
        before = restarted.execution_status()
        assert before["execution_state_corrupt"] is True
        assert before["state"] == STATE_RECOVERY_REQUIRED
        denied = restarted.reconcile_ems({"confirm": True})
        assert denied["request_status"] == "failure"
        assert denied["error_category"] == \
            "corruption_recovery_acknowledgement_required"
        assert state_path.read_bytes() == corrupt_bytes
        assert len(gateway2.write_attempts) == writes_before
        recovered = restarted.reconcile_ems({
            "corruption_recovery": True, "confirm": True})
        assert recovered["request_status"] == "success", recovered
        assert recovered["physical_transmission"] is False
        evidence_name = recovered["corruption_evidence_file"]
        evidence_path = Path(config.state_dir) / evidence_name
        assert evidence_path.is_file()
        assert evidence_path.read_bytes() == corrupt_bytes
        assert evidence_path.stat().st_mode & 0o077 == 0
        after = restarted.execution_status()
        assert after["execution_state_corrupt"] is False
        assert after["state"] == STATE_RECOVERY_REQUIRED
        assert after["restoration_failed"] is True
        assert after["restoration_required"] is True
        assert after["original_snapshot"]["present"] is True
        assert after["actions"]["stop-restore"]["available"] is True
        assert after["optional_operation_readiness"]["ready"] is False
        assert len(gateway2.write_attempts) == writes_before

        # Orphan original snapshot without execution state is also handled as
        # a fail-closed restoration obligation, never silently discarded or
        # overwritten.
        orphan_dir = tmp_path / "orphan"
        orphan_config = load_controller_config(
            _write_controller_config(orphan_dir))
        orphan_state_dir = Path(orphan_config.state_dir)
        orphan_state_dir.mkdir(parents=True, exist_ok=True)
        original_bytes = Path(config.state_dir, "original-snapshot.json").read_bytes()
        (orphan_state_dir / "original-snapshot.json").write_bytes(original_bytes)
        orphan_controller, orphan_gateway, orphan_ownership, orphan_clock = \
            _new_controller(orphan_config)
        try:
            orphan_status = orphan_controller.execution_status()
            assert orphan_status["state"] == STATE_RECOVERY_REQUIRED
            assert orphan_status["reason"] == \
                "orphan_original_snapshot_requires_reconciliation"
            assert orphan_status["restoration_failed"] is True
            assert orphan_status["original_snapshot"]["present"] is True
            assert orphan_status["active_regulation"] is False
            assert orphan_gateway.write_attempts == []
            assert original_bytes == Path(
                orphan_state_dir / "original-snapshot.json").read_bytes()
        finally:
            orphan_controller.close()
    finally:
        restarted.close()


def test_persist_failure_during_communication_loss_recovery_stays_fault(
        tmp_path, monkeypatch):
    controller, gateway, ownership, clock = _controller(
        tmp_path / "persist-comm")
    original_atomic = execution_module._atomic_json
    try:
        assert controller.start_ems()["request_status"] == "success"
        gateway.fail_read = True
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        gateway.fail_read = False
        writes_before = len(gateway.write_attempts)

        def fail(path, payload):
            raise OSError("synthetic communication recovery persist failure")

        monkeypatch.setattr(execution_module, "_atomic_json", fail)
        failed = controller.execution.supervise()
        assert failed["state"] == STATE_FAULT
        assert failed["active_regulation"] is False
        assert failed["state_persistence_failed"] is True
        assert failed["ownership"]["held"] is False
        assert ownership.holder is None
        assert len(gateway.write_attempts) == writes_before
        monkeypatch.setattr(execution_module, "_atomic_json", original_atomic)
        still = controller.execution.supervise()
        assert still["state"] == STATE_FAULT
        assert still["active_regulation"] is False
        assert len(gateway.write_attempts) == writes_before
        blocked = controller.start_ems()
        assert blocked["request_status"] == "failure"
        assert blocked["error_category"] == "state_persistence_failed"
    finally:
        monkeypatch.setattr(execution_module, "_atomic_json", original_atomic)
        controller.close()
