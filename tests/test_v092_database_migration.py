"""v0.9.2 schema v9 migration, index/query-plan and persistence-batching tests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.backup import check_database
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.migration_lock import MigrationLockError, migration_ownership
from ari_sofar.storage import SCHEMA_VERSION, Store

ROOT = Path(__file__).parents[1]
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
V9_INDEXES = {
    "measurements_latest", "blocks_calculated_series",
    "blocks_device_block_desc", "cycles_started_at",
    "auxiliary_blocks_snapshot",
}


class SyntheticTransport:
    def __init__(self, value=100):
        self.value = value

    def read_holding_registers(self, address, count):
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


def _index_names(path):
    with sqlite3.connect(path) as db:
        return {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}


def _make_v8_database(path: Path, *, populated: bool = True):
    store = Store(path)
    if populated:
        acquire_cycle(DEVICE, SyntheticTransport(120), CATALOGUE, store)
    store.close()
    connection = sqlite3.connect(path)
    for index in V9_INDEXES:
        connection.execute(f"DROP INDEX IF EXISTS {index}")
    connection.execute("UPDATE schema_info SET version=8")
    connection.commit()
    connection.close()


def _evidence_hash(path: Path):
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        digest = hashlib.sha256()
        for table, order in (
                ("cycles", "cycle_id"),
                ("blocks", "block_id"),
                ("measurements", "measurement_id"),
                ("auxiliary_snapshots", "snapshot_id"),
                ("auxiliary_blocks", "block_id"),
                ("auxiliary_values", "value_id")):
            rows = connection.execute(
                f"SELECT * FROM {table} ORDER BY {order}").fetchall()
            digest.update(table.encode())
            digest.update(json.dumps(rows, sort_keys=True,
                                     default=str).encode())
        return digest.hexdigest(), connection.execute(
            "SELECT version FROM schema_info").fetchone()[0]
    finally:
        connection.close()


def test_fresh_database_is_schema_v9_with_all_required_indexes(tmp_path):
    path = tmp_path / "fresh.sqlite"
    store = Store(path)
    try:
        assert SCHEMA_VERSION == 9
        assert store.db.execute(
            "SELECT version FROM schema_info").fetchone()[0] == 9
        report = check_database(path)
        assert report["ok"] is True
        assert V9_INDEXES <= _index_names(path)
        # Reopening a current database performs no migration and preserves data.
        store.begin_cycle("c1", DEVICE.id, "2026-01-01T00:00:00+00:00",
                          "cat", "1", "dec")
        store.finish_cycle("c1", "2026-01-01T00:00:01+00:00")
    finally:
        store.close()
    reopened = Store(path)
    try:
        assert reopened.db.execute(
            "SELECT cycle_id FROM cycles").fetchall() == [("c1",)]
        assert reopened.db.execute(
            "SELECT version FROM schema_info").fetchone()[0] == 9
    finally:
        reopened.close()


def test_additive_control_evidence_index_restored_without_version_bump(tmp_path):
    path = tmp_path / "additive-index.sqlite"
    store = Store(path)
    store.begin_cycle("c1", DEVICE.id, "2026-01-01T00:00:00+00:00",
                      "cat", "1", "dec")
    store.finish_cycle("c1", "2026-01-01T00:00:01+00:00")
    store.close()
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX IF EXISTS auxiliary_blocks_control_latest")
        db.commit()
        assert db.execute(
            "SELECT version FROM schema_info").fetchone()[0] == 9
    reopened = Store(path)
    try:
        with sqlite3.connect(path) as db:
            assert db.execute(
                "SELECT version FROM schema_info").fetchone()[0] == 9
            assert "auxiliary_blocks_control_latest" in _index_names(path)
            assert db.execute(
                "SELECT cycle_id FROM cycles").fetchall() == [("c1",)]
            plan = " ".join(str(row[3]) for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT v.value_json FROM auxiliary_snapshots s "
                "JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id "
                "JOIN auxiliary_values v ON v.block_id=b.block_id "
                "WHERE s.device_id=? AND b.parameter_id=? "
                "AND b.outcome='success' AND b.decode_outcome='success' "
                "ORDER BY b.response_received_at DESC,b.block_id DESC LIMIT 1",
                (DEVICE.id, "energy_storage_mode")))
            assert "auxiliary_blocks_control_latest" in plan
    finally:
        reopened.close()


def test_deferred_additive_indexes_build_after_initial_open(tmp_path):
    from ari_sofar.storage import _CONTROL_EVIDENCE_INDEXES
    additive = {name for name, _statement in _CONTROL_EVIDENCE_INDEXES}
    path = tmp_path / "deferred-indexes.sqlite"
    Store(path).close()
    with sqlite3.connect(path) as db:
        for name in additive:
            db.execute(f"DROP INDEX IF EXISTS {name}")
        db.commit()
    before_hash = _evidence_hash(path)[0]
    store = Store(path, defer_additive_indexes=True)
    try:
        assert set(store.pending_additive_indexes) == additive
        assert not (additive & _index_names(path))
        created = store.ensure_additive_indexes()
        assert set(created) == additive
        assert additive <= _index_names(path)
        assert store.pending_additive_indexes == []
        assert _evidence_hash(path) == (before_hash, 9)
    finally:
        store.close()


def test_schema_v8_empty_and_populated_migrate_with_evidence_preservation(
        tmp_path):
    for populated in (False, True):
        path = tmp_path / f"v8-{populated}.sqlite"
        _make_v8_database(path, populated=populated)
        before_hash, before_version = _evidence_hash(path)
        assert before_version == 8
        assert not (V9_INDEXES & _index_names(path))
        migrated = Store(path)
        try:
            assert migrated.db.execute(
                "SELECT version FROM schema_info").fetchone()[0] == 9
            assert V9_INDEXES <= _index_names(path)
            assert migrated.db.execute(
                "PRAGMA integrity_check").fetchone()[0] == "ok"
            assert migrated.db.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            migrated.close()
        after_hash, after_version = _evidence_hash(path)
        assert after_version == 9
        assert after_hash == before_hash
        # Repeated startup is idempotent.
        Store(path).close()
        assert _evidence_hash(path) == (before_hash, 9)


def test_v9_migration_failure_rolls_back_indexes_and_version(tmp_path,
                                                              monkeypatch):
    path = tmp_path / "failure.sqlite"
    _make_v8_database(path, populated=True)
    before_hash = _evidence_hash(path)
    original = Store._migrate_v8_to_v9

    def fail_after_one_index(self):
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS measurements_latest "
            "ON measurements(device_id,name,measurement_id DESC)")
        raise RuntimeError("injected migration failure")

    monkeypatch.setattr(Store, "_migrate_v8_to_v9", fail_after_one_index)
    with pytest.raises(RuntimeError, match="injected migration failure"):
        Store(path)
    monkeypatch.setattr(Store, "_migrate_v8_to_v9", original)
    assert _evidence_hash(path) == (before_hash[0], 8)
    assert "measurements_latest" not in _index_names(path)
    # Next startup succeeds cleanly from the unchanged v8 database.
    migrated = Store(path)
    try:
        assert migrated.db.execute(
            "SELECT version FROM schema_info").fetchone()[0] == 9
        assert V9_INDEXES <= _index_names(path)
    finally:
        migrated.close()
    assert _evidence_hash(path)[0] == before_hash[0]


def test_unsupported_newer_schema_is_not_downgraded_or_replaced(tmp_path):
    path = tmp_path / "future.sqlite"
    store = Store(path)
    store.close()
    connection = sqlite3.connect(path)
    connection.execute("UPDATE schema_info SET version=10")
    connection.commit()
    connection.close()
    before = _evidence_hash(path)[0]
    with pytest.raises(RuntimeError, match="Unsupported database schema version 10"):
        Store(path)
    assert _evidence_hash(path)[0] == before
    # No destructive replacement occurred.
    connection = sqlite3.connect(path)
    assert connection.execute("SELECT version FROM schema_info").fetchone()[0] == 10
    connection.close()


def test_concurrent_migration_attempts_serialize_once(tmp_path):
    path = tmp_path / "concurrent.sqlite"
    _make_v8_database(path, populated=True)
    before_hash = _evidence_hash(path)[0]
    barrier = __import__("threading").Barrier(4)

    def open_store():
        barrier.wait()
        store = Store(path)
        try:
            return store.db.execute(
                "SELECT version FROM schema_info").fetchone()[0]
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: open_store(), range(4)))
    assert results == [9, 9, 9, 9]
    assert _evidence_hash(path)[0] == before_hash
    assert V9_INDEXES <= _index_names(path)

    # Cross-process simultaneous migration on another v8 database.
    path2 = tmp_path / "concurrent-process.sqlite"
    _make_v8_database(path2, populated=True)
    before2 = _evidence_hash(path2)[0]
    code = (
        "import sys; from ari_sofar.storage import Store; "
        "s=Store(sys.argv[1]); "
        "assert s.db.execute('SELECT version FROM schema_info').fetchone()[0]==9; "
        "s.close()")
    processes = [
        subprocess.Popen([sys.executable, "-c", code, str(path2)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(3)]
    outputs = [process.communicate(timeout=30) for process in processes]
    assert [process.returncode for process in processes] == [0, 0, 0], outputs
    assert _evidence_hash(path2)[0] == before2
    assert V9_INDEXES <= _index_names(path2)


def test_interrupted_additive_index_creation_rolls_back_and_restarts(tmp_path):
    from ari_sofar.storage import _CONTROL_EVIDENCE_INDEXES
    additive = [name for name, _statement in _CONTROL_EVIDENCE_INDEXES]
    path = tmp_path / "interrupted-index.sqlite"
    Store(path).close()
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA synchronous=OFF")
        cycles, blocks, measurements = [], [], []
        for index in range(2500):
            at = f"2026-01-01T00:00:{index % 60:02d}+00:00"
            cycle_id = f"c{index:06d}"
            cycles.append((cycle_id, DEVICE.id, at, at, "cat", "1", "dec", 0,
                           "success", "unverified"))
            blocks.append((index + 1, cycle_id, DEVICE.id, "state", 0x0200, 1,
                           at, at, 1.0, "success", None, "[2]", "success",
                           "success", "cat", "1", "dec", None, None))
            measurements.append((cycle_id, DEVICE.id, "inverter_operating_state",
                                 0x0200, "[2]", 2.0, "code", "dec", "validated",
                                 "1", index + 1, "cat", at, at, 1.0,
                                 "not_applicable", "validated"))
        connection.executemany(
            """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
               catalogue_id,catalogue_version,decoder_version,overrun,
               communication_outcome,catalogue_compatibility_status)
               VALUES(?,?,?,?,?,?,?,?,?,?)""", cycles)
        connection.executemany(
            """INSERT INTO blocks(block_id,cycle_id,device_id,name,start_address,
               register_count,request_started_at,response_received_at,latency_ms,
               outcome,error,raw_words_json,decode_outcome,storage_outcome,
               catalogue_id,catalogue_version,decoder_version,decode_error,
               storage_error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            blocks)
        connection.executemany(
            """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
               raw_words_json,value,unit,decoder_version,semantic_status,
               catalogue_version,block_id,catalogue_id,request_started_at,
               response_received_at,communication_latency_ms,sign_status,
               validation_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            measurements)
        for index in additive:
            connection.execute(f"DROP INDEX IF EXISTS {index}")
        connection.commit()
    finally:
        connection.close()
    before_hash = _evidence_hash(path)[0]
    script = f"""
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1], isolation_level=None)
connection.set_progress_handler(lambda: os._exit(17), 100)
connection.execute("BEGIN IMMEDIATE")
connection.execute(
    "CREATE INDEX measurements_device_time "
    "ON measurements(device_id,response_received_at)")
