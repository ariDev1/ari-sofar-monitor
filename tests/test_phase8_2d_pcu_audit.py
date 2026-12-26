"""Phase 8.2D STG-04 synthetic selector audit journal/chain/projection tests.

All fixtures are isolated temporary directories, fake transports, fake command
clients and offline owners.  No serial port, gateway, inverter, production
config/database/service or real selector write is touched.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat

import pytest

import ari_sofar.local_acquisition.pcu_audit as pcu_audit_module
from ari_sofar.control.system_log import _project_local_acquisition_events
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.pcu_audit import (
    PCU_SELECTOR_AUDIT_CONTRACT, PCU_SELECTOR_AUDIT_FIELDS,
    PCU_SELECTOR_AUDIT_ZERO_HASH, PcuSelectorAuditError,
    PcuSelectorAuditJournal,
)
from ari_sofar.local_acquisition.pcu_commissioning import (
    PcuLiveCommissioningCoordinator, SelectorRestorationJournal,
    load_pcu_commissioning_authorization,
)
from ari_sofar.local_acquisition.pcu_dual import PcuDualRestorationJournal

from test_pcu_dual_acquisition import (
    DualPcuTransport, FakeEmsReadiness, FakeSelectorAuthority, PCU_MODULES,
    _dual_config, _dual_owner,
)
from test_pcu_commissioning import (
    CommissioningFakeGatewayClient, CommissioningFakeTransport,
    FakeControllerHandover, STAGE1_IDENTITY, _live_owner, _write_authorization,
)
from test_shared_acquisition import FakeClock


def _assert_chain(entries: list[dict]) -> None:
    previous = PCU_SELECTOR_AUDIT_ZERO_HASH
    for index, entry in enumerate(entries, start=1):
        assert entry["contract"] == PCU_SELECTOR_AUDIT_CONTRACT
        assert set(entry) == set(PCU_SELECTOR_AUDIT_FIELDS)
        assert entry["sequence"] == index
        assert entry["prev_hash"] == previous
        payload = {key: value for key, value in entry.items() if key != "hash"}
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True).encode("utf-8")).hexdigest()
        assert entry["hash"] == digest
        previous = entry["hash"]


def _advance_until(owner, clock, predicate, *, max_seconds: int = 120):
    snapshot = None
    for _ in range(max_seconds):
        clock.advance(1.0)
        snapshot = owner.run_cycle()
        if predicate(snapshot):
            return snapshot
    raise AssertionError(
        "condition not reached; snapshot pcu_dual="
        f"{(snapshot or {}).get('pcu_dual')}")


def test_pcu_audit_journal_mode_fsync_fixed_schema_and_no_backfill(
        tmp_path, monkeypatch):
    real_fsync = os.fsync
    fsync_calls = []

    def tracking_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    path = tmp_path / "private" / "pcu-dual-selector-audit.jsonl"
    journal = PcuSelectorAuditJournal(
        path, wall_clock=lambda: datetime(
            2026, 12, 26, 12, 0, tzinfo=timezone.utc))
    # Constructing/verifying a journal never fabricates entries or creates a
    # file; only real append operations create durable evidence.
    assert not path.exists()
    assert journal.verify()["entry_count"] == 0
    assert not path.exists()

    monkeypatch.setattr(pcu_audit_module.os, "fsync", tracking_fsync)
    entry = journal.append(
        source="pcu_dual", event="selector_write_reserved",
        transaction_id="tx-1", action="select_pcu2", selector=2,
        outcome="reserved_before_transmission",
        restoration_required=True, restoration_verified=False)
    assert len(fsync_calls) >= 2  # file fsync + directory fsync on creation
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    assert set(entry) == set(PCU_SELECTOR_AUDIT_FIELDS)
    assert entry["sequence"] == 1
    assert entry["prev_hash"] == PCU_SELECTOR_AUDIT_ZERO_HASH
    assert path.read_bytes().endswith(b"\n")
    report = journal.verify()
    assert report["ok"] is True and report["entry_count"] == 1
    _assert_chain(journal.read(limit=10))


def test_pcu_audit_journal_truncated_tail_repair_and_complete_corruption(
        tmp_path):
    path = tmp_path / "pcu-commissioning-selector-audit.jsonl"
    journal = PcuSelectorAuditJournal(path)
    journal.append(source="pcu_commissioning",
                   event="selector_write_reserved", transaction_id="tx-1",
                   action="select_target", selector=2,
                   outcome="reserved_before_transmission")
    second = journal.append(
        source="pcu_commissioning", event="selector_write_result",
        transaction_id="tx-1", action="select_target", selector=2,
        outcome="write_acknowledged", write_acknowledged=True,
        outcome_unknown=False, definitely_not_transmitted=False,
        serial_write_attempted=True, readback_raw_words=[2],
        readback_match=True)
    partial = b'{"contract":"partial","sequence":3'
    with path.open("ab") as stream:
        stream.write(partial)
    reloaded = PcuSelectorAuditJournal(path)
    assert reloaded.recovery_report["corruption_detected"] is True
    assert reloaded.recovery_report["pending_truncated_tail_bytes"] == len(partial)
    before = reloaded.verify()
    assert before["ok"] is False
    assert before["truncated_tail_bytes"] == len(partial)
    assert before["entry_count"] == 2
    third = reloaded.append(
        source="pcu_commissioning", event="selector_write_reserved",
        transaction_id="tx-1", action="restore_original", selector=1,
        outcome="reserved_before_transmission")
    assert third["sequence"] == 3
    assert third["prev_hash"] == second["hash"]
    assert reloaded.recovery_report["truncated_tail_repaired"] is True
    assert reloaded.recovery_report["truncated_tail_bytes"] >= len(partial)
    after = reloaded.verify()
    assert after["ok"] is True and after["entry_count"] == 3
    entries = reloaded.read(limit=10)
    _assert_chain(entries)
    assert entries[-1]["hash"] == third["hash"]

    # Complete corrupt trailing line must never be silently concatenated:
    # evidence is preserved and append fails closed with an explicit report.
    corrupt_path = tmp_path / "corrupt-selector-audit.jsonl"
    corrupt = PcuSelectorAuditJournal(corrupt_path)
    corrupt.append(source="pcu_dual", event="selector_write_reserved",
                   transaction_id="tx-2", action="select_pcu2", selector=2)
    with corrupt_path.open("ab") as stream:
        stream.write(b"not-json\n")
    original = corrupt_path.read_bytes()
    reresolved = PcuSelectorAuditJournal(corrupt_path)
    report = reresolved.verify()
    assert report["ok"] is False
    assert report["corrupt_lines"] == 1
    with pytest.raises(PcuSelectorAuditError) as excinfo:
        reresolved.append(source="pcu_dual",
                          event="selector_write_result",
                          transaction_id="tx-2", action="select_pcu2",
                          selector=2, outcome="write_acknowledged")
    assert excinfo.value.category == "selector_audit_corrupt"
    assert corrupt_path.read_bytes() == original


def test_pcu_dual_synthetic_flow_write_restore_chain_and_system_log_projection(
        tmp_path):
    owner, transport, authority, clock = _dual_owner(tmp_path)
    try:
        snapshot = _advance_until(
            owner, clock,
            lambda snap: (authority.calls == [2, 1] and
                          snap["pcu_dual"]["restoration"]["verified"] is True))
        assert authority.calls == [2, 1]
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        audit_path = Path(
            owner.config.pcu_dual.journal_file).parent / \
            "pcu-dual-selector-audit.jsonl"
        audit = PcuSelectorAuditJournal(audit_path)
        report = audit.verify()
        assert report["ok"] is True
        entries = audit.read(limit=100)
        _assert_chain(entries)
        assert [entry["event"] for entry in entries] == [
            "selector_write_reserved", "selector_write_result",
            "selector_write_reserved", "selector_write_result",
            "selector_restoration_verified",
        ]
        assert [entry["selector"] for entry in entries] == [2, 2, 1, 1, 1]
        assert all(entry["source"] == "pcu_dual" for entry in entries)
        assert entries[0]["action"] == "select_pcu2"
        assert entries[1]["write_acknowledged"] is True
        assert entries[1]["readback_raw_words"] == [2]
        assert entries[1]["outcome_unknown"] is False
        assert entries[2]["action"] == "restore_pcu1"
        assert entries[3]["write_acknowledged"] is True
        assert entries[3]["readback_raw_words"] == [1]
        assert entries[4]["restoration_required"] is False
        assert entries[4]["restoration_verified"] is True
        assert len({entry["transaction_id"] for entry in entries}) == 1

        # Each audit entry was projected read-only into the local EventLog.
        local_rows = [row for row in owner.event_log.read(limit=100)
                      if row["event"] == "pcu_selector_audit"]
        assert len(local_rows) == len(entries)
        for row, entry in zip(local_rows, entries):
            details = row["details"]
            assert details["audit_sequence"] == entry["sequence"]
            assert details["audit_hash"] == entry["hash"]
            assert details["audit_prev_hash"] == entry["prev_hash"]
            assert details["audit_event"] == entry["event"]
            assert details["audit_source"] == "pcu_dual"
            assert details["selector"] == entry["selector"]

        device = type("Device", (), {"id": "inverter_home", "name": "ARI"})()
        projected = _project_local_acquisition_events(
            local_rows, device,
            received_at=lambda _event_id: "2026-12-26T12:00:00+00:00")
        assert len(projected) == len(entries)
        for event, entry in zip(projected, entries):
            assert event["source"] == "PCU selector audit"
            assert event["category"] == "pcu"
            assert event["event_type"] == (
                f"pcu_selector_audit_{entry['event']}")
            assert event["details"]["audit_sequence"] == entry["sequence"]
            assert event["details"]["audit_hash"] == entry["hash"]
            assert event["details"]["audit_prev_hash"] == entry["prev_hash"]
            assert event["metadata"]["audit_hash"] == entry["hash"]
            assert event["metadata"]["audit_sequence"] == entry["sequence"]
            assert event["metadata"]["reception_metadata_persistence"] == \
                "ram_only_between_viewer_restarts"
    finally:
        owner.close()


def test_pcu_dual_historical_pending_journal_is_not_backfilled(tmp_path):
    clock = FakeClock()
    config = _dual_config(tmp_path)
    transport = DualPcuTransport(clock)
    transport.selector = 2  # prior selector-2 write happened before audit feature
    authority = FakeSelectorAuthority(transport)
    journal = PcuDualRestorationJournal(tmp_path / "pcu-dual-restoration.json")
    journal.begin(transaction_id="pre-feature-transaction",
                  original_identity_raw_words=list(PCU_MODULES[1]["identity"]))
    audit_path = tmp_path / "pcu-dual-selector-audit.jsonl"
    assert not audit_path.exists()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall, pcu_selector_authority=authority,
        ems_readiness_client=FakeEmsReadiness())
    owner.ownership.acquire(
        "autonomous_control", "ems-autonomous:inverter_home:1",
        ttl_s=3600.0, reason="synthetic autonomous EMS ownership")
    try:
        snapshot = _advance_until(
            owner, clock,
            lambda snap: (authority.calls == [1] and
                          snap["pcu_dual"]["restoration"]["verified"] is True))
        assert authority.calls == [1]
        assert transport.selector == 1
        audit = PcuSelectorAuditJournal(audit_path)
        assert audit.verify()["ok"] is True
        entries = audit.read(limit=100)
        _assert_chain(entries)
        # No fabricated target-select entries for the pre-feature transaction.
        assert not [entry for entry in entries
                    if entry["selector"] == 2]
        assert entries
        assert any(entry["event"] == "selector_write_reserved" and
                   entry["selector"] == 1 for entry in entries)
        assert any(entry["event"] == "selector_write_result" and
                   entry["selector"] == 1 for entry in entries)
        assert any(entry["event"] == "selector_restoration_verified"
                   for entry in entries)
        assert all(entry["transaction_id"] == "pre-feature-transaction"
                   for entry in entries)
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
    finally:
        owner.close()


def test_pcu_dual_audit_failure_does_not_suppress_restoration(tmp_path):
    directory = tmp_path / "restore_audit_failure"
    directory.mkdir()
    owner, transport, authority, clock = _dual_owner(directory)
    try:
        audit = owner._pcu_dual.audit_journal
        real_append = audit.append
        calls = {"count": 0}

        def fail_after_target_entries(**fields):
            calls["count"] += 1
            if calls["count"] > 2:
                raise OSError("synthetic selector audit disk failure")
            return real_append(**fields)

        audit.append = fail_after_target_entries
        snapshot = _advance_until(
            owner, clock,
            lambda snap: (authority.calls == [2, 1] and
                          snap["pcu_dual"]["restoration"]["verified"] is True))
        # The target write was transmitted, and the mandatory restoration write
        # happened even though its audit reservation/result appends raised.
        assert authority.calls == [2, 1]
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        assert "synthetic selector audit disk failure" in (
            owner._pcu_dual.selector_audit_error or "")
        assert snapshot["pcu_dual"]["selector_audit"]["failure_count"] >= 1
        audit2 = PcuSelectorAuditJournal(audit.path)
        assert audit2.verify()["ok"] is True
        entries = audit2.read(limit=100)
        assert len(entries) == 2
        _assert_chain(entries)
    finally:
        owner.close()


def test_pcu_dual_target_audit_reservation_failure_fails_closed_before_write(
        tmp_path):
    directory = tmp_path / "target_audit_failure"
    directory.mkdir()
    owner, transport, authority, clock = _dual_owner(directory)
    try:
        audit = owner._pcu_dual.audit_journal

        def always_fail(**fields):
            raise OSError("synthetic audit unavailable")

        audit.append = always_fail
        snapshot = _advance_until(
            owner, clock,
            lambda snap: (
                snap["pcu_dual"]["selector_audit"]["failure_count"] > 0 and
                snap["pcu_dual"]["restoration"]["verified"] is True))
        # No unaudited new target write is ever transmitted; read-only
        # restoration verification remains runnable and completes without a
        # global block.
        assert authority.calls == []
        assert transport.selector == 1
        assert snapshot["pcu_dual"]["blocked_reason"] is None
        assert snapshot["pcu_dual"]["restoration"]["required"] is False
        assert snapshot["pcu_dual"]["restoration"]["verified"] is True
        events = [row["event"] for row in owner.event_log.read(limit=100)]
        assert "pcu_selector_audit_reservation_failed" in events
    finally:
        owner.close()


def test_pcu_commissioning_direct_journal_writes_are_audited_and_chained(
        tmp_path):
    auth = load_pcu_commissioning_authorization(_write_authorization(tmp_path))
    journal = SelectorRestorationJournal(tmp_path / "selector-journal.json")
    audit_path = tmp_path / "pcu-commissioning-selector-audit.jsonl"
    assert not audit_path.exists()  # no fabricated entries before writes
    journal.begin_transaction(
        transaction_id="tx-direct", authorization=auth,
        original_selector=1, population=2,
        original_identity_raw_words=list(STAGE1_IDENTITY))
    journal.reserve_selector_write(
        transaction_id="tx-direct", value=2, action="select_target")
    journal.record_selector_write_outcome(
        transaction_id="tx-direct", value=2, action="select_target",
        outcome="outcome_unknown", write_acknowledged=False,
        outcome_unknown=True, definitely_not_transmitted=False,
        error="synthetic gateway timeout", error_category="gateway_timeout",
        serial_write_attempted=True)
    journal.reserve_selector_write(
        transaction_id="tx-direct", value=1, action="restore_original")
    journal.record_selector_write_outcome(
        transaction_id="tx-direct", value=1, action="restore_original",
        outcome="write_acknowledged", write_acknowledged=True,
        outcome_unknown=False, definitely_not_transmitted=False,
        serial_write_attempted=True, readback_raw_words=[1],
        readback_match=True)
    journal.record_verification(
        transaction_id="tx-direct", stage="post_transaction",
        selector_raw_words=[1], selector_matches_original=True,
        identity_raw_words=list(STAGE1_IDENTITY),
        identity_matches_original=True)
    audit = PcuSelectorAuditJournal(audit_path)
    report = audit.verify()
    assert report["ok"] is True and report["entry_count"] == 5
    entries = audit.read(limit=100)
    _assert_chain(entries)
    assert [entry["event"] for entry in entries] == [
        "selector_write_reserved", "selector_write_result",
        "selector_write_reserved", "selector_write_result",
        "selector_restoration_verified",
    ]
    assert [entry["selector"] for entry in entries] == [2, 2, 1, 1, 1]
    assert all(entry["source"] == "pcu_commissioning" for entry in entries)
    assert all(entry["transaction_id"] == "tx-direct" for entry in entries)
    assert entries[1]["outcome"] == "outcome_unknown"
    assert entries[1]["outcome_unknown"] is True
    assert entries[1]["write_acknowledged"] is False
    assert entries[1]["definitely_not_transmitted"] is False
    assert entries[3]["readback_raw_words"] == [1]
    assert entries[3]["write_acknowledged"] is True
    assert entries[4]["stage"] == "post_transaction"
    assert entries[4]["selector_matches_original"] is True
    assert entries[4]["identity_matches_original"] is True
    assert entries[4]["restoration_verified"] is True


def test_pcu_commissioning_coordinator_audit_and_system_log_projection(
        tmp_path):
    directory = tmp_path / "coordinator"
    directory.mkdir()
    transport = CommissioningFakeTransport()
    owner, _clock = _live_owner(directory, transport)
    auth = load_pcu_commissioning_authorization(
        _write_authorization(directory))
    client = CommissioningFakeGatewayClient(transport)
    controller = FakeControllerHandover(client)
    journal = SelectorRestorationJournal(directory / "selector-journal.json")
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        result = coordinator.run()
        assert result["request_status"] == "success", result
        assert result["ok"] is True
        audit_path = directory / "pcu-commissioning-selector-audit.jsonl"
        audit = PcuSelectorAuditJournal(audit_path)
        report = audit.verify()
        assert report["ok"] is True
        entries = audit.read(limit=100)
        _assert_chain(entries)
        assert [entry["event"] for entry in entries] == [
            "selector_write_reserved", "selector_write_result",
            "selector_write_reserved", "selector_write_result",
            "selector_restoration_verified",
        ]
        assert [entry["selector"] for entry in entries] == [2, 2, 1, 1, 1]
        assert entries[1]["readback_raw_words"] == [2]
        assert entries[3]["readback_raw_words"] == [1]
        assert entries[-1]["restoration_verified"] is True
        local_rows = [row for row in owner.event_log.read(limit=100)
                      if row["event"] == "pcu_selector_audit"]
        assert len(local_rows) == len(entries)
        device = type("Device", (), {"id": "inverter_home", "name": "ARI"})()
        projected = _project_local_acquisition_events(
            local_rows, device,
            received_at=lambda _event_id: "2026-12-26T12:00:00+00:00")
        assert len(projected) == len(entries)
        for event, entry in zip(projected, entries):
            assert event["source"] == "PCU selector audit"
            assert event["details"]["audit_sequence"] == entry["sequence"]
            assert event["details"]["audit_hash"] == entry["hash"]
            assert event["details"]["audit_prev_hash"] == entry["prev_hash"]
    finally:
        owner.close()


def test_pcu_commissioning_target_audit_failure_fails_closed_and_records_refusal(
        tmp_path):
    directory = tmp_path / "target_audit_fail"
    directory.mkdir()
    transport = CommissioningFakeTransport()
    owner, _clock = _live_owner(directory, transport)
    auth = load_pcu_commissioning_authorization(
        _write_authorization(directory))
    client = CommissioningFakeGatewayClient(transport)
    controller = FakeControllerHandover(client)
    journal = SelectorRestorationJournal(directory / "selector-journal.json")
    audit = journal.audit_journal
    real_append = audit.append
    calls = {"count": 0}

    def fail_first_reservation(**fields):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("synthetic target audit reservation failure")
        return real_append(**fields)

    audit.append = fail_first_reservation
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        result = coordinator.run()
        assert result["request_status"] == "failure"
        assert result["restoration_verified"] is True
        # No unaudited target transmission occurred; restoration verified
        # read-only without a restore write.
        assert client.writes == []
        assert transport.selector == 1
        record = journal.load()
        assert record["selector_writes_used"] == 1
        assert record["selector_writes"][0]["outcome"] == \
            "selector_audit_unavailable"
        assert record["restoration_verified"] is True
        audit2 = PcuSelectorAuditJournal(audit.path)
        assert audit2.verify()["ok"] is True
        entries = audit2.read(limit=100)
        _assert_chain(entries)
        assert entries
        assert entries[0]["event"] == "selector_write_result"
        assert entries[0]["selector"] == 2
        assert entries[0]["outcome"] == "selector_audit_unavailable"
        assert entries[0]["definitely_not_transmitted"] is True
        assert entries[0]["serial_write_attempted"] is False
        assert any(entry["event"] == "selector_restoration_verified"
                   for entry in entries)
    finally:
        owner.close()


def test_pcu_commissioning_restore_audit_failure_does_not_suppress_restoration(
        tmp_path):
    directory = tmp_path / "restore_audit_fail"
    directory.mkdir()
    transport = CommissioningFakeTransport()
    owner, _clock = _live_owner(directory, transport)
    auth = load_pcu_commissioning_authorization(
        _write_authorization(directory))
    client = CommissioningFakeGatewayClient(transport)
    controller = FakeControllerHandover(client)
    journal = SelectorRestorationJournal(directory / "selector-journal.json")
    audit = journal.audit_journal
    real_append = audit.append
    calls = {"count": 0}

    def fail_after_target_entries(**fields):
        calls["count"] += 1
        if calls["count"] > 2:
            raise OSError("synthetic restore audit failure")
        return real_append(**fields)

    audit.append = fail_after_target_entries
    try:
        coordinator = PcuLiveCommissioningCoordinator(
            owner=owner, authorization=auth, command_client=client,
            journal=journal, controller_handover=controller, max_cycles=64)
        result = coordinator.run()
        assert result["request_status"] == "success", result
        assert result["ok"] is True
        assert client.writes == [(2, "ok"), (1, "ok")]
        assert transport.selector == 1
        assert journal.pending_restoration() is False
        record = journal.load()
        assert record["restoration_verified"] is True
        assert "synthetic restore audit failure" in (journal._audit_error or "")
        audit2 = PcuSelectorAuditJournal(audit.path)
        report = audit2.verify()
        assert report["ok"] is True
        entries = audit2.read(limit=100)
        assert len(entries) == 2
        _assert_chain(entries)
    finally:
        owner.close()
