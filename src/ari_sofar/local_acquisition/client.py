"""Authenticated read-only client for the local acquisition snapshot API."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import socket
import ssl
import threading
import uuid
from typing import Any, Iterable
from urllib.parse import urlencode

from ..gateway.security import TokenFileError, load_owner_only_token
from ..transport.channel import is_loopback_host
from . import SNAPSHOT_CONTRACT
from .recorder import HISTORY_CONTRACT

MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class SnapshotClientError(RuntimeError):
    def __init__(self, message: str, *, category: str = "snapshot_unavailable"):
        super().__init__(message)
        self.category = category


def load_snapshot_token(token_file: str | Path) -> str:
    try:
        return load_owner_only_token(token_file)
    except TokenFileError as exc:
        raise SnapshotClientError(str(exc), category="snapshot_auth_error") from exc


class SnapshotClient:
    """Loopback/TLS HTTP client exposing only snapshot/status/read requests."""

    def __init__(self, address: str = "127.0.0.1", *, port: int = 18082,
                 token: str | None = None, token_file: str | Path | None = None,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0,
                 max_response_bytes: int = MAX_RESPONSE_BYTES):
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
        self.address = address
        self.port = port
        self.use_tls = bool(use_tls)
        self.ca_file = str(ca_file) if ca_file else None
        self.network_timeout_s = float(network_timeout_s)
        self.max_response_bytes = int(max_response_bytes)
        self._token = token
        self._connection = None
        self._lock = threading.RLock()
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

    def _close_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def _connection_or_create(self):
        if self._connection is not None:
            return self._connection
        try:
            if self.use_tls:
                connection = http.client.HTTPSConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s, context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.address, self.port, timeout=self.network_timeout_s)
            connection.connect()
            self._connection = connection
            return connection
        except (socket.timeout, TimeoutError) as exc:
            self._close_connection()
            raise SnapshotClientError(
                f"snapshot network timeout: {exc}",
                category="snapshot_unavailable") from exc
        except (OSError, http.client.HTTPException) as exc:
            self._close_connection()
            raise SnapshotClientError(
                f"snapshot unavailable: {type(exc).__name__}: {exc}",
                category="snapshot_unavailable") from exc

    def _request(self, method: str, path: str,
                 payload: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            body = None if payload is None else json.dumps(
                payload, separators=(",", ":")).encode("utf-8")
            headers = {
                "Accept": "application/json",
                "Authorization": f"Bearer {self._token}",
                "Connection": "keep-alive",
            }
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection = self._connection_or_create()
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                raw = response.read(self.max_response_bytes + 1)
                if response.will_close:
                    self._close_connection()
                status = response.status
            except (socket.timeout, TimeoutError) as exc:
                self._close_connection()
                raise SnapshotClientError(
                    f"snapshot request timeout: {exc}",
                    category="snapshot_unavailable") from exc
            except (OSError, http.client.HTTPException) as exc:
                self._close_connection()
                raise SnapshotClientError(
                    f"snapshot request failed: {type(exc).__name__}: {exc}",
                    category="snapshot_unavailable") from exc
            if len(raw) > self.max_response_bytes:
                self._close_connection()
                raise SnapshotClientError("snapshot response too large",
                                          category="snapshot_invalid_response")
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                self._close_connection()
                raise SnapshotClientError(
                    f"snapshot returned invalid JSON (HTTP {status})",
                    category="snapshot_invalid_response") from exc
            if not isinstance(parsed, dict):
                raise SnapshotClientError("snapshot response must be an object",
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
            return parsed

    def fetch_snapshot(self) -> dict[str, Any]:
        parsed = self._request("GET", "/v1/snapshot")
        if not isinstance(parsed.get("blocks"), dict) or \
                not isinstance(parsed.get("sequence"), int):
            raise SnapshotClientError("snapshot missing blocks/sequence",
                                      category="snapshot_invalid_response")
        if parsed.get("device_id") != "inverter_home":
            raise SnapshotClientError(
                "snapshot device identity mismatch",
                category="snapshot_identity_mismatch")
        if parsed.get("read_only") is not True or \
                parsed.get("physical_write_capability") is not False:
            raise SnapshotClientError(
                "snapshot does not declare read-only/no-write capability",
                category="snapshot_invalid_response")
        return parsed

    def status(self) -> dict[str, Any]:
        return self._request("GET", "/v1/status")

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
        with self._lock:
            self._close_connection()
