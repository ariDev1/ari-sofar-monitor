"""Pure signed-I32 encoding and simulated Passive Mode command interface.

This module has no transport, socket, serial or Modbus-write dependency. It
simulates command acceptance/rejection and abstract fallback transitions only;
it does not claim to model SOFAR's proprietary internal control algorithm or
electrical plant. Every result is explicitly marked command-simulation-only.
"""
from __future__ import annotations

from typing import Any

from .models import (I32_MAX, I32_MIN, SimulationResult, ValidatedDecision,
                     finite_number)


def encode_i32(value: int) -> list[int]:
    """Encode a signed 32-bit integer high-word-first as two U16 words."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Signed I32 value must be an integer")
    if not I32_MIN <= value <= I32_MAX:
        raise ValueError("Signed I32 value outside [-2147483648, 2147483647]")
    unsigned = value & 0xFFFFFFFF
    return [(unsigned >> 16) & 0xFFFF, unsigned & 0xFFFF]


def decode_i32(words) -> int:
    """Decode two high-word-first U16 words as a signed 32-bit integer."""
    if not isinstance(words, (list, tuple)) or len(words) != 2:
        raise ValueError("Signed I32 requires exactly two U16 words")
    if any(isinstance(word, bool) or not isinstance(word, int) or
           not 0 <= word <= 0xFFFF for word in words):
        raise ValueError("Signed I32 words must be unsigned 16-bit integers")
    value = (words[0] << 16) | words[1]
    return value - 0x100000000 if value >= 0x80000000 else value


def encode_passive_setpoints(gdes_w: int, blo_w: int, bup_w: int) -> list[int]:
    """Encode Gdes/Blo/Bup as the documented six high-word-first words."""
    return encode_i32(gdes_w) + encode_i32(blo_w) + encode_i32(bup_w)


def decode_passive_setpoints(words) -> dict[str, int]:
    if not isinstance(words, (list, tuple)) or len(words) != 6:
        raise ValueError("Passive setpoint block requires six U16 words")
    return {
        "gdes_w": decode_i32(words[0:2]),
        "blo_w": decode_i32(words[2:4]),
        "bup_w": decode_i32(words[4:6]),
    }


def encode_passive_scheduling(gdes_w: int, blo_w: int, bup_w: int,
                              allowed_feed_in_w: int,
                              allowed_grid_import_w: int) -> list[int]:
    """Encode the V1.41/V1.43 ten-word Passive Mode Scheduling Parameter block.

    The block starts at 0x1187 and contains five high-word-first signed I32
    fields: Gdes, Blo, Bup, Allowed feed-in power (0x118D) and Allowed grid
    import power (0x118F).  Encoding is a pure codec; it does not authorize a
    physical write or settle the conflicting 0x118D/0x118F sign semantics.
    """
    return (encode_i32(gdes_w) + encode_i32(blo_w) + encode_i32(bup_w) +
            encode_i32(allowed_feed_in_w) +
            encode_i32(allowed_grid_import_w))


def decode_passive_scheduling(words) -> dict[str, int]:
    if not isinstance(words, (list, tuple)) or len(words) != 10:
        raise ValueError("Passive scheduling block requires ten U16 words")
    return {
        "gdes_w": decode_i32(words[0:2]),
        "blo_w": decode_i32(words[2:4]),
        "bup_w": decode_i32(words[4:6]),
        "allowed_feed_in_w": decode_i32(words[6:8]),
        "allowed_grid_import_w": decode_i32(words[8:10]),
    }


class SimulatedPassiveController:
    """Deterministic no-hardware command simulator for research scenarios."""

    def __init__(self, *, passive_mode_supported: bool = True,
                 timeout_s: int = 0, timeout_action: int = 0,
                 previous_mode: int = 0, readback_mismatch: bool = False):
        self.passive_mode_supported = bool(passive_mode_supported)
        self.timeout_s = int(timeout_s)
        self.timeout_action = int(timeout_action)
        self.previous_mode = int(previous_mode)
        self.readback_mismatch = bool(readback_mismatch)
        self.authority = True
        self.mode = "autonomous_self_use"
        self.last_target: dict[str, int] | None = None
        self.applied_commands: list[dict[str, Any]] = []
        self.fallback_transitions: list[dict[str, Any]] = []

    def lose_authority(self) -> None:
        self.authority = False

    @staticmethod
    def _not_applicable(detail: str) -> SimulationResult:
        return SimulationResult(
            status="not_applicable", code="no_control_target", detail=detail)

    def apply(self, validated: ValidatedDecision, *, scenario: str | None = None,
              measurement_age_s: float | None = None,
              max_measurement_age_s: float | None = None) -> SimulationResult:
        target = validated.effective_target
        if target is None or not target.has_command:
            return self._not_applicable(
                "decision has no constrained control target (observation/analysis only)")
        if scenario == "authority_lost" or not self.authority:
            return SimulationResult(
                status="control_authority_lost", code="simulated_authority_unavailable",
                detail="simulated control authority is unavailable; no command accepted")
        if scenario == "timeout":
            return SimulationResult(
                status="timeout", code="simulated_communication_timeout",
                detail="simulated communication timeout; no command accepted")
        if scenario == "stale" or (
                measurement_age_s is not None and max_measurement_age_s is not None and
                measurement_age_s > max_measurement_age_s):
            return SimulationResult(
                status="rejected", code="stale_measurement_conditions",
                detail="measurement conditions are stale; command rejected in simulation")
        if scenario == "unsupported" or not self.passive_mode_supported:
            return SimulationResult(
                status="rejected", code="unsupported_capability",
                detail="simulated inverter does not advertise Passive Mode capability")
        if validated.constraint.status == "rejected" or validated.validity_status == "invalid":
            return SimulationResult(
                status="rejected", code="constraint_rejected",
                detail=validated.constraint.reason or "decision was rejected by constraints")
        values = (target.gdes_w, target.blo_w, target.bup_w)
        if any(isinstance(value, bool) or not finite_number(value) for value in values):
            return SimulationResult(
                status="rejected", code="invalid_parameter_range",
                detail="target contains non-finite or invalid parameter value")
        if not all(isinstance(value, int) for value in values):
            return SimulationResult(
                status="rejected", code="invalid_parameter_range",
                detail="target values must be integer watts for register encoding")
        if target.blo_w > target.bup_w:
            return SimulationResult(
                status="rejected", code="invalid_parameter_range",
                detail="invalid parameter range: Blo must be <= Bup")
        try:
            words = encode_passive_setpoints(target.gdes_w, target.blo_w,
                                             target.bup_w)
            decoded = decode_passive_setpoints(words)
        except ValueError as exc:
            return SimulationResult(
                status="rejected", code="invalid_parameter_range",
                detail=f"register encoding rejected target: {exc}")
        if scenario == "fallback":
            transition = self.simulate_fallback(reason="simulated_timeout")
            return SimulationResult(
                status="fallback_transition", code="simulated_timeout_fallback",
                detail=("simulated timeout/fallback transition; no physical "
                        "transmission and no plant model"),
                simulated_raw_words=words,
                simulated_readback=None, fallback_transition=transition)
        if scenario == "readback_mismatch" or self.readback_mismatch:
            altered = list(words)
            # Safely shift Bup by +100 W (or +1 when near max) to simulate a
            # readback mismatch without overflowing the encoding range.
            adjusted = min(I32_MAX, target.bup_w + 100) if target.bup_w < I32_MAX else I32_MAX - 1
            altered[4:6] = encode_i32(adjusted)
            readback = decode_passive_setpoints(altered)
            return SimulationResult(
                status="readback_mismatch", code="simulated_readback_mismatch",
                detail=("simulated command readback differs from requested target; "
                        "command not considered verified"),
                simulated_raw_words=words,
                simulated_readback={
                    "raw_words": altered, "decoded": readback,
                    "requested": decoded,
                    "mismatch_fields": [name for name in decoded
                                        if decoded[name] != readback[name]],
                })
        self.mode = "passive"
        self.last_target = decoded
        self.applied_commands.append({
            "raw_words": words, "decoded": decoded,
            "strategy_id": validated.decision.strategy_id,
            "strategy_version": validated.decision.strategy_version,
        })
        return SimulationResult(
            status="accepted", code="simulated_command_accepted",
            detail=("simulated Passive Mode command accepted; raw words and "
                    "readback are synthetic only"),
            simulated_raw_words=words,
            simulated_readback={"raw_words": list(words), "decoded": decoded})

    def simulate_fallback(self, *, reason: str = "simulated_timeout") -> dict[str, Any]:
        if self.timeout_action == 1:
            destination = "previous_energy_storage_mode"
            mode_value = self.previous_mode
        else:
            destination = "standby"
            mode_value = None
        transition = {
            "type": "simulated_timeout_fallback",
            "reason": reason,
            "timeout_s": self.timeout_s,
            "timeout_action": self.timeout_action,
            "from_mode": self.mode,
            "to": destination,
            "previous_energy_storage_mode": self.previous_mode,
            "resulting_storage_mode": mode_value,
            "command_simulation_only": True,
            "physical_transmission": False,
            "plant_model": "not_modelled",
        }
        self.mode = destination
        self.last_target = None
        self.fallback_transitions.append(transition)
        return transition
