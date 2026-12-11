"""Append-only SQLite evidence storage."""
import csv
import json
import sqlite3
from pathlib import Path
from .measurements import BlockResult, DecodedMeasurement, iso

SCHEMA_VERSION = 1


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        # A per-device worker may receive its Store instance from the CLI thread.
        # Each worker owns a separate connection; cross-thread checks are disabled
        # for that handoff, not to permit concurrent unsynchronized connection use.
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS schema_info(version INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS cycles(
              cycle_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, started_at TEXT NOT NULL,
              completed_at TEXT, catalogue_id TEXT NOT NULL, catalogue_version TEXT NOT NULL,
              decoder_version TEXT NOT NULL, overrun INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS cycles_device_time ON cycles(device_id, started_at);
            CREATE TABLE IF NOT EXISTS blocks(
              block_id INTEGER PRIMARY KEY, cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
              device_id TEXT NOT NULL, name TEXT NOT NULL, start_address INTEGER NOT NULL,
              register_count INTEGER NOT NULL, request_started_at TEXT NOT NULL,
              response_received_at TEXT, latency_ms REAL, outcome TEXT NOT NULL,
              error TEXT, raw_words_json TEXT);
            CREATE INDEX IF NOT EXISTS blocks_cycle ON blocks(cycle_id);
            CREATE TABLE IF NOT EXISTS measurements(
              measurement_id INTEGER PRIMARY KEY, cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
              device_id TEXT NOT NULL, name TEXT NOT NULL, raw_address INTEGER NOT NULL,
              raw_words_json TEXT NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,
              decoder_version TEXT NOT NULL, semantic_status TEXT NOT NULL,
              catalogue_version TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS measurements_device_time ON measurements(device_id, cycle_id);
        """)
        current = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
        if current is None:
            self.db.execute("INSERT INTO schema_info VALUES (?)", (SCHEMA_VERSION,))
        elif current[0] != SCHEMA_VERSION:
            raise RuntimeError(f"Unsupported database schema version {current[0]}")
        self.db.commit()

    def begin_cycle(self, cycle_id: str, device_id: str, started_at: str,
                    catalogue_id: str, catalogue_version: str, decoder_version: str) -> None:
        self.db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,catalogue_id,catalogue_version,decoder_version)
                           VALUES(?,?,?,?,?,?)""",
                        (cycle_id, device_id, started_at, catalogue_id, catalogue_version, decoder_version))
        self.db.commit()

    def add_block(self, cycle_id: str, device_id: str, block: BlockResult) -> None:
        self.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,
          request_started_at,response_received_at,latency_ms,outcome,error,raw_words_json)
          VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
          (cycle_id, device_id, block.name, block.address, block.count,
           iso(block.request_started_at), iso(block.response_received_at), block.latency_ms,
           block.outcome, block.error, json.dumps(block.raw) if block.raw is not None else None))
        self.db.commit()

    def add_measurements(self, cycle_id: str, device_id: str, version: str,
                         measurements: tuple[DecodedMeasurement, ...]) -> None:
        self.db.executemany("""INSERT INTO measurements(cycle_id,device_id,name,raw_address,raw_words_json,
          value,unit,decoder_version,semantic_status,catalogue_version) VALUES(?,?,?,?,?,?,?,?,?,?)""",
          [(cycle_id, device_id, m.measurement_id, m.raw_address, json.dumps(m.raw_words),
            m.value, m.unit, m.decoder_version, m.semantic_status, version) for m in measurements])
        self.db.commit()

    def finish_cycle(self, cycle_id: str, completed_at: str, overrun: bool = False) -> None:
        self.db.execute("UPDATE cycles SET completed_at=?, overrun=? WHERE cycle_id=?",
                        (completed_at, int(overrun), cycle_id))
        self.db.commit()

    def status(self) -> list[tuple]:
        return self.db.execute("""SELECT device_id, count(*), max(started_at) FROM cycles
                                  GROUP BY device_id ORDER BY device_id""").fetchall()

    def export_csv(self, device_id: str, destination) -> None:
        rows = self.db.execute("""SELECT c.started_at,m.device_id,c.cycle_id,m.name,m.raw_address,
          m.raw_words_json,m.value,m.unit,m.decoder_version,m.semantic_status
          FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
          WHERE m.device_id=? ORDER BY c.started_at,m.measurement_id""", (device_id,)).fetchall()
        writer = csv.writer(destination)
        writer.writerow(("timestamp_utc", "device_id", "cycle_id", "measurement_id", "raw_address",
                         "raw_words_json", "value", "unit", "decoder_version", "semantic_status"))
        writer.writerows(rows)

    def close(self) -> None:
        self.db.close()
