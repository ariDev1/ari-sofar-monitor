"""Read-only CHINT evidence access for the HTTP API."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .catalogue import MeterCatalogue
from .decoder import calculated_rms_quantities, pq_vector_diagnostics


class MeterReadQueries:
    def __init__(self, path: str | Path | None):
        self.path = str(path) if path else None

    @property
    def available(self) -> bool:
        return bool(self.path and Path(self.path).is_file())

    @contextmanager
    def connect(self):
        if not self.path or not Path(self.path).is_file():
            yield None
            return
        db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _observation(row) -> dict:
        item = dict(row)
        item["raw_words"] = json.loads(item.pop("raw_words_json"))
        return item

    def sessions(self, meter_id: str, limit: int = 20):
        with self.connect() as db:
            if db is None:
                return []
            rows = db.execute("""SELECT * FROM capture_sessions WHERE meter_id=?
                                 ORDER BY started_at DESC, session_id LIMIT ?""",
                              (meter_id, limit)).fetchall()
        return [{**dict(row),
                 "diagnostics": json.loads(row["diagnostics_json"])
                 if row["diagnostics_json"] else None}
                for row in rows]

    def session(self, meter_id: str, session_id: str):
        with self.connect() as db:
            if db is None:
                return None
            row = db.execute("""SELECT * FROM capture_sessions
                                WHERE meter_id=? AND session_id=?""",
                             (meter_id, session_id)).fetchone()
            if row is None:
                return None
            counts = {
                "frames": db.execute("SELECT count(*) FROM frames WHERE session_id=?",
                                     (session_id,)).fetchone()[0],
                "exchanges": db.execute("SELECT count(*) FROM exchanges WHERE session_id=?",
                                        (session_id,)).fetchone()[0],
                "observations": db.execute("SELECT count(*) FROM observations WHERE session_id=?",
                                           (session_id,)).fetchone()[0],
            }
            coverage = db.execute("""SELECT count(DISTINCT register_id) FROM observations
                                     WHERE session_id=?""", (session_id,)).fetchone()[0]
        return {**dict(row), "diagnostics": json.loads(row["diagnostics_json"])
                if row["diagnostics_json"] else None, "counts": counts,
                "observed_registers": coverage}

    def latest_observations(self, meter_id: str):
        with self.connect() as db:
            if db is None:
                return []
            rows = db.execute("""
              SELECT o.*, e.outcome AS exchange_outcome, e.duplicate,
                     e.request_observed_at, e.response_observed_at,
                     s.source_label, s.mode, s.started_at AS session_started_at,
                     s.ended_at AS session_ended_at
              FROM observations o
              JOIN exchanges e ON e.exchange_id=o.exchange_id
              JOIN capture_sessions s ON s.session_id=o.session_id
              WHERE o.meter_id=? AND o.observation_id=(
                SELECT max(o2.observation_id) FROM observations o2
                WHERE o2.meter_id=o.meter_id AND o2.register_id=o.register_id)
              ORDER BY o.register_id""", (meter_id,)).fetchall()
        return [self._observation(row) for row in rows]

    def latest_session_observations(self, meter_id: str):
        with self.connect() as db:
            if db is None:
                return [], None
            session = db.execute("""SELECT session_id FROM capture_sessions
                WHERE meter_id=? ORDER BY started_at DESC, session_id LIMIT 1""",
                (meter_id,)).fetchone()
            if session is None:
                return [], None
            rows = db.execute("""SELECT o.*, e.outcome AS exchange_outcome,
                 e.duplicate, s.source_label, s.mode
                 FROM observations o JOIN exchanges e ON e.exchange_id=o.exchange_id
                 JOIN capture_sessions s ON s.session_id=o.session_id
                 WHERE o.session_id=? ORDER BY o.observation_id""",
                (session["session_id"],)).fetchall()
        return [self._observation(row) for row in rows], session["session_id"]

    def latest(self, meter_id: str, catalogue: MeterCatalogue):
        observations = self.latest_observations(meter_id)
        session_rows = self.sessions(meter_id, 1)
        latest_session = self.session(meter_id, session_rows[0]["session_id"]) \
            if session_rows else None
        calculated = {
            "rms_apparent_power": calculated_rms_quantities(observations),
            "pq_vector_diagnostic": pq_vector_diagnostics(observations),
        }
        for observation in observations:
            definition = catalogue.by_id(observation["register_id"])
            observation["category"] = definition.category if definition else None
            observation["primary_factor_kind"] = (
                definition.primary_factor_kind if definition else None)
            observation["source"] = definition.source if definition else None
            observation["applicability"] = definition.applicability if definition else None
            observation["fixed_scale"] = definition.scale if definition else None
            observation["age_seconds"] = _age(observation["observed_at"])
        synthetic = any(o["source_label"] == "synthetic_fixture" for o in observations)
        return {
            "meter_id": meter_id,
            "synthetic": synthetic,
            "source_labels": sorted({o["source_label"] for o in observations}),
            "observations": observations,
            "calculated": calculated,
            "latest_session": latest_session,
            "latest_observation_at": max((o["observed_at"] for o in observations),
                                         default=None),
            "note": ("Stored CHINT observations. Values are secondary-side unless "
                     "a separately labelled primary candidate is present. No value "
                     "is calculation-eligible or physically validated."),
        }

    def history(self, meter_id: str, register_id: str, start: str, end: str,
                limit: int, cursor: int | None = None, after: bool = False):
        with self.connect() as db:
            if db is None:
                return {"samples": [], "next_cursor": None, "complete": True}
            if after:
                rows = db.execute("""
                  SELECT o.*, e.outcome AS exchange_outcome, e.duplicate,
                         s.source_label, s.mode
                  FROM observations o JOIN exchanges e ON e.exchange_id=o.exchange_id
                  JOIN capture_sessions s ON s.session_id=o.session_id
                  WHERE o.meter_id=? AND o.register_id=? AND o.observed_at BETWEEN ? AND ?
                    AND o.observation_id>? ORDER BY o.observation_id LIMIT ?""",
                  (meter_id, register_id, start, end, cursor or 0, limit + 1)).fetchall()
            else:
                rows = db.execute("""
                  SELECT o.*, e.outcome AS exchange_outcome, e.duplicate,
                         s.source_label, s.mode
                  FROM observations o JOIN exchanges e ON e.exchange_id=o.exchange_id
                  JOIN capture_sessions s ON s.session_id=o.session_id
                  WHERE o.meter_id=? AND o.register_id=? AND o.observed_at BETWEEN ? AND ?
                    AND (? IS NULL OR o.observation_id<?)
                  ORDER BY o.observation_id DESC LIMIT ?""",
                  (meter_id, register_id, start, end, cursor, cursor, limit + 1)).fetchall()
        samples = [self._observation(row) for row in rows[:limit]]
        if not after:
            samples.reverse()
        return {"samples": samples,
                "next_cursor": rows[limit]["observation_id"] if len(rows) > limit else None,
                "complete": len(rows) <= limit,
                "synthetic": any(s["source_label"] == "synthetic_fixture"
                                 for s in samples),
                "note": "Exact stored CHINT observations; no interpolation or resampling."}

    def frames(self, meter_id: str, session_id: str | None, limit: int = 200):
        with self.connect() as db:
            if db is None:
                return []
            if session_id:
                rows = db.execute("""SELECT f.*, s.source_label AS session_source_label
                    FROM frames f
                    JOIN capture_sessions s ON s.session_id=f.session_id
                    WHERE s.meter_id=? AND f.session_id=?
                    ORDER BY f.frame_id LIMIT ?""",
                    (meter_id, session_id, limit)).fetchall()
            else:
                rows = db.execute("""SELECT f.*, s.source_label AS session_source_label
                    FROM frames f
                    JOIN capture_sessions s ON s.session_id=f.session_id
                    WHERE s.meter_id=? ORDER BY f.frame_id DESC LIMIT ?""",
                    (meter_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def exchanges(self, meter_id: str, session_id: str | None, limit: int = 200):
        with self.connect() as db:
            if db is None:
                return []
            if session_id:
                rows = db.execute("""SELECT e.*, s.source_label AS session_source_label
                    FROM exchanges e
                    JOIN capture_sessions s ON s.session_id=e.session_id
                    WHERE e.meter_id=? AND e.session_id=?
                    ORDER BY e.exchange_id LIMIT ?""",
                    (meter_id, session_id, limit)).fetchall()
            else:
                rows = db.execute("""SELECT e.*, s.source_label AS session_source_label
                    FROM exchanges e
                    JOIN capture_sessions s ON s.session_id=e.session_id
                    WHERE e.meter_id=?
                    ORDER BY e.exchange_id DESC LIMIT ?""",
                    (meter_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def status(self, meter_id: str):
        with self.connect() as db:
            if db is None:
                return {"sessions": 0, "observations": 0, "frames": 0,
                        "exchanges": 0, "latest_session": None,
                        "latest_observation_at": None, "synthetic": False}
            sessions = db.execute("SELECT count(*) FROM capture_sessions WHERE meter_id=?",
                                  (meter_id,)).fetchone()[0]
            observations = db.execute("SELECT count(*), max(observed_at) FROM observations "
                                      "WHERE meter_id=?", (meter_id,)).fetchone()
            frames = db.execute("SELECT count(*) FROM frames f JOIN capture_sessions s "
                                "ON s.session_id=f.session_id WHERE s.meter_id=?",
                                (meter_id,)).fetchone()[0]
            exchanges = db.execute("SELECT count(*) FROM exchanges WHERE meter_id=?",
                                   (meter_id,)).fetchone()[0]
            last = db.execute("""SELECT * FROM capture_sessions WHERE meter_id=?
                                 ORDER BY started_at DESC, session_id LIMIT 1""",
                             (meter_id,)).fetchone()
        return {"sessions": sessions, "observations": observations[0],
                "frames": frames, "exchanges": exchanges,
                "latest_observation_at": observations[1],
                "latest_session": ({**dict(last),
                                    "diagnostics": json.loads(last["diagnostics_json"])
                                    if last["diagnostics_json"] else None}
                                   if last else None),
                "synthetic": bool(last and last["source_label"] == "synthetic_fixture")}


def _age(value: str | None):
    if not value:
        return None
    return round((datetime.now(timezone.utc) -
                  datetime.fromisoformat(value)).total_seconds(), 3)
