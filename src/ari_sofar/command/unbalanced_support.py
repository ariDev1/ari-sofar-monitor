"""Exact ARI-only FC16 Unbalanced Support physical command contract.

This module is deliberately narrower than the Phase 5 bench command gateway:
the only writable physical command is single-word FC16 on ``0x1038`` with
values ``{0, 1}`` for the exact ARI identity (``inverter_home``,
``V120005`` / protocol ``01.36``, gateway channel ``inverter_1``, slave 1).
A separate owner-only write token authorizes the gateway command endpoints;
the read token can never authorize a write.  A short-lived owner-only local
authorization file is required before the viewer apply/restore path may call
the gateway.  No automatic retry is performed, and every write is followed by
an immediate exact-register readback.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import threading
import time
from typing import Any, Mapping
import uuid

from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.registers import parse_mask_evidence
from ari_sofar.ems.models import finite_number, iso_now, parse_timestamp
from ari_sofar.gateway.protocol import (
    PROTOCOL_VERSION, READBACK_ENDPOINT, WRITE_ENDPOINT,
)
from ari_sofar.gateway.security import TokenFileError, load_owner_only_token
from ari_sofar.transport.channel import is_loopback_host

PHYSICAL_DEVICE_ID = "inverter_home"
PHYSICAL_FIRMWARE = "V120005"
PHYSICAL_PROTOCOL_VERSION = "01.36"
PHYSICAL_CHANNEL = "inverter_1"
PHYSICAL_SLAVE_ID = 1
COMMAND_REGISTER_ADDRESS = 0x1038
COMMAND_REGISTER_WIDTH = 1
COMMAND_FUNCTION_CODE = 16
COMMAND_ALLOWED_VALUES = (0, 1)
OPERATING_MODE_REGISTER_ADDRESS = 0x1110
OPERATING_MODE_REGISTER_WIDTH = 1
OPERATING_MODE_ALLOWED_VALUES = (0, 3)
SUPPORTED_COMMAND_POLICIES = {
    COMMAND_REGISTER_ADDRESS: {
        "parameter": "unbalanced_support",
        "width": COMMAND_REGISTER_WIDTH,
        "allowed_values": COMMAND_ALLOWED_VALUES,
        "hex": "0x1038",
    },
    OPERATING_MODE_REGISTER_ADDRESS: {
        "parameter": "energy_storage_mode",
        "width": OPERATING_MODE_REGISTER_WIDTH,
        "allowed_values": OPERATING_MODE_ALLOWED_VALUES,
        "hex": "0x1110",
    },
}
COMMAND_EXECUTION_CLASSIFICATION = "physical_inverter_commissioning"
MAX_AUTHORIZATION_VALIDITY_S = 900.0
MAX_SESSION_COMMANDS = 8
MAX_SESSION_DURATION_S = 600
DEFAULT_AUTHORIZATION_FILE = "~/.config/ari-sofar-monitor/physical-command-authorization.json"
AUTHORIZATION_ENV = "ARI_SOFAR_PHYSICAL_AUTHORIZATION"


class PhysicalCommandError(ValueError):
    """Invalid physical authorization, preflight or command response."""


class PhysicalCommandTransportError(RuntimeError):
    def __init__(self, message: str, *, category: str,
                 envelope: Mapping[str, Any] | None = None,
                 status: int | None = None,
                 physical_transmission: bool | None = False,
                 outcome_unknown: bool = False,
                 write_acknowledged: bool | None = False):
        super().__init__(message)
        self.category = category
        self.envelope = dict(envelope or {})
        self.status = status
        self.physical_transmission = physical_transmission
        self.outcome_unknown = outcome_unknown
        self.write_acknowledged = write_acknowledged


def command_policy_for(register_address: int, allowed_values):
    """Return the exact reviewed command policy or raise PhysicalCommandError."""
    policy = SUPPORTED_COMMAND_POLICIES.get(register_address)
    if policy is None:
        raise PhysicalCommandError(
            "Physical command register must be exact 0x1038 or 0x1110")
    values = tuple(sorted(allowed_values))
    if values != tuple(sorted(policy["allowed_values"])):
        raise PhysicalCommandError(
            f"Physical command values for 0x{register_address:04X} must be exact "
            f"{set(policy['allowed_values'])}")
    return policy


@dataclass(frozen=True)
class PhysicalCommandAuthorization:
    authorization_id: str
    operator: str
    experiment_id: str
    device_id: str
    firmware: str
    protocol_version: str
    gateway_channel: str
    gateway_address: str
    gateway_port: int
    expected_serial_path: str
    command_token_file: str
    issued_at: str
    expires_at: str
    max_commands: int
    max_session_duration_s: int
    operator_on_site: bool
    independent_shutdown_ready: bool
    explicit_write_authorization: bool
    allowed_register_address: int
    allowed_values: tuple[int, ...]
    function_code: int
    allow_fc06: bool = False
    revoked: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "operator": self.operator,
            "experiment_id": self.experiment_id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "gateway_channel": self.gateway_channel,
            "gateway_address": self.gateway_address,
            "gateway_port": self.gateway_port,
            "expected_serial_path": self.expected_serial_path,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "max_commands": self.max_commands,
            "max_session_duration_s": self.max_session_duration_s,
            "operator_on_site": self.operator_on_site,
            "independent_shutdown_ready": self.independent_shutdown_ready,
            "explicit_write_authorization": self.explicit_write_authorization,
            "allowed_register_address": self.allowed_register_address,
            "allowed_register_hex": f"0x{self.allowed_register_address:04X}",
            "parameter": command_policy_for(
                self.allowed_register_address, self.allowed_values)["parameter"],
            "allowed_values": list(self.allowed_values),
            "function_code": self.function_code,
            "allow_fc06": False,
            "revoked": bool(self.revoked),
            "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
        }


def validate_command_token_file(path: str | Path) -> None:
    """Validate the separate owner-only write credential without exposing it."""
    try:
        token = load_owner_only_token(path)
    except TokenFileError as exc:
        raise PhysicalCommandError(f"Physical command token file invalid: {exc}") from exc
    if not token:
        raise PhysicalCommandError("Physical command token must be non-empty")


def authorization_path(explicit_path=None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path).expanduser()
    env = os.environ.get(AUTHORIZATION_ENV)
    return Path(env if env else DEFAULT_AUTHORIZATION_FILE).expanduser()


def load_physical_command_authorization(
    path: str | Path | None, *, now: datetime | None = None,
) -> PhysicalCommandAuthorization | None:
    """Load and validate the short-lived owner-only authorization file.

    Missing file means no physical write authorization (the normal deployed
    state before separate explicit confirmation).  Invalid/expired/over-long
    authorization raises PhysicalCommandError so callers fail closed.
    """
    if path is None:
        return None
    path = Path(path).expanduser()
    if not path.exists():
        return None
    try:
        info = path.stat()
    except OSError as exc:
        raise PhysicalCommandError(f"Cannot inspect physical authorization: {exc}") from exc
    if info.st_mode & 0o077:
        raise PhysicalCommandError(
            "Physical authorization file permissions must be owner-only (chmod 600)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PhysicalCommandError(f"Invalid physical authorization JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise PhysicalCommandError("Physical authorization must be a JSON object")
    required = (
        "authorization_id", "operator", "experiment_id", "device_id",
        "firmware", "protocol_version", "gateway_channel", "gateway_address",
        "gateway_port", "expected_serial_path", "command_token_file",
        "issued_at", "expires_at", "max_commands", "max_session_duration_s",
        "operator_on_site", "independent_shutdown_ready",
        "explicit_write_authorization", "allowed_register_address",
        "allowed_values", "function_code")
    missing = [key for key in required if key not in data]
    if missing:
        raise PhysicalCommandError(
            "Physical authorization missing field(s): " + ", ".join(missing))
    allowed_fields = set(required) | {"allow_fc06", "revoked"}
    unknown = sorted(set(data) - allowed_fields)
    if unknown:
        raise PhysicalCommandError(
            "Physical authorization has unsupported field(s): " + ", ".join(unknown))
    for key in ("authorization_id", "operator", "experiment_id",
                "expected_serial_path", "command_token_file"):
        if not isinstance(data[key], str) or not data[key].strip() or len(data[key]) > 512:
            raise PhysicalCommandError(f"Physical authorization {key} must be bounded text")
    if data["device_id"] != PHYSICAL_DEVICE_ID:
        raise PhysicalCommandError("Physical authorization target must be inverter_home")
    if data["firmware"] != PHYSICAL_FIRMWARE or \
            data["protocol_version"] != PHYSICAL_PROTOCOL_VERSION:
        raise PhysicalCommandError(
            "Physical authorization requires exact V120005 / protocol 01.36")
    if data["gateway_channel"] != PHYSICAL_CHANNEL:
        raise PhysicalCommandError("Physical authorization gateway_channel must be inverter_1")
    if not isinstance(data["expected_serial_path"], str) or not data[
            "expected_serial_path"].startswith("/dev/serial/by-id/"):
        raise PhysicalCommandError(
            "Physical authorization requires exact /dev/serial/by-id/... serial path")
    address = data["gateway_address"]
    if not isinstance(address, str) or not address.strip() or not is_loopback_host(address):
        raise PhysicalCommandError(
            "Physical authorization gateway_address must be loopback for the SSH tunnel")
    port = data["gateway_port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise PhysicalCommandError("Physical authorization gateway_port must be 1..65535")
    register_address = data["allowed_register_address"]
    if register_address not in SUPPORTED_COMMAND_POLICIES:
        raise PhysicalCommandError(
            "Physical authorization register must be exact 0x1038 or 0x1110")
    if data["function_code"] != COMMAND_FUNCTION_CODE:
        raise PhysicalCommandError("Physical authorization function code must be FC16")
    values = data["allowed_values"]
    expected_values = list(SUPPORTED_COMMAND_POLICIES[register_address]["allowed_values"])
    if (not isinstance(values, list) or len(values) != 2 or
            any(isinstance(v, bool) or not isinstance(v, int) for v in values) or
            sorted(values) != sorted(expected_values)):
        raise PhysicalCommandError(
            f"Physical authorization values for 0x{register_address:04X} must be exact "
            f"{set(expected_values)}")
    for key in ("operator_on_site", "independent_shutdown_ready",
                "explicit_write_authorization"):
        if data[key] is not True:
            raise PhysicalCommandError(f"Physical authorization requires {key}=true")
    if data.get("allow_fc06", False) is not False:
        raise PhysicalCommandError("FC06 is not authorized for physical commissioning")
    issued = parse_timestamp(data["issued_at"])
    expires = parse_timestamp(data["expires_at"])
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if issued is None or expires is None or expires <= issued:
        raise PhysicalCommandError("Physical authorization timestamps are invalid")
    if (expires - issued).total_seconds() > MAX_AUTHORIZATION_VALIDITY_S:
        raise PhysicalCommandError(
            "Physical authorization validity exceeds short-lived maximum")
    if current < issued or current >= expires:
        raise PhysicalCommandError("Physical authorization is not currently valid")
    max_commands = data["max_commands"]
    if isinstance(max_commands, bool) or not isinstance(max_commands, int) or \
            not 1 <= max_commands <= MAX_SESSION_COMMANDS:
        raise PhysicalCommandError(
            f"Physical authorization max_commands must be 1..{MAX_SESSION_COMMANDS}")
    duration = data["max_session_duration_s"]
    if isinstance(duration, bool) or not isinstance(duration, int) or \
            not 1 <= duration <= MAX_SESSION_DURATION_S:
        raise PhysicalCommandError(
            f"Physical authorization max_session_duration_s must be 1.."
            f"{MAX_SESSION_DURATION_S}")
    if data.get("revoked") is True:
        raise PhysicalCommandError("Physical authorization is revoked")
    return PhysicalCommandAuthorization(
        authorization_id=data["authorization_id"], operator=data["operator"],
        experiment_id=data["experiment_id"], device_id=data["device_id"],
        firmware=data["firmware"], protocol_version=data["protocol_version"],
        gateway_channel=data["gateway_channel"], gateway_address=address.strip(),
        gateway_port=port, expected_serial_path=data["expected_serial_path"],
        command_token_file=str(Path(data["command_token_file"]).expanduser()),
        issued_at=data["issued_at"], expires_at=data["expires_at"],
        max_commands=max_commands, max_session_duration_s=duration,
        operator_on_site=True, independent_shutdown_ready=True,
        explicit_write_authorization=True,
        allowed_register_address=register_address,
        allowed_values=tuple(expected_values), function_code=COMMAND_FUNCTION_CODE)


def _response_flag(envelope: Mapping[str, Any], key: str):
    value = envelope.get(key)
    return value if isinstance(value, bool) else None


class PhysicalCommandClient:
    """Blocking HTTP client for the exact gateway command endpoints only."""

    def __init__(self, *, address: str, port: int, gateway_channel: str,
                 slave_id: int, device_id: str, firmware: str,
                 protocol_version: str, token_file: str,
                 register_address: int = COMMAND_REGISTER_ADDRESS,
                 allowed_values: tuple[int, ...] = COMMAND_ALLOWED_VALUES,
                 register_width: int = 1,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0):
        policy = command_policy_for(register_address, allowed_values)
        if register_width != policy["width"]:
            raise PhysicalCommandError(
                f"Physical command width for 0x{register_address:04X} must be exact 1")
        if not is_loopback_host(address) and not use_tls:
            raise PhysicalCommandError(
                "Plaintext physical command client is loopback/SSH-tunnel only")
        self.address = address
        self.port = int(port)
        self.gateway_channel = gateway_channel
        self.slave_id = slave_id
        self.device_id = device_id
        self.firmware = firmware
        self.protocol_version = protocol_version
        self.register_address = int(register_address)
        self.register_width = int(register_width)
        self.allowed_values = tuple(sorted(allowed_values))
        self.use_tls = bool(use_tls)
        self.ca_file = ca_file
        self.network_timeout_s = float(network_timeout_s)
        try:
            self._token = load_owner_only_token(token_file)
        except TokenFileError as exc:
            raise PhysicalCommandError(f"Physical command token invalid: {exc}") from exc
        self._ssl_context = None
        if use_tls:
            self._ssl_context = ssl.create_default_context(cafile=ca_file)
            self._ssl_context.check_hostname = True
            self._ssl_context.verify_mode = ssl.CERT_REQUIRED

    def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Connection": "close",
        }
        if self.use_tls:
            connection = http.client.HTTPSConnection(
                self.address, self.port, timeout=self.network_timeout_s,
                context=self._ssl_context)
        else:
            connection = http.client.HTTPConnection(
                self.address, self.port, timeout=self.network_timeout_s)
        sent = False
        try:
            connection.request("POST", path, body=body, headers=headers)
            sent = True
            response = connection.getresponse()
            raw = response.read(65536)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            raise PhysicalCommandTransportError(
                f"Physical command network timeout: {exc}",
                category="network_timeout",
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise PhysicalCommandTransportError(
                f"Physical command transport failure: {type(exc).__name__}: {exc}",
                category="transport_error",
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent)) from exc
        finally:
            try:
                connection.close()
            except Exception:
                pass
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PhysicalCommandTransportError(
                f"Gateway command returned invalid JSON (HTTP {status})",
                category="invalid_response", status=status,
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent)) from exc
        if not isinstance(envelope, dict):
            raise PhysicalCommandTransportError(
                "Gateway command response must be a JSON object",
                category="invalid_response", status=status,
                physical_transmission=None if sent else False,
                outcome_unknown=bool(sent))
        if envelope.get("request_status") != "success":
            category = str(envelope.get("error_category") or "command_failed")
            raise PhysicalCommandTransportError(
                str(envelope.get("error_message") or category),
                category=category, envelope=envelope, status=status,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=bool(envelope.get("outcome_unknown")),
                write_acknowledged=_response_flag(envelope, "write_acknowledged"))
        if envelope.get("protocol") != PROTOCOL_VERSION:
            raise PhysicalCommandTransportError(
                "Gateway command protocol mismatch", category="invalid_response",
                envelope=envelope, status=status,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=True)
        if envelope.get("request_id") != payload.get("request_id"):
            raise PhysicalCommandTransportError(
                "Gateway command request_id mismatch", category="invalid_response",
                envelope=envelope, status=status,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=True)
        for key in ("channel", "slave_id", "register_address"):
            if envelope.get(key) != payload.get(key):
                raise PhysicalCommandTransportError(
                    f"Gateway command response {key} mismatch",
                    category="invalid_response", envelope=envelope, status=status,
                    physical_transmission=_response_flag(envelope, "physical_transmission"),
                    outcome_unknown=True)
        return envelope

    def _base_payload(self, request_id: str) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "request_id": request_id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "channel": self.gateway_channel,
            "slave_id": self.slave_id,
            "register_address": self.register_address,
            "quantity": self.register_width,
        }

    def readback(self, *, request_id: str | None = None) -> dict[str, Any]:
        request_id = request_id or str(uuid.uuid4())
        payload = self._base_payload(request_id)
        envelope = self._post(READBACK_ENDPOINT, payload)
        if envelope.get("operation") != "readback":
            raise PhysicalCommandTransportError(
                "Gateway response is not a command readback",
                category="invalid_response", envelope=envelope,
                physical_transmission=False, outcome_unknown=True)
        words = envelope.get("raw_words")
        if not isinstance(words, list) or len(words) != self.register_width or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in words):
            raise PhysicalCommandTransportError(
                "Gateway command readback raw_words are invalid",
                category="invalid_response", envelope=envelope,
                physical_transmission=False, outcome_unknown=True)
        if envelope.get("physical_transmission") is True:
            raise PhysicalCommandTransportError(
                "Gateway readback unexpectedly claims physical write transmission",
                category="invalid_response", envelope=envelope,
                physical_transmission=True, outcome_unknown=True)
        return envelope

    def write(self, value: int, *, nonce: str | None = None,
              request_id: str | None = None) -> dict[str, Any]:
        if isinstance(value, bool) or value not in self.allowed_values:
            raise PhysicalCommandError(
                f"Physical command value for 0x{self.register_address:04X} must be "
                f"one of {self.allowed_values}")
        request_id = request_id or str(uuid.uuid4())
        nonce = nonce or str(uuid.uuid4())
        payload = {
            **self._base_payload(request_id),
            "nonce": nonce,
            "function_code": COMMAND_FUNCTION_CODE,
            "words": [value],
        }
        envelope = self._post(WRITE_ENDPOINT, payload)
        if (envelope.get("operation") != "write" or
                envelope.get("function_code") != COMMAND_FUNCTION_CODE or
                envelope.get("register_address") != self.register_address or
                envelope.get("quantity") != self.register_width or
                envelope.get("words") != [value] or
                envelope.get("write_acknowledged") is not True or
                envelope.get("physical_transmission") is not True or
                envelope.get("device_id") != self.device_id or
                envelope.get("firmware") != self.firmware or
                envelope.get("protocol_version") != self.protocol_version):
            raise PhysicalCommandTransportError(
                "Gateway write response failed exact command verification",
                category="invalid_response", envelope=envelope,
                physical_transmission=_response_flag(envelope, "physical_transmission"),
                outcome_unknown=True,
                write_acknowledged=_response_flag(envelope, "write_acknowledged"))
        readback = envelope.get("readback_raw_words")
        if (not isinstance(readback, list) or
                len(readback) != self.register_width or
                any(isinstance(w, bool) or not isinstance(w, int) or
                    not 0 <= w <= 0xFFFF for w in readback)):
            raise PhysicalCommandTransportError(
                "Gateway write response lacks valid readback words",
                category="invalid_response", envelope=envelope,
                physical_transmission=True, outcome_unknown=True,
                write_acknowledged=True)
        return envelope


def exact_changes_summary(original: Mapping[str, Any],
                          proposed: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    keys = set(original) | set(proposed)
    return {key: {"original": original.get(key), "proposed": proposed.get(key)}
            for key in sorted(keys) if original.get(key) != proposed.get(key)}


def evaluate_unbalanced_support_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Command-specific safety/evidence preflight for ``0x1038`` only.

    BMS charge/discharge permission and Passive/watchdog uncertainties are not
    required for this unrelated per-phase support toggle, but active fault or
    BMS protection evidence, stale electrical telemetry, missing mask support,
    unconfirmed Parallel Control=0 and any non-0x1038 change fail closed.
    """
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        if authorization.device_id != PHYSICAL_DEVICE_ID or \
                authorization.firmware != PHYSICAL_FIRMWARE or \
                authorization.protocol_version != PHYSICAL_PROTOCOL_VERSION:
            block("physical_authorization_identity_mismatch",
                  "Physical authorization identity does not match exact ARI")
        if authorization.gateway_channel != PHYSICAL_CHANNEL or \
                authorization.allowed_register_address != COMMAND_REGISTER_ADDRESS or \
                authorization.function_code != COMMAND_FUNCTION_CODE or \
                authorization.allowed_values != COMMAND_ALLOWED_VALUES:
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not match exact 0x1038 FC16 {0,1}")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if device_id != PHYSICAL_DEVICE_ID or firmware != PHYSICAL_FIRMWARE:
        block("physical_target_identity_mismatch",
              "Physical command is restricted to inverter_home / V120005 / 01.36")

    unexpected_changes = sorted(key for key in changes if key != "unbalanced_support")
    if unexpected_changes:
        block("only_unbalanced_support_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected_changes), changed_parameters=unexpected_changes)
    if "unbalanced_support" not in changes:
        block("no_unbalanced_support_change",
              "No proposed Unbalanced Support change is present")
    for label, value in (("original", original_value), ("proposed", proposed_value)):
        if isinstance(value, bool) or value not in COMMAND_ALLOWED_VALUES:
            block("unbalanced_support_value_not_allowed",
                  f"{label} value {value!r} is outside exact {{0, 1}}")

    # Persisted capability/configuration evidence.
    capability = evidence.get("capability_evidence") or {}
    config = evidence.get("configuration_readback") or {}
    mask_words = parse_mask_evidence(capability.get("config_basic_mask"))
    if not isinstance(mask_words, (list, tuple)) or len(mask_words) != 4:
        block("config_basic_mask_missing",
              "config_basic_mask capability evidence is missing")
    else:
        self_bits = sum(word << (16 * (3 - i))
                        for i, word in enumerate(mask_words)) & 0xF
        if self_bits != 0xF:
            block("config_basic_mask_self_bits_invalid",
                  "config_basic_mask self bits are clear; capability unknown")
        else:
            mask_value = sum(word << (16 * (3 - i))
                             for i, word in enumerate(mask_words))
            if not ((mask_value >> (COMMAND_REGISTER_ADDRESS - 0x1000)) & 1):
                block("config_basic_mask_unsupported",
                      "config_basic_mask does not declare 0x1038 supported")
    parallel = config.get("parallel_control")
    parallel_value = parallel.get("value") if isinstance(parallel, Mapping) else None
    if parallel_value != 0:
        block("parallel_control_prerequisite_not_confirmed",
              "Parallel Control 0x1035=0 prerequisite is not confirmed by persisted readback",
              observed=parallel_value)
    persisted_unbalanced = config.get("unbalanced_support")
    persisted_value = (persisted_unbalanced.get("value")
                       if isinstance(persisted_unbalanced, Mapping) else None)
    if persisted_value != original_value:
        block("persisted_unbalanced_support_mismatch",
              "Session snapshot original value does not match persisted 0x1038 readback",
              persisted=persisted_value, snapshot_original=original_value)

    # Fresh electrical telemetry and protections from the read-only frame.
    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = (
        "pcc_active_power_total_w", "pcc_l1_active_power_w",
        "pcc_l2_active_power_w", "pcc_l3_active_power_w",
        "inverter_active_power_total_w", "l1_active_power_w",
        "l2_active_power_w", "l3_active_power_w",
        "battery_power_w", "battery_voltage_v", "battery_current_a",
        "battery_soc_pct", "battery_temperature_c", "pv_power_w",
        "dc_bus_voltage_v", "inverter_operating_state",
        "fault_indicators", "bms_alarm_raw")
    # LOAD total is required whenever the new LOAD capability mask declares it
    # supported; unsupported remains explicitly unavailable and is recorded.
    load_measurement = frame.measurements.get("load_active_power_total_w")
    if load_measurement is None or load_measurement.quality != "unsupported":
        required = required + ("load_active_power_total_w",)
    else:
        warn("load_capability_unsupported",
             "Signed AC LOAD total is declared unsupported by the 0x0500 mask; unavailable")
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode = frame.measurements.get("energy_management_mode")
    mode_value = mode.value if mode and mode.usable else None
    if mode_value not in (0, 3):
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is outside documented self-use/Passive scope")

    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established",
                  read_word_count=read_words,
                  supported_fault_words=supported_words)
        elif not isinstance(supported_words, int):
            warnings.append({
                "code": "fault_map_applicability_unverified",
                "detail": ("Supported fault words read zero, but V1.22 fault map "
                           "applicability to V120005/01.36 remains unverified"),
            })
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set; meanings remain unresolved and are "
                 "preserved. Bit 28 is not an established unconditional charging "
                 "prohibition; this command does not alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "note": ("Command-specific preflight for exact 0x1038/1 FC16 {0,1}. "
                 "Passive scheduling/watchdog uncertainties, Emonio validation and "
                 "unknown BMS charge-permission registers are not required for this "
                 "unrelated command, but active fault/protection evidence, stale "
                 "electrical measurements, missing mask support and Parallel "
                 "Control!=0 abort."),
    }


