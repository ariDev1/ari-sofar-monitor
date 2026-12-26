"""Phase 8.2D STG-02/STG-03/STG-05 synthetic event/System Log tests.

All fixtures are isolated temporary files/databases and fake remote clients.
No production config, database, service, serial port, gateway or device is
accessed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

import pytest

import ari_sofar.control.system_log as system_log
from ari_sofar.control.system_log import (
    SystemLogRecorder, SystemLogService, SystemLogStore, make_event,
)
import ari_sofar.ems_controller.events as events_module
from ari_sofar.ems_controller.events import EventLog


def _valid_rows(path: Path) -> list[dict]:
    rows = []
    for line in path.read_bytes().split(b"\n"):
        if not line:
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(row, dict) and isinstance(row.get("sequence"), int):
            rows.append(row)
    return rows


def test_event_log_truncated_tail_repair_reports_corruption_and_continues_chain(
        tmp_path):
    log = EventLog(tmp_path / "events", max_bytes=32_768, max_files=4,
                   fsync=False)
    first = log.append("first", details={"index": 1})
    second = log.append("second", details={"index": 2})
    active = log._segments()[-1]
    # Simulate a crash leaving an incomplete line without a newline.  Even
    # bytes that would parse as JSON are not committed without the newline.
    partial = b'{"contract":"partial","sequence":3,"event":"partial'
    with active.open("ab") as stream:
        stream.write(partial)
    reloaded = EventLog(tmp_path / "events", max_bytes=32_768, max_files=4,
                        fsync=False)
    assert reloaded.sequence == second["sequence"]
    assert reloaded.last_hash == second["hash"]
    status = reloaded.recovery_report
    assert status["corruption_detected"] is True
    assert status["pending_tail_corruption"] is True
    assert status["pending_tail_kind"] == "partial"
    assert status["pending_tail_bytes"] == len(partial)
    assert status["skipped_corrupt_lines"] >= 1
    assert status["skipped_corrupt_bytes"] >= len(partial)

    created = reloaded.append("after_partial", details={"index": 3})
    assert created["sequence"] == second["sequence"] + 1
    assert created["prev_hash"] == second["hash"]
    status = reloaded.recovery_report
    assert status["truncated_tail_repaired"] is True
    assert status["truncated_tail_bytes"] >= len(partial)
    assert status["pending_tail_corruption"] is False
    # The new event must be a clean standalone line, not concatenated onto the
    # truncated tail, and must verify against the hash chain.
    raw = active.read_bytes()
    assert raw.endswith(b"\n")
    lines = [line for line in raw.split(b"\n") if line]
    assert lines[-1] == json.dumps(
        created, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("utf-8")
    assert len(_valid_rows(active)) == 3
    rows = reloaded.read(limit=10, after_sequence=0)
    assert [row["sequence"] for row in rows] == [1, 2, 3]
    assert rows[-1]["prev_hash"] == rows[-2]["hash"]


def test_event_log_corrupt_last_segment_without_valid_row_restores_older_head(
        tmp_path):
    directory = tmp_path / "events"
    log = EventLog(directory, max_bytes=32_768, max_files=4, fsync=False)
    first = log.append("one")
    second = log.append("two")
    # Newest segment contains only corrupt lines (no valid row).  The chain
    # head must still come from the older valid segment.
    corrupt_segment = directory / "events-000002.jsonl"
    corrupt_segment.write_bytes(b"not-json\n{\"sequence\":\"bad\"}\n")
    corrupt_segment.chmod(0o600)
    # A third empty segment also contains no valid row.
    empty_segment = directory / "events-000003.jsonl"
    empty_segment.write_bytes(b"")
    empty_segment.chmod(0o600)

    reloaded = EventLog(directory, max_bytes=32_768, max_files=4, fsync=False)
    assert reloaded.sequence == second["sequence"]
    assert reloaded.last_hash == second["hash"]
    status = reloaded.recovery_report
    assert status["corruption_detected"] is True
    assert status["skipped_corrupt_lines"] >= 2
    assert status["skipped_corrupt_bytes"] > 0

    # Active oldest-index segment is empty; append continues cleanly into it.
    new_record = reloaded.append("three")
    third_sequence = second["sequence"] + 1
    assert new_record["sequence"] == third_sequence
    assert new_record["prev_hash"] == second["hash"]
    assert new_record["prev_hash"] == reloaded.read(
        limit=1, before_sequence=new_record["sequence"])[0]["hash"]
    assert [row["sequence"] for row in reloaded.read(
        limit=10, after_sequence=0)] == [1, 2, third_sequence]


def test_event_log_corrupt_tail_rotates_to_new_segment_preserving_evidence(
        tmp_path):
    directory = tmp_path / "events"
    log = EventLog(directory, max_bytes=32_768, max_files=6, fsync=False)
    first = log.append("one")
    second = log.append("two")
    active = log._segments()[-1]
    with active.open("ab") as stream:
        stream.write(b"not-json\n{\"sequence\": 99, \"bad\": true}\n")
    original_corrupt = active.read_bytes()
    reloaded = EventLog(directory, max_bytes=32_768, max_files=6, fsync=False)
    assert reloaded.sequence == second["sequence"]
    assert reloaded.last_hash == second["hash"]
    status = reloaded.recovery_report
    assert status["pending_tail_kind"] == "corrupt_complete"
    assert status["skipped_corrupt_lines"] >= 2

    created = reloaded.append("after_corrupt")
    assert created["sequence"] == second["sequence"] + 1
    assert created["prev_hash"] == second["hash"]
    status = reloaded.recovery_report
    assert status["corrupt_tail_segment_rotated"] is True
    assert status["corrupt_tail_new_segments"] >= 1
    assert status["new_segments_created"] >= 1
    # Complete corrupt lines are preserved in the old segment rather than
    # silently deleted, while the new event lives in a fresh clean segment.
    assert active.read_bytes() == original_corrupt
    segments = reloaded._segments()
    assert len(segments) == 2
    assert segments[-1].name != active.name
    assert segments[-1].read_bytes().endswith(b"\n")
    assert _valid_rows(segments[-1])[-1]["sequence"] == created["sequence"]
    assert [row["sequence"] for row in reloaded.read(
        limit=10, after_sequence=0)] == [1, 2, created["sequence"]]
    assert first["hash"] == second["prev_hash"]


def test_event_log_short_write_loop_appends_complete_record(
        tmp_path, monkeypatch):
    real_write = os.write
    calls = {"count": 0}

    def short_write(fd, data):
        calls["count"] += 1
        chunk = bytes(data)[:7]
        return real_write(fd, chunk)

    monkeypatch.setattr(events_module.os, "write", short_write)
    log = EventLog(tmp_path / "events", max_bytes=32_768, max_files=4,
                   fsync=False)
    record = log.append("short_write_event", details={"payload": "x" * 80})
    assert calls["count"] > 1
    assert log.sequence == 1
    assert log.last_hash == record["hash"]
    rows = log.read(limit=10, after_sequence=0)
    assert len(rows) == 1 and rows[0]["event"] == "short_write_event"
    assert rows[0]["details"] == {"payload": "x" * 80}
    assert log._segments()[-1].read_bytes().endswith(b"\n")


def test_event_log_rotation_crash_injection_preserves_old_segments(
        tmp_path, monkeypatch):
    real_write = os.write
    directory = tmp_path / "events"
    log = EventLog(directory, max_bytes=260, max_files=2, fsync=True)
    padding = "p" * 120
    # Fill until rotation has produced exactly max_files full segments.
    for index in range(20):
        log.append("rotation_fill", details={"index": index, "p": padding})
        if len(log._segments()) == 2 and \
                log._segments()[-1].stat().st_size > 150:
            break
    segments_before = log._segments()
    assert len(segments_before) == 2
    snapshot = {path.name: path.read_bytes() for path in segments_before}
    sequence_before = log.sequence
    hash_before = log.last_hash

    def failing_write(fd, data):
        raise OSError("synthetic disk-full write failure")

    monkeypatch.setattr(events_module.os, "write", failing_write)
    with pytest.raises(OSError):
        log.append("must_not_appear", details={"p": padding * 4})
    assert log.sequence == sequence_before
    assert log.last_hash == hash_before
    assert [path.name for path in log._segments()] == [
        path.name for path in segments_before]
    for path in segments_before:
        assert path.read_bytes() == snapshot[path.name]
    assert all(row["event"] != "must_not_appear"
               for path in segments_before for row in _valid_rows(path))
    with pytest.raises(OSError):
        log.append("must_not_appear_2", details={"p": padding * 4})
    assert sorted(path.name for path in log._segments()) == sorted(snapshot)
    assert all(path.read_bytes() == snapshot[path.name]
               for path in log._segments())

    # Once writes succeed again, rotation happens only after the new segment
    # is durable and the retained file count stays bounded.
    monkeypatch.setattr(events_module.os, "write", real_write)
    created = log.append("after_recovery", details={"p": padding * 4})
    assert created["sequence"] == sequence_before + 1
    assert created["prev_hash"] == hash_before
    assert len(log._segments()) <= 2
    retained = [row for path in log._segments()
                for row in _valid_rows(path)]
    assert any(row["sequence"] == created["sequence"] for row in retained)
    assert any(row["sequence"] == sequence_before for row in retained)


def test_system_log_recorder_retries_transient_initial_open_without_restart(
        tmp_path, monkeypatch):
    real_store = SystemLogStore

    class FlakyStore(real_store):
        attempts = 0

        def __init__(self, path, *, read_only=False):
            if not read_only:
                type(self).attempts += 1
                if type(self).attempts == 1:
                    raise sqlite3.OperationalError(
                        "synthetic transient open failure")
            super().__init__(path, read_only=read_only)

    monkeypatch.setattr(system_log, "SystemLogStore", FlakyStore)
    messages = []
    path = tmp_path / "system-log.sqlite"
    recorder = SystemLogRecorder(path, on_message=messages.append)
    first = make_event(
        event_type="during_outage", message="During transient open failure",
        category="system", severity="ERROR", source="Application")
    try:
        recorder.record(first)
        assert recorder.flush(3.0)
        health = recorder.health()
        assert health["store_available"] is False
        assert health["store_state"] == "open_failed"
        assert health["storage_error"]
        assert health["store_open_failures"] == 1
        assert health["store_next_retry_in_s"] is not None
        assert health["dropped_events"] >= 1
        assert health["dropped_storage_events"] >= 1
        assert "store_unavailable" in (health["last_dropped_reason"] or "")
        assert any(message.get("type") == "health" for message in messages)
        assert any(
            message.get("type") == "health" and
            message.get("health", {}).get("dropped_events", 0) >= 1
            for message in messages)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and \
                not recorder.health()["store_available"]:
            time.sleep(0.02)
        recovered = recorder.health()
        assert recovered["store_available"] is True
        assert recovered["store_state"] == "available"
        assert recovered["storage_error"] is None
        assert recovered["store_open_failures"] == 1
        assert recovered["store_open_retries"] >= 1
        assert recovered["store_recovery_count"] >= 1
        assert recovered["recovery_count"] >= 1
        assert any(
            message.get("type") == "health" and
            message.get("health", {}).get("store_available") is True
            for message in messages)

        second = make_event(
            event_type="after_recovery", message="After open recovery",
            category="system", severity="INFO", source="Application")
        recorder.record(second)
        assert recorder.flush(3.0)
        store = real_store(path, read_only=True)
        try:
            events, _truncated = store.list_events(limit=50)
        finally:
            store.close()
        event_types = [event["event_type"] for event in events]
        assert "after_recovery" in event_types
        assert "during_outage" not in event_types
    finally:
        recorder.close()


def test_system_log_recorder_counts_append_failures_drops_and_recovers(
        tmp_path, monkeypatch):
    original_append = SystemLogStore.append_event
    state = {"fail": True}

    def flaky_append(self, event):
        if state["fail"]:
            state["fail"] = False
            raise sqlite3.OperationalError("synthetic disk write failure")
        return original_append(self, event)

    monkeypatch.setattr(SystemLogStore, "append_event", flaky_append)
    messages = []
    path = tmp_path / "append-failure.sqlite"
    recorder = SystemLogRecorder(path, on_message=messages.append)
    first = make_event(
        event_type="dropped_event", message="Dropped on append failure",
        category="system", severity="ERROR", source="Application")
    second = make_event(
        event_type="recovered_event", message="Written after recovery",
        category="system", severity="INFO", source="Application")
    try:
        recorder.record(first)
        assert recorder.flush(3.0)
        health = recorder.health()
        assert health["dropped_events"] >= 1
        assert health["dropped_storage_events"] >= 1
        assert "synthetic disk write failure" in (health["storage_error"] or "")
        assert "synthetic disk write failure" in (
            health["last_dropped_reason"] or "")
        assert health["store_state"] == "degraded"
        assert health["store_available"] is False
        assert any(
            message.get("type") == "health" and
            message.get("health", {}).get("dropped_events", 0) >= 1 and
            message.get("health", {}).get("store_available") is False
            for message in messages)

        recorder.record(second)
        assert recorder.flush(3.0)
        recovered = recorder.health()
        assert recovered["storage_error"] is None
        assert recovered["store_state"] == "available"
        assert recovered["store_available"] is True
        assert recovered["store_recovery_count"] >= 1
        assert recovered["dropped_events"] >= 1
        assert any(
            message.get("type") == "health" and
            message.get("health", {}).get("store_state") == "available"
            for message in messages)

        store = SystemLogStore(path, read_only=True)
        try:
            events, _truncated = store.list_events(limit=50)
        finally:
            store.close()
        event_types = [event["event_type"] for event in events]
        assert "recovered_event" in event_types
        assert "dropped_event" not in event_types
    finally:
        recorder.close()


class _PagedSnapshotClient:
    rows: list[dict] = []
    calls: list[dict] = []

    def __init__(self, *args, **kwargs):
        pass

    def fetch_events(self, *, limit=1000, after_sequence=None,
                     before_sequence=None, newest_first=False):
        type(self).calls.append({
            "limit": limit, "after_sequence": after_sequence,
            "before_sequence": before_sequence,
            "newest_first": newest_first,
        })
        selected = [
            row for row in type(self).rows
            if (after_sequence is None or row["sequence"] > after_sequence)
            and (before_sequence is None or row["sequence"] < before_sequence)
        ]
        selected.sort(key=lambda row: row["sequence"])
        if after_sequence is not None and not newest_first:
            selected = selected[:limit]
        else:
            selected = selected[-limit:]
            if newest_first:
                selected.reverse()
        return {
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "read_only": True,
            "count": len(selected),
            "events": selected,
            "retained_cursor": {
                "after_sequence": after_sequence,
                "before_sequence": before_sequence,
                "newest_first": bool(newest_first),
                "bounded_limit": min(max(1, limit), 1000),
            },
        }

    def close(self):
        pass


class _PagedEmsProxy:
    config = SimpleNamespace(enabled=True)
    rows: list[dict] = []
    calls: list[dict] = []

    def events_payload(self, *, limit=50, after_sequence=None,
                       before_sequence=None, newest_first=False):
        type(self).calls.append({
            "limit": limit, "after_sequence": after_sequence,
            "before_sequence": before_sequence,
            "newest_first": bool(newest_first),
        })
        selected = [
            row for row in type(self).rows
            if (after_sequence is None or row["sequence"] > after_sequence)
            and (before_sequence is None or row["sequence"] < before_sequence)
        ]
        selected.sort(key=lambda row: row["sequence"])
        if after_sequence is not None and not newest_first:
            selected = selected[:limit]
        else:
            selected = selected[-limit:]
            if newest_first:
                selected.reverse()
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "online": True,
            "error": None,
            "events": selected,
            "count": len(selected),
            "storage_bytes": 4096,
            "retained_cursor": {
                "after_sequence": after_sequence,
                "before_sequence": before_sequence,
                "newest_first": bool(newest_first),
                "bounded_limit": min(max(1, limit), 1000),
            },
        }


def _remote_rows(sequences, *, base_sequence_gap=False):
    base = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    rows = []
    for sequence in sequences:
        rows.append({
            "contract": "ari_sofar_local_acquisition_snapshot_v1",
            "service_version": "test",
            "sequence": sequence,
            "timestamp": (base + timedelta(seconds=sequence)).isoformat(),
            "event": "local_acquisition_observed",
            "severity": "info",
            "hash": f"{sequence:064x}",
            "prev_hash": f"{max(0, sequence - 1):064x}",
            "details": {"index": sequence},
        })
    return rows


@pytest.fixture
def paged_remote_service(tmp_path, monkeypatch):
    _PagedSnapshotClient.rows = []
    _PagedSnapshotClient.calls = []
    _PagedEmsProxy.rows = []
    _PagedEmsProxy.calls = []
    monkeypatch.setattr(
        "ari_sofar.local_acquisition.client.SnapshotClient",
        _PagedSnapshotClient)
    monkeypatch.setattr(
        system_log, "_local_snapshot_interface_for_events",
        lambda _device: SimpleNamespace(
            token_file="/synthetic/token", address="127.0.0.1",
            port=18082, use_tls=False, ca_file=None,
            network_timeout_s=1.0))
    service = SystemLogService(tmp_path / "system-log.sqlite")
    device = SimpleNamespace(id="inverter_home", name="ARI")
    runtime = SimpleNamespace(
        settings=SimpleNamespace(devices=(device,)),
        system_log_subscribers={object()},
        ems_controller_proxy=_PagedEmsProxy(),
    )
    return service, runtime


def test_remote_on_demand_multi_page_recovery_above_2000_events(
        paged_remote_service):
    service, runtime = paged_remote_service
    sequences = list(range(1, 2501))
    _PagedSnapshotClient.rows = _remote_rows(sequences)
    # EMS source pages independently as well.
    _PagedEmsProxy.rows = _remote_rows(list(range(1, 1201)))
    events, statuses = service.remote_events(runtime, force=True)
    local_status = next(
        status for status in statuses
        if status["source"] == "omarchy_local_acquisition")
    ems_status = next(
        status for status in statuses if status["source"] == "ems_controller")
    assert local_status["event_count"] == 2500
    assert ems_status["event_count"] == 1200
    assert local_status["pagination"]["pages_fetched"] == 4
    assert local_status["pagination"]["complete"] is True
    assert local_status["truncated_by_limit"] is False
    assert ems_status["pagination"]["pages_fetched"] == 3
    assert ems_status["pagination"]["complete"] is True
    assert ems_status["truncated_by_limit"] is False
    local_calls = [call for call in _PagedSnapshotClient.calls]
    assert local_calls[0]["after_sequence"] is None
    assert local_calls[0]["before_sequence"] is None
    assert [call["after_sequence"] for call in local_calls[1:]] == [
        0, 1000, 2000]
    assert all(call["limit"] == 1000 for call in local_calls)
    assert ems_status["pagination"]["cursor_field"] == "after_sequence"
    local_events = [
        event for event in events
        if event["event_id"].startswith("omarchy_local_acquisition:")
    ]
    assert len(local_events) == 2500
    assert [event["metadata"]["remote_sequence"] for event in local_events] == \
        sequences
    assert len({event["event_id"] for event in local_events}) == len(local_events)
    # Order/hash/provenance preserved across page boundaries.
    boundary = next(event for event in local_events
                    if event["metadata"]["remote_sequence"] == 1001)
    assert boundary["metadata"]["remote_hash"] == f"{1001:064x}"
    assert boundary["metadata"]["remote_prev_hash"] == f"{1000:064x}"
    assert boundary["details"]["remote_details"]["index"] == 1001
    assert all(
        first["metadata"]["remote_hash"] == second["metadata"]["remote_prev_hash"]
        for first, second in zip(local_events, local_events[1:]))
    # Exports / projected metadata label RAM-only reception metadata.
    assert local_status["reception_metadata_persistence"] == \
        "ram_only_between_viewer_restarts"
    assert local_status["projection_cache_persistence"] == \
        "ram_only_between_viewer_restarts"
    assert local_events[0]["metadata"]["reception_metadata_persistence"] == \
        "ram_only_between_viewer_restarts"
    assert "RAM-only" in local_status["note"]
    # Cached query does not refetch within TTL.
    calls_before = len(_PagedSnapshotClient.calls)
    cached_events, _cached_statuses = service.remote_events(runtime)
    assert len(cached_events) == len(events)
    assert len(_PagedSnapshotClient.calls) == calls_before


def test_remote_on_demand_truncated_cap_and_gap_are_explicit(
        paged_remote_service, monkeypatch):
    service, runtime = paged_remote_service
    monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_PAGE_LIMIT", 500)
    monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_MAX_PAGES", 2)
    monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_MAX_EVENTS", 5000)
    # Sequence 1201..1220 are missing (gap) within the newest retrieved page.
    sequences = [seq for seq in range(1, 1501) if not 1201 <= seq <= 1220]
    _PagedSnapshotClient.rows = _remote_rows(sequences)
    _PagedEmsProxy.rows = []
    _events, statuses = service.remote_events(runtime, force=True)
    status = next(item for item in statuses
                  if item["source"] == "omarchy_local_acquisition")
    assert status["truncated_by_limit"] is True
    assert status["pagination"]["complete"] is False
    assert status["pagination"]["truncated_reason"] == "page_cap"
    assert status["pagination"]["pages_fetched"] == 2
    assert status["event_count"] == 1000
    assert status["sequence_gaps"]
    assert {"after_sequence": 1200, "before_sequence": 1221,
            "missing_count": 20} in status["sequence_gaps"]


def test_remote_delta_reconnect_catch_up_and_ram_only_status(
        paged_remote_service):
    service, runtime = paged_remote_service
    _PagedSnapshotClient.rows = _remote_rows(list(range(1, 6)))
    _PagedEmsProxy.rows = []
    assert service.poll_remote_events(runtime, force=True) == []
    # Viewer reconnect/outage catch-up: more than 1000 new events are fetched
    # across bounded delta pages without duplicate IDs.
    _PagedSnapshotClient.rows = _remote_rows(list(range(1, 1206)))
    events = service.poll_remote_events(runtime, force=True)
    local_events = [
        event for event in events
        if event["event_id"].startswith("omarchy_local_acquisition:")
    ]
    assert [event["metadata"]["remote_sequence"] for event in local_events] == \
        list(range(6, 1206))
    assert len({event["event_id"] for event in local_events}) == 1200
    delta_calls = [call for call in _PagedSnapshotClient.calls
                   if call["after_sequence"] is not None]
    assert delta_calls[0]["limit"] == 500
    assert delta_calls[0]["after_sequence"] == 5
    # Status from the merged stream state labels the RAM-only persistence
    # limitation and the delta catch-up metadata.
    _events, statuses = service.remote_events(runtime, force=True)
    status = next(item for item in statuses
                  if item["source"] == "omarchy_local_acquisition")
    assert status["reception_metadata_persistence"] == \
        "ram_only_between_viewer_restarts"
    assert status["stream_state_persistence"] == \
        "ram_only_between_viewer_restarts"
    assert status["stream_cursor_sequence"] == 1205
    assert "RAM-only" in status["note"]

def test_event_log_rejects_forged_hash_and_restores_previous_valid_head(
        tmp_path):
    log = EventLog(tmp_path / "events", fsync=False)
    first = log.append("first", details={"index": 1})
    active = log._segments()[-1]
    forged = {
        "contract": "ari_sofar_ems_controller_shadow_v1",
        "sequence": 2,
        "event": "forged",
        "hash": "not-a-real-hash",
        "prev_hash": first["hash"],
    }
    with active.open("ab") as stream:
        stream.write(json.dumps(forged).encode("utf-8") + b"\n")
    reloaded = EventLog(tmp_path / "events", fsync=False)
    assert reloaded.sequence == first["sequence"]
    assert reloaded.last_hash == first["hash"]
    assert reloaded.recovery_report["corruption_detected"] is True
    assert reloaded.recovery_report["skipped_corrupt_lines"] >= 1
    new = reloaded.append("after_forged")
    assert new["sequence"] == first["sequence"] + 1
    assert new["prev_hash"] == first["hash"]
    assert [row["sequence"] for row in reloaded.read(limit=10, after_sequence=0)] == [
        1, 2]
    assert all(row["event"] != "forged"
               for row in reloaded.read(limit=10, after_sequence=0))


def test_remote_on_demand_exact_event_cap_probe_and_page_overlap(
        tmp_path, monkeypatch):
    from ari_sofar.control.system_log import SystemLogService

    service = SystemLogService(tmp_path / "system-log.sqlite")
    try:
        # Exact event cap with no further rows: confirmation probe yields
        # complete=true instead of a false truncation report.
        monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_PAGE_LIMIT", 4)
        monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_MAX_EVENTS", 8)
        monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_MAX_PAGES", 4)
        calls = []

        def exact_fetcher(*, after_sequence, before_sequence, limit):
            calls.append((after_sequence, limit))
            values = [
                {"sequence": seq, "event": "evt"}
                for seq in range(1, 9)
            ]
            if after_sequence is None:
                return values[-limit:]
            selected = [row for row in values
                        if row["sequence"] > after_sequence]
            return selected[:limit]

        rows, pagination = service._collect_retained_pages(
            fetcher=exact_fetcher)
        assert [row["sequence"] for row in rows] == list(range(1, 9))
        assert pagination["complete"] is True
        assert pagination["truncated_reason"] is None
        assert pagination["probe_fetched"] is True

        # Page cap that already overlaps the oldest initial-page sequence is
        # complete, not falsely marked page_cap.
        monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_PAGE_LIMIT", 2)
        monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_MAX_EVENTS", 100)
        monkeypatch.setattr(system_log, "REMOTE_ONDEMAND_MAX_PAGES", 3)
        calls.clear()

        def overlap_fetcher(*, after_sequence, before_sequence, limit):
            calls.append((after_sequence, limit))
            values = [
                {"sequence": seq, "event": "evt"}
                for seq in range(1, 5)
            ]
            if after_sequence is None:
                return values[-limit:]
            selected = [row for row in values
                        if row["sequence"] > after_sequence]
            return selected[:limit]

        rows, pagination = service._collect_retained_pages(
            fetcher=overlap_fetcher)
        assert [row["sequence"] for row in rows] == [1, 2, 3, 4]
        assert pagination["complete"] is True
    finally:
        service.close()

def test_system_log_audit_sources_report_unavailable_on_missing_sidecar(tmp_path):
    from ari_sofar.control.system_log import (
        _load_audit_events_with_status, _audit_path,
    )

    measurement = tmp_path / "measurement.sqlite"
    runtime = SimpleNamespace(
        queries=SimpleNamespace(path=str(measurement)),
        settings=SimpleNamespace(devices=(
            SimpleNamespace(id="inverter_home", name="ARI"),)),
        ems_config=None)
    audit_path = _audit_path(runtime)
    live = tmp_path / "live-audit.sqlite"
    connection = sqlite3.connect(live)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute(
            "CREATE TABLE control_sessions(session_id TEXT PRIMARY KEY)")
        connection.execute(
            "INSERT INTO control_sessions VALUES('s1')")
        connection.commit()
        wal = Path(str(live) + "-wal")
        assert wal.is_file()
        audit_path.write_bytes(live.read_bytes())
        Path(str(audit_path) + "-wal").write_bytes(wal.read_bytes())
    finally:
        connection.close()
    for suffix in ("-wal", "-shm"):
        Path(str(live) + suffix).unlink(missing_ok=True)
    before = sorted(path.name for path in tmp_path.iterdir() if path.is_file())
    events, error = _load_audit_events_with_status(
        runtime, [{"id": "inverter_home", "name": "ARI"}], None, None)
    assert events == []
    assert error and "wal_database_shm_sidecar_absent" in error
    assert not Path(str(audit_path) + "-shm").exists()
    assert sorted(path.name for path in tmp_path.iterdir()
                  if path.is_file()) == before
