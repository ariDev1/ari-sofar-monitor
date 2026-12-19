"""Operator-controlled EMS research recording lifecycle.

This module owns the optional ShadowRunner recording session only. It shares
the existing EMS configuration, StrategyEngine, constraints, simulator,
ShadowRunner, production measurement adapter and EmsResearchStore. It never
opens a transport, requests measurements from an inverter, changes acquisition,
changes physical control authorization or changes inverter settings.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Callable, Mapping

from ..observability import redact_text
from .adapter import ProductionMeasurementAdapter
from .config import EMS_STRATEGY_IDS, EmsConfig, EmsDeviceConfig
from .models import iso_now
from .shadow import ShadowRunner
from .store import EmsResearchStore

RECORDING_CONTRACT = "ems_research_recording_v1"
MAX_RECORDING_DURATION_S = 24 * 3600.0


class ResearchRecordingError(Exception):
    """Explicit failure for research recording lifecycle operations."""

    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = str(category)
        self.message = str(message)


def _storage_footprint(path: str | Path | None) -> dict[str, int]:
    if not path:
        return {
            "database_main_bytes": 0,
            "database_wal_bytes": 0,
            "database_shm_bytes": 0,
            "database_total_bytes": 0,
        }
    main = Path(str(path))

    def _size(candidate: Path) -> int:
        try:
            return max(0, int(candidate.stat().st_size))
        except OSError:
            return 0

    main_bytes = _size(main)
    wal_bytes = _size(Path(str(main) + "-wal"))
    shm_bytes = _size(Path(str(main) + "-shm"))
    return {
        "database_main_bytes": main_bytes,
        "database_wal_bytes": wal_bytes,
        "database_shm_bytes": shm_bytes,
        "database_total_bytes": main_bytes + wal_bytes + shm_bytes,
    }


def _filesystem_capacity(path: str | Path | None) -> dict[str, Any]:
    """Read-only filesystem capacity using the same basis as storage overview."""
    if not path:
        return {
            "available_bytes": None, "free_bytes": None,
            "used_bytes": None, "total_bytes": None,
            "level": "unavailable",
            "basis": "ems_database_path_unavailable",
        }
    db_path = Path(str(path))
    parent = db_path.parent if db_path.parent.exists() else Path(".")
    try:
        usage = shutil.disk_usage(parent)
    except OSError:
        return {
            "available_bytes": None, "free_bytes": None,
            "used_bytes": None, "total_bytes": None,
            "level": "unavailable",
            "basis": "filesystem_usage_unavailable",
        }
    free = int(usage.free)
    return {
        "available_bytes": free,
        "free_bytes": free,
        "used_bytes": int(usage.used),
        "total_bytes": int(usage.total),
        "level": "warning" if free < 512 * 1024 * 1024 else "ok",
        "basis": "filesystem_containing_ems_research_database",
    }


def _empty_counts() -> dict[str, int]:
    return {"frames": 0, "decisions": 0, "simulations": 0}


class ResearchRecordingManager:
    """Single-owner manual/automatic research recording lifecycle manager."""

    def __init__(self, config: EmsConfig, devices: list[Any],
                 production_database: str, *,
                 adapter_factory: Callable[[], Any] | None = None,
                 event_sink: Callable[..., Any] | None = None,
                 runner_changed: Callable[[Any | None], None] | None = None,
                 error_changed: Callable[[str | None], None] | None = None):
        self.config = config
        self.devices = list(devices or ())
        self.device_by_id = {
            getattr(device, "id", None): device for device in self.devices
            if getattr(device, "id", None)
        }
        self.production_database = str(production_database)
        self.adapter_factory = adapter_factory or (
            lambda: ProductionMeasurementAdapter(self.production_database))
        self.event_sink = event_sink
        self.runner_changed = runner_changed
        self.error_changed = error_changed
        self._lock = threading.RLock()
        self._runner: ShadowRunner | None = None
        self._session_id: str | None = None
        self._started_at: str | None = None
        self._duration_s: float | None = None
        self._expires_at: datetime | None = None
        self._deadline_monotonic: float | None = None
        self._selected_devices: list[str] = []
        self._selected_strategies: dict[str, list[str]] = {}
        self._start_storage_total: int | None = None
        self._timer: threading.Timer | None = None
        self._state = "inactive" if self._recording_supported() else "disabled"
        self._last_session: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._last_transition: dict[str, Any] | None = None

    # ---- lifecycle state helpers ----------------------------------------
    def _recording_supported(self) -> bool:
        return bool(self.config is not None and
                    self.config.recording_supported)

    def _database_path(self) -> Path | None:
        value = getattr(self.config, "database", None)
        return Path(value) if value else None

    @property
    def active_session_ids(self) -> set[str]:
        with self._lock:
            if self._runner is not None:
                try:
                    return set(self._runner.active_session_ids)
                except Exception:
                    if self._session_id:
                        return {self._session_id}
            return set()

    def _notify_runner(self, runner: Any | None) -> None:
        if self.runner_changed is None:
            return
        try:
            self.runner_changed(runner)
        except Exception:
            pass

    def _notify_error(self, error: str | None) -> None:
        if self.error_changed is None:
            return
        try:
            self.error_changed(error)
        except Exception:
            pass

    def _emit(self, event_type: str, message: str, *, severity: str = "INFO",
              verification_status: str | None = None,
              session_id: str | None = None,
              metadata: Mapping[str, Any] | None = None) -> None:
        if self.event_sink is None:
            return
        try:
            self.event_sink(
                event_type=event_type,
                message=redact_text(message),
                category="system",
                severity=severity,
                source="EMS Research",
                provenance="application",
                verification_status=verification_status,
                session_id=session_id,
                metadata=dict(metadata or {}),
                details={},
            )
        except Exception:
            pass

    def _reconcile_orphans_locked(self) -> None:
        path = self._database_path()
        if path is None or not path.is_file():
            return
        store = EmsResearchStore(path)
        try:
            store.reconcile_orphaned_sessions(
                active_session_ids=set(), now=datetime.now(timezone.utc))
        finally:
            store.close()

    # ---- startup / selection validation ---------------------------------
    def startup(self) -> dict[str, Any]:
        """Apply configured startup behavior once when the service starts.

        Legacy/auto configurations start recording automatically; manual
        configurations stay inactive and never auto-resume after a restart.
        Unowned in-progress sessions from a prior process are reconciled to
        interrupted (never completed).
        """
        with self._lock:
            try:
                self._reconcile_orphans_locked()
            except Exception as exc:
                message = redact_text(f"{type(exc).__name__}: {exc}")
                self._last_error = f"orphan_reconcile_failed: {message}"
                self._state = "failed"
                self._notify_error(self._last_error)
                self._emit(
                    "ems_research_recording_failed",
                    "EMS research orphan-session reconciliation failed",
                    severity="ERROR", verification_status="failed",
                    metadata={"error_category": "orphan_reconcile_failed",
                              "error_message": message})
                return self._status_locked()
            if not self._recording_supported():
                self._state = "disabled"
                return self._status_locked()
            if self.config.recording_mode == "automatic":
                try:
                    self._start_locked(
                        devices=None, strategies=None, duration_s=None,
                        trigger="automatic_startup")
                except ResearchRecordingError:
                    # _start_locked recorded the explicit failure state/event.
                    pass
            else:
                if self._runner is None:
                    self._state = "inactive"
            return self._status_locked()

    def _validate_selection(self, devices: Any, strategies: Any
                            ) -> tuple[list[str], dict[str, list[str]]]:
        if not self._recording_supported():
            raise ResearchRecordingError(
                "recording_unavailable",
                "EMS research recording requires enabled=true, mode=shadow "
                "and a configured research database in the EMS configuration")
        configured = self.config.active_devices
        if not configured:
            raise ResearchRecordingError(
                "no_configured_devices",
                "No enabled configured EMS research devices are available")
        if devices is None:
            selected = sorted(configured)
        else:
            if not isinstance(devices, (list, tuple)) or not devices:
                raise ResearchRecordingError(
                    "invalid_devices",
                    "devices must be a non-empty list of configured device IDs")
            if any(not isinstance(item, str) or not item for item in devices):
                raise ResearchRecordingError(
                    "invalid_devices", "device IDs must be non-empty strings")
            if len(set(devices)) != len(devices):
                raise ResearchRecordingError(
                    "invalid_devices", "devices contains duplicate IDs")
            selected = list(devices)
            for device_id in selected:
                if device_id not in self.config.devices:
                    raise ResearchRecordingError(
                        "unknown_device",
                        f"Device {device_id!r} is not configured for EMS research")
                if device_id not in configured:
                    raise ResearchRecordingError(
                        "device_not_enabled",
                        f"Device {device_id!r} is disabled in EMS research configuration")
                if device_id not in self.device_by_id:
                    raise ResearchRecordingError(
                        "device_not_configured",
                        f"Device {device_id!r} is not configured in production settings")
        allowed_by_device = {
            device_id: list(self.config.devices[device_id].strategies)
            for device_id in selected
        }

        def validate_list(raw: Any, device_id: str) -> list[str]:
            if not isinstance(raw, (list, tuple)) or not raw:
                raise ResearchRecordingError(
                    "invalid_strategies",
                    f"strategies for {device_id!r} must be a non-empty list")
            if any(not isinstance(item, str) or not item for item in raw):
                raise ResearchRecordingError(
                    "invalid_strategies",
                    f"strategies for {device_id!r} must be non-empty strings")
            if len(set(raw)) != len(raw):
                raise ResearchRecordingError(
                    "invalid_strategies",
                    f"strategies for {device_id!r} contains duplicates")
            unknown = [item for item in raw if item not in EMS_STRATEGY_IDS]
            if unknown:
                raise ResearchRecordingError(
                    "unknown_strategy",
                    "Unknown EMS strategy: " + ", ".join(unknown))
            not_configured = [
                item for item in raw
                if item not in allowed_by_device[device_id]]
            if not_configured:
                raise ResearchRecordingError(
                    "strategy_not_configured",
                    f"Strategy not configured for {device_id!r}: " +
                    ", ".join(not_configured))
            return list(raw)

        chosen: dict[str, list[str]] = {}
        if strategies is None:
            for device_id in selected:
                chosen[device_id] = list(allowed_by_device[device_id])
        elif isinstance(strategies, Mapping):
            extra = sorted(set(strategies) - set(selected))
            if extra:
                raise ResearchRecordingError(
                    "invalid_strategies",
                    "strategies mapping references unselected device(s): " +
                    ", ".join(str(item) for item in extra))
            for device_id in selected:
                raw = strategies.get(device_id, allowed_by_device[device_id])
                chosen[device_id] = validate_list(raw, device_id)
        elif isinstance(strategies, (list, tuple)):
            normalized = validate_list(strategies, selected[0]) \
                if len(selected) == 1 else None
            if normalized is None:
                parsed = list(strategies)
                if not parsed or any(not isinstance(x, str) or not x
                                     for x in parsed) or len(set(parsed)) != len(parsed):
                    raise ResearchRecordingError(
                        "invalid_strategies",
                        "strategies must be a non-empty unique string list")
                for device_id in selected:
                    chosen[device_id] = validate_list(parsed, device_id)
            else:
                chosen[selected[0]] = normalized
        else:
            raise ResearchRecordingError(
                "invalid_strategies",
                "strategies must be a strategy list or a device-to-list mapping")
        return selected, chosen

    @staticmethod
    def _validate_duration(duration_s: Any) -> float | None:
        if duration_s is None:
            return None
        if isinstance(duration_s, bool) or not isinstance(
                duration_s, (int, float)) or not math.isfinite(float(duration_s)):
            raise ResearchRecordingError(
                "invalid_duration", "duration_s must be a finite positive number or null")
        value = float(duration_s)
        if value <= 0:
            raise ResearchRecordingError(
                "invalid_duration", "duration_s must be greater than 0")
        if value > MAX_RECORDING_DURATION_S:
            raise ResearchRecordingError(
                "invalid_duration",
                f"duration_s exceeds maximum bound of {int(MAX_RECORDING_DURATION_S)} seconds")
        return value

    # ---- start / stop / expiry ------------------------------------------
    def _start_locked(self, *, devices: Any, strategies: Any,
                      duration_s: Any, trigger: str) -> dict[str, Any]:
        if not self._recording_supported():
            self._state = "disabled" if not self._recording_supported() else self._state
            raise ResearchRecordingError(
                "recording_unavailable",
                "EMS research recording requires enabled=true, mode=shadow "
                "and a configured research database")
        if self._runner is not None or self._state == "stopping":
            raise ResearchRecordingError(
                "recording_already_active",
                "EMS research recording is already active")
        selected, chosen = self._validate_selection(devices, strategies)
        duration = self._validate_duration(duration_s)
        try:
            self._reconcile_orphans_locked()
        except Exception as exc:
            message = redact_text(f"{type(exc).__name__}: {exc}")
            self._last_error = f"orphan_reconcile_failed: {message}"
            self._state = "failed"
            self._notify_error(self._last_error)
            self._emit(
                "ems_research_recording_failed",
                "EMS research recording failed before start",
                severity="ERROR", verification_status="failed",
                metadata={"error_category": "orphan_reconcile_failed",
                          "error_message": message})
            raise ResearchRecordingError(
                "recording_start_failed", self._last_error) from exc
        scoped_devices = {
            device_id: EmsDeviceConfig(
                device_id, True, tuple(chosen[device_id]))
            for device_id in selected
        }
        scoped_config = replace(self.config, devices=scoped_devices)
        start_wall = datetime.now(timezone.utc)
        started_at = start_wall.isoformat()
        expires_at = (start_wall + timedelta(seconds=duration)
                      if duration is not None else None)
        session_metadata = {
            "recording_trigger": trigger,
            "recording_mode": self.config.recording_mode,
            "selected_devices": selected,
            "selected_strategies": chosen,
            "duration_s": duration,
            "expires_at": expires_at.isoformat() if expires_at else None,
        }
        runner = None
        # Baseline before the recording session opens its store/WAL so the
        # reported footprint change covers the whole recording lifecycle.
        storage_start = _storage_footprint(self.config.database)
        try:
            adapter = self.adapter_factory()
            runner = ShadowRunner(
                scoped_config,
                [self.device_by_id[device_id] for device_id in selected],
                self.production_database,
                adapter=adapter,
                store_path=self.config.database)
            session_id = runner.start(
                started_at=started_at, session_metadata=session_metadata)
        except Exception as exc:
            message = redact_text(f"{type(exc).__name__}: {exc}")
            if runner is not None:
                try:
                    runner.close(status="failed", reason="start_failed")
                except Exception:
                    pass
            self._last_error = f"recording_start_failed: {message}"
            self._state = "failed"
            self._notify_error(self._last_error)
            self._emit(
                "ems_research_recording_failed",
                "EMS research recording failed to start",
                severity="ERROR", verification_status="failed",
                metadata={
                    "error_category": "recording_start_failed",
                    "error_message": message,
                    "devices": selected,
                    "strategies": chosen,
                    "trigger": trigger,
                })
            raise ResearchRecordingError(
                "recording_start_failed", self._last_error) from exc
        self._runner = runner
        self._session_id = session_id
        self._started_at = started_at
        self._duration_s = duration
        self._expires_at = expires_at
        self._deadline_monotonic = (
            time.monotonic() + duration if duration is not None else None)
        self._selected_devices = list(selected)
        self._selected_strategies = {
            device_id: list(chosen[device_id]) for device_id in selected}
        self._start_storage_total = storage_start["database_total_bytes"]
        self._state = "recording"
        self._last_error = None
        self._last_transition = {
            "type": "started",
            "session_id": session_id,
            "at": started_at,
            "trigger": trigger,
        }
        if duration is not None:
            timer = threading.Timer(duration, self._on_duration_expired,
                                    args=(session_id,))
            timer.daemon = True
            self._timer = timer
            timer.start()
        self._notify_error(None)
        self._notify_runner(runner)
        self._emit(
            "ems_research_recording_started",
            f"EMS research recording started ({session_id})",
            severity="SUCCESS", verification_status="started",
            session_id=session_id,
            metadata={
                "trigger": trigger,
                "startup_recording_mode": self.config.recording_mode,
                "devices": list(selected),
                "strategies": {
                    device_id: list(chosen[device_id]) for device_id in selected},
                "duration_s": duration,
                "expires_at": expires_at.isoformat() if expires_at else None,
                "database_total_bytes": storage_start["database_total_bytes"],
            })
        return self._status_locked()

    def _on_duration_expired(self, session_id: str) -> None:
        try:
            with self._lock:
                if self._runner is None or self._session_id != session_id:
                    return
                self._stop_locked(reason="duration_expired",
                                  expected_session_id=session_id)
        except Exception:
            pass

    def start_recording(self, *, devices: Any = None, strategies: Any = None,
                        duration_s: Any = None,
                        trigger: str = "operator_start") -> dict[str, Any]:
        with self._lock:
            status = self._start_locked(
                devices=devices, strategies=strategies,
                duration_s=duration_s, trigger=trigger)
            status["changed"] = True
            return status

    def _stop_locked(self, *, reason: str, expected_session_id: str | None = None,
                     status: str = "completed") -> dict[str, Any]:
        if self._runner is None:
            payload = self._status_locked()
            payload["changed"] = False
            payload["reason"] = "not_recording"
            return payload
        if expected_session_id is not None and self._session_id != expected_session_id:
            payload = self._status_locked()
            payload["changed"] = False
            payload["reason"] = "session_mismatch"
            return payload
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.cancel()
        runner = self._runner
        session_id = self._session_id
        started_at = self._started_at
        duration_s = self._duration_s
        expires_at = self._expires_at
        selected_devices = list(self._selected_devices)
        selected_strategies = {
            device_id: list(values)
            for device_id, values in self._selected_strategies.items()}
        start_storage_total = self._start_storage_total
        self._state = "stopping"
        runner.request_stop()
        ended_at = iso_now()
        storage_end = _storage_footprint(self.config.database)
        storage_delta = (
            storage_end["database_total_bytes"] - start_storage_total
            if start_storage_total is not None else None)
        extra_summary = {
            "recording_mode": self.config.recording_mode,
            "selected_devices": selected_devices,
            "selected_strategies": selected_strategies,
            "duration_s": duration_s,
            "expires_at": expires_at.isoformat() if expires_at else None,
            "recording_start_footprint_bytes": start_storage_total,
            "recording_end_footprint_bytes": storage_end["database_total_bytes"],
            "recording_storage_delta_bytes": storage_delta,
            "stopped_reason": reason,
        }
        try:
            summary = runner.close(
                status=status, ended_at=ended_at, reason=reason,
                extra_summary=extra_summary)
        except Exception as exc:
            message = redact_text(f"{type(exc).__name__}: {exc}")
            self._runner = None
            self._session_id = None
            self._started_at = None
            self._duration_s = None
            self._expires_at = None
            self._deadline_monotonic = None
            self._selected_devices = []
            self._selected_strategies = {}
            self._start_storage_total = None
            self._last_error = f"recording_stop_failed: {message}"
            self._state = "failed"
            self._last_transition = {
                "type": "stop_failed", "session_id": session_id,
                "at": ended_at, "reason": reason,
            }
            self._notify_error(self._last_error)
            self._notify_runner(None)
            self._emit(
                "ems_research_recording_failed",
                f"EMS research recording failed to finalize session {session_id}",
                severity="ERROR", verification_status="failed",
                session_id=session_id,
                metadata={
                    "error_category": "recording_stop_failed",
                    "error_message": message,
                    "reason": reason,
                    "devices": selected_devices,
                })
            raise ResearchRecordingError(
                "recording_stop_failed", self._last_error) from exc
        summary = summary or {}
        counts = {
            "frames": int(summary.get("frames", 0) or 0),
            "decisions": int(summary.get("decisions", 0) or 0),
            "simulations": int(summary.get("simulations", 0) or 0),
        }
        storage_end = _storage_footprint(self.config.database)
        storage_delta = (
            storage_end["database_total_bytes"] - start_storage_total
            if start_storage_total is not None else None)
        session_record = {
            "session_id": session_id,
            "status": status,
            "stopped_reason": reason,
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_s": duration_s,
            "expires_at": expires_at.isoformat() if expires_at else None,
            "devices": selected_devices,
            "strategies": selected_strategies,
            "counts": counts,
            "average_frame_computational_ms": summary.get(
                "average_frame_computational_ms"),
            "recording_start_footprint_bytes": start_storage_total,
            "recording_end_footprint_bytes": storage_end["database_total_bytes"],
            "recording_storage_delta_bytes": storage_delta,
        }
        self._last_session = session_record
        self._runner = None
        self._session_id = None
        self._started_at = None
        self._duration_s = None
        self._expires_at = None
        self._deadline_monotonic = None
        self._selected_devices = []
        self._selected_strategies = {}
        self._start_storage_total = None
        self._state = "inactive"
        self._last_error = None
        self._last_transition = {
            "type": "stopped",
            "session_id": session_id,
            "at": ended_at,
            "reason": reason,
            "status": status,
        }
        self._notify_error(None)
        self._notify_runner(None)
        self._emit(
            "ems_research_recording_stopped",
            f"EMS research recording stopped ({reason}; session {session_id})",
            severity="SUCCESS" if status == "completed" else "WARNING",
            verification_status="stopped",
            session_id=session_id,
            metadata={
                "reason": reason,
                "session_status": status,
                "started_at": started_at,
                "ended_at": ended_at,
                "duration_s": duration_s,
                "expires_at": expires_at.isoformat() if expires_at else None,
                "devices": selected_devices,
                "strategies": selected_strategies,
                "counts": counts,
                "average_frame_computational_ms": summary.get(
                    "average_frame_computational_ms"),
                "recording_start_footprint_bytes": start_storage_total,
                "recording_end_footprint_bytes": storage_end["database_total_bytes"],
                "recording_storage_delta_bytes": storage_delta,
            })
        payload = self._status_locked()
        payload["changed"] = True
        return payload

    def stop_recording(self, *, reason: str = "manual_stop",
                       expected_session_id: str | None = None,
                       status: str = "completed") -> dict[str, Any]:
        with self._lock:
            return self._stop_locked(
                reason=reason, expected_session_id=expected_session_id,
                status=status)

    def shutdown(self) -> dict[str, Any]:
        """Gracefully finalize an active recording during service shutdown."""
        with self._lock:
            if self._runner is None:
                return self._status_locked()
        try:
            return self.stop_recording(reason="service_shutdown",
                                       status="completed")
        except ResearchRecordingError:
            return self.status_payload()

    # ---- retention (independent of active recording) --------------------
    def retention_should_run(self) -> bool:
        if self.config is None or not self.config.database:
            return False
        if self.config.enabled and self.config.effective_mode == "shadow":
            return True
        return Path(self.config.database).is_file()

    def prune(self, *, now: datetime | None = None,
              retention_hours: float | None = None) -> dict[str, int]:
        path = self._database_path()
        empty = {"sessions_deleted": 0, "sessions_preserved": 0,
                 "annotations_deleted": 0, "annotations_preserved": 0}
        if path is None or not path.is_file():
            return empty
        hours = (self.config.retention_hours if retention_hours is None
                 else retention_hours)
        active = self.active_session_ids
        store = EmsResearchStore(path)
        try:
            store.reconcile_orphaned_sessions(
                active_session_ids=active, now=now)
            result = store.prune_expired(
                hours, now=now, active_session_ids=active)
            return dict(result)
        finally:
            store.close()

    # ---- status payload --------------------------------------------------
    def _counts_from_runner(self) -> tuple[dict[str, int], float | None, dict[str, Any]]:
        if self._runner is None:
            return _empty_counts(), None, {}
        try:
            runner_status = self._runner.status_payload()
        except Exception:
            return _empty_counts(), None, {}
        totals = runner_status.get("totals") or {}
        counts = {
            "frames": int(totals.get("frames", 0) or 0),
            "decisions": int(totals.get("decisions", 0) or 0),
            "simulations": int(totals.get("simulations", 0) or 0),
        }
        return counts, runner_status.get("average_frame_computational_ms"), runner_status

    def _status_locked(self) -> dict[str, Any]:
        active = self._runner is not None
        snapshot = _storage_footprint(self.config.database)
        current_total = snapshot["database_total_bytes"]
        runner_status: dict[str, Any] = {}
        if active:
            counts, average_ms, runner_status = self._counts_from_runner()
            started_at = self._started_at
            ended_at = None
            duration_s = self._duration_s
            expires_at = (self._expires_at.isoformat()
                          if self._expires_at is not None else None)
            remaining_s = None
            if self._deadline_monotonic is not None:
                remaining_s = max(0.0, round(
                    self._deadline_monotonic - time.monotonic(), 3))
            session_id = self._session_id
            devices = list(self._selected_devices)
            strategies = {
                key: list(value)
                for key, value in self._selected_strategies.items()}
            stopped_reason = None
            session_status = "recording"
            start_total = self._start_storage_total
            end_total = current_total if start_total is not None else None
            storage_delta = (
                current_total - start_total
                if start_total is not None else None)
        else:
            last = self._last_session or {}
            counts = dict(last.get("counts") or _empty_counts())
            average_ms = last.get("average_frame_computational_ms")
            started_at = last.get("started_at")
            ended_at = last.get("ended_at")
            duration_s = last.get("duration_s")
            expires_at = last.get("expires_at")
            remaining_s = None
            session_id = last.get("session_id")
            devices = list(last.get("devices") or [])
            strategies = {
                key: list(value)
                for key, value in (last.get("strategies") or {}).items()}
            stopped_reason = last.get("stopped_reason")
            session_status = last.get("status") if last else None
            start_total = last.get("recording_start_footprint_bytes")
            end_total = last.get("recording_end_footprint_bytes")
            storage_delta = last.get("recording_storage_delta_bytes")
        storage = {
            **snapshot,
            "recording_start_footprint_bytes": start_total,
            "recording_current_footprint_bytes": (
                end_total if not active and end_total is not None else
                (current_total if start_total is not None else None)),
            "recording_storage_delta_bytes": storage_delta,
            "filesystem": _filesystem_capacity(self.config.database),
            "logical_recording_data": {
                "frames": int(counts.get("frames", 0) or 0),
                "decisions": int(counts.get("decisions", 0) or 0),
                "simulations": int(counts.get("simulations", 0) or 0),
                "payload_bytes": None,
                "payload_bytes_status": (
                    "not_measured_without_scanning_stored_rows"),
                "basis": (
                    "logical record counts generated by the recording runner; "
                    "byte-level logical payload size is not calculated because "
                    "it would require scanning stored evidence"),
            },
            "measurement_basis": (
                "total EMS database filesystem footprint = SQLite main + WAL + "
                "SHM; footprint change includes connection/WAL/checkpoint/page-"
                "reuse effects and is not exact session payload size"),
        }
        if active:
            storage["recording_current_footprint_bytes"] = current_total
        state = self._state
        if not self._recording_supported() and not active:
            state = "disabled"
        return {
            "contract": RECORDING_CONTRACT,
            "research_only": True,
            "shadow_only": True,
            "physical_control": False,
            "physical_write_capability": False,
            "control_authority": "none / shadow mode — no physical control",
            "configured": bool(self.config and self.config.recording_supported),
            "configuration_enabled": bool(self.config and self.config.enabled),
            "mode": (self.config.effective_mode if self.config else "disabled"),
            "startup_recording_mode": (
                self.config.recording_mode if self.config else "manual"),
            "retention_hours": (
                self.config.retention_hours if self.config else None),
            "retention_independent_of_recording": True,
            "database_available": bool(
                self._database_path() is not None and
                self._database_path().is_file()),
            "state": state,
            "recording": active,
            "recording_active": active,
            "session_id": session_id,
            "session_status": session_status,
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_s": duration_s,
            "expires_at": expires_at,
            "remaining_s": remaining_s,
            "stopped_reason": stopped_reason,
            "devices": devices,
            "strategies": strategies,
            "counts": counts,
            "average_frame_computational_ms": average_ms,
            "storage": storage,
            "last_session": (
                dict(self._last_session) if self._last_session else None),
            "last_transition": (
                dict(self._last_transition) if self._last_transition else None),
            "last_error": self._last_error,
            "runner": runner_status,
            "max_recording_duration_s": MAX_RECORDING_DURATION_S,
            "note": (
                "Shadow-only research recording; no measurement acquisition, "
                "physical control, inverter command or acquisition scheduling "
                "change is performed."),
        }

    def status_payload(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()
