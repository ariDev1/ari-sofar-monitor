"""Single authoritative transport construction boundary.

Only transports with implemented, reviewed adapters are registered.  Direct
Modbus RTU/RS485 and Modbus TCP are intentionally unsupported in v0.9.2 and
must remain explicit errors rather than placeholder implementations.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .base import RegisterTransport
from .errors import TransportConfigurationError, UnsupportedTransportError

SUPPORTED_TRANSPORT_IDS: tuple[str, ...] = ("solarman_v5",)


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


def _build_solarman(device: Any, socket_timeout: float) -> RegisterTransport:
    from .solarman_v5 import SolarmanV5Transport
    _validate_solarman(device)
    return SolarmanV5Transport(
        device.address, device.logger_serial, device.port,
        device.slave_id, socket_timeout=socket_timeout)


_TRANSPORTS: dict[str, TransportBuilder] = {
    "solarman_v5": TransportBuilder("solarman_v5", _build_solarman,
                                    _validate_solarman),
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
