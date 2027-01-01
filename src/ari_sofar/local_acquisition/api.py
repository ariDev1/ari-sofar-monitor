"""Loopback-only authenticated snapshot/on-demand read API for local owner."""
from __future__ import annotations

from datetime import datetime, timezone
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
from pathlib import Path
import socket
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse
import zlib

from ..gateway.security import load_owner_only_token, token_matches
from ..transport.channel import is_loopback_host
from . import SERVICE_NAME, SNAPSHOT_CONTRACT, VERSION
from .config import LocalApiConfig, LocalPcuCommissioningConfig
from .pcu_commissioning import (
    EmsControllerHandoverClient, PcuCommissioningError,
    PcuLiveCommissioningCoordinator, PcuSelectorCommandClient,
    SelectorRestorationJournal, load_pcu_commissioning_authorization,
)
from .recorder import (
    DEFAULT_HISTORY_LIMIT, HISTORY_CONTRACT, MAX_HISTORY_LIMIT,
    RAW_HISTORY_CONTRACT,
)

MAX_REQUEST_BYTES = 4096
_ETAG_VOLATILE_KEYS = frozenset({"generated_at", "age_s"})


def _select_content_encoding(header: str | None) -> str | None:
    """Negotiate gzip/deflate only when explicitly accepted by the client."""
    if not header:
        return None
    qualities: dict[str, float] = {}
    for part in header.split(","):
        token, *params = part.strip().split(";")
        name = token.strip().lower()
        if not name:
            continue
        quality = 1.0
        for param in params:
            key, _, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
        if not 0.0 <= quality <= 1.0:
            quality = 0.0
        qualities[name] = quality

    def accepted(name: str) -> float:
        if name in qualities:
            return qualities[name]
        return qualities.get("*", 0.0)

    candidates = [
        (accepted("gzip"), 2, "gzip"),
        (accepted("deflate"), 1, "deflate"),
    ]
    quality, _preference, name = max(candidates)
    return name if quality > 0 else None


def _stable_etag_payload(value: Any) -> Any:
    """Canonical payload for ETag, excluding continuously ticking age fields.

    Block outcome/raw/freshness/sequence changes still alter the digest; only
    derived wall-clock age and generation timestamps are ignored so repeated
    reads within an unchanged completed cycle can return 304.
    """
    if isinstance(value, dict):
        return {
            key: _stable_etag_payload(item)
            for key, item in value.items()
            if key not in _ETAG_VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_stable_etag_payload(item) for item in value]
    return value


def _payload_etag(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        _stable_etag_payload(payload), sort_keys=True,
        separators=(",", ":")).encode("utf-8")
    return '"' + hashlib.sha256(canonical).hexdigest() + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    normalized = etag.strip()
    for candidate in header.split(","):
        token = candidate.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == normalized:
            return True
    return False


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Bounded keep-alive HTTP/1.1 server with explicit overload failures."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_class, *,
                 max_workers: int = 8, request_queue_size: int = 64,
                 socket_timeout_s: float = 4.0):
        self.request_queue_size = int(request_queue_size)
        self.max_workers = int(max_workers)
        self.socket_timeout_s = float(socket_timeout_s)
        self._worker_slots = threading.BoundedSemaphore(self.max_workers)
        self._stats_lock = threading.Lock()
        self.pcu_commissioning_lock = threading.Lock()
        self._active_requests: set[Any] = set()
        self.active_worker_count = 0
        self.total_connection_count = 0
        self.overload_rejection_count = 0
        self.not_modified_response_count = 0
        self.content_encoded_response_count = 0
        super().__init__(server_address, handler_class)

    def process_request(self, request, client_address):
        with self._stats_lock:
            self.total_connection_count += 1
        with self._stats_lock:
            self._active_requests.add(request)
        if not self._worker_slots.acquire(blocking=False):
            with self._stats_lock:
                self._active_requests.discard(request)
                self.overload_rejection_count += 1
            self._send_overload_response(request)
            self.shutdown_request(request)
            return
        with self._stats_lock:
            self.active_worker_count += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self._stats_lock:
                self._active_requests.discard(request)
                self.active_worker_count = max(
                    0, self.active_worker_count - 1)
            self._worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._stats_lock:
                self._active_requests.discard(request)
                self.active_worker_count = max(
                    0, self.active_worker_count - 1)
            self._worker_slots.release()

    def server_close(self):
        with self._stats_lock:
            active = list(self._active_requests)
        for request in active:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                request.close()
            except OSError:
                pass
        super().server_close()

    @staticmethod
    def _send_overload_response(request) -> None:
        try:
            body = json.dumps({
                "contract": SNAPSHOT_CONTRACT,
                "read_only": True,
                "physical_write_capability": False,
                "error": "server_overloaded",
                "error_category": "server_overloaded",
                "message": "Local acquisition API worker limit reached; retry shortly",
                "retry_after_s": 1,
            }, sort_keys=True, separators=(",", ":")).encode("utf-8")
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Cache-Control: no-store\r\n"
                b"Retry-After: 1\r\n"
                b"Connection: close\r\n\r\n" + body
            )
            try:
                request.settimeout(0.5)
            except OSError:
                pass
            request.sendall(response)
        except OSError:
            pass


