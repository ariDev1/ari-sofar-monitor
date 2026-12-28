"""Rolling measurement retention and cheap storage statistics.

Retention is owned by the acquisition service. It deletes expired historical
measurement evidence in bounded transactions and keeps the latest device
knowledge (latest cycle, latest block per name, latest auxiliary observations)
independent of the recording window.
"""
import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .devices import parse_retention_hours, update_retention_setting
from .storage import Store
from .storage_support import (
    ReadOnlySqliteUnavailable, open_sqlite_readonly,
)
from .private_fs import ensure_private_parent, secure_private_file

CLEANUP_INTERVAL_S = 300.0
CLOCK_JUMP_TOLERANCE_S = 300.0
STATS_CACHE_S = 15.0
LOW_DISK_MIN_BYTES = 1024 ** 3
LOW_DISK_FRACTION = 0.05
REUSABLE_WARNING_MIN_BYTES = 32 * 1024 * 1024
REUSABLE_WARNING_RATIO = 0.20


def _substantial_reusable_space(reusable: int, allocated: int) -> bool:
    return reusable > 0 and (
        reusable >= REUSABLE_WARNING_MIN_BYTES or
        (allocated > 0 and reusable / allocated >= REUSABLE_WARNING_RATIO))


class RetentionError(ValueError):
    pass


class RetentionConfirmationRequired(RetentionError):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("UTC timestamp required")
    return value.astimezone(timezone.utc).isoformat()


def state_path(database_path) -> Path:
    return Path(str(database_path) + ".retention-state.json")


def _empty_state() -> dict:
    return {"last_attempt_at": None, "last_success_at": None, "last_error": None,
            "consecutive_failures": 0, "last_cutoff_utc": None,
            "last_counts": {}, "backlog": False}


