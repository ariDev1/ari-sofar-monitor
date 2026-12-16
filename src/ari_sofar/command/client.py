"""Separate HTTP client for the isolated bench restricted-command gateway.

The client is intentionally independent of the production read-only
``RemoteRtuTransport``: it uses the separate command gateway protocol, separate
endpoint and separate write credential, is restricted to loopback bench
gateways, and never automatically retries a write.
"""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import socket
import threading
import time
import uuid
from typing import Any, Mapping

from ari_sofar.transport.channel import is_loopback_host
from ari_sofar.transport.errors import (
    TransportAuthenticationError,
    TransportCancelledError,
    TransportConfigurationError,
    TransportConnectionLostError,
    TransportGatewayBusyError,
    TransportGatewayTimeoutError,
    TransportGatewayUnavailableError,
    TransportInvalidResponseError,
    TransportModbusExceptionError,
    TransportNetworkTimeoutError,
    TransportOwnershipError,
    TransportProtocolError,
    TransportTimeoutError,
    TransportError,
)
from ari_sofar.transport.errors import classify_transport_exception

from .policy import (
    BenchCommandPolicy, BenchPolicyError, COMMAND_ENDPOINT,
    COMMAND_PROTOCOL_VERSION, COMMAND_SESSION_ENDPOINT,
    COMMAND_STATUS_ENDPOINT, EXECUTION_ENVIRONMENT,
)

MAX_COMMAND_RESPONSE_BYTES = 262144

_ERROR_TO_EXCEPTION = {
    "timeout": TransportTimeoutError,
    "protocol_error": TransportProtocolError,
    "invalid_response": TransportInvalidResponseError,
    "modbus_exception": TransportModbusExceptionError,
    "connection_lost": TransportConnectionLostError,
    "ownership_required": TransportOwnershipError,
    "command_not_authorized": TransportConfigurationError,
    "bench_policy_rejected": TransportConfigurationError,
    "register_not_allowed": TransportConfigurationError,
    "session_not_active": TransportConfigurationError,
    "session_not_found": TransportConfigurationError,
    "replay_nonce_detected": TransportConfigurationError,
    "request_id_conflict": TransportGatewayBusyError,
    "duplicate_in_flight": TransportGatewayBusyError,
    "rate_limited": TransportGatewayBusyError,
    "gateway_busy": TransportGatewayBusyError,
    "gateway_timeout": TransportGatewayTimeoutError,
    "gateway_unavailable": TransportGatewayUnavailableError,
    "write_outcome_unknown": TransportTimeoutError,
    "write_not_transmitted": TransportConnectionLostError,
    "communication_error": TransportConnectionLostError,
    "authentication_error": TransportAuthenticationError,
    "command_credential_required": TransportAuthenticationError,
    "forbidden_client": TransportAuthenticationError,
}


class CommandGatewayClientError(TransportError):
    """Structured command gateway client error preserving response evidence."""

    def __init__(self, message: str, *, category: str = "communication_error",
                 status: int | None = None, envelope: Mapping[str, Any] | None = None,
                 outcome_unknown: bool = False, serial_transmission: bool | None = None):
        super().__init__(message)
        self.category = category
        self.status = status
        self.envelope = dict(envelope or {})
        self.outcome_unknown = bool(outcome_unknown)
        self.serial_transmission = serial_transmission


def load_command_token_file(path: str | Path) -> str:
    """Load the separate owner-only command gateway token file."""
    from ari_sofar.gateway.security import TokenFileError, load_owner_only_token
    try:
        return load_owner_only_token(path)
    except TokenFileError as exc:
        raise TransportConfigurationError(str(exc)) from exc


