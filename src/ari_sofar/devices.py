"""TOML device registry. The registry is authoritative for device identities."""
from dataclasses import dataclass, replace
from pathlib import Path
import math
import os
import re
import tempfile
import tomllib

from .transport.channel import canonical_serial_path
from .transport.factory import supported_transport_ids, validate_transport_fields

RETENTION_HOURS = (6, 12, 24, 48, 168)
UNLIMITED_RETENTION_VALUES = (None, 0, "unlimited", "off", "disabled")
SUPPORTED_TRANSPORTS = supported_transport_ids()


def resolve_config_path(config_path: str | Path, value: str | Path) -> Path:
    """Resolve one configuration-owned path against the config file directory.

    Explicit absolute paths are preserved. Relative paths are relative to the
    resolved parent directory of the configuration file, never the process
    working directory.
    """
    path = Path(value)
    if path.is_absolute():
        return path
    return Path(config_path).expanduser().resolve().parent / path


def _same_file(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists():
            return os.path.samefile(left, right)
    except OSError:
        pass
    return left.resolve(strict=False) == right.resolve(strict=False)


def _reject_legacy_working_directory_database(
        config_path: Path, field: str, configured: str, resolved: Path) -> None:
    """Refuse to silently switch away from a legacy CWD-relative evidence DB.

    Existing installations may have been started from a different directory
    under the old policy, leaving their database at the legacy relative path.
    The new policy resolves relative paths beside the configuration file. If a
    legacy database exists at a different path, the operator must resolve it
    explicitly; nothing is moved, copied or deleted automatically.
    """
    raw = Path(configured)
    if raw.is_absolute():
        return
    legacy = Path.cwd() / raw
    if not legacy.exists() or _same_file(legacy, resolved):
        return
    raise ValueError(
        f"Legacy working-directory-relative {field} exists at {legacy}, but the "
        f"configuration-relative path resolves to {resolved}. Refusing to switch "
        f"evidence stores automatically. No files were moved, copied or deleted. "
        f"Intentionally move/rename the existing evidence store, or set an absolute "
        f"'{field}' path in {config_path}."
    )


def _finite_number(value, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    return value


def _integer(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    return value


def _boolean(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be a boolean (true or false)")
    return value


def _nonempty_string(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _validate_device(device: "Device") -> None:
    _nonempty_string(device.id, "id")
    _nonempty_string(device.name, "name")
    _integer(device.logger_serial, "logger_serial")
    if device.logger_serial < 0:
        raise ValueError("logger_serial must not be negative")
    if not isinstance(device.transport, str) or device.transport not in SUPPORTED_TRANSPORTS:
        raise ValueError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(SUPPORTED_TRANSPORTS))
    if not isinstance(device.address, str):
        raise ValueError("address must be a string")
    _integer(device.port, "port")
    if not 1 <= device.port <= 65535:
        raise ValueError("port must be 1..65535")
    _integer(device.slave_id, "slave_id")
    if not 1 <= device.slave_id <= 247:
        raise ValueError("slave_id must be 1..247")
    validate_transport_fields(device)
    _finite_number(device.poll_interval, "poll_interval")
    if device.poll_interval <= 0:
        raise ValueError("poll_interval must be greater than zero")
    _boolean(device.enabled, "enabled")
    _nonempty_string(device.catalogue, "catalogue")
    for field in ("model", "firmware", "inverter_serial", "logger_firmware",
                  "experimental_configuration", "installation_description"):
        if not isinstance(getattr(device, field), str):
            raise ValueError(f"{field} must be a string")
    if device.battery_capacity_kwh is not None:
        _finite_number(device.battery_capacity_kwh, "battery_capacity_kwh")
        if not 0 < device.battery_capacity_kwh < 1000:
            raise ValueError("battery_capacity_kwh must be greater than 0 and less than 1000")
    if device.metadata_catalogue is not None:
        if (not isinstance(device.metadata_catalogue, str)
                or not device.metadata_catalogue.endswith(".toml")):
            raise ValueError("metadata_catalogue must be a .toml path string")
    _finite_number(device.metadata_interval_s, "metadata_interval_s")
    if device.metadata_interval_s < 60:
        raise ValueError("metadata_interval_s must be at least 60 seconds")
    _boolean(device.bms_discovery, "bms_discovery")
    if device.state_policy not in {
            "catalogue", "disabled", "every_cycle", "fixed_interval", "adaptive"}:
        raise ValueError("state_policy must be catalogue, disabled, every_cycle, "
                         "fixed_interval or adaptive")
    if device.state_interval_s is not None:
        _finite_number(device.state_interval_s, "state_interval_s")
        if device.state_interval_s <= 0:
            raise ValueError("state_interval_s must be greater than zero")
    if device.state_policy == "fixed_interval" and device.state_interval_s is None:
        raise ValueError("state_interval_s is required for fixed_interval state_policy")
    _finite_number(device.state_margin_s, "state_margin_s")
    if not 0 <= device.state_margin_s <= 5:
        raise ValueError("state_margin_s must be 0..5")
    _finite_number(device.state_latency_factor, "state_latency_factor")
    if not 1 <= device.state_latency_factor <= 10:
        raise ValueError("state_latency_factor must be 1..10")
    _integer(device.state_max_deferrals, "state_max_deferrals")
    if not 1 <= device.state_max_deferrals <= 100:
        raise ValueError("state_max_deferrals must be 1..100")
    if device.dc_bus_policy not in {"disabled", "adaptive"}:
        raise ValueError("dc_bus_policy must be disabled or adaptive")
    _finite_number(device.dc_bus_interval_s, "dc_bus_interval_s")
    if device.dc_bus_interval_s <= 0:
        raise ValueError("dc_bus_interval_s must be greater than zero")
    _finite_number(device.dc_bus_margin_s, "dc_bus_margin_s")
    if not 0 <= device.dc_bus_margin_s <= 5:
        raise ValueError("dc_bus_margin_s must be 0..5")
    _finite_number(device.dc_bus_latency_factor, "dc_bus_latency_factor")
    if not 1 <= device.dc_bus_latency_factor <= 10:
        raise ValueError("dc_bus_latency_factor must be 1..10")
    _integer(device.dc_bus_max_deferrals, "dc_bus_max_deferrals")
    if not 1 <= device.dc_bus_max_deferrals <= 100:
        raise ValueError("dc_bus_max_deferrals must be 1..100")
    if device.diagnostics_policy not in {"disabled", "adaptive"}:
        raise ValueError("diagnostics_policy must be disabled or adaptive")
    if device.diagnostics_catalogue is not None:
        if (not isinstance(device.diagnostics_catalogue, str)
                or not device.diagnostics_catalogue.endswith(".toml")):
            raise ValueError("diagnostics_catalogue must be a .toml path string")
    if device.diagnostics_policy != "disabled" and not device.diagnostics_catalogue:
        raise ValueError("diagnostics_catalogue is required when diagnostics_policy is enabled")
    _finite_number(device.diagnostics_margin_s, "diagnostics_margin_s")
    if not 0 <= device.diagnostics_margin_s <= 5:
        raise ValueError("diagnostics_margin_s must be 0..5")
    _finite_number(device.diagnostics_latency_factor, "diagnostics_latency_factor")
    if not 1 <= device.diagnostics_latency_factor <= 10:
        raise ValueError("diagnostics_latency_factor must be 1..10")
    _integer(device.diagnostics_max_deferrals, "diagnostics_max_deferrals")
    if not 1 <= device.diagnostics_max_deferrals <= 100:
        raise ValueError("diagnostics_max_deferrals must be 1..100")
    _boolean(device.diagnostics_pcc_mode_exception, "diagnostics_pcc_mode_exception")


def parse_retention_hours(value) -> int | None:
    """Return a supported retention duration in hours, or None (unlimited).

    A missing value is deliberately unlimited: an existing database is never
    made destructive until the operator configures a finite policy.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("retention_hours must be 6, 12, 24, 48, 168 or 'unlimited'")
    if value in UNLIMITED_RETENTION_VALUES:
        return None
    if isinstance(value, int) and value in RETENTION_HOURS:
        return value
    raise ValueError("retention_hours must be 6, 12, 24, 48, 168 or 'unlimited'")


def _toml_retention_value(hours: int | None) -> str:
    return '"unlimited"' if hours is None else str(int(hours))


def update_retention_setting(path: str | Path, hours: int | None) -> None:
    """Update only the top-level ``retention_hours`` key atomically.

    Comments, device tables and every other byte are preserved. The candidate
    file is parsed and compared with the previous device configuration before it
    replaces the original; a failed validation leaves the original untouched.
    """
    hours = parse_retention_hours(hours)
    path = Path(path)
    original = path.read_text(encoding="utf-8")
    before = tomllib.loads(original)
    lines = original.splitlines(keepends=True)
    pattern = re.compile(r"^[ \t]*retention_hours[ \t]*=.*$", re.MULTILINE)
    replacement = f"retention_hours = {_toml_retention_value(hours)}"
    if pattern.search(original):
        updated = pattern.sub(replacement, original, count=1)
    else:
        table_index = next((index for index, line in enumerate(lines)
                            if line.lstrip().startswith("[")), None)
        insertion = replacement + "\n"
        if table_index is None:
            updated = original + ("" if original.endswith("\n") else "\n") + insertion
        else:
            updated = "".join(lines[:table_index]) + insertion + "".join(lines[table_index:])
    after = tomllib.loads(updated)
    if parse_retention_hours(after.get("retention_hours")) != hours:
        raise ValueError("Retention setting was not written correctly")
    if after.get("devices") != before.get("devices"):
        raise ValueError("Refusing to change device configuration while saving retention")
    for key in set(before) | set(after):
        if key not in ("retention_hours",) and before.get(key) != after.get(key):
            raise ValueError("Refusing to change unrelated configuration while saving retention")
    mode = path.stat().st_mode if path.exists() else 0o600
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False,
                                         dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".tmp")
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    transport: str
    address: str
    poll_interval: float
    enabled: bool
    catalogue: str
    logger_serial: int = 0
    port: int = 8899
    slave_id: int = 1
    serial_baud: int = 9600
    serial_bytesize: int = 8
    serial_parity: str = "N"
    serial_stopbits: int | float = 1
    serial_timeout_s: float = 1.0
    serial_min_gap_ms: float = 20.0
    serial_xonxoff: bool = False
    serial_rtscts: bool = False
    serial_dsrdtr: bool = False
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
    retention_hours: int | None = None


def load_settings(path: str | Path) -> Settings:
    config_path = Path(path).expanduser().resolve()
    with config_path.open("rb") as stream:
        data = tomllib.load(stream)
    if not isinstance(data.get("devices", []), list):
        raise ValueError("Invalid global devices configuration")
    database_raw = data.get("database", "ari-sofar.sqlite")
    _nonempty_string(database_raw, "database")
    catalogue_raw = data.get("catalogue", "registers/sofar_hyd_g3.toml")
    _nonempty_string(catalogue_raw, "catalogue")
    meter_database_raw = data.get("meter_database")
    if meter_database_raw is not None:
        _nonempty_string(meter_database_raw, "meter_database")
    meter_registry_raw = data.get("meter_registry")
    if meter_registry_raw is not None:
        _nonempty_string(meter_registry_raw, "meter_registry")
    resolved_database = resolve_config_path(config_path, database_raw)
    _reject_legacy_working_directory_database(
        config_path, "database", database_raw, resolved_database)
    resolved_meter_database = (resolve_config_path(config_path, meter_database_raw)
                               if meter_database_raw is not None else None)
    if meter_database_raw is not None:
        _reject_legacy_working_directory_database(
            config_path, "meter_database", meter_database_raw, resolved_meter_database)
    devices = []
    invalid = []
    for row in data.get("devices", []):
        label = str(row.get("id", "<missing>")) if isinstance(row, dict) else "<missing>"
        try:
            device = Device(**row)
            _validate_device(device)
            if device.metadata_catalogue is not None:
                device = replace(
                    device,
                    metadata_catalogue=str(resolve_config_path(
                        config_path, device.metadata_catalogue)))
            if device.diagnostics_catalogue is not None:
                device = replace(
                    device,
                    diagnostics_catalogue=str(resolve_config_path(
                        config_path, device.diagnostics_catalogue)))
            devices.append(device)
        except (TypeError, ValueError) as exc:
            invalid.append((label, f"Invalid device fields: {exc}"))
    devices = tuple(devices)
    ids = [device.id for device in devices]
    if len(set(ids)) != len(ids):
        raise ValueError("Device IDs must be unique")
    channels = {}
    serials = {}
    rtu_channels = {}
    for device in devices:
        if not device.enabled or not device.address or device.address == "SET_LOCALLY":
            continue
        if device.transport == "modbus_rtu":
            key = canonical_serial_path(device.address)
            if key in rtu_channels:
                invalid.extend(((device.id, "Duplicate physical communication channel"),
                                (rtu_channels[key], "Duplicate physical communication channel")))
            else:
                rtu_channels[key] = device.id
            continue
        channel = (device.address, device.port)
        for index, seen in ((channels, channel), (serials, device.logger_serial)):
            if seen in index:
                invalid.extend(((device.id, "Duplicate physical communication channel"),
                                (index[seen], "Duplicate physical communication channel")))
            else:
                index[seen] = device.id
    unsafe = {name for name, _ in invalid}
    retention_hours = parse_retention_hours(data.get("retention_hours"))
    return Settings(str(resolved_database),
                     str(resolve_config_path(config_path, catalogue_raw)),
                     tuple(d for d in devices if d.id not in unsafe),
                     tuple(dict.fromkeys(invalid)),
                     str(resolved_meter_database) if resolved_meter_database is not None else None,
                     str(resolve_config_path(config_path, meter_registry_raw))
                     if meter_registry_raw is not None else None,
                     retention_hours)


def get_device(settings: Settings, device_id: str) -> Device:
    for device in settings.devices:
        if device.id == device_id:
            return device
    raise KeyError(f"Unknown device ID: {device_id}")
