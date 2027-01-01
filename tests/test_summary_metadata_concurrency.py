"""Deterministic SummaryStore metadata concurrency regressions.

These tests pause real SQLite writer/prune transactions at controlled points,
issue concurrent status requests, and inspect the SQLite SQL trace to prove that
ordinary status polling never performs full-table summary metadata scans.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import threading
import time

import pytest

from ari_sofar.local_acquisition.ram_first import SummaryStore


def _row(bucket, channel, value=1.0):
    return {
        "device_id": "inverter_home",
        "bucket_start": bucket.isoformat(),
        "channel": channel,
        "unit": "W",
        "value": value,
        "min_value": value,
        "max_value": value,
        "first_value": value,
        "last_value": value,
        "sample_count": 60,
        "covered_seconds": 60.0,
        "expected_seconds": 60.0,
        "gap_count": 0,
        "quality": "complete",
        "delta_wh": None,
        "first_seen_at": bucket.isoformat(),
        "last_seen_at": (bucket + timedelta(seconds=60)).isoformat(),
        "delta_start_at": bucket.isoformat(),
        "delta_end_at": (bucket + timedelta(seconds=60)).isoformat(),
        "integration_basis": "exact",
        "quality_details": {},
        "max_gap_s": 1.0,
    }


def _is_full_table_metadata_scan(sql: str) -> bool:
    normalized = " ".join(str(sql).split())
    return (
        "SELECT resolution, COUNT(*) FROM summary_rows GROUP BY resolution" in normalized
        or "SELECT MIN(bucket_start), MAX(bucket_start) FROM summary_rows" in normalized
    )


class _SqlTrace:
    def __init__(self):
        self._lock = threading.Lock()
        self.statements: list[str] = []
        self.metadata_scans: list[str] = []

    def __call__(self, sql):
        with self._lock:
            self.statements.append(str(sql))
            if _is_full_table_metadata_scan(str(sql)):
                self.metadata_scans.append(" ".join(str(sql).split()))


def _concurrent_status(store, *, workers=4, iterations=20):
    results = []
    errors = []
    barrier = threading.Barrier(workers)
    lock = threading.Lock()

    def worker():
        try:
            barrier.wait(timeout=5.0)
            out = [store.status() for _ in range(iterations)]
            with lock:
                results.extend(out)
        except BaseException as exc:  # pragma: no cover - assertion aid
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    start = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)
    elapsed = time.perf_counter() - start
    assert all(not thread.is_alive() for thread in threads), "status polling blocked"
    assert not errors, errors
    assert len(results) == workers * iterations
    return results, elapsed


def test_prune_uses_bucket_index_not_full_table_scan(tmp_path):
    path = tmp_path / "summaries.sqlite3"
    store = SummaryStore(path, device_id="inverter_home",
                         minute_retention_days=1, hour_retention_days=1,
                         day_retention_days=1)
    base = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    try:
        store.write_minute([
            _row(base - timedelta(days=2), "old"),
            _row(base, "current"),
        ])
        plan = store.db.execute(
            """EXPLAIN QUERY PLAN DELETE FROM summary_rows
               WHERE device_id=? AND resolution=? AND bucket_start<?""",
            ("inverter_home", "minute", base.isoformat())).fetchall()
        plan_text = " ".join(str(row[3]) for row in plan)
        assert "SCAN summary_rows" not in plan_text
        assert "SEARCH summary_rows" in plan_text
        removed = store.prune(base + timedelta(days=1))
        # Old minute/hour/day rows are removed; current rows remain and
        # metadata matches.
        assert removed == 3
        status = store.status()
        assert status["counts"] == {
            "minute": 1, "hour": 1, "day": 1}
        assert status["oldest_recorded_at"] == base.isoformat()
        assert status["newest_recorded_at"] == base.isoformat()
    finally:
        store.close()


def test_status_polling_is_synced_with_insert_commit_and_prune_without_scans(
        tmp_path):
    path = tmp_path / "summaries.sqlite3"
    store = SummaryStore(path, device_id="inverter_home",
                         minute_retention_days=1, hour_retention_days=10,
                         day_retention_days=10)
    base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    day_start = base.replace(hour=0, minute=0, second=0, microsecond=0)
    hour_start = base.replace(minute=0, second=0, microsecond=0)
    trace = _SqlTrace()
    try:
        store.write_minute([_row(base, "initial")])
        assert store.status()["counts"] == {
            "minute": 1, "hour": 1, "day": 1}
        store.db.set_trace_callback(trace)

        # 1. Concurrent status during an open insertion transaction.
        insert_entered = threading.Event()
        insert_release = threading.Event()
        original_insert = store._insert_minute_row
        first_insert = {"done": False}

        def blocking_insert(row):
            original_insert(row)
            if not first_insert["done"]:
                first_insert["done"] = True
                insert_entered.set()
                assert insert_release.wait(timeout=5.0)

        store._insert_minute_row = blocking_insert
        insert_errors = []

        def insert_writer():
            try:
                store.write_minute([
                    _row(base + timedelta(minutes=1), f"insert{i}")
                    for i in range(10)
                ])
            except BaseException as exc:  # pragma: no cover - assertion aid
                insert_errors.append(exc)

        writer = threading.Thread(target=insert_writer)
        writer.start()
        assert insert_entered.wait(timeout=5.0)
        results, elapsed = _concurrent_status(store)
        # Status returns the last committed snapshot immediately while the
        # transaction is uncommitted, without touching the SQLite connection.
        assert elapsed < 2.0
        assert all(item["counts"] == {
            "minute": 1, "hour": 1, "day": 1} for item in results)
        assert all(item["available"] is True for item in results)
        assert trace.metadata_scans == []
        insert_release.set()
        writer.join(timeout=5.0)
        assert not writer.is_alive() and not insert_errors
        del store._insert_minute_row
        status = store.status()
        assert status["counts"] == {
            "minute": 11, "hour": 11, "day": 11}
        assert status["oldest_recorded_at"] == day_start.isoformat()
        assert status["newest_recorded_at"] == (
            base + timedelta(minutes=1)).isoformat()
        assert trace.metadata_scans == []

        # 2. Concurrent status during the actual COMMIT phase.
        commit_entered = threading.Event()
        commit_release = threading.Event()
        pause_commit = threading.Event()
        pause_commit.set()

        def traced(sql):
            trace(sql)
            normalized = " ".join(str(sql).split())
            if normalized == "COMMIT" and pause_commit.is_set():
                pause_commit.clear()
                commit_entered.set()
                assert commit_release.wait(timeout=5.0)

        store.db.set_trace_callback(traced)
        commit_errors = []

        def commit_writer():
            try:
                store.write_minute([
                    _row(base + timedelta(minutes=2), f"commit{i}")
                    for i in range(5)
                ])
            except BaseException as exc:  # pragma: no cover - assertion aid
                commit_errors.append(exc)

        writer = threading.Thread(target=commit_writer)
        writer.start()
        assert commit_entered.wait(timeout=5.0)
        results, elapsed = _concurrent_status(store)
        assert elapsed < 2.0
        assert all(item["counts"] == {
            "minute": 11, "hour": 11, "day": 11} for item in results)
        assert trace.metadata_scans == []
        commit_release.set()
        writer.join(timeout=5.0)
        assert not writer.is_alive() and not commit_errors
        status = store.status()
        assert status["counts"] == {
            "minute": 16, "hour": 16, "day": 16}
        assert status["newest_recorded_at"] == (
            base + timedelta(minutes=2)).isoformat()
        assert trace.metadata_scans == []

        # 3a. Failed prune transaction must leave metadata unchanged.
        original_bounds = store._recompute_bounds_after_prune_locked

        def failing_bounds():
            raise sqlite3.OperationalError("synthetic prune failure")

        store._recompute_bounds_after_prune_locked = failing_bounds
        assert store.prune(base + timedelta(days=2)) == 0
        del store._recompute_bounds_after_prune_locked
        status = store.status()
        assert status["counts"] == {
            "minute": 16, "hour": 16, "day": 16}
        assert status["oldest_recorded_at"] == day_start.isoformat()
        assert status["newest_recorded_at"] == (
            base + timedelta(minutes=2)).isoformat()
        assert trace.metadata_scans == []

        # 3b. Concurrent status while pruning DELETE/bounds work is uncommitted.
        prune_entered = threading.Event()
        prune_release = threading.Event()

        def blocking_bounds():
            prune_entered.set()
            assert prune_release.wait(timeout=5.0)
            return original_bounds()

        store._recompute_bounds_after_prune_locked = blocking_bounds
        prune_result = {}

        def pruner():
            prune_result["removed"] = store.prune(base + timedelta(days=2))

        writer = threading.Thread(target=pruner)
        writer.start()
        assert prune_entered.wait(timeout=5.0)
        results, elapsed = _concurrent_status(store)
        assert elapsed < 2.0
        assert all(item["counts"] == {
            "minute": 16, "hour": 16, "day": 16} for item in results)
        assert trace.metadata_scans == []
        prune_release.set()
        writer.join(timeout=5.0)
        assert not writer.is_alive()
        del store._recompute_bounds_after_prune_locked
        assert prune_result["removed"] == 16
        status = store.status()
        assert status["counts"] == {
            "minute": 0, "hour": 16, "day": 16}
        assert status["oldest_recorded_at"] == day_start.isoformat()
        assert status["newest_recorded_at"] == hour_start.isoformat()
        assert trace.metadata_scans == []

        # 3c. Unexpected non-SQLite prune failure still rolls back and releases
        # the metadata writer marker (so later status validation is not muted).
        def exploding_bounds():
            raise RuntimeError("synthetic unexpected prune failure")

        store._recompute_bounds_after_prune_locked = exploding_bounds
        with pytest.raises(RuntimeError):
            store.prune(base + timedelta(days=11))
        del store._recompute_bounds_after_prune_locked
        remaining = store.db.execute(
            "SELECT COUNT(*) FROM summary_rows").fetchone()[0]
        assert remaining == 32
        assert store._meta_writing is False
        status = store.status()
        assert status["counts"] == {
            "minute": 0, "hour": 16, "day": 16}
        assert status["oldest_recorded_at"] == day_start.isoformat()
        assert status["newest_recorded_at"] == hour_start.isoformat()
        assert trace.metadata_scans == []

        # 4. Failed write transaction leaves metadata/counter synchronized.
        original_rollup = store._rollup

        def failing_rollup(*args, **kwargs):
            raise sqlite3.OperationalError("synthetic write failure")

        store._rollup = failing_rollup
        with pytest.raises(sqlite3.OperationalError):
            store.write_minute([
                _row(base + timedelta(minutes=3), "failed_write")])
        del store._rollup
        status = store.status()
        assert status["counts"] == {
            "minute": 0, "hour": 16, "day": 16}
        assert status["oldest_recorded_at"] == day_start.isoformat()
        assert status["newest_recorded_at"] == hour_start.isoformat()
        assert trace.metadata_scans == []
        store.write_minute([_row(base + timedelta(minutes=3), "recovered")])
        status = store.status()
        assert status["counts"] == {
            "minute": 1, "hour": 17, "day": 17}
        assert status["newest_recorded_at"] == (
            base + timedelta(minutes=3)).isoformat()
        assert trace.metadata_scans == []

        # 5. A genuine external/manual SQL modification still refreshes once.
        store.db.execute(
            """INSERT INTO summary_rows(
                device_id,resolution,bucket_start,channel,unit,value,
                sample_count,covered_seconds,expected_seconds,gap_count,quality)
                VALUES('inverter_home','minute',?,'manual_channel','W',2,60,
                       60,60,0,'complete')""",
            ((base + timedelta(minutes=4)).isoformat(),))
        store.db.commit()
        before_scans = len(trace.metadata_scans)
        refreshed = store.status()
        assert refreshed["counts"]["minute"] == 2
        assert len(trace.metadata_scans) == before_scans + 2
        after_scans = len(trace.metadata_scans)
        assert store.status()["counts"]["minute"] == 2
        assert len(trace.metadata_scans) == after_scans
    finally:
        try:
            store.db.set_trace_callback(None)
        except sqlite3.Error:
            pass
        store.close()
