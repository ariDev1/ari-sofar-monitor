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
from .protocol import (
    ERROR_RESPONSE_STATUS,
    PROTOCOL_VERSION,
    READ_ENDPOINT,
    STATUS_ENDPOINT,
    GatewayProtocolError,
    failure_envelope,
    payload_fingerprint,
    success_envelope,
    validate_request,
)

_LOGGER = logging.getLogger("ari_sofar.gateway")


def load_gateway_token(token_file: str | Path) -> str:
    path = Path(token_file)
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise GatewayConfigurationError(
            f"Gateway token file does not exist: {path}") from exc
    except OSError as exc:
        raise GatewayConfigurationError(
            f"Cannot inspect gateway token file: {exc}") from exc
    if info.st_mode & 0o077:
        raise GatewayConfigurationError(
            "Gateway token file permissions are too open; restrict to owner only "
            "(for example chmod 600)")
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise GatewayConfigurationError(
            f"Cannot read gateway token file: {exc}") from exc
    if not token:
        raise GatewayConfigurationError("Gateway token file is empty")
    return token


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
                       channel_manager: GatewayChannelManager | None = None,
                       serial_factories: dict | None = None) -> web.Application:
    if config.server.protocol_version != PROTOCOL_VERSION:
        raise GatewayConfigurationError("Unsupported gateway protocol version")
    auth_token = token if token is not None else load_gateway_token(config.server.token_file)
    if not isinstance(auth_token, str) or not auth_token:
        raise GatewayConfigurationError("Gateway authentication token must be non-empty")
    gateway_session_id = __import__("uuid").uuid4().hex
    manager = channel_manager or GatewayChannelManager(
        config, serial_factories=serial_factories)
    registry = RequestRegistry(
        ttl_s=config.server.duplicate_cache_ttl_s,
        max_entries=config.server.duplicate_cache_max_entries)
    limiter = RateLimiter(rate_per_second=config.server.rate_limit_per_second,
                          burst=config.server.rate_limit_burst)
    allowed_networks = _allowed_clients(config)
    active_tasks: set[asyncio.Task] = set()
    state = {"active_requests": 0}
    executor = ThreadPoolExecutor(
        max_workers=max(2, int(config.server.max_concurrent_requests) + 1),
        thread_name_prefix="ari-gateway")

    app = web.Application(client_max_size=config.server.max_request_bytes)

    def failure_response(*, request_id, category, message, status=None, **extra):
        envelope = failure_envelope(
            request_id=request_id,
            gateway_session_id=gateway_session_id,
            category=category,
            message=message,
            **extra)
        if status is None:
            status = ERROR_RESPONSE_STATUS.get(category, 400)
        return web.json_response(envelope, status=status)

    def check_client_and_auth(request):
        if not _client_allowed(request.remote, allowed_networks):
            return failure_response(
                request_id=None, category="forbidden_client",
                message="Client address is not permitted by gateway configuration")
        header = request.headers.get("Authorization", "")
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not supplied or \
                not hmac.compare_digest(supplied, auth_token):
            _LOGGER.warning("event=gateway_auth_failure remote=%s", request.remote)
            return failure_response(
                request_id=None, category="authentication_error",
                message="Gateway authentication required or invalid")
        return None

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
            _LOGGER.info(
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
        envelope = {
            "protocol": PROTOCOL_VERSION,
            "request_status": "success",
            "gateway_session_id": gateway_session_id,
            "gateway_status": "reachable",
            "channels": manager.status(),
            "registry": registry.snapshot(),
            "note": ("Gateway health/status does not initiate physical inverter "
                     "register reads; a reachable gateway does not prove inverter "
                     "responsiveness"),
        }
        return web.json_response(envelope, status=200)

    async def method_not_allowed(request: web.Request):
        return failure_response(
            request_id=None, category="method_not_allowed",
            message="Only the documented gateway endpoints and methods are supported")

    app.router.add_post(READ_ENDPOINT, read_holding_registers)
    app.router.add_get(STATUS_ENDPOINT, status)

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
