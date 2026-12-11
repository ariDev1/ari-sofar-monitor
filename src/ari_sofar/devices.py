"""TOML device registry. The registry is authoritative for device identities."""
from dataclasses import dataclass
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    model: str
    firmware: str
    inverter_serial: str
    logger_serial: int
    logger_firmware: str
    transport: str
    address: str
    port: int
    slave_id: int
    poll_interval: float
    enabled: bool
    catalogue: str
    experimental_configuration: str


@dataclass(frozen=True)
class Settings:
    database: str
    catalogue_path: str
    devices: tuple[Device, ...]


def load_settings(path: str | Path) -> Settings:
    with Path(path).open("rb") as stream:
        data = tomllib.load(stream)
    devices = tuple(Device(**row) for row in data.get("devices", []))
    ids = [device.id for device in devices]
    if len(set(ids)) != len(ids):
        raise ValueError("Device IDs must be unique")
    if any(device.poll_interval <= 0 for device in devices):
        raise ValueError("Polling interval must be greater than zero")
    return Settings(data.get("database", "ari-sofar.sqlite"),
                    data.get("catalogue", "registers/sofar_hyd_g3.toml"), devices)


def get_device(settings: Settings, device_id: str) -> Device:
    for device in settings.devices:
        if device.id == device_id:
            return device
    raise KeyError(f"Unknown device ID: {device_id}")
