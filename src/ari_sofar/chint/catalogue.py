"""Versioned CHINT meter register catalogue.

The research catalogue under ``registers/`` is loaded as data. It is not an
inverter catalogue and not a request list. Word/byte order is fixed by the
documented IEEE-754 ABCD convention: high register word first, big-endian bytes.
"""
from dataclasses import dataclass, field
import math
from pathlib import Path
import tomllib

SUPPORTED_TYPES = {"F32": 2, "U16": 1, "I16": 1}

# Primary-side transformer correction authority, exactly once per definition.
# The catalogue stores only the fixed engineering-unit scale. These factor
# classes name the dynamic CT/PT correction that may be applied later, but only
# when both the ratio registers and their semantics are observed.
PRIMARY_FACTOR_KINDS = {
    "meter_voltage": "pt",
    "meter_current": "ct",
    "meter_power": "ct_pt",
    "meter_reactive": "ct_pt",
    "meter_energy": "ct_pt",
    "meter_pf": "none",
    "meter_frequency": "none",
    "meter_info": "none",
}

SEMANTIC_STATUS = {
    "meter_voltage": "provisional_research",
    "meter_current": "provisional_research",
    "meter_power": "provisional_research",
    "meter_reactive": "provisional_research",
    "meter_pf": "provisional_research",
    "meter_frequency": "provisional_research",
    "meter_energy": "provisional_research",
    "meter_info": "documented_configuration",
}

SIGN_STATUS = {
    "meter_voltage": "unsigned_documented",
    "meter_current": "unsigned_documented",
    "meter_power": "signed_direction_not_mapped_to_import_export",
    "meter_reactive": "signed_quadrant_not_mapped_to_import_export",
    "meter_pf": "inductive_positive_capacitive_negative",
    "meter_frequency": "unsigned",
    "meter_energy": "positive_negative_not_mapped_to_import_export",
    "meter_info": "not_applicable",
}


@dataclass(frozen=True)
class MeterRegister:
    id: str
    category: str
    address: int
    count: int
    data_type: str
    scale: float
    unit: str
    source: str
    applicability: str
    function_code: int = 3
    enum: dict = field(default_factory=dict)

    @property
    def primary_factor_kind(self) -> str:
        return PRIMARY_FACTOR_KINDS[self.category]

    @property
    def semantic_status(self) -> str:
        return SEMANTIC_STATUS[self.category]

    @property
    def sign_status(self) -> str:
        return SIGN_STATUS[self.category]

    def covers(self, address: int) -> bool:
        return self.address <= address < self.address + self.count


@dataclass(frozen=True)
class MeterCatalogue:
    id: str
    version: str
    definitions: tuple[MeterRegister, ...]

    def at(self, address: int) -> MeterRegister | None:
        return next((d for d in self.definitions if d.covers(address)), None)

    def by_id(self, register_id: str) -> MeterRegister | None:
        return next((d for d in self.definitions if d.id == register_id), None)

    def contained_in(self, start: int, count: int) -> tuple[MeterRegister, ...]:
        end = start + count
        return tuple(d for d in self.definitions
                     if start <= d.address and d.address + d.count <= end)


def load_meter_catalogue(path: str | Path) -> MeterCatalogue:
    path = Path(path)
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    rows = data.get("register")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Meter catalogue requires register definitions")
    definitions = []
    occupied: set[int] = set()
    for row in rows:
        row = dict(row)
        access = row.pop("access", "R")
        if access != "R":
            raise ValueError(f"{row.get('id')}: only read access is permitted")
        if "enum" in row:
            row["enum"] = {int(key): value for key, value in row["enum"].items()}
        definition = MeterRegister(**row)
        if definition.function_code != 3:
            raise ValueError(f"{definition.id}: only Modbus function code 03 is permitted")
        if definition.data_type not in SUPPORTED_TYPES:
            raise ValueError(f"{definition.id}: unsupported data type {definition.data_type!r}")
        if definition.count != SUPPORTED_TYPES[definition.data_type]:
            raise ValueError(f"{definition.id}: {definition.data_type} requires "
                             f"{SUPPORTED_TYPES[definition.data_type]} register(s)")
        if not isinstance(definition.address, int) or not 0 <= definition.address <= 0xFFFF:
            raise ValueError(f"{definition.id}: register address must be in 0..65535")
        if definition.address + definition.count > 0x10000:
            raise ValueError(f"{definition.id}: register range exceeds 0xFFFF")
        if not math.isfinite(definition.scale) or definition.scale <= 0:
            raise ValueError(f"{definition.id}: scale must be finite and strictly positive")
        if definition.category not in PRIMARY_FACTOR_KINDS:
            raise ValueError(f"{definition.id}: unsupported category {definition.category!r}")
        addresses = set(range(definition.address, definition.address + definition.count))
        if occupied & addresses:
            raise ValueError(f"{definition.id}: overlapping register definition")
        occupied.update(addresses)
        definitions.append(definition)
    ids = [d.id for d in definitions]
    if len(set(ids)) != len(ids):
        raise ValueError("Meter measurement identifiers must be unique")
    return MeterCatalogue(str(data["catalogue_id"]), str(data["version"]),
                          tuple(definitions))
