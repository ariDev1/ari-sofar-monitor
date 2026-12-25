"""Synthetic/offline tests for signed mask-gated AC LOAD/EPS acquisition."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from ari_sofar.acquisition import acquire_cycle
from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import get_device, load_settings
from ari_sofar.ems.adapter import ProductionMeasurementAdapter
from ari_sofar.ems.analysis import build_frame
from ari_sofar.ems.normalize import normalize_channels
from ari_sofar.storage import Store
from ari_sofar.web.queries import EvidenceQueries

ROOT = Path(__file__).parents[1]
V06 = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")


def mask_words(base, addresses):
    value = 0
    for address in addresses:
        value |= 1 << (address - base)
    return tuple((value >> shift) & 0xFFFF for shift in (48, 32, 16, 0))


class LoadTransport:
    def __init__(self, *, load_mask=None, values=None, mask_fail=False):
        self.calls = []
        self.load_mask = load_mask if load_mask is not None else mask_words(
            0x0500, [0x0500, 0x0501, 0x0502, 0x0503, 0x0504, 0x050C])
        self.values = values or {}
        self.mask_fail = mask_fail

    def read_holding_registers(self, address, count):
        self.calls.append((address, count))
        if address == 0x0500:
            if self.mask_fail:
                raise TimeoutError("synthetic mask timeout")
            return list(self.load_mask)
        if address in self.values:
            return list(self.values[address])[:count]
        if address in (0x0584, 0x0604):
            return [0] * count
        if address == 0x0480:
            words = [0] * count
            words[:4] = [0xFFFF] * 4
            return words
        return [0] * count

    def disconnect(self):
        pass


def device():
    base = get_device(load_settings(ROOT / "config.example.toml"), "inverter_lab")
    return replace(base, state_policy="disabled", dc_bus_policy="disabled",
                   diagnostics_policy="disabled", catalogue="sofar_hyd_g3_v06")


def test_v06_catalogue_is_additive_and_defines_signed_load_registers():
    v05 = load_catalogue(ROOT / "registers/sofar_hyd_g3_v05.toml")
    assert V06.id == "sofar_hyd_g3_v06"
    assert V06.version == "0.6.0"
    assert len(V06.definitions) == len(v05.definitions) + 12
    assert V06.definitions[:len(v05.definitions)] == v05.definitions
    for name, address in (
            ("load_active_power_total", 0x0504),
            ("load_active_power_l1", 0x050C),
            ("load_active_power_l2", 0x0514),
            ("load_active_power_l3", 0x051C)):
        definition = V06.at(address)
        assert definition.id == name
        assert (definition.address, definition.count, definition.data_type,
                definition.scale, definition.unit, definition.sign_status) == (
                    address, 1, "I16", 10, "W", "unvalidated_preserved")
    for name, address, scale, unit in (
            ("pcu_selector", 0x6044, 1, "code"),
            ("pcu_selected_state_code", 0x6020, 1, "code"),
            ("pcu_selected_internal_temperature_c", 0x6021, 1, "°C"),
            ("pcu_selected_radiator1_temperature_c", 0x6022, 1, "°C"),
            ("pcu_selected_hv_voltage_v", 0x602C, 0.1, "V"),
            ("pcu_selected_lv_voltage_v", 0x602D, 0.1, "V"),
            ("pcu_selected_lv_current_a", 0x602E, 0.1, "A"),
            ("pcu_selected_lv_power_w", 0x602F, 10, "W")):
        definition = V06.at(address)
        assert definition.id == name
        assert (definition.count, definition.scale, definition.unit) == (
            1, scale, unit)


def test_load_mask_gates_requests_preserves_signed_values_and_raw_words(tmp_path):
    values = {0x0504: [0xFFF6], 0x050C: [7]}  # -10 raw -> -100 W; +7 -> +70 W
    transport = LoadTransport(values=values)
    store = Store(tmp_path / "load.sqlite")
    try:
        _, blocks, _ = acquire_cycle(device(), transport, V06, store)
        assert transport.calls[:3] == [(0x0480, 62), (0x0584, 6), (0x0604, 6)]
        assert transport.calls[3:] == [(0x0500, 4), (0x0504, 1), (0x050C, 1)]
        raw = {r[0]: r for r in store.db.execute(
            """SELECT name,raw_address,raw_words_json,value,unit,
                      catalogue_version,decoder_version
               FROM measurements WHERE device_id=?""", (device().id,))}
        assert raw["load_active_power_total"][2] == "[65526]"
        assert raw["load_active_power_total"][3] == -100.0
        assert raw["load_active_power_total"][4] == "W"
        assert raw["load_active_power_l1"][3] == 70.0
        assert "load_active_power_l2" not in raw
        assert "load_active_power_l3" not in raw
        assert [b.name for b in blocks][:5] == [
            "ac", "pv", "battery", "load_mask", "load_total"]
        # Mask raw words remain stored.
        mask_raw = store.db.execute(
            "SELECT raw_words_json FROM blocks WHERE name='load_mask'"
        ).fetchone()[0]
        assert len(json.loads(mask_raw)) == 4
    finally:
        store.close()


def test_unavailable_or_invalid_mask_requests_no_load_registers(tmp_path):
    for transport in (LoadTransport(mask_fail=True),
                      LoadTransport(load_mask=(0, 0, 0, 0))):
        store = Store(tmp_path / f"mask-{transport.mask_fail}.sqlite")
        try:
            acquire_cycle(device(), transport, V06, store)
            assert not any(address in (0x0504, 0x050C, 0x0514, 0x051C)
                           for address, _ in transport.calls)
            assert store.db.execute(
                "SELECT count(*) FROM measurements WHERE name LIKE 'load_active_power_%'"
            ).fetchone()[0] == 0
        finally:
            store.close()


def test_unsupported_load_values_are_unavailable_in_live_adapter_and_history(tmp_path):
    transport = LoadTransport(values={0x0504: [7], 0x050C: [0xFFF6]})
    store = Store(tmp_path / "live.sqlite")
    dev = device()
    try:
        acquire_cycle(dev, transport, V06, store)
    finally:
        store.close()
    adapter = ProductionMeasurementAdapter(EvidenceQueries(tmp_path / "live.sqlite"))
    frame = adapter.frame_for_device(dev, now=datetime.now(timezone.utc).isoformat())
    assert frame.usable_value("load_active_power_total_w") == 70.0
    assert frame.usable_value("load_l1_active_power_w") == -100.0
    assert frame.measurements["load_l2_active_power_w"].quality == "unsupported"
    assert frame.measurements["load_l2_active_power_w"].value is None
    assert frame.measurements["load_l3_active_power_w"].quality == "unsupported"
    assert frame.measurements["load_l3_active_power_w"].value is None
    # Historical series retains supported measurements and their capability status.
    now = datetime.now(timezone.utc)
    queries = EvidenceQueries(tmp_path / "live.sqlite")
    samples = queries.series(dev.id, "load_active_power_total",
                             (now - timedelta(minutes=1)).isoformat(),
                             (now + timedelta(minutes=1)).isoformat(), 10)["samples"]
    assert len(samples) == 1
    assert samples[0]["value"] == 70.0
    assert samples[0]["capability_status"] == "supported"


def test_load_capability_and_derived_load_phase_sum_preserve_reported_total(tmp_path):
    from ari_sofar.capability import load_capability
    # Capability object: valid self-bits, only total/L1 declared supported.
    supported = mask_words(0x0500, [0x0500, 0x0501, 0x0502, 0x0503,
                                    0x0504, 0x050C])
    capability = load_capability(
        {"start_address": 0x0500, "raw_words": list(supported),
         "block_id": 12, "response_received_at": "2026-01-01T00:00:00+00:00",
         "catalogue_id": "sofar_hyd_g3_v06", "catalogue_version": "0.6.0"},
        V06.definitions)
    assert capability["available"] is True
    assert capability["mask_address"] == 0x0500
    by_id = {item["measurement_id"]: item for item in capability["registers"]}
    assert by_id["load_active_power_total"]["supported"] is True
    assert by_id["load_active_power_l1"]["supported"] is True
    assert by_id["load_active_power_l2"]["supported"] is False
    assert by_id["load_active_power_l3"]["supported"] is False
    assert load_capability(None, V06.definitions)["available"] is False

    all_supported = mask_words(0x0500, [0x0500, 0x0501, 0x0502, 0x0503,
                                        0x0504, 0x050C, 0x0514, 0x051C])
    transport = LoadTransport(
        load_mask=all_supported,
        values={0x0504: [7], 0x050C: [3], 0x0514: [0], 0x051C: [0xFFFC]})
    store = Store(tmp_path / "load-derived.sqlite")
    dev = device()
    try:
        acquire_cycle(dev, transport, V06, store)
    finally:
        store.close()
    latest = EvidenceQueries(tmp_path / "load-derived.sqlite").latest(dev.id)
    measurements = {item["name"]: item for item in latest["measurements"]}
    assert measurements["load_active_power_total"]["value"] == 70.0
    assert measurements["load_active_power_l1"]["value"] == 30.0
    assert measurements["load_active_power_l2"]["value"] == 0.0
    assert measurements["load_active_power_l3"]["value"] == -40.0
    # Total remains independently reported; phase sum/difference is separate.
    assert latest["derived"]["load_active_phase_sum"]["value"] == -10.0
    assert latest["derived"]["load_active_difference"]["value"] == -80.0
    assert measurements["load_active_power_total"]["value"] == 70.0


def test_normalizer_preserves_load_sign_and_units():
    channels = {
        "load_active_power_total": {"value": -100.0, "unit": "W",
                                    "quality": "valid"},
        "load_active_power_l1": {"value": 70.0, "unit": "W",
                                 "quality": "valid"},
        "load_active_power_l2": {"value": None, "unit": "W",
                                 "quality": "unsupported",
                                 "capability_status": "unsupported"},
    }
    normalized = normalize_channels(
        channels, reference_time="2026-01-01T00:00:00+00:00",
        source="synthetic")
    assert normalized["load_active_power_total_w"].value == -100.0
    assert normalized["load_l1_active_power_w"].value == 70.0
    assert normalized["load_l2_active_power_w"].quality == "unsupported"
    assert normalized["load_l2_active_power_w"].value is None