def load_local_api_token(token_file: str | Path) -> str:
    return load_owner_only_token(token_file)


def _history_time(value: str, name: str) -> str:
    try:
        text = value.strip()
        # Raw '+' in an unescaped query string can decode as a space; ISO
        # timestamps never contain spaces, so normalize only that case.
        if " " in text:
            text = text.replace(" ", "+")
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid {name} timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{name} timezone required")
    return parsed.astimezone(timezone.utc).isoformat()


def _history_query(parsed, query: dict[str, list[str]]) -> dict[str, Any]:
    start = end = None
    if "start" in query:
        start = _history_time(query["start"][0], "start")
    if "end" in query:
        end = _history_time(query["end"][0], "end")
    channels: list[str] = []
    for key in ("channel", "channels"):
        for raw_value in query.get(key, []):
            for part in raw_value.split(","):
                if part.strip() and part.strip() not in channels:
                    channels.append(part.strip())
    raw_limit = (query.get("limit") or [str(DEFAULT_HISTORY_LIMIT)])[0]
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid limit") from exc
    if not 1 <= limit <= MAX_HISTORY_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_HISTORY_LIMIT}")
    after = None
    if "after" in query:
        try:
            after = int(query["after"][0])
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid after cursor") from exc
        if after < 0:
            raise ValueError("after must be non-negative")
    include_raw_raw = (query.get("include_raw") or ["0"])[0].strip().lower()
    if include_raw_raw not in ("0", "1", "false", "true", "no", "yes"):
        raise ValueError("invalid include_raw")
    include_raw = include_raw_raw in ("1", "true", "yes")
    allowed = {"start", "end", "channel", "channels", "limit", "after",
               "include_raw"}
    unknown = sorted(set(query) - allowed)
    if unknown:
        raise ValueError("unsupported query field(s): " + ", ".join(unknown))
    return {
        "start": start, "end": end,
        "channels": channels or None, "limit": limit,
        "after": after, "include_raw": include_raw,
    }


def _raw_history_query(parsed, query: dict[str, list[str]]) -> dict[str, Any]:
    start = end = None
    if "start" in query:
        start = _history_time(query["start"][0], "start")
    if "end" in query:
        end = _history_time(query["end"][0], "end")
    blocks: list[str] = []
    for key in ("block", "blocks"):
        for raw_value in query.get(key, []):
            for part in raw_value.split(","):
                if part.strip() and part.strip() not in blocks:
                    blocks.append(part.strip())
    raw_limit = (query.get("limit") or [str(DEFAULT_HISTORY_LIMIT)])[0]
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid limit") from exc
    if not 1 <= limit <= MAX_HISTORY_LIMIT:
        raise ValueError(f"limit must be 1..{MAX_HISTORY_LIMIT}")
    after = None
    if "after" in query:
        try:
            after = int(query["after"][0])
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid after cursor") from exc
        if after < 0:
            raise ValueError("after must be non-negative")
    allowed = {"start", "end", "block", "blocks", "limit", "after"}
    unknown = sorted(set(query) - allowed)
    if unknown:
        raise ValueError("unsupported query field(s): " + ", ".join(unknown))
    return {
        "start": start, "end": end, "blocks": blocks or None,
        "limit": limit, "after": after,
    }


