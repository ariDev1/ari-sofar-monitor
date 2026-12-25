"""Static configuration for the isolated bench restricted-command gateway.

This configuration is separate from the production read-only gateway config.
It requires an explicitly isolated virtual serial endpoint and refuses
production device identities or real serial/By-ID paths.  It never imports or
deploys onto the production Omarchy gateway.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import tomllib
from typing import Any

from ari_sofar.control.gateway_auth import (WriteAuthorizationGrant,
                                             WRITE_CREDENTIAL_SCOPE)
from ari_sofar.devices import expand_portable_path
from ari_sofar.ems.models import parse_timestamp
from ari_sofar.gateway.config import GatewayConfigurationError
from ari_sofar.gateway.protocol import MAX_REQUEST_BYTES_DEFAULT
from ari_sofar.transport.modbus_rtu import validate_rtu_parameters

from .isolation import BenchIsolationError, validate_bench_isolation
from .policy import (BenchCommandPolicy, BenchPolicyError, EXECUTION_ENVIRONMENT,
                     MAX_GRANT_VALIDITY_S, PRODUCTION_DEVICE_IDS,
                     REVIEWED_BENCH_GROUPS)


@dataclass(frozen=True)
class CommandGatewayServerConfig:
    bind_address: str
    port: int
    protocol_version: str
    command_token_file: str
    allowed_clients: tuple[str, ...]
    max_request_bytes: int = 4096
    max_concurrent_requests: int = 4
    rate_limit_per_second: float = 20.0
    rate_limit_burst: int = 40
    request_timeout_s: float = 5.0
    duplicate_cache_ttl_s: float = 60.0
    duplicate_cache_max_entries: int = 256


@dataclass(frozen=True)
class CommandBenchConfig:
    serial_path: str
    slave_id: int
    environment: str = "virtual_serial_bench"
    serial_baud: int = 9600
    serial_bytesize: int = 8
    serial_parity: str = "N"
    serial_stopbits: int | float = 1
    serial_timeout_s: float = 1.0
    serial_min_gap_ms: float = 20.0
    recovery_window_s: float = 0.1
    isolation: dict[str, Any] | None = None


@dataclass(frozen=True)
class CommandGatewayConfig:
    server: CommandGatewayServerConfig
    bench: CommandBenchConfig
    policy: BenchCommandPolicy
    grants: tuple[WriteAuthorizationGrant, ...] = ()
    token_scope: str = WRITE_CREDENTIAL_SCOPE


def _positive_finite(value, name: str, *, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or \
            not math.isfinite(value) or value <= 0:
        raise GatewayConfigurationError(f"{name} must be a positive finite number")
    if maximum is not None and value > maximum:
        raise GatewayConfigurationError(f"{name} must not exceed {maximum:g}")
    return float(value)


def _positive_int(value, name: str, *, minimum: int = 1,
                  maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise GatewayConfigurationError(f"{name} must be an integer >= {minimum}")
    if maximum is not None and value > maximum:
        raise GatewayConfigurationError(f"{name} must not exceed {maximum}")
    return value


def _resolve_path(config_path: Path, value: str) -> str:
    path = expand_portable_path(value)
    if not path.is_absolute():
        path = (config_path.parent / path).resolve()
    return str(path)


def _parse_grants(raw_grants, policy: BenchCommandPolicy,
                  config_path: Path) -> tuple[WriteAuthorizationGrant, ...]:
    if raw_grants is None:
        return ()
    if not isinstance(raw_grants, list) or not raw_grants:
        raise GatewayConfigurationError("grants must be a non-empty array")
    allowed_functions = {16} | ({6} if policy.allow_fc06 else set())
    allowed_ranges = set(policy.allowed_ranges)
    parsed = []
    seen_sessions = set()
    for index, raw in enumerate(raw_grants):
        if not isinstance(raw, dict):
            raise GatewayConfigurationError(f"grant {index} must be a table")
        allowed_keys = {
            "grant_id", "device_id", "slave_id", "session_id",
            "function_codes", "register_ranges", "value_ranges",
            "issued_at", "expires_at", "max_commands",
            "max_rate_per_minute", "operator", "experiment_id", "revoked",
        }
        unknown = sorted(set(raw) - allowed_keys)
        if unknown:
            raise GatewayConfigurationError(
                f"grant {index}: unsupported field(s): " + ", ".join(unknown))
        grant_id = raw.get("grant_id")
        session_id = raw.get("session_id")
        if not isinstance(grant_id, str) or not grant_id.strip():
            raise GatewayConfigurationError(f"grant {index}: grant_id required")
        if not isinstance(session_id, str) or not session_id.strip():
            raise GatewayConfigurationError(f"grant {index}: session_id required")
        if session_id in seen_sessions:
            raise GatewayConfigurationError(f"grant {index}: duplicate session_id")
        seen_sessions.add(session_id)
        device_id = raw.get("device_id")
        slave_id = raw.get("slave_id")
        try:
            policy.validate_identity(
                device_id=device_id, firmware=policy.firmware, slave_id=slave_id)
        except BenchPolicyError as exc:
            raise GatewayConfigurationError(f"grant {index}: {exc}") from exc
        function_codes = raw.get("function_codes", [16])
        if not isinstance(function_codes, list) or not function_codes or any(
                isinstance(code, bool) or not isinstance(code, int) or
                code not in allowed_functions for code in function_codes):
            raise GatewayConfigurationError(
                f"grant {index}: function_codes outside reviewed bench policy")
        function_codes = tuple(dict.fromkeys(function_codes))
        ranges_raw = raw.get("register_ranges")
        if not isinstance(ranges_raw, list) or not ranges_raw:
            raise GatewayConfigurationError(f"grant {index}: register_ranges required")
        ranges = []
        for item in ranges_raw:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise GatewayConfigurationError(
                    f"grant {index}: invalid register range entry")
            address, width = item
            if isinstance(address, bool) or isinstance(width, bool) or \
                    not isinstance(address, int) or not isinstance(width, int):
                raise GatewayConfigurationError(
                    f"grant {index}: register range values must be integers")
            if (address, width) not in allowed_ranges:
                raise GatewayConfigurationError(
                    f"grant {index}: range 0x{address:04X}/{width} outside policy")
            ranges.append((address, width))
        value_raw = raw.get("value_ranges")
        if not isinstance(value_raw, dict) or not value_raw:
            raise GatewayConfigurationError(f"grant {index}: value_ranges required")
        value_ranges = {}
        for key, bounds in value_raw.items():
            if not isinstance(key, str) or not isinstance(bounds, (list, tuple)) or \
                    len(bounds) != 2:
                raise GatewayConfigurationError(
                    f"grant {index}: invalid value range for {key!r}")
            low, high = bounds
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or
                   not math.isfinite(v) for v in (low, high)) or low > high:
                raise GatewayConfigurationError(
                    f"grant {index}: invalid bounds for {key!r}")
            value_ranges[key] = (low, high)
        issued = parse_timestamp(raw.get("issued_at"))
        expires = parse_timestamp(raw.get("expires_at"))
        if issued is None or expires is None or expires <= issued:
            raise GatewayConfigurationError(
                f"grant {index}: valid issued_at/expires_at required")
        if (expires - issued).total_seconds() > MAX_GRANT_VALIDITY_S:
            raise GatewayConfigurationError(
                f"grant {index}: grant validity exceeds short-lived maximum "
                f"{MAX_GRANT_VALIDITY_S:g} s")
        max_commands = _positive_int(raw.get("max_commands", 20),
                                     "grant max_commands", maximum=10000)
        max_rate = _positive_int(raw.get("max_rate_per_minute", 6),
                                 "grant max_rate_per_minute", maximum=1000)
        operator = raw.get("operator", "bench_operator")
        experiment = raw.get("experiment_id", "bench_experiment")
        if not isinstance(operator, str) or not operator.strip() or \
                not isinstance(experiment, str) or not experiment.strip():
            raise GatewayConfigurationError(
                f"grant {index}: operator/experiment required")
        parsed.append(WriteAuthorizationGrant(
            grant_id=grant_id, device_id=device_id, slave_id=slave_id,
            session_id=session_id, function_codes=function_codes,
            register_ranges=tuple(ranges), value_ranges=value_ranges,
            issued_at=raw["issued_at"], expires_at=raw["expires_at"],
            max_commands=max_commands, max_rate_per_minute=max_rate,
            operator=operator, experiment_id=experiment,
            revoked=bool(raw.get("revoked", False))))
    return tuple(parsed)


def load_command_gateway_config(
    path: str | Path,
    *,
    production_paths=(),
    require_serial_exists: bool = True,
) -> CommandGatewayConfig:
    config_path = expand_portable_path(path).resolve()
    with config_path.open("rb") as stream:
        data = tomllib.load(stream)
    unknown_top = sorted(set(data) - {"server", "bench", "grants"})
    if unknown_top:
        raise GatewayConfigurationError(
            "Unsupported command gateway top-level field(s): " +
            ", ".join(unknown_top))
    server_raw = data.get("server")
    if not isinstance(server_raw, dict):
        raise GatewayConfigurationError("command gateway requires [server]")
    allowed_server = {
        "bind_address", "port", "protocol", "command_token_file",
        "allowed_clients", "max_request_bytes", "max_concurrent_requests",
        "rate_limit_per_second", "rate_limit_burst", "request_timeout_s",
        "duplicate_cache_ttl_s", "duplicate_cache_max_entries",
    }
    unknown_server = sorted(set(server_raw) - allowed_server)
    if unknown_server:
        raise GatewayConfigurationError(
            "Unsupported [server] field(s): " + ", ".join(unknown_server))
    from ari_sofar.gateway.config import is_loopback_host  # local import
    bind_address = server_raw.get("bind_address", "127.0.0.1")
    if not isinstance(bind_address, str) or not bind_address.strip() or \
            not is_loopback_host(bind_address):
        raise GatewayConfigurationError(
            "Bench command gateway bind_address must be loopback only")
    port = _positive_int(server_raw.get("port", 18081), "server.port",
                         maximum=65535)
    protocol = server_raw.get("protocol", "ari-rtu-command-gateway/1")
    if protocol != "ari-rtu-command-gateway/1":
        raise GatewayConfigurationError("Unsupported command gateway protocol version")
    token_file_raw = server_raw.get("command_token_file")
    if not isinstance(token_file_raw, str) or not token_file_raw.strip():
        raise GatewayConfigurationError(
            "server.command_token_file is required (separate write credential)")
    command_token_file = _resolve_path(config_path, token_file_raw)
    allowed_clients_raw = server_raw.get("allowed_clients", ["127.0.0.1/32", "::1/128"])
    if not isinstance(allowed_clients_raw, list) or not allowed_clients_raw:
        raise GatewayConfigurationError("server.allowed_clients must be non-empty")
    import ipaddress
    allowed_clients = []
    for value in allowed_clients_raw:
        if not isinstance(value, str):
            raise GatewayConfigurationError("invalid allowed_clients entry")
        try:
            network = ipaddress.ip_network(value, strict=False)
        except ValueError as exc:
            raise GatewayConfigurationError(f"invalid allowed_clients entry: {value}") from exc
        if not network.is_loopback and str(network) != "127.0.0.0/8":
            # explicit check catches non-loopback networks; loopback networks accepted
            first = network.network_address
            if not first.is_loopback and str(network) not in ("::1/128", "127.0.0.0/8"):
                raise GatewayConfigurationError(
                    "Bench command gateway allowed_clients must be loopback only")
        if network.prefixlen == 0:
            raise GatewayConfigurationError("allowed_clients must not be 0.0.0.0/0")
        if not str(network).startswith(("127.", "::1")):
            raise GatewayConfigurationError(
                "Bench command gateway allowed_clients must be loopback only")
        allowed_clients.append(str(network))
    max_bytes = _positive_int(
        server_raw.get("max_request_bytes", MAX_REQUEST_BYTES_DEFAULT),
        "server.max_request_bytes", minimum=128, maximum=65536)
    max_concurrent = _positive_int(
        server_raw.get("max_concurrent_requests", 4),
        "server.max_concurrent_requests", minimum=1, maximum=32)
    rate = _positive_finite(server_raw.get("rate_limit_per_second", 20.0),
                            "server.rate_limit_per_second", maximum=1000.0)
    burst = _positive_int(server_raw.get("rate_limit_burst", 40),
                          "server.rate_limit_burst", maximum=1000)
    request_timeout = _positive_finite(
        server_raw.get("request_timeout_s", 5.0),
        "server.request_timeout_s", maximum=60.0)
    cache_ttl = _positive_finite(
        server_raw.get("duplicate_cache_ttl_s", 60.0),
        "server.duplicate_cache_ttl_s", maximum=3600.0)
    cache_max = _positive_int(
        server_raw.get("duplicate_cache_max_entries", 256),
        "server.duplicate_cache_max_entries", maximum=10000)

    bench_raw = data.get("bench")
    if not isinstance(bench_raw, dict):
        raise GatewayConfigurationError("command gateway requires [bench]")
    allowed_bench = {
        "environment", "bench_only", "device_id", "firmware", "slave_id",
        "serial_path", "serial_baud", "serial_bytesize", "serial_parity",
        "serial_stopbits", "serial_timeout_s", "serial_min_gap_ms",
        "recovery_window_s", "allow_fc06", "allowed_groups",
        "production_serial_paths",
    }
    unknown_bench = sorted(set(bench_raw) - allowed_bench)
    if unknown_bench:
        raise GatewayConfigurationError(
            "Unsupported [bench] field(s): " + ", ".join(unknown_bench))
    if bench_raw.get("environment") != EXECUTION_ENVIRONMENT:
        raise GatewayConfigurationError(
            "bench.environment must be explicit 'virtual_serial_bench'")
    if bench_raw.get("bench_only") is not True:
        raise GatewayConfigurationError("bench.bench_only must be true")
    device_id = bench_raw.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        raise GatewayConfigurationError("bench.device_id is required")
    if device_id in PRODUCTION_DEVICE_IDS:
        raise GatewayConfigurationError(
            "bench configuration must not reference production inverter identities")
    firmware = bench_raw.get("firmware")
    if not isinstance(firmware, str) or not firmware.strip():
        raise GatewayConfigurationError("bench.firmware is required")
    slave_id = _positive_int(bench_raw.get("slave_id", 1), "bench.slave_id",
                             minimum=1, maximum=247)
    serial_path_raw = bench_raw.get("serial_path")
    if not isinstance(serial_path_raw, str) or not serial_path_raw.strip():
        raise GatewayConfigurationError("bench.serial_path is required")
    excluded_paths = list(production_paths)
    excluded_raw = bench_raw.get("production_serial_paths", [])
    if not isinstance(excluded_raw, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in excluded_raw):
        raise GatewayConfigurationError(
            "bench.production_serial_paths must be a list of non-empty paths")
    excluded_paths.extend(excluded_raw)
    try:
        isolation = validate_bench_isolation(
            serial_path_raw, production_paths=excluded_paths,
            require_exists=require_serial_exists)
    except BenchIsolationError as exc:
        raise GatewayConfigurationError(f"bench isolation failed: {exc}") from exc
    serial_path = isolation["serial_path"]
    serial_baud = _positive_int(bench_raw.get("serial_baud", 9600),
                                "bench.serial_baud", minimum=300, maximum=4000000)
    serial_bytesize = _positive_int(bench_raw.get("serial_bytesize", 8),
                                    "bench.serial_bytesize", minimum=5, maximum=8)
    serial_parity = bench_raw.get("serial_parity", "N")
    serial_stopbits = bench_raw.get("serial_stopbits", 1)
    serial_timeout = _positive_finite(bench_raw.get("serial_timeout_s", 1.0),
                                      "bench.serial_timeout_s", maximum=10.0)
    serial_gap = _positive_finite(bench_raw.get("serial_min_gap_ms", 20.0),
                                  "bench.serial_min_gap_ms", maximum=1000.0)
    recovery = _positive_finite(bench_raw.get("recovery_window_s", 0.1),
                                "bench.recovery_window_s", maximum=60.0)
    try:
        validate_rtu_parameters(
            address=serial_path, slave_id=slave_id, serial_baud=serial_baud,
            serial_bytesize=serial_bytesize, serial_parity=serial_parity,
            serial_stopbits=serial_stopbits, serial_timeout_s=serial_timeout,
            serial_min_gap_ms=serial_gap)
    except Exception as exc:
        raise GatewayConfigurationError(f"bench RTU parameters invalid: {exc}") from exc
    allowed_groups = bench_raw.get(
        "allowed_groups", list(REVIEWED_BENCH_GROUPS))
    if not isinstance(allowed_groups, list) or not allowed_groups:
        raise GatewayConfigurationError("bench.allowed_groups must be non-empty array")
    try:
        policy = BenchCommandPolicy(
            device_id=device_id, firmware=firmware, slave_id=slave_id,
            allowed_groups=tuple(allowed_groups),
            allow_fc06=bool(bench_raw.get("allow_fc06", False)))
    except BenchPolicyError as exc:
        raise GatewayConfigurationError(f"bench policy invalid: {exc}") from exc
    server = CommandGatewayServerConfig(
        bind_address=bind_address, port=port, protocol_version=protocol,
        command_token_file=command_token_file,
        allowed_clients=tuple(allowed_clients),
        max_request_bytes=max_bytes,
        max_concurrent_requests=max_concurrent,
        rate_limit_per_second=rate, rate_limit_burst=burst,
        request_timeout_s=request_timeout,
        duplicate_cache_ttl_s=cache_ttl,
        duplicate_cache_max_entries=cache_max)
    bench = CommandBenchConfig(
        serial_path=serial_path, slave_id=slave_id,
        environment=EXECUTION_ENVIRONMENT,
        serial_baud=serial_baud, serial_bytesize=serial_bytesize,
        serial_parity=serial_parity, serial_stopbits=serial_stopbits,
        serial_timeout_s=serial_timeout, serial_min_gap_ms=serial_gap,
        recovery_window_s=recovery, isolation=isolation)
    grants = _parse_grants(data.get("grants"), policy, config_path)
    return CommandGatewayConfig(server=server, bench=bench, policy=policy,
                                grants=grants)
