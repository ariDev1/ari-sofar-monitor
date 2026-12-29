"""Bounded read-only SQLite access. Each query opens an isolated RO connection.

Database retrieval lives here; pure electrical derivation, qualification and
PCC reconstruction live in :mod:`ari_sofar.derived` and stored-row
interpretation/bounded state retrieval in :mod:`ari_sofar.evidence`.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from ari_sofar.calculations import CALCULATION_VERSION, integrate_signed_energy
from ari_sofar.capability import (annotate_ac_measurements,
                                  annotate_load_measurements)
from ari_sofar.counters import COUNTER_FIELDS, interpret_counter_series
from ari_sofar.derived import (DIRECT_PCC_VOLTAGE_PATTERNS, derived,
                               is_calculated_channel,
                               operating_state_for_reference)
from ari_sofar.diagnostics import (BLOCK_INTERPRETATIONS, MASK_DEFINITIONS,
                                   PLAN_BY_NAME, interpret_battery_total_power,
                                   plan_for_version, supported_block_runs)
from ari_sofar.control.bms import derive_battery_power_limit
from ari_sofar.control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    bms_firmware_profile,
    interpret_bms_low_temperature_indication,
)
from ari_sofar.evidence import (
    MEASUREMENT_COLUMNS, _block, _measurement,
    _operating_state_at_or_before, calculation_inputs,
    operating_state_timeline)
from ari_sofar.storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
)


class _UnavailableSqliteCursor:
    """Cursor-shaped empty result for an unavailable read-only database."""

    rowcount = 0
    lastrowid = None

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def fetchmany(self, size=None):
        return []

    def __iter__(self):
        return iter(())


class _UnavailableSqliteConnection:
    """Empty read-only connection used when sidecars are missing.

    Public query methods keep their empty/unavailable response shape without
    crashing Viewer routes or creating SQLite sidecars.
    """

    def __init__(self, reason: str):
        self.unavailable_reason = reason

    def execute(self, *args, **kwargs):
        return _UnavailableSqliteCursor()

    def executemany(self, *args, **kwargs):
        return _UnavailableSqliteCursor()

    def close(self):
        return None


def _unavailable_extra(db) -> dict[str, Any]:
    reason = getattr(db, "unavailable_reason", None)
    if not reason:
        return {}
    return {"available": False, "unavailable_reason": reason}

def _calculated_selection(name: str):
    block_name = "pv" if name == "pv_interface_combined_power" else "ac"
    if name == "pv_interface_combined_power":
        phase = None
        source_names = ("pv1_power", "pv2_power")
    else:
        phase = name.rsplit("_", 1)[-1]
        if name.startswith("pcc_"):
            source_names = (f"ac_voltage_{phase}", f"pcc_current_{phase}",
                            f"pcc_active_power_{phase}")
        else:
            source_names = (f"ac_voltage_{phase}", f"inverter_current_{phase}",
                            f"inverter_active_power_{phase}")
    extras = ()
    if phase is not None:
        extras = tuple(pattern.format(phase=phase)
                       for pattern in DIRECT_PCC_VOLTAGE_PATTERNS) + (
            "inverter_operating_state",)
    return block_name, phase, tuple(dict.fromkeys(source_names + extras))


def _block_identity_map(db, block_ids):
    identifiers = sorted({int(item) for item in block_ids if item is not None})
    identities = {}
    for start in range(0, len(identifiers), 500):
        chunk = identifiers[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for row in db.execute(
                f"""SELECT block_id,catalogue_id,catalogue_version FROM blocks
                    WHERE block_id IN ({placeholders})""", chunk):
            identities[row[0]] = (row[1], row[2])
    return identities


def _source_matches_block_catalogue(item, identities):
    block_id = item.get("block_id")
    identity = identities.get(block_id)
    if block_id is None or identity is None:
        return False
    catalogue_id, catalogue_version = identity
    if not isinstance(catalogue_id, str) or not catalogue_id:
        return False
    if not isinstance(catalogue_version, str) or not catalogue_version:
        return False
    return (item.get("catalogue_id") == catalogue_id and
            item.get("catalogue_version") == catalogue_version)


def _compact_calculated_sample(sample, device_id, channel):
    derivation = sample.get("derivation") or {}
    sources = derivation.get("sources") or sample.get("sources") or []
    qualification_summary = [{
        "measurement_id": source.get("measurement_id"),
        "name": source.get("name"),
        "capability_status": source.get("capability_status"),
        "semantic_status": source.get("semantic_status"),
        "validation_status": source.get("validation_status"),
        "qualified": bool(source.get("qualified")),
        "qualification": source.get("source_qualification"),
    } for source in sources]
    qualified_sources = [
        item for item in (derivation.get("source_qualifications") or [])
        if item and (item.get("qualified") is True or item.get("qualification"))
    ]
    return {
        "device_id": sample["device_id"],
        "measurement_id": sample["measurement_id"],
        "series_id": sample["series_id"],
        "cycle_id": sample["cycle_id"],
        "block_id": sample["block_id"],
        "response_received_at": sample["response_received_at"],
        "value": sample["value"],
        "unit": sample["unit"],
        "calculated": sample["calculated"],
        "series_calculated": True,
        "estimated": sample["estimated"],
        "origin": sample["origin"],
        "estimate_status": sample.get("estimate_status"),
        "calculation_version": sample.get("calculation_version"),
        "quantity": derivation.get("quantity"),
        "formula": derivation.get("formula"),
        "assumption": derivation.get("assumption"),
        "location": derivation.get("location"),
        "source_location": derivation.get("source_location"),
        "calculation_eligibility": derivation.get("calculation_eligibility"),
        "source_qualified": bool(derivation.get("source_qualified")),
        "source_qualification_summary": qualification_summary,
        "qualified_sources": qualified_sources,
        "topology_applicability": derivation.get("topology_applicability"),
        "available": sample["value"] is not None,
        "catalogue_id": sample["catalogue_id"],
        "catalogue_version": sample["catalogue_version"],
        "block_catalogue_id": sample.get("block_catalogue_id"),
        "block_catalogue_version": sample.get("block_catalogue_version"),
        "evidence_ref": {
            "kind": "calculated_sample",
            "device_id": device_id,
            "measurement_id": sample["measurement_id"],
            "cycle_id": sample["cycle_id"],
            "block_id": sample["block_id"],
            "channel": channel,
            "full_endpoint": (
                f"/api/v1/devices/{device_id}/calculated-samples/"
                f"{sample['block_id']}?channel={channel}"),
            "derivation_available": True,
        },
        "detail_included": False,
        "response_contract": "calculated_series_compact_v1",
    }


def _reconstruct_calculated_blocks(db, device_id, name, selected):
    """Reconstruct selected blocks using their own stored catalogue evidence.

    Every source row must match the catalogue identity stored on its own
    response block; missing/mismatched metadata is withheld rather than
    reinterpreted with another catalogue version.
    """
    if not selected:
        return [], {"invalid_catalogue_metadata_sources": 0,
                    "catalogue_identities": []}
    block_name, _, source_names = _calculated_selection(name)
    selected_ids = [row["block_id"] for row in selected]
    cycle_ids = list({row["cycle_id"] for row in selected})
    cycle_placeholders = ",".join("?" for _ in cycle_ids)
    names_sql = ",".join("?" for _ in source_names)
    rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS}
        FROM measurements m INDEXED BY measurements_cycle
        JOIN cycles c ON c.cycle_id=m.cycle_id
        JOIN blocks b ON b.block_id=m.block_id
        WHERE m.device_id=? AND m.cycle_id IN ({cycle_placeholders})
        AND m.name IN ({names_sql})
        ORDER BY m.cycle_id,m.block_id,m.measurement_id""",
        (device_id, *cycle_ids, *source_names)).fetchall()
    raw_items = [_measurement(row) for row in rows]
    references = [row["completed_at"] or row["started_at"] or
                  row["response_received_at"] for row in selected]
    timeline = operating_state_timeline(
        db, device_id, min(references), max(references))
    all_block_ids = set(selected_ids)
    all_block_ids.update(item.get("block_id") for item in raw_items)
    all_block_ids.update(item.get("block_id") for _, item in timeline)
    identities = _block_identity_map(db, all_block_ids)
    invalid_source_count = 0
    valid_by_cycle = {}
    for item in raw_items:
        if not _source_matches_block_catalogue(item, identities):
            invalid_source_count += 1
            continue
        valid_by_cycle.setdefault(item["cycle_id"], []).append(item)
    valid_timeline = []
    for observed, item in timeline:
        if _source_matches_block_catalogue(item, identities):
            valid_timeline.append((observed, item))
        else:
            invalid_source_count += 1
    valid_items = [item for group in valid_by_cycle.values() for item in group]
    annotate_ac_measurements(db, valid_items)
    annotate_load_measurements(db, valid_items)
    samples = []
    for row in selected:
        block_id = row["block_id"]
        block_catalogue_id = row["catalogue_id"]
        block_catalogue_version = row["catalogue_version"]
        if not block_catalogue_id or not block_catalogue_version:
            continue
        cycle_rows = valid_by_cycle.get(row["cycle_id"], [])
        reference_time = row["completed_at"] or row["started_at"] or row["response_received_at"]
        measurements = [
            item for item in cycle_rows if item["block_id"] == block_id
        ]
        state = operating_state_for_reference(valid_timeline, reference_time)
        if state is not None and not any(
                item["measurement_id"] == state["measurement_id"]
                for item in measurements):
            measurements.append(state)
        calculation = derived(
            measurements, reference_time=reference_time).get(name)
        if not calculation or calculation.get("withheld"):
            continue
        try:
            source = next(item for item in measurements
                          if item["measurement_id"] ==
                          calculation["sources"][0]["measurement_id"])
        except (StopIteration, KeyError, IndexError):
            continue
        samples.append({
            "device_id": device_id,
            "measurement_id": source["measurement_id"],
            "series_id": name,
            "cycle_id": source["cycle_id"],
            "block_id": block_id,
            "response_received_at": row["response_received_at"],
            "value": calculation["value"],
            "unit": calculation["unit"],
            "calculated": calculation.get("calculated", True),
            "series_calculated": True,
            "estimated": bool(calculation.get("estimated")),
            "origin": calculation.get("origin", "calculated"),
            "estimate_status": calculation.get("estimate_status"),
            "calculation_version": (calculation.get("calculation_version") or
                                    CALCULATION_VERSION),
            "derivation": calculation,
            "sources": calculation["sources"],
            "catalogue_id": source["catalogue_id"],
            "catalogue_version": source["catalogue_version"],
            "block_catalogue_id": block_catalogue_id,
            "block_catalogue_version": block_catalogue_version,
            "catalogue_identity_basis": "stored_block_and_source_measurement",
        })
    samples.sort(key=lambda item: (item["response_received_at"],
                                   item["block_id"]))
    identities_response = sorted({
        (row["catalogue_id"], row["catalogue_version"]) for row in selected
        if row["catalogue_id"] and row["catalogue_version"]
    })
    meta = {
        "invalid_catalogue_metadata_sources": invalid_source_count,
        "catalogue_identities": [
            {"catalogue_id": catalogue_id,
             "catalogue_version": catalogue_version}
            for catalogue_id, catalogue_version in identities_response
        ],
    }
    return samples, meta


