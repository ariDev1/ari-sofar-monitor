"""Offline-only, versioned auxiliary definitions and evidence interpretations.

Loading definitions and decoding stored words NEVER starts a physical request.
Physical reads require a separate, reviewed allowlist and worker integration.
"""
from dataclasses import dataclass
from decimal import Decimal
import math
from pathlib import Path
import struct
import tomllib

from .decoder import decode_words

WIDTHS = {"U16": 1, "I16": 1, "U32": 2, "I32": 2, "F32": 2,
          "ASCII": None, "MASK64": 4, "BCD16": 1, "VERSION4": 4}
WORD_ORDERS = {"high_first", "low_first"}


@dataclass(frozen=True)
class AuxiliaryDefinition:
    id: str
    category: str
    address: int
    count: int
    data_type: str
    scale: float
    unit: str
    access: str
    source: str
    applicability: str
    enum: dict[int, str]
    sentinels: dict[int, str]
    word_order: str = "high_first"


@dataclass(frozen=True)
class AuxiliaryCatalogue:
    id: str
    version: str
    definitions: tuple[AuxiliaryDefinition, ...]


def load_auxiliary(path: str | Path) -> AuxiliaryCatalogue:
    path = Path(path)
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    def rows_from(document, seen):
        base = document.get("extends")
        if not base:
            return document["register"]
        if (not isinstance(base, str) or not base.endswith(".toml") or
                not base.removesuffix(".toml").replace("_", "").isalnum() or
                base in seen or len(seen) > 8):
            raise ValueError("Invalid auxiliary catalogue base")
        with (path.parent / base).open("rb") as stream:
            inherited = tomllib.load(stream)
        if inherited["catalogue_id"] != data["catalogue_id"]:
            raise ValueError("Incompatible auxiliary catalogue base")
        return rows_from(inherited, seen | {base}) + document["register"]
    rows = rows_from(data, {path.name})
    definitions = []
    addresses = set()
    ids = set()
    for row in rows:
        definition = AuxiliaryDefinition(
            id=row["id"], category=row["category"], address=row["address"],
            count=row["count"], data_type=row["data_type"], scale=row["scale"],
            unit=row["unit"], access=row["access"], source=row["source"],
            applicability=row["applicability"],
            enum={int(k): v for k, v in row.get("enum", {}).items()},
            sentinels={int(k): v for k, v in row.get("sentinels", {}).items()},
            word_order=row.get("word_order", "high_first"))
        if (definition.data_type not in WIDTHS or
                definition.count != (WIDTHS[definition.data_type] or definition.count) or
                definition.count < 1 or definition.count > 16 or
                not 0 <= definition.address <= 65536 - definition.count or
                not math.isfinite(definition.scale) or
                definition.scale <= 0 or definition.access not in ("R", "RW") or
                definition.word_order not in WORD_ORDERS or
                not definition.source or not definition.applicability):
            raise ValueError(f"{definition.id}: unsafe/unsupported auxiliary definition")
        # A definition's read permission does not authorize an actual request.
        if row.get("function_code") != 3:
            raise ValueError(f"{definition.id}: function code 03 only")
        occupied = set(range(definition.address, definition.address + definition.count))
        if definition.id in ids or addresses & occupied:
            raise ValueError(f"{definition.id}: duplicate/overlapping auxiliary definition")
        ids.add(definition.id)
        addresses.update(occupied)
        definitions.append(definition)
    return AuxiliaryCatalogue(data["catalogue_id"], data["version"], tuple(definitions))


def _scaled_value(raw, scale):
    """Scale a decoded number, rejecting a non-finite scale or result."""
    if not math.isfinite(scale):
        raise ValueError("Non-finite scaling factor")
    value = (raw if scale == 1 else
             float(Decimal(str(raw)) * Decimal(str(scale))))
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite scaled value")
    return value


