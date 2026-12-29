"""TOML device registry. The registry is authoritative for device identities.

A physical inverter (Device) owns stable identity/history and one or more
configured CommunicationInterface alternatives. Legacy flat single-transport
rows remain valid and are represented internally with one synthesized interface.
"""
from dataclasses import dataclass, replace
from pathlib import Path
import math
import os
import re
import stat
import tempfile
import tomllib

from .transport.channel import canonical_serial_path
from .transport.factory import (ALL_TRANSPORT_IDS, SUPPORTED_TRANSPORT_IDS,
                                validate_interface_fields,
                                validate_transport_fields)

RETENTION_HOURS = (6, 12, 24, 48, 168)
UNLIMITED_RETENTION_VALUES = (None, 0, "unlimited", "off", "disabled")
SUPPORTED_TRANSPORTS = ALL_TRANSPORT_IDS
LEGACY_INTERFACE_ID = "legacy"
NO_ACTIVE_INTERFACE = "none"
CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL = "captured_original"
CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE = "mode_only_self_use"
CONTROL_RESTORATION_DESTINATIONS = (
    CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL,
    CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE,
)
DEFAULT_CONTROL_RESTORATION_DESTINATION = (
    CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL)

# Transport-specific keys accepted in one [[devices.interfaces]] table.
INTERFACE_COMMON_FIELDS = frozenset({"id", "name", "transport", "enabled"})
INTERFACE_TRANSPORT_FIELDS = {
    "solarman_v5": frozenset({
        "address", "port", "logger_serial", "slave_id"}),
    "modbus_rtu": frozenset({
        "address", "slave_id", "serial_baud", "serial_bytesize",
        "serial_parity", "serial_stopbits", "serial_timeout_s",
        "serial_min_gap_ms", "serial_xonxoff", "serial_rtscts",
        "serial_dsrdtr"}),
    "remote_rtu": frozenset({
        "address", "port", "gateway_channel", "slave_id", "use_tls",
        "ca_file", "token_file", "network_timeout_s"}),
    "shared_snapshot": frozenset({
        "address", "port", "use_tls", "ca_file", "token_file",
        "network_timeout_s"}),
}
LEGACY_TRANSPORT_FIELDS = frozenset({
    "transport", "address", "port", "logger_serial", "slave_id",
    "serial_baud", "serial_bytesize", "serial_parity", "serial_stopbits",
    "serial_timeout_s", "serial_min_gap_ms", "serial_xonxoff",
    "serial_rtscts", "serial_dsrdtr", "gateway_channel", "use_tls",
    "ca_file", "token_file", "network_timeout_s"})


def expand_portable_path(value: str | Path) -> Path:
    """Expand portable ``~``/``$HOME`` syntax without touching the filesystem.

    Relative values are intentionally left relative; callers resolve them
    against the owning configuration file directory so copied configurations
    remain independent of the process working directory and user name.
    """
    return Path(os.path.expandvars(str(value))).expanduser()


def resolve_config_path(config_path: str | Path, value: str | Path) -> Path:
    """Resolve one configuration-owned path against the config file directory.

    ``~`` and environment variables such as ``$HOME``/``${HOME}`` are expanded
    first.  Absolute user-relative paths are therefore portable across copied
    configurations.  Relative values resolve beside the configuration file.

    When the lifecycle manager starts a versioned deployment snapshot, tracked
    ``registers/`` assets resolve from that same immutable snapshot so backend
    code, frontend assets and reviewed catalogues belong to one revision even
    if the working tree is updated while the service is running.
    """
    path = expand_portable_path(value)
    if path.is_absolute():
        return path
    deployment_root = os.environ.get("ARI_SOFAR_DEPLOYMENT_ROOT")
    if deployment_root and path.parts and path.parts[0] == "registers":
        candidate = Path(deployment_root).expanduser().resolve() / path
        if candidate.exists():
            return candidate
    resolved = Path(config_path).expanduser().resolve().parent / path
    if not resolved.exists() and path.parts and path.parts[0] == "registers":
        from .resources import bundled_asset_path
        bundled = bundled_asset_path(path)
        if bundled is not None:
            return bundled
    return resolved


