"""Read-only projection of Omarchy RAM snapshots into Viewer latest payloads."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import copy
from datetime import datetime, timezone
import json
import math
import threading
import time
from typing import Any, Mapping

from ari_sofar.auxiliary import mask_self_bits_set, mask_supports
from ari_sofar.bms_telemetry import (
    BMS_REALTIME_SCALING_FIELDS, field_metadata as bms_field_metadata,
    raw_integer as bms_raw_integer, scale_overrides as bms_scale_overrides,
)
from ari_sofar.decoder import DECODER_VERSION, decode_block
from ari_sofar.derived import derived
from ari_sofar.local_acquisition.client import SnapshotClient, SnapshotClientError
from ari_sofar.local_acquisition.pcu_investigation import decode_pcu_identity

AC_MASK_ADDRESS = 0x0480
LOAD_MASK_ADDRESS = 0x0500
LOAD_MASK_SPAN = 64
SELECTED_PCU_BLOCKS = frozenset({
    "pcu_selector", "pcu_state_temperature", "pcu_electrical",
})
UNRESOLVED_UNIT_CHANNELS = frozenset({"bms_realtime_capacity"})

# Viewer-side snapshot sharing bounds (NET-02 / RES-01).
SNAPSHOT_CACHE_TTL_MIN_S = 0.5
SNAPSHOT_CACHE_TTL_MAX_S = 1.0
SNAPSHOT_NEGATIVE_BACKOFF_MAX_S = 2.0
SNAPSHOT_CACHE_MAX_DEVICES = 64


def snapshot_cache_ttl(device) -> float:
    """Cache TTL matched to acquisition cadence, bounded to 0.5..1.0 s."""
    try:
        poll = float(getattr(device, "poll_interval", 1.0) or 1.0)
    except (TypeError, ValueError):
        poll = 1.0
    if not math.isfinite(poll) or poll <= 0:
        poll = 1.0
    return max(SNAPSHOT_CACHE_TTL_MIN_S,
               min(SNAPSHOT_CACHE_TTL_MAX_S, poll))


def snapshot_client_for_device(device) -> SnapshotClient:
    if getattr(device, "transport", None) != "shared_snapshot":
        raise SnapshotClientError(
            "device is not configured for shared_snapshot",
            category="configuration_error")
    client = SnapshotClient(
        getattr(device, "address", "127.0.0.1") or "127.0.0.1",
        port=int(getattr(device, "port", 18082) or 18082),
        token_file=getattr(device, "token_file", None),
        use_tls=bool(getattr(device, "use_tls", False)),
        ca_file=getattr(device, "ca_file", None),
        network_timeout_s=float(getattr(device, "network_timeout_s", 4.0) or 4.0))
    client.expected_device_id = str(getattr(device, "id", "") or "")
    return client


def snapshot_client_for_interface(interface, *, expected_device_id: str = "inverter_home") -> SnapshotClient:
    if not getattr(interface, "token_file", None):
        raise SnapshotClientError(
            "local snapshot interface has no owner-only token configured",
            category="configuration_error")
    client = SnapshotClient(
        getattr(interface, "address", "127.0.0.1") or "127.0.0.1",
        port=int(getattr(interface, "port", 18082) or 18082),
        token_file=getattr(interface, "token_file", None),
        use_tls=bool(getattr(interface, "use_tls", False)),
        ca_file=getattr(interface, "ca_file", None),
        network_timeout_s=float(
            getattr(interface, "network_timeout_s", 4.0) or 4.0))
    client.expected_device_id = expected_device_id
    return client


def _wall_time_s() -> float:
    """Wall-clock seconds corresponding to snapshot/owner timestamps.

    Cache freshness requires both monotonic elapsed time and wall-clock
    elapsed time (recorded at fetch completion) to stay within the TTL.  This
    keeps production coalescing bounded by real time while also preventing a
    cache entry from outliving a source clock advance (for example a simulated
    or stepped source clock).  A backward wall-clock adjustment cannot extend
    cache life beyond the monotonic bound.
    """
    return datetime.now(timezone.utc).timestamp()


def _endpoint_key(device_id: str, source) -> tuple[Any, ...]:
    try:
        port = int(getattr(source, "port", 18082) or 18082)
    except (TypeError, ValueError):
        port = 18082
    try:
        timeout = round(float(
            getattr(source, "network_timeout_s", 4.0) or 4.0), 6)
    except (TypeError, ValueError):
        timeout = 4.0
    return (
        str(device_id),
        str(getattr(source, "address", "127.0.0.1") or "127.0.0.1"),
        port,
        str(getattr(source, "token_file", None) or ""),
        bool(getattr(source, "use_tls", False)),
        str(getattr(source, "ca_file", None) or ""),
        timeout,
    )


def _pcu_projection_signature(snapshot: Mapping[str, Any]) -> tuple[str, ...]:
    """Stable signature for out-of-cycle PCU fields republished without sequence."""
    parts = []
    for key in ("pcu_investigation", "pcu_investigation_last_verified",
                "pcu_dual", "pcu_dual_last_verified"):
        value = snapshot.get(key)
        if value is None:
            parts.append("")
            continue
        try:
            parts.append(json.dumps(
                value, sort_keys=True, separators=(",", ":"), default=str))
        except (TypeError, ValueError):
            parts.append(repr(value))
    return tuple(parts)


def _device_cache_key(device) -> tuple[Any, ...]:
    return _endpoint_key(str(getattr(device, "id", "")), device)


def _interface_cache_key(device, interface) -> tuple[Any, ...]:
    return _endpoint_key(str(getattr(device, "id", "")), interface)


_DROP_CLIENT_CATEGORIES = frozenset({
    "configuration_error", "snapshot_auth_error", "snapshot_identity_mismatch",
    "snapshot_invalid_response", "local_snapshot_not_configured",
})


class _DeviceSnapshotCache:
    """Bounded per-device snapshot + persistent-client state.

    One raw snapshot and one latest projection are retained per device entry;
    old values are replaced rather than accumulated.  Fetches are single-flight
    per event loop, and failures use a bounded negative cache that never serves
    an expired snapshot as if it were current.
    """

    def __init__(self, key: tuple[Any, ...], device_id: str):
        self.key = key
        self.device_id = str(device_id)
        self._lock = threading.RLock()
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_at = 0.0
        self._snapshot_wall_at = 0.0
        self._snapshot_token: tuple[Any, ...] | None = None
        self._ttl_s = SNAPSHOT_CACHE_TTL_MAX_S
        self._negative_until = 0.0
        self._consecutive_failures = 0
        self._last_error: str | None = None
        self._last_error_category: str | None = None
        self._last_sequence: int | None = None
        self._sequence_advanced: bool | None = None
        self._fetch_in_progress = False
        self._sync_fetch_lock = threading.Lock()
        self._snapshot_client = None
        self._history_client = None
        self._loop = None
        self._fetch_lock = None
        self._projection_loop = None
        self._projection_lock = None
        self._latest_key: tuple[Any, ...] | None = None
        self._latest_payload: dict[str, Any] | None = None
        self.fetch_attempts = 0
        self.fetch_successes = 0
        self.fetch_failures = 0
        self.cache_hits = 0
        self.negative_hits = 0
        self.singleflight_joins = 0
        self.projection_builds = 0
        self.projection_hits = 0

    def _async_lock_for(self, loop, attr: str):
        with self._lock:
            if getattr(self, attr) is not loop or (
                    loop.is_closed() if hasattr(loop, "is_closed") else False):
                setattr(self, attr, loop)
                if attr == "_loop":
                    self._fetch_lock = asyncio.Lock()
                else:
                    self._projection_lock = asyncio.Lock()
            return self._fetch_lock if attr == "_loop" else self._projection_lock

    def _cached_error(self) -> SnapshotClientError:
        with self._lock:
            return SnapshotClientError(
                self._last_error or "snapshot unavailable",
                category=self._last_error_category or "snapshot_unavailable")

    def _fetch_snapshot_sync(self, device) -> dict[str, Any]:
        with self._lock:
            if self._snapshot_client is None:
                self._snapshot_client = snapshot_client_for_device(device)
            client = self._snapshot_client
        # Serialize even if a caller task is cancelled while the worker thread
        # is still completing: the persistent client is never used by two
        # worker threads concurrently.
        with self._sync_fetch_lock:
            snapshot = client.fetch_snapshot()
        if not isinstance(snapshot, Mapping):
            raise SnapshotClientError(
                "snapshot response must be an object",
                category="snapshot_invalid_response")
        if snapshot.get("device_id") != getattr(device, "id", None):
            raise SnapshotClientError(
                "snapshot device identity mismatch",
                category="snapshot_identity_mismatch")
        return dict(snapshot)

    def _snapshot_is_fresh(self, now: float, wall_now: float) -> bool:
        return bool(
            self._snapshot is not None and
            now - self._snapshot_at < self._ttl_s and
            wall_now - self._snapshot_wall_at < self._ttl_s)

    def discard_snapshot_client(self) -> None:
        with self._lock:
            client, self._snapshot_client = self._snapshot_client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def discard_history_client(self) -> None:
        with self._lock:
            client, self._history_client = self._history_client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def fetch_history_sync(self, interface, kwargs: Mapping[str, Any]
                           ) -> dict[str, Any]:
        with self._lock:
            if self._history_client is None:
                self._history_client = snapshot_client_for_interface(
                    interface, expected_device_id=self.device_id)
            client = self._history_client
        return client.fetch_history(**dict(kwargs))

    def fetch_raw_history_sync(self, interface, kwargs: Mapping[str, Any]
                               ) -> dict[str, Any]:
        with self._lock:
            if self._history_client is None:
                self._history_client = snapshot_client_for_interface(
                    interface, expected_device_id=self.device_id)
            client = self._history_client
        return client.fetch_raw_history(**dict(kwargs))

    def clear(self) -> None:
        with self._lock:
            self._snapshot = None
            self._snapshot_at = 0.0
            self._snapshot_wall_at = 0.0
            self._snapshot_token = None
            self._latest_key = None
            self._latest_payload = None
            self._last_sequence = None
            self._sequence_advanced = None

    def close(self) -> None:
        with self._lock:
            clients = (self._snapshot_client, self._history_client)
            self._snapshot_client = None
            self._history_client = None
            self._snapshot = None
            self._snapshot_at = 0.0
            self._snapshot_wall_at = 0.0
            self._snapshot_token = None
            self._latest_key = None
            self._latest_payload = None
            self._last_sequence = None
            self._sequence_advanced = None
        for client in clients:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def stats(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            return {
                "device_id": self.device_id,
                "cached": self._snapshot is not None,
                "snapshot_sequence": (
                    self._snapshot.get("sequence")
                    if isinstance(self._snapshot, Mapping) else None),
                "snapshot_age_s": (
                    round(max(0.0, now - self._snapshot_at), 3)
                    if self._snapshot is not None else None),
                "ttl_s": self._ttl_s,
                "negative_backoff_active": now < self._negative_until,
                "consecutive_failures": self._consecutive_failures,
                "last_error": self._last_error,
                "last_error_category": self._last_error_category,
                "fetch_attempts": self.fetch_attempts,
                "fetch_successes": self.fetch_successes,
                "fetch_failures": self.fetch_failures,
                "cache_hits": self.cache_hits,
                "negative_hits": self.negative_hits,
                "singleflight_joins": self.singleflight_joins,
                "projection_builds": self.projection_builds,
                "projection_hits": self.projection_hits,
                "projection_cached": self._latest_payload is not None,
                "has_snapshot_client": self._snapshot_client is not None,
                "has_history_client": self._history_client is not None,
            }


class ViewerSnapshotCache:
    """Lazy, thread-safe bounded registry of per-device snapshot entries."""

    def __init__(self, max_entries: int = SNAPSHOT_CACHE_MAX_DEVICES):
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._entries: OrderedDict[tuple[Any, ...], _DeviceSnapshotCache] = \
            OrderedDict()

    def get_or_create(self, key: tuple[Any, ...], device_id: str
                      ) -> _DeviceSnapshotCache:
        evicted = []
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry
            while len(self._entries) >= self.max_entries:
                _old_key, old = self._entries.popitem(last=False)
                evicted.append(old)
            entry = _DeviceSnapshotCache(key, device_id)
            self._entries[key] = entry
        for old in evicted:
            old.close()
        return entry

    def close_device_ids(self, device_ids: set[str]) -> int:
        entries = []
        with self._lock:
            for key in list(self._entries):
                entry = self._entries[key]
                if entry.device_id in device_ids:
                    entries.append(self._entries.pop(key))
        for entry in entries:
            entry.close()
        return len(entries)

    def close_all(self) -> int:
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            entry.close()
        return len(entries)

    def stats(self, device_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            entries = list(self._entries.values())
        return [entry.stats() for entry in entries
                if device_id is None or entry.device_id == device_id]


_DEFAULT_SNAPSHOT_CACHE = ViewerSnapshotCache()


def _entry_for_device(device) -> _DeviceSnapshotCache:
    return _DEFAULT_SNAPSHOT_CACHE.get_or_create(
        _device_cache_key(device), str(getattr(device, "id", "")))


def _entry_for_interface(device, interface) -> _DeviceSnapshotCache:
    return _DEFAULT_SNAPSHOT_CACHE.get_or_create(
        _interface_cache_key(device, interface), str(getattr(device, "id", "")))


def snapshot_cache_stats(device=None) -> list[dict[str, Any]]:
    device_id = getattr(device, "id", None) if device is not None else None
    return _DEFAULT_SNAPSHOT_CACHE.stats(device_id)


def snapshot_freshness_context_for_device(device) -> dict[str, Any] | None:
    """Return cache freshness context for the device without creating an entry."""
    key = _device_cache_key(device)
    with _DEFAULT_SNAPSHOT_CACHE._lock:
        entry = _DEFAULT_SNAPSHOT_CACHE._entries.get(key)
    if entry is None:
        return None
    with entry._lock:
        if entry._snapshot is None:
            return None
        return {
            "consecutive_failures": entry._consecutive_failures,
            "snapshot_sequence": entry._snapshot.get("sequence")
            if isinstance(entry._snapshot, Mapping) else None,
            "last_sequence": entry._last_sequence,
            "sequence_advanced": entry._sequence_advanced,
        }


def reset_snapshot_cache() -> int:
    """Close and remove all entries (test/shutdown helper; no device I/O)."""
    return _DEFAULT_SNAPSHOT_CACHE.close_all()


def close_snapshot_cache_for_devices(devices) -> int:
    device_ids = {str(getattr(device, "id", "")) for device in devices}
    return _DEFAULT_SNAPSHOT_CACHE.close_device_ids(device_ids)


async def fetch_snapshot_for_device(device) -> dict[str, Any]:
    """Return a shared cached snapshot, coalescing concurrent refreshes.

    The cache timestamp is recorded after the blocking fetch completes so a
    slower-than-TTL fetch still gets its full intended TTL.  Failures clear the
    expired snapshot and establish a bounded negative backoff; an explicit
    SnapshotClientError is raised rather than serving stale data forever.
    """
    entry = _entry_for_device(device)
    ttl = snapshot_cache_ttl(device)
    now = time.monotonic()
    wall_now = _wall_time_s()
    with entry._lock:
        entry._ttl_s = ttl
        if entry._snapshot_is_fresh(now, wall_now):
            entry.cache_hits += 1
            return entry._snapshot
        if now < entry._negative_until:
            entry.negative_hits += 1
            raise entry._cached_error()
        if entry._fetch_in_progress:
            entry.singleflight_joins += 1
    loop = asyncio.get_running_loop()
    lock = entry._async_lock_for(loop, "_loop")
    async with lock:
        now = time.monotonic()
        wall_now = _wall_time_s()
        with entry._lock:
            if entry._snapshot_is_fresh(now, wall_now):
                entry.cache_hits += 1
                return entry._snapshot
            if now < entry._negative_until:
                entry.negative_hits += 1
                raise entry._cached_error()
            entry._fetch_in_progress = True
            entry.fetch_attempts += 1
        try:
            snapshot = await asyncio.to_thread(
                entry._fetch_snapshot_sync, device)
        except asyncio.CancelledError:
            with entry._lock:
                entry._fetch_in_progress = False
            raise
        except Exception as exc:
            category = (str(getattr(exc, "category", "") or "")
                        or "snapshot_unavailable")
            with entry._lock:
                entry._fetch_in_progress = False
                entry.fetch_failures += 1
                entry._consecutive_failures += 1
                base = max(0.25, entry._ttl_s)
                backoff = min(
                    SNAPSHOT_NEGATIVE_BACKOFF_MAX_S,
                    base * (2 ** min(entry._consecutive_failures - 1, 3)))
                entry._negative_until = time.monotonic() + backoff
                entry._last_error = str(exc)
                entry._last_error_category = category
                entry._snapshot = None
                entry._snapshot_at = 0.0
                entry._snapshot_wall_at = 0.0
                entry._snapshot_token = None
                entry._latest_key = None
                entry._latest_payload = None
            if category in _DROP_CLIENT_CATEGORIES:
                await asyncio.to_thread(entry.discard_snapshot_client)
            raise
        with entry._lock:
            entry._fetch_in_progress = False
            completed = time.monotonic()
            wall_completed = _wall_time_s()
            token = (snapshot.get("sequence"), snapshot.get("generated_at"),
                     snapshot.get("catalogue_id"),
                     snapshot.get("catalogue_version"),
                     snapshot.get("config_digest"),
                     _pcu_projection_signature(snapshot))
            if entry._snapshot_token != token:
                entry._latest_key = None
                entry._latest_payload = None
            try:
                sequence = int(snapshot.get("sequence"))
            except (TypeError, ValueError):
                sequence = None
            if sequence is not None:
                if entry._last_sequence is None:
                    entry._sequence_advanced = True
                else:
                    entry._sequence_advanced = sequence > entry._last_sequence
                entry._last_sequence = sequence
            entry._snapshot = snapshot
            entry._snapshot_at = completed
            entry._snapshot_wall_at = wall_completed
            entry._snapshot_token = token
            entry.fetch_successes += 1
            entry._consecutive_failures = 0
            entry._negative_until = 0.0
            entry._last_error = None
            entry._last_error_category = None
        return snapshot


async def fetch_local_history_for_device(
        device, interface, *, start=None, end=None, channels=None,
        limit=1000, after=None, include_raw=False) -> dict[str, Any]:
    """Fetch one history page through a persistent per-device connection."""
    entry = _entry_for_interface(device, interface)
    kwargs = {
        "start": start, "end": end, "channels": channels,
        "limit": limit, "after": after, "include_raw": include_raw,
    }
    try:
        return await asyncio.to_thread(
            entry.fetch_history_sync, interface, kwargs)
    except Exception as exc:
        category = (str(getattr(exc, "category", "") or "")
                    or "snapshot_unavailable")
        if category in _DROP_CLIENT_CATEGORIES:
            await asyncio.to_thread(entry.discard_history_client)
        raise


async def fetch_local_raw_history_for_device(
        device, interface, *, start=None, end=None, blocks=None,
        limit=1000, after=None) -> dict[str, Any]:
    """Fetch one retained raw-block page through the persistent client."""
    entry = _entry_for_interface(device, interface)
    kwargs = {
        "start": start, "end": end, "blocks": blocks,
        "limit": limit, "after": after,
    }
    try:
        return await asyncio.to_thread(
            entry.fetch_raw_history_sync, interface, kwargs)
    except Exception as exc:
        category = (str(getattr(exc, "category", "") or "")
                    or "snapshot_unavailable")
        if category in _DROP_CLIENT_CATEGORIES:
            await asyncio.to_thread(entry.discard_history_client)
        raise


def _latest_projection_key(snapshot: Mapping[str, Any], device,
                           catalogue) -> tuple[Any, ...]:
    blocks = snapshot.get("blocks")
    block_signature = ()
    if isinstance(blocks, Mapping):
        block_signature = tuple(
            (str(name), block.get("outcome") if isinstance(block, Mapping)
             else None,
             block.get("fresh") if isinstance(block, Mapping) else None,
             block.get("response_received_at")
             if isinstance(block, Mapping) else None)
            for name, block in blocks.items())
    return (
        snapshot.get("sequence"), snapshot.get("generated_at"),
        snapshot.get("cycle_started_at"), snapshot.get("cycle_completed_at"),
        snapshot.get("catalogue_id"), snapshot.get("catalogue_version"),
        snapshot.get("config_digest"), snapshot.get("communication_outcome"),
        snapshot.get("cycle_outcome"), snapshot.get("limitations"),
        snapshot.get("degraded_blocks"),
        block_signature, _pcu_projection_signature(snapshot),
        getattr(device, "id", None), getattr(device, "model", None),
        getattr(device, "firmware", None),
        getattr(device, "state_interval_s", None),
        getattr(device, "state_policy", None),
        getattr(device, "dc_bus_interval_s", None),
        getattr(catalogue, "id", None), getattr(catalogue, "version", None),
    )


def _build_latest_payload(snapshot: Mapping[str, Any], device,
                          catalogue) -> dict[str, Any]:
    from .capability import ac_capability, internal_status, load_capability
    payload = snapshot_to_latest(snapshot, device, catalogue)
    by_name = payload.pop("blocks_by_name", {})
    ac_block = by_name.get("ac")
    payload["ac_capability"] = ac_capability(
        ac_block, catalogue.definitions if catalogue else ())
    load_block = by_name.get("load_mask")
    if load_block is not None and load_block.get("outcome") != "success":
        load_block = None
    payload["load_capability"] = load_capability(
        load_block, catalogue.definitions if catalogue else ())
    latest_state = next((item for item in payload["measurements"]
                         if item["name"] == "inverter_operating_state"), None)
    latest_bus = next((item for item in payload["measurements"]
                       if item["name"] == "dc_bus_voltage"), None)
    state_target = (device.state_interval_s
                    if device.state_interval_s is not None else
                    1.0 if device.state_policy in ("adaptive", "catalogue",
                                                   "every_cycle") else None)
    payload["internal"] = internal_status(
        payload, None, latest_state=latest_state, latest_bus=latest_bus,
        state_block=by_name.get("state"),
        bus_block=by_name.get("dc_bus_voltage"),
        bus_target_interval_s=device.dc_bus_interval_s,
        state_target_interval_s=state_target)
    return payload


async def project_latest_for_device(device, snapshot: Mapping[str, Any],
                                    catalogue) -> dict[str, Any]:
    """Offload latest projection and reuse one bounded result per snapshot."""
    entry = _entry_for_device(device)
    key = _latest_projection_key(snapshot, device, catalogue)
    with entry._lock:
        if entry._latest_key == key and entry._latest_payload is not None:
            entry.projection_hits += 1
            return entry._latest_payload
    loop = asyncio.get_running_loop()
    lock = entry._async_lock_for(loop, "_projection_loop")
    async with lock:
        with entry._lock:
            if entry._latest_key == key and entry._latest_payload is not None:
                entry.projection_hits += 1
                return entry._latest_payload
        payload = await asyncio.to_thread(
            _build_latest_payload, snapshot, device, catalogue)
        with entry._lock:
            entry._latest_key = key
            entry._latest_payload = payload
            entry.projection_builds += 1
        return payload


def _mask_status(words: Any, base: int, address: int) -> str:
    try:
        values = list(words)
        if len(values) != 4 or not mask_self_bits_set(values, base):
            return "unknown"
        return "supported" if mask_supports(tuple(values), base, address) else "unsupported"
    except (TypeError, ValueError):
        return "unknown"


def _pcu_investigation_fresh(result: Mapping[str, Any]) -> bool:
    return bool(
        result.get("ok") is True and
        result.get("outcome") == "success" and
        result.get("restoration_verified") is True and
        result.get("sequential") is True and
        result.get("simultaneous") is False)


def _age_seconds(reference: Any, timestamp: Any) -> float | None:
    reference_dt = _snapshot_timestamp(reference)
    stamp_dt = _snapshot_timestamp(timestamp)
    if reference_dt is None or stamp_dt is None:
        return None
    return round(max(0.0, (reference_dt - stamp_dt).total_seconds()), 3)


def _snapshot_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _decode_pcu_identity_safe(raw: Any) -> dict[str, Any]:
    """Decode PCU identity raw words without ever aborting snapshot projection."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return {}
    try:
        decoded = decode_pcu_identity(list(raw))
    except Exception:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _pcu_investigation_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    modules = {}
    raw_modules = result.get("modules") if isinstance(result.get("modules"), Mapping) else {}
    for key, module in sorted(raw_modules.items(), key=lambda item: str(item[0])):
        if not isinstance(module, Mapping):
            continue
        identity = module.get("identity") if isinstance(module.get("identity"), Mapping) else {}
        modules[str(key)] = {
            "selector": module.get("selector"),
            "module_id": identity.get("module_id"),
            "serial_ascii": identity.get("serial_ascii"),
            "serial_words": list(identity.get("serial_words") or []),
            "serial_raw_words": list(identity.get("raw_words") or []),
            "serial_decode_status": identity.get("serial_decode_status"),
            "serial_type_note": identity.get("serial_type_note"),
            "captured_at": module.get("captured_at"),
            "capture_order": list(module.get("capture_order") or []),
            "captured": bool(module.get("captured")),
        }
    return {
        "contract": result.get("contract"),
        "transaction_id": result.get("transaction_id"),
        "outcome": result.get("outcome"),
        "ok": bool(result.get("ok")),
        "original_selector": result.get("original_selector"),
        "target_selector": result.get("target_selector"),
        "population": result.get("population"),
        "capture_mode": "sequential_one_shot",
        "freshness": "last_verified",
        "sequential": True,
        "simultaneous": False,
        "restoration_required": bool(result.get("restoration_required")),
        "restoration_verified": bool(result.get("restoration_verified")),
        "interrupted": bool(result.get("interrupted")),
        "errors": list(result.get("errors") or []),
        "modules": modules,
    }


