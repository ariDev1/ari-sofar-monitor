"""Read-only storage overview and bounded in-memory growth observations.

This module reports file/SQLite accounting, retention policies and bounded
observations across the measurement, EMS research, immutable control-audit and
System Log databases. It opens existing files read-only, never creates sidecars,
databases, archives or backups, and never persists observation history.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from typing import Any, Mapping

from ..storage_support import (
    ReadOnlySqliteUnavailable as _StorageReadOnlyInspectionUnavailable,
    open_sqlite_readonly as _shared_open_sqlite_readonly,
    sqlite_header_is_wal as _sqlite_header_is_wal,
)
from .storage_support import (
    DEFAULT_SYSTEM_LOG_MAX_SIZE_MB, control_audit_path as _audit_path,
    now_iso as _now_iso, storage_file_usage,
    validate_max_size_mb as _validate_max_size_mb,
    validate_retention_hours as _validate_retention_hours,
)


# ---- Read-only storage overview (bounded, no new persistence) ----

_MIN_PHYSICAL_GROWTH_OBSERVATION_S = 600.0
_MAX_STORAGE_OBSERVATION_SAMPLES = 16
_MIN_STORAGE_OBSERVATION_SPACING_S = 60.0
_MAX_STORAGE_OBSERVATION_TRACKS = 32
_storage_observation_lock = threading.Lock()
_storage_observations: OrderedDict[
    str, list[tuple[float, str, int, int]]
] = OrderedDict()


def _open_storage_sqlite_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing SQLite file read-only without creating sidecars.

    Delegates to the shared storage_support guard: a WAL header without a
    present ``-shm`` sidecar is refused before any SQLite connection is opened,
    so callers can report sizes from stat() and mark occupancy temporarily
    unavailable without filesystem side effects.
    """
    return _shared_open_sqlite_readonly(
        path, timeout=5, check_same_thread=False, busy_timeout_ms=2000,
        allow_clean_closed_immutable=False)


def _empty_storage_entry() -> dict[str, Any]:
    return {
        "exists": False,
        "main_bytes": 0,
        "wal_bytes": 0,
        "shm_bytes": 0,
        "total_bytes": 0,
        "allocated_main_bytes": 0,
        "filesystem_footprint_bytes": 0,
        "page_size": None,
        "page_count": 0,
        "freelist_count": 0,
        "allocated_pages_bytes": 0,
        "reusable_bytes": 0,
        "freelist_bytes": 0,
        "estimated_occupied_bytes": 0,
        "journal_mode": None,
        "auto_vacuum": None,
        "occupancy_status": "absent",
        "occupancy_reason": "database_file_absent",
    }


def _sqlite_storage_entry(path: Path | None) -> dict[str, Any]:
    """Return cheap file plus SQLite header/freelist accounting.

    Only page_count/page_size/freelist_count/auto_vacuum/journal_mode pragmas
    are used; dbstat is never scanned during Viewer operation.
    """
    if path is None:
        return _empty_storage_entry()
    usage = storage_file_usage(path)
    if not usage["exists"]:
        return _empty_storage_entry()
    entry: dict[str, Any] = {
        **usage,
        "allocated_main_bytes": usage["main_bytes"],
        "filesystem_footprint_bytes": usage["total_bytes"],
        "page_size": None,
        "page_count": None,
        "freelist_count": None,
        "allocated_pages_bytes": None,
        "reusable_bytes": None,
        "freelist_bytes": None,
        "estimated_occupied_bytes": None,
        "journal_mode": None,
        "auto_vacuum": None,
        "occupancy_status": "unavailable",
        "occupancy_reason": None,
    }
    try:
        db = _open_storage_sqlite_readonly(path)
        try:
            def pragma_int(name: str) -> int | None:
                row = db.execute(f"PRAGMA {name}").fetchone()
                if row is None or row[0] is None:
                    return None
                try:
                    return int(row[0])
                except (TypeError, ValueError):
                    return None
            page_size = pragma_int("page_size")
            page_count = pragma_int("page_count")
            freelist_count = pragma_int("freelist_count")
            auto_vacuum = pragma_int("auto_vacuum")
            row = db.execute("PRAGMA journal_mode").fetchone()
            journal_mode = (
                str(row[0]).lower()
                if row is not None and row[0] is not None else None)
        finally:
            db.close()
    except _StorageReadOnlyInspectionUnavailable:
        entry["occupancy_reason"] = (
            "wal_database_shm_sidecar_absent_read_only_inspection_unavailable")
        return entry
    except (OSError, sqlite3.Error):
        entry["occupancy_reason"] = "sqlite_read_only_inspection_failed"
        return entry
    allocated_pages = (
        page_size * page_count
        if page_size is not None and page_count is not None else None)
    reusable = (
        page_size * freelist_count
        if page_size is not None and freelist_count is not None else None)
    occupied = (
        max(0, allocated_pages - reusable)
        if allocated_pages is not None and reusable is not None else None)
    entry.update({
        "page_size": page_size,
        "page_count": page_count,
        "freelist_count": freelist_count,
        "allocated_pages_bytes": allocated_pages,
        "reusable_bytes": reusable,
        "freelist_bytes": reusable,
        "estimated_occupied_bytes": occupied,
        "journal_mode": journal_mode,
        "auto_vacuum": auto_vacuum,
        "occupancy_status": (
            "estimated" if occupied is not None else "unavailable"),
        "occupancy_reason": (
            None if occupied is not None else "sqlite_occupancy_unavailable"),
    })
    return entry