def _same_file(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists():
            return os.path.samefile(left, right)
    except OSError:
        pass
    return left.resolve(strict=False) == right.resolve(strict=False)


def _reject_legacy_working_directory_database(
        config_path: Path, field: str, configured: str, resolved: Path) -> None:
    raw = expand_portable_path(configured)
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
        f"'{field}' path in {config_path}.")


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


@dataclass(frozen=True)
class CommunicationInterface:
    """One configured communication path belonging to a physical inverter."""

    id: str
    name: str = ""
    transport: str = ""
    enabled: bool = True
    address: str = ""
    port: int | None = None
    logger_serial: int = 0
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
    gateway_channel: str = ""
    use_tls: bool = True
    ca_file: str | None = None
    token_file: str | None = None
    network_timeout_s: float = 4.0


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    transport: str = ""
    address: str = ""
    poll_interval: float = 1.0
    enabled: bool = True
    catalogue: str = "sofar_hyd_g3"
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
    gateway_channel: str = ""
    use_tls: bool = True
    ca_file: str | None = None
    token_file: str | None = None
    network_timeout_s: float = 4.0
    interfaces: tuple[CommunicationInterface, ...] = ()
    active_interface: str | None = None
    identity_policy: str = "provisional"
    model: str = ""
    firmware: str = ""
    protocol_version: str = ""
    control_enabled: bool = True
    control_commissioned_commands: tuple[str, ...] | None = None
    control_peak_shaving_persistent_configuration_accepted: bool = False
    control_peak_shaving_decision_reference: str = ""
    control_disabled_reason: str = ""
    control_restoration_destination: str = (
        DEFAULT_CONTROL_RESTORATION_DESTINATION)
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
    diagnostics_interval_scale: float = 1.0


@dataclass(frozen=True)
class Settings:
    database: str
    catalogue_path: str
    devices: tuple[Device, ...]
    invalid_devices: tuple[tuple[str, str], ...] = ()
    meter_database: str | None = None
    meter_registry: str | None = None
    retention_hours: int | None = None
    system_log_max_size_mb: int = 50
    # Rollback checkpoint: shared_snapshot ARI cycles are authoritative on
    # Omarchy and are not mirrored into the Workstation measurement history by
    # default. Set true only for the explicit legacy persistence rollback.
    shared_snapshot_persist_history: bool = False


def parse_system_log_max_size_mb(value) -> int:
    if value is None:
        return 50
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("system_log_max_size_mb must be a positive number")
    if not math.isfinite(value) or value <= 0:
        raise ValueError("system_log_max_size_mb must be a positive number")
    if value > 102400:
        raise ValueError("system_log_max_size_mb must not exceed 102400 MB")
    return int(value) if float(value).is_integer() else value


def configured_interfaces(device: Device) -> tuple[CommunicationInterface, ...]:
    """Return configured interfaces, synthesizing the legacy interface."""
    if device.interfaces:
        return device.interfaces
    return (CommunicationInterface(
        id=LEGACY_INTERFACE_ID,
        name="Legacy interface",
        transport=device.transport,
        enabled=True,
        address=device.address,
        port=device.port,
        logger_serial=device.logger_serial,
        slave_id=device.slave_id,
        serial_baud=device.serial_baud,
        serial_bytesize=device.serial_bytesize,
        serial_parity=device.serial_parity,
        serial_stopbits=device.serial_stopbits,
        serial_timeout_s=device.serial_timeout_s,
        serial_min_gap_ms=device.serial_min_gap_ms,
        serial_xonxoff=device.serial_xonxoff,
        serial_rtscts=device.serial_rtscts,
        serial_dsrdtr=device.serial_dsrdtr,
        gateway_channel=device.gateway_channel,
        use_tls=device.use_tls,
        ca_file=device.ca_file,
        token_file=device.token_file,
        network_timeout_s=device.network_timeout_s,
    ),)


def active_communication_interface(device: Device) -> CommunicationInterface | None:
    if device.interfaces:
        if device.active_interface in (None, NO_ACTIVE_INTERFACE):
            return None
        return next((item for item in device.interfaces
                     if item.id == device.active_interface), None)
    if device.active_interface == NO_ACTIVE_INTERFACE:
        return None
    return configured_interfaces(device)[0]


