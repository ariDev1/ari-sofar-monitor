"""Append-only SQLite evidence storage with explicit, loss-preserving migrations."""
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from .measurements import BlockResult, DecodedMeasurement, iso

SCHEMA_VERSION = 3


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._initialize()

    def _initialize(self):
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS schema_info(version INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS cycles(
            cycle_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, started_at TEXT NOT NULL,
            completed_at TEXT, catalogue_id TEXT NOT NULL, catalogue_version TEXT NOT NULL,
            decoder_version TEXT NOT NULL, overrun INTEGER NOT NULL DEFAULT 0,
            communication_outcome TEXT NOT NULL DEFAULT 'unknown',
            catalogue_compatibility_status TEXT NOT NULL DEFAULT 'unverified');
          CREATE INDEX IF NOT EXISTS cycles_device_time ON cycles(device_id, started_at);
          CREATE TABLE IF NOT EXISTS blocks(
            block_id INTEGER PRIMARY KEY, cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
            device_id TEXT NOT NULL, name TEXT NOT NULL, start_address INTEGER NOT NULL,
            register_count INTEGER NOT NULL, request_started_at TEXT NOT NULL,
            response_received_at TEXT, latency_ms REAL, outcome TEXT NOT NULL,
            error TEXT, raw_words_json TEXT, decode_outcome TEXT NOT NULL DEFAULT 'not_attempted',
            storage_outcome TEXT NOT NULL DEFAULT 'success', catalogue_id TEXT,
            catalogue_version TEXT, decoder_version TEXT, decode_error TEXT, storage_error TEXT);
          CREATE INDEX IF NOT EXISTS blocks_cycle ON blocks(cycle_id);
          CREATE TABLE IF NOT EXISTS measurements(
            measurement_id INTEGER PRIMARY KEY, cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
            device_id TEXT NOT NULL, name TEXT NOT NULL, raw_address INTEGER NOT NULL,
            raw_words_json TEXT NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,
            decoder_version TEXT NOT NULL, semantic_status TEXT NOT NULL,
            catalogue_version TEXT NOT NULL, block_id INTEGER REFERENCES blocks(block_id),
            catalogue_id TEXT, request_started_at TEXT, response_received_at TEXT,
            communication_latency_ms REAL, sign_status TEXT NOT NULL DEFAULT 'unvalidated',
            validation_status TEXT NOT NULL DEFAULT 'unvalidated');
        """)
        current = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
        if current is None:
            self.db.execute("INSERT INTO schema_info VALUES (?)", (SCHEMA_VERSION,))
            self.db.commit()
            current = (SCHEMA_VERSION,)
        if current[0] == 1:
            self._migrate_v1_to_v2()
            current = (2,)
        if current[0] == 2:
            self._migrate_v2_to_v3()
            current = (3,)
        if current[0] != SCHEMA_VERSION:
            raise RuntimeError(f"Unsupported database schema version {current[0]}")

    def _migrate_v1_to_v2(self):
        """Add provenance/status fields; never rewrite original evidence columns."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for name, declaration in (
                ("decode_outcome", "TEXT NOT NULL DEFAULT 'legacy_unknown'"),
                ("storage_outcome", "TEXT NOT NULL DEFAULT 'legacy_unknown'"),
                ("catalogue_id", "TEXT"), ("catalogue_version", "TEXT"),
                ("decoder_version", "TEXT"), ("decode_error", "TEXT"), ("storage_error", "TEXT")):
                self.db.execute(f"ALTER TABLE blocks ADD COLUMN {name} {declaration}")
            self.db.execute("ALTER TABLE cycles ADD COLUMN communication_outcome TEXT NOT NULL DEFAULT 'legacy_unknown'")
            self.db.execute("ALTER TABLE measurements ADD COLUMN block_id INTEGER REFERENCES blocks(block_id)")
            self.db.execute("ALTER TABLE measurements ADD COLUMN catalogue_id TEXT")
            self.db.execute("ALTER TABLE measurements ADD COLUMN request_started_at TEXT")
            self.db.execute("ALTER TABLE measurements ADD COLUMN response_received_at TEXT")
            self.db.execute("ALTER TABLE measurements ADD COLUMN communication_latency_ms REAL")
            self.db.execute("ALTER TABLE measurements ADD COLUMN sign_status TEXT NOT NULL DEFAULT 'legacy_unknown'")
            self.db.execute("ALTER TABLE measurements ADD COLUMN validation_status TEXT NOT NULL DEFAULT 'legacy_unknown'")
            # Link only when exact words and their decoded register address fall in the
            # original successful raw block. This is linkage metadata, not changed evidence.
            self.db.execute("""
              UPDATE measurements SET block_id=(
                SELECT b.block_id FROM blocks b
                WHERE b.cycle_id=measurements.cycle_id AND b.device_id=measurements.device_id
                  AND b.outcome='success'
                  AND measurements.raw_address>=b.start_address
                  AND measurements.raw_address < b.start_address+b.register_count
                  AND json_extract(b.raw_words_json,
                    '$[' || (measurements.raw_address-b.start_address) || ']') =
                    json_extract(measurements.raw_words_json, '$[0]')
                ORDER BY b.block_id LIMIT 1)
            """)
            self.db.execute("UPDATE measurements SET catalogue_id=(SELECT catalogue_id FROM cycles WHERE cycles.cycle_id=measurements.cycle_id)")
            self.db.execute("""UPDATE measurements SET
              request_started_at=(SELECT request_started_at FROM blocks WHERE block_id=measurements.block_id),
              response_received_at=(SELECT response_received_at FROM blocks WHERE block_id=measurements.block_id),
              communication_latency_ms=(SELECT latency_ms FROM blocks WHERE block_id=measurements.block_id)""")
            self.db.execute("UPDATE schema_info SET version=2")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def _migrate_v2_to_v3(self):
        """Record device-specific catalogue compatibility without altering evidence."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute(
                "ALTER TABLE cycles ADD COLUMN catalogue_compatibility_status TEXT NOT NULL DEFAULT 'legacy_unknown'")
            self.db.execute("UPDATE schema_info SET version=3")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def begin_cycle(self, cycle_id: str, device_id: str, started_at: str,
                    catalogue_id: str, catalogue_version: str, decoder_version: str,
                    compatibility_status: str = "unverified") -> None:
        self.db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,catalogue_id,
                           catalogue_version,decoder_version,catalogue_compatibility_status)
                           VALUES(?,?,?,?,?,?,?)""",
                        (cycle_id, device_id, started_at, catalogue_id, catalogue_version,
                         decoder_version, compatibility_status))
        self.db.commit()

    def add_block(self, cycle_id: str, device_id: str, block: BlockResult,
                  catalogue_id: str | None = None, catalogue_version: str | None = None,
                  decoder_version: str | None = None) -> int:
        cursor = self.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,
          request_started_at,response_received_at,latency_ms,outcome,error,raw_words_json,
          catalogue_id,catalogue_version,decoder_version,storage_outcome)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (cycle_id, device_id, block.name, block.address, block.count,
           iso(block.request_started_at), iso(block.response_received_at), block.latency_ms,
           block.outcome, block.error, json.dumps(block.raw) if block.raw is not None else None,
           catalogue_id, catalogue_version, decoder_version, "success"))
        self.db.commit()
        return cursor.lastrowid

    def set_decode_outcome(self, block_id: int, outcome: str, error: str | None = None):
        self.db.execute("UPDATE blocks SET decode_outcome=?, decode_error=? WHERE block_id=?",
                        (outcome, error, block_id))
        self.db.commit()

    def set_storage_outcome(self, block_id: int, outcome: str, error: str | None = None):
        self.db.execute("UPDATE blocks SET storage_outcome=?, storage_error=? WHERE block_id=?",
                        (outcome, error, block_id))
        self.db.commit()
    def add_measurements(self, cycle_id: str, device_id: str, catalogue_id: str,
                         catalogue_version: str, block_id: int, block: BlockResult,
                         measurements: tuple[DecodedMeasurement, ...],
                         sign_status: dict[str, str] | None = None) -> None:
        try:
            self.db.executemany("""INSERT INTO measurements(cycle_id,device_id,name,raw_address,raw_words_json,
          value,unit,decoder_version,semantic_status,catalogue_version,block_id,catalogue_id,
          request_started_at,response_received_at,communication_latency_ms,sign_status,validation_status)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              [(cycle_id, device_id, m.measurement_id, m.raw_address, json.dumps(m.raw_words),
            m.value, m.unit, m.decoder_version, m.semantic_status, catalogue_version, block_id,
            catalogue_id, iso(block.request_started_at), iso(block.response_received_at),
               block.latency_ms, (sign_status or {}).get(m.measurement_id, "unvalidated"),
               m.semantic_status) for m in measurements])
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def finish_cycle(self, cycle_id: str, completed_at: str, overrun: bool = False,
                     communication_outcome: str = "success") -> None:
        self.db.execute("UPDATE cycles SET completed_at=?, overrun=?, communication_outcome=? WHERE cycle_id=?",
                        (completed_at, int(overrun), communication_outcome, cycle_id))
        self.db.commit()

    def record_connection_failure(self, cycle_id: str, device_id: str, at: str,
                                  catalogue_id: str, catalogue_version: str,
                                  decoder_version: str, error: str,
                                  compatibility_status: str = "unverified",
                                  failure_outcome: str = "connection_error") -> None:
        self.begin_cycle(cycle_id, device_id, at, catalogue_id, catalogue_version,
                         decoder_version, compatibility_status)
        moment = __import__("datetime").datetime.fromisoformat(at)
        block = BlockResult("connection", 0, 0, moment, None, None, None,
                            failure_outcome, error)
        self.add_block(cycle_id, device_id, block, catalogue_id, catalogue_version, decoder_version)
        self.finish_cycle(cycle_id, at, False, failure_outcome)

    def status(self) -> list[tuple]:
        return self.db.execute("""SELECT device_id, count(*), max(started_at) FROM cycles
                                  GROUP BY device_id ORDER BY device_id""").fetchall()

    def freshness(self, device_id: str, *, max_age_seconds: float = 10.0,
                  now: datetime | None = None) -> dict[str, str]:
        """Report per-block acquisition/availability without treating repetition as stale."""
        now = now or datetime.now(timezone.utc)
        cursor = self.db.execute("""SELECT b.name,b.outcome,b.decode_outcome,b.storage_outcome,
          b.raw_words_json,b.response_received_at,b.error,b.decode_error,b.block_id
          FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
          WHERE b.device_id=? ORDER BY c.started_at DESC,b.block_id DESC""", (device_id,))
        latest = {}
        for row in cursor:
            latest.setdefault(row[0], row)
        states = {}
        for name, row in latest.items():
            _, outcome, decoding, storage, raw, response, error, decode_error, block_id = row
            if outcome == "connection_error":
                state = "unavailable_device"
            elif outcome == "configuration_error":
                state = "configuration_error"
            elif outcome != "success":
                state = "communication_timeout" if "timeout" in (error or "").lower() else "communication_failure"
            elif storage not in ("success", "legacy_unknown"):
                state = "storage_failure"
            elif decoding == "error":
                state = "decoding_failure"
            elif self.db.execute("SELECT count(*) FROM measurements WHERE block_id=?",
                                 (block_id,)).fetchone()[0] == 0:
                state = "unverified_register_functionality"
            elif response and (now - datetime.fromisoformat(response)).total_seconds() > max_age_seconds:
                state = "outdated_last_success"
            else:
                previous = self.db.execute("""SELECT raw_words_json FROM blocks
                  WHERE device_id=? AND name=? AND outcome='success' AND raw_words_json IS NOT NULL
                    AND block_id < (SELECT max(block_id) FROM blocks
                                    WHERE device_id=? AND name=?)
                  ORDER BY block_id DESC LIMIT 1""", (device_id, name, device_id, name)).fetchone()
                state = ("successful_identical" if previous and previous[0] == raw
                         else "successful_changed")
            states[name] = state
        return states

    def _export_measurements(self, device_id: str):
        return self.db.execute("""SELECT m.device_id,m.cycle_id,m.block_id,m.name,m.raw_address,
          m.raw_words_json,c.started_at,m.request_started_at,m.response_received_at,
          m.communication_latency_ms,m.catalogue_id,m.catalogue_version,
          c.catalogue_compatibility_status,m.decoder_version,
          m.semantic_status,m.validation_status,m.sign_status,c.communication_outcome,
          b.outcome AS block_communication_outcome,b.decode_outcome,b.storage_outcome,m.value,m.unit
          FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
          LEFT JOIN blocks b ON b.block_id=m.block_id
          WHERE m.device_id=? ORDER BY c.started_at,m.measurement_id""", (device_id,))

    def export_csv(self, device_id: str, destination) -> None:
        writer = csv.writer(destination)
        writer.writerow(("device_id", "cycle_id", "block_id", "measurement_id", "register_address",
                         "original_register_words", "cycle_started_at", "request_timestamp",
                         "response_timestamp", "communication_latency_ms", "catalogue_id",
                         "catalogue_version", "catalogue_compatibility_status", "decoder_version",
                         "semantic_validation_status",
                         "sign_validation_status", "sign_convention_status",
                         "cycle_communication_outcome", "communication_outcome",
                         "decoding_outcome", "storage_outcome", "value", "unit"))
        cursor = self._export_measurements(device_id)
        while rows := cursor.fetchmany(1000):
            writer.writerows(rows)

    def export_raw_csv(self, device_id: str, destination) -> None:
        writer = csv.writer(destination)
        writer.writerow(("device_id", "cycle_id", "block_id", "block_name", "register_address",
                         "register_count", "word_offset", "original_register_word", "request_timestamp",
                          "response_timestamp", "communication_latency_ms", "catalogue_id",
                          "catalogue_version", "catalogue_compatibility_status", "decoder_version",
                          "communication_outcome",
                          "decoding_outcome", "storage_outcome", "communication_error",
                          "decoding_error", "storage_error"))
        cursor = self.db.execute("""SELECT b.device_id,b.cycle_id,b.block_id,b.name,b.start_address,
          b.register_count,b.request_started_at,b.response_received_at,b.latency_ms,b.raw_words_json,
          b.catalogue_id,b.catalogue_version,b.decoder_version,b.outcome,b.decode_outcome,
          b.storage_outcome,b.error,b.decode_error,b.storage_error,c.catalogue_compatibility_status
          FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id WHERE b.device_id=?
          ORDER BY c.started_at,b.block_id""", (device_id,))
        while rows := cursor.fetchmany(250):
            for row in rows:
                device, cycle, block_id, name, address, count, req, resp, latency, raw, cat, ver, dec, comm, decoding, storage, error, decode_error, storage_error, compatibility = row
                words = json.loads(raw) if raw is not None else [None] * count
                offsets = range(count) if count else (None,)
                for offset in offsets:
                    word = words[offset] if offset is not None and offset < len(words) else None
                    writer.writerow((device, cycle, block_id, name,
                                     address + offset if offset is not None else address,
                                     count, offset, word, req, resp, latency,
                                      cat, ver, compatibility, dec, comm, decoding, storage,
                                      error, decode_error, storage_error))

    def export_raw_jsonl(self, device_id: str, destination) -> None:
        cursor = self.db.execute("""SELECT b.device_id,b.cycle_id,b.block_id,b.name,b.start_address,
          b.register_count,b.request_started_at,b.response_received_at,b.latency_ms,b.raw_words_json,
          b.catalogue_id,b.catalogue_version,b.decoder_version,b.outcome,b.decode_outcome,
          b.storage_outcome,b.error,b.decode_error,b.storage_error,
          c.catalogue_compatibility_status,c.started_at
          FROM blocks b JOIN cycles c ON c.cycle_id=b.cycle_id
          WHERE b.device_id=? ORDER BY c.started_at,b.block_id""", (device_id,))
        while rows := cursor.fetchmany(250):
            for r in rows:
                raw = json.loads(r[9]) if r[9] is not None else None
                destination.write(json.dumps({
                    "device_id": r[0], "cycle_id": r[1], "block_id": r[2], "block_name": r[3],
                    "register_address": r[4], "register_count": r[5], "raw_words": raw,
                    "unmapped_words": raw, "cycle_started_at": r[20], "request_timestamp": r[6],
                    "response_timestamp": r[7], "communication_latency_ms": r[8],
                    "catalogue_id": r[10], "catalogue_version": r[11],
                    "catalogue_compatibility_status": r[19], "decoder_version": r[12],
                    "communication_outcome": r[13], "decoding_outcome": r[14],
                    "storage_outcome": r[15], "communication_error": r[16],
                    "decoding_error": r[17], "storage_error": r[18]
                }) + "\n")

    def close(self) -> None:
        self.db.close()
