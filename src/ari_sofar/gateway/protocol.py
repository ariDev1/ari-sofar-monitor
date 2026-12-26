"""Versioned JSON protocol contract for the dedicated ARI RS485 gateway."""
from __future__ import annotations

import hashlib

try:
    from .. import __version__ as _SERVICE_VERSION
except Exception:  # pragma: no cover
    _SERVICE_VERSION = "0.0.0+unknown"

PROTOCOL_VERSION = "ari-rtu-gateway/1"
READ_ENDPOINT = "/v1/read-holding-registers"
STATUS_ENDPOINT = "/v1/status"
READBACK_ENDPOINT = "/v1/command/readback"
WRITE_ENDPOINT = "/v1/command/write"
COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT = "/v1/command/ownership/acquire"
COMMAND_OWNERSHIP_RELEASE_ENDPOINT = "/v1/command/ownership/release"
COMMAND_OWNERSHIP_REVOKE_ENDPOINT = "/v1/command/ownership/revoke"
COMMAND_OWNERSHIP_STATUS_ENDPOINT = "/v1/command/ownership"

COMMAND_OWNERSHIP_MODES = (
    "manual_control", "autonomous_control", "commissioning_control",
    "pcu_telemetry_control")
COMMAND_OWNERSHIP_MIN_TTL_S = 0.05
COMMAND_OWNERSHIP_MAX_TTL_S = 3600.0
COMMAND_OWNERSHIP_DEFAULT_TTL_S = 120.0

MAX_REGISTER_ADDRESS = 0xFFFF
MAX_QUANTITY = 125
MAX_REQUEST_BYTES_DEFAULT = 4096
MAX_REQUEST_ID_LENGTH = 128
MAX_CHANNEL_ID_LENGTH = 128
MAX_RESPONSE_BYTES_DEFAULT = 65536

# Verified SOFAR profile default.  The client default network deadline is
# derived from the bounded gateway processing path:
#   3 * serial_timeout_s (bounded write + bounded flush + response deadline)
#   + effective gap (20 ms) + recovery window (100 ms) + processing margin (0.5 s)
#   = 3.62 s, rounded up to 4.0 s.
DERIVED_NETWORK_TIMEOUT_S = 4.0

class GatewayProtocolError(Exception):
    category = "protocol_error"

    def __init__(self, message: str, *, category: str | None = None,
                 request_id: str | None = None):
        super().__init__(message)
        self.category = category or type(self).category
        self.request_id = request_id


def derive_network_timeout_s(*, serial_timeout_s: float,
                             effective_gap_s: float,
                             recovery_window_s: float,
                             channel_wait_timeout_s: float = 0.0,
                             processing_margin_s: float = 0.5) -> float:
    """Worst-case bounded gateway processing plus a conservative margin."""
    return (3.0 * float(serial_timeout_s) + float(effective_gap_s) +
            float(recovery_window_s) + float(channel_wait_timeout_s) +
            float(processing_margin_s))


