"""Phase 6 physical command gateway preparation runtime (disabled by design).

Extends the Phase 5 authorization/policy/audit concepts to the configured
physical commissioning target while keeping execution unavailable.  No method
opens a serial port, invokes a write transport, acquires physical ownership or
issues a production write credential.  A valid request can be validated into a
labelled prepared intent; execution always stops at the disabled gate.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Mapping

from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.gateway_auth import WriteAuthorizationGrant
from ari_sofar.control.rate_limit import WriteRateLimiter, WriteRatePolicy

from .physical import (
    PHASE6_PHYSICAL_EXECUTION_AVAILABLE, PHYSICAL_PREPARATION_CLASSIFICATION,
    PhysicalCommandPolicy, PhysicalCommissioningError,
    PhysicalExecutionDisabledError, PhysicalOperatorAuthorization,
    build_physical_restoration_plan, validate_physical_authorization,
    validate_physical_grant, verify_physical_snapshot,
)


@dataclass
class _RatePlanAdapter:
    register_address: int
    register_width: int
    proposed_value: Any


class PhysicalCommandGatewayRuntime:
    """Preparation-only physical authorization/planning gate.

    Execution is deliberately unavailable in Phase 6.  The constructor rejects
    any attempt to request execution; the runtime can validate identity,
    authorization, grants, exact plans, rate/command limits and audit records
    without attaching to or touching the physical gateway channel.
    """

    def __init__(self, *, policy: PhysicalCommandPolicy,
                 authorization: PhysicalOperatorAuthorization | Mapping[str, Any],
                 grant: WriteAuthorizationGrant | Mapping[str, Any],
                 audit_store: ControlAuditStore | None = None,
                 coordination_status: Mapping[str, Any] | None = None,
                 execution_enabled: bool = False,
                 clock=None,
                 wall_clock=None):
        if execution_enabled or PHASE6_PHYSICAL_EXECUTION_AVAILABLE:
            raise PhysicalExecutionDisabledError(
                "Phase 6 physical command gateway execution is disabled and "
                "unavailable in this production preparation")
        if not isinstance(policy, PhysicalCommandPolicy):
            raise PhysicalCommissioningError(
                "PhysicalCommandGatewayRuntime requires PhysicalCommandPolicy")
        if clock is None:
            import time
            clock = time.monotonic
        if wall_clock is None:
            wall_clock = lambda: datetime.now(timezone.utc)
        self.policy = policy
        self.authorization = authorization
        self.grant = grant
        self.audit_store = audit_store
        self.coordination_status = dict(coordination_status or {})
        self.clock = clock
        self.wall_clock = wall_clock
        self.execution_enabled = False
        self._lock = threading.RLock()
        self._used_nonces: set[str] = set()
        self._request_fingerprints: OrderedDict[str, str] = OrderedDict()
        self._prepared_count = 0
        self._prepared_times: list[float] = []
        self._rate_limiter = WriteRateLimiter(WriteRatePolicy())
        self.audit_session_id: str | None = None
        self.events: list[dict[str, Any]] = []

    def _now(self) -> datetime:
        current = self.wall_clock()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current

    def _audit(self, kind: str, payload: Mapping[str, Any]) -> None:
        data = dict(payload)
        data["execution_classification"] = PHYSICAL_PREPARATION_CLASSIFICATION
        data["physical_transmission"] = False
        data["phase6_preparation_only"] = True
        self.events.append({"event": kind, "payload": data})
        if self.audit_store is not None and self.audit_session_id is not None:
            self.audit_store.record_event(self.audit_session_id, kind, data)

    def _failure(self, category: str, message: str, *, request_id: str | None = None,
                 **extra: Any) -> dict[str, Any]:
        result = {
            "request_status": "failure",
            "error_category": category,
            "error_message": message,
            "request_id": request_id,
            "physical_transmission": False,
            "serial_transmission": False,
            "executed": False,
            "phase6_preparation_only": True,
            "physical_execution_available": False,
            "execution_classification": PHYSICAL_PREPARATION_CLASSIFICATION,
            "bench_only": False,
            "physical_inverter_connected": True,
        }
        result.update(extra)
        return result

    def prepare_session(self) -> dict[str, Any]:
        try:
            authorization = validate_physical_authorization(
                self.authorization, self.policy, now=self._now())
            grant = validate_physical_grant(self.grant, self.policy)
        except Exception as exc:
            return self._failure("physical_authorization_rejected", str(exc),
                                 authorization_valid=False)
        if self.audit_store is not None and self.audit_session_id is None:
            auth_public = dict(authorization)
            auth_public.pop("expected_serial_path", None)
            self.audit_session_id = self.audit_store.begin_session(
                device_id=self.policy.device_id, firmware=self.policy.firmware,
                operator=authorization.get("operator"),
                authorization={
                    "authorization_id": authorization.get("authorization_id"),
                    "experiment_id": authorization.get("experiment_id"),
                    "device_id": self.policy.device_id,
                    "firmware": self.policy.firmware,
                    "protocol_version": self.policy.protocol_version,
                    "execution_classification": PHYSICAL_PREPARATION_CLASSIFICATION,
                    "physical_transmission": False,
                },
                execution_classification=PHYSICAL_PREPARATION_CLASSIFICATION)
            self._audit("physical_commissioning_preparation_session", {
                "authorization_id": authorization.get("authorization_id"),
                "device_id": self.policy.device_id,
                "firmware": self.policy.firmware,
                "protocol_version": self.policy.protocol_version,
                "physical_execution_available": False,
                "note": ("Preparation session only; no physical ownership handover "
                         "and no physical transmission"),
            })
        return {
            "request_status": "failure",
            "error_category": "physical_execution_disabled",
            "request_status_note": "prepared_intent_only",
            "status": "PREPARED_NOT_EXECUTABLE",
            "phase6_preparation_only": True,
            "physical_execution_available": False,
            "physical_transmission": False,
            "serial_transmission": False,
            "executed": False,
            "execution_classification": PHYSICAL_PREPARATION_CLASSIFICATION,
            "bench_only": False,
            "physical_inverter_connected": True,
            "policy": self.policy.summary(),
            "authorization": authorization,
            "grant": {key: grant.get(key) for key in (
                "grant_id", "session_id", "device_id", "slave_id",
                "function_codes", "register_ranges", "issued_at", "expires_at",
                "max_commands", "max_rate_per_minute", "revoked",
                "physical_transmission")},
            "audit_session_id": self.audit_session_id,
            "coordination": self.coordination_status or {
                "physical_ownership_handover_performed": False,
                "single_owner_architecture": "existing_ari_gateway_process",
            },
            "note": ("No serial channel is opened and no write is transmitted; "
                     "physical execution requires a separately authorized phase"),
        }

    @staticmethod
    def _plan_mapping(plan: Any) -> dict[str, Any]:
        if hasattr(plan, "to_dict"):
            return plan.to_dict()
        if isinstance(plan, Mapping):
            return dict(plan)
        raise PhysicalCommissioningError("Command plan must be a mapping")

    @staticmethod
    def _plan_values(proposed: Any) -> dict[str, float]:
        if not isinstance(proposed, Mapping):
            return {}
        return {key: float(value) for key, value in proposed.items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)}

    def prepare_plan(self, plan: Any, *, nonce: str, request_id: str) -> dict[str, Any]:
        now = self._now()
        try:
            authorization = validate_physical_authorization(
                self.authorization, self.policy, now=now)
            validate_physical_grant(self.grant, self.policy)
            plan_data = self._plan_mapping(plan)
            group = self.policy.validate_plan(plan_data)
        except Exception as exc:
            return self._failure("physical_policy_or_authorization_rejected",
                                 str(exc), request_id=request_id)
        if not isinstance(request_id, str) or not request_id.strip() or \
                len(request_id) > 128 or any(
                    ord(char) < 32 or ord(char) > 126 for char in request_id):
            return self._failure("invalid_request",
                                 "request_id must be bounded printable text",
                                 request_id=request_id)
        if not isinstance(nonce, str) or not nonce.strip() or len(nonce) > 128 or \
                any(ord(char) < 32 or ord(char) > 126 for char in nonce):
            return self._failure("invalid_request",
                                 "nonce must be bounded printable text",
                                 request_id=request_id)
        fingerprint = repr(sorted(plan_data.items(), key=lambda item: item[0]))
        with self._lock:
            existing = self._request_fingerprints.get(request_id)
            if existing is not None:
                if existing != fingerprint:
                    return self._failure(
                        "request_id_conflict",
                        "request_id already used with a different physical plan",
                        request_id=request_id)
                return self._failure(
                    "physical_execution_disabled",
                    "Duplicate physical preparation request; execution remains disabled",
                    request_id=request_id, duplicate_prepared_intent=True)
            if nonce in self._used_nonces:
                return self._failure("replay_nonce_detected",
                                     "nonce was already used in this preparation session",
                                     request_id=request_id)
            grant = validate_physical_grant(self.grant, self.policy)
            authorization = validate_physical_authorization(
                self.authorization, self.policy, now=now)
            target = (plan_data["register_address"], plan_data["register_width"])
            grant_ranges = {tuple(item) for item in grant["register_ranges"]}
            if target not in grant_ranges:
                return self._failure("register_not_allowed",
                                     "Physical register range not authorized by grant",
                                     request_id=request_id)
            if plan_data["function_code"] not in grant["function_codes"]:
                return self._failure("command_not_authorized",
                                     "Function code not authorized by grant",
                                     request_id=request_id)
            values = self._plan_values(plan_data.get("proposed_value"))
            for key, value in values.items():
                bounds = (grant.get("value_ranges") or {}).get(key)
                if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                    return self._failure("command_not_authorized",
                                         f"Value field {key!r} not authorized",
                                         request_id=request_id)
                if not float(bounds[0]) <= value <= float(bounds[1]):
                    return self._failure(
                        "command_not_authorized",
                        f"Value {key}={value} outside authorized grant range",
                        request_id=request_id)
                if key == "gdes_w" and abs(value) > authorization["max_gdes_w"]:
                    return self._failure(
                        "command_not_authorized",
                        "Gdes exceeds short-lived operator authorization envelope",
                        request_id=request_id)
                if key in ("blo_w", "bup_w") and \
                        abs(value) > authorization["max_battery_w"]:
                    return self._failure(
                        "command_not_authorized",
                        "Battery bound exceeds short-lived operator authorization envelope",
                        request_id=request_id)
            command_budget = min(int(authorization["max_commands"]),
                                 int(grant["max_commands"]))
            if self._prepared_count >= command_budget:
                return self._failure("command_budget_exhausted",
                                     "Physical authorization command budget exhausted",
                                     request_id=request_id)
            adapter = _RatePlanAdapter(
                register_address=plan_data["register_address"],
                register_width=plan_data["register_width"],
                proposed_value=plan_data.get("proposed_value"))
            rate = self._rate_limiter.evaluate(
                adapter, now=self.clock(),
                session_id=str(authorization["authorization_id"]),
                record=False)
            if not rate["allowed"]:
                return self._failure(
                    "rate_limited",
                    "Conservative physical command rate/duplicate policy rejected request",
                    request_id=request_id, rate_decision=rate)
            # Validation succeeded; consume preparation budget/nonce only for
            # a distinct prepared intent, but never transmit or execute.
            self._used_nonces.add(nonce)
            self._request_fingerprints[request_id] = fingerprint
            self._prepared_count += 1
            self._prepared_times.append(self.clock())
            self._rate_limiter.evaluate(
                adapter, now=self.clock(),
                session_id=str(authorization["authorization_id"]),
                record=True)
        intent = {
            "device_id": self.policy.device_id, "firmware": self.policy.firmware,
            "protocol_version": self.policy.protocol_version,
            "gateway_channel": self.policy.gateway_channel,
            "serial_binding_exact": True,
            "command_type": plan_data["command_type"],
            "group": group.name,
            "register_address": plan_data["register_address"],
            "register_width": plan_data["register_width"],
            "function_code": plan_data["function_code"],
            "raw_encoded_words": list(plan_data["raw_encoded_words"]),
            "proposed_value": dict(plan_data.get("proposed_value") or {}),
            "prepared_count": self._prepared_count,
            "command_budget": command_budget,
            "rate_decision": rate,
            "restoration_snapshot_required": True,
            "no_automatic_retry": True,
            "physical_transmission": False,
        }
        self._audit("physical_commissioning_plan_prepared", {
            "request_id": request_id, "prepared_intent": intent,
            "execution_blocked": True,
            "reason": "phase6_physical_execution_disabled",
        })
        if self.audit_store is not None and self.audit_session_id is not None:
            self.audit_store.record_command(
                self.audit_session_id, command=plan_data,
                validation_result={
                    "group": group.name,
                    "phase6_preparation_only": True,
                    "prepared_intent": intent,
                    "execution_blocked": True,
                },
                execution_classification=PHYSICAL_PREPARATION_CLASSIFICATION)
        return self._failure(
            "physical_execution_disabled",
            "Physical command validated and prepared only; Phase 6 execution is "
            "disabled and no serial transmission occurred",
            request_id=request_id,
            prepared_intent=intent,
            execution_gate={
                "enabled": False,
                "phase6_preparation_only": True,
                "physical_execution_available": False,
            },
            restoration_prepared_from_snapshot=False)

    def submit_write(self, plan: Any, *, nonce: str,
                     request_id: str) -> dict[str, Any]:
        return self.prepare_plan(plan, nonce=nonce, request_id=request_id)

    def request_execution(self, plan: Any, *, nonce: str,
                          request_id: str) -> dict[str, Any]:
        result = self.prepare_plan(plan, nonce=nonce, request_id=request_id)
        result["execution_attempt_refused"] = True
        result["reason"] = ("physical_execution_disabled_phase6: no transport "
                            "or coordinator call was made")
        return result

    def build_restoration_plan(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        return build_physical_restoration_plan(snapshot)

    def verify_snapshot(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        return verify_physical_snapshot(snapshot)

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "status": "PREPARED_NOT_EXECUTABLE",
            "phase6_preparation_only": True,
            "physical_execution_available": False,
            "physical_transmission": False,
            "execution_enabled": False,
            "policy": self.policy.summary(),
            "prepared_count": self._prepared_count,
            "audit_session_id": self.audit_session_id,
            "coordination": self.coordination_status or {
                "physical_ownership_handover_performed": False},
            "events": [dict(item) for item in self.events],
        }

    def close(self) -> None:
        if self.audit_store is not None and self.audit_session_id is not None:
            try:
                self.audit_store.record_event(
                    self.audit_session_id,
                    "physical_commissioning_preparation_closed",
                    {"status": "PREPARED_NOT_EXECUTABLE",
                     "physical_execution_available": False,
                     "physical_transmission": False,
                     "execution_classification": PHYSICAL_PREPARATION_CLASSIFICATION})
                self.audit_store.finish_session(
                    self.audit_session_id, status="PREPARED_NOT_EXECUTABLE")
            except Exception:
                pass