def _pcu_measurement_add(
        output: list[dict[str, Any]], *, start_id: int, device, catalogue,
        cycle_id: str, sequence: int, compatibility: str,
        reference_time: Any, module_key: str, module: Mapping[str, Any],
        channel: str, address: int, raw_words: list[int] | None, value: Any,
        unit: str, sign_status: str, block: Mapping[str, Any],
        source: str, capture_mode: str, fresh: bool,
        freshness: str, semantic_status: str = "documented_unverified",
        captured_at: Any = None) -> None:
    output.append({
        "measurement_id": start_id + len(output) + 1,
        "device_id": device.id,
        "cycle_id": cycle_id,
        "block_id": None,
        "name": channel,
        "raw_address": address,
        "raw_words": list(raw_words) if raw_words is not None else None,
        "value": value,
        "unit": unit,
        "decoder_version": DECODER_VERSION,
        "semantic_status": semantic_status,
        "validation_status": semantic_status,
        "sign_status": sign_status,
        "catalogue_id": getattr(catalogue, "id", None),
        "catalogue_version": getattr(catalogue, "version", None),
        "request_started_at": block.get("request_started_at"),
        "response_received_at": block.get("response_received_at"),
        "communication_latency_ms": block.get("latency_ms"),
        "communication_outcome": block.get("outcome"),
        "decode_outcome": "success",
        "storage_outcome": "not_persisted",
        "catalogue_compatibility_status": compatibility,
        "capability_status": "not_applicable",
        "snapshot_sequence": sequence,
        "fresh": bool(fresh),
        "freshness": freshness,
        "measurement_age_s": _age_seconds(
            reference_time, block.get("response_received_at")),
        **({"freshness_max_age_s": module["freshness_max_age_s"]}
           if isinstance(module.get("freshness_max_age_s"), (int, float))
           and not isinstance(module.get("freshness_max_age_s"), bool)
           else {}),
        "source": source,
        "capture_mode": capture_mode,
        "capture_order": list(module.get("capture_order") or []),
        "captured_at": captured_at if captured_at is not None else
        module.get("captured_at"),
        "module_selector": module.get("selector"),
        "module_key": module_key,
        "raw_block_reference": {
            "snapshot_sequence": sequence,
            "block_name": block.get("name") or block.get("block_name") or (
                "identity" if address == 0x6010 else
                "state_temperature" if 0x6020 <= address <= 0x6022 else
                "electrical"),
            "block_id": None,
            "cycle_id": cycle_id,
            "address": block.get("address", address),
            "count": block.get("count", block.get(
                "quantity", len(raw_words) if raw_words is not None else None)),
            "source": "omarchy_snapshot",
        },
    })


