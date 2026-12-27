"""Phase 8.5A focused timestamp-integrity regressions for EMS reads.

All snapshots, on-demand responses and controller clocks are synthetic
in-memory fixtures. No serial port, gateway, inverter, production config,
database or service is touched.
"""
from __future__ import annotations

from datetime import timedelta
import copy

import pytest

from ari_sofar.ems_controller.client import ReadOutcome
from ari_sofar.ems_controller.controller import ShadowController
from ari_sofar.ems_controller.execution import (
    STATE_ACTIVE, STATE_COMMUNICATION_LOST, STATE_FAULT,
    STATE_RECOVERY_REQUIRED, REQUIRED_LOCAL_BLOCKS, REQUIRED_MASKS,
)
from ari_sofar.ems_controller.snapshot_client import (
    LocalAcquisitionReadClient, SnapshotReadClient,
)
from ari_sofar.ems_controller.timestamp_integrity import (
    outcome_timestamp_check,
)
from test_ems_autonomous_execution import FakeAutonomousGateway, FakeOwnership
from test_ems_controller import FakeClock
from test_ems_phase8_2a import (
    _StaticSnapshotClient, _gateway_words, _new_controller, _snapshot_config,
)


class _MutableSnapshotSource:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.fetch_count = 0
        self.request_calls = []
        self.request_response = None

    def fetch_snapshot(self):
        self.fetch_count += 1
        return self.snapshot

    def request_read(self, address, quantity, *, timeout_s=4.0,
                     request_id=None):
        self.request_calls.append((address, quantity))
        if callable(self.request_response):
            result = self.request_response(address, quantity)
        else:
            result = copy.deepcopy(self.request_response)
        if isinstance(result, dict):
            result.setdefault("request_id", request_id)
            result.setdefault("address", address)
            result.setdefault("quantity", quantity)
        return result

    def close(self):
        pass


_MISSING = object()


def _snapshot(clock, *, response_at=_MISSING, request_at=_MISSING,
              max_age_s=60.0, generated_at=_MISSING):
    now = clock.wall()
    return {
        "device_id": "inverter_home", "sequence": 1,
        "generated_at": (now.isoformat() if generated_at is _MISSING
                         else generated_at),
        "read_only": True, "physical_write_capability": False,
        "blocks": {
            "energy_storage_mode": {
                "name": "energy_storage_mode", "address": 0x1110,
                "count": 1, "outcome": "success", "fresh": True,
                "raw_words": [3],
                "request_started_at": (now.isoformat()
                                       if request_at is _MISSING
                                       else request_at),
                "response_received_at": (now.isoformat()
                                         if response_at is _MISSING
                                         else response_at),
                "latency_ms": 1.0, "observed_sequence": 1,
                "max_age_s": max_age_s,
                "provenance": {"source": "local_acquisition"},
            },
        },
    }


def _partial_snapshot(clock):
    now = clock.wall().isoformat()
    supported = list(range(0x0405, 0x0411))
    unsupported = list(range(0x0411, 0x0417))
    return {
        "device_id": "inverter_home", "sequence": 10,
        "generated_at": now, "read_only": True,
        "gateway": {"gateway_session_id": "gateway-session-1"},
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
                    "partial": True, "supported_addresses": supported,
                    "unsupported_addresses": unsupported,
                },
                "supported_addresses": supported,
                "unsupported_addresses": unsupported,
                "max_age_s": 12.5, "observed_sequence": 10,
                "provenance": {
                    "source": "local_acquisition",
                    "device_id": "inverter_home",
                    "gateway_session_id": "gateway-session-1",
                },
            },
        },
    }


def _on_demand_result(clock, quantity, *, response_at=_MISSING,
                      request_at=_MISSING, raw=None):
    now = clock.wall()
    return {
        "request_status": "success",
        "raw_words": list(raw) if raw is not None else [0] * quantity,
        "request_started_at": (now.isoformat()
                               if request_at is _MISSING else request_at),
        "response_received_at": (now.isoformat()
                                 if response_at is _MISSING else response_at),
        "latency_ms": 1.0, "snapshot_sequence": 1,
        "provenance": {
            "source": "local_acquisition",
            "device_id": "inverter_home",
            "gateway_session_id": "gateway-session-1",
        },
    }