class CommandGatewayClient:
    """Loopback HTTP client for the isolated restricted-command gateway."""

    def __init__(self, address: str = "127.0.0.1", *, port: int = 18081,
                 token: str | None = None, token_file: str | Path | None = None,
                 network_timeout_s: float = 5.0,
                 policy: BenchCommandPolicy | None = None,
                 max_response_bytes: int = MAX_COMMAND_RESPONSE_BYTES,
                 clock=time.monotonic):
        if not isinstance(address, str) or not address.strip():
            raise TransportConfigurationError("command gateway address is required")
        if not is_loopback_host(address.strip()):
            raise TransportConfigurationError(
                "Bench command gateway is loopback-only; non-loopback endpoints "
                "are forbidden (no production gateway connection)")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise TransportConfigurationError("port must be 1..65535")
        if token is None:
            if token_file is None:
                raise TransportConfigurationError(
                    "A separate command gateway token or token file is required")
            token = load_command_token_file(token_file)
        if not isinstance(token, str) or not token.strip():
            raise TransportConfigurationError("command gateway token is required")
        if isinstance(network_timeout_s, bool) or \
                not isinstance(network_timeout_s, (int, float)) or \
                network_timeout_s <= 0:
            raise TransportConfigurationError(
                "network_timeout_s must be a positive finite number")
        self.address = address.strip()
        self.port = port
        self._token = token
        self.network_timeout_s = float(network_timeout_s)
        self.policy = policy or BenchCommandPolicy()
        self.max_response_bytes = int(max_response_bytes)
        self.clock = clock
        self._connection = None
        self._lock = threading.Lock()
        self._transaction_lock = threading.Lock()
        self._disconnected = False
        self._cancel_event = threading.Event()
        self.gateway_session_id: str | None = None
        self.session_id: str | None = None
        self.diagnostics_data = {
            "transactions": 0,
            "successful_requests": 0,
            "failed_requests": 0,
            "network_timeouts": 0,
            "gateway_unavailable": 0,
            "authentication_failures": 0,
            "outcome_unknown_after_send": 0,
            "last_error": None,
            "last_error_category": None,
            "last_network_rtt_ms": None,
            "last_response_envelope": None,
            "last_response_status": None,
            "retries_performed": 0,
            "blind_retry_prohibited": True,
        }

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise TransportCancelledError("Bench command gateway operation cancelled")

    def cancel(self) -> None:
        self._cancel_event.set()

    def _ensure_connection(self):
        with self._lock:
            if self._disconnected:
                raise TransportConnectionLostError(
                    "Bench command gateway client is disconnected")
            if self._connection is not None:
                return self._connection
            connection = http.client.HTTPConnection(
                self.address, self.port, timeout=self.network_timeout_s)
            try:
                connection.connect()
            except (socket.timeout, TimeoutError) as exc:
                self.diagnostics_data["network_timeouts"] += 1
                raise TransportNetworkTimeoutError(
                    f"Command gateway network timeout: {exc}") from exc
            except (ConnectionError, OSError) as exc:
                self.diagnostics_data["gateway_unavailable"] += 1
                raise TransportGatewayUnavailableError(
                    f"Command gateway unavailable: {type(exc).__name__}: {exc}") from exc
            self._connection = connection
            return connection

    def _close_connection(self) -> None:
        with self._lock:
            connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def _request(self, method: str, path: str,
                 payload: Mapping[str, Any] | None) -> tuple[dict, int]:
        self._check_cancelled()
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":"),
                              sort_keys=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Connection": "keep-alive",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        request_sent = False
        started = self.clock()
        connection = self._ensure_connection()
        try:
            connection.request(method, path, body=body, headers=headers)
            request_sent = True
            response = connection.getresponse()
            raw = response.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                self._close_connection()
                raise TransportInvalidResponseError(
                    "Command gateway response exceeded bounded size")
            status = response.status
            network_rtt_ms = (self.clock() - started) * 1000.0
            if response.will_close:
                self._close_connection()
        except TransportError:
            raise
        except (socket.timeout, TimeoutError) as exc:
            self._close_connection()
            self.diagnostics_data["network_timeouts"] += 1
            self.diagnostics_data["failed_requests"] += 1
            if request_sent and method == "POST" and isinstance(payload, Mapping) and \
                    payload.get("operation") == "write":
                self.diagnostics_data["outcome_unknown_after_send"] += 1
            raise CommandGatewayClientError(
                f"Command gateway network timeout after request may have been sent: {exc}",
                category="gateway_timeout", outcome_unknown=request_sent) from exc
        except (ConnectionError, OSError, http.client.HTTPException) as exc:
            self._close_connection()
            self.diagnostics_data["gateway_unavailable"] += 1
            self.diagnostics_data["failed_requests"] += 1
            if request_sent and method == "POST" and isinstance(payload, Mapping) and \
                    payload.get("operation") == "write":
                self.diagnostics_data["outcome_unknown_after_send"] += 1
            raise CommandGatewayClientError(
                f"Command gateway communication failure after request may have been sent: "
                f"{type(exc).__name__}: {exc}",
                category="connection_lost", outcome_unknown=request_sent) from exc
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self._close_connection()
            raise TransportInvalidResponseError(
                f"Command gateway returned invalid JSON (HTTP {status})") from exc
        if not isinstance(envelope, dict):
            self._close_connection()
            raise TransportInvalidResponseError(
                "Command gateway response must be a JSON object")
        self.diagnostics_data["last_network_rtt_ms"] = round(network_rtt_ms, 3)
        self.diagnostics_data["last_response_envelope"] = envelope
        self.diagnostics_data["last_response_status"] = status
        if status in (401, 403):
            category = envelope.get("error_category") or "authentication_error"
            if category in ("authentication_error", "command_credential_required",
                            "forbidden_client") or status == 401:
                self.diagnostics_data["authentication_failures"] += 1
        return envelope, status

    def _check_envelope(self, envelope: dict, status: int, *, request_id: str,
                        operation: str) -> dict:
        if envelope.get("protocol") != COMMAND_PROTOCOL_VERSION:
            raise TransportInvalidResponseError(
                "Command gateway protocol version mismatch")
        envelope_request_id = envelope.get("request_id")
        if envelope_request_id != request_id:
            if not (envelope_request_id is None and
                    envelope.get("request_status") == "failure"):
                raise TransportInvalidResponseError(
                    "Command gateway request_id does not match request")
        gateway_session = envelope.get("gateway_session_id")
        if not isinstance(gateway_session, str) or not gateway_session:
            raise TransportInvalidResponseError(
                "Command gateway response is missing gateway_session_id")
        self.gateway_session_id = gateway_session
        if envelope.get("bench_only") is not True or \
                envelope.get("physical_inverter_connected") is not False:
            raise TransportInvalidResponseError(
                "Command gateway response is not explicitly labelled isolated bench-only")
        if envelope.get("physical_transmission") is not False:
            raise TransportInvalidResponseError(
                "Command gateway response did not assert physical_transmission=false")
        if envelope.get("execution_classification") != EXECUTION_ENVIRONMENT:
            raise TransportInvalidResponseError(
                "Command gateway response execution classification is not virtual_serial_bench")
        if envelope.get("request_status") == "failure":
            category = envelope.get("error_category")
            if not isinstance(category, str) or not category:
                raise TransportInvalidResponseError(
                    "Command gateway failure envelope lacks error_category")
            message = str(envelope.get("error_message") or category)
            exc_type = _ERROR_TO_EXCEPTION.get(category)
            if exc_type is TransportModbusExceptionError:
                code = envelope.get("modbus_exception_code")
                exc = TransportModbusExceptionError(
                    message, exception_code=code if isinstance(code, int) else None)
            elif exc_type is not None:
                exc = exc_type(message)
            else:
                exc = TransportConfigurationError(message)
            exc.gateway_error_category = category
            exc.gateway_session_id = gateway_session
            exc.gateway_envelope = dict(envelope)
            exc.outcome_unknown = bool(envelope.get("outcome_unknown"))
            exc.status = status
            raise exc
        if envelope.get("request_status") != "success":
            raise TransportInvalidResponseError(
                "Command gateway response lacks explicit success")
        if operation == "start_session" and \
                envelope.get("relay_credential_scope") != "control_write":
            raise TransportInvalidResponseError(
                "Command gateway session does not declare separate write scope")
        return envelope

    def _transact(self, method: str, path: str, payload: Mapping[str, Any] | None,
                  *, operation: str, request_id: str,
                  check_success: bool = True) -> dict:
        if not self._transaction_lock.acquire(blocking=False):
            raise TransportOwnershipError(
                "Overlapping bench command gateway requests are forbidden")
        try:
            if self._disconnected:
                raise TransportConnectionLostError(
                    "Bench command gateway client is disconnected")
            self.diagnostics_data["transactions"] += 1
            envelope, status = self._request(method, path, payload)
            try:
                if check_success:
                    self._check_envelope(envelope, status, request_id=request_id,
                                         operation=operation)
                self.diagnostics_data["successful_requests"] += 1
                self.diagnostics_data["last_error"] = None
                self.diagnostics_data["last_error_category"] = None
            except TransportError as exc:
                self.diagnostics_data["failed_requests"] += 1
                self.diagnostics_data["last_error"] = f"{type(exc).__name__}: {exc}"
                self.diagnostics_data["last_error_category"] = getattr(
                    exc, "gateway_error_category", classify_transport_exception(exc))
                raise
            return envelope
        finally:
            self._transaction_lock.release()

    def status(self) -> dict:
        request_id = str(uuid.uuid4())
        envelope = self._transact(
            "GET", COMMAND_STATUS_ENDPOINT, None,
            operation="status", request_id=request_id, check_success=False)
        if envelope.get("request_status") != "success":
            raise TransportInvalidResponseError("Command gateway status request failed")
        if envelope.get("protocol") != COMMAND_PROTOCOL_VERSION:
            raise TransportInvalidResponseError(
                "Command gateway status protocol mismatch")
        if envelope.get("bench_only") is not True or \
                envelope.get("physical_transmission") is not False:
            raise TransportInvalidResponseError(
                "Command gateway status is not explicitly bench-only")
        return envelope

    def start_session(self, *, session_id: str | None = None,
                      device_id: str | None = None,
                      firmware: str | None = None,
                      slave_id: int | None = None) -> dict:
        session_id = session_id or self.session_id or str(uuid.uuid4())
        device_id = device_id or self.policy.device_id
        firmware = firmware or self.policy.firmware
        slave_id = self.policy.slave_id if slave_id is None else slave_id
        try:
            self.policy.validate_identity(
                device_id=device_id, firmware=firmware, slave_id=slave_id)
        except BenchPolicyError as exc:
            raise TransportConfigurationError(str(exc)) from exc
        request_id = str(uuid.uuid4())
        payload = {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "session_id": session_id,
            "device_id": device_id,
            "firmware": firmware,
            "slave_id": slave_id,
        }
        envelope = self._transact(
            "POST", COMMAND_SESSION_ENDPOINT, payload,
            operation="start_session", request_id=request_id)
        self.session_id = session_id
        return envelope

    def stop_session(self, *, session_id: str | None = None) -> dict:
        session_id = session_id or self.session_id
        if not session_id:
            raise TransportConfigurationError("No active bench session to stop")
        request_id = str(uuid.uuid4())
        payload = {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "session_id": session_id,
        }
        return self._transact(
            "POST", COMMAND_SESSION_ENDPOINT, payload,
            operation="stop_session", request_id=request_id)

    def submit_write(self, plan: Mapping[str, Any], *, session_id: str | None = None,
                     nonce: str | None = None,
                     request_id: str | None = None) -> dict:
        session_id = session_id or self.session_id
        if not session_id:
            raise TransportConfigurationError(
                "No active bench session for write submission")
        if hasattr(plan, "to_dict"):
            plan_data = plan.to_dict()
        elif isinstance(plan, Mapping):
            plan_data = dict(plan)
        else:
            raise TransportConfigurationError("Command plan must be a plan or mapping")
        try:
            self.policy.validate_command(
                plan_data, slave_id=self.policy.slave_id,
                execution_environment=EXECUTION_ENVIRONMENT)
        except BenchPolicyError as exc:
            raise TransportConfigurationError(str(exc)) from exc
        request_id = request_id or str(uuid.uuid4())
        payload = {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "session_id": session_id,
            "nonce": nonce or str(uuid.uuid4()),
            "operation": "write",
            "device_id": self.policy.device_id,
            "firmware": self.policy.firmware,
            "slave_id": self.policy.slave_id,
            "command": plan_data,
        }
        return self._transact(
            "POST", COMMAND_ENDPOINT, payload,
            operation="write", request_id=request_id)

    def readback(self, address: int, width: int, *, session_id: str | None = None,
                 nonce: str | None = None,
                 request_id: str | None = None) -> dict:
        session_id = session_id or self.session_id
        if not session_id:
            raise TransportConfigurationError(
                "No active bench session for readback")
        try:
            self.policy.validate_readback(
                address=address, width=width, device_id=self.policy.device_id,
                firmware=self.policy.firmware, slave_id=self.policy.slave_id,
                execution_environment=EXECUTION_ENVIRONMENT)
        except BenchPolicyError as exc:
            raise TransportConfigurationError(str(exc)) from exc
        request_id = request_id or str(uuid.uuid4())
        payload = {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "session_id": session_id,
            "nonce": nonce or str(uuid.uuid4()),
            "operation": "readback",
            "device_id": self.policy.device_id,
            "firmware": self.policy.firmware,
            "slave_id": self.policy.slave_id,
            "register_address": address,
            "register_width": width,
        }
        return self._transact(
            "POST", COMMAND_ENDPOINT, payload,
            operation="readback", request_id=request_id)

    def diagnostics(self) -> dict:
        result = dict(self.diagnostics_data)
        result.update({
            "address": self.address,
            "port": self.port,
            "loopback_only": True,
            "retry_policy": "no_automatic_retry",
            "connected": self._connection is not None,
            "disconnected": self._disconnected,
        })
        return result

    def disconnect(self) -> None:
        self._disconnected = True
        self._close_connection()