def _project_pcu_module_values(
        output: list[dict[str, Any]], *, start_id: int, device, catalogue,
        cycle_id: str, sequence: int, compatibility: str,
        reference_time: Any, module_key: str, module: Mapping[str, Any],
        blocks: Mapping[str, Any], values: Mapping[str, Any],
        source: str, capture_mode: str, fresh: bool,
        freshness: str, captured_at: Any) -> None:
    prefix = f"pcu_module_{module_key}_"
    identity = values.get("identity")
    if isinstance(identity, Mapping):
        raw_block = blocks.get("identity") if isinstance(
            blocks.get("identity"), Mapping) else {}
        raw = list(raw_block.get("raw_words") or [])
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence, compatibility=compatibility,
            reference_time=reference_time, module_key=module_key,
            module=module, channel=prefix + "id", address=0x6010,
            raw_words=raw[:1] if raw else None, value=identity.get("module_id"),
            unit="code", sign_status="not_applicable", block=raw_block,
            source=source, capture_mode=capture_mode, fresh=fresh,
            freshness=freshness, captured_at=captured_at)
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence, compatibility=compatibility,
            reference_time=reference_time, module_key=module_key,
            module=module, channel=prefix + "serial", address=0x6011,
            raw_words=raw[1:11] if len(raw) > 1 else None,
            value=identity.get("serial_ascii"), unit="text",
            sign_status="not_applicable", block=raw_block,
            source=source, capture_mode=capture_mode, fresh=fresh,
            freshness=freshness, captured_at=captured_at)
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence, compatibility=compatibility,
            reference_time=reference_time, module_key=module_key,
            module=module, channel=prefix + "serial_words", address=0x6011,
            raw_words=raw[1:11] if len(raw) > 1 else None,
            value=(", ".join(str(int(word)) for word in raw[1:11])
                   if len(raw) > 1 else None),
            unit="text", sign_status="not_applicable", block=raw_block,
            source=source, capture_mode=capture_mode, fresh=fresh,
            freshness=freshness, captured_at=captured_at)
    state = values.get("state_temperature")
    if isinstance(state, Mapping):
        raw_block = blocks.get("state_temperature") if isinstance(
            blocks.get("state_temperature"), Mapping) else {}
        raw = list(raw_block.get("raw_words") or [])
        for suffix, address, raw_slice, key, unit, sign in (
                ("state_code", 0x6020, raw[0:1], "state_code", "code",
                 "not_applicable"),
                ("state_label", 0x6020, raw[0:1], "state_label", "text",
                 "not_applicable"),
                ("internal_temperature_c", 0x6021, raw[1:2],
                 "internal_temperature_c", "°C", "not_applicable"),
                ("radiator1_temperature_c", 0x6022, raw[2:3],
                 "radiator1_temperature_c", "°C", "unvalidated_preserved")):
            _pcu_measurement_add(
                output, start_id=start_id, device=device, catalogue=catalogue,
                cycle_id=cycle_id, sequence=sequence,
                compatibility=compatibility, reference_time=reference_time,
                module_key=module_key, module=module,
                channel=prefix + suffix, address=address,
                raw_words=raw_slice if raw else None, value=state.get(key),
                unit=unit, sign_status=sign, block=raw_block,
                source=source, capture_mode=capture_mode, fresh=fresh,
                freshness=freshness, captured_at=captured_at)
    electrical = values.get("electrical")
    if isinstance(electrical, Mapping):
        raw_block = blocks.get("electrical") if isinstance(
            blocks.get("electrical"), Mapping) else {}
        raw = list(raw_block.get("raw_words") or [])
        for suffix, address, raw_slice, key, unit, sign in (
                ("hv_voltage_v", 0x602C, raw[0:1], "hv_voltage_v", "V",
                 "not_applicable"),
                ("lv_voltage_v", 0x602D, raw[1:2], "lv_voltage_v", "V",
                 "not_applicable"),
                ("lv_current_a", 0x602E, raw[2:3], "lv_current_a", "A",
                 "unvalidated_preserved"),
                ("lv_power_w", 0x602F, raw[3:4], "lv_power_w", "W",
                 "unvalidated_preserved")):
            _pcu_measurement_add(
                output, start_id=start_id, device=device, catalogue=catalogue,
                cycle_id=cycle_id, sequence=sequence,
                compatibility=compatibility, reference_time=reference_time,
                module_key=module_key, module=module,
                channel=prefix + suffix, address=address,
                raw_words=raw_slice if raw else None, value=electrical.get(key),
                unit=unit, sign_status=sign, block=raw_block,
                source=source, capture_mode=capture_mode, fresh=fresh,
                freshness=freshness, captured_at=captured_at)


def _pcu_investigation_measurements(
        result: Mapping[str, Any], device, catalogue, *,
        cycle_id: str, sequence: int,
        compatibility: str, reference_time: Any = None,
        prefix: str = "pcu_module", include_modules: set[str] | None = None,
        start_id: int = 9_000_000) -> list[dict[str, Any]]:
    if not _pcu_investigation_fresh(result):
        return []
    raw_modules = result.get("modules")
    if not isinstance(raw_modules, Mapping):
        return []
    output: list[dict[str, Any]] = []

    def add(module_key: str, module: Mapping[str, Any], channel: str,
            address: int, raw_words: list[int] | None, value: Any, unit: str,
            sign_status: str, *, block: Mapping[str, Any],
            semantic_status: str = "documented_unverified") -> None:
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence,
            compatibility=compatibility, reference_time=reference_time,
            module_key=module_key, module=module, channel=channel,
            address=address, raw_words=raw_words, value=value, unit=unit,
            sign_status=sign_status, block=block,
            source="omarchy_pcu_investigation",
            capture_mode="sequential_one_shot", fresh=False,
            freshness="last_verified", semantic_status=semantic_status)

    for key, module in sorted(raw_modules.items(), key=lambda item: str(item[0])):
        if not isinstance(module, Mapping):
            continue
        module_key = str(key)
        if include_modules is not None and module_key not in include_modules:
            continue
        selector = module.get("selector", key)
        channel_prefix = f"{prefix}_{module_key}_"
        identity = module.get("identity")
        if isinstance(identity, Mapping) and identity.get("outcome") == "success":
            raw = list(identity.get("raw_words") or [])
            add(module_key, module, channel_prefix + "id", 0x6010,
                raw[:1] if raw else None, identity.get("module_id"), "code",
                "not_applicable", block=identity)
            add(module_key, module, channel_prefix + "serial", 0x6011,
                raw[1:11] if len(raw) > 1 else None,
                identity.get("serial_ascii"), "text", "not_applicable",
                block=identity)
            add(module_key, module, channel_prefix + "serial_words", 0x6011,
                raw[1:11] if len(raw) > 1 else None,
                ", ".join(str(int(word)) for word in raw[1:11]) or None,
                "text", "not_applicable", block=identity)
        state = module.get("state_temperature")
        if isinstance(state, Mapping) and state.get("outcome") == "success":
            raw = list(state.get("raw_words") or [])
            add(module_key, module, channel_prefix + "state_code", 0x6020,
                raw[0:1] if len(raw) > 0 else None, state.get("state_code"),
                "code", "not_applicable", block=state)
            add(module_key, module, channel_prefix + "state_label", 0x6020,
                raw[0:1] if len(raw) > 0 else None,
                state.get("state_label"), "text", "not_applicable", block=state)
            add(module_key, module, channel_prefix + "internal_temperature_c",
                0x6021, raw[1:2] if len(raw) > 1 else None,
                state.get("internal_temperature_c"), "°C", "not_applicable",
                block=state)
            add(module_key, module, channel_prefix + "radiator1_temperature_c",
                0x6022, raw[2:3] if len(raw) > 2 else None,
                state.get("radiator1_temperature_c"), "°C",
                "unvalidated_preserved", block=state)
        electrical = module.get("electrical")
        if isinstance(electrical, Mapping) and electrical.get("outcome") == "success":
            raw = list(electrical.get("raw_words") or [])
            add(module_key, module, channel_prefix + "hv_voltage_v", 0x602C,
                raw[0:1] if len(raw) > 0 else None,
                electrical.get("hv_voltage_v"), "V", "not_applicable",
                block=electrical)
            add(module_key, module, channel_prefix + "lv_voltage_v", 0x602D,
                raw[1:2] if len(raw) > 1 else None,
                electrical.get("lv_voltage_v"), "V", "not_applicable",
                block=electrical)
            add(module_key, module, channel_prefix + "lv_current_a", 0x602E,
                raw[2:3] if len(raw) > 2 else None,
                electrical.get("lv_current_a"), "A", "unvalidated_preserved",
                block=electrical)
            add(module_key, module, channel_prefix + "lv_power_w", 0x602F,
                raw[3:4] if len(raw) > 3 else None,
                electrical.get("lv_power_w"), "W", "unvalidated_preserved",
                block=electrical)
        _ = selector
    return output


