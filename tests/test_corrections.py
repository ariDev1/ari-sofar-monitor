import csv
import io
import json
import sqlite3
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ari_sofar.acquisition import (ChannelLockError, _serialized_channel, acquire_cycle,
                                   diagnostic_read, run_worker)
from ari_sofar.calculations import integrate_signed_energy
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.storage import Store

ROOT = Path(__file__).parents[1]
DEVICE = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
CATALOGUE = load_catalogue(ROOT / "registers/sofar_hyd_g3.toml")


def test_diagnostic_serializes_with_acquisition(tmp_path):
    gate = threading.Event()
    entered = threading.Event()
    active = [0]
    peak = [0]
    class Transport:
        def read_holding_registers(self, address, count):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            if address == 0x0480:
                entered.set()
                assert gate.wait(2)
            active[0] -= 1
            return [0] * count
    store = Store(tmp_path / "lock.sqlite")
    transport = Transport()
    worker = threading.Thread(target=acquire_cycle, args=(DEVICE, transport, CATALOGUE, store))
    worker.start()
    assert entered.wait(2)
    diagnostic = threading.Thread(target=diagnostic_read, args=(DEVICE, transport))
    diagnostic.start()
    gate.set()
    worker.join(3)
    diagnostic.join(3)
    assert not worker.is_alive() and not diagnostic.is_alive()
    assert peak == [1]
    store.close()


def test_lock_timeout_is_coordination_not_communication(tmp_path, monkeypatch):
    import ari_sofar.acquisition as acquisition
    monkeypatch.setattr(acquisition, "LOCK_TIMEOUT", 0.02)
    locked = threading.Event()
    release = threading.Event()
    def holder():
        with _serialized_channel(DEVICE):
            locked.set()
            release.wait(2)
    thread = threading.Thread(target=holder)
    thread.start()
    assert locked.wait(2)
    store = Store(tmp_path / "contended.sqlite")
    reported = []
    try:
        assert run_worker(DEVICE, lambda _: (_ for _ in ()).throw(AssertionError()),
                          CATALOGUE, store, cycles=1, report=lambda *a, **k: reported.append(k)) == 1
        assert "coordination_error" in reported[0]
        assert store.status() == []
    finally:
        release.set()
        thread.join(2)
        store.close()


def test_reporting_exception_does_not_repeat_attempt(tmp_path):
    store = Store(tmp_path / "report.sqlite")
    class Transport:
        def read_holding_registers(self, address, count):
            return [0] * count
        def disconnect(self):
            pass
    calls = []
    def factory(_):
        calls.append(1)
        return Transport()
    assert run_worker(DEVICE, factory, CATALOGUE, store, 1,
                      report=lambda *args: (_ for _ in ()).throw(ValueError("report"))) == 1
    assert len(calls) == 1
    assert store.db.execute("SELECT count(*) FROM cycles").fetchone()[0] == 1
    store.close()


def test_failure_interrupts_short_energy_interval():
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = integrate_signed_energy([(at, 0), (at + timedelta(seconds=2), 0)],
               max_interval=timedelta(seconds=3),
               failures=[(at + timedelta(seconds=1), "timeout")])
    assert result.coverage_seconds == 0
    assert result.coverage_fraction == 0
    assert result.excluded_intervals == ((at, at + timedelta(seconds=2),
                                          "acquisition_failure: timeout"),)
    assert result.positive_kwh == result.negative_kwh == 0


def test_malformed_long_response_export_preserves_excess(tmp_path):
    store = Store(tmp_path / "long.sqlite")
    class Transport:
        def read_holding_registers(self, address, count):
            return list(range(count + 2)) if address == 0x0584 else [0] * count
    acquire_cycle(DEVICE, Transport(), CATALOGUE, store)
    out = io.StringIO()
    store.export_raw_csv(DEVICE.id, out)
    rows = [r for r in csv.DictReader(io.StringIO(out.getvalue())) if r["block_name"] == "pv"]
    assert len(rows) == 8
    assert [int(r["original_register_word"]) for r in rows] == list(range(8))
    out = io.StringIO()
    store.export_raw_jsonl(DEVICE.id, out)
    pv = next(r for r in map(json.loads, out.getvalue().splitlines()) if r["block_name"] == "pv")
    assert pv["raw_words"] == list(range(8))
    assert "unmapped_words" not in pv
    store.close()


