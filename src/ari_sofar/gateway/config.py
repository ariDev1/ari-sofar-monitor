"""Static configuration validation for the dedicated ARI RS485 gateway.

Loading this module or validating a gateway configuration never opens a serial
port or a network listening socket.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import math
from pathlib import Path
import tomllib

from ..control.operating_modes import peak_shaving_mode4_identity_supported
from ..devices import expand_portable_path, resolve_config_path
from ..transport.channel import is_loopback_host
from ..transport.errors import TransportConfigurationError
from ..transport.modbus_rtu import (RECOVERY_WINDOW_S,
                                    validate_rtu_parameters)
from .protocol import (MAX_QUANTITY, MAX_REGISTER_ADDRESS,
                       MAX_REQUEST_BYTES_DEFAULT, PROTOCOL_VERSION,
                       derive_network_timeout_s)


class GatewayConfigurationError(TransportConfigurationError):
    category = "configuration_error"


@dataclass(frozen=True)
class GatewayAllowInterval:
    slave_id: int
    address: int
    quantity: int

    @property
    def end_exclusive(self) -> int:
        return self.address + self.quantity


@dataclass(frozen=True)
class GatewayChannelConfig:
    id: str
    serial_path: str
    slave_ids: tuple[int, ...]
    allowlist: tuple[GatewayAllowInterval, ...]
    serial_baud: int = 9600
    serial_bytesize: int = 8
    serial_parity: str = "N"
    serial_stopbits: int | float = 1
    serial_timeout_s: float = 1.0
    serial_min_gap_ms: float = 20.0
    serial_xonxoff: bool = False
    serial_rtscts: bool = False
    serial_dsrdtr: bool = False
    recovery_window_s: float = RECOVERY_WINDOW_S

    @property
    def slave_id(self) -> int:
        return self.slave_ids[0]

    @property
    def effective_min_gap_s(self) -> float:
        parity_bits = 0 if self.serial_parity == "N" else 1
        bits = 1 + self.serial_bytesize + parity_bits + float(self.serial_stopbits)
        required = max(3.5 * bits / float(self.serial_baud), 0.00175)
        return max(self.serial_min_gap_ms / 1000.0, required)

    def allows_slave(self, slave_id: int) -> bool:
        return slave_id in self.slave_ids

    def allows_register_read(self, slave_id: int, address: int,
                             quantity: int) -> bool:
        if not self.allows_slave(slave_id):
            return False
        return any(interval.slave_id == slave_id and
                   address >= interval.address and
                   address + quantity <= interval.end_exclusive
                   for interval in self.allowlist)

    def serial_parameters(self) -> dict:
        return {
            "serial_baud": self.serial_baud,
            "serial_bytesize": self.serial_bytesize,
            "serial_parity": self.serial_parity,
            "serial_stopbits": self.serial_stopbits,
            "serial_timeout_s": self.serial_timeout_s,
            "serial_min_gap_ms": self.serial_min_gap_ms,
            "effective_min_gap_ms": round(self.effective_min_gap_s * 1000.0, 3),
            "flow_control": "none",
        }


@dataclass(frozen=True)
class GatewayServerConfig:
    bind_address: str
    port: int
    protocol_version: str
    token_file: str
    allowed_clients: tuple[str, ...]
    tls_cert_file: str | None = None
    tls_key_file: str | None = None
    max_request_bytes: int = MAX_REQUEST_BYTES_DEFAULT
    max_concurrent_requests: int = 8
    rate_limit_per_second: float = 50.0
    rate_limit_burst: int = 100
    channel_wait_timeout_s: float = 0.0
    request_timeout_s: float = 4.0
    duplicate_cache_ttl_s: float = 60.0
    duplicate_cache_max_entries: int = 256


@dataclass(frozen=True)
class GatewayCommandRule:
    register_address: int
    width: int
    function_code: int
    allowed_values: tuple[int, ...] = ()
    schedule_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()
    remote_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()
    feed_in_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()
    peak_shaving_bounds: tuple[tuple[str, tuple[int, int]], ...] = ()

    @property
    def range_key(self) -> tuple[int, int]:
        return (self.register_address, self.width)

    @property
    def kind(self) -> str:
        if self.register_address == 0x1187 and self.width == 6:
            return "passive_schedule"
        if self.register_address == 0x1187 and self.width == 10:
            return "passive_schedule_extended"
        if self.register_address == 0x1105 and self.width == 5:
            return "remote_power_block"
        if self.register_address == 0x1023 and self.width == 2:
            return "feed_in_limit"
        if self.register_address == 0x1130 and self.width == 4:
            return "peak_shaving_thresholds"
        if self.register_address == 0x6044 and self.width == 1:
            return "pcu_selector"
        return "single_u16"

    @property
    def credential_scope(self) -> str:
        return ("commissioning_control" if self.kind == "pcu_selector"
                else "manual_control")

    @property
    def schedule_bounds_dict(self) -> dict[str, tuple[int, int]]:
        return {name: tuple(bounds) for name, bounds in self.schedule_bounds}

    @property
    def remote_bounds_dict(self) -> dict[str, tuple[int, int]]:
        return {name: tuple(bounds) for name, bounds in self.remote_bounds}

    @property
    def feed_in_bounds_dict(self) -> dict[str, tuple[int, int]]:
        return {name: tuple(bounds) for name, bounds in self.feed_in_bounds}

    @property
    def peak_shaving_bounds_dict(self) -> dict[str, tuple[int, int]]:
        return {name: tuple(bounds) for name, bounds in self.peak_shaving_bounds}

    @staticmethod
    def _feed_in_words(words) -> dict[str, int] | None:
        if not isinstance(words, (list, tuple)) or len(words) != 2:
            return None
        if any(isinstance(word, bool) or not isinstance(word, int) or
               not 0 <= word <= 0xFFFF for word in words):
            return None
        if words[1] > 0x7FFF:
            return None
        return {
            "feed_in_limitation_mode": words[0],
            "feed_in_power_limit_w": words[1] * 100,
        }

    @staticmethod
    def _remote_words(words) -> dict[str, int] | None:
        if not isinstance(words, (list, tuple)) or len(words) != 5:
            return None
        if any(isinstance(word, bool) or not isinstance(word, int) or
               not 0 <= word <= 0xFFFF for word in words):
            return None
        def signed(word):
            return word - 0x10000 if word >= 0x8000 else word
        return {
            "power_control_flags": words[0],
            "active_export_limit_raw": words[1],
            "active_import_limit_raw": words[2],
            "reactive_power_setpoint_raw": signed(words[3]),
            "power_factor_setpoint_raw": signed(words[4]),
        }

    def validate_words(self, words) -> bool:
        if not isinstance(words, (list, tuple)) or len(words) != self.width:
            return False
        if any(isinstance(word, bool) or not isinstance(word, int) or
               not 0 <= word <= 0xFFFF for word in words):
            return False
        if self.kind in ("passive_schedule", "passive_schedule_extended"):
            values = (words_as_signed_i32_extended_fields(words)
                      if self.kind == "passive_schedule_extended"
                      else words_as_signed_i32_fields(words))
            bounds = self.schedule_bounds_dict
            try:
                for field in values:
                    low, high = bounds[field]
                    if not low <= values[field] <= high:
                        return False
                return values["blo_w"] <= values["bup_w"]
            except (KeyError, TypeError):
                return False
        if self.kind == "remote_power_block":
            values = self._remote_words(words)
            if values is None:
                return False
            flags = values["power_control_flags"]
            if flags & ~0x0007 or (flags & 0x0004 and not flags & 0x0002):
                return False
            for field, (low, high) in self.remote_bounds_dict.items():
                if field not in values or not low <= values[field] <= high:
                    return False
            return True
        if self.kind == "feed_in_limit":
            values = self._feed_in_words(words)
            if values is None:
                return False
            mode = values["feed_in_limitation_mode"]
            if mode not in (0, 1):
                return False
            for field, (low, high) in self.feed_in_bounds_dict.items():
                if field not in values or not low <= values[field] <= high:
                    return False
            return True
        if self.kind == "peak_shaving_thresholds":
            values = {
                PEAK_SHAVING_FIELDS[0]: (words[0] << 16) | words[1],
                PEAK_SHAVING_FIELDS[1]: (words[2] << 16) | words[3],
            }
            bounds = self.peak_shaving_bounds_dict
            if set(bounds) != set(PEAK_SHAVING_FIELDS):
                return False
            for field, (low, high) in bounds.items():
                if not low <= values[field] <= high:
                    return False
            return True
        return len(words) == 1 and words[0] in self.allowed_values

    def to_public_dict(self) -> dict:
        data = {
            "register_address": self.register_address,
            "width": self.width,
            "function_code": self.function_code,
            "allowed_values": list(self.allowed_values),
            "kind": self.kind,
            "credential_scope": self.credential_scope,
        }
        if self.kind in ("passive_schedule", "passive_schedule_extended"):
            for field, (low, high) in self.schedule_bounds_dict.items():
                base = field[:-2] if field.endswith("_w") else field
                data[f"{base}_min_w"] = low
                data[f"{base}_max_w"] = high
            data["require_blo_le_bup"] = True
            data["block_width"] = self.width
        elif self.kind == "remote_power_block":
            data["field_bounds"] = {
                field: list(bounds) for field, bounds in self.remote_bounds_dict.items()}
        elif self.kind == "feed_in_limit":
            data["field_bounds"] = {
                field: list(bounds) for field, bounds in self.feed_in_bounds_dict.items()}
            data["block_width"] = 2
        elif self.kind == "peak_shaving_thresholds":
            data["fields"] = list(PEAK_SHAVING_FIELDS)
            data["field_bounds"] = {
                field: list(bounds)
                for field, bounds in self.peak_shaving_bounds_dict.items()}
            data["block_width"] = 4
            data["word_order"] = "high_word_first_u32_pair"
            data["manufacturer_safe_range_w"] = [100, 65535]
        return data


def _signed_i32(high: int, low: int) -> int:
    value = (high << 16) | low
    return value - 0x100000000 if value >= 0x80000000 else value


def words_as_signed_i32_fields(words) -> dict[str, int]:
    if len(words) != 6:
        raise GatewayConfigurationError("six-word schedule requires six registers")
    return {
        "gdes_w": _signed_i32(words[0], words[1]),
        "blo_w": _signed_i32(words[2], words[3]),
        "bup_w": _signed_i32(words[4], words[5]),
    }


def words_as_signed_i32_extended_fields(words) -> dict[str, int]:
    if len(words) != 10:
        raise GatewayConfigurationError(
            "ten-word extended schedule requires ten registers")
    return {
        "gdes_w": _signed_i32(words[0], words[1]),
        "blo_w": _signed_i32(words[2], words[3]),
        "bup_w": _signed_i32(words[4], words[5]),
        "allowed_feed_in_w": _signed_i32(words[6], words[7]),
        "allowed_grid_import_w": _signed_i32(words[8], words[9]),
    }


@dataclass(frozen=True)
class GatewayCommandConfig:
    """Separate owner-only write-token binding for exact reviewed commands.

    This is not a generic write endpoint: only reviewed FC16 commands are
    representable: 0x1038 Unbalanced Support {0,1}, 0x1110 Energy Storage Mode
    {0,3} (plus exact reviewed device identity {0,3,4} only when explicitly configured),
    and the six-word 0x1187/6 Gdes/Blo/Bup schedule within explicit per-field
    bounds.  An optional separate owner-only autonomous token is restricted to
    the existing 0x1110 {0,3} mode values, six-word 0x1187/6 schedule bounds,
    the reviewed 0x1023/2 feed-in limitation rule, the reviewed five-word
    0x1105/5 remote power block rule, and the reviewed four-word 0x1130/4
    Peak Shaving threshold rule when configured.
    """
    token_file: str
    channel: str
    slave_id: int
    device_id: str
    firmware: str
    protocol_version: str
    expected_serial_path: str
    rules: tuple[GatewayCommandRule, ...]
    autonomous_token_file: str | None = None
    commissioning_token_file: str | None = None
    pcu_telemetry_token_file: str | None = None

    @property
    def rule(self) -> GatewayCommandRule:
        """Backward-compatible accessor for a single configured rule."""
        return self.rules[0]

    def rule_for(self, register_address: int, width: int):
        for rule in self.rules:
            if rule.register_address == register_address and rule.width == width:
                return rule
        return None

    def rules_for_credential(self, credential_mode: str) -> tuple[GatewayCommandRule, ...]:
        if credential_mode in ("commissioning_control", "pcu_telemetry_control"):
            return tuple(rule for rule in self.rules
                         if rule.kind == "pcu_selector")
        if credential_mode == "manual_control":
            return tuple(rule for rule in self.rules
                         if rule.kind != "pcu_selector")
        if credential_mode == "autonomous_control":
            return self.autonomous_rules()
        return ()

    def rule_for_credential(self, register_address: int, width: int,
                            credential_mode: str):
        for rule in self.rules_for_credential(credential_mode):
            if rule.register_address == register_address and rule.width == width:
                return rule
        return None

    def commissioning_rule_for(self, register_address: int, width: int):
        for rule in self.rules:
            if rule.kind == "pcu_selector" and \
                    rule.register_address == register_address and \
                    rule.width == width:
                return rule
        return None

    def pcu_telemetry_rule_for(self, register_address: int, width: int):
        if self.pcu_telemetry_token_file is None:
            return None
        return self.commissioning_rule_for(register_address, width)

    def autonomous_rule_for(self, register_address: int, width: int):
        """Return the narrower autonomous credential rule derived from existing rules."""
        if register_address == 0x6044:
            return None
        if register_address == 0x1110 and width == 1:
            base = self.rule_for(0x1110, 1)
            if base is None or base.function_code != 16 or \
                    base.kind != "single_u16":
                return None
            if not {0, 3}.issubset(set(base.allowed_values)):
                return None
            allowed_values = (
                (0, 3, 4) if 4 in base.allowed_values else (0, 3))
            return GatewayCommandRule(
                0x1110, 1, 16, allowed_values=allowed_values)
        if register_address == 0x1187 and width == 6:
            base = self.rule_for(0x1187, 6)
            if base is None or base.function_code != 16 or \
                    base.kind != "passive_schedule":
                return None
            return base
        if register_address == 0x1023 and width == 2:
            base = self.rule_for(0x1023, 2)
            if base is None or base.function_code != 16 or \
                    base.kind != "feed_in_limit":
                return None
            return base
        if register_address == 0x1105 and width == 5:
            base = self.rule_for(0x1105, 5)
            if base is None or base.function_code != 16 or \
                    base.kind != "remote_power_block":
                return None
            return base
        if register_address == 0x1130 and width == 4:
            base = self.rule_for(0x1130, 4)
            if base is None or base.function_code != 16 or \
                    base.kind != "peak_shaving_thresholds":
                return None
            return base
        return None

    def autonomous_rules(self) -> tuple[GatewayCommandRule, ...]:
        rules = []
        for address, width in ((0x1110, 1), (0x1187, 6), (0x1023, 2),
                               (0x1105, 5), (0x1130, 4)):
            rule = self.autonomous_rule_for(address, width)
            if rule is not None:
                rules.append(rule)
        return tuple(rules)


@dataclass(frozen=True)
class GatewayConfig:
    server: GatewayServerConfig
    channels: dict[str, GatewayChannelConfig]
    command: GatewayCommandConfig | None = None


def _path(config_path: Path, value):
    return str(resolve_config_path(config_path, value))


def _positive_finite(value, name: str, *, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or \
            not math.isfinite(value) or value <= 0:
        raise GatewayConfigurationError(f"{name} must be a positive finite number")
    if maximum is not None and value > maximum:
        raise GatewayConfigurationError(f"{name} must not exceed {maximum:g}")
    return float(value)


def _positive_int(value, name: str, *, minimum: int = 1, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise GatewayConfigurationError(f"{name} must be an integer >= {minimum}")
    if maximum is not None and value > maximum:
        raise GatewayConfigurationError(f"{name} must not exceed {maximum}")
    return value


def _parse_allowlist(raw, channel_id: str) -> tuple[GatewayAllowInterval, ...]:
    if not isinstance(raw, list) or not raw:
        raise GatewayConfigurationError(
            f"channel {channel_id}: allowlist must be a non-empty array of read intervals")
    intervals = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise GatewayConfigurationError(
                f"channel {channel_id}: allowlist entry {index} must be a table")
        unknown = sorted(set(item) - {"slave_id", "address", "quantity"})
        if unknown:
            raise GatewayConfigurationError(
                f"channel {channel_id}: allowlist entry {index} has unsupported field(s): "
                + ", ".join(unknown))
        slave_id = _positive_int(item.get("slave_id"), "allowlist slave_id",
                                 minimum=1, maximum=247)
        address = item.get("address")
        quantity = item.get("quantity")
        if isinstance(address, bool) or not isinstance(address, int) or \
                not 0 <= address <= MAX_REGISTER_ADDRESS:
            raise GatewayConfigurationError(
                f"channel {channel_id}: allowlist address must be 0..65535")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or \
                not 1 <= quantity <= MAX_QUANTITY:
            raise GatewayConfigurationError(
                f"channel {channel_id}: allowlist quantity must be 1..125")
        if address + quantity > MAX_REGISTER_ADDRESS + 1:
            raise GatewayConfigurationError(
                f"channel {channel_id}: allowlist interval exceeds register space")
        intervals.append(GatewayAllowInterval(slave_id, address, quantity))
    return tuple(intervals)


def _parse_channel(channel_id, raw, config_path: Path) -> GatewayChannelConfig:
    if not isinstance(channel_id, str) or not channel_id.strip() or \
            len(channel_id) > 128:
        raise GatewayConfigurationError("channel id must be a bounded non-empty string")
    if not isinstance(raw, dict):
        raise GatewayConfigurationError(f"channel {channel_id} must be a table")
    allowed = {
        "serial_path", "slave_id", "slave_ids", "allowlist", "serial_baud",
        "serial_bytesize", "serial_parity", "serial_stopbits",
        "serial_timeout_s", "serial_min_gap_ms", "serial_xonxoff",
        "serial_rtscts", "serial_dsrdtr", "recovery_window_s",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise GatewayConfigurationError(
            f"channel {channel_id}: unsupported field(s): " + ", ".join(unknown))
    serial_path = raw.get("serial_path")
    if not isinstance(serial_path, str) or not serial_path.strip():
        raise GatewayConfigurationError(
            f"channel {channel_id}: serial_path must be a persistent serial device path")
    if "slave_id" in raw and "slave_ids" in raw:
        raise GatewayConfigurationError(
            f"channel {channel_id}: configure slave_id or slave_ids, not both")
    if "slave_ids" in raw:
        raw_slaves = raw["slave_ids"]
        if not isinstance(raw_slaves, list) or not raw_slaves:
            raise GatewayConfigurationError(
                f"channel {channel_id}: slave_ids must be a non-empty array")
        slave_ids = tuple(_positive_int(item, "slave_id", minimum=1, maximum=247)
                          for item in raw_slaves)
    else:
        slave = raw.get("slave_id", 1)
        slave_ids = (_positive_int(slave, "slave_id", minimum=1, maximum=247),)
    if len(set(slave_ids)) != len(slave_ids):
        raise GatewayConfigurationError(
            f"channel {channel_id}: duplicate permitted slave IDs")
    if len(slave_ids) != 1:
        raise GatewayConfigurationError(
            f"channel {channel_id}: exactly one authorized slave_id is required "
            "for point-to-point RTU operation in this release")
    allowlist = _parse_allowlist(raw.get("allowlist"), channel_id)
    for interval in allowlist:
        if interval.slave_id not in slave_ids:
            raise GatewayConfigurationError(
                f"channel {channel_id}: allowlist slave_id {interval.slave_id} "
                "is not in permitted slave_ids")
    parity = raw.get("serial_parity", "N")
    try:
        validate_rtu_parameters(
            address=serial_path,
            slave_id=slave_ids[0],
            serial_baud=raw.get("serial_baud", 9600),
            serial_bytesize=raw.get("serial_bytesize", 8),
            serial_parity=parity,
            serial_stopbits=raw.get("serial_stopbits", 1),
            serial_timeout_s=raw.get("serial_timeout_s", 1.0),
            serial_min_gap_ms=raw.get("serial_min_gap_ms", 20.0),
            serial_xonxoff=raw.get("serial_xonxoff", False),
            serial_rtscts=raw.get("serial_rtscts", False),
            serial_dsrdtr=raw.get("serial_dsrdtr", False),
        )
    except TransportConfigurationError as exc:
        raise GatewayConfigurationError(f"channel {channel_id}: {exc}") from exc
    recovery = raw.get("recovery_window_s", RECOVERY_WINDOW_S)
    recovery = _positive_finite(recovery, "recovery_window_s", maximum=60.0)
    if recovery < RECOVERY_WINDOW_S:
        raise GatewayConfigurationError(
            f"channel {channel_id}: recovery_window_s must be at least "
            f"{RECOVERY_WINDOW_S:g} s")
    return GatewayChannelConfig(
        id=channel_id,
        serial_path=serial_path,
        slave_ids=slave_ids,
        allowlist=allowlist,
        serial_baud=raw.get("serial_baud", 9600),
        serial_bytesize=raw.get("serial_bytesize", 8),
        serial_parity=parity,
        serial_stopbits=raw.get("serial_stopbits", 1),
        serial_timeout_s=float(raw.get("serial_timeout_s", 1.0)),
        serial_min_gap_ms=float(raw.get("serial_min_gap_ms", 20.0)),
        serial_xonxoff=raw.get("serial_xonxoff", False),
        serial_rtscts=raw.get("serial_rtscts", False),
        serial_dsrdtr=raw.get("serial_dsrdtr", False),
        recovery_window_s=recovery,
    )


REVIEWED_COMMAND_RULES = {
    (0x1038, 1, 16): (0, 1),
    (0x1104, 1, 16): (0, 1),
    (0x1110, 1, 16): (0, 3),
    (0x6044, 1, 16): (1, 2),
}
PCU_SELECTOR_RULE_KEY = (0x6044, 1, 16)
PCU_COMMISSIONING_MAX_SELECTOR_WRITES = 2
PASSIVE_SCHEDULE_KEY = (0x1187, 6, 16)
PASSIVE_SCHEDULE_EXTENDED_KEY = (0x1187, 10, 16)
MAX_PASSIVE_SCHEDULE_ABS_W = 500
SCHEDULE_BOUND_FIELDS = (
    "gdes_min_w", "gdes_max_w", "blo_min_w", "blo_max_w",
    "bup_min_w", "bup_max_w")
EXTENDED_SCHEDULE_BOUND_FIELDS = (
    *SCHEDULE_BOUND_FIELDS,
    "allowed_feed_in_min_w", "allowed_feed_in_max_w",
    "allowed_grid_import_min_w", "allowed_grid_import_max_w")
REMOTE_POWER_BLOCK_KEY = (0x1105, 5, 16)
REMOTE_POWER_FIELDS = (
    "power_control_flags",
    "active_export_limit_raw",
    "active_import_limit_raw",
    "reactive_power_setpoint_raw",
    "power_factor_setpoint_raw",
)
REMOTE_POWER_MAX_BOUNDS = {
    "power_control_flags": (0, 7),
    "active_export_limit_raw": (0, 1000),
    "active_import_limit_raw": (0, 1000),
    "reactive_power_setpoint_raw": (-1000, 1000),
    "power_factor_setpoint_raw": (-100, 100),
}
FEED_IN_LIMIT_KEY = (0x1023, 2, 16)
FEED_IN_LIMIT_FIELDS = (
    "feed_in_limitation_mode", "feed_in_power_limit_w")
FEED_IN_LIMIT_MAX_BOUNDS = {
    "feed_in_limitation_mode": (0, 1),
    "feed_in_power_limit_w": (0, 0x7FFF * 100),
}
PEAK_SHAVING_KEY = (0x1130, 4, 16)
PEAK_SHAVING_FIELDS = (
    "peak_shaving_threshold_1_w", "peak_shaving_threshold_2_w")
PEAK_SHAVING_MAX_BOUNDS = {
    field: (100, 65535) for field in PEAK_SHAVING_FIELDS}


def _validate_command_rule(raw_rule, *, prefix: str) -> GatewayCommandRule:
    if not isinstance(raw_rule, dict):
        raise GatewayConfigurationError(f"{prefix} must be a table")
    address = raw_rule.get("register_address")
    if isinstance(address, bool) or not isinstance(address, int):
        raise GatewayConfigurationError(
            f"{prefix}.register_address must be an integer")
    width = raw_rule.get("width")
    function_code = raw_rule.get("function_code")
    if isinstance(function_code, bool) or function_code != 16:
        raise GatewayConfigurationError(f"{prefix}.function_code is restricted to FC16 only")
    key = (address, width, function_code)
    if key in (PASSIVE_SCHEDULE_KEY, PASSIVE_SCHEDULE_EXTENDED_KEY):
        extended_rule = key == PASSIVE_SCHEDULE_EXTENDED_KEY
        allowed = {"register_address", "width", "function_code",
                   "require_blo_le_bup",
                   *(EXTENDED_SCHEDULE_BOUND_FIELDS if extended_rule
                     else SCHEDULE_BOUND_FIELDS)}
        unknown = sorted(set(raw_rule) - allowed)
        if unknown:
            raise GatewayConfigurationError(
                f"Unsupported {prefix} field(s): " + ", ".join(unknown))
        if raw_rule.get("require_blo_le_bup", True) is not True:
            raise GatewayConfigurationError(
                f"{prefix}.require_blo_le_bup must be true")
        fields = (("gdes", "blo", "bup", "allowed_feed_in", "allowed_grid_import")
                  if extended_rule else ("gdes", "blo", "bup"))
        bounds = []
        for field in fields:
            low = raw_rule.get(f"{field}_min_w")
            high = raw_rule.get(f"{field}_max_w")
            if (isinstance(low, bool) or not isinstance(low, int) or
                    isinstance(high, bool) or not isinstance(high, int)):
                raise GatewayConfigurationError(
                    f"{prefix} requires integer {field}_min_w/{field}_max_w")
            if low > high:
                raise GatewayConfigurationError(
                    f"{prefix} {field}_min_w must be <= {field}_max_w")
            if abs(low) > MAX_PASSIVE_SCHEDULE_ABS_W or \
                    abs(high) > MAX_PASSIVE_SCHEDULE_ABS_W:
                raise GatewayConfigurationError(
                    f"{prefix} {field} bounds must stay within "
                    f"±{MAX_PASSIVE_SCHEDULE_ABS_W} W")
            bounds.append((f"{field}_w", (low, high)))
        return GatewayCommandRule(
            address, width, function_code,
            schedule_bounds=tuple(bounds))
    if key == REMOTE_POWER_BLOCK_KEY:
        allowed = {"register_address", "width", "function_code",
                   "field_bounds"}
        unknown = sorted(set(raw_rule) - allowed)
        if unknown:
            raise GatewayConfigurationError(
                f"Unsupported {prefix} field(s): " + ", ".join(unknown))
        raw_bounds = raw_rule.get("field_bounds")
        if not isinstance(raw_bounds, dict) or \
                set(raw_bounds) != set(REMOTE_POWER_FIELDS):
            raise GatewayConfigurationError(
                f"{prefix}.field_bounds must define exact "
                + ", ".join(REMOTE_POWER_FIELDS))
        bounds = []
        for field in REMOTE_POWER_FIELDS:
            item = raw_bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must be [min,max]")
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must be integers")
            if low > high:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} min must be <= max")
            max_low, max_high = REMOTE_POWER_MAX_BOUNDS[field]
            if low < max_low or high > max_high:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must stay within {max_low}..{max_high}")
            bounds.append((field, (low, high)))
        return GatewayCommandRule(
            address, width, function_code,
            remote_bounds=tuple(bounds))
    if key == FEED_IN_LIMIT_KEY:
        allowed = {"register_address", "width", "function_code",
                   "field_bounds"}
        unknown = sorted(set(raw_rule) - allowed)
        if unknown:
            raise GatewayConfigurationError(
                f"Unsupported {prefix} field(s): " + ", ".join(unknown))
        raw_bounds = raw_rule.get("field_bounds")
        if not isinstance(raw_bounds, dict) or \
                set(raw_bounds) != set(FEED_IN_LIMIT_FIELDS):
            raise GatewayConfigurationError(
                f"{prefix}.field_bounds must define exact "
                + ", ".join(FEED_IN_LIMIT_FIELDS))
        bounds = []
        for field in FEED_IN_LIMIT_FIELDS:
            item = raw_bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must be [min,max]")
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must be integers")
            if low > high:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} min must be <= max")
            max_low, max_high = FEED_IN_LIMIT_MAX_BOUNDS[field]
            if low < max_low or high > max_high:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must stay within {max_low}..{max_high}")
            if field == "feed_in_limitation_mode" and (low < 0 or high > 1):
                raise GatewayConfigurationError(
                    f"{prefix}.feed_in_limitation_mode bounds must stay within "
                    "0..1 (reviewed modes 0 disabled and 1 default feed-in)")
            if field == "feed_in_power_limit_w" and (
                    low < 0 or low % 100 != 0 or high % 100 != 0):
                raise GatewayConfigurationError(
                    f"{prefix}.feed_in_power_limit_w bounds must be non-negative "
                    "multiples of 100 W")
            bounds.append((field, (low, high)))
        return GatewayCommandRule(
            address, width, function_code,
            feed_in_bounds=tuple(bounds))
    if key == PEAK_SHAVING_KEY:
        allowed = {"register_address", "width", "function_code",
                   "field_bounds"}
        unknown = sorted(set(raw_rule) - allowed)
        if unknown:
            raise GatewayConfigurationError(
                f"Unsupported {prefix} field(s): " + ", ".join(unknown))
        raw_bounds = raw_rule.get("field_bounds")
        if not isinstance(raw_bounds, dict) or \
                set(raw_bounds) != set(PEAK_SHAVING_FIELDS):
            raise GatewayConfigurationError(
                f"{prefix}.field_bounds must define exact " +
                ", ".join(PEAK_SHAVING_FIELDS))
        bounds = []
        for field in PEAK_SHAVING_FIELDS:
            item = raw_bounds.get(field)
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must be [min,max]")
            low, high = item
            if isinstance(low, bool) or isinstance(high, bool) or \
                    not isinstance(low, int) or not isinstance(high, int):
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must be integers")
            if low > high:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} min must be <= max")
            max_low, max_high = PEAK_SHAVING_MAX_BOUNDS[field]
            if low < max_low or high > max_high:
                raise GatewayConfigurationError(
                    f"{prefix}.{field} bounds must stay within "
                    f"{max_low}..{max_high} W")
            bounds.append((field, (low, high)))
        return GatewayCommandRule(
            address, width, function_code,
            peak_shaving_bounds=tuple(bounds))
    if key not in REVIEWED_COMMAND_RULES:
        raise GatewayConfigurationError(
            f"{prefix}.register_address is restricted to exact 0x1038, 0x1104, "
            "0x1110, 0x6044, six-word 0x1187, ten-word 0x1187, five-word 0x1105, "
            "two-word 0x1023 or four-word 0x1130")
    allowed = {"register_address", "width", "function_code", "allowed_values"}
    unknown = sorted(set(raw_rule) - allowed)
    if unknown:
        raise GatewayConfigurationError(
            f"Unsupported {prefix} field(s): " + ", ".join(unknown))
    if isinstance(width, bool) or width != 1:
        raise GatewayConfigurationError(f"{prefix}.width is restricted to exact 1")
    expected = REVIEWED_COMMAND_RULES[key]
    values = raw_rule.get("allowed_values")
    accepted_sets = [sorted(expected)]
    if key == (0x1110, 1, 16):
        accepted_sets.append([0, 3, 4])
    if (not isinstance(values, list) or
            any(isinstance(v, bool) or not isinstance(v, int) for v in values) or
            sorted(values) not in accepted_sets):
        message = (f"{prefix}.allowed_values for 0x{address:04X} is restricted "
                   f"to exact {set(expected)}")
        if key == (0x1110, 1, 16):
            message += (" (or exact {0, 3, 4} for an explicitly configured "
                        "reviewed ARI/Labor identity)")
        raise GatewayConfigurationError(message)
    return GatewayCommandRule(address, width, function_code,
                              tuple(sorted(values)))


def _parse_command(raw, *, config_path: Path, server, channels) -> GatewayCommandConfig:
    if not isinstance(raw, dict):
        raise GatewayConfigurationError("gateway command configuration must be a table")
    allowed = {
        "token_file", "autonomous_token_file", "commissioning_token_file",
        "pcu_telemetry_token_file",
        "channel", "slave_id", "device_id", "firmware", "protocol_version",
        "expected_serial_path", "register_address", "width",
        "function_code", "allowed_values", "rules",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise GatewayConfigurationError(
            "Unsupported [command] field(s): " + ", ".join(unknown))
    token_raw = raw.get("token_file")
    if not isinstance(token_raw, str) or not token_raw.strip():
        raise GatewayConfigurationError("command.token_file is required")
    token_file = _path(config_path, token_raw)
    if Path(token_file).resolve() == Path(server.token_file).resolve():
        raise GatewayConfigurationError(
            "command.token_file must be a separate owner-only write credential file")
    autonomous_token_raw = raw.get("autonomous_token_file")
    autonomous_token_file = None
    if autonomous_token_raw is not None:
        if not isinstance(autonomous_token_raw, str) or \
                not autonomous_token_raw.strip():
            raise GatewayConfigurationError(
                "command.autonomous_token_file must be a non-empty path")
        autonomous_token_file = _path(config_path, autonomous_token_raw)
        if Path(autonomous_token_file).resolve() == \
                Path(server.token_file).resolve():
            raise GatewayConfigurationError(
                "command.autonomous_token_file must be distinct from the read token file")
        if Path(autonomous_token_file).resolve() == Path(token_file).resolve():
            raise GatewayConfigurationError(
                "command.autonomous_token_file must be distinct from command.token_file")
    commissioning_token_raw = raw.get("commissioning_token_file")
    commissioning_token_file = None
    if commissioning_token_raw is not None:
        if not isinstance(commissioning_token_raw, str) or \
                not commissioning_token_raw.strip():
            raise GatewayConfigurationError(
                "command.commissioning_token_file must be a non-empty path")
        commissioning_token_file = _path(config_path, commissioning_token_raw)
        reserved_tokens = {Path(server.token_file).resolve(),
                           Path(token_file).resolve()}
        if autonomous_token_file is not None:
            reserved_tokens.add(Path(autonomous_token_file).resolve())
        if Path(commissioning_token_file).resolve() in reserved_tokens:
            raise GatewayConfigurationError(
                "command.commissioning_token_file must be distinct from read, "
                "manual command and autonomous command token files")
    pcu_telemetry_token_raw = raw.get("pcu_telemetry_token_file")
    pcu_telemetry_token_file = None
    if pcu_telemetry_token_raw is not None:
        if not isinstance(pcu_telemetry_token_raw, str) or \
                not pcu_telemetry_token_raw.strip():
            raise GatewayConfigurationError(
                "command.pcu_telemetry_token_file must be a non-empty path")
        pcu_telemetry_token_file = _path(config_path, pcu_telemetry_token_raw)
        reserved_tokens = {Path(server.token_file).resolve(),
                           Path(token_file).resolve()}
        if autonomous_token_file is not None:
            reserved_tokens.add(Path(autonomous_token_file).resolve())
        if commissioning_token_file is not None:
            reserved_tokens.add(Path(commissioning_token_file).resolve())
        if Path(pcu_telemetry_token_file).resolve() in reserved_tokens:
            raise GatewayConfigurationError(
                "command.pcu_telemetry_token_file must be distinct from read, "
                "manual command, autonomous command and commissioning token files")
    channel_id = raw.get("channel")
    if not isinstance(channel_id, str) or channel_id not in channels:
        raise GatewayConfigurationError("command.channel must name an existing read channel")
    channel = channels[channel_id]
    slave_id = _positive_int(raw.get("slave_id"), "command.slave_id",
                             minimum=1, maximum=247)
    if channel.slave_ids != (slave_id,):
        raise GatewayConfigurationError(
            "command.slave_id must equal the exact authorized channel slave")
    for key, limit in (("device_id", 128), ("firmware", 128),
                       ("protocol_version", 64)):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise GatewayConfigurationError(
                f"command.{key} must be bounded non-empty text")
    expected_serial_path = raw.get("expected_serial_path")
    if not isinstance(expected_serial_path, str) or             expected_serial_path != channel.serial_path:
        raise GatewayConfigurationError(
            "command.expected_serial_path must exactly match the configured channel serial path")
    legacy_fields = {"register_address", "width", "function_code", "allowed_values"}
    has_legacy = any(field in raw for field in legacy_fields)
    has_rules = "rules" in raw
    if has_legacy and has_rules:
        raise GatewayConfigurationError(
            "command must use either legacy flat rule fields or rules list, not both")
    if has_rules:
        rules_raw = raw.get("rules")
        if not isinstance(rules_raw, list) or not rules_raw:
            raise GatewayConfigurationError(
                "command.rules must be a non-empty array of exact command rules")
        rules = tuple(
            _validate_command_rule(item, prefix=f"command.rules[{index}]")
            for index, item in enumerate(rules_raw))
        addresses = [rule.range_key for rule in rules]
        if len(set(addresses)) != len(addresses):
            raise GatewayConfigurationError(
                "command.rules contains duplicate register_address/width")
    else:
        if not all(field in raw for field in legacy_fields):
            raise GatewayConfigurationError(
                "command requires register_address, width, function_code and allowed_values "
                "or a rules list")
        rules = (_validate_command_rule(
            {field: raw.get(field) for field in legacy_fields},
            prefix="command"),)
    selector_rules = [rule for rule in rules if rule.kind == "pcu_selector"]
    if selector_rules:
        if len(selector_rules) != 1 or \
                selector_rules[0].register_address != 0x6044 or \
                selector_rules[0].width != 1 or \
                selector_rules[0].function_code != 16 or \
                selector_rules[0].allowed_values != (1, 2):
            raise GatewayConfigurationError(
                "command.rules 0x6044/1 must be the exact FC16 selector rule "
                "with allowed_values [1, 2]")
        if commissioning_token_file is None:
            raise GatewayConfigurationError(
                "command.rules 0x6044/1 requires a distinct "
                "command.commissioning_token_file")
        if (raw["device_id"].strip() != "inverter_home" or
                raw["firmware"].strip() != "V120005" or
                raw["protocol_version"].strip() != "01.36" or
                channel_id != "inverter_1" or slave_id != 1):
            raise GatewayConfigurationError(
                "command.rules 0x6044/1 is restricted to ARI "
                "inverter_home/V120005/01.36 channel inverter_1 slave 1")
    elif commissioning_token_file is not None:
        raise GatewayConfigurationError(
            "command.commissioning_token_file requires the exact 0x6044/1 "
            "selector rule")
    if pcu_telemetry_token_file is not None and not selector_rules:
        raise GatewayConfigurationError(
            "command.pcu_telemetry_token_file requires the exact 0x6044/1 "
            "selector rule")
    mode4_rules = [
        rule for rule in rules
        if rule.register_address == 0x1110 and rule.width == 1 and
        rule.kind == "single_u16" and 4 in rule.allowed_values]
    if mode4_rules and not peak_shaving_mode4_identity_supported(
            device_id=raw["device_id"].strip(),
            firmware=raw["firmware"].strip(),
            protocol_version=raw["protocol_version"].strip()):
        raise GatewayConfigurationError(
            "command.rules 0x1110 allowed_values [0, 3, 4] is restricted to "
            "the explicitly configured reviewed identities "
            "inverter_home/V120005/01.36 or inverter_lab/V112351/01.08; "
            "uncommissioned/other devices preserve exact {0, 3}")
    if autonomous_token_file is not None:
        mode_rule = next((rule for rule in rules
                          if rule.register_address == 0x1110 and
                          rule.width == 1 and rule.function_code == 16 and
                          rule.kind == "single_u16"), None)
        schedule_rule = next((rule for rule in rules
                              if rule.register_address == 0x1187 and
                              rule.width == 6 and rule.function_code == 16 and
                              rule.kind == "passive_schedule"), None)
        if mode_rule is None or not {0, 3}.issubset(
                set(mode_rule.allowed_values)):
            raise GatewayConfigurationError(
                "command.autonomous_token_file requires existing exact "
                "0x1110/1 rule allowing modes 0 and 3")
        if schedule_rule is None:
            raise GatewayConfigurationError(
                "command.autonomous_token_file requires existing reviewed "
                "six-word 0x1187/6 passive schedule rule")
    return GatewayCommandConfig(
        token_file=token_file, channel=channel_id, slave_id=slave_id,
        device_id=raw["device_id"].strip(),
        firmware=raw["firmware"].strip(),
        protocol_version=raw["protocol_version"].strip(),
        expected_serial_path=expected_serial_path,
        rules=tuple(sorted(rules, key=lambda rule: rule.register_address)),
        autonomous_token_file=autonomous_token_file,
        commissioning_token_file=commissioning_token_file,
        pcu_telemetry_token_file=pcu_telemetry_token_file)


def load_gateway_config(path: str | Path) -> GatewayConfig:
    config_path = expand_portable_path(path).resolve()
    with config_path.open("rb") as stream:
        data = tomllib.load(stream)
    unknown_top = sorted(set(data) - {"server", "channels", "command"})
    if unknown_top:
        raise GatewayConfigurationError(
            "Unsupported top-level gateway config field(s): " + ", ".join(unknown_top))
    server_raw = data.get("server")
    if not isinstance(server_raw, dict):
        raise GatewayConfigurationError("gateway config requires a [server] table")
    server_allowed = {
        "bind_address", "port", "protocol", "token_file", "allowed_clients",
        "tls_cert_file", "tls_key_file", "max_request_bytes",
        "max_concurrent_requests", "rate_limit_per_second", "rate_limit_burst",
        "channel_wait_timeout_s", "request_timeout_s", "duplicate_cache_ttl_s",
        "duplicate_cache_max_entries",
    }
    unknown_server = sorted(set(server_raw) - server_allowed)
    if unknown_server:
        raise GatewayConfigurationError(
            "Unsupported [server] field(s): " + ", ".join(unknown_server))
    bind_address = server_raw.get("bind_address", "127.0.0.1")
    if not isinstance(bind_address, str) or not bind_address.strip():
        raise GatewayConfigurationError("server.bind_address must be explicit")
    bind_address = bind_address.strip()
    _positive_int(server_raw.get("port"), "server.port", maximum=65535) \
        if "port" in server_raw else None
    port = server_raw.get("port", 8080 if is_loopback_host(bind_address) else 8443)
    port = _positive_int(port, "server.port", maximum=65535)
    protocol = server_raw.get("protocol", PROTOCOL_VERSION)
    if protocol != PROTOCOL_VERSION:
        raise GatewayConfigurationError(
            f"Unsupported gateway protocol version {protocol!r}")
    token_file = server_raw.get("token_file")
    if not isinstance(token_file, str) or not token_file.strip():
        raise GatewayConfigurationError(
            "server.token_file is required (credentials must be outside tracked config)")
    token_file = _path(config_path, token_file)
    cert = server_raw.get("tls_cert_file")
    key = server_raw.get("tls_key_file")
    if (cert is None) != (key is None):
        raise GatewayConfigurationError(
            "tls_cert_file and tls_key_file must be configured together")
    if cert is not None:
        if not isinstance(cert, str) or not cert.strip() or \
                not isinstance(key, str) or not key.strip():
            raise GatewayConfigurationError(
                "TLS certificate and key paths must be non-empty strings")
        cert = _path(config_path, cert)
        key = _path(config_path, key)
    loopback_bind = is_loopback_host(bind_address)
    if not loopback_bind and cert is None:
        raise GatewayConfigurationError(
            "Non-loopback gateway binding requires TLS (tls_cert_file/tls_key_file); "
            "plaintext HTTP is only permitted on loopback for SSH tunnel mode")
    raw_allowed = server_raw.get("allowed_clients")
    if raw_allowed is None:
        if not loopback_bind:
            raise GatewayConfigurationError(
                "server.allowed_clients is required for non-loopback binding")
        raw_allowed = ["127.0.0.1/32", "::1/128"]
    if not isinstance(raw_allowed, list) or not raw_allowed:
        raise GatewayConfigurationError(
            "server.allowed_clients must be a non-empty array of IP/CIDR values")
    allowed_clients = []
    for value in raw_allowed:
        if not isinstance(value, str) or not value.strip():
            raise GatewayConfigurationError(
                "server.allowed_clients entries must be IP/CIDR strings")
        try:
            network = ipaddress.ip_network(value.strip(), strict=False)
        except ValueError as exc:
            raise GatewayConfigurationError(
                f"Invalid allowed_clients entry {value!r}") from exc
        if network.prefixlen == 0:
            raise GatewayConfigurationError(
                "server.allowed_clients must not permit every network address")
        allowed_clients.append(str(network))
    max_request_bytes = _positive_int(
        server_raw.get("max_request_bytes", MAX_REQUEST_BYTES_DEFAULT),
        "max_request_bytes", minimum=128, maximum=65536)
    max_concurrent = _positive_int(
        server_raw.get("max_concurrent_requests", 8),
        "max_concurrent_requests", maximum=128)
    rate = _positive_finite(
        server_raw.get("rate_limit_per_second", 50.0),
        "rate_limit_per_second", maximum=10000.0)
    burst = _positive_int(
        server_raw.get("rate_limit_burst", 100),
        "rate_limit_burst", maximum=10000)
    channel_wait = server_raw.get("channel_wait_timeout_s", 0.0)
    if isinstance(channel_wait, bool) or not isinstance(channel_wait, (int, float)) \
            or not math.isfinite(channel_wait) or not 0 <= channel_wait <= 5:
        raise GatewayConfigurationError(
            "channel_wait_timeout_s must be 0..5 seconds")
    channel_wait = float(channel_wait)
    cache_ttl = _positive_finite(
        server_raw.get("duplicate_cache_ttl_s", 60.0),
        "duplicate_cache_ttl_s", maximum=3600.0)
    cache_max = _positive_int(
        server_raw.get("duplicate_cache_max_entries", 256),
        "duplicate_cache_max_entries", maximum=100000)
    raw_channels = data.get("channels")
    if not isinstance(raw_channels, dict) or not raw_channels:
        raise GatewayConfigurationError(
            "gateway config requires at least one [channels.<id>] table")
    channels = {}
    canonical_paths = {}
    for channel_id, raw in raw_channels.items():
        channel = _parse_channel(channel_id, raw, config_path)
        canonical = str(Path(channel.serial_path).expanduser().resolve(strict=False))
        if canonical in canonical_paths:
            raise GatewayConfigurationError(
                f"channels {channel_id!r} and {canonical_paths[canonical]!r} "
                "resolve to the same serial device path")
        canonical_paths[canonical] = channel_id
        channels[channel_id] = channel
    worst_case = max(
        derive_network_timeout_s(
            serial_timeout_s=channel.serial_timeout_s,
            effective_gap_s=channel.effective_min_gap_s,
            recovery_window_s=channel.recovery_window_s,
            channel_wait_timeout_s=channel_wait,
            processing_margin_s=0.5)
        for channel in channels.values())
    default_request_timeout = max(4.0, round(worst_case + 0.25, 3))
    request_timeout = server_raw.get("request_timeout_s", default_request_timeout)
    request_timeout = _positive_finite(
        request_timeout, "request_timeout_s", maximum=600.0)
    if request_timeout < worst_case:
        raise GatewayConfigurationError(
            "request_timeout_s must cover the bounded worst-case gateway "
            f"processing path ({worst_case:.3f} s for configured channels)")
    server = GatewayServerConfig(
        bind_address=bind_address,
        port=port,
        protocol_version=protocol,
        token_file=token_file,
        allowed_clients=tuple(allowed_clients),
        tls_cert_file=cert,
        tls_key_file=key,
        max_request_bytes=max_request_bytes,
        max_concurrent_requests=max_concurrent,
        rate_limit_per_second=rate,
        rate_limit_burst=burst,
        channel_wait_timeout_s=channel_wait,
        request_timeout_s=request_timeout,
        duplicate_cache_ttl_s=cache_ttl,
        duplicate_cache_max_entries=cache_max,
    )
    command = None
    if "command" in data:
        command = _parse_command(data.get("command"), config_path=config_path,
                                 server=server, channels=channels)
    return GatewayConfig(server=server, channels=channels, command=command)
