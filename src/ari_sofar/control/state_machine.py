"""Transport-independent control-session state machine (simulation only).

The state machine never equates a Modbus acknowledgement or register readback
with proven physical operation.  ACTIVE requires transmission result,
register readback match, and independent operating-state/measurement
confirmation.  Phase 4 only exercises transitions in simulation.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.control.models import (ControlSessionState as S,
                                      EXECUTION_CLASSIFICATIONS)


class InvalidStateTransition(RuntimeError):
    pass


_ALLOWED = {
    S.DISABLED: {S.PREFLIGHT, S.FAULT},
    S.PREFLIGHT: {S.READY, S.FAULT, S.DISABLED},
    S.READY: {S.ARMED, S.PREFLIGHT, S.FAULT, S.DISABLED,
              S.AUTHORIZATION_EXPIRED},
    S.ARMED: {S.ACTIVATING, S.READY, S.FAULT, S.AUTHORIZATION_EXPIRED,
              S.WATCHDOG_TIMEOUT, S.COMMUNICATION_LOST},
    S.ACTIVATING: {S.ACTIVE, S.FAULT, S.READBACK_MISMATCH,
                   S.COMMUNICATION_LOST, S.AUTHORIZATION_EXPIRED,
                   S.WATCHDOG_TIMEOUT},
    S.ACTIVE: {S.RESTORING, S.FAULT, S.COMMUNICATION_LOST,
               S.AUTHORIZATION_EXPIRED, S.WATCHDOG_TIMEOUT,
               S.READBACK_MISMATCH},
    S.RESTORING: {S.AUTONOMOUS, S.RESTORATION_FAILED, S.FAULT,
                  S.COMMUNICATION_LOST, S.WATCHDOG_TIMEOUT},
    S.AUTONOMOUS: {S.PREFLIGHT, S.DISABLED, S.FAULT},
    # Failure states can be acknowledged/recovered through explicit preflight
    # or disabled/reset paths; they never silently return to READY/ACTIVE.
    S.FAULT: {S.DISABLED, S.PREFLIGHT},
    S.COMMUNICATION_LOST: {S.DISABLED, S.PREFLIGHT, S.FAULT},
    S.AUTHORIZATION_EXPIRED: {S.DISABLED, S.PREFLIGHT},
    S.READBACK_MISMATCH: {S.DISABLED, S.PREFLIGHT, S.RESTORING, S.FAULT},
    S.WATCHDOG_TIMEOUT: {S.DISABLED, S.PREFLIGHT, S.FAULT},
    S.RESTORATION_FAILED: {S.DISABLED, S.PREFLIGHT, S.FAULT},
}


class ControlSessionStateMachine:
    def __init__(self, *, simulated_only: bool = True,
                 session_id: str | None = None,
                 execution_classification: str = "unit_simulation"):
        if not simulated_only:
            raise ValueError("State machine supports non-physical classifications only")
        if execution_classification not in EXECUTION_CLASSIFICATIONS:
            raise ValueError(
                "Unsupported or unavailable execution classification; physical "
                "inverter execution is forbidden in Phase 5")
        self.simulated_only = True
        self.session_id = session_id
        self.execution_classification = execution_classification
        self.state = S.DISABLED
        self.history: list[dict[str, Any]] = []
        self.evidence: dict[str, Any] = {}
        self.authorization: dict[str, Any] | None = None
        self._record("initialized", S.DISABLED, S.DISABLED,
                     {"simulated_only": True,
                      "execution_classification": execution_classification})

    def _record(self, action: str, previous: S, target: S,
                detail: Mapping[str, Any] | None = None) -> dict[str, Any]:
        event = {
            "timestamp": iso_now(), "session_id": self.session_id,
            "action": action, "from": previous.value, "to": target.value,
            "detail": dict(detail or {}), "simulated_only": True,
            "physical_transmission": False,
            "execution_classification": self.execution_classification,
        }
        self.history.append(event)
        return event

    def _transition(self, action: str, target: S,
                    detail: Mapping[str, Any] | None = None) -> S:
        if target not in _ALLOWED[self.state]:
            raise InvalidStateTransition(
                f"Illegal control-session transition {self.state.value} -> {target.value}")
        previous = self.state
        self.state = target
        self._record(action, previous, target, detail)
        return self.state

    def start_preflight(self, readiness: Mapping[str, Any] | Any) -> S:
        if isinstance(readiness, Mapping):
            status = readiness.get("overall_status")
        else:
            status = getattr(readiness, "overall_status", None)
        self._transition("preflight_started", S.PREFLIGHT,
                         {"readiness_status": status})
        if status == "READY":
            return self._transition("preflight_ready", S.READY,
                                    {"readiness_status": status})
        # Preflight starts and immediately blocks in FAULT-like non-ready state
        # without ever entering ARMED. Keep state FAULT for explicit failure.
        blockers = []
        if isinstance(readiness, Mapping):
            blockers = [item.get("code") for item in readiness.get("blockers", [])]
        return self._transition("preflight_blocked", S.FAULT,
                                {"readiness_status": status, "blockers": blockers})

    def arm(self, authorization: Mapping[str, Any] | Any, *,
            now: str | None = None, ownership_acquired: bool = False) -> S:
        if self.state != S.READY:
            raise InvalidStateTransition(
                f"Cannot arm from {self.state.value}; READY required")
        if not ownership_acquired:
            raise InvalidStateTransition("Cannot arm without exclusive control ownership")
        data = (authorization.to_public_dict()
                if hasattr(authorization, "to_public_dict")
                else dict(authorization or {}))
        if data.get("revoked"):
            self._transition("arm_rejected_revoked", S.FAULT)
            raise InvalidStateTransition("Operator authorization is revoked")
        current = parse_timestamp(now) or datetime.now(timezone.utc)
        expires = parse_timestamp(data.get("expires_at"))
        if expires is None or expires <= current:
            self._transition("authorization_expired", S.AUTHORIZATION_EXPIRED,
                             {"expires_at": data.get("expires_at")})
            raise InvalidStateTransition("Operator authorization is expired")
        if data.get("authorized") is False or data.get("status") in (
                "expired", "revoked", "invalid", "wrong_device", "not_yet_valid"):
            self._transition("arm_rejected_authorization", S.FAULT,
                             {"authorization_status": data.get("status")})
            raise InvalidStateTransition("Operator authorization is not valid")
        if data.get("authorized") is None and data.get("status") not in ("valid", "granted"):
            self._transition("arm_rejected_authorization", S.FAULT,
                             {"authorization_status": data.get("status")})
            raise InvalidStateTransition("Operator authorization is not valid")
        if data.get("device_id") not in (None, self.evidence.get("device_id")):
            if self.evidence.get("device_id") is not None:
                self._transition("arm_rejected_device", S.FAULT)
                raise InvalidStateTransition("Authorization device mismatch")
        self.authorization = {
            key: value for key, value in data.items()
            if not any(secret in key.lower() for secret in
                       ("token", "secret", "password", "credential"))
        }
        self.authorization["checked_at"] = now or iso_now()
        return self._transition("armed", S.ARMED,
                                {"authorization_id": data.get("authorization_id"),
                                 "ownership_acquired": True})

    def begin_activation(self, command_details: Mapping[str, Any] | None = None
                         ) -> S:
        self._check_authorization()
        self.evidence.setdefault("activation", {}).update({
            "command_details": dict(command_details or {}),
            "transmission_recorded": False,
            "readback_matched": False,
            "operating_state_confirmed": False,
            "physical_response_observed": False,
        })
        return self._transition("begin_activation", S.ACTIVATING)

    def record_transmission(self, result: Mapping[str, Any] | Any) -> None:
        if self.state not in (S.ARMED, S.ACTIVATING):
            raise InvalidStateTransition("Transmission result requires ARMED/ACTIVATING")
        data = result if isinstance(result, Mapping) else dict(result)
        classification = data.get("execution_classification")
        if classification is not None and classification not in EXECUTION_CLASSIFICATIONS:
            self.fail("execution_classification_forbidden", category="separation")
            raise InvalidStateTransition(
                "Physical inverter execution classification is unavailable in Phase 5")
        if data.get("physical_transmission"):
            self.fail("physical_transmission_forbidden", category="separation")
            raise InvalidStateTransition(
                "Physical inverter transmission is forbidden in Phase 5")
        activation = self.evidence.setdefault("activation", {})
        activation["transmission_recorded"] = True
        activation["transmission"] = dict(data)
        activation["readback_matched"] = False
        activation["operating_state_confirmed"] = False
        if data.get("outcome") in ("timeout", "timeout_unknown_execution",
                                   "communication_lost", "malformed_response"):
            self._transition("communication_failure", S.COMMUNICATION_LOST,
                             {"outcome": data.get("outcome")})
        elif data.get("outcome") in ("modbus_exception", "rejected"):
            self._transition("transmission_fault", S.FAULT,
                             {"outcome": data.get("outcome")})
        elif data.get("outcome") != "accepted":
            self._transition("transmission_fault", S.FAULT,
                             {"outcome": data.get("outcome")})

    def record_readback(self, *, matched: bool, expected: Any = None,
                        observed: Any = None) -> None:
        if self.state != S.ACTIVATING:
            raise InvalidStateTransition("Readback verification requires ACTIVATING")
        activation = self.evidence.setdefault("activation", {})
        activation["readback_matched"] = bool(matched)
        activation["expected_readback"] = expected
        activation["observed_readback"] = observed
        if not matched:
            self._transition("readback_mismatch", S.READBACK_MISMATCH,
                             {"expected": expected, "observed": observed})

    def confirm_operating_state(self, *, confirmed: bool,
                                evidence: Mapping[str, Any] | None = None) -> None:
        if self.state not in (S.ACTIVATING, S.ACTIVE):
            raise InvalidStateTransition("State confirmation requires ACTIVATING/ACTIVE")
        if self.state == S.ACTIVATING:
            self.evidence.setdefault("activation", {})[
                "operating_state_confirmed"] = bool(confirmed)
            self.evidence["activation"]["state_confirmation_evidence"] = dict(evidence or {})
            if not confirmed:
                self.fail("unexpected_inverter_state", category="state")

    def confirm_physical_response(self, *, observed: bool,
                                  evidence: Mapping[str, Any] | None = None) -> None:
        if self.state != S.ACTIVE:
            raise InvalidStateTransition("Physical response confirmation requires ACTIVE")
        self.evidence["physical_response"] = {
            "observed": bool(observed), "evidence": dict(evidence or {})}

    def complete_activation(self) -> S:
        if self.state != S.ACTIVATING:
            raise InvalidStateTransition("Activation completion requires ACTIVATING")
        activation = self.evidence.get("activation") or {}
        if not activation.get("transmission_recorded"):
            raise InvalidStateTransition("Cannot enter ACTIVE without transmission result")
        if not activation.get("readback_matched"):
            raise InvalidStateTransition("Cannot enter ACTIVE without matched readback")
        if not activation.get("operating_state_confirmed"):
            raise InvalidStateTransition(
                "Cannot enter ACTIVE without independent operating-state confirmation")
        return self._transition("activated", S.ACTIVE, {
            "note": ("Readback and state confirmation do not prove physical "
                     "power target achievement"),
        })

    def begin_restoring(self, restoration_plan: Mapping[str, Any] | None = None) -> S:
        if self.state not in (S.ACTIVE, S.READBACK_MISMATCH):
            raise InvalidStateTransition("Restoring requires ACTIVE or READBACK_MISMATCH")
        self.evidence["restoration"] = {
            "plan": dict(restoration_plan or {}),
            "steps_verified": False,
            "autonomous_state_confirmed": False,
        }
        return self._transition("begin_restoring", S.RESTORING)

    def record_restoration_step(self, verified: bool, detail: Mapping[str, Any] | None = None
                                ) -> None:
        if self.state != S.RESTORING:
            raise InvalidStateTransition("Restoration step requires RESTORING")
        restoration = self.evidence.setdefault("restoration", {})
        restoration.setdefault("steps", []).append({
            "verified": bool(verified), **dict(detail or {})})
        if not verified:
            self._transition("restoration_step_failed", S.RESTORATION_FAILED,
                             dict(detail or {}))
            raise InvalidStateTransition("Restoration step verification failed")

    def complete_restoration(self, *, autonomous_confirmed: bool,
                             evidence: Mapping[str, Any] | None = None) -> S:
        if self.state != S.RESTORING:
            raise InvalidStateTransition("Restoration completion requires RESTORING")
        restoration = self.evidence.setdefault("restoration", {})
        restoration["autonomous_state_confirmed"] = bool(autonomous_confirmed)
        restoration["confirmation_evidence"] = dict(evidence or {})
        if not autonomous_confirmed:
            self._transition("restoration_not_confirmed", S.RESTORATION_FAILED)
            raise InvalidStateTransition("Autonomous operation not independently confirmed")
        restoration["steps_verified"] = True
        return self._transition("restored_autonomous", S.AUTONOMOUS)

    def _check_authorization(self, now: str | None = None) -> None:
        if not self.authorization:
            return
        expires = parse_timestamp(self.authorization.get("expires_at"))
        current = parse_timestamp(now) or datetime.now(timezone.utc)
        if expires is not None and expires <= current:
            self._transition("authorization_expired", S.AUTHORIZATION_EXPIRED,
                             {"expires_at": self.authorization.get("expires_at")})
            raise InvalidStateTransition("Operator authorization expired")

    def check_authorization_expiry(self, *, now: str | None = None) -> S:
        if self.state in (S.ARMED, S.ACTIVATING, S.ACTIVE, S.RESTORING):
            expires = parse_timestamp((self.authorization or {}).get("expires_at"))
            current = parse_timestamp(now) or datetime.now(timezone.utc)
            if expires is not None and expires <= current:
                self._transition("authorization_expired", S.AUTHORIZATION_EXPIRED,
                                 {"expires_at": self.authorization.get("expires_at")})
        return self.state

    def watchdog_timeout(self, detail: Mapping[str, Any] | None = None) -> S:
        if self.state in (S.DISABLED, S.AUTONOMOUS):
            raise InvalidStateTransition("Watchdog timeout not applicable in current state")
        return self._transition("watchdog_timeout", S.WATCHDOG_TIMEOUT,
                                dict(detail or {}))

    def communication_lost(self, detail: Mapping[str, Any] | None = None) -> S:
        if self.state in (S.DISABLED, S.AUTONOMOUS):
            raise InvalidStateTransition("Communication loss not applicable in current state")
        return self._transition("communication_lost", S.COMMUNICATION_LOST,
                                dict(detail or {}))

    def fail(self, reason: str, *, category: str | None = None,
             detail: Mapping[str, Any] | None = None) -> S:
        payload = {"reason": reason, "category": category, **dict(detail or {})}
        if self.state in (S.DISABLED,):
            raise InvalidStateTransition("Cannot fault from DISABLED directly")
        return self._transition("fault", S.FAULT, payload)

    def disable(self) -> S:
        return self._transition("disabled", S.DISABLED)

    def reset(self) -> S:
        if self.state not in (S.DISABLED, S.AUTONOMOUS, S.FAULT,
                              S.COMMUNICATION_LOST, S.AUTHORIZATION_EXPIRED,
                              S.READBACK_MISMATCH, S.WATCHDOG_TIMEOUT,
                              S.RESTORATION_FAILED):
            raise InvalidStateTransition("Reset only permitted from inactive/failure states")
        return self._transition("reset_to_disabled", S.DISABLED) \
            if self.state != S.DISABLED else self.state

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "state": self.state.value,
            "simulated_only": True,
            "execution_classification": self.execution_classification,
            "physical_transmission": False,
            "authorization": dict(self.authorization or {}),
            "evidence": dict(self.evidence),
            "history": [dict(item) for item in self.history],
        }
