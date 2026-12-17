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
    if data["allowed_register_address"] != COMMAND_REGISTER_ADDRESS:
        raise PhysicalCommandError(
            "Physical authorization register must be exact 0x1038")
    if data["function_code"] != COMMAND_FUNCTION_CODE:
        raise PhysicalCommandError("Physical authorization function code must be FC16")
    values = data["allowed_values"]
    if (not isinstance(values, list) or len(values) != 2 or
            any(isinstance(v, bool) or not isinstance(v, int) for v in values) or
            sorted(values) != [0, 1]):
        raise PhysicalCommandError("Physical authorization values must be exact {0, 1}")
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
        allowed_register_address=COMMAND_REGISTER_ADDRESS,
        allowed_values=(0, 1), function_code=COMMAND_FUNCTION_CODE)


def _response_flag(envelope: Mapping[str, Any], key: str):
    value = envelope.get(key)
    return value if isinstance(value, bool) else None


class PhysicalCommandClient:
    """Blocking HTTP client for the exact gateway command endpoints only."""

    def __init__(self, *, address: str, port: int, gateway_channel: str,
                 slave_id: int, device_id: str, firmware: str,
                 protocol_version: str, token_file: str,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0):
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
            "register_address": COMMAND_REGISTER_ADDRESS,
            "quantity": COMMAND_REGISTER_WIDTH,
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
        if not isinstance(words, list) or len(words) != COMMAND_REGISTER_WIDTH or any(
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
        if isinstance(value, bool) or value not in COMMAND_ALLOWED_VALUES:
            raise PhysicalCommandError(
                "Physical Unbalanced Support command value must be 0 or 1")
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
                len(readback) != COMMAND_REGISTER_WIDTH or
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


def build_physical_command_plan(device_id: str, firmware: str, *, value: int,
                                original_value: int) -> dict[str, Any]:
    """Return the exact reviewed plan for the only physical command."""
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
    "COMMAND_EXECUTION_CLASSIFICATION", "AUTHORIZATION_ENV",
    "DEFAULT_AUTHORIZATION_FILE", "PhysicalCommandError",
    "PhysicalCommandTransportError", "PhysicalCommandAuthorization",
    "authorization_path", "validate_command_token_file",
    "load_physical_command_authorization",
    "PhysicalCommandClient", "exact_changes_summary",
    "evaluate_unbalanced_support_preflight", "build_physical_command_plan",
]
