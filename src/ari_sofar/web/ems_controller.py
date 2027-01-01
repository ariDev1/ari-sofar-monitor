"""Viewer backend proxy for the external Omarchy shadow EMS controller.

Communication uses a dedicated authenticated loopback tunnel endpoint with
owner-only bearer tokens.  Status/events are read with the status token; the
persistent desired-reference endpoint uses a separate configuration token.
No inverter command, write or correction route exists here.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import http.client
import json
import math
import socket
import ssl
import threading
import time
from pathlib import Path
import tomllib
from typing import Any, Mapping
from urllib.parse import quote, unquote, urlencode, urlparse

from aiohttp import web

from ..compatibility import (EMONIO_MEASUREMENT_CONTRACT,
                             check_component_identity)
from ..ems_controller.desired import DesiredConfigError, validate_desired_payload
from ..devices import resolve_config_path
from ..gateway.security import load_owner_only_token
from ..transport.channel import is_loopback_host
from .keys import RUNTIME

MAX_RESPONSE_BYTES = 512 * 1024
MAX_REQUEST_BYTES = 4096


class EmsControllerProxyError(RuntimeError):
    def __init__(self, message: str, *, category: str = "controller_unavailable",
                 status: int | None = None):
        super().__init__(message)
        self.category = category
        self.status = status


@dataclass(frozen=True)
class EmsControllerViewConfig:
    enabled: bool = False
    address: str = "127.0.0.1"
    port: int = 18090
    status_token_file: str | None = None
    config_token_file: str | None = None
    use_tls: bool = False
    ca_file: str | None = None
    network_timeout_s: float = 4.0

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "address": self.address,
            "port": self.port,
            "use_tls": self.use_tls,
            "network_timeout_s": self.network_timeout_s,
            "status_token_configured": bool(self.status_token_file),
            "configuration_token_configured": bool(self.config_token_file),
            "separate_configuration_authentication": True,
            "physical_write_capability": False,
        }


@dataclass(frozen=True)
class EmsControllerViewConfigSet:
    default: EmsControllerViewConfig = field(
        default_factory=EmsControllerViewConfig)
    devices: Mapping[str, EmsControllerViewConfig] = field(
        default_factory=dict)


def _parse_ems_controller_view_config(
        raw: Mapping[str, Any], *, path: Path, label: str
) -> EmsControllerViewConfig:
    allowed = {
        "enabled", "address", "port", "status_token_file",
        "config_token_file", "use_tls", "ca_file", "network_timeout_s",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(f"{label} unsupported field(s): " +
                         ", ".join(unknown))
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError(f"{label}.enabled must be a boolean")
    address = raw.get("address", "127.0.0.1")
    if not isinstance(address, str) or not address.strip():
        raise ValueError(f"{label}.address must be a non-empty string")
    address = address.strip()
    port = raw.get("port", 18090)
    if isinstance(port, bool) or not isinstance(port, int) or \
            not 1 <= port <= 65535:
        raise ValueError(f"{label}.port must be 1..65535")
    use_tls = raw.get("use_tls", False)
    if not isinstance(use_tls, bool):
        raise ValueError(f"{label}.use_tls must be a boolean")
    if not use_tls and not is_loopback_host(address):
        raise ValueError(
            f"Plaintext {label} endpoint is loopback-only; use the "
            "dedicated SSH tunnel or TLS")
    ca_file = raw.get("ca_file")
    if ca_file is not None and (
            not isinstance(ca_file, str) or not ca_file.strip()):
        raise ValueError(f"{label}.ca_file must be a non-empty path")
    if use_tls and not ca_file:
        raise ValueError(f"{label}.ca_file is required with use_tls")
    timeout = raw.get("network_timeout_s", 4.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or \
            not math.isfinite(timeout) or timeout <= 0 or timeout > 60:
        raise ValueError(f"{label}.network_timeout_s must be 0..60")

    def optional_path(name: str) -> str | None:
        value = raw.get(name)
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label}.{name} must be a path")
        return str(resolve_config_path(path, value))

    status_token = optional_path("status_token_file")
    config_token = optional_path("config_token_file")
    if enabled and not status_token:
        raise ValueError(
            f"{label}.status_token_file is required when enabled")
    return EmsControllerViewConfig(
        enabled=enabled, address=address, port=port,
        status_token_file=status_token, config_token_file=config_token,
        use_tls=use_tls, ca_file=ca_file, network_timeout_s=float(timeout))


def load_ems_controller_view_config_set(
        config_path: str | Path | None) -> EmsControllerViewConfigSet:
    if config_path is None:
        return EmsControllerViewConfigSet()
    path = Path(config_path).expanduser()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return EmsControllerViewConfigSet()
    raw = data.get("ems_controller")
    if raw is None:
        return EmsControllerViewConfigSet()
    if not isinstance(raw, Mapping):
        raise ValueError("[ems_controller] must be a TOML table")
    devices_raw = raw.get("devices")
    if devices_raw is not None and not isinstance(devices_raw, Mapping):
        raise ValueError(
            "ems_controller.devices must be a TOML table keyed by device_id")
    base_raw = {key: value for key, value in raw.items() if key != "devices"}
    default = _parse_ems_controller_view_config(
        base_raw, path=path, label="ems_controller")
    devices: dict[str, EmsControllerViewConfig] = {}
    if isinstance(devices_raw, Mapping):
        for device_id, override_raw in devices_raw.items():
            if not isinstance(device_id, str) or not device_id.strip() or \
                    any(char in device_id for char in "/ \t\r\n"):
                raise ValueError(
                    "ems_controller.devices keys must be non-empty device IDs")
            if not isinstance(override_raw, Mapping):
                raise ValueError(
                    f"ems_controller.devices.{device_id} must be a TOML table")
            merged = dict(base_raw)
            merged.update(override_raw)
            devices[device_id] = _parse_ems_controller_view_config(
                merged, path=path,
                label=f"ems_controller.devices.{device_id}")
    return EmsControllerViewConfigSet(default=default, devices=devices)


def load_ems_controller_view_config(config_path: str | Path | None
                                    ) -> EmsControllerViewConfig:
    return load_ems_controller_view_config_set(config_path).default


def load_ems_controller_device_view_configs(
        config_path: str | Path | None
) -> dict[str, EmsControllerViewConfig]:
    return dict(load_ems_controller_view_config_set(config_path).devices)


class EmsControllerHttpClient:
    """Small authenticated loopback/TLS JSON client; no retries."""

    def __init__(self, config: EmsControllerViewConfig):
        self.config = config
        self._connection = None
        self._lock = threading.RLock()
        self._ssl_context = None
        if config.use_tls:
            try:
                self._ssl_context = ssl.create_default_context(
                    cafile=config.ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise EmsControllerProxyError(
                    f"Cannot load TLS configuration: {exc}",
                    category="configuration_error") from exc

    def _close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def _connect(self, *, timeout: float | None = None):
        effective_timeout = (
            self.config.network_timeout_s if timeout is None
            else max(float(self.config.network_timeout_s), float(timeout)))
        if self._connection is not None:
            self._connection.timeout = effective_timeout
            sock = getattr(self._connection, "sock", None)
            if sock is not None:
                try:
                    sock.settimeout(effective_timeout)
                except OSError:
                    self._close()
                else:
                    return self._connection
            if self._connection is not None:
                return self._connection
        try:
            if self.config.use_tls:
                connection = http.client.HTTPSConnection(
                    self.config.address, self.config.port,
                    timeout=effective_timeout,
                    context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.config.address, self.config.port,
                    timeout=effective_timeout)
            connection.connect()
            self._connection = connection
            return connection
        except (socket.timeout, TimeoutError) as exc:
            self._close()
            raise EmsControllerProxyError(
                f"EMS controller timeout: {exc}", category="timeout") from exc
        except (OSError, http.client.HTTPException) as exc:
            self._close()
            raise EmsControllerProxyError(
                f"EMS controller unavailable: {type(exc).__name__}: {exc}",
                category="controller_unavailable") from exc

    def request(self, method: str, path: str, *, token_file: str | None,
                payload: Mapping[str, Any] | None = None,
                timeout: float | None = None) -> dict[str, Any]:
        if not token_file:
            raise EmsControllerProxyError(
                "Required EMS controller token file is not configured",
                category="configuration_error")
        try:
            token = load_owner_only_token(token_file)
        except Exception as exc:
            raise EmsControllerProxyError(
                str(exc), category="configuration_error") from exc
        body = None if payload is None else json.dumps(
            payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Connection": "keep-alive",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        with self._lock:
            connection = self._connect(timeout=timeout)
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                status = response.status
                if response.will_close:
                    self._close()
            except (socket.timeout, TimeoutError) as exc:
                self._close()
                raise EmsControllerProxyError(
                    f"EMS controller request timeout: {exc}",
                    category="timeout") from exc
            except (OSError, http.client.HTTPException) as exc:
                self._close()
                raise EmsControllerProxyError(
                    f"EMS controller request failed: {type(exc).__name__}: {exc}",
                    category="controller_unavailable") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            self._close()
            raise EmsControllerProxyError(
                "EMS controller response exceeded bound",
                category="invalid_response")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self._close()
            raise EmsControllerProxyError(
                f"EMS controller returned invalid JSON (HTTP {status})",
                category="invalid_response") from exc
        if not isinstance(parsed, dict):
            raise EmsControllerProxyError(
                "EMS controller response must be a JSON object",
                category="invalid_response")
        if status == 401:
            raise EmsControllerProxyError(
                str(parsed.get("error") or "EMS controller authentication failed"),
                category="authentication_error", status=401)
        if status != 200:
            raise EmsControllerProxyError(
                str(parsed.get("message") or parsed.get("error")
                    or f"EMS controller HTTP {status}"),
                category="controller_rejected", status=status)
        expected_contract = None
        if path == "/v1/status" or path.startswith("/v1/events"):
            expected_contract = "ari_sofar_ems_controller_shadow_v1"
        elif path == "/v1/configuration":
            expected_contract = "ems_controller_configuration_v1"
        elif path in ("/v1/measurements/emonio", "/v1/measurement/emonio"):
            expected_contract = EMONIO_MEASUREMENT_CONTRACT
        elif path == "/v1/control":
            expected_contract = "ari_sofar_unified_control_v1"
        elif path == "/v1/profiles":
            expected_contract = "ems_controller_operating_profiles_v1"
        if parsed.get("service_version") is not None or \
                (expected_contract and parsed.get("contract") is not None):
            check = check_component_identity(
                "ems_controller", parsed,
                expected_contract=expected_contract)
            if not check.get("ok"):
                raise EmsControllerProxyError(
                    "; ".join(check.get("errors") or [
                        "unsupported EMS controller service compatibility"]),
                    category="incompatible_version")
        return parsed

    def close(self) -> None:
        with self._lock:
            self._close()


class EmsControllerProxy:
    """Viewer-side proxy preserving last-known state across short timeouts."""

    TRANSIENT_MAX_FAILURES = 2
    TRANSIENT_MAX_AGE_S = 20.0

    def __init__(self, config: EmsControllerViewConfig, *,
                 client: EmsControllerHttpClient | None = None,
                 clock=time.monotonic):
        self.config = config
        self.client = client or EmsControllerHttpClient(config)
        self._clock = clock
        self._lock = threading.RLock()
        self._last_success_status: dict[str, Any] | None = None
        self._last_success_events: list[dict[str, Any]] = []
        self._last_success_mono: float | None = None
        self._last_success_at: str | None = None
        self._consecutive_timeouts = 0

    @classmethod
    def from_config_path(cls, config_path: str | Path | None
                         ) -> "EmsControllerProxy":
        try:
            config = load_ems_controller_view_config(config_path)
        except (OSError, ValueError):
            config = EmsControllerViewConfig()
        return cls(config)

    @classmethod
    def proxies_from_config_path(cls, config_path: str | Path | None
                                 ) -> tuple["EmsControllerProxy",
                                            dict[str, "EmsControllerProxy"]]:
        try:
            configs = load_ems_controller_view_config_set(config_path)
        except (OSError, ValueError):
            configs = EmsControllerViewConfigSet()
        return (
            cls(configs.default),
            {device_id: cls(config)
             for device_id, config in configs.devices.items()},
        )

    def _offline_payload(self, exc: EmsControllerProxyError,
                         *, include_error: bool = True) -> dict[str, Any]:
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": bool(self.config.enabled),
            "enabled": bool(self.config.enabled),
            "online": False,
            "service_status": "offline" if self.config.enabled else "disabled",
            "error": (
                {"category": exc.category, "message": str(exc)}
                if include_error else None),
            "endpoint": self.config.public_dict(),
            "controller": None,
            "events": [],
            "events_meta": {"count": 0, "storage_bytes": None},
            "physical_write_capability": False,
        }

    def _require_enabled(self) -> None:
        if not self.config.enabled:
            raise EmsControllerProxyError(
                "EMS controller is not configured for this Viewer",
                category="not_configured")

    def configuration_authorization_status(self) -> tuple[bool, str | None]:
        """Check separate configuration-token authorization without a request."""
        if not self.config.enabled:
            return False, "ems_controller_not_configured"
        if not self.config.config_token_file:
            return False, "configuration_token_not_configured"
        try:
            load_owner_only_token(self.config.config_token_file)
        except Exception:
            return False, "configuration_token_unavailable"
        return True, None

    def _cached_timeout_payload(self, exc: EmsControllerProxyError,
                                events_limit: int) -> dict[str, Any]:
        now_mono = self._clock()
        with self._lock:
            self._consecutive_timeouts += 1
            age_s = max(0.0, now_mono - (self._last_success_mono or now_mono))
            persistent = bool(
                self._consecutive_timeouts > self.TRANSIENT_MAX_FAILURES or
                age_s > self.TRANSIENT_MAX_AGE_S)
            service_status = ("stale_timeout" if persistent else
                              "transient_timeout")
            events = list(self._last_success_events)[-max(0, int(events_limit)):]
            cached_status = copy.deepcopy(self._last_success_status)
            consecutive = self._consecutive_timeouts
            last_success_at = self._last_success_at
        return {
            "contract": "ems_controller_viewer_v1",
            "configured": True,
            "enabled": True,
            "online": False,
            "service_status": service_status,
            "transient_timeout": not persistent,
            "persistent_timeout": persistent,
            "stale": True,
            "last_success_at": last_success_at,
            "stale_age_s": round(age_s, 3),
            "consecutive_timeouts": consecutive,
            "error": {"category": exc.category, "message": str(exc)},
            "endpoint": self.config.public_dict(),
            "controller": cached_status,
            "events": events,
            "events_meta": {"count": len(events), "storage_bytes": None},
            "physical_write_capability": False,
            "note": (
                "Viewer status request timed out; showing the last known "
                "controller snapshot. A status-link timeout is not proof of an "
                "inverter or regulation fault."),
        }

    def status_payload(self, *, events_limit: int = 20) -> dict[str, Any]:
        try:
            self._require_enabled()
            status = self.client.request(
                "GET", "/v1/status", token_file=self.config.status_token_file)
            events = self.client.request(
                "GET", f"/v1/events?limit={int(events_limit)}",
                token_file=self.config.status_token_file)
            with self._lock:
                self._last_success_status = copy.deepcopy(status)
                self._last_success_events = list(events.get("events") or [])
                self._last_success_mono = self._clock()
                self._last_success_at = datetime.now(timezone.utc).isoformat()
                self._consecutive_timeouts = 0
                last_success_at = self._last_success_at
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "enabled": True,
                "online": True,
                "service_status": "online",
                "transient_timeout": False,
                "persistent_timeout": False,
                "stale": False,
                "last_success_at": last_success_at,
                "consecutive_timeouts": 0,
                "error": None,
                "endpoint": self.config.public_dict(),
                "controller": status,
                "events": events.get("events") or [],
                "events_meta": {
                    "count": events.get("count"),
                    "storage_bytes": events.get("storage_bytes"),
                },
                "physical_write_capability": False,
                "note": ("Read-only shadow controller proxy; configuration edits "
                         "change shadow reference values only"),
            }
        except EmsControllerProxyError as exc:
            if exc.category == "timeout" and \
                    self._last_success_status is not None:
                return self._cached_timeout_payload(exc, events_limit)
            return self._offline_payload(exc)

    def events_payload(self, *, limit: int = 50,
                       after_sequence: int | None = None,
                       before_sequence: int | None = None,
                       newest_first: bool = False) -> dict[str, Any]:
        for name, value in (("after_sequence", after_sequence),
                            ("before_sequence", before_sequence)):
            if value is not None and (
                    isinstance(value, bool) or not isinstance(value, int) or
                    value < 0):
                raise EmsControllerProxyError(
                    f"{name} must be a non-negative integer",
                    category="invalid_query", status=400)
        bounded_limit = max(1, min(int(limit), 1000))
        params: list[tuple[str, str]] = [("limit", str(bounded_limit))]
        if after_sequence is not None:
            params.append(("after_sequence", str(int(after_sequence))))
        if before_sequence is not None:
            params.append(("before_sequence", str(int(before_sequence))))
        if newest_first:
            params.append(("order", "desc"))
        try:
            self._require_enabled()
            result = self.client.request(
                "GET", "/v1/events?" + urlencode(params),
                token_file=self.config.status_token_file)
            events = result.get("events") or []
            cursor = result.get("retained_cursor")
            if not isinstance(cursor, Mapping):
                cursor = {
                    "after_sequence": after_sequence,
                    "before_sequence": before_sequence,
                    "newest_first": bool(newest_first),
                    "bounded_limit": bounded_limit,
                }
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "error": None,
                "events": events,
                "count": result.get("count"),
                "storage_bytes": result.get("storage_bytes"),
                "retained_cursor": dict(cursor),
            }
        except EmsControllerProxyError as exc:
            payload = self._offline_payload(exc)
            payload.update({"events": [], "count": 0,
                            "retained_cursor": {
                                "after_sequence": after_sequence,
                                "before_sequence": before_sequence,
                                "newest_first": bool(newest_first),
                                "bounded_limit": bounded_limit,
                            }})
            return payload

    def configuration_payload(self) -> dict[str, Any]:
        try:
            self._require_enabled()
            result = self.client.request(
                "GET", "/v1/configuration",
                token_file=self.config.status_token_file)
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "error": None,
                "configuration": result,
                "physical_write_capability": False,
            }
        except EmsControllerProxyError as exc:
            payload = self._offline_payload(exc)
            payload["configuration"] = None
            return payload

    def emonio_measurement_payload(self) -> dict[str, Any]:
        try:
            self._require_enabled()
            result = self.client.request(
                "GET", "/v1/measurements/emonio",
                token_file=self.config.status_token_file)
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "error": None,
                "measurement": result,
                "physical_write_capability": False,
                "read_only": True,
            }
        except EmsControllerProxyError as exc:
            payload = self._offline_payload(exc)
            payload["measurement"] = None
            payload["read_only"] = True
            if exc.status == 404:
                payload.update({
                    "configured": False,
                    "enabled": False,
                    "service_status": "not_supported",
                    "not_supported": True,
                    "error": {
                        "category": "not_supported",
                        "message": ("Controller does not expose the Emonio "
                                    "measurement API"),
                    },
                })
            return payload

    def update_configuration(self, payload: Mapping[str, Any]
                             ) -> dict[str, Any]:
        try:
            self._require_enabled()
            validated = validate_desired_payload(payload)
            result = self.client.request(
                "PUT", "/v1/configuration",
                token_file=self.config.config_token_file, payload=validated)
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "updated": True,
                "configuration": result,
                "readback": result.get("readback"),
                "shadow_reference_only": True,
                "physical_write_capability": False,
            }
        except DesiredConfigError as exc:
            raise EmsControllerProxyError(
                str(exc), category="configuration_rejected", status=400) from exc
        except EmsControllerProxyError:
            raise


    def control_payload(self) -> dict[str, Any]:
        try:
            self._require_enabled()
            result = self.client.request(
                "GET", "/v1/control",
                token_file=self.config.status_token_file)
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "error": None,
                "control": result,
                "physical_write_capability": bool(
                    (result.get("execution") or {}).get(
                        "physical_write_capability")),
            }
        except EmsControllerProxyError as exc:
            payload = self._offline_payload(exc)
            payload["control"] = None
            return payload

    def profiles_payload(self) -> dict[str, Any]:
        try:
            self._require_enabled()
            result = self.client.request(
                "GET", "/v1/profiles",
                token_file=self.config.status_token_file)
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "error": None,
                "profiles": result.get("profiles") or [],
                "saving_never_activates": True,
                "physical_write_capability": False,
                "physical_transmission": False,
            }
        except EmsControllerProxyError as exc:
            payload = self._offline_payload(exc)
            payload["profiles"] = []
            payload["saving_never_activates"] = True
            return payload

    def save_profile(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        try:
            self._require_enabled()
            if not isinstance(payload, Mapping):
                raise EmsControllerProxyError(
                    "profile payload must be an object",
                    category="configuration_rejected", status=400)
            result = self.client.request(
                "PUT", "/v1/profiles",
                token_file=self.config.config_token_file, payload=dict(payload))
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "saved": bool(result.get("saved")),
                "profile": result.get("profile"),
                "profiles": result.get("profiles") or [],
                "activation_performed": False,
                "physical_write_capability": False,
                "physical_transmission": False,
            }
        except EmsControllerProxyError as exc:
            if exc.category in ("controller_rejected",):
                raise EmsControllerProxyError(
                    str(exc), category="configuration_rejected",
                    status=400) from exc
            raise

    def delete_profile(self, name: str) -> dict[str, Any]:
        try:
            self._require_enabled()
            if not isinstance(name, str) or not name.strip():
                raise EmsControllerProxyError(
                    "profile name is required",
                    category="configuration_rejected", status=400)
            result = self.client.request(
                "DELETE", "/v1/profiles/" + quote(name, safe=""),
                token_file=self.config.config_token_file)
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "deleted": bool(result.get("deleted")),
                "profiles": result.get("profiles") or [],
                "activation_performed": False,
                "physical_write_capability": False,
                "physical_transmission": False,
            }
        except EmsControllerProxyError as exc:
            if exc.category in ("controller_rejected",):
                raise EmsControllerProxyError(
                    str(exc), category="configuration_rejected",
                    status=400) from exc
            raise

    def execution_action(self, action: str, payload: Mapping[str, Any] | None = None
                         ) -> dict[str, Any]:
        allowed = {"start", "activate-reference", "preview-profile",
                   "apply-profile", "transfer-activate",
                   "pause", "manual-control", "release-manual-ownership",
                   "apply-feed-in-limit",
                   "restore-feed-in-limit", "apply-power-factor",
                   "restore-power-factor",
                   "apply-peak-shaving-thresholds",
                   "restore-peak-shaving-thresholds",
                   "set-operating-mode", "restore-operating-mode",
                   "stop-restore", "reconcile"}
        if action not in allowed:
            raise EmsControllerProxyError(
                "Unsupported EMS action", category="invalid_action", status=400)
        try:
            self._require_enabled()
            body = dict(payload or {})
            action_timeout = max(float(self.config.network_timeout_s), 60.0)
            if isinstance(self.client, EmsControllerHttpClient):
                result = self.client.request(
                    "POST", f"/v1/actions/{action}",
                    token_file=self.config.config_token_file, payload=body,
                    timeout=action_timeout)
            else:
                result = self.client.request(
                    "POST", f"/v1/actions/{action}",
                    token_file=self.config.config_token_file, payload=body)
            return {
                **result,
                "viewer_proxy_contract": "ems_controller_viewer_v1",
                "action": action,
                "shadow_reference_only": True,
                "physical_write_capability": bool(
                    (result.get("execution") or {}).get(
                        "physical_write_capability")),
            }
        except EmsControllerProxyError:
            raise

    def transfer_verified_profile(self, payload: Mapping[str, Any]
                                  ) -> dict[str, Any]:
        try:
            self._require_enabled()
            if not isinstance(payload, Mapping):
                raise DesiredConfigError("transfer payload must be an object")
            device_id = payload.get("device_id")
            if not isinstance(device_id, str) or not device_id.strip():
                raise DesiredConfigError("transfer device_id is required")
            desired = validate_desired_payload(payload.get("desired"))
            evidence = payload.get("evidence")
            if not isinstance(evidence, Mapping):
                raise DesiredConfigError("verified evidence is required")
            source = payload.get("source")
            if source != "persisted_verified_fc03_readback":
                raise DesiredConfigError(
                    "transfer requires verified persisted FC03 readback")
            digest = payload.get("digest")
            if not isinstance(digest, str) or len(digest) < 32:
                raise DesiredConfigError("verified candidate digest is required")
            if payload.get("uncertain_physical_writes"):
                raise DesiredConfigError("uncertain physical writes block transfer")
            body = {
                "contract": str(payload.get("contract") or "ems_transfer_candidate_v1"),
                "device_id": payload.get("device_id"),
                "profile": str(payload.get("profile") or "fixed_passive"),
                "desired": desired,
                "evidence": dict(evidence),
                "digest": digest,
                "source": source,
                "active_manual_session": bool(
                    payload.get("active_manual_session")),
                "uncertain_physical_writes": False,
                "restoration_obligations_unchanged": True,
            }
            transfer_timeout = max(float(self.config.network_timeout_s), 30.0)
            if isinstance(self.client, EmsControllerHttpClient):
                result = self.client.request(
                    "PUT", "/v1/configuration/transfer",
                    token_file=self.config.config_token_file, payload=body,
                    timeout=transfer_timeout)
            else:
                result = self.client.request(
                    "PUT", "/v1/configuration/transfer",
                    token_file=self.config.config_token_file, payload=body)
            expected_device_id = body["device_id"]
            if result.get("device_id") != expected_device_id or \
                    (result.get("configuration") or {}).get("device_id") not in (
                        None, expected_device_id):
                raise EmsControllerProxyError(
                    "EMS Controller returned configuration for a different "
                    "inverter; no profile change was confirmed.",
                    category="controller_rejected", status=409)
            transfer_info = result.get("transfer") or {}
            return {
                "contract": "ems_controller_viewer_v1",
                "configured": True,
                "online": True,
                "transferred": bool(transfer_info.get("completed")),
                "changed": bool(transfer_info.get("changed")),
                "no_change": bool(transfer_info.get("no_change")),
                "configuration": result,
                "readback": result.get("readback"),
                "previous_profile": result.get("previous_profile"),
                "rollback_available": bool(result.get("rollback_available")),
                "transfer": transfer_info,
                "shadow_reference_only": True,
                "physical_write_capability": False,
                "physical_transmission": False,
                "restoration_obligations_unchanged": True,
            }
        except DesiredConfigError as exc:
            raise EmsControllerProxyError(
                str(exc), category="configuration_rejected", status=400) from exc
        except EmsControllerProxyError:
            raise


def ems_controller_proxy_for_device(
        runtime, device_id: str | None = None) -> EmsControllerProxy:
    proxies = getattr(runtime, "ems_controller_proxies", None)
    if device_id and isinstance(proxies, Mapping):
        override = proxies.get(device_id)
        if override is not None:
            return override
    value = getattr(runtime, "ems_controller_proxy", None)
    if value is None:
        value = EmsControllerProxy(EmsControllerViewConfig())
        try:
            runtime.ems_controller_proxy = value
        except Exception:
            pass
    return value


def _request_device_id(request) -> str | None:
    from urllib.parse import parse_qs, urlparse
    values = parse_qs(urlparse(request.path_qs).query).get("device_id")
    if not values:
        return None
    value = values[0].strip()
    if not value or len(value) > 128:
        raise web.HTTPBadRequest(
            text="device_id must be a non-empty string")
    return value


def register_ems_controller_routes(app: web.Application) -> None:
    def proxy(request, device_id: str | None = None) -> EmsControllerProxy:
        runtime = request.app[RUNTIME]
        selected = _request_device_id(request) if device_id is None else device_id
        return ems_controller_proxy_for_device(runtime, selected)

    async def status(request):
        from urllib.parse import parse_qs, urlparse
        query = parse_qs(urlparse(request.path_qs).query)
        try:
            limit = max(1, min(100, int((query.get("limit") or ["20"])[0])))
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text="limit must be an integer 1..100")
        device_id = _request_device_id(request)
        result = await asyncio.to_thread(
            proxy(request, device_id).status_payload, events_limit=limit)
        return web.json_response(result)

    async def events(request):
        from urllib.parse import parse_qs, urlparse
        query = parse_qs(urlparse(request.path_qs).query)
        try:
            limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
        except (TypeError, ValueError):
            raise web.HTTPBadRequest(text="limit must be an integer 1..200")

        def optional_sequence(name: str) -> int | None:
            if name not in query:
                return None
            try:
                value = int(query[name][0])
            except (TypeError, ValueError):
                raise web.HTTPBadRequest(
                    text=f"{name} must be a non-negative integer")
            if value < 0:
                raise web.HTTPBadRequest(
                    text=f"{name} must be a non-negative integer")
            return value

        after_sequence = optional_sequence("after_sequence")
        before_sequence = optional_sequence("before_sequence")
        order = (query.get("order") or ["asc"])[0].strip().lower()
        if order not in ("asc", "desc"):
            raise web.HTTPBadRequest(text="order must be asc or desc")
        device_id = _request_device_id(request)
        result = await asyncio.to_thread(
            proxy(request, device_id).events_payload, limit=limit,
            after_sequence=after_sequence,
            before_sequence=before_sequence,
            newest_first=order == "desc")
        return web.json_response(result)

    async def configuration_get(request):
        result = await asyncio.to_thread(
            proxy(request).configuration_payload)
        return web.json_response(result)

    async def configuration_put(request):
        body = await request.read()
        if len(body) > MAX_REQUEST_BYTES:
            raise web.HTTPRequestEntityTooLarge(
                max_size=MAX_REQUEST_BYTES, actual_size=len(body))
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise web.HTTPBadRequest(text="valid JSON object required") from exc
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="JSON object required")
        try:
            result = await asyncio.to_thread(
                proxy(request).update_configuration, payload)
        except EmsControllerProxyError as exc:
            status = 400 if exc.category == "configuration_rejected" else 503
            return web.json_response({
                "contract": "ems_controller_viewer_v1",
                "updated": False,
                "error": {"category": exc.category, "message": str(exc)},
                "physical_write_capability": False,
            }, status=status)
        return web.json_response(result)

    async def execution_action(request):
        action = request.match_info.get("action", "")
        body = await request.read()
        if len(body) > MAX_REQUEST_BYTES:
            raise web.HTTPRequestEntityTooLarge(
                max_size=MAX_REQUEST_BYTES, actual_size=len(body))
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, ValueError) as exc:
            raise web.HTTPBadRequest(text="valid JSON object required") from exc
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="JSON object required")
        runtime = request.app[RUNTIME]
        device_id = _request_device_id(request)
        if action == "release-manual-ownership":
            selected_device_id = device_id or "inverter_home"
            manager = getattr(runtime, "interactive_control", None)
            blockers = []
            if manager is not None and hasattr(
                    manager, "manual_release_blockers"):
                try:
                    blockers = await asyncio.to_thread(
                        manager.manual_release_blockers, selected_device_id)
                except ValueError:
                    blockers = ["unknown_device"]
            if blockers:
                messages = {
                    "manual_session_active":
                        "An active manual session must be restored and finished "
                        "before idle manual ownership can be released to Local.",
                    "manual_restoration_required":
                        "Manual session restoration or reconciliation is "
                        "outstanding; resolve it before releasing to Local.",
                    "unresolved_manual_write":
                        "An unresolved manual physical write requires "
                        "reconciliation before releasing to Local.",
                    "unknown_device": "Unknown device for manual ownership release.",
                }
                message = " ".join(
                    messages.get(item, str(item)) for item in blockers)
                return web.json_response({
                    "contract": "ems_controller_viewer_v1",
                    "action": action,
                    "error": {"category": "manual_release_blocked",
                              "message": message},
                    "blockers": blockers,
                    "physical_write_capability": False,
                    "physical_transmission": False,
                }, status=409)
        if action == "transfer-activate":
            try:
                from ari_sofar.control.ems_transfer import (
                    capture_candidate_from_runtime)
                devices = getattr(getattr(runtime, "settings", None),
                                  "devices", ()) or ()
                selected_device_id = device_id or "inverter_home"
                device = next((item for item in devices
                               if getattr(item, "id", None) ==
                               selected_device_id), None)
                if device is not None:
                    candidate = await asyncio.to_thread(
                        capture_candidate_from_runtime, runtime, device)
                    if candidate.get("ready") and candidate.get("values"):
                        payload.setdefault("desired", dict(candidate["values"]))
                    manager = getattr(runtime, "interactive_control", None)
                    if manager is not None and hasattr(
                            manager, "manual_restoration_snapshot"):
                        snapshot = await asyncio.to_thread(
                            manager.manual_restoration_snapshot, device.id)
                        if isinstance(snapshot, dict) and \
                                snapshot.get("original_snapshot"):
                            payload.setdefault(
                                "original_snapshot",
                                snapshot["original_snapshot"])
                            if snapshot.get("session_id"):
                                payload.setdefault(
                                    "manual_session_id",
                                    snapshot["session_id"])
            except Exception:
                # Enrichment is best effort; controller still validates the
                # payload and fails closed if restoration evidence is absent.
                pass
        try:
            result = await asyncio.to_thread(
                proxy(request, device_id).execution_action, action, payload)
        except EmsControllerProxyError as exc:
            status_code = 400 if exc.category in (
                "invalid_action", "configuration_rejected") else (
                409 if exc.status == 409 else 503)
            return web.json_response({
                "contract": "ems_controller_viewer_v1",
                "action": action,
                "error": {"category": exc.category, "message": str(exc)},
                "physical_write_capability": False,
            }, status=status_code)
        return web.json_response(result)

    async def emonio_measurement_get(request):
        result = await asyncio.to_thread(
            proxy(request).emonio_measurement_payload)
        return web.json_response(result)

    async def control_get(request):
        result = await asyncio.to_thread(
            proxy(request).control_payload)
        return web.json_response(result)

    async def profiles_get(request):
        result = await asyncio.to_thread(
            proxy(request).profiles_payload)
        return web.json_response(result)

    async def profiles_put(request):
        body = await request.read()
        if len(body) > MAX_REQUEST_BYTES:
            raise web.HTTPRequestEntityTooLarge(
                max_size=MAX_REQUEST_BYTES, actual_size=len(body))
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise web.HTTPBadRequest(text="valid JSON object required") from exc
        if not isinstance(payload, dict):
            raise web.HTTPBadRequest(text="JSON object required")
        try:
            result = await asyncio.to_thread(
                proxy(request).save_profile, payload)
        except EmsControllerProxyError as exc:
            status_code = 400 if exc.category == "configuration_rejected" else 503
            return web.json_response({
                "contract": "ems_controller_viewer_v1",
                "saved": False,
                "error": {"category": exc.category, "message": str(exc)},
                "physical_write_capability": False,
            }, status=status_code)
        return web.json_response(result)

    async def profiles_delete(request):
        name = unquote(request.match_info.get("profile_name", ""))
        try:
            result = await asyncio.to_thread(
                proxy(request).delete_profile, name)
        except EmsControllerProxyError as exc:
            status_code = 400 if exc.category == "configuration_rejected" else 503
            return web.json_response({
                "contract": "ems_controller_viewer_v1",
                "deleted": False,
                "error": {"category": exc.category, "message": str(exc)},
                "physical_write_capability": False,
            }, status=status_code)
        return web.json_response(result)

    app.router.add_get("/api/v1/ems-controller/status", status)
    app.router.add_get("/api/v1/ems-controller/measurements/emonio",
                       emonio_measurement_get)
    app.router.add_get("/api/v1/ems-controller/measurement/emonio",
                       emonio_measurement_get)
    app.router.add_get("/api/v1/ems-controller/control", control_get)
    app.router.add_get("/api/v1/ems-controller/profiles", profiles_get)
    app.router.add_put("/api/v1/ems-controller/profiles", profiles_put)
    app.router.add_delete(
        "/api/v1/ems-controller/profiles/{profile_name}", profiles_delete)
    app.router.add_get("/api/v1/ems-controller/events", events)
    app.router.add_get("/api/v1/ems-controller/configuration",
                       configuration_get)
    app.router.add_put("/api/v1/ems-controller/configuration",
                       configuration_put)
    app.router.add_post("/api/v1/ems-controller/actions/{action}",
                        execution_action)
