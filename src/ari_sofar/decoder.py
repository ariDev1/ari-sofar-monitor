"""Lossless unsigned-word and catalogue-driven measurement decoding."""
from .catalogue import Catalogue, RegisterDefinition
from .measurements import DecodedMeasurement

DECODER_VERSION = "ari-sofar-decoder/0.1.1"


def decode_words(raw: tuple[int, ...] | list[int], data_type: str,
                 scale: float = 1, word_order: str = "high_first") -> int | float:
    if not raw:
        raise ValueError("Missing register words cannot be decoded")
    words = tuple(raw)
    if any(not isinstance(word, int) or not 0 <= word <= 65535 for word in words):
        raise ValueError("Raw register values must be unsigned 16-bit integers")
    if word_order not in ("high_first", "low_first"):
        raise ValueError(f"Unsupported word order: {word_order}")
    if not isinstance(scale, (int, float)) or not __import__("math").isfinite(scale) or scale <= 0:
        raise ValueError("Scale must be finite and strictly positive")
    if data_type in ("U16", "I16"):
        if len(words) != 1:
            raise ValueError(f"{data_type} requires exactly one register")
        value = words[0]
        if data_type == "I16" and value >= 0x8000:
            value -= 0x10000
    elif data_type in ("U32", "I32"):
        if len(words) != 2:
            raise ValueError(f"{data_type} requires exactly two registers")
        high, low = words if word_order == "high_first" else words[::-1]
        value = (high << 16) | low
        if data_type == "I32" and value >= 0x80000000:
            value -= 0x100000000
    else:
        raise ValueError(f"Unsupported data type: {data_type}")
    scaled = value * scale
    return int(scaled) if scale == 1 else scaled


def decode_definition(definition: RegisterDefinition,
                      raw: tuple[int, ...] | list[int], *,
                      scale: float | None = None) -> DecodedMeasurement:
    if len(raw) != definition.count:
        raise ValueError(f"{definition.id} requires {definition.count} words, got {len(raw)}")
    effective_scale = definition.scale if scale is None else scale
    return DecodedMeasurement(
        definition.id, definition.address, tuple(raw),
        decode_words(raw, definition.data_type, effective_scale, definition.word_order),
        definition.unit, DECODER_VERSION, definition.semantic_status)


def decode_block(catalogue: Catalogue, start: int,
                 raw: tuple[int, ...] | list[int], *,
                 scale_overrides: dict[str, float] | None = None
                 ) -> tuple[DecodedMeasurement, ...]:
    overrides = scale_overrides or {}
    by_address = {d.address: d for d in catalogue.definitions}
    found = []
    for offset, word in enumerate(raw):
        definition = by_address.get(start + offset)
        if definition and definition.count == 1:
            found.append(decode_definition(
                definition, (word,), scale=overrides.get(definition.id)))
    # Multiword entries are decoded only when all their source words are present.
    for definition in catalogue.definitions:
        if definition.count > 1 and start <= definition.address and definition.address + definition.count <= start + len(raw):
            offset = definition.address - start
            found.append(decode_definition(
                definition, raw[offset:offset + definition.count],
                scale=overrides.get(definition.id)))
    return tuple(found)
