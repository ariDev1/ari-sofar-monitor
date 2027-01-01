"""Bounded persistent measurement recording from existing local snapshots.

The recorder consumes snapshots already acquired by the local owner.  It
issues no Modbus/gateway requests.  Raw blocks are committed before decoded
measurement rows, preserving original request/response timestamps, quality
outcome and provenance.  Storage is owner-only SQLite with rolling time and
row-count retention.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable, Iterable, Mapping

from ..bms_telemetry import (
    BMS_REALTIME_SCALING_FIELDS, BMS_SCALING_DECODER_VERSION,
    field_metadata as bms_field_metadata,
    raw_integer as bms_raw_integer,
)
from ..decoder import DECODER_VERSION, decode_words
from ..diagnostics import DIAGNOSTIC_DECODER_VERSION
from ..energy_accounting import (
    CHANNEL_ENERGY_COUNTERS, segment_directional_energy_wh,
)
from ..private_fs import (ensure_private_dir, ensure_private_parent,
                          secure_sqlite_files)

HISTORY_CONTRACT = "ari_sofar_local_acquisition_history_v1"
RAW_HISTORY_CONTRACT = "ari_sofar_local_acquisition_raw_history_v1"
HISTORY_SCHEMA = "ari_sofar_local_acquisition_history_schema_v1"
MAX_HISTORY_LIMIT = 5000
DEFAULT_HISTORY_LIMIT = 1000


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ValueError("timestamp is required")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: Any) -> str | None:
    if value in (None, ""):
        return None
    try:
        return _parse_ts(value).isoformat()
    except (TypeError, ValueError):
        return None


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(float(value))


# Static reviewed metric definitions decoded from already-acquired raw blocks.
# Keeping this mapping local avoids a runtime catalogue-path dependency on the
# lightweight Omarchy service; names/scales match registers/ and the existing
# Workstation decoder.
_FIELD = tuple[str, int, str, float, str, str, str]
# name, relative word offset, data_type, scale, unit, semantic_status, sign_status

BLOCK_FIELDS: dict[str, dict[str, Any]] = {
    "battery": {
        "address": 0x0604, "count": 6,
        "fields": [
            ("battery1_voltage", 0, "U16", 0.1, "V", "provisional", "not_applicable"),
            ("battery1_current", 1, "I16", 0.01, "A", "provisional", "unvalidated_preserved"),
            ("battery1_power", 2, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("battery1_temperature", 3, "I16", 1.0, "°C", "provisional", "unvalidated_preserved"),
            ("battery1_soc", 4, "U16", 1.0, "%", "provisional", "not_applicable"),
            ("battery1_soh", 5, "U16", 1.0, "%", "provisional", "not_applicable"),
        ],
        "decoder_version": DECODER_VERSION,
        "catalogue_local": True,
    },
    "ac": {
        "address": 0x0480, "count": 62,
        "fields": [
            ("ac_frequency", 4, "U16", 0.01, "Hz", "provisional", "not_applicable"),
            ("inverter_active_power_total", 5, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("inverter_reactive_power_total", 6, "I16", 10.0, "var", "provisional", "unvalidated_preserved"),
            ("inverter_apparent_power_total_reported", 7, "I16", 10.0, "VA", "provisional", "unvalidated_preserved"),
            ("pcc_active_power_total", 8, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("pcc_reactive_power_total", 9, "I16", 10.0, "var", "provisional", "unvalidated_preserved"),
            ("pcc_apparent_power_total_reported", 10, "I16", 10.0, "VA", "provisional", "unvalidated_preserved"),
            ("inverter_active_power_l1", 15, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("pcc_active_power_l1", 19, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("inverter_active_power_l2", 26, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("pcc_active_power_l2", 30, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("inverter_active_power_l3", 37, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("pcc_active_power_l3", 41, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("active_power_external_generation_reported", 46, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
            ("active_power_load_system_reported", 47, "I16", 10.0, "W", "provisional", "unvalidated_preserved"),
        ],
        "decoder_version": DECODER_VERSION,
        "catalogue_local": True,
    },
    "pv": {
        "address": 0x0584, "count": 6,
        "fields": [
            ("pv1_voltage", 0, "U16", 0.1, "V", "provisional", "not_applicable"),
            ("pv1_current", 1, "U16", 0.01, "A", "provisional", "not_applicable"),
            ("pv1_power", 2, "U16", 10.0, "W", "provisional", "not_applicable"),
            ("pv2_voltage", 3, "U16", 0.1, "V", "provisional", "not_applicable"),
            ("pv2_current", 4, "U16", 0.01, "A", "provisional", "not_applicable"),
            ("pv2_power", 5, "U16", 10.0, "W", "provisional", "not_applicable"),
        ],
        "decoder_version": DECODER_VERSION,
        "catalogue_local": True,
    },
    "load_total": {
        "address": 0x0504, "count": 1,
        "fields": [("load_active_power_total", 0, "I16", 10.0, "W", "provisional", "unvalidated_preserved")],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "load_l1": {
        "address": 0x050C, "count": 1,
        "fields": [("load_active_power_l1", 0, "I16", 10.0, "W", "provisional", "unvalidated_preserved")],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "load_l2": {
        "address": 0x0514, "count": 1,
        "fields": [("load_active_power_l2", 0, "I16", 10.0, "W", "provisional", "unvalidated_preserved")],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "load_l3": {
        "address": 0x051C, "count": 1,
        "fields": [("load_active_power_l3", 0, "I16", 10.0, "W", "provisional", "unvalidated_preserved")],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "state": {
        "address": 0x0404, "count": 1,
        "fields": [("inverter_operating_state", 0, "U16", 1.0, "code", "provisional", "not_applicable")],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "pcu_selector": {
        "address": 0x6044, "count": 1,
        "fields": [
            ("pcu_selector", 0, "U16", 1.0, "code", "documented_unverified", "not_applicable"),
        ],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "pcu_state_temperature": {
        "address": 0x6020, "count": 3,
        "fields": [
            ("pcu_selected_state_code", 0, "U16", 1.0, "code", "documented_unverified", "not_applicable"),
            ("pcu_selected_internal_temperature_c", 1, "U16", 1.0, "°C", "documented_unverified", "not_applicable"),
            ("pcu_selected_radiator1_temperature_c", 2, "I16", 1.0, "°C", "documented_unverified", "unvalidated_preserved"),
        ],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "pcu_electrical": {
        "address": 0x602C, "count": 4,
        "fields": [
            ("pcu_selected_hv_voltage_v", 0, "U16", 0.1, "V", "documented_unverified", "not_applicable"),
            ("pcu_selected_lv_voltage_v", 1, "U16", 0.1, "V", "documented_unverified", "not_applicable"),
            ("pcu_selected_lv_current_a", 2, "I16", 0.1, "A", "documented_unverified", "unvalidated_preserved"),
            ("pcu_selected_lv_power_w", 3, "I16", 10.0, "W", "documented_unverified", "unvalidated_preserved"),
        ],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "dc_bus_voltage": {
        "address": 0x06CC, "count": 1,
        "fields": [("dc_bus_voltage", 0, "U16", 0.1, "V", "provisional", "not_applicable")],
        "decoder_version": DECODER_VERSION, "catalogue_local": True,
    },
    "bms_realtime": {
        "address": 0x900E, "count": 8,
        "fields": [
            # Unit unresolved per measurement-integrity audit (MI-04): raw
            # value preserved with neutral unit, never implied percent.
            ("bms_realtime_capacity", 0, "U16", 1.0, "raw", "documented_unverified", "not_applicable"),
            ("bms_total_voltage", 1, "U16", 0.1, "V", "documented_unverified", "not_applicable"),
            ("bms_total_current", 2, "I16", 0.1, "A", "documented_unverified", "unresolved"),
            ("bms_cell_average_temperature", 3, "U16", 0.1, "°C", "documented_unverified", "not_applicable"),
            ("bms_soc", 4, "U16", 1.0, "%", "documented_unverified", "not_applicable"),
            ("bms_soh", 5, "U16", 1.0, "%", "documented_unverified", "not_applicable"),
            ("bms_protection_0", 6, "U16", 1.0, "bitmask", "documented_unverified", "not_applicable"),
            ("bms_protection_1", 7, "U16", 1.0, "bitmask", "documented_unverified", "not_applicable"),
        ],
        "decoder_version": DIAGNOSTIC_DECODER_VERSION,
        "catalogue_local": False,
    },
    "bms_alarms": {
        "address": 0x9016, "count": 2,
        "fields": [("bms_alarms", 0, "U32", 1.0, "bitmask", "documented_unverified", "not_applicable")],
        "decoder_version": DIAGNOSTIC_DECODER_VERSION, "catalogue_local": False,
    },
    "energy_statistics": {
        "address": 0x0684, "count": 24,
        "fields": [
            ("pv_energy_today", 0, "U32", 0.01, "kWh", "documented_unverified", "not_applicable"),
            ("pv_energy_total", 2, "U32", 0.1, "kWh", "documented_unverified", "not_applicable"),
            ("load_energy_today", 4, "U32", 0.01, "kWh", "documented_unverified", "not_applicable"),
            ("load_energy_total", 6, "U32", 0.1, "kWh", "documented_unverified", "not_applicable"),
            ("grid_purchase_daily", 8, "U32", 0.01, "kWh", "documented_unverified", "not_applicable"),
            ("grid_purchase_total", 10, "U32", 0.1, "kWh", "documented_unverified", "not_applicable"),
            ("grid_feed_in_daily", 12, "U32", 0.01, "kWh", "documented_unverified", "not_applicable"),
            ("grid_feed_in_total", 14, "U32", 0.1, "kWh", "documented_unverified", "not_applicable"),
            ("battery_charge_daily", 16, "U32", 0.01, "kWh", "documented_unverified", "not_applicable"),
            ("battery_charge_total_lifetime", 18, "U32", 0.1, "kWh", "documented_unverified", "not_applicable"),
            ("battery_discharge_daily", 20, "U32", 0.01, "kWh", "documented_unverified", "not_applicable"),
            ("battery_discharge_total_lifetime", 22, "U32", 0.1, "kWh", "documented_unverified", "not_applicable"),
        ],
        "decoder_version": DIAGNOSTIC_DECODER_VERSION, "catalogue_local": False,
    },
}
BLOCK_BY_RANGE = {
    (definition["address"], definition["count"]): name
    for name, definition in BLOCK_FIELDS.items()
}
# Legacy compatibility tuple (name, source channel, transform) for the
# original eight counters.  Directional integration below uses the exact
# piecewise-linear directional specifications rather than endpoint transforms.
DERIVED_SOURCE_BLOCKS = {
    "battery1_power": "battery",
    "pv1_power": "pv",
    "pv2_power": "pv",
    "pv_total": "pv",
    "inverter_active_power_total": "ac",
    "pcc_active_power_total": "ac",
    "load_active_power_total": "load_total",
    "inverter_active_power_l1": "ac",
    "inverter_active_power_l2": "ac",
    "inverter_active_power_l3": "ac",
    "pcc_active_power_l1": "ac",
    "pcc_active_power_l2": "ac",
    "pcc_active_power_l3": "ac",
    "load_active_power_l1": "load_l1",
    "load_active_power_l2": "load_l2",
    "load_active_power_l3": "load_l3",
}
DERIVED_ENERGY_COUNTERS = (
    ("integrated_battery_charge_wh", "battery1_power", lambda v: max(v, 0.0)),
    ("integrated_battery_discharge_wh", "battery1_power", lambda v: max(-v, 0.0)),
    ("integrated_battery_net_wh", "battery1_power", lambda v: v),
    ("integrated_pv_wh", "pv_total", lambda v: v),
    ("integrated_inverter_ac_wh", "inverter_active_power_total", lambda v: v),
    ("integrated_pcc_import_wh", "pcc_active_power_total", lambda v: max(-v, 0.0)),
    ("integrated_pcc_export_wh", "pcc_active_power_total", lambda v: max(v, 0.0)),
    ("integrated_load_wh", "load_active_power_total", lambda v: v),
)
# Exact directional counter specs: (counter name, source channel, component,
# signed).  Components are positive / negative (magnitude) / net.
DIRECTIONAL_ENERGY_COUNTER_SPECS = tuple(
    (counter_name, channel, component,
     channel not in ("pv1_power", "pv2_power", "pv_total"))
    for channel, mapping in CHANNEL_ENERGY_COUNTERS.items()
    for component, counter_name in (
        ("positive", mapping["positive"]),
        ("negative", mapping["negative"]),
        ("net", mapping["net"]),
    )
)
DERIVED_COUNTER_NAMES = tuple(
    dict.fromkeys(spec[0] for spec in DIRECTIONAL_ENERGY_COUNTER_SPECS))
DERIVED_EMIT_INTERVAL_S = 60.0
DERIVED_MAX_GAP_S = 5.0
ALL_CHANNELS = tuple(
    field[0] for definition in BLOCK_FIELDS.values() for field in definition["fields"]
) + DERIVED_COUNTER_NAMES

# PCU integrated energy is module-scoped so selector changes never blend
# accumulators across modules. Only observed modules are activated and
# emitted to summaries/history.
PCU_ENERGY_KINDS = ("charge", "discharge", "net")
_PCU_ENERGY_CHANNEL_RE = re.compile(
    r"^integrated_pcu_(?P<module>[1-9][0-9]?)_lv_(?:charge|discharge|net)_wh$")


def pcu_energy_channel(module_id: int, kind: str) -> str:
    if kind not in PCU_ENERGY_KINDS:
        raise ValueError(f"unknown PCU energy kind: {kind!r}")
    return f"integrated_pcu_{int(module_id)}_lv_{kind}_wh"


def pcu_energy_module_id(channel: str) -> int | None:
    if not isinstance(channel, str):
        return None
    match = _PCU_ENERGY_CHANNEL_RE.match(channel)
    return int(match.group("module")) if match else None


def is_known_channel(channel: str) -> bool:
    return channel in ALL_CHANNELS or _PCU_ENERGY_CHANNEL_RE.match(channel) is not None


_SELECTED_PCU_BLOCKS = frozenset({"pcu_state_temperature", "pcu_electrical"})


def pcu_attribution_withheld_reason(
    snapshot: Mapping[str, Any], block_name: str,
) -> str | None:
    """Return an explicit reason when selected-module attribution is invalid.

    MI-03: inconsistent selector brackets or unverified identity must never
    publish selected-module measurements as fresh/success or integrate them.
    Raw block evidence remains preserved by callers.
    """
    if block_name not in _SELECTED_PCU_BLOCKS:
        return None
    blocks = snapshot.get("blocks") if isinstance(snapshot.get("blocks"), Mapping) else {}
    block = blocks.get(block_name) if isinstance(blocks, Mapping) else None
    block = block if isinstance(block, Mapping) else {}
    selector_block = blocks.get("pcu_selector") if isinstance(blocks, Mapping) else None
    selector_block = selector_block if isinstance(selector_block, Mapping) else {}
    selector_check = None
    for candidate in (
        block.get("selector_check"),
        selector_block.get("selector_check"),
    ):
        if isinstance(candidate, Mapping):
            selector_check = candidate
            break
    if not isinstance(selector_check, Mapping):
        return "selector_check_missing"
    if selector_check.get("consistent") is not True:
        return "pcu_selector_inconsistent"
    if selector_check.get("attribution") == "withheld":
        return str(selector_check.get("withheld_reason") or
                   selector_check.get("error_category") or
                   "attribution_withheld")
    identity = (selector_check.get("identity")
                if isinstance(selector_check.get("identity"), Mapping) else {})
    identity_verified = selector_check.get("identity_verified")
    if identity_verified is None:
        identity_verified = identity.get("verified")
    if selector_check.get("module_identity_verified") is False or \
            identity_verified is not True:
        return str(selector_check.get("identity_reason") or
                   identity.get("reason") or "module_identity_not_verified")
    serial = selector_check.get(
        "identity_serial_ascii", identity.get("serial_ascii"))
    if not isinstance(serial, str) or not serial.strip():
        return "serial_identity_missing"
    identity_module = selector_check.get(
        "identity_module_id", identity.get("module_id"))
    before_raw = selector_check.get("before_raw")
    if identity_module is not None and isinstance(before_raw, (list, tuple)) \
            and len(before_raw) == 1 and not isinstance(before_raw[0], bool) \
            and isinstance(before_raw[0], int):
        if identity_module != before_raw[0]:
            return "module_identity_mismatch"
    if block.get("outcome") == "attribution_withheld":
        return str(block.get("error") or block.get("error_category") or
                   "attribution_withheld")
    if block.get("attribution_withheld") is True or \
            block.get("attribution_status") == "withheld":
        return str(block.get("attribution_withheld_reason") or
                   "attribution_withheld")
    for key in ("module_identity_verified", "identity_verified"):
        if block.get(key) is False:
            return "module_identity_not_verified"
    for key in ("pcu_selected_identity_verified",):
        if snapshot.get(key) is False:
            return "module_identity_not_verified"
    return None


class RecorderError(RuntimeError):
    pass


def decode_block_fields(name: str, raw: list[int], *,
                        catalogue_id: str,
                        catalogue_version: str,
                        firmware: str | None = None,
                        protocol_version: str | None = None) -> list[dict[str, Any]]:
    """Decode one reviewed block using the recorder's static channel map."""
    definition = BLOCK_FIELDS[name]
    expected = int(definition["count"])
    if len(raw) != expected:
        raise ValueError(f"{name} requires {expected} words, got {len(raw)}")
    decoded = []
    for field_name, offset, data_type, scale, unit, semantic, sign in definition["fields"]:
        count = 2 if data_type in ("U32", "I32") else 1
        if offset + count > len(raw):
            raise ValueError(f"{name}: field {field_name} outside raw block")
        scaling = bms_field_metadata(field_name, firmware, protocol_version) \
            if field_name in BMS_REALTIME_SCALING_FIELDS else None
        effective_scale = (scaling["firmware_scale"] if scaling else scale)
        value = decode_words(raw[offset:offset + count], data_type,
                             effective_scale, "high_first")
        item = {
            "name": field_name, "value": value, "unit": unit,
            "semantic_status": semantic, "sign_status": sign,
            "catalogue_id": catalogue_id if definition.get("catalogue_local") else "diagnostics",
            "catalogue_version": catalogue_version if definition.get("catalogue_local") else "0.1.0",
            "decoder_version": definition["decoder_version"],
        }
        if scaling:
            item.update(scaling)
            unscaled = bms_raw_integer(field_name, raw)
            if unscaled is not None:
                item["raw_integer"] = unscaled
            if scaling.get("firmware_scaling_profile") is not None:
                item["decoder_version"] = BMS_SCALING_DECODER_VERSION
        decoded.append(item)
    return decoded


