"""Reproducible offline demonstration data.

This module writes synthetic inverter and CHINT fixture evidence. It is for
offline tests, screenshots and analysis only; it never contacts a device.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ari_sofar.decoder import DECODER_VERSION
from ari_sofar.measurements import BlockResult, DecodedMeasurement
from ari_sofar.storage import Store

from .catalogue import load_meter_catalogue
from .ingest import replay_file
from .registry import load_meter_registry
from .store import MeterStore

BASE = datetime(2026, 12, 13, 6, 0, 0, tzinfo=timezone.utc)

HOME_VALUES = {
    "ac_voltage_l1": 230.5, "ac_voltage_l2": 229.8, "ac_voltage_l3": 230.1,
    "pcc_current_l1": 5.90, "pcc_current_l2": 5.70, "pcc_current_l3": 5.80,
    "pcc_active_power_l1": 1350, "pcc_active_power_l2": 1345,
    "pcc_active_power_l3": 1355, "pcc_active_power_total": 4050,
    "pcc_reactive_power_total": -200, "pcc_reactive_power_l1": -70,
    "pcc_reactive_power_l2": -65, "pcc_reactive_power_l3": -75,
    "power_factor_total_reported": 0.998, "pcc_power_factor_l1": 0.998,
    "pcc_power_factor_l2": 0.997, "pcc_power_factor_l3": 0.998,
    "ac_frequency": 50.00, "energy_counter_candidate_0684": 100.0,
    "energy_counter_candidate_0686": 200.0,
}
LAB_VALUES = {
    "ac_voltage_l1": 229.8, "ac_voltage_l2": 229.5, "ac_voltage_l3": 230.0,
    "pcc_current_l1": 3.20, "pcc_current_l2": 8.70, "pcc_current_l3": 4.10,
    "pcc_active_power_l1": 1200, "pcc_active_power_l2": 100,
    "pcc_active_power_l3": 2500, "pcc_active_power_total": 3800,
    "pcc_reactive_power_total": 450, "pcc_reactive_power_l1": 100,
    "pcc_reactive_power_l2": 50, "pcc_reactive_power_l3": 300,
    "power_factor_total_reported": 0.992, "pcc_power_factor_l1": 0.996,
    "pcc_power_factor_l2": 0.031, "pcc_power_factor_l3": 0.993,
    "ac_frequency": 49.97, "energy_counter_candidate_0684": 300.0,
    "energy_counter_candidate_0686": 400.0,
}


def _unit(name: str) -> str:
    if "voltage" in name:
        return "V"
    if "current" in name:
        return "A"
    if "reactive" in name:
        return "var"
    if "power_factor" in name:
        return "1"
    if "frequency" in name:
        return "Hz"
    if "energy" in name:
        return "kWh"
    return "W"


def build_inverter_database(path, device_id: str, values: dict):
    store = Store(path)
    for index in range(8):
        at = BASE + timedelta(seconds=index * 5 + 0.02)
        cycle_id = f"{device_id}-{index}"
        store.begin_cycle(cycle_id, device_id, at.isoformat(), "sofar_hyd_g3",
                          "0.2.0", DECODER_VERSION)
        block = BlockResult("ac", 0x0480, 62, at, at, 1.0, tuple([0xFFFF] * 62),
                            "success")
        block_id = store.add_block(cycle_id, device_id, block, "sofar_hyd_g3",
                                   "0.2.0", DECODER_VERSION)
        measurements = tuple(
            DecodedMeasurement(name, 0x0480 + offset, (int(value * 10) & 0xFFFF,),
                               value, _unit(name), "synthetic-demo", "provisional")
            for offset, (name, value) in enumerate(values.items()))
        store.add_measurements(cycle_id, device_id, "sofar_hyd_g3", "0.2.0",
                               block_id, block, measurements)
        store.finish_cycle(cycle_id, at.isoformat())
    store.close()


def build_meter_database(path, root):
    root = Path(root)
    catalogue = load_meter_catalogue(root / "registers/chint_dtsu666_research.toml")
    registry = load_meter_registry(root / "fixtures/chint_dtsu666/meters.toml")
    store = MeterStore(path)
    results = {}
    for meter, filename in zip(registry.meters, (
            "capture_home_synthetic.jsonl", "capture_lab_synthetic.jsonl")):
        results[meter.meter_id] = replay_file(
            store, meter, catalogue, root / "fixtures/chint_dtsu666" / filename,
            mode="synthetic_fixture", source_label="synthetic_fixture")
    store.close()
    return catalogue, registry, results


def build_demo(root, inverter_database, meter_database, *, devices=("inverter_home",
                                                                   "inverter_lab")):
    root = Path(root)
    catalogue, registry, results = build_meter_database(meter_database, root)
    values = {"inverter_home": HOME_VALUES, "inverter_lab": LAB_VALUES}
    for device_id in devices:
        build_inverter_database(inverter_database, device_id, values[device_id])
    return {"catalogue": catalogue, "registry": registry, "ingest": results}
