"""Stored-evidence row interpretation and bounded state-context retrieval.

This core module sits between SQLite access and pure derivation/export so the
CLI/export layer does not depend on the web package.  Queries remain read-only
and every row keeps its original stored evidence fields.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .capability import annotate_ac_measurements, annotate_load_measurements
from .derived import _as_datetime

MEASUREMENT_COLUMNS = """m.measurement_id,m.device_id,m.cycle_id,m.block_id,m.name,
 m.raw_address,m.raw_words_json,m.value,m.unit,m.decoder_version,m.semantic_status,
 m.validation_status,m.sign_status,m.catalogue_id,m.catalogue_version,
 m.request_started_at,m.response_received_at,m.communication_latency_ms,
 b.outcome AS communication_outcome,b.decode_outcome,b.storage_outcome,
 c.catalogue_compatibility_status"""
MEASUREMENT_KEYS = (
    "measurement_id", "device_id", "cycle_id", "block_id", "name",
    "raw_address", "raw_words_json", "value", "unit", "decoder_version",
    "semantic_status", "validation_status", "sign_status", "catalogue_id",
    "catalogue_version", "request_started_at", "response_received_at",
    "communication_latency_ms", "communication_outcome", "decode_outcome",
    "storage_outcome", "catalogue_compatibility_status",
)


def measurement_row(row: sqlite3.Row | tuple) -> dict[str, Any]:
    item = dict(zip(MEASUREMENT_KEYS, row))
    item["raw_words"] = json.loads(item.pop("raw_words_json"))
    return item


# Backward-compatible private alias used by existing modules/tests.
_measurement = measurement_row


def block_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["raw_words"] = (json.loads(item.pop("raw_words_json"))
                         if item["raw_words_json"] is not None else None)
    return item


_block = block_row


def calculation_inputs(db: sqlite3.Connection,
                       measurements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy rows and annotate their own response mask before any derivation."""
    inputs = [dict(item) for item in measurements]
    annotate_ac_measurements(db, inputs)
    annotate_load_measurements(db, inputs)
    return inputs


def operating_state_at_or_before(db: sqlite3.Connection, device_id: str,
                                 reference_time: Any) -> dict[str, Any] | None:
    """Latest persisted state observation at or before one cycle boundary."""
    if reference_time is None:
        return None
    row = db.execute(
        f"""SELECT {MEASUREMENT_COLUMNS}
        FROM measurements m INDEXED BY measurements_history
        JOIN cycles c ON c.cycle_id=m.cycle_id
        LEFT JOIN blocks b ON b.block_id=m.block_id
        WHERE m.device_id=? AND m.name='inverter_operating_state'
          AND m.response_received_at IS NOT NULL
          AND m.response_received_at<=?
        ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
        (device_id, reference_time)).fetchone()
    return measurement_row(row) if row is not None else None


_operating_state_at_or_before = operating_state_at_or_before


def operating_state_timeline(db: sqlite3.Connection, device_id: str,
                             min_reference, max_reference):
    """Bounded state observations needed to resolve a batch of cycles.

    Includes the latest observation at or before ``min_reference`` plus every
    observation up to ``max_reference``; never reads rows after the batch.
    """
    items = []
    seed = operating_state_at_or_before(db, device_id, min_reference)
    if seed is not None:
        items.append(seed)
    rows = db.execute(
        f"""SELECT {MEASUREMENT_COLUMNS}
        FROM measurements m INDEXED BY measurements_history
        JOIN cycles c ON c.cycle_id=m.cycle_id
        LEFT JOIN blocks b ON b.block_id=m.block_id
        WHERE m.device_id=? AND m.name='inverter_operating_state'
          AND m.response_received_at IS NOT NULL
          AND m.response_received_at>? AND m.response_received_at<=?
        ORDER BY m.response_received_at,m.measurement_id""",
        (device_id, min_reference, max_reference)).fetchall()
    items.extend(measurement_row(row) for row in rows)
    timed = []
    for item in items:
        observed = _as_datetime(item.get("response_received_at"))
        if observed is not None:
            timed.append((observed, item))
    timed.sort(key=lambda pair: (pair[0], pair[1].get("measurement_id") or 0))
    return timed
