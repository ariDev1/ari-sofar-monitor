"""Read-only projection of Omarchy RAM snapshots into Viewer latest payloads."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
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


def _pcu_investigation_fresh(result: Mapping[str, Any]) -> bool:
    return bool(
        result.get("ok") is True and
        result.get("outcome") == "success" and
        result.get("restoration_verified") is True and
        result.get("sequential") is True and
        result.get("simultaneous") is False)


def _age_seconds(reference: Any, timestamp: Any) -> float | None:
    reference_dt = _snapshot_timestamp(reference)
    stamp_dt = _snapshot_timestamp(timestamp)
    if reference_dt is None or stamp_dt is None:
        return None
    return round(max(0.0, (reference_dt - stamp_dt).total_seconds()), 3)


def _snapshot_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _pcu_investigation_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    modules = {}
    raw_modules = result.get("modules") if isinstance(result.get("modules"), Mapping) else {}
    for key, module in sorted(raw_modules.items(), key=lambda item: str(item[0])):
        if not isinstance(module, Mapping):
            continue
        identity = module.get("identity") if isinstance(module.get("identity"), Mapping) else {}
        modules[str(key)] = {
            "selector": module.get("selector"),
            "module_id": identity.get("module_id"),
            "serial_ascii": identity.get("serial_ascii"),
            "serial_words": list(identity.get("serial_words") or []),
            "serial_raw_words": list(identity.get("raw_words") or []),
            "serial_decode_status": identity.get("serial_decode_status"),
            "serial_type_note": identity.get("serial_type_note"),
            "captured_at": module.get("captured_at"),
            "capture_order": list(module.get("capture_order") or []),
            "captured": bool(module.get("captured")),
        }
    return {
        "contract": result.get("contract"),
        "transaction_id": result.get("transaction_id"),
        "outcome": result.get("outcome"),
        "ok": bool(result.get("ok")),
        "original_selector": result.get("original_selector"),
        "target_selector": result.get("target_selector"),
        "population": result.get("population"),
        "capture_mode": "sequential_one_shot",
        "freshness": "last_verified",
        "sequential": True,
        "simultaneous": False,
        "restoration_required": bool(result.get("restoration_required")),
        "restoration_verified": bool(result.get("restoration_verified")),
        "interrupted": bool(result.get("interrupted")),
        "errors": list(result.get("errors") or []),
        "modules": modules,
    }


def _pcu_measurement_add(
        output: list[dict[str, Any]], *, start_id: int, device, catalogue,
        cycle_id: str, sequence: int, compatibility: str,
        reference_time: Any, module_key: str, module: Mapping[str, Any],
        channel: str, address: int, raw_words: list[int] | None, value: Any,
        unit: str, sign_status: str, block: Mapping[str, Any],
        source: str, capture_mode: str, fresh: bool,
        freshness: str, semantic_status: str = "documented_unverified",
        captured_at: Any = None) -> None:
    output.append({
        "measurement_id": start_id + len(output) + 1,
        "device_id": device.id,
        "cycle_id": cycle_id,
        "block_id": None,
        "name": channel,
        "raw_address": address,
        "raw_words": list(raw_words) if raw_words is not None else None,
        "value": value,
        "unit": unit,
        "decoder_version": DECODER_VERSION,
        "semantic_status": semantic_status,
        "validation_status": semantic_status,
        "sign_status": sign_status,
        "catalogue_id": getattr(catalogue, "id", None),
        "catalogue_version": getattr(catalogue, "version", None),
        "request_started_at": block.get("request_started_at"),
        "response_received_at": block.get("response_received_at"),
        "communication_latency_ms": block.get("latency_ms"),
        "communication_outcome": block.get("outcome"),
        "decode_outcome": "success",
        "storage_outcome": "not_persisted",
        "catalogue_compatibility_status": compatibility,
        "capability_status": "not_applicable",
        "snapshot_sequence": sequence,
        "fresh": bool(fresh),
        "freshness": freshness,
        "measurement_age_s": _age_seconds(
            reference_time, block.get("response_received_at")),
        "source": source,
        "capture_mode": capture_mode,
        "capture_order": list(module.get("capture_order") or []),
        "captured_at": captured_at if captured_at is not None else
        module.get("captured_at"),
        "module_selector": module.get("selector"),
        "module_key": module_key,
    })


def _project_pcu_module_values(
        output: list[dict[str, Any]], *, start_id: int, device, catalogue,
        cycle_id: str, sequence: int, compatibility: str,
        reference_time: Any, module_key: str, module: Mapping[str, Any],
        blocks: Mapping[str, Any], values: Mapping[str, Any],
        source: str, capture_mode: str, fresh: bool,
        freshness: str, captured_at: Any) -> None:
    prefix = f"pcu_module_{module_key}_"
    identity = values.get("identity")
    if isinstance(identity, Mapping):
        raw_block = blocks.get("identity") if isinstance(
            blocks.get("identity"), Mapping) else {}
        raw = list(raw_block.get("raw_words") or [])
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence, compatibility=compatibility,
            reference_time=reference_time, module_key=module_key,
            module=module, channel=prefix + "id", address=0x6010,
            raw_words=raw[:1] if raw else None, value=identity.get("module_id"),
            unit="code", sign_status="not_applicable", block=raw_block,
            source=source, capture_mode=capture_mode, fresh=fresh,
            freshness=freshness, captured_at=captured_at)
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence, compatibility=compatibility,
            reference_time=reference_time, module_key=module_key,
            module=module, channel=prefix + "serial", address=0x6011,
            raw_words=raw[1:11] if len(raw) > 1 else None,
            value=identity.get("serial_ascii"), unit="text",
            sign_status="not_applicable", block=raw_block,
            source=source, capture_mode=capture_mode, fresh=fresh,
            freshness=freshness, captured_at=captured_at)
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence, compatibility=compatibility,
            reference_time=reference_time, module_key=module_key,
            module=module, channel=prefix + "serial_words", address=0x6011,
            raw_words=raw[1:11] if len(raw) > 1 else None,
            value=(", ".join(str(int(word)) for word in raw[1:11])
                   if len(raw) > 1 else None),
            unit="text", sign_status="not_applicable", block=raw_block,
            source=source, capture_mode=capture_mode, fresh=fresh,
            freshness=freshness, captured_at=captured_at)
    state = values.get("state_temperature")
    if isinstance(state, Mapping):
        raw_block = blocks.get("state_temperature") if isinstance(
            blocks.get("state_temperature"), Mapping) else {}
        raw = list(raw_block.get("raw_words") or [])
        for suffix, address, raw_slice, key, unit, sign in (
                ("state_code", 0x6020, raw[0:1], "state_code", "code",
                 "not_applicable"),
                ("state_label", 0x6020, raw[0:1], "state_label", "text",
                 "not_applicable"),
                ("internal_temperature_c", 0x6021, raw[1:2],
                 "internal_temperature_c", "°C", "not_applicable"),
                ("radiator1_temperature_c", 0x6022, raw[2:3],
                 "radiator1_temperature_c", "°C", "unvalidated_preserved")):
            _pcu_measurement_add(
                output, start_id=start_id, device=device, catalogue=catalogue,
                cycle_id=cycle_id, sequence=sequence,
                compatibility=compatibility, reference_time=reference_time,
                module_key=module_key, module=module,
                channel=prefix + suffix, address=address,
                raw_words=raw_slice if raw else None, value=state.get(key),
                unit=unit, sign_status=sign, block=raw_block,
                source=source, capture_mode=capture_mode, fresh=fresh,
                freshness=freshness, captured_at=captured_at)
    electrical = values.get("electrical")
    if isinstance(electrical, Mapping):
        raw_block = blocks.get("electrical") if isinstance(
            blocks.get("electrical"), Mapping) else {}
        raw = list(raw_block.get("raw_words") or [])
        for suffix, address, raw_slice, key, unit, sign in (
                ("hv_voltage_v", 0x602C, raw[0:1], "hv_voltage_v", "V",
                 "not_applicable"),
                ("lv_voltage_v", 0x602D, raw[1:2], "lv_voltage_v", "V",
                 "not_applicable"),
                ("lv_current_a", 0x602E, raw[2:3], "lv_current_a", "A",
                 "unvalidated_preserved"),
                ("lv_power_w", 0x602F, raw[3:4], "lv_power_w", "W",
                 "unvalidated_preserved")):
            _pcu_measurement_add(
                output, start_id=start_id, device=device, catalogue=catalogue,
                cycle_id=cycle_id, sequence=sequence,
                compatibility=compatibility, reference_time=reference_time,
                module_key=module_key, module=module,
                channel=prefix + suffix, address=address,
                raw_words=raw_slice if raw else None, value=electrical.get(key),
                unit=unit, sign_status=sign, block=raw_block,
                source=source, capture_mode=capture_mode, fresh=fresh,
                freshness=freshness, captured_at=captured_at)


def _pcu_investigation_measurements(
        result: Mapping[str, Any], device, catalogue, *,
        cycle_id: str, sequence: int,
        compatibility: str, reference_time: Any = None,
        prefix: str = "pcu_module", include_modules: set[str] | None = None,
        start_id: int = 9_000_000) -> list[dict[str, Any]]:
    if not _pcu_investigation_fresh(result):
        return []
    raw_modules = result.get("modules")
    if not isinstance(raw_modules, Mapping):
        return []
    output: list[dict[str, Any]] = []

    def add(module_key: str, module: Mapping[str, Any], channel: str,
            address: int, raw_words: list[int] | None, value: Any, unit: str,
            sign_status: str, *, block: Mapping[str, Any],
            semantic_status: str = "documented_unverified") -> None:
        _pcu_measurement_add(
            output, start_id=start_id, device=device, catalogue=catalogue,
            cycle_id=cycle_id, sequence=sequence,
            compatibility=compatibility, reference_time=reference_time,
            module_key=module_key, module=module, channel=channel,
            address=address, raw_words=raw_words, value=value, unit=unit,
            sign_status=sign_status, block=block,
            source="omarchy_pcu_investigation",
            capture_mode="sequential_one_shot", fresh=False,
            freshness="last_verified", semantic_status=semantic_status)

    for key, module in sorted(raw_modules.items(), key=lambda item: str(item[0])):
        if not isinstance(module, Mapping):
            continue
        module_key = str(key)
        if include_modules is not None and module_key not in include_modules:
            continue
        selector = module.get("selector", key)
        channel_prefix = f"{prefix}_{module_key}_"
        identity = module.get("identity")
        if isinstance(identity, Mapping) and identity.get("outcome") == "success":
            raw = list(identity.get("raw_words") or [])
            add(module_key, module, channel_prefix + "id", 0x6010,
                raw[:1] if raw else None, identity.get("module_id"), "code",
                "not_applicable", block=identity)
            add(module_key, module, channel_prefix + "serial", 0x6011,
                raw[1:11] if len(raw) > 1 else None,
                identity.get("serial_ascii"), "text", "not_applicable",
                block=identity)
            add(module_key, module, channel_prefix + "serial_words", 0x6011,
                raw[1:11] if len(raw) > 1 else None,
                ", ".join(str(int(word)) for word in raw[1:11]) or None,
                "text", "not_applicable", block=identity)
        state = module.get("state_temperature")
        if isinstance(state, Mapping) and state.get("outcome") == "success":
            raw = list(state.get("raw_words") or [])
            add(module_key, module, channel_prefix + "state_code", 0x6020,
                raw[0:1] if len(raw) > 0 else None, state.get("state_code"),
                "code", "not_applicable", block=state)
            add(module_key, module, channel_prefix + "state_label", 0x6020,
                raw[0:1] if len(raw) > 0 else None,
                state.get("state_label"), "text", "not_applicable", block=state)
            add(module_key, module, channel_prefix + "internal_temperature_c",
                0x6021, raw[1:2] if len(raw) > 1 else None,
                state.get("internal_temperature_c"), "°C", "not_applicable",
                block=state)
            add(module_key, module, channel_prefix + "radiator1_temperature_c",
                0x6022, raw[2:3] if len(raw) > 2 else None,
                state.get("radiator1_temperature_c"), "°C",
                "unvalidated_preserved", block=state)
        electrical = module.get("electrical")
        if isinstance(electrical, Mapping) and electrical.get("outcome") == "success":
            raw = list(electrical.get("raw_words") or [])
            add(module_key, module, channel_prefix + "hv_voltage_v", 0x602C,
                raw[0:1] if len(raw) > 0 else None,
                electrical.get("hv_voltage_v"), "V", "not_applicable",
                block=electrical)
            add(module_key, module, channel_prefix + "lv_voltage_v", 0x602D,
                raw[1:2] if len(raw) > 1 else None,
                electrical.get("lv_voltage_v"), "V", "not_applicable",
                block=electrical)
            add(module_key, module, channel_prefix + "lv_current_a", 0x602E,
                raw[2:3] if len(raw) > 2 else None,
                electrical.get("lv_current_a"), "A", "unvalidated_preserved",
                block=electrical)
            add(module_key, module, channel_prefix + "lv_power_w", 0x602F,
                raw[3:4] if len(raw) > 3 else None,
                electrical.get("lv_power_w"), "W", "unvalidated_preserved",
                block=electrical)
        _ = selector
    return output


def _automatic_pcu_candidates(
        snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Choose latest valid automatic module candidates and persisted PCU 2."""
    candidates: dict[str, dict[str, Any]] = {}
    dual = snapshot.get("pcu_dual")
    dual_map = dual if isinstance(dual, Mapping) else {}
    dual_modules = dual_map.get("modules") if isinstance(
        dual_map.get("modules"), Mapping) else {}
    restoration = dual_map.get("restoration") if isinstance(
        dual_map.get("restoration"), Mapping) else {}
    restoration_ok = bool(
        restoration.get("verified") is True and
        restoration.get("required") is not True)
    for key in ("1", "2"):
        entry = dual_modules.get(key)
        if not isinstance(entry, Mapping):
            continue
        data = entry.get("data")
        blocks = entry.get("raw_blocks")
        if not isinstance(data, Mapping) or not isinstance(blocks, Mapping):
            continue
        identity = data.get("identity")
        state = data.get("state_temperature")
        electrical = data.get("electrical")
        if not all(isinstance(item, Mapping)
                   for item in (identity, state, electrical)):
            continue
        raw_identity = blocks.get("identity")
        raw_state = blocks.get("state_temperature")
        raw_electrical = blocks.get("electrical")
        if not all(isinstance(item, Mapping) and item.get("outcome") == "success"
                   for item in (raw_identity, raw_state, raw_electrical)):
            continue
        module_id = identity.get("module_id")
        try:
            module_id = int(module_id)
        except (TypeError, ValueError):
            continue
        serial = identity.get("serial_ascii")
        if module_id != int(key) or not isinstance(serial, str) or \
                not serial.strip():
            continue
        # Automatic PCU 2 telemetry is only qualified while its latest
        # transaction is restoration-verified; otherwise retain it only as
        # qualified last-verified data (never live).
        live = bool(
            dual_map.get("enabled") is True and entry.get("fresh") is True and
            (key == "1" or restoration_ok))
        candidates[key] = {
            "module_key": key,
            "module_id": module_id,
            "serial_ascii": serial,
            "serial_words": list(identity.get("serial_words") or []),
            "serial_raw_words": list(raw_identity.get("raw_words") or []),
            "captured_at": entry.get("captured_at"),
            "capture_order": [1, 2, 3],
            "fresh": live,
            "freshness": "live" if live else "last_verified",
            "source": "omarchy_pcu_dual",
            "blocks": {
                "identity": raw_identity,
                "state_temperature": raw_state,
                "electrical": raw_electrical,
            },
            "values": {
                "identity": identity,
                "state_temperature": state,
                "electrical": electrical,
            },
            "capture_mode": "automatic_sequential",
        }
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping) and persisted.get("module") == 2:
        capture = persisted.get("capture") if isinstance(
            persisted.get("capture"), Mapping) else persisted
        captured_at = capture.get("captured_at")
        current = candidates.get("2")
        choose = current is None
        if current is not None and isinstance(captured_at, str):
            current_at = str(current.get("captured_at") or "")
            choose = captured_at > current_at
        if choose:
            blocks = {
                key: capture.get(key) for key in
                ("identity", "state_temperature", "electrical")
            }
            if all(isinstance(blocks[key], Mapping)
                   for key in blocks):
                identity = blocks["identity"]
                serial = identity.get("serial_ascii")
                if isinstance(serial, str) and serial.strip():
                    candidates["2"] = {
                        "module_key": "2",
                        "module_id": 2,
                        "serial_ascii": serial,
                        "serial_words": list(identity.get("serial_words") or []),
                        "serial_raw_words": list(
                            identity.get("raw_words") or []),
                        "captured_at": captured_at,
                        "capture_order": list(
                            capture.get("capture_order") or [1, 2, 3]),
                        "fresh": False,
                        "freshness": "last_verified",
                        "source": "omarchy_pcu_dual_last_verified",
                        "blocks": blocks,
                        "values": {
                            "identity": identity,
                            "state_temperature": blocks["state_temperature"],
                            "electrical": blocks["electrical"],
                        },
                        "capture_mode": "automatic_sequential",
                    }
    return candidates


