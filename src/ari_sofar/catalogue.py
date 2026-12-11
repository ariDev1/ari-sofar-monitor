"""Versioned TOML register catalogue."""
from dataclasses import dataclass
from pathlib import Path
import tomllib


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

    def at(self, address: int) -> RegisterDefinition | None:
        return next((d for d in self.definitions if d.address == address), None)


def load_catalogue(path: str | Path) -> Catalogue:
    with Path(path).open("rb") as stream:
        data = tomllib.load(stream)
    definitions = tuple(RegisterDefinition(**row) for row in data["register"])
    ids = [d.id for d in definitions]
    addresses = [d.address for d in definitions]
    if len(set(ids)) != len(ids) or len(set(addresses)) != len(addresses):
        raise ValueError("Catalogue identifiers and start addresses must be unique")
    for definition in definitions:
        if definition.function_code != 3:
            raise ValueError("Only Modbus function code 03 definitions are permitted")
    return Catalogue(data["catalogue_id"], data["version"], definitions)
