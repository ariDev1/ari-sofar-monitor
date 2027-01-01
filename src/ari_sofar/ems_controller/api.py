"""Loopback-only authenticated read-only status API for future Viewer use."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
from pathlib import Path
import threading
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from ..gateway.security import (
    TokenFileError, load_owner_only_token, token_matches,
)
from ..transport.channel import is_loopback_host
from . import CONTROLLER_CONTRACT, SERVICE_NAME, VERSION
from .config import ApiConfig


def load_api_token(token_file: str | Path) -> str:
    return load_owner_only_token(token_file)


class StatusApiError(ValueError):
    pass


class _StatusHandler(BaseHTTPRequestHandler):
    server_version = "ari-sofar-ems-controller"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 - silence access logs
        return

    def _json(self, status: int, payload: dict[str, Any],
              *, authenticate: bool = False) -> None:
        encoded = json.dumps(payload, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        if authenticate:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(encoded)

    def _bearer(self) -> str | None:
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return None
        provided = header[len(prefix):].strip()
        return provided or None

    def _authenticated(self) -> bool:
        provided = self._bearer()
        if not provided:
            return False
        expected = self.server.api_token  # type: ignore[attr-defined]
        return token_matches(provided, expected)

    def _authenticated_configuration(self) -> bool:
        provided = self._bearer()
        expected = getattr(self.server, "config_token", None)
        if not provided or not expected:
            return False
        return token_matches(provided, expected)

    def do_GET(self):  # noqa: N802 - stdlib handler API
        if not self._authenticated():
            self._json(401, {
                "contract": CONTROLLER_CONTRACT,
                "error": "authentication_required",
                "shadow_only": True,
            }, authenticate=True)
            return
        parsed = urlparse(self.path)
        path = parsed.path
        controller = self.server.controller  # type: ignore[attr-defined]
        if path == "/v1/health":
            self._json(200, {
                "contract": CONTROLLER_CONTRACT,
                "service": SERVICE_NAME,
                "service_version": VERSION,
                "status": "ok",
                "shadow_only": True,
                "physical_write_capability": False,
            })
            return
        if path == "/v1/status":
            self._json(200, controller.status())
            return
        if path == "/v1/events":
            query = parse_qs(parsed.query)
            raw_limit = (query.get("limit") or ["200"])[0]
            try:
                limit = int(raw_limit)
                after = (int(query["after_sequence"][0])
                         if "after_sequence" in query else None)
                before = (int(query["before_sequence"][0])
                          if "before_sequence" in query else None)
                newest_first = (query.get("order") or ["asc"])[0].lower() == "desc"
                result = controller.events(
                    limit=limit, after_sequence=after,
                    before_sequence=before, newest_first=newest_first)
                result["retained_cursor"] = {
                    "after_sequence": after,
                    "before_sequence": before,
                    "newest_first": newest_first,
                    "bounded_limit": min(max(1, limit), 1000),
                }
            except (TypeError, ValueError):
                self._json(400, {
                    "contract": CONTROLLER_CONTRACT,
                    "error": "invalid_event_query",
                })
                return
            self._json(200, result)
            return
        if path == "/v1/configuration":
            self._json(200, controller.configuration_payload())
            return
        if path in ("/v1/measurements/emonio", "/v1/measurement/emonio"):
            self._json(200, controller.emonio_measurement_payload())
            return
        if path == "/v1/execution":
            self._json(200, controller.published_execution_status())
            return
        if path == "/v1/control":
            self._json(200, controller.unified_control_payload())
            return
        if path == "/v1/profiles":
            self._json(200, controller.operating_profiles_payload())
            return
        self._json(404, {
            "contract": CONTROLLER_CONTRACT,
            "error": "not_found",
        })

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        allowed_actions = {
            "start": "start", "activate-reference": "activate-reference",
            "preview-profile": "preview-profile",
            "apply-profile": "apply-profile",
            "transfer-activate": "transfer-activate",
            "pause": "pause", "manual-control": "manual-control",
            "release-manual-ownership": "release-manual-ownership",
            "apply-feed-in-limit": "apply-feed-in-limit",
            "restore-feed-in-limit": "restore-feed-in-limit",
            "apply-power-factor": "apply-power-factor",
            "restore-power-factor": "restore-power-factor",
            "apply-peak-shaving-thresholds":
                "apply-peak-shaving-thresholds",
            "restore-peak-shaving-thresholds":
                "restore-peak-shaving-thresholds",
            "set-operating-mode": "set-operating-mode",
            "restore-operating-mode": "restore-operating-mode",
            "stop-restore": "stop-restore", "reconcile": "reconcile",
        }
        if parsed.path.startswith("/v1/actions/"):
            action = parsed.path[len("/v1/actions/"):]
            if not self._authenticated_configuration():
                self._json(401, {
                    "contract": "ems_controller_execution_v1",
                    "error": "configuration_authentication_required",
                    "separate_configuration_token_required": True,
                }, authenticate=True)
                return
            if action not in allowed_actions:
                self._json(404, {
                    "contract": "ems_controller_execution_v1",
                    "error": "unknown_action",
                })
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > 8192:
                self._json(400, {
                    "contract": "ems_controller_execution_v1",
                    "error": "bounded_json_required",
                })
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except (UnicodeDecodeError, ValueError):
                self._json(400, {
                    "contract": "ems_controller_execution_v1",
                    "error": "invalid_json",
                })
                return
            if not isinstance(payload, dict):
                self._json(400, {
                    "contract": "ems_controller_execution_v1",
                    "error": "invalid_request",
                })
                return
            controller = self.server.controller  # type: ignore[attr-defined]
            result = controller.execution_action(action, payload)
            status = 200 if result.get("request_status") == "success" else 409
            self._json(status, result)
            return
        self._method_not_allowed()

    def do_PUT(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in ("/v1/configuration", "/v1/configuration/transfer",
                           "/v1/profiles"):
            if not self._authenticated_configuration():
                self._json(401, {
                    "contract": "ems_controller_configuration_v1",
                    "error": "configuration_authentication_required",
                    "separate_configuration_token_required": True,
                }, authenticate=True)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > 8192:
                self._json(400, {
                    "contract": "ems_controller_configuration_v1",
                    "error": "bounded_configuration_json_required",
                })
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._json(400, {
                    "contract": "ems_controller_configuration_v1",
                    "error": "invalid_json",
                })
                return
            controller = self.server.controller  # type: ignore[attr-defined]
            try:
                if parsed.path == "/v1/profiles":
                    result = controller.save_operating_profile(payload)
                elif parsed.path == "/v1/configuration/transfer":
                    result = controller.transfer_verified_profile(payload)
                else:
                    result = controller.update_desired(payload)
            except ValueError as exc:
                self._json(400, {
                    "contract": "ems_controller_configuration_v1",
                    "error": "configuration_rejected",
                    "message": str(exc),
                    "physical_write_capability": False,
                })
                return
            self._json(200, result)
            return
        self._method_not_allowed()

    def do_PATCH(self):  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path.startswith("/v1/profiles/"):
            if not self._authenticated_configuration():
                self._json(401, {
                    "contract": "ems_controller_operating_profiles_v1",
                    "error": "configuration_authentication_required",
                    "separate_configuration_token_required": True,
                }, authenticate=True)
                return
            name = unquote(parsed.path[len("/v1/profiles/"):])
            controller = self.server.controller  # type: ignore[attr-defined]
            try:
                result = controller.delete_operating_profile(name)
            except ValueError as exc:
                self._json(400, {
                    "contract": "ems_controller_operating_profiles_v1",
                    "error": "profile_rejected",
                    "message": str(exc),
                    "physical_write_capability": False,
                })
                return
            self._json(200, result)
            return
        self._method_not_allowed()

    def _method_not_allowed(self):
        if not self._authenticated():
            self._json(401, {
                "contract": CONTROLLER_CONTRACT,
                "error": "authentication_required",
            }, authenticate=True)
            return
        self._json(405, {
            "contract": CONTROLLER_CONTRACT,
            "error": "shadow_read_only_api",
            "message": "No command or write endpoints exist in Phase 2 shadow mode",
        })


class StatusApi:
    """Small stdlib HTTP status server; GET only, bearer token, loopback only."""

    def __init__(self, config: ApiConfig, controller, *,
                 token: str | None = None,
                 configuration_token: str | None = None):
        if not is_loopback_host(config.bind_address):
            raise StatusApiError("status API bind address must be loopback")
        self.config = config
        self.controller = controller
        self._token = token if token is not None else load_api_token(
            config.token_file)
        if not isinstance(self._token, str) or not self._token.strip():
            raise StatusApiError("status API token must be non-empty")
        self._config_token = configuration_token
        if self._config_token is None and config.configuration_token_file:
            from ..gateway.security import load_owner_only_token
            self._config_token = load_owner_only_token(
                str(Path(config.configuration_token_file).expanduser()))
        if self._config_token is not None and (
                not isinstance(self._config_token, str) or
                not self._config_token.strip()):
            raise StatusApiError("configuration token must be non-empty")
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> "StatusApi":
        if self._server is not None:
            return self
        server = ThreadingHTTPServer(
            (self.config.bind_address, self.config.port), _StatusHandler)
        server.controller = self.controller  # type: ignore[attr-defined]
        server.api_token = self._token  # type: ignore[attr-defined]
        server.config_token = self._config_token  # type: ignore[attr-defined]
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.2},
            name="ems-controller-status-api", daemon=True)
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
