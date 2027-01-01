"""Read-only interpretation of stored AC capability-mask words.

The mask is evidence returned by the inverter, not a browser-side inference.
Bit 0 represents the mask's own base address; the highest stored word holds the
highest 16-address group (V1.22 sheet 11 ordering).
"""
from ari_sofar.auxiliary import (mask_self_bits_set, mask_supports)
from datetime import datetime, timezone
import json

AC_MASK_ADDRESS = 0x0480
LOAD_MASK_ADDRESS = 0x0500
INTERNAL_MASK_ADDRESS = 0x06C0
DC_BUS_ADDRESS = 0x06CC
AC_MASK_WORDS = 4
AC_MASK_SPAN = 64
LOAD_MASK_SPAN = 64
DIAGNOSTIC_PHASE_ACTIVE_POWER_NAMES = frozenset({
    "inverter_active_power_l1", "inverter_active_power_l2",
    "inverter_active_power_l3",
})


def _valid_mask_words(words) -> bool:
    return (isinstance(words, (list, tuple)) and len(words) == AC_MASK_WORDS
            and all(isinstance(word, int) and not isinstance(word, bool)
                    and 0 <= word <= 0xFFFF for word in words))


def ac_mask_applicable(item) -> bool:
    """True when a measurement's register address lies in the AC mask span."""
    address = item.get("raw_address")
    return (isinstance(address, int) and not isinstance(address, bool)
            and AC_MASK_ADDRESS <= address < AC_MASK_ADDRESS + AC_MASK_SPAN)


def annotate_ac_measurement_from_raw(item, raw_words, *, name=None):
    """Annotate one AC item from its own raw AC block words.

    Used by on-demand Viewer reconstruction from retained raw blocks (no
    database row is required).  Same mask span/bit rule and diagnostic
    presentation rule as :func:`annotate_ac_measurements`.
    """
    name = name or item.get("name")
    address = item.get("raw_address")
    item["capability_status"] = "unknown"
    item.pop("diagnostic_display", None)
    item.pop("diagnostic_reason", None)
    if not (isinstance(address, int) and not isinstance(address, bool) and
            AC_MASK_ADDRESS <= address < AC_MASK_ADDRESS + AC_MASK_SPAN):
        return item
    if not isinstance(raw_words, (list, tuple)) or \
            len(raw_words) < AC_MASK_WORDS:
        return item
    mask_words = list(raw_words[:AC_MASK_WORDS])
    if not _valid_mask_words(mask_words):
        return item
    try:
        supported = mask_supports(tuple(mask_words), AC_MASK_ADDRESS, address)
    except (TypeError, ValueError):
        return item
    item["capability_status"] = "supported" if supported else "unsupported"
    if not supported and name in DIAGNOSTIC_PHASE_ACTIVE_POWER_NAMES:
        item["diagnostic_display"] = True
        item["diagnostic_reason"] = (
            "mask_unsupported_phase_active_power; diagnostic arithmetic only, "
            "not independently validated")
    return item


def annotate_ac_measurements(db, items):
    """One authoritative capability/diagnostic annotation for stored rows.

    The mask always comes from the measurement's own recorded response block,
    never from the latest cycle, another cycle or another device. Missing,
    malformed or out-of-range mask words yield capability_status ``unknown``;
    valid mask words yield ``supported`` or ``unsupported`` by the existing
    address/bit rule. Only mask-unsupported phase active power retains its
    documented diagnostic-display flag. Items are annotated in place and
    returned for convenience.
    """
    applicable = [item for item in items if ac_mask_applicable(item)]
    if not applicable:
        return items
    block_ids = sorted({item.get("block_id") for item in applicable
                        if item.get("block_id") is not None})
    blocks = {}
    if block_ids:
        placeholders = ",".join("?" for _ in block_ids)
        for row in db.execute(
                f"""SELECT block_id,start_address,raw_words_json FROM blocks
                    WHERE block_id IN ({placeholders})""", block_ids):
            blocks[row[0]] = {"start_address": row[1], "raw_words": row[2]}
    for item in applicable:
        name = item.get("name")
        item["capability_status"] = "unknown"
        item.pop("diagnostic_display", None)
        item.pop("diagnostic_reason", None)
        block = blocks.get(item.get("block_id"))
        if not block or block["raw_words"] is None:
            continue
        try:
            words = json.loads(block["raw_words"]) if isinstance(
                block["raw_words"], str) else block["raw_words"]
        except (TypeError, ValueError):
            continue
        if not isinstance(words, list):
            continue
        offset = AC_MASK_ADDRESS - block["start_address"]
        if offset < 0 or offset + AC_MASK_WORDS > len(words):
            continue
        mask_words = words[offset:offset + AC_MASK_WORDS]
        if not _valid_mask_words(mask_words):
            continue
        try:
            supported = mask_supports(tuple(mask_words), AC_MASK_ADDRESS,
                                      item.get("raw_address"))
        except (TypeError, ValueError):
            continue
        item["capability_status"] = "supported" if supported else "unsupported"
        if not supported and name in DIAGNOSTIC_PHASE_ACTIVE_POWER_NAMES:
            # Diagnostic presentation is limited to phase active power. The
            # original mask bit remains unsupported; no reactive-power register
            # is promoted by this path.
            item["diagnostic_display"] = True
            item["diagnostic_reason"] = (
                "mask_unsupported_phase_active_power; "
                "diagnostic arithmetic only, not independently validated")
    return items