def device_has_active_interface(device: Device) -> bool:
    return active_communication_interface(device) is not None


def _validate_interface(interface: CommunicationInterface, *, device_enabled: bool) -> None:
    _nonempty_string(interface.id, "interface id")
    if interface.id == NO_ACTIVE_INTERFACE:
        raise ValueError(f"interface id {NO_ACTIVE_INTERFACE!r} is reserved for no active interface")
    _nonempty_string(interface.name, "interface name")
    if not isinstance(interface.transport, str) or \
            interface.transport not in SUPPORTED_TRANSPORTS:
        raise ValueError(
            f"unsupported transport {interface.transport!r}; supported: "
            + ", ".join(SUPPORTED_TRANSPORTS))
    _boolean(interface.enabled, "interface enabled")
    require_endpoint = device_enabled and interface.enabled
    validate_interface_fields(interface, require_endpoint=require_endpoint)


def _validate_device(device: Device) -> None:
    _nonempty_string(device.id, "id")
    _nonempty_string(device.name, "name")
    _finite_number(device.poll_interval, "poll_interval")
    if device.poll_interval <= 0:
        raise ValueError("poll_interval must be greater than zero")
    _boolean(device.enabled, "enabled")
    _nonempty_string(device.catalogue, "catalogue")
    for field in ("model", "firmware", "protocol_version", "inverter_serial",
                  "logger_firmware", "experimental_configuration",
                  "installation_description", "control_disabled_reason"):
        if not isinstance(getattr(device, field), str):
            raise ValueError(f"{field} must be a string")
    _boolean(device.control_enabled, "control_enabled")
    commissioned = device.control_commissioned_commands
    if commissioned is not None:
        if not isinstance(commissioned, tuple) or any(
                not isinstance(item, str) or not item.strip() or len(item) > 80
                for item in commissioned):
            raise ValueError("control_commissioned_commands must be a tuple of bounded non-empty strings")
        if len(set(commissioned)) != len(commissioned):
            raise ValueError("control_commissioned_commands must not contain duplicates")
    _boolean(device.control_peak_shaving_persistent_configuration_accepted,
             "control_peak_shaving_persistent_configuration_accepted")
    decision_reference = device.control_peak_shaving_decision_reference
    if not isinstance(decision_reference, str):
        raise ValueError(
            "control_peak_shaving_decision_reference must be a string")
    if len(decision_reference) > 200:
        raise ValueError(
            "control_peak_shaving_decision_reference must not exceed 200 characters")
    if device.control_peak_shaving_persistent_configuration_accepted:
        if not decision_reference.strip():
            raise ValueError(
                "control_peak_shaving_decision_reference is required when "
                "persistent Peak Shaving configuration is accepted")
        if not device.control_enabled:
            raise ValueError(
                "persistent Peak Shaving configuration acceptance requires "
                "control_enabled=true")
        if not commissioned or "peak_shaving_thresholds" not in commissioned:
            raise ValueError(
                "persistent Peak Shaving configuration acceptance requires "
                "'peak_shaving_thresholds' in control_commissioned_commands")
    restoration_destination = device.control_restoration_destination
    if not isinstance(restoration_destination, str) or \
            restoration_destination not in CONTROL_RESTORATION_DESTINATIONS:
        raise ValueError(
            "control_restoration_destination must be one of: " +
            ", ".join(CONTROL_RESTORATION_DESTINATIONS))
    if device.identity_policy not in ("provisional", "strict"):
        raise ValueError("identity_policy must be provisional or strict")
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
    _finite_number(device.diagnostics_interval_scale, "diagnostics_interval_scale")
    if not 0.25 <= device.diagnostics_interval_scale <= 10.0:
        raise ValueError("diagnostics_interval_scale must be 0.25..10")
    if device.interfaces:
        if not isinstance(device.interfaces, tuple) or any(
                not isinstance(item, CommunicationInterface) for item in device.interfaces):
            raise ValueError("interfaces must contain CommunicationInterface entries")
        ids = [item.id for item in device.interfaces]
        if len(set(ids)) != len(ids):
            raise ValueError("interface IDs must be unique per device")
        if device.active_interface is None:
            raise ValueError(
                "active_interface is required for multi-interface devices "
                "(use 'none' for no active interface)")
        if not isinstance(device.active_interface, str):
            raise ValueError("active_interface must be a string or 'none'")
        if device.active_interface != NO_ACTIVE_INTERFACE:
            selected = next((item for item in device.interfaces
                             if item.id == device.active_interface), None)
            if selected is None:
                raise ValueError(
                    f"active_interface {device.active_interface!r} is not configured")
            if not selected.enabled:
                raise ValueError(
                    f"active_interface {device.active_interface!r} is disabled")
        for interface in device.interfaces:
            _validate_interface(interface, device_enabled=device.enabled)
    else:
        if device.active_interface not in (None, NO_ACTIVE_INTERFACE):
            raise ValueError(
                f"active_interface {device.active_interface!r} is not configured")
        _integer(device.logger_serial, "logger_serial")
        if device.logger_serial < 0:
            raise ValueError("logger_serial must not be negative")
        if not isinstance(device.transport, str) or \
                device.transport not in SUPPORTED_TRANSPORTS:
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