def _pcu_dual_summary(
        snapshot: Mapping[str, Any],
        candidates: Mapping[str, Mapping[str, Any]],
        reference_time: Any,
) -> dict[str, Any] | None:
    dual = snapshot.get("pcu_dual")
    dual_map = dual if isinstance(dual, Mapping) else {}
    if not candidates and not dual_map:
        return None
    modules = {}
    for key in ("1", "2"):
        candidate = candidates.get(key)
        if candidate is None:
            modules[key] = {
                "selector": int(key), "module_id": key,
                "serial_ascii": None, "captured_at": None,
                "fresh": False, "status": "unavailable",
                "freshness": "unavailable", "source": None,
            }
            continue
        captured_at = candidate.get("captured_at")
        age = _age_seconds(reference_time, candidate.get("captured_at"))
        modules[key] = {
            "selector": int(key),
            "module_id": int(key),
            "serial_ascii": candidate.get("serial_ascii"),
            "serial_words": list(candidate.get("serial_words") or []),
            "captured_at": captured_at,
            "capture_order": list(candidate.get("capture_order") or []),
            "captured": True,
            "fresh": bool(candidate.get("fresh")),
            "status": "live" if candidate.get("fresh") else "last_verified",
            "freshness": candidate.get("freshness"),
            "source": candidate.get("source"),
            "age_s": age,
        }
    live_keys = [k for k, m in modules.items() if m.get("fresh")]
    return {
        "contract": dual_map.get("contract"),
        "enabled": bool(dual_map.get("enabled") is True),
        "capture_mode": "automatic_sequential",
        "sequential": True,
        "simultaneous": False,
        "freshness": ("live" if live_keys else
                      "last_verified" if any(
                          m.get("captured") for m in modules.values())
                      else "unavailable"),
        "cadence": dual_map.get("cadence"),
        "restoration": dual_map.get("restoration"),
        "selector_writes": dual_map.get("selector_writes"),
        "captures": dual_map.get("captures"),
        "trial": dual_map.get("trial"),
        "blocked_reason": dual_map.get("blocked_reason"),
        "startup_gate": dual_map.get("startup_gate"),
        "publication_error": dual_map.get("publication_error"),
        "energy_error": dual_map.get("energy_error"),
        "last_persistence_error": (
            (dual_map.get("last_verified_capture") or {}).get(
                "last_persistence_error")
            if isinstance(dual_map.get("last_verified_capture"), Mapping)
            else None),
        "modules": modules,
    }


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
            "fresh": bool(block.get("fresh")),
            "source": "omarchy_snapshot",
        }
        if block.get("selector_check") is not None:
            item["selector_check"] = block["selector_check"]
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
                "fresh": bool(block.get("fresh")),
                "measurement_age_s": (
                    block.get("age_s") if block.get("age_s") is not None else
                    _age_seconds(snapshot.get("generated_at"),
                                 block.get("response_received_at"))),
                "source": "omarchy_snapshot",
            })
    reference = completed or started
    projection_errors: list[str] = []
    auto_candidates: dict[str, dict[str, Any]] = {}
    try:
        auto_candidates = _automatic_pcu_candidates(snapshot)
    except Exception as exc:
        projection_errors.append(
            f"automatic_pcu_projection_failed:{type(exc).__name__}: {exc}")
    automatic_measurements: list[dict[str, Any]] = []
    for key in ("1", "2"):
        candidate = auto_candidates.get(key)
        if not candidate:
            continue
        try:
            module_summary = {
                **candidate,
                "selector": int(key),
                "module_key": int(key),
            }
            _project_pcu_module_values(
                automatic_measurements, start_id=8_500_000,
                device=device, catalogue=catalogue, cycle_id=cycle_id,
                sequence=sequence, compatibility=compatibility,
                reference_time=reference, module_key=key,
                module=module_summary, blocks=candidate.get("blocks") or {},
                values=candidate.get("values") or {},
                source=str(candidate.get("source") or "omarchy_pcu_dual"),
                capture_mode="automatic_sequential",
                fresh=bool(candidate.get("fresh")),
                freshness=str(candidate.get("freshness") or "last_verified"),
                captured_at=candidate.get("captured_at"))
        except Exception as exc:
            projection_errors.append(
                f"automatic_pcu_module_{key}_projection_failed:"
                f"{type(exc).__name__}: {exc}")
    measurements.extend(automatic_measurements)
    pcu_dual_summary = None
    try:
        pcu_dual_summary = _pcu_dual_summary(
            snapshot, auto_candidates, reference)
    except Exception as exc:
        projection_errors.append(
            f"automatic_pcu_summary_failed:{type(exc).__name__}: {exc}")
    pcu_result = (snapshot.get("pcu_investigation_last_verified") or
                  snapshot.get("pcu_investigation"))
    pcu_summary = None
    if isinstance(pcu_result, Mapping):
        try:
            pcu_summary = _pcu_investigation_summary(pcu_result)
        except Exception as exc:
            projection_errors.append(
                f"historical_pcu_summary_failed:{type(exc).__name__}: {exc}")
        try:
            missing = {key for key in ("1", "2")
                       if key not in auto_candidates}
            if missing:
                measurements.extend(_pcu_investigation_measurements(
                    pcu_result, device, catalogue, cycle_id=cycle_id,
                    sequence=sequence, compatibility=compatibility,
                    reference_time=reference, prefix="pcu_module",
                    include_modules=missing, start_id=9_000_000))
            # Always preserve the original historical capture separately.
            measurements.extend(_pcu_investigation_measurements(
                pcu_result, device, catalogue, cycle_id=cycle_id,
                sequence=sequence, compatibility=compatibility,
                reference_time=reference, prefix="pcu_history_module",
                start_id=9_200_000))
        except Exception as exc:
            projection_errors.append(
                f"historical_pcu_projection_failed:{type(exc).__name__}: {exc}")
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
    result = {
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
    if pcu_summary is not None:
        result["pcu_investigation"] = pcu_summary
    if pcu_dual_summary is not None:
        result["pcu_dual"] = pcu_dual_summary
    if projection_errors:
        result["pcu_projection_errors"] = projection_errors
    return result




def _diagnostic_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def snapshot_to_diagnostics(snapshot: Mapping[str, Any], device,
                            catalogue=None, *, max_age_seconds: float = 10.0,
                            now: datetime | None = None) -> dict[str, Any]:
    """Project diagnostics/freshness from the authoritative Omarchy RAM snapshot.

    Live ARI freshness must not depend on legacy SQLite cycles/blocks, which
    intentionally stop receiving continuous rows after the RAM-first migration.
    Snapshot age, cycle outcome and block outcomes remain authoritative, so a
    genuinely old or failed snapshot is still reported stale.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    sequence = int(snapshot.get("sequence") or 0)
    generated_text = snapshot.get("generated_at")
    started = snapshot.get("cycle_started_at") or generated_text
    completed = snapshot.get("cycle_completed_at") or generated_text
    generated = _diagnostic_ts(generated_text or completed or started)
    cycle_id = f"omarchy:{device.id}:{sequence}"
    blocks_out = []
    success_times = []
    failures = []
    latencies = []
    success_count = 0
    failed_count = 0
    timeout_count = 0
    crc_count = 0
    block_map = snapshot.get("blocks") or {}
    for name, block in block_map.items():
        if not isinstance(block, Mapping):
            continue
        outcome = block.get("outcome")
        error = block.get("error")
        error_text = str(error or "").lower()
        request_at = block.get("request_started_at")
        response_at = block.get("response_received_at")
        latency = block.get("latency_ms")
        if isinstance(latency, (int, float)) and not isinstance(latency, bool):
            latencies.append(float(latency))
        if outcome == "success":
            success_count += 1
            timestamp = _diagnostic_ts(response_at)
            if timestamp is not None:
                success_times.append(timestamp)
        if outcome in ("communication_error", "connection_error"):
            failed_count += 1
            if "timeout" in error_text:
                timeout_count += 1
            if any(term in error_text for term in (
                    "crc", "protocol", "malformed", "invalid response")):
                crc_count += 1
            failures.append({
                "request_started_at": request_at,
                "outcome": outcome,
                "error": error,
                "_sort": (_diagnostic_ts(request_at) or datetime.min.replace(
                    tzinfo=timezone.utc), response_at or ""),
            })
        blocks_out.append({
            "name": name,
            "outcome": outcome,
            "latency_ms": latency,
            "decode_outcome": "success" if outcome == "success" else "not_run",
            "storage_outcome": "not_persisted",
            "error": error,
            "error_category": block.get("error_category"),
            "request_started_at": request_at,
            "response_received_at": response_at,
            "fresh": bool(block.get("fresh")),
        })
    last_success_at = (max(success_times).isoformat()
                       if success_times else None)
    last_failure = None
    if failures:
        failures.sort(key=lambda item: item["_sort"])
        last_failure = {key: value for key, value in failures[-1].items()
                        if key != "_sort"}
    age = max(0.0, (now - generated).total_seconds()) if generated else None
    communication_outcome = snapshot.get("communication_outcome")
    fresh = bool(
        generated is not None and age is not None and
        age <= max_age_seconds and
        communication_outcome == "success" and
        success_count > 0)
    compatibility = (catalogue.compatibility(device.model, device.firmware)[1]
                     if catalogue is not None else "unverified")
    duration = None
    started_at = _diagnostic_ts(started)
    completed_at = _diagnostic_ts(completed)
    if started_at is not None and completed_at is not None:
        duration = (completed_at - started_at).total_seconds()
    latest_cycle = None
    if started is not None:
        latest_cycle = {
            "cycle_id": cycle_id,
            "device_id": device.id,
            "started_at": started,
            "completed_at": completed,
            "catalogue_id": getattr(catalogue, "id", None),
            "catalogue_version": getattr(catalogue, "version", None),
            "decoder_version": "ari-sofar-decoder/0.1.1",
            "overrun": bool(snapshot.get("overrun")),
            "communication_outcome": communication_outcome,
            "catalogue_compatibility_status": compatibility,
        }
    return {
        "device_id": device.id,
        "has_history": bool(sequence or block_map),
        "latest_cycle": latest_cycle,
        "last_success_at": last_success_at,
        "last_communication_failure": last_failure,
        "age_seconds": round(age, 3) if age is not None else None,
        "fresh": fresh,
        "previous_cycle_started_at": None,
        "actual_cycle_interval_seconds": None,
        "cycle_duration_seconds": duration,
        "recent_window_blocks": len(blocks_out),
        "recent_successful_requests": success_count,
        "recent_failed_requests": failed_count,
        "recent_decoder_failures": 0,
        "recent_storage_failures": 0,
        "recent_timeout_failures": timeout_count,
        "recent_crc_protocol_failures": crc_count,
        "recent_min_latency_ms": min(latencies) if latencies else None,
        "recent_max_latency_ms": max(latencies) if latencies else None,
        "freshness_source": "omarchy_ram_snapshot",
        "snapshot_sequence": sequence,
        "snapshot_generated_at": generated_text,
        "blocks": blocks_out,
    }


def snapshot_diagnostics_unavailable(device, error: Exception, *,
                                     now: datetime | None = None
                                     ) -> dict[str, Any]:
    """Explicit stale/unavailable diagnostics when the snapshot endpoint fails."""
    now = now or datetime.now(timezone.utc)
    return {
        "device_id": device.id,
        "has_history": False,
        "latest_cycle": None,
        "last_success_at": None,
        "last_communication_failure": {
            "request_started_at": now.astimezone(timezone.utc).isoformat(),
            "outcome": "communication_error",
            "error": str(error),
        },
        "age_seconds": None,
        "fresh": False,
        "previous_cycle_started_at": None,
        "actual_cycle_interval_seconds": None,
        "cycle_duration_seconds": None,
        "recent_window_blocks": 0,
        "recent_successful_requests": 0,
        "recent_failed_requests": 1,
        "recent_decoder_failures": 0,
        "recent_storage_failures": 0,
        "recent_timeout_failures": 0,
        "recent_crc_protocol_failures": 0,
        "recent_min_latency_ms": None,
        "recent_max_latency_ms": None,
        "freshness_source": "omarchy_ram_snapshot",
        "snapshot_error": str(error),
        "blocks": [],
    }


async def fetch_snapshot_for_device(device) -> dict[str, Any]:
    client = snapshot_client_for_device(device)
    try:
        return await asyncio.to_thread(client.fetch_snapshot)
    finally:
        client.close()
