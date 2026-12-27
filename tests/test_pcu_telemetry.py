"""Focused synthetic PCU telemetry tests (offline/loopback only)."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from ari_sofar.catalogue import load_catalogue
from ari_sofar.devices import Device
from ari_sofar.web.snapshot_views import snapshot_to_latest

from test_shared_acquisition import (
    FakeClock, FakeReadTransport, ROOT, _owner, _seed_known_pcu_identities,
)
from test_workspace_browser import workspace_service  # noqa: F401 - pytest fixture


PCU_WORDS = {
    0x6044: 1, 0x6020: 2, 0x6021: 21, 0x6022: 21,
    0x602C: 3990, 0x602D: 533, 0x602E: 1, 0x602F: 10,
}


def test_pcu_group_brackets_selector_and_supports_30s_module_energy(tmp_path):
    clock = FakeClock()
    transport = FakeReadTransport(words=PCU_WORDS)
    owner, _ = _owner(tmp_path, transport, clock)
    _seed_known_pcu_identities(owner)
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
    _seed_known_pcu_identities(owner)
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
    _seed_known_pcu_identities(owner)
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
            assert by_name[name]["measurement_age_s"] is not None
    finally:
        owner.close()


# -- offline one-shot PCU investigation transaction & dual-module Viewer ----
from datetime import datetime, timezone
import json

from ari_sofar.gateway.config import load_gateway_config
from ari_sofar.local_acquisition.config import load_local_acquisition_config
from ari_sofar.local_acquisition.owner import LocalAcquisitionOwner
from ari_sofar.local_acquisition.plan import ALL_SPECS
from ari_sofar.local_acquisition.pcu_investigation import (
    PcuInvestigationError, PcuInvestigationInterrupted,
    PcuInvestigationTransaction,
)
from test_shared_acquisition import BASE_WORDS, _write_local_config


def _ascii_words(text: str) -> list[int]:
    data = text.encode("ascii").ljust(20, b"\x00")[:20]
    return [(data[index] << 8) | data[index + 1]
            for index in range(0, 20, 2)]


def _pcu_module(module_id, serial, state, electrical):
    return {
        "identity": [module_id] + _ascii_words(serial),
        "state_temperature": list(state),
        "electrical": list(electrical),
    }


PCU_MODULES = {
    1: _pcu_module(1, "ARI-PCU-0001", [2, 21, 21], [3990, 533, 1, 10]),
    2: _pcu_module(2, "ARI-PCU-0002", [3, 24, 25], [3995, 530, 0xFFFE, 20]),
}


class PcuFakeTransport:
    """Synthetic offline device with selector mirror and per-module data."""

    def __init__(self, *, population=2, selector=1, modules=None,
                 stale_target_identity=False, target_identity_stale_buffer=False,
                 fail_restore_write=False, stuck_selector_on_restore=False,
                 call_delay=0.0, advance_clock=None):
        self.words = dict(BASE_WORDS)
        self.population = population
        self.selector = selector
        self.modules = {key: {block: list(words)
                              for block, words in value.items()}
                        for key, value in (modules or PCU_MODULES).items()}
        self.stale_target_identity = stale_target_identity
        self.target_identity_stale_buffer = target_identity_stale_buffer
        self.fail_restore_write = fail_restore_write
        self.stuck_selector_on_restore = stuck_selector_on_restore
        self.call_delay = call_delay
        self.advance_clock = advance_clock
        self.calls = []
        self.writes = []
        self.after_target_selected = False
        self.failed_restore_once = False
        self.disconnected = False

    def _module_id_for_read(self):
        if self.target_identity_stale_buffer and self.selector == 2:
            return 1
        return self.selector

    def read_holding_registers(self, address, quantity):
        self.calls.append((address, quantity))
        if self.advance_clock:
            self.advance_clock(self.call_delay or 0.03)
        if address == 0x6044:
            return [self.selector]
        if address == 0x6004:
            return [self.population]
        if address == 0x6010 and quantity == 11:
            if self.stale_target_identity and self.selector == 2:
                return {
                    "outcome": "success",
                    "raw_words": list(self.modules[1]["identity"]),
                    "request_started_at": "2020-01-01T00:00:00+00:00",
                    "response_received_at": "2020-01-01T00:00:01+00:00",
                    "latency_ms": 10.0,
                }
            module = self.modules[self._module_id_for_read()]
            return list(module["identity"])
        if address == 0x6020 and quantity == 3:
            return list(self.modules[self._module_id_for_read()]["state_temperature"])
        if address == 0x602C and quantity == 4:
            return list(self.modules[self._module_id_for_read()]["electrical"])
        return [self.words.get(address + offset, 0)
                for offset in range(quantity)]

    def write_multiple_registers(self, address, words):
        self.writes.append((address, list(words)))
        if address != 0x6044 or list(words) not in ([1], [2]):
            raise AssertionError("unexpected synthetic write")
        value = int(words[0])
        if value == 1 and self.fail_restore_write and not self.failed_restore_once:
            self.failed_restore_once = True
            exc = TimeoutError("synthetic restoration write timeout")
            exc.serial_write_attempted = True
            raise exc
        if value == 2:
            self.after_target_selected = True
        if not (value == 1 and self.stuck_selector_on_restore and
                self.after_target_selected):
            self.selector = value
        return {
            "request_status": "success",
            "outcome": "write_acknowledged",
            "write_acknowledged": True,
            "readback_raw_words": [self.selector],
            "raw_request_hex": f"01 10 60 44 00 01 02 00 {value:02X}",
            "raw_response_hex": "01 10 60 44 00 01",
        }

    def disconnect(self):
        self.disconnected = True


def test_pcu_investigation_offline_sequence_preserves_raw_evidence_and_restores():
    transport = PcuFakeTransport()
    tx = PcuInvestigationTransaction(transport=transport, offline=True)
    result = tx.run()
    assert result["contract"] == "ari_sofar_pcu_investigation_v1"
    assert result["outcome"] == "success" and result["ok"] is True
    assert result["offline"] is True and result["live_selector_write_authorized"] is False
    assert result["original_selector"] == 1
    assert result["target_selector"] == 2
    assert result["population"] == 2
    assert result["sequential"] is True and result["simultaneous"] is False
    assert result["capture_mode"] == "sequential_one_shot"
    assert result["restoration_required"] is False
    assert result["restoration_verified"] is True
    assert result["selector_write_count"] == 2
    assert [call for call in transport.calls if call[0] in
            (0x6044, 0x6004, 0x6010, 0x6020, 0x602C)] == [
        (0x6044, 1), (0x6004, 1), (0x6010, 11), (0x6020, 3),
        (0x602C, 4), (0x6044, 1), (0x6010, 11), (0x6020, 3),
        (0x602C, 4), (0x6044, 1), (0x6010, 11)]
    assert transport.writes == [(0x6044, [2]), (0x6044, [1])]
    assert transport.selector == 1
    # Raw words and request/response timestamps survive for every step.
    assert len(result["steps"]) == 13
    for step in result["steps"]:
        assert step["request_started_at"] and step["response_received_at"]
        if step["operation"] == "fc03_read":
            assert step["raw_words"] is not None
        else:
            assert step["function_code"] == 16 and step["words"]
            assert step["write_acknowledged"] is True
    module1 = result["modules"]["1"]
    module2 = result["modules"]["2"]
    assert module1["identity"]["serial_ascii"] == "ARI-PCU-0001"
    assert module1["identity"]["raw_words"] == PCU_MODULES[1]["identity"]
    assert module1["state_temperature"]["raw_words"] == [2, 21, 21]
    assert module1["electrical"]["raw_words"] == [3990, 533, 1, 10]
    assert module2["identity"]["serial_ascii"] == "ARI-PCU-0002"
    assert module2["identity"]["raw_words"] == PCU_MODULES[2]["identity"]
    assert module2["state_temperature"]["raw_words"] == [3, 24, 25]
    assert module2["electrical"]["raw_words"] == [3995, 530, 0xFFFE, 20]
    assert module2["electrical"]["lv_current_a"] == pytest.approx(-0.2)
    assert module2["electrical"]["lv_power_w"] == pytest.approx(200.0)
    assert result["verification"]["target_selector_verified"] is True
    assert result["verification"]["target_identity_independent"] is True
    assert result["verification"]["target_identity_distinct_from_original"] is True
    assert result["verification"]["original_selector_after_restore"] is True
    assert result["verification"]["original_identity_after_restore_matches"] is True


def test_pcu_investigation_refuses_live_and_requires_population_before_write():
    with pytest.raises(PcuInvestigationError, match="not authorized"):
        PcuInvestigationTransaction(transport=PcuFakeTransport(), offline=False)
    transport = PcuFakeTransport(population=1)
    result = PcuInvestigationTransaction(
        transport=transport, offline=True).run()
    assert result["outcome"] == "population_insufficient"
    assert result["ok"] is False
    assert transport.writes == []
    assert result["restoration_required"] is False
    assert result["restoration_verified"] is False
    assert result["selector_write_count"] == 0


def test_pcu_investigation_stale_and_identity_mismatch_restore_once():
    stale_transport = PcuFakeTransport(stale_target_identity=True)
    stale = PcuInvestigationTransaction(
        transport=stale_transport, offline=True).run()
    assert stale["outcome"] == "stale_response"
    assert stale["ok"] is False
    assert stale_transport.writes == [(0x6044, [2]), (0x6044, [1])]
    assert stale_transport.selector == 1
    assert stale["restoration_verified"] is True
    assert stale["restoration_required"] is False
    assert stale["selector_write_count"] == 2
    assert "2" not in stale["modules"] or \
        "electrical" not in stale["modules"].get("2", {})

    stale_buffer_transport = PcuFakeTransport(target_identity_stale_buffer=True)
    mismatch = PcuInvestigationTransaction(
        transport=stale_buffer_transport, offline=True).run()
    assert mismatch["outcome"] == "identity_mismatch"
    assert mismatch["ok"] is False
    assert any(err["category"] == "identity_mismatch"
               for err in mismatch["errors"])
    assert stale_buffer_transport.writes == [(0x6044, [2]), (0x6044, [1])]
    assert mismatch["restoration_verified"] is True


def test_pcu_investigation_interrupted_and_restoration_failure_are_explicit():
    transport = PcuFakeTransport()

    def interrupt_after_target(action, _step):
        if action["name"] == "select_pcu2":
            raise PcuInvestigationInterrupted("synthetic interruption after write")

    interrupted = PcuInvestigationTransaction(
        transport=transport, offline=True,
        after_step=interrupt_after_target).run()
    assert interrupted["outcome"] == "interrupted"
    assert interrupted["ok"] is False
    assert interrupted["interrupted"] is True
    assert transport.writes == [(0x6044, [2]), (0x6044, [1])]
    assert interrupted["restoration_verified"] is True
    assert transport.selector == 1

    failure_transport = PcuFakeTransport(
        fail_restore_write=True, stuck_selector_on_restore=True)
    failure = PcuInvestigationTransaction(
        transport=failure_transport, offline=True).run()
    assert failure["outcome"] == "restoration_failure"
    assert failure["ok"] is False
    assert failure["restoration_required"] is True
    assert failure["restoration_verified"] is False
    assert failure["selector_write_count"] == 2
    assert failure_transport.writes == [(0x6044, [2]), (0x6044, [1])]
    assert failure_transport.selector == 2
    # No automatic repeated selector writes or retries.
    assert failure["selector_write_count"] == 2


def test_pcu_investigation_owner_priority_snapshot_projection_and_module_energy(tmp_path):
    transport = PcuFakeTransport()
    config = load_local_acquisition_config(
        _write_local_config(tmp_path, pcu_interval_s=30.0))
    clock = FakeClock()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic,
        wall_clock=clock.wall)
    transport.advance_clock = lambda seconds: clock.advance(seconds)
    try:
        tx = PcuInvestigationTransaction(transport=transport, offline=True)
        owner.queue_pcu_investigation(tx)
        cycles = 0
        while owner._pcu_investigation is not None and cycles < 64:
            before = len(transport.calls)
            snapshot = owner.run_cycle()
            cycles += 1
            new_calls = transport.calls[before:]
            # Essential acquisition runs first in every cycle and timing stays bounded.
            assert new_calls[:8] == [
                (0x0480, 62), (0x0584, 6), (0x0604, 6), (0x0500, 4),
                (0x0504, 1), (0x050C, 1), (0x0514, 1), (0x051C, 1)]
            assert snapshot["overrun"] is False
            assert snapshot["scheduling"]["last_cycle_duration_s"] <= \
                config.cycle_budget_s + 1e-6
            # At most one investigation transaction step per cycle.
            pcu_steps = [call for call in new_calls if call[0] in
                         (0x6004, 0x6010, 0x6020, 0x602C)]
            selector_reads = [call for call in new_calls if call[0] == 0x6044]
            if owner._pcu_investigation is not None:
                assert len(pcu_steps) + len(selector_reads) <= 1
        result = owner.snapshot()["pcu_investigation"]
        assert result["outcome"] == "success" and result["ok"] is True
        assert result["restoration_verified"] is True
        assert transport.writes == [(0x6044, [2]), (0x6044, [1])]
        assert len(owner.snapshot()["blocks"]) == len(ALL_SPECS)
        # Owner result projects to separate module-scoped Viewer measurements.
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082,
            token_file=str(tmp_path / "api.token"), use_tls=False,
            enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        latest = snapshot_to_latest(owner.snapshot(), device, catalogue)
        by_name = {item["name"]: item for item in latest["measurements"]}
        assert by_name["pcu_module_1_serial"]["value"] == "ARI-PCU-0001"
        assert by_name["pcu_module_2_serial"]["value"] == "ARI-PCU-0002"
        assert by_name["pcu_module_1_state_code"]["value"] == 2
        assert by_name["pcu_module_2_state_code"]["value"] == 3
        assert by_name["pcu_module_2_internal_temperature_c"]["value"] == 24
        assert by_name["pcu_module_2_lv_power_w"]["value"] == pytest.approx(200.0)
        assert by_name["pcu_module_2_lv_current_a"]["value"] == pytest.approx(-0.2)
        for name in ("pcu_module_1_state_code", "pcu_module_2_lv_power_w"):
            assert by_name[name]["capture_mode"] == "sequential_one_shot"
            assert by_name[name]["source"] == "omarchy_pcu_investigation"
            assert by_name[name]["fresh"] is False
            assert by_name[name]["freshness"] == "last_verified"
            assert by_name[name]["measurement_age_s"] is not None
        assert latest["pcu_investigation"]["sequential"] is True
        assert latest["pcu_investigation"]["simultaneous"] is False
        assert latest["pcu_investigation"]["freshness"] == "last_verified"
        assert latest["pcu_investigation"]["restoration_verified"] is True
        # One-shot sequential captures do not create simultaneous energy integration.
        assert not any(name.startswith("integrated_pcu_2_")
                       for name in owner.runtime.energy.counters)
    finally:
        owner.close()


def test_pcu_gateway_example_has_only_minimal_read_only_investigation_additions():
    config = load_gateway_config(ROOT / "config.gateway.example.toml")
    channel = config.channels["inverter_1"]
    assert channel.allows_register_read(1, 0x6004, 1)
    assert channel.allows_register_read(1, 0x6010, 11)
    assert channel.allows_register_read(1, 0x6010, 11)
    assert not channel.allows_register_read(1, 0x6010, 12)
    assert not channel.allows_register_read(1, 0x6024, 8)
    assert not channel.allows_register_read(1, 0x6000, 4)
    assert config.command is None


def test_pcu_dual_module_viewer_separates_live_last_verified_and_history_browser(
        workspace_service):
    playwright = pytest.importorskip("playwright.sync_api")
    from test_workspace_browser import open_viewer

    live_state = {"fresh": True}

    def add_dual_pcu(route):
        response = route.fetch()
        body = response.json()
        if not isinstance(body, dict) or "measurements" not in body:
            route.fulfill(status=response.status, headers=response.headers,
                          body=response.body())
            return
        now = datetime.now(timezone.utc).isoformat()
        base = {
            "cycle_id": body.get("cycle", {}).get("cycle_id", "synthetic-cycle"),
            "device_id": body.get("device_id", "inverter_home"),
            "communication_outcome": "success",
            "decode_outcome": "success",
            "storage_outcome": "not_persisted",
            "semantic_status": "documented_unverified",
            "validation_status": "documented_unverified",
            "catalogue_id": "sofar_hyd_g3_v06",
            "catalogue_version": "0.6.0",
            "decoder_version": "1",
            "source": "omarchy_pcu_investigation",
            "capture_mode": "sequential_one_shot",
            "fresh": False,
            "freshness": "last_verified",
            "measurement_age_s": 840.0,
            "snapshot_sequence": body.get("snapshot", {}).get("sequence", 1),
        }
        # Historical one-shot PCU 1 values deliberately differ from live PCU 1.
        values = {
            1: {"serial": "ARI-PCU-0001", "state_code": 3, "state_label": "Active",
                "internal_temperature_c": 21.0, "radiator1_temperature_c": 21.0,
                "hv_voltage_v": 399.0, "lv_voltage_v": 53.3,
                "lv_current_a": 0.2, "lv_power_w": 100.0,
                "captured_at": "2026-12-26T10:00:00+00:00", "order": [1, 2, 3]},
            2: {"serial": "ARI-PCU-0002", "state_code": 3, "state_label": "Active",
                "internal_temperature_c": 24.0, "radiator1_temperature_c": 25.0,
                "hv_voltage_v": 399.5, "lv_voltage_v": 53.0,
                "lv_current_a": -0.2, "lv_power_w": 200.0,
                "captured_at": "2026-12-26T10:00:02+00:00", "order": [4, 5, 6]},
        }
        next_id = 8000000
        for module_id, item in values.items():
            for suffix, key, unit in (
                    ("id", "id", "code"), ("serial", "serial", "text"),
                    ("state_code", "state_code", "code"),
                    ("state_label", "state_label", "text"),
                    ("internal_temperature_c", "internal_temperature_c", "°C"),
                    ("radiator1_temperature_c", "radiator1_temperature_c", "°C"),
                    ("hv_voltage_v", "hv_voltage_v", "V"),
                    ("lv_voltage_v", "lv_voltage_v", "V"),
                    ("lv_current_a", "lv_current_a", "A"),
                    ("lv_power_w", "lv_power_w", "W")):
                next_id += 1
                value = module_id if key == "id" else item[key]
                body["measurements"].append({
                    **base, "measurement_id": next_id,
                    "name": f"pcu_module_{module_id}_{suffix}",
                    "value": value, "unit": unit,
                    "raw_address": 0x6010, "raw_words": [module_id],
                    "request_started_at": item["captured_at"],
                    "response_received_at": item["captured_at"],
                    "communication_latency_ms": 40.0,
                    "captured_at": item["captured_at"],
                    "capture_order": item["order"],
                    "module_selector": module_id,
                })
        live_values = (
            ("pcu_selector", 1, "code", 0x6044, [1]),
            ("pcu_selected_state_code", 2, "code", 0x6020, [2, 22, 20]),
            ("pcu_selected_internal_temperature_c", 22.0, "°C", 0x6020, [2, 22, 20]),
            ("pcu_selected_radiator1_temperature_c", 20.0, "°C", 0x6020, [2, 22, 20]),
            ("pcu_selected_hv_voltage_v", 401.5, "V", 0x602C, [4015, 534, 3, 1]),
            ("pcu_selected_lv_voltage_v", 53.4, "V", 0x602C, [4015, 534, 3, 1]),
            ("pcu_selected_lv_current_a", 0.3, "A", 0x602C, [4015, 534, 3, 1]),
            ("pcu_selected_lv_power_w", 30.0, "W", 0x602C, [4015, 534, 3, 1]),
        )
        for name, value, unit, address, raw in live_values:
            next_id += 1
            body["measurements"].append({
                **base, "measurement_id": next_id, "name": name,
                "value": value, "unit": unit, "raw_address": address,
                "raw_words": raw, "source": "omarchy_snapshot",
                "capture_mode": None, "freshness": "live",
                "fresh": live_state["fresh"], "measurement_age_s": 15.0,
                "request_started_at": now, "response_received_at": now,
                "semantic_status": "documented_unverified",
            })
        body["blocks"] = [{
            "name": "pcu_selector",
            "selector_check": {"consistent": True},
        }]
        body["pcu_investigation"] = {
            "contract": "ari_sofar_pcu_investigation_v1",
            "transaction_id": "synthetic-viewer-txn",
            "outcome": "success", "ok": True,
            "original_selector": 1, "target_selector": 2, "population": 2,
            "capture_mode": "sequential_one_shot",
            "freshness": "last_verified",
            "sequential": True, "simultaneous": False,
            "restoration_required": False, "restoration_verified": True,
            "modules": {
                str(module_id): {
                    "selector": module_id,
                    "module_id": module_id,
                    "serial_ascii": item["serial"],
                    "captured_at": item["captured_at"],
                    "capture_order": item["order"],
                    "captured": True,
                } for module_id, item in values.items()
            },
        }
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(body))

    with playwright.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": 1665, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text)
                if message.type == "error" else None)
        def fresh_diagnostics(route):
            response = route.fetch()
            body = response.json()
            if isinstance(body, dict):
                body["fresh"] = True
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        page.route("**/latest", add_dual_pcu)
        page.route("**/diagnostics", fresh_diagnostics)
        open_viewer(page, workspace_service)
        host = page.locator("#pcu-measurements")
        page.locator("[data-pcu-dual]:not([hidden]) [data-pcu-comparison]").wait_for(
            timeout=15000)
        assert host.get_attribute("data-pcu-scope") == "live-and-last-verified"
        assert host.get_attribute("data-pcu-simultaneous") == "false"
        assert host.get_attribute("data-pcu-capture-mode") == "dual-source"
        assert host.get_attribute("data-pcu-pcu1-status") == "live"
        assert host.get_attribute("data-pcu-pcu2-status") == "last-verified"
        # One compact comparison table replaces duplicated module cards.
        assert page.locator("[data-pcu-module-card]").count() == 0
        table = page.locator("[data-pcu-comparison]")
        assert table.locator("thead th").all_inner_texts()[0].strip().upper() == "MEASUREMENT"
        status1 = table.locator('[data-pcu-module-status="1"]')
        status2 = table.locator('[data-pcu-module-status="2"]')
        assert status1.inner_text() == "LIVE"
        assert status2.inner_text() == "LAST VERIFIED"
        # PCU 1 uses current scheduled telemetry, not historical one-shot values.
        assert table.locator('[data-channel="pcu_module_1_state_code"] strong'
                             ).inner_text() == "Normal"
        assert table.locator('[data-channel="pcu_module_1_hv_voltage_v"] strong'
                             ).inner_text() == "401.5"
        assert table.locator('[data-channel="pcu_module_1_lv_power_w"] strong'
                             ).inner_text() == "+30"
        # Low-side current is documented at 0.1 A resolution and is not shown
        # with false hundredth-amp precision.
        assert table.locator('[data-channel="pcu_module_1_lv_current_a"] strong'
                             ).inner_text() == "0.3"
        assert table.locator('[data-channel="pcu_module_1_lv_vi_w"] strong'
                             ).inner_text() == "16.02"
        # PCU 2 uses its last verified investigation capture with real age.
        assert table.locator('[data-channel="pcu_module_2_state_code"] strong'
                             ).inner_text() == "Active"
        assert table.locator('[data-channel="pcu_module_2_lv_power_w"] strong'
                             ).inner_text() == "+200"
        assert table.locator('[data-channel="pcu_module_2_lv_vi_w"] strong'
                             ).inner_text() == "-10.60"
        age2 = table.locator('[data-channel="pcu_module_2_measurement_age"]')
        assert "14m" in age2.inner_text()
        assert "10:00:02" in (age2.locator("strong").get_attribute("title") or "")
        # All required compact table rows are present, including energy rows.
        for label in ("State", "High-side voltage", "Low-side voltage",
                      "Low-side current", "Low-side power", "Calculated V×I",
                      "Internal temperature", "Radiator temperature",
                      "Integrated charge", "Integrated discharge",
                      "Integrated net energy", "Measurement age"):
            assert table.locator("tbody th", has_text=label).count() == 1
        for module_id in (1, 2):
            for kind in ("charge", "discharge", "net"):
                assert table.locator(
                    f'[data-channel="integrated_pcu_{module_id}_lv_{kind}_wh"]'
                ).count() == 1
        # Serial numbers and technical provenance are collapsible and closed by default.
        provenance = page.locator("[data-pcu-provenance-details]")
        assert provenance.get_attribute("open") is None
        assert page.locator('[data-channel="pcu_module_1_serial"] strong'
                            ).text_content() == "ARI-PCU-0001"
        provenance.locator("summary").click()
        assert provenance.locator('[data-channel="pcu_module_1_serial"] strong'
                                  ).is_visible()
        assert provenance.locator('[data-channel="pcu_module_1_serial"] strong'
                                  ).inner_text() == "ARI-PCU-0001"
        assert provenance.locator('[data-channel="pcu_module_2_serial"] strong'
                                  ).inner_text() == "ARI-PCU-0002"
        assert "captured 2026-12-26T10:00:00+00:00" in provenance.locator(
            '[data-pcu-provenance-line="1"]').inner_text()
        # Serial numbers and raw words stay inside their own provenance card.
        provenance_layout = provenance.evaluate("""element => ({
          cards: [...element.querySelectorAll('.pcu-provenance-card')].map(card => {
            const box = card.getBoundingClientRect();
            const values = [...card.querySelectorAll('strong')].map(value => {
              const rect = value.getBoundingClientRect();
              return {left: rect.left, right: rect.right,
                      overflow: value.scrollWidth > value.clientWidth + 1};
            });
            return {left: box.left, right: box.right,
                    overflow: card.scrollWidth > card.clientWidth + 1, values};
          })
        })""")
        assert len(provenance_layout["cards"]) == 2
        for card in provenance_layout["cards"]:
            assert not card["overflow"], card
            assert all(not value["overflow"] and
                       value["left"] >= card["left"] - 1 and
                       value["right"] <= card["right"] + 1
                       for value in card["values"]), card
        # Historical sequential comparison is preserved in collapsible details.
        history = page.locator("[data-pcu-history]")
        assert history.is_visible()
        assert history.get_attribute("open") is None
        history.locator("summary").click()
        assert history.locator('[data-channel="pcu_history_module_1_lv_power_w"] strong'
                               ).inner_text() == "+100"
        assert history.locator('[data-channel="pcu_history_module_1_state_code"] strong'
                               ).inner_text() == "Active"
        assert history.locator('[data-channel="pcu_history_module_2_lv_power_w"] strong'
                               ).inner_text() == "+200"
        assert "not live" in history.locator("[data-pcu-history-note]"
                                             ).inner_text().lower()
        assert "2026-12-26T10:00:00+00:00" in history.locator(
            "[data-pcu-history-meta]").inner_text()
        # The expanded history table uses the full panel width, not only the
        # right half of a two-column grid.
        history_geometry = history.evaluate("""element => {
          const box = element.getBoundingClientRect();
          const table = element.querySelector('.pcu-comparison-table')
            .getBoundingClientRect();
          return {left: table.left - box.left,
                  right: box.right - table.right};
        }""")
        assert abs(history_geometry["left"]) <= 8, history_geometry
        assert abs(history_geometry["right"]) <= 8, history_geometry
        assert "PCU 1 LIVE" in page.locator('[data-panel-summary="battery-pcu"]').inner_text()
        assert "PCU 2 LAST VERIFIED" in page.locator(
            '[data-panel-summary="battery-pcu"]').inner_text()
        assert "historical comparison separate" in page.locator(
            '[data-panel-summary="battery-pcu"]').inner_text()
        # If current scheduled PCU 1 becomes stale, PCU 1 is STALE while the
        # historical PCU 2 capture remains LAST VERIFIED with its actual age.
        live_state["fresh"] = False
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(
            "() => document.querySelector('#pcu-measurements')?.dataset.pcuPcu1Status === 'stale'",
            timeout=20000)
        table = page.locator("[data-pcu-comparison]")
        assert table.locator('[data-pcu-module-status="1"]').inner_text() == "STALE"
        assert table.locator('[data-pcu-module-status="2"]').inner_text() == "LAST VERIFIED"
        assert not errors, errors
        page.close()
        browser.close()


def _pcu_persisted_store(tmp_path, **kwargs):
    from ari_sofar.local_acquisition.pcu_persistence import PcuLastVerifiedStore
    path = tmp_path / "pcu-investigation-last-verified.json"
    options = dict(device_id="inverter_home", gateway_channel="inverter_1",
                   slave_id=1)
    options.update(kwargs)
    return PcuLastVerifiedStore(path, **options), path


def test_pcu_last_verified_persistence_survives_restart_and_not_live_energy(tmp_path):
    import hashlib
    import stat
    from ari_sofar.local_acquisition.pcu_persistence import (
        PCU_LAST_VERIFIED_SCHEMA,
    )

    transport = PcuFakeTransport()
    config = load_local_acquisition_config(
        _write_local_config(tmp_path, pcu_interval_s=30.0))
    clock = FakeClock()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic)
    transport.advance_clock = lambda seconds: clock.advance(seconds)
    try:
        tx = PcuInvestigationTransaction(transport=transport, offline=True)
        owner.queue_pcu_investigation(tx)
        cycles = 0
        while owner._pcu_investigation is not None and cycles < 64:
            owner.run_cycle()
            cycles += 1
        assert tx.result["ok"] is True
        assert tx.result["restoration_verified"] is True
        persisted_path = config.pcu_last_verified_path
        assert persisted_path.is_file()
        assert stat.S_IMODE(persisted_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(persisted_path.parent.stat().st_mode) == 0o700
        raw_document = json.loads(persisted_path.read_text())
        assert raw_document["schema"] == PCU_LAST_VERIFIED_SCHEMA
        assert raw_document["device_id"] == "inverter_home"
        assert raw_document["device_identity"] == {
            "device_id": "inverter_home", "gateway_channel": "inverter_1",
            "slave_id": 1,
        }
        compact = raw_document["result"]
        assert len(persisted_path.read_bytes()) < 20000
        for omitted in ("steps", "adjacent_telemetry", "commissioning",
                        "energy_balance"):
            assert omitted not in compact
        original_modules = tx.result["modules"]
        for module_key in ("1", "2"):
            assert compact["modules"][module_key]["identity"] == \
                original_modules[module_key]["identity"]
            assert compact["modules"][module_key]["state_temperature"] == \
                original_modules[module_key]["state_temperature"]
            assert compact["modules"][module_key]["electrical"] == \
                original_modules[module_key]["electrical"]
            assert compact["modules"][module_key]["captured_at"] == \
                original_modules[module_key]["captured_at"]
        original_file_sha = hashlib.sha256(persisted_path.read_bytes()).hexdigest()
        assert owner.snapshot()["pcu_investigation_last_verified"] == compact
    finally:
        owner.close()

    # Restart with the same state directory: the compact capture is reloaded
    # before any new cycle, retains original timestamps, and stays historical.
    restarted_transport = PcuFakeTransport()
    # Make live selected-module power 10 W, distinct from the persisted
    # historical PCU 1 capture (100 W) so historical energy reuse is detectable.
    restarted_transport.modules[1]["electrical"] = [3990, 533, 1, 1]
    restarted = LocalAcquisitionOwner(
        config, transport=restarted_transport, clock=clock.monotonic,
        wall_clock=clock.wall)
    try:
        snapshot_before = restarted.snapshot()
        assert snapshot_before["pcu_investigation_last_verified"] == compact
        assert hashlib.sha256(persisted_path.read_bytes()).hexdigest() == \
            original_file_sha
        assert any(event["event"] == "pcu_investigation_last_verified_loaded"
                   for event in restarted.events(limit=20)["events"])
        restarted.run_cycle()
        clock.advance(30.0)
        snapshot_after = restarted.run_cycle()
        loaded = snapshot_after["pcu_investigation_last_verified"]
        for module_key in ("1", "2"):
            for block_name in ("identity", "state_temperature", "electrical"):
                assert loaded["modules"][module_key][block_name][
                    "request_started_at"] == original_modules[module_key][
                        block_name]["request_started_at"]
                assert loaded["modules"][module_key][block_name][
                    "response_received_at"] == original_modules[module_key][
                        block_name]["response_received_at"]
                assert loaded["modules"][module_key][block_name][
                    "raw_words"] == original_modules[module_key][
                        block_name]["raw_words"]
        # Projection keeps historical PCU 2 exact, stale and not live.
        catalogue = load_catalogue(ROOT / "registers/sofar_hyd_g3_v06.toml")
        device = Device(
            id="inverter_home", name="ARI", transport="shared_snapshot",
            address="127.0.0.1", port=18082,
            token_file=str(tmp_path / "api.token"), use_tls=False,
            enabled=True, catalogue="sofar_hyd_g3_v06",
            model="HYD 10KTL-3PH", firmware="V120005",
            protocol_version="01.36", poll_interval=1.0)
        latest = snapshot_to_latest(snapshot_after, device, catalogue)
        by_name = {item["name"]: item for item in latest["measurements"]}
        assert by_name["pcu_module_1_serial"]["value"] == "ARI-PCU-0001"
        assert by_name["pcu_module_2_serial"]["value"] == "ARI-PCU-0002"
        assert by_name["pcu_module_2_lv_power_w"]["value"] == pytest.approx(200.0)
        for name in ("pcu_module_1_lv_power_w", "pcu_module_2_lv_power_w"):
            assert by_name[name]["fresh"] is False
            assert by_name[name]["freshness"] == "last_verified"
            assert by_name[name]["source"] == "omarchy_pcu_investigation"
        assert by_name["pcu_selector"]["fresh"] is True
        assert by_name["pcu_selected_lv_power_w"]["fresh"] is True
        assert latest["pcu_investigation"]["freshness"] == "last_verified"
        # Historical captures do not feed continuous energy integration.
        counters = restarted.runtime.energy.counters
        assert "integrated_pcu_2_lv_charge_wh" not in counters
        assert "integrated_pcu_2_lv_discharge_wh" not in counters
        assert "integrated_pcu_2_lv_net_wh" not in counters
        assert counters["integrated_pcu_1_lv_charge_wh"]["value_wh"] == \
            pytest.approx(10.0 * 30.0 / 3600.0)
    finally:
        restarted.close()


def test_pcu_persistence_rejects_corrupt_incompatible_and_identity_records(tmp_path):
    from ari_sofar.local_acquisition.pcu_persistence import (
        PCU_COMMISSIONING_RESULT_CONTRACT, PcuPersistenceError,
        normalize_verified_pcu_investigation,
    )

    valid = PcuInvestigationTransaction(
        transport=PcuFakeTransport(), offline=True).run()
    store, path = _pcu_persisted_store(tmp_path)
    compact = store.save_result(valid)
    assert store.write_count == 1
    assert store.load() == compact
    assert path.stat().st_mode & 0o077 == 0
    # Offline/commissioning result contract is accepted and huge unrelated
    # commissioning payloads are omitted from the compact persisted record.
    legacy = json.loads(json.dumps(valid))
    legacy["contract"] = PCU_COMMISSIONING_RESULT_CONTRACT
    legacy["request_status"] = "success"
    legacy["adjacent_telemetry"] = [{"raw": "x" * 1000}] * 50
    legacy["commissioning"] = {"payload": "y" * 50000}
    store2, path2 = _pcu_persisted_store(
        tmp_path / "legacy", firmware="V120005", protocol_version="01.36")
    compact_legacy = store2.save_result(legacy)
    assert compact_legacy["contract"] == PCU_COMMISSIONING_RESULT_CONTRACT
    assert path2.stat().st_size < 20000
    assert store2.load() == compact_legacy
    assert "adjacent_telemetry" not in compact_legacy
    assert "commissioning" not in compact_legacy

    # Invalid/failed/identity-mismatched results are never persisted.
    invalid_results = []
    for mutate, category in (
            (lambda item: item.update({"outcome": "interrupted",
                                       "ok": False}),
             "incompatible_evidence"),
            (lambda item: item.update({"restoration_verified": False}),
             "incompatible_evidence"),
            (lambda item: item.update({"contract": "other_contract"}),
             "incompatible_contract"),
            (lambda item: item["modules"]["1"]["identity"].update(
                {"raw_words": item["modules"]["2"]["identity"]["raw_words"],
                 "module_id": 1}),
             "identity_mismatch"),
            (lambda item: item["modules"]["2"].update(
                {"selector": 1, "module_key": 1}),
             "identity_mismatch")):
        candidate = json.loads(json.dumps(valid))
        mutate(candidate)
        invalid_results.append((candidate, category))
    for candidate, category in invalid_results:
        with pytest.raises(PcuPersistenceError) as exc:
            normalize_verified_pcu_investigation(candidate)
        assert exc.value.category == category
        with pytest.raises(PcuPersistenceError):
            store.save_result(candidate)
    # Persisted file remains the original valid compact record.
    assert store.load() == compact

    # Corruption, checksum tamper, schema mismatch, permissions and device
    # identity mismatch are rejected on load.
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PcuPersistenceError) as exc:
        store.load()
    assert exc.value.category == "corrupt_file"
    store.save_result(valid)
    tampered = json.loads(path.read_text())
    tampered["result"]["modules"]["2"]["electrical"]["lv_power_w"] = 9999.0
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(PcuPersistenceError) as exc:
        store.load()
    assert exc.value.category == "integrity_mismatch"
    store.save_result(valid)
    wrong_schema = json.loads(path.read_text())
    wrong_schema["schema"] = "wrong_schema"
    path.write_text(json.dumps(wrong_schema), encoding="utf-8")
    with pytest.raises(PcuPersistenceError) as exc:
        store.load()
    assert exc.value.category == "incompatible_schema"
    store.save_result(valid)
    path.chmod(0o644)
    with pytest.raises(PcuPersistenceError) as exc:
        store.load()
    assert exc.value.category == "permissions"
    path.chmod(0o600)
    other_device, other_path = _pcu_persisted_store(
        tmp_path / "other_device", device_id="inverter_lab")
    other_device.save_result(valid)
    moved = tmp_path / "moved.json"
    moved.write_bytes(other_path.read_bytes())
    moved.chmod(0o600)
    production_store = type(store)(moved, device_id="inverter_home",
                                   gateway_channel="inverter_1", slave_id=1)
    with pytest.raises(PcuPersistenceError) as exc:
        production_store.load()
    assert exc.value.category == "identity_mismatch"


def test_pcu_persistence_owner_rejects_bad_file_and_only_persists_success(tmp_path):
    from ari_sofar.local_acquisition.pcu_persistence import PcuPersistenceError

    config = load_local_acquisition_config(
        _write_local_config(tmp_path, pcu_interval_s=30.0))
    transport = PcuFakeTransport()
    clock = FakeClock()
    owner = LocalAcquisitionOwner(
        config, transport=transport, clock=clock.monotonic)
    transport.advance_clock = lambda seconds: clock.advance(seconds)
    try:
        transport.population = 1
        failed_tx = PcuInvestigationTransaction(
            transport=transport, offline=True)
        owner.run_pcu_investigation(failed_tx, max_cycles=32)
        assert not config.pcu_last_verified_path.exists()
        assert owner.snapshot().get("pcu_investigation_last_verified") is None
        assert failed_tx.result["ok"] is False
    finally:
        owner.close()
    # Corrupt persisted file at startup is rejected fail-closed without
    # crashing acquisition and leaves no fabricated historical capture.
    config.pcu_last_verified_path.parent.mkdir(parents=True, exist_ok=True)
    config.pcu_last_verified_path.write_text('{"schema": "broken"}\n',
                                             encoding="utf-8")
    config.pcu_last_verified_path.chmod(0o600)
    clock2 = FakeClock()
    restarted = LocalAcquisitionOwner(
        config, transport=PcuFakeTransport(), clock=clock2.monotonic)
    try:
        snapshot = restarted.snapshot()
        assert snapshot.get("pcu_investigation_last_verified") is None
        assert snapshot.get("pcu_investigation") is None
        events = restarted.events(limit=50)["events"]
        rejected = [event for event in events
                    if event["event"] ==
                    "pcu_investigation_last_verified_rejected"]
        assert rejected
        assert rejected[0]["severity"] == "warning"
    finally:
        restarted.close()


def test_pcu_group_uses_poll_deadline_and_does_not_starve_stale(tmp_path):
    clock = FakeClock()

    def on_read(address, quantity):
        if address == 0x0480:
            clock.advance(0.180)
        elif address in (0x6004, 0x6010, 0x6020, 0x602C, 0x6044):
            clock.advance(0.064)
        else:
            clock.advance(0.063)

    words = dict(PCU_WORDS)
    transport = FakeReadTransport(words=words, on_read=on_read)
    owner, _ = _owner(
        tmp_path, transport, clock,
        max_control_blocks_per_cycle=3,
        state_interval_s=3.0, dc_bus_interval_s=3.0,
        mode_interval_s=5.0, battery_limits_interval_s=5.0,
        passive_fault_bms_interval_s=5.0,
        pcu_interval_s=30.0, mask_refresh_s=300.0,
        cycle_budget_s=0.90, on_demand_margin_s=0.05)
    _seed_known_pcu_identities(owner)
    protection = ("fault_words_1_18", "fault_words_19_30", "bms_alarms",
                  "battery_current_limits", "energy_storage_mode",
                  "passive_schedule", "passive_timeout_action")
    try:
        next_target = 0.0
        previous_pcu = None
        intervals = []
        stale_cycles = 0
        protection_stale = 0
        warmup_protection_missing = 0
        protection_warm = False
        for _ in range(125):
            if clock.now < next_target:
                clock.advance(next_target - clock.now)
            snapshot = owner.run_cycle()
            next_target = max(next_target + 1.0, clock.now)
            blocks = snapshot["blocks"]
            pcu = blocks["pcu_selector"]
            pcu_attempt = owner._last_attempt_mono.get("pcu_selector")
            if pcu_attempt != previous_pcu:
                if previous_pcu is not None and pcu_attempt is not None:
                    intervals.append(pcu_attempt - previous_pcu)
                previous_pcu = pcu_attempt
            if pcu_attempt is not None and pcu_attempt != 0.0 and not (
                    pcu.get("outcome") == "success" and pcu.get("fresh") is True):
                stale_cycles += 1
            missing_protection = any(
                not (blocks.get(name, {}).get("outcome") == "success" and
                     blocks.get(name, {}).get("fresh") is True)
                for name in protection)
            if missing_protection:
                if protection_warm:
                    protection_stale += 1
                else:
                    warmup_protection_missing += 1
            else:
                protection_warm = True
        assert stale_cycles == 0
        assert warmup_protection_missing <= 5
        assert protection_stale == 0
        assert len(intervals) >= 3
        assert max(intervals) < 45.0
        assert snapshot["scheduling"]["last_control_blocks"] <= 3
    finally:
        owner.close()
