"""Strict, human-readable TOML configuration for the shadow EMS controller.

The controller is read-only and shadow-only by construction: this schema has
no command credential, no write scope, no register-write option and no
auto-correction setting.  Loading or validating configuration never opens a
network socket, gateway connection or serial device.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import tomllib
from typing import Any, Mapping

from ..devices import expand_portable_path, resolve_config_path
from ..transport.channel import is_loopback_host
from .emonio import EMONIO_REGISTER_MAP_ID

FIXED_PASSIVE_PROFILE = "fixed_passive"
FIXED_PASSIVE = {
    "mode": 3,
    "gdes_w": 0,
    "blo_w": 100,
    "bup_w": 400,
    "timeout_s": 0,
    "timeout_action": 0,
}
EXECUTION_MODE_PERMANENT = "permanent_autonomous"
EXECUTION_MODE_SUPERVISED = "supervised_commissioning"
EXECUTION_MODES = (EXECUTION_MODE_PERMANENT, EXECUTION_MODE_SUPERVISED)
DEFAULT_CONTROLLER_ID = "inverter_home"
SUPPORTED_CONTROLLER_DEVICES = {
    "inverter_home": {
        "firmware": "V120005",
        "protocol_version": "01.36",
    },
    "inverter_lab": {
        "firmware": "V112351",
        "protocol_version": "01.08",
    },
}
DEFAULT_GATEWAY_CHANNEL = "inverter_1"
DEFAULT_SLAVE_ID = 1


def controller_device_identity(device_id: str) -> dict[str, str]:
    """Return the reviewed firmware/protocol identity for a supported device."""
    identity = SUPPORTED_CONTROLLER_DEVICES.get(device_id)
    if identity is None:
        raise ControllerConfigError(
            "Unsupported EMS controller device_id " + repr(device_id) +
            "; supported: " + ", ".join(sorted(SUPPORTED_CONTROLLER_DEVICES)))
    return dict(identity)


class ControllerConfigError(ValueError):
    """Invalid or unsafe controller configuration."""


def _finite(value: Any, name: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ControllerConfigError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ControllerConfigError(f"{name} must be finite")
    if minimum is not None and number < minimum:
        raise ControllerConfigError(f"{name} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise ControllerConfigError(f"{name} must be <= {maximum}")
    return number


def _integer(value: Any, name: str, *, minimum: int | None = None,
             maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ControllerConfigError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ControllerConfigError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ControllerConfigError(f"{name} must be <= {maximum}")
    return value


def _string(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ControllerConfigError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ControllerConfigError(f"{name} must be non-empty")
    return value.strip() if not allow_empty else value


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ControllerConfigError(f"{name} must be a boolean")
    return value


def _reject_unknown(table: Mapping[str, Any], allowed: set[str],
                    name: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ControllerConfigError(
            f"{name} has unsupported field(s): " + ", ".join(unknown))


def _table(data: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, Mapping):
        raise ControllerConfigError(f"[{name}] must be a TOML table")
    return value


@dataclass(frozen=True)
class GatewayEndpointConfig:
    address: str = "127.0.0.1"
    port: int = 8080
    channel: str = DEFAULT_GATEWAY_CHANNEL
    slave_id: int = DEFAULT_SLAVE_ID
    token_file: str = "/etc/ari-sofar-gateway/token"
    use_tls: bool = False
    ca_file: str | None = None
    network_timeout_s: float = 4.0

    def public_dict(self) -> dict[str, Any]:
        return {
            "address": self.address, "port": self.port, "channel": self.channel,
            "slave_id": self.slave_id, "use_tls": self.use_tls,
            "ca_file": self.ca_file,
            "network_timeout_s": self.network_timeout_s,
            "credential": "owner_only_read_token_file",
            "write_capability": False,
        }


@dataclass(frozen=True)
class SnapshotSourceConfig:
    address: str = "127.0.0.1"
    port: int = 18082
    token_file: str = "~/.config/ari-sofar-local-acquisition/api.token"
    use_tls: bool = False
    ca_file: str | None = None
    network_timeout_s: float = 4.0

    def public_dict(self) -> dict[str, Any]:
        return {
            "address": self.address, "port": self.port,
            "use_tls": self.use_tls, "ca_file": self.ca_file,
            "network_timeout_s": self.network_timeout_s,
            "credential": "owner_only_snapshot_token_file",
            "write_capability": False,
        }


@dataclass(frozen=True)
class EmonioMeasurementConfig:
    """Optional single read-only Emonio P3 Modbus/TCP measurement source."""
    enabled: bool = False
    id: str = "emonio_p3"
    address: str = ""
    port: int = 502
    unit_id: int = 1
    poll_interval_s: float = 2.0
    timeout_s: float = 1.0
    max_age_s: float = 6.0
    reconnect_backoff_s: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)
    register_map: str = EMONIO_REGISTER_MAP_ID
    firmware_version: str = "unknown"
    measurement_point: str = "unspecified"
    phase_mapping: str = "unspecified"
    sign_convention: str = "meter_native"

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "id": self.id,
            "address": self.address or None,
            "port": self.port,
            "unit_id": self.unit_id,
            "poll_interval_s": self.poll_interval_s,
            "timeout_s": self.timeout_s,
            "max_age_s": self.max_age_s,
            "reconnect_backoff_s": list(self.reconnect_backoff_s),
            "register_map": self.register_map,
            "firmware_version": self.firmware_version,
            "measurement_point": self.measurement_point,
            "phase_mapping": self.phase_mapping,
            "sign_convention": self.sign_convention,
            "transport": "modbus_tcp_fc03",
            "read_only": True,
            "write_capability": False,
            "single_assigned_device": True,
        }


@dataclass(frozen=True)
class ApiConfig:
    enabled: bool = False
    bind_address: str = "127.0.0.1"
    port: int = 18090
    token_file: str = "~/.config/ari-sofar-ems-controller/api.token"
    configuration_token_file: str | None = None

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled, "bind_address": self.bind_address,
            "port": self.port, "authentication": "bearer_owner_only_token",
            "loopback_only": True,
            "configuration_endpoint": "/v1/configuration",
            "configuration_authentication": (
                "separate_owner_only_token"
                if self.configuration_token_file else "not_configured"),
        }


@dataclass(frozen=True)
class EventLogConfig:
    max_bytes: int = 8 * 1024 * 1024
    max_files: int = 8
    fsync: bool = True


@dataclass(frozen=True)
class ExecutionConfig:
    """Explicitly opt-in autonomous execution configuration (disabled default).

    Even when enabled, execution remains fail-closed until a separate
    owner-only autonomous authorization file with resolved commissioning gates
    is present and valid.  No command token or write path is opened by merely
    loading configuration or status.
    """
    enabled: bool = False
    mode: str = EXECUTION_MODE_PERMANENT
    authorization_file: str | None = None
    write_token_file: str | None = None
    ownership_address: str = "127.0.0.1"
    ownership_port: int = 18082
    ownership_token_file: str | None = None
    ownership_ttl_s: float = 30.0
    write_cooldown_s: float = 30.0
    max_writes_per_boot: int = 8
    restoration_write_reserve: int | None = None
    write_management_mode: str = "per_boot_legacy"
    write_window_s: float = 3600.0
    max_normal_writes_per_window: int = 60
    verify_interval_s: float = 10.0
    recovery_retry_interval_s: float = 10.0
    recovery_grace_s: float = 35.0
    startup_preflight_timeout_s: float = 60.0
    communication_loss_limit: int = 3

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.authorization_file and
                    self.write_token_file and self.ownership_token_file)

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "supervised_commissioning": (
                self.mode == EXECUTION_MODE_SUPERVISED),
            "configured": self.configured,
            "authorization_file_configured": bool(self.authorization_file),
            "autonomous_write_credential_configured": bool(
                self.write_token_file),
            "ownership_endpoint": {
                "address": self.ownership_address,
                "port": self.ownership_port,
                "credential_configured": bool(self.ownership_token_file),
                "mode": "autonomous_control",
            },
            "ownership_ttl_s": self.ownership_ttl_s,
            "write_cooldown_s": self.write_cooldown_s,
            "max_writes_per_boot": self.max_writes_per_boot,
            "restoration_write_reserve": self.restoration_write_reserve,
            "write_management_mode": self.write_management_mode,
            "write_window_s": self.write_window_s,
            "max_normal_writes_per_window":
                self.max_normal_writes_per_window,
            "verify_interval_s": self.verify_interval_s,
            "recovery_retry_interval_s": self.recovery_retry_interval_s,
            "recovery_grace_s": self.recovery_grace_s,
            "startup_preflight_timeout_s": self.startup_preflight_timeout_s,
            "communication_loss_limit": self.communication_loss_limit,
            "requires_separate_authorization": True,
            "unattended_enabled_by_default": False,
        }


@dataclass(frozen=True)
class EmsControllerConfig:
    enabled: bool
    device_id: str
    profile: str
    desired: dict[str, int]
    gateway: GatewayEndpointConfig
    api: ApiConfig
    state_dir: str
    poll_interval_s: float = 5.0
    freshness_max_age_s: float = 15.0
    mask_refresh_s: float = 300.0
    mask_max_age_s: float = 360.0
    comm_backoff_s: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0)
    state_persist_interval_s: float = 60.0
    event_log: EventLogConfig = field(default_factory=EventLogConfig)
    source: str = "gateway"
    snapshot: SnapshotSourceConfig | None = None
    measurement_emonio: EmonioMeasurementConfig | None = None
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    config_path: str | None = None
    config_digest: str | None = None

    @property
    def state_path(self) -> Path:
        return expand_portable_path(self.state_dir) / "state.json"

    @property
    def events_dir(self) -> Path:
        return expand_portable_path(self.state_dir) / "events"

    @property
    def resolved_api_token_file(self) -> str:
        return str(expand_portable_path(self.api.token_file))

    @property
    def resolved_configuration_token_file(self) -> str | None:
        if self.api.configuration_token_file is None:
            return None
        return str(expand_portable_path(self.api.configuration_token_file))

    @property
    def resolved_authorization_file(self) -> str | None:
        if self.execution.authorization_file is None:
            return None
        return str(expand_portable_path(self.execution.authorization_file))

    @property
    def resolved_write_token_file(self) -> str | None:
        if self.execution.write_token_file is None:
            return None
        return str(expand_portable_path(self.execution.write_token_file))

    @property
    def resolved_ownership_token_file(self) -> str | None:
        if self.execution.ownership_token_file is None:
            return None
        return str(expand_portable_path(self.execution.ownership_token_file))

    def public_dict(self) -> dict[str, Any]:
        write_configured = bool(self.execution.configured)
        return {
            "enabled": self.enabled,
            "device_id": self.device_id,
            "profile": self.profile,
            "desired": dict(self.desired),
            "poll_interval_s": self.poll_interval_s,
            "freshness_max_age_s": self.freshness_max_age_s,
            "mask_refresh_s": self.mask_refresh_s,
            "mask_max_age_s": self.mask_max_age_s,
            "comm_backoff_s": list(self.comm_backoff_s),
            "state_persist_interval_s": self.state_persist_interval_s,
            "state_dir": str(expand_portable_path(self.state_dir)),
            "source": self.source,
            "gateway": self.gateway.public_dict(),
            "snapshot": (self.snapshot.public_dict()
                         if self.snapshot is not None else None),
            "measurement": {
                "emonio": (self.measurement_emonio.public_dict()
                           if self.measurement_emonio is not None else None),
            },
            "api": self.api.public_dict(),
            "configuration_endpoint": "/v1/configuration",
            "configuration_endpoint_authentication": (
                "separate_owner_only_token"
                if self.api.configuration_token_file else "not_configured"),
            "event_log": {
                "max_bytes": self.event_log.max_bytes,
                "max_files": self.event_log.max_files,
                "fsync": self.event_log.fsync,
            },
            "execution": self.execution.public_dict(),
            "shadow_only": not write_configured,
            "physical_write_capability": write_configured,
            "command_credentials_configured": bool(
                self.execution.enabled and self.execution.write_token_file),
        }


def default_config() -> EmsControllerConfig:
    return EmsControllerConfig(
        enabled=False,
        device_id=DEFAULT_CONTROLLER_ID,
        profile=FIXED_PASSIVE_PROFILE,
        desired=dict(FIXED_PASSIVE),
        gateway=GatewayEndpointConfig(),
        api=ApiConfig(),
        state_dir="~/.local/state/ari-sofar-ems-controller",
    )


def _load_desired(data: Mapping[str, Any]) -> dict[str, int]:
    desired = _table(data, "desired")
    _reject_unknown(desired, set(FIXED_PASSIVE), "desired")
    values = {key: desired.get(key, default)
              for key, default in FIXED_PASSIVE.items()}
    try:
        from .desired import validate_desired_payload
        return validate_desired_payload(values)
    except Exception as exc:
        raise ControllerConfigError(
            f"desired profile is invalid: {exc}") from exc


def _load_gateway(data: Mapping[str, Any], config_path: Path) -> GatewayEndpointConfig:
    raw = _table(data, "gateway")
    _reject_unknown(raw, {
        "address", "port", "channel", "slave_id", "token_file",
        "use_tls", "ca_file", "network_timeout_s"}, "gateway")
    address = _string(raw.get("address", "127.0.0.1"), "gateway.address")
    port = _integer(raw.get("port", 8080), "gateway.port", minimum=1,
                    maximum=65535)
    channel = _string(raw.get("channel", DEFAULT_GATEWAY_CHANNEL),
                      "gateway.channel")
    slave_id = _integer(raw.get("slave_id", DEFAULT_SLAVE_ID),
                        "gateway.slave_id", minimum=1, maximum=247)
    token_file = _string(raw.get("token_file", "/etc/ari-sofar-gateway/token"),
                         "gateway.token_file")
    use_tls = _boolean(raw.get("use_tls", False), "gateway.use_tls")
    ca_file = raw.get("ca_file")
    if ca_file is not None:
        ca_file = _string(ca_file, "gateway.ca_file")
    token_file = str(resolve_config_path(config_path, token_file))
    if ca_file is not None:
        ca_file = str(resolve_config_path(config_path, ca_file))
    if use_tls and not ca_file:
        raise ControllerConfigError(
            "gateway.ca_file is required when gateway.use_tls is true")
    if not use_tls and not is_loopback_host(address):
        raise ControllerConfigError(
            "Plaintext gateway HTTP is permitted only on a loopback address; "
            "use TLS for a non-loopback gateway")
    timeout = _finite(raw.get("network_timeout_s", 4.0),
                      "gateway.network_timeout_s", minimum=0.1, maximum=60.0)
    return GatewayEndpointConfig(
        address=address, port=port, channel=channel, slave_id=slave_id,
        token_file=token_file, use_tls=use_tls, ca_file=ca_file,
        network_timeout_s=timeout)


def _load_snapshot_source(data: Mapping[str, Any], config_path: Path) -> SnapshotSourceConfig:
    raw = _table(data, "snapshot")
    _reject_unknown(raw, {
        "address", "port", "token_file", "use_tls", "ca_file",
        "network_timeout_s"}, "snapshot")
    address = _string(raw.get("address", "127.0.0.1"), "snapshot.address")
    port = _integer(raw.get("port", 18082), "snapshot.port", minimum=1,
                    maximum=65535)
    token_file = _string(
        raw.get("token_file", "~/.config/ari-sofar-local-acquisition/api.token"),
        "snapshot.token_file")
    use_tls = _boolean(raw.get("use_tls", False), "snapshot.use_tls")
    ca_file = raw.get("ca_file")
    if ca_file is not None:
        ca_file = _string(ca_file, "snapshot.ca_file")
    token_file = str(resolve_config_path(config_path, token_file))
    if ca_file is not None:
        ca_file = str(resolve_config_path(config_path, ca_file))
    if use_tls and not ca_file:
        raise ControllerConfigError(
            "snapshot.ca_file is required when snapshot.use_tls is true")
    if not use_tls and not is_loopback_host(address):
        raise ControllerConfigError(
            "Plaintext snapshot HTTP is permitted only on a loopback address; "
            "use TLS for a non-loopback snapshot endpoint")
    timeout = _finite(raw.get("network_timeout_s", 4.0),
                      "snapshot.network_timeout_s", minimum=0.1, maximum=60.0)
    return SnapshotSourceConfig(
        address=address, port=port, token_file=token_file, use_tls=use_tls,
        ca_file=ca_file, network_timeout_s=timeout)


def _load_emonio_measurement(
        data: Mapping[str, Any]) -> EmonioMeasurementConfig | None:
    if "measurement" not in data:
        return None
    measurement = _table(data, "measurement")
    _reject_unknown(measurement, {"emonio"}, "measurement")
    if "emonio" not in measurement:
        raise ControllerConfigError(
            "measurement must contain an [measurement.emonio] table")
    raw = measurement["emonio"]
    if not isinstance(raw, Mapping):
        raise ControllerConfigError(
            "measurement.emonio must be a TOML table")
    _reject_unknown(raw, {
        "enabled", "id", "address", "port", "unit_id", "poll_interval_s",
        "timeout_s", "max_age_s", "reconnect_backoff_s", "register_map",
        "firmware_version", "measurement_point", "phase_mapping",
        "sign_convention"}, "measurement.emonio")
    enabled = _boolean(raw.get("enabled", False),
                       "measurement.emonio.enabled")
    device_id = _string(raw.get("id", "emonio_p3"),
                        "measurement.emonio.id")
    address = _string(raw.get("address", ""),
                      "measurement.emonio.address", allow_empty=True)
    if enabled and not address.strip():
        raise ControllerConfigError(
            "measurement.emonio.address is required when enabled is true")
    port = _integer(raw.get("port", 502), "measurement.emonio.port",
                    minimum=1, maximum=65535)
    unit_id = _integer(raw.get("unit_id", 1), "measurement.emonio.unit_id",
                       minimum=0, maximum=255)
    poll = _finite(raw.get("poll_interval_s", 2.0),
                   "measurement.emonio.poll_interval_s",
                   minimum=0.25, maximum=3600.0)
    timeout = _finite(raw.get("timeout_s", 1.0),
                      "measurement.emonio.timeout_s",
                      minimum=0.05, maximum=60.0)
    if timeout > poll:
        raise ControllerConfigError(
            "measurement.emonio.timeout_s must be <= poll_interval_s")
    max_age = _finite(raw.get("max_age_s", max(6.0, poll * 3.0)),
                      "measurement.emonio.max_age_s",
                      minimum=poll, maximum=7200.0)
    raw_backoff = raw.get("reconnect_backoff_s",
                          [1.0, 2.0, 5.0, 10.0, 30.0])
    if not isinstance(raw_backoff, list) or not raw_backoff or \
            len(raw_backoff) > 8:
        raise ControllerConfigError(
            "measurement.emonio.reconnect_backoff_s must be a non-empty "
            "list of at most 8 values")
    backoff = tuple(
        _finite(item, f"measurement.emonio.reconnect_backoff_s[{index}]",
                minimum=0.05, maximum=300.0)
        for index, item in enumerate(raw_backoff))
    register_map = _string(raw.get("register_map", EMONIO_REGISTER_MAP_ID),
                           "measurement.emonio.register_map")
    if register_map != EMONIO_REGISTER_MAP_ID:
        raise ControllerConfigError(
            "measurement.emonio.register_map must be "
            f"{EMONIO_REGISTER_MAP_ID!r}")
    firmware_version = _string(
        raw.get("firmware_version", "unknown"),
        "measurement.emonio.firmware_version")
    measurement_point = _string(
        raw.get("measurement_point", "unspecified"),
        "measurement.emonio.measurement_point")
    phase_mapping = _string(
        raw.get("phase_mapping", "unspecified"),
        "measurement.emonio.phase_mapping")
    sign_convention = _string(
        raw.get("sign_convention", "meter_native"),
        "measurement.emonio.sign_convention")
    if sign_convention != "meter_native":
        raise ControllerConfigError(
            "measurement.emonio.sign_convention must be 'meter_native'; "
            "meter-reported signs are preserved without automatic inversion")
    return EmonioMeasurementConfig(
        enabled=enabled, id=device_id, address=address.strip(), port=port,
        unit_id=unit_id, poll_interval_s=poll, timeout_s=timeout,
        max_age_s=max_age, reconnect_backoff_s=backoff,
        register_map=register_map, firmware_version=firmware_version,
        measurement_point=measurement_point, phase_mapping=phase_mapping,
        sign_convention=sign_convention)


def _load_api(data: Mapping[str, Any], config_path: Path) -> ApiConfig:
    raw = _table(data, "api")
    _reject_unknown(raw, {"enabled", "bind_address", "port", "token_file",
                          "configuration_token_file"}, "api")
    enabled = _boolean(raw.get("enabled", False), "api.enabled")
    bind_address = _string(raw.get("bind_address", "127.0.0.1"),
                           "api.bind_address")
    if not is_loopback_host(bind_address):
        raise ControllerConfigError(
            "api.bind_address must be a loopback address; the shadow status "
            "API is loopback-only")
    port = _integer(raw.get("port", 18090), "api.port", minimum=1,
                    maximum=65535)
    token_file = _string(
        raw.get("token_file", "~/.config/ari-sofar-ems-controller/api.token"),
        "api.token_file")
    config_token_file = raw.get("configuration_token_file")
    if config_token_file is not None:
        config_token_file = _string(config_token_file,
                                    "api.configuration_token_file")
    token_file = str(resolve_config_path(config_path, token_file))
    if config_token_file is not None:
        config_token_file = str(resolve_config_path(config_path,
                                                    config_token_file))
    return ApiConfig(enabled=enabled, bind_address=bind_address, port=port,
                     token_file=token_file,
                     configuration_token_file=config_token_file)


def _load_event_log(data: Mapping[str, Any]) -> EventLogConfig:
    raw = _table(data, "event_log")
    _reject_unknown(raw, {"max_bytes", "max_files", "fsync"}, "event_log")
    max_bytes = _integer(raw.get("max_bytes", 8 * 1024 * 1024),
                         "event_log.max_bytes", minimum=256,
                         maximum=256 * 1024 * 1024)
    max_files = _integer(raw.get("max_files", 8), "event_log.max_files",
                         minimum=1, maximum=64)
    fsync = _boolean(raw.get("fsync", True), "event_log.fsync")
    return EventLogConfig(max_bytes=max_bytes, max_files=max_files, fsync=fsync)


def _load_backoff(value: Any) -> tuple[float, ...]:
    if value is None:
        return (1.0, 2.0, 5.0, 10.0, 30.0)
    if not isinstance(value, list) or not value or len(value) > 8:
        raise ControllerConfigError(
            "comm_backoff_s must be a non-empty list of at most 8 values")
    result = tuple(
        _finite(item, f"comm_backoff_s[{index}]", minimum=0.1, maximum=300.0)
        for index, item in enumerate(value))
    return result


def _load_execution(data: Mapping[str, Any], config_path: Path) -> ExecutionConfig:
    raw = _table(data, "execution")
    _reject_unknown(raw, {
        "enabled", "mode", "authorization_file", "write_token_file",
        "ownership_address", "ownership_port", "ownership_token_file",
        "ownership_ttl_s", "write_cooldown_s", "max_writes_per_boot",
        "restoration_write_reserve",
        "write_management_mode", "write_window_s",
        "max_normal_writes_per_window",
        "verify_interval_s", "recovery_retry_interval_s", "recovery_grace_s",
        "startup_preflight_timeout_s", "communication_loss_limit"}, "execution")
    enabled = _boolean(raw.get("enabled", False), "execution.enabled")
    mode = _string(raw.get("mode", EXECUTION_MODE_PERMANENT),
                   "execution.mode")
    if mode not in EXECUTION_MODES:
        raise ControllerConfigError(
            "execution.mode must be 'permanent_autonomous' or "
            "'supervised_commissioning'")
    authorization_file = raw.get("authorization_file")
    write_token_file = raw.get("write_token_file")
    ownership_token_file = raw.get("ownership_token_file")
    resolved_execution = {}
    for key, value in (("authorization_file", authorization_file),
                       ("write_token_file", write_token_file),
                       ("ownership_token_file", ownership_token_file)):
        if value is not None:
            _string(value, f"execution.{key}")
            resolved_execution[key] = str(resolve_config_path(config_path,
                                                              value))
    authorization_file = resolved_execution.get("authorization_file")
    write_token_file = resolved_execution.get("write_token_file")
    ownership_token_file = resolved_execution.get("ownership_token_file")
    ownership_address = _string(
        raw.get("ownership_address", "127.0.0.1"),
        "execution.ownership_address")
    if not is_loopback_host(ownership_address):
        raise ControllerConfigError(
            "execution.ownership_address must be loopback (local owner API)")
    ownership_port = _integer(
        raw.get("ownership_port", 18082), "execution.ownership_port",
        minimum=1, maximum=65535)
    ownership_ttl = _finite(
        raw.get("ownership_ttl_s", 30.0), "execution.ownership_ttl_s",
        minimum=2.0, maximum=3600.0)
    cooldown = _finite(
        raw.get("write_cooldown_s", 30.0), "execution.write_cooldown_s",
        minimum=0.0, maximum=3600.0)
    max_writes = _integer(
        raw.get("max_writes_per_boot", 8), "execution.max_writes_per_boot",
        minimum=1, maximum=256)
    restoration_reserve = (
        _integer(raw.get("restoration_write_reserve"),
                 "execution.restoration_write_reserve", minimum=1,
                 maximum=max_writes)
        if "restoration_write_reserve" in raw else None)
    if "write_management_mode" in raw:
        write_management_mode = _string(
            raw.get("write_management_mode"),
            "execution.write_management_mode")
    else:
        # Legacy per-boot cap remains the fail-closed default unless the
        # owner explicitly selects the reviewed rolling-window model.
        write_management_mode = "per_boot_legacy"
    if write_management_mode not in ("rolling_window", "per_boot_legacy"):
        raise ControllerConfigError(
            "execution.write_management_mode must be 'rolling_window' or "
            "'per_boot_legacy'")
    write_window = _finite(
        raw.get("write_window_s", 3600.0), "execution.write_window_s",
        minimum=60.0, maximum=86400.0)
    max_normal_window = _integer(
        raw.get("max_normal_writes_per_window", 60),
        "execution.max_normal_writes_per_window", minimum=1, maximum=240)
    verify = _finite(
        raw.get("verify_interval_s", 10.0), "execution.verify_interval_s",
        minimum=1.0, maximum=3600.0)
    recovery_retry = _finite(
        raw.get("recovery_retry_interval_s", 10.0),
        "execution.recovery_retry_interval_s",
        minimum=1.0, maximum=3600.0)
    recovery_grace = _finite(
        raw.get("recovery_grace_s", 35.0), "execution.recovery_grace_s",
        minimum=0.0, maximum=3600.0)
    preflight = _finite(
        raw.get("startup_preflight_timeout_s", 60.0),
        "execution.startup_preflight_timeout_s", minimum=1.0, maximum=600.0)
    comm_limit = _integer(
        raw.get("communication_loss_limit", 3),
        "execution.communication_loss_limit", minimum=1, maximum=20)
    if enabled and not (authorization_file and write_token_file and
                        ownership_token_file):
        raise ControllerConfigError(
            "execution.enabled requires authorization_file, write_token_file "
            "and ownership_token_file; no incomplete write configuration is "
            "accepted")
    return ExecutionConfig(
        enabled=enabled, mode=mode, authorization_file=authorization_file,
        write_token_file=write_token_file,
        ownership_address=ownership_address, ownership_port=ownership_port,
        ownership_token_file=ownership_token_file,
        ownership_ttl_s=ownership_ttl, write_cooldown_s=cooldown,
        max_writes_per_boot=max_writes,
        restoration_write_reserve=restoration_reserve,
        write_management_mode=write_management_mode,
        write_window_s=write_window,
        max_normal_writes_per_window=max_normal_window,
        verify_interval_s=verify,
        recovery_retry_interval_s=recovery_retry,
        recovery_grace_s=recovery_grace,
        startup_preflight_timeout_s=preflight,
        communication_loss_limit=comm_limit)


def load_controller_config(path: str | Path) -> EmsControllerConfig:
    """Load and validate a shadow controller TOML configuration."""
    config_path = expand_portable_path(path).resolve()
    try:
        raw_bytes = config_path.read_bytes()
    except OSError as exc:
        raise ControllerConfigError(
            f"Cannot read controller configuration {config_path}: {exc}") from exc
    try:
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ControllerConfigError(
            f"Invalid controller TOML configuration: {exc}") from exc
    if not isinstance(data, dict):
        raise ControllerConfigError("Controller configuration must be a TOML table")
    _reject_unknown(data, {
        "enabled", "device_id", "profile", "desired", "gateway", "api",
        "state_dir", "source", "snapshot", "measurement", "execution",
        "poll_interval_s", "freshness_max_age_s", "mask_refresh_s",
        "mask_max_age_s", "comm_backoff_s", "state_persist_interval_s",
        "event_log"}, "controller configuration")
    enabled = _boolean(data.get("enabled", False), "enabled")
    source = _string(data.get("source", "gateway"), "source")
    if source not in ("gateway", "snapshot"):
        raise ControllerConfigError(
            "source must be 'gateway' (direct rollback) or 'snapshot' "
            "(local acquisition shared snapshot)")
    device_id = _string(data.get("device_id", DEFAULT_CONTROLLER_ID),
                        "device_id")
    if device_id not in SUPPORTED_CONTROLLER_DEVICES:
        raise ControllerConfigError(
            "Unsupported EMS controller device_id " + repr(device_id) +
            "; supported: " + ", ".join(sorted(SUPPORTED_CONTROLLER_DEVICES)))
    profile = _string(data.get("profile", FIXED_PASSIVE_PROFILE), "profile")
    if profile != FIXED_PASSIVE_PROFILE:
        raise ControllerConfigError(
            f"Unsupported profile {profile!r}; only fixed_passive is supported")
    desired = _load_desired(data)
    gateway = _load_gateway(data, config_path)
    snapshot = (_load_snapshot_source(data, config_path)
                if "snapshot" in data else None)
    if source == "snapshot" and snapshot is None:
        token_file = str(resolve_config_path(
            config_path,
            "~/.config/ari-sofar-local-acquisition/api.token"))
        snapshot = SnapshotSourceConfig(token_file=token_file)
    if source == "gateway" and snapshot is not None:
        raise ControllerConfigError(
            "Remove [snapshot] or set source='snapshot'; direct gateway "
            "rollback keeps source='gateway' explicitly")
    api = _load_api(data, config_path)
    measurement_emonio = _load_emonio_measurement(data)
    state_dir = str(resolve_config_path(
        config_path,
        _string(data.get("state_dir",
                         "~/.local/state/ari-sofar-ems-controller"),
                "state_dir")))
    poll = _finite(data.get("poll_interval_s", 5.0), "poll_interval_s",
                   minimum=1.0, maximum=3600.0)
    freshness = _finite(data.get("freshness_max_age_s", 15.0),
                        "freshness_max_age_s", minimum=1.0, maximum=3600.0)
    if freshness < poll:
        raise ControllerConfigError(
            "freshness_max_age_s must be >= poll_interval_s")
    mask_refresh = _finite(data.get("mask_refresh_s", 300.0),
                           "mask_refresh_s", minimum=10.0, maximum=86400.0)
    mask_max = _finite(data.get("mask_max_age_s", max(360.0, mask_refresh * 1.2)),
                       "mask_max_age_s", minimum=mask_refresh,
                       maximum=172800.0)
    persist = _finite(data.get("state_persist_interval_s", 60.0),
                      "state_persist_interval_s", minimum=1.0,
                      maximum=86400.0)
    backoff = _load_backoff(data.get("comm_backoff_s"))
    execution = _load_execution(data, config_path)
    event_log = _load_event_log(data)
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if source == "snapshot":
        from ..transport.channel import is_loopback_host as _loop
        if snapshot is not None and not snapshot.use_tls and \
                not _loop(snapshot.address):
            raise ControllerConfigError(
                "Plaintext snapshot HTTP is permitted only on loopback")
    return EmsControllerConfig(
        enabled=enabled, device_id=device_id, profile=profile,
        desired=desired, gateway=gateway, api=api, state_dir=state_dir,
        source=source, snapshot=snapshot,
        measurement_emonio=measurement_emonio, execution=execution,
        poll_interval_s=poll, freshness_max_age_s=freshness,
        mask_refresh_s=mask_refresh, mask_max_age_s=mask_max,
        comm_backoff_s=backoff, state_persist_interval_s=persist,
        event_log=event_log, config_path=str(config_path),
        config_digest=digest)
