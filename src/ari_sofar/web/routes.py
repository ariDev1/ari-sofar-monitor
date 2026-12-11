"""Versioned read-only HTTP API. No physical device commands are exposed."""
import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json

from aiohttp import web
from .keys import RUNTIME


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


def _metadata(device):
    # Do not expose logger or inverter serials in the browser or exported fixtures.
    import re
    declared = re.search(r"\b(\d+(?:\.\d+)?)\s*kWh\s+battery\b",
                         device.experimental_configuration, re.IGNORECASE)
    capacity = (device.battery_capacity_kwh if device.battery_capacity_kwh is not None
                else float(declared.group(1)) if declared else None)
    return {"id": device.id, "name": device.name, "model": device.model,
            "firmware": device.firmware, "transport": device.transport,
            "address": device.address, "port": device.port, "poll_interval": device.poll_interval,
            "enabled": device.enabled, "catalogue": device.catalogue,
            "battery_capacity_kwh": capacity,
            "battery_capacity_source": ("structured_config" if device.battery_capacity_kwh is not None
                                        else "declared_experimental_configuration" if declared else None),
            "experimental_configuration": device.experimental_configuration}


async def devices(request):
    runtime = _runtime(request)
    return web.json_response({"devices": [_metadata(d) for d in runtime.settings.devices],
                              "invalid_devices": list(runtime.settings.invalid_devices),
                              "workers": list(runtime.workers)})


async def latest(request):
    device = _device(request)
    return web.json_response(await _query(request, "latest", device.id))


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
                                         if d.unit == "W" and "active_power" in d.id}:
        raise web.HTTPBadRequest(text="Select an active-power channel in watts")
    start, end = _range(request)
    maximum_gap = float(device.poll_interval) * 2
    return web.json_response(await _query(request, "energy", device.id, channel,
                                          start, end, maximum_gap))


async def export(request):
    device = _device(request)
    format_ = request.query.get("format", "csv")
    layer = request.query.get("layer", "decoded")
    if layer not in ("decoded", "raw") or format_ not in ("csv", "jsonl") or (
            layer == "decoded" and format_ != "csv"):
        raise web.HTTPBadRequest(text="Unsupported export layer/format")
    start, end = _range(request)
    response = web.StreamResponse(headers={"Content-Type":
        "application/x-ndjson; charset=utf-8" if format_ == "jsonl"
        else "text/csv; charset=utf-8", "Content-Disposition":
        f'attachment; filename="ari-sofar-{device.id}-{layer}.{format_}"'})
    await response.prepare(request)
    # Read-only cursor with bounded batches, using existing evidence fields directly.
    with _runtime(request).queries.connect() as db:
        if layer == "decoded":
            from .queries import MEASUREMENT_COLUMNS, MEASUREMENT_KEYS, _measurement
            columns = [k if k != "raw_words_json" else "raw_words" for k in MEASUREMENT_KEYS]
            cursor = db.execute(f"""SELECT {MEASUREMENT_COLUMNS} FROM measurements m
                JOIN cycles c ON c.cycle_id=m.cycle_id
                LEFT JOIN blocks b ON b.block_id=m.block_id
                WHERE m.device_id=? AND c.started_at>=? AND c.started_at<=?
                ORDER BY c.started_at,m.measurement_id""", (device.id, start, end))
        else:
            cursor = db.execute("""SELECT b.* FROM blocks b
                JOIN cycles c ON c.cycle_id=b.cycle_id
                WHERE b.device_id=? AND c.started_at>=? AND c.started_at<=?
                ORDER BY c.started_at,b.block_id""", (device.id, start, end))
        if format_ == "csv":
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            if layer == "raw":
                columns = ("device_id", "cycle_id", "block_id", "name", "start_address",
                           "register_count", "word_offset", "original_register_word",
                           "request_started_at", "response_received_at", "latency_ms",
                           "outcome", "error", "catalogue_id", "catalogue_version", "decoder_version")
            writer.writerow(columns)
            await response.write(buffer.getvalue().encode())
            buffer.seek(0)
            buffer.truncate()
        while rows := cursor.fetchmany(250):
            for row in rows:
                if layer == "decoded":
                    item = _measurement(row)
                    writer.writerow([json.dumps(item[k]) if isinstance(item[k], list) else item[k]
                                     for k in columns])
                else:
                    item = dict(row)
                    words = json.loads(item["raw_words_json"]) if item["raw_words_json"] is not None else None
                    if format_ == "jsonl":
                        item["raw_words"] = words
                        del item["raw_words_json"]
                        await response.write((json.dumps(item) + "\n").encode())
                    else:
                        for offset in range(max(item["register_count"], len(words) if words is not None else 0)
                                            or 1):
                            writer.writerow((item["device_id"], item["cycle_id"], item["block_id"],
                                item["name"], item["start_address"] + offset, item["register_count"],
                                offset, words[offset] if words is not None and offset < len(words) else None,
                                item["request_started_at"], item["response_received_at"],
                                item["latency_ms"], item["outcome"], item["error"], item["catalogue_id"],
                                item["catalogue_version"], item["decoder_version"]))
            if format_ == "csv":
                await response.write(buffer.getvalue().encode())
                buffer.seek(0)
                buffer.truncate()
    await response.write_eof()
    return response


def register_routes(app):
    app.router.add_get("/api/v1/devices", devices)
    app.router.add_get("/api/v1/devices/{device_id}/latest", latest)
    app.router.add_get("/api/v1/devices/{device_id}/history", history)
    app.router.add_get("/api/v1/devices/{device_id}/samples/{measurement_id}", sample)
    app.router.add_get("/api/v1/devices/{device_id}/cycles/{cycle_id}", cycle)
    app.router.add_get("/api/v1/devices/{device_id}/raw", raw)
    app.router.add_get("/api/v1/devices/{device_id}/catalogue", catalogue)
    app.router.add_get("/api/v1/devices/{device_id}/diagnostics", diagnostics)
    app.router.add_get("/api/v1/devices/{device_id}/derived", derived)
    app.router.add_get("/api/v1/devices/{device_id}/energy", energy)
    app.router.add_get("/api/v1/export", export)
