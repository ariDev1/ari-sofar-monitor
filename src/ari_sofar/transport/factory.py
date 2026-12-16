"""Single authoritative transport construction boundary.

Only transports with implemented, reviewed adapters are registered.  Modbus
TCP remains explicitly unsupported and raises rather than using a placeholder.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .base import RegisterTransport
from .errors import TransportConfigurationError, UnsupportedTransportError

SUPPORTED_TRANSPORT_IDS: tuple[str, ...] = ("solarman_v5", "modbus_rtu")


@dataclass(frozen=True)
class TransportBuilder:
    identifier: str
    build: Callable[[Any, float], RegisterTransport]
    validate: Callable[[Any], None]


def _validate_solarman(device: Any) -> None:
    if not isinstance(device.transport, str) or device.transport != "solarman_v5":
        raise UnsupportedTransportError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(SUPPORTED_TRANSPORT_IDS))
    if not isinstance(device.address, str) or not device.address.strip():
        raise TransportConfigurationError("address must be a non-empty string")
    if device.address == "SET_LOCALLY":
        raise TransportConfigurationError(
            f"Set a reachable logger address for {device.id} in your local config.toml")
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


def _validate_rtu(device: Any) -> None:
    if not isinstance(device.transport, str) or device.transport != "modbus_rtu":
        raise UnsupportedTransportError(
            f"unsupported transport {device.transport!r}; supported: "
            + ", ".join(SUPPORTED_TRANSPORT_IDS))
    from .modbus_rtu import validate_rtu_parameters
    address = getattr(device, "address", None)
    if isinstance(getattr(device, "logger_serial", 0), int) and \
            getattr(device, "logger_serial", 0) != 0:
        raise TransportConfigurationError(
            "logger_serial is a SOLARMAN-only field and must be 0 or omitted "
            "for modbus_rtu")
    port = getattr(device, "port", 8899)
    if isinstance(port, int) and not isinstance(port, bool) and port != 8899:
        raise TransportConfigurationError(
            "port is a SOLARMAN-only TCP field and is not used by modbus_rtu")
    validate_rtu_parameters(
        address=address,
        slave_id=getattr(device, "slave_id", 1),
        serial_baud=getattr(device, "serial_baud", 9600),
        serial_bytesize=getattr(device, "serial_bytesize", 8),
        serial_parity=getattr(device, "serial_parity", "N"),
        serial_stopbits=getattr(device, "serial_stopbits", 1),
        serial_timeout_s=getattr(device, "serial_timeout_s", 1.0),
        serial_min_gap_ms=getattr(device, "serial_min_gap_ms", 20.0),
        serial_xonxoff=getattr(device, "serial_xonxoff", False),
        serial_rtscts=getattr(device, "serial_rtscts", False),
        serial_dsrdtr=getattr(device, "serial_dsrdtr", False))


def validate_transport_fields(device: Any) -> None:
    """Validate transport-specific static fields without opening hardware."""
    identifier = getattr(device, "transport", None)
    if identifier == "modbus_rtu":
        _validate_rtu(device)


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


_TRANSPORTS: dict[str, TransportBuilder] = {
    "solarman_v5": TransportBuilder("solarman_v5", _build_solarman,
                                    _validate_solarman),
    "modbus_rtu": TransportBuilder("modbus_rtu", _build_rtu, _validate_rtu),
}


def supported_transport_ids() -> tuple[str, ...]:
    return tuple(_TRANSPORTS)


def validate_transport(device: Any) -> None:
    identifier = getattr(device, "transport", None)
    builder = _TRANSPORTS.get(identifier) if isinstance(identifier, str) else None
    if builder is None:
        raise UnsupportedTransportError(
            f"unsupported transport {identifier!r}; supported: "
            + ", ".join(supported_transport_ids()))
    builder.validate(device)


def build_transport(device: Any, socket_timeout: float = 5) -> RegisterTransport:
    """Construct a new transport owned by the calling worker/thread.

    The registry is the only construction path; unsupported identifiers raise
    ``UnsupportedTransportError`` before any connection attempt.
    """
    identifier = getattr(device, "transport", None)
    builder = _TRANSPORTS.get(identifier) if isinstance(identifier, str) else None
    if builder is None:
        raise UnsupportedTransportError(
            f"unsupported transport {identifier!r}; supported: "
            + ", ".join(supported_transport_ids()))
    builder.validate(device)
    transport = builder.build(device, float(socket_timeout))
    if not isinstance(transport, RegisterTransport):
        raise TransportConfigurationError(
            f"transport builder {identifier!r} did not return a RegisterTransport")
    return transport
