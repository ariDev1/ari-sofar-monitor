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
import time

from ..acquisition import (BLOCKS, LOAD_MASK_BLOCK, LOAD_REGISTERS,
                            STATE_BLOCK)
from ..ems_controller.plan import BLOCK_SPECS as EMS_BLOCK_SPECS
from ..ems_controller.plan import MASK_SPECS as EMS_MASK_SPECS
from ..scheduling import (DC_BUS_MEASUREMENT, FALLBACK_LATENCY_S,
                          LATENCY_HISTORY, LATENCY_WINDOW_S)

# Phase 3A measured block latencies (seconds) used as conservative defaults
# until the local owner has its own recent samples.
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
    "pcu_selector": 0.040,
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


ESSENTIAL_SPECS = tuple(
    [LocalBlockSpec(name, address, count, "essential", "essential",
                    f"Essential {name} block")
     for name, address, count in BLOCKS] +
    [LocalBlockSpec(LOAD_MASK_BLOCK[0], LOAD_MASK_BLOCK[1],
                    LOAD_MASK_BLOCK[2], "essential", "essential",
                    "AC LOAD/EPS capability mask"),
     *[LocalBlockSpec(block_name, address, 1, "essential", "essential",
                      f"AC LOAD/EPS {block_name}")
       for _definition_id, address, block_name in LOAD_REGISTERS]]
)

STATE_SPEC = LocalBlockSpec(
    STATE_BLOCK[0], STATE_BLOCK[1], STATE_BLOCK[2],
    "optional_state", "state", "Inverter operating state")
DC_BUS_SPEC = LocalBlockSpec(
    "dc_bus_voltage", DC_BUS_MEASUREMENT.address,
    DC_BUS_MEASUREMENT.count, "optional_state", "dc_bus",
    "Internal DC bus voltage")

MASK_NAMES = tuple(EMS_MASK_SPECS)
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


MASK_SPECS_ORDER = tuple(
    LocalBlockSpec(mask.name, mask.address, mask.count, "mask", "mask",
                   mask.description)
    for mask in (EMS_MASK_SPECS[name] for name in MASK_NAMES)
)

CONTROL_SPECS_ORDER = tuple(
    LocalBlockSpec(spec.name, spec.address, spec.count, "control",
                   _control_group(spec.name), spec.description)
    for spec in (EMS_BLOCK_SPECS[name] for name in CONTROL_NAMES)
)

# Selected-module PCU telemetry (manufacturer-documented FC03 reads only;
# selector 0x6044 is read for provenance and never written). Optional/slow:
# these blocks are scheduled only in cycle slack and never enter the essential
# 1 s acquisition sequence.
PCU_SPECS_ORDER = (
    LocalBlockSpec("pcu_selector", 0x6044, 1, "pcu", "pcu",
                   "PCU selector readback 0x6044/1; selected module only"),
    LocalBlockSpec("pcu_state_temperature", 0x6020, 3, "pcu", "pcu",
                   "PCU state and internal/radiator temperatures 0x6020/3"),
    LocalBlockSpec("pcu_electrical", 0x602C, 4, "pcu", "pcu",
                   "PCU high/low-side voltage, low-side current/power 0x602C/4"),
)

ALL_SPECS = ESSENTIAL_SPECS + (STATE_SPEC, DC_BUS_SPEC) + \
    MASK_SPECS_ORDER + CONTROL_SPECS_ORDER + PCU_SPECS_ORDER
SPEC_BY_NAME = {spec.name: spec for spec in ALL_SPECS}
SPEC_BY_RANGE = {(spec.address, spec.count): spec for spec in ALL_SPECS}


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
    """Bounded recent max latency per block with Phase 3A defaults."""

    def __init__(self):
        self._samples: dict[str, deque[tuple[float, float]]] = {}

    def estimate(self, spec: LocalBlockSpec, now: float | None = None) -> float:
        current = time.monotonic() if now is None else float(now)
        samples = [latency for observed, latency in self._samples.get(spec.name, ())
                   if current - observed <= LATENCY_WINDOW_S]
        if samples:
            return max(samples)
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
