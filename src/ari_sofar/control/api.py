"""GET-only control-readiness API (read-only; no physical command endpoints)."""
from __future__ import annotations

import asyncio

from aiohttp import web

from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now
from ari_sofar.web.keys import RUNTIME
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.readiness import evaluate_control_readiness


def _runtime(request):
    return request.app[RUNTIME]


def _device(request):
    device_id = request.match_info.get("device_id", request.query.get("device"))
    device = next((d for d in _runtime(request).settings.devices
                   if d.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


def _readiness_payload(runtime, device) -> dict:
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    adapter = ProductionMeasurementAdapter(runtime.queries)
    frame = adapter.frame_for_device(device, now=iso_now(),
                                     validation_options=options)
    evidence = read_persisted_control_evidence(runtime.queries.path, device.id)
    # Readiness is computed against persisted production evidence only. The
    # normal monitor owns the acquisition channel; a future control session
    # must arrange a coordinated exclusive handover (always blocked here).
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
        restoration_plan_status={"status": "not_prepared",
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


def register_control_routes(app):
    app.router.add_get("/api/v1/ems/devices/{device_id}/control-readiness",
                       control_readiness)
    app.router.add_get("/api/v1/control/readiness/{device_id}",
                       control_readiness)