def null_block_fields(name: str, *, catalogue_id: str,
                      catalogue_version: str) -> list[dict[str, Any]]:
    definition = BLOCK_FIELDS[name]
    return [{
        "name": field_name, "value": None, "unit": unit,
        "semantic_status": semantic, "sign_status": sign,
        "catalogue_id": catalogue_id if definition.get("catalogue_local") else "diagnostics",
        "catalogue_version": catalogue_version if definition.get("catalogue_local") else "0.1.0",
        "decoder_version": definition["decoder_version"],
    } for field_name, _offset, _dt, _scale, unit, semantic, sign in definition["fields"]]


class LocalAcquisitionRecorder:
    """Owner-only SQLite history recorder for existing local snapshots."""

    def __init__(self, path: str | Path, *, device_id: str,
                 catalogue_id: str, catalogue_version: str,
                 firmware: str | None = None,
                 protocol_version: str | None = None,
                 retention_hours: float = 48.0, max_rows: int = 4_000_000,
                 prune_interval_s: float = 60.0,
                 clock: Callable[[], float] = None,
                 wall_clock: Callable[[], datetime] | None = None,
                 channels: Iterable[str] | None = None,
                 expires_at: datetime | None = None,
                 max_bytes: int | None = None):
        from time import monotonic
        self.path = Path(path).expanduser()
        self.device_id = device_id
        self.catalogue_id = catalogue_id
        self.catalogue_version = catalogue_version
        self.firmware = firmware
        self.protocol_version = protocol_version
        self.retention_hours = float(retention_hours)
        self.max_rows = int(max_rows)
        self.prune_interval_s = float(prune_interval_s)
        self._clock = clock or monotonic
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._last_prune_mono: float | None = None
        self._last_prune_at: str | None = None
        self._last_error: str | None = None
        self._prune_count = 0
        self._last_block_signature: dict[str, tuple[Any, ...]] = {}
        self._closed = False
        if channels is not None:
            selected = []
            for channel in channels:
                if not isinstance(channel, str) or not is_known_channel(channel):
                    raise ValueError(f"unknown recording channel: {channel!r}")
                if channel not in selected:
                    selected.append(channel)
            if not selected:
                raise ValueError("at least one recording channel is required")
            self.selected_channels = frozenset(selected)
        else:
            self.selected_channels = None
        self.expires_at = None
        if expires_at is not None:
            self.expires_at = expires_at.astimezone(timezone.utc) \
                if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        self.max_bytes = int(max_bytes) if max_bytes is not None else None
        self.stopped_reason: str | None = None
        ensure_private_parent(self.path)
        ensure_private_dir(self.path.parent)
        self.db = sqlite3.connect(str(self.path), timeout=5.0,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        secure_sqlite_files(self.path)
        self._init_schema()
        secure_sqlite_files(self.path)
        self.prune()

    def _now_wall(self) -> datetime:
        value = self._wall_clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _init_schema(self) -> None:
        with self._lock:
            self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA auto_vacuum=INCREMENTAL;
            CREATE TABLE IF NOT EXISTS recording_meta(
              key TEXT PRIMARY KEY,
              value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recording_cycles(
              sequence INTEGER PRIMARY KEY,
              device_id TEXT NOT NULL,
              recorded_at TEXT NOT NULL,
              cycle_started_at TEXT,
              cycle_completed_at TEXT,
              communication_outcome TEXT,
              overrun INTEGER NOT NULL DEFAULT 0,
              paused_for_ownership INTEGER NOT NULL DEFAULT 0,
              config_digest TEXT,
              gateway_session_id TEXT
            );
            CREATE INDEX IF NOT EXISTS recording_cycles_recorded_at
              ON recording_cycles(recorded_at);
            CREATE TABLE IF NOT EXISTS recording_blocks(
              block_id INTEGER PRIMARY KEY AUTOINCREMENT,
              device_id TEXT NOT NULL,
              sequence INTEGER NOT NULL,
              block_name TEXT NOT NULL,
              address INTEGER,
              count INTEGER,
              recorded_at TEXT NOT NULL,
              request_started_at TEXT,
              response_received_at TEXT,
              outcome TEXT NOT NULL,
              fresh INTEGER NOT NULL,
              error_category TEXT,
              error TEXT,
              raw_words_json TEXT,
              max_age_s REAL,
              age_s REAL,
              observed_sequence INTEGER
            );
            CREATE INDEX IF NOT EXISTS recording_blocks_sequence
              ON recording_blocks(sequence, block_name);
            CREATE INDEX IF NOT EXISTS recording_blocks_time
              ON recording_blocks(device_id, recorded_at);
            CREATE INDEX IF NOT EXISTS recording_blocks_recorded_at
              ON recording_blocks(recorded_at);
            CREATE TABLE IF NOT EXISTS recording_measurements(
              measurement_id INTEGER PRIMARY KEY AUTOINCREMENT,
              device_id TEXT NOT NULL,
              sequence INTEGER NOT NULL,
              block_id INTEGER NOT NULL REFERENCES recording_blocks(block_id),
              name TEXT NOT NULL,
              value REAL,
              unit TEXT,
              recorded_at TEXT NOT NULL,
              quality TEXT NOT NULL,
              outcome TEXT NOT NULL,
              fresh INTEGER NOT NULL,
              error_category TEXT,
              error TEXT,
              semantic_status TEXT,
              sign_status TEXT,
              catalogue_id TEXT,
              catalogue_version TEXT,
              decoder_version TEXT,
              source TEXT NOT NULL DEFAULT 'local_acquisition'
            );
            CREATE INDEX IF NOT EXISTS recording_measurements_channel_time
              ON recording_measurements(device_id, name, recorded_at, measurement_id);
            CREATE INDEX IF NOT EXISTS recording_measurements_time
              ON recording_measurements(device_id, recorded_at, measurement_id);
            CREATE INDEX IF NOT EXISTS recording_measurements_recorded_at
              ON recording_measurements(recorded_at);
            CREATE INDEX IF NOT EXISTS recording_measurements_block
              ON recording_measurements(block_id);
            CREATE TABLE IF NOT EXISTS recording_energy_state(
              device_id TEXT NOT NULL,
              name TEXT NOT NULL,
              value_wh REAL NOT NULL,
              last_sample_at TEXT,
              last_source_value REAL,
              updated_at TEXT NOT NULL,
              PRIMARY KEY(device_id,name)
            );
            """)
            self.db.execute("INSERT OR REPLACE INTO recording_meta(key,value) VALUES('schema',?)",
                            (HISTORY_SCHEMA,))
            self.db.commit()

    @staticmethod
    def _block_raw(block: Mapping[str, Any]) -> list[int] | None:
        raw = block.get("raw_words")
        if not isinstance(raw, list):
            raw = block.get("withheld_raw_words")
        if not isinstance(raw, list):
            return None
        if any(isinstance(word, bool) or not isinstance(word, int) or
               not 0 <= word <= 0xFFFF for word in raw):
            return None
        return list(raw)

    def _selected_fields(self, name: str,
                         decoded: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.selected_channels is None:
            return decoded
        return [item for item in decoded
                if item["name"] in self.selected_channels]

    def _decode_block(self, name: str, raw: list[int]) -> list[dict[str, Any]]:
        decoded = decode_block_fields(
            name, raw, catalogue_id=self.catalogue_id,
            catalogue_version=self.catalogue_version,
            firmware=self.firmware,
            protocol_version=self.protocol_version)
        return self._selected_fields(name, decoded)

    def _null_measurements(self, name: str) -> list[dict[str, Any]]:
        values = null_block_fields(
            name, catalogue_id=self.catalogue_id,
            catalogue_version=self.catalogue_version)
        return self._selected_fields(name, values)

    @staticmethod
    def _signature(block: Mapping[str, Any]) -> tuple[Any, ...]:
        raw = block.get("raw_words")
        if not isinstance(raw, list):
            raw = block.get("withheld_raw_words")
        raw_key = json.dumps(raw, separators=(",", ":")) if isinstance(raw, list) else None
        sequence = block.get("observed_sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            sequence = None
            provenance = block.get("provenance")
            if isinstance(provenance, Mapping):
                candidate = provenance.get("acquisition_sequence")
                if isinstance(candidate, int) and not isinstance(candidate, bool):
                    sequence = candidate
        return (
            sequence,
            block.get("outcome"), bool(block.get("fresh")),
            block.get("request_started_at"), block.get("response_received_at"),
            block.get("error_category"), block.get("error"), raw_key,
        )

    @staticmethod
    def _block_capture_time(block: Any) -> datetime | None:
        if not isinstance(block, Mapping):
            return None
        raw = block.get("response_received_at")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            return _parse_ts(raw)
        except ValueError:
            return None

    def _ensure_cycle(self, *, sequence: int, device_id: str, recorded_at: str,
                      cycle_started_at: str | None = None,
                      cycle_completed_at: str | None = None,
                      communication_outcome: str | None = None,
                      overrun: bool = False, paused: bool = False,
                      config_digest: str | None = None,
                      gateway_session_id: str | None = None) -> None:
        self.db.execute("""INSERT OR IGNORE INTO recording_cycles(
            sequence,device_id,recorded_at,cycle_started_at,cycle_completed_at,
            communication_outcome,overrun,paused_for_ownership,config_digest,
            gateway_session_id) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (sequence, device_id, recorded_at, cycle_started_at, cycle_completed_at,
             communication_outcome, int(bool(overrun)), int(bool(paused)),
             config_digest, gateway_session_id))

    def _record_block_locked(self, *, device_id: str, sequence: int,
                             block_name: str, block: Mapping[str, Any],
                             recorded_at: str, force: bool = False,
                             require_unique_sequence: bool = True) -> bool:
        if block_name not in BLOCK_FIELDS:
            return False
        definition = BLOCK_FIELDS[block_name]
        if self.selected_channels is not None and not any(
                field[0] in self.selected_channels
                for field in definition["fields"]):
            return False
        if require_unique_sequence:
            existing = self.db.execute(
                "SELECT block_id FROM recording_blocks WHERE sequence=? AND block_name=?",
                (sequence, block_name)).fetchone()
            if existing is not None:
                return False
        outcome = str(block.get("outcome") or "unavailable")
        fresh = bool(block.get("fresh"))
        raw = self._block_raw(block)
        quality = "fresh_success" if outcome == "success" and fresh and raw is not None \
            else ("stale" if outcome == "success" or outcome == "stale" else outcome)
        error = block.get("error")
        # Raw block evidence is written before any decode attempt.
        cursor = self.db.execute("""INSERT INTO recording_blocks(
            device_id,sequence,block_name,address,count,recorded_at,
            request_started_at,response_received_at,outcome,fresh,error_category,
            error,raw_words_json,max_age_s,age_s,observed_sequence)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (device_id, sequence, block_name,
             block.get("address", definition["address"]),
             block.get("count", definition["count"]),
             recorded_at, _iso(block.get("request_started_at")),
             _iso(block.get("response_received_at")), outcome, int(fresh),
             block.get("error_category"), error,
             json.dumps(raw, separators=(",", ":")) if raw is not None else None,
             block.get("max_age_s"), block.get("age_s"),
             block.get("observed_sequence")))
        block_id = cursor.lastrowid
        if outcome == "success" and fresh and raw is not None:
            try:
                measurements = self._decode_block(block_name, raw)
            except Exception as exc:
                quality = "decode_error"
                error = f"{type(exc).__name__}: {exc}"
                self.db.execute(
                    "UPDATE recording_blocks SET error=? WHERE block_id=?",
                    (error, block_id))
                measurements = self._null_measurements(block_name)
        else:
            measurements = self._null_measurements(block_name)
        for metric in measurements:
            self.db.execute("""INSERT INTO recording_measurements(
                device_id,sequence,block_id,name,value,unit,recorded_at,quality,
                outcome,fresh,error_category,error,semantic_status,sign_status,
                catalogue_id,catalogue_version,decoder_version,source)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (device_id, sequence, block_id, metric["name"],
                 metric["value"], metric["unit"], recorded_at, quality,
                 outcome, int(fresh), block.get("error_category"), error,
                 metric["semantic_status"], metric["sign_status"],
                 metric["catalogue_id"], metric["catalogue_version"],
                 metric["decoder_version"], "local_acquisition"))
        return True

    def _snapshot_block_values(self, blocks: Mapping[str, Any],
                               block_name: str) -> dict[str, float] | None:
        block = blocks.get(block_name)
        if not isinstance(block, Mapping):
            return None
        if block.get("outcome") != "success" or not block.get("fresh"):
            return None
        raw = self._block_raw(block)
        if raw is None:
            return None
        try:
            return {m["name"]: float(m["value"])
                    for m in decode_block_fields(
                        block_name, raw, catalogue_id=self.catalogue_id,
                        catalogue_version=self.catalogue_version,
                        firmware=self.firmware,
                        protocol_version=self.protocol_version)}
        except Exception:
            return None

    def _update_derived_energy_locked(self, *, device_id: str, sequence: int,
                                      generated: str,
                                      blocks: Mapping[str, Any],
                                      observed_blocks: set[str] | None = None
                                      ) -> int:
        """Maintain bounded local integrated-energy counters from snapshots.

        These are explicitly separate from device-reported energy counters.
        Integration never bridges a missing block or a gap larger than 5 s.
        """
        battery = self._snapshot_block_values(blocks, "battery")
        pv = self._snapshot_block_values(blocks, "pv")
        ac = self._snapshot_block_values(blocks, "ac")
        load = self._snapshot_block_values(blocks, "load_total")
        load_l1 = self._snapshot_block_values(blocks, "load_l1")
        load_l2 = self._snapshot_block_values(blocks, "load_l2")
        load_l3 = self._snapshot_block_values(blocks, "load_l3")
        def block_value(values, name):
            return values.get(name) if values else None
        sources: dict[str, float | None] = {
            "battery1_power": block_value(battery, "battery1_power"),
            "pv1_power": block_value(pv, "pv1_power"),
            "pv2_power": block_value(pv, "pv2_power"),
            "pv_total": (float(pv["pv1_power"]) + float(pv["pv2_power"]))
            if pv and pv.get("pv1_power") is not None and
            pv.get("pv2_power") is not None else None,
            "inverter_active_power_total": block_value(
                ac, "inverter_active_power_total"),
            "pcc_active_power_total": block_value(ac, "pcc_active_power_total"),
            "load_active_power_total": block_value(load, "load_active_power_total"),
            "inverter_active_power_l1": block_value(ac, "inverter_active_power_l1"),
            "inverter_active_power_l2": block_value(ac, "inverter_active_power_l2"),
            "inverter_active_power_l3": block_value(ac, "inverter_active_power_l3"),
            "pcc_active_power_l1": block_value(ac, "pcc_active_power_l1"),
            "pcc_active_power_l2": block_value(ac, "pcc_active_power_l2"),
            "pcc_active_power_l3": block_value(ac, "pcc_active_power_l3"),
            "load_active_power_l1": block_value(load_l1, "load_active_power_l1"),
            "load_active_power_l2": block_value(load_l2, "load_active_power_l2"),
            "load_active_power_l3": block_value(load_l3, "load_active_power_l3"),
        }
        generated_dt = _parse_ts(generated)
        selected_derived = [item for item in DIRECTIONAL_ENERGY_COUNTER_SPECS
                            if self.selected_channels is None or
                            item[0] in self.selected_channels]
        if not selected_derived:
            return 0
        for name, source_name, component, signed in selected_derived:
            block_name = DERIVED_SOURCE_BLOCKS.get(source_name)
            if observed_blocks is not None and block_name not in observed_blocks:
                continue
            row = self.db.execute(
                """SELECT value_wh,last_sample_at,last_source_value
                   FROM recording_energy_state WHERE device_id=? AND name=?""",
                (device_id, name)).fetchone()
            cumulative = float(row["value_wh"]) if row is not None else 0.0
            last_at = _parse_ts(row["last_sample_at"]) \
                if row is not None and row["last_sample_at"] else None
            last_source = float(row["last_source_value"]) \
                if row is not None and row["last_source_value"] is not None else None
            current = sources.get(source_name)
            capture = self._block_capture_time(
                blocks.get(block_name) if block_name is not None else None)
            if current is not None and not signed and float(current) < 0:
                current = None
            if current is not None and capture is None:
                current = None
            sample_dt = (capture if current is not None and capture is not None
                         else generated_dt)
            sample_iso = _iso(sample_dt) or generated
            keep_baseline = False
            if current is not None and last_at is not None and last_source is not None:
                dt = (sample_dt - last_at).total_seconds()
                if dt == 0:
                    # Duplicate/conflicting same timestamp: no energy and no
                    # baseline overwrite (deterministic dedupe/fail-closed).
                    keep_baseline = True
                elif dt < 0:
                    # Clock rollback: never move the continuity baseline
                    # backward or integrate overlapping intervals twice;
                    # retain the covered watermark so the next forward sample
                    # integrates only new time beyond it.
                    keep_baseline = True
                elif dt <= DERIVED_MAX_GAP_S:
                    try:
                        energy = segment_directional_energy_wh(
                            last_source, float(current), dt, signed=signed)
                    except ValueError:
                        energy = None
                    if energy is not None:
                        if component == "positive":
                            cumulative += energy["positive_wh"]
                        elif component == "negative":
                            cumulative += energy["negative_wh"]
                        else:
                            cumulative += energy["net_wh"]
            if current is None:
                new_last_at = None
                new_last_source = None
            elif keep_baseline:
                new_last_at = row["last_sample_at"]
                new_last_source = last_source
            else:
                new_last_at = sample_iso
                new_last_source = float(current)
            self.db.execute(
                """INSERT INTO recording_energy_state(
                       device_id,name,value_wh,last_sample_at,last_source_value,updated_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(device_id,name) DO UPDATE SET
                     value_wh=excluded.value_wh,
                     last_sample_at=excluded.last_sample_at,
                     last_source_value=excluded.last_source_value,
                     updated_at=excluded.updated_at""",
                (device_id, name, cumulative, new_last_at, new_last_source, generated))
        # Emit derived counter samples at most once per minute to keep storage
        # lightweight; state remains cycle-accurate in recording_energy_state.
        last_emit = self.db.execute(
            "SELECT value FROM recording_meta WHERE key=?",
            (f"derived_emit:{device_id}",)).fetchone()
        emit = last_emit is None
        if not emit and last_emit[0]:
            try:
                emit = (generated_dt - _parse_ts(last_emit[0])).total_seconds() \
                    >= DERIVED_EMIT_INTERVAL_S
            except ValueError:
                emit = True
        if not emit:
            return 0
        rows = self.db.execute(
            """SELECT name,value_wh FROM recording_energy_state
               WHERE device_id=? ORDER BY name""", (device_id,)).fetchall()
        selected_names = {item[0] for item in selected_derived}
        rows = [row for row in rows if row["name"] in selected_names]
        if not rows:
            return 0
        cursor = self.db.execute("""INSERT INTO recording_blocks(
            device_id,sequence,block_name,address,count,recorded_at,
            request_started_at,response_received_at,outcome,fresh,error_category,
            error,raw_words_json,max_age_s,age_s,observed_sequence)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (device_id, sequence, "integrated_energy_counters", None,
             len(rows), generated, generated, generated, "derived", 1,
             None, None, None, None, 0.0, sequence))
        block_id = cursor.lastrowid
        for row in rows:
            self.db.execute("""INSERT INTO recording_measurements(
                device_id,sequence,block_id,name,value,unit,recorded_at,quality,
                outcome,fresh,error_category,error,semantic_status,sign_status,
                catalogue_id,catalogue_version,decoder_version,source)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (device_id, sequence, block_id, row["name"],
                 float(row["value_wh"]), "Wh", generated,
                 "derived_integration", "derived", 1, None, None,
                 "calculated", "not_applicable", self.catalogue_id,
                 self.catalogue_version, "ari-sofar-local-recorder/1",
                 "local_acquisition_integration"))
        self.db.execute(
            "INSERT OR REPLACE INTO recording_meta(key,value) VALUES(?,?)",
            (f"derived_emit:{device_id}", generated))
        return len(rows)

    def _over_quota(self) -> bool:
        if self.max_bytes is None:
            return False
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += Path(str(self.path) + suffix).stat().st_size
            except OSError:
                pass
        return total > self.max_bytes

    def record_snapshot(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Persist one existing local snapshot; never performs device I/O."""
        if not isinstance(snapshot, Mapping):
            raise RecorderError("snapshot must be an object")
        sequence = snapshot.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            raise RecorderError("snapshot sequence must be an integer")
        device_id = str(snapshot.get("device_id") or self.device_id)
        generated_raw = snapshot.get("generated_at") or self._now_wall().isoformat()
        generated = _iso(generated_raw) or self._now_wall().isoformat()
        blocks = snapshot.get("blocks")
        if not isinstance(blocks, Mapping):
            raise RecorderError("snapshot blocks must be an object")
        gateway = snapshot.get("gateway") if isinstance(snapshot.get("gateway"), Mapping) else {}
        recorded_blocks = 0
        recorded_measurements = 0
        with self._lock:
            if self._closed:
                raise RecorderError("recorder is closed")
            if self.stopped_reason is not None:
                return {"sequence": sequence, "recorded_blocks": 0,
                        "recorded_measurements": 0,
                        "stopped_reason": self.stopped_reason}
            if self.expires_at is not None and _parse_ts(generated) >= self.expires_at:
                self.stopped_reason = "expired"
                return {"sequence": sequence, "recorded_blocks": 0,
                        "recorded_measurements": 0,
                        "stopped_reason": self.stopped_reason}
            if self._over_quota():
                self.stopped_reason = "quota_exceeded"
                return {"sequence": sequence, "recorded_blocks": 0,
                        "recorded_measurements": 0,
                        "stopped_reason": self.stopped_reason}
            try:
                self._ensure_cycle(
                    sequence=sequence, device_id=device_id, recorded_at=generated,
                    cycle_started_at=_iso(snapshot.get("cycle_started_at")),
                    cycle_completed_at=_iso(snapshot.get("cycle_completed_at")),
                    communication_outcome=snapshot.get("communication_outcome"),
                    overrun=bool(snapshot.get("overrun")),
                    paused=bool(snapshot.get("paused_for_ownership")),
                    config_digest=snapshot.get("config_digest"),
                    gateway_session_id=gateway.get("gateway_session_id"))
                observed_blocks: set[str] = set()
                pending_signatures: dict[str, tuple[Any, ...]] = {}
                with self.db:
                    for block_name in BLOCK_FIELDS:
                        block = blocks.get(block_name)
                        if not isinstance(block, Mapping):
                            continue
                        withheld_reason = pcu_attribution_withheld_reason(
                            snapshot, block_name)
                        if withheld_reason is not None:
                            # Preserve raw block evidence but withhold
                            # selected-module attribution/fresh success.
                            withheld_raw = (
                                block.get("withheld_raw_words")
                                if isinstance(block.get("withheld_raw_words"), list)
                                else block.get("raw_words"))
                            effective_block = dict(block)
                            effective_block.update({
                                "outcome": "attribution_withheld",
                                "fresh": False,
                                "raw_words": (
                                    list(withheld_raw)
                                    if isinstance(withheld_raw, list) else None),
                                "error_category": "attribution_withheld",
                                "error": withheld_reason,
                            })
                        else:
                            effective_block = block
                        sig = self._signature(effective_block)
                        if self._last_block_signature.get(block_name) == sig:
                            continue
                        block_recorded_at = generated
                        if effective_block.get("outcome") == "success" and \
                                effective_block.get("fresh") is True:
                            capture = self._block_capture_time(effective_block)
                            if capture is not None:
                                block_recorded_at = _iso(capture) or generated
                        inserted = self._record_block_locked(
                            device_id=device_id, sequence=sequence,
                            block_name=block_name, block=effective_block,
                            recorded_at=block_recorded_at)
                        observed_blocks.add(block_name)
                        pending_signatures[block_name] = sig
                        if inserted:
                            recorded_blocks += 1
                            recorded_measurements += len(BLOCK_FIELDS[block_name]["fields"])
                    derived_blocks = blocks
                    if snapshot.get("paused_for_ownership") or \
                            snapshot.get("communication_outcome") == "paused_for_ownership":
                        derived_blocks = {}
                    derived = self._update_derived_energy_locked(
                        device_id=device_id, sequence=sequence,
                        generated=generated, blocks=derived_blocks,
                        observed_blocks=(observed_blocks
                                         if derived_blocks else None))
                    if derived:
                        recorded_blocks += 1
                        recorded_measurements += derived
                # Update in-memory signatures only after the SQLite transaction
                # committed; a rolled-back transaction must be retried later.
                self._last_block_signature.update(pending_signatures)
                self._last_error = None
                self._maybe_prune()
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise
        return {"sequence": sequence, "recorded_blocks": recorded_blocks,
                "recorded_measurements": recorded_measurements}

    def record_on_demand_result(self, result: Mapping[str, Any]) -> dict[str, Any]:
        """Record a successful existing on-demand read only when it is a
        tracked reviewed block (e.g. Workstation energy-statistics requests).

        This method never issues a request; it only taps a response already
        produced by the owner's existing read proxy.
        """
        if not isinstance(result, Mapping) or result.get("request_status") != "success":
            return {"recorded_blocks": 0, "recorded_measurements": 0}
        address = result.get("address")
        quantity = result.get("quantity")
        if not isinstance(address, int) or not isinstance(quantity, int):
            return {"recorded_blocks": 0, "recorded_measurements": 0}
        block_name = BLOCK_BY_RANGE.get((address, quantity))
        if block_name is None:
            return {"recorded_blocks": 0, "recorded_measurements": 0}
        raw = result.get("raw_words")
        if not isinstance(raw, list):
            return {"recorded_blocks": 0, "recorded_measurements": 0}
        sequence = result.get("snapshot_sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            sequence = 0
        response_at = _iso(result.get("response_received_at")) or self._now_wall().isoformat()
        request_at = _iso(result.get("request_started_at"))
        provenance = result.get("provenance") if isinstance(result.get("provenance"), Mapping) else {}
        config_digest = provenance.get("config_digest")
        with self._lock:
            if self._closed or self.stopped_reason is not None:
                return {"recorded_blocks": 0, "recorded_measurements": 0}
            if self.expires_at is not None and self._now_wall() >= self.expires_at:
                self.stopped_reason = "expired"
                return {"recorded_blocks": 0, "recorded_measurements": 0}
            if self._over_quota():
                self.stopped_reason = "quota_exceeded"
                return {"recorded_blocks": 0, "recorded_measurements": 0}
            try:
                with self.db:
                    if not self.db.execute(
                            "SELECT 1 FROM recording_cycles WHERE sequence=?",
                            (sequence,)).fetchone():
                        self._ensure_cycle(
                            sequence=sequence, device_id=self.device_id,
                            recorded_at=response_at, cycle_started_at=request_at,
                            cycle_completed_at=response_at,
                            communication_outcome="success",
                            config_digest=config_digest)
                    block = {
                        "name": block_name, "address": address,
                        "count": quantity, "outcome": "success", "fresh": True,
                        "raw_words": list(raw),
                        "request_started_at": request_at,
                        "response_received_at": response_at,
                        "latency_ms": result.get("latency_ms"),
                        "error": None, "error_category": None,
                        "observed_sequence": sequence,
                    }
                    inserted = self._record_block_locked(
                        device_id=self.device_id, sequence=sequence,
                        block_name=block_name, block=block,
                        recorded_at=response_at, force=True,
                        require_unique_sequence=False)
                    self._maybe_prune()
                self._last_error = None
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                return {"recorded_blocks": 0, "recorded_measurements": 0,
                        "error": self._last_error}
        return {"recorded_blocks": int(inserted),
                "recorded_measurements": len(BLOCK_FIELDS[block_name]["fields"]) if inserted else 0}

    def _maybe_prune(self) -> None:
        now = self._clock()
        if self._last_prune_mono is not None and \
                now - self._last_prune_mono < self.prune_interval_s:
            return
        self.prune()

    def prune(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Enforce rolling time and maximum-row retention bounds."""
        with self._lock:
            if self._closed:
                return {"deleted_measurements": 0, "deleted_blocks": 0,
                        "deleted_cycles": 0}
            current = now or self._now_wall()
            if current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            cutoff = (current.astimezone(timezone.utc) -
                      timedelta(hours=self.retention_hours)).isoformat()
            deleted_m = deleted_b = deleted_c = 0
            try:
                with self.db:
                    cur = self.db.execute(
                        "DELETE FROM recording_measurements WHERE recorded_at < ?",
                        (cutoff,))
                    deleted_m += cur.rowcount if cur.rowcount > 0 else 0
                    cur = self.db.execute(
                        "DELETE FROM recording_blocks WHERE recorded_at < ?",
                        (cutoff,))
                    deleted_b += cur.rowcount if cur.rowcount > 0 else 0
                    cur = self.db.execute(
                        "DELETE FROM recording_cycles WHERE recorded_at < ?",
                        (cutoff,))
                    deleted_c += cur.rowcount if cur.rowcount > 0 else 0
                    # Enforce strict measurement row cap (oldest rows first).
                    count = self.db.execute(
                        "SELECT count(*) FROM recording_measurements").fetchone()[0]
                    if count > self.max_rows:
                        threshold = self.db.execute(
                            """SELECT measurement_id FROM recording_measurements
                               ORDER BY measurement_id DESC LIMIT 1 OFFSET ?""",
                            (self.max_rows - 1,)).fetchone()
                        if threshold is not None:
                            cur = self.db.execute(
                                "DELETE FROM recording_measurements WHERE measurement_id < ?",
                                (threshold[0],))
                            deleted_m += cur.rowcount if cur.rowcount > 0 else 0
                    cur = self.db.execute(
                        """DELETE FROM recording_blocks WHERE block_id NOT IN
                           (SELECT DISTINCT block_id FROM recording_measurements)""")
                    deleted_b += cur.rowcount if cur.rowcount > 0 else 0
                    cur = self.db.execute(
                        """DELETE FROM recording_cycles WHERE sequence NOT IN
                           (SELECT DISTINCT sequence FROM recording_blocks)""")
                    deleted_c += cur.rowcount if cur.rowcount > 0 else 0
                    self.db.execute(
                        "INSERT OR REPLACE INTO recording_meta(key,value) VALUES('last_prune_at',?)",
                        (current.astimezone(timezone.utc).isoformat(),))
                try:
                    self.db.execute("PRAGMA incremental_vacuum(256)")
                except sqlite3.Error:
                    pass
                self._last_prune_mono = self._clock()
                self._last_prune_at = current.astimezone(timezone.utc).isoformat()
                self._prune_count += 1
            except sqlite3.Error as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
            return {"deleted_measurements": deleted_m, "deleted_blocks": deleted_b,
                    "deleted_cycles": deleted_c, "cutoff": cutoff}

    def query_history(self, *, start: str | datetime | None = None,
                      end: str | datetime | None = None,
                      channels: Iterable[str] | None = None,
                      limit: int = DEFAULT_HISTORY_LIMIT,
                      after: int | None = None,
                      include_raw: bool = False) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or \
                not 1 <= limit <= MAX_HISTORY_LIMIT:
            raise ValueError(f"limit must be 1..{MAX_HISTORY_LIMIT}")
        if after is not None and (isinstance(after, bool) or
                                  not isinstance(after, int) or after < 0):
            raise ValueError("after must be a non-negative integer")
        end_dt = _parse_ts(end) if end is not None else self._now_wall()
        start_dt = _parse_ts(start) if start is not None else end_dt - timedelta(hours=1)
        if start_dt > end_dt:
            raise ValueError("start must not exceed end")
        channel_list = None
        if channels is not None:
            if isinstance(channels, str):
                channels = [channels]
            channel_list = []
            for item in channels:
                if not isinstance(item, str) or not item.strip():
                    raise ValueError("channel must be a non-empty string")
                for part in item.split(","):
                    name = part.strip()
                    if not name:
                        continue
                    if not is_known_channel(name):
                        raise ValueError(f"unknown channel: {name}")
                    if name not in channel_list:
                        channel_list.append(name)
            if not channel_list:
                channel_list = None
        where = ["m.device_id=?", "m.recorded_at>=?", "m.recorded_at<=?"]
        params: list[Any] = [self.device_id, start_dt.isoformat(), end_dt.isoformat()]
        if channel_list:
            where.append("m.name IN (" + ",".join("?" for _ in channel_list) + ")")
            params.extend(channel_list)
        select_sql = """SELECT m.measurement_id,m.sequence,m.name,m.value,m.unit,m.recorded_at,
                        m.quality,m.outcome,m.fresh,m.error_category,m.error,
                        m.semantic_status,m.sign_status,m.catalogue_id,
                        m.catalogue_version,m.decoder_version,m.source,
                        b.block_name,b.request_started_at,b.response_received_at,
                        b.raw_words_json
                 FROM recording_measurements m
                 JOIN recording_blocks b ON b.block_id=m.block_id
                 WHERE """
        order_sql = """
                 ORDER BY m.recorded_at ASC, m.measurement_id ASC LIMIT ?"""
        with self._lock:
            if self._closed:
                raise RecorderError("recorder is closed")
            if after is not None:
                cursor_row = self.db.execute(
                    """SELECT recorded_at FROM recording_measurements
                       WHERE measurement_id=? AND device_id=?""",
                    (after, self.device_id)).fetchone()
                if cursor_row is not None:
                    cursor_at = cursor_row["recorded_at"]
                    where.append(
                        "(m.recorded_at>? OR (m.recorded_at=? "
                        "AND m.measurement_id>?))")
                    params.extend([cursor_at, cursor_at, after])
                else:
                    where.append("m.measurement_id>?")
                    params.append(after)
            sql = select_sql + " AND ".join(where) + order_sql
            params.append(limit + 1)
            rows = self.db.execute(sql, params).fetchall()
        has_more = len(rows) > limit
        if has_more:
            rows = rows[:limit]
        samples = []
        for row in rows:
            unit = row["unit"]
            original_unit = unit
            legacy_unit_row = False
            unit_status = None
            if row["name"] == "bms_realtime_capacity":
                if unit != "raw":
                    unit = "raw"
                    legacy_unit_row = True
                unit_status = "unresolved"
            record = {
                "measurement_id": row["measurement_id"],
                "sequence": row["sequence"],
                "name": row["name"],
                "value": row["value"],
                "unit": unit,
                "original_unit": original_unit,
                "unit_status": unit_status,
                "legacy_unit_row": legacy_unit_row,
                "recorded_at": row["recorded_at"],
                "request_started_at": row["request_started_at"],
                "response_received_at": row["response_received_at"],
                "block_name": row["block_name"],
                "quality": row["quality"],
                "outcome": row["outcome"],
                "fresh": bool(row["fresh"]),
                "error_category": row["error_category"],
                "error": row["error"],
                "semantic_status": row["semantic_status"],
                "sign_status": row["sign_status"],
                "catalogue_id": row["catalogue_id"],
                "catalogue_version": row["catalogue_version"],
                "decoder_version": row["decoder_version"],
                "source": row["source"],
            }
            if include_raw:
                try:
                    record["raw_words"] = json.loads(row["raw_words_json"]) \
                        if row["raw_words_json"] else None
                except ValueError:
                    record["raw_words"] = None
            samples.append(record)
        last_id = samples[-1]["measurement_id"] if samples else after
        status = self.status()
        return {
            "contract": HISTORY_CONTRACT,
            "read_only": True,
            "physical_write_capability": False,
            "device_id": self.device_id,
            "enabled": True,
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
            "channels": channel_list,
            "limit": limit,
            "after": after,
            "next_after": last_id if has_more else None,
            "has_more": has_more,
            "count": len(samples),
            "samples": samples,
            "retention": {
                "retention_hours": self.retention_hours,
                "max_rows": self.max_rows,
                "prune_interval_s": self.prune_interval_s,
            },
            "storage": {
                "path_name": self.path.name,
                "db_bytes": status["db_bytes"],
                "measurement_rows": status["measurement_rows"],
                "block_rows": status["block_rows"],
                "cycle_rows": status["cycle_rows"],
                "oldest_recorded_at": status["oldest_recorded_at"],
                "newest_recorded_at": status["newest_recorded_at"],
                "last_prune_at": status["last_prune_at"],
            },
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                return {
                    "enabled": True, "closed": True, "path_name": self.path.name,
                    "measurement_rows": None, "block_rows": None,
                    "cycle_rows": None, "db_bytes": None,
                    "oldest_recorded_at": None, "newest_recorded_at": None,
                    "last_prune_at": self._last_prune_at,
                    "prune_count": self._prune_count,
                    "last_error": self._last_error,
                }
            try:
                m_rows = self.db.execute(
                    "SELECT count(*) FROM recording_measurements").fetchone()[0]
                b_rows = self.db.execute(
                    "SELECT count(*) FROM recording_blocks").fetchone()[0]
                c_rows = self.db.execute(
                    "SELECT count(*) FROM recording_cycles").fetchone()[0]
                bounds = self.db.execute(
                    "SELECT min(recorded_at), max(recorded_at) FROM recording_measurements"
                ).fetchone()
            except sqlite3.Error as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                m_rows = b_rows = c_rows = None
                bounds = (None, None)
            db_bytes = None
            try:
                db_bytes = self.path.stat().st_size
                for suffix in ("-wal", "-shm"):
                    side = Path(str(self.path) + suffix)
                    if side.exists():
                        db_bytes += side.stat().st_size
            except OSError:
                pass
            return {
                "enabled": True,
                "closed": False,
                "path_name": self.path.name,
                "retention_hours": self.retention_hours,
                "max_rows": self.max_rows,
                "prune_interval_s": self.prune_interval_s,
                "measurement_rows": m_rows,
                "block_rows": b_rows,
                "cycle_rows": c_rows,
                "db_bytes": db_bytes,
                "oldest_recorded_at": bounds[0],
                "newest_recorded_at": bounds[1],
                "last_prune_at": self._last_prune_at,
                "prune_count": self._prune_count,
                "last_error": self._last_error,
                "selected_channels": (sorted(self.selected_channels)
                                      if self.selected_channels is not None else None),
                "expires_at": (self.expires_at.isoformat()
                               if self.expires_at is not None else None),
                "max_bytes": self.max_bytes,
                "stopped_reason": self.stopped_reason,
                "read_only_source": True,
                "physical_write_capability": False,
            }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.db.commit()
            except sqlite3.Error:
                pass
            secure_sqlite_files(self.path)
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            secure_sqlite_files(self.path)
