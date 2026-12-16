"""Isolated restricted command gateway and virtual-serial bench (Phase 5).

Nothing in this package can connect to a production inverter or production
gateway: endpoints, credentials, grants, device identities and execution
classification are explicitly separated and bench/PTY isolation fails closed.
"""
from .policy import (
    ALLOWED_EXECUTION_CLASSIFICATIONS, BenchCommandGroup, BenchCommandPolicy,
    BenchPolicyError, COMMAND_ENDPOINT, COMMAND_PROTOCOL_VERSION,
    COMMAND_SESSION_ENDPOINT, COMMAND_STATUS_ENDPOINT, EXECUTION_ENVIRONMENT,
    REVIEWED_BENCH_GROUPS,
)
from .isolation import (BenchIsolationError, canonical_bench_path,
                        validate_bench_isolation)

__all__ = [
    "ALLOWED_EXECUTION_CLASSIFICATIONS", "BenchCommandGroup",
    "BenchCommandPolicy", "BenchPolicyError", "BenchIsolationError",
    "COMMAND_ENDPOINT", "COMMAND_PROTOCOL_VERSION", "COMMAND_SESSION_ENDPOINT",
    "COMMAND_STATUS_ENDPOINT", "EXECUTION_ENVIRONMENT", "REVIEWED_BENCH_GROUPS",
    "canonical_bench_path", "validate_bench_isolation",
]
