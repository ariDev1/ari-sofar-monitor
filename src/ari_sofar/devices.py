"""TOML device registry. The registry is authoritative for device identities."""
from dataclasses import dataclass
from pathlib import Path
import tomllib


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    logger_serial: int
    transport: str
    address: str
    port: int
    slave_id: int
    poll_interval: float
    enabled: bool
    catalogue: str
    model: str = ""
    firmware: str = ""
    inverter_serial: str = ""
    logger_firmware: str = ""
    experimental_configuration: str = ""
    installation_description: str = ""
    battery_capacity_kwh: float | None = None
    metadata_catalogue: str | None = None
    metadata_interval_s: float = 3600.0
    bms_discovery: bool = False
    state_policy: str = "catalogue"
    state_interval_s: float | None = None
    state_margin_s: float = 0.05
    state_latency_factor: float = 2.0
    state_max_deferrals: int = 5
    dc_bus_policy: str = "disabled"
    dc_bus_interval_s: float = 5.0
    dc_bus_margin_s: float = 0.15
    dc_bus_latency_factor: float = 2.0
    dc_bus_max_deferrals: int = 5
    diagnostics_policy: str = "disabled"
    diagnostics_catalogue: str | None = None
    diagnostics_margin_s: float = 0.15
    diagnostics_latency_factor: float = 2.0
    diagnostics_max_deferrals: int = 5
    diagnostics_pcc_mode_exception: bool = False


@dataclass(frozen=True)
class Settings:
    database: str
    catalogue_path: str
    devices: tuple[Device, ...]
    invalid_devices: tuple[tuple[str, str], ...] = ()
    meter_database: str | None = None
    meter_registry: str | None = None


def load_settings(path: str | Path) -> Settings:
    with Path(path).open("rb") as stream:
        data = tomllib.load(stream)
    if not isinstance(data.get("devices", []), list):
        raise ValueError("Invalid global devices configuration")
    devices = []
    invalid = []
    for row in data.get("devices", []):
        label = str(row.get("id", "<missing>")) if isinstance(row, dict) else "<missing>"
        try:
            device = Device(**row)
            if (not device.id or not isinstance(device.enabled, bool) or
                not isinstance(device.logger_serial, int) or
                not isinstance(device.port, int) or not 1 <= device.port <= 65535 or
                not isinstance(device.slave_id, int) or not 1 <= device.slave_id <= 247 or
                not isinstance(device.poll_interval, (int, float)) or device.poll_interval <= 0 or
                 (device.battery_capacity_kwh is not None and
                  (not isinstance(device.battery_capacity_kwh, (int, float)) or
                   not 0 < device.battery_capacity_kwh < 1000)) or
                 (device.metadata_catalogue is not None and
                  (not isinstance(device.metadata_catalogue, str) or
                   not device.metadata_catalogue.endswith(".toml"))) or
                 not isinstance(device.metadata_interval_s, (int, float)) or
                 device.metadata_interval_s < 60 or
                 not isinstance(device.bms_discovery, bool) or
                 device.state_policy not in {
                     "catalogue", "disabled", "every_cycle",
                     "fixed_interval", "adaptive"} or
                 (device.state_interval_s is not None and
                  (not isinstance(device.state_interval_s, (int, float)) or
                   device.state_interval_s <= 0)) or
                 (device.state_policy == "fixed_interval" and
                  device.state_interval_s is None) or
                 not isinstance(device.state_margin_s, (int, float)) or
                 not 0 <= device.state_margin_s <= 5 or
                 not isinstance(device.state_latency_factor, (int, float)) or
                 not 1 <= device.state_latency_factor <= 10 or
                 not isinstance(device.state_max_deferrals, int) or
                 not 1 <= device.state_max_deferrals <= 100 or
                 device.dc_bus_policy not in {"disabled", "adaptive"} or
                 not isinstance(device.dc_bus_interval_s, (int, float)) or
                 device.dc_bus_interval_s <= 0 or
                 not isinstance(device.dc_bus_margin_s, (int, float)) or
                 not 0 <= device.dc_bus_margin_s <= 5 or
                 not isinstance(device.dc_bus_latency_factor, (int, float)) or
                 not 1 <= device.dc_bus_latency_factor <= 10 or
                 not isinstance(device.dc_bus_max_deferrals, int) or
                 not 1 <= device.dc_bus_max_deferrals <= 100 or
                 device.diagnostics_policy not in {"disabled", "adaptive"} or
                 (device.diagnostics_catalogue is not None and
                  (not isinstance(device.diagnostics_catalogue, str) or
                   not device.diagnostics_catalogue.endswith(".toml"))) or
                 (device.diagnostics_policy != "disabled" and
                  not device.diagnostics_catalogue) or
                 not isinstance(device.diagnostics_margin_s, (int, float)) or
                 not 0 <= device.diagnostics_margin_s <= 5 or
                 not isinstance(device.diagnostics_latency_factor, (int, float)) or
                 not 1 <= device.diagnostics_latency_factor <= 10 or
                 not isinstance(device.diagnostics_max_deferrals, int) or
                 not 1 <= device.diagnostics_max_deferrals <= 100 or
                 not isinstance(device.diagnostics_pcc_mode_exception, bool)):
                raise ValueError("Invalid device fields or polling interval")
            devices.append(device)
        except (TypeError, ValueError) as exc:
            invalid.append((label, str(exc)))
    devices = tuple(devices)
    ids = [device.id for device in devices]
    if len(set(ids)) != len(ids):
        raise ValueError("Device IDs must be unique")
    channels = {}
    serials = {}
    for device in devices:
        if not device.enabled or not device.address or device.address == "SET_LOCALLY":
            continue
        channel = (device.address, device.port)
        for index, seen in ((channels, channel), (serials, device.logger_serial)):
            if seen in index:
                invalid.extend(((device.id, "Duplicate physical communication channel"),
                                (index[seen], "Duplicate physical communication channel")))
            else:
                index[seen] = device.id
    unsafe = {name for name, _ in invalid}
    return Settings(data.get("database", "ari-sofar.sqlite"),
                     data.get("catalogue", "registers/sofar_hyd_g3.toml"),
                     tuple(d for d in devices if d.id not in unsafe),
                     tuple(dict.fromkeys(invalid)),
                     data.get("meter_database"),
                     data.get("meter_registry"))


def get_device(settings: Settings, device_id: str) -> Device:
    for device in settings.devices:
        if device.id == device_id:
            return device
    raise KeyError(f"Unknown device ID: {device_id}")
