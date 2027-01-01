"""Versioned read-only HTTP API. No physical device commands are exposed."""
import asyncio
from datetime import datetime, timedelta, timezone
import queue
import threading
from typing import Any, Mapping

from aiohttp import web
from ari_sofar import __version__
from ari_sofar.battery import (configured_capacity_estimate,
                               decode_served_pack,
                               inferred_nominal_capacity)
from ari_sofar.acquisition_control import AcquisitionControlError
from ari_sofar.bms_telemetry import (
    BMS_LOCAL_HISTORY_CHANNELS, BMS_SCALING_DECODER_VERSION,
    field_metadata as bms_field_metadata,
    raw_integer as bms_raw_integer, resolve_profile as resolve_bms_profile,
    scale_for_field as bms_scale_for_field,
    scale_legacy_sample_value as bms_scale_legacy_sample_value,
)
from ari_sofar.devices import (RETENTION_HOURS,
                                active_communication_interface,
                                configured_interfaces)
from ari_sofar.diagnostics import CONTROL_HISTORY_FIELDS, HISTORY_FIELDS
from ari_sofar.retention import (RetentionConfirmationRequired,
                                 RetentionError)
from .capability import ac_capability, internal_status, load_capability
from .keys import RUNTIME
# Repository-root research catalogue. Installed deployments may not ship it;
# comparison then reports only stored definitions rather than inventing one.
AUXILIARY_COMPARISON_CATALOGUE = (
    "registers/sofar_g3_aux_122_candidate3.toml")
# Bounded HTTP export policy. Ordinary interactive exports default to ten
# minutes; 24 hours covers a full day of evidence while limiting a single
# browser/API stream. Longer research archives use the existing CLI export.
HTTP_EXPORT_MAX_HOURS = 24
HTTP_EXPORT_MAX_DURATION = timedelta(hours=HTTP_EXPORT_MAX_HOURS)
EXPORT_CHUNK_BYTES = 64 * 1024
EXPORT_QUEUE_CHUNKS = 4
HTTP_EXPORT_MAX_CONCURRENT = 4
_EXPORT_DONE = object()


def _runtime(request):
    return request.app[RUNTIME]


