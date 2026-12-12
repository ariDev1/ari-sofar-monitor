"""Versioned read-only HTTP API. No physical device commands are exposed."""
import asyncio
from datetime import datetime, timedelta, timezone
import json

from aiohttp import web
from ari_sofar import __version__
from ari_sofar.battery import inferred_nominal_capacity
from .capability import ac_capability
from .keys import RUNTIME

# Repository-root research catalogue. Installed deployments may not ship it;
# comparison then reports only stored definitions rather than inventing one.
AUXILIARY_COMPARISON_CATALOGUE = (
    "registers/sofar_g3_aux_122_candidate3.toml")


def _runtime(request):
    return request.app[RUNTIME]


def _device(request):
    device_id = request.match_info.get("device_id", request.query.get("device"))
    device = next((d for d in _runtime(request).settings.devices if d.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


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


def _battery_capacity_inference(discovery):
    values = discovery.get("values", {})
    manufacturer = values.get("bms_manufacturer", {}).get("value")
    layout = values.get("bms_pack_layout", {}).get("value")
    return inferred_nominal_capacity(manufacturer, layout)


def _metadata(device, discovery=None):
    # Do not expose logger or inverter serials in the browser or exported fixtures.
    discovery = discovery or {"values": {}, "last_attempt_at": None,
                              "serial_observed": False, "serial_matches_config": None}
    for entry in discovery["values"].values():
        entry["stale"] = (datetime.now(timezone.utc) -
                          datetime.fromisoformat(entry["observed_at"])).total_seconds() > (
                              device.metadata_interval_s * 2)
    return {"id": device.id, "name": device.name, "model": device.model,
            "firmware": device.firmware, "transport": device.transport,
            "address": device.address, "port": device.port, "poll_interval": device.poll_interval,
            "enabled": device.enabled, "catalogue": device.catalogue,
            "battery_capacity_kwh": device.battery_capacity_kwh,
            "battery_capacity_source": ("configured_reference" if device.battery_capacity_kwh is not None
                                        else None),
            "battery_capacity_inferred": _battery_capacity_inference(discovery),
            "installation_description": (device.installation_description or
                                         device.experimental_configuration),
            "discovery": discovery,
            "metadata_interval_s": device.metadata_interval_s}


async def version(request):
    """The running backend version; the only value the frontend may display."""
    return web.json_response({"version": __version__, "api": "v1"})


async def devices(request):
    runtime = _runtime(request)
    devices = [d for d in runtime.settings.devices]
    discoveries = await asyncio.gather(*(
        _query(request, "latest_metadata", d.id, d.inverter_serial) for d in devices))
    return web.json_response({"devices": [_metadata(d, discovery) for d, discovery in
                                          zip(devices, discoveries)],
                              "invalid_devices": list(runtime.settings.invalid_devices),
                              "workers": list(runtime.workers)})


async def latest(request):
    device = _device(request)
    snapshot = await _query(request, "latest", device.id)
    catalogue = _runtime(request).catalogues.get(device.id)
    ac_block = next((block for block in snapshot["blocks"]
                     if block["name"] == "ac"), None)
    snapshot["ac_capability"] = ac_capability(
        ac_block, catalogue.definitions if catalogue else ())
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
    return web.json_response(await _query(request, "history", device.id, channel,
                                           start, end, limit, cursor))


async def series(request):
    device = _device(request)
    channel = request.query.get("channel")
    catalogue = _runtime(request).catalogues.get(device.id)
    calculated = (channel and
                  (channel in {"pv_interface_combined_power"} or
                   channel in {f"inverter_{kind}_{phase}" for kind in
                               ("apparent_power", "calculated_pf", "non_active_power")
                               for phase in ("l1", "l2", "l3")}))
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
    if calculated:
        result = await _query(request, "calculated_series", device.id, channel,
                              start, end, limit, cursor if before else None,
                              cursor if after else None, catalogue.id, catalogue.version)
    else:
        result = await _query(request, "series", device.id, channel, start, end, limit,
                              cursor if before else None, cursor if after else None)
    result["failures"] = await _query(request, "series_failures", device.id, channel, start, end)
    # Historical definitions are not reconstructed from the current catalogue.
    for measurement in result["samples"]:
        if calculated:
            measurement["location"] = ("PV interface" if channel.startswith("pv_")
                                        else "inverter AC")
            measurement["definition_status"] = "calculated_from_stored_sources"
            continue
        if (measurement["catalogue_id"], measurement["catalogue_version"]) == (
                catalogue.id, catalogue.version):
            definition = next((d for d in catalogue.definitions if d.id == channel), None)
            measurement["location"] = definition.location if definition else None
            measurement["definition_status"] = "current_catalogue_identity_matches"
        else:
            measurement["location"] = None
            measurement["definition_status"] = "historical_definition_unavailable"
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


async def raw(request):
    device = _device(request)
    result = await _query(request, "raw", device.id, request.query.get("cycle_id"))
    if result is None:
        raise web.HTTPNotFound()
    block_name = request.query.get("block", "all")
    if block_name not in ("all", "ac", "pv", "battery", "connection"):
        raise web.HTTPBadRequest(text="Unknown block")
    if block_name != "all":
        result["blocks"] = [b for b in result["blocks"] if b["name"] == block_name]
    decoded_cycle = (await _query(request, "cycle", device.id, result["cycle_id"])
                     if result["cycle_id"] else None)
    measurements = decoded_cycle["measurements"] if decoded_cycle else []
    definitions = _runtime(request).catalogues.get(device.id)
    if definitions:
        for block in result["blocks"]:
            words = block["raw_words"]
            block["registers"] = []
            block["current_catalogue_mapping_matches_evidence"] = (
                block["catalogue_id"] == definitions.id and
                block["catalogue_version"] == definitions.version)
            if words is None:
                continue
            for offset, word in enumerate(words):
                address = block["start_address"] + offset
                # Never attach a newer catalogue's definitions to historical raw evidence.
                definition = (definitions.at(address)
                              if block["current_catalogue_mapping_matches_evidence"] else None)
                decoded = next((m for m in measurements if m["block_id"] == block["block_id"]
                                and m["raw_address"] <= address <
                                m["raw_address"] + len(m["raw_words"])), None)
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
    details = await _query(request, "diagnostics", device.id)
    details["worker_running"] = device.id in _runtime(request).workers and not (
        _runtime(request).workers[device.id].done())
    details["poll_interval"] = device.poll_interval
    details["catalogue"] = device.catalogue
    details["last_worker_error"] = _runtime(request).last_errors.get(device.id)
    return web.json_response(details)


async def derived(request):
    device = _device(request)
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
    maximum_gap = float(device.poll_interval) * 2
    return web.json_response(await _query(request, "energy", device.id, channel,
                                           start, end, maximum_gap))


async def auxiliary_snapshots(request):
    device = _device(request)
    limit = _bounded_int(request.query.get("limit", 30), "limit", 100, 1)
    return web.json_response({"device_id": device.id,
        "snapshots": await _query(request, "auxiliary_snapshots", device.id, limit)})


async def auxiliary_snapshot(request):
    device = _device(request)
    result = await _query(request, "auxiliary_snapshot", device.id,
                          request.match_info["snapshot_id"])
    if result is None:
        raise web.HTTPNotFound()
    if result["snapshot"]["kind"] == "device_metadata":
        for block in result["blocks"]:
            if block["parameter_id"] == "inverter_serial_14":
                block["raw_words"] = None
                block["value"] = None
                block["interpretation"] = None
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
                     devices[0]: pair[0], devices[1]: pair[1],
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


async def export(request):
    device = _device(request)
    format_ = request.query.get("format", "csv")
    layer = request.query.get("layer", "decoded")
    if layer not in ("decoded", "raw") or format_ not in ("csv", "jsonl") or (
            layer == "decoded" and format_ != "csv"):
        raise web.HTTPBadRequest(text="Unsupported export layer/format")
    start, end = _range(request)
    from ari_sofar.evidence_export import export_lines
    response = web.StreamResponse(headers={"Content-Type":
        "application/x-ndjson; charset=utf-8" if format_ == "jsonl"
        else "text/csv; charset=utf-8", "Content-Disposition":
        f'attachment; filename="ari-sofar-{device.id}-{layer}.{format_}"'})
    await response.prepare(request)
    with _runtime(request).queries.connect() as db:
        for line in export_lines(db, device.id, layer, format_, start, end):
            await response.write(line.encode())
    await response.write_eof()
    return response


def register_routes(app):
    app.router.add_get("/api/v1/version", version)
    app.router.add_get("/api/v1/devices", devices)
    app.router.add_get("/api/v1/devices/{device_id}/latest", latest)
    app.router.add_get("/api/v1/devices/{device_id}/history", history)
    app.router.add_get("/api/v1/devices/{device_id}/history/series", series)
    app.router.add_get("/api/v1/devices/{device_id}/samples/{measurement_id}", sample)
    app.router.add_get("/api/v1/devices/{device_id}/cycles/{cycle_id}", cycle)
    app.router.add_get("/api/v1/devices/{device_id}/raw", raw)
    app.router.add_get("/api/v1/devices/{device_id}/catalogue", catalogue)
    app.router.add_get("/api/v1/devices/{device_id}/diagnostics", diagnostics)
    app.router.add_get("/api/v1/devices/{device_id}/derived", derived)
    app.router.add_get("/api/v1/devices/{device_id}/energy", energy)
    app.router.add_get("/api/v1/devices/{device_id}/auxiliary/snapshots", auxiliary_snapshots)
    app.router.add_get("/api/v1/devices/{device_id}/auxiliary/snapshots/{snapshot_id}",
                       auxiliary_snapshot)
    app.router.add_get("/api/v1/auxiliary/comparison", auxiliary_comparison)
    app.router.add_get("/api/v1/devices/{device_id}/operating-transitions",
                       operating_transitions)
    app.router.add_get("/api/v1/devices/{device_id}/auxiliary/counter-increments",
                       auxiliary_counter_increments)
    app.router.add_get("/api/v1/export", export)
