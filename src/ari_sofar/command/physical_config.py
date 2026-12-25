"""Static preparation configuration for an isolated per-device physical path.

This loader never opens a serial port, never binds a socket and never enables
writes.  In Phase 6 it requires ``preparation_only = true`` and
``execution_enabled = false`` and binds the policy to an existing configured
gateway channel and exact persistent serial path.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib
from ari_sofar.devices import expand_portable_path
from ari_sofar.gateway.config import GatewayConfig
from ari_sofar.gateway.security import TokenFileError, load_owner_only_token

from .physical import (
    ARI_SERIAL_PATH_PREFIX, PHYSICAL_ENVIRONMENT, PHYSICAL_READBACK_REGISTERS,
    PHASE6_PHYSICAL_EXECUTION_AVAILABLE, PhysicalCommandPolicy,
    PhysicalCommissioningError, PhysicalExecutionDisabledError,
)
from .policy import REVIEWED_BENCH_GROUPS


@dataclass(frozen=True)
class PhysicalCommissioningConfig:
    config_path: str
    policy: PhysicalCommandPolicy
    gateway_channel: str
    expected_serial_path: str
    command_token_file: str
    execution_enabled: bool = False
    preparation_only: bool = True
    physical_execution_available: bool = False


def _resolve(config_path: Path, value: str) -> str:
    path = expand_portable_path(value)
    if not path.is_absolute():
        path = (config_path.parent / path).resolve()
    return str(path)


def load_physical_commissioning_config(
    path: str | Path, *, gateway_config: GatewayConfig,
) -> PhysicalCommissioningConfig:
    if not isinstance(gateway_config, GatewayConfig):
        raise PhysicalCommissioningError(
            "An existing read-only GatewayConfig is required for channel/serial binding")
    config_path = expand_portable_path(path).resolve()
    with config_path.open("rb") as stream:
        data = tomllib.load(stream)
    unknown_top = sorted(set(data) - {"physical"})
    if unknown_top:
        raise PhysicalCommissioningError(
            "Unsupported physical commissioning config top-level field(s): " +
            ", ".join(unknown_top))
    raw = data.get("physical")
    if not isinstance(raw, dict):
        raise PhysicalCommissioningError("Physical config requires [physical]")
    allowed = {
        "environment", "preparation_only", "execution_enabled", "device_id",
        "firmware", "protocol_version", "slave_id", "gateway_channel",
        "expected_serial_path", "allowed_groups", "allow_fc06",
        "command_token_file", "model",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise PhysicalCommissioningError(
            "Unsupported [physical] field(s): " + ", ".join(unknown))
    if raw.get("environment") != PHYSICAL_ENVIRONMENT:
        raise PhysicalCommissioningError(
            f"physical.environment must be {PHYSICAL_ENVIRONMENT!r}")
    preparation_only = raw.get("preparation_only", True)
    if preparation_only is not True:
        raise PhysicalExecutionDisabledError(
            "Phase 6 physical commissioning is preparation-only")
    execution_enabled = raw.get("execution_enabled", False)
    if execution_enabled is not False:
        raise PhysicalExecutionDisabledError(
            "Phase 6 physical execution is disabled and unavailable; "
            "do not enable a physical write endpoint in production")
    device_id = raw.get("device_id")
    firmware = raw.get("firmware")
    protocol_version = raw.get("protocol_version")
    slave_id = raw.get("slave_id", 1)
    for key, value, limit in (
            ("device_id", device_id, 128), ("firmware", firmware, 128),
            ("protocol_version", protocol_version, 64)):
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise PhysicalCommissioningError(
                f"physical.{key} must be bounded non-empty text")
    if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
            not 1 <= slave_id <= 247:
        raise PhysicalCommissioningError("Physical commissioning requires slave_id 1..247")
    channel_id = raw.get("gateway_channel")
    expected_serial_path = raw.get("expected_serial_path")
    if not isinstance(channel_id, str) or not channel_id.strip():
        raise PhysicalCommissioningError("physical.gateway_channel is required")
    if not isinstance(expected_serial_path, str) or \
            not expected_serial_path.startswith(ARI_SERIAL_PATH_PREFIX):
        raise PhysicalCommissioningError(
            "physical.expected_serial_path must be the exact persistent "
            f"{ARI_SERIAL_PATH_PREFIX}... device path")
    channel = gateway_config.channels.get(channel_id)
    if channel is None:
        raise PhysicalCommissioningError(
            "Physical gateway_channel does not exist in the existing read-only "
            "gateway configuration")
    if channel.slave_ids != (slave_id,):
        raise PhysicalCommissioningError(
            "Existing gateway channel must authorize exactly the configured slave_id")
    try:
        policy = PhysicalCommandPolicy(
            device_id=device_id, firmware=firmware,
            protocol_version=protocol_version, slave_id=slave_id,
            gateway_channel=channel_id,
            expected_serial_path=expected_serial_path,
            allowed_groups=tuple(raw.get(
                "allowed_groups", tuple(REVIEWED_BENCH_GROUPS))),
            allow_fc06=raw.get("allow_fc06", False),
            environment=raw.get("environment"),
            model=raw.get("model", "HYD 10KTL-3PH"))
    except PhysicalCommissioningError:
        raise
    # Exact channel + persistent serial-device binding; no alias/fallback.
    policy.validate_serial_binding(
        actual_serial_path=channel.serial_path,
        actual_channel=channel.id)
    for address, width in PHYSICAL_READBACK_REGISTERS:
        if not channel.allows_register_read(slave_id, address, width):
            raise PhysicalCommissioningError(
                f"Existing gateway read allowlist does not authorize required "
                f"physical readback 0x{address:04X}/{width}")
    # Separate owner-only command token, distinct from the production read token.
    token_raw = raw.get("command_token_file")
    if not isinstance(token_raw, str) or not token_raw.strip():
        raise PhysicalCommissioningError(
            "physical.command_token_file is required (separate command credential)")
    command_token_file = _resolve(config_path, token_raw)
    read_token_file = str(Path(gateway_config.server.token_file).expanduser().resolve())
    if Path(command_token_file).resolve() == Path(read_token_file):
        raise PhysicalCommissioningError(
            "Physical command credential file must be separate from the existing "
            "production read-only gateway token file")
    try:
        token = load_owner_only_token(command_token_file)
    except TokenFileError as exc:
        raise PhysicalCommissioningError(
            f"Physical command token file invalid: {exc}") from exc
    if not token:
        raise PhysicalCommissioningError("Physical command token must be non-empty")
    return PhysicalCommissioningConfig(
        config_path=str(config_path), policy=policy,
        gateway_channel=channel_id,
        expected_serial_path=expected_serial_path,
        command_token_file=command_token_file,
        execution_enabled=False, preparation_only=True,
        physical_execution_available=False)