_COMPACT_SOURCE_FIELDS = (
    "measurement_id", "block_id", "cycle_id", "name", "raw_address", "value",
    "unit", "response_received_at", "sign_status", "capability_status",
    "semantic_status", "validation_status", "catalogue_id",
    "catalogue_version", "decoder_version", "source_qualification", "qualified",
)
_COMPACT_SOURCE_QUALIFICATION_FIELDS = (
    "name", "measurement_id", "qualified", "qualification",
)


def compact_latest_response(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Additive compact live projection; full evidence remains on /latest.

    Electrical values, units, qualification flags, source identities and
    calculation provenance fields needed by the live UI are retained. Repeated
    duplicate source-key spelling and block raw words are replaced by stable
    references/counts; full evidence remains available from the default full
    response, /raw, /cycles and exact sample endpoints.
    """
    compact = dict(snapshot)
    blocks = []
    for block in snapshot.get("blocks", []):
        item = dict(block)
        raw_words = item.pop("raw_words", None)
        item["raw_word_count"] = (len(raw_words)
                                  if isinstance(raw_words, list) else 0)
        blocks.append(item)
    compact["blocks"] = blocks
    derived_compact = {}
    for name, entry in (snapshot.get("derived") or {}).items():
        if not isinstance(entry, dict):
            derived_compact[name] = entry
            continue
        item = dict(entry)
        if isinstance(item.get("sources"), list):
            item["sources"] = [
                {key: source[key] for key in _COMPACT_SOURCE_FIELDS
                 if key in source}
                for source in item["sources"] if isinstance(source, dict)
            ]
        if isinstance(item.get("source_qualifications"), list):
            item["source_qualifications"] = [
                {key: qualification[key]
                 for key in _COMPACT_SOURCE_QUALIFICATION_FIELDS
                 if key in qualification}
                for qualification in item["source_qualifications"]
                if isinstance(qualification, dict)
            ]
        derived_compact[name] = item
    compact["derived"] = derived_compact
    compact["response_contract"] = "live_compact_v1"
    return compact


class EvidenceQueries:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.last_read_unavailable_reason: str | None = None

    @contextmanager
    def connect(self):
        try:
            db = open_sqlite_readonly(
                self.path, timeout=5, row_factory=sqlite3.Row,
                busy_timeout_ms=5000)
        except ReadOnlySqliteUnavailable as exc:
            self.last_read_unavailable_reason = exc.reason
            unavailable = _UnavailableSqliteConnection(exc.reason)
            try:
                yield unavailable
            finally:
                unavailable.close()
            return
        self.last_read_unavailable_reason = None
        try:
            yield db
        finally:
            db.close()

    def auxiliary_snapshots(self, device_id, limit=30):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                """SELECT * FROM auxiliary_snapshots WHERE device_id=?
                   ORDER BY started_at DESC,snapshot_id DESC LIMIT ?""",
                 (device_id, limit))]

    METADATA_VALUES = ("general_capability_mask", "modbus_protocol_version",
                       "system_info_capability_mask", "hardware_version",
                       "communication_chip_firmware", "dsp_master_firmware",
                       "dsp_slave_firmware", "internal_measurement_mask",
                       "inverter_rated_power", "bms_manufacturer", "bms_version",
                       "bms_cell_type", "bms_pack_layout", "bms_alarms",
                       "battery_cycle_count", "battery_power_total_raw",
                       "battery_capacity_total", "battery_soh_total",
                       "battery_charging_voltage", "battery_undervoltage_protection",
                       "battery_minimum_discharge_voltage",
                       "battery_max_charge_current", "battery_max_discharge_current",
                       "battery_configured_capacity_ah", "battery_rated_voltage",
                       "battery_config_cell_type", "battery_eps_buffer",
                       "battery_charge_total_lifetime",
                       "battery_discharge_total_lifetime", "bms_online_groups")

    def latest_metadata(self, device_id, configured_serial=""):
        """A last-successful summary; never return a serial or raw identifier.

        Each value keeps the snapshot it came from. This is a per-parameter
        last-known view; derived quantities that need one equipment state must
        use ``battery_capacity_evidence`` instead. Each parameter is looked up
        through the additive control-evidence index instead of sorting all
        historical metadata blocks.
        """
        permitted = self.METADATA_VALUES
        with self.connect() as db:
            attempt = db.execute("""SELECT snapshot_id,started_at,completed_at,discovery_status
                FROM auxiliary_snapshots WHERE device_id=? AND kind='device_metadata'
                ORDER BY started_at DESC LIMIT 1""", (device_id,)).fetchone()
            values = {}
            serial_observed = False
            serial_matches = None
            for name in (*permitted, "inverter_serial_14"):
                row = db.execute("""SELECT b.parameter_id,b.start_address,
                    b.response_received_at,b.raw_words_json,
                    v.value_json,v.unit,v.interpretation,v.semantic_status,
                    v.definition_source,v.decoder_version,
                    s.snapshot_id,s.completed_at,s.catalogue_id,s.catalogue_version
                    FROM auxiliary_blocks b
                    JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                    JOIN auxiliary_values v ON v.block_id=b.block_id
                    WHERE b.parameter_id=? AND b.outcome='success'
                      AND b.decode_outcome='success'
                      AND s.device_id=? AND s.kind='device_metadata'
                      AND s.discovery_status='completed'
                    ORDER BY b.response_received_at DESC,b.block_id DESC
                    LIMIT 1""", (name, device_id)).fetchone()
                if row is None:
                    continue
                if name == "inverter_serial_14":
                    serial_observed = True
                    if configured_serial and configured_serial not in (
                            "Not configured", "Not verified"):
                        serial_matches = (
                            json.loads(row["value_json"]) == configured_serial)
                    continue
                values[name] = self._metadata_value(row)
            raw_version = None
            if "bms_version" in values:
                version_entry = values["bms_version"]
                raw_version = (version_entry.get("raw_words")
                               if version_entry.get("raw_words") is not None
                               else version_entry.get("value"))
                profile = bms_firmware_profile(raw_version)
                version_entry["firmware_interpretation"] = profile
                version_entry["firmware"] = profile.get("firmware")
                version_entry["thresholds_default"] = profile.get("thresholds")
            if "bms_alarms" in values:
                alarm_entry = values["bms_alarms"]
                raw_words = alarm_entry.get("raw_words")
                if raw_words is None and isinstance(alarm_entry.get("value"), int):
                    combined = alarm_entry["value"] & 0xFFFFFFFF
                    raw_words = [(combined >> 16) & 0xFFFF, combined & 0xFFFF]
                interpretation = interpret_bms_low_temperature_indication(
                    raw_words, bms_version_raw=raw_version)
                alarm_entry["low_temperature_charging"] = interpretation
                alarm_entry["bms_firmware"] = interpretation["firmware"]
                alarm_entry["operator_message"] = \
                    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE
                alarm_entry["active_operator_message"] = \
                    interpretation["active_operator_message"]
            return {"values": values,
                    "last_attempt_at": (attempt["completed_at"] or attempt["started_at"]
                                        if attempt else None),
                    "attempt": dict(attempt) if attempt else None,
                    "serial_observed": serial_observed,
                    "serial_matches_config": serial_matches,
                    **_unavailable_extra(db)}

    @staticmethod
    def _metadata_value(row):
        value = json.loads(row["value_json"])
        interpretation = row["interpretation"]
        # Targeted research snapshots store multi-field/structured payloads while
        # retaining the documented parameter_id. Expose the matching decoded
        # candidate to legacy scalar readers without changing raw block words.
        if isinstance(value, dict) and isinstance(value.get("fields"), dict):
            keys = row.keys() if hasattr(row, "keys") else ()
            parameter_id = row["parameter_id"] if "parameter_id" in keys else None
            field = value["fields"].get(parameter_id)
            if field is None and len(value["fields"]) == 1:
                field = next(iter(value["fields"].values()))
            if isinstance(field, dict) and "decoded_candidate" in field:
                value = field["decoded_candidate"]
                interpretation = field.get("interpretation", interpretation)
        return {
            "value": value, "unit": row["unit"],
            "source": "device_reported_provisional",
            "interpretation": interpretation,
            "validation_status": row["semantic_status"],
            "observed_at": row["response_received_at"],
            "register": row["start_address"],
            "raw_words": (json.loads(row["raw_words_json"])
                          if row["raw_words_json"] is not None else None),
            "snapshot_id": row["snapshot_id"],
            "snapshot_completed_at": row["completed_at"],
            "definition_source": row["definition_source"],
            "decoder_version": row["decoder_version"],
            "catalogue_id": row["catalogue_id"],
            "catalogue_version": row["catalogue_version"],
        }

    METADATA_METHODS = {
        # Same-snapshot input groups; never combine equipment states.
        "module_profile": ("bms_manufacturer", "bms_pack_layout"),
        "configured": ("battery_configured_capacity_ah", "battery_rated_voltage"),
    }

    def battery_capacity_evidence(self, device_id):
        """Capacity inputs grouped by one completed discovery snapshot.

        The newest completed snapshot containing every input of a method wins;
        inputs are never assembled from different snapshots.
        """
        with self.connect() as db:
            attempt = db.execute("""SELECT snapshot_id,started_at,completed_at,discovery_status
                FROM auxiliary_snapshots WHERE device_id=? AND kind='device_metadata'
                ORDER BY started_at DESC LIMIT 1""", (device_id,)).fetchone()
            methods = {}
            for method, required in self.METADATA_METHODS.items():
                placeholders = ",".join("?" for _ in required)
                snapshot_row = db.execute(f"""SELECT s.snapshot_id,s.started_at,
                    s.completed_at,s.catalogue_id,s.catalogue_version
                    FROM auxiliary_snapshots s
                    WHERE s.device_id=? AND s.kind='device_metadata'
                      AND s.discovery_status='completed'
                      AND EXISTS (
                        SELECT 1 FROM auxiliary_blocks b
                        JOIN auxiliary_values v ON v.block_id=b.block_id
                        WHERE b.snapshot_id=s.snapshot_id
                          AND b.parameter_id IN ({placeholders})
                          AND b.outcome='success'
                          AND b.decode_outcome='success'
                        GROUP BY b.snapshot_id
                        HAVING COUNT(DISTINCT b.parameter_id)=?)
                    ORDER BY s.completed_at DESC,s.started_at DESC,
                             s.snapshot_id DESC LIMIT 1""",
                    (device_id, *required, len(required))).fetchone()
                if snapshot_row is None:
                    methods[method] = None
                    continue
                rows = db.execute(f"""SELECT b.parameter_id,b.start_address,
                    b.response_received_at,b.raw_words_json,
                    v.value_json,v.unit,v.interpretation,v.semantic_status,
                    v.definition_source,v.decoder_version,
                    s.snapshot_id,s.started_at,s.completed_at,s.catalogue_id,
                    s.catalogue_version
                    FROM auxiliary_snapshots s
                    JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                    JOIN auxiliary_values v ON v.block_id=b.block_id
                    WHERE b.snapshot_id=? AND b.outcome='success'
                      AND b.decode_outcome='success'
                      AND b.parameter_id IN ({placeholders})
                    ORDER BY b.response_received_at DESC,b.block_id DESC""",
                    (snapshot_row["snapshot_id"], *required)).fetchall()
                snapshot = {
                    "snapshot_id": snapshot_row["snapshot_id"],
                    "started_at": snapshot_row["started_at"],
                    "completed_at": snapshot_row["completed_at"],
                    "catalogue_id": snapshot_row["catalogue_id"],
                    "catalogue_version": snapshot_row["catalogue_version"],
                    "inputs": {}}
                for row in rows:
                    snapshot["inputs"].setdefault(
                        row["parameter_id"], self._metadata_value(row))
                if set(required) <= set(snapshot["inputs"]):
                    methods[method] = snapshot
                else:
                    methods[method] = None
            latest_completed = db.execute("""SELECT snapshot_id,completed_at
                FROM auxiliary_snapshots WHERE device_id=? AND kind='device_metadata'
                AND discovery_status='completed'
                ORDER BY completed_at DESC LIMIT 1""", (device_id,)).fetchone()
            return {"attempt": dict(attempt) if attempt else None,
                    "latest_completed_snapshot_id":
                        latest_completed["snapshot_id"] if latest_completed else None,
                    "latest_completed_at":
                        latest_completed["completed_at"] if latest_completed else None,
                    "methods": methods,
                    **_unavailable_extra(db)}

    PACK_VALUES = ("bms_served_pack", "bms_pack_remaining_ah",
                   "bms_pack_full_ah", "bms_pack_cycles")

    def battery_pack_evidence(self, device_id):
        """Served-pack observations from one snapshot; never mixes pack states."""
        placeholders = ",".join("?" for _ in self.PACK_VALUES)
        with self.connect() as db:
            snapshot = db.execute(f"""SELECT s.snapshot_id,s.started_at,s.completed_at,
                s.discovery_status,s.kind
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                WHERE s.device_id=? AND b.parameter_id='bms_served_pack'
                AND b.outcome='success'
                ORDER BY s.started_at DESC LIMIT 1""", (device_id,)).fetchone()
            if snapshot is None:
                return None
            rows = db.execute(f"""SELECT b.parameter_id,b.start_address,
                b.response_received_at,b.raw_words_json,
                v.value_json,v.unit,v.interpretation,v.semantic_status,v.definition_source,
                v.decoder_version,s.snapshot_id,s.completed_at,
                s.catalogue_id,s.catalogue_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE b.snapshot_id=? AND b.parameter_id IN ({placeholders})
                AND b.outcome='success' AND b.decode_outcome='success'
                ORDER BY b.block_id""", (snapshot["snapshot_id"],
                                         *self.PACK_VALUES)).fetchall()
            served, values = [], {}
            for row in rows:
                entry = self._metadata_value(row)
                if row["parameter_id"] == "bms_served_pack":
                    served.append(entry)
                else:
                    values[row["parameter_id"]] = entry
            if not served:
                return None
            raw = [entry["value"] for entry in served]
            return {"snapshot_id": snapshot["snapshot_id"],
                    "kind": snapshot["kind"],
                    "started_at": snapshot["started_at"],
                    "completed_at": snapshot["completed_at"],
                    "discovery_status": snapshot["discovery_status"],
                    "served_pack": {"raw": raw[0], "before": raw[0],
                                    "after": raw[-1],
                                    "identical": len(set(raw)) == 1},
                    "values": values,
                    **_unavailable_extra(db)}

    PCC_SOURCE_VALUES = ("pcc_measurement_source_mode", "ct_ratio")

    def pcc_source_evidence(self, device_id):
        """Latest stored PCC sample-mode/CT-ratio observation, any snapshot kind."""
        placeholders = ",".join("?" for _ in self.PCC_SOURCE_VALUES)
        with self.connect() as db:
            snapshot = db.execute(f"""SELECT s.snapshot_id,s.started_at,s.completed_at,
                s.discovery_status,s.kind
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                WHERE s.device_id=? AND b.parameter_id='pcc_measurement_source_mode'
                AND b.outcome='success'
                ORDER BY s.started_at DESC LIMIT 1""", (device_id,)).fetchone()
            if snapshot is None:
                return None
            rows = db.execute(f"""SELECT b.parameter_id,b.start_address,
                b.response_received_at,b.raw_words_json,
                v.value_json,v.unit,v.interpretation,v.semantic_status,
                v.definition_source,v.decoder_version,s.snapshot_id,s.completed_at,
                s.catalogue_id,s.catalogue_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE b.snapshot_id=? AND b.parameter_id IN ({placeholders})
                AND b.outcome='success' AND b.decode_outcome='success'
                ORDER BY b.block_id""", (snapshot["snapshot_id"],
                                         *self.PCC_SOURCE_VALUES)).fetchall()
            values = {row["parameter_id"]: self._metadata_value(row) for row in rows}
            return {"snapshot_id": snapshot["snapshot_id"],
                    "kind": snapshot["kind"],
                    "started_at": snapshot["started_at"],
                    "completed_at": snapshot["completed_at"],
                    "discovery_status": snapshot["discovery_status"],
                    "values": values,
                    **_unavailable_extra(db)}

    BMS_STATUS_PARAMETERS = ("bms_version", "bms_alarms", "bms_realtime",
                             "battery_current_limits",
                             "battery_configured_limits")

    def _latest_auxiliary_block(
            self, db, *, device_id, parameter_id, kind=None, plan_block=None,
            require_decoded=False, require_value=False):
        """Newest successful block matching reviewed diagnostic identity.

        Plan identity matching remains exact parameter id, bounded parent
        prefix/address range, or stored JSON ``plan_block_name``.  Each match
        is an indexed lookup (including the additive expression index on
        ``plan_block_name``) so unrelated historical values are not scanned on
        each diagnostic/device request.
        """
        filters = ["s.device_id=?"]
        filter_params = [device_id]
        if kind is not None:
            filters.append("s.kind=?")
            filter_params.append(kind)
        if require_decoded:
            filters.append("b.decode_outcome='success'")
        if require_value:
            filters.append("""EXISTS (SELECT 1 FROM auxiliary_values ev
                WHERE ev.block_id=b.block_id)""")
        filter_sql = " AND ".join(filters)
        branch_order = ("ORDER BY b.response_received_at DESC, "
                        "b.block_id DESC LIMIT 1")
        branches = []
        params = []

        branches.append(f"""SELECT * FROM (
            SELECT b.block_id AS block_id,
                   b.response_received_at AS response_received_at
            FROM auxiliary_blocks b CROSS JOIN auxiliary_snapshots s
            WHERE s.snapshot_id=b.snapshot_id AND b.parameter_id=?
              AND b.outcome='success' AND {filter_sql}
            {branch_order})""")
        params.extend([parameter_id, *filter_params])

        prefix = f"{parameter_id}_"
        prefix_upper = parameter_id + chr(ord("_") + 1)
        if plan_block is not None:
            branches.append(f"""SELECT * FROM (
                SELECT b.block_id AS block_id,
                       b.response_received_at AS response_received_at
                FROM auxiliary_blocks b CROSS JOIN auxiliary_snapshots s
                WHERE s.snapshot_id=b.snapshot_id
                  AND b.parameter_id>=? AND b.parameter_id<?
                  AND b.outcome='success'
                  AND b.start_address>=?
                  AND b.start_address+b.register_count<=?
                  AND {filter_sql}
                {branch_order})""")
            params.extend([prefix, prefix_upper, plan_block.address,
                           plan_block.address + plan_block.count,
                           *filter_params])
        else:
            branches.append(f"""SELECT * FROM (
                SELECT b.block_id AS block_id,
                       b.response_received_at AS response_received_at
                FROM auxiliary_blocks b CROSS JOIN auxiliary_snapshots s
                WHERE s.snapshot_id=b.snapshot_id
                  AND b.parameter_id>=? AND b.parameter_id<?
                  AND b.outcome='success' AND {filter_sql}
                {branch_order})""")
            params.extend([prefix, prefix_upper, *filter_params])

        candidate = db.execute(
            "SELECT block_id,response_received_at FROM ("
            + " UNION ALL ".join(branches) +
            ") ORDER BY response_received_at DESC,block_id DESC LIMIT 1",
            params).fetchone()
        if candidate is None:
            # Compatibility fallback for rows whose stored plan_block_name is
            # present but whose parameter id is not the reviewed block name or
            # bounded parent prefix. Current diagnostic blocks always match the
            # structural branches above; only legacy/custom rows need this.
            candidate = db.execute(f"""SELECT b.block_id AS block_id,
                        b.response_received_at AS response_received_at
                FROM auxiliary_values v CROSS JOIN auxiliary_blocks b
                CROSS JOIN auxiliary_snapshots s
                WHERE s.snapshot_id=b.snapshot_id AND b.block_id=v.block_id
                  AND json_extract(v.value_json,'$.plan_block_name')=?
                  AND b.outcome='success' AND {filter_sql}
                ORDER BY b.response_received_at DESC,b.block_id DESC LIMIT 1""",
                [parameter_id, *filter_params]).fetchone()
        if candidate is None:
            return None
        value_join = ("JOIN" if require_value else "LEFT JOIN")
        return db.execute(
            f"""SELECT b.*,v.value_json,v.unit AS value_unit,
                   v.semantic_status,
                   v.decoder_version AS value_decoder_version,
                   s.snapshot_id AS origin_snapshot,
                   s.started_at AS snapshot_started_at,
                   s.completed_at AS snapshot_completed_at,
                   s.discovery_status AS snapshot_status
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                {value_join} auxiliary_values v ON v.block_id=b.block_id
                WHERE b.block_id=?""",
            (candidate["block_id"],)).fetchone()

    def bms_status_evidence(self, device_id):
        """Operator-facing BMS temperature-flag and dynamic-limit evidence.

        Read-only composition of already persisted metadata/diagnostic/
        measurement evidence. Raw words and values are preserved; firmware
        thresholds are labelled as defaults only and equivalent power is a
        derived display candidate, never a BMS permission.
        """
        metadata = self.latest_metadata(device_id)
        metadata_values = metadata.get("values") or {}

        def latest_aux(db, parameter_id):
            row = self._latest_auxiliary_block(
                db, device_id=device_id, parameter_id=parameter_id,
                require_decoded=True, require_value=True)
            if row is None:
                return None
            try:
                value = json.loads(row["value_json"])
            except (TypeError, ValueError):
                value = None
            try:
                raw_words = (json.loads(row["raw_words_json"])
                             if row["raw_words_json"] is not None else None)
            except (TypeError, ValueError):
                raw_words = None
            field = None
            if isinstance(value, Mapping) and isinstance(value.get("fields"), Mapping):
                fields = value["fields"]
                field = fields.get(parameter_id)
                if field is None and len(fields) == 1:
                    field = next(iter(fields.values()))
                if not isinstance(field, Mapping):
                    field = None
            plan_block_name = (
                value.get("plan_block_name")
                if isinstance(value, Mapping) else None)
            return {
                "parameter_id": parameter_id,
                "plan_block_name": (
                    plan_block_name if isinstance(plan_block_name, str)
                    and plan_block_name else parameter_id),
                "sub_block_parameter_id": row["parameter_id"],
                "address": row["start_address"],
                "observed_at": row["response_received_at"],
                "snapshot_id": row["snapshot_id"],
                "raw_words": raw_words,
                "value": value,
                "field": field,
            }

        with self.connect() as db:
            entries = {name: latest_aux(db, name)
                       for name in self.BMS_STATUS_PARAMETERS}
            battery_voltage = self._latest_measurement(
                db, device_id, "battery1_voltage")
            battery_temperature = self._latest_measurement(
                db, device_id, "battery1_temperature")

        # Raw BMS version (0x900B). Prefer the latest auxiliary capture, then
        # the metadata discovery value; raw evidence is never rewritten.
        version_entry = entries.get("bms_version")
        raw_version = None
        if version_entry is not None:
            field = version_entry.get("field")
            raw_version = (field.get("raw_words") if isinstance(field, Mapping)
                           else None)
            if raw_version is None:
                raw_version = version_entry.get("raw_words")
            if raw_version is None:
                raw_version = (field.get("value") if isinstance(field, Mapping)
                               else version_entry.get("value"))
        if raw_version is None and metadata_values.get("bms_version") is not None:
            meta_version = metadata_values["bms_version"]
            raw_version = (meta_version.get("raw_words")
                           if meta_version.get("raw_words") is not None
                           else meta_version.get("value"))

        # Raw BMS alarm words (0x9016/2); derive words from combined U32 only
        # for interpretation, preserving original stored evidence.
        alarm_entry = entries.get("bms_alarms")
        raw_alarm_words = None
        alarm_value = None
        alarm_observed_at = None
        if alarm_entry is not None:
            field = alarm_entry.get("field")
            alarm_observed_at = alarm_entry.get("observed_at")
            if isinstance(field, Mapping):
                raw_alarm_words = field.get("raw_words")
                alarm_value = field.get("value")
            if raw_alarm_words is None:
                raw_alarm_words = alarm_entry.get("raw_words")
            if alarm_value is None:
                value = alarm_entry.get("value")
                if isinstance(value, int) and not isinstance(value, bool):
                    alarm_value = value
        if alarm_entry is None and metadata_values.get("bms_alarms") is not None:
            meta_alarm = metadata_values["bms_alarms"]
            alarm_observed_at = meta_alarm.get("observed_at")
            raw_alarm_words = meta_alarm.get("raw_words")
            value = meta_alarm.get("value")
            if isinstance(value, int) and not isinstance(value, bool):
                alarm_value = value
        if raw_alarm_words is None and isinstance(alarm_value, int):
            raw_alarm_words = [(alarm_value >> 16) & 0xFFFF,
                               alarm_value & 0xFFFF]
        if alarm_value is None and isinstance(raw_alarm_words, (list, tuple)):
            combined = 0
            for word in raw_alarm_words:
                if isinstance(word, int):
                    combined = (combined << 16) | (word & 0xFFFF)
            alarm_value = combined

        battery_temp_c = battery_temperature.get("value") \
            if isinstance(battery_temperature, Mapping) else None
        battery_voltage_v = battery_voltage.get("value") \
            if isinstance(battery_voltage, Mapping) else None
        battery_voltage_at = battery_voltage.get("response_received_at") \
            if isinstance(battery_voltage, Mapping) else None
        battery_temp_at = battery_temperature.get("response_received_at") \
            if isinstance(battery_temperature, Mapping) else None

        bms_realtime_entry = entries.get("bms_realtime")
        bms_cell_temp = None
        if bms_realtime_entry is not None:
            field = bms_realtime_entry.get("field")
            if not isinstance(field, Mapping):
                value = bms_realtime_entry.get("value")
                fields = value.get("fields") if isinstance(value, Mapping) else {}
                field = fields.get("bms_cell_average_temperature") \
                    if isinstance(fields, Mapping) else None
            if isinstance(field, Mapping):
                bms_cell_temp = {
                    "value": field.get("value"),
                    "raw_words": field.get("raw_words"),
                    "scale_status": (
                        "unresolved_firmware_dependent_diagnostic_scale"),
                    "observed_at": bms_realtime_entry.get("observed_at"),
                }

        limits_entry = entries.get("battery_current_limits")
        charge_limit = None
        discharge_limit = None
        charge_raw_words = None
        discharge_raw_words = None
        limits_observed_at = None
        if limits_entry is not None:
            limits_observed_at = limits_entry.get("observed_at")
            fields = {}
            value = limits_entry.get("value")
            if isinstance(value, Mapping) and isinstance(value.get("fields"), Mapping):
                fields = value["fields"]
            charge_field = fields.get("battery_charge_current_limit")
            discharge_field = fields.get("battery_discharge_current_limit")
            if isinstance(charge_field, Mapping):
                charge_limit = charge_field.get("value")
                charge_raw_words = charge_field.get("raw_words")
            if isinstance(discharge_field, Mapping):
                discharge_limit = discharge_field.get("value")
                discharge_raw_words = discharge_field.get("raw_words")
            raw_words = limits_entry.get("raw_words")
            if isinstance(raw_words, (list, tuple)) and len(raw_words) >= 2:
                if charge_raw_words is None:
                    charge_raw_words = [raw_words[0]]
                if discharge_raw_words is None:
                    discharge_raw_words = [raw_words[1]]
                if charge_limit is None and isinstance(raw_words[0], int):
                    charge_limit = round(raw_words[0] * 0.01, 10)
                if discharge_limit is None and isinstance(raw_words[1], int):
                    discharge_limit = round(raw_words[1] * 0.01, 10)

        interpretation = interpret_bms_low_temperature_indication(
            raw_alarm_words, alarm_u32=alarm_value,
            bms_version_raw=raw_version,
            battery_temperature_c=battery_temp_c)

        def power_candidate(limit_a):
            if limit_a is None:
                return None
            return derive_battery_power_limit(
                limit_a, battery_voltage_v,
                current_observed_at=limits_observed_at,
                voltage_observed_at=battery_voltage_at,
                semantics_verified=False,
                voltage_boundary_verified=False,
                units_verified=False,
                current_provenance={
                    "source": "diagnostic_0x0644_current_limit",
                    "raw_words": charge_raw_words if limit_a is charge_limit
                    else discharge_raw_words,
                    "dynamic_bms_authority": "unverified",
                },
                voltage_provenance={
                    "source": "measured_inverter_battery_interface_voltage",
                    "measurement": "battery1_voltage",
                    "observed_at": battery_voltage_at,
                })

        configured = {}
        for key, label in (
                ("battery_max_charge_current", "configured_charge_limit_a"),
                ("battery_max_discharge_current", "configured_discharge_limit_a")):
            entry = metadata_values.get(key)
            if isinstance(entry, Mapping):
                configured[label] = {
                    "value_a": entry.get("value"),
                    "observed_at": entry.get("observed_at"),
                    "source": "inverter_held_configuration",
                    "note": ("Configured inverter limit; distinct from dynamic "
                             "BMS/current-limit readback and never substituted"),
                }
        configured_entry = entries.get("battery_configured_limits")
        if configured_entry is not None:
            configured_fields = {}
            value = configured_entry.get("value")
            if isinstance(value, Mapping) and isinstance(value.get("fields"), Mapping):
                configured_fields = value["fields"]
            for field_id, label in (
                    ("battery_max_charge_current", "configured_charge_limit_a"),
                    ("battery_max_discharge_current", "configured_discharge_limit_a")):
                if label in configured:
                    continue
                field = configured_fields.get(field_id)
                if isinstance(field, Mapping):
                    configured[label] = {
                        "value_a": field.get("value"),
                        "observed_at": configured_entry.get("observed_at"),
                        "source": "inverter_held_configuration",
                        "note": ("Configured inverter limit; distinct from "
                                 "dynamic BMS/current-limit readback and never "
                                 "substituted"),
                    }
        return {
            "contract": "bms_status_evidence_v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "firmware": interpretation["firmware"],
            "raw_version_code": interpretation["bms_version_raw"],
            "bms_version": metadata_values.get("bms_version"),
            "raw_alarm_words": raw_alarm_words,
            "alarm_value": alarm_value,
            "alarm_observed_at": alarm_observed_at,
            "low_temperature_charging": interpretation,
            "operator_message": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
            "active_operator_message": interpretation["active_operator_message"],
            "temperature": {
                "battery_temperature_c": battery_temp_c,
                "battery_temperature_observed_at": battery_temp_at,
                "bms_cell_average_temperature": bms_cell_temp,
            },
            "dynamic_current_limits": {
                "charge_limit_a": charge_limit,
                "discharge_limit_a": discharge_limit,
                "charge_raw_words": charge_raw_words,
                "discharge_raw_words": discharge_raw_words,
                "observed_at": limits_observed_at,
                "source_register": "0x0644/0x0645",
                "semantic_status": "documented_unverified",
                "dynamic_bms_authority": "unverified_not_a_permission",
                "note": ("Reported charge/discharge current limits; preserved "
                         "separately from configured limits, measured current/"
                         "power and BMS charging permission"),
            },
            "configured_limits_context": configured,
            "equivalent_power": {
                "battery_voltage_v": battery_voltage_v,
                "battery_voltage_observed_at": battery_voltage_at,
                "charge": power_candidate(charge_limit),
                "discharge": power_candidate(discharge_limit),
                "formula": "P_raw = U_battery * I_limit; conservative candidate = 0.9 * P_raw",
                "note": ("Equivalent display candidate using measured battery "
                         "voltage; not a BMS permission, manufacturer-validated "
                         "limit, or control-usable value"),
            },
            "safety": interpretation["safety"],
            "sources_available": {
                key: entry is not None for key, entry in entries.items()
            },
        }

    DIAGNOSTIC_FAILURE_OUTCOMES = ("communication_error", "connection_error",
                                   "transport_error", "modbus_exception",
                                   "decode_error", "storage_error")

    @staticmethod
    def _diagnostic_block_entry(block):
        entry = dict(block)
        entry["raw_words"] = (json.loads(entry.pop("raw_words_json"))
                              if entry["raw_words_json"] is not None else None)
        entry["value"] = (json.loads(entry.pop("value_json"))
                          if entry["value_json"] is not None else None)
        if isinstance(entry["value"], int) and abs(entry["value"]) > 2**53 - 1:
            entry["value"] = str(entry["value"])
        if isinstance(entry["value"], Mapping):
            plan_block_name = entry["value"].get("plan_block_name")
            if isinstance(plan_block_name, str) and plan_block_name:
                entry.setdefault("plan_block_name", plan_block_name)
            sub_block_name = entry["value"].get("sub_block_name")
            if isinstance(sub_block_name, str) and sub_block_name:
                entry.setdefault("sub_block_name", sub_block_name)
            for key in ("plan_block_address", "plan_block_count",
                        "sub_block_address", "sub_block_count"):
                if entry["value"].get(key) is not None:
                    entry.setdefault(key, entry["value"].get(key))
        interpretations = {}
        for field, interpreter in BLOCK_INTERPRETATIONS.get(entry["parameter_id"], ()):
            candidate = interpreter(entry.get("raw_words"))
            if candidate is not None:
                interpretations[field] = candidate
        if interpretations:
            entry["interpretations"] = interpretations
        return entry

    @staticmethod
    def _plan_coverage(plan, evidence_blocks, masks):
        """Reviewed/supported/acquired word coverage for one plan.

        Coverage never treats a word that the capability mask declares
        unsupported as acquired, and never treats an unread word as a measured
        zero.  ``masks`` maps mask address to the latest successful mask words.
        """
        reviewed, supported = set(), set()
        blocks = []
        capability_known = True
        for block in plan.blocks:
            mask_words = masks.get(block.mask_address)
            runs = supported_block_runs(block, mask_words) if mask_words else ()
            if mask_words is None:
                capability_known = False
            block_supported = {address + offset for address, count in runs
                               for offset in range(count)}
            block_reviewed = set(range(block.address, block.address + block.count))
            reviewed |= block_reviewed
            supported |= block_supported
            blocks.append({"name": block.name, "address": block.address,
                           "count": block.count,
                           "supported_count": len(block_supported),
                           "unsupported_count": block.count - len(block_supported),
                           "supported_ranges": [[address, count] for address, count in runs],
                           "capacity_known": mask_words is not None})
        mask_names = {definition for definition in MASK_DEFINITIONS.values()}
        acquired = set()
        for block in evidence_blocks:
            if block["outcome"] != "success" or block["parameter_id"] in mask_names:
                continue
            acquired |= set(range(block["start_address"],
                                  block["start_address"] + block["register_count"]))
        acquired &= reviewed
        acquired_supported = acquired & supported
        for entry in blocks:
            entry["acquired_count"] = len(
                acquired_supported & set(range(entry["address"],
                                               entry["address"] + entry["count"])))
            if not entry["capacity_known"]:
                entry["state"] = "capability_unknown"
            elif entry["supported_count"] == 0:
                entry["state"] = "unsupported_by_mask"
            elif entry["acquired_count"] >= entry["supported_count"]:
                entry["state"] = "acquired"
            elif entry["acquired_count"]:
                entry["state"] = "partial"
            else:
                entry["state"] = "unread"
        if not capability_known:
            state = "capability_unknown"
        elif not evidence_blocks:
            state = "not_observed"
        elif len(acquired_supported) == len(supported) and supported:
            state = "complete"
        elif acquired_supported:
            state = "partial"
        elif supported:
            state = "unread"
        else:
            state = "unsupported_by_mask"
        return {
            "state": state,
            "capability_known": capability_known,
            "reviewed_words": len(reviewed),
            "supported_words": len(supported),
            "acquired_words": len(acquired_supported),
            "unsupported_words": len(reviewed - supported),
            "unread_words": len(supported - acquired_supported),
            "missing_words": len(reviewed - acquired_supported),
            "blocks": blocks,
        }

    def extended_diagnostics(self, device_id):
        """Per-plan integrity: attempts, evidence, coverage and fresh success.

        A newly created snapshot or a failed attempt never erases the last
        completed observation.  ``snapshot``/``blocks`` remain the evidence
        basis used by the viewer and are always the newest *terminal* snapshot;
        the newest attempt (which may still be in progress) is reported
        separately in ``latest_attempt``.
        """
        now = datetime.now(timezone.utc)
        with self.connect() as db:
            kinds = [row["kind"] for row in db.execute(
                """SELECT DISTINCT kind FROM auxiliary_snapshots
                   WHERE device_id=? AND kind LIKE 'diagnostics_%'""",
                (device_id,))]
            latest, evidence = {}, {}
            for kind in kinds:
                attempt_row = db.execute(
                    """SELECT * FROM auxiliary_snapshots
                       WHERE device_id=? AND kind=?
                       ORDER BY started_at DESC,snapshot_id DESC LIMIT 1""",
                    (device_id, kind)).fetchone()
                if attempt_row is None:
                    continue
                plan_name = kind.removeprefix("diagnostics_")
                latest[plan_name] = dict(attempt_row)
                basis_row = db.execute(
                    """SELECT * FROM auxiliary_snapshots
                       WHERE device_id=? AND kind=? AND completed_at IS NOT NULL
                       ORDER BY started_at DESC,snapshot_id DESC LIMIT 1""",
                    (device_id, kind)).fetchone()
                if basis_row is not None:
                    evidence[plan_name] = dict(basis_row)
            plan_names = sorted(
                latest,
                key=lambda name: (
                    latest[name].get("started_at") or "",
                    latest[name].get("snapshot_id") or ""),
                reverse=True)
            plans = {}
            for plan_name in plan_names:
                attempt = latest[plan_name]
                basis = evidence.get(plan_name)
                plan_catalogue_version = (basis["catalogue_version"]
                                          if basis is not None else
                                          attempt.get("catalogue_version"))
                plan = plan_for_version(plan_catalogue_version, plan_name)
                blocks = []
                if basis is not None:
                    for block in db.execute("""SELECT b.*,v.value_json,v.unit AS value_unit,
                        v.interpretation,v.semantic_status,v.definition_source,
                        v.decoder_version AS value_decoder_version
                        FROM auxiliary_blocks b
                        LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                        WHERE b.snapshot_id=? ORDER BY b.block_id""",
                        (basis["snapshot_id"],)):
                        blocks.append(self._diagnostic_block_entry(block))
                kind = f"diagnostics_{plan_name}"
                success = db.execute("""SELECT MAX(b.response_received_at)
                    FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                    ON s.snapshot_id=b.snapshot_id
                    WHERE s.device_id=? AND s.kind=? AND b.outcome='success'""",
                    (device_id, kind)).fetchone()
                failure = db.execute("""SELECT b.parameter_id,b.outcome,b.error,
                    b.request_started_at,b.response_received_at,s.snapshot_id
                    FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                    ON s.snapshot_id=b.snapshot_id
                    WHERE s.device_id=? AND s.kind=? AND (
                      b.outcome IN (%s) OR b.decode_outcome='error')
                    ORDER BY b.response_received_at DESC,b.block_id DESC LIMIT 1"""
                    % ",".join("?" for _ in self.DIAGNOSTIC_FAILURE_OUTCOMES),
                    (device_id, kind, *self.DIAGNOSTIC_FAILURE_OUTCOMES)).fetchone()
                last_successes = {}
                # One row per parameter: the newest successful observation.
                # Parameter names come from the reviewed plan so each lookup
                # uses the indexed parameter/outcome/time order instead of
                # sorting all historical diagnostic blocks of this plan.
                parameter_names = sorted(
                    [block.name for block in plan.blocks] if plan is not None
                    else [row["parameter_id"] for row in db.execute(
                        """SELECT DISTINCT b.parameter_id FROM auxiliary_blocks b
                           JOIN auxiliary_snapshots s
                             ON s.snapshot_id=b.snapshot_id
                           WHERE s.device_id=? AND s.kind=?
                             AND b.outcome='success'""",
                        (device_id, kind))])
                plan_blocks = ({item.name: item for item in plan.blocks}
                               if plan is not None else {})
                for parameter_id in parameter_names:
                    block = self._latest_auxiliary_block(
                        db, device_id=device_id, parameter_id=parameter_id,
                        kind=kind, plan_block=plan_blocks.get(parameter_id))
                    if block is not None:
                        entry = self._diagnostic_block_entry(block)
                        entry.setdefault("plan_block_name", parameter_id)
                        last_successes[parameter_id] = entry
                masks, mask_observed = {}, None
                for address, name in MASK_DEFINITIONS.items():
                    row = db.execute("""SELECT b.raw_words_json,b.response_received_at
                        FROM auxiliary_blocks b JOIN auxiliary_snapshots s
                        ON s.snapshot_id=b.snapshot_id
                        WHERE s.device_id=? AND b.parameter_id=? AND b.outcome='success'
                        ORDER BY b.response_received_at DESC,b.block_id DESC LIMIT 1""",
                        (device_id, name)).fetchone()
                    if row is not None and row["raw_words_json"] is not None:
                        try:
                            words = tuple(json.loads(row["raw_words_json"]))
                        except (TypeError, ValueError):
                            words = ()
                        if len(words) == 4:
                            masks[address] = words
                            if (mask_observed is None or
                                    row["response_received_at"] > mask_observed):
                                mask_observed = row["response_received_at"]
                interval = plan.interval_s if plan else None
                reference = None
                if basis is not None:
                    reference = basis["completed_at"] or basis["started_at"]
                age = None
                if reference:
                    try:
                        age = max(0.0, (now - datetime.fromisoformat(reference)).total_seconds())
                    except ValueError:
                        age = None
                attempt_in_progress = attempt["completed_at"] is None
                coverage = (self._plan_coverage(plan, blocks, masks)
                            if plan is not None else {
                                "state": "unknown_plan", "capability_known": False,
                                "reviewed_words": 0, "supported_words": 0,
                                "acquired_words": 0, "unsupported_words": 0,
                                "unread_words": 0, "missing_words": 0, "blocks": []})
                coverage["mask_observed_at"] = mask_observed
                plans[plan_name] = {
                    # Backward-compatible evidence basis (newest terminal snapshot).
                    "snapshot": basis,
                    "blocks": blocks,
                    "description": plan.description if plan else None,
                    "interval_s": interval,
                    "age_seconds": age,
                    "stale": (age is not None and interval is not None and age > 2 * interval),
                    "overdue": (age is not None and interval is not None and age > interval),
                    "evidence_status": basis["discovery_status"] if basis else None,
                    "latest_attempt": {
                        "snapshot_id": attempt["snapshot_id"],
                        "started_at": attempt["started_at"],
                        "completed_at": attempt["completed_at"],
                        "status": attempt["discovery_status"],
                        "in_progress": attempt_in_progress,
                        "blocks_recorded": (
                            (db.execute(
                                "SELECT COUNT(*) FROM auxiliary_blocks WHERE snapshot_id=?",
                                (attempt["snapshot_id"],)).fetchone() or (0,))[0]),
                    },
                    "in_progress": attempt_in_progress,
                    "last_success_at": success[0] if success else None,
                    "last_failure": dict(failure) if failure is not None else None,
                    "latest_field_observations": last_successes,
                    "coverage": coverage,
                }
            metadata = self.latest_metadata(device_id)
            raw = metadata.get("values", {}).get("battery_power_total_raw")
            battery_total_power = None
            if raw:
                candidate = interpret_battery_total_power(raw.get("raw_words"))
                if candidate:
                    battery_total_power = {
                        **candidate,
                        "observed_at": raw.get("observed_at"),
                        "snapshot_id": raw.get("snapshot_id"),
                        "catalogue_id": raw.get("catalogue_id"),
                        "catalogue_version": raw.get("catalogue_version"),
                    }
            bms_status = self.bms_status_evidence(device_id)
            return {"plans": plans,
                    "battery_total_power_candidate": battery_total_power,
                    "bms_status": bms_status}

    def diagnostic_history(self, device_id, kind, field, start, end, limit=2000):
        """Stored diagnostic observations of one decoded field.

        Only successful, decoded blocks are returned. Points keep their exact
        block timestamp, raw words, field address/scale/unit, snapshot identity,
        snapshot status, catalogue and decoder; nothing is synthesized for a
        missing interval.
        """
        with self.connect() as db:
            rows = db.execute("""SELECT b.block_id,b.parameter_id,b.start_address,
                b.register_count,b.latency_ms,b.raw_words_json,
                b.request_started_at,b.response_received_at,
                v.value_json,v.semantic_status AS block_semantic_status,
                s.snapshot_id,s.started_at,s.completed_at,s.discovery_status,
                s.catalogue_id,s.catalogue_version,s.decoder_version
                FROM auxiliary_blocks b
                JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
                JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id=? AND s.kind=?
                  AND b.response_received_at>=? AND b.response_received_at<=?
                  AND b.outcome='success' AND b.decode_outcome='success'
                  AND json_extract(v.value_json, ?) IS NOT NULL
                ORDER BY b.response_received_at,b.block_id LIMIT ?""",
                (device_id, kind, start, end,
                 f'$.fields.{field}.value', limit + 1)).fetchall()
            points = []
            for row in rows[:limit]:
                try:
                    document = json.loads(row["value_json"]) if row["value_json"] else {}
                except (TypeError, ValueError):
                    document = {}
                if not isinstance(document, dict):
                    document = {}
                entry = (document.get("fields") or {}).get(field)
                if not isinstance(entry, dict) or entry.get("value") is None:
                    continue
                points.append({
                    "observed_at": row["response_received_at"],
                    "value": entry.get("value"),
                    "unit": entry.get("unit"),
                    "raw_words": entry.get("raw_words"),
                    "address": entry.get("address"),
                    "scale": entry.get("scale"),
                    "data_type": entry.get("data_type"),
                    "semantic_status": entry.get("semantic_status") or
                        row["block_semantic_status"],
                    "block": row["parameter_id"],
                    "block_address": row["start_address"],
                    "block_count": row["register_count"],
                    "plan_block_name": (
                        document.get("plan_block_name")
                        if isinstance(document.get("plan_block_name"), str)
                        and document.get("plan_block_name")
                        else row["parameter_id"]),
                    "plan_block_address": document.get(
                        "plan_block_address", row["start_address"]),
                    "plan_block_count": document.get(
                        "plan_block_count", row["register_count"]),
                    "sub_block_name": document.get("sub_block_name"),
                    "sub_block_address": document.get(
                        "sub_block_address", row["start_address"]),
                    "sub_block_count": document.get(
                        "sub_block_count", row["register_count"]),
                    "latency_ms": row["latency_ms"],
                    "snapshot_id": row["snapshot_id"],
                    "snapshot_started_at": row["started_at"],
                    "snapshot_completed_at": row["completed_at"],
                    "snapshot_status": row["discovery_status"],
                    "catalogue": f"{row['catalogue_id']}@{row['catalogue_version']}",
                    "decoder_version": row["decoder_version"],
                })
            plan_catalogue_version = rows[0]["catalogue_version"] if rows else None
            plan = plan_for_version(plan_catalogue_version,
                                    kind.removeprefix("diagnostics_"))
            counter_interpretation = None
            if field in COUNTER_FIELDS:
                interval = plan.interval_s if plan else 300.0
                gap_seconds = max(10.0, float(interval or 300.0) * 2.5)
                counter_interpretation = interpret_counter_series(
                    points, field=field, gap_seconds=gap_seconds)
            return {"device_id": device_id, "kind": kind, "field": field,
                    "interval_s": plan.interval_s if plan else None,
                    "description": plan.description if plan else None,
                    "points": points, "count": len(points),
                    "has_more": len(rows) > limit,
                    "unit": points[0]["unit"] if points else None,
                    "semantic_status": (points[0]["semantic_status"]
                                        if points else None),
                    "counter_interpretation": counter_interpretation,
                    **_unavailable_extra(db)}

    def auxiliary_snapshot(self, device_id, snapshot_id):
        with self.connect() as db:
            snapshot = db.execute(
                "SELECT * FROM auxiliary_snapshots WHERE device_id=? AND snapshot_id=?",
                (device_id, snapshot_id)).fetchone()
            if snapshot is None:
                return None
            blocks = []
            for row in db.execute("""SELECT b.*,v.value_id,v.value_json,v.unit,
              v.interpretation,v.semantic_status,v.definition_source,v.decoder_version
              FROM auxiliary_blocks b LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
              WHERE b.snapshot_id=? ORDER BY b.block_id""", (snapshot_id,)):
                entry = dict(row)
                entry["raw_words"] = (json.loads(entry.pop("raw_words_json"))
                                      if entry["raw_words_json"] is not None else None)
                entry["value"] = (json.loads(entry.pop("value_json"))
                                  if entry["value_json"] is not None else None)
                if isinstance(entry["value"], int) and abs(entry["value"]) > 2**53 - 1:
                    # Preserve earlier candidate1 U64 mask JSON values when
                    # crossing into JavaScript's imprecise numeric range.
                    entry["value"] = str(entry["value"])
                blocks.append(entry)
            return {"snapshot": dict(snapshot), "blocks": blocks}

    def operating_transitions(self, device_id, start, end, limit=100):
        """Adjacent observed state samples; never infer the physical edge time."""
        with self.connect() as db:
            preceding = db.execute("""SELECT m.measurement_id,m.value,m.cycle_id,
              m.response_received_at,m.raw_words_json,m.catalogue_id,m.catalogue_version
              FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
              WHERE m.device_id=? AND m.name='inverter_operating_state'
              AND m.response_received_at<? AND c.completed_at IS NOT NULL
              ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
              (device_id, start)).fetchone()
            rows = db.execute("""SELECT m.measurement_id,m.value,m.cycle_id,
              m.response_received_at,m.raw_words_json,m.catalogue_id,m.catalogue_version
              FROM measurements m JOIN cycles c ON c.cycle_id=m.cycle_id
              WHERE m.device_id=? AND m.name='inverter_operating_state'
              AND m.response_received_at>=? AND m.response_received_at<=?
              AND c.completed_at IS NOT NULL
              ORDER BY m.response_received_at,m.measurement_id LIMIT 5001""",
              (device_id, start, end)).fetchall()
        truncated = len(rows) > 5000
        previous = preceding
        events = []
        for row in rows[:5000]:
            if previous is not None and row["value"] != previous["value"]:
                events.append({"previous_state": {
                    **dict(previous), "raw_words": json.loads(previous["raw_words_json"])},
                    "first_observed_state": {
                    **dict(row), "raw_words": json.loads(row["raw_words_json"])},
                    "physical_transition_time": None,
                    "previous_completed_cycle": self.cycle(device_id, previous["cycle_id"]),
                    "first_observed_completed_cycle": self.cycle(device_id, row["cycle_id"])})
                for key in ("previous_state", "first_observed_state"):
                    events[-1][key].pop("raw_words_json")
                if len(events) >= limit:
                    truncated = True
                    break
            previous = row
        return {"device_id": device_id, "transitions": events,
                "truncated": truncated,
                "observation_interval": {"start": start, "end": end},
                **_unavailable_extra(db)}

    def auxiliary_counter_increments(self, device_id, start_id, end_id):
        """Backend-only calculated layer, separate from persisted counters/words."""
        from ari_sofar.counters import compare_counter_endpoints

        start = self.auxiliary_snapshot(device_id, start_id)
        end = self.auxiliary_snapshot(device_id, end_id)
        if start is None or end is None:
            return None
        earlier = {b["parameter_id"]: b for b in start["blocks"]}
        results = []
        for last in end["blocks"]:
            name = last["parameter_id"]
            if not name.endswith("_daily") or name not in earlier:
                continue
            first = earlier[name]
            comparison = compare_counter_endpoints(
                earlier_snapshot=start["snapshot"], later_snapshot=end["snapshot"],
                first=first, last=last)
            results.append(self._counter_continuity(
                device_id, first, last, comparison))
        return {"device_id": device_id, "start_snapshot_id": start_id,
                "end_snapshot_id": end_id, "calculation": "decimal_difference_of_stored_endpoints",
                "increments": results}

    def _counter_continuity(self, device_id, first, last, comparison):
        """Inspect intermediate observations; endpoint differences stay unverified."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT b.block_id,b.response_received_at,b.outcome,
                       v.value_json,s.catalogue_id,s.catalogue_version,
                       v.definition_source,v.decoder_version,v.unit,
                       COALESCE(b.response_received_at,s.completed_at) AS observed_at
                FROM auxiliary_snapshots s
                JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                LEFT JOIN auxiliary_values v ON v.block_id=b.block_id
                WHERE s.device_id=? AND b.parameter_id=?
                  AND COALESCE(b.response_received_at,s.completed_at)>?
                  AND COALESCE(b.response_received_at,s.completed_at)<?
                ORDER BY observed_at,b.block_id
            """, (device_id, first["parameter_id"],
                  first["response_received_at"],
                  last["response_received_at"])).fetchall()
        # Compare intermediate rows against the endpoint identity actually
        # used for the pair; a different definition is not merged.
        endpoint_identity = (first.get("definition_source"),
                             first.get("decoder_version"),
                             first.get("unit"))
        values, resets, failures, incompatible = [], 0, 0, 0
        previous = first.get("value")
        for row in rows:
            if row["outcome"] != "success" or row["value_json"] is None:
                failures += 1
                continue
            if (row["definition_source"], row["decoder_version"],
                    row["unit"]) != endpoint_identity:
                incompatible += 1
            value = json.loads(row["value_json"])
            if previous is not None and value < previous:
                resets += 1
            values.append(value)
            previous = value
        if incompatible:
            status = "intermediate_incompatible_identity"
        elif resets:
            status = "intermediate_reset_observed"
        elif failures:
            status = "intermediate_failure_observed"
        elif rows:
            status = "intermediate_samples_observed"
        else:
            status = "endpoints_only"
        comparison["continuity"] = {
            "status": status,
            "intermediate_observations_examined": True,
            "intermediate_observation_count": len(values),
            "intermediate_reset_count": resets,
            "intermediate_failed_blocks": failures,
            "intermediate_incompatible_identities": incompatible,
            "continuous_increment_verified": False,
            "endpoint_difference_is_continuous_increment": False,
            "note": ("endpoint difference only; intermediate observations were "
                     "inspected and are not merged into a verified continuous "
                     "energy increment"),
        }
        return comparison

    def _latest_internal_mask(self, db, device_id):
        # Match the (device_id, name, block_id DESC) index directly. Using
        # the generic successful-block index would scan every newer electrical
        # block when an internal-mask block has not been read recently.
        row = db.execute("""
            SELECT * FROM blocks
            WHERE device_id=? AND name='internal_mask'
              AND +outcome='success' AND raw_words_json IS NOT NULL
            ORDER BY block_id DESC LIMIT 1
        """, (device_id,)).fetchone()
        return _block(row) if row is not None else None

    def _latest_measurement(self, db, device_id, name):
        row = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
            LEFT JOIN blocks b ON b.block_id=m.block_id
            JOIN cycles c ON c.cycle_id=m.cycle_id
            WHERE m.device_id=? AND m.name=?
            ORDER BY m.measurement_id DESC LIMIT 1""",
            (device_id, name)).fetchone()
        return _measurement(row) if row is not None else None

    def _latest_block(self, db, device_id, name):
        row = db.execute("""SELECT * FROM blocks WHERE device_id=? AND name=?
            ORDER BY block_id DESC LIMIT 1""", (device_id, name)).fetchone()
        return _block(row) if row is not None else None

    def latest_measurement(self, device_id, name):
        """Latest successful persisted observation, independent of the cycle."""
        with self.connect() as db:
            return self._latest_measurement(db, device_id, name)

    def latest_internal(self, device_id):
        """One read-only connection for the four infrequent internal lookups.

        These values are presented with their original timestamps; combining
        the lookups changes only connection/dispatch overhead.
        """
        with self.connect() as db:
            return {
                "mask": self._latest_internal_mask(db, device_id),
                "state": self._latest_measurement(db, device_id,
                                                  "inverter_operating_state"),
                "bus": self._latest_measurement(db, device_id, "dc_bus_voltage"),
                "state_block": self._latest_block(db, device_id, "state"),
                "bus_block": self._latest_block(db, device_id, "dc_bus_voltage"),
            }

    def latest(self, device_id):
        with self.connect() as db:
            cycle = db.execute("""SELECT * FROM cycles WHERE device_id=?
                                  AND completed_at IS NOT NULL
                                  AND communication_outcome != 'paused'
                                  ORDER BY started_at DESC,
                                  cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
            if cycle is None:
                return {"device_id": device_id, "cycle": None, "measurements": [],
                        "blocks": [], "derived": {}, **_unavailable_extra(db)}
            measurements = [_measurement(r) for r in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS}
                    FROM measurements m INDEXED BY measurements_cycle
                    LEFT JOIN blocks b ON b.block_id=m.block_id
                    JOIN cycles c ON c.cycle_id=m.cycle_id
                    WHERE m.device_id=? AND m.cycle_id=? ORDER BY m.measurement_id""",
                (device_id, cycle["cycle_id"]))]
            annotate_ac_measurements(db, measurements)
            annotate_load_measurements(db, measurements)
            blocks = [_block(r) for r in db.execute(
                "SELECT * FROM blocks INDEXED BY blocks_cycle WHERE device_id=? AND cycle_id=? ORDER BY block_id",
                (device_id, cycle["cycle_id"]))]
            reference_time = cycle["completed_at"] or cycle["started_at"]
            state = _operating_state_at_or_before(db, device_id, reference_time)
            calculation_rows = list(measurements)
            if state is not None and not any(
                    item["measurement_id"] == state["measurement_id"]
                    for item in calculation_rows):
                calculation_rows.append(state)
            return {"device_id": device_id, "cycle": dict(cycle), "measurements": measurements,
                    "blocks": blocks,
                    "derived": derived(calculation_inputs(db, calculation_rows),
                                       reference_time=reference_time)}

    def history(self, device_id, name, start, end, limit, cursor=0):
        with self.connect() as db:
            clause = ""
            args: list[Any] = [device_id, name, start, end]
            if cursor:
                cursor_row = db.execute(
                    """SELECT response_received_at,measurement_id FROM measurements
                       WHERE measurement_id=? AND device_id=? AND name=?""",
                    (cursor, device_id, name)).fetchone()
                if cursor_row is not None:
                    clause = ("AND (m.response_received_at>? OR "
                              "(m.response_received_at=? AND m.measurement_id>?))")
                    args.extend((cursor_row[0], cursor_row[0], cursor_row[1]))
                else:
                    clause = "AND m.measurement_id>?"
                    args.append(cursor)
            rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS}
              FROM measurements m INDEXED BY measurements_history
              JOIN cycles c ON c.cycle_id=m.cycle_id
              LEFT JOIN blocks b ON b.block_id=m.block_id
              WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
                AND m.response_received_at<=? {clause}
              ORDER BY m.response_received_at,m.measurement_id LIMIT ?""",
              (*args, limit + 1)).fetchall()
            page = [_measurement(r) for r in rows[:limit]]
            annotate_ac_measurements(db, page)
            annotate_load_measurements(db, page)
            return {"device_id": device_id, "channel": name, "samples": page,
                    "next_cursor": page[-1]["measurement_id"] if len(rows) > limit else None,
                    "limit": limit, **_unavailable_extra(db)}

    def series(self, device_id, name, start, end, limit, before=None, after=None):
        """Chronological page/tail for one exact stored channel.

        Cursors remain opaque row IDs on the API, but ordering and cursor
        position use (response_received_at, measurement_id). ``after`` returns
        the earliest bounded tail page so incremental catch-up cannot skip
        samples; ``before``/initial return the newest bounded historical page.
        """
        with self.connect() as db:
            clause = ""
            args: list[Any] = [device_id, name, start, end]
            cursor_id = before if before is not None else after
            if cursor_id is not None:
                cursor_row = db.execute(
                    """SELECT response_received_at,measurement_id FROM measurements
                       WHERE measurement_id=? AND device_id=? AND name=?""",
                    (cursor_id, device_id, name)).fetchone()
                operator = "<" if before is not None else ">"
                if cursor_row is not None:
                    clause = (f"AND (m.response_received_at{operator}? OR "
                              f"(m.response_received_at=? AND "
                              f"m.measurement_id{operator}?))")
                    args.extend((cursor_row[0], cursor_row[0], cursor_row[1]))
                else:
                    clause = f"AND m.measurement_id{operator}?"
                    args.append(cursor_id)
            direction = "ASC" if after is not None else "DESC"
            rows = db.execute(f"""SELECT {MEASUREMENT_COLUMNS}
                FROM measurements m INDEXED BY measurements_history
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
                  AND m.response_received_at<=? {clause}
                ORDER BY m.response_received_at {direction},
                         m.measurement_id {direction} LIMIT ?""",
                (*args, limit + 1)).fetchall()
            items = [_measurement(r) for r in rows[:limit]]
            annotate_ac_measurements(db, items)
            annotate_load_measurements(db, items)
            items.sort(key=lambda m: (m["response_received_at"], m["measurement_id"]))
            return {"device_id": device_id, "channel": name, "samples": items,
                    "has_more": len(rows) > limit, "limit": limit,
                    "oldest_id": items[0]["measurement_id"] if items else None,
                    "newest_id": items[-1]["measurement_id"] if items else None,
                    **_unavailable_extra(db)}

    def series_failures(self, device_id, name, start, end):
        """Bounded explicit missing-evidence markers, never synthetic measurements."""
        block_name = ("pv" if name == "pv_interface_combined_power" else
                      "ac" if is_calculated_channel(name) else None)
        with self.connect() as db:
            if block_name is None:
                row = db.execute("""SELECT b.name FROM measurements m
                    JOIN blocks b ON b.block_id=m.block_id WHERE m.device_id=?
                    AND m.name=?
                    ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
                    (device_id, name)).fetchone()
                block_name = row[0] if row else None
            blocks = db.execute("""SELECT request_started_at,outcome,decode_outcome,
                storage_outcome FROM blocks WHERE device_id=? AND
                (name=? OR name='connection') AND request_started_at>=?
                AND request_started_at<=? AND
                (outcome!='success' OR decode_outcome='error'
                  OR storage_outcome NOT IN ('success','legacy_unknown'))
                ORDER BY request_started_at LIMIT 2001""",
                (device_id, block_name, start, end)).fetchall()
            return {"markers": [{"at": r[0], "reason": "/".join(r[1:])}
                                for r in blocks[:2000]], "truncated": len(blocks) > 2000,
                    **_unavailable_extra(db)}

    def calculated_series(self, device_id, name, start, end, limit,
                          before=None, after=None, catalogue_id=None,
                          catalogue_version=None, compact=False):
        """Catalogue-aware reconstruction for one calculated channel.

        Historical reconstruction uses each stored block/measurement catalogue
        identity rather than filtering to the currently assigned catalogue.
        Source metadata that is missing or inconsistent with its own response
        block is withheld explicitly. The optional compact representation
        retains identity/value/qualification/stable evidence references while
        full derivation remains available from ``calculated_sample``.
        """
        block_name, _, _ = _calculated_selection(name)
        with self.connect() as db:
            clause = ""
            args: list[Any] = [device_id, block_name, start, end]
            cursor_id = before if before is not None else after
            if cursor_id is not None:
                cursor_row = db.execute(
                    """SELECT response_received_at,block_id FROM blocks
                       WHERE block_id=? AND device_id=? AND name=?""",
                    (cursor_id, device_id, block_name)).fetchone()
                operator = "<" if before is not None else ">"
                if cursor_row is not None:
                    clause = (f"AND (b.response_received_at{operator}? OR "
                              f"(b.response_received_at=? AND "
                              f"b.block_id{operator}?))")
                    args.extend((cursor_row[0], cursor_row[0], cursor_row[1]))
                else:
                    clause = f"AND b.block_id{operator}?"
                    args.append(cursor_id)
            direction = "ASC" if after is not None else "DESC"
            rows = db.execute(f"""SELECT b.block_id,b.response_received_at,
                  b.cycle_id,c.completed_at,c.started_at,b.catalogue_id,
                  b.catalogue_version FROM blocks b
                JOIN cycles c ON c.cycle_id=b.cycle_id
                WHERE b.device_id=? AND b.name=? AND b.response_received_at>=?
                  AND b.response_received_at<=? AND b.outcome='success'
                  AND b.catalogue_id IS NOT NULL AND b.catalogue_version IS NOT NULL
                  {clause}
                ORDER BY b.response_received_at {direction},
                         b.block_id {direction} LIMIT ?""",
                (*args, limit + 1)).fetchall()
            selected_rows = rows[:limit]
            selected = [dict(row) for row in selected_rows]
            if not selected:
                return {
                    "device_id": device_id, "channel": name, "samples": [],
                    "has_more": False, "oldest_id": None, "newest_id": None,
                    "reconstruction_policy": "catalogue_aware_stored_identities_v1",
                    "requested_catalogue_filter_applied": False,
                    "catalogue_identities": [],
                    "invalid_catalogue_metadata_sources": 0,
                    "response_contract": ("calculated_series_compact_v1"
                                          if compact else
                                          "calculated_series_full_v1"),
                    **_unavailable_extra(db),
                }
            ordered = sorted(
                selected, key=lambda row: (row["response_received_at"], row["block_id"]))
            identifiers = [row["block_id"] for row in ordered]
            samples, meta = _reconstruct_calculated_blocks(
                db, device_id, name, selected)
            if compact:
                samples = [_compact_calculated_sample(sample, device_id, name)
                           for sample in samples]
            return {
                "device_id": device_id, "channel": name, "samples": samples,
                "has_more": len(rows) > limit,
                "oldest_id": identifiers[0], "newest_id": identifiers[-1],
                "reconstruction_policy": "catalogue_aware_stored_identities_v1",
                "requested_catalogue_filter_applied": False,
                "response_contract": ("calculated_series_compact_v1"
                                      if compact else
                                      "calculated_series_full_v1"),
                **meta,
                **_unavailable_extra(db),
            }

    def calculated_sample(self, device_id, block_id, name):
        """Full derivation/provenance for one calculated series sample block."""
        block_name, _, _ = _calculated_selection(name)
        with self.connect() as db:
            row = db.execute("""SELECT b.block_id,b.response_received_at,
                  b.cycle_id,c.completed_at,c.started_at,b.catalogue_id,
                  b.catalogue_version FROM blocks b
                JOIN cycles c ON c.cycle_id=b.cycle_id
                WHERE b.device_id=? AND b.block_id=? AND b.name=?
                  AND b.outcome='success' AND b.catalogue_id IS NOT NULL
                  AND b.catalogue_version IS NOT NULL""",
                (device_id, block_id, block_name)).fetchone()
            if row is None:
                return None
            samples, _ = _reconstruct_calculated_blocks(
                db, device_id, name, [dict(row)])
            return samples[0] if samples else None

    def sample(self, device_id, measurement_id):
        with self.connect() as db:
            row = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.measurement_id=?""",
                (device_id, measurement_id)).fetchone()
            if row:
                item = _measurement(row)
                annotate_ac_measurements(db, [item])
                annotate_load_measurements(db, [item])
                return item
            return None

    def cycle(self, device_id, cycle_id):
        with self.connect() as db:
            cycle = db.execute("SELECT * FROM cycles WHERE device_id=? AND cycle_id=?",
                               (device_id, cycle_id)).fetchone()
            if cycle is None:
                return None
            blocks = [_block(r) for r in db.execute(
                "SELECT * FROM blocks INDEXED BY blocks_cycle WHERE cycle_id=? AND device_id=? ORDER BY block_id",
                (cycle_id, device_id))]
            measurements = [_measurement(r) for r in db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS}
                FROM measurements m INDEXED BY measurements_cycle
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.cycle_id=? ORDER BY m.measurement_id""",
                (device_id, cycle_id))]
            annotate_ac_measurements(db, measurements)
            annotate_load_measurements(db, measurements)
            reference_time = cycle["completed_at"] or cycle["started_at"]
            state = _operating_state_at_or_before(db, device_id, reference_time)
            calculation_rows = list(measurements)
            if state is not None and not any(
                    item["measurement_id"] == state["measurement_id"]
                    for item in calculation_rows):
                calculation_rows.append(state)
            return {"cycle": dict(cycle), "blocks": blocks, "measurements": measurements,
                    "derived": derived(calculation_inputs(db, calculation_rows),
                                       reference_time=reference_time),
                    **_unavailable_extra(db)}

    def raw(self, device_id, cycle_id=None):
        with self.connect() as db:
            if cycle_id is None:
                row = db.execute("""SELECT cycle_id FROM cycles WHERE device_id=?
                  AND completed_at IS NOT NULL
                  ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
                cycle_id = row[0] if row else None
            if cycle_id is None:
                return {"device_id": device_id, "cycle_id": None, "blocks": [],
                        **_unavailable_extra(db)}
            if not db.execute("SELECT 1 FROM cycles WHERE cycle_id=? AND device_id=?",
                              (cycle_id, device_id)).fetchone():
                return None
            return {"device_id": device_id, "cycle_id": cycle_id,
                    "blocks": [_block(row) for row in db.execute(
                        "SELECT * FROM blocks INDEXED BY blocks_cycle WHERE cycle_id=? AND device_id=? ORDER BY block_id",
                        (cycle_id, device_id))],
                    **_unavailable_extra(db)}

    def diagnostics(self, device_id, max_age_seconds=10):
        with self.connect() as db:
            cycle = db.execute("""SELECT * FROM cycles WHERE device_id=?
                ORDER BY started_at DESC,cycle_id DESC LIMIT 1""", (device_id,)).fetchone()
            last_success = db.execute("""SELECT response_received_at FROM blocks
                WHERE device_id=? AND outcome='success'
                ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
            last_failure = db.execute("""SELECT request_started_at,outcome,error
                FROM blocks INDEXED BY blocks_device_outcome_latest
                WHERE device_id=? AND outcome IN ('communication_error','connection_error')
                ORDER BY block_id DESC LIMIT 1""", (device_id,)).fetchone()
            recent = db.execute("""SELECT outcome,decode_outcome,storage_outcome,latency_ms,error
                FROM blocks WHERE device_id=? ORDER BY block_id DESC LIMIT 120""",
                (device_id,)).fetchall()
            previous_cycle = db.execute("""SELECT started_at FROM cycles WHERE device_id=?
                AND started_at<? ORDER BY started_at DESC LIMIT 1""",
                (device_id, cycle["started_at"])).fetchone() if cycle else None
            block_details = [dict(r) for r in db.execute("""SELECT name,outcome,latency_ms,
                decode_outcome,storage_outcome,error,request_started_at,response_received_at
                FROM blocks INDEXED BY blocks_cycle
                WHERE device_id=? AND cycle_id=? ORDER BY block_id""",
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
                "recent_timeout_failures": sum(
                    r[0] in ("communication_error","connection_error") and
                    "timeout" in (r[4] or "").lower() for r in recent),
                "recent_crc_protocol_failures": sum(
                    r[0] in ("communication_error","connection_error") and
                    any(term in (r[4] or "").lower()
                        for term in ("crc", "protocol", "malformed", "invalid response"))
                    for r in recent),
                "recent_min_latency_ms": min((r[3] for r in recent if r[3] is not None), default=None),
                "recent_max_latency_ms": max((r[3] for r in recent if r[3] is not None), default=None),
                "blocks": block_details, **_unavailable_extra(db)}

    def measurement_period_summary(self, device_id, name, start, end):
        """First/last usable stored values within an inclusive time window."""
        with self.connect() as db:
            first = db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS}
                FROM measurements m INDEXED BY measurements_history
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=?
                  AND m.response_received_at>=? AND m.response_received_at<=?
                  AND m.value IS NOT NULL
                  AND (b.outcome IS NULL OR b.outcome='success')
                  AND (b.decode_outcome IS NULL OR b.decode_outcome='success')
                ORDER BY m.response_received_at,m.measurement_id LIMIT 1""",
                (device_id, name, start, end)).fetchone()
            last = db.execute(
                f"""SELECT {MEASUREMENT_COLUMNS}
                FROM measurements m INDEXED BY measurements_history
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=?
                  AND m.response_received_at>=? AND m.response_received_at<=?
                  AND m.value IS NOT NULL
                  AND (b.outcome IS NULL OR b.outcome='success')
                  AND (b.decode_outcome IS NULL OR b.decode_outcome='success')
                ORDER BY m.response_received_at DESC,m.measurement_id DESC LIMIT 1""",
                (device_id, name, start, end)).fetchone()
            count = db.execute(
                """SELECT COUNT(*) FROM measurements m INDEXED BY measurements_history
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=?
                  AND m.response_received_at>=? AND m.response_received_at<=?
                  AND m.value IS NOT NULL
                  AND (b.outcome IS NULL OR b.outcome='success')
                  AND (b.decode_outcome IS NULL OR b.decode_outcome='success')""",
                (device_id, name, start, end)).fetchone()
            count_value = count[0] if count is not None else 0
            return {
                "device_id": device_id, "name": name,
                "first": _measurement(first) if first is not None else None,
                "last": _measurement(last) if last is not None else None,
                "count": int(count_value or 0),
                **_unavailable_extra(db),
            }

    def energy(self, device_id, name, start, end, max_interval_seconds):
        """Bounded scientific integration with per-sample historical mask eligibility.

        Mask qualification uses each stored measurement's own response block;
        a current/latest mask is never applied retrospectively to history.
        Unsupported samples are excluded and break interval coverage explicitly.
        """
        with self.connect() as db:
            rows = db.execute("""SELECT m.measurement_id,m.block_id,m.name,
                  m.raw_address,m.value,m.response_received_at
                FROM measurements m INDEXED BY measurements_history
                WHERE m.device_id=? AND m.name=? AND m.response_received_at>=?
                  AND m.response_received_at<=?
                ORDER BY m.response_received_at,m.measurement_id LIMIT 3602""",
                (device_id, name, start, end)).fetchall()
            if len(rows) > 3601:
                return {"device_id": device_id, "channel": name,
                        "status": "window_too_dense",
                        "reason": ("Reduce the interval; energy integration "
                                   "requires complete evidence")}
            items = [{"measurement_id": row["measurement_id"],
                      "block_id": row["block_id"],
                      "name": row["name"],
                      "raw_address": row["raw_address"],
                      "value": row["value"],
                      "response_received_at": row["response_received_at"]}
                     for row in rows]
            annotate_ac_measurements(db, items)
            annotate_load_measurements(db, items)
            eligible = [item for item in items
                        if item.get("capability_status") != "unsupported"]
            unsupported = [item for item in items
                           if item.get("capability_status") == "unsupported"]
            basis = "per_sample_stored_response_block_mask"
            if items and not eligible and unsupported:
                return {
                    "device_id": device_id, "channel": name,
                    "status": "diagnostic_only_not_energy_eligible",
                    "reason": ("capability mask declares this active-power "
                               "source unsupported in every stored sample of "
                               "the requested interval; diagnostic presentation "
                               "only"),
                    "positive_kwh": None, "negative_kwh": None, "net_kwh": None,
                    "coverage_seconds": 0, "total_seconds": None,
                    "coverage_fraction": None,
                    "sample_count": 0,
                    "excluded_unsupported_samples": len(unsupported),
                    "eligible_sample_count": 0,
                    "historical_capability_basis": basis,
                    "requested_start": start, "requested_end": end,
                    "excluded_intervals": [],
                    "assumption": ("Diagnostic-only values are excluded from "
                                   "production energy integration."),
                }
            definition = db.execute("""SELECT b.name FROM measurements m
                JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND m.name=? ORDER BY m.measurement_id DESC LIMIT 1""",
                (device_id, name)).fetchone()
            block_name = definition[0] if definition else None
            failures = db.execute("""SELECT request_started_at,outcome,decode_outcome,storage_outcome FROM blocks
                WHERE device_id=? AND (name=? OR name='connection')
                AND (outcome!='success' OR decode_outcome='error'
                     OR storage_outcome NOT IN ('success','legacy_unknown'))
                AND request_started_at>? AND request_started_at<?
                ORDER BY request_started_at LIMIT 3602""",
                (device_id, block_name, start, end)).fetchall()
            coordination = db.execute("""SELECT started_at,communication_outcome FROM cycles
                WHERE device_id=? AND communication_outcome='coordination_error'
                AND started_at>? AND started_at<?
                ORDER BY started_at LIMIT 3602""", (device_id, start, end)).fetchall()
            if len(failures) > 3601 or len(coordination) > 3601:
                return {"device_id": device_id, "channel": name,
                        "status": "window_too_dense"}
            points = [(datetime.fromisoformat(item["response_received_at"]),
                       item["value"]) for item in eligible]
            failure_intervals = [
                (datetime.fromisoformat(r[0]), f"{r[1]}/{r[2]}/{r[3]}")
                for r in failures]
            failure_intervals.extend(
                (datetime.fromisoformat(r[0]), r[1]) for r in coordination)
            for item in unsupported:
                failure_intervals.append(
                    (datetime.fromisoformat(item["response_received_at"]),
                     "capability_unsupported"))
            bounds = (datetime.fromisoformat(start), datetime.fromisoformat(end))
            result = integrate_signed_energy(points, max_interval=timedelta(
                seconds=max_interval_seconds), failures=failure_intervals,
                requested_start=bounds[0], requested_end=bounds[1])
            return {"device_id": device_id, "channel": name,
                "status": "calculated" if result.coverage_seconds else "no_coverage",
                "sample_count": len(points),
                "positive_kwh": result.positive_kwh if result.coverage_seconds else None,
                "negative_kwh": result.negative_kwh if result.coverage_seconds else None,
                "net_kwh": result.net_kwh if result.coverage_seconds else None,
                "requested_start": start, "requested_end": end,
                "first_sample_at": eligible[0]["response_received_at"] if eligible else None,
                "last_sample_at": eligible[-1]["response_received_at"] if eligible else None,
                "coverage_seconds": result.coverage_seconds, "total_seconds": result.total_seconds,
                "coverage_fraction": result.coverage_fraction,
                "excluded_intervals": [(a.isoformat(), b.isoformat(), reason)
                                       for a, b, reason in result.excluded_intervals],
                "eligible_sample_count": len(eligible),
                "excluded_unsupported_samples": len(unsupported),
                "historical_capability_basis": basis,
                "assumption": "Linear interpolation between successful adjacent observations only; "
                              "known failures, capability-unsupported samples and timestamp gaps exclude intervals",
                **_unavailable_extra(db)}
