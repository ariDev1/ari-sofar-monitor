"""Firmware-appropriate fault-word coverage policy (Phase 6 preparation).

The V1.22 reviewed fault map lists 30 words at 0x0405/18 and 0x0432/12.
Both local inverters' 0x0400 capability masks declare 0x0411-0x0416
unsupported.  Under documented capability-mask semantics those six words are
absent/not applicable for the firmware capability declaration and must not be
requested; that does **not** prove the inverter is fault-free because (a) a
mask bit is a capability declaration, not a fault reading, and (b) the V1.22
fault map's applicability to local firmware V120005/protocol 01.36 is not yet
confirmed by the manufacturer.  This policy keeps those facts separate and
requires an explicit manufacturer-confirmed firmware map before a fault-free
claim can be made.
"""
from __future__ import annotations

from typing import Any, Mapping

from ari_sofar.faults import (FAULT_MAP_FIRMWARE_APPLICABILITY,
                              FAULT_MAP_VERSION, FAULT_WORD_RANGES)

FAULT_COVERAGE_POLICY_VERSION = "sofar-hyd-g3-mask-fault-coverage/1"
EXPECTED_FAULT_WORD_ADDRESSES = tuple(
    address for base, count in FAULT_WORD_RANGES
    for address in range(base, base + count))


def build_fault_coverage_policy(
    *,
    mask_evidence: Mapping[str, Any] | None,
    read_word_count: Any,
    firmware_map_applicability_verified: bool = False,
    protocol_version: str | None = None,
    firmware: str | None = None,
) -> dict[str, Any]:
    """Classify fault coverage without treating unsupported words as zero.

    ``firmware_map_applicability_verified`` must only be set from explicit
    manufacturer confirmation for the installed firmware/protocol; it defaults
    to false and is never inferred from a capability mask or zero readings.
    """
    mask = dict(mask_evidence or {})
    unsupported_raw = mask.get("unsupported_fault_words")
    unsupported = []
    if isinstance(unsupported_raw, (list, tuple)):
        for item in unsupported_raw:
            if isinstance(item, str):
                try:
                    unsupported.append(int(item, 16))
                except ValueError:
                    pass
            elif isinstance(item, int) and not isinstance(item, bool):
                unsupported.append(item)
    unsupported = sorted(set(unsupported))
    expected = list(EXPECTED_FAULT_WORD_ADDRESSES)
    unsupported_valid = (
        bool(mask) and mask.get("self_bits_valid") is True and
        set(unsupported).issubset(set(expected)) and
        mask.get("supported_fault_words") ==
        len(expected) - len(unsupported))
    supported = [address for address in expected
                 if unsupported_valid and address not in set(unsupported)]
    read_words = (read_word_count
                  if isinstance(read_word_count, int) and
                  not isinstance(read_word_count, bool) else None)
    supported_complete = (
        unsupported_valid and read_words is not None and
        read_words >= len(supported))
    if not mask:
        state = "capability_mask_evidence_missing"
    elif not unsupported_valid:
        state = "capability_mask_invalid_or_unparsed"
    elif not supported_complete:
        state = "mask_supported_words_incomplete"
    elif not firmware_map_applicability_verified:
        state = "mask_supported_words_complete_firmware_map_applicability_unverified"
    else:
        state = "complete_under_verified_firmware_policy"
    blockers = []
    if not unsupported_valid:
        blockers.append("capability_mask_evidence_missing_or_invalid")
    elif not supported_complete:
        blockers.append("mask_supported_fault_words_not_complete")
    if unsupported and not firmware_map_applicability_verified:
        blockers.append("fault_map_firmware_applicability_unverified")
    fault_free_allowed = bool(
        state == "complete_under_verified_firmware_policy" and
        firmware_map_applicability_verified)
    return {
        "policy_version": FAULT_COVERAGE_POLICY_VERSION,
        "map_version": FAULT_MAP_VERSION,
        "map_firmware_applicability_source": (
            FAULT_MAP_FIRMWARE_APPLICABILITY),
        "firmware": firmware,
        "protocol_version": protocol_version,
        "capability_mask_address": 0x0400,
        "capability_mask_valid": unsupported_valid,
        "supported_fault_word_count": len(supported),
        "required_read_word_count": len(supported) if unsupported_valid else len(expected),
        "read_word_count": read_words,
        "expected_map_word_count": len(expected),
        "mask_unsupported_words": [f"0x{address:04X}" for address in unsupported],
        "mask_unsupported_words_absent_by_capability_mask": bool(
            unsupported_valid and unsupported),
        "mask_unsupported_words_not_required": bool(
            unsupported_valid and unsupported),
        "mask_unsupported_words_treated_as_zero": False,
        "unsupported_not_proof_of_fault_free": True,
        "mask_supported_words_complete": supported_complete,
        "firmware_map_applicability_verified": bool(
            firmware_map_applicability_verified),
        "coverage_decision": state,
        "fault_free_allowed": fault_free_allowed,
        "blockers": blockers,
        "note": ("Capability-mask-declared-absent words do not need to become "
                 "readable, but are not evidence of zero faults either; "
                 "fault-free readiness requires manufacturer-confirmed "
                 "firmware fault-map applicability."),
    }