def validate_request(payload) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    protocol = payload.get("protocol")
    request_id = payload.get("request_id")
    if isinstance(request_id, str) and request_id:
        clean_request_id = request_id
    else:
        clean_request_id = None
    extra = sorted(set(payload) - {
        "protocol", "request_id", "channel", "slave_id",
        "register_address", "quantity"})
    if extra:
        raise GatewayProtocolError(
            "Unsupported request field(s): " + ", ".join(extra),
            category="invalid_request", request_id=clean_request_id)
    if protocol != PROTOCOL_VERSION:
        raise GatewayProtocolError(
            f"Unsupported protocol version {protocol!r}; expected {PROTOCOL_VERSION}",
            category="unsupported_protocol", request_id=clean_request_id)
    if (not isinstance(request_id, str) or not request_id.strip()
            or len(request_id) > MAX_REQUEST_ID_LENGTH
            or any(ord(char) < 32 or ord(char) > 126 for char in request_id)):
        raise GatewayProtocolError("request_id must be a bounded printable string",
                                   category="invalid_request", request_id=clean_request_id)
    channel = payload.get("channel")
    if (not isinstance(channel, str) or not channel.strip()
            or len(channel) > MAX_CHANNEL_ID_LENGTH):
        raise GatewayProtocolError("channel must be a bounded non-empty string",
                                   category="invalid_request", request_id=request_id)
    slave_id = payload.get("slave_id")
    if isinstance(slave_id, bool) or not isinstance(slave_id, int):
        raise GatewayProtocolError("slave_id must be an integer",
                                   category="invalid_request", request_id=request_id)
    if slave_id == 0:
        raise GatewayProtocolError("Broadcast slave address 0 is forbidden",
                                   category="slave_not_allowed", request_id=request_id)
    if not 1 <= slave_id <= 247:
        raise GatewayProtocolError("slave_id must be 1..247",
                                   category="slave_not_allowed", request_id=request_id)
    register_address = payload.get("register_address")
    if isinstance(register_address, bool) or not isinstance(register_address, int) \
            or not 0 <= register_address <= MAX_REGISTER_ADDRESS:
        raise GatewayProtocolError("register_address must be an integer 0..65535",
                                   category="invalid_request", request_id=request_id)
    quantity = payload.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int) \
            or not 1 <= quantity <= MAX_QUANTITY:
        raise GatewayProtocolError("quantity must be an integer 1..125",
                                   category="invalid_request", request_id=request_id)
    if register_address + quantity > MAX_REGISTER_ADDRESS + 1:
        raise GatewayProtocolError("register address plus quantity exceeds the register space",
                                   category="invalid_request", request_id=request_id)
    return {
        "protocol": PROTOCOL_VERSION,
        "request_id": request_id,
        "channel": channel,
        "slave_id": slave_id,
        "register_address": register_address,
        "quantity": quantity,
    }


def _validate_request_id(value):
    if (not isinstance(value, str) or not value.strip()
            or len(value) > MAX_REQUEST_ID_LENGTH
            or any(ord(char) < 32 or ord(char) > 126 for char in value)):
        raise GatewayProtocolError("request_id must be a bounded printable string",
                                   category="invalid_request")
    return value


