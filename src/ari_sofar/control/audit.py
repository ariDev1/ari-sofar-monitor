"""Separate simulated control audit store with hash-chained integrity."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Mapping
import uuid

from ari_sofar.control.models import EXECUTION_CLASSIFICATIONS
from ari_sofar.ems.models import iso_now
from ari_sofar.storage_support import open_sqlite_readonly
from ari_sofar.private_fs import (create_private_file, ensure_private_parent,
                                 secure_sqlite_files)

CONTROL_AUDIT_SCHEMA_VERSION = 1
_SECRET_KEYS = ("token", "secret", "password", "credential", "authorization_header",
                "cookie", "api_key")


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(secret in lowered for secret in _SECRET_KEYS):
                result[key] = "[REDACTED]"
            else:
                result[key] = _redact(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)



def _safe_json(value: Any) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _assert_simulated(payload: Any, path: str = "payload") -> None:
    if isinstance(payload, Mapping):
        if payload.get("physical_transmission") is True:
            raise ValueError(f"{path}.physical_transmission must be false")
        classification = payload.get("execution_classification")
        if classification is not None and classification not in EXECUTION_CLASSIFICATIONS:
            raise ValueError(
                f"{path}.execution_classification {classification!r} is unsupported or "
                "unavailable (physical inverter execution is forbidden in Phase 5)")
        for key, value in payload.items():
            _assert_simulated(value, f"{path}.{key}")
    elif isinstance(payload, (list, tuple)):
        for index, value in enumerate(payload):
            _assert_simulated(value, f"{path}[{index}]")


def _hash_entry(previous_hash: str, payload: Mapping[str, Any]) -> str:
    body = _canonical(dict(payload))
    return hashlib.sha256((previous_hash + "|" + body).encode("utf-8")).hexdigest()


class ControlAuditStore:
    """Research-only simulated control audit SQLite store (separate from EMS)."""

    def __init__(self, path: str | Path, *, read_only: bool = False):
        self.path = str(path)
        db_path = Path(path)
        self.read_only = bool(read_only)
        if self.read_only:
            self.db = open_sqlite_readonly(
                db_path, timeout=30, check_same_thread=False,
                busy_timeout_ms=30000)
            self._lock = threading.RLock()
            return
        ensure_private_parent(db_path)
        create_private_file(db_path)
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        secure_sqlite_files(self.path)
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._lock = threading.RLock()
        self._initialize()
        secure_sqlite_files(self.path)

    def _commit(self):
        self.db.commit()
        secure_sqlite_files(self.path)

    def _initialize(self):
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS control_audit_schema_info(version INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS control_sessions(
            session_id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            device_id TEXT NOT NULL,
            firmware TEXT,
            operator TEXT,
            authorization_json TEXT,
            status TEXT NOT NULL,
            physical_transmission INTEGER NOT NULL DEFAULT 0 CHECK(physical_transmission=0)
          );
          CREATE TABLE IF NOT EXISTS control_audit_events(
            event_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES control_sessions(session_id) ON DELETE CASCADE,
            sequence INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS control_audit_events_session
            ON control_audit_events(session_id, sequence);
          CREATE TABLE IF NOT EXISTS control_commands(
            command_audit_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES control_sessions(session_id) ON DELETE CASCADE,
            recorded_at TEXT NOT NULL,
            command_id TEXT NOT NULL,
            command_type TEXT NOT NULL,
            device_id TEXT NOT NULL,
            firmware TEXT,
            payload_json TEXT NOT NULL,
            validation_result TEXT,
            encoded_words_json TEXT,
            simulated_transmission_result_json TEXT,
            simulated_readback_json TEXT,
            state_transitions_json TEXT,
            watchdog_events_json TEXT,
            abort_events_json TEXT,
            restoration_outcome_json TEXT,
            physical_transmission INTEGER NOT NULL DEFAULT 0 CHECK(physical_transmission=0)
          );
          CREATE INDEX IF NOT EXISTS control_commands_session
            ON control_commands(session_id, command_audit_id);
          CREATE TABLE IF NOT EXISTS physical_audit_events(
            event_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES control_sessions(session_id) ON DELETE CASCADE,
            sequence INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS physical_audit_events_session
            ON physical_audit_events(session_id, sequence);
          CREATE TABLE IF NOT EXISTS physical_commands(
            command_audit_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES control_sessions(session_id) ON DELETE CASCADE,
            recorded_at TEXT NOT NULL,
            command_id TEXT NOT NULL,
            command_type TEXT NOT NULL,
            device_id TEXT NOT NULL,
            firmware TEXT,
            payload_json TEXT NOT NULL,
            validation_result_json TEXT,
            transmission_result_json TEXT,
            readback_json TEXT,
            electrical_before_json TEXT,
            electrical_after_json TEXT,
            restoration_outcome_json TEXT,
            physical_transmission INTEGER NOT NULL CHECK(physical_transmission IN (0,1)),
            execution_classification TEXT NOT NULL,
            chain_hash TEXT);
          CREATE INDEX IF NOT EXISTS physical_commands_session
            ON physical_commands(session_id, command_audit_id);
          CREATE TABLE IF NOT EXISTS physical_command_chain_heads(
            session_id TEXT PRIMARY KEY
              REFERENCES control_sessions(session_id) ON DELETE CASCADE,
            row_count INTEGER NOT NULL,
            head_hash TEXT NOT NULL);
        """)
        columns = {
            row[1] for row in self.db.execute(
                "PRAGMA table_info(physical_commands)")}
        if "chain_hash" not in columns:
            self.db.execute(
                "ALTER TABLE physical_commands ADD COLUMN chain_hash TEXT")
        self._backfill_physical_command_chains()
        row = self.db.execute(
            "SELECT version FROM control_audit_schema_info LIMIT 1").fetchone()
        if row is None:
            self.db.execute("INSERT INTO control_audit_schema_info VALUES (?)",
                            (CONTROL_AUDIT_SCHEMA_VERSION,))
            self._commit()
        elif row[0] != CONTROL_AUDIT_SCHEMA_VERSION:
            version = row[0]
            self.db.close()
            raise RuntimeError(f"Unsupported control audit schema version {version}")

    def close(self):
        try:
            self.db.close()
        finally:
            if not self.read_only:
                secure_sqlite_files(self.path)

    def begin_session(self, *, device_id: str, firmware: str | None,
                      operator: str | None,
                      authorization: Mapping[str, Any] | None = None,
                      started_at: str | None = None,
                      execution_classification: str = "unit_simulation") -> str:
        if execution_classification not in EXECUTION_CLASSIFICATIONS:
            raise ValueError(
                "Unsupported or unavailable execution classification; physical "
                "inverter execution is forbidden in Phase 5")
        session_id = str(uuid.uuid4())
        auth = _redact(dict(authorization or {}))
        auth["execution_classification"] = execution_classification
        _assert_simulated(auth)
        self.db.execute(
            """INSERT INTO control_sessions(session_id,started_at,device_id,
               firmware,operator,authorization_json,status,physical_transmission)
               VALUES(?,?,?,?,?,?,?,0)""",
            (session_id, started_at or iso_now(), device_id, firmware,
             operator, _canonical(auth), "in_progress"))
        self._commit()
        return session_id

    def _last_hash(self, session_id: str) -> tuple[int, str]:
        row = self.db.execute(
            """SELECT sequence,entry_hash FROM control_audit_events
               WHERE session_id=? ORDER BY sequence DESC LIMIT 1""",
            (session_id,)).fetchone()
        return (0, "GENESIS") if row is None else (int(row[0]), str(row[1]))

    def record_event(self, session_id: str, event_type: str,
                     payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        _assert_simulated(payload or {})
        clean = _redact(dict(payload or {}))
        clean["physical_transmission"] = False
        _assert_simulated(clean)
        clean["record_kind"] = clean.get("record_kind", "control_simulated_audit")
        if clean["record_kind"] == "ems_shadow_decision":
            raise ValueError("Control audit records must be distinguishable from EMS shadow decisions")
        with self._lock:
            # Serialize the read-last-hash + insert across separate store
            # instances/processes; a plain SELECT then INSERT can race and
            # fork the hash chain under concurrent writers.
            self.db.execute("BEGIN IMMEDIATE")
            try:
                sequence, previous_hash = self._last_hash(session_id)
                sequence += 1
                created_at = iso_now()
                record = {
                    "session_id": session_id, "sequence": sequence,
                    "created_at": created_at, "event_type": event_type,
                    "payload": clean, "previous_hash": previous_hash,
                }
                entry_hash = _hash_entry(previous_hash, record)
                self.db.execute(
                    """INSERT INTO control_audit_events(session_id,sequence,
                       created_at,event_type,payload_json,previous_hash,entry_hash)
                       VALUES(?,?,?,?,?,?,?)""",
                    (session_id, sequence, created_at, event_type,
                     _canonical(clean), previous_hash, entry_hash))
                self._commit()
            except BaseException:
                self.db.rollback()
                raise
            return {**record, "entry_hash": entry_hash}

    def record_command(self, session_id: str, *, command: Any,
                       validation_result: Mapping[str, Any] | None = None,
                       simulated_transmission_result: Mapping[str, Any] | None = None,
                       simulated_readback: Mapping[str, Any] | None = None,
                       state_transitions: Any = None,
                       watchdog_events: Any = None, abort_events: Any = None,
                       restoration_outcome: Mapping[str, Any] | None = None,
                       execution_classification: str = "unit_simulation",
                       bench_transaction: Mapping[str, Any] | None = None
                       ) -> int:
        if execution_classification not in EXECUTION_CLASSIFICATIONS:
            raise ValueError(
                "Unsupported or unavailable execution classification; physical "
                "inverter execution is forbidden in Phase 5")
        data = command.to_dict() if hasattr(command, "to_dict") else dict(command)
        data["execution_classification"] = execution_classification
        data["physical_transmission"] = False
        if bench_transaction is not None:
            data["bench_transaction"] = _redact(dict(bench_transaction))
        _assert_simulated(data)
        data = _redact(data)
        data["physical_transmission"] = False
        data.setdefault(
            "record_kind",
            "simulated_control_command"
            if execution_classification == "unit_simulation"
            else "bench_control_command")
        _assert_simulated(data)
        parts = {
            "validation_result": _redact({
                **(dict(validation_result or {})),
                "execution_classification": execution_classification,
                **({"bench_transaction": _redact(dict(bench_transaction))}
                   if bench_transaction is not None else {})}),
            "encoded_words": data.get("raw_encoded_words"),
            "simulated_transmission_result": _redact(simulated_transmission_result),
            "simulated_readback": _redact(simulated_readback),
            "state_transitions": _redact(state_transitions),
            "watchdog_events": _redact(watchdog_events),
            "abort_events": _redact(abort_events),
            "restoration_outcome": _redact(restoration_outcome),
        }
        _assert_simulated(parts)
        cursor = self.db.execute(
            """INSERT INTO control_commands(session_id,recorded_at,command_id,
               command_type,device_id,firmware,payload_json,validation_result,
               encoded_words_json,simulated_transmission_result_json,
               simulated_readback_json,state_transitions_json,watchdog_events_json,
               abort_events_json,restoration_outcome_json,physical_transmission)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (session_id, iso_now(), data.get("command_id", str(uuid.uuid4())),
             data.get("command_type", "unknown"), data.get("device_id", "unknown"),
             data.get("firmware"), _canonical(data),
             _canonical(parts["validation_result"]),
             _canonical(parts["encoded_words"]),
             _canonical(parts["simulated_transmission_result"]),
             _canonical(parts["simulated_readback"]),
             _canonical(parts["state_transitions"]),
             _canonical(parts["watchdog_events"]),
             _canonical(parts["abort_events"]),
             _canonical(parts["restoration_outcome"])))
        self._commit()
        return int(cursor.lastrowid)

    def _physical_last_hash(self, session_id: str) -> tuple[int, str]:
        row = self.db.execute(
            """SELECT sequence,entry_hash FROM physical_audit_events
               WHERE session_id=? ORDER BY sequence DESC LIMIT 1""",
            (session_id,)).fetchone()
        return (0, "GENESIS") if row is None else (int(row[0]), str(row[1]))

    def record_physical_event(self, session_id: str, event_type: str,
                              payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Record truthful physical-commissioning events in the additive chain."""
        clean = _redact(dict(payload or {}))
        clean["record_kind"] = clean.get(
            "record_kind", "physical_commissioning_audit")
        clean["execution_classification"] = clean.get(
            "execution_classification", "physical_inverter_commissioning")
        if clean["execution_classification"] != "physical_inverter_commissioning":
            raise ValueError(
                "Physical audit events require physical_inverter_commissioning")
        clean["physical_transmission"] = bool(
            clean.get("physical_transmission", False))
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                sequence, previous_hash = self._physical_last_hash(session_id)
                sequence += 1
                created_at = iso_now()
                record = {
                    "session_id": session_id, "sequence": sequence,
                    "created_at": created_at, "event_type": event_type,
                    "payload": clean, "previous_hash": previous_hash,
                }
                entry_hash = _hash_entry(previous_hash, record)
                self.db.execute(
                    """INSERT INTO physical_audit_events(session_id,sequence,
                       created_at,event_type,payload_json,previous_hash,entry_hash)
                       VALUES(?,?,?,?,?,?,?)""",
                    (session_id, sequence, created_at, event_type,
                     _canonical(clean), previous_hash, entry_hash))
                self._commit()
            except BaseException:
                self.db.rollback()
                raise
            return {**record, "entry_hash": entry_hash}

    def physical_events(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """SELECT sequence,created_at,event_type,payload_json,previous_hash,
                      entry_hash FROM physical_audit_events
               WHERE session_id=? ORDER BY sequence""", (session_id,)).fetchall()
        return [{
            "sequence": row[0], "created_at": row[1], "event_type": row[2],
            "payload": json.loads(row[3]), "previous_hash": row[4],
            "entry_hash": row[5],
        } for row in rows]

    _PHYSICAL_COMMAND_COLUMNS = (
        "command_audit_id", "session_id", "recorded_at", "command_id",
        "command_type", "device_id", "firmware", "payload_json",
        "validation_result_json", "transmission_result_json", "readback_json",
        "electrical_before_json", "electrical_after_json",
        "restoration_outcome_json", "physical_transmission",
        "execution_classification",
    )

    @staticmethod
    def _physical_command_chain_hash(previous: str,
                                     row: Mapping[str, Any]) -> str:
        body = {key: row.get(key) for key in
                ControlAuditStore._PHYSICAL_COMMAND_COLUMNS}
        return _hash_entry(previous, body)

    def _physical_command_row(self, command_audit_id: int) -> dict[str, Any]:
        columns = ", ".join(self._PHYSICAL_COMMAND_COLUMNS)
        row = self.db.execute(
            f"SELECT {columns} FROM physical_commands WHERE command_audit_id=?",
            (int(command_audit_id),)).fetchone()
        if row is None:
            raise ValueError("physical command row disappeared")
        return dict(zip(self._PHYSICAL_COMMAND_COLUMNS, row))

    def _physical_command_rows(self, session_id: str) -> list[dict[str, Any]]:
        columns = ", ".join(self._PHYSICAL_COMMAND_COLUMNS)
        rows = self.db.execute(
            f"SELECT {columns} FROM physical_commands WHERE session_id=? "
            "ORDER BY command_audit_id", (session_id,)).fetchall()
        return [dict(zip(self._PHYSICAL_COMMAND_COLUMNS, row))
                for row in rows]

    def _update_physical_command_head(self, session_id: str,
                                      row_count: int, head_hash: str) -> None:
        self.db.execute(
            """INSERT INTO physical_command_chain_heads(session_id,row_count,
                   head_hash) VALUES(?,?,?)
               ON CONFLICT(session_id) DO UPDATE SET
                   row_count=excluded.row_count,
                   head_hash=excluded.head_hash""",
            (session_id, int(row_count), head_hash))

    def _backfill_physical_command_chains(self) -> None:
        """Migrate legacy command rows once with a deterministic chain."""
        sessions = [row[0] for row in self.db.execute(
            "SELECT DISTINCT session_id FROM physical_commands")]
        changed = False
        for session_id in sessions:
            rows = self.db.execute(
                f"SELECT {', '.join(self._PHYSICAL_COMMAND_COLUMNS)},chain_hash "
                "FROM physical_commands WHERE session_id=? "
                "ORDER BY command_audit_id", (session_id,)).fetchall()
            hashes = [row[-1] for row in rows]
            if hashes and all(isinstance(item, str) and item for item in hashes):
                head = self.db.execute(
                    "SELECT row_count,head_hash FROM physical_command_chain_heads "
                    "WHERE session_id=?", (session_id,)).fetchone()
                if head is not None:
                    continue
            previous = "GENESIS"
            for row in rows:
                data = dict(zip(self._PHYSICAL_COMMAND_COLUMNS, row[:-1]))
                previous = self._physical_command_chain_hash(previous, data)
                self.db.execute(
                    "UPDATE physical_commands SET chain_hash=? "
                    "WHERE command_audit_id=?",
                    (previous, int(data["command_audit_id"])))
            self._update_physical_command_head(
                session_id, len(rows), previous)
            changed = True
        if changed:
            self._commit()

    def record_physical_command(
        self, session_id: str, *, command: Any,
        validation_result: Mapping[str, Any] | None = None,
        transmission_result: Mapping[str, Any] | None = None,
        readback: Mapping[str, Any] | None = None,
        electrical_before: Mapping[str, Any] | None = None,
        electrical_after: Mapping[str, Any] | None = None,
        restoration_outcome: Mapping[str, Any] | None = None,
        physical_transmission: bool = False,
        execution_classification: str = "physical_inverter_commissioning",
    ) -> int:
        if execution_classification != "physical_inverter_commissioning":
            raise ValueError(
                "Physical commands require physical_inverter_commissioning")
        data = command.to_dict() if hasattr(command, "to_dict") else dict(command)
        data["execution_classification"] = execution_classification
        data["physical_transmission"] = bool(physical_transmission)
        data = _redact(data)
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                previous_row = self.db.execute(
                    "SELECT chain_hash FROM physical_commands "
                    "WHERE session_id=? ORDER BY command_audit_id DESC LIMIT 1",
                    (session_id,)).fetchone()
                previous = (str(previous_row[0])
                            if previous_row and previous_row[0]
                            else "GENESIS")
                cursor = self.db.execute(
                    """INSERT INTO physical_commands(session_id,recorded_at,command_id,
                       command_type,device_id,firmware,payload_json,validation_result_json,
                       transmission_result_json,readback_json,electrical_before_json,
                       electrical_after_json,restoration_outcome_json,physical_transmission,
                       execution_classification)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (session_id, iso_now(),
                     data.get("command_id", str(uuid.uuid4())),
                     data.get("command_type", "unknown"),
                     data.get("device_id", "unknown"),
                     data.get("firmware"), _canonical(data),
                     _canonical(_redact(dict(validation_result or {}))),
                     _canonical(_redact(dict(transmission_result or {}))),
                     _canonical(_redact(dict(readback or {}))),
                     _canonical(_redact(dict(electrical_before or {}))),
                     _canonical(_redact(dict(electrical_after or {}))),
                     _canonical(_redact(dict(restoration_outcome or {}))),
                     1 if physical_transmission else 0,
                     execution_classification))
                command_audit_id = int(cursor.lastrowid)
                row = self._physical_command_row(command_audit_id)
                chain_hash = self._physical_command_chain_hash(previous, row)
                self.db.execute(
                    "UPDATE physical_commands SET chain_hash=? "
                    "WHERE command_audit_id=?",
                    (chain_hash, command_audit_id))
                count_row = self.db.execute(
                    "SELECT COUNT(*) FROM physical_commands WHERE session_id=?",
                    (session_id,)).fetchone()
                self._update_physical_command_head(
                    session_id, int(count_row[0]), chain_hash)
                self._commit()
            except BaseException:
                self.db.rollback()
                raise
            return command_audit_id

    def physical_commands(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """SELECT command_audit_id,recorded_at,command_id,command_type,
                      device_id,firmware,payload_json,validation_result_json,
                      transmission_result_json,readback_json,
                      electrical_before_json,electrical_after_json,
                      restoration_outcome_json,physical_transmission,
                      execution_classification
               FROM physical_commands WHERE session_id=?
               ORDER BY command_audit_id""", (session_id,)).fetchall()
        return [{
            "command_audit_id": row[0], "recorded_at": row[1],
            "command_id": row[2], "command_type": row[3], "device_id": row[4],
            "firmware": row[5], "payload": json.loads(row[6]),
            "validation_result": json.loads(row[7]),
            "simulated_transmission_result": json.loads(row[8]),
            "transmission_result": json.loads(row[8]),
            "simulated_readback": json.loads(row[9]),
            "readback": json.loads(row[9]),
            "electrical_before": json.loads(row[10]),
            "electrical_after": json.loads(row[11]),
            "restoration_outcome": json.loads(row[12]),
            "state_transitions": None, "watchdog_events": None,
            "abort_events": None, "encoded_words": json.loads(row[6]).get(
                "raw_encoded_words"),
            "physical_transmission": bool(row[13]),
            "execution_classification": row[14],
            "bench_transaction": None,
        } for row in rows]

    def verify_physical_chain(self, session_id: str) -> bool:
        previous = "GENESIS"
        events = self.physical_events(session_id)
        for expected_sequence, event in enumerate(events, start=1):
            if event["sequence"] != expected_sequence:
                return False
            if event["previous_hash"] != previous:
                return False
            record = {
                "session_id": session_id, "sequence": event["sequence"],
                "created_at": event["created_at"],
                "event_type": event["event_type"],
                "payload": event["payload"], "previous_hash": previous,
            }
            if _hash_entry(previous, record) != event["entry_hash"]:
                return False
            previous = event["entry_hash"]
        return self._verify_physical_command_chain(session_id)

    def _verify_physical_command_chain(self, session_id: str) -> bool:
        rows = self._physical_command_rows(session_id)
        try:
            head = self.db.execute(
                "SELECT row_count,head_hash FROM physical_command_chain_heads "
                "WHERE session_id=?", (session_id,)).fetchone()
        except sqlite3.OperationalError:
            # Legacy read-only audit database without chain metadata: fail
            # closed when physical commands exist and could not be verified.
            return not rows
        if not rows:
            return head is None or int(head[0]) == 0
        if head is None or int(head[0]) != len(rows):
            return False
        try:
            chain_hashes = {
                int(row["command_audit_id"]): value
                for row, value in zip(
                    rows, [item[0] for item in self.db.execute(
                        "SELECT chain_hash FROM physical_commands WHERE session_id=? "
                        "ORDER BY command_audit_id", (session_id,))])
            }
        except sqlite3.OperationalError:
            return False
        previous = "GENESIS"
        for row in rows:
            expected = self._physical_command_chain_hash(previous, row)
            stored = chain_hashes.get(int(row["command_audit_id"]))
            if not isinstance(stored, str) or stored != expected:
                return False
            previous = expected
        return head[1] == previous

    def finish_session(self, session_id: str, *, status: str,
                       finished_at: str | None = None) -> None:
        self.db.execute(
            "UPDATE control_sessions SET status=?,finished_at=? WHERE session_id=?",
            (status, finished_at or iso_now(), session_id))
        self._commit()

    def events(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """SELECT sequence,created_at,event_type,payload_json,previous_hash,
                      entry_hash FROM control_audit_events
               WHERE session_id=? ORDER BY sequence""", (session_id,)).fetchall()
        return [{
            "sequence": row[0], "created_at": row[1], "event_type": row[2],
            "payload": json.loads(row[3]), "previous_hash": row[4],
            "entry_hash": row[5],
        } for row in rows]

    def device_events(self, device_id: str, *, start_at: str | None = None,
                      end_at: str | None = None,
                      limit: int = 500) -> list[dict[str, Any]]:
        """Bounded event markers for one device, chronological order."""
        bound = max(1, min(int(limit), 2000))
        events = []
        with self._lock:
            rows = self.db.execute(
                """SELECT e.event_id,e.session_id,e.sequence,e.created_at,
                          e.event_type,e.payload_json,s.firmware,s.operator
                   FROM control_audit_events e
                   JOIN control_sessions s ON s.session_id=e.session_id
                   WHERE s.device_id=?
                     AND (? IS NULL OR e.created_at>=?)
                     AND (? IS NULL OR e.created_at<=?)
                   ORDER BY e.created_at,e.sequence""",
                (device_id, start_at, start_at, end_at, end_at)).fetchall()
            physical_rows = self.db.execute(
                """SELECT e.event_id,e.session_id,e.sequence,e.created_at,
                          e.event_type,e.payload_json,s.firmware,s.operator
                   FROM physical_audit_events e
                   JOIN control_sessions s ON s.session_id=e.session_id
                   WHERE s.device_id=?
                     AND (? IS NULL OR e.created_at>=?)
                     AND (? IS NULL OR e.created_at<=?)
                   ORDER BY e.created_at,e.sequence""",
                (device_id, start_at, start_at, end_at, end_at)).fetchall()
        for source, rows_in in (("control", rows), ("physical", physical_rows)):
            for row in rows_in:
                try:
                    payload = json.loads(row[5])
                except (TypeError, ValueError):
                    payload = {}
                label = payload.get("display_label") or payload.get("summary") or row[4]
                events.append({
                    "event_id": row[0], "session_id": row[1],
                    "sequence": row[2], "created_at": row[3],
                    "event_type": row[4], "payload": payload, "label": label,
                    "summary": payload.get("summary") or label,
                    "device_id": device_id, "firmware": row[6],
                    "operator": row[7],
                    "physical_transmission": bool(payload.get(
                        "physical_transmission", False)),
                    "event_chain": source, "marker": True,
                })
        events.sort(key=lambda item: (item["created_at"] or "",
                                      item["event_chain"], item["sequence"]))
        return events[:bound]

    def recent_device_events(self, device_id: str, *,
                             limit: int = 20) -> list[dict[str, Any]]:
        """Return newest event markers for one device, newest-first.

        Device filtering, deterministic ordering and bounds are applied to
        small metadata rows in SQL before payload_json is fetched. Only the
        selected bounded rows are fetched and decoded. This method does not
        alter the chronological semantics of ``device_events()``.
        """
        bound = max(1, min(int(limit), 2000))
        sources = (
            ("control", "control_audit_events"),
            ("physical", "physical_audit_events"),
        )
        candidates: list[tuple[str, tuple[Any, ...]]] = []
        with self._lock:
            for source, table in sources:
                rows = self.db.execute(
                    f"""SELECT e.event_id,e.session_id,e.sequence,e.created_at,
                               e.event_type,s.firmware,s.operator
                        FROM {table} e
                        JOIN control_sessions s ON s.session_id=e.session_id
                        WHERE s.device_id=?
                        ORDER BY e.created_at DESC,e.sequence DESC,
                                 e.event_id DESC
                        LIMIT ?""",
                    (device_id, bound)).fetchall()
                candidates.extend((source, tuple(row)) for row in rows)
        # Deterministic newest-first merge. event_id is a stable per-chain
        # tie-breaker; the chain name makes cross-chain ties deterministic.
        candidates.sort(
            key=lambda item: (
                item[1][3] or "",
                item[0],
                int(item[1][2] or 0),
                int(item[1][0] or 0),
            ),
            reverse=True,
        )
        selected = candidates[:bound]
        payloads: dict[tuple[str, int], str | None] = {}
        with self._lock:
            for source, table in sources:
                ids = [int(row[0]) for src, row in selected if src == source]
                if not ids:
                    continue
                placeholders = ",".join("?" for _ in ids)
                rows = self.db.execute(
                    f"""SELECT event_id,payload_json FROM {table}
                        WHERE event_id IN ({placeholders})""",
                    ids).fetchall()
                for event_id, payload_json in rows:
                    payloads[(source, int(event_id))] = payload_json
        events: list[dict[str, Any]] = []
        for source, row in selected:
            try:
                payload = json.loads(payloads.get((source, int(row[0]))))
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, Mapping):
                payload = {}
            label = payload.get("display_label") or payload.get(
                "summary") or row[4]
            events.append({
                "event_id": row[0], "session_id": row[1],
                "sequence": row[2], "created_at": row[3],
                "event_type": row[4], "payload": payload, "label": label,
                "summary": payload.get("summary") or label,
                "device_id": device_id, "firmware": row[5],
                "operator": row[6],
                "physical_transmission": bool(payload.get(
                    "physical_transmission", False)),
                "event_chain": source, "marker": True,
            })
        return events


    def _session_row(self, row) -> dict[str, Any]:
        return {
            "session_id": row[0], "started_at": row[1],
            "finished_at": row[2], "device_id": row[3],
            "firmware": row[4], "operator": row[5],
            "authorization": _safe_json(row[6]) or {},
            "status": row[7],
            "physical_transmission": bool(row[8]),
        }

    def activity_sessions(self, device_ids: list[str] | tuple[str, ...]
                          ) -> list[dict[str, Any]]:
        """Read-only session metadata for bounded per-session projections."""
        ids = list(dict.fromkeys(str(item) for item in device_ids if item))
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            rows = self.db.execute(
                f"""SELECT session_id,started_at,finished_at,device_id,firmware,
                           operator,authorization_json,status,physical_transmission
                    FROM control_sessions WHERE device_id IN ({placeholders})
                    ORDER BY started_at,session_id""", ids).fetchall()
        return [self._session_row(row) for row in rows]

    def activity_snapshot(self, device_ids: list[str] | tuple[str, ...],
                          *, start_at: str | None = None,
                          end_at: str | None = None,
                          session_ids: list[str] | tuple[str, ...] | None = None
                          ) -> dict[str, Any]:
        """Read-only raw audit rows used to build the canonical activity log.

        Every row keeps its original table identity, session, sequence and
        hash-chain fields.  No writes or schema initialisation occur here.
        ``session_ids`` optionally bounds the snapshot to specific sessions.
        """
        ids = list(dict.fromkeys(str(item) for item in device_ids if item))
        result: dict[str, Any] = {
            "sessions": [], "control_events": [], "physical_events": [],
            "physical_commands": [],
        }
        if not ids:
            return result
        selected_sessions = None
        if session_ids is not None:
            selected_sessions = list(dict.fromkeys(
                str(item) for item in session_ids if item))
            if not selected_sessions:
                return result
        placeholders = ",".join("?" for _ in ids)
        session_placeholders = (",".join("?" for _ in selected_sessions)
                                if selected_sessions is not None else "")
        session_clause = (f" AND session_id IN ({session_placeholders})"
                          if selected_sessions is not None else "")
        join_session_clause = (f" AND s.session_id IN ({session_placeholders})"
                               if selected_sessions is not None else "")
        session_scope_params = tuple(selected_sessions or ())
        with self._lock:
            sessions = self.db.execute(
                f"""SELECT session_id,started_at,finished_at,device_id,firmware,
                           operator,authorization_json,status,physical_transmission
                    FROM control_sessions
                    WHERE device_id IN ({placeholders}){session_clause}
                    ORDER BY started_at,session_id""",
                (*ids, *session_scope_params)).fetchall()
            result["sessions"] = [self._session_row(row) for row in sessions]
            bounds = "(? IS NULL OR e.created_at>=?) AND (? IS NULL OR e.created_at<=?)"
            control_rows = self.db.execute(
                f"""SELECT e.event_id,e.session_id,e.sequence,e.created_at,
                           e.event_type,e.payload_json,e.previous_hash,e.entry_hash,
                           s.device_id,s.firmware,s.operator,s.status
                    FROM control_audit_events e
                    JOIN control_sessions s ON s.session_id=e.session_id
                    WHERE s.device_id IN ({placeholders}){join_session_clause}
                      AND {bounds}
                    ORDER BY e.created_at,e.sequence,e.event_id""",
                (*ids, *session_scope_params,
                 start_at, start_at, end_at, end_at)).fetchall()
            physical_rows = self.db.execute(
                f"""SELECT e.event_id,e.session_id,e.sequence,e.created_at,
                           e.event_type,e.payload_json,e.previous_hash,e.entry_hash,
                           s.device_id,s.firmware,s.operator,s.status
                    FROM physical_audit_events e
                    JOIN control_sessions s ON s.session_id=e.session_id
                    WHERE s.device_id IN ({placeholders}){join_session_clause}
                      AND {bounds}
                    ORDER BY e.created_at,e.sequence,e.event_id""",
                (*ids, *session_scope_params,
                 start_at, start_at, end_at, end_at)).fetchall()
            command_rows = self.db.execute(
                f"""SELECT c.command_audit_id,c.session_id,c.recorded_at,
                           c.command_id,c.command_type,c.device_id,c.firmware,
                           c.payload_json,c.validation_result_json,
                           c.transmission_result_json,c.readback_json,
                           c.electrical_before_json,c.electrical_after_json,
                           c.restoration_outcome_json,c.physical_transmission,
                           c.execution_classification,s.status,s.operator
                    FROM physical_commands c
                    JOIN control_sessions s ON s.session_id=c.session_id
                    WHERE s.device_id IN ({placeholders}){join_session_clause}
                      AND (? IS NULL OR c.recorded_at>=?)
                      AND (? IS NULL OR c.recorded_at<=?)
                    ORDER BY c.recorded_at,c.command_audit_id""",
                (*ids, *session_scope_params,
                 start_at, start_at, end_at, end_at)).fetchall()

        def event_row(row):
            payload = _safe_json(row[5])
            return {
                "event_id": row[0], "session_id": row[1],
                "sequence": row[2], "created_at": row[3],
                "event_type": row[4], "payload": payload or {},
                "previous_hash": row[6], "entry_hash": row[7],
                "device_id": row[8], "firmware": row[9],
                "operator": row[10], "session_status": row[11],
            }

        result["control_events"] = [event_row(row) for row in control_rows]
        result["physical_events"] = [event_row(row) for row in physical_rows]
        result["physical_commands"] = [{
            "command_audit_id": row[0], "session_id": row[1],
            "recorded_at": row[2], "command_id": row[3],
            "command_type": row[4], "device_id": row[5],
            "firmware": row[6],
            "payload": _safe_json(row[7]) or {},
            "validation_result": _safe_json(row[8]) or {},
            "transmission_result": _safe_json(row[9]) or {},
            "readback": _safe_json(row[10]) or {},
            "electrical_before": _safe_json(row[11]) or {},
            "electrical_after": _safe_json(row[12]) or {},
            "restoration_outcome": _safe_json(row[13]) or {},
            "physical_transmission": bool(row[14]),
            "execution_classification": row[15],
            "session_status": row[16],
            "operator": row[17],
        } for row in command_rows]
        return result

    def commands(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """SELECT command_audit_id,recorded_at,command_id,command_type,
                      device_id,firmware,payload_json,validation_result,
                      encoded_words_json,simulated_transmission_result_json,
                      simulated_readback_json,state_transitions_json,
                      watchdog_events_json,abort_events_json,
                      restoration_outcome_json
               FROM control_commands WHERE session_id=? ORDER BY command_audit_id""",
            (session_id,)).fetchall()
        return [{
            "command_audit_id": row[0], "recorded_at": row[1],
            "command_id": row[2], "command_type": row[3], "device_id": row[4],
            "firmware": row[5], "payload": json.loads(row[6]),
            "validation_result": json.loads(row[7]),
            "encoded_words": json.loads(row[8]),
            "simulated_transmission_result": json.loads(row[9]),
            "simulated_readback": json.loads(row[10]),
            "state_transitions": json.loads(row[11]),
            "watchdog_events": json.loads(row[12]),
            "abort_events": json.loads(row[13]),
            "restoration_outcome": json.loads(row[14]),
            "physical_transmission": False,
            "execution_classification": json.loads(row[6]).get(
                "execution_classification", "unit_simulation"),
            "bench_transaction": json.loads(row[6]).get("bench_transaction"),
        } for row in rows] + self.physical_commands(session_id)

    def verify_chain(self, session_id: str) -> bool:
        previous = "GENESIS"
        events = self.events(session_id)
        for expected_sequence, event in enumerate(events, start=1):
            if event["sequence"] != expected_sequence:
                return False
            if event["previous_hash"] != previous:
                return False
            record = {
                "session_id": session_id, "sequence": event["sequence"],
                "created_at": event["created_at"],
                "event_type": event["event_type"],
                "payload": event["payload"], "previous_hash": previous,
            }
            if _hash_entry(previous, record) != event["entry_hash"]:
                return False
            previous = event["entry_hash"]
        return self.verify_physical_chain(session_id)

    def session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.execute(
            """SELECT session_id,started_at,finished_at,device_id,firmware,
                      operator,authorization_json,status,physical_transmission
               FROM control_sessions WHERE session_id=?""",
            (session_id,)).fetchone()
        if row is None:
            return None
        return {
            "session_id": row[0], "started_at": row[1], "finished_at": row[2],
            "device_id": row[3], "firmware": row[4], "operator": row[5],
            "authorization": json.loads(row[6]), "status": row[7],
            "physical_transmission": bool(row[8]),
        }
