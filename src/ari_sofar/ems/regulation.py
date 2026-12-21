"""Supervised EMS regulation proposals (disabled by default, no write path).

This module evaluates bounded aggregate Passive Gdes/Blo/Bup proposals using
existing normalized measurements and optional live Emonio independent
measurements.  It has no transport, gateway client, authorization writer or
physical write method: physical execution remains exclusively through the
existing explicit authorization -> review -> apply/readback/restore control
architecture.  A proposed target is therefore advisory evidence with
``physical_transmission=false`` and ``requires_existing_control_authorization``
always true.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .models import MeasurementFrame, finite_number, iso_now

REGULATION_CONTRACT = "ems_supervised_regulation_v1"
REGULATION_BLOCKERS = frozenset({
    "regulation_disabled",
    "frame_unusable",
    "required_operating_mode_unverified",
    "passive_mode_required",
    "independent_emonio_required_unavailable",
    "independent_emonio_stale",
    "independent_emonio_invalid",
    "independent_emonio_discrepancy_exceeded",
    "pcc_measurement_unavailable",
    "battery_bounds_unavailable",
    "active_fault_or_warning",
    "bms_protection_active",
    "existing_control_authorization_required",
})
# Reviewed existing-control passive schedule bounds.  Proposals are capped by
# the smaller of these and the configured EMS research limits so an eligible
# proposal can be transferred into the existing guarded control workflow.
REVIEWED_PASSIVE_LIMITS = {
    "gdes_w": (-500, 400),
    "blo_w": (-200, 400),
    "bup_w": (0, 400),
}


@dataclass(frozen=True)
class SupervisedRegulationConfig:
    enabled: bool = False
    mode: str = "proposal_only"
    target_pcc_w: int = 0
    deadband_w: int = 10
    max_step_w: int = 100
    min_update_interval_s: float = 10.0
    require_independent_emonio: bool = True
    independent_emonio_max_abs_difference_w: float | None = None
    required_operating_mode: int = 3
    evaluation_interval_s: float = 2.0
    note: str = (
        "Disabled by default. Proposals require the existing explicit control "
        "authorization, fresh preflight, gateway rule and exact restoration.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "target_pcc_w": self.target_pcc_w,
            "deadband_w": self.deadband_w,
            "max_step_w": self.max_step_w,
            "min_update_interval_s": self.min_update_interval_s,
            "require_independent_emonio": self.require_independent_emonio,
            "independent_emonio_max_abs_difference_w": (
                self.independent_emonio_max_abs_difference_w),
            "required_operating_mode": self.required_operating_mode,
            "evaluation_interval_s": self.evaluation_interval_s,
            "automatic_physical_execution": False,
            "requires_operator_transfer": True,
            "physical_control": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "note": self.note,
        }


class SupervisedRegulationEngine:
    """Stateless except last proposal/time; returns bounded advisory proposals."""

    def __init__(self, config: SupervisedRegulationConfig):
        self.config = config
        self.last_status: dict[str, Any] = {
            "contract": REGULATION_CONTRACT,
            "configured_enabled": bool(config.enabled),
            "status": "disabled" if not config.enabled else "not_evaluated",
        }
        self._last_proposal_monotonic: float | None = None
        self._last_proposed_gdes_w: int | None = None

    def status_payload(self) -> dict[str, Any]:
        return {
            "contract": REGULATION_CONTRACT,
            "physical_control": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "config": self.config.to_dict(),
            "last_status": dict(self.last_status),
        }

    def _blocked(self, blockers: list[str], frame: MeasurementFrame | None,
                 **extra) -> dict[str, Any]:
        result = {
            "contract": REGULATION_CONTRACT,
            "supervised": True,
            "configured_enabled": bool(self.config.enabled),
            "enabled": bool(self.config.enabled),
            "mode": self.config.mode,
            "status": "blocked",
            "blockers": list(dict.fromkeys(blockers)),
            "proposal": None,
            "physical_transmission": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "control_path": "existing_authorized_interactive_control_review_apply_restore",
            "automatic_physical_execution": False,
            "requires_operator_transfer": True,
            "generated_at": iso_now(),
            "frame_cycle_id": getattr(frame, "cycle_id", None),
            **extra,
        }
        self.last_status = result
        return result

    def evaluate(self, frame: MeasurementFrame, *,
                 limits: Mapping[str, Any] | None = None,
                 now_monotonic: float | None = None,
                 timestamp: str | None = None) -> dict[str, Any]:
        if not self.config.enabled:
            return self._blocked(["regulation_disabled"], frame,
                                 status="disabled")
        blockers: list[str] = []
        validation = frame.validation
        if validation is None or validation.status in ("invalid", "unavailable"):
            blockers.append("frame_unusable")
        # Independent Emonio supervision is preserved as a separate source.
        emonio_meta = (frame.metadata or {}).get("independent_emonio")
        emonio_available = False
        emonio_fresh = False
        emonio_total = frame.usable_value("emonio_total_active_power_w")
        if self.config.require_independent_emonio:
            if not isinstance(emonio_meta, Mapping):
                blockers.append("independent_emonio_required_unavailable")
            else:
                status = emonio_meta.get("status")
                if status in (None, "missing_source", "empty_source",
                              "read_error", "parse_error", "not_read_yet",
                              "viewer_unavailable", "device_not_found",
                              "no_sample", "offline", "viewer_error"):
                    blockers.append("independent_emonio_required_unavailable")
                elif status == "stale":
                    blockers.append("independent_emonio_stale")
                elif status != "available":
                    blockers.append("independent_emonio_invalid")
                else:
                    emonio_available = True
                    emonio_fresh = bool(emonio_meta.get("fresh"))
                    if emonio_meta.get("fresh") is False:
                        emonio_fresh = False
                        blockers.append("independent_emonio_stale")
                    else:
                        emonio_fresh = True
        elif isinstance(emonio_meta, Mapping):
            emonio_available = emonio_meta.get("status") == "available"
            emonio_fresh = bool(emonio_meta.get("fresh"))

        operating_mode = frame.usable_value("energy_management_mode")
        if operating_mode is None:
            blockers.append("required_operating_mode_unverified")
        elif int(operating_mode) != int(self.config.required_operating_mode):
            blockers.append("passive_mode_required")

        pcc = frame.usable_value("pcc_active_power_total_w")
        if pcc is None:
            blockers.append("pcc_measurement_unavailable")

        # Battery bounds for a complete Passive target.  Use configured EMS
        # research limits; never invent unavailable BMS limits.
        max_charge = int((limits or {}).get("max_charge_w", 0) or 0)
        max_discharge = int((limits or {}).get("max_discharge_w", 0) or 0)
        if max_charge <= 0 or max_discharge <= 0:
            blockers.append("battery_bounds_unavailable")
        max_charge = min(max_charge, REVIEWED_PASSIVE_LIMITS["bup_w"][1])
        max_discharge = min(max_discharge,
                            -REVIEWED_PASSIVE_LIMITS["blo_w"][0])
        faults = frame.measurements.get("fault_indicators")
        if (faults is not None and faults.quality in ("valid", "derived") and
                isinstance(faults.value, Mapping)):
            if faults.value.get("active") or faults.value.get("unknown_active"):
                blockers.append("active_fault_or_warning")
        bms_raw = frame.measurements.get("bms_alarm_raw")
        if (bms_raw is not None and bms_raw.quality in ("valid", "derived") and
                isinstance(bms_raw.value, Mapping) and
                bms_raw.value.get("protection_bits")):
            blockers.append("bms_protection_active")

        difference = None
        if (pcc is not None and emonio_total is not None and
                finite_number(pcc) and finite_number(emonio_total)):
            difference = float(emonio_total) - float(pcc)
            limit = self.config.independent_emonio_max_abs_difference_w
            if limit is not None and abs(difference) > float(limit):
                blockers.append("independent_emonio_discrepancy_exceeded")
        if self.config.mode not in ("proposal_only", "simulation_only"):
            blockers.append("unsupported_regulation_mode")
        if self.config.enabled:
            # Existing control authorization is mandatory by construction; the
            # proposal is never directly executable by EMS.
            pass

        if blockers:
            return self._blocked(
                blockers, frame,
                current_pcc_w=pcc,
                independent_emonio={
                    "available": emonio_available,
                    "fresh": emonio_fresh,
                    "total_active_power_w": emonio_total,
                    "difference_emonio_minus_sofar_pcc_w": difference,
                })

        # Error sign: normalized PCC positive=import; Gdes target positive=import.
        current = int(round(float(pcc)))
        target = int(self.config.target_pcc_w)
        error = target - current
        gdes_low, gdes_high = REVIEWED_PASSIVE_LIMITS["gdes_w"]
        if abs(error) <= int(self.config.deadband_w):
            proposed_gdes = max(gdes_low, min(gdes_high, current))
            changed = proposed_gdes != current
        else:
            step = max(1, int(self.config.max_step_w))
            delta = max(-step, min(step, error))
            base = (self._last_proposed_gdes_w if
                    self._last_proposed_gdes_w is not None else current)
            proposed_gdes = int(base + delta) if self._last_proposed_gdes_w is not None \
                else int(current + delta)
            proposed_gdes = max(gdes_low, min(gdes_high, proposed_gdes))
            changed = proposed_gdes != current
        rate_limited = False
        if (now_monotonic is not None and self._last_proposal_monotonic is not None
                and (now_monotonic - self._last_proposal_monotonic) <
                float(self.config.min_update_interval_s) and changed):
            # Return the prior proposal only if still valid; mark rate limit.
            rate_limited = True
            if self._last_proposed_gdes_w is not None:
                proposed_gdes = int(self._last_proposed_gdes_w)
                changed = proposed_gdes != current
        if now_monotonic is not None:
            self._last_proposal_monotonic = float(now_monotonic)
        self._last_proposed_gdes_w = int(proposed_gdes)

        proposal = {
            "target_kind": "aggregate_passive_schedule",
            "gdes_w": int(proposed_gdes),
            "blo_w": -int(max_discharge),
            "bup_w": int(max_charge),
            "convention": (
                "Gdes positive import/negative export; Blo/Bup positive charge/"
                "negative discharge; aggregate only, never per-phase"),
            "requested_target_pcc_w": target,
            "observed_pcc_w": current,
            "error_w": error,
            "change_requested": bool(changed),
            "rate_limited_this_evaluation": rate_limited,
            "per_phase_command": False,
        }
        # The same values can be submitted to the existing control propose
        # endpoint under an active explicit session/authorization; this
        # function does not call that endpoint.
        control_proposal_body = {
            "values": {
                "energy_storage_mode": int(self.config.required_operating_mode),
                "gdes_w": int(proposed_gdes),
                "blo_w": -int(max_discharge),
                "bup_w": int(max_charge),
            },
            "required_existing_authorization_scopes": [
                "passive_schedule", "operating_mode"],
            "physical_transmission": False,
            "note": (
                "Advisory body for the existing authorized interactive control "
                "propose/review/apply/restore workflow; EMS does not transmit."),
        }
        result = {
            "contract": REGULATION_CONTRACT,
            "supervised": True,
            "configured_enabled": True,
            "enabled": True,
            "mode": self.config.mode,
            "status": "proposal_ready",
            "blockers": [],
            "proposal": proposal,
            "control_proposal_body": control_proposal_body,
            "independent_emonio": {
                "available": emonio_available,
                "fresh": emonio_fresh,
                "total_active_power_w": emonio_total,
                "difference_emonio_minus_sofar_pcc_w": difference,
                "role": ("independent supervision/observation only; Emonio "
                         "upstream boundary is not merged into SOFAR PCC"),
            },
            "physical_transmission": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
            "control_path": "existing_authorized_interactive_control_review_apply_restore",
            "automatic_physical_execution": False,
            "requires_operator_transfer": True,
            "generated_at": timestamp or iso_now(),
            "frame_cycle_id": frame.cycle_id,
        }
        self.last_status = result
        return result


__all__ = [
    "REGULATION_CONTRACT", "REGULATION_BLOCKERS",
    "SupervisedRegulationConfig", "SupervisedRegulationEngine",
]