def _bad_timestamp_cases(clock, *, stale_seconds=120.0):
    now = clock.wall()
    return [
        ("missing", None, "snapshot_invalid_response"),
        ("empty", "", "snapshot_invalid_response"),
        ("malformed", "not-a-timestamp", "snapshot_invalid_response"),
        ("naive", "2026-12-24T12:00:00", "snapshot_invalid_response"),
        ("future", (now + timedelta(seconds=5)).isoformat(),
         "snapshot_invalid_response"),
        ("stale", (now - timedelta(seconds=stale_seconds)).isoformat(),
         "snapshot_stale"),
    ]


@pytest.mark.parametrize("case,timestamp,category", [
    ("missing", None, "snapshot_invalid_response"),
    ("empty", "", "snapshot_invalid_response"),
    ("malformed", "not-a-timestamp", "snapshot_invalid_response"),
    ("naive", "2026-12-24T12:00:00", "snapshot_invalid_response"),
    ("future", "future", "snapshot_invalid_response"),
    ("stale", "stale", "snapshot_stale"),
])
def test_snapshot_reader_rejects_invalid_response_timestamps(
        tmp_path, case, timestamp, category):
    config = _snapshot_config(tmp_path / case, f"ts-{case}")
    clock = FakeClock()
    now = clock.wall()
    if timestamp == "future":
        timestamp = (now + timedelta(seconds=5)).isoformat()
    elif timestamp == "stale":
        timestamp = (now - timedelta(seconds=61)).isoformat()
    source = _MutableSnapshotSource(
        _snapshot(clock, response_at=timestamp))
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    outcome = adapter.read(0x1110, 1)
    assert outcome.ok is False
    assert outcome.raw_words is None
    assert outcome.category == category
    assert "response_received_at" in (outcome.message or "")


@pytest.mark.parametrize("mutation", [
    "missing_generated_at", "malformed_generated_at",
    "naive_generated_at", "future_generated_at",
])
def test_snapshot_reader_rejects_invalid_snapshot_generated_at(
        tmp_path, mutation):
    config = _snapshot_config(tmp_path / mutation, mutation)
    clock = FakeClock()
    snapshot = _snapshot(clock)
    if mutation == "missing_generated_at":
        snapshot.pop("generated_at")
    elif mutation == "malformed_generated_at":
        snapshot["generated_at"] = "bad"
    elif mutation == "naive_generated_at":
        snapshot["generated_at"] = "2026-12-24T12:00:00"
    else:
        snapshot["generated_at"] = (
            clock.wall() + timedelta(seconds=5)).isoformat()
    source = _MutableSnapshotSource(snapshot)
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    outcome = adapter.read(0x1110, 1)
    assert outcome.ok is False
    assert outcome.raw_words is None
    assert outcome.category == "snapshot_invalid_response"
    assert outcome.retryable_communication_error is False


