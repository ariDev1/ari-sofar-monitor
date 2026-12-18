"""Bounded read-only GET /v1/status probe for deployed gateway capabilities.

This module performs no serial I/O and no register read/write.  It uses the
existing authenticated read credential and returns a bounded status envelope;
command-rule classification lives in the transport-free control capability
layer.
"""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import ssl
import threading
import time
from typing import Any, Mapping

from ari_sofar.gateway.protocol import STATUS_ENDPOINT
from ari_sofar.gateway.security import TokenFileError, load_owner_only_token
from ari_sofar.transport.channel import is_loopback_host

_STATUS_CACHE_TTL_S = 5.0
# Transient unreachable/HTTP/auth probe results are cached only briefly so a
# gateway reconnect or restored tunnel is observed promptly without probing on
# every request. Successful status payloads keep the bounded 5 s cache.
_STATUS_FAILURE_CACHE_TTL_S = 1.0
_STATUS_CACHE_MAX_ENTRIES = 32
_STATUS_MAX_RESPONSE_BYTES = 262144
_cache_lock = threading.Lock()
_status_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _probe_envelope(*, probe_status: str, status: Mapping[str, Any] | None = None,
                    error: str | None = None, device=None) -> dict[str, Any]:
    return {
        "probe_status": probe_status,
        "observed_at": _iso_now(),
        "error": error,
        "status": dict(status) if isinstance(status, Mapping) else None,
        "gateway": {
            "address": getattr(device, "address", None),
            "port": getattr(device, "port", None),
            "gateway_channel": getattr(device, "gateway_channel", None) or None,
            "use_tls": bool(getattr(device, "use_tls", False)) if device is not None else None,
            "token_file": str(getattr(device, "token_file", "") or "") or None,
        },
    }


def probe_gateway_status(device, *, timeout_s: float | None = None) -> dict[str, Any]:
    """GET the authenticated gateway status with a small bounded result cache."""
    address = str(getattr(device, "address", "") or "").strip()
    port = getattr(device, "port", None)
    use_tls = bool(getattr(device, "use_tls", True))
    ca_file = getattr(device, "ca_file", None)
    token_file = getattr(device, "token_file", None)
    channel = str(getattr(device, "gateway_channel", "") or "").strip()
    if not address or isinstance(port, bool) or not isinstance(port, int) or \
            not 1 <= port <= 65535:
        return _probe_envelope(probe_status="configuration_error",
                               error="gateway_endpoint_not_configured", device=device)
    if not use_tls and not is_loopback_host(address):
        return _probe_envelope(
            probe_status="configuration_error",
            error="plaintext_gateway_status_probe_requires_loopback", device=device)
    if not token_file or not str(token_file).strip():
        return _probe_envelope(probe_status="configuration_error",
                               error="gateway_read_token_file_not_configured",
                               device=device)
    try:
        token = load_owner_only_token(token_file)
    except TokenFileError as exc:
        return _probe_envelope(probe_status="configuration_error",
                               error=f"gateway_read_token_invalid:{exc}", device=device)
    if timeout_s is None:
        configured = getattr(device, "network_timeout_s", 1.0)
        try:
            configured = float(configured)
        except (TypeError, ValueError):
            configured = 1.0
        timeout_s = min(max(configured, 0.25), 2.0)
    cache_key = (address, port, use_tls, str(ca_file or ""), str(token_file),
                 channel, str(getattr(device, "id", "") or ""))
    now = time.monotonic()
    with _cache_lock:
        cached = _status_cache.get(cache_key)
        if cached is not None:
            cached_ok = (cached[1].get("probe_status") == "ok")
            ttl = _STATUS_CACHE_TTL_S if cached_ok else _STATUS_FAILURE_CACHE_TTL_S
            if now - cached[0] < ttl:
                return dict(cached[1])
    connection = None
    try:
        if use_tls:
            context = ssl.create_default_context(cafile=str(ca_file) if ca_file else None)
            connection = http.client.HTTPSConnection(
                address, port, timeout=timeout_s, context=context)
        else:
            connection = http.client.HTTPConnection(address, port, timeout=timeout_s)
        connection.request("GET", STATUS_ENDPOINT, headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Connection": "close",
        })
        response = connection.getresponse()
        raw = response.read(_STATUS_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _STATUS_MAX_RESPONSE_BYTES:
            envelope = _probe_envelope(
                probe_status="invalid_response",
                error="gateway_status_response_too_large", device=device)
        elif response.status in (401, 403):
            envelope = _probe_envelope(
                probe_status="unauthorized",
                error=f"gateway_status_http_{response.status}", device=device)
        elif response.status != 200:
            envelope = _probe_envelope(
                probe_status="http_error",
                error=f"gateway_status_http_{response.status}", device=device)
        else:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                payload = None
            if not isinstance(payload, Mapping):
                envelope = _probe_envelope(
                    probe_status="invalid_response",
                    error="gateway_status_response_not_json_object", device=device)
            elif payload.get("request_status") not in (None, "success"):
                envelope = _probe_envelope(
                    probe_status="invalid_response",
                    error="gateway_status_request_not_success",
                    status=payload, device=device)
            else:
                envelope = _probe_envelope(
                    probe_status="ok", status=payload, device=device)
    except (OSError, TimeoutError, ssl.SSLError, http.client.HTTPException) as exc:
        envelope = _probe_envelope(
            probe_status="unreachable",
            error=f"gateway_status_probe_failed:{type(exc).__name__}", device=device)
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    with _cache_lock:
        if len(_status_cache) >= _STATUS_CACHE_MAX_ENTRIES:
            oldest = min(_status_cache, key=lambda key: _status_cache[key][0])
            _status_cache.pop(oldest, None)
        _status_cache[cache_key] = (time.monotonic(), dict(envelope))
    return envelope


def clear_gateway_status_cache() -> None:
    """Drop cached status probe results (e.g. explicit reconnect verification)."""
    with _cache_lock:
        _status_cache.clear()


default_gateway_command_capability_probe = probe_gateway_status
