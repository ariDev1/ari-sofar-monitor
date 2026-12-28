"""Future gateway write-authorization model (simulated, not deployed).

Read-authorized credentials never grant write authority.  A separate write
credential, session-scoped grant, exact register/value allowlist, frequency
limit, replay nonce, expiry and active exclusive ownership are all required.
This module never imports/opens a physical transport or gateway server.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
import time
from typing import Any, Mapping

from ..gateway.security import token_matches
from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.control.models import CommandType
from ari_sofar.control.ownership import (COMMAND_MODES, ControlOwnershipError,
                        ControlOwnershipRegistry)
from ari_sofar.control.registers import PROPOSED_WRITE_FUNCTION_CODE, validate_reviewed_write_target

WRITE_CREDENTIAL_SCOPE = "control_write"
READ_CREDENTIAL_SCOPE = "read_only"


@dataclass(frozen=True)
class WriteCredential:
    key_id: str
    scope: str
    secret: str = field(repr=False)

    def verify(self, presented_secret: str) -> bool:
        return (self.scope == WRITE_CREDENTIAL_SCOPE and
                isinstance(presented_secret, str) and
                token_matches(self.secret, presented_secret))


@dataclass
class WriteAuthorizationGrant:
    grant_id: str
    device_id: str
    slave_id: int
    session_id: str
    function_codes: tuple[int, ...]
    register_ranges: tuple[tuple[int, int], ...]
    value_ranges: dict[str, tuple[float, float]]
    issued_at: str
    expires_at: str
    max_commands: int
    max_rate_per_minute: int
    operator: str
    experiment_id: str
    revoked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id, "device_id": self.device_id,
            "slave_id": self.slave_id, "session_id": self.session_id,
            "function_codes": list(self.function_codes),
            "register_ranges": [list(item) for item in self.register_ranges],
            "value_ranges": {key: list(value) for key, value in self.value_ranges.items()},
            "issued_at": self.issued_at, "expires_at": self.expires_at,
            "max_commands": self.max_commands,
            "max_rate_per_minute": self.max_rate_per_minute,
            "operator": self.operator, "experiment_id": self.experiment_id,
            "revoked": self.revoked, "physical_transmission": False,
        }


@dataclass
class GatewayDecision:
    accepted: bool
    reason: str
    simulated_only: bool = True
    physical_transmission: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted, "reason": self.reason,
            "simulated_only": True, "physical_transmission": False,
            "details": dict(self.details),
        }


def _plan_values(plan) -> dict[str, float]:
    data = plan.to_dict()
    proposed = data.get("proposed_value")
    values: dict[str, float] = {}
    if isinstance(proposed, Mapping):
        for key, value in proposed.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[key] = float(value)
    return values


class SimulatedWriteGateway:
    """Mock write-authorizing gateway; all accepted actions are simulated."""

    def __init__(self, ownership_registry: ControlOwnershipRegistry | None = None,
                 *, clock=time.monotonic):
        self.ownership = ownership_registry or ControlOwnershipRegistry()
        self.clock = clock
        self.used_nonces: dict[str, float] = {}
        self.command_times: dict[str, list[float]] = {}
        self.command_counts: dict[str, int] = {}
        self.decisions: list[GatewayDecision] = []
        self.available = True

    def terminate(self, reason: str = "gateway_process_terminated") -> dict[str, Any]:
        self.available = False
        self.termination_reason = reason
        return {"simulated_only": True, "physical_transmission": False,
                "status": "terminated", "reason": reason}

    def _decide(self, accepted: bool, reason: str, **details) -> GatewayDecision:
        decision = GatewayDecision(accepted=accepted, reason=reason,
                                   details=dict(details))
        self.decisions.append(decision)
        return decision

    def submit(self, plan, *, grant: WriteAuthorizationGrant,
               credential: WriteCredential, presented_secret: str,
               ownership_lease, nonce: str, slave_id: int,
               now: str | None = None, simulated_device=None
               ) -> GatewayDecision:
        current = parse_timestamp(now) or parse_timestamp(iso_now())
        if not self.available:
            return self._decide(False, "simulated_gateway_unavailable")
        if credential.scope != WRITE_CREDENTIAL_SCOPE:
            return self._decide(False, "read_credential_cannot_authorize_write",
                                credential_scope=credential.scope)
        if not credential.verify(presented_secret):
            return self._decide(False, "write_credential_authentication_failed")
        if grant.revoked:
            return self._decide(False, "write_grant_revoked")
        issued = parse_timestamp(grant.issued_at)
        expires = parse_timestamp(grant.expires_at)
        if issued is None or expires is None or expires <= current or issued > current:
            return self._decide(False, "write_grant_expired_or_invalid",
                                expires_at=grant.expires_at)
        if plan.device_id != grant.device_id or slave_id != grant.slave_id:
            return self._decide(False, "device_or_slave_not_authorized")
        if plan.read_only or plan.command_type == CommandType.READ_CURRENT_CONTROL_CONFIGURATION.value:
            return self._decide(False, "read_plan_cannot_be_submitted_as_write")
        if plan.function_code not in grant.function_codes:
            return self._decide(False, "function_code_not_authorized",
                                function_code=plan.function_code)
        if plan.function_code != PROPOSED_WRITE_FUNCTION_CODE:
            return self._decide(False, "write_function_code_not_supported_by_model")
        try:
            validation = validate_reviewed_write_target(
                plan.register_address, plan.register_width, plan.function_code)
        except ValueError as exc:
            return self._decide(False, "register_target_not_reviewed", error=str(exc))
        if not validation["allowed_target"]:
            return self._decide(False, "register_target_not_allowed")
        if (plan.register_address, plan.register_width) not in set(grant.register_ranges):
            return self._decide(False, "register_range_not_authorized",
                                address=hex(plan.register_address),
                                width=plan.register_width)
        values = _plan_values(plan)
        for key, value in values.items():
            allowed = grant.value_ranges.get(key)
            if allowed is None:
                return self._decide(False, "value_field_not_authorized", field=key)
            if not (allowed[0] <= value <= allowed[1]):
                return self._decide(False, "value_outside_authorized_range",
                                    field=key, value=value, allowed=list(allowed))
        if not nonce or nonce in self.used_nonces:
            return self._decide(False, "missing_or_replayed_nonce")
        if grant.session_id not in (None, plan.audit_metadata.get("session_id")) and \
                plan.audit_metadata.get("session_id") is not None:
            return self._decide(False, "session_not_authorized")
        try:
            if not (hashlib.sha256(nonce.encode()).hexdigest()):
                return self._decide(False, "invalid_nonce")
        except Exception:
            return self._decide(False, "invalid_nonce")
        try:
            self.ownership.assert_active(
                ownership_lease, device_id=plan.device_id,
                allowed_modes=COMMAND_MODES, now=self.clock())
            if ownership_lease.mode != "simulated_control":
                return self._decide(False,
                                    "physical_ownership_forbidden_phase4_simulation_only",
                                    mode=ownership_lease.mode)
        except ControlOwnershipError as exc:
            return self._decide(False, "control_ownership_required", error=str(exc))
        count = self.command_counts.get(grant.session_id, 0)
        if count >= grant.max_commands:
            return self._decide(False, "session_command_budget_exhausted")
        now_monotonic = self.clock()
        recent = [stamp for stamp in self.command_times.get(grant.session_id, [])
                  if now_monotonic - stamp < 60.0]
        if len(recent) >= grant.max_rate_per_minute:
            return self._decide(False, "gateway_command_rate_exceeded")
        # Mark nonce/count only after all checks pass.
        self.used_nonces[nonce] = now_monotonic
        self.command_counts[grant.session_id] = count + 1
        recent.append(now_monotonic)
        self.command_times[grant.session_id] = recent
        applied = None
        if simulated_device is not None:
            applied = simulated_device.apply_simulated_write(
                address=plan.register_address, words=list(plan.raw_encoded_words),
                function_code=plan.function_code,
                plan=plan)
            if not applied.get("applied"):
                return self._decide(False, "simulated_device_rejected",
                                    applied=applied)
        return self._decide(
            True, "simulated_write_authorized", function_code=plan.function_code,
            address=plan.register_address, address_hex=f"0x{plan.register_address:04X}",
            width=plan.register_width, simulated_device_applied=bool(applied),
            simulated_only=True, physical_transmission=False)
