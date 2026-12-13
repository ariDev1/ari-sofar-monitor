"""Diagnostic snapshot integrity: attempts, evidence, coverage and freshness.

These tests use synthetic SQLite snapshots only; no device is contacted.
"""
from datetime import datetime, timedelta, timezone
import json

import pytest

from ari_sofar.diagnostics import interpret_system_time_of_day
from ari_sofar.measurements import BlockResult
from ari_sofar.storage import Store
from ari_sofar.web.queries import EvidenceQueries

DEVICE = "inverter_integrity"
FAULT_MASK = (16383, 65473, 1409, 65535)   # supports 0x0405-0x0410 and 0x0432-0x043D


def fault_value(active=(), unknown=(), inactive=259, block="fault_words_1_18", address=0x0405,
                count=12):
    return {
        "block": block, "address": address, "count": count, "kind": "fault",
        "fields": {f"fault_word_{index}": {
            "parameter_id": f"fault_word_{index}", "address": address + index - 1,
            "value": 0, "unit": "bitfield", "raw_words": [0], "scale": 1,
            "data_type": "U16", "semantic_status": "documented_unverified"}
            for index in range(1, count + 1)},
        "fault_map_version": "synthetic-map/1",
        "faults": {"active": list(active), "unknown_active": list(unknown),
                   "inactive_documented": inactive},
    }


def add_snapshot(store, snapshot_id, kind, *, started, completed=None,
                 status=None, blocks=()):
    store.begin_auxiliary(snapshot_id, DEVICE, kind, started.isoformat(),
                          "sofar_g3_aux_122_research", "0.5.0-candidate6",
                          "ari-sofar-diagnostics/0.1.0",
                          status="in_progress" if completed is None else "completed")
    for parameter_id, address, count, words, outcome, value in blocks:
        block_id = store.add_auxiliary_block(
            snapshot_id, parameter_id,
            BlockResult(parameter_id, address, count, started,
                        started if outcome == "success" else None, 1,
                        tuple(words) if words is not None else None, outcome))
        if value is not None:
            store.add_auxiliary_value(block_id, value, "diagnostic_block", None,
                                      "documented_unverified", "synthetic",
                                      "ari-sofar-diagnostics/0.1.0")
    if completed is not None:
        store.finish_auxiliary(snapshot_id, completed.isoformat(),
                               status=status or "completed")


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "integrity.sqlite")
    yield instance
    instance.close()


@pytest.fixture
def queries(store):
    return EvidenceQueries(str(store.db.execute("PRAGMA database_list").fetchone()[2]))


def mask_block(started):
    return ("realtime_sysinfo_mask", 0x0400, 4, FAULT_MASK, "success",
            f"0x{sum(word << (16 * (3 - index)) for index, word in enumerate(FAULT_MASK)):016X}")


def fault_blocks(started, active=()):
    return [
        ("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
         fault_value(active=active, block="fault_words_1_18_0405")),
        ("fault_words_19_30", 0x0432, 12, (0,) * 12, "success",
         fault_value(block="fault_words_19_30", address=0x0432)),
    ]


