"""Firmware-specific BMS realtime register scaling (0x900E-0x9013).

The manufacturer G3 V1.22 register map is written against the V120005
inverter response builder: V120005 divides the BMS internal capacity and
current by 10 and multiplies the internal cell-average temperature by 10
before exposing the Modbus words.  V112351 copies those same BMS internal
words into the response buffer without those operations.  The raw words are
therefore not directly comparable across the two inverter firmware builds.

Static evidence (Capstone Thumb-2 disassembly of the official archives):

* V120005 ESHV_ARM.bin response builder for 0x9000-0x901F:
  - 0x900E: internal capacity field / 10
  - 0x9010: signed internal current field / 10
  - 0x9011: internal temperature field * 10
* V112351 ESHV_ARM.bin response builder for the same block:
  - copies the internal capacity/current/temperature fields unchanged.

The profile scales below translate the raw Modbus words to the documented
engineering units (voltage/SOC/SOH are unchanged in both builds).  The
capacity unit itself remains physically unresolved (0.1 % versus 0.1 Ah is
numerically degenerate with the ~100 Ah module configuration); its raw word
is preserved and its unit is never presented as percent.  BMS current sign
and measurement point also remain unresolved and are never inverted.
"""
from __future__ import annotations

from typing import Any, Mapping

BMS_REALTIME_ADDRESS = 0x900E
BMS_REALTIME_COUNT = 8
BMS_REALTIME_DECODER_BASIS = "ari_sofar_bms_firmware_scaling_v1"
BMS_SCALING_DECODER_VERSION = "ari-sofar-bms-firmware/1"
BMS_SCALING_PROFILE_DOCUMENTED_BASELINE = "documented_baseline"
BMS_SCALING_PROVENANCE_FIRMWARE = "firmware_verified_static"
BMS_SCALING_PROVENANCE_DOCUMENTED = "documented_default_firmware_unverified"
BMS_SCALING_PROVENANCE_LEGACY = "legacy_documented_baseline"
BMS_SCALING_PROVENANCE_AMBIGUOUS_GLOBAL = "ambiguous_global_profile_marker"
BMS_SCALING_PROVENANCE_AMBIGUOUS_MIXED = "ambiguous_mixed_scaling_provenance"
BMS_SCALING_PROVENANCE_AMBIGUOUS_MISSING = "ambiguous_missing_row_provenance"
BMS_SCALING_PROVENANCE_DERIVED = "derived_same_scaling_profile"

# (field id, word offset, data type, documented scale, documented unit)
BMS_REALTIME_FIELDS = (
    ("bms_realtime_capacity", 0, "U16", 1.0, "unresolved"),
    ("bms_total_voltage", 1, "U16", 0.1, "V"),
    ("bms_total_current", 2, "I16", 0.1, "A"),
    ("bms_cell_average_temperature", 3, "U16", 0.1, "°C"),
    ("bms_soc", 4, "U16", 1.0, "%"),
    ("bms_soh", 5, "U16", 1.0, "%"),
)
BMS_REALTIME_FIELD_META = {
    field[0]: {
        "offset": field[1],
        "data_type": field[2],
        "documented_scale": field[3],
        "unit": field[4],
    }
    for field in BMS_REALTIME_FIELDS
}
BMS_REALTIME_SCALING_FIELDS = frozenset(BMS_REALTIME_FIELD_META)
BMS_LOCAL_HISTORY_CHANNELS = BMS_REALTIME_SCALING_FIELDS

# Only offsets 0..5 are scaled; protection words 6..7 are raw bitmasks and
# are deliberately not part of this profile.
_PROFILES: dict[str, dict[str, Any]] = {
    "V120005": {
        "protocol_version": "01.36",
        "scales": {
            "bms_realtime_capacity": 1.0,
            "bms_total_voltage": 0.1,
            "bms_total_current": 0.1,
            "bms_cell_average_temperature": 0.1,
            "bms_soc": 1.0,
            "bms_soh": 1.0,
        },
        "basis": (
            "V120005 ARM response builder 0x900E-0x901F: capacity/10, "
            "signed current/10, temperature*10; matches documented V1.22 "
            "engineering scales for voltage/current/temperature/SOC/SOH. "
            "Capacity unit remains unresolved (raw word preserved)."),
    },
    "V112351": {
        "protocol_version": "01.08",
        "scales": {
            "bms_realtime_capacity": 0.1,
            "bms_total_voltage": 0.1,
            "bms_total_current": 0.01,
            "bms_cell_average_temperature": 1.0,
            "bms_soc": 1.0,
            "bms_soh": 1.0,
        },
        "basis": (
            "V112351 ARM response builder 0x900E-0x901F copies BMS "
            "internal fields without the V120005 /10 and *10 operations: "
            "capacity scale 0.1, current scale 0.01 A, temperature scale "
            "1 C. Raw capacity unit remains unresolved; current sign and "
            "measurement point remain unresolved."),
    },
}
_PROFILE_BY_PROTOCOL = {
    profile["protocol_version"]: name for name, profile in _PROFILES.items()
}
_DOCUMENTED_SCALES = {
    name: meta["documented_scale"]
    for name, meta in BMS_REALTIME_FIELD_META.items()
}