def _parse_interface(raw_row, config_path: Path) -> CommunicationInterface:
    if not isinstance(raw_row, dict):
        raise ValueError("each interfaces entry must be a table")
    row = dict(raw_row)
    for alias, target in (("tls_ca_file", "ca_file"),
                          ("gateway_token_file", "token_file"),
                          ("channel", "gateway_channel"),
                          ("tls", "use_tls")):
        if alias in row:
            if target in row:
                raise ValueError(
                    f"interface field {target!r} and alias {alias!r} cannot both be set")
            row[target] = row.pop(alias)
    transport = row.get("transport")
    if not isinstance(transport, str) or transport not in SUPPORTED_TRANSPORTS:
        raise ValueError(
            f"unsupported transport {transport!r}; supported: "
            + ", ".join(SUPPORTED_TRANSPORTS))
    allowed = INTERFACE_COMMON_FIELDS | INTERFACE_TRANSPORT_FIELDS[transport]
    unknown = sorted(set(row) - allowed)
    if unknown:
        raise ValueError(
            f"unsupported field(s) for transport {transport!r}: "
            + ", ".join(unknown))
    if "name" not in row:
        row["name"] = row.get("id", "")
    if transport == "solarman_v5":
        if row.get("port") is None:
            row["port"] = 8899
    elif transport == "remote_rtu":
        if row.get("port") is None:
            row["port"] = 8443
    elif transport == "shared_snapshot":
        if row.get("port") is None:
            row["port"] = 18082
    else:
        row["port"] = None
    interface = CommunicationInterface(**row)
    updates = {}
    for field in ("ca_file", "token_file"):
        value = getattr(interface, field)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"interface {interface.id}: {field} must be a non-empty path string")
            updates[field] = str(resolve_config_path(config_path, value))
    if updates:
        interface = replace(interface, **updates)
    return interface


def _resolve_device_paths(device: Device, config_path: Path) -> Device:
    updates = {}
    if device.metadata_catalogue is not None:
        updates["metadata_catalogue"] = str(resolve_config_path(
            config_path, device.metadata_catalogue))
    if device.diagnostics_catalogue is not None:
        updates["diagnostics_catalogue"] = str(resolve_config_path(
            config_path, device.diagnostics_catalogue))
    for field in ("ca_file", "token_file"):
        value = getattr(device, field)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty path string")
            updates[field] = str(resolve_config_path(config_path, value))
    return replace(device, **updates) if updates else device


def _sync_active_interface(device: Device) -> Device:
    if not device.interfaces:
        return device
    selected = active_communication_interface(device)
    if selected is None:
        return replace(
            device, transport="", address="", port=8899, logger_serial=0,
            slave_id=1, gateway_channel="", token_file=None, ca_file=None)
    return replace(
        device,
        transport=selected.transport,
        address=selected.address,
        port=(selected.port if selected.port is not None else 8899),
        logger_serial=selected.logger_serial,
        slave_id=selected.slave_id,
        serial_baud=selected.serial_baud,
        serial_bytesize=selected.serial_bytesize,
        serial_parity=selected.serial_parity,
        serial_stopbits=selected.serial_stopbits,
        serial_timeout_s=selected.serial_timeout_s,
        serial_min_gap_ms=selected.serial_min_gap_ms,
        serial_xonxoff=selected.serial_xonxoff,
        serial_rtscts=selected.serial_rtscts,
        serial_dsrdtr=selected.serial_dsrdtr,
        gateway_channel=selected.gateway_channel,
        use_tls=selected.use_tls,
        ca_file=selected.ca_file,
        token_file=selected.token_file,
        network_timeout_s=selected.network_timeout_s,
    )


