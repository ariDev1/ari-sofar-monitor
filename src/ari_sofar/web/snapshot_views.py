"""Read-only projection of Omarchy RAM snapshots into Viewer latest payloads."""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from typing import Any, Mapping

from ari_sofar.auxiliary import mask_self_bits_set, mask_supports
from ari_sofar.decoder import DECODER_VERSION, decode_block
from ari_sofar.derived import derived
from ari_sofar.local_acquisition.client import SnapshotClient, SnapshotClientError
from ari_sofar.local_acquisition.pcu_investigation import decode_pcu_identity

AC_MASK_ADDRESS = 0x0480
LOAD_MASK_ADDRESS = 0x0500
LOAD_MASK_SPAN = 64
SELECTED_PCU_BLOCKS = frozenset({
    "pcu_selector", "pcu_state_temperature", "pcu_electrical",
})
UNRESOLVED_UNIT_CHANNELS = frozenset({"bms_realtime_capacity"})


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


def _decode_pcu_identity_safe(raw: Any) -> dict[str, Any]:
    """Decode PCU identity raw words without ever aborting snapshot projection."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return {}
    try:
        decoded = decode_pcu_identity(list(raw))
    except Exception:
        return {}
    return decoded if isinstance(decoded, dict) else {}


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
        "raw_block_reference": {
            "snapshot_sequence": sequence,
            "block_name": block.get("name") or block.get("block_name") or (
                "identity" if address == 0x6010 else
                "state_temperature" if 0x6020 <= address <= 0x6022 else
                "electrical"),
            "block_id": None,
            "cycle_id": cycle_id,
            "address": block.get("address", address),
            "count": block.get("count", block.get(
                "quantity", len(raw_words) if raw_words is not None else None)),
            "source": "omarchy_snapshot",
        },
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
    restoration_required = restoration.get("required") is True
    restoration_verified = restoration.get("verified") is True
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
        raw_identity_words = raw_identity.get("raw_words")
        if isinstance(raw_identity_words, (list, tuple)) and \
                len(raw_identity_words) >= 1:
            try:
                decoded_identity = decode_pcu_identity(list(raw_identity_words))
            except Exception:
                continue
            if decoded_identity.get("module_id") != module_id or \
                    decoded_identity.get("serial_ascii") != serial:
                continue
        else:
            continue
        # Automatic dual telemetry requires verified module identity and a
        # settled restoration qualification. PCU 2 always requires verified
        # restoration; module 1 may be live before any selector write while no
        # restoration obligation is pending, but never while restoration is
        # required/unverified after a write.
        restoration_settled = bool(
            not restoration_required and
            (key == "1" or restoration_verified))
        live = bool(
            dual_map.get("enabled") is True and entry.get("fresh") is True and
            restoration_settled)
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
            restoration = (capture.get("restoration")
                           if isinstance(capture.get("restoration"), Mapping)
                           else {})
            restoration_qualified = bool(
                restoration.get("restoration_verified") is True and
                restoration.get("restoration_required") is not True)
            if restoration_qualified and all(
                    isinstance(blocks[key], Mapping)
                    for key in blocks):
                identity = blocks["identity"]
                serial = identity.get("serial_ascii")
                raw_identity_words = identity.get("raw_words")
                identity_valid = bool(
                    isinstance(serial, str) and serial.strip() and
                    identity.get("module_id") == 2 and
                    identity.get("outcome") == "success")
                if identity_valid and isinstance(
                        raw_identity_words, (list, tuple)) and \
                        len(raw_identity_words) >= 1:
                    try:
                        decoded_identity = decode_pcu_identity(
                            list(raw_identity_words))
                    except Exception:
                        decoded_identity = {}
                    identity_valid = bool(
                        decoded_identity.get("module_id") == 2 and
                        decoded_identity.get("serial_ascii") == serial)
                else:
                    identity_valid = False
                if identity_valid:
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


def _projected_unit(channel: str, unit: Any) -> tuple[Any, str | None]:
    """Never project the unresolved 0x900E capacity as an implied percent."""
    if channel in UNRESOLVED_UNIT_CHANNELS:
        return "unresolved", "unresolved"
    return unit, None


def _snapshot_known_pcu_identities(
        snapshot: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    identities: dict[int, dict[str, Any]] = {}

    def add(module_id: Any, serial: Any, raw_words: Any, source: str) -> None:
        if isinstance(module_id, bool):
            return
        try:
            mid = int(module_id)
        except (TypeError, ValueError):
            return
        if not 1 <= mid <= 32:
            return
        serial_text = (serial.strip() if isinstance(serial, str) and
                       serial.strip() else None)
        raw = (list(raw_words)
               if isinstance(raw_words, (list, tuple)) else None)
        identities[mid] = {
            "module_id": mid,
            "serial_ascii": serial_text,
            "raw_words": raw,
            "source": source,
        }

    investigation = (snapshot.get("pcu_investigation_last_verified") or
                     snapshot.get("pcu_investigation"))
    if isinstance(investigation, Mapping):
        modules = investigation.get("modules")
        if isinstance(modules, Mapping):
            for key, module in modules.items():
                if not isinstance(module, Mapping):
                    continue
                identity = (module.get("identity")
                            if isinstance(module.get("identity"), Mapping)
                            else {})
                raw = identity.get("raw_words",
                                   identity.get("serial_raw_words"))
                module_id = identity.get("module_id",
                                         module.get("module_id", key))
                serial = identity.get("serial_ascii",
                                      module.get("serial_ascii"))
                if isinstance(raw, (list, tuple)) and len(raw) >= 1:
                    decoded = _decode_pcu_identity_safe(raw)
                    if not decoded:
                        try:
                            mid = int(module_id)
                        except (TypeError, ValueError):
                            continue
                        identities[mid] = {
                            "module_id": mid, "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_investigation",
                            "invalid_identity": True,
                        }
                        continue
                    decoded_id = decoded.get("module_id")
                    decoded_serial = decoded.get("serial_ascii")
                    invalid = False
                    if decoded_id is not None and decoded_id != module_id:
                        invalid = True
                    elif serial is not None and isinstance(
                            decoded_serial, str) and decoded_serial.strip() \
                            and str(serial).strip() != decoded_serial.strip():
                        invalid = True
                    if invalid:
                        try:
                            mid = int(module_id)
                        except (TypeError, ValueError):
                            continue
                        identities[mid] = {
                            "module_id": mid, "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_investigation",
                            "invalid_identity": True,
                        }
                        continue
                    if serial is None:
                        serial = decoded_serial
                add(module_id, serial, raw, "snapshot_pcu_investigation")
    dual = snapshot.get("pcu_dual")
    if isinstance(dual, Mapping):
        modules = dual.get("modules")
        if isinstance(modules, Mapping):
            for key, module in modules.items():
                if not isinstance(module, Mapping):
                    continue
                data = module.get("data")
                identity = (data.get("identity")
                            if isinstance(data, Mapping) and
                            isinstance(data.get("identity"), Mapping) else {})
                raw = module.get("identity_raw_words",
                                 identity.get("raw_words"))
                module_id = identity.get("module_id", key)
                serial = module.get("serial_ascii",
                                    identity.get("serial_ascii"))
                if isinstance(raw, (list, tuple)) and len(raw) >= 1:
                    decoded = _decode_pcu_identity_safe(raw)
                    if not decoded:
                        try:
                            expected_invalid = int(module_id)
                        except (TypeError, ValueError):
                            continue
                        identities[expected_invalid] = {
                            "module_id": expected_invalid,
                            "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_dual",
                            "invalid_identity": True,
                        }
                        continue
                    decoded_id = decoded.get("module_id")
                    decoded_serial = decoded.get("serial_ascii")
                    invalid = False
                    try:
                        expected_id = int(module_id)
                    except (TypeError, ValueError):
                        expected_id = None
                    if expected_id is None or (
                            decoded_id is not None and
                            decoded_id != expected_id):
                        invalid = True
                    elif serial is not None and isinstance(
                            decoded_serial, str) and decoded_serial.strip() \
                            and str(serial).strip() != decoded_serial.strip():
                        invalid = True
                    if invalid:
                        if expected_id is None:
                            continue
                        identities[expected_id] = {
                            "module_id": expected_id, "serial_ascii": None,
                            "raw_words": list(raw),
                            "source": "snapshot_pcu_dual",
                            "invalid_identity": True,
                        }
                        continue
                    if serial is None:
                        serial = decoded_serial
                add(module_id, serial, raw, "snapshot_pcu_dual")
    persisted = snapshot.get("pcu_dual_last_verified")
    if isinstance(persisted, Mapping):
        capture = (persisted.get("capture")
                   if isinstance(persisted.get("capture"), Mapping)
                   else persisted)
        identity = (capture.get("identity")
                    if isinstance(capture.get("identity"), Mapping) else {})
        raw = identity.get("raw_words")
        module_id = identity.get("module_id", capture.get("module"))
        serial = identity.get("serial_ascii")
        if isinstance(raw, (list, tuple)) and len(raw) >= 1:
            decoded = _decode_pcu_identity_safe(raw)
            if not decoded:
                try:
                    mid = int(module_id)
                except (TypeError, ValueError):
                    return identities
                identities[mid] = {
                    "module_id": mid, "serial_ascii": None,
                    "raw_words": list(raw),
                    "source": "snapshot_pcu_dual_last_verified",
                    "invalid_identity": True,
                }
                return identities
            decoded_id = decoded.get("module_id")
            decoded_serial = decoded.get("serial_ascii")
            invalid = decoded_id is not None and decoded_id != module_id
            if serial is not None and isinstance(decoded_serial, str) and \
                    decoded_serial.strip() and \
                    str(serial).strip() != decoded_serial.strip():
                invalid = True
            if invalid:
                try:
                    mid = int(module_id)
                except (TypeError, ValueError):
                    return identities
                identities[mid] = {
                    "module_id": mid, "serial_ascii": None,
                    "raw_words": list(raw),
                    "source": "snapshot_pcu_dual_last_verified",
                    "invalid_identity": True,
                }
                return identities
            if serial is None:
                serial = decoded_serial
        add(module_id, serial, raw, "snapshot_pcu_dual_last_verified")
    return identities


def _selected_pcu_attribution(
        snapshot_blocks: Mapping[str, Any],
        snapshot_source: Mapping[str, Any]) -> dict[str, Any]:
    """Validate selected-module PCU bracket and identity evidence."""
    present = any(name in snapshot_blocks for name in SELECTED_PCU_BLOCKS)
    if not present:
        return {"present": False, "withheld": False, "reason": None,
                "category": None, "selector_value": None,
                "selector_check": None, "identity_source": None}
    selector_check = None
    for name in ("pcu_selector", "pcu_state_temperature", "pcu_electrical"):
        block = snapshot_blocks.get(name)
        if isinstance(block, Mapping) and isinstance(
                block.get("selector_check"), Mapping):
            selector_check = block.get("selector_check")
            break
    if not isinstance(selector_check, Mapping):
        return {"present": True, "withheld": True,
                "reason": "selector_check_missing",
                "category": "selector_identity_unverified",
                "selector_value": None, "selector_check": None,
                "identity_source": None}
    reason = selector_check.get("withheld_reason")
    category = selector_check.get("error_category")

    def withhold(reason_text: str, category_text: str = None) -> dict[str, Any]:
        return {
            "present": True, "withheld": True, "reason": reason_text,
            "category": category_text or category or
            "selector_identity_unverified",
            "selector_value": selector_value,
            "selector_check": dict(selector_check),
            "identity_source": selector_check.get("identity_source"),
        }

    before_raw = selector_check.get("before_raw")
    after_raw = selector_check.get("after_raw")
    selector_value = None
    if isinstance(before_raw, (list, tuple)) and len(before_raw) == 1 and \
            isinstance(before_raw[0], int) and \
            not isinstance(before_raw[0], bool) and \
            1 <= before_raw[0] <= 2:
        selector_value = int(before_raw[0])
    elif isinstance(selector_check.get("selector_before"), int) and \
            not isinstance(selector_check.get("selector_before"), bool) and \
            1 <= selector_check.get("selector_before") <= 2:
        selector_value = int(selector_check["selector_before"])
    else:
        selector_block = snapshot_blocks.get("pcu_selector")
        selector_raw = (selector_block.get("raw_words")
                        if isinstance(selector_block, Mapping) else None)
        if not isinstance(selector_raw, (list, tuple)) and \
                isinstance(selector_block, Mapping):
            selector_raw = selector_block.get("withheld_raw_words")
        if isinstance(selector_raw, (list, tuple)) and len(selector_raw) == 1 \
                and isinstance(selector_raw[0], int) and \
                not isinstance(selector_raw[0], bool) and \
                1 <= selector_raw[0] <= 2:
            selector_value = int(selector_raw[0])
    if selector_check.get("consistent") is not True:
        return withhold(str(reason or "selector_inconsistent"),
                        category or "selector_inconsistent")
    if isinstance(before_raw, (list, tuple)) and isinstance(after_raw, (list, tuple)):
        if list(before_raw) != list(after_raw):
            return withhold("selector_before_after_mismatch",
                            "selector_inconsistent")
    if selector_check.get("attribution") == "withheld":
        return withhold(str(reason or "attribution_withheld"))
    if selector_value is None:
        return withhold("selector_invalid_or_missing",
                        category or "selector_identity_unverified")

    known = _snapshot_known_pcu_identities(snapshot_source)
    identity = (selector_check.get("identity")
                if isinstance(selector_check.get("identity"), Mapping) else {})
    reported = selector_check.get("identity_verified")
    if reported is None and isinstance(identity.get("verified"), bool):
        reported = identity.get("verified")
    identity_module = selector_check.get(
        "identity_module_id", identity.get("module_id"))
    if identity_module is not None:
        if isinstance(identity_module, bool):
            return withhold("module_identity_invalid")
        try:
            identity_module = int(identity_module)
        except (TypeError, ValueError):
            return withhold("module_identity_invalid")
        if identity_module != selector_value:
            return withhold("module_identity_mismatch")
    serial = selector_check.get(
        "identity_serial_ascii", identity.get("serial_ascii"))
    if serial is not None and (not isinstance(serial, str) or not serial.strip()):
        return withhold("serial_identity_invalid")
    expected = known.get(selector_value)
    if expected is not None:
        if expected.get("module_id") != selector_value:
            return withhold("module_identity_mismatch")
        expected_serial = expected.get("serial_ascii")
        if not isinstance(expected_serial, str) or not expected_serial.strip():
            return withhold("serial_identity_missing")
        if isinstance(serial, str) and serial.strip() and \
                serial.strip() != expected_serial:
            return withhold("serial_identity_mismatch")
        serial = expected_serial
        if reported is False:
            return withhold(str(identity.get("reason") or
                                selector_check.get("identity_reason") or
                                "identity_unverified"))
        return {
            "present": True, "withheld": False, "reason": None,
            "category": None, "selector_value": selector_value,
            "selector_check": dict(selector_check),
            "identity_source": expected.get("source"),
        }
    if reported is True:
        # Owner-recorded selector identity evidence (serial when available,
        # otherwise explicitly recorded selector-only basis).
        if not isinstance(serial, str) or not serial.strip():
            if selector_check.get("identity_checked") is True:
                return withhold(str(
                    selector_check.get("identity_reason") or
                    "serial_identity_missing"))
        return {
            "present": True, "withheld": False, "reason": None,
            "category": None, "selector_value": selector_value,
            "selector_check": dict(selector_check),
            "identity_source": selector_check.get(
                "identity_source", "selector_identity_evidence"),
        }
    return withhold(str(
        identity.get("reason") or selector_check.get("identity_reason") or
        "identity_unverified"), "selector_identity_unverified")


def snapshot_to_latest(snapshot: Mapping[str, Any], device, catalogue) -> dict[str, Any]:
    """Build the existing /latest contract without a database dependency.

    Snapshot catalogue/provenance identity is validated before any raw words
    are decoded with the assigned Viewer catalogue. Incompatible or missing
    catalogue identity withholds decoding with an explicit error while raw
    block words and provenance are preserved.
    """
    sequence = int(snapshot.get("sequence") or 0)
    cycle_id = f"omarchy:{device.id}:{sequence}"
    started = snapshot.get("cycle_started_at") or snapshot.get("generated_at")
    completed = snapshot.get("cycle_completed_at") or snapshot.get("generated_at")
    compatibility = (catalogue.compatibility(device.model, device.firmware)[1]
                     if catalogue is not None else "unverified")
    snapshot_catalogue_id = snapshot.get("catalogue_id")
    snapshot_catalogue_version = snapshot.get("catalogue_version")
    snapshot_config_digest = snapshot.get("config_digest")
    gateway_value = snapshot.get("gateway")
    gateway = (copy.deepcopy(dict(gateway_value))
               if isinstance(gateway_value, Mapping) else {})
    snapshot_gateway_session = gateway.get("gateway_session_id")
    assigned_catalogue_id = getattr(catalogue, "id", None) if catalogue is not None else None
    assigned_catalogue_version = (getattr(catalogue, "version", None)
                                  if catalogue is not None else None)
    validation_errors: list[str] = []
    if catalogue is None:
        validation_errors.append("assigned_catalogue_missing")
    else:
        if not isinstance(snapshot_catalogue_id, str) or not snapshot_catalogue_id.strip():
            validation_errors.append("snapshot_catalogue_id_missing")
        elif snapshot_catalogue_id != assigned_catalogue_id:
            validation_errors.append(
                f"snapshot_catalogue_id_mismatch:{snapshot_catalogue_id}"
                f"!={assigned_catalogue_id}")
        if not isinstance(snapshot_catalogue_version, str) or \
                not snapshot_catalogue_version.strip():
            validation_errors.append("snapshot_catalogue_version_missing")
        elif snapshot_catalogue_version != assigned_catalogue_version:
            validation_errors.append(
                f"snapshot_catalogue_version_mismatch:{snapshot_catalogue_version}"
                f"!={assigned_catalogue_version}")
    if not isinstance(snapshot_config_digest, str) or \
            not snapshot_config_digest.strip():
        validation_errors.append("snapshot_config_digest_missing_or_invalid")
    if not isinstance(gateway_value, Mapping) or not gateway_value:
        validation_errors.append("snapshot_gateway_identity_missing")
    else:
        gateway_channel = gateway.get("channel")
        gateway_slave = gateway.get("slave_id")
        if not isinstance(gateway_channel, str) or not gateway_channel.strip():
            validation_errors.append("snapshot_gateway_channel_missing")
        if isinstance(gateway_slave, bool) or not isinstance(gateway_slave, int):
            validation_errors.append("snapshot_gateway_slave_missing")
        if "gateway_session_id" not in gateway or not (
                gateway.get("gateway_session_id") is None or
                (isinstance(gateway.get("gateway_session_id"), str) and
                 gateway.get("gateway_session_id").strip())):
            validation_errors.append("snapshot_gateway_session_invalid")
    snapshot_provenance = {
        "source": snapshot.get("source"),
        "service": snapshot.get("service"),
        "service_version": snapshot.get("service_version"),
        "device_id": snapshot.get("device_id"),
        "owner_id": snapshot.get("owner_id"),
        "contract": snapshot.get("contract"),
        "sequence": sequence,
        "generated_at": snapshot.get("generated_at"),
        "cycle_started_at": snapshot.get("cycle_started_at"),
        "cycle_completed_at": snapshot.get("cycle_completed_at"),
        "communication_outcome": snapshot.get("communication_outcome"),
        "read_only": snapshot.get("read_only"),
        "physical_write_capability": snapshot.get("physical_write_capability"),
        "catalogue_id": snapshot_catalogue_id,
        "catalogue_version": snapshot_catalogue_version,
        "config_digest": snapshot_config_digest,
        "gateway": copy.deepcopy(gateway),
        "gateway_channel": gateway.get("channel"),
        "gateway_slave_id": gateway.get("slave_id"),
        "gateway_session_id": snapshot_gateway_session,
    }
    snapshot_blocks = snapshot.get("blocks") or {}
    selector_attribution = _selected_pcu_attribution(snapshot_blocks, snapshot)
    reference = completed or started
    snapshot_age_reference = snapshot.get("generated_at") or reference
    raw_snapshot_blocks = (snapshot_blocks
                           if isinstance(snapshot_blocks, Mapping) else {})
    blocks = []
    measurements = []
    block_bytes: dict[str, dict[str, Any]] = {}
    ac_mask_words = None
    load_mask_words = None
    for index, (name, block) in enumerate(snapshot_blocks.items(), start=1):
        if not isinstance(block, Mapping):
            continue
        block_id = sequence * 100 + index
        raw_original = block.get("raw_words")
        raw_original = list(raw_original) if isinstance(raw_original, list) else None
        block_raw_required = raw_original
        if block_raw_required is None and isinstance(
                block.get("withheld_raw_words"), list):
            block_raw_required = list(block.get("withheld_raw_words"))
        block_prov = (block.get("provenance")
                      if isinstance(block.get("provenance"), Mapping) else {})
        block_prov_copy = copy.deepcopy(dict(block_prov)) if block_prov else {}
        block_errors = list(validation_errors)
        if not block_prov:
            block_errors.append("block_provenance_missing")
        else:
            for prov_key in ("catalogue_id", "catalogue_version", "config_digest"):
                prov_val = block_prov.get(prov_key)
                if not isinstance(prov_val, str) or not prov_val.strip():
                    block_errors.append(f"block_{prov_key}_missing")
            prov_cat = block_prov.get("catalogue_id")
            prov_ver = block_prov.get("catalogue_version")
            if isinstance(prov_cat, str) and prov_cat.strip():
                if catalogue is not None and prov_cat != assigned_catalogue_id:
                    block_errors.append(
                        f"block_catalogue_id_mismatch:{prov_cat}!={assigned_catalogue_id}")
                elif isinstance(snapshot_catalogue_id, str) and \
                        snapshot_catalogue_id and prov_cat != snapshot_catalogue_id:
                    block_errors.append(
                        f"block_snapshot_catalogue_id_mismatch:{prov_cat}"
                        f"!={snapshot_catalogue_id}")
            if isinstance(prov_ver, str) and prov_ver.strip():
                if catalogue is not None and prov_ver != assigned_catalogue_version:
                    block_errors.append(
                        f"block_catalogue_version_mismatch:{prov_ver}"
                        f"!={assigned_catalogue_version}")
                elif isinstance(snapshot_catalogue_version, str) and \
                        snapshot_catalogue_version and \
                        prov_ver != snapshot_catalogue_version:
                    block_errors.append(
                        f"block_snapshot_catalogue_version_mismatch:{prov_ver}"
                        f"!={snapshot_catalogue_version}")
            prov_digest = block_prov.get("config_digest")
            if isinstance(prov_digest, str) and prov_digest.strip() and \
                    isinstance(snapshot_config_digest, str) and \
                    snapshot_config_digest.strip() and \
                    prov_digest != snapshot_config_digest:
                block_errors.append(
                    f"block_config_digest_mismatch:{prov_digest}"
                    f"!={snapshot_config_digest}")
            if "gateway_session_id" not in block_prov:
                block_errors.append("block_gateway_session_id_missing")
            else:
                prov_session = block_prov.get("gateway_session_id")
                if snapshot_gateway_session is not None and \
                        prov_session is not None and \
                        prov_session != snapshot_gateway_session:
                    block_errors.append(
                        f"block_gateway_session_mismatch:{prov_session}"
                        f"!={snapshot_gateway_session}")
        # De-duplicate while preserving first-seen order.
        block_errors = list(dict.fromkeys(block_errors))
        requested_outcome = block.get("outcome")
        fresh_flag_present = "fresh" in block
        block_fresh_flag = (block.get("fresh") is True
                            if fresh_flag_present else requested_outcome == "success")
        computed_age = _age_seconds(
            snapshot_age_reference, block.get("response_received_at"))
        if computed_age is None:
            raw_age = block.get("age_s")
            if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool):
                computed_age = round(max(0.0, float(raw_age)), 3)
        max_age_s = block.get("max_age_s")
        age_stale = bool(
            max_age_s is not None and computed_age is not None and
            isinstance(max_age_s, (int, float)) and
            not isinstance(max_age_s, bool) and computed_age > max_age_s)
        current_communication_fresh = bool(
            requested_outcome == "success" and block_fresh_flag and not age_stale)
        selector_check = block.get("selector_check")
        attribution_withheld = False
        attribution_reason = None
        attribution_category = None
        if name in SELECTED_PCU_BLOCKS:
            if selector_attribution.get("withheld"):
                attribution_withheld = True
                attribution_reason = selector_attribution.get("reason")
                attribution_category = selector_attribution.get("category")
            if requested_outcome == "attribution_withheld" or \
                    block.get("withheld_raw_words") is not None:
                attribution_withheld = True
                attribution_reason = (
                    block.get("withheld_reason") or block.get("error") or
                    attribution_reason or "attribution_withheld")
                attribution_category = (
                    block.get("error_category") or attribution_category or
                    "selector_identity_issue")
        withheld_raw_words = None
        raw_words_for_public = raw_original
        decode_outcome = "not_run"
        decode_error = None
        if attribution_withheld:
            withheld_raw_words = (
                list(block.get("withheld_raw_words"))
                if isinstance(block.get("withheld_raw_words"), (list, tuple))
                else raw_original)
            raw_words_for_public = None
            decode_outcome = "not_run"
            decode_error = (
                f"attribution_withheld:{attribution_category}:"
                f"{attribution_reason}")
        elif block_errors:
            decode_outcome = "not_run"
            decode_error = "; ".join(block_errors)
        elif requested_outcome != "success":
            decode_outcome = "not_run"
            decode_error = None
        elif not current_communication_fresh:
            decode_outcome = "not_run"
            decode_error = ("block_stale_outside_max_age" if age_stale
                            else "block_not_fresh")
        elif raw_original is None:
            decode_outcome = "not_run"
            decode_error = "raw_words_missing"
        else:
            decode_outcome = "not_run"
        item: dict[str, Any] = {
            "block_id": block_id,
            "cycle_id": cycle_id,
            "device_id": device.id,
            "name": name,
            "start_address": block.get("address"),
            "register_count": block.get("count"),
            "request_started_at": block.get("request_started_at"),
            "response_received_at": block.get("response_received_at"),
            "latency_ms": block.get("latency_ms"),
            "outcome": ("attribution_withheld" if attribution_withheld
                        else requested_outcome),
            "error": block.get("error"),
            "error_category": block.get("error_category"),
            "raw_words": raw_words_for_public,
            "decode_outcome": decode_outcome,
            "storage_outcome": "not_persisted",
            "decode_error": decode_error,
            "storage_error": None,
            "catalogue_id": assigned_catalogue_id,
            "catalogue_version": assigned_catalogue_version,
            "snapshot_catalogue_id": snapshot_catalogue_id,
            "snapshot_catalogue_version": snapshot_catalogue_version,
            "config_digest": (
                block_prov.get("config_digest")
                if block_prov.get("config_digest") is not None
                else snapshot_config_digest),
            "gateway_session_id": (
                block_prov.get("gateway_session_id")
                if "gateway_session_id" in block_prov
                else snapshot_gateway_session),
            "decoder_version": DECODER_VERSION,
            "provenance": (block_prov_copy if block_prov_copy else
                           copy.deepcopy(snapshot_provenance)),
            "raw_block_reference": {
                "snapshot_sequence": sequence,
                "block_name": name,
                "block_id": block_id,
                "cycle_id": cycle_id,
                "address": block.get("address"),
                "count": block.get("count"),
                "source": "omarchy_snapshot",
            },
            "snapshot_sequence": sequence,
            "age_s": computed_age,
            "max_age_s": max_age_s,
            "fresh": False,
            "stale": True,
            "source": "omarchy_snapshot",
            "capability_status": block.get("capability_status"),
            "capability_mask": copy.deepcopy(block.get("capability_mask")),
        }
        if block.get("selector_check") is not None:
            item["selector_check"] = copy.deepcopy(block["selector_check"])
        if name in SELECTED_PCU_BLOCKS:
            item["attribution_status"] = (
                "withheld" if attribution_withheld else "verified")
            if attribution_withheld:
                item["attribution_withheld"] = True
                item["withheld_reason"] = attribution_reason
                item["withheld_raw_words"] = withheld_raw_words
        if block.get("withheld_raw_words") is not None:
            item["withheld_raw_words"] = (
                list(block.get("withheld_raw_words"))
                if isinstance(block.get("withheld_raw_words"), (list, tuple))
                else block.get("withheld_raw_words"))
        last_success = block.get("last_success")
        if isinstance(last_success, Mapping):
            last_success_public = copy.deepcopy(dict(last_success))
            last_success_public["fresh"] = False
            last_success_public["stale"] = bool(
                not current_communication_fresh or
                requested_outcome != "success" or
                bool(block_errors) or attribution_withheld or
                last_success.get("stale") is True)
            last_success_public["historical"] = bool(
                not current_communication_fresh or
                requested_outcome != "success" or
                bool(block_errors) or attribution_withheld)
            item["last_success"] = last_success_public
        blocks.append(item)
        block_bytes[name] = item
        if name == "ac" and raw_original is not None and len(raw_original) >= 4:
            ac_mask_words = raw_original[:4]
        if name == "load_mask" and raw_original is not None and \
                len(raw_original) >= 4:
            load_mask_words = raw_original[:4]
        if (catalogue is None or not current_communication_fresh or
                attribution_withheld or block_errors or
                raw_original is None):
            item["fresh"] = False
            item["stale"] = True
            continue
        expected_word_count = block.get("count")
        if isinstance(expected_word_count, int) and \
                not isinstance(expected_word_count, bool) and \
                expected_word_count >= 0 and \
                len(raw_original) != expected_word_count:
            item["decode_outcome"] = "decode_error"
            item["decode_error"] = (
                f"raw_word_count_mismatch:{len(raw_original)}"
                f"!={expected_word_count}")
            item["fresh"] = False
            item["stale"] = True
            continue
        try:
            decoded = decode_block(catalogue, int(block.get("address") or 0),
                                   raw_original)
        except Exception as exc:
            item["decode_outcome"] = "decode_error"
            item["decode_error"] = f"{type(exc).__name__}: {exc}"
            item["fresh"] = False
            item["stale"] = True
            continue
        item["decode_outcome"] = "success"
        item["decode_error"] = None
        item["fresh"] = bool(current_communication_fresh)
        item["stale"] = not item["fresh"]
        definitions = {definition.id: definition
                       for definition in catalogue.definitions}
        for measurement in decoded:
            definition = definitions.get(measurement.measurement_id)
            address = measurement.raw_address
            if AC_MASK_ADDRESS <= address < AC_MASK_ADDRESS + 64:
                capability = _mask_status(ac_mask_words, AC_MASK_ADDRESS, address)
            elif LOAD_MASK_ADDRESS <= address < LOAD_MASK_ADDRESS + LOAD_MASK_SPAN:
                capability = _mask_status(load_mask_words, LOAD_MASK_ADDRESS, address)
            else:
                capability = "not_applicable"
            unit, unit_status = _projected_unit(
                measurement.measurement_id, measurement.unit)
            measurement_entry = {
                "measurement_id": block_id * 1000 + len(measurements) + 1,
                "device_id": device.id,
                "cycle_id": cycle_id,
                "block_id": block_id,
                "name": measurement.measurement_id,
                "raw_address": measurement.raw_address,
                "raw_words": list(measurement.raw_words),
                "value": measurement.value,
                "unit": unit,
                "decoder_version": measurement.decoder_version,
                "semantic_status": measurement.semantic_status,
                "validation_status": measurement.semantic_status,
                "sign_status": (definition.sign_status if definition is not None
                                else "unvalidated"),
                "catalogue_id": assigned_catalogue_id,
                "catalogue_version": assigned_catalogue_version,
                "snapshot_catalogue_id": snapshot_catalogue_id,
                "snapshot_catalogue_version": snapshot_catalogue_version,
                "config_digest": item["config_digest"],
                "gateway_session_id": item["gateway_session_id"],
                "provenance": (copy.deepcopy(block_prov_copy)
                               if block_prov_copy else
                               copy.deepcopy(snapshot_provenance)),
                "raw_block_reference": copy.deepcopy(item["raw_block_reference"]),
                "request_started_at": block.get("request_started_at"),
                "response_received_at": block.get("response_received_at"),
                "observed_at": block.get("response_received_at"),
                "communication_latency_ms": block.get("latency_ms"),
                "communication_outcome": block.get("outcome"),
                "decode_outcome": "success",
                "storage_outcome": "not_persisted",
                "catalogue_compatibility_status": compatibility,
                "capability_status": capability,
                "snapshot_sequence": sequence,
                "fresh": item["fresh"],
                "stale": item["stale"],
                "measurement_age_s": computed_age,
                "age_s": computed_age,
                "source": "omarchy_snapshot",
            }
            if unit_status is not None:
                measurement_entry["unit_status"] = unit_status
                measurement_entry["original_unit"] = measurement.unit
                measurement_entry["display_unit"] = "raw"
            measurements.append(measurement_entry)
    projection_errors: list[str] = []
    auto_candidates: dict[str, dict[str, Any]] = {}
    if not validation_errors:
        try:
            auto_candidates = _automatic_pcu_candidates(snapshot)
        except Exception as exc:
            projection_errors.append(
                f"automatic_pcu_projection_failed:{type(exc).__name__}: {exc}")
    automatic_measurements: list[dict[str, Any]] = []
    if not validation_errors:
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
                    module=module_summary,
                    blocks=candidate.get("blocks") or {},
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
        if not validation_errors:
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
                    f"historical_pcu_projection_failed:"
                    f"{type(exc).__name__}: {exc}")
    for measurement in measurements:
        measurement.setdefault("snapshot_catalogue_id", snapshot_catalogue_id)
        measurement.setdefault("snapshot_catalogue_version",
                               snapshot_catalogue_version)
        measurement.setdefault("config_digest", snapshot_config_digest)
        measurement.setdefault("gateway_session_id", snapshot_gateway_session)
        measurement.setdefault("provenance",
                               copy.deepcopy(snapshot_provenance))
        measurement.setdefault("raw_block_reference", {
            "snapshot_sequence": sequence,
            "block_id": measurement.get("block_id"),
            "cycle_id": cycle_id,
            "source": "omarchy_snapshot",
        })
        channel = str(measurement.get("name") or "")
        original_unit = measurement.get("unit")
        unit, unit_status = _projected_unit(channel, original_unit)
        if unit_status is not None:
            measurement["unit"] = unit
            measurement["unit_status"] = unit_status
            measurement["original_unit"] = original_unit
            measurement["display_unit"] = "raw"
    try:
        calculated = derived(measurements, reference_time=reference)
    except Exception:
        calculated = {}
    cycle = {
        "cycle_id": cycle_id,
        "device_id": device.id,
        "started_at": started,
        "completed_at": completed,
        "catalogue_id": assigned_catalogue_id,
        "catalogue_version": assigned_catalogue_version,
        "snapshot_catalogue_id": snapshot_catalogue_id,
        "snapshot_catalogue_version": snapshot_catalogue_version,
        "config_digest": snapshot_config_digest,
        "gateway_session_id": snapshot_gateway_session,
        "decoder_version": DECODER_VERSION,
        "overrun": bool(snapshot.get("overrun")),
        "communication_outcome": snapshot.get("communication_outcome"),
        "catalogue_compatibility_status": compatibility,
    }
    snapshot_projection = {
        "sequence": sequence,
        "generated_at": snapshot.get("generated_at"),
        "cycle_started_at": snapshot.get("cycle_started_at"),
        "cycle_completed_at": snapshot.get("cycle_completed_at"),
        "source": "omarchy_ram_snapshot",
        "read_only": True,
        "physical_write_capability": False,
        "persistence": "ram_only",
        "device_id": snapshot.get("device_id"),
        "owner_id": snapshot.get("owner_id"),
        "catalogue_id": snapshot_catalogue_id,
        "catalogue_version": snapshot_catalogue_version,
        "config_digest": snapshot_config_digest,
        "gateway": copy.deepcopy(gateway),
        "gateway_session_id": snapshot_gateway_session,
        "provenance": copy.deepcopy(snapshot_provenance),
        "catalogue_identity_valid": not validation_errors,
        "decode_withheld": bool(validation_errors),
        "validation_errors": list(validation_errors),
    }
    result = {
        "device_id": device.id,
        "cycle": cycle,
        "measurements": measurements,
        "blocks": blocks,
        "derived": calculated,
        "snapshot": snapshot_projection,
        "provenance": copy.deepcopy(snapshot_provenance),
        "projection_validation": {
            "assigned_catalogue_id": assigned_catalogue_id,
            "assigned_catalogue_version": assigned_catalogue_version,
            "snapshot_catalogue_id": snapshot_catalogue_id,
            "snapshot_catalogue_version": snapshot_catalogue_version,
            "catalogue_identity_valid": not validation_errors,
            "decode_withheld": bool(validation_errors),
            "errors": list(validation_errors),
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
