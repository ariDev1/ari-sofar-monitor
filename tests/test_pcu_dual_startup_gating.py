"""Focused tests for automatic dual-PCU startup gating and fail-closed runtime loss."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_dual import PcuDualRestorationJournal
from test_pcu_dual_acquisition import (
    DualPcuTransport, FakeEmsReadiness, FakeSelectorAuthority, PCU_MODULES,
    _advance, _dual_config,
)
from test_shared_acquisition import FakeClock


class GateTransport(DualPcuTransport):
    def __init__(self, clock):
        super().__init__(clock)
        self.fail_once_addresses: set[int] = set()
        self.fail_addresses: set[int] = set()
        self.identity_override: list[int] | None = None

    def read_holding_registers(self, address, quantity):
        if address in self.fail_addresses or address in self.fail_once_addresses:
            self.fail_once_addresses.discard(address)
            raise TimeoutError("synthetic gating read failure")
        if address == 0x6010 and quantity == 11 and \
                self.identity_override is not None:
            self.calls.append((address, quantity))
            return list(self.identity_override)
        return super().read_holding_registers(address, quantity)


def _gated_owner(tmp_path, *, clock=None, lease=True, readiness=None,
                 **overrides):
    clock = clock or FakeClock()
    settings = {
        "max_control_blocks_per_cycle": 3, "poll_interval_s": 1.0,
        "cycle_budget_s": 0.90, "on_demand_margin_s": 0.05,
        "state_interval_s": 3.0, "dc_bus_interval_s": 3.0,
        "mode_interval_s": 5.0, "battery_limits_interval_s": 5.0,
        "passive_fault_bms_interval_s": 5.0, "pcu_interval_s": 30.0,
        "mask_refresh_s": 300.0, "snapshot_max_age_s": 3.0,
        "ownership_ttl_s": 30.0, "pcu1_interval_s": 30.0,
        "pcu2_interval_s": 60.0, "energy_max_gap_s": 90.0,
        "trial_duration_s": 900.0, "max_selector_transactions": 15,
        "max_selector_writes": 30,
        "trial_state_file": str(tmp_path / "pcu-dual-trial-gated.json"),
    }
    settings.update(overrides)
    config = _dual_config(tmp_path, **settings)
    transport = GateTransport(clock)
    authority = FakeSelectorAuthority(transport)
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=readiness or FakeEmsReadiness())
    if lease:
        owner.ownership.acquire(
            "autonomous_control", "ems-autonomous:inverter_home:1",
            ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    return owner, transport, authority, clock


def _pcu_calls(transport):
    return [call for call in transport.calls
            if 0x6000 <= call[0] < 0x6100]


def _advance_until_ready(owner, clock, *, max_seconds=30.0):
    deadline = clock.now + max_seconds
    snapshot = None
    while clock.now < deadline:
        snapshot = _advance(owner, clock, 1.0)
        gate = (snapshot.get("pcu_dual") or {}).get("startup_gate") or {}
        if gate.get("ready") is True:
            return snapshot
    raise AssertionError(
        "startup gate did not become ready: "
        f"{(snapshot or {}).get('pcu_dual', {}).get('startup_gate')}")


def test_startup_gate_waits_for_autonomous_ems_and_delays_trial_clock(tmp_path):
    owner, transport, authority, clock = _gated_owner(
        tmp_path, lease=False, trial_duration_s=900.0,
        max_selector_transactions=15, max_selector_writes=30,
        trial_state_file=str(tmp_path / "trial-gated.json"))
    ledger_path = Path(owner.config.pcu_dual.trial_state_file)
    try:
        snapshot = _advance(owner, clock, 20.0)
        dual = snapshot["pcu_dual"]
        gate = dual["startup_gate"]
        assert gate["ready"] is False
        assert "autonomous_ems_ownership_not_active" in gate["blockers"]
        assert dual["trial"]["status"] == "pending_readiness"
        assert dual["trial"]["started_at"] is None
        assert dual["trial"]["expires_at"] is None
        assert dual["trial"]["transactions_started"] == 0
        assert dual["trial"]["physical_selector_writes"] == 0
        assert authority.calls == []
        assert _pcu_calls(transport) == []
        assert not ledger_path.exists()

        owner.ownership.acquire(
            "autonomous_control", "ems-autonomous:inverter_home:1",
            ttl_s=3600.0, reason="synthetic autonomous EMS start")
        acquired_clock = clock.wall()
        ready_snapshot = _advance_until_ready(owner, clock)
        gate = ready_snapshot["pcu_dual"]["startup_gate"]
        trial = ready_snapshot["pcu_dual"]["trial"]
        assert gate["ready"] is True
        assert gate["blockers"] == []
        assert gate["selector_raw"] == [1]
        assert gate["pcu1_serial"] == "ARI-PCU-0001"
        assert gate["identity_raw_words"] == list(PCU_MODULES[1]["identity"])
        assert gate["verified_at"] is not None
        assert trial["status"] == "active"
        started = datetime.fromisoformat(trial["started_at"])
        expires = datetime.fromisoformat(trial["expires_at"])
        assert started >= acquired_clock
        assert started > clock.base.replace(second=0, microsecond=0)
        assert (expires - started).total_seconds() == 900.0
        assert trial["transactions_started"] == 0
        assert trial["physical_selector_writes"] == 0
        assert ledger_path.is_file()
        # The trial clock is anchored to readiness, not process start.
        started_text = trial["started_at"]
        expires_text = trial["expires_at"]
        _advance(owner, clock, 140.0)
        for _ in range(20):
            final = owner.snapshot()
            if transport.selector == 1 and \
                    owner._pcu_dual._phase == "idle":
                break
            _advance(owner, clock, 1.0)
        final = owner.snapshot()
        assert final["pcu_dual"]["trial"]["started_at"] == started_text
        assert final["pcu_dual"]["trial"]["expires_at"] == expires_text
        assert authority.calls and \
            authority.calls == [2, 1] * (len(authority.calls) // 2)
        assert final["pcu_dual"]["restoration"]["verified"] is True
        assert final["pcu_dual"]["restoration"]["required"] is False
    finally:
        owner.close()


def test_startup_gate_requires_fresh_essential_and_protection_evidence(tmp_path):
    owner, transport, authority, clock = _gated_owner(
        tmp_path, pcu1_interval_s=30.0, pcu2_interval_s=60.0)
    ledger_path = Path(owner.config.pcu_dual.trial_state_file)
    try:
        # Force one essential and one protection read failure.
        transport.fail_once_addresses.update({0x0480, 0x900E})
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert any(item.startswith("essential_not_fresh:ac")
                   for item in gate["blockers"])
        assert authority.calls == []
        assert _pcu_calls(transport) == []
        assert not ledger_path.exists()

        # Protection evidence initially incomplete under max-3 control slots;
        # no selector/identity probe or transaction may start before all are fresh.
        snapshot = _advance(owner, clock, 1.0)
        gate = snapshot["pcu_dual"]["startup_gate"]
        if not gate["ready"]:
            assert any(item.startswith("protection_not_fresh:")
                       for item in gate["blockers"])
            assert authority.calls == []
            assert not ledger_path.exists()
        ready = _advance_until_ready(owner, clock)
        assert ready["pcu_dual"]["startup_gate"]["ready"] is True
        assert ready["pcu_dual"]["trial"]["status"] == "active"
    finally:
        owner.close()


@pytest.mark.parametrize("mutation", [
    ("mode", 3),
    ("schedule", 3),   # 3rd schedule word (Blo) -> 0
    ("timeout", 2),
])
def test_startup_gate_requires_unchanged_passive_3_0_100_400_profile(
        tmp_path, mutation):
    kind, *rest = mutation
    directory = tmp_path / kind
    owner, transport, authority, clock = _gated_owner(
        directory, pcu1_interval_s=30.0, pcu2_interval_s=60.0)
    try:
        if kind == "mode":
            transport.words[0x1110] = 0
        elif kind == "schedule":
            transport.words[0x1189] = 0  # Blo high word
            transport.words[0x118A] = 0  # Blo low word
        else:
            transport.words[0x1184] = 1
        snapshot = _advance(owner, clock, 12.0)
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert "passive_profile_mismatch_3_0_100_400" in gate["blockers"]
        assert snapshot["pcu_dual"]["trial"]["status"] == "pending_readiness"
        assert authority.calls == []
        assert _pcu_calls(transport) == []
        assert not Path(owner.config.pcu_dual.trial_state_file).exists()
    finally:
        owner.close()


def test_startup_gate_requires_selector_1_and_verified_pcu1_identity(tmp_path):
    # Selector not 1: startup probe fails closed with no selector writes.
    owner, transport, authority, clock = _gated_owner(tmp_path / "selector")
    try:
        transport.selector = 2
        snapshot = _advance(owner, clock, 12.0)
        gate = snapshot["pcu_dual"]["startup_gate"]
        assert gate["ready"] is False
        assert gate["probe_error"] in (
            "startup_selector_not_1", "startup_selector_mismatch")
        assert authority.calls == []
        assert transport.selector == 2
        assert not Path(owner.config.pcu_dual.trial_state_file).exists()
        transport.selector = 1
        ready = _advance_until_ready(owner, clock, max_seconds=30.0)
        assert ready["pcu_dual"]["startup_gate"]["selector_raw"] == [1]
    finally:
        owner.close()

    # Invalid PCU 1 identity fails the probe without any selector write.
    owner, transport, authority, clock = _gated_owner(tmp_path / "identity")
    try:
        transport.identity_override = list(PCU_MODULES[2]["identity"])
        snapshot = None
        gate = {}
        deadline = clock.now + 30.0
        while clock.now < deadline:
            snapshot = _advance(owner, clock, 1.0)
            gate = snapshot["pcu_dual"]["startup_gate"]
            if gate.get("probe_error") == "startup_pcu1_identity_invalid":
                break
        assert gate["ready"] is False
        assert gate["probe_error"] == "startup_pcu1_identity_invalid"
        assert authority.calls == []
        assert not Path(owner.config.pcu_dual.trial_state_file).exists()
        transport.identity_override = None
        ready = _advance_until_ready(owner, clock, max_seconds=30.0)
        assert ready["pcu_dual"]["startup_gate"]["pcu1_serial"] == \
            "ARI-PCU-0001"
    finally:
        owner.close()


def test_startup_gate_blocks_trial_until_pending_restoration_resolved(tmp_path):
    journal_path = tmp_path / "pcu-dual-restoration.json"
    journal = PcuDualRestorationJournal(journal_path)
    journal.begin(transaction_id="synthetic-pending-restore",
                  original_identity_raw_words=list(PCU_MODULES[1]["identity"]))
    owner, transport, authority, clock = _gated_owner(tmp_path)
    transport.selector = 2
    try:
        deadline = clock.now + 20.0
        recovery_completed_clock = None
        while clock.now < deadline:
            snapshot = _advance(owner, clock, 1.0)
            if snapshot["pcu_dual"]["restoration"]["required"]:
                assert snapshot["pcu_dual"]["startup_gate"]["ready"] is False
                assert snapshot["pcu_dual"]["trial"]["status"] == \
                    "pending_readiness"
                assert not Path(owner.config.pcu_dual.trial_state_file).exists()
            else:
                if recovery_completed_clock is None:
                    recovery_completed_clock = clock.now
                break
        assert recovery_completed_clock is not None
        assert transport.selector == 1
        assert authority.calls == [1]
        assert journal.load()["restoration_verified"] is True
        assert journal.load()["restoration_required"] is False
        assert snapshot["pcu_dual"]["trial"]["status"] == "pending_readiness"
        ready = _advance_until_ready(owner, clock, max_seconds=30.0)
        assert ready["pcu_dual"]["startup_gate"]["ready"] is True
        started = datetime.fromisoformat(
            ready["pcu_dual"]["trial"]["started_at"])
        assert started >= clock.base + timedelta(
            seconds=recovery_completed_clock)
    finally:
        owner.close()


def test_runtime_prerequisite_loss_fails_closed_and_preserves_restoration(
        tmp_path):
    # Loss while idle blocks further transactions.
    owner, transport, authority, clock = _gated_owner(tmp_path / "idle")
    try:
        _advance_until_ready(owner, clock)
        _advance(owner, clock, 40.0)
        assert authority.calls and \
            authority.calls == [2, 1] * (len(authority.calls) // 2)
        writes = len(authority.calls)
        assert owner.ownership.release(
            "ems-autonomous:inverter_home:1", "autonomous_control") is True
        snapshot = _advance(owner, clock, 70.0)
        assert len(authority.calls) == writes
        assert "runtime_prerequisite_lost:" in (
            snapshot["pcu_dual"]["blocked_reason"] or "")
        assert snapshot["pcu_dual"]["startup_gate"]["ready"] is False
        assert snapshot["pcu_dual"]["trial"]["status"] == "blocked"
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
    finally:
        owner.close()

    # Loss while selector 2 is active still restores selector 1 and then stops.
    owner, transport, authority, clock = _gated_owner(tmp_path / "active")
    try:
        _advance_until_ready(owner, clock)
        for _ in range(80):
            _advance(owner, clock, 1.0)
            if transport.selector == 2:
                break
        assert transport.selector == 2
        assert authority.calls == [2]
        assert owner.ownership.release(
            "ems-autonomous:inverter_home:1", "autonomous_control") is True
        snapshot = _advance(owner, clock, 20.0)
        assert transport.selector == 1
        assert authority.calls == [2, 1]
        journal = PcuDualRestorationJournal(
            owner.config.pcu_dual.journal_file)
        record = journal.load()
        assert record["restoration_required"] is False
        assert record["restoration_verified"] is True
        assert snapshot["pcu_dual"]["startup_gate"]["ready"] is False
        assert "runtime_prerequisite_lost:" in (
            snapshot["pcu_dual"]["blocked_reason"] or "")
        assert snapshot["pcu_dual"]["trial"]["status"] == "blocked"
        _advance(owner, clock, 30.0)
        assert authority.calls == [2, 1]
    finally:
        owner.close()