def _storage_growth_estimate(
        samples: list[tuple[float, str, int, int]]) -> dict[str, Any]:
    base = {
        "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
        "basis": (
            "bounded_in_memory_delta_of_allocated_main_file_bytes_over_"
            "observed_interval"),
    }
    if not samples:
        return {
            **base,
            "status": "unavailable",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "observation_count": 0,
            "window_started_at": None,
            "window_latest_at": None,
            "note": "No in-memory observations are available yet.",
        }
    earliest = samples[0]
    latest = samples[-1]
    elapsed = max(0.0, float(latest[0]) - float(earliest[0]))
    metadata = {
        **base,
        "elapsed_seconds": round(elapsed, 3),
        "observation_count": len(samples),
        "window_started_at": earliest[1],
        "window_latest_at": latest[1],
    }
    if elapsed < _MIN_PHYSICAL_GROWTH_OBSERVATION_S:
        return {
            **metadata,
            "status": "collecting",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "note": (
                "Collecting bounded in-memory observations; physical growth "
                "will be reported after at least "
                f"{int(_MIN_PHYSICAL_GROWTH_OBSERVATION_S)} seconds."),
        }
    hours = elapsed / 3600.0
    main_growth = (latest[2] - earliest[2]) / hours
    footprint_growth = (latest[3] - earliest[3]) / hours
    return {
        **metadata,
        "status": "estimated",
        "growth_bytes_per_hour": round(main_growth, 3),
        "footprint_growth_bytes_per_hour": round(footprint_growth, 3),
        "note": (
            "Observed physical allocated-main-file delta over the in-memory "
            "observation window; not a logical data-generation rate."),
    }


def _record_storage_observation(
        path: Path | None, entry: Mapping[str, Any],
        *, now_monotonic: float, now_utc: datetime) -> dict[str, Any]:
    if path is None or not entry.get("exists"):
        return {
            "status": "absent",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": 0,
            "window_started_at": None,
            "window_latest_at": None,
            "basis": "database_file_not_present",
            "note": "No database file exists at this location.",
        }
    key = str(path.resolve())
    sample = (
        float(now_monotonic), now_utc.isoformat(),
        int(entry["main_bytes"]), int(entry["total_bytes"]))
    with _storage_observation_lock:
        samples = list(_storage_observations.pop(key, []))
        if not samples:
            samples = [sample]
        elif abs(samples[-1][0] - sample[0]) < 1e-9:
            # Same observation instant: keep the newest byte counts without
            # disturbing the baseline sample.
            samples[-1] = sample
        elif sample[0] < samples[-1][0]:
            # Defensive: never let a backwards clock reorder observations.
            samples = [item for item in samples if item[0] <= sample[0]]
            samples.append(sample)
        elif (sample[0] - samples[-1][0] >=
              _MIN_STORAGE_OBSERVATION_SPACING_S):
            samples.append(sample)
        # Calls closer than the bounded sample spacing do not replace the
        # baseline/latest sample, so frequent Viewer polling cannot prevent
        # sufficient elapsed-time observation.
        samples = samples[-_MAX_STORAGE_OBSERVATION_SAMPLES:]
        _storage_observations[key] = samples
        _storage_observations.move_to_end(key)
        while len(_storage_observations) > _MAX_STORAGE_OBSERVATION_TRACKS:
            _storage_observations.popitem(last=False)
        snapshot = list(samples)
    return _storage_growth_estimate(snapshot)


