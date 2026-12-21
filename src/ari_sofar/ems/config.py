"""Strict, separate TOML configuration for the read-only EMS research runtime.

Physical control modes are intentionally impossible: only ``shadow`` (or a
disabled configuration) is accepted. Operational research power limits are
mandatory and never default to unrestricted operation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import tomllib
from typing import Any

from ..devices import resolve_config_path
from .regulation import SupervisedRegulationConfig

EMS_STRATEGY_IDS = frozenset({
    "observe_autonomous", "zero_pcc", "charge_only",
    "fixed_battery_power", "phase_aware_research",
})
ALLOWED_MODES = frozenset({"shadow", "disabled"})
I32_MIN = -2147483648
I32_MAX = 2147483647


def _number(value, field_name, *, positive=False, non_negative=False,
            minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field_name} must be a finite number")
    value = float(value)
    if positive and value <= 0:
        raise ValueError(f"{field_name} must be greater than 0")
    if non_negative and value < 0:
        raise ValueError(f"{field_name} must be >= 0")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field_name} must be <= {maximum}")
    return value


def _integer(value, field_name, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field_name} must be <= {maximum}")
    return value


@dataclass(frozen=True)
class EmsLimits:
    max_charge_w: int
    max_discharge_w: int
    max_grid_import_w: int
    max_grid_export_w: int
    soc_min_pct: float = 0.0
    soc_max_pct: float = 100.0
    battery_min_temperature_c: float | None = None
    battery_max_temperature_c: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_charge_w": self.max_charge_w,
            "max_discharge_w": self.max_discharge_w,
            "max_grid_import_w": self.max_grid_import_w,
            "max_grid_export_w": self.max_grid_export_w,
            "soc_min_pct": self.soc_min_pct,
            "soc_max_pct": self.soc_max_pct,
            "battery_min_temperature_c": self.battery_min_temperature_c,
            "battery_max_temperature_c": self.battery_max_temperature_c,
        }


@dataclass(frozen=True)
class EmsValidationConfig:
    max_age_s: float = 5.0
    voltage_min_v: float = 50.0
    voltage_max_v: float = 500.0
    max_current_a: float = 500.0
    total_phase_tolerance_w: float = 50.0
    mandatory_measurements: tuple[str, ...] = ("pcc_active_power_total_w",)

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_age_s": self.max_age_s,
            "voltage_min_v": self.voltage_min_v,
            "voltage_max_v": self.voltage_max_v,
            "max_current_a": self.max_current_a,
            "total_phase_tolerance_w": self.total_phase_tolerance_w,
            "mandatory_measurements": list(self.mandatory_measurements),
        }

    def validation_options(self) -> dict[str, Any]:
        return {
            "max_age_s": self.max_age_s,
            "mandatory": self.mandatory_measurements,
            "voltage_limits_v": (self.voltage_min_v, self.voltage_max_v),
            "current_limits_a": (-self.max_current_a, self.max_current_a),
            "total_phase_tolerance_w": self.total_phase_tolerance_w,
        }


@dataclass(frozen=True)
class EmsEmonioConfig:
    """Optional read-only live feed from existing Emonio Viewer recordings.

    Disabled by default.  When enabled it reads the newest recording CSV row;
    it never opens a socket, starts a Modbus master or writes to the Viewer.
    """
    enabled: bool = False
    recordings_dir: str | None = None
    file_path: str | None = None
    viewer_url: str | None = None
    device_id: str | None = None
    request_timeout_s: float = 2.5
    max_age_s: float = 30.0
    measurement_location: str = (
        "operator_topology_upstream_of_transformer_branch_and_CHINT")
    phase_mapping: tuple[tuple[str, str], ...] = (("A", "L1"), ("B", "L2"),
                                                  ("C", "L3"))
    sign_conventions: tuple[tuple[str, str], ...] = (
        ("pcc_active", "signed_preserved_no_inversion"),
        ("reactive", "signed_preserved_capacitive_negative_per_meter"),
        ("source", "Emonio P3 meter float registers written by existing Viewer"),
    )
    synchronization_uncertainty_s: float | None = 0.75

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "recordings_dir": self.recordings_dir,
            "file_path": self.file_path,
            "viewer_url": self.viewer_url,
            "device_id": self.device_id,
            "request_timeout_s": self.request_timeout_s,
            "max_age_s": self.max_age_s,
            "source_type": ("viewer_api" if self.viewer_url else
                             "recording_csv" if (self.recordings_dir or self.file_path)
                             else None),
            "measurement_location": self.measurement_location,
            "phase_mapping": dict(self.phase_mapping),
            "sign_conventions": dict(self.sign_conventions),
            "synchronization_uncertainty_s": self.synchronization_uncertainty_s,
            "read_only_source": True,
            "physical_control": False,
        }


@dataclass(frozen=True)
class EmsDeviceConfig:
    device_id: str
    enabled: bool = True
    strategies: tuple[str, ...] = (
        "observe_autonomous", "zero_pcc", "charge_only", "phase_aware_research")

    def to_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "strategies": list(self.strategies)}


@dataclass(frozen=True)
class EmsConfig:
    enabled: bool
    mode: str
    decision_interval_s: float
    database: str | None
    retention_hours: float
    limits: EmsLimits
    validation: EmsValidationConfig = field(default_factory=EmsValidationConfig)
    devices: dict[str, EmsDeviceConfig] = field(default_factory=dict)
    strategies: dict[str, dict[str, Any]] = field(default_factory=dict)
    config_path: str | None = None
    recording_mode: str = "automatic"
    emonio: EmsEmonioConfig = field(default_factory=EmsEmonioConfig)
    regulation: SupervisedRegulationConfig = field(
        default_factory=SupervisedRegulationConfig)

    def __post_init__(self) -> None:
        if self.recording_mode not in ("automatic", "manual"):
            raise ValueError(
                "ems.recording_mode must be 'automatic' or 'manual'")

    @property
    def effective_mode(self) -> str:
        return "shadow" if self.enabled and self.mode == "shadow" else "disabled"

    @property
    def automatic_recording(self) -> bool:
        return (self.recording_mode == "automatic" and
                self.enabled and self.effective_mode == "shadow")

    @property
    def recording_supported(self) -> bool:
        return (self.enabled and self.effective_mode == "shadow" and
                bool(self.database))

    @property
    def active_devices(self) -> dict[str, EmsDeviceConfig]:
        if not self.enabled:
            return {}
        return {device_id: item for device_id, item in self.devices.items()
                if item.enabled}

    def strategy_config(self, strategy_id: str) -> dict[str, Any]:
        return dict(self.strategies.get(strategy_id) or {})

    def limits_for_output(self) -> dict[str, Any]:
        return self.limits.to_dict()

    def validation_for_output(self) -> dict[str, Any]:
        return self.validation.to_dict()


def default_disabled_config() -> EmsConfig:
    """Inert configuration used when no EMS research config is supplied."""
    limits = EmsLimits(max_charge_w=1, max_discharge_w=1,
                       max_grid_import_w=1, max_grid_export_w=1)
    return EmsConfig(enabled=False, mode="disabled", decision_interval_s=1.0,
                     database=None, retention_hours=168.0, limits=limits,
                     recording_mode="manual")


def _parse_limits(raw: Any) -> EmsLimits:
    if not isinstance(raw, dict):
        raise ValueError("ems.limits is required to prevent unrestricted operation")
    allowed = {
        "max_charge_w", "max_discharge_w", "max_grid_import_w",
        "max_grid_export_w", "soc_min_pct", "soc_max_pct",
        "battery_min_temperature_c", "battery_max_temperature_c",
    }
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ValueError("Unsupported ems.limits field(s): " + ", ".join(extra))
    required = ("max_charge_w", "max_discharge_w", "max_grid_import_w",
                "max_grid_export_w")
    missing = [key for key in required if key not in raw]
    if missing:
        raise ValueError("ems.limits missing required positive limit(s): " +
                         ", ".join(missing))
    max_charge = _integer(raw["max_charge_w"], "ems.limits.max_charge_w",
                          minimum=1, maximum=I32_MAX)
    max_discharge = _integer(raw["max_discharge_w"], "ems.limits.max_discharge_w",
                             minimum=1, maximum=I32_MAX)
    max_import = _integer(raw["max_grid_import_w"], "ems.limits.max_grid_import_w",
                          minimum=0, maximum=I32_MAX)
    max_export = _integer(raw["max_grid_export_w"], "ems.limits.max_grid_export_w",
                          minimum=0, maximum=I32_MAX)
    if max_import == 0 and max_export == 0:
        raise ValueError("ems.limits grid import/export limits cannot both be zero")
    soc_min = _number(raw.get("soc_min_pct", 0.0), "ems.limits.soc_min_pct",
                      minimum=0, maximum=100)
    soc_max = _number(raw.get("soc_max_pct", 100.0), "ems.limits.soc_max_pct",
                      minimum=0, maximum=100)
    if soc_min > soc_max:
        raise ValueError("ems.limits.soc_min_pct must not exceed soc_max_pct")
    tmin = raw.get("battery_min_temperature_c")
    tmax = raw.get("battery_max_temperature_c")
    tmin = (None if tmin is None else
            _number(tmin, "ems.limits.battery_min_temperature_c", minimum=-100, maximum=150))
    tmax = (None if tmax is None else
            _number(tmax, "ems.limits.battery_max_temperature_c", minimum=-100, maximum=150))
    if tmin is not None and tmax is not None and tmin > tmax:
        raise ValueError("ems.limits battery temperature bounds are reversed")
    return EmsLimits(max_charge, max_discharge, max_import, max_export,
                     soc_min, soc_max, tmin, tmax)


def _parse_emonio(raw: Any, config_path: Path) -> EmsEmonioConfig:
    if raw is None:
        return EmsEmonioConfig()
    if not isinstance(raw, dict):
        raise ValueError("ems.emonio must be a table")
    allowed = {
        "enabled", "recordings_dir", "file_path", "viewer_url",
        "device_id", "request_timeout_s", "max_age_s",
        "measurement_location", "phase_mapping", "sign_conventions",
        "synchronization_uncertainty_s",
    }
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ValueError("Unsupported ems.emonio field(s): " + ", ".join(extra))
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("ems.emonio.enabled must be a boolean")
    def optional_path(key):
        value = raw.get(key)
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"ems.emonio.{key} must be a non-empty path string")
        return str(resolve_config_path(config_path, value))
    recordings_dir = optional_path("recordings_dir")
    file_path = optional_path("file_path")
    viewer_url = raw.get("viewer_url")
    if viewer_url is not None:
        from ari_sofar.emonio_live import validate_viewer_url
        viewer_url = validate_viewer_url(viewer_url)
    device_id = raw.get("device_id")
    if device_id is not None:
        from ari_sofar.emonio_live import validate_device_id
        device_id = validate_device_id(device_id)
    if viewer_url is not None and device_id is None:
        raise ValueError(
            "ems.emonio.viewer_url requires explicit device_id; automatic "
            "selection across Emonio Viewer devices is refused")
    if device_id is not None and viewer_url is None:
        raise ValueError(
            "ems.emonio.device_id requires viewer_url for the live Viewer API source")
    if enabled and not recordings_dir and not file_path and not viewer_url:
        raise ValueError(
            "ems.emonio.enabled requires viewer_url+device_id or "
            "recordings_dir/file_path; no Emonio transport or competing poller "
            "is created by EMS")
    request_timeout = _number(raw.get("request_timeout_s", 2.5),
                              "ems.emonio.request_timeout_s",
                              positive=True, maximum=30)
    if request_timeout < 0.1:
        raise ValueError("ems.emonio.request_timeout_s must be at least 0.1")
    max_age = _number(raw.get("max_age_s", 30.0), "ems.emonio.max_age_s",
                      positive=True, maximum=86400)
    location = raw.get("measurement_location",
                       "operator_topology_upstream_of_transformer_branch_and_CHINT")
    if not isinstance(location, str) or not location.strip():
        raise ValueError("ems.emonio.measurement_location must be non-empty text")
    def string_map(key, default):
        value = raw.get(key, default)
        if not isinstance(value, dict) or not value:
            raise ValueError(f"ems.emonio.{key} must be a non-empty table")
        result = {}
        for map_key, map_value in value.items():
            if (not isinstance(map_key, str) or not map_key.strip() or
                    not isinstance(map_value, str) or not map_value.strip()):
                raise ValueError(
                    f"ems.emonio.{key} keys and values must be non-empty strings")
            result[map_key] = map_value
        return tuple(sorted(result.items()))
    phase_mapping = string_map("phase_mapping", {"A": "L1", "B": "L2", "C": "L3"})
    sign_conventions = string_map("sign_conventions", {
        "pcc_active": "signed_preserved_no_inversion",
        "reactive": "signed_preserved_capacitive_negative_per_meter",
        "source": "Emonio P3 meter float registers written by existing Viewer",
    })
    uncertainty = raw.get("synchronization_uncertainty_s", 0.75)
    if uncertainty is not None:
        uncertainty = _number(uncertainty,
                              "ems.emonio.synchronization_uncertainty_s",
                              non_negative=True, maximum=3600)
    return EmsEmonioConfig(
        enabled=enabled, recordings_dir=recordings_dir, file_path=file_path,
        viewer_url=viewer_url, device_id=device_id,
        request_timeout_s=request_timeout, max_age_s=max_age,
        measurement_location=location.strip(),
        phase_mapping=phase_mapping, sign_conventions=sign_conventions,
        synchronization_uncertainty_s=uncertainty)


def _parse_regulation(raw: Any) -> SupervisedRegulationConfig:
    if raw is None:
        return SupervisedRegulationConfig()
    if not isinstance(raw, dict):
        raise ValueError("ems.regulation must be a table")
    allowed = {
        "enabled", "mode", "target_pcc_w", "deadband_w", "max_step_w",
        "min_update_interval_s", "require_independent_emonio",
        "independent_emonio_max_abs_difference_w",
        "required_operating_mode", "evaluation_interval_s", "note",
    }
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ValueError("Unsupported ems.regulation field(s): " + ", ".join(extra))
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("ems.regulation.enabled must be a boolean")
    mode = raw.get("mode", "proposal_only")
    if mode not in ("proposal_only", "simulation_only"):
        raise ValueError(
            "ems.regulation.mode must be 'proposal_only' or 'simulation_only'; "
            "EMS has no direct physical write mode")
    target = _integer(raw.get("target_pcc_w", 0),
                      "ems.regulation.target_pcc_w",
                      minimum=I32_MIN, maximum=I32_MAX)
    deadband = _integer(raw.get("deadband_w", 10),
                        "ems.regulation.deadband_w",
                        minimum=0, maximum=I32_MAX)
    max_step = _integer(raw.get("max_step_w", 100),
                        "ems.regulation.max_step_w",
                        minimum=1, maximum=I32_MAX)
    interval = _number(raw.get("min_update_interval_s", 10.0),
                       "ems.regulation.min_update_interval_s",
                       positive=True, maximum=86400)
    require_emonio = raw.get("require_independent_emonio", True)
    if not isinstance(require_emonio, bool):
        raise ValueError(
            "ems.regulation.require_independent_emonio must be a boolean")
    discrepancy = raw.get("independent_emonio_max_abs_difference_w")
    if discrepancy is not None:
        discrepancy = _number(
            discrepancy,
            "ems.regulation.independent_emonio_max_abs_difference_w",
            non_negative=True)
    required_mode = _integer(raw.get("required_operating_mode", 3),
                             "ems.regulation.required_operating_mode",
                             minimum=0, maximum=4)
    evaluation_interval = _number(
        raw.get("evaluation_interval_s", 2.0),
        "ems.regulation.evaluation_interval_s", positive=True, maximum=60)
    if evaluation_interval < 0.5:
        raise ValueError("ems.regulation.evaluation_interval_s must be at least 0.5")
    note = raw.get(
        "note",
        "Disabled by default. Proposals require the existing explicit control "
        "authorization, fresh preflight, gateway rule and exact restoration.")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("ems.regulation.note must be non-empty text")
    return SupervisedRegulationConfig(
        enabled=enabled, mode=mode, target_pcc_w=target,
        deadband_w=deadband, max_step_w=max_step,
        min_update_interval_s=interval,
        require_independent_emonio=require_emonio,
        independent_emonio_max_abs_difference_w=discrepancy,
        required_operating_mode=required_mode,
        evaluation_interval_s=evaluation_interval, note=note.strip())


def _parse_validation(raw: Any) -> EmsValidationConfig:
    if raw is None:
        return EmsValidationConfig()
    if not isinstance(raw, dict):
        raise ValueError("ems.validation must be a table")
    allowed = {"max_age_s", "voltage_min_v", "voltage_max_v", "max_current_a",
               "total_phase_tolerance_w", "mandatory_measurements"}
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ValueError("Unsupported ems.validation field(s): " + ", ".join(extra))
    max_age = _number(raw.get("max_age_s", 5.0), "ems.validation.max_age_s",
                      positive=True, maximum=86400)
    vmin = _number(raw.get("voltage_min_v", 50.0), "ems.validation.voltage_min_v",
                   positive=True)
    vmax = _number(raw.get("voltage_max_v", 500.0), "ems.validation.voltage_max_v",
                   positive=True)
    if vmin >= vmax:
        raise ValueError("ems.validation voltage bounds are invalid")
    max_current = _number(raw.get("max_current_a", 500.0),
                          "ems.validation.max_current_a", positive=True)
    tolerance = _number(raw.get("total_phase_tolerance_w", 50.0),
                        "ems.validation.total_phase_tolerance_w", non_negative=True)
    mandatory_raw = raw.get("mandatory_measurements",
                            ["pcc_active_power_total_w"])
    if (not isinstance(mandatory_raw, list) or
            any(not isinstance(item, str) or not item for item in mandatory_raw)):
        raise ValueError("ems.validation.mandatory_measurements must be a string list")
    return EmsValidationConfig(max_age, vmin, vmax, max_current, tolerance,
                               tuple(mandatory_raw))


def _parse_strategy_config(strategy_id: str, raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"ems.strategies.{strategy_id} must be a table")
    if strategy_id == "observe_autonomous":
        if raw:
            raise ValueError("observe_autonomous accepts no configuration options")
        return {}
    if strategy_id == "zero_pcc":
        extra = set(raw) - {"target_w"}
        if extra:
            raise ValueError("zero_pcc unsupported option(s): " + ", ".join(sorted(extra)))
        target = _integer(raw.get("target_w", 0), "ems.strategies.zero_pcc.target_w",
                          minimum=I32_MIN, maximum=I32_MAX)
        return {"target_w": target}
    if strategy_id == "charge_only":
        extra = set(raw) - {"target_grid_w"}
        if extra:
            raise ValueError("charge_only unsupported option(s): " + ", ".join(sorted(extra)))
        target = _integer(raw.get("target_grid_w", 0),
                          "ems.strategies.charge_only.target_grid_w",
                          minimum=I32_MIN, maximum=I32_MAX)
        return {"target_grid_w": target}
    if strategy_id == "fixed_battery_power":
        extra = set(raw) - {"target_grid_w", "battery_power_w"}
        if extra:
            raise ValueError("fixed_battery_power unsupported option(s): " +
                             ", ".join(sorted(extra)))
        target = _integer(raw.get("target_grid_w", 0),
                          "ems.strategies.fixed_battery_power.target_grid_w",
                          minimum=I32_MIN, maximum=I32_MAX)
        power = _integer(raw.get("battery_power_w", 0),
                         "ems.strategies.fixed_battery_power.battery_power_w",
                         minimum=I32_MIN, maximum=I32_MAX)
        return {"target_grid_w": target, "battery_power_w": power}
    if strategy_id == "phase_aware_research":
        extra = set(raw) - {"noise_threshold_w", "aggregate_target_w"}
        if extra:
            raise ValueError("phase_aware_research unsupported option(s): " +
                             ", ".join(sorted(extra)))
        noise = _number(raw.get("noise_threshold_w", 10.0),
                        "ems.strategies.phase_aware_research.noise_threshold_w",
                        non_negative=True)
        result = {"noise_threshold_w": noise}
        if "aggregate_target_w" in raw:
            result["aggregate_target_w"] = _integer(
                raw["aggregate_target_w"],
                "ems.strategies.phase_aware_research.aggregate_target_w",
                minimum=I32_MIN, maximum=I32_MAX)
        return result
    raise ValueError(f"Unknown EMS strategy {strategy_id!r}")


def load_ems_config(path: str | Path) -> EmsConfig:
    """Load strict separate EMS research configuration from TOML."""
    path = Path(path).expanduser().resolve()
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    if set(data) - {"ems"}:
        raise ValueError("EMS configuration supports only the [ems] table")
    raw = data.get("ems")
    if not isinstance(raw, dict):
        raise ValueError("EMS configuration requires an [ems] table")
    allowed = {"enabled", "mode", "decision_interval_s", "database",
               "retention_hours", "recording_mode", "limits", "validation",
               "devices", "strategies", "emonio", "regulation"}
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ValueError("Unsupported ems field(s): " + ", ".join(extra))
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("ems.enabled must be a boolean")
    mode = raw.get("mode", "shadow")
    if not isinstance(mode, str) or mode not in ALLOWED_MODES:
        raise ValueError(
            "ems.mode must be 'shadow' or 'disabled'; physical control execution "
            "modes are not supported")
    decision_interval = _number(raw.get("decision_interval_s", 1.0),
                                "ems.decision_interval_s", positive=True,
                                maximum=86400)
    database_raw = raw.get("database", "ari-sofar-ems.sqlite")
    if not isinstance(database_raw, str) or not database_raw.strip():
        raise ValueError("ems.database must be a non-empty path string")
    database = str(resolve_config_path(path, database_raw))
    retention = _number(raw.get("retention_hours", 168.0),
                        "ems.retention_hours", positive=True, maximum=24 * 365 * 10)
    recording_mode = raw.get("recording_mode", "automatic")
    if not isinstance(recording_mode, str) or recording_mode not in (
            "automatic", "manual"):
        raise ValueError(
            "ems.recording_mode must be 'automatic' or 'manual'")
    limits = _parse_limits(raw.get("limits"))
    validation = _parse_validation(raw.get("validation"))
    emonio = _parse_emonio(raw.get("emonio"), path)
    regulation = _parse_regulation(raw.get("regulation"))
    strategies_raw = raw.get("strategies") or {}
    if not isinstance(strategies_raw, dict):
        raise ValueError("ems.strategies must be a table map")
    strategies: dict[str, dict[str, Any]] = {}
    for strategy_id, strategy_raw in strategies_raw.items():
        if strategy_id not in EMS_STRATEGY_IDS:
            raise ValueError(f"Unknown EMS strategy {strategy_id!r}")
        strategies[strategy_id] = _parse_strategy_config(strategy_id, strategy_raw)
    devices_raw = raw.get("devices") or {}
    if not isinstance(devices_raw, dict):
        raise ValueError("ems.devices must be a table map")
    devices: dict[str, EmsDeviceConfig] = {}
    for device_id, device_raw in devices_raw.items():
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError("ems.devices keys must be non-empty device IDs")
        if not isinstance(device_raw, dict):
            raise ValueError(f"ems.devices.{device_id} must be a table")
        extra_device = set(device_raw) - {"enabled", "strategies"}
        if extra_device:
            raise ValueError(f"Unsupported ems.devices.{device_id} field(s): " +
                             ", ".join(sorted(extra_device)))
        device_enabled = device_raw.get("enabled", True)
        if not isinstance(device_enabled, bool):
            raise ValueError(f"ems.devices.{device_id}.enabled must be a boolean")
        selected = device_raw.get("strategies")
        if selected is None:
            selected = ("observe_autonomous", "zero_pcc", "charge_only",
                        "phase_aware_research")
        if (not isinstance(selected, (list, tuple)) or not selected or
                any(not isinstance(item, str) for item in selected)):
            raise ValueError(f"ems.devices.{device_id}.strategies must be a non-empty string list")
        if len(set(selected)) != len(selected):
            raise ValueError(f"ems.devices.{device_id}.strategies contains duplicates")
        unknown = sorted(set(selected) - EMS_STRATEGY_IDS)
        if unknown:
            raise ValueError(f"Unknown strategy for {device_id}: " + ", ".join(unknown))
        devices[device_id] = EmsDeviceConfig(device_id, device_enabled,
                                             tuple(selected))
    # Ensure every configured strategy has explicit validated defaults in the
    # effective configuration map; no strategy receives unvalidated free-form
    # parameters.
    for device in devices.values():
        for strategy_id in device.strategies:
            strategies.setdefault(strategy_id,
                                  _parse_strategy_config(strategy_id, None))
    return EmsConfig(
        enabled=enabled, mode=mode, decision_interval_s=decision_interval,
        database=database, retention_hours=retention, limits=limits,
        validation=validation, devices=devices, strategies=strategies,
        config_path=str(path), recording_mode=recording_mode, emonio=emonio,
        regulation=regulation)


def validate_ems_database_separation(config: EmsConfig, production_database: str | Path) -> None:
    if config.database is None:
        return
    if Path(config.database).resolve() == Path(production_database).resolve():
        raise ValueError(
            "EMS research database must be separate from the production "
            "measurement database; refusing identical path")


def validate_ems_devices(config: EmsConfig, configured_device_ids) -> None:
    known = set(configured_device_ids)
    unknown = sorted(set(config.devices) - known)
    if unknown:
        raise ValueError("EMS configuration references unknown device(s): " +
                         ", ".join(unknown))
