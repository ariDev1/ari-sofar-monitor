"""Read-only interpretation of stored AC capability-mask words.

The mask is evidence returned by the inverter, not a browser-side inference.
Bit 0 represents the mask's own base address; the highest stored word holds the
highest 16-address group (V1.22 sheet 11 ordering).
"""
from ari_sofar.auxiliary import (mask_self_bits_set, mask_supports)
from datetime import datetime, timezone

AC_MASK_ADDRESS = 0x0480
INTERNAL_MASK_ADDRESS = 0x06C0
DC_BUS_ADDRESS = 0x06CC
AC_MASK_WORDS = 4
AC_MASK_SPAN = 64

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


def ac_capability(block, definitions):
    """Return mask availability and per-definition support for one stored block."""
    if not block or block.get("raw_words") is None:
        return {"available": False, "reason": "no_raw_ac_block"}
    base = block["start_address"]
    raw = block["raw_words"]
    if base > AC_MASK_ADDRESS or base + len(raw) < AC_MASK_ADDRESS + AC_MASK_WORDS:
        return {"available": False, "reason": "mask_words_not_in_block",
                "block_start": base, "block_count": len(raw)}
    offset = AC_MASK_ADDRESS - base
    words = tuple(raw[offset:offset + AC_MASK_WORDS])
    registers = []
    for definition in definitions:
        if AC_MASK_ADDRESS <= definition.address < AC_MASK_ADDRESS + AC_MASK_SPAN:
            word_offset = definition.address - base
            registers.append({
                "measurement_id": definition.id,
                "address": definition.address,
                "supported": mask_supports(words, AC_MASK_ADDRESS,
                                           definition.address),
                # The original word from the same response, so an "unsupported"
                # declaration can be read next to what the device actually sent.
                "raw_word": (raw[word_offset]
                             if 0 <= word_offset < len(raw) else None),
                "semantic_status": definition.semantic_status,
            })
    return {
        "available": True,
        "mask_address": AC_MASK_ADDRESS,
        "raw_words": list(words),
        "mask_value": f"0x{mask_value(words):016X}",
        "block_id": block.get("block_id"),
        "response_received_at": block.get("response_received_at"),
        "catalogue_id": block.get("catalogue_id"),
        "catalogue_version": block.get("catalogue_version"),
        "registers": registers,
    }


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