def _logical_generation_unavailable() -> dict[str, Any]:
    return {
        "status": "unavailable",
        "bytes_per_hour": None,
        "basis": "logical_ingest_bytes_not_tracked",
        "note": (
            "Logical data generation is not derived from SQLite allocation or "
            "freelist reuse; physical main-file growth is observed separately."),
    }


def _retention_policy(*, configured_hours: Any, automatic_pruning: bool,
                      policy: str, **extra: Any) -> dict[str, Any]:
    return {
        "configured_hours": configured_hours,
        "automatic_pruning": bool(automatic_pruning),
        "policy": policy,
        **extra,
    }


def _read_system_log_metadata(path: Path) -> dict[str, Any]:
    result = {"oldest": None, "newest": None, "count": 0}
    if not path.is_file():
        return result
    try:
        db = _open_storage_sqlite_readonly(path)
        try:
            row = db.execute(
                "SELECT min(timestamp_utc),max(timestamp_utc),count(*) "
                "FROM system_log_events").fetchone()
        finally:
            db.close()
    except (OSError, sqlite3.Error, _StorageReadOnlyInspectionUnavailable):
        return result
    if row is not None:
        result.update({
            "oldest": row[0], "newest": row[1],
            "count": int(row[2]) if row[2] is not None else 0,
        })
    return result


def _read_control_audit_metadata(path: Path) -> dict[str, Any]:
    result = {"count": 0, "oldest": None, "newest": None}
    if not path.is_file():
        return result
    try:
        db = _open_storage_sqlite_readonly(path)
        try:
            row = db.execute(
                "SELECT count(*),min(started_at),max(started_at) "
                "FROM control_sessions").fetchone()
        finally:
            db.close()
    except (OSError, sqlite3.Error, _StorageReadOnlyInspectionUnavailable):
        return result
    if row is not None:
        result.update({
            "count": int(row[0] or 0),
            "oldest": row[1], "newest": row[2],
        })
    return result