def load_mask_applicable(item) -> bool:
    """True when a measurement address lies in the 0x0500 LOAD mask span."""
    address = item.get("raw_address")
    return (isinstance(address, int) and not isinstance(address, bool)
            and LOAD_MASK_ADDRESS <= address < LOAD_MASK_ADDRESS + LOAD_MASK_SPAN)


def annotate_load_measurements(db, items):
    """Capability-annotate LOAD rows using their own cycle's load_mask block."""
    applicable = [item for item in items if load_mask_applicable(item)]
    if not applicable:
        return items
    cycles = sorted({item.get("cycle_id") for item in applicable
                     if item.get("cycle_id") is not None})
    devices = sorted({item.get("device_id") for item in applicable
                      if item.get("device_id") is not None})
    masks = {}
    if cycles and devices:
        cycle_ph = ",".join("?" for _ in cycles)
        device_ph = ",".join("?" for _ in devices)
        for row in db.execute(
                f"""SELECT cycle_id,device_id,block_id,raw_words_json,response_received_at
                    FROM blocks INDEXED BY blocks_cycle
                    WHERE name='load_mask' AND outcome='success'
                    AND cycle_id IN ({cycle_ph}) AND device_id IN ({device_ph})
                    ORDER BY block_id""", (*cycles, *devices)):
            if row[3] is None:
                continue
            try:
                words = json.loads(row[3])
            except (TypeError, ValueError):
                continue
            masks[(row[0], row[1])] = (row[2], words, row[4])
    for item in applicable:
        item["capability_status"] = "unknown"
        mask = masks.get((item.get("cycle_id"), item.get("device_id")))
        if mask is None:
            continue
        _block_id, words, _observed = mask
        if not _valid_mask_words(words):
            continue
        try:
            usable = mask_self_bits_set(tuple(words), LOAD_MASK_ADDRESS)
            supported = usable and mask_supports(
                tuple(words), LOAD_MASK_ADDRESS, item.get("raw_address"))
        except (TypeError, ValueError):
            continue
        item["capability_status"] = (
            ("supported" if supported else "unsupported") if usable else "unknown")
    return items


STATE_INTERPRETATIONS = {
    2: "grid-connected (documented for the applicable G3 register map)",
}

STATUS_LABELS = {
    "acquired_latest_cycle": "Acquired in latest electrical cycle",
    "fresh_previous_observation": "Fresh previous observation",
    "last_successful_observation": "Last successful observation",
    "stale_observation": "Stale observation",
    "never_acquired": "Never acquired",
    "unsupported": "Unsupported by capability mask",
    "capability_unknown": "Capability unknown",
    "communication_failure": "Communication failure",
}


def mask_value(words) -> int:
    return sum(word << (16 * (3 - index)) for index, word in enumerate(words))


