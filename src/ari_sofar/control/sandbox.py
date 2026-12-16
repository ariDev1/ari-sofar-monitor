"""End-to-end simulated control-session orchestration (no physical transport)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
import uuid
from typing import Any, Mapping

from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.commands import prepare_command_plan
from ari_sofar.control.gateway_auth import (SimulatedWriteGateway, WRITE_CREDENTIAL_SCOPE,
                           WriteAuthorizationGrant, WriteCredential)
from ari_sofar.control.models import CommandType, ControlSessionState
from ari_sofar.control.ownership import (ControlOwnershipError, ControlOwnershipRegistry)
from ari_sofar.control.rate_limit import WriteRateLimiter, WriteRatePolicy
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.reconciliation import SimulatedCommandExecutor
from ari_sofar.control.restoration import (build_restoration_plan, capture_original_configuration,
                          simulate_restoration)
from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.control.state_machine import ControlSessionStateMachine, InvalidStateTransition
from ari_sofar.control.watchdog import SimulatedWatchdog


def default_simulation_grant(*, device_id: str, slave_id: int, session_id: str,
                             authorization: Any, now: datetime | None = None,
                             validity_s: int = 300) -> WriteAuthorizationGrant:
    auth = (authorization.to_public_dict()
            if hasattr(authorization, "to_public_dict")
            else dict(authorization or {}))
    current = now or datetime.now(timezone.utc)
    max_battery = int(auth.get("max_battery_w", 500))
    max_gdes = int(auth.get("max_gdes_w", 500))
    return WriteAuthorizationGrant(
        grant_id=str(uuid.uuid4()), device_id=device_id, slave_id=slave_id,
        session_id=session_id,
        function_codes=(16,),
        register_ranges=((0x1110, 1), (0x1184, 2), (0x1187, 6),
                         (0x1189, 4), (0x1187, 2), (0x1189, 2), (0x118B, 2)),
        value_ranges={
            "gdes_w": (-max_gdes, max_gdes),
            "blo_w": (-max_battery, max_battery),
            "bup_w": (-max_battery, max_battery),
            "timeout_s": (0, 65535), "timeout_action": (0, 1),
            "energy_storage_mode": (0, 4),
        },
        issued_at=current.isoformat(),
        expires_at=(current + timedelta(seconds=validity_s)).isoformat(),
        max_commands=int(auth.get("max_commands", 20)) or 20,
        max_rate_per_minute=6,
        operator=auth.get("operator", "simulated_operator"),
        experiment_id=auth.get("experiment_id", "simulation_experiment"))


class SimulatedControlSession:
    """Runs the complete Phase 4 session against in-memory simulated hardware."""

    def __init__(self, *, frame, device_id: str, firmware: str | None,
                 transport: str | None, capability_evidence: Mapping[str, Any],
                 operator_authorization: Any,
                 ownership_registry: ControlOwnershipRegistry | None = None,
                 gateway: SimulatedWriteGateway | None = None,
                 rate_limiter: WriteRateLimiter | None = None,
                 audit_store: ControlAuditStore | None = None,
                 simulated_device: SimulatedRegisterBank | None = None,
                 watchdog: SimulatedWatchdog | None = None,
                 snapshot=None, slave_id: int = 1,
                 grant: WriteAuthorizationGrant | None = None,
                 credential: WriteCredential | None = None,
                 presented_secret: str | None = None,
                 policy=None):
        self.frame = frame
        self.device_id = device_id
        self.firmware = firmware
        self.transport = transport
        self.capability_evidence = dict(capability_evidence)
        self.authorization = operator_authorization
        self.ownership = ownership_registry or ControlOwnershipRegistry()
        self.gateway = gateway or SimulatedWriteGateway(self.ownership)
        self.rate_limiter = rate_limiter or WriteRateLimiter(WriteRatePolicy())
        self.audit_store = audit_store
        self.device = simulated_device or SimulatedRegisterBank()
        self.watchdog = watchdog
        self.slave_id = slave_id
        self.snapshot = snapshot
        self.policy = policy
        self.session_id = str(uuid.uuid4())
        self.state_machine = ControlSessionStateMachine(
            simulated_only=True, session_id=self.session_id)
        self.audit_session_id: str | None = None
        self.lease = None
        self.events: list[dict[str, Any]] = []
        self.command_reports: list[dict[str, Any]] = []
        self.clock_value = 1000.0
        if grant is None or credential is None or presented_secret is None:
            secret = f"sim-secret-{uuid.uuid4()}"
            self.grant = grant or default_simulation_grant(
                device_id=device_id, slave_id=slave_id,
                session_id=self.session_id, authorization=operator_authorization)
            self.credential = credential or WriteCredential(
                key_id="sim-key", scope=WRITE_CREDENTIAL_SCOPE, secret=secret)
            self.presented_secret = presented_secret or secret
        else:
            self.grant = grant
            self.credential = credential
            self.presented_secret = presented_secret

    def _audit_event(self, event_type: str, payload: Mapping[str, Any] | None = None):
        event = {"event_type": event_type, "sequence": len(self.events) + 1,
                 "timestamp": iso_now(), "payload": dict(payload or {})}
        self.events.append(event)
        if self.audit_store is not None and self.audit_session_id is not None:
            self.audit_store.record_event(self.audit_session_id, event_type, payload)
        return event

    def _state_probe(self, expected_mode: int | None = None):
        def probe():
            state = self.device.physical_state
            mode = state.get("energy_storage_mode")
            operating = state.get("operating_state")
            confirmed = operating == 2 and (
                expected_mode is None or mode == expected_mode)
            return {
                "operating_state_confirmed": confirmed,
                "operating_state": operating,
                "energy_storage_mode": mode,
                "unexpected_state": operating != 2,
                "unexpected_mode": (expected_mode is not None and mode != expected_mode),
            }
        return probe

    def _physical_feedback_probe(self):
        def probe():
            state = self.device.physical_state
            if state.get("energy_storage_mode") == 3:
                return {"observed": True, "consistent": True,
                        "simulated_battery_power_w": state.get("battery_power_w"),
                        "note": "synthetic deterministic simulation feedback only"}
            return {"observed": False, "consistent": True}
        return probe

    def run(self, *, target: Mapping[str, int] | None = None,
            enter_passive: bool = True,
            failure_scenario: str | None = None,
            execute_commands: bool = True) -> dict[str, Any]:
        target = dict(target or {"gdes_w": 0, "blo_w": 100, "bup_w": 100})
        if self.audit_store is not None:
            auth = (self.authorization.to_public_dict()
                    if hasattr(self.authorization, "to_public_dict")
                    else dict(self.authorization or {}))
            self.audit_session_id = self.audit_store.begin_session(
                device_id=self.device_id, firmware=self.firmware,
                operator=auth.get("operator"), authorization=auth)
        try:
            return self._run(target=target, enter_passive=enter_passive,
                             failure_scenario=failure_scenario,
                             execute_commands=execute_commands)
        finally:
            if self.lease is not None:
                self.ownership.release(self.lease)
            if self.audit_store is not None and self.audit_session_id is not None:
                self.audit_store.finish_session(
                    self.audit_session_id, status=self.state_machine.state.value)

    def _run(self, *, target, enter_passive, failure_scenario, execute_commands):
        try:
            self.lease = self.ownership.acquire(
                self.device_id, "simulated_control",
                owner_id="ari-simulated-controller", session_id=self.session_id,
                ttl_s=600.0)
        except ControlOwnershipError as exc:
            self._audit_event("ownership_conflict", {"error": str(exc)})
            return {"session_id": self.session_id, "status": "BLOCKED_BY_OWNERSHIP",
                    "state": self.state_machine.state.value,
                    "blockers": [{"code": "control_ownership_conflict",
                                  "detail": str(exc)}],
                    "physical_transmission": False, "simulated_only": True}
        readiness = evaluate_control_readiness(
            self.frame, policy=self.policy, device={
                "id": self.device_id, "firmware": self.firmware,
                "transport": self.transport},
            capability_evidence=self.capability_evidence,
            operator_authorization=self.authorization,
            ownership_status="simulated_exclusive",
            ownership_detail=self.lease.to_dict(),
            watchdog_status=("simulation_verified" if self.watchdog is not None
                             else "unverified"),
            restoration_plan_status=("prepared" if self.snapshot is not None
                                     else "not_prepared"))
        self._audit_event("readiness_evaluated", readiness.to_dict())
        try:
            self.state_machine.evidence["device_id"] = self.device_id
            self.state_machine.start_preflight(readiness)
        except InvalidStateTransition as exc:
            self._audit_event("preflight_rejected", {"error": str(exc)})
            return {"session_id": self.session_id, "status": readiness.overall_status,
                    "state": self.state_machine.state.value,
                    "readiness": readiness.to_dict(),
                    "blockers": [item.to_dict() for item in readiness.blockers],
                    "physical_transmission": False, "simulated_only": True}
        if self.state_machine.state != ControlSessionState.READY:
            return {"session_id": self.session_id, "status": readiness.overall_status,
                    "state": self.state_machine.state.value,
                    "readiness": readiness.to_dict(),
                    "blockers": [item.to_dict() for item in readiness.blockers],
                    "physical_transmission": False, "simulated_only": True}
        if failure_scenario == "authorization_expired":
            auth_copy = (self.authorization.to_public_dict()
                         if hasattr(self.authorization, "to_public_dict")
                         else dict(self.authorization))
            auth_copy["expires_at"] = "2000-01-01T00:00:00+00:00"
            self.authorization = auth_copy
        try:
            self.state_machine.arm(self.authorization, ownership_acquired=True)
        except InvalidStateTransition as exc:
            self._audit_event("arming_rejected", {"error": str(exc),
                                                  "state": self.state_machine.state.value})
            return {"session_id": self.session_id, "status": "ARMING_REJECTED",
                    "state": self.state_machine.state.value,
                    "error": str(exc), "readiness": readiness.to_dict(),
                    "physical_transmission": False, "simulated_only": True}
        self._audit_event("armed", {"authorization_id": self.grant.grant_id})
        if self.watchdog is not None:
            self.watchdog.arm(self.clock_value)
        plans = []
        if self.watchdog is not None:
            plans.append(prepare_command_plan(
                CommandType.PREPARE_FALLBACK_CONFIGURATION,
                device_id=self.device_id, firmware=self.firmware,
                transport=self.transport, timeout_s=self.watchdog.timeout_s,
                timeout_action=self.watchdog.fallback_action))
        plans.append(prepare_command_plan(
            CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
            device_id=self.device_id, firmware=self.firmware,
            transport=self.transport, **target))
        if enter_passive:
            plans.append(prepare_command_plan(
                CommandType.PREPARE_OPERATING_MODE_TRANSITION,
                device_id=self.device_id, firmware=self.firmware,
                transport=self.transport, mode=3))
        try:
            self.state_machine.begin_activation({"commands": len(plans)})
        except InvalidStateTransition as exc:
            return self._result("ACTIVATION_REJECTED", error=str(exc), readiness=readiness)
        executor = SimulatedCommandExecutor(self.device)
        if failure_scenario in ("timeout", "communication_lost", "modbus_exception",
                                "malformed_response"):
            self.device.fault_mode = failure_scenario
        elif failure_scenario == "readback_mismatch":
            self.device.clamp_overrides = {"bup_w": int(target.get("bup_w", 0)) + 100}
        elif failure_scenario == "unexpected_state":
            # Independent operating-state feedback reports an unexpected
            # non-grid state during the session; register writes alone would
            # otherwise look successful.
            self.device.physical_state["operating_state"] = 3
        if failure_scenario == "gateway_terminated":
            self.gateway.terminate()
        for index, plan in enumerate(plans):
            plan.audit_metadata["session_id"] = self.session_id
            rate = self.rate_limiter.evaluate(
                plan, now=self.clock_value, session_id=self.session_id, record=False)
            self._audit_event("command_rate_evaluated",
                              {"plan": plan.command_id, "rate": rate})
            if not rate["allowed"]:
                return self._result("RATE_LIMITED", blockers=[rate], readiness=readiness)
            if self.watchdog is not None:
                self.watchdog.heartbeat(self.clock_value)
            nonce = str(uuid.uuid4())
            decision = self.gateway.submit(
                plan, grant=self.grant, credential=self.credential,
                presented_secret=self.presented_secret, ownership_lease=self.lease,
                nonce=nonce, slave_id=self.slave_id,
                simulated_device=None)
            self._audit_event("gateway_authorization_checked", decision.to_dict())
            if not decision.accepted:
                return self._result("GATEWAY_REJECTED", decision=decision.to_dict(),
                                    readiness=readiness)
            if execute_commands:
                expected_mode = 3 if plan.command_type == (
                    CommandType.PREPARE_OPERATING_MODE_TRANSITION.value) else None
                execution = executor.execute(
                    plan, authorized=True,
                    state_probe=self._state_probe(expected_mode),
                    physical_feedback_probe=self._physical_feedback_probe())
            else:
                execution = {"status": "prepared_not_executed",
                             "stages": {"command_prepared": True,
                                        "command_validated": True,
                                        "command_authorized": True},
                             "simulated_only": True, "physical_transmission": False}
            command_report = {
                "plan": plan.to_dict(), "rate_limit": rate,
                "gateway_decision": decision.to_dict(), "execution": execution,
                "physical_transmission": False,
            }
            self.command_reports.append(command_report)
            self._audit_event("simulated_command_executed", command_report)
            if self.audit_store is not None and self.audit_session_id is not None:
                self.audit_store.record_command(
                    self.audit_session_id, command=plan,
                    validation_result={"stages": execution.get("stages"),
                                       "status": execution.get("status")},
                    simulated_transmission_result=decision.to_dict(),
                    simulated_readback=execution.get("observed_readback"),
                    state_transitions=self.state_machine.snapshot()["history"])
            self.rate_limiter.evaluate(plan, now=self.clock_value,
                                       session_id=self.session_id, record=True)
            self.clock_value += max(self.rate_limiter.policy.min_command_interval_s, 1.0) + 1.0
            if execution["status"] == "timeout_unknown_execution_outcome":
                self.state_machine.record_transmission(
                    {"outcome": "timeout_unknown_execution"})
                return self._result("COMMUNICATION_LOST", execution=execution,
                                    readiness=readiness)
            if execution["status"] in ("modbus_exception", "malformed_response"):
                self.state_machine.record_transmission(
                    {"outcome": execution["status"]})
                return self._result("FAULT", execution=execution, readiness=readiness)
            if execution["status"] == "readback_mismatch":
                self.state_machine.record_transmission({"outcome": "accepted"})
                self.state_machine.record_readback(
                    matched=False, expected=execution.get("expected_readback"),
                    observed=execution.get("observed_readback"))
                return self._result("READBACK_MISMATCH", execution=execution,
                                    readiness=readiness)
            if execution["status"] in ("state_not_confirmed",
                                       "unexpected_operating_state"):
                self.state_machine.record_transmission({"outcome": "accepted"})
                self.state_machine.record_readback(matched=True)
                self.state_machine.confirm_operating_state(
                    confirmed=False, evidence=execution.get("state_evidence"))
                return self._result("FAULT", execution=execution,
                                    readiness=readiness)
            if execution["status"] == "simulated_verified":
                self.state_machine.record_transmission({"outcome": "accepted"})
                self.state_machine.record_readback(matched=True)
        try:
            self.state_machine.confirm_operating_state(
                confirmed=True, evidence=self._state_probe(3 if enter_passive else None)())
            self.state_machine.complete_activation()
        except InvalidStateTransition as exc:
            return self._result("ACTIVATION_REJECTED", error=str(exc),
                                readiness=readiness)
        if failure_scenario == "watchdog_timeout" and self.watchdog is not None:
            self.watchdog.tick(self.clock_value + self.watchdog.timeout_s + 1)
            self.state_machine.watchdog_timeout({"simulated_timeout": True})
            return self._result("WATCHDOG_TIMEOUT", readiness=readiness)
        self.state_machine.confirm_physical_response(
            observed=True, evidence=self._physical_feedback_probe()())
        if failure_scenario == "restoration_failed":
            self.device.fault_mode = "communication_lost"
        if self.snapshot is None:
            return self._result("SIMULATED_ACTIVE_NO_RESTORATION_SNAPSHOT",
                                readiness=readiness)
        try:
            self.state_machine.begin_restoring(build_restoration_plan(self.snapshot))
            restoration = simulate_restoration(
                self.snapshot, self.device,
                independent_autonomous_probe=lambda: {
                    "confirmed": (self.device.physical_state.get(
                        "energy_storage_mode") == self.snapshot.energy_storage_mode
                        and self.device.physical_state.get("operating_state") == 2)})
            self._audit_event("restoration_attempted", restoration)
            if not restoration["verified"]:
                try:
                    self.state_machine.record_restoration_step(
                        False, {"restoration": restoration})
                except InvalidStateTransition:
                    pass
                return self._result("RESTORATION_FAILED",
                                    restoration=restoration, readiness=readiness)
            self.state_machine.record_restoration_step(
                True, {"restoration": restoration})
            self.state_machine.complete_restoration(
                autonomous_confirmed=True,
                evidence={"readback": restoration.get("readback")})
        except InvalidStateTransition as exc:
            return self._result("RESTORATION_FAILED", error=str(exc),
                                readiness=readiness)
        return self._result("COMPLETED_AUTONOMOUS", restoration=restoration,
                            readiness=readiness)

    def _result(self, status: str, *, readiness=None, **extra) -> dict[str, Any]:
        result = {
            "session_id": self.session_id,
            "audit_session_id": self.audit_session_id,
            "status": status,
            "state": self.state_machine.state.value,
            "physical_transmission": False,
            "simulated_only": True,
            "commands": self.command_reports,
            "state_history": self.state_machine.snapshot()["history"],
            "events": self.events,
            **extra,
        }
        if self.audit_store is not None and self.audit_session_id is not None:
            result["audit_chain_valid"] = self.audit_store.verify_chain(
                self.audit_session_id)
        return result
