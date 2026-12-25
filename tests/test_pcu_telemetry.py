"""Focused synthetic PCU telemetry tests (offline/loopback only)."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner,
)


PCU_WORDS = {
    0x6044: 1, 0x6020: 2, 0x6021: 21, 0x6022: 21,
    0x602C: 3990, 0x602D: 533, 0x602E: 1, 0x602F: 10,
}


def test_pcu_group_brackets_selector_and_supports_30s_module_energy(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport(words=PCU_WORDS)
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        pcu_calls = [(address, quantity) for address, quantity in transport.calls
                     if address in (0x6044, 0x6020, 0x602C)]
        # Selector brackets the selected-module measurement group.
        assert pcu_calls == [(0x6044, 1), (0x6020, 3), (0x602C, 4), (0x6044, 1)]
        assert snapshot["blocks"]["pcu_selector"]["raw_words"] == [1]
        assert snapshot["blocks"]["pcu_state_temperature"]["raw_words"] == [2, 21, 21]
        assert snapshot["blocks"]["pcu_electrical"]["raw_words"] == [3990, 533, 1, 10]
        check = snapshot["blocks"]["pcu_selector"]["selector_check"]
        assert check["before_raw"] == [1] and check["after_raw"] == [1]
        assert check["consistent"] is True
        assert snapshot["blocks"]["pcu_electrical"]["selector_check"] == check
        # No PCU re-read before pcu_interval_s.
        calls_before = len(transport.calls)
        clock.advance(1.0)
        owner.run_cycle()
        assert not any(address in (0x6044, 0x6020, 0x602C)
                       for address, _qty in transport.calls[calls_before:])
        # 30 s cadence: one integration step over 30 s at 100 W = 0.8333 Wh.
        clock.advance(29.0)
        owner.run_cycle()
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(
                100.0 * 30.0 / 3600.0)
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_discharge_wh"]["value_wh"] == 0.0
        assert "integrated_pcu_2_lv_charge_wh" not in owner.runtime.energy.counters
        # Gap > 65 s is not bridged; the held PCU sample expires and no energy
        # is fabricated over the missing interval.
        before_gap = owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"]
        clock.advance(100.0)
        owner.run_cycle()
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(before_gap)
    finally:
        owner.close()


def test_pcu_integrated_energy_is_separated_by_module_identity(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport(words=PCU_WORDS)
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        owner.run_cycle()
        clock.advance(30.0)
        owner.run_cycle()
        module1 = owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"]
        assert module1 == pytest.approx(100.0 * 30.0 / 3600.0)
        # Externally observed selector change to module 2 (synthetic only; no
        # write path exists) keeps module 1 and module 2 accumulators separate.
        transport.words.update({0x6044: 2, 0x602C: 3990, 0x602D: 533,
                                0x602E: 1, 0x602F: 20})
        clock.advance(30.0)
        snapshot = owner.run_cycle()
        assert snapshot["blocks"]["pcu_selector"]["raw_words"] == [2]
        assert snapshot["blocks"]["pcu_selector"]["selector_check"]["consistent"] is True
        assert "integrated_pcu_2_lv_charge_wh" in owner.runtime.energy.counters
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(module1)
        clock.advance(30.0)
        owner.run_cycle()
        assert owner.runtime.energy.counters[
            "integrated_pcu_1_lv_charge_wh"]["value_wh"] == pytest.approx(module1)
        assert owner.runtime.energy.counters[
            "integrated_pcu_2_lv_charge_wh"]["value_wh"] == pytest.approx(
                200.0 * 30.0 / 3600.0)
        history = owner.history(
            start=clock.base.isoformat(),
            end=(clock.base + timedelta(seconds=700)).isoformat(),
            channels=["integrated_pcu_1_lv_charge_wh",
                      "integrated_pcu_2_lv_charge_wh"], limit=20)
        assert history["samples"]
        assert any(s["name"] == "integrated_pcu_1_lv_charge_wh"
                   for s in history["samples"])
    finally:
        owner.close()


def test_pcu_snapshot_projection_preserves_selected_module_scope(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport(words=PCU_WORDS)
    owner, _ = _owner(tmp_path, transport, clock)
    try:
        snapshot = owner.run_cycle()
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082, token_file=str(tmp_path / "api.token"),
            use_tls=False, enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        latest = snapshot_to_latest(snapshot, device, catalogue)
        by_name = {item["name"]: item for item in latest["measurements"]}
        assert by_name["pcu_selector"]["value"] == 1
        assert by_name["pcu_selected_state_code"]["value"] == 2
        assert by_name["pcu_selected_internal_temperature_c"]["value"] == 21
        assert by_name["pcu_selected_radiator1_temperature_c"]["value"] == 21
        assert by_name["pcu_selected_hv_voltage_v"]["value"] == pytest.approx(399.0)
        assert by_name["pcu_selected_lv_voltage_v"]["value"] == pytest.approx(53.3)
        assert by_name["pcu_selected_lv_current_a"]["value"] == pytest.approx(0.1)
        assert by_name["pcu_selected_lv_power_w"]["value"] == pytest.approx(100.0)
        for name in ("pcu_selector", "pcu_selected_state_code",
                     "pcu_selected_internal_temperature_c",
                     "pcu_selected_hv_voltage_v", "pcu_selected_lv_power_w"):
            assert by_name[name]["fresh"] is True
            assert by_name[name]["source"] == "omarchy_snapshot"
    finally:
        owner.close()
