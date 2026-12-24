"""Synthetic Phase 2E additive-index upgrade measurement (offline, no hardware).

Creates a schema-v9 synthetic existing database without the Phase 2D additive
indexes, then measures first-open index creation time, additional SQLite/WAL
storage, repeated-open no-op timing, integrity checks and preserved row counts.
No production database/config, service or device is opened or contacted.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ari_sofar.storage import (  # noqa: E402
    _CONTROL_EVIDENCE_INDEXES, Store)


ADDITIVE_INDEXES = tuple(name for name, _statement in _CONTROL_EVIDENCE_INDEXES)


def _size(path: Path) -> dict:
    parts = {}
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        parts[suffix or "main"] = (
            candidate.stat().st_size if candidate.exists() else 0)
    return {**parts, "total_bytes": sum(parts.values())}


def _indexes(path: Path) -> set[str]:
    with sqlite3.connect(path) as db:
        return {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}


def _counts(path: Path) -> dict[str, int]:
    with sqlite3.connect(path) as db:
        return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("cycles", "blocks", "measurements",
                              "auxiliary_snapshots", "auxiliary_blocks",
                              "auxiliary_values")}


def build_existing(path: Path, cycles: int) -> None:
    Store(path).close()
    db = sqlite3.connect(str(path), timeout=120)
    db.execute("PRAGMA synchronous=OFF")
    db.execute("PRAGMA journal_mode=WAL")
    for name in ADDITIVE_INDEXES:
        db.execute(f"DROP INDEX IF EXISTS {name}")
    devices = ("synthetic_ari", "synthetic_labor")
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    cycle_rows, block_rows, measurement_rows = [], [], []
    snapshot_rows, aux_block_rows, aux_value_rows = [], [], []
    block_id = 0
    aux_block_id = 0
    aux_value_id = 0
    for index in range(cycles):
        device = devices[index % len(devices)]
        at = (base + timedelta(seconds=index)).isoformat()
        cycle_id = f"c{index:08d}"
        cycle_rows.append((cycle_id, device, at, at, "cat", "1", "dec", 0,
                           "success", "unverified"))
        block_id += 1
        block_rows.append((block_id, cycle_id, device, "ac", 0x0480, 2, at, at,
                           1.0, "success", None, "[1,2]", "success", "success",
                           "cat", "1", "dec", None, None))
        for name, value in (("ac_voltage_l1", 230.0),
                            ("inverter_operating_state", 2.0 if index % 200 else 3.0)):
            measurement_rows.append((
                cycle_id, device, name, 0x0480, "[1]", value, "1", "dec",
                "validated", "1", block_id, "cat", at, at, 1.0,
                "not_applicable", "validated"))
        if index % 30 == 0:
            snapshot_id = f"s{index:08d}"
            snapshot_rows.append((snapshot_id, device, "device_metadata", at, at,
                                  "cat", "1", "dec", "unverified", "completed"))
            for parameter_id in ("battery_configured_capacity_ah",
                                 "general_capability_mask"):
                aux_block_id += 1
                aux_block_rows.append((
                    aux_block_id, snapshot_id, parameter_id, 0x1000, 2, at, at,
                    1.0, "success", None, "[1,2]", "success", None, "success", None))
                aux_value_id += 1
                aux_value_rows.append((
                    aux_value_id, aux_block_id, json.dumps(100), "Ah", None,
                    "validated", "synthetic", "dec"))
        if len(cycle_rows) >= 2000:
            _flush(db, cycle_rows, block_rows, measurement_rows)
    _flush(db, cycle_rows, block_rows, measurement_rows)
    db.executemany(
        """INSERT INTO auxiliary_snapshots(snapshot_id,device_id,kind,started_at,
           completed_at,catalogue_id,catalogue_version,decoder_version,
           compatibility_status,discovery_status)
           VALUES(?,?,?,?,?,?,?,?,?,?)""", snapshot_rows)
    db.executemany(
        """INSERT INTO auxiliary_blocks(block_id,snapshot_id,parameter_id,
           start_address,register_count,request_started_at,response_received_at,
           latency_ms,outcome,error,raw_words_json,decode_outcome,decode_error,
           storage_outcome,storage_error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        aux_block_rows)
    db.executemany(
        """INSERT INTO auxiliary_values(value_id,block_id,value_json,unit,
           interpretation,semantic_status,definition_source,decoder_version)
           VALUES(?,?,?,?,?,?,?,?)""", aux_value_rows)
    db.commit()
    db.close()


