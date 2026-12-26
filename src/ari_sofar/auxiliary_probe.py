"""Bounded FC03-only auxiliary investigation in the authoritative channel.

Never called by an HTTP request or a browser. Each response is committed before
decoding. Optional addresses require a successful capability-mask response.
"""
from .acquisition_control import AcquisitionPaused
from datetime import datetime, timezone
from dataclasses import replace
import time
import uuid

from .acquisition import _serialized_channel, acquire_cycle
from .auxiliary import decode_auxiliary, mask_self_bits_set, mask_supports
from .measurements import BlockResult
from .transport.errors import (TransportModbusExceptionError,
                               classify_transport_exception,
                               transport_error_detail)

_COMMUNICATION_CATEGORIES = frozenset({
    "connection_error", "connection_lost", "timeout", "device_unavailable",
    "gateway_unavailable", "network_timeout", "gateway_timeout", "gateway_busy",
    "protocol_error", "invalid_response"})


def read_failure_outcome(exc):
    """Preserve Modbus exceptions and transport/config rejections distinctly."""
    category = classify_transport_exception(exc)
    if isinstance(exc, TransportModbusExceptionError) or category == "modbus_exception":
        return "modbus_exception", category
    if category in _COMMUNICATION_CATEGORIES:
        return "communication_error", category
    return "transport_error", category

AUX_DECODER = "ari-sofar-aux/0.4.0"
# Explicit reviewed allowlist; never infer a physical read list from a TOML file.
REVIEWED = ("config_basic_mask", "unbalanced_support", "parallel_control",
            "config_battery_mask", "pcc_measurement_source_mode",
            "internal_measurement_mask", "dc_bus_voltage",
            "remote_control_mask", "energy_storage_mode", "energy_statistics_mask",
            "battery_charge_daily", "battery_discharge_daily",
            "grid_purchase_daily", "grid_feed_in_daily",
            "general_capability_mask", "modbus_protocol_version",
            "system_info_capability_mask", "inverter_serial_14",
            "hardware_version", "communication_chip_firmware",
            "dsp_master_firmware", "dsp_slave_firmware", "inverter_rated_power",
            "export_limitation_mode", "export_power_limit",
            "power_control_flags", "active_export_limit", "active_import_limit",
            "reactive_power_setpoint", "power_factor_setpoint",
            "battery_depth_of_discharge", "battery_end_of_discharge",
            "bms_system_mask", "bms_manufacturer", "bms_version",
            "bms_cell_type", "bms_pack_layout", "bms_alarms",
            "battery_block_mask", "battery_cycle_count",
            "battery_totals_mask", "battery_power_total_raw",
            "battery_capacity_total", "battery_soh_total",
            "battery_string_count", "bms_pack_mask", "bms_served_pack",
            "bms_pack_remaining_ah", "bms_pack_full_ah", "bms_pack_cycles",
            "battery_charging_voltage", "battery_undervoltage_protection",
            "battery_minimum_discharge_voltage", "battery_max_charge_current",
            "battery_max_discharge_current", "battery_configured_capacity_ah",
            "battery_rated_voltage", "battery_config_cell_type",
            "battery_eps_buffer", "battery_charge_total_lifetime",
            "battery_discharge_total_lifetime", "bms_online_groups",
            "ct_ratio")
# BMS and battery-metadata items are requested only after their own mask answered.
BATTERY_READS = ("battery_block_mask", "battery_cycle_count",
                 "battery_totals_mask", "battery_power_total_raw",
                 "battery_capacity_total", "battery_soh_total",
                 "battery_string_count", "battery_charging_voltage",
                 "battery_undervoltage_protection",
                 "battery_minimum_discharge_voltage",
                 "battery_max_charge_current", "battery_max_discharge_current",
                 "battery_configured_capacity_ah", "battery_rated_voltage",
                 "battery_config_cell_type", "battery_eps_buffer",
                 "battery_charge_total_lifetime",
                 "battery_discharge_total_lifetime", "bms_online_groups")
BMS_READS = ("bms_system_mask", "bms_manufacturer", "bms_version",
             "bms_cell_type", "bms_pack_layout", "bms_alarms") + BATTERY_READS
# Pack block: read-only, tied to the pack the tower currently serves (no selector write).
PACK_READS = ("bms_pack_mask", "bms_served_pack", "bms_pack_remaining_ah",
              "bms_pack_full_ah", "bms_pack_cycles")