def _mask_supports_address(words, mask_address: int, target_address: int,
                           width: int = 1) -> bool:
    if not isinstance(words, (list, tuple)) or len(words) != 4:
        return False
    if any(isinstance(w, bool) or not isinstance(w, int) or not 0 <= w <= 0xFFFF
           for w in words):
        return False
    value = sum(word << (16 * (3 - i)) for i, word in enumerate(words))
    if (value & 0xF) != 0xF:
        return False
    for address in range(target_address, target_address + width):
        offset = address - mask_address
        if not 0 <= offset < 64 or not ((value >> offset) & 1):
            return False
    return True


def _record_int(record):
    if not isinstance(record, Mapping):
        return None
    value = record.get("value")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def evaluate_operating_mode_preflight(
    *, frame, evidence: Mapping[str, Any], device_id: str, firmware: str,
    authorization: PhysicalCommandAuthorization | None,
    original_value: Any, proposed_value: Any, changes: Mapping[str, Any],
    action: str = "apply", now: datetime | None = None,
) -> dict[str, Any]:
    """Command-specific safety/evidence preflight for exact ``0x1110/1`` FC16 {0,3}.

    Resolves the operating-mode transition requirements without requiring the
    unrelated 0x1038 installer configuration.  Entering Passive Mode with the
    currently stored Passive scheduling parameters is treated as an active
    electrical state: zero Gdes/Blo/Bup/feed-in/import values are captured,
    bounded, reported and explicitly evaluated rather than assumed neutral.
    Timeout=0 (disabled), fallback action, manual restoration and BMS/fault
    conditions are reported with the command.
    """
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    def block(code: str, detail: str, **extra):
        blockers.append({"code": code, "detail": detail, **extra})

    def warn(code: str, detail: str, **extra):
        warnings.append({"code": code, "detail": detail, **extra})

    if authorization is None:
        block("physical_authorization_missing",
              "No short-lived owner-only physical write authorization file exists")
    else:
        if authorization.device_id != PHYSICAL_DEVICE_ID or \
                authorization.firmware != PHYSICAL_FIRMWARE or \
                authorization.protocol_version != PHYSICAL_PROTOCOL_VERSION:
            block("physical_authorization_identity_mismatch",
                  "Physical authorization identity does not match exact ARI")
        if authorization.gateway_channel != PHYSICAL_CHANNEL or \
                authorization.allowed_register_address != OPERATING_MODE_REGISTER_ADDRESS or \
                authorization.function_code != COMMAND_FUNCTION_CODE or \
                tuple(sorted(authorization.allowed_values)) != \
                tuple(sorted(OPERATING_MODE_ALLOWED_VALUES)):
            block("physical_authorization_scope_mismatch",
                  "Physical authorization does not match exact 0x1110 FC16 {0,3}")
        if not authorization.operator_on_site or not \
                authorization.independent_shutdown_ready or not \
                authorization.explicit_write_authorization:
            block("physical_authorization_operator_confirmations_missing",
                  "operator_on_site, independent_shutdown_ready and "
                  "explicit_write_authorization must all be true")
        issued = parse_timestamp(authorization.issued_at)
        expires = parse_timestamp(authorization.expires_at)
        if issued is None or expires is None or not issued <= current < expires:
            block("physical_authorization_not_current",
                  "Physical authorization is expired or not yet valid")

    if device_id != PHYSICAL_DEVICE_ID or firmware != PHYSICAL_FIRMWARE:
        block("physical_target_identity_mismatch",
              "Physical command is restricted to inverter_home / V120005 / 01.36")

    unexpected_changes = sorted(key for key in changes if key != "energy_storage_mode")
    if unexpected_changes:
        block("only_operating_mode_change_permitted",
              "Physical execution refuses because other parameters also changed: " +
              ", ".join(unexpected_changes), changed_parameters=unexpected_changes)
    if "energy_storage_mode" not in changes:
        block("no_operating_mode_change",
              "No proposed energy storage operating-mode change is present")
    for label, value in (("original", original_value), ("proposed", proposed_value)):
        if isinstance(value, bool) or value not in OPERATING_MODE_ALLOWED_VALUES:
            block("operating_mode_value_not_allowed",
                  f"{label} value {value!r} is outside exact {{0, 3}}")
    if action == "apply" and original_value == proposed_value:
        block("operating_mode_no_transition",
              "Proposed mode equals captured original mode; no write is needed")

    # Capability evidence: remote1 mask gates 0x1110; remote3 mask gates the
    # stored Passive scheduling/timeout registers whose values apply on entry.
    capability = evidence.get("capability_evidence") or {}
    remote1 = parse_mask_evidence(capability.get("remote1_mask"))
    if not _mask_supports_address(remote1, 0x1100, 0x1110, 1):
        block("remote1_mask_missing_or_unsupported",
              "remote1_mask is missing/invalid or does not declare 0x1110 supported")
    remote3 = parse_mask_evidence(capability.get("remote3_mask"))
    if not _mask_supports_address(remote3, 0x1180, 0x1184, 1) or \
            not _mask_supports_address(remote3, 0x1180, 0x1185, 1) or \
            not _mask_supports_address(remote3, 0x1180, 0x1187, 6) or \
            not _mask_supports_address(remote3, 0x1180, 0x118D, 4):
        block("remote3_mask_missing_or_unsupported",
              "remote3_mask is missing/invalid or does not declare the stored "
              "Passive timeout/scheduling registers supported")

    config = evidence.get("configuration_readback") or {}
    persisted_mode_record = (config.get("energy_storage_mode") or
                             config.get("energy_management_mode"))
    persisted_mode = _record_int(persisted_mode_record)
    if persisted_mode != original_value:
        block("persisted_operating_mode_mismatch",
              "Session snapshot original mode does not match persisted 0x1110 readback",
              persisted=persisted_mode, snapshot_original=original_value)

    # Persisted stored Passive scheduling parameters: never assume zeros neutral.
    schedule_keys = {
        "timeout_s": "passive_timeout",
        "timeout_action": "passive_timeout_action",
        "gdes_w": "passive_manual_gdes",
        "blo_w": "passive_battery_min",
        "bup_w": "passive_battery_max",
        "allowed_feed_in_w": "passive_allowed_feed_in",
        "allowed_grid_import_w": "passive_allowed_grid_import",
    }
    schedule: dict[str, Any] = {}
    schedule_observed: dict[str, Any] = {}
    schedule_fresh = True
    for label, key in schedule_keys.items():
        record = config.get(key)
        value = _record_int(record)
        if value is None:
            block("passive_schedule_readback_missing",
                  f"Stored Passive parameter {key} readback is missing or non-integer",
                  parameter=key)
            schedule_fresh = False
            continue
        observed_at = record.get("observed_at") if isinstance(record, Mapping) else None
        observed_ts = parse_timestamp(observed_at)
        age = ((current - observed_ts).total_seconds()
               if observed_ts is not None else None)
        if age is None or age > 60.0 or age < -1.0:
            block("passive_schedule_readback_stale",
                  f"Stored Passive parameter {key} readback is not fresh for control",
                  parameter=key, observed_at=observed_at, age_s=age)
            schedule_fresh = False
        schedule[label] = value
        schedule_observed[label] = {"observed_at": observed_at,
                                     "age_s": None if age is None else round(age, 3)}
    if "timeout_s" in schedule and not 0 <= schedule["timeout_s"] <= 65535:
        block("passive_timeout_out_of_range", "Stored Passive timeout is out of range")
    if "timeout_action" in schedule and schedule["timeout_action"] not in (0, 1):
        block("passive_timeout_action_out_of_range",
              "Stored Passive timeout action is not 0 or 1")
    if "blo_w" in schedule and "bup_w" in schedule and \
            schedule["blo_w"] > schedule["bup_w"]:
        block("passive_battery_bounds_invalid",
              "Stored Passive battery bounds have Blo > Bup")

    zero_schedule_values = (len(schedule) == len(schedule_keys) and
                            all(value == 0 for value in schedule.values()))
    schedule_neutral = False
    electrical_implications = []
    if proposed_value == 3:
        implications = [
            "Entering Passive Mode activates the currently stored scheduling parameters; "
            "they are active setpoints, not a neutral placeholder.",
            f"Stored Gdes={schedule.get('gdes_w')} W (positive import / negative export) "
            "targets zero net grid exchange when zero.",
            f"Stored Blo={schedule.get('blo_w')} W / Bup={schedule.get('bup_w')} W "
            "(positive charge / negative discharge) define the battery power window; "
            "Blo=Bup=0 is a zero-watt battery window, not 'no constraint'.",
            f"Stored Allowed feed-in={schedule.get('allowed_feed_in_w')} W / "
            f"Allowed grid import={schedule.get('allowed_grid_import_w')} W have "
            "conflicting 2021 vs V1.41/V1.43 sign/scope semantics; zero may constrain "
            "grid exchange rather than leave it unbounded.",
            f"Stored Passive timeout={schedule.get('timeout_s')} s "
            f"/ action={schedule.get('timeout_action')}: "
            + ("timeout=0 disables the watchdog, so no automatic standby or previous-mode "
               "fallback occurs on communication loss."
               if schedule.get("timeout_s") == 0 else
               "a nonzero timeout enables a watchdog whose reset frame and fallback "
               "behavior remain physically unverified."),
            "Restoration requires the exact inverse FC16 0x1110 -> captured original "
            "mode through the same authorization/gateway path; software restoration is "
            "not an independent electrical shutdown.",
            "BMS protection words must be zero and supported fault words must show no "
            "active/unknown bits; unresolved BMS alarm bits are preserved as warnings. "
            "Zero passive bounds are not validated BMS charge/discharge permission.",
            "Delta capacitors remain permanently connected; Passive behavior with them "
            "is not physically validated.",
        ]
        electrical_implications.extend(implications)
        warn("passive_mode_stored_schedule_not_assumed_neutral",
             "Passive Mode entry uses stored schedule " + str(schedule) +
             "; zero-valued parameters are active setpoints and are not treated as neutral",
             stored_schedule=dict(schedule), stored_schedule_observed=schedule_observed,
             electrically_neutral=False, zero_valued=zero_schedule_values,
             implications=implications)
        if zero_schedule_values:
            warn("passive_zero_schedule_not_electrically_neutral",
                 "All stored Passive scheduling parameters are zero; entering Passive "
                 "may command zero grid target, zero battery charge/discharge window and "
                 "ambiguous zero grid bounds, stopping autonomous battery charging/export "
                 "rather than preserving Self-use behavior.",
                 stored_schedule=dict(schedule))
        if schedule.get("timeout_s") == 0:
            warn("passive_timeout_disabled_no_automatic_fallback",
                 "Stored Passive timeout=0 disables the communication watchdog. With "
                 "no automatic fallback, restoration to Self-use must be performed "
                 "explicitly via FC16 0x1110=0 under the active authorization or by "
                 "independent electrical shutdown.",
                 timeout_s=0, timeout_action=schedule.get("timeout_action"))
        elif schedule.get("timeout_action") == 1:
            warn("passive_timeout_action_one_semantics_conflict",
                 "Stored timeout action=1 has conflicting documented semantics "
                 "(restore previous mode vs hold last state) and unverified watchdog physics")
        elif schedule.get("timeout_action") == 0:
            warn("passive_timeout_action_zero_standby_unverified",
                 "If the nonzero watchdog expires, action=0 is documented as force "
                 "standby but physical fallback behavior is unverified")

    # Fresh electrical telemetry and protections from the read-only frame.
    validation = getattr(frame, "validation", None)
    if validation is None or not validation.identity_valid or validation.errors:
        block("measurement_frame_not_valid",
              "Read-only measurement frame is missing or has validation errors")
    required = (
        "pcc_active_power_total_w", "pcc_l1_active_power_w",
        "pcc_l2_active_power_w", "pcc_l3_active_power_w",
        "inverter_active_power_total_w", "l1_active_power_w",
        "l2_active_power_w", "l3_active_power_w",
        "battery_power_w", "battery_voltage_v", "battery_current_a",
        "battery_soc_pct", "battery_temperature_c", "pv_power_w",
        "dc_bus_voltage_v", "inverter_operating_state",
        "fault_indicators", "bms_alarm_raw")
    load_measurement = frame.measurements.get("load_active_power_total_w")
    if load_measurement is None or load_measurement.quality != "unsupported":
        required = required + ("load_active_power_total_w",)
    else:
        warn("load_capability_unsupported",
             "Signed AC LOAD total is declared unsupported by the 0x0500 mask; unavailable")
    freshness = DEFAULT_FRESHNESS_POLICY.evaluate_frame(
        frame, reference_time=frame.reference_time)
    for name in required:
        measurement = frame.measurements.get(name)
        evaluation = freshness.get(name)
        if measurement is None or evaluation is None or \
                not evaluation.usable_for_control:
            block("required_measurement_not_control_fresh",
                  f"Required measurement {name} is missing/stale/unsupported for control",
                  measurement=name,
                  quality=(measurement.quality if measurement else "missing"),
                  classification=(evaluation.classification if evaluation else "unknown"))
    state = frame.measurements.get("inverter_operating_state")
    state_value = state.value if state and state.usable else None
    if state_value != 2:
        block("operating_state_not_grid_connected",
              f"Inverter operating state {state_value!r} is not documented on-grid code 2")
    mode = frame.measurements.get("energy_management_mode")
    mode_value = mode.value if mode and mode.usable else None
    if mode_value not in OPERATING_MODE_ALLOWED_VALUES:
        block("operating_mode_outside_command_scope",
              f"Energy storage mode {mode_value!r} is outside documented self-use/Passive scope")
    elif action == "apply" and mode_value != original_value:
        block("current_operating_mode_mismatch",
              f"Fresh frame mode {mode_value!r} does not match captured original "
              f"{original_value!r}", observed=mode_value, expected=original_value)
    mode_freshness = freshness.get("energy_management_mode")
    if mode_freshness is not None and not mode_freshness.usable_for_control:
        warn("persisted_operating_mode_not_control_fresh",
             "Persisted 0x1110 readback is older than the nominal control freshness "
             "window; the fresh gateway FC03 readback immediately before any write "
             "remains mandatory.",
             observed_at=mode.observed_at if mode else None,
             age_s=mode_freshness.age_s,
             classification=mode_freshness.classification)

    faults = frame.measurements.get("fault_indicators")
    fault_value = (faults.value if faults and
                   faults.quality in ("valid", "derived") else None)
    if not isinstance(fault_value, Mapping):
        block("fault_evidence_missing",
              "Persisted fault word evidence is missing or not control-fresh")
    else:
        active = fault_value.get("active") or []
        unknown_active = fault_value.get("unknown_active") or []
        if active or unknown_active:
            block("confirmed_or_unknown_fault_active",
                  "Active or unmapped fault bits are present; physical command aborted",
                  active=list(active)[:20], unknown_active=list(unknown_active)[:20])
        mask_evidence = fault_value.get("mask_evidence") or {}
        supported_words = (mask_evidence.get("supported_fault_words")
                           if isinstance(mask_evidence, Mapping) else None)
        read_words = fault_value.get("read_word_count")
        if not isinstance(read_words, int) or read_words < 24 or (
                isinstance(supported_words, int) and read_words < supported_words):
            block("fault_word_coverage_incomplete",
                  "Supported fault word coverage is incomplete; fault-free not established",
                  read_word_count=read_words,
                  supported_fault_words=supported_words)
        elif not isinstance(supported_words, int):
            warnings.append({
                "code": "fault_map_applicability_unverified",
                "detail": ("Supported fault words read zero, but V1.22 fault map "
                           "applicability to V120005/01.36 remains unverified"),
            })
    bms = frame.measurements.get("bms_alarm_raw")
    bms_value = (bms.value if bms and
                 bms.quality in ("valid", "derived") else None)
    if not isinstance(bms_value, Mapping):
        block("bms_protection_evidence_missing",
              "Persisted BMS protection/raw alarm evidence is missing or stale")
    else:
        protection_words = bms_value.get("protection_words") or {}
        protection_bits = bms_value.get("protection_bits") or []
        if not protection_words or not isinstance(protection_words, Mapping):
            block("bms_protection_words_missing",
                  "BMS protection words are missing; protection interlock fails closed")
        elif protection_bits:
            block("bms_protection_bits_active",
                  "BMS protection words contain set bits; physical command aborted",
                  bits=list(protection_bits)[:20])
        alarm_bits = bms_value.get("alarm_bits") or []
        if alarm_bits:
            warn("bms_alarm_bits_unresolved",
                 "BMS alarm raw bits are set; meanings remain unresolved and are "
                 "preserved. Bit 28 is not an established unconditional charging "
                 "prohibition; this command does not alter battery charge permission.",
                 alarm_bits=list(alarm_bits)[:20])
    return {
        "status": "READY_FOR_EXPLICIT_PHYSICAL_COMMAND" if not blockers else "BLOCKED",
        "ready": not blockers,
        "physical_execution_available": not blockers,
        "command_scope": "0x1110/1 FC16 values {0,3}",
        "blockers": blockers,
        "blocker_codes": [item["code"] for item in blockers],
        "warnings": warnings,
        "required_measurements": list(required),
        "checked_at": current.isoformat(),
        "stored_passive_schedule": schedule if schedule_fresh else None,
        "stored_passive_schedule_observed": schedule_observed,
        "schedule_electrically_neutral": schedule_neutral,
        "electrical_implications": electrical_implications,
        "timeout_fallback_restoration": {
            "timeout_s": schedule.get("timeout_s"),
            "timeout_action": schedule.get("timeout_action"),
            "timeout_disabled": schedule.get("timeout_s") == 0,
            "automatic_fallback_available": bool(schedule.get("timeout_s", 0) > 0),
            "restoration_action": "FC16 0x1110 -> captured original mode under same authorization",
            "restoration_is_independent_electrical_shutdown": False,
        },
        "note": ("Command-specific preflight for exact 0x1110/1 FC16 {0,3}. "
                 "Unrelated 0x1038 installer-configuration write acceptance, six/ten-word "
                 "Passive block write width and 0x118D/0x118F write semantics are not "
                 "required for this single mode write, but stored schedule readbacks, "
                 "timeout/fallback/restoration implications, active faults, BMS protection "
                 "and fresh electrical measurements are checked."),
    }


