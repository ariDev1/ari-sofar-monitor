"""Authenticated read-only FC03 client for the local ARI gateway.

Only ``read_holding_registers`` is ever called.  This module intentionally has
no write method, no command credential loader and no raw serial access.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ..transport.errors import (TransportError, classify_transport_exception)
from ..transport.remote_rtu import RemoteRtuTransport
from .config import GatewayEndpointConfig

COMMUNICATION_ERROR_CATEGORIES = frozenset({
    "connection_error", "connection_lost", "timeout", "device_unavailable",
    "gateway_unavailable", "network_timeout", "gateway_timeout",
    "gateway_busy", "invalid_response", "protocol_error",
})
REFUSAL_ERROR_CATEGORIES = frozenset({
    "authentication_error", "configuration_error", "permission_error",
    "tls_error", "register_not_allowed", "channel_not_allowed",
    "slave_not_allowed", "request_not_allowed", "rate_limited",
    "gateway_protocol_error", "unsupported_protocol",
})


@dataclass(frozen=True)
class ReadOutcome:
    ok: bool
    raw_words: list[int] | None
    category: str | None = None
    message: str | None = None
    exception_code: int | None = None
    retryable_communication_error: bool = False
    source: str | None = None
    request_started_at: str | None = None
    response_received_at: str | None = None
    latency_ms: float | None = None
    snapshot_sequence: int | None = None
    age_s: float | None = None
    provenance: dict[str, Any] | None = None
    # Coherent snapshot generation from which this evidence was read.  The
    # historical snapshot_sequence field names the block acquisition sequence;
    # execution preflight uses snapshot_generation to reject evidence mixed
    # across local-acquisition cycles.
    snapshot_generation: int | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": self.ok,
            "raw_words": list(self.raw_words) if self.raw_words is not None else None,
            "category": self.category,
            "message": self.message,
            "retryable_communication_error": self.retryable_communication_error,
        }
        if self.exception_code is not None:
            result["modbus_exception_code"] = self.exception_code
        if self.source is not None:
            result["source"] = self.source
        if self.request_started_at is not None:
            result["request_started_at"] = self.request_started_at
        if self.response_received_at is not None:
            result["response_received_at"] = self.response_received_at
        if self.latency_ms is not None:
            result["latency_ms"] = self.latency_ms
        if self.snapshot_sequence is not None:
            result["snapshot_sequence"] = self.snapshot_sequence
        if self.snapshot_generation is not None:
            result["snapshot_generation"] = self.snapshot_generation
        if self.age_s is not None:
            result["age_s"] = self.age_s
        if self.provenance is not None:
            result["provenance"] = dict(self.provenance)
        return result


class GatewayReadClient:
    """Thin wrapper around the existing read-only RemoteRtuTransport."""

    def __init__(self, config: GatewayEndpointConfig, *,
                 transport: Any | None = None):
        self.config = config
        self._transport = transport if transport is not None else RemoteRtuTransport(
            config.address, port=config.port,
            gateway_channel=config.channel, slave_id=config.slave_id,
            token_file=config.token_file, use_tls=config.use_tls,
            ca_file=config.ca_file, network_timeout_s=config.network_timeout_s)
        self._closed = False

    def read(self, address: int, count: int) -> ReadOutcome:
        if self._closed:
            return ReadOutcome(False, None, "connection_lost",
                               "gateway read client is closed", retryable_communication_error=True)
        try:
            raw = self._transport.read_holding_registers(address, count)
        except TransportError as exc:
            category = (getattr(exc, "gateway_error_category", None) or
                        getattr(exc, "category", None) or
                        classify_transport_exception(exc))
            message = f"{type(exc).__name__}: {exc}"[:500]
            code = getattr(exc, "exception_code", None)
            retryable = category in COMMUNICATION_ERROR_CATEGORIES
            return ReadOutcome(False, None, category, message,
                               exception_code=code if isinstance(code, int) else None,
                               retryable_communication_error=retryable)
        except Exception as exc:  # noqa: BLE001 - classify untrusted backend failure
            category = classify_transport_exception(exc)
            return ReadOutcome(
                False, None, category, f"{type(exc).__name__}: {exc}"[:500],
                retryable_communication_error=category in COMMUNICATION_ERROR_CATEGORIES)
        if not isinstance(raw, (list, tuple)) or len(raw) != count or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in raw):
            return ReadOutcome(False, None, "malformed_response",
                               "read returned invalid register words",
                               retryable_communication_error=True)
        return ReadOutcome(True, list(raw))

    def reset_connection(self) -> None:
        """Drop an idle gateway keep-alive socket before fresh read-only work."""
        if self._closed:
            return
        reset = getattr(self._transport, "reset_connection", None)
        if callable(reset):
            reset()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        disconnect = getattr(self._transport, "disconnect", None)
        if callable(disconnect):
            try:
                disconnect()
            except Exception:  # noqa: BLE001 - shutdown best effort
                pass