# The served-pack identifier is read before and after the pack values, so two
# blocks with the same parameter id make a pack change visible. 0x9022 is a
# reviewed read-only exception: the acquired BMS mask declares its bit clear.
MASK_FOR = {
    "bms_manufacturer": "bms_system_mask",
    "bms_version": "bms_system_mask",
    "bms_cell_type": "bms_system_mask",
    "bms_pack_layout": "bms_system_mask",
    "bms_alarms": "bms_system_mask",
    "battery_cycle_count": "battery_block_mask",
    "battery_power_total_raw": "battery_totals_mask",
    "battery_capacity_total": "battery_totals_mask",
    "battery_soh_total": "battery_totals_mask",
    "battery_string_count": "battery_totals_mask",
    "bms_served_pack": "bms_pack_mask",
    "bms_pack_remaining_ah": "bms_pack_mask",
    "bms_pack_full_ah": "bms_pack_mask",
    "bms_pack_cycles": "bms_pack_mask",
    "battery_charging_voltage": "config_battery_mask",
    "battery_undervoltage_protection": "config_battery_mask",
    "battery_minimum_discharge_voltage": "config_battery_mask",
    "battery_max_charge_current": "config_battery_mask",
    "battery_max_discharge_current": "config_battery_mask",
    "battery_configured_capacity_ah": "config_battery_mask",
    "battery_rated_voltage": "config_battery_mask",
    "battery_config_cell_type": "config_battery_mask",
    "battery_eps_buffer": "config_battery_mask",
    "battery_charge_total_lifetime": "energy_statistics_mask",
    "battery_discharge_total_lifetime": "energy_statistics_mask",
    "ct_ratio": "config_battery_mask",
    "export_limitation_mode": "config_basic_mask",
    "export_power_limit": "config_basic_mask",
    "battery_depth_of_discharge": "config_battery_mask",
    "battery_end_of_discharge": "config_battery_mask",
    "power_control_flags": "remote_control_mask",
    "active_export_limit": "remote_control_mask",
    "active_import_limit": "remote_control_mask",
    "reactive_power_setpoint": "remote_control_mask",
    "power_factor_setpoint": "remote_control_mask",
    "modbus_protocol_version": "general_capability_mask",
    "inverter_serial_14": "system_info_capability_mask",
    "hardware_version": "system_info_capability_mask",
    "communication_chip_firmware": "system_info_capability_mask",
    "dsp_master_firmware": "system_info_capability_mask",
    "dsp_slave_firmware": "system_info_capability_mask",
    "inverter_rated_power": "internal_measurement_mask",
    "pcc_measurement_source_mode": "config_battery_mask",
    "dc_bus_voltage": "internal_measurement_mask",
    "parallel_control": "config_basic_mask",
    "unbalanced_support": "config_basic_mask",
    "energy_storage_mode": "remote_control_mask",
    "battery_charge_daily": "energy_statistics_mask",
    "battery_discharge_daily": "energy_statistics_mask",
    "grid_purchase_daily": "energy_statistics_mask",
    "grid_feed_in_daily": "energy_statistics_mask",
}


def usable_mask_words(raw, base: int) -> bool:
    """A mask is usable only as four U16 words with its own self-bits set."""
    try:
        if isinstance(raw, bool) or not isinstance(raw, (list, tuple)):
            return False
        if len(raw) != 4 or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in raw):
            return False
        return bool(mask_self_bits_set(tuple(raw), base))
    except (TypeError, ValueError):
        return False


def auxiliary_read(device, transport, definition, store, snapshot_id):
    """Exactly one documented holding-register read, never a selector/write."""
    requested = datetime.now(timezone.utc)
    with _serialized_channel(device):
        requested = datetime.now(timezone.utc)
        start = time.monotonic()
        try:
            words = tuple(transport.read_holding_registers(definition.address,
                                                           definition.count))
        except AcquisitionPaused:
            raise
        except Exception as exc:
            outcome, category = read_failure_outcome(exc)
            block = BlockResult(definition.id, definition.address, definition.count,
                                requested, datetime.now(timezone.utc),
                                (time.monotonic() - start) * 1000, None,
                                outcome, transport_error_detail(exc),
                                error_category=category)
        else:
            at = datetime.now(timezone.utc)
            latency = (time.monotonic() - start) * 1000
            provider = getattr(transport, "snapshot_provenance", None)
            if callable(provider):
                try:
                    prov = provider(definition.address, definition.count)
                except Exception:
                    prov = None
                if isinstance(prov, dict):
                    from .acquisition import _parse_snapshot_time
                    original_req = _parse_snapshot_time(
                        prov.get("request_started_at"))
                    original_resp = _parse_snapshot_time(
                        prov.get("response_received_at"))
                    original_latency = prov.get("latency_ms")
                    if original_req is not None:
                        requested = original_req
                    if original_resp is not None:
                        at = original_resp
                    if isinstance(original_latency, (int, float)) and \
                            not isinstance(original_latency, bool):
                        latency = original_latency
            block = BlockResult(definition.id, definition.address, definition.count,
                                requested, at, latency,
                                words, "success" if len(words) == definition.count
                                else "malformed_response",
                                None if len(words) == definition.count else
                                f"Expected {definition.count} words, received {len(words)}")
    bid = store.add_auxiliary_block(snapshot_id, definition.id, block)
    if block.outcome != "success":
        return block
    try:
        decoded = decode_auxiliary(definition, block.raw)
        store.add_auxiliary_value(bid, decoded["value"], definition.unit,
                                  decoded["interpretation"], decoded["status"],
                                  definition.source, AUX_DECODER)
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        store.db.execute("UPDATE auxiliary_blocks SET decode_outcome='error',decode_error=? "
                         "WHERE block_id=?", (message, bid))
        store.db.commit()
        return replace(block, decoding_outcome="error", decoding_error=message)
    return block


