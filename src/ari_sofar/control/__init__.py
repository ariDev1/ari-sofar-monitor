"""Control readiness, restricted command planning and simulation boundary.

Phase 4 control research package.  It is transport-free and physically
disabled by default: it prepares and validates Passive Mode command plans,
evaluates control readiness and simulates sessions against an in-memory
device.  No physical Modbus write path exists in this package.
"""
from ari_sofar.control.models import (
    CommandPlan, CommandType, ControlReadinessStatus, ControlSessionState,
    FreshnessClass, ReadinessReport,
)
from ari_sofar.control.freshness import FreshnessPolicy, DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.commands import prepare_command_plan, prepare_combined_passive_plan
from ari_sofar.control.state_machine import ControlSessionStateMachine
from ari_sofar.control.watchdog import SimulatedWatchdog

__all__ = [
    "CommandPlan", "CommandType", "ControlReadinessStatus",
    "ControlSessionState", "FreshnessClass", "ReadinessReport",
    "FreshnessPolicy", "DEFAULT_FRESHNESS_POLICY",
    "evaluate_control_readiness", "prepare_command_plan",
    "prepare_combined_passive_plan", "ControlSessionStateMachine",
    "SimulatedWatchdog",
]


from ari_sofar.control.bms import derive_battery_power_limit, evaluate_bms
from ari_sofar.control.audit import ControlAuditStore
from ari_sofar.control.commands import decode_plan_readback
from ari_sofar.control.gateway_auth import (SimulatedWriteGateway, WriteAuthorizationGrant,
                           WriteCredential)
from ari_sofar.control.ownership import ControlOwnershipRegistry
from ari_sofar.control.rate_limit import WriteRateLimiter, WriteRatePolicy
from ari_sofar.control.reconciliation import SimulatedCommandExecutor
from ari_sofar.control.registers import validate_reviewed_write_target
from ari_sofar.control.restoration import (build_restoration_plan,
                          capture_original_configuration,
                          simulate_restoration)
from ari_sofar.control.sandbox import SimulatedControlSession
from ari_sofar.control.simulated_transport import SimulatedRegisterBank

__all__ += [
    "derive_battery_power_limit", "evaluate_bms", "ControlAuditStore",
    "decode_plan_readback", "SimulatedWriteGateway",
    "WriteAuthorizationGrant", "WriteCredential",
    "ControlOwnershipRegistry", "WriteRateLimiter", "WriteRatePolicy",
    "SimulatedCommandExecutor", "validate_reviewed_write_target",
    "build_restoration_plan", "capture_original_configuration",
    "simulate_restoration", "SimulatedControlSession",
    "SimulatedRegisterBank",
]
