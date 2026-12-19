"""Independent append-only CHINT evidence store.

A separate SQLite file is used so the operational inverter schema v7 is not
migrated or rewritten. Raw frames are committed before any decoding; decoded
CHINT observations are a separate layer and never enter the inverter store.
"""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .catalogue import MeterCatalogue
from .decoder import CHINT_DECODER_VERSION
from .registry import MeterSource
from .rtu import Exchange, ParsedFrame

METER_SCHEMA_VERSION = 1


class MeterStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self._initialize()

    def _initialize(self):
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS meter_schema_info(version INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS meter_sources(
            meter_id TEXT PRIMARY KEY,
            installation_id TEXT NOT NULL,
            name TEXT NOT NULL,
            model TEXT NOT NULL,
            transport TEXT NOT NULL,
            measurement_point TEXT NOT NULL,
            catalogue_id TEXT NOT NULL,
            catalogue_version TEXT NOT NULL,
            serial_withheld INTEGER NOT NULL DEFAULT 0,
            interface TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS capture_sessions(
            session_id TEXT PRIMARY KEY,
            meter_id TEXT NOT NULL REFERENCES meter_sources(meter_id),
            installation_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            source_label TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            interface TEXT,
            isolation TEXT,
            transmit_capability TEXT NOT NULL DEFAULT 'absent',
            serial_parameters_json TEXT,
            catalogue_id TEXT NOT NULL,
            catalogue_version TEXT NOT NULL,
            decoder_version TEXT NOT NULL,
            notes TEXT,
            diagnostics_json TEXT);
          CREATE INDEX IF NOT EXISTS capture_sessions_meter_time
            ON capture_sessions(meter_id, started_at);
          CREATE TABLE IF NOT EXISTS frames(
            frame_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES capture_sessions(session_id),
            seq_in_session INTEGER NOT NULL,
            direction TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            raw_hex TEXT NOT NULL,
            byte_count INTEGER NOT NULL,
            crc_valid INTEGER NOT NULL,
            parse_status TEXT NOT NULL,
            slave INTEGER,
            function_code INTEGER,
            start_address INTEGER,
            register_count INTEGER,
            byte_count_field INTEGER,
            exception_code INTEGER,
            error TEXT,
            UNIQUE(session_id, seq_in_session));
          CREATE INDEX IF NOT EXISTS frames_session_order
            ON frames(session_id, frame_id);
          CREATE TABLE IF NOT EXISTS exchanges(
            exchange_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES capture_sessions(session_id),
            meter_id TEXT NOT NULL REFERENCES meter_sources(meter_id),
            request_frame_id INTEGER REFERENCES frames(frame_id),
            response_frame_id INTEGER REFERENCES frames(frame_id),
            slave INTEGER,
            function_code INTEGER,
            start_address INTEGER,
            register_count INTEGER,
            outcome TEXT NOT NULL,
            exception_code INTEGER,
            request_observed_at TEXT,
            response_observed_at TEXT,
            latency_ms REAL,
            duplicate INTEGER NOT NULL DEFAULT 0,
            error TEXT);
          CREATE INDEX IF NOT EXISTS exchanges_session_order
            ON exchanges(session_id, exchange_id);
          CREATE TABLE IF NOT EXISTS observations(
            observation_id INTEGER PRIMARY KEY,
            exchange_id INTEGER NOT NULL REFERENCES exchanges(exchange_id),
            session_id TEXT NOT NULL REFERENCES capture_sessions(session_id),
            meter_id TEXT NOT NULL REFERENCES meter_sources(meter_id),
            register_id TEXT NOT NULL,
            raw_address INTEGER NOT NULL,
            raw_words_json TEXT NOT NULL,
            value_secondary REAL,
            unit TEXT NOT NULL,
            fixed_scale REAL NOT NULL,
            scaling_source TEXT NOT NULL,
            value_primary REAL,
            primary_factor REAL,
            primary_status TEXT NOT NULL,
            ratio_ir_at REAL,
            ratio_ur_at REAL,
            ratio_status TEXT NOT NULL,
            ratio_observed_at TEXT,
            decoder_version TEXT NOT NULL,
            catalogue_id TEXT NOT NULL,
            catalogue_version TEXT NOT NULL,
            semantic_status TEXT NOT NULL,
            sign_status TEXT NOT NULL,
            eligibility TEXT NOT NULL DEFAULT 'not_calculation_eligible',
            validation_status TEXT NOT NULL DEFAULT 'unvalidated',
            decode_status TEXT NOT NULL,
            decode_error TEXT,
            interpretation TEXT,
            observed_at TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS observations_history
            ON observations(meter_id, register_id, observed_at, observation_id);
          CREATE INDEX IF NOT EXISTS observations_exchange
            ON observations(exchange_id, observation_id);
        """)
        current = self.db.execute("SELECT version FROM meter_schema_info LIMIT 1").fetchone()
        if current is None:
            self.db.execute("INSERT INTO meter_schema_info VALUES (1)")
            self.db.commit()
        elif current[0] != METER_SCHEMA_VERSION:
            raise RuntimeError(f"Unsupported meter database schema version {current[0]}")

    def ensure_source(self, meter: MeterSource, catalogue: MeterCatalogue):
        row = self.db.execute(
            "SELECT installation_id,model,catalogue_id,catalogue_version,transport,"
            "measurement_point FROM meter_sources "
            "WHERE meter_id=?", (meter.meter_id,)).fetchone()
        if row is not None:
            if (row[0], row[1], row[2], row[3], row[4], row[5]) != (
                    meter.installation_id, meter.model, catalogue.id,
                    catalogue.version, meter.transport, meter.measurement_point):
                raise ValueError("Meter identity or catalogue changed; refusing to relabel evidence")
            return
        self.db.execute("""INSERT INTO meter_sources(
          meter_id,installation_id,name,model,transport,measurement_point,
          catalogue_id,catalogue_version,serial_withheld,interface,notes,created_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
          (meter.meter_id, meter.installation_id, meter.name, meter.model,
           meter.transport, meter.measurement_point, catalogue.id, catalogue.version,
           int(bool(meter.serial)), meter.interface, meter.notes,
           datetime.now().astimezone().isoformat()))
        self.db.commit()

    def begin_session(self, *, session_id: str, meter: MeterSource,
                      catalogue: MeterCatalogue, mode: str, source_label: str,
                      started_at: str, interface: str | None = None,
                      isolation: str | None = None,
                      serial_parameters: dict | None = None,
                      notes: str | None = None):
        if mode not in ("synthetic_fixture", "offline_replay", "passive_capture"):
            raise ValueError("Unsupported capture mode")
        try:
            self.db.execute("""INSERT INTO capture_sessions(
              session_id,meter_id,installation_id,mode,source_label,started_at,
              interface,isolation,transmit_capability,serial_parameters_json,
              catalogue_id,catalogue_version,decoder_version,notes)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (session_id, meter.meter_id, meter.installation_id, mode, source_label,
               started_at, interface or meter.interface, isolation, "absent",
               json.dumps(serial_parameters) if serial_parameters else None,
               catalogue.id, catalogue.version, CHINT_DECODER_VERSION, notes))
            self.db.commit()
        except sqlite3.IntegrityError as exc:
            self.db.rollback()
            raise ValueError(
                f"Capture session {session_id!r} already exists; refusing to "
                "duplicate append-only evidence") from exc

    def add_frame(self, session_id: str, frame: ParsedFrame) -> int:
        cursor = self.db.execute("""INSERT INTO frames(
          session_id,seq_in_session,direction,observed_at,raw_hex,byte_count,
          crc_valid,parse_status,slave,function_code,start_address,register_count,
          byte_count_field,exception_code,error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (session_id, frame.seq, frame.direction, frame.observed_at.isoformat(),
           frame.raw_hex, len(frame.raw), int(frame.crc_valid), frame.status,
           frame.slave, frame.function_code, frame.start_address,
           frame.register_count, frame.byte_count, frame.exception_code, frame.error))
        self.db.commit()
        return cursor.lastrowid

    def add_exchange(self, session_id: str, meter_id: str, exchange: Exchange,
                     frame_ids: dict[int, int]) -> int:
        request, response = exchange.request, exchange.response
        cursor = self.db.execute("""INSERT INTO exchanges(
          session_id,meter_id,request_frame_id,response_frame_id,slave,function_code,
          start_address,register_count,outcome,exception_code,request_observed_at,
          response_observed_at,latency_ms,duplicate,error)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (session_id, meter_id,
           frame_ids.get(request.seq) if request else None,
           frame_ids.get(response.seq) if response else None,
           exchange.meter_id_slave,
           (request or response).function_code if (request or response) else None,
           exchange.start_address, exchange.register_count, exchange.outcome,
           exchange.exception_code,
           request.observed_at.isoformat() if request else None,
           response.observed_at.isoformat() if response else None,
           exchange.latency_ms, int(exchange.duplicate), exchange.error))
        self.db.commit()
        return cursor.lastrowid

    def add_observation(self, *, exchange_id: int, session_id: str, meter_id: str,
                        register, words: tuple[int, ...], decoded, primary: dict,
                        ratios, observed_at: str,
                        catalogue: MeterCatalogue) -> int:
        cursor = self.db.execute("""INSERT INTO observations(
          exchange_id,session_id,meter_id,register_id,raw_address,raw_words_json,
          value_secondary,unit,fixed_scale,scaling_source,value_primary,
          primary_factor,primary_status,ratio_ir_at,ratio_ur_at,ratio_status,
          ratio_observed_at,decoder_version,catalogue_id,catalogue_version,
          semantic_status,sign_status,eligibility,validation_status,
          decode_status,decode_error,interpretation,observed_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (exchange_id, session_id, meter_id, register.id, register.address,
           json.dumps(list(words)), decoded.value, register.unit, register.scale,
           "catalogue_scale_once", primary.get("value"), primary.get("factor"),
           primary.get("status", "not_computed"), ratios.ir_at, ratios.ur_at,
           ratios.status, ratios.ur_observed_at or ratios.ir_observed_at,
           CHINT_DECODER_VERSION, catalogue.id, catalogue.version,
           register.semantic_status, register.sign_status,
           "not_calculation_eligible", "unvalidated",
           decoded.decode_status, decoded.error, decoded.interpretation,
           observed_at))
        self.db.commit()
        return cursor.lastrowid

    def finish_session(self, session_id: str, ended_at: str, diagnostics: dict):
        self.db.execute("UPDATE capture_sessions SET ended_at=?,diagnostics_json=? "
                        "WHERE session_id=?",
                        (ended_at, json.dumps(diagnostics, sort_keys=True), session_id))
        self.db.commit()

    def counts(self) -> dict:
        out = {}
        for table in ("meter_sources", "capture_sessions", "frames", "exchanges",
                      "observations"):
            out[table] = self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        return out

    def close(self):
        self.db.close()
