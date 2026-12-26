"""Opt-in, mask-gated identity observations on the owning electrical worker.

The explicit device-assigned auxiliary catalogue supplies definitions, while
this reviewed list alone grants FC03 physical-read authorization. No BMS
selector, setting or undocumented address belongs to this plan. BMS reads are
additionally opt-in per device and only run after the BMS mask answered.
"""
from collections import deque
from datetime import datetime, timezone
import time
import uuid

from .auxiliary import mask_supports
from .auxiliary_probe import (AUX_DECODER, BMS_READS, MASK_FOR, REVIEWED,
                              auxiliary_read, usable_mask_words)
from .measurements import BlockResult

IDENTITY_READS = (
    "general_capability_mask", "modbus_protocol_version",
    "system_info_capability_mask", "inverter_serial_14",
    "hardware_version", "communication_chip_firmware",
    "dsp_master_firmware", "dsp_slave_firmware",
    "internal_measurement_mask", "inverter_rated_power",
    # Blocks that gate the battery-configuration and energy-counter items.
    "config_battery_mask", "energy_statistics_mask",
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
    "config_battery_mask": (0x1040, 4),
    "energy_statistics_mask": (0x0680, 4),
    "bms_system_mask": (0x9000, 4),
    "bms_manufacturer": (0x9007, 4),
    "bms_version": (0x900B, 1),
    "bms_cell_type": (0x900C, 1),
    "bms_pack_layout": (0x900D, 1),
    "bms_alarms": (0x9016, 2),
    "battery_block_mask": (0x0600, 4),
    "battery_cycle_count": (0x060A, 1),
    "battery_totals_mask": (0x0640, 4),
    "battery_power_total_raw": (0x0667, 1),
    "battery_capacity_total": (0x0668, 1),
    "battery_soh_total": (0x0669, 1),
    "battery_string_count": (0x066A, 1),
    "battery_charging_voltage": (0x1048, 1),
    "battery_undervoltage_protection": (0x1049, 1),
    "battery_minimum_discharge_voltage": (0x104A, 1),
    "battery_max_charge_current": (0x104B, 1),
    "battery_max_discharge_current": (0x104C, 1),
    "battery_configured_capacity_ah": (0x104F, 1),
    "battery_rated_voltage": (0x1050, 1),
    "battery_config_cell_type": (0x1051, 1),
    "battery_eps_buffer": (0x1052, 1),
    "battery_charge_total_lifetime": (0x0696, 2),
    "battery_discharge_total_lifetime": (0x069A, 2),
    "bms_online_groups": (0x9022, 1),
    "bms_pack_mask": (0x9040, 4),
    "bms_served_pack": (0x9044, 1),
    "bms_pack_remaining_ah": (0x9072, 1),
    "bms_pack_full_ah": (0x9073, 1),
    "bms_pack_cycles": (0x9074, 1),
}
SUPPORTED_CATALOGUES = ("0.3.0-candidate3", "0.4.0-candidate4",
                        "0.5.0-candidate6")


