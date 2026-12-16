"""Typed, transport-independent EMS measurement, target and decision models.

The EMS subsystem consumes already-acquired persisted telemetry. Nothing in
this module knows about transports, Modbus writes or device sockets.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
from typing import Any, Mapping

MEASUREMENT_QUALITIES = frozenset({
    "valid", "derived", "stale", "missing", "unsupported", "invalid",
})
FRAME_VALIDATION_STATUSES = frozenset({
    "valid", "degraded", "invalid", "unavailable",
})
STRATEGY_VALIDITY_STATUSES = frozenset({
    "valid", "valid_with_limitations", "analysis_only", "unavailable", "invalid",
})
CONSTRAINT_STATUSES = frozenset({
    "accepted", "constraint_adjusted", "rejected", "analysis_only",
    "not_applicable",
})
SIMULATION_STATUSES = frozenset({
    "accepted", "rejected", "timeout", "readback_mismatch",
    "control_authority_lost", "fallback_transition", "not_applicable",
})
I32_MIN = -2147483648
I32_MAX = 2147483647


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().isoformat()


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def age_seconds(observed_at: str | None, reference_time: str | None) -> float | None:
    observed = parse_timestamp(observed_at)
    reference = parse_timestamp(reference_time)
    if observed is None or reference is None:
        return None
    return (reference - observed).total_seconds()


def finite_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


@dataclass
class Measurement:
    name: str
    value: float | int | None
    unit: str
    quality: str
    source: str = "unknown"
    observed_at: str | None = None
    age_s: float | None = None
    cycle_id: str | None = None
    measurement_id: int | None = None
    block_id: int | None = None
    raw_value: float | int | None = None
    sign_conversion: str | None = None
    provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return (self.quality in ("valid", "derived") and
                finite_number(self.value))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "value": self.value, "unit": self.unit,
            "quality": self.quality, "source": self.source,
            "observed_at": self.observed_at, "age_s": self.age_s,
            "cycle_id": self.cycle_id, "measurement_id": self.measurement_id,
            "block_id": self.block_id, "raw_value": self.raw_value,
            "sign_conversion": self.sign_conversion,
            "usable": self.usable, "provenance": dict(self.provenance),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Measurement":
        return cls(
            name=data["name"], value=data.get("value"), unit=data.get("unit", ""),
            quality=data.get("quality", "missing"), source=data.get("source", "unknown"),
            observed_at=data.get("observed_at"), age_s=data.get("age_s"),
            cycle_id=data.get("cycle_id"), measurement_id=data.get("measurement_id"),
            block_id=data.get("block_id"), raw_value=data.get("raw_value"),
            sign_conversion=data.get("sign_conversion"),
            provenance=dict(data.get("provenance") or {}))


@dataclass
class FrameValidation:
    status: str
    quality: str
    issues: list[dict[str, Any]] = field(default_factory=list)
    missing_mandatory: list[str] = field(default_factory=list)
    stale_measurements: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    timestamp_consistent: bool = True
    identity_valid: bool = True
    cycle_complete: bool = True
    conflict_flags: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "quality": self.quality,
            "issues": [dict(item) for item in self.issues],
            "missing_mandatory": list(self.missing_mandatory),
            "stale_measurements": list(self.stale_measurements),
            "errors": list(self.errors), "warnings": list(self.warnings),
            "timestamp_consistent": self.timestamp_consistent,
            "identity_valid": self.identity_valid,
            "cycle_complete": self.cycle_complete,
            "conflict_flags": dict(self.conflict_flags),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "FrameValidation | None":
        if not data:
            return None
        return cls(
            status=data["status"], quality=data["quality"],
            issues=[dict(item) for item in data.get("issues", [])],
            missing_mandatory=list(data.get("missing_mandatory", [])),
            stale_measurements=list(data.get("stale_measurements", [])),
            errors=list(data.get("errors", [])),
            warnings=list(data.get("warnings", [])),
            timestamp_consistent=bool(data.get("timestamp_consistent", True)),
            identity_valid=bool(data.get("identity_valid", True)),
            cycle_complete=bool(data.get("cycle_complete", True)),
            conflict_flags=dict(data.get("conflict_flags") or {}))


@dataclass
class MeasurementFrame:
    device_id: str
    device_name: str
    source: str
    cycle_id: str | None
    cycle_started_at: str | None
    cycle_completed_at: str | None
    generated_at: str
    reference_time: str
    measurements: dict[str, Measurement] = field(default_factory=dict)
    validation: FrameValidation | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    timing: dict[str, Any] = field(default_factory=dict)

    def measurement(self, name: str) -> Measurement:
        return self.measurements.get(name) or Measurement(
            name=name, value=None, unit="", quality="missing", source=self.source,
            cycle_id=self.cycle_id)

    def usable_value(self, name: str) -> float | int | None:
        item = self.measurements.get(name)
        return item.value if item is not None and item.usable else None

    def usable(self, name: str) -> bool:
        item = self.measurements.get(name)
        return bool(item is not None and item.usable)

    def input_reference(self, *names: str) -> list[dict[str, Any]]:
        refs = []
        for name in names:
            item = self.measurements.get(name)
            if item is None:
                refs.append({"name": name, "quality": "missing", "value": None})
                continue
            refs.append({
                "name": name, "value": item.value, "unit": item.unit,
                "quality": item.quality, "source": item.source,
                "observed_at": item.observed_at, "age_s": item.age_s,
                "cycle_id": item.cycle_id,
                "measurement_id": item.measurement_id,
                "block_id": item.block_id,
                "raw_value": item.raw_value,
                "sign_conversion": item.sign_conversion,
            })
        return refs

    def evidence_subset(self, *names: str) -> dict[str, dict[str, Any]]:
        """Minimal measurement evidence needed to reproduce a decision."""
        out = {}
        for name in names:
            item = self.measurements.get(name)
            if item is not None:
                out[name] = item.to_dict()
        return out

    def to_dict(self, *, include_measurements: bool = True) -> dict[str, Any]:
        return {
            "device_id": self.device_id, "device_name": self.device_name,
            "source": self.source, "cycle_id": self.cycle_id,
            "cycle_started_at": self.cycle_started_at,
            "cycle_completed_at": self.cycle_completed_at,
            "generated_at": self.generated_at, "reference_time": self.reference_time,
            "timing": dict(self.timing), "capabilities": dict(self.capabilities),
            "metadata": dict(self.metadata),
            "validation": self.validation.to_dict() if self.validation else None,
            "measurements": ({name: item.to_dict() for name, item in self.measurements.items()}
                             if include_measurements else {}),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MeasurementFrame":
        return cls(
            device_id=data["device_id"], device_name=data.get("device_name", data["device_id"]),
            source=data.get("source", "unknown"), cycle_id=data.get("cycle_id"),
            cycle_started_at=data.get("cycle_started_at"),
            cycle_completed_at=data.get("cycle_completed_at"),
            generated_at=data.get("generated_at", iso_now()),
            reference_time=data.get("reference_time", data.get("generated_at", iso_now())),
            measurements={name: Measurement.from_dict(item)
                          for name, item in (data.get("measurements") or {}).items()},
            validation=FrameValidation.from_dict(data.get("validation")),
            capabilities=dict(data.get("capabilities") or {}),
            metadata=dict(data.get("metadata") or {}),
            timing=dict(data.get("timing") or {}))


@dataclass
class ControlTarget:
    gdes_w: int | None = None
    blo_w: int | None = None
    bup_w: int | None = None

    @property
    def has_command(self) -> bool:
        return any(value is not None for value in
                   (self.gdes_w, self.blo_w, self.bup_w))

    def to_dict(self) -> dict[str, int | None]:
        return {"gdes_w": self.gdes_w, "blo_w": self.blo_w,
                "bup_w": self.bup_w}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "ControlTarget | None":
        if data is None:
            return None
        return cls(gdes_w=data.get("gdes_w"), blo_w=data.get("blo_w"),
                   bup_w=data.get("bup_w"))


@dataclass
class StrategyDecision:
    strategy_id: str
    strategy_version: str
    device_id: str
    decision_timestamp: str
    validity_status: str
    reason: str
    objective: str
    proposed: ControlTarget | None
    input_measurements: list[dict[str, Any]] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    diagnostic: dict[str, Any] = field(default_factory=dict)
    next_state: dict[str, Any] | None = None
    computational_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "device_id": self.device_id,
            "decision_timestamp": self.decision_timestamp,
            "validity_status": self.validity_status,
            "reason": self.reason,
            "objective": self.objective,
            "proposed": self.proposed.to_dict() if self.proposed else None,
            "input_measurements": [dict(item) for item in self.input_measurements],
            "limitations": list(self.limitations),
            "diagnostic": dict(self.diagnostic),
            "next_state": dict(self.next_state) if self.next_state is not None else None,
            "computational_ms": self.computational_ms,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StrategyDecision":
        return cls(
            strategy_id=data["strategy_id"],
            strategy_version=data["strategy_version"],
            device_id=data["device_id"],
            decision_timestamp=data["decision_timestamp"],
            validity_status=data["validity_status"], reason=data.get("reason", ""),
            objective=data.get("objective", ""),
            proposed=ControlTarget.from_dict(data.get("proposed")),
            input_measurements=[dict(item) for item in data.get("input_measurements", [])],
            limitations=list(data.get("limitations", [])),
            diagnostic=dict(data.get("diagnostic") or {}),
            next_state=dict(data["next_state"]) if data.get("next_state") is not None else None,
            computational_ms=data.get("computational_ms"))


@dataclass
class ConstraintResult:
    status: str
    requested: ControlTarget | None
    adjusted: ControlTarget | None
    feasibility: str
    reason: str
    adjustments: list[dict[str, Any]] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requested": self.requested.to_dict() if self.requested else None,
            "adjusted": self.adjusted.to_dict() if self.adjusted else None,
            "feasibility": self.feasibility, "reason": self.reason,
            "adjustments": [dict(item) for item in self.adjustments],
            "limitations": list(self.limitations), "checks": dict(self.checks),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "ConstraintResult | None":
        if not data:
            return None
        return cls(
            status=data["status"],
            requested=ControlTarget.from_dict(data.get("requested")),
            adjusted=ControlTarget.from_dict(data.get("adjusted")),
            feasibility=data.get("feasibility", "unknown"),
            reason=data.get("reason", ""),
            adjustments=[dict(item) for item in data.get("adjustments", [])],
            limitations=list(data.get("limitations", [])),
            checks=dict(data.get("checks") or {}))


@dataclass
class ValidatedDecision:
    decision: StrategyDecision
    constraint: ConstraintResult
    effective_target: ControlTarget | None
    validity_status: str
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision.to_dict(),
            "constraint": self.constraint.to_dict(),
            "effective_target": self.effective_target.to_dict()
            if self.effective_target else None,
            "validity_status": self.validity_status,
            "limitations": list(self.limitations),
        }


@dataclass
class SimulationResult:
    status: str
    code: str
    detail: str
    simulated_raw_words: list[int] | None = None
    simulated_readback: dict[str, Any] | None = None
    fallback_transition: dict[str, Any] | None = None
    command_simulation_only: bool = True
    physical_transmission: bool = False
    plant_model: str = "not_modelled"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "code": self.code, "detail": self.detail,
            "simulated_raw_words": (list(self.simulated_raw_words)
                                    if self.simulated_raw_words is not None else None),
            "simulated_readback": (dict(self.simulated_readback)
                                   if self.simulated_readback is not None else None),
            "fallback_transition": (dict(self.fallback_transition)
                                    if self.fallback_transition is not None else None),
            "command_simulation_only": self.command_simulation_only,
            "physical_transmission": self.physical_transmission,
            "plant_model": self.plant_model,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SimulationResult":
        return cls(
            status=data["status"], code=data.get("code", ""),
            detail=data.get("detail", ""),
            simulated_raw_words=data.get("simulated_raw_words"),
            simulated_readback=data.get("simulated_readback"),
            fallback_transition=data.get("fallback_transition"),
            command_simulation_only=True, physical_transmission=False,
            plant_model=data.get("plant_model", "not_modelled"))
