"""Strict TOML configuration for the local ARI acquisition owner (Phase 3B).

Read-only by construction: there is no command credential, write scope or
register-write option.  Validation never opens a socket or serial port.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import re
import tomllib
from typing import Any, Mapping

from ..devices import expand_portable_path, resolve_config_path
from ..transport.channel import is_loopback_host

LOCAL_DEVICE_ID = "inverter_home"
LOCAL_DEVICE_IDS = frozenset({"inverter_home", "inverter_lab"})
DEVICE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
# Documented deployment identities for legacy configs that predate the
# optional explicit firmware/protocol_version keys.  Explicit config values
# always take precedence; unknown identities fall back to documented scales.
DEFAULT_DEVICE_FIRMWARE = {
    "inverter_home": ("V120005", "01.36"),
    "inverter_lab": ("V112351", "01.08"),
}
DEFAULT_API_PORT = 18082


class LocalAcquisitionConfigError(ValueError):
    pass


def _finite(value: Any, name: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if minimum is not None and number < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return number


def _integer(value: Any, name: str, *, minimum: int | None = None,
             maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _table(data: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, Mapping):
        raise ValueError(f"[{name}] must be a TOML table")
    return value


def _reject_unknown(table: Mapping[str, Any], allowed: set[str],
                    name: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ValueError(f"{name} has unsupported field(s): " + ", ".join(unknown))


@dataclass(frozen=True)
class LocalGatewayConfig:
    address: str = "127.0.0.1"
    port: int = 8080
    channel: str = "inverter_1"
    slave_id: int = 1
    token_file: str = "/etc/ari-sofar-gateway/token"
    use_tls: bool = False
    ca_file: str | None = None
    network_timeout_s: float = 4.0

    def public_dict(self) -> dict[str, Any]:
        return {
            "address": self.address, "port": self.port,
            "channel": self.channel, "slave_id": self.slave_id,
            "use_tls": self.use_tls, "ca_file": self.ca_file,
            "network_timeout_s": self.network_timeout_s,
            "credential": "owner_only_read_token_file",
            "write_capability": False,
        }


@dataclass(frozen=True)
class LocalApiConfig:
    enabled: bool = False
    bind_address: str = "127.0.0.1"
    port: int = DEFAULT_API_PORT
    token_file: str = "~/.config/ari-sofar-local-acquisition/api.token"
    request_timeout_s: float = 4.0
    max_workers: int = 8
    request_queue_size: int = 64

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled, "bind_address": self.bind_address,
            "port": self.port, "authentication": "bearer_owner_only_token",
            "loopback_only": True, "endpoints": "read_only_snapshot_and_ondemand_read",
            "request_timeout_s": self.request_timeout_s,
            "max_workers": self.max_workers,
            "request_queue_size": self.request_queue_size,
        }


@dataclass(frozen=True)
class LocalPcuCommissioningConfig:
    """Opt-in one-shot PCU selector commissioning endpoint configuration.

    Disabled by default.  When enabled it requires a dedicated local
    commissioning token and a short-lived owner-only authorization file; the
    normal read/snapshot token cannot invoke it.
    """
    enabled: bool = False
    authorization_file: str = (
        "~/.config/ari-sofar-local-acquisition/"
        "pcu-commissioning-authorization.json")
    journal_file: str = (
        "~/.local/state/ari-sofar-local-acquisition/"
        "pcu-selector-restoration.json")
    token_file: str = (
        "~/.config/ari-sofar-local-acquisition/pcu-commissioning.token")
    controller_address: str = "127.0.0.1"
    controller_port: int = 18090
    controller_config_token_file: str = (
        "~/.config/ari-sofar-ems-controller/configuration.token")
    controller_status_token_file: str = (
        "~/.config/ari-sofar-ems-controller/api.token")

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "endpoint": "/v1/pcu-commissioning/{preflight,run,recover}",
            "authentication": "dedicated_owner_only_commissioning_token",
            "authorization_required": True,
            "max_selector_writes_per_transaction": 2,
            "controller_address": self.controller_address,
            "controller_port": self.controller_port,
            "journal_file_name": Path(self.journal_file).name,
            "physical_write_capability": False,
        }


@dataclass(frozen=True)
class LocalPcuDualConfig:
    """Optional automatic PCU 1 / PCU 2 scheduling (disabled by default).

    Requires a dedicated narrowly restricted selector authority and durable
    restoration journal.  Offline validation never opens a serial or network
    connection; no selector writes are enabled unless this section is
    explicitly enabled and wired to the dedicated authority.
    """
    enabled: bool = False
    pcu1_interval_s: float = 30.0
    pcu2_interval_s: float = 60.0
    energy_max_gap_s: float = 90.0
    max_consecutive_failures: int = 3
    max_backoff_s: float = 300.0
    max_actions_per_cycle: int = 3
    trial_duration_s: float = 0.0
    max_selector_transactions: int = 0
    max_selector_writes: int = 0
    trial_state_file: str = (
        "~/.local/state/ari-sofar-local-acquisition/"
        "pcu-dual-trial.json")
    journal_file: str = (
        "~/.local/state/ari-sofar-local-acquisition/"
        "pcu-dual-restoration.json")
    command_token_file: str = (
        "~/.config/ari-sofar-gateway/pcu_telemetry.token")
    continuous_mode: bool = False
    controller_address: str = "127.0.0.1"
    controller_port: int = 18090
    controller_status_token_file: str = (
        "~/.config/ari-sofar-ems-controller/api.token")
    controller_use_tls: bool = False
    controller_ca_file: str | None = None
    readiness_timeout_s: float = 1.0
    readiness_max_age_s: float = 30.0
    readiness_refresh_interval_s: float = 0.20
    readiness_cache_max_age_s: float = 0.50

    def __post_init__(self) -> None:
        bounded = self._bounded_trial_config()
        if self.enabled and not bounded and not self.continuous_mode:
            raise ValueError(
                "pcu_dual.enabled with all zero trial caps requires explicit "
                "pcu_dual.continuous_mode=true authorization (or positive "
                "bounded trial caps)")

    def _bounded_trial_config(self) -> bool:
        return bool(
            float(self.trial_duration_s or 0) > 0 or
            int(self.max_selector_transactions or 0) > 0 or
            int(self.max_selector_writes or 0) > 0)

    def activation_mode(self) -> str:
        if not self.enabled:
            return "disabled"
        if self._bounded_trial_config():
            return "bounded_trial"
        return "continuous_unbounded" if self.continuous_mode else "disabled"

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "pcu1_interval_s": self.pcu1_interval_s,
            "pcu2_interval_s": self.pcu2_interval_s,
            "energy_max_gap_s": self.energy_max_gap_s,
            "max_consecutive_failures": self.max_consecutive_failures,
            "max_backoff_s": self.max_backoff_s,
            "max_actions_per_cycle": self.max_actions_per_cycle,
            "trial_duration_s": self.trial_duration_s,
            "max_selector_transactions": self.max_selector_transactions,
            "max_selector_writes": self.max_selector_writes,
            "continuous_mode": self.continuous_mode,
            "activation_mode": self.activation_mode(),
            "trial_state_file_name": Path(self.trial_state_file).name,
            "journal_file_name": Path(self.journal_file).name,
            "controller_address": self.controller_address,
            "controller_port": self.controller_port,
            "controller_use_tls": self.controller_use_tls,
            "controller_ca_file": self.controller_ca_file,
            "controller_status_credential": (
                "owner_only_controller_status_token_file"),
            "readiness_timeout_s": self.readiness_timeout_s,
            "readiness_max_age_s": self.readiness_max_age_s,
            "readiness_refresh_interval_s":
                self.readiness_refresh_interval_s,
            "readiness_cache_max_age_s": self.readiness_cache_max_age_s,
            "readiness_refresh_mode": "background_bounded_cache",
            "ems_execution_readiness_required": True,
            "execution_readiness_endpoint": "/v1/execution",
            "selector_authority": (
                "dedicated_pcu_telemetry_control_exact_0x6044_fc16_1_2"),
            "requires_active_autonomous_control_lease": True,
            "max_selector_writes_per_transaction": 2,
            "physical_write_capability": False,
        }


@dataclass(frozen=True)
class LocalEventLogConfig:
    max_bytes: int = 8 * 1024 * 1024
    max_files: int = 8
    fsync: bool = True


@dataclass(frozen=True)
class LocalRecordingConfig:
    enabled: bool = True
    # summaries (default): RAM ring + compact minute/hour/day summaries.
    # legacy: previous continuous SQLite recorder (explicit rollback only).
    # off: RAM live state only; explicit operator sessions remain available.
    mode: str = "summaries"
    history_seconds: float = 900.0
    minute_retention_days: int = 7
    hour_retention_days: int = 730
    day_retention_days: int = 3650
    energy_checkpoint_interval_s: float = 60.0
    session_max_duration_s: float = 3600.0
    session_max_bytes: int = 64 * 1024 * 1024
    retention_hours: float = 48.0
    max_rows: int = 4_000_000
    prune_interval_s: float = 60.0

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "history_seconds": self.history_seconds,
            "minute_retention_days": self.minute_retention_days,
            "hour_retention_days": self.hour_retention_days,
            "day_retention_days": self.day_retention_days,
            "energy_checkpoint_interval_s": self.energy_checkpoint_interval_s,
            "session_max_duration_s": self.session_max_duration_s,
            "session_max_bytes": self.session_max_bytes,
            "legacy_continuous": self.mode == "legacy",
            "retention_hours": self.retention_hours,
            "max_rows": self.max_rows,
            "prune_interval_s": self.prune_interval_s,
            "storage": ("ram_ring_and_compact_sqlite_summaries"
                        if self.mode == "summaries" else
                        "owner_only_sqlite" if self.mode == "legacy" else
                        "ram_only"),
            "source": "existing_local_acquisition_snapshots",
            "additional_modbus_requests": False,
        }


@dataclass(frozen=True)
class LocalAcquisitionConfig:
    enabled: bool
    device_id: str
    owner_id: str
    catalogue_id: str
    catalogue_version: str
    gateway: LocalGatewayConfig
    api: LocalApiConfig
    state_dir: str
    firmware: str | None = None
    protocol_version: str | None = None
    poll_interval_s: float = 1.0
    state_interval_s: float = 3.0
    dc_bus_interval_s: float = 3.0
    mode_interval_s: float = 5.0
    battery_limits_interval_s: float = 5.0
    passive_fault_bms_interval_s: float = 5.0
    pcu_interval_s: float = 30.0
    pcu_identity_interval_s: float = 300.0
    pcu_enabled: bool = True
    pcu_selected_identity_enabled: bool = False
    mask_refresh_s: float = 300.0
    cycle_budget_s: float = 0.90
    on_demand_margin_s: float = 0.05
    max_control_blocks_per_cycle: int = 3
    snapshot_max_age_s: float = 3.0
    ownership_ttl_s: float = 30.0
    event_log: LocalEventLogConfig = field(default_factory=LocalEventLogConfig)
    recording: LocalRecordingConfig = field(default_factory=LocalRecordingConfig)
    pcu_commissioning: LocalPcuCommissioningConfig = field(
        default_factory=LocalPcuCommissioningConfig)
    pcu_dual: LocalPcuDualConfig = field(default_factory=LocalPcuDualConfig)
    config_path: str | None = None
    config_digest: str | None = None

    @property
    def state_path(self) -> Path:
        return expand_portable_path(self.state_dir) / "state.json"

    @property
    def history_path(self) -> Path:
        return expand_portable_path(self.state_dir) / "measurements.sqlite3"

    @property
    def ownership_path(self) -> Path:
        return expand_portable_path(self.state_dir) / "ownership.json"

    @property
    def events_dir(self) -> Path:
        return expand_portable_path(self.state_dir) / "events"

    @property
    def pcu_last_verified_path(self) -> Path:
        return (expand_portable_path(self.state_dir) /
                "pcu-investigation-last-verified.json")

    @property
    def pcu_selected_identity_path(self) -> Path:
        return (expand_portable_path(self.state_dir) /
                "pcu-selected-identity.json")

    @property
    def pcu_dual_last_verified_path(self) -> Path:
        return (expand_portable_path(self.state_dir) /
                "pcu-dual-last-verified.json")

    @property
    def resolved_api_token_file(self) -> str:
        return str(expand_portable_path(self.api.token_file))

    def public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "device_id": self.device_id,
            "owner_id": self.owner_id,
            "catalogue_id": self.catalogue_id,
            "catalogue_version": self.catalogue_version,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "poll_interval_s": self.poll_interval_s,
            "state_interval_s": self.state_interval_s,
            "dc_bus_interval_s": self.dc_bus_interval_s,
            "mode_interval_s": self.mode_interval_s,
            "battery_limits_interval_s": self.battery_limits_interval_s,
            "passive_fault_bms_interval_s": self.passive_fault_bms_interval_s,
            "pcu_interval_s": self.pcu_interval_s,
            "pcu_identity_interval_s": self.pcu_identity_interval_s,
            "pcu_enabled": self.pcu_enabled,
            "pcu_selected_identity_enabled":
                self.pcu_selected_identity_enabled,
            "mask_refresh_s": self.mask_refresh_s,
            "cycle_budget_s": self.cycle_budget_s,
            "on_demand_margin_s": self.on_demand_margin_s,
            "max_control_blocks_per_cycle": self.max_control_blocks_per_cycle,
            "snapshot_max_age_s": self.snapshot_max_age_s,
            "ownership_ttl_s": self.ownership_ttl_s,
            "state_dir": str(expand_portable_path(self.state_dir)),
            "gateway": self.gateway.public_dict(),
            "api": self.api.public_dict(),
            "event_log": {
                "max_bytes": self.event_log.max_bytes,
                "max_files": self.event_log.max_files,
                "fsync": self.event_log.fsync,
            },
            "recording": self.recording.public_dict(),
            "pcu_commissioning": self.pcu_commissioning.public_dict(),
            "pcu_dual": self.pcu_dual.public_dict(),
            "read_only": True,
            "physical_write_capability": False,
            "command_credentials_configured": False,
        }


def _load_gateway(data: Mapping[str, Any], config_path: Path) -> LocalGatewayConfig:
    raw = _table(data, "gateway")
    _reject_unknown(raw, {
        "address", "port", "channel", "slave_id", "token_file",
        "use_tls", "ca_file", "network_timeout_s"}, "gateway")
    address = _string(raw.get("address", "127.0.0.1"), "gateway.address")
    port = _integer(raw.get("port", 8080), "gateway.port", minimum=1,
                    maximum=65535)
    channel = _string(raw.get("channel", "inverter_1"), "gateway.channel")
    slave_id = _integer(raw.get("slave_id", 1), "gateway.slave_id",
                        minimum=1, maximum=247)
    token_file = _string(raw.get("token_file", "/etc/ari-sofar-gateway/token"),
                         "gateway.token_file")
    use_tls = _boolean(raw.get("use_tls", False), "gateway.use_tls")
    ca_file = raw.get("ca_file")
    if ca_file is not None:
        ca_file = _string(ca_file, "gateway.ca_file")
    token_file = str(resolve_config_path(config_path, token_file))
    if ca_file is not None:
        ca_file = str(resolve_config_path(config_path, ca_file))
    if use_tls and not ca_file:
        raise ValueError("gateway.ca_file is required when gateway.use_tls is true")
    if not use_tls and not is_loopback_host(address):
        raise ValueError(
            "Plaintext gateway HTTP is permitted only on loopback; use TLS "
            "for non-loopback endpoints")
    timeout_s = _finite(raw.get("network_timeout_s", 4.0),
                        "gateway.network_timeout_s", minimum=0.1, maximum=60.0)
    return LocalGatewayConfig(
        address=address, port=port, channel=channel, slave_id=slave_id,
        token_file=token_file, use_tls=use_tls, ca_file=ca_file,
        network_timeout_s=timeout_s)


def _load_api(data: Mapping[str, Any], config_path: Path) -> LocalApiConfig:
    raw = _table(data, "api")
    _reject_unknown(raw, {"enabled", "bind_address", "port", "token_file",
                          "request_timeout_s", "max_workers",
                          "request_queue_size"}, "api")
    enabled = _boolean(raw.get("enabled", False), "api.enabled")
    bind_address = _string(raw.get("bind_address", "127.0.0.1"),
                           "api.bind_address")
    if not is_loopback_host(bind_address):
        raise ValueError("api.bind_address must be loopback")
    port = _integer(raw.get("port", DEFAULT_API_PORT), "api.port",
                    minimum=1, maximum=65535)
    token_file = _string(
        raw.get("token_file", "~/.config/ari-sofar-local-acquisition/api.token"),
        "api.token_file")
    request_timeout_s = _finite(raw.get("request_timeout_s", 4.0),
                                "api.request_timeout_s", minimum=0.1,
                                maximum=30.0)
    max_workers = _integer(raw.get("max_workers", 8), "api.max_workers",
                           minimum=1, maximum=64)
    request_queue_size = _integer(
        raw.get("request_queue_size", 64), "api.request_queue_size",
        minimum=1, maximum=1024)
    token_file = str(resolve_config_path(config_path, token_file))
    return LocalApiConfig(enabled=enabled, bind_address=bind_address, port=port,
                          token_file=token_file,
                          request_timeout_s=request_timeout_s,
                          max_workers=max_workers,
                          request_queue_size=request_queue_size)


def _load_event_log(data: Mapping[str, Any]) -> LocalEventLogConfig:
    raw = _table(data, "event_log")
    _reject_unknown(raw, {"max_bytes", "max_files", "fsync"}, "event_log")
    return LocalEventLogConfig(
        max_bytes=_integer(raw.get("max_bytes", 8 * 1024 * 1024),
                           "event_log.max_bytes", minimum=256,
                           maximum=256 * 1024 * 1024),
        max_files=_integer(raw.get("max_files", 8), "event_log.max_files",
                           minimum=1, maximum=64),
        fsync=_boolean(raw.get("fsync", True), "event_log.fsync"))


def _load_recording(data: Mapping[str, Any]) -> LocalRecordingConfig:
    raw = _table(data, "recording")
    _reject_unknown(raw, {
        "enabled", "mode", "legacy_continuous", "history_seconds",
        "minute_retention_days", "hour_retention_days",
        "day_retention_days", "energy_checkpoint_interval_s",
        "session_max_duration_s", "session_max_bytes",
        "retention_hours", "max_rows", "prune_interval_s"}, "recording")
    mode = raw.get("mode", "summaries")
    if not isinstance(mode, str) or mode not in ("summaries", "legacy", "off"):
        raise ValueError("recording.mode must be summaries, legacy or off")
    if "legacy_continuous" in raw:
        legacy = _boolean(raw["legacy_continuous"], "recording.legacy_continuous")
        if "mode" in raw and legacy != (mode == "legacy"):
            raise ValueError("recording.mode conflicts with legacy_continuous")
        if "mode" not in raw:
            mode = "legacy" if legacy else "summaries"
    history_seconds = _finite(
        raw.get("history_seconds", 900.0), "recording.history_seconds",
        minimum=60.0, maximum=3600.0)
    minute_days = _integer(
        raw.get("minute_retention_days", 7), "recording.minute_retention_days",
        minimum=1, maximum=90)
    hour_days = _integer(
        raw.get("hour_retention_days", 730), "recording.hour_retention_days",
        minimum=minute_days, maximum=3650)
    day_days = _integer(
        raw.get("day_retention_days", 3650), "recording.day_retention_days",
        minimum=hour_days, maximum=36500)
    session_duration = _finite(
        raw.get("session_max_duration_s", 3600.0),
        "recording.session_max_duration_s", minimum=1.0, maximum=86400.0)
    session_bytes = _integer(
        raw.get("session_max_bytes", 64 * 1024 * 1024),
        "recording.session_max_bytes", minimum=64 * 1024,
        maximum=1024 * 1024 * 1024)
    return LocalRecordingConfig(
        enabled=_boolean(raw.get("enabled", True), "recording.enabled"),
        mode=mode,
        history_seconds=history_seconds,
        minute_retention_days=minute_days,
        hour_retention_days=hour_days,
        day_retention_days=day_days,
        energy_checkpoint_interval_s=_finite(
            raw.get("energy_checkpoint_interval_s", 60.0),
            "recording.energy_checkpoint_interval_s", minimum=1.0,
            maximum=3600.0),
        session_max_duration_s=session_duration,
        session_max_bytes=session_bytes,
        retention_hours=_finite(
            raw.get("retention_hours", 48.0), "recording.retention_hours",
            minimum=1.0, maximum=720.0),
        max_rows=_integer(raw.get("max_rows", 4_000_000),
                          "recording.max_rows", minimum=100,
                          maximum=50_000_000),
        prune_interval_s=_finite(
            raw.get("prune_interval_s", 60.0),
            "recording.prune_interval_s", minimum=1.0, maximum=3600.0))


def _load_pcu_commissioning(data: Mapping[str, Any],
                            config_path: Path) -> LocalPcuCommissioningConfig:
    if "pcu_commissioning" not in data:
        return LocalPcuCommissioningConfig()
    raw = _table(data, "pcu_commissioning")
    _reject_unknown(raw, {
        "enabled", "authorization_file", "journal_file", "token_file",
        "controller_address", "controller_port",
        "controller_config_token_file", "controller_status_token_file"},
        "pcu_commissioning")
    enabled = _boolean(raw.get("enabled", False), "pcu_commissioning.enabled")
    def path_value(key: str, default: str) -> str:
        return str(resolve_config_path(
            config_path,
            _string(raw.get(key, default), f"pcu_commissioning.{key}")))
    authorization_file = path_value(
        "authorization_file", LocalPcuCommissioningConfig.authorization_file)
    journal_file = path_value(
        "journal_file", LocalPcuCommissioningConfig.journal_file)
    token_file = path_value(
        "token_file", LocalPcuCommissioningConfig.token_file)
    controller_address = _string(
        raw.get("controller_address", "127.0.0.1"),
        "pcu_commissioning.controller_address")
    if not is_loopback_host(controller_address):
        raise ValueError(
            "pcu_commissioning.controller_address must be loopback")
    controller_port = _integer(
        raw.get("controller_port", 18090),
        "pcu_commissioning.controller_port", minimum=1, maximum=65535)
    controller_token_file = path_value(
        "controller_config_token_file",
        LocalPcuCommissioningConfig.controller_config_token_file)
    controller_status_token_file = path_value(
        "controller_status_token_file",
        LocalPcuCommissioningConfig.controller_status_token_file)
    return LocalPcuCommissioningConfig(
        enabled=enabled, authorization_file=authorization_file,
        journal_file=journal_file, token_file=token_file,
        controller_address=controller_address,
        controller_port=controller_port,
        controller_config_token_file=controller_token_file,
        controller_status_token_file=controller_status_token_file)


def _load_pcu_dual(data: Mapping[str, Any],
                   config_path: Path) -> LocalPcuDualConfig:
    if "pcu_dual" not in data:
        return LocalPcuDualConfig()
    raw = _table(data, "pcu_dual")
    _reject_unknown(raw, {
        "enabled", "pcu1_interval_s", "pcu2_interval_s",
        "energy_max_gap_s", "max_consecutive_failures", "max_backoff_s",
        "max_actions_per_cycle", "trial_duration_s",
        "max_selector_transactions", "max_selector_writes",
        "trial_state_file", "journal_file", "command_token_file",
        "continuous_mode", "controller_address", "controller_port",
        "controller_status_token_file", "controller_use_tls",
        "controller_ca_file", "readiness_timeout_s",
        "readiness_max_age_s", "readiness_refresh_interval_s",
        "readiness_cache_max_age_s"},
        "pcu_dual")
    enabled = _boolean(raw.get("enabled", False), "pcu_dual.enabled")
    continuous_mode = _boolean(
        raw.get("continuous_mode", False),
        "pcu_dual.continuous_mode")
    controller_address = _string(
        raw.get("controller_address", "127.0.0.1"),
        "pcu_dual.controller_address")
    if not is_loopback_host(controller_address):
        raise ValueError("pcu_dual.controller_address must be loopback")
    controller_port = _integer(
        raw.get("controller_port", 18090),
        "pcu_dual.controller_port", minimum=1, maximum=65535)
    controller_status_token_file = str(resolve_config_path(
        config_path,
        _string(raw.get("controller_status_token_file",
                        "~/.config/ari-sofar-ems-controller/api.token"),
                "pcu_dual.controller_status_token_file")))
    controller_use_tls = _boolean(
        raw.get("controller_use_tls", False),
        "pcu_dual.controller_use_tls")
    controller_ca_raw = raw.get("controller_ca_file")
    controller_ca_file = None
    if controller_ca_raw is not None:
        controller_ca_file = str(resolve_config_path(
            config_path,
            _string(controller_ca_raw, "pcu_dual.controller_ca_file")))
    if controller_use_tls and not controller_ca_file:
        raise ValueError(
            "pcu_dual.controller_ca_file is required when "
            "pcu_dual.controller_use_tls is true")
    readiness_timeout_s = _finite(
        raw.get("readiness_timeout_s", 1.0),
        "pcu_dual.readiness_timeout_s", minimum=0.1, maximum=10.0)
    readiness_max_age_s = _finite(
        raw.get("readiness_max_age_s", 30.0),
        "pcu_dual.readiness_max_age_s", minimum=1.0, maximum=300.0)
    readiness_refresh_interval_s = _finite(
        raw.get("readiness_refresh_interval_s", 0.20),
        "pcu_dual.readiness_refresh_interval_s",
        minimum=0.05, maximum=5.0)
    readiness_cache_max_age_s = _finite(
        raw.get("readiness_cache_max_age_s", 0.50),
        "pcu_dual.readiness_cache_max_age_s",
        minimum=0.1, maximum=30.0)
    if readiness_cache_max_age_s < readiness_refresh_interval_s:
        raise ValueError(
            "pcu_dual.readiness_cache_max_age_s must be >= "
            "readiness_refresh_interval_s")
    pcu1 = _finite(raw.get("pcu1_interval_s", 30.0),
                   "pcu_dual.pcu1_interval_s", minimum=1.0, maximum=3600.0)
    pcu2 = _finite(raw.get("pcu2_interval_s", 60.0),
                   "pcu_dual.pcu2_interval_s", minimum=1.0, maximum=3600.0)
    if pcu2 < pcu1:
        raise ValueError("pcu_dual.pcu2_interval_s must be >= pcu1_interval_s")
    energy_gap = _finite(raw.get("energy_max_gap_s", 90.0),
                         "pcu_dual.energy_max_gap_s",
                         minimum=1.0, maximum=3600.0)
    failures = _integer(raw.get("max_consecutive_failures", 3),
                        "pcu_dual.max_consecutive_failures",
                        minimum=1, maximum=20)
    backoff = _finite(raw.get("max_backoff_s", 300.0),
                      "pcu_dual.max_backoff_s",
                      minimum=pcu2, maximum=3600.0)
    max_actions = _integer(raw.get("max_actions_per_cycle", 3),
                           "pcu_dual.max_actions_per_cycle",
                           minimum=1, maximum=8)
    trial_duration = _finite(raw.get("trial_duration_s", 0.0),
                             "pcu_dual.trial_duration_s",
                             minimum=0.0, maximum=86400.0)
    max_transactions = _integer(
        raw.get("max_selector_transactions", 0),
        "pcu_dual.max_selector_transactions", minimum=0, maximum=1000)
    max_writes = _integer(
        raw.get("max_selector_writes", 0),
        "pcu_dual.max_selector_writes", minimum=0, maximum=1000)
    if (max_transactions > 0 or max_writes > 0) and \
            (max_transactions <= 0 or max_writes <= 0):
        raise ValueError(
            "pcu_dual.max_selector_transactions and "
            "pcu_dual.max_selector_writes must both be positive for a "
            "bounded trial")
    if max_transactions > 0 and max_writes < max_transactions * 2:
        raise ValueError(
            "pcu_dual.max_selector_writes must reserve 2 writes per "
            "selector transaction (>= max_selector_transactions * 2)")
    journal_file = str(resolve_config_path(
        config_path,
        _string(raw.get("journal_file",
                        "~/.local/state/ari-sofar-local-acquisition/"
                        "pcu-dual-restoration.json"),
                "pcu_dual.journal_file")))
    default_trial_state = str(Path(journal_file).with_name(
        "pcu-dual-trial.json"))
    trial_state_file = str(resolve_config_path(
        config_path,
        _string(raw.get("trial_state_file", default_trial_state),
                "pcu_dual.trial_state_file")))
    token_file = str(resolve_config_path(
        config_path,
        _string(raw.get("command_token_file",
                        "~/.config/ari-sofar-gateway/pcu_telemetry.token"),
                "pcu_dual.command_token_file")))
    bounded = bool(
        trial_duration > 0 or max_transactions > 0 or max_writes > 0)
    if enabled and not bounded and not continuous_mode:
        raise ValueError(
            "pcu_dual.enabled with all zero trial caps requires explicit "
            "pcu_dual.continuous_mode=true authorization (or positive "
            "bounded trial caps)")
    return LocalPcuDualConfig(
        enabled=enabled, pcu1_interval_s=pcu1, pcu2_interval_s=pcu2,
        energy_max_gap_s=energy_gap,
        max_consecutive_failures=failures, max_backoff_s=backoff,
        max_actions_per_cycle=max_actions,
        trial_duration_s=trial_duration,
        max_selector_transactions=max_transactions,
        max_selector_writes=max_writes,
        trial_state_file=trial_state_file,
        journal_file=journal_file, command_token_file=token_file,
        continuous_mode=continuous_mode,
        controller_address=controller_address,
        controller_port=controller_port,
        controller_status_token_file=controller_status_token_file,
        controller_use_tls=controller_use_tls,
        controller_ca_file=controller_ca_file,
        readiness_timeout_s=readiness_timeout_s,
        readiness_max_age_s=readiness_max_age_s,
        readiness_refresh_interval_s=readiness_refresh_interval_s,
        readiness_cache_max_age_s=readiness_cache_max_age_s)


def load_local_acquisition_config(path: str | Path) -> LocalAcquisitionConfig:
    config_path = expand_portable_path(path).resolve()
    try:
        raw_bytes = config_path.read_bytes()
    except OSError as exc:
        raise LocalAcquisitionConfigError(
            f"Cannot read local acquisition configuration {config_path}: {exc}") from exc
    try:
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise LocalAcquisitionConfigError(
            f"Invalid local acquisition TOML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Local acquisition configuration must be a TOML table")
    _reject_unknown(data, {
        "enabled", "device_id", "owner_id", "catalogue_id", "catalogue_version",
        "firmware", "protocol_version",
        "gateway", "api", "state_dir", "poll_interval_s", "state_interval_s",
        "dc_bus_interval_s", "mode_interval_s", "battery_limits_interval_s",
        "passive_fault_bms_interval_s", "pcu_interval_s",
        "pcu_identity_interval_s", "pcu_enabled",
        "pcu_selected_identity_enabled",
        "mask_refresh_s", "cycle_budget_s",
        "on_demand_margin_s", "max_control_blocks_per_cycle",
        "snapshot_max_age_s", "ownership_ttl_s", "event_log", "recording",
        "pcu_commissioning", "pcu_dual"},
        "local acquisition configuration")
    enabled = _boolean(data.get("enabled", False), "enabled")
    device_id = _string(data.get("device_id", LOCAL_DEVICE_ID), "device_id")
    if not DEVICE_ID_PATTERN.fullmatch(device_id):
        raise ValueError(
            "local acquisition device_id must start with an ASCII letter or "
            "digit and contain only letters, digits, '_' or '-' (max 64 chars)")
    owner_id = _string(data.get("owner_id", "omarchy-local-acquisition"),
                       "owner_id")
    catalogue_id = _string(data.get("catalogue_id", "sofar_hyd_g3_v06"),
                           "catalogue_id")
    catalogue_version = _string(data.get("catalogue_version", "0.6.0"),
                                "catalogue_version")
    default_firmware, default_protocol = DEFAULT_DEVICE_FIRMWARE.get(
        device_id, (None, None))
    firmware = (data.get("firmware") if data.get("firmware") is not None
                else default_firmware)
    if firmware is not None:
        firmware = _string(firmware, "firmware")
    protocol_version = (
        data.get("protocol_version")
        if data.get("protocol_version") is not None else default_protocol)
    if protocol_version is not None:
        protocol_version = _string(protocol_version, "protocol_version")
    gateway = _load_gateway(data, config_path)
    api = _load_api(data, config_path)
    state_dir = str(resolve_config_path(
        config_path,
        _string(data.get("state_dir",
                         "~/.local/state/ari-sofar-local-acquisition"),
                "state_dir")))
    poll = _finite(data.get("poll_interval_s", 1.0), "poll_interval_s",
                   minimum=0.5, maximum=60.0)
    state_interval = _finite(data.get("state_interval_s", 3.0),
                             "state_interval_s", minimum=poll, maximum=3600.0)
    dc_interval = _finite(data.get("dc_bus_interval_s", 3.0),
                          "dc_bus_interval_s", minimum=poll, maximum=3600.0)
    mode_interval = _finite(data.get("mode_interval_s", 5.0),
                            "mode_interval_s", minimum=poll, maximum=3600.0)
    limits_interval = _finite(data.get("battery_limits_interval_s", 5.0),
                              "battery_limits_interval_s", minimum=poll,
                              maximum=3600.0)
    passive_interval = _finite(
        data.get("passive_fault_bms_interval_s", 5.0),
        "passive_fault_bms_interval_s", minimum=poll, maximum=3600.0)
    pcu_interval = _finite(data.get("pcu_interval_s", 30.0),
                           "pcu_interval_s", minimum=poll, maximum=3600.0)
    pcu_identity_interval = _finite(
        data.get("pcu_identity_interval_s", 300.0),
        "pcu_identity_interval_s", minimum=pcu_interval, maximum=86400.0)
    pcu_enabled = _boolean(
        data.get("pcu_enabled", device_id == LOCAL_DEVICE_ID),
        "pcu_enabled")
    pcu_selected_identity_enabled = _boolean(
        data.get("pcu_selected_identity_enabled", False),
        "pcu_selected_identity_enabled")
    if pcu_selected_identity_enabled and not pcu_enabled:
        raise ValueError(
            "pcu_selected_identity_enabled requires pcu_enabled=true")
    mask_refresh = _finite(data.get("mask_refresh_s", 300.0),
                           "mask_refresh_s", minimum=10.0, maximum=86400.0)
    budget = _finite(data.get("cycle_budget_s", 0.90), "cycle_budget_s",
                     minimum=0.1, maximum=poll)
    margin = _finite(data.get("on_demand_margin_s", 0.05),
                     "on_demand_margin_s", minimum=0.0, maximum=1.0)
    max_control = _integer(data.get("max_control_blocks_per_cycle", 3),
                           "max_control_blocks_per_cycle", minimum=0,
                           maximum=20)
    snapshot_age = _finite(data.get("snapshot_max_age_s", 3.0),
                           "snapshot_max_age_s", minimum=poll, maximum=3600.0)
    ownership_ttl = _finite(data.get("ownership_ttl_s", 30.0),
                            "ownership_ttl_s", minimum=2.0, maximum=3600.0)
    event_log = _load_event_log(data)
    recording = _load_recording(data)
    pcu_commissioning = _load_pcu_commissioning(data, config_path)
    pcu_dual = _load_pcu_dual(data, config_path)
    if device_id != LOCAL_DEVICE_ID and (
            pcu_commissioning.enabled or pcu_dual.enabled):
        raise ValueError(
            "PCU selector commissioning and dual-PCU switching are ARI "
            "V120005-only and must remain disabled for " + device_id)
    if not pcu_enabled and (
            pcu_commissioning.enabled or pcu_dual.enabled):
        raise ValueError(
            "PCU selector commissioning/dual switching requires pcu_enabled=true")
    return LocalAcquisitionConfig(
        enabled=enabled, device_id=device_id, owner_id=owner_id,
        catalogue_id=catalogue_id, catalogue_version=catalogue_version,
        firmware=firmware, protocol_version=protocol_version,
        gateway=gateway, api=api, state_dir=state_dir,
        poll_interval_s=poll, state_interval_s=state_interval,
        dc_bus_interval_s=dc_interval, mode_interval_s=mode_interval,
        battery_limits_interval_s=limits_interval,
        passive_fault_bms_interval_s=passive_interval,
        pcu_interval_s=pcu_interval,
        pcu_identity_interval_s=pcu_identity_interval,
        pcu_enabled=pcu_enabled,
        pcu_selected_identity_enabled=pcu_selected_identity_enabled,
        mask_refresh_s=mask_refresh, cycle_budget_s=budget,
        on_demand_margin_s=margin,
        max_control_blocks_per_cycle=max_control,
        snapshot_max_age_s=snapshot_age, ownership_ttl_s=ownership_ttl,
        event_log=event_log, recording=recording,
        pcu_commissioning=pcu_commissioning, pcu_dual=pcu_dual,
        config_path=str(config_path),
        config_digest=hashlib.sha256(raw_bytes).hexdigest())
