"""Bounded Viewer-side cache and orchestration for raw-block reconstruction."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import threading
from typing import Any, Awaitable, Callable, Mapping

from ari_sofar.local_acquisition.client import SnapshotClientError
from ari_sofar.reconstruction import (
    channel_needs_operating_state, channel_source_block,
    reconstruct_series,
)

RAW_CACHE_MAX_ENTRIES = 8
# Covers a complete 60-minute 1 Hz raw block (3,600 observations plus boundary
# and safety margin) while remaining bounded; a 15-minute subset still fits.
RAW_CACHE_MAX_OBSERVATIONS = 4096
RAW_FETCH_PAGE_LIMIT = 5000
RAW_FETCH_MAX_PAGES = 40


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ValueError("timestamp required")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _obs_time(value: Mapping[str, Any]) -> str:
    return str(value.get("recorded_at") or value.get("response_received_at") or
               value.get("request_started_at") or "")


def _obs_id(value: Mapping[str, Any]) -> int:
    raw_id = value.get("raw_block_id")
    return raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else 0


class BoundedRawObservationCache:
    """Small per-device/block LRU of retained raw observations.

    Entries are bounded in count and observations; only references to the
    decoded JSON observations are retained, never derived/series results or
    acquisition-host duplicates.  The cache is an optimization only: any
    missing/cursor-uncertain span is refetched from the authenticated owner.
    """

    def __init__(self, *, max_entries: int = RAW_CACHE_MAX_ENTRIES,
                 max_observations: int = RAW_CACHE_MAX_OBSERVATIONS):
        self.max_entries = max(1, int(max_entries))
        self.max_observations = max(1, int(max_observations))
        self._lock = threading.RLock()
        self._entries: OrderedDict[Any, dict[str, Any]] = OrderedDict()

    def clear(self) -> int:
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            return count

    def close_device(self, device_id: str) -> int:
        with self._lock:
            keys = [key for key in self._entries if key and key[0] == device_id]
            for key in keys:
                self._entries.pop(key, None)
            return len(keys)

    def snapshot(self, key: Any) -> dict[str, Any] | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            observations = list(entry["observations"].values())
            return {
                "session": entry.get("session"),
                "observations": observations,
                "oldest_raw_id": entry.get("oldest_raw_id"),
                "newest_raw_id": entry.get("newest_raw_id"),
                "covered_start": entry.get("covered_start"),
                "covered_end": entry.get("covered_end"),
                "oldest_available_at": entry.get("oldest_available_at"),
                "newest_available_at": entry.get("newest_available_at"),
                "catalogue_id": entry.get("catalogue_id"),
                "catalogue_version": entry.get("catalogue_version"),
                "raw_history_seconds": entry.get("raw_history_seconds"),
            }

    def store(self, key: Any, session: str | None,
              observations: list[Mapping[str, Any]],
              metadata: Mapping[str, Any] | None = None) -> None:
        by_id: dict[int, Mapping[str, Any]] = {}
        for observation in observations:
            raw_id = _obs_id(observation)
            if raw_id > 0:
                by_id[raw_id] = observation
        ordered = sorted(by_id.items(),
                         key=lambda item: (_obs_time(item[1]), item[0]))
        was_trimmed = len(ordered) > self.max_observations
        if was_trimmed:
            ordered = ordered[-self.max_observations:]
        trimmed = OrderedDict(ordered)
        entry_meta = dict(metadata or {})
        if was_trimmed and ordered:
            oldest_kept_time = _obs_time(ordered[0][1])
            previous_start = entry_meta.get("covered_start")
            # Never invent a coverage start when the entry had no proven
            # coverage; only trim the start of an already-covered window.
            if previous_start is not None and oldest_kept_time > previous_start:
                entry_meta["covered_start"] = oldest_kept_time
        with self._lock:
            self._entries[key] = {
                "session": session,
                "observations": trimmed,
                "oldest_raw_id": ordered[0][0] if ordered else None,
                "newest_raw_id": ordered[-1][0] if ordered else None,
                **entry_meta,
            }
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "max_entries": self.max_entries,
                "max_observations": self.max_observations,
                "observations": [len(entry["observations"])
                                 for entry in self._entries.values()],
            }


_RAW_OBSERVATION_CACHE = BoundedRawObservationCache()
# Per-key asyncio locks coalesce simultaneous initial raw requests for the
# same device/block (for example the four AC/PV History series).  Locks are
# rebound when a new event loop is used (test/client isolation) and cleared
# with the raw observation cache.
_RAW_FETCH_LOCKS: dict[Any, tuple[Any, asyncio.Lock]] = {}
_RAW_FETCH_LOCKS_GUARD = threading.Lock()


def _raw_fetch_lock(key: Any) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _RAW_FETCH_LOCKS_GUARD:
        entry = _RAW_FETCH_LOCKS.get(key)
        if entry is None or entry[0] is not loop:
            lock = asyncio.Lock()
            _RAW_FETCH_LOCKS[key] = (loop, lock)
        else:
            lock = entry[1]
    return lock


def _clear_raw_fetch_locks(device_id: str | None = None) -> None:
    with _RAW_FETCH_LOCKS_GUARD:
        if device_id is None:
            _RAW_FETCH_LOCKS.clear()
            return
        for key in [item for item in _RAW_FETCH_LOCKS
                    if item and str(item[0]) == device_id]:
            _RAW_FETCH_LOCKS.pop(key, None)


def raw_observation_cache() -> BoundedRawObservationCache:
    return _RAW_OBSERVATION_CACHE


def reset_raw_observation_cache() -> int:
    _clear_raw_fetch_locks()
    return _RAW_OBSERVATION_CACHE.clear()


def close_raw_observation_cache_for_devices(devices) -> int:
    count = 0
    for device in devices:
        device_id = str(getattr(device, "id", ""))
        count += _RAW_OBSERVATION_CACHE.close_device(device_id)
        _clear_raw_fetch_locks(device_id)
    return count


def _interface_cache_key(device, interface) -> tuple[Any, ...]:
    return (
        str(getattr(device, "id", "")),
        str(getattr(interface, "id", "") or ""),
        str(getattr(interface, "address", "") or ""),
        getattr(interface, "port", None),
        str(getattr(interface, "token_file", "") or ""),
    )


async def _fetch_raw_pages(
        device, interface, block_name: str, start_iso: str, end_iso: str, *,
        after: int | None, fetch_page: Callable[..., Awaitable[dict[str, Any]]],
        page_limit: int | None = None,
        max_pages: int | None = None,
        ) -> tuple[list[dict[str, Any]], str | None, dict[str, Any]]:
    page_limit = RAW_FETCH_PAGE_LIMIT if page_limit is None else page_limit
    max_pages = RAW_FETCH_MAX_PAGES if max_pages is None else max_pages
    observations: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    cursor = after
    session: str | None = None
    meta: dict[str, Any] = {}
    pages = 0
    while True:
        page = await fetch_page(
            device, interface, start=start_iso, end=end_iso,
            blocks=[block_name], limit=page_limit, after=cursor)
        pages += 1
        page_session = page.get("history_session")
        if session is None:
            session = page_session
        elif page_session and session and page_session != session:
            raise SnapshotClientError(
                "raw history session changed during pagination",
                category="snapshot_history_changed")
        if page.get("retention") and not meta.get("retention"):
            meta["retention"] = dict(page.get("retention") or {})
        meta["window"] = dict(page.get("window") or {})
        meta["retention_doc"] = page.get("retention")
        meta["raw_history_seconds"] = page.get("raw_history_seconds")
        meta["catalogue_id"] = page.get("catalogue_id")
        meta["catalogue_version"] = page.get("catalogue_version")
        for observation in page.get("observations") or []:
            if not isinstance(observation, Mapping):
                continue
            raw_id = _obs_id(observation)
            if raw_id <= 0 or raw_id in seen_ids:
                continue
            seen_ids.add(raw_id)
            observations.append(dict(observation))
        if not page.get("has_more"):
            break
        next_after = page.get("next_after")
        if (not isinstance(next_after, int) or isinstance(next_after, bool)
                or next_after <= 0 or next_after == cursor):
            raise SnapshotClientError(
                "raw history pagination cursor missing or repeated",
                category="snapshot_invalid_response")
        if pages >= max_pages:
            raise SnapshotClientError(
                "raw history pagination exceeded bounded page count",
                category="snapshot_unavailable")
        cursor = next_after
    return observations, session, meta


async def load_raw_block_observations(
        device, interface, block_name: str, start: Any, end: Any, *,
        fetch_page: Callable[..., Awaitable[dict[str, Any]]],
        after: int | None = None,
        ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load exact raw-block observations for one block/window incrementally.

    A cache hit/partial cache is used only when its session and cursor
    continuity are proven; otherwise the requested window (or missing tail) is
    fetched from the owner.  Simultaneous requests for the same block are
    serialized so the full retained window is downloaded once and the
    remaining callers reuse the cache.  Returned observations always cover the
    full requested window (or explicit owner-retention metadata).
    """
    key = (*_interface_cache_key(device, interface), block_name)
    async with _raw_fetch_lock(key):
        return await _load_raw_block_observations_locked(
            device, interface, block_name, start, end,
            fetch_page=fetch_page, after=after, key=key)


