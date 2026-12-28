"""SOLARMAN LSW transport using pysolarmanv5; function code 03 only."""
from __future__ import annotations

import queue
import struct

from .base import RegisterTransport
from .errors import (TransportConfigurationError, TransportConnectionError,
                     TransportConnectionLostError,
                     TransportInvalidResponseError, TransportProtocolError,
                     TransportTimeoutError)

try:  # optional runtime extra; import remains safe when not installed
    from pysolarmanv5 import NoSocketAvailableError, V5FrameError
except ImportError:  # pragma: no cover - exercised without the optional extra
    NoSocketAvailableError = None
    V5FrameError = None


def _is_named(exc: BaseException, name: str, cls) -> bool:
    return (cls is not None and isinstance(exc, cls)) or type(exc).__name__ == name


class SolarmanV5Transport(RegisterTransport):
    """Thin FC03-only adapter owning one SOLARMAN connection."""

    def __init__(self, address: str, serial: int, port: int = 8899,
                 slave_id: int = 1, socket_timeout: float = 5):
        try:
            from pysolarmanv5 import PySolarmanV5
        except ImportError as exc:
            raise RuntimeError(
                "Install the optional dependency: pip install '.[solarman]'") from exc
        try:
            self._logger = PySolarmanV5(
                address=address, serial=serial, port=port,
                mb_slave_id=slave_id, socket_timeout=socket_timeout, verbose=False)
        except Exception as exc:
            if _is_named(exc, "NoSocketAvailableError", NoSocketAvailableError):
                raise TransportConnectionError(
                    f"SOLARMAN connection establishment failed: {type(exc).__name__}: {exc}"
                ) from exc
            if isinstance(exc, ValueError):
                raise TransportConfigurationError(
                    f"Invalid SOLARMAN transport configuration: {exc}") from exc
            if isinstance(exc, OSError):
                raise TransportConnectionError(
                    f"SOLARMAN connection error: {type(exc).__name__}: {exc}"
                ) from exc
            raise

    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        try:
            result = self._logger.read_holding_registers(
                register_addr=register_addr, quantity=quantity)
        except Exception as exc:
            if _is_named(exc, "NoSocketAvailableError", NoSocketAvailableError):
                raise TransportConnectionLostError(
                    f"SOLARMAN connection lost: {type(exc).__name__}: {exc}") from exc
            if isinstance(exc, (TimeoutError, queue.Empty)):
                # Drop the connection after a timeout so a late response can
                # never be associated with the next request on this socket.
                try:
                    self.disconnect()
                except Exception:
                    pass
                raise TransportTimeoutError(
                    f"SOLARMAN request timeout: {type(exc).__name__}: {exc}") from exc
            if _is_named(exc, "V5FrameError", V5FrameError):
                raise TransportProtocolError(
                    f"SOLARMAN frame/protocol error: {type(exc).__name__}: {exc}") from exc
            if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
                raise TransportConnectionLostError(
                    f"SOLARMAN socket disconnected: {type(exc).__name__}: {exc}") from exc
            if isinstance(exc, OSError):
                raise TransportConnectionError(
                    f"SOLARMAN network error: {type(exc).__name__}: {exc}") from exc
            if isinstance(exc, struct.error):
                raise TransportInvalidResponseError(
                    f"SOLARMAN invalid response frame: {type(exc).__name__}: {exc}") from exc
            raise
        return list(result)

    def disconnect(self) -> None:
        self._logger.disconnect()
