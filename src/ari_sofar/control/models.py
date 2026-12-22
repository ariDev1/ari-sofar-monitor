"""Typed, JSON-serialisable models for control readiness and simulated commands.

All command/readiness records in this package are explicitly research-only and
never grant physical transmission capability.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class FreshnessClass(str, Enum):
    CONTROL_USABLE = "control_usable"
    RESEARCH_USABLE = "research_usable"
    DISPLAY_USABLE = "display_usable"
    STALE = "stale"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"
    INVALID = "invalid"


class ControlReadinessStatus(str, Enum):
    READY = "READY"
    NOT_READY = "NOT_READY"
    UNKNOWN = "UNKNOWN"
    STALE = "STALE"
    UNSUPPORTED = "UNSUPPORTED"
    BLOCKED_BY_CONFIGURATION = "BLOCKED_BY_CONFIGURATION"
    BLOCKED_BY_FAULT = "BLOCKED_BY_FAULT"
    BLOCKED_BY_BMS = "BLOCKED_BY_BMS"
    BLOCKED_BY_OWNERSHIP = "BLOCKED_BY_OWNERSHIP"
    BLOCKED_BY_AUTHORIZATION = "BLOCKED_BY_AUTHORIZATION"


class CommandType(str, Enum):
    READ_CURRENT_CONTROL_CONFIGURATION = "read_current_control_configuration"
    PREPARE_GDES = "prepare_desired_grid_power"
    PREPARE_BLO = "prepare_lower_battery_power_bound"
    PREPARE_BUP = "prepare_upper_battery_power_bound"
    PREPARE_COMBINED_PASSIVE_TARGET = "prepare_combined_passive_target"
    PREPARE_COMBINED_BATTERY_BOUNDS = "prepare_combined_battery_bounds"
    PREPARE_WATCHDOG_CONFIGURATION = "prepare_watchdog_configuration"
    PREPARE_FALLBACK_CONFIGURATION = "prepare_fallback_configuration"
    PREPARE_OPERATING_MODE_TRANSITION = "prepare_operating_mode_transition"
    PREPARE_PEAK_SHAVING_THRESHOLDS_BLOCK = "prepare_peak_shaving_thresholds_block"
    PREPARE_RESTORE_ORIGINAL_CONFIGURATION = "prepare_restore_original_configuration"


EXECUTION_CLASSIFICATIONS = (
    "unit_simulation",
    "virtual_serial_bench",
    "isolated_hardware_bench",
    "physical_inverter_preparation",
    "physical_inverter_commissioning",
)


class ControlSessionState(str, Enum):
    DISABLED = "DISABLED"
    PREFLIGHT = "PREFLIGHT"
    READY = "READY"
    ARMED = "ARMED"
    ACTIVATING = "ACTIVATING"
    ACTIVE = "ACTIVE"
    RESTORING = "RESTORING"
    AUTONOMOUS = "AUTONOMOUS"
    FAULT = "FAULT"
    COMMUNICATION_LOST = "COMMUNICATION_LOST"
    AUTHORIZATION_EXPIRED = "AUTHORIZATION_EXPIRED"
    READBACK_MISMATCH = "READBACK_MISMATCH"
    WATCHDOG_TIMEOUT = "WATCHDOG_TIMEOUT"
    RESTORATION_FAILED = "RESTORATION_FAILED"


@dataclass(frozen=True)
class FreshnessEvaluation:
    name: str
    category: str
    classification: str
    quality: str
    age_s: float | None
    observed_at: str | None
    max_age_control_s: float
    max_age_research_s: float
    max_age_display_s: float
    usable_for_control: bool
    usable_for_research: bool
    usable_for_display: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "category": self.category,
            "classification": self.classification, "quality": self.quality,
            "age_s": (None if self.age_s is None else round(self.age_s, 3)),
            "observed_at": self.observed_at,
            "max_age_control_s": self.max_age_control_s,
            "max_age_research_s": self.max_age_research_s,
            "max_age_display_s": self.max_age_display_s,
            "usable_for_control": self.usable_for_control,
            "usable_for_research": self.usable_for_research,
            "usable_for_display": self.usable_for_display,
            "reason": self.reason,
        }


@dataclass
class ReadinessBlocker:
    code: str
    status: str
    category: str
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code, "status": self.status, "category": self.category,
            "detail": self.detail, "evidence": dict(self.evidence),
        }


@dataclass
class ReadinessReport:
    device_id: str
    device_name: str
    firmware: str | None
    transport: str | None
    evaluation_time: str
    overall_status: str
    physical_control_locked: bool = True
    physical_write_authorized: bool = False
    physical_transmission: bool = False
    readiness_reasons: list[str] = field(default_factory=list)
    blockers: list[ReadinessBlocker] = field(default_factory=list)
    identity: dict[str, Any] = field(default_factory=dict)
    measurement_freshness: dict[str, Any] = field(default_factory=dict)
    operating_mode: dict[str, Any] = field(default_factory=dict)
    operating_state: dict[str, Any] = field(default_factory=dict)
    bms: dict[str, Any] = field(default_factory=dict)
    dynamic_power_limits: dict[str, Any] = field(default_factory=dict)
    fault_status: dict[str, Any] = field(default_factory=dict)
    bms_alarm_status: dict[str, Any] = field(default_factory=dict)
    communication_health: dict[str, Any] = field(default_factory=dict)
    register_capability_evidence: dict[str, Any] = field(default_factory=dict)
    configuration_readback: dict[str, Any] = field(default_factory=dict)
    operator_authorization: dict[str, Any] = field(default_factory=dict)
    control_ownership: dict[str, Any] = field(default_factory=dict)
    watchdog: dict[str, Any] = field(default_factory=dict)
    restoration_plan: dict[str, Any] = field(default_factory=dict)
    measurement_timestamps: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "research_only": True,
            "physical_control_locked": True,
            "physical_write_authorized": False,
            "physical_transmission": False,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "firmware": self.firmware,
            "transport": self.transport,
            "evaluation_time": self.evaluation_time,
            "overall_status": self.overall_status,
            "readiness_reasons": list(self.readiness_reasons),
            "blockers": [item.to_dict() for item in self.blockers],
            "identity": dict(self.identity),
            "measurement_freshness": dict(self.measurement_freshness),
            "measurement_timestamps": dict(self.measurement_timestamps),
            "operating_mode": dict(self.operating_mode),
            "operating_state": dict(self.operating_state),
            "bms": dict(self.bms),
            "dynamic_power_limits": dict(self.dynamic_power_limits),
            "fault_status": dict(self.fault_status),
            "bms_alarm_status": dict(self.bms_alarm_status),
            "communication_health": dict(self.communication_health),
            "register_capability_evidence": dict(self.register_capability_evidence),
            "configuration_readback": dict(self.configuration_readback),
            "operator_authorization": dict(self.operator_authorization),
            "control_ownership": dict(self.control_ownership),
            "watchdog": dict(self.watchdog),
            "restoration_plan": dict(self.restoration_plan),
            "notes": list(self.notes),
        }


@dataclass
class CommandPlan:
    command_id: str
    command_type: str
    device_id: str
    firmware: str | None
    transport: str | None
    function_code: int
    register_address: int
    register_width: int
    proposed_value: Any
    raw_encoded_words: list[int]
    engineering_unit: str
    expected_readback: Any
    required_capability_evidence: dict[str, Any]
    operational_preconditions: list[str]
    required_authorization: dict[str, Any]
    expected_state_transition: dict[str, Any]
    timeout_policy: dict[str, Any]
    restoration_action: dict[str, Any]
    audit_metadata: dict[str, Any]
    prepared_only: bool = True
    executable: bool = False
    physical_transmission: bool = False
    disallowed_reasons: list[str] = field(default_factory=list)
    read_only: bool = False
    write_group: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "command_type": self.command_type,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "transport": self.transport,
            "function_code": self.function_code,
            "register_address": self.register_address,
            "register_address_hex": f"0x{self.register_address:04X}",
            "register_width": self.register_width,
            "proposed_value": self.proposed_value,
            "raw_encoded_words": list(self.raw_encoded_words),
            "raw_encoded_words_hex": [f"0x{word:04X}" for word in self.raw_encoded_words],
            "engineering_unit": self.engineering_unit,
            "expected_readback": self.expected_readback,
            "required_capability_evidence": dict(self.required_capability_evidence),
            "operational_preconditions": list(self.operational_preconditions),
            "required_authorization": dict(self.required_authorization),
            "expected_state_transition": dict(self.expected_state_transition),
            "timeout_policy": dict(self.timeout_policy),
            "restoration_action": dict(self.restoration_action),
            "audit_metadata": dict(self.audit_metadata),
            "prepared_only": True,
            "executable": bool(self.executable),
            "physical_transmission": False,
            "disallowed_reasons": list(self.disallowed_reasons),
            "read_only": bool(self.read_only),
            "write_group": dict(self.write_group),
            "steps": [dict(item) for item in self.steps],
        }


@dataclass
class OperatorAuthorization:
    authorization_id: str
    operator: str
    device_id: str
    experiment_id: str
    scope: str
    issued_at: str
    expires_at: str
    max_commands: int
    max_gdes_w: int
    max_battery_w: int
    single_session: bool = True
    physical_transmission_authorized: bool = False
    revoked: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "operator": self.operator,
            "device_id": self.device_id,
            "experiment_id": self.experiment_id,
            "scope": self.scope,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "max_commands": self.max_commands,
            "max_gdes_w": self.max_gdes_w,
            "max_battery_w": self.max_battery_w,
            "single_session": self.single_session,
            "physical_transmission_authorized": False,
            "authorized": not self.revoked,
            "status": "revoked" if self.revoked else "granted",
            "revoked": self.revoked,
        }
