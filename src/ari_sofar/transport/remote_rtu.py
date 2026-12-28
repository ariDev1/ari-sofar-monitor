"""Authenticated HTTP(S) client transport for the dedicated ARI RS485 gateway.

This module never imports pyserial and never opens local serial hardware. It
implements the shared read-only RegisterTransport contract and validates the
complete gateway response envelope before accepting raw register words.
"""
from __future__ import annotations

from collections import deque
import http.client
import json
from pathlib import Path
import socket
import ssl
import threading
import time
import uuid

from .base import RegisterTransport
from .channel import is_loopback_host
from ..compatibility import check_gateway_identity
from .errors import (
    TransportAuthenticationError,
    TransportCancelledError,
    TransportConfigurationError,
    TransportConnectionLostError,
    TransportDeviceUnavailableError,
    TransportError,
    TransportGatewayBusyError,
    TransportGatewayTimeoutError,
    TransportGatewayUnavailableError,
    TransportInvalidResponseError,
    TransportModbusExceptionError,
    TransportNetworkTimeoutError,
    TransportOwnershipError,
    TransportProtocolError,
    TransportSerialPermissionError,
    TransportTimeoutError,
    TransportTlsError,
)
from ..gateway.protocol import (
    DERIVED_NETWORK_TIMEOUT_S,
    MAX_QUANTITY,
    MAX_REGISTER_ADDRESS,
    MAX_RESPONSE_BYTES_DEFAULT,
    PROTOCOL_VERSION,
    READ_ENDPOINT,
    STATUS_ENDPOINT,
)
from ..gateway.security import TokenFileError, load_owner_only_token


def load_token_file(path: str | Path) -> str:
    try:
        return load_owner_only_token(path)
    except TokenFileError as exc:
        if exc.permission_error:
            raise TransportSerialPermissionError(str(exc)) from exc
        raise TransportConfigurationError(str(exc)) from exc


_STREAM_ERROR_TO_EXCEPTION = {
    "timeout": TransportTimeoutError,
    "protocol_error": TransportProtocolError,
    "invalid_response": TransportInvalidResponseError,
    "modbus_exception": TransportModbusExceptionError,
    "connection_lost": TransportConnectionLostError,
    "device_unavailable": TransportDeviceUnavailableError,
    "permission_error": TransportSerialPermissionError,
    "serial_permission_error": TransportSerialPermissionError,
    "ownership_conflict": TransportOwnershipError,
    "cancelled": TransportCancelledError,
    "configuration_error": TransportConfigurationError,
    "gateway_unavailable": TransportGatewayUnavailableError,
    "gateway_timeout": TransportGatewayTimeoutError,
    "gateway_busy": TransportGatewayBusyError,
    "authentication_error": TransportAuthenticationError,
    "tls_error": TransportTlsError,
    "network_timeout": TransportNetworkTimeoutError,
}