def test_snapshot_reader_rejects_missing_max_age_and_bad_request_time(
        tmp_path):
    config = _snapshot_config(tmp_path, "request-time")
    clock = FakeClock()
    snapshot = _snapshot(clock, max_age_s=None)
    source = _MutableSnapshotSource(snapshot)
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    missing_max_age = adapter.read(0x1110, 1)
    assert missing_max_age.ok is False
    assert missing_max_age.category == "snapshot_invalid_response"

    for value in (
        "malformed",
        "",
        "2026-12-24T12:00:00",
        (clock.wall() + timedelta(seconds=1)).isoformat(),
        (clock.wall() + timedelta(seconds=2)).isoformat(),
    ):
        snapshot = _snapshot(clock)
        if value in (
                (clock.wall() + timedelta(seconds=1)).isoformat(),
                (clock.wall() + timedelta(seconds=2)).isoformat()):
            snapshot["blocks"]["energy_storage_mode"]["response_received_at"] = (
                clock.wall().isoformat())
        snapshot["blocks"]["energy_storage_mode"]["request_started_at"] = value
        adapter = SnapshotReadClient(
            config.snapshot, client=_MutableSnapshotSource(snapshot),
            clock=clock.monotonic, wall_clock=clock.wall)
        outcome = adapter.read(0x1110, 1)
        assert outcome.ok is False
        assert outcome.category == "snapshot_invalid_response"

    # A valid timezone-qualified Z timestamp remains accepted.
    snapshot = _snapshot(
        clock,
        response_at=clock.wall().isoformat().replace("+00:00", "Z"))
    adapter = SnapshotReadClient(
        config.snapshot, client=_MutableSnapshotSource(snapshot),
        clock=clock.monotonic, wall_clock=clock.wall)
    accepted = adapter.read(0x1110, 1)
    assert accepted.ok is True
    assert accepted.raw_words == [3]
    assert accepted.age_s == pytest.approx(0.0)


def test_snapshot_reader_rejects_stale_or_inconsistent_generated_at(tmp_path):
    config = _snapshot_config(tmp_path, "generated-stale")
    clock = FakeClock()
    now = clock.wall()
    # Old snapshot metadata with a fresh block response is inconsistent.
    snapshot = _snapshot(clock)
    snapshot["generated_at"] = (now - timedelta(minutes=5)).isoformat()
    adapter = SnapshotReadClient(
        config.snapshot, client=_MutableSnapshotSource(snapshot),
        clock=clock.monotonic, wall_clock=clock.wall)
    outcome = adapter.read(0x1110, 1)
    assert outcome.ok is False
    assert outcome.category == "snapshot_invalid_response"
    assert "generated_at" in (outcome.message or "")


@pytest.mark.parametrize("case", [
    "missing", "malformed", "naive", "future", "stale",
])
def test_partial_mask_on_demand_fallback_rejects_invalid_timestamps(
        tmp_path, case):
    config = _snapshot_config(tmp_path / case, f"partial-{case}")
    clock = FakeClock()
    now = clock.wall()
    values = {
        "missing": None,
        "malformed": "bad",
        "naive": "2026-12-24T12:00:00",
        "future": (now + timedelta(seconds=5)).isoformat(),
        "stale": (now - timedelta(seconds=13)).isoformat(),
    }
    source = _MutableSnapshotSource(_partial_snapshot(clock))
    source.request_response = _on_demand_result(
        clock, 12, response_at=values[case])
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    outcome = adapter.read(0x0405, 12)
    assert outcome.ok is False
    assert outcome.raw_words is None
    assert outcome.category == (
        "snapshot_stale" if case == "stale" else "invalid_response")
    assert source.request_calls == [(0x0405, 12)]
    # Unsupported ranges remain refused before any on-demand request.
    before = list(source.request_calls)
    refused = adapter.read(0x0405, 18)
    assert refused.ok is False
    assert source.request_calls == before

    # Valid partial fallback still succeeds with timestamp/age surfaced.
    source.request_response = _on_demand_result(clock, 12)
    accepted = adapter.read(0x0405, 12)
    assert accepted.ok is True
    assert accepted.raw_words == [0] * 12
    assert accepted.response_received_at == now.isoformat()
    assert accepted.age_s == pytest.approx(0.0)


def test_partial_fallback_rejects_missing_block_max_age(tmp_path):
    config = _snapshot_config(tmp_path, "partial-no-age")
    clock = FakeClock()
    snapshot = _partial_snapshot(clock)
    snapshot["blocks"]["fault_words_1_18"].pop("max_age_s")
    source = _MutableSnapshotSource(snapshot)
    source.request_response = _on_demand_result(clock, 12)
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    outcome = adapter.read(0x0405, 12)
    assert outcome.ok is False
    assert outcome.raw_words is None
    assert outcome.category == "invalid_response"
    assert "max_age_s" in (outcome.message or "")


