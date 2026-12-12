"""Read-only interpretation of stored AC capability-mask words.

The mask is evidence returned by the inverter, not a browser-side inference.
Bit 0 represents the mask's own base address; the highest stored word holds the
highest 16-address group (V1.22 sheet 11 ordering).
"""
from ari_sofar.auxiliary import mask_supports

AC_MASK_ADDRESS = 0x0480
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