def _automatic_pcu_candidates(
        snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Choose latest valid automatic module candidates and persisted PCU 2."""
    candidates: dict[str, dict[str, Any]] = {}
    dual = snapshot.get("pcu_dual")
    dual_map = dual if isinstance(dual, Mapping) else {}
    dual_modules = dual_map.get("modules") if isinstance(
        dual_map.get("modules"), Mapping) else {}
    restoration = dual_map.get("restoration") if isinstance(
        dual_map.get("restoration"), Mapping) else {}
    restoration_required = restoration.get("required") is True
    restoration_verified = restoration.get("verified") is True
    for key in ("1", "2"):
        entry = dual_modules.get(key)
        if not isinstance(entry, Mapping):
            continue
        data = entry.get("data")
        blocks = entry.get("raw_blocks")
        if not isinstance(data, Mapping) or not isinstance(blocks, Mapping):
            continue
        identity = data.get("identity")
        state = data.get("state_temperature")
        electrical = data.get("electrical")
        if not all(isinstance(item, Mapping)
                   for item in (identity, state, electrical)):
            continue
        raw_identity = blocks.get("identity")
        raw_state = blocks.get("state_temperature")
        raw_electrical = blocks.get("electrical")
        if not all(isinstance(item, Mapping) and item.get("outcome") == "success"
                   for item in (raw_identity, raw_state, raw_electrical)):
            continue
        module_id = identity.get("module_id")
        try:
            module_id = int(module_id)
        except (TypeError, ValueError):
            continue
        serial = identity.get("serial_ascii")
        if module_id != int(key) or not isinstance(serial, str) or \
                not serial.strip():
            continue
        raw_identity_words = raw_identity.get("raw_words")
        if isinstance(raw_identity_words, (list, tuple)) and \
                len(raw_identity_words) >= 1:
            try:
                decoded_identity = decode_pcu_identity(list(raw_identity_words))
            except Exception:
                continue
            if decoded_identity.get("module_id") != module_id or \
                    decoded_identity.get("serial_ascii") != serial:
                continue
        else:
            continue
        historical_identities = _snapshot_historical_pcu_identities(snapshot)
        if _snapshot_live_identity_conflicts(
                int(key), raw_identity_words, serial,
                historical_identities):
            continue
        # Automatic dual telemetry requires verified module identity and a
        # settled restoration qualification. PCU 2 always requires verified
        # restoration; module 1 may be live before any selector write while no
        # restoration obligation is pending, but never while restoration is
        # required/unverified after a write.
        restoration_settled = bool(
            not restoration_required and
            (key == "1" or restoration_verified))
        live = bool(
            dual_map.get("enabled") is True and entry.get("fresh") is True and
            restoration_settled)
        freshness_max_age_s = entry.get("freshness_max_age_s")
        if not isinstance(freshness_max_age_s, (int, float)) or \
                isinstance(freshness_max_age_s, bool) or \
                freshness_max_age_s <= 0:
            cadence = dual_map.get("cadence") if isinstance(
                dual_map.get("cadence"), Mapping) else {}
            interval = cadence.get(f"pcu{key}_interval_s")
            poll = cadence.get("poll_interval_s", 1.0)
            freshness_max_age_s = (
                float(interval) * 2.0 + float(poll)
                if isinstance(interval, (int, float)) and
                not isinstance(interval, bool) and interval > 0 else
                (61.0 if key == "1" else 121.0))
        candidates[key] = {
            "module_key": key,
            "module_id": module_id,
            "serial_ascii": serial,
            "serial_words": list(identity.get("serial_words") or []),
            "serial_raw_words": list(raw_identity.get("raw_words") or []),
            "captured_at": entry.get("captured_at"),
            "capture_order": [1, 2, 3],
            "freshness_max_age_s": freshness_max_age_s,
            "fresh": live,
            "freshness": "live" if live else "last_verified",
            "source": "omarchy_pcu_dual",
            "blocks": {
                "identity": raw_identity,
                "state_temperature": raw_state,
                "electrical": raw_electrical,
            },
            "values": {
                "identity": identity,
                "state_temperature": state,
                "electrical": electrical,
            },
            "capture_mode": "automatic_sequential",
        }
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping) and persisted.get("module") == 2:
        capture = persisted.get("capture") if isinstance(
            persisted.get("capture"), Mapping) else persisted
        captured_at = capture.get("captured_at")
        current = candidates.get("2")
        choose = current is None
        if current is not None and isinstance(captured_at, str):
            current_at = str(current.get("captured_at") or "")
            choose = captured_at > current_at
        if choose:
            blocks = {
                key: capture.get(key) for key in
                ("identity", "state_temperature", "electrical")
            }
            restoration = (capture.get("restoration")
                           if isinstance(capture.get("restoration"), Mapping)
                           else {})
            restoration_qualified = bool(
                restoration.get("restoration_verified") is True and
                restoration.get("restoration_required") is not True)
            if restoration_qualified and all(
                    isinstance(blocks[key], Mapping)
                    for key in blocks):
                identity = blocks["identity"]
                serial = identity.get("serial_ascii")
                raw_identity_words = identity.get("raw_words")
                identity_valid = bool(
                    isinstance(serial, str) and serial.strip() and
                    identity.get("module_id") == 2 and
                    identity.get("outcome") == "success")
                if identity_valid and isinstance(
                        raw_identity_words, (list, tuple)) and \
                        len(raw_identity_words) >= 1:
                    try:
                        decoded_identity = decode_pcu_identity(
                            list(raw_identity_words))
                    except Exception:
                        decoded_identity = {}
                    identity_valid = bool(
                        decoded_identity.get("module_id") == 2 and
                        decoded_identity.get("serial_ascii") == serial)
                else:
                    identity_valid = False
                if identity_valid:
                    candidates["2"] = {
                        "module_key": "2",
                        "module_id": 2,
                        "serial_ascii": serial,
                        "serial_words": list(identity.get("serial_words") or []),
                        "serial_raw_words": list(
                            identity.get("raw_words") or []),
                        "captured_at": captured_at,
                        "capture_order": list(
                            capture.get("capture_order") or [1, 2, 3]),
                        "fresh": False,
                        "freshness": "last_verified",
                        "source": "omarchy_pcu_dual_last_verified",
                        "blocks": blocks,
                        "values": {
                            "identity": identity,
                            "state_temperature": blocks["state_temperature"],
                            "electrical": blocks["electrical"],
                        },
                        "capture_mode": "automatic_sequential",
                    }
    return candidates


def _pcu_dual_summary(
        snapshot: Mapping[str, Any],
        candidates: Mapping[str, Mapping[str, Any]],
        reference_time: Any,
) -> dict[str, Any] | None:
    dual = snapshot.get("pcu_dual")
    dual_map = dual if isinstance(dual, Mapping) else {}
    if not candidates and not dual_map:
        return None
    modules = {}
    for key in ("1", "2"):
        candidate = candidates.get(key)
        if candidate is None:
            modules[key] = {
                "selector": int(key), "module_id": key,
                "serial_ascii": None, "captured_at": None,
                "fresh": False, "status": "unavailable",
                "freshness": "unavailable", "source": None,
            }
            continue
        captured_at = candidate.get("captured_at")
        age = _age_seconds(reference_time, candidate.get("captured_at"))
        modules[key] = {
            "selector": int(key),
            "module_id": int(key),
            "serial_ascii": candidate.get("serial_ascii"),
            "serial_words": list(candidate.get("serial_words") or []),
            "captured_at": captured_at,
            "capture_order": list(candidate.get("capture_order") or []),
            "captured": True,
            "fresh": bool(candidate.get("fresh")),
            "status": "live" if candidate.get("fresh") else "last_verified",
            "freshness": candidate.get("freshness"),
            "source": candidate.get("source"),
            "age_s": age,
        }
    live_keys = [k for k, m in modules.items() if m.get("fresh")]
    return {
        "contract": dual_map.get("contract"),
        "enabled": bool(dual_map.get("enabled") is True),
        "capture_mode": "automatic_sequential",
        "sequential": True,
        "simultaneous": False,
        "freshness": ("live" if live_keys else
                      "last_verified" if any(
                          m.get("captured") for m in modules.values())
                      else "unavailable"),
        "cadence": dual_map.get("cadence"),
        "restoration": dual_map.get("restoration"),
        "selector_writes": dual_map.get("selector_writes"),
        "captures": dual_map.get("captures"),
        "trial": dual_map.get("trial"),
        "blocked_reason": dual_map.get("blocked_reason"),
        "startup_gate": dual_map.get("startup_gate"),
        "publication_error": dual_map.get("publication_error"),
        "energy_error": dual_map.get("energy_error"),
        "last_persistence_error": (
            (dual_map.get("last_verified_capture") or {}).get(
                "last_persistence_error")
            if isinstance(dual_map.get("last_verified_capture"), Mapping)
            else None),
        "modules": modules,
    }


def _projected_unit(channel: str, unit: Any) -> tuple[Any, str | None]:
    """Never project the unresolved 0x900E capacity as an implied percent."""
    if channel in UNRESOLVED_UNIT_CHANNELS:
        return "unresolved", "unresolved"
    return unit, None


def _snapshot_historical_pcu_identities(
        snapshot: Mapping[str, Any]) -> dict[int, list[dict[str, Any]]]:
    result: dict[int, list[dict[str, Any]]] = {1: [], 2: []}

    def add(module_id: Any, serial: Any, raw_words: Any, source: str) -> None:
        if isinstance(module_id, bool):
            return
        try:
            module = int(module_id)
        except (TypeError, ValueError):
            return
        if not 1 <= module <= 32:
            return
        raw = list(raw_words) if isinstance(raw_words, (list, tuple)) else None
        serial_text = (serial.strip() if isinstance(serial, str) and
                       serial.strip() else None)
        conflict = False
        if raw is not None and len(raw) >= 1:
            decoded = _decode_pcu_identity_safe(raw)
            decoded_module = decoded.get("module_id")
            decoded_serial = decoded.get("serial_ascii")
            if decoded_module is not None and decoded_module != module:
                conflict = True
            if serial_text is None and isinstance(decoded_serial, str) and \
                    decoded_serial.strip():
                serial_text = decoded_serial.strip()
            elif isinstance(decoded_serial, str) and decoded_serial.strip() and \
                    serial_text != decoded_serial.strip():
                conflict = True
        entry = {
            "module_id": module, "serial_ascii": serial_text,
            "raw_words": raw, "source": source, "conflict": conflict,
        }
        if entry not in result.setdefault(module, []):
            result[module].append(entry)

    investigation = (snapshot.get("pcu_investigation_last_verified") or
                     snapshot.get("pcu_investigation"))
    if isinstance(investigation, Mapping):
        modules = investigation.get("modules")
        if isinstance(modules, Mapping):
            for key, module in modules.items():
                if not isinstance(module, Mapping):
                    continue
                identity = (module.get("identity")
                            if isinstance(module.get("identity"), Mapping)
                            else {})
                raw = identity.get("raw_words",
                                   identity.get("serial_raw_words"))
                add(identity.get("module_id", module.get("module_id", key)),
                    identity.get("serial_ascii",
                                 module.get("serial_ascii")),
                    raw if raw is not None else module.get("raw_words"),
                    "snapshot_pcu_investigation")
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping):
        capture = (persisted.get("capture")
                   if isinstance(persisted.get("capture"), Mapping)
                   else persisted)
        identity = (capture.get("identity")
                    if isinstance(capture.get("identity"), Mapping) else {})
        add(identity.get("module_id", capture.get("module")),
            identity.get("serial_ascii"), identity.get("raw_words"),
            "snapshot_pcu_dual_last_verified")
        restoration = (capture.get("restoration")
                       if isinstance(capture.get("restoration"), Mapping)
                       else {})
        journal = (restoration.get("journal")
                   if isinstance(restoration.get("journal"), Mapping) else {})
        raw1 = journal.get("original_pcu1_identity_raw_words")
        if isinstance(raw1, (list, tuple)) and raw1:
            add(1, None, raw1,
                "snapshot_pcu_dual_last_verified_restoration")
    return result


def _snapshot_live_identity_conflicts(
        module_id: int, live_raw: Any, live_serial: Any,
        historical: Mapping[int, Sequence[Mapping[str, Any]]]) -> bool:
    for entry in historical.get(module_id, ()):
        if entry.get("conflict") is True:
            return True
        historical_serial = entry.get("serial_ascii")
        if isinstance(historical_serial, str) and historical_serial.strip() and \
                isinstance(live_serial, str) and live_serial.strip() and \
                historical_serial.strip() != live_serial.strip():
            return True
        historical_raw = entry.get("raw_words")
        if isinstance(historical_raw, (list, tuple)) and \
                isinstance(live_raw, (list, tuple)) and \
                len(historical_raw) >= 2 and len(live_raw) >= 2 and \
                list(historical_raw[1:]) != list(live_raw[1:]):
            return True
    return False


def _snapshot_known_pcu_identities(
        snapshot: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    identities: dict[int, dict[str, Any]] = {}

    def add(module_id: Any, serial: Any, raw_words: Any, source: str) -> None:
        if isinstance(module_id, bool):
            return
        try:
            mid = int(module_id)
        except (TypeError, ValueError):
            return
        if not 1 <= mid <= 32:
            return
        serial_text = (serial.strip() if isinstance(serial, str) and
                       serial.strip() else None)
        raw = (list(raw_words)
               if isinstance(raw_words, (list, tuple)) else None)
        existing = identities.get(mid)
        if isinstance(existing, Mapping):
            existing_serial = existing.get("serial_ascii")
            conflict = bool(
                existing.get("invalid_identity") is True or
                existing.get("conflict") is True or
                (isinstance(existing_serial, str) and
                 existing_serial.strip() and serial_text and
                 existing_serial.strip() != serial_text))
            existing_raw = existing.get("raw_words")
            if not conflict and isinstance(existing_raw, (list, tuple)) and \
                    isinstance(raw, (list, tuple)) and \
                    len(existing_raw) >= 2 and len(raw) >= 2 and \
                    list(existing_raw[1:]) != list(raw[1:]):
                conflict = True
            if conflict:
                identities[mid] = {
                    "module_id": mid,
                    "serial_ascii": None,
                    "raw_words": raw if raw is not None
                    else (list(existing_raw)
                          if isinstance(existing_raw, (list, tuple)) else None),
                    "source": "snapshot_pcu_identity_conflict",
                    "invalid_identity": True,
                    "conflict": True,
                }
                return
        identities[mid] = {
            "module_id": mid,
            "serial_ascii": serial_text,
            "raw_words": raw,
            "source": source,
        }

    investigation = (snapshot.get("pcu_investigation_last_verified") or
                     snapshot.get("pcu_investigation"))
    if isinstance(investigation, Mapping):
        modules = investigation.get("modules")
        if isinstance(modules, Mapping):
            for key, module in modules.items():
                if not isinstance(module, Mapping):
                    continue
                identity = (module.get("identity")
                            if isinstance(module.get("identity"), Mapping)
                            else {})
                raw = identity.get("raw_words",
                                   identity.get("serial_raw_words"))
                module_id = identity.get("module_id",
                                         module.get("module_id", key))
                serial = identity.get("serial_ascii",
                                      module.get("serial_ascii"))
                if isinstance(raw, (list, tuple)) and len(raw) >= 1:
                    decoded = _decode_pcu_identity_safe(raw)
                    if not decoded:
                        try:
                            mid = int(module_id)
                        except (TypeError, ValueError):
                            continue
                        identities[mid] = {
                            "module_id": mid, "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_investigation",
                            "invalid_identity": True,
                        }
                        continue
                    decoded_id = decoded.get("module_id")
                    decoded_serial = decoded.get("serial_ascii")
                    invalid = False
                    if decoded_id is not None and decoded_id != module_id:
                        invalid = True
                    elif serial is not None and isinstance(
                            decoded_serial, str) and decoded_serial.strip() \
                            and str(serial).strip() != decoded_serial.strip():
                        invalid = True
                    if invalid:
                        try:
                            mid = int(module_id)
                        except (TypeError, ValueError):
                            continue
                        identities[mid] = {
                            "module_id": mid, "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_investigation",
                            "invalid_identity": True,
                        }
                        continue
                    if serial is None:
                        serial = decoded_serial
                add(module_id, serial, raw, "snapshot_pcu_investigation")
    dual = snapshot.get("pcu_dual")
    if isinstance(dual, Mapping):
        modules = dual.get("modules")
        if isinstance(modules, Mapping):
            for key, module in modules.items():
                if not isinstance(module, Mapping):
                    continue
                data = module.get("data")
                identity = (data.get("identity")
                            if isinstance(data, Mapping) and
                            isinstance(data.get("identity"), Mapping) else {})
                raw = module.get("identity_raw_words",
                                 identity.get("raw_words"))
                module_id = identity.get("module_id", key)
                serial = module.get("serial_ascii",
                                    identity.get("serial_ascii"))
                if isinstance(raw, (list, tuple)) and len(raw) >= 1:
                    decoded = _decode_pcu_identity_safe(raw)
                    if not decoded:
                        try:
                            expected_invalid = int(module_id)
                        except (TypeError, ValueError):
                            continue
                        identities[expected_invalid] = {
                            "module_id": expected_invalid,
                            "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_dual",
                            "invalid_identity": True,
                        }
                        continue
                    decoded_id = decoded.get("module_id")
                    decoded_serial = decoded.get("serial_ascii")
                    invalid = False
                    try:
                        expected_id = int(module_id)
                    except (TypeError, ValueError):
                        expected_id = None
                    if expected_id is None or (
                            decoded_id is not None and
                            decoded_id != expected_id):
                        invalid = True
                    elif serial is not None and isinstance(
                            decoded_serial, str) and decoded_serial.strip() \
                            and str(serial).strip() != decoded_serial.strip():
                        invalid = True
                    if invalid:
                        if expected_id is None:
                            continue
                        identities[expected_id] = {
                            "module_id": expected_id, "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_dual",
                            "invalid_identity": True,
                        }
                        continue
                    if serial is None:
                        serial = decoded_serial
                add(module_id, serial, raw, "snapshot_pcu_dual")
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping):
        capture = (persisted.get("capture")
                   if isinstance(persisted.get("capture"), Mapping)
                   else persisted)
        identity = (capture.get("identity")
                    if isinstance(capture.get("identity"), Mapping) else {})
        raw = identity.get("raw_words")
        module_id = identity.get("module_id", capture.get("module"))
        serial = identity.get("serial_ascii")
        persisted_invalid = False
        if isinstance(raw, (list, tuple)) and len(raw) >= 1:
            decoded = _decode_pcu_identity_safe(raw)
            if not decoded:
                persisted_invalid = True
            else:
                decoded_id = decoded.get("module_id")
                decoded_serial = decoded.get("serial_ascii")
                persisted_invalid = (
                    decoded_id is not None and decoded_id != module_id)
                if serial is not None and isinstance(
                        decoded_serial, str) and decoded_serial.strip() and \
                        str(serial).strip() != decoded_serial.strip():
                    persisted_invalid = True
                if not persisted_invalid and serial is None:
                    serial = decoded_serial
        if persisted_invalid:
            try:
                mid = int(module_id)
            except (TypeError, ValueError):
                mid = None
            if mid is not None:
                identities[mid] = {
                    "module_id": mid, "serial_ascii": None,
                    "raw_words": list(raw),
                    "source": "snapshot_pcu_dual_last_verified",
                    "invalid_identity": True,
                }
        else:
            add(module_id, serial, raw, "snapshot_pcu_dual_last_verified")
        restoration = (capture.get("restoration")
                       if isinstance(capture.get("restoration"), Mapping)
                       else {})
        journal = (restoration.get("journal")
                   if isinstance(restoration.get("journal"), Mapping) else {})
        raw1 = journal.get("original_pcu1_identity_raw_words")
        if isinstance(raw1, (list, tuple)) and raw1:
            decoded1 = _decode_pcu_identity_safe(raw1)
            if not decoded1 or decoded1.get("module_id") != 1:
                identities[1] = {
                    "module_id": 1, "serial_ascii": None,
                    "raw_words": list(raw1),
                    "source": "snapshot_pcu_dual_last_verified_restoration",
                    "invalid_identity": True,
                }
            else:
                add(1, decoded1.get("serial_ascii"), raw1,
                    "snapshot_pcu_dual_last_verified_restoration")
    return identities


def _selected_pcu_attribution(
        snapshot_blocks: Mapping[str, Any],
        snapshot_source: Mapping[str, Any]) -> dict[str, Any]:
    """Validate selected-module PCU bracket and identity evidence."""
    present = any(name in snapshot_blocks for name in SELECTED_PCU_BLOCKS)
    if not present:
        return {"present": False, "withheld": False, "reason": None,
                "category": None, "selector_value": None,
                "selector_check": None, "identity_source": None}
    selector_check = None
    for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
        block = snapshot_blocks.get(name)
        if isinstance(block, Mapping) and isinstance(
                block.get("selector_check"), Mapping):
            selector_check = block.get("selector_check")
            break
    if not isinstance(selector_check, Mapping):
        return {"present": True, "withheld": True,
                "reason": "selector_check_missing",
                "category": "selector_identity_unverified",
                "selector_value": None, "selector_check": None,
                "identity_source": None}
    reason = selector_check.get("withheld_reason")
    category = selector_check.get("error_category")

    def withhold(reason_text: str, category_text: str = None) -> dict[str, Any]:
        return {
            "present": True, "withheld": True, "reason": reason_text,
            "category": category_text or category or
            "selector_identity_unverified",
            "selector_value": selector_value,
            "selector_check": dict(selector_check),
            "identity_source": selector_check.get("identity_source"),
        }

    before_raw = selector_check.get("before_raw")
    after_raw = selector_check.get("after_raw")
    selector_value = None
    if isinstance(before_raw, (list, tuple)) and len(before_raw) == 1 and \
            isinstance(before_raw[0], int) and \
            not isinstance(before_raw[0], bool) and \
            1 <= before_raw[0] <= 2:
        selector_value = int(before_raw[0])
    elif isinstance(selector_check.get("selector_before"), int) and \
            not isinstance(selector_check.get("selector_before"), bool) and \
            1 <= selector_check.get("selector_before") <= 2:
        selector_value = int(selector_check["selector_before"])
    else:
        selector_block = snapshot_blocks.get("pcu_selector")
        selector_raw = (selector_block.get("raw_words")
                        if isinstance(selector_block, Mapping) else None)
        if not isinstance(selector_raw, (list, tuple)) and \
                isinstance(selector_block, Mapping):
            selector_raw = selector_block.get("withheld_raw_words")
        if isinstance(selector_raw, (list, tuple)) and len(selector_raw) == 1 \
                and isinstance(selector_raw[0], int) and \
                not isinstance(selector_raw[0], bool) and \
                1 <= selector_raw[0] <= 2:
            selector_value = int(selector_raw[0])
    if selector_check.get("consistent") is not True:
        return withhold(str(reason or "selector_inconsistent"),
                        category or "selector_inconsistent")
    if isinstance(before_raw, (list, tuple)) and isinstance(after_raw, (list, tuple)):
        if list(before_raw) != list(after_raw):
            return withhold("selector_before_after_mismatch",
                            "selector_inconsistent")
    if selector_check.get("attribution") == "withheld":
        return withhold(str(reason or "attribution_withheld"))
    if selector_value is None:
        return withhold("selector_invalid_or_missing",
                        category or "selector_identity_unverified")

    known = _snapshot_known_pcu_identities(snapshot_source)
    identity = (selector_check.get("identity")
                if isinstance(selector_check.get("identity"), Mapping) else {})
    reported = selector_check.get("identity_verified")
    if reported is None and isinstance(identity.get("verified"), bool):
        reported = identity.get("verified")
    identity_module = selector_check.get(
        "identity_module_id", identity.get("module_id"))
    if identity_module is not None:
        if isinstance(identity_module, bool):
            return withhold("module_identity_invalid")
        try:
            identity_module = int(identity_module)
        except (TypeError, ValueError):
            return withhold("module_identity_invalid")
        if identity_module != selector_value:
            return withhold("module_identity_mismatch")
    serial = selector_check.get(
        "identity_serial_ascii", identity.get("serial_ascii"))
    if serial is not None and (not isinstance(serial, str) or not serial.strip()):
        return withhold("serial_identity_invalid")
    expected = known.get(selector_value)
    if expected is not None:
        if expected.get("conflict") is True or \
                expected.get("invalid_identity") is True:
            return withhold("serial_identity_conflict")
        if expected.get("module_id") != selector_value:
            return withhold("module_identity_mismatch")
        expected_serial = expected.get("serial_ascii")
        if not isinstance(expected_serial, str) or not expected_serial.strip():
            return withhold("serial_identity_missing")
        if isinstance(serial, str) and serial.strip() and \
                serial.strip() != expected_serial:
            return withhold("serial_identity_mismatch")
        selected_summary = selector_check.get("selected_identity")
        live_raw = (selected_summary.get("identity_raw_words")
                    if isinstance(selected_summary, Mapping) else None)
        if live_raw is None:
            live_raw = selector_check.get("identity_raw_words")
        expected_raw = expected.get("raw_words")
        if isinstance(live_raw, (list, tuple)) and \
                isinstance(expected_raw, (list, tuple)) and \
                len(live_raw) >= 2 and len(expected_raw) >= 2 and \
                list(live_raw[1:]) != list(expected_raw[1:]):
            return withhold("serial_identity_conflict")
        serial = expected_serial
        if reported is False:
            return withhold(str(identity.get("reason") or
                                selector_check.get("identity_reason") or
                                "identity_unverified"))
        return {
            "present": True, "withheld": False, "reason": None,
            "category": None, "selector_value": selector_value,
            "selector_check": dict(selector_check),
            "identity_source": expected.get("source"),
        }
    if reported is True:
        # Owner-recorded selector identity evidence (serial when available,
        # otherwise explicitly recorded selector-only basis).
        if not isinstance(serial, str) or not serial.strip():
            if selector_check.get("identity_checked") is True:
                return withhold(str(
                    selector_check.get("identity_reason") or
                    "serial_identity_missing"))
        return {
            "present": True, "withheld": False, "reason": None,
            "category": None, "selector_value": selector_value,
            "selector_check": dict(selector_check),
            "identity_source": selector_check.get(
                "identity_source", "selector_identity_evidence"),
        }
    return withhold(str(
        identity.get("reason") or selector_check.get("identity_reason") or
        "identity_unverified"), "selector_identity_unverified")


def snapshot_to_latest(snapshot: Mapping[str, Any], device, catalogue) -> dict[str, Any]:
    """Build the existing /latest contract without a database dependency.

    Snapshot catalogue/provenance identity is validated before any raw words
    are decoded with the assigned Viewer catalogue. Incompatible or missing
    catalogue identity withholds decoding with an explicit error while raw
    block words and provenance are preserved.
    """
    sequence = int(snapshot.get("sequence") or 0)
    cycle_id = f"omarchy:{device.id}:{sequence}"
    started = snapshot.get("cycle_started_at") or snapshot.get("generated_at")
    completed = snapshot.get("cycle_completed_at") or snapshot.get("generated_at")
    compatibility = (catalogue.compatibility(device.model, device.firmware)[1]
                     if catalogue is not None else "unverified")
    snapshot_catalogue_id = snapshot.get("catalogue_id")
    snapshot_catalogue_version = snapshot.get("catalogue_version")
    snapshot_config_digest = snapshot.get("config_digest")
    gateway_value = snapshot.get("gateway")
    gateway = (copy.deepcopy(dict(gateway_value))
               if isinstance(gateway_value, Mapping) else {})
    snapshot_gateway_session = gateway.get("gateway_session_id")
    assigned_catalogue_id = getattr(catalogue, "id", None) if catalogue is not None else None
    assigned_catalogue_version = (getattr(catalogue, "version", None)
                                  if catalogue is not None else None)
    validation_errors: list[str] = []
    if catalogue is None:
        validation_errors.append("assigned_catalogue_missing")
    else:
        if not isinstance(snapshot_catalogue_id, str) or not snapshot_catalogue_id.strip():
            validation_errors.append("snapshot_catalogue_id_missing")
        elif snapshot_catalogue_id != assigned_catalogue_id:
            validation_errors.append(
                f"snapshot_catalogue_id_mismatch:{snapshot_catalogue_id}"
                f"!={assigned_catalogue_id}")
        if not isinstance(snapshot_catalogue_version, str) or \
                not snapshot_catalogue_version.strip():
            validation_errors.append("snapshot_catalogue_version_missing")
        elif snapshot_catalogue_version != assigned_catalogue_version:
            validation_errors.append(
                f"snapshot_catalogue_version_mismatch:{snapshot_catalogue_version}"
                f"!={assigned_catalogue_version}")
    if not isinstance(snapshot_config_digest, str) or \
            not snapshot_config_digest.strip():
        validation_errors.append("snapshot_config_digest_missing_or_invalid")
    if not isinstance(gateway_value, Mapping) or not gateway_value:
        validation_errors.append("snapshot_gateway_identity_missing")
    else:
        gateway_channel = gateway.get("channel")
        gateway_slave = gateway.get("slave_id")
        if not isinstance(gateway_channel, str) or not gateway_channel.strip():
            validation_errors.append("snapshot_gateway_channel_missing")
        if isinstance(gateway_slave, bool) or not isinstance(gateway_slave, int):
            validation_errors.append("snapshot_gateway_slave_missing")
        if "gateway_session_id" not in gateway or not (
                gateway.get("gateway_session_id") is None or
                (isinstance(gateway.get("gateway_session_id"), str) and
                 gateway.get("gateway_session_id").strip())):
            validation_errors.append("snapshot_gateway_session_invalid")
    snapshot_provenance = {
        "source": snapshot.get("source"),
        "service": snapshot.get("service"),
        "service_version": snapshot.get("service_version"),
        "device_id": snapshot.get("device_id"),
        "owner_id": snapshot.get("owner_id"),
        "contract": snapshot.get("contract"),
        "sequence": sequence,
        "generated_at": snapshot.get("generated_at"),
        "cycle_started_at": snapshot.get("cycle_started_at"),
        "cycle_completed_at": snapshot.get("cycle_completed_at"),
        "communication_outcome": snapshot.get("communication_outcome"),
        "read_only": snapshot.get("read_only"),
        "physical_write_capability": snapshot.get("physical_write_capability"),
        "catalogue_id": snapshot_catalogue_id,
        "catalogue_version": snapshot_catalogue_version,
        "config_digest": snapshot_config_digest,
        "gateway": copy.deepcopy(gateway),
        "gateway_channel": gateway.get("channel"),
        "gateway_slave_id": gateway.get("slave_id"),
        "gateway_session_id": snapshot_gateway_session,
    }
    snapshot_blocks = snapshot.get("blocks") or {}
    selector_attribution = _selected_pcu_attribution(snapshot_blocks, snapshot)
    reference = completed or started
    snapshot_age_reference = snapshot.get("generated_at") or reference
    raw_snapshot_blocks = (snapshot_blocks
                           if isinstance(snapshot_blocks, Mapping) else {})
    blocks = []
    measurements = []
    block_bytes: dict[str, dict[str, Any]] = {}
    ac_mask_words = None
    load_mask_words = None
    definitions = ({definition.id: definition
                    for definition in catalogue.definitions}
                   if catalogue is not None else {})
    bms_scales = bms_scale_overrides(
        getattr(device, "firmware", None),
        getattr(device, "protocol_version", None))
    for index, (name, block) in enumerate(snapshot_blocks.items(), start=1):
        if not isinstance(block, Mapping):
            continue
        block_id = sequence * 100 + index
        raw_original = block.get("raw_words")
        raw_original = list(raw_original) if isinstance(raw_original, list) else None
        block_raw_required = raw_original
        if block_raw_required is None and isinstance(
                block.get("withheld_raw_words"), list):
            block_raw_required = list(block.get("withheld_raw_words"))
        block_prov = (block.get("provenance")
                      if isinstance(block.get("provenance"), Mapping) else {})
        block_prov_copy = dict(block_prov) if block_prov else {}
        block_errors = list(validation_errors)
        if not block_prov:
            block_errors.append("block_provenance_missing")
        else:
            for prov_key in ("catalogue_id", "catalogue_version", "config_digest"):
                prov_val = block_prov.get(prov_key)
                if not isinstance(prov_val, str) or not prov_val.strip():
                    block_errors.append(f"block_{prov_key}_missing")
            prov_cat = block_prov.get("catalogue_id")
            prov_ver = block_prov.get("catalogue_version")
            if isinstance(prov_cat, str) and prov_cat.strip():
                if catalogue is not None and prov_cat != assigned_catalogue_id:
                    block_errors.append(
                        f"block_catalogue_id_mismatch:{prov_cat}!={assigned_catalogue_id}")
                elif isinstance(snapshot_catalogue_id, str) and \
                        snapshot_catalogue_id and prov_cat != snapshot_catalogue_id:
                    block_errors.append(
                        f"block_snapshot_catalogue_id_mismatch:{prov_cat}"
                        f"!={snapshot_catalogue_id}")
            if isinstance(prov_ver, str) and prov_ver.strip():
                if catalogue is not None and prov_ver != assigned_catalogue_version:
                    block_errors.append(
                        f"block_catalogue_version_mismatch:{prov_ver}"
                        f"!={assigned_catalogue_version}")
                elif isinstance(snapshot_catalogue_version, str) and \
                        snapshot_catalogue_version and \
                        prov_ver != snapshot_catalogue_version:
                    block_errors.append(
                        f"block_snapshot_catalogue_version_mismatch:{prov_ver}"
                        f"!={snapshot_catalogue_version}")
            prov_digest = block_prov.get("config_digest")
            if isinstance(prov_digest, str) and prov_digest.strip() and \
                    isinstance(snapshot_config_digest, str) and \
                    snapshot_config_digest.strip() and \
                    prov_digest != snapshot_config_digest:
                block_errors.append(
                    f"block_config_digest_mismatch:{prov_digest}"
                    f"!={snapshot_config_digest}")
            if "gateway_session_id" not in block_prov:
                block_errors.append("block_gateway_session_id_missing")
            else:
                prov_session = block_prov.get("gateway_session_id")
                if snapshot_gateway_session is not None and \
                        prov_session is not None and \
                        prov_session != snapshot_gateway_session:
                    block_errors.append(
                        f"block_gateway_session_mismatch:{prov_session}"
                        f"!={snapshot_gateway_session}")
        # De-duplicate while preserving first-seen order.
        block_errors = list(dict.fromkeys(block_errors))
        requested_outcome = block.get("outcome")
        fresh_flag_present = "fresh" in block
        block_fresh_flag = (block.get("fresh") is True
                            if fresh_flag_present else requested_outcome == "success")
        computed_age = _age_seconds(
            snapshot_age_reference, block.get("response_received_at"))
        if computed_age is None:
            raw_age = block.get("age_s")
            if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool):
                computed_age = round(max(0.0, float(raw_age)), 3)
        max_age_s = block.get("max_age_s")
        age_metadata_valid = bool(
            computed_age is not None and
            isinstance(max_age_s, (int, float)) and
            not isinstance(max_age_s, bool) and max_age_s > 0)
        age_stale = bool(
            age_metadata_valid and computed_age > max_age_s)
        current_communication_fresh = bool(
            requested_outcome == "success" and block_fresh_flag and
            age_metadata_valid and not age_stale)
        selector_check = block.get("selector_check")
        attribution_withheld = False
        attribution_reason = None
        attribution_category = None
        if name in SELECTED_PCU_BLOCKS:
            if selector_attribution.get("withheld"):
                attribution_withheld = True
                attribution_reason = selector_attribution.get("reason")
                attribution_category = selector_attribution.get("category")
            if requested_outcome == "attribution_withheld" or \
                    block.get("withheld_raw_words") is not None:
                attribution_withheld = True
                attribution_reason = (
                    block.get("withheld_reason") or block.get("error") or
                    attribution_reason or "attribution_withheld")
                attribution_category = (
                    block.get("error_category") or attribution_category or
                    "selector_identity_issue")
        withheld_raw_words = None
        raw_words_for_public = raw_original
        decode_outcome = "not_run"
        decode_error = None
        if attribution_withheld:
            withheld_raw_words = (
                list(block.get("withheld_raw_words"))
                if isinstance(block.get("withheld_raw_words"), (list, tuple))
                else raw_original)
            raw_words_for_public = None
            decode_outcome = "not_run"
            decode_error = (
                f"attribution_withheld:{attribution_category}:"
                f"{attribution_reason}")
        elif block_errors:
            decode_outcome = "not_run"
            decode_error = "; ".join(block_errors)
        elif requested_outcome != "success":
            decode_outcome = "not_run"
            decode_error = None
        elif not current_communication_fresh:
            decode_outcome = "not_run"
            decode_error = ("block_stale_outside_max_age" if age_stale
                            else "block_not_fresh")
        elif raw_original is None:
            decode_outcome = "not_run"
            decode_error = "raw_words_missing"
        else:
            decode_outcome = "not_run"
        item: dict[str, Any] = {
            "block_id": block_id,
            "cycle_id": cycle_id,
            "device_id": device.id,
            "name": name,
            "start_address": block.get("address"),
            "register_count": block.get("count"),
            "request_started_at": block.get("request_started_at"),
            "response_received_at": block.get("response_received_at"),
            "latency_ms": block.get("latency_ms"),
            "outcome": ("attribution_withheld" if attribution_withheld
                        else requested_outcome),
            "error": block.get("error"),
            "error_category": block.get("error_category"),
            "raw_words": raw_words_for_public,
            "decode_outcome": decode_outcome,
            "storage_outcome": "not_persisted",
            "decode_error": decode_error,
            "storage_error": None,
            "catalogue_id": assigned_catalogue_id,
            "catalogue_version": assigned_catalogue_version,
            "snapshot_catalogue_id": snapshot_catalogue_id,
            "snapshot_catalogue_version": snapshot_catalogue_version,
            "config_digest": (
                block_prov.get("config_digest")
                if block_prov.get("config_digest") is not None
                else snapshot_config_digest),
            "gateway_session_id": (
                block_prov.get("gateway_session_id")
                if "gateway_session_id" in block_prov
                else snapshot_gateway_session),
            "decoder_version": DECODER_VERSION,
            "provenance": (block_prov_copy if block_prov_copy else
                           snapshot_provenance),
            "raw_block_reference": {
                "snapshot_sequence": sequence,
                "block_name": name,
                "block_id": block_id,
                "cycle_id": cycle_id,
                "address": block.get("address"),
                "count": block.get("count"),
                "source": "omarchy_snapshot",
            },
            "snapshot_sequence": sequence,
            "age_s": computed_age,
            "max_age_s": max_age_s,
            "fresh": False,
            "stale": True,
            "source": "omarchy_snapshot",
            "capability_status": block.get("capability_status"),
            "capability_mask": copy.deepcopy(block.get("capability_mask")),
        }
        if block.get("selector_check") is not None:
            item["selector_check"] = copy.deepcopy(block["selector_check"])
        if name in SELECTED_PCU_BLOCKS:
            item["attribution_status"] = (
                "withheld" if attribution_withheld else "verified")
            if attribution_withheld:
                item["attribution_withheld"] = True
                item["withheld_reason"] = attribution_reason
                item["withheld_raw_words"] = withheld_raw_words
        if block.get("withheld_raw_words") is not None:
            item["withheld_raw_words"] = (
                list(block.get("withheld_raw_words"))
                if isinstance(block.get("withheld_raw_words"), (list, tuple))
                else block.get("withheld_raw_words"))
        last_success = block.get("last_success")
        if isinstance(last_success, Mapping):
            last_success_public = dict(last_success)
            last_success_public["fresh"] = False
            last_success_public["stale"] = bool(
                not current_communication_fresh or
                requested_outcome != "success" or
                bool(block_errors) or attribution_withheld or
                last_success.get("stale") is True)
            last_success_public["historical"] = bool(
                not current_communication_fresh or
                requested_outcome != "success" or
                bool(block_errors) or attribution_withheld)
            item["last_success"] = last_success_public
        blocks.append(item)
        block_bytes[name] = item
        if name == "ac" and raw_original is not None and len(raw_original) >= 4:
            ac_mask_words = raw_original[:4]
        if name == "load_mask" and raw_original is not None and \
                len(raw_original) >= 4:
            load_mask_words = raw_original[:4]
        if (catalogue is None or not current_communication_fresh or
                attribution_withheld or block_errors or
                raw_original is None):
            item["fresh"] = False
            item["stale"] = True
            continue
        expected_word_count = block.get("count")
        if isinstance(expected_word_count, int) and \
                not isinstance(expected_word_count, bool) and \
                expected_word_count >= 0 and \
                len(raw_original) != expected_word_count:
            item["decode_outcome"] = "decode_error"
            item["decode_error"] = (
                f"raw_word_count_mismatch:{len(raw_original)}"
                f"!={expected_word_count}")
            item["fresh"] = False
            item["stale"] = True
            continue
        try:
            decoded = decode_block(
                catalogue, int(block.get("address") or 0), raw_original,
                scale_overrides=bms_scales)
        except Exception as exc:
            item["decode_outcome"] = "decode_error"
            item["decode_error"] = f"{type(exc).__name__}: {exc}"
            item["fresh"] = False
            item["stale"] = True
            continue
        item["decode_outcome"] = "success"
        item["decode_error"] = None
        item["fresh"] = bool(current_communication_fresh)
        item["stale"] = not item["fresh"]
        for measurement in decoded:
            definition = definitions.get(measurement.measurement_id)
            address = measurement.raw_address
            if AC_MASK_ADDRESS <= address < AC_MASK_ADDRESS + 64:
                capability = _mask_status(ac_mask_words, AC_MASK_ADDRESS, address)
            elif LOAD_MASK_ADDRESS <= address < LOAD_MASK_ADDRESS + LOAD_MASK_SPAN:
                capability = _mask_status(load_mask_words, LOAD_MASK_ADDRESS, address)
            else:
                capability = "not_applicable"
            unit, unit_status = _projected_unit(
                measurement.measurement_id, measurement.unit)
            measurement_entry = {
                "measurement_id": block_id * 1000 + len(measurements) + 1,
                "device_id": device.id,
                "cycle_id": cycle_id,
                "block_id": block_id,
                "name": measurement.measurement_id,
                "raw_address": measurement.raw_address,
                "raw_words": list(measurement.raw_words),
                "value": measurement.value,
                "unit": unit,
                "decoder_version": measurement.decoder_version,
                "semantic_status": measurement.semantic_status,
                "validation_status": measurement.semantic_status,
                "sign_status": (definition.sign_status if definition is not None
                                else "unvalidated"),
                "catalogue_id": assigned_catalogue_id,
                "catalogue_version": assigned_catalogue_version,
                "snapshot_catalogue_id": snapshot_catalogue_id,
                "snapshot_catalogue_version": snapshot_catalogue_version,
                "config_digest": item["config_digest"],
                "gateway_session_id": item["gateway_session_id"],
                "provenance": (block_prov_copy if block_prov_copy else
                               snapshot_provenance),
                "raw_block_reference": dict(item["raw_block_reference"]),
                "request_started_at": block.get("request_started_at"),
                "response_received_at": block.get("response_received_at"),
                "observed_at": block.get("response_received_at"),
                "communication_latency_ms": block.get("latency_ms"),
                "communication_outcome": block.get("outcome"),
                "decode_outcome": "success",
                "storage_outcome": "not_persisted",
                "catalogue_compatibility_status": compatibility,
                "capability_status": capability,
                "snapshot_sequence": sequence,
                "fresh": item["fresh"],
                "stale": item["stale"],
                "measurement_age_s": computed_age,
                "age_s": computed_age,
                "source": "omarchy_snapshot",
            }
            if unit_status is not None:
                measurement_entry["unit_status"] = unit_status
                measurement_entry["original_unit"] = measurement.unit
            if measurement.measurement_id in BMS_REALTIME_SCALING_FIELDS:
                scaling = bms_field_metadata(
                    measurement.measurement_id,
                    getattr(device, "firmware", None),
                    getattr(device, "protocol_version", None))
                if scaling:
                    measurement_entry.update(scaling)
                    raw_unscaled = bms_raw_integer(
                        measurement.measurement_id, raw_original)
                    if raw_unscaled is not None:
                        measurement_entry["raw_integer"] = raw_unscaled
                if measurement.measurement_id == "bms_realtime_capacity":
                    measurement_entry["unit_status"] = "unresolved"
                measurement_entry["display_unit"] = "raw"
            measurements.append(measurement_entry)
    projection_errors: list[str] = []
    auto_candidates: dict[str, dict[str, Any]] = {}
    if not validation_errors:
        try:
            auto_candidates = _automatic_pcu_candidates(snapshot)
        except Exception as exc:
            projection_errors.append(
                f"automatic_pcu_projection_failed:{type(exc).__name__}: {exc}")
    automatic_measurements: list[dict[str, Any]] = []
    if not validation_errors:
        for key in ("1", "2"):
            candidate = auto_candidates.get(key)
            if not candidate:
                continue
            try:
                module_summary = {
                    **candidate,
                    "selector": int(key),
                    "module_key": int(key),
                }
                _project_pcu_module_values(
                    automatic_measurements, start_id=8_500_000,
                    device=device, catalogue=catalogue, cycle_id=cycle_id,
                    sequence=sequence, compatibility=compatibility,
                    reference_time=reference, module_key=key,
                    module=module_summary,
                    blocks=candidate.get("blocks") or {},
                    values=candidate.get("values") or {},
                    source=str(candidate.get("source") or "omarchy_pcu_dual"),
                    capture_mode="automatic_sequential",
                    fresh=bool(candidate.get("fresh")),
                    freshness=str(candidate.get("freshness") or "last_verified"),
                    captured_at=candidate.get("captured_at"))
            except Exception as exc:
                projection_errors.append(
                    f"automatic_pcu_module_{key}_projection_failed:"
                    f"{type(exc).__name__}: {exc}")
    measurements.extend(automatic_measurements)
    pcu_dual_summary = None
    try:
        pcu_dual_summary = _pcu_dual_summary(
            snapshot, auto_candidates, reference)
    except Exception as exc:
        projection_errors.append(
            f"automatic_pcu_summary_failed:{type(exc).__name__}: {exc}")
    pcu_result = (snapshot.get("pcu_investigation_last_verified") or
                  snapshot.get("pcu_investigation"))
    pcu_summary = None
    if isinstance(pcu_result, Mapping):
        try:
            pcu_summary = _pcu_investigation_summary(pcu_result)
        except Exception as exc:
            projection_errors.append(
                f"historical_pcu_summary_failed:{type(exc).__name__}: {exc}")
        if not validation_errors:
            try:
                missing = {key for key in ("1", "2")
                           if key not in auto_candidates}
                if missing:
                    measurements.extend(_pcu_investigation_measurements(
                        pcu_result, device, catalogue, cycle_id=cycle_id,
                        sequence=sequence, compatibility=compatibility,
                        reference_time=reference, prefix="pcu_module",
                        include_modules=missing, start_id=9_000_000))
                # Always preserve the original historical capture separately.
                measurements.extend(_pcu_investigation_measurements(
                    pcu_result, device, catalogue, cycle_id=cycle_id,
                    sequence=sequence, compatibility=compatibility,
                    reference_time=reference, prefix="pcu_history_module",
                    start_id=9_200_000))
            except Exception as exc:
                projection_errors.append(
                    f"historical_pcu_projection_failed:"
                    f"{type(exc).__name__}: {exc}")
    for measurement in measurements:
        measurement.setdefault("snapshot_catalogue_id", snapshot_catalogue_id)
        measurement.setdefault("snapshot_catalogue_version",
                               snapshot_catalogue_version)
        measurement.setdefault("config_digest", snapshot_config_digest)
        measurement.setdefault("gateway_session_id", snapshot_gateway_session)
        measurement.setdefault("provenance", snapshot_provenance)
        measurement.setdefault("raw_block_reference", {
            "snapshot_sequence": sequence,
            "block_id": measurement.get("block_id"),
            "cycle_id": cycle_id,
            "source": "omarchy_snapshot",
        })
        channel = str(measurement.get("name") or "")
        original_unit = measurement.get("unit")
        unit, unit_status = _projected_unit(channel, original_unit)
        if unit_status is not None:
            measurement["unit"] = unit
            measurement["unit_status"] = unit_status
            measurement["original_unit"] = original_unit
            measurement["display_unit"] = "raw"
    try:
        calculated = derived(measurements, reference_time=reference)
    except Exception:
        calculated = {}
    refusal = _classify_snapshot_device_refusal(snapshot)
    communication_outcome = snapshot.get("communication_outcome")
    structural_freshness = (
        "fresh_with_limitations" if refusal["is_device_refused_only"] else
        "fresh" if communication_outcome == "success" else "stale")
    cycle = {
        "cycle_id": cycle_id,
        "device_id": device.id,
        "started_at": started,
        "completed_at": completed,
        "catalogue_id": assigned_catalogue_id,
        "catalogue_version": assigned_catalogue_version,
        "snapshot_catalogue_id": snapshot_catalogue_id,
        "snapshot_catalogue_version": snapshot_catalogue_version,
        "config_digest": snapshot_config_digest,
        "gateway_session_id": snapshot_gateway_session,
        "decoder_version": DECODER_VERSION,
        "overrun": bool(snapshot.get("overrun")),
        "communication_outcome": communication_outcome,
        "cycle_outcome": snapshot.get("cycle_outcome"),
        "freshness_state": structural_freshness,
        "limitations": list(refusal["limitations"]),
        "limitation_labels": list(refusal["limitation_labels"]),
        "degraded_blocks": list(refusal["degraded_blocks"]),
        "catalogue_compatibility_status": compatibility,
    }
    snapshot_projection = {
        "sequence": sequence,
        "generated_at": snapshot.get("generated_at"),
        "cycle_started_at": snapshot.get("cycle_started_at"),
        "cycle_completed_at": snapshot.get("cycle_completed_at"),
        "source": "omarchy_ram_snapshot",
        "read_only": True,
        "physical_write_capability": False,
        "persistence": "ram_only",
        "device_id": snapshot.get("device_id"),
        "owner_id": snapshot.get("owner_id"),
        "catalogue_id": snapshot_catalogue_id,
        "catalogue_version": snapshot_catalogue_version,
        "config_digest": snapshot_config_digest,
        "gateway": copy.deepcopy(gateway),
        "gateway_session_id": snapshot_gateway_session,
        "provenance": dict(snapshot_provenance),
        "catalogue_identity_valid": not validation_errors,
        "decode_withheld": bool(validation_errors),
        "validation_errors": list(validation_errors),
        "freshness_state": structural_freshness,
        "limitations": list(refusal["limitations"]),
        "limitation_labels": list(refusal["limitation_labels"]),
        "degraded_blocks": list(refusal["degraded_blocks"]),
    }
    result = {
        "device_id": device.id,
        "cycle": cycle,
        "measurements": measurements,
        "blocks": blocks,
        "derived": calculated,
        "snapshot": snapshot_projection,
        "freshness_state": structural_freshness,
        "fresh_with_limitations": bool(refusal["is_device_refused_only"]),
        "degraded": bool(refusal["is_device_refused_only"]),
        "limitations": list(refusal["limitations"]),
        "limitation_labels": list(refusal["limitation_labels"]),
        "limitation_label": refusal["limitation_label"],
        "degraded_blocks": list(refusal["degraded_blocks"]),
        "provenance": dict(snapshot_provenance),
        "projection_validation": {
            "assigned_catalogue_id": assigned_catalogue_id,
            "assigned_catalogue_version": assigned_catalogue_version,
            "snapshot_catalogue_id": snapshot_catalogue_id,
            "snapshot_catalogue_version": snapshot_catalogue_version,
            "catalogue_identity_valid": not validation_errors,
            "decode_withheld": bool(validation_errors),
            "errors": list(validation_errors),
        },
        "blocks_by_name": block_bytes,
    }
    if pcu_summary is not None:
        result["pcu_investigation"] = pcu_summary
    if pcu_dual_summary is not None:
        result["pcu_dual"] = pcu_dual_summary
    if projection_errors:
        result["pcu_projection_errors"] = projection_errors
    return result



def _diagnostic_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


_IGNORED_STALE_BLOCK_OUTCOMES = frozenset({
    "capability_unknown", "unsupported_by_mask", "mask_not_acquired",
    "not_acquired", "attribution_withheld",
})
_TRANSIENT_FAILURE_CATEGORIES = frozenset({
    "timeout", "gateway_timeout", "network_timeout", "connection_error",
    "connection_lost", "gateway_unavailable", "gateway_busy",
    "device_unavailable", "protocol_error", "invalid_response",
    "modbus_exception", "snapshot_unavailable", "snapshot_timeout",
    "snapshot_stale", "snapshot_block_failed", "snapshot_invalid_response",
    "crc_error", "decode_error", "storage_error",
})


def _device_refused_limitation_label(limitation: str,
                                     block_name: str | None = None) -> str:
    """Stable human-readable limitation label for a refused device block."""
    text = str(limitation or "")
    block = str(block_name or text.split("_device_refused", 1)[0] or "block")
    code = None
    marker = "_device_refused_0x"
    if marker in text:
        suffix = text.split(marker, 1)[1].split("_", 1)[0]
        if suffix:
            code = f"0x{suffix.lower()}"
    code_text = f", Modbus exception {code}" if code else ""
    if block == "bms_system_mask" or "bms_system_mask" in text:
        return (f"BMS interface refused by inverter — telemetry degraded "
                f"({block}{code_text})")
    display = block.replace("_", " ")
    return (f"{display} refused by inverter — telemetry degraded "
            f"({block}{code_text})")


def _device_refused_limitation_for_block(name: str,
                                         block: Mapping[str, Any]) -> str:
    raw = block.get("limitation")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    error_text = str(block.get("error") or "")
    for part in error_text.replace(":", " ").split():
        token = part.strip(".,;()")
        if "_device_refused" in token:
            return token
    code = block.get("modbus_exception_code")
    if isinstance(code, int) and not isinstance(code, bool):
        return f"{name}_device_refused_0x{code:02x}"
    return f"{name}_device_refused"


def _classify_snapshot_device_refusal(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Classify whether a snapshot is degraded ONLY by device-refused blocks.

    Communication failures, timeouts, malformed responses and any other
    non-ignored block failure disqualify the snapshot from fresh-with-limitation
    freshness.  Capability blocks intentionally withheld because a mask was
    refused (capability_unknown, attribution_withheld, not_acquired) do not
    count as separate communication failures.
    """
    block_map = snapshot.get("blocks")
    block_map = block_map if isinstance(block_map, Mapping) else {}
    refused_blocks: list[str] = []
    block_limitations: dict[str, str] = {}
    failure_blocks: list[str] = []
    transient_failures: list[str] = []
    for raw_name, raw_block in block_map.items():
        if not isinstance(raw_block, Mapping):
            continue
        name = str(raw_name)
        outcome = raw_block.get("outcome")
        category = raw_block.get("error_category")
        is_refused = bool(
            outcome == "device_refused" or
            (outcome != "success" and category == "device_refused"))
        if is_refused:
            refused_blocks.append(name)
            block_limitations[name] = _device_refused_limitation_for_block(
                name, raw_block)
            continue
        if outcome == "success":
            continue
        if outcome in ("communication_error", "connection_error") or \
                category in _TRANSIENT_FAILURE_CATEGORIES:
            failure_blocks.append(name)
            transient_failures.append(name)
            continue
        if outcome in _IGNORED_STALE_BLOCK_OUTCOMES:
            continue
        failure_blocks.append(name)
    raw_degraded_blocks = snapshot.get("degraded_blocks")
    degraded_blocks: list[str] = []
    if isinstance(raw_degraded_blocks, (list, tuple)):
        degraded_blocks = sorted({str(item) for item in raw_degraded_blocks
                                  if str(item).strip()})
    if not degraded_blocks:
        degraded_blocks = sorted(set(refused_blocks))
    raw_limitations = snapshot.get("limitations")
    limitations: list[str] = []
    if isinstance(raw_limitations, (list, tuple)):
        limitations = sorted({str(item) for item in raw_limitations
                              if str(item).strip()})
    if not limitations:
        limitations = sorted(set(block_limitations.values()))
    if not degraded_blocks and limitations:
        degraded_blocks = sorted({
            limitation.split("_device_refused", 1)[0]
            for limitation in limitations
            if "_device_refused" in limitation and
            limitation.split("_device_refused", 1)[0]
        })
    for name in degraded_blocks:
        if name in block_limitations and block_limitations[name] not in limitations:
            limitations.append(block_limitations[name])
    limitations = sorted(set(limitations))
    limitation_labels: list[str] = []
    for limitation in limitations:
        block_name = next((name for name in degraded_blocks
                           if block_limitations.get(name) == limitation), None)
        if block_name is None:
            block_name = next((name for name, value in block_limitations.items()
                               if value == limitation), None)
        if block_name is None:
            block_name = limitation.split("_device_refused", 1)[0] or None
        label = _device_refused_limitation_label(limitation, block_name)
        if label not in limitation_labels:
            limitation_labels.append(label)
    has_refusal_metadata = bool(refused_blocks or degraded_blocks)
    only_refused_limitations = bool(limitations) and all(
        "_device_refused" in limitation for limitation in limitations)
    communication_outcome = snapshot.get("communication_outcome")
    cycle_outcome = snapshot.get("cycle_outcome")
    is_device_refused_only = bool(
        has_refusal_metadata and only_refused_limitations and
        not failure_blocks and not transient_failures and
        communication_outcome == "degraded" and
        cycle_outcome in (None, "degraded"))
    return {
        "is_device_refused_only": is_device_refused_only,
        "limitations": limitations,
        "limitation_labels": limitation_labels,
        "limitation_label": limitation_labels[0] if limitation_labels else None,
        "degraded_blocks": degraded_blocks,
        "failure_blocks": failure_blocks,
        "transient_failures": transient_failures,
    }


def snapshot_to_diagnostics(snapshot: Mapping[str, Any], device,
                            catalogue=None, *, max_age_seconds: float = 10.0,
                            now: datetime | None = None,
                            freshness_context: Mapping[str, Any] | None = None
                            ) -> dict[str, Any]:
    """Project diagnostics/freshness from the authoritative Omarchy RAM snapshot.

    Live ARI freshness must not depend on legacy SQLite cycles/blocks, which
    intentionally stop receiving continuous rows after the RAM-first migration.
    Snapshot age, cycle outcome and block outcomes remain authoritative, so a
    genuinely old or failed snapshot is still reported stale.  A degraded
    snapshot whose only failed blocks are explicit device-refused blocks is
    fresh with limitations: its freshness timestamp advances and the limitation
    is surfaced instead of emitting stale telemetry.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    sequence = int(snapshot.get("sequence") or 0)
    generated_text = snapshot.get("generated_at")
    started = snapshot.get("cycle_started_at") or generated_text
    completed = snapshot.get("cycle_completed_at") or generated_text
    generated = _diagnostic_ts(generated_text or completed or started)
    cycle_id = f"omarchy:{device.id}:{sequence}"
    refusal = _classify_snapshot_device_refusal(snapshot)
    blocks_out = []
    success_times = []
    failures = []
    latencies = []
    success_count = 0
    failed_count = 0
    timeout_count = 0
    crc_count = 0
    device_refused_count = 0
    block_map = snapshot.get("blocks") or {}
    for name, block in block_map.items():
        if not isinstance(block, Mapping):
            continue
        outcome = block.get("outcome")
        error = block.get("error")
        error_text = str(error or "").lower()
        request_at = block.get("request_started_at")
        response_at = block.get("response_received_at")
        latency = block.get("latency_ms")
        is_device_refused = bool(
            outcome == "device_refused" or
            (outcome != "success" and
             block.get("error_category") == "device_refused"))
        if isinstance(latency, (int, float)) and not isinstance(latency, bool):
            latencies.append(float(latency))
        if outcome == "success":
            success_count += 1
            timestamp = _diagnostic_ts(response_at)
            if timestamp is not None:
                success_times.append(timestamp)
        elif is_device_refused:
            device_refused_count += 1
        elif outcome in ("communication_error", "connection_error"):
            failed_count += 1
            if "timeout" in error_text:
                timeout_count += 1
            if any(term in error_text for term in (
                    "crc", "protocol", "malformed", "invalid response")):
                crc_count += 1
            failures.append({
                "request_started_at": request_at,
                "outcome": outcome,
                "error": error,
                "_sort": (_diagnostic_ts(request_at) or datetime.min.replace(
                    tzinfo=timezone.utc), response_at or ""),
            })
        blocks_out.append({
            "name": name,
            "outcome": outcome,
            "latency_ms": latency,
            "decode_outcome": "success" if outcome == "success" else "not_run",
            "storage_outcome": "not_persisted",
            "error": error,
            "error_category": block.get("error_category"),
            "request_started_at": request_at,
            "response_received_at": response_at,
            "fresh": bool(block.get("fresh")),
            "device_refused": is_device_refused,
            "limitation": (
                _device_refused_limitation_for_block(str(name), block)
                if is_device_refused else None),
        })
    last_success_at = (max(success_times).isoformat()
                       if success_times else None)
    last_failure = None
    if failures:
        failures.sort(key=lambda item: item["_sort"])
        last_failure = {key: value for key, value in failures[-1].items()
                        if key != "_sort"}
    age = max(0.0, (now - generated).total_seconds()) if generated else None
    communication_outcome = snapshot.get("communication_outcome")
    cycle_outcome = snapshot.get("cycle_outcome")
    age_ok = bool(
        generated is not None and age is not None and
        age <= max_age_seconds)
    context = freshness_context if isinstance(freshness_context, Mapping) else {}
    consecutive_failures = context.get("consecutive_failures")
    if consecutive_failures is None:
        snapshot_consecutive = snapshot.get("consecutive_failures")
        if isinstance(snapshot_consecutive, int) and \
                not isinstance(snapshot_consecutive, bool):
            consecutive_failures = snapshot_consecutive
    sequence_advanced = context.get("sequence_advanced")
    context_sequence = context.get("snapshot_sequence")
    context_ok = bool(
        (consecutive_failures is None or consecutive_failures == 0) and
        sequence_advanced is not False and
        (context_sequence is None or
         (isinstance(context_sequence, int) and
          not isinstance(context_sequence, bool) and
          context_sequence == sequence)))
    normal_fresh = bool(
        age_ok and communication_outcome == "success" and
        success_count > 0 and not refusal["is_device_refused_only"])
    fresh_with_limitations = bool(
        age_ok and communication_outcome == "degraded" and
        cycle_outcome in (None, "degraded") and
        success_count > 0 and failed_count == 0 and not failures and
        refusal["is_device_refused_only"] and context_ok)
    fresh = bool(normal_fresh or fresh_with_limitations)
    if fresh_with_limitations:
        freshness_dt = generated or _diagnostic_ts(completed or started)
        candidates = list(success_times)
        if freshness_dt is not None:
            candidates.append(freshness_dt)
        last_success_at = max(candidates).isoformat() if candidates else None
    freshness_state = (
        "fresh_with_limitations" if fresh_with_limitations else
        "fresh" if fresh else "stale")
    compatibility = (catalogue.compatibility(device.model, device.firmware)[1]
                     if catalogue is not None else "unverified")
    duration = None
    started_at = _diagnostic_ts(started)
    completed_at = _diagnostic_ts(completed)
    if started_at is not None and completed_at is not None:
        duration = (completed_at - started_at).total_seconds()
    latest_cycle = None
    if started is not None:
        latest_cycle = {
            "cycle_id": cycle_id,
            "device_id": device.id,
            "started_at": started,
            "completed_at": completed,
            "catalogue_id": getattr(catalogue, "id", None),
            "catalogue_version": getattr(catalogue, "version", None),
            "decoder_version": "ari-sofar-decoder/0.1.1",
            "overrun": bool(snapshot.get("overrun")),
            "communication_outcome": communication_outcome,
            "cycle_outcome": cycle_outcome,
            "freshness_state": freshness_state,
            "catalogue_compatibility_status": compatibility,
        }
    return {
        "device_id": device.id,
        "has_history": bool(sequence or block_map),
        "latest_cycle": latest_cycle,
        "last_success_at": last_success_at,
        "last_communication_failure": last_failure,
        "age_seconds": round(age, 3) if age is not None else None,
        "fresh": fresh,
        "freshness_state": freshness_state,
        "fresh_with_limitations": bool(fresh_with_limitations),
        "degraded": bool(fresh_with_limitations),
        "limitations": list(refusal["limitations"]),
        "limitation_labels": list(refusal["limitation_labels"]),
        "limitation_label": refusal["limitation_label"],
        "degraded_blocks": list(refusal["degraded_blocks"]),
        "previous_cycle_started_at": None,
        "actual_cycle_interval_seconds": None,
        "cycle_duration_seconds": duration,
        "recent_window_blocks": len(blocks_out),
        "recent_successful_requests": success_count,
        "recent_failed_requests": failed_count,
        "recent_device_refused_requests": device_refused_count,
        "recent_decoder_failures": 0,
        "recent_storage_failures": 0,
        "recent_timeout_failures": timeout_count,
        "recent_crc_protocol_failures": crc_count,
        "recent_min_latency_ms": min(latencies) if latencies else None,
        "recent_max_latency_ms": max(latencies) if latencies else None,
        "freshness_source": "omarchy_ram_snapshot",
        "snapshot_sequence": sequence,
        "snapshot_generated_at": generated_text,
        "consecutive_failures": (
            int(consecutive_failures)
            if isinstance(consecutive_failures, int) and
            not isinstance(consecutive_failures, bool) else 0),
        "blocks": blocks_out,
    }


def snapshot_diagnostics_unavailable(device, error: Exception, *,
                                     now: datetime | None = None
                                     ) -> dict[str, Any]:
    """Explicit stale/unavailable diagnostics when the snapshot endpoint fails."""
    now = now or datetime.now(timezone.utc)
    return {
        "device_id": device.id,
        "has_history": False,
        "latest_cycle": None,
        "last_success_at": None,
        "last_communication_failure": {
            "request_started_at": now.astimezone(timezone.utc).isoformat(),
            "outcome": "communication_error",
            "error": str(error),
        },
        "age_seconds": None,
        "fresh": False,
        "freshness_state": "stale",
        "fresh_with_limitations": False,
        "degraded": False,
        "limitations": [],
        "limitation_labels": [],
        "limitation_label": None,
        "degraded_blocks": [],
        "previous_cycle_started_at": None,
        "actual_cycle_interval_seconds": None,
        "cycle_duration_seconds": None,
        "recent_window_blocks": 0,
        "recent_successful_requests": 0,
        "recent_failed_requests": 1,
        "recent_device_refused_requests": 0,
        "recent_decoder_failures": 0,
        "recent_storage_failures": 0,
        "recent_timeout_failures": 0,
        "recent_crc_protocol_failures": 0,
        "recent_min_latency_ms": None,
        "recent_max_latency_ms": None,
        "freshness_source": "omarchy_ram_snapshot",
        "snapshot_error": str(error),
        "blocks": [],
    }
