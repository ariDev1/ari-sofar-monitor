"""Read-only extraction of persisted capability/control evidence.

Opens the production database in SQLite mode=ro only; never writes, polls a
device, modifies an allowlist or starts acquisition.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any


def _latest_auxiliary(db, device_id: str, parameter_ids: tuple[str, ...]
                      ) -> dict[str, dict[str, Any]]:
    result = {}
    for parameter_id in parameter_ids:
        row = db.execute(
            """SELECT v.value_json,b.response_received_at,s.kind,
                      b.start_address,s.snapshot_id,b.outcome,b.decode_outcome
               FROM auxiliary_snapshots s
               JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
               JOIN auxiliary_values v ON v.block_id=b.block_id
               WHERE s.device_id=? AND b.parameter_id=?
                 AND b.outcome='success' AND b.decode_outcome='success'
               ORDER BY b.response_received_at DESC, b.block_id DESC LIMIT 1""",
            (device_id, parameter_id)).fetchone()
        if row is None:
            continue
        try:
            value = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        result[parameter_id] = {
            "value": value, "observed_at": row[1], "kind": row[2],
            "raw_address": row[3], "snapshot_id": row[4],
            "outcome": row[5], "decode_outcome": row[6],
        }
    return result


def _mask_value(record: dict[str, Any] | None) -> Any:
    if record is None:
        return None
    value = record.get("value")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if "raw_words" in value:
            return value["raw_words"]
        if isinstance(value.get("fields"), dict):
            fields = value["fields"]
            for field in fields.values():
                if isinstance(field, dict) and "raw_words" in field:
                    return field["raw_words"]
    return value


def read_persisted_control_evidence(database: str | Path, device_id: str
                                    ) -> dict[str, Any]:
    path = Path(database)
    if not path.is_file():
        return {"capability_evidence": {}, "configuration_readback": {},
                "provenance": {"database_available": False}}
    uri = path.resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=10)
    db.execute("PRAGMA query_only=ON")
    try:
        records = _latest_auxiliary(
            db, device_id,
            ("remote_control_mask", "remote3_mask", "energy_storage_mode",
             "power_control_flags", "remote_on_off_control"))
    except sqlite3.Error as exc:
        return {"capability_evidence": {}, "configuration_readback": {},
                "provenance": {"database_available": True, "error": type(exc).__name__}}
    finally:
        db.close()
    capability = {
        "remote1_mask": _mask_value(records.get("remote_control_mask")),
        "remote3_mask": _mask_value(records.get("remote3_mask")),
        "provenance": {
            name: {key: record[key] for key in
                   ("observed_at", "kind", "raw_address", "snapshot_id")}
            for name, record in records.items()
        },
        "note": ("Persisted read-only evidence only; missing masks remain "
                 "missing/unverified, not zero or supported"),
    }
    configuration = {}
    for source, tool_key in (
            ("energy_management_mode", "energy_storage_mode"),
            ("power_control_flags", "power_control_flags"),
            ("remote_on_off", "remote_on_off_control")):
        record = records.get(tool_key)
        if record is None:
            continue
        value = record.get("value")
        if isinstance(value, dict) and "fields" in value:
            fields = value.get("fields") or {}
            field = fields.get(tool_key) or (next(iter(fields.values()))
                                             if len(fields) == 1 else None)
            if isinstance(field, dict):
                value = field.get("value", field.get("decoded_candidate"))
        configuration[source] = {
            "value": value, "observed_at": record["observed_at"],
            "kind": record["kind"], "raw_address": record["raw_address"],
        }
    return {
        "capability_evidence": capability,
        "configuration_readback": configuration,
        "provenance": {
            "database_available": True,
            "read_only": True,
            "returns_only_persisted_evidence": True,
        },
    }
