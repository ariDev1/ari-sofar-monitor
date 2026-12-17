"""Control-readiness and restricted interactive control API.

Physical read-only readiness routes remain GET-only.  The interactive routes
expose session request, proposal editing, command review, apply/restore
preparation and event markers; they never transmit a physical Modbus command
while the execution prerequisites remain unresolved.
"""
from __future__ import annotations

import asyncio

from aiohttp import web

from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.web.keys import RUNTIME
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.interactive import control_events as _control_events


def _runtime(request):
    return request.app[RUNTIME]


def _device(request):
    device_id = request.match_info.get("device_id", request.query.get("device"))
    device = next((d for d in _runtime(request).settings.devices
                   if d.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


def _manager(request):
    return _runtime(request).interactive_control


async def _json_object(request):
    if not request.can_read_body:
        return {}
    try:
        body = await request.json()
    except Exception as exc:
        raise web.HTTPBadRequest(text="Invalid JSON request body") from exc
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Request body must be a JSON object")
    return body


def _readiness_payload(runtime, device) -> dict:
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    adapter = ProductionMeasurementAdapter(runtime.queries)
    frame = adapter.frame_for_device(device, now=iso_now(),
                                     validation_options=options)
    evidence = read_persisted_control_evidence(runtime.queries.path, device.id)
    ownership_status = ("monitoring_acquisition_active"
                        if getattr(runtime, "ownership", None) is not None
                        else "not_established")
    report = evaluate_control_readiness(
        frame,
        policy=DEFAULT_FRESHNESS_POLICY,
        device=device, transport=getattr(device, "transport", None),
        firmware=getattr(device, "firmware", None),
        capability_evidence=evidence.get("capability_evidence") or {},
        operator_authorization=None,
        ownership_status=ownership_status,
        configuration_readback=evidence.get("configuration_readback") or {},
        watchdog_status={"status": "unverified",
                         "physical_verification": False},
        restoration_plan_status={
            "status": "not_prepared",
            "note": "read-only readiness endpoint does not capture a live snapshot"},
        required_measurements=(
            "pcc_active_power_total_w", "battery_power_w",
            "battery_voltage_v", "battery_current_a", "battery_soc_pct",
            "battery_temperature_c", "dc_bus_voltage_v",
            "inverter_operating_state", "energy_management_mode",
            "fault_indicators"))
    payload = report.to_dict()
    payload.update({
        "contract": "ems_control_readiness_v1",
        "configuration_readback_evidence": evidence.get("configuration_readback") or {},
        "capability_evidence_provenance": evidence.get("provenance") or {},
        "persisted_evidence_read_only": True,
    })
    return payload


async def control_readiness(request):
    return web.json_response(await asyncio.to_thread(
        _readiness_payload, _runtime(request), _device(request)))


async def control_state(request):
    device = _device(request)
    return web.json_response(await asyncio.to_thread(
        _manager(request).state, device.id))


async def control_session_start(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).request_session, device.id, body)
    return web.json_response(result)


async def control_propose(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).propose, device.id, body)
    return web.json_response(result)


async def control_review(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).review, device.id, body)
    return web.json_response(result)


async def control_apply(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).apply, device.id, body)
    return web.json_response(result)


async def control_restore(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).restore, device.id, body)
    return web.json_response(result)


async def control_session_end(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).end_session, device.id, body)
    return web.json_response(result)


async def control_authorization_create(request):
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).create_physical_authorization, device.id, body)
    return web.json_response(result)


async def control_authorization_revoke(request):
    device = _device(request)
    result = await asyncio.to_thread(
        _manager(request).revoke_physical_authorization, device.id)
    return web.json_response(result)


async def control_restoration_authorization(request):
    """Explicit on-site renewal bound to the active immutable restoration snapshot."""
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).create_restoration_authorization, device.id, body)
    return web.json_response(result)


async def control_reconcile_restoration(request):
    device = _device(request)
    result = await asyncio.to_thread(
        _manager(request).reconcile_restored_session, device.id)
    return web.json_response(result)


async def control_preflight_verification(request):
    """Read-only: acquire fresh telemetry and evaluate preflight, never write."""
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).verify_control_preflight, device.id, body)
    return web.json_response(result)


async def control_observation_acquisition(request):
    """Read-only: start/stop bounded sustained control acquisition, never write."""
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).observation_acquisition, device.id, body)
    return web.json_response(result)


async def control_research_envelope(request):
    """Update bounded experimental grid-import criteria inside an active session."""
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).update_research_envelope, device.id, body)
    return web.json_response(result)


def _events_payload(runtime, device_id, *, start, end, limit):
    return _control_events(runtime, device_id, start=start, end=end,
                           limit=limit)


async def device_control_events(request):
    runtime = _runtime(request)
    device = _device(request)
    start = request.query.get("start")
    end = request.query.get("end")
    for value, label in ((start, "start"), (end, "end")):
        if value is not None and parse_timestamp(value) is None:
            raise web.HTTPBadRequest(
                text=f"{label} requires timezone-qualified ISO-8601")
    if start and end and parse_timestamp(start) > parse_timestamp(end):
        raise web.HTTPBadRequest(text="start must not exceed end")
    try:
        limit = max(1, min(int(request.query.get("limit", 500)), 1000))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid limit") from exc
    return web.json_response(await asyncio.to_thread(
        _events_payload, runtime, device.id, start=start, end=end, limit=limit))


def register_control_routes(app):
    app.router.add_get("/api/v1/ems/devices/{device_id}/control-readiness",
                       control_readiness)
    app.router.add_get("/api/v1/control/readiness/{device_id}",
                       control_readiness)
    app.router.add_get("/api/v1/ems/devices/{device_id}/control",
                       control_state)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/session",
                        control_session_start)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/propose",
                        control_propose)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/review",
                        control_review)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/apply",
                        control_apply)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/restore",
                        control_restore)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/session/end",
                        control_session_end)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/authorization",
                        control_authorization_create)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/authorization/revoke",
        control_authorization_revoke)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/authorization/restore",
        control_restoration_authorization)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/reconcile",
        control_reconcile_restoration)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/preflight-verification",
        control_preflight_verification)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/observation-acquisition",
        control_observation_acquisition)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/research-envelope",
        control_research_envelope)
    app.router.add_get("/api/v1/devices/{device_id}/control-events",
                       device_control_events)
