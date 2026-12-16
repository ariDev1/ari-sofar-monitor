"""Isolated virtual-serial bench control session.

Reuses the existing readiness evaluator, command preparation, state machine,
watchdog, rate limiter, restoration planning and audit store, but executes
every register write/readback through the separate HTTP command gateway and a
real Modbus RTU frame over the virtual PTY serial pair.  No method mutates the
simulated register bank directly during a bench session, and every result is
explicitly classified as ``virtual_serial_bench`` (never physical inverter
execution).
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import time
import uuid
from typing import Any, Mapping

from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.commands import prepare_command_plan
from ari_sofar.control.models import (CommandType, ControlSessionState,
                                      OperatorAuthorization)
from ari_sofar.control.rate_limit import WriteRateLimiter, WriteRatePolicy
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.restoration import (
    build_restoration_plan, capture_original_configuration,
)
from ari_sofar.control.state_machine import (
    ControlSessionStateMachine, InvalidStateTransition,
)
from ari_sofar.control.watchdog import SimulatedWatchdog
from ari_sofar.ems.analysis import build_frame
from ari_sofar.ems.models import iso_now
from ari_sofar.ems.simulator import decode_i32, decode_passive_setpoints
from ari_sofar.transport.errors import TransportModbusExceptionError

from .client import CommandGatewayClient, CommandGatewayClientError
from .policy import (BenchCommandPolicy, BenchPolicyError, EXECUTION_ENVIRONMENT,
                     PRODUCTION_DEVICE_IDS)

BENCH_CAPABILITY_EVIDENCE = {
    "remote1_mask": [15, 65535, 65535, 4095],
    "remote3_mask": [0, 1023, 65535, 65535],
    "provenance": {
        "source": "synthetic_bench_capability_fixture",
        "note": "Synthetic bench-only capability fixture; not a production inverter read",
    },
}


def _bench_channel(value, *, timestamp: str, unit: str = "",
                   quality: str = "valid") -> dict[str, Any]:
    return {"value": value, "unit": unit, "observed_at": timestamp,
            "quality": quality, "cycle_id": "bench-cycle-1"}


def build_synthetic_bench_frame(device_id: str, firmware: str, *,
                                now: datetime | None = None,
                                mode: int = 0):
    """Build a synthetic READY-shaped bench frame (never real measurements)."""
    current = now or datetime.now(timezone.utc)
    stamp = current.isoformat()
    channels = {
        "pcc_active_power_total": _bench_channel(-400.0, timestamp=stamp, unit="W"),
        "pcc_active_power_l1": _bench_channel(-100.0, timestamp=stamp, unit="W"),
        "pcc_active_power_l2": _bench_channel(-200.0, timestamp=stamp, unit="W"),
        "pcc_active_power_l3": _bench_channel(-100.0, timestamp=stamp, unit="W"),
        "inverter_active_power_total": _bench_channel(50.0, timestamp=stamp, unit="W"),
        "battery1_voltage": _bench_channel(400.0, timestamp=stamp, unit="V"),
        "battery1_current": _bench_channel(0.2, timestamp=stamp, unit="A"),
        "battery1_power": _bench_channel(80.0, timestamp=stamp, unit="W"),
        "battery1_soc": _bench_channel(55.0, timestamp=stamp, unit="%"),
        "battery1_temperature": _bench_channel(25.0, timestamp=stamp, unit="°C"),
        "dc_bus_voltage": _bench_channel(670.0, timestamp=stamp, unit="V"),
        "inverter_operating_state": _bench_channel(2, timestamp=stamp),
        "energy_management_mode": _bench_channel(mode, timestamp=stamp, unit="mode"),
        "fault_indicators": _bench_channel({
            "active": [], "unknown_active": [], "read_word_count": 30,
            "coverage_complete": True,
            "map_version": "sofar-g3-v1.22-faults/1"}, timestamp=stamp),
        "bms_protection_state": _bench_channel({
            "status": "confirmed_clear", "bit_meanings_status": "documented"},
            timestamp=stamp),
        "battery_charge_limit_w": _bench_channel(500.0, timestamp=stamp, unit="W"),
        "battery_discharge_limit_w": _bench_channel(500.0, timestamp=stamp, unit="W"),
        "bms_charge_permission": _bench_channel("permitted", timestamp=stamp),
        "bms_discharge_permission": _bench_channel("permitted", timestamp=stamp),
        "bms_communication_status": _bench_channel("communicating", timestamp=stamp),
    }
    return build_frame(
        device_id=device_id, device_name=f"{device_id} synthetic bench",
        source="synthetic_virtual_serial_bench",
        channels=channels, cycle_id="bench-cycle-1",
        cycle_started_at=stamp, cycle_completed_at=stamp,
        reference_time=stamp, generated_at=stamp,
        metadata={
            "device_model": "HYD synthetic bench fixture",
            "device_firmware": firmware,
            "cycle_complete": True,
            "cycle_communication_outcome": "success",
            "bench_only": True,
            "physical_inverter_connected": False,
        },
        capabilities={"catalogue": "sofar_hyd_g3",
                      "source": "synthetic_virtual_serial_bench",
                      "bench_only": True})


def bench_authorization(device_id: str, *, operator: str = "bench_operator",
                        experiment_id: str = "bench-phase5",
                        now: datetime | None = None, validity_s: int = 3600,
                        max_commands: int = 50, max_gdes_w: int = 500,
                        max_battery_w: int = 500) -> OperatorAuthorization:
    if device_id in PRODUCTION_DEVICE_IDS:
        raise ValueError("Bench authorization must not reference production inverter")
    current = now or datetime.now(timezone.utc)
    return OperatorAuthorization(
        authorization_id=f"bench-auth-{uuid.uuid4()}",
        operator=operator, device_id=device_id, experiment_id=experiment_id,
        scope="single_experiment_bench_only",
        issued_at=(current - timedelta(seconds=5)).isoformat(),
        expires_at=(current + timedelta(seconds=validity_s)).isoformat(),
        max_commands=max_commands, max_gdes_w=max_gdes_w,
        max_battery_w=max_battery_w, single_session=True)


def decode_bench_readback(plan: Mapping[str, Any],
                          words: list[int]) -> dict[str, Any]:
    width = plan["register_width"]
    address = plan["register_address"]
    command_type = plan["command_type"]
    if len(words) != width:
        return {"raw_words": list(words), "wrong_word_count": True}
    if width == 1 and address == 0x1110:
        return {"energy_storage_mode": words[0]}
    if width == 2 and address == 0x1184:
        return {"timeout_s": words[0], "timeout_action": words[1]}
    if width == 2:
        return {"i32": decode_i32(words)}
    if width == 4 and address == 0x1189:
        return {"blo_w": decode_i32(words[0:2]),
                "bup_w": decode_i32(words[2:4])}
    if width == 6 and address == 0x1187:
        return decode_passive_setpoints(words)
    return {"words": list(words)}


def _matches_proposed(plan: Mapping[str, Any], observed: Mapping[str, Any]) -> bool:
    proposed = plan.get("proposed_value")
    if not isinstance(proposed, Mapping):
        return False
    return all(observed.get(key) == value for key, value in proposed.items())


class BenchControlSession:
    """Run one restricted control flow over the virtual-serial bench gateway."""

    def __init__(self, *, client: CommandGatewayClient,
                 authorization: Any,
                 frame=None, capability_evidence: Mapping[str, Any] | None = None,
                 watchdog: SimulatedWatchdog | None = None,
                 rate_limiter: WriteRateLimiter | None = None,
                 audit_store: ControlAuditStore | None = None,
                 session_id: str | None = None,
                 slave_id: int | None = None,
                 policy: BenchCommandPolicy | None = None,
                 capture_snapshot: bool = True,
                 clock: Any = None):
        self.client = client
        self.policy = policy or client.policy
        if self.policy.device_id in PRODUCTION_DEVICE_IDS:
            raise ValueError("Bench session must not reference production inverter")
        self.device_id = self.policy.device_id
        self.firmware = self.policy.firmware
        self.slave_id = self.policy.slave_id if slave_id is None else slave_id
        self.authorization = authorization
        self.frame = frame or build_synthetic_bench_frame(
            self.device_id, self.firmware)
        self.capability_evidence = dict(
            capability_evidence or BENCH_CAPABILITY_EVIDENCE)
        self.watchdog = watchdog
        self.rate_limiter = rate_limiter or WriteRateLimiter(WriteRatePolicy())
        self.audit_store = audit_store
        self.session_id = session_id or str(uuid.uuid4())
        self.session_active = False
        self.capture_snapshot = bool(capture_snapshot)
        self.events: list[dict[str, Any]] = []
        self.command_reports: list[dict[str, Any]] = []
        self.audit_session_id: str | None = None
        self.state_machine = ControlSessionStateMachine(
            simulated_only=True, session_id=self.session_id,
            execution_classification="virtual_serial_bench")
        self.snapshot = None
        self.logical_clock = 1000.0
        self.clock = clock or (lambda: time.monotonic())
        self._authorization_data = (
            authorization.to_public_dict()
            if hasattr(authorization, "to_public_dict")
            else dict(authorization or {}))

    def _audit_event(self, event_type: str,
                     payload: Mapping[str, Any] | None = None) -> dict:
        data = dict(payload or {})
        data.setdefault("execution_classification", EXECUTION_ENVIRONMENT)
        data.setdefault("physical_transmission", False)
        event = {"event_type": event_type, "sequence": len(self.events) + 1,
                 "timestamp": iso_now(), "payload": data}
        self.events.append(event)
        if self.audit_store is not None and self.audit_session_id is not None:
            self.audit_store.record_event(
                self.audit_session_id, event_type, data)
        return event

    def _result(self, status: str, *, readiness=None, **extra) -> dict[str, Any]:
        result = {
            "session_id": self.session_id,
            "audit_session_id": self.audit_session_id,
            "status": status,
            "state": self.state_machine.state.value,
            "execution_classification": EXECUTION_ENVIRONMENT,
            "physical_transmission": False,
            "bench_only": True,
            "physical_inverter_connected": False,
            "physical_behaviour_proven": False,
            "commands": self.command_reports,
            "state_history": self.state_machine.snapshot()["history"],
            "events": self.events,
            "diagnostics": self.client.diagnostics(),
        }
        if readiness is not None:
            result["readiness"] = (
                readiness.to_dict() if hasattr(readiness, "to_dict") else readiness)
        result.update(extra)
        if self.audit_store is not None and self.audit_session_id is not None:
            result["audit_chain_valid"] = self.audit_store.verify_chain(
                self.audit_session_id)
        return result

    def _capture_snapshot(self) -> dict[str, Any]:
        timeout_words = self.client.readback(0x1184, 2)["raw_words"]
        setpoint_words = self.client.readback(0x1187, 6)["raw_words"]
        mode_words = self.client.readback(0x1110, 1)["raw_words"]
        setpoints = decode_passive_setpoints(setpoint_words)
        readback = {
            "energy_storage_mode": mode_words[0],
            "timeout_s": timeout_words[0],
            "timeout_action": timeout_words[1],
            "gdes_w": setpoints["gdes_w"],
            "blo_w": setpoints["blo_w"],
            "bup_w": setpoints["bup_w"],
            "raw_words": {
                "0x1184": list(timeout_words),
                "0x1187": list(setpoint_words),
                "0x1110": list(mode_words),
            },
        }
        snapshot = capture_original_configuration(
            readback, device_id=self.device_id, firmware=self.firmware,
            provenance={
                "source": "bench_gateway_readback",
                "execution_classification": EXECUTION_ENVIRONMENT,
                "physical_transmission": False,
                "bench_only": True,
            })
        return snapshot

    def _set_plan_function_code(self, plan, function_code: int):
        if function_code == plan.function_code:
            return plan
        if plan.register_address != 0x1110 or plan.register_width != 1 or \
                function_code != 6 or not self.policy.allow_fc06:
            raise BenchPolicyError("FC06 is restricted to the bench mode register")
        cloned = copy.deepcopy(plan)
        cloned.function_code = function_code
        return cloned

    def _readback_and_verify(self, plan, *, expected_state_mode=None):
        readback_envelope = self.client.readback(
            plan.register_address, plan.register_width)
        words = list(readback_envelope["raw_words"])
        observed = decode_bench_readback(plan.to_dict(), words)
        matched = _matches_proposed(plan.to_dict(), observed)
        readback = {
            "matched": matched,
            "raw_words": words,
            "decoded": observed,
            "expected": plan.proposed_value,
            "gateway_response": readback_envelope,
            "physical_transmission": False,
            "execution_classification": EXECUTION_ENVIRONMENT,
        }
        return readback

    def _failure_outcome_from_gateway(self, exc: BaseException,
                                      operation: str = "write") -> dict[str, Any]:
        category = getattr(exc, "gateway_error_category", None)
        envelope = getattr(exc, "gateway_envelope", None)
        if not isinstance(envelope, dict):
            envelope = getattr(exc, "envelope", None) if isinstance(
                getattr(exc, "envelope", None), dict) else {}
        outcome_unknown = bool(getattr(exc, "outcome_unknown", False))
        if category in ("write_outcome_unknown", "gateway_timeout"):
            outcome_unknown = True
        if category in ("connection_lost", "communication_error") and \
                envelope.get("serial_transmission") is True:
            outcome_unknown = True
        if operation == "write" and outcome_unknown:
            outcome = "timeout_unknown_execution"
        elif category == "modbus_exception":
            outcome = "modbus_exception"
        elif isinstance(exc, TransportModbusExceptionError):
            outcome = "modbus_exception"
        else:
            outcome = "rejected"
        return {
            "outcome": outcome,
            "outcome_unknown": bool(outcome_unknown and operation == "write"),
            "error_category": category or getattr(exc, "category", type(exc).__name__),
            "error_message": str(exc),
            "gateway_envelope": dict(envelope),
            "serial_transmission": envelope.get("serial_transmission"),
            "physical_transmission": False,
            "execution_classification": EXECUTION_ENVIRONMENT,
            "no_retry_performed": True,
        }

    def _execute_write_plan(self, plan, *, index: int,
                            expected_state_mode: int | None = None
                            ) -> tuple[dict, dict | None]:
        plan.audit_metadata["session_id"] = self.session_id
        plan.audit_metadata["execution_classification"] = EXECUTION_ENVIRONMENT
        plan.audit_metadata["bench_only"] = True
        rate = self.rate_limiter.evaluate(
            plan, now=self.logical_clock, session_id=self.session_id,
            record=False)
        self._audit_event("command_rate_evaluated",
                          {"command_id": plan.command_id, "rate": rate})
        if not rate["allowed"]:
            return {"status": "RATE_LIMITED", "rate_limit": rate,
                    "plan": plan.to_dict(),
                    "physical_transmission": False,
                    "blocked_before_transmission": True}, None
        if self.watchdog is not None:
            self.watchdog.heartbeat(self.logical_clock)
        write_report: dict[str, Any] = {
            "plan": plan.to_dict(),
            "rate_limit": rate,
            "write_request_id": str(uuid.uuid4()),
            "nonce": str(uuid.uuid4()),
            "physical_transmission": False,
            "execution_classification": EXECUTION_ENVIRONMENT,
        }
        try:
            envelope = self.client.submit_write(
                plan, session_id=self.session_id,
                nonce=write_report["nonce"],
                request_id=write_report["write_request_id"])
        except Exception as exc:
            failure = self._failure_outcome_from_gateway(exc, operation="write")
            write_report.update({
                "status": failure["outcome"],
                "failure": failure,
                "gateway_response": failure.get("gateway_envelope"),
            })
            if self.audit_store is not None and self.audit_session_id:
                self.audit_store.record_command(
                    self.audit_session_id, command=plan,
                    validation_result={
                        "status": failure["outcome"],
                        "group": plan.write_group,
                        "error_category": failure["error_category"]},
                    simulated_transmission_result=failure,
                    execution_classification=EXECUTION_ENVIRONMENT,
                    bench_transaction={
                        "raw_request_hex": failure.get("gateway_envelope", {}).get(
                            "raw_request_hex"),
                        "raw_response_hex": failure.get("gateway_envelope", {}).get(
                            "raw_response_hex"),
                        "response_duration_ms": (failure.get("gateway_envelope", {}).get(
                            "timing") or {}).get("serial_latency_ms"),
                        "outcome": failure["outcome"],
                        "physical_transmission": False,
                        "bench_only": True,
                    })
            return {"status": failure["outcome"], "failure": failure,
                    "plan": plan.to_dict(),
                    "gateway_response": failure.get("gateway_envelope")}, None
        write_report["gateway_response"] = envelope
        write_report["raw_request_hex"] = envelope.get("raw_request_hex")
        write_report["raw_response_hex"] = envelope.get("raw_response_hex")
        write_report["timing"] = envelope.get("timing")
        write_report["status"] = "write_accepted_awaiting_readback"
        # Register readback is a separate authenticated gateway operation.
        readback_report = None
        try:
            readback_report = self._readback_and_verify(
                plan, expected_state_mode=expected_state_mode)
        except Exception as exc:
            failure = self._failure_outcome_from_gateway(exc, operation="readback")
            write_report["status"] = "readback_communication_failed"
            write_report["failure"] = failure
            result = {"status": "readback_communication_failed",
                      "plan": plan.to_dict(), "write": write_report,
                      "failure": failure}
            self._record_audit_command(
                plan, result, envelope,
                readback=None)
            return result, None
        success = bool(readback_report.get("matched"))
        write_report["readback"] = readback_report
        write_report["status"] = ("write_and_readback_matched" if success
                                  else "readback_mismatch")
        result = {
            "status": ("write_and_readback_matched" if success
                       else "readback_mismatch"),
            "plan": plan.to_dict(), "write": write_report,
            "readback": readback_report,
            "gateway_response": envelope,
        }
        self._record_audit_command(plan, result, envelope, readback_report)
        return result, readback_report

    def _record_audit_command(self, plan, result: Mapping[str, Any],
                              envelope: Mapping[str, Any] | None,
                              readback: Mapping[str, Any] | None) -> None:
        self.rate_limiter.evaluate(
            plan, now=self.logical_clock, session_id=self.session_id,
            record=True)
        # Deterministic bench logical pacing respects both the per-key minimum
        # interval and the conservative per-minute command budget without
        # sleeping in tests.  It does not loosen the rate policy itself.
        minimum_pace = max(
            self.rate_limiter.policy.min_command_interval_s, 1.0) + 1.0
        per_minute_pace = 60.0 / max(
            1, self.rate_limiter.policy.max_commands_per_minute)
        self.logical_clock += max(minimum_pace, per_minute_pace)
        report = {
            "plan": plan.to_dict(),
            "execution": dict(result),
            "physical_transmission": False,
            "execution_classification": EXECUTION_ENVIRONMENT,
        }
        self.command_reports.append(report)
        self._audit_event("bench_command_executed", report)
        if self.audit_store is not None and self.audit_session_id:
            envelope = dict(envelope or {})
            timing = envelope.get("timing") or {}
            self.audit_store.record_command(
                self.audit_session_id, command=plan,
                validation_result={
                    "status": result.get("status"),
                    "execution_classification": EXECUTION_ENVIRONMENT,
                    "bench_only": True,
                },
                simulated_transmission_result=envelope,
                simulated_readback=readback,
                state_transitions=self.state_machine.snapshot()["history"],
                watchdog_events=(self.watchdog.snapshot()["events"]
                                 if self.watchdog is not None else None),
                execution_classification=EXECUTION_ENVIRONMENT,
                bench_transaction={
                    "raw_request_hex": envelope.get("raw_request_hex"),
                    "raw_response_hex": envelope.get("raw_response_hex"),
                    "response_duration_ms": timing.get("serial_latency_ms"),
                    "gateway_processing_ms": timing.get("gateway_processing_ms"),
                    "serial_min_gap_ms": timing.get("serial_min_gap_ms"),
                    "outcome": envelope.get("outcome", result.get("status")),
                    "physical_transmission": False,
                    "bench_only": True,
                })

    def _apply_execution_outcome_to_state(self, report: Mapping[str, Any],
                                         readback: Mapping[str, Any] | None
                                         ) -> str | None:
        status = report.get("status")
        if status == "RATE_LIMITED":
            self._audit_event("bench_rate_limited", report)
            return "RATE_LIMITED"
        if status in ("timeout_unknown_execution", "readback_communication_failed"):
            try:
                self.state_machine.record_transmission({
                    "outcome": "timeout_unknown_execution",
                    "execution_classification": EXECUTION_ENVIRONMENT,
                    "physical_transmission": False,
                    "note": "No blind retry; outcome unknown requires operator reconciliation",
                })
            except InvalidStateTransition:
                pass
            return "COMMUNICATION_LOST"
        if status == "modbus_exception":
            try:
                self.state_machine.record_transmission({
                    "outcome": "modbus_exception",
                    "execution_classification": EXECUTION_ENVIRONMENT,
                    "physical_transmission": False,
                })
            except InvalidStateTransition:
                pass
            return "FAULT"
        if status in ("rejected", "communication_error"):
            try:
                self.state_machine.record_transmission({
                    "outcome": "rejected",
                    "execution_classification": EXECUTION_ENVIRONMENT,
                    "physical_transmission": False,
                })
            except InvalidStateTransition:
                pass
            return "FAULT"
        if status == "readback_mismatch":
            try:
                self.state_machine.record_transmission({
                    "outcome": "accepted",
                    "execution_classification": EXECUTION_ENVIRONMENT,
                    "physical_transmission": False,
                    "raw_request_hex": (report.get("gateway_response") or {}).get(
                        "raw_request_hex"),
                    "raw_response_hex": (report.get("gateway_response") or {}).get(
                        "raw_response_hex"),
                })
                self.state_machine.record_readback(
                    matched=False,
                    expected=report.get("readback", {}).get("expected"),
                    observed=report.get("readback", {}).get("decoded"))
            except InvalidStateTransition:
                pass
            return "READBACK_MISMATCH"
        if status == "write_and_readback_matched":
            try:
                self.state_machine.record_transmission({
                    "outcome": "accepted",
                    "execution_classification": EXECUTION_ENVIRONMENT,
                    "physical_transmission": False,
                    "raw_request_hex": (report.get("gateway_response") or {}).get(
                        "raw_request_hex"),
                    "raw_response_hex": (report.get("gateway_response") or {}).get(
                        "raw_response_hex"),
                })
                self.state_machine.record_readback(
                    matched=True,
                    expected=(readback or {}).get("expected"),
                    observed=(readback or {}).get("decoded"))
            except InvalidStateTransition:
                pass
            return None
        return "FAULT"

    def run(self, *, target: Mapping[str, int] | None = None,
            enter_passive: bool = True,
            include_battery_bounds: bool = False,
            fc06_mode: bool = False,
            execute_commands: bool = True,
            failure_scenario: str | None = None) -> dict[str, Any]:
        target = dict(target or {"gdes_w": 0, "blo_w": 100, "bup_w": 100})
        if self.audit_store is not None:
            auth = dict(self._authorization_data)
            auth.setdefault("execution_classification", EXECUTION_ENVIRONMENT)
            auth["physical_transmission"] = False
            self.audit_session_id = self.audit_store.begin_session(
                device_id=self.device_id, firmware=self.firmware,
                operator=auth.get("operator"), authorization=auth,
                execution_classification=EXECUTION_ENVIRONMENT)
        try:
            return self._run(
                target=target, enter_passive=enter_passive,
                include_battery_bounds=include_battery_bounds,
                fc06_mode=fc06_mode, execute_commands=execute_commands,
                failure_scenario=failure_scenario)
        finally:
            if self.session_active:
                try:
                    self.client.stop_session(session_id=self.session_id)
                except Exception:
                    pass
                self.session_active = False
            if self.watchdog is not None:
                self.watchdog.disarm("bench_session_finished")
            if self.audit_store is not None and self.audit_session_id is not None:
                self.audit_store.finish_session(
                    self.audit_session_id, status=self.state_machine.state.value)

    def _run(self, *, target, enter_passive, include_battery_bounds,
             fc06_mode, execute_commands, failure_scenario):
        if isinstance(self._authorization_data.get("device_id"), str) and \
                self._authorization_data["device_id"] != self.device_id:
            self._audit_event("bench_authorization_device_mismatch",
                              {"expected": self.device_id,
                               "authorization_device": self._authorization_data.get(
                                   "device_id")})
            return self._result(
                "AUTHORIZATION_DEVICE_MISMATCH",
                blockers=[{"code": "authorization_device_mismatch"}])
        try:
            start = self.client.start_session(
                session_id=self.session_id, device_id=self.device_id,
                firmware=self.firmware, slave_id=self.slave_id)
        except Exception as exc:
            failure = self._failure_outcome_from_gateway(exc, operation="session")
            self._audit_event("bench_gateway_session_rejected", failure)
            return self._result("GATEWAY_SESSION_REJECTED", failure=failure)
        self.session_active = True
        self._audit_event("bench_gateway_session_started", start)
        if self.capture_snapshot and self.snapshot is None:
            try:
                self.snapshot = self._capture_snapshot()
            except Exception as exc:
                failure = self._failure_outcome_from_gateway(exc, operation="readback")
                self._audit_event("bench_snapshot_capture_failed", failure)
                return self._result("SNAPSHOT_CAPTURE_FAILED", failure=failure)
            self._audit_event("bench_original_configuration_captured",
                              self.snapshot.to_dict())
        readiness = evaluate_control_readiness(
            self.frame, device={
                "id": self.device_id, "firmware": self.firmware,
                "transport": "virtual_serial_bench"},
            capability_evidence=self.capability_evidence,
            operator_authorization=self.authorization,
            ownership_status="bench_exclusive",
            ownership_detail=start.get("ownership"),
            watchdog_status=("simulation_verified"
                             if self.watchdog is not None else "unverified"),
            restoration_plan_status=("prepared" if self.snapshot is not None
                                     else "not_prepared"))
        self._audit_event("readiness_evaluated", readiness.to_dict())
        try:
            self.state_machine.evidence["device_id"] = self.device_id
            self.state_machine.start_preflight(readiness)
        except InvalidStateTransition as exc:
            self._audit_event("preflight_rejected", {"error": str(exc)})
            return self._result(readiness.overall_status, readiness=readiness,
                                blockers=[item.to_dict()
                                          for item in readiness.blockers])
        if self.state_machine.state != ControlSessionState.READY:
            return self._result(readiness.overall_status, readiness=readiness,
                                blockers=[item.to_dict()
                                          for item in readiness.blockers])
        try:
            self.state_machine.arm(self.authorization, ownership_acquired=True)
        except InvalidStateTransition as exc:
            self._audit_event("arming_rejected", {
                "error": str(exc), "state": self.state_machine.state.value})
            return self._result("ARMING_REJECTED", error=str(exc),
                                readiness=readiness)
        self._audit_event("armed", {"authorization_id": self._authorization_data.get(
            "authorization_id")})
        if self.watchdog is not None:
            self.watchdog.arm(self.logical_clock)
        plans = []
        if self.watchdog is not None:
            plans.append(prepare_command_plan(
                CommandType.PREPARE_FALLBACK_CONFIGURATION,
                device_id=self.device_id, firmware=self.firmware,
                transport="virtual_serial_bench",
                timeout_s=self.watchdog.timeout_s,
                timeout_action=self.watchdog.fallback_action))
        if include_battery_bounds:
            plans.append(prepare_command_plan(
                CommandType.PREPARE_COMBINED_BATTERY_BOUNDS,
                device_id=self.device_id, firmware=self.firmware,
                transport="virtual_serial_bench",
                blo_w=target.get("blo_w", 100),
                bup_w=target.get("bup_w", 100)))
        plans.append(prepare_command_plan(
            CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
            device_id=self.device_id, firmware=self.firmware,
            transport="virtual_serial_bench", **target))
        if enter_passive:
            mode_plan = prepare_command_plan(
                CommandType.PREPARE_OPERATING_MODE_TRANSITION,
                device_id=self.device_id, firmware=self.firmware,
                transport="virtual_serial_bench", mode=3)
            if fc06_mode:
                mode_plan = self._set_plan_function_code(mode_plan, 6)
            plans.append(mode_plan)
        try:
            self.state_machine.begin_activation({"commands": len(plans)})
        except InvalidStateTransition as exc:
            return self._result("ACTIVATION_REJECTED", error=str(exc),
                                readiness=readiness)
        for index, plan in enumerate(plans):
            if execute_commands:
                report, readback = self._execute_write_plan(
                    plan, index=index,
                    expected_state_mode=(3 if plan.register_address == 0x1110
                                         and plan.proposed_value.get(
                                             "energy_storage_mode") == 3 else None))
            else:
                report = {"status": "prepared_not_executed",
                          "plan": plan.to_dict(),
                          "physical_transmission": False}
                readback = None
            failure_status = self._apply_execution_outcome_to_state(report, readback)
            if failure_status is not None:
                return self._result(
                    failure_status, readiness=readiness,
                    execution=report.get("execution", report))
            if failure_scenario == "watchdog_timeout" and \
                    plan.register_address == 0x1184 and self.watchdog is not None:
                fired = self.watchdog.tick(
                    self.logical_clock + self.watchdog.timeout_s + 1)
                if fired:
                    self.state_machine.watchdog_timeout(
                        {"simulated_bench_watchdog": fired})
                    return self._result(
                        "WATCHDOG_TIMEOUT", readiness=readiness,
                        watchdog_event=fired)
        # Confirm operating state from the bench gateway mode readback, explicitly
        # marked as synthetic bench state (not physical inverter measurement).
        final_mode = None
        if enter_passive:
            try:
                mode_words = self.client.readback(0x1110, 1)["raw_words"]
                final_mode = mode_words[0]
            except Exception as exc:
                failure = self._failure_outcome_from_gateway(exc, operation="readback")
                try:
                    self.state_machine.record_transmission({
                        "outcome": "timeout_unknown_execution",
                        "execution_classification": EXECUTION_ENVIRONMENT,
                        "physical_transmission": False})
                except InvalidStateTransition:
                    pass
                return self._result("COMMUNICATION_LOST", readiness=readiness,
                                    failure=failure)
        try:
            self.state_machine.confirm_operating_state(
                confirmed=(final_mode == 3) if enter_passive else True,
                evidence={
                    "source": "bench_gateway_mode_readback",
                    "observed_energy_storage_mode": final_mode,
                    "expected_energy_storage_mode": 3 if enter_passive else None,
                    "synthetic_bench_state_only": True,
                    "independent_of_register_write_ack": True,
                    "physical_inverter_measurement": False,
                    "physical_transmission": False,
                    "execution_classification": EXECUTION_ENVIRONMENT,
                })
            if final_mode != 3 and enter_passive:
                return self._result("FAULT", readiness=readiness,
                                    error="bench mode readback did not confirm Passive mode")
            self.state_machine.complete_activation()
        except InvalidStateTransition as exc:
            return self._result("ACTIVATION_REJECTED", error=str(exc),
                                readiness=readiness)
        self.state_machine.confirm_physical_response(
            observed=False,
            evidence={
                "note": ("Virtual serial bench only: no physical inverter "
                         "measurement or physical response was observed"),
                "physical_behaviour_proven": False,
                "execution_classification": EXECUTION_ENVIRONMENT,
                "physical_transmission": False,
            })
        if self.snapshot is None:
            return self._result("BENCH_ACTIVE_NO_RESTORATION_SNAPSHOT",
                                readiness=readiness)
        return self._restore(enter_passive=enter_passive, readiness=readiness)

    def _restoration_plans(self) -> list:
        snapshot = self.snapshot
        return [
            prepare_command_plan(
                CommandType.PREPARE_FALLBACK_CONFIGURATION,
                device_id=self.device_id, firmware=self.firmware,
                transport="virtual_serial_bench",
                timeout_s=snapshot.passive_timeout_s,
                timeout_action=snapshot.passive_timeout_action),
            prepare_command_plan(
                CommandType.PREPARE_COMBINED_PASSIVE_TARGET,
                device_id=self.device_id, firmware=self.firmware,
                transport="virtual_serial_bench",
                gdes_w=snapshot.passive_manual_gdes_w,
                blo_w=snapshot.passive_manual_blo_w,
                bup_w=snapshot.passive_manual_bup_w),
            prepare_command_plan(
                CommandType.PREPARE_OPERATING_MODE_TRANSITION,
                device_id=self.device_id, firmware=self.firmware,
                transport="virtual_serial_bench",
                mode=snapshot.energy_storage_mode),
        ]

    def _restore(self, *, enter_passive, readiness) -> dict[str, Any]:
        restoration_plan = build_restoration_plan(self.snapshot)
        try:
            self.state_machine.begin_restoring(restoration_plan)
        except InvalidStateTransition as exc:
            return self._result("RESTORATION_FAILED", error=str(exc),
                                readiness=readiness)
        steps = []
        for plan in self._restoration_plans():
            report, readback = self._execute_write_plan(plan, index=0)
            steps.append(report)
            failure_status = self._apply_restoration_outcome(
                plan, report, readback)
            if failure_status is not None:
                try:
                    self.state_machine.record_restoration_step(
                        False, {"plan": plan.to_dict(), "execution": report,
                                "failure_status": failure_status})
                except InvalidStateTransition:
                    pass
                return self._result(
                    "RESTORATION_FAILED", readiness=readiness,
                    restoration={"steps": steps, "failure_status": failure_status,
                                 "no_retry_performed": True})
            try:
                self.state_machine.record_restoration_step(
                    True, {"plan": plan.to_dict(),
                           "address": plan.register_address,
                           "width": plan.register_width,
                           "readback": readback})
            except InvalidStateTransition:
                pass
        mode_verified = (self.snapshot.energy_storage_mode ==
                         (steps[-1].get("readback", {}).get("decoded", {})
                          .get("energy_storage_mode")))
        confirmation = {
            "confirmed": bool(mode_verified),
            "source": "virtual_serial_bench_gateway_readback",
            "synthetic_bench_state_only": True,
            "physical_inverter_measurement": False,
            "physical_transmission": False,
            "execution_classification": EXECUTION_ENVIRONMENT,
        }
        try:
            self.state_machine.complete_restoration(
                autonomous_confirmed=bool(mode_verified),
                evidence={"readback": confirmation,
                          "restoration_plan": restoration_plan})
        except InvalidStateTransition as exc:
            return self._result("RESTORATION_FAILED", error=str(exc),
                                readiness=readiness,
                                restoration={"steps": steps})
        return self._result(
            "BENCH_COMPLETED_RESTORED", readiness=readiness,
            restoration={"steps": steps, "confirmation": confirmation,
                         "plan": restoration_plan})

    def _apply_restoration_outcome(self, plan, report,
                                   readback) -> str | None:
        status = report.get("status")
        if status == "write_and_readback_matched":
            return None
        if status in ("timeout_unknown_execution", "readback_communication_failed"):
            return "COMMUNICATION_LOST"
        if status in ("modbus_exception", "rejected", "communication_error"):
            return "FAULT"
        if status == "readback_mismatch":
            return "RESTORATION_FAILED"
        if status == "RATE_LIMITED":
            return "RESTORATION_FAILED"
        return "RESTORATION_FAILED"
