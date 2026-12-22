"""In-memory simulated SOFAR Passive Mode register bank and fault injection.

This is the terminal boundary for Phase 4.  It does not import or implement any
physical transport, serial, socket or gateway client.  Every exchange is
explicitly simulated and reports physical_transmission=false.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ari_sofar.ems.simulator import decode_i32, encode_i32


class SimulatedReadError(RuntimeError):
    pass


@dataclass
class SimulatedRegisterBank:
    registers: dict[int, int] = field(default_factory=dict)
    fault_mode: str | None = None
    apply_before_timeout: bool = False
    delay_readback_writes: int = 0
    clamp_overrides: dict[str, Any] = field(default_factory=dict)
    unexpected_mode_after_write: int | None = None
    peak_shaving_profile: str = "V120005"
    apply_physical_effect: bool = True
    physical_state: dict[str, Any] = field(default_factory=dict)
    exchanges: list[dict[str, Any]] = field(default_factory=list)
    _pending_registers: dict[int, int] | None = None
    _delay_remaining: int = 0

    def __post_init__(self):
        defaults = {
            0x1104: 1,      # remote on/off: power on
            0x1105: 0,      # power control flags inactive
            0x1106: 1000,   # 100.0 % export limit raw
            0x1107: 1000,   # 100.0 % import limit raw
            0x1110: 0,      # self-use baseline
            0x1184: 0,      # timeout disabled
            0x1185: 0,      # force standby default
        }
        self.registers = {**defaults, **dict(self.registers)}
        self.set_i32(0x1187, int(self.registers.get(0x1187, 0)))
        self.set_i32(0x1189, int(self.registers.get(0x1189, 0)))
        self.set_i32(0x118B, int(self.registers.get(0x118B, 0)))
        self.set_i32(0x118D, int(self.registers.get(0x118D, 0)))
        self.set_i32(0x118F, int(self.registers.get(0x118F, 0)))
        self.set_peak_shaving(0x1130, int(self.registers.get(0x1130, 0)),
                              int(self.registers.get(0x1132, 0)))
        self.physical_state.setdefault("energy_storage_mode", self.registers.get(0x1110, 0))
        self.physical_state.setdefault("operating_state", 2)
        self.physical_state.setdefault("battery_power_w", 0.0)
        self.physical_state.setdefault("grid_power_w", 0.0)

    def get_u16(self, address: int) -> int:
        return int(self.registers.get(address, 0)) & 0xFFFF

    def set_u16(self, address: int, value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFF:
            raise ValueError("U16 register value must be 0..65535")
        self.registers[address] = value

    def get_i32(self, address: int) -> int:
        return decode_i32([self.get_u16(address), self.get_u16(address + 1)])

    def set_i32(self, address: int, value: int) -> None:
        high, low = encode_i32(int(value))
        self.registers[address] = high
        self.registers[address + 1] = low

    def get_peak_shaving_thresholds(self) -> tuple[int, int]:
        first = ((self.get_u16(0x1130) << 16) | self.get_u16(0x1131))
        second = ((self.get_u16(0x1132) << 16) | self.get_u16(0x1133))
        return first, second

    def set_peak_shaving(self, address: int, first: int, second: int) -> None:
        if address != 0x1130:
            raise ValueError("Peak Shaving block must start at 0x1130")
        for value in (first, second):
            if isinstance(value, bool) or not isinstance(value, int) or \
                    not 0 <= value <= 0xFFFFFFFF:
                raise ValueError("Peak Shaving values must be U32")
        self.registers[0x1130] = (first >> 16) & 0xFFFF
        self.registers[0x1131] = first & 0xFFFF
        self.registers[0x1132] = (second >> 16) & 0xFFFF
        self.registers[0x1133] = second & 0xFFFF

    def read_words(self, address: int, count: int) -> list[int]:
        if self.fault_mode in ("communication_lost", "read_timeout"):
            raise SimulatedReadError("simulated read communication failure")
        if self._delay_remaining > 0:
            self._delay_remaining -= 1
            if self._delay_remaining == 0 and self._pending_registers is not None:
                self.registers = self._pending_registers
                self._pending_registers = None
        return [self.get_u16(address + offset) for offset in range(count)]

    def read_configuration(self) -> dict[str, Any]:
        return {
            "energy_storage_mode": self.get_u16(0x1110),
            "timeout_s": self.get_u16(0x1184),
            "timeout_action": self.get_u16(0x1185),
            "gdes_w": self.get_i32(0x1187),
            "blo_w": self.get_i32(0x1189),
            "bup_w": self.get_i32(0x118B),
            "allowed_feed_in_w": self.get_i32(0x118D),
            "allowed_grid_import_w": self.get_i32(0x118F),
            "power_control_flags": self.get_u16(0x1105),
            "active_export_limit_pct": self.get_u16(0x1106) / 10.0,
            "active_import_limit_pct": self.get_u16(0x1107) / 10.0,
            "remote_on_off": self.get_u16(0x1104),
            "peak_shaving_threshold_1_w": self.get_peak_shaving_thresholds()[0],
            "peak_shaving_threshold_2_w": self.get_peak_shaving_thresholds()[1],
            "inverter_operating_state": self.physical_state.get("operating_state"),
            "raw_words": dict(sorted(self.registers.items())),
        }

    @staticmethod
    def _encode_field_i32(value: int) -> tuple[int, int]:
        high, low = encode_i32(int(value))
        return high, low

    def _stage_write(self, address: int, words: list[int]) -> dict[int, int]:
        updated = dict(self.registers)

        def put_u16(addr: int, value: int):
            if not 0 <= int(value) <= 0xFFFF:
                raise ValueError("simulated register out of U16 range")
            updated[addr] = int(value)

        if address == 0x1110 and len(words) == 1:
            put_u16(0x1110, words[0])
        elif address == 0x1184 and len(words) == 2:
            put_u16(0x1184, words[0])
            put_u16(0x1185, words[1])
        elif address == 0x1187 and len(words) == 2:
            put_u16(0x1187, words[0]); put_u16(0x1188, words[1])
        elif address == 0x1189 and len(words) == 2:
            put_u16(0x1189, words[0]); put_u16(0x118A, words[1])
        elif address == 0x118B and len(words) == 2:
            put_u16(0x118B, words[0]); put_u16(0x118C, words[1])
        elif address == 0x1187 and len(words) == 6:
            for offset, word in enumerate(words):
                put_u16(0x1187 + offset, word)
        elif address == 0x1189 and len(words) == 4:
            for offset, word in enumerate(words):
                put_u16(0x1189 + offset, word)
        elif address == 0x1187 and len(words) == 10:
            # V1.41/V1.43 ten-word Passive Mode Scheduling Parameter block
            # (Gdes/Blo/Bup/Allowed feed-in/Allowed grid import). Bench-only
            # synthetic emulation; not a physical write authorization.
            for offset, word in enumerate(words):
                put_u16(0x1187 + offset, word)
        elif address == 0x1130 and len(words) == 4:
            # Static firmware handler 0x1130/4: exact four words only, two
            # high-word-first U32 thresholds. Individual 0x1130/2 or 0x1132/2
            # writes are rejected by the handler.
            first = (int(words[0]) << 16) | int(words[1])
            second = (int(words[2]) << 16) | int(words[3])
            profile = str(self.peak_shaving_profile or "V120005")
            minimum = 0 if profile == "V112351" else 100
            maximum = 0x9FE98  # firmware internal comparison (655000 W)
            if first < minimum or second < minimum or \
                    first > maximum or second > maximum:
                raise ValueError("simulated Peak Shaving handler range rejection")
            for offset, word in enumerate(words):
                put_u16(0x1130 + offset, word)
        else:
            raise ValueError("Simulated register bank rejected unreviewed write target")

        # Non-default simulated physical behaviours.
        if self.clamp_overrides:
            if "gdes_w" in self.clamp_overrides:
                high, low = encode_i32(int(self.clamp_overrides["gdes_w"]))
                updated[0x1187], updated[0x1188] = high, low
            if "blo_w" in self.clamp_overrides:
                high, low = encode_i32(int(self.clamp_overrides["blo_w"]))
                updated[0x1189], updated[0x118A] = high, low
            if "bup_w" in self.clamp_overrides:
                high, low = encode_i32(int(self.clamp_overrides["bup_w"]))
                updated[0x118B], updated[0x118C] = high, low
            if "allowed_feed_in_w" in self.clamp_overrides:
                high, low = encode_i32(int(self.clamp_overrides["allowed_feed_in_w"]))
                updated[0x118D], updated[0x118E] = high, low
            if "allowed_grid_import_w" in self.clamp_overrides:
                high, low = encode_i32(int(self.clamp_overrides["allowed_grid_import_w"]))
                updated[0x118F], updated[0x1190] = high, low
            if "timeout_s" in self.clamp_overrides:
                updated[0x1184] = int(self.clamp_overrides["timeout_s"]) & 0xFFFF
            if "timeout_action" in self.clamp_overrides:
                updated[0x1185] = int(self.clamp_overrides["timeout_action"]) & 0xFFFF
        if self.unexpected_mode_after_write is not None:
            updated[0x1110] = int(self.unexpected_mode_after_write) & 0xFFFF
        return updated

    def apply_simulated_write(self, *, address: int, words: list[int],
                              function_code: int, plan=None) -> dict[str, Any]:
        if plan is not None and (getattr(plan, "physical_transmission", False) or
                                 getattr(plan, "prepared_only", True) is not True):
            return {"applied": False, "outcome": "rejected",
                    "reason": "physical_transmission_or_invalid_plan",
                    "simulated_only": True, "physical_transmission": False}
        if function_code != 16:
            return {"applied": False, "outcome": "rejected",
                    "reason": "function_code_not_supported_by_simulation",
                    "simulated_only": True, "physical_transmission": False}
        mode = self.fault_mode
        record = {
            "address": address, "address_hex": f"0x{address:04X}",
            "words": list(words), "function_code": function_code,
            "simulated_only": True, "physical_transmission": False,
        }
        if mode in ("timeout", "timeout_unknown_execution"):
            applied = False
            if self.apply_before_timeout:
                updated = self._stage_write(address, words)
                self.registers = updated
                applied = True
            record.update(outcome="timeout_unknown_execution", applied=applied,
                          execution_outcome_unknown=True,
                          note="Do not retry a potentially executed write blindly")
            self.exchanges.append(record)
            return record
        if mode == "communication_lost":
            record.update(outcome="communication_lost", applied=False,
                          execution_outcome_unknown=True)
            self.exchanges.append(record)
            return record
        if mode == "modbus_exception":
            record.update(outcome="modbus_exception", applied=False,
                          exception_code=2, exception_text="illegal data address")
            self.exchanges.append(record)
            return record
        if mode == "malformed_response":
            record.update(outcome="malformed_response", applied=False,
                          response_words=list(words)[:-1])
            self.exchanges.append(record)
            return record
        updated = self._stage_write(address, words)
        if self.delay_readback_writes > 0:
            self._pending_registers = updated
            self._delay_remaining = int(self.delay_readback_writes)
        else:
            self.registers = updated
        # Simulated physical-mode state follows the requested mode/register
        # write only for simulation feedback; this is not a plant model claim.
        if 0x1110 in updated:
            self.physical_state["energy_storage_mode"] = updated[0x1110]
        if self.apply_physical_effect:
            try:
                gdes = decode_i32([updated[0x1187], updated[0x1188]])
                blo = decode_i32([updated[0x1189], updated[0x118A]])
                bup = decode_i32([updated[0x118B], updated[0x118C]])
                mode_now = updated.get(0x1110, 0)
                if mode_now == 3:
                    # Synthetic plant feedback only: requested battery bound
                    # midpoint is a deterministic toy response, not SOFAR model.
                    self.physical_state["battery_power_w"] = float((blo + bup) / 2)
                    self.physical_state["grid_power_w"] = float(gdes)
                else:
                    self.physical_state["battery_power_w"] = 0.0
                    self.physical_state["grid_power_w"] = 0.0
            except Exception:
                pass
        record.update(outcome="accepted", applied=True,
                      response_words=list(words))
        self.exchanges.append(record)
        return record

    def apply_bench_write(self, *, address: int, words: list[int],
                          function_code: int = 16) -> dict[str, Any]:
        """Apply one framed bench write to the isolated simulated register map.

        This is only used behind the virtual-serial bench slave after genuine
        Modbus RTU framing/CRC validation; it is never a physical transport.
        """
        if function_code not in (6, 16):
            return {"outcome": "rejected", "applied": False,
                    "reason": "unsupported_bench_function_code"}
        if function_code == 6 and len(words) != 1:
            return {"outcome": "rejected", "applied": False,
                    "reason": "fc06_requires_single_word"}
        updated = self._stage_write(address, words)
        if self.delay_readback_writes > 0:
            self._pending_registers = updated
            self._delay_remaining = int(self.delay_readback_writes)
        else:
            self.registers = updated
        if 0x1110 in updated:
            self.physical_state["energy_storage_mode"] = updated[0x1110]
        if self.apply_physical_effect:
            try:
                gdes = decode_i32([updated[0x1187], updated[0x1188]])
                blo = decode_i32([updated[0x1189], updated[0x118A]])
                bup = decode_i32([updated[0x118B], updated[0x118C]])
                if updated.get(0x1110, 0) == 3:
                    self.physical_state["battery_power_w"] = float((blo + bup) / 2)
                    self.physical_state["grid_power_w"] = float(gdes)
                else:
                    self.physical_state["battery_power_w"] = 0.0
                    self.physical_state["grid_power_w"] = 0.0
            except Exception:
                pass
        record = {
            "address": address, "address_hex": f"0x{address:04X}",
            "words": list(words), "function_code": function_code,
            "outcome": "accepted", "applied": True,
            "execution_classification": "virtual_serial_bench",
            "physical_transmission": False,
        }
        self.exchanges.append(record)
        return record

    def snapshot(self) -> dict[str, Any]:
        return {
            "configuration": self.read_configuration(),
            "physical_state": dict(self.physical_state),
            "fault_mode": self.fault_mode,
            "exchanges": [dict(item) for item in self.exchanges],
            "simulated_only": True,
            "physical_transmission": False,
        }
