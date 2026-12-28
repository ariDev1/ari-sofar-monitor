"""Async HTTP(S) server for the dedicated ARI RS485 gateway."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import hmac
import ipaddress
import json
import logging
from pathlib import Path
import ssl
import threading
import time

from aiohttp import web

from .channels import GatewayChannelManager, GatewayChannelManagerClosed
from .config import GatewayConfig, GatewayConfigurationError
from .ownership import CommandOwnershipError, CommandOwnershipStore
from .security import TokenFileError, load_owner_only_token, token_matches
from .protocol import (
    COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
    COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
    COMMAND_OWNERSHIP_REVOKE_ENDPOINT,
    COMMAND_OWNERSHIP_STATUS_ENDPOINT,
    ERROR_RESPONSE_STATUS,
    PROTOCOL_VERSION,
    READ_ENDPOINT,
    READBACK_ENDPOINT,
    STATUS_ENDPOINT,
    WRITE_ENDPOINT,
    GatewayProtocolError,
    command_payload_fingerprint,
    failure_envelope,
    payload_fingerprint,
    success_envelope,
    validate_command_ownership_acquire_request,
    validate_command_ownership_release_request,
    validate_command_ownership_revoke_request,
    validate_command_readback_request,
    validate_command_write_request,
    validate_request,
)

_LOGGER = logging.getLogger("ari_sofar.gateway")


def load_gateway_token(token_file: str | Path) -> str:
    try:
        return load_owner_only_token(token_file)
    except TokenFileError as exc:
        raise GatewayConfigurationError(str(exc)) from exc


class RequestRegistry:
    """Bounded in-memory request correlation and duplicate suppression."""

    def __init__(self, *, ttl_s: float, max_entries: int):
        self.ttl_s = float(ttl_s)
        self.max_entries = int(max_entries)
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, dict] = OrderedDict()
        self.evictions = 0

    def _prune(self, now: float) -> None:
        expired = [key for key, entry in self._entries.items()
                   if entry["state"] == "completed" and now >= entry["expires"]]
        for key in expired:
            self._entries.pop(key, None)

    def _reject(self, action: str, response=None):
        return action, response

    def reserve(self, key: str, fingerprint: str):
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            existing = self._entries.get(key)
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    return self._reject("conflict")
                if existing["state"] == "in_flight":
                    return self._reject("in_flight")
                return self._reject("completed", existing.get("response"))
            if len(self._entries) >= self.max_entries:
                # Evict oldest completed entries; never evict in-flight work.
                for candidate in list(self._entries):
                    entry = self._entries[candidate]
                    if entry["state"] == "completed":
                        self._entries.pop(candidate, None)
                        self.evictions += 1
                        if len(self._entries) < self.max_entries:
                            break
            if len(self._entries) >= self.max_entries:
                return self._reject("capacity")
            self._entries[key] = {
                "state": "in_flight",
                "fingerprint": fingerprint,
                "response": None,
                "expires": now + self.ttl_s,
            }
            return self._reject("new")

    def complete(self, key: str, response) -> None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            entry["state"] = "completed"
            entry["response"] = response
            entry["expires"] = now + self.ttl_s

    def size(self) -> int:
        with self._lock:
            self._prune(time.monotonic())
            return len(self._entries)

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


class RateLimiter:
    def __init__(self, *, rate_per_second: float, burst: int):
        self.rate = float(rate_per_second)
        self.burst = int(burst)
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self.max_buckets = 1024
        self.rejections = 0

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            elapsed = max(0.0, now - last)
            tokens = min(float(self.burst), tokens + elapsed * self.rate)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            else:
                self.rejections += 1
            self._buckets[key] = (tokens, now)
            self._buckets.move_to_end(key)
            while len(self._buckets) > self.max_buckets:
                self._buckets.popitem(last=False)
            return allowed


def _allowed_clients(config: GatewayConfig):
    return tuple(ipaddress.ip_network(value, strict=False)
                 for value in config.server.allowed_clients)


def _client_allowed(remote: str | None, networks) -> bool:
    if not remote:
        return False
    normalized = remote.split("%", 1)[0]
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    return any(address in network for network in networks)


def _status_for_envelope(envelope: dict) -> int:
    if envelope.get("request_status") == "success":
        return 200
    category = envelope.get("error_category")
    return ERROR_RESPONSE_STATUS.get(category, 200)


def create_gateway_app(config: GatewayConfig, *, token: str | None = None,
                       command_token: str | None = None,
                       autonomous_command_token: str | None = None,
                       commissioning_command_token: str | None = None,
                       pcu_telemetry_command_token: str | None = None,
                       channel_manager: GatewayChannelManager | None = None,
                       serial_factories: dict | None = None,
                       ownership_store: CommandOwnershipStore | None = None
                       ) -> web.Application:
    if config.server.protocol_version != PROTOCOL_VERSION:
        raise GatewayConfigurationError("Unsupported gateway protocol version")
    auth_token = token if token is not None else load_gateway_token(config.server.token_file)
    if not isinstance(auth_token, str) or not auth_token:
        raise GatewayConfigurationError("Gateway authentication token must be non-empty")
    command_config = getattr(config, "command", None)
    resolved_command_token = None
    resolved_autonomous_token = None
    resolved_commissioning_token = None
    resolved_pcu_telemetry_token = None
    if command_config is not None:
        resolved_command_token = (command_token if command_token is not None
                                  else load_gateway_token(command_config.token_file))
        if not isinstance(resolved_command_token, str) or not resolved_command_token:
            raise GatewayConfigurationError(
                "Gateway command write token must be non-empty")
        if token_matches(resolved_command_token, auth_token):
            raise GatewayConfigurationError(
                "Gateway command write token must be distinct from the read token")
        autonomous_file = getattr(
            command_config, "autonomous_token_file", None)
        if autonomous_file is not None:
            resolved_autonomous_token = (
                autonomous_command_token
                if autonomous_command_token is not None
                else load_gateway_token(autonomous_file))
            if not isinstance(resolved_autonomous_token, str) or \
                    not resolved_autonomous_token:
                raise GatewayConfigurationError(
                    "Gateway autonomous command token must be non-empty")
            if token_matches(resolved_autonomous_token, auth_token):
                raise GatewayConfigurationError(
                    "Gateway autonomous command token must be distinct from the read token")
            if token_matches(resolved_autonomous_token,
                                   resolved_command_token):
                raise GatewayConfigurationError(
                    "Gateway autonomous command token must be distinct from the manual command token")
        elif autonomous_command_token is not None:
            raise GatewayConfigurationError(
                "autonomous_command_token requires command.autonomous_token_file configuration")
        commissioning_file = getattr(
            command_config, "commissioning_token_file", None)
        if commissioning_file is not None:
            resolved_commissioning_token = (
                commissioning_command_token
                if commissioning_command_token is not None
                else load_gateway_token(commissioning_file))
            if not isinstance(resolved_commissioning_token, str) or \
                    not resolved_commissioning_token:
                raise GatewayConfigurationError(
                    "Gateway commissioning command token must be non-empty")
            for label, other in (
                    ("read", auth_token),
                    ("manual command", resolved_command_token),
                    ("autonomous command", resolved_autonomous_token)):
                if other is not None and token_matches(
                        resolved_commissioning_token, other):
                    raise GatewayConfigurationError(
                        "Gateway commissioning command token must be distinct "
                        f"from the {label} token")
        elif commissioning_command_token is not None:
            raise GatewayConfigurationError(
                "commissioning_command_token requires "
                "command.commissioning_token_file configuration")
        pcu_telemetry_file = getattr(
            command_config, "pcu_telemetry_token_file", None)
        if pcu_telemetry_file is not None:
            resolved_pcu_telemetry_token = (
                pcu_telemetry_command_token
                if pcu_telemetry_command_token is not None
                else load_gateway_token(pcu_telemetry_file))
            if not isinstance(resolved_pcu_telemetry_token, str) or \
                    not resolved_pcu_telemetry_token:
                raise GatewayConfigurationError(
                    "Gateway PCU telemetry command token must be non-empty")
            for label, other in (
                    ("read", auth_token),
                    ("manual command", resolved_command_token),
                    ("autonomous command", resolved_autonomous_token),
                    ("commissioning command", resolved_commissioning_token)):
                if other is not None and token_matches(
                        resolved_pcu_telemetry_token, other):
                    raise GatewayConfigurationError(
                        "Gateway PCU telemetry command token must be distinct "
                        f"from the {label} token")
        elif pcu_telemetry_command_token is not None:
            raise GatewayConfigurationError(
                "pcu_telemetry_command_token requires "
                "command.pcu_telemetry_token_file configuration")
    elif (autonomous_command_token is not None or
          commissioning_command_token is not None or
          pcu_telemetry_command_token is not None):
        raise GatewayConfigurationError(
            "command token requires gateway command configuration")
    gateway_session_id = __import__("uuid").uuid4().hex
    manager = channel_manager or GatewayChannelManager(
        config, serial_factories=serial_factories)
    command_ownership = ownership_store or CommandOwnershipStore()
    registry = RequestRegistry(
        ttl_s=config.server.duplicate_cache_ttl_s,
        max_entries=config.server.duplicate_cache_max_entries)
    limiter = RateLimiter(rate_per_second=config.server.rate_limit_per_second,
                          burst=config.server.rate_limit_burst)
    command_registry = RequestRegistry(
        ttl_s=config.server.duplicate_cache_ttl_s,
        max_entries=config.server.duplicate_cache_max_entries)
    nonce_lock = threading.Lock()
    used_nonces: OrderedDict[str, float] = OrderedDict()

    def reserve_nonce(nonce: str) -> bool:
        now = time.monotonic()
        with nonce_lock:
            expired = [key for key, expiry in used_nonces.items() if now >= expiry]
            for key in expired:
                used_nonces.pop(key, None)
            if nonce in used_nonces:
                return False
            used_nonces[nonce] = now + config.server.duplicate_cache_ttl_s
            while len(used_nonces) > max(1024, config.server.duplicate_cache_max_entries):
                used_nonces.popitem(last=False)
            return True
    allowed_networks = _allowed_clients(config)
    active_tasks: set[asyncio.Task] = set()
    state = {"active_requests": 0}
    executor = ThreadPoolExecutor(
        max_workers=max(2, int(config.server.max_concurrent_requests) + 1),
        thread_name_prefix="ari-gateway")

    app = web.Application(client_max_size=config.server.max_request_bytes)

    def failure_response(*, request_id, category, message, status=None, **extra):
        if category.startswith("command_ownership_") or \
                category.startswith("command_credential_"):
            extra.setdefault("physical_transmission", False)
            extra.setdefault("serial_transmission", False)
            extra.setdefault("outcome_unknown", False)
            extra.setdefault("write_acknowledged", False)
            extra.setdefault("outcome", "not_transmitted")
        envelope = failure_envelope(
            request_id=request_id,
            gateway_session_id=gateway_session_id,
            category=category,
            message=message,
            **extra)
        if status is None:
            status = ERROR_RESPONSE_STATUS.get(category, 400)
        return web.json_response(envelope, status=status)

    def check_client_and_token(request, expected_token, *, event: str):
        if not _client_allowed(request.remote, allowed_networks):
            return failure_response(
                request_id=None, category="forbidden_client",
                message="Client address is not permitted by gateway configuration")
        header = request.headers.get("Authorization", "")
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not supplied or \
                not token_matches(supplied, expected_token):
            _LOGGER.warning("event=%s remote=%s", event, request.remote)
            return failure_response(
                request_id=None, category="authentication_error",
                message="Gateway authentication required or invalid")
        return None

    def check_client_and_auth(request):
        return check_client_and_token(request, auth_token,
                                      event="gateway_auth_failure")

    def authenticate_command_credential(request):
        """Return (credential_mode, error_response) for command endpoints."""
        if not _client_allowed(request.remote, allowed_networks):
            return None, failure_response(
                request_id=None, category="forbidden_client",
                message="Client address is not permitted by gateway configuration")
        header = request.headers.get("Authorization", "")
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not supplied:
            _LOGGER.warning(
                "event=gateway_command_auth_failure remote=%s", request.remote)
            return None, failure_response(
                request_id=None, category="authentication_error",
                message="Gateway authentication required or invalid")
        matched = None
        if resolved_command_token and token_matches(
                supplied, resolved_command_token):
            matched = "manual_control"
        if resolved_autonomous_token and token_matches(
                supplied, resolved_autonomous_token):
            if matched is not None:
                matched = None
            else:
                matched = "autonomous_control"
        if resolved_commissioning_token and token_matches(
                supplied, resolved_commissioning_token):
            if matched is not None:
                matched = None
            else:
                matched = "commissioning_control"
        if resolved_pcu_telemetry_token and token_matches(
                supplied, resolved_pcu_telemetry_token):
            if matched is not None:
                matched = None
            else:
                matched = "pcu_telemetry_control"
        if matched is None:
            _LOGGER.warning(
                "event=gateway_command_auth_failure remote=%s", request.remote)
            return None, failure_response(
                request_id=None, category="authentication_error",
                message="Gateway authentication required or invalid")
        return matched, None

    def build_envelope(request_payload: dict, result: dict) -> dict:
        request_id = request_payload["request_id"]
        timing = result.get("timing") if isinstance(result.get("timing"), dict) else {}
        if result.get("request_status") == "success":
            return success_envelope(
                request_id=request_id,
                gateway_session_id=gateway_session_id,
                channel=request_payload["channel"],
                slave_id=request_payload["slave_id"],
                register_address=request_payload["register_address"],
                quantity=request_payload["quantity"],
                raw_words=result["raw_words"],
                timing=timing,
                serial_parameters=result.get("serial_parameters"),
                gateway_status="reachable")
        extra = {
            "communication_outcome": "failure",
            "channel": request_payload["channel"],
            "slave_id": request_payload["slave_id"],
            "register_address": request_payload["register_address"],
            "quantity": request_payload["quantity"],
            "timing": timing,
            "serial_parameters": result.get("serial_parameters"),
            "quarantined": bool(result.get("quarantined")),
            "gateway_status": "reachable",
        }
        for key in ("raw_bytes_hex", "modbus_exception_code",
                    "recovery_remaining_ms"):
            if key in result and result[key] is not None:
                extra[key] = result[key]
        return failure_envelope(
            request_id=request_id,
            gateway_session_id=gateway_session_id,
            category=result.get("error_category", "gateway_internal_error"),
            message=result.get("error_message", "Gateway communication failure"),
            **extra)

    async def read_json_body(request):
        content_length = request.headers.get("Content-Length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                return None, failure_response(
                    request_id=None, category="invalid_request",
                    message="Invalid Content-Length")
            if declared > config.server.max_request_bytes:
                return None, failure_response(
                    request_id=None, category="payload_too_large",
                    message="Request body exceeds configured maximum")
        try:
            raw_body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return None, failure_response(
                request_id=None, category="payload_too_large",
                message="Request body exceeds configured maximum")
        if len(raw_body) > config.server.max_request_bytes:
            return None, failure_response(
                request_id=None, category="payload_too_large",
                message="Request body exceeds configured maximum")
        try:
            return json.loads(raw_body.decode("utf-8")), None
        except (UnicodeDecodeError, ValueError):
            return None, failure_response(
                request_id=None, category="invalid_json",
                message="Request body must be valid UTF-8 JSON")

    def command_identity_failure(request_payload, parsed, *, require_rule=True,
                                 credential_mode: str = "manual_control"):
        if command_config is None:
            return ("command_not_configured",
                    "Gateway command endpoint is not configured")
        checks = (
            ("device_id", command_config.device_id, "device_not_allowed",
             "Device identity is not authorized for the physical command"),
            ("firmware", command_config.firmware, "firmware_not_allowed",
             "Firmware identity is not authorized for the physical command"),
            ("protocol_version", command_config.protocol_version,
             "protocol_not_allowed", "Protocol version is not authorized"),
            ("channel", command_config.channel, "channel_not_allowed",
             "Channel is not authorized for the physical command"),
            ("slave_id", command_config.slave_id, "slave_not_allowed",
             "Slave is not authorized for the physical command"),
        )
        for key, expected, category, message in checks:
            if parsed.get(key) != expected:
                return category, message
        if require_rule and command_rule_for(
                parsed, credential_mode) is None:
            return ("register_not_allowed",
                    "Register/width is outside the exact command allowlist "
                    "for this credential")
        return None

    def validate_command_ownership(parsed,
                                   credential_mode: str = "manual_control"):
        ownership = parsed.get("ownership")
        if isinstance(ownership, dict) and \
                ownership.get("mode") != credential_mode:
            return (
                "command_credential_scope_mismatch",
                f"{credential_mode} credential cannot use "
                f"{ownership.get('mode')!r} ownership")
        return command_ownership.validate(
            ownership=ownership,
            channel=parsed["channel"], slave_id=parsed["slave_id"],
            device_id=parsed["device_id"], firmware=parsed["firmware"],
            protocol_version=parsed["protocol_version"])

    def command_rule_for(parsed, credential_mode: str = "manual_control"):
        if command_config is None:
            return None
        return command_config.rule_for_credential(
            parsed.get("register_address"), parsed.get("quantity"),
            credential_mode)

    def build_command_envelope(request_payload, result, operation: str) -> dict:
        request_id = request_payload["request_id"]
        timing = result.get("timing") if isinstance(result.get("timing"), dict) else {}
        common = {
            "operation": operation,
            "device_id": request_payload["device_id"],
            "firmware": request_payload["firmware"],
            "protocol_version": request_payload["protocol_version"],
            "channel": request_payload["channel"],
            "slave_id": request_payload["slave_id"],
            "register_address": request_payload["register_address"],
            "quantity": request_payload["quantity"],
            "execution_classification": "physical_inverter_commissioning",
            "timing": timing,
            "serial_parameters": result.get("serial_parameters"),
        }
        if result.get("request_status") == "success":
            envelope = {
                "protocol": PROTOCOL_VERSION,
                "request_id": request_id,
                "gateway_session_id": gateway_session_id,
                "request_status": "success",
                "communication_outcome": "success",
                **common,
            }
            if operation == "readback":
                envelope.update({
                    "raw_words": list(result.get("raw_words") or []),
                    "serial_transmission": True,
                    "physical_transmission": False,
                })
            else:
                envelope.update({
                    "function_code": result.get("function_code", 16),
                    "words": list(result.get("words") or []),
                    "outcome": result.get("outcome"),
                    "outcome_unknown": bool(result.get("outcome_unknown")),
                    "write_acknowledged": bool(result.get("write_acknowledged")),
                    "applied": bool(result.get("applied")),
                    "raw_request_hex": result.get("raw_request_hex"),
                    "raw_response_hex": result.get("raw_response_hex"),
                    "readback_address": result.get("readback_address"),
                    "readback_quantity": result.get("readback_quantity"),
                    "readback_raw_words": list(result.get("readback_raw_words") or []),
                    "readback_match": bool(result.get("readback_match")),
                    "serial_transmission": bool(result.get("serial_transmission")),
                    "physical_transmission": bool(result.get("physical_transmission")),
                })
            return envelope
        extra = {
            **common,
            "outcome": result.get("outcome", "not_transmitted"),
            "outcome_unknown": bool(result.get("outcome_unknown")),
            "write_acknowledged": bool(result.get("write_acknowledged")),
            "serial_transmission": bool(result.get("serial_transmission")),
            "physical_transmission": bool(result.get("physical_transmission")),
            "quarantined": bool(result.get("quarantined")),
        }
        for key in ("raw_request_hex", "raw_response_hex", "raw_bytes_hex",
                    "modbus_exception_code", "recovery_remaining_ms"):
            if key in result and result[key] is not None:
                extra[key] = result[key]
        if operation == "write":
            extra["words"] = request_payload.get("words")
            extra["function_code"] = request_payload.get("function_code")
        return failure_envelope(
            request_id=request_id, gateway_session_id=gateway_session_id,
            category=result.get("error_category", "gateway_internal_error"),
            message=result.get("error_message", "Gateway command failure"),
            **extra)

    async def execute_command(request_payload: dict, operation: str,
                              registry: RequestRegistry,
                              credential_mode: str = "manual_control"):
        key = request_payload["request_id"]
        try:
            loop = asyncio.get_running_loop()
            try:
                if operation == "readback":
                    result = await loop.run_in_executor(
                        executor, lambda: manager.execute_command_readback(
                            channel_id=request_payload["channel"],
                            slave_id=request_payload["slave_id"],
                            register_address=request_payload["register_address"],
                            quantity=request_payload["quantity"],
                            ownership_validator=lambda: validate_command_ownership(
                                request_payload, credential_mode),
                            credential_mode=credential_mode))
                else:
                    rule = command_rule_for(
                        request_payload, credential_mode)

                    def ownership_validator_write():
                        rejected = validate_command_ownership(
                            request_payload, credential_mode)
                        if rejected is not None:
                            return rejected
                        if rule is not None and rule.kind == "pcu_selector":
                            ownership = request_payload["ownership"]
                            if credential_mode == "pcu_telemetry_control":
                                return command_ownership.consume_pcu_telemetry_selector_write(
                                    channel=request_payload["channel"],
                                    lease_id=ownership["lease_id"],
                                    owner_id=ownership["owner_id"],
                                    mode=credential_mode,
                                    max_writes=2)
                            return command_ownership.consume_commissioning_selector_write(
                                channel=request_payload["channel"],
                                lease_id=ownership["lease_id"],
                                owner_id=ownership["owner_id"],
                                mode=credential_mode,
                                max_writes=2)
                        return None

                    result = await loop.run_in_executor(
                        executor, lambda: manager.execute_command_write(
                            channel_id=request_payload["channel"],
                            slave_id=request_payload["slave_id"],
                            register_address=request_payload["register_address"],
                            function_code=request_payload["function_code"],
                            words=request_payload["words"],
                            readback_address=rule.register_address,
                            readback_quantity=rule.width,
                            ownership_validator=ownership_validator_write,
                            credential_mode=credential_mode))
            except GatewayChannelManagerClosed:
                envelope = failure_envelope(
                    request_id=key, gateway_session_id=gateway_session_id,
                    category="gateway_unavailable",
                    message="Gateway is shutting down",
                    physical_transmission=False, serial_transmission=False,
                    outcome_unknown=False, write_acknowledged=False,
                    operation=operation)
                registry.complete(key, (envelope, 503))
                return envelope, 503
            except Exception as exc:
                _LOGGER.error(
                    "event=gateway_command_internal_error request_id=%s operation=%s "
                    "error_class=%s", key, operation, type(exc).__name__)
                is_write = operation == "write"
                envelope = failure_envelope(
                    request_id=key, gateway_session_id=gateway_session_id,
                    category="gateway_internal_error",
                    message=f"Gateway internal error: {type(exc).__name__}",
                    physical_transmission=is_write,
                    serial_transmission=is_write,
                    outcome_unknown=is_write, write_acknowledged=False,
                    operation=operation)
                registry.complete(key, (envelope, 500))
                return envelope, 500
            envelope = build_command_envelope(request_payload, result, operation)
            status = _status_for_envelope(envelope)
            registry.complete(key, (envelope, status))
            _LOGGER.info(
                "event=gateway_command_done request_id=%s operation=%s channel=%s "
                "slave=%s address=%s outcome=%s category=%s "
                "physical_transmission=%s",
                key, operation, request_payload["channel"],
                request_payload["slave_id"], request_payload["register_address"],
                envelope.get("outcome", envelope.get("request_status")),
                envelope.get("error_category"),
                envelope.get("physical_transmission"))
            return envelope, status
        finally:
            state["active_requests"] = max(0, state["active_requests"] - 1)

    async def command_readback(request: web.Request):
        if command_config is None:
            return failure_response(
                request_id=None, category="command_not_configured",
                message="Gateway command endpoint is not configured")
        credential_mode, denied = authenticate_command_credential(request)
        if denied is not None:
            return denied
        if manager._closed:
            return failure_response(
                request_id=None, category="gateway_busy",
                message="Gateway is shutting down")
        raw_payload, error = await read_json_body(request)
        if error is not None:
            return error
        try:
            payload = validate_command_readback_request(raw_payload)
        except GatewayProtocolError as exc:
            return failure_response(
                request_id=exc.request_id, category=exc.category,
                message=str(exc))
        identity = command_identity_failure(
            payload, payload, credential_mode=credential_mode)
        if identity is not None:
            return failure_response(
                request_id=payload["request_id"], category=identity[0],
                message=identity[1])
        ownership_error = validate_command_ownership(
            payload, credential_mode)
        if ownership_error is not None:
            return failure_response(
                request_id=payload["request_id"], category=ownership_error[0],
                message=ownership_error[1])
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=payload["request_id"], category="rate_limited",
                message="Gateway rate limit exceeded")
        if state["active_requests"] >= config.server.max_concurrent_requests:
            return failure_response(
                request_id=payload["request_id"], category="gateway_busy",
                message="Maximum concurrent gateway requests reached")
        action, cached = command_registry.reserve(
            payload["request_id"], command_payload_fingerprint(payload))
        if action == "conflict":
            return failure_response(
                request_id=payload["request_id"], category="request_id_conflict",
                message="request_id was already used with a different payload")
        if action == "in_flight":
            return failure_response(
                request_id=payload["request_id"], category="duplicate_in_flight",
                message="Identical request is already in flight; not executed twice",
                status=409)
        if action == "completed":
            envelope, status = cached
            duplicate = dict(envelope)
            duplicate["duplicate_of_cached"] = True
            return web.json_response(duplicate, status=status)
        if action == "capacity":
            return failure_response(
                request_id=payload["request_id"], category="gateway_busy",
                message="Gateway duplicate-suppression cache is full")
        state["active_requests"] += 1
        task = asyncio.create_task(
            execute_command(payload, "readback", command_registry,
                            credential_mode))
        active_tasks.add(task)
        task.add_done_callback(active_tasks.discard)
        try:
            envelope, status = await asyncio.wait_for(
                asyncio.shield(task), timeout=config.server.request_timeout_s)
            return web.json_response(envelope, status=status)
        except asyncio.TimeoutError:
            envelope = failure_envelope(
                request_id=payload["request_id"],
                gateway_session_id=gateway_session_id,
                category="gateway_timeout",
                message=("Gateway processing exceeded request_timeout_s; "
                         "command outcome is uncertain and was not retried"),
                physical_transmission=False, serial_transmission=False,
                outcome_unknown=True, write_acknowledged=False,
                operation="readback")
            return web.json_response(envelope, status=504)

    async def command_write(request: web.Request):
        if command_config is None:
            return failure_response(
                request_id=None, category="command_not_configured",
                message="Gateway command endpoint is not configured")
        credential_mode, denied = authenticate_command_credential(request)
        if denied is not None:
            return denied
        if manager._closed:
            return failure_response(
                request_id=None, category="gateway_busy",
                message="Gateway is shutting down")
        raw_payload, error = await read_json_body(request)
        if error is not None:
            return error
        try:
            payload = validate_command_write_request(raw_payload)
        except GatewayProtocolError as exc:
            return failure_response(
                request_id=exc.request_id, category=exc.category,
                message=str(exc))
        identity = command_identity_failure(
            payload, payload, credential_mode=credential_mode)
        if identity is not None:
            return failure_response(
                request_id=payload["request_id"], category=identity[0],
                message=identity[1])
        rule = command_rule_for(payload, credential_mode)
        if payload.get("function_code") != rule.function_code:
            return failure_response(
                request_id=payload["request_id"], category="function_not_allowed",
                message="Only reviewed FC16 is permitted")
        if not rule.validate_words(payload.get("words", [])):
            message = (
                "FC16 six-word passive schedule is outside the exact authorized "
                f"bounds/order for 0x{rule.register_address:04X}"
                if rule.kind == "passive_schedule" else
                ("FC16 ten-word extended passive schedule is outside the exact "
                 f"authorized bounds/order for 0x{rule.register_address:04X}"
                 if rule.kind == "passive_schedule_extended" else
                 "FC16 five-word remote power block is outside the exact "
                 f"authorized flags/field bounds for 0x{rule.register_address:04X}"
                 if rule.kind == "remote_power_block" else
                 "FC16 two-word feed-in limitation block is outside the exact "
                 f"authorized mode/power bounds for 0x{rule.register_address:04X}"
                 if rule.kind == "feed_in_limit" else
                 "FC16 four-word Peak Shaving thresholds block is outside the "
                 f"exact authorized bounds for 0x{rule.register_address:04X}"
                 if rule.kind == "peak_shaving_thresholds" else
                 f"FC16 value is outside the exact "
                 f"{set(rule.allowed_values)} allowlist for "
                 f"0x{rule.register_address:04X}"))
            return failure_response(
                request_id=payload["request_id"], category="value_not_allowed",
                message=message)
        ownership_error = validate_command_ownership(
            payload, credential_mode)
        if ownership_error is not None:
            return failure_response(
                request_id=payload["request_id"], category=ownership_error[0],
                message=ownership_error[1])
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=payload["request_id"], category="rate_limited",
                message="Gateway rate limit exceeded")
        if state["active_requests"] >= config.server.max_concurrent_requests:
            return failure_response(
                request_id=payload["request_id"], category="gateway_busy",
                message="Maximum concurrent gateway requests reached")
        action, cached = command_registry.reserve(
            payload["request_id"], command_payload_fingerprint(payload))
        if action == "conflict":
            return failure_response(
                request_id=payload["request_id"], category="request_id_conflict",
                message="request_id was already used with a different payload")
        if action == "in_flight":
            return failure_response(
                request_id=payload["request_id"], category="duplicate_in_flight",
                message="Identical request is already in flight; not executed twice",
                status=409)
        if action == "completed":
            envelope, status = cached
            duplicate = dict(envelope)
            duplicate["duplicate_of_cached"] = True
            return web.json_response(duplicate, status=status)
        if action == "capacity":
            return failure_response(
                request_id=payload["request_id"], category="gateway_busy",
                message="Gateway duplicate-suppression cache is full")
        if not reserve_nonce(payload["nonce"]):
            envelope = failure_envelope(
                request_id=payload["request_id"],
                gateway_session_id=gateway_session_id,
                category="replay_nonce_detected",
                message="write nonce was already used; no command was transmitted",
                physical_transmission=False, serial_transmission=False,
                outcome_unknown=False, write_acknowledged=False,
                operation="write")
            command_registry.complete(payload["request_id"], (envelope, 409))
            return web.json_response(envelope, status=409)
        state["active_requests"] += 1
        task = asyncio.create_task(
            execute_command(payload, "write", command_registry,
                            credential_mode))
        active_tasks.add(task)
        task.add_done_callback(active_tasks.discard)
        try:
            envelope, status = await asyncio.wait_for(
                asyncio.shield(task), timeout=config.server.request_timeout_s)
            return web.json_response(envelope, status=status)
        except asyncio.TimeoutError:
            envelope = failure_envelope(
                request_id=payload["request_id"],
                gateway_session_id=gateway_session_id,
                category="gateway_timeout",
                message=("Gateway processing exceeded request_timeout_s; physical "
                         "write outcome is uncertain and was not retried"),
                device_id=payload["device_id"], firmware=payload["firmware"],
                protocol_version=payload["protocol_version"],
                channel=payload["channel"], slave_id=payload["slave_id"],
                register_address=payload["register_address"],
                quantity=payload["quantity"], words=payload["words"],
                function_code=payload["function_code"],
                physical_transmission=False, serial_transmission=False,
                outcome_unknown=True, write_acknowledged=False,
                operation="write")
            return web.json_response(envelope, status=504)

    async def command_ownership_acquire(request: web.Request):
        if command_config is None:
            return failure_response(
                request_id=None, category="command_not_configured",
                message="Gateway command endpoint is not configured")
        credential_mode, denied = authenticate_command_credential(request)
        if denied is not None:
            return denied
        if manager._closed:
            return failure_response(
                request_id=None, category="gateway_busy",
                message="Gateway is shutting down")
        raw_payload, error = await read_json_body(request)
        if error is not None:
            return error
        try:
            payload = validate_command_ownership_acquire_request(raw_payload)
        except GatewayProtocolError as exc:
            return failure_response(
                request_id=exc.request_id, category=exc.category,
                message=str(exc))
        identity = command_identity_failure(payload, payload, require_rule=False)
        if identity is not None:
            return failure_response(
                request_id=payload["request_id"], category=identity[0],
                message=identity[1])
        if payload["mode"] != credential_mode:
            return failure_response(
                request_id=payload["request_id"],
                category="command_credential_scope_mismatch",
                message=(f"{credential_mode} command credential cannot acquire "
                         f"{payload['mode']} ownership"))
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=payload["request_id"], category="rate_limited",
                message="Gateway rate limit exceeded")
        try:
            lease, renewed = command_ownership.acquire(
                channel=payload["channel"], slave_id=payload["slave_id"],
                device_id=payload["device_id"], firmware=payload["firmware"],
                protocol_version=payload["protocol_version"],
                mode=payload["mode"], owner_id=payload["owner_id"],
                ttl_s=payload["ttl_s"], reason=payload.get("reason"))
        except CommandOwnershipError as exc:
            return failure_response(
                request_id=payload["request_id"], category=exc.category,
                message=str(exc))
        envelope = {
            "protocol": PROTOCOL_VERSION,
            "request_id": payload["request_id"],
            "gateway_session_id": gateway_session_id,
            "request_status": "success",
            "operation": "ownership_acquire",
            "device_id": payload["device_id"],
            "firmware": payload["firmware"],
            "protocol_version": payload["protocol_version"],
            "channel": payload["channel"],
            "slave_id": payload["slave_id"],
            "ownership": lease,
            "renewed": bool(renewed),
            "physical_transmission": False,
        }
        _LOGGER.info(
            "event=gateway_command_ownership_acquired lease_id=%s channel=%s "
            "mode=%s owner=%s ttl_s=%s renewed=%s",
            lease["lease_id"], payload["channel"], payload["mode"],
            payload["owner_id"], payload["ttl_s"], renewed)
        return web.json_response(envelope, status=200)

    async def command_ownership_release(request: web.Request):
        if command_config is None:
            return failure_response(
                request_id=None, category="command_not_configured",
                message="Gateway command endpoint is not configured")
        credential_mode, denied = authenticate_command_credential(request)
        if denied is not None:
            return denied
        if manager._closed:
            return failure_response(
                request_id=None, category="gateway_busy",
                message="Gateway is shutting down")
        raw_payload, error = await read_json_body(request)
        if error is not None:
            return error
        try:
            payload = validate_command_ownership_release_request(raw_payload)
        except GatewayProtocolError as exc:
            return failure_response(
                request_id=exc.request_id, category=exc.category,
                message=str(exc))
        identity = command_identity_failure(payload, payload, require_rule=False)
        if identity is not None:
            return failure_response(
                request_id=payload["request_id"], category=identity[0],
                message=identity[1])
        if payload["mode"] != credential_mode:
            return failure_response(
                request_id=payload["request_id"],
                category="command_credential_scope_mismatch",
                message=(f"{credential_mode} command credential cannot release "
                         f"{payload['mode']} ownership"))
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=payload["request_id"], category="rate_limited",
                message="Gateway rate limit exceeded")
        try:
            released = command_ownership.release(
                channel=payload["channel"], lease_id=payload["lease_id"],
                owner_id=payload["owner_id"], mode=payload["mode"],
                reason=payload.get("reason"))
        except CommandOwnershipError as exc:
            return failure_response(
                request_id=payload["request_id"], category=exc.category,
                message=str(exc))
        envelope = {
            "protocol": PROTOCOL_VERSION,
            "request_id": payload["request_id"],
            "gateway_session_id": gateway_session_id,
            "request_status": "success",
            "operation": "ownership_release",
            "device_id": payload["device_id"],
            "firmware": payload["firmware"],
            "protocol_version": payload["protocol_version"],
            "channel": payload["channel"],
            "slave_id": payload["slave_id"],
            "ownership": released,
            "physical_transmission": False,
        }
        _LOGGER.info(
            "event=gateway_command_ownership_released lease_id=%s channel=%s "
            "mode=%s owner=%s",
            payload["lease_id"], payload["channel"], payload["mode"],
            payload["owner_id"])
        return web.json_response(envelope, status=200)

    async def command_ownership_revoke(request: web.Request):
        if command_config is None:
            return failure_response(
                request_id=None, category="command_not_configured",
                message="Gateway command endpoint is not configured")
        credential_mode, denied = authenticate_command_credential(request)
        if denied is not None:
            return denied
        if manager._closed:
            return failure_response(
                request_id=None, category="gateway_busy",
                message="Gateway is shutting down")
        raw_payload, error = await read_json_body(request)
        if error is not None:
            return error
        try:
            payload = validate_command_ownership_revoke_request(raw_payload)
        except GatewayProtocolError as exc:
            return failure_response(
                request_id=exc.request_id, category=exc.category,
                message=str(exc))
        identity = command_identity_failure(payload, payload, require_rule=False)
        if identity is not None:
            return failure_response(
                request_id=payload["request_id"], category=identity[0],
                message=identity[1])
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=payload["request_id"], category="rate_limited",
                message="Gateway rate limit exceeded")
        try:
            revoked = command_ownership.revoke(
                channel=payload["channel"], lease_id=payload["lease_id"],
                reason=payload.get("reason"), mode=credential_mode)
        except CommandOwnershipError as exc:
            return failure_response(
                request_id=payload["request_id"], category=exc.category,
                message=str(exc))
        envelope = {
            "protocol": PROTOCOL_VERSION,
            "request_id": payload["request_id"],
            "gateway_session_id": gateway_session_id,
            "request_status": "success",
            "operation": "ownership_revoke",
            "device_id": payload["device_id"],
            "firmware": payload["firmware"],
            "protocol_version": payload["protocol_version"],
            "channel": payload["channel"],
            "slave_id": payload["slave_id"],
            "ownership": revoked,
            "physical_transmission": False,
        }
        _LOGGER.info(
            "event=gateway_command_ownership_revoked lease_id=%s channel=%s",
            payload["lease_id"], payload["channel"])
        return web.json_response(envelope, status=200)

    async def command_ownership_status(request: web.Request):
        if command_config is None:
            return failure_response(
                request_id=None, category="command_not_configured",
                message="Gateway command endpoint is not configured")
        _, denied = authenticate_command_credential(request)
        if denied is not None:
            return denied
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=None, category="rate_limited",
                message="Gateway rate limit exceeded")
        return web.json_response({
            "protocol": PROTOCOL_VERSION,
            "gateway_session_id": gateway_session_id,
            "request_status": "success",
            "operation": "ownership_status",
            "device_id": command_config.device_id,
            "firmware": command_config.firmware,
            "protocol_version": command_config.protocol_version,
            "channel": command_config.channel,
            "slave_id": command_config.slave_id,
            "ownership": command_ownership.status(),
            "physical_transmission": False,
        }, status=200)

    async def execute_and_cache(request_payload: dict, channel_id: str):
        key = request_payload["request_id"]
        try:
            loop = asyncio.get_running_loop()
            try:
                result = await loop.run_in_executor(
                    executor,
                    lambda: manager.execute(
                        channel_id=channel_id,
                        slave_id=request_payload["slave_id"],
                        register_address=request_payload["register_address"],
                        quantity=request_payload["quantity"]))
            except GatewayChannelManagerClosed:
                envelope = failure_envelope(
                    request_id=key, gateway_session_id=gateway_session_id,
                    category="gateway_unavailable",
                    message="Gateway is shutting down")
                registry.complete(key, (envelope, 503))
                return envelope, 503
            except Exception as exc:
                _LOGGER.error("event=gateway_internal_error request_id=%s error_class=%s",
                              key, type(exc).__name__)
                envelope = failure_envelope(
                    request_id=key, gateway_session_id=gateway_session_id,
                    category="gateway_internal_error",
                    message=f"Gateway internal error: {type(exc).__name__}")
                registry.complete(key, (envelope, 500))
                return envelope, 500
            envelope = build_envelope(request_payload, result)
            status = _status_for_envelope(envelope)
            registry.complete(key, (envelope, status))
            request_done_log = (
                _LOGGER.debug
                if envelope.get("request_status") == "success"
                else _LOGGER.warning)
            request_done_log(
                "event=gateway_request_done request_id=%s channel=%s slave=%s "
                "address=%s quantity=%s outcome=%s category=%s processing_ms=%s",
                key, channel_id, request_payload["slave_id"],
                request_payload["register_address"], request_payload["quantity"],
                envelope.get("request_status"),
                envelope.get("error_category"),
                (result.get("timing") or {}).get("gateway_processing_ms"))
            return envelope, status
        finally:
            state["active_requests"] = max(0, state["active_requests"] - 1)

    async def read_holding_registers(request: web.Request):
        denied = check_client_and_auth(request)
        if denied is not None:
            return denied
        if manager._closed:
            return failure_response(
                request_id=None, category="gateway_busy",
                message="Gateway is shutting down")
        content_length = request.headers.get("Content-Length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                return failure_response(
                    request_id=None, category="invalid_request",
                    message="Invalid Content-Length")
            if declared > config.server.max_request_bytes:
                return failure_response(
                    request_id=None, category="payload_too_large",
                    message="Request body exceeds configured maximum")
        try:
            raw_body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return failure_response(
                request_id=None, category="payload_too_large",
                message="Request body exceeds configured maximum")
        if len(raw_body) > config.server.max_request_bytes:
            return failure_response(
                request_id=None, category="payload_too_large",
                message="Request body exceeds configured maximum")
        try:
            raw_payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return failure_response(
                request_id=None, category="invalid_json",
                message="Request body must be valid UTF-8 JSON")
        try:
            payload = validate_request(raw_payload)
        except GatewayProtocolError as exc:
            return failure_response(
                request_id=exc.request_id, category=exc.category,
                message=str(exc))
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=payload["request_id"], category="rate_limited",
                message="Gateway rate limit exceeded")
        channel_config = config.channels.get(payload["channel"])
        if channel_config is None:
            return failure_response(
                request_id=payload["request_id"], category="channel_not_allowed",
                message="Configured channel does not exist")
        if not channel_config.allows_slave(payload["slave_id"]):
            return failure_response(
                request_id=payload["request_id"], category="slave_not_allowed",
                message="Slave address is not authorized for this channel")
        if not channel_config.allows_register_read(
                payload["slave_id"], payload["register_address"], payload["quantity"]):
            return failure_response(
                request_id=payload["request_id"], category="register_not_allowed",
                message="Register interval is outside the authorized allowlist")
        if state["active_requests"] >= config.server.max_concurrent_requests:
            return failure_response(
                request_id=payload["request_id"], category="gateway_busy",
                message="Maximum concurrent gateway requests reached")
        action, cached = registry.reserve(
            payload["request_id"], payload_fingerprint(payload))
        if action == "conflict":
            return failure_response(
                request_id=payload["request_id"], category="request_id_conflict",
                message="request_id was already used with a different payload")
        if action == "in_flight":
            return failure_response(
                request_id=payload["request_id"], category="duplicate_in_flight",
                message="Identical request is already in flight; not executed twice",
                status=409)
        if action == "completed":
            envelope, status = cached
            # Return a copy with the same recorded outcome; never re-executes serial.
            duplicate = dict(envelope)
            duplicate["duplicate_of_cached"] = True
            return web.json_response(duplicate, status=status)
        if action == "capacity":
            return failure_response(
                request_id=payload["request_id"], category="gateway_busy",
                message="Gateway duplicate-suppression cache is full")
        state["active_requests"] += 1
        task = asyncio.create_task(execute_and_cache(payload, payload["channel"]))
        active_tasks.add(task)

        def _done(_task):
            active_tasks.discard(_task)

        task.add_done_callback(_done)
        try:
            envelope, status = await asyncio.wait_for(
                asyncio.shield(task), timeout=config.server.request_timeout_s)
            return web.json_response(envelope, status=status)
        except asyncio.TimeoutError:
            # Do not cancel or release the channel-owned operation. The bounded
            # serial thread finishes and records its outcome in the duplicate
            # cache; the client receives explicit uncertain failure.
            envelope = failure_envelope(
                request_id=payload["request_id"],
                gateway_session_id=gateway_session_id,
                category="gateway_timeout",
                message=("Gateway processing exceeded request_timeout_s; physical "
                         "request outcome is uncertain and was not retried"),
                channel=payload["channel"], slave_id=payload["slave_id"],
                register_address=payload["register_address"],
                quantity=payload["quantity"])
            return web.json_response(envelope, status=504)

    async def status(request: web.Request):
        denied = check_client_and_auth(request)
        if denied is not None:
            return denied
        if not limiter.allow(request.remote or "unknown"):
            return failure_response(
                request_id=None, category="rate_limited",
                message="Gateway rate limit exceeded")
        try:
            from .. import __version__ as service_version
        except Exception:  # pragma: no cover
            service_version = "0.0.0+unknown"
        envelope = {
            "protocol": PROTOCOL_VERSION,
            "service": "ari-sofar-gateway",
            "service_version": service_version,
            "request_status": "success",
            "gateway_session_id": gateway_session_id,
            "gateway_status": "reachable",
            "channels": manager.status(),
            "registry": registry.snapshot(),
            "command": ({
                "configured": True,
                "device_id": command_config.device_id,
                "firmware": command_config.firmware,
                "protocol_version": command_config.protocol_version,
                "channel": command_config.channel,
                "slave_id": command_config.slave_id,
                "register_address": command_config.rule.register_address,
                "width": command_config.rule.width,
                "function_code": command_config.rule.function_code,
                "allowed_values": list(command_config.rule.allowed_values),
                "rules": [rule.to_public_dict()
                          for rule in command_config.rules],
                "autonomous": {
                    "configured": resolved_autonomous_token is not None,
                    "mode": ("autonomous_control"
                             if resolved_autonomous_token is not None else None),
                    "rules": ([rule.to_public_dict()
                               for rule in command_config.autonomous_rules()]
                              if resolved_autonomous_token is not None else []),
                },
                "commissioning": {
                    "configured": resolved_commissioning_token is not None,
                    "mode": ("commissioning_control"
                             if resolved_commissioning_token is not None else None),
                    "rules": ([rule.to_public_dict()
                               for rule in command_config.rules_for_credential(
                                   "commissioning_control")]
                              if resolved_commissioning_token is not None else []),
                    "max_selector_writes_per_lease": 2,
                },
                "pcu_telemetry": {
                    "configured": resolved_pcu_telemetry_token is not None,
                    "mode": ("pcu_telemetry_control"
                             if resolved_pcu_telemetry_token is not None else None),
                    "rules": ([rule.to_public_dict()
                               for rule in command_config.rules_for_credential(
                                   "pcu_telemetry_control")]
                              if resolved_pcu_telemetry_token is not None else []),
                    "requires_active_autonomous_control_lease": True,
                    "max_selector_writes_per_lease": 2,
                },
                "registry": command_registry.snapshot(),
                "ownership": command_ownership.status(),
            } if command_config is not None else {"configured": False}),
            "note": ("Gateway health/status does not initiate physical inverter "
                     "register reads; a reachable gateway does not prove inverter "
                     "responsiveness"),
        }
        return web.json_response(envelope, status=200)

    app.router.add_post(READ_ENDPOINT, read_holding_registers)
    app.router.add_get(STATUS_ENDPOINT, status)
    if command_config is not None:
        app.router.add_post(READBACK_ENDPOINT, command_readback)
        app.router.add_post(WRITE_ENDPOINT, command_write)
        app.router.add_get(COMMAND_OWNERSHIP_STATUS_ENDPOINT,
                           command_ownership_status)
        app.router.add_post(COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
                            command_ownership_acquire)
        app.router.add_post(COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
                            command_ownership_release)
        app.router.add_post(COMMAND_OWNERSHIP_REVOKE_ENDPOINT,
                            command_ownership_revoke)

    async def cleanup(_app):
        # Stop accepting work first, wait for bounded in-flight serial operations
        # (or cancel them safely), then release serial ownership.
        await asyncio.to_thread(
            manager.close, timeout_s=config.server.request_timeout_s + 1.0)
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


def build_ssl_context(config: GatewayConfig) -> ssl.SSLContext | None:
    server = config.server
    if server.tls_cert_file is None:
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        context.load_cert_chain(server.tls_cert_file, server.tls_key_file)
    except (OSError, ssl.SSLError) as exc:
        raise GatewayConfigurationError(
            f"Cannot load gateway TLS certificate/key: {exc}") from exc
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context