def _span_capability(block, definitions, *, mask_address, mask_span,
                     block_name, require_self_bits=False):
    """Shared mask availability/per-definition support for one stored block."""
    if not block or block.get("raw_words") is None:
        return {"available": False, "reason": f"no_raw_{block_name}_block"}
    base = block["start_address"]
    raw = block["raw_words"]
    if base > mask_address or base + len(raw) < mask_address + AC_MASK_WORDS:
        return {"available": False, "reason": "mask_words_not_in_block",
                "block_start": base, "block_count": len(raw)}
    offset = mask_address - base
    mask_words = raw[offset:offset + AC_MASK_WORDS]
    if not _valid_mask_words(mask_words):
        return {"available": False, "reason": "invalid_mask_words",
                "mask_address": mask_address,
                "raw_words": list(mask_words),
                "block_id": block.get("block_id"),
                "response_received_at": block.get("response_received_at"),
                "catalogue_id": block.get("catalogue_id"),
                "catalogue_version": block.get("catalogue_version")}
    words = tuple(mask_words)
    if require_self_bits and not mask_self_bits_set(words, mask_address):
        return {"available": False, "reason": "mask_self_bits_clear",
                "mask_address": mask_address,
                "raw_words": list(words),
                "block_id": block.get("block_id"),
                "response_received_at": block.get("response_received_at"),
                "catalogue_id": block.get("catalogue_id"),
                "catalogue_version": block.get("catalogue_version")}
    registers = []
    for definition in definitions:
        if mask_address <= definition.address < mask_address + mask_span:
            word_offset = definition.address - base
            registers.append({
                "measurement_id": definition.id,
                "address": definition.address,
                "supported": mask_supports(words, mask_address,
                                           definition.address),
                # The original word from the same response, so an "unsupported"
                # declaration can be read next to what the device actually sent.
                "raw_word": (raw[word_offset]
                             if 0 <= word_offset < len(raw) else None),
                "semantic_status": getattr(definition, "semantic_status",
                                           "provisional"),
            })
    return {
        "available": True,
        "mask_address": mask_address,
        "raw_words": list(words),
        "mask_value": f"0x{mask_value(words):016X}",
        "block_id": block.get("block_id"),
        "response_received_at": block.get("response_received_at"),
        "catalogue_id": block.get("catalogue_id"),
        "catalogue_version": block.get("catalogue_version"),
        "registers": registers,
    }


def ac_capability(block, definitions):
    """Return mask availability and per-definition support for one stored block."""
    return _span_capability(block, definitions,
                            mask_address=AC_MASK_ADDRESS,
                            mask_span=AC_MASK_SPAN, block_name="ac")


def load_capability(block, definitions):
    """Return LOAD/EPS mask availability and support for one stored block."""
    return _span_capability(block, definitions,
                            mask_address=LOAD_MASK_ADDRESS,
                            mask_span=LOAD_MASK_SPAN, block_name="load",
                            require_self_bits=True)


def _measurement_summary(measurement):
    if measurement is None:
        return None
    return {
        "measurement_id": measurement["measurement_id"],
        "cycle_id": measurement.get("cycle_id"),
        "value": measurement["value"], "unit": measurement["unit"],
        "raw_words": measurement["raw_words"],
        "request_started_at": measurement["request_started_at"],
        "response_received_at": measurement["response_received_at"],
        "catalogue_id": measurement["catalogue_id"],
        "catalogue_version": measurement["catalogue_version"],
        "decoder_version": measurement["decoder_version"],
        "semantic_status": measurement["semantic_status"],
        "validation_status": measurement["validation_status"],
    }


def _age_seconds(measurement, now):
    if not measurement or not measurement.get("response_received_at"):
        return None
    observed = datetime.fromisoformat(measurement["response_received_at"])
    return max(0.0, (now - observed).total_seconds())


def _block_summary(block):
    if not block:
        return None
    return {
        "block_id": block.get("block_id"),
        "outcome": block.get("outcome"),
        "error": block.get("error"),
        "request_started_at": block.get("request_started_at"),
        "response_received_at": block.get("response_received_at"),
    }


def _newer_failure(block, latest):
    if not block or block.get("outcome") == "success":
        return False
    block_at = block.get("request_started_at") or block.get("response_received_at")
    if not block_at:
        return True
    if not latest or not latest.get("response_received_at"):
        return True
    return block_at > latest["response_received_at"]