def _validate_command_identity_base(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    protocol = payload.get("protocol")
    request_id = payload.get("request_id")
    if isinstance(request_id, str) and request_id:
        clean_request_id = request_id
    else:
        clean_request_id = None
    if protocol != PROTOCOL_VERSION:
        raise GatewayProtocolError(
            f"Unsupported protocol version {protocol!r}; expected {PROTOCOL_VERSION}",
            category="unsupported_protocol", request_id=clean_request_id)
    request_id = _validate_request_id(request_id)
    result = {"protocol": protocol, "request_id": request_id}
    for key, limit in (("device_id", 128), ("firmware", 128),
                       ("protocol_version", 64)):
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise GatewayProtocolError(f"{key} must be bounded non-empty text",
                                       category="invalid_request",
                                       request_id=request_id)
        result[key] = value
    channel = payload.get("channel")
    if (not isinstance(channel, str) or not channel.strip()
            or len(channel) > MAX_CHANNEL_ID_LENGTH):
        raise GatewayProtocolError("channel must be a bounded non-empty string",
                                   category="invalid_request", request_id=request_id)
    result["channel"] = channel
    slave_id = payload.get("slave_id")
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or slave_id == 0 \
            or not 1 <= slave_id <= 247:
        raise GatewayProtocolError("slave_id must be 1..247; broadcast 0 is forbidden",
                                   category="slave_not_allowed", request_id=request_id)
    result["slave_id"] = slave_id
    return result


def _validate_command_identity(payload: dict) -> dict:
    result = _validate_command_identity_base(payload)
    request_id = result["request_id"]
    address = payload.get("register_address")
    if isinstance(address, bool) or not isinstance(address, int) or \
            not 0 <= address <= MAX_REGISTER_ADDRESS:
        raise GatewayProtocolError("register_address must be an integer 0..65535",
                                   category="invalid_request", request_id=request_id)
    quantity = payload.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or \
            not 1 <= quantity <= MAX_QUANTITY:
        raise GatewayProtocolError("quantity must be an integer 1..125",
                                   category="invalid_request", request_id=request_id)
    if address + quantity > MAX_REGISTER_ADDRESS + 1:
        raise GatewayProtocolError("register address plus quantity exceeds the register space",
                                   category="invalid_request", request_id=request_id)
    result.update({"register_address": address, "quantity": quantity})
    return result


def _bounded_printable(value, name: str, *, request_id: str,
                       limit: int = MAX_REQUEST_ID_LENGTH) -> str:
    if (not isinstance(value, str) or not value.strip()
            or len(value) > limit
            or any(ord(char) < 32 or ord(char) > 126 for char in value)):
        raise GatewayProtocolError(
            f"{name} must be a bounded printable string",
            category="invalid_request", request_id=request_id)
    return value


def _validate_command_ownership_block(payload: dict, request_id: str) -> dict:
    if "ownership" not in payload:
        raise GatewayProtocolError(
            "Command ownership lease is required",
            category="command_ownership_required", request_id=request_id)
    value = payload.get("ownership")
    if not isinstance(value, dict):
        raise GatewayProtocolError(
            "ownership must be a JSON object",
            category="invalid_request", request_id=request_id)
    allowed = {"lease_id", "owner_id", "mode"}
    extra = sorted(set(value) - allowed)
    missing = sorted(allowed - set(value))
    if extra or missing:
        raise GatewayProtocolError(
            "ownership must contain exactly lease_id, owner_id and mode"
            + (f"; unsupported: {', '.join(extra)}" if extra else "")
            + (f"; missing: {', '.join(missing)}" if missing else ""),
            category="invalid_request", request_id=request_id)
    lease_id = _bounded_printable(value["lease_id"], "ownership.lease_id",
                                  request_id=request_id)
    owner_id = _bounded_printable(value["owner_id"], "ownership.owner_id",
                                  request_id=request_id)
    mode = value["mode"]
    if mode not in COMMAND_OWNERSHIP_MODES:
        raise GatewayProtocolError(
            "ownership.mode must be manual_control, autonomous_control, "
            "commissioning_control or pcu_telemetry_control",
            category="command_ownership_mismatch", request_id=request_id)
    return {"lease_id": lease_id, "owner_id": owner_id, "mode": mode}


def validate_command_readback_request(payload) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    allowed = {"protocol", "request_id", "device_id", "firmware",
               "protocol_version", "channel", "slave_id", "register_address",
               "quantity", "ownership"}
    extra = sorted(set(payload) - allowed)
    if extra:
        raise GatewayProtocolError("Unsupported request field(s): " + ", ".join(extra),
                                   category="invalid_request",
                                   request_id=payload.get("request_id")
                                   if isinstance(payload.get("request_id"), str) else None)
    result = _validate_command_identity(payload)
    result["ownership"] = _validate_command_ownership_block(
        payload, result["request_id"])
    return result


def validate_command_write_request(payload) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    allowed = {"protocol", "request_id", "nonce", "device_id", "firmware",
               "protocol_version", "channel", "slave_id", "register_address",
               "quantity", "function_code", "words", "ownership"}
    extra = sorted(set(payload) - allowed)
    if extra:
        raise GatewayProtocolError("Unsupported request field(s): " + ", ".join(extra),
                                   category="invalid_request",
                                   request_id=payload.get("request_id")
                                   if isinstance(payload.get("request_id"), str) else None)
    result = _validate_command_identity(payload)
    result["ownership"] = _validate_command_ownership_block(
        payload, result["request_id"])
    nonce = payload.get("nonce")
    if (not isinstance(nonce, str) or not nonce.strip() or len(nonce) > MAX_REQUEST_ID_LENGTH
            or any(ord(char) < 32 or ord(char) > 126 for char in nonce)):
        raise GatewayProtocolError("nonce must be a bounded printable string",
                                   category="invalid_request",
                                   request_id=result["request_id"])
    result["nonce"] = nonce
    function_code = payload.get("function_code")
    if isinstance(function_code, bool) or function_code != 16:
        raise GatewayProtocolError("function_code must be 16 (FC16 only)",
                                   category="invalid_request",
                                   request_id=result["request_id"])
    result["function_code"] = function_code
    words = payload.get("words")
    if not isinstance(words, list) or len(words) != result["quantity"] or any(
            isinstance(word, bool) or not isinstance(word, int) or
            not 0 <= word <= 0xFFFF for word in words):
        raise GatewayProtocolError(
            "words must be an unsigned 16-bit integer list matching quantity",
            category="invalid_request", request_id=result["request_id"])
    result["words"] = list(words)
    return result


def validate_command_ownership_acquire_request(payload) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    allowed = {"protocol", "request_id", "device_id", "firmware",
               "protocol_version", "channel", "slave_id", "mode", "owner_id",
               "ttl_s", "reason"}
    extra = sorted(set(payload) - allowed)
    if extra:
        raise GatewayProtocolError(
            "Unsupported request field(s): " + ", ".join(extra),
            category="invalid_request",
            request_id=payload.get("request_id")
            if isinstance(payload.get("request_id"), str) else None)
    result = _validate_command_identity_base(payload)
    request_id = result["request_id"]
    mode = payload.get("mode")
    if mode not in COMMAND_OWNERSHIP_MODES:
        raise GatewayProtocolError(
            "mode must be manual_control, autonomous_control, "
            "commissioning_control or pcu_telemetry_control",
            category="invalid_request", request_id=request_id)
    owner_id = _bounded_printable(payload.get("owner_id"), "owner_id",
                                  request_id=request_id)
    ttl_s = payload.get("ttl_s", COMMAND_OWNERSHIP_DEFAULT_TTL_S)
    if (isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or
            not (COMMAND_OWNERSHIP_MIN_TTL_S <= float(ttl_s) <=
                 COMMAND_OWNERSHIP_MAX_TTL_S)):
        raise GatewayProtocolError(
            "ttl_s must be a finite number in "
            f"{COMMAND_OWNERSHIP_MIN_TTL_S:g}..{COMMAND_OWNERSHIP_MAX_TTL_S:g} s",
            category="invalid_request", request_id=request_id)
    reason = payload.get("reason")
    if reason is not None:
        reason = _bounded_printable(reason, "reason", request_id=request_id,
                                    limit=256)
    result.update({"mode": mode, "owner_id": owner_id,
                   "ttl_s": float(ttl_s), "reason": reason})
    return result


def validate_command_ownership_release_request(payload) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    allowed = {"protocol", "request_id", "device_id", "firmware",
               "protocol_version", "channel", "slave_id", "lease_id",
               "owner_id", "mode", "reason"}
    extra = sorted(set(payload) - allowed)
    if extra:
        raise GatewayProtocolError(
            "Unsupported request field(s): " + ", ".join(extra),
            category="invalid_request",
            request_id=payload.get("request_id")
            if isinstance(payload.get("request_id"), str) else None)
    result = _validate_command_identity_base(payload)
    request_id = result["request_id"]
    lease_id = _bounded_printable(payload.get("lease_id"), "lease_id",
                                  request_id=request_id)
    owner_id = _bounded_printable(payload.get("owner_id"), "owner_id",
                                  request_id=request_id)
    mode = payload.get("mode")
    if mode not in COMMAND_OWNERSHIP_MODES:
        raise GatewayProtocolError(
            "mode must be manual_control, autonomous_control, "
            "commissioning_control or pcu_telemetry_control",
            category="invalid_request", request_id=request_id)
    reason = payload.get("reason")
    if reason is not None:
        reason = _bounded_printable(reason, "reason", request_id=request_id,
                                    limit=256)
    result.update({"lease_id": lease_id, "owner_id": owner_id, "mode": mode,
                   "reason": reason})
    return result


def validate_command_ownership_revoke_request(payload) -> dict:
    if not isinstance(payload, dict):
        raise GatewayProtocolError("JSON object request required",
                                   category="invalid_request")
    allowed = {"protocol", "request_id", "device_id", "firmware",
               "protocol_version", "channel", "slave_id", "lease_id",
               "reason"}
    extra = sorted(set(payload) - allowed)
    if extra:
        raise GatewayProtocolError(
            "Unsupported request field(s): " + ", ".join(extra),
            category="invalid_request",
            request_id=payload.get("request_id")
            if isinstance(payload.get("request_id"), str) else None)
    result = _validate_command_identity_base(payload)
    request_id = result["request_id"]
    lease_id = _bounded_printable(payload.get("lease_id"), "lease_id",
                                  request_id=request_id)
    reason = payload.get("reason")
    if reason is not None:
        reason = _bounded_printable(reason, "reason", request_id=request_id,
                                    limit=256)
    result.update({"lease_id": lease_id, "reason": reason})
    return result


def command_payload_fingerprint(request: dict) -> str:
    keys = ("protocol", "device_id", "firmware", "protocol_version", "channel",
            "slave_id", "register_address", "quantity")
    if "function_code" in request:
        keys += ("function_code",)
    canonical = "|".join(str(request[key]) for key in keys)
    if "words" in request:
        canonical += "|" + ",".join(str(word) for word in request["words"])
    ownership = request.get("ownership")
    if isinstance(ownership, dict):
        canonical += "|" + "|".join(str(ownership.get(key, "")) for key in (
            "lease_id", "owner_id", "mode"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def payload_fingerprint(request: dict) -> str:
    canonical = "|".join(str(request[key]) for key in (
        "protocol", "channel", "slave_id", "register_address", "quantity"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


ERROR_RESPONSE_STATUS = {
    "invalid_request": 400,
    "unsupported_protocol": 400,
    "unauthorized": 401,
    "authentication_error": 401,
    "channel_not_allowed": 403,
    "slave_not_allowed": 403,
    "register_not_allowed": 403,
    "payload_too_large": 413,
    "rate_limited": 429,
    "request_id_conflict": 409,
    "duplicate_in_flight": 409,
    "gateway_busy": 503,
    "gateway_timeout": 504,
    "invalid_json": 400,
    "forbidden_client": 403,
    "not_found": 404,
    "command_not_configured": 404,
    "device_not_allowed": 403,
    "firmware_not_allowed": 403,
    "protocol_not_allowed": 403,
    "value_not_allowed": 403,
    "function_not_allowed": 403,
    "replay_nonce_detected": 409,
    "gateway_internal_error": 500,
    "command_ownership_required": 403,
    "command_ownership_missing": 403,
    "command_ownership_expired": 403,
    "command_ownership_revoked": 403,
    "command_ownership_mismatch": 403,
    "command_ownership_invalid": 400,
    "command_ownership_conflict": 409,
    "command_credential_scope_mismatch": 403,
    "commissioning_write_limit_exceeded": 403,
    "pcu_telemetry_requires_autonomous_control": 409,
    "pcu_telemetry_write_limit_exceeded": 403,
}


def failure_envelope(*, request_id, gateway_session_id, category: str,
                     message: str, **extra) -> dict:
    envelope = {
        "protocol": PROTOCOL_VERSION,
        "service_version": _SERVICE_VERSION,
        "request_id": request_id,
        "gateway_session_id": gateway_session_id,
        "request_status": "failure",
        "error_category": category,
        "error_message": message,
    }
    envelope.update(extra)
    return envelope


def success_envelope(*, request_id, gateway_session_id, channel: str,
                     slave_id: int, register_address: int, quantity: int,
                     raw_words: list[int], timing: dict, **extra) -> dict:
    envelope = {
        "protocol": PROTOCOL_VERSION,
        "service_version": _SERVICE_VERSION,
        "request_id": request_id,
        "gateway_session_id": gateway_session_id,
        "request_status": "success",
        "communication_outcome": "success",
        "channel": channel,
        "slave_id": slave_id,
        "register_address": register_address,
        "quantity": quantity,
        "raw_words": list(raw_words),
        "timing": dict(timing),
    }
    envelope.update(extra)
    return envelope
