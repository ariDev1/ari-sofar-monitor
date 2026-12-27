"""Single authoritative transport construction boundary.

Only transports with implemented, reviewed adapters are registered. Modbus TCP
remains explicitly unsupported and is distinct from native RTU and the
authenticated ARI remote RTU gateway protocol.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable

from .base import RegisterTransport
from .channel import is_loopback_host
from .errors import TransportConfigurationError, UnsupportedTransportError

SUPPORTED_TRANSPORT_IDS: tuple[str, ...] = (
    "solarman_v5", "modbus_rtu", "remote_rtu")
# Opt-in read-only monitor source transport added by Phase 3B; it is kept
# separate from the historical device transport list so existing contracts
# and direct-gateway rollback remain unchanged.
MONITOR_SHARED_TRANSPORT_ID = "shared_snapshot"
ALL_TRANSPORT_IDS: tuple[str, ...] = SUPPORTED_TRANSPORT_IDS + (
    MONITOR_SHARED_TRANSPORT_ID,)

DEFAULT_REMOTE_PORT = 8443
DEFAULT_REMOTE_NETWORK_TIMEOUT_S = 4.0
DEFAULT_SHARED_SNAPSHOT_PORT = 18082


@dataclass(frozen=True)
class TransportBuilder:
    identifier: str
    build: Callable[[Any, float], RegisterTransport]
    validate: Callable[[Any], None]


def _validate_solarman_fields(device: Any, *, require_endpoint: bool = True) -> None:
    if not isinstance(device.transport, str) or device.transport != "solarman_v5":
        raise UnsupportedTransportError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(ALL_TRANSPORT_IDS))
    if not isinstance(device.address, str):
        raise TransportConfigurationError("address must be a string")
    if require_endpoint and not device.address.strip():
        raise TransportConfigurationError("address must be a non-empty string")
    if device.address == "SET_LOCALLY" and require_endpoint:
        identifier = getattr(device, "id", "device")
        raise TransportConfigurationError(
            f"Set a reachable logger address for {identifier} in your local config.toml")
    if (isinstance(device.port, bool) or not isinstance(device.port, int)
            or not 1 <= device.port <= 65535):
        raise TransportConfigurationError("port must be 1..65535")
    if (isinstance(device.logger_serial, bool)
            or not isinstance(device.logger_serial, int)
            or device.logger_serial < 0):
        raise TransportConfigurationError("logger_serial must be a non-negative integer")
    if (isinstance(device.slave_id, bool) or not isinstance(device.slave_id, int)
            or not 1 <= device.slave_id <= 247):
        raise TransportConfigurationError("slave_id must be 1..247")


def _validate_solarman(device: Any) -> None:
    _validate_solarman_fields(device, require_endpoint=True)


def _validate_rtu_fields(device: Any, *, require_endpoint: bool = True) -> None:
    if not isinstance(device.transport, str) or device.transport != "modbus_rtu":
        raise UnsupportedTransportError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(ALL_TRANSPORT_IDS))
    from .modbus_rtu import validate_rtu_parameters
    logger_serial = getattr(device, "logger_serial", 0)
    if logger_serial not in (0, None) and not isinstance(logger_serial, bool):
        raise TransportConfigurationError(
            "logger_serial is a SOLARMAN-only field and must be 0 or omitted "
            "for modbus_rtu")
    port = getattr(device, "port", None)
    if isinstance(port, int) and not isinstance(port, bool) and port != 8899:
        raise TransportConfigurationError(
            "port is a SOLARMAN-only TCP field and is not used by modbus_rtu")
    validate_rtu_parameters(
        address=getattr(device, "address", ""),
        slave_id=getattr(device, "slave_id", 1),
        serial_baud=getattr(device, "serial_baud", 9600),
        serial_bytesize=getattr(device, "serial_bytesize", 8),
        serial_parity=getattr(device, "serial_parity", "N"),
        serial_stopbits=getattr(device, "serial_stopbits", 1),
        serial_timeout_s=getattr(device, "serial_timeout_s", 1.0),
        serial_min_gap_ms=getattr(device, "serial_min_gap_ms", 20.0),
        serial_xonxoff=getattr(device, "serial_xonxoff", False),
        serial_rtscts=getattr(device, "serial_rtscts", False),
        serial_dsrdtr=getattr(device, "serial_dsrdtr", False),
        require_address=require_endpoint)


def _validate_rtu(device: Any) -> None:
    _validate_rtu_fields(device, require_endpoint=True)


def _validate_remote_fields(device: Any, *, require_endpoint: bool = True) -> None:
    if not isinstance(device.transport, str) or device.transport != "remote_rtu":
        raise UnsupportedTransportError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(ALL_TRANSPORT_IDS))
    address = getattr(device, "address", None)
    if not isinstance(address, str):
        raise TransportConfigurationError("address must be a string")
    if require_endpoint and not address.strip():
        raise TransportConfigurationError(
            "remote_rtu address must be a non-empty gateway host name or address")
    if address.strip() == "SET_LOCALLY" and require_endpoint:
        raise TransportConfigurationError(
            "remote_rtu address must identify the configured gateway endpoint")
    port = getattr(device, "port", None)
    if port is None:
        port = DEFAULT_REMOTE_PORT
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise TransportConfigurationError("port must be 1..65535")
    channel = getattr(device, "gateway_channel", None)
    if not isinstance(channel, str) or not channel.strip():
        if require_endpoint:
            raise TransportConfigurationError(
                "gateway_channel must be a non-empty gateway channel identifier")
    slave_id = getattr(device, "slave_id", 1)
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
            not 1 <= slave_id <= 247:
        raise TransportConfigurationError("slave_id must be 1..247")
    use_tls = getattr(device, "use_tls", True)
    if not isinstance(use_tls, bool):
        raise TransportConfigurationError("use_tls must be a boolean")
    if not use_tls and address.strip() and not is_loopback_host(address):
        raise TransportConfigurationError(
            "Plaintext HTTP remote_rtu is only permitted on a loopback gateway "
            "address for SSH tunnel mode; use TLS for non-loopback endpoints")
    token_file = getattr(device, "token_file", None)
    if token_file is not None:
        if not isinstance(token_file, str) or not token_file.strip():
            raise TransportConfigurationError(
                "token_file must be a non-empty credential file path")
    elif require_endpoint:
        raise TransportConfigurationError(
            "token_file is required for enabled remote_rtu interfaces "
            "(credentials must be stored outside tracked configuration)")
    ca_file = getattr(device, "ca_file", None)
    if ca_file is not None and (not isinstance(ca_file, str) or not ca_file.strip()):
        raise TransportConfigurationError(
            "ca_file must be a non-empty certificate file path")
    timeout_s = getattr(device, "network_timeout_s", DEFAULT_REMOTE_NETWORK_TIMEOUT_S)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or \
            not math.isfinite(timeout_s) or timeout_s <= 0 or timeout_s > 300:
        raise TransportConfigurationError(
            "network_timeout_s must be a positive finite number no greater than 300")


def _validate_remote(device: Any) -> None:
    _validate_remote_fields(device, require_endpoint=True)


def _validate_shared_snapshot_fields(device: Any, *,
                                     require_endpoint: bool = True) -> None:
    if not isinstance(device.transport, str) or \
            device.transport != "shared_snapshot":
        raise UnsupportedTransportError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(ALL_TRANSPORT_IDS))
    address = getattr(device, "address", None)
    if not isinstance(address, str):
        raise TransportConfigurationError("address must be a string")
    if require_endpoint and not address.strip():
        raise TransportConfigurationError(
            "shared_snapshot address must be a non-empty host/tunnel endpoint")
    if address.strip() == "SET_LOCALLY" and require_endpoint:
        raise TransportConfigurationError(
            "shared_snapshot address must identify the local snapshot endpoint")
    port = getattr(device, "port", None)
    if port is None:
        port = DEFAULT_SHARED_SNAPSHOT_PORT
    if isinstance(port, bool) or not isinstance(port, int) or \
            not 1 <= port <= 65535:
        raise TransportConfigurationError("port must be 1..65535")
    use_tls = getattr(device, "use_tls", False)
    if not isinstance(use_tls, bool):
        raise TransportConfigurationError("use_tls must be a boolean")
    if not use_tls and address.strip() and not is_loopback_host(address):
        raise TransportConfigurationError(
            "Plaintext shared_snapshot HTTP is permitted only on loopback; "
            "use TLS for non-loopback endpoints")
    token_file = getattr(device, "token_file", None)
    if token_file is not None:
        if not isinstance(token_file, str) or not token_file.strip():
            raise TransportConfigurationError(
                "token_file must be a non-empty credential file path")
    elif require_endpoint:
        raise TransportConfigurationError(
            "token_file is required for shared_snapshot interfaces")
    ca_file = getattr(device, "ca_file", None)
    if ca_file is not None and (not isinstance(ca_file, str) or not ca_file.strip()):
        raise TransportConfigurationError("ca_file must be a non-empty certificate file path")
    timeout_s = getattr(device, "network_timeout_s", DEFAULT_REMOTE_NETWORK_TIMEOUT_S)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or \
            not math.isfinite(timeout_s) or timeout_s <= 0 or timeout_s > 300:
        raise TransportConfigurationError(
            "network_timeout_s must be a positive finite number no greater than 300")


def _validate_shared_snapshot(device: Any) -> None:
    _validate_shared_snapshot_fields(device, require_endpoint=True)


def validate_transport_fields(device: Any) -> None:
    """Validate legacy flat transport-specific fields without opening hardware."""
    identifier = getattr(device, "transport", None)
    if identifier == "modbus_rtu":
        _validate_rtu_fields(device, require_endpoint=bool(getattr(device, "enabled", True)))
    elif identifier == "remote_rtu":
        _validate_remote_fields(device, require_endpoint=bool(getattr(device, "enabled", True)))
    elif identifier == "shared_snapshot":
        _validate_shared_snapshot_fields(
            device, require_endpoint=bool(getattr(device, "enabled", True)))


def validate_interface_fields(interface: Any, *, require_endpoint: bool = True) -> None:
    """Validate one configured interface statically (no hardware/network access)."""
    identifier = getattr(interface, "transport", None)
    if identifier == "solarman_v5":
        _validate_solarman_fields(interface, require_endpoint=require_endpoint)
    elif identifier == "modbus_rtu":
        _validate_rtu_fields(interface, require_endpoint=require_endpoint)
    elif identifier == "remote_rtu":
        _validate_remote_fields(interface, require_endpoint=require_endpoint)
    elif identifier == "shared_snapshot":
        _validate_shared_snapshot_fields(interface, require_endpoint=require_endpoint)
    else:
        raise UnsupportedTransportError(
            f"unsupported transport {identifier!r}; supported: "
            + ", ".join(ALL_TRANSPORT_IDS))


def _build_solarman(device: Any, socket_timeout: float) -> RegisterTransport:
    from .solarman_v5 import SolarmanV5Transport
    _validate_solarman(device)
    return SolarmanV5Transport(
        device.address, device.logger_serial, device.port,
        device.slave_id, socket_timeout=socket_timeout)


def _build_rtu(device: Any, _socket_timeout: float) -> RegisterTransport:
    from .modbus_rtu import ModbusRtuTransport
    _validate_rtu(device)
    return ModbusRtuTransport(
        device.address,
        slave_id=device.slave_id,
        serial_baud=device.serial_baud,
        serial_bytesize=device.serial_bytesize,
        serial_parity=device.serial_parity,
        serial_stopbits=device.serial_stopbits,
        serial_timeout_s=device.serial_timeout_s,
        serial_min_gap_ms=device.serial_min_gap_ms,
        serial_xonxoff=device.serial_xonxoff,
        serial_rtscts=device.serial_rtscts,
        serial_dsrdtr=device.serial_dsrdtr)


def _build_remote(device: Any, _socket_timeout: float) -> RegisterTransport:
    from .remote_rtu import RemoteRtuTransport
    _validate_remote(device)
    port = device.port if device.port is not None else DEFAULT_REMOTE_PORT
    timeout_s = getattr(device, "network_timeout_s",
                        DEFAULT_REMOTE_NETWORK_TIMEOUT_S)
    return RemoteRtuTransport(
        device.address, port=port,
        gateway_channel=device.gateway_channel,
        slave_id=device.slave_id,
        token_file=device.token_file,
        use_tls=device.use_tls,
        ca_file=device.ca_file,
        network_timeout_s=timeout_s)


def _build_shared_snapshot(device: Any, _socket_timeout: float) -> RegisterTransport:
    from .shared_snapshot import SharedSnapshotTransport
    _validate_shared_snapshot(device)
    expected_device_id = getattr(device, "id", None)
    if not isinstance(expected_device_id, str) or not expected_device_id.strip():
        raise TransportConfigurationError(
            "shared_snapshot requires a non-empty device id")
    port = device.port if device.port is not None else DEFAULT_SHARED_SNAPSHOT_PORT
    return SharedSnapshotTransport(
        device.address, port=port, token_file=device.token_file,
        use_tls=device.use_tls, ca_file=device.ca_file,
        network_timeout_s=getattr(device, "network_timeout_s",
                                  DEFAULT_REMOTE_NETWORK_TIMEOUT_S),
        expected_device_id=expected_device_id)


_TRANSPORTS: dict[str, TransportBuilder] = {
    "solarman_v5": TransportBuilder("solarman_v5", _build_solarman,
                                    _validate_solarman),
    "modbus_rtu": TransportBuilder("modbus_rtu", _build_rtu, _validate_rtu),
    "remote_rtu": TransportBuilder("remote_rtu", _build_remote, _validate_remote),
    "shared_snapshot": TransportBuilder("shared_snapshot", _build_shared_snapshot,
                                         _validate_shared_snapshot),
}


def supported_transport_ids() -> tuple[str, ...]:
    return SUPPORTED_TRANSPORT_IDS


def all_transport_ids() -> tuple[str, ...]:
    return ALL_TRANSPORT_IDS


def validate_transport(device: Any) -> None:
    identifier = getattr(device, "transport", None)
    builder = _TRANSPORTS.get(identifier) if isinstance(identifier, str) else None
    if builder is None:
        raise UnsupportedTransportError(
            f"unsupported transport {identifier!r}; supported: "
            + ", ".join(all_transport_ids()))
    builder.validate(device)


def build_transport(device: Any, socket_timeout: float = 5) -> RegisterTransport:
    identifier = getattr(device, "transport", None)
    builder = _TRANSPORTS.get(identifier) if isinstance(identifier, str) else None
    if builder is None:
        raise UnsupportedTransportError(
            f"unsupported transport {identifier!r}; supported: "
            + ", ".join(all_transport_ids()))
    builder.validate(device)
    transport = builder.build(device, float(socket_timeout))
    if not isinstance(transport, RegisterTransport):
        raise TransportConfigurationError(
            f"transport builder {identifier!r} did not return a RegisterTransport")
    return transport