def build_physical_operating_mode_plan(device_id: str, firmware: str, *,
                                       value: int, original_value: int
                                       ) -> dict[str, Any]:
    """Return the exact reviewed plan for single-register FC16 0x1110 {0,3}."""
    if isinstance(value, bool) or value not in OPERATING_MODE_ALLOWED_VALUES:
        raise PhysicalCommandError("Operating mode value must be 0 or 3")
    if isinstance(original_value, bool) or \
            original_value not in OPERATING_MODE_ALLOWED_VALUES:
        raise PhysicalCommandError("Captured original operating mode must be 0 or 3")
    if device_id != PHYSICAL_DEVICE_ID or firmware != PHYSICAL_FIRMWARE:
        raise PhysicalCommandError("Plan identity is not exact ARI V120005")
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_operating_mode_transition",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": PHYSICAL_PROTOCOL_VERSION,
        "transport": "remote_rtu",
        "gateway_channel": PHYSICAL_CHANNEL,
        "slave_id": PHYSICAL_SLAVE_ID,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": OPERATING_MODE_REGISTER_ADDRESS,
        "register_width": OPERATING_MODE_REGISTER_WIDTH,
        "register_hex": "0x1110",
        "proposed_value": {"energy_storage_mode": value},
        "raw_encoded_words": [value],
        "encoding": "U16 0 self-use / 3 Passive (restricted policy {0,3})",
        "unit": "mode",
        "original_value": {"energy_storage_mode": original_value},
        "expected_readback": {"raw_words": [value],
                              "decoded": {"energy_storage_mode": value}},
        "expected_electrical_response": (
            "Mode 3 enters Passive Mode using the currently stored Gdes/Blo/Bup, "
            "allowed feed-in/import, timeout and fallback parameters. Zero stored "
            "values are active setpoints (zero grid target, zero battery window, "
            "ambiguous zero grid bounds) rather than an electrically neutral state; "
            "battery/PV/PCC/inverter AC/LOAD/DC-bus measurements are captured "
            "before/after. Restoring mode 0 returns to Self-use using the same "
            "stored schedule."),
        "required_authorization": {
            "scope": "single_experiment_physical_write",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or operator/shutdown confirmations false",
            "authorization scope is not exact 0x1110/1 FC16 {0,3}",
            "pre-write fresh 0x1110 readback mismatch or outside {0,3}",
            "remote1 mask missing/unsupported for 0x1110 or remote3 stored-schedule mask missing/unsupported",
            "stored Passive schedule/timeout readbacks missing/stale or Blo > Bup",
            "any active/unmapped fault bit or BMS protection bit",
            "stale/missing required electrical measurement or operating state != 2",
            "gateway busy/unavailable/timeout or any write outcome uncertain",
            "post-write readback mismatch or any non-0x1110 proposal change",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_energy_storage_mode_0x1110",
            "restore_value": original_value,
            "expected_readback": {"energy_storage_mode": original_value},
            "manual_restoration_required": True,
            "passive_timeout_disabled_has_no_automatic_fallback": True,
            "software_rollback_not_electrical_shutdown": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


def build_physical_command_plan(device_id: str, firmware: str, *, value: int,
                                original_value: int,
                                register_address: int = COMMAND_REGISTER_ADDRESS
                                ) -> dict[str, Any]:
    """Return the exact reviewed plan for a supported physical command."""
    if register_address == OPERATING_MODE_REGISTER_ADDRESS:
        return build_physical_operating_mode_plan(
            device_id, firmware, value=value, original_value=original_value)
    if register_address != COMMAND_REGISTER_ADDRESS:
        raise PhysicalCommandError(
            "Physical command register must be exact 0x1038 or 0x1110")
    if isinstance(value, bool) or value not in COMMAND_ALLOWED_VALUES:
        raise PhysicalCommandError("Unbalanced Support value must be 0 or 1")
    if device_id != PHYSICAL_DEVICE_ID or firmware != PHYSICAL_FIRMWARE:
        raise PhysicalCommandError("Plan identity is not exact ARI V120005")
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": "prepare_unbalanced_support_mode",
        "device_id": device_id,
        "firmware": firmware,
        "protocol_version": PHYSICAL_PROTOCOL_VERSION,
        "transport": "remote_rtu",
        "gateway_channel": PHYSICAL_CHANNEL,
        "slave_id": PHYSICAL_SLAVE_ID,
        "function_code": COMMAND_FUNCTION_CODE,
        "register_address": COMMAND_REGISTER_ADDRESS,
        "register_width": COMMAND_REGISTER_WIDTH,
        "register_hex": "0x1038",
        "proposed_value": {"unbalanced_support": value},
        "raw_encoded_words": [value],
        "encoding": "U16 0 disabled / 1 enabled",
        "unit": "mode",
        "original_value": {"unbalanced_support": original_value},
        "expected_readback": {"raw_words": [value],
                              "decoded": {"unbalanced_support": value}},
        "expected_electrical_response": (
            "Per-phase inverter AC current/output response may change under "
            "unbalanced AC load/PCC conditions; LOAD/PCC/inverter AC/battery/PV/"
            "DC-bus measurements are captured before/after. Exact response is "
            "not guaranteed by documentation."),
        "required_authorization": {
            "scope": "single_experiment_physical_write",
            "explicit_owner_write_authorization_required": True,
            "short_lived_owner_only_file": True,
            "gateway_command_token_separate_from_read_token": True,
            "operator_on_site": True,
            "independent_electrical_shutdown_ready": True,
        },
        "abort_conditions": [
            "owner authorization missing/invalid/expired or operator/shutdown confirmations false",
            "pre-write fresh 0x1038 readback != captured original",
            "flash/mask evidence missing or 0x1038 unsupported",
            "Parallel Control 0x1035 != 0",
            "any active/unmapped fault bit or BMS protection bit",
            "stale/missing required electrical measurement or operating state != 2",
            "gateway busy/unavailable/timeout or any write outcome uncertain",
            "post-write readback mismatch or any non-0x1038 proposal change",
        ],
        "timeout_policy": {
            "no_automatic_retry": True,
            "outcome_unknown_on_timeout": True,
            "on_timeout": "stop_and_require_explicit_operator_reconciliation",
        },
        "restoration_action": {
            "action": "write_captured_original_unbalanced_support_0x1038",
            "restore_value": original_value,
            "expected_readback": {"unbalanced_support": original_value},
            "software_rollback_not_electrical_shutdown": True,
        },
        "prepared_only": True,
        "executable": False,
        "physical_transmission": False,
        "execution_classification": COMMAND_EXECUTION_CLASSIFICATION,
    }


