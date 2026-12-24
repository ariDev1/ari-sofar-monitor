"""Normalized fault and warning interpretation for control readiness.

A zero fault word is never considered fault-free unless the complete reviewed
fault-word coverage is present and fresh.  Unresolved set bits remain unknown.
"""
from __future__ import annotations

from typing import Any, Mapping

from ari_sofar.faults import FAULT_MAP_VERSION, FAULT_WORD_RANGES
from ari_sofar.control.models import FreshnessEvaluation
from ari_sofar.control.fault_coverage import build_fault_coverage_policy

EXPECTED_FAULT_WORDS = sum(count for _address, count in FAULT_WORD_RANGES)
BMS_COMM_FAULT_NUMBERS = frozenset({157, 158, 159, 160})
BMS_PROTECTION_NUMBERS = frozenset({
    49, 70, 81, 100, 124, 125, 151, 177, 178, 179, 180, 181, 182,
    186, 187, 188, 190,
})


def _entries(value: Any, key: str) -> list[Any]:
    if isinstance(value, Mapping):
        item = value.get(key)
        if isinstance(item, (list, tuple, set)):
            return list(item)
        return []
    if key == "active" and isinstance(value, (list, tuple, set)):
        return list(value)
    return []


def classify_fault_status(frame, freshness: Mapping[str, FreshnessEvaluation]) -> dict[str, Any]:
    measurement = frame.measurements.get("fault_indicators")
    evaluation = freshness.get("fault_indicators")
    result: dict[str, Any] = {
        "status": "unknown_fault_status",
        "confirmed_fault_free": False,
        "fault_words_expected": EXPECTED_FAULT_WORDS,
        "fault_words_read": None,
        "coverage_complete": False,
        "active": [],
        "unknown_active": [],
        "map_version": None,
        "map_firmware_applicability": "unverified",
        "observed_at": measurement.observed_at if measurement else None,
        "age_s": evaluation.age_s if evaluation else None,
        "freshness": evaluation.classification if evaluation else "unknown",
        "reasons": [],
    }
    if evaluation is not None and evaluation.classification == "unsupported":
        result.update(status="unsupported_fault_information",
                      reasons=["fault_capability_unsupported"])
        return result
    if measurement is None or measurement.quality == "missing":
        result["reasons"] = ["fault_words_missing"]
        return result
    if measurement.quality == "unsupported":
        result.update(status="unsupported_fault_information",
                      reasons=["fault_words_unsupported"])
        return result
    if measurement.quality == "invalid":
        result["reasons"] = ["fault_words_invalid"]
        return result
    if evaluation is None or not evaluation.usable_for_control:
        result.update(status="stale_fault_information",
                      reasons=["fault_information_not_control_fresh"])
        return result
    value = measurement.value
    active = _entries(value, "active")
    unknown = _entries(value, "unknown_active")
    result["active"] = active
    result["unknown_active"] = unknown
    if isinstance(value, Mapping):
        result["map_version"] = value.get("map_version")
        if value.get("mask_evidence") is not None:
            result["mask_evidence"] = value.get("mask_evidence")
        if value.get("block_observations") is not None:
            result["block_observations"] = value.get("block_observations")
        read_words = value.get("read_word_count")
        if isinstance(read_words, int):
            result["fault_words_read"] = read_words
        result["fault_coverage_policy"] = build_fault_coverage_policy(
            mask_evidence=value.get("mask_evidence"),
            read_word_count=read_words)
        coverage = value.get("coverage_complete")
        if coverage is None:
            inactive = value.get("inactive_documented")
            # A payload with explicit active/unknown lists and all expected
            # words counts is accepted only when word coverage is complete.
            coverage = bool(isinstance(read_words, int) and
                            read_words >= EXPECTED_FAULT_WORDS)
        result["coverage_complete"] = bool(coverage)
    elif isinstance(value, (list, tuple, set)):
        result["coverage_complete"] = False
        result["active"] = list(value)
    else:
        result["coverage_complete"] = False
    if result["map_version"] is None and isinstance(value, Mapping):
        result["map_version"] = value.get("fault_word_basis")
    if active:
        result.update(status="confirmed_fault",
                      reasons=["documented_fault_bits_active"])
        return result
    if unknown:
        result.update(status="unknown_fault_status",
                      reasons=["unresolved_fault_bits_active"])
        return result
    if not result["coverage_complete"]:
        result.update(status="unknown_fault_status",
                      reasons=["fault_word_coverage_incomplete"])
        return result
    result.update(status="confirmed_fault_free",
                  confirmed_fault_free=True,
                  reasons=["complete_fresh_fault_word_coverage_zero"])
    return result