@pytest.mark.parametrize("case", [
    "missing", "malformed", "naive", "future", "stale",
])
def test_local_acquisition_on_demand_read_rejects_invalid_timestamps(
        tmp_path, case):
    config = _snapshot_config(tmp_path / case, f"ondemand-{case}")
    clock = FakeClock()
    now = clock.wall()
    values = {
        "missing": None,
        "malformed": "bad",
        "naive": "2026-12-24T12:00:00",
        "future": (now + timedelta(seconds=5)).isoformat(),
        "stale": (now - timedelta(seconds=16)).isoformat(),
    }
    class Proxy:
        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            result = _on_demand_result(
                clock, quantity, response_at=values[case])
            result.update({
                "request_id": request_id,
                "address": address,
                "quantity": quantity,
            })
            return result

        def close(self):
            pass

    adapter = LocalAcquisitionReadClient(
        config.snapshot, client=Proxy(), clock=clock.monotonic,
        wall_clock=clock.wall)
    outcome = adapter.read(0x1110, 1)
    assert outcome.ok is False
    assert outcome.raw_words is None
    assert outcome.category == (
        "snapshot_stale" if case == "stale" else "invalid_response")


def test_local_acquisition_on_demand_read_accepts_valid_and_rejects_bad_request_time(
        tmp_path):
    config = _snapshot_config(tmp_path, "ondemand-valid")
    clock = FakeClock()
    class Proxy:
        result = _on_demand_result(clock, 1, raw=[3])
        def request_read(self, address, quantity, *, timeout_s=4.0,
                         request_id=None):
            result = copy.deepcopy(self.result)
            result.update({
                "request_id": request_id,
                "address": address,
                "quantity": quantity,
            })
            return result
        def close(self):
            pass
    proxy = Proxy()
    adapter = LocalAcquisitionReadClient(
        config.snapshot, client=proxy, clock=clock.monotonic,
        wall_clock=clock.wall, max_age_s=5.0)
    assert adapter.read(0x1110, 1).ok is True
    proxy.result = _on_demand_result(
        clock, 1, raw=[3],
        response_at=(clock.wall() - timedelta(seconds=6)).isoformat())
    stale = adapter.read(0x1110, 1)
    assert stale.ok is False and stale.category == "snapshot_stale"
    proxy.result = _on_demand_result(
        clock, 1, raw=[3], request_at="malformed")
    malformed = adapter.read(0x1110, 1)
    assert malformed.ok is False and malformed.category == "invalid_response"


def test_legacy_outcome_age_fallback_rejects_invalid_max_age(tmp_path):
    config = _snapshot_config(tmp_path, "legacy-max-age")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    controller, _, _, _ = _new_controller(
        config, gateway=gateway, clock=clock,
        readiness_reader=_BadTimestampReadClient(
            clock, gateway, mode="valid"))
    try:
        class LegacyOutcome:
            source = None
            response_received_at = None
            request_started_at = None
            age_s = 5.0
        check = outcome_timestamp_check(
            LegacyOutcome(), now=clock.wall(), max_age_s=None,
            label="legacy response_received_at",
            invalid_category="invalid_response", require_timestamp=False)
        assert check is not None and check.ok is False
        assert check.category == "invalid_response"
        assert "max_age_s" in (check.message or "")
    finally:
        controller.close()


