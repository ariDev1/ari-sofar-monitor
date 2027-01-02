"""Focused synthetic regressions for transient acquisition-failure resilience.

Reproduces the 2026-12-27 11:35 UTC incident where a transient serial timeout
invalidated local-acquisition capability masks, producing a short
``capability_unknown`` snapshot with a missing operating state.  The controller
must degrade recoverably without writes, never interpret missing operating
state as an inverter transition, require coherent fresh evidence from one
acquisition generation, auto-resume only on complete matching evidence, and
preserve terminal faults and ownership/restoration/write-budget safeguards.

All fixtures are in-memory or isolated temporary state; no serial port,
gateway, inverter, production configuration/database or service is touched.
"""
from __future__ import annotations

from pathlib import Path

from ari_sofar.ems_controller.client import ReadOutcome
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    REQUIRED_LOCAL_BLOCKS, REQUIRED_MASKS, STATE_ACTIVE,
    STATE_COMMUNICATION_LOST, STATE_FAULT, STATE_MANUAL_OWNERSHIP,
    STATE_RECOVERING, STATE_RECOVERY_REQUIRED, encode_schedule,
)
from ari_sofar.ems_controller.snapshot_client import SnapshotReadClient
from ari_sofar.gateway.ownership import CommandOwnershipClientError
from ari_sofar.local_acquisition.client import SnapshotClientError
from test_ems_autonomous_execution import (
    FakeAutonomousGateway, FakeOwnership, _controller,
    make_ownership_event_row,
)
from test_ems_controller import FakeClock, ReadOnlyFakeTransport
from test_ems_phase8_2a import (
    _OwnedFakeGateway, _gateway_words, _new_controller, _snapshot_config,
)

INCIDENT_DEGRADED_BLOCKS = frozenset({
    "energy_storage_mode",
    "passive_schedule",
    "passive_timeout_action",
    "operating_state",
    "fault_words_1_18",
    "fault_words_19_30",
    "bms_realtime",
    "bms_alarms",
    "bms_version",
    "battery_current_limits",
})


class _IncidentSnapshotSource:
    """Synthetic local-owner snapshot source matching the 11:35 incident."""

    def __init__(self, clock, gateway):
        self.clock = clock
        self.gateway = gateway
        self.sequence = 0
        self.fetch_count = 0
        self.degraded_blocks: set[str] = set()
        self.block_failures: dict[str, str] = {}
        self.request_read_calls: list[tuple[int, int]] = []
        self.partial_fault_mask = False
        self.on_demand_generation_offset = 0
        self.omit_on_demand_sequence = False
        self.gateway_session_id = "gateway-session-1"

    def fetch_snapshot(self) -> dict:
        self.sequence += 1
        self.fetch_count += 1
        now = self.clock.wall().isoformat()
        words = _gateway_words(self.gateway)
        blocks = {}
        for name, address, count in (
                REQUIRED_LOCAL_BLOCKS + REQUIRED_MASKS):
            raw_words = [words.get(address + offset, 0)
                         for offset in range(count)]
            degraded = name in self.degraded_blocks
            blocks[name] = {
                "name": name,
                "address": address,
                "count": count,
                "outcome": "capability_unknown" if degraded else "success",
                "fresh": not degraded,
                "raw_words": None if degraded else raw_words,
                "error": (
                    "Not requested: mask_reacquire_required" if degraded
                    else None),
                "error_category": (
                    "capability_unknown" if degraded else None),
                "request_started_at": None if degraded else now,
                "response_received_at": None if degraded else now,
                "latency_ms": None if degraded else 1.0,
                "observed_sequence": self.sequence,
                "max_age_s": 60.0,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": self.gateway_session_id,
                },
            }
            if not degraded and name in self.block_failures:
                category = self.block_failures[name]
                blocks[name].update({
                    "outcome": category,
                    "fresh": False,
                    "raw_words": None,
                    "error": f"synthetic {category}",
                    "error_category": category,
                    "request_started_at": None,
                    "response_received_at": None,
                    "latency_ms": None,
                })
            if self.partial_fault_mask and name == "fault_words_1_18":
                supported = list(range(0x0405, 0x0411))
                unsupported = list(range(0x0411, 0x0417))
                blocks[name].update({
                    "outcome": "unsupported_by_mask",
                    "fresh": False,
                    "raw_words": None,
                    "error": "Not requested: partial mask",
                    "error_category": "unsupported_by_mask",
                    "capability_status": "unsupported",
                    "capability_mask": {
                        "partial": True,
                        "supported_addresses": supported,
                        "unsupported_addresses": unsupported,
                    },
                    "supported_addresses": supported,
                    "unsupported_addresses": unsupported,
                })
        return {
            "device_id": "inverter_home",
            "sequence": self.sequence,
            "generated_at": now,
            "read_only": True,
            "gateway": {
                "gateway_session_id": self.gateway_session_id,
            },
            "physical_write_capability": False,
            "blocks": blocks,
        }

    def request_read(self, address, quantity, *, timeout_s=4.0,
                     request_id=None):
        self.request_read_calls.append((address, quantity))
        now = self.clock.wall().isoformat()
        words = _gateway_words(self.gateway)
        result = {
            "request_status": "success",
            "request_id": request_id,
            "address": address,
            "quantity": quantity,
            "raw_words": [words.get(address + offset, 0)
                          for offset in range(quantity)],
            "request_started_at": now,
            "response_received_at": now,
            "latency_ms": 1.0,
            "provenance": {
                "source": "local_acquisition",
                "device_id": "inverter_home",
                "gateway_session_id": self.gateway_session_id,
            },
        }
        if not self.omit_on_demand_sequence:
            result["snapshot_sequence"] = (
                self.sequence + self.on_demand_generation_offset)
        return result

    def close(self):
        pass


class _GenerationReadClient:
    """Return otherwise-valid blocks tagged with controllable generations."""

    def __init__(self, clock, gateway):
        self.clock = clock
        self.gateway = gateway
        self.default_generation = 1
        self.overrides: dict[int, int] = {}
        self.omit_generation = False
        self.calls: list[tuple[int, int]] = []

    def read(self, address: int, count: int) -> ReadOutcome:
        self.calls.append((address, count))
        words = _gateway_words(self.gateway)
        now = self.clock.wall().isoformat()
        generation = self.overrides.get(address, self.default_generation)
        return ReadOutcome(
            True,
            [words.get(address + offset, 0) for offset in range(count)],
            source="local_acquisition_snapshot",
            request_started_at=now,
            response_received_at=now,
            latency_ms=1.0,
            snapshot_sequence=None if self.omit_generation else generation,
            snapshot_generation=None if self.omit_generation else generation,
            provenance={"source": "local_acquisition"})

    def close(self):
        pass


class _RestartBlipSnapshotSource(_IncidentSnapshotSource):
    """Fail selected snapshot blocks with gateway_unavailable once on demand."""

    def __init__(self, clock, gateway):
        super().__init__(clock, gateway)
        self.blip_next_fetch = False

    def fetch_snapshot(self) -> dict:
        snapshot = super().fetch_snapshot()
        if self.blip_next_fetch:
            self.blip_next_fetch = False
            for name in ("fault_words_1_18", "bms_alarms"):
                snapshot["blocks"][name].update({
                    "outcome": "gateway_unavailable",
                    "fresh": False,
                    "raw_words": None,
                    "error": "Gateway unavailable during restart",
                    "error_category": "gateway_unavailable",
                    "request_started_at": None,
                    "response_received_at": None,
                    "latency_ms": None,
                })
        return snapshot


def _incident_controller(tmp_path, name: str, *,
                         source_class=_IncidentSnapshotSource):
    config = _snapshot_config(tmp_path, name)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    source = source_class(clock, gateway)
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
    started = controller.start_ems()
    assert started["request_status"] == "success", started
    clock.advance(1.0)
    baseline = controller.execution.supervise()
    assert baseline["state"] == STATE_ACTIVE, baseline
    return controller, gateway, source, ownership, clock


def _original_snapshot_bytes(tmp_path, name: str) -> bytes:
    return (tmp_path / name / "state" / "original-snapshot.json").read_bytes()