def parse_retention_hours(value) -> int | None:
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
    hours = parse_retention_hours(hours)
    path = Path(path)
    if path.is_symlink():
        raise ValueError(
            "Refusing to modify symlinked configuration; update the target directly")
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
    mode = (stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600)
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



MAIN_CONFIG_KEYS = frozenset({
    "database", "catalogue", "retention_hours", "system_log_max_size_mb",
    "shared_snapshot_persist_history", "meter_database", "meter_registry",
    "service", "ems_controller", "devices",
})
SERVICE_CONFIG_KEYS = frozenset({
    "host", "port", "auto_start", "ems_config", "branch", "tunnel_unit",
})


def validate_service_table(service) -> dict:
    """Validate the optional [service] table strictly (unknown keys rejected)."""
    if service is None:
        return {}
    if not isinstance(service, dict):
        raise ValueError("[service] must be a TOML table")
    unknown = sorted(set(service) - SERVICE_CONFIG_KEYS)
    if unknown:
        raise ValueError("[service] unsupported field(s): " + ", ".join(unknown))
    def _no_control(value: str, name: str) -> None:
        if any(ch in value for ch in ("\n", "\r", "\0")):
            raise ValueError(f"{name} must not contain control characters")
    if "host" in service:
        _nonempty_string(service["host"], "service.host")
        _no_control(service["host"], "service.host")
    if "port" in service:
        value = service["port"]
        if isinstance(value, bool) or not isinstance(value, int) or \
                not 1 <= value <= 65535:
            raise ValueError("service.port must be an integer 1..65535")
    if "auto_start" in service:
        _boolean(service["auto_start"], "service.auto_start")
    for key in ("ems_config", "branch"):
        if key in service:
            _nonempty_string(service[key], f"service.{key}")
            _no_control(service[key], f"service.{key}")
    if "tunnel_unit" in service:
        value = service["tunnel_unit"]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("service.tunnel_unit must be a non-empty string")
        _no_control(value, "service.tunnel_unit")
        value = value.strip()
        if not value.endswith(".service") or "/" in value or "\\" in value:
            raise ValueError(
                "service.tunnel_unit must be a systemd service unit basename")
    return service


def validate_main_config_keys(data: dict) -> None:
    """Reject unknown top-level keys and wrong types fail-closed (DEP-06)."""
    unknown = sorted(set(data) - MAIN_CONFIG_KEYS)
    if unknown:
        raise ValueError(
            "Unknown configuration key(s): " + ", ".join(unknown) +
            ". Supported top-level keys: " +
            ", ".join(sorted(MAIN_CONFIG_KEYS)))
    if "service" in data:
        validate_service_table(data.get("service"))
    if "ems_controller" in data:
        value = data.get("ems_controller")
        if not isinstance(value, dict):
            raise ValueError("[ems_controller] must be a TOML table")