class _BadTimestampReadClient:
    """Read client returning otherwise-valid words with invalid timestamps."""

    def __init__(self, clock, gateway, *, mode="missing",
                 partial_fault_only=False):
        self.clock = clock
        self.gateway = gateway
        self.mode = mode
        self.partial_fault_only = partial_fault_only
        self.calls = []

    def _timestamp(self):
        now = self.clock.wall()
        if self.mode == "missing":
            return None
        if self.mode == "malformed":
            return "not-a-time"
        if self.mode == "naive":
            return "2026-12-24T12:00:00"
        if self.mode == "future":
            return (now + timedelta(seconds=5)).isoformat()
        if self.mode == "stale":
            return (now - timedelta(seconds=120)).isoformat()
        return now.isoformat()

    def read(self, address, count):
        self.calls.append((address, count))
        if self.partial_fault_only and not (
                address == 0x0405 and count == 12):
            ts = self.clock.wall().isoformat()
        else:
            ts = self._timestamp()
        block_words = self.gateway.blocks.get(address)
        if isinstance(block_words, list):
            words = list(block_words[:count])
            words.extend([0] * (count - len(words)))
        else:
            words = [self.gateway.blocks.get(address + offset, 0)
                     for offset in range(count)]
        source = ("local_acquisition_on_demand"
                  if address == 0x0405 and count == 12 and
                  self.partial_fault_only else
                  "local_acquisition_snapshot")
        return ReadOutcome(
            True, words, source=source,
            request_started_at=ts,
            response_received_at=ts,
            latency_ms=1.0, snapshot_sequence=1,
            snapshot_generation=1,
            provenance={"source": "local_acquisition"})

    def close(self):
        pass


@pytest.mark.parametrize("mode,blocker_prefix", [
    ("missing", "invalid_evidence"),
    ("malformed", "invalid_evidence"),
    ("naive", "invalid_evidence"),
    ("future", "invalid_evidence"),
    ("stale", "stale_evidence"),
])
def test_execution_preflight_fails_closed_on_invalid_snapshot_timestamp(
        tmp_path, mode, blocker_prefix):
    config = _snapshot_config(tmp_path / mode, f"preflight-{mode}")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    ownership = FakeOwnership()
    reader = _BadTimestampReadClient(clock, gateway, mode=mode)
    controller, _, _, _ = _new_controller(
        config, gateway=gateway, ownership=ownership, clock=clock,
        readiness_reader=reader)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] in (
            "preflight_blocked", "command_transaction_preflight_blocked")
        status = controller.execution_status()
        blockers = status.get("last_preflight_blockers") or []
        assert any(item.startswith(f"{blocker_prefix}:") for item in blockers)
        assert gateway.write_attempts == []
        assert gateway.writes == []
        assert ownership.holder is None
        assert status["active_regulation"] is False
    finally:
        controller.close()


@pytest.mark.parametrize("mode,blocker_prefix", [
    ("missing", "invalid_evidence"),
    ("future", "invalid_evidence"),
    ("stale", "stale_evidence"),
])
def test_execution_partial_mask_fallback_fails_closed_on_invalid_timestamp(
        tmp_path, mode, blocker_prefix):
    config = _snapshot_config(tmp_path / mode, f"partial-exec-{mode}")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    gateway.blocks[0x0400] = [16383, 65473, 1409, 65535]
    reader = _BadTimestampReadClient(
        clock, gateway, mode=mode, partial_fault_only=True)
    controller, _, _, _ = _new_controller(
        config, gateway=gateway, clock=clock, readiness_reader=reader)
    try:
        snapshot, blockers, _comm = \
            controller.execution._read_fresh_snapshot(read_client=reader)
        assert any(item.startswith(f"{blocker_prefix}:fault_words_1_18")
                   for item in blockers)
        assert "fault_word_coverage_incomplete" in blockers
        assert "fault_words_1_18" not in \
            (snapshot.get("raw_blocks") or {})
        assert (0x0405, 12) in reader.calls
        assert gateway.write_attempts == []
    finally:
        controller.close()