class MetadataDiscovery:
    def __init__(self, catalogue, interval, *, include_bms=False):
        definitions = {d.id: d for d in catalogue.definitions}
        if (catalogue.id != "sofar_g3_aux_122_research" or
            catalogue.version not in SUPPORTED_CATALOGUES or
            any(name not in REVIEWED or name not in definitions or
                (definitions[name].address, definitions[name].count) != REVIEWED_ADDRESSES[name]
                for name in IDENTITY_READS)):
            raise ValueError("Identity reads require an assigned, reviewed auxiliary catalogue")
        if include_bms and any(name not in definitions or
                               (definitions[name].address, definitions[name].count) !=
                               REVIEWED_ADDRESSES[name] for name in BMS_READS):
            raise ValueError("BMS discovery requires the reviewed BMS definitions")
        self.catalogue = catalogue
        self.definitions = definitions
        self.interval = interval
        self.include_bms = bool(include_bms)
        self.next_due = 0.0
        self.snapshot_id = None
        self.index = 0
        self.masks = {}
        # None = not attempted, True = mask answered, False = do not retry this session.
        self.bms_state = None
        # Recent successful auxiliary latencies, in milliseconds.
        self.recent_latencies = deque(maxlen=12)

    def _budget_seconds(self, min_slack=0.25):
        """Reserve enough cycle time for a recent metadata response.

        The fixed 250 ms margin underestimates occasional 400-500 ms responses.
        A p95 of the last responses plus 50 ms keeps electrical acquisition ahead
        of a slow metadata read without exceeding a 600 ms reserve.
        """
        if not self.recent_latencies:
            return min_slack
        samples = sorted(self.recent_latencies)
        p95 = samples[max(0, int(len(samples) * 0.95) - 1)] / 1000
        return min(0.6, max(min_slack, p95 + 0.05))

    def is_due(self):
        return bool(self.snapshot_id) or time.monotonic() >= self.next_due

    def reserve_seconds(self):
        """Conservative time reserve only while metadata work is due."""
        return self._budget_seconds() if self.is_due() else 0.0

    def _reads(self):
        if self.include_bms and self.bms_state is not False:
            return IDENTITY_READS + BMS_READS
        return IDENTITY_READS

    def _finish(self, store, status="interrupted"):
        if self.snapshot_id:
            if self.include_bms:
                mask = self.masks.get("bms_system_mask")
                if mask is not None and (
                        mask.outcome != "success" or mask.raw is None or
                        not usable_mask_words(
                            mask.raw, self.definitions["bms_system_mask"].address)):
                    # A refused, silent or unusable tower mask is not retried
                    # unnecessarily within the same session/interval.
                    self.bms_state = False
            store.finish_auxiliary(self.snapshot_id, datetime.now(timezone.utc).isoformat(),
                                   status=status)
            self.snapshot_id = None
        self.index = 0
        self.masks = {}

    def reconnect(self, store):
        # A partial snapshot stays explicit evidence, never a successful refresh.
        self._finish(store)
        # A link reconnect justifies one new BMS probe.
        self.bms_state = None
        self.next_due = 0.0

    def close(self, store):
        self._finish(store)

    def step(self, device, transport, store, *, cycle_elapsed, min_slack=0.25):
        """At most one optional request, only after a completed electrical cycle."""
        now = time.monotonic()
        if not self.snapshot_id and now < self.next_due:
            return
        if device.poll_interval - cycle_elapsed <= self._budget_seconds(min_slack):
            return
        reads = self._reads()
        if self.snapshot_id is None:
            self.snapshot_id = str(uuid.uuid4())
            self.index = 0
            self.masks = {}
            store.begin_auxiliary(self.snapshot_id, device.id, "device_metadata",
                                  datetime.now(timezone.utc).isoformat(),
                                  self.catalogue.id, self.catalogue.version, AUX_DECODER)
        name = reads[self.index]
        definition = self.definitions[name]
        gate = MASK_FOR.get(name)
        outcome = None
        if gate:
            mask = self.masks.get(gate)
            mask_base = self.definitions[gate].address
            if mask is None or mask.outcome != "success" or mask.raw is None:
                outcome = "mask_unavailable"
            elif not usable_mask_words(mask.raw, mask_base):
                outcome = "capability_unknown"
            else:
                try:
                    outcome = None if all(
                        mask_supports(mask.raw, mask_base,
                                      definition.address + offset)
                        for offset in range(definition.count)
                    ) else "unsupported_by_mask"
                except (TypeError, ValueError):
                    outcome = "capability_unknown"
        if outcome:
            at = datetime.now(timezone.utc)
            store.add_auxiliary_block(self.snapshot_id, name, BlockResult(
                name, definition.address, definition.count, at, None, None,
                None, outcome, f"Not requested: {outcome}"))
        else:
            result = auxiliary_read(device, transport, definition, store, self.snapshot_id)
            if result.latency_ms is not None:
                self.recent_latencies.append(float(result.latency_ms))
            if name.endswith("_mask"):
                self.masks[name] = result
        self.index += 1
        if self.index == len(reads):
            if self.include_bms:
                mask = self.masks.get("bms_system_mask")
                if mask is not None:
                    self.bms_state = bool(
                        mask.outcome == "success" and mask.raw is not None and
                        usable_mask_words(
                            mask.raw, self.definitions["bms_system_mask"].address))
            self._finish(store, status="completed")
            self.next_due = time.monotonic() + self.interval
