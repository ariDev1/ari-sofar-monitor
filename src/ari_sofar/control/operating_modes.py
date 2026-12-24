"""Operating-mode compatibility matrix for reviewed inverter control functions.

The matrix is evidence-based and fail-closed.  It distinguishes functions that
are applicable in a verified operating mode from functions that are not
applicable, whose applicability is not yet verified, that still await physical
commissioning, or that are unsupported by the configured device/firmware.

The matrix never grants write authority.  It is attached to the existing
per-device capability resolution and is also used by command preflight checks
so hiding a frontend control can never substitute for backend enforcement.
"""
from __future__ import annotations

from typing import Any, Mapping

from ari_sofar.device_ids import ARI_DEVICE_ID, LABOR_DEVICE_ID

APPLICABLE = "applicable"
OPERATING_MODE_BASE_VALUES = (0, 3)
PEAK_SHAVING_MODE_VALUE = 4
OPERATING_MODE_PEAK_SHAVING_VALUES = (0, 3, 4)
# Exact device/firmware/protocol identities whose reviewed static firmware
# evidence implements 0x1110 mode 4 and the 0x1130/4 Peak Shaving handler.
# This identity table does not grant write authority: device configuration
# must still enable control, accept persistent Peak Shaving configuration with
# a decision reference and commission peak_shaving_thresholds, and the deployed
# gateway must advertise the matching rules.
PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS = {
    (ARI_DEVICE_ID, "V120005"): "01.36",
    (LABOR_DEVICE_ID, "V112351"): "01.08",
}
PEAK_SHAVING_MODE4_IDENTITIES = frozenset(
    (device_id, firmware, protocol)
    for (device_id, firmware), protocol in
    PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS.items())
NOT_APPLICABLE = "not_applicable"
APPLICABILITY_NOT_VERIFIED = "applicability_not_verified"
AWAITING_PHYSICAL_COMMISSIONING = "awaiting_physical_commissioning"
UNSUPPORTED = "unsupported"

STATUS_LABELS = {
    APPLICABLE: "Applicable in current mode",
    NOT_APPLICABLE: "Not applicable in current mode",
    APPLICABILITY_NOT_VERIFIED: "Applicability not yet verified",
    AWAITING_PHYSICAL_COMMISSIONING: "Awaiting physical commissioning",
    UNSUPPORTED: "Unsupported by device or firmware",
}

# Mode values are the documented 0x1110 enum values.  Only modes 0 and 3 are
# offered/physically commissioned for these installations.  Modes 1/2/4 remain
# in the matrix so an unexpectedly observed mode fails closed explicitly.
OPERATING_MODES = (
    {
        "value": 0,
        "key": "self_use",
        "label": "Self-use",
        "offered": True,
        "commissioned": True,
        "status": APPLICABLE,
        "documentation": (
            "HYD manual V13.2 section 7.3.1; 0x1110=0 read-verified on ARI and "
            "Labor; ARI mode 0<->3 transitions readback-verified."),
    },
    {
        "value": 3,
        "key": "passive",
        "label": "Passive",
        "offered": True,
        "commissioned": True,
        "status": APPLICABLE,
        "documentation": (
            "HYD manual V13.2 section 7.3.3 and Modbus protocol: externally "
            "controlled via Gdes/Blo/Bup; ARI mode 3 transitions and six-word "
            "schedule writes readback-verified."),
    },
    {
        "value": 1,
        "key": "time_of_use",
        "label": "Time-of-use",
        "offered": False,
        "commissioned": False,
        "status": APPLICABILITY_NOT_VERIFIED,
        "manual_reference": "HYD manual V13.2 section 7.3.2",
        "manual_behavior": (
            "Time-of-use rules enable/disable charging in configured periods "
            "with SOC, charge power, date range and weekday mask; self-use is "
            "active when no rule matches."),
        "evidence_gaps": (
            "Selector 0x1111 and rule blocks 0x1113-0x112F were intentionally "
            "not acquired; Modbus rule layout/encoding and transition "
            "semantics are unresolved and no reviewed command scope exists."),
        "documentation": (
            "Manual documents the mode, but its rule/selector blocks are not "
            "read or commissioned and no reviewed command scope exists."),
    },
    {
        "value": 2,
        "key": "timed",
        "label": "Timed charge/discharge",
        "offered": False,
        "commissioned": False,
        "status": APPLICABILITY_NOT_VERIFIED,
        "manual_reference": "HYD manual V13.2 section 7.3.3",
        "manual_behavior": (
            "Up to four fixed daily charge/discharge rules (enable/disable, "
            "start/end time and power, separate charge/discharge enables); "
            "lower-numbered matching rule wins and self-use is not restored "
            "automatically when no rule applies."),
        "evidence_gaps": (
            "Enable bitmask 0x1112 is read-verified [0] on both devices, but "
            "selector 0x1111 and rule blocks 0x1113-0x112F are unread and no "
            "reviewed command scope exists."),
        "documentation": (
            "Manual documents the mode, but timed rule registers are unread and "
            "no reviewed command scope exists."),
    },
    {
        "value": 4,
        "key": "peak_shaving",
        "label": "Peak Shaving",
        "offered": True,
        "commissioned": False,
        "status": APPLICABILITY_NOT_VERIFIED,
        "manual_reference": "HYD manual V13.2 section 7.3.5",
        "manual_behavior": (
            "Caps grid import power and starts battery discharge when system "
            "import exceeds the configured maximum; intended for demand/weak-"
            "grid peak shaving. Manual V13.2 documents only a maximum purchase "
            "power setting; V1.41/V1.43 add max import/export, grid-charge "
            "enable and backup SOC while 2021 names/directions conflict."),
        "evidence_gaps": (
            "0x1130/4 threshold block is mask-supported and persisted readbacks "
            "show [0,0,0,0] on both sites; 0x1134/0x1135 remain mask-"
            "unsupported on both. Static V120005/V112351 handlers exist, but "
            "exact restoration of observed [0,0,0,0] is not established "
            "(V120005 rejects <100 W; mode 0 does not clear NVM thresholds), "
            "2021/V1.41 direction/sign names conflict, and physical threshold "
            "writes remain unavailable pending a documented operator decision."),
        "documentation": (
            "Mode 4 selection/restoration is independently authorizable on "
            "reviewed ARI V120005/01.36 and Labor V112351/01.08 identities "
            "with commissioned operating_mode and gateway 0x1110 [0,3,4]; "
            "persistent 0x1130/4 threshold modification remains separately "
            "gated by per-device acceptance, commissioning and gateway rule."),
    },
)

