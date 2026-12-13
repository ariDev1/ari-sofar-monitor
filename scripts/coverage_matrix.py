"""Export the complete reviewed and research register inventory (no device I/O).

Run: python scripts/coverage_matrix.py > /tmp/ari-coverage.csv
The output is derived from public catalogues, never a site-specific evidence dump.
"""
import csv
import sys
from pathlib import Path

from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.catalogue import load_catalogue

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ("live", ROOT / "registers/sofar_hyd_g3.toml"),
    ("live_v05", ROOT / "registers/sofar_hyd_g3_v05.toml"),
    ("auxiliary", ROOT / "registers/sofar_g3_aux_122_candidate5.toml"),
    ("pcc_research", ROOT / "registers/sofar_g3_pcc_4b0_research.toml"),
    ("meter_research", ROOT / "registers/chint_dtsu666_research.toml"),
    ("bms_research", ROOT / "registers/sofar_bts_9000_research.toml"),
)


def mask_for(address):
    base = address & ~0x3f
    return f"0x{base:04X} mask, per-device bit(s)"


REVIEWED_METADATA = {
    "general_capability_mask", "modbus_protocol_version",
    "system_info_capability_mask", "inverter_serial_14", "hardware_version",
    "communication_chip_firmware", "dsp_master_firmware", "dsp_slave_firmware",
    "internal_measurement_mask", "inverter_rated_power",
    "bms_system_mask", "bms_manufacturer", "bms_version", "bms_cell_type",
    "bms_pack_layout", "bms_alarms", "battery_block_mask",
    "battery_cycle_count", "battery_totals_mask", "battery_power_total_raw",
    "battery_capacity_total", "battery_soh_total", "battery_string_count",
    "bms_pack_mask", "bms_served_pack", "bms_pack_remaining_ah",
    "bms_pack_full_ah", "bms_pack_cycles", "ct_ratio",
    "pcc_measurement_source_mode",
}


def rows():
    for kind, path in SOURCES:
        catalogue = load_catalogue(path) if kind in ("live", "live_v05") else load_auxiliary(path)
        for definition in catalogue.definitions:
            address = definition.address
            yield {
                "parameter": definition.id,
                "physical_meaning": getattr(definition, "description",
                                            getattr(definition, "category", getattr(definition, "location", ""))),
                "address": f"0x{address:04X}",
                "words": definition.count,
                "data_type": definition.data_type,
                "scale": definition.scale,
                "unit": definition.unit,
                "documentation_source": getattr(definition, "documentation_source",
                                                getattr(definition, "source", "")),
                "model_applicability": (
                    "CHINT DTSU666/DTSU666-CT meter-side manual; not an inverter model"
                    if kind == "meter_research" else
                    "G3 catalogue, device-specific applicability unverified"
                    if kind not in ("live", "live_v05") else
                    ", ".join(catalogue.compatible_models)),
                "firmware_applicability": (definition.applicability if kind not in ("live", "live_v05") else
                                          ", ".join(catalogue.compatible_firmware)),
                "capability_mask": (
                    "not applicable; meter address space"
                    if kind == "meter_research" else
                    mask_for(address) if address >= 0x40 else "unknown"),
                "implementation_status": (
                    "already implemented · live acquisition" if kind == "live"
                    else "passive decoder/store/API implemented · offline synthetic only"
                    if kind == "meter_research"
                    else "reviewed optional metadata acquisition" if
                    definition.id in REVIEWED_METADATA else
                    "documented candidate"),
                "physical_read_verification": (
                    "not physically captured; isolated receive-only path prepared"
                    if kind == "meter_research" else
                    "consult per-device private evidence; not assumed"
                    if kind != "bms_research" else "not read"),
                "semantic_validation": getattr(definition, "semantic_status",
                                               "documented, applicability unvalidated"),
                "catalogue": f"{catalogue.id}@{catalogue.version}",
            }


if __name__ == "__main__":
    writer = csv.DictWriter(sys.stdout, fieldnames=list(next(rows())))
    writer.writeheader()
    writer.writerows(rows())
