"""RAM-first ARI runtime: bounded live history, energy summaries and events.

The acquisition/regulation path only updates in-memory state and enqueues
bounded work.  SQLite summaries, session capture and checkpoint/event file
writes are performed by one background writer so disk latency never blocks
acquisition or control.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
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

from .recorder import (
    ALL_CHANNELS, BLOCK_FIELDS, DEFAULT_HISTORY_LIMIT, DERIVED_ENERGY_COUNTERS,
    HISTORY_CONTRACT, MAX_HISTORY_LIMIT, LocalAcquisitionRecorder,
    PCU_ENERGY_KINDS, decode_block_fields, is_known_channel,
    null_block_fields, pcu_energy_channel, pcu_energy_module_id,
)

SUMMARY_CONTRACT = "ari_sofar_compact_summaries_v1"
DEFAULT_HISTORY_SECONDS = 900.0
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
    SUMMARY_CHANNELS + tuple(item[0] for item in DERIVED_ENERGY_COUNTERS)))
PCU_ENERGY_MAX_GAP_S = 65.0
PCU_ENERGY_TRANSFORMS = {
    "charge": lambda v: max(v, 0.0),
    "discharge": lambda v: max(-v, 0.0),
    "net": lambda v: v,
}

_CHANNEL_BLOCK = {
    field[0]: (block_name, field[4])
    for block_name, definition in BLOCK_FIELDS.items()
    for field in definition["fields"]
}
_CHANNEL_UNIT = {name: unit for name, (_block, unit) in _CHANNEL_BLOCK.items()}
for _counter, _source, _transform in DERIVED_ENERGY_COUNTERS:
    _CHANNEL_UNIT[_counter] = "Wh"

_NOTABLE_RAW_BLOCKS = frozenset({
    "fault_words_1_18", "fault_words_19_30", "bms_realtime", "bms_alarms",
    "energy_storage_mode", "passive_timeout_action", "passive_schedule",
    "battery_current_limits", "realtime_sysinfo_mask", "battery_totals_mask",
    "bms_system_mask", "remote_control_mask", "remote3_mask",
})

_MAX_RING_RAW_CYCLES = 1024  # covers a 15-minute 1 Hz ring including raw provenance
_ESSENTIAL_BLOCK_NAMES = frozenset({
    "ac", "pv", "battery", "load_mask", "load_total", "load_l1", "load_l2",
    "load_l3",
})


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


class RamHistory:
    """Bounded 15-minute decoded history plus latest raw block provenance."""

    def __init__(self, *, history_seconds: float = DEFAULT_HISTORY_SECONDS,
                 max_samples: int = 250_000):
        self.history_seconds = float(history_seconds)
        self.max_samples = int(max_samples)
        self._lock = threading.RLock()
        self._cycles: deque[dict[str, Any]] = deque()
        self._raw_blocks: dict[int, dict[str, Any]] = {}
        self._raw_order: deque[int] = deque()
        self._next_measurement_id = 1
        self._sample_count = 0
        self._block_count = 0

    def add_snapshot(self, snapshot: Mapping[str, Any],
                     samples: list[dict[str, Any]],
                     generated: datetime,
                     blocks_raw: Mapping[str, list[int] | None]) -> None:
        with self._lock:
            sequence = int(snapshot.get("sequence") or 0)
            for item in samples:
                sample = dict(item)
                sample["measurement_id"] = self._next_measurement_id
                self._next_measurement_id += 1
                sample["sequence"] = sequence
                sample["recorded_at"] = _iso(generated)
                sample["device_id"] = str(snapshot.get("device_id") or "")
                self._cycles.append({
                    "at": generated,
                    "sample": sample,
                })
                self._sample_count += 1
            self._block_count += len(blocks_raw)
            if blocks_raw:
                self._raw_blocks[sequence] = dict(blocks_raw)
                self._raw_order.append(sequence)
                while len(self._raw_order) > _MAX_RING_RAW_CYCLES:
                    old = self._raw_order.popleft()
                    evicted = self._raw_blocks.pop(old, None)
                    if evicted is not None:
                        self._block_count -= len(evicted)
            cutoff = generated - timedelta(seconds=self.history_seconds)
            while self._cycles and (self._cycles[0]["at"] < cutoff or
                                    self._sample_count > self.max_samples):
                self._cycles.popleft()
                self._sample_count -= 1

    def query(self, *, start: datetime, end: datetime,
              channels: list[str] | None, limit: int,
              after: int | None, include_raw: bool) -> dict[str, Any]:
        with self._lock:
            rows = []
            for entry in self._cycles:
                sample = entry["sample"]
                recorded = entry["at"]
                if recorded < start or recorded > end:
                    continue
                if channels is not None and sample["name"] not in channels:
                    continue
                if after is not None and sample["measurement_id"] <= after:
                    continue
                item = dict(sample)
                if include_raw:
                    block = self._raw_blocks.get(item.get("sequence"), {}).get(
                        item.get("block_name"))
                    item["raw_words"] = block
                else:
                    item.pop("raw_words", None)
                rows.append((recorded, item["measurement_id"], item))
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

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        with self._lock:
            times = [entry["at"] for entry in self._cycles]
            return {
                "enabled": True,
                "history_seconds": self.history_seconds,
                "measurement_rows": self._sample_count,
                "block_rows": self._block_count,
                "oldest_recorded_at": _iso(min(times)) if times else None,
                "newest_recorded_at": _iso(max(times)) if times else None,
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


class EnergyIntegrator:
    """Continuous in-RAM Wh integration and minute bucket aggregation."""

    def __init__(self, *, device_id: str, checkpoint: Mapping[str, Any] | None = None,
                 checkpoint_interval_s: float = DEFAULT_ENERGY_CHECKPOINT_S):
        self.device_id = device_id
        self.checkpoint_interval_s = float(checkpoint_interval_s)
        self.counters: dict[str, dict[str, Any]] = {}
        self.channel_state: dict[str, dict[str, Any]] = {}
        self.pcu_modules: set[int] = set()
        for name, _source, _transform in DERIVED_ENERGY_COUNTERS:
            self.counters[name] = {
                "value_wh": 0.0, "last_sample_at": None,
                "last_source_value": None, "last_bucket_value": 0.0,
            }
        previous = (checkpoint or {}).get("counters")
        if isinstance(previous, Mapping):
            for name in self.counters:
                item = previous.get(name)
                if isinstance(item, Mapping):
                    self.counters[name] = {
                        "value_wh": float(item.get("value_wh") or 0.0),
                        "last_sample_at": item.get("last_sample_at"),
                        "last_source_value": (
                            float(item["last_source_value"])
                            if _finite(item.get("last_source_value")) else None),
                        "last_bucket_value": float(
                            item.get("last_bucket_value") or item.get("value_wh") or 0.0),
                    }
            for name, item in previous.items():
                module = pcu_energy_module_id(name)
                if module is None or name in self.counters or \
                        not isinstance(item, Mapping):
                    continue
                self.pcu_modules.add(module)
                self.counters[name] = {
                    "value_wh": float(item.get("value_wh") or 0.0),
                    "last_sample_at": item.get("last_sample_at"),
                    "last_source_value": (
                        float(item["last_source_value"])
                        if _finite(item.get("last_source_value")) else None),
                    "last_bucket_value": float(
                        item.get("last_bucket_value") or item.get("value_wh") or 0.0),
                }
        self.bucket_start: datetime | None = None
        self.bucket_stats: dict[str, dict[str, Any]] = {}
        self.bucket_failed = False
        self.bucket_observed = False
        self._last_checkpoint_at: datetime | None = None

    def _counter_specs(self):
        yield from DERIVED_ENERGY_COUNTERS
        for module in sorted(self.pcu_modules):
            for kind in PCU_ENERGY_KINDS:
                name = pcu_energy_channel(module, kind)
                yield name, f"pcu_module_{module}_lv_power_w", \
                    PCU_ENERGY_TRANSFORMS[kind]

    def _ensure_pcu_module(self, module: int) -> None:
        if module in self.pcu_modules:
            return
        self.pcu_modules.add(module)
        for kind in PCU_ENERGY_KINDS:
            name = pcu_energy_channel(module, kind)
            self.counters[name] = {
                "value_wh": 0.0, "last_sample_at": None,
                "last_source_value": None, "last_bucket_value": 0.0,
            }
            if self.bucket_start is not None:
                self.counters[name]["last_bucket_value"] = 0.0

    def record_pcu_module_sample(self, module: int, power_w: Any, *,
                                 captured_at: datetime,
                                 valid: bool,
                                 max_gap_s: float = PCU_ENERGY_MAX_GAP_S) -> None:
        """Integrate one actual per-module PCU capture (never a cached snapshot).

        Consecutive valid samples integrate trapezoidally only when their actual
        capture timestamps are within ``max_gap_s``.  Invalid/missing captures
        clear continuity for that module so no interval is bridged.
        """
        module = int(module)
        if not 1 <= module <= 32:
            raise ValueError("PCU module must be 1..32")
        self._ensure_pcu_module(module)
        sample_at = _utc(captured_at)
        gap_limit = float(max_gap_s)
        for kind in PCU_ENERGY_KINDS:
            name = pcu_energy_channel(module, kind)
            state = self.counters[name]
            if not valid or power_w is None or not _finite(power_w):
                state["last_sample_at"] = None
                state["last_source_value"] = None
                continue
            current = float(power_w)
            last_at = _maybe_ts(state.get("last_sample_at"))
            last_source = state.get("last_source_value")
            if last_at is not None and last_source is not None:
                dt = (sample_at - last_at).total_seconds()
                if 0 < dt <= gap_limit:
                    transform = PCU_ENERGY_TRANSFORMS[kind]
                    state["value_wh"] += 0.5 * (
                        float(transform(last_source)) + float(transform(current))
                    ) * dt / 3600.0
                elif dt > gap_limit:
                    self._stat(name)["gaps"] += 1
            state["last_sample_at"] = _iso(sample_at)
            state["last_source_value"] = current

    def _summary_channels(self) -> tuple[str, ...]:
        dynamic = tuple(
            pcu_energy_channel(module, kind)
            for module in sorted(self.pcu_modules)
            for kind in PCU_ENERGY_KINDS)
        return SUMMARY_CHANNELS + tuple(
            name for name in dynamic if name not in SUMMARY_CHANNELS)

    def _reset_bucket(self, start: datetime) -> None:
        self.bucket_start = start
        self.bucket_stats = {}
        self.bucket_failed = False
        self.bucket_observed = False
        for name in self.counters:
            self.counters[name]["last_bucket_value"] = self.counters[name]["value_wh"]

    def _bucket(self, start: datetime) -> None:
        if self.bucket_start is None:
            self._reset_bucket(start)
        elif self.bucket_start != start:
            self._reset_bucket(start)

    def _stat(self, name: str) -> dict[str, Any]:
        return self.bucket_stats.setdefault(name, {
            "count": 0, "sum": 0.0, "min": None, "max": None,
            "first": None, "last": None, "first_at": None, "last_at": None,
            "covered": 0.0, "gaps": 0,
        })

    def ingest(self, snapshot: Mapping[str, Any],
               samples: list[dict[str, Any]],
               generated: datetime) -> tuple[list[dict[str, Any]], bool]:
        minute = generated.replace(second=0, microsecond=0)
        completed: list[dict[str, Any]] = []
        if self.bucket_start is not None and minute != self.bucket_start:
            completed = self._finalize_bucket()
        self._bucket(minute)
        self.bucket_observed = True
        blocks = snapshot.get("blocks") or {}
        by_name = {name: block for name, block in blocks.items()
                   if isinstance(block, Mapping)}
        dual = snapshot.get("pcu_dual")
        dual_enabled = isinstance(dual, Mapping) and dual.get("enabled") is True
        source_values, pcu_module = self._energy_sources(by_name)
        if dual_enabled:
            pcu_module = None
            source_values = {
                key: value for key, value in source_values.items()
                if pcu_energy_module_id(key) is None}
            modules = dual.get("modules") if isinstance(dual, Mapping) else None
            if isinstance(modules, Mapping):
                for key in ("1", "2"):
                    if isinstance(modules.get(key), Mapping):
                        self._ensure_pcu_module(int(key))
        elif pcu_module is not None:
            self._ensure_pcu_module(pcu_module)
        for name, source_name, transform in self._counter_specs():
            if dual_enabled and pcu_energy_module_id(name) is not None:
                # Explicit per-module capture samples feed these counters via
                # record_pcu_module_sample(); never refresh them from cached
                # selected-block snapshots.
                continue
            state = self.counters[name]
            current = source_values.get(source_name)
            last_at = _maybe_ts(state.get("last_sample_at"))
            last_source = state.get("last_source_value")
            max_gap = (PCU_ENERGY_MAX_GAP_S
                       if pcu_energy_module_id(name) is not None else 5.0)
            if current is not None and last_at is not None and last_source is not None:
                dt = (generated - last_at).total_seconds()
                if 0 < dt <= max_gap:
                    state["value_wh"] += 0.5 * (
                        float(transform(last_source)) + float(transform(current))
                    ) * dt / 3600.0
                else:
                    stat = self._stat(name)
                    stat["gaps"] += 1
            if current is None:
                state["last_sample_at"] = None
                state["last_source_value"] = None
            else:
                state["last_sample_at"] = _iso(generated)
                state["last_source_value"] = float(current)
        failed = any(
            block.get("outcome") != "success" or not block.get("fresh")
            for block in blocks.values() if isinstance(block, Mapping))
        if failed:
            self.bucket_failed = True
        valid = {item["name"]: item for item in samples
                 if item.get("outcome") == "success" and item.get("fresh")
                 and item.get("value") is not None
                 and _finite(item.get("value"))}
        for name in self._summary_channels():
            if name in self.counters:
                stat = self._stat(name)
                counter = self.counters[name]
                value = counter["value_wh"]
                if stat["first"] is None:
                    stat["first"] = value
                    stat["first_at"] = generated
                stat["last"] = value
                stat["last_at"] = generated
                stat["count"] += 1
                stat["sum"] = value
                stat["min"] = value if stat["min"] is None else min(stat["min"], value)
                stat["max"] = value if stat["max"] is None else max(stat["max"], value)
                previous_at = stat.get("_previous_sample_at")
                if previous_at is not None:
                    dt = (generated - previous_at).total_seconds()
                    max_gap = (PCU_ENERGY_MAX_GAP_S
                               if pcu_energy_module_id(name) is not None else 5.0)
                    if 0 < dt <= max_gap:
                        stat["covered"] += dt
                    elif dt > max_gap:
                        stat["gaps"] += 1
                stat["_previous_sample_at"] = generated
                continue
            sample = valid.get(name)
            stat = self._stat(name)
            if sample is None:
                if stat["last_at"] is not None:
                    stat["gaps"] += 1
                continue
            value = float(sample["value"])
            if stat["count"] == 0:
                stat["first"] = value
                stat["first_at"] = generated
                stat["min"] = value
                stat["max"] = value
            else:
                stat["min"] = min(stat["min"], value)
                stat["max"] = max(stat["max"], value)
            previous_at = stat.get("_previous_sample_at")
            if previous_at is not None:
                dt = (generated - previous_at).total_seconds()
                if 0 < dt <= 5.0:
                    stat["covered"] += dt
                elif dt > 5.0:
                    stat["gaps"] += 1
            stat["count"] += 1
            stat["sum"] += value
            stat["last"] = value
            stat["last_at"] = generated
            stat["_previous_sample_at"] = generated
        if self._last_checkpoint_at is None:
            self._last_checkpoint_at = generated
        checkpoint_due = (
            (generated - self._last_checkpoint_at).total_seconds()
            >= self.checkpoint_interval_s)
        if checkpoint_due:
            self._last_checkpoint_at = generated
        return completed, checkpoint_due

    def _energy_sources(
            self, blocks: Mapping[str, Any]
    ) -> tuple[dict[str, float | None], int | None]:
        def values(block_name: str) -> dict[str, float] | None:
            block = blocks.get(block_name)
            if not isinstance(block, Mapping):
                return None
            if block.get("outcome") != "success" or not block.get("fresh"):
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
        selector_block = blocks.get("pcu_selector")
        selector_check = (selector_block.get("selector_check")
                          if isinstance(selector_block, Mapping) else None)
        selector_consistent = (not isinstance(selector_check, Mapping) or
                               selector_check.get("consistent") is True)
        pcu_selector = values("pcu_selector") if selector_consistent else None
        pcu = values("pcu_electrical")
        pcu_module = None
        pcu_power = None
        if pcu_selector and pcu:
            raw_module = pcu_selector.get("pcu_selector")
            if _finite(raw_module) and float(raw_module).is_integer():
                candidate = int(raw_module)
                if 1 <= candidate <= 32:
                    power = pcu.get("pcu_selected_lv_power_w")
                    if power is not None:
                        pcu_module = candidate
                        pcu_power = power
        sources = {
            "battery1_power": battery.get("battery1_power") if battery else None,
            "pv_total": (pv.get("pv1_power", 0.0) + pv.get("pv2_power", 0.0))
            if pv else None,
            "inverter_active_power_total": ac.get("inverter_active_power_total")
            if ac else None,
            "pcc_active_power_total": ac.get("pcc_active_power_total")
            if ac else None,
            "load_active_power_total": load.get("load_active_power_total")
            if load else None,
        }
        if pcu_module is not None:
            sources[f"pcu_module_{pcu_module}_lv_power_w"] = pcu_power
        return sources, pcu_module

    def _finalize_bucket(self) -> list[dict[str, Any]]:
        if self.bucket_start is None:
            return []
        bucket_start = self.bucket_start
        expected = 60.0
        rows = []
        for name in self._summary_channels():
            stat = self.bucket_stats.get(name)
            if name in self.counters:
                unit = "Wh"
            else:
                unit = _CHANNEL_UNIT.get(name, "")
            if stat is None or stat["count"] == 0:
                if not (self.bucket_observed and self.bucket_failed):
                    continue
                rows.append({
                    "device_id": self.device_id, "bucket_start": _iso(bucket_start),
                    "channel": name, "unit": unit, "value": None,
                    "min_value": None, "max_value": None,
                    "first_value": None, "last_value": None,
                    "sample_count": 0, "covered_seconds": 0.0,
                    "expected_seconds": expected, "gap_count": 1,
                    "quality": "missing", "delta_wh": None,
                    "first_seen_at": None, "last_seen_at": None,
                })
                continue
            if name in self.counters:
                value = float(stat["last"] or 0.0)
                delta = value - float(
                    self.counters[name].get("last_bucket_value", value))
            else:
                value = float(stat["sum"] / stat["count"])
                delta = None
            covered = float(stat["covered"])
            gap_count = int(stat["gaps"])
            if covered >= 0.8 * expected and gap_count == 0:
                quality = "complete"
            elif stat["count"] > 0:
                quality = "partial"
            else:
                quality = "missing"
            rows.append({
                "device_id": self.device_id, "bucket_start": _iso(bucket_start),
                "channel": name, "unit": unit, "value": value,
                "min_value": stat["min"], "max_value": stat["max"],
                "first_value": stat["first"], "last_value": stat["last"],
                "sample_count": int(stat["count"]),
                "covered_seconds": round(covered, 3),
                "expected_seconds": expected,
                "gap_count": gap_count, "quality": quality,
                "delta_wh": delta,
                "first_seen_at": _iso(stat["first_at"]) if stat["first_at"] else None,
                "last_seen_at": _iso(stat["last_at"]) if stat["last_at"] else None,
            })
        return rows

    def flush(self, snapshot: Mapping[str, Any] | None = None,
              generated: datetime | None = None) -> list[dict[str, Any]]:
        if snapshot is not None and generated is not None:
            completed, _ = self.ingest(snapshot, [], generated)
            return completed
        rows = self._finalize_bucket()
        if self.bucket_start is not None:
            self.bucket_start = self.bucket_start + timedelta(minutes=1)
            self.bucket_stats = {}
            self.bucket_failed = False
            self.bucket_observed = False
        return rows

    def checkpoint(self) -> dict[str, Any]:
        return {
            "schema": "ari_sofar_energy_checkpoint_v1",
            "device_id": self.device_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "counters": self.counters,
        }


class SummaryStore:
    """Bounded SQLite store for minute/hour/day compact aggregates."""

    def __init__(self, path: str | Path, *, device_id: str,
                 minute_retention_days: int = DEFAULT_MINUTE_RETENTION_DAYS,
                 hour_retention_days: int = DEFAULT_HOUR_RETENTION_DAYS,
                 day_retention_days: int = DEFAULT_DAY_RETENTION_DAYS):
        self.path = Path(path).expanduser()
        self.device_id = device_id
        self.minute_retention_days = int(minute_retention_days)
        self.hour_retention_days = int(hour_retention_days)
        self.day_retention_days = int(day_retention_days)
        self._lock = threading.RLock()
        self._last_error: str | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        self.db = sqlite3.connect(str(self.path), timeout=5.0,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self._init_schema()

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
              UNIQUE(device_id, resolution, bucket_start, channel)
            );
            CREATE INDEX IF NOT EXISTS summary_lookup
              ON summary_rows(device_id, channel, resolution, bucket_start, summary_id);
            CREATE INDEX IF NOT EXISTS summary_bucket
              ON summary_rows(device_id, resolution, bucket_start);
            """)
            self.db.execute(
                "INSERT OR REPLACE INTO summary_meta(key,value) VALUES('schema',?)",
                (SUMMARY_CONTRACT,))
            self.db.commit()

    @staticmethod
    def _bucket(dt: datetime, resolution: str) -> datetime:
        if resolution == "day":
            return dt.replace(hour=0, minute=0, second=0, microsecond=0)
        if resolution == "hour":
            return dt.replace(minute=0, second=0, microsecond=0)
        return dt.replace(second=0, microsecond=0)

    def write_minute(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        with self._lock:
            try:
                with self.db:
                    for row in rows:
                        self.db.execute("""INSERT INTO summary_rows(
                            device_id,resolution,bucket_start,channel,unit,value,
                            min_value,max_value,first_value,last_value,sample_count,
                            covered_seconds,expected_seconds,gap_count,quality,
                            delta_wh,first_seen_at,last_seen_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
                              last_seen_at=excluded.last_seen_at""",
                            (row["device_id"], "minute", row["bucket_start"],
                             row["channel"], row["unit"], row["value"],
                             row["min_value"], row["max_value"],
                             row["first_value"], row["last_value"],
                             row["sample_count"], row["covered_seconds"],
                             row["expected_seconds"], row["gap_count"],
                             row["quality"], row["delta_wh"],
                             row["first_seen_at"], row["last_seen_at"]))
                    affected = {(row["device_id"], row["channel"],
                                 self._bucket(_parse_ts(row["bucket_start"]), "hour"))
                                for row in rows}
                    for device_id, channel, hour_start in affected:
                        self._rollup(device_id, channel, "minute", "hour", hour_start)
                    hours = {(device_id, self._bucket(hour_start, "day"))
                             for device_id, _channel, hour_start in affected}
                    for device_id, day_start in hours:
                        self._rollup_day(device_id, day_start)
                self._last_error = None
            except sqlite3.Error as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise

    def _rollup(self, device_id: str, channel: str, source_res: str,
                target_res: str, bucket_start: datetime) -> None:
        end = bucket_start + (timedelta(hours=1) if target_res == "hour"
                              else timedelta(days=1))
        rows = self.db.execute("""SELECT * FROM summary_rows
            WHERE device_id=? AND channel=? AND resolution=? AND bucket_start>=?
              AND bucket_start<?
            ORDER BY bucket_start, summary_id""",
            (device_id, channel, source_res, _iso(bucket_start),
             _iso(end))).fetchall()
        self._write_rollup(device_id, channel, target_res, bucket_start, rows)

    def _rollup_day(self, device_id: str, day_start: datetime) -> None:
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
            self._write_rollup(device_id, channel, "day", day_start, rows)

    def _write_rollup(self, device_id: str, channel: str, resolution: str,
                      bucket_start: datetime, rows: list[sqlite3.Row]) -> None:
        if not rows:
            return
        valid = [row for row in rows if row["value"] is not None]
        count = sum(int(row["sample_count"]) for row in valid)
        weighted = sum(float(row["value"]) * int(row["sample_count"])
                       for row in valid)
        value = weighted / count if count else None
        covered = sum(float(row["covered_seconds"]) for row in valid)
        expected = sum(float(row["expected_seconds"]) for row in valid)
        gaps = sum(int(row["gap_count"]) for row in valid)
        units = [row["unit"] for row in rows if row["unit"]]
        unit = units[0] if units else ""
        if valid and covered >= 0.8 * expected and gaps == 0:
            quality = "complete"
        elif valid:
            quality = "partial"
        else:
            quality = "missing"
        if channel.startswith("integrated_"):
            first_value = valid[0]["first_value"] if valid else None
            last_value = valid[-1]["last_value"] if valid else None
            value = last_value
            min_value = min((row["min_value"] for row in valid
                             if row["min_value"] is not None), default=None)
            max_value = max((row["max_value"] for row in valid
                             if row["max_value"] is not None), default=None)
            delta = sum(float(row["delta_wh"]) for row in valid
                        if row["delta_wh"] is not None)
        else:
            first_value = valid[0]["first_value"] if valid else None
            last_value = valid[-1]["last_value"] if valid else None
            min_value = min((row["min_value"] for row in valid
                             if row["min_value"] is not None), default=None)
            max_value = max((row["max_value"] for row in valid
                             if row["max_value"] is not None), default=None)
            delta = None
        self.db.execute("""INSERT INTO summary_rows(
            device_id,resolution,bucket_start,channel,unit,value,min_value,
            max_value,first_value,last_value,sample_count,covered_seconds,
            expected_seconds,gap_count,quality,delta_wh,first_seen_at,last_seen_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(device_id,resolution,bucket_start,channel)
            DO UPDATE SET unit=excluded.unit,value=excluded.value,
              min_value=excluded.min_value,max_value=excluded.max_value,
              first_value=excluded.first_value,last_value=excluded.last_value,
              sample_count=excluded.sample_count,
              covered_seconds=excluded.covered_seconds,
              expected_seconds=excluded.expected_seconds,
              gap_count=excluded.gap_count,quality=excluded.quality,
              delta_wh=excluded.delta_wh,
              first_seen_at=excluded.first_seen_at,last_seen_at=excluded.last_seen_at""",
            (device_id, resolution, _iso(bucket_start), channel, unit, value,
             min_value, max_value, first_value, last_value, count, covered,
             expected, gaps, quality, delta,
             rows[0]["first_seen_at"], rows[-1]["last_seen_at"]))

    def prune(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        removed = 0
        with self._lock:
            try:
                for resolution, days in (
                        ("minute", self.minute_retention_days),
                        ("hour", self.hour_retention_days),
                        ("day", self.day_retention_days)):
                    cutoff = now - timedelta(days=days)
                    cursor = self.db.execute("""DELETE FROM summary_rows
                        WHERE resolution=? AND bucket_start<?""",
                        (resolution, _iso(cutoff)))
                    removed += max(0, cursor.rowcount)
                self.db.commit()
                try:
                    self.db.execute("PRAGMA incremental_vacuum(64)")
                except sqlite3.Error:
                    pass
                self._last_error = None
            except sqlite3.Error as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
        return removed

    def query(self, *, start: datetime, end: datetime,
              channels: list[str] | None, limit: int,
              after: int | None) -> dict[str, Any]:
        span = end - start
        resolution = ("day" if span > timedelta(days=90) else
                      "hour" if span > timedelta(days=2) else "minute")
        clause = "device_id=? AND resolution=? AND bucket_start>=? AND bucket_start<=?"
        params: list[Any] = [self.device_id, resolution, _iso(start), _iso(end)]
        if channels:
            clause += " AND channel IN (" + ",".join("?" for _ in channels) + ")"
            params.extend(channels)
        if after is not None:
            clause += " AND summary_id>?"
            params.append(after)
        sql = f"""SELECT * FROM summary_rows WHERE {clause}
            ORDER BY bucket_start, summary_id LIMIT ?"""
        params.append(limit + 1)
        try:
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=5)
            db.row_factory = sqlite3.Row
            try:
                rows = db.execute(sql, params).fetchall()
            finally:
                db.close()
        except sqlite3.Error:
            rows = []
        page = rows[:limit]
        has_more = len(rows) > limit
        samples = []
        for row in page:
            value = row["value"]
            samples.append({
                "measurement_id": row["summary_id"],
                "sequence": int(_parse_ts(row["bucket_start"]).timestamp()),
                "device_id": row["device_id"],
                "name": row["channel"],
                "value": value,
                "unit": row["unit"],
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
                "catalogue_version": "v1",
                "decoder_version": "summary/1",
                "source": "omarchy_summary",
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
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
            })
        return {
            "samples": samples, "has_more": has_more,
            "oldest_id": samples[0]["measurement_id"] if samples else None,
            "newest_id": samples[-1]["measurement_id"] if samples else None,
            "next_after": samples[-1]["measurement_id"] if has_more and samples else None,
            "resolution": resolution,
        }

    def status(self) -> dict[str, Any]:
        try:
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=5)
            try:
                counts = {res: db.execute(
                    """SELECT COUNT(*) FROM summary_rows WHERE resolution=?""",
                    (res,)).fetchone()[0] for res in ("minute", "hour", "day")}
                bounds = db.execute(
                    "SELECT MIN(bucket_start),MAX(bucket_start) FROM summary_rows"
                ).fetchone()
            finally:
                db.close()
        except sqlite3.Error as exc:
            counts = {"minute": 0, "hour": 0, "day": 0}
            bounds = (None, None)
            self._last_error = f"{type(exc).__name__}: {exc}"
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += Path(str(self.path) + suffix).stat().st_size
            except OSError:
                pass
        return {
            "contract": SUMMARY_CONTRACT,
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
        }

    def close(self) -> None:
        with self._lock:
            try:
                self.db.commit()
            except sqlite3.Error:
                pass
            try:
                self.db.close()
            except sqlite3.Error:
                pass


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
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                             uri=True, timeout=5)
        db.row_factory = sqlite3.Row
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
        }


