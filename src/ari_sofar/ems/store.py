"""Separate append-oriented EMS research database (never the production DB)."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any
import zlib

from .models import (MeasurementFrame, SimulationResult, ValidatedDecision,
                     iso_now, parse_timestamp)

EMS_SCHEMA_VERSION = 1


_COMPRESSED_PREFIX = "z85:"
_COMPRESS_MIN_BYTES = 512


def _json(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
    if len(raw.encode("utf-8")) >= _COMPRESS_MIN_BYTES:
        encoded = base64.b85encode(zlib.compress(raw.encode("utf-8"), 6))
        return _COMPRESSED_PREFIX + encoded.decode("ascii")
    return raw


def _load(value: str | None):
    if value is None:
        return None
    if isinstance(value, str) and value.startswith(_COMPRESSED_PREFIX):
        decoded = base64.b85decode(value[len(_COMPRESSED_PREFIX):].encode("ascii"))
        return json.loads(zlib.decompress(decoded).decode("utf-8"))
    return json.loads(value)


class EmsResearchStore:
    def __init__(self, path: str | Path, *, readonly: bool = False):
        self.path = str(path)
        self.readonly = bool(readonly)
        db_path = Path(self.path)
        if self.readonly:
            if not db_path.is_file():
                raise FileNotFoundError(self.path)
            uri = db_path.resolve().as_uri() + "?mode=ro"
            self.db = sqlite3.connect(uri, uri=True, timeout=10,
                                      check_same_thread=False)
            self.db.execute("PRAGMA busy_timeout=10000")
            self.db.execute("PRAGMA query_only=ON")
            row = self.db.execute(
                "SELECT version FROM ems_schema_info LIMIT 1").fetchone()
            if row is None or row[0] != EMS_SCHEMA_VERSION:
                version = None if row is None else row[0]
                self.db.close()
                raise RuntimeError(
                    f"Unsupported EMS research database schema version {version}")
            return
        if db_path.parent and not db_path.parent.exists():
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._initialize()

    def _initialize(self):
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS ems_schema_info(version INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS ems_sessions(
            session_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK(kind IN ('shadow','replay')),
            mode TEXT NOT NULL CHECK(mode IN ('shadow','offline_replay')),
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL,
            source_label TEXT NOT NULL,
            config_json TEXT NOT NULL,
            notes TEXT,
            summary_json TEXT,
            computational_ms REAL);
          CREATE INDEX IF NOT EXISTS ems_sessions_time
            ON ems_sessions(started_at, session_id);
          CREATE TABLE IF NOT EXISTS ems_session_devices(
            session_id TEXT NOT NULL REFERENCES ems_sessions(session_id) ON DELETE CASCADE,
            device_id TEXT NOT NULL,
            device_name TEXT NOT NULL,
            identity_json TEXT NOT NULL,
            PRIMARY KEY(session_id, device_id));
          CREATE TABLE IF NOT EXISTS ems_frames(
            frame_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES ems_sessions(session_id) ON DELETE CASCADE,
            device_id TEXT NOT NULL,
            cycle_id TEXT,
            source TEXT NOT NULL,
            cycle_started_at TEXT,
            cycle_completed_at TEXT,
            reference_time TEXT NOT NULL,
            generated_at TEXT NOT NULL,
            validation_status TEXT,
            frame_json TEXT NOT NULL,
            computational_ms REAL);
          CREATE INDEX IF NOT EXISTS ems_frames_device_time
            ON ems_frames(device_id, reference_time, frame_id);
          CREATE INDEX IF NOT EXISTS ems_frames_session
            ON ems_frames(session_id, frame_id);
          CREATE TABLE IF NOT EXISTS ems_decisions(
            decision_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES ems_sessions(session_id) ON DELETE CASCADE,
            frame_id INTEGER NOT NULL REFERENCES ems_frames(frame_id) ON DELETE CASCADE,
            device_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            decision_timestamp TEXT NOT NULL,
            validity_status TEXT NOT NULL,
            constraint_status TEXT NOT NULL,
            constraint_feasibility TEXT,
            reason TEXT NOT NULL,
            objective TEXT NOT NULL,
            proposed_json TEXT,
            adjusted_json TEXT,
            effective_target_json TEXT,
            constraint_json TEXT NOT NULL,
            limitations_json TEXT NOT NULL,
            inputs_json TEXT NOT NULL,
            diagnostic_json TEXT NOT NULL,
            computational_ms REAL);
          CREATE INDEX IF NOT EXISTS ems_decisions_device_time
            ON ems_decisions(device_id, decision_timestamp, decision_id);
          CREATE INDEX IF NOT EXISTS ems_decisions_frame_strategy
            ON ems_decisions(frame_id, strategy_id, decision_id);
          CREATE INDEX IF NOT EXISTS ems_decisions_session
            ON ems_decisions(session_id, decision_id);
          CREATE TABLE IF NOT EXISTS ems_simulations(
            simulation_id INTEGER PRIMARY KEY,
            decision_id INTEGER NOT NULL REFERENCES ems_decisions(decision_id) ON DELETE CASCADE,
            session_id TEXT NOT NULL REFERENCES ems_sessions(session_id) ON DELETE CASCADE,
            device_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            status TEXT NOT NULL,
            code TEXT NOT NULL,
            detail TEXT NOT NULL,
            simulated_raw_words_json TEXT,
            simulated_readback_json TEXT,
            fallback_transition_json TEXT,
            command_simulation_only INTEGER NOT NULL DEFAULT 1,
            physical_transmission INTEGER NOT NULL DEFAULT 0,
            plant_model TEXT NOT NULL DEFAULT 'not_modelled',
            created_at TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS ems_simulations_decision
            ON ems_simulations(decision_id, simulation_id);
          CREATE TABLE IF NOT EXISTS ems_annotations(
            annotation_id INTEGER PRIMARY KEY,
            session_id TEXT REFERENCES ems_sessions(session_id) ON DELETE SET NULL,
            device_id TEXT NOT NULL,
            label TEXT NOT NULL,
            start_at TEXT NOT NULL,
            end_at TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS ems_annotations_device_time
            ON ems_annotations(device_id, start_at, end_at);
          CREATE TABLE IF NOT EXISTS ems_comparisons(
            comparison_id INTEGER PRIMARY KEY,
            session_id TEXT REFERENCES ems_sessions(session_id) ON DELETE SET NULL,
            device_a TEXT NOT NULL,
            device_b TEXT NOT NULL,
            start_at TEXT NOT NULL,
            end_at TEXT NOT NULL,
            report_json TEXT NOT NULL,
            created_at TEXT NOT NULL);
        """)
        row = self.db.execute("SELECT version FROM ems_schema_info LIMIT 1").fetchone()
        if row is None:
            self.db.execute("INSERT INTO ems_schema_info VALUES (?)",
                            (EMS_SCHEMA_VERSION,))
            self.db.commit()
        elif row[0] != EMS_SCHEMA_VERSION:
            self.db.close()
            raise RuntimeError(
                f"Unsupported EMS research database schema version {row[0]}")

    def close(self):
        self.db.close()

    # ---- sessions ---------------------------------------------------------
    def begin_session(self, *, kind: str, mode: str, devices: list[dict[str, Any]],
                      config: dict[str, Any], source_label: str,
                      started_at: str | None = None, notes: str | None = None,
                      session_id: str | None = None) -> str:
        if kind not in ("shadow", "replay"):
            raise ValueError("Unsupported EMS session kind")
        if mode not in ("shadow", "offline_replay"):
            raise ValueError("Unsupported EMS session mode; physical control is never permitted")
        session_id = session_id or str(uuid.uuid4())
        stamp = started_at or iso_now()
        try:
            self.db.execute(
                """INSERT INTO ems_sessions(session_id,kind,mode,started_at,status,
                   source_label,config_json,notes) VALUES(?,?,?,?,?,?,?,?)""",
                (session_id, kind, mode, stamp, "in_progress", source_label,
                 _json(config), notes))
            for device in devices:
                self.db.execute(
                    """INSERT OR IGNORE INTO ems_session_devices(
                       session_id,device_id,device_name,identity_json)
                       VALUES(?,?,?,?)""",
                    (session_id, device["device_id"], device.get("device_name",
                     device["device_id"]), _json(device.get("identity") or {})))
            self.db.commit()
        except sqlite3.IntegrityError as exc:
            self.db.rollback()
            raise ValueError(f"EMS session {session_id!r} already exists") from exc
        return session_id

    def finish_session(self, session_id: str, *, status: str = "completed",
                       ended_at: str | None = None,
                       summary: dict[str, Any] | None = None,
                       computational_ms: float | None = None) -> None:
        if status not in ("completed", "partial", "failed", "interrupted"):
            raise ValueError("Unsupported EMS session status")
        self.db.execute(
            """UPDATE ems_sessions SET status=?,ended_at=?,summary_json=?,
               computational_ms=? WHERE session_id=?""",
            (status, ended_at or iso_now(),
             _json(summary) if summary is not None else None,
             computational_ms, session_id))
        self.db.commit()

    def session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM ems_sessions WHERE session_id=?",
                              (session_id,)).fetchone()
        if row is None:
            return None
        keys = [item[0] for item in self.db.execute(
            "SELECT * FROM ems_sessions LIMIT 0").description]
        result = dict(zip(keys, row))
        result["config"] = _load(result.pop("config_json"))
        result["summary"] = _load(result.pop("summary_json"))
        devices = self.db.execute(
            """SELECT device_id,device_name,identity_json FROM ems_session_devices
               WHERE session_id=? ORDER BY device_id""", (session_id,)).fetchall()
        result["devices"] = [
            {"device_id": row[0], "device_name": row[1],
             "identity": _load(row[2])} for row in devices]
        result["frame_count"] = self.db.execute(
            "SELECT count(*) FROM ems_frames WHERE session_id=?",
            (session_id,)).fetchone()[0]
        result["decision_count"] = self.db.execute(
            "SELECT count(*) FROM ems_decisions WHERE session_id=?",
            (session_id,)).fetchone()[0]
        result["simulation_count"] = self.db.execute(
            "SELECT count(*) FROM ems_simulations WHERE session_id=?",
            (session_id,)).fetchone()[0]
        return result

    def sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT session_id FROM ems_sessions ORDER BY started_at DESC, session_id LIMIT ?",
            (max(1, min(int(limit), 500)),)).fetchall()
        return [self.session(row[0]) for row in rows]

    # ---- frames/decisions/simulations ------------------------------------
    def add_frame(self, session_id: str, frame: MeasurementFrame, *,
                  computational_ms: float | None = None) -> int:
        cursor = self.db.execute(
            """INSERT INTO ems_frames(session_id,device_id,cycle_id,source,
               cycle_started_at,cycle_completed_at,reference_time,generated_at,
               validation_status,frame_json,computational_ms)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (session_id, frame.device_id, frame.cycle_id, frame.source,
             frame.cycle_started_at, frame.cycle_completed_at,
             frame.reference_time, frame.generated_at,
             frame.validation.status if frame.validation else None,
             _json(frame.to_dict(include_measurements=True)), computational_ms))
        self.db.commit()
        return int(cursor.lastrowid)

    def add_decision(self, session_id: str, frame_id: int,
                     validated: ValidatedDecision, *,
                     simulation: SimulationResult | None = None,
                     created_at: str | None = None) -> int:
        decision = validated.decision
        constraint = validated.constraint
        cursor = self.db.execute(
            """INSERT INTO ems_decisions(
               session_id,frame_id,device_id,strategy_id,strategy_version,
               decision_timestamp,validity_status,constraint_status,
               constraint_feasibility,reason,objective,proposed_json,
               adjusted_json,effective_target_json,constraint_json,
               limitations_json,inputs_json,diagnostic_json,computational_ms)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (session_id, frame_id, decision.device_id, decision.strategy_id,
             decision.strategy_version, decision.decision_timestamp,
             validated.validity_status, constraint.status, constraint.feasibility,
             decision.reason, decision.objective,
             _json(decision.proposed.to_dict()) if decision.proposed else None,
             _json(constraint.adjusted.to_dict()) if constraint.adjusted else None,
             _json(validated.effective_target.to_dict())
             if validated.effective_target else None,
             _json(constraint.to_dict()), _json(validated.limitations),
             _json(decision.input_measurements), _json(decision.diagnostic),
             decision.computational_ms))
        decision_id = int(cursor.lastrowid)
        if simulation is not None:
            self.db.execute(
                """INSERT INTO ems_simulations(
                   decision_id,session_id,device_id,strategy_id,status,code,
                   detail,simulated_raw_words_json,simulated_readback_json,
                   fallback_transition_json,command_simulation_only,
                   physical_transmission,plant_model,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (decision_id, session_id, decision.device_id, decision.strategy_id,
                 simulation.status, simulation.code, simulation.detail,
                 _json(simulation.simulated_raw_words)
                 if simulation.simulated_raw_words is not None else None,
                 _json(simulation.simulated_readback)
                 if simulation.simulated_readback is not None else None,
                 _json(simulation.fallback_transition)
                 if simulation.fallback_transition is not None else None,
                 int(simulation.command_simulation_only),
                 int(simulation.physical_transmission),
                 simulation.plant_model, created_at or iso_now()))
        self.db.commit()
        return decision_id

    def add_annotation(self, *, device_id: str, label: str, start_at: str,
                       end_at: str, notes: str = "",
                       session_id: str | None = None) -> int:
        start = parse_timestamp(start_at)
        end = parse_timestamp(end_at)
        if start is None or end is None:
            raise ValueError("Annotation start_at/end_at require timezone-qualified ISO-8601")
        if end <= start:
            raise ValueError("Annotation end_at must be later than start_at")
        cursor = self.db.execute(
            """INSERT INTO ems_annotations(session_id,device_id,label,start_at,
               end_at,notes,created_at) VALUES(?,?,?,?,?,?,?)""",
            (session_id, device_id, label, start_at, end_at, notes, iso_now()))
        self.db.commit()
        return int(cursor.lastrowid)

    def annotations(self, device_id: str | None = None,
                    limit: int = 100) -> list[dict[str, Any]]:
        if device_id:
            rows = self.db.execute(
                """SELECT * FROM ems_annotations WHERE device_id=?
                   ORDER BY start_at DESC, annotation_id DESC LIMIT ?""",
                (device_id, max(1, min(int(limit), 500)))).fetchall()
        else:
            rows = self.db.execute(
                """SELECT * FROM ems_annotations
                   ORDER BY start_at DESC, annotation_id DESC LIMIT ?""",
                (max(1, min(int(limit), 500)),)).fetchall()
        keys = [item[0] for item in self.db.execute(
            "SELECT * FROM ems_annotations LIMIT 0").description]
        return [dict(zip(keys, row)) for row in rows]

    def annotation(self, annotation_id: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM ems_annotations WHERE annotation_id=?",
                              (annotation_id,)).fetchone()
        if row is None:
            return None
        keys = [item[0] for item in self.db.execute(
            "SELECT * FROM ems_annotations LIMIT 0").description]
        return dict(zip(keys, row))

    # ---- decoding queries -------------------------------------------------
    _DECISION_SELECT = """
      SELECT d.*, f.cycle_id AS frame_cycle_id, f.reference_time AS frame_reference_time,
             f.cycle_completed_at AS frame_completed_at,
             f.reference_time AS frame_time
      FROM ems_decisions d JOIN ems_frames f ON f.frame_id=d.frame_id
    """

    @staticmethod
    def _decision_row(row, columns) -> dict[str, Any]:
        item = dict(zip(columns, row))
        item["proposed"] = _load(item.pop("proposed_json"))
        item["adjusted"] = _load(item.pop("adjusted_json"))
        item["effective_target"] = _load(item.pop("effective_target_json"))
        item["constraint"] = _load(item.pop("constraint_json"))
        item["limitations"] = _load(item.pop("limitations_json")) or []
        item["input_measurements"] = _load(item.pop("inputs_json")) or []
        item["diagnostic"] = _load(item.pop("diagnostic_json")) or {}
        return item

    def _decision_columns(self):
        return [item[0] for item in self.db.execute(
            self._DECISION_SELECT + " LIMIT 0").description]

    @staticmethod
    def _simulation_row(row, columns) -> dict[str, Any]:
        item = dict(zip(columns, row))
        item["simulated_raw_words"] = _load(item.pop("simulated_raw_words_json"))
        item["simulated_readback"] = _load(item.pop("simulated_readback_json"))
        item["fallback_transition"] = _load(item.pop("fallback_transition_json"))
        item["command_simulation_only"] = bool(item["command_simulation_only"])
        item["physical_transmission"] = bool(item["physical_transmission"])
        return item

    def _simulation_columns(self):
        return [item[0] for item in self.db.execute(
            "SELECT * FROM ems_simulations LIMIT 0").description]

    def latest_frame(self, device_id: str) -> dict[str, Any] | None:
        row = self.db.execute(
            """SELECT * FROM ems_frames WHERE device_id=?
               ORDER BY reference_time DESC, frame_id DESC LIMIT 1""",
            (device_id,)).fetchone()
        if row is None:
            return None
        columns = [item[0] for item in self.db.execute(
            "SELECT * FROM ems_frames LIMIT 0").description]
        item = dict(zip(columns, row))
        item["frame"] = _load(item.pop("frame_json"))
        return item

    def latest_decisions(self, device_id: str, *, session_id: str | None = None,
                         strategy_ids: list[str] | None = None,
                         frame_id: int | None = None) -> list[dict[str, Any]]:
        if frame_id is not None:
            sql = self._DECISION_SELECT + " WHERE d.frame_id=?"
            args: list[Any] = [frame_id]
            if strategy_ids:
                placeholders = ",".join("?" for _ in strategy_ids)
                sql += f" AND d.strategy_id IN ({placeholders})"
                args.extend(strategy_ids)
            sql += " ORDER BY d.strategy_id,d.decision_id DESC"
            rows = self.db.execute(sql, args).fetchall()
        else:
            # Resolve one max decision id per strategy first; this avoids a
            # correlated subquery per outer row on large research databases.
            id_sql = """SELECT max(decision_id) FROM ems_decisions
                        WHERE device_id=? AND (? IS NULL OR session_id=?)
                        """
            id_args: list[Any] = [device_id, session_id, session_id]
            if strategy_ids:
                placeholders = ",".join("?" for _ in strategy_ids)
                id_sql += f" AND strategy_id IN ({placeholders})"
                id_args.extend(strategy_ids)
            id_sql += " GROUP BY strategy_id ORDER BY strategy_id"
            latest_ids = [row[0] for row in self.db.execute(id_sql, id_args).fetchall()]
            if not latest_ids:
                return []
            placeholders = ",".join("?" for _ in latest_ids)
            sql = (self._DECISION_SELECT +
                   f" WHERE d.decision_id IN ({placeholders})"
                   " ORDER BY d.strategy_id,d.decision_id DESC")
            rows = self.db.execute(sql, latest_ids).fetchall()
        columns = self._decision_columns()
        results = []
        sim_columns = self._simulation_columns()
        for row in rows:
            item = self._decision_row(row, columns)
            sim = self.db.execute(
                """SELECT * FROM ems_simulations WHERE decision_id=?
                   ORDER BY simulation_id DESC LIMIT 1""",
                (item["decision_id"],)).fetchone()
            item["simulation"] = (self._simulation_row(sim, sim_columns)
                                  if sim is not None else None)
            results.append(item)
        return results

    def decision_history(self, device_id: str, *, start: str | None = None,
                         end: str | None = None, strategy_id: str | None = None,
                         limit: int = 500, ascending: bool = True,
                         compact: bool = False) -> list[dict[str, Any]]:
        clauses = ["d.device_id=?"]
        args: list[Any] = [device_id]
        if start:
            clauses.append("d.decision_timestamp>=?")
            args.append(start)
        if end:
            clauses.append("d.decision_timestamp<=?")
            args.append(end)
        if strategy_id:
            clauses.append("d.strategy_id=?")
            args.append(strategy_id)
        order = "ASC" if ascending else "DESC"
        args.append(max(1, min(int(limit), 5000)))
        if compact:
            rows = self.db.execute(
                """SELECT d.decision_id,d.session_id,d.frame_id,d.device_id,
                          d.strategy_id,d.strategy_version,d.decision_timestamp,
                          d.validity_status,d.constraint_status,
                          d.constraint_feasibility,d.reason,d.objective,
                          d.proposed_json,d.adjusted_json,d.effective_target_json,
                          f.reference_time AS frame_reference_time
                   FROM ems_decisions d JOIN ems_frames f ON f.frame_id=d.frame_id
                   WHERE """ + " AND ".join(clauses) +
                f" ORDER BY d.decision_timestamp {order}, d.decision_id {order} LIMIT ?",
                args).fetchall()
            results = []
            for row in rows:
                results.append({
                    "decision_id": row[0], "session_id": row[1],
                    "frame_id": row[2], "device_id": row[3],
                    "strategy_id": row[4], "strategy_version": row[5],
                    "decision_timestamp": row[6], "validity_status": row[7],
                    "constraint_status": row[8],
                    "constraint_feasibility": row[9], "reason": row[10],
                    "objective": row[11], "proposed": _load(row[12]),
                    "adjusted": _load(row[13]),
                    "effective_target": _load(row[14]),
                    "frame_reference_time": row[15],
                })
            return results
        rows = self.db.execute(
            self._DECISION_SELECT + " WHERE " + " AND ".join(clauses) +
            f" ORDER BY d.decision_timestamp {order}, d.decision_id {order} LIMIT ?",
            args).fetchall()
        columns = self._decision_columns()
        results = []
        sim_columns = self._simulation_columns()
        for row in rows:
            item = self._decision_row(row, columns)
            sim = self.db.execute(
                "SELECT * FROM ems_simulations WHERE decision_id=? "
                "ORDER BY simulation_id DESC LIMIT 1",
                (item["decision_id"],)).fetchone()
            item["simulation"] = (self._simulation_row(sim, sim_columns)
                                  if sim is not None else None)
            results.append(item)
        return results

    def compact_decisions_for_frames(self, frame_ids: list[int], *,
                                     strategy_ids: list[str] | None = None) -> dict[int, list[dict[str, Any]]]:
        """Minimal per-frame decision records for chart/history responses."""
        ids = sorted({int(item) for item in frame_ids})
        if not ids:
            return {}
        result: dict[int, list[dict[str, Any]]] = {frame_id: [] for frame_id in ids}
        strategy_clause = ""
        base_args: list[Any] = []
        if strategy_ids:
            placeholders = ",".join("?" for _ in strategy_ids)
            strategy_clause = f" AND strategy_id IN ({placeholders})"
            base_args.extend(strategy_ids)
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self.db.execute(
                f"""SELECT frame_id,strategy_id,strategy_version,decision_timestamp,
                           validity_status,constraint_status,constraint_feasibility,
                           proposed_json,adjusted_json,effective_target_json
                    FROM ems_decisions
                    WHERE frame_id IN ({placeholders}){strategy_clause}
                    ORDER BY frame_id,strategy_id,decision_id""",
                (*chunk, *base_args)).fetchall()
            for row in rows:
                result[row[0]].append({
                    "strategy_id": row[1], "validity_status": row[4],
                    "constraint_status": row[5], "constraint_feasibility": row[6],
                    "proposed": _load(row[7]), "adjusted": _load(row[8]),
                    "effective_target": _load(row[9]),
                })
        return result

    def frame_index(self, device_id: str, *, start: str | None = None,
                    end: str | None = None, limit: int = 5000,
                    after_frame_id: int | None = None) -> list[dict[str, Any]]:
        """Frame metadata without decompressing frame_json (for chart metrics)."""
        clauses = ["device_id=?"]
        args: list[Any] = [device_id]
        if start:
            clauses.append("reference_time>=?")
            args.append(start)
        if end:
            clauses.append("reference_time<=?")
            args.append(end)
        if after_frame_id is not None:
            clauses.append("frame_id>?")
            args.append(int(after_frame_id))
        args.append(max(1, min(int(limit), 20000)))
        columns = ("frame_id", "session_id", "device_id", "cycle_id", "source",
                   "cycle_started_at", "cycle_completed_at", "reference_time",
                   "generated_at", "validation_status", "computational_ms")
        rows = self.db.execute(
            "SELECT " + ",".join(columns) + " FROM ems_frames WHERE " +
            " AND ".join(clauses) + " ORDER BY reference_time, frame_id LIMIT ?",
            args).fetchall()
        return [dict(zip(columns, row)) for row in rows]

    def frame_payloads(self, frame_ids: list[int]) -> dict[int, Any]:
        """Decode selected frame payloads in bounded batches."""
        ids = sorted({int(item) for item in frame_ids})
        result: dict[int, Any] = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self.db.execute(
                f"SELECT frame_id,frame_json FROM ems_frames WHERE frame_id IN ({placeholders})",
                chunk).fetchall()
            for frame_id, frame_json in rows:
                result[int(frame_id)] = _load(frame_json)
        return result

    def frames(self, device_id: str, *, start: str | None = None,
               end: str | None = None, limit: int = 5000,
               after_frame_id: int | None = None) -> list[dict[str, Any]]:
        clauses = ["device_id=?"]
        args: list[Any] = [device_id]
        if start:
            clauses.append("reference_time>=?")
            args.append(start)
        if end:
            clauses.append("reference_time<=?")
            args.append(end)
        if after_frame_id is not None:
            clauses.append("frame_id>?")
            args.append(int(after_frame_id))
        args.append(max(1, min(int(limit), 20000)))
        rows = self.db.execute(
            "SELECT * FROM ems_frames WHERE " + " AND ".join(clauses) +
            " ORDER BY reference_time, frame_id LIMIT ?", args).fetchall()
        columns = [item[0] for item in self.db.execute(
            "SELECT * FROM ems_frames LIMIT 0").description]
        result = []
        for row in rows:
            item = dict(zip(columns, row))
            item["frame"] = _load(item.pop("frame_json"))
            result.append(item)
        return result

    def save_comparison(self, *, device_a: str, device_b: str, start_at: str,
                        end_at: str, report: dict[str, Any],
                        session_id: str | None = None) -> int:
        cursor = self.db.execute(
            """INSERT INTO ems_comparisons(session_id,device_a,device_b,
               start_at,end_at,report_json,created_at) VALUES(?,?,?,?,?,?,?)""",
            (session_id, device_a, device_b, start_at, end_at, _json(report),
             iso_now()))
        self.db.commit()
        return int(cursor.lastrowid)

    def comparisons(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM ems_comparisons ORDER BY comparison_id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),)).fetchall()
        columns = [item[0] for item in self.db.execute(
            "SELECT * FROM ems_comparisons LIMIT 0").description]
        result = []
        for row in rows:
            item = dict(zip(columns, row))
            item["report"] = _load(item.pop("report_json"))
            result.append(item)
        return result

    def counts(self) -> dict[str, int]:
        tables = ("ems_sessions", "ems_frames", "ems_decisions",
                  "ems_simulations", "ems_annotations", "ems_comparisons")
        return {table: self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in tables}

    def latest_reference_time(self, device_id: str) -> str | None:
        row = self.db.execute(
            "SELECT max(reference_time) FROM ems_frames WHERE device_id=?",
            (device_id,)).fetchone()
        return row[0] if row else None

    def prune_expired(self, retention_hours: float, *, now: datetime | None = None,
                      batch_size: int = 200) -> dict[str, int]:
        """Prune expired sessions while preserving annotated research evidence.

        Annotations are small research metadata and are never deleted
        automatically. A session is preserved when it is explicitly linked to
        an annotation or contains frames whose reference time overlaps any
        annotation for that device, so future converter-experiment evidence
        remains reproducible after ordinary research frames expire.
        """
        if retention_hours <= 0:
            raise ValueError("retention_hours must be positive")
        reference = now or datetime.now(timezone.utc)
        cutoff = (reference - timedelta(hours=retention_hours)).isoformat()
        rows = self.db.execute(
            """SELECT session_id FROM ems_sessions
               WHERE COALESCE(ended_at, started_at) < ?
               ORDER BY started_at LIMIT ?""",
            (cutoff, max(1, int(batch_size)))).fetchall()
        deleted = 0
        preserved = 0
        for (session_id,) in rows:
            pinned = self.db.execute(
                "SELECT 1 FROM ems_annotations WHERE session_id=? LIMIT 1",
                (session_id,)).fetchone()
            if pinned is None:
                pinned = self.db.execute(
                    """SELECT 1 FROM ems_annotations a
                       JOIN ems_frames f ON f.device_id=a.device_id
                       WHERE f.session_id=?
                         AND a.start_at <= f.reference_time
                         AND f.reference_time <= a.end_at
                       LIMIT 1""", (session_id,)).fetchone()
            if pinned is not None:
                preserved += 1
                continue
            self.db.execute("DELETE FROM ems_sessions WHERE session_id=?",
                            (session_id,))
            deleted += 1
        self.db.commit()
        return {"sessions_deleted": deleted, "sessions_preserved": preserved,
                "annotations_deleted": 0, "annotations_preserved":
                    self.db.execute("SELECT count(*) FROM ems_annotations").fetchone()[0]}
