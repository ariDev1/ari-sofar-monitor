"""Read-only transport contract shared by implementation adapters.

A transport owns one connection/socket established by its factory, performs
holding-register (FC03) reads only, and is disconnected by the worker that
owns it. No write, scan or firmware command exists in this contract.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from .errors import (TransportAuthenticationError, TransportCancelledError,
                     TransportConfigurationError, TransportConnectionError,
                     TransportConnectionLostError, TransportDependencyError,
                     TransportDeviceUnavailableError, TransportError,
                     TransportGatewayBusyError,
                     TransportGatewayTimeoutError,
                     TransportGatewayUnavailableError,
                     TransportInvalidResponseError,
                     TransportModbusExceptionError,
                     TransportNetworkTimeoutError, TransportOwnershipError,
                     TransportProtocolError, TransportSerialPermissionError,
                     TransportTimeoutError, TransportTlsError,
                     UnsupportedTransportError)


class RegisterTransport(ABC):
    """Transport contract intentionally exposes reads only."""

    @abstractmethod
    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        raise NotImplementedError

    @abstractmethod
    def disconnect(self) -> None:
        raise NotImplementedError


__all__ = [
    "RegisterTransport", "TransportError", "TransportConfigurationError",
    "TransportConnectionError", "TransportConnectionLostError",
    "TransportTimeoutError", "TransportProtocolError",
    "TransportInvalidResponseError", "UnsupportedTransportError",
    "TransportDependencyError", "TransportOwnershipError",
    "TransportDeviceUnavailableError", "TransportSerialPermissionError",
    "TransportCancelledError", "TransportModbusExceptionError",
    "TransportGatewayUnavailableError", "TransportTlsError",
    "TransportAuthenticationError", "TransportGatewayBusyError",
    "TransportGatewayTimeoutError", "TransportNetworkTimeoutError",
]