class LocalApiError(ValueError):
    pass


class _LocalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = SERVICE_NAME
    sys_version = ""

    def setup(self):
        super().setup()
        timeout = getattr(self.server, "socket_timeout_s", 4.0)
        try:
            self.connection.settimeout(float(timeout))
        except OSError:
            pass

    def log_message(self, format, *args):  # noqa: A002
        return

    def _increment_server_stat(self, name: str) -> None:
        lock = getattr(self.server, "_stats_lock", None)
        if lock is None:
            return
        with lock:
            setattr(self.server, name,
                    int(getattr(self.server, name, 0)) + 1)

    def handle(self):
        try:
            super().handle()
        except (OSError, TimeoutError, ConnectionError):
            self.close_connection = True

    def _json(self, status: int, payload: dict[str, Any], *,
              authenticate: bool = False) -> None:
        serialization_failed = False
        try:
            encoded = json.dumps(payload, sort_keys=True,
                                 separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            # Explicit isolated failure; never let optional serialization
            # errors tear down the request handler or acquisition process.
            status = 500
            authenticate = False
            serialization_failed = True
            error = {
                "contract": SNAPSHOT_CONTRACT,
                "error": "response_serialization_failed",
                "error_category": "response_serialization_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }
            encoded = json.dumps(error, sort_keys=True,
                                 separators=(",", ":")).encode("utf-8")
        etag = None
        request_path = urlparse(getattr(self, "path", "") or "").path
        if status == 200 and getattr(self, "command", None) == "GET" \
                and not serialization_failed and request_path in (
                    "/v1/snapshot", "/v1/status", "/v1/health"):
            etag = _payload_etag(payload)
            if _etag_matches(self.headers.get("If-None-Match"), etag):
                self._increment_server_stat("not_modified_response_count")
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Vary", "Accept-Encoding")
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                return
        body = encoded
        content_encoding = None
        selected = _select_content_encoding(
            self.headers.get("Accept-Encoding"))
        if selected is not None:
            try:
                if selected == "gzip":
                    body = gzip.compress(encoded, compresslevel=6)
                else:
                    body = zlib.compress(encoded, 6)
                content_encoding = selected
                self._increment_server_stat(
                    "content_encoded_response_count")
            except Exception:
                body = encoded
                content_encoding = None
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept-Encoding")
        if etag is not None:
            self.send_header("ETag", etag)
        if content_encoding is not None:
            self.send_header("Content-Encoding", content_encoding)
        if authenticate:
            self.send_header("WWW-Authenticate", "Bearer")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

    def _authenticated(self) -> bool:
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return False
        provided = header[len(prefix):].strip()
        if not provided:
            return False
        return token_matches(provided, self.server.api_token)  # type: ignore[attr-defined]

    def do_GET(self):  # noqa: N802
        if not self._authenticated():
            self._json(401, {"contract": SNAPSHOT_CONTRACT,
                             "error": "authentication_required"},
                       authenticate=True)
            return
        parsed = urlparse(self.path)
        owner = self.server.owner  # type: ignore[attr-defined]
        if parsed.path == "/v1/health":
            self._json(200, {
                "contract": SNAPSHOT_CONTRACT,
                "service": SERVICE_NAME,
                "service_version": VERSION,
                "status": "ok",
                "read_only": True,
                "physical_write_capability": False,
            })
            return
        if parsed.path == "/v1/snapshot":
            self._json(200, owner.snapshot())
            return
        if parsed.path == "/v1/status":
            self._json(200, owner.status())
            return
        if parsed.path == "/v1/events":
            query = parse_qs(parsed.query)
            raw_limit = (query.get("limit") or ["200"])[0]
            try:
                limit = int(raw_limit)
                after = (int(query["after_sequence"][0])
                         if "after_sequence" in query else None)
                before = (int(query["before_sequence"][0])
                          if "before_sequence" in query else None)
                newest_first = (query.get("order") or ["asc"])[0].lower() == "desc"
                result = owner.events(
                    limit=limit, after_sequence=after,
                    before_sequence=before, newest_first=newest_first)
                result["retained_cursor"] = {
                    "after_sequence": after,
                    "before_sequence": before,
                    "newest_first": newest_first,
                    "bounded_limit": min(max(1, limit), 1000),
                }
            except (TypeError, ValueError):
                self._json(400, {"contract": SNAPSHOT_CONTRACT,
                                 "error": "invalid_event_query"})
                return
            self._json(200, result)
            return
        if parsed.path == "/v1/ownership":
            self._json(200, {
                "contract": SNAPSHOT_CONTRACT,
                "read_only": True,
                "ownership": owner.ownership.status(),
            })
            return
        if parsed.path == "/v1/history":
            query = parse_qs(parsed.query, keep_blank_values=False)
            try:
                kwargs = _history_query(parsed, query)
                result = owner.history(**kwargs)
            except (TypeError, ValueError) as exc:
                message = str(exc)
                category = ("history_channel_not_recorded"
                            if message.startswith("unknown channel:")
                            else "invalid_history_query")
                self._json(400, {"contract": HISTORY_CONTRACT,
                                 "read_only": True,
                                 "physical_write_capability": False,
                                 "error": "invalid_history_query",
                                 "error_category": category,
                                 "message": message})
                return
            self._json(200, result)
            return
        if parsed.path == "/v1/history/blocks":
            query = parse_qs(parsed.query, keep_blank_values=False)
            try:
                kwargs = _raw_history_query(parsed, query)
                result = owner.raw_history(**kwargs)
            except (TypeError, ValueError) as exc:
                self._json(400, {"contract": RAW_HISTORY_CONTRACT,
                                 "read_only": True,
                                 "physical_write_capability": False,
                                 "error": "invalid_raw_history_query",
                                 "error_category": "invalid_raw_history_query",
                                 "message": str(exc)})
                return
            self._json(200, result)
            return
        if parsed.path == "/v1/sessions":
            self._json(200, owner.recording_sessions())
            return
        if parsed.path.startswith("/v1/sessions/") and \
                parsed.path.endswith("/history"):
            session_id = parsed.path[len("/v1/sessions/"):-len("/history")]
            query = parse_qs(parsed.query, keep_blank_values=False)
            try:
                kwargs = _history_query(parsed, query)
                result = owner.recording_session_history(session_id, **kwargs)
            except (TypeError, ValueError) as exc:
                self._json(400, {"contract": HISTORY_CONTRACT,
                                 "read_only": True,
                                 "physical_write_capability": False,
                                 "error": "invalid_session_query",
                                 "message": str(exc)})
                return
            self._json(200, result)
            return
        self._json(404, {"contract": SNAPSHOT_CONTRACT, "error": "not_found"})

    def _pcu_commissioning_authenticated(self) -> bool:
        expected = getattr(self.server, "pcu_commissioning_token", None)
        if not expected:
            return False
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return False
        provided = header[len(prefix):].strip()
        return bool(provided) and token_matches(provided, expected)

    def _handle_pcu_commissioning(self, path: str) -> bool:
        config = getattr(self.server, "pcu_commissioning_status", None)
        if not isinstance(config, dict) or not config.get("enabled"):
            return False
        if not self._pcu_commissioning_authenticated():
            self._json(401, {
                "contract": "ari_sofar_pcu_commissioning_v1",
                "request_status": "failure",
                "error_category": "commissioning_authentication_required",
                "error": "dedicated local PCU commissioning token required",
            }, authenticate=True)
            return True
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_REQUEST_BYTES:
            self._json(400, {
                "contract": "ari_sofar_pcu_commissioning_v1",
                "request_status": "failure",
                "error_category": "invalid_request",
                "error": "bounded JSON body required"})
            return True
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            self._json(400, {
                "contract": "ari_sofar_pcu_commissioning_v1",
                "request_status": "failure",
                "error_category": "invalid_request",
                "error": "invalid JSON"})
            return True
        if not isinstance(payload, dict) or payload:
            self._json(400, {
                "contract": "ari_sofar_pcu_commissioning_v1",
                "request_status": "failure",
                "error_category": "invalid_request",
                "error": "commissioning request body must be an empty JSON object; "
                         "all authority comes from the owner-only authorization file"})
            return True
        cfg = self.server.pcu_commissioning_config  # type: ignore[attr-defined]
        owner = self.server.owner  # type: ignore[attr-defined]
        try:
            authorization = load_pcu_commissioning_authorization(
                cfg.authorization_file)
            command_client = PcuSelectorCommandClient(
                address=authorization.gateway_address,
                port=authorization.gateway_port,
                gateway_channel=authorization.gateway_channel,
                slave_id=authorization.slave_id,
                device_id=authorization.device_id,
                firmware=authorization.firmware,
                protocol_version=authorization.protocol_version,
                token_file=authorization.command_token_file,
                use_tls=False,
                network_timeout_s=max(4.0, float(
                    getattr(owner.config.gateway, "network_timeout_s", 4.0))))
            controller = EmsControllerHandoverClient(
                address=cfg.controller_address, port=cfg.controller_port,
                config_token_file=cfg.controller_config_token_file,
                status_token_file=cfg.controller_status_token_file,
                device_id=authorization.device_id, use_tls=False,
                network_timeout_s=5.0)
            coordinator = PcuLiveCommissioningCoordinator(
                owner=owner, authorization=authorization,
                command_client=command_client,
                journal=SelectorRestorationJournal(cfg.journal_file),
                controller_handover=controller)
            operation = ("preflight" if path.endswith("/preflight") else
                         "recover" if path.endswith("/recover") else "run")
            with self.server.pcu_commissioning_lock:
                if operation == "preflight":
                    result = coordinator.preflight()
                elif operation == "recover":
                    result = coordinator.recover_pending_restoration()
                else:
                    result = coordinator.run()
            try:
                owner._emit(
                    f"pcu_commissioning_{operation}", "info",
                    {"operation": operation,
                     "outcome": result.get("outcome"),
                     "ok": bool(result.get("ok")),
                     "request_status": result.get("request_status"),
                     "transaction_id": result.get("transaction_id"),
                     "restoration_required": bool(
                         result.get("restoration_required")),
                     "restoration_verified": bool(
                         result.get("restoration_verified")),
                     "selector_write_count": result.get("selector_write_count"),
                     "blockers": list(result.get("blockers") or [])})
            except Exception:
                pass
            self._json(200, result)
        except PcuCommissioningError as exc:
            try:
                owner._emit(
                    "pcu_commissioning_refused", "warning",
                    {"operation": path.rsplit("/", 1)[-1],
                     "error_category": exc.category,
                     "blockers": list(exc.blockers or [])})
            except Exception:
                pass
            self._json(409, {
                "contract": "ari_sofar_pcu_commissioning_v1",
                "request_status": "failure",
                "error_category": exc.category,
                "error": str(exc),
                "blockers": exc.blockers,
                "physical_write_capability": False,
            })
        except Exception as exc:
            try:
                owner._emit(
                    "pcu_commissioning_failed", "error",
                    {"operation": path.rsplit("/", 1)[-1],
                     "error_type": type(exc).__name__})
            except Exception:
                pass
            self._json(500, {
                "contract": "ari_sofar_pcu_commissioning_v1",
                "request_status": "failure",
                "error_category": "commissioning_internal_error",
                "error": f"{type(exc).__name__}: {exc}",
                "physical_write_capability": False,
            })
        return True

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in (
                "/v1/pcu-commissioning/preflight",
                "/v1/pcu-commissioning/run",
                "/v1/pcu-commissioning/recover"):
            if self._handle_pcu_commissioning(parsed.path):
                return
            self._json(404, {"contract": SNAPSHOT_CONTRACT,
                             "error": "not_found",
                             "message": "PCU commissioning endpoint is disabled"})
            return
        if not self._authenticated():
            self._json(401, {"contract": SNAPSHOT_CONTRACT,
                             "error": "authentication_required"},
                       authenticate=True)
            return
        if parsed.path not in ("/v1/read", "/v1/ownership/acquire",
                               "/v1/ownership/release",
                               "/v1/sessions/start", "/v1/sessions/stop"):
            self._json(404, {"contract": SNAPSHOT_CONTRACT,
                             "error": "not_found",
                             "message": "Only snapshot/read/ownership/session endpoints exist"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_REQUEST_BYTES:
            self._json(400, {"request_status": "failure",
                             "error_category": "invalid_request",
                             "error": "bounded JSON body required"})
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._json(400, {"request_status": "failure",
                             "error_category": "invalid_request",
                             "error": "invalid JSON"})
            return
        owner = self.server.owner  # type: ignore[attr-defined]
        if parsed.path == "/v1/sessions/start":
            allowed = {"channels", "duration_s", "quota_bytes", "label"}
            if not isinstance(payload, dict) or set(payload) - allowed:
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "only channels/duration_s/quota_bytes/label are allowed"})
                return
            channels = payload.get("channels")
            if channels is not None and (
                    not isinstance(channels, list) or any(
                        not isinstance(item, str) for item in channels)):
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "channels must be an array of channel names"})
                return
            try:
                result = owner.start_recording_session(
                    channels=channels, duration_s=payload.get("duration_s"),
                    quota_bytes=payload.get("quota_bytes"),
                    label=payload.get("label"))
            except (TypeError, ValueError) as exc:
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_session",
                                 "error": str(exc)})
                return
            self._json(200, {"request_status": "success", **result})
            return
        if parsed.path == "/v1/sessions/stop":
            if not isinstance(payload, dict) or set(payload) - {"session_id"}:
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "only session_id is allowed"})
                return
            try:
                result = owner.stop_recording_session(payload.get("session_id"))
            except (TypeError, ValueError) as exc:
                self._json(409, {"request_status": "failure",
                                 "error_category": "session_not_active",
                                 "error": str(exc)})
                return
            self._json(200, {"request_status": "success", **result})
            return
        if parsed.path in ("/v1/ownership/acquire", "/v1/ownership/release"):
            from .ownership import (CONTROL_MODES, OwnershipConflictError,
                                    OwnershipError)
            if not isinstance(payload, dict):
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "JSON object required"})
                return
            if parsed.path == "/v1/ownership/acquire":
                allowed = {"mode", "owner_id", "ttl_s", "reason",
                           "wait_timeout_s"}
                if set(payload) - allowed:
                    self._json(400, {"request_status": "failure",
                                     "error_category": "invalid_request",
                                     "error": "unsupported ownership field"})
                    return
                mode = payload.get("mode")
                owner_id = payload.get("owner_id")
                if mode not in CONTROL_MODES or not isinstance(owner_id, str) \
                        or not owner_id.strip():
                    self._json(400, {"request_status": "failure",
                                     "error_category": "invalid_request",
                                     "error": "control mode and owner_id required"})
                    return
                try:
                    status = owner.acquire_control_ownership(
                        mode, owner_id.strip(),
                        ttl_s=payload.get("ttl_s", 120.0),
                        reason=payload.get("reason"),
                        wait_timeout_s=payload.get("wait_timeout_s", 3.0))
                except OwnershipConflictError as exc:
                    self._json(409, {"request_status": "failure",
                                     "error_category": "ownership_conflict",
                                     "error": str(exc)})
                    return
                except (OwnershipError, ValueError) as exc:
                    self._json(409, {"request_status": "failure",
                                     "error_category": "ownership_handover_failed",
                                     "error": str(exc)})
                    return
                self._json(200, {"request_status": "success",
                                 "contract": SNAPSHOT_CONTRACT,
                                 "ownership": status})
                return
            allowed = {"owner_id", "mode"}
            if set(payload) - allowed:
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "unsupported ownership release field"})
                return
            owner_id = payload.get("owner_id")
            mode = payload.get("mode")
            if not isinstance(owner_id, str) or not owner_id.strip():
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "owner_id required"})
                return
            try:
                status = owner.release_control_ownership(owner_id.strip(), mode)
            except OwnershipConflictError as exc:
                self._json(409, {"request_status": "failure",
                                 "error_category": "ownership_conflict",
                                 "error": str(exc)})
                return
            except OwnershipError as exc:
                self._json(409, {"request_status": "failure",
                                 "error_category": "ownership_release_failed",
                                 "error": str(exc)})
                return
            self._json(200, {"request_status": "success",
                             "contract": SNAPSHOT_CONTRACT,
                             "ownership": status})
            return
        if parsed.path == "/v1/read":
            allowed = {"request_id", "address", "quantity", "timeout_s"}
            if not isinstance(payload, dict) or set(payload) - allowed:
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "Only read-only address/quantity/timeout_s fields are allowed"})
                return
            address = payload.get("address")
            quantity = payload.get("quantity")
            timeout_s = payload.get("timeout_s")
            request_id = payload.get("request_id")
            if request_id is not None and not isinstance(request_id, str):
                self._json(400, {"request_status": "failure",
                                 "error_category": "invalid_request",
                                 "error": "request_id must be a string"})
                return
            result = owner.request_read(address, quantity, timeout_s=timeout_s,
                                        request_id=request_id)
            self._json(200, result)
            return

    def do_PUT(self):  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self):  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self):  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self):
        if not self._authenticated():
            self._json(401, {"contract": SNAPSHOT_CONTRACT,
                             "error": "authentication_required"},
                       authenticate=True)
            return
        self._json(405, {"contract": SNAPSHOT_CONTRACT,
                         "error": "read_only_api",
                         "message": "No register-write or configuration endpoints exist"})


