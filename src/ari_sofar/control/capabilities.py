"""Device-independent control capability resolution.

Control availability is resolved per configured inverter from its explicit
control enablement, firmware/protocol profile, register definitions, transport,
persisted capability masks and per-device commissioning.  Nothing in this
module grants physical write authority; it only describes what is implemented,
supported, commissioned and currently reachable for a selected device.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ari_sofar.control.registers import parse_mask_evidence, mask_self_bits_set
from ari_sofar.control.firmware_semantics import (
    firmware_semantics_summary, control_applicability_notes)
from ari_sofar.control.operating_modes import (
    APPLICABLE, COMMAND_MODE_APPLICABILITY, EVIDENCE_NOTES,
    FUNCTION_MODE_APPLICABILITY, OPERATING_MODES,
    OPERATING_MODE_PEAK_SHAVING_VALUES, STATUS_LABELS,
    command_mode_applicability, device_command_mode_applicability,
    device_function_mode_applicability, device_function_mode_qualification,
    device_function_mode_qualifications, device_operating_mode_allowed_values,
    device_peak_shaving_mode4_supported, function_mode_applicability,
    mode_label, mode_public_map, normalize_mode,
    resolve_operating_mode_status,
)


@dataclass(frozen=True)
class CommandDefinition:
    id: str
    label: str
    kind: str
    register_address: int
    width: int
    function_code: int = 16
    allowed_values: tuple[int, ...] = ()
    category: str = "ac_power_regulation"
    mask_name: str | None = None
    mask_address: int | None = None
    implemented: bool = True
    note: str = ""


@dataclass(frozen=True)
class FirmwareProfile:
    id: str
    firmware: str
    protocol_version: str
    implemented_commands: tuple[str, ...]
    command_profile_supported: bool
    firmware_write_verified: bool
    passive_schedule_width: int = 6
    extended_passive_width: int = 10
    note: str = ""


@dataclass(frozen=True)
class PhysicalCommissioningEvidence:
    """Supervised physical command/restoration evidence for one exact scope.

    Evidence is bound to one inverter identity, firmware/protocol, reviewed
    command mechanism and operating mode. A register/readback capability or
    configuration flag alone never creates evidence.
    """
    id: str
    device_id: str
    firmware: str
    protocol_version: str
    operating_modes: tuple[int, ...]
    command_id: str
    function_ids: tuple[str, ...]
    mechanism: str
    verified: bool = True
    restored: bool = True
    verified_at: str | None = None
    restored_at: str | None = None
    verified_words: tuple[int, ...] = ()
    restored_words: tuple[int, ...] = ()
    session_ids: tuple[str, ...] = ()
    electrical_effectiveness_verified: bool = False
    electrical_effectiveness_note: str = ""
    note: str = ""

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "operating_modes": list(self.operating_modes),
            "operating_mode_labels": [mode_label(value)
                                      for value in self.operating_modes],
            "command_id": self.command_id,
            "function_ids": list(self.function_ids),
            "mechanism": self.mechanism,
            "physical_command_verified": self.verified,
            "restoration_verified": self.restored,
            "electrical_effectiveness_verified": (
                self.electrical_effectiveness_verified),
            "electrical_effectiveness_note": (
                self.electrical_effectiveness_note),
            "verified_at": self.verified_at,
            "restored_at": self.restored_at,
            "verified_words": list(self.verified_words),
            "restored_words": list(self.restored_words),
            "session_ids": list(self.session_ids),
            "note": self.note,
        }


# Firmware/protocol-specific supported command profiles.  These entries define
# which reviewed command families are implemented for each exact firmware
# identity; they do not grant operator commissioning or inherit physical
# commissioning evidence.  Operator enablement and commissioned commands are
# configured independently per inverter in device configuration.
ARI_FIRMWARE_PROFILE = FirmwareProfile(
    id="hyd_g3_v120005_0136",
    firmware="V120005",
    protocol_version="01.36",
    implemented_commands=(
        "operating_mode", "passive_schedule", "unbalanced_support",
        "remote_power_block", "passive_schedule_extended", "feed_in_limit",
        "remote_on_off", "peak_shaving_thresholds",
    ),
    command_profile_supported=True,
    firmware_write_verified=True,
    passive_schedule_width=6,
    extended_passive_width=10,
    note=("Reviewed V120005/01.36 firmware command profile. Availability "
          "requires explicit per-device operator commissioning and a verified "
          "write transport; physical commissioning evidence remains bound to "
          "the exact device identity in CONTROL_COMMISSIONING_EVIDENCE. "
          "Feed-in limitation and Self-use remote on/off are explicit-"
          "authorization opt-ins; ARI Passive power-factor and qualified "
          "experimental Passive feed-in evidence are bound to the exact "
          "identity/mode. Extended ten-word Passive scheduling is unsupported/"
          "withheld for the installed profiles; Unbalanced Support remains "
          "blocked pending exception-0x04 resolution and commissioning."),
)

# V112351/01.08 firmware-specific command support.  It implements the reviewed
# command families for this firmware/protocol profile, but does not inherit
# ARI physical commissioning evidence or assume identical register behaviour.
LABOR_FIRMWARE_PROFILE = FirmwareProfile(
    id="hyd_g3_v112351_0108",
    firmware="V112351",
    protocol_version="01.08",
    implemented_commands=(
        "operating_mode", "passive_schedule", "unbalanced_support",
        "remote_power_block", "passive_schedule_extended", "feed_in_limit",
        "remote_on_off", "peak_shaving_thresholds",
    ),
    command_profile_supported=True,
    firmware_write_verified=False,
    passive_schedule_width=6,
    extended_passive_width=10,
    note=("V112351/01.08 firmware command profile supports the reviewed FC16 "
          "command families. Availability requires explicit per-device "
          "operator commissioning and a verified write transport. No ARI "
          "physical commissioning evidence is inherited; register behavior "
          "remains firmware-specific and every first physical use is subject "
          "to the existing authorization, preflight, readback, restoration and "
          "electrical protections. Extended ten-word Passive scheduling is "
          "unsupported/withheld for the installed profiles and Unbalanced "
          "Support remains blocked pending exception-0x04 resolution."),
)

GENERIC_FIRMWARE_PROFILE = FirmwareProfile(
    id="unverified",
    firmware="",
    protocol_version="",
    implemented_commands=(),
    command_profile_supported=False,
    firmware_write_verified=False,
    note=("No firmware/protocol-specific command profile is verified for this "
          "configured firmware/protocol; commands remain unsupported and "
          "fail-closed regardless of per-device configuration."),
)

FIRMWARE_PROFILES = {
    (ARI_FIRMWARE_PROFILE.firmware, ARI_FIRMWARE_PROFILE.protocol_version):
        ARI_FIRMWARE_PROFILE,
    (LABOR_FIRMWARE_PROFILE.firmware, LABOR_FIRMWARE_PROFILE.protocol_version):
        LABOR_FIRMWARE_PROFILE,
}

# Supervised physical commissioning evidence. Each record is tied to one exact
# device/firmware/protocol, operating mode and command mechanism; it never
# authorizes a write by itself.
CONTROL_COMMISSIONING_EVIDENCE = (
    PhysicalCommissioningEvidence(
        id="ari-operating-mode-0x1110",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0, 3), command_id="operating_mode",
        function_ids=("self_use_mode", "passive_mode"),
        mechanism="fc16_0x1110_1_self_use_passive",
        note=("Earlier supervised ARI mode 0<->3 transitions and exact inverse "
              "restoration were readback-verified."),
    ),
    PhysicalCommissioningEvidence(
        id="ari-passive-schedule-0x1187_6",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(3,), command_id="passive_schedule",
        function_ids=("gdes", "blo", "bup"),
        mechanism="fc16_0x1187_6_passive",
        note=("Earlier supervised ARI six-word Passive schedule writes and "
              "ordered exact restoration were readback-verified."),
    ),
    PhysicalCommissioningEvidence(
        id="ari-reactive-q-0x1105_5",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0,), command_id="remote_power_block",
        function_ids=("reactive_power_target",),
        mechanism="fc16_0x1105_5_reactive_q",
        note=("Earlier supervised ARI reactive-Q test inside the five-word "
              "block and exact inverse restoration were readback-verified."),
    ),
    PhysicalCommissioningEvidence(
        id="ari-power-factor-0x1105_5-2026-12-18",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0,), command_id="remote_power_block",
        function_ids=("power_factor_target",),
        mechanism="fc16_0x1105_5_power_factor",
        verified_at="2026-12-18T17:13:22.687412+00:00",
        restored_at="2026-12-18T17:14:37.813429+00:00",
        verified_words=(6, 1000, 1000, 0, 98),
        restored_words=(0, 1000, 1000, 0, 100),
        session_ids=("bc19d742-cf65-4bf2-8868-fbd76ebf578a",),
        note="Supervised ARI Self-use PF 0.98 (0x1105/5) apply + exact restore.",
    ),
    PhysicalCommissioningEvidence(
        id="ari-active-output-limit-0x1105_5-2026-12-18",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0,), command_id="remote_power_block",
        function_ids=("active_output_limit",),
        mechanism="fc16_0x1105_5_active_output_limit",
        verified_at="2026-12-18T17:15:27.926749+00:00",
        restored_at="2026-12-18T17:16:14.128061+00:00",
        verified_words=(1, 900, 1000, 0, 100),
        restored_words=(0, 1000, 1000, 0, 100),
        session_ids=("fb7b756b-3b5a-43eb-b49e-802b24820d5e",),
        note="Supervised ARI Self-use active output limit 90% apply + exact restore.",
    ),
    PhysicalCommissioningEvidence(
        id="ari-active-input-limit-0x1105_5-2026-12-18",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0,), command_id="remote_power_block",
        function_ids=("active_input_limit",),
        mechanism="fc16_0x1105_5_active_input_limit",
        verified_at="2026-12-18T17:16:38.259655+00:00",
        restored_at="2026-12-18T17:17:05.649883+00:00",
        verified_words=(1, 1000, 900, 0, 100),
        restored_words=(0, 1000, 1000, 0, 100),
        session_ids=("4291b2dd-a7ff-4b7c-8443-46ad5f4a1752",),
        note="Supervised ARI Self-use active input limit 90% apply + exact restore.",
    ),
    PhysicalCommissioningEvidence(
        id="ari-feed-in-limit-0x1023_2-2026-12-18",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0,), command_id="feed_in_limit",
        function_ids=("feed_in_limit",),
        mechanism="fc16_0x1023_2_feed_in_limit",
        verified_at="2026-12-18T17:18:30.172581+00:00",
        restored_at="2026-12-18T17:19:03.219576+00:00",
        verified_words=(1, 1),
        restored_words=(0, 0),
        session_ids=("54678d5a-5fa8-49af-a23b-371e6b45b0d2",),
        note="Supervised ARI Self-use feed-in mode 1 / 100 W apply + exact restore.",
    ),
    PhysicalCommissioningEvidence(
        id="ari-remote-on-off-0x1104_1-2026-12-19",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(0,), command_id="remote_on_off",
        function_ids=("remote_on_off",),
        mechanism="fc16_0x1104_1_remote_on_off",
        verified_at="2026-12-19T08:25:56.074456+00:00",
        restored_at="2026-12-19T08:26:43.058543+00:00",
        verified_words=(0,),
        restored_words=(1,),
        session_ids=("90fd69d8-8db6-4225-b5bb-5f31e8318bfa",),
        note=("Supervised ARI Self-use 0x1104/1 FC16 1→0→1 apply and exact "
              "restore with acknowledged writes and immediate FC03 readbacks "
              "[0] then [1]; RS485 remained available during the stopped "
              "interval, fault 162 RemoteShutdown appeared only while stopped "
              "and cleared after restore, and operating state returned to "
              "grid-connected code 2. Operational stop/start only, not "
              "electrical isolation; other modes remain fail-closed."),
    ),
    PhysicalCommissioningEvidence(
        id="ari-power-factor-0x1105_5-passive-2026-12-30",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(3,), command_id="remote_power_block",
        function_ids=("power_factor_target",),
        mechanism="fc16_0x1105_5_power_factor_passive",
        verified_at="2026-12-30T20:50:29.125909+00:00",
        restored_at="2026-12-30T20:53:16.228002+00:00",
        verified_words=(6, 1000, 1000, 0, 95),
        restored_words=(0, 1000, 1000, 0, 100),
        electrical_effectiveness_verified=True,
        electrical_effectiveness_note=(
            "Controller action record: Passive mode-3 PF 0.95 command/readback "
            "verified, +20 var observed on inverter AC, then exact original "
            "restored. Independent electrical metering/settling remains "
            "research subject."),
        note=("Supervised EMS controller ARI Passive (mode 3) power-factor "
              "target 0.95: 0x1105/5 [6,1000,1000,0,95] command/readback "
              "verified, +20 var observed on inverter AC, exact original "
              "[0,1000,1000,0,100] restored. Device/firmware/mode-specific "
              "evidence; not inherited by Labor."),
    ),
    PhysicalCommissioningEvidence(
        id="ari-feed-in-limit-0x1023_2-passive-2026-12-30",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(3,), command_id="feed_in_limit",
        function_ids=("feed_in_limit",),
        mechanism="fc16_0x1023_2_feed_in_limit_passive",
        verified_at="2026-12-30T20:12:46.642644+00:00",
        restored_at="2026-12-30T20:17:22.815273+00:00",
        verified_words=(1, 1),
        restored_words=(0, 0),
        electrical_effectiveness_verified=False,
        electrical_effectiveness_note=(
            "No energy-flow change was observed during the tested Passive-mode "
            "interval. Command/readback/restore acceptance is not proof of "
            "effective curtailment; electrical effectiveness remains "
            "unverified and this remains an explicitly qualified experimental "
            "capability."),
        note=("Supervised EMS controller ARI Passive (mode 3) feed-in limit "
              "[1,1] (mode 1 / 100 W): FC16 accepted, immediate FC03 readback "
              "verified, exact original [0,0] restored; electrical "
              "effectiveness unverified (no energy-flow change observed)."),
    ),
    PhysicalCommissioningEvidence(
        id="ari-operating-mode-0x1110-mode4-2026-12-30",
        device_id="inverter_home", firmware="V120005", protocol_version="01.36",
        operating_modes=(3, 4), command_id="operating_mode",
        function_ids=(),
        mechanism="fc16_0x1110_1_mode4_set_restore",
        verified_at="2026-12-30T21:23:29.775570+00:00",
        restored_at="2026-12-30T21:26:54.893761+00:00",
        verified_words=(4,),
        restored_words=(3,),
        electrical_effectiveness_note=(
            "Mode transition/readback and on-site observation verified; "
            "Peak Shaving electrical response was not load-tested and remains "
            "untested."),
        note=("Supervised EMS controller ARI Passive (mode 3) -> Peak Shaving "
              "(mode 4) transition: 0x1110/1 FC16 set/readback verified, "
              "observed on site, restored to Passive mode 3; six-word Passive "
              "schedule and 0x1130/4 thresholds unchanged. Peak Shaving "
              "electrical effect untested."),
    ),
)


COMMAND_DEFINITIONS = (
    CommandDefinition(
        id="operating_mode",
        label="Self-use / Passive / Peak Shaving operating mode",
        kind="operating_mode",
        register_address=0x1110, width=1, allowed_values=(0, 3, 4),
        category="operating_mode_selection",
        mask_name="remote1_mask", mask_address=0x1100,
        note=("Single-word FC16 mode selection; Self-use 0 and Passive 3 "
              "globally, with Mode 4 only for an explicitly configured/"
              "commissioned reviewed identity (ARI V120005/01.36 or Labor "
              "V112351/01.08) and explicit session authorization.")),
    CommandDefinition(
        id="passive_schedule",
        label="Gdes / Blo / Bup Passive scheduling",
        kind="passive_schedule",
        register_address=0x1187, width=6,
        category="passive_scheduling",
        mask_name="remote3_mask", mask_address=0x1180,
        note="Six-word FC16 Gdes/Blo/Bup block."),
    CommandDefinition(
        id="unbalanced_support",
        label="Unbalanced Support",
        kind="unbalanced_support",
        register_address=0x1038, width=1, allowed_values=(0, 1),
        category="ac_power_regulation",
        mask_name="config_basic_mask", mask_address=0x1000,
        note="Single-word FC16 per-phase support toggle."),
    CommandDefinition(
        id="remote_power_block",
        label=("Reactive power target / power factor target / "
               "active output limit / active input limit"),
        kind="remote_power_block",
        register_address=0x1105, width=5,
        category="ac_power_regulation",
        mask_name="remote1_mask", mask_address=0x1100,
        note=("Contiguous five-word FC16 0x1105/5 block covering flags, "
              "active export/import limits, reactive-Q and PF targets.")),
    CommandDefinition(
        id="passive_schedule_extended",
        label="Extended Passive scheduling (0x1187/10)",
        kind="passive_schedule_extended",
        register_address=0x1187, width=10,
        category="passive_scheduling",
        mask_name="remote3_mask", mask_address=0x1180,
        implemented=True,
        note=("Ten-word 0x118D/0x118F extension remains gated by unresolved "
              "sign/scope semantics and explicit gateway rule verification.")),
    CommandDefinition(
        id="feed_in_limit",
        label="Feed-in limitation mode / power limit (0x1023/2)",
        kind="feed_in_limit",
        register_address=0x1023, width=2,
        category="ac_power_regulation",
        mask_name="config_basic_mask", mask_address=0x1000,
        implemented=True,
        note=("Exact two-word FC16 0x1023/2 block implemented behind explicit "
              "feed_in_limit authorization and verified deployed gateway rule; "
              "physically command/readback verified on ARI V120005/01.36 "
              "without inheriting that evidence to other devices/firmware. Only "
              "reviewed modes 0 disabled and 1 default feed-in/anti-backflow "
              "are available; unresolved modes 2/3 are not offered. "
              "Non-negative multiples of 100 W within signed-safe raw "
              "0..32767.")),
    CommandDefinition(
        id="remote_on_off",
        label="Remote on/off control (0x1104/1)",
        kind="remote_on_off",
        register_address=0x1104, width=1, allowed_values=(0, 1),
        category="ac_power_regulation",
        mask_name="remote1_mask", mask_address=0x1100,
        implemented=True,
        note=("Single-word FC16 0x1104 {0 power off, 1 power on} implemented "
              "behind explicit remote_on_off opt-in and exact gateway rule. "
              "Physically command/readback verified on ARI V120005/01.36 in "
              "Self-use on 2026-12-19 (1→0→1, immediate readbacks, expected "
              "fault 162 RemoteShutdown while stopped, clear after restore and "
              "return to grid-connected state 2); that physical evidence is "
              "not inherited by other devices/firmware, and unsupported modes "
              "and protections remain fail-closed. V1.22 write note address "
              "0x10A5 is an apparent typo. This is an operational stop/start "
              "control, never electrical isolation.")),
    CommandDefinition(
        id="peak_shaving_thresholds",
        label="Peak Shaving thresholds (0x1130/4)",
        kind="peak_shaving_thresholds",
        register_address=0x1130, width=4,
        category="ac_power_regulation",
        mask_name="remote1_mask", mask_address=0x1100,
        implemented=True,
        note=("Declarative Peak Shaving group: one atomic four-word FC16 "
              "0x1130/4 block of two high-word-first U32 threshold fields in W. "
              "Manufacturer-safe range 100..65535 W (not the firmware internal "
              "655000 bound). Direction reconciled: 0x1130 grid import/purchase "
              "(battery discharge) and 0x1132 grid export/sell (battery charge). "
              "Thresholds persist in NVM, and mode 0 does not clear them; "
              "observed ARI/Labor [0,0,0,0] is not exactly restorable under the "
              "documented handler. Configure thresholds in verified Self-use "
              "before activating mode 4. Device-specific classification-B "
              "persistent configuration and supervised Mode 4 activation are "
              "implemented for reviewed ARI V120005/01.36 and Labor "
              "V112351/01.08 identities behind explicit per-device acceptance, "
              "session authorization and exact gateway rules; no deployment "
              "occurs by this software.")),
)

COMMAND_BY_ID = {item.id: item for item in COMMAND_DEFINITIONS}

FUNCTION_COMMANDS = (
    {"id": "self_use_mode", "label": "Self-use operating mode", "command_id": "operating_mode"},
    {"id": "passive_mode", "label": "Passive operating mode", "command_id": "operating_mode"},
    {"id": "gdes", "label": "Gdes Passive target", "command_id": "passive_schedule"},
    {"id": "blo", "label": "Blo Passive lower battery bound", "command_id": "passive_schedule"},
    {"id": "bup", "label": "Bup Passive upper battery bound", "command_id": "passive_schedule"},
    {"id": "reactive_power_target", "label": "Reactive power target", "command_id": "remote_power_block"},
    {"id": "power_factor_target", "label": "Power factor target", "command_id": "remote_power_block"},
    {"id": "active_output_limit", "label": "Active output limit", "command_id": "remote_power_block"},
    {"id": "active_input_limit", "label": "Active input limit", "command_id": "remote_power_block"},
    {"id": "extended_passive_schedule", "label": "Extended Passive scheduling", "command_id": "passive_schedule_extended"},
    {"id": "unbalanced_support", "label": "Unbalanced Support", "command_id": "unbalanced_support"},
    {"id": "feed_in_limit", "label": "Feed-in limitation", "command_id": "feed_in_limit"},
    {"id": "remote_on_off", "label": "Remote on/off control", "command_id": "remote_on_off"},
    {"id": "peak_shaving_thresholds", "label": "Peak Shaving thresholds", "command_id": "peak_shaving_thresholds"},
)


def resolve_firmware_profile(device) -> FirmwareProfile:
    firmware = str(getattr(device, "firmware", "") or "").strip()
    protocol = str(getattr(device, "protocol_version", "") or "").strip()
    if not protocol and firmware == "V120005":
        protocol = "01.36"
    profile = FIRMWARE_PROFILES.get((firmware, protocol))
    if profile is not None:
        return profile
    # A firmware string alone can identify a profile only when configured
    # protocol matches; otherwise fail closed to the generic unverified profile.
    if firmware:
        matches = [item for item in FIRMWARE_PROFILES.values()
                   if item.firmware == firmware]
        if len(matches) == 1 and not protocol:
            return matches[0]
    return FirmwareProfile(
        id=GENERIC_FIRMWARE_PROFILE.id,
        firmware=firmware,
        protocol_version=protocol,
        implemented_commands=GENERIC_FIRMWARE_PROFILE.implemented_commands,
        command_profile_supported=False,
        firmware_write_verified=False,
        note=GENERIC_FIRMWARE_PROFILE.note,
    )


def _mask_support(evidence: Mapping[str, Any] | None, definition: CommandDefinition):
    if not isinstance(evidence, Mapping) or definition.mask_name is None:
        return None
    caps = evidence.get("capability_evidence") or {}
    record = caps.get(definition.mask_name)
    if record is None:
        config = evidence.get("configuration_readback") or {}
        record = config.get(definition.mask_name)
    if record is None:
        return None
    raw = record.get("words") if isinstance(record, Mapping) and "words" in record else record
    words = parse_mask_evidence(raw)
    if not isinstance(words, (list, tuple)) or len(words) != 4:
        return None
    if not mask_self_bits_set(words):
        return False
    if definition.mask_address is None:
        return None
    value = sum(int(word) << (16 * (3 - index))
                for index, word in enumerate(words))
    offset = definition.register_address - definition.mask_address
    if offset < 0 or offset + definition.width > 64:
        return False
    bits = (value >> offset) & ((1 << definition.width) - 1)
    return bits == ((1 << definition.width) - 1)


def _physical_remote_interface(device):
    if str(getattr(device, "transport", "") or "") != "shared_snapshot":
        return None
    interfaces = getattr(device, "interfaces", ()) or ()
    candidates = []
    for item in interfaces:
        if getattr(item, "transport", None) != "remote_rtu" or \
                not bool(getattr(item, "enabled", True)):
            continue
        port = getattr(item, "port", None)
        if not str(getattr(item, "address", "") or "").strip() or \
                isinstance(port, bool) or not isinstance(port, int) or \
                not 1 <= port <= 65535 or \
                not str(getattr(item, "gateway_channel", "") or "").strip():
            continue
        candidates.append(item)
    if len(candidates) == 1:
        return candidates[0]
    return None


def _transport_capability(device, profile: FirmwareProfile | None = None) -> dict[str, Any]:
    transport = str(getattr(device, "transport", "") or "")
    gateway_channel = str(getattr(device, "gateway_channel", "") or "")
    if transport == "shared_snapshot":
        remote = _physical_remote_interface(device)
        if remote is None or not str(getattr(remote, "gateway_channel", "") or "").strip():
            return {
                "available": False,
                "transport": "shared_snapshot",
                "status": "unavailable",
                "reason": "no_active_control_transport",
                "detail": "shared_snapshot_remote_rtu_control_target_missing",
                "requirements": [
                    "configured enabled remote_rtu interface on the same device "
                    "for coordinated manual write handover",
                    "local acquisition ownership lease handover API",
                ],
            }
        return {
            "available": True,
            "transport": "shared_snapshot",
            "physical_transport": "remote_rtu",
            "gateway_channel": str(getattr(remote, "gateway_channel", "") or ""),
            "status": "verified_transport_path_via_shared_acquisition",
            "reason": None,
            "requirements": [],
            "handover": "coordinated local acquisition ownership lease",
        }
    if transport == "remote_rtu":
        if not gateway_channel:
            return {
                "available": False,
                "transport": transport,
                "status": "unavailable",
                "reason": "remote_rtu_gateway_channel_missing",
                "requirements": [
                    "active remote_rtu interface with an explicit gateway_channel",
                    "existing gateway read channel on the exact serial path",
                    "separate owner-only gateway command token and command rules",
                ],
            }
        return {
            "available": True,
            "transport": transport,
            "gateway_channel": gateway_channel,
            "status": "verified_transport_path",
            "reason": None,
            "requirements": [],
        }
    if transport == "solarman_v5":
        return {
            "available": False,
            "transport": transport,
            "status": "unavailable",
            "reason": "solarman_v5_read_only_no_verified_physical_write_path",
            "requirements": [
                "dedicated RS485 connection to the inverter (or parallel bus tap with reviewed isolation)",
                "RS485-to-USB adapter on a gateway host with exact /dev/serial/by-id path",
                "authenticated gateway channel for this inverter with reviewed read/command rules",
                "separate owner-only command token and per-device authorization template",
                "fresh firmware/protocol write verification and explicit per-device commissioning",
            ],
        }
    if transport == "modbus_rtu":
        return {
            "available": False,
            "transport": transport,
            "status": "unavailable",
            "reason": "local_modbus_rtu_physical_command_gateway_not_implemented",
            "requirements": [
                "use the single-owner authenticated remote_rtu gateway path",
                "or explicitly commission a local single-owner control path before enabling",
            ],
        }
    return {
        "available": False,
        "transport": transport or "none",
        "status": "unavailable",
        "reason": "no_active_control_transport",
        "requirements": [
            "configure an active verified remote_rtu control transport",
            "or an active shared_snapshot interface with a configured remote_rtu "
            "handover target and coordination API",
        ],
    }


def _command_applicability_map(
        command_id: str, *, device_id: Any = None, firmware: Any = None,
        protocol_version: Any = None) -> dict[str, str]:
    return {
        str(value): device_command_mode_applicability(
            command_id, value, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version)
        for value in (0, 1, 2, 3, 4)
    }


def _function_applicability_map(
        function_id: str, *, device_id: Any = None, firmware: Any = None,
        protocol_version: Any = None) -> dict[str, str]:
    return {
        str(value): device_function_mode_applicability(
            function_id, value, device_id=device_id, firmware=firmware,
            protocol_version=protocol_version)
        for value in (0, 1, 2, 3, 4)
    }


def _device_commissioning_evidence(
        device, profile: FirmwareProfile) -> list[PhysicalCommissioningEvidence]:
    device_id = getattr(device, "id", None)
    firmware = str(getattr(device, "firmware", "") or profile.firmware).strip()
    protocol = str(getattr(device, "protocol_version", "") or
                   profile.protocol_version).strip()
    return [
        item for item in CONTROL_COMMISSIONING_EVIDENCE
        if item.device_id == str(device_id or "") and
        item.firmware == firmware and item.protocol_version == protocol
    ]


def _evidence_in_mode(item: PhysicalCommissioningEvidence,
                      current_mode: int | None) -> bool:
    return current_mode is None or int(current_mode) in item.operating_modes


def _evidence_summary(items: list[PhysicalCommissioningEvidence],
                      current_mode: int | None) -> list[dict[str, Any]]:
    return [item.public_dict() for item in items
            if _evidence_in_mode(item, current_mode)]


def resolve_control_capabilities(device, evidence: Mapping[str, Any] | None = None,
                                 *, extended_available: bool | None = None,
                                 current_operating_mode: Any = None,
                                 gateway_commands: Mapping[str, Mapping[str, Any]] | None = None,
                                 active_authorization_kinds: Any = None
                                 ) -> dict[str, Any]:
    """Return a complete per-device capability matrix (never grants writes).

    Capability dimensions are intentionally separate: software implementation,
    firmware registration, deployed gateway rule availability, operating-mode
    applicability, physical commissioning and active operator authorization.
    """
    authorized_kinds = set()
    if isinstance(active_authorization_kinds, Mapping):
        authorized_kinds = {key for key, value in active_authorization_kinds.items()
                            if value}
    elif isinstance(active_authorization_kinds, (set, frozenset, list, tuple)):
        authorized_kinds = set(active_authorization_kinds)
    profile = resolve_firmware_profile(device)
    identity_device_id = getattr(device, "id", None)
    identity_firmware = str(
        getattr(device, "firmware", "") or profile.firmware).strip()
    identity_protocol = str(
        getattr(device, "protocol_version", "") or
        profile.protocol_version).strip()
    current_mode = normalize_mode(current_operating_mode)
    peak_shaving_mode4 = device_peak_shaving_mode4_supported(device)
    device_mode_values = device_operating_mode_allowed_values(device)
    transport = _transport_capability(device, profile)
    control_enabled = bool(getattr(device, "control_enabled", True))
    raw_explicit = getattr(device, "control_commissioned_commands", None)
    explicit = None if raw_explicit is None else tuple(raw_explicit)
    # Commissioning is independently operator-configured per device.  No
    # firmware profile or installation identity implicitly commissions a
    # device; an explicit empty list disables all physical command scopes.
    commissioned_ids = tuple(explicit) if explicit is not None else ()
    disabled_reason = str(getattr(device, "control_disabled_reason", "") or "").strip()
    device_evidence = _device_commissioning_evidence(device, profile)
    firmware_semantics = firmware_semantics_summary(device)
    firmware_control_notes = (
        firmware_semantics.get("control_applicability", {}).get("notes") or {})

    commands = []
    for definition in COMMAND_DEFINITIONS:
        registered = definition.id in profile.implemented_commands
        mask = _mask_support(evidence, definition)
        firmware_supported = bool(registered and profile.command_profile_supported)
        commissioned = bool(control_enabled and registered and
                            definition.id in commissioned_ids)
        if definition.id == "passive_schedule_extended":
            if extended_available is False:
                commissioned = False
            elif extended_available is True and explicit is not None:
                commissioned = bool(control_enabled and registered and
                                    definition.id in explicit)
        command_evidence = [
            item for item in device_evidence
            if item.command_id == definition.id]
        mode_command_evidence = [
            item for item in command_evidence
            if _evidence_in_mode(item, current_mode)]
        physical_command_verified = bool(
            commissioned and any(item.verified
                                 for item in mode_command_evidence))
        restoration_verified = bool(
            commissioned and physical_command_verified and
            any(item.restored for item in mode_command_evidence))
        command_functions = [
            entry["id"] for entry in FUNCTION_COMMANDS
            if entry["command_id"] == definition.id]
        verified_functions_for_command = [
            function_id
            for function_id in command_functions
            if any(function_id in item.function_ids and item.verified
                   for item in mode_command_evidence)]
        gateway_info = ((gateway_commands or {}).get(definition.id)
                        if isinstance(gateway_commands, Mapping) else None)
        if isinstance(gateway_info, Mapping):
            raw_gateway_available = gateway_info.get("available")
            gateway_available: bool | None = (
                raw_gateway_available
                if isinstance(raw_gateway_available, bool) else
                (False if raw_gateway_available is False else None))
            gateway_status = str(gateway_info.get("status") or (
                "verified_supported" if gateway_available else "unavailable"))
            gateway_reason = gateway_info.get("reason")
            gateway_observed_at = gateway_info.get("observed_at")
            gateway_rule = gateway_info.get("gateway_rule")
        else:
            gateway_available = None
            gateway_status = "not_verified"
            gateway_reason = "deployed_gateway_command_rule_not_verified"
            gateway_observed_at = None
            gateway_rule = None
        if definition.id in ("feed_in_limit", "remote_on_off",
                             "peak_shaving_thresholds") and \
                gateway_available is not True:
            gateway_available = False
        reasons: list[str] = []
        if not definition.implemented:
            status = "unsupported"
            reasons.append("command_not_implemented_for_physical_execution")
        elif not registered:
            status = "unsupported"
            reasons.append("firmware_profile_does_not_define_command")
        elif not firmware_supported:
            status = "unsupported"
            reasons.append("firmware_command_support_unverified")
        elif not control_enabled:
            status = "unavailable"
            reasons.append(disabled_reason or "control_disabled_for_device")
        elif not transport["available"]:
            status = "unavailable"
            reasons.append(transport["reason"])
        elif mask is False:
            status = "unsupported"
            reasons.append("capability_mask_declares_register_unsupported")
        elif definition.id == "passive_schedule_extended" and \
                extended_available is not True:
            status = "unsupported"
            reasons.append(
                "extended_passive_unsupported_or_withheld_installed_profiles")
            reasons.append("extended_passive_semantics_or_gateway_rule_unverified")
        elif gateway_available is False or (
                definition.id in ("feed_in_limit", "remote_on_off",
                                  "peak_shaving_thresholds") and
                gateway_available is not True):
            status = "unavailable"
            reasons.append(gateway_reason or "gateway_capability_unavailable")
        elif not commissioned:
            status = "unavailable"
            reasons.append("device_not_physically_commissioned")
        else:
            status = "physically_commissioned"
        if definition.id == "unbalanced_support" and status == "unavailable":
            reasons.append("not_physically_commissioned_physical_write_rejected_exception_0x04")
        if mask is None:
            mask_status = "unknown"
        elif mask:
            mask_status = "declared_supported"
        else:
            mask_status = "declared_unsupported"
        allowed_values = list(
            device_mode_values
            if definition.id == "operating_mode"
            else definition.allowed_values)
        commands.append({
            "id": definition.id,
            "label": definition.label,
            "kind": definition.kind,
            "category": definition.category,
            "register_address": definition.register_address,
            "register_hex": f"0x{definition.register_address:04X}",
            "width": definition.width,
            "function_code": definition.function_code,
            "allowed_values": allowed_values,
            "implemented": bool(definition.implemented),
            "software_implemented": bool(definition.implemented),
            "firmware_registered": bool(registered),
            "firmware_write_verified": bool(profile.firmware_write_verified),
            "firmware_supported": firmware_supported,
            "transport_supported": bool(transport["available"]),
            "capability_mask": mask_status,
            "gateway_capability_available": gateway_available,
            "gateway_capability_status": gateway_status,
            "gateway_capability_reason": gateway_reason,
            "gateway_capability_observed_at": gateway_observed_at,
            "gateway_rule": gateway_rule,
            "commissioned": commissioned,
            "physical_commissioning_completed": bool(commissioned),
            "physical_commissioning_status": status,
            "physical_command_verified": physical_command_verified,
            "restoration_verified": restoration_verified,
            "restoration_verification_status": (
                "verified_exact_original_readback" if restoration_verified
                else "not_physically_verified"),
            "active_authorization_available": bool(definition.id in authorized_kinds),
            "available": status == "physically_commissioned",
            "status": status,
            "reasons": reasons,
            "note": definition.note,
            "commissioning_evidence": _evidence_summary(
                command_evidence, current_mode),
            "commissioned_in_operating_modes": sorted({
                mode for item in command_evidence if item.verified
                for mode in item.operating_modes}),
            "commissioning_mechanisms": sorted({
                item.mechanism for item in command_evidence}),
            "commissioned_functions": verified_functions_for_command,
            "not_physically_commissioned_functions": [
                function_id for function_id in command_functions
                if function_id not in verified_functions_for_command],
            "firmware_notes": {
                key: firmware_control_notes[key]
                for key in dict.fromkeys([definition.id, *command_functions])
                if key in firmware_control_notes},
        })

    for command in commands:
        applicability_map = _command_applicability_map(
            command["id"], device_id=identity_device_id,
            firmware=identity_firmware, protocol_version=identity_protocol)
        if command["id"] == "operating_mode" and peak_shaving_mode4:
            # Only an explicitly configured/commissioned reviewed identity may
            # use mode 4; all other commands/devices retain the legacy matrix.
            applicability_map = {
                **applicability_map, "4": APPLICABLE}
        current_cell = (APPLICABLE
                        if command["id"] == "operating_mode" and
                        peak_shaving_mode4 and current_mode == 4 else
                        device_command_mode_applicability(
                            command["id"], current_mode,
                            device_id=identity_device_id,
                            firmware=identity_firmware,
                            protocol_version=identity_protocol))
        mode_status, mode_reasons = resolve_operating_mode_status(
            current_cell, command, bool(command["commissioned"]))
        command.update({
            "mode_applicability": applicability_map,
            "current_mode_applicability": current_cell,
            "operating_mode_applicability_verified": current_cell == APPLICABLE,
            "operating_mode_status": mode_status,
            "operating_mode_status_label": STATUS_LABELS[mode_status],
            "operating_mode_reasons": mode_reasons,
            "applicable_in_current_mode": mode_status == "applicable",
        })

    by_command = {item["id"]: item for item in commands}
    functions = []
    for item in FUNCTION_COMMANDS:
        command = by_command[item["command_id"]]
        function_commissioned = command["commissioned"]
        function_status = command["status"]
        function_reasons = list(command["reasons"])
        function_evidence = [
            record for record in device_evidence
            if item["id"] in record.function_ids]
        mode_function_evidence = [
            record for record in function_evidence
            if _evidence_in_mode(record, current_mode)]
        function_physical_verified = bool(
            function_commissioned and any(
                record.verified for record in mode_function_evidence))
        function_restoration_verified = bool(
            function_physical_verified and any(
                record.restored for record in mode_function_evidence))
        mode_cell_value = device_function_mode_applicability(
            item["id"], current_mode, device_id=identity_device_id,
            firmware=identity_firmware, protocol_version=identity_protocol)
        mode_qualification = device_function_mode_qualification(
            item["id"], current_mode, device_id=identity_device_id,
            firmware=identity_firmware, protocol_version=identity_protocol)
        mode_qualifications = device_function_mode_qualifications(
            item["id"], device_id=identity_device_id,
            firmware=identity_firmware, protocol_version=identity_protocol)
        mode_status, mode_reasons = resolve_operating_mode_status(
            mode_cell_value, command, function_commissioned)
        functions.append({
            **item,
            "implemented": command["implemented"],
            "software_implemented": command["software_implemented"],
            "gateway_capability_available": command["gateway_capability_available"],
            "gateway_capability_status": command["gateway_capability_status"],
            "gateway_capability_reason": command["gateway_capability_reason"],
            "gateway_capability_observed_at": command["gateway_capability_observed_at"],
            "gateway_rule": command["gateway_rule"],
            "physical_commissioning_completed": bool(function_commissioned),
            "physical_commissioning_status": function_status,
            "physical_command_verified": function_physical_verified,
            "restoration_verified": function_restoration_verified,
            "restoration_verification_status": (
                "verified_exact_original_readback" if function_restoration_verified
                else "not_physically_verified"),
            "active_authorization_available": command["active_authorization_available"],
            "commissioned": function_commissioned,
            "available": bool(command["available"] and function_commissioned),
            "status": function_status,
            "reasons": function_reasons,
            "register_address": command["register_address"],
            "register_hex": command["register_hex"],
            "width": command["width"],
            "mode_applicability": _function_applicability_map(
                item["id"], device_id=identity_device_id,
                firmware=identity_firmware,
                protocol_version=identity_protocol),
            "current_mode_applicability": mode_cell_value,
            "operating_mode_applicability_verified": mode_cell_value == APPLICABLE,
            "operating_mode_qualification": mode_qualification,
            "operating_mode_qualifications": mode_qualifications,
            "operating_mode_status": mode_status,
            "operating_mode_status_label": STATUS_LABELS[mode_status],
            "operating_mode_reasons": mode_reasons,
            "applicable_in_current_mode": mode_status == "applicable",
            "commissioning_evidence": _evidence_summary(
                function_evidence, current_mode),
            "commissioned_in_operating_modes": sorted({
                mode for record in function_evidence if record.verified
                for mode in record.operating_modes}),
            "commissioning_mechanisms": sorted({
                record.mechanism for record in function_evidence}),
            "firmware_notes": {
                key: firmware_control_notes[key]
                for key in dict.fromkeys([item["id"], item["command_id"]])
                if key in firmware_control_notes},
        })
    mode_functions = [
        {
            "id": item["id"],
            "label": item["label"],
            "command_id": item["command_id"],
            "applicability_by_mode": item["mode_applicability"],
            "current_mode_applicability": item["current_mode_applicability"],
            "status": item["operating_mode_status"],
            "status_label": item["operating_mode_status_label"],
            "commissioned": item["commissioned"],
            "software_implemented": item["software_implemented"],
            "gateway_capability_available": item["gateway_capability_available"],
            "gateway_capability_status": item["gateway_capability_status"],
            "gateway_capability_reason": item["gateway_capability_reason"],
            "operating_mode_applicability_verified":
                item["operating_mode_applicability_verified"],
            "operating_mode_qualification": item[
                "operating_mode_qualification"],
            "operating_mode_qualifications": item[
                "operating_mode_qualifications"],
            "physical_commissioning_completed":
                item["physical_commissioning_completed"],
            "physical_command_verified": item["physical_command_verified"],
            "restoration_verified": item["restoration_verified"],
            "active_authorization_available": item["active_authorization_available"],
            "reasons": item["operating_mode_reasons"],
        }
        for item in functions
    ]
    mode_commands = [
        {
            "id": item["id"],
            "label": item["label"],
            "applicability_by_mode": item["mode_applicability"],
            "current_mode_applicability": item["current_mode_applicability"],
            "status": item["operating_mode_status"],
            "status_label": item["operating_mode_status_label"],
            "commissioned": item["commissioned"],
            "software_implemented": item["software_implemented"],
            "gateway_capability_available": item["gateway_capability_available"],
            "gateway_capability_status": item["gateway_capability_status"],
            "gateway_capability_reason": item["gateway_capability_reason"],
            "operating_mode_applicability_verified":
                item["operating_mode_applicability_verified"],
            "physical_commissioning_completed":
                item["physical_commissioning_completed"],
            "physical_command_verified": item["physical_command_verified"],
            "restoration_verified": item["restoration_verified"],
            "active_authorization_available": item["active_authorization_available"],
            "reasons": item["operating_mode_reasons"],
        }
        for item in commands
    ]
    mode_definitions = []
    for item in OPERATING_MODES:
        entry = dict(item)
        if entry["value"] == 4 and peak_shaving_mode4:
            entry = {
                **entry,
                "offered": True,
                "commissioned": True,
                "status": APPLICABLE,
                "device_specific_authorization": (
                    "Reviewed exact identity (ARI V120005/01.36 or Labor "
                    "V112351/01.08) + commissioned operating_mode + explicit "
                    "per-session Peak Shaving mode authorization + gateway "
                    "0x1110 rule [0,3,4]; independent from persistent 0x1130/4 "
                    "threshold modification"),
                "documentation": (
                    "Supervised mode 4 selection/restoration is implemented for "
                    "reviewed ARI and Labor identities through the reviewed "
                    "0x1110/1 FC16 command chain with explicit device "
                    "configuration, authorization scope, preflight, gateway "
                    "rule, readback and original-mode restoration. Persistent "
                    "0x1130/4 threshold modification remains separately "
                    "authorized and commissioned."),
            }
        mode_definitions.append(entry)
    operating_mode_compatibility = {
        "schema": "operating_mode_compatibility_v1",
        "current_mode": current_mode,
        "current_mode_label": mode_label(current_mode),
        "current_mode_verified": current_mode is not None,
        "peak_shaving_mode_4_supported": peak_shaving_mode4,
        "allowed_operating_modes": list(device_mode_values),
        "status_labels": dict(STATUS_LABELS),
        "modes": mode_definitions,
        "functions": mode_functions,
        "commands": mode_commands,
        "evidence": list(EVIDENCE_NOTES),
        "note": ("Applicability is resolved for the verified operating mode only; "
                 "unverified combinations fail closed and never grant write authority."),
    }
    return {
        "device_id": getattr(device, "id", None),
        "device_name": getattr(device, "name", None),
        "model": getattr(device, "model", None),
        "firmware": getattr(device, "firmware", None),
        "protocol_version": (getattr(device, "protocol_version", "") or
                             profile.protocol_version or None),
        "control_enabled": control_enabled,
        "control_allowed": control_enabled,
        "control_restoration_destination": getattr(
            device, "control_restoration_destination", "captured_original"),
        "control_disabled_reason": (
            disabled_reason or
            ("Control is disabled for this inverter in configuration"
             if not control_enabled else None)),
        "firmware_profile": {
            "id": profile.id,
            "firmware": profile.firmware,
            "protocol_version": profile.protocol_version,
            "firmware_write_verified": profile.firmware_write_verified,
            "implemented_commands": list(profile.implemented_commands),
            "command_profile_supported": bool(profile.command_profile_supported),
            "effective_commissioned_commands": list(commissioned_ids),
            "explicit_commissioned_commands": (None if explicit is None
                                               else list(explicit)),
            "passive_schedule_width": profile.passive_schedule_width,
            "extended_passive_width": profile.extended_passive_width,
            "physically_verified_commands": sorted({
                item.command_id for item in device_evidence if item.verified}),
            "restored_verified_commands": sorted({
                item.command_id for item in device_evidence if item.restored}),
            "physically_verified_functions": sorted({
                function_id for item in device_evidence if item.verified
                for function_id in item.function_ids}),
            "restored_verified_functions": sorted({
                function_id for item in device_evidence if item.restored
                for function_id in item.function_ids}),
            "commissioning_evidence": _evidence_summary(
                device_evidence, current_mode),
            "note": profile.note,
        },
        "transport": transport,
        "write_path": {
            **transport,
            "control_enabled": control_enabled,
            "available": bool(control_enabled and transport["available"] and
                              any(item["available"] for item in commands)),
        },
        "commands": commands,
        "functions": functions,
        "supported_commands": [item["id"] for item in commands
                               if item["status"] != "unsupported"],
        "commissioned_commands": [item["id"] for item in commands
                                  if item["commissioned"]],
        "available_commands": [item["id"] for item in commands
                               if item["available"]],
        "current_operating_mode": current_mode,
        "current_operating_mode_label": mode_label(current_mode),
        "operating_mode_compatibility": operating_mode_compatibility,
        "commissioning_evidence_schema": "physical_commissioning_evidence_v1",
        "commissioning_evidence": [item.public_dict()
                                   for item in device_evidence],
        "commissioning_evidence_current_mode": _evidence_summary(
            device_evidence, current_mode),
        "firmware_semantics": firmware_semantics,
        "firmware_control_applicability": control_applicability_notes(
            getattr(device, "firmware", None),
            getattr(device, "protocol_version", None)),
    }


def capability_for_scope(capabilities: Mapping[str, Any], kind: str) -> dict[str, Any] | None:
    command_id = {
        "operating_mode": "operating_mode",
        "passive_schedule": "passive_schedule",
        "passive_schedule_extended": "passive_schedule_extended",
        "unbalanced_support": "unbalanced_support",
        "remote_power_block": "remote_power_block",
        "feed_in_limit": "feed_in_limit",
        "remote_on_off": "remote_on_off",
        "peak_shaving_thresholds": "peak_shaving_thresholds",
        "single_u16": "unbalanced_support",
    }.get(kind, kind)
    for item in capabilities.get("commands") or ():
        if item.get("id") == command_id or item.get("kind") == kind:
            return item
    return None


__all__ = [
    "COMMAND_DEFINITIONS", "COMMAND_BY_ID", "FIRMWARE_PROFILES",
    "ARI_FIRMWARE_PROFILE", "LABOR_FIRMWARE_PROFILE",
    "GENERIC_FIRMWARE_PROFILE", "PhysicalCommissioningEvidence",
    "CONTROL_COMMISSIONING_EVIDENCE", "resolve_firmware_profile",
    "resolve_control_capabilities", "capability_for_scope",
]