def resolve_profile(firmware: Any = None,
                    protocol_version: Any = None) -> dict[str, Any]:
    """Return the verified static scaling profile for known firmware.

    Unknown or missing firmware keeps the manufacturer-documented baseline
    scales and is explicitly marked unverified; no speculative correction is
    applied.
    """
    fw = str(firmware or "").strip().upper()
    proto = str(protocol_version or "").strip()
    if not fw and proto in _PROFILE_BY_PROTOCOL:
        fw = _PROFILE_BY_PROTOCOL[proto]
    profile = _PROFILES.get(fw)
    if profile is None:
        return {
            "contract": BMS_REALTIME_DECODER_BASIS,
            "profile": None,
            "firmware": fw or None,
            "protocol_version": proto or None,
            "scales": dict(_DOCUMENTED_SCALES),
            "scaling_status": "documented_default_firmware_unverified",
            "scaling_basis": (
                "Manufacturer documented scales; firmware-specific ARM "
                "builder scaling not verified for this identity."),
            "capacity_unit_status": "unresolved",
            "current_sign_status": "unresolved",
        }
    expected_proto = profile["protocol_version"]
    mismatch = bool(proto and proto != expected_proto)
    return {
        "contract": BMS_REALTIME_DECODER_BASIS,
        "profile": fw,
        "firmware": fw,
        "protocol_version": proto or expected_proto,
        "scales": dict(profile["scales"]),
        "scaling_status": (
            "firmware_verified_static_protocol_mismatch"
            if mismatch else "firmware_verified_static"),
        "scaling_basis": profile["basis"],
        "capacity_unit_status": "unresolved",
        "current_sign_status": "unresolved",
    }


def scale_overrides(firmware: Any = None,
                    protocol_version: Any = None) -> dict[str, float]:
    """Return field->scale overrides only for a verified firmware profile."""
    resolved = resolve_profile(firmware, protocol_version)
    if resolved.get("profile") is None:
        return {}
    return dict(resolved["scales"])


def scale_for_field(field_name: str, firmware: Any = None,
                    protocol_version: Any = None) -> float:
    overrides = scale_overrides(firmware, protocol_version)
    return overrides.get(field_name, _DOCUMENTED_SCALES.get(field_name, 1.0))


def raw_integer(field_name: str, raw_words: Any) -> int | None:
    """Decode a field's unscaled signed/unsigned integer from block words."""
    meta = BMS_REALTIME_FIELD_META.get(field_name)
    if meta is None or not isinstance(raw_words, (list, tuple)):
        return None
    offset = meta["offset"]
    if offset >= len(raw_words):
        return None
    word = raw_words[offset]
    if isinstance(word, bool) or not isinstance(word, int) or \
            not 0 <= word <= 0xFFFF:
        return None
    if meta["data_type"] == "I16" and word >= 0x8000:
        return word - 0x10000
    return word


def decode_field_value(field_name: str, raw_words: Any,
                       firmware: Any = None,
                       protocol_version: Any = None) -> float | int | None:
    raw = raw_integer(field_name, raw_words)
    if raw is None:
        return None
    scale = scale_for_field(field_name, firmware, protocol_version)
    scaled = raw * scale
    return int(scaled) if scale == 1 else scaled


def field_metadata(field_name: str, firmware: Any = None,
                   protocol_version: Any = None) -> dict[str, Any] | None:
    if field_name not in BMS_REALTIME_FIELD_META:
        return None
    resolved = resolve_profile(firmware, protocol_version)
    meta = BMS_REALTIME_FIELD_META[field_name]
    return {
        "firmware_scaling_profile": resolved["profile"],
        "firmware_scaling_status": resolved["scaling_status"],
        "firmware_scaling_basis": resolved["scaling_basis"],
        "firmware_scale": resolved["scales"].get(
            field_name, meta["documented_scale"]),
        "documented_scale": meta["documented_scale"],
        "capacity_unit_status": (
            "unresolved" if field_name == "bms_realtime_capacity" else None),
        "current_sign_status": (
            "unresolved" if field_name == "bms_total_current" else None),
    }


def scale_legacy_sample_value(field_name: str, value: Any,
                              firmware: Any = None,
                              protocol_version: Any = None) -> Any:
    """Rescale a value decoded with documented scales to firmware scales.

    Used only for legacy stored summary rows without raw words.  For raw rows
    callers re-decode from the preserved raw words instead.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    resolved = resolve_profile(firmware, protocol_version)
    if resolved.get("profile") is None:
        return value
    documented = _DOCUMENTED_SCALES.get(field_name, 1.0)
    effective = resolved["scales"].get(field_name, documented)
    ratio = effective / documented
    if ratio == 1:
        return value
    return value * ratio