class _OutageOwnership(FakeOwnership):
    """Synthetic local ownership API with bounded transport outage support."""

    def __init__(self):
        super().__init__()
        self.unavailable = False
        self.events_unavailable = False
        self.events_invalid = False
        self.acquire_attempts = 0
        self.release_attempts = 0
        self.events_attempts = 0
        self._event_sequence = 0

    @staticmethod
    def _transport_error() -> SnapshotClientError:
        return SnapshotClientError(
            "snapshot unavailable: ConnectionRefusedError: synthetic owner "
            "restart", category="snapshot_unavailable")

    def acquire(self, owner_id: str, *, ttl_s: float, reason: str) -> dict:
        self.acquire_attempts += 1
        if self.unavailable:
            raise self._transport_error()
        return super().acquire(owner_id, ttl_s=ttl_s, reason=reason)

    def release(self, owner_id: str) -> dict:
        self.release_attempts += 1
        if self.unavailable:
            raise self._transport_error()
        return super().release(owner_id)

    def add_event(self, timestamp: str, event: str, details: dict) -> None:
        self.add_ownership_event(timestamp, event, details)
        self._event_sequence = len(self.ownership_event_rows)

    def ownership_events(self, *, limit: int = 1000,
                         after_sequence: int | None = None,
                         before_sequence: int | None = None,
                         newest_first: bool = True) -> dict:
        self.events_attempts += 1
        if self.events_unavailable:
            raise self._transport_error()
        if self.events_invalid:
            raise SnapshotClientError(
                "events response missing events",
                category="snapshot_invalid_response")
        return super().ownership_events(
            limit=limit, after_sequence=after_sequence,
            before_sequence=before_sequence, newest_first=newest_first)


def _outage_controller(tmp_path, name: str, *, gateway=None):
    ownership = _OutageOwnership()
    controller, gateway, ownership, clock = _controller(
        tmp_path / name, gateway=gateway, ownership=ownership)
    started = controller.start_ems()
    assert started["request_status"] == "success", started
    clock.advance(1.0)
    baseline = controller.execution.supervise()
    assert baseline["state"] == STATE_ACTIVE, baseline
    return controller, gateway, ownership, clock


