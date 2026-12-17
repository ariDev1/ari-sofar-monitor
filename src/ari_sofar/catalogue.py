"""Versioned TOML register catalogue."""
from dataclasses import dataclass
import math
from pathlib import Path
import tomllib

SUPPORTED_TYPES = {"U16": 1, "I16": 1, "U32": 2, "I32": 2}
SUPPORTED_WORD_ORDERS = {"high_first", "low_first"}
SUPPORTED_BYTE_ORDERS = {"big"}


@dataclass(frozen=True)
class RegisterDefinition:
    id: str
    address: int
    function_code: int
    count: int
    data_type: str
    byte_order: str
    word_order: str
    scale: float
    unit: str
    location: str
    description: str
    documentation_source: str
    accessibility: str
    semantic_status: str
    sign_status: str


@dataclass(frozen=True)
class Catalogue:
    id: str
    version: str
    definitions: tuple[RegisterDefinition, ...]
    compatible_models: tuple[str, ...] = ("*",)
    compatible_firmware: tuple[str, ...] = ("*",)

    def at(self, address: int) -> RegisterDefinition | None:
        return next((d for d in self.definitions if d.address <= address < d.address + d.count), None)

    def compatibility(self, model: str, firmware: str) -> tuple[bool, str]:
        model_ok = "*" in self.compatible_models or model in self.compatible_models
        firmware_ok = "*" in self.compatible_firmware or firmware in self.compatible_firmware
        wildcard = "*" in self.compatible_models or "*" in self.compatible_firmware
        return model_ok and firmware_ok, (
            ("compatible_unverified_wildcard" if wildcard else "compatible_explicit_match")
            if model_ok and firmware_ok else
            f"incompatible model/firmware ({model!r}, {firmware!r}); catalogue "
            f"allows models {self.compatible_models} and firmware {self.compatible_firmware}")


def load_catalogue(path: str | Path) -> Catalogue:
    path = Path(path)
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    def rows_from(document, current_path: Path, seen: tuple[str, ...]):
        base = document.get("extends")
        own = document.get("register", [])
        if not base:
            if "register" not in document:
                raise ValueError("Catalogue requires a register array")
            return list(own)
        # A new identity/version can add definitions without editing or copying
        # immutable historical definitions. No arbitrary path traversal/includes.
        if (not isinstance(base, str) or not base.endswith(".toml") or
                not base.removesuffix(".toml").replace("_", "").isalnum() or
                base == current_path.name or base in seen or len(seen) > 8):
            raise ValueError("Invalid catalogue base")
        parent = current_path.parent / base
        with parent.open("rb") as stream:
            inherited = tomllib.load(stream)
        return rows_from(inherited, parent, seen + (base,)) + list(own)

    rows = rows_from(data, path, (path.name,))
    definitions = tuple(RegisterDefinition(**row) for row in rows)
    ids = [d.id for d in definitions]
    if len(set(ids)) != len(ids):
        raise ValueError("Catalogue measurement identifiers must be unique")
    occupied: set[int] = set()
    for definition in definitions:
        if definition.function_code != 3:
            raise ValueError("Only Modbus function code 03 definitions are permitted")
        if definition.data_type not in SUPPORTED_TYPES:
            raise ValueError(f"{definition.id}: unsupported data type {definition.data_type!r}")
        if not isinstance(definition.address, int) or not 0 <= definition.address <= 0xFFFF:
            raise ValueError(f"{definition.id}: register address must be in 0..65535")
        if definition.count != SUPPORTED_TYPES[definition.data_type]:
            raise ValueError(f"{definition.id}: {definition.data_type} requires "
                             f"{SUPPORTED_TYPES[definition.data_type]} register(s)")
        if definition.address + definition.count > 0x10000:
            raise ValueError(f"{definition.id}: register range exceeds 0xFFFF")
        if not math.isfinite(definition.scale) or definition.scale <= 0:
            raise ValueError(f"{definition.id}: scale must be finite and strictly positive")
        if definition.word_order not in SUPPORTED_WORD_ORDERS:
            raise ValueError(f"{definition.id}: unsupported word order {definition.word_order!r}")
        if definition.byte_order not in SUPPORTED_BYTE_ORDERS:
            raise ValueError(f"{definition.id}: unsupported byte order {definition.byte_order!r}")
        if definition.sign_status.strip().lower() in {"invert", "inverted", "negate", "negative",
                                                        "sign_inverted", "reverse"}:
            raise ValueError(f"{definition.id}: sign inversion is not a catalogue operation")
        addresses = set(range(definition.address, definition.address + definition.count))
        if occupied & addresses:
            raise ValueError(f"{definition.id}: overlapping register definition")
        occupied.update(addresses)
    metadata = data.get("compatibility", {})
    return Catalogue(data["catalogue_id"], data["version"], definitions,
                     tuple(metadata.get("models", ["*"])),
                     tuple(metadata.get("firmware", ["*"])))
