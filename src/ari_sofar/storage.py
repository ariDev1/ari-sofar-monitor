"""Versioned SQLite evidence storage with loss-preserving migrations.

Rolling retention deletes expired history through explicit bounded batches; the
latest device knowledge remains available independently of the recording window.
Schema migrations are additive and serialized through local migration ownership
plus SQLite write transactions; the schema version is re-read after ownership.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from .measurements import BlockResult, DecodedMeasurement, iso
from .migration_lock import MigrationLockError, migration_ownership
from .private_fs import (
    create_private_file, ensure_private_parent, secure_sqlite_files,
)

SCHEMA_VERSION = 9

# Explicit bounded WAL/checkpoint policy.  A larger autocheckpoint interval
# reduces repeated checkpoint rewrites of hot pages while keeping the WAL
# bounded; journal_size_limit truncates an oversized WAL after checkpointing.
# Durability remains FULL (WAL frames are synced before commit acknowledgement).
WAL_AUTOCHECKPOINT_PAGES = 4096
JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024
WAL_SYNCHRONOUS = "FULL"

_LOGGER = logging.getLogger("ari_sofar.storage")


class SchemaVersionError(RuntimeError):
    """Unsupported or unexpected non-additive database schema state."""


SCHEMA_TABLES = (
    """CREATE TABLE IF NOT EXISTS schema_info(version INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS cycles(
      cycle_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, started_at TEXT NOT NULL,
      completed_at TEXT, catalogue_id TEXT NOT NULL, catalogue_version TEXT NOT NULL,
      decoder_version TEXT NOT NULL, overrun INTEGER NOT NULL DEFAULT 0,
      communication_outcome TEXT NOT NULL DEFAULT 'unknown',
      catalogue_compatibility_status TEXT NOT NULL DEFAULT 'unverified')""",
    """CREATE TABLE IF NOT EXISTS blocks(
      block_id INTEGER PRIMARY KEY, cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
      device_id TEXT NOT NULL, name TEXT NOT NULL, start_address INTEGER NOT NULL,
      register_count INTEGER NOT NULL, request_started_at TEXT NOT NULL,
      response_received_at TEXT, latency_ms REAL, outcome TEXT NOT NULL,
      error TEXT, raw_words_json TEXT, decode_outcome TEXT NOT NULL DEFAULT 'not_attempted',
      storage_outcome TEXT NOT NULL DEFAULT 'success', catalogue_id TEXT,
      catalogue_version TEXT, decoder_version TEXT, decode_error TEXT, storage_error TEXT)""",
    """CREATE TABLE IF NOT EXISTS measurements(
      measurement_id INTEGER PRIMARY KEY, cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id),
      device_id TEXT NOT NULL, name TEXT NOT NULL, raw_address INTEGER NOT NULL,
      raw_words_json TEXT NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,
      decoder_version TEXT NOT NULL, semantic_status TEXT NOT NULL,
      catalogue_version TEXT NOT NULL, block_id INTEGER REFERENCES blocks(block_id),
      catalogue_id TEXT, request_started_at TEXT, response_received_at TEXT,
      communication_latency_ms REAL, sign_status TEXT NOT NULL DEFAULT 'unvalidated',
      validation_status TEXT NOT NULL DEFAULT 'unvalidated')""",
    """CREATE TABLE IF NOT EXISTS provenance_audit(
      measurement_id INTEGER PRIMARY KEY, previous_block_id INTEGER,
      resolved_block_id INTEGER, status TEXT NOT NULL,
      audited_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS auxiliary_snapshots(
      snapshot_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, kind TEXT NOT NULL,
      started_at TEXT NOT NULL, completed_at TEXT,
      catalogue_id TEXT NOT NULL, catalogue_version TEXT NOT NULL,
      decoder_version TEXT NOT NULL, compatibility_status TEXT NOT NULL,
      discovery_status TEXT NOT NULL DEFAULT 'legacy_unknown')""",
    """CREATE TABLE IF NOT EXISTS auxiliary_blocks(
      block_id INTEGER PRIMARY KEY,
      snapshot_id TEXT NOT NULL REFERENCES auxiliary_snapshots(snapshot_id),
      parameter_id TEXT NOT NULL, start_address INTEGER NOT NULL,
      register_count INTEGER NOT NULL, request_started_at TEXT NOT NULL,
      response_received_at TEXT, latency_ms REAL, outcome TEXT NOT NULL,
      error TEXT, raw_words_json TEXT, decode_outcome TEXT NOT NULL DEFAULT 'not_run',
      decode_error TEXT, storage_outcome TEXT NOT NULL DEFAULT 'success',
      storage_error TEXT)""",
    """CREATE TABLE IF NOT EXISTS auxiliary_values(
      value_id INTEGER PRIMARY KEY,
      block_id INTEGER NOT NULL UNIQUE REFERENCES auxiliary_blocks(block_id),
      value_json TEXT NOT NULL, unit TEXT NOT NULL,
      interpretation TEXT, semantic_status TEXT NOT NULL,
      definition_source TEXT NOT NULL, decoder_version TEXT NOT NULL)""",
)

# Additive, idempotent evidence-lookup indexes applied at every startup so an
# existing schema-v9 database receives them without a destructive version bump.
_CONTROL_EVIDENCE_INDEXES = (
    ("auxiliary_blocks_control_latest", """CREATE INDEX IF NOT EXISTS
        auxiliary_blocks_control_latest
        ON auxiliary_blocks(parameter_id,outcome,decode_outcome,
            response_received_at DESC,block_id DESC,snapshot_id)"""),
    ("measurements_device_time", """CREATE INDEX IF NOT EXISTS
        measurements_device_time ON measurements(device_id,response_received_at)"""),
    ("auxiliary_snapshots_device_started", """CREATE INDEX IF NOT EXISTS
        auxiliary_snapshots_device_started
        ON auxiliary_snapshots(device_id,started_at DESC,snapshot_id DESC)"""),
    ("auxiliary_blocks_parameter_latest", """CREATE INDEX IF NOT EXISTS
        auxiliary_blocks_parameter_latest
        ON auxiliary_blocks(parameter_id,outcome,response_received_at DESC,
            block_id DESC,snapshot_id)"""),
    ("cycles_device_started_id", """CREATE INDEX IF NOT EXISTS
        cycles_device_started_id
        ON cycles(device_id,started_at DESC,cycle_id DESC)"""),
    ("measurements_operating_state_time", """CREATE INDEX IF NOT EXISTS
        measurements_operating_state_time
        ON measurements(device_id,response_received_at,measurement_id,
            value,cycle_id)
        WHERE name='inverter_operating_state'"""),
    ("auxiliary_values_plan_block_name", """CREATE INDEX IF NOT EXISTS
        auxiliary_values_plan_block_name
        ON auxiliary_values(json_extract(value_json,'$.plan_block_name'))"""),
)

SCHEMA_INDEXES = (
    "CREATE INDEX IF NOT EXISTS cycles_device_time ON cycles(device_id, started_at)",
    "CREATE INDEX IF NOT EXISTS blocks_cycle ON blocks(cycle_id)",
    "CREATE INDEX IF NOT EXISTS blocks_device_name_latest ON blocks(device_id,name,block_id DESC)",
    "CREATE INDEX IF NOT EXISTS blocks_device_outcome_latest ON blocks(device_id,outcome,block_id DESC)",
    "CREATE INDEX IF NOT EXISTS measurements_block_lookup ON measurements(block_id)",
    """CREATE INDEX IF NOT EXISTS measurements_history
      ON measurements(device_id,name,response_received_at,measurement_id)""",
    """CREATE INDEX IF NOT EXISTS measurements_cycle
      ON measurements(cycle_id,measurement_id)""",
    """CREATE INDEX IF NOT EXISTS auxiliary_device_history
      ON auxiliary_snapshots(device_id,kind,started_at,snapshot_id)""",
    """CREATE INDEX IF NOT EXISTS blocks_device_name_time
      ON blocks(device_id,name,request_started_at)""",
    # v9 additive query indexes
    """CREATE INDEX IF NOT EXISTS measurements_latest
      ON measurements(device_id,name,measurement_id DESC)""",
    """CREATE INDEX IF NOT EXISTS blocks_calculated_series
      ON blocks(device_id,name,outcome,response_received_at,block_id)""",
    """CREATE INDEX IF NOT EXISTS blocks_device_block_desc
      ON blocks(device_id,block_id DESC)""",
    "CREATE INDEX IF NOT EXISTS cycles_started_at ON cycles(started_at)",
    """CREATE INDEX IF NOT EXISTS auxiliary_blocks_snapshot
      ON auxiliary_blocks(snapshot_id)""",
    *(statement for _name, statement in _CONTROL_EVIDENCE_INDEXES),
)


class Store:
    def __init__(self, path: str | Path, *, history_enabled: bool = True,
                 defer_additive_indexes: bool = False):
        self.path = str(path)
        # Shared-snapshot ARI workers keep the authoritative history on Omarchy;
        # this switch disables only continuous cycle/measurement inserts while
        # retaining auxiliary diagnostics/control evidence and schema access.
        self.history_enabled = bool(history_enabled)
        # The Viewer service defers post-v9 additive index builds to a
        # background thread so a large historical database cannot block HTTP
        # bind/readiness beyond the lifecycle startup bound.  Schema-version
        # migrations remain synchronous/fail-closed.
        self.defer_additive_indexes = bool(defer_additive_indexes)
        self.pending_additive_indexes: list[str] = []
        self._ephemeral_block_id = 0
        # auto_vacuum only takes effect for a freshly created store before the
        # first table is created.  Existing stores keep their current
        # auto_vacuum setting (legacy stores may still be 0 until an explicit
        # operator-approved offline compaction/rebuild).
        try:
            existing = Path(self.path)
            fresh_store = not existing.exists() or existing.stat().st_size == 0
        except OSError:
            fresh_store = False
        ensure_private_parent(self.path)
        if fresh_store:
            create_private_file(self.path)
        with migration_ownership(self.path):
            self.db = sqlite3.connect(
                self.path, timeout=30, check_same_thread=False)
            secure_sqlite_files(self.path)
            self.db.execute("PRAGMA busy_timeout=30000")
            if fresh_store:
                self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute(f"PRAGMA synchronous={WAL_SYNCHRONOUS}")
            self.db.execute(
                f"PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES}")
            self.db.execute(
                f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT_BYTES}")
            self.db.execute("PRAGMA foreign_keys=ON")
            secure_sqlite_files(self.path)
        self._txn_depth = 0
        self._savepoint_counter = 0
        self._initialize()
        self.schema_version = int(self._schema_version() or SCHEMA_VERSION)
        secure_sqlite_files(self.path)

    def _secure_files(self) -> None:
        secure_sqlite_files(self.path)

    # ---- transactions -----------------------------------------------------
    def _commit(self) -> None:
        """Commit unless a managed outer transaction owns the boundary."""
        if self._txn_depth == 0:
            self.db.commit()
            self._secure_files()

    @contextmanager
    def transaction(self):
        """Atomic write transaction with nested savepoint isolation.

        A top-level transaction uses BEGIN IMMEDIATE and commits/rolls back as
        one unit; nested uses savepoints so an individual storage failure can
        be isolated without rolling back previously committed raw evidence.
        """
        if self._txn_depth:
            self._savepoint_counter += 1
            name = f"sofar_sp_{self._savepoint_counter}"
            self.db.execute(f"SAVEPOINT {name}")
            self._txn_depth += 1
            try:
                yield
            except BaseException:
                try:
                    self.db.execute(f"ROLLBACK TO {name}")
                    self.db.execute(f"RELEASE {name}")
                except sqlite3.Error:
                    # SQLite can roll back the whole transaction itself on
                    # SQLITE_FULL/IO errors, removing savepoints.  Never mask
                    # the original failure or leave a stale depth counter.
                    try:
                        self.db.rollback()
                    except sqlite3.Error:
                        pass
                    self._txn_depth = 0
                else:
                    self._txn_depth -= 1
                raise
            else:
                self.db.execute(f"RELEASE {name}")
                self._txn_depth -= 1
            return
        self.db.execute("BEGIN IMMEDIATE")
        self._txn_depth = 1
        try:
            yield
        except BaseException:
            self.db.rollback()
            self._txn_depth = 0
            raise
        else:
            self.db.commit()
            self._txn_depth = 0
            self._secure_files()

    # ---- schema initialization / additive migrations ----------------------
    def _schema_version(self) -> int | None:
        row = self.db.execute("SELECT version FROM schema_info LIMIT 1").fetchone()
        return row[0] if row is not None else None

    def _create_fresh_schema(self) -> None:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for statement in SCHEMA_TABLES:
                self.db.execute(statement)
            for statement in SCHEMA_INDEXES:
                self.db.execute(statement)
            self.db.execute("DELETE FROM schema_info")
            self.db.execute("INSERT INTO schema_info VALUES (?)", (SCHEMA_VERSION,))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _columns(self, table: str) -> set[str]:
        return {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}

    def _missing_additive_indexes(self) -> list[tuple[str, str]]:
        existing = {row[0] for row in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        return [(name, statement)
                for name, statement in _CONTROL_EVIDENCE_INDEXES
                if name not in existing]

    def _create_additive_indexes(
            self, missing: list[tuple[str, str]], *,
            stop_event=None) -> list[str]:
        """Create each missing additive index in its own transaction.

        Per-index commits bound lock duration and preserve completed indexes
        if a later index build is interrupted or the service stops.
        """
        created: list[str] = []
        for name, statement in missing:
            if stop_event is not None and stop_event.is_set():
                break
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute(statement)
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            created.append(name)
        return created

    def _ensure_additive_indexes(self) -> list[str]:
        """Apply additive IF NOT EXISTS indexes to an already-current DB.

        Existing evidence rows and schema_info.version are preserved. The
        statements are skipped entirely when every index is already present.
        """
        missing = self._missing_additive_indexes()
        if not missing:
            self.pending_additive_indexes = []
            return []
        created = self._create_additive_indexes(missing)
        self.pending_additive_indexes = [
            name for name, _statement in self._missing_additive_indexes()]
        return created

    def ensure_additive_indexes(self, *, stop_event=None) -> list[str]:
        """Build any pending additive indexes under migration ownership."""
        with migration_ownership(self.path):
            missing = self._missing_additive_indexes()
            if not missing:
                self.pending_additive_indexes = []
                return []
            created = self._create_additive_indexes(
                missing, stop_event=stop_event)
            self.pending_additive_indexes = [
                name for name, _statement in self._missing_additive_indexes()]
            return created

    def _run_migration(self, expected: int, target: int, body) -> bool:
        """Run one additive migration transactionally, re-checking its version."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            current = self._schema_version()
            if current is None:
                raise SchemaVersionError(
                    "Database schema_info is empty while migrating "
                    f"v{expected} to v{target}")
            if current >= target:
                self.db.rollback()
                return False
            if current != expected:
                raise SchemaVersionError(
                    f"Unexpected database schema version {current} while "
                    f"migrating v{expected} to v{target}; refusing unsafe change")
            body()
            self.db.execute("UPDATE schema_info SET version=?", (target,))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return True

    def _initialize(self) -> None:
        try:
            with migration_ownership(self.path):
                has_schema = self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='schema_info'").fetchone()
                if not has_schema:
                    self._create_fresh_schema()
                    return
                current = self._schema_version()
                if current is None:
                    # Legacy initialization created an empty version table;
                    # preserve the historical v3 starting point.
                    self.db.execute("INSERT INTO schema_info VALUES (3)")
                    self.db.commit()
                    current = 3
                if current > SCHEMA_VERSION:
                    raise SchemaVersionError(
                        f"Unsupported database schema version {current} "
                        f"(newer than supported v{SCHEMA_VERSION}); refusing to "
                        "downgrade or replace the database. No files were changed.")
                migrations = (
                    (1, 2, self._migrate_v1_to_v2),
                    (2, 3, self._migrate_v2_to_v3),
                    (3, 4, self._migrate_v3_to_v4),
                    (4, 5, self._migrate_v4_to_v5),
                    (5, 6, self._migrate_v5_to_v6),
                    (6, 7, self._migrate_v6_to_v7),
                    (7, 8, self._migrate_v7_to_v8),
                    (8, 9, self._migrate_v8_to_v9),
                )
                for expected, target, method in migrations:
                    if current >= SCHEMA_VERSION:
                        break
                    if current != expected:
                        continue
                    applied = self._run_migration(expected, target, method)
                    current = self._schema_version()
                    if applied:
                        _LOGGER.info("event=schema_migration applied=v%d->v%d database=%s",
                                     expected, target, self.path)
                if current != SCHEMA_VERSION:
                    raise SchemaVersionError(
                        f"Unsupported database schema version {current}")
                if self.defer_additive_indexes:
                    self.pending_additive_indexes = [
                        name for name, _statement in
                        self._missing_additive_indexes()]
                else:
                    self._ensure_additive_indexes()
        except MigrationLockError:
            _LOGGER.error("event=migration_ownership_failure database=%s", self.path)
            raise

    def _migrate_v1_to_v2(self):
        """Add provenance/status fields; never rewrite original evidence columns."""
        for name, declaration in (
                ("decode_outcome", "TEXT NOT NULL DEFAULT 'legacy_unknown'"),
                ("storage_outcome", "TEXT NOT NULL DEFAULT 'legacy_unknown'"),
                ("catalogue_id", "TEXT"), ("catalogue_version", "TEXT"),
                ("decoder_version", "TEXT"), ("decode_error", "TEXT"),
                ("storage_error", "TEXT")):
            self.db.execute(f"ALTER TABLE blocks ADD COLUMN {name} {declaration}")
        self.db.execute(
            "ALTER TABLE cycles ADD COLUMN communication_outcome "
            "TEXT NOT NULL DEFAULT 'legacy_unknown'")
        self.db.execute(
            "ALTER TABLE measurements ADD COLUMN block_id INTEGER "
            "REFERENCES blocks(block_id)")
        self.db.execute("ALTER TABLE measurements ADD COLUMN catalogue_id TEXT")
        self.db.execute("ALTER TABLE measurements ADD COLUMN request_started_at TEXT")
        self.db.execute("ALTER TABLE measurements ADD COLUMN response_received_at TEXT")
        self.db.execute(
            "ALTER TABLE measurements ADD COLUMN communication_latency_ms REAL")
        self.db.execute(
            "ALTER TABLE measurements ADD COLUMN sign_status "
            "TEXT NOT NULL DEFAULT 'legacy_unknown'")
        self.db.execute(
            "ALTER TABLE measurements ADD COLUMN validation_status "
            "TEXT NOT NULL DEFAULT 'legacy_unknown'")
        for mid, cycle, device, address, words in self.db.execute(
                "SELECT measurement_id,cycle_id,device_id,raw_address,"
                "raw_words_json FROM measurements"):
            matches = self._matching_blocks(cycle, device, address, words)
            if len(matches) == 1:
                self.db.execute(
                    "UPDATE measurements SET block_id=? WHERE measurement_id=?",
                    (matches[0], mid))
        self.db.execute(
            "UPDATE measurements SET catalogue_id=(SELECT catalogue_id FROM cycles "
            "WHERE cycles.cycle_id=measurements.cycle_id)")
        self.db.execute("""UPDATE measurements SET
          request_started_at=(SELECT request_started_at FROM blocks WHERE block_id=measurements.block_id),
          response_received_at=(SELECT response_received_at FROM blocks WHERE block_id=measurements.block_id),
          communication_latency_ms=(SELECT latency_ms FROM blocks WHERE block_id=measurements.block_id)""")

    def _migrate_v2_to_v3(self):
        """Record device-specific catalogue compatibility without altering evidence."""
        self.db.execute(
            "ALTER TABLE cycles ADD COLUMN catalogue_compatibility_status "
            "TEXT NOT NULL DEFAULT 'legacy_unknown'")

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
        self.db.execute("""CREATE TABLE IF NOT EXISTS provenance_audit(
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
                self.db.execute(
                    "UPDATE measurements SET block_id=?,request_started_at=NULL,"
                    "response_received_at=NULL,communication_latency_ms=NULL "
                    "WHERE measurement_id=?", (resolved, mid))
                if resolved is not None:
                    self.db.execute("""UPDATE measurements SET
                      request_started_at=(SELECT request_started_at FROM blocks WHERE block_id=?),
                      response_received_at=(SELECT response_received_at FROM blocks WHERE block_id=?),
                      communication_latency_ms=(SELECT latency_ms FROM blocks WHERE block_id=?)
                      WHERE measurement_id=?""",
                      (resolved, resolved, resolved, mid))
            if status != "verified":
                self.db.execute(
                    "INSERT OR REPLACE INTO provenance_audit VALUES(?,?,?,?,?)",
                    (mid, old, resolved, status, at))
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS blocks_device_name_latest "
            "ON blocks(device_id,name,block_id DESC)")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS blocks_device_outcome_latest "
            "ON blocks(device_id,outcome,block_id DESC)")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS measurements_block_lookup "
            "ON measurements(block_id)")

    def provenance_issues(self):
        """Historical unresolved and repaired links, with original linkage retained."""
        return self.db.execute("""SELECT measurement_id,previous_block_id,resolved_block_id,status
                                  FROM provenance_audit ORDER BY measurement_id""").fetchall()

    def _migrate_v4_to_v5(self):
        """Only add query indexes; all evidence and provenance remain untouched."""
        self.db.execute("""CREATE INDEX IF NOT EXISTS measurements_history
          ON measurements(device_id,name,response_received_at,measurement_id)""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS measurements_cycle
          ON measurements(cycle_id,measurement_id)""")

    def _migrate_v5_to_v6(self):
        """Only additive auxiliary tables; keep every electrical row untouched."""
        self.db.execute("""CREATE TABLE IF NOT EXISTS auxiliary_snapshots(
          snapshot_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, kind TEXT NOT NULL,
          started_at TEXT NOT NULL, completed_at TEXT,
          catalogue_id TEXT NOT NULL, catalogue_version TEXT NOT NULL,
          decoder_version TEXT NOT NULL, compatibility_status TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS auxiliary_blocks(
          block_id INTEGER PRIMARY KEY,
          snapshot_id TEXT NOT NULL REFERENCES auxiliary_snapshots(snapshot_id),
          parameter_id TEXT NOT NULL, start_address INTEGER NOT NULL,
          register_count INTEGER NOT NULL, request_started_at TEXT NOT NULL,
          response_received_at TEXT, latency_ms REAL, outcome TEXT NOT NULL,
          error TEXT, raw_words_json TEXT, decode_outcome TEXT NOT NULL DEFAULT 'not_run',
          decode_error TEXT, storage_outcome TEXT NOT NULL DEFAULT 'success',
          storage_error TEXT)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS auxiliary_values(
          value_id INTEGER PRIMARY KEY,
          block_id INTEGER NOT NULL UNIQUE REFERENCES auxiliary_blocks(block_id),
          value_json TEXT NOT NULL, unit TEXT NOT NULL,
          interpretation TEXT, semantic_status TEXT NOT NULL,
          definition_source TEXT NOT NULL, decoder_version TEXT NOT NULL)""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS auxiliary_device_history
          ON auxiliary_snapshots(device_id,kind,started_at,snapshot_id)""")

    def _migrate_v6_to_v7(self):
        """Only add lifecycle state; leave every existing auxiliary word untouched."""
        if "discovery_status" not in self._columns("auxiliary_snapshots"):
            self.db.execute("""ALTER TABLE auxiliary_snapshots ADD COLUMN
                discovery_status TEXT NOT NULL DEFAULT 'legacy_unknown'""")

    def _migrate_v7_to_v8(self):
        """Additive index for bounded failure-marker queries.

        Measured on the 3.4 GB operational snapshot, ``series_failures`` took
        about 195 ms per history channel because the name index could not
        constrain the time range. No stored row is rewritten.
        """
        self.db.execute("""CREATE INDEX IF NOT EXISTS blocks_device_name_time
          ON blocks(device_id,name,request_started_at)""")

    def _migrate_v8_to_v9(self):
        """Additive, measured query indexes for fixed-window/scaling queries.

        No evidence row is rewritten. Each index targets a verified query plan
        documented in docs/database-migration.md.
        """
        self.db.execute("""CREATE INDEX IF NOT EXISTS measurements_latest
          ON measurements(device_id,name,measurement_id DESC)""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS blocks_calculated_series
          ON blocks(device_id,name,outcome,response_received_at,block_id)""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS blocks_device_block_desc
          ON blocks(device_id,block_id DESC)""")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS cycles_started_at ON cycles(started_at)")
        self.db.execute("""CREATE INDEX IF NOT EXISTS auxiliary_blocks_snapshot
          ON auxiliary_blocks(snapshot_id)""")

    # ---- auxiliary persistence -------------------------------------------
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

    def finish_auxiliary(self, snapshot_id, completed_at, status="legacy_unknown"):
        self.db.execute("""UPDATE auxiliary_snapshots
            SET completed_at=?,discovery_status=? WHERE snapshot_id=?""",
                        (completed_at, status, snapshot_id))
        self.db.commit()

    def begin_cycle(self, cycle_id: str, device_id: str, started_at: str,
                    catalogue_id: str, catalogue_version: str, decoder_version: str,
                    compatibility_status: str = "unverified") -> None:
        if not self.history_enabled:
            return
        self.db.execute("""INSERT INTO cycles(cycle_id,device_id,started_at,catalogue_id,
                           catalogue_version,decoder_version,catalogue_compatibility_status)
                           VALUES(?,?,?,?,?,?,?)""",
                        (cycle_id, device_id, started_at, catalogue_id, catalogue_version,
                         decoder_version, compatibility_status))
        self._commit()

    def add_block(self, cycle_id: str, device_id: str, block: BlockResult,
                  catalogue_id: str | None = None, catalogue_version: str | None = None,
                  decoder_version: str | None = None) -> int:
        if not self.history_enabled:
            self._ephemeral_block_id += 1
            return self._ephemeral_block_id
        cursor = self.db.execute("""INSERT INTO blocks(cycle_id,device_id,name,start_address,register_count,
          request_started_at,response_received_at,latency_ms,outcome,error,raw_words_json,
          catalogue_id,catalogue_version,decoder_version,storage_outcome)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (cycle_id, device_id, block.name, block.address, block.count,
           iso(block.request_started_at), iso(block.response_received_at), block.latency_ms,
           block.outcome, block.error, json.dumps(block.raw) if block.raw is not None else None,
           catalogue_id, catalogue_version, decoder_version, "success"))
        self._commit()
        return cursor.lastrowid

    def set_decode_outcome(self, block_id: int, outcome: str, error: str | None = None):
        if not self.history_enabled:
            return
        self.db.execute("UPDATE blocks SET decode_outcome=?, decode_error=? WHERE block_id=?",
                        (outcome, error, block_id))
        self._commit()

    def set_storage_outcome(self, block_id: int, outcome: str, error: str | None = None):
        if not self.history_enabled:
            return
        self.db.execute("UPDATE blocks SET storage_outcome=?, storage_error=? WHERE block_id=?",
                        (outcome, error, block_id))
        self._commit()

    def add_measurements(self, cycle_id: str, device_id: str, catalogue_id: str,
                         catalogue_version: str, block_id: int, block: BlockResult,
                         measurements: tuple[DecodedMeasurement, ...],
                         sign_status: dict[str, str] | None = None) -> None:
        if not self.history_enabled:
            return
        rows = [
            (cycle_id, device_id, m.measurement_id, m.raw_address,
             json.dumps(m.raw_words), m.value, m.unit, m.decoder_version,
             m.semantic_status, catalogue_version, block_id, catalogue_id,
             iso(block.request_started_at), iso(block.response_received_at),
             block.latency_ms,
             (sign_status or {}).get(m.measurement_id, "unvalidated"),
             m.semantic_status)
            for m in measurements
        ]
        statement = """INSERT INTO measurements(cycle_id,device_id,name,raw_address,raw_words_json,
          value,unit,decoder_version,semantic_status,catalogue_version,block_id,catalogue_id,
          request_started_at,response_received_at,communication_latency_ms,sign_status,validation_status)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
        if self._txn_depth:
            self._savepoint_counter += 1
            name = f"sofar_measurements_{self._savepoint_counter}"
            self.db.execute(f"SAVEPOINT {name}")
            try:
                self.db.executemany(statement, rows)
            except BaseException:
                try:
                    self.db.execute(f"ROLLBACK TO {name}")
                    self.db.execute(f"RELEASE {name}")
                except sqlite3.Error:
                    try:
                        self.db.rollback()
                    except sqlite3.Error:
                        pass
                    self._txn_depth = 0
                raise
            else:
                self.db.execute(f"RELEASE {name}")
            return
        try:
            self.db.executemany(statement, rows)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def finish_cycle(self, cycle_id: str, completed_at: str, overrun: bool = False,
                     communication_outcome: str = "success") -> None:
        if not self.history_enabled:
            return
        self.db.execute("UPDATE cycles SET completed_at=?, overrun=?, communication_outcome=? WHERE cycle_id=?",
                        (completed_at, int(overrun), communication_outcome, cycle_id))
        self._commit()

    def record_connection_failure(self, cycle_id: str, device_id: str, at: str,
                                  catalogue_id: str, catalogue_version: str,
                                  decoder_version: str, error: str,
                                  compatibility_status: str = "unverified",
                                  failure_outcome: str = "connection_error") -> None:
        if not self.history_enabled:
            return
        with self.transaction():
            self.begin_cycle(cycle_id, device_id, at, catalogue_id, catalogue_version,
                             decoder_version, compatibility_status)
            moment = datetime.fromisoformat(at)
            block = BlockResult("connection", 0, 0, moment, None, None, None,
                                failure_outcome, error)
            self.add_block(cycle_id, device_id, block, catalogue_id,
                           catalogue_version, decoder_version)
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
        # Index-ordered bounded lookups instead of full history partitions.
        last_device = None
        while True:
            if last_device is None:
                row = self.db.execute(
                    "SELECT device_id FROM cycles ORDER BY device_id LIMIT 1"
                ).fetchone()
            else:
                row = self.db.execute(
                    "SELECT device_id FROM cycles WHERE device_id>? "
                    "ORDER BY device_id LIMIT 1", (last_device,)).fetchone()
            if row is None:
                break
            last_device = row[0]
            latest = self.db.execute(
                "SELECT cycle_id FROM cycles WHERE device_id=? "
                "ORDER BY started_at DESC, cycle_id DESC LIMIT 1",
                (last_device,)).fetchone()
            if latest is not None:
                self.db.execute(
                    "INSERT OR IGNORE INTO temp.retention_keep_cycles(cycle_id) "
                    "VALUES(?)", (latest[0],))
        last_pair = None
        while True:
            if last_pair is None:
                row = self.db.execute(
                    "SELECT device_id,name FROM blocks ORDER BY device_id,name "
                    "LIMIT 1").fetchone()
            else:
                row = self.db.execute(
                    "SELECT device_id,name FROM blocks "
                    "WHERE (device_id,name)>(?,?) ORDER BY device_id,name LIMIT 1",
                    last_pair).fetchone()
            if row is None:
                break
            last_pair = (row[0], row[1])
            latest = self.db.execute(
                "SELECT cycle_id FROM blocks WHERE device_id=? AND name=? "
                "ORDER BY block_id DESC LIMIT 1", last_pair).fetchone()
            if latest is not None:
                self.db.execute(
                    "INSERT OR IGNORE INTO temp.retention_keep_cycles(cycle_id) "
                    "VALUES(?)", (latest[0],))
            latest_success = self.db.execute(
                "SELECT cycle_id FROM blocks WHERE device_id=? AND name=? "
                "AND outcome='success' ORDER BY block_id DESC LIMIT 1",
                last_pair).fetchone()
            if latest_success is not None:
                self.db.execute(
                    "INSERT OR IGNORE INTO temp.retention_keep_cycles(cycle_id) "
                    "VALUES(?)", (latest_success[0],))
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

    def checkpoint_passive(self) -> dict[str, object]:
        """Run one bounded, non-blocking PASSIVE WAL checkpoint.

        PASSIVE never waits on readers/writers and does not truncate the WAL
        directly; an oversized WAL is truncated by SQLite's journal_size_limit
        after checkpointing.  Full VACUUM is never run automatically.
        """
        try:
            row = self.db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        except sqlite3.Error as exc:
            return {"ok": False, "mode": "PASSIVE",
                    "error": f"{type(exc).__name__}: {exc}"}
        if row is None:
            return {"ok": True, "mode": "PASSIVE", "busy": False,
                    "log_frames": None, "checkpointed_frames": None}
        return {
            "ok": True,
            "mode": "PASSIVE",
            "busy": bool(row[0]),
            "log_frames": int(row[1]) if row[1] is not None else None,
            "checkpointed_frames": (
                int(row[2]) if row[2] is not None else None),
        }

    def incremental_reclaim(self, max_pages: int = 64) -> dict[str, object]:
        """Reclaim at most ``max_pages`` freelist pages on a fresh/incremental store.

        Only stores configured with ``auto_vacuum=INCREMENTAL`` reclaim pages;
        legacy ``auto_vacuum=NONE`` stores return a clear skipped result and
        require explicit operator-approved offline compaction.  This is a
        bounded non-blocking opportunistic step used after retention cleanup;
        full VACUUM is never run automatically.
        """
        bounded = max(0, int(max_pages))
        try:
            auto_vacuum = int(self.db.execute(
                "PRAGMA auto_vacuum").fetchone()[0] or 0)
            if auto_vacuum != 2:
                return {"ok": True, "skipped": "auto_vacuum_not_incremental",
                        "auto_vacuum": auto_vacuum, "reclaimed_pages": 0,
                        "freelist_before": None, "freelist_after": None}
            if bounded <= 0:
                return {"ok": True, "skipped": "max_pages_zero",
                        "auto_vacuum": auto_vacuum, "reclaimed_pages": 0,
                        "freelist_before": None, "freelist_after": None}
            self.db.commit()
            freelist_before = int(self.db.execute(
                "PRAGMA freelist_count").fetchone()[0] or 0)
            self.db.execute(f"PRAGMA incremental_vacuum({bounded})").fetchall()
            self.db.commit()
            freelist_after = int(self.db.execute(
                "PRAGMA freelist_count").fetchone()[0] or 0)
            return {
                "ok": True,
                "skipped": None,
                "auto_vacuum": auto_vacuum,
                "max_pages": bounded,
                "freelist_before": freelist_before,
                "freelist_after": freelist_after,
                "reclaimed_pages": max(0, freelist_before - freelist_after),
            }
        except sqlite3.Error as exc:
            try:
                self.db.rollback()
            except sqlite3.Error:
                pass
            return {"ok": False, "skipped": None, "auto_vacuum": None,
                    "reclaimed_pages": 0, "freelist_before": None,
                    "freelist_after": None,
                    "error": f"{type(exc).__name__}: {exc}"}

    def close(self) -> None:
        try:
            self.db.close()
        finally:
            self._secure_files()