def test_transient_gateway_restart_blip_retry_keeps_active_without_writes(
        tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    name = "gateway-restart-blip"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name, source_class=_RestartBlipSnapshotSource)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder
        fetches_before = source.fetch_count
        source.blip_next_fetch = True
        clock.advance(1.0)
        status = controller.execution.supervise()
        assert status["state"] == STATE_ACTIVE, status
        assert status["reason"] == "active_fixed_passive_verified_unchanged"
        assert status["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert status["last_preflight_blockers"] == []
        assert status["restoration_required"] is True
        assert status["unresolved_write"] is None
        assert len(gateway.write_attempts) == writes_before
        assert source.fetch_count == fetches_before + 2
        assert original_path.read_bytes() == original_bytes
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_supervision_blocked" not in events
    finally:
        controller.close()


def test_snapshot_preflight_does_not_retry_nontransient_refusal(
        tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    controller, gateway, source, _ownership, clock = _incident_controller(
        tmp_path, "snapshot-refusal")
    try:
        fetches_before = source.fetch_count
        writes_before = len(gateway.write_attempts)
        source.block_failures = {
            "fault_words_1_18": "register_not_allowed",
        }
        clock.advance(1.0)
        status = controller.execution.supervise()
        assert source.fetch_count == fetches_before + 1
        assert status["state"] == STATE_FAULT
        assert "evidence_read_failed:fault_words_1_18" in \
            status["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_transient_mask_reacquisition_degrades_and_auto_recovers_without_writes(
        tmp_path):
    name = "incident-degrade"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder
        write_count_before = controller.execution_status()["write_count_boot"]
        assert writes_before == 2

        source.degraded_blocks = set(INCIDENT_DEGRADED_BLOCKS)
        clock.advance(1.0)
        degraded = controller.execution.supervise()

        assert degraded["state"] == STATE_COMMUNICATION_LOST
        assert degraded["reason"] == "evidence_degraded"
        assert degraded["active_regulation"] is False
        assert degraded["regulation_confirmed"] is False
        assert degraded["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert degraded["restoration_required"] is True
        assert degraded["restoration_verified"] is False
        assert degraded["unresolved_write"] is None
        assert degraded["write_count_boot"] == write_count_before
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        blockers = degraded["last_preflight_blockers"]
        assert "evidence_read_failed:energy_storage_mode" in blockers
        assert "evidence_read_failed:passive_schedule" in blockers
        assert "evidence_read_failed:passive_timeout_action" in blockers
        assert "evidence_read_failed:battery_current_limits" in blockers
        assert "operating_state_missing" in blockers
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_evidence_degraded" in events
        assert "inverter_restart_or_state_transition_detected" not in events
        assert controller.execution_status()[
            "optional_operation_readiness"]["ready"] is False

        # A second degraded cycle remains recoverable and bounded (no write).
        clock.advance(1.0)
        still = controller.execution.supervise()
        assert still["state"] == STATE_COMMUNICATION_LOST
        assert still["reason"] == "evidence_degraded"
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes

        # Complete coherent matching evidence resumes automatically, no write.
        source.degraded_blocks.clear()
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert recovered["last_preflight_blockers"] == []
        assert recovered["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert recovered["write_count_boot"] == write_count_before
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert recovered["restoration_required"] is True
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_communication_recovered" in events
    finally:
        controller.close()


def test_missing_operating_state_is_not_an_inverter_transition(tmp_path):
    name = "missing-operating-state"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder
        source.degraded_blocks = {"operating_state"}
        clock.advance(1.0)
        first = controller.execution.supervise()
        assert first["state"] == STATE_COMMUNICATION_LOST
        assert first["reason"] == "evidence_degraded"
        assert first["active_regulation"] is False
        assert first["regulation_confirmed"] is False
        assert first["ownership"]["held"] is True
        assert ownership.holder == owner_before
        blockers = first["last_preflight_blockers"]
        assert "evidence_read_failed:operating_state" in blockers
        assert "operating_state_missing" in blockers
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "inverter_restart_or_state_transition_detected" not in events
        assert len(gateway.write_attempts) == writes_before

        # The communication-recovery path must also never compare missing
        # operating state (None) as a transition.
        clock.advance(1.0)
        second = controller.execution.supervise()
        assert second["state"] == STATE_COMMUNICATION_LOST
        assert second["reason"] == "evidence_degraded"
        assert second["active_regulation"] is False
        assert second["ownership"]["held"] is True
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "inverter_restart_or_state_transition_detected" not in events
        assert len(gateway.write_attempts) == writes_before

        source.degraded_blocks.clear()
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert recovered["last_preflight_blockers"] == []
        assert ownership.holder == owner_before
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_bounded_degradation_limit_latches_fault_and_releases_ownership(
        tmp_path):
    name = "degradation-limit"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        write_count_before = controller.execution_status()["write_count_boot"]
        source.degraded_blocks = set(INCIDENT_DEGRADED_BLOCKS)
        limit = controller.config.execution.communication_loss_limit
        assert limit == 3
        retry = controller.config.execution.recovery_retry_interval_s
        grace = controller.config.execution.recovery_grace_s
        elapsed = 0.0
        status = None
        for _attempt in range(10):
            clock.advance(retry)
            elapsed += retry
            status = controller.execution.supervise()
            if status["state"] == STATE_FAULT:
                break
            assert (status["communication_recovery"]["degraded_elapsed_s"]
                    < grace)
            assert status["state"] == STATE_COMMUNICATION_LOST
            assert ownership.holder is not None
        assert status is not None and status["state"] == STATE_FAULT
        assert (status["communication_recovery"]["degraded_elapsed_s"]
                >= grace)
        assert status["reason"] == "evidence_degradation_limit_exceeded"
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert status["active_regulation"] is False
        assert status["regulation_confirmed"] is False
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["unresolved_write"] is None
        assert status["write_count_boot"] == write_count_before
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_degradation_limit_exceeded" in events
        assert "inverter_restart_or_state_transition_detected" not in events

        # Terminal degradation-limit fault never auto-recovers or writes.
        source.degraded_blocks.clear()
        clock.advance(1.0)
        again = controller.execution.supervise()
        assert again["state"] == STATE_FAULT
        assert again["active_regulation"] is False
        assert again["ownership"]["held"] is False
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_preflight_rejects_evidence_mixed_across_acquisition_generations(
        tmp_path):
    name = "incoherent-generations"
    config = _snapshot_config(tmp_path, name)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    reader = _GenerationReadClient(clock, gateway)
    controller, gateway, ownership, _ = _new_controller(
        config, gateway=gateway, clock=clock, readiness_reader=reader)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder

        # All individual blocks are fresh/valid, but one block belongs to an
        # older/acquisition generation than the others: fail closed as
        # recoverable degradation, never ACTIVE and never a transition.
        reader.default_generation = 7
        reader.overrides = {0x1110: 6}
        mixed = controller.execution.supervise()
        assert mixed["state"] == STATE_COMMUNICATION_LOST
        assert mixed["reason"] == "evidence_degraded"
        assert mixed["active_regulation"] is False
        assert mixed["regulation_confirmed"] is False
        assert mixed["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert "evidence_generation_incoherent" in \
            mixed["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "inverter_restart_or_state_transition_detected" not in events

        # One coherent generation completes the auto-recovery without write.
        reader.overrides = {}
        reader.default_generation = 8
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert recovered["last_preflight_blockers"] == []
        assert ownership.holder == owner_before
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_unknown_generation_local_acquisition_evidence_fails_closed(
        tmp_path):
    name = "unknown-generations"
    config = _snapshot_config(tmp_path, name)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    reader = _GenerationReadClient(clock, gateway)
    controller, gateway, ownership, _ = _new_controller(
        config, gateway=gateway, clock=clock, readiness_reader=reader)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder
        reader.omit_generation = True
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST
        assert degraded["reason"] == "evidence_degraded"
        assert degraded["active_regulation"] is False
        assert degraded["regulation_confirmed"] is False
        assert degraded["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert "evidence_generation_incoherent" in \
            degraded["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before

        reader.omit_generation = False
        reader.default_generation = 2
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["last_preflight_blockers"] == []
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_snapshot_reader_rejects_missing_or_boolean_sequence(tmp_path):
    name = "bad-snapshot-sequence"
    config = _snapshot_config(tmp_path, name)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    source = _IncidentSnapshotSource(clock, gateway)
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    original_fetch = source.fetch_snapshot

    def bad_fetch(value):
        def fetch():
            snapshot = original_fetch()
            snapshot["sequence"] = value
            return snapshot
        return fetch

    try:
        for value in (None, True, "1"):
            source.fetch_snapshot = bad_fetch(value)
            adapter._fetched_mono = None
            outcome = adapter.read(0x1110, 1)
            assert outcome.ok is False
            assert outcome.category == "snapshot_invalid_response"
    finally:
        adapter.close()


def test_off_grid_transition_with_communication_failure_stays_recoverable(
        tmp_path):
    name = "offgrid-comm"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    try:
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder
        gateway.blocks[0x0404] = [1]
        source.block_failures = {"energy_storage_mode": "timeout"}
        clock.advance(1.0)
        transition = controller.execution.supervise()
        assert transition["state"] == STATE_RECOVERING
        assert transition["active_regulation"] is False
        assert transition["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert len(gateway.write_attempts) == writes_before
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "inverter_restart_or_state_transition_detected" in events

        # Communication failure persisting during the off-grid transition is
        # bounded recovering degradation, not terminal FAULT.
        clock.advance(1.0)
        still = controller.execution.supervise()
        assert still["state"] == STATE_RECOVERING
        assert still["reason"] in (
            "recovery_communication_lost", "recovery_preflight_blocked")
        assert still["ownership"]["held"] is True
        assert len(gateway.write_attempts) == writes_before

        # Complete evidence on-grid and matching resumes without writes.
        source.block_failures = {}
        gateway.blocks[0x0404] = [2]
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["last_preflight_blockers"] == []
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_off_grid_with_confirmed_safety_failure_is_terminal(tmp_path):
    name = "offgrid-safety"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    try:
        writes_before = len(gateway.write_attempts)
        gateway.blocks[0x0404] = [1]
        gateway.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
        clock.advance(1.0)
        faulted = controller.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "supervision_preflight_blocked"
        assert faulted["ownership"]["held"] is False
        assert ownership.holder is None
        blockers = faulted["last_preflight_blockers"]
        assert "inverter_not_on_grid_operating_state_2" in blockers
        assert "bms_protection_active" in blockers
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_comm_failure_with_terminal_blocker_faults_in_recovery_paths(
        tmp_path):
    # Communication-recovery path.
    name = "comm-recovery-terminal"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    try:
        writes_before = len(gateway.write_attempts)
        source.degraded_blocks = {"operating_state"}
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        source.degraded_blocks.clear()
        source.block_failures = {"energy_storage_mode": "timeout"}
        gateway.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
        clock.advance(1.0)
        faulted = controller.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "communication_recovery_preflight_blocked"
        assert faulted["ownership"]["held"] is False
        assert ownership.holder is None
        assert "bms_protection_active" in \
            faulted["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()

    # Controller-restart recovery path.
    name2 = "restart-recovery-terminal"
    controller2, gateway2, source2, ownership2, clock2 = _incident_controller(
        tmp_path, name2)
    config = controller2.config
    writes_before2 = len(gateway2.write_attempts)
    try:
        controller2.close()
        source2.block_failures = {"energy_storage_mode": "timeout"}
        gateway2.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
        restarted = ShadowController(
            config, client=SnapshotReadClient(
                config.snapshot, client=source2, clock=clock2.monotonic,
                wall_clock=clock2.wall),
            execution_reader=gateway2, execution_writer=gateway2,
            execution_ownership=FakeOwnership(),
            execution_transaction_reader=gateway2,
            clock=clock2.monotonic, wall_clock=clock2.wall)
        try:
            clock2.advance(1.0)
            faulted2 = restarted.execution.supervise()
            assert faulted2["state"] == STATE_FAULT
            assert faulted2["reason"] == "recovery_preflight_blocked"
            assert faulted2["ownership"]["held"] is False
            assert "bms_protection_active" in \
                faulted2["last_preflight_blockers"]
            assert len(gateway2.write_attempts) == writes_before2
        finally:
            restarted.close()
    finally:
        try:
            controller2.close()
        except Exception:
            pass


def test_configured_current_limit_classification_checks_value_validity(
        tmp_path):
    controller, _gateway, _source, _ownership, _clock = _incident_controller(
        tmp_path, "configured-current-limit")
    try:
        execution = controller.execution
        blockers = ["battery_current_limit_missing_or_stale"]
        assert execution._is_transient_evidence_degradation({
            "protection": {
                "battery_configured_charge_current_limit_a": 5.0,
                "battery_charge_current_limit_a": None,
            }}, blockers) is True
        assert execution._is_transient_evidence_degradation({
            "protection": {
                "battery_configured_charge_current_limit_a": 5.0,
                "battery_charge_current_limit_a": 0.0,
            }}, blockers) is False
        assert execution._is_transient_evidence_degradation({
            "protection": {
                "battery_configured_charge_current_limit_a": 0.0,
                "battery_charge_current_limit_a": 2.66,
            }}, blockers) is False
    finally:
        controller.close()


def test_snapshot_reader_stable_session_pins_one_generation(tmp_path):
    name = "stable-session"
    config = _snapshot_config(tmp_path, name)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    source = _IncidentSnapshotSource(clock, gateway)
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        first = adapter.read(0x1110, 1)
        assert first.ok is True
        generation = first.snapshot_generation
        assert generation == source.sequence
        with adapter.stable_snapshot():
            clock.advance(10.0)
            source.sequence += 100
            pinned_a = adapter.read(0x1110, 1)
            pinned_b = adapter.read(0x1187, 6)
            assert pinned_a.ok is True and pinned_b.ok is True
            assert pinned_a.snapshot_generation == generation
            assert pinned_b.snapshot_generation == generation
        clock.advance(10.0)
        next_generation = adapter.read(0x1110, 1)
        assert next_generation.ok is True
        assert next_generation.snapshot_generation != generation
    finally:
        adapter.close()


def test_partial_on_demand_later_generation_accepted_but_older_or_missing_rejected(
        tmp_path):
    name = "on-demand-generation"
    config = _snapshot_config(tmp_path, name)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    # ARI-like partial fault-word mask: 0x0405/12 supported, 0x0411..0x0416
    # absent.  Preflight must use the supported on-demand run only.
    gateway.blocks[0x0400] = [16383, 65473, 1409, 65535]
    source = _IncidentSnapshotSource(clock, gateway)
    source.partial_fault_mask = True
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
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        clock.advance(1.0)
        baseline = controller.execution.supervise()
        assert baseline["state"] == STATE_ACTIVE, baseline
        assert (0x0405, 12) in source.request_read_calls
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder

        # A partial-mask on-demand read legitimately completes in the local
        # owner's next acquisition cycle while the snapshot session stays
        # pinned: this is fresh explicit evidence, not incoherence.
        source.on_demand_generation_offset = 1
        clock.advance(1.0)
        later = controller.execution.supervise()
        assert later["state"] == STATE_ACTIVE, later
        assert later["active_regulation"] is True
        assert later["regulation_confirmed"] is True
        assert later["last_preflight_blockers"] == []
        assert len(gateway.write_attempts) == writes_before

        # An older/reordered on-demand generation than the pinned snapshot is
        # genuinely inconsistent and must fail closed as degradation.
        source.on_demand_generation_offset = -1
        clock.advance(1.0)
        older = controller.execution.supervise()
        assert older["state"] == STATE_COMMUNICATION_LOST
        assert older["reason"] == "evidence_degraded"
        assert older["active_regulation"] is False
        assert older["regulation_confirmed"] is False
        assert older["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert "evidence_generation_incoherent" in \
            older["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "inverter_restart_or_state_transition_detected" not in events

        source.on_demand_generation_offset = 0
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert recovered["last_preflight_blockers"] == []
        assert len(gateway.write_attempts) == writes_before

        # A successful on-demand response without any generation identifier
        # must not be aliased to the pinned snapshot generation.
        source.omit_on_demand_sequence = True
        clock.advance(1.0)
        missing_generation = controller.execution.supervise()
        assert missing_generation["state"] == STATE_COMMUNICATION_LOST
        assert missing_generation["reason"] == "evidence_degraded"
        assert "evidence_generation_incoherent" in \
            missing_generation["last_preflight_blockers"]
        assert missing_generation["ownership"]["held"] is True
        assert missing_generation["active_regulation"] is False
        assert len(gateway.write_attempts) == writes_before

        source.omit_on_demand_sequence = False
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()



def test_ari_partial_fault_mask_readiness_with_realistic_owner_timing(
        tmp_path):
    """Reproduce ARI 0x0405/18 partial-mask on-demand timing with both
    components: the on-demand read legitimately completes in the local
    owner's next acquisition cycle while the controller's snapshot session is
    pinned."""
    import threading
    import time
    from test_shared_acquisition import FakeReadTransport, _owner

    owner_dir = tmp_path / "owner"
    owner_dir.mkdir()
    transport = FakeReadTransport()
    transport.diagnostics = lambda: {
        "last_gateway_session_id": "gateway-session-ari"}
    # Actual ARI firmware mask: fault_words_1_18 supports 0x0405..0x0410 (12
    # words) and leaves 0x0411..0x0416 unsupported.
    transport.words[0x0400] = 16383
    transport.words[0x0401] = 65473
    transport.words[0x0402] = 1409
    transport.words[0x0403] = 65535
    owner, clock = _owner(
        owner_dir, transport,
        poll_interval_s=1.0, cycle_budget_s=0.90,
        max_control_blocks_per_cycle=3,
        state_interval_s=3.0, dc_bus_interval_s=3.0,
        mode_interval_s=5.0, battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0,
        mask_refresh_s=300.0, snapshot_max_age_s=3.0,
        pcu_enabled=False)
    for _ in range(15):
        clock.advance(1.0)
        owner.run_cycle()
    snapshot = owner.snapshot()
    mask = snapshot["blocks"]["realtime_sysinfo_mask"]["raw_words"]
    assert mask == [16383, 65473, 1409, 65535]
    partial = snapshot["blocks"]["fault_words_1_18"]
    assert partial["outcome"] == "unsupported_by_mask"
    assert partial["supported_addresses"] == list(range(0x0405, 0x0411))
    assert partial["unsupported_addresses"] == list(range(0x0411, 0x0417))

    class TimedOwnerSnapshotClient:
        def __init__(self):
            self.calls = []

        def fetch_snapshot(self):
            return owner.snapshot()

        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            holder = {}

            def worker():
                holder["result"] = owner.request_read(
                    address, quantity, timeout_s=timeout_s,
                    request_id=request_id)

            worker_thread = threading.Thread(target=worker, daemon=True)
            worker_thread.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not owner._pending:
                time.sleep(0.001)
            assert owner._pending, "on-demand read did not queue"
            before_sequence = owner.sequence
            # A real scheduled 1 s owner cycle runs while the controller waits
            # for on-demand slack; the read then completes in the next cycle.
            clock.advance(1.0)
            owner.run_cycle()
            after_sequence = owner.sequence
            assert after_sequence == before_sequence + 1
            assert owner.process_pending_read(
                deadline_mono=clock.monotonic() + 10.0) is True
            worker_thread.join(2.0)
            assert not worker_thread.is_alive()
            result = holder["result"]
            self.calls.append({
                "address": address, "quantity": quantity,
                "snapshot_sequence_before": before_sequence,
                "owner_sequence_after": after_sequence,
                "result_snapshot_sequence": result.get("snapshot_sequence"),
            })
            return result

        def close(self):
            pass

    name = "ari-12-18-timing"
    config = _snapshot_config(tmp_path, name)
    source = TimedOwnerSnapshotClient()
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    gateway = FakeAutonomousGateway()
    gateway.blocks.update({
        0x1110: [3], 0x1184: [0, 0], 0x1187: [0, 0, 0, 100, 0, 400],
        0x0404: [2], 0x0604: [4000, 26, 10, 7, 70, 99],
        0x900E: [70, 4000, 0, 25, 70, 99, 0, 0],
        0x9016: [0, 0], 0x900B: [10033], 0x0644: [266, 1333],
    })
    ownership = FakeOwnership()
    controller = ShadowController(
        config, client=adapter,
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=ownership,
        execution_transaction_reader=gateway,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        readiness = controller.execution.status()["start_readiness"]
        assert source.calls, "partial fault block did not use on-demand fallback"
        first = source.calls[0]
        assert (first["address"], first["quantity"]) == (0x0405, 12)
        assert first["result_snapshot_sequence"] == \
            first["owner_sequence_after"] > first["snapshot_sequence_before"]
        assert readiness["ready"] is True, readiness
        assert readiness["blockers"] == []

        # Normal change-only start of the matching profile must also pass the
        # real partial-mask preflight and perform zero physical writes.
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        assert started["physical_transmission"] is False
        assert controller.execution_status()["state"] == STATE_ACTIVE
        assert controller.execution_status()["active_regulation"] is True
        assert len(gateway.write_attempts) == 0
        assert len(source.calls) >= 2
    finally:
        controller.close()
        owner.close()


def test_genuine_safety_and_configuration_failures_remain_terminal_faults(
        tmp_path):
    # Confirmed BMS protection failure must latch terminal FAULT, not
    # recoverable degradation, and release ownership without writes.
    name = "bms-safety"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        gateway.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
        clock.advance(1.0)
        faulted = controller.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "supervision_preflight_blocked"
        assert faulted["active_regulation"] is False
        assert faulted["regulation_confirmed"] is False
        assert faulted["ownership"]["held"] is False
        assert ownership.holder is None
        assert "bms_protection_active" in \
            faulted["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert faulted["restoration_required"] is True
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_supervision_blocked" in events
        assert "autonomous_evidence_degraded" not in events
    finally:
        controller.close()

    # Confirmed timeout/action configuration mismatch also stays terminal.
    name2 = "timeout-config"
    controller2, gateway2, source2, ownership2, clock2 = _incident_controller(
        tmp_path, name2)
    try:
        writes_before = len(gateway2.write_attempts)
        gateway2.blocks[0x1184] = [1, 0]
        clock2.advance(1.0)
        faulted = controller2.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "supervision_preflight_blocked"
        assert faulted["active_regulation"] is False
        assert faulted["ownership"]["held"] is False
        assert ownership2.holder is None
        assert "timeout_action_precondition" in \
            faulted["last_preflight_blockers"]
        assert len(gateway2.write_attempts) == writes_before
    finally:
        controller2.close()

    # A confirmed zero dynamic charge-current limit is a genuine safety
    # protection condition, not "missing" evidence; it must fail closed
    # immediately instead of entering recoverable degradation.
    name3 = "zero-current-limit"
    controller3, gateway3, source3, ownership3, clock3 = _incident_controller(
        tmp_path, name3)
    try:
        writes_before = len(gateway3.write_attempts)
        gateway3.blocks[0x0644] = [0, 1333]
        clock3.advance(1.0)
        faulted = controller3.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "supervision_preflight_blocked"
        assert faulted["active_regulation"] is False
        assert faulted["ownership"]["held"] is False
        assert ownership3.holder is None
        assert "battery_current_limit_missing_or_stale" in \
            faulted["last_preflight_blockers"]
        assert len(gateway3.write_attempts) == writes_before
    finally:
        controller3.close()

    # Snapshot permission/configuration refusal is not transient evidence.
    name4 = "permission-refusal"
    controller4, gateway4, source4, ownership4, clock4 = _incident_controller(
        tmp_path, name4)
    try:
        writes_before = len(gateway4.write_attempts)
        source4.block_failures = {"energy_storage_mode": "permission_error"}
        clock4.advance(1.0)
        faulted = controller4.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "supervision_preflight_blocked"
        assert faulted["active_regulation"] is False
        assert faulted["ownership"]["held"] is False
        assert ownership4.holder is None
        assert "evidence_read_failed:energy_storage_mode" in \
            faulted["last_preflight_blockers"]
        assert len(gateway4.write_attempts) == writes_before
    finally:
        controller4.close()


def test_mixed_generation_blocks_restoration_failure_and_reconciliation(
        tmp_path):
    # Stop & Restore must not classify incoherent evidence as a durable
    # timeout/action restoration failure.
    config = _snapshot_config(tmp_path, "mixed-stop-restore")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    reader = _GenerationReadClient(clock, gateway)
    controller, gateway, ownership, _ = _new_controller(
        config, gateway=gateway, clock=clock, readiness_reader=reader)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        original_path = tmp_path / "mixed-stop-restore" / "state" / \
            "original-snapshot.json"
        original_bytes = original_path.read_bytes()
        gateway.blocks[0x1184] = [1, 0]
        reader.default_generation = 7
        reader.overrides = {0x1110: 6}
        failed = controller.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "restoration_preflight_blocked"
        status = controller.execution_status()
        assert status["restoration_failed"] is False
        assert status["restoration_failure"] is None
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()

    # Read-only reconciliation must not clear a restoration failure obligation
    # from mixed-generation evidence even when all field values match.
    config2 = _snapshot_config(tmp_path, "mixed-reconcile")
    clock2 = FakeClock()
    gateway2 = FakeAutonomousGateway()
    gateway2.blocks[0x1110] = [3]
    gateway2.blocks[0x1187] = encode_schedule(
        {"gdes_w": 0, "blo_w": 100, "bup_w": 400})
    reader2 = _GenerationReadClient(clock2, gateway2)
    controller2, gateway2, ownership2, _ = _new_controller(
        config2, gateway=gateway2, clock=clock2, readiness_reader=reader2)
    try:
        started = controller2.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway2.write_attempts)
        execution = controller2.execution
        execution._state["state"] = STATE_RECOVERY_REQUIRED
        execution._state["restoration_failed"] = True
        execution._state["restoration_failure"] = {
            "category": "synthetic_restoration_failure",
            "message": "synthetic",
            "recorded_at": "2026-12-27T00:00:00+00:00",
            "no_automatic_retry": True,
        }
        execution._state["last_preflight_blockers"] = [
            "restoration_failed"]
        assert execution._persist() is True
        reader2.default_generation = 7
        reader2.overrides = {0x1110: 6}
        failed = controller2.reconcile_ems({"confirm": True})
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == "reconciliation_read_failed"
        status = controller2.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["restoration_failed"] is True
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert len(gateway2.write_attempts) == writes_before
    finally:
        controller2.close()


def test_communication_error_does_not_mask_confirmed_safety_or_config_fault(
        tmp_path):
    name = "comm-plus-safety"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    try:
        writes_before = len(gateway.write_attempts)
        gateway.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
        source.block_failures = {"energy_storage_mode": "timeout"}
        clock.advance(1.0)
        faulted = controller.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "supervision_preflight_blocked"
        assert faulted["active_regulation"] is False
        assert faulted["ownership"]["held"] is False
        assert ownership.holder is None
        blockers = faulted["last_preflight_blockers"]
        assert "communication_unavailable:energy_storage_mode" in blockers
        assert "bms_protection_active" in blockers
        assert len(gateway.write_attempts) == writes_before
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_supervision_blocked" in events
        assert "autonomous_evidence_degraded" not in events
    finally:
        controller.close()


def test_explicit_capability_and_contract_errors_remain_terminal(tmp_path):
    for case, category in (
            ("unsupported-mask", "unsupported_by_mask"),
            ("missing-block", "snapshot_block_missing")):
        name = f"terminal-{case}"
        controller, gateway, source, ownership, clock = _incident_controller(
            tmp_path, name)
        try:
            writes_before = len(gateway.write_attempts)
            source.block_failures = {
                "energy_storage_mode": category,
            }
            clock.advance(1.0)
            faulted = controller.execution.supervise()
            assert faulted["state"] == STATE_FAULT, (case, faulted)
            assert faulted["reason"] == "supervision_preflight_blocked"
            assert faulted["active_regulation"] is False
            assert faulted["ownership"]["held"] is False
            assert ownership.holder is None
            assert "evidence_read_failed:energy_storage_mode" in \
                faulted["last_preflight_blockers"]
            assert len(gateway.write_attempts) == writes_before
        finally:
            controller.close()


def test_mask_block_reacquisition_degrades_and_recovers(tmp_path):
    name = "mask-block-degraded"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    try:
        writes_before = len(gateway.write_attempts)
        owner_before = ownership.holder
        source.degraded_blocks = set(
            name for name, _address, _count in REQUIRED_MASKS)
        clock.advance(1.0)
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST
        assert degraded["reason"] == "evidence_degraded"
        assert degraded["active_regulation"] is False
        assert degraded["regulation_confirmed"] is False
        assert degraded["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert any(item.startswith("mask_unavailable:")
                   for item in degraded["last_preflight_blockers"])
        assert len(gateway.write_attempts) == writes_before

        source.degraded_blocks.clear()
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert recovered["last_preflight_blockers"] == []
        assert ownership.holder == owner_before
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


def test_multi_run_failure_categories_keep_terminal_precedence(tmp_path):
    controller, _gateway, _source, _ownership, _clock = _incident_controller(
        tmp_path, "multi-run-categories")
    try:
        execution = controller.execution
        snapshot = {
            "read_failure_categories": {
                "fault_words_1_18": [
                    "capability_unknown", "snapshot_invalid_response"]},
            "fault_coverage": {
                "mask_evidence": {"supported_fault_words": 24},
                "supported_fault_word_count": 24,
                "read_supported_fault_word_count": 0,
            },
            "protection": {},
        }
        assert execution._is_transient_evidence_degradation(
            snapshot, ["evidence_read_failed:fault_words_1_18"]) is False
        snapshot["read_failure_categories"]["fault_words_1_18"] = [
            "capability_unknown"]
        assert execution._is_transient_evidence_degradation(
            snapshot, ["evidence_read_failed:fault_words_1_18"]) is True
    finally:
        controller.close()


def test_recovery_state_degradation_exhaustion_latches_terminal_fault(
        tmp_path):
    name = "recovery-limit"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    config = controller.config
    writes_before = len(gateway.write_attempts)
    write_count_before = controller.execution_status()["write_count_boot"]
    try:
        controller.close()
        source.degraded_blocks = set(INCIDENT_DEGRADED_BLOCKS)
        ownership2 = FakeOwnership()
        restarted = ShadowController(
            config, client=SnapshotReadClient(
                config.snapshot, client=source, clock=clock.monotonic,
                wall_clock=clock.wall),
            execution_reader=gateway, execution_writer=gateway,
            execution_ownership=ownership2,
            execution_transaction_reader=gateway,
            clock=clock.monotonic, wall_clock=clock.wall)
        try:
            limit = restarted.config.execution.communication_loss_limit
            retry = restarted.config.execution.recovery_retry_interval_s
            grace = restarted.config.execution.recovery_grace_s
            elapsed = 0.0
            status = None
            for _attempt in range(10):
                clock.advance(retry)
                elapsed += retry
                status = restarted.execution.supervise()
                if status["state"] == STATE_FAULT:
                    break
                assert (status["communication_recovery"]
                        ["degraded_elapsed_s"] < grace)
                assert status["state"] == STATE_RECOVERING
                assert status["reason"] == "recovery_evidence_degraded"
                assert status["ownership"]["held"] is True
                assert ownership2.holder is not None
            assert status is not None and status["state"] == STATE_FAULT
            assert (status["communication_recovery"]["degraded_elapsed_s"]
                    >= grace)
            assert status["reason"] == "recovery_evidence_limit_exceeded"
            assert status["ownership"]["held"] is False
            assert ownership2.holder is None
            assert status["active_regulation"] is False
            assert status["regulation_confirmed"] is False
            assert status["write_count_boot"] == write_count_before
            assert len(gateway.write_attempts) == writes_before
            assert original_path.read_bytes() == original_bytes
            assert status["restoration_required"] is True

            source.degraded_blocks.clear()
            clock.advance(1.0)
            again = restarted.execution.supervise()
            assert again["state"] == STATE_FAULT
            assert len(gateway.write_attempts) == writes_before
        finally:
            restarted.close()
    finally:
        try:
            controller.close()
        except Exception:
            pass


def test_restart_recovery_transient_evidence_degrades_then_auto_recovers_no_write(
        tmp_path):
    name = "restart-degraded"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    config = controller.config
    writes_before = len(gateway.write_attempts)
    write_count_before = controller.execution_status()["write_count_boot"]
    try:
        controller.close()
        source.degraded_blocks = set(INCIDENT_DEGRADED_BLOCKS)
        ownership2 = FakeOwnership()
        restarted = ShadowController(
            config, client=SnapshotReadClient(
                config.snapshot, client=source, clock=clock.monotonic,
                wall_clock=clock.wall),
            execution_reader=gateway, execution_writer=gateway,
            execution_ownership=ownership2,
            execution_transaction_reader=gateway,
            clock=clock.monotonic, wall_clock=clock.wall)
        try:
            assert restarted.execution_status()["state"] == STATE_RECOVERING
            clock.advance(1.0)
            degraded = restarted.execution.supervise()
            assert degraded["state"] == STATE_RECOVERING
            assert degraded["reason"] == "recovery_evidence_degraded"
            assert degraded["active_regulation"] is False
            assert degraded["regulation_confirmed"] is False
            assert degraded["ownership"]["held"] is True
            assert ownership2.holder is not None
            assert degraded["write_count_boot"] == write_count_before
            assert len(gateway.write_attempts) == writes_before
            assert original_path.read_bytes() == original_bytes
            assert degraded["restoration_required"] is True

            source.degraded_blocks.clear()
            clock.advance(1.0)
            recovered = restarted.execution.supervise()
            assert recovered["state"] == STATE_ACTIVE
            assert recovered["active_regulation"] is True
            assert recovered["regulation_confirmed"] is True
            assert recovered["last_preflight_blockers"] == []
            assert recovered["ownership"]["held"] is True
            assert ownership2.holder is not None
            assert recovered["write_count_boot"] == write_count_before
            assert len(gateway.write_attempts) == writes_before
            assert original_path.read_bytes() == original_bytes
            assert recovered["restoration_required"] is True
        finally:
            restarted.close()
    finally:
        try:
            controller.close()
        except Exception:
            pass


def test_short_owner_api_outage_uses_bounded_degradation_and_recovers_no_write(
        tmp_path):
    name = "owner-api-outage"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        write_count_before = controller.execution_status()["write_count_boot"]
        owner_before = ownership.holder
        assert owner_before is not None

        ownership.unavailable = True
        clock.advance(1.0)
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST
        assert degraded["reason"] == "ownership_renewal_unavailable"
        assert degraded["active_regulation"] is False
        assert degraded["regulation_confirmed"] is False
        assert degraded["ownership"]["held"] is True
        assert ownership.holder == owner_before
        assert "snapshot_unavailable" in degraded["last_preflight_blockers"]
        assert degraded["optional_operation_readiness"]["ready"] is False
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_communication_lost" in events
        assert "autonomous_ownership_renewal_failed" not in events

        # A second consecutive outage tick reaches the communication-recovery
        # ownership renewal path and must remain bounded, not latch FAULT.
        clock.advance(1.0)
        still = controller.execution.supervise()
        assert still["state"] == STATE_COMMUNICATION_LOST
        assert still["reason"] == "ownership_renewal_unavailable"
        assert still["active_regulation"] is False
        assert still["ownership"]["held"] is True
        assert "snapshot_unavailable" in still["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes

        ownership.unavailable = False
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["reason"] == "communication_recovered_verified_unchanged"
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert recovered["last_preflight_blockers"] == []
        assert recovered["ownership"]["held"] is True
        assert ownership.holder == recovered["ownership"]["owner_id"]
        assert recovered["write_count_boot"] == write_count_before
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert recovered["restoration_required"] is True
        assert recovered["restoration_verified"] is False
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_communication_recovered" in events
        assert recovered["supervision"]["last_ownership_renewal_at"]
    finally:
        controller.close()


def test_owner_restart_transient_history_and_lease_failures_stay_bounded(
        tmp_path):
    name = "owner-restart-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        ownership.events_unavailable = True
        clock.advance(1.0)
        first = controller.execution.supervise()
        assert first["state"] == STATE_COMMUNICATION_LOST
        assert first["reason"] == "ownership_renewal_unavailable"
        assert len(gateway.write_attempts) == writes_before

        # During the restart the owner event-history API is also temporarily
        # unavailable; history uncertainty remains blocked but recoverable.
        clock.advance(1.0)
        second = controller.execution.supervise()
        assert second["state"] == STATE_COMMUNICATION_LOST
        assert second["reason"] == "ownership_history_unavailable"
        assert second["active_regulation"] is False
        assert second["regulation_confirmed"] is False
        assert second["ownership"]["held"] is True
        assert "snapshot_unavailable" in second["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes

        ownership.unavailable = False
        ownership.events_unavailable = False
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert ownership.events_attempts >= 2
    finally:
        controller.close()


def test_prolonged_owner_outage_exhausts_limit_latches_terminal_fault(
        tmp_path):
    name = "owner-outage-limit"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        write_count_before = controller.execution_status()["write_count_boot"]
        limit = controller.config.execution.communication_loss_limit
        assert limit == 3
        ownership.unavailable = True
        retry = controller.config.execution.recovery_retry_interval_s
        grace = controller.config.execution.recovery_grace_s
        elapsed = 0.0
        status = None
        for _attempt in range(10):
            clock.advance(retry)
            elapsed += retry
            status = controller.execution.supervise()
            if status["state"] == STATE_FAULT:
                break
            assert (status["communication_recovery"]["degraded_elapsed_s"]
                    < grace)
            assert status["state"] == STATE_COMMUNICATION_LOST
            assert status["active_regulation"] is False
        assert status is not None and status["state"] == STATE_FAULT
        assert (status["communication_recovery"]["degraded_elapsed_s"]
                >= grace)
        assert status["reason"] == "communication_lost_limit_exceeded"
        assert status["active_regulation"] is False
        assert status["regulation_confirmed"] is False
        assert ownership.acquire_attempts >= limit
        assert ownership.release_attempts >= 1
        assert status["write_count_boot"] == write_count_before
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        assert status["unresolved_write"] is None
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_degradation_limit_exceeded" in events

        # Terminal fault does not auto-recover when the owner returns.
        ownership.unavailable = False
        clock.advance(1.0)
        still = controller.execution.supervise()
        assert still["state"] == STATE_FAULT
        assert still["active_regulation"] is False
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
    finally:
        controller.close()


def test_manual_takeover_history_during_outage_blocks_automatic_recovery(
        tmp_path):
    name = "manual-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST

        clock.advance(1.0)
        timestamp = clock.wall().isoformat()
        ownership.add_event(timestamp, "ownership_acquired_for_control", {
            "mode": "manual_control",
            "owner_id": "viewer-manual-control:synthetic-session",
            "reason": "manual takeover during outage",
        })
        ownership.add_event(timestamp, "ownership_released_for_control", {
            "mode": "manual_control",
            "owner_id": "viewer-manual-control:synthetic-session",
        })
        ownership.unavailable = False
        clock.advance(1.0)
        yielded = controller.execution.supervise()
        assert yielded["state"] == STATE_MANUAL_OWNERSHIP
        assert yielded["reason"] == (
            "ownership_conflict_or_manual_takeover_during_communication_loss")
        assert yielded["active_regulation"] is False
        assert yielded["regulation_confirmed"] is False
        assert yielded["ownership"]["held"] is False
        assert "ownership_conflict_history" in \
            yielded["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert yielded["restoration_required"] is True
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_yielded_to_manual_ownership" in events
        assert "autonomous_communication_recovered" not in events
    finally:
        controller.close()

    # Malformed/indeterminate ownership history fails closed blocked.
    name2 = "manual-history-uncertain"
    controller2, gateway2, ownership2, clock2 = _outage_controller(
        tmp_path, name2)
    original_path2 = tmp_path / name2 / "state" / "original-snapshot.json"
    original_bytes2 = original_path2.read_bytes()
    try:
        writes_before2 = len(gateway2.write_attempts)
        ownership2.unavailable = True
        clock2.advance(1.0)
        assert controller2.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership2.unavailable = False
        ownership2.events_invalid = True
        clock2.advance(1.0)
        blocked = controller2.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == (
            "communication_recovery_ownership_history_uncertain")
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "snapshot_invalid_response" in \
            blocked["last_preflight_blockers"]
        assert len(gateway2.write_attempts) == writes_before2
        assert original_path2.read_bytes() == original_bytes2
        assert blocked["restoration_required"] is True
    finally:
        controller2.close()


def test_lease_loss_during_outage_requires_verified_ownership_before_active(
        tmp_path):
    name = "local-lease-loss"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.holder = None
        ownership.mode = None
        ownership.unavailable = False
        clock.advance(31.0)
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
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
        assert blocked["restoration_verified"] is False
    finally:
        controller.close()

    # Gateway command lease loss is authority loss, never auto-ACTIVE.
    gateway2 = _OwnedFakeGateway()
    ownership2 = _OutageOwnership()
    controller2, gateway2, ownership2, clock2 = _controller(
        tmp_path / "gateway-lease-loss", gateway=gateway2,
        ownership=ownership2)
    original_path2 = tmp_path / "gateway-lease-loss" / "state" / \
        "original-snapshot.json"
    try:
        assert controller2.start_ems()["request_status"] == "success"
        original_bytes2 = original_path2.read_bytes()
        clock2.advance(1.0)
        assert controller2.execution.supervise()["state"] == STATE_ACTIVE
        writes_before2 = len(gateway2.write_attempts)
        ownership2.unavailable = True
        clock2.advance(1.0)
        assert controller2.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership2.unavailable = False
        gateway2.gateway_renew_returns_missing = True
        clock2.advance(1.0)
        failed = controller2.execution.supervise()
        assert failed["state"] == STATE_FAULT
        assert failed["reason"] == "gateway_command_ownership_missing"
        assert failed["active_regulation"] is False
        assert failed["ownership"]["held"] is False
        assert "gateway_command_ownership_missing" in \
            failed["last_preflight_blockers"]
        assert len(gateway2.write_attempts) == writes_before2
        assert original_path2.read_bytes() == original_bytes2
        assert failed["restoration_required"] is True
    finally:
        controller2.close()


def test_missing_original_gateway_lease_blocks_automatic_recovery(
        tmp_path):
    name = "missing-gateway-lease"
    gateway = _OwnedFakeGateway()
    controller, gateway, ownership, clock = _outage_controller(
        tmp_path, name, gateway=gateway)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        # The local owner history/journal is intact and local lease continuity
        # still matches, but the original gateway command lease is gone.
        gateway.gateway_lease = None
        clock.advance(1.0)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["regulation_confirmed"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_continuity_missing" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
        assert blocked["restoration_verified"] is False
    finally:
        controller.close()


def test_comm_failure_counter_resets_only_on_final_recovery_active(
        tmp_path):
    name = "recovery-counter-final-verify"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        limit = controller.config.execution.communication_loss_limit
        assert limit == 3
        retry = controller.config.execution.recovery_retry_interval_s
        grace = controller.config.execution.recovery_grace_s
        ownership.unavailable = True
        clock.advance(retry)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False

        original_events = ownership.ownership_events
        calls = {"count": 0}

        def fail_final_history(**kwargs):
            calls["count"] += 1
            if calls["count"] % 2 == 0:
                raise SnapshotClientError(
                    "snapshot unavailable: synthetic final history failure",
                    category="snapshot_unavailable")
            return original_events(**kwargs)

        ownership.ownership_events = fail_final_history
        elapsed = 0.0
        exhausted = None
        for _attempt in range(10):
            clock.advance(retry)
            elapsed += retry
            still_degraded = controller.execution.supervise()
            if still_degraded["state"] == STATE_FAULT:
                exhausted = still_degraded
                break
            assert (still_degraded["communication_recovery"]
                    ["degraded_elapsed_s"] < grace)
            assert still_degraded["state"] == STATE_COMMUNICATION_LOST
            assert still_degraded["active_regulation"] is False
            assert len(gateway.write_attempts) == writes_before
        assert exhausted is not None
        assert (exhausted["communication_recovery"]["degraded_elapsed_s"]
                >= grace)
        assert exhausted["state"] == STATE_FAULT
        assert exhausted["reason"] == "communication_lost_limit_exceeded"
        assert exhausted["active_regulation"] is False
        assert exhausted["ownership"]["held"] is False
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert exhausted["restoration_required"] is True
        assert exhausted["restoration_verified"] is False
    finally:
        controller.close()


def test_empty_ownership_history_blocks_automatic_recovery(tmp_path):
    name = "empty-ownership-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        write_count_before = controller.execution_status()["write_count_boot"]
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        ownership.ownership_history_empty = True
        clock.advance(1.0)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["regulation_confirmed"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_history_empty" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["write_count_boot"] == write_count_before
        assert blocked["restoration_required"] is True
        assert blocked["restoration_verified"] is False
    finally:
        controller.close()


def test_incomplete_ownership_history_blocks_automatic_recovery(tmp_path):
    name = "incomplete-ownership-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        # Valid hash-chained row entirely within the supervision interval, but
        # retained history ends before covering the last verified supervision.
        clock.advance(1.0)
        ownership.ownership_event_rows = [
            make_ownership_event_row(
                5, clock.wall().isoformat(), "local_acquisition_started", {},
                prev_hash="0" * 64),
        ]
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_history_incomplete" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
    finally:
        controller.close()


def test_discontinuous_ownership_history_blocks_automatic_recovery(
        tmp_path):
    name = "discontinuous-ownership-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        clock.advance(1.0)
        anchor = dict(ownership.ownership_history_anchor)
        # Missing sequence 2 between the anchor and a newer valid row.
        newer = make_ownership_event_row(
            3, clock.wall().isoformat(), "local_acquisition_started", {},
            prev_hash=anchor["hash"])
        ownership.ownership_event_rows = [anchor, newer]
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_history_discontinuous" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
    finally:
        controller.close()


def test_corrupted_ownership_history_blocks_automatic_recovery(tmp_path):
    name = "corrupted-ownership-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        corrupted = dict(ownership.ownership_history_anchor)
        corrupted["details"] = {"source": "tampered_without_rehash"}
        ownership.ownership_event_rows = [corrupted]
        clock.advance(1.0)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_history_corrupted" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
    finally:
        controller.close()


def test_unverifiable_ownership_history_response_blocks_recovery(
        tmp_path):
    name = "unverifiable-ownership-history"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        ownership.ownership_events = lambda **_kwargs: {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "read_only": True,
            "count": 1,
            "events": [],
        }
        clock.advance(1.0)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_history_invalid_response" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
    finally:
        controller.close()


def test_ownership_history_covers_interval_since_last_verified_supervision(
        tmp_path):
    name = "history-since-verified-supervision"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        last_verified = controller.execution_status()[
            "last_successful_supervision_at"]
        assert last_verified
        # Manual takeover and release between the last verified supervision
        # and the first detected communication failure.
        clock.advance(0.5)
        event_time = clock.wall().isoformat()
        ownership.add_ownership_event(
            event_time, "ownership_acquired_for_control", {
                "mode": "manual_control",
                "owner_id": "viewer-manual-control:between-supervision",
            })
        ownership.add_ownership_event(
            event_time, "ownership_released_for_control", {
                "mode": "manual_control",
                "owner_id": "viewer-manual-control:between-supervision",
            })
        clock.advance(0.5)
        ownership.unavailable = True
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST
        assert controller.execution_status()[
            "last_successful_supervision_at"] == last_verified
        ownership.unavailable = False
        clock.advance(1.0)
        yielded = controller.execution.supervise()
        assert yielded["state"] == STATE_MANUAL_OWNERSHIP
        assert yielded["reason"] == (
            "ownership_conflict_or_manual_takeover_during_communication_loss")
        assert yielded["active_regulation"] is False
        assert yielded["ownership"]["held"] is False
        assert "ownership_conflict_history" in \
            yielded["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert yielded["restoration_required"] is True
    finally:
        controller.close()


def test_authoritative_local_lease_discontinuity_blocks_recovery(tmp_path):
    name = "local-lease-continuity-discontinuity"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        # History itself is clear/non-empty, but authoritative local ownership
        # status shows a different active lease identity than the last verified
        # supervision anchor.
        ownership.lease_id = "replaced-local-lease-id"
        clock.advance(1.0)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_continuity_discontinuous" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
        assert blocked["restoration_verified"] is False
    finally:
        controller.close()


def test_authoritative_gateway_lease_discontinuity_blocks_recovery(tmp_path):
    class _StatusGateway(_OwnedFakeGateway):
        def __init__(self):
            super().__init__()
            self.status_lease_id = None

        def status(self) -> dict:
            lease = dict(self.gateway_lease or {})
            if self.status_lease_id is not None and lease:
                lease["lease_id"] = self.status_lease_id
            return {"ownership": {
                "ownership_enforced": True,
                "active_leases": [lease] if lease else [],
            }}

    name = "gateway-lease-continuity-discontinuity"
    gateway = _StatusGateway()
    controller, gateway, ownership, clock = _outage_controller(
        tmp_path, name, gateway=gateway)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        ownership.unavailable = False
        gateway.status_lease_id = "gw-lease-replaced"
        clock.advance(1.0)
        blocked = controller.execution.supervise()
        assert blocked["state"] == STATE_FAULT
        assert blocked["reason"] == \
            "communication_recovery_ownership_history_uncertain"
        assert blocked["active_regulation"] is False
        assert blocked["ownership"]["held"] is False
        assert "ownership_continuity_discontinuous" in \
            blocked["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert blocked["restoration_required"] is True
    finally:
        controller.close()


def test_gateway_ownership_transient_transport_outage_degrades_bounded(
        tmp_path):
    class _OutageGateway(_OwnedFakeGateway):
        def __init__(self):
            super().__init__()
            self.renew_outage = False

        def renew_command_ownership(self, owner_id: str, *, ttl_s: float,
                                    reason: str | None = None) -> dict:
            if self.renew_outage:
                raise CommandOwnershipClientError(
                    "Command ownership network timeout: synthetic",
                    category="network_timeout", outcome_unknown=True)
            return super().renew_command_ownership(
                owner_id, ttl_s=ttl_s, reason=reason)

    name = "gateway-transport-outage"
    gateway = _OutageGateway()
    controller, gateway, ownership, clock = _outage_controller(
        tmp_path, name, gateway=gateway)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        gateway.renew_outage = True
        clock.advance(1.0)
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST
        assert degraded["reason"] == "ownership_renewal_unavailable"
        assert degraded["active_regulation"] is False
        assert "network_timeout" in degraded["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before

        clock.advance(1.0)
        still = controller.execution.supervise()
        assert still["state"] == STATE_COMMUNICATION_LOST
        assert still["reason"] == "ownership_renewal_unavailable"
        assert still["active_regulation"] is False
        assert len(gateway.write_attempts) == writes_before

        gateway.renew_outage = False
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert recovered["active_regulation"] is True
        assert recovered["regulation_confirmed"] is True
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert recovered["restoration_required"] is True
    finally:
        controller.close()


def test_external_configuration_change_during_outage_yields_without_overwrite(
        tmp_path):
    name = "config-change-during-outage"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        gateway.set_schedule(-10, 90, 350)
        ownership.unavailable = False
        clock.advance(1.0)
        yielded = controller.execution.supervise()
        assert yielded["state"] == STATE_MANUAL_OWNERSHIP
        assert yielded["reason"] == "external_operator_change_detected"
        assert yielded["active_regulation"] is False
        assert yielded["ownership"]["held"] is False
        assert ownership.holder is None
        assert gateway.schedule() == {
            "gdes_w": -10, "blo_w": 90, "bup_w": 350}
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert yielded["restoration_required"] is True
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "external_operator_change_detected" in events
        assert "autonomous_communication_recovered" not in events
    finally:
        controller.close()


def test_invalid_authorization_during_owner_outage_blocks_recovery_no_write(
        tmp_path):
    name = "authorization-change-during-outage"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        auth_path = Path(controller.config.execution.authorization_file)
        auth_path.chmod(0o644)
        ownership.unavailable = False
        clock.advance(1.0)
        bounded = controller.execution.supervise()
        assert bounded["state"] == STATE_FAULT
        assert bounded["reason"] == "authorization_invalid"
        assert bounded["active_regulation"] is False
        assert bounded["regulation_confirmed"] is False
        assert bounded["ownership"]["held"] is False
        assert ownership.holder is None
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert bounded["restoration_required"] is True
        assert bounded["restoration_verified"] is False
    finally:
        controller.close()


def test_confirmed_protection_fault_during_outage_recovery_is_terminal(
        tmp_path):
    name = "protection-fault-during-outage"
    controller, gateway, ownership, clock = _outage_controller(tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        ownership.unavailable = True
        clock.advance(1.0)
        assert controller.execution.supervise()["state"] == \
            STATE_COMMUNICATION_LOST
        gateway.blocks[0x900E] = [70, 4000, 0, 70, 70, 99, 1, 0]
        ownership.unavailable = False
        clock.advance(1.0)
        faulted = controller.execution.supervise()
        assert faulted["state"] == STATE_FAULT
        assert faulted["reason"] == "communication_recovery_preflight_blocked"
        assert faulted["active_regulation"] is False
        assert faulted["regulation_confirmed"] is False
        assert faulted["ownership"]["held"] is False
        assert ownership.holder is None
        assert "bms_protection_active" in \
            faulted["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert faulted["restoration_required"] is True
        assert faulted["restoration_verified"] is False
    finally:
        controller.close()


def test_temporary_protection_staleness_20_to_30s_auto_recovers_no_write(
        tmp_path):
    """A realistic 20-30 s protection-evidence interruption must not fault."""
    for hold_s in (20.0, 30.0):
        name = f"temporary-stale-{int(hold_s)}"
        controller, gateway, source, ownership, clock = _incident_controller(
            tmp_path, name)
        original_path = tmp_path / name / "state" / "original-snapshot.json"
        original_bytes = original_path.read_bytes()
        try:
            writes_before = len(gateway.write_attempts)
            write_count_before = \
                controller.execution_status()["write_count_boot"]
            retry = controller.config.execution.recovery_retry_interval_s
            source.degraded_blocks = {"bms_alarms"}
            clock.advance(1.0)
            degraded = controller.execution.supervise()
            assert degraded["state"] == STATE_COMMUNICATION_LOST
            assert degraded["active_regulation"] is False
            assert degraded["regulation_confirmed"] is False
            assert degraded["write_count_boot"] == write_count_before
            assert degraded["ownership"]["held"] is True
            assert ownership.holder is not None
            holder = ownership.holder
            elapsed = 0.0
            history_before = len(ownership.history)
            while elapsed < hold_s:
                step = min(retry, hold_s - elapsed)
                clock.advance(step)
                elapsed += step
                status = controller.execution.supervise()
                assert status["state"] == STATE_COMMUNICATION_LOST, status
                assert status["active_regulation"] is False
                assert status["ownership"]["held"] is True
                assert ownership.holder == holder
                assert len(gateway.write_attempts) == writes_before
                assert original_path.read_bytes() == original_bytes
            assert len(ownership.history) > history_before
            assert any(item[0] == "acquire" for item in
                       ownership.history[-4:])
            source.degraded_blocks.clear()
            clock.advance(1.0)
            recovered = controller.execution.supervise()
            assert recovered["state"] == STATE_ACTIVE, recovered
            assert recovered["reason"] == \
                "communication_recovered_verified_unchanged"
            assert recovered["active_regulation"] is True
            assert recovered["regulation_confirmed"] is True
            assert recovered["ownership"]["held"] is True
            assert ownership.holder == holder
            assert recovered["write_count_boot"] == write_count_before
            assert len(gateway.write_attempts) == writes_before
            assert original_path.read_bytes() == original_bytes
            assert recovered["restoration_required"] is True
            assert recovered["restoration_verified"] is False
            events = [event["event"] for event in controller.events(
                limit=200)["events"]]
            assert "autonomous_communication_recovered" in events
            assert "autonomous_degradation_limit_exceeded" not in events
        finally:
            controller.close()


def test_sustained_protection_staleness_faults_bounded_safe_state(tmp_path):
    name = "sustained-stale"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    original_path = tmp_path / name / "state" / "original-snapshot.json"
    original_bytes = original_path.read_bytes()
    try:
        writes_before = len(gateway.write_attempts)
        source.degraded_blocks = {"bms_alarms"}
        retry = controller.config.execution.recovery_retry_interval_s
        grace = controller.config.execution.recovery_grace_s
        clock.advance(1.0)
        status = controller.execution.supervise()
        assert status["state"] == STATE_COMMUNICATION_LOST
        for _attempt in range(12):
            if status["state"] == STATE_FAULT:
                break
            clock.advance(retry)
            status = controller.execution.supervise()
        assert status["state"] == STATE_FAULT
        assert status["reason"] == "evidence_degradation_limit_exceeded"
        elapsed = status["communication_recovery"]["degraded_elapsed_s"]
        assert elapsed >= grace
        assert elapsed <= grace + retry
        assert status["active_regulation"] is False
        assert status["regulation_confirmed"] is False
        assert status["ownership"]["held"] is False
        assert ownership.holder is None
        assert len(gateway.write_attempts) == writes_before
        assert original_path.read_bytes() == original_bytes
        assert status["restoration_required"] is True
        assert status["restoration_verified"] is False
        events = [event["event"] for event in controller.events(
            limit=200)["events"]]
        assert "autonomous_degradation_limit_exceeded" in events
    finally:
        controller.close()


def test_degraded_supervision_interval_decoupled_from_shadow_backoff(
        tmp_path):
    name = "loop-decoupling"
    controller, gateway, source, ownership, clock = _incident_controller(
        tmp_path, name)
    try:
        retry = controller.config.execution.recovery_retry_interval_s
        source.degraded_blocks = {"bms_alarms"}
        clock.advance(1.0)
        degraded = controller.execution.supervise()
        assert degraded["state"] == STATE_COMMUNICATION_LOST
        # Simulate unrelated shadow polling failures producing short backoff.
        controller.consecutive_comm_failures = 3
        assert controller.next_poll_interval() == 5.0
        assert controller.next_loop_interval() == retry
        source.degraded_blocks.clear()
        clock.advance(1.0)
        recovered = controller.execution.supervise()
        assert recovered["state"] == STATE_ACTIVE
        assert controller.next_loop_interval() == min(
            controller.config.execution.verify_interval_s,
            max(1.0, controller.config.execution.ownership_ttl_s / 3.0))
    finally:
        controller.close()
