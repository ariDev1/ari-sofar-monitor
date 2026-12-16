"""Reviewed physical-inverter identity verification using FC03 reads only.

Only the fixed reviewed identity bundle granted by explicit device policy or
expected identity configuration is read. No scanning or arbitrary register read
is performed. Mismatch always blocks measurement persistence; unavailable or
uncompared verification is explicitly provisional and only blocks under strict
identity policy.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from .transport.errors import TransportError

# Legacy configuration placeholders mean "no verified serial reference"; they
# must never be compared as if they were an expected physical inverter serial.
PLACEHOLDER_INVERTER_SERIALS = frozenset({"not verified", "not configured"})


def normalized_inverter_serial_reference(value) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or cleaned.casefold() in PLACEHOLDER_INVERTER_SERIALS:
        return ""
    return cleaned


def configured_inverter_serial_reference(device) -> str:
    return normalized_inverter_serial_reference(
        getattr(device, "inverter_serial", ""))


# Reviewed definitions already supported by auxiliary identity research.
IDENTITY_REVIEWED_BLOCKS = (
    ("general_capability_mask", 0x0040, 4, "MASK64"),
    ("system_info_capability_mask", 0x0440, 4, "MASK64"),
    ("inverter_serial_14", 0x0445, 7, "ASCII"),
    ("hardware_version", 0x044D, 2, "ASCII"),
    ("communication_chip_firmware", 0x044F, 4, "VERSION4"),
    ("dsp_master_firmware", 0x0453, 4, "VERSION4"),
    ("dsp_slave_firmware", 0x0457, 4, "VERSION4"),
)


def _decode_ascii(words, field: str) -> str:
    raw = bytes(byte for word in words for byte in (word >> 8, word & 255))
    trimmed = raw.rstrip(b"\x00")
    if not trimmed or any(byte < 32 or byte > 126 for byte in trimmed):
        raise ValueError(f"invalid {field} ASCII words")
    return trimmed.decode("ascii")


def _decode_version4(words, field: str) -> str:
    raw = bytes([words[0] & 255] + [
        byte for word in words[1:] for byte in (word >> 8, word & 255)])
    if any(byte < 32 or byte > 126 for byte in raw):
        raise ValueError(f"invalid {field} VERSION4 words")
    return raw.decode("ascii")


def _decode_mask(words) -> str:
    return f"0x{sum(word << (16 * (3 - index)) for index, word in enumerate(words)):016X}"


def _decode_reviewed(name: str, words, data_type: str):
    if data_type == "ASCII":
        return _decode_ascii(words, name)
    if data_type == "VERSION4":
        return _decode_version4(words, name)
    if data_type == "MASK64":
        return _decode_mask(words)
    raise ValueError("unsupported reviewed identity type")


def stored_inverter_serial(store, device_id: str) -> str | None:
    """Return latest stored reviewed inverter serial value, if present."""
    if store is None:
        return None
    try:
        row = store.db.execute(
            """SELECT v.value_json
               FROM auxiliary_values v
               JOIN auxiliary_blocks b ON b.block_id=v.block_id
               JOIN auxiliary_snapshots s ON s.snapshot_id=b.snapshot_id
               WHERE s.device_id=? AND b.parameter_id='inverter_serial_14'
                 AND b.outcome='success' AND b.decode_outcome='success'
               ORDER BY b.block_id DESC LIMIT 1""",
            (device_id,)).fetchone()
    except Exception:
        return None
    if not row or not isinstance(row[0], str):
        return None
    import json
    try:
        value = json.loads(row[0])
    except ValueError:
        return None
    return (normalized_inverter_serial_reference(value) or None)


def verify_inverter_identity(device, read_block: Callable[[int, int], list[int]],
                             *, store=None, interface_id: str | None = None) -> dict:
    """Verify reviewed identity once per session.

    ``read_block(address, quantity)`` performs one channel-serialized FC03 read
    using the same transport/scheduler path as acquisition. It must raise on
    communication failure.
    """
    expected = configured_inverter_serial_reference(device) or \
        (stored_inverter_serial(store, device.id) or "")
    expected_present = bool(expected)
    interface_id = interface_id or getattr(device, "active_interface", None)
    state = {
        "state": "unavailable",
        "verified": False,
        "blocked": False,
        "expected_reference_present": expected_present,
        "policy": getattr(device, "identity_policy", "provisional"),
        "interface_id": interface_id,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "detail": "",
        "observed": {
            "serial_observed": False,
            "serial_matches": None,
            "hardware_version": None,
            "communication_chip_firmware": None,
            "dsp_master_firmware": None,
            "dsp_slave_firmware": None,
            "capability_masks_observed": False,
        },
    }
    words_by_name = {}
    communication_failure = None
    for name, address, count, data_type in IDENTITY_REVIEWED_BLOCKS:
        # Serial is definitive and read first; remaining reviewed identity
        # attributes are optional evidence for status only.
        if name != "inverter_serial_14":
            continue
        try:
            words = list(read_block(address, count))
        except Exception as exc:
            communication_failure = exc
            break
        if len(words) != count or any(
                isinstance(word, bool) or not isinstance(word, int)
                or not 0 <= word <= 65535 for word in words):
            state["detail"] = "invalid reviewed inverter serial response length/words"
            if state["policy"] == "strict":
                state.update(state="unavailable", blocked=True,
                             detail=state["detail"])
            return state
        words_by_name[name] = words
    if communication_failure is not None:
        state["state"] = "unavailable"
        state["detail"] = (
            f"identity verification read unavailable: "
            f"{type(communication_failure).__name__}: {communication_failure}")
        state["blocked"] = state["policy"] == "strict"
        return state
    serial_words = words_by_name.get("inverter_serial_14")
    if serial_words is None:
        state["detail"] = "reviewed inverter serial definition unavailable"
        state["blocked"] = state["policy"] == "strict"
        return state
    try:
        observed_serial = _decode_ascii(serial_words, "inverter_serial_14")
    except ValueError as exc:
        state["state"] = "unavailable"
        state["detail"] = str(exc)
        state["blocked"] = state["policy"] == "strict"
        return state
    state["observed"]["serial_observed"] = True
    if expected_present:
        matches = observed_serial.strip().upper() == expected.strip().upper()
        state["observed"]["serial_matches"] = matches
        if not matches:
            state.update(
                state="mismatch", verified=False, blocked=True,
                detail=("Observed reviewed inverter serial does not match the "
                        "expected physical inverter identity"))
            # A known mismatch always blocks; do not read further identity blocks.
            return state
        state.update(state="verified", verified=True, blocked=False,
                     detail="Reviewed inverter serial matches expected identity")
    else:
        state.update(
            state="provisional", verified=False,
            blocked=state["policy"] == "strict",
            detail=("Reviewed inverter serial observed but no expected identity "
                    "reference was established; verification is provisional"))
    # Read remaining reviewed identity attributes where available. Failure of
    # an optional attribute does not fabricate identity; mismatch above already
    # blocked before these reads.
    for name, address, count, data_type in IDENTITY_REVIEWED_BLOCKS:
        if name == "inverter_serial_14":
            continue
        try:
            words = list(read_block(address, count))
        except Exception as exc:
            if isinstance(exc, TransportError) and \
                    getattr(exc, "category", None) in (
                        "timeout", "connection_lost", "gateway_unavailable",
                        "network_timeout", "authentication_error", "tls_error",
                        "ownership_conflict"):
                break
            continue
        if len(words) != count or any(
                isinstance(word, bool) or not isinstance(word, int)
                or not 0 <= word <= 65535 for word in words):
            continue
        words_by_name[name] = words
        try:
            decoded = _decode_reviewed(name, words, data_type)
        except ValueError:
            continue
        if name in ("hardware_version", "communication_chip_firmware",
                    "dsp_master_firmware", "dsp_slave_firmware"):
            state["observed"][name] = decoded
        elif name.endswith("_mask"):
            state["observed"]["capability_masks_observed"] = True
    return state


class IdentityVerificationError(Exception):
    """Explicit policy block raised before measurements may be persisted."""

    def __init__(self, message: str, *, failure_outcome: str = "identity_mismatch",
                 category: str = "identity_mismatch"):
        super().__init__(message)
        self.failure_outcome = failure_outcome
        self.category = category