class RemoteRtuTransport(RegisterTransport):
    """Read-only FC03 JSON client for one configured gateway channel."""

    def __init__(self, address: str, *, port: int = 8443,
                 gateway_channel: str = "", slave_id: int = 1,
                 token_file: str | None = None, use_tls: bool = True,
                 ca_file: str | None = None,
                 network_timeout_s: float = DERIVED_NETWORK_TIMEOUT_S,
                 cancel_event=None, max_response_bytes: int = MAX_RESPONSE_BYTES_DEFAULT):
        if not isinstance(address, str) or not address.strip():
            raise TransportConfigurationError(
                "remote_rtu address must be a non-empty gateway host name or address")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise TransportConfigurationError("port must be 1..65535")
        if not isinstance(gateway_channel, str) or not gateway_channel.strip():
            raise TransportConfigurationError(
                "gateway_channel must be a non-empty gateway channel identifier")
        if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
                not 1 <= slave_id <= 247:
            raise TransportConfigurationError("slave_id must be 1..247")
        if not isinstance(use_tls, bool):
            raise TransportConfigurationError("use_tls must be a boolean")
        if not use_tls and not is_loopback_host(address):
            raise TransportConfigurationError(
                "Plaintext HTTP remote_rtu is only permitted on a loopback gateway "
                "address for SSH tunnel mode; use TLS for non-loopback endpoints")
        if isinstance(network_timeout_s, bool) or \
                not isinstance(network_timeout_s, (int, float)) or \
                network_timeout_s <= 0:
            raise TransportConfigurationError(
                "network_timeout_s must be a positive finite number")
        self.address = address.strip()
        self.port = port
        self.gateway_channel = gateway_channel.strip()
        self.slave_id = slave_id
        self.use_tls = use_tls
        self.ca_file = str(ca_file) if ca_file is not None else None
        self.network_timeout_s = float(network_timeout_s)
        self._token = load_token_file(token_file)
        self._cancel_event = cancel_event if cancel_event is not None else threading.Event()
        self._max_response_bytes = max_response_bytes
        self._connection = None
        self._connection_lock = threading.Lock()
        self._transaction_lock = threading.Lock()
        self._disconnected = False
        self._ssl_context = None
        if use_tls:
            try:
                self._ssl_context = ssl.create_default_context(cafile=self.ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise TransportTlsError(
                    f"Cannot load TLS verification configuration: {exc}") from exc
        self._diagnostics = {
            "transactions": 0,
            "successful_transactions": 0,
            "network_timeouts": 0,
            "gateway_unavailable": 0,
            "authentication_failures": 0,
            "gateway_busy": 0,
            "tls_errors": 0,
            "serial_timeouts": 0,
            "serial_protocol_errors": 0,
            "serial_invalid_responses": 0,
            "modbus_exceptions": 0,
            "connection_lost": 0,
            "cancelled": 0,
            "last_error": None,
            "last_error_category": None,
            "last_network_rtt_ms": None,
            "last_network_overhead_ms": None,
            "last_gateway_processing_ms": None,
            "last_serial_latency_ms": None,
            "last_serial_response_latency_ms": None,
            "last_gateway_session_id": None,
            "last_gateway_reachable": None,
            "gateway_serial_parameters": None,
            "gateway_state": "unknown",
            "observed_network_rtt_ms": deque(maxlen=32),
        }

    def _check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            self._diagnostics["cancelled"] += 1
            raise TransportCancelledError("Remote RTU operation cancelled")

    def cancel(self) -> None:
        self._cancel_event.set()
        conn = self._connection
        if conn is not None:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            try:
                conn.close()
            except OSError:
                pass

    def _ensure_connection(self):
        self._check_cancelled()
        with self._connection_lock:
            if self._disconnected:
                raise TransportConnectionLostError(
                    "Remote RTU transport session is disconnected")
            if self._connection is not None:
                return self._connection
            try:
                if self.use_tls:
                    connection = http.client.HTTPSConnection(
                        self.address, self.port,
                        timeout=self.network_timeout_s,
                        context=self._ssl_context)
                else:
                    connection = http.client.HTTPConnection(
                        self.address, self.port,
                        timeout=self.network_timeout_s)
            except (OSError, ValueError) as exc:
                raise TransportGatewayUnavailableError(
                    f"Cannot create gateway connection: {type(exc).__name__}: {exc}") from exc
            try:
                connection.connect()
            except ssl.SSLCertVerificationError as exc:
                try:
                    connection.close()
                except Exception:
                    pass
                self._diagnostics["tls_errors"] += 1
                self._diagnostics["gateway_state"] = "tls_error"
                self._diagnostics["last_gateway_reachable"] = False
                raise TransportTlsError(
                    f"Gateway TLS certificate verification failed: {exc}") from exc
            except ssl.SSLError as exc:
                try:
                    connection.close()
                except Exception:
                    pass
                self._diagnostics["tls_errors"] += 1
                self._diagnostics["gateway_state"] = "tls_error"
                self._diagnostics["last_gateway_reachable"] = False
                raise TransportTlsError(f"Gateway TLS error: {exc}") from exc
            except (socket.timeout, TimeoutError) as exc:
                try:
                    connection.close()
                except Exception:
                    pass
                self._diagnostics["network_timeouts"] += 1
                self._diagnostics["gateway_state"] = "network_timeout"
                self._diagnostics["last_gateway_reachable"] = None
                raise TransportNetworkTimeoutError(
                    f"Gateway network timeout after {self.network_timeout_s:g} s: {exc}"
                ) from exc
            except (ConnectionError, OSError) as exc:
                try:
                    connection.close()
                except Exception:
                    pass
                self._diagnostics["gateway_unavailable"] += 1
                self._diagnostics["gateway_state"] = "gateway_unavailable"
                self._diagnostics["last_gateway_reachable"] = False
                raise TransportGatewayUnavailableError(
                    f"Gateway unavailable: {type(exc).__name__}: {exc}") from exc
            self._connection = connection
            return connection

    def _close_connection(self) -> None:
        with self._connection_lock:
            connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def reset_connection(self) -> None:
        """Close an idle keep-alive socket so the next read uses a fresh one."""
        if self._disconnected:
            return
        self._close_connection()

    def _raise_gateway_failure(self, envelope: dict, network_rtt_ms: float,
                               gateway_session_id: str | None) -> None:
        category = envelope.get("error_category")
        if not isinstance(category, str) or not category:
            raise TransportInvalidResponseError(
                "Gateway failure envelope is missing error_category")
        exception_type = _STREAM_ERROR_TO_EXCEPTION.get(category)
        message = str(envelope.get("error_message") or category)
        raw_hex = envelope.get("raw_bytes_hex")
        if exception_type is None:
            # Requested operation was rejected by authorization/schema rules.
            exception_type = TransportConfigurationError
            if category in ("duplicate_in_flight", "request_id_conflict", "rate_limited"):
                exception_type = TransportGatewayBusyError
            elif category == "modbus_exception":
                exception_type = TransportModbusExceptionError
        if exception_type is TransportModbusExceptionError:
            code = envelope.get("modbus_exception_code")
            exc = TransportModbusExceptionError(message,
                                               exception_code=code if isinstance(code, int) else None)
        else:
            exc = exception_type(message)
        exc.gateway_error_category = category
        exc.gateway_session_id = gateway_session_id
        exc.gateway_quarantined = bool(envelope.get("quarantined"))
        exc.gateway_timing = envelope.get("timing")
        if isinstance(raw_hex, str):
            try:
                raw_bytes = bytes.fromhex(raw_hex.replace(" ", ""))
                exc.raw_bytes = raw_bytes
                exc.raw_hex = raw_hex
            except ValueError:
                pass
        raise exc

    def _request_json(self, method: str, path: str, payload: dict | None):
        body = None if payload is None else json.dumps(
            payload, separators=(",", ":"), sort_keys=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Connection": "keep-alive",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        self._check_cancelled()
        connection = self._ensure_connection()
        started = time.monotonic()
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(self._max_response_bytes + 1)
            if len(raw) > self._max_response_bytes:
                self._close_connection()
                raise TransportInvalidResponseError(
                    "Gateway response exceeded the bounded response size")
            status = response.status
            network_rtt_ms = (time.monotonic() - started) * 1000.0
            self._diagnostics["last_network_rtt_ms"] = round(network_rtt_ms, 3)
            self._diagnostics["observed_network_rtt_ms"].append(
                round(network_rtt_ms, 3))
            self._diagnostics["last_gateway_reachable"] = True
            self._diagnostics["gateway_state"] = "reachable"
            if response.will_close:
                self._close_connection()
        except TransportError:
            raise
        except ssl.SSLCertVerificationError as exc:
            self._close_connection()
            self._diagnostics["tls_errors"] += 1
            self._diagnostics["gateway_state"] = "tls_error"
            self._diagnostics["last_gateway_reachable"] = False
            raise TransportTlsError(
                f"Gateway TLS certificate verification failed: {exc}") from exc
        except ssl.SSLError as exc:
            self._close_connection()
            self._diagnostics["tls_errors"] += 1
            self._diagnostics["gateway_state"] = "tls_error"
            self._diagnostics["last_gateway_reachable"] = False
            raise TransportTlsError(f"Gateway TLS error: {exc}") from exc
        except (socket.timeout, TimeoutError) as exc:
            self._close_connection()
            self._diagnostics["network_timeouts"] += 1
            self._diagnostics["gateway_state"] = "network_timeout"
            self._diagnostics["last_gateway_reachable"] = None
            raise TransportNetworkTimeoutError(
                f"Gateway network timeout after {self.network_timeout_s:g} s: {exc}"
            ) from exc
        except (ConnectionError, OSError, http.client.HTTPException) as exc:
            self._close_connection()
            self._diagnostics["gateway_unavailable"] += 1
            self._diagnostics["gateway_state"] = "gateway_unavailable"
            self._diagnostics["last_gateway_reachable"] = False
            raise TransportGatewayUnavailableError(
                f"Gateway unavailable: {type(exc).__name__}: {exc}") from exc
        self._check_cancelled()
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self._close_connection()
            raise TransportInvalidResponseError(
                f"Gateway returned invalid JSON (HTTP {status})") from exc
        if not isinstance(envelope, dict):
            self._close_connection()
            raise TransportInvalidResponseError(
                "Gateway response envelope must be a JSON object")
        if status in (401, 403) and envelope.get("request_status") != "success":
            category = envelope.get("error_category")
            if category in ("authentication_error", "forbidden_client") or status == 401:
                self._diagnostics["authentication_failures"] += 1
                exc = TransportAuthenticationError(
                    str(envelope.get("error_message") or "Gateway authentication failed"))
                exc.gateway_error_category = category or "authentication_error"
                raise exc
        if status == 403 and envelope.get("error_category") in (
                "channel_not_allowed", "slave_not_allowed", "register_not_allowed"):
            self._raise_gateway_failure(
                envelope, network_rtt_ms,
                envelope.get("gateway_session_id")
                if isinstance(envelope.get("gateway_session_id"), str) else None)
        return envelope, status, network_rtt_ms

    @staticmethod
    def _validate_timing(timing) -> dict:
        if timing is None:
            return {}
        if not isinstance(timing, dict):
            raise TransportInvalidResponseError("Gateway timing must be a JSON object")
        result = {}
        for key in (
                "configured_min_gap_ms", "effective_min_gap_ms",
                "observed_host_gap_ms", "serial_latency_ms",
                "serial_response_latency_ms", "gateway_processing_ms",
                "gateway_handling_ms", "channel_wait_ms",
                "write_transmission_ack_ms", "readback_verified_ms"):
            value = timing.get(key)
            if value is not None and (isinstance(value, bool) or
                                      not isinstance(value, (int, float))):
                raise TransportInvalidResponseError(
                    f"Gateway timing field {key} must be numeric")
            result[key] = value
        return result

    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        if isinstance(register_addr, bool) or not isinstance(register_addr, int) or \
                not 0 <= register_addr <= MAX_REGISTER_ADDRESS:
            raise TransportConfigurationError(
                "register address must be an integer 0..65535")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or \
                not 1 <= quantity <= MAX_QUANTITY:
            raise TransportConfigurationError(
                "register quantity must be an integer 1..125")
        if register_addr + quantity > MAX_REGISTER_ADDRESS + 1:
            raise TransportConfigurationError(
                "register address plus quantity exceeds the 16-bit register space")
        if not self._transaction_lock.acquire(blocking=False):
            raise TransportOwnershipError(
                "Overlapping remote RTU requests on the same transport are forbidden")
        try:
            if self._disconnected:
                raise TransportConnectionLostError(
                    "Remote RTU transport session is disconnected")
            self._check_cancelled()
            self._diagnostics["transactions"] += 1
            request_id = str(uuid.uuid4())
            payload = {
                "protocol": PROTOCOL_VERSION,
                "request_id": request_id,
                "channel": self.gateway_channel,
                "slave_id": self.slave_id,
                "register_address": register_addr,
                "quantity": quantity,
            }
            try:
                envelope, status, network_rtt_ms = self._request_json(
                    "POST", READ_ENDPOINT, payload)
                if envelope.get("protocol") != PROTOCOL_VERSION:
                    raise TransportInvalidResponseError(
                        "Gateway response protocol version mismatch")
                compatibility = check_gateway_identity(envelope)
                if not compatibility.get("ok"):
                    raise TransportInvalidResponseError(
                        "Gateway service compatibility rejected: " +
                        "; ".join(compatibility.get("errors") or []))
                self._diagnostics["compatibility_warnings"] = list(
                    compatibility.get("warnings") or [])
                if envelope.get("request_id") != request_id:
                    raise TransportInvalidResponseError(
                        "Gateway response request_id does not match request")
                gateway_session_id = envelope.get("gateway_session_id")
                if not isinstance(gateway_session_id, str) or not gateway_session_id:
                    raise TransportInvalidResponseError(
                        "Gateway response is missing gateway_session_id")
                self._diagnostics["last_gateway_session_id"] = gateway_session_id
                timing = self._validate_timing(envelope.get("timing"))
                self._diagnostics["last_gateway_processing_ms"] = timing.get(
                    "gateway_processing_ms", timing.get("gateway_handling_ms"))
                self._diagnostics["last_serial_latency_ms"] = timing.get(
                    "serial_latency_ms", timing.get("serial_response_latency_ms"))
                self._diagnostics["last_serial_response_latency_ms"] = timing.get(
                    "serial_response_latency_ms", timing.get("serial_latency_ms"))
                if isinstance(timing.get("gateway_processing_ms"), (int, float)):
                    overhead = network_rtt_ms - float(timing["gateway_processing_ms"])
                    self._diagnostics["last_network_overhead_ms"] = round(
                        max(0.0, overhead), 3)
                serial_params = envelope.get("serial_parameters")
                if isinstance(serial_params, dict):
                    self._diagnostics["gateway_serial_parameters"] = {
                        key: serial_params.get(key) for key in (
                            "serial_baud", "serial_bytesize", "serial_parity",
                            "serial_stopbits", "serial_timeout_s",
                            "serial_min_gap_ms", "effective_min_gap_ms",
                            "flow_control") if key in serial_params}
                request_status = envelope.get("request_status")
                if request_status == "failure":
                    self._raise_gateway_failure(
                        envelope, network_rtt_ms, gateway_session_id)
                if request_status != "success" or \
                        envelope.get("communication_outcome") != "success":
                    raise TransportInvalidResponseError(
                        "Gateway response does not declare explicit success")
                for key, expected in (
                        ("channel", self.gateway_channel),
                        ("slave_id", self.slave_id),
                        ("register_address", register_addr),
                        ("quantity", quantity)):
                    value = envelope.get(key)
                    if value != expected or isinstance(value, bool):
                        raise TransportInvalidResponseError(
                            f"Gateway response field {key} does not match request")
                words = envelope.get("raw_words")
                if not isinstance(words, list) or len(words) != quantity:
                    raise TransportInvalidResponseError(
                        "Gateway response raw_words length or type is invalid")
                if any(isinstance(word, bool) or not isinstance(word, int)
                       or not 0 <= word <= 0xFFFF for word in words):
                    raise TransportInvalidResponseError(
                        "Gateway response raw_words contains invalid register words")
                self._diagnostics["successful_transactions"] += 1
                self._diagnostics["last_error"] = None
                self._diagnostics["last_error_category"] = None
                self._diagnostics["gateway_state"] = "reachable"
                return list(words)
            except TransportError as exc:
                category = getattr(exc, "category", "transport_error")
                self._diagnostics["last_error"] = f"{type(exc).__name__}: {exc}"
                self._diagnostics["last_error_category"] = category
                if isinstance(exc, TransportModbusExceptionError):
                    self._diagnostics["modbus_exceptions"] += 1
                elif category == "timeout":
                    self._diagnostics["serial_timeouts"] += 1
                elif category == "protocol_error":
                    self._diagnostics["serial_protocol_errors"] += 1
                elif category == "invalid_response":
                    self._diagnostics["serial_invalid_responses"] += 1
                elif category == "connection_lost":
                    self._diagnostics["connection_lost"] += 1
                elif category == "gateway_busy":
                    self._diagnostics["gateway_busy"] += 1
                elif category == "authentication_error":
                    self._diagnostics["authentication_failures"] += 1
                elif category == "gateway_unavailable":
                    self._diagnostics["gateway_unavailable"] += 1
                elif category == "network_timeout":
                    self._diagnostics["network_timeouts"] += 1
                raise
        finally:
            self._transaction_lock.release()

    def health(self) -> dict:
        if not self._transaction_lock.acquire(blocking=False):
            raise TransportOwnershipError(
                "Overlapping remote RTU requests on the same transport are forbidden")
        try:
            self._check_cancelled()
            envelope, status, _ = self._request_json(
                "GET", STATUS_ENDPOINT, None)
            if envelope.get("protocol") != PROTOCOL_VERSION:
                raise TransportInvalidResponseError(
                    "Gateway status protocol version mismatch")
            compatibility = check_gateway_identity(envelope)
            if not compatibility.get("ok"):
                raise TransportInvalidResponseError(
                    "Gateway status compatibility rejected: " +
                    "; ".join(compatibility.get("errors") or []))
            self._diagnostics["compatibility_warnings"] = list(
                compatibility.get("warnings") or [])
            if status != 200 or envelope.get("request_status") != "success":
                if envelope.get("request_status") == "failure":
                    self._raise_gateway_failure(
                        envelope,
                        self._diagnostics.get("last_network_rtt_ms") or 0.0,
                        envelope.get("gateway_session_id")
                        if isinstance(envelope.get("gateway_session_id"), str)
                        else None)
                raise TransportInvalidResponseError(
                    f"Gateway status failed with HTTP {status}")
            return envelope
        finally:
            self._transaction_lock.release()

    def diagnostics(self) -> dict:
        diag = dict(self._diagnostics)
        diag["observed_network_rtt_ms"] = list(diag["observed_network_rtt_ms"])
        diag.update({
            "transport": "remote_rtu",
            "address": self.address,
            "port": self.port,
            "gateway_channel": self.gateway_channel,
            "slave_id": self.slave_id,
            "use_tls": self.use_tls,
            "network_timeout_s": self.network_timeout_s,
            "timing_basis": "client_monotonic_plus_gateway_reported_serial_timing",
            "timing_note": (
                "Network RTT is measured by the client; serial latency and gaps "
                "are reported by the gateway as host-observed serial timing, not "
                "measured electrical wire timing"),
            "connected": self._connection is not None and not self._disconnected,
            "disconnected": self._disconnected,
        })
        return diag

    def disconnect(self) -> None:
        self._disconnected = True
        self._close_connection()
