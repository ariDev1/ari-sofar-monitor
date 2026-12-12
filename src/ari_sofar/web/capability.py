"""Read-only interpretation of stored AC capability-mask words.

The mask is evidence returned by the inverter, not a browser-side inference.
Bit 0 represents the mask's own base address; the highest stored word holds the
highest 16-address group (V1.22 sheet 11 ordering).
"""
from ari_sofar.auxiliary import (mask_self_bits_set, mask_supports)

AC_MASK_ADDRESS = 0x0480
INTERNAL_MASK_ADDRESS = 0x06C0
DC_BUS_ADDRESS = 0x06CC
AC_MASK_WORDS = 4
AC_MASK_SPAN = 64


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


def internal_status(snapshot, mask_block):
    """Latest-cycle state/bus evidence plus last-known internal mask status."""
    by_name = {m["name"]: m for m in snapshot.get("measurements", [])}
    state = _measurement_summary(by_name.get("inverter_operating_state"))
    bus = _measurement_summary(by_name.get("dc_bus_voltage"))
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
    if bus is not None:
        bus_status = "acquired"
    elif mask_status == "mask_declared_unsupported":
        bus_status = "mask_declared_unsupported"
    elif mask_status == "capability_unknown":
        bus_status = "capability_unknown"
    elif mask_status == "supported":
        bus_status = "eligible_not_observed"
    else:
        bus_status = "not_acquired"
    return {
        "state": {"status": "acquired" if state else "not_observed",
                  "measurement": state},
        "dc_bus": {"status": bus_status, "measurement": bus,
                   "capability": mask_status,
                   "capability_supported": supported,
                   "mask_words": mask_words,
                   "mask_observed_at": (mask_block.get("response_received_at")
                                        if mask_block else None),
                   "mask_block_id": (mask_block.get("block_id")
                                     if mask_block else None),
                   "note": ("documented candidate; physical semantics "
                            "provisional; not live when only historical "
                            "evidence exists")},
    }