def _internal_observation(name, snapshot, latest, block, capability_status,
                          target_interval_s, now):
    cycle_measurement = next((m for m in snapshot.get("measurements", [])
                              if m["name"] == name), None)
    selected = cycle_measurement or latest
    latest_cycle_id = (snapshot.get("cycle") or {}).get("cycle_id")
    in_latest_cycle = (cycle_measurement is not None and
                       cycle_measurement.get("cycle_id") == latest_cycle_id)
    age = _age_seconds(selected, now)
    fresh_after = (max(2.0 * target_interval_s, 5.0)
                   if target_interval_s else None)
    stale_after = (max(6.0 * target_interval_s, 30.0)
                   if target_interval_s else None)
    block_failure = _newer_failure(block, latest)
    if block_failure:
        status = "communication_failure"
    elif selected is None:
        status = ("unsupported" if capability_status == "mask_declared_unsupported"
                  else "capability_unknown"
                  if capability_status == "capability_unknown"
                  else "never_acquired")
    elif in_latest_cycle:
        status = "acquired_latest_cycle"
    elif age is None:
        status = "last_successful_observation"
    elif fresh_after is not None and age <= fresh_after:
        status = "fresh_previous_observation"
    elif stale_after is not None and age <= stale_after:
        status = "last_successful_observation"
    else:
        status = "stale_observation"
    freshness = ("fresh" if status in ("acquired_latest_cycle",
                                        "fresh_previous_observation") else
                 "recent" if status == "last_successful_observation" else
                 "stale" if status == "stale_observation" else "none")
    summary = _measurement_summary(selected)
    interpretation = None
    if name == "inverter_operating_state" and selected is not None:
        interpretation = STATE_INTERPRETATIONS.get(
            int(selected["value"]), "No documented interpretation for this code")
    note = {
        "acquired_latest_cycle": "Measurement belongs to the latest completed electrical cycle.",
        "fresh_previous_observation": "Latest successful observation is older than the latest electrical cycle but still fresh for this target interval.",
        "last_successful_observation": "Latest successful observation is outside the fresh window; it is shown as last known evidence, not as a new acquisition.",
        "stale_observation": "Latest successful observation is stale; no same-cycle or fresh value is implied.",
        "never_acquired": "No successful observation has been stored.",
        "unsupported": "The stored capability mask declares this measurement unsupported.",
        "capability_unknown": "The capability mask is unavailable or invalid, so support cannot be established.",
        "communication_failure": "The latest request failed; the displayed value, if any, is an older successful observation.",
    }[status]
    if status in ("acquired_latest_cycle", "fresh_previous_observation",
                  "last_successful_observation", "stale_observation",
                  "communication_failure") and \
            capability_status == "mask_declared_unsupported":
        note += " Capability mask also declares this address unsupported; the observed word is preserved."
    return {
        "status": status,
        "status_label": STATUS_LABELS[status],
        "measurement": summary,
        "latest_cycle_measurement": _measurement_summary(cycle_measurement),
        "last_successful_observation": _measurement_summary(latest),
        "in_latest_cycle": in_latest_cycle,
        "observed_at": selected["response_received_at"] if selected else None,
        "age_seconds": age,
        "freshness": freshness,
        "target_interval_s": target_interval_s,
        "fresh_after_s": fresh_after,
        "stale_after_s": stale_after,
        "latest_block": _block_summary(block),
        "interpretation": interpretation,
        "note": note,
    }


def internal_status(snapshot, mask_block, *, latest_state=None, latest_bus=None,
                    state_block=None, bus_block=None, now=None,
                    bus_target_interval_s=5.0,
                    state_target_interval_s=1.0):
    """Independent latest-successful internal evidence plus capability state."""
    now = now or datetime.now(timezone.utc)
    mask_words = mask_block.get("raw_words") if mask_block else None
    mask_status = "not_acquired"
    supported = None
    if mask_words is not None:
        words = tuple(mask_words[:4])
        if len(words) == 4:
            try:
                if not mask_self_bits_set(words, INTERNAL_MASK_ADDRESS):
                    mask_status = "capability_unknown"
                else:
                    supported = mask_supports(words, INTERNAL_MASK_ADDRESS,
                                              DC_BUS_ADDRESS)
                    mask_status = ("supported" if supported else
                                   "mask_declared_unsupported")
            except ValueError:
                mask_status = "capability_unknown"
        else:
            mask_status = "capability_unknown"
    state = _internal_observation("inverter_operating_state", snapshot,
                                  latest_state, state_block, "not_applicable",
                                  state_target_interval_s, now)
    bus = _internal_observation("dc_bus_voltage", snapshot, latest_bus,
                                bus_block, mask_status,
                                bus_target_interval_s, now)
    bus.update({
        "capability": mask_status,
        "capability_supported": supported,
        "mask_words": mask_words,
        "mask_observed_at": (mask_block.get("response_received_at")
                             if mask_block else None),
        "mask_block_id": (mask_block.get("block_id") if mask_block else None),
    })
    return {
        "state": state,
        "dc_bus": bus,
        "generated_at": now.isoformat(),
        "note": ("Internal evidence is presented independently of the latest "
                 "electrical cycle. Historical values retain their exact "
                 "observation timestamps and are never relabelled as newly "
                 "acquired."),
    }
