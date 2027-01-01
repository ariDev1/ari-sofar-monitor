"""RAM-first ARI runtime: bounded live history, energy summaries and events.

The acquisition/regulation path only updates in-memory state and enqueues
bounded work.  SQLite summaries, session capture and checkpoint/event file
writes are performed by one background writer so disk latency never blocks
acquisition or control.
"""
from __future__ import annotations

from collections import deque
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import sqlite3
import threading
import time
import uuid
from typing import Any, Callable, Iterable, Mapping

from ..storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
    read_only_sqlite_unavailable_reason,
)
from ..private_fs import (ensure_private_dir, ensure_private_parent,
                          secure_sqlite_files)
from ..bms_telemetry import (
    BMS_LOCAL_HISTORY_CHANNELS,
    BMS_SCALING_PROFILE_DOCUMENTED_BASELINE,
    BMS_SCALING_PROVENANCE_AMBIGUOUS_GLOBAL,
    BMS_SCALING_PROVENANCE_AMBIGUOUS_MISSING,
    BMS_SCALING_PROVENANCE_AMBIGUOUS_MIXED,
    BMS_SCALING_PROVENANCE_DERIVED,
    BMS_SCALING_PROVENANCE_DOCUMENTED,
    BMS_SCALING_PROVENANCE_FIRMWARE,
    BMS_SCALING_PROVENANCE_LEGACY,
    resolve_profile as resolve_bms_profile,
)
from ..energy_accounting import (
    CHANNEL_ENERGY_COUNTERS, DIRECTIONAL_DEFINITION, INTERVAL_SEMANTICS,
    SOURCE_CONVENTIONS, directional_metadata, segment_directional_energy_wh,
    source_convention,
)
from .compact_raw import (
    CompactRawCycle, CompactRawObservation, compact_observation,
    pack_raw_words, unpack_raw_words,
)
from .recorder import (
    ALL_CHANNELS, BLOCK_FIELDS, DEFAULT_HISTORY_LIMIT, DERIVED_COUNTER_NAMES,
    DERIVED_ENERGY_COUNTERS, DIRECTIONAL_ENERGY_COUNTER_SPECS,
    HISTORY_CONTRACT, MAX_HISTORY_LIMIT, RAW_HISTORY_CONTRACT,
    LocalAcquisitionRecorder, PCU_ENERGY_KINDS, decode_block_fields,
    is_known_channel, null_block_fields, pcu_attribution_withheld_reason,
    pcu_energy_channel, pcu_energy_module_id,
)

SUMMARY_CONTRACT = "ari_sofar_compact_summaries_v1"
DEFAULT_HISTORY_SECONDS = 900.0
DEFAULT_RAW_HISTORY_SECONDS = 3600.0
DEFAULT_MINUTE_RETENTION_DAYS = 7
DEFAULT_HOUR_RETENTION_DAYS = 730
DEFAULT_DAY_RETENTION_DAYS = 3650
DEFAULT_ENERGY_CHECKPOINT_S = 60.0
DEFAULT_SESSION_DURATION_S = 600.0
DEFAULT_SESSION_MAX_DURATION_S = 3600.0
DEFAULT_SESSION_MAX_BYTES = 64 * 1024 * 1024

# Deliberately small set of channels persisted at minute/hour/day resolution.
# Raw measurements remain in the 15-minute RAM ring and in explicit sessions.
SUMMARY_CHANNELS = (
    "battery1_voltage", "battery1_current", "battery1_power",
    "battery1_temperature", "battery1_soc", "battery1_soh",
    "bms_realtime_capacity", "bms_total_voltage", "bms_total_current",
    "bms_cell_average_temperature", "bms_soc", "bms_soh",
    "pv1_power", "pv2_power", "pcc_active_power_total",
    "pcc_reactive_power_total", "inverter_active_power_total",
    "inverter_reactive_power_total", "load_active_power_total",
    "ac_frequency", "dc_bus_voltage", "inverter_operating_state",
)
SUMMARY_CHANNELS = tuple(dict.fromkeys(
    SUMMARY_CHANNELS + DERIVED_COUNTER_NAMES))
PCU_ENERGY_MAX_GAP_S = 65.0
ENERGY_CHECKPOINT_SCHEMA_V1 = "ari_sofar_energy_checkpoint_v1"
ENERGY_CHECKPOINT_SCHEMA_V2 = "ari_sofar_energy_checkpoint_v2"
ENERGY_CHECKPOINT_VERSION = 2
SUMMARY_SCHEMA_VERSION = "2"
SUMMARY_BMS_NULL_PROVENANCE_KEY = "bms_scaling_null_row_provenance"
SUMMARY_BMS_NULL_PROVENANCE_NONE = "none"
SUMMARY_BMS_NULL_PROVENANCE_LEGACY = BMS_SCALING_PROVENANCE_LEGACY
SUMMARY_BMS_NULL_PROVENANCE_AMBIGUOUS = BMS_SCALING_PROVENANCE_AMBIGUOUS_GLOBAL
ENERGY_SUMMARY_INTEGRATION_BASIS = (
    "exact_piecewise_linear_directional_summary_with_sample_interval_bounds")
NORMAL_ENERGY_MAX_GAP_S = 5.0
DEFAULT_BMS_SUMMARY_CADENCE_S = 5.0
SUMMARY_COVERAGE_JITTER_FRACTION = 0.25
_MAX_FINALIZED_FRAME_TOMBSTONES = 1024

_CHANNEL_BLOCK = {
    field[0]: (block_name, field[4])
    for block_name, definition in BLOCK_FIELDS.items()
    for field in definition["fields"]
}
_CHANNEL_UNIT = {name: unit for name, (_block, unit) in _CHANNEL_BLOCK.items()}
for _counter_name in DERIVED_COUNTER_NAMES:
    _CHANNEL_UNIT[_counter_name] = "Wh"
_CHANNEL_SOURCE_SIGNED = {
    channel: bool(metadata.get("signed"))
    for channel, metadata in SOURCE_CONVENTIONS.items()
}
_CHANNEL_SOURCE_SIGNED["pv_total"] = False
_CHANNEL_SOURCE_SIGNED["pcu_selected_lv_power_w"] = True

_NOTABLE_RAW_BLOCKS = frozenset({
    "fault_words_1_18", "fault_words_19_30", "bms_realtime", "bms_alarms",
    "energy_storage_mode", "passive_timeout_action", "passive_schedule",
    "battery_current_limits", "realtime_sysinfo_mask", "battery_totals_mask",
    "bms_system_mask", "remote_control_mask", "remote3_mask",
})

_MAX_RING_RAW_CYCLES = 3660  # safety cap for 60-minute 1 Hz raw retention (+1 min margin)
_ESSENTIAL_BLOCK_NAMES = frozenset({
    "ac", "pv", "battery", "load_mask", "load_total", "load_l1", "load_l2",
    "load_l3",
})
_RAW_HISTORY_BLOCK_NAMES = frozenset({"ac", "pv", "state"})
_RAW_HISTORY_BLOCKS = _RAW_HISTORY_BLOCK_NAMES


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        return _utc(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp is required")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _maybe_ts(value: Any) -> datetime | None:
    try:
        return _parse_ts(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _iso(value: datetime) -> str:
    return _utc(value).isoformat()


def _finite(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _finite_number(value: Any) -> float | None:
    return float(value) if _finite(value) else None


def _block_raw_signature(block: Mapping[str, Any]) -> str | None:
    raw = block.get("raw_words")
    if not isinstance(raw, list):
        raw = block.get("withheld_raw_words")
    return (json.dumps(raw, separators=(",", ":"), ensure_ascii=True)
            if isinstance(raw, list) else None)


def _block_observation_key(block: Any) -> str:
    """Stable identity for one original block observation/cached state."""
    if not isinstance(block, Mapping):
        return "absent"
    sequence = block.get("observed_sequence")
    if isinstance(sequence, bool) or not isinstance(sequence, int):
        sequence = None
        provenance = block.get("provenance")
        if isinstance(provenance, Mapping):
            candidate = provenance.get("acquisition_sequence")
            if isinstance(candidate, int) and not isinstance(candidate, bool):
                sequence = candidate
    payload = [
        sequence,
        block.get("request_started_at"),
        block.get("response_received_at"),
        block.get("outcome"),
        bool(block.get("fresh")),
        block.get("error_category"),
        _block_raw_signature(block),
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"),
                   ensure_ascii=True).encode("utf-8")).hexdigest()


def _block_capture_time(block: Any) -> datetime | None:
    if not isinstance(block, Mapping):
        return None
    return _maybe_ts(block.get("response_received_at"))


def _energy_source_block(source_name: str) -> str | None:
    if source_name == "pv_total":
        return "pv"
    entry = _CHANNEL_BLOCK.get(source_name)
    return entry[0] if entry is not None else None


def _validate_history_args(*, start: Any = None, end: Any = None,
                           channels: Any = None, limit: int = DEFAULT_HISTORY_LIMIT,
                           after: int | None = None):
    if limit < 1 or limit > MAX_HISTORY_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_HISTORY_LIMIT}")
    end_dt = _parse_ts(end) if end is not None else datetime.now(timezone.utc)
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
    if after is not None and (isinstance(after, bool) or not isinstance(after, int)
                              or after < 0):
        raise ValueError("after must be a non-negative integer")
    return start_dt, end_dt, channel_list, after


def _validate_raw_history_args(*, start: Any = None, end: Any = None,
                               blocks: Any = None,
                               limit: int = DEFAULT_HISTORY_LIMIT,
                               after: int | None = None):
    if limit < 1 or limit > MAX_HISTORY_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_HISTORY_LIMIT}")
    end_dt = _parse_ts(end) if end is not None else datetime.now(timezone.utc)
    start_dt = _parse_ts(start) if start is not None else end_dt - timedelta(hours=1)
    if start_dt > end_dt:
        raise ValueError("start must not exceed end")
    if end_dt - start_dt > timedelta(seconds=3660):
        raise ValueError("raw history window must be no longer than 60 minutes")
    if blocks is None:
        block_list = ["ac", "pv"]
    else:
        if isinstance(blocks, str):
            blocks = [blocks]
        block_list = []
        for item in blocks:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("block must be a non-empty string")
            for part in item.split(","):
                name = part.strip()
                if not name:
                    continue
                if name not in _RAW_HISTORY_BLOCKS:
                    raise ValueError(f"unknown raw history block: {name}")
                if name not in block_list:
                    block_list.append(name)
        if not block_list:
            raise ValueError("at least one raw history block is required")
    if after is not None and (isinstance(after, bool) or not isinstance(after, int)
                              or after < 0):
        raise ValueError("after must be a non-negative integer")
    return start_dt, end_dt, block_list, after


class RamHistory:
    """Bounded decoded history plus compact 60-minute raw block provenance."""

    def __init__(self, *, history_seconds: float = DEFAULT_HISTORY_SECONDS,
                 raw_history_seconds: float = DEFAULT_RAW_HISTORY_SECONDS,
                 max_raw_cycles: int = _MAX_RING_RAW_CYCLES,
                 max_samples: int = 250_000):
        self.history_seconds = float(history_seconds)
        self.raw_history_seconds = float(raw_history_seconds)
        self.max_raw_cycles = max(1, int(max_raw_cycles))
        self.max_samples = int(max_samples)
        self._lock = threading.RLock()
        self._cycles: deque[dict[str, Any]] = deque()
        # sequence -> CompactRawCycle(records, generated_at_epoch)
        self._raw_blocks: dict[int, CompactRawCycle] = {}
        self._raw_order: deque[int] = deque()
        self._next_measurement_id = 1
        self._next_raw_block_id = 1
        self._sample_count = 0
        self._block_count = 0

    def _evict_raw_cycles(self, cutoff_epoch: float) -> None:
        while self._raw_order:
            over_count = len(self._raw_order) > self.max_raw_cycles
            old = self._raw_order[0]
            cycle = self._raw_blocks.get(old)
            too_old = cycle is not None and cycle.generated_at < cutoff_epoch
            if not (over_count or too_old):
                break
            self._raw_order.popleft()
            evicted = self._raw_blocks.pop(old, None)
            if evicted is not None:
                self._block_count -= len(evicted.records)

    def add_snapshot(self, snapshot: Mapping[str, Any],
                     samples: list[dict[str, Any]],
                     generated: datetime,
                     blocks_raw: Mapping[str, list[int] | None]) -> None:
        with self._lock:
            sequence = int(snapshot.get("sequence") or 0)
            new_entries = []
            for item in samples:
                sample = dict(item)
                sample["measurement_id"] = self._next_measurement_id
                self._next_measurement_id += 1
                sample["sequence"] = sequence
                sample_at = _maybe_ts(sample.get("recorded_at")) or generated
                sample["recorded_at"] = _iso(sample_at)
                sample["device_id"] = str(snapshot.get("device_id") or "")
                new_entries.append({
                    "at": sample_at,
                    "sample": sample,
                })
            if new_entries:
                new_entries.sort(key=lambda entry: (
                    entry["at"], entry["sample"]["measurement_id"]))
                if not self._cycles or \
                        new_entries[0]["at"] >= self._cycles[-1]["at"]:
                    self._cycles.extend(new_entries)
                else:
                    merged = list(self._cycles) + new_entries
                    merged.sort(key=lambda entry: (
                        entry["at"], entry["sample"]["measurement_id"]))
                    self._cycles = deque(merged)
                self._sample_count += len(new_entries)
            self._block_count += len(blocks_raw)
            if blocks_raw:
                raw_records: dict[str, Any] = {}
                provenance_pool: dict[Any, Any] = {}
                string_pool: dict[str, str] = {}
                for name, value in blocks_raw.items():
                    if isinstance(value, Mapping):
                        raw_id = self._next_raw_block_id
                        self._next_raw_block_id += 1
                        recorded_raw = (
                            value.get("recorded_at") or
                            value.get("response_received_at") or
                            value.get("request_started_at"))
                        recorded_at = _maybe_ts(recorded_raw)
                        time_iso = _iso(recorded_at) if recorded_at else None
                        raw_records[name] = compact_observation(
                            name, value, raw_block_id=raw_id,
                            time_iso=time_iso,
                            provenance_pool=provenance_pool,
                            string_pool=string_pool)
                    else:
                        # Non-AC/PV/state blocks retain only packed raw words
                        # for include_raw provenance.
                        raw_records[name] = pack_raw_words(
                            value if isinstance(value, list) else None)
                self._raw_blocks[sequence] = CompactRawCycle(
                    raw_records, _utc(generated).timestamp())
                self._raw_order.append(sequence)
            self._evict_raw_cycles(
                _utc(generated).timestamp() - self.raw_history_seconds)
            cutoff = generated - timedelta(seconds=self.history_seconds)
            while self._cycles and (self._cycles[0]["at"] < cutoff or
                                    self._sample_count > self.max_samples):
                self._cycles.popleft()
                self._sample_count -= 1

    def query(self, *, start: datetime, end: datetime,
              channels: list[str] | None, limit: int,
              after: int | None, include_raw: bool) -> dict[str, Any]:
        with self._lock:
            cursor_at = None
            if after is not None:
                for entry in self._cycles:
                    if entry["sample"]["measurement_id"] == after:
                        cursor_at = entry["at"]
                        break
            rows = []
            for entry in self._cycles:
                sample = entry["sample"]
                recorded = entry["at"]
                measurement_id = sample["measurement_id"]
                if recorded < start or recorded > end:
                    continue
                if channels is not None and sample["name"] not in channels:
                    continue
                if after is not None:
                    if cursor_at is not None:
                        if (recorded, measurement_id) <= (cursor_at, after):
                            continue
                    elif measurement_id <= after:
                        continue
                item = dict(sample)
                if include_raw:
                    cycle = self._raw_blocks.get(item.get("sequence"))
                    record = (cycle.records.get(item.get("block_name"))
                              if cycle is not None else None)
                    if isinstance(record, CompactRawObservation):
                        item["raw_words"] = unpack_raw_words(record.raw_words)
                    elif isinstance(record, (bytes, tuple, list)):
                        item["raw_words"] = unpack_raw_words(record)
                    else:
                        item["raw_words"] = None
                else:
                    item.pop("raw_words", None)
                rows.append((recorded, measurement_id, item))
            rows.sort(key=lambda entry: (entry[0], entry[1]))
            page = [item for _recorded, _mid, item in rows[:limit + 1]]
            has_more = len(page) > limit
            page = page[:limit]
        return {
            "samples": page, "has_more": has_more,
            "oldest_id": page[0]["measurement_id"] if page else None,
            "newest_id": page[-1]["measurement_id"] if page else None,
            "next_after": page[-1]["measurement_id"] if has_more and page else None,
        }

    def query_raw_blocks(self, *, blocks: list[str], start: datetime,
                         end: datetime, limit: int,
                         after: int | None) -> dict[str, Any]:
        """Page retained raw block observations directly (not decoded cycles).

        Enumerating the compact raw-block chronology rather than the decoded
        sample ring is essential when raw retention and decoded retention
        differ.  Every observation keeps its block timestamp, outcome,
        catalogue/provenance metadata and original raw words or explicit
        missingness.  Locking is limited to collecting references; materialising
        page dicts and serialization happen outside the ring/acquisition locks.
        """
        block_set = set(blocks)
        start_iso = _iso(start)
        end_iso = _iso(end)
        with self._lock:
            selected: list[tuple[str, int, CompactRawObservation]] = []
            oldest_iso: str | None = None
            newest_iso: str | None = None
            total = 0
            for sequence in self._raw_order:
                cycle = self._raw_blocks.get(sequence)
                if cycle is None:
                    continue
                for name, record in cycle.records.items():
                    if name not in block_set or not isinstance(
                            record, CompactRawObservation):
                        continue
                    total += 1
                    recorded = record.recorded_time_key() or start_iso
                    if oldest_iso is None or recorded < oldest_iso:
                        oldest_iso = recorded
                    if newest_iso is None or recorded > newest_iso:
                        newest_iso = recorded
                    raw_id = record.raw_block_id
                    if not isinstance(raw_id, int) or isinstance(raw_id, bool):
                        raw_id = 0
                    if after is not None and raw_id <= after:
                        continue
                    if recorded < start_iso or recorded > end_iso:
                        continue
                    selected.append((recorded, raw_id, record))
            selected.sort(key=lambda item: (item[0], item[1]))
            page_items = selected[:limit + 1]
            has_more = len(page_items) > limit
            page_items = page_items[:limit]
        observations = [record.as_dict() for _recorded, _raw_id, record in page_items]
        return {
            "observations": observations,
            "has_more": has_more,
            "oldest_id": observations[0]["raw_block_id"] if observations else None,
            "newest_id": observations[-1]["raw_block_id"] if observations else None,
            "next_after": (observations[-1]["raw_block_id"]
                           if has_more and observations else None),
            "oldest_available_at": oldest_iso,
            "newest_available_at": newest_iso,
            "available_observations": total,
            "maximum_raw_cycles": self.max_raw_cycles,
        }

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        with self._lock:
            oldest = self._cycles[0]["at"] if self._cycles else None
            newest = self._cycles[-1]["at"] if self._cycles else None
            return {
                "enabled": True,
                "history_seconds": self.history_seconds,
                "measurement_rows": self._sample_count,
                "block_rows": self._block_count,
                "oldest_recorded_at": _iso(oldest) if oldest is not None else None,
                "newest_recorded_at": _iso(newest) if newest is not None else None,
                "db_bytes": 0,
                "in_memory": True,
            }


class ChangeDetector:
    """Emits transitions only; unchanged polls and routine values are ignored."""

    def __init__(self):
        self._blocks: dict[str, tuple[Any, ...]] = {}
        self._values: dict[str, Any] = {}
        self._seen_cycle = False

    def detect(self, snapshot: Mapping[str, Any],
               samples: list[dict[str, Any]], generated: datetime) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        blocks = snapshot.get("blocks") or {}
        cycle_first = not self._seen_cycle
        self._seen_cycle = True
        by_name = {}
        for sample in samples:
            if sample.get("name") and sample.get("value") is not None:
                by_name[sample["name"]] = sample
        for name, block in blocks.items():
            if not isinstance(block, Mapping):
                continue
            common = {
                "device_id": snapshot.get("device_id"),
                "snapshot_sequence": snapshot.get("sequence"),
                "generated_at": _iso(generated),
                "block": name,
                "address": block.get("address"),
                "count": block.get("count"),
                "request_started_at": block.get("request_started_at"),
                "response_received_at": block.get("response_received_at"),
                "acquisition_provenance": block.get("provenance"),
            }
            state = (block.get("outcome"), bool(block.get("fresh")),
                     block.get("error_category"))
            previous = self._blocks.get(name)
            if previous is not None and previous != state:
                initial_acquisition = (
                    previous[0] in ("not_acquired", "missing") and
                    state[0] == "success" and state[1])
                if not initial_acquisition:
                    events.append({
                        "event": "block_communication_changed",
                        "severity": "warning" if state[0] != "success" or not state[1] else "info",
                        "details": {
                            **common,
                            "previous_outcome": previous[0],
                            "previous_fresh": previous[1],
                            "outcome": state[0],
                            "fresh": state[1],
                            "error_category": state[2],
                            "error": block.get("error"),
                        },
                    })
            elif cycle_first and name in _ESSENTIAL_BLOCK_NAMES and \
                    not (state[0] == "success" and state[1]):
                events.append({
                    "event": "block_initial_unavailable",
                    "severity": "warning",
                    "details": {
                        **common, "outcome": state[0], "fresh": state[1],
                        "error_category": state[2], "error": block.get("error"),
                    },
                })
            self._blocks[name] = state
            if name in _NOTABLE_RAW_BLOCKS:
                raw = block.get("raw_words")
                if name == "bms_realtime" and isinstance(raw, list) and len(raw) >= 8:
                    protected = raw[6:8]
                else:
                    protected = raw
                signature = (tuple(protected) if isinstance(protected, list) else None)
                prev_raw = self._values.get(f"raw:{name}")
                if prev_raw is not None and prev_raw != signature:
                    events.append({
                        "event": "state_or_protection_changed",
                        "severity": "warning",
                        "details": {
                            **common,
                            "previous_raw_words": list(prev_raw) if prev_raw else None,
                            "raw_words": list(signature) if signature else None,
                        },
                    })
                self._values[f"raw:{name}"] = signature
        notable_values = {"inverter_operating_state"}
        for name in notable_values:
            sample = by_name.get(name)
            if sample is None:
                continue
            value = sample.get("value")
            previous = self._values.get(f"value:{name}")
            if previous is not None and previous != value:
                events.append({
                    "event": "measurement_changed",
                    "severity": "info",
                    "details": {
                        "device_id": snapshot.get("device_id"),
                        "snapshot_sequence": snapshot.get("sequence"),
                        "generated_at": _iso(generated),
                        "channel": name,
                        "previous_value": previous,
                        "value": value,
                        "unit": sample.get("unit"),
                        "quality": sample.get("quality"),
                        "block": sample.get("block_name"),
                        "response_received_at": sample.get("response_received_at"),
                    },
                })
            self._values[f"value:{name}"] = value
        return events