MODE_BY_VALUE = {item["value"]: item for item in OPERATING_MODES}

# Per-function applicability for each documented operating mode.  Values at
# this layer are applicablity evidence only; commissioning/unsupported status
# is composed from the existing device/firmware capability result.
FUNCTION_MODE_APPLICABILITY: dict[str, dict[int, str]] = {
    "self_use_mode": {
        0: APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "passive_mode": {
        0: APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    # Gdes/Blo/Bup are the manufacturer's Passive-mode external-control fields.
    "gdes": {
        0: NOT_APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "blo": {
        0: NOT_APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "bup": {
        0: NOT_APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "extended_passive_schedule": {
        0: NOT_APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    # Manufacturer describes 0x1105..0x110B as an independent real-time Power
    # Scheduling block gated by 0x1105 flags without stating a Passive-mode
    # requirement.  Existing ARI commissioning evidence is Self-use/on-grid
    # only; Passive interaction/precedence remains unverified.
    "reactive_power_target": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "power_factor_target": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "active_output_limit": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "active_input_limit": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "unbalanced_support": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    # Manual V13.2 describes feed-in limitation for grid-connected/Self-use
    # export restriction, but Passive-mode interaction/precedence is not
    # documented or commissioned; do not assume it works in every mode.
    "feed_in_limit": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    # Remote on/off is documented in the remote-control block without a mode
    # prerequisite. Supervised commissioning is restricted to verified
    # Self-use/on-grid; Passive and other mode interactions fail closed.
    "remote_on_off": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    # Peak Shaving thresholds are configured in verified Self-use (mode 0)
    # before entering Peak Shaving (mode 4). Writing 0x1130/4 while mode 4 is
    # active sends an immediate frame with a different P5 sign and fixed
    # +/-10/15/20 kW limits; it is not applicable while mode 4 is active.
    "peak_shaving_thresholds": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: NOT_APPLICABLE,
    },
}

COMMAND_MODE_APPLICABILITY: dict[str, dict[int, str]] = {
    "operating_mode": {
        0: APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "passive_schedule": {
        0: NOT_APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "passive_schedule_extended": {
        0: NOT_APPLICABLE, 3: APPLICABLE,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "remote_power_block": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "unbalanced_support": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "feed_in_limit": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "remote_on_off": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: APPLICABILITY_NOT_VERIFIED,
    },
    "peak_shaving_thresholds": {
        0: APPLICABLE, 3: APPLICABILITY_NOT_VERIFIED,
        1: APPLICABILITY_NOT_VERIFIED, 2: APPLICABILITY_NOT_VERIFIED,
        4: NOT_APPLICABLE,
    },
}

EVIDENCE_NOTES = (
    "HYD manual V13.2 sections 7.3.1-7.3.8 and 5.11/7.4.3; V1.22/V1.41/V1.43 "
    "Modbus sheets and 2021 PDF.",
    "ARI V120005/01.36 commissioning evidence: Self-use<->Passive transitions, "
    "reactive Q in Self-use/on-grid and six-word Passive Gdes/Blo/Bup writes "
    "readback-verified.",
    "ARI Self-use remote on/off 0x1104/1 was physically commissioned on "
    "2026-12-19 (1→0→1 readback-verified; expected fault 162 RemoteShutdown "
    "while stopped, cleared after restore, grid-connected state 2 restored).",
    "No commissioning evidence establishes AC regulation, feed-in limitation, "
    "remote on/off or Unbalanced Support behavior in Passive or other operating "
    "modes; those cells remain applicability_not_verified and fail closed.",
    "PF/active limits, Unbalanced Support (once rejected 0x04), extended Passive "
    "scheduling and feed-in limitation remain awaiting physical commissioning "
    "where applicable; remote on/off remains explicit-authorization opt-in.",
)


def peak_shaving_mode4_identity_supported(
        *, device_id: Any, firmware: Any,
        protocol_version: Any = None) -> bool:
    """Return whether the exact device/firmware/protocol is reviewed for Mode 4.

    Reviewed identities are ARI ``inverter_home``/V120005/01.36 and Labor
    ``inverter_lab``/V112351/01.08. A missing protocol is accepted only when
    the exact device_id/firmware pair has one reviewed protocol for legacy
    callers; configured execution paths always pass the explicit protocol.
    """
    device = str(device_id or "").strip()
    fw = str(firmware or "").strip()
    expected = PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS.get((device, fw))
    if expected is None:
        return False
    protocol = str(protocol_version or "").strip()
    return protocol == expected or (not protocol and device == ARI_DEVICE_ID)


def peak_shaving_mode4_supported(
        *, device_id: Any, firmware: Any, protocol_version: Any,
        control_enabled: bool = True,
        commissioned_commands: Any = (),
        persistent_configuration_accepted: bool = False,
        decision_reference: Any = "") -> bool:
    """Return whether this exact device may select/restore Mode 4.

    Operating-mode selection and restoration (0, 3, 4) is independent from
    persistent 0x1130/4 threshold modification. It requires a reviewed exact
    device/firmware/protocol identity (ARI V120005/01.36 or Labor
    V112351/01.08), control enabled and the ``operating_mode`` command
    commissioned for that device. Persistent threshold acceptance and the
    ``peak_shaving_thresholds`` command are intentionally not required here;
    the legacy keyword arguments remain accepted for API compatibility.
    """
    try:
        commissioned = tuple(commissioned_commands or ())
    except TypeError:
        commissioned = ()
    return bool(
        control_enabled is True and
        peak_shaving_mode4_identity_supported(
            device_id=device_id, firmware=firmware,
            protocol_version=protocol_version) and
        "operating_mode" in commissioned)


def peak_shaving_threshold_modification_supported(
        *, device_id: Any, firmware: Any, protocol_version: Any,
        control_enabled: bool = True,
        commissioned_commands: Any = (),
        persistent_configuration_accepted: bool = False,
        decision_reference: Any = "") -> bool:
    """Return whether this exact device is configured for 0x1130/4 writes.

    This is deliberately separate from Mode 4 selection/restoration: persistent
    threshold modification requires the reviewed exact identity, control
    enabled, explicit accepted persistent-configuration decision reference and
    the separately commissioned ``peak_shaving_thresholds`` command.
    """
    try:
        commissioned = tuple(commissioned_commands or ())
    except TypeError:
        commissioned = ()
    return bool(
        control_enabled is True and
        peak_shaving_mode4_identity_supported(
            device_id=device_id, firmware=firmware,
            protocol_version=protocol_version) and
        bool(persistent_configuration_accepted) and
        str(decision_reference or "").strip() and
        "peak_shaving_thresholds" in commissioned)


def device_peak_shaving_mode4_supported(device: Any) -> bool:
    if device is None:
        return False
    return peak_shaving_mode4_supported(
        device_id=getattr(device, "id", None),
        firmware=getattr(device, "firmware", None),
        protocol_version=getattr(device, "protocol_version", None),
        control_enabled=bool(getattr(device, "control_enabled", True)),
        commissioned_commands=getattr(device, "control_commissioned_commands", ()),
        persistent_configuration_accepted=bool(getattr(
            device, "control_peak_shaving_persistent_configuration_accepted",
            False)),
        decision_reference=getattr(
            device, "control_peak_shaving_decision_reference", ""))


def device_operating_mode_allowed_values(device: Any) -> tuple[int, ...]:
    return (OPERATING_MODE_PEAK_SHAVING_VALUES
            if device_peak_shaving_mode4_supported(device)
            else OPERATING_MODE_BASE_VALUES)


def mode_label(value: int | None) -> str:
    if value is None:
        return "Unverified"
    item = MODE_BY_VALUE.get(int(value))
    return item["label"] if item else f"Unknown ({value})"


def normalize_mode(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number in MODE_BY_VALUE else None


def mode_cell(matrix: Mapping[str, Mapping[int, str]], key: str,
              mode: int | None) -> str:
    if mode is None:
        return APPLICABILITY_NOT_VERIFIED
    return matrix.get(key, {}).get(int(mode), APPLICABILITY_NOT_VERIFIED)


def function_mode_applicability(function_id: str, mode: Any) -> str:
    return mode_cell(FUNCTION_MODE_APPLICABILITY, function_id,
                     normalize_mode(mode))


def command_mode_applicability(command_id: str, mode: Any) -> str:
    return mode_cell(COMMAND_MODE_APPLICABILITY, command_id,
                     normalize_mode(mode))


def resolve_operating_mode_status(
        applicability: str, command: Mapping[str, Any],
        commissioned: bool) -> tuple[str, list[str]]:
    """Compose mode applicability with implementation/commissioning evidence."""
    reasons: list[str] = []
    if (not command.get("implemented") or
            not command.get("firmware_registered") or
            command.get("status") == "unsupported"):
        reasons.extend(command.get("reasons") or ["unsupported"])
        return UNSUPPORTED, list(dict.fromkeys(reasons))
    if applicability == NOT_APPLICABLE:
        return NOT_APPLICABLE, ["not_applicable_in_current_operating_mode"]
    if applicability == APPLICABILITY_NOT_VERIFIED:
        return APPLICABILITY_NOT_VERIFIED, [
            "operating_mode_applicability_not_verified"]
    if applicability == UNSUPPORTED:
        reasons.extend(command.get("reasons") or [])
        return UNSUPPORTED, list(dict.fromkeys(reasons))
    command_reasons = list(command.get("reasons") or [])
    if not commissioned or command.get("status") != "physically_commissioned":
        reasons.extend(command_reasons)
        if not reasons:
            reasons.append("physical_commissioning_required")
        if any(reason in reasons for reason in (
                "device_not_physically_commissioned",
                "firmware_command_support_unverified",
                "firmware_write_compatibility_unverified",
                "extended_passive_semantics_or_gateway_rule_unverified",
                "function_not_physically_commissioned")) or \
                any(isinstance(reason, str) and (
                    reason.startswith("gateway_") or
                    reason.startswith("deployed_gateway_"))
                    for reason in reasons):
            return AWAITING_PHYSICAL_COMMISSIONING, list(dict.fromkeys(reasons))
        if command.get("status") in ("unsupported", "unavailable"):
            return UNSUPPORTED, list(dict.fromkeys(reasons))
        return AWAITING_PHYSICAL_COMMISSIONING, list(dict.fromkeys(reasons))
    return APPLICABLE, []


def mode_public_map(matrix: Mapping[int, str]) -> dict[str, str]:
    return {str(value): matrix.get(value, APPLICABILITY_NOT_VERIFIED)
            for value in sorted(MODE_BY_VALUE)}


__all__ = [
    "APPLICABLE", "NOT_APPLICABLE", "APPLICABILITY_NOT_VERIFIED",
    "AWAITING_PHYSICAL_COMMISSIONING", "UNSUPPORTED", "STATUS_LABELS",
    "OPERATING_MODES", "MODE_BY_VALUE", "FUNCTION_MODE_APPLICABILITY",
    "COMMAND_MODE_APPLICABILITY", "EVIDENCE_NOTES", "mode_label",
    "normalize_mode", "function_mode_applicability",
    "command_mode_applicability", "resolve_operating_mode_status",
    "mode_public_map",
    "OPERATING_MODE_BASE_VALUES", "PEAK_SHAVING_MODE_VALUE",
    "OPERATING_MODE_PEAK_SHAVING_VALUES",
    "PEAK_SHAVING_MODE4_IDENTITY_PROTOCOLS",
    "PEAK_SHAVING_MODE4_IDENTITIES",
    "peak_shaving_mode4_identity_supported",
    "peak_shaving_mode4_supported",
    "peak_shaving_threshold_modification_supported",
    "device_peak_shaving_mode4_supported",
    "device_operating_mode_allowed_values",
]
