"""Typed restricted command policy for the isolated bench/gateway path.

No generic register/value write interface exists here.  Every write must match
one of the fixed reviewed command groups, exact address/width, a known command
type, the configured synthetic bench device identity/firmware and explicit
gateway authorization.  Physical inverter identities and physical transport
execution are rejected.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ari_sofar.control.commands import prepare_command_plan
from ari_sofar.control.models import (CommandType, EXECUTION_CLASSIFICATIONS)
from ari_sofar.ems.models import I32_MAX, I32_MIN
from ari_sofar.ems.simulator import (encode_i32, encode_passive_setpoints)

COMMAND_PROTOCOL_VERSION = "ari-rtu-command-gateway/1"
COMMAND_ENDPOINT = "/v1/command"
COMMAND_SESSION_ENDPOINT = "/v1/command/session"
COMMAND_STATUS_ENDPOINT = "/v1/command/status"
EXECUTION_ENVIRONMENT = "virtual_serial_bench"
PRODUCTION_DEVICE_IDS = frozenset({"inverter_home", "inverter_lab"})
ALLOWED_EXECUTION_CLASSIFICATIONS = frozenset(EXECUTION_CLASSIFICATIONS)
# Gateway grants cover the evaluated authorization interval (180-minute
# maximum session plus 15-minute restoration allowance).
MAX_GRANT_VALIDITY_S = 11700.0


class BenchPolicyError(ValueError):
    """A command or device identity is outside the isolated bench policy."""


@dataclass(frozen=True)
class BenchCommandGroup:
    name: str
    address: int
    width: int
    command_types: tuple[str, ...]
    description: str

    @property
    def range_key(self) -> tuple[int, int]:
        return (self.address, self.width)


REVIEWED_BENCH_GROUPS: dict[str, BenchCommandGroup] = {
    "combined_passive_target": BenchCommandGroup(
        "combined_passive_target", 0x1187, 6,
        (CommandType.PREPARE_COMBINED_PASSIVE_TARGET.value,),
        "Gdes/Blo/Bup six-word high-word-first I32 Passive target block"),
    "battery_bounds": BenchCommandGroup(
        "battery_bounds", 0x1189, 4,
        (CommandType.PREPARE_COMBINED_BATTERY_BOUNDS.value,),
        "Blo/Bup four-word high-word-first I32 battery bounds block"),
    "timeout_fallback": BenchCommandGroup(
        "timeout_fallback", 0x1184, 2,
        (CommandType.PREPARE_WATCHDOG_CONFIGURATION.value,
         CommandType.PREPARE_FALLBACK_CONFIGURATION.value),
        "Passive timeout seconds and timeout fallback action block"),
    "energy_storage_mode": BenchCommandGroup(
        "energy_storage_mode", 0x1110, 1,
        (CommandType.PREPARE_OPERATING_MODE_TRANSITION.value,),
        "Energy storage mode single U16 (0 self-use, 3 Passive)"),
}
_GROUP_BY_RANGE = {group.range_key: group for group in REVIEWED_BENCH_GROUPS.values()}
_GROUP_BY_TYPE = {
    command_type: group
    for group in REVIEWED_BENCH_GROUPS.values()
    for command_type in group.command_types
}


@dataclass(frozen=True)
class BenchCommandPolicy:
    device_id: str = "bench_inverter"
    firmware: str = "BENCH-V120005"
    slave_id: int = 1
    allowed_groups: tuple[str, ...] = tuple(REVIEWED_BENCH_GROUPS)
    allow_fc06: bool = False
    require_virtual_serial_bench: bool = True
    execution_classification: str = "virtual_serial_bench"
    notes: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self):
        if not isinstance(self.device_id, str) or not self.device_id.strip():
            raise BenchPolicyError("bench device_id is required")
        if self.device_id in PRODUCTION_DEVICE_IDS:
            raise BenchPolicyError(
                "Bench policy must not reference production inverter identities")
        if not isinstance(self.firmware, str) or not self.firmware.strip():
            raise BenchPolicyError("bench firmware identity is required")
        if (isinstance(self.slave_id, bool) or
                not isinstance(self.slave_id, int) or
                not 1 <= self.slave_id <= 247):
            raise BenchPolicyError("bench slave_id must be 1..247 (broadcast rejected)")
        if not isinstance(self.allowed_groups, (list, tuple)) or not self.allowed_groups:
            raise BenchPolicyError("allowed_groups must be a non-empty sequence")
        if any(group not in REVIEWED_BENCH_GROUPS for group in self.allowed_groups):
            raise BenchPolicyError("unknown bench command group")
        if not isinstance(self.allow_fc06, bool):
            raise BenchPolicyError("allow_fc06 must be boolean")
        if not self.require_virtual_serial_bench:
            raise BenchPolicyError(
                "Phase 5 bench policy requires virtual_serial_bench isolation")
        if self.execution_classification not in ALLOWED_EXECUTION_CLASSIFICATIONS:
            raise BenchPolicyError(
                "physical inverter execution classification is unavailable in Phase 5")
        if self.execution_classification != "virtual_serial_bench":
            raise BenchPolicyError(
                "Phase 5 bench policy permits only virtual_serial_bench execution")
        if self.allow_fc06:
            # FC06 is only optional for isolated synthetic bench tests and only
            # for the single-register energy mode target.
            if "energy_storage_mode" not in self.allowed_groups:
                raise BenchPolicyError("allow_fc06 requires energy_storage_mode group")

    @property
    def allowed_group_objects(self) -> tuple[BenchCommandGroup, ...]:
        return tuple(REVIEWED_BENCH_GROUPS[name] for name in self.allowed_groups)

    @property
    def allowed_ranges(self) -> frozenset[tuple[int, int]]:
        return frozenset(group.range_key for group in self.allowed_group_objects)

    def validate_identity(self, *, device_id: Any, firmware: Any,
                          slave_id: Any) -> None:
        if device_id in PRODUCTION_DEVICE_IDS:
            raise BenchPolicyError(
                "Production inverter identities are forbidden for bench commands")
        if device_id != self.device_id:
            raise BenchPolicyError(
                f"Bench device identity mismatch: {device_id!r} != {self.device_id!r}")
        if firmware != self.firmware:
            raise BenchPolicyError(
                f"Bench firmware identity mismatch: {firmware!r} != {self.firmware!r}")
        if (isinstance(slave_id, bool) or slave_id != self.slave_id):
            raise BenchPolicyError(
                f"Bench slave id mismatch: {slave_id!r} != {self.slave_id!r}")

    def group_for_plan(self, plan: Mapping[str, Any]) -> BenchCommandGroup:
        self._check_plan_mapping(plan)
        if plan.get("read_only") is True:
            raise BenchPolicyError("Read plans cannot be submitted as write commands")
        if plan.get("command_type") == CommandType.READ_CURRENT_CONTROL_CONFIGURATION.value:
            raise BenchPolicyError("Read configuration plan is not a write command")
        if plan.get("prepared_only") is False:
            raise BenchPolicyError("Prepared command plan must keep prepared_only=true")
        command_type = plan.get("command_type")
        group = _GROUP_BY_TYPE.get(command_type)
        if group is None:
            raise BenchPolicyError(
                f"Command type {command_type!r} is not in the restricted bench allowlist")
        if group.name not in self.allowed_groups:
            raise BenchPolicyError(f"Command group {group.name!r} is not enabled")
        address = plan.get("register_address")
        width = plan.get("register_width")
        if isinstance(address, bool) or not isinstance(address, int):
            raise BenchPolicyError("register_address must be an integer")
        if isinstance(width, bool) or width != group.width:
            raise BenchPolicyError(
                f"Partial/incorrect width for {group.name}: {width!r} != {group.width}")
        if address != group.address:
            raise BenchPolicyError(
                f"Arbitrary/wrong register address for {group.name}: {address!r}")
        if (address, width) not in self.allowed_ranges:
            raise BenchPolicyError("Target range is not in the reviewed bench allowlist")
        function_code = plan.get("function_code")
        if isinstance(function_code, bool) or not isinstance(function_code, int):
            raise BenchPolicyError("function_code must be an integer")
        if function_code == 16:
            pass
        elif function_code == 6:
            if not self.allow_fc06:
                raise BenchPolicyError("FC06 is not explicitly permitted in this bench policy")
            if group.name != "energy_storage_mode" or width != 1:
                raise BenchPolicyError("FC06 is permitted only for the single mode register")
        else:
            raise BenchPolicyError(
                f"Function code {function_code!r} is not allowed; only reviewed FC16"
                + ("/optional bench FC06" if self.allow_fc06 else ""))
        self._verify_encoding(plan, group)
        return group

    @staticmethod
    def _check_plan_mapping(plan: Mapping[str, Any]) -> None:
        if not isinstance(plan, Mapping):
            raise BenchPolicyError("Plan must be a JSON object/mapping")
        required = ("command_id", "command_type", "device_id", "firmware",
                    "function_code", "register_address", "register_width",
                    "proposed_value", "raw_encoded_words", "expected_readback")
        missing = [key for key in required if key not in plan]
        if missing:
            raise BenchPolicyError(
                "Command plan missing required field(s): " + ", ".join(missing))
        words = plan.get("raw_encoded_words")
        if not isinstance(words, list) or any(
                isinstance(word, bool) or not isinstance(word, int) or
                not 0 <= word <= 0xFFFF for word in words):
            raise BenchPolicyError("raw_encoded_words must be unsigned 16-bit integers")
        if not isinstance(plan.get("proposed_value"), Mapping):
            raise BenchPolicyError("proposed_value must be a structured mapping")

    @staticmethod
    def _verify_encoding(plan: Mapping[str, Any], group: BenchCommandGroup) -> None:
        proposed = dict(plan["proposed_value"])
        words = list(plan["raw_encoded_words"])
        command_type = plan["command_type"]
        if len(words) != group.width:
            raise BenchPolicyError(
                f"Encoded word count {len(words)} does not match width {group.width}")
        if group.name == "combined_passive_target":
            try:
                gdes, blo, bup = (proposed["gdes_w"], proposed["blo_w"],
                                  proposed["bup_w"])
            except KeyError as exc:
                raise BenchPolicyError(f"Missing field {exc}") from exc
            BenchCommandPolicy._check_i32("gdes_w", gdes)
            BenchCommandPolicy._check_i32("blo_w", blo)
            BenchCommandPolicy._check_i32("bup_w", bup)
            if blo > bup:
                raise BenchPolicyError("Invalid parameter range: Blo must be <= Bup")
            expected = encode_passive_setpoints(gdes, blo, bup)
        elif group.name == "battery_bounds":
            try:
                blo, bup = proposed["blo_w"], proposed["bup_w"]
            except KeyError as exc:
                raise BenchPolicyError(f"Missing field {exc}") from exc
            BenchCommandPolicy._check_i32("blo_w", blo)
            BenchCommandPolicy._check_i32("bup_w", bup)
            if blo > bup:
                raise BenchPolicyError("Invalid parameter range: Blo must be <= Bup")
            expected = encode_i32(blo) + encode_i32(bup)
        elif group.name == "timeout_fallback":
            try:
                timeout_s, action = proposed["timeout_s"], proposed["timeout_action"]
            except KeyError as exc:
                raise BenchPolicyError(f"Missing field {exc}") from exc
            if (isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or
                    not 0 <= timeout_s <= 65535):
                raise BenchPolicyError("timeout_s must be an integer 0..65535")
            if (isinstance(action, bool) or not isinstance(action, int) or
                    not 0 <= action <= 1):
                raise BenchPolicyError("timeout_action must be 0 or 1")
            expected = [timeout_s, action]
        elif group.name == "energy_storage_mode":
            mode = proposed.get("energy_storage_mode")
            if isinstance(mode, bool) or not isinstance(mode, int) or mode not in (0, 3):
                raise BenchPolicyError(
                    "Restricted bench mode transition permits only 0 self-use or 3 Passive")
            expected = [mode]
        else:  # pragma: no cover - closed allowlist above
            raise BenchPolicyError("Unsupported bench command group")
        if words != expected:
            raise BenchPolicyError(
                "raw_encoded_words do not match the reviewed signed encoding for proposed_value")
        # Reconstruct via the existing command infrastructure for the command
        # types that support reconstruction, ensuring plan semantics agree.
        if command_type in (
                CommandType.PREPARE_COMBINED_PASSIVE_TARGET.value,
                CommandType.PREPARE_COMBINED_BATTERY_BOUNDS.value):
            rebuilt = prepare_command_plan(
                command_type, device_id=plan["device_id"],
                firmware=plan["firmware"], transport=plan.get("transport"),
                **proposed)
            if (rebuilt.register_address != plan["register_address"] or
                    rebuilt.register_width != plan["register_width"] or
                    list(rebuilt.raw_encoded_words) != words):
                raise BenchPolicyError(
                    "Plan does not match reconstructed reviewed command definition")

    @staticmethod
    def _check_i32(name: str, value: Any) -> None:
        if (isinstance(value, bool) or not isinstance(value, int) or
                not I32_MIN <= value <= I32_MAX):
            raise BenchPolicyError(f"{name} must be an exact signed I32 integer")

    def validate_command(self, plan: Mapping[str, Any], *, slave_id: Any,
                         execution_environment: Any = None) -> BenchCommandGroup:
        if self.require_virtual_serial_bench and execution_environment not in (
                None, EXECUTION_ENVIRONMENT):
            raise BenchPolicyError(
                "Commands are permitted only in the explicitly isolated virtual serial bench")
        self.validate_identity(device_id=plan.get("device_id"),
                               firmware=plan.get("firmware"),
                               slave_id=slave_id)
        return self.group_for_plan(plan)

    def validate_readback(self, *, address: Any, width: Any, device_id: Any,
                          firmware: Any, slave_id: Any,
                          execution_environment: Any = None) -> BenchCommandGroup:
        if self.require_virtual_serial_bench and execution_environment not in (
                None, EXECUTION_ENVIRONMENT):
            raise BenchPolicyError(
                "Readback is permitted only in the explicitly isolated virtual serial bench")
        if device_id in PRODUCTION_DEVICE_IDS:
            raise BenchPolicyError("Production inverter identities are forbidden")
        self.validate_identity(device_id=device_id, firmware=firmware,
                               slave_id=slave_id)
        if isinstance(address, bool) or not isinstance(address, int) or \
                isinstance(width, bool) or not isinstance(width, int):
            raise BenchPolicyError("readback address/width must be integers")
        group = _GROUP_BY_RANGE.get((address, width))
        if group is None:
            raise BenchPolicyError(
                f"Readback 0x{address:04X}/{width} is outside reviewed bench groups")
        if group.name not in self.allowed_groups:
            raise BenchPolicyError(f"Command group {group.name!r} is not enabled")
        return group

    def summary(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "firmware": self.firmware,
            "slave_id": self.slave_id,
            "allowed_groups": {
                name: {"address": hex(REVIEWED_BENCH_GROUPS[name].address),
                       "width": REVIEWED_BENCH_GROUPS[name].width,
                       "command_types": list(REVIEWED_BENCH_GROUPS[name].command_types)}
                for name in self.allowed_groups
            },
            "allow_fc06": self.allow_fc06,
            "require_virtual_serial_bench": self.require_virtual_serial_bench,
            "execution_classification": self.execution_classification,
            "physical_inverter_execution_available": False,
            "generic_register_write_interface": False,
        }
