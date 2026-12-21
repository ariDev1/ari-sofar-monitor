"""EMS research API: read-only history/status plus software-only recording lifecycle."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web

from ..web.keys import RUNTIME
from .config import EMS_STRATEGY_IDS
from .models import parse_timestamp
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
            "source": "emonio_viewer_live_recording",
            "read_only_file_feed": True,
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
    app.router.add_get("/api/v1/ems/status", ems_status)
    app.router.add_get("/api/v1/ems/recording", ems_recording_status)
    app.router.add_get("/api/v1/ems/recording/sessions", ems_recording_sessions)
    app.router.add_post("/api/v1/ems/recording/start", ems_recording_start)
    app.router.add_post("/api/v1/ems/recording/stop", ems_recording_stop)
    app.router.add_get("/api/v1/ems/devices/{device_id}/latest", ems_latest)
    app.router.add_get("/api/v1/ems/devices/{device_id}/history", ems_history)
    app.router.add_get("/api/v1/ems/devices/{device_id}/annotations", ems_annotations)
    app.router.add_get("/api/v1/ems/comparison", ems_comparison)
    app.router.add_get("/api/v1/ems/events/{annotation_id}/analysis", ems_event_analysis)
