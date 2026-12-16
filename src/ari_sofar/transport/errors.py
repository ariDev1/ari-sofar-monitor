"""Transport error taxonomy with explicit, evidence-based categories.

Categories are intentionally small and are used for diagnostics/logging and
failure-cycle classification.  Underlying exception type/message is always
preserved by the caller; an unknown exception is never silently labelled as a
network failure.
"""
from __future__ import annotations


class TransportError(Exception):
    category = "transport_error"


class TransportConfigurationError(TransportError, ValueError):
    category = "configuration_error"


class UnsupportedTransportError(TransportConfigurationError):
    category = "unsupported_transport"


class TransportDependencyError(TransportConfigurationError):
    """An optional transport dependency is not installed."""

    category = "missing_dependency"


class TransportOwnershipError(TransportConfigurationError):
    """Another local owner already holds the configured physical channel."""

    category = "ownership_conflict"


class TransportConnectionError(TransportError):
    category = "connection_error"


class TransportDeviceUnavailableError(TransportConnectionError):
    category = "device_unavailable"


class TransportSerialPermissionError(TransportError):
    category = "permission_error"


class TransportConnectionLostError(TransportConnectionError):
    category = "connection_lost"


class TransportTimeoutError(TransportConnectionError):
    category = "timeout"


class TransportCancelledError(TransportError):
    category = "cancelled"


class TransportProtocolError(TransportError):
    category = "protocol_error"


class TransportModbusExceptionError(TransportProtocolError):
    """A valid Modbus exception response (function code 0x83 for FC03)."""

    category = "modbus_exception"

    def __init__(self, message: str, exception_code: int | None = None):
        super().__init__(message)
        self.exception_code = exception_code


class TransportInvalidResponseError(TransportError):
    category = "invalid_response"


def classify_transport_exception(exc: BaseException) -> str:
    """Return an explicit category for a transport exception.

    Known transport error classes use their declared category; built-in
    timeout/connection error classes are mapped from their actual Python
    hierarchy; other OSError subclasses are classified as connection errors
    (matching the established socket behavior); everything else remains
    configuration/unknown unless explicitly wrapped by a transport.
    """
    if isinstance(exc, TransportError):
        return exc.category
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, PermissionError):
        return "permission_error"
    if isinstance(exc, (ConnectionError, OSError)):
        return "connection_error"
    return "configuration_error"


def startup_failure_outcome(exc: BaseException) -> str:
    """Map connection-establishment failure to the persisted cycle outcome.

    Only confirmed connection/timeout/unavailable failures become
    ``connection_error``; configuration, ownership, permission and unknown
    errors are not misclassified as network failure.
    """
    category = classify_transport_exception(exc)
    if category in ("connection_error", "connection_lost", "timeout",
                    "device_unavailable"):
        return "connection_error"
    return "configuration_error"


def transport_error_detail(exc: BaseException) -> str:
    """Preserve exception type/message and any available raw frame bytes."""
    detail = f"{type(exc).__name__}: {exc}"
    raw_hex = getattr(exc, "raw_hex", None)
    if raw_hex is not None:
        detail += f" [raw_bytes_hex={raw_hex}]"
    return detail