def test_in_progress_attempt_does_not_replace_completed_evidence(store, queries):
    now = datetime.now(timezone.utc)
    active = [{"fault_number": 45, "name": "CTDisconnect", "description": "CT error",
               "address": 0x0407, "bit": 12, "interpreted": True}]
    add_snapshot(store, "completed-1", "diagnostics_fault_status",
                 started=now - timedelta(seconds=120), completed=now - timedelta(seconds=90),
                 blocks=[mask_block(now)] + fault_blocks(now, active=active))
    add_snapshot(store, "running-1", "diagnostics_fault_status",
                 started=now - timedelta(seconds=3), completed=None,
                 blocks=[("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
                          fault_value(block="fault_words_1_18_0405"))])
    plan = queries.extended_diagnostics(DEVICE)["plans"]["fault_status"]
    # Evidence is the completed snapshot, not the running attempt.
    assert plan["snapshot"]["snapshot_id"] == "completed-1"
    assert plan["evidence_status"] == "completed"
    assert plan["in_progress"] is True
    assert plan["latest_attempt"]["snapshot_id"] == "running-1"
    assert plan["latest_attempt"]["status"] == "in_progress"
    assert plan["latest_attempt"]["blocks_recorded"] == 1
    active_bits = [fault for block in plan["blocks"]
                   if isinstance(block["value"], dict)
                   for fault in (block["value"].get("faults") or {}).get("active", [])]
    assert [fault["name"] for fault in active_bits] == ["CTDisconnect"]
    assert plan["coverage"]["acquired_words"] == 24
    assert plan["coverage"]["supported_words"] == 24
    assert plan["coverage"]["unsupported_words"] == 6
    assert plan["coverage"]["unread_words"] == 0
    assert plan["coverage"]["state"] == "complete"


def test_partial_attempt_preserves_the_missing_block_last_success(store, queries):
    now = datetime.now(timezone.utc)
    add_snapshot(store, "old-complete", "diagnostics_fault_status",
                 started=now - timedelta(seconds=300), completed=now - timedelta(seconds=290),
                 blocks=[mask_block(now)] + fault_blocks(now))
    # New partial snapshot: second fault block failed, first is new evidence.
    add_snapshot(store, "partial-1", "diagnostics_fault_status",
                 started=now - timedelta(seconds=5), completed=now - timedelta(seconds=1),
                 status="partial",
                 blocks=[("fault_words_1_18_0405", 0x0405, 12, (0,) * 12, "success",
                          fault_value(block="fault_words_1_18_0405")),
                         ("fault_words_19_30", 0x0432, 12, None,
                          "communication_error", None)])
    plan = queries.extended_diagnostics(DEVICE)["plans"]["fault_status"]
    assert plan["snapshot"]["snapshot_id"] == "partial-1"
    assert plan["evidence_status"] == "partial"
    assert plan["coverage"]["acquired_words"] == 12
    assert plan["coverage"]["unread_words"] == 12
    assert plan["coverage"]["state"] == "partial"
    # The failed block must not erase the earlier successful observation.
    observations = plan["latest_field_observations"]
    assert "fault_words_19_30" in observations
    assert observations["fault_words_19_30"]["snapshot_id"] == "old-complete"
    assert plan["last_failure"]["parameter_id"] == "fault_words_19_30"
    assert plan["last_failure"]["outcome"] == "communication_error"
    assert plan["last_success_at"] is not None


def test_failed_newest_attempt_is_reported_with_last_success_age(store, queries):
    now = datetime.now(timezone.utc)
    add_snapshot(store, "complete-2", "diagnostics_fault_status",
                 started=now - timedelta(seconds=200), completed=now - timedelta(seconds=180),
                 blocks=[mask_block(now)] + fault_blocks(now))
    add_snapshot(store, "failed-2", "diagnostics_fault_status",
                 started=now - timedelta(seconds=10), completed=now - timedelta(seconds=8),
                 status="partial",
                 blocks=[("fault_words_1_18_0405", 0x0405, 12, None,
                          "connection_error", None)])
    plan = queries.extended_diagnostics(DEVICE)["plans"]["fault_status"]
    assert plan["snapshot"]["snapshot_id"] == "failed-2"
    assert plan["last_failure"]["outcome"] == "connection_error"
    assert plan["last_success_at"] is not None
    assert plan["coverage"]["acquired_words"] == 0
    assert plan["coverage"]["unread_words"] == 24
    assert plan["coverage"]["state"] == "unread"