def decode_auxiliary(definition: AuxiliaryDefinition, words: tuple[int, ...] | list[int]):
    """Keep unknown enumerations numeric; a sentinel is not a measured zero."""
    if len(words) != definition.count or any(
            not isinstance(word, int) or not 0 <= word <= 65535 for word in words):
        raise ValueError("Missing or invalid original words")
    if definition.data_type == "ASCII":
        raw = bytes(byte for word in words for byte in (word >> 8, word & 255))
        # Only trailing NUL padding is stripped; embedded or short non-printable
        # content still fails so no plausible string is fabricated.
        trimmed = raw.rstrip(b"\x00")
        if not trimmed or any(byte < 32 or byte > 126 for byte in trimmed):
            raise ValueError("Non-printable ASCII: raw words retained, version unresolved")
        return {"value": trimmed.decode("ascii"), "interpretation": None,
                "status": "documented_unverified"}
    if definition.data_type == "VERSION4":
        # Stage character is the low byte of first word; its high byte is a
        # documented prefix and remains in the raw block, not silently merged.
        raw = bytes([words[0] & 255] +
                    [byte for word in words[1:]
                     for byte in (word >> 8, word & 255)])
        if any(byte < 32 or byte > 126 for byte in raw):
            raise ValueError("Non-printable firmware bytes; raw evidence retained")
        return {"value": raw.decode("ascii"), "interpretation": None,
                "status": "documented_unverified"}
    if definition.data_type == "BCD16":
        nibbles = [(words[0] >> shift) & 15 for shift in (12, 8, 4, 0)]
        if any(digit > 9 for digit in nibbles):
            raise ValueError("Invalid BCD version; raw evidence retained")
        return {"value": f"{nibbles[0]}{nibbles[1]}.{nibbles[2]}{nibbles[3]}",
                "interpretation": None, "status": "documented_unverified"}
    if definition.data_type == "F32":
        # CHINT DTSU666 and compatible meters: IEEE-754 single precision,
        # high word (ABCD) first. Non-finite values keep their raw words.
        raw_number = struct.unpack(">f", struct.pack(">HH", words[0], words[1]))[0]
        if not math.isfinite(raw_number):
            raise ValueError("Non-finite float; raw words retained")
        value = _scaled_value(raw_number, definition.scale)
        return {"value": value, "interpretation": None,
                "status": "documented_unverified"}
    if definition.data_type == "MASK64":
        # The low address is the highest word; bit N represents address base+N.
        value = f"0x{sum(word << (16 * (3 - index)) for index, word in enumerate(words)):016X}"
    else:
        raw_number = decode_words(words, definition.data_type, 1,
                                  definition.word_order)
        value = _scaled_value(raw_number, definition.scale)
    if definition.data_type == "MASK64":
        raw_number = value
    if raw_number in definition.sentinels:
        return {"value": value, "interpretation": definition.sentinels[raw_number],
                "status": "documented_sentinel"}
    if definition.enum:
        return {"value": value, "interpretation": definition.enum.get(raw_number),
                "status": ("documented_unverified" if raw_number in definition.enum
                           else "unknown_enumeration")}
    return {"value": value, "interpretation": None, "status": "documented_unverified"}


def mask_supports(words: tuple[int, int, int, int], mask_address: int,
                  target_address: int) -> bool:
    """Protocol v1.22 sheet 11: high word first, bit 0 = base+0."""
    if len(words) != 4 or any(not isinstance(w, int) or not 0 <= w <= 65535
                              for w in words):
        raise ValueError("Invalid capability mask")
    offset = target_address - mask_address
    if not 0 <= offset < 64:
        raise ValueError("Target outside mask range")
    return bool((sum(w << (16 * (3 - i)) for i, w in enumerate(words)) >> offset) & 1)


def mask_self_bits_set(words: tuple[int, int, int, int], mask_address: int) -> bool:
    """A mask is usable only when its own four self-bits (base+0..base+3) are set.

    Individual bits describe other addresses; without the self-bits the mask is
    treated as unavailable rather than as "nothing supported".
    """
    return all(mask_supports(words, mask_address, mask_address + index)
               for index in range(4))


def power_control_bits(word: int):
    """Only bits documented in both inspected protocol revisions."""
    if not isinstance(word, int) or not 0 <= word <= 65535:
        raise ValueError("Invalid power-control word")
    return {"active_enabled": bool(word & 1), "reactive_enabled": bool(word & 2),
            "reactive_mode": "PF" if word & 4 else "reactive_power",
            "uninterpreted_bits": word & ~7}


def compare_auxiliary(left, right):
    """Compare only same stable parameter, compatible definition and units."""
    if left is None or right is None:
        return "not_acquired"
    if left["status"] != "success" or right["status"] != "success":
        return "unavailable"
    if (left["parameter_id"], left["unit"], left["definition_key"]) != (
            right["parameter_id"], right["unit"], right["definition_key"]):
        return "not_comparable"
    if left["semantic_status"] != "validated" or right["semantic_status"] != "validated":
        return "semantics_unverified"
    return "identical" if left["value"] == right["value"] else "different"


def counter_increment(start, end, *, modulus=None):
    """Never infer rollover without explicit evidence; preserve endpoint IDs."""
    if start is None or end is None:
        return {"state": "not_acquired", "difference": None}
    if (start["definition_key"], start["unit"], start["parameter_id"]) != (
            end["definition_key"], end["unit"], end["parameter_id"]):
        return {"state": "not_comparable", "difference": None}
    if end["timestamp"] <= start["timestamp"]:
        return {"state": "invalid_interval", "difference": None}
    difference = end["value"] - start["value"]
    if difference < 0:
        return {"state": "reset_or_rollover_unresolved", "difference": difference,
                "possible_rollover": (difference + modulus if modulus is not None else None)}
    return {"state": "observed_increment", "difference": difference,
            "duration_seconds": (end["timestamp"] - start["timestamp"]).total_seconds()}