def load_settings(path: str | Path) -> Settings:
    config_path = Path(path).expanduser().resolve()
    with config_path.open("rb") as stream:
        data = tomllib.load(stream)
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a TOML table")
    validate_main_config_keys(data)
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
            if not isinstance(row, dict):
                raise TypeError("device entry must be a table")
            raw = dict(row)
            raw_interfaces = raw.pop("interfaces", None)
            raw_control = raw.pop("control", None)
            if raw_control is not None:
                if not isinstance(raw_control, dict):
                    raise ValueError("control must be a table")
                unknown_control = sorted(set(raw_control) - {
                    "enabled", "commissioned_commands", "disabled_reason",
                    "peak_shaving_persistent_configuration_accepted",
                    "peak_shaving_decision_reference",
                    "restoration_destination"})
                if unknown_control:
                    raise ValueError(
                        "Unsupported control field(s): " +
                        ", ".join(unknown_control))
                for key in ("enabled", "commissioned_commands",
                            "disabled_reason",
                            "peak_shaving_persistent_configuration_accepted",
                            "peak_shaving_decision_reference",
                            "restoration_destination"):
                    if key in raw_control:
                        flat = "control_" + key
                        if flat in raw:
                            raise ValueError(
                                f"control.{key} and {flat} cannot both be set")
                        raw[flat] = raw_control[key]
            if "control_commissioned_commands" in raw:
                value = raw["control_commissioned_commands"]
                if not isinstance(value, list) or any(
                        not isinstance(item, str) for item in value):
                    raise ValueError(
                        "control_commissioned_commands must be an array of strings")
                raw["control_commissioned_commands"] = tuple(value)
            if raw_interfaces is not None:
                if not isinstance(raw_interfaces, list) or not raw_interfaces:
                    raise ValueError("interfaces must be a non-empty array of tables")
                ambiguous = sorted(set(raw) & LEGACY_TRANSPORT_FIELDS)
                if ambiguous:
                    raise ValueError(
                        "Ambiguous configuration: legacy transport field(s) "
                        + ", ".join(ambiguous)
                        + " cannot be combined with interfaces")
                interfaces = tuple(_parse_interface(item, config_path)
                                   for item in raw_interfaces)
                device = Device(**raw, interfaces=interfaces)
            else:
                if raw.get("transport") == "remote_rtu" and "port" not in raw:
                    raw["port"] = 8443
                device = Device(**raw)
            _validate_device(device)
            device = _resolve_device_paths(device, config_path)
            device = _sync_active_interface(device)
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
    remote_channels = {}
    for device in devices:
        if not device.enabled:
            continue
        for interface in configured_interfaces(device):
            if not interface.enabled:
                continue
            if not interface.address or interface.address == "SET_LOCALLY":
                continue
            if interface.transport == "modbus_rtu":
                key = (device.id, canonical_serial_path(interface.address))
                if key[1] in rtu_channels:
                    invalid.extend(((device.id, "Duplicate physical communication channel"),
                                    (rtu_channels[key[1]], "Duplicate physical communication channel")))
                else:
                    rtu_channels[key[1]] = device.id
                continue
            if interface.transport == "remote_rtu":
                key = (str(interface.address).strip().lower(),
                       interface.port, interface.gateway_channel)
                if key in remote_channels:
                    invalid.extend(((device.id, "Duplicate physical communication channel"),
                                    (remote_channels[key], "Duplicate physical communication channel")))
                else:
                    remote_channels[key] = device.id
                continue
            channel = (str(interface.address).strip().lower(), interface.port)
            if channel in channels:
                invalid.extend(((device.id, "Duplicate physical communication channel"),
                                (channels[channel], "Duplicate physical communication channel")))
            else:
                channels[channel] = device.id
            if interface.transport == "solarman_v5":
                seen = interface.logger_serial
                if seen in serials:
                    invalid.extend(((device.id, "Duplicate physical communication channel"),
                                    (serials[seen], "Duplicate physical communication channel")))
                else:
                    serials[seen] = device.id
    unsafe = {name for name, _ in invalid}
    retention_hours = parse_retention_hours(data.get("retention_hours"))
    system_log_max_size_mb = parse_system_log_max_size_mb(
        data.get("system_log_max_size_mb", 50))
    shared_snapshot_persist = _boolean(
        data.get("shared_snapshot_persist_history", False),
        "shared_snapshot_persist_history")
    return Settings(str(resolved_database),
                     str(resolve_config_path(config_path, catalogue_raw)),
                     tuple(d for d in devices if d.id not in unsafe),
                     tuple(dict.fromkeys(invalid)),
                     str(resolved_meter_database) if resolved_meter_database is not None else None,
                     str(resolve_config_path(config_path, meter_registry_raw))
                     if meter_registry_raw is not None else None,
                     retention_hours,
                     system_log_max_size_mb,
                     shared_snapshot_persist)


def get_device(settings: Settings, device_id: str) -> Device:
    for device in settings.devices:
        if device.id == device_id:
            return device
    raise KeyError(f"Unknown device ID: {device_id}")