class RamFirstRuntime:
    """Coordinates RAM history, energy/summaries, events and sessions."""

    def __init__(self, config, *, event_log, wall_clock: Callable[[], datetime],
                 summaries_enabled: bool = True):
        self.config = config
        self.device_id = config.device_id
        self.catalogue_id = config.catalogue_id
        self.catalogue_version = config.catalogue_version
        self._wall_clock = wall_clock
        self._lock = threading.RLock()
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
                    day_retention_days=config.recording.day_retention_days)
            except Exception as exc:
                self._summary_error = f"{type(exc).__name__}: {exc}"
        checkpoint = self._load_checkpoint()
        self.energy = EnergyIntegrator(
            device_id=config.device_id, checkpoint=checkpoint,
            checkpoint_interval_s=config.recording.energy_checkpoint_interval_s)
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
        self._checkpoint_path = (
            Path(config.state_dir).expanduser() / "energy_state.json")
        self._protection_path = (
            Path(config.state_dir).expanduser() / "protection_state.json")
        self._writer = threading.Thread(
            target=self._writer_loop, name="local-acquisition-persistence",
            daemon=True)
        self._writer.start()

    def _load_checkpoint(self) -> dict[str, Any] | None:
        path = Path(self.config.state_dir).expanduser() / "energy_state.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or \
                data.get("schema") != "ari_sofar_energy_checkpoint_v1":
            return None
        return data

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
            quality = "fresh_success" if outcome == "success" and fresh and \
                isinstance(raw, list) else (
                    "stale" if outcome in ("success", "stale") else outcome)
            error = block.get("error")
            if outcome == "success" and fresh and isinstance(raw, list):
                try:
                    decoded = decode_block_fields(
                        name, raw, catalogue_id=self.catalogue_id,
                        catalogue_version=self.catalogue_version)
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
            for metric in decoded:
                samples.append({
                    "name": metric["name"], "value": metric["value"],
                    "unit": metric["unit"], "quality": quality,
                    "outcome": outcome, "fresh": fresh,
                    "error_category": block.get("error_category"),
                    "error": error,
                    "semantic_status": metric["semantic_status"],
                    "sign_status": metric["sign_status"],
                    "catalogue_id": metric["catalogue_id"],
                    "catalogue_version": metric["catalogue_version"],
                    "decoder_version": metric["decoder_version"],
                    "source": "local_acquisition",
                    "block_name": name,
                    "request_started_at": block.get("request_started_at"),
                    "response_received_at": block.get("response_received_at"),
                    "recorded_at": generated,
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
        samples = self._decode(snapshot)
        raw_blocks = {
            name: (list(block.get("raw_words"))
                   if isinstance(block.get("raw_words"), list) else None)
            for name, block in (snapshot.get("blocks") or {}).items()
            if isinstance(block, Mapping)
        }
        with self._lock:
            self.ring.add_snapshot(snapshot, samples, generated, raw_blocks)
            completed, checkpoint_due = self.energy.ingest(
                snapshot, samples, generated)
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

    def _writer_loop(self) -> None:
        while not self._stop.is_set() or not self._queue.empty():
            try:
                task = self._queue.get(timeout=0.2)
            except queue.Empty:
                self._writer_tick()
                continue
            try:
                self._handle_task(task)
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
            finally:
                self._queue.task_done()
            self._writer_tick()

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
        fd = os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, path)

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
        if use_summaries:
            result = self.store.query(start=start_dt, end=end_dt,
                                      channels=channel_list, limit=limit, after=after)
            resolution = result.get("resolution", "minute")
            if not result["samples"] and self._queue.unfinished_tasks:
                # A just-finalized minute summary may still be queued for the
                # background writer; drain the bounded query path once so an
                # explicit history read never reports an empty summary while
                # committed RAM work is pending.
                self.flush(timeout=0.5)
                result = self.store.query(
                    start=start_dt, end=end_dt, channels=channel_list,
                    limit=limit, after=after)
                resolution = result.get("resolution", "minute")
        if result is None or not result["samples"]:
            fallback = self.ring.query(start=start_dt, end=end_dt,
                                       channels=channel_list, limit=limit,
                                       after=after, include_raw=include_raw)
            if result is None or fallback["samples"]:
                result = fallback
        samples = result["samples"]
        summary_status = self.store.status() if self.store is not None else {
            "enabled": False, "measurement_rows": 0, "db_bytes": 0}
        return {
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "device_id": self.device_id,
            "enabled": True, "start": _iso(start_dt), "end": _iso(end_dt),
            "channels": channel_list, "limit": limit, "after": after,
            "next_after": result.get("next_after"),
            "has_more": bool(result.get("has_more")), "count": len(samples),
            "samples": samples, "resolution": resolution,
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
            "read_only_source": True,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            ring = self.ring.status(_utc(self._wall_clock()))
            summaries = (self.store.status() if self.store is not None else
                         {"enabled": False, "measurement_rows": 0, "db_bytes": 0})
            result = {
                "enabled": self.config.recording.enabled,
                "mode": self.config.recording.mode,
                "closed": self._closed,
                "path_name": "summaries.sqlite3",
                "ram_history": ring,
                "summaries": summaries,
                "energy": {
                    "updated_at": _iso(self._wall_clock()),
                    "counters": {name: {
                        "value_wh": item["value_wh"],
                        "last_sample_at": item["last_sample_at"],
                    } for name, item in self.energy.counters.items()},
                    "persisted_checkpoint": self._checkpoint_path.name,
                },
                "event_queue_dropped": self._dropped_tasks,
                "summary_batches_dropped": self._dropped_summaries,
                "last_prune_at": self._last_prune_at,
                "sessions": self.sessions.status(),
                "protection_state": {
                    "path_name": self._protection_path.name,
                    "exists": self._protection_path.is_file(),
                    "last_known_not_current_after_restart": True,
                    "change_based_persistence": True,
                },
                "last_error": self._last_error,
                "retention_hours": self.ring.history_seconds / 3600.0,
                "max_rows": self.ring.max_samples,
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
        return result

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
