"""On-demand Viewer reconstruction from retained Omarchy raw AC/PV blocks.

The acquisition owner stores no duplicate decoded rows for these channels.  It
retains only its bounded raw block observations; this module decodes requested
fields and runs the existing authoritative derivation functions on the Viewer
workstation with exact block timestamps, provenance, capability-mask status
and explicit missing-data semantics.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .calculations import CALCULATION_VERSION
from .capability import annotate_ac_measurement_from_raw
from .decoder import DECODER_VERSION, decode_words
from .derived import (
    derived, is_calculated_channel, operating_state_for_reference,
)
from .local_acquisition.recorder import BLOCK_FIELDS

# Fields present in the acquired 62-word AC block but intentionally not part of
# the acquisition owner's decoded history ring / summary channel set.  Tuple
# layout matches recorder.BLOCK_FIELDS: name, offset, type, scale, unit,
# semantic_status, sign_status.  Addresses are 0x0480 + offset.
MISSING_AC_FIELDS: tuple[tuple[str, int, str, float, str, str, str], ...] = (
    ("ac_voltage_l1", 13, "U16", 0.1, "V", "provisional", "not_applicable"),
    ("inverter_current_l1", 14, "U16", 0.01, "A", "provisional", "not_applicable"),
    ("inverter_reactive_power_l1", 16, "I16", 10.0, "var", "provisional",
     "unvalidated_preserved"),
    ("inverter_power_factor_l1_candidate", 17, "I16", 0.001, "1",
     "candidate", "unverified"),
    ("pcc_current_l1", 18, "U16", 0.01, "A", "provisional", "not_applicable"),
    ("pcc_reactive_power_l1", 20, "I16", 10.0, "var", "provisional",
     "unvalidated_preserved"),
    ("pcc_power_factor_l1", 21, "I16", 0.001, "1", "provisional",
     "unvalidated_preserved"),
    ("ac_voltage_l2", 24, "U16", 0.1, "V", "provisional", "not_applicable"),
    ("inverter_current_l2", 25, "U16", 0.01, "A", "provisional", "not_applicable"),
    ("inverter_reactive_power_l2", 27, "I16", 10.0, "var", "provisional",
     "unvalidated_preserved"),
    ("inverter_power_factor_l2_candidate", 28, "I16", 0.001, "1",
     "candidate", "unverified"),
    ("pcc_current_l2", 29, "U16", 0.01, "A", "provisional", "not_applicable"),
    ("pcc_reactive_power_l2", 31, "I16", 10.0, "var", "provisional",
     "unvalidated_preserved"),
    ("pcc_power_factor_l2", 32, "I16", 0.001, "1", "provisional",
     "unvalidated_preserved"),
    ("ac_voltage_l3", 35, "U16", 0.1, "V", "provisional", "not_applicable"),
    ("inverter_current_l3", 36, "U16", 0.01, "A", "provisional", "not_applicable"),
    ("inverter_reactive_power_l3", 38, "I16", 10.0, "var", "provisional",
     "unvalidated_preserved"),
    ("inverter_power_factor_l3_candidate", 39, "I16", 0.001, "1",
     "candidate", "unverified"),
    ("pcc_current_l3", 40, "U16", 0.01, "A", "provisional", "not_applicable"),
    ("pcc_reactive_power_l3", 42, "I16", 10.0, "var", "provisional",
     "unvalidated_preserved"),
    ("pcc_power_factor_l3", 43, "I16", 0.001, "1", "provisional",
     "unvalidated_preserved"),
    ("power_factor_total_reported", 61, "I16", 0.001, "1", "provisional",
     "unvalidated_preserved"),
)
_AC_BLOCK_DIRECT_CHANNELS = frozenset(
    row[0] for row in BLOCK_FIELDS["ac"]["fields"])
_PV_BLOCK_DIRECT_CHANNELS = frozenset(
    row[0] for row in BLOCK_FIELDS["pv"]["fields"])
DIRECT_RECONSTRUCTABLE_CHANNELS = frozenset(
    row[0] for row in MISSING_AC_FIELDS
) | _AC_BLOCK_DIRECT_CHANNELS | _PV_BLOCK_DIRECT_CHANNELS
CALCULATED_RECONSTRUCTABLE_CHANNELS = frozenset(
    [*(f"inverter_apparent_power_{p}" for p in ("l1", "l2", "l3")),
     *(f"inverter_calculated_pf_{p}" for p in ("l1", "l2", "l3")),
     *(f"inverter_non_active_power_{p}" for p in ("l1", "l2", "l3")),
     *(f"inverter_estimated_reactive_power_{p}" for p in ("l1", "l2", "l3")),
     *(f"pcc_voltage_estimated_{p}" for p in ("l1", "l2", "l3")),
     *(f"pcc_apparent_power_{p}" for p in ("l1", "l2", "l3")),
     *(f"pcc_calculated_pf_{p}" for p in ("l1", "l2", "l3")),
     *(f"pcc_non_active_power_{p}" for p in ("l1", "l2", "l3")),
     *(f"pcc_estimated_reactive_power_{p}" for p in ("l1", "l2", "l3")),
     "pv_interface_combined_power"])


def is_reconstructable_channel(name: str | None) -> bool:
    if not isinstance(name, str) or not name:
        return False
    return (name in DIRECT_RECONSTRUCTABLE_CHANNELS or
            (is_calculated_channel(name) and
             name in CALCULATED_RECONSTRUCTABLE_CHANNELS))


def channel_source_block(channel: str) -> str:
    if (channel == "pv_interface_combined_power" or
            channel in _PV_BLOCK_DIRECT_CHANNELS):
        return "pv"
    return "ac"


def source_fields_for_channel(channel: str) -> tuple[str, ...]:
    """Minimum reviewed raw fields needed for one reconstruction request."""
    if channel in DIRECT_RECONSTRUCTABLE_CHANNELS:
        return (channel,)
    if channel == "pv_interface_combined_power":
        return ("pv1_power", "pv2_power")
    phase = channel.rsplit("_", 1)[-1]
    if not phase.startswith("l") or phase not in ("l1", "l2", "l3"):
        raise ValueError(f"unsupported reconstruction channel: {channel}")
    if channel.startswith("inverter_apparent_power_"):
        return (f"ac_voltage_{phase}", f"inverter_current_{phase}")
    if channel.startswith("inverter_"):
        return (f"ac_voltage_{phase}", f"inverter_current_{phase}",
                f"inverter_active_power_{phase}",
                f"inverter_reactive_power_{phase}")
    if channel.startswith("pcc_"):
        return (f"ac_voltage_{phase}", f"pcc_current_{phase}",
                f"pcc_active_power_{phase}")
    raise ValueError(f"unsupported reconstruction channel: {channel}")


def channel_needs_operating_state(channel: str) -> bool:
    # Direct PCC measurements decode from their own AC block; only calculated
    # PCC estimates use the operating-state topology timeline.
    return bool(is_calculated_channel(channel) and
                channel.startswith("pcc_"))


def _block_fields(block_name: str) -> dict[str, tuple[str, int, str, float, str, str, str]]:
    definition = BLOCK_FIELDS[block_name]
    fields = {row[0]: row for row in definition["fields"]}
    if block_name == "ac":
        for row in MISSING_AC_FIELDS:
            fields.setdefault(row[0], row)
    return fields


_FIELD_MAPS = {name: _block_fields(name) for name in ("ac", "pv", "state")}
_BLOCK_BASE = {name: int(BLOCK_FIELDS[name]["address"])
               for name in ("ac", "pv", "state")}
_BLOCK_COUNTS = {name: int(BLOCK_FIELDS[name]["count"])
                 for name in ("ac", "pv", "state")}
_BLOCK_DECODER = {name: BLOCK_FIELDS[name]["decoder_version"]
                  for name in ("ac", "pv", "state")}
_BLOCK_CATALOGUE_LOCAL = {name: bool(BLOCK_FIELDS[name].get("catalogue_local"))
                          for name in ("ac", "pv", "state")}


def raw_observation_id(observation: Mapping[str, Any]) -> int:
    value = observation.get("raw_block_id")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    sequence = observation.get("sequence")
    if isinstance(sequence, int) and not isinstance(sequence, bool):
        return sequence
    return 0


def _observation_sort_key(observation: Mapping[str, Any]) -> tuple[str, int]:
    recorded = observation.get("recorded_at") or observation.get(
        "response_received_at") or ""
    return (str(recorded), raw_observation_id(observation))


def _observation_quality(observation: Mapping[str, Any]) -> tuple[str, bool, bool]:
    outcome = str(observation.get("outcome") or "unavailable")
    fresh = bool(observation.get("fresh"))
    raw_words = observation.get("raw_words")
    usable_raw = outcome == "success" and fresh and isinstance(raw_words, list)
    quality = "fresh_success" if usable_raw else (
        "stale" if outcome in ("success", "stale") else outcome)
    return quality, usable_raw, fresh and outcome == "success"


def _raw_field(observation: Mapping[str, Any], block_name: str,
               channel: str) -> dict[str, Any]:
    definition = _FIELD_MAPS[block_name][channel]
    name, offset, data_type, scale, unit, semantic, sign = definition
    raw_words = observation.get("raw_words")
    if not isinstance(raw_words, list):
        raw_words = []
    count = 2 if data_type in ("U32", "I32") else 1
    raw_address = _BLOCK_BASE[block_name] + offset
    field_words = raw_words[offset:offset + count] if len(raw_words) >= offset + count else []
    value = None
    raw_integer = None
    if len(field_words) == count:
        try:
            value = decode_words(field_words, data_type, float(scale), "high_first")
            raw_integer = decode_words(field_words, data_type, 1, "high_first")
        except (TypeError, ValueError):
            value = None
            raw_integer = None
    return {
        "name": name, "value": value, "unit": unit,
        "raw_address": raw_address, "offset": offset,
        "data_type": data_type, "scale": float(scale),
        "word_count": count, "raw_words": list(field_words),
        "raw_word": field_words[0] if count == 1 and field_words else None,
        "raw_integer": raw_integer,
        "semantic_status": semantic, "sign_status": sign,
        "decoder_version": _BLOCK_DECODER[block_name],
    }


def _decode_observation_field(observation: Mapping[str, Any], block_name: str,
                              channel: str, *, device_id: str,
                              catalogue_id: str | None,
                              catalogue_version: str | None) -> dict[str, Any]:
    quality, usable_raw, fresh = _observation_quality(observation)
    meta = _FIELD_MAPS[block_name][channel]
    _name, _offset, _dt, _scale, unit, semantic, sign = meta
    block_catalogue_id = observation.get("catalogue_id") or catalogue_id
    block_catalogue_version = observation.get(
        "catalogue_version") or catalogue_version
    block_id = raw_observation_id(observation)
    response_at = observation.get("response_received_at")
    recorded_at = (observation.get("recorded_at") or response_at or
                   observation.get("request_started_at"))
    error = observation.get("error")
    error_category = observation.get("error_category")
    value = None
    raw_fields: dict[str, Any] = {}
    if usable_raw:
        try:
            raw_fields = _raw_field(observation, block_name, channel)
            if raw_fields["value"] is None and len(raw_fields["raw_words"]) != raw_fields["word_count"]:
                raise ValueError(
                    f"{block_name} raw block is missing words for {channel}")
            value = raw_fields["value"]
        except (KeyError, TypeError, ValueError) as exc:
            quality = "decode_error"
            error_category = error_category or "decode_error"
            error = f"{type(exc).__name__}: {exc}"
            fresh = False
            raw_fields = {}
    elif observation.get("outcome") == "success" and observation.get("fresh"):
        quality = "raw_missing"
        error_category = error_category or "raw_missing"
        error = error or "raw block words are absent from the observation"
        fresh = False
    sample = {
        "device_id": device_id,
        "measurement_id": block_id,
        "sequence": observation.get("sequence"),
        "name": channel,
        "value": value,
        "unit": unit,
        "quality": quality,
        "outcome": str(observation.get("outcome") or "unavailable"),
        "fresh": bool(observation.get("fresh") and quality == "fresh_success"),
        "error_category": error_category,
        "error": error,
        "semantic_status": semantic,
        "sign_status": sign,
        "catalogue_id": block_catalogue_id,
        "catalogue_version": block_catalogue_version,
        "decoder_version": raw_fields.get(
            "decoder_version", _BLOCK_DECODER[block_name]),
        "source": "omarchy_raw_reconstruction",
        "block_name": block_name,
        "block_id": block_id,
        "raw_block_id": block_id,
        "observed_sequence": observation.get("observed_sequence"),
        "request_started_at": observation.get("request_started_at"),
        "response_received_at": response_at,
        "recorded_at": recorded_at,
        "resolution": "exact_raw_reconstructed",
        "aggregation": "raw_sample",
        "reconstruction_basis": "viewer_decode_of_owned_raw_block",
        "raw_block_word_count": (
            len(observation.get("raw_words") or [])
            if isinstance(observation.get("raw_words"), list) else None),
    }
    if raw_fields:
        sample.update({
            "raw_address": raw_fields["raw_address"],
            "raw_word": raw_fields["raw_word"],
            "raw_words": raw_fields["raw_words"],
            "raw_integer": raw_fields["raw_integer"],
        })
    elif _BLOCK_BASE[block_name] is not None:
        sample["raw_address"] = _BLOCK_BASE[block_name] + meta[1]
        sample["raw_words"] = []
    if block_name == "ac":
        annotate_ac_measurement_from_raw(sample, observation.get("raw_words")
                                         if isinstance(observation.get("raw_words"), list)
                                         else [], name=channel)
    else:
        sample["capability_status"] = "unknown"
    return sample


def _observation_measurements(observation: Mapping[str, Any], block_name: str,
                              fields: Sequence[str], *, device_id: str,
                              catalogue_id: str | None,
                              catalogue_version: str | None) -> list[dict[str, Any]]:
    quality, usable_raw, fresh = _observation_quality(observation)
    if not usable_raw:
        return []
    block_id = raw_observation_id(observation)
    response_at = (observation.get("response_received_at") or
                   observation.get("recorded_at"))
    catalogue = observation.get("catalogue_id") or catalogue_id
    version = observation.get("catalogue_version") or catalogue_version
    sequence = observation.get("sequence")
    items = []
    for channel in fields:
        try:
            raw = _raw_field(observation, block_name, channel)
        except (KeyError, TypeError, ValueError):
            continue
        if len(raw["raw_words"]) != raw["word_count"]:
            continue
        item = {
            "device_id": device_id,
            "measurement_id": block_id,
            "block_id": block_id,
            "cycle_id": sequence,
            "name": channel,
            "value": raw["value"],
            "unit": raw["unit"],
            "semantic_status": raw["semantic_status"],
            "sign_status": raw["sign_status"],
            "catalogue_id": catalogue,
            "catalogue_version": version,
            "decoder_version": raw["decoder_version"],
            "raw_address": raw["raw_address"],
            "raw_words": raw["raw_words"],
            "raw_integer": raw["raw_integer"],
            "response_received_at": response_at,
            "source": "omarchy_raw_reconstruction",
        }
        if block_name == "ac":
            annotate_ac_measurement_from_raw(
                item, observation.get("raw_words")
                if isinstance(observation.get("raw_words"), list) else [],
                name=channel)
        else:
            item["capability_status"] = "unknown"
        items.append(item)
    return items


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _state_timeline(state_observations: Sequence[Mapping[str, Any]], *,
                    device_id: str, catalogue_id: str | None,
                    catalogue_version: str | None) -> list[tuple[datetime, dict[str, Any]]]:
    timeline: list[tuple[datetime, dict[str, Any]]] = []
    for observation in sorted(state_observations, key=_observation_sort_key):
        quality, usable_raw, fresh = _observation_quality(observation)
        if not usable_raw:
            continue
        try:
            raw = _raw_field(observation, "state", "inverter_operating_state")
        except (KeyError, TypeError, ValueError):
            continue
        if raw["value"] is None:
            continue
        observed = _parse_time(observation.get("response_received_at") or
                               observation.get("recorded_at"))
        if observed is None:
            continue
        sequence = observation.get("sequence")
        block_id = raw_observation_id(observation)
        item = {
            "device_id": device_id,
            "measurement_id": block_id,
            "block_id": block_id,
            "cycle_id": sequence,
            "name": "inverter_operating_state",
            "value": raw["value"],
            "unit": "code",
            "semantic_status": raw["semantic_status"],
            "sign_status": raw["sign_status"],
            "catalogue_id": observation.get("catalogue_id") or catalogue_id,
            "catalogue_version": (observation.get("catalogue_version") or
                                  catalogue_version),
            "decoder_version": raw["decoder_version"],
            "raw_address": raw["raw_address"],
            "raw_words": raw["raw_words"],
            "raw_integer": raw["raw_integer"],
            "response_received_at": observation.get("response_received_at") or
                observation.get("recorded_at"),
            "source": "omarchy_raw_reconstruction",
            "capability_status": "unknown",
        }
        timeline.append((observed, item))
    timeline.sort(key=lambda pair: (pair[0], pair[1].get("measurement_id") or 0))
    return timeline


def _withheld_reason(channel: str, calculation: Mapping[str, Any] | None,
                     measurements: Sequence[Mapping[str, Any]]) -> str:
    if isinstance(calculation, Mapping) and calculation.get("withheld_reason"):
        return str(calculation.get("withheld_reason"))
    names = {item.get("name") for item in measurements}
    unsupported = sorted(item.get("name") for item in measurements
                         if item.get("capability_status") == "unsupported")
    if unsupported:
        return "unsupported_source_evidence:" + ",".join(unsupported)
    phase = channel.rsplit("_", 1)[-1]
    if channel == "pv_interface_combined_power":
        missing = [name for name in ("pv1_power", "pv2_power")
                   if name not in names]
    elif channel.startswith("pcc_") and channel == f"pcc_voltage_estimated_{phase}":
        missing = [f"ac_voltage_{phase}"]
    elif channel.startswith("pcc_"):
        missing = [name for name in (f"ac_voltage_{phase}",
                                     f"pcc_current_{phase}",
                                     f"pcc_active_power_{phase}")
                   if name not in names]
    elif channel.startswith("inverter_"):
        missing = [name for name in (f"ac_voltage_{phase}",
                                     f"inverter_current_{phase}")
                   if name not in names]
        if channel not in (f"inverter_apparent_power_{phase}",):
            if f"inverter_active_power_{phase}" not in names:
                missing.append(f"inverter_active_power_{phase}")
    else:
        missing = []
    return ("missing_or_unsupported_required_sources:" + ",".join(missing)
            if missing else "calculation_withheld_or_insufficient_sources")


def _calculated_sample(observation: Mapping[str, Any], channel: str,
                       calculation: Mapping[str, Any], *,
                       device_id: str, block_name: str,
                       catalogue_id: str | None,
                       catalogue_version: str | None) -> dict[str, Any]:
    block_id = raw_observation_id(observation)
    response_at = (observation.get("response_received_at") or
                   observation.get("recorded_at"))
    estimated = bool(calculation.get("estimated"))
    origin = calculation.get("origin") or (
        "calculated_estimate" if estimated else "calculated")
    calculated = bool(calculation.get("calculated", not estimated))
    block_catalogue_id = observation.get("catalogue_id") or catalogue_id
    block_catalogue_version = observation.get(
        "catalogue_version") or catalogue_version
    sample = {
        "device_id": device_id,
        "measurement_id": block_id,
        "series_id": channel,
        "name": channel,
        "sequence": observation.get("sequence"),
        "cycle_id": observation.get("sequence"),
        "block_id": block_id,
        "raw_block_id": block_id,
        "response_received_at": response_at,
        "recorded_at": observation.get("recorded_at") or response_at,
        "request_started_at": observation.get("request_started_at"),
        "observed_sequence": observation.get("observed_sequence"),
        "value": calculation.get("value"),
        "unit": calculation.get("unit"),
        "quality": "fresh_success",
        "outcome": "success",
        "fresh": True,
        "error_category": None,
        "error": None,
        "calculated": calculated,
        "series_calculated": True,
        "estimated": estimated,
        "origin": origin,
        "calculation_origin": origin,
        "estimate_status": calculation.get("estimate_status"),
        "calculation_version": (calculation.get("calculation_version") or
                                CALCULATION_VERSION),
        "derivation": dict(calculation),
        "sources": calculation.get("sources"),
        "semantic_status": calculation.get("semantic_status") or (
            "calculated" if calculated else "estimated"),
        "sign_status": calculation.get("sign_status", "not_applicable"),
        "catalogue_id": block_catalogue_id,
        "catalogue_version": block_catalogue_version,
        "block_catalogue_id": block_catalogue_id,
        "block_catalogue_version": block_catalogue_version,
        "catalogue_identity_basis": "omarchy_raw_block_observation",
        "block_name": block_name,
        "decoder_version": DECODER_VERSION,
        "source": "omarchy_raw_reconstruction",
        "resolution": "exact_raw_reconstructed",
        "aggregation": "calculated_exact_raw_sample",
        "reconstruction_basis": "viewer_derived_from_owned_raw_blocks",
    }
    return sample


def reconstruct_series(
        channel: str,
        observations: Sequence[Mapping[str, Any]],
        *,
        device_id: str,
        catalogue_id: str | None = None,
        catalogue_version: str | None = None,
        state_observations: Sequence[Mapping[str, Any]] = (),
        firmware: str | None = None,
        protocol_version: str | None = None,
        ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Reconstruct exact samples for one channel from raw block observations.

    Observations are expected in owner raw-block cursor order.  Returns
    ``(samples, metadata)`` where metadata preserves withheld/missing counts
    and provenance without inventing rows.
    """
    if not is_reconstructable_channel(channel):
        raise ValueError(f"channel is not reconstructable from raw blocks: {channel}")
    block_name = channel_source_block(channel)
    ordered = sorted((item for item in observations
                      if isinstance(item, Mapping) and
                      (item.get("block_name") in (None, block_name))),
                     key=_observation_sort_key)
    metadata: dict[str, Any] = {
        "channel": channel,
        "source_block": block_name,
        "reconstruction_policy": "omarchy_raw_block_demand_v1",
        "reconstruction_basis": "viewer_decode_and_derive",
        "additional_modbus_requests": False,
        "duplicate_decoded_history_on_owner": False,
        "firmware": firmware,
        "protocol_version": protocol_version,
        "observations": len(ordered),
        "withheld_samples": 0,
        "withheld_reasons": [],
        "failed_block_observations": 0,
        "missing_samples": 0,
    }
    if channel in DIRECT_RECONSTRUCTABLE_CHANNELS:
        samples = []
        for observation in ordered:
            quality, usable_raw, _fresh = _observation_quality(observation)
            if not usable_raw:
                metadata["failed_block_observations"] += 1
            sample = _decode_observation_field(
                observation, block_name, channel, device_id=device_id,
                catalogue_id=catalogue_id,
                catalogue_version=catalogue_version)
            if sample.get("value") is None:
                metadata["missing_samples"] += 1
            samples.append(sample)
        return samples, metadata

    fields = source_fields_for_channel(channel)
    timeline = (_state_timeline(state_observations, device_id=device_id,
                                catalogue_id=catalogue_id,
                                catalogue_version=catalogue_version)
                if channel_needs_operating_state(channel) else [])
    samples = []
    withheld: list[str] = []
    for observation in ordered:
        quality, usable_raw, _fresh = _observation_quality(observation)
        if not usable_raw:
            metadata["failed_block_observations"] += 1
            metadata["missing_samples"] += 1
            continue
        measurements = _observation_measurements(
            observation, block_name, fields, device_id=device_id,
            catalogue_id=catalogue_id, catalogue_version=catalogue_version)
        if not measurements:
            metadata["missing_samples"] += 1
            continue
        reference_time = (observation.get("response_received_at") or
                          observation.get("recorded_at"))
        if timeline:
            state = operating_state_for_reference(timeline, reference_time)
            if state is not None:
                measurements.append(state)
        calculation = derived(measurements,
                              reference_time=reference_time).get(channel)
        if (calculation is None or calculation.get("withheld") or
                calculation.get("value") is None):
            reason = _withheld_reason(channel, calculation, measurements)
            metadata["withheld_samples"] += 1
            metadata["missing_samples"] += 1
            if reason not in withheld:
                withheld.append(reason)
            continue
        samples.append(_calculated_sample(
            observation, channel, calculation, device_id=device_id,
            block_name=block_name, catalogue_id=catalogue_id,
            catalogue_version=catalogue_version))
    metadata["withheld_reasons"] = withheld
    return samples, metadata


