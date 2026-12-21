"""Shadow-mode EMS orchestration.

Consumes already-acquired persisted measurement cycles; never opens a device
transport, never requests additional Modbus reads and never writes to an
inverter. Results go only to the separate EMS research database.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Mapping

from .adapter import MeasurementSourceAdapter, ProductionMeasurementAdapter
from .config import EmsConfig, validate_ems_database_separation, validate_ems_devices
from .emonio import build_emonio_source, EMONIO_LIVE_SOURCE
from .models import iso_now
from .regulation import SupervisedRegulationEngine
from .reporting import frame_metrics
from .simulator import SimulatedPassiveController
from .store import (EmsResearchStore, store_maintenance_lock,
                    unregister_active_session)
from .strategies import StrategyEngine


class ShadowRunner:
    def __init__(self, config: EmsConfig, devices: list[Any],
                 production_database: str, *,
                 adapter: MeasurementSourceAdapter | None = None,
                 ems_store: EmsResearchStore | None = None,
                 store_path: str | None = None):
        if config.effective_mode != "shadow":
            raise ValueError("ShadowRunner requires enabled shadow mode; physical control is unsupported")
        validate_ems_database_separation(config, production_database)
        validate_ems_devices(config, [device.id for device in devices])
        self.config = config
        self.device_by_id = {device.id: device for device in devices}
        self.active_device_ids = sorted(config.active_devices)
        if not self.active_device_ids:
            raise ValueError("No enabled EMS device configured")
        self.production_database = str(production_database)
        self.adapter = adapter or ProductionMeasurementAdapter(production_database)
        self.store_path = store_path or config.database
        self.store = ems_store
        self.owns_store = ems_store is None
        if self.store is None:
            if not self.store_path:
                raise ValueError("EMS research database path is required")
            self.store = EmsResearchStore(self.store_path)
        self.engine = StrategyEngine()
        self.emonio_source = None
        self.last_emonio_status: dict[str, Any] | None = None
        emonio_config = getattr(config, "emonio", None)
        if emonio_config is not None and emonio_config.enabled:
            self.emonio_source = build_emonio_source(emonio_config)
        from .regulation import SupervisedRegulationConfig
        self.regulation_engine = SupervisedRegulationEngine(
            getattr(config, "regulation", None) or SupervisedRegulationConfig())
        self.simulators = {
            device_id: SimulatedPassiveController(passive_mode_supported=True)
            for device_id in self.active_device_ids}
        self.previous_states: dict[str, dict[str, dict[str, Any]]] = {
            device_id: {} for device_id in self.active_device_ids}
        self.last_cycle_by_device: dict[str, str | None] = {}
        self.last_evaluate_monotonic: dict[str, float | None] = {}
        self.session_id: str | None = None
        self._started_at: str | None = None
        self.summary = {
            "frames": 0, "decisions": 0, "simulations": 0,
            "constraint_adjusted": 0, "rejected": 0,
            "unavailable_or_analysis_only": 0,
            "computational_ms_total": 0.0, "max_frame_computational_ms": 0.0,
            "skipped_duplicate_cycle": 0, "skipped_interval": 0,
        }
        self._lock = threading.RLock()
        self._closed = False
        self._stop_event = threading.Event()

    @property
    def active_session_ids(self) -> set[str]:
        with self._lock:
            if self.session_id and not self._closed:
                return {str(self.session_id)}
            return set()

    def request_stop(self) -> None:
        self._stop_event.set()

    def start(self, *, started_at: str | None = None,
              session_metadata: Mapping[str, Any] | None = None) -> str:
        with self._lock:
            if self._closed or self._stop_event.is_set():
                raise RuntimeError("ShadowRunner is closed")
            if self.session_id is not None:
                return self.session_id
            self._started_at = started_at or iso_now()
            session_config = {
                "enabled": True, "mode": "shadow",
                "decision_interval_s": self.config.decision_interval_s,
                "limits": self.config.limits_for_output(),
                "validation": self.config.validation_for_output(),
                "strategies": {device_id: list(
                    self.config.devices[device_id].strategies)
                    for device_id in self.active_device_ids},
                "shadow_only": True,
                "physical_control": False,
                "additional_acquisition": False,
                "recording_mode": getattr(
                    self.config, "recording_mode", "automatic"),
                "emonio_live_source": {
                    "enabled": self.emonio_source is not None,
                    "source": (getattr(self.emonio_source, "source_id",
                                        EMONIO_LIVE_SOURCE)
                               if self.emonio_source else None),
                    "source_type": (
                        "viewer_api" if self.emonio_source is not None and
                        not getattr(self.emonio_source, "read_only_file_feed", True)
                        else "recording_csv" if self.emonio_source else None),
                    "independent_measurement_source": True,
                },
                "supervised_regulation": self.regulation_engine.config.to_dict(),
            }
            if session_metadata:
                for key, value in dict(session_metadata).items():
                    session_config.setdefault(key, value)
            with store_maintenance_lock():
                self.session_id = self.store.begin_session(
                    kind="shadow", mode="shadow",
                    devices=[{"device_id": device_id,
                              "device_name": self.device_by_id[device_id].name,
                              "identity": {
                                  "model": getattr(self.device_by_id[device_id], "model", ""),
                                  "firmware": getattr(self.device_by_id[device_id], "firmware", ""),
                                  "catalogue": getattr(self.device_by_id[device_id], "catalogue", ""),
                              }}
                             for device_id in self.active_device_ids],
                    config=session_config,
                    source_label="production_measurements",
                    started_at=self._started_at,
                    notes=("Shadow mode consumes persisted acquisition cycles only; "
                           "no physical control command path exists"),
                    claim_ownership=True)
            return self.session_id

    def evaluate_device(self, device_id: str, *, now: str | None = None,
                        clock=time.monotonic, force: bool = False,
                        extras: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
        """Evaluate one already-acquired cycle for one device, if due."""
        if self.config.effective_mode != "shadow":
            raise ValueError("Shadow evaluation requires enabled shadow mode")
        if device_id not in self.device_by_id or device_id not in self.active_device_ids:
            raise ValueError(f"Device {device_id!r} is not enabled for EMS shadow mode")
        if self._closed or self._stop_event.is_set():
            return {"device_id": device_id, "skipped": True,
                    "reason": "recording_stopped"}
        device = self.device_by_id[device_id]
        started = time.perf_counter()
        started_clock = clock()
        reference_now = now or iso_now()
        frame_extras = dict(extras or {})
        emonio_metadata = None
        if self.emonio_source is not None:
            live_emonio = self.emonio_source.read(now=reference_now)
            for key, value in (live_emonio.get("channels") or {}).items():
                frame_extras.setdefault(key, dict(value))
            emonio_metadata = dict(live_emonio.get("metadata") or {})
            self.last_emonio_status = emonio_metadata
        frame = self.adapter.frame_for_device(
            device, now=reference_now,
            extras=frame_extras if frame_extras else None,
            validation_options=self.config.validation.validation_options())
        if emonio_metadata is not None:
            frame.metadata["independent_emonio"] = emonio_metadata
            frame.capabilities["independent_emonio"] = {
                "available": emonio_metadata.get("status") == "available",
                "fresh": bool(emonio_metadata.get("fresh")),
                "status": emonio_metadata.get("status"),
                "source": (emonio_metadata.get("source") or
                            getattr(self.emonio_source, "source_id",
                                    EMONIO_LIVE_SOURCE)),
                "source_type": emonio_metadata.get("source_type"),
                "not_sofare_measurement": True,
                "record_timestamp": emonio_metadata.get("record_timestamp"),
                "age_s": emonio_metadata.get("age_s"),
            }
        check_time = clock()
        with self._lock:
            if self._closed or self._stop_event.is_set():
                return {"device_id": device_id, "skipped": True,
                        "reason": "recording_stopped"}
            if not force and frame.cycle_id is not None and \
                    self.last_cycle_by_device.get(device_id) == frame.cycle_id:
                self.summary["skipped_duplicate_cycle"] += 1
                return {"device_id": device_id, "skipped": True,
                        "reason": "cycle_already_evaluated",
                        "cycle_id": frame.cycle_id}
            if not force:
                previous = self.last_evaluate_monotonic.get(device_id)
                if (previous is not None and
                        check_time - previous < self.config.decision_interval_s):
                    self.summary["skipped_interval"] += 1
                    return {"device_id": device_id, "skipped": True,
                            "reason": "decision_interval_not_elapsed"}
            if self.session_id is None:
                self.start()
            strategy_ids = list(self.config.devices[device_id].strategies)
            configs = {sid: self.config.strategy_config(sid) for sid in strategy_ids}
            validated_list, next_states = self.engine.run(
                frame, strategy_ids, self.config.limits, configs,
                previous_states=self.previous_states.get(device_id, {}),
                timestamp=frame.reference_time, measure_timing=True)
            self.previous_states[device_id] = {
                **self.previous_states.get(device_id, {}), **next_states}
            regulation_result = None
            if self.regulation_engine.config.enabled:
                regulation_result = self.regulation_engine.evaluate(
                    frame, limits=self.config.limits.to_dict(),
                    now_monotonic=clock(), timestamp=frame.reference_time)
                frame.metadata["supervised_regulation"] = regulation_result
            computational_ms = (time.perf_counter() - started) * 1000.0
            frame_id = self.store.add_frame(
                self.session_id, frame, computational_ms=round(computational_ms, 4))
            simulator = self.simulators[device_id]
            decision_ids = []
            stored_decisions = []
            for validated in validated_list:
                simulation = None
                if validated.effective_target is not None:
                    simulation = simulator.apply(validated)
                decision_id = self.store.add_decision(
                    self.session_id, frame_id, validated,
                    simulation=simulation, created_at=frame.reference_time)
                decision_ids.append(decision_id)
                stored_decisions.append({
                    "decision_id": decision_id,
                    **validated.to_dict(),
                    "simulation": simulation.to_dict() if simulation else None,
                })
                if simulation is not None:
                    self.summary["simulations"] += 1
                if validated.constraint.status == "constraint_adjusted":
                    self.summary["constraint_adjusted"] += 1
                elif validated.constraint.status == "rejected":
                    self.summary["rejected"] += 1
                elif validated.decision.validity_status in (
                        "unavailable", "analysis_only"):
                    self.summary["unavailable_or_analysis_only"] += 1
            self.summary["frames"] += 1
            self.summary["decisions"] += len(validated_list)
            self.summary["computational_ms_total"] += computational_ms
            self.summary["max_frame_computational_ms"] = max(
                self.summary["max_frame_computational_ms"], computational_ms)
            self.last_cycle_by_device[device_id] = frame.cycle_id
            # Measure the decision interval from evaluation start rather than
            # after persistence, so normal ~1 s acquisition cycles are not
            # skipped simply because EMS write time is added to each interval.
            self.last_evaluate_monotonic[device_id] = started_clock
            return {
                "device_id": device_id, "skipped": False,
                "session_id": self.session_id, "frame_id": frame_id,
                "cycle_id": frame.cycle_id, "cycle_completed_at": frame.cycle_completed_at,
                "validation_status": frame.validation.status if frame.validation else None,
                "computational_ms": round(computational_ms, 4),
                "metrics": frame_metrics(frame),
                "decisions": stored_decisions,
                "decision_ids": decision_ids,
                "supervised_regulation": regulation_result,
            }

    def prune(self, *, now=None) -> dict[str, int]:
        with self._lock:
            active = self.active_session_ids
            self.store.reconcile_orphaned_sessions(
                active_session_ids=active, now=now)
            return self.store.prune_expired(
                self.config.retention_hours, now=now,
                active_session_ids=active)

    def close(self, *, status: str = "completed",
              ended_at: str | None = None, reason: str | None = None,
              extra_summary: Mapping[str, Any] | None = None
              ) -> dict[str, Any] | None:
        self._stop_event.set()
        with self._lock:
            if self._closed:
                return None
            summary = None
            try:
                if self.session_id is not None:
                    summary = {
                        **self.summary,
                        "average_frame_computational_ms": (
                            round(self.summary["computational_ms_total"] /
                                  self.summary["frames"], 4)
                            if self.summary["frames"] else None),
                        "shadow_only": True, "physical_control": False,
                    }
                    if reason is not None:
                        summary["stopped_reason"] = reason
                    if extra_summary:
                        summary.update(dict(extra_summary))
                    self.store.finish_session(
                        self.session_id, status=status,
                        ended_at=ended_at or iso_now(), summary=summary,
                        computational_ms=round(
                            self.summary["computational_ms_total"], 4))
            finally:
                if self.session_id is not None:
                    unregister_active_session(self.store.path, self.session_id)
                if self.owns_store:
                    self.store.close()
                self._closed = True
            return summary

    def status_payload(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.config.enabled,
                "mode": self.config.effective_mode,
                "configured_mode": self.config.mode,
                "shadow_only": True,
                "physical_control": False,
                "physical_write_capability": False,
                "decision_interval_s": self.config.decision_interval_s,
                "retention_hours": self.config.retention_hours,
                "database_available": bool(self.store_path),
                "active_devices": list(self.active_device_ids),
                "session_id": self.session_id,
                "started_at": self._started_at,
                "stopping": self._stop_event.is_set(),
                "totals": dict(self.summary),
                "average_frame_computational_ms": (
                    round(self.summary["computational_ms_total"] /
                          self.summary["frames"], 4)
                    if self.summary["frames"] else None),
                "limits": self.config.limits_for_output(),
                "emonio": {
                    "enabled": self.emonio_source is not None,
                    "source": ((self.last_emonio_status or {}).get("source") or
                                (getattr(self.emonio_source, "source_id",
                                         EMONIO_LIVE_SOURCE)
                                 if self.emonio_source else None)),
                    "source_type": ((self.last_emonio_status or {}).get(
                        "source_type") or
                        ("viewer_api" if self.emonio_source is not None and
                         not getattr(self.emonio_source,
                                     "read_only_file_feed", True)
                         else "recording_csv" if self.emonio_source else None)),
                    "independent_measurement_source": True,
                    "read_only_source": True,
                    "read_only_file_feed": bool(
                        self.emonio_source is not None and
                        getattr(self.emonio_source,
                                "read_only_file_feed", False)),
                    "competing_transport_created": False,
                    "last_status": dict(self.last_emonio_status)
                    if self.last_emonio_status else None,
                },
                "regulation": self.regulation_engine.status_payload(),
            }
