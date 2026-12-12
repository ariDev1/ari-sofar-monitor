"""Opt-in, mask-gated identity observations on the owning electrical worker.

The explicit device-assigned auxiliary catalogue supplies definitions, while
this reviewed list alone grants FC03 physical-read authorization. No BMS
selector, setting or undocumented address belongs to this plan.
"""
from datetime import datetime, timezone
import time
import uuid

from .auxiliary import mask_supports
from .auxiliary_probe import AUX_DECODER, MASK_FOR, REVIEWED, auxiliary_read
from .measurements import BlockResult

IDENTITY_READS = (
    "general_capability_mask", "modbus_protocol_version",
    "system_info_capability_mask", "inverter_serial_14",
    "hardware_version", "communication_chip_firmware",
    "dsp_master_firmware", "dsp_slave_firmware",
    "internal_measurement_mask", "inverter_rated_power",
)
REVIEWED_ADDRESSES = {
    "general_capability_mask": (0x0040, 4),
    "modbus_protocol_version": (0x0044, 1),
    "system_info_capability_mask": (0x0440, 4),
    "inverter_serial_14": (0x0445, 7),
    "hardware_version": (0x044D, 2),
    "communication_chip_firmware": (0x044F, 4),
    "dsp_master_firmware": (0x0453, 4),
    "dsp_slave_firmware": (0x0457, 4),
    "internal_measurement_mask": (0x06C0, 4),
    "inverter_rated_power": (0x06ED, 1),
}


class MetadataDiscovery:
    def __init__(self, catalogue, interval):
        definitions = {d.id: d for d in catalogue.definitions}
        if (catalogue.id != "sofar_g3_aux_122_research" or
            catalogue.version != "0.3.0-candidate3" or
            any(name not in REVIEWED or name not in definitions or
                (definitions[name].address, definitions[name].count) != REVIEWED_ADDRESSES[name]
                for name in IDENTITY_READS)):
            raise ValueError("Identity reads require an assigned, reviewed auxiliary catalogue")
        self.catalogue = catalogue
        self.definitions = definitions
        self.interval = interval
        self.next_due = 0.0
        self.snapshot_id = None
        self.index = 0
        self.masks = {}

    def _finish(self, store, status="interrupted"):
        if self.snapshot_id:
            store.finish_auxiliary(self.snapshot_id, datetime.now(timezone.utc).isoformat(),
                                   status=status)
            self.snapshot_id = None
        self.index = 0
        self.masks = {}

    def reconnect(self, store):
        # A partial snapshot stays explicit evidence, never a successful refresh.
        self._finish(store)
        self.next_due = 0.0

    def close(self, store):
        self._finish(store)

    def step(self, device, transport, store, *, cycle_elapsed, min_slack=0.25):
        """At most one optional request, only after a completed electrical cycle."""
        now = time.monotonic()
        if not self.snapshot_id and now < self.next_due:
            return
        if device.poll_interval - cycle_elapsed <= min_slack:
            return
        if self.snapshot_id is None:
            self.snapshot_id = str(uuid.uuid4())
            self.index = 0
            self.masks = {}
            store.begin_auxiliary(self.snapshot_id, device.id, "device_metadata",
                                  datetime.now(timezone.utc).isoformat(),
                                  self.catalogue.id, self.catalogue.version, AUX_DECODER)
        name = IDENTITY_READS[self.index]
        definition = self.definitions[name]
        gate = MASK_FOR.get(name)
        outcome = None
        if gate:
            mask = self.masks.get(gate)
            if mask is None or mask.outcome != "success":
                outcome = "mask_unavailable"
            elif not all(mask_supports(mask.raw, self.definitions[gate].address,
                                       definition.address + offset)
                         for offset in range(definition.count)):
                outcome = "unsupported_by_mask"
        if outcome:
            at = datetime.now(timezone.utc)
            store.add_auxiliary_block(self.snapshot_id, name, BlockResult(
                name, definition.address, definition.count, at, None, None,
                None, outcome, f"Not requested: {outcome}"))
        else:
            result = auxiliary_read(device, transport, definition, store, self.snapshot_id)
            if name.endswith("_mask"):
                self.masks[name] = result
        self.index += 1
        if self.index == len(IDENTITY_READS):
            self._finish(store, status="completed")
            self.next_due = time.monotonic() + self.interval
