"""Read-only projection of Omarchy RAM snapshots into Viewer latest payloads."""
from __future__ import annotations

import asyncio
from typing import Any, Mapping

from ari_sofar.auxiliary import mask_self_bits_set, mask_supports
from ari_sofar.decoder import DECODER_VERSION, decode_block
from ari_sofar.derived import derived
from ari_sofar.local_acquisition.client import SnapshotClient, SnapshotClientError

AC_MASK_ADDRESS = 0x0480
LOAD_MASK_ADDRESS = 0x0500
LOAD_MASK_SPAN = 64


def snapshot_client_for_device(device) -> SnapshotClient:
    if getattr(device, "transport", None) != "shared_snapshot" or \
            device.id != "inverter_home":
        raise SnapshotClientError(
            "RAM snapshot projection is ARI-only",
            category="configuration_error")
    return SnapshotClient(
        getattr(device, "address", "127.0.0.1") or "127.0.0.1",
        port=int(getattr(device, "port", 18082) or 18082),
        token_file=getattr(device, "token_file", None),
        use_tls=bool(getattr(device, "use_tls", False)),
        ca_file=getattr(device, "ca_file", None),
        network_timeout_s=float(getattr(device, "network_timeout_s", 4.0) or 4.0))


def _mask_status(words: Any, base: int, address: int) -> str:
    try:
        values = list(words)
        if len(values) != 4 or not mask_self_bits_set(values, base):
            return "unknown"
        return "supported" if mask_supports(tuple(values), base, address) else "unsupported"
    except (TypeError, ValueError):
        return "unknown"


def snapshot_to_latest(snapshot: Mapping[str, Any], device, catalogue) -> dict[str, Any]:
    """Build the existing /latest contract without a database dependency."""
    sequence = int(snapshot.get("sequence") or 0)
    cycle_id = f"omarchy:{device.id}:{sequence}"
    started = snapshot.get("cycle_started_at") or snapshot.get("generated_at")
    completed = snapshot.get("cycle_completed_at") or snapshot.get("generated_at")
    compatibility = (catalogue.compatibility(device.model, device.firmware)[1]
                     if catalogue is not None else "unverified")
    snapshot_blocks = snapshot.get("blocks") or {}
    blocks = []
    measurements = []
    block_bytes: dict[str, dict[str, Any]] = {}
    ac_mask_words = None
    load_mask_words = None
    for index, (name, block) in enumerate(snapshot_blocks.items(), start=1):
        if not isinstance(block, Mapping):
            continue
        block_id = sequence * 100 + index
        raw = block.get("raw_words")
        raw = list(raw) if isinstance(raw, list) else None
        item = {
            "block_id": block_id,
            "cycle_id": cycle_id,
            "device_id": device.id,
            "name": name,
            "start_address": block.get("address"),
            "register_count": block.get("count"),
            "request_started_at": block.get("request_started_at"),
            "response_received_at": block.get("response_received_at"),
            "latency_ms": block.get("latency_ms"),
            "outcome": block.get("outcome"),
            "error": block.get("error"),
            "raw_words": raw,
            "decode_outcome": "success",
            "storage_outcome": "not_persisted",
            "decode_error": None,
            "storage_error": None,
            "catalogue_id": getattr(catalogue, "id", None),
            "catalogue_version": getattr(catalogue, "version", None),
            "decoder_version": DECODER_VERSION,
            "snapshot_sequence": sequence,
            "source": "omarchy_snapshot",
        }
        blocks.append(item)
        block_bytes[name] = item
        if name == "ac" and raw is not None and len(raw) >= 4:
            ac_mask_words = raw[:4]
        if name == "load_mask" and raw is not None and len(raw) >= 4:
            load_mask_words = raw[:4]
        if catalogue is None or item["outcome"] != "success" or raw is None:
            continue
        try:
            decoded = decode_block(catalogue, int(block.get("address") or 0), raw)
        except Exception:
            continue
        definitions = {definition.id: definition for definition in catalogue.definitions}
        for measurement in decoded:
            definition = definitions.get(measurement.measurement_id)
            address = measurement.raw_address
            if AC_MASK_ADDRESS <= address < AC_MASK_ADDRESS + 64:
                capability = _mask_status(ac_mask_words, AC_MASK_ADDRESS, address)
            elif LOAD_MASK_ADDRESS <= address < LOAD_MASK_ADDRESS + LOAD_MASK_SPAN:
                capability = _mask_status(load_mask_words, LOAD_MASK_ADDRESS, address)
            else:
                capability = "not_applicable"
            measurements.append({
                "measurement_id": block_id * 1000 + len(measurements) + 1,
                "device_id": device.id,
                "cycle_id": cycle_id,
                "block_id": block_id,
                "name": measurement.measurement_id,
                "raw_address": measurement.raw_address,
                "raw_words": list(measurement.raw_words),
                "value": measurement.value,
                "unit": measurement.unit,
                "decoder_version": measurement.decoder_version,
                "semantic_status": measurement.semantic_status,
                "validation_status": measurement.semantic_status,
                "sign_status": (definition.sign_status if definition is not None
                                else "unvalidated"),
                "catalogue_id": getattr(catalogue, "id", None),
                "catalogue_version": getattr(catalogue, "version", None),
                "request_started_at": block.get("request_started_at"),
                "response_received_at": block.get("response_received_at"),
                "communication_latency_ms": block.get("latency_ms"),
                "communication_outcome": block.get("outcome"),
                "decode_outcome": "success",
                "storage_outcome": "not_persisted",
                "catalogue_compatibility_status": compatibility,
                "capability_status": capability,
                "snapshot_sequence": sequence,
                "source": "omarchy_snapshot",
            })
    reference = completed or started
    try:
        calculated = derived(measurements, reference_time=reference)
    except Exception:
        calculated = {}
    cycle = {
        "cycle_id": cycle_id,
        "device_id": device.id,
        "started_at": started,
        "completed_at": completed,
        "catalogue_id": getattr(catalogue, "id", None),
        "catalogue_version": getattr(catalogue, "version", None),
        "decoder_version": DECODER_VERSION,
        "overrun": bool(snapshot.get("overrun")),
        "communication_outcome": snapshot.get("communication_outcome"),
        "catalogue_compatibility_status": compatibility,
    }
    return {
        "device_id": device.id,
        "cycle": cycle,
        "measurements": measurements,
        "blocks": blocks,
        "derived": calculated,
        "snapshot": {
            "sequence": sequence,
            "generated_at": snapshot.get("generated_at"),
            "source": "omarchy_ram_snapshot",
            "read_only": True,
            "physical_write_capability": False,
            "persistence": "ram_only",
        },
        "blocks_by_name": block_bytes,
    }


async def fetch_snapshot_for_device(device) -> dict[str, Any]:
    client = snapshot_client_for_device(device)
    try:
        return await asyncio.to_thread(client.fetch_snapshot)
    finally:
        client.close()
