"""Explicit physical meter registry.

Meter identity is local operational configuration and is intentionally separate
from the inverter device registry. A meter is associated with one installation
through ``installation_id``; that association is a declaration, not proof that
the meter and inverter observe exactly the same physical point.
"""
from dataclasses import dataclass, field
from pathlib import Path
import tomllib

SUPPORTED_TRANSPORTS = {"passive_rtu"}
SUPPORTED_PARITY = {"unknown", "none", "even", "odd"}


@dataclass(frozen=True)
class MeterSource:
    meter_id: str
    name: str
    installation_id: str
    model: str
    catalogue: str
    transport: str = "passive_rtu"
    measurement_point: str = "pcc_meter"
    slave_address: int | None = None
    baud: int | None = None
    parity: str = "unknown"
    data_bits: int | None = None
    stop_bits: int | None = None
    interface: str | None = None
    serial: str | None = None
    notes: str = ""
    passive_receive_only: bool = True

    def public_identity(self) -> dict:
        return {
            "meter_id": self.meter_id,
            "name": self.name,
            "installation_id": self.installation_id,
            "model": self.model,
            "catalogue": self.catalogue,
            "transport": self.transport,
            "measurement_point": self.measurement_point,
            "slave_address": self.slave_address,
            "baud": self.baud,
            "parity": self.parity,
            "data_bits": self.data_bits,
            "stop_bits": self.stop_bits,
            "interface": self.interface,
            "serial": "withheld" if self.serial else None,
            "notes": self.notes,
            "passive_receive_only": self.passive_receive_only,
        }


@dataclass(frozen=True)
class MeterRegistry:
    meters: tuple[MeterSource, ...] = ()
    invalid_meters: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    def get(self, meter_id: str) -> MeterSource | None:
        return next((m for m in self.meters if m.meter_id == meter_id), None)


def _validate(source: MeterSource) -> None:
    if not source.meter_id or not source.name or not source.installation_id:
        raise ValueError("meter_id, name and installation_id are required")
    if not source.model or not source.catalogue:
        raise ValueError("model and catalogue are required")
    if source.transport not in SUPPORTED_TRANSPORTS:
        raise ValueError(f"unsupported meter transport {source.transport!r}")
    if source.passive_receive_only is not True:
        raise ValueError("this implementation supports passive receive-only meters only")
    if source.slave_address is not None and not 1 <= source.slave_address <= 247:
        raise ValueError("slave_address must be 1..247")
    if source.baud is not None and source.baud <= 0:
        raise ValueError("baud must be positive")
    if source.parity not in SUPPORTED_PARITY:
        raise ValueError(f"parity must be one of {sorted(SUPPORTED_PARITY)}")
    if source.data_bits is not None and source.data_bits not in (7, 8):
        raise ValueError("data_bits must be 7 or 8")
    if source.stop_bits is not None and source.stop_bits not in (1, 2):
        raise ValueError("stop_bits must be 1 or 2")


def load_meter_registry(path: str | Path | None) -> MeterRegistry:
    if path is None:
        return MeterRegistry()
    path = Path(path)
    if not path.is_file():
        return MeterRegistry()
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    rows = data.get("meter", [])
    if not isinstance(rows, list):
        raise ValueError("Invalid meter registry")
    meters, invalid = [], []
    for row in rows:
        label = str(row.get("meter_id", "<missing>")) if isinstance(row, dict) else "<missing>"
        try:
            source = MeterSource(**row)
            _validate(source)
            meters.append(source)
        except (TypeError, ValueError) as exc:
            invalid.append((label, str(exc)))
    ids = [m.meter_id for m in meters]
    if len(set(ids)) != len(ids):
        raise ValueError("Meter IDs must be unique")
    return MeterRegistry(tuple(meters), tuple(invalid))