def read_state(database_path) -> dict:
    path = state_path(database_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _empty_state()
        state = _empty_state()
        state.update({key: raw.get(key) for key in state})
        return state
    except (OSError, ValueError, TypeError):
        return _empty_state()


def write_state(database_path, state: dict) -> None:
    path = state_path(database_path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        ensure_private_parent(path)
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                json.dump(state, handle, sort_keys=True, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if fd >= 0:
                os.close(fd)
        os.replace(temporary, path)
        secure_private_file(path, 0o600)
    except OSError:
        # Statistics remain available in memory; a missing state file must not
        # stop acquisition or retention.
        try:
            temporary.unlink()
        except OSError:
            pass


def policy_description(hours: int | None) -> dict:
    return {
        "hours": hours,
        "state": "unlimited" if hours is None else "active",
        "label": "Unlimited" if hours is None else (
            "7 days" if hours == 168 else f"{hours} hours"),
    }


def retention_cutoff(now: datetime, hours: int | None) -> str | None:
    if hours is None:
        return None
    return utc_iso(now - timedelta(hours=hours))


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def storage_report(database_path, hours: int | None, state: dict | None = None,
                   *, devices=()) -> dict:
    """Cheap storage snapshot; no COUNT over historical measurement tables."""
    db_path = Path(database_path).resolve()
    state = state or _empty_state()
    report = {
        "policy": policy_description(hours),
        "database": {
            "name": db_path.name,
            "bytes": _file_size(db_path),
            "wal_bytes": _file_size(Path(str(db_path) + "-wal")),
            "shm_bytes": _file_size(Path(str(db_path) + "-shm")),
            "allocated_bytes": 0, "reusable_bytes": 0,
            "page_size": None, "page_count": None, "freelist_count": None,
            "journal_mode": None, "auto_vacuum": None,
            "free_disk_bytes": None, "total_disk_bytes": None,
            "details_status": "ok", "details_reason": None,
        },
        "history": {"oldest_at": None, "newest_at": None,
                    "duration_seconds": None, "devices": []},
        "cleanup": {
            "last_attempt_at": state.get("last_attempt_at"),
            "last_success_at": state.get("last_success_at"),
            "last_error": state.get("last_error"),
            "consecutive_failures": state.get("consecutive_failures", 0),
            "last_cutoff_utc": state.get("last_cutoff_utc"),
            "last_counts": state.get("last_counts") or {},
            "backlog": bool(state.get("backlog")),
        },
        "warnings": [], "notices": [],
    }
    try:
        usage = shutil.disk_usage(db_path.parent if db_path.parent.exists() else Path("."))
        report["database"]["free_disk_bytes"] = usage.free
        report["database"]["total_disk_bytes"] = usage.total
    except OSError:
        pass
    if db_path.exists():
        try:
            connection = open_sqlite_readonly(
                db_path, timeout=5, row_factory=sqlite3.Row,
                busy_timeout_ms=5000, allow_clean_closed_immutable=False)
            try:
                pragmas = {}
                for name in ("journal_mode", "page_size", "page_count",
                             "freelist_count", "auto_vacuum"):
                    row = connection.execute(f"PRAGMA {name}").fetchone()
                    pragmas[name] = row[0] if row else None
                database = report["database"]
                database.update({
                    "page_size": pragmas["page_size"],
                    "page_count": pragmas["page_count"],
                    "freelist_count": pragmas["freelist_count"],
                    "journal_mode": pragmas["journal_mode"],
                    "auto_vacuum": pragmas["auto_vacuum"],
                })
                if pragmas["page_size"] and pragmas["page_count"] is not None:
                    database["allocated_bytes"] = pragmas["page_size"] * pragmas["page_count"]
                if pragmas["page_size"] and pragmas["freelist_count"] is not None:
                    database["reusable_bytes"] = pragmas["page_size"] * pragmas["freelist_count"]
                # Discover device identities and range endpoints through bounded
                # index lookups (cycles_device_time) instead of a full GROUP BY
                # scan over all historical cycle rows. Devices with no cycles
                # are not reported, matching the previous GROUP BY semantics.
                ranges = []
                last_device = None
                while True:
                    if last_device is None:
                        next_row = connection.execute(
                            "SELECT device_id FROM cycles "
                            "ORDER BY device_id LIMIT 1").fetchone()
                    else:
                        next_row = connection.execute(
                            "SELECT device_id FROM cycles WHERE device_id>? "
                            "ORDER BY device_id LIMIT 1",
                            (last_device,)).fetchone()
                    if next_row is None:
                        break
                    device_id = next_row[0]
                    oldest = connection.execute(
                        "SELECT started_at FROM cycles WHERE device_id=? "
                        "ORDER BY started_at ASC LIMIT 1", (device_id,)).fetchone()
                    newest = connection.execute(
                        "SELECT started_at FROM cycles WHERE device_id=? "
                        "ORDER BY started_at DESC LIMIT 1", (device_id,)).fetchone()
                    if oldest is not None and oldest[0] is not None:
                        ranges.append({
                            "device_id": device_id,
                            "oldest_at": oldest[0] if oldest else None,
                            "newest_at": newest[0] if newest else oldest[0],
                        })
                    last_device = device_id
                report["history"]["devices"] = ranges
                oldest = min((row["oldest_at"] for row in ranges if row["oldest_at"]),
                             default=None)
                newest = max((row["newest_at"] for row in ranges if row["newest_at"]),
                             default=None)
                report["history"]["oldest_at"] = oldest
                report["history"]["newest_at"] = newest
                if oldest and newest:
                    report["history"]["duration_seconds"] = max(
                        0.0, (datetime.fromisoformat(newest) -
                              datetime.fromisoformat(oldest)).total_seconds())
            finally:
                connection.close()
        except ReadOnlySqliteUnavailable as exc:
            database = report["database"]
            database["details_status"] = "unavailable"
            database["details_reason"] = exc.reason
            report["notices"].append(
                f"Storage details unavailable: {exc.reason} "
                "(WAL-mode database has no -shm sidecar; read-only inspection "
                "skipped without creating sidecars)")
        except (OSError, sqlite3.Error, ValueError) as exc:
            database = report["database"]
            database["details_status"] = "unavailable"
            database["details_reason"] = getattr(
                exc, "reason", "sqlite_read_only_inspection_failed")
            report["notices"].append(f"Storage details unavailable: {exc}")
    database = report["database"]
    free = database["free_disk_bytes"]
    total = database["total_disk_bytes"]
    if free is not None and (free < LOW_DISK_MIN_BYTES or
                             (total and free / total < LOW_DISK_FRACTION)):
        report["warnings"].append(
            "Available disk space is critically low; expired evidence may not be "
            "released before new measurements need space.")
        report["warnings"].append(
            "Storage action: choose an external or alternate backup destination "
            "with sufficient free space for the database plus a reserve; do not "
            "delete -wal/-shm sidecars manually or auto-VACUUM the live "
            "database. Schedule operator-approved offline maintenance/compaction "
            "on a verified copy or after a verified backup.")
    allocated = database.get("allocated_bytes") or 0
    reusable = database.get("reusable_bytes") or 0
    if _substantial_reusable_space(reusable, allocated):
        report["warnings"].append(
            "SQLite reusable/freelist pages are substantial; the allocated "
            "database file will not shrink through retention deletes alone. "
            "Reclaim space only with operator-approved offline compaction/rebuild "
            "on a verified copy and suitable free space; no automatic VACUUM is "
            "performed.")
    elif reusable > 0:
        report["notices"].append(
            "SQLite free pages are reused by new measurements; no automatic "
            "VACUUM is performed. Operator-approved offline compaction can "
            "reclaim file space when required.")
    failures = report["cleanup"]["consecutive_failures"] or 0
    if failures >= 3:
        report["warnings"].append(
            "Measurement cleanup has failed repeatedly. Check the configuration "
            "path and database access.")
    elif report["cleanup"]["last_error"]:
        report["notices"].append(
            f"Last cleanup attempt did not complete: {report['cleanup']['last_error']}")
    if report["cleanup"]["backlog"]:
        report["notices"].append(
            "Expired evidence is being removed in bounded batches; the effective "
            "recording window may temporarily exceed the configured period.")
    return report


def plan_retention(database_path, cutoff: str, *, sample_cycles: int = 200,
                   allow_clean_closed_immutable: bool = False) -> dict:
    """Read-only estimate for an existing database; never modifies it."""
    parsed = datetime.fromisoformat(cutoff)
    if parsed.tzinfo is None:
        raise ValueError("cutoff must include a UTC offset")
    cutoff = utc_iso(parsed)
    path = Path(database_path).resolve()
    connection = open_sqlite_readonly(
        path, timeout=10, query_only=True, busy_timeout_ms=10000,
        allow_clean_closed_immutable=allow_clean_closed_immutable)
    try:
        total_cycles = connection.execute("SELECT COUNT(*) FROM cycles").fetchone()[0]
        expired_cycles = connection.execute(
            "SELECT COUNT(*) FROM cycles WHERE started_at < ?", (cutoff,)).fetchone()[0]
        sample = [row[0] for row in connection.execute(
            "SELECT cycle_id FROM cycles WHERE started_at < ? LIMIT ?",
            (cutoff, max(1, sample_cycles)))]
        if sample:
            placeholders = ",".join("?" for _ in sample)
            sample_measurements = connection.execute(
                f"SELECT COUNT(*) FROM measurements WHERE cycle_id IN ({placeholders})",
                sample).fetchone()[0]
            sample_blocks = connection.execute(
                f"SELECT COUNT(*) FROM blocks WHERE cycle_id IN ({placeholders})",
                sample).fetchone()[0]
        else:
            sample_measurements = sample_blocks = 0
        ratio = (sample_measurements / len(sample)) if sample else 0.0
        block_ratio = (sample_blocks / len(sample)) if sample else 0.0
        aux_total = connection.execute(
            "SELECT COUNT(*) FROM auxiliary_snapshots").fetchone()[0]
        aux_expired = connection.execute(
            "SELECT COUNT(*) FROM auxiliary_snapshots WHERE started_at < ?",
            (cutoff,)).fetchone()[0]
        return {
            "cutoff": cutoff, "total_cycles": total_cycles,
            "expired_cycles": expired_cycles,
            "estimated_expired_measurements": round(ratio * expired_cycles),
            "estimated_expired_blocks": round(block_ratio * expired_cycles),
            "sampled_cycles": len(sample),
            "auxiliary_snapshots_total": aux_total,
            "auxiliary_snapshots_expired": aux_expired,
            "expired_fraction": (expired_cycles / total_cycles) if total_cycles else 0.0,
            "database_bytes": _file_size(path),
        }
    finally:
        connection.close()


class RetentionManager:
    def __init__(self, database_path, config_path, hours: int | None, *,
                 cleanup_interval: float = CLEANUP_INTERVAL_S,
                 batch_cycles: int = 500, batch_aux: int = 250,
                 max_batches: int = 80, time_budget_s: float = 6.0,
                 initial_delay: float = 30.0, cache_seconds: float = STATS_CACHE_S):
        self.database_path = Path(database_path)
        self.config_path = Path(config_path) if config_path else None
        self._hours = parse_retention_hours(hours)
        self.cleanup_interval = max(1.0, float(cleanup_interval))
        self.batch_cycles = max(1, int(batch_cycles))
        self.batch_aux = max(1, int(batch_aux))
        self.max_batches = max(1, int(max_batches))
        self.time_budget_s = max(0.1, float(time_budget_s))
        self.initial_delay = max(0.0, float(initial_delay))
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.state = read_state(self.database_path)
        self._policy_lock = threading.RLock()
        self._job_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._cache = None
        self._cache_at = 0.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._last_wall = None
        self._last_mono = None

    # ---- policy ----------------------------------------------------------
    @property
    def hours(self) -> int | None:
        with self._policy_lock:
            return self._hours

    def policy(self) -> dict:
        return policy_description(self.hours)

    def set_hours(self, hours: int | None) -> None:
        hours = parse_retention_hours(hours)
        with self._policy_lock:
            self._hours = hours
        self.invalidate()
        self._wake.set()

    def apply_policy(self, hours: int | None, *, confirm: bool = False) -> dict:
        try:
            hours = parse_retention_hours(hours)
        except ValueError as exc:
            raise RetentionError(str(exc)) from exc
        current = self.hours
        destructive = hours is not None and (current is None or hours < current)
        if destructive and not confirm:
            raise RetentionConfirmationRequired(
                "Shortening or activating a finite retention period permanently "
                "removes older measurements; explicit confirmation is required.")
        if self.config_path is None:
            raise RetentionError("Local configuration path is unavailable")
        if hours != current:
            try:
                update_retention_setting(self.config_path, hours)
            except (OSError, ValueError) as exc:
                raise RetentionError(f"Could not save retention setting: {exc}") from exc
        self.set_hours(hours)
        return self.policy()

    # ---- scheduling ------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="sofar-retention",
                                        daemon=True)
        self._thread.start()

    def request_stop(self):
        self._stop.set()
        self._wake.set()

    def close(self):
        self.request_stop()
        if self._thread:
            self._thread.join(timeout=10)
            self._thread = None

    def _loop(self):
        first = True
        while not self._stop.is_set():
            if first and self.initial_delay:
                self._wake.wait(self.initial_delay)
                self._wake.clear()
            first = False
            if self._stop.is_set():
                break
            try:
                self.run_once()
            except Exception as exc:  # Keep the service alive; record the failure.
                self._record_failure(f"{type(exc).__name__}: {exc}", utc_now())
            backlog = bool(self.state.get("backlog"))
            self._wake.wait(min(self.cleanup_interval, 30.0) if backlog
                            else self.cleanup_interval)
            self._wake.clear()

    def _record_failure(self, message: str, now: datetime, counts=None):
        self.state.update({
            "last_attempt_at": utc_iso(now),
            "last_error": message,
            "consecutive_failures": int(self.state.get("consecutive_failures") or 0) + 1,
            "last_counts": counts or self.state.get("last_counts") or {},
            "backlog": True,
        })
        write_state(self.database_path, self.state)
        self.invalidate()

    def run_once(self, now: datetime | None = None, *,
                 enforce_clock_guard: bool | None = None) -> dict:
        hours = self.hours
        if hours is None:
            return {"skipped": "unlimited", "policy": self.policy()}
        if not self._job_lock.acquire(blocking=False):
            return {"skipped": "overlap", "policy": self.policy()}
        try:
            current = now or utc_now()
            if current.tzinfo is None:
                raise ValueError("UTC timestamp required")
            current = current.astimezone(timezone.utc)
            guard = (now is None) if enforce_clock_guard is None else enforce_clock_guard
            mono = time.monotonic()
            if guard and self._last_wall and self._last_mono:
                wall_advance = (current - self._last_wall).total_seconds()
                mono_advance = mono - self._last_mono
                if wall_advance - mono_advance > CLOCK_JUMP_TOLERANCE_S:
                    self._last_wall, self._last_mono = current, mono
                    self._record_failure(
                        "clock_jump_detected: cleanup skipped after an unexpected "
                        "forward wall-clock jump", current)
                    return {"skipped": "clock_jump", "policy": self.policy()}
            self._last_wall, self._last_mono = current, mono
            target = current - timedelta(hours=hours)
            previous = self.state.get("last_cutoff_utc")
            limited = False
            if previous:
                try:
                    previous_at = datetime.fromisoformat(previous)
                except ValueError:
                    previous_at = None
                if previous_at is not None:
                    if target < previous_at:
                        target = previous_at
                    elif target - previous_at > timedelta(hours=max(hours, 1)):
                        target = previous_at + timedelta(hours=max(hours, 1))
                        limited = True
            cutoff = utc_iso(target)
            store = Store(self.database_path)
            try:
                counts = store.cleanup_expired(
                    cutoff, batch_cycles=self.batch_cycles,
                    batch_aux=self.batch_aux, max_batches=self.max_batches,
                    time_budget_s=self.time_budget_s)
                if not counts.get("error"):
                    # Bounded/non-blocking tail checkpoint and bounded
                    # incremental reclaim for fresh/incremental stores; never
                    # a full VACUUM. Legacy auto_vacuum=NONE stores are skipped.
                    checkpoint = store.checkpoint_passive()
                    reclaim = store.incremental_reclaim(64)
                    if reclaim.get("reclaimed_pages"):
                        checkpoint = store.checkpoint_passive()
                    counts["storage_reclaim"] = {
                        "checkpoint": checkpoint,
                        "incremental_vacuum": reclaim,
                    }
            finally:
                store.close()
            if counts.get("error"):
                self._record_failure(counts["error"], current, counts)
                return {**counts, "policy": self.policy(), "limited": limited}
            finished = utc_iso(current)
            self.state.update({
                "last_attempt_at": finished,
                "last_success_at": finished,
                "last_error": None,
                "consecutive_failures": 0,
                "last_cutoff_utc": cutoff,
                "last_counts": counts,
                "backlog": bool(counts.get("backlog")),
            })
            write_state(self.database_path, self.state)
            self.invalidate()
            return {**counts, "policy": self.policy(), "limited": limited}
        finally:
            self._job_lock.release()

    # ---- statistics ------------------------------------------------------
    def invalidate(self):
        with self._cache_lock:
            self._cache = None
            self._cache_at = 0.0

    def stats(self, *, force: bool = False, devices=()) -> dict:
        with self._cache_lock:
            if (not force and self._cache is not None and
                    time.monotonic() - self._cache_at < self.cache_seconds):
                return self._cache
        report = storage_report(self.database_path, self.hours, self.state,
                                devices=devices)
        report["cleanup"]["running"] = bool(self._thread and self._thread.is_alive())
        with self._cache_lock:
            self._cache = report
            self._cache_at = time.monotonic()
        return report