def test_execution_accepts_aged_valid_mask_within_mask_max_age(tmp_path):
    from dataclasses import replace
    config = replace(
        _snapshot_config(tmp_path, "aged-mask"),
        freshness_max_age_s=15.0, mask_max_age_s=360.0)
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    base = _BadTimestampReadClient(clock, gateway, mode="valid")

    class AgedMaskReader:
        def read(self, address, count):
            if address in (0x0400, 0x0640, 0x9000, 0x1100, 0x1180):
                outcome = base.read(address, count)
                stamp = (
                    clock.wall() - timedelta(seconds=60)).isoformat()
                return ReadOutcome(
                    True, outcome.raw_words,
                    source="local_acquisition_snapshot",
                    request_started_at=stamp, response_received_at=stamp,
                    age_s=60.0, snapshot_sequence=1,
                    snapshot_generation=1,
                    provenance={"source": "local_acquisition"})
            return base.read(address, count)

        def close(self):
            pass

    controller, _, _, _ = _new_controller(
        config, gateway=gateway, clock=clock,
        readiness_reader=AgedMaskReader())
    try:
        snapshot, blockers, comm_failure = \
            controller.execution._read_fresh_snapshot(
                read_client=AgedMaskReader())
        assert comm_failure is False
        assert not any("realtime_sysinfo_mask" in item for item in blockers)
        assert not any("mask_unavailable" in item for item in blockers)
        assert snapshot["fault_coverage"]["mask_evidence"] is not None
    finally:
        controller.close()


def test_execution_fresh_readback_rejects_invalid_timestamp_fail_closed(
        tmp_path):
    config = _snapshot_config(tmp_path, "bad-readback")
    clock = FakeClock()

    class InvalidReadbackGateway(FakeAutonomousGateway):
        def read(self, address, count):
            outcome = super().read(address, count)
            if self.write_attempts and address == 0x1110:
                return ReadOutcome(
                    True, outcome.raw_words,
                    source="local_acquisition_on_demand",
                    request_started_at=None, response_received_at=None)
            return outcome

    gateway = InvalidReadbackGateway()
    valid_preflight = _BadTimestampReadClient(clock, gateway, mode="valid")
    controller, _, ownership, _ = _new_controller(
        config, gateway=gateway, clock=clock,
        transaction_reader=gateway, readiness_reader=valid_preflight)
    try:
        result = controller.start_ems()
        assert result["request_status"] == "failure"
        assert result["error_category"] == "fresh_readback_failed"
        status = controller.execution_status()
        assert status["state"] == "recovery_required"
        assert status["unresolved_write"] is not None
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert len(gateway.write_attempts) == 1
    finally:
        controller.close()


def test_restoration_final_readback_rejects_invalid_timestamp_preserves_obligation(
        tmp_path):
    config = _snapshot_config(tmp_path, "restoration-ts")

    class BadRestorationReadGateway(FakeAutonomousGateway):
        bad_reads = False

        def read(self, address, count):
            outcome = super().read(address, count)
            if self.bad_reads:
                return ReadOutcome(
                    True, outcome.raw_words,
                    source="local_acquisition_snapshot",
                    request_started_at="malformed",
                    response_received_at=None)
            return outcome

    clock = FakeClock()
    gateway = BadRestorationReadGateway()
    source = _StaticSnapshotClient(clock, _gateway_words(gateway))
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    controller = ShadowController(
        config, client=adapter,
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(),
        execution_transaction_reader=gateway,
        clock=clock.monotonic, wall_clock=clock.wall)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        gateway.bad_reads = True
        failed = controller.stop_and_restore_ems()
        assert failed["request_status"] == "failure"
        assert failed["error_category"] == \
            "restoration_final_readback_failed"
        status = controller.execution_status()
        assert status["state"] == STATE_RECOVERY_REQUIRED
        assert status["restoration_required"] is True
        assert status["restoration_failed"] is True
        assert status["active_regulation"] is False
        assert status["ownership"]["held"] is False
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


