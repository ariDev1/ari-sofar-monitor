"""Read-only extraction of persisted capability/control evidence.

Opens the production database in SQLite mode=ro only; never writes, polls a
device, modifies an allowlist or starts acquisition.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any

from ari_sofar.storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
)


def _latest_auxiliary(db, device_id: str, parameter_ids: tuple[str, ...]
                      ) -> dict[str, dict[str, Any]]:
    result = {}
    for parameter_id in parameter_ids:
        row = db.execute(
            """SELECT v.value_json,b.response_received_at,s.kind,
                      b.start_address,s.snapshot_id,b.outcome,b.decode_outcome,
                      b.raw_words_json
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
        try:
            raw_words = (json.loads(row[7]) if row[7] is not None else None)
        except (TypeError, ValueError):
            raw_words = None
        result[parameter_id] = {
            "value": value, "observed_at": row[1], "kind": row[2],
            "raw_address": row[3], "snapshot_id": row[4],
            "outcome": row[5], "decode_outcome": row[6],
            "raw_words": raw_words,
        }
    return result


def _latest_field(db, device_id: str, field_id: str,
                  block_names: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """Latest successful decoded value, including fields inside block payloads."""
    names = (field_id,) + tuple(name for name in block_names if name != field_id)
    placeholders = ",".join("?" for _ in names)
    rows = db.execute(
        f"""SELECT v.value_json,b.response_received_at,s.kind,
                  b.start_address,s.snapshot_id,b.parameter_id,b.raw_words_json
            FROM auxiliary_snapshots s
            JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
            JOIN auxiliary_values v ON v.block_id=b.block_id
            WHERE s.device_id=? AND b.parameter_id IN ({placeholders})
              AND b.outcome='success' AND b.decode_outcome='success'
            ORDER BY b.response_received_at DESC, b.block_id DESC LIMIT 100""",
        (device_id, *names)).fetchall()
    for row in rows:
        try:
            value = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        field_payload = None
        selected = value
        if isinstance(value, dict) and isinstance(value.get("fields"), dict):
            fields = value["fields"]
            candidate = fields.get(field_id)
            if not isinstance(candidate, dict):
                continue
            field_payload = candidate
            selected = candidate.get("value", candidate.get("decoded_candidate"))
        elif row[5] != field_id:
            continue
        raw_words = None
        if field_payload is not None and field_payload.get("raw_words") is not None:
            raw_words = field_payload.get("raw_words")
        elif row[6] is not None:
            try:
                raw_words = json.loads(row[6])
            except (TypeError, ValueError):
                raw_words = None
        result = {
            "value": selected,
            "observed_at": row[1],
            "kind": row[2],
            "raw_address": row[3],
            "snapshot_id": row[4],
            "block": row[5],
            "raw_words": raw_words,
        }
        if field_payload is not None:
            for key in ("unit", "scale", "data_type", "word_order", "address",
                        "word_offset", "word_count", "definition_source",
                        "firmware_applicability", "semantic_status",
                        "sign_status", "decoder_version", "access",
                        "capability_status", "exception_applied",
                        "interpretation", "semantic_qualification"):
                if key in field_payload:
                    result[key] = field_payload[key]
        return result
    return None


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


_RECORD_PARAMETER_IDS = (
    "remote_control_mask", "remote3_mask", "config_basic_mask",
    "config_battery_mask", "energy_storage_mode",
    "power_control_flags", "remote_on_off_control",
)

# (configuration key, decoded field id, accepted block parameter ids)
_FIELD_SPECS = (
    ("passive_timeout", "passive_timeout", ("passive_timeout_group",)),
    ("passive_timeout_action", "passive_timeout_action",
     ("passive_timeout_group",)),
    ("passive_manual_gdes", "passive_manual_gdes",
     ("passive_setpoints", "passive_scheduling_block")),
    ("passive_battery_min", "passive_battery_min",
     ("passive_setpoints", "passive_scheduling_block")),
    ("passive_battery_max", "passive_battery_max",
     ("passive_setpoints", "passive_scheduling_block")),
    ("export_limitation_mode", "export_limitation_mode",
     ("export_limitation_mode",)),
    ("export_power_limit", "export_power_limit", ("export_power_limit",)),
    ("active_export_limit", "active_export_limit", ("active_export_limit",)),
    ("active_import_limit", "active_import_limit", ("active_import_limit",)),
    ("reactive_power_setpoint", "reactive_power_setpoint",
     ("reactive_power_setpoint",)),
    ("power_factor_setpoint", "power_factor_setpoint",
     ("power_factor_setpoint",)),
    ("active_power_limit_speed", "active_power_limit_speed",
     ("active_power_limit_speed",)),
    ("reactive_power_response_time", "reactive_power_response_time",
     ("reactive_power_response_time",)),
    ("unbalanced_support", "unbalanced_support", ("unbalanced_support",)),
    ("parallel_control", "parallel_control", ("parallel_control",)),
    ("pcc_power_deviation", "pcc_power_deviation",
     ("pcc_power_group", "pcc_power_deviation")),
    ("pcc_input_power_control", "pcc_input_power_control",
     ("pcc_power_group", "pcc_input_power_control")),
    ("pcc_input_limit_power", "pcc_input_limit_power",
     ("pcc_power_group", "pcc_input_limit_power")),
    ("pcc_measurement_source_mode", "pcc_measurement_source_mode",
     ("pcc_measurement_source_mode",)),
    ("timed_control_enable", "timed_control_enable",
     ("timed_control_enable",)),
    ("peak_shaving_max_import_power", "peak_shaving_max_import_power",
     ("peak_shaving_max_import_power", "peak_shaving_discharge_threshold",
      "peak_shaving_parameters")),
    ("peak_shaving_max_export_power", "peak_shaving_max_export_power",
     ("peak_shaving_max_export_power", "peak_shaving_charge_threshold",
      "peak_shaving_parameters")),
    ("peak_shaving_threshold_1_w", "peak_shaving_max_import_power_w",
     ("peak_shaving_thresholds", "peak_shaving_max_import_power_w",
      "peak_shaving_parameters")),
    ("peak_shaving_threshold_2_w", "peak_shaving_max_export_power_w",
     ("peak_shaving_thresholds", "peak_shaving_max_export_power_w",
      "peak_shaving_parameters")),
    ("peak_shaving_grid_charge_enable", "peak_shaving_grid_charge_enable",
     ("peak_shaving_grid_charge_enable", "peak_shaving_parameters")),
    ("peak_shaving_backup_soc_limit", "peak_shaving_backup_soc_limit",
     ("peak_shaving_backup_soc_limit", "peak_shaving_parameters")),
    ("configured_battery_charge_limit", "battery_max_charge_current",
     ("battery_configured_limits",)),
    ("configured_battery_discharge_limit", "battery_max_discharge_current",
     ("battery_configured_limits",)),
    ("passive_allowed_feed_in", "passive_allowed_feed_in",
     ("passive_scheduling_block", "passive_allowed_feed_in")),
    ("passive_allowed_grid_import", "passive_allowed_grid_import",
     ("passive_scheduling_block", "passive_allowed_grid_import")),
)

_LATEST_PATH_ROW_SQL = """SELECT v.value_json,b.response_received_at,s.kind,
       b.start_address,s.snapshot_id,b.outcome,b.decode_outcome,
       b.raw_words_json,b.parameter_id,b.block_id
    FROM auxiliary_snapshots s
    JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
    JOIN auxiliary_values v ON v.block_id=b.block_id
    WHERE s.device_id=? AND b.parameter_id=?
      AND b.outcome='success' AND b.decode_outcome='success'
    ORDER BY b.response_received_at DESC, b.block_id DESC LIMIT 1"""


def _path_record(row) -> dict[str, Any] | None:
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    try:
        raw_words = (json.loads(row[7]) if row[7] is not None else None)
    except (TypeError, ValueError):
        raw_words = None
    return {
        "value": value, "observed_at": row[1], "kind": row[2],
        "raw_address": row[3], "snapshot_id": row[4],
        "outcome": row[5], "decode_outcome": row[6],
        "raw_words": raw_words,
    }


def _path_field_record(row, field_id: str) -> dict[str, Any] | None:
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return None
    field_payload = None
    selected = value
    if isinstance(value, dict) and isinstance(value.get("fields"), dict):
        field_payload = value["fields"].get(field_id)
        if not isinstance(field_payload, dict):
            return None
        selected = field_payload.get("value", field_payload.get("decoded_candidate"))
    elif row[8] != field_id:
        return None
    raw_words = None
    if field_payload is not None and field_payload.get("raw_words") is not None:
        raw_words = field_payload.get("raw_words")
    elif row[7] is not None:
        try:
            raw_words = json.loads(row[7])
        except (TypeError, ValueError):
            raw_words = None
    result = {
        "value": selected,
        "observed_at": row[1],
        "kind": row[2],
        "raw_address": row[3],
        "snapshot_id": row[4],
        "block": row[8],
        "raw_words": raw_words,
    }
    if field_payload is not None:
        for key in ("unit", "scale", "data_type", "word_order", "address",
                    "word_offset", "word_count", "definition_source",
                    "firmware_applicability", "semantic_status",
                    "sign_status", "decoder_version", "access",
                    "capability_status", "exception_applied",
                    "interpretation", "semantic_qualification"):
            if key in field_payload:
                result[key] = field_payload[key]
    return result


def _latest_path_field(latest_rows: dict, field_id: str,
                       block_names: tuple[str, ...]):
    names = (field_id,) + tuple(name for name in block_names
                                if name != field_id)
    rows = [latest_rows[name] for name in names if name in latest_rows]
    rows.sort(key=lambda row: (row[1] or "", row[9] if row[9] is not None else -1),
              reverse=True)
    for row in rows:
        result = _path_field_record(row, field_id)
        if result is not None:
            return result
    return None


def read_persisted_control_evidence(database: str | Path, device_id: str
                                    ) -> dict[str, Any]:
    path = Path(database)
    if not path.is_file():
        return {"capability_evidence": {}, "configuration_readback": {},
                "provenance": {"database_available": False}}
    parameter_ids = tuple(dict.fromkeys((
        *_RECORD_PARAMETER_IDS,
        *(name for _key, field_id, block_names in _FIELD_SPECS
          for name in (field_id, *block_names)),
    )))
    try:
        db = open_sqlite_readonly(path, timeout=10, busy_timeout_ms=10000)
    except ReadOnlySqliteUnavailable as exc:
        return {"capability_evidence": {}, "configuration_readback": {},
                "provenance": {
                    "database_available": False,
                    "read_only": True,
                    "unavailable_reason": exc.reason,
                    "error": str(exc),
                }}
    try:
        latest_rows = {}
        for parameter_id in parameter_ids:
            row = db.execute(_LATEST_PATH_ROW_SQL,
                             (device_id, parameter_id)).fetchone()
            if row is not None:
                latest_rows[parameter_id] = row
        records = {}
        for parameter_id in _RECORD_PARAMETER_IDS:
            row = latest_rows.get(parameter_id)
            if row is None:
                continue
            record = _path_record(row)
            if record is not None:
                records[parameter_id] = record
        fields = {}
        for key, field_id, block_names in _FIELD_SPECS:
            record = _latest_path_field(latest_rows, field_id, block_names)
            if record is None:
                try:
                    # Preserve historical fallback when the newest block does
                    # not carry this field (e.g. older layout).
                    record = _latest_field(db, device_id, field_id, block_names)
                except sqlite3.Error:
                    record = None
            fields[key] = record
        # Older candidate11/raw snapshots store only the four-word
        # peak_shaving_thresholds/_1130 block without decoded field dicts.
        if fields.get("peak_shaving_threshold_1_w") is None or \
                fields.get("peak_shaving_threshold_2_w") is None:
            try:
                raw_row = db.execute(
                    """SELECT b.raw_words_json, b.response_received_at, s.kind,
                              b.start_address, s.snapshot_id, b.parameter_id
                       FROM auxiliary_snapshots s
                       JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                       WHERE s.device_id=? AND b.parameter_id IN
                         ('peak_shaving_thresholds','peak_shaving_thresholds_1130')
                         AND b.outcome='success' AND b.raw_words_json IS NOT NULL
                       ORDER BY b.response_received_at DESC, b.block_id DESC LIMIT 1""",
                    (device_id,)).fetchone()
            except sqlite3.Error:
                raw_row = None
            if raw_row is not None:
                try:
                    raw_words = json.loads(raw_row[0])
                except (TypeError, ValueError):
                    raw_words = None
                if isinstance(raw_words, list) and len(raw_words) == 4 and \
                        all(isinstance(w, int) and not isinstance(w, bool) and
                            0 <= w <= 0xFFFF for w in raw_words):
                    for index, (key, field_id) in enumerate((
                            ("peak_shaving_threshold_1_w",
                             "peak_shaving_max_import_power_w"),
                            ("peak_shaving_threshold_2_w",
                             "peak_shaving_max_export_power_w"))):
                        pair = raw_words[index * 2:index * 2 + 2]
                        fields[key] = {
                            "value": (pair[0] << 16) | pair[1],
                            "observed_at": raw_row[1],
                            "kind": raw_row[2],
                            "raw_address": raw_row[3],
                            "snapshot_id": raw_row[4],
                            "block": raw_row[5],
                            "raw_words": pair,
                            "unit": "W",
                            "scale": 1,
                            "data_type": "U32",
                            "word_order": "high_first",
                            "semantic_status": "documented_unverified",
                            "sign_status": "unresolved",
                            "access": "R",
                            "parameter_id": field_id,
                        }
    except sqlite3.Error as exc:
        return {"capability_evidence": {}, "configuration_readback": {},
                "provenance": {"database_available": True,
                               "error": type(exc).__name__}}
    finally:
        db.close()
    capability = {
        "remote1_mask": _mask_value(records.get("remote_control_mask")),
        "remote3_mask": _mask_value(records.get("remote3_mask")),
        "config_basic_mask": _mask_value(records.get("config_basic_mask")),
        "config_battery_mask": _mask_value(records.get("config_battery_mask")),
        "provenance": {
            name: {key: record[key] for key in
                   ("observed_at", "kind", "raw_address", "snapshot_id",
                    "raw_words")}
            for name, record in records.items()
            if name in ("remote_control_mask", "remote3_mask",
                        "config_basic_mask", "config_battery_mask",
                        "energy_storage_mode", "power_control_flags",
                        "remote_on_off_control")
        },
        "note": ("Persisted read-only evidence only; missing masks remain "
                 "missing/unverified, not zero or supported"),
    }
    configuration: dict[str, Any] = {}
    for source, tool_key in (
            ("energy_management_mode", "energy_storage_mode"),
            ("power_control_flags", "power_control_flags"),
            ("remote_on_off", "remote_on_off_control")):
        record = records.get(tool_key)
        if record is None:
            continue
        value = _mask_value(record) if tool_key.endswith("_mask") else record.get("value")
        if isinstance(value, dict) and "fields" in value:
            fields_payload = value.get("fields") or {}
            field = fields_payload.get(tool_key) or (
                next(iter(fields_payload.values()))
                if len(fields_payload) == 1 else None)
            if isinstance(field, dict):
                value = field.get("value", field.get("decoded_candidate"))
        configuration[source] = {
            "value": value, "observed_at": record["observed_at"],
            "kind": record["kind"], "raw_address": record["raw_address"],
            "raw_words": record.get("raw_words"),
        }
    for name, record in fields.items():
        if record is None:
            continue
        configuration[name] = {
            "value": record["value"], "observed_at": record["observed_at"],
            "kind": record["kind"], "raw_address": record["raw_address"],
            "raw_words": record.get("raw_words"),
            "block": record.get("block"),
            "unit": record.get("unit"),
            "scale": record.get("scale"),
            "data_type": record.get("data_type"),
            "semantic_status": record.get("semantic_status"),
            "sign_status": record.get("sign_status"),
            "access": record.get("access"),
            "capability_status": record.get("capability_status"),
            "exception_applied": record.get("exception_applied"),
            "interpretation": record.get("interpretation"),
            "semantic_qualification": record.get("semantic_qualification"),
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