class LocalAcquisitionApi:
    def __init__(self, config: LocalApiConfig, owner, *,
                 token: str | None = None,
                 pcu_commissioning_config: LocalPcuCommissioningConfig | None = None):
        if not is_loopback_host(config.bind_address):
            raise LocalApiError("local acquisition API bind address must be loopback")
        self.config = config
        self.owner = owner
        self._pcu_commissioning_lock = threading.Lock()
        self._token = token if token is not None else load_local_api_token(
            config.token_file)
        if not isinstance(self._token, str) or not self._token.strip():
            raise LocalApiError("local acquisition API token must be non-empty")
        if pcu_commissioning_config is None:
            pcu_commissioning_config = getattr(
                getattr(owner, "config", None), "pcu_commissioning", None)
        if pcu_commissioning_config is None:
            pcu_commissioning_config = LocalPcuCommissioningConfig()
        self.pcu_commissioning_config = pcu_commissioning_config
        self._pcu_commissioning_token = None
        if pcu_commissioning_config.enabled:
            self._pcu_commissioning_token = load_owner_only_token(
                pcu_commissioning_config.token_file)
            if not self._pcu_commissioning_token or \
                    token_matches(self._pcu_commissioning_token,
                                        self._token):
                raise LocalApiError(
                    "PCU commissioning token must be distinct from the "
                    "read/snapshot API token")
        self._server: _BoundedThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> "LocalAcquisitionApi":
        if self._server is not None:
            return self
        server = _BoundedThreadingHTTPServer(
            (self.config.bind_address, self.config.port), _LocalHandler,
            max_workers=self.config.max_workers,
            request_queue_size=self.config.request_queue_size,
            socket_timeout_s=self.config.request_timeout_s)
        server.owner = self.owner  # type: ignore[attr-defined]
        server.api_token = self._token  # type: ignore[attr-defined]
        server.pcu_commissioning_config = self.pcu_commissioning_config  # type: ignore[attr-defined]
        server.pcu_commissioning_token = self._pcu_commissioning_token  # type: ignore[attr-defined]
        server.pcu_commissioning_status = {  # type: ignore[attr-defined]
            "enabled": bool(self.pcu_commissioning_config.enabled)}
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.2},
            name="local-acquisition-api", daemon=True)
        self._thread.start()
        return self

    @property
    def port(self) -> int:
        if self._server is None:
            return self.config.port
        return int(self._server.server_address[1])

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2.0)