def _flush(db, cycle_rows, block_rows, measurement_rows):
    db.executemany(
        """INSERT INTO cycles(cycle_id,device_id,started_at,completed_at,
           catalogue_id,catalogue_version,decoder_version,overrun,
           communication_outcome,catalogue_compatibility_status)
           VALUES(?,?,?,?,?,?,?,?,?,?)""", cycle_rows)
    db.executemany(
        """INSERT INTO blocks(block_id,cycle_id,device_id,name,start_address,
           register_count,request_started_at,response_received_at,latency_ms,
           outcome,error,raw_words_json,decode_outcome,storage_outcome,
           catalogue_id,catalogue_version,decoder_version,decode_error,
           storage_error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        block_rows)
    db.executemany(
        """INSERT INTO measurements(cycle_id,device_id,name,raw_address,
           raw_words_json,value,unit,decoder_version,semantic_status,
           catalogue_version,block_id,catalogue_id,request_started_at,
           response_received_at,communication_latency_ms,sign_status,
           validation_status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        measurement_rows)
    db.commit()
    cycle_rows.clear(); block_rows.clear(); measurement_rows.clear()


def run(cycles: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="phase2e-index-upgrade-") as tmp:
        path = Path(tmp) / "synthetic-existing-v9.sqlite"
        build_started = time.perf_counter()
        build_existing(path, cycles)
        build_seconds = time.perf_counter() - build_started
        before_indexes = _indexes(path)
        assert not (set(ADDITIVE_INDEXES) & before_indexes)
        before_counts = _counts(path)
        before_size = _size(path)
        upgrade_started = time.perf_counter()
        store = Store(path)
        upgrade_seconds = time.perf_counter() - upgrade_started
        store.close()
        after_indexes = _indexes(path)
        missing_after = sorted(set(ADDITIVE_INDEXES) - after_indexes)
        after_size = _size(path)
        after_counts = _counts(path)
        noop_started = time.perf_counter()
        Store(path).close()
        noop_seconds = time.perf_counter() - noop_started
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            foreign_keys = db.execute("PRAGMA foreign_key_check").fetchall()
            schema_version = db.execute(
                "SELECT version FROM schema_info").fetchone()[0]
        finally:
            db.close()
        return {
            "dataset": {
                "cycles": cycles,
                "devices": 2,
                "build_seconds": round(build_seconds, 3),
                "rows": before_counts,
                "storage_before": before_size,
                "storage_after": after_size,
            },
            "additive_indexes": list(ADDITIVE_INDEXES),
            "missing_after_upgrade": missing_after,
            "index_creation_seconds": round(upgrade_seconds, 3),
            "noop_reopen_seconds": round(noop_seconds, 4),
            "storage_delta_bytes": {
                suffix: after_size[suffix] - before_size[suffix]
                for suffix in after_size
            },
            "storage_delta_percent": round(
                100.0 * (after_size["total_bytes"] - before_size["total_bytes"]) /
                max(1, before_size["total_bytes"]), 2),
            "evidence_counts_preserved": after_counts == before_counts,
            "schema_version": schema_version,
            "integrity_check": integrity,
            "foreign_key_violations": len(foreign_keys),
            "synthetic_database_outside_repository": True,
            "production_database_opened": False,
            "physical_device_requests": 0,
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycles", type=int, default=60000)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = run(args.cycles)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