def test_no_completed_snapshot_reports_no_evaluated_fault_words(store, queries):
    now = datetime.now(timezone.utc)
    add_snapshot(store, "only-running", "diagnostics_fault_status",
                 started=now - timedelta(seconds=2), completed=None)
    plan = queries.extended_diagnostics(DEVICE)["plans"]["fault_status"]
    assert plan["snapshot"] is None
    assert plan["blocks"] == []
    assert plan["in_progress"] is True
    assert plan["coverage"]["acquired_words"] == 0
    assert plan["coverage"]["state"] in ("not_observed", "capability_unknown")


def test_missing_mask_marks_capability_unknown_and_never_claims_support(store, queries):
    now = datetime.now(timezone.utc)
    add_snapshot(store, "no-mask", "diagnostics_fault_status",
                 started=now - timedelta(seconds=60), completed=now - timedelta(seconds=50),
                 blocks=fault_blocks(now))
    plan = queries.extended_diagnostics(DEVICE)["plans"]["fault_status"]
    assert plan["coverage"]["capability_known"] is False
    assert plan["coverage"]["state"] == "capability_unknown"
    assert plan["coverage"]["supported_words"] == 0
    assert plan["coverage"]["acquired_words"] == 0
    assert all(block["state"] == "capability_unknown"
               for block in plan["coverage"]["blocks"])


@pytest.mark.parametrize("age_s,overdue,stale", [
    (240, False, False), (488, True, False), (690, True, True)])
def test_freshness_distinguishes_target_age_and_staleness(tmp_path, age_s, overdue, stale):
    now = datetime.now(timezone.utc)
    store = Store(tmp_path / "freshness.sqlite")
    add_snapshot(store, f"bms-{age_s}", "diagnostics_bms",
                 started=now - timedelta(seconds=age_s + 10),
                 completed=now - timedelta(seconds=age_s),
                 blocks=[("bms_system_mask", 0x9000, 4, (0, 1, 4095, 65535), "success", 0)])
    queries = EvidenceQueries(str(tmp_path / "freshness.sqlite"))
    plan = queries.extended_diagnostics(DEVICE)["plans"]["bms"]
    store.close()
    assert plan["interval_s"] == 300
    assert plan["overdue"] is overdue
    assert plan["stale"] is stale


def test_runtime_block_carries_versioned_time_of_day_candidate(store, queries):
    now = datetime.now(timezone.utc)
    runtime_value = {"block": "runtime", "address": 0x0426, "count": 6, "kind": "system",
                     "fields": {"generation_time_today": {
                         "parameter_id": "generation_time_today", "address": 0x0426,
                         "value": 887, "unit": "min", "raw_words": [887], "scale": 1,
                         "data_type": "U16", "semantic_status": "documented_unverified"}}}
    add_snapshot(store, "system-1", "diagnostics_system",
                 started=now - timedelta(seconds=30), completed=now - timedelta(seconds=20),
                 blocks=[("runtime", 0x0426, 6, (887, 0, 4406, 0, 5641, 477), "success",
                          runtime_value)])
    plan = queries.extended_diagnostics(DEVICE)["plans"]["system"]
    block = next(block for block in plan["blocks"] if block["parameter_id"] == "runtime")
    candidate = block["interpretations"]["generation_time_today"]
    assert candidate["value"] == "14:47"
    assert candidate["minutes_since_midnight"] == 887
    assert candidate["status"] == "observed_candidate_not_validated"
    assert candidate["decoder_version"] == "inverter-time-of-day/1"
    # The documented field value and unit are preserved unchanged.
    assert block["value"]["fields"]["generation_time_today"]["value"] == 887
    assert block["value"]["fields"]["generation_time_today"]["unit"] == "min"


def test_time_of_day_candidate_rejects_out_of_range_raw_words():
    assert interpret_system_time_of_day([0])["value"] == "00:00"
    assert interpret_system_time_of_day([1439])["value"] == "23:59"
    assert interpret_system_time_of_day([1440]) is None
    assert interpret_system_time_of_day([]) is None
    assert interpret_system_time_of_day(None) is None