def compact_reconstructed_calculated_sample(sample: Mapping[str, Any],
                                             device_id: str,
                                             channel: str) -> dict[str, Any]:
    """Compact calculated-series shape without embedded full derivation."""
    derivation = sample.get("derivation") or {}
    sources = derivation.get("sources") or sample.get("sources") or []
    qualification_summary = [{
        "measurement_id": source.get("measurement_id"),
        "name": source.get("name"),
        "capability_status": source.get("capability_status"),
        "semantic_status": source.get("semantic_status"),
        "validation_status": source.get("validation_status"),
        "qualified": bool(source.get("qualified")),
        "qualification": source.get("source_qualification"),
    } for source in sources if isinstance(source, Mapping)]
    return {
        "device_id": sample["device_id"],
        "measurement_id": sample["measurement_id"],
        "series_id": sample["series_id"],
        "cycle_id": sample.get("cycle_id"),
        "block_id": sample["block_id"],
        "response_received_at": sample["response_received_at"],
        "recorded_at": sample.get("recorded_at"),
        "request_started_at": sample.get("request_started_at"),
        "value": sample["value"],
        "unit": sample["unit"],
        "calculated": sample["calculated"],
        "series_calculated": True,
        "estimated": sample["estimated"],
        "origin": sample.get("origin"),
        "calculation_origin": sample.get("calculation_origin"),
        "estimate_status": sample.get("estimate_status"),
        "calculation_version": sample.get("calculation_version"),
        "quantity": derivation.get("quantity"),
        "formula": derivation.get("formula"),
        "assumption": derivation.get("assumption"),
        "location": derivation.get("location"),
        "source_location": derivation.get("source_location"),
        "calculation_eligibility": derivation.get("calculation_eligibility"),
        "source_qualified": bool(derivation.get("source_qualified")),
        "source_qualification_summary": qualification_summary,
        "qualified_sources": [
            item for item in (derivation.get("source_qualifications") or [])
            if item and (item.get("qualified") is True or item.get("qualification"))
        ],
        "topology_applicability": derivation.get("topology_applicability"),
        "available": sample["value"] is not None,
        "catalogue_id": sample.get("catalogue_id"),
        "catalogue_version": sample.get("catalogue_version"),
        "block_catalogue_id": sample.get("block_catalogue_id"),
        "block_catalogue_version": sample.get("block_catalogue_version"),
        "source": sample.get("source"),
        "block_name": sample.get("block_name"),
        "semantic_status": sample.get("semantic_status"),
        "sign_status": sample.get("sign_status"),
        "quality": sample.get("quality"),
        "outcome": sample.get("outcome"),
        "fresh": sample.get("fresh"),
        "resolution": sample.get("resolution"),
        "aggregation": sample.get("aggregation"),
        "reconstruction_basis": sample.get("reconstruction_basis"),
        "evidence_ref": {
            "kind": "omarchy_raw_block_observation",
            "device_id": device_id,
            "raw_block_id": sample.get("raw_block_id"),
            "block_name": sample.get("block_name"),
            "channel": channel,
            "derivation_available": True,
        },
        "detail_included": False,
        "response_contract": "calculated_series_compact_v1",
    }
