import csv
import io
import json
import sqlite3
from ari_sofar.storage import Store


def test_database_schema_and_export(tmp_path):
    store = Store(tmp_path / "evidence.sqlite")
    assert store.db.execute("pragma journal_mode").fetchone()[0].lower() == "wal"
    assert store.status() == []
    store.close()


def test_raw_export_contains_unmapped_words_failed_requests_and_provenance(tmp_path):
    from pathlib import Path
    from ari_sofar.acquisition import acquire_cycle
    from ari_sofar.catalogue import load_catalogue
    from ari_sofar.devices import get_device, load_settings
    class Transport:
        def read_holding_registers(self, address, count):
            if address == 0x0584:
                raise TimeoutError("offline")
            return list(range(count))
        def disconnect(self): pass
    root = Path(__file__).parents[1]
    device = get_device(load_settings(root / "config.example.toml"), "inverter_lab")
    store = Store(tmp_path / "exports.sqlite")
    acquire_cycle(device, Transport(), load_catalogue(root / "registers/sofar_hyd_g3.toml"), store)
    raw = io.StringIO()
    store.export_raw_csv(device.id, raw)
    rows = list(csv.DictReader(io.StringIO(raw.getvalue())))
    assert len(rows) == 62 + 6 + 6
    assert any(r["original_register_word"] == "12" and r["register_address"] == str(0x048C)
               for r in rows)  # includes words not mapped as measurements
    failed = [r for r in rows if r["communication_outcome"] == "communication_error"]
    assert len(failed) == 6 and all(r["original_register_word"] == "" for r in failed)
    decoded = io.StringIO()
    store.export_csv(device.id, decoded)
    headers = next(csv.reader(io.StringIO(decoded.getvalue())))
    assert {"device_id", "cycle_id", "block_id", "register_address",
            "original_register_words", "request_timestamp", "response_timestamp",
            "communication_latency_ms", "catalogue_id", "catalogue_version",
            "catalogue_compatibility_status", "decoder_version",
            "semantic_status", "validation_status", "sign_status",
            "communication_outcome", "decoding_outcome"} <= set(headers)
    store.close()


def test_v1_database_migrates_without_changing_original_measurement_evidence(tmp_path):
    path = tmp_path / "legacy.sqlite"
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
    """)
    evidence = ("cycle-a", "inverter_lab", "2026-01-01T00:00:00+00:00", "sofar_hyd_g3", "0.1.0")
    db.execute("INSERT INTO cycles(cycle_id,device_id,started_at,catalogue_id,catalogue_version,decoder_version) VALUES(?,?,?,?,?,?)",
               (*evidence, "decoder-legacy"))
    raw = json.dumps([65530, 2])
    db.execute("INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,request_started_at,response_received_at,latency_ms,outcome,raw_words_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("cycle-a", "inverter_lab", "legacy", 100, 2, "request", "response", 12.5, "success", raw))
    db.execute("INSERT INTO measurements(cycle_id,device_id,name,raw_address,raw_words_json,value,unit,decoder_version,semantic_status,catalogue_version) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("cycle-a", "inverter_lab", "signed_value", 100, "[65530]", -60.0, "W", "decoder-legacy", "provisional", "0.1.0"))
    db.commit()
    original = db.execute("select m.device_id,c.started_at,m.raw_words_json,m.value from measurements m join cycles c using(cycle_id)").fetchone()
    original_raw = db.execute("select raw_words_json from blocks").fetchone()[0]
    db.close()
    store = Store(path)
    assert store.db.execute("select version from schema_info").fetchone()[0] == 9
    assert store.db.execute("select m.device_id,c.started_at,m.raw_words_json,m.value from measurements m join cycles c using(cycle_id)").fetchone() == original
    assert store.db.execute("select raw_words_json from blocks").fetchone()[0] == original_raw
    assert store.db.execute("select block_id from measurements").fetchone()[0] is not None
    store.close()


def test_v7_failure_marker_index_migration_preserves_evidence_and_rolls_back(tmp_path):
    path = tmp_path / "v7.sqlite"
    store = Store(path)
    db = store.db
    db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
      catalogue_id,catalogue_version,decoder_version) VALUES(?,?,?,?,?,?,?)""",
      ("c1", "dev", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00",
       "cat", "1", "dec"))
    db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,
      register_count,request_started_at,response_received_at,outcome,raw_words_json)
      VALUES(?,?,?,?,?,?,?,?,?)""",
      ("c1", "dev", "ac", 0, 10, "2026-01-01T00:00:00+00:00",
       "2026-01-01T00:00:01+00:00", "success", "[1]"))
    db.execute("""INSERT INTO measurements(cycle_id,device_id,name,raw_address,
      raw_words_json,value,unit,decoder_version,semantic_status,catalogue_version)
      VALUES(?,?,?,?,?,?,?,?,?,?)""",
      ("c1", "dev", "inverter_active_power_l1", 0, "[1]", 1.0, "W", "dec",
       "provisional", "1"))
    db.commit()
    evidence = db.execute("SELECT cycle_id,device_id,name,raw_words_json,value "
                          "FROM measurements").fetchall()
    db.execute("DROP INDEX blocks_device_name_time")
    db.execute("UPDATE schema_info SET version=7")
    db.commit(); store.close()

    migrated = Store(path)
    assert migrated.db.execute("SELECT version FROM schema_info").fetchone()[0] == 9
    assert migrated.db.execute("SELECT cycle_id,device_id,name,raw_words_json,value "
                               "FROM measurements").fetchall() == evidence
    plan = migrated.db.execute("""EXPLAIN QUERY PLAN SELECT request_started_at
      FROM blocks WHERE device_id='dev' AND name='ac'
      AND request_started_at>='2026-01-01T00:00:00+00:00'""").fetchall()
    assert any("blocks_device_name_time" in row[3] for row in plan)
    assert migrated.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # Index-only rollback remains readable and loses no evidence; reopening
    # re-applies the additive migration.
    migrated.db.execute("DROP INDEX blocks_device_name_time")
    migrated.db.execute("UPDATE schema_info SET version=7")
    migrated.db.commit(); migrated.close()
    reopened = Store(path)
    assert reopened.db.execute("SELECT version FROM schema_info").fetchone()[0] == 9
    assert reopened.db.execute("SELECT cycle_id,device_id,name,raw_words_json,value "
                               "FROM measurements").fetchall() == evidence
    reopened.close()