def test_v3_migration_audits_wrong_and_ambiguous_provenance(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = Store(path)
    at = datetime.now(timezone.utc).isoformat()
    store.begin_cycle("cycle", "device", at, "catalogue", "1", "decoder")
    for words in ([5, 6], [5, 6], [5, 7]):
        store.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,
          register_count,request_started_at,outcome,raw_words_json)
          VALUES('cycle','device','test',100,2,?,'success',?)""", (at, json.dumps(words)))
    for words, block in (("[5, 6]", 3), ("[5, 7]", 1), ("[5, 9]", 1)):
        store.db.execute("""INSERT INTO measurements(cycle_id,device_id,name,raw_address,
          raw_words_json,value,unit,decoder_version,semantic_status,catalogue_version,block_id)
          VALUES('cycle','device','test',100,?,0,'W','decoder','unknown','1',?)""",
          (words, block))
    store.db.execute("DROP TABLE provenance_audit")
    store.db.execute("DROP TABLE auxiliary_values")
    store.db.execute("DROP TABLE auxiliary_blocks")
    store.db.execute("DROP TABLE auxiliary_snapshots")
    store.db.execute("UPDATE schema_info SET version=3")
    store.db.commit()
    store.close()
    repaired = Store(path)
    assert repaired.db.execute("SELECT block_id FROM measurements ORDER BY measurement_id").fetchall() == [
        (None,), (3,), (None,)]
    assert [r[3] for r in repaired.provenance_issues()] == [
        "ambiguous", "relinked", "unverified"]
    assert repaired.db.execute("SELECT raw_words_json FROM measurements ORDER BY measurement_id").fetchall() == [
        ("[5, 6]",), ("[5, 7]",), ("[5, 9]",)]
    repaired.close()


def test_v1_multiregister_link_requires_all_words_and_full_range(tmp_path):
    path = tmp_path / "v1.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE schema_info(version INTEGER NOT NULL);
      INSERT INTO schema_info VALUES(1);
      CREATE TABLE cycles(cycle_id TEXT PRIMARY KEY,device_id TEXT NOT NULL,started_at TEXT NOT NULL,
        completed_at TEXT,catalogue_id TEXT NOT NULL,catalogue_version TEXT NOT NULL,
        decoder_version TEXT NOT NULL,overrun INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE blocks(block_id INTEGER PRIMARY KEY,cycle_id TEXT NOT NULL,device_id TEXT NOT NULL,
        name TEXT NOT NULL,start_address INTEGER NOT NULL,register_count INTEGER NOT NULL,
        request_started_at TEXT NOT NULL,response_received_at TEXT,latency_ms REAL,
        outcome TEXT NOT NULL,error TEXT,raw_words_json TEXT);
      CREATE TABLE measurements(measurement_id INTEGER PRIMARY KEY,cycle_id TEXT NOT NULL,
        device_id TEXT NOT NULL,name TEXT NOT NULL,raw_address INTEGER NOT NULL,raw_words_json TEXT NOT NULL,
        value REAL NOT NULL,unit TEXT NOT NULL,decoder_version TEXT NOT NULL,
        semantic_status TEXT NOT NULL,catalogue_version TEXT NOT NULL);
      INSERT INTO cycles(cycle_id,device_id,started_at,catalogue_id,catalogue_version,decoder_version)
        VALUES('c','d','at','catalogue','1','decoder');
      INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,request_started_at,outcome,raw_words_json)
        VALUES('c','d','raw',100,2,'at','success','[4, 5]');
      INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,request_started_at,outcome,raw_words_json)
        VALUES('c','d','raw',100,2,'at','success','[4, 6]');
    """)
    for address, words in ((100, "[4, 5]"), (100, "[4, 9]"),
                           (101, "[5, 6]"), (100, "[4]")):
        db.execute("""INSERT INTO measurements(cycle_id,device_id,name,raw_address,raw_words_json,
          value,unit,decoder_version,semantic_status,catalogue_version)
          VALUES('c','d','value',?,?,-3,'W','decoder','unknown','1')""", (address, words))
    db.commit()
    db.close()
    store = Store(path)
    assert store.db.execute("SELECT block_id FROM measurements ORDER BY measurement_id").fetchall() == [
        (1,), (None,), (None,), (None,)]
    assert [row[3] for row in store.provenance_issues()] == [
        "unverified", "unverified", "ambiguous"]
    store.close()


def test_two_all_failed_cycles_have_reconnect_backoff(tmp_path, monkeypatch):
    import ari_sofar.acquisition as acquisition
    store = Store(tmp_path / "backoff.sqlite")
    waits = []
    monkeypatch.setattr(acquisition.time, "sleep", lambda seconds: waits.append(seconds))
    device = replace(DEVICE, poll_interval=0.001)
    class Failed:
        def read_holding_registers(self, address, count):
            raise TimeoutError("offline")
        def disconnect(self):
            pass
    assert run_worker(device, lambda _: Failed(), CATALOGUE, store, cycles=2) == 2
    assert any(wait >= 1 for wait in waits)
    assert store.db.execute("SELECT count(*) FROM cycles").fetchone()[0] == 2
    store.close()


def test_freshness_absent_and_unchanged_success(tmp_path):
    store = Store(tmp_path / "fresh.sqlite")
    assert store.freshness_details(DEVICE.id)["has_history"] is False
    class Zero:
        def read_holding_registers(self, address, count):
            return [0] * count
    acquire_cycle(DEVICE, Zero(), CATALOGUE, store)
    acquire_cycle(DEVICE, Zero(), CATALOGUE, store)
    details = store.freshness_details(DEVICE.id)
    assert details["last_success_at"]
    assert details["last_communication_failure"] is None
    assert details["blocks"]["ac"] == "successful_identical"
    assert details["semantic_uncertainty"]
    store.close()