def _energy_checkpoint_checksum(payload: Mapping[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "checksum"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _checkpoint_counter_payload_valid(counters: Any) -> bool:
    if not isinstance(counters, Mapping):
        return False
    for name, item in counters.items():
        if not isinstance(name, str) or not name or not isinstance(item, Mapping):
            return False
        value = item.get("value_wh")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or \
                not math.isfinite(float(value)):
            return False
        if "last_sample_at" in item and item.get("last_sample_at") is not None:
            if not isinstance(item.get("last_sample_at"), str) or \
                    _maybe_ts(item.get("last_sample_at")) is None:
                return False
        if "last_source_value" in item and item.get("last_source_value") is not None:
            last_source = item.get("last_source_value")
            if isinstance(last_source, bool) or \
                    not isinstance(last_source, (int, float)) or \
                    not math.isfinite(float(last_source)):
                return False
        if "last_bucket_value" in item and item.get("last_bucket_value") is not None:
            last_bucket = item.get("last_bucket_value")
            if isinstance(last_bucket, bool) or \
                    not isinstance(last_bucket, (int, float)) or \
                    not math.isfinite(float(last_bucket)):
                return False
    return True


def _checkpoint_bucket_payload_valid(bucket: Any) -> bool:
    if bucket is None:
        return True
    if not isinstance(bucket, Mapping):
        return False
    bucket_start = bucket.get("bucket_start")
    if bucket_start is not None:
        if not isinstance(bucket_start, str) or _maybe_ts(bucket_start) is None:
            return False
    stats = bucket.get("bucket_stats")
    if stats is not None and not isinstance(stats, Mapping):
        return False
    if isinstance(stats, Mapping):
        for name, stat in stats.items():
            if not isinstance(name, str) or not isinstance(stat, Mapping):
                return False
            for key in ("covered", "delta_accum"):
                if key in stat and stat.get(key) is not None:
                    val = stat.get(key)
                    if isinstance(val, bool) or not isinstance(val, (int, float)) or \
                            not math.isfinite(float(val)):
                        return False
            for key in ("delta_start_at", "delta_end_at",
                        "previous_sample_at", "first_at", "last_at"):
                if key in stat and stat.get(key) is not None:
                    if not isinstance(stat.get(key), str) or \
                            _maybe_ts(stat.get(key)) is None:
                        return False
    return True


def load_energy_checkpoint(path: str | Path, device_id: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Validate and load a checkpoint, never silently accepting corruption."""
    path = Path(path)
    if not path.is_file():
        return None, {"status": "absent", "event": None, "severity": None,
                      "reason": None}
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        return None, {
            "status": "corrupt_unreadable", "event": "energy_checkpoint_rejected",
            "severity": "error", "reason": reason,
            "details": {"category": "corrupt_unreadable",
                        "continuity_reset": True, "counters_reset": True},
        }
    if not isinstance(data, dict):
        return None, {
            "status": "corrupt_structure", "event": "energy_checkpoint_rejected",
            "severity": "error", "reason": "checkpoint root is not an object",
            "details": {"category": "corrupt_structure",
                        "continuity_reset": True, "counters_reset": True},
        }
    schema = data.get("schema")
    checkpoint_device = data.get("device_id")
    if schema in (ENERGY_CHECKPOINT_SCHEMA_V1, ENERGY_CHECKPOINT_SCHEMA_V2):
        if checkpoint_device is None:
            return None, {
                "status": "corrupt_structure",
                "event": "energy_checkpoint_rejected",
                "severity": "error",
                "reason": "checkpoint device_id is missing",
                "details": {"category": "corrupt_structure",
                            "continuity_reset": True, "counters_reset": True},
            }
    if checkpoint_device not in (None, device_id):
        return None, {
            "status": "wrong_device", "event": "energy_checkpoint_rejected",
            "severity": "error",
            "reason": (f"checkpoint device {checkpoint_device!r} does not "
                       f"match configured device {device_id!r}"),
            "details": {"category": "wrong_device",
                        "checkpoint_device_id": checkpoint_device,
                        "expected_device_id": device_id,
                        "continuity_reset": True, "counters_reset": True},
        }
    if schema == ENERGY_CHECKPOINT_SCHEMA_V2:
        checksum = data.get("checksum")
        expected = _energy_checkpoint_checksum(data)
        if not isinstance(checksum, str) or checksum != expected:
            return None, {
                "status": "corrupt_checksum", "event": "energy_checkpoint_rejected",
                "severity": "error", "reason": "checkpoint checksum mismatch",
                "details": {"category": "corrupt_checksum",
                            "continuity_reset": True, "counters_reset": True},
            }
        counters = data.get("counters")
        bucket = data.get("bucket")
        pcu_stats = data.get("pcu_bucket_stats")
        pcu_observed = data.get("pcu_bucket_observed")
        pcu_finalized = data.get("pcu_bucket_finalized")
        markers = data.get("restart_markers")
        last_sequence = data.get("last_sequence")
        last_blocks = data.get("last_block_observations")
        open_buckets = data.get("open_buckets")
        channel_last_seen = data.get("channel_last_seen_at")
        channel_absent_after = data.get("channel_absent_after")
        structure_ok = bool(
            _checkpoint_counter_payload_valid(counters) and
            _checkpoint_bucket_payload_valid(bucket) and
            (open_buckets is None or isinstance(open_buckets, Mapping)) and
            (channel_last_seen is None or
             isinstance(channel_last_seen, Mapping)) and
            (channel_absent_after is None or
             isinstance(channel_absent_after, Mapping)) and
            (pcu_stats is None or isinstance(pcu_stats, Mapping)) and
            (pcu_observed is None or isinstance(pcu_observed, Mapping)) and
            (pcu_finalized is None or isinstance(pcu_finalized, Mapping)) and
            (markers is None or isinstance(markers, Mapping)) and
            (last_blocks is None or isinstance(last_blocks, Mapping)) and
            (last_sequence is None or (
                isinstance(last_sequence, int) and
                not isinstance(last_sequence, bool))))
        def _minute_aligned_ts(value: Any) -> bool:
            parsed = _maybe_ts(value)
            return (parsed is not None and parsed.second == 0 and
                    parsed.microsecond == 0)
        if structure_ok and isinstance(open_buckets, Mapping):
            for minute_key, entry in open_buckets.items():
                if not isinstance(minute_key, str) or \
                        not _minute_aligned_ts(minute_key) or \
                        not isinstance(entry, Mapping):
                    structure_ok = False
                    break
                if not _checkpoint_bucket_payload_valid({
                        "bucket_start": minute_key,
                        "bucket_stats": entry.get("bucket_stats")}):
                    structure_ok = False
                    break
                finalized = entry.get("finalized")
                if finalized is not None and (
                        not isinstance(finalized, list) or
                        any(not isinstance(name, str) or not name
                            for name in finalized)):
                    structure_ok = False
                    break
                for key in ("bucket_observed", "bucket_failed"):
                    if key in entry and not isinstance(entry.get(key), bool):
                        structure_ok = False
                        break
                if not structure_ok:
                    break
        if structure_ok and isinstance(channel_last_seen, Mapping):
            for name, value in channel_last_seen.items():
                if not isinstance(name, str) or not name or \
                        not isinstance(value, str) or \
                        _maybe_ts(value) is None:
                    structure_ok = False
                    break
        if structure_ok and isinstance(channel_absent_after, Mapping):
            for name, value in channel_absent_after.items():
                if not isinstance(name, str) or not name or \
                        not isinstance(value, str) or \
                        _maybe_ts(value) is None:
                    structure_ok = False
                    break
        if structure_ok and isinstance(pcu_stats, Mapping):
            for minute_key, stats in pcu_stats.items():
                if not isinstance(minute_key, str) or \
                        not _minute_aligned_ts(minute_key) or \
                        not isinstance(stats, Mapping):
                    structure_ok = False
                    break
                for name, stat in stats.items():
                    if not isinstance(name, str) or not isinstance(stat, Mapping):
                        structure_ok = False
                        break
                if not structure_ok:
                    break
        if structure_ok and isinstance(pcu_observed, Mapping):
            for minute_key, observed in pcu_observed.items():
                if not isinstance(minute_key, str) or \
                        not _minute_aligned_ts(minute_key) or \
                        not isinstance(observed, bool):
                    structure_ok = False
                    break
        if structure_ok and isinstance(pcu_finalized, Mapping):
            for minute_key, channel_list in pcu_finalized.items():
                if not isinstance(minute_key, str) or \
                        not _minute_aligned_ts(minute_key) or \
                        not isinstance(channel_list, list) or \
                        any(not isinstance(name, str) or not name
                            for name in channel_list):
                    structure_ok = False
                    break
        if structure_ok and isinstance(markers, Mapping):
            for name, value in markers.items():
                if not isinstance(name, str) or not isinstance(value, str) or \
                        _maybe_ts(value) is None:
                    structure_ok = False
                    break
        if structure_ok and isinstance(last_blocks, Mapping):
            for name, value in last_blocks.items():
                if not isinstance(name, str) or not name or \
                        not isinstance(value, str) or not value:
                    structure_ok = False
                    break
        if not structure_ok:
            return None, {
                "status": "corrupt_structure", "event": "energy_checkpoint_rejected",
                "severity": "error", "reason": "checkpoint payload structure invalid",
                "details": {"category": "corrupt_structure",
                            "continuity_reset": True, "counters_reset": True},
            }
        loaded = dict(data)
        loaded["_recovery_status"] = "loaded_v2"
        return loaded, {
            "status": "loaded_v2", "event": "energy_checkpoint_restored",
            "severity": "info", "reason": "checkpoint v2 validated and restored",
            "details": {"schema": schema, "device_id": device_id,
                        "continuity_reset_on_boot": True,
                        "max_uncheckpointed_loss_s":
                            float(data.get("max_uncheckpointed_loss_s") or 0.0)},
        }
    if schema == ENERGY_CHECKPOINT_SCHEMA_V1:
        counters = data.get("counters")
        if not _checkpoint_counter_payload_valid(counters):
            return None, {
                "status": "corrupt_structure", "event": "energy_checkpoint_rejected",
                "severity": "error", "reason": "legacy checkpoint counters invalid",
                "details": {"category": "corrupt_structure",
                            "continuity_reset": True, "counters_reset": True},
            }
        loaded = dict(data)
        loaded["_recovery_status"] = "legacy_v1"
        return loaded, {
            "status": "legacy_v1", "event": "energy_checkpoint_legacy_loaded",
            "severity": "warning",
            "reason": ("legacy checkpoint v1 accepted without bucket state; "
                       "counters preserved, continuity reset and partial bucket "
                       "state explicitly unavailable"),
            "details": {"schema": schema, "device_id": device_id,
                        "legacy": True, "missing_bucket_state": True,
                        "continuity_reset_on_boot": True,
                        "counters_reset": False},
        }
    return None, {
        "status": "unsupported_schema", "event": "energy_checkpoint_rejected",
        "severity": "error",
        "reason": f"unsupported or newer checkpoint schema: {schema!r}",
        "details": {"category": "unsupported_schema", "schema": schema,
                    "continuity_reset": True, "counters_reset": True},
    }


class EnergyIntegrator:
    """Exact in-RAM directional Wh integration and minute bucket aggregation."""

    def __init__(self, *, device_id: str, checkpoint: Mapping[str, Any] | None = None,
                 checkpoint_interval_s: float = DEFAULT_ENERGY_CHECKPOINT_S,
                 summary_cadence_s: Mapping[str, float] | None = None,
                 poll_interval_s: float = 1.0):
        self.device_id = device_id
        self.checkpoint_interval_s = float(checkpoint_interval_s)
        self.poll_interval_s = max(0.0, float(poll_interval_s))
        self._summary_cadence_s: dict[str, float] = {}
        if isinstance(summary_cadence_s, Mapping):
            for key, value in summary_cadence_s.items():
                if isinstance(key, str) and key and _finite(value) and \
                        float(value) > 0:
                    self._summary_cadence_s[key] = float(value)
        self._lock = threading.RLock()
        self.counters: dict[str, dict[str, Any]] = {}
        self.channel_state: dict[str, dict[str, Any]] = {}
        self.pcu_modules: set[int] = set()
        self.bucket_start: datetime | None = None
        self.bucket_stats: dict[str, dict[str, Any]] = {}
        self.bucket_failed = False
        self.bucket_observed = False
        # Active/open minute frames keyed by exact minute start. Each frame
        # holds per-channel stats and is finalized per channel only after a
        # physical capture timestamp brackets the minute boundary; delayed
        # publication timestamps therefore never prematurely seal a minute.
        self._open_buckets: dict[datetime, dict[str, Any]] = {}
        self._channel_last_seen_at: dict[str, datetime] = {}
        # Snapshot time at which an in-context snapshot omitted a channel's
        # source block (explicit missing evidence). Bounds open frames for a
        # block that disappears permanently without treating cached
        # republication as absence.
        self._channel_absent_after: dict[str, datetime] = {}
        self._finalized_channels: dict[datetime, set[str]] = {}
        self._pending_channel_adjustments: dict[str, dict[str, Any]] = {}
        self._pcu_bucket_stats: dict[datetime, dict[str, dict[str, Any]]] = {}
        self._pcu_bucket_observed: dict[datetime, bool] = {}
        self._pcu_bucket_finalized: dict[datetime, set[str]] = {}
        self._pcu_last_event_at: dict[int, datetime] = {}
        self._pcu_max_gap_s: dict[int, float] = {}
        self._selected_pcu_module: int | None = None
        self._restart_markers: dict[str, str] = {}
        self._integrated_until: dict[str, str] = {}
        self._last_sequence: int | None = None
        self._last_block_observations: dict[str, str] = {}
        self._last_checkpoint_at: datetime | None = None
        self.legacy_checkpoint_loaded = False
        self.checkpoint_schema_loaded: str | None = None
        for spec in DIRECTIONAL_ENERGY_COUNTER_SPECS:
            self.counters[spec[0]] = self._default_counter()
        previous = checkpoint if isinstance(checkpoint, Mapping) else None
        recovery_status = (previous or {}).get("_recovery_status")
        previous_schema = (previous or {}).get("schema")
        if previous is not None and (
                recovery_status == "legacy_v1" or
                previous_schema == ENERGY_CHECKPOINT_SCHEMA_V1):
            self.legacy_checkpoint_loaded = True
            self.checkpoint_schema_loaded = ENERGY_CHECKPOINT_SCHEMA_V1
        elif previous is not None:
            self.checkpoint_schema_loaded = ENERGY_CHECKPOINT_SCHEMA_V2
        if previous is not None and isinstance(previous.get("counters"), Mapping):
            raw_counters = previous.get("counters") or {}
            for name, item in raw_counters.items():
                if not isinstance(item, Mapping):
                    continue
                module = pcu_energy_module_id(name)
                if name not in self.counters and module is None:
                    continue
                if module is not None:
                    self._ensure_pcu_module(module)
                raw_value = item.get("value_wh")
                value = (float(raw_value)
                         if isinstance(raw_value, (int, float)) and
                         not isinstance(raw_value, bool) and
                         math.isfinite(float(raw_value)) else 0.0)
                last_source = (float(item["last_source_value"])
                               if _finite(item.get("last_source_value")) else None)
                last_sample_at = item.get("last_sample_at")
                if isinstance(last_sample_at, str) and last_sample_at:
                    self._restart_markers[name] = last_sample_at
                self.counters[name] = {
                    "value_wh": value,
                    "last_sample_at": None,
                    "last_source_value": None,
                    "last_bucket_value": value,
                }
        if "pcu_modules" in (previous or {}):
            for module in (previous or {}).get("pcu_modules") or []:
                try:
                    candidate = int(module)
                except (TypeError, ValueError):
                    continue
                if 1 <= candidate <= 32:
                    self._ensure_pcu_module(candidate)
        if previous is not None and (
                recovery_status == "loaded_v2" or
                previous_schema == ENERGY_CHECKPOINT_SCHEMA_V2):
            raw_open = previous.get("open_buckets")
            if isinstance(raw_open, Mapping):
                for minute_key, entry in raw_open.items():
                    minute = _maybe_ts(minute_key)
                    if minute is None or not isinstance(entry, Mapping):
                        continue
                    raw_stats = entry.get("bucket_stats")
                    stats = {
                        str(name): self._normalize_stat(stat)
                        for name, stat in (raw_stats.items()
                                           if isinstance(raw_stats, Mapping)
                                           else ())
                        if isinstance(stat, Mapping)
                    }
                    finalized = entry.get("finalized")
                    finalized_channels = {
                        str(name) for name in finalized
                        if isinstance(name, str) and name
                    } if isinstance(finalized, (list, tuple, set)) else set()
                    self._open_buckets[minute] = {
                        "stats": stats,
                        "observed": bool(entry.get("bucket_observed")),
                        "failed": bool(entry.get("bucket_failed")),
                        "finalized": finalized_channels,
                    }
                    if finalized_channels:
                        self._finalized_channels.setdefault(
                            minute, set()).update(finalized_channels)
            if not self._open_buckets:
                bucket = previous.get("bucket")
                if isinstance(bucket, Mapping):
                    bucket_start = _maybe_ts(bucket.get("bucket_start"))
                    if bucket_start is not None:
                        raw_stats = bucket.get("bucket_stats")
                        stats = {
                            str(name): self._normalize_stat(stat)
                            for name, stat in (raw_stats.items()
                                               if isinstance(raw_stats, Mapping)
                                               else ())
                            if isinstance(stat, Mapping)
                        }
                        self._open_buckets[bucket_start] = {
                            "stats": stats,
                            "observed": bool(bucket.get("bucket_observed")),
                            "failed": bool(bucket.get("bucket_failed")),
                            "finalized": set(),
                        }
            raw_seen = previous.get("channel_last_seen_at")
            if isinstance(raw_seen, Mapping):
                for name, value in raw_seen.items():
                    seen = _maybe_ts(value)
                    if isinstance(name, str) and name and seen is not None:
                        self._channel_last_seen_at[name] = seen
            raw_absent = previous.get("channel_absent_after")
            if isinstance(raw_absent, Mapping):
                for name, value in raw_absent.items():
                    absent_at = _maybe_ts(value)
                    if isinstance(name, str) and name and absent_at is not None:
                        self._channel_absent_after[name] = absent_at
            self._sync_active_bucket()
            raw_pcu = previous.get("pcu_bucket_stats")
            if isinstance(raw_pcu, Mapping):
                for minute_key, stats in raw_pcu.items():
                    minute = _maybe_ts(minute_key)
                    if minute is None or not isinstance(stats, Mapping):
                        continue
                    self._pcu_bucket_stats[minute] = {
                        str(name): self._normalize_stat(stat)
                        for name, stat in stats.items()
                        if isinstance(stat, Mapping)
                    }
            raw_pcu_observed = previous.get("pcu_bucket_observed")
            if isinstance(raw_pcu_observed, Mapping):
                for minute_key, observed in raw_pcu_observed.items():
                    minute = _maybe_ts(minute_key)
                    if minute is None:
                        continue
                    self._pcu_bucket_observed[minute] = bool(observed)
            raw_pcu_gap = previous.get("pcu_max_gap_s")
            if isinstance(raw_pcu_gap, Mapping):
                for module_key, gap in raw_pcu_gap.items():
                    try:
                        module = int(module_key)
                        gap_value = float(gap)
                    except (TypeError, ValueError):
                        continue
                    if 1 <= module <= 32 and math.isfinite(gap_value) and \
                            gap_value > 0:
                        self._pcu_max_gap_s[module] = gap_value
            raw_pcu_finalized = previous.get("pcu_bucket_finalized")
            if isinstance(raw_pcu_finalized, Mapping):
                for minute_key, channels in raw_pcu_finalized.items():
                    minute = _maybe_ts(minute_key)
                    if minute is None or not isinstance(channels, (list, tuple)):
                        continue
                    finalized_pcu = {
                        str(channel) for channel in channels
                        if isinstance(channel, str) and channel}
                    self._pcu_bucket_finalized[minute] = finalized_pcu
                    if finalized_pcu:
                        self._finalized_channels.setdefault(
                            minute, set()).update(finalized_pcu)
            for minute in self._pcu_bucket_stats:
                self._pcu_bucket_observed.setdefault(minute, True)
            raw_markers = previous.get("restart_markers")
            if isinstance(raw_markers, Mapping):
                for name, value in raw_markers.items():
                    if isinstance(value, str) and value:
                        self._restart_markers.setdefault(str(name), value)
            raw_sequence = previous.get("last_sequence")
            if isinstance(raw_sequence, int) and not isinstance(raw_sequence, bool):
                self._last_sequence = raw_sequence
            raw_until = previous.get("integrated_until")
            if isinstance(raw_until, Mapping):
                for name, value in raw_until.items():
                    if isinstance(name, str) and isinstance(value, str) and \
                            _maybe_ts(value) is not None:
                        self._integrated_until[name] = value
            raw_last_blocks = previous.get("last_block_observations")
            if isinstance(raw_last_blocks, Mapping):
                for name, value in raw_last_blocks.items():
                    if isinstance(name, str) and name and \
                            isinstance(value, str) and value:
                        self._last_block_observations[name] = value
        for minute in sorted(self._open_buckets):
            frame = self._open_buckets[minute]
            for channel, stat in list(frame["stats"].items()):
                previous_at = stat.get("previous_sample_at")
                if isinstance(previous_at, str) and previous_at:
                    self._restart_markers.setdefault(channel, previous_at)
                    stat["previous_sample_at"] = None
                seen_raw = (stat.get("last_at") or stat.get("delta_end_at"))
                seen = _maybe_ts(seen_raw)
                if seen is not None:
                    current_seen = self._channel_last_seen_at.get(channel)
                    if current_seen is None or seen > current_seen:
                        self._channel_last_seen_at[channel] = seen
        for stats in self._pcu_bucket_stats.values():
            for channel, stat in stats.items():
                previous_at = stat.get("previous_sample_at")
                if isinstance(previous_at, str) and previous_at:
                    self._restart_markers.setdefault(channel, previous_at)
                    stat["previous_sample_at"] = None
        # Reset live continuity for every counter on boot: no bridging across
        # downtime.  Counter totals and partial bucket data stay preserved.
        for state in self.counters.values():
            state["last_sample_at"] = None
            state["last_source_value"] = None

    @staticmethod
    def _default_counter() -> dict[str, Any]:
        return {
            "value_wh": 0.0, "last_sample_at": None,
            "last_source_value": None, "last_bucket_value": 0.0,
        }

    @staticmethod
    def _default_stat() -> dict[str, Any]:
        return {
            "count": 0, "sum": 0.0, "min": None, "max": None,
            "first": None, "last": None, "first_at": None, "last_at": None,
            "covered": 0.0, "gaps": 0, "previous_sample_at": None,
            "delta_accum": 0.0, "delta_start_at": None,
            "delta_end_at": None, "max_gap_s": None, "duplicates": 0,
            "conflicts": 0, "invalid": 0, "reset": 0,
            "last_covered_at": None,
        }

    @classmethod
    def _normalize_stat(cls, stat: Mapping[str, Any]) -> dict[str, Any]:
        result = cls._default_stat()
        for key in result:
            if key not in stat:
                continue
            value = stat.get(key)
            if key in ("count", "gaps", "duplicates", "conflicts",
                       "invalid", "reset"):
                try:
                    result[key] = int(value or 0)
                except (TypeError, ValueError):
                    result[key] = 0
            elif key in ("sum", "covered", "delta_accum"):
                try:
                    result[key] = float(value or 0.0)
                except (TypeError, ValueError):
                    result[key] = 0.0
            elif key in ("min", "max", "first", "last", "max_gap_s"):
                result[key] = float(value) if _finite(value) else None
            else:
                result[key] = value if isinstance(value, str) else None
        return result

    def _counter_specs(self):
        for name, source, component, signed in DIRECTIONAL_ENERGY_COUNTER_SPECS:
            yield name, source, component, signed
        for module in sorted(self.pcu_modules):
            for kind in PCU_ENERGY_KINDS:
                name = pcu_energy_channel(module, kind)
                component = ("positive" if kind == "charge" else
                             "negative" if kind == "discharge" else "net")
                yield name, f"pcu_module_{module}_lv_power_w", component, True

    @staticmethod
    def _minute_of(value: datetime) -> datetime:
        return value.replace(second=0, microsecond=0)

    def _split_segment_minutes(
            self, t0: datetime, p0: float, t1: datetime, p1: float
    ) -> list[tuple[datetime, datetime, float, datetime, float]]:
        total = (t1 - t0).total_seconds()
        if total <= 0:
            return []
        segments: list[tuple[datetime, datetime, float, datetime, float]] = []
        cursor = t0
        cursor_p = float(p0)
        boundary = self._minute_of(t0) + timedelta(minutes=1)
        while boundary < t1:
            fraction = (boundary - t0).total_seconds() / total
            boundary_p = float(p0) + (float(p1) - float(p0)) * fraction
            segments.append((
                self._minute_of(cursor), cursor, cursor_p,
                boundary, boundary_p))
            cursor = boundary
            cursor_p = boundary_p
            boundary += timedelta(minutes=1)
        segments.append((
            self._minute_of(cursor), cursor, cursor_p, t1, float(p1)))
        return segments

    def _clip_to_integrated_until(
            self, source_name: str, t0: datetime, p0: float,
            t1: datetime, p1: float
    ) -> tuple[datetime, float, datetime, float] | None:
        watermark_raw = self._integrated_until.get(source_name)
        watermark = _maybe_ts(watermark_raw) if watermark_raw else None
        if watermark is None:
            return t0, p0, t1, p1
        if t1 <= watermark:
            return None
        total = (t1 - t0).total_seconds()
        if total <= 0:
            return None
        if t0 < watermark:
            fraction = (watermark - t0).total_seconds() / total
            clipped_p = float(p0) + (float(p1) - float(p0)) * fraction
            return watermark, clipped_p, t1, p1
        return t0, p0, t1, p1

    def _advance_integrated_until(self, names: Sequence[str], at: datetime) -> None:
        stamp = _iso(at)
        for name in names:
            current_raw = self._integrated_until.get(name)
            current = _maybe_ts(current_raw) if current_raw else None
            if current is None or at > current:
                self._integrated_until[name] = stamp

    def _directional_specs_by_source(self):
        grouped: dict[str, list[tuple[str, str, bool]]] = {}
        for name, source, component, signed in self._counter_specs():
            grouped.setdefault(source, []).append((name, component, signed))
        return grouped

    def _ensure_pcu_module(self, module: int) -> None:
        if module in self.pcu_modules:
            return
        self.pcu_modules.add(module)
        for kind in PCU_ENERGY_KINDS:
            name = pcu_energy_channel(module, kind)
            self.counters[name] = self._default_counter()

    def _sync_active_bucket(self) -> None:
        if not self._open_buckets:
            self.bucket_start = None
            self.bucket_stats = {}
            self.bucket_failed = False
            self.bucket_observed = False
            return
        minute = max(self._open_buckets)
        frame = self._open_buckets[minute]
        self.bucket_start = minute
        self.bucket_stats = frame["stats"]
        self.bucket_failed = frame["failed"]
        self.bucket_observed = frame["observed"]

    def _frame_for(self, minute: datetime) -> dict[str, Any]:
        frame = self._open_buckets.get(minute)
        if frame is None:
            frame = {
                "stats": {}, "observed": False, "failed": False,
                "finalized": set(),
            }
            self._open_buckets[minute] = frame
            self._sync_active_bucket()
        return frame

    def _stat_for(self, minute: datetime, name: str) -> dict[str, Any]:
        frame = self._frame_for(minute)
        stat = frame["stats"].setdefault(name, self._default_stat())
        self._apply_pending_adjustments(name, stat)
        return stat

    def _is_channel_finalized(self, minute: datetime, name: str) -> bool:
        return name in self._finalized_channels.get(minute, ())

    def _mark_channel_finalized(self, minute: datetime, name: str) -> None:
        channels = self._finalized_channels.setdefault(minute, set())
        channels.add(name)
        if len(self._finalized_channels) > _MAX_FINALIZED_FRAME_TOMBSTONES:
            for old in sorted(self._finalized_channels)[
                    :-_MAX_FINALIZED_FRAME_TOMBSTONES]:
                self._finalized_channels.pop(old, None)

    def _apply_pending_adjustments(
            self, name: str, stat: dict[str, Any]) -> None:
        pending = self._pending_channel_adjustments.pop(name, None)
        if not pending:
            return
        for key in ("gaps", "reset", "duplicates", "conflicts", "invalid"):
            stat[key] = int(stat.get(key) or 0) + int(pending.get(key) or 0)
        pending_gap = pending.get("max_gap_s")
        if pending_gap is not None:
            current = stat.get("max_gap_s")
            if current is None or float(pending_gap) > float(current):
                stat["max_gap_s"] = float(pending_gap)

    def _channel_adjust(self, minute: datetime, name: str,
                        update: Callable[[dict[str, Any]], None]) -> None:
        if not self._is_channel_finalized(minute, name):
            update(self._stat_for(minute, name))
            return
        candidates = [
            candidate for candidate in self._open_buckets
            if not self._is_channel_finalized(candidate, name)]
        if candidates:
            update(self._stat_for(max(candidates), name))
            return
        pending = self._pending_channel_adjustments.get(name)
        if pending is None:
            pending = {
                "gaps": 0, "reset": 0, "duplicates": 0, "conflicts": 0,
                "invalid": 0, "max_gap_s": None,
            }
            self._pending_channel_adjustments[name] = pending
        update(pending)

    def _mark_observed(self, minute: datetime, *,
                       failed: bool = False) -> None:
        frame = self._frame_for(minute)
        frame["observed"] = True
        if failed:
            frame["failed"] = True
        self._sync_active_bucket()

    def _touch_channel(self, name: str, at: datetime) -> None:
        previous = self._channel_last_seen_at.get(name)
        if previous is None or at > previous:
            self._channel_last_seen_at[name] = at
        self._channel_absent_after.pop(name, None)

    def _pcu_stat(self, minute: datetime, name: str) -> dict[str, Any]:
        container = self._pcu_bucket_stats.setdefault(minute, {})
        stat = container.setdefault(name, self._default_stat())
        self._apply_pending_adjustments(name, stat)
        return stat

    def _pcu_channel_adjust(self, minute: datetime, name: str,
                            update: Callable[[dict[str, Any]], None]) -> None:
        if not self._is_channel_finalized(minute, name):
            update(self._pcu_stat(minute, name))
            return
        candidates = [
            candidate for candidate in self._pcu_bucket_stats
            if not self._is_channel_finalized(candidate, name)]
        if candidates:
            update(self._pcu_stat(max(candidates), name))
            return
        pending = self._pending_channel_adjustments.get(name)
        if pending is None:
            pending = {
                "gaps": 0, "reset": 0, "duplicates": 0, "conflicts": 0,
                "invalid": 0, "max_gap_s": None,
            }
            self._pending_channel_adjustments[name] = pending
        update(pending)

    @staticmethod
    def _increment_gap(stat: dict[str, Any], *,
                       max_gap_s: float | None = None) -> None:
        stat["gaps"] = int(stat.get("gaps") or 0) + 1
        if max_gap_s is not None:
            current = stat.get("max_gap_s")
            if current is None or max_gap_s > float(current):
                stat["max_gap_s"] = float(max_gap_s)

    def _observe_counter_stat(self, stat: dict[str, Any], name: str,
                              observed_at: datetime) -> None:
        counter = self.counters[name]
        value = float(counter.get("value_wh") or 0.0)
        stamp = _iso(observed_at)
        if stat["first"] is None:
            stat["first"] = value
            stat["first_at"] = stamp
            stat["min"] = value
            stat["max"] = value
        else:
            stat["min"] = value if stat["min"] is None else min(stat["min"], value)
            stat["max"] = value if stat["max"] is None else max(stat["max"], value)
        stat["count"] = int(stat.get("count") or 0) + 1
        stat["sum"] = value
        stat["last"] = value
        stat["last_at"] = stamp

    def record_pcu_module_sample(self, module: int, power_w: Any, *,
                                 captured_at: datetime,
                                 valid: bool,
                                 max_gap_s: float = PCU_ENERGY_MAX_GAP_S) -> None:
        """Integrate one actual per-module PCU capture (never a cached snapshot).

        Exact directional piecewise-linear integration is used for the
        charge/discharge/net counters. Actual capture timestamps determine
        coverage and minute boundaries; invalid/missing captures break
        continuity and never bridge.
        """
        module = int(module)
        if not 1 <= module <= 32:
            raise ValueError("PCU module must be 1..32")
        with self._lock:
            self._ensure_pcu_module(module)
            sample_at = _utc(captured_at)
            minute = self._minute_of(sample_at)
            gap_limit = float(max_gap_s)
            previous_event = self._pcu_last_event_at.get(module)
            if previous_event is None or sample_at > previous_event:
                self._pcu_last_event_at[module] = sample_at
            self._pcu_max_gap_s[module] = max(
                float(self._pcu_max_gap_s.get(module) or 0.0), gap_limit)
            channels = [pcu_energy_channel(module, kind)
                        for kind in PCU_ENERGY_KINDS]
            primary = self.counters[channels[0]]
            last_at = _maybe_ts(primary.get("last_sample_at"))
            last_source = primary.get("last_source_value")
            source_key = f"pcu_module_{module}_lv_power_w"
            if not valid or power_w is None or not _finite(power_w):
                if last_at is not None:
                    gap_minute = self._minute_of(last_at)
                    missing_dt = max(
                        0.0, (sample_at - last_at).total_seconds())
                    for name in channels:
                        def update_invalid(
                                stat: dict[str, Any],
                                missing_dt: float = missing_dt) -> None:
                            stat["invalid"] = int(
                                stat.get("invalid") or 0) + 1
                            self._increment_gap(stat)
                            current_gap = stat.get("max_gap_s")
                            if current_gap is None or \
                                    missing_dt > float(current_gap):
                                stat["max_gap_s"] = missing_dt
                        self._pcu_channel_adjust(
                            gap_minute, name, update_invalid)
                for name in channels:
                    self.counters[name]["last_sample_at"] = None
                    self.counters[name]["last_source_value"] = None
                return
            current = float(power_w)
            for name in channels:
                marker_at = self._restart_markers.pop(name, None)
                if marker_at is not None:
                    marker_dt = (
                        sample_at - _parse_ts(marker_at)).total_seconds()
                    def update_marker(
                            stat: dict[str, Any],
                            marker_dt: float = marker_dt) -> None:
                        self._increment_gap(
                            stat, max_gap_s=max(0.0, marker_dt))
                    self._pcu_channel_adjust(
                        minute, name, update_marker)
            if last_at is not None and last_source is not None:
                dt = (sample_at - last_at).total_seconds()
                if dt == 0:
                    gap_minute = self._minute_of(last_at)
                    identical = _finite(last_source) and \
                        math.isclose(float(last_source), current,
                                     rel_tol=1e-12, abs_tol=1e-12)
                    for name in channels:
                        key = "duplicates" if identical else "conflicts"
                        def update_duplicate(
                                stat: dict[str, Any],
                                key: str = key) -> None:
                            stat[key] = int(stat.get(key) or 0) + 1
                        self._pcu_channel_adjust(
                            gap_minute, name, update_duplicate)
                    return
                if dt < 0:
                    for name in channels:
                        def update_reset(
                                stat: dict[str, Any],
                                delta_s: float = abs(dt)) -> None:
                            stat["reset"] = int(
                                stat.get("reset") or 0) + 1
                            self._increment_gap(stat, max_gap_s=delta_s)
                        self._pcu_channel_adjust(
                            minute, name, update_reset)
                        if not self._is_channel_finalized(minute, name):
                            self.counters[name]["last_sample_at"] = \
                                _iso(sample_at)
                            self.counters[name]["last_source_value"] = current
                    return
                if dt > gap_limit:
                    gap_minute = self._minute_of(last_at)
                    for name in channels:
                        def update_gap(
                                stat: dict[str, Any],
                                gap_dt: float = dt) -> None:
                            self._increment_gap(stat, max_gap_s=gap_dt)
                        self._pcu_channel_adjust(
                            gap_minute, name, update_gap)
                        if not self._is_channel_finalized(minute, name):
                            stat = self._pcu_stat(minute, name)
                            self._observe_counter_stat(
                                stat, name, sample_at)
                        self.counters[name]["last_sample_at"] = _iso(sample_at)
                        self.counters[name]["last_source_value"] = current
                    return
                clipped = self._clip_to_integrated_until(
                    source_key, last_at, float(last_source), sample_at, current)
                if clipped is None:
                    # Overlapping/replayed capture entirely covered by the
                    # integrated watermark: add no energy, keep the watermark,
                    # and advance continuity to this capture so a later
                    # capture past the watermark integrates only new time.
                    for name in channels:
                        self.counters[name]["last_sample_at"] = _iso(sample_at)
                        self.counters[name]["last_source_value"] = current
                    return
                ct0, cp0, ct1, cp1 = clipped
                segments = self._split_segment_minutes(ct0, cp0, ct1, cp1)
                for seg_minute, a, pa, b, pb in segments:
                    if any(self._is_channel_finalized(seg_minute, name)
                           for name in channels):
                        seg_dt = (b - a).total_seconds()
                        for name in channels:
                            def update_skipped(
                                    stat: dict[str, Any],
                                    gap_dt: float = seg_dt) -> None:
                                self._increment_gap(
                                    stat, max_gap_s=gap_dt)
                            self._pcu_channel_adjust(
                                seg_minute, name, update_skipped)
                        continue
                    seg_dt = (b - a).total_seconds()
                    energy = segment_directional_energy_wh(
                        pa, pb, seg_dt, signed=True)
                    for name in channels:
                        kind = name.rsplit("_", 2)[-2]
                        component = ("positive" if kind == "charge" else
                                     "negative" if kind == "discharge" else "net")
                        delta = (energy["positive_wh"] if component == "positive"
                                 else energy["negative_wh"]
                                 if component == "negative"
                                 else energy["net_wh"])
                        self.counters[name]["value_wh"] = float(
                            self.counters[name]["value_wh"]) + delta
                        stat = self._pcu_stat(seg_minute, name)
                        stat["delta_accum"] = float(
                            stat.get("delta_accum") or 0.0) + delta
                        stat["covered"] = float(stat.get("covered") or 0.0) + seg_dt
                        if stat["delta_start_at"] is None:
                            stat["delta_start_at"] = _iso(a)
                        stat["delta_end_at"] = _iso(b)
                        stat["last_covered_at"] = _iso(b)
                        current_gap = stat.get("max_gap_s")
                        if current_gap is None or dt > float(current_gap):
                            stat["max_gap_s"] = dt
                self._advance_integrated_until([source_key], ct1)
                for name in channels:
                    if not self._is_channel_finalized(minute, name):
                        self._observe_counter_stat(
                            self._pcu_stat(minute, name), name, sample_at)
                    self.counters[name]["last_sample_at"] = _iso(sample_at)
                    self.counters[name]["last_source_value"] = current
                return
            # First valid capture establishes a new continuity baseline.
            for name in channels:
                if self._is_channel_finalized(minute, name):
                    continue
                stat = self._pcu_stat(minute, name)
                self._observe_counter_stat(stat, name, sample_at)
                self.counters[name]["last_sample_at"] = _iso(sample_at)
                self.counters[name]["last_source_value"] = current

    def _summary_cadence_for(self, name: str) -> float | None:
        cadence = self._summary_cadence_s.get(name)
        if cadence is not None:
            return cadence
        channel_block = _CHANNEL_BLOCK.get(name)
        block_name = channel_block[0] if channel_block is not None else None
        if block_name is not None:
            cadence = self._summary_cadence_s.get(block_name)
            if cadence is not None:
                return cadence
            if block_name == "bms_realtime":
                return DEFAULT_BMS_SUMMARY_CADENCE_S
        return None

    def _coverage_max_gap_s(self, name: str) -> float:
        cadence = self._summary_cadence_for(name)
        if cadence is None or cadence <= 0:
            return NORMAL_ENERGY_MAX_GAP_S
        # Permit bounded scheduler/measurement jitter around a configured
        # non-counter cadence: at most one poll tick or 25 % of the nominal
        # cadence, whichever is smaller. A genuine missed cycle is >= 2x the
        # nominal cadence and therefore remains a gap.
        tolerance = min(self.poll_interval_s,
                        cadence * SUMMARY_COVERAGE_JITTER_FRACTION)
        return cadence + max(0.0, tolerance)

    def _summary_channels(self) -> tuple[str, ...]:
        dynamic = tuple(
            pcu_energy_channel(module, kind)
            for module in sorted(self.pcu_modules)
            for kind in PCU_ENERGY_KINDS)
        return SUMMARY_CHANNELS + tuple(
            name for name in dynamic if name not in SUMMARY_CHANNELS)

    def _reset_bucket(self, start: datetime) -> None:
        self._open_buckets = {start: {
            "stats": {}, "observed": False, "failed": False,
            "finalized": set(),
        }}
        self._channel_last_seen_at = {}
        self._channel_absent_after = {}
        self._sync_active_bucket()
        for state in self.counters.values():
            state["last_bucket_value"] = state["value_wh"]

    def ingest(self, snapshot: Mapping[str, Any],
               samples: list[dict[str, Any]],
               generated: datetime) -> tuple[list[dict[str, Any]], bool]:
        with self._lock:
            sequence = snapshot.get("sequence")
            if isinstance(sequence, int) and not isinstance(sequence, bool):
                if self._last_sequence is not None and sequence == self._last_sequence:
                    return [], False
                self._last_sequence = sequence
            generated = _utc(generated)
            minute = self._minute_of(generated)
            completed: list[dict[str, Any]] = []
            latest_open = max(self._open_buckets) if self._open_buckets else None
            # Clock moved back across a minute boundary: finalize open frames,
            # rebase to the earlier minute, and reset live continuity without
            # losing counters/watermarks.
            if latest_open is not None and minute < latest_open:
                completed.extend(self._finalize_open_frames(final=True))
                completed.extend(self._finalize_pcu_rows(final=True))
                self._open_buckets.clear()
                self._channel_last_seen_at.clear()
                self._channel_absent_after.clear()
                # Cross-minute rebase: finalized minute/channel rows remain
                # tombstoned so they cannot be recreated, while watermarks
                # reset so a disjoint earlier timeline is not suppressed by
                # a stale future watermark.
                self._integrated_until.clear()
                self._reset_bucket(minute)
                for state in self.counters.values():
                    state["last_sample_at"] = None
                    state["last_source_value"] = None
            blocks = snapshot.get("blocks") or {}
            by_name = {name: block for name, block in blocks.items()
                       if isinstance(block, Mapping)}

            def stat_for(bucket_minute: datetime, name: str) -> dict[str, Any]:
                return self._stat_for(bucket_minute, name)

            def mark_observed(bucket_minute: datetime) -> None:
                self._mark_observed(bucket_minute)
            pending_block_keys: dict[str, str] = {}
            new_block_cache: dict[str, bool] = {}
            capture_time_cache: dict[str, datetime | None] = {}
            pcu_block_names = {
                "pcu_selector", "pcu_state_temperature", "pcu_electrical",
                "pcu_population", "pcu_identity",
            }
            non_pcu_context = any(
                name not in pcu_block_names for name in by_name)

            def is_new_block(name: str) -> bool:
                if name in new_block_cache:
                    return new_block_cache[name]
                block = by_name.get(name)
                if block is None:
                    # Selected-PCU-only documents omit unrelated inverter
                    # blocks by design. In a normal snapshot with non-PCU
                    # context, omission is explicit missing evidence and
                    # breaks continuity once.
                    if not non_pcu_context:
                        new_block_cache[name] = False
                        return False
                    key = _block_observation_key(None)
                else:
                    key = _block_observation_key(block)
                is_new = self._last_block_observations.get(name) != key
                new_block_cache[name] = is_new
                pending_block_keys[name] = key
                capture_time_cache[name] = _block_capture_time(block)
                return is_new

            def capture_time_for(name: str) -> datetime | None:
                if name not in capture_time_cache:
                    capture_time_cache[name] = _block_capture_time(
                        by_name.get(name))
                return capture_time_cache[name]

            dual = snapshot.get("pcu_dual")
            dual_enabled = isinstance(dual, Mapping) and dual.get("enabled") is True
            source_values = self._energy_sources(by_name)
            if dual_enabled:
                modules = dual.get("modules") if isinstance(dual, Mapping) else None
                if isinstance(modules, Mapping):
                    for key in ("1", "2"):
                        if isinstance(modules.get(key), Mapping):
                            self._ensure_pcu_module(int(key))
            else:
                pcu_observation = self._selected_pcu_observation(
                    by_name, generated)
                if pcu_observation is not None:
                    captured_at = pcu_observation["captured_at"]
                    if pcu_observation["valid"]:
                        module = int(pcu_observation["module"])
                        prior = self._selected_pcu_module
                        if prior is not None and prior != module and \
                                prior in self.pcu_modules:
                            self.record_pcu_module_sample(
                                prior, None, captured_at=captured_at,
                                valid=False, max_gap_s=PCU_ENERGY_MAX_GAP_S)
                        self.record_pcu_module_sample(
                            module, pcu_observation["power"],
                            captured_at=captured_at, valid=True,
                            max_gap_s=PCU_ENERGY_MAX_GAP_S)
                        self._selected_pcu_module = module
                    else:
                        targets = set(pcu_observation.get("modules") or ())
                        if self._selected_pcu_module is not None:
                            targets.add(self._selected_pcu_module)
                        if not targets or str(pcu_observation.get("reason")) in (
                                "pcu_selector_inconsistent",
                                "selector_check_missing"):
                            targets.update(self.pcu_modules)
                        for module in sorted(targets):
                            if module not in self.pcu_modules:
                                continue
                            self.record_pcu_module_sample(
                                module, None, captured_at=captured_at,
                                valid=False, max_gap_s=PCU_ENERGY_MAX_GAP_S)
                        self._selected_pcu_module = None
            valid = {item["name"]: item for item in samples
                     if item.get("outcome") == "success"
                     and item.get("fresh")
                     and item.get("value") is not None
                     and _finite(item.get("value"))
                     and item.get("quality") != "attribution_withheld"}
            grouped = self._directional_specs_by_source()
            for source_name, specs in grouped.items():
                if source_name.startswith("pcu_module_"):
                    continue
                block_name = _energy_source_block(source_name)
                block = by_name.get(block_name) if block_name is not None else None
                block_unusable = bool(
                    block_name is not None and non_pcu_context and (
                        block is None or
                        block.get("outcome") != "success" or
                        not bool(block.get("fresh"))))
                if block_name is not None and non_pcu_context:
                    if block_unusable:
                        for name, _component, _signed in specs:
                            absent = self._channel_absent_after.get(name)
                            if absent is None or generated > absent:
                                self._channel_absent_after[name] = generated
                    else:
                        for name, _component, _signed in specs:
                            self._channel_absent_after.pop(name, None)
                if block_name is not None and not is_new_block(block_name):
                    continue
                current = source_values.get(source_name)
                signed = _CHANNEL_SOURCE_SIGNED.get(source_name, True)
                invalid_unsigned = False
                invalid_capture = False
                capture_at = (capture_time_for(block_name)
                              if block_name is not None else None)
                if current is not None and not signed and float(current) < 0:
                    invalid_unsigned = True
                    current = None
                if current is not None and capture_at is None:
                    invalid_capture = True
                    current = None
                sample_at = (generated if block_unusable or capture_at is None
                             else capture_at)
                source_minute = self._minute_of(sample_at)
                mark_observed(source_minute)
                primary_name = specs[0][0]
                primary = self.counters[primary_name]
                last_at = _maybe_ts(primary.get("last_sample_at"))
                last_source = primary.get("last_source_value")
                max_gap = NORMAL_ENERGY_MAX_GAP_S
                if current is None:
                    gap_minute = (self._minute_of(last_at)
                                  if last_at is not None else source_minute)
                    for name, _component, _signed in specs:
                        def update_failure(stat: dict[str, Any],
                                           name: str = name) -> None:
                            if invalid_unsigned or invalid_capture:
                                stat["invalid"] = int(
                                    stat.get("invalid") or 0) + 1
                            if last_at is not None:
                                self._increment_gap(stat)
                                missing_dt = max(
                                    0.0,
                                    (sample_at - last_at).total_seconds())
                                current_gap = stat.get("max_gap_s")
                                if current_gap is None or \
                                        missing_dt > float(current_gap):
                                    stat["max_gap_s"] = missing_dt
                        self._channel_adjust(gap_minute, name, update_failure)
                        self.counters[name]["last_sample_at"] = None
                        self.counters[name]["last_source_value"] = None
                        self._touch_channel(name, sample_at)
                    continue
                current = float(current)
                for name, _component, _signed in specs:
                    marker_at = self._restart_markers.pop(name, None)
                    if marker_at is not None:
                        marker_dt = (
                            sample_at - _parse_ts(marker_at)).total_seconds()
                        def update_marker(
                                stat: dict[str, Any],
                                marker_dt: float = marker_dt) -> None:
                            self._increment_gap(
                                stat, max_gap_s=max(0.0, marker_dt))
                        self._channel_adjust(
                            source_minute, name, update_marker)
                if last_at is not None and last_source is not None:
                    dt = (sample_at - last_at).total_seconds()
                    if dt == 0:
                        bucket_minute = self._minute_of(last_at)
                        identical = _finite(last_source) and \
                            math.isclose(float(last_source), current,
                                         rel_tol=1e-12, abs_tol=1e-12)
                        for name, _component, _signed in specs:
                            key = "duplicates" if identical else "conflicts"
                            def update_duplicate(
                                    stat: dict[str, Any],
                                    key: str = key) -> None:
                                stat[key] = int(stat.get(key) or 0) + 1
                            self._channel_adjust(
                                bucket_minute, name, update_duplicate)
                            self._touch_channel(name, sample_at)
                        continue
                    if dt < 0:
                        bucket_minute = source_minute
                        for name, _component, _signed in specs:
                            def update_reset(
                                    stat: dict[str, Any],
                                    delta_s: float = abs(dt)) -> None:
                                stat["reset"] = int(
                                    stat.get("reset") or 0) + 1
                                self._increment_gap(
                                    stat, max_gap_s=delta_s)
                            self._channel_adjust(
                                bucket_minute, name, update_reset)
                            if not self._is_channel_finalized(
                                    bucket_minute, name):
                                self.counters[name]["last_sample_at"] = \
                                    _iso(sample_at)
                                self.counters[name]["last_source_value"] = \
                                    current
                            self._touch_channel(name, sample_at)
                        continue
                    if dt > max_gap:
                        gap_minute = self._minute_of(last_at)
                        for name, _component, _signed in specs:
                            def update_gap(
                                    stat: dict[str, Any],
                                    gap_dt: float = dt) -> None:
                                self._increment_gap(
                                    stat, max_gap_s=gap_dt)
                            self._channel_adjust(
                                gap_minute, name, update_gap)
                            if not self._is_channel_finalized(
                                    source_minute, name):
                                stat = stat_for(source_minute, name)
                                self._observe_counter_stat(
                                    stat, name, sample_at)
                            self.counters[name]["last_sample_at"] = \
                                _iso(sample_at)
                            self.counters[name]["last_source_value"] = \
                                current
                            self._touch_channel(name, sample_at)
                        continue
                    clipped = self._clip_to_integrated_until(
                        source_name, last_at, float(last_source),
                        sample_at, current)
                    if clipped is None:
                        # Replayed/overlapping sample fully covered by the
                        # integrated watermark: add no energy, keep the
                        # watermark, and advance continuity so future samples
                        # integrate only time beyond the covered union.
                        for name, _component, _signed in specs:
                            self.counters[name]["last_sample_at"] = \
                                _iso(sample_at)
                            self.counters[name]["last_source_value"] = current
                            self._touch_channel(name, sample_at)
                        continue
                    ct0, cp0, ct1, cp1 = clipped
                    segments = self._split_segment_minutes(ct0, cp0, ct1, cp1)
                    try:
                        for seg_minute, a, pa, b, pb in segments:
                            seg_dt = (b - a).total_seconds()
                            energy = segment_directional_energy_wh(
                                pa, pb, seg_dt, signed=signed)
                            if any(self._is_channel_finalized(
                                    seg_minute, name)
                                   for name, _component, _signed in specs):
                                for name, _component, _signed in specs:
                                    def update_skipped(
                                            stat: dict[str, Any],
                                            gap_dt: float = seg_dt) -> None:
                                        self._increment_gap(
                                            stat, max_gap_s=gap_dt)
                                    self._channel_adjust(
                                        seg_minute, name, update_skipped)
                                continue
                            mark_observed(seg_minute)
                            for name, component, _signed in specs:
                                delta = (energy["positive_wh"]
                                         if component == "positive"
                                         else energy["negative_wh"]
                                         if component == "negative"
                                         else energy["net_wh"])
                                self.counters[name]["value_wh"] = float(
                                    self.counters[name]["value_wh"]) + delta
                                stat = stat_for(seg_minute, name)
                                stat["delta_accum"] = float(
                                    stat.get("delta_accum") or 0.0) + delta
                                stat["covered"] = float(
                                    stat.get("covered") or 0.0) + seg_dt
                                if stat["delta_start_at"] is None:
                                    stat["delta_start_at"] = _iso(a)
                                stat["delta_end_at"] = _iso(b)
                                stat["last_covered_at"] = _iso(b)
                                current_gap = stat.get("max_gap_s")
                                if current_gap is None or \
                                        dt > float(current_gap):
                                    stat["max_gap_s"] = dt
                    except ValueError:
                        for name, _component, _signed in specs:
                            def update_invalid(
                                    stat: dict[str, Any]) -> None:
                                stat["invalid"] = int(
                                    stat.get("invalid") or 0) + 1
                                self._increment_gap(stat)
                            self._channel_adjust(
                                source_minute, name, update_invalid)
                            self.counters[name]["last_sample_at"] = None
                            self.counters[name]["last_source_value"] = None
                            self._touch_channel(name, sample_at)
                        continue
                    self._advance_integrated_until([source_name], ct1)
                    for name, _component, _signed in specs:
                        if not self._is_channel_finalized(
                                source_minute, name):
                            stat = stat_for(source_minute, name)
                            self._observe_counter_stat(
                                stat, name, sample_at)
                        self.counters[name]["last_sample_at"] = \
                            _iso(sample_at)
                        self.counters[name]["last_source_value"] = current
                        self._touch_channel(name, sample_at)
                    continue
                # First sample establishes baseline and counts as one valid
                # source observation without fabricating an interval.
                for name, _component, _signed in specs:
                    if self._is_channel_finalized(source_minute, name):
                        # Sample falls inside an already-emitted minute (for
                        # example after a cross-minute rollback): break
                        # continuity without recreating a duplicate row.
                        self.counters[name]["last_sample_at"] = None
                        self.counters[name]["last_source_value"] = None
                        self._touch_channel(name, sample_at)
                        continue
                    stat = stat_for(source_minute, name)
                    self._observe_counter_stat(stat, name, sample_at)
                    self.counters[name]["last_sample_at"] = _iso(sample_at)
                    self.counters[name]["last_source_value"] = current
                    self._touch_channel(name, sample_at)

            for name in self._summary_channels():
                if name in self.counters or pcu_energy_module_id(name) is not None:
                    continue
                channel_block = _CHANNEL_BLOCK.get(name)
                block_name = (channel_block[0] if channel_block is not None
                              else None)
                block = by_name.get(block_name) if block_name is not None else None
                block_unusable = bool(
                    block_name is not None and non_pcu_context and (
                        block is None or
                        block.get("outcome") != "success" or
                        not bool(block.get("fresh"))))
                if block_name is not None and non_pcu_context:
                    if block_unusable:
                        absent = self._channel_absent_after.get(name)
                        if absent is None or generated > absent:
                            self._channel_absent_after[name] = generated
                    else:
                        self._channel_absent_after.pop(name, None)
                if block_name is not None and block_name not in by_name:
                    # Absent blocks (for example synthetic snapshots without
                    # BMS data) do not create physical capture observations;
                    # missing rows are emitted when the frame seals/flushes.
                    continue
                if block_name is not None and not is_new_block(block_name):
                    continue
                sample = valid.get(name)
                capture_at = (capture_time_for(block_name)
                              if block_name is not None else None)
                if sample is not None and capture_at is None:
                    capture_at = _maybe_ts(sample.get("response_received_at"))
                invalid_capture = sample is not None and capture_at is None
                if invalid_capture:
                    sample = None
                if sample is None and block_unusable:
                    sample_at = generated
                else:
                    sample_at = (capture_at if capture_at is not None
                                 else generated)
                sample_minute = self._minute_of(sample_at)
                channel_finalized = self._is_channel_finalized(
                    sample_minute, name)
                if not channel_finalized:
                    mark_observed(sample_minute)

                def previous_for(channel: str):
                    candidate_stat = None
                    candidate_ts = None
                    for frame in self._open_buckets.values():
                        candidate = frame["stats"].get(channel)
                        if candidate is None:
                            continue
                        stamp = _maybe_ts(candidate.get("previous_sample_at"))
                        if stamp is not None and (
                                candidate_ts is None or stamp > candidate_ts):
                            candidate_ts = stamp
                            candidate_stat = candidate
                    return candidate_stat, candidate_ts

                if sample is None:
                    prev_stat, prev_ts = previous_for(name)
                    if invalid_capture and prev_stat is None:
                        def update_invalid(stat: dict[str, Any]) -> None:
                            stat["invalid"] = int(
                                stat.get("invalid") or 0) + 1
                        self._channel_adjust(
                            sample_minute, name, update_invalid)
                    if prev_stat is not None and prev_ts is not None:
                        if invalid_capture:
                            prev_stat["invalid"] = int(
                                prev_stat.get("invalid") or 0) + 1
                        self._increment_gap(prev_stat)
                        dt = (sample_at - prev_ts).total_seconds()
                        if dt > 0:
                            current_gap = prev_stat.get("max_gap_s")
                            if current_gap is None or dt > float(current_gap):
                                prev_stat["max_gap_s"] = dt
                        prev_stat["previous_sample_at"] = None
                    self._touch_channel(name, sample_at)
                    continue
                current = float(sample["value"])
                if channel_finalized:
                    prev_stat, prev_ts = previous_for(name)
                    late_dt = (sample_at - prev_ts).total_seconds() \
                        if prev_ts is not None else None
                    def update_late(
                            stat: dict[str, Any],
                            late_dt: float | None = late_dt) -> None:
                        stat["reset"] = int(stat.get("reset") or 0) + 1
                        self._increment_gap(
                            stat,
                            max_gap_s=(abs(late_dt)
                                       if late_dt is not None else None))
                    self._channel_adjust(
                        sample_minute, name, update_late)
                    self._touch_channel(name, sample_at)
                    continue
                stat_cur = stat_for(sample_minute, name)
                marker_at = self._restart_markers.pop(name, None)
                if marker_at is not None:
                    marker_dt = (sample_at - _parse_ts(marker_at)).total_seconds()
                    self._increment_gap(
                        stat_cur, max_gap_s=max(0.0, marker_dt))
                prev_stat, prev_ts = previous_for(name)
                if prev_stat is not None and prev_ts is not None:
                    dt = (sample_at - prev_ts).total_seconds()
                    if dt < 0:
                        stat_cur["reset"] = int(stat_cur.get("reset") or 0) + 1
                        self._increment_gap(stat_cur, max_gap_s=abs(dt))
                        prev_stat["previous_sample_at"] = None
                    elif dt == 0:
                        if prev_stat.get("last") is not None and \
                                math.isclose(float(prev_stat["last"]), current,
                                             rel_tol=1e-12, abs_tol=1e-12):
                            stat_cur["duplicates"] = int(
                                stat_cur.get("duplicates") or 0) + 1
                        else:
                            stat_cur["conflicts"] = int(
                                stat_cur.get("conflicts") or 0) + 1
                        self._touch_channel(name, sample_at)
                        continue
                    elif dt > self._coverage_max_gap_s(name):
                        self._increment_gap(stat_cur, max_gap_s=dt)
                        prev_stat["previous_sample_at"] = None
                    else:
                        for seg_minute, a, _pa, b, _pb in self._split_segment_minutes(
                                prev_ts, 0.0, sample_at, 1.0):
                            seg_dt = (b - a).total_seconds()
                            if self._is_channel_finalized(seg_minute, name):
                                def update_skipped(
                                        stat: dict[str, Any],
                                        gap_dt: float = seg_dt) -> None:
                                    self._increment_gap(
                                        stat, max_gap_s=gap_dt)
                                self._channel_adjust(
                                    seg_minute, name, update_skipped)
                                continue
                            seg_stat = stat_for(seg_minute, name)
                            seg_stat["covered"] = float(
                                seg_stat.get("covered") or 0.0) + seg_dt
                            seg_stat["last_covered_at"] = _iso(b)
                            current_gap = seg_stat.get("max_gap_s")
                            if current_gap is None or seg_dt > float(current_gap):
                                seg_stat["max_gap_s"] = seg_dt
                            mark_observed(seg_minute)
                        prev_stat["previous_sample_at"] = None
                if stat_cur["count"] == 0:
                    stat_cur["first"] = current
                    stat_cur["first_at"] = _iso(sample_at)
                    stat_cur["min"] = current
                    stat_cur["max"] = current
                else:
                    stat_cur["min"] = min(stat_cur["min"], current)
                    stat_cur["max"] = max(stat_cur["max"], current)
                stat_cur["count"] = int(stat_cur.get("count") or 0) + 1
                stat_cur["sum"] = float(stat_cur.get("sum") or 0.0) + current
                stat_cur["last"] = current
                stat_cur["last_at"] = _iso(sample_at)
                stat_cur["previous_sample_at"] = _iso(sample_at)
                self._touch_channel(name, sample_at)

            completed.extend(self._finalize_open_frames())
            completed.extend(self._finalize_pcu_rows(now=generated))
            self._last_block_observations.update(pending_block_keys)
            if self._last_checkpoint_at is None:
                self._last_checkpoint_at = generated
            checkpoint_due = (
                (generated - self._last_checkpoint_at).total_seconds()
                >= self.checkpoint_interval_s)
            if checkpoint_due:
                self._last_checkpoint_at = generated
            return completed, checkpoint_due

    @staticmethod
    def _decoded_pcu_block_values(block_name: str,
                                  block: Any) -> dict[str, float] | None:
        if not isinstance(block, Mapping):
            return None
        if block.get("outcome") != "success" or not block.get("fresh"):
            return None
        if block.get("attribution_withheld") is True or \
                block.get("module_identity_verified") is False:
            return None
        raw = block.get("raw_words")
        if not isinstance(raw, list):
            return None
        try:
            return {item["name"]: float(item["value"])
                    for item in decode_block_fields(
                        block_name, raw, catalogue_id="sofar_hyd_g3_v06",
                        catalogue_version="0.6.0")}
        except Exception:
            return None

    def _selected_pcu_observation(
            self, blocks: Mapping[str, Mapping[str, Any]],
            generated: datetime
    ) -> dict[str, Any] | None:
        """Extract one actual selected-PCU observation from snapshot evidence.

        Repeated snapshots carrying the same cached block retain the original
        ``response_received_at`` timestamp so integration can deduplicate them.
        Invalid selector attribution returns an explicit invalid observation at
        the block's actual response timestamp so continuity is broken rather
        than integrating the previous cached value.
        """
        names = ("pcu_selector", "pcu_state_temperature", "pcu_electrical")
        if not any(name in blocks for name in names):
            return None
        selector_check = None
        for name in names:
            block = blocks.get(name)
            if isinstance(block, Mapping) and isinstance(
                    block.get("selector_check"), Mapping):
                selector_check = block.get("selector_check")
                break
        electrical_block = blocks.get("pcu_electrical")
        electrical_captured_raw = (
            electrical_block.get("response_received_at")
            if isinstance(electrical_block, Mapping) else None)
        electrical_captured_at = _maybe_ts(electrical_captured_raw)
        # Valid integration requires the electrical block's own capture
        # timestamp; never borrow another block's newer timestamp or fall back
        # to snapshot cadence for cached raw words. A missing timestamp is an
        # invalid observation that breaks continuity instead.
        captured_raw = electrical_captured_raw if electrical_captured_at else None
        if captured_raw is None:
            for name in ("pcu_state_temperature", "pcu_selector"):
                block = blocks.get(name)
                if isinstance(block, Mapping):
                    candidate = block.get("response_received_at")
                    if _maybe_ts(candidate) is not None:
                        captured_raw = candidate
                        break
        if captured_raw is None and isinstance(selector_check, Mapping):
            for key in ("after_response_received_at",
                        "before_response_received_at"):
                candidate = selector_check.get(key)
                if _maybe_ts(candidate) is not None:
                    captured_raw = candidate
                    break
        captured_at = _maybe_ts(captured_raw) or _utc(generated)
        candidate_modules: set[int] = set()

        def add_candidate(value: Any) -> None:
            if isinstance(value, bool):
                return
            try:
                module = int(value)
            except (TypeError, ValueError):
                return
            if 1 <= module <= 32:
                candidate_modules.add(module)

        if isinstance(selector_check, Mapping):
            for key in ("selector_before", "selector_after",
                        "identity_module_id"):
                add_candidate(selector_check.get(key))
            for key in ("before_raw", "after_raw"):
                raw = selector_check.get(key)
                if isinstance(raw, (list, tuple)) and len(raw) == 1:
                    add_candidate(raw[0])
        selector_vals = self._decoded_pcu_block_values(
            "pcu_selector", blocks.get("pcu_selector"))
        if selector_vals:
            add_candidate(selector_vals.get("pcu_selector"))
        if not candidate_modules:
            for name in names:
                block = blocks.get(name)
                if not isinstance(block, Mapping):
                    continue
                for raw_key in ("raw_words", "withheld_raw_words"):
                    raw = block.get(raw_key)
                    if name == "pcu_selector" and isinstance(
                            raw, (list, tuple)) and len(raw) == 1:
                        add_candidate(raw[0])
        attribution_reason = pcu_attribution_withheld_reason(
            {"blocks": blocks}, "pcu_electrical")
        pcu_vals = self._decoded_pcu_block_values(
            "pcu_electrical", blocks.get("pcu_electrical"))
        module = None
        if selector_vals is not None:
            candidate = selector_vals.get("pcu_selector")
            if _finite(candidate) and float(candidate).is_integer() and \
                    1 <= int(candidate) <= 32:
                module = int(candidate)
                add_candidate(module)
        power = (pcu_vals.get("pcu_selected_lv_power_w")
                 if pcu_vals is not None else None)
        valid = bool(
            electrical_captured_at is not None and
            attribution_reason is None and pcu_vals is not None and
            selector_vals is not None and module is not None and
            _finite(power))
        if valid:
            return {
                "valid": True, "module": module, "power": float(power),
                "captured_at": captured_at, "modules": [module],
                "reason": None,
            }
        reason = attribution_reason or (
            "pcu_selector_unavailable" if selector_vals is None
            else "pcu_measurement_unavailable")
        return {
            "valid": False, "module": None, "power": None,
            "captured_at": captured_at,
            "modules": sorted(candidate_modules), "reason": reason,
        }

    def _energy_sources(
            self, blocks: Mapping[str, Any]
    ) -> dict[str, float | None]:
        def values(block_name: str) -> dict[str, float] | None:
            block = blocks.get(block_name)
            if not isinstance(block, Mapping):
                return None
            if block.get("outcome") != "success" or not block.get("fresh"):
                return None
            if block.get("attribution_withheld") is True or \
                    block.get("module_identity_verified") is False:
                return None
            raw = block.get("raw_words")
            if not isinstance(raw, list):
                return None
            try:
                return {item["name"]: float(item["value"])
                        for item in decode_block_fields(
                            block_name, raw, catalogue_id="sofar_hyd_g3_v06",
                            catalogue_version="0.6.0")}
            except Exception:
                return None

        battery = values("battery")
        pv = values("pv")
        ac = values("ac")
        load = values("load_total")
        load_l1 = values("load_l1")
        load_l2 = values("load_l2")
        load_l3 = values("load_l3")

        def bvals(block_values, name):
            return block_values.get(name) if block_values else None
        pv1 = bvals(pv, "pv1_power")
        pv2 = bvals(pv, "pv2_power")
        return {
            "battery1_power": bvals(battery, "battery1_power"),
            "pv1_power": pv1,
            "pv2_power": pv2,
            "pv_total": (pv1 + pv2 if pv and pv1 is not None and pv2 is not None
                         else None),
            "inverter_active_power_total": bvals(ac, "inverter_active_power_total"),
            "pcc_active_power_total": bvals(ac, "pcc_active_power_total"),
            "load_active_power_total": bvals(load, "load_active_power_total"),
            "inverter_active_power_l1": bvals(ac, "inverter_active_power_l1"),
            "inverter_active_power_l2": bvals(ac, "inverter_active_power_l2"),
            "inverter_active_power_l3": bvals(ac, "inverter_active_power_l3"),
            "pcc_active_power_l1": bvals(ac, "pcc_active_power_l1"),
            "pcc_active_power_l2": bvals(ac, "pcc_active_power_l2"),
            "pcc_active_power_l3": bvals(ac, "pcc_active_power_l3"),
            "load_active_power_l1": bvals(load_l1, "load_active_power_l1"),
            "load_active_power_l2": bvals(load_l2, "load_active_power_l2"),
            "load_active_power_l3": bvals(load_l3, "load_active_power_l3"),
        }

    def _build_summary_row(
            self, bucket_start: datetime, name: str,
            stat: Mapping[str, Any] | None, *,
            bucket_observed: bool,
            pcu_present: bool = False) -> dict[str, Any] | None:
        expected = 60.0
        is_counter = name in self.counters
        unit = "Wh" if is_counter else _CHANNEL_UNIT.get(name, "")
        has_interval = bool(
            stat is not None and (
                float(stat.get("covered") or 0.0) > 0 or
                stat.get("delta_start_at") is not None or
                stat.get("delta_end_at") is not None))
        if stat is None or (int(stat.get("count") or 0) == 0 and
                            not has_interval):
            if not bucket_observed and not pcu_present:
                return None
            gaps = int((stat or {}).get("gaps") or 0)
            return {
                "device_id": self.device_id,
                "bucket_start": _iso(bucket_start),
                "channel": name, "unit": unit, "value": None,
                "min_value": None, "max_value": None,
                "first_value": None, "last_value": None,
                "sample_count": 0, "covered_seconds": 0.0,
                "expected_seconds": expected,
                "gap_count": max(1, gaps),
                "quality": "missing", "delta_wh": None,
                "first_seen_at": None, "last_seen_at": None,
                "delta_start_at": None, "delta_end_at": None,
                "integration_basis": "missing_no_valid_source",
                "max_gap_s": (stat or {}).get("max_gap_s"),
                "quality_details": {
                    "expected_seconds": expected,
                    "covered_seconds": 0.0,
                    "valid_source_count": 0,
                    "max_gap_s": (stat or {}).get("max_gap_s"),
                    "duplicates": int((stat or {}).get("duplicates") or 0),
                    "conflicts": int((stat or {}).get("conflicts") or 0),
                },
            }
        covered = float(stat.get("covered") or 0.0)
        gap_count = int(stat.get("gaps") or 0)
        duplicates = int(stat.get("duplicates") or 0)
        conflicts = int(stat.get("conflicts") or 0)
        reset_count = int(stat.get("reset") or 0)
        max_gap_value = stat.get("max_gap_s")
        last_covered_raw = (
            stat.get("last_covered_at") or
            (stat.get("delta_end_at") if is_counter else None) or
            stat.get("last_at"))
        last_covered = _maybe_ts(last_covered_raw) \
            if last_covered_raw else None
        bucket_end = bucket_start + timedelta(seconds=expected)
        if last_covered is not None and last_covered < bucket_end:
            trailing_s = (bucket_end - last_covered).total_seconds()
            if trailing_s > 1e-6:
                gap_count += 1
                if max_gap_value is None or \
                        trailing_s > float(max_gap_value):
                    max_gap_value = trailing_s
        if is_counter:
            value = float(stat.get("last") or 0.0)
            delta = float(stat.get("delta_accum") or 0.0)
            delta_start_at = stat.get("delta_start_at")
            delta_end_at = stat.get("delta_end_at")
            if delta_start_at is None or delta_end_at is None:
                # Keep explicit row boundaries unavailable rather than
                # pretending a bucket label is an integration interval.
                delta = delta if covered > 0 else 0.0
            integration_basis = (
                ENERGY_SUMMARY_INTEGRATION_BASIS
                if delta_start_at is not None and delta_end_at is not None
                else "no_integrated_interval_valid_samples_only")
            delta_start_row = delta_start_at
            delta_end_row = delta_end_at
        else:
            value = float(stat.get("sum") or 0.0) / int(stat.get("count") or 1)
            delta = None
            delta_start_row = stat.get("first_at")
            delta_end_row = stat.get("last_at")
            integration_basis = "mean_of_valid_samples_sample_bounds"
        if covered >= 0.8 * expected and gap_count == 0 and \
                conflicts == 0 and reset_count == 0:
            quality = "complete"
        elif int(stat.get("count") or 0) > 0 or covered > 0 or \
                delta_start_row is not None:
            quality = "partial"
        else:
            quality = "missing"
        return {
            "device_id": self.device_id,
            "bucket_start": _iso(bucket_start),
            "channel": name, "unit": unit, "value": value,
            "min_value": stat.get("min"), "max_value": stat.get("max"),
            "first_value": stat.get("first"),
            "last_value": stat.get("last"),
            "sample_count": int(stat.get("count") or 0),
            "covered_seconds": round(covered, 6),
            "expected_seconds": expected,
            "gap_count": gap_count, "quality": quality,
            "delta_wh": delta,
            "first_seen_at": stat.get("first_at"),
            "last_seen_at": stat.get("last_at"),
            "delta_start_at": delta_start_row,
            "delta_end_at": delta_end_row,
            "integration_basis": integration_basis,
            "max_gap_s": max_gap_value,
            "quality_details": {
                "expected_seconds": expected,
                "covered_seconds": covered,
                "valid_source_count": int(stat.get("count") or 0),
                "max_gap_s": max_gap_value,
                "duplicates": duplicates,
                "conflicts": conflicts,
                "reset_count": reset_count,
                "invalid": int(stat.get("invalid") or 0),
                "delta_accum_wh": (
                    float(stat.get("delta_accum") or 0.0)
                    if is_counter else None),
            },
        }

    def _finalize_pcu_rows(self, *, final: bool = False,
                           now: datetime | None = None
                           ) -> list[dict[str, Any]]:
        """Finalize PCU capture buckets once a later capture seals the tail.

        PCU captures are sparse (up to 60-90 s apart) and a linear segment can
        cross a UTC minute boundary.  The tail segment for bucket B is only
        known when the next capture arrives after B's end, so PCU rows remain
        pending until that capture (or the bounded max-gap timeout, or an
        explicit flush/shutdown) instead of emitting a prematurely truncated
        bucket that would lose exact interval energy/coverage.
        """
        rows: list[dict[str, Any]] = []
        pcu_channels = [
            name for name in self._summary_channels()
            if pcu_energy_module_id(name) is not None]
        if not pcu_channels:
            return rows
        buckets = sorted(
            set(self._pcu_bucket_stats) | set(self._pcu_bucket_observed) |
            set(self._pcu_bucket_finalized))
        for bucket_start in buckets:
            stats = self._pcu_bucket_stats.get(bucket_start) or {}
            frame = self._open_buckets.get(bucket_start)
            observed = (bool(frame["observed"]) if frame is not None else
                        bool(self._pcu_bucket_observed.get(
                            bucket_start, False)))
            bucket_end = bucket_start + timedelta(seconds=60)
            finalized = set(self._pcu_bucket_finalized.get(bucket_start, ()))
            pending_any = False
            for name in pcu_channels:
                if name in finalized:
                    continue
                if self._is_channel_finalized(bucket_start, name):
                    stats.pop(name, None)
                    finalized.add(name)
                    continue
                module = pcu_energy_module_id(name)
                if not final:
                    last_event = self._pcu_last_event_at.get(module)
                    max_gap = float(self._pcu_max_gap_s.get(
                        module, PCU_ENERGY_MAX_GAP_S))
                    sealed = bool(
                        last_event is not None and last_event >= bucket_end)
                    if not sealed and now is not None:
                        sealed = now >= bucket_end + timedelta(seconds=max_gap)
                    if not sealed:
                        pending_any = True
                        continue
                stat = stats.get(name)
                row = self._build_summary_row(
                    bucket_start, name, stat,
                    bucket_observed=observed,
                    pcu_present=bool(stats))
                if row is not None:
                    rows.append(row)
                self._mark_channel_finalized(bucket_start, name)
                stats.pop(name, None)
                finalized.add(name)
            if finalized:
                self._pcu_bucket_finalized[bucket_start] = finalized
            if pending_any and not final:
                self._pcu_bucket_observed[bucket_start] = observed
                continue
            self._pcu_bucket_stats.pop(bucket_start, None)
            self._pcu_bucket_observed.pop(bucket_start, None)
            self._pcu_bucket_finalized.pop(bucket_start, None)
        return rows

    def _finalize_open_frames(
            self, *, final: bool = False) -> list[dict[str, Any]]:
        """Seal per-channel minute frames once physical captures bracket them.

        A channel's minute window is half-open ``[start, end)``.  Its row is
        only emitted after that same channel has a physical capture at or
        after ``end`` (which brackets all interval tails inside the window),
        or on explicit finalization/flush.  Snapshot publication timestamps
        and faster unrelated channels can therefore never seal a slower
        channel early or misattribute a cross-boundary interval.
        """
        with self._lock:
            rows: list[dict[str, Any]] = []
            pcu_channels = {
                name for name in self._summary_channels()
                if pcu_energy_module_id(name) is not None}
            channels = [
                name for name in self._summary_channels()
                if name not in pcu_channels]
            for bucket_start in sorted(list(self._open_buckets)):
                frame = self._open_buckets.get(bucket_start)
                if frame is None:
                    continue
                stats = frame["stats"]
                for name in list(stats):
                    if name in pcu_channels:
                        stat = stats.pop(name)
                        self._pcu_bucket_stats.setdefault(
                            bucket_start, {})[name] = stat
                pcu_all_finalized = bool(pcu_channels) and all(
                    self._is_channel_finalized(bucket_start, name)
                    for name in pcu_channels)
                if pcu_channels and not pcu_all_finalized and (
                        self.pcu_modules or
                        bucket_start in self._pcu_bucket_stats or
                        bucket_start in self._pcu_bucket_observed):
                    self._pcu_bucket_observed[bucket_start] = bool(
                        self._pcu_bucket_observed.get(bucket_start, False) or
                        bool(frame["observed"]))
                bucket_end = bucket_start + timedelta(seconds=60)
                finalized = frame["finalized"]
                for name in channels:
                    if name in finalized:
                        continue
                    if self._is_channel_finalized(bucket_start, name):
                        finalized.add(name)
                        stats.pop(name, None)
                        continue
                    stat = stats.get(name)
                    last_seen = self._channel_last_seen_at.get(name)
                    if final:
                        sealed = True
                    elif last_seen is not None:
                        absent_after = self._channel_absent_after.get(name)
                        sealed = (last_seen >= bucket_end or (
                            absent_after is not None and
                            absent_after >= bucket_end and
                            absent_after > last_seen))
                        if sealed and last_seen < bucket_end and stat:
                            previous_at = stat.get("previous_sample_at")
                            if isinstance(previous_at, str) and previous_at:
                                self._restart_markers.setdefault(
                                    name, previous_at)
                    else:
                        # No physical capture for this channel has ever been
                        # observed.  Emit its missing row only once no observed
                        # channel in this frame is still awaiting its own
                        # bracketing capture.
                        pending_observed = any(
                            other not in finalized and
                            self._channel_last_seen_at.get(other) is not None
                            and self._channel_last_seen_at[other] < bucket_end
                            for other in channels)
                        sealed = bool(frame["observed"]) and not pending_observed
                    if not sealed:
                        continue
                    row = self._build_summary_row(
                        bucket_start, name, stat,
                        bucket_observed=bool(frame["observed"]))
                    if row is not None:
                        rows.append(row)
                    self._mark_channel_finalized(bucket_start, name)
                    finalized.add(name)
                    stats.pop(name, None)
                frame["finalized"] = finalized
                if final or all(name in finalized for name in channels):
                    self._open_buckets.pop(bucket_start, None)
            self._sync_active_bucket()
            return rows

    def _finalize_bucket(self) -> list[dict[str, Any]]:
        return self._finalize_open_frames(final=True)

    def flush(self, snapshot: Mapping[str, Any] | None = None,
              generated: datetime | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows: list[dict[str, Any]] = []
            if snapshot is not None and generated is not None:
                completed, _ = self.ingest(snapshot, [], generated)
                rows.extend(completed)
            rows.extend(self._finalize_open_frames(final=True))
            rows.extend(self._finalize_pcu_rows(final=True))
            self._open_buckets.clear()
            self._channel_last_seen_at.clear()
            self._channel_absent_after.clear()
            self._finalized_channels.clear()
            self._pending_channel_adjustments.clear()
            self._sync_active_bucket()
            return rows

    def checkpoint(self) -> dict[str, Any]:
        with self._lock:
            payload: dict[str, Any] = {
                "schema": ENERGY_CHECKPOINT_SCHEMA_V2,
                "checkpoint_version": ENERGY_CHECKPOINT_VERSION,
                "device_id": self.device_id,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "checkpoint_interval_s": self.checkpoint_interval_s,
                "max_uncheckpointed_loss_s": self.checkpoint_interval_s,
                "max_uncheckpointed_loss_basis": (
                    "energy checkpoint interval; a crash may lose at most "
                    "the uncheckpointed integration interval and an explicit "
                    "continuity reset/gap is recorded on restart"),
                "counters": copy.deepcopy(self.counters),
                "pcu_modules": sorted(self.pcu_modules),
                "last_sequence": self._last_sequence,
                "restart_markers": copy.deepcopy(self._restart_markers),
                "integrated_until": copy.deepcopy(self._integrated_until),
                "last_block_observations":
                    copy.deepcopy(self._last_block_observations),
                "bucket": {
                    "bucket_start": _iso(self.bucket_start) if self.bucket_start else None,
                    "bucket_stats": copy.deepcopy(self.bucket_stats),
                    "bucket_failed": bool(self.bucket_failed),
                    "bucket_observed": bool(self.bucket_observed),
                },
                "open_buckets": {
                    _iso(minute): {
                        "bucket_stats": copy.deepcopy(frame["stats"]),
                        "bucket_observed": bool(frame["observed"]),
                        "bucket_failed": bool(frame["failed"]),
                        "finalized": sorted(frame["finalized"]),
                    }
                    for minute, frame in sorted(self._open_buckets.items())
                },
                "channel_last_seen_at": {
                    name: _iso(seen)
                    for name, seen in sorted(
                        self._channel_last_seen_at.items())
                },
                "channel_absent_after": {
                    name: _iso(absent)
                    for name, absent in sorted(
                        self._channel_absent_after.items())
                },
                "pcu_bucket_stats": {
                    _iso(minute): copy.deepcopy(stats)
                    for minute, stats in self._pcu_bucket_stats.items()
                },
                "pcu_bucket_observed": {
                    _iso(minute): bool(observed)
                    for minute, observed in self._pcu_bucket_observed.items()
                },
                "pcu_bucket_finalized": {
                    _iso(minute): sorted(channels)
                    for minute, channels in self._pcu_bucket_finalized.items()
                },
                "pcu_max_gap_s": {
                    str(module): float(gap)
                    for module, gap in self._pcu_max_gap_s.items()
                },
            }
            payload["checksum"] = _energy_checkpoint_checksum(payload)
            return payload


class SummaryStore:
    """Bounded SQLite store for minute/hour/day compact aggregates."""

    _EXTRA_COLUMNS = (
        ("delta_start_at", "TEXT"),
        ("delta_end_at", "TEXT"),
        ("integration_basis", "TEXT"),
        ("quality_details", "TEXT"),
        ("max_gap_s", "REAL"),
        ("bms_scaling_profile", "TEXT"),
        ("bms_scaling_provenance", "TEXT"),
    )

    def __init__(self, path: str | Path, *, device_id: str,
                 minute_retention_days: int = DEFAULT_MINUTE_RETENTION_DAYS,
                 hour_retention_days: int = DEFAULT_HOUR_RETENTION_DAYS,
                 day_retention_days: int = DEFAULT_DAY_RETENTION_DAYS,
                 bms_scaling_profile: str | None = None):
        self.path = Path(path).expanduser()
        self.device_id = device_id
        self.bms_scaling_profile = bms_scaling_profile
        self._legacy_null_provenance = SUMMARY_BMS_NULL_PROVENANCE_NONE
        self.minute_retention_days = int(minute_retention_days)
        self.hour_retention_days = int(hour_retention_days)
        self.day_retention_days = int(day_retention_days)
        self._lock = threading.RLock()
        self._meta_lock = threading.RLock()
        self._meta_counts: dict[str, int] = {
            "minute": 0, "hour": 0, "day": 0}
        self._meta_oldest: str | None = None
        self._meta_newest: str | None = None
        self._metadata_ready = False
        self._known_total_changes: int | None = None
        self._meta_writing = False
        self._metadata_refreshing = False
        self._closed = False
        self._last_error: str | None = None
        ensure_private_parent(self.path)
        ensure_private_dir(self.path.parent)
        self.db = sqlite3.connect(str(self.path), timeout=5.0,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        secure_sqlite_files(self.path)
        self._init_schema()
        secure_sqlite_files(self.path)

    def _init_schema(self) -> None:
        with self._lock:
            self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA auto_vacuum=INCREMENTAL;
            CREATE TABLE IF NOT EXISTS summary_meta(
              key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS summary_rows(
              summary_id INTEGER PRIMARY KEY AUTOINCREMENT,
              device_id TEXT NOT NULL,
              resolution TEXT NOT NULL,
              bucket_start TEXT NOT NULL,
              channel TEXT NOT NULL,
              unit TEXT NOT NULL,
              value REAL,
              min_value REAL,
              max_value REAL,
              first_value REAL,
              last_value REAL,
              sample_count INTEGER NOT NULL,
              covered_seconds REAL NOT NULL,
              expected_seconds REAL NOT NULL,
              gap_count INTEGER NOT NULL,
              quality TEXT NOT NULL,
              delta_wh REAL,
              first_seen_at TEXT,
              last_seen_at TEXT,
              delta_start_at TEXT,
              delta_end_at TEXT,
              integration_basis TEXT,
              quality_details TEXT,
              max_gap_s REAL,
              bms_scaling_profile TEXT,
              bms_scaling_provenance TEXT,
              UNIQUE(device_id, resolution, bucket_start, channel)
            );
            CREATE INDEX IF NOT EXISTS summary_lookup
              ON summary_rows(device_id, channel, resolution, bucket_start, summary_id);
            CREATE INDEX IF NOT EXISTS summary_bucket
              ON summary_rows(device_id, resolution, bucket_start);
            """)
            existing = {
                row[1] for row in self.db.execute(
                    "PRAGMA table_info(summary_rows)").fetchall()
            }
            existing_meta = {
                row["key"]: row["value"]
                for row in self.db.execute(
                    "SELECT key, value FROM summary_meta").fetchall()
            }
            counts, bounds, existing_rows = self._query_metadata_locked()
            had_per_row_bms_provenance = (
                "bms_scaling_profile" in existing and
                "bms_scaling_provenance" in existing)
            for column, column_type in self._EXTRA_COLUMNS:
                if column not in existing:
                    self.db.execute(
                        f"ALTER TABLE summary_rows ADD COLUMN {column} {column_type}")
            self.db.execute(
                "INSERT OR REPLACE INTO summary_meta(key,value) VALUES('schema',?)",
                (SUMMARY_CONTRACT,))
            self.db.execute(
                "INSERT OR REPLACE INTO summary_meta(key,value) VALUES('schema_version',?)",
                (SUMMARY_SCHEMA_VERSION,))
            # A single global profile key was written by bbd982b without
            # per-row provenance.  Existing legacy rows from a pre-scaling
            # generation are known documented-baseline rows; rows from a
            # database carrying that global key are mixed/ambiguous and must
            # never be inferred from value magnitude.
            legacy_null = existing_meta.get(SUMMARY_BMS_NULL_PROVENANCE_KEY)
            if legacy_null is None:
                if existing_rows <= 0:
                    legacy_null = SUMMARY_BMS_NULL_PROVENANCE_NONE
                elif had_per_row_bms_provenance:
                    legacy_null = SUMMARY_BMS_NULL_PROVENANCE_AMBIGUOUS
                elif "bms_scaling_profile" in existing_meta:
                    legacy_null = SUMMARY_BMS_NULL_PROVENANCE_AMBIGUOUS
                else:
                    legacy_null = SUMMARY_BMS_NULL_PROVENANCE_LEGACY
                self.db.execute(
                    "INSERT INTO summary_meta(key,value) VALUES(?,?)",
                    (SUMMARY_BMS_NULL_PROVENANCE_KEY, legacy_null))
            self._legacy_null_provenance = str(legacy_null)
            self.db.commit()
            with self._meta_lock:
                self._meta_counts = counts
                self._meta_oldest = bounds[0]
                self._meta_newest = bounds[1]
                self._metadata_ready = True
                self._known_total_changes = self.db.total_changes

    def _query_metadata_locked(self) -> tuple[dict[str, int], tuple[str | None, str | None], int]:
        """One-time/on-demand metadata refresh; never used on the status hot path."""
        counts = {"minute": 0, "hour": 0, "day": 0}
        for row in self.db.execute(
                "SELECT resolution, COUNT(*) FROM summary_rows GROUP BY resolution"):
            resolution = str(row[0])
            if resolution in counts:
                counts[resolution] = int(row[1])
        raw_bounds = self.db.execute(
            "SELECT MIN(bucket_start), MAX(bucket_start) FROM summary_rows"
        ).fetchone()
        bounds = (raw_bounds[0], raw_bounds[1]) if raw_bounds else (None, None)
        return counts, bounds, sum(counts.values())

    def _begin_metadata_write_locked(self) -> None:
        """Mark a writer/prune transaction in progress before its first SQL."""
        with self._meta_lock:
            self._meta_writing = True

    def _commit_metadata_write_locked(
            self, *, counts_delta: Mapping[str, int] | None = None,
            inserted_buckets: Iterable[str] | None = None,
            bounds: tuple[str | None, str | None] | None = None) -> None:
        """Apply metadata deltas only after the SQLite commit has succeeded."""
        with self._meta_lock:
            if self._metadata_ready:
                for resolution, delta in (counts_delta or {}).items():
                    current = self._meta_counts.get(resolution, 0)
                    self._meta_counts[resolution] = max(
                        0, current + int(delta))
                for bucket in inserted_buckets or ():
                    self._update_bounds_meta_locked(bucket)
                if bounds is not None:
                    self._meta_oldest, self._meta_newest = bounds
            self._sync_metadata_change_counter_locked()

    def _abort_metadata_write_locked(self) -> None:
        """Synchronize the change counter after rollback without touching metadata."""
        with self._meta_lock:
            self._sync_metadata_change_counter_locked()

    def _sync_metadata_change_counter_locked(self) -> None:
        try:
            self._known_total_changes = self.db.total_changes
        except sqlite3.Error:
            self._known_total_changes = None

    def _end_metadata_write_locked(self) -> None:
        with self._meta_lock:
            self._sync_metadata_change_counter_locked()
            self._meta_writing = False

    def _recompute_metadata(self) -> tuple[str | None, dict[str, int], tuple[str | None, str | None]]:
        with self._meta_lock:
            if self._metadata_refreshing:
                return (None, dict(self._meta_counts),
                        (self._meta_oldest, self._meta_newest))
            self._metadata_refreshing = True
        try:
            with self._lock:
                try:
                    counts, bounds, _total = self._query_metadata_locked()
                except sqlite3.Error as exc:
                    reason = "sqlite_read_only_inspection_failed"
                    self._last_error = f"{type(exc).__name__}: {exc}"
                    with self._meta_lock:
                        self._metadata_ready = False
                    return reason, {"minute": 0, "hour": 0, "day": 0}, (None, None)
                with self._meta_lock:
                    self._meta_counts = counts
                    self._meta_oldest = bounds[0]
                    self._meta_newest = bounds[1]
                    self._metadata_ready = True
                    try:
                        self._known_total_changes = self.db.total_changes
                    except sqlite3.Error:
                        self._known_total_changes = None
                return None, counts, bounds
        finally:
            with self._meta_lock:
                self._metadata_refreshing = False

    def _update_bounds_meta_locked(self, bucket_start: str | None) -> None:
        if not isinstance(bucket_start, str) or not bucket_start:
            return
        if self._meta_oldest is None or bucket_start < self._meta_oldest:
            self._meta_oldest = bucket_start
        if self._meta_newest is None or bucket_start > self._meta_newest:
            self._meta_newest = bucket_start

    def _recompute_bounds_after_prune_locked(self) -> tuple[str | None, str | None]:
        mins: list[str] = []
        maxs: list[str] = []
        for resolution in ("minute", "hour", "day"):
            first = self.db.execute(
                """SELECT bucket_start FROM summary_rows
                   INDEXED BY summary_bucket
                   WHERE device_id=? AND resolution=?
                   ORDER BY bucket_start ASC LIMIT 1""",
                (self.device_id, resolution)).fetchone()
            last = self.db.execute(
                """SELECT bucket_start FROM summary_rows
                   INDEXED BY summary_bucket
                   WHERE device_id=? AND resolution=?
                   ORDER BY bucket_start DESC LIMIT 1""",
                (self.device_id, resolution)).fetchone()
            if first is not None:
                mins.append(str(first[0]))
            if last is not None:
                maxs.append(str(last[0]))
        return (min(mins) if mins else None, max(maxs) if maxs else None)

    @staticmethod
    def _bucket(dt: datetime, resolution: str) -> datetime:
        if resolution == "day":
            return dt.replace(hour=0, minute=0, second=0, microsecond=0)
        if resolution == "hour":
            return dt.replace(minute=0, second=0, microsecond=0)
        return dt.replace(second=0, microsecond=0)

    @staticmethod
    def _json_field(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _parse_details(value: Any) -> dict[str, Any]:
        if isinstance(value, Mapping):
            return dict(value)
        if isinstance(value, str) and value:
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                return {"raw": value}
            return parsed if isinstance(parsed, dict) else {"raw": parsed}
        return {}

    def _row_dict(self, row: Any) -> dict[str, Any]:
        if isinstance(row, Mapping):
            return dict(row)
        return {key: row[key] for key in row.keys()}

    def _new_row_bms_scaling(
            self, row: Mapping[str, Any]) -> tuple[str | None, str | None]:
        if row.get("channel") not in BMS_LOCAL_HISTORY_CHANNELS:
            return None, None
        if "bms_scaling_profile" in row or \
                "bms_scaling_provenance" in row:
            return row.get("bms_scaling_profile"), \
                row.get("bms_scaling_provenance")
        if self.bms_scaling_profile:
            return str(self.bms_scaling_profile), \
                BMS_SCALING_PROVENANCE_FIRMWARE
        return BMS_SCALING_PROFILE_DOCUMENTED_BASELINE, \
            BMS_SCALING_PROVENANCE_DOCUMENTED

    def _effective_bms_scaling(
            self, row: Mapping[str, Any], *,
            legacy_null_provenance: str | None = None
    ) -> tuple[str | None, str | None, bool]:
        if row.get("channel") not in BMS_LOCAL_HISTORY_CHANNELS:
            return None, None, False
        profile = row.get("bms_scaling_profile")
        provenance = row.get("bms_scaling_provenance")
        if profile is None and provenance is None:
            null_mode = (legacy_null_provenance
                         if legacy_null_provenance is not None
                         else self._legacy_null_provenance)
            if null_mode == SUMMARY_BMS_NULL_PROVENANCE_LEGACY:
                return (BMS_SCALING_PROFILE_DOCUMENTED_BASELINE,
                        BMS_SCALING_PROVENANCE_LEGACY, False)
            if null_mode == SUMMARY_BMS_NULL_PROVENANCE_AMBIGUOUS:
                return (None, BMS_SCALING_PROVENANCE_AMBIGUOUS_GLOBAL, True)
            return (None, BMS_SCALING_PROVENANCE_AMBIGUOUS_MISSING, True)
        if not profile or not provenance or \
                str(provenance).startswith("ambiguous"):
            return (None,
                    str(provenance or
                        BMS_SCALING_PROVENANCE_AMBIGUOUS_MISSING),
                    True)
        return str(profile), str(provenance), False

    def _insert_minute_row(self, row: Mapping[str, Any]) -> None:
        profile, provenance = self._new_row_bms_scaling(row)
        self.db.execute("""INSERT INTO summary_rows(
            device_id,resolution,bucket_start,channel,unit,value,
            min_value,max_value,first_value,last_value,sample_count,
            covered_seconds,expected_seconds,gap_count,quality,
            delta_wh,first_seen_at,last_seen_at,delta_start_at,delta_end_at,
            integration_basis,quality_details,max_gap_s,
            bms_scaling_profile,bms_scaling_provenance)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (row.get("device_id"), "minute", row.get("bucket_start"),
             row.get("channel"), row.get("unit"), row.get("value"),
             row.get("min_value"), row.get("max_value"),
             row.get("first_value"), row.get("last_value"),
             int(row.get("sample_count") or 0),
             float(row.get("covered_seconds") or 0.0),
             float(row.get("expected_seconds") or 60.0),
             int(row.get("gap_count") or 0), row.get("quality"),
             row.get("delta_wh"), row.get("first_seen_at"),
             row.get("last_seen_at"), row.get("delta_start_at"),
             row.get("delta_end_at"), row.get("integration_basis"),
             self._json_field(row.get("quality_details")),
             row.get("max_gap_s"), profile, provenance))

    def _update_minute_row(self, summary_id: int, row: Mapping[str, Any]) -> None:
        profile, provenance = self._new_row_bms_scaling(row)
        self.db.execute("""UPDATE summary_rows SET
            unit=?,value=?,min_value=?,max_value=?,first_value=?,last_value=?,
            sample_count=?,covered_seconds=?,expected_seconds=?,gap_count=?,
            quality=?,delta_wh=?,first_seen_at=?,last_seen_at=?,
            delta_start_at=?,delta_end_at=?,integration_basis=?,
            quality_details=?,max_gap_s=?,
            bms_scaling_profile=?,bms_scaling_provenance=?
            WHERE summary_id=?""",
            (row.get("unit"), row.get("value"), row.get("min_value"),
             row.get("max_value"), row.get("first_value"),
             row.get("last_value"), int(row.get("sample_count") or 0),
             float(row.get("covered_seconds") or 0.0),
             float(row.get("expected_seconds") or 60.0),
             int(row.get("gap_count") or 0), row.get("quality"),
             row.get("delta_wh"), row.get("first_seen_at"),
             row.get("last_seen_at"), row.get("delta_start_at"),
             row.get("delta_end_at"), row.get("integration_basis"),
             self._json_field(row.get("quality_details")),
             row.get("max_gap_s"), profile, provenance, summary_id))

    @staticmethod
    def _intervals(row: Mapping[str, Any]):
        start = _maybe_ts(row.get("delta_start_at"))
        end = _maybe_ts(row.get("delta_end_at"))
        if start is None or end is None or end <= start:
            return None
        return start, end

    def _mark_conflict(self, existing: Mapping[str, Any], reason: str,
                       incoming: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = dict(existing)
        details = self._parse_details(data.get("quality_details"))
        conflicts = list(details.get("merge_conflicts") or [])
        conflicts.append({
            "reason": reason,
            "incoming_bucket_start": (incoming or {}).get("bucket_start"),
            "incoming_interval": [
                (incoming or {}).get("delta_start_at"),
                (incoming or {}).get("delta_end_at"),
            ] if incoming else None,
        })
        details["merge_conflicts"] = conflicts
        data["quality"] = "integrity_conflict"
        data["quality_details"] = details
        return data

    def _combine_disjoint(self, existing: Mapping[str, Any],
                          incoming: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        ex_interval = self._intervals(existing)
        in_interval = self._intervals(incoming)
        earlier, later = (existing, incoming)
        if in_interval is not None and ex_interval is not None and \
                in_interval[0] < ex_interval[0]:
            earlier, later = incoming, existing
        channel = str(incoming.get("channel"))
        combined = dict(existing)
        for key in ("min_value", "max_value"):
            values = [value for value in (
                _finite_number(existing.get(key)), _finite_number(incoming.get(key))) if value is not None]
            combined[key] = min(values) if key == "min_value" and values else (
                max(values) if key == "max_value" and values else None)
        combined["first_value"] = (
            earlier.get("first_value")
            if earlier.get("first_value") is not None else later.get("first_value"))
        combined["last_value"] = (
            later.get("last_value")
            if later.get("last_value") is not None else earlier.get("last_value"))
        combined["first_seen_at"] = (
            earlier.get("first_seen_at") or existing.get("first_seen_at") or
            incoming.get("first_seen_at"))
        combined["last_seen_at"] = (
            later.get("last_seen_at") or incoming.get("last_seen_at") or
            existing.get("last_seen_at"))
        ex_count = int(existing.get("sample_count") or 0)
        in_count = int(incoming.get("sample_count") or 0)
        total_count = ex_count + in_count
        combined["sample_count"] = total_count
        if channel.startswith("integrated_"):
            deltas = [value for value in (
                _finite_number(existing.get("delta_wh")),
                _finite_number(incoming.get("delta_wh"))) if value is not None]
            combined["delta_wh"] = sum(deltas) if deltas else None
            combined["value"] = (
                later.get("value")
                if later.get("value") is not None else earlier.get("value"))
        else:
            mean_terms = []
            if ex_count > 0 and _finite_number(existing.get("value")) is not None:
                mean_terms.append((float(existing["value"]), ex_count))
            if in_count > 0 and _finite_number(incoming.get("value")) is not None:
                mean_terms.append((float(incoming["value"]), in_count))
            if mean_terms:
                weight = sum(weight for _value, weight in mean_terms)
                combined["value"] = (
                    sum(value * weight for value, weight in mean_terms) / weight
                    if weight else None)
            else:
                combined["value"] = None
            combined["delta_wh"] = None
        ex_covered = float(existing.get("covered_seconds") or 0.0)
        in_covered = float(incoming.get("covered_seconds") or 0.0)
        combined["covered_seconds"] = ex_covered + in_covered
        ex_span = (ex_interval[1] - ex_interval[0]).total_seconds() if ex_interval else 0.0
        in_span = (in_interval[1] - in_interval[0]).total_seconds() if in_interval else 0.0
        gap_between = 0
        if ex_interval is not None and in_interval is not None:
            if in_interval[0] > ex_interval[1] or ex_interval[0] > in_interval[1]:
                gap_between = 1
        combined["gap_count"] = (
            int(existing.get("gap_count") or 0) +
            int(incoming.get("gap_count") or 0) + gap_between)
        max_gaps = [value for value in (
            _finite_number(existing.get("max_gap_s")),
            _finite_number(incoming.get("max_gap_s"))) if value is not None]
        if gap_between and ex_interval is not None and in_interval is not None:
            between_s = max(
                (in_interval[0] - ex_interval[1]).total_seconds(),
                (ex_interval[0] - in_interval[1]).total_seconds())
            if between_s > 0:
                max_gaps.append(between_s)
        combined["max_gap_s"] = max(max_gaps) if max_gaps else None
        starts = [item for item in (ex_interval, in_interval) if item is not None]
        combined["delta_start_at"] = _iso(min(item[0] for item in starts)) if starts else None
        combined["delta_end_at"] = _iso(max(item[1] for item in starts)) if starts else None
        combined["expected_seconds"] = max(
            float(existing.get("expected_seconds") or 60.0),
            float(incoming.get("expected_seconds") or 60.0), 60.0)
        span_total = ex_span + in_span
        gaps = combined["gap_count"]
        if total_count > 0 and gaps == 0 and \
                combined["covered_seconds"] >= 0.8 * max(span_total, 60.0):
            combined["quality"] = "complete"
        elif total_count > 0:
            combined["quality"] = "partial"
        else:
            combined["quality"] = "missing"
        combined["integration_basis"] = "merged_disjoint_exact_partial_buckets"
        ex_details = self._parse_details(existing.get("quality_details"))
        in_details = self._parse_details(incoming.get("quality_details"))
        combined["quality_details"] = {
            "merge": "combined_disjoint_intervals",
            "merge_count": int(ex_details.get("merge_count") or 1) +
            int(in_details.get("merge_count") or 1),
            "source_qualities": [existing.get("quality"), incoming.get("quality")],
            "max_gap_s": combined["max_gap_s"],
        }
        return "combine", combined

    def _merge_minute_row(self, existing: Mapping[str, Any],
                          incoming: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        ex_interval = self._intervals(existing)
        in_interval = self._intervals(incoming)
        if ex_interval is None and in_interval is None:
            if existing.get("quality") == "missing" and incoming.get("quality") == "missing":
                return "keep", dict(existing)
            if existing.get("integration_basis") is None and \
                    incoming.get("integration_basis") is not None and \
                    existing.get("quality") != "missing":
                return "conflict", self._mark_conflict(
                    existing, "legacy_row_without_interval_bounds", incoming)
            return "replace", dict(incoming)
        if ex_interval is not None and in_interval is None:
            return "keep", dict(existing)
        if ex_interval is None and in_interval is not None:
            if existing.get("quality") == "missing":
                return "replace", dict(incoming)
            return "conflict", self._mark_conflict(
                existing, "legacy_row_without_interval_bounds", incoming)
        # Both intervals exist.
        ex_start, ex_end = ex_interval
        in_start, in_end = in_interval
        tolerance = 1e-6
        if abs((in_start - ex_start).total_seconds()) <= tolerance and \
                abs((in_end - ex_end).total_seconds()) <= tolerance:
            ex_delta = _finite_number(existing.get("delta_wh"))
            in_delta = _finite_number(incoming.get("delta_wh"))
            same_delta = (
                (ex_delta is None and in_delta is None) or
                (ex_delta is not None and in_delta is not None and
                 math.isclose(ex_delta, in_delta, rel_tol=1e-9, abs_tol=1e-9)))
            if same_delta:
                return "keep", dict(existing)
            # Identical interval with a different integrated delta is an
            # integrity conflict regardless of sample count/coverage; never
            # silently keep one value or replace a more complete row with a
            # less complete conflicting one.
            return "conflict", self._mark_conflict(
                existing, "same_interval_conflicting_energy", incoming)
        if in_start >= ex_start - timedelta(seconds=tolerance) and \
                in_end <= ex_end + timedelta(seconds=tolerance):
            return "keep", dict(existing)
        if ex_start >= in_start - timedelta(seconds=tolerance) and \
                ex_end <= in_end + timedelta(seconds=tolerance):
            return "replace", dict(incoming)
        if in_end <= ex_start or ex_end <= in_start:
            return self._combine_disjoint(existing, incoming)
        return "conflict", self._mark_conflict(
            existing, "partially_overlapping_exact_intervals", incoming)

    def write_minute(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        with self._lock:
            self._begin_metadata_write_locked()
            try:
                committed = False
                pending_counts = {"minute": 0, "hour": 0, "day": 0}
                pending_buckets: list[str] = []
                pending = (pending_counts, pending_buckets)
                with self.db:
                    affected_hours: set[tuple[str, str, datetime]] = set()
                    affected_days: set[tuple[str, datetime]] = set()
                    for row in rows:
                        incoming = dict(row)
                        if incoming.get("channel") in BMS_LOCAL_HISTORY_CHANNELS:
                            profile, provenance = self._new_row_bms_scaling(
                                incoming)
                            incoming["bms_scaling_profile"] = profile
                            incoming["bms_scaling_provenance"] = provenance
                        existing_row = self.db.execute(
                            """SELECT * FROM summary_rows
                               WHERE device_id=? AND resolution='minute'
                                 AND bucket_start=? AND channel=?""",
                            (incoming["device_id"], incoming["bucket_start"],
                             incoming["channel"])).fetchone()
                        if existing_row is None:
                            self._insert_minute_row(incoming)
                            pending_counts["minute"] += 1
                            pending_buckets.append(str(incoming["bucket_start"]))
                            merged = incoming
                        else:
                            existing = self._row_dict(existing_row)
                            if incoming.get("channel") in BMS_LOCAL_HISTORY_CHANNELS:
                                ex_profile, ex_prov, ex_amb = \
                                    self._effective_bms_scaling(existing)
                                in_profile, in_prov, in_amb = \
                                    self._effective_bms_scaling(incoming)
                                if ex_amb or in_amb or \
                                        ex_profile != in_profile:
                                    merged = self._mark_conflict(
                                        existing,
                                        "mixed_bms_scaling_provenance",
                                        incoming)
                                    merged["quality"] = "integrity_conflict"
                                    merged["bms_scaling_profile"] = None
                                    merged["bms_scaling_provenance"] = \
                                        BMS_SCALING_PROVENANCE_AMBIGUOUS_MIXED
                                    action = "conflict"
                                else:
                                    action, merged = self._merge_minute_row(
                                        existing, incoming)
                                    if action != "keep":
                                        merged["bms_scaling_profile"] = \
                                            ex_profile
                                        if ex_prov == in_prov:
                                            merged["bms_scaling_provenance"] = \
                                                ex_prov
                                        else:
                                            merged["bms_scaling_provenance"] = \
                                                BMS_SCALING_PROVENANCE_DERIVED
                            else:
                                action, merged = self._merge_minute_row(
                                    existing, incoming)
                            if action == "keep":
                                continue
                            if action in ("replace", "combine", "conflict"):
                                self._update_minute_row(
                                    int(existing["summary_id"]), merged)
                        hour_start = self._bucket(
                            _parse_ts(merged["bucket_start"]), "hour")
                        affected_hours.add(
                            (merged["device_id"], merged["channel"], hour_start))
                        affected_days.add(
                            (merged["device_id"], self._bucket(hour_start, "day")))
                    for device_id, channel, hour_start in sorted(
                            affected_hours, key=lambda item: (item[1], item[2])):
                        self._rollup(device_id, channel, "minute",
                                     "hour", hour_start, pending=pending)
                    for device_id, day_start in sorted(
                            affected_days, key=lambda item: (item[0], item[1])):
                        self._rollup_day(device_id, day_start, pending=pending)
                committed = True
                self._commit_metadata_write_locked(
                    counts_delta=pending_counts,
                    inserted_buckets=pending_buckets)
                self._last_error = None
            except sqlite3.Error as exc:
                if not committed:
                    self._abort_metadata_write_locked()
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise
            except BaseException:
                if not committed:
                    self._abort_metadata_write_locked()
                raise
            finally:
                self._end_metadata_write_locked()

    def _rollup(self, device_id: str, channel: str, source_res: str,
                target_res: str, bucket_start: datetime, *, pending=None) -> None:
        end = bucket_start + (timedelta(hours=1) if target_res == "hour"
                              else timedelta(days=1))
        rows = self.db.execute("""SELECT * FROM summary_rows
            WHERE device_id=? AND channel=? AND resolution=? AND bucket_start>=?
              AND bucket_start<?
            ORDER BY bucket_start, summary_id""",
            (device_id, channel, source_res, _iso(bucket_start),
             _iso(end))).fetchall()
        self._write_rollup(device_id, channel, target_res, bucket_start,
                           rows, pending=pending)

    def _rollup_day(self, device_id: str, day_start: datetime, *,
                    pending=None) -> None:
        end = day_start + timedelta(days=1)
        channels = [row[0] for row in self.db.execute(
            """SELECT DISTINCT channel FROM summary_rows
               WHERE device_id=? AND resolution='hour' AND bucket_start>=?
                 AND bucket_start<?""", (device_id, _iso(day_start), _iso(end)))]
        for channel in channels:
            rows = self.db.execute("""SELECT * FROM summary_rows
                WHERE device_id=? AND channel=? AND resolution='hour'
                  AND bucket_start>=? AND bucket_start<?
                ORDER BY bucket_start, summary_id""",
                (device_id, channel, _iso(day_start), _iso(end))).fetchall()
            self._write_rollup(device_id, channel, "day", day_start, rows,
                               pending=pending)

    def _write_rollup(self, device_id: str, channel: str, resolution: str,
                      bucket_start: datetime, rows: list[sqlite3.Row], *,
                      pending=None) -> None:
        if not rows:
            return
        expected_seconds = 3600.0 if resolution == "hour" else 86400.0
        expected_children = 60 if resolution == "hour" else 24
        row_dicts = [self._row_dict(row) for row in rows]
        conflict_children = [
            row for row in row_dicts
            if "conflict" in str(row.get("quality") or "")]
        missing_quality_children = [
            row for row in row_dicts
            if str(row.get("quality") or "") == "missing"]
        valid = [
            row for row in row_dicts
            if row.get("value") is not None and
            "conflict" not in str(row.get("quality") or "") and
            str(row.get("quality") or "") != "missing"]
        count = sum(int(row.get("sample_count") or 0) for row in valid)
        weighted = sum(float(row["value"]) * int(row.get("sample_count") or 0)
                       for row in valid)
        value = weighted / count if count else None
        valid_covered = sum(float(row.get("covered_seconds") or 0.0)
                            for row in valid)
        missing_children = max(0, expected_children - len(row_dicts))
        gaps = sum(int(row.get("gap_count") or 0) for row in valid) + \
            missing_children + len(conflict_children) + \
            len(missing_quality_children)
        # Legacy/invalid valid-value child rows still count as gaps/partial if
        # their exact interval bounds or quality are incomplete.
        units = [row.get("unit") for row in valid if row.get("unit")]
        unit = units[0] if units else ""
        max_gaps = [float(row["max_gap_s"]) for row in row_dicts
                    if _finite_number(row.get("max_gap_s")) is not None]
        if missing_children:
            max_gaps.append(60.0 if resolution == "hour" else 3600.0)
        max_gap_s = max(max_gaps) if max_gaps else None
        bounds = []
        bounds_ok = bool(valid)
        for row in valid:
            start = _maybe_ts(row.get("delta_start_at"))
            end = _maybe_ts(row.get("delta_end_at"))
            if start is None or end is None or end <= start:
                bounds_ok = False
                break
            bounds.append((start, end))
        if valid and not bounds_ok:
            gaps += len(valid)
        first_value = valid[0].get("first_value") if valid else None
        last_value = valid[-1].get("last_value") if valid else None
        min_values = [row.get("min_value") for row in valid
                      if _finite_number(row.get("min_value")) is not None]
        max_values = [row.get("max_value") for row in valid
                      if _finite_number(row.get("max_value")) is not None]
        min_value = min(min_values) if min_values else None
        max_value = max(max_values) if max_values else None
        delta = None
        if channel.startswith("integrated_"):
            value = last_value if last_value is not None else value
            delta_values = [float(row["delta_wh"]) for row in valid
                            if _finite_number(row.get("delta_wh")) is not None]
            delta = sum(delta_values) if delta_values and bounds_ok else None
        if conflict_children:
            quality = "integrity_conflict"
        elif valid and valid_covered >= 0.8 * expected_seconds:
            if gaps == 0 and len(valid) == expected_children and \
                    len(row_dicts) == expected_children and bounds_ok:
                quality = "complete"
            else:
                quality = "partial"
        elif valid or row_dicts:
            quality = "partial"
        else:
            quality = "missing"
        delta_start = None
        delta_end = None
        if valid and bounds_ok:
            delta_start = _iso(min(item[0] for item in bounds))
            delta_end = _iso(max(item[1] for item in bounds))
            integration_basis = f"rollup_of_exact_{resolution}_child_intervals"
        elif valid:
            integration_basis = "legacy_or_invalid_child_rows_missing_interval_bounds"
        else:
            integration_basis = "missing_no_valid_source"
        rollup_profile = None
        rollup_provenance = None
        if channel in BMS_LOCAL_HISTORY_CHANNELS and valid:
            scaling_meta = [self._effective_bms_scaling(row) for row in valid]
            if any(ambiguous for _profile, _provenance, ambiguous in scaling_meta):
                rollup_provenance = \
                    BMS_SCALING_PROVENANCE_AMBIGUOUS_MIXED
            else:
                profiles = {profile for profile, _prov, _amb in scaling_meta}
                provenances = {prov for _profile, prov, _amb in scaling_meta}
                if len(profiles) == 1:
                    rollup_profile = next(iter(profiles))
                    rollup_provenance = (
                        next(iter(provenances)) if len(provenances) == 1
                        else BMS_SCALING_PROVENANCE_DERIVED)
                else:
                    rollup_provenance = \
                        BMS_SCALING_PROVENANCE_AMBIGUOUS_MIXED
        existing_rollup = self.db.execute(
            """SELECT 1 FROM summary_rows
               WHERE device_id=? AND resolution=? AND bucket_start=? AND channel=?""",
            (device_id, resolution, _iso(bucket_start), channel)).fetchone()
        details = {
            "expected_seconds": expected_seconds,
            "covered_seconds": valid_covered,
            "expected_children": expected_children,
            "present_children": len(row_dicts),
            "missing_children": missing_children,
            "valid_children": len(valid),
            "conflict_children": len(conflict_children),
            "missing_quality_children": len(missing_quality_children),
            "gap_count": gaps,
            "max_gap_s": max_gap_s,
            "bounds_valid": bounds_ok,
        }
        self.db.execute("""INSERT INTO summary_rows(
            device_id,resolution,bucket_start,channel,unit,value,min_value,
            max_value,first_value,last_value,sample_count,covered_seconds,
            expected_seconds,gap_count,quality,delta_wh,first_seen_at,
            last_seen_at,delta_start_at,delta_end_at,integration_basis,
            quality_details,max_gap_s,bms_scaling_profile,
            bms_scaling_provenance)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(device_id,resolution,bucket_start,channel)
            DO UPDATE SET unit=excluded.unit,value=excluded.value,
              min_value=excluded.min_value,max_value=excluded.max_value,
              first_value=excluded.first_value,last_value=excluded.last_value,
              sample_count=excluded.sample_count,
              covered_seconds=excluded.covered_seconds,
              expected_seconds=excluded.expected_seconds,
              gap_count=excluded.gap_count,quality=excluded.quality,
              delta_wh=excluded.delta_wh,
              first_seen_at=excluded.first_seen_at,
              last_seen_at=excluded.last_seen_at,
              delta_start_at=excluded.delta_start_at,
              delta_end_at=excluded.delta_end_at,
              integration_basis=excluded.integration_basis,
              quality_details=excluded.quality_details,
              max_gap_s=excluded.max_gap_s,
              bms_scaling_profile=excluded.bms_scaling_profile,
              bms_scaling_provenance=excluded.bms_scaling_provenance""",
            (device_id, resolution, _iso(bucket_start), channel, unit, value,
             min_value, max_value, first_value, last_value, count, valid_covered,
             expected_seconds, gaps, quality, delta,
             valid[0].get("first_seen_at") if valid else None,
             valid[-1].get("last_seen_at") if valid else None,
             delta_start, delta_end, integration_basis,
             json.dumps(details, sort_keys=True, separators=(",", ":")),
             max_gap_s, rollup_profile, rollup_provenance))
        if pending is not None and existing_rollup is None:
            pending_counts, pending_buckets = pending
            pending_counts[resolution] += 1
            pending_buckets.append(_iso(bucket_start))

    def prune(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        removed = 0
        removed_committed = 0
        removed_by_resolution = {"minute": 0, "hour": 0, "day": 0}
        with self._lock:
            self._begin_metadata_write_locked()
            try:
                committed = False
                try:
                    for resolution, days in (
                            ("minute", self.minute_retention_days),
                            ("hour", self.hour_retention_days),
                            ("day", self.day_retention_days)):
                        cutoff = now - timedelta(days=days)
                        cursor = self.db.execute("""DELETE FROM summary_rows
                            WHERE device_id=? AND resolution=?
                              AND bucket_start<?""",
                            (self.device_id, resolution, _iso(cutoff)))
                        deleted = max(0, cursor.rowcount)
                        removed += deleted
                        removed_by_resolution[resolution] = deleted
                    bounds = None
                    if removed:
                        bounds = self._recompute_bounds_after_prune_locked()
                    self.db.commit()
                    committed = True
                    removed_committed = removed
                    self._commit_metadata_write_locked(
                        counts_delta={resolution: -deleted
                                      for resolution, deleted in
                                      removed_by_resolution.items() if deleted},
                        bounds=bounds)
                    try:
                        self.db.execute("PRAGMA incremental_vacuum(64)")
                    except sqlite3.Error:
                        pass
                    self._last_error = None
                except sqlite3.Error as exc:
                    if not committed:
                        try:
                            self.db.rollback()
                        except sqlite3.Error:
                            pass
                        self._abort_metadata_write_locked()
                        removed_committed = 0
                    self._last_error = f"{type(exc).__name__}: {exc}"
                except BaseException:
                    if not committed:
                        try:
                            self.db.rollback()
                        except sqlite3.Error:
                            pass
                        self._abort_metadata_write_locked()
                    raise
            finally:
                self._end_metadata_write_locked()
        return removed_committed

    def query(self, *, start: datetime, end: datetime,
              channels: list[str] | None, limit: int,
              after: int | str | None) -> dict[str, Any]:
        span = end - start
        resolution = ("day" if span > timedelta(days=90) else
                      "hour" if span > timedelta(days=2) else "minute")
        clause = "device_id=? AND resolution=? AND bucket_start>=? AND bucket_start<?"
        params: list[Any] = [self.device_id, resolution, _iso(start), _iso(end)]
        if channels:
            clause += " AND channel IN (" + ",".join("?" for _ in channels) + ")"
            params.extend(channels)
        cursor_bucket: str | None = None
        cursor_id: int | None = None
        if isinstance(after, str) and "|" in after:
            bucket_part, _, id_part = after.partition("|")
            cursor_bucket = bucket_part or None
            try:
                cursor_id = int(id_part)
            except ValueError:
                cursor_id = None
        elif after is not None:
            try:
                cursor_id = int(after)
            except (TypeError, ValueError):
                cursor_id = None
        if cursor_id is not None:
            if cursor_bucket is None:
                try:
                    db_cursor = open_sqlite_readonly(
                        self.path, timeout=5, busy_timeout_ms=5000,
                        allow_clean_closed_immutable=False)
                    try:
                        found = db_cursor.execute(
                            """SELECT bucket_start FROM summary_rows
                               WHERE summary_id=? AND device_id=?""",
                            (cursor_id, self.device_id)).fetchone()
                    finally:
                        db_cursor.close()
                    if found is not None:
                        cursor_bucket = found[0]
                except (ReadOnlySqliteUnavailable, sqlite3.Error):
                    cursor_bucket = None
            if cursor_bucket is not None:
                clause += (" AND (bucket_start>? OR (bucket_start=? "
                           "AND summary_id>?))")
                params.extend([cursor_bucket, cursor_bucket, cursor_id])
            else:
                clause += " AND summary_id>?"
                params.append(cursor_id)
        sql = f"""SELECT * FROM summary_rows WHERE {clause}
            ORDER BY bucket_start, summary_id LIMIT ?"""
        params.append(limit + 1)
        query_error = None
        unavailable_reason = None
        legacy_null_provenance = self._legacy_null_provenance
        try:
            db = open_sqlite_readonly(
                self.path, timeout=5, row_factory=sqlite3.Row,
                busy_timeout_ms=5000, allow_clean_closed_immutable=False)
            try:
                rows = db.execute(sql, params).fetchall()
                try:
                    provenance_row = db.execute(
                        "SELECT value FROM summary_meta WHERE key=?",
                        (SUMMARY_BMS_NULL_PROVENANCE_KEY,)).fetchone()
                    if provenance_row is not None:
                        legacy_null_provenance = str(provenance_row[0])
                except sqlite3.Error:
                    pass
            finally:
                db.close()
        except ReadOnlySqliteUnavailable as exc:
            rows = []
            unavailable_reason = exc.reason
            query_error = f"{exc.reason}: {exc}"
        except sqlite3.Error as exc:
            rows = []
            query_error = f"{type(exc).__name__}: {exc}"
        page = rows[:limit]
        has_more = len(rows) > limit
        samples = []
        for row in page:
            row_map = self._row_dict(row)
            scaling_profile, scaling_provenance, scaling_ambiguous = \
                self._effective_bms_scaling(
                    row_map, legacy_null_provenance=legacy_null_provenance)
            scaling_fields: dict[str, Any] = {
                "bms_scaling_profile": scaling_profile,
                "bms_scaling_provenance": scaling_provenance,
                "bms_scaling_ambiguous": scaling_ambiguous,
            }
            if scaling_ambiguous:
                scaling_fields["bms_scaling_ambiguity_reason"] = \
                    "historical_scaling_provenance_ambiguous"
            value = row["value"]
            details_raw = row["quality_details"]
            try:
                quality_details = (json.loads(details_raw)
                                   if isinstance(details_raw, str) and details_raw
                                   else {})
            except (TypeError, ValueError):
                quality_details = {"raw": details_raw}
            delta_start = row["delta_start_at"]
            delta_end = row["delta_end_at"]
            legacy_row = delta_start is None or delta_end is None
            unit = row["unit"]
            original_unit = unit
            legacy_unit_row = False
            unit_status = None
            if row["channel"] == "bms_realtime_capacity":
                if unit != "raw":
                    unit = "raw"
                    legacy_unit_row = True
                unit_status = "unresolved"
            samples.append({
                "measurement_id": row["summary_id"],
                "sequence": int(_parse_ts(row["bucket_start"]).timestamp()),
                "device_id": row["device_id"],
                "name": row["channel"],
                "value": value,
                "unit": unit,
                "original_unit": original_unit,
                "unit_status": unit_status,
                "legacy_unit_row": legacy_unit_row,
                "recorded_at": row["bucket_start"],
                "response_received_at": row["bucket_start"],
                "request_started_at": None,
                "quality": f"summary_{row['quality']}",
                "outcome": "success" if value is not None else "missing",
                "fresh": value is not None,
                "error_category": None,
                "error": None,
                "semantic_status": "calculated" if row["channel"].startswith("integrated_") else "summary",
                "sign_status": "summary",
                "catalogue_id": "compact_summaries",
                "catalogue_version": "v2",
                "decoder_version": "summary/2",
                "source": "omarchy_summary",
                **scaling_fields,
                "block_name": "summary",
                "resolution": row["resolution"],
                "aggregation": "mean" if not row["channel"].startswith("integrated_") else "end_accumulator",
                "sample_count": row["sample_count"],
                "min": row["min_value"],
                "max": row["max_value"],
                "first": row["first_value"],
                "last": row["last_value"],
                "covered_seconds": row["covered_seconds"],
                "expected_seconds": row["expected_seconds"],
                "gap_count": row["gap_count"],
                "delta_wh": row["delta_wh"],
                "delta_start_at": delta_start,
                "delta_end_at": delta_end,
                "integration_basis": row["integration_basis"],
                "quality_details": quality_details,
                "max_gap_s": row["max_gap_s"],
                "legacy_summary_row": legacy_row,
                "summary_interval_exact": bool(
                    not legacy_row and _maybe_ts(delta_end) > _maybe_ts(delta_start)
                    and "conflict" not in str(row["quality"])),
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
            })
        last_sample = samples[-1] if samples else None
        return {
            "samples": samples, "has_more": has_more,
            "oldest_id": samples[0]["measurement_id"] if samples else None,
            "newest_id": samples[-1]["measurement_id"] if samples else None,
            "next_after": samples[-1]["measurement_id"] if has_more and samples else None,
            "next_cursor": (
                f"{last_sample['recorded_at']}|{last_sample['measurement_id']}"
                if has_more and last_sample else None),
            "resolution": resolution,
            "query_error": query_error,
            "available": query_error is None,
            "unavailable_reason": unavailable_reason,
        }

    def status(self) -> dict[str, Any]:
        """Return cached/incrementally maintained summary storage metadata.

        The status/history hot path must not execute COUNT(*) or MIN/MAX scans
        over summary_rows.  Counts and bounds are initialized once in
        __init__, maintained transactionally on write/prune, and verified
        against the connection change counter so direct/manual SQL edits still
        refresh accurately.  Missing WAL sidecars preserve the read-only
        no-side-effect guard.
        """
        unavailable_reason = None
        counts = {"minute": 0, "hour": 0, "day": 0}
        bounds: tuple[str | None, str | None] = (None, None)
        if not self.path.is_file():
            unavailable_reason = "sqlite_read_only_inspection_failed"
            self._last_error = f"{unavailable_reason}: summary database missing"
        else:
            unavailable_reason = read_only_sqlite_unavailable_reason(
                self.path, allow_clean_closed_immutable=False)
            if unavailable_reason is not None:
                self._last_error = (
                    f"{unavailable_reason}: WAL-mode SQLite database has no "
                    "-shm sidecar; read-only access refused without creating sidecars")
        if unavailable_reason is None:
            refresh_needed = False
            with self._meta_lock:
                counts = dict(self._meta_counts)
                bounds = (self._meta_oldest, self._meta_newest)
                ready = self._metadata_ready
                if not self._meta_writing and not self._metadata_refreshing:
                    known = self._known_total_changes
                    try:
                        current_changes = self.db.total_changes
                    except sqlite3.Error:
                        current_changes = known
                    if not ready or (
                            known is not None and current_changes is not None
                            and current_changes != known):
                        refresh_needed = True
            if refresh_needed:
                error, counts, bounds = self._recompute_metadata()
                if error is not None:
                    unavailable_reason = error
                    counts = {"minute": 0, "hour": 0, "day": 0}
                    bounds = (None, None)
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += Path(str(self.path) + suffix).stat().st_size
            except OSError:
                pass
        return {
            "contract": SUMMARY_CONTRACT,
            "schema_version": SUMMARY_SCHEMA_VERSION,
            "enabled": True,
            "path_name": self.path.name,
            "db_bytes": total,
            "counts": counts,
            "measurement_rows": counts["minute"] + counts["hour"] + counts["day"],
            "oldest_recorded_at": bounds[0],
            "newest_recorded_at": bounds[1],
            "minute_retention_days": self.minute_retention_days,
            "hour_retention_days": self.hour_retention_days,
            "day_retention_days": self.day_retention_days,
            "last_error": self._last_error,
            "available": unavailable_reason is None,
            "unavailable_reason": unavailable_reason,
        }

    def close(self) -> None:
        with self._lock:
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


class SessionManager:
    """Operator-started, channel-selective, time/quota-bounded capture."""

    def __init__(self, *, directory: str | Path, device_id: str,
                 catalogue_id: str, catalogue_version: str,
                 wall_clock: Callable[[], datetime],
                 max_duration_s: float = DEFAULT_SESSION_MAX_DURATION_S,
                 max_bytes: int = DEFAULT_SESSION_MAX_BYTES,
                 max_rows: int = 1_500_000):
        self.directory = Path(directory).expanduser()
        self.device_id = device_id
        self.catalogue_id = catalogue_id
        self.catalogue_version = catalogue_version
        self._wall_clock = wall_clock
        self.max_duration_s = float(max_duration_s)
        self.max_bytes = int(max_bytes)
        self.max_rows = int(max_rows)
        self._active: dict[str, Any] | None = None
        self._recent: deque[dict[str, Any]] = deque(maxlen=8)
        self._lock = threading.RLock()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active is not None

    def start(self, *, channels: Iterable[str] | None = None,
              duration_s: float | None = None,
              quota_bytes: int | None = None,
              label: str | None = None) -> dict[str, Any]:
        with self._lock:
            return self._start_locked(
                channels=channels, duration_s=duration_s,
                quota_bytes=quota_bytes, label=label)

    def _start_locked(self, *, channels: Iterable[str] | None = None,
                      duration_s: float | None = None,
                      quota_bytes: int | None = None,
                      label: str | None = None) -> dict[str, Any]:
        if self._active is not None:
            raise ValueError("a recording session is already active")
        if channels is None:
            channels = [
                "battery1_power", "battery1_soc", "bms_soc",
                "bms_total_voltage", "bms_total_current",
                "integrated_battery_charge_wh", "integrated_battery_discharge_wh"]
        selected = []
        for channel in channels:
            if not isinstance(channel, str) or not is_known_channel(channel):
                raise ValueError(f"unknown channel: {channel!r}")
            if channel not in selected:
                selected.append(channel)
        if not selected:
            raise ValueError("at least one channel is required")
        duration = float(DEFAULT_SESSION_DURATION_S if duration_s is None
                         else duration_s)
        if not (1.0 <= duration <= self.max_duration_s):
            raise ValueError(f"duration_s must be 1..{self.max_duration_s:g}")
        quota = int(self.max_bytes if quota_bytes is None else quota_bytes)
        if not (64 * 1024 <= quota <= self.max_bytes):
            raise ValueError(f"quota_bytes must be 65536..{self.max_bytes}")
        session_id = uuid.uuid4().hex
        now = _utc(self._wall_clock())
        expires = now + timedelta(seconds=duration)
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        path = self.directory / f"session-{session_id}.sqlite3"
        recorder = LocalAcquisitionRecorder(
            path, device_id=self.device_id,
            catalogue_id=self.catalogue_id,
            catalogue_version=self.catalogue_version,
            retention_hours=max(duration / 3600.0, 1.0),
            max_rows=self.max_rows, prune_interval_s=60.0,
            wall_clock=self._wall_clock, channels=selected,
            expires_at=expires, max_bytes=quota)
        meta = {
            "session_id": session_id,
            "contract": "ari_sofar_operator_recording_session_v1",
            "device_id": self.device_id,
            "label": str(label or "operator")[:120],
            "channels": selected,
            "started_at": _iso(now),
            "expires_at": _iso(expires),
            "duration_s": duration,
            "quota_bytes": quota,
            "max_rows": self.max_rows,
            "path_name": path.name,
            "status": "active",
            "read_only_acquisition": True,
            "physical_write_capability": False,
            "source": "existing_local_acquisition_snapshots",
            "additional_modbus_requests": False,
        }
        self._active = {"meta": meta, "recorder": recorder, "path": path}
        self._write_manifest(meta)
        return dict(meta)

    def _write_manifest(self, meta: Mapping[str, Any]) -> None:
        target = self.directory / f"session-{meta['session_id']}.json"
        data = json.dumps(meta, sort_keys=True, indent=2).encode("utf-8")
        temp = target.with_suffix(".json.tmp")
        try:
            fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            try:
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp, target)
        except OSError:
            pass

    def record_snapshot(self, snapshot: Mapping[str, Any]) -> None:
        with self._lock:
            if self._active is None:
                return
            recorder = self._active["recorder"]
            try:
                result = recorder.record_snapshot(snapshot)
            except Exception as exc:
                recorder._last_error = f"{type(exc).__name__}: {exc}"
                return
            if result.get("stopped_reason"):
                self._finish(result["stopped_reason"])

    def record_on_demand_result(self, result: Mapping[str, Any]) -> None:
        with self._lock:
            if self._active is None:
                return
            recorder = self._active["recorder"]
            try:
                recorder.record_on_demand_result(result)
            except Exception as exc:
                recorder._last_error = f"{type(exc).__name__}: {exc}"
                return
            if recorder.stopped_reason:
                self._finish(recorder.stopped_reason)

    def check_expiry(self, now: datetime | None = None) -> None:
        with self._lock:
            if self._active is None:
                return
            meta = self._active["meta"]
            now = _utc(now or self._wall_clock())
            if now >= _parse_ts(meta["expires_at"]):
                self._finish("expired")

    def _finish(self, reason: str) -> dict[str, Any] | None:
        active = self._active
        if active is None:
            return None
        meta = dict(active["meta"])
        recorder = active["recorder"]
        if recorder.stopped_reason and not reason:
            reason = recorder.stopped_reason
        try:
            status = recorder.status()
            recorder.close()
        except Exception:
            status = {}
        meta["status"] = "stopped"
        meta["stopped_at"] = _iso(self._wall_clock())
        meta["stop_reason"] = reason
        meta["db_bytes"] = status.get("db_bytes")
        meta["measurement_rows"] = status.get("measurement_rows")
        meta["block_rows"] = status.get("block_rows")
        self._write_manifest(meta)
        self._recent.append(meta)
        self._active = None
        return meta

    def stop(self, session_id: str | None = None, *,
             reason: str = "operator_stopped") -> dict[str, Any]:
        with self._lock:
            if self._active is None:
                raise ValueError("no recording session is active")
            active_id = self._active["meta"]["session_id"]
            if session_id is not None and session_id != active_id:
                raise ValueError("session_id does not match the active session")
            meta = self._finish(reason)
            return meta or {}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> dict[str, Any]:
        active = self._active
        result = {
            "contract": "ari_sofar_operator_recording_sessions_v1",
            "enabled": True,
            "available_channels": list(ALL_CHANNELS),
            "recording": False,
            "active": None,
            "recent": list(self._recent),
            "max_duration_s": self.max_duration_s,
            "max_bytes": self.max_bytes,
            "source": "existing_local_acquisition_snapshots",
            "additional_modbus_requests": False,
            "physical_write_capability": False,
        }
        if active is not None:
            meta = dict(active["meta"])
            try:
                recorder_status = active["recorder"].status()
                meta["db_bytes"] = recorder_status.get("db_bytes")
                meta["measurement_rows"] = recorder_status.get("measurement_rows")
                meta["last_error"] = recorder_status.get("last_error")
                if recorder_status.get("stopped_reason"):
                    meta["stop_reason"] = recorder_status["stopped_reason"]
            except Exception:
                pass
            result["recording"] = True
            result["active"] = meta
        return result

    def close(self) -> None:
        with self._lock:
            if self._active is not None:
                self._finish("service_stopped")

    def history(self, session_id: str, **kwargs: Any) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id or \
                any(ch not in "0123456789abcdef" for ch in session_id):
            raise ValueError("invalid session_id")
        with self._lock:
            if self._active is not None and \
                    self._active["meta"]["session_id"] == session_id:
                return self._active["recorder"].query_history(**kwargs)
        path = self.directory / f"session-{session_id}.sqlite3"
        if not path.is_file():
            raise ValueError("unknown recording session")
        # Read-only bounded query without creating or migrating the session DB.
        limit = int(kwargs.get("limit", DEFAULT_HISTORY_LIMIT))
        include_raw = bool(kwargs.get("include_raw", False))
        start_dt, end_dt, channel_list, after = _validate_history_args(
            start=kwargs.get("start"), end=kwargs.get("end"),
            channels=kwargs.get("channels"), limit=limit,
            after=kwargs.get("after"))
        where = ["device_id=?", "recorded_at>=?", "recorded_at<=?"]
        params: list[Any] = [self.device_id, _iso(start_dt), _iso(end_dt)]
        if channel_list:
            where.append("name IN (" + ",".join("?" for _ in channel_list) + ")")
            params.extend(channel_list)
        if after is not None:
            where.append("measurement_id>?")
            params.append(after)
        sql = f"""SELECT * FROM recording_measurements
            WHERE {' AND '.join(where)}
            ORDER BY recorded_at, measurement_id LIMIT ?"""
        params.append(limit + 1)
        unavailable_reason = None
        query_error = None
        try:
            db = open_sqlite_readonly(
                path, timeout=5, row_factory=sqlite3.Row,
                busy_timeout_ms=5000, allow_clean_closed_immutable=False)
            try:
                rows = db.execute(sql, params).fetchall()
                block_ids = {row["block_id"] for row in rows}
                blocks = {}
                if block_ids:
                    placeholders = ",".join("?" for _ in block_ids)
                    for block in db.execute(
                            f"SELECT block_id,block_name,raw_words_json,request_started_at,"
                            f"response_received_at FROM recording_blocks WHERE block_id IN ({placeholders})",
                            tuple(block_ids)):
                        blocks[block["block_id"]] = dict(block)
            finally:
                db.close()
        except ReadOnlySqliteUnavailable as exc:
            unavailable_reason = exc.reason
            query_error = f"{exc.reason}: {exc}"
            return {
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False,
                "device_id": self.device_id, "enabled": True,
                "start": _iso(start_dt), "end": _iso(end_dt),
                "channels": channel_list, "limit": limit, "after": after,
                "next_after": None, "has_more": False, "count": 0,
                "samples": [], "session_id": session_id,
                "available": False, "unavailable_reason": unavailable_reason,
                "query_error": query_error,
            }
        except sqlite3.Error as exc:
            unavailable_reason = "recording_session_read_failed"
            query_error = f"{type(exc).__name__}: {exc}"
            return {
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False,
                "device_id": self.device_id, "enabled": True,
                "start": _iso(start_dt), "end": _iso(end_dt),
                "channels": channel_list, "limit": limit, "after": after,
                "next_after": None, "has_more": False, "count": 0,
                "samples": [], "session_id": session_id,
                "available": False, "unavailable_reason": unavailable_reason,
                "query_error": query_error,
            }
        page = rows[:limit]
        samples = []
        for row in page:
            block = blocks.get(row["block_id"], {})
            item = {
                "measurement_id": row["measurement_id"],
                "sequence": row["sequence"],
                "device_id": row["device_id"], "name": row["name"],
                "value": row["value"], "unit": row["unit"],
                "recorded_at": row["recorded_at"], "quality": row["quality"],
                "outcome": row["outcome"], "fresh": bool(row["fresh"]),
                "error_category": row["error_category"], "error": row["error"],
                "semantic_status": row["semantic_status"],
                "sign_status": row["sign_status"],
                "catalogue_id": row["catalogue_id"],
                "catalogue_version": row["catalogue_version"],
                "decoder_version": row["decoder_version"], "source": row["source"],
                "block_name": block.get("block_name"),
                "request_started_at": block.get("request_started_at"),
                "response_received_at": block.get("response_received_at"),
            }
            if include_raw and block.get("raw_words_json"):
                try:
                    item["raw_words"] = json.loads(block["raw_words_json"])
                except (TypeError, ValueError):
                    item["raw_words"] = None
            samples.append(item)
        has_more = len(rows) > limit
        return {
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False,
            "device_id": self.device_id, "enabled": True,
            "start": _iso(start_dt), "end": _iso(end_dt),
            "channels": channel_list, "limit": limit, "after": after,
            "next_after": samples[-1]["measurement_id"] if has_more and samples else None,
            "has_more": has_more, "count": len(samples), "samples": samples,
            "session_id": session_id,
            "available": True, "unavailable_reason": None,
        }


class RamFirstRuntime:
    """Coordinates RAM history, energy/summaries, events and sessions."""

    def __init__(self, config, *, event_log, wall_clock: Callable[[], datetime],
                 summaries_enabled: bool = True):
        self.config = config
        self.device_id = config.device_id
        self.catalogue_id = config.catalogue_id
        self.catalogue_version = config.catalogue_version
        self.bms_scaling_profile = resolve_bms_profile(
            getattr(config, "firmware", None),
            getattr(config, "protocol_version", None)).get("profile")
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
        self.history_session_id = uuid.uuid4().hex
        self.ring = RamHistory(history_seconds=config.recording.history_seconds)
        self.detector = ChangeDetector()
        self.sessions = SessionManager(
            directory=Path(config.state_dir).expanduser() / "sessions",
            device_id=config.device_id, catalogue_id=config.catalogue_id,
            catalogue_version=config.catalogue_version,
            wall_clock=wall_clock,
            max_duration_s=config.recording.session_max_duration_s,
            max_bytes=config.recording.session_max_bytes)
        self.store: SummaryStore | None = None
        self._summary_error: str | None = None
        if summaries_enabled:
            try:
                self.store = SummaryStore(
                    Path(config.state_dir).expanduser() / "summaries.sqlite3",
                    device_id=config.device_id,
                    minute_retention_days=config.recording.minute_retention_days,
                    hour_retention_days=config.recording.hour_retention_days,
                    day_retention_days=config.recording.day_retention_days,
                    bms_scaling_profile=self.bms_scaling_profile)
            except Exception as exc:
                self._summary_error = f"{type(exc).__name__}: {exc}"
        checkpoint, checkpoint_recovery = self._load_checkpoint_with_status()
        self._checkpoint_recovery = checkpoint_recovery
        from .plan import SPEC_BY_NAME
        group_cadence_s = {
            "essential": config.poll_interval_s,
            "state": config.state_interval_s,
            "dc_bus": config.dc_bus_interval_s,
            "mask": config.mask_refresh_s,
            "mode": config.mode_interval_s,
            "battery_limits": config.battery_limits_interval_s,
            "bms_protection": config.passive_fault_bms_interval_s,
            "pcu": config.pcu_interval_s,
        }
        summary_cadence_s = {
            block_name: float(group_cadence_s[spec.interval_group])
            for block_name, spec in SPEC_BY_NAME.items()
            if spec.interval_group in group_cadence_s
        }
        self.energy = EnergyIntegrator(
            device_id=config.device_id, checkpoint=checkpoint,
            checkpoint_interval_s=config.recording.energy_checkpoint_interval_s,
            summary_cadence_s=summary_cadence_s,
            poll_interval_s=config.poll_interval_s)
        self.event_log = event_log
        self._queue: queue.Queue = queue.Queue(maxsize=512)
        self._stop = threading.Event()
        self._closed = False
        self._last_error: str | None = self._summary_error
        self._dropped_tasks = 0
        self._dropped_summaries = 0
        self._prune_interval_s = max(
            1.0, float(config.recording.prune_interval_s))
        self._last_prune_mono = time.monotonic()
        self._last_prune_at: str | None = None
        self._last_protection_signature: Any = None
        self._last_ingested_sequence: int | None = None
        self._last_ingested_generated: str | None = None
        self._last_block_observation_keys: dict[str, str] = {}
        self._checkpoint_path = (
            Path(config.state_dir).expanduser() / "energy_state.json")
        self._protection_path = (
            Path(config.state_dir).expanduser() / "protection_state.json")
        recovery_event = (checkpoint_recovery or {}).get("event")
        if recovery_event:
            self._enqueue(("event", {
                "event": recovery_event,
                "severity": (checkpoint_recovery or {}).get("severity") or "warning",
                "details": {
                    "device_id": config.device_id,
                    "status": (checkpoint_recovery or {}).get("status"),
                    "reason": (checkpoint_recovery or {}).get("reason"),
                    **((checkpoint_recovery or {}).get("details") or {}),
                },
            }))
        if (checkpoint_recovery or {}).get("severity") == "error":
            self._last_error = (
                "energy_checkpoint_rejected: " +
                str((checkpoint_recovery or {}).get("reason")))
        self._writer = threading.Thread(
            target=self._writer_loop, name="local-acquisition-persistence",
            daemon=True)
        self._writer.start()

    def _load_checkpoint_with_status(self) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        path = Path(self.config.state_dir).expanduser() / "energy_state.json"
        return load_energy_checkpoint(path, self.device_id)

    def _load_checkpoint(self) -> dict[str, Any] | None:
        checkpoint, _status = self._load_checkpoint_with_status()
        return checkpoint

    def _decode(self, snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
        blocks = snapshot.get("blocks") or {}
        generated = str(snapshot.get("generated_at") or "")
        samples: list[dict[str, Any]] = []
        for name in BLOCK_FIELDS:
            block = blocks.get(name)
            if not isinstance(block, Mapping):
                continue
            outcome = str(block.get("outcome") or "unavailable")
            fresh = bool(block.get("fresh"))
            raw = block.get("raw_words")
            error_category = block.get("error_category")
            quality = "fresh_success" if outcome == "success" and fresh and \
                isinstance(raw, list) else (
                    "stale" if outcome in ("success", "stale") else outcome)
            error = block.get("error")
            withheld_reason = pcu_attribution_withheld_reason(snapshot, name)
            if withheld_reason is not None:
                outcome = "attribution_withheld"
                fresh = False
                quality = "attribution_withheld"
                error = withheld_reason
                error_category = "attribution_withheld"
                decoded = null_block_fields(
                    name, catalogue_id=self.catalogue_id,
                    catalogue_version=self.catalogue_version)
            elif outcome == "success" and fresh and isinstance(raw, list):
                try:
                    decoded = decode_block_fields(
                        name, raw, catalogue_id=self.catalogue_id,
                        catalogue_version=self.catalogue_version,
                        firmware=getattr(self.config, "firmware", None),
                        protocol_version=getattr(
                            self.config, "protocol_version", None))
                except Exception as exc:
                    quality = "decode_error"
                    error = f"{type(exc).__name__}: {exc}"
                    decoded = null_block_fields(
                        name, catalogue_id=self.catalogue_id,
                        catalogue_version=self.catalogue_version)
            else:
                decoded = null_block_fields(
                    name, catalogue_id=self.catalogue_id,
                    catalogue_version=self.catalogue_version)
            block_capture = _block_capture_time(block)
            sample_time = (block_capture
                           if outcome == "success" and fresh and
                           block_capture is not None else None)
            for metric in decoded:
                samples.append({
                    "name": metric["name"], "value": metric["value"],
                    "unit": metric["unit"], "quality": quality,
                    "outcome": outcome, "fresh": fresh,
                    "error_category": error_category,
                    "error": error,
                    "semantic_status": metric["semantic_status"],
                    "sign_status": metric["sign_status"],
                    "catalogue_id": metric["catalogue_id"],
                    "catalogue_version": metric["catalogue_version"],
                    "decoder_version": metric["decoder_version"],
                    **{
                        key: metric[key] for key in (
                            "firmware_scaling_profile",
                            "firmware_scaling_status",
                            "firmware_scaling_basis",
                            "firmware_scale", "documented_scale",
                            "raw_integer", "capacity_unit_status",
                            "current_sign_status")
                        if key in metric
                    },
                    "source": "local_acquisition",
                    "block_name": name,
                    "observed_sequence": block.get("observed_sequence"),
                    "request_started_at": block.get("request_started_at"),
                    "response_received_at": block.get("response_received_at"),
                    "recorded_at": (_iso(sample_time)
                                    if sample_time is not None else generated),
                })
        return samples

    def _enqueue(self, task: tuple[str, Any]) -> None:
        try:
            self._queue.put_nowait(task)
        except queue.Full:
            with self._lock:
                self._dropped_tasks += 1
                self._last_error = "persistence_queue_full"
            if task[0] == "summaries":
                with self._lock:
                    self._dropped_summaries += len(task[1])

    def ingest(self, snapshot: Mapping[str, Any]) -> None:
        if self._closed:
            return
        generated = _parse_ts(snapshot.get("generated_at")) \
            if snapshot.get("generated_at") else _utc(self._wall_clock())
        sequence = snapshot.get("sequence")
        generated_iso = _iso(generated)
        if isinstance(sequence, int) and not isinstance(sequence, bool):
            if self._last_ingested_sequence == sequence and \
                    self._last_ingested_generated == generated_iso:
                return
            self._last_ingested_sequence = sequence
            self._last_ingested_generated = generated_iso
        samples = self._decode(snapshot)
        blocks = snapshot.get("blocks") or {}
        block_keys = {}
        changed_blocks = set()
        raw_blocks = {}
        for name, block in blocks.items():
            if not isinstance(block, Mapping):
                continue
            key = _block_observation_key(block)
            block_keys[name] = key
            if self._last_block_observation_keys.get(name) == key:
                continue
            changed_blocks.add(name)
            raw_list = block.get("raw_words")
            if not isinstance(raw_list, list):
                raw_list = block.get("withheld_raw_words")
            outcome = str(block.get("outcome") or "unavailable")
            fresh = bool(block.get("fresh"))
            capture_time = _block_capture_time(block)
            sample_time = (capture_time
                           if outcome == "success" and fresh and
                           capture_time is not None else generated)
            raw_words = list(raw_list) if isinstance(raw_list, list) else None
            if name not in _RAW_HISTORY_BLOCK_NAMES:
                raw_blocks[name] = raw_words
                continue
            provenance = block.get("provenance")
            provenance_copy = (dict(provenance)
                               if isinstance(provenance, Mapping) else None)
            catalogue_id = snapshot.get("catalogue_id")
            catalogue_version = snapshot.get("catalogue_version")
            if isinstance(provenance, Mapping):
                catalogue_id = provenance.get("catalogue_id") or catalogue_id
                catalogue_version = (provenance.get("catalogue_version") or
                                     catalogue_version)
            raw_blocks[name] = {
                "block_name": name,
                "raw_words": raw_words,
                "outcome": outcome,
                "fresh": fresh,
                "error_category": block.get("error_category"),
                "error": block.get("error"),
                "request_started_at": block.get("request_started_at"),
                "response_received_at": block.get("response_received_at"),
                "recorded_at": _iso(sample_time),
                "observed_sequence": block.get("observed_sequence"),
                "catalogue_id": catalogue_id,
                "catalogue_version": catalogue_version,
                "provenance": provenance_copy,
            }
        new_samples = [
            sample for sample in samples
            if sample.get("block_name") in changed_blocks]
        with self._lock:
            self.ring.add_snapshot(snapshot, new_samples, generated, raw_blocks)
            completed, checkpoint_due = self.energy.ingest(
                snapshot, samples, generated)
            self._last_block_observation_keys.update(block_keys)
            events = self.detector.detect(snapshot, samples, generated)
            if completed:
                self._enqueue(("summaries", completed))
            if checkpoint_due:
                self._enqueue(("checkpoint", self.energy.checkpoint()))
            for event in events:
                self._enqueue(("event", event))
            protection_blocks = {
                name: {
                    "outcome": block.get("outcome"),
                    "fresh": bool(block.get("fresh")),
                    "raw_words": block.get("raw_words"),
                    "error_category": block.get("error_category"),
                    "request_started_at": block.get("request_started_at"),
                    "response_received_at": block.get("response_received_at"),
                    "provenance": block.get("provenance"),
                }
                for name, block in (snapshot.get("blocks") or {}).items()
                if name in _NOTABLE_RAW_BLOCKS and isinstance(block, Mapping)
            }
            canonical_protection = {}
            for name, block in protection_blocks.items():
                raw = block.get("raw_words")
                if name == "bms_realtime" and isinstance(raw, list) and len(raw) >= 8:
                    protected = raw[6:8]
                else:
                    protected = raw
                canonical_protection[name] = {
                    "outcome": block.get("outcome"),
                    "fresh": block.get("fresh"),
                    "error_category": block.get("error_category"),
                    "protected_raw": protected,
                }
            protection_signature = json.dumps(
                canonical_protection, sort_keys=True, separators=(",", ":"))
            if protection_signature != self._last_protection_signature:
                self._last_protection_signature = protection_signature
                self._enqueue(("protection_state", {
                    "schema": "ari_sofar_last_known_protection_state_v1",
                    "device_id": self.device_id,
                    "snapshot_sequence": snapshot.get("sequence"),
                    "updated_at": _iso(generated),
                    "last_known_not_current_after_restart": True,
                    "read_only": True,
                    "physical_write_capability": False,
                    "blocks": protection_blocks,
                }))
            if self.sessions.active:
                self._enqueue(("session_snapshot", snapshot))

    def _safe_writer_tick(self) -> None:
        try:
            self._writer_tick()
        except Exception as exc:
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
            self._maybe_emit_writer_error(
                "persistence_writer_tick_failed",
                f"{type(exc).__name__}: {exc}")

    def _maybe_emit_writer_error(self, event_type: str, error: str) -> None:
        try:
            self.event_log.append(
                event_type, severity="error",
                details={"error": error[:300]})
        except Exception:
            pass

    def _writer_loop(self) -> None:
        while not self._stop.is_set() or not self._queue.empty():
            try:
                task = self._queue.get(timeout=0.2)
            except queue.Empty:
                self._safe_writer_tick()
                continue
            try:
                self._handle_task(task)
            except Exception as exc:
                error_text = f"{type(exc).__name__}: {exc}"
                with self._lock:
                    self._last_error = error_text
                if task[0] == "checkpoint":
                    self._maybe_emit_writer_error(
                        "energy_checkpoint_write_failed", error_text)
            finally:
                self._queue.task_done()
            self._safe_writer_tick()

    def _handle_task(self, task: tuple[str, Any]) -> None:
        kind, payload = task
        if kind == "summaries":
            if self.store is not None:
                self.store.write_minute(payload)
        elif kind == "checkpoint":
            self._write_checkpoint(payload)
        elif kind == "protection_state":
            self._write_checkpoint(payload, path=self._protection_path)
        elif kind == "owner_state":
            self._write_checkpoint(
                payload, path=Path(self.config.state_path).expanduser())
        elif kind == "event":
            self.event_log.append(
                payload["event"], severity=payload.get("severity", "info"),
                details=payload.get("details") or {})
        elif kind == "session_snapshot":
            self.sessions.record_snapshot(payload)
        elif kind == "session_on_demand":
            self.sessions.record_on_demand_result(payload)

    def _write_checkpoint(self, payload: Mapping[str, Any], *,
                          path: Path | None = None) -> None:
        path = path or self._checkpoint_path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        temp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
        data = (json.dumps(payload, sort_keys=True, separators=(",", ":"))
                + "\n").encode("utf-8")
        try:
            fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            try:
                view = memoryview(data)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write while persisting state")
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp, path)
            if os.name == "posix":
                dir_fd = None
                try:
                    dir_fd = os.open(path.parent, os.O_RDONLY |
                                     getattr(os, "O_DIRECTORY", 0))
                    os.fsync(dir_fd)
                except OSError:
                    pass
                finally:
                    if dir_fd is not None:
                        os.close(dir_fd)
        except Exception:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _writer_tick(self) -> None:
        now_mono = time.monotonic()
        self.sessions.check_expiry()
        if now_mono - self._last_prune_mono >= self._prune_interval_s:
            self._last_prune_mono = now_mono
            if self.store is not None:
                self.store.prune()
            self._last_prune_at = _iso(self._wall_clock())
        if self._stop.is_set() and self._queue.empty():
            return

    def raw_history(self, *, start: Any = None, end: Any = None,
                    blocks: Any = None, limit: int = DEFAULT_HISTORY_LIMIT,
                    after: int | None = None) -> dict[str, Any]:
        start_dt, end_dt, block_list, after = _validate_raw_history_args(
            start=start, end=end, blocks=blocks, limit=limit, after=after)
        with self._lock:
            ring = self.ring
        result = ring.query_raw_blocks(
            blocks=block_list, start=start_dt, end=end_dt,
            limit=limit, after=after)
        oldest_available = _maybe_ts(result.get("oldest_available_at"))
        newest_available = _maybe_ts(result.get("newest_available_at"))
        retention_truncated = bool(
            oldest_available is not None and
            start_dt < oldest_available - timedelta(seconds=1))
        return {
            "contract": RAW_HISTORY_CONTRACT,
            "read_only": True,
            "physical_write_capability": False,
            "device_id": self.device_id,
            "enabled": True,
            "start": _iso(start_dt),
            "end": _iso(end_dt),
            "blocks": block_list,
            "limit": limit,
            "after": after,
            "next_after": result.get("next_after"),
            "has_more": bool(result.get("has_more")),
            "count": len(result["observations"]),
            "observations": result["observations"],
            "catalogue_id": self.catalogue_id,
            "catalogue_version": self.catalogue_version,
            "history_session": self.history_session_id,
            "resolution": "exact_raw_block_observation",
            "exact_samples": True,
            "raw_history_seconds": ring.raw_history_seconds,
            "retention": {
                "history_seconds": ring.raw_history_seconds,
                "decoded_history_seconds": ring.history_seconds,
                "maximum_raw_cycles": result.get("maximum_raw_cycles"),
                "oldest_available_at": result.get("oldest_available_at"),
                "newest_available_at": result.get("newest_available_at"),
                "available_observations": result.get(
                    "available_observations", 0),
                "exact_raw_samples": True,
            },
            "window": {
                "requested_start": _iso(start_dt),
                "requested_end": _iso(end_dt),
                "exact_samples": True,
                "resolution": "exact_raw_block_observation",
                "oldest_available_at": result.get("oldest_available_at"),
                "newest_available_at": result.get("newest_available_at"),
                "retention_truncated": retention_truncated,
                "older_than_retained_raw_blocks": bool(
                    oldest_available is not None and
                    end_dt < oldest_available - timedelta(seconds=1)),
            },
            "additional_modbus_requests": False,
            "reconstruction_basis": "retained_raw_acquisition_blocks",
        }

    def history(self, *, start: Any = None, end: Any = None,
                channels: Any = None, limit: int = DEFAULT_HISTORY_LIMIT,
                after: int | None = None, include_raw: bool = False) -> dict[str, Any]:
        start_dt, end_dt, channel_list, after = _validate_history_args(
            start=start, end=end, channels=channels, limit=limit, after=after)
        now = _utc(self._wall_clock())
        ring_status = self.ring.status(now)
        ring_oldest = _maybe_ts(ring_status.get("oldest_recorded_at"))
        energy_only = bool(channel_list) and all(
            name.startswith("integrated_") for name in channel_list)
        use_summaries = bool(
            self.store is not None and
            (energy_only or ring_oldest is None or
             start_dt < ring_oldest - timedelta(seconds=1) or
             end_dt - start_dt > timedelta(seconds=self.ring.history_seconds)))
        result = None
        resolution = "raw_ram"
        result_source = "raw_ram"
        if use_summaries:
            result = self.store.query(start=start_dt, end=end_dt,
                                      channels=channel_list, limit=limit, after=after)
            resolution = result.get("resolution", "minute")
            result_source = "summaries"
            if not result["samples"] and not result.get("query_error") and \
                    self._queue.unfinished_tasks:
                # A just-finalized minute summary may still be queued for the
                # background writer; drain the bounded query path once so an
                # explicit history read never reports an empty summary while
                # committed RAM work is pending.
                self.flush(timeout=0.5)
                result = self.store.query(
                    start=start_dt, end=end_dt, channels=channel_list,
                    limit=limit, after=after)
                resolution = result.get("resolution", "minute")
        if result is None or (not result["samples"] and not result.get("query_error")):
            fallback = self.ring.query(start=start_dt, end=end_dt,
                                       channels=channel_list, limit=limit,
                                       after=after, include_raw=include_raw)
            if result is None or fallback["samples"]:
                result = fallback
                resolution = "raw_ram"
                result_source = "raw_ram"
        samples = result["samples"]
        summary_status = self.store.status() if self.store is not None else {
            "enabled": False, "measurement_rows": 0, "db_bytes": 0}
        return {
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "device_id": self.device_id,
            "enabled": True, "start": _iso(start_dt), "end": _iso(end_dt),
            "channels": channel_list, "limit": limit, "after": after,
            "next_after": result.get("next_after"),
            "next_cursor": result.get("next_cursor"),
            "query_error": result.get("query_error"),
            "has_more": bool(result.get("has_more")), "count": len(samples),
            "samples": samples, "resolution": resolution,
            "history_source": result_source,
            "history_session": self.history_session_id,
            "retention": {
                "mode": self.config.recording.mode,
                "history_seconds": self.ring.history_seconds,
                "summary_retention_days": self.config.recording.minute_retention_days,
                "hour_retention_days": self.config.recording.hour_retention_days,
                "day_retention_days": self.config.recording.day_retention_days,
                "retention_hours": self.ring.history_seconds / 3600.0,
                "max_rows": self.ring.max_samples,
                "prune_interval_s": self._prune_interval_s,
            },
            "storage": {
                "mode": self.config.recording.mode,
                "ram": ring_status,
                "summaries": summary_status,
                "db_bytes": summary_status.get("db_bytes") or 0,
                "measurement_rows": ring_status.get("measurement_rows", 0),
            },
            "window": {
                "requested_start": _iso(start_dt),
                "requested_end": _iso(end_dt),
                "resolution": resolution,
                "exact_samples": resolution == "raw_ram",
                "raw_retention_started_at": ring_status.get(
                    "oldest_recorded_at"),
                "raw_retention_ended_at": ring_status.get(
                    "newest_recorded_at"),
                "requested_before_raw_retention": bool(
                    ring_oldest is not None and
                    start_dt < ring_oldest - timedelta(seconds=1)),
                "raw_window_truncated": bool(
                    resolution == "raw_ram" and ring_oldest is not None and
                    start_dt < ring_oldest - timedelta(seconds=1)),
            },
            "read_only_source": True,
        }

    def status(self) -> dict[str, Any]:
        # Capture only cheap in-memory values under the acquisition lock.
        # Ring/summary/session inspection and file stat happen outside it so a
        # status/history poll never stalls acquisition or control cycles.
        now = _utc(self._wall_clock())
        with self._lock:
            enabled = self.config.recording.enabled
            mode = self.config.recording.mode
            closed = self._closed
            energy_updated_at = _iso(self._wall_clock())
            energy_counters = {name: {
                "value_wh": item["value_wh"],
                "last_sample_at": item["last_sample_at"],
            } for name, item in self.energy.counters.items()}
            checkpoint_schema_loaded = self.energy.checkpoint_schema_loaded
            checkpoint_interval_s = self.energy.checkpoint_interval_s
            checkpoint_recovery = copy.deepcopy(self._checkpoint_recovery)
            event_queue_dropped = self._dropped_tasks
            summary_batches_dropped = self._dropped_summaries
            last_prune_at = self._last_prune_at
            last_error = self._last_error
            ring_obj = self.ring
            store_obj = self.store
            protection_path = self._protection_path
        ring = ring_obj.status(now)
        summaries = (store_obj.status() if store_obj is not None else
                     {"enabled": False, "measurement_rows": 0, "db_bytes": 0})
        sessions = self.sessions.status()
        retention_hours = ring_obj.history_seconds / 3600.0
        max_rows = ring_obj.max_samples
        return {
            "enabled": enabled,
            "mode": mode,
            "closed": closed,
            "path_name": "summaries.sqlite3",
            "ram_history": ring,
            "summaries": summaries,
            "energy": {
                "updated_at": energy_updated_at,
                "counters": energy_counters,
                "persisted_checkpoint": self._checkpoint_path.name,
                "checkpoint_schema": ENERGY_CHECKPOINT_SCHEMA_V2,
                "checkpoint_schema_loaded": checkpoint_schema_loaded,
                "checkpoint_recovery": checkpoint_recovery,
                "max_uncheckpointed_loss_s": checkpoint_interval_s,
                "max_uncheckpointed_loss_basis": (
                    "energy checkpoint interval; crash may lose at most "
                    "one uncheckpointed interval with explicit continuity reset"),
                "interval_semantics": INTERVAL_SEMANTICS,
                "directional_definition": dict(DIRECTIONAL_DEFINITION),
                "source_conventions": {
                    channel: source_convention(channel)
                    for channel in sorted(SOURCE_CONVENTIONS)
                },
            },
            "event_queue_dropped": event_queue_dropped,
            "summary_batches_dropped": summary_batches_dropped,
            "last_prune_at": last_prune_at,
            "sessions": sessions,
            "protection_state": {
                "path_name": protection_path.name,
                "exists": protection_path.is_file(),
                "last_known_not_current_after_restart": True,
                "change_based_persistence": True,
            },
            "last_error": last_error,
            "retention_hours": retention_hours,
            "max_rows": max_rows,
            "measurement_rows": ring["measurement_rows"] + int(
                summaries.get("measurement_rows") or 0),
            "block_rows": ring["block_rows"],
            "cycle_rows": ring["measurement_rows"],
            "db_bytes": summaries.get("db_bytes") or 0,
            "oldest_recorded_at": ring.get("oldest_recorded_at"),
            "newest_recorded_at": ring.get("newest_recorded_at"),
            "source": "existing_local_acquisition_snapshots",
            "additional_modbus_requests": False,
            "read_only_source": True,
            "physical_write_capability": False,
        }

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait for queued background writes (test/diagnostic convenience)."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        return self._queue.unfinished_tasks == 0

    def queue_state(self, state: Mapping[str, Any]) -> None:
        self._enqueue(("owner_state", dict(state)))

    def record_on_demand_result(self, result: Mapping[str, Any]) -> None:
        if self.sessions.active:
            self._enqueue(("session_on_demand", dict(result)))

    def start_session(self, **kwargs: Any) -> dict[str, Any]:
        return self.sessions.start(**kwargs)

    def stop_session(self, session_id: str | None = None) -> dict[str, Any]:
        return self.sessions.stop(session_id)

    def sessions_status(self) -> dict[str, Any]:
        return self.sessions.status()

    def session_history(self, session_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.sessions.history(session_id, **kwargs)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            # Finalize the last partial bucket on clean shutdown only once.
            completed = self.energy.flush()
            if completed:
                self._enqueue(("summaries", completed))
            self._enqueue(("checkpoint", self.energy.checkpoint()))
        self._stop.set()
        self._writer.join(timeout=5.0)
        self.sessions.close()
        if self.store is not None:
            self.store.close()