def bounded_investigation(device, transport, electrical_catalogue, auxiliary_catalogue,
                          store, *, ids=REVIEWED, min_slack=0.25, report=None,
                          ignore_mask_for=()):
    """One auxiliary read after each complete electrical cycle, with reserved slack.

    Run with a ServiceOwnership lease held for the device. Never retry a failed
    mask by guessing supported addresses; record a skipped item instead.
    """
    definitions = {d.id: d for d in auxiliary_catalogue.definitions}
    if any(name not in REVIEWED or name not in definitions for name in ids):
        raise ValueError("Auxiliary address is not on the reviewed FC03 allowlist")
    if device.poll_interval <= min_slack:
        raise ValueError("Electrical interval too short for auxiliary budget")
    sid = str(uuid.uuid4())
    store.begin_auxiliary(sid, device.id, "bounded_research",
                          datetime.now(timezone.utc).isoformat(),
                          auxiliary_catalogue.id, auxiliary_catalogue.version,
                          AUX_DECODER)
    masks = {}
    observations = []
    try:
        deadline = time.monotonic()
        for name in ids:
            definition = definitions[name]
            started = time.monotonic()
            cycle_id, blocks, overrun = acquire_cycle(device, transport,
                                                        electrical_catalogue, store)
            if report:
                report({"cycle_id": cycle_id, "overrun": overrun,
                        "electrical_requests": len(blocks), "device_id": device.id})
            gate = None if name in ignore_mask_for else MASK_FOR.get(name)
            if gate:
                evidence = masks.get(gate)
                mask_base = definitions[gate].address
                if evidence is None:
                    outcome = "mask_unavailable"
                elif evidence.outcome != "success" or evidence.raw is None:
                    outcome = "mask_unavailable"
                elif not usable_mask_words(evidence.raw, mask_base):
                    outcome = "capability_unknown"
                else:
                    try:
                        outcome = None if all(
                            mask_supports(evidence.raw, mask_base,
                                          definition.address + offset)
                            for offset in range(definition.count)
                        ) else "unsupported_by_mask"
                    except (TypeError, ValueError):
                        outcome = "capability_unknown"
                if outcome:
                    at = datetime.now(timezone.utc)
                    store.add_auxiliary_block(sid, name, BlockResult(
                        name, definition.address, definition.count, at, None, None,
                        None, outcome, f"Not requested: {outcome}"))
                    observations.append((name, outcome))
                    deadline += device.poll_interval
                    time.sleep(max(0, deadline - time.monotonic()))
                    continue
            # Budget is measured from the start of the electrical cycle, not
            # from browser traffic; skip work rather than delaying the next cycle.
            if time.monotonic() - started >= device.poll_interval - min_slack:
                at = datetime.now(timezone.utc)
                store.add_auxiliary_block(sid, name, BlockResult(
                    name, definition.address, definition.count, at, None, None,
                    None, "deferred_for_electrical_priority",
                    "Not requested: insufficient cycle slack"))
                observations.append((name, "deferred_for_electrical_priority"))
            else:
                result = auxiliary_read(device, transport, definition, store, sid)
                observations.append((name, result.outcome))
                if name.endswith("_mask"):
                    masks[name] = result
            deadline += device.poll_interval
            time.sleep(max(0, deadline - time.monotonic()))
    finally:
        store.finish_auxiliary(sid, datetime.now(timezone.utc).isoformat())
    return sid, observations