"""
    result = subprocess.run([sys.executable, "-c", script, str(path)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 17, result.stderr
    # The interrupted CREATE INDEX was not committed, leaves no corrupt DB and
    # did not change schema version/evidence.
    assert "measurements_device_time" not in _index_names(path)
    assert _evidence_hash(path) == (before_hash, 9)
    reopened = Store(path)
    try:
        for name in additive:
            assert name in _index_names(path)
        assert reopened.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] == 2500
        assert reopened.db.execute(
            "PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reopened.close()
    assert _evidence_hash(path) == (before_hash, 9)


def test_migration_ownership_timeout_has_clear_diagnostic(tmp_path,
                                                           monkeypatch):
    import ari_sofar.migration_lock as migration_lock
    path = tmp_path / "locked.sqlite"
    Store(path).close()
    monkeypatch.setattr(migration_lock, "MIGRATION_LOCK_TIMEOUT_S", 0.05)
    with migration_ownership(path):
        with pytest.raises(MigrationLockError, match="migration ownership"):
            Store(path)


def test_query_plans_use_v9_indexes(tmp_path):
    path = tmp_path / "plans.sqlite"
    store = Store(path)
    acquire_cycle(DEVICE, SyntheticTransport(120), CATALOGUE, store)
    with store.db:
        store.db.execute(
            "INSERT INTO auxiliary_snapshots(snapshot_id,device_id,kind,"
            "started_at,catalogue_id,catalogue_version,decoder_version,"
            "compatibility_status) VALUES(?,?,?,?,?,?,?,?)",
            ("snap-plan", DEVICE.id, "test", "2026-01-01T00:00:00+00:00",
             "cat", "1", "dec", "unknown"))
    store.close()
    with sqlite3.connect(path) as db:
        def plan(sql, params=()):
            return " ".join(str(row[3]) for row in db.execute(
                "EXPLAIN QUERY PLAN " + sql, params))
        latest = plan(
            """SELECT m.measurement_id FROM measurements m
               LEFT JOIN blocks b ON b.block_id=m.block_id
               JOIN cycles c ON c.cycle_id=m.cycle_id
               WHERE m.device_id=? AND m.name=?
               ORDER BY m.measurement_id DESC LIMIT 1""",
            (DEVICE.id, "ac_voltage_l1"))
        assert "measurements_latest" in latest
        diagnostics = plan(
            """SELECT outcome FROM blocks WHERE device_id=?
               ORDER BY block_id DESC LIMIT 120""", (DEVICE.id,))
        assert "blocks_device_block_desc" in diagnostics
        calculated = plan(
            """SELECT b.block_id FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
               WHERE b.device_id=? AND b.name=? AND b.response_received_at>=?
                 AND b.response_received_at<=? AND b.outcome='success'
               ORDER BY b.block_id DESC LIMIT 1201""",
            (DEVICE.id, "ac", "2026-01-01T00:00:00+00:00",
             "2026-12-31T00:00:00+00:00"))
        assert "blocks_calculated_series" in calculated
        expired = plan("SELECT COUNT(*) FROM cycles WHERE started_at < ?",
                       ("2026-01-01T00:00:00+00:00",))
        assert "cycles_started_at" in expired
        auxiliary = plan(
            "SELECT * FROM auxiliary_blocks WHERE snapshot_id=? ORDER BY block_id",
            ("snap-plan",))
        assert "auxiliary_blocks_snapshot" in auxiliary
        device_range = plan(
            """SELECT started_at FROM cycles WHERE device_id=?
               ORDER BY started_at ASC LIMIT 1""", (DEVICE.id,))
        assert "cycles_device_time" in device_range


def test_latest_measurement_preserves_measurement_identity_ordering(tmp_path):
    from ari_sofar.web.queries import EvidenceQueries
    path = tmp_path / "latest.sqlite"
    store = Store(path)
    store.begin_cycle("c1", DEVICE.id, "2026-01-01T00:00:00+00:00",
                      "cat", "1", "dec")
    store.add_block("c1", DEVICE.id, __import__(
        "ari_sofar.measurements", fromlist=["BlockResult"]).BlockResult(
        "ac", 0x0480, 1, datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 1, tzinfo=timezone.utc), 1.0, (1,), "success"),
        "cat", "1", "dec")
    block_id = store.db.execute("SELECT block_id FROM blocks").fetchone()[0]
    store.finish_cycle("c1", "2026-01-01T00:00:01+00:00")
    store.db.execute(
        """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
        raw_words_json,value,unit,decoder_version,semantic_status,
        catalogue_version,block_id,catalogue_id,request_started_at,
        response_received_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("c1", DEVICE.id, "synthetic_channel", 1, "[1]", 1.0, "W", "dec",
         "provisional", "1", block_id, "cat",
         "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:09+00:00"))
    store.db.execute(
        """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
        raw_words_json,value,unit,decoder_version,semantic_status,
        catalogue_version,block_id,catalogue_id,request_started_at,
        response_received_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("c1", DEVICE.id, "synthetic_channel", 1, "[2]", 2.0, "W", "dec",
         "provisional", "1", block_id, "cat",
         "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00"))
    store.db.commit()
    first_id = store.db.execute(
        "SELECT MIN(measurement_id) FROM measurements").fetchone()[0]
    second_id = store.db.execute(
        "SELECT MAX(measurement_id) FROM measurements").fetchone()[0]
    assert first_id < second_id
    store.close()
    latest = EvidenceQueries(path).latest_measurement(
        DEVICE.id, "synthetic_channel")
    # Highest measurement_id remains latest authority despite earlier response
    # timestamp in the synthetic tie/non-monotonic fixture.
    assert latest["measurement_id"] == second_id
    assert latest["value"] == 2.0


def test_essentials_cycle_batches_commits_and_commits_raw_before_decode(
        tmp_path, monkeypatch):
    import ari_sofar.acquisition as acquisition
    path = tmp_path / "batch.sqlite"
    store = Store(path)
    statements = []
    store.db.set_trace_callback(
        lambda sql: statements.append(sql.strip().split()[0].upper()
                                      if sql.strip() else ""))
    original_decode = acquisition.decode_block
    observed_raw = []

    def decode_with_observation(catalogue, address, raw):
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT raw_words_json FROM blocks WHERE name='ac'").fetchall()
            observed_raw.append([row[0] for row in rows])
        finally:
            connection.close()
        return original_decode(catalogue, address, raw)

    monkeypatch.setattr(acquisition, "decode_block", decode_with_observation)
    acquire_cycle(DEVICE, SyntheticTransport(120), CATALOGUE, store)
    store.db.set_trace_callback(None)
    expected_raw = json.dumps([0] * 62)
    assert observed_raw and len(observed_raw[0]) == 1
    assert observed_raw[0][0] != "null"
    assert json.loads(observed_raw[0][0])[5] == 120
    assert statements.count("COMMIT") <= 3
    assert store.db.execute(
        "SELECT COUNT(*) FROM measurements").fetchone()[0] > 0
    store.close()


def test_transaction_rollback_leaves_no_partial_cycle(tmp_path):
    path = tmp_path / "rollback.sqlite"
    store = Store(path)
    with pytest.raises(RuntimeError, match="abort"):
        with store.transaction():
            store.begin_cycle("rolled-back", DEVICE.id,
                              "2026-01-01T00:00:00+00:00", "cat", "1", "dec")
            raise RuntimeError("abort")
    assert store.db.execute(
        "SELECT COUNT(*) FROM cycles").fetchone()[0] == 0
    with store.transaction():
        store.begin_cycle("committed", DEVICE.id,
                          "2026-01-01T00:00:00+00:00", "cat", "1", "dec")
    assert store.db.execute(
        "SELECT cycle_id FROM cycles").fetchall() == [("committed",)]
    store.close()


def test_process_interruption_before_decode_keeps_committed_raw_evidence(tmp_path):
    path = tmp_path / "interrupted.sqlite"
    script = f"""
import os, sys
sys.path.insert(0, {str(ROOT / 'src')!r})
from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import Store
root = {str(ROOT)!r}
catalogue = load_catalogue(root + '/registers/sofar_hyd_g3.toml')
device = get_device(load_settings(root + '/config.example.toml'), 'inverter_lab')
class Transport:
    def read_holding_registers(self, address, count):
        words = [7] * count
        if address == 0x0480:
            words[:4] = [0xFFFF] * 4
        return words
    def disconnect(self):
        pass
import ari_sofar.acquisition as acquisition
def hard_exit(*args, **kwargs):
    os._exit(77)
acquisition.decode_block = hard_exit
store = Store({str(path)!r})
acquire_cycle(device, Transport(), catalogue, store)
store.close()
"""
    result = subprocess.run([sys.executable, "-c", script],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 77, result.stderr
    store = Store(path)
    try:
        blocks = store.db.execute(
            "SELECT name,outcome,raw_words_json,decode_outcome FROM blocks "
            "ORDER BY block_id").fetchall()
        assert [row[0] for row in blocks] == ["ac", "pv", "battery"]
        assert all(row[1] == "success" and row[2] is not None for row in blocks)
        assert all(row[3] == "not_attempted" for row in blocks)
        assert store.db.execute(
            "SELECT COUNT(*) FROM measurements").fetchone()[0] == 0
        assert store.db.execute(
            "SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
        assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        store.close()


def test_storage_failure_is_isolated_per_block_within_decode_batch(
        tmp_path, monkeypatch):
    path = tmp_path / "isolated-storage.sqlite"
    store = Store(path)
    original = Store.add_measurements

    def fail_only_for_pv(self, cycle_id, device_id, catalogue_id,
                         catalogue_version, block_id, block, measurements,
                         sign_status=None):
        if block.name == "pv":
            raise OSError("injected pv storage failure")
        return original(self, cycle_id, device_id, catalogue_id,
                        catalogue_version, block_id, block, measurements,
                        sign_status)

    monkeypatch.setattr(Store, "add_measurements", fail_only_for_pv)
    _, blocks, _ = acquire_cycle(DEVICE, SyntheticTransport(120),
                                 CATALOGUE, store)
    rows = {row[0]: row[1:] for row in store.db.execute(
        "SELECT name,outcome,decode_outcome,storage_outcome,storage_error "
        "FROM blocks ORDER BY block_id")}
    assert rows["ac"] == ("success", "success", "success", None)
    assert rows["battery"] == ("success", "success", "success", None)
    assert rows["pv"][0:3] == ("success", "success", "decoded_insert_error")
    assert "injected pv storage failure" in rows["pv"][3]
    assert {row[0] for row in store.db.execute(
        "SELECT DISTINCT name FROM measurements")} >= {
        "ac_voltage_l1", "inverter_active_power_l1", "battery1_voltage"}
    assert not store.db.execute(
        "SELECT 1 FROM measurements WHERE name LIKE 'pv%' LIMIT 1").fetchone()
    assert all(row[0] for row in store.db.execute(
        "SELECT raw_words_json FROM blocks").fetchall())
    store.close()
