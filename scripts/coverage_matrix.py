"""Export the reviewed/research register inventory without device I/O.

Run: python scripts/coverage_matrix.py > /tmp/ari-coverage.csv

The matrix deliberately separates documented, defined, scheduled, mask-gated,
observed, decoded and displayed states.  A catalogue entry alone is never
reported as live acquisition.
"""
import csv
import sys
from pathlib import Path

from ari_sofar.acquisition import BLOCKS, STATE_BLOCK
from ari_sofar.auxiliary import load_auxiliary
from ari_sofar.auxiliary_probe import BMS_READS, PACK_READS
from ari_sofar.catalogue import load_catalogue
from ari_sofar.diagnostics import (DIAGNOSTIC_CATALOGUE_VERSION, MASK_DEFINITIONS,
                                   PLANS, validate_plans)
from ari_sofar.metadata_discovery import IDENTITY_READS

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ("live", ROOT / "registers/sofar_hyd_g3.toml"),
    ("live_v05", ROOT / "registers/sofar_hyd_g3_v05.toml"),
    ("auxiliary", ROOT / "registers/sofar_g3_aux_122_candidate6.toml"),
    ("pcc_research", ROOT / "registers/sofar_g3_pcc_4b0_research.toml"),
    ("meter_research", ROOT / "registers/chint_dtsu666_research.toml"),
    ("bms_research", ROOT / "registers/sofar_bts_9000_research.toml"),
)


def mask_for(address):
    base = address & ~0x3f
    return f"0x{base:04X} mask, per-device bit(s)"


def inside(definition, start, count):
    return start <= definition.address and definition.address + definition.count <= start + count


def live_plan_for(definition, kind):
    for name, address, count in BLOCKS:
        if inside(definition, address, count):
            return f"essential live block {name} (0x{address:04X}/{count})"
    if definition.address == STATE_BLOCK[1] and definition.count == STATE_BLOCK[2]:
        return "optional live state 0x0404/1"
    if definition.id == "dc_bus_voltage" and definition.address == 0x06CC:
        return "optional live internal DC bus 0x06CC/1"
    return None


def diagnostic_plan_for(definition_id, reviewed):
    if definition_id not in reviewed:
        return None
    for plan in PLANS:
        for block in plan.blocks:
            if definition_id in block.definition_ids:
                return f"diagnostic plan {plan.name} (interval {plan.interval_s:g} s)"
    return None


def main():
    auxiliary_catalogue = load_auxiliary(ROOT / "registers/sofar_g3_aux_122_candidate6.toml")
    if auxiliary_catalogue.version != DIAGNOSTIC_CATALOGUE_VERSION:
        raise SystemExit("Diagnostic catalogue version mismatch")
    _, reviewed = validate_plans(auxiliary_catalogue)
    metadata_ids = set(IDENTITY_READS) | set(BMS_READS)
    pack_ids = set(PACK_READS)
    mask_ids = set(MASK_DEFINITIONS.values())
    writer = csv.DictWriter(sys.stdout, fieldnames=[
        "parameter", "physical_meaning", "address", "words", "data_type", "scale",
        "unit", "documentation_source", "model_applicability",
        "firmware_applicability", "capability_mask", "defined_in_catalogue",
        "in_acquisition_plan", "acquisition_plan_detail", "physically_observed",
        "decoded_by", "semantic_validation", "displayed", "manual_research_only",
        "catalogue"])
    writer.writeheader()
    for kind, path in SOURCES:
        catalogue = load_catalogue(path) if kind in ("live", "live_v05") else load_auxiliary(path)
        for definition in catalogue.definitions:
            if kind in ("live", "live_v05"):
                plan = live_plan_for(definition, kind)
                decoded_by = "live catalogue decoder"
                displayed = ("main live measurement workspace" if plan and "essential" in plan
                             else "Internal/Device details latest-success view" if plan
                             else "not displayed as live")
                manual = False
            elif kind in ("meter_research", "bms_research"):
                plan = None
                decoded_by = ("passive CHINT decoder; offline synthetic only" if kind == "meter_research"
                              else "research catalogue only")
                displayed = ("CHINT drawer evidence; no physical capture" if kind == "meter_research"
                             else "not displayed")
                manual = True
            else:
                plan = (f"metadata acquisition ({definition.id})"
                        if definition.id in metadata_ids else
                        f"manual research only ({definition.id})"
                        if definition.id in pack_ids else
                        "diagnostic capability mask read"
                        if definition.id in mask_ids else
                        diagnostic_plan_for(definition.id, reviewed))
                decoded_by = ("metadata auxiliary decoder" if definition.id in metadata_ids
                              else "diagnostic capability decoder" if definition.id in mask_ids
                              else "diagnostic block decoder" if definition.id in reviewed
                              else "research decoder")
                displayed = ("Device details / auxiliary evidence" if definition.id in metadata_ids
                             else "Device details diagnostic sections"
                             if definition.id in reviewed or definition.id in mask_ids
                             else "not displayed")
                manual = definition.id in pack_ids
            writer.writerow({
                "parameter": definition.id,
                "physical_meaning": getattr(definition, "description",
                                            getattr(definition, "category", "")),
                "address": f"0x{definition.address:04X}",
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
                "firmware_applicability": (
                    definition.applicability if kind not in ("live", "live_v05") else
                    ", ".join(catalogue.compatible_firmware)),
                "capability_mask": ("not applicable; meter address space"
                                    if kind == "meter_research" else
                                    mask_for(definition.address)),
                "defined_in_catalogue": "yes",
                "in_acquisition_plan": "yes" if plan else "no",
                "acquisition_plan_detail": plan or "documented candidate; no reviewed request",
                "physically_observed": (
                    "synthetic fixtures only; no physical meter capture"
                    if kind == "meter_research" else
                    "consult per-device private evidence; never inferred from catalogue"
                    if kind != "bms_research" else "not physically read"),
                "decoded_by": decoded_by,
                "semantic_validation": getattr(definition, "semantic_status",
                                               "documented, applicability unvalidated"),
                "displayed": displayed,
                "manual_research_only": "yes" if manual else "no",
                "catalogue": f"{catalogue.id}@{catalogue.version}",
            })


if __name__ == "__main__":
    main()