def storage_overview(runtime, *, now_monotonic: float | None = None,
                     now_utc: datetime | None = None) -> dict[str, Any]:
    """Read-only operational, EMS research and measurement storage overview."""
    settings = runtime.settings
    retention_policy = getattr(runtime, "retention", None)
    retention_hours = _validate_retention_hours(
        getattr(retention_policy, "hours",
                getattr(settings, "retention_hours", None)))
    max_size_mb = _validate_max_size_mb(
        getattr(settings, "system_log_max_size_mb",
                 DEFAULT_SYSTEM_LOG_MAX_SIZE_MB))
    max_size_bytes = max(1, int(float(max_size_mb) * 1024 * 1024))
    measurement_path = Path(runtime.queries.path)
    system_log_path = Path(runtime.system_log.path)
    control_audit_path = _audit_path(runtime)
    ems_config = getattr(runtime, "ems_config", None)
    ems_runner = getattr(runtime, "ems_runner", None)
    ems_database_value = (
        getattr(ems_runner, "store_path", None)
        if ems_runner is not None else None) or (
        getattr(ems_config, "database", None)
        if ems_config is not None else None)
    ems_path = Path(ems_database_value) if ems_database_value else None
    ems_retention_hours = (
        getattr(ems_config, "retention_hours", None)
        if ems_config is not None else None)
    ems_enabled = bool(getattr(ems_config, "enabled", False))
    ems_mode = (
        getattr(ems_config, "effective_mode", None)
        or getattr(ems_config, "mode", None))
    ems_automatic_pruning = bool(
        ems_enabled and ems_mode == "shadow" and
        isinstance(ems_retention_hours, (int, float)) and
        not isinstance(ems_retention_hours, bool) and
        ems_retention_hours > 0)

    mono_now = time.monotonic() if now_monotonic is None else float(now_monotonic)
    wall_now = (datetime.now(timezone.utc) if now_utc is None
                else now_utc.astimezone(timezone.utc))

    measurement_entry = _sqlite_storage_entry(measurement_path)
    ems_entry = _sqlite_storage_entry(ems_path)
    control_entry = _sqlite_storage_entry(control_audit_path)
    system_entry = _sqlite_storage_entry(system_log_path)

    observation_inputs = (
        (measurement_entry, measurement_path),
        (ems_entry, ems_path),
        (control_entry, control_audit_path),
        (system_entry, system_log_path),
    )
    for entry, path in observation_inputs:
        growth = _record_storage_observation(
            path, entry, now_monotonic=mono_now, now_utc=wall_now)
        entry["physical_growth"] = growth
        entry["logical_generation"] = _logical_generation_unavailable()
        entry["estimated_growth_per_hour_bytes"] = (
            growth.get("growth_bytes_per_hour"))
        entry["estimated_steady_state_bytes"] = None
        entry["estimate_basis"] = growth.get("basis")
        entry["estimate_status"] = growth.get("status")

    measurement_entry.update({
        "role": "measurement",
        "retention_hours": retention_hours,
        "automatic_pruning": retention_hours is not None,
        "retention": _retention_policy(
            configured_hours=retention_hours,
            automatic_pruning=retention_hours is not None,
            policy=(
                "measurement history older than the configured hours is "
                "automatically pruned; latest device knowledge is preserved"
                if retention_hours is not None else
                "measurement retention unlimited; no time-based pruning"),
            latest_device_knowledge_preserved=True),
    })
    ems_entry.update({
        "role": "ems_research",
        "database_configured": ems_path is not None,
        "retention_hours": ems_retention_hours,
        "automatic_pruning": ems_automatic_pruning,
        "retention": _retention_policy(
            configured_hours=ems_retention_hours,
            automatic_pruning=ems_automatic_pruning,
            policy=(
                "EMS shadow research sessions older than the configured "
                "hours are pruned automatically; annotated or overlapping "
                "sessions are preserved"
                if ems_automatic_pruning else
                "EMS research retention configured, but automatic pruning "
                "does not apply while the EMS research subsystem is disabled"),
            annotated_sessions_preserved=True),
    })
    control_entry.update({
        "role": "control_audit",
        "immutable_not_auto_pruned": True,
        "retention_hours": None,
        "automatic_pruning": False,
        "retention": _retention_policy(
            configured_hours=None,
            automatic_pruning=False,
            policy=("immutable hash-chained control/physical audit history; "
                    "never automatically pruned"),
            immutable=True),
    })
    system_entry.update({
        "role": "system_log",
        "retention_hours": retention_hours,
        "automatic_pruning": True,
        "inherits_retention_hours": True,
        "max_size_mb": max_size_mb,
        "max_size_bytes": max_size_bytes,
        "budget_satisfied": system_entry["total_bytes"] <= max_size_bytes,
        "retention": _retention_policy(
            configured_hours=retention_hours,
            automatic_pruning=True,
            policy=(
                "operational events older than the inherited retention hours "
                "or beyond the configured size budget are pruned automatically; "
                "measurement and audit evidence is never deleted"),
            inherits_measurement_retention=True,
            max_size_bytes=max_size_bytes,
            max_size_mb=max_size_mb),
    })

    system_range = _read_system_log_metadata(system_log_path)
    stored_events = int(system_range.get("count", 0))
    system_entry.update({
        "stored_events": stored_events,
        "oldest_event_utc": system_range.get("oldest"),
        "newest_event_utc": system_range.get("newest"),
    })
    # Return the cached last retention result without creating the store.
    try:
        system_health = runtime.system_log.health()
    except Exception:
        system_health = None

    audit_range = _read_control_audit_metadata(control_audit_path)
    control_entry.update({
        "session_count": audit_range.get("count"),
        "oldest_session_utc": audit_range.get("oldest"),
        "newest_session_utc": audit_range.get("newest"),
    })

    entries = (
        ("measurement_database", measurement_entry),
        ("ems_research_database", ems_entry),
        ("control_audit_database", control_entry),
        ("system_log_database", system_entry),
    )
    try:
        filesystem_usage = shutil.disk_usage(
            measurement_path.resolve().parent)
        filesystem = {
            "available_bytes": int(filesystem_usage.free),
            "free_bytes": int(filesystem_usage.free),
            "used_bytes": int(filesystem_usage.used),
            "total_bytes": int(filesystem_usage.total),
            "level": "warning" if filesystem_usage.free < 512 * 1024 * 1024
            else "ok",
        }
    except OSError:
        filesystem = {
            "available_bytes": None,
            "free_bytes": None,
            "used_bytes": None,
            "total_bytes": None,
            "level": "unavailable",
        }

    total_main = sum(int(item["main_bytes"]) for _key, item in entries)
    total_wal = sum(int(item["wal_bytes"]) for _key, item in entries)
    total_shm = sum(int(item["shm_bytes"]) for _key, item in entries)
    total_all = total_main + total_wal + total_shm
    occupied_values = [
        item.get("estimated_occupied_bytes") for _key, item in entries]
    total_occupied = (
        sum(int(value) for value in occupied_values)
        if all(value is not None for value in occupied_values) else None)
    reusable_values = [item.get("reusable_bytes") for _key, item in entries]
    total_reusable = (
        sum(int(value) for value in reusable_values)
        if all(value is not None for value in reusable_values) else None)
    filesystem["monitored_database_footprint_bytes"] = total_all

    present = [item for _key, item in entries if item.get("exists")]
    present_statuses = [
        item["physical_growth"]["status"] for item in present]
    if not present:
        combined_growth = {
            "status": "unavailable",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": 0,
            "basis": "no_database_files_present",
            "note": "No monitored database files are present.",
        }
    elif present_statuses and all(
            status == "estimated" for status in present_statuses):
        elapsed_values = [
            item["physical_growth"].get("elapsed_seconds") or 0.0
            for item in present]
        combined_growth = {
            "status": "estimated",
            "growth_bytes_per_hour": round(sum(
                float(item["physical_growth"]["growth_bytes_per_hour"])
                for item in present), 3),
            "footprint_growth_bytes_per_hour": round(sum(
                float(item["physical_growth"][
                    "footprint_growth_bytes_per_hour"])
                for item in present), 3),
            "elapsed_seconds": round(min(elapsed_values), 3),
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": sum(
                int(item["physical_growth"].get("observation_count") or 0)
                for item in present),
            "basis": (
                "sum_of_bounded_in_memory_deltas_of_allocated_main_file_bytes"),
            "note": (
                "Observed physical allocated-main-file growth across all "
                "present monitored databases; logical data generation is "
                "reported separately."),
        }
    elif any(status == "collecting" for status in present_statuses):
        elapsed_values = [
            item["physical_growth"].get("elapsed_seconds") or 0.0
            for item in present]
        combined_growth = {
            "status": "collecting",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": round(min(elapsed_values), 3),
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": sum(
                int(item["physical_growth"].get("observation_count") or 0)
                for item in present),
            "basis": (
                "bounded_in_memory_delta_of_allocated_main_file_bytes_over_"
                "observed_interval"),
            "note": (
                "Collecting bounded in-memory observations for all present "
                "databases; no growth rate is extrapolated yet."),
        }
    else:
        combined_growth = {
            "status": "unavailable",
            "growth_bytes_per_hour": None,
            "footprint_growth_bytes_per_hour": None,
            "elapsed_seconds": None,
            "minimum_elapsed_seconds": _MIN_PHYSICAL_GROWTH_OBSERVATION_S,
            "observation_count": 0,
            "basis": "insufficient_valid_observations",
            "note": "Physical file growth is unavailable.",
        }
    logical_generation = _logical_generation_unavailable()

    storage_warnings: list[str] = []
    available = filesystem.get("available_bytes")
    filesystem_total = filesystem.get("total_bytes")
    if available is not None and (
            available < 1024 ** 3 or
            (filesystem_total and filesystem_total > 0 and
             available / filesystem_total < 0.05)):
        storage_warnings.append(
            "Available disk space is critically low; use an external or "
            "alternate backup destination with sufficient free space and "
            "perform operator-approved offline maintenance/compaction on a "
            "verified copy; never delete WAL/SHM sidecars manually or run "
            "automatic VACUUM on the live database.")
    if (total_reusable is not None and total_occupied is not None and
            total_reusable > 0 and
            (total_reusable >= 1024 * 1024 or
             total_reusable >= 0.20 * max(
                 1, total_reusable + total_occupied))):
        storage_warnings.append(
            "Monitored databases contain substantial reusable SQLite free "
            "pages; reclaim space only through operator-approved offline "
            "compaction/rebuild on a verified copy or filesystem with "
            "sufficient capacity. No automatic VACUUM is performed.")
    storage_guidance = {
        "backup_destination": (
            "Use an external or alternate destination with sufficient free "
            "space; backup/compaction preflights required space plus a "
            "reserve and refuses before creating files."),
        "compaction": (
            "Reclaim freelist/reusable pages only via operator-approved "
            "offline compaction/rebuild on a verified copy; full VACUUM is "
            "never run automatically on a live database."),
        "wal_safety": (
            "Never delete -wal/-shm sidecars manually; missing-sidecar "
            "read-only inspection is reported unavailable without creating "
            "files."),
    }

    payload: dict[str, Any] = {
        "contract": "storage_overview_v1",
        "read_only": True,
        "generated_at": _now_iso(),
        "retention": {
            "measurement_retention_hours": retention_hours,
            "system_log_retention_hours": retention_hours,
            "system_log_inherits_measurement_retention": True,
            "system_log_max_size_mb": max_size_mb,
            "system_log_max_size_bytes": max_size_bytes,
            "measurement_retention_unlimited": retention_hours is None,
            "system_log_automatic_pruning": True,
            "ems_retention_hours": ems_retention_hours,
            "ems_automatic_pruning": ems_automatic_pruning,
            "control_audit_retention": "immutable_not_auto_pruned",
            "control_audit_automatic_pruning": False,
        },
        "wal_shm": {
            "main_bytes": total_main,
            "wal_bytes": total_wal,
            "shm_bytes": total_shm,
            "wal_plus_shm_bytes": total_wal + total_shm,
            "total_bytes": total_all,
        },
        "filesystem": filesystem,
        "warnings": storage_warnings,
        "storage_guidance": storage_guidance,
        "physical_growth": combined_growth,
        "logical_generation": logical_generation,
        "physical_growth_per_hour_bytes": combined_growth.get(
            "growth_bytes_per_hour"),
        "logical_generation_per_hour_bytes": None,
        "estimated_growth_per_hour_bytes": combined_growth.get(
            "growth_bytes_per_hour"),
        "estimate_status": combined_growth.get("status"),
        "estimate_basis": combined_growth.get("basis"),
        "estimated_steady_state_bytes": None,
        "estimated_steady_state_status": "unavailable",
        "estimated_steady_state_scope": (
            "not estimated from allocated file size or short observation "
            "windows; per-database occupied bytes, WAL/SHM and configured "
            "retention policies are reported instead"),
        "totals": {
            "monitored_database_count": len(entries),
            "main_bytes": total_main,
            "wal_bytes": total_wal,
            "shm_bytes": total_shm,
            "total_bytes": total_all,
            "monitored_database_footprint_bytes": total_all,
            "estimated_occupied_bytes": total_occupied,
            "reusable_bytes": total_reusable,
            "available_filesystem_bytes": filesystem["available_bytes"],
            "physical_growth_per_hour_bytes": combined_growth.get(
                "growth_bytes_per_hour"),
            "logical_generation_per_hour_bytes": None,
            "estimated_growth_per_hour_bytes": combined_growth.get(
                "growth_bytes_per_hour"),
            "estimated_steady_state_bytes": None,
        },
        "system_log_health": system_health,
        "safety": {
            "measurement_records_duplicated": False,
            "automatic_archives_or_backups_created": False,
            "system_log_retention_deletes_only_operational_events": True,
            "control_audit_immutable_not_deleted": True,
            "growth_observations_persisted": False,
            "database_files_created": False,
        },
    }
    for key, entry in entries:
        payload[key] = entry
    return payload