class _CorruptibleStaticSnapshotClient(_StaticSnapshotClient):
    def __init__(self, clock, words):
        super().__init__(clock, words)
        self.mutation = None

    def fetch_snapshot(self):
        snapshot = super().fetch_snapshot()
        if self.mutation is not None:
            block = snapshot["blocks"]["energy_storage_mode"]
            if self.mutation == "missing":
                block["response_received_at"] = None
            elif self.mutation == "malformed":
                block["response_received_at"] = "broken"
            elif self.mutation == "future":
                block["response_received_at"] = (
                    self.clock.wall() + timedelta(seconds=10)).isoformat()
            elif self.mutation == "stale":
                block["response_received_at"] = (
                    self.clock.wall() - timedelta(seconds=300)).isoformat()
            elif self.mutation == "generated_at_missing":
                snapshot["generated_at"] = None
            elif self.mutation == "generated_at_future":
                snapshot["generated_at"] = (
                    self.clock.wall() + timedelta(seconds=10)).isoformat()
        return snapshot


def _active_snapshot_controller(tmp_path, name, clock):
    config = _snapshot_config(tmp_path / name, name)
    gateway = FakeAutonomousGateway()
    source = _CorruptibleStaticSnapshotClient(clock, _gateway_words(gateway))
    adapter = SnapshotReadClient(
        config.snapshot, client=source, clock=clock.monotonic,
        wall_clock=clock.wall)
    controller = ShadowController(
        config, client=adapter,
        execution_reader=gateway, execution_writer=gateway,
        execution_ownership=FakeOwnership(),
        execution_transaction_reader=gateway,
        clock=clock.monotonic, wall_clock=clock.wall)
    return controller, gateway, source


@pytest.mark.parametrize("mutation", ["missing", "malformed", "future",
                                      "stale"])
def test_active_supervision_fails_closed_after_timestamp_corruption(
        tmp_path, mutation):
    clock = FakeClock()
    controller, gateway, source = _active_snapshot_controller(
        tmp_path, f"supervision-{mutation}", clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        source.mutation = mutation
        clock.advance(1.0)
        result = controller.execution.supervise()
        assert result["state"] in (STATE_FAULT, STATE_COMMUNICATION_LOST)
        assert result["state"] != STATE_ACTIVE
        assert result["active_regulation"] is False
        if mutation != "stale":
            assert result["ownership"]["held"] is False
        assert result["restoration_required"] is True
        assert result["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
        assert gateway.write_attempts == gateway.write_attempts[:writes_before]
    finally:
        controller.close()


@pytest.mark.parametrize("mutation", ["generated_at_missing",
                                      "generated_at_future"])
def test_active_supervision_generated_at_corruption_fails_closed(
        tmp_path, mutation):
    clock = FakeClock()
    controller, gateway, source = _active_snapshot_controller(
        tmp_path, f"supervision-{mutation}", clock)
    try:
        started = controller.start_ems()
        assert started["request_status"] == "success", started
        writes_before = len(gateway.write_attempts)
        source.mutation = mutation
        clock.advance(1.0)
        result = controller.execution.supervise()
        assert result["state"] == STATE_FAULT
        assert result["active_regulation"] is False
        assert result["ownership"]["held"] is False
        assert result["restoration_required"] is True
        assert result["last_preflight_blockers"]
        assert len(gateway.write_attempts) == writes_before
    finally:
        controller.close()


@pytest.mark.parametrize("mode", ["missing", "malformed", "future",
                                  "stale"])
def test_shadow_controller_monitoring_rejects_invalid_timestamps(
        tmp_path, mode):
    config = _snapshot_config(tmp_path, f"shadow-monitor-{mode}")
    clock = FakeClock()
    gateway = FakeAutonomousGateway()
    base = _BadTimestampReadClient(clock, gateway, mode=mode)
    controller = ShadowController(
        config, client=base, clock=clock.monotonic, wall_clock=clock.wall)
    try:
        report = controller.run_cycle()
        assert report["overall_status"] == "cannot_verify"
        assert report["configuration"]["status"] == "cannot_verify"
        assert report["configuration"]["actual"]["mode"] is None
        expected = ("energy_storage_mode_stale" if mode == "stale" else
                    "energy_storage_mode_snapshot_invalid_response")
        assert expected in report["blockers"]
    finally:
        controller.close()
