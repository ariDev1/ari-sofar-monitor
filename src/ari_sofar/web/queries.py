"""Bounded read-only SQLite access. Each query opens an isolated RO connection."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from ari_sofar.calculations import (apparent_power_va, phase_power_sum,
                                    pv_interface_total_power, signed_power_factor,
                                    integrate_signed_energy,
                                    total_power_difference)
from datetime import timedelta

MEASUREMENT_COLUMNS = """m.measurement_id,m.device_id,m.cycle_id,m.block_id,m.name,
 m.raw_address,m.raw_words_json,m.value,m.unit,m.decoder_version,m.semantic_status,
 m.validation_status,m.sign_status,m.catalogue_id,m.catalogue_version,
 m.request_started_at,m.response_received_at,m.communication_latency_ms,
 b.outcome AS communication_outcome,b.decode_outcome,b.storage_outcome,
 c.catalogue_compatibility_status"""
MEASUREMENT_KEYS = ("measurement_id", "device_id", "cycle_id", "block_id", "name",
                    "raw_address", "raw_words_json", "value", "unit", "decoder_version",
                    "semantic_status", "validation_status", "sign_status", "catalogue_id",
                    "catalogue_version", "request_started_at", "response_received_at",
                    "communication_latency_ms", "communication_outcome", "decode_outcome",
                    "storage_outcome", "catalogue_compatibility_status")


def _measurement(row):
    item = dict(zip(MEASUREMENT_KEYS, row))
    item["raw_words"] = json.loads(item.pop("raw_words_json"))
    return item


def _block(row):
    item = dict(row)
    item["raw_words"] = json.loads(item.pop("raw_words_json")) if item["raw_words_json"] is not None else None
    return item


def derived(measurements):
    """Only calculate explicitly co-located quantities; never reconcile measured totals."""
    by_name = {m["name"]: m["value"] for m in measurements}
    out = {}
    for location in ("inverter", "pcc"):
        for phase in ("l1", "l2", "l3"):
            p = by_name.get(f"{location}_active_power_{phase}")
            voltage = by_name.get(f"ac_voltage_{phase}")
            current = by_name.get(f"{location}_current_{phase}")
            # AC voltage is inverter-side; no PCC voltage has been identified.
            if location == "inverter" and voltage is not None and current is not None:
                s = apparent_power_va(voltage, current,
                                      voltage_location=f"inverter {phase}",
                                      current_location=f"inverter {phase}")
                out[f"inverter_apparent_power_{phase}"] = {"value": s, "unit": "VA",
                    "assumption": "Inverter AC voltage and inverter current are co-located"}
                if p is not None:
                    pf = signed_power_factor(p, s)
                    if pf is not None:
                        out[f"inverter_calculated_pf_{phase}"] = {"value": pf, "unit": "1",
                            "assumption": "P/S from inverter-side voltage and current"}
        for quantity in ("active", "reactive"):
            keys = [f"{location}_{quantity}_power_{phase}" for phase in ("l1", "l2", "l3")]
            if all(key in by_name for key in keys):
                total = phase_power_sum(by_name[key] for key in keys)
                out[f"{location}_{quantity}_phase_sum"] = {"value": total,
                    "unit": "W" if quantity == "active" else "var", "assumption": "Sum of three reported phases"}
                reported = by_name.get(f"{location}_{quantity}_power_total")
                if reported is not None:
                    out[f"{location}_{quantity}_difference"] = {
                        "value": total_power_difference(total, reported),
                        "unit": "W" if quantity == "active" else "var",
                        "assumption": "Phase sum minus independently reported total"}
    if "pv1_power" in by_name and "pv2_power" in by_name:
        out["pv_interface_combined_power"] = {"value": pv_interface_total_power(
            (by_name["pv1_power"], by_name["pv2_power"])), "unit": "W",
            "assumption": "Sum of two PV-interface power channels; not solar attribution"}
    return out


class EvidenceQueries:
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def latest(self, device_id):
        with self.connect() as db:
            cycle = db.execute("""SELECT * FROM cycles WHERE device_id=? AND completed_at IS NOT NULL
                                  ORDER BY started_at DESC,
                                  cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
            if cycle is None:
                return {"device_id": device_id, "cycle": None, "measurements": [],
                        "blocks": [], "derived": {}}
            measurements = [_measurement(r) for r in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                    LEFT JOIN blocks b ON b.block_id=m.block_id
                    JOIN cycles c ON c.cycle_id=m.cycle_id
                    WHERE m.device_id=? AND m.cycle_id=? ORDER BY m.measurement_id""",
                (device_id, cycle["cycle_id"]))]
            blocks = [_block(r) for r in db.execute(
                "SELECT * FROM blocks WHERE device_id=? AND cycle_id=? ORDER BY block_id",
                (device_id, cycle["cycle_id"]))]
            return {"device_id": device_id, "cycle": dict(cycle), "measurements": measurements,
                    "blocks": blocks, "derived": derived(measurements)}

    def history(self, device_id, name, start, end, limit, cursor=0):
        with self.connect() as db:
            rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
              JOIN cycles c ON c.cycle_id=m.cycle_id
              LEFT JOIN blocks b ON b.block_id=m.block_id
              WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
                AND m.response_received_at<=? AND m.measurement_id>?
              ORDER BY m.measurement_id LIMIT ?""",
              (device_id, name, start, end, cursor, limit + 1)).fetchall()
            page = [_measurement(r) for r in rows[:limit]]
            return {"device_id": device_id, "channel": name, "samples": page,
                    "next_cursor": page[-1]["measurement_id"] if len(rows) > limit else None,
                    "limit": limit}

    def sample(self, device_id, measurement_id):
        with self.connect() as db:
            row = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.measurement_id=?""",
                (device_id, measurement_id)).fetchone()
            return _measurement(row) if row else None

    def cycle(self, device_id, cycle_id):
        with self.connect() as db:
            cycle = db.execute("SELECT * FROM cycles WHERE device_id=? AND cycle_id=?",
                               (device_id, cycle_id)).fetchone()
            if cycle is None:
                return None
            blocks = [_block(r) for r in db.execute(
                "SELECT * FROM blocks WHERE cycle_id=? AND device_id=? ORDER BY block_id",
                (cycle_id, device_id))]
            measurements = [_measurement(r) for r in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.cycle_id=? ORDER BY m.measurement_id""",
                (device_id, cycle_id))]
            return {"cycle": dict(cycle), "blocks": blocks, "measurements": measurements}

    def raw(self, device_id, cycle_id=None):
        with self.connect() as db:
            if cycle_id is None:
                row = db.execute("""SELECT cycle_id FROM cycles WHERE device_id=?
                  AND completed_at IS NOT NULL
                  ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
                cycle_id = row[0] if row else None
            if cycle_id is None:
                return {"device_id": device_id, "cycle_id": None, "blocks": []}
            if not db.execute("SELECT 1 FROM cycles WHERE cycle_id=? AND device_id=?",
                              (cycle_id, device_id)).fetchone():
                return None
            return {"device_id": device_id, "cycle_id": cycle_id,
                    "blocks": [_block(row) for row in db.execute(
                        "SELECT * FROM blocks WHERE cycle_id=? AND device_id=? ORDER BY block_id",
                        (cycle_id, device_id))]}

    def diagnostics(self, device_id, max_age_seconds=10):
        with self.connect() as db:
            cycle = db.execute("""SELECT * FROM cycles WHERE device_id=?
                ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
            last_success = db.execute("""SELECT response_received_at FROM blocks
                WHERE device_id=? AND outcome='success'
                ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
            last_failure = db.execute("""SELECT request_started_at,outcome,error FROM blocks
                WHERE device_id=? AND outcome IN ('communication_error','connection_error')
                ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
            recent = db.execute("""SELECT outcome,decode_outcome,storage_outcome,latency_ms
                FROM blocks WHERE device_id=? ORDER BY block_id DESC LIMIT 120""",
                (device_id,)).fetchall()
            previous_cycle = db.execute("""SELECT started_at FROM cycles WHERE device_id=?
                AND started_at<? ORDER BY started_at DESC LIMIT 1""",
                (device_id, cycle["started_at"])).fetchone() if cycle else None
            block_details = [dict(r) for r in db.execute("""SELECT name,outcome,latency_ms,
                decode_outcome,storage_outcome,error,request_started_at,response_received_at
                FROM blocks WHERE device_id=? AND cycle_id=? ORDER BY block_id""",
                (device_id, cycle["cycle_id"]))] if cycle else []
            now = datetime.now(timezone.utc)
            age = ((now - datetime.fromisoformat(last_success[0])).total_seconds()
                   if last_success and last_success[0] else None)
            # Counts are historical diagnostics, not required for every live snapshot.
            return {"device_id": device_id, "has_history": cycle is not None,
                "latest_cycle": dict(cycle) if cycle else None,
                "last_success_at": last_success[0] if last_success else None,
                "last_communication_failure": dict(last_failure) if last_failure else None,
                "age_seconds": age, "fresh": age is not None and age <= max_age_seconds,
                "previous_cycle_started_at": previous_cycle[0] if previous_cycle else None,
                "actual_cycle_interval_seconds": ((datetime.fromisoformat(cycle["started_at"]) -
                    datetime.fromisoformat(previous_cycle[0])).total_seconds()
                    if cycle and previous_cycle else None),
                "cycle_duration_seconds": ((datetime.fromisoformat(cycle["completed_at"]) -
                    datetime.fromisoformat(cycle["started_at"])).total_seconds()
                    if cycle and cycle["completed_at"] else None),
                "recent_window_blocks": len(recent),
                "recent_successful_requests": sum(r[0] == "success" for r in recent),
                "recent_failed_requests": sum(r[0] in ("communication_error","connection_error") for r in recent),
                "recent_decoder_failures": sum(r[1] == "error" for r in recent),
                "recent_storage_failures": sum(r[2] not in ("success","legacy_unknown") for r in recent),
                "recent_min_latency_ms": min((r[3] for r in recent if r[3] is not None), default=None),
                "recent_max_latency_ms": max((r[3] for r in recent if r[3] is not None), default=None),
                "blocks": block_details}

    def energy(self, device_id, name, start, end, max_interval_seconds):
        """Bounded scientific integration from original successful persisted observations."""
        with self.connect() as db:
            samples = db.execute("""SELECT response_received_at,value FROM measurements
                WHERE device_id=? AND name=? AND response_received_at>=?
                  AND response_received_at<=?
                ORDER BY response_received_at,measurement_id LIMIT 3602""",
                (device_id, name, start, end)).fetchall()
            if len(samples) > 3601:
                return {"device_id": device_id, "channel": name, "status": "window_too_dense",
                        "reason": "Reduce the interval; energy integration requires complete evidence"}
            definition = db.execute("""SELECT b.name FROM measurements m
                JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=? ORDER BY m.measurement_id DESC LIMIT 1""",
                (device_id, name)).fetchone()
            block_name = definition[0] if definition else None
            failures = db.execute("""SELECT request_started_at,outcome FROM blocks
                WHERE device_id=? AND (name=? OR name='connection')
                AND (outcome!='success' OR decode_outcome='error'
                     OR storage_outcome NOT IN ('success','legacy_unknown'))
                AND request_started_at>? AND request_started_at<?
                ORDER BY request_started_at LIMIT 3602""",
                (device_id, block_name, start, end)).fetchall()
            if len(failures) > 3601:
                return {"device_id": device_id, "channel": name, "status": "window_too_dense"}
            points = [(datetime.fromisoformat(r[0]), r[1]) for r in samples]
            failures = [(datetime.fromisoformat(r[0]), r[1]) for r in failures]
            result = integrate_signed_energy(points, max_interval=timedelta(
                seconds=max_interval_seconds), failures=failures)
            if result is None:
                return {"device_id": device_id, "channel": name, "status": "insufficient_coverage",
                        "sample_count": len(points)}
            return {"device_id": device_id, "channel": name, "status": "calculated",
                "sample_count": len(points), "positive_kwh": result.positive_kwh,
                "negative_kwh": result.negative_kwh, "net_kwh": result.net_kwh,
                "coverage_seconds": result.coverage_seconds, "total_seconds": result.total_seconds,
                "coverage_fraction": result.coverage_fraction,
                "excluded_intervals": [(a.isoformat(), b.isoformat(), reason)
                                       for a, b, reason in result.excluded_intervals],
                "assumption": "Linear interpolation between successful adjacent observations only; "
                              "known failures and timestamp gaps exclude intervals"}