async def _load_raw_block_observations_locked(
        device, interface, block_name: str, start: Any, end: Any, *,
        fetch_page: Callable[..., Awaitable[dict[str, Any]]],
        after: int | None, key: tuple[Any, ...],
        ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    start_dt = _parse_ts(start)
    end_dt = _parse_ts(end)
    start_iso = start_dt.isoformat()
    end_iso = end_dt.isoformat()
    cache = raw_observation_cache()
    cached = cache.snapshot(key)
    cached_session = cached.get("session") if cached else None
    cached_observations = cached.get("observations") if cached else None
    cached_oldest_id = cached.get("oldest_raw_id") if cached else None
    cached_newest_id = cached.get("newest_raw_id") if cached else None
    covered_start = None
    covered_end = None
    if cached:
        try:
            covered_start = _parse_ts(cached.get("covered_start")) if cached.get(
                "covered_start") else None
        except (TypeError, ValueError):
            covered_start = None
        try:
            covered_end = _parse_ts(cached.get("covered_end")) if cached.get(
                "covered_end") else None
        except (TypeError, ValueError):
            covered_end = None
    # A cache entry can answer with zero owner I/O only when its recorded
    # coverage spans the whole requested window.
    if (cached is not None and cached_session is not None and
            covered_start is not None and covered_end is not None and
            start_dt >= covered_start and end_dt <= covered_end):
        selected = []
        for observation in cached_observations or []:
            if after is not None and _obs_id(observation) <= after:
                continue
            recorded = observation.get("recorded_at") or observation.get(
                "response_received_at")
            try:
                recorded_dt = _parse_ts(recorded)
            except (TypeError, ValueError):
                recorded_dt = start_dt
            if start_dt <= recorded_dt <= end_dt:
                selected.append(dict(observation))
        retention_truncated = bool(
            cached.get("oldest_available_at") is not None and
            start_dt < _parse_ts(cached["oldest_available_at"]) -
            timedelta(seconds=1))
        metadata = {
            "history_session": cached_session,
            "block_name": block_name,
            "resolution": "exact_raw_block_observation",
            "exact_samples": True,
            "reconstruction_source": "omarchy_retained_raw_blocks",
            "catalogue_id": cached.get("catalogue_id"),
            "catalogue_version": cached.get("catalogue_version"),
            "raw_history_seconds": cached.get("raw_history_seconds"),
            "oldest_available_at": cached.get("oldest_available_at"),
            "newest_available_at": cached.get("newest_available_at"),
            "retention_truncated": retention_truncated,
            "requested_start": start_iso,
            "requested_end": end_iso,
            "cache_hit": True,
            "cache_complete_window": not retention_truncated,
            "cache_entries": cache.stats()["entries"],
        }
        return selected, metadata
    cached_coverage_valid = bool(
        cached is not None and cached_session is not None and
        covered_start is not None and covered_end is not None)
    continuous_extension = False
    fetch_after: int | None = after
    if cached_coverage_valid and start_dt >= covered_start:
        if (isinstance(cached_newest_id, int) and
                not isinstance(cached_newest_id, bool)):
            if after is None:
                fetch_after = cached_newest_id
                continuous_extension = True
            elif (isinstance(cached_oldest_id, int) and
                  not isinstance(cached_oldest_id, bool) and
                  cached_oldest_id <= after <= cached_newest_id):
                fetch_after = cached_newest_id
                continuous_extension = True
            elif after > cached_newest_id:
                # Cursor beyond the cached tail leaves an unproven gap
                # between cached_newest_id and after: fetch the requested
                # tail but do not claim contiguous cache coverage.
                fetch_after = after
    fetched, fetched_session, meta = await _fetch_raw_pages(
        device, interface, block_name, start_iso, end_iso,
        after=fetch_after, fetch_page=fetch_page)
    if (cached is not None and cached_session and fetched_session and
            cached_session != fetched_session):
        cached = None
        cached_observations = None
        covered_start = None
        covered_end = None
        cached_coverage_valid = False
        continuous_extension = False
        cached_session = fetched_session
        if fetch_after is not None:
            fetched, fetched_session, meta = await _fetch_raw_pages(
                device, interface, block_name, start_iso, end_iso,
                after=after, fetch_page=fetch_page)
            fetch_after = after
    merged: dict[int, Mapping[str, Any]] = {}
    if cached_observations and (not cached_session or not fetched_session or
                                cached_session == fetched_session):
        for observation in cached_observations:
            raw_id = _obs_id(observation)
            if raw_id > 0:
                merged[raw_id] = observation
    for observation in fetched:
        raw_id = _obs_id(observation)
        if raw_id > 0:
            merged[raw_id] = observation
    selected: list[dict[str, Any]] = []
    candidate_items = (
        [(raw_id, observation) for raw_id, observation in merged.items()
         if raw_id > after] if after is not None else list(merged.items()))
    for raw_id, observation in sorted(
            candidate_items, key=lambda item: (_obs_time(item[1]), item[0])):
        recorded = observation.get("recorded_at") or observation.get(
            "response_received_at")
        try:
            recorded_dt = _parse_ts(recorded)
        except (TypeError, ValueError):
            recorded_dt = start_dt
        if recorded_dt < start_dt or recorded_dt > end_dt:
            continue
        selected.append(dict(observation))
    session = fetched_session or cached_session
    oldest_available = ((meta.get("retention") or {}).get(
        "oldest_available_at") or (meta.get("window") or {}).get(
        "oldest_available_at"))
    newest_available = ((meta.get("retention") or {}).get(
        "newest_available_at") or (meta.get("window") or {}).get(
        "newest_available_at"))
    if oldest_available is None and cached:
        oldest_available = cached.get("oldest_available_at")
    if newest_available is None and cached:
        newest_available = cached.get("newest_available_at")
    oldest_dt = None
    newest_dt = None
    try:
        oldest_dt = _parse_ts(oldest_available) if oldest_available else None
    except (TypeError, ValueError):
        pass
    try:
        newest_dt = _parse_ts(newest_available) if newest_available else None
    except (TypeError, ValueError):
        pass
    retention_truncated = bool(
        oldest_dt is not None and start_dt < oldest_dt - timedelta(seconds=1))
    # Determine continuous coverage represented by the merged cache.  Never
    # claim coverage beyond the newest observation the owner had actually
    # observed at fetch time: a live window ending "now" can still receive new
    # observations with timestamps inside the old requested end.
    effective_end = (min(end_dt, newest_dt)
                     if newest_dt is not None else None)
    full_window_fetch = (after is None and fetch_after is None)
    new_covered_start: datetime | None = None
    new_covered_end: datetime | None = None
    if full_window_fetch:
        new_covered_start = start_dt
        new_covered_end = effective_end
    elif (continuous_extension and cached_coverage_valid and
          cached is not None and covered_start is not None and
          covered_end is not None and start_dt >= covered_start):
        if start_dt <= covered_end + timedelta(seconds=1):
            new_covered_start = covered_start
            new_covered_end = (max(covered_end, effective_end)
                               if effective_end is not None else covered_end)
        else:
            # Fetching after the cached newest observation is continuous for
            # a window that starts after the cached coverage end, but the old
            # range and the new window must not be stitched across the gap.
            new_covered_start = start_dt
            new_covered_end = effective_end
    # Any other case (notably an after cursor beyond cached_newest_id) has an
    # unproven gap; leave coverage unset and require a full fetch next time.
    metadata = {
        "history_session": session,
        "block_name": block_name,
        "resolution": "exact_raw_block_observation",
        "exact_samples": True,
        "reconstruction_source": "omarchy_retained_raw_blocks",
        "catalogue_id": meta.get("catalogue_id"),
        "catalogue_version": meta.get("catalogue_version"),
        "raw_history_seconds": meta.get("raw_history_seconds"),
        "oldest_available_at": oldest_available,
        "newest_available_at": newest_available,
        "retention_truncated": retention_truncated,
        "requested_start": start_iso,
        "requested_end": end_iso,
        "cache_hit": bool(continuous_extension and cached is not None and
                          fetch_after is not None and not fetched),
        "cache_complete_window": bool(
            not retention_truncated and new_covered_start is not None and
            new_covered_end is not None and start_dt >= new_covered_start and
            end_dt <= new_covered_end),
        "cache_entries": cache.stats()["entries"],
    }
    cache.store(key, session, list(merged.values()), metadata={
        "oldest_available_at": oldest_available,
        "newest_available_at": newest_available,
        "catalogue_id": meta.get("catalogue_id") or (
            cached.get("catalogue_id") if cached else None),
        "catalogue_version": meta.get("catalogue_version") or (
            cached.get("catalogue_version") if cached else None),
        "raw_history_seconds": meta.get("raw_history_seconds") or (
            cached.get("raw_history_seconds") if cached else None),
        "covered_start": new_covered_start.isoformat()
        if new_covered_start is not None else None,
        "covered_end": new_covered_end.isoformat()
        if new_covered_end is not None else None,
    })
    return selected, metadata

async def reconstruct_channel_series(
        device, interface, channel: str, start: Any, end: Any, *,
        fetch_page: Callable[..., Awaitable[dict[str, Any]]],
        after: int | None = None,
        ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch retained raw blocks and reconstruct one channel on the Viewer."""
    block_name = channel_source_block(channel)
    observations, metadata = await load_raw_block_observations(
        device, interface, block_name, start, end,
        fetch_page=fetch_page, after=after)
    state_observations: list[dict[str, Any]] = []
    state_meta: dict[str, Any] = {}
    if channel_needs_operating_state(channel):
        start_dt = _parse_ts(start)
        end_dt = _parse_ts(end)
        state_start = max(start_dt - timedelta(seconds=60),
                          end_dt - timedelta(seconds=3660))
        state_observations, state_meta = await load_raw_block_observations(
            device, interface, "state", state_start, end,
            fetch_page=fetch_page, after=None)
    catalogue = metadata.get("catalogue_id"), metadata.get("catalogue_version")
    samples, reconstruction_meta = reconstruct_series(
        channel, observations, device_id=str(getattr(device, "id", "")),
        catalogue_id=catalogue[0], catalogue_version=catalogue[1],
        state_observations=state_observations,
        firmware=getattr(device, "firmware", None),
        protocol_version=getattr(device, "protocol_version", None))
    documentation = {
        **metadata,
        **reconstruction_meta,
        "history_session": metadata.get("history_session"),
        "catalogue_id": catalogue[0],
        "catalogue_version": catalogue[1],
        "state_observations": len(state_observations),
        "state_retention_truncated": bool(state_meta.get("retention_truncated")),
        "state_oldest_available_at": state_meta.get("oldest_available_at"),
    }
    return samples, documentation


def slice_series_page(samples: list[dict[str, Any]], *,
                      limit: int, before: int | None = None,
                      after: int | None = None,
                      cursor_key: str = "measurement_id") -> dict[str, Any]:
    """Newest-first/initial or incremental-tail page semantics.

    Samples are chronological.  Initial/before pages return the newest
    bounded page (chronological order); after returns the earliest bounded
    tail page so incremental catch-up cannot skip rows.
    """
    def sample_cursor(sample: Mapping[str, Any]) -> int:
        value = sample.get(cursor_key)
        if not isinstance(value, int) or isinstance(value, bool):
            value = sample.get("measurement_id")
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    ordered = sorted(samples, key=lambda item: (
        str(item.get("response_received_at") or item.get("recorded_at") or ""),
        sample_cursor(item)))
    filtered = ordered
    if before is not None:
        filtered = [sample for sample in ordered if sample_cursor(sample) < before]
        page = filtered[-limit:]
        has_more = len(filtered) > len(page)
        oldest_index = len(filtered) - len(page)
        has_older = oldest_index > 0
        return {
            "samples": page, "has_more": has_more,
            "oldest_id": sample_cursor(page[0]) if page else None,
            "newest_id": sample_cursor(page[-1]) if page else None,
            "next_after": None,
            "has_older": has_older,
        }
    if after is not None:
        filtered = [sample for sample in ordered if sample_cursor(sample) > after]
        page = filtered[:limit]
        has_more = len(filtered) > len(page)
        return {
            "samples": page, "has_more": has_more,
            "oldest_id": sample_cursor(page[0]) if page else None,
            "newest_id": sample_cursor(page[-1]) if page else None,
            "next_after": sample_cursor(page[-1]) if has_more and page else None,
            "has_older": False,
        }
    page = ordered[-limit:]
    has_more = len(ordered) > len(page)
    return {
        "samples": page, "has_more": has_more,
        "oldest_id": sample_cursor(page[0]) if page else None,
        "newest_id": sample_cursor(page[-1]) if page else None,
        "next_after": None,
        "has_older": has_more,
    }
