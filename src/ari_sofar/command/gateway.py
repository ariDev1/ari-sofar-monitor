"""Separate restricted command gateway for isolated virtual-serial bench.

This module is NOT imported by the production read-only gateway server and is
never deployed on Omarchy in Phase 5.  It exposes a separate protocol endpoint,
requires a separate command credential, server-side short-lived grants and an
explicit session lifecycle, and can only instantiate a transport whose serial
path has already passed fail-closed virtual-PTY isolation.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hmac
import ipaddress
import json
import logging
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Mapping

from aiohttp import web

from ..gateway.security import token_matches
from ari_sofar.control.gateway_auth import (WriteAuthorizationGrant,
                                             WRITE_CREDENTIAL_SCOPE)
from ari_sofar.control.ownership import (BENCH_CONTROL, ControlOwnershipError,
                                         ControlOwnershipRegistry)
from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.gateway.security import TokenFileError, load_owner_only_token
from ari_sofar.transport.errors import (
    TransportCancelledError, TransportConfigurationError,
    TransportConnectionLostError, TransportError, TransportInvalidResponseError,
    TransportModbusExceptionError, TransportOwnershipError, TransportProtocolError,
    TransportTimeoutError, classify_transport_exception,
)
from ari_sofar.transport.modbus_rtu import (
    ModbusRtuTransport, RECOVERY_WINDOW_S, build_fc03_request,
)

from .config import CommandGatewayConfig
from .policy import (BenchCommandPolicy, BenchPolicyError, COMMAND_ENDPOINT,
                     COMMAND_PROTOCOL_VERSION, COMMAND_SESSION_ENDPOINT,
                     COMMAND_STATUS_ENDPOINT, EXECUTION_ENVIRONMENT,
                     MAX_GRANT_VALIDITY_S)

_LOGGER = logging.getLogger("ari_sofar.command.gateway")
_APP_RUNTIME_KEY = web.AppKey("command_gateway_runtime", object)

_ERROR_STATUS = {
    "invalid_request": 400,
    "invalid_json": 400,
    "unsupported_protocol": 400,
    "authentication_error": 401,
    "command_credential_required": 401,
    "forbidden_client": 403,
    "bench_policy_rejected": 403,
    "command_not_authorized": 403,
    "session_not_active": 403,
    "ownership_required": 403,
    "register_not_allowed": 403,
    "rate_limited": 429,
    "replay_nonce_detected": 409,
    "request_id_conflict": 409,
    "duplicate_in_flight": 409,
    "session_already_active": 409,
    "session_not_found": 404,
    "gateway_busy": 503,
    "gateway_unavailable": 503,
    "write_not_transmitted": 502,
    "write_outcome_unknown": 504,
    "gateway_timeout": 504,
    "modbus_exception": 502,
    "communication_error": 502,
    "payload_too_large": 413,
    "gateway_internal_error": 500,
}


class CommandChannel:
    """One isolated serial channel with a fixed reviewed write/readback policy."""

    def __init__(self, config: CommandGatewayConfig, *, serial_factory=None):
        self.config = config
        self.policy = config.policy
        self._serial_factory = serial_factory
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._transport: ModbusRtuTransport | None = None
        self._closed = False
        self._recovery_until = 0.0
        self.statistics = {
            "write_requests": 0,
            "write_successful": 0,
            "write_failed": 0,
            "readback_requests": 0,
            "readback_successful": 0,
            "readback_failed": 0,
            "busy_rejections": 0,
            "recovery_rejections": 0,
        }
        self._last_failure_category: str | None = None
        self._last_failure_message: str | None = None

    def _timing_base(self, *, serial_call_ms: float | None = None,
                     channel_wait_ms: float = 0.0,
                     processing_ms: float = 0.0,
                     diagnostics: dict | None = None) -> dict:
        diag = diagnostics or {}
        effective_gap_ms = round(
            self.config.bench.serial_min_gap_ms,
            3)
        return {
            "gateway_processing_ms": round(processing_ms, 3),
            "channel_wait_ms": round(channel_wait_ms, 3),
            "serial_latency_ms": (None if serial_call_ms is None
                                  else round(serial_call_ms, 3)),
            "serial_response_latency_ms": diag.get("last_response_latency_ms"),
            "configured_min_gap_ms": self.config.bench.serial_min_gap_ms,
            "effective_min_gap_ms": diag.get("effective_min_gap_ms",
                                              effective_gap_ms),
            "observed_host_gap_ms": diag.get("last_host_observed_gap_ms"),
            "serial_min_gap_ms": self.config.bench.serial_min_gap_ms,
            "serial_timeout_s": self.config.bench.serial_timeout_s,
        }

    def _failure_from_exception(self, exc: BaseException, *, operation: str,
                                address: int, width: int,
                                channel_wait_ms: float,
                                processing_started: float,
                                diagnostics: dict | None = None) -> dict:
        category = classify_transport_exception(exc)
        raw_request_hex = getattr(exc, "raw_request_hex", None)
        raw_response_hex = getattr(exc, "raw_response_hex", None)
        raw_bytes = getattr(exc, "raw_bytes", None)
        if raw_response_hex is None and isinstance(raw_bytes, (bytes, bytearray)):
            raw_response_hex = bytes(raw_bytes).hex(" ").upper()
        exception_code = getattr(exc, "exception_code", None)
        exception_text = None
        serial_attempted = bool(getattr(exc, "serial_write_attempted", False))
        outcome = "unknown_execution_outcome"
        outcome_unknown = True
        if isinstance(exc, TransportModbusExceptionError):
            category = "modbus_exception"
            outcome = "modbus_exception"
            outcome_unknown = False
            exception_text = str(exc)
        elif isinstance(exc, (TransportConfigurationError, TransportOwnershipError)):
            category = ("ownership_required" if isinstance(
                exc, TransportOwnershipError) else category)
            outcome = "not_transmitted"
            outcome_unknown = False
        elif isinstance(exc, TransportTimeoutError):
            category = "write_outcome_unknown" if operation == "write" else "communication_error"
            outcome = ("unknown_execution_outcome" if operation == "write"
                       else "communication_error")
            outcome_unknown = operation == "write"
        elif isinstance(exc, TransportConnectionLostError):
            category = "write_outcome_unknown" if operation == "write" else "communication_error"
            outcome = ("unknown_execution_outcome" if operation == "write"
                       else "communication_error")
            outcome_unknown = operation == "write"
        elif isinstance(exc, (TransportInvalidResponseError, TransportProtocolError,
                              TransportCancelledError)):
            category = "write_outcome_unknown" if operation == "write" else "communication_error"
            outcome = ("unknown_execution_outcome" if operation == "write"
                       else "communication_error")
            outcome_unknown = operation == "write"
        result = {
            "request_status": "failure",
            "operation": operation,
            "outcome": outcome,
            "outcome_unknown": bool(outcome_unknown),
            "write_acknowledged": False,
            "applied": False,
            "register_address": address,
            "quantity": width,
            "error_category": category,
            "error_message": f"{type(exc).__name__}: {exc}",
            "serial_transmission": bool(serial_attempted),
            "physical_transmission": False,
            "execution_classification": self.policy.execution_classification,
            "timing": self._timing_base(
                channel_wait_ms=channel_wait_ms,
                processing_ms=(time.monotonic() - processing_started) * 1000.0,
                diagnostics=diagnostics or {}),
        }
        if raw_request_hex is not None:
            result["raw_request_hex"] = raw_request_hex
        if raw_response_hex is not None:
            result["raw_response_hex"] = raw_response_hex
        if isinstance(exception_code, int):
            result["modbus_exception_code"] = exception_code
        if isinstance(exception_text, str):
            result["modbus_exception"] = exception_text
        return result

    def _transport_or_open(self) -> ModbusRtuTransport:
        if self._transport is None:
            self._transport = ModbusRtuTransport(
                self.config.bench.serial_path,
                slave_id=self.config.bench.slave_id,
                serial_baud=self.config.bench.serial_baud,
                serial_bytesize=self.config.bench.serial_bytesize,
                serial_parity=self.config.bench.serial_parity,
                serial_stopbits=self.config.bench.serial_stopbits,
                serial_timeout_s=self.config.bench.serial_timeout_s,
                serial_min_gap_ms=self.config.bench.serial_min_gap_ms,
                allow_writes=True,
                write_allowlist=self.policy.allowed_ranges,
                allow_fc06=self.policy.allow_fc06,
                serial_factory=self._serial_factory)
        return self._transport

    def _handle_post_failure(self, exc: BaseException, failure_at: float) -> None:
        diagnostics = self._transport.diagnostics() if self._transport else {}
        quarantined = (isinstance(exc, TransportCancelledError) or
                       diagnostics.get("quarantined", False) or
                       not isinstance(exc, TransportModbusExceptionError))
        if quarantined and self._transport is not None:
            try:
                self._transport.disconnect()
            except Exception:
                pass
            self._transport = None
            self._recovery_until = failure_at + max(
                self.config.bench.serial_min_gap_ms / 1000.0,
                self.config.bench.recovery_window_s, RECOVERY_WINDOW_S)
        with self._state_lock:
            self._last_failure_category = classify_transport_exception(exc)
            self._last_failure_message = f"{type(exc).__name__}: {exc}"

    def _common_failure_check(self, operation: str, processing_started: float):
        if self._closed:
            return self._simple_failure("gateway_unavailable",
                                        "Bench command channel is closing",
                                        operation, processing_started)
        now = time.monotonic()
        if now < self._recovery_until:
            with self._state_lock:
                self.statistics["recovery_rejections"] += 1
            return self._simple_failure(
                "gateway_busy",
                "Serial channel is quarantined for conservative recovery; "
                "no request was transmitted",
                operation, processing_started, outcome="not_transmitted",
                outcome_unknown=False, quarantine_remaining_ms=(
                    self._recovery_until - now) * 1000.0)
        return None

    def _simple_failure(self, category: str, message: str, operation: str,
                        processing_started: float, *, outcome: str = "not_transmitted",
                        outcome_unknown: bool = False, address=None,
                        width=None, **extra) -> dict:
        result = {
            "request_status": "failure", "operation": operation,
            "outcome": outcome, "outcome_unknown": bool(outcome_unknown),
            "write_acknowledged": False, "applied": False,
            "error_category": category, "error_message": message,
            "serial_transmission": False, "physical_transmission": False,
            "execution_classification": self.policy.execution_classification,
            "timing": self._timing_base(
                processing_ms=(time.monotonic() - processing_started) * 1000.0),
        }
        if address is not None:
            result["register_address"] = address
        if width is not None:
            result["quantity"] = width
        result.update(extra)
        return result

    def execute_write(self, *, address: int, words: list[int],
                      function_code: int) -> dict:
        started = time.monotonic()
        if (address, len(words)) not in self.policy.allowed_ranges:
            return self._simple_failure(
                "bench_policy_rejected", "Write target outside reviewed bench groups",
                "write", started, address=address, width=len(words))
        if function_code == 16:
            if len(words) < 1 or len(words) > 123:
                return self._simple_failure(
                    "bench_policy_rejected", "FC16 word count out of range",
                    "write", started, address=address, width=len(words))
        elif function_code == 6:
            if not self.policy.allow_fc06 or len(words) != 1 or address != 0x1110:
                return self._simple_failure(
                    "bench_policy_rejected", "FC06 is not permitted by bench policy",
                    "write", started, address=address, width=len(words))
        else:
            return self._simple_failure(
                "bench_policy_rejected", "Unsupported write function code",
                "write", started, address=address, width=len(words))
        common = self._common_failure_check("write", started)
        if common is not None:
            return common
        with self._state_lock:
            self.statistics["write_requests"] += 1
        wait_started = time.monotonic()
        acquired = self._lock.acquire(blocking=False)
        channel_wait_ms = (time.monotonic() - wait_started) * 1000.0
        if not acquired:
            with self._state_lock:
                self.statistics["busy_rejections"] += 1
            return self._simple_failure(
                "gateway_busy", "Bench serial channel has an active transaction",
                "write", started, address=address, width=len(words))
        try:
            common = self._common_failure_check("write", started)
            if common is not None:
                return common
            diagnostics = None
            try:
                transport = self._transport_or_open()
                diagnostics = transport.diagnostics()
            except Exception as exc:
                failure_at = time.monotonic()
                with self._state_lock:
                    self.statistics["write_failed"] += 1
                return self._failure_from_exception(
                    exc, operation="write", address=address, width=len(words),
                    channel_wait_ms=channel_wait_ms,
                    processing_started=started, diagnostics=diagnostics)
            serial_started = time.monotonic()
            try:
                if function_code == 16:
                    result = transport.write_multiple_registers(address, words)
                else:
                    result = transport.write_single_register(address, words[0])
            except Exception as exc:
                failure_at = time.monotonic()
                serial_call_ms = (failure_at - serial_started) * 1000.0
                diagnostics = transport.diagnostics()
                self._handle_post_failure(exc, failure_at)
                with self._state_lock:
                    self.statistics["write_failed"] += 1
                    self._last_failure_category = classify_transport_exception(exc)
                    self._last_failure_message = f"{type(exc).__name__}: {exc}"
                result = self._failure_from_exception(
                    exc, operation="write", address=address, width=len(words),
                    channel_wait_ms=channel_wait_ms,
                    processing_started=started, diagnostics=diagnostics)
                result["timing"]["serial_latency_ms"] = round(serial_call_ms, 3)
                return result
            completed = time.monotonic()
            diagnostics = transport.diagnostics()
            with self._state_lock:
                self.statistics["write_successful"] += 1
                self._last_failure_category = None
                self._last_failure_message = None
                self._recovery_until = 0.0
            return {
                "request_status": "success",
                "operation": "write",
                "communication_outcome": "success",
                "outcome": "accepted",
                "outcome_unknown": False,
                "write_acknowledged": True,
                "applied": True,
                "register_address": address,
                "quantity": len(words),
                "function_code": function_code,
                "words": list(words),
                "raw_request_hex": result.get("raw_request_hex"),
                "raw_response_hex": result.get("raw_response_hex"),
                "serial_transmission": True,
                "physical_transmission": False,
                "execution_classification": self.policy.execution_classification,
                "timing": self._timing_base(
                    serial_call_ms=(completed - serial_started) * 1000.0,
                    channel_wait_ms=channel_wait_ms,
                    processing_ms=(completed - started) * 1000.0,
                    diagnostics=diagnostics),
                "bench_only": True,
                "physical_inverter_connected": False,
            }
        finally:
            self._lock.release()

    def execute_readback(self, *, address: int, width: int) -> dict:
        started = time.monotonic()
        try:
            self.policy.validate_readback(
                address=address, width=width,
                device_id=self.policy.device_id,
                firmware=self.policy.firmware,
                slave_id=self.policy.slave_id,
                execution_environment=EXECUTION_ENVIRONMENT)
        except BenchPolicyError as exc:
            return self._simple_failure(
                "bench_policy_rejected", str(exc), "readback", started,
                address=address, width=width)
        common = self._common_failure_check("readback", started)
        if common is not None:
            return common
        with self._state_lock:
            self.statistics["readback_requests"] += 1
        wait_started = time.monotonic()
        acquired = self._lock.acquire(blocking=False)
        channel_wait_ms = (time.monotonic() - wait_started) * 1000.0
        if not acquired:
            with self._state_lock:
                self.statistics["busy_rejections"] += 1
            return self._simple_failure(
                "gateway_busy", "Bench serial channel has an active transaction",
                "readback", started, address=address, width=width)
        try:
            common = self._common_failure_check("readback", started)
            if common is not None:
                return common
            diagnostics = None
            try:
                transport = self._transport_or_open()
                diagnostics = transport.diagnostics()
            except Exception as exc:
                with self._state_lock:
                    self.statistics["readback_failed"] += 1
                return self._failure_from_exception(
                    exc, operation="readback", address=address, width=width,
                    channel_wait_ms=channel_wait_ms,
                    processing_started=started, diagnostics=diagnostics)
            serial_started = time.monotonic()
            try:
                words = transport.read_holding_registers(address, width)
            except Exception as exc:
                failure_at = time.monotonic()
                diagnostics = transport.diagnostics()
                self._handle_post_failure(exc, failure_at)
                with self._state_lock:
                    self.statistics["readback_failed"] += 1
                    self._last_failure_category = classify_transport_exception(exc)
                    self._last_failure_message = f"{type(exc).__name__}: {exc}"
                return self._failure_from_exception(
                    exc, operation="readback", address=address, width=width,
                    channel_wait_ms=channel_wait_ms,
                    processing_started=started, diagnostics=diagnostics)
            completed = time.monotonic()
            diagnostics = transport.diagnostics()
            with self._state_lock:
                self.statistics["readback_successful"] += 1
                self._last_failure_category = None
                self._last_failure_message = None
                self._recovery_until = 0.0
            result = {
                "request_status": "success",
                "operation": "readback",
                "communication_outcome": "success",
                "outcome": "readback_success",
                "outcome_unknown": False,
                "write_acknowledged": False,
                "applied": False,
                "register_address": address,
                "quantity": width,
                "raw_words": list(words),
                "raw_request_hex": diagnostics.get("last_read_request_hex"),
                "raw_response_hex": diagnostics.get("last_read_response_hex"),
                "serial_transmission": True,
                "physical_transmission": False,
                "execution_classification": self.policy.execution_classification,
                "timing": self._timing_base(
                    serial_call_ms=(completed - serial_started) * 1000.0,
                    channel_wait_ms=channel_wait_ms,
                    processing_ms=(completed - started) * 1000.0,
                    diagnostics=diagnostics),
                "bench_only": True,
                "physical_inverter_connected": False,
            }
            return result
        finally:
            self._lock.release()

    def status_snapshot(self) -> dict:
        with self._state_lock:
            stats = dict(self.statistics)
            return {
                "channel": "bench_virtual_serial",
                "serial_path": self.config.bench.serial_path,
                "authorized_slave_id": self.policy.slave_id,
                "allowed_groups": list(self.policy.allowed_groups),
                "session_active": self._transport is not None,
                "busy": self._lock.locked(),
                "last_failure_category": self._last_failure_category,
                "last_failure_message": self._last_failure_message,
                "statistics": stats,
                "bench_only": True,
                "physical_inverter_connected": False,
            }

    def close(self, *, timeout_s: float = 5.0) -> None:
        with self._state_lock:
            self._closed = True
        acquired = self._lock.acquire(timeout=max(0.0, timeout_s))
        if not acquired:
            return
        try:
            if self._transport is not None:
                self._transport.disconnect()
                self._transport = None
        finally:
            self._lock.release()


@dataclass
class ActiveBenchSession:
    grant: WriteAuthorizationGrant
    lease: Any
    started_at: datetime
    expires_monotonic: float
    used_nonces: set[str] = field(default_factory=set)
    command_times: list[float] = field(default_factory=list)
    command_count: int = 0
    readback_count: int = 0
    stopped: bool = False
    audit_session_id: str | None = None
    monitor_owns_channel: bool = False


class CommandGatewayRuntime:
    def __init__(self, config: CommandGatewayConfig, *, token: str,
                 grants=None, serial_factory=None, audit_store=None,
                 ownership_registry: ControlOwnershipRegistry | None = None,
                 clock=time.monotonic, wall_clock=None,
                 monitor_owns_channel: bool = False):
        if not token:
            raise ValueError("Command gateway requires a separate command token")
        self.config = config
        self.policy = config.policy
        self.gateway_session_id = uuid.uuid4().hex
        self.token = token
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.ownership = ownership_registry or ControlOwnershipRegistry()
        self.monitor_owns_channel = bool(monitor_owns_channel)
        self.audit_store = audit_store
        grant_list = tuple(grants if grants is not None else config.grants)
        self.grants_by_session = {}
        self.grants_by_id = {}
        for grant in grant_list:
            if grant.session_id in self.grants_by_session:
                raise ValueError("Duplicate grant session_id")
            if grant.grant_id in self.grants_by_id:
                raise ValueError("Duplicate grant_id")
            self.grants_by_session[grant.session_id] = grant
            self.grants_by_id[grant.grant_id] = grant
            if grant.device_id != self.policy.device_id or \
                    grant.slave_id != self.policy.slave_id:
                raise ValueError("Grant identity does not match bench policy")
            issued = parse_timestamp(grant.issued_at)
            expires = parse_timestamp(grant.expires_at)
            if issued is None or expires is None or expires <= issued:
                raise ValueError("Grant requires valid issued_at/expires_at")
            if (expires - issued).total_seconds() > MAX_GRANT_VALIDITY_S:
                raise ValueError(
                    f"Grant validity exceeds short-lived bench maximum ({MAX_GRANT_VALIDITY_S:g} s)")
            if any(item not in self.policy.allowed_ranges
                   for item in grant.register_ranges):
                raise ValueError("Grant register range outside bench policy")
            if any(code not in ({16} | ({6} if self.policy.allow_fc06 else set()))
                   for code in grant.function_codes):
                raise ValueError("Grant function code outside bench policy")
        self.channel = CommandChannel(config, serial_factory=serial_factory)
        self.sessions: dict[str, ActiveBenchSession] = {}
        self.used_request_ids: OrderedDict[str, tuple[str, tuple[int, dict]]] = OrderedDict()
        self.used_request_ids_lock = threading.RLock()

    def _now(self) -> datetime:
        current = self.wall_clock()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current

    def _prune_sessions(self) -> None:
        now_wall = self._now()
        now_mono = self.clock()
        for session_id, session in list(self.sessions.items()):
            expired = (session.stopped or
                       now_mono >= session.expires_monotonic or
                       parse_timestamp(session.grant.expires_at) is None or
                       parse_timestamp(session.grant.expires_at) <= now_wall)
            if not expired:
                continue
            self._release_session(session_id, session,
                                  status="expired" if not session.stopped else "stopped",
                                  expired=not session.stopped)

    def _release_session(self, session_id: str, session: ActiveBenchSession, *,
                         status: str, expired: bool = False) -> None:
        session.stopped = True
        try:
            self.ownership.release(session.lease, now=self.clock())
        except Exception:
            pass
        if self.audit_store is not None and session.audit_session_id is not None:
            try:
                self.audit_store.record_event(
                    session.audit_session_id,
                    "bench_gateway_session_expired" if expired
                    else "bench_gateway_session_closed",
                    {"session_id": session_id, "expired": expired,
                     "execution_classification": "virtual_serial_bench",
                     "physical_transmission": False})
                self.audit_store.finish_session(
                    session.audit_session_id, status=status)
            except Exception:
                pass
        self.sessions.pop(session_id, None)

    def _failure(self, category: str, message: str, *, request_id=None,
                 status: int | None = None, **extra) -> tuple[int, dict]:
        envelope = {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "gateway_session_id": self.gateway_session_id,
            "request_status": "failure",
            "error_category": category,
            "error_message": message,
            "gateway_status": "reachable",
            "bench_only": True,
            "physical_inverter_connected": False,
            "physical_transmission": False,
            "execution_classification": "virtual_serial_bench",
        }
        envelope.update(extra)
        return (status if status is not None else _ERROR_STATUS.get(category, 400),
                envelope)

    def _check_grant_time(self, grant: WriteAuthorizationGrant) -> str | None:
        if grant.revoked:
            return "write_grant_revoked"
        now = self._now()
        issued = parse_timestamp(grant.issued_at)
        expires = parse_timestamp(grant.expires_at)
        if issued is None or expires is None or now < issued or now >= expires:
            return "write_grant_expired_or_invalid"
        return None

    def start_session(self, payload: Mapping[str, Any]) -> tuple[int, dict]:
        self._prune_sessions()
        request_id = payload.get("request_id")
        allowed = {"protocol", "request_id", "session_id", "device_id",
                   "firmware", "slave_id"}
        if not isinstance(payload, Mapping) or set(payload) - allowed:
            return self._failure("invalid_request",
                                 "Unsupported session request field(s)",
                                 request_id=request_id)
        if payload.get("protocol") != COMMAND_PROTOCOL_VERSION:
            return self._failure("unsupported_protocol",
                                 "Unsupported command gateway protocol",
                                 request_id=request_id)
        if not isinstance(request_id, str) or not request_id.strip():
            return self._failure("invalid_request", "request_id is required")
        session_id = payload.get("session_id")
        if not isinstance(session_id, str) or not session_id.strip():
            return self._failure("invalid_request", "session_id is required",
                                 request_id=request_id)
        grant = self.grants_by_session.get(session_id)
        if grant is None:
            return self._failure("command_not_authorized",
                                 "Control session is not authorized",
                                 request_id=request_id)
        try:
            self.policy.validate_identity(
                device_id=payload.get("device_id"),
                firmware=payload.get("firmware"),
                slave_id=payload.get("slave_id"))
        except BenchPolicyError as exc:
            return self._failure("bench_policy_rejected", str(exc),
                                 request_id=request_id)
        if payload.get("device_id") != grant.device_id or \
                payload.get("slave_id") != grant.slave_id:
            return self._failure("command_not_authorized",
                                 "Device/slave does not match control grant",
                                 request_id=request_id)
        invalid = self._check_grant_time(grant)
        if invalid:
            return self._failure("command_not_authorized", invalid,
                                 request_id=request_id)
        existing = self.sessions.get(session_id)
        if existing is not None and not existing.stopped:
            return self._failure("session_already_active",
                                 "Control session is already active",
                                 request_id=request_id)
        if self.sessions:
            return self._failure("ownership_required",
                                 "Another bench control session is active",
                                 request_id=request_id)
        remaining = (parse_timestamp(grant.expires_at) - self._now()).total_seconds()
        ttl = max(0.1, min(remaining, MAX_GRANT_VALIDITY_S))
        try:
            lease = self.ownership.acquire(
                grant.device_id, BENCH_CONTROL,
                owner_id="bench-command-gateway", session_id=session_id,
                ttl_s=ttl, now=self.clock(),
                monitor_owns_channel=self.monitor_owns_channel)
        except ControlOwnershipError as exc:
            return self._failure("ownership_required", str(exc),
                                 request_id=request_id)
        session = ActiveBenchSession(
            grant=grant, lease=lease, started_at=self._now(),
            expires_monotonic=self.clock() + ttl,
            monitor_owns_channel=self.monitor_owns_channel)
        if self.audit_store is not None:
            try:
                session.audit_session_id = self.audit_store.begin_session(
                    device_id=grant.device_id, firmware=self.policy.firmware,
                    operator=grant.operator,
                    authorization={
                        "grant_id": grant.grant_id,
                        "session_id": grant.session_id,
                        "experiment_id": grant.experiment_id,
                        "execution_classification": "virtual_serial_bench",
                        "physical_transmission": False},
                    execution_classification="virtual_serial_bench")
                self.audit_store.record_event(
                    session.audit_session_id, "bench_gateway_session_started",
                    {"session_id": session_id, "device_id": grant.device_id,
                     "slave_id": grant.slave_id,
                     "execution_classification": "virtual_serial_bench",
                     "physical_transmission": False})
            except Exception:
                session.audit_session_id = None
        self.sessions[session_id] = session
        return 200, {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "gateway_session_id": self.gateway_session_id,
            "request_status": "success",
            "operation": "session_start",
            "session_id": session_id,
            "device_id": grant.device_id,
            "slave_id": grant.slave_id,
            "relay_credential_scope": WRITE_CREDENTIAL_SCOPE,
            "expires_at": grant.expires_at,
            "execution_classification": "virtual_serial_bench",
            "bench_only": True,
            "physical_inverter_connected": False,
            "physical_transmission": False,
            "ownership": lease.to_dict(self.clock()),
            "policy": self.policy.summary(),
        }

    def stop_session(self, payload: Mapping[str, Any]) -> tuple[int, dict]:
        self._prune_sessions()
        request_id = payload.get("request_id")
        allowed = {"protocol", "request_id", "session_id"}
        if not isinstance(payload, Mapping) or set(payload) - allowed or \
                payload.get("protocol") != COMMAND_PROTOCOL_VERSION:
            return self._failure("invalid_request", "Invalid stop_session request",
                                 request_id=request_id)
        session_id = payload.get("session_id")
        session = self.sessions.get(session_id)
        if session is None:
            return self._failure("session_not_found", "Bench session is not active",
                                 request_id=request_id)
        self._release_session(session_id, session, status="stopped")
        return 200, {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_id": request_id,
            "gateway_session_id": self.gateway_session_id,
            "request_status": "success",
            "operation": "session_stop",
            "session_id": session_id,
            "stopped": True,
            "execution_classification": "virtual_serial_bench",
            "bench_only": True,
            "physical_inverter_connected": False,
            "physical_transmission": False,
        }

    @staticmethod
    def _plan_values(plan: Mapping[str, Any]) -> dict[str, float]:
        proposed = plan.get("proposed_value")
        if not isinstance(proposed, Mapping):
            return {}
        values = {}
        for key, value in proposed.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            values[key] = float(value)
        return values

    def process_command(self, payload: Mapping[str, Any]) -> tuple[int, dict]:
        self._prune_sessions()
        request_id = payload.get("request_id") if isinstance(payload, Mapping) else None
        if not isinstance(payload, Mapping):
            return self._failure("invalid_request", "JSON object required")
        if payload.get("protocol") != COMMAND_PROTOCOL_VERSION:
            return self._failure("unsupported_protocol",
                                 "Unsupported command gateway protocol",
                                 request_id=request_id)
        if not isinstance(request_id, str) or not request_id.strip() or \
                len(request_id) > 128 or any(
                    ord(c) < 32 or ord(c) > 126 for c in request_id):
            return self._failure("invalid_request",
                                 "request_id must be bounded printable text")
        nonce = payload.get("nonce")
        if not isinstance(nonce, str) or not nonce.strip() or len(nonce) > 128 or \
                any(ord(c) < 32 or ord(c) > 126 for c in nonce):
            return self._failure("invalid_request",
                                 "nonce must be bounded printable text",
                                 request_id=request_id)
        operation = payload.get("operation")
        if operation == "write":
            allowed = {"protocol", "request_id", "session_id", "nonce",
                       "operation", "device_id", "firmware", "slave_id",
                       "command"}
        elif operation == "readback":
            allowed = {"protocol", "request_id", "session_id", "nonce",
                       "operation", "device_id", "firmware", "slave_id",
                       "register_address", "register_width"}
        else:
            return self._failure("invalid_request",
                                 "operation must be write or readback",
                                 request_id=request_id)
        extra = sorted(set(payload) - allowed)
        missing = sorted(allowed - set(payload))
        if extra or missing:
            return self._failure(
                "invalid_request",
                "Command request field mismatch"
                + (f"; unsupported: {', '.join(extra)}" if extra else "")
                + (f"; missing: {', '.join(missing)}" if missing else ""),
                request_id=request_id)
        session_id = payload.get("session_id")
        session = self.sessions.get(session_id) if isinstance(session_id, str) else None
        if session is None:
            return self._failure("session_not_active",
                                 "Bench control session is not active",
                                 request_id=request_id)
        grant = session.grant
        invalid = self._check_grant_time(grant)
        if invalid:
            self._release_session(session_id, session, status="expired",
                                  expired=True)
            return self._failure("command_not_authorized", invalid,
                                 request_id=request_id)
        try:
            self.ownership.assert_active(
                session.lease, device_id=grant.device_id,
                allowed_modes={BENCH_CONTROL}, now=self.clock())
        except ControlOwnershipError as exc:
            return self._failure("ownership_required", str(exc),
                                 request_id=request_id)
        try:
            self.policy.validate_identity(
                device_id=payload.get("device_id"),
                firmware=payload.get("firmware"),
                slave_id=payload.get("slave_id"))
        except BenchPolicyError as exc:
            return self._failure("bench_policy_rejected", str(exc),
                                 request_id=request_id)
        if payload.get("device_id") != grant.device_id or \
                payload.get("slave_id") != grant.slave_id:
            return self._failure("command_not_authorized",
                                 "Device/slave does not match control grant",
                                 request_id=request_id)
        if nonce in session.used_nonces:
            return self._failure("replay_nonce_detected",
                                 "nonce was already used in this session",
                                 request_id=request_id)
        if operation == "write":
            plan = payload.get("command")
            try:
                group = self.policy.validate_command(
                    plan, slave_id=payload.get("slave_id"),
                    execution_environment=self.config.bench.environment)
            except BenchPolicyError as exc:
                return self._failure("bench_policy_rejected", str(exc),
                                     request_id=request_id)
            if plan.get("device_id") != grant.device_id or \
                    plan.get("firmware") != self.policy.firmware:
                return self._failure("command_not_authorized",
                                     "Plan identity does not match control session",
                                     request_id=request_id)
            if plan.get("function_code") not in grant.function_codes:
                return self._failure("command_not_authorized",
                                     "Function code not authorized by grant",
                                     request_id=request_id)
            target = (plan.get("register_address"), plan.get("register_width"))
            if target not in set(grant.register_ranges):
                return self._failure("register_not_allowed",
                                     "Register range not authorized by grant",
                                     request_id=request_id)
            values = self._plan_values(plan)
            for key, value in values.items():
                allowed_range = grant.value_ranges.get(key)
                if allowed_range is None:
                    return self._failure("command_not_authorized",
                                         f"Value field {key!r} not authorized",
                                         request_id=request_id)
                if not allowed_range[0] <= value <= allowed_range[1]:
                    return self._failure(
                        "command_not_authorized",
                        f"Value {key}={value} outside authorized range",
                        request_id=request_id)
            if session.command_count >= grant.max_commands:
                return self._failure("command_not_authorized",
                                     "Session command budget exhausted",
                                     request_id=request_id)
            now_mono = self.clock()
            recent = [stamp for stamp in session.command_times
                      if now_mono - stamp < 60.0]
            if len(recent) >= grant.max_rate_per_minute:
                return self._failure("rate_limited",
                                     "Session command rate exceeded",
                                     request_id=request_id)
            session.used_nonces.add(nonce)
            session.command_count += 1
            recent.append(now_mono)
            session.command_times = recent
            result = self.channel.execute_write(
                address=plan["register_address"],
                words=list(plan["raw_encoded_words"]),
                function_code=plan["function_code"])
            if result.get("request_status") == "success":
                envelope = {
                    "protocol": COMMAND_PROTOCOL_VERSION,
                    "request_id": request_id,
                    "gateway_session_id": self.gateway_session_id,
                    "request_status": "success",
                    "operation": "write",
                    "communication_outcome": "success",
                    "outcome": "accepted",
                    "outcome_unknown": False,
                    "write_acknowledged": True,
                    "session_id": session_id,
                    "device_id": grant.device_id,
                    "firmware": self.policy.firmware,
                    "slave_id": grant.slave_id,
                    "command_id": plan.get("command_id"),
                    "command_type": plan.get("command_type"),
                    "register_address": plan["register_address"],
                    "quantity": plan["register_width"],
                    "function_code": plan["function_code"],
                    "words": list(plan["raw_encoded_words"]),
                    "raw_request_hex": result.get("raw_request_hex"),
                    "raw_response_hex": result.get("raw_response_hex"),
                    "timing": result.get("timing"),
                    "serial_transmission": True,
                    "bench_only": True,
                    "physical_inverter_connected": False,
                    "physical_transmission": False,
                    "execution_classification": "virtual_serial_bench",
                    "group": group.name,
                }
                status = 200
            else:
                status, envelope = self._failure(
                    result.get("error_category", "communication_error"),
                    result.get("error_message", "Bench write failed"),
                    request_id=request_id,
                    outcome=result.get("outcome"),
                    outcome_unknown=bool(result.get("outcome_unknown")),
                    write_acknowledged=False,
                    session_id=session_id,
                    device_id=grant.device_id,
                    slave_id=grant.slave_id,
                    register_address=plan.get("register_address"),
                    quantity=plan.get("register_width"),
                    function_code=plan.get("function_code"),
                    raw_request_hex=result.get("raw_request_hex"),
                    raw_response_hex=result.get("raw_response_hex"),
                    modbus_exception_code=result.get("modbus_exception_code"),
                    modbus_exception=result.get("modbus_exception"),
                    timing=result.get("timing"),
                    serial_transmission=bool(result.get("serial_transmission")),
                    execution_classification="virtual_serial_bench")
                envelope["operation"] = "write"
            if self.audit_store is not None and session.audit_session_id:
                try:
                    self.audit_store.record_event(
                        session.audit_session_id, "bench_command_write",
                        {"plan": dict(plan), "gateway_response": envelope,
                         "execution_classification": "virtual_serial_bench",
                         "physical_transmission": False})
                    self.audit_store.record_command(
                        session.audit_session_id, command=plan,
                        validation_result={"group": group.name,
                                           "policy": "bench_policy_passed"},
                        simulated_transmission_result=envelope,
                        simulated_readback=None,
                        state_transitions=None,
                        execution_classification="virtual_serial_bench",
                        bench_transaction={
                            "raw_request_hex": envelope.get("raw_request_hex"),
                            "raw_response_hex": envelope.get("raw_response_hex"),
                            "response_duration_ms": result.get("timing", {}).get("serial_latency_ms"),
                            "outcome": envelope.get("outcome"),
                            "physical_transmission": False,
                            "bench_only": True,
                        })
                except Exception:
                    pass
            return status, envelope
        # readback operation
        address = payload.get("register_address")
        width = payload.get("register_width")
        try:
            group = self.policy.validate_readback(
                address=address, width=width,
                device_id=payload.get("device_id"),
                firmware=payload.get("firmware"),
                slave_id=payload.get("slave_id"),
                execution_environment=EXECUTION_ENVIRONMENT)
        except BenchPolicyError as exc:
            return self._failure("bench_policy_rejected", str(exc),
                                 request_id=request_id)
        if (address, width) not in set(grant.register_ranges):
            return self._failure("register_not_allowed",
                                 "Readback range not authorized by grant",
                                 request_id=request_id)
        session.used_nonces.add(nonce)
        session.readback_count += 1
        result = self.channel.execute_readback(address=address, width=width)
        if result.get("request_status") == "success":
            envelope = {
                "protocol": COMMAND_PROTOCOL_VERSION,
                "request_id": request_id,
                "gateway_session_id": self.gateway_session_id,
                "request_status": "success",
                "operation": "readback",
                "communication_outcome": "success",
                "outcome": "readback_success",
                "outcome_unknown": False,
                "write_acknowledged": False,
                "session_id": session_id,
                "device_id": grant.device_id,
                "firmware": self.policy.firmware,
                "slave_id": grant.slave_id,
                "register_address": address,
                "quantity": width,
                "raw_words": result.get("raw_words"),
                "raw_request_hex": result.get("raw_request_hex"),
                "raw_response_hex": result.get("raw_response_hex"),
                "timing": result.get("timing"),
                "serial_transmission": True,
                "bench_only": True,
                "physical_inverter_connected": False,
                "physical_transmission": False,
                "execution_classification": "virtual_serial_bench",
                "group": group.name,
            }
            status = 200
        else:
            status, envelope = self._failure(
                result.get("error_category", "communication_error"),
                result.get("error_message", "Bench readback failed"),
                request_id=request_id,
                outcome=result.get("outcome"),
                outcome_unknown=False,
                session_id=session_id,
                device_id=grant.device_id,
                slave_id=grant.slave_id,
                register_address=address,
                quantity=width,
                timing=result.get("timing"),
                raw_request_hex=result.get("raw_request_hex"),
                raw_response_hex=result.get("raw_response_hex"),
                serial_transmission=bool(result.get("serial_transmission")),
                execution_classification="virtual_serial_bench")
            envelope["operation"] = "readback"
        if self.audit_store is not None and session.audit_session_id:
            try:
                self.audit_store.record_event(
                    session.audit_session_id, "bench_command_readback",
                    {"register_address": address, "quantity": width,
                     "gateway_response": envelope,
                     "execution_classification": "virtual_serial_bench",
                     "physical_transmission": False})
            except Exception:
                pass
        return status, envelope

    def status(self) -> dict:
        self._prune_sessions()
        return {
            "protocol": COMMAND_PROTOCOL_VERSION,
            "request_status": "success",
            "gateway_session_id": self.gateway_session_id,
            "gateway_status": "reachable",
            "environment": EXECUTION_ENVIRONMENT,
            "bench_only": True,
            "physical_inverter_connected": False,
            "physical_transmission": False,
            "execution_classification": "virtual_serial_bench",
            "policy": self.policy.summary(),
            "isolation": self.config.bench.isolation,
            "channels": [self.channel.status_snapshot()],
            "sessions": [{
                "session_id": session_id,
                "device_id": session.grant.device_id,
                "slave_id": session.grant.slave_id,
                "command_count": session.command_count,
                "readback_count": session.readback_count,
                "max_commands": session.grant.max_commands,
                "expires_at": session.grant.expires_at,
                "stopped": session.stopped,
            } for session_id, session in self.sessions.items()],
            "ownership": self.ownership.snapshot(self.clock()),
            "note": ("Isolated virtual-serial bench only; physical inverter "
                     "execution is unavailable in Phase 5"),
        }

    def close(self) -> None:
        self._prune_sessions()
        for session_id, session in list(self.sessions.items()):
            self._release_session(session_id, session, status="interrupted")
        self.channel.close()


def _allowed_clients(config: CommandGatewayConfig):
    return tuple(ipaddress.ip_network(value, strict=False)
                 for value in config.server.allowed_clients)


def _client_allowed(remote: str | None, networks) -> bool:
    if not remote:
        return False
    try:
        address = ipaddress.ip_address(remote.split("%", 1)[0])
    except ValueError:
        return False
    return any(address in network for network in networks)


class _RateLimiter:
    def __init__(self, *, rate_per_second: float, burst: int):
        self.rate = float(rate_per_second)
        self.burst = int(burst)
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self.rejections = 0

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            tokens = min(float(self.burst),
                         tokens + max(0.0, now - last) * self.rate)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            else:
                self.rejections += 1
            self._buckets[key] = (tokens, now)
            self._buckets.move_to_end(key)
            while len(self._buckets) > 1024:
                self._buckets.popitem(last=False)
            return allowed


class _RequestRegistry:
    def __init__(self, *, ttl_s: float, max_entries: int):
        self.ttl_s = float(ttl_s)
        self.max_entries = int(max_entries)
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, dict] = OrderedDict()
        self.evictions = 0

    def _prune(self, now: float) -> None:
        for key in [key for key, entry in self._entries.items()
                    if entry["state"] == "completed" and now >= entry["expires"]]:
            self._entries.pop(key, None)

    def reserve(self, key: str, fingerprint: str):
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            existing = self._entries.get(key)
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    return "conflict", None
                if existing["state"] == "in_flight":
                    return "in_flight", None
                return "completed", existing.get("response")
            if len(self._entries) >= self.max_entries:
                for candidate in list(self._entries):
                    if self._entries[candidate]["state"] == "completed":
                        self._entries.pop(candidate, None)
                        self.evictions += 1
                        if len(self._entries) < self.max_entries:
                            break
            if len(self._entries) >= self.max_entries:
                return "capacity", None
            self._entries[key] = {
                "state": "in_flight", "fingerprint": fingerprint,
                "response": None, "expires": now + self.ttl_s,
            }
            return "new", None

    def complete(self, key: str, response) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                entry["state"] = "completed"
                entry["response"] = response
                entry["expires"] = time.monotonic() + self.ttl_s

    def snapshot(self) -> dict:
        with self._lock:
            self._prune(time.monotonic())
            return {
                "entries": len(self._entries),
                "max_entries": self.max_entries,
                "ttl_s": self.ttl_s,
                "evictions": self.evictions,
                "in_flight": sum(entry["state"] == "in_flight"
                                 for entry in self._entries.values()),
            }


def load_command_token(token_file: str | Path) -> str:
    try:
        return load_owner_only_token(token_file)
    except TokenFileError as exc:
        raise ValueError(str(exc)) from exc


def create_command_gateway_app(
    config: CommandGatewayConfig,
    *,
    token: str | None = None,
    grants=None,
    serial_factory=None,
    audit_store=None,
    ownership_registry: ControlOwnershipRegistry | None = None,
    clock=time.monotonic,
    wall_clock=None,
    monitor_owns_channel: bool = False,
) -> web.Application:
    command_token = token if token is not None else load_command_token(
        config.server.command_token_file)
    runtime = CommandGatewayRuntime(
        config, token=command_token, grants=grants,
        serial_factory=serial_factory, audit_store=audit_store,
        ownership_registry=ownership_registry, clock=clock,
        wall_clock=wall_clock, monitor_owns_channel=monitor_owns_channel)
    allowed_networks = _allowed_clients(config)
    limiter = _RateLimiter(rate_per_second=config.server.rate_limit_per_second,
                           burst=config.server.rate_limit_burst)
    registry = _RequestRegistry(
        ttl_s=config.server.duplicate_cache_ttl_s,
        max_entries=config.server.duplicate_cache_max_entries)
    executor = ThreadPoolExecutor(
        max_workers=max(2, config.server.max_concurrent_requests + 1),
        thread_name_prefix="ari-command-gateway")
    active_tasks: set[asyncio.Task] = set()
    state = {"active_requests": 0}

    app = web.Application(client_max_size=config.server.max_request_bytes)
    app[_APP_RUNTIME_KEY] = runtime  # exposed for read-only test inspection

    def failure(request_id, category, message, **extra):
        status, envelope = runtime._failure(
            category, message, request_id=request_id, **extra)
        return web.json_response(envelope, status=status)

    def check_client_and_token(request):
        if not _client_allowed(request.remote, allowed_networks):
            return failure(None, "forbidden_client",
                           "Client address is not permitted")
        header = request.headers.get("Authorization", "")
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not supplied or \
                not token_matches(supplied, command_token):
            return failure(None, "authentication_error",
                           "Separate command credential required or invalid")
        if not limiter.allow(request.remote or "unknown"):
            return failure(None, "rate_limited",
                           "Command gateway rate limit exceeded")
        return None

    async def read_json(request):
        content_length = request.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > config.server.max_request_bytes:
                    return None, ("payload_too_large",
                                  "Request body exceeds configured maximum")
            except ValueError:
                return None, ("invalid_request", "Invalid Content-Length")
        try:
            raw = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return None, ("payload_too_large", "Request body exceeds configured maximum")
        if len(raw) > config.server.max_request_bytes:
            return None, ("payload_too_large", "Request body exceeds configured maximum")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None, ("invalid_json", "Request body must be valid UTF-8 JSON")
        if not isinstance(value, dict):
            return None, ("invalid_request", "JSON object request required")
        return value, None

    async def command_endpoint(request: web.Request):
        denied = check_client_and_token(request)
        if denied is not None:
            return denied
        payload, error = await read_json(request)
        if error is not None:
            return failure(None, error[0], error[1])
        request_id = payload.get("request_id")
        operation = payload.get("operation")
        if operation not in ("write", "readback"):
            return failure(request_id, "invalid_request",
                           "operation must be write or readback")
        if state["active_requests"] >= config.server.max_concurrent_requests:
            return failure(request_id, "gateway_busy",
                           "Maximum concurrent command requests reached")
        fingerprint = json.dumps(
            {k: v for k, v in payload.items() if k != "request_id"},
            sort_keys=True, separators=(",", ":"), default=str)
        action, cached = registry.reserve(request_id, fingerprint)
        if action == "conflict":
            return failure(request_id, "request_id_conflict",
                           "request_id already used with different payload")
        if action == "in_flight":
            return failure(request_id, "duplicate_in_flight",
                           "Identical command request already in flight")
        if action == "completed":
            envelope, status = cached
            duplicate = dict(envelope)
            duplicate["duplicate_of_cached"] = True
            return web.json_response(duplicate, status=status)
        if action == "capacity":
            return failure(request_id, "gateway_busy",
                           "Command duplicate-suppression cache is full")
        state["active_requests"] += 1

        async def execute():
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                executor, runtime.process_command, payload)

        task = asyncio.create_task(execute())
        active_tasks.add(task)
        task.add_done_callback(active_tasks.discard)
        try:
            status, envelope = await asyncio.wait_for(
                asyncio.shield(task), timeout=config.server.request_timeout_s)
            registry.complete(request_id, (envelope, status))
            _LOGGER.info(
                "event=bench_command_done request_id=%s operation=%s "
                "session=%s outcome=%s category=%s",
                request_id, operation, payload.get("session_id"),
                envelope.get("outcome"), envelope.get("error_category"))
            return web.json_response(envelope, status=status)
        except asyncio.TimeoutError:
            envelope_status, envelope = runtime._failure(
                "gateway_timeout",
                "Gateway processing exceeded request_timeout_s; outcome "
                "uncertain and request was not retried",
                request_id=request_id, operation=operation,
                outcome=("unknown_execution_outcome" if operation == "write"
                         else "communication_error"),
                outcome_unknown=(operation == "write"),
                serial_transmission=False)
            registry.complete(request_id, (envelope, envelope_status))
            return web.json_response(envelope, status=envelope_status)
        finally:
            state["active_requests"] = max(0, state["active_requests"] - 1)

    async def session_endpoint(request: web.Request):
        denied = check_client_and_token(request)
        if denied is not None:
            return denied
        payload, error = await read_json(request)
        if error is not None:
            return failure(None, error[0], error[1])
        request_id = payload.get("request_id")
        session_id = payload.get("session_id")
        if "device_id" in payload:
            status, envelope = await asyncio.to_thread(
                runtime.start_session, payload)
        else:
            status, envelope = await asyncio.to_thread(
                runtime.stop_session, payload)
        return web.json_response(envelope, status=status)

    async def status_endpoint(request: web.Request):
        denied = check_client_and_token(request)
        if denied is not None:
            return denied
        payload = await asyncio.to_thread(runtime.status)
        payload["registry"] = registry.snapshot()
        return web.json_response(payload, status=200)

    app.router.add_post(COMMAND_ENDPOINT, command_endpoint)
    app.router.add_post(COMMAND_SESSION_ENDPOINT, session_endpoint)
    app.router.add_get(COMMAND_STATUS_ENDPOINT, status_endpoint)

    async def cleanup(_app):
        await asyncio.to_thread(runtime.close)
        if active_tasks:
            done, pending = await asyncio.wait(
                tuple(active_tasks), timeout=config.server.request_timeout_s + 1.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        executor.shutdown(wait=True)

    app.on_cleanup.append(cleanup)
    return app
