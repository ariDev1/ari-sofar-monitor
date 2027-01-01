"""Authenticated read-only client for the local acquisition snapshot API."""
from __future__ import annotations

import copy
import gzip
import http.client
import io
import json
from pathlib import Path
import select
import socket
import ssl
import threading
import time
import uuid
import zlib
from typing import Any, Iterable
from urllib.parse import urlencode

from ..gateway.security import TokenFileError, load_owner_only_token
from ..transport.channel import is_loopback_host
from ..compatibility import check_component_identity
from . import SNAPSHOT_CONTRACT
from .recorder import HISTORY_CONTRACT, RAW_HISTORY_CONTRACT

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_CONNECTIONS = 4


class SnapshotClientError(RuntimeError):
    def __init__(self, message: str, *, category: str = "snapshot_unavailable"):
        super().__init__(message)
        self.category = category


class _StaleConnection(Exception):
    def __init__(self, original: BaseException):
        super().__init__(str(original))
        self.original = original


def load_snapshot_token(token_file: str | Path) -> str:
    try:
        return load_owner_only_token(token_file)
    except TokenFileError as exc:
        raise SnapshotClientError(str(exc), category="snapshot_auth_error") from exc


class SnapshotClient:
    """Loopback/TLS HTTP client exposing only snapshot/status/read requests.

    Connections are persistent HTTP/1.1 keep-alive connections kept in a
    small bounded pool.  Stale keep-alive connections are transparently
    replaced for idempotent GET requests, timeouts fail closed without an
    immediate retry storm, gzip/deflate response bodies are decoded, and
    snapshot ETag/If-None-Match state returns the cached snapshot on 304.
    """

    def __init__(self, address: str = "127.0.0.1", *, port: int = 18082,
                 token: str | None = None, token_file: str | Path | None = None,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0,
                 max_response_bytes: int = MAX_RESPONSE_BYTES,
                 max_connections: int = DEFAULT_MAX_CONNECTIONS,
                 expected_device_id: str = "inverter_home"):
        if not isinstance(address, str) or not address.strip():
            raise SnapshotClientError("snapshot address is required",
                                      category="configuration_error")
        address = address.strip()
        if isinstance(port, bool) or not isinstance(port, int) or \
                not 1 <= port <= 65535:
            raise SnapshotClientError("port must be 1..65535",
                                      category="configuration_error")
        if use_tls and not ca_file:
            raise SnapshotClientError("ca_file is required for TLS",
                                      category="configuration_error")
        if not use_tls and not is_loopback_host(address):
            raise SnapshotClientError(
                "Plaintext snapshot HTTP is permitted only on loopback; "
                "use TLS/tunnel for non-loopback", category="configuration_error")
        if token is None:
            if token_file is None:
                raise SnapshotClientError("snapshot token or token_file required",
                                          category="configuration_error")
            token = load_snapshot_token(token_file)
        if not isinstance(token, str) or not token.strip():
            raise SnapshotClientError("snapshot token must be non-empty",
                                      category="configuration_error")
        if not isinstance(network_timeout_s, (int, float)) or \
                isinstance(network_timeout_s, bool) or network_timeout_s <= 0:
            raise SnapshotClientError("network_timeout_s must be positive",
                                      category="configuration_error")
        if isinstance(max_connections, bool) or \
                not isinstance(max_connections, int) or \
                not 1 <= max_connections <= 64:
            raise SnapshotClientError(
                "max_connections must be 1..64",
                category="configuration_error")
        if isinstance(max_response_bytes, bool) or \
                not isinstance(max_response_bytes, int) or \
                max_response_bytes <= 0:
            raise SnapshotClientError(
                "max_response_bytes must be positive",
                category="configuration_error")
        if not isinstance(expected_device_id, str) or not expected_device_id.strip():
            raise SnapshotClientError("expected_device_id must be non-empty",
                                      category="configuration_error")
        self.expected_device_id = expected_device_id.strip()
        self.address = address
        self.port = port
        self.use_tls = bool(use_tls)
        self.ca_file = str(ca_file) if ca_file else None
        self.network_timeout_s = float(network_timeout_s)
        self.max_response_bytes = int(max_response_bytes)
        self.max_connections = int(max_connections)
        self._token = token
        self._pool_lock = threading.Condition(threading.RLock())
        self._idle_connections: list[Any] = []
        self._open_connections = 0
        self._generation = 0
        self._etag_lock = threading.RLock()
        self._snapshot_etag: str | None = None
        self._cached_snapshot: dict[str, Any] | None = None
        self.compatibility_warnings: list[str] = []
        self._ssl_context = None
        if self.use_tls:
            try:
                self._ssl_context = ssl.create_default_context(cafile=self.ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise SnapshotClientError(
                    f"Cannot load TLS configuration: {exc}",
                    category="configuration_error") from exc

    def _new_connection(self):
        if self.use_tls:
            return http.client.HTTPSConnection(
                self.address, self.port,
                timeout=self.network_timeout_s, context=self._ssl_context)
        return http.client.HTTPConnection(
            self.address, self.port, timeout=self.network_timeout_s)

    def _connect(self):
        connection = self._new_connection()
        try:
            connection.connect()
            return connection
        except (socket.timeout, TimeoutError) as exc:
            try:
                connection.close()
            except Exception:
                pass
            raise SnapshotClientError(
                f"snapshot network timeout: {exc}",
                category="snapshot_unavailable") from exc
        except (OSError, http.client.HTTPException) as exc:
            try:
                connection.close()
            except Exception:
                pass
            raise SnapshotClientError(
                f"snapshot unavailable: {type(exc).__name__}: {exc}",
                category="snapshot_unavailable") from exc

    @staticmethod
    def _connection_alive(connection: Any) -> bool:
        sock = getattr(connection, "sock", None)
        if sock is None:
            return False
        try:
            if sock.fileno() < 0:
                return False
            readable, _, _ = select.select([sock], [], [], 0.0)
            if readable:
                # An idle HTTP/1.1 connection with readable data is either a
                # clean peer EOF (server idle timeout) or unexpected bytes;
                # discard it rather than sending a request into a closed pipe.
                try:
                    peek = sock.recv(1, socket.MSG_PEEK)
                except OSError:
                    return False
                if peek == b"" or peek:
                    return False
            return True
        except (OSError, ValueError):
            return False

    def _acquire_connection(self):
        deadline = time.monotonic() + max(0.05, self.network_timeout_s)
        with self._pool_lock:
            while True:
                if self._idle_connections:
                    connection = self._idle_connections.pop()
                    if self._connection_alive(connection):
                        return connection, self._generation
                    try:
                        connection.close()
                    except Exception:
                        pass
                    self._open_connections = max(
                        0, self._open_connections - 1)
                    self._pool_lock.notify()
                    continue
                if self._open_connections < self.max_connections:
                    self._open_connections += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SnapshotClientError(
                        "snapshot connection pool exhausted",
                        category="snapshot_unavailable")
                self._pool_lock.wait(timeout=remaining)
        try:
            connection = self._connect()
        except BaseException:
            with self._pool_lock:
                self._open_connections = max(0, self._open_connections - 1)
                self._pool_lock.notify()
            raise
        with self._pool_lock:
            generation = self._generation
        return connection, generation

    def _release_connection(self, connection: Any, generation: int,
                            reusable: bool) -> None:
        if reusable:
            with self._pool_lock:
                if generation == self._generation and \
                        len(self._idle_connections) < self.max_connections:
                    self._idle_connections.append(connection)
                    self._pool_lock.notify()
                    return
        try:
            connection.close()
        except Exception:
            pass
        with self._pool_lock:
            self._open_connections = max(0, self._open_connections - 1)
            self._pool_lock.notify()

    def _decode_body(self, raw: bytes, encoding: str) -> bytes:
        limit = int(self.max_response_bytes)
        try:
            if encoding == "gzip":
                with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as stream:
                    decoded = stream.read(limit + 1)
                    if len(decoded) <= limit and stream.read(1):
                        decoded += b"x"
                if len(decoded) > limit:
                    raise SnapshotClientError(
                        "snapshot decompressed response too large",
                        category="snapshot_invalid_response")
                return decoded
            if encoding == "deflate":
                for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
                    try:
                        decoder = zlib.decompressobj(wbits)
                        decoded = decoder.decompress(raw, limit + 1)
                        if len(decoded) <= limit:
                            decoded += decoder.flush(limit + 1 - len(decoded))
                        if len(decoded) > limit:
                            raise SnapshotClientError(
                                "snapshot decompressed response too large",
                                category="snapshot_invalid_response")
                        return decoded
                    except zlib.error:
                        continue
                raise zlib.error("invalid deflate stream")
        except SnapshotClientError:
            raise
        except (OSError, zlib.error, EOFError) as exc:
            raise SnapshotClientError(
                f"snapshot content decoding failed: {type(exc).__name__}: {exc}",
                category="snapshot_invalid_response") from exc
        raise SnapshotClientError(
            f"unsupported snapshot content encoding: {encoding}",
            category="snapshot_invalid_response")

    def _perform_request_once(self, method: str, path: str,
                              body: bytes | None,
                              headers: dict[str, str]
                              ) -> tuple[int, dict[str, str], Any]:
        connection, generation = self._acquire_connection()
        released = False

        def release(reusable: bool) -> None:
            nonlocal released
            if not released:
                self._release_connection(connection, generation, reusable)
                released = True

        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            status = response.status
            response_headers = {
                str(key).lower(): str(value)
                for key, value in response.getheaders()
            }
            raw = response.read(self.max_response_bytes + 1)
            will_close = response.will_close
            if len(raw) > self.max_response_bytes:
                raise SnapshotClientError(
                    "snapshot response too large",
                    category="snapshot_invalid_response")
            encoding = response_headers.get("content-encoding", "").strip().lower()
            if raw and encoding and encoding != "identity":
                raw = self._decode_body(raw, encoding)
                if len(raw) > self.max_response_bytes:
                    raise SnapshotClientError(
                        "snapshot response too large",
                        category="snapshot_invalid_response")
            parsed: Any = None
            if status != 304 and raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise SnapshotClientError(
                        f"snapshot returned invalid JSON (HTTP {status})",
                        category="snapshot_invalid_response") from exc
                if not isinstance(parsed, dict):
                    raise SnapshotClientError(
                        "snapshot response must be an object",
                        category="snapshot_invalid_response")
            reusable = not will_close
            release(reusable)
            return status, response_headers, parsed
        except SnapshotClientError:
            release(False)
            raise
        except (socket.timeout, TimeoutError) as exc:
            release(False)
            raise SnapshotClientError(
                f"snapshot request timeout: {exc}",
                category="snapshot_unavailable") from exc
        except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                http.client.CannotSendRequest, http.client.ResponseNotReady,
                BrokenPipeError, ConnectionResetError) as exc:
            release(False)
            raise _StaleConnection(exc) from exc
        except (OSError, http.client.HTTPException) as exc:
            release(False)
            raise SnapshotClientError(
                f"snapshot request failed: {type(exc).__name__}: {exc}",
                category="snapshot_unavailable") from exc

    def _request_response(self, method: str, path: str,
                          payload: dict[str, Any] | None = None, *,
                          extra_headers: dict[str, str] | None = None
                          ) -> tuple[int, dict[str, str], Any]:
        body = None if payload is None else json.dumps(
            payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
            "Authorization": f"Bearer {self._token}",
            "Connection": "keep-alive",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        attempts = 2 if method == "GET" else 1
        last_stale: _StaleConnection | None = None
        for attempt in range(attempts):
            try:
                return self._perform_request_once(method, path, body, headers)
            except _StaleConnection as exc:
                last_stale = exc
                if attempt + 1 >= attempts:
                    break
                continue
        original = last_stale.original if last_stale is not None else None
        raise SnapshotClientError(
            f"snapshot request failed: {type(original).__name__}: {original}",
            category="snapshot_unavailable") from original

    def _raise_for_status(self, status: int, parsed: Any) -> None:
        if parsed is None:
            raise SnapshotClientError(
                f"snapshot returned empty response (HTTP {status})",
                category="snapshot_invalid_response")
        if status == 401:
            raise SnapshotClientError(
                str(parsed.get("error") or "snapshot authentication failed"),
                category="snapshot_auth_error")
        if status == 409:
            raise SnapshotClientError(
                str(parsed.get("error") or parsed.get("error_category")
                    or "ownership conflict"),
                category=str(parsed.get("error_category") or
                             "ownership_conflict"))
        if status != 200:
            category = str(parsed.get("error_category") or "")
            if not category:
                category = ("snapshot_invalid_request" if 400 <= status < 500
                            else "snapshot_unavailable")
            raise SnapshotClientError(
                str(parsed.get("error") or parsed.get("message") or
                    f"snapshot HTTP {status}"),
                category=category)

    def _request(self, method: str, path: str,
                 payload: dict[str, Any] | None = None) -> dict[str, Any]:
        status, _headers, parsed = self._request_response(
            method, path, payload)
        if status == 304:
            raise SnapshotClientError(
                "unexpected 304 response", category="snapshot_invalid_response")
        self._raise_for_status(status, parsed)
        return parsed

    def _validate_compatibility(self, payload: dict[str, Any]) -> None:
        check = check_component_identity(
            "local_acquisition", payload,
            expected_contract=SNAPSHOT_CONTRACT)
        self.compatibility_warnings = list(check.get("warnings") or [])
        if not check.get("ok"):
            raise SnapshotClientError(
                "; ".join(check.get("errors") or [
                    "unsupported local acquisition service compatibility"]),
                category="incompatible_version")

    def fetch_snapshot(self) -> dict[str, Any]:
        with self._etag_lock:
            etag = self._snapshot_etag
            cached = self._cached_snapshot
        extra_headers = None
        if etag and isinstance(cached, dict):
            extra_headers = {"If-None-Match": etag}
        status, headers, parsed = self._request_response(
            "GET", "/v1/snapshot", extra_headers=extra_headers)
        if status == 304:
            if not isinstance(cached, dict):
                raise SnapshotClientError(
                    "snapshot returned 304 without cached payload",
                    category="snapshot_invalid_response")
            return copy.deepcopy(cached)
        self._raise_for_status(status, parsed)
        sequence = parsed.get("sequence")
        if not isinstance(parsed.get("blocks"), dict) or \
                isinstance(sequence, bool) or not isinstance(sequence, int):
            raise SnapshotClientError("snapshot missing blocks/sequence",
                                      category="snapshot_invalid_response")
        if parsed.get("device_id") != self.expected_device_id:
            raise SnapshotClientError(
                "snapshot device identity mismatch",
                category="snapshot_identity_mismatch")
        if parsed.get("read_only") is not True or \
                parsed.get("physical_write_capability") is not False:
            raise SnapshotClientError(
                "snapshot does not declare read-only/no-write capability",
                category="snapshot_invalid_response")
        self._validate_compatibility(parsed)
        new_etag = headers.get("etag")
        with self._etag_lock:
            if new_etag:
                self._snapshot_etag = new_etag
                self._cached_snapshot = copy.deepcopy(parsed)
            else:
                self._snapshot_etag = None
                self._cached_snapshot = None
        return parsed

    def status(self) -> dict[str, Any]:
        parsed = self._request("GET", "/v1/status")
        if "device_id" in parsed and parsed.get("device_id") != self.expected_device_id:
            raise SnapshotClientError(
                "snapshot device identity mismatch",
                category="snapshot_identity_mismatch")
        self._validate_compatibility(parsed)
        return parsed

    def ownership(self) -> dict[str, Any]:
        return self._request("GET", "/v1/ownership")

    def acquire_ownership(self, mode: str, owner_id: str, *,
                          ttl_s: float = 120.0,
                          reason: str | None = None,
                          wait_timeout_s: float = 3.0) -> dict[str, Any]:
        payload = {
            "mode": mode, "owner_id": owner_id, "ttl_s": float(ttl_s),
            "wait_timeout_s": float(wait_timeout_s),
        }
        if reason is not None:
            payload["reason"] = str(reason)
        parsed = self._request("POST", "/v1/ownership/acquire", payload)
        if parsed.get("request_status") != "success":
            raise SnapshotClientError(
                str(parsed.get("error") or "ownership acquire failed"),
                category=str(parsed.get("error_category") or
                             "ownership_handover_failed"))
        return parsed

    def release_ownership(self, owner_id: str, mode: str | None = None
                          ) -> dict[str, Any]:
        payload = {"owner_id": owner_id}
        if mode is not None:
            payload["mode"] = mode
        parsed = self._request("POST", "/v1/ownership/release", payload)
        if parsed.get("request_status") != "success":
            raise SnapshotClientError(
                str(parsed.get("error") or "ownership release failed"),
                category=str(parsed.get("error_category") or
                             "ownership_release_failed"))
        return parsed

    def fetch_history(self, *, start: str | None = None,
                      end: str | None = None,
                      channels: Iterable[str] | str | None = None,
                      limit: int = 1000, after: int | None = None,
                      include_raw: bool = False) -> dict[str, Any]:
        params: list[tuple[str, str]] = [("limit", str(int(limit)))]
        if start is not None:
            params.append(("start", str(start)))
        if end is not None:
            params.append(("end", str(end)))
        if channels is not None:
            if isinstance(channels, str):
                channels = [channels]
            for channel in channels:
                params.append(("channel", str(channel)))
        if after is not None:
            params.append(("after", str(int(after))))
        if include_raw:
            params.append(("include_raw", "1"))
        path = "/v1/history"
        if params:
            path += "?" + urlencode(params)
        parsed = self._request("GET", path)
        if parsed.get("contract") != HISTORY_CONTRACT:
            raise SnapshotClientError(
                "history response contract mismatch",
                category="snapshot_invalid_response")
        if "device_id" in parsed and parsed.get("device_id") != self.expected_device_id:
            raise SnapshotClientError(
                "history device identity mismatch",
                category="snapshot_identity_mismatch")
        if not isinstance(parsed.get("samples"), list):
            raise SnapshotClientError(
                "history response missing samples",
                category="snapshot_invalid_response")
        if parsed.get("read_only") is not True or \
                parsed.get("physical_write_capability") is not False:
            raise SnapshotClientError(
                "history response does not declare read-only/no-write capability",
                category="snapshot_invalid_response")
        return parsed

    def fetch_raw_history(self, *, start: str | None = None,
                          end: str | None = None,
                          blocks: Iterable[str] | str | None = None,
                          limit: int = 1000, after: int | None = None
                          ) -> dict[str, Any]:
        params: list[tuple[str, str]] = [("limit", str(int(limit)))]
        if start is not None:
            params.append(("start", str(start)))
        if end is not None:
            params.append(("end", str(end)))
        if blocks is not None:
            if isinstance(blocks, str):
                blocks = [blocks]
            for block in blocks:
                params.append(("block", str(block)))
        if after is not None:
            params.append(("after", str(int(after))))
        path = "/v1/history/blocks"
        if params:
            path += "?" + urlencode(params)
        parsed = self._request("GET", path)
        if parsed.get("contract") != RAW_HISTORY_CONTRACT:
            raise SnapshotClientError(
                "raw history response contract mismatch",
                category="snapshot_invalid_response")
        if "device_id" in parsed and parsed.get("device_id") != self.expected_device_id:
            raise SnapshotClientError(
                "raw history device identity mismatch",
                category="snapshot_identity_mismatch")
        if not isinstance(parsed.get("observations"), list):
            raise SnapshotClientError(
                "raw history response missing observations",
                category="snapshot_invalid_response")
        if parsed.get("read_only") is not True or \
                parsed.get("physical_write_capability") is not False:
            raise SnapshotClientError(
                "raw history response does not declare read-only/no-write capability",
                category="snapshot_invalid_response")
        return parsed

    def fetch_events(self, *, limit: int = 1000,
                     after_sequence: int | None = None,
                     before_sequence: int | None = None,
                     newest_first: bool = False) -> dict[str, Any]:
        """Read bounded retained remote operational events without device I/O."""
        params: list[tuple[str, str]] = [("limit", str(int(limit)))]
        if after_sequence is not None:
            params.append(("after_sequence", str(int(after_sequence))))
        if before_sequence is not None:
            params.append(("before_sequence", str(int(before_sequence))))
        if newest_first:
            params.append(("order", "desc"))
        parsed = self._request("GET", "/v1/events?" + urlencode(params))
        if parsed.get("contract") != SNAPSHOT_CONTRACT:
            raise SnapshotClientError(
                "events response contract mismatch",
                category="snapshot_invalid_response")
        if "device_id" in parsed and parsed.get("device_id") != self.expected_device_id:
            raise SnapshotClientError(
                "events device identity mismatch",
                category="snapshot_identity_mismatch")
        self._validate_compatibility(parsed)
        if not isinstance(parsed.get("events"), list):
            raise SnapshotClientError(
                "events response missing events",
                category="snapshot_invalid_response")
        if parsed.get("read_only") is not True:
            raise SnapshotClientError(
                "events response does not declare read-only",
                category="snapshot_invalid_response")
        return parsed

    def sessions(self) -> dict[str, Any]:
        return self._request("GET", "/v1/sessions")

    def start_session(self, *, channels: Iterable[str] | None = None,
                      duration_s: float | None = None,
                      quota_bytes: int | None = None,
                      label: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if channels is not None:
            payload["channels"] = list(channels)
        if duration_s is not None:
            payload["duration_s"] = float(duration_s)
        if quota_bytes is not None:
            payload["quota_bytes"] = int(quota_bytes)
        if label is not None:
            payload["label"] = str(label)
        parsed = self._request("POST", "/v1/sessions/start", payload)
        if parsed.get("request_status") != "success":
            raise SnapshotClientError(
                str(parsed.get("error") or "session start failed"),
                category=str(parsed.get("error_category") or "session_failed"))
        return parsed

    def stop_session(self, session_id: str | None = None) -> dict[str, Any]:
        payload = {"session_id": session_id} if session_id is not None else {}
        parsed = self._request("POST", "/v1/sessions/stop", payload)
        if parsed.get("request_status") != "success":
            raise SnapshotClientError(
                str(parsed.get("error") or "session stop failed"),
                category=str(parsed.get("error_category") or "session_failed"))
        return parsed

    def fetch_session_history(self, session_id: str, **kwargs: Any) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        for key in ("start", "end", "limit", "after", "include_raw"):
            value = kwargs.get(key)
            if value is not None:
                params.append((key, "1" if value is True else
                               "0" if value is False else str(value)))
        channels = kwargs.get("channels")
        if channels is not None:
            if isinstance(channels, str):
                channels = [channels]
            for channel in channels:
                params.append(("channel", str(channel)))
        path = f"/v1/sessions/{session_id}/history"
        if params:
            path += "?" + urlencode(params)
        parsed = self._request("GET", path)
        if parsed.get("contract") != HISTORY_CONTRACT:
            raise SnapshotClientError("session history contract mismatch",
                                      category="snapshot_invalid_response")
        return parsed

    def request_read(self, address: int, quantity: int, *,
                     timeout_s: float = 4.0,
                     request_id: str | None = None) -> dict[str, Any]:
        payload = {
            "request_id": request_id or str(uuid.uuid4()),
            "address": int(address),
            "quantity": int(quantity),
            "timeout_s": float(timeout_s),
        }
        parsed = self._request("POST", "/v1/read", payload)
        if parsed.get("request_status") not in ("success", "failure"):
            raise SnapshotClientError("invalid on-demand read response",
                                      category="snapshot_invalid_response")
        return parsed

    def close(self) -> None:
        with self._pool_lock:
            idle, self._idle_connections = self._idle_connections, []
            self._generation += 1
            self._open_connections = max(
                0, self._open_connections - len(idle))
            self._pool_lock.notify_all()
        for connection in idle:
            try:
                connection.close()
            except Exception:
                pass
