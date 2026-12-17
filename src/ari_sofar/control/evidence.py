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
            ("remote_control_mask", "remote3_mask", "config_basic_mask",
             "config_battery_mask", "energy_storage_mode",
             "power_control_flags", "remote_on_off_control"))
    except sqlite3.Error as exc:
        return {"capability_evidence": {}, "configuration_readback": {},
                "provenance": {"database_available": True, "error": type(exc).__name__}}
    finally:
        db.close()
    # A separate read-only connection is intentionally avoided; run the field
    # queries on one short-lived connection.
    try:
        db = sqlite3.connect(uri, uri=True, timeout=10)
        db.execute("PRAGMA query_only=ON")
        fields = {
            "passive_timeout": _latest_field(
                db, device_id, "passive_timeout", ("passive_timeout_group",)),
            "passive_timeout_action": _latest_field(
                db, device_id, "passive_timeout_action",
                ("passive_timeout_group",)),
            "passive_manual_gdes": _latest_field(
                db, device_id, "passive_manual_gdes",
                ("passive_setpoints", "passive_scheduling_block")),
            "passive_battery_min": _latest_field(
                db, device_id, "passive_battery_min",
                ("passive_setpoints", "passive_scheduling_block")),
            "passive_battery_max": _latest_field(
                db, device_id, "passive_battery_max",
                ("passive_setpoints", "passive_scheduling_block")),
            "export_limitation_mode": _latest_field(
                db, device_id, "export_limitation_mode",
                ("export_limitation_mode",)),
            "export_power_limit": _latest_field(
                db, device_id, "export_power_limit", ("export_power_limit",)),
            "unbalanced_support": _latest_field(
                db, device_id, "unbalanced_support", ("unbalanced_support",)),
            "parallel_control": _latest_field(
                db, device_id, "parallel_control", ("parallel_control",)),
            "pcc_power_deviation": _latest_field(
                db, device_id, "pcc_power_deviation",
                ("pcc_power_group", "pcc_power_deviation")),
            "pcc_input_power_control": _latest_field(
                db, device_id, "pcc_input_power_control",
                ("pcc_power_group", "pcc_input_power_control")),
            "pcc_input_limit_power": _latest_field(
                db, device_id, "pcc_input_limit_power",
                ("pcc_power_group", "pcc_input_limit_power")),
            "pcc_measurement_source_mode": _latest_field(
                db, device_id, "pcc_measurement_source_mode",
                ("pcc_measurement_source_mode",)),
            "peak_shaving_max_import_power": _latest_field(
                db, device_id, "peak_shaving_max_import_power",
                ("peak_shaving_max_import_power",
                 "peak_shaving_discharge_threshold", "peak_shaving_parameters")),
            "peak_shaving_max_export_power": _latest_field(
                db, device_id, "peak_shaving_max_export_power",
                ("peak_shaving_max_export_power",
                 "peak_shaving_charge_threshold", "peak_shaving_parameters")),
            "peak_shaving_grid_charge_enable": _latest_field(
                db, device_id, "peak_shaving_grid_charge_enable",
                ("peak_shaving_grid_charge_enable", "peak_shaving_parameters")),
            "peak_shaving_backup_soc_limit": _latest_field(
                db, device_id, "peak_shaving_backup_soc_limit",
                ("peak_shaving_backup_soc_limit", "peak_shaving_parameters")),
            "configured_battery_charge_limit": _latest_field(
                db, device_id, "battery_max_charge_current",
                ("battery_configured_limits",)),
            "configured_battery_discharge_limit": _latest_field(
                db, device_id, "battery_max_discharge_current",
                ("battery_configured_limits",)),
        }
    except sqlite3.Error:
        fields = {}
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
    try:
        db = sqlite3.connect(uri, uri=True, timeout=10)
        db.execute("PRAGMA query_only=ON")
        extended = {
            "passive_allowed_feed_in": _latest_field(
                db, device_id, "passive_allowed_feed_in",
                ("passive_scheduling_block", "passive_allowed_feed_in")),
            "passive_allowed_grid_import": _latest_field(
                db, device_id, "passive_allowed_grid_import",
                ("passive_scheduling_block", "passive_allowed_grid_import")),
        }
    except sqlite3.Error:
        extended = {}
    finally:
        if 'db' in locals():
            db.close()
    for name, record in extended.items():
        if record is not None and name not in fields:
            fields[name] = record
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