def _device(request):
    device_id = request.match_info.get("device_id", request.query.get("device"))
    device = next((d for d in _runtime(request).settings.devices if d.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


def _meter(request):
    meter_id = request.match_info.get("meter_id", request.query.get("meter_id"))
    meter = next((m for m in _runtime(request).meters if m.meter_id == meter_id), None)
    if meter is None:
        raise web.HTTPNotFound(text="Unknown meter")
    catalogue = _runtime(request).meter_catalogues.get(meter_id)
    if catalogue is None:
        raise web.HTTPNotFound(text="Meter catalogue unavailable")
    return meter, catalogue


async def _meter_status(request, meter, catalogue):
    runtime = _runtime(request)
    queries = runtime.meter_queries
    status = (await asyncio.to_thread(queries.status, meter.meter_id)
              if queries is not None else
              {"sessions": 0, "observations": 0, "frames": 0, "exchanges": 0,
               "latest_session": None, "latest_observation_at": None,
               "synthetic": False})
    return {
        **meter.public_identity(),
        "catalogue": {"id": catalogue.id, "version": catalogue.version},
        "installation_known": any(d.id == meter.installation_id
                                  for d in runtime.settings.devices),
        "data": status,
        "passive_receive_only": True,
        "transmit_capability": "absent",
        "note": ("Configured passive meter source. The web service never opens a "
                 "meter interface or starts acquisition."),
    }


def _time(value):
    if not value:
        raise web.HTTPBadRequest(text="start and end UTC timestamps are required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        return parsed.astimezone(timezone.utc)
    except ValueError as exc:
        raise web.HTTPBadRequest(text="Invalid timestamp (UTC offset required)") from exc


def _range(request):
    end = _time(request.query["end"]) if "end" in request.query else datetime.now(timezone.utc)
    start = _time(request.query["start"]) if "start" in request.query else end - timedelta(minutes=10)
    if start > end:
        raise web.HTTPBadRequest(text="start must not exceed end")
    return start.isoformat(), end.isoformat()


def _bounded_int(value, name, maximum, minimum=0):
    try:
        result = int(value)
    except (ValueError, TypeError) as exc:
        raise web.HTTPBadRequest(text=f"Invalid {name}") from exc
    if not minimum <= result <= maximum:
        raise web.HTTPBadRequest(text=f"{name} must be {minimum}..{maximum}")
    return result


async def _query(request, method, *args):
    return await asyncio.to_thread(getattr(_runtime(request).queries, method), *args)


async def _meter_query(request, method, *args):
    return await asyncio.to_thread(getattr(_runtime(request).meter_queries, method),
                                   *args)


def _input_summary(observation):
    return {"value": observation["value"], "unit": observation.get("unit"),
            "register": observation["register"],
            "observed_at": observation["observed_at"],
            "snapshot_id": observation.get("snapshot_id"),
            "raw_words": observation.get("raw_words"),
            "catalogue_id": observation.get("catalogue_id"),
            "catalogue_version": observation.get("catalogue_version"),
            "decoder_version": observation.get("decoder_version"),
            "validation_status": observation.get("validation_status")}


def _capacity_candidate(method, snapshot):
    inputs = snapshot["inputs"]
    required = {"configured": ("battery_configured_capacity_ah",
                               "battery_rated_voltage"),
                "module_profile": ("bms_manufacturer", "bms_pack_layout")}[method]
    if not set(required) <= set(inputs):
        return None
    if method == "configured":
        estimate = configured_capacity_estimate(
            inputs["battery_configured_capacity_ah"]["value"],
            inputs["battery_rated_voltage"]["value"])
    else:
        estimate = inferred_nominal_capacity(
            inputs["bms_manufacturer"]["value"],
            inputs["bms_pack_layout"]["value"])
    if estimate is None:
        return None
    estimate["snapshot_id"] = snapshot["snapshot_id"]
    estimate["snapshot_completed_at"] = snapshot["completed_at"]
    estimate["catalogue"] = (f"{snapshot['catalogue_id']}@"
                             f"{snapshot['catalogue_version']}")
    estimate["inputs"] = {name: _input_summary(observation)
                          for name, observation in inputs.items()}
    estimate["observed_at"] = max(item["observed_at"] for item in inputs.values())
    return estimate


def _capacity_freshness(device, evidence, candidate):
    now = datetime.now(timezone.utc)
    attempt = evidence.get("attempt")
    latest = evidence.get("latest_completed_snapshot_id")
    completed = candidate.get("snapshot_completed_at")
    age = ((now - datetime.fromisoformat(completed)).total_seconds()
           if completed else None)
    if age is not None and age > device.metadata_interval_s * 2:
        state = "stale"
    elif candidate.get("snapshot_id") == latest:
        state = "current"
    else:
        state = "last_known"
    refresh = "completed"
    if attempt and attempt.get("discovery_status") != "completed":
        refresh = "interrupted"
    elif latest and candidate.get("snapshot_id") != latest:
        refresh = "completed_without_capacity_inputs"
    return {"state": state, "age_seconds": None if age is None else round(age),
            "refresh": refresh, "latest_completed_snapshot_id": latest,
            "metadata_interval_s": device.metadata_interval_s}


def _battery_capacity(device, evidence):
    """Capacity from validated equipment identity, with explicit freshness.

    The battery-configuration Ah/rated-voltage pair is deliberately NOT used
    here: on both tested devices it describes a 200 Ah / 450 V profile that
    contradicts the installed 2 × BTS 5K modules and the 10.24 kWh reference.
    Its meaning remains unresolved, so it cannot become nominal energy.
    """
    if not evidence:
        return None
    snapshot = evidence["methods"].get("module_profile")
    if not snapshot:
        return None
    preferred = _capacity_candidate("module_profile", snapshot)
    if preferred is None:
        return None
    preferred["freshness"] = _capacity_freshness(device, evidence, preferred)
    preferred["compatibility"] = "same_snapshot"
    configured = evidence["methods"].get("configured")
    configured_estimate = (_capacity_candidate("configured", configured)
                           if configured else None)
    if configured_estimate:
        preferred["configuration_candidate"] = {
            "state": "unresolved_not_used",
            "capacity_ah": configured_estimate["capacity_ah"],
            "rated_voltage_v": configured_estimate["rated_voltage_v"],
            "reason": ("configuration registers contradict the installed module "
                       "profile; interpretation unresolved"),
        }
    preferred["candidates"] = [
        {"method": preferred["method"], "nominal_kwh": preferred["nominal_kwh"],
         "snapshot_id": preferred["snapshot_id"],
         "validation_status": preferred["validation_status"]}]
    return preferred


def _battery_pack(device, evidence):
    """One served-pack view; values from a changed pack are not attributed."""
    if not evidence:
        return None
    served = evidence["served_pack"]
    decoded = decode_served_pack(served["raw"])
    remaining = evidence["values"].get("bms_pack_remaining_ah", {}).get("value")
    full = evidence["values"].get("bms_pack_full_ah", {}).get("value")
    consistency = "not_available"
    if isinstance(remaining, (int, float)) and isinstance(full, (int, float)) and full > 0:
        consistency = ("remaining_exceeds_full"
                       if remaining > full * 1.01 else "within_full_charge")
    if not served["identical"]:
        state = "changed"
    elif not decoded:
        state = "unconfirmed"
    elif consistency == "remaining_exceeds_full":
        state = "values_unresolved"
    else:
        state = "identified"
    completed = evidence.get("completed_at")
    age = (None if not completed else round(
        (datetime.now(timezone.utc) -
         datetime.fromisoformat(completed)).total_seconds()))
    return {
        "state": state,
        "served_pack": {**(decoded or {}), "raw": served["raw"],
                        "before": served["before"], "after": served["after"]},
        "values": {name: _input_summary(observation)
                   for name, observation in evidence["values"].items()},
        "consistency": consistency,
        "snapshot_id": evidence["snapshot_id"],
        "snapshot_completed_at": completed,
        "freshness": {"state": ("stale" if age is not None and
                               age > device.metadata_interval_s * 2 else "current"),
                      "age_seconds": age},
        "note": ("One served pack only; not the whole installation. "
                 "Pack selection was not changed."),
    }


PCC_MODE_LABELS = {0: "not used", 1: "power meter", 2: "CT",
                   3: "ARPC", 4: "collector"}


def _pcc_source(evidence):
    if not evidence:
        return None
    values = evidence.get("values", {})
    mode = values.get("pcc_measurement_source_mode")
    if not mode:
        return None
    raw = mode.get("value")
    label = (PCC_MODE_LABELS.get(raw) or mode.get("interpretation") or
             "unrecognised")
    ratio = values.get("ct_ratio")
    return {
        "mode": raw,
        "label": label,
        "register": mode.get("register"),
        "observed_at": mode.get("observed_at"),
        "snapshot_id": mode.get("snapshot_id"),
        "raw_words": mode.get("raw_words"),
        "ct_ratio": ratio.get("value") if ratio else None,
        "ct_ratio_register": ratio.get("register") if ratio else None,
        "note": ("Inverter PCC sample-mode configuration only; physical meter "
                 "presence, wiring and communication status are not inferred"),
    }


def _interface_parameters(interface):
    parameters = {
        "address": interface.address,
        "slave_id": interface.slave_id,
    }
    if interface.transport == "solarman_v5":
        parameters.update({
            "port": interface.port,
            "logger_serial_configured": bool(interface.logger_serial),
            "logger_serial": None,
        })
    elif interface.transport == "modbus_rtu":
        parameters.update({
            "port": None,
            "serial_baud": interface.serial_baud,
            "serial_bytesize": interface.serial_bytesize,
            "serial_parity": interface.serial_parity,
            "serial_stopbits": interface.serial_stopbits,
            "serial_timeout_s": interface.serial_timeout_s,
            "serial_min_gap_ms": interface.serial_min_gap_ms,
            "flow_control": "none",
        })
    elif interface.transport == "remote_rtu":
        parameters.update({
            "port": interface.port,
            "gateway_channel": interface.gateway_channel,
            "use_tls": interface.use_tls,
            "ca_file_configured": bool(interface.ca_file),
            "token_file_configured": bool(interface.token_file),
            "network_timeout_s": interface.network_timeout_s,
            "flow_control": None,
            "reported_by_gateway_only": ["serial_baud", "serial_bytesize",
                                         "serial_parity", "serial_stopbits",
                                         "serial_min_gap_ms", "serial_timeout_s"],
        })
    return parameters


def _transport_parameters(device):
    """Configuration view; never historical per-sample transport provenance."""
    active = active_communication_interface(device)
    if active is None:
        return {
            "transport": None,
            "address": None,
            "slave_id": None,
            "port": None,
            "provenance_scope": "current_configuration_only",
        }
    parameters = _interface_parameters(active)
    parameters["transport"] = active.transport
    parameters["provenance_scope"] = "current_configuration_only"
    return parameters


_COMMUNICATION_STATE_BY_CATEGORY = {
    "timeout": "inverter_timeout",
    "gateway_timeout": "gateway_timeout",
    "network_timeout": "network_timeout",
    "connection_lost": "connection_lost",
    "gateway_unavailable": "gateway_unavailable",
    "authentication_error": "authentication_failure",
    "tls_error": "tls_error",
    "ownership_conflict": "serial_ownership_conflict",
    "device_unavailable": "device_unavailable",
    "permission_error": "serial_permission_error",
    "protocol_error": "protocol_error",
    "modbus_exception": "modbus_exception",
    "invalid_response": "invalid_serial_response",
    "gateway_busy": "gateway_busy",
    "identity_mismatch": "identity_mismatch",
    "identity_unverified": "identity_unverified",
    "configuration_error": "configuration_error",
    "cancelled": "cancelled",
    "missing_dependency": "configuration_error",
}


def _communication_state(device, acquisition, diagnostics_payload,
                         worker_running=None):
    if not device.enabled:
        return "disabled"
    active = active_communication_interface(device)
    if active is None:
        return "no_active_interface"
    if diagnostics_payload and \
            diagnostics_payload.get("freshness_state") == "fresh_with_limitations":
        return "degraded"
    if acquisition is None:
        return "configured"
    actual = acquisition.get("actual")
    if worker_running is False and actual in ("resuming", "pausing"):
        return "configured"
    if actual == "paused":
        return "paused"
    if actual == "pausing":
        return "pausing"
    if actual == "resuming":
        return "connecting"
    if actual == "online":
        return "successful_acquisition"
    if actual == "offline":
        category = acquisition.get("error_category")
        if not category and diagnostics_payload:
            failure = diagnostics_payload.get("last_communication_failure") or {}
            error_text = str(failure.get("error") or "").lower()
            if "networktimeout" in error_text:
                category = "network_timeout"
            elif "gateway" in error_text:
                category = "gateway_unavailable"
            elif "identity" in error_text:
                category = "identity_mismatch"
        return _COMMUNICATION_STATE_BY_CATEGORY.get(category, "device_unavailable")
    return "configured"


def _communication_payload(device, acquisition=None, diagnostics_payload=None, *,
                           worker_running=None):
    active = active_communication_interface(device)
    active_id = active.id if active is not None else None
    state = _communication_state(device, acquisition, diagnostics_payload,
                                 worker_running=worker_running)
    interfaces = []
    for interface in configured_interfaces(device):
        selected = active_id == interface.id
        if not selected:
            interface_state = "not_selected_not_polled"
        elif state == "disabled":
            interface_state = "disabled"
        elif state in ("configured",) and device.enabled:
            interface_state = "configured"
        else:
            interface_state = state
        interfaces.append({
            "id": interface.id,
            "name": interface.name,
            "transport": interface.transport,
            "enabled": interface.enabled,
            "selected": selected,
            "active": selected and device.enabled and state not in (
                "paused", "no_active_interface", "configuration_error",
                "identity_mismatch", "identity_unverified", "disabled"),
            "status": interface_state,
            "status_label": ("Not selected — not polled" if not selected
                             else interface_state),
            "endpoint": interface.address,
            "parameters": _interface_parameters(interface),
        })
    acquisition = acquisition or {}
    diagnostics_payload = diagnostics_payload or {}
    communication = {
        "active_interface": active_id,
        "selected_interface": active_id,
        "transport": active.transport if active is not None else None,
        "state": state,
        "fresh": diagnostics_payload.get("fresh"),
        "freshness_state": diagnostics_payload.get("freshness_state"),
        "fresh_with_limitations": bool(
            diagnostics_payload.get("fresh_with_limitations")),
        "degraded": bool(diagnostics_payload.get("degraded")),
        "limitations": list(diagnostics_payload.get("limitations") or []),
        "limitation_labels": list(
            diagnostics_payload.get("limitation_labels") or []),
        "limitation_label": diagnostics_payload.get("limitation_label"),
        "degraded_blocks": list(
            diagnostics_payload.get("degraded_blocks") or []),
        "last_success_at": diagnostics_payload.get("last_success_at"),
        "last_communication_failure": diagnostics_payload.get(
            "last_communication_failure"),
        "identity_verification": acquisition.get("identity_verification", {
            "state": "unverified", "verified": False, "blocked": False,
            "detail": "No acquisition worker status available"}),
        "transport_diagnostics": acquisition.get("transport_diagnostics", {}),
        "interfaces": interfaces,
        "provenance_scope": "current_configuration_only",
        "historical_provenance": (
            "not persisted in schema v9; operational logs are not authoritative "
            "per-cycle historical transport provenance"),
        "interface_change_note": (
            "Changing the active interface currently requires configuration "
            "selection and a controlled service restart; no automatic fallback "
            "or runtime switching is implemented"),
    }
    return communication


def _metadata(device, discovery=None, capacity_evidence=None, pack_evidence=None,
              pcc_evidence=None, acquisition=None, diagnostics_payload=None,
              worker_running=None, bms_status=None):
    # Do not expose logger or inverter serials in the browser or exported fixtures.
    discovery = discovery or {"values": {}, "last_attempt_at": None,
                              "attempt": None,
                              "serial_observed": False, "serial_matches_config": None}
    for entry in discovery["values"].values():
        entry["stale"] = (datetime.now(timezone.utc) -
                          datetime.fromisoformat(entry["observed_at"])).total_seconds() > (
                              device.metadata_interval_s * 2)
    attempt = (discovery.get("attempt") or
               (capacity_evidence or {}).get("attempt"))
    discovery["refresh_state"] = (
        "completed" if attempt and attempt.get("discovery_status") == "completed"
        else "interrupted" if attempt else "not_attempted")
    transport_parameters = _transport_parameters(device)
    active = active_communication_interface(device)
    communication = _communication_payload(device, acquisition,
                                            diagnostics_payload,
                                            worker_running=worker_running)
    payload = {"id": device.id, "name": device.name, "model": device.model,
            "firmware": device.firmware,
            "protocol_version": device.protocol_version or None,
            "control_enabled": bool(getattr(device, "control_enabled", True)),
            "control_commissioned_commands": (
                None if getattr(device, "control_commissioned_commands", None) is None
                else list(device.control_commissioned_commands)),
            "control_restoration_destination": getattr(
                device, "control_restoration_destination", "captured_original"),
            "transport": active.transport if active is not None else None,
            "address": active.address if active is not None else None,
            "port": (None if active is None or active.transport == "modbus_rtu"
                     else active.port),
            "poll_interval": device.poll_interval,
            "enabled": device.enabled, "catalogue": device.catalogue,
            "battery_capacity_kwh": device.battery_capacity_kwh,
            "battery_capacity_source": ("configured_reference" if device.battery_capacity_kwh is not None
                                        else None),
            "battery_capacity_inferred": _battery_capacity(device, capacity_evidence),
            "battery_pack": _battery_pack(device, pack_evidence),
            "bms_status": bms_status,
            "pcc_source": _pcc_source(pcc_evidence),
            "installation_description": (device.installation_description or
                                         device.experimental_configuration),
            "discovery": discovery,
            "metadata_interval_s": device.metadata_interval_s,
            "transport_parameters": transport_parameters,
            "interfaces": communication["interfaces"],
            "active_interface": communication["active_interface"],
            "communication_state": communication["state"],
            "identity_verification": communication["identity_verification"],
            "transport_diagnostics": communication["transport_diagnostics"],
            "communication": communication,
            "transport_provenance": (
                "current_configuration_only; schema v9 does not persist "
                "per-sample transport provenance"),
            }
    return payload


async def version(request):
    """The running backend version; the only value the frontend may display."""
    return web.json_response({"version": __version__, "api": "v1"})


async def application_revision(request):
    """Running deployment revision, kept distinct from local/upstream Git state."""
    from ari_sofar.revision import application_info
    runtime = _runtime(request)
    return web.json_response(await asyncio.to_thread(
        application_info,
        database_schema_version=runtime.database_schema_version,
        database_identity_value=runtime.database_identity))


async def compatibility(request):
    """Machine-readable cross-host component compatibility matrix (DEP-10)."""
    from ari_sofar.compatibility import matrix
    return web.json_response(await asyncio.to_thread(matrix))


async def _ari_snapshot_diagnostics(request, device):
    from .snapshot_views import (
        fetch_snapshot_for_device, snapshot_diagnostics_unavailable,
        snapshot_freshness_context_for_device, snapshot_to_diagnostics,
    )
    catalogue = _runtime(request).catalogues.get(device.id)
    try:
        snapshot = await fetch_snapshot_for_device(device)
    except Exception as exc:
        return await asyncio.to_thread(
            snapshot_diagnostics_unavailable, device, exc)
    context = snapshot_freshness_context_for_device(device)
    return await asyncio.to_thread(
        snapshot_to_diagnostics, snapshot, device, catalogue,
        freshness_context=context)


async def devices(request):
    runtime = _runtime(request)
    devices = [d for d in runtime.settings.devices]

    async def collect(device):
        discovery = await _query(request, "latest_metadata", device.id,
                                 device.inverter_serial)
        evidence = await _query(request, "battery_capacity_evidence", device.id)
        pack = await _query(request, "battery_pack_evidence", device.id)
        pcc = await _query(request, "pcc_source_evidence", device.id)
        if getattr(device, "transport", None) == "shared_snapshot":
            diagnostic_payload = await _ari_snapshot_diagnostics(request, device)
        else:
            diagnostic_payload = await _query(request, "diagnostics", device.id)
        bms_status = await _query(request, "bms_status_evidence", device.id)
        return discovery, evidence, pack, pcc, diagnostic_payload, bms_status

    collected = await asyncio.gather(*(collect(d) for d in devices))
    payload = []
    for device, (discovery, evidence, pack, pcc, diagnostic_payload,
                 bms_status) in zip(devices, collected):
        acquisition = runtime.acquisition_status(device.id)
        worker = runtime.workers.get(device.id)
        worker_running = worker is not None and not worker.done()
        item = _metadata(device, discovery, evidence, pack, pcc,
                         acquisition=acquisition,
                         diagnostics_payload=diagnostic_payload,
                         worker_running=worker_running,
                         bms_status=bms_status)
        item["acquisition"] = acquisition
        payload.append(item)
    return web.json_response({"devices": payload,
                              "invalid_devices": list(runtime.settings.invalid_devices),
                              "workers": list(runtime.workers)})


async def _ari_snapshot_latest(request, device):
    from .snapshot_views import (
        fetch_snapshot_for_device, project_latest_for_device,
    )
    snapshot = await fetch_snapshot_for_device(device)
    catalogue = _runtime(request).catalogues.get(device.id)
    return await project_latest_for_device(device, snapshot, catalogue)


async def latest(request):
    device = _device(request)
    if getattr(device, "transport", None) == "shared_snapshot":
        try:
            snapshot = await _ari_snapshot_latest(request, device)
        except Exception as exc:
            return web.json_response({
                "device_id": device.id,
                "online": False,
                "source": "omarchy_ram_snapshot",
                "error": str(exc),
            }, status=503)
        compact = (request.query.get("compact", "").lower() in ("1", "true", "yes")
                   or request.headers.get("X-ARI-SOFAR-View", "").lower() == "compact")
        if compact:
            from ari_sofar.web.queries import compact_latest_response
            snapshot = compact_latest_response(snapshot)
        return web.json_response(snapshot)
    snapshot = await _query(request, "latest", device.id)
    catalogue = _runtime(request).catalogues.get(device.id)
    ac_block = next((block for block in snapshot["blocks"]
                     if block["name"] == "ac"), None)
    snapshot["ac_capability"] = ac_capability(
        ac_block, catalogue.definitions if catalogue else ())
    load_block = next((block for block in snapshot["blocks"]
                       if block["name"] == "load_mask"
                       and block["outcome"] == "success"), None)
    snapshot["load_capability"] = load_capability(
        load_block, catalogue.definitions if catalogue else ())
    mask_block = next((block for block in snapshot["blocks"]
                       if block["name"] == "internal_mask"
                       and block["outcome"] == "success"), None)
    internal = await _query(request, "latest_internal", device.id)
    if mask_block is None:
        mask_block = internal["mask"]
    latest_state, latest_bus = internal["state"], internal["bus"]
    state_block, bus_block = internal["state_block"], internal["bus_block"]
    state_target = (device.state_interval_s
                    if device.state_interval_s is not None else
                    1.0 if device.state_policy in ("adaptive", "catalogue",
                                                   "every_cycle") else None)
    snapshot["internal"] = internal_status(
        snapshot, mask_block, latest_state=latest_state, latest_bus=latest_bus,
        state_block=state_block, bus_block=bus_block,
        bus_target_interval_s=device.dc_bus_interval_s,
        state_target_interval_s=state_target)
    compact = (request.query.get("compact", "").lower() in ("1", "true", "yes")
               or request.headers.get("X-ARI-SOFAR-View", "").lower() == "compact")
    if compact:
        from ari_sofar.web.queries import compact_latest_response
        snapshot = compact_latest_response(snapshot)
    return web.json_response(snapshot)


async def history(request):
    device = _device(request)
    channel = request.query.get("channel")
    catalogue = _runtime(request).catalogues.get(device.id)
    if not catalogue or channel not in {d.id for d in catalogue.definitions}:
        raise web.HTTPBadRequest(text="Unknown measurement channel")
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > timedelta(hours=1):
        raise web.HTTPBadRequest(text="History window must be no longer than 60 minutes")
    limit = _bounded_int(request.query.get("limit", 300), "limit", 1000, 1)
    cursor = _bounded_int(request.query.get("cursor", 0), "cursor", 2**63 - 1)
    if getattr(device, "transport", None) == "shared_snapshot":
        from ari_sofar.local_acquisition.client import SnapshotClientError
        from ari_sofar.reconstruction import is_reconstructable_channel
        if is_reconstructable_channel(channel):
            try:
                samples, reconstruction = await _reconstruct_local_channel(
                    device, channel, start=start, end=end,
                    after=cursor or None)
            except SnapshotClientError as exc:
                kind, category = _history_error_kind(exc)
                if kind == "channel_not_recorded":
                    return web.json_response(_history_unavailable_payload(
                        device, channel, detail=str(exc),
                        limit=limit, next_cursor=None))
                if kind == "invalid_request":
                    return web.json_response(_invalid_history_payload(
                        device, channel, error=str(exc), category=category,
                        limit=limit, next_cursor=None), status=400)
                return web.json_response({
                    "device_id": device.id, "channel": channel,
                    "error_category": category, "error": str(exc),
                    "samples": [], "next_cursor": None, "limit": limit,
                }, status=503)
            page = samples[:limit]
            has_more = len(samples) > limit
            return web.json_response({
                "device_id": device.id, "channel": channel,
                "samples": page,
                "next_cursor": (page[-1]["measurement_id"]
                                if has_more and page else None),
                "next_after": (page[-1]["measurement_id"]
                               if has_more and page else None),
                "has_more": has_more,
                "limit": limit,
                "resolution": "exact_raw_reconstructed",
                "history_source": "omarchy_raw_reconstruction",
                "history_session": reconstruction.get("history_session"),
                "exact_samples": True,
                "reconstruction": reconstruction,
                "retention": {
                    "raw_history_seconds": reconstruction.get(
                        "raw_history_seconds"),
                    "oldest_available_at": reconstruction.get(
                        "oldest_available_at"),
                    "newest_available_at": reconstruction.get(
                        "newest_available_at"),
                },
                "window": {
                    "requested_start": reconstruction.get("requested_start"),
                    "requested_end": reconstruction.get("requested_end"),
                    "exact_samples": True,
                    "resolution": "exact_raw_reconstructed",
                    "retention_truncated": bool(reconstruction.get(
                        "retention_truncated")),
                    "oldest_available_at": reconstruction.get(
                        "oldest_available_at"),
                    "newest_available_at": reconstruction.get(
                        "newest_available_at"),
                },
                "read_only_source": True,
            })
        try:
            result = await _fetch_local_history(
                device, start=start, end=end, channels=[channel], limit=limit,
                after=cursor or None, include_raw=False)
        except SnapshotClientError as exc:
            kind, category = _history_error_kind(exc)
            if kind == "channel_not_recorded":
                return web.json_response(_history_unavailable_payload(
                    device, channel, detail=str(exc),
                    limit=limit, next_cursor=None))
            if kind == "invalid_request":
                return web.json_response(_invalid_history_payload(
                    device, channel, error=str(exc), category=category,
                    limit=limit, next_cursor=None), status=400)
            return web.json_response({
                "device_id": device.id, "channel": channel,
                "error_category": category, "error": str(exc),
                "samples": [], "next_cursor": None, "limit": limit,
            }, status=503)
        if result.get("query_error"):
            return web.json_response({
                "device_id": device.id, "channel": channel,
                "error_category": "snapshot_query_error",
                "error": str(result.get("query_error")),
                "samples": [], "next_cursor": None, "limit": limit,
            }, status=503)
        return web.json_response({
            "device_id": device.id, "channel": channel,
            "samples": result["samples"],
            "next_cursor": result.get("next_after"),
            "limit": limit,
            "resolution": result.get("resolution"),
            "history_source": result.get("history_source"),
            "window": result.get("window"),
            "retention": result.get("retention"),
            "storage": result.get("storage"),
            "history_session": result.get("history_session"),
        })
    return web.json_response(await _query(request, "history", device.id, channel,
                                           start, end, limit, cursor))


async def series(request):
    device = _device(request)
    channel = request.query.get("channel")
    catalogue = _runtime(request).catalogues.get(device.id)
    from ari_sofar.derived import is_calculated_channel
    from ari_sofar.reconstruction import (
        is_reconstructable_channel,
        compact_reconstructed_calculated_sample,
    )
    calculated = is_calculated_channel(channel)
    if not catalogue or (channel not in {d.id for d in catalogue.definitions} and not calculated):
        raise web.HTTPBadRequest(text="Unknown measurement channel")
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > timedelta(hours=1):
        raise web.HTTPBadRequest(text="History window must be no longer than 60 minutes")
    limit = _bounded_int(request.query.get("limit", 1200), "limit", 5000, 1)
    before = request.query.get("before")
    after = request.query.get("after")
    if before and after:
        raise web.HTTPBadRequest(text="Choose before or after")
    cursor = _bounded_int(before or after, "cursor", 2**63 - 1, 1) if before or after else None
    compact = request.query.get("compact", "").lower() in ("1", "true", "yes")
    shared_snapshot = getattr(device, "transport", None) == "shared_snapshot"
    reconstructed = bool(shared_snapshot and is_reconstructable_channel(channel))
    if calculated and not shared_snapshot:
        result = await _query(request, "calculated_series", device.id, channel,
                              start, end, limit, cursor if before else None,
                              cursor if after else None, catalogue.id,
                              catalogue.version, compact)
        if compact:
            result["response_contract"] = "calculated_series_compact_v1"
    elif reconstructed:
        from ari_sofar.local_acquisition.client import SnapshotClientError
        from ari_sofar.web.history_reconstruction import slice_series_page
        try:
            samples, reconstruction = await _reconstruct_local_channel(
                device, channel, start=start, end=end,
                after=cursor if after else None)
        except SnapshotClientError as exc:
            kind, category = _history_error_kind(exc)
            if kind == "channel_not_recorded":
                return web.json_response(_history_unavailable_payload(
                    device, channel, detail=str(exc), has_more=False,
                    limit=limit, oldest_id=None, newest_id=None,
                    resolution=None))
            if kind == "invalid_request":
                return web.json_response(_invalid_history_payload(
                    device, channel, error=str(exc), category=category,
                    has_more=False, limit=limit), status=400)
            return web.json_response({
                "device_id": device.id, "channel": channel,
                "error_category": category, "error": str(exc),
                "samples": [], "has_more": False, "limit": limit,
            }, status=503)
        sliced = slice_series_page(
            samples, limit=limit,
            before=cursor if before is not None else None,
            after=cursor if after is not None else None)
        page_samples = sliced["samples"]
        if calculated and compact:
            page_samples = [compact_reconstructed_calculated_sample(
                sample, device.id, channel) for sample in page_samples]
        result = {
            "device_id": device.id, "channel": channel,
            "samples": page_samples,
            "has_more": sliced["has_more"],
            "limit": limit,
            "oldest_id": sliced.get("oldest_id"),
            "newest_id": sliced.get("newest_id"),
            "next_after": sliced.get("next_after"),
            "resolution": "exact_raw_reconstructed",
            "history_source": "omarchy_raw_reconstruction",
            "history_session": reconstruction.get("history_session"),
            "exact_samples": True,
            "reconstruction": reconstruction,
            "retention": {
                "raw_history_seconds": reconstruction.get(
                    "raw_history_seconds"),
                "oldest_available_at": reconstruction.get(
                    "oldest_available_at"),
                "newest_available_at": reconstruction.get(
                    "newest_available_at"),
            },
            "window": {
                "requested_start": reconstruction.get("requested_start"),
                "requested_end": reconstruction.get("requested_end"),
                "exact_samples": True,
                "resolution": "exact_raw_reconstructed",
                "retention_truncated": bool(reconstruction.get(
                    "retention_truncated")),
                "oldest_available_at": reconstruction.get(
                    "oldest_available_at"),
                "newest_available_at": reconstruction.get(
                    "newest_available_at"),
            },
            "storage": {
                "mode": "raw_ram",
                "raw_block_rows": reconstruction.get("observations"),
                "cache_entries": reconstruction.get("cache_entries"),
            },
        }
        if calculated:
            result["response_contract"] = (
                "calculated_series_compact_v1" if compact
                else "calculated_series_full_v1")
    elif shared_snapshot:
        from ari_sofar.local_acquisition.client import SnapshotClientError
        from ari_sofar.web.history_reconstruction import slice_series_page
        incremental_owner_request = after is not None and cursor is not None
        try:
            if incremental_owner_request:
                # Owner /v1/history already supports bounded incremental tails.
                # Fetch only the requested limit after the cursor instead of
                # downloading the full window and discarding the old prefix.
                local = await _fetch_local_history(
                    device, start=start, end=end, channels=[channel],
                    limit=limit, after=cursor, include_raw=False)
            else:
                # Owner has no backward cursor; initial and before pages still
                # need the bounded full window because newest-page semantics
                # cannot be proven from an earliest-first owner page alone.
                local = await _fetch_owner_history_window(
                    device, start=start, end=end, channel=channel,
                    include_raw=False)
        except SnapshotClientError as exc:
            kind, category = _history_error_kind(exc)
            if kind == "channel_not_recorded":
                result = _history_unavailable_payload(
                    device, channel, detail=str(exc), has_more=False,
                    limit=limit, oldest_id=None, newest_id=None,
                    resolution=None)
            elif kind == "invalid_request":
                return web.json_response(_invalid_history_payload(
                    device, channel, error=str(exc), category=category,
                    has_more=False, limit=limit), status=400)
            else:
                return web.json_response({
                    "device_id": device.id, "channel": channel,
                    "error_category": category, "error": str(exc),
                    "samples": [], "has_more": False, "limit": limit,
                }, status=503)
        else:
            if local.get("query_error"):
                return web.json_response({
                    "device_id": device.id, "channel": channel,
                    "error_category": "snapshot_query_error",
                    "error": str(local.get("query_error")),
                    "samples": [], "has_more": False, "limit": limit,
                }, status=503)
            page = local if incremental_owner_request else (local.get("page") or {})
            if incremental_owner_request:
                def cursor_id(sample):
                    value = sample.get("measurement_id")
                    if isinstance(value, bool) or not isinstance(value, int):
                        value = sample.get("summary_id")
                    return value if isinstance(value, int) and not isinstance(
                        value, bool) else 0
                filtered_samples = [
                    dict(sample) for sample in (page.get("samples") or [])
                    if isinstance(sample, Mapping) and
                    cursor_id(sample) > cursor]
                filtered_samples.sort(key=lambda item: (
                    str(item.get("recorded_at") or
                        item.get("response_received_at") or ""),
                    cursor_id(item)))
                samples = filtered_samples[:limit]
                has_more = (bool(page.get("has_more")) or
                            len(filtered_samples) > len(samples))
                oldest_id = cursor_id(samples[0]) if samples else None
                newest_id = cursor_id(samples[-1]) if samples else None
                next_after = newest_id if has_more and samples else None
            else:
                sliced = slice_series_page(
                    local["samples"], limit=limit,
                    before=cursor if before is not None else None,
                    after=cursor if after is not None else None)
                samples = sliced["samples"]
                has_more = bool(sliced["has_more"])
                oldest_id = sliced.get("oldest_id")
                newest_id = sliced.get("newest_id")
                next_after = sliced.get("next_after")
            result = {
                "device_id": device.id, "channel": channel,
                "samples": samples,
                "has_more": has_more,
                "limit": limit,
                "oldest_id": oldest_id,
                "newest_id": newest_id,
                "next_after": next_after,
                "resolution": page.get("resolution"),
                "history_source": page.get("history_source"),
                "history_session": page.get("history_session"),
                "storage": page.get("storage"),
                "retention": page.get("retention"),
                "window": page.get("window"),
            }
    else:
        result = await _query(request, "series", device.id, channel, start, end, limit,
                              cursor if before else None, cursor if after else None)
    if shared_snapshot:
        result["failures"] = {"markers": [], "truncated": False,
                              "source": "omarchy_ram_first"}
    else:
        result["failures"] = await _query(
            request, "series_failures", device.id, channel, start, end)
    # Historical definitions are not reconstructed from the current catalogue.
    for measurement in result["samples"]:
        if calculated:
            derivation = measurement.get("derivation") or {}
            measurement["location"] = (derivation.get("location") or
                                       measurement.get("location") or (
                "PV interface" if channel.startswith("pv_") else
                "PCC (experimental estimate)" if channel.startswith("pcc_") else
                "inverter AC"))
            measurement["definition_status"] = "calculated_from_stored_sources"
            identity_matches = (
                measurement.get("catalogue_id") == catalogue.id and
                measurement.get("catalogue_version") == catalogue.version)
            measurement["catalogue_identity_status"] = (
                "current_catalogue_identity_matches" if identity_matches
                else "historical_catalogue_identity_preserved")
            continue
        if (measurement.get("catalogue_id"), measurement.get("catalogue_version")) == (
                catalogue.id, catalogue.version):
            definition = next((d for d in catalogue.definitions if d.id == channel), None)
            measurement["location"] = definition.location if definition else None
            measurement["definition_status"] = "current_catalogue_identity_matches"
        else:
            measurement["location"] = None
            measurement["definition_status"] = "historical_definition_unavailable"
    return web.json_response(result)

async def calculated_sample(request):
    device = _device(request)
    channel = request.query.get("channel")
    from ari_sofar.derived import is_calculated_channel
    if not is_calculated_channel(channel):
        raise web.HTTPBadRequest(text="Unknown calculated channel")
    block_id = _bounded_int(request.match_info["block_id"], "block_id",
                            2**63 - 1, 1)
    result = await _query(request, "calculated_sample", device.id, block_id,
                          channel)
    if result is None:
        raise web.HTTPNotFound(text="Calculated sample unavailable or withheld")
    catalogue = _runtime(request).catalogues.get(device.id)
    result["location"] = (result.get("derivation", {}).get("location") or
                          result.get("location"))
    result["definition_status"] = "calculated_from_stored_sources"
    if catalogue is not None:
        result["catalogue_identity_status"] = (
            "current_catalogue_identity_matches"
            if (result.get("catalogue_id"), result.get("catalogue_version")) ==
            (catalogue.id, catalogue.version)
            else "historical_catalogue_identity_preserved")
    return web.json_response(result)


async def sample(request):
    device = _device(request)
    measurement_id = _bounded_int(request.match_info["measurement_id"],
                                   "measurement_id", 2**63 - 1, 1)
    result = await _query(request, "sample", device.id, measurement_id)
    if result is None:
        raise web.HTTPNotFound()
    return web.json_response(result)


async def cycle(request):
    device = _device(request)
    result = await _query(request, "cycle", device.id, request.match_info["cycle_id"])
    if result is None:
        raise web.HTTPNotFound()
    return web.json_response(result)


INTERNAL_RAW_BLOCK_NAMES = frozenset({
    "state", "internal_mask", "internal_measurement_mask", "dc_bus_voltage",
})
RAW_BLOCK_NAMES = frozenset({
    "all", "ac", "pv", "battery", "connection", "internal",
    *INTERNAL_RAW_BLOCK_NAMES,
})


def _attach_raw_registers(blocks, measurements, definitions, *, snapshot=False):
    for block in blocks:
        words = block["raw_words"]
        block["registers"] = []
        if snapshot:
            provenance = block.get("provenance")
            evidence_catalogue = (
                (provenance.get("catalogue_id"),
                 provenance.get("catalogue_version"))
                if isinstance(provenance, Mapping) else (None, None))
        else:
            evidence_catalogue = (
                block.get("catalogue_id"), block.get("catalogue_version"))
        block["current_catalogue_mapping_matches_evidence"] = (
            evidence_catalogue == (definitions.id, definitions.version))
        if words is None:
            continue
        for offset, word in enumerate(words):
            address = block["start_address"] + offset
            # Never attach a newer catalogue's definitions to historical raw evidence.
            definition = (definitions.at(address)
                          if block["current_catalogue_mapping_matches_evidence"] else None)
            decoded = next((m for m in measurements
                            if m.get("block_id") == block["block_id"]
                            and m.get("raw_address") is not None
                            and m["raw_address"] <= address <
                            m["raw_address"] + len(m.get("raw_words") or [])), None)
            block["registers"].append({"address": address, "offset": offset,
                "word": word, "hex": f"0x{word:04X}",
                "signed_i16_candidate": word - 65536 if word >= 32768 else word,
                "definition": definition.id if definition else None,
                "data_type": definition.data_type if definition else None,
                "scale": definition.scale if definition else None,
                "location": definition.location if definition else None,
                "semantic_status": definition.semantic_status if definition else None,
                "sign_status": definition.sign_status if definition else None})
            block["registers"][-1].update({
                "decoded_measurement_id": decoded["name"] if decoded else None,
                "decoded_value": decoded["value"] if decoded else None,
                "decoded_unit": decoded["unit"] if decoded else None,
                "decoded_original_words": decoded["raw_words"] if decoded else None})


async def raw(request):
    device = _device(request)
    block_name = request.query.get("block", "all")
    if block_name not in RAW_BLOCK_NAMES:
        raise web.HTTPBadRequest(text="Unknown block")
    definitions = _runtime(request).catalogues.get(device.id)
    requested_cycle = request.query.get("cycle_id")
    snapshot_projection = bool(
        getattr(device, "transport", None) == "shared_snapshot" and
        (not requested_cycle or
         requested_cycle.startswith(f"omarchy:{device.id}:")))
    if snapshot_projection:
        try:
            projected = await _ari_snapshot_latest(request, device)
        except Exception as exc:
            return web.json_response({
                "device_id": device.id,
                "online": False,
                "source": "omarchy_ram_snapshot",
                "error": str(exc),
            }, status=503)
        result = {
            "device_id": device.id,
            "cycle_id": projected["cycle"]["cycle_id"],
            # Copy blocks before register enrichment; the projection is cached
            # and must remain identical to the /latest response.
            "blocks": [dict(block) for block in projected.get("blocks") or []],
        }
        measurements = projected.get("measurements") or []
    else:
        result = await _query(request, "raw", device.id, requested_cycle)
        if result is None:
            raise web.HTTPNotFound()
        decoded_cycle = (await _query(request, "cycle", device.id, result["cycle_id"])
                         if result["cycle_id"] else None)
        measurements = decoded_cycle["measurements"] if decoded_cycle else []
    if block_name == "internal":
        # Internal evidence is stored under the actual reviewed block names;
        # preserve those block identities and raw words unchanged.
        result["blocks"] = [b for b in result["blocks"]
                            if b["name"] in INTERNAL_RAW_BLOCK_NAMES]
    elif block_name != "all":
        result["blocks"] = [b for b in result["blocks"] if b["name"] == block_name]
    if definitions:
        _attach_raw_registers(result["blocks"], measurements, definitions,
                              snapshot=snapshot_projection)
    return web.json_response(result)


async def catalogue(request):
    device = _device(request)
    cat = _runtime(request).catalogues.get(device.id)
    if cat is None:
        raise web.HTTPNotFound(text="No assigned compatible catalogue")
    from dataclasses import asdict
    return web.json_response({"device_id": device.id, "id": cat.id, "version": cat.version,
        "compatibility": cat.compatibility(device.model, device.firmware)[1],
        "definitions": [asdict(d) for d in cat.definitions]})


async def diagnostics(request):
    device = _device(request)
    if getattr(device, "transport", None) == "shared_snapshot":
        details = await _ari_snapshot_diagnostics(request, device)
    else:
        details = await _query(request, "diagnostics", device.id)
    details["worker_running"] = device.id in _runtime(request).workers and not (
        _runtime(request).workers[device.id].done())
    details["poll_interval"] = device.poll_interval
    details["catalogue"] = device.catalogue
    details["last_worker_error"] = _runtime(request).last_errors.get(device.id)
    acquisition = _runtime(request).acquisition_status(device.id)
    details["acquisition"] = acquisition
    details["transport_parameters"] = _transport_parameters(device)
    details["communication"] = _communication_payload(
        device, acquisition, details,
        worker_running=details.get("worker_running"))
    details["identity_verification"] = details["communication"][
        "identity_verification"]
    details["transport_diagnostics"] = details["communication"][
        "transport_diagnostics"]
    if device.transport == "modbus_rtu":
        details["transport_timing"] = {
            "configured_min_gap_ms": device.serial_min_gap_ms,
            "serial_timeout_s": device.serial_timeout_s,
            "basis": "host_observed_monotonic",
            "note": ("Enforced at the transport boundary; host-observed "
                     "timing is not electrical wire timing"),
        }
    elif device.transport == "remote_rtu":
        details["transport_timing"] = {
            "configured_min_gap_ms": None,
            "network_timeout_s": device.network_timeout_s,
            "basis": "client_network_rtt_plus_gateway_reported_serial_timing",
            "note": ("Gateway reports host-observed serial timing; client "
                     "measures network round trip separately. These are not "
                     "electrical wire timing measurements."),
        }
    return web.json_response(details)


async def extended_diagnostics(request):
    device = _device(request)
    return web.json_response({
        "device_id": device.id,
        "diagnostics_policy": device.diagnostics_policy,
        **await _query(request, "extended_diagnostics", device.id),
    })


async def diagnostic_history(request):
    device = _device(request)
    kind = request.query.get("kind")
    field = request.query.get("field")
    allowed_fields = HISTORY_FIELDS.get(kind) or CONTROL_HISTORY_FIELDS.get(kind)
    if allowed_fields is None or field not in allowed_fields:
        raise web.HTTPBadRequest(text="Unknown diagnostic history field")
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > timedelta(hours=1):
        raise web.HTTPBadRequest(text="History window must be no longer than 60 minutes")
    return web.json_response(await _query(request, "diagnostic_history",
                                           device.id, kind, field, start, end))


def _local_snapshot_interface(device):
    interfaces = configured_interfaces(device)
    active = active_communication_interface(device)
    candidates = []
    if active is not None and active.enabled and active.transport == "shared_snapshot":
        candidates.append(active)
    for interface in interfaces:
        if interface.enabled and interface.transport == "shared_snapshot" \
                and interface not in candidates:
            candidates.append(interface)
    if not candidates:
        raise web.HTTPNotFound(
            text="No enabled local acquisition snapshot interface configured")
    return candidates[0]


LOCAL_HISTORY_MAX_PAGES = 200
LOCAL_HISTORY_PAGE_LIMIT = 5000
LOCAL_HISTORY_MAX_SAMPLES = 50000


async def _fetch_local_history_paginated(device, *, start=None, end=None,
                                         channels=None, include_raw=False,
                                         page_limit=LOCAL_HISTORY_PAGE_LIMIT,
                                         max_pages=LOCAL_HISTORY_MAX_PAGES,
                                         max_samples=LOCAL_HISTORY_MAX_SAMPLES):
    """Fetch every required page or report an explicit incomplete/truncated result."""
    samples: list[dict[str, Any]] = []
    pages = 0
    after = None
    seen_cursors: set[int] = set()
    truncated = False
    error = None
    resolution = None
    last_page: dict[str, Any] = {}
    while True:
        if pages >= max_pages:
            truncated = True
            error = f"max_pages_exceeded:{max_pages}"
            break
        try:
            page = await _fetch_local_history(
                device, start=start, end=end, channels=channels,
                limit=page_limit, after=after, include_raw=include_raw)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            truncated = True
            break
        pages += 1
        last_page = page if isinstance(page, Mapping) else {}
        if last_page.get("query_error"):
            error = f"summary_query_error:{last_page.get('query_error')}"
            truncated = True
            break
        resolution = resolution or last_page.get("resolution")
        page_samples = last_page.get("samples") or []
        if len(samples) + len(page_samples) > int(max_samples):
            samples.extend(page_samples[:max(0, int(max_samples) - len(samples))])
            truncated = True
            error = f"max_samples_exceeded:{int(max_samples)}"
            break
        samples.extend(page_samples)
        if not last_page.get("has_more"):
            break
        next_after = last_page.get("next_after")
        if not isinstance(next_after, int) or next_after in seen_cursors:
            truncated = True
            error = "pagination_cursor_missing_or_repeated"
            break
        seen_cursors.add(next_after)
        after = next_after
    return {
        "samples": samples,
        "pages": pages,
        "page_limit": page_limit,
        "rows": len(samples),
        "has_more": bool(last_page.get("has_more")) or truncated,
        "truncated": truncated,
        "complete": not truncated and error is None,
        "error": error,
        "resolution": resolution,
        "next_after": last_page.get("next_after") if truncated else None,
    }


async def _fetch_local_history(device, *, start=None, end=None,
                               channels=None, limit=1000, after=None,
                               include_raw=False):
    from ari_sofar.local_acquisition.client import SnapshotClientError
    from .snapshot_views import fetch_local_history_for_device
    interfaces = configured_interfaces(device)
    active = active_communication_interface(device)
    interface = (active if active is not None and
                 active.transport == "shared_snapshot" else
                 next((item for item in interfaces
                       if item.enabled and item.transport == "shared_snapshot"),
                      None))
    if interface is None or not getattr(interface, "token_file", None):
        raise SnapshotClientError(
            "local snapshot interface has no owner-only token configured",
            category="configuration_error")
    return await fetch_local_history_for_device(
        device, interface, start=start, end=end, channels=channels or None,
        limit=limit, after=after, include_raw=include_raw)


def _local_raw_history_interface(device):
    from ari_sofar.local_acquisition.client import SnapshotClientError
    interfaces = configured_interfaces(device)
    active = active_communication_interface(device)
    interface = (active if active is not None and
                 active.transport == "shared_snapshot" else
                 next((item for item in interfaces
                       if item.enabled and item.transport == "shared_snapshot"),
                      None))
    if interface is None or not getattr(interface, "token_file", None):
        raise SnapshotClientError(
            "local snapshot interface has no owner-only token configured",
            category="configuration_error")
    return interface


async def _fetch_local_raw_history(device, *, start=None, end=None,
                                   blocks=None, limit=1000, after=None,
                                   interface=None):
    from ari_sofar.web.snapshot_views import fetch_local_raw_history_for_device
    interface = interface or _local_raw_history_interface(device)
    return await fetch_local_raw_history_for_device(
        device, interface, start=start, end=end, blocks=blocks,
        limit=limit, after=after)


async def _reconstruct_local_channel(device, channel, *, start, end,
                                     after=None):
    from ari_sofar.web.history_reconstruction import reconstruct_channel_series
    interface = _local_raw_history_interface(device)

    async def fetch_page(dev, iface, **kwargs):
        return await _fetch_local_raw_history(
            dev, interface=iface, **kwargs)

    return await reconstruct_channel_series(
        device, interface, channel, start, end,
        fetch_page=fetch_page, after=after)


def _history_error_kind(exc):
    category = str(getattr(exc, "category", "") or "snapshot_unavailable")
    message = str(exc)
    if category == "history_channel_not_recorded" or (
            category == "snapshot_invalid_request" and
            "unknown channel" in message.lower()):
        return "channel_not_recorded", category
    if category in ("invalid_history_query", "invalid_raw_history_query",
                    "snapshot_invalid_request"):
        return "invalid_request", category
    return "communication", category


def _history_unavailable_payload(device, channel, *, detail, **extra):
    return {
        "device_id": device.id, "channel": channel,
        "samples": [], **extra,
        "history_unavailable": {
            "category": "channel_not_recorded",
            "reason": "channel_not_recorded_by_local_history",
            "message": ("This channel is not recorded by the shared "
                        "local-acquisition history store"),
            "detail": detail,
        },
    }


def _invalid_history_payload(device, channel, *, error, category, **extra):
    return {
        "device_id": device.id, "channel": channel,
        "error_category": "invalid_history_request",
        "detail_category": category,
        "error": error,
        "samples": [], **extra,
    }


async def _fetch_owner_history_window(device, *, start, end, channel,
                                      include_raw=False):
    """Fetch all owner history pages in the bounded window before slicing."""
    from ari_sofar.local_acquisition.client import SnapshotClientError
    samples: list[dict[str, Any]] = []
    seen_cursors: set[int] = set()
    after = None
    pages = 0
    last: dict[str, Any] = {}
    by_id: dict[Any, dict[str, Any]] = {}
    while True:
        page = await _fetch_local_history(
            device, start=start, end=end, channels=[channel],
            limit=5000, after=after, include_raw=include_raw)
        pages += 1
        last = page if isinstance(page, Mapping) else {}
        if last.get("query_error"):
            return {"samples": [], "query_error": last.get("query_error"),
                    "page": last}
        for sample in last.get("samples") or []:
            if not isinstance(sample, Mapping):
                continue
            key = (sample.get("measurement_id"), sample.get("name"),
                   sample.get("recorded_at"), sample.get("sequence"))
            by_id[key] = dict(sample)
        if not last.get("has_more"):
            break
        next_after = last.get("next_after")
        if (not isinstance(next_after, int) or isinstance(next_after, bool)
                or next_after in seen_cursors or next_after == after):
            raise SnapshotClientError(
                "history pagination cursor missing or repeated",
                category="snapshot_invalid_response")
        if pages >= LOCAL_HISTORY_MAX_PAGES:
            raise SnapshotClientError(
                "history pagination exceeded bounded page count",
                category="snapshot_unavailable")
        seen_cursors.add(next_after)
        after = next_after
    samples = list(by_id.values())
    samples.sort(key=lambda item: (
        str(item.get("recorded_at") or item.get("response_received_at") or ""),
        item.get("measurement_id") or 0))
    return {"samples": samples, "query_error": None, "page": last,
            "pages": pages}


def _apply_bms_firmware_scaling(device, samples):
    """Correct firmware-specific BMS telemetry at the Viewer history boundary.

    New local-acquisition samples carry their own per-row scaling profile and
    raw values.  Legacy Toshi/Viewer history rows were decoded with one
    documented scale for both firmware builds; for the verified V112351 build
    they are rescaled (or re-decoded from preserved raw words) here without
    rewriting stored evidence.  Historical rows with ambiguous scaling
    provenance are explicitly withheld and flagged, never guessed from value
    magnitude.  Capacity unit and current sign remain explicitly unresolved.
    """
    firmware = getattr(device, "firmware", None)
    protocol_version = getattr(device, "protocol_version", None)
    resolved = resolve_bms_profile(firmware, protocol_version)
    profile = resolved.get("profile")
    if profile is None:
        return samples
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        name = sample.get("name")
        if name not in BMS_LOCAL_HISTORY_CHANNELS:
            continue
        if sample.get("firmware_scaling_ambiguous") is True:
            sample["value"] = None
            continue
        provenance = str(sample.get("bms_scaling_provenance") or "")
        if sample.get("bms_scaling_ambiguous") is True or \
                provenance.startswith("ambiguous"):
            if "value_before_firmware_scaling" not in sample:
                sample["value_before_firmware_scaling"] = sample.get("value")
            sample["quality_before_firmware_scaling"] = sample.get("quality")
            sample["quality"] = "scaling_ambiguous"
            sample["value"] = None
            sample["firmware_scaling_ambiguous"] = True
            sample["firmware_scaling_profile"] = None
            sample["firmware_scale"] = None
            sample["firmware_scaling_status"] = \
                "ambiguous_historical_scaling"
            sample["firmware_scaling_transformation"] = \
                "withheld_ambiguous_historical_scaling"
            sample["firmware_scaling_ambiguity_reason"] = (
                sample.get("bms_scaling_ambiguity_reason") or
                "historical_scaling_provenance_ambiguous")
            metadata = bms_field_metadata(
                name, firmware, protocol_version) or {}
            for key in ("capacity_unit_status", "current_sign_status"):
                if metadata.get(key) is not None:
                    sample[key] = metadata[key]
            if name == "bms_realtime_capacity":
                sample["unit"] = "raw"
                sample["unit_status"] = "unresolved"
                sample["capacity_unit_status"] = "unresolved"
            continue
        already_scaled = (
            sample.get("firmware_scaling_profile") == profile or
            sample.get("bms_scaling_profile") == profile or
            sample.get("decoder_version") == BMS_SCALING_DECODER_VERSION or
            (profile == "V120005" and
             sample.get("decoder_version") not in (
                 "ari-sofar-diagnostics/0.1.0", "summary/2", None)))
        metadata = bms_field_metadata(name, firmware, protocol_version) or {}
        raw_words = sample.get("raw_words")
        used_raw = False
        if isinstance(raw_words, (list, tuple)) and len(raw_words) == 8 and \
                sample.get("block_name") in (None, "bms_realtime"):
            raw_value = bms_raw_integer(name, raw_words)
            if raw_value is not None:
                sample["value"] = raw_value * bms_scale_for_field(
                    name, firmware, protocol_version)
                sample["raw_integer"] = raw_value
                used_raw = True
        if not used_raw and not already_scaled and profile != "V120005":
            if "value" in sample:
                sample["value_before_firmware_scaling"] = sample.get("value")
                sample["value"] = bms_scale_legacy_sample_value(
                    name, sample.get("value"), firmware, protocol_version)
            for key in ("min", "max", "first", "last"):
                if key in sample:
                    sample[key] = bms_scale_legacy_sample_value(
                        name, sample.get(key), firmware, protocol_version)
            if sample.get("decoder_version") == "summary/2":
                sample["firmware_scaling_transformation"] = (
                    "rescaled_from_legacy_summary_documented_scale")
        elif used_raw:
            sample["firmware_scaling_transformation"] = (
                "redecoded_from_preserved_raw_words")
        sample.update({k: v for k, v in metadata.items() if v is not None})
        if name == "bms_realtime_capacity":
            sample["unit"] = "raw"
            sample["unit_status"] = "unresolved"
            sample["capacity_unit_status"] = "unresolved"
    return samples


def _local_history_cursor(value):
    """Accept a measurement ID or a composite summary bucket|ID cursor."""
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        if value < 0:
            raise web.HTTPBadRequest(text="Invalid after cursor")
        return value
    text = str(value).strip()
    if not text:
        return None
    if "|" in text:
        text = text.rsplit("|", 1)[1].strip()
    try:
        cursor = int(text)
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid after cursor") from exc
    if cursor < 0:
        raise web.HTTPBadRequest(text="Invalid after cursor")
    return cursor


async def local_history(request):
    """Read-only Viewer retrieval of Omarchy RAM/summary history.

    Uses the existing authenticated snapshot endpoint; never requests a device
    read and never modifies acquisition/control/ownership state.
    """
    from ari_sofar.local_acquisition.client import SnapshotClientError
    from ari_sofar.local_acquisition.recorder import HISTORY_CONTRACT
    device = _device(request)
    try:
        interface = _local_snapshot_interface(device)
    except web.HTTPException as exc:
        # ARI devices without an Omarchy snapshot interface keep their existing
        # local database panels; the persistent-history panel degrades to an
        # explicit unavailable state without a console/network error.
        return web.json_response({
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": False,
            "error_category": "local_snapshot_not_configured",
            "error": exc.text, "samples": [],
        })
    if not getattr(interface, "token_file", None):
        return web.json_response({
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": False,
            "error_category": "configuration_error",
            "error": "Local snapshot interface has no owner-only token configured",
            "samples": [],
        })
    start, end = _range(request)
    limit = _bounded_int(request.query.get("limit", "1000"), "limit", 5000, 1)
    after_source = (request.query.get("after") if "after" in request.query
                    else request.query.get("cursor"))
    after = _local_history_cursor(after_source)
    include_raw = request.query.get("include_raw", "").strip().lower() in (
        "1", "true", "yes")
    channels = []
    for value in request.query.getall("channel", []):
        for part in value.split(","):
            if part.strip() and part.strip() not in channels:
                channels.append(part.strip())
    for value in request.query.getall("channels", []):
        for part in value.split(","):
            if part.strip() and part.strip() not in channels:
                channels.append(part.strip())
    from ari_sofar.reconstruction import is_reconstructable_channel
    if len(channels) == 1 and is_reconstructable_channel(channels[0]):
        from ari_sofar.local_acquisition.client import SnapshotClientError
        try:
            samples, reconstruction = await _reconstruct_local_channel(
                device, channels[0], start=start, end=end, after=after)
        except SnapshotClientError as exc:
            kind, category = _history_error_kind(exc)
            if kind == "invalid_request":
                return web.json_response(_invalid_history_payload(
                    device, channels[0], error=str(exc), category=category,
                    limit=limit), status=400)
            return web.json_response({
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False, "online": False,
                "error_category": category, "error": str(exc),
                "samples": [],
            }, status=503)
        page = samples[:limit]
        has_more = len(samples) > len(page)
        next_after = page[-1]["measurement_id"] if has_more and page else None
        recorded = ((page[-1].get("recorded_at") or
                     page[-1].get("response_received_at")) if page else None)
        next_cursor = (f"{recorded}|{next_after}"
                       if has_more and next_after is not None else None)
        return web.json_response({
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "device_id": device.id,
            "enabled": True, "start": start, "end": end,
            "channels": channels, "limit": limit, "after": after,
            "next_after": next_after, "next_cursor": next_cursor,
            "has_more": has_more, "count": len(page), "samples": page,
            "resolution": "exact_raw_reconstructed",
            "history_source": "omarchy_raw_reconstruction",
            "history_session": reconstruction.get("history_session"),
            "exact_samples": True,
            "reconstruction": reconstruction,
            "retention": {
                "raw_history_seconds": reconstruction.get(
                    "raw_history_seconds"),
                "oldest_available_at": reconstruction.get(
                    "oldest_available_at"),
                "newest_available_at": reconstruction.get(
                    "newest_available_at"),
                "retention_hours": reconstruction.get("raw_history_seconds"),
            },
            "window": {
                "requested_start": reconstruction.get("requested_start"),
                "requested_end": reconstruction.get("requested_end"),
                "exact_samples": True,
                "resolution": "exact_raw_reconstructed",
                "retention_truncated": bool(reconstruction.get(
                    "retention_truncated")),
                "oldest_available_at": reconstruction.get(
                    "oldest_available_at"),
                "newest_available_at": reconstruction.get(
                    "newest_available_at"),
            },
            "storage": {
                "mode": "raw_ram",
                "raw_block_rows": reconstruction.get("observations"),
            },
            "incremental": after is not None,
            "viewer_source": "local_history_raw_reconstruction",
            "online": True,
        })
    try:
        result = await _fetch_local_history(
            device, start=start, end=end, channels=channels or None,
            limit=limit, after=after, include_raw=include_raw)
        result = dict(result)
        samples = list(result.get("samples") or [])
        if after is not None:
            # Defensive incremental filter: never repeat an already-seen ID.
            samples = [
                sample for sample in samples
                if isinstance(sample, Mapping) and
                isinstance(sample.get("measurement_id"), int) and
                not isinstance(sample.get("measurement_id"), bool) and
                sample["measurement_id"] > after]
        _apply_bms_firmware_scaling(device, samples)
        if not include_raw:
            for sample in samples:
                if isinstance(sample, dict):
                    sample.pop("raw_words", None)
        result["samples"] = samples
        scaling = resolve_bms_profile(
            getattr(device, "firmware", None),
            getattr(device, "protocol_version", None))
        scaling["ambiguous_historical_samples"] = sum(
            1 for sample in samples
            if isinstance(sample, Mapping) and
            sample.get("firmware_scaling_ambiguous") is True)
        result["bms_firmware_scaling"] = scaling
        has_more = bool(result.get("has_more"))
        next_after = result.get("next_after")
        next_cursor = result.get("next_cursor")
        if has_more and next_after is None and samples:
            last_id = samples[-1].get("measurement_id")
            if isinstance(last_id, int) and not isinstance(last_id, bool):
                next_after = last_id
        if has_more and next_cursor is None and next_after is not None:
            last = samples[-1] if samples else {}
            recorded = (last.get("recorded_at") or
                        last.get("response_received_at"))
            if (isinstance(recorded, str) and recorded and
                    result.get("resolution") != "raw_ram"):
                next_cursor = f"{recorded}|{next_after}"
            else:
                next_cursor = str(next_after)
        result["has_more"] = has_more
        result["next_after"] = next_after
        result["next_cursor"] = next_cursor
        result["after"] = after
        result["incremental"] = after is not None
        result["viewer_source"] = "local_acquisition_history"
        result["online"] = True
        return web.json_response(result)
    except SnapshotClientError as exc:
        kind, category = _history_error_kind(exc)
        if kind == "invalid_request":
            return web.json_response({
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False, "online": True,
                "device_id": device.id, "error_category": "invalid_history_request",
                "detail_category": category, "error": str(exc), "samples": [],
            }, status=400)
        if kind == "channel_not_recorded":
            return web.json_response({
                "contract": HISTORY_CONTRACT, "read_only": True,
                "physical_write_capability": False, "online": True,
                "device_id": device.id, "samples": [],
                "history_unavailable": {
                    "category": "channel_not_recorded",
                    "reason": "channel_not_recorded_by_local_history",
                    "message": ("This channel is not recorded by the shared "
                                "local-acquisition history store"),
                    "detail": str(exc),
                },
            })
        return web.json_response({
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": False,
            "error_category": category, "error": str(exc), "samples": [],
        }, status=503)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc


def _recording_owner_client(device):
    from ari_sofar.local_acquisition.client import SnapshotClient
    interface = _local_snapshot_interface(device)
    if not getattr(interface, "token_file", None):
        raise web.HTTPServiceUnavailable(
            text="Local snapshot interface has no owner-only token configured")
    return SnapshotClient(
        interface.address or "127.0.0.1",
        port=int(interface.port or 18082),
        token_file=interface.token_file,
        use_tls=bool(interface.use_tls),
        ca_file=interface.ca_file,
        network_timeout_s=float(interface.network_timeout_s or 4.0),
        expected_device_id=device.id)


async def recording_sessions(request):
    device = _device(request)
    from ari_sofar.local_acquisition.client import SnapshotClientError
    try:
        client = _recording_owner_client(device)
    except web.HTTPException as exc:
        return web.json_response({"contract": "ari_sofar_operator_recording_sessions_v1",
                                  "online": False, "error": exc.text,
                                  "error_category": "local_snapshot_not_configured",
                                  "recording": False, "active": None},
                                 status=503)
    except SnapshotClientError as exc:
        return web.json_response({"contract": "ari_sofar_operator_recording_sessions_v1",
                                  "online": False, "error": str(exc),
                                  "recording": False, "active": None},
                                 status=503)
    try:
        result = await asyncio.to_thread(client.sessions)
        result["online"] = True
        result["viewer_source"] = "omarchy_local_owner"
        return web.json_response(result)
    except SnapshotClientError as exc:
        return web.json_response({"contract": "ari_sofar_operator_recording_sessions_v1",
                                  "online": False, "error": str(exc),
                                  "recording": False, "active": None},
                                 status=503)
    finally:
        client.close()


async def recording_session_start(request):
    device = _device(request)
    from ari_sofar.local_acquisition.client import SnapshotClientError
    try:
        payload = await request.json()
    except (ValueError, TypeError) as exc:
        raise web.HTTPBadRequest(text="JSON body required") from exc
    if not isinstance(payload, dict) or set(payload) - {
            "channels", "duration_s", "quota_bytes", "label"}:
        raise web.HTTPBadRequest(text="Unsupported recording session fields")
    client = None
    try:
        client = _recording_owner_client(device)
        result = await asyncio.to_thread(
            client.start_session,
            channels=payload.get("channels"),
            duration_s=payload.get("duration_s"),
            quota_bytes=payload.get("quota_bytes"),
            label=payload.get("label"))
        result["online"] = True
        return web.json_response(result)
    except web.HTTPException as exc:
        return web.json_response({"request_status": "failure",
                                  "online": False, "error": exc.text,
                                  "error_category": "local_snapshot_not_configured"},
                                 status=503)
    except SnapshotClientError as exc:
        status = 400 if exc.category in ("invalid_session", "session_failed",
                                         "configuration_error") else 503
        return web.json_response({"request_status": "failure",
                                  "online": False, "error": str(exc),
                                  "error_category": exc.category}, status=status)
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


async def recording_session_stop(request):
    device = _device(request)
    from ari_sofar.local_acquisition.client import SnapshotClientError
    try:
        payload = await request.json()
    except (ValueError, TypeError) as exc:
        raise web.HTTPBadRequest(text="JSON body required") from exc
    if not isinstance(payload, dict) or set(payload) - {"session_id"}:
        raise web.HTTPBadRequest(text="Unsupported recording session stop fields")
    client = None
    try:
        client = _recording_owner_client(device)
        result = await asyncio.to_thread(
            client.stop_session, payload.get("session_id"))
        result["online"] = True
        return web.json_response(result)
    except web.HTTPException as exc:
        return web.json_response({"request_status": "failure",
                                  "online": False, "error": exc.text,
                                  "error_category": "local_snapshot_not_configured"},
                                 status=503)
    except SnapshotClientError as exc:
        status = 409 if exc.category == "session_not_active" else 503
        return web.json_response({"request_status": "failure",
                                  "online": False, "error": str(exc),
                                  "error_category": exc.category}, status=status)
    finally:
        if client is not None:
            client.close()


async def recording_session_history(request):
    device = _device(request)
    from ari_sofar.local_acquisition.client import SnapshotClientError
    session_id = request.match_info.get("session_id", "")
    start, end = _range(request)
    limit = _bounded_int(request.query.get("limit", "1000"), "limit", 5000, 1)
    after = (_bounded_int(request.query.get("after"), "after", 2**63 - 1, 0)
             if "after" in request.query else None)
    include_raw = request.query.get("include_raw", "").strip().lower() in (
        "1", "true", "yes")
    channels = []
    for key in ("channel", "channels"):
        for value in request.query.getall(key, []):
            for part in value.split(","):
                if part.strip() and part.strip() not in channels:
                    channels.append(part.strip())
    client = None
    try:
        client = _recording_owner_client(device)
        result = await asyncio.to_thread(
            client.fetch_session_history, session_id,
            start=start, end=end, channels=channels or None, limit=limit,
            after=after, include_raw=include_raw)
        result["online"] = True
        return web.json_response(result)
    except web.HTTPException as exc:
        from ari_sofar.local_acquisition.recorder import HISTORY_CONTRACT
        return web.json_response({
            "contract": HISTORY_CONTRACT, "read_only": True,
            "physical_write_capability": False, "online": False,
            "error": exc.text,
            "error_category": "local_snapshot_not_configured",
            "samples": []}, status=503)
    except SnapshotClientError as exc:
        status = 400 if exc.category in ("invalid_session_query",
                                         "configuration_error") else 503
        return web.json_response({"online": False, "error": str(exc),
                                  "error_category": exc.category,
                                  "samples": []}, status=status)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    finally:
        if client is not None:
            client.close()


async def acquisition(request):
    device = _device(request)
    return web.json_response(_runtime(request).acquisition_status(device.id))


async def set_acquisition(request):
    device = _device(request)
    try:
        payload = await request.json()
    except (ValueError, TypeError) as exc:
        raise web.HTTPBadRequest(text="JSON body required") from exc
    if not isinstance(payload, dict):
        raise web.HTTPBadRequest(text="JSON object required")
    action = payload.get("action")
    if action not in ("pause", "resume"):
        raise web.HTTPBadRequest(text="action must be pause or resume")
    try:
        snapshot = await asyncio.to_thread(
            _runtime(request).set_acquisition, device.id, action)
    except AcquisitionControlError as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    return web.json_response(snapshot)


async def derived(request):
    device = _device(request)
    if getattr(device, "transport", None) == "shared_snapshot":
        latest = await _ari_snapshot_latest(request, device)
    else:
        latest = await _query(request, "latest", device.id)
    return web.json_response({"device_id": device.id, "cycle_id":
        latest["cycle"]["cycle_id"] if latest["cycle"] else None,
        "quantities": latest["derived"]})


async def energy(request):
    device = _device(request)
    channel = request.query.get("channel")
    catalogue = _runtime(request).catalogues.get(device.id)
    if not catalogue or channel not in {d.id for d in catalogue.definitions
                                         if d.unit == "W" and
                                         ("active_power" in d.id or
                                          d.id in {"pv1_power", "pv2_power", "battery1_power"})}:
        raise web.HTTPBadRequest(text="Select an active-power channel in watts")
    start, end = _range(request)
    if start == end:
        raise web.HTTPBadRequest(text="Energy interval must have positive duration")
    from ari_sofar.energy_accounting import (
        CHANNEL_ENERGY_COUNTERS, DIRECTIONAL_DEFINITION,
        ENERGY_ACCOUNTING_CONTRACT, INTERVAL_SEMANTICS,
        accumulate_energy_samples, directional_metadata,
    )
    start_dt = datetime.fromisoformat(start)
    end_dt = datetime.fromisoformat(end)
    if getattr(device, "transport", None) == "shared_snapshot":
        mapping = CHANNEL_ENERGY_COUNTERS.get(channel)
        metadata = directional_metadata(channel)
        total_seconds = max(0.0, (end_dt - start_dt).total_seconds())
        if mapping is None:
            return web.json_response({
                "device_id": device.id, "channel": channel,
                "status": "channel_not_integrated",
                "reason": "no_directional_summary_counter_mapping",
                "positive_kwh": None, "negative_kwh": None, "net_kwh": None,
                "requested_start": start, "requested_end": end,
                "total_seconds": total_seconds,
                "requested_duration_s": total_seconds,
                "source_convention": metadata["source_convention"],
                "directional_definition": dict(DIRECTIONAL_DEFINITION),
                "interval_semantics": INTERVAL_SEMANTICS,
                "accounting_contract": ENERGY_ACCOUNTING_CONTRACT,
                "truncated": False, "pages": 0,
            })
        positive_counter = mapping["positive"]
        negative_counter = mapping["negative"]
        net_counter = mapping.get("net")
        names = list(dict.fromkeys(
            name for name in (positive_counter, negative_counter, net_counter)
            if name))
        pagination = await _fetch_local_history_paginated(
            device, start=start, end=end, channels=names,
            include_raw=False)
        if not pagination["complete"]:
            return web.json_response({
                "device_id": device.id, "channel": channel,
                "status": "history_pagination_incomplete",
                "reason": "history_pagination_incomplete_or_truncated",
                "error": pagination.get("error"),
                "positive_kwh": None, "negative_kwh": None, "net_kwh": None,
                "requested_start": start, "requested_end": end,
                "total_seconds": total_seconds,
                "requested_duration_s": total_seconds,
                "coverage_fraction": 0.0,
                "coverage_seconds": 0.0,
                "sample_count": 0,
                "gap_count": 0,
                "pages": pagination["pages"],
                "truncated": True,
                "pagination": {
                    key: pagination.get(key)
                    for key in ("pages", "rows", "truncated", "complete",
                                "error", "resolution", "has_more")
                },
                "source_convention": metadata["source_convention"],
                "directional_definition": dict(DIRECTIONAL_DEFINITION),
                "interval_semantics": INTERVAL_SEMANTICS,
                "accounting_contract": ENERGY_ACCOUNTING_CONTRACT,
                "source": "omarchy_compact_summaries",
            })
        samples = pagination["samples"]
        acc = accumulate_energy_samples(
            samples, [positive_counter, negative_counter],
            start_dt, end_dt,
            require_coverage_fraction=0.0,
            min_aligned_ratio=0.9)
        available = bool(acc.get("available")) and \
            float(acc.get("valid_integrated_duration_s") or 0.0) > 0.0
        if bool(acc.get("available")) and not available:
            acc = dict(acc)
            acc["reason"] = "zero_valid_integrated_duration"
        status = "calculated" if available else "no_coverage"
        if not available and acc.get("reason"):
            if str(acc.get("reason")).startswith("legacy_"):
                status = "legacy_summary_unavailable"
            elif str(acc.get("reason")).startswith("integrity_error"):
                status = "integrity_error"
            elif str(acc.get("reason")).startswith("insufficient_coverage"):
                status = "insufficient_coverage"
            elif "boundary" in str(acc.get("reason")):
                status = "boundary_partial_unavailable"
            else:
                status = "no_exact_summary_coverage"
        positive_wh = float(acc["deltas"].get(positive_counter, 0.0)) if available else 0.0
        negative_wh = float(acc["deltas"].get(negative_counter, 0.0)) if available else 0.0
        from ari_sofar.energy_accounting import directional_kwh_from_counter_totals
        values = (directional_kwh_from_counter_totals(positive_wh, negative_wh)
                  if available else {
                      "positive_kwh": None, "negative_kwh": None, "net_kwh": None})
        if available:
            # Ensure arithmetic identity at API precision: net == pos + neg.
            values["net_kwh"] = values["positive_kwh"] + values["negative_kwh"]
        response = {
            "device_id": device.id, "channel": channel,
            "status": status,
            "reason": None if available else acc.get("reason"),
            "positive_kwh": values["positive_kwh"],
            "negative_kwh": values["negative_kwh"],
            "negative_magnitude_kwh": (
                -values["negative_kwh"] if available else None),
            "net_kwh": values["net_kwh"],
            "requested_start": start, "requested_end": end,
            "coverage_seconds": acc.get("valid_integrated_duration_s"),
            "total_seconds": total_seconds,
            "coverage_fraction": (
                acc.get("coverage_fraction_raw")
                if acc.get("coverage_fraction_raw") is not None else 0.0),
            "coverage_fraction_uncapped": (
                acc.get("coverage_fraction_raw")
                if acc.get("coverage_fraction_raw") is not None else 0.0),
            "sample_count": acc.get("capture_count") or 0,
            "capture_count": acc.get("capture_count") or 0,
            "capture_counts_by_channel": acc.get("capture_counts_by_channel"),
            "gap_count": acc.get("gap_count") or 0,
            "max_gap_s": acc.get("max_gap_s"),
            "requested_duration_s": acc.get("requested_duration_s"),
            "available_duration_s": acc.get("available_duration_s"),
            "valid_integrated_duration_s": acc.get("valid_integrated_duration_s"),
            "missing_duration_s": acc.get("missing_duration_s"),
            "excluded_duration_s": acc.get("excluded_duration_s"),
            "boundary_excluded_duration_s": acc.get("boundary_excluded_duration_s"),
            "common_start": acc.get("common_start"),
            "common_end": acc.get("common_end"),
            "actual_supported_interval": acc.get("actual_supported_interval"),
            "actual_supported_intervals": acc.get("actual_supported_intervals"),
            "available_intervals": acc.get("available_intervals"),
            "legacy_excluded": acc.get("legacy_excluded", 0),
            "legacy_interval_unavailable": bool(acc.get("legacy_excluded")),
            "duplicate_identical_count": acc.get("duplicate_identical_count", 0),
            "duplicate_conflict_count": acc.get("duplicate_conflict_count", 0),
            "boundary_excluded_count": acc.get("boundary_excluded_count", 0),
            "overcoverage": bool(acc.get("overcoverage")),
            "integrity_errors": list(acc.get("integrity_errors") or []),
            "exclusions": list(acc.get("exclusions") or []),
            "pages": pagination["pages"],
            "truncated": False,
            "pagination": {
                key: pagination.get(key)
                for key in ("pages", "rows", "truncated", "complete",
                            "error", "resolution", "has_more")
            },
            "positive_counter": positive_counter,
            "negative_counter": negative_counter,
            "net_counter": net_counter,
            "source_convention": metadata["source_convention"],
            "directional_definition": dict(DIRECTIONAL_DEFINITION),
            "interval_semantics": INTERVAL_SEMANTICS,
            "accounting_contract": ENERGY_ACCOUNTING_CONTRACT,
            "net_sign_convention": (
                "positive_kwh >= 0; negative_kwh <= 0; net_kwh = positive_kwh + negative_kwh"),
            "assumption": (
                "Exact piecewise-linear directional integration stored as "
                "compact summaries with actual sample interval bounds; only "
                "chunks fully inside the requested half-open interval are "
                "used, boundary partial chunks and legacy rows without bounds "
                "are explicitly excluded, coverage is never capped"),
            "source": "omarchy_compact_summaries",
        }
        return web.json_response(response)
    maximum_gap = float(device.poll_interval) * 2
    result = await _query(request, "energy", device.id, channel,
                          start, end, maximum_gap)
    if isinstance(result, Mapping):
        response = dict(result)
        metadata = directional_metadata(channel)
        response.setdefault("source_convention", metadata["source_convention"])
        response.setdefault("directional_definition", dict(DIRECTIONAL_DEFINITION))
        response.setdefault("interval_semantics", INTERVAL_SEMANTICS)
        response.setdefault("accounting_contract", ENERGY_ACCOUNTING_CONTRACT)
        response.setdefault(
            "net_sign_convention",
            "positive_kwh >= 0; negative_kwh <= 0; net_kwh = positive_kwh + negative_kwh")
        # Preserve the central signed arithmetic contract explicitly.
        if response.get("positive_kwh") is not None and \
                response.get("negative_kwh") is not None:
            response["positive_kwh"] = max(0.0, float(response["positive_kwh"]))
            response["negative_kwh"] = -abs(float(response["negative_kwh"]))
            if response.get("net_kwh") is not None:
                response["net_kwh"] = (
                    response["positive_kwh"] + response["negative_kwh"])
        return web.json_response(response)
    return web.json_response(result)


def _energy_balance_soc_summary_labor(summary: Mapping[str, Any],
                                       start: datetime, end: datetime) -> dict[str, Any]:
    first = summary.get("first") if isinstance(summary.get("first"), Mapping) else None
    last = summary.get("last") if isinstance(summary.get("last"), Mapping) else None
    count = int(summary.get("count") or 0)
    if not first or not last or count < 2:
        return {"available": False, "reason": "soc_history_unavailable",
                "value": None, "unit": "pp", "coverage_fraction": 0.0}
    first_ts = _dt_energy(first.get("response_received_at"))
    last_ts = _dt_energy(last.get("response_received_at"))
    first_value = _finite_energy(first.get("value"))
    last_value = _finite_energy(last.get("value"))
    if first_ts is None or last_ts is None or first_value is None or last_value is None:
        return {"available": False, "reason": "soc_value_missing",
                "value": None, "unit": "pp", "coverage_fraction": 0.0}
    duration = max(0.0, (end - start).total_seconds())
    span = max(0.0, (last_ts - first_ts).total_seconds())
    coverage = min(1.0, span / duration) if duration > 0 else 0.0
    if coverage < 0.5:
        return {"available": False,
                "reason": f"insufficient_soc_coverage_{coverage:.3f}",
                "value": None, "unit": "pp",
                "coverage_fraction": round(coverage, 4)}
    return {
        "available": True, "reason": None,
        "value": round(last_value - first_value, 2), "unit": "pp",
        "first_value": first_value, "last_value": last_value,
        "first_timestamp": first_ts.isoformat(),
        "last_timestamp": last_ts.isoformat(),
        "coverage_fraction": round(coverage, 4),
        "sample_count": count,
        "formula": "battery1_soc(last) − battery1_soc(first) over the selected window",
    }


def _dt_energy(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _finite_energy(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (
        float("inf"), float("-inf")) else None


BALANCE_ENERGY_CHANNELS = (
    "integrated_battery_net_wh",
    "integrated_pcu_1_lv_net_wh",
    "integrated_pcu_2_lv_net_wh",
)
BALANCE_SOC_CHANNEL = "battery1_soc"


def _balance_history_pagination(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: payload.get(key)
        for key in ("pages", "page_limit", "rows", "has_more",
                    "truncated", "complete", "error", "resolution")
    }


async def _fetch_balance_history(device, start_iso, end_iso, start_dt, end_dt):
    """Retrieve energy + SOC history with one combined bounded query.

    The combined query covers the common summary path in one network round
    trip.  When the 15-minute RAM ring is the active source the ring carries
    SOC but not integrated energy rows, so only the energy summaries are
    queried additionally.  Incomplete/truncated combined results fall back to
    the prior per-series query semantics so availability is not widened.
    """
    from .energy_balance import summarize_soc_samples
    energy_channels = list(BALANCE_ENERGY_CHANNELS)
    combined_channels = energy_channels + [BALANCE_SOC_CHANNEL]
    try:
        combined = await _fetch_local_history_paginated(
            device, start=start_iso, end=end_iso,
            channels=combined_channels, include_raw=False)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        return [], {
            "available": False, "reason": "soc_history_unavailable",
            "value": None, "unit": "pp", "coverage_fraction": 0.0,
        }, None, False, error, {
            "pages": 0, "rows": 0, "truncated": True,
            "complete": False, "error": error,
        }
    if combined.get("complete"):
        samples = combined.get("samples") or []
        energy_samples = [
            sample for sample in samples
            if isinstance(sample, Mapping) and
            sample.get("name") != BALANCE_SOC_CHANNEL]
        soc_samples = [
            sample for sample in samples
            if isinstance(sample, Mapping) and
            sample.get("name") == BALANCE_SOC_CHANNEL]
        resolution = combined.get("resolution")
        history_pagination = _balance_history_pagination(combined)
        soc = summarize_soc_samples(soc_samples, start_dt, end_dt)
        if not energy_samples and resolution == "raw_ram":
            try:
                energy_payload = await _fetch_local_history_paginated(
                    device, start=start_iso, end=end_iso,
                    channels=energy_channels, include_raw=False)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                return [], soc, resolution, False, error, {
                    **history_pagination, "complete": False, "error": error,
                    "truncated": True,
                }
            if not energy_payload.get("complete"):
                error = (energy_payload.get("error") or
                         "history_pagination_incomplete_or_truncated")
                return [], soc, energy_payload.get("resolution") or resolution, \
                    False, error, _balance_history_pagination(energy_payload)
            return (list(energy_payload.get("samples") or []), soc,
                    energy_payload.get("resolution") or resolution,
                    True, None, _balance_history_pagination(energy_payload))
        return (energy_samples, soc, resolution, True, None,
                history_pagination)
    # Complete failure before any page: preserve explicit unavailable results
    # without issuing two extra failing requests.
    if not combined.get("pages") and combined.get("error"):
        error = combined.get("error")
        return [], {
            "available": False, "reason": "soc_history_unavailable",
            "value": None, "unit": "pp", "coverage_fraction": 0.0,
        }, combined.get("resolution"), False, error, \
            _balance_history_pagination(combined)
    # Partial/truncated combined page: preserve prior per-series availability.
    history_error = None
    complete = True
    try:
        energy_payload = await _fetch_local_history_paginated(
            device, start=start_iso, end=end_iso,
            channels=energy_channels, include_raw=False)
        energy_samples = list(energy_payload.get("samples") or [])
        resolution = energy_payload.get("resolution")
        history_pagination = _balance_history_pagination(energy_payload)
        if not energy_payload.get("complete"):
            complete = False
            history_error = (energy_payload.get("error") or
                             "history_pagination_incomplete_or_truncated")
    except Exception as exc:
        complete = False
        history_error = f"{type(exc).__name__}: {exc}"
        energy_samples = []
        resolution = combined.get("resolution")
        history_pagination = {
            "pages": 0, "rows": 0, "truncated": True,
            "complete": False, "error": history_error,
        }
    try:
        soc_payload = await _fetch_local_history_paginated(
            device, start=start_iso, end=end_iso,
            channels=[BALANCE_SOC_CHANNEL], include_raw=False)
        if soc_payload.get("complete"):
            soc = summarize_soc_samples(
                list(soc_payload.get("samples") or []), start_dt, end_dt)
        else:
            soc = {
                "available": False,
                "reason": "soc_history_pagination_incomplete_or_truncated",
                "value": None, "unit": "pp", "coverage_fraction": 0.0,
            }
        resolution = resolution or soc_payload.get("resolution")
    except Exception as exc:
        history_error = history_error or f"{type(exc).__name__}: {exc}"
        soc = {"available": False, "reason": "soc_history_unavailable",
               "value": None, "unit": "pp", "coverage_fraction": 0.0}
    return (energy_samples, soc, resolution, complete, history_error,
            history_pagination)


async def battery_energy_balance(request):
    """Read-only Battery Energy Balance using existing snapshots/summaries."""
    from .energy_balance import (
        compute_energy_balance, extract_inverter_power, extract_pcu_modules,
    )
    device = _device(request)
    now = datetime.now(timezone.utc)
    window_s = _bounded_int(request.query.get("window_s", "3600"),
                            "window_s", 86400, 60)
    end_dt = _time(request.query["end"]) if "end" in request.query else now
    start_dt = _time(request.query["start"]) if "start" in request.query else \
        end_dt - timedelta(seconds=window_s)
    if start_dt >= end_dt:
        raise web.HTTPBadRequest(text="start must be before end")
    start_iso, end_iso = start_dt.isoformat(), end_dt.isoformat()
    raw_snapshot = None
    snapshot_error = None
    resolution = None
    history_error = None
    history_complete = True
    history_pagination: dict[str, Any] = {}
    if getattr(device, "transport", None) == "shared_snapshot":
        from .snapshot_views import (
            fetch_snapshot_for_device, project_latest_for_device,
        )
        catalogue = _runtime(request).catalogues.get(device.id)
        pcu_projection_error = None
        projection_valid = False
        try:
            raw_snapshot = await fetch_snapshot_for_device(device)
            latest_payload = await project_latest_for_device(
                device, raw_snapshot, catalogue)
            projection = latest_payload.get("projection_validation")
            projection_valid = bool(
                isinstance(projection, Mapping) and
                projection.get("catalogue_identity_valid") is True and
                projection.get("decode_withheld") is not True)
        except Exception as exc:
            snapshot_error = f"{type(exc).__name__}: {exc}"
            latest_payload = {"measurements": [], "blocks": []}
        inverter = await asyncio.to_thread(extract_inverter_power, latest_payload, now)
        modules = {}
        if snapshot_error is not None:
            pcu_projection_error = "snapshot_unavailable:" + snapshot_error
        elif not projection_valid:
            pcu_projection_error = "snapshot_projection_decode_withheld"
        else:
            try:
                modules = await asyncio.to_thread(
                    extract_pcu_modules, raw_snapshot, latest_payload, now)
            except Exception as exc:
                modules = {}
                pcu_projection_error = f"{type(exc).__name__}: {exc}"
        (energy_samples, soc, resolution, history_complete, history_error,
         history_pagination) = await _fetch_balance_history(
            device, start_iso, end_iso, start_dt, end_dt)
        source = {
            "snapshot": "omarchy_ram_snapshot",
            "history": "omarchy_compact_summaries",
            "read_only": True,
            "additional_modbus_requests": False,
            "snapshot_error": snapshot_error,
            "history_error": history_error,
            "pcu_projection_error": pcu_projection_error,
            "history_pagination": history_pagination,
        }
    else:
        latest_payload = await _query(request, "latest", device.id)
        inverter = extract_inverter_power(latest_payload, now)
        modules = {}
        energy_samples = []
        summary = await _query(request, "measurement_period_summary",
                               device.id, "battery1_soc", start_iso, end_iso)
        soc = _energy_balance_soc_summary_labor(summary, start_dt, end_dt)
        resolution = "viewer_sqlite_measurements"
        source = {
            "snapshot": "viewer_sqlite_latest",
            "history": "viewer_sqlite_measurements",
            "read_only": True,
            "additional_modbus_requests": False,
            "note": ("Labor has no Omarchy local integrated-energy summaries or "
                     "PCU telemetry; unavailable energy/PCU rows are reported "
                     "explicitly as —."),
        }
    payload = await asyncio.to_thread(
        compute_energy_balance,
        device_id=device.id, window_start=start_iso, window_end=end_iso,
        resolution=resolution, inverter=inverter, modules=modules,
        energy_history=energy_samples, soc=soc, source=source,
        history_complete=history_complete,
        pagination=history_pagination or None)
    return web.json_response(payload)


async def auxiliary_snapshots(request):
    device = _device(request)
    limit = _bounded_int(request.query.get("limit", 30), "limit", 100, 1)
    return web.json_response({"device_id": device.id,
        "snapshots": await _query(request, "auxiliary_snapshots", device.id, limit)})


def _redact_private_auxiliary_block(parameter_id, block):
    if parameter_id != "inverter_serial_14" or not isinstance(block, dict):
        return block
    return {**block, "raw_words": None, "value": None, "interpretation": None}


async def auxiliary_snapshot(request):
    device = _device(request)
    result = await _query(request, "auxiliary_snapshot", device.id,
                          request.match_info["snapshot_id"])
    if result is None:
        raise web.HTTPNotFound()
    result["blocks"] = [
        _redact_private_auxiliary_block(block.get("parameter_id"), block)
        for block in result["blocks"]
    ]
    return web.json_response(result)


async def auxiliary_comparison(request):
    """Persisted observations only. Never infer compatibility from equal raw words."""
    from ari_sofar.auxiliary import compare_auxiliary, load_auxiliary
    from pathlib import Path
    devices = [d.id for d in _runtime(request).settings.devices if d.enabled]
    if len(devices) != 2:
        raise web.HTTPBadRequest(text="Comparison requires two enabled devices")
    snapshots = {}
    for device_id in devices:
        rows = await _query(request, "auxiliary_snapshots", device_id, 1)
        snapshots[device_id] = (
            await _query(request, "auxiliary_snapshot", device_id, rows[0]["snapshot_id"])
            if rows else None)
    path = Path(__file__).parents[3] / AUXILIARY_COMPARISON_CATALOGUE
    if not path.is_file():
        from ari_sofar.resources import bundled_asset_path
        path = bundled_asset_path(AUXILIARY_COMPARISON_CATALOGUE) or path
    if path.is_file():
        definitions = {d.id: d for d in load_auxiliary(path).definitions}
    else:
        # Installed wheels may point their private registry at a different
        # catalogue directory. Compare only stored definitions, never invent a
        # current catalogue definition from a missing file.
        definitions = {}
    values = {}
    for device_id, evidence in snapshots.items():
        blocks = {b["parameter_id"]: b for b in evidence["blocks"]} if evidence else {}
        values[device_id] = blocks
    names = sorted(set(definitions) | set(values[devices[0]]) | set(values[devices[1]]))
    rows = []
    for parameter in names:
        definition = definitions.get(parameter)
        pair = []
        for device_id in devices:
            evidence = snapshots[device_id]
            block = values[device_id].get(parameter)
            pair.append(None if block is None else {
                **block, "parameter_id": parameter,
                "status": block["outcome"] if block["decode_outcome"] == "success"
                else "decode_" + block["decode_outcome"],
                "definition_key": (f'{evidence["snapshot"]["catalogue_id"]}@'
                                   f'{evidence["snapshot"]["catalogue_version"]}:'
                                   f'{block["definition_source"]}'),
                "snapshot_id": evidence["snapshot"]["snapshot_id"],
                "catalogue_id": evidence["snapshot"]["catalogue_id"],
                "catalogue_version": evidence["snapshot"]["catalogue_version"],
                "compatibility_status": evidence["snapshot"]["compatibility_status"]})
        same_raw_definition = (all(p and p["status"] == "success" for p in pair) and
                               pair[0]["definition_key"] == pair[1]["definition_key"] and
                               pair[0]["decoder_version"] == pair[1]["decoder_version"] and
                               pair[0]["unit"] == pair[1]["unit"])
        rows.append({"parameter_id": parameter,
                     "category": definition.category if definition else "historical_definition_only",
                     devices[0]: _redact_private_auxiliary_block(parameter, pair[0]),
                     devices[1]: _redact_private_auxiliary_block(parameter, pair[1]),
                     "comparison": compare_auxiliary(*pair),
                     "observed_raw_relation": (
                         "same_original_words" if pair[0]["raw_words"] == pair[1]["raw_words"]
                         else "different_original_words") if same_raw_definition else None})
    return web.json_response({"devices": devices, "parameters": rows,
                              "physical_request": False})


async def operating_transitions(request):
    device = _device(request)
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > timedelta(hours=1):
        raise web.HTTPBadRequest(text="Transition window must be no longer than 60 minutes")
    limit = _bounded_int(request.query.get("limit", 100), "limit", 200, 1)
    return web.json_response(await _query(
        request, "operating_transitions", device.id, start, end, limit))


async def auxiliary_counter_increments(request):
    device = _device(request)
    start_id = request.query.get("start_snapshot")
    end_id = request.query.get("end_snapshot")
    if not start_id or not end_id or len(start_id) > 80 or len(end_id) > 80:
        raise web.HTTPBadRequest(text="Two bounded snapshot IDs are required")
    result = await _query(request, "auxiliary_counter_increments",
                          device.id, start_id, end_id)
    if result is None:
        raise web.HTTPNotFound()
    return web.json_response(result)


async def meters(request):
    runtime = _runtime(request)
    rows = []
    for meter in runtime.meters:
        catalogue = runtime.meter_catalogues.get(meter.meter_id)
        if catalogue is None:
            rows.append({**meter.public_identity(),
                         "catalogue": {"id": meter.catalogue, "version": None},
                         "installation_known": any(
                             d.id == meter.installation_id
                             for d in runtime.settings.devices),
                         "data": None,
                         "passive_receive_only": True,
                         "transmit_capability": "absent",
                         "status": "catalogue_unavailable"})
        else:
            rows.append(await _meter_status(request, meter, catalogue))
    return web.json_response({
        "meters": rows,
        "configured": bool(rows),
        "passive_receive_only": True,
        "note": ("CHINT meter evidence is independent of inverter evidence. "
                 "Browsers only query persisted observations and raw frames."),
    })


async def meter_latest(request):
    meter, catalogue = _meter(request)
    queries = _runtime(request).meter_queries
    if queries is None or not queries.available:
        raise web.HTTPNotFound(text="Meter database is not configured")
    result = await _meter_query(request, "latest", meter.meter_id, catalogue)
    result["meter"] = await _meter_status(request, meter, catalogue)
    result["available_channels"] = [
        {"id": d.id, "category": d.category, "unit": d.unit,
         "data_type": d.data_type}
        for d in catalogue.definitions]
    result["catalogue"] = {"id": catalogue.id, "version": catalogue.version}
    return web.json_response(result)


async def meter_history(request):
    meter, catalogue = _meter(request)
    queries = _runtime(request).meter_queries
    if queries is None or not queries.available:
        raise web.HTTPNotFound(text="Meter database is not configured")
    channel = request.query.get("channel")
    if not channel or catalogue.by_id(channel) is None:
        raise web.HTTPBadRequest(text="Unknown meter measurement channel")
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > timedelta(hours=1):
        raise web.HTTPBadRequest(text="History window must be no longer than 60 minutes")
    limit = _bounded_int(request.query.get("limit", 600), "limit", 2000, 1)
    cursor = (request.query.get("cursor")
              and _bounded_int(request.query.get("cursor"), "cursor", 2**63 - 1, 1))
    after = request.query.get("after", "").lower() in ("1", "true", "yes")
    return web.json_response(await _meter_query(
        request, "history", meter.meter_id, channel, start, end, limit,
        cursor, after))


async def meter_sessions(request):
    meter, _ = _meter(request)
    if (_runtime(request).meter_queries is None or
            not _runtime(request).meter_queries.available):
        raise web.HTTPNotFound(text="Meter database is not configured")
    limit = _bounded_int(request.query.get("limit", 20), "limit", 100, 1)
    return web.json_response({"meter_id": meter.meter_id,
        "sessions": await _meter_query(request, "sessions", meter.meter_id, limit)})


async def meter_session(request):
    meter, _ = _meter(request)
    if (_runtime(request).meter_queries is None or
            not _runtime(request).meter_queries.available):
        raise web.HTTPNotFound(text="Meter database is not configured")
    result = await _meter_query(request, "session", meter.meter_id,
                          request.match_info["session_id"])
    if result is None:
        raise web.HTTPNotFound()
    return web.json_response(result)


async def meter_frames(request):
    meter, _ = _meter(request)
    if (_runtime(request).meter_queries is None or
            not _runtime(request).meter_queries.available):
        raise web.HTTPNotFound(text="Meter database is not configured")
    limit = _bounded_int(request.query.get("limit", 200), "limit", 1000, 1)
    session_id = request.query.get("session_id")
    return web.json_response({"meter_id": meter.meter_id,
        "session_id": session_id,
        "frames": await _meter_query(request, "frames", meter.meter_id, session_id, limit),
        "note": "Original observed bytes are preserved; no repair or normalisation."})


async def meter_exchanges(request):
    meter, _ = _meter(request)
    if (_runtime(request).meter_queries is None or
            not _runtime(request).meter_queries.available):
        raise web.HTTPNotFound(text="Meter database is not configured")
    limit = _bounded_int(request.query.get("limit", 200), "limit", 1000, 1)
    session_id = request.query.get("session_id")
    return web.json_response({"meter_id": meter.meter_id,
        "session_id": session_id,
        "exchanges": await _meter_query(request, "exchanges", meter.meter_id,
                                  session_id, limit)})


async def meter_catalogue(request):
    meter, catalogue = _meter(request)
    from dataclasses import asdict
    return web.json_response({
        "meter_id": meter.meter_id,
        "id": catalogue.id, "version": catalogue.version,
        "research_only": True,
        "definitions": [asdict(d) for d in catalogue.definitions]})


async def meter_comparison(request):
    from ari_sofar.chint.comparison import compare
    meter, catalogue = _meter(request)
    runtime = _runtime(request)
    if runtime.meter_queries is None or not runtime.meter_queries.available:
        raise web.HTTPNotFound(text="Meter database is not configured")
    if not any(d.id == meter.installation_id for d in runtime.settings.devices):
        raise web.HTTPBadRequest(text="Meter installation is not a configured device")
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > timedelta(hours=1):
        raise web.HTTPBadRequest(text="Comparison window must be no longer than 60 minutes")
    try:
        tolerance = float(request.query.get("tolerance_s", 2.0))
    except ValueError as exc:
        raise web.HTTPBadRequest(text="Invalid tolerance") from exc
    if not 0.1 <= tolerance <= 60:
        raise web.HTTPBadRequest(text="tolerance_s must be 0.1..60")
    try:
        result = await asyncio.to_thread(
            compare, runtime.meter_queries.path, runtime.queries.path,
            meter.meter_id, meter.installation_id, catalogue, start, end,
            tolerance_s=tolerance)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    result["device_id"] = meter.installation_id
    return web.json_response(result)


def _export_filename(device_id, layer, format_):
    return f"ari-sofar-{device_id}-{layer}.{format_}"


def _export_content_type(format_):
    return ("application/x-ndjson; charset=utf-8" if format_ == "jsonl"
            else "text/csv; charset=utf-8")


def _export_too_long_message():
    return (f"HTTP export is limited to {HTTP_EXPORT_MAX_HOURS} hours per request. "
            "Use the CLI export command (ari-sofar export ...) for longer intervals.")


def _export_too_many_message():
    return (f"Too many concurrent HTTP exports (maximum {HTTP_EXPORT_MAX_CONCURRENT}). "
            "Wait for an export to finish or use the CLI export command.")


SHARED_EXPORT_MAX_SAMPLES = 250_000


def _export_parse_ts(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _export_sample_ts(sample):
    for key in ("recorded_at", "response_received_at", "request_started_at"):
        stamp = _export_parse_ts(sample.get(key))
        if stamp is not None:
            return stamp
    return None


async def _fetch_shared_history_pages(device, *, start, end, include_raw=False):
    """Fetch all pages through the existing authenticated snapshot client."""
    samples = []
    after = None
    seen = set()
    pages = 0
    resolution = None
    history_source = None
    retention = None
    page_limit = 1000 if include_raw else LOCAL_HISTORY_PAGE_LIMIT
    while True:
        if pages >= LOCAL_HISTORY_MAX_PAGES:
            raise web.HTTPServiceUnavailable(
                text="Shared-snapshot history unavailable: maximum page count exceeded")
        try:
            page = await _fetch_local_history(
                device, start=start, end=end, channels=None,
                limit=page_limit, after=after,
                include_raw=include_raw)
        except Exception as exc:
            raise web.HTTPServiceUnavailable(
                text=f"Shared-snapshot history unavailable: {exc}") from exc
        if not isinstance(page, Mapping):
            raise web.HTTPServiceUnavailable(
                text="Shared-snapshot history unavailable: invalid history response")
        if page.get("query_error"):
            raise web.HTTPServiceUnavailable(
                text=f"Shared-snapshot history unavailable: {page['query_error']}")
        resolution = resolution or page.get("resolution")
        history_source = history_source or page.get("history_source")
        retention = retention or page.get("retention")
        page_samples = list(page.get("samples") or [])
        if len(samples) + len(page_samples) > SHARED_EXPORT_MAX_SAMPLES:
            raise web.HTTPServiceUnavailable(
                text=("Shared-snapshot history export incomplete: exceeds "
                      f"{SHARED_EXPORT_MAX_SAMPLES} samples"))
        samples.extend(page_samples)
        pages += 1
        if not page.get("has_more"):
            break
        next_after = page.get("next_after")
        if isinstance(next_after, bool) or not isinstance(next_after, int) \
                or next_after in seen:
            raise web.HTTPServiceUnavailable(
                text="Shared-snapshot history export incomplete: pagination cursor missing or repeated")
        seen.add(next_after)
        after = next_after
    return {
        "samples": samples, "resolution": resolution,
        "history_source": history_source, "retention": retention,
        "pages": pages,
    }


def _shared_history_samples_for_window(samples, start_dt, end_dt,
                                       *, summary=None):
    selected = []
    for sample in samples:
        if not isinstance(sample, Mapping):
            continue
        resolution = sample.get("resolution")
        source = sample.get("source")
        if summary is True and resolution not in ("minute", "hour", "day"):
            continue
        if summary is False and (resolution in ("minute", "hour", "day") or
                                 source == "omarchy_summary"):
            continue
        stamp = _export_sample_ts(sample)
        if stamp is None or stamp < start_dt or stamp > end_dt:
            continue
        selected.append(dict(sample))
    return selected


async def _shared_export_decoded_history(device, start, end):
    start_dt = _export_parse_ts(start)
    end_dt = _export_parse_ts(end)
    if start_dt is None or end_dt is None:
        raise web.HTTPServiceUnavailable(
            text="Shared-snapshot history unavailable: invalid time range")
    summary_end = end_dt + timedelta(seconds=1)
    summary_start = start_dt
    if summary_end - summary_start <= timedelta(seconds=900):
        # The owner chooses summaries only above the 900 s RAM window; request
        # a slightly wider span and filter back to the exact export window.
        summary_start = summary_end - timedelta(seconds=902)
    summary_page = await _fetch_shared_history_pages(
        device, start=summary_start.isoformat(), end=summary_end.isoformat())
    summaries = _shared_history_samples_for_window(
        summary_page["samples"], start_dt, end_dt, summary=True)
    retention = summary_page.get("retention") or {}
    if not summaries:
        minute_days = retention.get("summary_retention_days", 7)
        hour_days = retention.get("hour_retention_days", 730)
        day_days = retention.get("day_retention_days", 3650)
        now = datetime.now(timezone.utc)
        try:
            minute_days = int(minute_days)
            hour_days = int(hour_days)
            day_days = int(day_days)
        except (TypeError, ValueError):
            minute_days, hour_days, day_days = 7, 730, 3650
        if end_dt < now - timedelta(days=minute_days) and \
                end_dt >= now - timedelta(days=hour_days):
            # Force the owner's hourly summary resolution for older windows.
            hour_end = max(end_dt + timedelta(seconds=1),
                           start_dt + timedelta(days=2, seconds=2))
            hour_end = min(hour_end, start_dt + timedelta(days=89))
            if hour_end > start_dt:
                hour_page = await _fetch_shared_history_pages(
                    device, start=start_dt.isoformat(), end=hour_end.isoformat())
                summaries = [
                    sample for sample in _shared_history_samples_for_window(
                        hour_page["samples"], start_dt, end_dt, summary=True)
                    if sample.get("resolution") == "hour"]
        if not summaries and \
                end_dt < now - timedelta(days=hour_days) and \
                end_dt >= now - timedelta(days=day_days):
            # Force the owner's daily summary resolution for long-retention windows.
            day_end = max(end_dt + timedelta(seconds=1),
                          start_dt + timedelta(days=91))
            day_page = await _fetch_shared_history_pages(
                device, start=start_dt.isoformat(), end=day_end.isoformat())
            summaries = [
                sample for sample in _shared_history_samples_for_window(
                    day_page["samples"], start_dt, end_dt, summary=True)
                if sample.get("resolution") == "day"]
    ring_start = max(start_dt, end_dt - timedelta(seconds=900))
    ring_page = await _fetch_shared_history_pages(
        device, start=ring_start.isoformat(), end=end_dt.isoformat())
    ring = _shared_history_samples_for_window(
        ring_page["samples"], start_dt, end_dt, summary=False)
    return {"summaries": summaries, "ram_ring": ring}


async def _shared_export_raw_history(device, start, end):
    start_dt = _export_parse_ts(start)
    end_dt = _export_parse_ts(end)
    if start_dt is None or end_dt is None:
        raise web.HTTPServiceUnavailable(
            text="Shared-snapshot history unavailable: invalid time range")
    ring_start = max(start_dt, end_dt - timedelta(seconds=900))
    ring_page = await _fetch_shared_history_pages(
        device, start=ring_start.isoformat(), end=end_dt.isoformat(),
        include_raw=True)
    ring = _shared_history_samples_for_window(
        ring_page["samples"], start_dt, end_dt, summary=False)
    return {"raw_ring": ring}


async def export(request):
    device = _device(request)
    format_ = request.query.get("format", "csv")
    layer = request.query.get("layer", "decoded")
    if layer not in ("decoded", "raw", "calculated") or format_ not in ("csv", "jsonl") or (
            layer in ("decoded",) and format_ != "csv"):
        raise web.HTTPBadRequest(text="Unsupported export layer/format")
    start, end = _range(request)
    if datetime.fromisoformat(end) - datetime.fromisoformat(start) > HTTP_EXPORT_MAX_DURATION:
        raise web.HTTPBadRequest(text=_export_too_long_message())
    runtime = _runtime(request)
    if runtime.active_exports >= HTTP_EXPORT_MAX_CONCURRENT:
        raise web.HTTPTooManyRequests(text=_export_too_many_message())
    headers = {"Content-Type": _export_content_type(format_),
               "Content-Disposition":
               f'attachment; filename="{_export_filename(device.id, layer, format_)}"'}
    if request.method == "HEAD":
        # Lightweight validation preflight for the browser; performs no DB read.
        return web.Response(status=204, headers=headers)
    shared_history = None
    if getattr(device, "transport", None) == "shared_snapshot" and \
            layer in ("decoded", "raw"):
        if layer == "decoded":
            shared_history = await _shared_export_decoded_history(
                device, start, end)
        else:
            shared_history = await _shared_export_raw_history(
                device, start, end)
    from ari_sofar.evidence_export import export_lines
    queries = runtime.queries
    response = web.StreamResponse(headers=headers)
    loop = asyncio.get_running_loop()
    out_queue = queue.Queue(maxsize=EXPORT_QUEUE_CHUNKS)
    wake = asyncio.Event()
    stop = threading.Event()
    errors = []

    def put_chunk(chunk):
        while not stop.is_set():
            try:
                out_queue.put(chunk, timeout=0.05)
                loop.call_soon_threadsafe(wake.set)
                return True
            except queue.Full:
                continue
        return False

    def produce():
        # The read-only SQLite connection is created, used and closed entirely
        # on this producer thread. Chunks are bounded; backpressure from the
        # response writer blocks this thread rather than accumulating memory.
        try:
            with queries.connect() as db:
                buffer = []
                size = 0
                if shared_history is None:
                    lines = export_lines(
                        db, device.id, layer, format_, start, end)
                else:
                    lines = export_lines(
                        db, device.id, layer, format_, start, end,
                        shared_history=shared_history)
                for line in lines:
                    if stop.is_set():
                        break
                    data = line.encode("utf-8")
                    buffer.append(data)
                    size += len(data)
                    if size >= EXPORT_CHUNK_BYTES:
                        if not put_chunk(b"".join(buffer)):
                            return
                        buffer = []
                        size = 0
                if buffer and not stop.is_set():
                    put_chunk(b"".join(buffer))
        except BaseException as exc:  # surfaced to the consumer/request
            errors.append(exc)
        finally:
            if not stop.is_set():
                while not stop.is_set():
                    try:
                        out_queue.put(_EXPORT_DONE, timeout=0.05)
                        break
                    except queue.Full:
                        continue
                loop.call_soon_threadsafe(wake.set)

    thread = threading.Thread(target=produce, name="sofar-export", daemon=True)
    runtime.active_exports += 1
    try:
        thread.start()
        # Wait for the first chunk/done signal before committing response
        # headers so an immediate serialization/query failure is returned as
        # a clean HTTP error instead of a 200 partial CSV body.
        first = None
        while True:
            while out_queue.empty():
                wake.clear()
                if not out_queue.empty():
                    continue
                await wake.wait()
            item = out_queue.get_nowait()
            if item is _EXPORT_DONE:
                if errors:
                    raise web.HTTPInternalServerError(
                        text="Export failed before data was sent.")
                break
            first = item
            break
        await response.prepare(request)
        if first is not None:
            await response.write(first)
        while True:
            while out_queue.empty():
                wake.clear()
                if not out_queue.empty():
                    continue
                await wake.wait()
            item = out_queue.get_nowait()
            if item is _EXPORT_DONE:
                break
            await response.write(item)
        if errors:
            raise errors[0]
        await response.write_eof()
        return response
    finally:
        stop.set()
        loop.call_soon_threadsafe(wake.set)
        # Yield to the event loop while the producer observes stop and closes
        # its connection; never block the loop or create an executor worker
        # solely to join this thread.
        deadline = loop.time() + 5.0
        while thread.is_alive() and loop.time() < deadline:
            await asyncio.sleep(0.01)
        runtime.active_exports = max(0, runtime.active_exports - 1)


async def storage(request):
    runtime = _runtime(request)
    return web.json_response(await asyncio.to_thread(runtime.storage_status))


async def storage_retention(request):
    runtime = _runtime(request)
    try:
        payload = await request.json()
    except (ValueError, TypeError) as exc:
        raise web.HTTPBadRequest(text="JSON body required") from exc
    if not isinstance(payload, dict) or "hours" not in payload:
        raise web.HTTPBadRequest(text="hours is required")
    value = payload["hours"]
    if isinstance(value, bool) or not (
            value in (None, "unlimited") or
            (isinstance(value, int) and value in RETENTION_HOURS)):
        raise web.HTTPBadRequest(text="hours must be 6, 12, 24, 48, 168 or 'unlimited'")
    confirm = payload.get("confirm", False)
    if not isinstance(confirm, bool):
        raise web.HTTPBadRequest(text="confirm must be a boolean")
    try:
        policy, stats = await asyncio.to_thread(
            runtime.set_retention, value, confirm=confirm)
    except RetentionConfirmationRequired as exc:
        raise web.HTTPConflict(text=str(exc)) from exc
    except RetentionError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({"ok": True, "policy": policy, "stats": stats})


def register_routes(app):
    app.router.add_get("/api/v1/version", version)
    app.router.add_get("/api/v1/application", application_revision)
    app.router.add_get("/api/v1/compatibility", compatibility)
    app.router.add_get("/api/v1/storage", storage)
    app.router.add_post("/api/v1/storage/retention", storage_retention)
    app.router.add_get("/api/v1/devices", devices)
    app.router.add_get("/api/v1/devices/{device_id}/latest", latest)
    app.router.add_get("/api/v1/devices/{device_id}/history", history)
    app.router.add_get("/api/v1/devices/{device_id}/history/series", series)
    app.router.add_get("/api/v1/devices/{device_id}/calculated-samples/{block_id}",
                       calculated_sample)
    app.router.add_get("/api/v1/devices/{device_id}/samples/{measurement_id}", sample)
    app.router.add_get("/api/v1/devices/{device_id}/cycles/{cycle_id}", cycle)
    app.router.add_get("/api/v1/devices/{device_id}/raw", raw)
    app.router.add_get("/api/v1/devices/{device_id}/catalogue", catalogue)
    app.router.add_get("/api/v1/devices/{device_id}/diagnostics", diagnostics)
    app.router.add_get("/api/v1/devices/{device_id}/acquisition", acquisition)
    app.router.add_get("/api/v1/devices/{device_id}/local-history",
                       local_history)
    app.router.add_get("/api/v1/devices/{device_id}/omarchy-history",
                       local_history)
    app.router.add_get("/api/v1/devices/{device_id}/recording-sessions",
                       recording_sessions)
    app.router.add_post("/api/v1/devices/{device_id}/recording-sessions/start",
                        recording_session_start)
    app.router.add_post("/api/v1/devices/{device_id}/recording-sessions/stop",
                        recording_session_stop)
    app.router.add_get(
        "/api/v1/devices/{device_id}/recording-sessions/{session_id}/history",
        recording_session_history)
    app.router.add_put("/api/v1/devices/{device_id}/acquisition", set_acquisition)
    app.router.add_get("/api/v1/devices/{device_id}/extended-diagnostics",
                       extended_diagnostics)
    app.router.add_get("/api/v1/devices/{device_id}/diagnostic-history",
                       diagnostic_history)
    app.router.add_get("/api/v1/devices/{device_id}/derived", derived)
    app.router.add_get("/api/v1/devices/{device_id}/energy", energy)
    app.router.add_get("/api/v1/devices/{device_id}/battery-energy-balance",
                       battery_energy_balance)
    app.router.add_get("/api/v1/devices/{device_id}/auxiliary/snapshots", auxiliary_snapshots)
    app.router.add_get("/api/v1/devices/{device_id}/auxiliary/snapshots/{snapshot_id}",
                       auxiliary_snapshot)
    app.router.add_get("/api/v1/auxiliary/comparison", auxiliary_comparison)
    app.router.add_get("/api/v1/devices/{device_id}/operating-transitions",
                       operating_transitions)
    app.router.add_get("/api/v1/devices/{device_id}/auxiliary/counter-increments",
                       auxiliary_counter_increments)
    app.router.add_get("/api/v1/meters", meters)
    app.router.add_get("/api/v1/meters/{meter_id}/latest", meter_latest)
    app.router.add_get("/api/v1/meters/{meter_id}/history", meter_history)
    app.router.add_get("/api/v1/meters/{meter_id}/sessions", meter_sessions)
    app.router.add_get("/api/v1/meters/{meter_id}/sessions/{session_id}", meter_session)
    app.router.add_get("/api/v1/meters/{meter_id}/frames", meter_frames)
    app.router.add_get("/api/v1/meters/{meter_id}/exchanges", meter_exchanges)
    app.router.add_get("/api/v1/meters/{meter_id}/catalogue", meter_catalogue)
    app.router.add_get("/api/v1/meters/comparison", meter_comparison)
    app.router.add_get("/api/v1/export", export)