__all__ = [
    "PHYSICAL_DEVICE_ID", "PHYSICAL_FIRMWARE", "PHYSICAL_PROTOCOL_VERSION",
    "PHYSICAL_CHANNEL", "PHYSICAL_SLAVE_ID", "COMMAND_REGISTER_ADDRESS",
    "COMMAND_REGISTER_WIDTH", "COMMAND_FUNCTION_CODE", "COMMAND_ALLOWED_VALUES",
    "OPERATING_MODE_REGISTER_ADDRESS", "OPERATING_MODE_REGISTER_WIDTH",
    "OPERATING_MODE_ALLOWED_VALUES", "SUPPORTED_COMMAND_POLICIES",
    "COMMAND_EXECUTION_CLASSIFICATION", "AUTHORIZATION_ENV",
    "DEFAULT_AUTHORIZATION_FILE", "PhysicalCommandError",
    "PhysicalCommandTransportError", "PhysicalCommandAuthorization",
    "authorization_path", "validate_command_token_file",
    "load_physical_command_authorization", "command_policy_for",
    "PhysicalCommandClient", "exact_changes_summary",
    "evaluate_unbalanced_support_preflight",
    "evaluate_operating_mode_preflight",
    "build_physical_operating_mode_plan", "build_physical_command_plan",
]
