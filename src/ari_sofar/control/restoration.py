"""Control configuration capture and simulated restoration/rollback planning."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ari_sofar.devices import (
    CONTROL_RESTORATION_DESTINATION_CAPTURED_ORIGINAL,
    CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE,
    CONTROL_RESTORATION_DESTINATIONS,
    DEFAULT_CONTROL_RESTORATION_DESTINATION,
)
from ari_sofar.ems.models import I32_MAX, I32_MIN, iso_now
from ari_sofar.control.simulated_transport import SimulatedReadError


def validate_restoration_destination(value: Any) -> str:
    if not isinstance(value, str) or value not in CONTROL_RESTORATION_DESTINATIONS:
        raise ValueError(
            "restoration_destination must be one of: " +
            ", ".join(CONTROL_RESTORATION_DESTINATIONS))
    return value


def _resolve_restoration_destination(
        snapshot: "ControlConfigurationSnapshot",
        restoration_destination: str | None) -> str:
    if restoration_destination is not None:
        return validate_restoration_destination(restoration_destination)
    return validate_restoration_destination(
        getattr(snapshot, "restoration_destination",
                DEFAULT_CONTROL_RESTORATION_DESTINATION))


@dataclass
class ControlConfigurationSnapshot:
    snapshot_id: str
    device_id: str
    firmware: str | None
    captured_at: str
    energy_storage_mode: int
    passive_manual_gdes_w: int
    passive_manual_blo_w: int
    passive_manual_bup_w: int
    passive_timeout_s: int
    passive_timeout_action: int
    power_control_flags: int | None
    active_export_limit_pct: float | None
    active_import_limit_pct: float | None
    remote_on_off: int | None
    inverter_operating_state: int | None
    raw_register_evidence: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    restoration_destination: str = (
        DEFAULT_CONTROL_RESTORATION_DESTINATION)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id, "device_id": self.device_id,
            "firmware": self.firmware, "captured_at": self.captured_at,
            "energy_storage_mode": self.energy_storage_mode,
            "gdes_w": self.passive_manual_gdes_w,
            "blo_w": self.passive_manual_blo_w,
            "bup_w": self.passive_manual_bup_w,
            "timeout_s": self.passive_timeout_s,
            "timeout_action": self.passive_timeout_action,
            "power_control_flags": self.power_control_flags,
            "active_export_limit_pct": self.active_export_limit_pct,
            "active_import_limit_pct": self.active_import_limit_pct,
            "remote_on_off": self.remote_on_off,
            "inverter_operating_state": self.inverter_operating_state,
            "raw_register_evidence": dict(self.raw_register_evidence),
            "provenance": dict(self.provenance),
            "restoration_destination": self.restoration_destination,
            "physical_transmission": False,
            "simulated_only": True,
        }


def capture_original_configuration(readback: Mapping[str, Any], *,
                                   device_id: str, firmware: str | None,
                                   captured_at: str | None = None,
                                   provenance: Mapping[str, Any] | None = None,
                                   restoration_destination: str = (
                                       DEFAULT_CONTROL_RESTORATION_DESTINATION)
                                   ) -> ControlConfigurationSnapshot:
    required = ("energy_storage_mode", "timeout_s", "timeout_action",
                "gdes_w", "blo_w", "bup_w")
    missing = [key for key in required if key not in readback]
    if missing:
        raise ValueError("Original control configuration missing required readback field(s): " +
                         ", ".join(missing))
    def integer(key: str, minimum: int, maximum: int) -> int:
        value = readback[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{key} must be an integer")
        if not minimum <= value <= maximum:
            raise ValueError(f"{key} outside valid range")
        return value

    mode = integer("energy_storage_mode", 0, 4)
    timeout = integer("timeout_s", 0, 65535)
    action = integer("timeout_action", 0, 1)
    gdes = integer("gdes_w", I32_MIN, I32_MAX)
    blo = integer("blo_w", I32_MIN, I32_MAX)
    bup = integer("bup_w", I32_MIN, I32_MAX)
    if blo > bup:
        raise ValueError("Captured original configuration has Blo > Bup; invalid snapshot")
    import uuid
    return ControlConfigurationSnapshot(
        snapshot_id=str(uuid.uuid4()), device_id=device_id,
        firmware=firmware, captured_at=captured_at or iso_now(),
        energy_storage_mode=mode, passive_manual_gdes_w=gdes,
        passive_manual_blo_w=blo, passive_manual_bup_w=bup,
        passive_timeout_s=timeout, passive_timeout_action=action,
        power_control_flags=readback.get("power_control_flags"),
        active_export_limit_pct=readback.get("active_export_limit_pct"),
        active_import_limit_pct=readback.get("active_import_limit_pct"),
        remote_on_off=readback.get("remote_on_off"),
        inverter_operating_state=readback.get("inverter_operating_state"),
        raw_register_evidence=dict(readback.get("raw_words") or
                                   readback.get("raw_register_evidence") or {}),
        provenance={
            "source": "read_only_configuration_readback",
            "mode_register": "0x1110",
            "setpoint_registers": ["0x1187", "0x1189", "0x118B"],
            "timeout_registers": ["0x1184", "0x1185"],
            "raw_word_evidence_preserved": True,
            **dict(provenance or {}),
        },
        restoration_destination=validate_restoration_destination(
            restoration_destination))


def build_restoration_plan(snapshot: ControlConfigurationSnapshot,
                           planned_changes: list[Mapping[str, Any]] | None = None,
                           *,
                           restoration_destination: str | None = None
                           ) -> dict[str, Any]:
    changes = [dict(item) for item in (planned_changes or [])]
    destination = _resolve_restoration_destination(
        snapshot, restoration_destination)
    parameters = {
        "energy_storage_mode": {
            "original": snapshot.energy_storage_mode, "register": "0x1110",
            "expected_readback": {"energy_storage_mode": snapshot.energy_storage_mode}},
        "passive_timeout_s": {
            "original": snapshot.passive_timeout_s, "register": "0x1184"},
        "passive_timeout_action": {
            "original": snapshot.passive_timeout_action, "register": "0x1185"},
        "passive_manual_gdes_w": {
            "original": snapshot.passive_manual_gdes_w, "register": "0x1187"},
        "passive_manual_blo_w": {
            "original": snapshot.passive_manual_blo_w, "register": "0x1189"},
        "passive_manual_bup_w": {
            "original": snapshot.passive_manual_bup_w, "register": "0x118B"},
    }
    common = {
        "snapshot_id": snapshot.snapshot_id,
        "device_id": snapshot.device_id,
        "firmware": snapshot.firmware,
        "captured_at": snapshot.captured_at,
        "restoration_destination": destination,
        "original_values": {key: item["original"] for key, item in parameters.items()},
        "original_parameters": parameters,
        "planned_changes": changes,
        "expected_restored_operating_state": (
            snapshot.inverter_operating_state
            if snapshot.inverter_operating_state is not None else 2),
        "communication_loss_procedure": [
            "do not retry writes blindly after timeout/unknown execution outcome",
            "rely on independent electrical shutdown / operator procedure",
            "record unknown execution outcome and inspect readback after communication returns",
            "manufacturer timeout fallback behavior remains physically unverified",
        ],
        "operator_intervention_procedure": [
            "stop controller and preserve raw evidence/audit trail",
            "compare readback against snapshot; do not guess missing values",
            "restore autonomous/self-use configuration only under explicit authorization",
            "use independent electrical shutdown if unexpected power flow occurs",
        ],
        "restoration_order_physically_unverified": True,
        "physical_transmission": False,
        "simulated_only": True,
        "software_rollback_disclaimer": (
            "Software restoration is not a substitute for independent electrical "
            "shutdown or manufacturer-approved recovery procedures"),
        "source_snapshot": snapshot.to_dict(),
    }
    if destination == CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE:
        return {
            **common,
            "original_parameters": parameters,
            "mode_only_self_use": True,
            "mode_restoration_only": True,
            "schedule_restoration_performed": False,
            "timeout_restoration_performed": False,
            "destination_values": {"energy_storage_mode": 0},
            "parameters_to_change": ["energy_storage_mode"],
            "required_restoration_order": [
                {"order": 1, "registers": "0x1110 length 1",
                 "address": 0x1110, "width": 1,
                 "register_address": 0x1110, "register_width": 1,
                 "action": "restore Self-use operating mode 0 only",
                 "expected_readback": {"energy_storage_mode": 0}},
            ],
            "expected_readback": {"energy_storage_mode": 0},
            "note": (
                "Destination mode_only_self_use: write only 0x1110=0 and "
                "verify the mode readback. Gdes/Blo/Bup and timeout/action "
                "registers are intentionally not written."),
        }
    return {
        **common,
        "mode_only_self_use": False,
        "parameters_to_change": sorted({
            key for change in changes for key in change
            if key in parameters and change[key] != parameters[key]["original"]}),
        "required_restoration_order": [
            {"order": 1, "registers": "0x1184 length 2",
             "action": "restore timeout and fallback action atomically",
             "expected_readback": {"timeout_s": snapshot.passive_timeout_s,
                                   "timeout_action": snapshot.passive_timeout_action}},
            {"order": 2, "registers": "0x1187 length 6",
             "action": "restore Gdes/Blo/Bup block",
             "expected_readback": {"gdes_w": snapshot.passive_manual_gdes_w,
                                   "blo_w": snapshot.passive_manual_blo_w,
                                   "bup_w": snapshot.passive_manual_bup_w}},
            {"order": 3, "registers": "0x1110 length 1",
             "action": "restore energy storage mode",
             "expected_readback": {
                 "energy_storage_mode": snapshot.energy_storage_mode}},
        ],
        "expected_readback": {
            "energy_storage_mode": snapshot.energy_storage_mode,
            "timeout_s": snapshot.passive_timeout_s,
            "timeout_action": snapshot.passive_timeout_action,
            "gdes_w": snapshot.passive_manual_gdes_w,
            "blo_w": snapshot.passive_manual_blo_w,
            "bup_w": snapshot.passive_manual_bup_w,
        },
    }


def simulate_restoration(snapshot: ControlConfigurationSnapshot, device, *,
                         independent_autonomous_probe=None,
                         restoration_destination: str | None = None
                         ) -> dict[str, Any]:
    steps = []
    destination = _resolve_restoration_destination(
        snapshot, restoration_destination)
    mode_only = destination == CONTROL_RESTORATION_DESTINATION_MODE_ONLY_SELF_USE
    from ari_sofar.ems.simulator import encode_i32, encode_passive_setpoints
    if mode_only:
        writes = [
            ("restore_mode_only_self_use", 0x1110, [0]),
        ]
        readback_specs = ((0x1110, 1),)
        expected = {"energy_storage_mode": 0}
        expected_mode = 0
    else:
        writes = [
            ("restore_timeout_and_fallback_group", 0x1184,
             [snapshot.passive_timeout_s, snapshot.passive_timeout_action]),
            ("restore_passive_setpoint_block", 0x1187,
             encode_passive_setpoints(snapshot.passive_manual_gdes_w,
                                      snapshot.passive_manual_blo_w,
                                      snapshot.passive_manual_bup_w)),
            ("restore_energy_storage_mode", 0x1110,
             [snapshot.energy_storage_mode]),
        ]
        readback_specs = ((0x1184, 2), (0x1187, 6), (0x1110, 1))
        expected = {
            "timeout_s": snapshot.passive_timeout_s,
            "timeout_action": snapshot.passive_timeout_action,
            "gdes_w": snapshot.passive_manual_gdes_w,
            "blo_w": snapshot.passive_manual_blo_w,
            "bup_w": snapshot.passive_manual_bup_w,
            "energy_storage_mode": snapshot.energy_storage_mode,
        }
        expected_mode = snapshot.energy_storage_mode
    for action, address, words in writes:
        result = device.apply_simulated_write(
            address=address, words=words, function_code=16, plan=None)
        steps.append({"action": action, "address": address,
                      "words": list(words), "transaction": dict(result)})
        if result.get("outcome") != "accepted":
            return {
                "status": "restoration_failed", "verified": False,
                "failed_step": action, "steps": steps,
                "restoration_destination": destination,
                "physical_transmission": False, "simulated_only": True,
                "reason": result.get("outcome"),
            }
    # Verify readback after scheduled delayed-register updates settle.
    readback = {}
    try:
        for address, count in readback_specs:
            words = device.read_words(address, count)
            if address == 0x1184:
                readback["timeout_s"], readback["timeout_action"] = words
            elif address == 0x1187:
                from ari_sofar.ems.simulator import decode_passive_setpoints
                readback.update(decode_passive_setpoints(words))
            else:
                readback["energy_storage_mode"] = words[0]
    except SimulatedReadError as exc:
        return {"status": "restoration_failed", "verified": False,
                "steps": steps, "error": str(exc), "readback": readback,
                "restoration_destination": destination,
                "physical_transmission": False, "simulated_only": True}
    matched = all(readback.get(key) == value for key, value in expected.items())
    if independent_autonomous_probe is not None:
        probe = independent_autonomous_probe()
        if isinstance(probe, Mapping):
            autonomous_confirmed = bool(probe.get("confirmed",
                                                  probe.get("autonomous_confirmed", False)))
        else:
            autonomous_confirmed = bool(probe)
    else:
        autonomous_confirmed = (
            device.physical_state.get("energy_storage_mode") == expected_mode
            and device.physical_state.get("operating_state") == 2)
    verified = bool(matched and autonomous_confirmed)
    return {
        "status": "restored_verified" if verified else (
            "restoration_failed" if not matched else "restoration_state_unconfirmed"),
        "verified": verified, "steps": steps, "readback": readback,
        "expected": expected, "readback_matched": matched,
        "autonomous_state_confirmed": autonomous_confirmed,
        "restoration_destination": destination,
        "mode_only_self_use": mode_only,
        "physical_transmission": False, "simulated_only": True,
        "software_rollback_disclaimer": (
            "Simulated restoration only; not a substitute for independent "
            "electrical shutdown or manufacturer-approved recovery"),
    }
