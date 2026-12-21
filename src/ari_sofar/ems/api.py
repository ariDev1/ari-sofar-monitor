"""EMS research API: read-only history/status plus software-only recording lifecycle."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web

from ..web.keys import RUNTIME
from .config import EMS_STRATEGY_IDS
from .emonio import build_emonio_source
from .models import iso_now, parse_timestamp
from .recording import (RECORDING_CONTRACT, ResearchRecordingError)
from .reporting import (analyze_event_window, compact_history_points,
                        comparison_report, frame_metrics, history_points)
from .store import EmsResearchStore


def _runtime(request):
    return request.app[RUNTIME]


def _time(value: str):
    parsed = parse_timestamp(value)
    if parsed is None:
        raise web.HTTPBadRequest(
            text="Timestamps require timezone-qualified ISO-8601")
    return parsed


def _range(request):
    end = _time(request.query["end"]) if "end" in request.query else datetime.now(timezone.utc)
    start = _time(request.query["start"]) if "start" in request.query else end - timedelta(minutes=10)
    if start > end:
        raise web.HTTPBadRequest(text="start must not exceed end")
    if end - start > timedelta(days=7):
        raise web.HTTPBadRequest(text="EMS research windows are limited to 7 days per query")
    return start.isoformat(), end.isoformat()


def _device(request, name="device_id"):
    device_id = request.match_info.get(name, request.query.get("device"))
    device = next((d for d in _runtime(request).settings.devices
                   if d.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


def _store_available(runtime) -> str | None:
    config = getattr(runtime, "ems_config", None)
    path = getattr(config, "database", None) if config else None
    if not path or not Path(path).is_file():
        return None
    return path


def _with_readonly_store(runtime, callback, default):
    path = _store_available(runtime)
    if not path:
        return default
    try:
        store = EmsResearchStore(path, readonly=True)
    except Exception:
        return default
    try:
        return callback(store)
    finally:
        store.close()


def _status_payload(runtime) -> dict:
    config = getattr(runtime, "ems_config", None)
    if config is None:
        return {
            "research_only": True, "shadow_only": True,
            "physical_control": False, "physical_write_capability": False,
            "control_authority": "none", "enabled": False, "mode": "disabled",
            "configured_mode": "disabled", "active_devices": {},
            "database_available": False,
            "note": "EMS research subsystem not configured/disabled by default",
        }
    active_devices = {
        device_id: {"enabled": device.enabled,
                    "strategies": list(device.strategies)}
        for device_id, device in config.devices.items()}

    def read_store(store):
        counts = store.counts()
        latest = {}
        for device_id in active_devices:
            frame = store.latest_frame(device_id)
            latest[device_id] = {
                "latest_frame_at": frame["reference_time"] if frame else None,
                "latest_validation_status": frame["validation_status"] if frame else None,
            }
        return {"counts": counts, "latest": latest}

    store_info = _with_readonly_store(runtime, read_store, {
        "counts": {}, "latest": {
            device_id: {"latest_frame_at": None, "latest_validation_status": None}
            for device_id in active_devices}})
    runner = getattr(runtime, "ems_runner", None)
    runner_status = runner.status_payload() if runner is not None else {}
    recorder = getattr(runtime, "ems_recording", None)
    recording_status = (recorder.status_payload()
                        if recorder is not None else None)
    return {
        "research_only": True, "shadow_only": True,
        "physical_control": False, "physical_write_capability": False,
        "control_authority": "none",
        "enabled": bool(config.enabled),
        "mode": config.effective_mode,
        "configured_mode": config.mode,
        "decision_interval_s": config.decision_interval_s,
        "retention_hours": config.retention_hours,
        "active_devices": active_devices,
        "limits": config.limits_for_output(),
        "validation": config.validation_for_output(),
        "database_available": _store_available(runtime) is not None,
        "database_counts": store_info["counts"],
        "latest_frames": store_info["latest"],
        "runner_running": runner is not None,
        "runner": runner_status,
        "runner_error": getattr(runtime, "ems_error", None),
        "recording": recording_status,
        "startup_recording_mode": (
            getattr(config, "recording_mode", "automatic")
            if config is not None else None),
        "emonio": (runner_status.get("emonio") if runner_status else {
            "enabled": bool(getattr(getattr(config, "emonio", None),
                                    "enabled", False)),
            "source": ("emonio_viewer_live_api"
                        if getattr(getattr(config, "emonio", None),
                                   "viewer_url", None)
                        else "emonio_viewer_live_recording"),
            "source_type": ("viewer_api"
                             if getattr(getattr(config, "emonio", None),
                                        "viewer_url", None)
                             else "recording_csv"),
            "read_only_source": True,
            "read_only_file_feed": not bool(
                getattr(getattr(config, "emonio", None), "viewer_url", None)),
            "competing_transport_created": False,
        }),
        "regulation": (runner_status.get("regulation") if runner_status else {
            "contract": "ems_supervised_regulation_v1",
            "physical_control": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "config": (config.regulation.to_dict()
                       if getattr(config, "regulation", None) else None),
        }),
        "note": ("Read-only/hypothetical EMS research. Shadow mode has no "
                 "physical control or Modbus write capability."),
    }


def _compact_latest_decision(decision: dict) -> dict:
    item = {key: value for key, value in decision.items()
            if key not in ("input_measurements", "diagnostic")}
    if "limitations" in item:
        item["limitations"] = list(item["limitations"])[:8]
    return item


def _available_strategies(config, device_id: str) -> list[str]:
    if config is not None and device_id in config.devices:
        configured = list(config.devices[device_id].strategies)
        if configured:
            return configured
    return sorted(EMS_STRATEGY_IDS)


def _strategy_selection(config, device_id: str, strategy_id: str | None
                        ) -> tuple[str | None, list[str]]:
    """Validate the optional EMS strategy selector for one device."""
    available = _available_strategies(config, device_id)
    if strategy_id is None or strategy_id == "":
        return None, available
    if strategy_id not in EMS_STRATEGY_IDS:
        raise ValueError(f"Unknown EMS strategy {strategy_id!r}")
    if config is not None and device_id in config.devices and \
            strategy_id not in config.devices[device_id].strategies:
        raise ValueError(
            f"EMS strategy {strategy_id!r} is not configured for device {device_id!r}")
    return strategy_id, available


def _latest_payload(runtime, device, config, *, compact: bool = False,
                    strategy_id: str | None = None) -> dict:
    device_id = device.id
    selected_strategy, available_strategies = _strategy_selection(
        config, device_id, strategy_id)
    strategy_ids = ([selected_strategy] if selected_strategy is not None else
                    list(config.devices[device_id].strategies)
                    if config and device_id in config.devices else [])
    noise_threshold = 10.0
    if config and strategy_ids:
        phase_cfg = config.strategy_config("phase_aware_research")
        if "noise_threshold_w" in phase_cfg:
            noise_threshold = float(phase_cfg["noise_threshold_w"])

    def read_store(store):
        frame_record = store.latest_frame(device_id)
        decisions = (store.latest_decisions(device_id, strategy_ids=strategy_ids)
                     if strategy_ids else store.latest_decisions(device_id))
        frame = frame_record["frame"] if frame_record else None
        metrics = frame_metrics(frame, noise_threshold_w=noise_threshold) if frame else None
        if compact and frame is not None:
            frame = {
                key: frame.get(key) for key in (
                    "device_id", "device_name", "source", "cycle_id",
                    "cycle_started_at", "cycle_completed_at", "generated_at",
                    "reference_time", "timing", "validation",
                    "capabilities", "metadata")
            }
        if compact:
            decisions = [_compact_latest_decision(item) for item in decisions]
        return {
            "frame_record": ({key: value for key, value in frame_record.items()
                              if key != "frame"} if frame_record else None),
            "frame": frame,
            "metrics": metrics,
            "decisions": decisions,
        }

    empty = {"frame_record": None, "frame": None, "metrics": None, "decisions": []}
    data = _with_readonly_store(runtime, read_store, empty)
    return {
        "research_only": True, "shadow_only": True,
        "physical_control": False, "physical_write_capability": False,
        "control_authority": "none / shadow mode — no physical control",
        "enabled": bool(config and config.enabled),
        "mode": config.effective_mode if config else "disabled",
        "device_id": device_id, "device_name": device.name,
        "decision_interval_s": config.decision_interval_s if config else None,
        "active_strategies": strategy_ids,
        "available_strategies": available_strategies,
        "selected_strategy": selected_strategy,
        "database_available": _store_available(runtime) is not None,
        **data,
        "note": ("Actual normalized measurements and hypothetical shadow "
                 "targets are shown separately; no command is transmitted."),
    }


def _history_payload(runtime, device, config, start, end, limit, strategy_id,
                     *, compact: bool = False,
                     after_frame_id: int | None = None) -> dict:
    noise_threshold = 10.0
    if config:
        phase_cfg = config.strategy_config("phase_aware_research")
        if "noise_threshold_w" in phase_cfg:
            noise_threshold = float(phase_cfg["noise_threshold_w"])
    selected_strategy, available_strategies = _strategy_selection(
        config, device.id, strategy_id)
    if selected_strategy is not None:
        strategy_ids = [selected_strategy]
    elif config and device.id in config.devices:
        strategy_ids = list(config.devices[device.id].strategies)
    else:
        strategy_ids = None

    def read_store(store):
        if compact:
            return compact_history_points(
                store, device.id, start=start, end=end, limit=limit,
                noise_threshold_w=noise_threshold, strategy_ids=strategy_ids,
                after_frame_id=after_frame_id)
        result = history_points(store, device.id, start=start, end=end,
                                limit=limit, noise_threshold_w=noise_threshold)
        if strategy_ids is not None:
            allowed = set(strategy_ids)
            for point in result["points"]:
                point["decisions"] = [item for item in point["decisions"]
                                      if item["strategy_id"] in allowed]
        return result

    default = {"device_id": device.id, "start": start, "end": end,
               "point_count": 0, "points": [],
               "note": "EMS research database unavailable or no stored frames"}
    data = _with_readonly_store(runtime, read_store, default)
    return {
        "research_only": True, "shadow_only": True,
        "physical_control": False,
        "enabled": bool(config and config.enabled),
        "mode": config.effective_mode if config else "disabled",
        "available_strategies": available_strategies,
        "selected_strategy": selected_strategy,
        **data,
    }


def _comparison_payload(runtime, device_a, device_b, start, end) -> dict:
    config = getattr(runtime, "ems_config", None)
    noise_threshold = 10.0
    if config:
        phase_cfg = config.strategy_config("phase_aware_research")
        if "noise_threshold_w" in phase_cfg:
            noise_threshold = float(phase_cfg["noise_threshold_w"])

    def read_store(store):
        return comparison_report(store, device_a, device_b, start=start,
                                 end=end, noise_threshold_w=noise_threshold,
                                 save=False)

    default = {
        "research_only": True, "shadow_only": True, "physical_control": False,
        "causality_claim": "none; descriptive comparison only",
        "device_a": device_a, "device_b": device_b, "start": start, "end": end,
        "devices": {}, "metrics": {}, "limitations": ["ems_research_database_unavailable"],
    }
    data = _with_readonly_store(runtime, read_store, default)
    return {"enabled": bool(config and config.enabled),
            "mode": config.effective_mode if config else "disabled", **data}


async def ems_status(request):
    return web.json_response(await asyncio.to_thread(_status_payload, _runtime(request)))


def _emonio_live_payload(runtime) -> dict:
    config = getattr(runtime, "ems_config", None)
    emonio_config = getattr(config, "emonio", None) if config else None
    if emonio_config is None or not emonio_config.enabled:
        metadata = {
            "source": None,
            "source_type": None,
            "status": "disabled",
            "enabled": False,
            "fresh": False,
            "independent_measurement_source": True,
            "not_sofare_measurement": True,
            "physical_control": False,
            "read_only_source": True,
            "competing_transport_created": False,
            "error": "Emonio live source is disabled in the EMS configuration",
        }
        return {
            "contract": "emonio_live_viewer_feed_v1",
            "research_only": True,
            "physical_control": False,
            "physical_write_capability": False,
            "independent_measurement_source": True,
            "not_sofare_measurement": True,
            "enabled": False,
            "configured_source": emonio_config.to_dict().get("source_type")
            if emonio_config is not None else None,
            "status": "disabled",
            "fresh": False,
            "metadata": metadata,
            "channels": {},
            "viewer_derived": {},
            "phase_mapping": {},
            "phase_alignment": [],
            "provenance": {},
            "note": ("Read-only independent Emonio feed disabled; no Emonio "
                     "Viewer, Modbus/TCP or file access is performed by EMS."),
        }
    runner = getattr(runtime, "ems_runner", None)
    source = getattr(runner, "emonio_source", None) if runner is not None else None
    if source is None:
        source = build_emonio_source(emonio_config)
    result = source.read(now=iso_now())
    history = getattr(runtime, "emonio_live_history", None)
    if history is not None:
        try:
            history.record(result, recorded_at=iso_now())
        except Exception:
            pass
    metadata = dict(result.get("metadata") or result.get("status") or {})
    return {
        "contract": "emonio_live_viewer_feed_v1",
        "research_only": True,
        "physical_control": False,
        "physical_write_capability": False,
        "independent_measurement_source": True,
        "not_sofare_measurement": True,
        "enabled": True,
        "configured_source": ("viewer_api" if emonio_config.viewer_url
                               else "recording_csv"),
        "status": metadata.get("status"),
        "fresh": bool(metadata.get("fresh")),
        "metadata": metadata,
        "channels": result.get("channels") or {},
        "viewer_derived": (result.get("viewer_derived") or
                            metadata.get("viewer_derived") or {}),
        "phase_mapping": metadata.get("phase_mapping") or {},
        "phase_alignment": metadata.get("phase_alignment") or [],
        "provenance": metadata.get("provenance") or {
            "source": metadata.get("source"),
            "source_type": metadata.get("source_type"),
            "read_only_http_get_only": metadata.get(
                "read_only_http_get_only"),
            "competing_transport_created": False,
        },
        "note": ("Independent Emonio measurement feed only; values and signs "
                 "are preserved separately from SOFAR measurements and never "
                 "merged into SOFAR PCC or control."),
    }


def _fresh_regulation_evaluation(runtime, device, reg_config) -> dict:
    """Evaluate an advisory proposal on demand without storing or writing."""
    from ari_sofar.ems.adapter import ProductionMeasurementAdapter
    from ari_sofar.ems.regulation import SupervisedRegulationEngine
    config = getattr(runtime, "ems_config", None)
    emonio_config = getattr(config, "emonio", None) if config else None
    source = None
    if emonio_config is not None and emonio_config.enabled:
        source = build_emonio_source(emonio_config)
    extras = {}
    emonio_metadata = None
    now = iso_now()
    if source is not None:
        live = source.read(now=now)
        extras = dict(live.get("channels") or {})
        emonio_metadata = dict(live.get("metadata") or {})
    options = (config.validation.validation_options() if config else {})
    adapter = ProductionMeasurementAdapter(runtime.queries)
    frame = adapter.frame_for_device(
        device, now=now, extras=extras or None, validation_options=options)
    if emonio_metadata is not None:
        frame.metadata["independent_emonio"] = emonio_metadata
        frame.capabilities["independent_emonio"] = {
            "available": emonio_metadata.get("status") == "available",
            "fresh": bool(emonio_metadata.get("fresh")),
            "status": emonio_metadata.get("status"),
            "source": emonio_metadata.get("source"),
            "source_type": emonio_metadata.get("source_type"),
            "not_sofare_measurement": True,
            "record_timestamp": emonio_metadata.get("record_timestamp"),
            "age_s": emonio_metadata.get("age_s"),
        }
    limits = config.limits.to_dict() if config else {}
    result = SupervisedRegulationEngine(reg_config).evaluate(
        frame, limits=limits, timestamp=frame.reference_time)
    result["on_demand_read_only_evaluation"] = True
    result["not_persisted_by_inspection"] = True
    return result


def _disabled_regulation_result(config) -> dict:
    reg_config = getattr(config, "regulation", None) if config else None
    return {
        "contract": "ems_supervised_regulation_v1",
        "supervised": True,
        "configured_enabled": False,
        "enabled": False,
        "mode": getattr(reg_config, "mode", "proposal_only"),
        "status": "disabled",
        "blockers": ["regulation_disabled"],
        "proposal": None,
        "physical_transmission": False,
        "physical_write_capability": False,
        "requires_existing_control_authorization": True,
        "control_path": "existing_authorized_interactive_control_review_apply_restore",
        "automatic_physical_execution": False,
        "requires_operator_transfer": True,
    }


def _supervised_regulation_payload(runtime, device) -> dict:
    config = getattr(runtime, "ems_config", None)
    reg_config = getattr(config, "regulation", None) if config else None
    config_payload = reg_config.to_dict() if reg_config is not None else None
    service = getattr(runtime, "supervised_regulation", None)
    if service is not None:
        evaluation = service.evaluate_device(device)
        service_status = service.status_payload(device.id)
    else:
        if reg_config is not None and reg_config.enabled:
            try:
                evaluation = _fresh_regulation_evaluation(runtime, device, reg_config)
            except Exception as exc:  # noqa: BLE001
                evaluation = {
                    **_disabled_regulation_result(config),
                    "configured_enabled": True,
                    "status": "blocked",
                    "blockers": ["frame_unusable"],
                    "evaluation_error": f"{type(exc).__name__}: {exc}",
                    "on_demand_read_only_evaluation": True,
                    "not_persisted_by_inspection": True,
                }
            evaluation["on_demand_read_only_evaluation"] = True
            evaluation["not_persisted_by_inspection"] = True
        else:
            evaluation = _disabled_regulation_result(config)
        service_status = {}
    enabled = bool(reg_config is not None and reg_config.enabled)
    evaluation = dict(evaluation or {})
    if not enabled:
        evaluation["status"] = "disabled"
        evaluation.setdefault("blockers", ["regulation_disabled"])
    evaluation_source = ("disabled_configuration" if not enabled else
                         "supervised_regulation_service"
                         if service is not None else
                         "on_demand_read_only_evaluation")

    def read_store(store):
        record = store.latest_frame(device.id)
        if not record:
            return None
        frame = record.get("frame") or {}
        metadata = frame.get("metadata") or {}
        return {
            "latest_frame_at": (record.get("reference_time") or
                                frame.get("reference_time")),
            "latest_frame_record": {
                key: value for key, value in record.items() if key != "frame"},
            "supervised_regulation": metadata.get("supervised_regulation"),
            "independent_emonio": metadata.get("independent_emonio"),
        }

    stored = _with_readonly_store(runtime, read_store, None)
    runner = getattr(runtime, "ems_runner", None)
    emonio_status = (service_status.get("last_emonio_status")
                     if isinstance(service_status, Mapping) else None)
    if emonio_status is None and runner is not None:
        emonio_status = getattr(runner, "last_emonio_status", None)
    if emonio_status is None:
        emonio_status = evaluation.get("independent_emonio")
    return {
        "contract": "ems_supervised_regulation_inspection_v1",
        "research_only": True,
        "shadow_only": True,
        "physical_control": False,
        "physical_transmission": False,
        "physical_write_capability": False,
        "automatic_physical_execution": False,
        "requires_existing_control_authorization": True,
        "requires_operator_transfer": True,
        "control_path": ("existing_authorized_interactive_control_"
                         "review_apply_restore"),
        "device_id": device.id,
        "device_name": device.name,
        "enabled": enabled,
        "configured_enabled": enabled,
        "mode": getattr(reg_config, "mode", "proposal_only"),
        "config": (service_status.get("config") or config_payload),
        "engine_running": (service is not None and bool(enabled)) or
                          (getattr(runner, "regulation_engine", None) is not None),
        "evaluation_source": evaluation_source,
        "evaluation_count": service_status.get("evaluation_count", 0),
        "evaluation_interval_s": service_status.get(
            "evaluation_interval_s",
            getattr(reg_config, "evaluation_interval_s", 2.0)),
        "evaluation_history": service_status.get("evaluation_history", []),
        "transfer_count": service_status.get("transfer_count", 0),
        "last_transfer": service_status.get("last_transfer"),
        "closed_loop": evaluation.get("closed_loop") or {
            "contract": "ems_supervised_closed_loop_v1",
            "mode": getattr(reg_config, "mode", "proposal_only"),
            "automatic_physical_execution": False,
            "requires_operator_transfer": True,
            "requires_existing_control_authorization": True,
            "uses_existing_commissioned_commands": True,
            "supported_existing_scopes": ["energy_storage_mode", "passive_schedule"],
            "evaluation_interval_s": getattr(reg_config, "evaluation_interval_s", 2.0),
        },
        "last_evaluation": evaluation,
        "latest_stored_frame": stored,
        "last_emonio_status": (dict(emonio_status)
                                if isinstance(emonio_status, Mapping) else None),
        "note": ("Advisory proposals only. Closed-loop preparation never "
                 "auto-executes or transmits. Only an explicit operator transfer "
                 "may copy an eligible proposal into the existing guarded control "
                 "session's proposed values; authorization, review, preflight, "
                 "gateway, readback and restoration remain mandatory."),
    }


async def emonio_live(request):
    runtime = _runtime(request)
    return web.json_response(await asyncio.to_thread(_emonio_live_payload, runtime))

def _emonio_history_payload(runtime, request) -> dict:
    config = getattr(runtime, "ems_config", None)
    emonio_config = getattr(config, "emonio", None) if config else None
    enabled = bool(emonio_config is not None and emonio_config.enabled)
    now = datetime.now(timezone.utc)
    end_raw = request.query.get("end")
    start_raw = request.query.get("start")
    end = parse_timestamp(end_raw) if end_raw else now
    if end_raw and end is None:
        raise ValueError("end must be timezone-qualified ISO-8601")
    start = parse_timestamp(start_raw) if start_raw else end - timedelta(seconds=120)
    if start_raw and start is None:
        raise ValueError("start must be timezone-qualified ISO-8601")
    if start > end:
        raise ValueError("start must not exceed end")
    if end - start > timedelta(hours=2):
        raise ValueError("Emonio live history window is limited to 2 hours")
    channel_raw = request.query.get("channels")
    channels = None
    if channel_raw:
        channels = [item.strip() for item in channel_raw.split(",") if item.strip()]
        if len(channels) > 60:
            raise ValueError("at most 60 Emonio channels may be requested")
        if any(not item.startswith("emonio_") for item in channels):
            raise ValueError("channels must be normalized emonio_* channel names")
    history = getattr(runtime, "emonio_live_history", None)

    def query():
        if history is None:
            return {"metadata": {}, "series": {}, "channels": [],
                    "sample_count": 0, "available_sample_count": 0,
                    "last_recorded_at": None}
        return history.query(start=start.isoformat(), end=end.isoformat(),
                             channels=channels)

    data = query()
    if enabled and history is not None and data.get("available_sample_count") == 0:
        try:
            source = build_emonio_source(emonio_config)
            result = source.read(now=iso_now())
            history.record(result, recorded_at=iso_now())
            data = query()
        except Exception:
            pass
    metadata = dict(data.get("metadata") or {})
    if not metadata:
        metadata = {"status": "not_sampled", "fresh": False}
    metadata.setdefault("source", "emonio_viewer_live_api")
    metadata.setdefault("source_type", "viewer_api" if enabled else None)
    metadata.setdefault("independent_measurement_source", True)
    metadata.setdefault("not_sofare_measurement", True)
    if emonio_config is not None:
        metadata.setdefault("device_id", emonio_config.device_id)
        metadata.setdefault("measurement_location",
                            emonio_config.measurement_location)
        metadata.setdefault("phase_mapping", dict(emonio_config.phase_mapping))
        metadata.setdefault("sign_conventions", dict(emonio_config.sign_conventions))
        metadata.setdefault("synchronization_uncertainty_s",
                            emonio_config.synchronization_uncertainty_s)
        metadata.setdefault("max_age_s", emonio_config.max_age_s)
    status = "disabled" if not enabled else metadata.get("status", "not_sampled")
    if not enabled:
        metadata["status"] = "disabled"
        metadata["fresh"] = False
        metadata["error"] = "Emonio live source is disabled in the EMS configuration"
    return {
        "contract": "emonio_live_history_v1",
        "research_only": True,
        "physical_control": False,
        "physical_write_capability": False,
        "independent_measurement_source": True,
        "not_sofare_measurement": True,
        "enabled": enabled,
        "configured_source": ("viewer_api" if enabled and
                               getattr(emonio_config, "viewer_url", None)
                               else "recording_csv" if enabled else None),
        "status": status,
        "fresh": bool(metadata.get("fresh")) if enabled else False,
        "metadata": metadata,
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "sample_count": data.get("sample_count", 0),
        "available_sample_count": data.get("available_sample_count", 0),
        "last_recorded_at": data.get("last_recorded_at"),
        "channels": data.get("channels") or [],
        "series": data.get("series") or {},
        "note": ("Bounded in-memory live independent Emonio Viewer history; "
                 "fresh samples only are appended, gaps and stale/unavailable "
                 "status are preserved, and values are never merged into SOFAR "
                 "measurements. Oldest samples expire with the live buffer/range."),
    }


async def emonio_history(request):
    runtime = _runtime(request)
    try:
        return web.json_response(await asyncio.to_thread(
            _emonio_history_payload, runtime, request))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc


async def ems_supervised_regulation(request):
    runtime = _runtime(request)
    device = _device(request)
    return web.json_response(await asyncio.to_thread(
        _supervised_regulation_payload, runtime, device))


async def ems_supervised_regulation_transfer(request):
    runtime = _runtime(request)
    device = _device(request)
    body = await _recording_json_object(request)
    if body:
        raise web.HTTPBadRequest(
            text="Advisory transfer accepts an empty JSON object only")
    service = getattr(runtime, "supervised_regulation", None)
    if service is not None:
        evaluation = await asyncio.to_thread(service.evaluate_device, device)
    else:
        config = getattr(runtime, "ems_config", None)
        reg_config = getattr(config, "regulation", None) if config else None
        if reg_config is None or not reg_config.enabled:
            evaluation = _disabled_regulation_result(config)
        else:
            evaluation = await asyncio.to_thread(
                _fresh_regulation_evaluation, runtime, device, reg_config)
    evaluation = dict(evaluation or {})
    if evaluation.get("status") != "proposal_ready":
        return web.json_response({
            "contract": "ems_supervised_regulation_transfer_v1",
            "request_status": "failure",
            "error_category": "advisory_not_ready",
            "error_message": "No eligible advisory proposal is ready to transfer",
            "blockers": list(evaluation.get("blockers") or []),
            "transferred": False,
            "physical_transmission": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "last_evaluation": evaluation,
        }, status=409)
    proposal = evaluation.get("proposal") or {}
    if not proposal.get("change_requested"):
        return web.json_response({
            "contract": "ems_supervised_regulation_transfer_v1",
            "request_status": "failure",
            "error_category": "advisory_no_change",
            "error_message": ("Advisory proposal requests no change within the "
                              "configured deadband"),
            "transferred": False,
            "physical_transmission": False,
            "physical_write_capability": False,
            "proposal": proposal,
        }, status=409)
    proposal_body = evaluation.get("control_proposal_body") or {}
    values = proposal_body.get("values") if isinstance(proposal_body, Mapping) else None
    if not isinstance(values, Mapping) or not values:
        return web.json_response({
            "contract": "ems_supervised_regulation_transfer_v1",
            "request_status": "failure",
            "error_category": "advisory_body_missing",
            "error_message": "Prepared proposal body is missing",
            "transferred": False,
            "physical_transmission": False,
            "physical_write_capability": False,
        }, status=409)
    manager = getattr(runtime, "interactive_control", None)
    if manager is None:
        raise web.HTTPServiceUnavailable(text="Interactive control unavailable")
    result = await asyncio.to_thread(manager.propose, device.id,
                                     {"values": dict(values)})
    success = result.get("request_status") == "success"
    if service is not None:
        try:
            await asyncio.to_thread(service.record_transfer, device.id,
                                    evaluation, result, success=success)
        except Exception:
            pass
    if not success:
        return web.json_response({
            "contract": "ems_supervised_regulation_transfer_v1",
            "request_status": "failure",
            "error_category": result.get("error_category") or "proposal_refused",
            "error_message": result.get("error_message") or
                "Existing guarded control workflow refused the proposal",
            "blockers": list(result.get("errors") or []),
            "transferred": False,
            "physical_transmission": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "requires_review_apply": True,
            "evaluation_sequence": evaluation.get("evaluation_sequence"),
        }, status=409)
    return web.json_response({
        "contract": "ems_supervised_regulation_transfer_v1",
        "request_status": "success",
        "transferred": True,
        "physical_transmission": False,
        "physical_write_capability": False,
        "automatic_physical_execution": False,
        "requires_existing_control_authorization": True,
        "requires_review_apply": True,
        "changed_values": result.get("changed_values") or {},
        "proposed_values": result.get("proposed_values") or {},
        "advisory_values": dict(values),
        "evaluation_sequence": evaluation.get("evaluation_sequence"),
        "note": ("Advisory values were copied into the existing guarded control "
                 "session proposed values only. No review, apply or transmission "
                 "occurred; review/apply/restore remain explicit manual actions."),
    })


async def ems_latest(request):
    runtime = _runtime(request)
    device = _device(request)
    config = getattr(runtime, "ems_config", None)
    compact = request.query.get("compact", "").lower() in ("1", "true", "yes")
    strategy_id = request.query.get("strategy")
    try:
        _strategy_selection(config, device.id, strategy_id)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response(await asyncio.to_thread(
        _latest_payload, runtime, device, config, compact=compact,
        strategy_id=strategy_id))


async def ems_history(request):
    runtime = _runtime(request)
    device = _device(request)
    config = getattr(runtime, "ems_config", None)
    start, end = _range(request)
    try:
        limit = max(1, min(int(request.query.get("limit", 300)), 2000))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid limit") from exc
    strategy_id = request.query.get("strategy")
    try:
        _strategy_selection(config, device.id, strategy_id)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    detail = request.query.get("detail", "").lower()
    compact = request.query.get("compact")
    if compact is not None:
        compact = compact.lower() in ("1", "true", "yes")
    else:
        compact = detail == "compact"
    after_frame_id = request.query.get("after_frame_id")
    if after_frame_id is not None:
        try:
            after_frame_id = int(after_frame_id)
            if after_frame_id < 0:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise web.HTTPBadRequest(text="Invalid after_frame_id") from exc
    return web.json_response(await asyncio.to_thread(
        _history_payload, runtime, device, config, start, end, limit,
        strategy_id, compact=compact, after_frame_id=after_frame_id))


async def ems_comparison(request):
    runtime = _runtime(request)
    device_a = request.query.get("device_a") or request.query.get("device")
    device_b = request.query.get("device_b")
    configured = {d.id for d in runtime.settings.devices}
    if not device_a or not device_b:
        raise web.HTTPBadRequest(text="device_a and device_b are required")
    if device_a not in configured or device_b not in configured:
        raise web.HTTPNotFound(text="Unknown comparison device")
    start = _time(request.query["start"]).isoformat() if "start" in request.query else None
    end = _time(request.query["end"]).isoformat() if "end" in request.query else None
    if start and end and _time(start) > _time(end):
        raise web.HTTPBadRequest(text="start must not exceed end")
    return web.json_response(await asyncio.to_thread(
        _comparison_payload, runtime, device_a, device_b, start, end))


async def ems_annotations(request):
    runtime = _runtime(request)
    device = _device(request)
    config = getattr(runtime, "ems_config", None)

    def read_store(store):
        return store.annotations(device.id, limit=200)

    items = _with_readonly_store(runtime, read_store, [])
    return web.json_response({
        "research_only": True, "shadow_only": True,
        "physical_control": False,
        "enabled": bool(config and config.enabled),
        "device_id": device.id, "annotations": items})


async def ems_event_analysis(request):
    runtime = _runtime(request)
    try:
        annotation_id = int(request.match_info["annotation_id"])
        pre = float(request.query.get("pre_seconds", 60.0))
        post = float(request.query.get("post_seconds", 120.0))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid event analysis parameters") from exc
    if pre < 0 or post < 0 or pre > 86400 or post > 86400:
        raise web.HTTPBadRequest(text="pre/post seconds must be 0..86400")

    def read_store(store):
        try:
            return analyze_event_window(store, annotation_id, pre_seconds=pre,
                                        post_seconds=post)
        except ValueError:
            return None

    result = _with_readonly_store(runtime, read_store, None)
    if result is None:
        raise web.HTTPNotFound(text="Unknown EMS annotation or research store")
    return web.json_response(result)


async def _recording_json_object(request):
    if not request.can_read_body:
        return {}
    try:
        body = await request.json()
    except Exception as exc:
        raise web.HTTPBadRequest(text="Invalid JSON request body") from exc
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="JSON object required")
    return body


def _recording_manager(request):
    runtime = _runtime(request)
    manager = getattr(runtime, "ems_recording", None)
    if manager is None:
        raise web.HTTPServiceUnavailable(
            text="EMS research recording lifecycle unavailable")
    return manager


def _recording_error_status(category: str) -> int:
    if category in (
            "recording_already_active", "recording_unavailable",
            "unknown_device", "device_not_enabled", "device_not_configured",
            "no_configured_devices"):
        return 409
    if category in (
            "invalid_devices", "invalid_strategies", "invalid_duration",
            "unknown_strategy", "strategy_not_configured"):
        return 400
    return 500


async def ems_recording_status(request):
    manager = _recording_manager(request)
    return web.json_response(await asyncio.to_thread(manager.status_payload))


async def ems_recording_sessions(request):
    runtime = _runtime(request)
    try:
        limit = max(1, min(int(request.query.get("limit", 25)), 50))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid limit") from exc

    def read_store(store):
        return store.sessions(limit)

    sessions = _with_readonly_store(runtime, read_store, [])
    return web.json_response({
        "research_only": True, "shadow_only": True,
        "physical_control": False,
        "database_available": _store_available(runtime) is not None,
        "limit": limit,
        "sessions": sessions,
    })


async def ems_recording_start(request):
    manager = _recording_manager(request)
    body = await _recording_json_object(request)
    allowed = {"devices", "strategies", "duration_s", "duration_seconds"}
    unknown = sorted(set(body) - allowed)
    if unknown:
        return web.json_response({
            "contract": RECORDING_CONTRACT,
            "request_status": "failure",
            "error_category": "invalid_request",
            "error_message": "Unknown field(s): " + ", ".join(unknown),
        }, status=400)
    if "duration_s" in body and "duration_seconds" in body:
        return web.json_response({
            "contract": RECORDING_CONTRACT,
            "request_status": "failure",
            "error_category": "invalid_request",
            "error_message": "Specify only one of duration_s or duration_seconds",
        }, status=400)
    duration = body.get("duration_s", body.get("duration_seconds"))
    try:
        result = await asyncio.to_thread(
            manager.start_recording,
            devices=body.get("devices"),
            strategies=body.get("strategies"),
            duration_s=duration,
            trigger="operator_start")
    except ResearchRecordingError as exc:
        return web.json_response({
            "contract": RECORDING_CONTRACT,
            "request_status": "failure",
            "error_category": exc.category,
            "error_message": exc.message,
        }, status=_recording_error_status(exc.category))
    return web.json_response({
        "contract": RECORDING_CONTRACT,
        "request_status": "success",
        **result,
    })


async def ems_recording_stop(request):
    manager = _recording_manager(request)
    body = await _recording_json_object(request)
    if body:
        return web.json_response({
            "contract": RECORDING_CONTRACT,
            "request_status": "failure",
            "error_category": "invalid_request",
            "error_message": "Stop recording accepts an empty JSON object only",
        }, status=400)
    try:
        result = await asyncio.to_thread(
            manager.stop_recording, reason="manual_stop", status="completed")
    except ResearchRecordingError as exc:
        return web.json_response({
            "contract": RECORDING_CONTRACT,
            "request_status": "failure",
            "error_category": exc.category,
            "error_message": exc.message,
        }, status=_recording_error_status(exc.category))
    return web.json_response({
        "contract": RECORDING_CONTRACT,
        "request_status": "success",
        **result,
    })


def register_ems_routes(app):
    app.router.add_get("/api/v1/emonio/live", emonio_live)
    app.router.add_get("/api/v1/emonio/history", emonio_history)
    app.router.add_get("/api/v1/ems/status", ems_status)
    app.router.add_get("/api/v1/ems/recording", ems_recording_status)
    app.router.add_get("/api/v1/ems/recording/sessions", ems_recording_sessions)
    app.router.add_post("/api/v1/ems/recording/start", ems_recording_start)
    app.router.add_post("/api/v1/ems/recording/stop", ems_recording_stop)
    app.router.add_get("/api/v1/ems/devices/{device_id}/latest", ems_latest)
    app.router.add_get(
        "/api/v1/ems/devices/{device_id}/supervised-regulation",
        ems_supervised_regulation)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/supervised-regulation/transfer",
        ems_supervised_regulation_transfer)
    app.router.add_get("/api/v1/ems/devices/{device_id}/history", ems_history)
    app.router.add_get("/api/v1/ems/devices/{device_id}/annotations", ems_annotations)
    app.router.add_get("/api/v1/ems/comparison", ems_comparison)
    app.router.add_get("/api/v1/ems/events/{annotation_id}/analysis", ems_event_analysis)
