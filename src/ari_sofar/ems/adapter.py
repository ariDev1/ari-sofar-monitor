"""Read-only measurement source adapters for the EMS.

Production telemetry is read from the existing persisted evidence database via
read-only queries. No adapter opens a transport or starts acquisition. A
synthetic/recorded Emonio adapter is provided as an architecture boundary; it
does not depend on a running Emonio installation.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Mapping

from ..auxiliary import mask_self_bits_set, mask_supports
from ..faults import FAULT_WORD_RANGES
from ..web.queries import EvidenceQueries
from .analysis import build_frame, validate_frame
from .models import MeasurementFrame, iso_now, parse_timestamp
from .normalize import compute_pv_total
from ..control.firmware_semantics import (
    BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
    attach_firmware_semantics,
    interpret_bms_low_temperature_indication,
)


class MeasurementSourceAdapter:
    name = "adapter"

    def frame_for_device(self, device, *, now: str | None = None,
                         extras: Mapping[str, Mapping[str, Any]] | None = None,
                         validation_options: Mapping[str, Any] | None = None) -> MeasurementFrame:
        raise NotImplementedError


class ProductionMeasurementAdapter(MeasurementSourceAdapter):
    """Consume existing production evidence read-only; never opens a transport."""
    name = "production_measurements"

    def __init__(self, queries: EvidenceQueries | str | Path | None = None):
        if isinstance(queries, EvidenceQueries):
            self.queries = queries
        elif queries is not None:
            self.queries = EvidenceQueries(queries)
        else:
            self.queries = None

    def _latest_auxiliary(self, device_id: str, parameter_ids: tuple[str, ...]):
        if self.queries is None:
            return {}
        result = {}
        try:
            with self.queries.connect() as db:
                for parameter_id in parameter_ids:
                    row = db.execute(
                        """SELECT v.value_json,b.response_received_at,
                                  s.snapshot_id,b.start_address,b.raw_words_json,
                                  s.kind,b.block_id
                           FROM auxiliary_snapshots s
                           JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                           JOIN auxiliary_values v ON v.block_id=b.block_id
                           WHERE s.device_id=? AND b.parameter_id=?
                             AND b.outcome='success' AND b.decode_outcome='success'
                           ORDER BY b.response_received_at DESC, b.block_id DESC
                           LIMIT 1""", (device_id, parameter_id)).fetchone()
                    if row is None:
                        continue
                    raw_value = json.loads(row[0])
                    field_payload = None
                    if isinstance(raw_value, dict) and "fields" in raw_value:
                        fields = raw_value.get("fields") or {}
                        field = fields.get(parameter_id)
                        if field is None and len(fields) == 1:
                            field = next(iter(fields.values()))
                        if isinstance(field, dict):
                            field_payload = field
                            raw_value = field.get("value", field.get("decoded_candidate"))
                    try:
                        raw_words = (json.loads(row[4]) if row[4] is not None else None)
                    except (TypeError, ValueError):
                        raw_words = None
                    if field_payload is not None and field_payload.get("raw_words") is not None:
                        raw_words = field_payload.get("raw_words")
                    result[parameter_id] = {
                        "value": raw_value,
                        "observed_at": row[1],
                        "snapshot_id": row[2],
                        "raw_address": row[3],
                        "raw_words": raw_words,
                        "kind": row[5],
                        "block_id": row[6],
                        "field": field_payload,
                        "source": "production_auxiliary_evidence",
                    }
        except Exception:
            return {}
        return result

    def _latest_diagnostic(self, device_id: str, kind: str,
                           parameter_ids: tuple[str, ...]):
        """Read existing persisted diagnostic auxiliary evidence (no request)."""
        if self.queries is None:
            return {}
        result = {}
        try:
            with self.queries.connect() as db:
                for parameter_id in parameter_ids:
                    row = db.execute(
                        """SELECT v.value_json,b.response_received_at,
                                  s.snapshot_id,b.start_address,
                                  b.raw_words_json
                           FROM auxiliary_snapshots s
                           JOIN auxiliary_blocks b ON b.snapshot_id=s.snapshot_id
                           JOIN auxiliary_values v ON v.block_id=b.block_id
                           WHERE s.device_id=? AND s.kind=? AND b.parameter_id=?
                             AND b.outcome='success' AND b.decode_outcome='success'
                           ORDER BY b.response_received_at DESC, b.block_id DESC
                           LIMIT 1""",
                        (device_id, kind, parameter_id)).fetchone()
                    if row is None:
                        continue
                    try:
                        value = json.loads(row[0])
                    except (TypeError, ValueError):
                        continue
                    try:
                        raw_words = (json.loads(row[4]) if row[4] is not None else None)
                    except (TypeError, ValueError):
                        raw_words = None
                    result[parameter_id] = {
                        "value": value, "observed_at": row[1],
                        "snapshot_id": row[2], "raw_address": row[3],
                        "raw_words": raw_words,
                    }
        except Exception:
            return {}
        return result

    def frame_for_device(self, device, *, now: str | None = None,
                         extras: Mapping[str, Mapping[str, Any]] | None = None,
                         validation_options: Mapping[str, Any] | None = None) -> MeasurementFrame:
        if self.queries is None:
            raise ValueError("ProductionMeasurementAdapter requires read-only queries or a database path")
        stamp = now or iso_now()
        snapshot = self.queries.latest(device.id)
        cycle = snapshot.get("cycle")
        internal = self.queries.latest_internal(device.id)
        channels: dict[str, dict[str, Any]] = {}
        if cycle is None:
            frame = build_frame(
                device_id=device.id, device_name=device.name,
                source=self.name, channels={}, cycle_id=None,
                reference_time=stamp, generated_at=stamp,
                metadata={"production_database_read_only": True,
                          "cycle_complete": False,
                          "device_model": getattr(device, "model", ""),
                          "device_firmware": getattr(device, "firmware", ""),
                          "catalogue": getattr(device, "catalogue", "")},
                capabilities={},
                validation_options=validation_options or {})
            return attach_firmware_semantics(frame, device)
        for measurement in snapshot.get("measurements") or []:
            name = measurement.get("name")
            if not name:
                continue
            quality = "valid"
            if measurement.get("capability_status") == "unsupported":
                quality = "unsupported"
            elif measurement.get("value") is None or measurement.get("decode_outcome") == "error":
                quality = "invalid"
            channels[name] = {
                "value": measurement.get("value"),
                "unit": measurement.get("unit"),
                "observed_at": measurement.get("response_received_at"),
                "cycle_id": cycle.get("cycle_id"),
                "measurement_id": measurement.get("measurement_id"),
                "block_id": measurement.get("block_id"),
                "quality": quality,
                "capability_status": measurement.get("capability_status"),
                "source": "production_measurement",
                "raw_address": measurement.get("raw_address"),
                "raw_words": measurement.get("raw_words"),
                "catalogue_id": measurement.get("catalogue_id"),
                "catalogue_version": measurement.get("catalogue_version"),
                "semantic_status": measurement.get("semantic_status"),
                "validation_status": measurement.get("validation_status"),
                "sign_status": measurement.get("sign_status"),
            }
        # Signed AC LOAD/EPS capability gating: when the same cycle's valid
        # load_mask block declares an address unsupported and no measurement
        # exists, expose it explicitly as unavailable rather than zero/missing.
        load_mask_block = next(
            (block for block in (snapshot.get("blocks") or [])
             if block.get("name") == "load_mask" and
             block.get("outcome") == "success" and
             isinstance(block.get("raw_words"), list) and
             len(block.get("raw_words")) == 4), None)
        if load_mask_block is not None:
            words = tuple(load_mask_block["raw_words"])
            try:
                usable_mask = mask_self_bits_set(words, 0x0500)
            except ValueError:
                usable_mask = False
            if usable_mask:
                for source_name, address in (
                        ("load_active_power_total", 0x0504),
                        ("load_active_power_l1", 0x050C),
                        ("load_active_power_l2", 0x0514),
                        ("load_active_power_l3", 0x051C)):
                    if source_name in channels:
                        continue
                    try:
                        supported = mask_supports(words, 0x0500, address)
                    except ValueError:
                        supported = True  # unknown range remains missing
                    if not supported:
                        channels[source_name] = {
                            "value": None, "unit": "W",
                            "observed_at": load_mask_block.get("response_received_at"),
                            "cycle_id": cycle.get("cycle_id"),
                            "block_id": load_mask_block.get("block_id"),
                            "quality": "unsupported",
                            "capability_status": "unsupported",
                            "source": "production_load_capability_mask",
                            "raw_address": address,
                            "raw_words": None,
                            "semantic_status": "provisional",
                        }
        # Independent latest-success DC bus / state evidence keeps its own
        # timestamp; stale evidence is not relabelled as same-cycle data.
        for source_name, key in (("dc_bus_voltage", "bus"),
                                 ("inverter_operating_state", "state")):
            measurement = internal.get(key)
            if measurement is None:
                continue
            if source_name in channels:
                continue
            channels[source_name] = {
                "value": measurement.get("value"),
                "unit": measurement.get("unit"),
                "observed_at": measurement.get("response_received_at"),
                "cycle_id": measurement.get("cycle_id"),
                "measurement_id": measurement.get("measurement_id"),
                "block_id": measurement.get("block_id"),
                "quality": "valid" if measurement.get("value") is not None else "invalid",
                "capability_status": measurement.get("capability_status"),
                "source": "production_independent_latest_success",
                "raw_address": measurement.get("raw_address"),
                "raw_words": measurement.get("raw_words"),
                "semantic_status": measurement.get("semantic_status"),
                "validation_status": measurement.get("validation_status"),
                "sign_status": measurement.get("sign_status"),
            }
        # Derived same-block PV total when production derived it; no synthetic
        # sum is fabricated here if absent.
        derived = snapshot.get("derived") or {}
        pv_total = derived.get("pv_interface_combined_power")
        if isinstance(pv_total, dict) and pv_total.get("value") is not None and not pv_total.get("withheld"):
            sources = pv_total.get("sources") or []
            observed = [item.get("response_received_at") for item in sources
                        if item.get("response_received_at")]
            block_id = sources[0].get("block_id") if sources else None
            channels["pv_interface_combined_power"] = {
                "value": pv_total.get("value"), "unit": pv_total.get("unit", "W"),
                "observed_at": max(observed) if observed else (cycle.get("completed_at") or cycle.get("started_at")),
                "cycle_id": cycle.get("cycle_id"), "block_id": block_id,
                "quality": "derived", "source": "production_derived",
                "semantic_status": "calculated_from_stored_sources",
            }
        if extras:
            for key, record in extras.items():
                if key in channels:
                    continue
                channels[key] = dict(record)
        auxiliary = self._latest_auxiliary(
            device.id, ("energy_storage_mode", "pcc_measurement_source_mode"))
        if "energy_storage_mode" in auxiliary and "energy_management_mode" not in channels:
            record = auxiliary["energy_storage_mode"]
            channels["energy_management_mode"] = {
                "value": record["value"], "unit": "mode",
                "observed_at": record["observed_at"], "quality": "valid",
                "source": "production_auxiliary_evidence",
                "raw_address": record["raw_address"],
            }
        # Existing persisted diagnostic evidence is exposed when available;
        # timestamps are preserved and validation marks aged evidence stale.
        # Inverter-held configured current limits are static configuration
        # context, not dynamic BMS permission; preserve separate provenance.
        configured_candidates: dict[str, list[tuple[str, dict[str, Any], Any]]] = {
            "battery_max_charge_current": [],
            "battery_max_discharge_current": [],
        }
        metadata_limits = self._latest_diagnostic(
            device.id, "device_metadata",
            ("battery_max_charge_current", "battery_max_discharge_current"))
        for source_id in configured_candidates:
            record = metadata_limits.get(source_id)
            if record is not None and record.get("value") is not None:
                configured_candidates[source_id].append(
                    (record["observed_at"], record, record["value"]))
        diagnostic_configured = self._latest_diagnostic(
            device.id, "diagnostics_battery_configured_limits",
            ("battery_configured_limits",))
        configured_block = diagnostic_configured.get("battery_configured_limits")
        if configured_block is not None:
            payload = configured_block.get("value") or {}
            fields = payload.get("fields") if isinstance(payload, dict) else {}
            for source_id in configured_candidates:
                field = (fields or {}).get(source_id)
                if isinstance(field, dict) and field.get("value") is not None:
                    configured_candidates[source_id].append(
                        (configured_block["observed_at"], {
                            "raw_address": field.get("address"),
                            "raw_words": field.get("raw_words"),
                            "source": "production_diagnostic_evidence",
                            "unit": field.get("unit", "A"),
                        }, field.get("value")))
        for source_id, channel_name in (
                ("battery_max_charge_current", "battery_configured_charge_limit_a"),
                ("battery_max_discharge_current", "battery_configured_discharge_limit_a")):
            if channel_name in channels or not configured_candidates[source_id]:
                continue
            observed_at, record, value = max(
                configured_candidates[source_id],
                key=lambda item: parse_timestamp(item[0]) or parse_timestamp(stamp))
            channels[channel_name] = {
                "value": value, "unit": record.get("unit", "A"),
                "observed_at": observed_at, "quality": "valid",
                "source": record.get("source", "production_metadata_evidence"),
                "raw_address": record.get("raw_address"),
                "raw_words": record.get("raw_words"),
                "semantic_status": "documented_unverified",
            }
        diagnostic_limits = self._latest_diagnostic(
            device.id, "diagnostics_battery_limits",
            ("battery_current_limits",))
        limits_record = diagnostic_limits.get("battery_current_limits")
        if limits_record is not None:
            payload = limits_record.get("value") or {}
            fields = payload.get("fields") if isinstance(payload, dict) else {}
            for field_name, channel_name in (
                ("battery_charge_current_limit", "battery_charge_limit_a"),
                ("battery_discharge_current_limit", "battery_discharge_limit_a"),
            ):
                field = (fields or {}).get(field_name)
                if not isinstance(field, dict) or channel_name in channels:
                    continue
                value = field.get("value", field.get("decoded_candidate"))
                if value is None:
                    continue
                channels[channel_name] = {
                    "value": value, "unit": field.get("unit", "A"),
                    "observed_at": limits_record["observed_at"],
                    "quality": "valid",
                    "source": "production_diagnostic_evidence",
                    "raw_address": field.get("address", limits_record["raw_address"]),
                    "raw_words": field.get("raw_words"),
                    "semantic_status": field.get("semantic_status", "documented_unverified"),
                    "sign_status": field.get("sign_status", "not_applicable"),
                }
        fault_diagnostic = {}
        for parameter_id in ("fault_words_1_18_0405", "fault_words_1_18",
                             "fault_words_19_30"):
            found = self._latest_diagnostic(
                device.id, "diagnostics_fault_status", (parameter_id,))
            if parameter_id in found:
                fault_diagnostic[parameter_id] = found[parameter_id]
        if fault_diagnostic and "fault_indicators" not in channels:
            active, unknown_active, block_times = [], [], []
            block_observations = {}
            addresses = {}
            conflict = False

            def add_unique(target, entries):
                seen = {
                    (item.get("fault_number"), item.get("address"),
                     item.get("bit"))
                    if isinstance(item, dict) and "address" in item and
                    "bit" in item else ("raw", repr(item))
                    for item in target}
                for entry in entries or ():
                    key = ((entry.get("fault_number"), entry.get("address"),
                            entry.get("bit"))
                           if isinstance(entry, dict) and "address" in entry and
                           "bit" in entry else ("raw", repr(entry)))
                    if key not in seen:
                        target.append(entry)
                        seen.add(key)

            for parameter_id, record in fault_diagnostic.items():
                block_times.append(record["observed_at"])
                block_observations[parameter_id] = record["observed_at"]
                payload = record.get("value") or {}
                faults = payload.get("faults") if isinstance(payload, dict) else None
                if isinstance(faults, dict):
                    add_unique(active, faults.get("active"))
                    add_unique(unknown_active, faults.get("unknown_active"))
                    start = record.get("raw_address")
                    raw = record.get("raw_words")
                    expected = 0x0432 if parameter_id == "fault_words_19_30" else 0x0405
                    width = 12 if expected == 0x0432 else 18
                    if (start != expected or not isinstance(raw, (tuple, list))
                            or not 0 < len(raw) <= width
                            or len(raw) != faults.get("read_word_count")
                            or any(type(w) is not int or not 0 <= w <= 65535 for w in raw)):
                        conflict = True
                        continue
                    for address, word in enumerate(raw, expected):
                        if addresses.setdefault(address, word) != word:
                            conflict = True
                else:
                    conflict = True
            read_words = 0 if conflict else len(addresses)
            if any(addresses.values()):
                from ..faults import decode_fault_words
                decoded = decode_fault_words(addresses)
                for target, key in ((active, "active"), (unknown_active, "unknown_active")):
                    add_unique(target, decoded[key])
            # Both reviewed blocks (18 + 12 words) must be present for complete
            # coverage; a partial read is never promoted to fault-free.
            coverage_complete = (read_words >= 30 and
                                 "fault_words_19_30" in fault_diagnostic and
                                 any(name in fault_diagnostic for name in
                                     ("fault_words_1_18_0405", "fault_words_1_18")))
            mask_evidence = None
            mask_record = self._latest_auxiliary(
                device.id, ("realtime_sysinfo_mask",)).get("realtime_sysinfo_mask")
            if mask_record is not None:
                words = mask_record.get("raw_words") or mask_record.get("value")
                if isinstance(words, str):
                    try:
                        number = int(words, 16)
                        words = [(number >> shift) & 0xFFFF
                                 for shift in (48, 32, 16, 0)]
                    except ValueError:
                        words = None
                if (isinstance(words, (list, tuple)) and len(words) == 4 and
                        mask_self_bits_set(tuple(words), 0x0400)):
                    unsupported = []
                    supported_words = 0
                    for base, count in FAULT_WORD_RANGES:
                        for address in range(base, base + count):
                            if mask_supports(tuple(words), 0x0400, address):
                                supported_words += 1
                            else:
                                unsupported.append(f"0x{address:04X}")
                    required_addresses = {
                        a for base, count in FAULT_WORD_RANGES
                        for a in range(base, base + count)
                        if mask_supports(tuple(words), 0x0400, a)}
                    if not required_addresses.issubset(addresses):
                        read_words = 0
                        coverage_complete = False
                    mask_evidence = {
                        "address": 0x0400,
                        "raw_words": list(words),
                        "self_bits_valid": True,
                        "observed_at": mask_record["observed_at"],
                        "supported_fault_words": supported_words,
                        "unsupported_fault_words": unsupported,
                    }
            value = {
                "active": active, "unknown_active": unknown_active,
                "source_blocks": sorted(fault_diagnostic),
                "block_observations": block_observations,
                "fault_word_basis": "persisted_extended_diagnostics",
                "read_word_count": read_words,
                "expected_word_count": 30,
                "coverage_complete": coverage_complete,
                "fault_map_version": "sofar-g3-v1.22-faults/1",
            }
            if mask_evidence is not None:
                value["mask_evidence"] = mask_evidence
            channels["fault_indicators"] = {
                "value": value,
                "unit": "flags", "observed_at": min(block_times),
                "quality": "valid",
                "source": "production_diagnostic_evidence",
            }
        # Raw BMS protection/alarm words from persisted diagnostic evidence.
        # Bit 12 / combined U32 bit 28 has a firmware-specific low-temperature
        # charging indication meaning; other bit meanings remain unresolved and
        # no zero/nonzero value is mapped to alarm-free or a control permission.
        bms_diagnostic = self._latest_diagnostic(
            device.id, "diagnostics_bms", ("bms_realtime", "bms_alarms"))
        bms_record = bms_diagnostic.get("bms_realtime")
        alarm_record = bms_diagnostic.get("bms_alarms")
        if alarm_record is None:
            alarm_record = self._latest_auxiliary(
                device.id, ("bms_alarms",)).get("bms_alarms")
        if (bms_record is not None or alarm_record is not None) and \
                "bms_alarm_raw" not in channels:
            version_record = self._latest_auxiliary(
                device.id, ("bms_version",)).get("bms_version")
            raw_version = None
            if version_record is not None:
                raw_version = version_record.get("raw_words")
                if raw_version is None:
                    raw_version = version_record.get("value")
            battery_temp = (channels.get("battery1_temperature") or {}).get("value")
            protection_words = {}
            alarm_words = {}
            protection_bits = []
            alarm_bits = []
            source_times = []
            alarm_u32_words = None
            if bms_record is not None:
                payload = bms_record.get("value") or {}
                fields = payload.get("fields") if isinstance(payload, dict) else {}
                for field_name, word_index in (("bms_protection_0", 0),
                                               ("bms_protection_1", 1)):
                    field = (fields or {}).get(field_name)
                    if not isinstance(field, dict):
                        continue
                    raw = field.get("raw_words", field.get("value"))
                    if raw is None:
                        continue
                    raw_list = list(raw) if isinstance(raw, (list, tuple)) else [raw]
                    protection_words[field_name] = raw_list
                    for word_position, word in enumerate(raw_list):
                        if isinstance(word, int):
                            for bit in range(16):
                                if word & (1 << bit):
                                    protection_bits.append({
                                        "field": field_name,
                                        "word_index": word_index + word_position,
                                        "bit": bit,
                                        "meaning_status": "unresolved"})
                source_times.append(bms_record["observed_at"])
            if alarm_record is not None:
                payload = alarm_record.get("value") or {}
                field = None
                if isinstance(payload, dict) and isinstance(payload.get("fields"), dict):
                    field = payload["fields"].get("bms_alarms")
                raw = None
                if isinstance(field, dict):
                    raw = field.get("raw_words", field.get("value"))
                if raw is None:
                    raw = alarm_record.get("raw_words")
                if raw is None and isinstance(payload, int):
                    raw = [(payload >> 16) & 0xFFFF, payload & 0xFFFF]
                if isinstance(raw, (list, tuple)) and raw:
                    raw_list = list(raw)
                    alarm_words["bms_alarms"] = raw_list
                    alarm_u32_words = raw_list
                    words_int = 0
                    for word in raw_list:
                        if not isinstance(word, int):
                            continue
                        words_int = (words_int << 16) | (word & 0xFFFF)
                    total_bits = 16 * len(raw_list)
                    for global_bit in range(total_bits):
                        if words_int & (1 << global_bit):
                            alarm_bits.append({
                                "word_index": global_bit // 16,
                                "bit": global_bit % 16,
                                "u32_bit": global_bit,
                                "meaning_status": "unresolved"})
                source_times.append(alarm_record["observed_at"])
            interpretation = interpret_bms_low_temperature_indication(
                alarm_u32_words, bms_version_raw=raw_version,
                battery_temperature_c=battery_temp)
            if interpretation["flag_set"]:
                for entry in alarm_bits:
                    if entry.get("u32_bit") == 28:
                        entry.update({
                            "interpretation_status": (
                                "firmware_specific_low_temperature_charging_"
                                "indication"),
                            "meaning": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
                            "operator_message": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
                            "firmware": interpretation["firmware"].get("firmware"),
                            "thresholds": interpretation.get("thresholds"),
                            "safety": interpretation["safety"],
                        })
            if protection_words or alarm_words:
                channels["bms_alarm_raw"] = {
                    "value": {
                        "protection_words": protection_words,
                        "alarm_words": alarm_words,
                        "protection_bits": protection_bits,
                        "alarm_bits": alarm_bits,
                        "bit_meanings_status": "unresolved",
                        "low_temperature_charging": interpretation,
                        "bms_firmware": interpretation["firmware"],
                        "bms_version_raw": interpretation["bms_version_raw"],
                        "operator_message": BMS_LOW_TEMPERATURE_OPERATOR_MESSAGE,
                        "active_operator_message": (
                            interpretation["active_operator_message"]),
                        "sources_complete": bool(protection_words and alarm_words),
                        "source_observations": {
                            "protection": (bms_record["observed_at"]
                                           if bms_record else None),
                            "alarms": (alarm_record["observed_at"]
                                       if alarm_record else None),
                        },
                    },
                    "unit": "flags", "observed_at": min(source_times),
                    "quality": "valid", "source": "production_diagnostic_evidence",
                    "raw_address": max(
                        [record["raw_address"] for record in (bms_record, alarm_record)
                         if record is not None]),
                }
        blocks = snapshot.get("blocks") or []
        essential = [block for block in blocks if block.get("name") in ("ac", "pv", "battery")]
        cycle_complete = bool(essential) and all(
            block.get("outcome") == "success" for block in essential)
        metadata = {
            "production_database_read_only": True,
            "cycle_complete": cycle_complete,
            "cycle_communication_outcome": cycle.get("communication_outcome"),
            "block_outcomes": {block.get("name"): block.get("outcome") for block in blocks},
            "device_model": getattr(device, "model", ""),
            "device_firmware": getattr(device, "firmware", ""),
            "catalogue": getattr(device, "catalogue", ""),
            "auxiliary_observation": auxiliary,
            "pcc_measurement_source_mode": auxiliary.get(
                "pcc_measurement_source_mode", {}).get("value"),
        }
        capabilities = {
            "catalogue": getattr(device, "catalogue", ""),
            "ac_capability": snapshot.get("ac_capability"),
            "device_model": getattr(device, "model", ""),
            "device_firmware": getattr(device, "firmware", ""),
        }
        frame = build_frame(
            device_id=device.id, device_name=device.name, source=self.name,
            channels=channels, cycle_id=cycle.get("cycle_id"),
            cycle_started_at=cycle.get("started_at"),
            cycle_completed_at=cycle.get("completed_at"),
            reference_time=stamp, generated_at=stamp,
            metadata=metadata, capabilities=capabilities,
            validation_options=validation_options or {})
        return attach_firmware_semantics(frame, device)


class SyntheticMeasurementAdapter(MeasurementSourceAdapter):
    """Explicit synthetic/recorded channel adapter for offline architecture tests."""
    name = "synthetic_recorded"

    def __init__(self, records: Mapping[str, Mapping[str, Any]],
                 *, metadata: Mapping[str, Any] | None = None,
                 capabilities: Mapping[str, Any] | None = None):
        self.records = {key: dict(value) for key, value in records.items()}
        self.metadata = dict(metadata or {})
        self.capabilities = dict(capabilities or {})

    def frame_for_device(self, device, *, now: str | None = None,
                         extras: Mapping[str, Mapping[str, Any]] | None = None,
                         validation_options: Mapping[str, Any] | None = None) -> MeasurementFrame:
        channels = {key: dict(value) for key, value in self.records.items()}
        if extras:
            channels.update({key: dict(value) for key, value in extras.items()})
        stamp = now or iso_now()
        record = self.records.get("__frame__", {})
        return build_frame(
            device_id=device.id, device_name=device.name,
            source=record.get("source", self.name), channels=channels,
            cycle_id=record.get("cycle_id"),
            cycle_started_at=record.get("cycle_started_at"),
            cycle_completed_at=record.get("cycle_completed_at"),
            reference_time=record.get("reference_time", stamp),
            generated_at=stamp, metadata={**self.metadata, **record.get("metadata", {})},
            capabilities={**self.capabilities, **record.get("capabilities", {})},
            validation_options=validation_options or {})


class EmonioRecordedAdapter(MeasurementSourceAdapter):
    """Prepared adapter boundary for future independent Emonio P3 recordings.

    Accepts recorded measurement dictionaries (not a live Emonio dependency):
    timestamp, sampling_interval_s, ct_configuration, phase_mapping,
    sign_conventions, measurement_location, synchronization_uncertainty_s,
    data_quality, and normalized measurements. No Emonio repository is modified.
    """
    name = "emonio_recorded"

    def __init__(self, records):
        self.records = list(records or [])

    def frame_for_device(self, device, *, now: str | None = None,
                         extras: Mapping[str, Mapping[str, Any]] | None = None,
                         validation_options: Mapping[str, Any] | None = None) -> MeasurementFrame:
        stamp = now or iso_now()
        reference = parse_timestamp(stamp)
        eligible = []
        for record in self.records:
            observed = parse_timestamp(record.get("timestamp") or record.get("observed_at"))
            if observed is None:
                continue
            if reference is None or observed <= reference:
                eligible.append((observed, record))
        eligible.sort(key=lambda pair: pair[0])
        if not eligible:
            return build_frame(
                device_id=device.id, device_name=device.name, source=self.name,
                channels={}, reference_time=stamp, generated_at=stamp,
                metadata={"source": "emonio_recorded", "insufficient_records": True},
                capabilities={}, validation_options=validation_options or {})
        observed, selected = eligible[-1]
        channels = {}
        for name, value in (selected.get("measurements") or {}).items():
            if isinstance(value, dict):
                record = dict(value)
            else:
                record = {"value": value}
            record.setdefault("observed_at", observed.isoformat())
            record.setdefault("quality", selected.get("data_quality", "valid"))
            record.setdefault("source", "emonio_recorded")
            channels[name] = record
        if extras:
            for key, record in extras.items():
                channels.setdefault(key, dict(record))
        metadata = {
            "source": "emonio_recorded",
            "sampling_interval_s": selected.get("sampling_interval_s"),
            "ct_configuration": selected.get("ct_configuration"),
            "phase_mapping": selected.get("phase_mapping"),
            "sign_conventions": selected.get("sign_conventions"),
            "measurement_location": selected.get("measurement_location"),
            "synchronization_uncertainty_s": selected.get(
                "synchronization_uncertainty_s"),
            "data_quality": selected.get("data_quality"),
            "record_timestamp": observed.isoformat(),
            "synchronization_note": (
                "synchronization uncertainty is preserved; Emonio samples are "
                "not assumed simultaneous with SOFAR acquisition"),
        }
        return build_frame(
            device_id=device.id, device_name=device.name, source=self.name,
            channels=channels, reference_time=stamp, generated_at=stamp,
            metadata=metadata, capabilities={"independent_measurement_source": True},
            validation_options=validation_options or {},
            sign_conversion=False)
