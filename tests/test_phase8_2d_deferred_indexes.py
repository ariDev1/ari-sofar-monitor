"""Phase 8.2D verification of deferred additive index creation.

Representative isolated schema-v9 database with missing post-v9 additive
indexes, a background production-path index builder and a concurrent synthetic
acquisition writer.  No production database, device, serial port or service is
accessed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import (
    SCHEMA_VERSION, Store, _CONTROL_EVIDENCE_INDEXES,
)
from ari_sofar.storage_support import open_sqlite_readonly
from ari_sofar.web.application import MonitorRuntime

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")


class _ContentionTransport:
    """Synthetic FC03 transport with deterministic unique values."""

    def __init__(self, value: int):
        self.value = value

    def read_holding_registers(self, address: int, count: int):
        words = [0] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4
            words[5] = self.value
            words[13] = 2300
            words[14] = 100
            words[15] = self.value
        return words

    def disconnect(self):
        pass


def _index_names(path: Path) -> set[str]:
    with sqlite3.connect(path) as db:
        return {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}


def _pre_existing_evidence_hash(path: Path) -> str:
    """Hash only the seeded rows (cycle_id prefix ``seed-``), side-effect free."""
    digest = hashlib.sha256()
    db = open_sqlite_readonly(path, timeout=5)
    try:
        for table, order in (
                ("cycles", "cycle_id"),
                ("blocks", "block_id"),
                ("measurements", "measurement_id")):
            rows = db.execute(
                f"SELECT * FROM {table} WHERE cycle_id LIKE 'seed-%' "
                f"ORDER BY {order}").fetchall()
            digest.update(table.encode())
            digest.update(json.dumps(rows, sort_keys=True, default=str).encode())
    finally:
        db.close()
    return digest.hexdigest()


def _create_representative_database(path: Path, *, cycles: int = 8000,
                                    measurements: int = 24) -> set[str]:
    """Create a realistic-size v9 DB with all additive indexes removed."""
    store = Store(path)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    try:
        with store.transaction():
            block_id = 1
            for index in range(cycles):
                at = (base + timedelta(seconds=index)).isoformat()
                cycle_id = f"seed-{index:06d}"
                store.db.execute(
                    "INSERT INTO cycles(cycle_id,device_id,started_at,"
                    "completed_at,catalogue_id,catalogue_version,"
                    "decoder_version,overrun,communication_outcome,"
                    "catalogue_compatibility_status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (cycle_id, DEVICE.id, at, at, "cat", "1", "dec", 0,
                     "success", "unverified"))
                for block_index in range(3):
                    store.db.execute(
                        "INSERT INTO blocks(block_id,cycle_id,device_id,name,"
                        "start_address,register_count,request_started_at,"
                        "response_received_at,latency_ms,outcome,error,"
                        "raw_words_json,decode_outcome,storage_outcome,"
                        "catalogue_id,catalogue_version,decoder_version,"
                        "decode_error,storage_error) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (block_id, cycle_id, DEVICE.id, f"b{block_index}",
                         block_index * 10, 10, at, at, 1.0, "success", None,
                         "[1,2]", "success", "success", "cat", "1", "dec",
                         None, None))
                    block_id += 1
                store.db.executemany(
                    "INSERT INTO measurements(cycle_id,device_id,name,"
                    "raw_address,raw_words_json,value,unit,decoder_version,"
                    "semantic_status,catalogue_version,block_id,catalogue_id,"
                    "request_started_at,response_received_at,"
                    "communication_latency_ms,sign_status,validation_status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(cycle_id, DEVICE.id, f"m{offset}", offset, "[1]",
                      float(offset), "W", "dec", "provisional", "1",
                      block_id - 2, "cat", at, at, 1.0, "unvalidated",
                      "provisional")
                     for offset in range(measurements)])
    finally:
        store.close()
    additive = {name for name, _statement in _CONTROL_EVIDENCE_INDEXES}
    with sqlite3.connect(path) as db:
        for name in additive:
            db.execute(f"DROP INDEX IF EXISTS {name}")
        db.commit()
        assert db.execute("SELECT version FROM schema_info").fetchone()[0] == \
            SCHEMA_VERSION
    assert not (additive & _index_names(path))
    return additive


def test_deferred_additive_indexes_build_under_acquisition_contention(
        tmp_path, monkeypatch):
    database = tmp_path / "representative-deferred.sqlite"
    additive = _create_representative_database(database)
    before_hash = _pre_existing_evidence_hash(database)

    # One persistent acquisition writer store, configured like the Viewer /
    # acquisition runtime so its own open does not synchronously rebuild the
    # same missing indexes before the background worker.
    writer_store = Store(database, defer_additive_indexes=True)
    build_started = threading.Event()
    writer_started = threading.Event()
    write_during_active_build = threading.Event()
    active_build = [False]
    stop_writer = threading.Event()
    writer_errors: list[str] = []
    cycle_latencies: list[float] = []
    writes_during_build = [0]
    original_create = Store._create_additive_indexes

    def observed_create(self, missing, **kwargs):
        active_build[0] = True
        build_started.set()
        try:
            assert writer_started.wait(timeout=5.0), \
                "acquisition writer did not start before index build"
            # Require a real acquisition commit while index creation is active,
            # not merely before or after the build window.
            assert write_during_active_build.wait(timeout=5.0), \
                "no acquisition cycle overlapped active index creation"
            return original_create(self, missing, **kwargs)
        finally:
            active_build[0] = False

    monkeypatch.setattr(Store, "_create_additive_indexes", observed_create)

    def writer():
        index = 0
        writer_started.set()
        try:
            while not stop_writer.is_set() and index < 120:
                started = time.perf_counter()
                acquire_cycle(
                    DEVICE, _ContentionTransport(1000 + index), CATALOGUE,
                    writer_store)
                cycle_latencies.append(time.perf_counter() - started)
                if active_build[0]:
                    writes_during_build[0] += 1
                    write_during_active_build.set()
                index += 1
                time.sleep(0.001)
        except BaseException as exc:  # noqa: BLE001 - surfaced by assertion
            writer_errors.append(f"{type(exc).__name__}: {exc}")

    writer_thread = threading.Thread(target=writer, daemon=True)
    writer_thread.start()
    assert writer_started.wait(timeout=5.0)

    fake_runtime = SimpleNamespace(
        defer_additive_indexes=True,
        _additive_index_thread=None,
        queries=SimpleNamespace(path=str(database)),
        stop=threading.Event(),
    )
    started = time.perf_counter()
    MonitorRuntime._start_background_additive_indexes(fake_runtime)
    background_thread = fake_runtime._additive_index_thread
    assert background_thread is not None
    background_thread.join(timeout=30.0)
    assert not background_thread.is_alive(), "background index build stalled"
    elapsed = time.perf_counter() - started

    # Let acquisition write a few more cycles after the index build completes.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and len(cycle_latencies) < 8:
        time.sleep(0.01)
    stop_writer.set()
    writer_thread.join(timeout=10.0)
    writer_store.close()

    assert not writer_thread.is_alive()
    assert writer_errors == []
    assert additive <= _index_names(database)
    assert writes_during_build[0] >= 1, "acquisition did not overlap index build"
    assert elapsed < 20.0, elapsed
    # Index build is bounded per-index work; acquisition cycles must still
    # complete (waiting on SQLite's busy timeout) without corruption.
    assert cycle_latencies and max(cycle_latencies) < 5.0
    assert _pre_existing_evidence_hash(database) == before_hash
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT version FROM schema_info").fetchone()[0] == \
            SCHEMA_VERSION
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        live_cycles = db.execute(
            "SELECT COUNT(*) FROM cycles WHERE cycle_id NOT LIKE 'seed-%'"
        ).fetchone()[0]
    assert live_cycles >= 1

    # A second background attempt is an idempotent no-op preserving evidence.
    reopened = Store(database, defer_additive_indexes=True)
    try:
        assert reopened.pending_additive_indexes == []
        assert reopened.ensure_additive_indexes() == []
    finally:
        reopened.close()
    assert _pre_existing_evidence_hash(database) == before_hash


def test_deferred_additive_index_stop_between_indexes_resumes(tmp_path):
    database = tmp_path / "stop-resume.sqlite"
    additive = _create_representative_database(
        database, cycles=400, measurements=12)
    before_hash = _pre_existing_evidence_hash(database)
    store = Store(database, defer_additive_indexes=True)
    try:
        assert set(store.pending_additive_indexes) == additive
        stop = threading.Event()
        stop.set()
        created = store._create_additive_indexes(
            [(name, statement) for name, statement in _CONTROL_EVIDENCE_INDEXES
             if name in additive],
            stop_event=stop)
        assert created == []  # stopped before starting any index
        stop.clear()
        first = None
        for index, (name, statement) in enumerate(_CONTROL_EVIDENCE_INDEXES):
            if name not in additive:
                continue
            if first is None:
                first = name
                # Build exactly one index then request stop before the next.
                store.db.execute("BEGIN IMMEDIATE")
                try:
                    store.db.execute(statement)
                    store.db.commit()
                except BaseException:
                    store.db.rollback()
                    raise
                stop.set()
                break
        remaining = store.ensure_additive_indexes(stop_event=stop)
        assert remaining == []
        assert first in _index_names(database)
        assert not (additive - {first} & _index_names(database))
        stop.clear()
        created = store.ensure_additive_indexes(stop_event=stop)
        assert set(created) == additive - {first}
        assert additive <= _index_names(database)
        assert store.pending_additive_indexes == []
    finally:
        store.close()
    assert _pre_existing_evidence_hash(database) == before_hash
