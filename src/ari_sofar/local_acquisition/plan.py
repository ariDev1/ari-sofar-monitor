"""Fixed shared acquisition plan and measured timing estimates for Phase 3B.

Phase 3A live measurements (ARI, 9600 baud, 1 s monitor cycle) showed an
average full cycle of 0.668 s, block latencies AC ~180 ms, PV/battery ~64 ms,
each LOAD block ~63 ms, state ~52 ms and DC bus ~61 ms, with a 0.092 s average
inter-cycle gap.  Those measurements replace the earlier theoretical 39%
estimate for scheduling decisions here.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import statistics
import time

from ..acquisition import (BLOCKS, LOAD_MASK_BLOCK, LOAD_REGISTERS,
                            STATE_BLOCK)
from ..ems_controller.plan import BLOCK_SPECS as EMS_BLOCK_SPECS
from ..ems_controller.plan import MASK_SPECS as EMS_MASK_SPECS
from ..ems_controller.plan import PARTIAL_FAULT_1_18_SPEC
from ..scheduling import (DC_BUS_MEASUREMENT, FALLBACK_LATENCY_S,
                          LATENCY_HISTORY, LATENCY_WINDOW_S)

# Phase 3A measured block latencies (seconds) used as conservative defaults
# until the local owner has its own recent samples.
DEVICE_REFUSED_MODBUS_EXCEPTION_CODE = 0x03
DEVICE_REFUSED_COOLDOWN_S = 60.0


def is_device_refused_exception(
        error_category: str | None,
        exception_code: int | None) -> bool:
    """True only for an allowlisted block explicitly refused with Modbus 0x03."""
    return bool(
        error_category == "modbus_exception" and
        exception_code == DEVICE_REFUSED_MODBUS_EXCEPTION_CODE)


PHASE3A_MEASURED_LATENCY_S = {
    "ac": 0.180, "pv": 0.065, "battery": 0.065,
    "load_mask": 0.064, "load_total": 0.063, "load_l1": 0.063,
    "load_l2": 0.063, "load_l3": 0.064,
    "state": 0.052, "dc_bus_voltage": 0.061,
    "energy_storage_mode": 0.036,
    "passive_timeout_action": 0.040,
    "passive_schedule": 0.046,
    "fault_words_1_18": 0.071,
    "fault_words_19_30": 0.058,
    "bms_realtime": 0.050,
    "bms_alarms": 0.040,
    "bms_version": 0.036,
    "battery_current_limits": 0.040,
    "realtime_sysinfo_mask": 0.042,
    "battery_totals_mask": 0.042,
    "bms_system_mask": 0.042,
    "remote_control_mask": 0.042,
    "remote3_mask": 0.042,
    "internal_measurement_mask": 0.042,
    "pcu_selector": 0.040,
    "pcu_population": 0.050,
    "pcu_identity": 0.060,
    "pcu_state_temperature": 0.050,
    "pcu_electrical": 0.055,
}


@dataclass(frozen=True)
class LocalBlockSpec:
    name: str
    address: int
    count: int
    kind: str
    interval_group: str
    description: str


LOAD_MASK_SPEC = LocalBlockSpec(
    LOAD_MASK_BLOCK[0], LOAD_MASK_BLOCK[1], LOAD_MASK_BLOCK[2],
    "essential", "essential", "AC LOAD/EPS capability mask")
INTERNAL_MASK_SPEC = LocalBlockSpec(
    "internal_measurement_mask", 0x06C0, 4, "mask", "mask",
    "Internal measurement capability mask (0x06C0-0x06FF)")

ESSENTIAL_SPECS = tuple(
    [LocalBlockSpec(name, address, count, "essential", "essential",
                    f"Essential {name} block")
     for name, address, count in BLOCKS] +
    [LOAD_MASK_SPEC,
     *[LocalBlockSpec(block_name, address, 1, "essential", "essential",
                      f"AC LOAD/EPS {block_name}")
       for _definition_id, address, block_name in LOAD_REGISTERS]]
)
ESSENTIAL_NAMES = frozenset(spec.name for spec in ESSENTIAL_SPECS)
LOAD_REGISTER_NAMES = frozenset(
    block_name for _definition_id, _address, block_name in LOAD_REGISTERS)

STATE_SPEC = LocalBlockSpec(
    STATE_BLOCK[0], STATE_BLOCK[1], STATE_BLOCK[2],
    "optional_state", "state", "Inverter operating state")
DC_BUS_SPEC = LocalBlockSpec(
    "dc_bus_voltage", DC_BUS_MEASUREMENT.address,
    DC_BUS_MEASUREMENT.count, "optional_state", "dc_bus",
    "Internal DC bus voltage")

# Reviewed local capability-mask plan. 0x0500 is read in the essential
# sequence before the signed LOAD/EPS registers; 0x06C0 gates the internal
# DC-bus register; the remaining masks are the reviewed EMS read-plan masks.
MASK_NAMES = (
    "load_mask", "internal_measurement_mask", *tuple(EMS_MASK_SPECS),
)
# Backward-compatible short name for the EMS-only subset.
EMS_MASK_NAMES = tuple(EMS_MASK_SPECS)
CONTROL_NAMES = (
    "energy_storage_mode", "passive_timeout_action", "passive_schedule",
    "fault_words_1_18", "fault_words_19_30", "bms_realtime",
    "bms_alarms", "bms_version", "battery_current_limits",
)

def _control_group(name: str) -> str:
    if name in ("energy_storage_mode", "passive_timeout_action",
                "passive_schedule"):
        return "mode"
    if name in ("battery_current_limits", "bms_version"):
        return "battery_limits"
    # Safety-critical BMS protection/alarms and inverter fault words have a
    # dedicated cadence controlled by passive_fault_bms_interval_s.
    return "bms_protection"


MASK_SPECS_ORDER = (
    LOAD_MASK_SPEC,
    INTERNAL_MASK_SPEC,
    *tuple(
        LocalBlockSpec(mask.name, mask.address, mask.count, "mask", "mask",
                       mask.description)
        for mask in (EMS_MASK_SPECS[name] for name in EMS_MASK_NAMES)
    ),
)
# Optional mask reads exclude 0x0500, which is already part of the essential
# one-second sequence and must not be duplicated in ALL_SPECS.
OPTIONAL_MASK_SPECS = tuple(
    spec for spec in MASK_SPECS_ORDER if spec.name not in ESSENTIAL_NAMES)

CONTROL_SPECS_ORDER = tuple(
    LocalBlockSpec(spec.name, spec.address, spec.count, "control",
                   _control_group(spec.name), spec.description)
    for spec in (EMS_BLOCK_SPECS[name] for name in CONTROL_NAMES)
)

# Dynamic extra read plan: the supported 12-word prefix is scheduled and
# published only when the parent 0x0405/18 block is partial exactly
# 0x0405..0x0410.  It is intentionally not part of ALL_SPECS so full-mask
# devices never perform a duplicate read.
PARTIAL_FAULT_BLOCK = LocalBlockSpec(
    PARTIAL_FAULT_1_18_SPEC.name,
    PARTIAL_FAULT_1_18_SPEC.address,
    PARTIAL_FAULT_1_18_SPEC.count,
    "control", "bms_protection",
    PARTIAL_FAULT_1_18_SPEC.description)
EXTRA_SPECS_BY_NAME = {PARTIAL_FAULT_BLOCK.name: PARTIAL_FAULT_BLOCK}

# Mandatory protection/BMS/fault evidence blocks.  The local owner gives these
# deadline-aware scheduling priority and never lets the soft cycle budget
# silently exclude them from service until their freshness deadline.
MANDATORY_PROTECTION_NAMES = frozenset({
    "fault_words_1_18",
    "fault_words_19_30",
    "bms_realtime",
    "bms_alarms",
    "bms_version",
    "battery_current_limits",
    PARTIAL_FAULT_BLOCK.name,
})

# Reviewed mask gating for every non-essential gated block: (mask name, mask
# base address).  A gated address is requested only when its fresh mask is a
# valid four-word mask whose own self-bits are set and whose target bit is set.
GATED_BLOCK_MASKS: dict[str, tuple[str, int]] = {
    block_name: ("load_mask", LOAD_MASK_BLOCK[1])
    for _definition_id, _address, block_name in LOAD_REGISTERS
}
GATED_BLOCK_MASKS["dc_bus_voltage"] = (
    INTERNAL_MASK_SPEC.name, INTERNAL_MASK_SPEC.address)
GATED_BLOCK_MASKS["state"] = (
    EMS_BLOCK_SPECS["operating_state"].mask_name,
    EMS_MASK_SPECS[EMS_BLOCK_SPECS["operating_state"].mask_name].address)
for _name in CONTROL_NAMES:
    _ems_spec = EMS_BLOCK_SPECS[_name]
    if _ems_spec.mask_name is not None:
        _mask = EMS_MASK_SPECS[_ems_spec.mask_name]
        GATED_BLOCK_MASKS[_name] = (_mask.name, _mask.address)
_partial_fault_mask = EMS_MASK_SPECS[
    PARTIAL_FAULT_1_18_SPEC.mask_name]
GATED_BLOCK_MASKS[PARTIAL_FAULT_BLOCK.name] = (
    _partial_fault_mask.name, _partial_fault_mask.address)
PARTIAL_MASK_BLOCK_NAMES = frozenset(
    name for name in CONTROL_NAMES if EMS_BLOCK_SPECS[name].allow_partial_mask)

# Selected-module PCU telemetry (manufacturer-documented FC03 reads only;
# selector 0x6044 is read for provenance and never written). Optional/slow:
# these blocks are scheduled only in cycle slack and never enter the essential
# 1 s acquisition sequence.
PCU_POPULATION_SPEC = LocalBlockSpec(
    "pcu_population", 0x6004, 1, "pcu", "pcu",
    "Read-only PCU online population 0x6004/1 for selected identity validation")
PCU_IDENTITY_SPEC = LocalBlockSpec(
    "pcu_identity", 0x6010, 11, "pcu", "pcu",
    "Read-only selected PCU module identity/serial 0x6010/11")
PCU_SPECS_ORDER = (
    LocalBlockSpec("pcu_selector", 0x6044, 1, "pcu", "pcu",
                   "PCU selector readback 0x6044/1; selected module only"),
    LocalBlockSpec("pcu_state_temperature", 0x6020, 3, "pcu", "pcu",
                   "PCU state and internal/radiator temperatures 0x6020/3"),
    LocalBlockSpec("pcu_electrical", 0x602C, 4, "pcu", "pcu",
                   "PCU high/low-side voltage, low-side current/power 0x602C/4"),
)

ALL_SPECS = ESSENTIAL_SPECS + (STATE_SPEC, DC_BUS_SPEC) + \
    OPTIONAL_MASK_SPECS + CONTROL_SPECS_ORDER + PCU_SPECS_ORDER
SPEC_BY_NAME = {spec.name: spec for spec in ALL_SPECS}
SPEC_BY_RANGE = {(spec.address, spec.count): spec for spec in ALL_SPECS}
SPEC_ORDER = {spec.name: index for index, spec in enumerate(ALL_SPECS)}


def default_latency_s(spec: LocalBlockSpec) -> float:
    if spec.name in PHASE3A_MEASURED_LATENCY_S:
        return PHASE3A_MEASURED_LATENCY_S[spec.name]
    if spec.count >= 18:
        return 0.071
    if spec.count >= 12:
        return 0.058
    if spec.count >= 8:
        return 0.050
    if spec.count >= 4:
        return 0.045
    if spec.count >= 2:
        return 0.040
    return 0.036


def spec_for_range(address: int, count: int) -> LocalBlockSpec | None:
    exact = SPEC_BY_RANGE.get((address, count))
    if exact is not None:
        return exact
    for spec in ALL_SPECS:
        if spec.address <= address and address + count <= spec.address + spec.count:
            return spec
    return None


class TimingEstimator:
    """Bounded robust recent latency per block with Phase 3A defaults.

    A single slow successful read must not inflate the scheduling estimate for
    the whole latency window and starve its block.  With enough samples the
    estimate uses the median; with two samples it uses the lower value; with a
    single sample it is capped at twice the Phase 3A default.  Repeated slow
    successful reads still raise the estimate, while failed reads are never
    recorded here and therefore never hide or fabricate freshness.
    """

    def __init__(self):
        self._samples: dict[str, deque[tuple[float, float]]] = {}

    @staticmethod
    def _robust_estimate(spec: LocalBlockSpec,
                         samples: list[float]) -> float:
        default = max(default_latency_s(spec), FALLBACK_LATENCY_S / 5.0)
        if len(samples) == 1:
            return max(default, min(samples[0], default * 2.0))
        if len(samples) == 2:
            return min(samples)
        return float(statistics.median(samples))

    def estimate(self, spec: LocalBlockSpec, now: float | None = None) -> float:
        current = time.monotonic() if now is None else float(now)
        samples = [latency for observed, latency in self._samples.get(spec.name, ())
                   if current - observed <= LATENCY_WINDOW_S]
        if samples:
            return self._robust_estimate(spec, samples)
        return max(default_latency_s(spec), FALLBACK_LATENCY_S / 5.0)

    def estimate_range(self, address: int, count: int,
                       now: float | None = None) -> float:
        spec = spec_for_range(address, count)
        if spec is not None:
            return self.estimate(spec, now)
        return 0.071 if count >= 12 else 0.058 if count >= 8 else \
            0.050 if count >= 4 else 0.040

    def record(self, spec: LocalBlockSpec, latency_ms: float | None,
               now: float | None = None) -> None:
        if latency_ms is None:
            return
        current = time.monotonic() if now is None else float(now)
        self._samples.setdefault(spec.name, deque(maxlen=LATENCY_HISTORY)).append(
            (current, max(0.0, float(latency_ms) / 1000.0)))
