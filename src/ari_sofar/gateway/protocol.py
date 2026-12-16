"""Versioned JSON protocol contract for the dedicated ARI RS485 gateway."""
from __future__ import annotations

import hashlib
import re

PROTOCOL_VERSION = "ari-rtu-gateway/1"
READ_ENDPOINT = "/v1/read-holding-registers"
STATUS_ENDPOINT = "/v1/status"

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

_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")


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
    "method_not_allowed": 405,
    "gateway_internal_error": 500,
}


def failure_envelope(*, request_id, gateway_session_id, category: str,
                     message: str, **extra) -> dict:
    envelope = {
        "protocol": PROTOCOL_VERSION,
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