def classify_bms_alarm_status(frame,
                              freshness: Mapping[str, FreshnessEvaluation]
                              ) -> dict[str, Any]:
    """Classify raw BMS alarm/protection evidence without inventing bit meanings."""
    raw = frame.measurements.get("bms_alarm_raw") or frame.measurements.get("bms_alarms")
    explicit = frame.measurements.get("bms_protection_state")
    raw_eval = freshness.get("bms_alarm_raw") or freshness.get("bms_alarms")
    explicit_eval = freshness.get("bms_protection_state")
    result: dict[str, Any] = {
        "status": "unknown",
        "confirmed_clear": False,
        "raw_words": None,
        "bit_meanings_status": "unresolved",
        "observed_at": None,
        "age_s": None,
        "reasons": [],
    }
    for measurement, evaluation, label in (
            (explicit, explicit_eval, "bms_protection_state"),
            (raw, raw_eval, "bms_alarm_raw")):
        if measurement is None:
            continue
        result["observed_at"] = measurement.observed_at
        result["age_s"] = evaluation.age_s if evaluation else None
        if evaluation is None or evaluation.classification == "unsupported":
            result.update(status="unsupported",
                          reasons=[f"{label}_unsupported"])
            return result
        if measurement.quality == "missing":
            continue
        if measurement.quality == "invalid":
            result.update(status="invalid", reasons=[f"{label}_invalid"])
            return result
        if not evaluation.usable_for_control:
            result.update(status="stale", reasons=[f"{label}_not_control_fresh"])
            return result
        value = measurement.value
        if label == "bms_protection_state":
            if isinstance(value, Mapping):
                state = str(value.get("status", "")).lower()
                if state in ("confirmed_clear", "clear"):
                    result.update(status="confirmed_clear", confirmed_clear=True,
                                  bit_meanings_status=value.get(
                                      "bit_meanings_status", "documented"),
                                  raw_words=value.get("raw_words"),
                                  reasons=["explicit_verified_bms_protection_clear"])
                    return result
                if state in ("active", "fault", "protection_active"):
                    result.update(status="confirmed_fault",
                                  bit_meanings_status=value.get(
                                      "bit_meanings_status", "documented"),
                                  raw_words=value.get("raw_words"),
                                  reasons=["bms_protection_active"])
                    return result
            if value is True:
                result.update(status="confirmed_fault",
                              reasons=["bms_protection_active"])
                return result
            if value is False:
                result.update(status="confirmed_clear", confirmed_clear=True,
                              bit_meanings_status="unverified_boolean_clear",
                              reasons=["explicit_false_only_not_bit_verified"])
                return result
            result.update(status="unknown", reasons=["bms_protection_unresolved"])
            return result
        # Raw BMS alarm words exist; bit 12 / combined bit 28 has a
        # firmware-specific low-temperature charging indication meaning while
        # other bit meanings remain unresolved.  Zero is not alarm-free and the
        # flag is not treated as harmless or as a control permission.
        result["raw_words"] = value
        result["bit_meanings_status"] = "unresolved"
        if isinstance(value, Mapping):
            interpretation = value.get("low_temperature_charging")
            if isinstance(interpretation, Mapping):
                result["low_temperature_charging"] = dict(interpretation)
            else:
                from ari_sofar.control.firmware_semantics import (
                    interpret_bms_low_temperature_indication,
                )
                raw = (value.get("alarm_words") or {}).get("bms_alarms")
                if raw is None:
                    raw = value.get("raw_words")
                result["low_temperature_charging"] = \
                    interpret_bms_low_temperature_indication(
                        raw,
                        bms_version_raw=value.get("bms_version_raw"))
        result.update(status="unknown",
                      reasons=["bms_alarm_bit_meanings_unresolved"])
        if isinstance(result.get("low_temperature_charging"), Mapping) and \
                result["low_temperature_charging"].get("flag_set"):
            result["reasons"].append("bms_low_temperature_charging_indication")
        return result
    result["reasons"] = ["bms_alarm_evidence_missing"]
    return result
