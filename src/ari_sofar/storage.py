"""Versioned SQLite evidence storage with loss-preserving migrations.

Rolling retention deletes expired history through explicit bounded batches; the
latest device knowledge remains available independently of the recording window.
"""
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from .measurements import BlockResult, DecodedMeasurement, iso

SCHEMA_VERSION = 8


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
            self.db.execute("INSERT INTO schema_info VALUES (3)")
            self.db.commit()
            current = (3,)
        if current[0] == 1:
            self._migrate_v1_to_v2()
            current = (2,)
        if current[0] == 2:
            self._migrate_v2_to_v3()
            current = (3,)
        if current[0] == 3:
            self._migrate_v3_to_v4()
            current = (4,)
        if current[0] == 4:
            self._migrate_v4_to_v5()
            current = (5,)
        if current[0] == 5:
            self._migrate_v5_to_v6()
            current = (6,)
        if current[0] == 6:
            self._migrate_v6_to_v7()
            current = (7,)
        if current[0] == 7:
            self._migrate_v7_to_v8()
            current = (8,)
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
            for mid, cycle, device, address, words in self.db.execute(
                    "SELECT measurement_id,cycle_id,device_id,raw_address,raw_words_json FROM measurements"):
                matches = self._matching_blocks(cycle, device, address, words)
                if len(matches) == 1:
                    self.db.execute("UPDATE measurements SET block_id=? WHERE measurement_id=?",
                                    (matches[0], mid))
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

    def _matching_blocks(self, cycle, device, address, words):
        try:
            expected = json.loads(words)
        except (ValueError, TypeError):
            return []
        if not isinstance(expected, list) or not expected:
            return []
        matches = []
        for bid, start, count, raw in self.db.execute(
                """SELECT block_id,start_address,register_count,raw_words_json FROM blocks
                   WHERE cycle_id=? AND device_id=? AND outcome='success'
                   AND start_address<=? AND start_address+register_count>=?""",
                (cycle, device, address, address + len(expected))):
            try:
                received = json.loads(raw)
            except (ValueError, TypeError):
                continue
            offset = address - start
            if isinstance(received, list) and len(received) >= offset + len(expected) and \
                    received[offset:offset + len(expected)] == expected:
                matches.append(bid)
        return matches

    def _migrate_v3_to_v4(self):
        """Audit previous linkage; repair only metadata, retaining original links in audit."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("""CREATE TABLE provenance_audit(
              measurement_id INTEGER PRIMARY KEY, previous_block_id INTEGER,
              resolved_block_id INTEGER, status TEXT NOT NULL,
              audited_at TEXT NOT NULL)""")
            rows = self.db.execute("""SELECT measurement_id,cycle_id,device_id,raw_address,
                                            raw_words_json,block_id FROM measurements""").fetchall()
            at = datetime.now(timezone.utc).isoformat()
            for mid, cycle, device, address, words, old in rows:
                matches = self._matching_blocks(cycle, device, address, words)
                resolved = matches[0] if len(matches) == 1 else None
                status = ("verified" if old == resolved and old is not None else
                          "ambiguous" if len(matches) > 1 else
                          "unverified" if not matches else "relinked")
                if old != resolved:
                    self.db.execute("UPDATE measurements SET block_id=?,request_started_at=NULL,"
                                    "response_received_at=NULL,communication_latency_ms=NULL "
                                    "WHERE measurement_id=?", (resolved, mid))
                    if resolved is not None:
                        self.db.execute("""UPDATE measurements SET
                          request_started_at=(SELECT request_started_at FROM blocks WHERE block_id=?),
                          response_received_at=(SELECT response_received_at FROM blocks WHERE block_id=?),
                          communication_latency_ms=(SELECT latency_ms FROM blocks WHERE block_id=?)
                          WHERE measurement_id=?""", (resolved, resolved, resolved, mid))
                if status != "verified":
                    self.db.execute("INSERT INTO provenance_audit VALUES(?,?,?,?,?)",
                                    (mid, old, resolved, status, at))
            self.db.execute("CREATE INDEX IF NOT EXISTS blocks_device_name_latest ON blocks(device_id,name,block_id DESC)")
            self.db.execute("CREATE INDEX IF NOT EXISTS blocks_device_outcome_latest ON blocks(device_id,outcome,block_id DESC)")
            self.db.execute("CREATE INDEX IF NOT EXISTS measurements_block_lookup ON measurements(block_id)")
            self.db.execute("UPDATE schema_info SET version=4")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def provenance_issues(self):
        """Historical unresolved and repaired links, with original linkage retained."""
        return self.db.execute("""SELECT measurement_id,previous_block_id,resolved_block_id,status
                                  FROM provenance_audit ORDER BY measurement_id""").fetchall()

    def _migrate_v4_to_v5(self):
        """Only add query indexes; all evidence and provenance remain untouched."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("""CREATE INDEX IF NOT EXISTS measurements_history
              ON measurements(device_id,name,response_received_at,measurement_id)""")
            self.db.execute("""CREATE INDEX IF NOT EXISTS measurements_cycle
              ON measurements(cycle_id,measurement_id)""")
            self.db.execute("UPDATE schema_info SET version=5")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def _migrate_v5_to_v6(self):
        """Only additive auxiliary tables; keep every electrical row untouched."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("""CREATE TABLE auxiliary_snapshots(
              snapshot_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, kind TEXT NOT NULL,
              started_at TEXT NOT NULL, completed_at TEXT,
              catalogue_id TEXT NOT NULL, catalogue_version TEXT NOT NULL,
              decoder_version TEXT NOT NULL, compatibility_status TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE auxiliary_blocks(
              block_id INTEGER PRIMARY KEY,
              snapshot_id TEXT NOT NULL REFERENCES auxiliary_snapshots(snapshot_id),
              parameter_id TEXT NOT NULL, start_address INTEGER NOT NULL,
              register_count INTEGER NOT NULL, request_started_at TEXT NOT NULL,
              response_received_at TEXT, latency_ms REAL, outcome TEXT NOT NULL,
              error TEXT, raw_words_json TEXT, decode_outcome TEXT NOT NULL DEFAULT 'not_run',
              decode_error TEXT, storage_outcome TEXT NOT NULL DEFAULT 'success',
              storage_error TEXT)""")
            self.db.execute("""CREATE TABLE auxiliary_values(
              value_id INTEGER PRIMARY KEY,
              block_id INTEGER NOT NULL UNIQUE REFERENCES auxiliary_blocks(block_id),
              value_json TEXT NOT NULL, unit TEXT NOT NULL,
              interpretation TEXT, semantic_status TEXT NOT NULL,
              definition_source TEXT NOT NULL, decoder_version TEXT NOT NULL)""")
            self.db.execute("""CREATE INDEX auxiliary_device_history
              ON auxiliary_snapshots(device_id,kind,started_at,snapshot_id)""")
            self.db.execute("UPDATE schema_info SET version=6")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def begin_auxiliary(self, snapshot_id, device_id, kind, started_at,
                        catalogue_id, catalogue_version, decoder_version,
                        compatibility_status="unknown_firmware_applicability",
                        status="legacy_unknown"):
        """Record the start of an auxiliary snapshot.

        ``status`` is an additive label; existing callers keep the historical
        default.  Diagnostic plans pass ``in_progress`` so a started snapshot is
        distinguishable from an older snapshot whose status was never recorded.
        A snapshot is also treated as in progress whenever ``completed_at`` is
        NULL, so historical rows remain interpretable.
        """
        self.db.execute("""INSERT INTO auxiliary_snapshots(
          snapshot_id,device_id,kind,started_at,catalogue_id,catalogue_version,
          decoder_version,compatibility_status,discovery_status)
          VALUES(?,?,?,?,?,?,?,?,?)""",
          (snapshot_id, device_id, kind, started_at, catalogue_id, catalogue_version,
           decoder_version, compatibility_status, status))
        self.db.commit()

    def add_auxiliary_block(self, snapshot_id, parameter_id, block: BlockResult):
        """Commit full received words before attempting any interpretation."""
        cursor = self.db.execute("""INSERT INTO auxiliary_blocks(
          snapshot_id,parameter_id,start_address,register_count,request_started_at,
          response_received_at,latency_ms,outcome,error,raw_words_json)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (snapshot_id, parameter_id, block.address, block.count,
           iso(block.request_started_at), iso(block.response_received_at),
           block.latency_ms, block.outcome, block.error,
           json.dumps(block.raw) if block.raw is not None else None))
        self.db.commit()
        return cursor.lastrowid

    def add_auxiliary_value(self, block_id, value, unit, interpretation,
                            semantic_status, definition_source, decoder_version):
        try:
            self.db.execute("""INSERT INTO auxiliary_values(
              block_id,value_json,unit,interpretation,semantic_status,
              definition_source,decoder_version) VALUES(?,?,?,?,?,?,?)""",
              (block_id, json.dumps(value), unit, interpretation, semantic_status,
               definition_source, decoder_version))
            self.db.execute("""UPDATE auxiliary_blocks SET decode_outcome='success'
              WHERE block_id=?""", (block_id,))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def set_auxiliary_decode_outcome(self, block_id, outcome, error=None):
        """Record a local decoder failure without changing communication outcome."""
        self.db.execute("""UPDATE auxiliary_blocks SET decode_outcome=?,decode_error=?
                           WHERE block_id=?""", (outcome, error, block_id))
        self.db.commit()

    def set_auxiliary_storage_outcome(self, block_id, outcome, error=None):
        """Record a local decoded-value storage failure separately."""
        self.db.execute("""UPDATE auxiliary_blocks SET storage_outcome=?,storage_error=?
                           WHERE block_id=?""", (outcome, error, block_id))
        self.db.commit()

    def _migrate_v6_to_v7(self):
        """Only add lifecycle state; leave every existing auxiliary word untouched."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("""ALTER TABLE auxiliary_snapshots ADD COLUMN
                discovery_status TEXT NOT NULL DEFAULT 'legacy_unknown'""")
            self.db.execute("UPDATE schema_info SET version=7")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def _migrate_v7_to_v8(self):
        """Additive index for bounded failure-marker queries.

        Measured on the 3.4 GB operational snapshot, ``series_failures`` took
        about 195 ms per history channel because the name index could not
        constrain the time range. No stored row is rewritten.
        """
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("""CREATE INDEX IF NOT EXISTS blocks_device_name_time
              ON blocks(device_id,name,request_started_at)""")
            self.db.execute("UPDATE schema_info SET version=8")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def finish_auxiliary(self, snapshot_id, completed_at, status="legacy_unknown"):
        self.db.execute("""UPDATE auxiliary_snapshots
            SET completed_at=?,discovery_status=? WHERE snapshot_id=?""",
                        (completed_at, status, snapshot_id))
        self.db.commit()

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
        """Report communication freshness independently of unchanged values."""
        now = now or datetime.now(timezone.utc)
        names = [r[0] for r in self.db.execute(
            "SELECT DISTINCT name FROM blocks WHERE device_id=?", (device_id,))]
        states = {}
        for name in names:
            row = self.db.execute("""SELECT outcome,decode_outcome,storage_outcome,
              raw_words_json,response_received_at,error,block_id
              FROM blocks WHERE device_id=? AND name=? ORDER BY block_id DESC LIMIT 1""",
              (device_id, name)).fetchone()
            outcome, decoding, storage, raw, response, error, block_id = row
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
            elif not self.db.execute("SELECT 1 FROM measurements WHERE block_id=? LIMIT 1",
                                     (block_id,)).fetchone():
                state = "unverified_register_functionality"
            elif response and (now - datetime.fromisoformat(response)).total_seconds() > max_age_seconds:
                state = "outdated_last_success"
            else:
                previous = self.db.execute("""SELECT raw_words_json FROM blocks
                  WHERE device_id=? AND name=? AND outcome='success' AND raw_words_json IS NOT NULL
                    AND block_id < ? ORDER BY block_id DESC LIMIT 1""",
                    (device_id, name, block_id)).fetchone()
                state = ("successful_identical" if previous and previous[0] == raw
                         else "successful_changed")
            states[name] = state
        return states

    def freshness_details(self, device_id: str, *, max_age_seconds: float = 10.0,
                          now: datetime | None = None):
        """Bounded latest-success/failure lookups; absence is not a measured zero."""
        success = self.db.execute("""SELECT response_received_at FROM blocks
            WHERE device_id=? AND outcome='success' ORDER BY block_id DESC LIMIT 1""",
            (device_id,)).fetchone()
        failure = self.db.execute("""SELECT request_started_at,outcome,error FROM blocks
            WHERE device_id=? AND outcome IN ('communication_error','connection_error')
            ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
        uncertain = self.db.execute("""SELECT DISTINCT m.name,m.semantic_status,m.sign_status
            FROM measurements m WHERE m.block_id IN (
              SELECT max(b.block_id) FROM blocks b
              WHERE b.device_id=? AND b.outcome='success' GROUP BY b.name)
            AND (m.semantic_status NOT IN ('validated','confirmed')
                 OR m.sign_status NOT IN ('validated','confirmed'))""",
            (device_id,)).fetchall()
        return {"has_history": bool(self.db.execute(
                    "SELECT 1 FROM cycles WHERE device_id=? LIMIT 1", (device_id,)).fetchone()),
                "last_success_at": success[0] if success else None,
                "last_communication_failure": failure,
                "semantic_uncertainty": uncertain,
                "blocks": self.freshness(device_id, max_age_seconds=max_age_seconds, now=now)}

    def export_csv(self, device_id: str, destination) -> None:
        from .evidence_export import export_lines
        destination.writelines(export_lines(self.db, device_id))

    def export_raw_csv(self, device_id: str, destination) -> None:
        from .evidence_export import export_lines
        destination.writelines(export_lines(self.db, device_id, "raw"))

    def export_raw_jsonl(self, device_id: str, destination) -> None:
        from .evidence_export import export_lines
        destination.writelines(export_lines(self.db, device_id, "raw", "jsonl"))

    def export_calculated_csv(self, device_id: str, destination) -> None:
        from .evidence_export import export_lines
        destination.writelines(export_lines(self.db, device_id, "calculated", "csv"))

    def export_calculated_jsonl(self, device_id: str, destination) -> None:
        from .evidence_export import export_lines
        destination.writelines(export_lines(self.db, device_id, "calculated", "jsonl"))


    # ---- rolling retention -------------------------------------------------
    def _keep_cycle_ids(self):
        """Create a run-local keep set for current device knowledge.

        The latest cycle per device preserves the newest complete presentation.
        The latest block per device/name preserves the latest state, capability
        mask, internal observation and last-failure evidence even when those
        blocks are acquired less often than electrical cycles.
        """
        self.db.execute("DROP TABLE IF EXISTS temp.retention_keep_cycles")
        self.db.execute("CREATE TEMP TABLE retention_keep_cycles("
                        "cycle_id TEXT PRIMARY KEY)")
        self.db.execute("""INSERT OR IGNORE INTO temp.retention_keep_cycles(cycle_id)
          SELECT cycle_id FROM (
            SELECT cycle_id, ROW_NUMBER() OVER (
              PARTITION BY device_id ORDER BY started_at DESC, cycle_id DESC) AS rn
            FROM cycles) WHERE rn=1""")
        self.db.execute("""INSERT OR IGNORE INTO temp.retention_keep_cycles(cycle_id)
          SELECT cycle_id FROM blocks WHERE block_id IN (
            SELECT MAX(block_id) FROM blocks GROUP BY device_id, name)""")
        self.db.execute("""INSERT OR IGNORE INTO temp.retention_keep_cycles(cycle_id)
          SELECT cycle_id FROM blocks WHERE block_id IN (
            SELECT MAX(block_id) FROM blocks WHERE outcome='success'
            GROUP BY device_id, name)""")
        self.db.commit()

    def _keep_snapshot_ids(self):
        """Latest metadata/diagnostic snapshots remain device knowledge.

        Latest overall and latest completed snapshots cover current presentation;
        one snapshot per device/kind/parameter preserves the last successful
        observation of infrequently acquired fields.
        """
        self.db.execute("DROP TABLE IF EXISTS temp.retention_keep_snapshots")
        self.db.execute("CREATE TEMP TABLE retention_keep_snapshots("
                        "snapshot_id TEXT PRIMARY KEY)")
        self.db.execute("""INSERT OR IGNORE INTO temp.retention_keep_snapshots(snapshot_id)
          SELECT snapshot_id FROM (
            SELECT snapshot_id, ROW_NUMBER() OVER (
              PARTITION BY device_id, kind ORDER BY started_at DESC, snapshot_id DESC) AS rn
            FROM auxiliary_snapshots) WHERE rn=1""")
        self.db.execute("""INSERT OR IGNORE INTO temp.retention_keep_snapshots(snapshot_id)
          SELECT snapshot_id FROM (
            SELECT snapshot_id, ROW_NUMBER() OVER (
              PARTITION BY device_id, kind ORDER BY completed_at DESC, snapshot_id DESC) AS rn
            FROM auxiliary_snapshots WHERE completed_at IS NOT NULL) WHERE rn=1""")
        self.db.execute("""INSERT OR IGNORE INTO temp.retention_keep_snapshots(snapshot_id)
          SELECT s.snapshot_id FROM auxiliary_snapshots s
          JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
          WHERE b.block_id IN (
            SELECT MAX(b2.block_id) FROM auxiliary_blocks b2
            JOIN auxiliary_snapshots s2 ON s2.snapshot_id=b2.snapshot_id
            JOIN auxiliary_values v2 ON v2.block_id=b2.block_id
            GROUP BY s2.device_id, s2.kind, b2.parameter_id)""")
        self.db.commit()

    def _delete_cycle_batch(self, cycle_ids):
        placeholders = ",".join("?" for _ in cycle_ids)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            audit = self.db.execute(
                f"""DELETE FROM provenance_audit WHERE measurement_id IN (
                    SELECT measurement_id FROM measurements
                    WHERE cycle_id IN ({placeholders}))""", cycle_ids).rowcount
            measurements = self.db.execute(
                f"DELETE FROM measurements WHERE cycle_id IN ({placeholders})",
                cycle_ids).rowcount
            blocks = self.db.execute(
                f"DELETE FROM blocks WHERE cycle_id IN ({placeholders})",
                cycle_ids).rowcount
            cycles = self.db.execute(
                f"DELETE FROM cycles WHERE cycle_id IN ({placeholders})",
                cycle_ids).rowcount
            self.db.commit()
            return {"audit": audit, "measurements": measurements,
                    "blocks": blocks, "cycles": cycles}
        except Exception:
            self.db.rollback()
            raise

    def _delete_auxiliary_batch(self, snapshot_ids):
        placeholders = ",".join("?" for _ in snapshot_ids)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            values = self.db.execute(
                f"""DELETE FROM auxiliary_values WHERE block_id IN (
                    SELECT block_id FROM auxiliary_blocks
                    WHERE snapshot_id IN ({placeholders}))""", snapshot_ids).rowcount
            blocks = self.db.execute(
                f"DELETE FROM auxiliary_blocks WHERE snapshot_id IN ({placeholders})",
                snapshot_ids).rowcount
            snapshots = self.db.execute(
                f"DELETE FROM auxiliary_snapshots WHERE snapshot_id IN ({placeholders})",
                snapshot_ids).rowcount
            self.db.commit()
            return {"aux_values": values, "aux_blocks": blocks,
                    "aux_snapshots": snapshots}
        except Exception:
            self.db.rollback()
            raise

    def cleanup_expired(self, cutoff: str, *, batch_cycles: int = 500,
                        batch_aux: int = 250, max_batches: int = 80,
                        time_budget_s: float = 6.0, yield_seconds: float = 0.02) -> dict:
        """Delete expired measurement history in bounded, committed batches.

        The cutoff is compared with the original acquisition timestamp. The
        latest cycle, latest block per device/name and latest auxiliary
        observations are retained as persistent device knowledge. Each batch is
        a short ``BEGIN IMMEDIATE`` transaction, so an interrupted or busy run
        leaves only completed batches behind and can resume safely.
        """
        parsed = datetime.fromisoformat(cutoff)
        if parsed.tzinfo is None:
            raise ValueError("cutoff must include a UTC offset")
        cutoff = parsed.astimezone(timezone.utc).isoformat()
        started = time.monotonic()
        totals = {"cycles": 0, "blocks": 0, "measurements": 0, "audit": 0,
                  "aux_snapshots": 0, "aux_blocks": 0, "aux_values": 0,
                  "batches": 0, "error": None, "busy": False}
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self._keep_cycle_ids()
            devices = [row[0] for row in self.db.execute(
                "SELECT DISTINCT device_id FROM cycles ORDER BY device_id")]
            cycle_batches = 0
            while cycle_batches < max_batches and time.monotonic() - started < time_budget_s:
                batch = []
                for device in devices:
                    remaining = batch_cycles - len(batch)
                    if remaining <= 0:
                        break
                    batch.extend(row[0] for row in self.db.execute("""
                      SELECT cycle_id FROM cycles
                      WHERE device_id=? AND started_at < ?
                        AND cycle_id NOT IN (SELECT cycle_id FROM temp.retention_keep_cycles)
                      ORDER BY started_at LIMIT ?""", (device, cutoff, remaining)))
                if not batch:
                    break
                deleted = self._delete_cycle_batch(batch)
                for key, value in deleted.items():
                    totals[key] += value
                cycle_batches += 1
                totals["batches"] += 1
                if yield_seconds:
                    time.sleep(yield_seconds)
            self._keep_snapshot_ids()
            pairs = [tuple(row) for row in self.db.execute(
                "SELECT DISTINCT device_id,kind FROM auxiliary_snapshots "
                "ORDER BY device_id,kind")]
            aux_batches = 0
            while aux_batches < max_batches and time.monotonic() - started < time_budget_s:
                batch = []
                for device, kind in pairs:
                    remaining = batch_aux - len(batch)
                    if remaining <= 0:
                        break
                    batch.extend(row[0] for row in self.db.execute("""
                      SELECT snapshot_id FROM auxiliary_snapshots
                      WHERE device_id=? AND kind=? AND started_at < ?
                        AND snapshot_id NOT IN (
                          SELECT snapshot_id FROM temp.retention_keep_snapshots)
                      ORDER BY started_at LIMIT ?""",
                      (device, kind, cutoff, remaining)))
                if not batch:
                    break
                deleted = self._delete_auxiliary_batch(batch)
                for key, value in deleted.items():
                    totals[key] += value
                aux_batches += 1
                totals["batches"] += 1
                if yield_seconds:
                    time.sleep(yield_seconds)
            # A cheap indexed probe tells the caller whether catch-up remains.
            backlog = False
            for device in devices:
                if self.db.execute("""SELECT 1 FROM cycles
                    WHERE device_id=? AND started_at < ?
                      AND cycle_id NOT IN (
                        SELECT cycle_id FROM temp.retention_keep_cycles) LIMIT 1""",
                    (device, cutoff)).fetchone():
                    backlog = True
                    break
            if not backlog:
                for device, kind in pairs:
                    if self.db.execute("""SELECT 1 FROM auxiliary_snapshots
                        WHERE device_id=? AND kind=? AND started_at < ?
                          AND snapshot_id NOT IN (
                            SELECT snapshot_id FROM temp.retention_keep_snapshots)
                        LIMIT 1""", (device, kind, cutoff)).fetchone():
                        backlog = True
                        break
            totals["backlog"] = backlog
            totals["cutoff"] = cutoff
            totals["elapsed_seconds"] = round(time.monotonic() - started, 3)
            return totals
        except sqlite3.OperationalError as exc:
            totals["error"] = str(exc)
            totals["busy"] = "busy" in str(exc).lower() or "locked" in str(exc).lower()
            totals["backlog"] = True
            totals["cutoff"] = cutoff
            totals["elapsed_seconds"] = round(time.monotonic() - started, 3)
            return totals

    def retention_plan(self, cutoff: str, *, sample_cycles: int = 200) -> dict:
        """Bounded estimate of expired evidence; no rows are deleted."""
        parsed = datetime.fromisoformat(cutoff)
        if parsed.tzinfo is None:
            raise ValueError("cutoff must include a UTC offset")
        cutoff = parsed.astimezone(timezone.utc).isoformat()
        total_cycles = self.db.execute("SELECT COUNT(*) FROM cycles").fetchone()[0]
        expired_cycles = self.db.execute(
            "SELECT COUNT(*) FROM cycles WHERE started_at < ?", (cutoff,)).fetchone()[0]
        sample = [row[0] for row in self.db.execute(
            "SELECT cycle_id FROM cycles WHERE started_at < ? LIMIT ?",
            (cutoff, max(1, sample_cycles)))]
        if sample:
            placeholders = ",".join("?" for _ in sample)
            sample_measurements = self.db.execute(
                f"SELECT COUNT(*) FROM measurements WHERE cycle_id IN ({placeholders})",
                sample).fetchone()[0]
            sample_blocks = self.db.execute(
                f"SELECT COUNT(*) FROM blocks WHERE cycle_id IN ({placeholders})",
                sample).fetchone()[0]
        else:
            sample_measurements = sample_blocks = 0
        ratio = (sample_measurements / len(sample)) if sample else 0.0
        block_ratio = (sample_blocks / len(sample)) if sample else 0.0
        aux_total = self.db.execute("SELECT COUNT(*) FROM auxiliary_snapshots").fetchone()[0]
        aux_expired = self.db.execute(
            "SELECT COUNT(*) FROM auxiliary_snapshots WHERE started_at < ?",
            (cutoff,)).fetchone()[0]
        return {
            "cutoff": cutoff,
            "total_cycles": total_cycles,
            "expired_cycles": expired_cycles,
            "estimated_expired_measurements": round(ratio * expired_cycles),
            "estimated_expired_blocks": round(block_ratio * expired_cycles),
            "sampled_cycles": len(sample),
            "auxiliary_snapshots_total": aux_total,
            "auxiliary_snapshots_expired": aux_expired,
            "expired_fraction": (expired_cycles / total_cycles) if total_cycles else 0.0,
        }

    def close(self) -> None:
        self.db.close()
